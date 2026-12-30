# 参数与配置说明 · horizontal-filmstrip-album

## 1. JSON 输入字段（`--config-json`）

| 字段 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `photos` | `string[]` | 是 | 无 | 工作区相对路径数组，支持 `1..N` 张照片（兼容 `photo` / `source` 单图字段）。按 `[0,1,2,3,4,5,0,6,7]` 序列排布 9 个相册卡位；不足 8 张时自动循环并错开取景焦点与微缩放。 |
| `text` | `string \| string[]` | 否 | `["S","L","I","D","E","N","O","W"]` | 8～9 组醒目单字（兼容 `letters` / `chars`），每张卡仅提取首个非空白字符（支持中英文）。 |
| `palette` | `string[]` | 否 | 8 色冷暖亮色组 | 每张卡的大字主色（`#RRGGBB`），含冰蓝、金黄、桃橘、薄荷绿、玫粉、浅天蓝、琥珀、水青；渲染时按局部画面亮度自动增强对比度。 |
| `font_style` | `string` | 否 | `"bold"` | 拉丁字体风格：`"bold"`（`Inter-ExtraBold.ttf`）或 `"condensed"`（`Oswald-Bold.ttf`）；中文自动切换 `NotoSansSC-Bold.ttf`。 |
| `focus` | `[number, number][]` | 否 | 自动聚焦 | 可选各卡位取景焦点归一化坐标 `[fx, fy]`（`0.0~1.0`），用于微调人像构图重心。 |
| `audio_mode` | `string` | 否 | `"reference"` | 音频策略：`"reference"` 优先使用 `bgm_path` 或随包 `assets/reference.m4a`，缺失时自动输出干净无声 MP4（`-an`）；设为 `"mute"` / `"silent"` 强制无声。严禁程序合成电子配乐。 |
| `bgm_path` | `string` | 否 | `null` | 可选本地音频文件相对路径（兼容 `bgm`），仅在 `audio_mode` 非静音时混流。 |

## 2. 节奏与版式规格

- **画布尺寸**：`720×1280`（9:16），纯黑 `#000000` 上下大幅留白画廊底板。
- **时基与拍点**：`30 fps`，`242` 帧（`8.067` 秒）。开场 `3` 帧入画，8 个横滑拍点精准落在第 `6 / 37 / 68 / 99 / 130 / 161 / 192 / 223` 帧，每次横滑持续 `7` 帧（五次平滑曲线 `quintic_ease`）。
- **卡位尺寸变化**：9 张竖卡采用高矮宽窄错落排版（宽 `424–524px`、高 `636–796px`，间距 `18px`），居中播放当前卡时左右邻卡自然探入黑边视野，形成胶片画廊连续横滑感。

## 3. 输出规范与 stdout 状态机

- **成品视频**：`<out>/outputs/final.mp4`（`720×1280`，30fps，242 帧，H.264 `yuv420p`，`+faststart`）。
- **内部质检图**：`<out>/work/qa_keyframes.png`（2×3 六帧关键节点联系表，仅限私下核验，严禁发布）。
- **stdout JSON**：
  - 成功（退出码 `0`）：返回 `status: "success"`、`artifact.relative_path`、`qa.keyframes_relative_path`、`checks.glyph_coverage`、`checks.external_network_urls: 0`、`visual_review: "not_performed"`。
  - 失败（退出码 `1`）：返回 `status: "failed"` 及 `error.{code, message, remedy, details}`。

## 4. 常见错误码

| 错误码 | 原因 | 单次修正建议 |
| :--- | :--- | :--- |
| `MISSING_PHOTO` | 未提供照片路径 | 在 `photos` 数组中至少传入 1 张工作区相对路径照片。 |
| `FILE_NOT_FOUND` | 照片或音频文件不存在 | 核对文件已投放至沙箱工作区并改用真实相对路径。 |
| `PHOTO_DECODE_ERROR` | 图片损坏或格式不支持 | 替换为正常 JPG/PNG/WebP 图片后重试一次。 |
| `FFMPEG_NOT_FOUND` | 运行环境缺少 `ffmpeg` | 停止并如实告知用户，不尝试联网安装。 |

## 5. 随包字体与离线许可

- `assets/fonts/Inter-ExtraBold.ttf`（SIL OFL 1.1）
- `assets/fonts/Oswald-Bold.ttf`（SIL OFL 1.1）
- `assets/fonts/NotoSansSC-Bold.ttf`（SIL OFL 1.1，中文粗体字库）
- `assets/fonts/OFL.txt`（SIL Open Font License 1.1 许可全文）
