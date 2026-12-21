# 官方 V5 后端的隔离升级

更新日期：2026-10-07。本文件记录代码、固定来源与验证边界。V5 的独立运行时、模型部署及真实格式化、1轮训练、推理和原生 UI 验收已完成，实际任务与产物见 [V5 验收证据](gsv_v5_validation.md)。下文保留升级早期的代码检查记录，并分别说明真实验收范围。

## 固定来源与目录

| 项目 | 固定值／位置 |
| --- | --- |
| 官方源码提交 | `a3035089c65ca63eb7777a4b0dafd198ebe36cda` |
| 模型仓库与修订 | `lj1995/GPT-SoVITS`，`8f8857563c040d542de108a2c18b0425abd6c9c5` |
| V5 bundle ID | `official-v5-a3035089` |
| V5 源码／Python | `tool/gsv/bundles/official-v5-a3035089/`，其 `runtime/python.exe` |
| 共享模型 | `tool/gsv/GPT_SoVITS/pretrained_models/` |
| 新 V5 G 底模／vocoder | 共享模型下 `gsv-v5-pretrained/` |
| 旧源码／Python | `tool/gsv/`，`tool/gsv/runtime/python.exe`；bundle `legacy-20250604` |
| 应用环境 | 现有 `.venv`，Python3.11／PySide6；不安装 GSV 的 Torch 到应用环境 |
| V5 已安装环境 | 独立 Python3.12.10、Torch2.7.1 cu128、transformers4.51.3；实际版本与路径见 `verification/v5_runtime_probe.json` |

旧 GSV 保留原内容，V5 并排安装，不在旧源码上增加 V5 补丁。`voicepack_backend/v5_deployment.py` 和 `v5_requirements.txt` 固定部署入口；正常 UI 模型任务不下载缺失组件。FFmpeg／FFprobe 可以使用旧包已校验的独立可执行工具，但 V5 的 Python 模块、Torch 及 CUDA DLL 必须来自 V5 自己的运行时。

CP312的pyopenjtalk wheel不含词典。`language_resources.language_environment()` 将 `OPEN_JTALK_DICT_DIR` 设为内置旧运行时已有 `runtime/Lib/site-packages/pyopenjtalk/open_jtalk_dic_utf_8-1.11`，仅作为只读数据使用；检查sys.dic、unk.dic、char.bin、matrix.bin均存在且非空，不把旧site-packages加入新Python搜索路径。缺失时阻止，真实SDK的 `_extract_dic` 下载入口也被禁用。

新环境依赖解析为NLTK3.10.3，不能用旧英语tagger pickle代替其JSON资源。显式模块 `voicepack_backend/v5_language_deployment.py` 已从官方 `nltk/nltk_data` 固定提交 `550b6625bcef1f2abff2ff770a5a0d272c9c6b2a` 发布 `averaged_perceptron_tagger_eng` 到V5的 `resources/nltk_data`；三文件共5,703,817字节。发布zip为1,539,115字节，SHA256 `6025f530624335c67d6547d44757b357b4e79bae030a0383e9887a92c1718f0b`，同时核对官方Git blob SHA和JSON集合／结构。元数据注明MIT License，250字节许可XML及其固定SHA已随资源保存，记录于 `resources/language_resources_manifest.json`。NLTK_DATA先指向新JSON，再指向已有旧cmudict等只读数据。任务启动的 `verify_language_resources()` 核对固定JSON字节；不运行NLTK下载器，也不升级旧运行时。此处证明资源发布，不代替真实英文合成验收。

仅显式安装时联网，复用部署器的断点缓存；已校验发布再次执行不联网或重写，异常现文件／清单不会静默修复覆盖。可以复跑：

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m voicepack_backend.v5_language_deployment
```

可加 `--app-root D:\path\to\voicewt` 指定被部署的完整程序目录。原 `verification/deploy_v5_language_resources.py` 保留为兼容入口，转调同一实现。

`voicepack_backend/source_baseline_v5.json` 记录278项源码 SHA，提交和文件清单的对象指纹为：

```text
92146a399f2adca1daebbb3097fd31498c85a5d00e29bd3169afec7fa2e1bc06
```

旧187项基线及指纹保留：`bb8138574526c7ab5726e098131ade2072acfca60082c3dfd1aae12647b08019`。`overlay.verify_source()` 每次执行核对对应基线；未经批准的源码变化、缺少文件或适配位置变化会阻止任务。

固定模型发布值如下。三文件已发布且最终 SHA 复核通过；dev/turbo 的实际 GPU 合成及微调载入证据见 [V5 验收证据](gsv_v5_validation.md)。

| 文件 | 字节数 | SHA-256 |
| --- | ---: | --- |
| `s2Gv5dev.pth` | 766385517 | `16c11fc588a9229a479316a11fc0f518087e79773f5271666a90b39d50460407` |
| `s2Gv5turbo.pth` | 766406144 | `287b32a06b7d486f5303ec520468b0728fb01aac8b0f5d86fd5455c9a1d3e022` |
| `vocoder.pth` | 57761163 | `b7543c83222aa2105bb4efb56845086bc5f2eeba61243d723ffa062052b3221f` |

`tool/v5_models_manifest.json` 保存发布目录、修订、各文件大小/SHA和共享 `s1v3.ckpt` 身份。推理预训练路径还核对固定发布 SHA，微调路径则核对项目、speaker、任务、run与导出记录；文件名不能代替模型加载元数据和架构检查。

## 路由与兼容

`voicepack_backend/bundles.py` 提供纯标准库 API：

- `resolve_bundle(version, shared_root=None, bundle_id=None)`：返回 `source_root`、`shared_root`、`runtime_python` 和 `baseline_path`。
- `request_bundle(request)`：按冻结任务选择执行环境；ASR 特例始终选择 `legacy-20250604`。
- `pretrained_paths(version, shared_root=None)`：只提供本地默认模型路径，不加载、不下载。
- `default_training_parameters(version, shared_root=None)`：提供从固定官方 WebUI 核对的 V5 参数。

任务版本明确为 `v5dev` 或 `v5turbo`，不能保存模糊的 `v5` 后再猜分支。新请求冻结 `backend_bundle_id`；旧任务没有该字段时仍属于旧包。任务管理器继续通过 QProcess 和 Windows Job 运行 worker，等待启动握手后才允许模型载入，重任务仍串行。

`preflight.py` 将源码／配置路径相对于 `source_root` 解析，将默认预训练模型相对于 `shared_root` 解析。`portable_runtime.py` 把新运行时的 DLL 目录置前并剔除继承 PATH 中的旧托管运行时，不把旧 torch/lib 与新 torch/lib 混用。所有任务 scratch、模型缓存、Numba/Matplotlib/Torch 扩展缓存均指向项目任务目录。

旧 `project.json` v1 不迁移。旧 `training_workspace.json` 的版本枚举与 profiles 保留；新增 `training_workspace_v5.json` 按稳定 speaker ID 独立保存 `selected_version` 和 V5 profiles。共享音频、`.list`、标注修订和项目 ID 沿用现有存储。切换 V5 与旧版本不覆盖旧版参数，旧数据集及权重也不删除。

数据与模型继续按版本隔离：

```text
speakers/<speaker_id>/dataset/gsv/<v5dev|v5turbo>/<dataset_id>/
speakers/<speaker_id>/models/<v5dev|v5turbo>/<task_id>/
speakers/<speaker_id>/tasks/<task_id>/
```

manifest/run 记录 bundle ID、源码指纹、输入集合、模型身份及真实版本。V5 不复用旧版本的格式化目录；恢复还要求相同 bundle、源码、数据集、底模、LoRA秩和兼容参数。

历史工具迁移的证明仍要求组件清单中的源／目标大小与 SHA，不能忽略绝对模型身份。当前旧迁移清单不包含新 V5 bundle/model 的完整等价证据，因此把 V5 项目整体迁到另一程序根后，未经新清单证明的历史重试／复用会明确阻止；不静默访问旧根目录。新运行及未移动的当前项目不受影响。

## 格式化与训练映射

以下路径均相对于 V5 `source_root`，不是旧包的同名脚本。

| 动作 | 原始入口／字段 | 接入与校验 |
| --- | --- | --- |
| 1A | `GPT_SoVITS/prepare_datasets/1-get-text.py`；`inp_text`、`inp_wav_dir`、`bert_pretrained_dir`、`opt_dir`、分片和 `version` | 私有分片，集合严格合并；新 `2-name2text.txt`，中文 `3-bert` |
| 1B | `prepare_datasets/2-get-hubert-wav32k.py`；`cnhubert_base_dir`、同一标注快照、分片和 `opt_dir` | 新 `4-cnhubert`、`5-wav32k`；V5 无 Pro 的 SV 特征阶段 |
| 1C | `prepare_datasets/3-get-semantic.py`；`pretrained_s2G`、`s2config_path`、`opt_dir` | 前置真实 V5 底模架构检查；新 `6-name2semantic.tsv`，不能拿旧文件当本次成功 |
| V5 SoVITS | `configs/s2.json` → `s2_train_v3_lora.py` | `model.version=v5dev/v5turbo`，`SynthesizerTrnV3` 选择实际 `CFMV5`；LoRA G，不训练D |
| GPT | `configs/s1longer-v2.yaml` → `s1_train.py` | `pretrained_s1=s1v3.ckpt`；`train_phoneme_path`、`train_semantic_path`来自同一已验证数据集 |

1C 原脚本按底模布局识别内部编码器种类，V5权重使用其 V3 编码器/token路径。应用不改写这条原逻辑；在执行前构造实际 V5 模型并严格检查底模，输入、manifest与后续训练的版本仍是 V5。该内部编码器不是降级为旧训练版本。

私有 `configuration.build_training_config()` 从对应官方模板深拷贝并覆盖真实 WebUI 字段，不写共享临时配置。

| 参数 | V5默认／范围 | 实际字段 |
| --- | --- | --- |
| SoVITS总轮数 | 2；1～16 | `train.epochs` |
| SoVITS保存间隔 | 1 | `train.save_every_epoch` |
| LoRA秩 | 32；16/32/64/128 | `train.lora_rank`，PEFT的r/alpha |
| 梯度检查点 | false | `train.grad_ckpt` |
| G／D底模 | 所选 `s2Gv5*.pth`；D为空 | `train.pretrained_s2G`／`pretrained_s2D` |
| SoVITS批大小 | null表示自动；执行前按真实显存计算 | `train.batch_size`，V5显存GiB除8 |
| GPT总轮数 | 15；1～50 | `train.epochs` |
| GPT保存间隔 | 5 | `train.save_every_n_epoch` |
| GPT批大小 | null表示自动 | `train.batch_size`，显存GiB除2，另遵守实际DataModule夹取 |
| GPT精度 | 原模板16-mixed；可显式32/16-mixed/bf16-mixed | `parameters.gpt_precision` → `train.precision` |
| GPT DPO | false | `train.if_dpo` |
| 最新检查点／中途导出 | true／true | 对应 `if_save_latest`、`if_save_every_weights` |

V5 UI只呈现适用的 LoRA设置，不呈现旧普通SoVITS的文本学习率权重。预训练G/GPT、BERT与HuBERT文件路径可编辑；缺失、实际架构不匹配或选择dev/turbo与权重元数据不一致时阻止执行，不按文件名猜测或自动换分支。

## 私有适配、保存与失败门控

`v5_overlay.py:patched_source_v5()` 只修改项目内适配副本。复用已有受精确文本和源码哈希保护的训练适配，并处理官方新增目录布局：

- 固定单机 rendezvous 地址为 `127.0.0.1`；日志、checkpoint、export全部归属当前模型任务。
- G2PW、LangSegmenter 和BERT/HuBERT使用已安装本地资源，缺失阻止；禁用SDK自动下载。
- 官方 `tools/portable_runtime.py` 在副本里采用实际当前Python运行时；FFmpeg/FFprobe采用显式共享工具绝对路径。
- `tools/my_utils.py` 只有警告输出依赖Gradio，副本替换为Python warnings，不启动或导入WebUI。
- 原数据加载器、采样器、损失、优化器和训练算法保留；增加每轮有限性／实际更新证据及强制末轮保存。

训练之前调用真实加载器／分桶采样器检查可训练集合。V5使用 `TextAudioSpeakerLoaderV4` 和原边界32～1000；GPT使用真实 `Text2SemanticDataset` 与DataModule批大小规则。GPT每GPU每轮至少5批，因为原手动优化首次更新发生在 `batch_idx=4`。小数据原样重复会分别报告独立样本数与加载器条数，不能把重复条数当作更多录音。验收请求还可要求 `require_all_samples=true`，任何输入被实际过滤即拒绝。

`training_evidence.EpochEvidence` 记录每rank每轮实际loss、梯度有限性、更新后参数有限性与optimizer state.step增量。非有限值、零更新、缺轮或恢复失败会中止，不能仍登记可用权重。

`verify_weights.py` 在对应bundle的Python环境构造真实模型检查底模、完整恢复检查点及最终推理导出。V5只需要G检查点；不能把LoRA导出当恢复检查点。要求实际分支元数据、LoRA秩、目标末轮及tensor对应一致。末轮即使未到用户保存间隔也保存；中途导出开关不取消末轮导出。

- SoVITS训练N轮：末轮checkpoint `iteration=N`，导出info含真实 `Nepoch_Siteration`。
- GPT训练N轮：末轮checkpoint `epoch=N-1`；最终推理导出对应N轮。
- 最终receipt至少包含 `validated`、`completed_epochs`、`target_epochs`、`final_export`、`final_checkpoint`、`export_epochs`、`epoch_evidence`、`evidence_path`、`optimizer_updates`。
- 只有receipt通过、owned进程全部结束才登记模型索引。取消／失败撤销本task的新登记，文件与日志保留。

## 推理界面与接口

原生音频制作继续使用 `TaskKind.INFERENCE → worker → inference.py → TTS.run`，不调用HTTP。V5 source/runtime与共享模型分开解析；预训练和微调权重的校验规则不同。dev默认32采样步／CFG1.30，turbo默认4步／CFG0。加速仅在能力确认后启用，否则保留普通路线。

`bundles.acceleration_capabilities()` 只读源码／部署元信息，返回各开关的 `requestable`、`verified` 和原因。部署完成、CUDA Torch和适配文件齐全时可请求Graph，仍默认关闭；Flash还要求安装记录及对应native扩展。元信息接口的 `verified` 始终为false，不宣称实际GPU加速通过。后台按实际GPU／精度检测，必要时以相同模型、设备、文本和参数退回普通CUDA；不会因缺加速包阻止普通路线。

制作页当前仅开放单条合成，2026-10-10移除批量文本、TXT批量导入、勾选多条生成和历史多条整批重试入口；批量导出保留。底层仍兼容冻结每项文本、语种、seed及模型/参考音频身份的历史多条任务，逐项写真实产物清单；部分成功不能自动发布“组合全部可用”。错误、取消或零音频不当作成功，完整消费生成器并验证WAV的有限性、非静音、采样率和SHA。以下是原V5升级阶段的历史验收：原生音频工作区通过真实按钮提交、取消清理、播放／重播、异步导出和草稿重开；预训练dev/turbo中文、turbo英文／日文及微调中文共15条V5 WAV通过，UI按钮另生成1条，旧v4回归另1条。CUDA Graph／Flash Attention均未启用，不作音质或速度结论，见 [V5 验收证据](gsv_v5_validation.md)。

## 验证状态与复跑入口

升级早期的代码检查记录：

- 固定源码278项SHA与提交检查；182个私有Python副本AST通过。
- 旧后端、V5、训练证据、ASR、路径和管理器组合125项回归通过；之后V5专属扩展为14项并通过，覆盖两分支、ASR旧环境例外、bundle拒配、私有路径、旧manifest拒复用、真实固定源码适配、加速可请求／未实际验证的区分、共享词典／下载阻断及真实发布JSON字节。最新训练后端、V5与训练证据组合72项通过。
- `verification/run_v5_acceptance.py` 已实现可恢复的prepare/format/sovits/gpt入口；当时的编译/AST检查没有运行GPU，后续真实结果另列如下。
- 新语言部署7项测试和V5后端14项组合21项通过，使用固定官方缓存和临时程序目录；覆盖幂等、异常现文件／清单保持、下载失败未发布、ZIP越界和符号链接拒绝，无GPU或SDK载入。

最终完整测试为317项、28.596秒、OK（`verification/v5_tests_final.log`）。实际验收已完成43条中文完整1ABC、v5turbo SoVITS/GPT各1轮，真实更新分别为22／5次；末轮检查点、推理导出、有限性与tensor对应校验通过。预训练两分支、英文／日文及新微调导出推理、ASR旧环境路由回归、原生媒体和UI 100%／125%／150%布局及导出均有独立报告。高缩放报告跳过播放和新GPU任务。完整证据及未执行项见 [V5 验收证据](gsv_v5_validation.md)。

已执行的真实验收入口（成功阶段按state幂等复用）：

```powershell
.\.venv\Scripts\python.exe -B -X utf8 verification/run_v5_acceptance.py prepare
.\.venv\Scripts\python.exe -B -X utf8 verification/run_v5_acceptance.py format
.\.venv\Scripts\python.exe -B -X utf8 verification/run_v5_acceptance.py sovits
.\.venv\Scripts\python.exe -B -X utf8 verification/run_v5_acceptance.py gpt
```

prepare仅在 `verification/v5_acceptance_<runid>` 新建隔离项目，复制并核对43份原始中文录音和现有可靠标注，保留原校对元数据；仅4条标记人工已校对。prepare不改写用户项目、原D盘录音、旧标注或全局最近项目索引。最终验收完成后，显式登记「V5 中文训练验收」：先备份最近索引，原2项保留，登记后共3项；证据在本次run目录的 `project_registration.json`。模型及原项目数据未覆盖。保存指针 `verification/v5_acceptance_state.json` 和每阶段不可变请求、日志、状态、receipt；同一成功阶段再次执行不会重复训练。

本次最小验收固定turbo、SoVITS1/GPT1轮、batch4、LoRA32、GPU0、GPTprecision32、每轮保存，真实训练及最终导出载入已通过。这证明接入与真实产物链路，不等于模型训练质量或推荐正式训练轮数。`run_v5_inference_acceptance.py` 的预训练两分支、中/英/日及微调推理也已完成；实际轮次、更新数、产物路径和UI报告见 [V5 验收证据](gsv_v5_validation.md)。V5 dev训练、其它语种训练、多轮收敛、续训恢复及加速仍未执行。

## 回退与保护

升级前快照在 `verification/v5_upgrade_20261007_155609/before`。需要回退时停止并等待owned任务进程树清理，恢复应用代码快照；继续选择旧版本使用原 `tool/gsv` 运行时。V5目录和新side草稿可以保留，不影响旧版本选择。无需移动、覆盖或删除用户项目、旧模型、旧训练证据或GSV原目录。

不要把新的V5导出挂到旧v4记录、不要对旧请求改bundleID、不要把未验证目录视作可续训。跨bundle恢复不成立；原任务日志和参数保持不可变。任何后续依赖升级应在新的命名bundle中验证并重新固定源码／模型／环境清单，不能原地升级旧运行时来解决V5问题。
