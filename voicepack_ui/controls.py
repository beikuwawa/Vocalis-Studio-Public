"""Small keyboard-accessible controls shared by project screens."""

import random

from PySide6.QtCore import (QEasingCurve, QEvent, QPointF, QRectF, QPoint, QSize, Signal,
                            Qt, QVariantAnimation)
from PySide6.QtGui import (QBrush, QColor, QFont, QImage, QLinearGradient, QPainter,
                           QPainterPath, QPen, QPixmap, QRadialGradient, QWheelEvent)
from PySide6.QtWidgets import (
    QAbstractItemView, QAbstractScrollArea, QApplication, QComboBox, QHBoxLayout, QLabel,
    QListView, QMessageBox, QPushButton, QFrame, QScrollArea, QSizePolicy, QSlider,
    QSpinBox, QDoubleSpinBox, QToolButton, QVBoxLayout, QWidget,
)

from voicepack_backend.ui_i18n import tr
from voicepack_ui import motion, theme


class WrappingPathLabel(QLabel):
    """Wrap path separators visually while retaining the original API value/tooltip."""

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self.setText(text)

    def setText(self, text):
        self._plain_text = str(text)
        super().setText(self._plain_text.replace("\\", "\\\u200b").replace("/", "/\u200b"))
        self.setToolTip(self._plain_text)

    def text(self):
        return self._plain_text


class ElidedLabel(QLabel):
    """单行大字标签：按可用宽度做省略，``text()`` 仍返回完整值。

    页头/主值这类 C 位文字不能用 wordWrap（两行会改栅格高度），也不该静默裁切；
    这里统一走 ``elidedText``，完整文本进 tooltip。字体变化时按新 metrics 重算。
    """

    def __init__(self, text="", parent=None, *, mode=Qt.TextElideMode.ElideMiddle):
        super().__init__(parent)
        self._full_text = ""
        self._elide_mode = mode
        self._custom_tooltip = False
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def setText(self, text):  # noqa: N802 - Qt API
        self._full_text = str(text)
        self._custom_tooltip = False
        self._apply_elide()

    def setToolTip(self, text):  # noqa: N802 - Qt API
        """调用方显式设的 tooltip（如「新数据集／尚未选择」）优先于自动全文。"""
        self._custom_tooltip = True
        super().setToolTip(text)

    def text(self):
        """API 值保持完整（调用方拿到的不是省略后的显示文本）。"""
        return self._full_text

    def display_text(self):
        """当前实际画出来的（可能带省略号）文本，供测试/诊断。"""
        return super().text()

    def full_text(self):
        return self._full_text

    def _apply_elide(self):
        width = self.contentsRect().width()
        if width <= 0:
            super().setText(self._full_text)
        else:
            super().setText(self.fontMetrics().elidedText(
                self._full_text, self._elide_mode, width))
        if not self._custom_tooltip:
            super().setToolTip(self._full_text)

    def resizeEvent(self, event):  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._apply_elide()

    def event(self, event):  # noqa: N802 - Qt API
        if event.type() == QEvent.Type.FontChange:
            self._apply_elide()
        return super().event(event)


class ActionButton(QPushButton):
    """A button that activates with Return/Enter as well as Space."""

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt naming convention
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            event.accept()
            return
        super().keyPressEvent(event)


class ScrollSafeComboBox(QComboBox):
    """Wheel the surrounding page, or the open list, without selecting items."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setView(QListView(self))
        self.view().setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.view().setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.view().viewport().installEventFilter(self)
        self.setMaxVisibleItems(8)
        # Use a scrolling item view consistently, including on Windows styles.
        # The parent's existing border and arrow rules still apply.
        theme.apply_style(self, "QComboBox { combobox-popup: 0; }")
        self._forwarding_wheel = False

    def showPopup(self):  # noqa: N802 - Qt API
        super().showPopup()
        # Keep Qt's native popup focus/navigation, constrain only its geometry.
        # This also covers long option labels on small and mixed-DPI screens.
        popup = self.view().window()
        screen = self.screen()
        if screen is None:
            return
        available = screen.availableGeometry().adjusted(4, 4, -4, -4)
        geometry = popup.geometry()
        geometry.setWidth(min(geometry.width(), available.width()))
        geometry.setHeight(min(geometry.height(), available.height()))
        geometry.moveLeft(max(available.left(), min(geometry.left(), available.right() - geometry.width() + 1)))
        geometry.moveTop(max(available.top(), min(geometry.top(), available.bottom() - geometry.height() + 1)))
        popup.setGeometry(geometry)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if (event.type() == QEvent.Type.Wheel
                and watched is self.view().viewport() and self.view().isVisible()):
            horizontal = self.view().horizontalScrollBar()
            vertical = self.view().verticalScrollBar()
            if event.angleDelta().isNull():
                horizontal.setValue(horizontal.value() - event.pixelDelta().x())
                vertical.setValue(vertical.value() - event.pixelDelta().y())
            else:
                # Deliver to the list's scrollbar instead of the combo's private
                # popup handlers, which can reinterpret wheel events as selection.
                use_horizontal = (abs(event.angleDelta().x()) > abs(event.angleDelta().y())
                                  or bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
                target = horizontal if use_horizontal else vertical
                QApplication.sendEvent(target, self._mapped_wheel(target, event))
            event.accept()
            return True
        return super().eventFilter(watched, event)

    @staticmethod
    def _mapped_wheel(target, event: QWheelEvent, *, inside_popup: bool = False) -> QWheelEvent:
        global_position = event.globalPosition()
        if inside_popup:
            # Qt's popup event routing can reject a forwarded event whose
            # original cursor position is still on the combo, outside its list.
            global_position = QPointF(target.mapToGlobal(target.rect().center()))
        local_position = global_position - QPointF(target.mapToGlobal(QPoint()))
        return QWheelEvent(
            local_position, global_position, event.pixelDelta(), event.angleDelta(),
            event.buttons(), event.modifiers(), event.phase(), event.inverted(),
            event.source(), event.pointingDevice(),
        )

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        if self._forwarding_wheel:
            event.accept()
            return
        popup_visible = self.view().isVisible()
        if popup_visible:
            scroll_area = self.view()
        else:
            ancestor = _wheel_scroll_area(self)
            if ancestor is None:
                event.ignore()
                return
            scroll_area = ancestor
        target = scroll_area.viewport()

        # Ignoring a combo's wheel is not enough to scroll its enclosing page.
        # Dispatch once to the appropriate viewport, preserving touchpad data.
        forwarded = self._mapped_wheel(target, event, inside_popup=popup_visible)
        forwarded.ignore()
        self._forwarding_wheel = True
        try:
            QApplication.sendEvent(target, forwarded)
            # Some Windows scroll-area styles ignore pixel-only touchpad events.
            # Their scrollbars and this popup's view both use pixel positions.
            if (not forwarded.isAccepted() and event.angleDelta().isNull()
                    and not event.pixelDelta().isNull()):
                horizontal = scroll_area.horizontalScrollBar()
                vertical = scroll_area.verticalScrollBar()
                horizontal.setValue(horizontal.value() - event.pixelDelta().x())
                vertical.setValue(vertical.value() - event.pixelDelta().y())
        finally:
            self._forwarding_wheel = False
        event.accept()


class _ScrollSafeNumber:
    """A wheel always belongs to the surrounding page, including while focused."""

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        if getattr(self, "_forwarding_wheel", False):
            event.accept()
            return
        ancestor = _wheel_scroll_area(self)
        if ancestor is None:
            event.ignore()
            return
        target = ancestor.viewport()
        forwarded = ScrollSafeComboBox._mapped_wheel(target, event)
        forwarded.ignore()
        self._forwarding_wheel = True
        try:
            QApplication.sendEvent(target, forwarded)
            if not forwarded.isAccepted() and event.angleDelta().isNull() and not event.pixelDelta().isNull():
                ancestor.horizontalScrollBar().setValue(ancestor.horizontalScrollBar().value() - event.pixelDelta().x())
                ancestor.verticalScrollBar().setValue(ancestor.verticalScrollBar().value() - event.pixelDelta().y())
        finally:
            self._forwarding_wheel = False
        event.accept()


class ScrollSafeSpinBox(_ScrollSafeNumber, QSpinBox):
    pass


class ScrollSafeDoubleSpinBox(_ScrollSafeNumber, QDoubleSpinBox):
    pass


class ScrollSafeSlider(_ScrollSafeNumber, QSlider):
    """滚轮属于周围页面，Ctrl+滚轮才改值（A5）。

    只 ``event.ignore()`` 不够——被忽略的事件不会自动滚动外层视口，必须显式转发给
    视口（`_ScrollSafeNumber` 的口径）；自写的 ignore 版本正是差了这一步。
    """

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            QSlider.wheelEvent(self, event)   # Ctrl 按住：滑杆自己的滚轮语义（改值）
            return
        _ScrollSafeNumber.wheelEvent(self, event)  # 其余情况：滚轮归页面


def _wheel_scroll_area(control):
    """Toolbars can explicitly route wheels to a sibling table or scroll area."""
    selected = getattr(control, "wheel_scroll_area", None)
    if isinstance(selected, QAbstractScrollArea):
        return selected
    ancestor = control.parentWidget()
    while ancestor is not None and not isinstance(ancestor, QAbstractScrollArea):
        ancestor = ancestor.parentWidget()
    return ancestor


class PageScroll(QScrollArea):
    """页面级滚动容器（trainflow 任务一，参考包 GUIDE §8.1）：覆盖式滚动条 10px 档。

    档位靠 objectName 圈定：应用级样式表里 ``QScrollArea#PageScroll QScrollBar:vertical``
    是 10px 档（theme.py 两套模板，浅深同步）。透明边框 + widgetResizable + 横向条
    永久关闭（无横向条），viewport 不自填底色，页面底材质才透得出来。sizeHint 故意
    给小（560×380）：内容增高时走滚动而不是把窗口撑大；宿主布局要更大时自行约束
    本容器（GUIDE §8.3 的高度预算归页面管，不归容器管）。
    """

    def __init__(self, content: QWidget | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PageScroll")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.viewport().setAutoFillBackground(False)
        # 吃满布局分配的空间，溢出走滚动——size 策略与「内容不撑大窗口」是一对约定。
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        if content is not None:
            self.setWidget(content)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return QSize(560, 380)


class InnerScroll(QScrollArea):
    """卡内列表滚动容器：覆盖式滚动条 8px 细 thumb 档（参考包 GUIDE §8.1）。

    构造约定与 :class:`PageScroll` 相同，objectName 圈出 QSS 的 8px 档（thumb 圆角 4、
    margin 2px 0，最小长同为本批保持的 28px）。宿主页面必须给固定高度
    （``setFixedHeight``），否则长列表会把整页撑出滚动（GUIDE §8.3）。
    """

    def __init__(self, content: QWidget | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("InnerScroll")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.viewport().setAutoFillBackground(False)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        if content is not None:
            self.setWidget(content)


def _tint(color: QColor, target: QColor, amount: float) -> QColor:
    """向 ``target`` 混 ``amount`` 比例（参考包 trainflow._tint 的 QColor 直收版）。"""
    return QColor(
        round(color.red() + (target.red() - color.red()) * amount),
        round(color.green() + (target.green() - color.green()) * amount),
        round(color.blue() + (target.blue() - color.blue()) * amount),
    )


_GRAIN_TILE: QPixmap | None = None


def _grain_tile() -> QPixmap:
    """2×2 颗粒砖（32×32 透明底，确定性种子）：进程内只烘一次，各徽章共用。"""
    global _GRAIN_TILE
    if _GRAIN_TILE is None:
        image = QImage(32, 32, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        rng = random.Random(23)
        for y in range(0, 32, 2):
            for x in range(0, 32, 2):
                if rng.random() < 0.50:
                    value = 255 if rng.random() < 0.55 else 215
                    speck = QColor(value, value, value, rng.randint(12, 22))
                    for dy in range(2):
                        for dx in range(2):
                            image.setPixelColor(x + dx, y + dy, speck)
        _GRAIN_TILE = QPixmap.fromImage(image)
    return _GRAIN_TILE


class StageBadge(QWidget):
    """阶段徽章（trainflow 任务二，参考包 GUIDE §6）：自绘圆徽章，idle/active/done/error 四态。

    参考包 StageBadge（trainflow.py:174）的落仓改写，取舍如下：
    * 语义色全走 ``theme.qcolor``（浅色字面量钉角色）：淡桃底 #F8E1CD 是本批唯一新
      hex，按任务书 §1 的映射钉进 theme.HEX_ROLES 的 accent_tint（深色落该角色的
      藏蓝纱，编号取 accent_text）；done=success 族、error=danger 族、idle 沿用参考
      包闲置态的 surface_alt/text_soft。
    * 「渐变缓存」升级为**整枚徽章体一张 QPixmap**（不含编号）：键 = (状态, 宽, 高,
      当前主题名)，主题代际（``theme.current()``）一变即失效重烘；paintEvent 只剩
      一次 drawPixmap + 一次矢量 drawText——编号不进缓存，hover/press 缩放下仍锐利。
    * 2×2 噪点保留，但**烘进缓存**：参考包在 paintEvent 里 clip+fillRect 逐帧叠加，
      本实现把它并进缓存烘制，帧成本与无噪点同阶（性能取舍：保留观感、零逐帧成本）。
    * QGraphicsDropShadowEffect 不引入：效果层强制整控件离屏渲染，与本仓设计文档
      §8.3 禁用的 QGraphicsOpacityEffect 同型；软边由外发光径向渐变承担。
    * 白基高光/雾面/内底影是**材质叠加层**（同 theme.GLASS_HIGHLIGHT 的处理方式），
      按明暗两档取值，不是语义色、不进角色表；深色档把高光减半，暗面高光要收着。
    * hover +2px / press −1px 走 QVariantAnimation(OutCubic, MOTION["press"])，
      ``motion.allow("press")`` 为 False（测试进程/系统减少动画/环境开关）时直落终态，
      永不改布局。徽章不是按钮：release 在圆内时发 :attr:`clicked`——任务四的阶段卡
      把它与卡片点击接到同一处（参考包把 on_click 直接传给徽章，同一语义）。
    """

    DIAMETER = 28
    PADDING = 3
    HOVER_PX = 2.0
    PRESS_PX = 1.0
    STATE_NAMES = ("idle", "active", "done", "error")
    # 四态语义色（浅色字面量 → 角色）：(fill, text)。除 #F8E1CD（本批新钉 accent_tint）
    # 外均已在 theme.HEX_ROLES 钉档；深色取值经角色表落到各主题的对应角色。
    _STATE_COLORS = {
        "idle": ("#FAFAFA", "#716B65"),    # surface_alt / text_soft（参考包闲置态）
        "active": ("#F8E1CD", "#B85F1C"),  # accent_tint（淡桃 stage_chip）/ accent_text
        "done": ("#F1F8E9", "#2E7D32"),    # success_tint / success
        "error": ("#FFEBEE", "#C62828"),   # danger_tint / danger
    }

    clicked = Signal()

    def __init__(self, text, state="idle", *, diameter=DIAMETER, padding=PADDING,
                 font_size=None, parent=None):
        super().__init__(parent)
        if state not in self.STATE_NAMES:
            raise ValueError("未知徽章状态：%r（可用：%s）" % (state, "、".join(self.STATE_NAMES)))
        self._text = str(text)
        self._state = state
        self._diameter = int(diameter)
        self._padding = int(padding)
        self._hover = 0.0
        self._press = 0.0
        self._body = None      # 缓存的徽章体 QPixmap（不含编号）
        self._body_key = None  # (状态, 宽, 高, 当前主题名)：任一变化即重烘
        self._font_px = int(theme.font_size("caption") if font_size is None else font_size)
        self._font = self._badge_font()
        # 几何是固定正方形：徽章恒为正圆，所在阶段行永不因 hover/press 重排（GUIDE §6）。
        self.setFixedSize(self._diameter + self._padding * 2, self._diameter + self._padding * 2)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._hover_anim.valueChanged.connect(lambda value: self._set_factor("hover", value))
        self._press_anim = QVariantAnimation(self)
        self._press_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._press_anim.valueChanged.connect(lambda value: self._set_factor("press", value))
        theme.on_theme_changed(self.theme_changed)

    # --- 状态与缓存 ----------------------------------------------------------------

    @property
    def state(self) -> str:
        return self._state

    def set_state(self, state: str) -> None:
        if state not in self.STATE_NAMES:
            raise ValueError("未知徽章状态：%r（可用：%s）" % (state, "、".join(self.STATE_NAMES)))
        if state == self._state:
            return
        self._state = state
        self._body = None  # 状态在缓存键里：直接丢，等下一次 paint 重烘
        self.update()

    def set_text(self, text: str) -> None:
        self._text = str(text)
        self.update()  # 编号不进缓存，直接重画即可

    def text(self) -> str:
        return self._text

    def theme_changed(self, _mode: str) -> None:
        """主题代际变化：丢缓存重烘，数字体按新字体链重建。
        经 on_theme_changed 弱引用登记，控件销毁自动剪除。"""
        self._font = self._badge_font()
        self._body = None
        self.update()

    def _badge_font(self) -> QFont:
        # 派生自本控件继承到的字体链：从旧 _font 取会在换肤换字体链后钉住旧族。
        font = QFont(self.font())
        font.setPixelSize(self._font_px)
        font.setWeight(QFont.Weight.Bold)
        return font

    def _state_colors(self) -> tuple:
        fill_hex, text_hex = self._STATE_COLORS[self._state]
        return theme.qcolor(fill_hex), theme.qcolor(text_hex)

    def _set_factor(self, key: str, value) -> None:
        setattr(self, "_" + key, float(value))
        self.update()

    def _run_factor(self, name: str, target: float) -> None:
        """hover/press 因子统一入口：动效门放行才补间，否则直落终态（unittest 恒直落）。"""
        anim = getattr(self, "_" + name + "_anim")
        anim.stop()
        if motion.allow("press"):
            anim.setDuration(theme.MOTION["press"])
            anim.setStartValue(getattr(self, "_" + name))
            anim.setEndValue(float(target))
            anim.start()
            return
        self._set_factor(name, target)

    # --- 事件 ----------------------------------------------------------------------

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt override
        self._run_factor("hover", 1.0)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt override
        self._run_factor("hover", 0.0)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton:
            self._run_factor("press", 1.0)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton:
            self._run_factor("press", 0.0)
            if self.rect().contains(event.position().toPoint()):
                self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    # --- 绘制 ----------------------------------------------------------------------

    def _body_pixmap(self) -> QPixmap:
        """徽章体缓存（不含编号）：键含当前主题名，主题代际/状态/尺寸任一变化即重烘。"""
        key = (self._state, self.width(), self.height(), theme.current())
        if self._body is not None and self._body_key == key:
            return self._body
        ratio = self.devicePixelRatioF()
        pixmap = QPixmap(max(1, round(self.width() * ratio)), max(1, round(self.height() * ratio)))
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self._paint_body(painter)
        painter.end()
        self._body = pixmap
        self._body_key = key
        return pixmap

    def _paint_body(self, p: QPainter) -> None:
        """烘制徽章体：外发光、线性填充、左上高光、雾面、噪点、内底影、细边。

        渐变只在本方法（= 缓存重烘）里创建，paintEvent 不再 new 渐变——GUIDE §6 第 2 条
        的缓存要求按「整枚烘成 QPixmap」落实。
        """
        dark = theme.is_dark()
        fill, _ink = self._state_colors()
        side = float(min(self.width(), self.height()) - self._padding * 2)
        base = QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side)
        center = base.center()

        # 外发光：fill 同族低透明径向（参考包 alpha 32/14），软边替代被否决的阴影效果层。
        glow_inner = QColor(fill)
        glow_inner.setAlpha(32 if self._state == "active" else 14)
        glow_clear = QColor(glow_inner)
        glow_clear.setAlpha(0)
        glow = QRadialGradient(center, self.width() * 0.5)
        glow.setColorAt(0.0, glow_clear)
        glow.setColorAt(0.82, glow_inner)
        glow.setColorAt(1.0, glow_clear)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(glow)
        p.drawEllipse(QRectF(self.rect()))

        # 线性填充：顶部 22% 白混 → 56% 基色 → 底部微深（磨砂配方，非塑料球）。
        fill_top = _tint(fill, QColor(Qt.GlobalColor.white), 0.22)
        fill_grad = QLinearGradient(base.left(), base.top(),
                                    base.left() + side * 0.28, base.bottom())
        fill_grad.setColorAt(0.0, fill_top)
        fill_grad.setColorAt(0.56, fill)
        fill_grad.setColorAt(1.0, fill.darker(101))
        p.setBrush(fill_grad)
        p.drawEllipse(base)

        # 左上径向高光：最大 alpha 浅色 72 / 深色 36，不是纯白镜面。
        highlight_alpha = 36 if dark else 72
        highlight = QRadialGradient(center.x() - side * 0.10, center.y() - side * 0.12, side * 0.90)
        highlight.setColorAt(0.0, QColor(255, 252, 246, highlight_alpha))
        highlight.setColorAt(0.55, QColor(255, 252, 246, highlight_alpha // 3))
        highlight.setColorAt(1.0, QColor(255, 252, 246, 0))
        p.setBrush(highlight)
        p.drawEllipse(base)

        # 雾面薄纱 + 2×2 噪点（clip 圆内，砖在进程级缓存）。
        p.setBrush(QColor(255, 252, 247, 16))
        p.drawEllipse(base)
        path = QPainterPath()
        path.addEllipse(base)
        p.save()
        p.setClipPath(path)
        p.fillRect(base, QBrush(_grain_tile()))
        p.restore()

        # 内侧底部阴影：参考包的暖棕（浅色）；深色用中性黑并加重一档。
        inner_tone = QColor(0, 0, 0) if dark else QColor(66, 50, 28)
        inner_clear = QColor(inner_tone)
        inner_clear.setAlpha(0)
        inner_bottom = QColor(inner_tone)
        inner_bottom.setAlpha(46 if dark else 30)
        inner = QLinearGradient(0, base.top(), 0, base.bottom())
        inner.setColorAt(0.0, inner_clear)
        inner.setColorAt(0.88, inner_clear)
        inner.setColorAt(1.0, inner_bottom)
        p.fillPath(path, inner)

        # 细边：与 fill 同族，浅色压深、深色提亮（darker 在深色底上会隐身）。
        border = QColor(fill).lighter(150) if dark else QColor(fill).darker(136)
        border.setAlpha(96 if self._state == "active" else 112)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(border, 1.0, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawEllipse(base)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        body = self._body_pixmap()
        # hover +2px / press −1px：以圆心为原点缩放，圆恒为正圆、行布局永不重排。
        scale = 1.0 + (self.HOVER_PX * self._hover - self.PRESS_PX * self._press) / self._diameter
        center = QPointF(self.width() / 2, self.height() / 2)
        painter.save()
        painter.translate(center)
        painter.scale(scale, scale)
        painter.translate(-center)
        painter.drawPixmap(QPointF(0, 0), body)
        painter.setPen(QPen(self._state_colors()[1]))
        painter.setFont(self._font)
        painter.drawText(QRectF(0, 0, self.width(), self.height()),
                         Qt.AlignmentFlag.AlignCenter, self._text)
        painter.restore()
        painter.end()


class _StatusDot(QWidget):
    """7px 实心状态圆点（参考包 GUIDE §9.4「圆点同步变珊瑚色」的自绘件）。

    参考包 scripts/widgets.py 的 Dot 落仓版：paintEvent 自绘 + 抗锯齿，不走 QSS——
    颜色由 :class:`StatusChip` 按状态下发（``theme.qcolor`` 已按角色映射），圆点恒为
    实心圆，与所在行底色无关（GUIDE §2.3.7：数据行要安静）。
    """

    SIZE = 7

    def __init__(self, color, parent=None):
        super().__init__(parent)
        self._color = QColor(color)
        self.setFixedSize(self.SIZE, self.SIZE)

    def color(self) -> QColor:
        return self._color

    def set_color(self, color: QColor) -> None:
        if self._color == color:
            return
        self._color = QColor(color)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        painter.drawEllipse(QRectF(0, 0, self.width(), self.height()))


class StatusChip(QWidget):
    """行内状态位（trainflow 任务三，参考包 GUIDE §9.4）：自绘圆点 + 文字，四态。

    语义 =「失败写在原状态位，不新增横幅行」（GUIDE §9.4，用户明确要求）：它就是任务
    历史/结果列表里原有的那一格状态——失败时只把圆点与文字换成砖红（#B4514A，钉
    danger 角色，不用纯红），调用方不得再为失败态另插一行横幅。四态取色：
    success/warning/error 走语义角色（圆点与文字同色），idle 是中性档（圆点 text_dim、
    文字 text_soft，对应等待/跳过/取消这类非结局状态）。恢复语义在调用方：换回原
    状态时颜色随角色表整体重取，原文字由调用方持有（任务六接入恢复清单）。

    颜色全部走 ``theme.qcolor``/``theme.color``：浅色字面量除 #B4514A（本批新 hex）
    外均已在 theme.HEX_ROLES 钉档；主题代际变化经 ``on_theme_changed`` 重取（对齐
    :class:`StageBadge` 惯例，弱引用登记、控件销毁自动剪除）。文字 11px/600
    （GUIDE §9.4：失败态文字 11px/600），字号/字重走 theme 令牌。
    """

    STATE_NAMES = ("success", "warning", "error", "idle")

    # 四态语义色（浅色字面量 → 角色）：(圆点, 文字)。#B4514A 是本批唯一新 hex
    # （参考包 failure 砖红，GUIDE §2.1），已钉进 HEX_ROLES 的 danger；深色取值经
    # 角色表落到各主题对应角色，不在此处写字面量（hex 扫描门会拦）。
    _STATE_COLORS = {
        "success": ("#2E7D32", "#2E7D32"),   # success（done=success 角色，同 StageBadge）
        "warning": ("#E65100", "#E65100"),   # warning（活动未完结）
        "error": ("#B4514A", "#B4514A"),     # danger（参考包 failure 砖红）
        "idle": ("#A7A09A", "#716B65"),      # text_dim / text_soft
    }

    def __init__(self, state="idle", text="", parent=None):
        super().__init__(parent)
        if state not in self.STATE_NAMES:
            raise ValueError("未知状态位状态：%r（可用：%s）" % (state, "、".join(self.STATE_NAMES)))
        self._state = state
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(theme.space("xs"))
        self._dot = _StatusDot(Qt.GlobalColor.transparent, self)
        row.addWidget(self._dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self._label = QLabel(str(text), self)
        self._label.setWordWrap(False)
        self._label.setFont(self._meta_font())
        row.addWidget(self._label, 0, Qt.AlignmentFlag.AlignVCenter)
        self._apply_colors()
        theme.on_theme_changed(self.theme_changed)

    # --- 状态与文字 ----------------------------------------------------------------

    @property
    def state(self) -> str:
        return self._state

    def set_state(self, state: str) -> None:
        if state not in self.STATE_NAMES:
            raise ValueError("未知状态位状态：%r（可用：%s）" % (state, "、".join(self.STATE_NAMES)))
        if state == self._state:
            return
        self._state = state
        self._apply_colors()
        self.update()

    def set_text(self, text: str) -> None:
        self._label.setText(str(text))

    def text(self) -> str:
        return self._label.text()

    def theme_changed(self, _mode: str) -> None:
        """主题代际变化：圆点与文字颜色按新主题角色重取，状态字重导出派生字体。
        经 on_theme_changed 弱引用登记，控件销毁自动剪除（无缓存可丢，与
        StageBadge 的丢缓存重烘不同）。"""
        self._apply_colors()
        self._label.setFont(self._meta_font())

    def _meta_font(self) -> QFont:
        # 状态文字 11px/600（GUIDE §9.4）。派生自本控件继承到的字体链：label 自身
        # 已被显式设过字体，再从它取会在换肤换字体链后钉住旧族。
        font = QFont(self.font())
        font.setPixelSize(theme.font_size("meta"))
        font.setWeight(QFont.Weight(theme.font_weight("section")))
        return font

    def _apply_colors(self) -> None:
        dot_hex, text_hex = self._STATE_COLORS[self._state]
        self._dot.set_color(theme.qcolor(dot_hex))
        # 文字颜色走 setStyleSheet 而不是 palette：应用级样式表对 QLabel 的规则会
        # 压过 palette，行内状态色必须自己钉住；theme.color 在浅色返回字面量、
        # 深色返回角色取值。
        self._label.setStyleSheet("color: %s;" % theme.color(text_hex))


# StatusChip 的任务状态口径 → (StatusChip 状态, 文案 key)。共 8 条（任务书任务三：
# 已完成/等待中/失败/已跳过 等 8 条内），en/ja 见 ui_messages.json；idle 承接
# 等待中/已跳过/已取消，warning 承接 进行中/部分完成，error 承接 失败/已中断。
STATUS_CHIP_STATES = {
    "succeeded": ("success", "已完成"),
    "running": ("warning", "进行中"),
    "partial": ("warning", "部分完成"),
    "failed": ("error", "失败"),
    "interrupted": ("error", "已中断"),
    "queued": ("idle", "等待中"),
    "skipped": ("idle", "已跳过"),
    "cancelled": ("idle", "已取消"),
}

# 同义拼写（含 task state 的 failed/error 类）：映射到上表口径，不另占词条。
_STATUS_CHIP_ALIASES = {
    "success": "succeeded", "done": "succeeded", "ok": "succeeded",
    "error": "failed",
    "active": "running",
    "waiting": "queued", "pending": "queued",
    "skip": "skipped",
    "cancel": "cancelled", "canceled": "cancelled",
}


def status_chip_for(state, parent=None):
    """按任务状态造一枚行内状态位（trainflow 任务三的工厂入口）。

    ``state`` 收全仓任务状态口径（succeeded/running/partial/failed/interrupted/
    queued/skipped/cancelled，与 training_workspace 的 task state 枚举同族）与少量
    英文别名；未知状态直接报错，不静默画成灰点——失败态漏报比多报更糟。文案经
    ``tr()`` 现取现译（语言为重启生效偏好，调用期取值即页面语言）。
    """
    key = _STATUS_CHIP_ALIASES.get(str(state), str(state))
    if key not in STATUS_CHIP_STATES:
        raise ValueError("未知状态位状态：%r（可用：%s）"
                         % (state, "、".join(sorted(STATUS_CHIP_STATES))))
    chip_state, source = STATUS_CHIP_STATES[key]
    return StatusChip(chip_state, tr(source), parent=parent)


class EmptyStateArt(QFrame):
    """空态插画：一张排着占位行的卡片 + 一枚橙色文件夹，全部代码绘制，无外部资源。

    放在 controls 而不是首页模块里：首页与制作窗口的空态共用同一张图，从各自模块互引会绕成
    循环依赖（main_window 已经 import project_workspace）。
    """


    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("emptyArt")
        self.setFixedSize(148, 104)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt naming convention
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        body = QRectF(14, 12, self.width() - 28, self.height() - 24)
        painter.setPen(QPen(theme.glass_border_qcolor(strong=True), 1))
        painter.setBrush(theme.glass_qcolor("card"))
        painter.drawRoundedRect(body, theme.radius("row"), theme.radius("row"))

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.qcolor("#E4DCD3"))
        for index in range(3):
            line = QRectF(body.left() + theme.space("l"), body.top() + theme.space("m") + index * 16,
                          body.width() - theme.space("xl") - (0 if index == 2 else 26), 5)
            painter.drawRoundedRect(line, 3, 3)

        # 右下角的橙色文件夹：把视线引向下面的主行动按钮。
        box = QRectF(self.width() - 58, self.height() - 46, 32, 24)
        tile = theme.qcolor("#FFE9D5")
        tile.setAlpha(240)
        painter.setBrush(tile)
        painter.drawRoundedRect(box.adjusted(-9, -9, 9, 9), theme.radius("chip"), theme.radius("chip"))
        painter.setPen(QPen(theme.qcolor("#C66B2B"), 2, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        path = QPainterPath()
        path.moveTo(box.left(), box.top() + 4)
        path.lineTo(box.left(), box.top())
        path.lineTo(box.left() + 8, box.top())
        path.lineTo(box.left() + 11, box.top() + 4)
        path.lineTo(box.right(), box.top() + 4)
        path.lineTo(box.right(), box.bottom())
        path.lineTo(box.left(), box.bottom())
        path.closeSubpath()
        painter.drawPath(path)
        painter.drawLine(QPointF(box.left(), box.top() + 9), QPointF(box.right(), box.top() + 9))


class EmptyState(QWidget):
    """空态三件套：插画 + 一句引导 + 主行动按钮（P2-3）。

    `text_valign` 保留两处已验收空态的原有排布：首页的文案块顶对齐并让提示行吃富余高度，
    落地页的文案块垂直居中。统一成一件组件，但不动这两处的浅色外观。
    """

    def __init__(self, title="", hint="", button_text="", *, art=True, horizontal=True,
                 text_valign="center", parent=None):
        super().__init__(parent)
        self._horizontal = horizontal
        outer = QHBoxLayout(self) if horizontal else QVBoxLayout(self)
        margin = theme.space("l")
        outer.setContentsMargins(margin, margin, margin, margin)
        outer.setSpacing(theme.space("xl"))

        self.art = EmptyStateArt(self) if art else None
        if self.art is not None:
            outer.addWidget(self.art, 0, self._side_alignment(vertical=Qt.AlignmentFlag.AlignVCenter))

        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(theme.space("xs"))
        self.title_label = QLabel(title, self)
        self.title_label.setObjectName("emptyTitle")
        self.hint_label = QLabel(hint, self)
        self.hint_label.setObjectName("emptyHint")
        self.hint_label.setWordWrap(True)
        # 对齐写在标签内部，不写在 addWidget 的 item 对齐上：一旦给了 item 对齐，标签就
        # 按 sizeHint 取宽、不再吃掉整格宽度，长引导语会在句中被裁断（竖排尤其明显）。
        base = (Qt.AlignmentFlag.AlignHCenter if not horizontal else Qt.AlignmentFlag.AlignLeft)
        self.title_label.setAlignment(base | Qt.AlignmentFlag.AlignVCenter)
        self.hint_label.setAlignment(base | (Qt.AlignmentFlag.AlignTop if text_valign == "top"
                                             else Qt.AlignmentFlag.AlignVCenter))
        column.addWidget(self.title_label)
        column.addWidget(self.hint_label, 1 if text_valign == "top" else 0)
        if text_valign == "center":
            column.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        outer.addLayout(column, 1)

        self.button = ActionButton(button_text, self) if button_text else None
        if self.button is not None:
            self.button.setObjectName("primaryAction")
            self.button.setCursor(Qt.CursorShape.PointingHandCursor)
            outer.addWidget(self.button, 0, self._side_alignment(vertical=Qt.AlignmentFlag.AlignVCenter))

    def _side_alignment(self, vertical):
        if self._horizontal:
            return vertical | Qt.AlignmentFlag.AlignLeft
        return Qt.AlignmentFlag.AlignHCenter | vertical


class HelpBadge(QToolButton):
    """帮助角标：把长说明从正文里收出来。悬停看 tooltip，点开看全文，鼠标键盘都拿得到。

    字符用 "?" 加 QSS 圆圈，不用 "ⓘ"：微软雅黑没有 U+24D8，会渲染成豆腐块。
    命中区 24×24、视觉圆圈仍是 18px——多出的每边 3px 用 QSS margin 外扩热区，
    不是间距档位；热区不小于 24px 是可点区的规格下限。
    """

    HIT_SIZE = 24
    VISUAL_SIZE = 18

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._help_text = str(text)
        self.setObjectName("helpBadge")
        self.setText("?")
        self.setAccessibleName("查看说明")
        self.setToolTip(self._help_text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(self.HIT_SIZE, self.HIT_SIZE)
        # 没有 focusPolicy 时 QSS 的 :focus 规则永不生效（默认 NoFocus），键盘看不见落点。
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAutoRaise(True)
        theme.apply_style(self, """
QToolButton#helpBadge { margin: %dpx; border: 1px solid #A7A09A; border-radius: 8px;
    background: transparent; color: #A7A09A; font-size: %dpx; font-weight: %d; }
QToolButton#helpBadge:hover, QToolButton#helpBadge:focus { color: #E77926; border-color: #E77926; }
""" % ((self.HIT_SIZE - self.VISUAL_SIZE) // 2,
       theme.font_size("meta"), theme.font_weight("section")))
        self.clicked.connect(self.show_help)

    def help_text(self):
        return self._help_text

    def set_help_text(self, text):
        self._help_text = str(text)
        self.setToolTip(self._help_text)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt naming convention
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            event.accept()
            return
        super().keyPressEvent(event)

    def show_help(self):
        information_box(self.window(), "说明", self._help_text)


NEXT_STEP_PREFIX = "下一步："


def message_with_next_step(reason, next_step, detail=""):
    """错误正文固定两段：原因原样保留，再补一行可执行的下一步（明细跟在后面）。"""
    body = "%s\n\n%s%s" % (str(reason).strip(), NEXT_STEP_PREFIX, str(next_step).strip())
    if detail:
        body = "%s\n\n%s" % (body, str(detail).strip())
    return body


# 必须走 QMessageBox.warning/.critical 这两个类方法，不要改成"构造 + exec"：
# 全仓有 8 处测试 patch 的就是它们（有的按模块路径 patch，实际打在共享类上，全局生效）。
# 换成显式构造 + exec 后这些 patch 拦不住，离屏测试会卡在模态事件循环里出不来。
def error_box(parent, title, reason, next_step, detail=""):
    return QMessageBox.critical(parent, title, message_with_next_step(reason, next_step, detail))


def warning_box(parent, title, reason, next_step, detail=""):
    return QMessageBox.warning(parent, title, message_with_next_step(reason, next_step, detail))


def warning_choice_box(parent, title, reason, next_step, *, buttons, default, detail=""):
    """双键问询：Yes/No 语义的警告确认，同样必须走 warning 类方法（patch 纪律同上）。

    default 传未按下时的安全默认（如离开确认默认 No）。正文仍是两段式模板。
    """
    return QMessageBox.warning(parent, title, message_with_next_step(reason, next_step, detail),
                               buttons, default)


def information_box(parent, title, text):
    """告知框的单一入口。与 error_box / warning_box 同一理由：必须走 QMessageBox.information
    类方法——测试 patch 的就是类方法，改成"构造 + exec"会让离屏套件卡在模态循环里。"""
    return QMessageBox.information(parent, title, text)
