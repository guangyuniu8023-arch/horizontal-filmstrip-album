# horizontal-filmstrip-album (横滑相册)

In-app Agent skill: pitch-black vertical gallery filmstrip with varied-size photo cards sliding smoothly on 8 crisp beats (`720×1280`, 30fps, 8.07s H.264 MP4) and color-coordinated bold accent characters.

- **Effect ID**: `b5-v07`
- **Output**: MP4 `720×1280` (9:16) · 30fps · 242 frames (`8.067s`) · H.264 `yuv420p`
- **Multi-Photo Friendly**: Gracefully accepts `1..N` photos (auto-cycling with varied focus crops when fewer than 8 photos are supplied).
- **In-App Compliant**: 100% offline deterministic rendering (Python stdlib + Pillow + NumPy + ffmpeg), bundled OFL fonts, zero external APIs or runtime downloads, zero synthesized BGM.

## Quick Usage

See [SKILL.md](SKILL.md) for the full in-app execution contract and [references/params.md](references/params.md) for all JSON parameters.

```bash
python3 scripts/render.py --out work_album --config-json '{"photos":["input1.jpg","input2.jpg"],"text":["V","I","E","W","D","U","S","K"]}'
```

## License

MIT (see [LICENSE](LICENSE); bundled fonts licensed under SIL OFL 1.1 in `assets/fonts/OFL.txt`).
