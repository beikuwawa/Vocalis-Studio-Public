# GSV 四款核心组件裁剪与验收

## 1. 范围与现场保护

本次候选 profile 为 `vocalis-gsv-core-v1`。隔离分支 `gsv-lightweight` 基于 `b97cef474a887468484e567e0bfdf7c5776d7c59`，工作目录为主工程的 `verification/gsv_lightweight_workspace`。生产 main、生产 `tool/gsv`、项目、模型和素材不原地裁剪；未推送、未合并、未自动切换生产。核查时 GitHub PR #1、#2、#3 均为 merged，不沿用早期草稿状态。

只保留可执行型号 `v2ProPlus`、`v4`、`v5dev`、`v5turbo`；历史 V1/V2/V2 Pro/V3 草稿、任务和用户权重仍可读取，禁止静默改型号执行。ASR 不受模型版本入口限制。没有新增数据集处理工具、候选择优、常驻后端或生成算法。

## 2. 来源与严格身份

- 旧组件标签为 `GPT-SoVITS-v2pro-20250604-nvidia50`，不能由标签编造 Git commit。原内置及固定公共归档分别对应两套独立187文件基线，不能逐文件混搭。
- V5 源码固定上游提交 `a3035089c65ca63eb7777a4b0dafd198ebe36cda`；裁剪前278文件全部匹配。实际权重头经上游 `process_ckpt.py` 的识别表核对，确为 Dev/Turbo 两种，不叫“V4合并版”。
- 本次裁剪后旧版178文件、V5 230文件，使用新增 `source_baseline_core_legacy.json`、`source_baseline_core_legacy_original.json`、`source_baseline_core_v5.json`。完整上游基线保留不改。
- 模型固定发布修订 `8f8857563c040d542de108a2c18b0425abd6c9c5`。九件主底模、声码器及SV的大小和SHA已对照官方发布元数据；BERT、HuBERT、G2PW及语言资源继续沿用原校验。
- `gsv_profile.json` 同时绑定 profile、原基线、原指纹、核心指纹、独立基线文件SHA；已安装组件还须与其 `component_manifest.json` 一致。不存在“只降低旧187/278检查数量”的接受路径。
- 原有用户模型/数据集的源码证明只允许**同一固定上游完整基线与其裁剪子基线**等价；其余模型SHA、数据修订和归属仍检查。不会把两种旧整合包或未知混合文件认作等价。

固定来源：[官方源码提交](https://github.com/RVC-Boss/GPT-SoVITS/tree/a3035089c65ca63eb7777a4b0dafd198ebe36cda)、[权重发布修订](https://huggingface.co/lj1995/GPT-SoVITS/tree/8f8857563c040d542de108a2c18b0425abd6c9c5)。只读取了源码与发布元数据以核对本地SHA，没有重新下载模型。完整比对记录在 `verification/lightweight/upstream_fixed_source_verification.json` 和 `upstream_retained_weights_verification.json`。

本次实际核心指纹：

| 组件 | 裁剪后 source_fingerprint |
|---|---|
| 原内置旧版 | `19fecfa029d1b32b182361e8a8ad9bd56630138ddbb419d08d13ead9ace4a774` |
| 官方 V5 | `274219b55c5ae356f3044e1c72c96c4198dfd3224ebf3134234c7083646581fa` |

## 3. 实际保留与移除

| 归属 | 处理与依赖理由 |
|---|---|
| `v2Pro/s2Gv2ProPlus.pth`、`s2Dv2ProPlus.pth` | 保留 Pro Plus 生成器/判别器；不能删除整个 `v2Pro` 目录 |
| `gsv-v4-pretrained/s2Gv4.pth`、`vocoder.pth` | 保留 V4 LoRA 底模及声码器 |
| `gsv-v5-pretrained/s2Gv5dev.pth`、`s2Gv5turbo.pth`、`vocoder.pth` | 两款 V5 与共享声码器全部安装 |
| `s1v3.ckpt`、`sv/pretrained_eres2netv2w24s4ep4.ckpt` | 前者四款共用GPT；后者 Pro Plus 所需；不是按旧名字删除的对象 |
| BERT、HuBERT、G2PW、中文/日语/英语等前端与词典 | 保留文本和参考条件、训练特征；文本分句不是音频切片 |
| BigVGAN Python模块、AP_BWE、`g_24kto48k.zip` | 前者TTS仍导入；后两者含实际加载的超分权重，ZIP后缀不代表可删归档 |
| `prepare_datasets/1-get-text.py`、`2-get-hubert-wav32k.py`、`2-get-sv.py`、`3-get-semantic.py` | 保留实际训练预处理及合并链 |
| `s2_train.py`、`s2_train_v3_lora.py`、`s1_train.py` | 分别用于 Pro Plus、V4/V5 LoRA及全部GPT，v3命名的共享LoRA入口保留 |
| Faster-Whisper、FunASR、large-v3与原有ASR模型/语言配置 | 保留，不更换引擎或缩减语言 |
| V1/V2/V2 Pro/V3 独占底模、V3 BigVGAN **模型** | 按逐文件固定大小/SHA移除，仅裁剪安装器拥有的副本 |
| `tools/uvr5`、`tools/denoise-model`、`cmd-denoise.py`、`slice_audio.py`、`slicer2.py` | 移除独立工具及独占资源；无替代数据集模块 |
| WebUI/API/独立标注UI/Notebook/构建文档入口 | 移除随包独立界面；端内任务仍走现有QProcess/JSON/WindowsJob |
| 旧运行时 Gradio4.24.0、gradio_client0.14.0及其两件命令启动器 | 按本机RECORD及反向依赖审计移除；`my_utils`唯一Warning引用由私有overlay转warnings，不改音频数学逻辑 |
| 有对应源文件的 `.pyc`、已安装G2PW下载归档 | 可重建缓存/已完成安装归档省略；无源字节码不按扩展名盲删 |
| CUDA/cuDNN/其他运行库 | 保留。发现约3.39GB相同字节的重复DLL，但尚无完整加载、Windows安装/迁移/卸载证明，不做硬链接或DLL去重 |
| LICENSE/NOTICE | 保留；被移除包内许可复制至 `retained_licenses/<原路径>`。没有借裁剪授予应用或模型新许可 |

全部实际路径、大小和SHA见 `verification/lightweight/gsv_inventory.json`、`voicepack_backend/gsv_core_removed_assets.json`、复制清单及 `verification/lightweight/final_disposition.csv`；运行库未做按包名猜测的大范围卸载。V5 requirements 只声明保留能力依赖，Torch版本不变。

主要应用改动为：`version_policy/configuration`与版本选择器管理可执行范围；`gsv_profile/source_baselines/bundles/preflight/asr/relocation`管理裁剪身份及严格兼容证明；`setup_install/deployment/setup_assets/v5_deployment/component_plan`和安装UI管理四款安装闭包、投影、恢复及发布；`worker/inference`修正脚本引导及新项目预检；`overlay/training_evidence`修正训练证据观察时序。打包规则、许可来源、测试及开发文档同步更新。没有改动DSP、音轨编辑或GSV数学算法；逐文件SHA清单在 `verification/lightweight/acceptance_summary.json` 的 `source_files` 中。

## 4. 安装、恢复与空间

模型相关组件构成一个安装闭包：旧运行时、共享资源、V5源码、V5运行时与V5模型一起安装。原兼容CLI组件键保留，但不会产生“只装一款底模”的新路径。默认安装还包含ASR；不在正常生成时隐式下载。

安装流程为校验完整固定来源 → 安装器自有暂存投影 → 独立核心基线验证 → 完整文件清单 → 安全发布。投影前保存意图，断电/中断后只按原来源、策略、保留文件SHA恢复；未知文件、用户资产、混合源码或目录链接都阻止裁剪。已验证core的恢复不把WebUI、旧底模等下载回来。`verified_existing`不能绕过既有硬失败后的import复验。

原有完整组件不因运行检查而原地改造。`--source`读取原目录并复制到自有暂存；低层原包直接发布CLI已关闭，确认安装统一走现有安装器。源码、组件和下载守卫仍严格验证。

已核实的嵌套V5仅在安装器自有副本中分别投影，不把根侧旧版基线当作嵌套组件的证明。可重建缓存由复制与安装共同的只读规划器识别：限定PEP3147路径、目标解释器tag/magic、PEP552 flags=0和对应源码；删除前冻结并复核字节码及源码SHA。因复制未保留mtime而失效的timestamp cache也可再生，但不删flags=1/3、无源、未知格式及标准库ZIP成员。`.gsv-generated-cache-pruning.json`保留断点证明；已发布组件的检查不会执行清理。

| 2026-10-20 初始独立复制 | 文件逻辑字节 |
|---|---:|
| 原 `tool/gsv` | 27,263,649,076 |
| 验证后的核心副本 | 23,954,604,281 |
| 候选安装体积差额 | **3,309,044,795（约3.31GB／3.08GiB）** |

原目录仍完整保留，实际磁盘同时多了一份约23.95GB隔离副本，**不能把差额称为生产磁盘已释放**。不设最低剩余空间指标；初始归档仍是8.84GB，需要暂存和解压，下载量未随最终安装体积减少。校验后重新生成的合法缓存另记，不计为用户资源删除。逐目录统计以隔离最终大小清单为准。

下列为四款真实训练、推理及ASR结束后的最终复核（子目录有包含关系，不能重复相加）。84个再生pyc增加2,431,242字节，核心树为23,957,035,523字节，差额3,306,613,553字节；复核原目录大小/mtime、187/278源码及九件底模SHA均未变：

| 目录 | 原逻辑字节 | 验收后核心逻辑字节 |
|---|---:|---:|
| `GPT_SoVITS` | 6,758,892,750 | 4,678,775,435 |
| `runtime` | 7,805,214,453 | 7,660,164,872 |
| `tools`（含ASR） | 5,152,786,632 | 4,399,820,388 |
| `bundles/official-v5-a3035089`（含其运行时） | 7,546,230,772 | 7,218,204,749 |

实际检查未发现未知文件丢失；525份许可SHA保留。完整清单80,089文件还独立做了一次SHA复验（108.812秒），共享资源、Whisper、V5及FFmpeg清单等8项CPU检查通过，7份组件元数据前后SHA未变。该检查禁止网络、部署写入、子进程与GPU，不能冒称重新安装或GPU探测。

### 真实本地来源恢复

另在独立shadow-app执行了真实 `Installer._owned_source` → 两套profile投影 → 便携路径修正 → `copy_gsv` 安全发布 → 安装器完整复验。来源为只读的生产完整组件；测试明确禁止网络、下载、pip和GPU子进程，不用小文件替身代替这次文件复制。

| 阶段 | 实测秒数 |
|---|---:|
| 复制完整来源103,457文件 | 440.562 |
| 旧版及嵌套V5投影 | 324.344 |
| 复制并安全发布核心组件 | 538.984 |
| 发布后安装器全清单SHA复验 | 39.078 |

独立恢复目标为80,093文件、23,968,119,513字节，完整清单、两套源码身份、V5运行时元数据/语言资源和九件主权重全部通过；来源前后103,457文件、27,263,649,076字节，清单未变。最终逻辑差额为**3,295,529,563字节（约3.30GB／3.07GiB，12.09%）**。复制流23,968,120,323字节包含规范化前的users.pth，最终文件比该流少810字节，不混用两个口径。

源复制流SHA与已独立复验的目标清单逐项对账：80,085个保留或受控元数据文件、23,372个有固定删除/缓存证明的原文件、6份生成元数据和2份许可副本；没有不明变化。该目标包含可恢复投影记录，体积与首个验收副本分开统计，不能用缓存/元数据差异冒充额外裁剪收益。恢复与对账结果见 `verification/lightweight/installer_source_recovery_20261020_224306_c2ef1f/actual_install_source_check.json`、`source_publish_reconciliation.json`，执行脚本为 `verification/lightweight/verify_installer_source_recovery.py`，逐项日志为 `verification/lightweight/installer_source_recovery_actual.log`。

上述体积统一统计GSV根内文件。原/恢复目标根外的 `tool/component_manifest.json` 分别占27,582,647/39,725,753字节；将主清单也计入后，两者为27,291,231,723/24,007,845,266字节，差额3,283,386,457字节。`final_target_filesystem_check.json` 记录实际目标统计及四份新增投影/缓存恢复记录。它们属于完整性证明开销，未伪装成模型资源。

这次实际验证的是**已有本地完整组件的离线恢复**，不是联网新机器下载、依赖安装或卸载。验收副本与上述恢复目标均占用额外磁盘；原组件尚未删除，备份、暂存和验证副本均不计作已释放空间。

## 5. 验收记录与边界

### 已实际执行

- 裁剪前完整旧187/V5278基线核验，独立复制、逐目标文件内容复读校验，投影后独立核心178/230核验。
- 四件真实 V5 Turbo 单条任务：中文、日语、英语、中文重新生成；原生Qt/QProcess/WindowsJob/实际CUDA RTX5090半精度，所有运行库/权重从隔离tool解析，无WebUI/HTTP。三语言每种65项，参考语言独立。
- 四次均自动入轨、不自动播放、每生成版本自动DSP一次；原生播放/重播、两来源、按帧裁剪/撤销及安全导出完成，入轨后自动/手动增益DSP计数均0。人工听感未验收。
- 一件真实基础ASR：旧3.9运行时、Faster-Whisper1.1.1／CTranslate2 4.6.0、local large-v3、CUDA/float16，4.263秒 `10.wav` 有效识别并输出非空四列ZH标注。记录实际模块与CUDA DLL路径；不把自动转录当人工校对。
- 两套运行时分别直接 `-I -B worker.py --help` 及 `inference.py --help` 均成功。修复了脚本模式包引导顺序；新的预训练合成项目以project.json身份为准，无需伪造训练草稿。

### 自动测试与故障注入

- 最终安装/恢复及核心组合285/285通过、0 skip，包括此前PR2的import复验、pip错误、重试、Qt对象生命周期、真实localhost HTTP deadline/清理。第一次沙箱执行的5项socket权限失败（WinError10013）原日志保留；同套测试在正常Windows用户权限下原样通过，未改超时、断言或跳过测试。不是完整互联网安装。
- 额外解压/资源测试154通过、9因固定缓存或7za未安装而未执行，保留原skip，不用空文件冒充组件。
- 最终核心/缓存路径保护组合33/33：未知/混合身份、修改源码/旧权重、用户资产、链接、许可、精确父子指纹及冲突组件清单。另在真实NTFS、非管理员令牌下验证3个stage内部junction拒绝用例，包含`exists=False/is_symlink=False`的悬空junction；目标文件SHA及目录保持，仅拆除本次链接本身。词法路径直接lstat，只忽略不存在；权限异常不会被当作不存在吞掉。
- 根侧关联回归96/96通过（profile、安装、V5/旧推理契约、ASR），包含新增“无训练草稿预训练项目可用”和“身份冲突仍拒绝”。不同命令有重叠，不将重复通过相加为独立用例数量。
- 最新profile、源码路由及迁移音轨兼容组合45/45通过；AMP证据适配关联88项通过。模拟溢出/失败不能代替真实训练验收。
- 版本/训练/合成UI、TaskManager、resident协议及取消回归均有独立日志，模型替身测试不当成真实训练。
- 追加的退役名称覆盖审计及训练UI/队列恢复、ASR历史、工具路径和resident缓存组合59/59通过。剩余旧名称有历史或共享核心用途，不能机械删除；未进行昂贵的全量discover。
- 独立终审发现并修复嵌套库存恢复过度信任journal目标集合的问题。故障注入原证据保留；修后相同探针拒绝伪造保留文件缺项，四项针对性恢复回归通过。详见 `verification/lightweight/final_scope_audit.md`，不把模拟故障计作生产数据损坏。

### 四款真实训练与新配对推理

使用独立四条已校对样本（18.213秒）、SoVITS/GPT各1轮、batch1，原有混合精度；不是完整数据集微调或音质验收。每款均通过真实1A/1B/1C、实际更新、末轮检查点/导出张量核验，再在新请求中使用本次两件新导出合成有效WAV。

| 型号 | 格式化/秒 | SoVITS 1轮/秒 | GPT 1轮/秒 | 新配对真实推理/秒 |
|---|---:|---:|---:|---:|
| V2 Pro Plus | 100.248 | 168.161 | 88.612 | 97.586 |
| V4 | 65.350 | 137.011 | 84.558 | 99.897 |
| V5 Dev | 101.220 | 136.723 | 98.439 | 84.694 |
| V5 Turbo | 108.284 | 153.858 | 94.921 | 86.052 |

四条源样本均进入加载器；上游小数据重复后出现100条内部加载项，不代表100个独立样本。Pro Plus实际D/G更新95/88，AMP跳步5/12；三款LoRA的G均实际更新100次。四款GPT均实际更新16次，跳过8次初始AMP溢出；跳步没有计入更新。每项完整任务ID、参数、设备/模型PID、优化器证据、检查点和导出SHA及音频在 `verification/lightweight_training/four_model_validation.md`、`measured_summary.json`、`measured_stages.csv` 和 `run_state.json` 中。

V4、V5 Dev和V5 Turbo的SoVITS训练产物为LoRA，仍依赖对应底模及声码器，不是脱离这些组件的独立完整模型；Pro Plus按其原普通训练入口处理。GPT及各自的底模配对没有改名伪装版本。

四条新配对WAV均完整解码、有限且非静音；分别是32kHz（Plus）或48kHz，实际规格以逐项记录为准。两套运行时均使用同一真实RTX5090、CUDA及原半精度。最终OS快照40个已知执行PID均已退出，隔离GSV Python进程为0；原四条音频、复制品及原标注元数据SHA未变。没有进行主观音质评价。

真实训练发现的既有验收适配问题也保留诊断：旧SoVITS适配会在GradScaler应跳过的初始溢出批次直接抛错；旧GPT适配在Lightning解除梯度缩放前检查梯度。应用私有overlay现按两套实际Lightning2.4的相同时序，在unscale之后读取同一raw optimizer的明确found_inf。原官方scaler.step/update、训练精度及算法不变。AMP跳步记录scale/found_inf、实际优化器计数0，不计作更新；非AMP异常、非有限loss/权重及整轮没有真实更新仍失败。仅用严格证据接受后续实际更新，未删除有限检查或降Torch。

### 限制

- 完整新机器下载/解压/依赖安装、跨机器安装、卸载、另一卷迁移没有实际执行；已验证的是当前机器隔离副本、安装器测试及现有环境。
- 没有重新下载8.84GB旧归档，未实际核对该归档全部非源码基线辅助文件与当前精确删除策略的差异。策略遇到未知/不同文件会安全拒绝，不能由两套187源码测试推断所有归档内容均可裁剪；完整新装仍是应用候选前的验收范围。
- 未真实执行全部ASR引擎/语种、多CUDA卡/CPU/可选加速，不等同删除这些能力。
- 本次未进行长训练、恢复续训、质量对比或主观试听；没有承诺减小模型显存、提升合成速度或保持所有声音听感完全一致。
- 第一次隔离原生生成因新项目没有训练草稿而预检失败，修复后完整重跑通过；ASR/训练在受限沙箱的Path.resolve权限失败也保留日志，正常Windows权限执行另记，不伪报第一次通过。

## 6. 后续落地与回滚

本轮不自动应用。下一步若获批准：先关闭模型/安装任务并释放会话，保存应用源码与组件manifest备份；核对生产组件来源及用户额外文件，复制到独立暂存并按本profile验证；保留生产原目录后发布新的tool组件，核对项目引用和历史父子证明，短推理/ASR/加载复验后再使用。任何未知或被修改资源先停止，不按名称删除。

回滚恢复配套应用代码、原组件目录和manifest，用户项目/音频/模型不动。备份不计入节省空间；只有另获用户明确授权后才可处理旧组件备份。本分支与隔离副本保留供审查，不推送/合并main。
