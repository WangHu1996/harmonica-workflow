# 校准页 MIDI 音色采样

试听采样取自 Frank Wen 的 FluidR3 GM SoundFont，经 MIDI.js Soundfonts 项目预渲染。该预渲染版本以 CC BY 3.0 US 发布。 [采样来源](https://github.com/gleitz/midi-js-soundfonts/tree/gh-pages/FluidR3_GM) · [许可](https://creativecommons.org/licenses/by/3.0/us/)

每个编号对应 `exports/midi.py` 中的 General MIDI Program。每个文件依次包含 C1 至 C8 八个音，各保留两秒。采样转为 22,050 Hz 单声道并调整响度，持续乐器的循环点经过短交叉淡化。浏览器按选定音色从本机校准服务加载采样。 [音色定义](../../../exports/midi.py)

`22.mp3` 在网页显示为「口琴2」。「口琴1」沿用旧版，以三角波与二次正弦泛音实时合成。
