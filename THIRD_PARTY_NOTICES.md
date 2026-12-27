# 第三方来源与许可说明

## 本体与资源授权范围

Vocalis Studio 自研程序采用 GNU General Public License v3.0 only（GPL-3.0-only）。完整原文见 LICENSE。Copyright © 2026 Vocalis Studio 贡献者。保留 beiku、格里芬の416、Diderde 和各文件原有署名、版权及许可声明。发布版本的对应源码随相同版本的源代码包提供。

OC 图标、开发与鸣谢头像、默认封面、工具图标、台词和槽位表由各自作者授权随本项目分发，保留原署名及各自许可。此授权不额外授予独立使用这些资源的权利。独立组件包、外部模型、游戏素材及 W.A.V.E. Remix 适用各自许可，不因在本程序中提供入口而纳入本体许可。

## Windows 便携版本体

以下路径相对于解包后的 runtime 目录。更多库的署名、版本和源码获取方式见 licenses/RUNTIME-NOTICES.md 和 licenses/Runtime-Inventory.txt。源代码工作区和独立组件包的文件位置可能不同。

- Qt 6.7.3 和 Qt Multimedia 使用动态库和插件。随附文件见 licenses/Qt-6.7.3-LGPL-3.0-only.txt、licenses/Qt-6.7.3-GPL-3.0-only.txt 和 licenses/Chromium-118.0.5993.220-LICENSE.txt。
- Python 的许可位于 python/LICENSE.txt。Python 依赖的许可证和声明随各自的发行元数据保留。
- 作为单独进程运行的导出工具 FFmpeg 和 FFprobe 的声明见 tool/ffmpeg/LICENSE.txt、tool/ffmpeg/README.txt 及同目录的 component_manifest.json。Qt 多媒体加载的 FFmpeg 动态库与这组命令行工具分别构建。命令行工具的对应源码、依赖和构建脚本见 licenses/FFmpeg-946fcce07b.tar.gz、licenses/ffmpeg-build/。
- 随前端嵌入的 Vocalis Digit Sans 与 Cascadia Mono 字体许可分别保存在 `voicepack_ui/assets/fonts/digits/LICENSE.txt` 和 `voicepack_ui/assets/fonts/cascadia/LICENSE.txt`。
- 运行库对应源码见同版附件 Vocalis-Studio-ver-1-runtime-sources.zip，来源和摘要见 licenses/Runtime-Sources.md、licenses/Runtime-Sources.sha256.tsv。微软 VC++ v14 x64 与系统 Direct3D 依赖由用户的 Windows 环境提供。

以下各项适用各自条款，不改变本体许可。使用和分发独立组件前请核对授权。

## 外部工具、开发环境与独立组件

下表是来源记录，不是本体安装清单。GPT-SoVITS、外部模型、识别和翻译组件、W.A.V.E. Remix 及游戏资产的授权均与本体分开。W.A.V.E. Remix 由赤风 RED 提供，编辑组件另行安装。表中提到的开发工具和历史依赖不表示已随本体分发。

| 组件 | 来源与保留材料 |
|---|---|
| GPT-SoVITS 源码 | [RVC-Boss/GPT-SoVITS](https://github.com/RVC-Boss/GPT-SoVITS)，MIT 原文在 `tool/licenses/GPT-SoVITS_LICENSE`；V5 副本在 `tool/licenses/v5/GPT-SoVITS_LICENSE` |
| V5 模型仓库 | [lj1995/GPT-SoVITS](https://huggingface.co/lj1995/GPT-SoVITS)，保留仓库 README 和许可元数据于 `tool/licenses/v5`；不能将其等同于所有模型、底模和依赖的独立 LICENSE |
| Whisper / Faster-Whisper | [OpenAI Whisper](https://github.com/openai/whisper)、[Systran 模型仓库](https://huggingface.co/Systran/faster-whisper-large-v3)；Whisper 代码 MIT 原文在 `tool/licenses/OPENAI_WHISPER_CODE_LICENSE`，模型与转换依赖分别核对 |
| CAM++ 说话人相似度（可选） | 主应用按需从 [sherpa-onnx 发布资产](https://github.com/k2-fsa/sherpa-onnx/releases/expanded_assets/speaker-recongition-models) 获取 `3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx`（2026-11-19 [修正版](https://github.com/k2-fsa/sherpa-onnx/pull/4237)，SHA-256 `53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b`）。[ModelScope v1.0.0 模型卡](https://www.modelscope.cn/api/v1/models/iic/speech_campplus_sv_zh_en_16k-common_advanced/repo?Revision=v1.0.0&FilePath=README.md)声明 Apache-2.0。可单独交付的离线组件 ZIP 按各自许可保留原 ONNX、[ONNX Runtime 1.19.2](https://pypi.org/project/onnxruntime/1.19.2/) CPU wheel（MIT）、[kaldi-native-fbank 1.22.5](https://pypi.org/project/kaldi-native-fbank/1.22.5/) wheel（Apache-2.0）和适用的许可原文及声明。CUDA 路径复用已有的兼容 ONNX Runtime 和 CUDA 库。 |
| 旧开发环境的导出工具 | [Gyan Windows Builds](https://www.gyan.dev/ffmpeg/builds/)，不随本次测试发行包提供 |
| 安装引导 Python | [Python官方3.11.5完整ZIP](https://www.python.org/ftp/python/3.11.5/)，隔离部署时保留压缩包内LICENSE／许可材料及来源清单；不替换全局Python |
| 解压器 7-Zip Extra | [7-Zip](https://www.7-zip.org/)（源码见 <https://www.7-zip.org/>）官方 25.01 发布，LGPL；`7za.exe` 另含 BSD 3-clause 的 ZSTD 与 BSD 2-clause 的 XXH64。许可原文与含 License FAQ 的 readme 在 `tool/licenses/7zip/`。此版本本体不附带 7za.exe。相关独立工具使用未修改的官方二进制，仅以独立进程调用，不在本项目源码中链接、改写或重新编译 |

固定源码、模型修订与校验依据见 [组件配置](docs/third_party_setup.md)、[来源清单](tool/component_sources.json) 和应用侧源码基线。完整本机安装清单不上传，来源清单不冒充“已经安装”的状态。

`vocalis-gsv-core-v1` 是应用维护的裁剪分发身份，不是上游新版本或新模型。上游完整基线保留，裁剪版另存三份 `source_baseline_core_*.json`；`gsv_core_removed_assets.json` 固定已核实移除文件。保留四款模型及其共享模块，移除附带 WebUI／API、UVR、独立降噪与音频切分入口。删除模块的许可材料保留到组件 `retained_licenses`，运行库各自的 LICENSE／NOTICE 保留；完整运行时再分发许可仍需逐项核对，不因裁剪而扩大授权。详见 [裁剪报告](docs/gsv_lightweight.md)。

Python、PySide6、Torch、CUDA、BigVGAN 及其他外部包／语言资源各有许可或 NOTICE。仓库不包含这些运行库及模型；实际部署及未来分发时须保留组件原有许可并检查缺口。GSV 根目录的 MIT 不自动覆盖这些依赖、模型、用户音频或游戏素材。

训练页使用 TensorBoard 2.21.0、NumPy 1.26.4 和 Protobuf 7.36.2 在应用 Python 服务中读取本地事件文件，不启动 TensorBoard 网页或加载训练模型。离线应用的 `python-runtime.json` 记录实际随附的依赖版本；构建脚本保留相应 `runtime/python/Lib/site-packages/*.dist-info` 中的许可证和元数据。

用户台词表、个人参考、数据集、生成语音和微调权重不随本仓库共享。小型空白台词模板为应用资源，不包含用户填写的素材。

本轮按用户明确要求随附的默认日语正文与触发映射 `voicepack_backend/data/air_lyrics_jp_v1.json` 是版本化应用资源；来源、审核及校验见 `docs/air_japanese_initialization_validation.md`。这不包含原始Excel、个人项目编辑或音频，也不代表其他游戏素材可重新分发，不新增开源许可。

按同一用户授权随附的英语审核正文与触发映射为 `voicepack_backend/data/air_lyrics_en_v1.json`，来源和校验见 `docs/air_english_validation.md`；同样不包含原工作簿或个人音频，不新增授权范围或开源许可证。

空战俄语表 `voicepack_backend/data/air_lyrics_ru_v1.json` 由 RITA 素材语音识别和用户确认的补译组成，仅含生成文本与触发映射。部分台词经过补译，不能全部视为官方原句。不随附 RITA 原始音频，不授予原素材的再分发许可。

陆战 `voicepack_backend/data/land_lyrics_v13.json` 仅包含本次用户确认工作簿的1103个精确槽位、中文说明和明确家族关系，用户台词均留空；不含原工作簿、个人音频或模型。来源SHA及身份见 `docs/land_workspace.md`。它是应用识别资源，不新增游戏素材再分发授权或自研开源许可证；打包分享前仍须核对使用权限。

## AimerWT 作品资料协议适配

`voicepack_backend/author_adaptation.py`、对应原生 Qt 编辑界面及本地展示卡片，是按用户授权、对照 [AimerSo/AimerWT](https://github.com/AimerSo/AimerWT) 固定源码快照 `be446b025515ec43eb836d50130952cfe080e13d` 中公开资料字段和接收端行为独立实现的兼容适配。此次未复制其 GPL 源代码、图片、图标或其他素材到 Vocalis Studio，也没有将独立 AimerWT 程序打包进本项目；接口核对不改变任何一方原有许可。

本地卡片使用现有 PySide6 的 QtWebEngine／QtWebChannel，Qt、Chromium 及其依赖仍适用各自许可证和 NOTICE；未来打包时须保留实际分发版本的材料，不能以本段代替依赖许可审核。已在普通用户上下文完成限定范围的真实卡片续验；当前仍仅有资源分发规则，冻结构建未验收，见 [功能与验证边界](docs/author_adaptation.md)。

作品封面、头像、样音、用户构建的 FMOD bank 及游戏资产均由用户提供；本适配不额外授予分享或再分发权限，不为 Vocalis Studio 自研代码新增开源许可证。
