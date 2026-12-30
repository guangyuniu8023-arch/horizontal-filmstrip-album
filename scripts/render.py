#!/usr/bin/env python3
"""Horizontal Filmstrip Album (v07 · 横滑相册) offline video renderer.

Self-contained in-app renderer using only Python stdlib, Pillow, NumPy,
and ffmpeg (argv pipe, shell=False).
Output: 720x1280 (9:16) @ 30fps, 242 frames (8.067s) H.264 yuv420p MP4
        + 2x3 QA keyframe contact sheet.
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

CANVAS_W = 720
CANVAS_H = 1280
FPS = 30
TOTAL_FRAMES = 242
DURATION_SEC = TOTAL_FRAMES / FPS

# 8 exact beat frames for 9-slot horizontal strip (opening 3 frames, 7-frame quintic slides)
OPENING_FRAMES = 3
SLIDE_FRAMES = 7
BEATS = [6, 37, 68, 99, 130, 161, 192, 223]
SLOT_PHOTO_SEQ = [0, 1, 2, 3, 4, 5, 0, 6, 7]

# Sculptural varied vertical card geometries (width, height, y_center_offset) + pitch-black gaps
SLOT_LAYOUTS: list[tuple[int, int, int]] = [
    (484, 744, 0),
    (424, 636, 22),
    (512, 774, -14),
    (432, 662, 28),
    (524, 796, -18),
    (452, 694, 16),
    (492, 752, -10),
    (438, 654, 24),
    (506, 766, -8),
]
CARD_GAP = 18

# Curated vibrant per-slot accent palette (icy blue, golden yellow, peach coral, mint, rose, sky, amber, aqua)
DEFAULT_PALETTE: list[str] = [
    "#62d8ff",
    "#ffd84d",
    "#ff8e72",
    "#6ef0b4",
    "#ff7eb6",
    "#8cb4ff",
    "#62d8ff",
    "#ffb84d",
    "#5ef2e6",
]

# Asymmetric editorial corner anchor positions (nx, ny) per slot avoiding central portrait eyes/face
CHAR_ANCHORS: list[tuple[float, float]] = [
    (0.84, 0.14),
    (0.18, 0.84),
    (0.83, 0.83),
    (0.18, 0.15),
    (0.84, 0.84),
    (0.18, 0.83),
    (0.83, 0.14),
    (0.19, 0.15),
    (0.83, 0.15),
]

# Distinct focus offsets when photos repeat (graceful 1..N photo count)
REPEAT_FOCUSES: list[tuple[float, float, float]] = [
    (0.50, 0.44, 1.00),
    (0.42, 0.36, 1.12),
    (0.58, 0.50, 1.10),
    (0.48, 0.58, 1.15),
    (0.36, 0.44, 1.14),
    (0.64, 0.38, 1.14),
    (0.50, 0.32, 1.16),
    (0.52, 0.62, 1.12),
    (0.44, 0.48, 1.08),
]

SKILL_ROOT = Path(__file__).resolve().parent.parent
FONTS_DIR = SKILL_ROOT / "assets" / "fonts"
FONT_INTER = FONTS_DIR / "Inter-ExtraBold.ttf"
FONT_OSWALD = FONTS_DIR / "Oswald-Bold.ttf"
FONT_CJK = FONTS_DIR / "NotoSansSC-Bold.ttf"
REF_AUDIO_PATH = SKILL_ROOT / "assets" / "reference.m4a"


class RenderError(Exception):
    def __init__(self, code: str, message: str, remedy: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.remedy = remedy
        self.details = details or {}


def emit_json(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def quintic_ease(u: float) -> float:
    u = max(0.0, min(1.0, u))
    return u * u * u * (u * (6.0 * u - 15.0) + 10.0)


def parse_hex_color(value: str, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    s = str(value or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return fallback


def contains_cjk(ch: str) -> bool:
    cp = ord(ch)
    return (
        0x4E00 <= cp <= 0x9FFF
        or 0x3400 <= cp <= 0x4DBF
        or 0x3000 <= cp <= 0x303F
        or 0xFF00 <= cp <= 0xFFEF
    )


def load_glyph_font(ch: str, size: int, style: str = "bold") -> tuple[ImageFont.FreeTypeFont, bool]:
    if contains_cjk(ch):
        candidates = [FONT_CJK, FONT_INTER, FONT_OSWALD]
    elif style == "condensed":
        candidates = [FONT_OSWALD, FONT_INTER, FONT_CJK]
    else:
        candidates = [FONT_INTER, FONT_OSWALD, FONT_CJK]
    for path in candidates:
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), max(16, int(size))), True
            except OSError:
                continue
    return ImageFont.load_default(), False


def resolve_input_path(raw: str, field: str) -> Path:
    if not raw or not isinstance(raw, str):
        raise RenderError("MISSING_INPUT", f"Missing path for '{field}'.", f"Provide a valid relative path for '{field}'.")
    if "://" in raw:
        raise RenderError("REMOTE_URL_FORBIDDEN", f"Remote URL forbidden for '{field}'.", "Use a local workspace-relative path.")
    p = Path(raw)
    if not p.is_absolute():
        p = Path.cwd() / p
    if not p.is_file():
        raise RenderError(
            "FILE_NOT_FOUND",
            f"File not found for '{field}': {raw}",
            "Upload the file to the sandbox workspace and pass its exact relative path.",
            {"field": field, "path": raw},
        )
    return p


def cover_crop(img: Image.Image, target_w: int, target_h: int, focus: tuple[float, float], zoom: float = 1.0) -> Image.Image:
    src_w, src_h = img.size
    fx = float(np.clip(focus[0], 0.0, 1.0))
    fy = float(np.clip(focus[1], 0.0, 1.0))
    zoom = max(1.0, float(zoom))
    scale = max(target_w / src_w, target_h / src_h) * zoom
    crop_w = max(1, min(src_w, int(round(target_w / scale))))
    crop_h = max(1, min(src_h, int(round(target_h / scale))))
    x0 = int(round(np.clip(fx * src_w - crop_w / 2.0, 0.0, max(0.0, src_w - crop_w))))
    y0 = int(round(np.clip(fy * src_h - crop_h / 2.0, 0.0, max(0.0, src_h - crop_h))))
    return img.crop((x0, y0, x0 + crop_w, y0 + crop_h)).resize((target_w, target_h), Image.Resampling.LANCZOS)


def extract_first_char(item: Any, fallback: str) -> str:
    s = str(item or "").strip()
    for ch in s:
        if not ch.isspace():
            return ch
    return fallback


def parse_slot_chars(cfg: dict[str, Any]) -> list[str]:
    default_8 = ["S", "L", "I", "D", "E", "N", "O", "W"]
    raw = cfg.get("text", cfg.get("letters", cfg.get("chars")))
    chars_8: list[str] = []
    if isinstance(raw, str):
        non_ws = [ch for ch in raw.strip() if not ch.isspace()]
        if non_ws:
            chars_8 = [non_ws[i % len(non_ws)] for i in range(8)]
    elif isinstance(raw, list) and raw:
        cleaned = [extract_first_char(item, "") for item in raw]
        cleaned = [c for c in cleaned if c]
        if cleaned:
            chars_8 = [cleaned[i % len(cleaned)] for i in range(8)]
    if not chars_8:
        chars_8 = default_8
    # Map 8 photo chars across the 9 slots [0,1,2,3,4,5,0,6,7]
    if isinstance(raw, list) and len(raw) >= 9:
        c9 = [extract_first_char(raw[i], chars_8[SLOT_PHOTO_SEQ[i]]) for i in range(9)]
        return c9
    return [chars_8[SLOT_PHOTO_SEQ[i]] for i in range(9)]


def auto_contrast_color(
    rgb: tuple[int, int, int], local_luma: float
) -> tuple[tuple[int, int, int], tuple[int, int, int, int], int]:
    """Adjust accent color and shadow strength based on underlying photo brightness."""
    r, g, b = rgb
    if local_luma > 0.68:
        # Bright area: deepen saturation slightly and strengthen dark shadow halo
        r2 = max(0, int(round(r * 0.80)))
        g2 = max(0, int(round(g * 0.80)))
        b2 = max(0, int(round(b * 0.80)))
        return (r2, g2, b2), (8, 10, 16, 200), 7
    if local_luma > 0.50:
        return (r, g, b), (8, 10, 16, 165), 6
    # Dark/mid area: keep bright luminous hue with crisp soft drop shadow
    r2 = min(255, int(round(r * 1.04)))
    g2 = min(255, int(round(g * 1.04)))
    b2 = min(255, int(round(b * 1.04)))
    return (r2, g2, b2), (0, 0, 0, 145), 5


def render_card_with_accent_char(
    photo_rgb: Image.Image,
    char: str,
    accent_rgb: tuple[int, int, int],
    anchor: tuple[float, float],
    font_style: str,
) -> tuple[Image.Image, bool]:
    """Composite 1 bold oversized accent letter + crisp micro-dot on the photo card."""
    w, h = photo_rgb.size
    card = photo_rgb.convert("RGBA")

    # Subtle gallery vignette on card edges for cohesive dark-gallery transition
    arr_rgb = np.asarray(photo_rgb, dtype=np.float32) / 255.0
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    xn = (xx / max(1, w - 1) - 0.5) * 2.0
    yn = (yy / max(1, h - 1) - 0.5) * 2.0
    edge_v = np.clip(1.0 - 0.08 * np.clip(xn * xn * 0.55 + yn * yn * 0.45 - 0.45, 0.0, 1.0), 0.88, 1.0)
    card_rgb = np.clip(arr_rgb * edge_v[..., None] * 255.0, 0.0, 255.0).astype(np.uint8)
    card = Image.fromarray(card_rgb, mode="RGB").convert("RGBA")

    is_cjk = contains_cjk(char)
    base_fs = int(round(min(w, h) * (0.28 if is_cjk else 0.32)))
    font, ok = load_glyph_font(char, base_fs, style=font_style)

    # Measure glyph at 2x supersampling for ultra-clean curves
    ss = 2
    font_hi, ok_hi = load_glyph_font(char, base_fs * ss, style=font_style)
    ok = ok and ok_hi
    tmp_d = ImageDraw.Draw(card)
    bb = tmp_d.textbbox((0, 0), char, font=font)
    gw = max(1, bb[2] - bb[0])
    gh = max(1, bb[3] - bb[1])

    # Clamp center cleanly inside card margins
    margin_x = int(w * 0.06) + gw // 2
    margin_y = int(h * 0.05) + gh // 2
    cx = int(round(np.clip(anchor[0] * w, margin_x, max(margin_x, w - margin_x))))
    cy = int(round(np.clip(anchor[1] * h, margin_y, max(margin_y, h - margin_y))))

    # Measure local brightness under glyph bounding box
    lx0 = max(0, cx - gw // 2 - 12)
    lx1 = min(w, cx + gw // 2 + 12)
    ly0 = max(0, cy - gh // 2 - 12)
    ly1 = min(h, cy + gh // 2 + 12)
    patch = arr_rgb[ly0:ly1, lx0:lx1]
    if patch.size > 0:
        local_luma = float(np.mean(0.299 * patch[..., 0] + 0.587 * patch[..., 1] + 0.114 * patch[..., 2]))
    else:
        local_luma = 0.35

    final_rgb, shadow_rgba, blur_r = auto_contrast_color(accent_rgb, local_luma)

    pad = 24
    hi_w = (gw + pad * 2) * ss
    hi_h = (gh + pad * 2) * ss

    # Shadow layer
    sh_hi = Image.new("RGBA", (hi_w, hi_h), (0, 0, 0, 0))
    sh_d = ImageDraw.Draw(sh_hi)
    bb_hi = sh_d.textbbox((0, 0), char, font=font_hi)
    ox_hi = (hi_w - (bb_hi[2] - bb_hi[0])) // 2 - bb_hi[0]
    oy_hi = (hi_h - (bb_hi[3] - bb_hi[1])) // 2 - bb_hi[1]
    sh_d.text((ox_hi, oy_hi + 3 * ss), char, font=font_hi, fill=shadow_rgba)
    sh_img = sh_hi.resize((gw + pad * 2, gh + pad * 2), Image.Resampling.LANCZOS).filter(
        ImageFilter.GaussianBlur(radius=blur_r)
    )

    # Crisp main glyph layer (plus thin dark outline when photo patch is very bright)
    fg_hi = Image.new("RGBA", (hi_w, hi_h), (0, 0, 0, 0))
    fg_d = ImageDraw.Draw(fg_hi)
    stroke_w = 2 * ss if local_luma > 0.68 else 0
    fg_d.text(
        (ox_hi, oy_hi),
        char,
        font=font_hi,
        fill=(*final_rgb, 250),
        stroke_width=stroke_w,
        stroke_fill=(12, 16, 24, 185) if stroke_w else None,
    )
    # Restrained matching accent period/dot beside bottom-right of glyph (editorial v07 cadence)
    dot_r = max(4, int(round(base_fs * 0.048))) * ss
    dot_x = min(hi_w - dot_r - 4, ox_hi + bb_hi[2] + int(dot_r * 1.4))
    dot_y = min(hi_h - dot_r - 4, oy_hi + bb_hi[3] - int(dot_r * 0.8))
    fg_d.ellipse([dot_x - dot_r, dot_y - dot_r, dot_x + dot_r, dot_y + dot_r], fill=(*final_rgb, 245))
    fg_img = fg_hi.resize((gw + pad * 2, gh + pad * 2), Image.Resampling.LANCZOS)

    dest_x = cx - (gw + pad * 2) // 2
    dest_y = cy - (gh + pad * 2) // 2
    card.alpha_composite(sh_img, dest=(dest_x, dest_y))
    card.alpha_composite(fg_img, dest=(dest_x, dest_y))
    return card.convert("RGB"), ok


def resolve_audio_track(cfg: dict[str, Any]) -> Path | None:
    audio_mode = str(cfg.get("audio_mode", "reference")).strip().lower()
    if audio_mode in {"mute", "silent", "none", "off"}:
        return None
    bgm_raw = str(cfg.get("bgm_path", cfg.get("bgm", "")) or "").strip()
    if bgm_raw:
        return resolve_input_path(bgm_raw, "bgm_path")
    if REF_AUDIO_PATH.is_file():
        return REF_AUDIO_PATH
    return None


def make_qa_contact_sheet(frames: list[tuple[int, float, np.ndarray]], out_path: Path) -> None:
    cols, rows = 3, 2
    tw, th = 270, 480
    pad = 16
    label_h = 30
    sheet_w = cols * tw + (cols + 1) * pad
    sheet_h = rows * (th + label_h) + (rows + 1) * pad
    sheet = Image.new("RGB", (sheet_w, sheet_h), (18, 20, 24))
    draw = ImageDraw.Draw(sheet)
    try:
        lbl_font = ImageFont.truetype(str(FONT_INTER), 15) if FONT_INTER.is_file() else ImageFont.load_default()
    except OSError:
        lbl_font = ImageFont.load_default()

    for idx, (f_idx, t_sec, arr) in enumerate(frames[:6]):
        r = idx // cols
        c = idx % cols
        x0 = pad + c * (tw + pad)
        y0 = pad + r * (th + label_h + pad)
        thumb = Image.fromarray(arr, mode="RGB").resize((tw, th), Image.Resampling.LANCZOS)
        sheet.paste(thumb, (x0, y0))
        draw.rectangle([x0 - 1, y0 - 1, x0 + tw, y0 + th], outline=(62, 68, 78), width=1)
        draw.text((x0 + 4, y0 + th + 6), f"f{f_idx:03d}  |  {t_sec:.2f}s", font=lbl_font, fill=(224, 228, 236))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, format="PNG", optimize=True)


def run_render(cfg: dict[str, Any], out_dir: Path) -> dict[str, Any]:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise RenderError("FFMPEG_NOT_FOUND", "ffmpeg binary is not available.", "Install ffmpeg in the runtime environment.")

    # Resolve 1..N input photos gracefully
    raw_photos = cfg.get("photos")
    photo_list: list[str] = []
    if isinstance(raw_photos, list):
        photo_list = [str(p).strip() for p in raw_photos if str(p).strip()]
    elif isinstance(cfg.get("photo"), str) and cfg["photo"].strip():
        photo_list = [cfg["photo"].strip()]
    elif isinstance(cfg.get("source"), str) and cfg["source"].strip():
        photo_list = [cfg["source"].strip()]
    if not photo_list:
        raise RenderError(
            "MISSING_PHOTO",
            "At least one input photo is required.",
            "Pass 1 to 8 workspace-relative photo paths in `photos`.",
        )

    src_images: list[Image.Image] = []
    for idx, rp in enumerate(photo_list):
        p = resolve_input_path(rp, f"photos[{idx}]")
        try:
            src_images.append(ImageOps.exif_transpose(Image.open(p)).convert("RGB"))
        except Exception as exc:
            raise RenderError("PHOTO_DECODE_ERROR", f"Cannot decode photo '{rp}': {exc}", "Provide valid JPEG/PNG/WebP images.")

    n_photos = len(src_images)
    slot_chars = parse_slot_chars(cfg)
    font_style = str(cfg.get("font_style", "bold")).strip().lower()

    raw_palette = cfg.get("palette")
    palette_hex = DEFAULT_PALETTE[:]
    if isinstance(raw_palette, list) and raw_palette:
        palette_hex = [str(raw_palette[i % len(raw_palette)]) for i in range(9)]

    raw_focuses = cfg.get("focus")
    user_focuses: dict[int, tuple[float, float]] = {}
    if isinstance(raw_focuses, list) and raw_focuses:
        if isinstance(raw_focuses[0], (int, float)) and len(raw_focuses) >= 2:
            user_focuses[0] = (float(raw_focuses[0]), float(raw_focuses[1]))
        else:
            for idx, item in enumerate(raw_focuses):
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    user_focuses[idx] = (float(item[0]), float(item[1]))

    audio_path = resolve_audio_track(cfg)

    # Build the 9 pre-rendered sculptural filmstrip cards and stitch them onto a wide black strip
    left_pad = CANVAS_W
    right_pad = CANVAS_W
    total_cards_w = sum(w for w, _, _ in SLOT_LAYOUTS) + CARD_GAP * (len(SLOT_LAYOUTS) - 1)
    strip_w = left_pad + total_cards_w + right_pad
    strip = np.zeros((CANVAS_H, strip_w, 3), dtype=np.uint8)

    slot_centers: list[float] = []
    usage_counts: dict[int, int] = {}
    x_cursor = left_pad
    all_glyph_ok = True

    for slot_idx in range(9):
        photo_idx = SLOT_PHOTO_SEQ[slot_idx] % n_photos
        occ = usage_counts.get(photo_idx, 0)
        usage_counts[photo_idx] = occ + 1

        card_w, card_h, y_off = SLOT_LAYOUTS[slot_idx]
        if slot_idx in user_focuses:
            fx, fy = user_focuses[slot_idx]
            zoom = 1.0
        elif photo_idx in user_focuses and occ == 0:
            fx, fy = user_focuses[photo_idx]
            zoom = 1.0
        else:
            rfx, rfy, rzoom = REPEAT_FOCUSES[(occ * 2 + slot_idx) % len(REPEAT_FOCUSES)]
            fx, fy, zoom = (0.50, 0.42, 1.00) if occ == 0 else (rfx, rfy, rzoom)

        cropped = cover_crop(src_images[photo_idx], card_w, card_h, (fx, fy), zoom=zoom)
        accent_rgb = parse_hex_color(palette_hex[slot_idx], (98, 216, 255))
        card_img, ok = render_card_with_accent_char(
            cropped, slot_chars[slot_idx], accent_rgb, CHAR_ANCHORS[slot_idx], font_style=font_style
        )
        all_glyph_ok = all_glyph_ok and ok

        y0 = (CANVAS_H - card_h) // 2 + y_off
        y0 = max(90, min(CANVAS_H - card_h - 90, y0))
        strip[y0 : y0 + card_h, x_cursor : x_cursor + card_w, :] = np.asarray(card_img, dtype=np.uint8)

        slot_centers.append(x_cursor + card_w * 0.5)
        x_cursor += card_w + CARD_GAP

    # Compute exact camera horizontal track across 242 frames
    def camera_center_x(f_idx: int) -> tuple[float, float]:
        """Return (center_x_in_strip, brightness_alpha) for frame f_idx."""
        alpha = 1.0
        open_dx = 0.0
        if f_idx < OPENING_FRAMES:
            u = f_idx / float(OPENING_FRAMES)
            e = quintic_ease(u)
            alpha = 0.35 + 0.65 * e
            open_dx = (1.0 - e) * 28.0

        # Accumulate smooth quintic transitions on the 8 exact beats
        cx = slot_centers[0]
        active_slot = 0
        in_slide = False
        for i, b in enumerate(BEATS):
            delta = slot_centers[i + 1] - slot_centers[i]
            if f_idx >= b + SLIDE_FRAMES:
                cx += delta
                active_slot = i + 1
            elif f_idx >= b:
                u = (f_idx - b) / float(SLIDE_FRAMES)
                cx += delta * quintic_ease(u)
                in_slide = True
                break
            else:
                break

        # Subtle gallery breathing drift during hold beats
        if not in_slide and f_idx >= OPENING_FRAMES:
            hold_start = OPENING_FRAMES if active_slot == 0 else BEATS[active_slot - 1] + SLIDE_FRAMES
            hold_end = BEATS[active_slot] if active_slot < len(BEATS) else TOTAL_FRAMES
            span = max(1, hold_end - hold_start)
            prog = np.clip((f_idx - hold_start) / float(span), 0.0, 1.0)
            cx += (prog - 0.5) * 8.0

        return cx + open_dx, alpha

    outputs_dir = out_dir / "outputs"
    work_dir = out_dir / "work"
    outputs_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    mp4_path = outputs_dir / "final.mp4"
    qa_path = work_dir / "qa_keyframes.png"

    cmd: list[str] = [
        ffmpeg_bin,
        "-y",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{CANVAS_W}x{CANVAS_H}",
        "-r",
        str(FPS),
        "-i",
        "pipe:0",
    ]
    if audio_path is not None:
        cmd.extend(["-i", str(audio_path), "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "128k", "-shortest"])
    else:
        cmd.append("-an")
    cmd.extend(
        [
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-crf",
            "18",
            "-preset",
            "medium",
            "-movflags",
            "+faststart",
            str(mp4_path),
        ]
    )

    qa_indices = {4, 22, 54, 86, 148, 232}
    qa_frames: list[tuple[int, float, np.ndarray]] = []

    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, shell=False)
    assert proc.stdin is not None
    try:
        for f_idx in range(TOTAL_FRAMES):
            cx, alpha = camera_center_x(f_idx)
            x_left = cx - CANVAS_W * 0.5
            x0 = int(math.floor(x_left))
            frac = x_left - x0
            x0 = max(0, min(strip_w - CANVAS_W - 2, x0))

            # Sub-pixel linear interpolation horizontally for silky-smooth 7-frame quintic slides
            if frac < 1e-3:
                frame = strip[:, x0 : x0 + CANVAS_W, :]
            else:
                f0 = strip[:, x0 : x0 + CANVAS_W, :].astype(np.float32)
                f1 = strip[:, x0 + 1 : x0 + 1 + CANVAS_W, :].astype(np.float32)
                frame = np.clip(f0 * (1.0 - frac) + f1 * frac, 0.0, 255.0).astype(np.uint8)

            if alpha < 0.999:
                frame = np.clip(frame.astype(np.float32) * alpha, 0.0, 255.0).astype(np.uint8)

            proc.stdin.write(np.ascontiguousarray(frame).tobytes())
            if f_idx in qa_indices:
                qa_frames.append((f_idx, f_idx / FPS, frame.copy()))

        proc.stdin.close()
        stderr_bytes = proc.stderr.read() if proc.stderr else b""
        ret = proc.wait()
        if ret != 0:
            raise RenderError(
                "FFMPEG_ENCODE_FAILED",
                f"ffmpeg exited with status {ret}.",
                "Check ffmpeg encoder availability and output directory permissions.",
                {"stderr": stderr_bytes.decode("utf-8", errors="replace")[:500]},
            )
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        raise

    qa_frames.sort(key=lambda item: item[0])
    make_qa_contact_sheet(qa_frames, qa_path)

    cwd = Path.cwd().resolve()
    try:
        rel_mp4 = mp4_path.resolve().relative_to(cwd).as_posix()
        rel_qa = qa_path.resolve().relative_to(cwd).as_posix()
    except ValueError:
        rel_mp4 = mp4_path.as_posix()
        rel_qa = qa_path.as_posix()

    return {
        "status": "success",
        "artifact": {
            "type": "video/mp4",
            "relative_path": rel_mp4,
            "width": CANVAS_W,
            "height": CANVAS_H,
            "fps": FPS,
            "frames": TOTAL_FRAMES,
            "duration_sec": round(DURATION_SEC, 3),
            "has_audio": audio_path is not None,
        },
        "qa": {
            "keyframes_relative_path": rel_qa,
        },
        "metadata": {
            "input_photo_count": n_photos,
            "slot_chars": slot_chars,
            "beats": BEATS,
        },
        "checks": {
            "glyph_coverage": "ok" if all_glyph_ok else "partial",
            "external_network_urls": 0,
        },
        "visual_review": "not_performed",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Horizontal Filmstrip Album (v07) offline renderer.")
    parser.add_argument("--out", required=True, help="Output directory inside workspace.")
    parser.add_argument("--config-json", dest="config_json", default=None, help="JSON config string.")
    parser.add_argument("--config", dest="config_path", default=None, help="Optional JSON config file or '-' for stdin.")
    args = parser.parse_args()

    try:
        if args.config_json is not None:
            cfg = json.loads(args.config_json)
        elif args.config_path == "-":
            cfg = json.loads(sys.stdin.read())
        elif args.config_path is not None:
            cfg = json.loads(Path(args.config_path).read_text(encoding="utf-8"))
        else:
            raise RenderError("MISSING_CONFIG", "No --config-json provided.", "Pass task parameters via --config-json '<json>'.")
        if not isinstance(cfg, dict):
            raise RenderError("INVALID_CONFIG", "Config root must be a JSON object.", "Pass a JSON object.")

        result = run_render(cfg, Path(args.out))
        emit_json(result)
        return 0
    except RenderError as err:
        emit_json({"status": "failed", "error": {"code": err.code, "message": err.message, "remedy": err.remedy, "details": err.details}})
        return 1
    except json.JSONDecodeError as exc:
        emit_json(
            {
                "status": "failed",
                "error": {
                    "code": "INVALID_JSON",
                    "message": f"Invalid JSON in --config-json: {exc}",
                    "remedy": "Ensure valid double-quoted JSON wrapped in single quotes.",
                    "details": {},
                },
            }
        )
        return 1
    except Exception as exc:
        emit_json(
            {
                "status": "failed",
                "error": {
                    "code": "UNEXPECTED_ERROR",
                    "message": str(exc),
                    "remedy": "Verify input paths and config values and retry once.",
                    "details": {"type": type(exc).__name__},
                },
            }
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
