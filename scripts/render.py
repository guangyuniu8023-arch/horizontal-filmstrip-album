#!/usr/bin/env python3
"""Horizontal Filmstrip Album (b5-v07 · 横滑相册) offline video renderer.

Self-contained in-app renderer using Python stdlib, Pillow, NumPy, optional
OpenCV (guarded face-avoidance), and ffmpeg (argv pipe, shell=False).
Supports 1..N arbitrary count of photos and/or video clips mixed freely.
Output: 720x1280 (9:16) @ 30fps, adaptive duration (~1.03s/item; ~3.0s for 1 item),
        H.264 yuv420p +faststart MP4 + 2x3 QA keyframe contact sheet.
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

try:
    import cv2  # type: ignore
except Exception:
    cv2 = None

CANVAS_W = 720
CANVAS_H = 1280
FPS = 30

OPENING_FRAMES = 3
HOLD_FRAMES = 24
SLIDE_FRAMES = 7
STEP_FRAMES = HOLD_FRAMES + SLIDE_FRAMES
POP_DUR = 6
CARD_GAP = 16

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".flv", ".wmv", ".mts", ".m2ts"}

# Alternating narrow vertical card geometries (even w, even h, y_offset) on pure black canvas.
# Narrow widths (~412-452px on 720px canvas) ensure adjacent previous/next cards always peek on edges.
CARD_LAYOUTS: list[tuple[int, int, int]] = [
    (436, 744, -14),
    (412, 656, 24),
    (452, 780, -18),
    (418, 672, 26),
    (446, 764, -12),
    (424, 682, 20),
    (440, 752, -10),
    (416, 652, 22),
]

# Luminous photo-harmonized accent palette matching v07 reference aesthetic
DEFAULT_PALETTE: list[str] = [
    "#ffe259",  # warm gold
    "#4be8ff",  # electric ice-cyan
    "#ff6fa3",  # coral rose
    "#5ef7a8",  # mint jade
    "#fff7dc",  # sunlit cream
    "#68d2ff",  # sky ice
    "#ff9671",  # warm peach
    "#ffe259",  # warm gold
]

DEFAULT_POETIC_PHRASES: list[str] = [
    "晚。风。吹。",
    "城。市。光。",
    "小。日。常。",
    "甜。度。满。",
    "林。林。林。林。",
    "夜。色。蓝。",
    "冬。雪。落。",
    "山。水。间。",
]

PUNCT_ATTACH = set("。，、.,!?！？·…~—")

SKILL_ROOT = Path(__file__).resolve().parent.parent
FONTS_DIR = SKILL_ROOT / "assets" / "fonts"
FONT_BRUSH = FONTS_DIR / "MaShanZheng-Regular.ttf"
FONT_SERIF = FONTS_DIR / "ZCOOLXiaoWei-Regular.ttf"
FONT_FALLBACK = FONTS_DIR / "NotoSerifSC-Bold.ttf"
REF_AUDIO_PATH = SKILL_ROOT / "assets" / "reference.m4a"

_CMAP_CACHE: dict[Path, set[int]] = {}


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


def ease_out_slide(u: float) -> float:
    """Crisp, silky 7-frame smooth ease-out curve for beat-synced horizontal slide."""
    u = max(0.0, min(1.0, u))
    return 1.0 - (1.0 - u) ** 3.2


def quintic_ease(u: float) -> float:
    u = max(0.0, min(1.0, u))
    return u * u * u * (u * (6.0 * u - 15.0) + 10.0)


def pop_spring_scale(u: float) -> float:
    """Snappy spring overshoot curve: 0.20 -> 1.18 -> 1.00."""
    u = max(0.0, min(1.0, u))
    if u < 0.55:
        t = u / 0.55
        e = 1.0 - (1.0 - t) ** 2.4
        return 0.20 + (1.18 - 0.20) * e
    t = (u - 0.55) / 0.45
    e = t * t * (3.0 - 2.0 * t)
    return 1.18 + (1.00 - 1.18) * e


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


def read_ttf_cmap(path: Path) -> set[int]:
    """Read supported Unicode codepoints from a TrueType cmap table using stdlib struct."""
    if path in _CMAP_CACHE:
        return _CMAP_CACHE[path]
    cps: set[int] = set()
    try:
        data = path.read_bytes()
        if len(data) < 12:
            _CMAP_CACHE[path] = cps
            return cps
        num_tables = struct.unpack_from(">H", data, 4)[0]
        cmap_off = 0
        for i in range(num_tables):
            rec = 12 + i * 16
            if rec + 16 > len(data):
                break
            tag = data[rec : rec + 4]
            if tag == b"cmap":
                cmap_off = struct.unpack_from(">I", data, rec + 8)[0]
                break
        if cmap_off and cmap_off + 4 <= len(data):
            nsub = struct.unpack_from(">H", data, cmap_off + 2)[0]
            for i in range(nsub):
                sub_rec = cmap_off + 4 + i * 8
                if sub_rec + 8 > len(data):
                    break
                sub_off = cmap_off + struct.unpack_from(">I", data, sub_rec + 4)[0]
                if sub_off + 2 > len(data):
                    continue
                fmt = struct.unpack_from(">H", data, sub_off)[0]
                if fmt == 4 and sub_off + 14 <= len(data):
                    seg_count = struct.unpack_from(">H", data, sub_off + 6)[0] // 2
                    end_base = sub_off + 14
                    start_base = end_base + seg_count * 2 + 2
                    if start_base + seg_count * 2 <= len(data):
                        for s_idx in range(seg_count):
                            end_c = struct.unpack_from(">H", data, end_base + s_idx * 2)[0]
                            start_c = struct.unpack_from(">H", data, start_base + s_idx * 2)[0]
                            if start_c != 0xFFFF and end_c >= start_c:
                                cps.update(range(start_c, min(end_c + 1, 0x10000)))
                elif fmt == 12 and sub_off + 16 <= len(data):
                    n_groups = struct.unpack_from(">I", data, sub_off + 12)[0]
                    g_base = sub_off + 16
                    for g_idx in range(n_groups):
                        off = g_base + g_idx * 12
                        if off + 12 > len(data):
                            break
                        sc, ec, _ = struct.unpack_from(">III", data, off)
                        if ec >= sc and (ec - sc) < 65536:
                            cps.update(range(sc, ec + 1))
    except Exception:
        pass
    _CMAP_CACHE[path] = cps
    return cps


def get_font_order(font_style: str = "brush") -> list[Path]:
    style = str(font_style or "brush").strip().lower()
    if style in {"serif", "xiaowei"}:
        return [FONT_SERIF, FONT_FALLBACK]
    if style in {"bold", "serif_bold", "heavy"}:
        return [FONT_FALLBACK, FONT_SERIF]
    return [FONT_BRUSH, FONT_SERIF, FONT_FALLBACK]


def select_font_for_token(token: str, size: int, font_style: str = "brush") -> tuple[ImageFont.FreeTypeFont, bool]:
    order = get_font_order(font_style)
    chars = [ch for ch in token if not ch.isspace()]
    for path in order:
        if not path.is_file():
            continue
        cmap = read_ttf_cmap(path)
        if not cmap or all(ord(ch) in cmap for ch in chars):
            try:
                return ImageFont.truetype(str(path), max(14, int(size))), True
            except OSError:
                continue
    for path in order:
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), max(14, int(size))), True
            except OSError:
                continue
    return ImageFont.load_default(), False


def select_fonts_per_char(text: str, size: int, font_style: str = "brush") -> tuple[list[tuple[str, ImageFont.FreeTypeFont]], bool]:
    """Resolve each glyph via TrueType cmap fallback (MaShanZheng -> ZCOOLXiaoWei -> NotoSerifSC)."""
    order = get_font_order(font_style)
    loaded: dict[Path, ImageFont.FreeTypeFont] = {}
    runs: list[tuple[str, ImageFont.FreeTypeFont]] = []
    all_ok = True
    for ch in text:
        chosen_font: ImageFont.FreeTypeFont | None = None
        for path in order:
            if not path.is_file():
                continue
            cmap = read_ttf_cmap(path)
            if ch.isspace() or not cmap or ord(ch) in cmap:
                if path not in loaded:
                    try:
                        loaded[path] = ImageFont.truetype(str(path), max(14, int(size)))
                    except OSError:
                        continue
                chosen_font = loaded[path]
                break
        if chosen_font is None:
            all_ok = False
            chosen_font, _ = select_font_for_token(ch, size, font_style=font_style)
        if runs and runs[-1][1] is chosen_font:
            runs[-1] = (runs[-1][0] + ch, chosen_font)
        else:
            runs.append((ch, chosen_font))
    return runs, all_ok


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


def is_video_path(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_EXTS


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


def apply_subtle_gallery_vignette(rgb_arr: np.ndarray) -> np.ndarray:
    h, w, _ = rgb_arr.shape
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    xn = (xx / max(1, w - 1) - 0.5) * 2.0
    yn = (yy / max(1, h - 1) - 0.5) * 2.0
    edge_v = np.clip(1.0 - 0.07 * np.clip(xn * xn * 0.55 + yn * yn * 0.45 - 0.48, 0.0, 1.0), 0.90, 1.0)
    return np.clip(rgb_arr.astype(np.float32) * edge_v[..., None], 0.0, 255.0).astype(np.uint8)


class VideoCardReader:
    """Streams live cover-cropped RGB24 frames from a video clip via ffmpeg rawvideo pipe."""

    def __init__(self, ffmpeg_bin: str, path: Path, w: int, h: int, focus: tuple[float, float]):
        self.ffmpeg_bin = ffmpeg_bin
        self.path = path
        self.w = w
        self.h = h
        self.focus = focus
        self.frame_bytes = w * h * 3
        self.proc: subprocess.Popen[bytes] | None = None
        self.last_frame: np.ndarray | None = None
        self.first_frame: np.ndarray = self._probe_first_frame()

    def _build_vf(self) -> str:
        fx = float(np.clip(self.focus[0], 0.0, 1.0))
        fy = float(np.clip(self.focus[1], 0.0, 1.0))
        return (
            f"fps={FPS},"
            f"scale={self.w}:{self.h}:force_original_aspect_ratio=increase,"
            f"crop={self.w}:{self.h}:(iw-{self.w})*{fx:.4f}:(ih-{self.h})*{fy:.4f}"
        )

    def _probe_first_frame(self) -> np.ndarray:
        cmd = [
            self.ffmpeg_bin,
            "-loglevel",
            "error",
            "-i",
            str(self.path),
            "-vf",
            self._build_vf(),
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False)
        if res.returncode != 0 or len(res.stdout) < self.frame_bytes:
            raise RenderError(
                "VIDEO_DECODE_ERROR",
                f"Cannot decode video '{self.path.name}'.",
                "Provide a valid MP4/MOV/WebM video file.",
                {"stderr": res.stderr.decode("utf-8", errors="replace")[:300]},
            )
        return np.frombuffer(res.stdout[: self.frame_bytes], dtype=np.uint8).reshape((self.h, self.w, 3)).copy()

    def start(self) -> None:
        if self.proc is not None:
            return
        cmd = [
            self.ffmpeg_bin,
            "-loglevel",
            "error",
            "-stream_loop",
            "-1",
            "-i",
            str(self.path),
            "-vf",
            self._build_vf(),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, shell=False)

    def next_frame(self) -> np.ndarray:
        if self.proc is None:
            self.start()
        assert self.proc is not None and self.proc.stdout is not None
        buf = self.proc.stdout.read(self.frame_bytes)
        if len(buf) == self.frame_bytes:
            arr = np.frombuffer(buf, dtype=np.uint8).reshape((self.h, self.w, 3))
            self.last_frame = arr
            return arr
        return self.last_frame if self.last_frame is not None else self.first_frame

    def close(self) -> None:
        if self.proc is not None:
            try:
                if self.proc.stdout:
                    self.proc.stdout.close()
                self.proc.terminate()
                self.proc.wait(timeout=1.5)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            self.proc = None


def detect_face_norm_box(rgb_arr: np.ndarray) -> tuple[float, float, float, float] | None:
    """Optional guarded OpenCV Haar frontal face detector returning normalized (x0, y0, x1, y1)."""
    if cv2 is None:
        return None
    try:
        gray = cv2.cvtColor(rgb_arr, cv2.COLOR_RGB2GRAY)
        h, w = gray.shape
        for xml_name in ("haarcascade_frontalface_alt2.xml", "haarcascade_frontalface_default.xml"):
            cascade_path = Path(cv2.data.haarcascades) / xml_name
            if not cascade_path.is_file():
                continue
            clf = cv2.CascadeClassifier(str(cascade_path))
            faces = clf.detectMultiScale(gray, scaleFactor=1.08, minNeighbors=4, minSize=(int(w * 0.16), int(h * 0.10)))
            if len(faces) > 0:
                fx, fy, fw, fh = max(faces, key=lambda b: int(b[2]) * int(b[3]))
                return (fx / w, fy / h, (fx + fw) / w, (fy + fh) / h)
        return None
    except Exception:
        return None


def parse_tokens_from_item(item: Any) -> list[str]:
    """Parse a poetic Chinese phrase or token array into 2-6 pop-out units (e.g. '林。林。林。' -> ['林。','林。','林。'])."""
    if isinstance(item, list):
        tokens = [str(x).strip() for x in item if str(x).strip()]
        return tokens[:6] if tokens else ["风。", "光。", "影。"]
    s = str(item or "").strip()
    if not s:
        return ["风。", "光。", "影。"]
    # If explicitly space/slash separated, honor user grouping
    parts = [p.strip() for p in s.replace("/", " ").replace("|", " ").split() if p.strip()]
    if len(parts) >= 2:
        return parts[:6]
    # Split character-by-character, attaching trailing punctuation (e.g. '。') to its preceding char
    tokens: list[str] = []
    for ch in s:
        if ch.isspace():
            continue
        if ch in PUNCT_ATTACH and tokens:
            tokens[-1] += ch
        else:
            tokens.append(ch)
    return tokens[:6] if tokens else ["风。", "光。", "影。"]


def parse_all_card_tokens(cfg: dict[str, Any], n_cards: int) -> list[list[str]]:
    raw = cfg.get("text", cfg.get("texts", cfg.get("captions", cfg.get("phrases"))))
    parsed: list[list[str]] = []
    if isinstance(raw, list) and raw:
        parsed = [parse_tokens_from_item(it) for it in raw]
    elif isinstance(raw, str) and raw.strip():
        # Split multi-card string by newline or semicolon if given
        if "\n" in raw or ";" in raw or "；" in raw:
            segs = [x.strip() for x in raw.replace("；", ";").replace("\n", ";").split(";") if x.strip()]
            parsed = [parse_tokens_from_item(seg) for seg in segs]
        else:
            parsed = [parse_tokens_from_item(raw)]
    if not parsed:
        parsed = [parse_tokens_from_item(p) for p in DEFAULT_POETIC_PHRASES]
    return [parsed[i % len(parsed)] for i in range(n_cards)]


def generate_scatter_positions(pattern_id: int, count: int) -> list[tuple[float, float]]:
    """Return normalized (nx, ny) token centers matching v07's iconic staircase / arc / column cascades."""
    k = max(1, count)
    pts: list[tuple[float, float]] = []
    pid = pattern_id % 6
    if pid == 0:
        # Staircase down-left (iconic v07 '林。林。林。林。' & '小。狗。' diagonal)
        x0, y0 = 0.67, 0.25 if k >= 4 else 0.30
        dx = -0.115 if k <= 4 else -0.095
        dy = 0.125 if k <= 4 else 0.105
        for i in range(k):
            pts.append((x0 + i * dx, y0 + i * dy))
    elif pid == 1:
        # Diagonal down-right cascade (iconic v07 doorway / blue night)
        x0, y0 = 0.25, 0.26 if k >= 4 else 0.32
        dx = 0.13 if k <= 4 else 0.105
        dy = 0.125 if k <= 4 else 0.105
        for i in range(k):
            pts.append((x0 + i * dx, y0 + i * dy))
    elif pid == 2:
        # Gentle rising/shoreline diagonal arc (iconic v07 waves card)
        for i in range(k):
            t = i / max(1, k - 1) if k > 1 else 0.5
            nx = 0.23 + 0.54 * t
            ny = 0.66 - 0.28 * t + 0.045 * math.sin(t * math.pi * 2.0)
            pts.append((nx, ny))
    elif pid == 3:
        # Poetic staggered vertical column (iconic v07 mountain/lake card)
        y0 = 0.22 if k >= 4 else 0.28
        step_y = min(0.15, 0.52 / max(1, k - 1)) if k > 1 else 0.0
        for i in range(k):
            nx = 0.52 + (0.055 if i % 2 == 0 else -0.055)
            ny = y0 + i * step_y
            pts.append((nx, ny))
    elif pid == 4:
        # Upper diagonal drift (keeps lower subject clean)
        for i in range(k):
            t = i / max(1, k - 1) if k > 1 else 0.5
            nx = 0.24 + 0.52 * t
            ny = 0.19 + 0.18 * t + (0.025 if i % 2 else -0.025)
            pts.append((nx, ny))
    else:
        # Lower diagonal staircase (portrait-friendly: stays comfortably below face)
        for i in range(k):
            t = i / max(1, k - 1) if k > 1 else 0.5
            nx = 0.24 + 0.52 * t
            ny = 0.65 + 0.16 * t
            pts.append((nx, ny))
    return [(float(np.clip(x, 0.16, 0.84)), float(np.clip(y, 0.14, 0.86))) for x, y in pts]


def pick_best_positions(
    card_idx: int,
    count: int,
    face_box: tuple[float, float, float, float] | None,
) -> list[tuple[float, float]]:
    preferred = generate_scatter_positions(card_idx, count)
    if face_box is None:
        return preferred
    fx0, fy0, fx1, fy1 = face_box
    pad = 0.05

    def overlap_score(pts: list[tuple[float, float]]) -> int:
        hits = 0
        for nx, ny in pts:
            if (fx0 - pad) <= nx <= (fx1 + pad) and (fy0 - pad) <= ny <= (fy1 + pad):
                hits += 1
        return hits

    if overlap_score(preferred) == 0:
        return preferred
    # Try portrait-safe patterns first (lower staircase, upper drift, side columns)
    candidates = [
        generate_scatter_positions(5, count),
        generate_scatter_positions(4, count),
        generate_scatter_positions(2, count),
        [(0.20, 0.20 + i * 0.14) for i in range(count)],
        [(0.80, 0.20 + i * 0.14) for i in range(count)],
    ]
    best = preferred
    best_s = overlap_score(preferred)
    for cand in candidates:
        s = overlap_score(cand)
        if s < best_s:
            best = cand
            best_s = s
            if best_s == 0:
                break
    return best


def render_token_sprite(
    token: str,
    font_size: int,
    accent_rgb: tuple[int, int, int],
    local_luma: float,
    font_style: str = "brush",
) -> tuple[Image.Image, bool]:
    """Pre-render a crisp 2x-supersampled calligraphic/serif token with soft dark halo & tight '。' kerning."""
    ss = 2
    fs_hi = font_size * ss

    # Separate trailing Chinese period '。' so it sits tightly tucked at bottom-right like v07
    has_cn_dot = len(token) >= 2 and token.endswith("。")
    main_part = token[:-1] if has_cn_dot else token
    runs, ok = select_fonts_per_char(main_part, fs_hi, font_style=font_style)

    probe = Image.new("RGBA", (fs_hi * 5, fs_hi * 3), (0, 0, 0, 0))
    pd = ImageDraw.Draw(probe)
    run_layouts: list[tuple[str, ImageFont.FreeTypeFont, int]] = []
    cur_x = 0
    min_x, min_y, max_x, max_y = 10**9, 10**9, -10**9, -10**9
    for seg, fnt in runs:
        bb = pd.textbbox((cur_x, 0), seg, font=fnt)
        run_layouts.append((seg, fnt, cur_x))
        min_x = min(min_x, bb[0])
        min_y = min(min_y, bb[1])
        max_x = max(max_x, bb[2])
        max_y = max(max_y, bb[3])
        adv = int(round(pd.textlength(seg, font=fnt)))
        cur_x += max(adv, bb[2] - bb[0])
    if not run_layouts:
        min_x = min_y = 0
        max_x = max_y = fs_hi
    mw = max(1, max_x - min_x)
    mh = max(1, max_y - min_y)

    dot_font_hi: ImageFont.FreeTypeFont | None = None
    dot_dx = 0
    dot_w = 0
    bb_d = (0, 0, 0, 0)
    if has_cn_dot:
        dot_font_hi, ok_d = select_font_for_token("。", int(fs_hi * 0.86), font_style=font_style)
        ok = ok and ok_d
        bb_d = pd.textbbox((0, 0), "。", font=dot_font_hi)
        dot_w = max(1, bb_d[2] - bb_d[0])
        dot_dx = int(round(mw * 0.94))

    total_w_hi = mw + (dot_dx - mw + dot_w + int(fs_hi * 0.10) if has_cn_dot else 0)
    total_h_hi = max(mh, int(fs_hi * 1.08))
    pad_hi = 30 * ss
    canvas_w_hi = total_w_hi + pad_hi * 2
    canvas_h_hi = total_h_hi + pad_hi * 2

    ox = pad_hi - min_x
    oy = (canvas_h_hi - mh) // 2 - min_y

    # Auto-contrast tuning: keep luminous poetic hues pure & glowing with crisp soft dark halo
    r, g, b = accent_rgb
    is_brush = str(font_style or "brush").strip().lower() == "brush"
    if local_luma > 0.70:
        fg_rgb = (r, g, b)
        sh_alpha = 246 if is_brush else 235
        blur_r = 4.8 if is_brush else 5.2
        halo_sw = max(2, int(round((2.6 if is_brush else 2.4) * ss)))
    elif local_luma > 0.48:
        fg_rgb = (r, g, b)
        sh_alpha = 218 if is_brush else 205
        blur_r = 4.3 if is_brush else 4.6
        halo_sw = max(2, int(round((2.1 if is_brush else 1.8) * ss)))
    else:
        fg_rgb = (min(255, int(r * 1.05)), min(255, int(g * 1.05)), min(255, int(b * 1.05)))
        sh_alpha = 192 if is_brush else 180
        blur_r = 3.8 if is_brush else 4.0
        halo_sw = max(1, int(round((1.6 if is_brush else 1.4) * ss)))

    def draw_parts(dr: ImageDraw.ImageDraw, fill: tuple[int, int, int, int], dy: int = 0, sw: int = 0) -> None:
        sfill = fill if sw else None
        for seg, fnt, seg_x in run_layouts:
            dr.text((ox + seg_x, oy + dy), seg, font=fnt, fill=fill, stroke_width=sw, stroke_fill=sfill)
        if has_cn_dot and dot_font_hi is not None:
            dx_pos = pad_hi + dot_dx - bb_d[0]
            dy_pos = (canvas_h_hi - mh) // 2 + mh - (bb_d[3] - bb_d[1]) - bb_d[1] + int(fs_hi * 0.04) + dy
            dr.text((dx_pos, dy_pos), "。", font=dot_font_hi, fill=fill, stroke_width=sw, stroke_fill=sfill)

    out_w = max(1, canvas_w_hi // ss)
    out_h = max(1, canvas_h_hi // ss)

    # Crisp soft dark drop shadow / halo layer behind delicate calligraphy strokes
    sh_hi = Image.new("RGBA", (canvas_w_hi, canvas_h_hi), (0, 0, 0, 0))
    draw_parts(ImageDraw.Draw(sh_hi), (4, 6, 12, sh_alpha), dy=2 * ss, sw=halo_sw)
    sh_img = sh_hi.resize((out_w, out_h), Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(radius=blur_r))

    # Pure luminous foreground calligraphy glyph (zero muddy dark stroke)
    fg_hi = Image.new("RGBA", (canvas_w_hi, canvas_h_hi), (0, 0, 0, 0))
    draw_parts(ImageDraw.Draw(fg_hi), (*fg_rgb, 255), dy=0, sw=0)
    fg_img = fg_hi.resize((out_w, out_h), Image.Resampling.LANCZOS)

    combined = Image.new("RGBA", (out_w, out_h), (0, 0, 0, 0))
    combined.alpha_composite(sh_img)
    combined.alpha_composite(fg_img)
    return combined, ok


def alpha_blit_rgba_onto_rgb(dst_rgb: np.ndarray, sprite_rgba: np.ndarray, cx: int, cy: int, alpha_mul: float = 1.0) -> None:
    """Fast in-place numpy alpha blend of an RGBA sprite centered at (cx, cy) onto dst_rgb."""
    sh, sw, _ = sprite_rgba.shape
    dh, dw, _ = dst_rgb.shape
    x0 = cx - sw // 2
    y0 = cy - sh // 2
    x1 = x0 + sw
    y1 = y0 + sh

    sx0 = max(0, -x0)
    sy0 = max(0, -y0)
    dx0 = max(0, x0)
    dy0 = max(0, y0)
    dx1 = min(dw, x1)
    dy1 = min(dh, y1)
    if dx1 <= dx0 or dy1 <= dy0:
        return
    sx1 = sx0 + (dx1 - dx0)
    sy1 = sy0 + (dy1 - dy0)

    src = sprite_rgba[sy0:sy1, sx0:sx1]
    a = (src[..., 3:4].astype(np.float32) / 255.0) * alpha_mul
    dst_slice = dst_rgb[dy0:dy1, dx0:dx1].astype(np.float32)
    blended = dst_slice * (1.0 - a) + src[..., :3].astype(np.float32) * a
    dst_rgb[dy0:dy1, dx0:dx1] = np.clip(blended, 0.0, 255.0).astype(np.uint8)


def blit_card_subpixel(
    frame: np.ndarray,
    card_rgb: np.ndarray,
    screen_x_float: float,
    y0: int,
) -> None:
    """Blit card_rgb onto 720x1280 frame at fractional horizontal coordinate with crisp linear anti-aliasing."""
    ch, cw, _ = card_rgb.shape
    x_floor = int(math.floor(screen_x_float))
    frac = screen_x_float - x_floor

    if frac < 1e-3 or frac > 0.999:
        xi = int(round(screen_x_float))
        dx0 = max(0, xi)
        dx1 = min(CANVAS_W, xi + cw)
        if dx1 <= dx0:
            return
        sx0 = dx0 - xi
        sx1 = sx0 + (dx1 - dx0)
        frame[y0 : y0 + ch, dx0:dx1, :] = card_rgb[:, sx0:sx1, :]
        return

    # Sub-pixel horizontal blend across [x_floor, x_floor + cw]
    # Pixel at dx corresponds to card x = dx - screen_x_float = (dx - x_floor) - frac
    dx0 = max(0, x_floor)
    dx1 = min(CANVAS_W, x_floor + cw + 1)
    if dx1 <= dx0:
        return
    # Pad card with 1 black column on left & right so card edges smoothly anti-alias onto #000000
    padded = np.zeros((ch, cw + 2, 3), dtype=np.float32)
    padded[:, 1 : cw + 1, :] = card_rgb.astype(np.float32)
    idx_left = (dx0 - x_floor)  # maps to padded index: card col = idx_left - 1 -> padded col = idx_left
    idx_right = idx_left + (dx1 - dx0)
    # Linear sample at s = (dx - x_floor) - frac: between floor = (dx - x_floor - 1) and ceil = (dx - x_floor)
    # In padded coords (+1): left_col = dx - x_floor, right_col = dx - x_floor + 1, weight_left = frac, weight_right = 1 - frac
    c_left = padded[:, idx_left:idx_right, :]
    c_right = padded[:, idx_left + 1 : idx_right + 1, :]
    blended = c_left * frac + c_right * (1.0 - frac)
    frame[y0 : y0 + ch, dx0:dx1, :] = np.clip(blended, 0.0, 255.0).astype(np.uint8)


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
        lbl_font = ImageFont.truetype(str(FONT_FALLBACK), 15) if FONT_FALLBACK.is_file() else ImageFont.load_default()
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
        draw.text((x0 + 4, y0 + th + 5), f"f{f_idx:03d} | {t_sec:.2f}s", font=lbl_font, fill=(224, 228, 236))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, format="PNG", optimize=True)


def run_render(cfg: dict[str, Any], out_dir: Path) -> dict[str, Any]:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise RenderError("FFMPEG_NOT_FOUND", "ffmpeg binary is not available.", "Install ffmpeg in the runtime environment.")

    # Resolve 1..N arbitrary count of photos and/or video clips mixed freely
    raw_items = cfg.get("photos", cfg.get("media", cfg.get("items", cfg.get("clips"))))
    item_list: list[str] = []
    if isinstance(raw_items, list):
        item_list = [str(p).strip() for p in raw_items if str(p).strip()]
    elif isinstance(cfg.get("photo"), str) and cfg["photo"].strip():
        item_list = [cfg["photo"].strip()]
    elif isinstance(cfg.get("source"), str) and cfg["source"].strip():
        item_list = [cfg["source"].strip()]
    if not item_list:
        raise RenderError(
            "MISSING_MEDIA",
            "At least one photo or video clip is required.",
            "Pass 1..N workspace-relative image/video paths in `photos` (or `media`).",
        )

    n_cards = len(item_list)
    card_tokens = parse_all_card_tokens(cfg, n_cards)
    raw_font_style = str(cfg.get("font_style", "brush")).strip().lower()
    font_style = raw_font_style if raw_font_style in {"brush", "serif", "xiaowei", "bold", "serif_bold", "heavy"} else "brush"

    raw_palette = cfg.get("palette")
    palette_hex = [DEFAULT_PALETTE[i % len(DEFAULT_PALETTE)] for i in range(n_cards)]
    if isinstance(raw_palette, list) and raw_palette:
        palette_hex = [str(raw_palette[i % len(raw_palette)]) for i in range(n_cards)]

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

    # Timeline calculation: adapts cleanly to 1..N arbitrary items
    if n_cards == 1:
        total_frames = 90  # 3.0s gentle drift + sequential multi-character pop-out
        slide_starts: list[int] = []
        arrive_frames = [3]
    else:
        slide_starts = [OPENING_FRAMES + HOLD_FRAMES + i * STEP_FRAMES for i in range(n_cards - 1)]
        arrive_frames = [3] + [s + SLIDE_FRAMES for s in slide_starts]
        total_frames = slide_starts[-1] + SLIDE_FRAMES + (HOLD_FRAMES + 4)
    duration_sec = total_frames / FPS

    # Prepare cards metadata, strip horizontal coordinates, image arrays / video readers, and pre-rendered token sprites
    cards: list[dict[str, Any]] = []
    video_readers: list[VideoCardReader] = []
    x_cursor = float(CANVAS_W)
    all_glyph_ok = True
    video_count = 0
    photo_count = 0

    try:
        for i, rp in enumerate(item_list):
            p = resolve_input_path(rp, f"photos[{i}]")
            card_w, card_h, y_off = CARD_LAYOUTS[i % len(CARD_LAYOUTS)]
            y0 = max(140, min(CANVAS_H - card_h - 140, (CANVAS_H - card_h) // 2 + y_off))
            fx, fy = user_focuses.get(i, (0.50, 0.42))

            reader: VideoCardReader | None = None
            static_rgb: np.ndarray | None = None
            if is_video_path(p):
                video_count += 1
                reader = VideoCardReader(ffmpeg_bin, p, card_w, card_h, (fx, fy))
                video_readers.append(reader)
                ref_rgb = reader.first_frame
            else:
                photo_count += 1
                try:
                    img = ImageOps.exif_transpose(Image.open(p)).convert("RGB")
                except Exception as exc:
                    raise RenderError(
                        "PHOTO_DECODE_ERROR",
                        f"Cannot decode image '{rp}': {exc}",
                        "Provide valid JPEG/PNG/WebP images or MP4/MOV clips.",
                    )
                cropped = cover_crop(img, card_w, card_h, (fx, fy), zoom=1.0)
                static_rgb = apply_subtle_gallery_vignette(np.asarray(cropped, dtype=np.uint8))
                ref_rgb = static_rgb

            tokens = card_tokens[i]
            face_box = detect_face_norm_box(ref_rgb)
            positions = pick_best_positions(i, len(tokens), face_box)
            accent_rgb = parse_hex_color(palette_hex[i], (255, 226, 89))

            # Calligraphic brush script reads slightly smaller than printed serif; bump ~1.15x (~46-62px)
            base_fs = int(round(card_w * (0.122 if len(tokens) <= 4 else 0.110)))
            if font_style == "brush":
                base_fs = int(round(base_fs * 1.15))
                base_fs = max(46, min(62, base_fs))
            else:
                base_fs = max(44, min(56, base_fs))

            # Pop-out schedule: tokens pop sequentially every 4-5 frames (finishing well before slide)
            arrive_f = arrive_frames[i]
            if n_cards == 1:
                pop_step = 7
                pop_start = 8
            else:
                pop_step = 4 if len(tokens) <= 4 else 3
                pop_start = arrive_f + 1

            token_entries: list[dict[str, Any]] = []
            for t_idx, tok in enumerate(tokens):
                nx, ny = positions[t_idx]
                tx = int(round(nx * card_w))
                ty = int(round(ny * card_h))
                # Measure local luminance around token center
                lx0 = max(0, tx - base_fs)
                lx1 = min(card_w, tx + base_fs)
                ly0 = max(0, ty - base_fs)
                ly1 = min(card_h, ty + base_fs)
                patch = ref_rgb[ly0:ly1, lx0:lx1].astype(np.float32) / 255.0
                loc_luma = float(np.mean(0.299 * patch[..., 0] + 0.587 * patch[..., 1] + 0.114 * patch[..., 2])) if patch.size else 0.35

                sprite_pil, ok = render_token_sprite(tok, base_fs, accent_rgb, loc_luma, font_style=font_style)
                all_glyph_ok = all_glyph_ok and ok
                token_entries.append(
                    {
                        "text": tok,
                        "cx": tx,
                        "cy": ty,
                        "pop_frame": pop_start + t_idx * pop_step,
                        "sprite_pil": sprite_pil,
                        "sprite_np": np.asarray(sprite_pil, dtype=np.uint8),
                    }
                )

            center_x = x_cursor + card_w * 0.5
            cards.append(
                {
                    "idx": i,
                    "x": x_cursor,
                    "center_x": center_x,
                    "w": card_w,
                    "h": card_h,
                    "y0": y0,
                    "static_rgb": static_rgb,
                    "reader": reader,
                    "tokens": token_entries,
                    "vis_start": 10**9,
                    "vis_end": -1,
                }
            )
            x_cursor += card_w + CARD_GAP

        slot_centers = [c["center_x"] for c in cards]

        def camera_center_x(f_idx: int) -> tuple[float, float]:
            alpha = 1.0
            open_dx = 0.0
            if f_idx < OPENING_FRAMES:
                e = quintic_ease(f_idx / float(OPENING_FRAMES))
                alpha = 0.42 + 0.58 * e
                open_dx = (1.0 - e) * 20.0

            if n_cards == 1:
                prog = f_idx / float(max(1, total_frames - 1))
                drift = (prog - 0.5) * 26.0
                return slot_centers[0] + drift + open_dx, alpha

            cx = slot_centers[0]
            active = 0
            in_slide = False
            for idx_s, s0 in enumerate(slide_starts):
                delta = slot_centers[idx_s + 1] - slot_centers[idx_s]
                if f_idx >= s0 + SLIDE_FRAMES:
                    cx += delta
                    active = idx_s + 1
                elif f_idx >= s0:
                    u = (f_idx - s0) / float(SLIDE_FRAMES)
                    cx += delta * ease_out_slide(u)
                    in_slide = True
                    break
                else:
                    break

            if not in_slide and f_idx >= OPENING_FRAMES:
                hold_start = OPENING_FRAMES if active == 0 else slide_starts[active - 1] + SLIDE_FRAMES
                hold_end = slide_starts[active] if active < len(slide_starts) else total_frames
                prog = np.clip((f_idx - hold_start) / float(max(1, hold_end - hold_start)), 0.0, 1.0)
                cx += (prog - 0.5) * 6.0

            return cx + open_dx, alpha

        # Precompute exact visibility window per card so video readers only stay open while on-screen
        cam_track: list[tuple[float, float]] = [camera_center_x(f) for f in range(total_frames)]
        for f_idx, (cx, _) in enumerate(cam_track):
            x_left = cx - CANVAS_W * 0.5
            x_right = x_left + CANVAS_W
            for c in cards:
                if c["x"] + c["w"] > x_left - 2 and c["x"] < x_right + 2:
                    if f_idx < c["vis_start"]:
                        c["vis_start"] = f_idx
                    if f_idx > c["vis_end"]:
                        c["vis_end"] = f_idx

        # Pick 6 evenly spaced QA frames at fully-popped moments across the album
        qa_targets_list: list[int] = []
        if n_cards == 1:
            qa_targets_list = [4, 15, 24, 34, 52, 80]
        else:
            # One representative fully-popped frame per card, sampled across 6 cards
            card_best_frames: list[int] = []
            for i in range(n_cards):
                hold_end = slide_starts[i] - 2 if i < len(slide_starts) else total_frames - 4
                card_best_frames.append(max(arrive_frames[i], hold_end))
            if n_cards >= 6:
                idxs = np.linspace(0, n_cards - 1, 6).round().astype(int).tolist()
                qa_targets_list = [card_best_frames[k] for k in idxs]
            else:
                qa_targets_list = np.linspace(max(6, arrive_frames[0] + 4), total_frames - 4, 6).round().astype(int).tolist()
        qa_targets = set(int(np.clip(f, 0, total_frames - 1)) for f in qa_targets_list)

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

        qa_frames: list[tuple[int, float, np.ndarray]] = []
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, shell=False)
        assert proc.stdin is not None
        try:
            for f_idx in range(total_frames):
                cx, alpha = cam_track[f_idx]
                x_left = cx - CANVAS_W * 0.5
                x_right = x_left + CANVAS_W

                frame = np.zeros((CANVAS_H, CANVAS_W, 3), dtype=np.uint8)

                for c in cards:
                    reader: VideoCardReader | None = c["reader"]
                    if f_idx < c["vis_start"] or f_idx > c["vis_end"]:
                        if reader is not None and f_idx > c["vis_end"]:
                            reader.close()
                        continue
                    if c["x"] + c["w"] <= x_left - 2 or c["x"] >= x_right + 2:
                        continue

                    if reader is not None:
                        base_rgb = reader.next_frame().copy()
                    else:
                        base_rgb = c["static_rgb"].copy()

                    # Overlay popped-out Chinese calligraphy tokens with snappy spring animation
                    for tok in c["tokens"]:
                        age = f_idx - tok["pop_frame"]
                        if age < 0:
                            continue
                        if age >= POP_DUR:
                            alpha_blit_rgba_onto_rgb(base_rgb, tok["sprite_np"], tok["cx"], tok["cy"], 1.0)
                        else:
                            u = (age + 1) / float(POP_DUR)
                            sc = pop_spring_scale(u)
                            fade = min(1.0, (age + 1) / 2.2)
                            sp_pil: Image.Image = tok["sprite_pil"]
                            nw = max(2, int(round(sp_pil.width * sc)))
                            nh = max(2, int(round(sp_pil.height * sc)))
                            scaled = np.asarray(sp_pil.resize((nw, nh), Image.Resampling.BILINEAR), dtype=np.uint8)
                            alpha_blit_rgba_onto_rgb(base_rgb, scaled, tok["cx"], tok["cy"], fade)

                    blit_card_subpixel(frame, base_rgb, c["x"] - x_left, c["y0"])

                if alpha < 0.999:
                    frame = np.clip(frame.astype(np.float32) * alpha, 0.0, 255.0).astype(np.uint8)

                proc.stdin.write(np.ascontiguousarray(frame).tobytes())
                if f_idx in qa_targets:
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
    finally:
        for vr in video_readers:
            vr.close()

    qa_frames.sort(key=lambda item: item[0])
    # Ensure exactly 6 QA tiles even if total_frames was small
    while len(qa_frames) < 6 and qa_frames:
        qa_frames.append(qa_frames[-1])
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
            "frames": total_frames,
            "duration_sec": round(duration_sec, 3),
            "has_audio": audio_path is not None,
        },
        "qa": {
            "keyframes_relative_path": rel_qa,
        },
        "metadata": {
            "input_count": n_cards,
            "photo_count": photo_count,
            "video_count": video_count,
            "font_style": font_style,
            "card_tokens": card_tokens,
            "slide_starts": slide_starts,
        },
        "checks": {
            "glyph_coverage": "ok" if all_glyph_ok else "partial",
            "external_network_urls": 0,
        },
        "visual_review": "not_performed",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Horizontal Filmstrip Album (b5-v07) offline renderer.")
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
