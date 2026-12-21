"""Local-only avatar display and a small, non-destructive square crop editor.

These widgets accept decoded images.  File selection, decoding and persistence
belong to the settings page so cancelling this editor never changes a file.
"""
from __future__ import annotations

from voicepack_backend.ui_i18n import tr, localize_message

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QKeyEvent, QMouseEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QSizePolicy, QSlider, QVBoxLayout, QWidget,
)

from .controls import ActionButton


class AvatarWidget(QWidget):
    """A circular presentation of a square image, or a neutral person glyph."""

    def __init__(self, parent=None, *, diameter: int = 88):
        super().__init__(parent)
        self._diameter = max(40, diameter)
        self._image = QImage()
        self.setMinimumSize(40, 40)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(tr('个人头像'))

    def sizeHint(self):
        return QSize(self._diameter, self._diameter)

    def set_image(self, image: QImage | None):
        self._image = image.copy() if image is not None and not image.isNull() else QImage()
        self.setAccessibleDescription(tr('默认头像') if self._image.isNull() else tr('自定义头像'))
        self.update()

    def image(self) -> QImage | None:
        return None if self._image.isNull() else self._image.copy()

    def paintEvent(self, event):  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        side = min(self.width(), self.height()) - 2
        circle = QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side)
        path = QPainterPath()
        path.addEllipse(circle)
        painter.setClipPath(path)
        painter.fillRect(circle, QColor("#F4EADF"))
        if not self._image.isNull():
            source_side = min(self._image.width(), self._image.height())
            source = QRectF((self._image.width() - source_side) / 2,
                            (self._image.height() - source_side) / 2,
                            source_side, source_side)
            painter.drawImage(circle, self._image, source)
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#B49B85"))
            painter.drawEllipse(QRectF(circle.left() + side * .36, circle.top() + side * .22,
                                       side * .28, side * .28))
            painter.drawEllipse(QRectF(circle.left() + side * .20, circle.top() + side * .57,
                                       side * .60, side * .56))
        painter.setClipping(False)
        painter.setPen(QPen(QColor("#E7DCD0"), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(circle)


class _SquareCropView(QWidget):
    """Keep the square stationary; dragging pans the original beneath it.

    The centre is stored in source pixels, so resizing the dialog preserves the
    selection instead of accidentally treating display pixels as source pixels.
    """

    def __init__(self, image: QImage, parent=None):
        super().__init__(parent)
        self._image = image.copy()
        self._zoom = 1.0
        self._center = QPointF(image.width() / 2, image.height() / 2)
        self._drag_pos: QPointF | None = None
        self.setMinimumSize(220, 220)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setAccessibleName(tr('头像裁剪区域'))
        self.setAccessibleDescription(tr('拖动图像调整位置，缩放后仍保留方形选区。方向键可微调。'))

    def sizeHint(self):
        return QSize(380, 310)

    def crop_rect(self) -> QRectF:
        side = max(1.0, min(self.width(), self.height()) - 32.0)
        return QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side)

    def _scale(self) -> float:
        return self.crop_rect().width() * self._zoom / max(1, min(self._image.width(), self._image.height()))

    def _clamp_center(self):
        half = min(self._image.width(), self._image.height()) / (2 * self._zoom)
        self._center.setX(max(half, min(self._image.width() - half, self._center.x())))
        self._center.setY(max(half, min(self._image.height() - half, self._center.y())))

    def image_rect(self) -> QRectF:
        scale = self._scale()
        center = self.crop_rect().center()
        return QRectF(center.x() - self._center.x() * scale,
                      center.y() - self._center.y() * scale,
                      self._image.width() * scale, self._image.height() * scale)

    def source_crop_rect(self) -> QRectF:
        self._clamp_center()
        side = min(self._image.width(), self._image.height()) / self._zoom
        return QRectF(self._center.x() - side / 2, self._center.y() - side / 2, side, side)

    def zoom(self) -> float:
        return self._zoom

    def set_zoom(self, value: float):
        self._zoom = max(1.0, min(4.0, float(value)))
        self._clamp_center()
        self.update()

    def cropped_image(self) -> QImage:
        result = QImage(256, 256, QImage.Format.Format_ARGB32)
        result.fill(Qt.GlobalColor.transparent)
        painter = QPainter(result)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(QRectF(0, 0, 256, 256), self._image, self.source_crop_rect())
        painter.end()
        return result

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.fillRect(self.rect(), QColor("#F2EFEA"))
        painter.drawImage(self.image_rect(), self._image)
        shade = QPainterPath()
        shade.setFillRule(Qt.FillRule.OddEvenFill)
        shade.addRect(QRectF(self.rect()))
        shade.addRect(self.crop_rect())
        painter.fillPath(shade, QColor(35, 29, 24, 105))
        painter.setPen(QPen(QColor("#FFFEFC"), 1.5))
        painter.drawRect(self.crop_rect())
        if self.hasFocus():
            painter.setPen(QPen(QColor("#E77926"), 1.5))
            painter.drawRect(self.crop_rect().adjusted(-2, -2, 2, 2))

    def mousePressEvent(self, event: QMouseEvent):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent):  # noqa: N802
        if self._drag_pos is not None:
            delta = (event.position() - self._drag_pos) / self._scale()
            self._center -= delta
            self._drag_pos = event.position()
            self._clamp_center()
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent):  # noqa: N802
        directions = {Qt.Key.Key_Left: QPointF(-1, 0), Qt.Key.Key_Right: QPointF(1, 0),
                      Qt.Key.Key_Up: QPointF(0, -1), Qt.Key.Key_Down: QPointF(0, 1)}
        if event.key() in directions:
            self._center += directions[event.key()] * (self.source_crop_rect().width() / 100)
            self._clamp_center()
            self.update()
            event.accept()
            return
        super().keyPressEvent(event)


class SquareCropDialog(QDialog):
    """A short image-only edit.  No file is read, written or changed here."""

    def __init__(self, image: QImage, parent=None):
        if image.isNull() or image.width() < 1 or image.height() < 1:
            raise ValueError('头像图像无法读取')
        super().__init__(parent)
        self._result: QImage | None = None
        self.setWindowTitle(tr('裁剪头像'))
        self.setObjectName("avatarCropDialog")
        self.resize(430, 440)
        self.setMinimumSize(300, 360)
        self.setStyleSheet("QDialog#avatarCropDialog { background:#FAF9F6; }")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        title = QLabel(tr('调整头像'))
        font = title.font()
        font.setPointSizeF(font.pointSizeF() + 3)
        font.setBold(True)
        title.setFont(font)
        layout.addWidget(title)
        hint = QLabel(tr('拖动调整位置，保留方形区域。'))
        hint.setStyleSheet("color:#897C6F;")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.crop_view = _SquareCropView(image, self)
        layout.addWidget(self.crop_view, 1)
        zoom_row = QHBoxLayout()
        zoom_row.addWidget(QLabel(tr('缩放')))
        self.zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.zoom_slider.setRange(100, 400)
        self.zoom_slider.setValue(100)
        self.zoom_slider.setAccessibleName(tr('头像缩放'))
        self.zoom_slider.valueChanged.connect(lambda value: self.crop_view.set_zoom(value / 100))
        zoom_row.addWidget(self.zoom_slider, 1)
        layout.addLayout(zoom_row)
        self.confirm_button = ActionButton(tr('使用此头像'))
        self.confirm_button.setProperty("uiRole", "primary")
        self.confirm_button.clicked.connect(self.accept)
        self.confirm_button.setDefault(True)
        layout.addWidget(self.confirm_button, 0, Qt.AlignmentFlag.AlignRight)

    def result_image(self) -> QImage | None:
        return None if self._result is None else self._result.copy()

    def accept(self):
        self._result = self.crop_view.cropped_image()
        super().accept()

    def reject(self):
        self._result = None
        super().reject()
