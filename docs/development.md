# 协作开发指南

主桌面使用 C++/QML，Python 服务承载业务逻辑。[原生前端构建](native_frontend.md)记录了本地 Release EXE 的构建方法。模型、运行时、用户项目及历史验收产物单独管理，恢复模型功能见[第三方组件配置](third_party_setup.md)。完整安装器仍待验收。

## 1. 主程序环境

当前开发基线为 Windows 64 位、Python **3.11.5**、PySide6 **6.7.3**。`requirements.txt` 固定 PySide6 版本；其余 GUI 依赖由该发行包安装。使用独立虚拟环境，避免继承其他 Python 环境：

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

建环境前确认 `python` 指向预期的 64 位 Python 3.11。以上是源码启动步骤，不是 GSV 或模型的一键安装。没有 `tool` 组件时可开发 GUI、项目持久化和纯逻辑；模型功能的缺失提示不能当作推理验收通过。

GUI 不导入 Torch、Gradio 或 GSV 模型。旧 GSV／ASR 使用 `tool/gsv/runtime/python.exe`（Python 3.9.13）；V5 使用独立的 Python 3.12.10，不能用 GUI 虚拟环境代替它们。后台模块需兼容实际目标解释器，不能把 GUI 的 Python 3.11 专用语法移入旧 GSV 执行代码。

上述为未激活统一 profile 的兼容路由。存在有效 `tool/gsv/runtime_selection.json` 时，`bundles.py`／`tool_paths.py` 将四款与 ASR 指向同一固定 Python3.12／Torch2.7.1 环境，任务冻结独立的 `runtime_profile`；源码 bundle 和历史请求身份不变。原生 DLL 路径不继承其他 Python／Conda。不要硬编码某个旧 runtime，也不要用更宽的哈希检查迁就损坏组件。详见 [统一环境](gsv_unified_runtime.md)。

GSV统一组件安装使用 `install.bat --dry-run`、`install.bat --yes` 和 `install.bat --check`。四款保留模型作为一个安装单元，具体原始归档、独立core基线及恢复行为见 [第三方组件配置](third_party_setup.md)。8.84GB上游归档仍可能被获取后暂存投影；没有最低60GiB磁盘门槛，也不把单元测试通过写成全新机器安装通过。不要通过直接运行旧 `copy-gsv` 导入未裁剪完整包，或借旧 V5 命令绕过统一安装；V5公开修复命令需明确 `--yes`。

## 2. 源码与数据归属

| 路径／模块 | 职责 |
|---|---|
| `main.py`、`frontend_cpp/app/main.cpp`、`frontend_cpp/qml/Root.qml` | 正常启动入口、Qt 窗口生命周期及 QML 页面 |
| `voicepack_service/service_main.py` | 前端请求和事件的本地 Python IPC 入口 |
| `voicepack_ui/project_store.py`、`project_workspace.py` | 项目创建、最近项目、说话人和工作区 |
| `voicepack_ui/training_workspace.py`、`training_drafts.py` | ASR／格式化／训练 UI 和草稿 |
| `voicepack_ui/air_workspace.py`、`audio_workspace.py`、`synthesis_settings.py` | 空战逐条制作及陆战／自由合成，共用模型与参考设置 |
| `voicepack_ui/gsv_task_contract.py`、`gsv_task_manager.py`、`win_job.py` | 请求快照、应用级串行队列、QProcess、Windows Job、取消和日志 |
| `voicepack_ui/inference_session.py`、`voicepack_backend/resident_worker.py`、`resident_inference.py` | 一个活动推理会话、预热、参考缓存及配对切换 |
| `voicepack_backend/worker.py`、`launcher.py`、`overlay.py`、`v5_overlay.py` | 独立任务执行及应用私有适配，不改第三方原文件 |
| `voicepack_backend/tool_paths.py`、`bundles.py` | 从应用位置解析工具路径，按版本选择运行时 |
| `voicepack_backend/asr.py`、`annotations.py`、`voicepack_ui/annotation_editor.py` | 离线 ASR、标注修订与原生试听校对 |
| `voicepack_ui/audio_processing_coordinator.py`、`voicepack_backend/audio_processing.py`、`manual_audio_processing.py` | 共用线程池、FFmpeg 与自动／手动声音处理 |
| `voicepack_backend/audio_tracks.py`、`audio_edits.py`、`audio_export.py` | 已确认音轨基底、非破坏性裁剪、转换、安全发布 |
| `voicepack_ui/media_player.py` | 原生播放器及安全停止／重播 |
| `tests/test_*.py`、`tests/device_fixtures.py`、`tests/audio_track_fixtures.py` | 共享单元测试和夹具；测试模块也提供其他测试模块复用的构造函数，夹具不是用户素材 |
| `packaging/resource_rules.json` | 源码及程序旁组件的分发规则；不是构建脚本 |
| `tool` | 外部源码、独立运行时、共享底模及许可证材料 |

用户项目在用户选择的工作区，包含 `project.json`、侧文件以及 `speakers/<ID>` 下的数据集、任务、参考卡片、模型和音频。最近项目索引和任务目录在 Windows 应用数据目录。常驻推理的私有 overlay／缓存在任务 catalog 的 `resident_sessions/<session_id>`；真实请求的参考副本、输出、库存及日志仍归项目。`verification` 和 `screenshots` 是本地隔离验收产物，不提交私人音频、模型、日志或项目副本。

## 3. 接手降噪开发时的真实边界

**目前没有端内降噪任务入口。** `TaskKind` 包含 ASR、推理、1A／1B／1C／一键格式化及 GPT／SoVITS 训练，不含降噪；首页“工具调用”仍为后续入口。响度统一、限制器和剪辑不能描述为语音降噪。

当前 core profile 已取消 GSV 附带的 `tools/cmd-denoise.py`、`tools/denoise-model`、`tools/uvr5` 及独立音频切分入口。未应用裁剪的旧组件树可能仍有这些文件，但它们不是保留组件或端内降噪接口。不要让恢复清单把它们重新装回，也不要将其旧脚本的自动远程模型回退当成应用能力。

数据集处理与专门降噪模块由后续独立需求决定，本轮不提供替代工具或猜测其模型。需要研究上游时，以已记录的官方源码提交为依据；不能直接导入附带 WebUI、把模型放入 GUI 环境或在缺资源时自动下载。轻量化保留的音频解码／重采样和训练特征提取不等于独立音频切分功能。

后续降噪功能应在 `voicepack_backend` 增加应用自有适配，通过现有任务契约、队列、QProcess、Job、逐文件校验和日志接入；输出写入项目私有目录，原音频保持不变。先提出模块边界和模型配置，再实现，不另建一套任务系统，也不为试验启动 WebUI。可参照现有 [任务契约](../voicepack_ui/gsv_task_contract.py)、[TaskManager](../voicepack_ui/gsv_task_manager.py)、[逐文件 ASR 适配](../voicepack_backend/asr.py) 和 [音频协调器](../voicepack_ui/audio_processing_coordinator.py)，不是直接复用 ASR 模型进行降噪。

## 4. 测试与验收

可先运行不加载真实模型的检查：

```powershell
New-Item -ItemType Directory -Force verification/test_tmp | Out-Null
$env:TEMP = (Resolve-Path verification/test_tmp).Path
$env:TMP = $env:TEMP
$env:QT_QPA_PLATFORM = 'offscreen'
.\.venv\Scripts\python.exe -m unittest tests.test_devices tests.test_air_voicepack tests.test_synthesis_settings -v
```

这三组使用测试夹具／替身检查设备路由、映射和共享设置，核心测试不需 `tool`、真实模型或个人音频，不证明 GPU 或音质。空战模块还含一项存在本地工作簿时才执行的历史来源核对；没有该文件时跳过，不需要为运行测试获取私人表格。本次在现有 Windows 环境执行55项通过，仅证明该命令在现有环境可运行；新电脑仍需分别记录实际结果。`TEMP`／`TMP` 仅影响当前终端；关闭终端后不保留。真实桌面运行前移除当前终端的 `QT_QPA_PLATFORM`，或开启新的终端。

完整单元测试入口：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

完整套件中部分媒体／组件测试依赖已部署的 FFmpeg、GSV 底模或本地资源，可能按实际条件失败或跳过。提交 PR 时报告实际命令、通过／失败／跳过及其前提，不把无组件环境称为完整验收。开发仓库只纳入 `test_*.py` 和上述两份夹具文件；历史 `run_*_acceptance.py`、`render_*.py` 和验收产物不上传，也不是共享单元测试前提。训练和真实模型验收必须明确授权、隔离输出，并记录硬件与实际执行范围。

## 5. 分支与 Pull Request

克隆时请使用有仓库访问权限的账号。没有写入权限时，若仓库允许 Fork，请先创建副本并替换示例里的仓库地址。使用自己的 GitHub 账号提交改动，无需共享密码或令牌。

```powershell
git clone https://github.com/beikuwawa/Vocalis-Studio.git
Set-Location Vocalis-Studio
git switch -c feature/denoise-adapter
```

每项功能使用独立分支，修改并测试后检查差异，明确暂存具体文件。以下以修改这份开发说明为例；开发降噪时将 `git add` 的文件参数替换为经过检查的适配器、UI和测试文件，不加入 `tool`、个人项目或音频：

```powershell
git status --short
git diff
git add -- docs/development.md
git diff --cached
git commit -m "docs: clarify developer setup"
git push -u origin feature/denoise-adapter
```

在 `beikuwawa/Vocalis-Studio` 的 GitHub 页面打开 **Pull requests → New pull request**，选择仓库实际默认分支作为 base、`feature/denoise-adapter` 作为 compare，检查文件差异并填写说明后提交。若推送后出现 **Compare & pull request**，也可从那里进入。PR说明包括改动范围、真实测试、依赖前提、数据兼容及未验证项；由另一位协作者审查后再合并。提交过大的二进制或发现私人资料时停止推送，先核对暂存内容；不改写历史、不强推、不直接覆盖他人工作。

保留白底橙色、后台异步和编辑状态。生成后声音处理只执行一次，确认后锁定不可变音轨基底；裁剪、试听和导出不重复处理。实现依据见 [音轨记录](../voicepack_backend/audio_tracks.py)、[安全导出](../voicepack_backend/audio_export.py)、[常驻会话](../voicepack_ui/inference_session.py) 和 [版本／训练参数映射](../voicepack_backend/configuration.py)。本体自研代码采用 [GPL-3.0-only](../LICENSE)，应保留现有署名，向程序接收者提供这一版对应的源代码。外部软件、组件和素材依各自的许可提供，详见[第三方声明](../THIRD_PARTY_NOTICES.md)。

## 6. Windows x64 便携版构建与源码交付

1. 从实际发布提交检出源码。按[原生前端说明](native_frontend.md)准备 MSVC、CMake、Ninja、Qt 6.7.3 和应用虚拟环境。构建 Windows Release 时向 CMake 传入指向仓库 packaging/portable.cmake 的绝对 CMAKE_PROJECT_INCLUDE 值，使用随附的版本资源与图标。保持 VOCALIS_UI_DRIVE 关闭。
2. 依赖与用户数据分离。准备 CPython 3.11.5 x64 嵌入包、3.9 与 3.12 两个工作进程的编译用解释器、Qt 运行库和经过核查的 tool/ffmpeg 工具。按 scripts/build_windows_zip.py 的 stage_application 清单准备 credits/app 的 Qt、Chromium 许可与 credits/sources 中对应的 FFmpeg 源码归档。额外说明来自 packaging/licenses。独立模型、外部项目和可选组件不放入本体。
3. 使用 scripts/build_windows_zip.py 的 --portable-payload、--stage、--zip、--frontend、--credits、--python-archive 参数，并按顺序为两个解释器各给一次 --worker-python。使用 scripts/build_portable_exe.py 指定 --app-zip、--output、--build-id、--build-number 和 --icon packaging/oc.ico。升级兼容需要用 --upgrade-from 逐个传入经过核查的旧版 managed.json。不得用用户本地目录生成受信任的旧版清单。
4. 交付前检查 runtime/LICENSE、THIRD_PARTY_NOTICES.md 与仓库文件逐字节一致，并从设置离线读取。用测试副本验证首次启动、升级与重开。随发布页提供同提交源码、构建脚本和依赖的准确源码获取方式。单有 FFmpeg 主仓库源码不能证明第三方静态构建的全部依赖均可取得。缺少必要分发材料时，先保留本地验证结果，补齐后再发布。
