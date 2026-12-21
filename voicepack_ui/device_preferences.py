"""Project-speaker device preference shared by training and synthesis views.

存储与归一化逻辑已下沉到 voicepack_backend.device_preferences（M2 第二步：
服务进程禁 QtWidgets，见 docs/frontend_m2_training.md §2）。本模块只保留
QApplication 信号中枢，并重导出后端符号维持既有 import 路径兼容。
"""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from voicepack_backend.device_preferences import (  # noqa: F401  (re-export)
    DEFAULT_SELECTION,
    GPU_FIELDS,
    DevicePreferencesStore,
    legacy_device_candidates,
    migration_state,
    normalize_selection,
)


class DevicePreferenceHub(QObject):
    changed = Signal(str, str, object, int)


def preference_hub():
    app = QApplication.instance()
    if app is None:
        raise RuntimeError('设备偏好需要QApplication。')
    hub = getattr(app, "_voicewt_device_preference_hub", None)
    if hub is None:
        hub = DevicePreferenceHub(app)
        app._voicewt_device_preference_hub = hub
    return hub
