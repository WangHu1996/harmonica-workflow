# 巴赫〈萨拉班德〉独奏片段

曲目为巴赫《A 小调长笛帕蒂塔》（BWV 1013）第三乐章〈萨拉班德〉。演奏者为 Scott Goff，MusicNet 曲目编号为 `2204`。

- `original.flac` 从 MusicNet Inspector 发布的真实演奏预览截取 `0.000–9.510` 秒，转存为 16 kHz 单声道 FLAC。片段直接使用独奏音轨。 [录音预览](https://musicnet-inspector.github.io/videos/2204.mp4)
- `melody.txt` 记录开头四个小节的 20 个音高，每两小节写一行。谱面音高取自乐曲前 20 个音，按工作流约定用固定 `1=C` 的紧凑简谱表示。 [MusicNet 曲谱 MIDI](https://zenodo.org/records/5120004/files/musicnet_midis.tar.gz?download=1)
- `reference.csv` 保留 MusicNet 对同一演奏前 20 个音的起止采样位置。测试按原始标注的 44,100 Hz 换算为秒。 [MusicNet 镜像的 2204.csv](https://www.kaggle.com/api/v1/datasets/download/imsparsh/musicnet-dataset/musicnet%2Fmusicnet%2Ftrain_labels%2F2204.csv)
- `out/` 保存默认自动参数生成的工程时间表、MIDI、ASS 字幕、简谱 PNG 和 PDF、动态谱视频。可直接用校准页打开这个输出目录。 [工程 JSON](out/notes.json) · [MIDI](out/melody.mid) · [成片](<out/sarabande 伴奏视频.mp4>)

MusicNet 由 John Thickstun、Zaid Harchaoui 和 Sham M. Kakade 发布，Zenodo 数据集标注为 CC BY 4.0。录音预览由 Jong Wook Kim 制作。 [MusicNet 数据集及许可](https://doi.org/10.5281/zenodo.5120004) · [MusicNet Inspector](https://musicnet-inspector.github.io/)

基准使用默认自动拍速和移调，要求导出的 20 个 MIDI 音高按顺序匹配。起音在 ±50 ms 内的 F1 至少为 90%，起音和收音均在 ±100 ms 内的 F1 至少为 85%。流程输入含旋律谱，因此这项基准衡量的是录音对齐和 MIDI 导出。

原谱为 3/4 拍。当前自动导出采用 4/4，并在本片段检测到约 168 BPM 的细分拍。若想按约 85 BPM 的主拍试听，可在生成时指定 `--bpm 85` 和新的 `--out` 目录。上述基准检查 MIDI 的实际秒数。
