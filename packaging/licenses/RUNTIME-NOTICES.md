# Vocalis Studio · Windows x64 运行库许可与源码位置

以下路径从 runtime 起算。第三方代码、库、工具和字体依各自条款提供。本体的授权不替代第三方许可。另行安装的功能组件与用户自行配置的外部工具不在本清单中。

- 查看文件版本和 Python 包清单，请打开 licenses/Runtime-Inventory.txt。
- 查看 Qt 所用第三方库、版权和对应声明，请打开 licenses/Qt-6.7.3-ATTRIBUTIONS.txt。
- 同一下载页提供 Vocalis-Studio-ver-1-runtime-sources.zip，含 Qt、Python 绑定和多媒体动态库的源码。版本、获取地址及摘要见 Runtime-Sources.md、Runtime-Sources.sha256.tsv。
- 使用自行修改的兼容动态库时，请在独立测试目录保留完整运行时的目录结构，关闭应用后替换所需的 DLL，再从同版入口打开。请备份自己的修改，程序升级只接受受管目录，遇到冲突可另选空目录安装。

## Qt 6.7.3 及 Python 绑定

Qt 由 The Qt Company Ltd. 及其他贡献者开发。前端使用动态 Qt 6.7.3 运行库，包括 Qt Core、Gui、Network、OpenGL、QML、Quick、Controls、Dialogs、SVG、Multimedia 和相应插件。Python 运行区另带 PySide6、Shiboken6 6.7.3 及 Qt 库，含 Widgets、Pdf 和图像格式插件。请保留 licenses/Qt-6.7.3-LGPL-3.0-only.txt、licenses/Qt-6.7.3-GPL-3.0-only.txt 和上游各模块与第三方许可。

- [Qt 6.7.3 源码归档](https://download.qt.io/archive/qt/6.7/6.7.3/single/qt-everywhere-src-6.7.3.tar.xz) 和 [分模块源码](https://download.qt.io/archive/qt/6.7/6.7.3/submodules/)。按模块可查 qtbase、qtdeclarative、qtsvg、qtmultimedia、qtimageformats、qtwebengine 中的 Qt PDF 等。
- [PySide6 和 Shiboken6 源码](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.7.3-src/pyside-setup-everywhere-src-6.7.3.tar.xz)。
- Qt PDF 所用 Chromium 118.0.5993.220、PDFium 及相关项目的声明见 licenses/Chromium-118.0.5993.220-LICENSE.txt 和 licenses/QtPdf-6.7.3-*。可查 [Qt WebEngine 6.7.3 对应的 Chromium 子模块](https://github.com/qt/qtwebengine-chromium/tree/45bdfbd7721749beea9abd18467465e4c9026559/chromium)。
- PySide6 的 opengl32sw.dll 包含 Mesa 11.2.2 与 LLVM 3.6.2 版本标记。声明见 licenses/Mesa-11.2.2-license.txt 与 licenses/LLVM-3.6.2-LICENSE.txt。参见 [Mesa 11.2.2](https://gitlab.freedesktop.org/mesa/mesa/-/tree/mesa-11.2.2)、[LLVM 3.6.2](https://releases.llvm.org/3.6.2/) 和 [Qt 预编译软件 OpenGL 文件](https://download.qt.io/development_releases/prebuilt/llvmpipe/windows/)。

This software is based in part on the work of the Independent JPEG Group.

## FFmpeg 动态库 7.0.2

本软件使用 FFmpeg 项目开发的库。这些动态库标明 LGPL 2.1 或后续版本。见 licenses/FFmpeg-7.0.2-COPYING.LGPLv2.1.txt 和 licenses/FFmpeg-7.0.2-LICENSE.md。[FFmpeg 7.0.2 上游源码](https://ffmpeg.org/releases/ffmpeg-7.0.2.tar.xz) 可从 [官方归档](https://ffmpeg.org/releases/) 获取。

runtime 根目录和 python/Lib/site-packages/PySide6 各带一套 avcodec-61、avformat-61、avutil-59、swresample-5、swscale-8。两套 avutil-59.dll 均记录以下配置。

```
--prefix=installed --disable-programs --disable-doc --disable-debug --enable-network --disable-lzma --enable-pic --disable-vulkan --disable-v4l2-m2m --disable-decoder=truemotion1 --toolchain=msvc --enable-shared --disable-static
```

## FFmpeg 命令行 9.0.2

导出与音频处理通过独立进程 ffmpeg.exe 和 ffprobe.exe 调用 FFmpeg 9.0.2。对应 [FFmpeg 9.0.2 源码](https://github.com/FFmpeg/FFmpeg/commit/946fcce07b6dcd0331c8cc609192aeff5e1924f8) 随附在 licenses/FFmpeg-946fcce07b.tar.gz。其他依赖源码、适用于本次编译的配置及构建文件在 licenses/ffmpeg-build/。请同时保留 tool/ffmpeg 下的 LICENSE.txt、README.txt 和 component_manifest.json。这组文件与 Qt 播放用的 FFmpeg 7.0.2 动态库有不同的构建和许可。

## Python 3.11.5 和依赖

Python 声明及所附运行库许可见 python/LICENSE.txt。解释器版本、来源和包版本见 python-runtime.json。详见 [Python 3.11.5 发行页](https://www.python.org/downloads/release/python-3115/) 及 [源码](https://www.python.org/ftp/python/3.11.5/Python-3.11.5.tar.xz)。

- OpenSSL 3.0.9 的原文见 licenses/OpenSSL-3.0.9-LICENSE.txt，[上游源码](https://github.com/openssl/openssl/tree/openssl-3.0.9)。SQLite 3.42.0 见 [官方版本记录](https://www.sqlite.org/releaselog/3_42_0.html)。
- TensorBoard 数据读取相关包、NumPy、Pillow、Protobuf 等许可保留在 python/Lib/site-packages 对应版本的 dist-info 目录。tensorboard-data-server 0.7.2 的 METADATA 指明 Apache 2.0，许可原文见 licenses/Apache-2.0.txt。其他包请按 Runtime-Inventory.txt 所列位置查阅各自原始许可和来源。
- Windows 10/11 x64 提供系统 Direct3D 支持。另需 Microsoft Visual C++ v14 x64 运行库。两者均未打入本版程序。请从[微软官方下载](https://aka.ms/vc14/vc_redist.x64.exe)获取最新版运行库。

## 字体

Vocalis Digit Sans 所用 M+ FONTS 与 Cascadia Mono 的 SIL Open Font License 1.1 及版权声明分别见 voicepack_ui/assets/fonts/digits/LICENSE.txt 和 voicepack_ui/assets/fonts/cascadia/LICENSE.txt。

