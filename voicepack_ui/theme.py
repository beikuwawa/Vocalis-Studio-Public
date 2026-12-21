"""主题引擎：角色契约 + 多主题表（浅色基线 / Tokyo Night / 可选皮肤）。

为什么是这个结构
----------------
这个仓库的界面颜色是**硬编码**的：页面里是浅色字面量 QSS 与自绘 ``QColor``。把每个字面量
逐个换成 token 是高风险大改，而且浅色模式已经是既定外观（白底 + 橙 #E77926），改一个字
都算回归。

所以这里做的是**角色映射层 + 主题表**，不是把色值搬走：

* 浅色字面量先经 ``HEX_ROLES`` / 色调分类器归到**角色**（bg / surface / text / accent…），
  再由当前主题表决定「角色 → 取值」。即 ``color(浅色值) = 当前主题[角色(浅色值)]``。
* ``apply_style(widget, 原始QSS)`` —— 调用点只把 ``setStyleSheet`` 换成它：
  ``vocalis-light``（经典浅色基线）原样应用、逐字节不变；其他主题按角色重映射。
* ``color(原始色值)`` —— 自绘控件（波形、卡片、QPalette）用；基线主题原样返回。
* 换肤时按注册表重新应用，所以不需要重启，也不需要重建窗口。
* 原生标题栏用 DWM 属性 20 变暗（那三个按钮由系统绘制，只能这样跟随主题）。

主题分三类：
* ``vocalis-light``：经典浅色基线，字面量直通（回归红线：逐字节不变）；
* ``tokyo-night``：原 ``DARK`` 表，逐值不变（现有深色用户零感知）；
* 其余皮肤：``voicepack_ui/themes/*.json``，palette 经显式映射表落进同一套角色键，
  ``type.family`` 解析成该主题的 UI 字体首族链（内置两主题锁默认 UI 链，零感知）。
JSON 里的 space/type 字号字重/glass 等其余维度登记为后续批次（见 docs/ui_theme.md）。

深色取值来自 Tokyo Night Storm（folke/tokyonight.nvim），强调色按本项目的橙色品牌取
``peach #ff9e64``：它在 ``bg #24283b`` 上对比度 **7.16**，比浅色主题里橙 on 白（2.93）反而更好；
作为按钮底色时配深色文字（``on_accent #161821``，对比 **8.70**），而不是白字。
"""
from __future__ import annotations

import os
import random
import re
import sys
import weakref
from dataclasses import dataclass
from pathlib import Path
from string import Template
from types import MethodType

from PySide6.QtCore import (QEvent, QObject, QPointF, Qt, QTimer)
from PySide6.QtGui import (QBrush, QColor, QFont, QFontDatabase, QFontInfo, QImage,
                           QPainter, QPalette, QRadialGradient)
from PySide6.QtWidgets import QApplication, QWidget
from shiboken6 import isValid

from voicepack_ui import qttheme

# 主题名 = 持久化值。vocalis-light 是经典浅色基线（字面量直通、逐字节不变），
# tokyo-night 是既有 DARK 表；两者之外的皮肤全部来自 voicepack_ui/themes/*.json。
MODE_LIGHT = "vocalis-light"
MODE_DARK = "tokyo-night"
DEFAULT_MODE = MODE_LIGHT
MODE_SETTING = "ui/theme_name"          # 新键：写回只用它
LEGACY_MODE_SETTING = "ui/theme_mode"   # 旧键：只读迁移，不再写

# 用户可选列表（首发 5 个）。其余 10 个 JSON 随包入库但对比度未逐个验证，后续批次再放开。
SELECTABLE_THEMES = ("vocalis-light", "tokyo-night", "trainflow-light", "neon-noir", "editorial-light")
# 旧 ui/theme_mode 的取值 → 新主题名。
LEGACY_MODES = {"light": MODE_LIGHT, "dark": MODE_DARK}
# 直通主题：QSS / 自绘色值不做任何角色重映射（浅色基线铁律）。
IDENTITY_THEMES = frozenset({MODE_LIGHT})

# --- 设计令牌：间距 / 圆角 / 字号 ---------------------------------------------
# 界面里的这些数字原先散落在各文件的 QSS 字面量里，同一层含义在不同页面取到不同的值
# （12/14/16 混用）。这里把 §设计规范 固化成唯一来源：写样式时引用令牌，而不是再手写数字。
# 只新增，不改任何现有外观——现有页面的字面量由后续任务逐批改过来。
SPACE = {
    "xs": 4,    # 图标与文字、chip 内部
    "s": 8,     # 同一组控件之间
    "m": 12,    # 组内行距、按钮行间距
    "l": 16,    # 卡片内边距、组间默认
    "xl": 24,   # 区块之间（标题与内容）
    "xxl": 32,  # 页面级分区、窗口留白
}
RADIUS = {
    "chip": 8,      # 标签、菜单项、小图标按钮
    "control": 10,  # 按钮、输入框、下拉
    "row": 12,      # 列表行、Tab 胶囊、次级面板
    "panel": 14,    # 分组面板、Tab 外框
    "card": 18,     # 卡片、大容器
}
TYPE = {
    "meta": 11,     # 辅助/状态
    "caption": 12,  # 说明、次要
    "body": 14,     # 正文、按钮
    "section": 16,  # 区块标题
    "page": 20,     # 页面标题
    "display": 28,  # 仪表盘大标题
}
# 字号阶梯是固定的：出现 13/15/17/19 说明绕过了令牌。阶梯值与参考实现
# D:/MyPython/web test/vocalis-trainflow-handoff 的 type.sizes 一致（2026-11-01 拍板）。
TYPE_WEIGHT = {
    "meta": 400, "caption": 400, "body": 400,
    "section": 600, "page": 700, "display": 700,
}
LINE_HEIGHT = {"heading": 1.25, "body": 1.45}

# --- 字体族与字距令牌（§8.1 / §8.8-2） ------------------------------------------
# 等宽族给"要逐字符对齐或一眼读出边界"的内容：时间码、任务 ID、路径、进度百分数、
# 日志。回退链按"装了就用、没装就退"排，任何一环缺失都不该改变版式语义。
FONT_MONO = ("Cascadia Mono", "Consolas", "Courier New")
FONT_MONO_FAMILY = ", ".join("'%s'" % name for name in FONT_MONO)


def qss_mono_family() -> str:
    """QSS 只接受**单个** font-family；返回本机可用的第一个等宽族。

    逗号列表会被 Qt 当成一个不存在的族名，静默回退到默认字体（中文可能是宋体）。
    富文本/HTML 仍可用 ``FONT_MONO_FAMILY`` 的逗号链（CSS 支持回退）。
    """
    families = set(QFontDatabase.families())
    for name in FONT_MONO:
        if name in families:
            return name
    return FONT_MONO[0]


def qss_mono_family_safe() -> str:
    """模块导入期（尚无 QApplication）调用：不碰 QFontDatabase，返回首选族。"""
    if QApplication.instance() is None:
        return FONT_MONO[0]
    return qss_mono_family()


# --- 嵌入字体（随应用分发的第三方字体） ------------------------------------------
# assets/fonts 下的 .ttf/.otf 在启动时经 addApplicationFont 注册进 QFontDatabase，
# 之后 qss_mono_family()/字体链按「装了就用」正常解析到它们。解决两类问题：目标机缺
# 字体（Cascadia Mono 是 Win11 才自带，Win10 会退到 Consolas）与跨机渲染不一致。
# 只加载不修改；协议文本必须与字体同目录（OFL 合规要求）。检索调研与嵌入红线见
# docs/ui_fonts.md——微软雅黑/Segoe UI/Consolas/Yu Gothic 是 Windows 随附授权，
# 使用系统副本合法，随本应用打包分发不合法，永远不进这个目录。
EMBEDDED_FONTS_DIR = Path(__file__).parent / "assets" / "fonts"
_EMBEDDED_FONTS_LOADED = False


def load_embedded_fonts() -> list:
    """注册 ``assets/fonts`` 下的嵌入字体；幂等，返回首次注册到的族名清单。

    无 QApplication 时不消费加载标记（下次调用重试）；单个文件失败不挡其余字体。
    """
    global _EMBEDDED_FONTS_LOADED
    if _EMBEDDED_FONTS_LOADED or QApplication.instance() is None:
        return []
    try:
        candidates = sorted(EMBEDDED_FONTS_DIR.rglob("*"))
    except OSError:
        return []
    _EMBEDDED_FONTS_LOADED = True
    registered: list = []
    for path in candidates:
        if path.suffix.lower() not in (".ttf", ".otf"):
            continue
        try:
            font_id = QFontDatabase.addApplicationFont(str(path))
            if font_id >= 0:
                registered.extend(QFontDatabase.applicationFontFamilies(font_id))
        except Exception:  # noqa: BLE001 - 单个字体损坏不该挡住启动
            continue
    return registered
# 字距按参考实现（vocalis-trainflow-handoff type.tracking）逐级给正值：角色映射为
# meta=micro、section=subtitle、page=title；正文最小、辅助字最大、大标题最松。
# QSS 没有 letter-spacing，只能在代码侧设 QFont，所以这里每级只出一个数字。
# （2026-11-01 之前的表是「只给 page/display 负字距」，按用户要求整体对齐参考。）
LETTER_SPACING = {"meta": 0.4, "caption": 0.3, "body": 0.1,
                  "section": 0.2, "page": 0.3, "display": 0.6}


def letter_spacing(level: str) -> float:
    """字阶的字距量（px，正值加宽）。表外的档位返回 0，不抛 KeyError。"""
    return LETTER_SPACING.get(level, 0.0)


def _token(table: dict, name: str, label: str) -> int:
    """取令牌值。写错名字要在开发期就炸，而不是静默变成 0px 的诡异布局。"""
    try:
        return table[name]
    except KeyError:
        raise ValueError("未知 %s 令牌：%r（可用：%s）" % (label, name, "、".join(sorted(table)))) from None


def space(name: str) -> int:
    return _token(SPACE, name, "间距")


def radius(name: str) -> int:
    return _token(RADIUS, name, "圆角")


def font_size(name: str) -> int:
    return _token(TYPE, name, "字号")


def font_weight(name: str) -> int:
    return _token(TYPE_WEIGHT, name, "字重")


# --- 占比令牌（T4-3，handoff §8.2） ----------------------------------------------
# 尺寸不再只有绝对 px 一条路：窗口几何 → 占比系数 s → 令牌值按 round(px*s) 伸缩。
# 存量窗口不一次性迁移，先只作用于新组件（OptionSwitcher）与 T6 起的新页面壳层。
SCALE_BASE_HEIGHT = 800   # 基准窗口高：s=1.0
SCALE_MIN = 0.85
SCALE_MAX = 1.25
HEADER_HEIGHT_MIN = 56
HEADER_HEIGHT_MAX = 72
CONTENT_MAX_WIDTH = 920
CONTENT_WIDTH_RATIO = 0.72
SCALE_DEBOUNCE_MS = 80    # resize 后合并去抖，再重算 s


def scale_for(window_height: int) -> float:
    """占比系数：``clamp(窗口高/800, 0.85, 1.25)``。

    间距/字号/圆角的伸缩一律走 :func:`scaled`，不要在调用点手写 round。
    几何未知（高度 ≤0）时按 1.0 处理——宁可不缩放，不要算出 0 尺寸。
    """
    if window_height <= 0:
        return 1.0
    return max(SCALE_MIN, min(SCALE_MAX, window_height / SCALE_BASE_HEIGHT))


def scaled(px: float, scale: float) -> int:
    """令牌值在占比系数下的输出：``round(px*s)``。取值来源仍须是 SPACE/RADIUS/TYPE。"""
    return int(round(px * scale))


def header_height(window_height: int) -> int:
    """壳层页头高 = 窗口高的 8%，夹在 [56, 72]。"""
    return int(round(max(HEADER_HEIGHT_MIN, min(HEADER_HEIGHT_MAX, window_height * 0.08))))


def content_max_width(window_width: int) -> int:
    """内容区最大宽 = min(920, 窗口宽×72%)。"""
    return min(CONTENT_MAX_WIDTH, int(round(window_width * CONTENT_WIDTH_RATIO)))


class ScaleWatcher(QObject):
    """把窗口 resize 换算成占比系数：80ms 合并去抖（QTimer 单发）后回调一次。

    用法：``watcher = theme.ScaleWatcher(window, callback)``；callback 只在 s
    实际变化时被调（首个已知几何立即报一次，供启动瞬间的动画几何取 s）。
    挂在**窗口**上而不是内容控件——占比的定义源是窗口高。
    """

    def __init__(self, widget: QWidget, callback, parent: QObject | None = None) -> None:
        super().__init__(parent or widget)
        self._widget = widget
        # 观察者挂在窗口上，消费者（页面里的切换器）可能先被销毁；持强引用会让
        # 窗口跨尺寸时回调到已删除的控件。
        self._callback = weakref.WeakMethod(callback) if isinstance(callback, MethodType) else callback
        self._scale: float | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(SCALE_DEBOUNCE_MS)
        self._timer.timeout.connect(self._emit)
        widget.installEventFilter(self)
        self._emit()  # 启动瞬间按当前几何先报一次

    def current(self) -> float:
        return self._scale if self._scale is not None else 1.0

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Resize and watched is self._widget:
            self._timer.start()
        return False

    def _emit(self) -> None:
        callback = self._callback() if isinstance(self._callback, weakref.WeakMethod) else self._callback
        if callback is None:
            return
        scale = scale_for(self._widget.height())
        if scale == self._scale:
            return
        self._scale = scale
        callback(scale)



# --- 动效时长表（A4 唯一来源） --------------------------------------------------
# 屏上动效一律引用本表取时长；要不要播由 voicepack_ui.motion.allow(kind) 统一判
# （系统"减少动画"、测试进程、VOCALIS_UI_MOTION=0，兼容旧名 VOCALIS_THEME_FADE /
# VOCALIS_UI_FADE）。intro 是上限 300：卡片入场原 330ms 超预算，收回 300。
MOTION = {
    "press": 120,    # 按压、行内展开等微动效
    "tooltip": 150,  # 提示浮层
    "page": 170,     # 页面切换、步骤滑移、列表行过渡
    "theme": 190,    # 明暗切换的旧外观淡出
    "intro": 300,    # 入场（上限）
}


# --- 按钮三档与焦点环（A2/A3 公共件） -------------------------------------------
# objectName 一律取这三档；页面侧只 setObjectName，不再自写状态档——QSS 里 ID 选择器
# 压过 `:disabled`，各页各写各的状态档正是「禁用态伪装成可用」的根因。
TIER_PRIMARY = "primary"       # accent 实心，一屏之内一个主操作
TIER_SECONDARY = "secondary"   # 描边控件，最多两个
TIER_GHOST = "ghost"           # 无边框文字按钮
TIER_NAMES = (TIER_PRIMARY, TIER_SECONDARY, TIER_GHOST)

FOCUS_RING = "#E77926"             # 统一焦点环：浅色强调色（深色由角色映射换 accent）
FOCUS_RING_ON_ACCENT = "#9B4B11"   # accent 实心底上的环取同色族深一档，否则环与填充分不开


def focus_ring(tier: str = TIER_SECONDARY) -> tuple[str, int]:
    """统一焦点环。返回 ``(border 声明, padding 补偿)``。

    补偿值 = 焦点环比 1px 静止描边多出的像素；调用方把它从各向 padding 里减掉，
    ``:focus`` 便不改 sizeHint，一排按钮不会因聚焦互相推挤。``tier="primary"``
    给 accent 实心按钮取深一档环色——深色下 `#9B4B11` 钉在 ``on_accent`` 角色，
    落在亮填充上对比 >4:1（旧 accent_text 映射只有 1.05:1，键盘焦点不可见）。
    """
    color = FOCUS_RING_ON_ACCENT if tier == TIER_PRIMARY else FOCUS_RING
    return "border: 2px solid %s" % color, 1


# --- 角色 → 深色取值（Tokyo Night Storm；peach 强调） -------------------------
# 深色统一压到 Tokyo Night "night" 一族（比 Storm 更深），并把表面排成一条**均匀的色阶**：
# 相邻层 L* 差 3~4（肉眼刚好能分出层次，又不会像"不同产品拼一起"）。描边三级同理。
# 层级：bg_deep（窗口底/遮罩）< bg（窗口）< surface_soft（面板底）< surface（卡片）
#       < surface_alt（悬停/次级卡片）< surface_high（控件面）—— 越靠前越往下沉。
DARK = {
    "bg": "#181926",              # 窗口底色
    "bg_deep": "#12131c",         # 窗口底材质/遮罩的更深一档
    "bg_alt": "#12131c",          # 输入框、菜单底（比窗口再深 = 下沉）
    "surface": "#242838",         # 卡片/面板（比窗口亮一档 = 抬升）
    "surface_alt": "#2b3044",     # 悬停/次级卡片
    "surface_soft": "#1e2030",    # 面板内嵌底
    "surface_high": "#333952",    # 控件面（按钮等）
    "border": "#454c72",          # 常规描边（对卡片 1.76）
    "border_soft": "#2e3349",     # 结构分隔（侧栏边、表头线）
    "border_strong": "#5c6490",   # 可交互控件描边（对控件面 1.99）
    "text": "#c0caf5",            # 正文（对窗口 10.8）
    "text_strong": "#dfe4fb",     # 标题/选中
    "text_soft": "#9aa5ce",       # 次要（6.0~7.2）
    "text_dim": "#69719a",        # 占位/弱化（3.1~3.7）
    "text_disabled": "#5a6288",
    # 深色不是浅色的翻版：品牌橙换成 Tokyo Night 的蓝，图标/主按钮/选中态才和整套配色一致。
    # peach 只留给"警告"语义；蓝色对比：accent on 窗口 6.92、按钮上的深字 7.03。
    "accent": "#7aa2f7",
    "accent_hover": "#8fb4ff",
    "accent_pressed": "#5d7fc9",
    "accent_text": "#9ab8ff",
    "accent_tint": "#1c2740",
    "accent_tint_strong": "#24325a",
    "on_accent": "#161821",
    # 暖黄主操作（trainflow 参考包 primary_warm 族，GUIDE §0.2-7/§2.1）。深色不是
    # 浅黄的翻版：压成哑光琥珀，深墨字（on_primary_warm）保持 8:1 以上。
    "primary_warm": "#D9B36C",
    "primary_warm_hover": "#E4C583",
    "primary_warm_pressed": "#C79F56",
    "primary_warm_border": "#B8913F",
    "on_primary_warm": "#161821",
    "danger": "#f7768e",
    "danger_tint": "#3d2a31",
    "success": "#9ece6a",
    "success_tint": "#283531",
    "warning": "#e0af68",
    "warning_tint": "#3a3226",
    "info": "#7dcfff",
    "info_tint": "#1b2b3a",
    "selection": "#3d59a1",
    "overlay": "rgba(10, 11, 18, 165)",
    "shadow": "rgba(0, 0, 0, 150)",
    "scrollbar": "#3a4060",
    "scrollbar_hover": "#4b5278",
    "tooltip_bg": "#12131c",
    "tooltip_text": "#c0caf5",
}

# --- 多主题注册表（JSON palette → 角色） --------------------------------------
# 角色键集合由 DARK 定义（唯一契约）。JSON 的键与角色不是一一对应，所以下面是一张
# **显式映射表**：每个角色列出候选 JSON 键（按顺序取第一个存在的），而不是猜。
# 映射不到的角色沿用同明暗基线的值，并在首次加载时打印缺失清单——开发期可见，不静默。
_ROLE_KEYS = tuple(DARK)

_LIGHT_ROLES = {
    "bg": "#FAF9F6", "bg_deep": "#FAF9F6", "bg_alt": "#FFFFFF",
    "surface": "#FFFFFF", "surface_alt": "#FAFAFA", "surface_soft": "#F5F3F0",
    "surface_high": "#FFFFFF",
    "border": "#EBE7E1", "border_soft": "#F0EBE7", "border_strong": "#D9CFC5",
    "text": "#302C28", "text_strong": "#0C0C0C", "text_soft": "#716B65",
    "text_dim": "#A7A09A", "text_disabled": "#A7A09A",
    "accent": "#E77926", "accent_hover": "#D66C20", "accent_pressed": "#C7651E",
    "accent_text": "#B85F1C", "accent_tint": "#FFF3E8", "accent_tint_strong": "#F1A364",
    "on_accent": "#FFFFFF",
    "primary_warm": "#F5D39A", "primary_warm_hover": "#EFC987",
    "primary_warm_pressed": "#E3B66E", "primary_warm_border": "#E4BC7C",
    "on_primary_warm": "#161821",
    "danger": "#C62828", "danger_tint": "#FFEBEE",
    "success": "#2E7D32", "success_tint": "#F1F8E9",
    "warning": "#E65100", "warning_tint": "#FFF3E0",
    "info": "#1565C0", "info_tint": "#EAF4FE",
    "selection": "#FFE9D5",
    "overlay": "rgba(255, 255, 255, 180)", "shadow": "rgba(0, 0, 0, 40)",
    "scrollbar": "#DCD5CE", "scrollbar_hover": "#B9A896",
    "tooltip_bg": "#FFFFFF", "tooltip_text": "#333333",
}

# 角色 → 候选 JSON 键（空元组 = 该主题格式没有这个维度，直接走基线兜底）。
# accent_text 取 JSON 的 accent（第二强调色）；accent_tint 缺省时取 selection
# （qttheme 的 JSON 里 selection 就是品牌强调色的浅纱），比硬套 Tokyo Night 的蓝更接近主题。
_ROLE_SOURCES = {
    "bg": ("bg",),
    "bg_deep": ("bg",),
    "bg_alt": ("surface",),
    "surface": ("surface",),
    "surface_alt": ("surface_alt",),
    "surface_soft": ("surface_alt",),
    "surface_high": ("elevated",),
    "border": ("border",),
    "border_soft": ("border",),
    "border_strong": ("border_strong",),
    "text": ("text",),
    "text_strong": ("text",),
    "text_soft": ("text_secondary",),
    "text_dim": ("text_disabled",),
    "text_disabled": ("text_disabled",),
    "accent": ("primary",),
    "accent_hover": ("primary_hover",),
    "accent_pressed": ("primary_pressed",),
    "accent_text": ("accent",),
    "accent_tint": ("accent_tint", "selection"),
    "accent_tint_strong": ("accent_tint_strong", "stage_selected"),
    "on_accent": ("on_primary",),
    "primary_warm": ("primary_warm",),
    "primary_warm_hover": ("primary_warm_hover",),
    "primary_warm_pressed": ("primary_warm_pressed",),
    "primary_warm_border": ("primary_warm_border",),
    # 暖黄永远是浅色填充：文字固定深墨。JSON 无此键时按基线兜底（不取 on_primary
    # ——editorial-light 的 on_primary 是近白，放暖黄上不可读）。
    "on_primary_warm": ("primary_warm_text",),
    "danger": ("error",),
    "danger_tint": ("failure_tint",),
    "success": ("success",),
    "success_tint": (),
    "warning": ("warning",),
    "warning_tint": ("warning_badge_bg",),
    "info": ("info",),
    "info_tint": (),
    "selection": ("selection",),
    "overlay": (),
    "shadow": (),
    "scrollbar": ("scrollbar",),
    "scrollbar_hover": ("scrollbar_hover",),
    "tooltip_bg": ("elevated",),
    "tooltip_text": ("text",),
}


@dataclass(frozen=True)
class ThemeSpec:
    """一个主题的解析结果：角色表 + 字体族 + 明暗判定 + 直通标记 + 缺失角色清单。"""

    name: str
    label: str
    roles: dict
    is_dark: bool
    identity: bool = False
    missing: tuple = ()
    # JSON ``type.family`` 的声明族（原序、未按装机解析）；目前只登记、不参与生效链
    # （2026-10-25 全主题统一字体），留给后续 per-theme 排版/诊断。
    font_families: tuple = ()


_THEME_CACHE: dict[str, ThemeSpec] = {}
_WARNED_THEMES: set[str] = set()
_KNOWN_THEMES: frozenset | None = None


def _canonical_theme(name: str) -> str:
    return LEGACY_MODES.get(str(name), str(name))


def known_themes() -> frozenset:
    """仓内可解析的主题名：15 个 JSON + 内置 Tokyo Night（vocalis-light 也在 JSON 里）。

    清单只扫一次目录：``color()`` 在绘制期逐 token 调用，重复列目录会把换肤/重绘拖慢。
    """
    global _KNOWN_THEMES
    if _KNOWN_THEMES is None:
        names = {MODE_DARK, *IDENTITY_THEMES}
        try:
            names.update(qttheme.Theme.names())
        except OSError:  # themes/ 缺失（裁剪过的发布物）：内置主题仍可用
            pass
        _KNOWN_THEMES = frozenset(names)
    return _KNOWN_THEMES


def _roles_from_palette(palette: dict, dark: bool) -> tuple[dict, tuple]:
    fallback = DARK if dark else _LIGHT_ROLES
    roles, missing = {}, []
    for role in _ROLE_KEYS:
        value = None
        for source in _ROLE_SOURCES.get(role, ()):
            candidate = palette.get(source)
            if isinstance(candidate, str) and candidate:
                value = candidate
                break
        if value is None:
            missing.append(role)
            value = fallback[role]
        roles[role] = value
    return roles, tuple(missing)


def _build_spec(name: str) -> ThemeSpec:
    if name == MODE_DARK:
        return ThemeSpec(MODE_DARK, "Tokyo Night", dict(DARK), True)
    try:
        theme = qttheme.Theme.load(name)
    except OSError:
        if name in IDENTITY_THEMES:
            # 裁剪过的发布物可能没带 themes/：基线主题不依赖 JSON 也必须能启动。
            return ThemeSpec(name, "Vocalis Light", dict(_LIGHT_ROLES), False, True)
        raise
    roles, missing = _roles_from_palette(theme.p, theme.is_dark)
    identity = name in IDENTITY_THEMES
    # type.family 只登记（皮肤有、内置两主题为空）：全主题统一字体后不再参与生效链。
    raw_families = "" if identity else str(theme.type.get("family") or "")
    font_families = tuple(part.strip() for part in raw_families.split(",") if part.strip())
    if missing and not identity and name not in _WARNED_THEMES:
        _WARNED_THEMES.add(name)
        try:
            print("[theme] %s 缺少角色 %s，沿用%s基线值"
                  % (name, "、".join(missing), "深色" if theme.is_dark else "浅色"), file=sys.stderr)
        except Exception:  # noqa: BLE001 - 无控制台时打印失败不该挡住主题加载
            pass
    return ThemeSpec(name, theme.label, roles, theme.is_dark, identity, missing, font_families)


def theme_spec(name: str | None = None) -> ThemeSpec:
    """取主题解析结果。``name`` 可省略（当前主题）；未知主题立即报错。"""
    key = _canonical_theme(name if name is not None else _mode)
    spec = _THEME_CACHE.get(key)
    if spec is not None:
        return spec
    if key not in known_themes():
        raise ValueError("未知主题：" + str(name if name is not None else key))
    spec = _build_spec(key)
    _THEME_CACHE[key] = spec
    return spec


def selectable_themes() -> tuple:
    """用户可选列表（设置窗与 chrome 共用同一份顺序与标签）。"""
    return tuple(theme_spec(name) for name in SELECTABLE_THEMES)


def is_dark_theme(name: str | None = None) -> bool:
    """亮度判定（qttheme：bg 相对亮度 <0.35 即深色），不再靠主题名硬编码。"""
    return theme_spec(name).is_dark


def _roles(name: str | None = None) -> dict:
    return theme_spec(name).roles


# --- 材质：磨砂玻璃（apple-design §12） ---------------------------------------
# Qt 没有 CSS 的 backdrop-filter，所以这里用"近似材质"而不是真的模糊背后：
# 窗口底由一层**预先柔化的径向渐变**（本身就是模糊过的）+ 细颗粒噪声构成，玻璃面板是它的
# 半透明浮层。苹果的规则照做：亮顶边让光落在材质上、材质越重越往结构层（侧栏/标题栏）、
# 内容层更轻、绝不在浅色半透明上再叠浅色半透明，文字用高对比而不是灰。
GLASS_RGB = {
    "light": {"chrome": (255, 255, 255), "panel": (255, 253, 250),
              "card": (255, 255, 255), "control": (255, 255, 255)},
    "dark": {"chrome": (35, 38, 55), "panel": (29, 31, 44),
             "card": (40, 45, 66), "control": (49, 55, 79)},
}
GLASS_ALPHA = {
    "light": {"chrome": 158, "panel": 138, "card": 186, "control": 246},
    "dark": {"chrome": 225, "panel": 210, "card": 235, "control": 245},
}
# 描边必须"看得见"：半透明描边叠在渐变底上会随位置忽隐忽现，所以用实色。
# 普通面板一条、可点击控件（按钮/选项/卡片）一条更深的——控件边界要能一眼分辨。
GLASS_BORDER = {"light": "#D6C9B8", "dark": "#434a6e"}
GLASS_BORDER_STRONG = {"light": "#B9A896", "dark": "#5f6a92"}
GLASS_HIGHLIGHT = {"light": (255, 255, 255, 214), "dark": (255, 255, 255, 26)}
# 玻璃不透明时的实心底色：系统关掉"透明效果"或用户要求减少透明度时用它。
GLASS_SOLID = {
    "light": {"chrome": "#FFFFFF", "panel": "#FDFBF8", "card": "#FFFFFF", "control": "#FFFFFF"},
    "dark": {"chrome": "#232637", "panel": "#1d1f2c", "card": "#282d42", "control": "#31374f"},
}
# 窗口底：底色 + 几团柔光（色, alpha, 中心(x,y 比例), 半径系数）+ 颗粒强度。
BACKDROP = {
    "light": {
        "base": "#FAF9F6",
        "washes": [("#FFD2AB", 165, (0.86, 0.02), 0.62),
                   ("#EFDFCC", 135, (0.04, 0.98), 0.58),
                   ("#FFF6EA", 150, (0.46, 0.34), 0.52)],
        "grain": 7,
    },
    "dark": {
        "base": "#12131c",
        "washes": [("#3D59A1", 96, (0.88, 0.02), 0.62),
                   ("#BB9AF7", 38, (0.02, 0.98), 0.55),
                   ("#0B0C12", 150, (0.5, 1.05), 0.82)],
        "grain": 8,
    },
}

_transparency: bool | None = None


def _material_key(mode: str | None = None) -> str:
    """材质表仍按 light/dark 两档取值（首期只消费 palette，材质留待后续批次）。"""
    return "dark" if is_dark_theme(mode or current()) else "light"


def transparency_allowed() -> bool:
    """磨砂玻璃是否可用：默认开启；VOCALIS_GLASS=0 时退化为实心面板（无障碍/低配/录屏）。

    刻意不读 Windows 的「透明效果」开关：那是系统窗口铬材质的设置，很多机器因为别的应用
    滥用而关着；本项目要的是自己界面里的材质，用一个显式环境变量比借系统开关更清楚。
    """
    global _transparency
    if _transparency is None:
        _transparency = os.environ.get("VOCALIS_GLASS", "1").strip() != "0"
    return _transparency


def glass_rgba(level: str = "card", mode: str | None = None) -> str:
    """玻璃面板的颜色（QSS 用）；系统不许透明时返回实心色。"""
    mode = mode or current()
    key = _material_key(mode)
    if not transparency_allowed():
        return GLASS_SOLID[key][level]
    red, green, blue = GLASS_RGB[key][level]
    return "rgba(%d, %d, %d, %d)" % (red, green, blue, GLASS_ALPHA[key][level])


def glass_border(mode: str | None = None, *, strong: bool = False) -> str:
    """玻璃描边。``strong=True`` 给可点击控件用（按钮/选项/卡片），边界必须一眼看得出。"""
    key = _material_key(mode)
    if not transparency_allowed():
        if key == "dark":
            roles = _roles(mode)
            return roles["border_strong"] if strong else roles["border"]
        return "#B9A896" if strong else "#E9E5DF"
    return (GLASS_BORDER_STRONG if strong else GLASS_BORDER)[key]


def glass_highlight(mode: str | None = None) -> str:
    key = _material_key(mode)
    if not transparency_allowed():
        return "transparent"
    red, green, blue, alpha = GLASS_HIGHLIGHT[key]
    return "rgba(%d, %d, %d, %d)" % (red, green, blue, alpha)


def glass_qcolor(level: str = "card", mode: str | None = None) -> QColor:
    """自绘控件用的玻璃底色（QColor，带 alpha）。"""
    key = _material_key(mode)
    color = QColor(GLASS_SOLID[key][level])
    if transparency_allowed():
        color.setAlpha(GLASS_ALPHA[key][level])
    return color


def glass_border_qcolor(mode: str | None = None, *, strong: bool = False) -> QColor:
    key = _material_key(mode)
    if not transparency_allowed():
        if key == "dark":
            roles = _roles(mode)
            return QColor(roles["border_strong"] if strong else roles["border"])
        return QColor("#B9A896" if strong else "#E9E5DF")
    return QColor((GLASS_BORDER_STRONG if strong else GLASS_BORDER)[key])


def glass_highlight_qcolor(mode: str | None = None) -> QColor:
    key = _material_key(mode)
    if not transparency_allowed():
        return QColor(0, 0, 0, 0)
    red, green, blue, alpha = GLASS_HIGHLIGHT[key]
    return QColor(red, green, blue, alpha)


_GLASS_TOKEN = re.compile(r"@glass\((chrome|panel|card|control)\)|@glass-border-strong|@glass-border|@glass-highlight")


def _expand_glass(qss: str, mode: str) -> str:
    """把 QSS 里的 @glass(...) 占位符展开成当前模式的材质颜色。"""
    if "@glass" not in qss:
        return qss

    def replace(match: re.Match) -> str:
        token = match.group(0)
        if token == "@glass-border-strong":
            return glass_border(mode, strong=True)
        if token == "@glass-border":
            return glass_border(mode)
        if token == "@glass-highlight":
            return glass_highlight(mode)
        return glass_rgba(match.group(1), mode)

    return _GLASS_TOKEN.sub(replace, qss)


_NOISE: dict = {}


def _noise_brush(alpha: int, mode: str) -> QBrush:
    """细颗粒噪声：磨砂的"砂"。确定性种子，只生成一次。"""
    key = (alpha, mode)
    brush = _NOISE.get(key)
    if brush is not None:
        return brush
    image = QImage(64, 64, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    rng = random.Random(20261017)
    light = mode == "light"
    specks = 6 if light else 4
    tone = QColor(120, 100, 82) if light else QColor(196, 210, 250)
    for y in range(64):
        for x in range(64):
            if rng.random() < specks / 100.0:
                value = QColor(tone)
                value.setAlpha(rng.randint(0, alpha))
                image.setPixelColor(x, y, value)
    brush = QBrush(image)
    _NOISE[key] = brush
    return brush


def paint_backdrop(widget: QWidget, painter: QPainter) -> None:
    """画窗口底材质：底色 + 柔光 + 颗粒。玻璃面板浮在它上面。"""
    spec = BACKDROP[_material_key()]
    rect = widget.rect()
    painter.fillRect(rect, QColor(spec["base"]))
    for hex_value, alpha, (fx, fy), radius_factor in spec["washes"]:
        color = QColor(hex_value)
        radius = max(rect.width(), rect.height()) * radius_factor
        gradient = QRadialGradient(QPointF(rect.width() * fx, rect.height() * fy), radius)
        inner = QColor(color)
        inner.setAlpha(alpha)
        outer = QColor(color)
        outer.setAlpha(0)
        gradient.setColorAt(0.0, inner)
        gradient.setColorAt(1.0, outer)
        painter.fillRect(rect, gradient)
    if transparency_allowed():
        painter.fillRect(rect, _noise_brush(spec["grain"], _material_key()))


class Backdrop(QWidget):
    """窗口底：把 paint_backdrop 画满自己。换肤时自动重画。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("backdrop")
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        on_theme_changed(self.theme_changed)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        paint_backdrop(self, painter)
        painter.end()

    def theme_changed(self, _mode: str) -> None:
        self.update()


# 浅色字面量 → 角色。只覆盖**确实按角色使用**的高频值；其余走下面的色调分类器。
# 注意：这里不改变浅色模式——映射只在深色模式下生效。
HEX_ROLES = {
    # 底色 / 面板
    "#FAF9F6": "bg", "#FAF8F5": "bg", "#FAF9F7": "surface", "#FCFBF9": "surface",
    "#FFFCF9": "surface", "#FFFDFC": "surface", "#FBFAF8": "surface", "#FFFFFF": "surface",
    "#FAFAFA": "surface_alt", "#F5F5F5": "surface_alt", "#F4F4F4": "surface_alt",
    "#F2F0EC": "surface_alt", "#F4F2EE": "surface_alt", "#F5F3F0": "surface_alt",
    "#F5F2EE": "surface_alt", "#F2EEE8": "surface_alt", "#F0EBE7": "surface_alt",
    "#EEEAE4": "surface_alt",
    "#FFFFFF00": "transparent",
    # 边界
    "#EBE7E1": "border", "#ECE8E2": "border", "#EDE8E2": "border", "#E8E1DA": "border",
    "#E5DED6": "border", "#DED8D0": "border", "#DED8D1": "border", "#DDD6CE": "border",
    "#DDD2C5": "border", "#E9E3DC": "border", "#ECE6DE": "border", "#E6DFD7": "border",
    "#EEE7DF": "border", "#EFEBE5": "border", "#EADFD5": "border", "#E9E5DF": "border",
    "#EBE5DE": "border", "#E7E2DC": "border", "#E3DCD4": "border", "#E4DCD3": "border",
    "#D9CFC5": "border", "#EEE4D9": "border",
    "#DCD5CE": "border", "#E0E0E0": "border", "#E6E6E6": "border", "#EEEEEE": "border",
    "#D0D0D0": "border",
    # 文字
    "#302C28": "text", "#302B26": "text", "#302B27": "text", "#332E29": "text",
    "#39342E": "text", "#39342F": "text", "#35302B": "text", "#33302D": "text",
    "#2D2925": "text", "#292622": "text", "#29251F": "text", "#333333": "text",
    "#2B2B2B": "text", "#0C0C0C": "text_strong", "#232323": "text",
    "#2F2B27": "text",
    "#716B65": "text_soft", "#817970": "text_soft", "#817B75": "text_soft",
    "#79736D": "text_soft", "#4E4740": "text_soft", "#4D443C": "text_soft",
    "#554B43": "text_soft", "#655D54": "text_soft", "#62564B": "text_soft",
    "#756C63": "text_soft", "#71665C": "text_soft", "#79726B": "text_soft",
    "#665F58": "text_soft", "#756B60": "text_soft", "#776F67": "text_soft",
    "#8A7D70": "text_soft", "#8B8177": "text_soft", "#7F776F": "text_soft",
    "#7E766E": "text_soft", "#6E665E": "text_soft", "#64574B": "text_soft",
    "#574F47": "text_soft", "#514A43": "text_soft", "#3E3832": "text_soft",
    "#84786A": "text_soft", "#776F68": "text_soft", "#77716B": "text_soft",
    "#8A7668": "text_soft", "#8B827A": "text_soft",
    "#6E5E4F": "text_soft",
    "#A7A09A": "text_dim", "#ADA59D": "text_dim", "#AAA39C": "text_dim",
    "#AEA69D": "text_dim", "#B9B4AF": "text_dim", "#A69A90": "text_dim",
    "#A49A91": "text_dim", "#A29B94": "text_dim", "#9C9289": "text_dim", "#9E9E9E": "text_dim", "#616161": "text_dim",
    # 强调色（橙）
    "#E77926": "accent", "#D66C20": "accent_hover", "#D96C1C": "accent_hover",
    "#D86C20": "accent_hover", "#D47127": "accent_hover", "#C7651E": "accent_pressed",
    "#C66B2B": "accent", "#C76A24": "accent_pressed", "#BE6320": "accent_pressed",
    "#AE6128": "accent_pressed", "#A75619": "accent_pressed", "#A8541A": "accent_pressed",
    "#B85F1C": "accent_text", "#B55E1F": "accent_text", "#B45B20": "accent_text",
    "#B9601C": "accent_text", "#BA5D17": "accent_text", "#A3622F": "accent_text",
    "#B76527": "accent_text", "#9B4B11": "on_accent", "#A75419": "accent_text",
    "#AB571D": "accent_text", "#E98B43": "accent_hover", "#E58A40": "accent_hover",
    "#EF8C40": "accent_hover", "#F18B3C": "accent_hover", "#FF7A1A": "accent_hover",
    "#F1A364": "accent_tint_strong", "#EAA36B": "accent_tint_strong",
    "#EFA46A": "accent_tint_strong", "#E5A46E": "accent_tint_strong",
    "#F2C49F": "accent_tint_strong", "#F6D5BC": "accent_tint",
    "#FFE4CC": "accent_tint", "#FFB37F": "accent_hover",
    "#FFF3E8": "accent_tint", "#FFF1E5": "accent_tint", "#FFF1E6": "accent_tint",
    "#FFF1E4": "accent_tint", "#FFF0E1": "accent_tint", "#FFF0E2": "accent_tint",
    "#FFE9D5": "accent_tint", "#FFF2E8": "accent_tint", "#FFF8F0": "accent_tint", "#F8F2EC": "accent_tint", "#FFFBF7": "accent_tint",
    # 陆战页（PR#4 合并）新增字面量：按既有橙系家族逐个钉档
    "#EB943F": "accent", "#E18C46": "accent_hover", "#ED9A50": "accent_hover",
    "#E8B27D": "accent_hover", "#A65D27": "accent_text", "#B46928": "accent_text",
    "#B95318": "accent_text", "#FFE5D2": "accent_tint",
    # 975B26 / A16B3A 原先按橙系家族钉 accent_pressed——但这两处当时根本还没接主题
    # 通道（packaging/land 两页 0 次 apply_style），角色从没被真正渲染过，钉错了也没人看见。
    # 收口批·任务 4 复核：两值实参只用于**画字**（补齐按钮的可用态标签、待确认/失败状态行），
    # 与同族的 #A65D27/#A75D27/#9B5726（都是 accent_text）同用法，故按用法改钉 accent_text：
    # 深色下画在 accent_tint #1c2740 上，accent_text #9ab8ff 对比 7.55，
    # accent_pressed #5d7fc9 只有 3.78（低于小字可读线）。
    "#975B26": "accent_text", "#A16B3A": "accent_text",
    # trainflow 任务二：StageBadge 淡桃底（参考包 stage_chip，GUIDE §6）→ accent_tint 族
    "#F8E1CD": "accent_tint",
    # trainflow 任务三：StatusChip 失败砖红（参考包 failure，GUIDE §2.1/§9.4）→ danger 族
    "#B4514A": "danger",
    # trainflow 任务五：LossChart 第二条 series（g+d 的 d，参考包 chart(1) 家族）→ info 族
    "#1565C0": "info",
    # 阶段页暖黄主操作（trainflow 参考包 primary_warm 族，GUIDE §2.1）：填充/悬停/
    # 按下/描边四档 + 暖黄上的深墨文字。深色取值见 DARK 同名角色。
    "#F5D39A": "primary_warm", "#EFC987": "primary_warm_hover",
    "#E3B66E": "primary_warm_pressed", "#E4BC7C": "primary_warm_border",
    "#161821": "on_primary_warm",
    # 外观兼容批（2026-10-24）：对面新页（设置窗/工具工作台/项目卡/头像裁剪）迁入
    # theme 单轨时按**用法**钉档的原字面量——
    # · 展示档姓名/标题 → text（与 #39342E 同族近黑，分类器会把它降成 text_soft）
    "#393029": "text",
    # · 说明/摘要/状态与图标线 → text_soft：11-12px 小字不取 text_dim
    #   （docs 界面主题文档「排版规则」第 1 条；分类器按明度把这些暖灰降 text_dim）
    "#8C8073": "text_soft", "#8A7C70": "text_soft", "#897C6F": "text_soft",
    "#8B7D70": "text_soft", "#8B7E70": "text_soft", "#93877C": "text_soft",
    "#81786E": "text_soft", "#82766C": "text_soft", "#B49B85": "text_soft",
    # · 字段校验/任务错误（仅错误态使用）→ danger：深色下与 focus 的蓝色 accent 区分
    "#AC5835": "danger", "#C97852": "danger", "#B25529": "danger",
    # · 完成度渐变的浅端 → accent_tint_strong：否则两端同落 accent，渐变塌成平色
    "#F1AD6A": "accent_tint_strong",
    # · 进度/完成度轨道 → surface_alt（与 progress_qss 的 #FAFAFA=surface_alt 同语义；
    #   分类器把这两个近白值落成 surface/accent_tint，深色下会与所在面板底融掉）
    "#F4EEE7": "surface_alt",
    "#FFFEFC": "surface",
    # PR#4 第5提交校对打包页（packaging_page.py 单块 QSS）字面量：按用法钉档，
    # 分类器对其中 4 个落点错误（暖灰表头字→蓝 accent_text、网格线→surface、
    # 表头底→accent_tint）。
    "#43392F": "text", "#756657": "text_soft", "#8C7E70": "text_soft",
    "#9B5726": "accent_text", "#A75D27": "accent_text",
    "#E8E1D8": "border", "#F1EAE2": "border", "#FAF6F0": "surface_alt",
    # 收口批·任务 4：packaging_page.py / land_workspace.py 第一次真正接入 apply_style。
    # 下列值此前只在 test_theme 的分类器兜底自清单里挂着（"落点核对过"），但因为两页
    # 从不经主题通道，深色里从没按那个落点渲染过。接上通道后逐个按**用法**重钉，
    # 每个值都用 theme.color() 在 tokyo-night 实测过（断言见 tests/test_theme.py）。
    # · 整页底 / 台词表隔行底 → surface_soft（"面板内嵌底"）：分类器按明度把 #FCFAF7
    #   判成 accent_tint（蓝纱），既不是面板也不是选中纱；surface_soft 深色 #1e2030
    #   正好压在本页卡片（#FFFFFF→surface #242838）之下一档，层级与浅色一致。
    #   生效面只有打包页：陆战台词表那处是 alternate-background-color，而该树从未调
    #   setAlternatingRowColors，Qt 不画隔行底（深色取样里 #1e2030 计数 0 即此因），
    #   钉档是按"若开启该当何角色"登记的，不等于它现在在屏幕上。
    # · 进度轨道底 → surface_alt：与 progress_qss 的 #FAFAFA=surface_alt 同语义
    #   （分类器同样落 accent_tint，深色下会与面板底融掉）。
    "#FCFAF7": "surface_soft", "#FAF7F3": "surface_alt",
    # · 槽位正文 / 文件名 / 选中行文字 → text：分类器按明度把近黑暖灰降成 text_soft
    #   （同族已钉档值见上方 #393029 的理由；ForegroundRole 与 delegate 手绘都走这里）。
    "#332F2B": "text", "#51463D": "text", "#40352B": "text",
    # · 次要说明行 / 表头文字 / 完成度摘要 → text_soft：11-12px 小字不取 text_dim
    #   （docs 界面主题文档「排版规则」第 1 条；分类器按明度把这三个暖灰降 text_dim，
    #   深色下摘要行只剩 3.1 对比）。#9A8D80 同值也被 tools_workbench 的摘要行以
    #   theme.qcolor() 取用，改钉后两处落同一角色，属同用法收敛。
    "#93877B": "text_soft", "#88796A": "text_soft", "#9A8D80": "text_soft",
    # 语义色
    "#C62828": "danger", "#B8402C": "danger", "#B94F35": "danger",
    "#2E7D32": "success", "#C8E6C9": "success_tint", "#F1F8E9": "success_tint",
    "#E65100": "warning", "#FFE0B2": "warning_tint", "#FFF3E0": "warning_tint",
    "#EAF4FE": "info_tint", "#FFCDD2": "danger_tint", "#FFEBEE": "danger_tint",
    "white": "surface", "black": "text",
}

_HEX = re.compile(r"#[0-9a-fA-F]{6}\b")
_DECLARATION = re.compile(r"(?P<prop>[a-zA-Z-]+)\s*:\s*(?P<value>[^;{}]+)(?P<tail>[;}])")


def _rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def _hsl(value: str) -> tuple[float, float, float]:
    r, g, b = (channel / 255.0 for channel in _rgb(value))
    high, low = max(r, g, b), min(r, g, b)
    light = (high + low) / 2
    if high == low:
        return 0.0, 0.0, light
    delta = high - low
    sat = delta / (2 - high - low) if light > 0.5 else delta / (high + low)
    if high == r:
        hue = ((g - b) / delta) % 6
    elif high == g:
        hue = (b - r) / delta + 2
    else:
        hue = (r - g) / delta + 4
    return hue * 60.0, sat, light


def _tone_role(value: str) -> str:
    """字面量不在显式表里时，按「彩度 + 明度 + 色相」归到最近的角色。"""
    hue, sat, light = _hsl(value)
    if sat <= 0.14:                      # 近中性灰：按明度分层
        if light >= 0.94:
            return "surface"
        if light >= 0.86:
            return "bg"
        if light >= 0.70:
            return "border"
        if light >= 0.45:
            return "text_dim"
        return "text_soft"
    if sat <= 0.38 and light >= 0.72:    # 低彩度的暖白：面板/边框
        return "surface" if light >= 0.90 else "border"
    if 14 <= hue <= 46:                  # 橙棕家族
        if light >= 0.90:
            return "accent_tint"
        if light >= 0.72:
            return "accent_tint_strong"
        if light >= 0.52:
            return "accent"
        if light >= 0.36:
            return "accent_text"
        return "text_soft"
    if hue <= 14 or hue >= 340:
        return "danger" if light <= 0.55 else "danger_tint"
    if 80 <= hue <= 165:
        return "success" if light <= 0.62 else "success_tint"
    if 165 <= hue <= 280:
        return "info" if light <= 0.65 else "info_tint"
    if light >= 0.9:
        return "surface"
    if light <= 0.4:
        return "text_soft"
    return "border"


def _role(value: str) -> str:
    return HEX_ROLES.get(value.upper(), _tone_role(value))


def color(light_value: str) -> str:
    """自绘控件用：基线主题原样返回，其余主题返回该颜色角色在当前主题里的取值。"""
    spec = theme_spec()
    if spec.identity:
        return light_value
    lowered = light_value.lower()
    if lowered == "white":
        return spec.roles["surface"]
    if lowered == "black":
        return spec.roles["text"]
    if not light_value.startswith("#") or len(light_value) != 7:
        return light_value
    return spec.roles.get(_role(light_value), light_value)


def qcolor(light_value: str) -> QColor:
    return QColor(color(light_value))


TEXT_ROLES = {"text", "text_strong", "text_soft", "text_dim", "text_disabled"}
_SEMANTIC_ROLES = {
    "accent", "accent_hover", "accent_pressed", "accent_text", "accent_tint",
    "accent_tint_strong", "on_accent", "primary_warm", "primary_warm_hover",
    "primary_warm_pressed", "primary_warm_border", "on_primary_warm",
    "danger", "danger_tint", "success",
    "success_tint", "warning", "warning_tint", "info", "info_tint",
}
_BACKGROUND_PROPS = {"background", "background-color", "alternate-background-color"}
_BORDER_PROPS = {"border", "border-color", "border-top", "border-bottom", "border-left",
                 "border-right", "border-top-color", "border-bottom-color", "border-left-color",
                 "border-right-color", "gridline-color", "outline", "outline-color"}


def _map_token(prop: str, token: str, roles: dict) -> str:
    """把一个色值 token（hex / white / black）按「属性的语义 + 色值的角色」映射到当前主题。"""
    upper = token.upper()
    if upper in ("#FFFFFF", "WHITE"):
        # 白字只出现在强调色按钮上：非基线主题里按钮填充色可能更亮，白字换 on_accent。
        return roles["on_accent"] if prop == "color" else roles["surface"]
    if upper == "BLACK":
        return roles["text"] if prop != "background" else roles["bg"]
    if not _HEX.fullmatch(token):
        return token
    base_role = _role(token)
    if base_role in _SEMANTIC_ROLES:
        return roles.get(base_role, token)  # 橙就是橙、红就是红：不被属性改写
    if prop == "selection-background-color":
        return roles["selection"]
    if prop == "color":
        role = base_role if base_role in TEXT_ROLES else "text"
    elif prop in _BACKGROUND_PROPS:
        role = base_role if base_role in ("bg", "surface_alt", "surface_soft") else "surface"
    elif prop in _BORDER_PROPS:
        role = "border"
    else:
        role = base_role
    return roles.get(role, token)


_TOKEN = re.compile(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b|(?<![A-Za-z_\"'])(?:white|black)(?![A-Za-z_\"'])")


def _theme_value(prop: str, value: str, roles: dict) -> str:
    """整条声明值里逐个换色：``border: 1px solid #E77926`` 这种复合值同样要换。"""
    text = value.strip()
    if text in ("transparent",) or text.startswith(("rgb(", "rgba(", "url(")):
        return value
    if not _TOKEN.search(text):
        return value
    return _TOKEN.sub(lambda match: _map_token(prop, match.group(0), roles), value)


_QSS_CACHE: dict[tuple[str, str], str] = {}


def themed_qss(theme_name: str, qss: str) -> str:
    """把一份浅色 QSS 转成目标主题。

    非基线主题**先**按声明逐个换色，**最后**才展开 ``@glass(...)`` 材质占位符。顺序不能反：
    材质取值（含实心降级时的实色）本身就是按模式设计好的终值，先展开再换色会让分类器把它们
    当成浅色字面量二次映射——描边 ``#5f6a92`` 会被判成 info 而画成亮青 ``#7dcfff``，整套玻璃
    材质在深色下其实从没按设计值渲染过。占位符里没有色值 token，换色那一趟不会碰它。

    ``vocalis-light``（浅色基线）只展开材质，其余字符逐字节不变——回归红线。
    """
    if not qss:
        return qss
    spec = theme_spec(theme_name)
    if spec.identity:
        return _expand_glass(qss, MODE_LIGHT)
    cached = _QSS_CACHE.get((spec.name, qss))
    if cached is not None:
        return cached
    out = []
    cursor = 0
    for match in _DECLARATION.finditer(qss):
        out.append(qss[cursor:match.start()])
        value = match.group("value")
        out.append("%s: %s%s" % (match.group("prop"),
                                 _theme_value(match.group("prop"), value, spec.roles),
                                 match.group("tail")))
        cursor = match.end()
    out.append(qss[cursor:])
    themed = _expand_glass("".join(out), spec.name)
    _QSS_CACHE[(spec.name, qss)] = themed
    return themed


# --- 运行状态 -----------------------------------------------------------------
_mode = DEFAULT_MODE
_light_palette: QPalette | None = None
_bindings: list = []      # [(widget_ref, light_qss)]
_toggle_callbacks: list = []


# 「最近一次明暗主题」已随主题入口收口移除（2026-10-25）：全程序只剩设置页一个入口，
# 不再需要明暗往返快捷键的状态。


def current() -> str:
    return _mode


def is_dark() -> bool:
    """当前主题是否深色（亮度判定，派生自主题表）。所有 ``if is_dark()`` 分支原样不变。"""
    return is_dark_theme(_mode)


# 参考包的界面字体：Segoe UI 负责拉丁，Microsoft YaHei UI 负责中文；
# ja 由入口优先选 Yu Gothic UI。某些运行环境会把 app 字体解析成宋体/衬线，
# 这里提供一次性兜底，避免整页字阶对但字体错。
UI_FONT_FAMILIES = ("Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei",
                    "Yu Gothic UI", "Meiryo", "Noto Sans CJK SC", "Noto Sans")
_UI_FONT_ACCEPTED = frozenset(UI_FONT_FAMILIES) | {"微软雅黑", "微软雅黑 UI"}
_UI_FAMILY_CACHE: tuple | None = None

# 数字子集字体（assets/fonts/digits，源 M PLUS Rounded 1c，OFL；构建脚本
# verification/build_digit_font.py）。只含 0-9 与 .,%+-/() —— 置于一切字体链的
# **绝对首位**后，Qt 逐字符回退让数字/符号落到圆体，中文与英文继续走后续族，
# 实现「只换数字」。等宽段显式声明 Cascadia Mono，不受影响。见 docs/ui_fonts.md。
DIGIT_FONT_FAMILY = "Vocalis Digit Sans"


def ui_font_families() -> tuple:
    """全主题统一的 UI 字体族链（不含 ja 调整）。

    顺序固定为 ``数字子集 → Segoe UI → msyh.ttc 实测雅黑 → 其余兜底``：
    - 数字/符号首族命中 Vocalis Digit Sans（只换数字）；
    - 拉丁命中 Segoe UI（与参考页一致）；
    - 中文命中从 msyh.ttc 实测到的雅黑族——只写名字可能被系统替换成宋体，
      这里用 ``applicationFontFamilies`` 的实际族名兜住；
    - 缺失族由 QFont 的逐字符回退跳过，不按装机枚举过滤（枚举不完整的机器会误删）。
    """
    global _UI_FAMILY_CACHE
    if _UI_FAMILY_CACHE is not None:
        return _UI_FAMILY_CACHE
    loaded: list[str] = []
    font_path = Path("C:/Windows/Fonts/msyh.ttc")
    if font_path.is_file() and QApplication.instance() is not None:
        try:
            font_id = QFontDatabase.addApplicationFont(str(font_path))
            if font_id >= 0:
                loaded = list(QFontDatabase.applicationFontFamilies(font_id))
        except Exception:  # noqa: BLE001 - 字体加载失败不应挡住启动
            loaded = []
    ordered = ["Segoe UI"]
    ordered += [name for name in loaded if "YaHei UI" in name]
    ordered += [name for name in loaded if "YaHei" in name and name not in ordered]
    ordered += list(UI_FONT_FAMILIES)
    seen, result = set(), []
    for name in ordered:
        if name and name not in seen:
            seen.add(name)
            result.append(name)
    _UI_FAMILY_CACHE = tuple([DIGIT_FONT_FAMILY] + result)
    return _UI_FAMILY_CACHE


def theme_font_families(spec: ThemeSpec | None = None) -> tuple:
    """所有主题共用的 UI 字体族链；``spec`` 仅为 API 兼容保留。

    2026-10-25 决定：全主题统一字体。皮肤 JSON 的 ``type.family`` 仍被解析进
    ``ThemeSpec.font_families`` 供后续 per-theme 排版/诊断使用，但**不再参与**
    生效链；换肤只换颜色与材质，字体保持同一套。
    """
    return ui_font_families()


def ui_font(base: QFont | None = None) -> QFont:
    """按统一 UI 字体链 + UI 语言造一个 QFont；用于壳层/页面根控件，子控件继承。

    数字子集族恒在链首；ja 时 Yu Gothic UI/Meiryo 紧随其后——假名与拉丁留在
    日文字体，数字仍是圆体。ja 判定读 ``ui_i18n.current_ui_language()``（语言
    权威），**不做字体嗅探**：默认兜底链本身就含 Yu Gothic/Meiryo（无雅黑机器
    的回退位），按链成员或首族猜语言必然误判（2026-10-25 两次回归的根因）。
    """
    font = QFont(base) if base is not None else QFont()
    families = list(theme_font_families())
    from voicepack_backend.ui_i18n import current_ui_language

    if str(current_ui_language() or "").lower().startswith("ja"):
        ja = ("Yu Gothic UI", "Meiryo")
        head = families[:1] if families and families[0] == DIGIT_FONT_FAMILY else []
        tail = families[len(head):]
        families = head + list(ja) + [name for name in tail if name not in ja]
    font.setFamilies(families)
    return font


def ensure_ui_font(app: QApplication | None = None) -> None:
    """把衬线/未解析的 app 字体换成当前生效链；已是生效链则不动。

    入口（main.py / installer）已经设过字体；但若某次启动把 Qt 默认字体解析成
    SimSun/Times 系，页面会整片变衬线（用户 2026-10-25 实测截图）。本函数幂等，
    可安全地在壳层/训练页构造时再调一次。全主题共用同一条链，首族恒为数字子集。
    """
    app = app or QApplication.instance()
    if app is None:
        return
    current = QFontInfo(app.font()).family()
    if current in _UI_FONT_ACCEPTED:
        return
    if current == theme_font_families()[0]:
        return
    app.setFont(ui_font(app.font()))


_FONT_BINDINGS: list = []   # [(widget_ref)]：显式设过字体链的根控件，换肤时重设


def apply_ui_font(widget: QWidget) -> None:
    """壳层/页面根控件的字体入口：设当前链，并登记换肤时自动重设。

    根控件一旦 ``setFont`` 就打断 app 字体继承，绕过本入口直接设的控件在换肤后
    会钉住旧链。与 ``apply_style`` 同一套弱引用登记惯例，控件销毁自动剪除。
    """
    widget.setFont(ui_font(widget.font()))
    for ref in _FONT_BINDINGS:
        target = ref() if callable(ref) else ref
        if target is widget:
            return
    try:
        _FONT_BINDINGS.append(weakref.ref(widget))
    except TypeError:
        _FONT_BINDINGS.append(widget)


def _refresh_font_bindings() -> None:
    alive = []
    for ref in _FONT_BINDINGS:
        widget = ref() if callable(ref) and not isinstance(ref, QWidget) else ref
        if widget is None:
            continue
        try:
            widget.setFont(ui_font(widget.font()))
            alive.append(ref)
        except RuntimeError:  # 底层 C++ 对象已销毁
            continue
    _FONT_BINDINGS[:] = alive


def _apply_font(app: QApplication) -> None:
    """启动/换肤时把 app 字体换成当前主题链（保留字号等其余属性）。

    未显式设字体的控件靠继承在 ChangeFont 级联里拿到新链；显式设过的根控件由
    :func:`_refresh_font_bindings` 跟进，随后 ``_notify_toggles`` 再让派生字体
    （StageBadge/loss 图等）按新链重导出。
    """
    app.setFont(ui_font(app.font()))


def set_theme(theme_name: str, *, persist: bool = True) -> None:
    """切到指定主题：快照淡化 + palette/字体/QSS/绑定/标题栏重刷，与旧 ``set_mode`` 同一条链路。"""
    global _mode
    spec = theme_spec(theme_name)
    if spec.name == _mode:
        return
    app = QApplication.instance()
    snapshots = _capture_snapshots(app) if app is not None else []
    _mode = spec.name
    if app is not None:
        apply_palette(app)
        _apply_font(app)
        _refresh_bindings()
        _refresh_font_bindings()
        _apply_titlebars(app)
    _notify_toggles(_mode)
    _fade_snapshots(snapshots)
    if persist:
        save_mode(_mode)


def set_mode(mode: str, *, persist: bool = True) -> None:
    """兼容别名：旧调用点传 ``MODE_LIGHT`` / ``MODE_DARK`` / ``light`` / ``dark`` 均可。"""
    set_theme(mode, persist=persist)


def save_mode(theme_name: str) -> None:
    """只写新键 ``ui/theme_name`` 到程序旁 INI；不使用 Windows 注册表。"""
    try:
        from voicepack_backend.portable_settings import make_qsettings

        settings = make_qsettings()
        settings.setValue(MODE_SETTING, theme_spec(theme_name).name)
        settings.sync()
    except Exception:  # noqa: BLE001 - 持久化失败不该挡住换肤
        pass


def load_mode() -> str:
    """读新键；缺失时迁移旧 ``ui/theme_mode``（light→vocalis-light、dark→tokyo-night）。"""
    try:
        from voicepack_backend.portable_settings import make_qsettings

        settings = make_qsettings()
        value = settings.value(MODE_SETTING, "")
        if not value:
            legacy = settings.value(LEGACY_MODE_SETTING, "")
            value = LEGACY_MODES.get(str(legacy), "")
    except Exception:  # noqa: BLE001
        return DEFAULT_MODE
    value = str(value or "")
    return value if value in known_themes() else DEFAULT_MODE


ORG = "voicewt"
APP = "VocalisStudio"


def apply_style(widget: QWidget, light_qss: str) -> None:
    """替换 ``setStyleSheet``：浅色原样、深色换色，并登记以便换肤时重建。"""
    widget.setProperty("_light_qss", light_qss)
    widget.setStyleSheet(themed_qss(_mode, light_qss))
    for index, (ref, _qss) in enumerate(_bindings):
        target = ref() if callable(ref) else ref
        if target is widget:
            _bindings[index] = (ref, light_qss)
            break
    else:
        try:
            _bindings.append((weakref.ref(widget), light_qss))
        except TypeError:
            _bindings.append((widget, light_qss))


def _refresh_bindings() -> None:
    alive = []
    for ref, qss in _bindings:
        widget = ref() if callable(ref) and not isinstance(ref, QWidget) else ref
        if widget is None:
            continue
        try:
            widget.setStyleSheet(themed_qss(_mode, qss))
            alive.append((ref, qss))
        except RuntimeError:  # 底层 C++ 对象已销毁
            continue
    _bindings[:] = alive


def on_theme_changed(callback) -> None:
    """登记换肤回调。

    控件随时可能先于回调被销毁（测试里尤其常见），所以绑定方法一律转成弱引用，
    失效的条目在下一次通知时剪掉——否则切主题会撞上 ``Internal C++ object already deleted``。
    """
    entry = weakref.WeakMethod(callback) if isinstance(callback, MethodType) else callback
    for existing in _toggle_callbacks:
        if existing is entry or (isinstance(existing, weakref.WeakMethod)
                                 and existing() == (entry() if isinstance(entry, weakref.WeakMethod) else entry)):
            return
    _toggle_callbacks.append(entry)


def _notify_toggles(mode: str) -> None:
    alive = []
    for entry in list(_toggle_callbacks):
        callback = entry() if isinstance(entry, weakref.WeakMethod) else entry
        if callback is None:
            continue
        try:
            callback(mode)
            alive.append(entry)
        except RuntimeError:  # 控件已经销毁：回调没有意义，丢掉
            continue
    _toggle_callbacks[:] = alive


# --- 应用级 palette / 原生标题栏 -------------------------------------------------
_FUSION_STYLE = "Fusion"
_fusion_applied = False


def _palette_from_roles(roles: dict) -> QPalette:
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(roles["bg"]))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(roles["text"]))
    palette.setColor(QPalette.ColorRole.Base, QColor(roles["bg_alt"]))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(roles["surface"]))
    palette.setColor(QPalette.ColorRole.Text, QColor(roles["text"]))
    palette.setColor(QPalette.ColorRole.Button, QColor(roles["surface"]))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(roles["text"]))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(roles["selection"]))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(roles["text_strong"]))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(roles["tooltip_bg"]))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(roles["tooltip_text"]))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(roles["text_dim"]))
    return palette


# --- 全输入框等宽（2026-10-25 用户决定） ----------------------------------------
# 五类打字控件统一 Cascadia Mono（下拉框是选择控件不在此列）：路径/数字/代码段的
# 逐字符对齐与防错字（1/l/I）扩展到一切输入场景。中文在 Cascadia 无字形，Qt 渲染期
# 回退系统雅黑（标准行为，不影响输入法）。族名经 qss_mono_family_safe() 解析，与
# QSS 等宽段、安装器控制台同源；页面级同名声明（pathField 等）按 Qt 级联照旧覆盖。
_INPUT_MONO_RULE = ("QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox"
                    " { font-family: '%s'; }" % qss_mono_family_safe())


def apply_palette(app: QApplication) -> None:
    # 全局只用 Fusion 一种风格，`main.py` 启动时也已经设过。`setStyle(str)` 每次都会
    # 经 QStyleFactory **新建**一个 QStyle 并全进程重 polish——实测单次 1004ms、占
    # set_mode 全程 55%，是换肤卡顿的最大单项，而风格从头到尾没变过，纯属重复付费。
    # 所以整个进程只设一次。别想着用 `app.style().objectName()` 判"现在是不是 Fusion"：
    # 挂了应用级样式表之后 `app.style()` 返回的是 QStyleSheetStyle 包装器，objectName
    # 是空串，看不出底下的基风格。
    global _fusion_applied
    if not _fusion_applied:
        app.setStyle(_FUSION_STYLE)
        _fusion_applied = True
    spec = theme_spec()
    if spec.identity:
        palette = (QPalette(_light_palette) if _light_palette is not None
                   else app.style().standardPalette())
    else:
        palette = _palette_from_roles(spec.roles)
    app.setPalette(palette)
    app.setStyleSheet(_theme_app_qss(spec) + _INPUT_MONO_RULE)


# 浅色模式的对话框/提示框：没有它，QMessageBox 会退回 Fusion 的灰底蓝按钮，和界面不是一套。
# 末尾三段是下拉弹层（P4，fig3）：没有它们弹层就由 Qt 原生绘制——系统蓝整行高亮、无内边距、
# 默认行高，和白橙体系脱节。色值全取 HEX_ROLES 已钉角色：#FAFAFA=surface_alt、#302C28=text、
# #E0E0E0=border、#FFF3E8=accent_tint、#0C0C0C=text_strong。
# 注释留在 Python 侧而不是写进样式表字符串：`tests.test_ui_tiers._selector_states` 按
# `}`…`{` 之间的整段文本取选择器，夹在规则中间的 CSS 注释会被当成选择器的一部分。
# **不给弹层加出现动画**（§8.4：菜单类表面必须即点即现，原生顶层窗口在 Windows 上
# 逐帧动透明度会闪抖）。
# 滚动条段（trainflow 任务一）与深色 `_APP_QSS_TEMPLATE` 同构：只画 thumb，无轨道、
# 无箭头、无横向条；页面级 10px / 列表级 8px 两档圈在 controls.PageScroll /
# controls.InnerScroll 上。色值取浅色角色的现行取值——#DCD5CE=scrollbar、
# #B9A896=scrollbar_hover；参考包的冷灰 #B9C0CB/#E8ECF1/#8F98A6 不搬（§0.5）。
# QToolTip 字号 11px（meta 档）与深色模板对齐：浅色此前漏声明，一直比深色大一档。
DIALOG_QSS_LIGHT = """
QMessageBox { background: #FFFFFF; }
QMessageBox QLabel { color: #333333; font-size: 11px; background: transparent; }
QMessageBox QPushButton { min-width: 72px; padding: 7px 14px; border-radius: 10px;
    background: #E77926; color: #FFFFFF; border: 0; }
QMessageBox QPushButton:hover { background: #D66C20; }
QMessageBox QPushButton:pressed { background: #B85F1C; }
QToolTip { background: #FFFFFF; color: #333333; border: 1px solid #EBE7E1;
    border-radius: 8px; padding: 4px 8px; font-size: 11px; }
QMenu { background: #FFFFFF; color: #302C28; border: 1px solid #E0E0E0;
    border-radius: 10px; padding: 4px; }
QMenu::item { padding: 6px 18px; border-radius: 8px; }
QMenu::item:selected { background: #FFF3E8; color: #0C0C0C; }
QMenu::separator { height: 1px; background: #EBE7E1; margin: 4px 8px; }
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background: #FFFFFF; color: #302C28; border: 1px solid #E0E0E0;
    border-radius: 9px; padding: 5px 9px; }
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus,
QDoubleSpinBox:focus, QComboBox:focus { border-color: #E77926; }
QLineEdit:disabled, QPlainTextEdit:disabled, QTextEdit:disabled { color: #A7A09A; }
QComboBox QAbstractItemView { background: #FAFAFA; color: #302C28;
    border: 1px solid #E0E0E0; border-radius: 10px; padding: 4px; outline: 0; }
QComboBox QAbstractItemView::item { min-height: 28px; padding: 4px 12px;
    margin: 2px 6px; border-radius: 8px; }
QComboBox QAbstractItemView::item:selected { background: #FFF3E8; color: #0C0C0C; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 0; }
QScrollBar::handle:vertical { background: #DCD5CE; border-radius: 5px; min-height: 28px; }
QScrollBar::handle:vertical:hover { background: #B9A896; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QScrollArea#PageScroll QScrollBar:vertical { background: transparent; width: 10px; margin: 2px 0; }
QScrollArea#PageScroll QScrollBar::handle:vertical { background: #DCD5CE; border-radius: 5px; min-height: 28px; }
QScrollArea#PageScroll QScrollBar::handle:vertical:hover { background: #B9A896; }
QScrollArea#InnerScroll QScrollBar:vertical { background: transparent; width: 8px; margin: 2px 0; }
QScrollArea#InnerScroll QScrollBar::handle:vertical { background: #DCD5CE; border-radius: 4px; min-height: 28px; }
QScrollArea#InnerScroll QScrollBar::handle:vertical:hover { background: #B9A896; }
"""


# 深色弹层三段与浅色 `DIALOG_QSS_LIGHT` 同构（P4）：选中态走 accent_tint 浅纱而不是
# $selection 深蓝，两模式保持同一品牌关系。注释不写进样式表字符串，理由见上面那段。
# 滚动条契约（trainflow 任务一，参考包 GUIDE §8）：只画 thumb——无轨道（add/sub-page
# 透明）、无箭头（add/sub-line 归零）、无横向条（两套模板都不再声明 horizontal 规则；
# 仍需要横向滚动的表格/文本框走原生观感，两个滚动容器横向一律 policy 关闭）。页面级
# 10px / 列表级 8px 两档由 controls.PageScroll / controls.InnerScroll 的 objectName
# 圈定，thumb 最小长保持 28px，hover 用 scrollbar_hover 角色；浅色模板同结构同值源。
_APP_QSS_TEMPLATE = Template("""
QToolTip { background: $tooltip_bg; color: $tooltip_text; border: 1px solid $border;
    border-radius: 8px; padding: 4px 8px; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 0; }
QScrollBar::handle:vertical { background: $scrollbar; border-radius: 5px; min-height: 28px; }
QScrollBar::handle:vertical:hover { background: $scrollbar_hover; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QScrollArea#PageScroll QScrollBar:vertical { background: transparent; width: 10px; margin: 2px 0; }
QScrollArea#PageScroll QScrollBar::handle:vertical { background: $scrollbar; border-radius: 5px; min-height: 28px; }
QScrollArea#PageScroll QScrollBar::handle:vertical:hover { background: $scrollbar_hover; }
QScrollArea#InnerScroll QScrollBar:vertical { background: transparent; width: 8px; margin: 2px 0; }
QScrollArea#InnerScroll QScrollBar::handle:vertical { background: $scrollbar; border-radius: 4px; min-height: 28px; }
QScrollArea#InnerScroll QScrollBar::handle:vertical:hover { background: $scrollbar_hover; }
QMenu { background: $bg_alt; color: $text; border: 1px solid $border;
    border-radius: 10px; padding: 4px; }
QMenu::item { padding: 6px 18px; border-radius: 8px; }
QMenu::item:selected { background: $selection; color: $text_strong; }
QMenu::separator { height: 1px; background: $border; margin: 4px 8px; }
QHeaderView::section { background: $surface; color: $text_soft; border: 0; border-bottom: 1px solid $border; }
QTableView, QTreeView, QListView { background: $surface; color: $text; alternate-background-color: $surface_alt;
    gridline-color: $border; border-radius: 10px; }
QTableView::item:selected, QTreeView::item:selected, QListView::item:selected { background: $selection; color: $text_strong; }
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background: $bg_alt; color: $text; border: 1px solid $border; border-radius: 9px; padding: 5px 9px; }
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {
    border: 1px solid $accent; }
QLineEdit:disabled, QPlainTextEdit:disabled, QTextEdit:disabled { color: $text_disabled; }
QComboBox QAbstractItemView { background: $bg_alt; color: $text; border: 1px solid $border;
    border-radius: 10px; padding: 4px; outline: 0; }
QComboBox QAbstractItemView::item { min-height: 28px; padding: 4px 12px;
    margin: 2px 6px; border-radius: 8px; }
QComboBox QAbstractItemView::item:selected { background: $accent_tint; color: $text_strong; }
QPushButton { background: $surface; color: $text; border: 1px solid $border; border-radius: 10px;
    padding: 6px 14px; }
QPushButton:hover { background: $surface_alt; border-color: $accent; }
QPushButton:pressed { background: $bg_alt; }
QPushButton:pressed { background: $bg_alt; }
QPushButton:disabled { color: $text_disabled; border-color: $border_soft; }
QPushButton:focus { border-color: $accent; }
QTabWidget::pane { border: 1px solid $border; border-radius: 10px; }
QTabBar::tab { background: $bg_alt; color: $text_soft; padding: 7px 16px;
    border: 1px solid $border; border-radius: 8px; }
QTabBar::tab:selected { background: $surface; color: $text_strong; }
QProgressBar { background: $bg_alt; border: 1px solid $border; border-radius: 8px; text-align: center;
    color: $text; }
QProgressBar::chunk { background: $accent; border-radius: 7px; }
QGroupBox { border: 1px solid $border; border-radius: 12px; margin-top: 12px; padding-top: 10px; }
QGroupBox::title { color: $text_soft; subcontrol-origin: margin; left: 10px; padding: 0 4px; }
QCheckBox, QRadioButton, QLabel { color: $text; background: transparent; }
QSplitter::handle { background: $border; }
QToolTip { font-size: 11px; }
QMessageBox { background: $surface; }
QMessageBox QLabel { color: $text; background: transparent; }
QMessageBox QPushButton { background: $accent; color: $on_accent; border: 0; border-radius: 10px;
    padding: 6px 14px; min-width: 72px; }
QMessageBox QPushButton:hover { background: $accent_hover; }
QDialog { background: $bg; }
QInputDialog QLabel, QFileDialog QLabel { color: $text; }
""")


# --- 三档按钮（A2）与浅色结构层（A1） --------------------------------------------
# 三档在浅色与夜间都各补齐 :hover/:pressed/:disabled/:focus 四态，挂在应用级样式表里；
# 页面级样式表对同一属性的声明仍然优先（Qt 按来源论优先级），所以已自绘样式的页面
# 在拆掉自己的重复声明之前不受影响——B 波迁移时页面只留 setObjectName。
# 焦点环一律 2px，padding 按 focus_ring() 的补偿值减 1，聚焦不改 sizeHint。
_RING_PAD = focus_ring()[1]
_TIER_TOKENS = dict(
    r_control=radius("control"),
    pad_v=space("s"), pad_h=space("l"), ghost_h=space("m"),
    pad_v1=space("s") - _RING_PAD, pad_h1=space("l") - _RING_PAD,
    ghost_h1=space("m") - _RING_PAD,
    ring=focus_ring()[0], ring_deep=focus_ring(TIER_PRIMARY)[0],
)

_TIER_QSS_DARK_TEMPLATE = Template("""
QPushButton#primary { background: $accent; color: $on_accent; border: 1px solid $accent;
    border-radius: %(r_control)dpx; padding: %(pad_v)dpx %(pad_h)dpx; }
QPushButton#primary:hover { background: $accent_hover; border-color: $accent_hover; }
QPushButton#primary:pressed { background: $accent_pressed; border-color: $accent_pressed; }
QPushButton#primary:disabled { background: $surface_high; color: $text_disabled; border-color: $border_soft; }
QPushButton#primary:focus { border: 2px solid $on_accent; padding: %(pad_v1)dpx %(pad_h1)dpx; }
QPushButton#secondary { background: $surface; color: $text; border: 1px solid $border_strong;
    border-radius: %(r_control)dpx; padding: %(pad_v)dpx %(pad_h)dpx; }
QPushButton#secondary:hover { background: $accent_tint_strong; border-color: $accent; color: $accent_text; }
QPushButton#secondary:pressed { background: $surface_alt; border-color: $accent_pressed; }
QPushButton#secondary:disabled { background: $surface_soft; color: $text_disabled; border-color: $border_soft; }
QPushButton#secondary:focus { border: 2px solid $accent; padding: %(pad_v1)dpx %(pad_h1)dpx; }
QPushButton#ghost { background: transparent; color: $text; border: 1px solid transparent;
    border-radius: %(r_control)dpx; padding: %(pad_v)dpx %(ghost_h)dpx; }
QPushButton#ghost:hover { background: $accent_tint; color: $accent_text; }
QPushButton#ghost:pressed { background: $accent_tint_strong; }
QPushButton#ghost:disabled { background: transparent; color: $text_disabled; }
QPushButton#ghost:focus { border: 2px solid $accent; padding: %(pad_v1)dpx %(ghost_h1)dpx; }
""" % _TIER_TOKENS)

# APP_QSS 的结构段（padding/圆角/四态骨架）在浅色下同样挂起：此前浅色只有消息框与
# tooltip，页面没写的 :hover/:pressed/:disabled/:focus 只能各页自己补，深色反而有
# 全局兜底。颜色沿用各页现行浅色字面量。
BUTTON_SKELETON_LIGHT = """
QPushButton { background: #FFFFFF; color: #33302D; border: 1px solid #E9E5DF;
    border-radius: %(r_control)dpx; padding: %(pad_v)dpx %(pad_h)dpx; }
QPushButton:hover { background: #FFF3E8; border-color: #E77926; }
QPushButton:pressed { background: #F6D5BC; border-color: #B85F1C; }
QPushButton:disabled { background: #E6E6E6; color: #9E9E9E; border-color: #E6E6E6; }
QPushButton:focus { %(ring)s; padding: %(pad_v1)dpx %(pad_h1)dpx; }
""" % _TIER_TOKENS

TIER_QSS_LIGHT = """
QPushButton#primary { background: #E77926; color: #FFFFFF; border: 1px solid #E77926;
    border-radius: %(r_control)dpx; padding: %(pad_v)dpx %(pad_h)dpx; }
QPushButton#primary:hover { background: #D66C20; border-color: #D66C20; }
QPushButton#primary:pressed { background: #C7651E; border-color: #C7651E; }
QPushButton#primary:disabled { background: #E6E6E6; color: #9E9E9E; border-color: #E6E6E6; }
QPushButton#primary:focus { %(ring_deep)s; padding: %(pad_v1)dpx %(pad_h1)dpx; }
QPushButton#secondary { background: @glass(control); color: #33302D; border: 1px solid @glass-border-strong;
    border-radius: %(r_control)dpx; padding: %(pad_v)dpx %(pad_h)dpx; }
QPushButton#secondary:hover { border-color: #E77926; color: #B85F1C; }
QPushButton#secondary:pressed { background: #FFF3E8; border-color: #E77926; }
QPushButton#secondary:disabled { background: transparent; border-color: #E6E6E6; color: #9E9E9E; }
QPushButton#secondary:focus { %(ring)s; padding: %(pad_v1)dpx %(pad_h1)dpx; }
QPushButton#ghost { background: transparent; color: #33302D; border: 1px solid transparent;
    border-radius: %(r_control)dpx; padding: %(pad_v)dpx %(ghost_h)dpx; }
QPushButton#ghost:hover { background: #FFF3E8; border-color: #FFF3E8; color: #B85F1C; }
QPushButton#ghost:pressed { background: #F6E3CE; border-color: #F6E3CE; }
QPushButton#ghost:disabled { background: transparent; border-color: transparent; color: #9E9E9E; }
QPushButton#ghost:focus { %(ring)s; padding: %(pad_v1)dpx %(ghost_h1)dpx; }
""" % _TIER_TOKENS

# 浅色应用级样式表的**未展开**版本：身份基线直接展开；非基线浅色皮肤则先按角色换色、
# 最后再展开 @glass（与深色同一顺序，避免把材质终值当普通字面量二次映射）。
_APP_QSS_LIGHT_TEMPLATE = DIALOG_QSS_LIGHT + BUTTON_SKELETON_LIGHT + TIER_QSS_LIGHT
APP_QSS_LIGHT = _expand_glass(_APP_QSS_LIGHT_TEMPLATE, MODE_LIGHT)

# Tokyo Night 的最终应用级样式表：与多主题改造前逐字节一致（回归红线）。
TIER_QSS_DARK = _TIER_QSS_DARK_TEMPLATE.substitute(DARK)
APP_QSS = _APP_QSS_TEMPLATE.substitute(DARK) + TIER_QSS_DARK

_DARK_APP_QSS_CACHE: dict[str, str] = {}


def _theme_app_qss(spec: ThemeSpec) -> str:
    """当前主题的应用级样式表（Fusion palette + 全局 QSS）。"""
    if spec.identity:
        return APP_QSS_LIGHT
    if spec.name == MODE_DARK:
        return APP_QSS
    if spec.is_dark:
        cached = _DARK_APP_QSS_CACHE.get(spec.name)
        if cached is None:
            cached = _APP_QSS_TEMPLATE.substitute(spec.roles) + _TIER_QSS_DARK_TEMPLATE.substitute(spec.roles)
            _DARK_APP_QSS_CACHE[spec.name] = cached
        return cached
    # 浅色皮肤：先按角色重映射，最后展开 @glass（顺序与深色一致）。
    return themed_qss(spec.name, _APP_QSS_LIGHT_TEMPLATE)


def progress_qss(height: int | None = None) -> str:
    """QProgressBar 的统一皮肤（浅色字面量 + 材质占位符，经 ``apply_style`` 接管深色）。

    全仓原先 5 处各自声明、圆角与 chunk 色各自漂移；收进这里后页面不再自写进度条样式。
    ``height`` 是轨道高度（外形尺寸，不是间距档位），不传则由内容决定。
    """
    chip = radius("chip")
    size = " height: %dpx;" % height if height is not None else ""
    return ("QProgressBar { border: 1px solid @glass-border; border-radius: %dpx;%s"
            " text-align: center; background: #FAFAFA; }\n"
            "QProgressBar::chunk { background: #E77926; border-radius: %dpx; }"
            % (chip, size, chip - 1))


def _capture_snapshots(app: QApplication) -> list:
    """换肤前抓**当前活动窗**一份快照：之后盖在它上面淡出，明暗切换就不会"啪"地跳过去。

    只抓活动窗：换肤淡出的感知主体就是用户眼前的那一个窗。旧实现对每个可见顶层
    整窗 `grab()`，成本随窗口数线性涨，而视野外的窗口淡化了也看不见。
    """
    try:
        from voicepack_ui.motion import allow as motion_allows

        if not motion_allows("theme"):   # 测试进程 / 显式关闭 / 系统"减少动画"都不做
            return []
    except Exception:  # noqa: BLE001 - 动效模块不可用时不拦换肤
        return []
    window = app.activeWindow()
    if window is None or not window.isVisible():
        return []
    if window.width() < 64 or window.height() < 64:
        return []
    try:
        return [(window, window.grab())]
    except RuntimeError:  # 底层窗口正在销毁
        return []


def _fade_snapshots(snapshots: list) -> None:
    """把旧外观淡出（MOTION["theme"]，ease-out），底下就是已经换好的新貌。

    载体是 `snapshot_fade.SnapshotFadeOverlay`，每帧只做一次 `drawPixmap`。旧实现用
    `QGraphicsOpacityEffect` 逐帧驱动 opacity——设计文档 §8.3 明令禁用的形态（强制
    离屏渲染，每帧成本数倍超支）。
    这里**不冻宿主重绘**：冻上就得自己把新貌也画出来（多一次整窗 grab），而祖先
    `updatesEnabled=False` 会让窗内任何后代的 `grab()` 返回残缺图（实测色簇 12→5）。
    用户关掉动效时快照列表为空，等于无缝切换。
    """
    from voicepack_ui.snapshot_fade import SnapshotFadeOverlay

    for window, old_pixmap in snapshots:
        SnapshotFadeOverlay.fade(window, old_pixmap, MOTION["theme"])


def _live_native_window(window) -> bool:
    """顶层窗口是否仍有可用的原生句柄（不触发任何创建动作）。

    排队中的 ``Show`` 事件可能派发给「QWidget 包装对象仍有效、platform window
    已经销毁」的窗口：实测 ``destroy(True, True)`` 之后 ``isValid(w)`` 与
    ``isWindow()`` 依旧为真，只有 ``windowHandle()`` 变成 ``None``。旧实现只验
    ``shiboken6.isValid``，于是继续调 ``winId()``；后者会强制重建已释放的 C++
    平台对象，产生原生 0xC0000005，``except Exception`` 拦不住（全量测试长进程
    在 2500+ 项后复现）。注意 ``WA_NativeWindow`` 在 offscreen 平台 show 之后
    仍是 False，不能当判据。
    """
    if not isValid(window) or not isinstance(window, QWidget):
        return False
    try:
        handle = window.windowHandle()
    except RuntimeError:
        return False
    return handle is not None and isValid(handle)


def _native_window_id(window) -> int | None:
    """安全取出 HWND；native 句柄缺失或已失效时返回 ``None``。

    只从已经存在的 ``QWindow`` 取值，绝不用 ``QWidget.winId()`` 去创建窗口；
    Windows 上再用 ``user32.IsWindow`` 复核，挡住 offscreen 的伪 HWND 与野句柄。
    """
    if not _live_native_window(window):
        return None
    try:
        handle = window.windowHandle()
        if handle is None or not isValid(handle):
            return None
        native_id = int(handle.winId())
    except (RuntimeError, ValueError, TypeError):
        return None
    if native_id <= 0:
        return None
    if sys.platform == "win32":
        try:
            import ctypes

            is_window = ctypes.windll.user32.IsWindow
            is_window.argtypes = [ctypes.c_void_p]
            is_window.restype = ctypes.c_bool
            if not is_window(ctypes.c_void_p(native_id)):
                return None
        except Exception:  # noqa: BLE001 - 无 user32 / 句柄已失效
            return None
    return native_id


def apply_title_bar(window: QWidget, *, dark: bool | None = None) -> None:
    """原生标题栏跟随主题（Win10 1809+ 的 DWM 属性 20）。非 Windows 静默跳过。"""
    handle = _native_window_id(window)
    if handle is None:
        return
    if dark is None:
        dark = is_dark()
    try:
        import ctypes

        value = ctypes.c_int(1 if dark else 0)
        engine = ctypes.windll.dwmapi
        setter = engine.DwmSetWindowAttribute
        setter.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32]
        setter.restype = ctypes.c_long
        # 20 = DWMWA_USE_IMMERSIVE_DARK_MODE；旧系统是 19，两个都试。
        if setter(ctypes.c_void_p(handle), 20, ctypes.byref(value), 4) != 0:
            setter(ctypes.c_void_p(handle), 19, ctypes.byref(value), 4)
    except Exception:  # noqa: BLE001 - 非 Windows / 老系统 / 无 DWM
        pass


def _apply_titlebars(app: QApplication) -> None:
    for widget in app.topLevelWidgets():
        if widget.isWindow():
            apply_title_bar(widget)


class TitleBarThemeFilter(QObject):
    """顶层窗口每次显示时把标题栏刷成当前主题（新建窗口也能跟上）。"""

    def eventFilter(self, watched, event):  # noqa: N802 - Qt override
        # 排队中的 Show 事件可能在 platform window 销毁之后才派发；此时
        # isValid() 仍为真，但 winId() 会解引用已释放的 C++ 平台对象。
        # 先确认 native 句柄仍在，apply_title_bar 内部还会复核一次。
        if (event.type() == QEvent.Type.Show and _live_native_window(watched)
                and watched.isWindow()):
            apply_title_bar(watched)
        return False


_filter: TitleBarThemeFilter | None = None


def install(app: QApplication, mode: str | None = None) -> None:
    """启动时调用：注册嵌入字体、应用保存的主题，并让每个顶层窗口的标题栏跟随。可重复调用（测试/重开窗）。"""
    global _mode, _filter, _light_palette
    load_embedded_fonts()
    # 只在当前还是浅色时抓“浅色 palette”；第二次 install 若已在深色，抓到的是深色，
    # 之后切回浅色会把深色 palette 当成浅色基准应用一遍。
    if _light_palette is None or _mode == MODE_LIGHT:
        _light_palette = QPalette(app.palette())
    spec = theme_spec(mode or load_mode())
    _mode = spec.name
    if _filter is None:
        _filter = TitleBarThemeFilter()
        app.installEventFilter(_filter)
    apply_palette(app)
    _apply_font(app)
    ensure_ui_font(app)
