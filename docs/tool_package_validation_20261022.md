# 2026-10-22 可选组件包安装校验

本次基于 PR #4 原 head `c5e509c`，保留其完整134文件整合及 main 已有的三高五中安装修复，追加安装摘要复用。没有独立重做安装器、模型后台或包格式。实现及CLI用法见[安装与恢复说明](tool_package_installation.md)。

## 实现与范围

- GUI检查与安装复用同一受保护ZIP句柄，整包与清单摘要各计算一次；安装前和注册提交前重新核对外部可信索引。
- 解压写盘同步校验payload大小、SHA及ZIP CRC。新解压树发布前后只核对成员、类型、大小及FileID，不复读所有内容。
- 中断后不能证明可信的暂存保留、重新安全解压一次。已有／已发布目的树独立完整验证一次；启用、回滚、执行授权仍保留内容校验。
- 同版本不同可信内容需GUI第二次确认或CLI `--force`；独立写入确认、来源、撤销、协议及路径保护不豁免。旧组件目录保留。
- Windows输出保护转成原生句柄，不为每文件占CRT描述符；目录发布前释放child guard再立即重命名，之后核对身份。此处不承诺抵御同机同权限恶意进程在释放到rename空隙刻意改写。
- 默认只显示聚合阶段进度，不逐文件刷屏。未修改GSV、DSP、模型环境或生成品质参数。

## 执行证据

当前GUI Python3.11环境，Windows真实文件系统，惰性小型ZIP，不运行其中的程序。

```powershell
New-Item -ItemType Directory -Force verification/test_tmp | Out-Null
$env:TEMP = (Resolve-Path verification/test_tmp).Path
$env:TMP = $env:TEMP
$env:QT_QPA_PLATFORM = 'offscreen'
.\.venv\Scripts\python.exe -B -m unittest tests.test_tool_packages tests.test_tool_package_hash_reuse tests.test_optional_tools_ui -v
```

- 主区90/90通过，8.890秒：正常安装、摘要／内容读次数、真实输入写入／替换拒绝、信任撤销、错误SHA／CRC、暂存篡改恢复、取消、原子注册失败、同版确认、路径／链接／重复成员保护。
- GitHub交付隔离检出（以原PR4为基线追加本轮文件）重新运行同一范围，90/90通过，9.790秒。未从主区混入其它未提交内容。
- Qt控件及确认操作为离屏＋测试替身，不冒充原生桌面人工操作。
- 单个1字节文件的8300原生guard测试通过，CRT占用0，关闭后解锁；不是数万payload实际组件包安装验收。
- 另3/3真实CLI子进程检查通过：初次安装、同版缺force拒绝、明确force切换并保留旧版本。
- 后端通过Python3.9语法解析，本次未用3.9解释器执行。

同一4,196,396字节惰性包、5个payload，修改前后实际读取计数：

| 项目 | 之前 | 之后 |
|---|---:|---:|
| 整包摘要扫描 | 3遍 | 1遍 |
| payload落盘内容校验 | 每文件2遍 | 0遍 |
| payload压缩流读取 | 每文件1遍 | 每文件1遍 |
| 检查＋安装耗时 | 0.1034秒 | 0.0734秒 |

新安装仍必须读取压缩流进行解压，不声称零读取。一次4MiB样本受系统缓存和顺序影响，不能外推11GB包的提速比例。小型描述及注册元数据读取不等于全组件内容复读。

此前PR4的127＋8项隔离检查保持原证据范围，见[前次验证](update_validation_20261021.md)；本次不重复昂贵全量检查。未运行11GB包安装、全新机器完整组件恢复、原生桌面安装操作、模型推理或训练。日志和备份保存在本机隔离验收目录，不上传verification或私人素材。
