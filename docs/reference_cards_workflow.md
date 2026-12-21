# 参考音频卡片

## 迁移后的来源校验

卡片与已冻结请求保留原始相对路径。来源预检和卡片偏离提示均通过现有迁移证明解析地址，再比较实际参考；不把迁移前目录名当作用户修改。文本、语言、项目／说话人归属及音频 SHA 检查保持有效。保存卡片仍不自动应用，已提交任务的参考快照不变。

参考卡片用于复用自己的参考音频及准确文本。空战制作上部和自由文本合成提供同一操作方式，沿用项目现有模型选择、任务队列、试听及导出流程。

2026-10-10制作页取消多条合成入口，不改变卡片管理、选择、参考冻结或任务锁定规则。下文卡片阶段的真实批量请求按原日期保留为历史证据；当前仅逐条生成，历史成果仍可试听及批量导出。

## 使用方式

1. 打开项目并选择说话人。参考卡片条显示该说话人的卡片，点击「管理…」进入卡片管理页，可查看已有卡片、编辑、移除或新增；卡片数量没有硬性上限。空库显示新增入口。
2. 点击「新增参考」进入编辑页，或双击已有条目主体载入保存内容。列表单击只选中，不编辑或应用参考。小箭头旋转并展开试听区，再次点击收起，展开不自动播放；播放／暂停、进度和时长均为独立控件。叉号提示「删除参考」，确认后仅移除记录，取消保持卡片。从制作页新增时预填当前参考，训练入口没有当前参考时显示空白编辑页。填写便于识别的名称、自己的参考音频、音频实际说出的文本和参考语言。编辑页可返回管理页，未保存的修改会先确认。当前界面提供中文、英语、日语参考语言；合成目标语言仍由所在制作流程决定，空战本阶段固定中文。
3. 点击编辑页的「播放」使用原生播放器核对音频。对应文本可以手工填写，也可以使用可选的「识别文本」生成待校对候选。点击「保存」后在后台检查完整音频并复制到项目；成功后回到管理页，失败保留编辑输入。参考须为3～10秒、非空且可完整解码，当前文件上限64MiB。
4. 点击上方卡片，同时应用参考音频、文本和语言。模型、权重、设备、待生成台词和其他合成参数保持当前值；选卡完成后生成按钮才恢复。
5. 手动修改参考时界面显示偏离状态。可保存当前参考为新卡片，或明确更新所选卡片。保存更新后当前参考保持原值，重新点击卡片才应用新修订。
6. 项目有生成任务时，手动参考及卡片写入锁定，管理窗口可只读查看和试听。自由文本版本切换可能读取另一份参考草稿，因此也在活动生成期间禁用，并拒绝间接切换载入；说话人仍可切换查看，任务归属保持冻结。取消实际完成或任务结束后恢复编辑。
7. 移除卡片只移除库记录，当前参考、用户原文件、旧资源及已有生成音频保留。现有手动参考流程可继续使用。

名称是个人备注。参考的表达、模型和参数共同影响生成结果；本功能没有新增情绪训练或情绪推理参数。

## 2026-10-09 参考列表交互验收

本次增量仅调整管理列表：主体双击编辑、箭头展开试听、叉号确认删除。单击、展开和试听均不应用参考、不提交合成；主页面选卡及“保存后重新选择才应用”规则保留。

| 文件 | 修改 |
| --- | --- |
| `voicepack_ui/reference_cards.py` | 独立主体／控件鼠标事件；按需建立紧凑播放器；箭头角度与展开高度同步；停止旧动画后转向最新状态；按可见条目ID与像素偏移保持滚动锚点；关闭、折叠和进入编辑时停止试听 |
| `tests/test_reference_list_interaction.py` | 11项列表专用回归；播放器替身只验证事件、动画和状态，不作为真实试听证据 |
| `verification/run_reference_list_acceptance.py` | 新隔离项目中的真实Qt交互、原生播放器、删除确认及倍率截图；不提交ASR、合成或训练 |
| README／本文件／GSV接口映射 | 更新操作与验收记录 |

[受影响界面回归日志](../verification/reference_list_20261009_143840/ui_regression.log)记录 **63项通过，22.001秒**，覆盖列表、两页管理、原选卡和保存规则、空战／陆战宿主及参考ASR控制器。快速9次反向、0°／90°箭头、启用动画及减少动效、部分可见条目的像素锚点、禁用控件双击、任务锁定均有测试；未扩大为整套训练或模型验收。

真实验收状态为 [passed-real-list-interactions-and-native-preview](../verification/reference_list_20261009/acceptance_20261009_144856_52b56947/state.json)，[逐项日志](../verification/reference_list_20261009/acceptance_20261009_144856_52b56947/acceptance.log)与截图位于同目录。管理页单击、主体双击、控件双击隔离、展开不自动播放、再次关闭、重开两张卡及真实删除确认通过。确认“No”保留记录，确认“Yes”仅移除另一个隔离项目中的卡片索引；4个源文件／资产SHA保留，主项目卡库与此前验证素材SHA不变。模型任务数与应用参考信号均为0。

原生播放器读取10.wav（4,262ms）和11.wav（4,103ms），播放位置推进至92ms，暂停后保持92ms，重播继续推进；跨行播放停止前一行，折叠、进入编辑及关闭均停止播放器，媒体状态为 `NoError`。实际输出设备为 `ASUS PG32UQ (NVIDIA High Definition Audio)`、音量0.2。这验证真实解码和播放器链路；未人工听音或确认物理扬声器输出。

共42张PNG：39张管理／编辑／重开截图及3张真实确认框。检查720×560、960×700、1200×820与Qt 100%／125%／150%倍率；目检小尺寸150%及常规尺寸100%，播放按钮、进度与时长未裁切。当前系统关闭动画，真实检查走直接完成路径；短促可中断的约150ms动画由自动测试验证，未声称做过桌面动效观感或原生Windows显示缩放验收。

- [折叠列表](../verification/reference_list_20261009/acceptance_20261009_144856_52b56947/screenshots/list_collapsed_readback_960x700_scale1.png)
- [展开试听](../verification/reference_list_20261009/acceptance_20261009_144856_52b56947/screenshots/list_expanded_idle_readback_960x700_scale1.png)
- [小窗口150%](../verification/reference_list_20261009/acceptance_20261009_144856_52b56947/screenshots/list_expanded_idle_readback_720x560_scale1.5.png)
- [删除确认](../verification/reference_list_20261009/acceptance_20261009_144856_52b56947/screenshots/delete_cancel_confirmation.png)

## 可选参考文本识别

编辑页的「识别文本」只识别当前参考音频。未选择音频时按钮不可用；已有文本也可继续手工编辑和保存。识别前冻结音频路径、SHA、项目、说话人、参考语言和本次编辑上下文，任务通过应用现有 `TaskManager → QProcess → worker` 串行执行。

默认使用已准备的本地 Faster-Whisper large-v3；高级设置沿用现有 ASR 控件和本地模型路径。模型缺失、解码失败或识别失败会显示原因，不会下载、安装或自动切换引擎。参考识别沿用 legacy ASR 运行时，选择 V5 合成版本也不会把 ASR 路由到 V5 Torch 环境。

已有文本时，识别成功后显示待校对候选和「使用识别文本／保留原文」操作，完成识别不会自动覆盖。编辑区原本为空时，成功结果可填入文本区。完成识别和采用候选前均在后台复核当前源文件SHA；同一路径文件被外部替换时也不会填入旧结果。「保留原文」可终止尚未完成的候选采用检查。卡片保存进入文件操作期间，也会取消／失效尚未完成的识别及候选检查，回调不会在保存中填入文本。使用识别文本后仍须试听、逐字校对，再保存卡片。识别过程不会保存卡片、应用合成参考或启动合成。切换音频、语言或编辑对象会使旧候选失效，取消和页面关闭沿用原任务取消流程。

参考识别请求使用 `parameters.purpose = reference_text`。单个音频副本、冻结清单和结果位于当前说话人的 `tasks/<task_id>/`，候选记录在 `reference_asr/transcript.json` 与 `metadata.json`。这些文件记录实际文本、语种、来源SHA及 `human_reviewed = false`，不写入训练标注库、训练 `.list` 或训练草稿。原数据集 ASR 沿用 `dataset_annotation` 用途与既有标注流程。

## 文件与持久化

| 内容 | 项目内路径／字段 |
| --- | --- |
| 卡片库 | `speakers/<speaker_id>/reference_cards/cards.json` |
| 音频资源 | `speakers/<speaker_id>/reference_cards/assets/<card_id>/<resource_uuid>.<原扩展名>` |
| 卡片字段 | `id`、`card_revision`、`name`、`prompt_text`、`prompt_lang`、`audio_path`、`audio_sha256`、时长、归属、创建／更新时间 |
| 草稿选择 | 既有音频草稿中的 `reference_card_selection`，记录ID与已应用修订 |
| 任务请求 | `inputs.reference_card` 来源快照及实际 `prompt_text`／`prompt_lang`；私有参考复制到任务目录 |
| 任务结果 | `reference_card`、`reference.card`，以及实际参考路径／SHA／文本／语言 |

卡资源使用项目内相对路径，选择时核对归属、路径和SHA。更新保存新的不可变资源，保留旧版本；库修订及卡片修订使用CAS，冲突会显示原因。按项目和说话人隔离的库不互相覆盖。

选中卡片更新后保留已应用修订，界面提示库中修订变化。来源快照还记录 `deviated`、已应用修订和库中修订，worker始终校验实际冻结参考。任务不会从运行中的卡片库重新读取台词或替换音频。

## 接口范围

- `voicepack_backend/reference_cards.py`：资源和库保存、删除、查找及来源对象。
- `voicepack_backend/reference_audio.py`：卡片保存与任务共享的参考完整性检查；使用已有FFmpeg，不安装新解码器。
- `voicepack_ui/reference_cards.py`：卡片条、管理窗口、后台文件操作、跨页库更新与原生试听。
- `voicepack_ui/reference_asr.py`：可选参考识别、编辑上下文绑定、临时ASR设置与候选确认。
- `AudioWorkspace`／`SynthesisSettingsPanel`：应用参考三项、保存草稿、生成门控与来源冻结。
- 原 `TaskManager`／worker：参考复制、真实模型运行、日志、取消和结果校验。

空战触发、台词编辑、非破坏裁剪、导出名称和语言目录沿用原工作区。训练和原数据集 ASR 页面使用原结构。

### 本轮两页管理与可选ASR修改文件

| 文件 | 本轮修改 |
| --- | --- |
| `voicepack_ui/reference_cards.py` | 同窗口管理／编辑两页、拖入、异步音频检查、保存导航、滚动锚点和任务锁定；主页面选卡位置保持原样 |
| `voicepack_ui/media_player.py` | 可选紧凑播放器，保留原默认行为 |
| `voicepack_ui/reference_asr.py`（新增） | 临时识别设置、显式提交、候选确认、编辑世代及源SHA防护、保存期间结果失效 |
| `voicepack_backend/asr.py`、`voicepack_backend/worker.py` | 原ASR引擎新增参考文本用途；私有文本结果校验，不发布训练标注 |
| `voicepack_ui/gsv_task_manager.py` | 单条私有输入冻结、用途隔离、结果验证及参考识别重试／中断处理 |
| `voicepack_ui/annotation_coordinator.py` | 排除参考识别的训练登记与采用标注操作 |
| `voicepack_ui/training_workspace.py` | 任务记录区分参考识别，显示文本结果并保留其冻结重试设置 |
| `tests/test_reference_cards_ui.py` | 保存内容与当前参考行为回归，异步测试轮询释放GIL |
| `tests/test_reference_manager_pages.py`、`tests/test_reference_asr_ui.py`、`tests/test_reference_asr_backend.py`、`tests/test_reference_asr_tasks.py`（新增） | 导航、保存失败、音频拖入、候选失效、用途隔离及重试测试 |
| `verification/run_reference_manager_acceptance.py`（新增） | 隔离项目真实ASR、保存重开、播放与截图 |
| `README.md`、`docs/gsv_training_ui_mapping.md`、本文件 | 操作说明、接口映射与实际证据 |

现有卡库格式与不可变资源保存继续使用原实现；本轮未修改 `tool/gsv`、模型或项目源素材。

### 前一轮卡片功能基础文件

| 文件 | 修改用途 |
| --- | --- |
| `voicepack_backend/reference_cards.py`（新增） | 卡片库、项目资源副本、修订冲突与来源快照 |
| `voicepack_backend/reference_audio.py`（新增） | 共享完整参考解码与限制校验 |
| `voicepack_backend/inference.py` | 将卡片来源与实际参考写入既有推理预检、事件和结果 |
| `voicepack_ui/reference_cards.py`（新增） | 卡片条、管理窗口、原生试听和异步资源操作 |
| `voicepack_ui/reference_asr.py`（本轮新增） | 编辑页可选参考ASR、上下文失效、原文保护及候选确认 |
| `voicepack_backend/asr.py`、`voicepack_ui/gsv_task_manager.py`（本轮扩展） | `reference_text` 单条私有音频冻结、独立候选结果和校验 |
| `voicepack_ui/audio_workspace.py`、`voicepack_ui/synthesis_settings.py` | 自由／陆战与空战的共享应用、草稿、门控和锁定 |
| `voicepack_ui/training_workspace.py` | 工作流末尾可选管理入口与关闭确认 |
| `voicepack_ui/gsv_task_manager.py` | 复用统一64MiB参考文件限制，保持原任务冻结流程 |
| `tests/test_reference_audio.py`、`tests/test_reference_cards.py`、`tests/test_reference_cards_ui.py`、`tests/test_reference_host_integration.py`（新增） | 校验、保存、UI与宿主回归 |
| `tests/test_reference_manager_pages.py`、`tests/test_reference_asr_ui.py`、`tests/test_reference_asr_backend.py`、`tests/test_reference_asr_tasks.py`（本轮新增） | 两页导航、参考候选边界、训练标注隔离、请求与结果归属 |
| `tests/test_synthesis_settings.py` | 请求不提交推理的断言兼容既有训练历史 |
| `README.md`、`docs/gsv_training_ui_mapping.md`、本文件（新增） | 使用方法、接口映射和实际验收 |
| `verification/run_reference_cards_acceptance.py`、`verification/run_reference_cards_manual_acceptance.py`、`verification/render_reference_cards_workspace.py`（新增） | 显式隔离验收与实际窗口渲染，不进入常规模型任务流程 |
| `verification/run_reference_manager_acceptance.py`（本轮新增） | 两页真实UI保存/重开/播放、可选单次真实参考ASR及Qt多倍率截图 |

## 隔离验收

### 两页管理器与可选参考ASR

独立入口：[run_reference_manager_acceptance.py](../verification/run_reference_manager_acceptance.py)。常规单元测试不运行此工具。

```powershell
# 新隔离项目；真实Qt管理/编辑页、两卡保存、重开、原生试听；不提交模型任务
.\.venv\Scripts\python.exe verification\run_reference_manager_acceptance.py --all-scales

# 新隔离项目中，通过编辑页串行提交一次真实参考文本ASR
.\.venv\Scripts\python.exe verification\run_reference_manager_acceptance.py --asr --all-scales --deadline 600
```

新证据位于 `verification/reference_manager_20261009/acceptance_*/`，该目录的 `acceptance_pointer.json` 指向新项目和 `state.json`。来源为上一轮已审核的10.wav／11.wav及可靠标注；每次创建新项目前核对来源音频、标注SHA与3～10秒时长。来源项目配置、卡库、音频、训练标注和旧验收状态均记录SHA以便结束时回查。

脚本从空管理页进入空白新增页，经真实保存返回管理页；新增两卡后重开，核对编辑页内容、项目资源SHA和第二说话人空库。播放器记录播放／重播位置推进、实际设备和原生错误状态。界面截图覆盖管理空库、新增空白、载入音频、已有两卡和编辑已存卡；通过单独子进程检查720×560、960×700、1200×820及Qt 100%／125%／150%。Qt离屏倍率检查不等同于真实Windows显示缩放。

`--asr` 只允许提交一个 `reference_text` ASR任务。结果核对以本轮状态、冻结请求、worker日志、私有音频SHA和已验证候选文件为依据；参考卡保存仍由编辑页明确执行。实际通过项和未执行项记录在下方本轮结果中，界面／文件校验不能代替人工听感判断。

### 2026-10-09 两页管理器与参考ASR实际验收

最终 [state.json](../verification/reference_manager_20261009/acceptance_20261009_111050_0dfa1da9/state.json) 为 `passed-real-reference-asr`，项目ID为 `3ebdd34f7b0e4b8380fe2cb66aa9ec9c`。通过真实编辑页保存两张卡、重开读取和说话人隔离；随后使用原 `TaskManager → QProcess → worker` 串行运行一次参考文本ASR。实际任务 `10d07f7a8d1c4b3399b6c6ff3038d31f` 成功1／1，耗时10.641秒，Faster-Whisper large-v3／CUDA GPU 0／float16，实际解释器为 `tool/gsv/runtime/python.exe`，冻结 bundle 为 `legacy-20250604`。本轮没有训练或合成任务，没有修改旧项目、原音频、工具源码或下载模型。

音频为已审核的4.263秒10.wav，来源及任务私有副本SHA均为 `2592dc89b3bf5f4e7505e65cca1afd3f6f3ff98b38a3d2ea5e49c31b19429c27`。真实候选为「要先挑一个吗?测试一下你最喜欢的……直觉。」；原文本保持不变，明确点击使用候选后，验收再与已有可靠标注比较并修正标点，保存卡A修订2并重开核对。原始候选的 `human_reviewed = false` 与识别日志保留，识别完成不被当作人工校对完成。训练草稿、数据集标注及来源项目SHA均不变，旧卡片音频资源保留。

| 证据 | 文件 |
| --- | --- |
| 状态／目检 | [state.json](../verification/reference_manager_20261009/acceptance_20261009_111050_0dfa1da9/state.json)、[visual_review.json](../verification/reference_manager_20261009/acceptance_20261009_111050_0dfa1da9/visual_review.json) |
| 任务请求／结果 | [request.json](../verification/reference_manager_20261009/acceptance_20261009_111050_0dfa1da9/参考管理%20中文%20隔离验收/speakers/98160e4867e54791a1357b193e44fbbb/tasks/10d07f7a8d1c4b3399b6c6ff3038d31f/request.json)、[result.json](../verification/reference_manager_20261009/acceptance_20261009_111050_0dfa1da9/参考管理%20中文%20隔离验收/speakers/98160e4867e54791a1357b193e44fbbb/tasks/10d07f7a8d1c4b3399b6c6ff3038d31f/result.json) |
| 候选／逐项元数据 | [transcript.json](../verification/reference_manager_20261009/acceptance_20261009_111050_0dfa1da9/参考管理%20中文%20隔离验收/speakers/98160e4867e54791a1357b193e44fbbb/tasks/10d07f7a8d1c4b3399b6c6ff3038d31f/reference_asr/transcript.json)、[metadata.json](../verification/reference_manager_20261009/acceptance_20261009_111050_0dfa1da9/参考管理%20中文%20隔离验收/speakers/98160e4867e54791a1357b193e44fbbb/tasks/10d07f7a8d1c4b3399b6c6ff3038d31f/reference_asr/metadata.json) |
| 运行日志 | [acceptance.log](../verification/reference_manager_20261009/acceptance_20261009_111050_0dfa1da9/acceptance.log)、[worker.log](../verification/reference_manager_20261009/acceptance_20261009_111050_0dfa1da9/参考管理%20中文%20隔离验收/speakers/98160e4867e54791a1357b193e44fbbb/tasks/10d07f7a8d1c4b3399b6c6ff3038d31f/worker.log)、[events.jsonl](../verification/reference_manager_20261009/acceptance_20261009_111050_0dfa1da9/参考管理%20中文%20隔离验收/speakers/98160e4867e54791a1357b193e44fbbb/tasks/10d07f7a8d1c4b3399b6c6ff3038d31f/events.jsonl) |
| 管理页已有卡 | [720×560／150%](../verification/reference_manager_20261009/acceptance_20261009_111050_0dfa1da9/screenshots/management_readback_720x560_scale1.5.png) |
| 空管理页 | [720×560／150%](../verification/reference_manager_20261009/acceptance_20261009_111050_0dfa1da9/screenshots/management_empty_720x560_scale1.5.png) |
| 新增编辑页 | [720×560／150%](../verification/reference_manager_20261009/acceptance_20261009_111050_0dfa1da9/screenshots/new_card_blank_720x560_scale1.5.png) |
| 载入参考音频 | [720×560／150%](../verification/reference_manager_20261009/acceptance_20261009_111050_0dfa1da9/screenshots/editor_readback_720x560_scale1.5.png) |
| ASR完成候选 | [720×560／100%](../verification/reference_manager_20261009/acceptance_20261009_111050_0dfa1da9/screenshots/asr_completed_candidate_720x560_scale1.png) |

保留66张阶段及最终截图。最终管理／编辑页 `readback` 系列在720×560、960×700、1200×820及Qt 100%／125%／150%重新只读渲染；已目检720×560与150%：中文、完整卡名、「更多」按钮、播放时长和编辑页滚动区域正常。先前列表行重叠的padding导致名称裁切，已修复；前一轮旧样式图保留作阶段记录，交付引用上表最终图。Qt倍率由进程环境设置，未修改Windows系统显示缩放。

原生播放器完成播放及重播，位置推进92ms，时长4262ms，音量0.2，原生 `NoError`。实际输出为「扬声器 (ToDesk Virtual Audio)」；该证据验证播放链路，不证明物理耳机输出或主观音质。最终 [affected_regression_final.log](../verification/reference_manager_20261009/affected_regression_final.log) 记录15个受影响模块、191项自动回归全部通过，35.732秒，包含13项参考ASR控制器检查及同路径外部源替换、异步候选采用保护、保存期间候选失效。这是受影响范围回归，未宣称一次完整全量运行。旧 `audioop` 弃用提示和退出时4个不可回收对象的 `ResourceWarning` 留在日志中；用例结果为OK。

初轮UI验收后首次ASR启动遇到Windows沙盒限制：legacy Python 对应用 `worker.py` 的路径解析返回 `WinError 5`，任务 `ff18461659334ac5b824c0de05ec6975` 在初始化前失败，未加载模型。原日志与 [sandbox_start_failure.json](../verification/reference_manager_20261009/sandbox_start_failure.json) 保留，来源SHA再次回查不变；授权后在新隔离项目完成上述真实识别，未修改产品代码来绕过沙盒。

先前成功任务 `39a3f52f653749c898e4bdfddd64e770`（11.813秒）及 [状态](../verification/reference_manager_20261009/acceptance_20261009_110643_58045965/state.json) 保留作阶段证据。补齐源文件在同一路径被外部替换的SHA保护后，再创建最终隔离项目实际执行上述 `10d07f7a8d1c4b3399b6c6ff3038d31f`；最终候选采用已等待后台源SHA复核，保存／重开通过。最终项目只有一条参考ASR任务，不包含训练或合成。

### 原参考卡完整生成流程

入口：[run_reference_cards_acceptance.py](../verification/run_reference_cards_acceptance.py)。默认单元测试不会运行该工具。

```powershell
# 创建新隔离项目，检查卡片/手动请求并保存截图；不提交合成
.\.venv\Scripts\python.exe verification\run_reference_cards_acceptance.py

# 串行执行真实自由单条与空战两项批量，共两次V5Turbo请求
.\.venv\Scripts\python.exe verification\run_reference_cards_acceptance.py --generate --deadline 900
```

证据位于 `verification/reference_cards_20261009_093824/acceptance_*/`，`acceptance_pointer.json` 指向该轮新项目和 `state.json`。项目名「参考卡 中文 验收」，包含两个新说话人，参考输入为既有V5隔离验收中已审核的10.wav／11.wav及对应可靠标注。脚本核对来源SHA，仅向新项目复制，不修改源项目、用户项目或旧任务。

| 检查 | 实际执行方式 |
| --- | --- |
| 手动流程回归 | 产品请求构造器构建自由／空战单条与批量请求，明确标记request-only，不额外提交模型 |
| 保存、选择、说话人隔离 | 真实卡片管理UI保存／选卡，独立第二说话人库为空；点击卡片无任务产生 |
| 真实请求1 | 自由文本单条选第一卡，通过原QProcess任务层实际运行V5Turbo |
| 活动期间 | 检查手动三项、卡片按钮及管理窗口写入禁用；只读取冻结请求，不绕过UI写卡 |
| 完成后编辑 | 通过UI更新第一卡至可靠11.wav，确认旧资源与请求1来源保持原SHA／修订 |
| 真实请求2 | 空战选择第二卡，提交E2「十二点方向」与E49「低」两项批量；65项仍保留 |
| 移除与成果保留 | 请求2结束后通过UI移除当前卡，确认当前参考和两次任务音频SHA不变 |
| 播放 | 使用原 `AudioPlayer` 预览参考及生成结果，记录播放／重播推进、NoError、实际输出设备；音量0.2 |
| 截图 | 管理窗口及自由／空战1280×800、960×640视图；记录卡片条与空战65项 |
| 清理 | 先关闭播放和窗口，等待线程池、处理Qt延迟删除，保留任务日志与音频 |

`state.json` 保存任务ID、请求／日志／结果路径、音频格式与SHA、来源修订、播放状态和检查结果；`acceptance.log` 保存逐项阶段。实际执行结论以该轮证据为准，文件校验和播放器状态不能代替主观音质评价。保存后的卡片任意变更只在纯测试中模拟外部写入，不在真实活动任务中绕过项目写入锁。

### 无卡手动参考与重启回归

独立入口：[run_reference_cards_manual_acceptance.py](../verification/run_reference_cards_manual_acceptance.py)。它读取上述成功验收的新项目，先重新打开并核对第一卡的新修订、第二卡已移除，再清空卡片选择，应用项目内复制的10.wav及可靠文本。默认只构建请求；`--generate` 提交一次实际自由单条任务，完成后再次重开，核对手动草稿、卡库、旧音频和主验收状态均保留。

```powershell
.\.venv\Scripts\python.exe verification\run_reference_cards_manual_acceptance.py --generate --deadline 900
```

手动日志及 `manual_state.json` 独立保存在 `acceptance_*/manual_*/`；本工具不更新主验收状态或卡片索引。请求不携带 `inputs.reference_card`，仍冻结实际来源路径、SHA、参考文本和语言。

## 2026-10-09 实际验收结果

最终主状态为 `passed-real-two-requests`，手动状态为 `passed-real-manual`。三次真实请求通过产品 `TaskManager → QProcess → worker` 串行运行，使用内置官方V5Turbo预训练权重、4步／CFG 0、普通CUDA；实测设备为RTX 5090、单卡UUID mask后的逻辑 `cuda:0`。本轮没有提交训练或ASR任务。

验收项目为 `verification/reference_cards_20261009_093824/acceptance_20261009_094844_e1310956/参考卡 中文 验收`，项目ID `c8525a8ac8954c76872834a2ebe56abf`。主说话人 `575b39b244294bb2be8e1bbc62e7d356`，另一个说话人的空库已核对，来源项目的配置、音频和可靠标注SHA未变。主／手动状态包含全部来源SHA、来源修订、私有参考和产物路径。

| 真实任务 | 内容与来源 | 实际产物 | 结果 |
| --- | --- | --- | --- |
| `16baabebf6964b9eaa05cf76948ee293` | 自由单条「参考卡验证，请检查语音完整性。」；卡A修订1、10.wav、`all_zh` | 1条WAV，3.52秒 | 成功；34.688秒 |
| `46c920adea104c02b345ad792b9331fd` | 空战批量E2「十二点方向」／E49「低」；卡B修订1、11.wav、`all_zh` | 2条WAV，1.80／0.64秒 | 2／2成功；22.688秒 |
| `b2ec52bb229c4d52bb43d5a49fe41cfa` | 无卡自由单条「手动参考验证，请检查语音完整性。」；项目内10.wav副本、`all_zh` | 1条WAV，3.76秒 | 成功；22.578秒 |

四条WAV均核验为48kHz、单声道、PCM16，有限值且非静音。文件SHA分别为：

| 产物 | SHA256 |
| --- | --- |
| 自由卡片单条 | `43e94142d0fd7132769443e3b879b3463e2f41e3da403579cd277084f8328b70` |
| E2「十二点方向」 | `5db4b80a17b2602c59a0e7e0f10090a7663146b993e53ea56bca9522945410e8` |
| E49「低」 | `614085fa6a84e90f82f1ef4b83d1cfa6f978501b0735361ee6c2a24c2943af27` |
| 无卡手动单条 | `af1a944f6049824a387445a1ebfcb74f4fcd76a21d974838bff4165264cbc30f` |

活动任务中手动参考、卡片条及管理窗口写入均被锁定；未通过store绕过锁定编辑。任务1结束后才把卡A更新为修订2／11.wav，旧10.wav资源及任务1快照保持原样；任务2结束后移除卡B，当前参考和三条已有音频SHA不变。手动回归重新打开确认卡A修订2恢复、卡B不复现；无卡手动参考10.wav及对应文本再次重开恢复，旧成果SHA、卡库和主状态SHA均未变。空战始终保留65项，当前完成2项，未默认生成全部条目。

最终锁定审计还补齐自由合成的版本切换入口：版本下拉和间接版本载入在活动生成中拒绝，避免切换到其他参考草稿。此项使用宿主回归验证，未改动GSV执行和已冻结的实际任务。

原 `AudioPlayer` 完成参考预览、自由／空战成果播放和重播，以及手动成果播放和重播；原生状态均为 `NoError`，位置推进已记录，音量为0.2。实际系统输出为「扬声器 (ToDesk Virtual Audio)」。此证据验证播放链路，不证明物理耳机输出或主观音质。

### 发现与修复

首次真实流程在任务1成功后、空战任务尚未提交时发现竞态：`save_current → _load_values → set_context` 对已就绪的同一上下文重复异步载入库，立即构建请求被「正在读取已选参考卡片」阻断。已修复同一就绪上下文复用及宿主 `busy`／`ready_reason` 门控，并增加「保存所选卡后立即构建空战请求」回归。重跑保留任务1成功音频，实际提交并通过空战任务2；原错误留在 `diagnostics.previous_failures`，标记已通过本次实际重跑。原阶段日志保留，最终状态未携带未解决的旧错误。

界面截图脚本初轮未初始化主程序字体，旧阶段截图出现中文方框。后续复用微软雅黑字体初始化，最终交付使用下方真实制作窗口的新中文截图；旧图作为阶段记录保留。

### 自动回归与截图

最终 [full_suite_final.log](../verification/reference_cards_20261009_093824/full_suite_final.log) 记录 **514项完整回归通过，64.071秒**。之后追加陆战路由共享同一说话人卡库检查，[host_final.log](../verification/reference_cards_20261009_093824/host_final.log) 记录宿主9项通过、1.928秒。追加检查保持陆战原页面路由；独立用例总数为515，未宣称进行过一次515项完整运行。较早512项基线及竞态修复后27项UI／集成检查记录仍保留。

自由合成版本切换锁定补齐后，[final_hosts_regression.log](../verification/reference_cards_20261009_093824/final_hosts_regression.log) 的受影响界面62项全部通过，12.687秒，包含空战、自由合成、陆战及参考锁定检查；没有重新提交模型任务。

完整测试退出时记录 `ResourceWarning: gc: 3 uncollectable objects at shutdown`；日志保留此诊断。用例结论为OK，实际三次推理成功，无训练失败结论。

`workspace_screenshots/` 提供960×640、1280×800、1600×960三种尺寸，Qt倍率1／1.25／1.5，共9张完整制作窗口图，另有3张管理窗口图。使用真实 `ProjectWorkspaceWindow`、Fusion样式及微软雅黑；截图不提交模型任务。已目检960／150%与管理窗口150%：中文正常，控件未外溢，小窗口由设置和台词各自滚动区域承载，65项统计与当前卡片可见。该结果属于Qt离屏倍率检查，真实Windows显示缩放另行确认。

### 交付证据

- [主验收状态](../verification/reference_cards_20261009_093824/acceptance_20261009_094844_e1310956/state.json)、[主阶段日志](../verification/reference_cards_20261009_093824/acceptance_20261009_094844_e1310956/acceptance.log)。
- [手动验收状态](../verification/reference_cards_20261009_093824/acceptance_20261009_094844_e1310956/manual_20261009_095618_a7dc75b9/manual_state.json)、[手动阶段日志](../verification/reference_cards_20261009_093824/acceptance_20261009_094844_e1310956/manual_20261009_095618_a7dc75b9/acceptance.log)。
- [制作窗口1280／100%](../verification/reference_cards_20261009_093824/acceptance_20261009_094844_e1310956/workspace_screenshots/workspace_1280x800_scale1.png)、[制作窗口960／150%](../verification/reference_cards_20261009_093824/acceptance_20261009_094844_e1310956/workspace_screenshots/workspace_960x640_scale1.5.png)、[参考卡管理150%](../verification/reference_cards_20261009_093824/acceptance_20261009_094844_e1310956/workspace_screenshots/reference_manager_scale1.5.png)。
- 每个任务在项目 `speakers/575b39b244294bb2be8e1bbc62e7d356/tasks/<task_id>/` 保存 `request.json`、`result.json`、`inference_result.json`、`worker.log`、`stdout.log`、`stderr.log`、`events.jsonl` 及设备证据；音频与清单位于同说话人的 `audio/generated/<task_id>/`。
- [来源范围核对](../verification/reference_cards_20261009_093824/scope_check.json) 记录应用修改清单、ASR原文件未改及旧版187／V5 278项第三方源码SHA核验。

本轮没有执行真实训练、V4／V5Dev的GPU合成、真实GPU取消或失败注入；相关边界由自动测试检查。也未执行多卡真实推理、参考语言英语／日语真实合成或65项整包生成。陆战仅核对原路由使用共享卡库，未新增陆战触发管理或映射。这些通过结果不代表所有功能均完成实际模型验收。
