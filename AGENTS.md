# 项目协作说明

## 现有事实

- Vocalis Studio / voicewt 是 Windows 64 位《战争雷霆》语音包制作工具。入口 `main.py` 启动 `bin/vocalis_frontend.exe`，主界面源码在 `frontend_cpp`（C++ / QML，Qt 6.7.3）。`voicepack_service/service_main.py` 使用 `.venv/Scripts/python.exe`（Python 3.11.5、PySide6 6.7.3）提供本地 IPC 服务。`voicepack_ui` 保留安装器和已有工具的兼容入口。
- 自研任务、适配及音频处理在 `voicepack_backend`。GSV 模型任务由 `gsv_task_manager.py` 经 QProcess 启动 `voicepack_backend/worker.py`，复用串行队列、Windows Job 取消和日志。
- 第三方组件在程序旁 `tool`。存在有效 `tool/gsv/runtime_selection.json` 时，四款 GSV 与 ASR 共用 `tool/gsv/runtimes/unified-py312-cu128-v1/runtime/python.exe`（Python 3.12.10／Torch 2.7.1+cu128）；源码 bundle 仍分开。身份固定于 `runtime_profile.py` 及应用基线，无效选择记录必须报错。无激活记录时兼容旧3.9／V5 3.12路由；原环境仅供回滚。主进程不加载 GSV 模型，详见 `docs/gsv_unified_runtime.md`。
- 导出使用应用级 `AudioExportCoordinator`、线程池和 FFmpeg 子进程；试听复用 `media_player.py`。工具路径从应用位置解析，不依赖工作目录。
- 无GSV工具入口为 `tools_window.py`／`tools_workbench.py`，`workflow=tools`项目复用逐槽控制器、来源登记与上述音频后台，不构造训练页或提交模型任务。使用内部稳定音频归属而不要求用户配置说话人，见 `docs/tools_workbench.md`。
- 项目描述通过 `project_descriptor_path()` 定位：精简项目为 `info/project.json`，旧项目兼容根 `project.json`；两处同时存在必须报错。布局2以 `project_paths.py` 定位资源，`compact-v1` 使用稳定说话人 ID 与可读资源目录映射。业务记录用 `project_record()`／`speaker_path()` 等入口，不硬编码描述位置或模型目录。迁移与字段兼容见 `docs/project_storage_migration.md`。
- 导出设置、发布记录及处理缓存按布局定位，使用现有权威记录，不建立重复参数。导出／效果试听使用隔离 `tool/ffmpeg`，GSV保留自己的FFmpeg。处理基底、非破坏性剪辑及发布保护见 `docs/audio_export_workflow.md`。
- 项目资源在用户工作区；共享组件与底模在应用 `tool`，外部引用不擅自搬迁。应用可控资料、全局索引、缓存及临时默认路径由 `application_paths.py` 定位到实际程序旁 `user_data`，不使用工作目录或冻结解压目录，不可写须报错且不回退系统盘。旧AppData仅按已知文件兼容读取／一次复制个人资料。隔离测试产物在 `verification`，截图在 `screenshots` 或对应验收目录，详见 `docs/local_data_paths.md`。
- 启动使用 `.\.venv\Scripts\python.exe main.py`，前端构建见 `docs/native_frontend.md`。Python 测试使用 `.\.venv\Scripts\python.exe -m unittest discover -s tests -v`。完整分发安装器仍待独立验收。
- 受限沙箱测试时，将进程的 `TEMP`／`TMP` 指向已建立的 `verification/test_tmp`，避免沙箱临时目录的重命名权限限制；不改用户全局环境。

## 项目约定

- 复用现有任务、队列、取消、日志、播放器和音频处理，不为同类功能建立重复后台；第三方代码与自研代码分开维护。
- 保持白底橙色、简洁按钮和清晰层级。解析、复制、解码、波形、模型和导出任务不得阻塞 GUI；保持滚动、焦点及编辑状态，下拉框和数值框不能因页面滚轮误改参数。
- 保留用户原音频、模型、已生成成果、历史任务和编辑记录。测试使用隔离目录；覆写须明确确认并可恢复。任务提交时冻结输入、归属及参数。
- 按当前任务修改；不顺带重构无关模块、升级 GSV／ASR 环境、下载大型模型或启动长训练。不修改全局 Codex 配置。
- 使用项目侧文件及原子保存保持旧项目兼容；详细功能与接口写在 `docs` 对应文档，不将临时任务状态写入本文件。
- 项目写入沿用 `project_access` 租约；迁移先核对清单、复制校验及只读试开，再发布。原目录、历史请求和确认记录保留，不靠重算身份或重跑DSP掩盖路径失效。
- 交付说明修改文件、实际测试、阻塞和未执行项。真实硬件／媒体验证与模拟、离屏测试分开；未执行的检查不得宣称通过。
