# 可选组件包安装：摘要复用与恢复

适用于 `voicepack_backend/tool_packages.py` 和现有组件管理窗口。仅静态读取、复制及注册，不执行包内程序，不建立另一套模型后台。

## 正常安装的读取口径

1. `inspect_package()` 持有实际 ZIP 的受保护读取句柄，整包 SHA-256 和根级 `vocalis_tool.json` SHA-256 各计算一次。返回可关闭的 `PackageInspection`，显示用字典与安装权威快照分开。
2. GUI 确认后将该凭据传给 `install_package(..., inspection=report)`。JSON、普通字典、关闭后的凭据以及另一输入路径都不能代替它。CLI 一次安装调用内部完成检查和安装。
3. 安装前及提交注册前重新读取**外部**可信来源索引，核对原摘要、发布者、来源及撤销状态。索引由独立审核流程管理，包内自述、journal 和 `--force` 都不能建立信任。
4. 解压必然读取压缩流。每个 payload 在写入时累计大小和 SHA-256，并核对清单；ZIP CRC 同时有效。清单从已检查的原始字节写入，不再重新读取、重新计算其摘要。
5. 发布前后仅检查精确文件／目录集合、普通类型、大小及本次写入的 FileID。新安装不对落盘内容做第二遍 SHA，也不为摘要再次全扫描 ZIP。

Windows 输入句柄使用 `GENERIC_READ / FILE_SHARE_READ`，在确认期间及整个安装期间拒绝写入、删除和替换；随后 ZIP 解压读取同一对象。路径再次核对文件身份，不只依赖时间和大小。GUI 换包或关闭时释放凭据；取消文件任务会等后台结束再释放。

每个新输出文件在写入及暂存库存检查期间持有拒写保护，完成后转成原生 DuplicateHandle，避免数万文件耗尽 CRT 描述符。Windows 目录重命名要求关闭子文件句柄，因此正式发布前关闭保护并立即重命名，之后核对文件身份。应用部署锁和新暂存目录保证应用内部无并发写入；这不是对同机同权限恶意进程在释放到重命名空隙刻意改写的零窗口保证。独立启用、回滚及执行授权仍保留完整内容 SHA 校验。

## 恢复与既有目录

- journal 记录流程，不证明残留内容可信。中断后不能安全证明暂存未变时，将旧暂存保留为 `.staging/<事务ID>.previous-<随机ID>`，重新检查输入一次、重新解压并流式校验一次。不先扫描残留全树再重新解压。
- 已发布目录存在而注册未完成，或再次安装同一个已有包时，该目录不是本次新写入的受保护输出，因此独立完整验证一次后才注册。校验失败保留旧注册，不覆盖它来掩盖错误。
- 已完成事务的恢复按钮只返回 `already_complete`，不重新激活旧版本，不把它作为新的执行授权。
- 失败、取消和旧版本目录保留；不自动清理备份及诊断。恢复后的旧暂存会额外占空间，明确审核后再处理。

## 同版本不同可信内容

默认抛出 `ToolPackageConflict`，GUI 另行询问是否切换同版本内容，取消不改活动注册。确认后仍重新核对当前外部信任索引。新内容使用完整包 SHA 的前16位组成独立目录，只切换活动注册，旧目录和回退记录保留。

以下仍硬拒：未确认写入、来源未知／撤销／冲突、摘要或 payload 不符、路径穿越、重复／大小写冲突、链接／重解析点／特殊文件、包 ID 摘要前缀碰撞、不兼容平台或协议、无法安全打开／占用、Windows 启动链路径过长，以及正在使用的组件。`--force` 仅授权同版切换，不豁免这些条件。

## CLI

在仓库根目录运行；只使用当前 GUI Python，不调用模型或联网下载。CLI操作前退出主程序或确保组件已释放；部署锁串行化安装操作，不代替主程序内的模型会话协调：

```powershell
.\.venv\Scripts\python.exe -B -m voicepack_backend.tool_packages inspect <组件.zip> --trusted-sources <外部可信索引.json>
.\.venv\Scripts\python.exe -B -m voicepack_backend.tool_packages install <组件.zip> --packages-root <组件安装根> --trusted-sources <外部可信索引.json> --confirm
# 仅在明确同意切换同版本不同可信内容时增加 --force
.\.venv\Scripts\python.exe -B -m voicepack_backend.tool_packages recover <事务ID> --packages-root <组件安装根> --trusted-sources <外部可信索引.json> --confirm
```

进度输出到 stderr，最终 JSON 到 stdout，失败返回2。GUI 显示“校验中／解压中／完成”，进度按时间聚合，不逐文件刷屏。CLI 独立检查命令结束时关闭句柄；以后执行单独安装命令仍需新的检查，不能拿旧 JSON 摘要跳过输入保护。

## 针对性验证

```powershell
New-Item -ItemType Directory -Force verification/test_tmp | Out-Null
$env:TEMP = (Resolve-Path verification/test_tmp).Path
$env:TMP = $env:TEMP
$env:QT_QPA_PLATFORM = 'offscreen'
.\.venv\Scripts\python.exe -B -m unittest tests.test_tool_packages tests.test_tool_package_hash_reuse tests.test_optional_tools_ui -v
```

这些测试使用惰性小型 ZIP，不执行其中的解释器或适配代码。真实大型组件安装、模型推理及训练不是这些测试的通过范围。
