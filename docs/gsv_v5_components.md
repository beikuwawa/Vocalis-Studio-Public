# 官方 V5 组件、许可材料与实测占用

更新日期：2026-10-07。本文记录本机并排部署的固定来源、实际文件身份和许可材料。**源码、三个 V5 底模及独立 runtime 依赖均已发布，bundle 状态为 `runtime_installed`；安装后文件占用与许可材料已复测。** 主任务继续执行模型验收；本文检查仅读取文件，没有启动 GPU、训练或推理。

路由、训练映射和实际验收进度另见 [V5 升级说明](gsv_v5_upgrade.md)。旧组件的历史发布测量见 [原工具清单](tool_inventory.md)，不能将其 2026-09-30 总大小直接当作本轮升级后的大小。

## 1. 固定来源与并排目录

| 组件 | 固定来源/身份 | 位置 |
|---|---|---|
| 官方源码 | [RVC-Boss/GPT-SoVITS](https://github.com/RVC-Boss/GPT-SoVITS/tree/a3035089c65ca63eb7777a4b0dafd198ebe36cda)，提交 `a3035089c65ca63eb7777a4b0dafd198ebe36cda` | `tool/gsv/bundles/official-v5-a3035089` |
| V5 G 与声码器 | [lj1995/GPT-SoVITS](https://huggingface.co/lj1995/GPT-SoVITS/tree/8f8857563c040d542de108a2c18b0425abd6c9c5/gsv-v5-pretrained)，修订 `8f8857563c040d542de108a2c18b0425abd6c9c5` | `tool/gsv/GPT_SoVITS/pretrained_models/gsv-v5-pretrained` |
| 共享 GPT 底模 | 已存在的 `s1v3.ckpt`，本轮发布清单另记录身份 | `tool/gsv/GPT_SoVITS/pretrained_models/s1v3.ckpt` |
| 独立 V5 解释器 | Python 3.12.10 Windows x64 embeddable ZIP | V5 bundle 的 `runtime/python.exe` |
| 独立 V5 Torch | 部署目标 `torch==2.7.1+cu128`、`torchaudio==2.7.1+cu128`，官方 PyTorch cu128 wheel 来源 | V5 bundle 的 `runtime/Lib/site-packages` |
| 两个 Windows CP312 wheel | `lj1995/GPT-SoVITS-windows-package` 固定修订 `f4121685cb6ba616d618607ddaf940d233e79953`，`pyopenjtalk-0.4.1`、`jieba_fast-0.53` | 由独立 V5 依赖部署安装 |
| 英文 NLTK tagger JSON | `nltk/nltk_data` 固定提交 `550b6625bcef1f2abff2ff770a5a0d272c9c6b2a`，`averaged_perceptron_tagger_eng` | 新 bundle 的 `resources/nltk_data` |
| 旧 GSV 与 ASR | `legacy-20250604`，原 Python 3.9.13、Torch 2.7.0+cu128 和原已验证 ASR 环境 | 原 `tool/gsv` 与 `tool/gsv/runtime` |

V5 源码、Python 模块和 Torch/CUDA DLL 使用新 bundle；不会在原源码上替换实现。BERT、HuBERT、GPT 和各版本模型仍在共享模型根目录。FFmpeg/FFprobe 作为独立工具继续引用已校验的旧 `runtime` 可执行文件，ASR 始终选择旧运行时。OpenJTalk 词典与 NLTK 资源可只读共享，不将旧 Python 包目录加入新环境。

### 源码身份

`tool/gsv/bundles/official-v5-a3035089/component_manifest.json` 与 `voicepack_backend/source_baseline_v5.json` 记录同一提交的 **278 个**源码文件。部署逐文件检查 Git blob 与 SHA-256；本次只读复核 278 个文件 SHA 全部一致。

| 指纹 | SHA-256 |
|---|---|
| V5 源码文件映射对象指纹 | `92146a399f2adca1daebbb3097fd31498c85a5d00e29bd3169afec7fa2e1bc06` |
| `source_baseline_v5.json` 本次文件 SHA | `692ce0d981acd03a2f7b7fe9490c7d93fda0e09ec801285f277def698f31f862` |
| 保留的旧 187 文件对象指纹 | `bb8138574526c7ab5726e098131ade2072acfca60082c3dfd1aae12647b08019` |

源码对象指纹约束文件内容，不代表 runtime 已安装完成。此次旧 187 项源码 SHA 复核无差异；这项结果不替代旧工具全部 57,710 个文件的重新全量校验。

### V5 模型实际身份

发布依据为 [v5_models_manifest.json](../tool/v5_models_manifest.json)。2026-10-07 16:33 的文件读取核对三个目标文件大小和 SHA 全部一致；重新发布记录 `origin=verified_published` 表示复核已在正式目录的文件。固定下载 URL 仍可由清单 repo、revision 与 `gsv-v5-pretrained/<文件名>` 推导。

| 文件 | 实际字节 | SHA-256 |
|---|---:|---|
| `s2Gv5dev.pth` | 766,385,517 | `16c11fc588a9229a479316a11fc0f518087e79773f5271666a90b39d50460407` |
| `s2Gv5turbo.pth` | 766,406,144 | `287b32a06b7d486f5303ec520468b0728fb01aac8b0f5d86fd5455c9a1d3e022` |
| `vocoder.pth` | 57,761,163 | `b7543c83222aa2105bb4efb56845086bc5f2eeba61243d723ffa062052b3221f` |
| 共享 `s1v3.ckpt`，清单 `shared_dependencies` | 155,284,856 | `87133414860ea14ff6620c483a3db5ed07b44be42e2c3fcdad65523a729a745a` |

共享 GPT 底模为已有资源，**不计为新增下载或新增模型占用**。文件 SHA 证明发布身份；GPU 构造、微调和生成语音仍须分别以实际验收记录为准。

## 2. 安装完成后的实测占用

测量时点：2026-10-07 **16:53**，Asia/Shanghai。完整记录为 [v5_component_sizes.json](../verification/v5_component_sizes.json)。逻辑字节按实际文件长度累计；NTFS 分配字节使用 `FILE_STANDARD_INFO.AllocationSize`，不含目录与 MFT 开销，不是压缩下载包大小。

| 正式组件/文件范围 | 文件数 | 逻辑字节数 | NTFS 文件分配字节数 |
|---|---:|---:|---:|
| V5 runtime | 45,454 | 7,503,167,356 B | 7,588,966,528 B |
| V5 源码、NLTK 资源与 bundle manifest | 284 | 43,063,416 B | 43,569,256 B |
| 完整 V5 bundle（上两行合计） | 45,738 | **7,546,230,772 B** | **7,632,535,784 B** |
| 三个新增 V5 底模 | 3 | 1,590,552,824 B | 1,590,554,624 B |
| V5 bundle 与新增底模合计 | 45,741 | **9,136,783,596 B** | **9,223,090,408 B** |
| `.v5-staging` 完整下载/元数据缓存 | 6 | 21,881,035 B | 21,893,376 B |
| 保留组件及其它 tool 文件 | 57,725 | 18,179,550,376 B | 18,274,758,120 B |
| 整个 `tool`（含正式组件与 staging） | **103,472** | **27,338,215,007 B** | **27,519,741,904 B** |

V5 278 个固定源码文件仍为 **37,355,817 B**，已经包含在 bundle 中，不重复加总。`installed_bytes` 是部署脚本当时的 bundle 测量 **7,546,230,014 B**；本次测量包含随后补入的 manifest/resource 记录，用上表值描述当前占用。整个 tool 的保留分区还含顶层模型清单等文件，不能将这个分区名称当作旧内容被重写的证据。

D 盘可用空间在 **16:53:52** 为 **407,531,589,632 B**。这是时点快照；主任务验收项目与其它磁盘写入仍可能改变剩余空间。用户项目、`verification` 验收数据、应用 `.venv` 不在 tool 总大小内。

### 下载与缓存另行计量

| 可实测的缓存范围 | 文件数 | 逻辑字节数 | 边界 |
|---|---:|---:|---|
| `tool/.v5-staging` | 6 | 21,881,035 B | 已包含在整个 tool 中；四件源码/Python引导文件加 NLTK ZIP/XML |
| `verification/v5_upgrade_cache/pip` | 6 | 1,020,451 B | 位于 tool 外；本次扫描没有匹配到依赖报告的 wheel 归档 |
| 全局 pip cache 中 Torch 2.7.1+cu128 wheel | 1 | **3,273,024,349 B** | C 盘原缓存中的实际完整归档 |
| 同处 torchaudio 2.7.1+cu128 wheel | 1 | **4,655,660 B** | C 盘原缓存中的实际完整归档 |
| 已识别 Torch 两个 wheel 合计 | 2 | **3,277,680,009 B** | 仅这两个文件，不计入 D 盘 tool 或任务私有缓存 |

初轮 Torch 安装使用了全局 pip cache。全局缓存只读复核仅输出本轮所用版本的两个 wheel；其它历史内容没有纳入清单。Torch wheel 实测 SHA 为 `2bb8c05d48ba815b316879a18195d53a6472a03e297d971e916753f8e1053d30`，torchaudio 为 `4586e3106701b06a4f9377f5c1da9e1d8555e16bd58fd7d810aa3f6cf50bd713`，归档内部 METADATA 均为 2.7.1+cu128。

上述数字是**当前文件缓存占用**，不证明首次下载日期或本轮网络传输总量。`v5_dependencies_report.json` 保存 115 项解析归档的 URL/SHA，不含下载字节汇总；无法据此宣称全部依赖的下载总量，私有缓存未匹配 wheel 也不代表依赖下载为零。

| 完整下载的辅助文件 | 本次 SHA-256 |
|---|---|
| `source.zip` | `31d0aaf3b5216bd225a9ba4ed434efdd0476555b142c3cecd349345dfa16a634` |
| `python-3.12.10-embed-amd64.zip` | `4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3` |
| `get-pip.py` | `fb24e693bab954209a063d90953621412ccad4a500905a726286e038f508ddf6` |
| `source_tree.json` | `e6e0d0cb66599b8380d0616761f8329c40e8d1acb41e1364dc11386e087cdafc` |
| `language_resources/averaged_perceptron_tagger_eng.zip`，1,539,115 B | `6025f530624335c67d6547d44757b357b4e79bae030a0383e9887a92c1718f0b` |
| 对应 XML，250 B | `9a847e79421639109d6408c8ea8d14658ba2724094e702418ff458ff9af32bbb` |

源码 ZIP、Python ZIP 与引导脚本 SHA 是下载后的实测身份；未单独比对上游发布哈希的辅助文件不描述为已通过上游 SHA 验证。源码的 Git blob、三个底模的固定发布 SHA，以及新增 NLTK ZIP/XML 的固定 Git blob 已另行校验。

## 3. 源码与模型许可材料

下面 11 件源码材料均由固定官方提交下载、保留于新 bundle；SHA 已与基线及实际文件核对。条款名称与作者依据对应文件文本，不能用根 MIT 概括所有第三方材料。

| 相对新 bundle 的材料路径 | 文本标识/作者 | SHA-256 |
|---|---|---|
| `LICENSE` | MIT；RVC-Boss，2024 | `8a064eada186601fc602e45feef61c6abb62246d5ae9c3764dd1fc92d946c3c6` |
| `GPT_SoVITS/BigVGAN/LICENSE` | MIT；NVIDIA，2024 | `5c7f573db5f807a9adc2a755c4901e203ea067f73c7a20fa6b703da7e77d7b35` |
| `GPT_SoVITS/BigVGAN/incl_licenses/LICENSE_1` | MIT；Jungil Kong，2020 | `5eec017ce442989e01a46cd9cd6aeb13cd0aa3b3943f681577bda00475afaa23` |
| `GPT_SoVITS/BigVGAN/incl_licenses/LICENSE_2` | MIT；Edward Dixon，2020 | `7441474b0fe03def0efc41a6340b4818359453c7cb32423c647839f8799e68df` |
| `GPT_SoVITS/BigVGAN/incl_licenses/LICENSE_3` | Apache 2.0 | `7339fa418c9ad3e8e12e74ad0fd26a9cc4be8703f9c110728a992b193be85cb2` |
| `GPT_SoVITS/BigVGAN/incl_licenses/LICENSE_4` | BSD 3-Clause；Seungwon Park，2019 | `9a2fbb788a9d584a2a0766e4bb790c8368911143472d257952581455313cf2c6` |
| `GPT_SoVITS/BigVGAN/incl_licenses/LICENSE_5` | MIT 文本；Alexandre Défossez，2020 | `b6234401b9831a86505fbeecad803a0b2fe17b06997f614d5325c6d0e1a6fa7f` |
| `GPT_SoVITS/BigVGAN/incl_licenses/LICENSE_6` | MIT；Descript，2023-present | `3fb4aef5b76dc0ccb1f57499d75c2fe039df5c9793778ede172f5ac7a4045681` |
| `GPT_SoVITS/BigVGAN/incl_licenses/LICENSE_7` | MIT；Charactr Inc.，2023 | `8f36ba0c214d4f487ffd7ee0b8528da9b67b459bef2d115de9cd001316589f46` |
| `GPT_SoVITS/BigVGAN/incl_licenses/LICENSE_8` | MIT；Amphion，2023 | `ff474afe15f36bab44711fc45c1a77314a4b9d8c96fa2d333f3fefe719fd76f9` |
| `tools/AP_BWE_main/LICENSE` | MIT；Ye-Xin Lu，2023 | `ebb9bf8bb881d60baf37b56772ad9e83813286ecc8b0853914de9d15fe3fec66` |

模型仓库固定修订的本地元数据 [v5_model_repository.json](../verification/v5_model_repository.json) 声明 `license: mit`。该修订文件清单未列独立 `LICENSE`；此处保留仓库声明、固定修订与各权重身份，不把源码许可文件冒称为模型仓库自带许可。共享旧模型、FFmpeg、CUDA 等的许可材料与已知缺口沿用 [原工具清单](tool_inventory.md)。

新增 NLTK 资源固定在 `nltk/nltk_data` 提交 `550b6625bcef1f2abff2ff770a5a0d272c9c6b2a`，保留 XML 的 `license=MIT License` 元数据。其清单 `resources/language_resources_manifest.json` 的 SHA 为 `bd484dbd3247479ed5685ad5ba031d0a52dc4bca08e7e4da299727d3bdfe6cd5`，已核对 component manifest 中的引用。三个 JSON 分别为 weights **5,677,744 B** / SHA `789e8e35f6fac656d9b7eccea29ba4e8a137cbb5b525dd31f39e4291a9e80832`、tagdict **25,788 B** / SHA `4c713731cb06727736962bc8cd94ad919217a040e76691059af99bc0c2c9c246`、classes **285 B** / SHA `d152ffa69d45b8357276341a3d592c6c025911d52ec0d9068d4f382560dd48b6`。旧 OpenJTalk 词典和 NLTK 其余已有资源按绝对路径只读共享，不复制旧 Python 代码进入 V5 环境。

### 已安装 runtime 材料与边界

- Python embeddable 包已提取 `runtime/LICENSE.txt`，保留 Python 及所含组件的原文。
- 已存在的 `torch-2.7.1+cu128.dist-info/LICENSE` 和 `NOTICE`，以及 `torchaudio-2.7.1+cu128.dist-info/licenses/LICENSE` 保留在新 runtime；Torch 元数据标记 BSD-3-Clause。CUDA/DLL 与所捆绑组件须依据实际许可/NOTICE 分别记录。
- pip 的 `dist-info/licenses` 包含 pip 本体与 vendor 许可；其元数据声明 MIT。其余 wheel 材料以安装后的各 `*.dist-info` 许可目录为准。
- 实际安装环境包含 **126 个分发**，与 126 行 `pip freeze --all` 锁文件对应。锁文件 SHA 为 `c6355b1b00d178d97e45729a890aa52a848a40e572640cdc1389679c5fdc1308`，与 component manifest 一致；部署完成流程包含 `pip check`。
- 扫描实际 `dist-info` 和安装 RECORD 中 runtime 内的许可/NOTICE 文件，保存 **207 项材料记录**及其路径、大小、SHA，见测量 JSON。下表改为实际安装版本与许可材料数量，pip 115 项 report 保留为单独的解析归档来源，不能替代全部已安装分发。
- 原 NumPy/SciPy 二进制声明还包含捆绑组件；`soundfile` 等包涉及的独立二进制许可也需保留。不能只保留 Python 包主标签。
- ToJyutping 元数据未声明许可，但实际 `ToJyutping-3.2.0.dist-info/LICENSE` 为 **BSD 2-Clause**；已归档 SHA `1d3649a367c8e402c059142c41ef7f00fc1cfd9e3b1c06ecf0e8bff24647684b`。torchaudio 实际文本同为 BSD 2-Clause，不能只依据泛称 BSD classifier 判断。
- flatbuffers、jamo、jieba、jieba_fast、ko-pron、loguru、sentencepiece、tensorboard-data-server、tokenizers、wordsegment 的扫描未匹配专门许可/NOTICE 文件，元数据声明仍保存于 JSON。此结果描述匹配材料现状，不将其断言为无许可；完整声明仍需按对应来源归档。
- 元数据为空、UNKNOWN 或只有泛称时查实际材料；GPL/LGPL/MPL 等标签不由根 MIT 覆盖。以下为材料 inventory，不作为整个二进制包的再分发许可验收。

## 4. 实际已安装分发与许可材料

来源为新 runtime 中实际 `METADATA` 和 `RECORD`，摘要与材料 SHA 保存于 [v5_component_sizes.json](../verification/v5_component_sizes.json)，版本锁见 [v5_requirements_lock.txt](../verification/v5_requirements_lock.txt)。许可列优先采用 `License-Expression`，否则采用短 License/classifier；ToJyutping 与 torchaudio 的明确文本标签另行注明。材料数量包括 package/vendor 文本，不表示只有一个主标签即可覆盖全部捆绑内容。

| 已安装分发 | 实际版本 | 许可标签/文本 | 匹配材料数 |
|---|---|---|---:|
| absl-py | 2.5.0 | Apache-2.0 | 1 |
| accelerate | 1.15.0 | Apache | 1 |
| aiohappyeyeballs | 2.7.1 | PSF-2.0 | 1 |
| aiohttp | 3.14.4 | Apache-2.0 AND MIT | 2 |
| aiosignal | 1.4.0 | Apache 2.0 | 1 |
| annotated-types | 0.8.0 | MIT | 1 |
| attrs | 26.1.0 | MIT | 1 |
| audioread | 3.1.0 | MIT | 1 |
| budoux | 0.9.3 | Apache-2.0 | 1 |
| certifi | 2026.7.22 | MPL-2.0 | 1 |
| cffi | 2.1.1 | MIT-0 | 1 |
| chardet | 5.2.0 | LGPL | 1 |
| charset-normalizer | 3.5.2 | MIT | 1 |
| click | 8.5.0 | BSD-3-Clause | 1 |
| cloudpickle | 3.1.2 | BSD-3-Clause | 1 |
| cn2an | 0.5.24 | MIT License | 1 |
| colorama | 0.4.6 | BSD License | 1 |
| coloredlogs | 15.0.1 | MIT | 1 |
| colorlog | 6.12.0 | MIT License | 1 |
| contourpy | 1.3.3 | BSD License | 1 |
| cycler | 0.12.1 | BSD License | 1 |
| decorator | 5.3.1 | BSD-2-Clause | 1 |
| defusedxml | 0.7.1 | PSFL | 1 |
| Distance | 0.1.3 | GNU General Public License (GPL) | 1 |
| einops | 0.8.2 | MIT | 1 |
| einx | 0.4.3 | MIT | 1 |
| fast-langdetect | 0.3.2 | MIT | 4 |
| fasttext-predict | 0.9.2.4 | MIT | 1 |
| ffmpeg-python | 0.2.0 | Apache Software License | 1 |
| filelock | 3.32.3 | MIT | 1 |
| flatbuffers | 25.12.19 | Apache 2.0 | 0 |
| fonttools | 4.66.1 | MIT | 2 |
| frozendict | 2.4.7 | LGPL v3 | 1 |
| frozenlist | 1.8.0 | Apache-2.0 | 1 |
| fsspec | 2026.7.0 | BSD-3-Clause | 1 |
| future | 1.0.0 | MIT | 1 |
| g2p-en | 2.1.0 | Apache Software License | 1 |
| g2pk2 | 0.0.3 | Apache License 2.0 | 1 |
| grpcio | 1.84.0 | Apache-2.0 | 1 |
| huggingface_hub | 0.36.2 | Apache | 1 |
| humanfriendly | 10.0 | MIT | 1 |
| idna | 3.20 | BSD-3-Clause | 1 |
| inflect | 7.5.0 | MIT License | 1 |
| jamo | 0.4.1 | http://www.apache.org/licenses/LICENSE-2.0 | 0 |
| jieba | 0.42.1 | MIT | 0 |
| jieba_fast | 0.53 | MIT | 0 |
| Jinja2 | 3.1.6 | BSD License | 1 |
| joblib | 1.6.0 | BSD-3-Clause | 1 |
| kiwisolver | 1.5.1 | BSD License | 1 |
| ko-pron | 1.3 | MIT | 0 |
| lazy-loader | 0.6 | BSD-3-Clause | 1 |
| librosa | 0.10.2 | ISC | 1 |
| lightning-utilities | 0.15.3 | Apache-2.0 | 1 |
| llvmlite | 0.50.0 | BSD-2-Clause AND Apache-2.0 WITH LLVM-exception | 2 |
| loguru | 0.7.3 | MIT License | 0 |
| Markdown | 3.11 | BSD-3-Clause | 1 |
| MarkupSafe | 3.0.3 | BSD-3-Clause | 1 |
| matplotlib | 3.11.2 | Python Software Foundation License | 3 |
| more-itertools | 11.1.0 | MIT | 1 |
| mpmath | 1.3.0 | BSD | 1 |
| msgpack | 1.2.3 | Apache-2.0 | 1 |
| multidict | 6.9.1 | Apache License 2.0 | 1 |
| narwhals | 2.26.0 | MIT | 1 |
| networkx | 3.6.1 | BSD-3-Clause | 1 |
| nltk | 3.10.3 | Apache License, Version 2.0 | 1 |
| numba | 0.68.0 | BSD | 2 |
| numpy | 1.26.4 | BSD License | 4 |
| onnxruntime-gpu | 1.19.2 | MIT License | 2 |
| OpenCC | 1.4.2 | Apache License 2.0 | 1 |
| packaging | 26.3 | Apache-2.0 OR BSD-2-Clause | 3 |
| pandas | 2.3.3 | BSD License | 1 |
| peft | 0.14.0 | Apache | 1 |
| pillow | 12.3.0 | MIT-CMU | 1 |
| pip | 26.2.1 | MIT | 41 |
| platformdirs | 4.12.3 | MIT | 1 |
| pooch | 1.9.0 | BSD-3-Clause | 1 |
| proces | 0.1.7 | MIT License | 1 |
| propcache | 0.5.4 | Apache-2.0 | 2 |
| protobuf | 7.36.2 | 3-Clause BSD License | 1 |
| psutil | 7.2.2 | BSD-3-Clause | 1 |
| pycparser | 3.0 | BSD-3-Clause | 1 |
| pydantic | 2.13.5 | MIT | 1 |
| pydantic_core | 2.46.5 | MIT | 1 |
| pyopenjtalk | 0.4.1 | MIT License | 2 |
| pyparsing | 3.3.3 | MIT | 1 |
| pypinyin | 0.55.0 | MIT | 1 |
| pyreadline3 | 3.5.6 | BSD | 1 |
| python-dateutil | 2.9.0.post0 | Dual License | 1 |
| pytorch-lightning | 2.4.0 | Apache-2.0 | 1 |
| pytz | 2026.5 | MIT | 1 |
| PyYAML | 6.0.3 | MIT | 1 |
| regex | 2026.9.29 | Apache-2.0 AND CNRI-Python | 1 |
| requests | 2.34.2 | Apache-2.0 | 2 |
| resampy | 0.4.3 | ISC | 1 |
| robust-downloader | 0.0.2 | Apache Software License | 1 |
| rotary-embedding-torch | 0.9.1 | MIT | 1 |
| safetensors | 0.8.0 | Apache Software License | 1 |
| scikit-learn | 1.9.1 | BSD-3-Clause | 4 |
| scipy | 1.17.1 | BSD License | 5 |
| sentencepiece | 0.2.2 | Apache-2.0 | 0 |
| setuptools | 80.10.2 | MIT | 17 |
| six | 1.17.0 | MIT | 1 |
| soundfile | 0.14.0 | BSD 3-Clause License | 3 |
| soxr | 1.1.0 | LGPL-2.1-or-later | 4 |
| split-lang | 2.1.0 | MIT | 1 |
| sympy | 1.14.0 | BSD | 2 |
| tensorboard | 2.21.0 | Apache 2.0 | 1 |
| tensorboard-data-server | 0.7.2 | Apache 2.0 | 0 |
| threadpoolctl | 3.7.0 | BSD-3-Clause | 1 |
| ToJyutping | 3.2.0 | BSD-2-Clause（实际 LICENSE） | 1 |
| tokenizers | 0.21.4 | Apache Software License | 0 |
| torch | 2.7.1+cu128 | BSD-3-Clause | 2 |
| torchaudio | 2.7.1+cu128 | BSD-2-Clause（实际 LICENSE） | 1 |
| torchmetrics | 1.5.2 | Apache-2.0 | 1 |
| tqdm | 4.70.1 | MPL-2.0 AND MIT | 1 |
| transformers | 4.51.3 | Apache 2.0 License | 1 |
| typeguard | 4.6.0 | MIT | 1 |
| typing-inspection | 0.4.4 | MIT | 1 |
| typing_extensions | 4.16.0 | PSF-2.0 | 1 |
| tzdata | 2026.5 | Apache-2.0 | 2 |
| urllib3 | 2.8.0 | MIT | 1 |
| Werkzeug | 3.1.9 | BSD-3-Clause | 2 |
| win32_setctime | 1.2.0 | MIT license | 1 |
| wordsegment | 1.3.1 | Apache 2.0 | 0 |
| x-transformers | 1.44.8 | MIT | 1 |
| yarl | 1.25.1 | Apache-2.0 | 2 |

## 5. 旧组件保护与切回

`v1`、`v2`、`v4`、`v2Pro`、`v2ProPlus` 继续冻结到 `legacy-20250604`；`v5dev`、`v5turbo` 冻结到 `official-v5-a3035089`。原 `project.json` v1 与旧 `training_workspace.json` 不作 V5 枚举迁移；V5 参数独立存入 `training_workspace_v5.json`。ASR 与原已验证标注、数据集、模型证据继续保留。

切回旧训练版本时，在制作窗口选择原版本，使用该版本原草稿、数据集 ID 与权重组合。活动任务继续使用已冻结请求中的 bundle，不因下拉框改变执行环境。需要取消任务时等待 owned 进程树清理，再启动旧版任务。无需移动、覆盖或删除 V5 目录、共享底模、用户项目或旧训练产物。

如果需要退回升级前的应用代码，先关闭并等待任务退出，按 [backup_manifest.json](../verification/v5_upgrade_20261007_155609/backup_manifest.json) 恢复 `verification/v5_upgrade_20261007_155609/before` 中的 **84 个快照文件**。这是应用文件快照，不把它称为全部工具/模型备份；旧工具目录仍保留。该快照文件映射比盲目替换整个项目更准确，原用户项目与新增验收项目分别保留。

## 6. 已完成与仍待完成的验证

| 项目 | 当前证据/状态 |
|---|---|
| 官方源码固定身份 | 278 个实际文件 SHA 全部一致，源提交/对象指纹已记录 |
| 新 V5 模型固定身份 | 三文件大小与 SHA 实际通过，清单记录共享 GPT 身份 |
| 旧源码保留 | 187 项旧源码基线实际通过；其他旧资产未在本次文档检查中重新全量测量 |
| 应用回归 | [v5_tests_final.log](../verification/v5_tests_final.log)：302 tests / 27.084 秒，OK；不能代替 V5 模型运行验收 |
| 验收项目准备 | [验收 state](../verification/v5_acceptance_20261007_160848_6a974a2a/state.json)：43 条实际录音，共 236.573435 秒，4 条人工已校对；执行阶段以主任务最新 state 为准 |
| V5 runtime 依赖 | 已完成，`runtime_installed`、126 分发 lock 与 component manifest 哈希一致；未安装 FlashAttention |
| runtime 文件身份/占用 | 本文测量 JSON 已发布，源码、资源引用与实际分发材料另有 SHA 记录；不把版本标签等同于整个 runtime 每字节基线 |
| runtime 探针 | [v5_runtime_probe.json](../verification/v5_runtime_probe.json)：`passed=true`，`model_loading=false`，验证路径/模块与语言资源；不当作模型载入或训练通过 |
| 格式化、训练、推理与加速 | 主任务正在实际验收，本文不启动 GPU、不把模型文件发布称为运行通过 |

组件与依赖安装、文件占用已明确计量；训练/推理成功状态和导出权重以主任务最终验收报告为准，不能由完成安装推断。
