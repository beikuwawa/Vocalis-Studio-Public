"""Windows desktop entry point.

唯一主入口是 C++/QML 前端（`vocalis_frontend.exe`，与工具窗共用同一服务）。
2026-11-04 起**界面不再调用** `--tool` / `--migrate`：六个工具（视频裁剪 / 音频
工具台 / 手动调整 / 工具包管理 / 组件安装器 / 迁移项目）全部内嵌进主窗口的工具台页，
`ShellController::openTool` 只切页选签，不起新进程/新窗口。这两个分支保留为 CLI
兼容入口（脚本、诊断与回滚时仍可单独打开 Widgets 窗口），QML/控制器不得再调用。
PySide6 Widgets 主程序（首页/工作台壳）已随 new-ui 分支移除。
"""

import ctypes
import os
import subprocess
import sys
from pathlib import Path


def _repo_root() -> Path:
    return Path(__file__).resolve().parent


def _python_executable(*, windowed: bool = False) -> Path:
    name = "pythonw.exe" if windowed else "python.exe"
    portable = _repo_root() / "runtime" / "python" / name
    if portable.is_file():
        return portable
    return _repo_root() / ".venv" / "Scripts" / name


def _qml_executable():
    """Use the executable built for this installation."""
    path = _repo_root() / "bin" / "vocalis_frontend.exe"
    return path if path.is_file() else None


def _activate_process_window(pid: int) -> bool:
    """第二个实例启动时，把已有 QML 主窗口提到前台。"""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        handles = []

        def callback(hwnd, _lparam):
            owner = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value == pid and user32.IsWindowVisible(hwnd):
                handles.append(hwnd)
            return True

        proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)(callback)
        user32.EnumWindows(proc, 0)
        if not handles:
            return False
        hwnd = handles[0]
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        user32.SetForegroundWindow.restype = ctypes.c_bool
        return bool(user32.SetForegroundWindow(hwnd))
    except (AttributeError, OSError, ValueError):
        return False


def _run_qml(frontend: Path, forwarded: list[str]):
    """启动 QML 主程序并持有单实例门；返回退出码，无法启动时返回 None。"""
    from PySide6.QtCore import QCoreApplication, QTimer

    from voicepack_backend.single_instance import GUI_SERVER_NAME, acquire

    app = QCoreApplication(sys.argv[:1])
    gate = acquire(GUI_SERVER_NAME)
    if gate is None:
        return 0  # 已有主实例，第二个进程只负责前置窗口后退出。

    python = _python_executable()
    args = [str(frontend), "--repo-root", str(_repo_root()), "--python", str(python)]
    args.extend(forwarded)
    from voicepack_backend.application_paths import get_app_paths

    try:
        # TEMP/Qt 缓存/设置目录都在程序旁 user_data；子进程不落系统盘 AppData。
        child_env = get_app_paths().child_environment()
        child_env["VOCALIS_TEST_BUILD"] = "106"  # Local frontend build, independent of portable payloads.
        # Source installations share the matching Qt SDK with the build.
        # A standalone deployment instead loads its DLLs and plugins beside the EXE.
        qt = _repo_root() / "tool" / "qt" / "6.7.3" / "msvc2019_64"
        if not (frontend.parent / "Qt6Core.dll").is_file() and (qt / "bin/Qt6Core.dll").is_file():
            child_env["PATH"] = str(qt / "bin") + os.pathsep + child_env.get("PATH", "")
            child_env["QT_PLUGIN_PATH"] = str(qt / "plugins")
            child_env["QML_IMPORT_PATH"] = str(qt / "qml")
    except OSError as exc:
        gate.close()
        print(str(exc), file=sys.stderr)
        return None
    try:
        child = subprocess.Popen(args, cwd=str(_repo_root()), env=child_env)
    except OSError as exc:
        gate.close()
        print(str(exc), file=sys.stderr)
        return None

    gate.second_launch.connect(lambda: _activate_process_window(child.pid))
    # QCoreApplication 事件循环同时承载单实例 socket 与子进程轮询。
    timer = QTimer()
    timer.setInterval(200)
    timer.timeout.connect(lambda: app.quit() if child.poll() is not None else None)
    timer.start()
    app.exec()
    timer.stop()
    try:
        code = child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        code = 0
    gate.close()
    return code


def _migration_root(path: str) -> Path:
    target = Path(path).resolve()
    if target.is_file():
        return target.parent.parent if target.parent.name.casefold() == "info" else target.parent
    return target


def _run_migration(path: str) -> int:
    from voicepack_backend.application_paths import ApplicationDataError, get_app_paths

    try:
        get_app_paths().configure_current_process()
    except ApplicationDataError as exc:
        print("程序数据目录不可写：%s" % exc, file=sys.stderr)
        return 1
    from PySide6.QtWidgets import QApplication

    from voicepack_backend.single_instance import acquire

    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    gate = acquire("voicewt-migrate")
    if gate is None:
        return 0
    from voicepack_ui.project_migration_dialog import ProjectMigrationDialog

    dialog = ProjectMigrationDialog(_migration_root(path))
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    code = dialog.exec()
    gate.close()
    return code


def _parse_args():
    migrate = ""
    tool = ""
    project = ""
    forwarded: list[str] = []
    args = sys.argv[1:]
    index = 0
    while index < len(args):
        value = args[index]
        if value == "--app":
            pass  # start.bat 的兼容参数；主程序已由本文件启动。
        elif value == "--migrate":
            if index + 1 >= len(args):
                return None, "", "", []
            migrate = args[index + 1]
            index += 1
        elif value == "--tool":
            if index + 1 >= len(args):
                return None, "", "", []
            tool = args[index + 1]
            index += 1
        elif value == "--project":
            if index + 1 >= len(args):
                return None, "", "", []
            project = args[index + 1]
            index += 1
        else:
            forwarded.append(value)
        index += 1
    return migrate, tool, project, forwarded


def _prepare_widgets_app(app) -> None:
    """Widgets 工具窗/回退主程序共用外观与语言初始化。"""
    from PySide6.QtCore import QStandardPaths
    from PySide6.QtGui import QFont, QFontDatabase

    from voicepack_backend.application_paths import get_app_paths
    from voicepack_backend.app_settings import AppSettingsStore
    from voicepack_backend.ui_i18n import install_ui_language

    get_app_paths().configure_current_process()
    language = "zh_CN"
    try:
        preferences = AppSettingsStore(
            get_app_paths().data_dir,
            legacy_directory=QStandardPaths.writableLocation(
                QStandardPaths.StandardLocation.AppDataLocation)).load()
        language = preferences.get("ui_language", "zh_CN")
        install_ui_language(app, language)
    except (OSError, ValueError):
        install_ui_language(app, language)
    app.setStyle("Fusion")
    font_path = Path("C:/Windows/Fonts/msyh.ttc")
    if font_path.exists():
        QFontDatabase.addApplicationFont(str(font_path))
    font = QFont("Microsoft YaHei UI", 10)
    if language == "ja":
        font.setFamilies(["Yu Gothic UI", "Meiryo", "Microsoft YaHei UI"])
    app.setFont(font)
    from voicepack_ui import theme

    theme.install(app)
    app.setFont(theme.ui_font(app.font()))


def _run_tool(name: str, project: str) -> int:
    """打开现有 Widgets 工具窗（不重写第二套裁切/导出/组件/音频工具）。"""
    from voicepack_backend.application_paths import ApplicationDataError, get_app_paths

    try:
        get_app_paths().configure_current_process()
    except ApplicationDataError as exc:
        print("程序数据目录不可写：%s" % exc, file=sys.stderr)
        return 1
    from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox

    app = QApplication(sys.argv[:1])
    try:
        _prepare_widgets_app(app)
    except Exception as exc:  # noqa: BLE001 - 工具窗启动失败要落字，不静默
        QMessageBox.critical(None, "工具无法启动", str(exc))
        return 1

    window = None
    if name == "clip":
        from voicepack_ui.clip_tool_page import ClipToolPage

        window = QMainWindow()
        window.setWindowTitle("视频裁剪 · Vocalis Studio")
        window.resize(1280, 860)
        window.setCentralWidget(ClipToolPage())
        window.show()
    elif name == "audio":
        from voicepack_backend.gsv_task_manager import get_task_manager
        from voicepack_backend.project_store import ProjectStore
        from voicepack_ui.tools_window import ToolsProjectWindow

        window = ToolsProjectWindow(ProjectStore(), get_task_manager())
        window.show()
        if project:
            window.open_project(Path(project))
    elif name == "export":
        if not project:
            QMessageBox.information(None, "手动调整",
                                    "请先从主界面打开一个项目，再进入手动调整。")
            return 0
        try:
            from voicepack_backend.audio_export import read_manual_failures
            from voicepack_ui.manual_export_dialog import ManualExportDialog
            from voicepack_backend.project_store import ProjectStore

            config = ProjectStore().load_project(Path(project))
            entries = [entry for entry in read_manual_failures(project)
                       if entry.get("project_id") == config["project_id"]]
        except (OSError, ValueError) as exc:
            QMessageBox.warning(None, "无法读取导出失败项", str(exc))
            return 1
        if not entries:
            QMessageBox.information(None, "手动调整",
                                    "当前项目没有待手动处理的导出失败项。")
            return 0
        window = ManualExportDialog(project_path=project,
                                    project_id=config["project_id"],
                                    failures=entries)
        window.show()
    else:
        print("unknown --tool: %s (clip|audio|export)" % name, file=sys.stderr)
        return 2
    return app.exec()


def main() -> int:
    migrate, tool, project, forwarded = _parse_args()
    if migrate is None:
        print("--migrate/--tool requires a value", file=sys.stderr)
        return 2
    if migrate:
        return _run_migration(migrate)
    if tool == "packages":
        print("请在组件管理中选择‘使用本地 GPT-SoVITS’。", file=sys.stderr)
        return 2
    if tool:
        return _run_tool(tool, project)
    frontend = _qml_executable()
    if frontend is None:
        print("vocalis_frontend.exe 未构建：先构建 frontend_cpp"
              "，目标为 bin/vocalis_frontend.exe。"
              "构建方式见 README。", file=sys.stderr)
        return 1
    code = _run_qml(frontend, forwarded)
    if code is not None:
        return code
    print("vocalis_frontend.exe 未能启动", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
