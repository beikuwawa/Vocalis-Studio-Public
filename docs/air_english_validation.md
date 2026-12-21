# 空战英语接入与65项核对（2026-10-14）

## 结论与范围

英语已复用中日文页面、语言初始化、任务、音轨与导出链。真实旧项目的隔离副本由英语0项首次切换为65项；三条英语实际合成、自动入轨、播放／重播、裁剪／撤销与按名导出通过。另实际执行英语重新生成和中文单条回归。未修改GSV、DSP、运行环境、模型或训练代码，不恢复批量生成UI。

人工听感、其他用户模型、其他GPU、英语65条全部合成及新安装环境未验收。以下156项是本次相关测试集，不是全仓库测试总数。真实素材和验收音频仅在本地隔离目录，不纳入版本控制。

## 来源与模板身份

- 原表：`牢贝 空战 ver1.4.xlsx`，`Sheet1` C列；读取原始单元格，原文件未写入。
- 原表SHA-256：`da109fa082f95ad8b9a315dcf42874fbe471d29fb2fa0fa283955779d2680035`。
- 审核编号4对应`vws_attack_air`，C5 `air /target`选择`target`；编号18对应`vws_critical_angle`，C19 `A-O-A/bank angle`选择`bank angle`；编号48 C49仅取`low`。候选检查按稳定键，原表候选不存在时列出问题，不能默认为可生成。
- 其他62项正文逐字保留，编号12双空格保留；不将候选分隔符、中文备注、读音加入正文。补充项从E65、E66及A67读取确认标识，两个导弹触发独立。
- 随附文件：`voicepack_backend/data/air_lyrics_en_v1.json`，`VocalisStudio.AirLyrics.EN`版本1。
- 文件SHA-256：`fc1c677191cdf56b86d0e5fbd27287668b9deb455022ae2648ca631ad4096d14`。
- 正文集合SHA-256（应用`object_hash(entries)`）：`79df193a5f4b963f334d81e00d3ae3bdeab8138aec31d0abe950f8fa45ce30cf`。
- 日语正文集合SHA仍为`a6ea4bba759cb3df2fac6c23dae8d334295fe45651b15a48f78ec0ed176052b9`，本轮模板内容不改；65项键和文件名与日语模板完全一致。
- `.gitignore`明确保留两份审核JSON，`packaging/resource_rules.json`列为必要资源。EXE资源包尚未实际构建，不能把分发规则核验等同于安装包验收。

## 完整65项对照

原始单元格、选择原因及统计另见本地`verification/air_english_20261014/mapping_review.json`。结果为65项／65项可生成／0项待确认；此表不包含模型支持性结论。

| 审核编号 | 稳定触发键 | 文件名 | 最终英语正文 |
|---:|---|---|---|
| 1 | `vws_ahead` | `vws_ahead.wav` | `12 o'clock.` |
| 2 | `vws_airbrake` | `vws_airbrake.wav` | `airbrake on.` |
| 3 | `vws_altitude` | `vws_altitude.wav` | `altitude.` |
| 4 | `vws_attack_air` | `vws_attack_air.wav` | `target` |
| 5 | `vws_attack_gepard` | `vws_attack_gepard.wav` | `SPAA.` |
| 6 | `vws_attack_sam` | `vws_attack_sam.wav` | `sam.` |
| 7 | `vws_attack_stinger` | `vws_attack_stinger.wav` | `MANPADS.` |
| 8 | `vws_behind` | `vws_behind.wav` | `6 o'clock.` |
| 9 | `vws_bingo` | `vws_bingo.wav` | `bingo.` |
| 10 | `vws_caution` | `vws_caution.wav` | `caution.` |
| 11 | `vws_chaff_flare` | `vws_chaff_flare.wav` | `chaff flare.` |
| 12 | `vws_chaff_flare_low` | `vws_chaff_flare_low.wav` | `chaff  flare low.` |
| 13 | `vws_check_fuel` | `vws_check_fuel.wav` | `check fuel.` |
| 14 | `vws_check_gear` | `vws_check_gear.wav` | `check gear.` |
| 15 | `vws_check_mech` | `vws_check_mech.wav` | `check mechanization.` |
| 16 | `vws_counter` | `vws_counter.wav` | `counter.` |
| 17 | `vws_critical_altitude` | `vws_critical_altitude.wav` | `critical altitude.` |
| 18 | `vws_critical_angle` | `vws_critical_angle.wav` | `bank angle` |
| 19 | `vws_critical_engine_vibration` | `vws_critical_engine_vibration.wav` | `critical engine vibration.` |
| 20 | `vws_critical_left_engine_vibration` | `vws_critical_left_engine_vibration.wav` | `critical left engine vibration.` |
| 21 | `vws_critical_right_engine_vibration` | `vws_critical_right_engine_vibration.wav` | `critical right engine vibration.` |
| 22 | `vws_critical_speed` | `vws_critical_speed.wav` | `critical speed.` |
| 23 | `vws_dangerous_close` | `vws_dangerous_close.wav` | `dangerous close.` |
| 24 | `vws_dangerous_vibration` | `vws_dangerous_vibration.wav` | `dangerous vibration.` |
| 25 | `vws_decrease_engine_rpm` | `vws_decrease_engine_rpm.wav` | `decrease engine rpm.` |
| 26 | `vws_decrease_left_engine_rpm` | `vws_decrease_left_engine_rpm.wav` | `decrease left engine rpm.` |
| 27 | `vws_decrease_right_engine_rpm` | `vws_decrease_right_engine_rpm.wav` | `decrease right engine rpm.` |
| 28 | `vws_eject` | `vws_eject.wav` | `eject` |
| 29 | `vws_engine_failure` | `vws_engine_failure.wav` | `engine failure` |
| 30 | `vws_engine_fire` | `vws_engine_fire.wav` | `engine fire` |
| 31 | `vws_engine_fire_left` | `vws_engine_fire_left.wav` | `engine fire left` |
| 32 | `vws_engine_fire_right` | `vws_engine_fire_right.wav` | `engine fire right` |
| 33 | `vws_engine_overheat` | `vws_engine_overheat.wav` | `engine overheat` |
| 34 | `vws_fire` | `vws_fire.wav` | `fire` |
| 35 | `vws_fuel_low` | `vws_fuel_low.wav` | `fuel low` |
| 36 | `vws_gear_down` | `vws_gear_down.wav` | `gear down` |
| 37 | `vws_generator_failure` | `vws_generator_failure.wav` | `generator failure` |
| 38 | `vws_high` | `vws_high.wav` | `high` |
| 39 | `vws_hydrosystem_failure` | `vws_hydrosystem_failure.wav` | `hydrosystem failure.` |
| 40 | `vws_increase_engine_rpm` | `vws_increase_engine_rpm.wav` | `increase engine rpm.` |
| 41 | `vws_jammer` | `vws_jammer.wav` | `jammer` |
| 42 | `vws_left` | `vws_left.wav` | `9 o'clock` |
| 43 | `vws_left_engine_failure` | `vws_left_engine_failure.wav` | `left engine failure` |
| 44 | `vws_left_engine_overheat` | `vws_left_engine_overheat.wav` | `left engine overheat` |
| 45 | `vws_left_generator_failure` | `vws_left_generator_failure.wav` | `left generator failure.` |
| 46 | `vws_lock` | `vws_lock.wav` | `lock` |
| 47 | `vws_lock_cockpit` | `vws_lock_cockpit.wav` | `lock cockpit` |
| 48 | `vws_low` | `vws_low.wav` | `low` |
| 49 | `vws_main_gearbox_failure` | `vws_main_gearbox_failure.wav` | `main gearbox failure.` |
| 50 | `vws_missile` | `vws_missile.wav` | `missile.` |
| 51 | `vws_missile_launch` | `vws_missile_launch.wav` | `missile launch` |
| 52 | `vws_out` | `vws_out.wav` | `out.` |
| 53 | `vws_over_g` | `vws_over_g.wav` | `over g` |
| 54 | `vws_pull_up` | `vws_pull_up.wav` | `pull up` |
| 55 | `vws_right` | `vws_right.wav` | `3 o'clock` |
| 56 | `vws_right_engine_failure` | `vws_right_engine_failure.wav` | `right engine failure` |
| 57 | `vws_right_engine_overheat` | `vws_right_engine_overheat.wav` | `right engine overheat` |
| 58 | `vws_right_generator_failure` | `vws_right_generator_failure.wav` | `right generator failure.` |
| 59 | `vws_roll_left` | `vws_roll_left.wav` | `roll left` |
| 60 | `vws_roll_right` | `vws_roll_right.wav` | `roll right` |
| 61 | `vws_tailrotor_gearbox_failure` | `vws_tailrotor_gearbox_failure.wav` | `tailrotor gearbox failure.` |
| 62 | `vws_warning` | `vws_warning.wav` | `warning` |
| 63 | `radar_lock` | `radar_lock.wav` | `Enemy radar locked` |
| 64 | `missile_launch` | `missile_launch.wav` | `Missile Approaching` |
| 65 | `vws_low_consumables` | `vws_low_consumables.wav` | `approaching minimums` |

## 初始化与旧项目保护

- `air_language_status()`、`ensure_air_language()`统一处理日语与英语，`load_air_store()`继续只读。明确从未初始化时才写入随附65项及`languages.en.initialization`，记录模板、版本、来源和正文SHA。
- 缺标记时结合实际条目、顺序、来源判定；已有完整文本、主动空文本、音频、剪辑和历史保留。部分缺项、异常顺序或键集合不符明确报错，不整表覆盖。已初始化的项目读取不依赖模板文件存在。
- 初始化后台读取模板；提交前在现有项目锁内重读并核对项目身份与磁盘修订。页面回调绑定项目、语言及视图代次；迟到结果可完成原项目存储，但不能刷到另一个语言或项目。
- 初始化失败显示语言、原因和明确重试，重绘／选择不循环重试。初始化不提交GSV或DSP任务。页面本身的常驻预热属于现有模型流程；文件验收关闭该流程以分别计数。
- 实际来源项目初态为zh65、jp65、en0。复制后没有预填英语，首次切换en才触发新入口。来源项目`air_voicepack.json`、原音频、轨道、导出及训练草稿均在前后校验保护范围内，无变化。

## 三语制作与XLSX复用

| 项目语言 | GSV目标语言 | 正式导出路由 |
|---|---|---|
| zh | all_zh | `<导出根>/air/zh/` |
| jp | all_ja | `<导出根>/air/jp/` |
| en | en | `<导出根>/air/en/` |

参考语言独立冻结。本次英语使用真实中文参考`all_zh`，没有将参考强制切成en。当前旧版及V5本地TTS均列有en；实际模型验收只覆盖本机V5 Turbo，其他版本仍走原预检。

主按钮「保存台词表」提交活动单元格、等待串行文本写入、后台写临时XLSX并回读核验后发布。默认路径为项目`air_voicepack/lyrics/<项目名>_空战_en.xlsx`，保存位置按语言记忆。同名替换确认并保留备份，原Excel不覆盖。

格式仍为`VocalisStudio.AirLyrics`版本1，工作表「台词」「说明」；列为触发键、文件名、语言、生成文本、原文、读音、备注。仅生成文本进入合成；允许按稳定键行重排、保存空正文。新项目明确「更多 → 打开台词表」后，差异对话框默认保留当前文本；选择「采用表中正文」才更新。采用时检查确认期间分区哈希与文件名映射，发生新编辑或新音频则拒绝旧确认，已有音频、剪辑及历史不删除。

## 实际GSV、FFmpeg与播放证据

隔离根：`verification/air_english_20261014/`。
实际项目：`隔离副本/空战 中文 验收`，与正式项目分开。模型为本地`official-v5-a3035089` V5 Turbo预训练组合，4步、CFG0、seed42、CUDA:0、FP16；真实设备记录为NVIDIA GeForce RTX 5090。引用既有中文参考10.wav，SHA为`2592dc89b3bf5f4e7505e65cca1afd3f6f3ff98b38a3d2ea5e49c31b19429c27`。没有下载或重新训练。

三条新任务均冻结`language=en`、`text_lang=en`、`prompt_lang=all_zh`，独立请求、库存、原音频SHA、处理ID和不可变基底；自动处理成功后刷新波形与播放器，无需更新按钮、不自动播放：

- `target`：`14b211c482724565847a7f086da21806`；日志：`speakers/f6d2d81ebeb34614bb9a82786d75ec80/tasks/14b211c482724565847a7f086da21806/task.log`。
- `bank angle`：`f9a650d72d334348a9e0fc14feb05dd2`；日志：`speakers/f6d2d81ebeb34614bb9a82786d75ec80/tasks/f9a650d72d334348a9e0fc14feb05dd2/task.log`。
- `12 o'clock.`：`c786901e72f1454ab339feb2f4b0ed5f`；日志：`speakers/f6d2d81ebeb34614bb9a82786d75ec80/tasks/c786901e72f1454ab339feb2f4b0ed5f/task.log`。

正式文件在隔离项目`exports/air/en/`，均为48kHz、单声道、PCM16 WAV。下表来自实际最终文件复测；源与处理基底SHA、完整FFmpeg命令及测量在`state.json`、`media_result.json`和各项`audio_processing/jobs`日志中。

| 触发 | 时长（秒） | 综合LUFS | 真峰值dBTP | 正式文件 |
|---|---:|---:|---:|---|
| `vws_attack_air` | 0.840 | -10.40 | -1.28 | `vws_attack_air.wav` |
| `vws_critical_angle` | 1.360 | -10.24 | -1.29 | `vws_critical_angle.wav` |
| `vws_ahead` | 1.400 | -10.31 | -1.28 | `vws_ahead.wav` |

三条自动处理沿用现有`compressed_mild`方案，未修改算法或验收标准；没有弹出需确认的短句例外，未自动代替用户确认。每条执行原生播放器两次播放至EndOfMedia，6次均无QMediaPlayer错误；声音设备可用不等同于人工听感确认。

每条执行保留选区、撤销、删除选区、撤销、还原，共15次编辑操作。逐帧PCM等于基底对应片段，撤销恢复基底SHA。测试期间把自动响度及手动增益函数设为调用即失败，两类计数均为0；两项来源的播放器文件SHA与解析结果一致。正式导出使用匹配基底并切换到实际文件，不自动播放。

追加真实回归：英语`target`重新生成任务`88a723721a9b4344b3ceed56096b1f10`与中文「注意高度」任务`f6f476a072fb48c49bd52522f3e80e4c`均成功入轨；前者新baseID与旧baseID不同，旧原音频SHA不变。见`regeneration_result.json`。重新生成后原正式导出仍保留为旧版本，没有为测试覆盖它。

## 自动测试、界面与未执行项

- `backend_audio_regression.log`：117项通过，17.528秒。覆盖模板、首次初始化、已有编辑及主动空文本、缺标记、部分异常、并发编辑／导入、保存／采用修订冲突、XLSX往返和行重排、旧中文／日语兼容，以及音轨、裁剪与导出保护。
- `ui_regression.log`：39项通过，36.296秒。包括三语切换、首次英语加载、新英语项目、重开、明确重试、迟到初始化不刷错语言、正在编辑单元格保存、采用／取消差异，以及已有项目切换、关闭、滚轮及小窗口回归。UI控件由QTest／事件循环驱动，故障通过替身注入，不冒充真实磁盘权限故障或GPU失败。
- `ui_result.json`：真实原生窗口打开旧项目隔离副本、第一次en65项、65项逐键文本一致；活动编辑保存；新项目明确打开并采用表格后65项一致；初始化GSV提交及两类DSP均0。
- `reopen_result.json`：另一个进程重开、重复切换不重复写入，原中日文及历史资源不变。
- `media_result.json`：实际FFmpeg、6次原生播放与15次PCM精确编辑、三文件导出，零重复DSP。
- `final_summary.json`：原项目、原表、参考SHA保护及两模板身份汇总。
- 模板缺失／损坏、写入失败、并发与迟到事件属于自动故障测试；没有破坏安装目录或真实用户文件来验证。
- 本机原生验收输出了Windows COM诊断`0x8001010d`（部分关闭阶段`0x80010108`），进程均返回0，任务／播放证据落盘且Qt slot_errors为空。保留原始诊断，不宣称消除了该环境诊断。后台测试另有退出时一个uncollectable对象的ResourceWarning；未将其列为功能通过依据。
- 未重新实测日语GSV生成（回归其读取／初始化／隔离／请求测试及既有链）；未测试全部65条英文合成、全部模型／硬件、新装环境、人工发音及音质评价，也未新增125%／150%专门预览。仅在本机当前Windows显示配置抓图。

### 截图与音频

- `screenshots_native_001/english_first_switch_65.png`：实际首次英语65项；文件阶段主动关闭预热，部分模型按钮禁用属于该隔离验证条件。
- `screenshots_native_002/english_reopened_65.png`：另进程恢复。
- `screenshots_native_003/english_vws_attack_air.png`等：三条新音轨。
- `screenshots_native_004/english_export_vws_critical_angle.png`等：按名导出与试听来源；此阶段关闭GPU预热只检查音轨，不用顶部设备未预热提示判定真实生成失败。
- `screenshots_native_005/regression_en_vws_attack_air.png`与`regression_zh_vws_altitude.png`：实际重生成与中文回归（以目录实际编号为准）。
- 对比试听：隔离项目`speakers/<ID>/audio/generated/<taskID>/`是原音频，`audio/tracks/<baseID>/base.wav`是处理后基底，`exports/air/en/`是三条正式测试文件。未人工评价发音、语气或失真。

## 修改文件

- 功能：`voicepack_backend/air_voicepack.py`、`voicepack_ui/air_workspace.py`、`voicepack_backend/data/air_lyrics_en_v1.json`。
- 资源：`.gitignore`、`packaging/resource_rules.json`。
- 测试：`tests/test_air_english.py`、`tests/test_air_workspace.py`、`tests/test_air_lyrics_template.py`、`tests/test_air_voicepack.py`、`tests/run_air_english_acceptance.py`。
- 文档：`README.md`、`THIRD_PARTY_NOTICES.md`、`docs/air_voicepack_workflow.md`、本文。

保留本轮开始时已有安装器、日语修复及其他未提交修改。应用备份位于本地验收根`backup/`。没有提交、推送仓库或覆盖用户正式项目。

## 最短用户验收

1. 正常启动`main.py`，打开已有空战项目 → 音频制作 → 选择`en · 英语`。未初始化英语应自动显示65项／65可生成／0待确认，已有英语编辑保持。
2. 核对`target`、`bank angle`、`low`。修改一项后点击「保存台词表」，重开项目确认恢复；另一个项目通过「更多 → 打开台词表」并明确「采用表中正文」复用。
3. 保持可靠参考及已验证模型，逐条生成。参考语言不必改成英语；自动处理成功才进音轨，失败沿原手动补救。当前布局2导出为`导出成品/en/all`，旧布局仍为`exports/air/en`；历史验收所列旧路径保留为当时证据。
4. 若模板缺失或分区异常，查看列表上方具体原因。恢复正确资源后点击「重试加载台词」；不要用重新导入覆盖已有编辑来掩盖异常。

### 本轮实际命令

```powershell
$env:TEMP = Join-Path (Get-Location) 'verification/test_tmp'
$env:TMP = $env:TEMP
$env:QT_QPA_PLATFORM = 'offscreen'
.\.venv\Scripts\python.exe -X utf8 -B -m unittest tests.test_air_english tests.test_air_language_initialization tests.test_air_lyrics_template tests.test_air_voicepack tests.test_air_coordinator tests.test_air_audio_edits_export tests.test_immutable_track_ui tests.test_audio_tracks -v
.\.venv\Scripts\python.exe -X utf8 -B -m unittest tests.test_air_workspace -v
```

真实验收脚本`tests/run_air_english_acceptance.py`的`prepare/files/reopen/generate/media/regress`按阶段执行。它要求本地既有隔离素材、原表、完整V5组件及有效参考，不会下载、训练或自动确认声音例外；`prepare`拒绝覆盖已存在的验收目录。脚本中的本次验证路径是测试前提，产品初始化不依赖这些路径。其他机器请先准备独立素材及新的验收目录，不将本地运行日志当作其通过证据。
