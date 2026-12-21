# 2026-10-21 代码交付与验证边界

本次从已合并 PR #3 的 main 基线整理本地已实现修改，提交源码、小型内置台词资源、测试和文档。运行环境、模型、用户项目、私人音频、验收大产物和机器部署清单不入 Git。组件交接包另在本机准备，不是 GitHub Release。

## 改动范围

- GSV核心组件集合固定为 v2ProPlus、v4、v5dev、v5turbo：保留ASR及训练/推理共享核心，使用独立源码基线和精确移除策略。未知或混合组件仍拒绝，旧移除资源不被修复逻辑装回。
- 可选统一运行时profile路由：Python3.12.10/Torch2.7.1+cu128，源码bundle与运行时身份分开。选择记录无效时明确失败，不回退旧环境。安装器尚不支持新机完整统一环境写恢复，见[统一环境说明](gsv_unified_runtime.md)。
- 陆战1103精确槽位、台词保存/打开、逐槽生成/导入、复制分配、明确静音与音轨/导出接入。分类为车组628；无线电信息312、态势66、additional_01 97。显示投影不改变原ID、文件名或导出映射，见[陆战制作](land_workspace.md)。
- 项目重定位、参考卡片、模型生命周期、准备owner及迟到回调、发布状态保护；新生成一次声音处理后固定基底，裁剪/试听/导出不重复DSP。
- 中文默认65项模板与中日英既有安全初始化共用机制。
- 已存在的训练前置检查逐项反馈、同输入合并及旧结果拒绝；自动批次仅按选中单卡总量。距下一8GiB档不超过256MiB时只为自动推荐归档，实测显存不改写，手动值优先。未重新训练或格式化，也没有恢复用户取消的训练报告收尾。

## 本次隔离执行

GUI Python3.11环境，Qt离屏；设备、模型和安装网络均使用相应单元测试夹具。

| 检查 | 结果 |
|---|---|
| runtime profile完整性/安装保护、陆战界面/台词/路由、安装恢复/rename/import复验、训练配置 | 127/127，58.025秒 |
| 请求/会话profile边界 | 8/8，0.182秒 |

127项命令：

```powershell
.\.venv\Scripts\python.exe -B -m unittest tests.test_runtime_profile_identity tests.test_runtime_profile_installer tests.test_land_workspace tests.test_land_lyrics tests.test_land_router tests.test_setup_install tests.test_setup_install_v5_rename_retry tests.test_installer_import_acceptance tests.test_gsv_backend.ConfigurationTests -v
```

8项命令：

```powershell
.\.venv\Scripts\python.exe -B -m unittest tests.test_runtime_profile_requests -v
```

受限沙箱下先按AGENTS配置进程级TEMP/TMP；不改系统环境。此次还修正一个先前失败的常驻会话测试夹具：新模型库存校验要求真实path，夹具现在建立三个小测试文件及真实SHA，不跳过生产校验、不加载模型。主工作区原未提交内容不被该隔离测试修改。

以上不是完整测试套件或真实GPU生成验收。原始日志仅本机保留，不把未上传的verification路径当作远端证据链接。

## 复用的历史实机证据及限制

此前同机统一环境四款1轮SoVITS/GPT、使用新权重推理与ASR运行兼容结果见[统一环境说明](gsv_unified_runtime.md)；本轮未重跑。随后一次真实中文large-v3重试74/74成功，只证明运行和产物结构，不代表人工校对准确率。内置环境额外缓存不被忽略或放宽完整性校验。

- 韩语/粤语缺可靠素材，仍未验证；其它ASR素材的运行兼容不等于文字准确。
- 未执行全新电脑统一包安装、跨机GPU便携、完整长训练、全部模型/语言组合、最新原生陆战分类及人工音质验收。
- 空战实际65条成品不足，betty/rita/xiao906三个成品目录尚未完整发布；有分配代码不等于成品交付完成。
- 自研代码未新选开源许可证；第三方代码/权重各遵循原许可，不以仓库私有性替代许可条件。

没有推送用户数据、模型或运行库，没有自动合并PR。后续评审应按以上实际范围验证，不能将本文件解读为“全流程已通过”。
