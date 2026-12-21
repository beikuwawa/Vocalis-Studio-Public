# Vocalis Studio ver 1 · Windows x64 运行库来源及替换

取得同版运行库源码，请向提供该版 Vocalis Studio 的分发者索取同名配套附件 **Vocalis-Studio-ver-1-runtime-sources.zip**。配套附件可离线解压，内含 Qt、Qt for Python 和动态 FFmpeg 的上游版本源码，以及校验表和可选的取源脚本。未收到附件时也可按 Runtime-Sources.sha256.tsv 的 HTTPS 地址取得每个文件。Vocalis Studio 运行时不会调用这些下载地址或脚本。

## Windows 前置条件

本版以 Windows 10 / 11 x64 为目标。Direct3D 着色器编译器使用 Windows 的 D3DCompiler_47.dll。Microsoft Visual C++ v14 x64 运行库由系统提供。本软件不随包分发这两类 Microsoft DLL。请勿从非官方 DLL 下载站补文件。

如缺少 VCRUNTIME、MSVCP 等组件，使用微软提供的 [Visual C++ v14 x64 最新支持版](https://aka.ms/vc14/vc_redist.x64.exe) 安装或修复，详情见 [微软版本说明](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist)。应用使用 MSVC 14.44 工具集，运行库须与所用工具集兼容且足够新。系统 Direct3D 组件损坏时请先修复或更新 Windows。

## 内容与验证

- **Qt 6.7.3** 采用 [官方模块归档](https://download.qt.io/archive/qt/6.7/6.7.3/submodules/)。包含 qtbase、qtshadertools、qtdeclarative、qtsvg、qtimageformats、qtmultimedia、qtwebchannel、qtwebengine、qttools 和 qttranslations。Qt PDF 及相关 Chromium 源码来自 qtwebengine 模块。
- **PySide6 / Shiboken6 6.7.3** 共用 [Qt for Python 上游源码归档](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.7.3-src/)。Qt 和 Qt for Python 各归档的官方详情和 SHA-256 可在下载地址后加 `.mirrorlist` 查询。
- **动态 FFmpeg 7.0.2** 来自 [FFmpeg 发行归档](https://ffmpeg.org/releases/)。附件包含原 tar.xz、分离签名和公开签名密钥。SHA-256 与 [OpenEmbedded 7.0.2 版本记录](https://lists.openembedded.org/g/openembedded-core/message/203797) 一致。独立验证签名时先按 [上游验证说明](https://ffmpeg.org/download.html) 核对可信密钥指纹；同一压缩包内的密钥本身不能证明来源。
- 此附件限于上述动态运行库。FFmpeg 命令行、Vocalis 自研代码、Python 解释器和其他 Python 包的来源及许可请分别查阅其随附说明。外置独立组件按各自的许可和版本管理。
- Runtime-Sources.sha256.tsv 列出文件名、字节数、SHA-256 和来源地址。解压后可直接核对清单，或在附件目录中用独立 Python 3.9 及以上运行以下命令。第一条只作离线验证，第二条仅在主动指定目标目录后从上游取得缺少的文件。已存在的不同内容不会被覆盖。

```text
python get_runtime_sources.py
python get_runtime_sources.py --fetch upstream-copy
```

## 构建与兼容替换

以下为构建参考，具体选项见各源码包中的说明。归档对应组件版本，未承诺可重现上游预编译文件的每一个字节或签名。请保留原作者的许可证与第三方声明。

1. 采用 x64 MSVC 开发环境和 CMake、Ninja。在独立源码目录中按 [Qt 6.7 源码构建说明](https://doc.qt.io/qt-6.7/build-sources.html) 构建共享库。先构建 qtbase，再以其 `qt-configure-module` 配置其余模块。Qt Quick 需 Qt Shader Tools；Qt PDF 的额外要求见 [Qt WebEngine 构建说明](https://doc.qt.io/qt-6.7/qtwebengine-platform-notes.html)。仅用于 PDF 时可单独构建 Qt PDF。Qt 库、QML 插件和各平台插件应使用一致的 Qt 版本、架构和构建配置。
2. 以同版 Qt 和 CPython 3.11 x64 开发环境，按 pyside-setup 随附说明构建 PySide6、Shiboken6。保留与已部署 Python 绑定和插件匹配的 ABI，不混用 Debug 和 Release 构建。
3. 两套动态 FFmpeg 7.0.2 的 libavutil 记录以下配置。运行 configure 前准备好 MSVC x64 工具及 FFmpeg 所需 shell、汇编器和 make。需使用动态链接版本，API 主版本应与现有 DLL 对应。

```text
./configure --prefix=installed --disable-programs --disable-doc --disable-debug --enable-network --disable-lzma --enable-pic --disable-vulkan --disable-v4l2-m2m --disable-decoder=truemotion1 --toolchain=msvc --enable-shared --disable-static
make
make install
```

4. 如需测试用户自行修改的库，先退出程序及其服务。在单独的可写安装副本中，定位活动版本的 `runtime`。保留原库以便恢复。界面加载运行根目录的 Qt DLL、插件和 QML，以及对应的 FFmpeg 动态库。服务侧使用 `python/Lib/site-packages/PySide6` 和 `python/Lib/site-packages/shiboken6` 中的库与插件。替换目标实例的兼容文件，保持目录结构和库名；无需修改 Windows 系统目录或扩展全局 PATH。
5. 动态 FFmpeg 的关联库为 avcodec-61、avformat-61、avutil-59、swresample-5 和 swscale-8。请在对应位置放置成套兼容版本。重新启动同一版本后，可用独立测试数据检查界面、音频读取和服务连接。如出现兼容问题，关闭测试副本，恢复原库。升级到新版本时以新版本的文件清单与许可为准。

本说明不限制适用开源许可赋予的运行、修改、重新链接、调试和再分发权利。具体条款以所附许可原文为准。
