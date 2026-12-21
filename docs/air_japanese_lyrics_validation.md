# 空战中文／日语台词表验收

日期：2026-10-12。本文仅记录本次增量，旧中文框架、V5及常驻推理验收保留各自日期，不作为本次日语合成证据。

## 本轮修改文件

- `voicepack_backend/air_voicepack.py`：语言化映射与草稿、正式XLSX读取／安全保存。
- `voicepack_ui/air_workspace.py`：保存／打开入口、日语共用页面、活动编辑提交、异步上下文隔离；清洁设置不因尚未结束的设备检测阻挡关闭。
- `tests/test_air_lyrics_template.py`、`tests/test_air_workspace.py`、`tests/test_manual_export_integration.py`：文件与页面回归、新语言上下文测试夹具。
- `tests/run_air_japanese_acceptance.py`：显式真实单条合成与媒体／剪辑／导出验收。
- `README.md`、`docs/air_voicepack_workflow.md`、本文件及 `.gitignore`：使用说明、接口格式、验收记录及文档／验收脚本纳入规则。

原有安装器及组件配置的未提交修改保持；它们不是本轮日语工作的变更。未修改GSV、DSP、ASR、训练、环境或第三方权重。

## 变更与文件格式

- 主入口改为「保存台词表」；打开位于「更多」，另存为和打开保存目录沿用项目工作区。保存包括正在编辑的单元格及已提交的异步修改。
- 项目仍以 `air_voicepack.json` 按语言及稳定触发键保存；中文旧项目缺省仍为 `zh`。正式可复用表是XLSX，不是既有JSON／CSV审查清单。
- 默认路径：项目 `air_voicepack/lyrics/<项目名>_空战_<zh或jp>.xlsx`；每种语言保存最后成功使用的位置。原始Excel不覆盖，同名应用保存文件确认后备份并原子替换。
- 标准格式：工作表「台词」及「说明」，格式标识 `VocalisStudio.AirLyrics`、版本1；列为「触发键、文件名、语言、生成文本、原文、读音、备注」。合成只读「生成文本」，以稳定键匹配，允许行重排。
- 保存完整65项；空文本保留为待填写，生成被阻止。重复键、缺字段、映射错误、非法文件名、语言冲突及异常字符明确报错，不丢行。

## 来源与关键日语选择

本次使用用户指定的原始工作簿 `D:\牢贝 空战 ver1.4.xlsx`，`Sheet1` 中文E列、日语G列。65个稳定键及文件名沿用已有确认结果，包含E65／E66中的 `radar_lock`／`missile_launch` 和A67的 `vws_low_consumables`。括号读音分离为对照字段，不把候选编号、备注或读音放进生成正文。

| 65项清单序号 | 最终正文 |
|---|---|
| 1 | 12時方向 |
| 4 | 空中レーダー警報 |
| 8 | 6時方向 |
| 19 | エンジン振動異常 |
| 41 | 妨害物質散布 |
| 42 | 9時方向 |
| 48 | 低い |
| 53 | G過負荷 |
| 55 | 3時方向 |
| 63 | 敵機ロックオン |

第19项绑定 `vws_critical_engine_vibration`。序号不是Excel行号，不重新编号或重新解释触发。其他正文以来源为准，不自动翻译或润色。

## 验收入口与证据

显式脚本 `tests/run_air_japanese_acceptance.py` 不被unittest自动发现。默认仅执行隔离文件及UI往返，并在该验收进程禁用自动预热，避免不知情启动模型；`--generate` 才提交三个真实单条任务。使用项目本地的 `10.wav` 副本和已核实中文参考文本，参考 `all_zh` 与日语目标 `all_ja` 分开冻结。脚本不会下载模型、训练、恢复批量制作入口或自动确认短句补救。

```powershell
New-Item -ItemType Directory -Force verification/test_tmp | Out-Null
$env:TEMP = (Resolve-Path verification/test_tmp).Path
$env:TMP = $env:TEMP
# 换一个从未存在过的验收目录；不要覆盖已有证据。
.\.venv\Scripts\python.exe tests/run_air_japanese_acceptance.py --run verification/air_japanese_<新ID>
# 必须已有可用V5Turbo、参考素材及GPU；此参数才执行真实单条合成。
.\.venv\Scripts\python.exe tests/run_air_japanese_acceptance.py --run verification/air_japanese_<另一新ID> --generate
```

正常脚本不设置 `QT_QPA_PLATFORM=offscreen`，生成原生Qt窗口截图；如手动设置离屏或缩放环境，必须另列离屏结果，不能据此宣称Windows显示缩放或人工听音通过。

证据包含 `report.json`、`state.json`、逐项TaskRequest／结果／日志位置、`task_events.jsonl`、XLSX哈希及截图。原工作簿与原参考音频记录前后SHA，任务仍落在隔离项目，不写正式语音包或维护者最近项目索引。

## 本次实际执行

最终隔离验收运行于北京时间 **2026-10-12 10:29:12～10:29:52**，完整证据为 `verification/air_japanese_20261012_final/report.json`、`state.json`及`task_events.jsonl`。使用真实PySide6窗口、现有QProcess／常驻推理和本地V5 Turbo，不是旧音频事件回放，没有训练或下载。最终三条均完成生成、一次现有自动声音处理及音轨基底登记，无需手动补救；选中后播放器绑定新基底，不自动播放。

- V5 Turbo：`official-v5-a3035089`、独立Python 3.12.10，4步／CFG0、seed42、语速1.0、CUDA半精度；实际设备日志为RTX 5090、进程内 `cuda:0`，三个真实任务在推理PID `22980`完成。
- 参考为项目内 `10.wav`副本，文本「要先挑一个吗？测试一下你最喜欢的直觉。」；三个请求独立冻结 `prompt_lang=all_zh`、`text_lang=all_ja`，`air_voicepack.language=jp`，各只有一条待合成文本。
- 中文与日语原表读取各 **65项、65项可生成、0项待确认**。中文保存包含一条已提交异步编辑及一条尚在单元格编辑器中的文本；标准XLSX重新解析后按触发键、文件名、文本逐条相等。语言来回切换保留中文修改，日语正文未被中文编辑污染。
- 原工作簿SHA保持 `da109fa082f95ad8b9a315dcf42874fbe471d29fb2fa0fa283955779d2680035`；原参考与项目副本均为 `2592dc89b3bf5f4e7505e65cca1afd3f6f3ff98b38a3d2ea5e49c31b19429c27`，没有改写原表或原音频。
- 源码回归：后端相关 **100项通过，26.881秒**，日志 `verification/air_jp_backend_20261012/backend_regression.log`；扩展UI、播放完整性、旧自由合成、任务生命周期和补救相关 **75项通过，29.062秒**（其中含26项空战UI），日志 `verification/air_japanese_20261012_final/ui_regression_after_fixture_update.log`。总计175项自动测试与下列真实模型执行分开，不将测试替身计为硬件验收。

### 真实日语音频及处理测量

全部原音频与入轨基底为 **48,000 Hz、单声道、PCM16 WAV**，完整解码、有限值及非静音检查通过。现有处理模式均为 `compressed_mild`；未改变DSP或目标，最终同时满足 −10±0.5 LUFS 与不超过−1 dBTP。表内LUFS取最终文件复测 `input_i`／`integrated_lufs`，不使用loudnorm预测的 `output_i`冒充最终测量。

| 文本／触发 | 任务ID | 原／基底时长 | 原LUFS／dBTP | 基底LUFS／dBTP | 提交到处理就绪 |
|---|---|---:|---:|---:|---:|
| 12時方向／`vws_ahead` | `ac309b807cf84046bcef9eb4038d983e` | 1.880秒／90,240帧 | −16.39／−4.13 | −10.24／−1.29 | 25.328秒 |
| エンジン振動異常／`vws_critical_engine_vibration` | `e77ac4d44f6c40a8b7c5be44d400f77f` | 2.040秒／97,920帧 | −15.90／−3.68 | −10.43／−1.29 | 5.203秒 |
| 低い／`vws_low` | `be37f183c4e041789876fe621b66f7e1` | 1.440秒／69,120帧 | −18.17／−2.03 | −10.34／−1.27 | 4.875秒 |

本次「低い」实际生成1.440秒，因此取得有限LUFS并自动通过；这不证明所有单字／超短音频都可测，也没有绕过既有短句确认规则。处理未增加边界静音，基底帧数与原生成结果一致。上述耗时包含本次队列、模型与声音处理，首条与暖请求不是同一冷／暖条件，不作为固定性能承诺。

验收项目根为：

```text
<repo>\verification\air_japanese_20261012_final\空战 中文 日语 隔离验收
```

下列文件路径均相对此项目根；说话人ID为 `8d8a44464bed4a55a37b7b241724de42`，完整任务日志位于 `speakers/<此ID>/tasks/<任务ID>/`。

| 触发 | 原始WAV相对路径 | 已确认基底相对路径 |
|---|---|---|
| `vws_ahead` | `speakers/8d8a44464bed4a55a37b7b241724de42/audio/generated/ac309b807cf84046bcef9eb4038d983e/item_001_3172c4b0e3.wav` | `speakers/8d8a44464bed4a55a37b7b241724de42/audio/tracks/4ff1766f3c05477fb535859c18091b91/base.wav` |
| `vws_critical_engine_vibration` | `speakers/8d8a44464bed4a55a37b7b241724de42/audio/generated/e77ac4d44f6c40a8b7c5be44d400f77f/item_019_f414a7372c.wav` | `speakers/8d8a44464bed4a55a37b7b241724de42/audio/tracks/2cf8a8b1372642278798933ca908b317/base.wav` |
| `vws_low` | `speakers/8d8a44464bed4a55a37b7b241724de42/audio/generated/be37f183c4e041789876fe621b66f7e1/item_048_03350bf0d2.wav` | `speakers/8d8a44464bed4a55a37b7b241724de42/audio/tracks/d47a701ff0f14dd2832eb08b06ae440d/base.wav` |

基底SHA-256与实际播放器所读文件SHA一致：

```text
vws_ahead: 403358940f61a0a3fb56afb226ccf82e659034aa34dfcf435e4bfd6bb3e1bfe7
vws_critical_engine_vibration: b7aa345d4e7bc156dc65b6c85e356d67674f907fb4995be774c0932177731dcb
vws_low: 6ea49caf120225b624f55914ce1a695e09bde136094a9663ed0c5ad35bcec230
```

实际通过UI保存的文件在项目 `air_voicepack/lyrics/界面保存_zh.xlsx`及`界面保存_jp.xlsx`，分别65项。SHA为 `e7c222b5554979b74b108e77a884bc564ead11c28f9381af5f6243fff1a27964`与 `2710a5474e89354a862f17d3d3d56f2220d53717cb871117cb23dbe2877eb87f`。这是验收中明确指定的另存路径；日常默认仍为 `<项目名>_空战_<语言>.xlsx`。

另用Codex随附环境的独立 `openpyxl` 读取两份保存表，确认「台词／说明」工作表、65项正文、七列标题及格式标识合法；记录为 `independent_xlsx_reader.json`。该检查没有给应用安装依赖，生产读取／写入仍使用标准库ZIP/XML。没有实际操作Microsoft Excel桌面程序。

### 界面与失败诊断

原生Qt截图在 `verification/air_japanese_20261012_final/screenshots_native_001/`：

- `chinese_saved_latest_cell.png`：正在编辑单元格提交后保存中文表。
- `japanese_65_rows.png`：日语65项及独立目标语言。
- `japanese_vws_ahead.png`、`japanese_vws_critical_engine_vibration.png`、`japanese_vws_low.png`：三个真实新基底、波形及播放器。

首版验收脚本等待未选中条目的播放器，出现 `TimeoutError('GUI state')`，诊断保留在 `verification/air_japanese_20261012_real/failure.json`和原报告，不把该超时计为通过；后续脚本明确选中对应音轨并核对SHA。早期仅文件／UI验收还暴露合成设置未修改但GPU检测尚未就绪时，关闭错误地进入保存设备校验；修复了“未修改设置不重复保存”的入口，并有两项回归覆盖。真实合成最终运行关窗成功；最终报告与早期失败分开保留，没有通过重开冒充同一次成功。

扩展UI回归首次70项中，旧测试的 `SimpleNamespace`夹具缺少新增语言上下文字段，1项因 `_active_language`不存在失败；日志保留在 `verification/air_japanese_20261012_final/ui_regression.log`。补齐测试夹具 `zh`语言与初始视图代次后，扩展集合75项通过。此处是测试夹具未跟随接口的错误，不把它归为真实生产生成失败，也不删除失败诊断。

### 播放、剪辑、导出及中文回归续验

北京时间 **10:31:27～10:32:19** 继续在同一隔离项目执行，完整结果为 `verification/air_japanese_20261012_final/continuation.json`。

- 三个日语新音轨各执行原生播放及立即重播，裁剪后正式导出文件再播放及重播，共 **8次**；播放器错误均为空。记录的是原生媒体后端实际播放进度和结束状态，不代表有人完成主观听音。
- 两项试听来源「音轨结果／效果预览」对应同一当前剪辑身份，切换不自动播放，波形、播放器实际路径及SHA一致。
- `vws_ahead`执行保留、撤销、删除选区、撤销、还原及再次保留。每次PCM精确等于已处理基底对应片段；撤销与还原恢复基底SHA。最终保留 `[300,89940)`，90,240帧基底裁去600帧，成为89,640帧／1.8675秒。
- 入轨后的两个DSP函数设置为“调用即失败”，剪辑、撤销、来源切换及首次导出全程自动响度DSP调用 **0**、手动增益DSP调用 **0**。格式／峰值复测独立执行，没有把测量计为增益处理。
- 自动路由到项目 `exports/air/jp/`，确认文件名没有改写。成功发布后播放器实际试听导出文件，不提前当作正式导出；记录为“生成后已处理，导出为裁剪结果”。

| 实际正式导出（相对验收项目根） | 帧数／时长 | 最终LUFS／dBTP | SHA-256 |
|---|---:|---:|---|
| `exports/air/jp/vws_ahead.wav` | 89,640／1.8675秒 | −10.24／−1.29 | `9ef52bd5a6399348b4ea9a606f80ca047fd97a95d74d5d30265c7b88429b4005` |
| `exports/air/jp/vws_critical_engine_vibration.wav` | 97,920／2.040秒 | −10.43／−1.29 | `b7aa345d4e7bc156dc65b6c85e356d67674f907fb4995be774c0932177731dcb` |
| `exports/air/jp/vws_low.wav` | 69,120／1.440秒 | −10.34／−1.27 | `6ea49caf120225b624f55914ce1a695e09bde136094a9663ed0c5ad35bcec230` |

中文「注意高度」也执行新的单条生成和重新生成，任务分别为 `b0a7b93062da48de91a9183bb16e7272`与 `034af9729ef6402687b97426f0f5ffef`。两次均自动形成新波形、就绪音轨和播放器来源，不自动播放；新基底ID分别为 `ecbb15cf759f491c9d2f5c5b8374ca4a`与 `a0142c9ebee34514b2fe562cd56a18ef`，没有复用旧准备ID／剪辑坐标。旧音频及基底仍在历史中。

续验原生截图位于 `screenshots_native_002/`：三条 `japanese_playback_<触发>.png`、`japanese_cropped_named_export_no_repeat_dsp.png`、`chinese_new_automatic_track.png`和`chinese_regenerate_automatic_track.png`。截图只说明实际界面／播放状态，不评价主观听感。

### 重开与布局检查

续验重新建立真实管理器和项目窗口，读取先前已保存的中文修改与三个日语音轨；两种语言及处理基底恢复正常，不重新执行DSP。此前原生 `inspect_ui.py`检查也完成窗口关闭；新项目明确打开标准保存表的复用由实际XLSX读写／导入及UI自动测试覆盖，未额外创建另一套原生窗口作为完整手工验收。

另执行 **18组Qt离屏布局预览**：中文／日语 × 960×640、1280×800、1600×1000 × Qt100%／125%／150%。保存／更多／语言入口可见，工具栏无相交，四列表头宽度足够，列宽未溢出视口。结果为 `verification/air_jp_layout_20261012/summary.json`及同目录PNG。此组用生成、设备与播放器替身，未运行模型或播放，不等同Windows原生显示缩放；小窗口上方既有设置需独立滚动。现有更多／导出按钮Unicode箭头在该字体出现方框，记录为保留的视觉限制，本轮没有改动无关按钮风格。

### 通过与尚未完成的检查

| 检查 | 本次状态 | 证据／限制 |
|---|---|---|
| 中文／日语原表65项、关键选择、读音分离 | 通过 | 原表解析及两种语言标准表往返 |
| 最新单元格、异步编辑、XLSX往返 | 通过 | `ui.zh_save/jp_save`，当前编辑器已提交 |
| 语言切换与文本、模型参考语种隔离 | 通过 | 中文编辑保留；三个请求目标日语、参考中文 |
| 日语3条真实单条合成、非静音 | 通过 | 新任务、原WAV、运行时及设备证据 |
| 一次自动声音处理、音轨就绪、SHA匹配 | 通过 | 三个不可变基底及实际播放器路径，不自动播放 |
| UI退出、原Excel和参考保全 | 通过 | 最终报告完成、源SHA核对 |
| 格式错误／重复键／空文本／安全发布等回归 | 自动测试通过 | 与真实GPU结果分开；不宣称每种权限故障都在真实文件系统复现 |
| 原生播放／重播、裁剪撤销、按名导出、中文新生成／重生成 | 通过 | 真实续验 `continuation.json`；8次媒体播放、3个正式文件、2个中文新任务 |
| 入轨后剪辑／导出零重复响度与手动增益 | 通过 | 两类DSP调用即失败，实际计数0／0；PCM片段精确匹配基底 |
| 项目重开，恢复两种语言编辑与日语音轨 | 通过 | 真实续验重新session／窗口，读取保存文本及3个已就绪基底 |
| 新项目明确打开标准保存表复用 | 自动测试通过 | 实际XLSX往返与新目标项目导入；未另跑额外原生手工窗口 |
| 小／中／大窗口及Qt125%／150%预览 | 18组离屏检查通过 | 结果、PNG及替身范围见布局summary；Windows原生显示DPI未验收 |
| 人工日语听感、全部用户模型 | 未验证 | 不声明音质、发音准确性或所有模型已通过 |

## 最短用户验收

1. 打开一个空战项目，在「更多 → 打开台词表」选择原表；切换中文／日语检查65项。日语第19项必须显示「エンジン振動異常」，第48项保留「低い」。
2. 修改中文与日语各一项，停留在正在编辑的单元格时点击「保存台词表」。核对实际保存路径；关闭重开项目后检查两种语言未串用。
3. 在新的空战项目明确打开已保存XLSX，核对触发键、文件名和文本；不将原文／读音／备注当成合成正文。
4. 选择已有可用模型与真实参考，日语目标逐条生成。检查新请求为 `text_lang=all_ja`，参考仍是独立选择的语种。短句如待手动确认，先按现有补救试听并确认，再检查音轨自动出现。
5. 入轨后裁剪、撤销、试听及按名导出，确认不重新执行响度或增益；日语路由为导出根 `air/jp`。没有实际执行上述步骤时，不以此清单代替验收结果。
