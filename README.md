# 半音阶口琴动态谱工作流

给一个歌曲文件夹（`1=C` 的简谱 TXT、原曲、伴奏、背景图），在本机离线算出每个音的起止时间，
导出带节奏的 MIDI、逐音变色的双行简谱字幕和成片；还有一个本地校时页可以听、改、增删音符。

全程不联网、不做图片识别：简谱 TXT 是人工准备好的输入，音频分析和字幕渲染都在本机完成。

## 目录结构

```text
harmonica.py      命令入口：auto / review / render；双击时进入桌面窗口
launcher.py       桌面窗口（Tk）：选文件夹、生成视频、打开校时页
workflow.py       auto 总流程：找素材、工程签名、调用定时、写工程、出片
pitch_only.py     紧凑谱解析与逐音定时：音高显著性、拍速/移调估计、起音与时值
auto_align.py     自动对齐：起音候选 × ±36 半音移调上的动态规划
alignment.py      音频特征、分段 DTW 时间映射、移调
features.py       伴奏抵消、Basic Pitch ONNX 特征、拍点估计
quantize.py       把音频定时吸附到 1/8 拍网格和标准时值
subtitles.py      ASS 字幕：双行接棒、逐音扫色、简谱节奏记号；ffmpeg 合成
review.py         本地校时服务（只绑 127.0.0.1）
review_audio.py   校时页用的音频、标注 MIDI、标准时值事件
review.js         review.html  校时页前端
test/             单元测试 test_*.py 与实际歌曲目录
demo/             21 音合成示例（backing.wav / original.wav / melody.txt）
run.cmd           Windows 启动脚本
```

## 数据流（一条命令）

```text
run.cmd auto 歌曲目录
  └─ harmonica.py           解析命令
     └─ workflow.run
        ├─ workflow._assets          找谱、原曲、伴奏、背景图
        ├─ workflow._generate
        │  ├─ pitch_only.align_recordings
        │  │  ├─ read_compact         紧凑谱 → 音名/音高/分行
        │  │  ├─ salience             10 ms 帧 × 59 音高的谐波与谱通量
        │  │  ├─ shared_offset        原曲→伴奏的固定偏移
        │  │  ├─ auto_align.estimate  移调、拍速、逐音起点
        │  │  ├─ note_times           半马尔可夫模型定每个音的起止
        │  │  ├─ features.beat_grid   拍长/相位复核（有 DTW 时）
        │  │  └─ quantize.quantize    吸附拍网格与标准时值
        │  ├─ subtitles.make_ass      notes.json → score.ass
        │  ├─ review_audio.midi_bytes notes.json → melody.mid
        │  └─ subtitles.video         ASS + 伴奏 + 背景 → score.mp4
        └─ review.serve              另一次运行：本地校时页
```

工程目录（默认 `歌曲目录\自动出谱`）里的文件：

| 文件 | 内容 |
| --- | --- |
| `notes.json` | 逐音时间表、拍位、移调、工程签名、人工校时记录 |
| `score.ass` | 双行动态谱字幕 |
| `melody.mid` | 与成片同零点、按标准拍位导出的旋律 MIDI |
| `score.mp4` | 成片（伴奏 + 背景 + 烧录字幕） |
| `review-mixer.json` | 校时页的四路试听音量 |

## 每一步在做什么

1. **找素材**。只扫描歌曲目录顶层。谱是唯一的 `.txt`；伴奏按文件名里的「伴奏 / backing / off vocal / karaoke」识别；原曲按「原曲 / original」识别，否则用剩下的音频；背景图优先名字带「封面 / 背景」的图片，并排除名字带「谱 / tab / score」的扫描件。只有一条音频时，原曲和伴奏用同一份。
2. **读谱**。紧凑谱固定 `1=C`，`#`/`b` 表示升降，`()`/`[]` 表示上下八度，空格和换行只影响分行。
3. **声学特征**。`salience` 用 10 ms 一帧、59 个音高（CO5 起）计算谐波能量和，再取频带能量与谱通量；`shared_offset` 用波形互相关估计原曲到伴奏的固定偏移，偏移为 0 时两者共用一条时间轴。
4. **自动对齐**。`auto_align.estimate` 把谱面每个音的候选起音（谱通量峰）和 −36..+36 半音的移调一起做动态规划，代价里包含音高证据、时间顺序和跨度先验，输出实际移调、拍速和逐音起点。
5. **逐音定时**。`note_times` 在半马尔可夫模型上给每个音选起音和时值：起音用谱通量，时值优先发音时长、其次起音间距，句尾和明确休止单独处理。和另一路声学结果相差超过 0.16 s 的音会进入待听集合。
6. **量化**。`quantize` 把起点吸附到「拍相位 + k/8 拍」的网格，时值取 0.125/0.25/0.375/0.5/0.75/1/1.5/2/3/4/6/8 拍里能放下的最近值，写进 `beat_start`/`beats`。加 `--no-quantize` 可保留原始音频时长。
7. **输出**。`make_ass` 生成字幕：数字、升降号、八度点、减时线/附点/延音线/休止 `0` 分两层绘制，金色副本按音长横向扫过；MIDI 用同一组拍位按 960 tick/拍写出；`video` 用 ffmpeg + libass 把字幕烧到伴奏和背景上。
8. **校时**。`review` 在回环地址起一个小服务，浏览器里可以拖动音块、Shift/Ctrl 多选、整组平移、删除、复制粘贴、Ctrl+滚轮缩放、Alt+滚轮平移；保存时按「逐音编号」或「整表」提交，服务端校验后写回 `notes.json`。下一次 `auto` 会复用保存的校时。

## 命令

```powershell
# 生成或复用工程并出片（双击 run.cmd 等效）
.\run.cmd auto "test\可不可以"

# 只算时间和字幕，不压视频
.\run.cmd auto "test\可不可以" --no-video

# 丢弃保存的校时、重新分析（需确认没有人工改动）
.\run.cmd auto "test\可不可以" --reanalyze

# 打开校时页（--no-browser 只打印地址）
.\run.cmd review "test\可不可以\自动出谱"

# 用已有 notes.json 重出字幕/成片
.\run.cmd render "test\可不可以\自动出谱\notes.json" --video
```

`auto` 还支持 `--bpm`（覆盖检测到的拍速）和 `--source-shift`（覆盖检测到的移调）。

## 工程签名与复用

`notes.json` 里的 `auto_inputs` 记录谱、原曲、伴奏、背景图的文件哈希，以及 `bpm`、`source_shift` 两个覆盖值：

- 完全一致 → 复用保存的逐音时间与人工校时，只重出字幕和视频；
- 输入变了但还没有人工校时 → 自动重算；
- 输入变了且有人工校时 → 报错，要求换一个 `--out` 目录，避免覆盖校时结果。

## 校时页速查

- 拖动音块中间改位置、拖右边缘改时值；位置吸附当前拍格，时值吸附标准值；
- Shift/Ctrl 点选或 Ctrl 拖框多选，拖动任一个整组平移；Delete 删除，Ctrl+C/V 复制粘贴，Ctrl+A 全选本句，Esc 取消；
- Ctrl+滚轮缩放时间轴、Shift+滚轮改纵向高度、Alt+滚轮或 ◀/▶ 平移；「回到本句」回到当前乐句；
- 金色扫色、简谱时值记号、`0` 休止都在字幕里画出；「下载标准节奏 MIDI」导出与成片一致的事件表。

## 依赖

- Python 3.9+，`numpy`、`scipy`、`mido`、`onnxruntime`、`basic-pitch`（`pip install -r requirements.txt`）
- FFmpeg（需要 libass 与 libx264），`run.cmd` 会在常见安装路径里找，也可以用 `FFMPEG` 环境变量指定

## 更多

实现细节（音高显著性、动态规划、半马尔可夫定时、拍网格、ASS 事件、视频合成）见[技术实现说明](技术实现说明.md)。
