# 当前音轨与FMOD校对打包交付摘要（2026-10-25）

本次在PR #4已有`9856a94`之后追加普通提交，保留此前所有交付。主工作区仍保持原main及未提交现场，未重置、自动同步或合并。运行时、模型、用户项目/音频、私人资料及verification不随源码上传。

## 实际增量

- 复用现有准确导出路径/触发/分组和完成度监听，把已核验目录成品异步载入当前音轨；已有成品不再执行声音DSP，不改用户原文件。未保存编辑、归属、源修订和异步结果仍受保护。
- 工作台只保留一个当前音轨，保留裁剪、撤销、还原、来源/基底及正式导出历史。外部成品替换/移走更新摘要，折叠行不依赖展开才显示“已有成品”。
- 制作列表使用普通/Ctrl/Shift真实行选择，导出不合并隐藏勾选。只有预览区或明确控件展开；选择、播放、生成、导出及异步完成不顺带打开已收起的编辑器。
- 单文件拖入复用原登记和一次处理/补救链，不计为正式导出；显式导入记住当时目录快照，未变旧成品不抢回新来源。共享波形单击清空将零长度选区规范为None，实际属性和信号一致；真实选区和编辑busy保护保留。
- 共用校对打包页接入成品核对和既有空战分配规则。FMOD构建串行检查→精确映射→备份替换→既有2.02 CLI构建→确认本次bank；取消复用现有协调器Event和本次进程树。无单独同步按钮，调试只打开工程。
- 设置常规保留全局程序路径并增加默认.fspro，同一JSON保存；项目独立关联优先，默认回退不写项目，已提交操作冻结显示路径与原关联快照。

空战只使用已确认中文角色素材：betty62、rita59、xiao90643，共164，all65保留，审核别名不改。陆战精确投影为车组628×med/high、态势66、信息312×voice1–4及additional_01的97×voice1–4，共2958个目标。目录拼写chief_m，additional_01按固定文件清单，不按同名递归搜索。完整规则见[FMOD流程](fmod_packaging_workflow.md)。

## 本提交快照的最小检查

在独立检出内使用主程序现有Python/PySide6，确认导入的是该检出源码；仅执行30个不同的直接相关用例，最终全部通过：

- 23项首批通过：Qt选区/选择/展开、折叠成品状态、当前轨与导入事件、配置保存重开、FMOD默认优先与冻结路径、协调器不重复审核等。
- 同批2项旧夹具因相对.fspro路径失败；仅把虚构夹具改成隔离绝对路径，未改生产校验。补跑这2项及5项FMOD后端保护用例，7/7通过（0.565秒）。
- 后端5项含临时真实文件复制/备份/回滚、精确一源多目标及拒绝歧义/越界/缺目标、静默CLI取消、同步后异常及旧bank拒绝。CLI和WindowsJob均为替身，假PID不接触真实进程。
- Qt为离屏控件/页面与测试播放器/协调器；路径和配置为隔离夹具。没有以这些检查冒充真实GSV/FM0D、Windows前台听音或完整制作验收。
- 所有本次候选Python做AST检查，三语资源/占位符及暂存差异做必要静态检查；候选内容检查未发现凭据、私人目录、独立DeepSeek内容或模型/媒体/大二进制。

代表性小检查可用以下入口运行（需项目原开发环境，无个人模型要求）：

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_waveform_selection_clear tests.test_fmod_default_project tests.test_air_completed_slot_summary tests.test_folded_export_summary -v
.\.venv\Scripts\python.exe -m unittest tests.test_packaging_jobs.PackagingJobTests.test_exact_fmod_asset_projection_preserves_roles_and_radio_inventories tests.test_packaging_fmod.PackagingFmodTests.test_silent_cli_can_be_cancelled_and_owned_process_is_reaped -v
```

Windows受限测试沿AGENTS设置本进程TEMP/TMP到既有隔离临时目录；Qt用`QT_QPA_PLATFORM=offscreen`，不改系统环境变量。完整命令与原日志由维护者在本机验收目录保留，不上传私人材料。

## 未执行与限制

- 没有运行真实GSV、ASR、训练、预热、声音DSP或人工听感；此前一次处理/不可变基底规则不变，入轨后裁剪和导出不重新归一化。
- 没有读写用户真实FMOD工程或执行实际bank构建；真实安装版本、项目元数据、2958/164个真实目标、游戏加载及全流程取消仍待实机验收。仅保留已核实2.02 CLI契约，不推测其他版本参数。
- 本次没有补齐缺失语音或完整发布空战三个成品目录。65份当前成品不足的既有限制仍有效；代码中分配/同步能力不等于素材已齐全或完整成品验收通过。日/英空战自动FMOD分配缺审核规则时明确停止。
- 同步完成后构建失败/取消保留同步素材、原素材备份和manifest；不宣称整个FMOD过程是一个原子事务。复制失败才按原补偿恢复，并拒绝在半同步状态启动构建。
- 当前成品编辑链支持单/双声道8–192kHz PCM16 WAV，其他规格明确报告，不擅自转码覆盖源文件。全目录性能、网络盘、原生多显示器缩放和全量回归未执行。
- 继承PR #4已有安装、统一运行时、资源许可、存储及语言未验范围；不以本次小检查覆盖这些历史限制。

用法和配置见[校对打包](packaging_workflow.md)、[FMOD流程](fmod_packaging_workflow.md)、[常规设置](general_settings.md)及[工具工作台](tools_workbench.md)。
