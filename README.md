# horizontal-filmstrip-album (横滑相册)

In-app Agent skill: pitch-black vertical gallery filmstrip (`720×1280`, 30fps, adaptive duration H.264 MP4) with alternating narrow vertical cards, crisp 7-frame ease-out horizontal slides, and sequential multi-character Chinese serif pop-out choreography (`ZCOOLXiaoWei-Regular` + `NotoSerifSC-Bold`).

- **Effect ID**: `b5-v07`
- **Output**: MP4 `720×1280` (9:16) · 30fps · adaptive duration (~1.03s/item; ~3.0s for 1 item) · H.264 `yuv420p`
- **1..N Mixed Media**: Accepts any arbitrary count (`1..N`) of photos AND/OR video clips mixed freely; video cards play live motion inside the sliding filmstrip.
- **In-App Compliant**: 100% offline deterministic rendering (Python stdlib + Pillow + NumPy + optional guarded OpenCV + ffmpeg), bundled OFL fonts, zero external APIs or runtime downloads, clean silent default.

## Quick Usage

See [SKILL.md](SKILL.md) for the full in-app execution contract and [references/params.md](references/params.md) for all JSON parameters.

```bash
python3 scripts/render.py --out work_album --config-json '{"photos":["clip1.mp4","street.jpg","dog.jpg"],"text":["夜。色。柔。","城。市。光。","小。狗。乖。"]}'
```

## License

MIT (see [LICENSE](LICENSE); bundled fonts licensed under SIL OFL 1.1 in `assets/fonts/OFL.txt`).
