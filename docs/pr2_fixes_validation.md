# PR #2 安装恢复与兼容修复

## 范围

2026-10-20，以 Diderde PR #2 的 `56cbbd6942bf65fbd8c65402a258583424023131` 为基线，在本地隔离分支修复原审查的3项高、5项中严重性问题。保留原安装、下载选择和分块解压逻辑；不升级环境，不修改既有第三方源码、模型或项目数据。此记录不表示已推送、合并或完成整机安装验收。

## 对应修复

| 原审查问题 | 修改与验收约束 |
|---|---|
| H1：硬失败后 `verified_existing` 绕过 import 复验 | 复用 `av-skipped.json` 记录组件身份及 pending/failed/verified。先持久化验收意图，成功才解除失败；已有部署同样检查。同一次安装只复用相同记录及组件身份的成功验收；重新启动安装器必须复验。损坏记录或写入失败不默认为通过。只读 check 不写验收状态。 |
| H2：完整缓存命中后 `served[0]` 越界 | 完整缓存／完整 `.part` 校验后明确返回 `verified_cache`；所有相关调用方允许无网络来源。兼容注入没有回调时记录来源未知，不编造URL。保留大小、SHA、前缀及成员检查，坏缓存不发布。 |
| H3：唯一旧版基线被替换 | 保留公共归档新清单，新增原字节旧清单；按已登记指纹或唯一整树匹配选择，不能逐文件取并集。G2PW适配按已验证身份使用精确锚点。V5清单不变，未知／混合树继续拒绝。 |
| M1：嵌套依赖缺失被当作顶层 absent | `find_spec()` 不存在才记 absent；已存在包内部的 `ModuleNotFoundError` 记依赖导入错误，沿原自判跳过硬失败／外部拦截降级分类报告。 |
| M2：畸形选路 `order` 抛 TypeError | 先校验成员为非空字符串，再检查重复；嵌套列表／对象告警回退。 |
| M3：NLTK忽略PAC | 显式PAC选择复用现有 `proxy_channels.discover()`，保持原 direct／proxy／未配置及无PAC回退。 |
| M4：慢流超出总deadline | 标准urllib候选传输使用可监督的短生命周期子进程；绝对预算覆盖进程启动、连接、headers及body。复用WindowsJob，纳入Job后才经stdin允许网络，超时及中断清理进程和管道。没有新增模型后台或服务。 |
| M5：切语言重新启用安装按钮 | install/check/verify/probe统一操作owner，槽入口也守卫；结果载荷不释放owner，真实线程结束后才移交。旧worker事件不能解锁新操作，取消及关闭继续清理原进程树。 |

### 源码身份

两份旧版清单的 `files` 对象指纹分别为：

- 原内置组件：`bb8138574526c7ab5726e098131ade2072acfca60082c3dfd1aae12647b08019`。
- 固定公共归档：`133da9f79ec4d87d6a1f2a04c17cbff502d1e9ec7c12ba92e6170e8af2ba8b56`。

原清单来自既有应用提交 `15e0a1c0d5c3c07dbe0b116df75fce2aca256319` 的原字节，不是根据当前tool重新生成白名单。来源元数据和资源规则纳入这份清单；适配指纹包含overlay及两套清单，避免继续复用不兼容的旧会话overlay。相同包名不表示两个内容身份相同。

## 测试与证据

详细日志保存在本地隔离worktree的 `verification/pr2_fixes_20261020/`，不提交运行库、模型、媒体或测试大产物。重复运行不累加为独立通过数。

- 原审查3项独立安装失败复现，在小型文件／导入夹具下全部通过。硬失败未修复时重跑仍失败且调用import；嵌套依赖不再记absent；完整共享缓存恢复不再越界。
- 新增专用回归分别覆盖安装验收、双基线、来源恢复及界面owner。最终进程退出码与逐模块结果一并记录，不以unittest打印OK替代进程正常结束。
- 实际原内置GSV187件、V5278件源码只读检查通过；私有overlay分别144／182个Python文件语法解析成功，原源码SHA前后相同。旧Python3.9.13真实导入新基线模块通过；未改Torch或DirectML。
- 真实本机HTTP慢body、慢headers及无headers，在0.8秒总预算下约0.797～0.813秒退出，包含进程启动和回收开销；快请求约0.172秒。真实Windows父进程强制退出后探测子进程亦退出。该证据不是公网或真实PAC可达性验收。
- 相关既有安装、解压、来源、TLS、会话及界面回归按日志列出；缺少真实官方NLTK缓存等条件的项目明确跳过。测试替身不代替完整装机。

| 验证组 | 最终结果 | 主要日志 |
|---|---|---|
| 新增安装验收／嵌套导入 | 11通过 | `integrated_test_installer_import_acceptance.log` |
| 新增双基线 | 12通过 | `final_test_source_baselines.log` |
| 新增缓存／PAC／deadline等 | 13通过 | `final_test_pr2_source_recovery.log` |
| 新增界面owner／线程生命周期 | 9通过；修后3次独立及最终复核均exit 0 | `ui_explicit_lifetime_results.json`、`final_ui_independent.log` |
| 原审查3项独立复现 | 3通过 | `review_repro_fixed.log` |
| 最终安装／来源探测／会话交叉回归 | 94通过，包含上面11项 | `integrated_results.json` |
| 基线／工具路径／部署等既有回归 | 105运行，103通过、2跳过；另GSV后端49运行，48通过、1跳过 | `baseline_tests.log`、`baseline_gsv_backend.log` |
| 来源／依赖等既有回归 | 171运行，164通过、7跳过；另排序及固定身份45通过 | `sources_existing_tests.log`、`sources_registry_tests.log` |
| 最终相关界面合集 | 139通过，进程exit 0，包含上面9项 | `ui_regressions_explicit_lifetime.log` |

这些组存在重叠，不求和为独立测试数。中间集成曾发现Qt在unittest打印OK后的GC访问违例，失败及faulthandler日志保留；最终生产代码明确QThread的窗口归属和`finished → deleteLater`，离屏测试也显式排空DeferredDelete，并增加原生对象生命周期断言。没有以先前打印OK覆盖这一失败。

## 已知限制与后续验收

- 未重新下载／解压8.84GB完整旧归档，也未在全新机器完成整套安装；公共归档分支主要用固定身份及小型夹具验证。未执行真实模型推理、ASR或训练。
- PAC发现本身沿用原独立 `PAC_FETCH_TIMEOUT`。新的总deadline约束已选候选的标准传输；自定义注入callable保留原单测接口，不声称任意闭包可被强制打断。公网CDN／真实代理未验收。
- 既有 `torch_directml` 与当前Torch的原生导入不兼容仍按原审查保留，没有通过降级Torch、补DLL或修改真实环境掩盖。此修复不宣称DirectML可用或CUDA硬件推理已验收。
- Qt检查为离屏控件／事件及真实QThread，安装子进程使用替身；原生桌面交互、DPI及完整安装窗口长时运行仍待真实验收。
- 安装器源基线选择仍有少量重复源码哈希；本轮没有扩大为哈希性能改造。

合并前仍需针对届时PR最新head复核。此本地整合分支不修改朋友的远端分支、PR、main或主工作区；没有强推、安装环境改造或模型数据迁移。

## 复审发现与Qt替身修复

随后对`32f1e44`的delegate复审发现：即使139项合集退出0，正常单项仍可能在ownership测试的`tearDown()`清理worker引用时以`0xC0000005`退出。因此该提交没有推送，失败堆栈和正常CLI命令保留于本地`verification/pr2_rereview_20261020/`；不能把上面的初轮通过记录当作独立运行稳定性的证明。

单变量诊断从Git读取原提交，在独立进程内运行原全部断言与关闭／原生销毁步骤：原样2/2崩溃，仅把测试替身的整数计数`self.started`改成`self.start_calls`后2/2正常退出。仅改`event`信号名、移除日志连接、窗口parent或`finished → deleteLater`各2/2仍崩溃。当前测试上下文中的可证原因是替身遮蔽继承的`QThread.started`原生信号；纯Qt缩减例没有复现，不能将此推广为所有PySide线程场景或声称生产安装器必然崩溃。

本次只修正ownership及probe UI两处同类计数命名，增加原生`started`信号保护断言，保留全部原测试、DeferredDelete及引用释放；没有跳过、全局保活或修改GC／Qt环境。另新增`test_installer_native_lifetime.py`的8项用例，对Check／Install／Verify／Probe四类生产QThread分别验证真实启动、排队回调、完成后原生销毁，以及活动关闭时的中断、子进程清理和销毁。外部Popen为有界替身，不执行实际安装。

最终针对性检查：

- 原正常失败单项连续5个新进程退出0；ownership完整10项模块连续5次退出0；旧诊断启动方式另2次退出0。
- 新增四类真实QThread的8项模块连续3次退出0；单项真实Install完成检查退出0。
- 五个独立针对性模块共54项通过：import验收11、双基线12、来源恢复13、ownership10、native lifetime8。
- 安装界面相关合集148项通过，进程退出0。以上组有重叠，不累计为独立总数；无跳过项。

本地证据目录为`verification/pr2_qt_fix_20261020/`，包括`native_diagnose/README.md`、`stability_results.json`、`targeted_results.json`及`related_ui_results.json`；真实线程分工日志另保留于`verification/pr2_fixes_20261020/native_lifetime_results.json`。生产源码、运行时、模型与用户数据未因此修改；完整装机、公网代理、真实模型推理及原生桌面/DPI限制仍适用。通过后仍须对最终head执行delegate复审，再按用户授权推送整合分支及创建草稿PR。
