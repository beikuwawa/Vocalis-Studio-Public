"""动画偏好的读取与统一动效门（A4）。

`animations_enabled()` 只读 Windows 的"客户端区域动画"设置，不改它；
`allow(kind)` 是屏上动效的中央门，动效时长档位见 `voicepack_ui.theme.MOTION`。
"""

import ctypes
import os
import sys


SPI_GETCLIENTAREAANIMATION = 0x1042

# 新代码只写 VOCALIS_UI_MOTION。旧的两个名字（VOCALIS_THEME_FADE / VOCALIS_UI_FADE）
# 是历史截图/录屏脚本用过的关闭开关，各留一版兼容读：任何一个为 "0" 都视为关全部动效。
MOTION_ENV = "VOCALIS_UI_MOTION"
LEGACY_MOTION_ENVS = ("VOCALIS_THEME_FADE", "VOCALIS_UI_FADE")


def animations_enabled() -> bool:
    """Return whether to animate; use normal motion if the query is unavailable."""
    if sys.platform != "win32":
        return True

    try:
        result = ctypes.c_int()
        query = ctypes.windll.user32.SystemParametersInfoW
        query.argtypes = (ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint)
        query.restype = ctypes.c_int
        if query(SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(result), 0):
            return bool(result.value)
    except (AttributeError, OSError):
        pass
    return True


def _environment_allows() -> bool:
    for name in (MOTION_ENV,) + LEGACY_MOTION_ENVS:
        if os.environ.get(name, "1").strip() == "0":
            return False
    return animations_enabled()


def allow(kind: str) -> bool:
    """动效中央门：要不要播由这里统一判，时长另取 `theme.MOTION`。

    三件事：系统"减少动画"（`animations_enabled`）、测试进程（`unittest` 已导入即
    视为测试，省掉离屏时序不确定性）、环境变量开关。写错档位名当场抛错，
    与设计令牌的口径一致。
    """
    from voicepack_ui.theme import MOTION

    if kind not in MOTION:
        raise ValueError("未知动效档位：%r（可用：%s）" % (kind, "、".join(sorted(MOTION))))
    if "unittest" in sys.modules:
        return False
    return _environment_allows()
