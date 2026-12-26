# 构建桌面前端

主程序由 C++/QML 绘制，通过本地 QProcess 的 JSON IPC 调用 `voicepack_service`。`voicepack_backend` 继续管理项目、任务、模型子进程和音频文件。正常启动使用项目根目录的 `main.py`，它只查找同一安装下的 `bin/vocalis_frontend.exe`。

## Windows 源码构建

使用 x64 Visual Studio 2022 C++ Build Tools、CMake 3.24 或以上，以及 Qt 6.7.3 MSVC x64 SDK。SDK 需含 Qt Core、Gui、Quick、QML 及 Multimedia。主区的 Qt SDK 位于 `tool/qt/6.7.3/msvc2019_64`。在装有 CMake 的 PowerShell 中，从仓库根目录执行：

```powershell
$repo = (Get-Location).Path
$qt = Join-Path $repo 'tool/qt/6.7.3/msvc2019_64'
$out = Join-Path $repo 'bin'
cmake -S frontend_cpp -B verification/native_build -G "Visual Studio 17 2022" -A x64 "-DCMAKE_PREFIX_PATH=$qt" "-DCMAKE_RUNTIME_OUTPUT_DIRECTORY_RELEASE=$out" -DVOCALIS_BUILD_TESTS=OFF -DVOCALIS_UI_DRIVE=OFF
cmake --build verification/native_build --config Release --target vocalis_frontend
.\.venv\Scripts\python.exe main.py
```

若 `cmake` 不在 PATH，可使用 Visual Studio Build Tools 自带的 `Common7/IDE/CommonExtensions/Microsoft/CMake/CMake/bin/cmake.exe`。当前源码交付缺少 CMake 声明的部分独立测试目标，上述命令只构建应用。开发验收可在单独的构建输出中启用 `VOCALIS_UI_DRIVE`；正式程序关闭该选项。

本地开发启动时，启动器会为该前端进程配置本项目 Qt SDK 的 DLL、插件和 QML 路径。发布给其他电脑前仍须独立核对 Qt 部署、插件及实际分发许可。源码环境的启动验证不代替新机安装验收。

使用 MSVC + Ninja 时，若已有构建的 `ninja -t deps CMakeFiles/vocalis_frontend.dir/app/main.cpp.obj` 缺少 `app/service_client.h`，重新配置后用 `cmake --build <构建目录> --target vocalis_frontend --clean-first` 重建一次。旧对象未记录的头文件依赖无法靠重新链接补回。

## 数据位置

应用资料和最近项目位于程序根目录下的 `user_data`。命名台词表保存在 `user_data/lyrics_presets/air/<制作语言>` 或 `user_data/lyrics_presets/land`。项目自己的保存位置、模型与源音频继续由项目记录定位。开发验收使用独立资料目录、预览及项目夹具。

### 项目制作中的台词预设

音频制作页的“台词表另存为”继续创建不覆盖同名文件的新副本。“更多”提供“打开保存台词”和“恢复内置台词”：选择器从上述同一目录读取，左侧选择只更新右侧只读预览，确认“打开台词”才采用正文；取消、关闭和 Esc 不采用，也不更新偏好。有未提交编辑时需明确放弃，失败保留当前文本。原项目自动保存及普通 XLSX 导出的覆盖确认不变。

“下次打开时使用此台词表”保存在同一 `user_data/app_settings.json` 的 `lyrics_preset_defaults` 字段，以项目 ID、空战／陆战类别及项目语种为范围，值为预设相对路径，不复制台词正文。空战按当前制作语种隔离；陆战只隔离偏好，预设文件仍共用 `land` 目录，不创建语言台词容器。勾选并成功打开会更新该范围默认；不勾选打开另一份只影响本次，保留原默认；打开已记住的那份并取消勾选则清除默认。

再次进入同一制作页时加载有效的已记忆预设；缺失或损坏时提示原因，保留项目保存的台词。恢复内置需确认：空战使用随附的对应语种 65 项，陆战使用 1103 个稳定槽位与空正文；仅清除当前范围默认，不删除用户预设。切换台词复用原有正文修订规则，保留音频、剪辑与历史资产，不触发合成或声音处理。后端接口为 `air.lyrics.selection.*`／`land.lyrics.selection.*` 的 `list`、`preview`、`open`、`restore` 和 `enter`。

## 项目管理卡片

桌面最近项目按可用宽度排成最多三列，展示项目类型、语言及现有完成度监听的真实状态。单击卡片进入项目详情；项目管理中打开已有语音项目也先进入详情；封面和设置、标题和进度各使用同一列，来回切换采用圆形遮罩，完全覆盖后才切换页面，封面始终固定为 16:10。返回时遮罩收向原卡片中心，恢复列表滚动位置。继续制作调用项目原有路线，不更改训练、语音制作或台词数据。

新建语音项目可选封面并通过 16:10 框定位，保存时原图不动，项目副本位于项目内的 `info/cover.png`；未选择时继续使用程序自带封面。设置中的减少动效会跳过遮罩过渡。

## 音频制作的本地成品同步

空战和陆战使用项目导出设置及已有台词映射监听精确成品 WAV 路径。首次进入及后续文件变化时，当前映射目录里经核验的成品 WAV 可以更新对应当前音轨。正在编辑的选择先保留，待能够安全更新后，再以目录成品替换已提交的旧音轨，不新增撤销或历史条目，也不删除已有文件。不扫描其他目录，不运行模型或 DSP，不覆盖目录原文件。修改音轨后正式写回成品仍用既有导出流程。可视音轨按需异步读波形，未变化的音轨保留缓存。
尚未登记为可编辑音轨的稳定成品可先按实际目录内容显示波形并试听，不等待其他槽位登记。编辑仍要求完成该槽位正式接管。
空战的“音频制作”把当前草稿与正式成品分开：生成或拖入只更新当前草稿，显式导出才写入配置的 all；由资源管理器放入的精确同名成品直接显示与试听，不复制成私有音轨。生成或拖入时记录当时的同名正式成品；原文件不变时显示草稿。之后写入并稳定的新同名整数 PCM16、PCM24 或 PCM32 成品会取代草稿并直接预览；删除、无关文件和未写完文件不会取代草稿。已导出的项目音轨只有在 all 仍是同一版本时复用其编辑记录。

### 单次批量生成

空战和陆战制作页可为一个槽位生成 2–10 条候选。`air.batch.*` 和 `land.batch.*` 的 `start` 冻结槽位、台词、参考音与参数，各候选使用不同的种子，并通过 `batch.changed` 返回完成进度和可试听的结果。`adopt` 指定候选编号，采用成功后清理同批其余音频。`cancel` 取消剩余任务并清理候选。采用只更新当前音轨，正式成品仍由导出流程发布。

「工具与组件」可按需安装说话人相似度评测。安装后自动用同一参考音评测整批候选，优先使用确认执行了模型计算的 CUDA，失败则整批重试 CPU。未安装或无法评分时仍可试听和采用，使用原生成顺序。

### CAM++ 离线组件

在「设置 → 工具与组件」的「说话人相似度评测」卡片选择单独的 CAM++ ZIP，核对预览并确认安装。该包用现有的 Windows x64 Python 3.11 服务运行 CPU 评测。安装校验固定的模型与 wheel 内容，原 ZIP 可继续在同平台复用。

构建时准备 [固定 sherpa-onnx 发布资产](https://github.com/k2-fsa/sherpa-onnx/releases/expanded_assets/speaker-recongition-models) 的 ONNX 文件，以及含原始 `onnxruntime-1.19.2-cp311-cp311-win_amd64.whl`、`kaldi_native_fbank-1.22.5-cp311-cp311-win_amd64.whl`、[ModelScope v1.0.0 模型卡](https://www.modelscope.cn/api/v1/models/iic/speech_campplus_sv_zh_en_16k-common_advanced/repo?Revision=v1.0.0&FilePath=README.md)（保存为 `CAMPP-MODELSCOPE-README.md`）和 [Apache-2.0 原文](https://www.apache.org/licenses/LICENSE-2.0.txt)（保存为 `Apache-2.0.txt`）的输入目录。

```powershell
.\.venv\Scripts\python.exe -B scripts/build_offline_camplus.py `
  --model "<ONNX 文件路径>" `
  --inputs "<输入目录>" `
  --output "test/offline_camplus/Vocalis-CAMPlus-2026-11-19-Windows-x64.zip"
```

构建脚本核对三个固定载荷的大小和 SHA-256，写入清单与许可材料，并输出 ZIP 的 SHA-256。主应用依然支持按需下载。
