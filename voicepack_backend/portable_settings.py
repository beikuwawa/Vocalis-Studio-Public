"""应用偏好设置：只用程序旁 ``user_data/vocalis-settings.ini``，绝不碰注册表。

Widgets 与 C++/QML 共用同一文件与同一组键（``ui/theme_name``、``appearance/*``、
``clip_tool/library_root``）。测试或便携运行可用 ``VOCALIS_SETTINGS_DIR`` 把目录
整体换到工作区内的临时位置；生产默认是 ``application_paths`` 解析出的程序旁
``user_data``，不回退系统盘 AppData。
"""
from __future__ import annotations

import os
from pathlib import Path

SETTINGS_NAME = "vocalis-settings.ini"


def settings_directory() -> Path:
    override = os.environ.get("VOCALIS_SETTINGS_DIR", "").strip()
    if override:
        return Path(override)
    from .application_paths import get_app_paths
    return get_app_paths().data_dir


def settings_path() -> Path:
    return settings_directory() / SETTINGS_NAME


def make_qsettings():
    """Explicit INI QSettings; never QSettings(org, app) (Windows registry)."""
    from PySide6.QtCore import QSettings

    directory = settings_directory()
    directory.mkdir(parents=True, exist_ok=True)
    return QSettings(str(directory / SETTINGS_NAME), QSettings.Format.IniFormat)
