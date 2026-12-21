"""Animated dashboard card with code-drawn icons and no external assets."""

from voicepack_backend.ui_i18n import tr, localize_message

import math

from PySide6.QtCore import Property, QEasingCurve, QPointF, QPropertyAnimation, QRectF, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from voicepack_ui.card_config import CardConfig


def _blend(start: QColor, end: QColor, amount: float) -> QColor:
    return QColor(
        round(start.red() + (end.red() - start.red()) * amount),
        round(start.green() + (end.green() - start.green()) * amount),
        round(start.blue() + (end.blue() - start.blue()) * amount),
    )


class FeatureCard(QWidget):
    clicked = Signal(str)

    def __init__(self, config: CardConfig, animations_enabled: bool, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self.animations_enabled = animations_enabled
        self._intro_offset = 12.0 if animations_enabled else 0.0
        self._hover_progress = 0.0
        self._fade_progress = 0.0 if animations_enabled else 1.0
        self._hovered = False
        self._pressed = False
        self.setMinimumSize(250, 190)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(tr(config.title))
        self.setAccessibleDescription(tr(config.description))
        self.setToolTip({"project": tr('创建并管理GSV制作项目'), "tools": tr('导入音频，逐槽编辑与导出'),
                         "settings": tr('个人资料与主页链接')}.get(
            config.id, tr('该功能将在后续阶段实现')))

        self._intro_animation = QPropertyAnimation(self, b"introOffset", self)
        self._intro_animation.setDuration(180)
        self._intro_animation.setStartValue(12.0)
        self._intro_animation.setEndValue(0.0)
        self._intro_animation.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._fade_animation = QPropertyAnimation(self, b"fadeProgress", self)
        self._fade_animation.setDuration(160)
        self._fade_animation.setStartValue(0.0)
        self._fade_animation.setEndValue(1.0)
        self._fade_animation.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._hover_animation = QPropertyAnimation(self, b"hoverProgress", self)
        self._hover_animation.setDuration(150)
        self._hover_animation.setEasingCurve(QEasingCurve.Type.OutCubic)

    @Property(float)
    def introOffset(self) -> float:  # noqa: N802 - Qt property name
        return self._intro_offset

    @introOffset.setter
    def introOffset(self, value: float) -> None:  # noqa: N802 - Qt property name
        self._intro_offset = value
        self.update()

    @Property(float)
    def hoverProgress(self) -> float:  # noqa: N802 - Qt property name
        return self._hover_progress

    @hoverProgress.setter
    def hoverProgress(self, value: float) -> None:  # noqa: N802 - Qt property name
        self._hover_progress = value
        self.update()

    @Property(float)
    def fadeProgress(self) -> float:  # noqa: N802 - Qt property name
        return self._fade_progress

    @fadeProgress.setter
    def fadeProgress(self, value: float) -> None:  # noqa: N802 - Qt property name
        self._fade_progress = value
        self.update()

    def _card_rect(self) -> QRectF:
        lift = 3 * self._hover_progress if self.animations_enabled else 0
        return QRectF(10, 8 + self._intro_offset - lift, max(0, self.width() - 20), max(0, self.height() - 22))

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt naming convention
        super().paintEvent(event)
        if self._fade_progress <= 0:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setOpacity(self._fade_progress)
        rect = self._card_rect()
        primary = self.config.id == "project"
        scale = min(1.24, max(0.9, min(rect.width() / 460, rect.height() / 300)))

        # Neutral, low-contrast layers keep the shadow off the pink spectrum.
        painter.setPen(Qt.PenStyle.NoPen)
        for spread in range(5, 0, -1):
            shadow = rect.adjusted(-spread, -spread, spread, spread)
            shadow.translate(0, 2 + self._hover_progress)
            painter.setBrush(QColor(61, 54, 47, round(2 + self._hover_progress)))
            painter.drawRoundedRect(shadow, 15 + spread, 15 + spread)

        base = QColor("#FFFFFF")
        hover = QColor("#FFFCF9")
        fill = _blend(base, hover, self._hover_progress)
        border = _blend(
            QColor("#E9E5DF"),
            QColor("#EFA46A"),
            self._hover_progress,
        )
        if self._pressed:
            fill = QColor("#FFF0E1")
            border = QColor("#E77926")
        if self.hasFocus():
            border = QColor("#E77926")
        painter.setPen(QPen(border, 1.6 if self.hasFocus() else 1))
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, 15, 15)

        padding = 24 * scale
        icon_size = 44 * scale
        icon_box = QRectF(rect.left() + padding, rect.top() + padding, icon_size, icon_size)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#FFE9D5") if primary else QColor("#F7F4F0"))
        painter.drawRoundedRect(icon_box, 11, 11)
        self._draw_icon(painter, icon_box, QColor("#C66B2B") if primary else QColor("#8A7668"))

        text_left = rect.left() + padding
        text_width = rect.width() - 106 * scale
        font = painter.font()
        font.setPixelSize(round(22 * scale))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#2D2925"))
        title = QFontMetrics(font).elidedText(tr(self.config.title), Qt.TextElideMode.ElideRight, round(text_width))
        title_top = rect.top() + rect.height() * 0.5 - 6 * scale
        painter.drawText(
            QRectF(text_left, title_top, text_width, 32 * scale),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            title,
        )

        font.setPixelSize(round(13 * scale))
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QColor("#766F68"))
        painter.drawText(
            QRectF(text_left, title_top + 37 * scale, text_width, 38 * scale),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
            tr(self.config.description),
        )

        arrow_color = QColor("#C66B2B") if primary or self._hover_progress > 0 else QColor("#A69A90")
        painter.setPen(QPen(arrow_color, 1.8 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        end = QPointF(rect.right() - 27 * scale, rect.bottom() - 35 * scale)
        painter.drawLine(QPointF(end.x() - 18 * scale, end.y()), end)
        painter.drawLine(QPointF(end.x() - 7 * scale, end.y() - 7 * scale), end)
        painter.drawLine(QPointF(end.x() - 7 * scale, end.y() + 7 * scale), end)

    def _draw_icon(self, painter: QPainter, box: QRectF, color: QColor) -> None:
        painter.save()
        painter.translate(box.left(), box.top())
        painter.scale(box.width() / 44, box.height() / 44)
        painter.setPen(QPen(color, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        x, y = 0, 0

        if self.config.icon == "folder":
            path = QPainterPath()
            path.moveTo(x + 10, y + 17)
            path.lineTo(x + 10, y + 13)
            path.lineTo(x + 19, y + 13)
            path.lineTo(x + 23, y + 17)
            path.lineTo(x + 34, y + 17)
            path.lineTo(x + 34, y + 32)
            path.lineTo(x + 10, y + 32)
            path.closeSubpath()
            painter.drawPath(path)
            painter.drawLine(QPointF(x + 10, y + 21), QPointF(x + 34, y + 21))
        elif self.config.icon == "sliders":
            for line_y, knob_x in ((15, 19), (22, 28), (29, 16)):
                painter.drawLine(QPointF(x + 10, y + line_y), QPointF(x + 34, y + line_y))
                painter.setBrush(QColor("#FFFFFF"))
                painter.drawEllipse(QPointF(x + knob_x, y + line_y), 3, 3)
                painter.setBrush(Qt.BrushStyle.NoBrush)
        elif self.config.icon == "waveform":
            for line_x, half_height in ((13, 5), (19, 11), (25, 8), (31, 13)):
                painter.drawLine(
                    QPointF(x + line_x, y + 22 - half_height),
                    QPointF(x + line_x, y + 22 + half_height),
                )
        elif self.config.icon == "gear":
            center = QPointF(x + 22, y + 22)
            painter.drawEllipse(center, 10, 10)
            painter.drawEllipse(center, 3, 3)
            for angle in range(0, 360, 45):
                radians = math.radians(angle)
                painter.drawLine(
                    QPointF(center.x() + 13 * math.cos(radians), center.y() + 13 * math.sin(radians)),
                    QPointF(center.x() + 16 * math.cos(radians), center.y() + 16 * math.sin(radians)),
                )
        painter.restore()

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt naming convention
        super().enterEvent(event)
        self._set_hovered(self._card_rect().contains(event.position()))

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt naming convention
        super().mouseMoveEvent(event)
        self._set_hovered(self._card_rect().contains(event.position()))

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt naming convention
        super().leaveEvent(event)
        self._set_hovered(False)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt naming convention
        if event.button() == Qt.MouseButton.LeftButton and self._card_rect().contains(event.position()):
            self._pressed = True
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt naming convention
        if event.button() == Qt.MouseButton.LeftButton and self._pressed:
            self._pressed = False
            self.update()
            if self._card_rect().contains(event.position()):
                self.clicked.emit(self.config.id)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt naming convention
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit(self.config.id)
            event.accept()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802 - Qt naming convention
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:  # noqa: N802 - Qt naming convention
        super().focusOutEvent(event)
        self.update()

    def _set_hovered(self, hovered: bool) -> None:
        if self._hovered == hovered:
            return
        self._hovered = hovered
        if not self.animations_enabled:
            self._hover_progress = 1.0 if hovered else 0.0
            self.update()
            return
        self._hover_animation.stop()
        self._hover_animation.setStartValue(self._hover_progress)
        self._hover_animation.setEndValue(1.0 if hovered else 0.0)
        self._hover_animation.start()

    def start_intro(self, delay_ms: int) -> None:
        if self.animations_enabled:
            QTimer.singleShot(delay_ms, self._begin_intro)

    def _begin_intro(self) -> None:
        self._intro_animation.start()
        self._fade_animation.start()
