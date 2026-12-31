# 参数与配置说明 · horizontal-filmstrip-album

## 1. JSON 输入字段（`--config-json`）

| 字段 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `photos` | `string[]` | 是 | 无 | 工作区相对路径数组，**支持任意 `1..N` 条照片与/或视频片段混传**（兼容别名 `media` / `items` / `clips` / `photo` / `source`）。视频通过 `ffmpeg` 实时逐帧解码并在横滑卡内流畅播放。 |
| `text` | `string[] \| string[][]` | 否 | 诗意中文词组 | 每卡 1 组中文短词（建议 3～5 字或带句号 `。` 的单字节奏组，如 `"晚。风。吹。"`、`"林。林。林。林。"`、`"城。市。光。"`；兼容别名 `texts` / `captions` / `phrases`）。自动切分为多个独立弹字单元逐字弹出。 |
| `palette` | `string[]` | 否 | 8 色明快亮色组 | 每卡汉字主色（`#RRGGBB`），含暖金 `#ffe259`、冰青 `#4be8ff`、珊瑚粉 `#ff6fa3`、薄荷绿 `#5ef7a8`、日光米白 `#fff7dc` 等；自动按背景局部明度加暗晕/微描边保可读。 |
| `font_style` | `string` | 否 | `"brush"` | `"brush"`（默认）优先 `MaShanZheng-Regular.ttf`（马善政毛笔手写体，逐字检查 TrueType `cmap`，缺字自动平滑回退 `ZCOOLXiaoWei-Regular.ttf` → `NotoSerifSC-Bold.ttf`）；`"serif"` 优先 `ZCOOLXiaoWei-Regular.ttf`（站酷小薇文艺衬线体）；`"bold"` 优先 `NotoSerifSC-Bold.ttf`。 |
| `focus` | `[number, number][]` | 否 | 自动聚焦 `[0.5, 0.42]` | 可选各卡取景焦点归一化坐标 `[fx, fy]`（`0.0~1.0`）。 |
| `audio_mode` | `string` | 否 | `"reference"` | 音频策略：`"reference"` 优先使用 `bgm_path` 或随包 `assets/reference.m4a`，无配乐时输出干净无声 MP4（`-an`）；`"mute"` 强制无声。 |
| `bgm_path` | `string` | 否 | `null` | 可选本地音频相对路径（兼容 `bgm`）。 |

## 2. 节奏、版式与多字弹出规格

- **画布与版式**：`720×1280`（9:16），纯黑 `#000000` 上下大幅留白；窄竖卡宽 `412–452px`、高 `652–780px`、纵向错位 `-18~+26px`、卡间距 `16px`，当前卡居中时左右邻卡边缘自然可见。
- **自适应时长**：`30 fps`，仅 1 条素材时渲染 `90` 帧（`3.0s`）；`N ≥ 2` 条素材时开场 `3` 帧，每卡驻留 `24` 帧 + `7` 帧缓出横滑（`31` 帧/卡），末卡补 `4` 帧停顿（5 条约 `5.17s`，8 条约 `8.27s`，15 条约 `15.50s`）。
- **逐字弹出动画**：每卡 3～5 个汉字单元每隔 `3–4` 帧依次以 `0.20 → 1.18 → 1.00` 弹性缩放 + 渐显弹出，轮换 6 种阶梯/斜向/弧线/竖排错落走位，并结合可选人脸检测避开五官。

## 3. 输出规范与 stdout 状态机

- **成品视频**：`<out>/outputs/final.mp4`（`720×1280`，30fps，H.264 `yuv420p`，`+faststart`）。
- **内部质检图**：`<out>/work/qa_keyframes.png`（2×3 六帧联系表，仅限私下核验，严禁发布）。
- **stdout JSON**：成功返回 `status: "success"`、`artifact`、`qa.keyframes_relative_path`、`metadata.{input_count, photo_count, video_count, card_tokens}`、`checks.{glyph_coverage, external_network_urls: 0}`、`visual_review: "not_performed"`；失败返回 `status: "failed"` 及 `error.{code, message, remedy, details}`。

## 4. 常见错误码

| 错误码 | 原因 | 单次修正建议 |
| :--- | :--- | :--- |
| `MISSING_MEDIA` | 未提供图片或视频路径 | 在 `photos` 数组中至少传入 1 条工作区相对路径素材。 |
| `FILE_NOT_FOUND` | 素材或音频文件不存在 | 核对文件已投放至沙箱工作区并改用真实相对路径。 |
| `PHOTO_DECODE_ERROR` / `VIDEO_DECODE_ERROR` | 图片或视频损坏/格式不支持 | 替换为正常 JPG/PNG/WebP 或 MP4/MOV 后重试一次。 |
| `FFMPEG_NOT_FOUND` | 运行环境缺少 `ffmpeg` | 停止并如实告知用户，不尝试联网安装。 |

## 5. 随包字体与离线许可

- `assets/fonts/MaShanZheng-Regular.ttf`（SIL OFL 1.1，马善政毛笔楷书手写体，默认主字体）
- `assets/fonts/ZCOOLXiaoWei-Regular.ttf`（SIL OFL 1.1，站酷小薇文艺中文衬线体，可选字体及第一顺位补字）
- `assets/fonts/NotoSerifSC-Bold.ttf`（SIL OFL 1.1，思源宋体兜底补字与加粗体）
- `assets/fonts/OFL.txt`（SIL Open Font License 1.1 许可全文）
