"""Small, determinate project completion display for the audio-only workbench.

The caller supplies verified counts.  This widget neither scans projects nor
interprets an unavailable check as an unfinished audio item.
"""
from __future__ import annotations

from voicepack_backend.ui_i18n import tr

from PySide6.QtCore import Property, QEasingCurve, QPropertyAnimation, QRectF, Qt
from PySide6.QtGui import QLinearGradient, QPainter, QPainterPath
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from . import motion
from voicepack_ui import theme


class _CompletionTrack(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._fraction = 0.0
        self.setFixedHeight(7)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def _get_fraction(self):
        return self._fraction

    def _set_fraction(self, value):
        self._fraction = min(1.0, max(0.0, float(value)))
        self.update()

    fraction = Property(float, _get_fraction, _set_fraction)

    def paintEvent(self, event):  # noqa: N802 - Qt API
        if self.width() < 1:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(0, 0, self.width(), self.height())
        path = QPainterPath()
        path.addRoundedRect(rect, 3.5, 3.5)
        painter.fillPath(path, theme.qcolor("#EEEAE4"))
        if self._fraction > 0:
            painter.setClipPath(path)
            fill = QRectF(0, 0, rect.width() * self._fraction, rect.height())
            gradient = QLinearGradient(0, 0, max(1.0, fill.width()), 0)
            gradient.setColorAt(0, theme.qcolor("#F1AD6A"))
            gradient.setColorAt(1, theme.qcolor("#E77926"))
            painter.fillRect(fill, gradient)


class ProjectCompletionBar(QWidget):
    """A finite, interruptible count transition; text always shows real counts.

    ``unknown`` is part of ``total``, not an additional number of slots.  Pending
    checks suppress the exact percentage rather than depicting unknown slots as
    failures.  The filled part then represents only proven completed items.
    """

    def __init__(self, parent=None, *, animate: bool | None = None):
        super().__init__(parent)
        self.completed = self.total = self.unknown = 0
        self.checking = True
        self.message = ""
        self._animate = animate
        self._target = 0.0
        self.setObjectName("projectCompletionBar")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(100)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        line = QHBoxLayout()
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(8)
        self.summary_label = QLabel(tr('项目成品 · 尚未核验'), self)
        self.summary_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.summary_label.setMinimumWidth(0)
        theme.apply_style(self.summary_label,
                          "color:#655D54;font-size:%dpx;" % theme.font_size("caption"))
        self.percent_label = QLabel("—", self)
        self.percent_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        theme.apply_style(self.percent_label,
                          "color:#B9672C;font-size:%dpx;font-weight:600;" % theme.font_size("caption"))
        line.addWidget(self.summary_label, 1)
        line.addWidget(self.percent_label)
        layout.addLayout(line)
        self.track = _CompletionTrack(self)
        layout.addWidget(self.track)
        self.animation = QPropertyAnimation(self.track, b"fraction", self)
        self.animation.setDuration(180)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.setAccessibleName(tr('项目成品完成度'))

    def set_snapshot(self, completed: int, total: int, unknown: int = 0,
                     checking: bool = False, message: str = "") -> None:
        if any(isinstance(value, bool) or not isinstance(value, int)
               for value in (completed, total, unknown)):
            raise ValueError(tr('完成数、总数和待核验数必须是整数。'))
        if min(completed, total, unknown) < 0 or completed + unknown > total:
            raise ValueError(tr('项目完成度计数不一致。'))
        self.completed, self.total, self.unknown = completed, total, unknown
        self.checking, self.message = bool(checking), str(message)
        pending = self.checking or self.unknown > 0
        if self.checking and completed == 0:
            summary = tr('项目成品 · 核验中')
        elif self.checking:
            summary = tr('项目成品 {completed}/{total} · 核验中', completed=completed, total=total)
        elif self.unknown:
            summary = tr('项目成品 {completed}/{total} · {unknown}项待核验', completed=completed, total=total, unknown=unknown)
        else:
            summary = tr('项目成品 {value0}/{value1}', value0=completed, value1=total)
        if not total and not self.checking:
            summary = tr('项目成品 · 尚无条目')
        percentage = "—" if pending or not total else f"{completed / total:.1%}"
        self.summary_label.setText(summary)
        self.percent_label.setText(percentage)
        details = "\n".join(value for value in (summary, self.message,
            tr('进度条仅显示已核验完成项；待核验项不计为未完成。') if pending else "") if value)
        self.setToolTip(details)
        self.summary_label.setToolTip(details)
        self.setAccessibleDescription(details)
        target = completed / total if total else 0.0
        self.animation.stop()
        self._target = target
        enabled = motion.animations_enabled() if self._animate is None else self._animate
        if enabled and self.isVisible() and abs(self.track.fraction - target) > 0.000001:
            self.animation.setStartValue(self.track.fraction)
            self.animation.setEndValue(target)
            self.animation.start()
        else:
            self.track.fraction = target

    def hideEvent(self, event):  # noqa: N802 - Qt API
        self.animation.stop()
        self.track.fraction = self._target
        super().hideEvent(event)
