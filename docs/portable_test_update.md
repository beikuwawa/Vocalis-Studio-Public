# 测试版便携程序更新

## 离线说明

随包说明唯一正文为 docs/Vocalis Studio 使用说明.html，截图嵌入文件。制作 Windows 载荷时放入 runtime，便携启动器构建时核对正文，并在输出目录生成同名附件。每次使用新的输出目录，发布时同时选中 EXE 和该 HTML。更新截图或正文时须重建载荷，不能只改附件。

## 给测试人员

先正常关闭旧版，保留旧 EXE 以便失败时重新启动。把手动取得的新 EXE 放在原来的 `VocalisStudio` 与 `user_data` 两个文件夹旁。可以先保留旧 EXE 的另一个名字。直接双击新版，无需解压、复制项目或更改设置。

从下载目录运行时若未找到受管程序目录，选「否」，把 EXE 放回上述位置。只有确认首次安装到新位置才选「是」。如果只剩原来的 user_data、程序没有可信完成标记、版本不受支持、存在未知文件或文件被占用，启动器将停止。不要删除项目或用户资料来消除错误。

更新时请在程序盘预留至少一份展开后本体的空间。切换只更换程序目录内的完成标记。旧程序文件和未提交的暂存目录保留在原位置，当前没有自动清理。新版启动器拒绝用较低编号覆盖较高版本。保留的旧程序用于更新失败后继续工作，不能据此保证新项目可用旧版打开。

## 给维护者

- [通知清单维护](test_updates/README.md)独立于更新流程。仅测试通道。默认没有线上地址，通知不传输 EXE、启动器或用户配置。
- 继续使用原有 Windows 原生便携 ZIP 格式，根下只放 `VocalisStudio/runtime/` 的程序文件。启动器使用系统 .NET Framework 和 x64 csc，编译同目录 Launcher.cs 与 Updates.cs。
- 在现有 `build_portable_exe.py` 参数上明确指定递增的 `--build-number`。保留字符串 `--build-id` 作为诊断身份。可传 `--icon`。把每版输出的 `*-build/managed.json` 存入内部构建记录。此记录来自发布 ZIP 的路径与尺寸及原构建身份，不含本地用户数据。
- 每个支持的来源版本提供一次 `--upgrade-from 已验证旧版的managed.json`。历史未带数字号的包可用 `--legacy-build 旧版identity.json 旧版原始ZIP`，由打包机校验匹配。禁止从某位用户当前程序目录或未核实的网络文件生成信任清单。未列出的旧构建不允许自动切换。
- 将可信来源的新启动器视为根信任。运行时一边解包一边核对其内嵌 ZIP 的 SHA-256、字节数和路径。摘要用于损坏检测，不能代替对启动器本身的签名或来源确认。
- 一次更新只核对旧版受管 runtime 的文件名、尺寸和占用，未知目录不深入。旧包仍支持直接放在根下的 runtime。新版本写在程序目录下的随机版本子目录内，子目录中仍叫 runtime。成功时用 Windows File.Replace 原子提交完成标记，不挪旧目录。不把标记当成用户可填的任意路径。首次初始化用 File.Move。前端进程未能创建时尝试回退，已开始运行后的应用错误不自动降级。
- `--prepare-only` 用于无人值守的显式准备和测试，不打开程序、不创建用户数据。正常启动后，日志和项目仍按应用原本的 user_data 规则使用。测试中若要证明切换没有改动资料，请在程序首次打开前完成比较。

## 本地入口和回归

源码入口 main.py 的构建号独立维护，只有对应的本地前端重新编译并验证后才更新。日常入口只显示通知，通知地址未配置时不发请求。便携包从其内置构建记录读取版本。不要把便携 EXE 放到 bin 目录充当前端。

Windows 便携程序切换用例执行 `.venv\Scripts\python.exe -B -m unittest discover -s tests -p test_portable_updates.py -v`。通知用例在 x64 MSVC 开发环境中使用同一命令，将文件名换为 `test_update_notice.py`。后者使用本机 Qt SDK 和 OpenSSL，在临时目录生成回环证书，系统证书库保持原样。

## ver 1 测试发行包

用 Qt 6.7.3 和 MSVC x64 编译 Release，将 CMAKE_PROJECT_INCLUDE 指到仓库根目录下的 packaging/portable.cmake。它只对测试发行前端设置图标、版本和三个暂停入口。常规开发构建不带该参数。程序依赖 Windows 10/11 x64 及微软 VC++ v14 x64 运行库，压缩包排除重复的微软 DLL。

按 [FFmpeg 构建说明](../packaging/ffmpeg-build/BUILD.md) 准备 FFmpeg 9.0.2 和 zlib 1.4。传给 build_windows_zip.py 的 --credits 目录包含以下材料，路径相对该目录。

- app/ 保留 Qt 许可、Chromium 声明。
- sources/FFmpeg-946fcce07b.tar.gz 保留对应的 FFmpeg 源码归档。
- licenses/ffmpeg-build/ 包含 zlib-1.4.tar.gz、zlib-LICENSE.txt、COPYING.LGPLv2.1 和 FFmpeg-LICENSE.md。重建脚本从本仓库 packaging/ffmpeg-build/ 取得。
- tool/ffmpeg/ 放本次编译的 ffmpeg.exe、ffprobe.exe、LICENSE.txt、README.txt 和 component_manifest.json。清单记录工具版本、构建参数、两个源包以及四个文件的 SHA-256。构建机旧安装器下载的工具不作为发行输入。

打包后核对离线许可、程序启动和音频处理。发布时在同一版本并列提供 Windows EXE、Vocalis Studio 使用说明.html、该提交的完整本体源码和 Vocalis-Studio-ver-1-runtime-sources.zip，后者的来源和校验清单见 [Runtime-Sources.md](../packaging/licenses/Runtime-Sources.md)。不可混用另一版二进制的材料。保留源码附件与测试包相同的访问范围和可用期限。
