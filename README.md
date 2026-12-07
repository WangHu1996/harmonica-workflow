# 半音阶口琴动态谱工作流

给一个歌曲文件夹（`1=C` 的简谱 TXT、原曲、伴奏、背景图），在本机离线算出每个音的起止时间，
导出带节奏的 MIDI、逐音变色的双行简谱字幕和成片；还有一个本地校时页可以听、改、增删音符。

全程不联网、不做图片识别：简谱 TXT 是人工准备好的输入，音频分析和字幕渲染都在本机完成。

## 目录结构

Python 源码集中在 `src\`；`run.cmd` 会从那里启动，测试用 `python -m unittest discover -s test`。

```text
harmonica.py      命令入口：auto / review / render；双击时进入桌面窗口
launcher.py       桌面窗口（Tk）：选素材与输出目录、生成动态谱/视频/简谱、进度条
workflow.py       auto 总流程：找素材、工程签名、调用定时、写工程、出片
pitch_only.py     紧凑谱解析与逐音定时：音高显著性、拍速/移调估计、起音与时值
auto_align.py     自动对齐：起音候选 × ±36 半音移调上的动态规划
alignment.py      音频特征、分段 DTW 时间映射、移调
features.py       伴奏抵消、Basic Pitch ONNX 特征、拍点估计
quantize.py       把音频定时吸附到 1/8 拍网格和标准时值
subtitles.py      ASS 字幕：双行接棒、逐音扫色、简谱节奏记号；ffmpeg 合成
jianpu.py         按时间表导出可打印的简谱（A4 分页 PNG）
review.py         本地校时服务（只绑 127.0.0.1）
review_audio.py   校时页用的音频、标注 MIDI、标准时值事件
review.js         review.html  校时页前端
test/             单元测试 test_*.py 与实际歌曲目录
demo/sarabande/   真实长笛录音基准及 out/ 中的生成结果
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
  （单独命令）jianpu.render_file       notes.json → 简谱_1.png …
```

工程目录（默认 `歌曲目录\自动出谱`）里的文件：

| 文件 | 内容 |
| --- | --- |
| `notes.json` | 逐音时间表、拍位、移调、工程签名、乐句及整曲校准状态 |
| `notes.csv` | 点击桌面窗口 MIDI 行的「导出 CSV」时，根据最新保存的 JSON 导出，可直接用 Excel 打开 |
| `score.ass` | 双行动态谱字幕 |
| `melody.mid` | 与成片同零点、按标准拍位导出的旋律 MIDI |
| `score.mp4` | 成片（伴奏 + 背景 + 烧录字幕） |
| `score_recording.mp4` | 录音版成片（口琴录音 + 背景 + 字幕） |
| `简谱_1.png` … | 练习用简谱，A4 分页 PNG |
| `score_alpha.mov` | 透明底的纯谱子通道（ProRes 4444 + alpha，给剪辑软件叠背景用） |
| `score_alpha.webm` | 同一通道的 VP9 小体积预览 |
| `score_alpha_frames/` | 透明 PNG 序列（AE 勾 “PNG Sequence” 导入，体积最小） |
| `review-mixer.json` | 校时页的四路试听音量 |

## 每一步在做什么

1. **找素材**。只扫描歌曲目录顶层。谱是唯一的 `.txt`；伴奏按文件名里的「伴奏 / backing / off vocal / karaoke」识别；原曲按「原曲 / original」识别，否则用剩下的音频；背景图优先名字带「封面 / 背景」的图片，并排除名字带「谱 / tab / score」的扫描件。只有一条音频时，原曲和伴奏用同一份。
2. **读谱**。紧凑谱固定 `1=C`，`#`/`b` 表示升降，`()`/`[]` 表示低、高八度，每行是一句。
3. **声学特征**。`salience` 用 10 ms 一帧、59 个音高（CO5 起）计算谐波能量和，再取频带能量与谱通量；`shared_offset` 用波形互相关估计原曲到伴奏的固定偏移，偏移为 0 时两者共用一条时间轴。
4. **自动对齐**。`auto_align.estimate` 把谱面每个音的候选起音（谱通量峰）和 −36..+36 半音的移调一起做动态规划，代价里包含音高证据、时间顺序和跨度先验，输出实际移调、拍速和逐音起点。
5. **逐音定时**。`note_times` 在半马尔可夫模型上给每个音选起音和时值：起音用谱通量，时值优先发音时长、其次起音间距，句尾和明确休止单独处理。
6. **量化**。`quantize` 把起点吸附到「拍相位 + k/8 拍」的网格，时值取 0.125/0.25/0.375/0.5/0.75/1/1.5/2/3/4/6/8 拍里能放下的最近值，写进 `beat_start`/`beats`。加 `--no-quantize` 可保留原始音频时长。
7. **输出**。`make_ass` 生成字幕：数字、升降号、八度点、减时线/附点/延音线/休止 `0` 分两层绘制，金色副本按音长横向扫过；MIDI 用同一组拍位按 960 tick/拍写出；`video` 用 ffmpeg + libass 把字幕烧到伴奏和背景上。
8. **校时**。`review` 在回环地址起一个小服务，浏览器里可以拖动音块、Shift/Ctrl 多选、整组平移、删除、复制粘贴、Ctrl+滚轮缩放、Alt+滚轮平移；保存时按「逐音编号」或「整表」提交，服务端校验后写回 `notes.json`。下一次 `auto` 会复用 JSON 中保存的校时。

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

# 导出透明纯谱子通道：PNG 序列 / ProRes 4444 / VP9 预览，任选其一或组合
.\run.cmd render "local\可不可以\自动出谱\notes.json" --alpha-png
.\run.cmd render "local\可不可以\自动出谱\notes.json" --alpha --alpha-preview

# 用动态视频做背景（不加 --background-video 时仍按原来的图片逻辑）
.\run.cmd auto "local\可不可以" --background-video "local\背景.mp4" --fps 60 --size 3840x2160

# 用口琴录音当音轨出一版（谱子、时间都不变，只是换声音）
.\run.cmd auto "local\可不可以" --record "可不可以录音 .mp3"

# 导出练习用简谱（每个小节按 4/4 分页，PNG 落在工程目录）
.\run.cmd jianpu "local\可不可以\自动出谱"
```

`auto` 还支持 `--bpm`（覆盖检测到的拍速）和 `--source-shift`（覆盖检测到的移调）。

## 桌面窗口

双击 `run.cmd`（或把歌曲文件夹拖到 `run.cmd` 上）打开窗口。不带参数时用 `pythonw` 启动，不会留一个黑色控制台窗口；带参数时仍在当前控制台里跑命令行。文件对话框默认从工程目录打开，窗口按系统 DPI 渲染，125%/150% 缩放下不会跳变：

- 上半部分可以只选歌曲文件夹，也可以单独指定谱子、原曲、伴奏；原曲本身带伴奏（纯音乐）时勾「纯音乐（原曲自带伴奏）」，勾选后伴奏框会置灰并自动填成原曲路径；
  选好文件夹后会自动识别并预填谱子、原曲、伴奏；
- 输出目录留空时用「歌曲文件夹\自动出谱」，点「用默认输出目录」可以直接填回；
- 三个生成按钮：**生成动态谱（MIDI）** 只算时间、字幕和 MIDI；**生成伴奏视频** 再压成片；**生成简谱** 用已有
  `notes.json` 导出 A4 简谱；「校准 MIDI」打开本地校时页；下面一排「打开伴奏视频 / 打开录音视频 / 打开简谱 / 打开输出目录 / 打开歌曲目录」用系统关联程序直接打开（视频进播放器、目录进资源管理器）；
- 「录音（口琴）」留空或文件不存在时，「生成录音视频」按钮是灰的；选好文件夹会自动找名字带「录音 / record / take / 演奏」的音频；
- 目标目录已有成片、时间表或简谱时，会先弹窗确认是否覆盖；
- 进度条按阶段显示百分比（找素材 → 分析音频 → 逐音时间 → 字幕 → MIDI → 压制），日志在下方实时输出。

## 真实录音基准

`demo/sarabande` 收录巴赫《A 小调长笛帕蒂塔》（BWV 1013）〈萨拉班德〉开头约 9.5 秒的独奏录音，`demo/sarabande/out` 保存生成的工程、MIDI、简谱和视频。测试从录音和 20 音的简谱重新生成 MIDI，再用独立的 MusicNet 标注检查音高和起止时间。 [片段来源及基准说明](demo/sarabande/README.md)

```powershell
.\run.cmd review .\demo\sarabande\out
.\run.cmd auto .\demo\sarabande --out .\demo\sarabande\out --export jianpu
python -m unittest discover -s test -p test_pipeline.py -v
```

## 用人工定稿改善自动 MIDI

新歌第一次点 **生成动态谱（MIDI）** 时，会使用从四首人工定稿统计出的拍位和音长分布。在节拍稳定、起音集中在半拍附近的曲子里，程序用它修正声学起音的细碎偏差。节拍较弱或细分较多时保留原有量化。已有校准工程继续使用保存的时间。

积累新定稿后，可以从仓库根目录运行逐曲留一验证。每轮用其余歌曲估计分布，再从待测歌曲的音频和 TXT 重新生成 MIDI，和该曲定稿比较。脚本只读取标记为「已校准」、且导出的 MIDI 与工程一致的歌曲；发现两份定稿不一致会提示核对。

```powershell
.\run.cmd evaluate local
```

要用全部定稿更新默认统计文件，在同一命令末尾加 `--save-profile src\rhythm_profile.json`。统计文件仅包含各类拍位和音长的频率及歌曲数。原有歌曲若需试听新算法，可以给 `auto` 指定新的 `--out` 目录。

## 工程签名与复用

`notes.json` 里的 `auto_inputs` 记录谱、原曲、伴奏、背景图的文件哈希，以及 `bpm`、`source_shift` 两个覆盖值：

- 完全一致 → 复用保存的逐音时间与人工校时，只重出字幕和视频；
- 输入变了但还没有人工校时 → 自动重算；
- 输入变了且有人工校时 → 报错，要求换一个 `--out` 目录，避免覆盖校时结果。

## 练习用简谱

`jianpu` 把同一份 `beat_start`/`beats` 排成标准简谱：按小节分组、从第一个音所在的小节开始，短音画减时线、附点写在小圆里、长音用延音线、空隙补 `0` 休止，跨小节的长音拆成两段并画连音线；每行左侧标小节号，页眉写实际调号（`1 = C` 再按检测到的移调换算，例如原曲高一个半音就是 `1 = #C`）、速度和拍号。输出是 A4 分页 PNG（`简谱_1.png`、`简谱_2.png`…），可以直接打印，也可以配合伴奏之外的口琴练习使用。

## 校时页速查

- 拖动音块中间改位置、拖右边缘改时值；位置吸附当前拍格，时值吸附标准值；
- Shift/Ctrl 点选或 Ctrl 拖框多选，拖动任一个整组平移；Delete 删除，Ctrl+C/V 复制粘贴，Ctrl+A 全选本句，Esc 取消，空格播放/暂停；
- Ctrl+滚轮缩放时间轴、Shift+滚轮改纵向高度、Alt+滚轮或 ◀/▶ 平移；「回到本句」回到当前乐句；
- 金色扫色、简谱时值记号、`0` 休止都在字幕里画出；「下载标准节奏 MIDI」导出与成片一致的事件表。

## 依赖

- Python 3.9+，`numpy`、`scipy`、`mido`、`onnxruntime`、`basic-pitch`（`pip install -r requirements.txt`）
- FFmpeg（需要 libass 与 libx264），`run.cmd` 会在常见安装路径里找，也可以用 `FFMPEG` 环境变量指定

## 更多

实现细节（音高显著性、动态规划、半马尔可夫定时、拍网格、ASS 事件、视频合成）见[技术实现说明](技术实现说明.md)。

## 当前版本要点

### 界面（`run.cmd` 无参数）
- 按工作流分六块，每块一枚指示灯：**MIDI / 校准 / 简谱 / 伴奏视频 / 录音视频 / 字幕通道**；
  未完成 ○ 灰、进行中 ● 橙色呼吸、完成 ● 绿。
- 主窗口的「校准 MIDI」和「乐句练习」是并列入口。生成 MIDI 后可以校准，确认整曲已校准后可以练习。所有乐句都已确认并保存后，也可以在主窗口确认整曲校准，程序会从当前工程更新 `melody.mid`。
- 简谱拆成 `生成简谱图片` / `生成简谱 PDF`。
- 参数行：字号、帧率、分辨率。
- 铺满行：`铺满（裁切）/ 完整（黑边）/ 拉伸 / 模糊铺底 / 平铺`（默认铺满）、`角标`（默认开）、`样式预览`。
- 一键导出：四个勾选（简谱 / 伴奏视频 / 录音视频 / 字幕通道，默认后三项开），
  顺序与界面一致，每项 0–100% 独立进度，完成后弹提示；运行中按钮与产物相关的「打开…」自动置灰。
- 关闭窗口记住上次歌曲路径（`.last.json`），下次启动自动恢复。

### 命令行
```powershell
.\run.cmd auto "local\可不可以"                 # 分析 + 字幕 + MIDI（不出片）
.\run.cmd auto "local\可不可以" --all           # 全流程：视频 + 简谱 + PNG 序列
.\run.cmd auto "local\可不可以" --export jianpu,alpha   # 只导出指定部分
.\run.cmd auto "local\可不可以" --record "录音.mp3"     # 录音版视频
.\run.cmd render "…\notes.json" --alpha-png --fps 60 --size 2560x1440
.\run.cmd jianpu "…\自动出谱" --pdf
.\run.cmd preview "…\notes.json" --style 大字 --fit 模糊铺底
```
- `--fps 24/25/30/50/60`、`--size WxH` 作用于视频、透明通道与 PNG 序列；
- `--badge` 在成片左上角常驻 `歌名 · ♩=BPM · 1=调`；
- 进度来自 ffmpeg `-progress`，按已编码时长实时换算。

### 校准页
- 自动保存：默认每 10 分钟、保留 20 份（页面顶部可改，0 = 关闭）；
  备份写在工程目录 `backups/notes_YYYYmmdd-HHMMSS.json`；
- 彩色乐句方块在播放进度条上方，两行按时间对齐。点进度线或拖动圆点按秒定位，点方块跳到该句开头。黄色待确认，绿色已确认，在「乐句校准」一行可确认当前句；
- 乐句校准区内可以保存当前句的节奏、套用选中的模板，或删除该模板；
- 波形下方可从默认的「节奏」切换到「音高」。纵轴每格一个半音，按导出的 MIDI 音高排布。纵拖音块改音高，横拖改起音，拖右边缘改时值；
- 「MIDI 音色」默认口琴，可选择 8 种常用乐器。选择同时用于网页的「仅 MIDI」「叠听 MIDI」和导出的 MIDI。网页试听使用本地采样，保存校时会记住这个工程的选择。 [采样来源](src/midi_tones/README.md)
- 「保存校时」可保存部分进度。全部乐句确认后，点「确认整曲已校准」会保存校时并更新 `melody.mid`。改动一个乐句会撤销该句和整曲确认，改动节拍网格或原曲微调会撤销全曲的乐句确认；
- `notes.json` 用 `calibrated_phrases` 保存已确认的乐句编号，用 `calibrated` 保存整曲确认。音符保存音高、谱面标签、乐句和成片时间。有精确拍位时附拍位和拍长，伴奏音高不同时附 `backing_pitch`。工程重新写入时会清理旧字段；
- 选中音可直接 ♭/♯/±8 改音高；插入音符可自定义音高；撤销/重做；
- 复制粘贴不会新增乐句，节奏按实际音长排布；八度用上下点显示。

### 键盘乐句练习

- 校准页和练习页可以带着当前乐句来回切换。选好乐句和速度，听三拍倒数后，用 `1`–`7` 跟着落块按键。音块长度表示标准 MIDI 时值，升降音、八度和移调由谱面决定。
- 练完可回放自己的按键或试听基准，并对照起止时间、漏按、多按和节奏建议。每句的最近一次记录保留在当前页面中。

