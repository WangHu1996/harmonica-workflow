# Basic Pitch ONNX 模型

`nmp.onnx` 来自 Spotify Basic Pitch v0.4.0，提交 `9991303bba609a3b93089d13ec80d1d495083596`。文件与该版本 Python 安装包中的模型逐字节一致。 [上游模型](https://github.com/spotify/basic-pitch/blob/9991303bba609a3b93089d13ec80d1d495083596/basic_pitch/saved_models/icassp_2022/nmp.onnx)

- 上游路径为 `basic_pitch/saved_models/icassp_2022/nmp.onnx`。
- 文件大小为 230,444 字节，SHA-256 为 `2c3c1d144bfa61ad236e92e169c13535c880469a12a047d4e73451f2c059a0ec`。
- 版权所有 © 2022 Spotify AB，按 Apache License 2.0 分发，附上游许可和声明。 [LICENSE](LICENSE) · [NOTICE](NOTICE)

工程从本目录读取模型，在 ONNX Runtime 的 CPU 后端上离线推理。更新模型时同步更新来源与校验值，并用 `test_pipeline.py` 验证《萨拉班德》的音高和起止时间。
