"""Deploy the Qt/MSVC runtime beside vocalis_frontend.exe.

`main.py` starts the QML frontend directly, so the exe must be runnable without
Qt or Visual Studio on PATH. Run this after building the frontend whenever the
Qt dependency set changes.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def find_frontend() -> Path:
    path = ROOT / "bin" / "vocalis_frontend.exe"
    if path.is_file():
        return path
    raise SystemExit("vocalis_frontend.exe not found; build frontend_cpp first.")


def find_windeployqt(frontend: Path) -> Path:
    override = os.environ.get("VOCALIS_WINDEPLOYQT", "").strip()
    if override and Path(override).is_file():
        return Path(override)
    cache = frontend.parent / "CMakeCache.txt"
    if cache.is_file():
        for line in cache.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith(("Qt6_DIR:PATH=", "Qt6_DIR:STRING=")):
                qt_dir = Path(line.split("=", 1)[1])
                prefix = qt_dir.parents[2]  # <prefix>/lib/cmake/Qt6
                candidate = prefix / "bin" / "windeployqt.exe"
                if candidate.is_file():
                    return candidate
    candidate = ROOT / "tool/qt/6.7.3/msvc2019_64/bin/windeployqt.exe"
    if candidate.is_file():
        return candidate
    raise SystemExit("windeployqt.exe not found; set VOCALIS_WINDEPLOYQT.")


def main() -> int:
    frontend = find_frontend()
    windeployqt = find_windeployqt(frontend)
    command = [
        str(windeployqt),
        "--release",
        "--compiler-runtime",
        "--qmldir",
        str(ROOT / "frontend_cpp" / "qml"),
        str(frontend),
    ]
    print(" ".join(command))
    return subprocess.run(command, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
