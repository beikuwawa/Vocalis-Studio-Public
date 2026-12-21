# 第三方组件恢复与模型配置

以下安装命令用于开发夹具和历史组件维护。日常合成、训练和识别在组件管理登记已有目录，详见 [本地 GPT-SoVITS 配置](local_gsv_sources.md)。导出 FFmpeg 仍使用本页的独立组件入口。

Git 仓库保存自研适配代码、依赖说明和来源基线；不保存整套 Python／CUDA 运行库、大模型、训练数据或用户语音。恢复组件后仍需在目标机器做真实预检，不能把原机器的验收记录或 JSON 状态当作新机器已通过。

## 1. 固定目录与环境

从仓库根运行命令。路径以应用文件位置解析，不能通过 `VOICEWT_GSV_ROOT` 将生产任务暗中切回外部目录。

| 组件 | 目录及当前基线 |
|---|---|
| GUI | `.venv/Scripts/python.exe`，Python 3.11.5／PySide6 6.7.3 |
| 旧 GSV 与 ASR | `tool/gsv/runtime/python.exe`，Python 3.9.13／Torch 2.7.0+cu128 |
| 固定 V5 源码 | `tool/gsv/bundles/official-v5-a3035089`，commit `a3035089c65ca63eb7777a4b0dafd198ebe36cda` |
| V5 运行时 | 上述 bundle 的 `runtime/python.exe`，Python 3.12.10／Torch 与 torchaudio 2.7.1+cu128／transformers 4.51.3 |
| 共享模型 | `tool/gsv/GPT_SoVITS/pretrained_models`、`tool/gsv/tools/asr/models` |
| 模型任务 FFmpeg | `tool/gsv/runtime/ffmpeg.exe`，由 GSV 组件保留 |
| 导出／效果预览 FFmpeg | `tool/ffmpeg/ffmpeg.exe`、`ffprobe.exe`，固定 Gyan Essentials 9.0.2；不替换 GSV 的 FFmpeg |

保持 GSV 原来的 `GPT_SoVITS`、`tools`、`runtime` 相对结构。用户音频、标注、模型微调结果和缓存按应用现有规则存放，不写入第三方代码目录。不要把不同 Python 的 `site-packages` 混入同一环境。

### 已激活统一环境的本机

有效 `tool/gsv/runtime_selection.json` 优先于上表旧解释器路径，使用 `tool/gsv/runtimes/unified-py312-cu128-v1/{runtime,resources,bin}`；四款训练／推理与 ASR 共用 Python3.12.10／Torch2.7.1+cu128。组件清单与应用 `runtime_profile_baseline.json` 双重固定，未知／混合环境拒绝，无效激活不回退。GSV 工具 FFmpeg 来自该 profile 的 `bin`，导出 FFmpeg仍独立。

原两套环境保留用于回滚。激活期间 `install.bat` 的写安装／修复及旧 V5 runtime/dependencies 入口明确阻止；只读检查验证统一环境，不再启动两个旧解释器。**这里没有提供经过新机验收的统一下载／安装包**，不要用旧完整包覆盖已激活环境。验证、依赖例外与回滚见 [统一环境说明](gsv_unified_runtime.md)。

## 2. 统一恢复四款核心组件

保留的版本为 **V2 Pro Plus、V4、V5 Dev、V5 Turbo**，及现有基础 ASR。安装器将这些模型作为一个组件集合补齐，不提供按模型临时下载。GUI 中只保留“四款完整安装”预设；旧 `v5`、`legacy` 预设键仍可读取，但都表示完整模型集合。FFmpeg 单组件检查等诊断范围仍可使用。

新的裁剪身份是 `vocalis-gsv-core-v1`，由 `voicepack_backend/gsv_profile.py`、独立的 `source_baseline_core_*.json` 及精确资源策略 `gsv_core_removed_assets.json` 共同定义。它移除旧版本独占权重、WebUI／HTTP入口、UVR、附带降噪和独立音频切分工具；保留 ASR、文本分句、解码／重采样及必要训练特征处理。不能因为文件名含 `v3` 就删除共享 `s1v3.ckpt`，也不能删除包含 Pro Plus 的整个 `v2Pro` 目录。

旧来源仍是 Windows 整合包 **GPT-SoVITS-v2pro-20250604-nvidia50**，其两个187文件原始源码基线保持不变。固定公共下载归档为 **8,835,144,925字节**，SHA-256 `97b4edcd451c42357db7e26e6c1c877ca5d85144fe97beaff6d7005d35bee008`。本轮没有重新发布更小的远端运行包：安装器先校验该上游归档，在其私有暂存副本中按严格父基线投影，再发布核心组件。原始归档、临时提取及下载缓存占用单独统计，不能算作已安装体积节省；不设60 GiB或其他最低空间指标，也不承诺预定安装体积。

从仓库根使用统一入口：

```powershell
.\install.bat --dry-run
.\install.bat --yes
.\install.bat --check
# 明确导入匹配的已有完整组件，仅复制其私有副本后裁剪：
.\install.bat --yes --source '<已解压且匹配完整基线的GSV目录>'
```

前两条的区别是：`--dry-run` 只报告计划，`--yes` 才允许实际下载和安装。`--source` 原目录不裁剪、不移动、不删除；用户模型与输出仍保留。未知／混合基线或已存在的冲突组件不覆盖。公开 `deployment copy-gsv` 命令现在只接受已校验的 core profile；它不能再将未裁剪原包直接写入正式目录，请改用上面的统一 `--source` 入口。内部部署函数仍供安装器及诊断测试复用。

安装器私有暂存使用 `.gsv-core-projection.json` 记录父基线、目标基线、资源策略和精确删除计划。中断恢复重新校验保留文件及尚未删除的原文件，不把已移除模块重新下载回来。`gsv_profile.json` 和最终组件清单分别绑定源码与完整安装文件；不能手工拼造一份“已安装”清单。有效完整旧部署保持可识别，但本轮不会因检查就原地删除或自动替换生产组件；应用裁剪候选前须按独立验收及回滚方案操作。

复制和公开来源见 [deployment.py](../voicepack_backend/deployment.py)、[安装器](../voicepack_backend/setup_install.py) 和 [共享资源清单](../voicepack_backend/setup_assets.py)。原包各权重、CUDA和依赖的再分发条件仍须分别核对。此次回归不代表全新机器完整安装已通过，目标机器仍须执行实际预检与短合成。

安装器解压时若按既有策略跳过文件，`verification/install/av-skipped.json` 同时是 import 验收依据。失败后即使源码及组件哈希一致，重跑也必须复验；不要删除该记录来清除失败。`--check` 会真实复验但不改写验收记录。完整下载缓存命中记录为 `verified_cache`，不代表本次访问过网络。恢复、代理与界面互斥的修复及验收边界见 [PR #2 修复记录](pr2_fixes_validation.md)。

## 3. Faster-Whisper large-v3

固定来源为 [Systran/faster-whisper-large-v3](https://huggingface.co/Systran/faster-whisper-large-v3/tree/edaa852ec7e145841d8ffdb056a99866b5f0a478)，修订 `edaa852ec7e145841d8ffdb056a99866b5f0a478`。正式位置：

```text
tool/gsv/tools/asr/models/faster-whisper-large-v3/
  model.bin
  config.json
  tokenizer.json
  preprocessor_config.json
  vocabulary.json
  README.md
```

权重为 CTranslate2 格式，3,087,284,237字节，SHA-256 `69f74147e3334731bc3a76048724833325d2ec74642fb52620eda87352e3d4f1`。所需大小／SHA／Git blob 在 `deployment.py` 中固定；不要混用原版 Whisper 权重。

已有同修订缓存时显式指定位置；默认不下载：

```powershell
.\.venv\Scripts\python.exe -m voicepack_backend.deployment publish-whisper --tool-dir '.\tool' --cache-snapshot '<同修订HF缓存目录>' --readme-file '<该修订README.md>'
```

仅在明确准备获取模型时增加 `--allow-download`，从固定修订补齐缺失文件，保留 `.part` 续传状态并校验后发布。该模型约3.09GB；不将它上传为源码或以 LFS 整体推送。FunASR 则引用已有 Paraformer／VAD／标点本地模型，界面设置共享目录，不会为每项目复制一份；可用语种和资源缺失由真实预检决定。

## 4. V5：隔离恢复而非覆盖旧包

官方源码：[固定 commit](https://github.com/RVC-Boss/GPT-SoVITS/tree/a3035089c65ca63eb7777a4b0dafd198ebe36cda)。V5模型：[固定修订目录](https://huggingface.co/lj1995/GPT-SoVITS/tree/8f8857563c040d542de108a2c18b0425abd6c9c5/gsv-v5-pretrained)，修订 `8f8857563c040d542de108a2c18b0425abd6c9c5`。

| 文件 | 大小／SHA-256 |
|---|---|
| `s2Gv5dev.pth` | 766,385,517B；`16c11fc588a9229a479316a11fc0f518087e79773f5271666a90b39d50460407` |
| `s2Gv5turbo.pth` | 766,406,144B；`287b32a06b7d486f5303ec520468b0728fb01aac8b0f5d86fd5455c9a1d3e022` |
| `vocoder.pth` | 57,761,163B；`b7543c83222aa2105bb4efb56845086bc5f2eeba61243d723ffa062052b3221f` |

保留 `GPT_SoVITS/pretrained_models/gsv-v5-pretrained` 子结构。V5同时需要共享 `s1v3.ckpt`、BERT、HuBERT、Chinese2/G2PW、OpenJTalk词典及本地英语NLTK资源，三个新文件不是完整环境。统一安装器会先补齐共享 `s1v3.ckpt`；其当前身份为155,284,856B／SHA-256 `87133414860ea14ff6620c483a3db5ed07b44be42e2c3fcdad65523a729a745a`。共享资产来源先核对固定官方仓库；要求与默认路径见 [bundles.py](../voicepack_backend/bundles.py)、[语言资源校验](../voicepack_backend/language_resources.py) 和 [V5部署实现](../voicepack_backend/v5_deployment.py)，不要复用私人微调权重来伪装预训练模型。

`v5_deployment` 的公开修复命令也必须走统一安装器。无 `--yes` 只说明正确入口并退出，不执行下载；明确确认后补齐四款模型及其依赖，不再直接发布一套未经裁剪的 V5 源码：

```powershell
.\.venv\Scripts\python.exe -m voicepack_backend.v5_deployment --help
.\.venv\Scripts\python.exe -m voicepack_backend.v5_deployment models --app-root '.' --yes
```

`source`、`models`、`runtime`、`dependencies` 四个历史命令名保留兼容，均按这一规则执行；日常优先使用 `install.bat`。内部 `source()` 仅为安装器私有暂存取得固定上游内容。已有合法 core profile 时只核验，不用原始源码补回故意移除的入口。

V5 独立运行时仍为 Python3.12.10、Torch／torchaudio2.7.1+cu128、transformers4.51.3；旧运行时的 Torch2.7.0+cu128保持不变，轻量化不通过降级Torch实现。`voicepack_backend/v5_requirements.txt` 仅保留合成、必要训练预处理和 GPT／SoVITS训练所需依赖，不引入 UVR／独立降噪／切分依赖。其中若干包仅限制版本范围，**不是全量可复现锁文件**；目标机器仍须保存安装报告并重新验收，不能声称逐包等同原机器。

英文NLTK资源也有独立显式入口：`.\.venv\Scripts\python.exe -m voicepack_backend.v5_language_deployment --app-root '.'`。正常模型任务禁止下载兜底；资源缺失应先部署并校验。需要数GB依赖和磁盘空间，时间取决于网络／机器，不保证一次命令即可覆盖旧包全部语言资产。

## 5. 导出 FFmpeg

实际部署入口：

```powershell
.\.venv\Scripts\python.exe -m voicepack_backend.deploy_ffmpeg --help
.\.venv\Scripts\python.exe -m voicepack_backend.deploy_ffmpeg --app-root '.'
```

它使用 [Gyan Windows Builds](https://www.gyan.dev/ffmpeg/builds/) 的固定9.0.2 Essentials ZIP，发布SHA-256 `60f467265b1e312373dbcd92200c2618a74850f98d3d078e94296bb3fa2047ba`，暂存续传后验证版本、滤镜和编码能力，再放入 `tool/ffmpeg`。执行时会获取约109MB组件；不改GSV运行时的FFmpeg，不在模型推理时自动安装。

## 6. 许可、配置和验证

保留来源说明、SHA基线及所有必要许可原文，包括 GSV MIT、BigVGAN及其所含许可、Python及包NOTICE、Whisper上游代码许可、Gyan静态构建GPLv3。`tool/licenses` 可保存小型材料；不要因忽略二进制而丢弃许可证。GSV根MIT不自动覆盖模型、CUDA、其他库或游戏素材；模型仓库README的许可声明也不能冒称它含独立LICENSE。部署后的实际清单、许可证文本及缺口须本地逐项核对；源码基线不能替代完整运行库再分发许可审核。此处未选择或授予自研应用开源许可证。

组件／模型路径通过 UI 的现有设置以及应用侧默认路径配置，不将自己的模型或音频绝对路径提交到共享配置。项目配置由项目创建流程生成，不需要提交真实 `project.json` 作为模板。空战自有台词表、个人参考、训练素材和声音成果应保存在仓库外或被忽略的用户工作区。

恢复后用各运行时核对版本（只读，不加载模型）：

```powershell
& '.\tool\gsv\runtime\python.exe' -I -c 'import sys; print(sys.version)'
& '.\tool\gsv\bundles\official-v5-a3035089\runtime\python.exe' -I -c 'import sys; print(sys.version)'
& '.\tool\ffmpeg\ffmpeg.exe' -version
```

设备检测要在实际GSV解释器内完成；Windows显示GPU编号不能作为CUDA编号。通过应用“重新检测”核验实际CUDA张量运算、精度与设备，随后用自己有权使用的短参考做隔离合成、解码和播放检查。CPU／多卡／加速能力依目标环境实际结果判断。真实训练、个人模型和素材相关测试都有额外前提，不能仅凭 GUI 启动、安装成功或纯单元测试宣称模型链路已通过。
