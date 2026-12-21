# 语音识别的运行环境和模型来源

识别优先使用已启用的本地 GPT-SoVITS Pro Plus／V4 的 Python。Vocalis 提交前检查所选引擎、设备与精度，按实际可用环境启动自己的识别 worker。此过程无需启动 WebUI。

如果本地环境无法满足请求，可在「设置 → 工具与组件」导入 Vocalis ASR 运行组件 ZIP 作为备用。组件安装状态与模型就绪状态分别显示。模型可来自 GPT-SoVITS 原生目录、现有 Hugging Face 快照或用户导入的目录。

Windows x64 离线运行包使用 CPU。Faster Whisper 可选 CPU／int8，达摩 FunASR 使用 CPU／float32。包中保留 Faster Whisper 自带的 VAD 资源，默认识别权重另行登记。

- 启用本地 Pro Plus／V4 来源后，Vocalis 读取该目录的原生识别模型配置。Faster Whisper 使用 `tools/asr/models/faster-whisper-large-v3`。首版达摩中文适配 Paraformer、FSMN VAD 和 CT-Transformer 标点的 `v2.0.4` 资源。
- 原生模型缺文件时，可核对下载大小和固定目标路径，再确认补齐。完整文件先暂存在目标盘，核对后发布。原目录中已有的文件继续保留。遇到不可读或损坏的旧文件时，界面显示其路径。
- 「使用已有 HF 缓存」接受缓存位置或 `Systran/faster-whisper-large-v3` 的实际快照。Vocalis 存储快照绝对路径。清理缓存或移动目录后，应在这里重新定位。
- 「导入其他 ASR 模型」登记兼容的本地 CTranslate2 Whisper 或达摩中文模型目录。数据集打标和参考转写都可以选用登记的模型。没有设置 GPT-SoVITS 的电脑也可以使用。

识别任务冻结实际 Python、设备、精度和模型路径，任务日志记录这些值。运行时通过同一后台适配器离线加载，模型路径失效时报告具体缺项。数据集结果保持 UTF-8 的 `音频路径|说话人|语言|文本` 格式，音频路径指向实际文件。参考转写只生成对应参考条目的候选文本，由用户确认采用。
