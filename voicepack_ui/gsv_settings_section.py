"""A presentation-only disclosure for the existing native synthesis widgets.

The original settings widget stays alive while collapsed: draft values, model
selection, reference cards and session ownership are never recreated here.
"""
from __future__ import annotations

from voicepack_backend.ui_i18n import tr

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QSize, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QToolButton, QVBoxLayout, QWidget

from voicepack_ui import theme
from voicepack_ui.motion import animations_enabled


# 分节披露行的页面级样式（原属对面共享主题表，合并后由本模块自带）：
# 折叠钮是无边框左对齐的节标题，摘要行是弱一档的说明文字；深色由 apply_style 映射。
SECTION_STYLE = """
QWidget#synthesisSettingsSection QToolButton#sectionDisclosure { text-align:left; border:0;
    background:transparent; font-weight:%(w_section)d; padding:%(pad_xs)dpx 2px; }
QWidget#synthesisSettingsSection QLabel#sectionSummary { color:#8B7E70; font-size:%(f_caption)dpx; }
""" % dict(
    w_section=theme.font_weight("section"), f_caption=theme.font_size("caption"),
    pad_xs=theme.space("xs"),
)


class SynthesisSettingsSection(QWidget):
    expandedChanged = Signal(bool)

    def __init__(self, content, parent=None, *, title=None, expanded=True):
        super().__init__(parent)
        self.setObjectName("synthesisSettingsSection")
        theme.apply_style(self, SECTION_STYLE)
        self.content = content
        self._content_height = None
        self._expanded = bool(expanded)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        self.toggle = QToolButton(self)
        self.toggle.setObjectName("sectionDisclosure")
        self.toggle.setText(tr('合成设置') if title is None else title)
        self.toggle.setCheckable(True)
        self.toggle.setChecked(self._expanded)
        self.toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.toggle.toggled.connect(self.setExpanded)
        header.addWidget(self.toggle)
        self.summary = QLabel(tr('模型、参考与参数'), self)
        self.summary.setObjectName("sectionSummary")
        self.summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        header.addWidget(self.summary, 1)
        layout.addLayout(header)
        self.body = QWidget(self)
        self.body.setObjectName("synthesisSettingsBody")
        body_layout = QVBoxLayout(self.body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)
        body_layout.addWidget(content)
        layout.addWidget(self.body)
        self.animation = QPropertyAnimation(self.body, b"maximumHeight", self)
        self.animation.setDuration(160)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.finished.connect(self._finish)
        self._sync_header()
        if not self._expanded:
            self.body.setMaximumHeight(0)
            self.body.hide()

    def isExpanded(self):
        return self._expanded

    def setContentHeight(self, height):
        """Accept a responsive viewport budget without changing open state."""
        self._content_height = max(0, int(height)) if height is not None else None
        if self._expanded and self.animation.state() != QPropertyAnimation.State.Running:
            self.body.setMaximumHeight(self._target_height())

    def _target_height(self):
        return self._content_height if self._content_height is not None else max(0, self.content.sizeHint().height())

    def _sync_header(self):
        self.toggle.setArrowType(Qt.ArrowType.DownArrow if self._expanded else Qt.ArrowType.RightArrow)
        self.toggle.setAccessibleName(tr('合成设置，{value0}', value0=(tr("收起") if self._expanded else tr("展开"))))
        self.toggle.setToolTip(tr('收起设置，释放音轨空间') if self._expanded else tr('展开现有模型、参考音频与合成参数'))

    def setExpanded(self, expanded):
        expanded = bool(expanded)
        if expanded == self._expanded:
            return
        self.animation.stop()
        start = self.body.height() if self.body.isVisible() else 0
        self._expanded = expanded
        self.toggle.setChecked(expanded)
        self._sync_header()
        if expanded:
            self.body.show()
        end = self._target_height() if expanded else 0
        if animations_enabled() and self.isVisible():
            self.body.setMaximumHeight(start)
            self.animation.setStartValue(start)
            self.animation.setEndValue(end)
            self.animation.start()
        else:
            self.body.setMaximumHeight(end)
            self._finish()
        self.expandedChanged.emit(expanded)

    def _finish(self):
        self.body.setVisible(self._expanded)
        if self._expanded:
            self.body.setMaximumHeight(self._target_height() if self._content_height is not None else 16777215)
        else:
            self.body.setMaximumHeight(0)
        self.updateGeometry()

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        return QSize(0, self.toggle.sizeHint().height() + (5 if self._expanded else 0))
