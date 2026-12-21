"""Audio-only profile of the ordinary project creation wizard."""
from __future__ import annotations

from voicepack_backend.ui_i18n import tr, localize_message

from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QRunnable, QThreadPool, Qt, Signal, Slot
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QWidget

from .create_wizard import CreationWizard
from voicepack_backend.project_store import ProjectError, ProjectStore, ToolProjectDraft


class _CreateSignals(QObject):
    completed = Signal(object, str)


class _CreateToolProject(QRunnable):
    def __init__(self, store, draft, signals):
        super().__init__()
        self.store, self.draft, self.signals = store, draft, signals

    def run(self):
        try:
            self.signals.completed.emit(self.store.create_tool_project(self.draft), "")
        except Exception as exc:
            self.signals.completed.emit(None, str(exc))


class ToolCreationWizard(CreationWizard):
    """Same panel, progress, transitions and fields; no speaker or lyric pages."""

    def __init__(self, backdrop: QPixmap, store: ProjectStore, parent: QWidget,
                 animate: bool = True):
        self._busy = False
        super().__init__(backdrop, store, parent, animate)
        self.setWindowTitle(tr('新建项目'))
        # The job holds this parentless bridge through asynchronous completion,
        # including programmatic destruction of a host window.
        self._signals = _CreateSignals()
        self._signals.completed.connect(self._completed, Qt.ConnectionType.QueuedConnection)

    def _build_pages(self):
        return self._category_page(), self._name_page(), self._language_page()

    def _category_page(self):
        page = super()._category_page()
        page.layout().itemAt(0).widget().setText(tr('选择类别，使用既有触发逐条导入音频；无需模型或合成台词。'))
        self.air_button.setText(tr('空战\n\n65个固定触发，逐条导入音频制作'))
        self.land_button.setText(tr('陆战\n\n1103个槽位，按现有分类逐条制作'))
        return page

    def _language_page(self):
        page = super()._language_page()
        page.layout().itemAt(0).widget().setText(tr('设置项目的制作语种；用于既有音频记录，无需填写合成台词。'))
        self.language_input.setEditable(False)
        self.language_input.installEventFilter(self)
        return page

    def eventFilter(self, watched, event):
        if watched is getattr(self, "language_input", None) and event.type() == QEvent.Type.Wheel:
            event.ignore()
            return True
        return super().eventFilter(watched, event)

    def _steps(self):
        return tr('类别'), tr('项目名称'), tr('制作语种')

    def _step_descriptions(self):
        return (tr('选择空战或陆战的音频制作分类。'), tr('填写项目身份与存储位置。'),
                tr('选择制作语种，完成项目创建。'))

    def _focus_widgets(self):
        return (self.land_button if self.category == "land" else self.air_button,
                self.name_input, self.language_input)

    def _validate_step(self):
        super()._validate_step()
        if self.step_index == 2 and self.language_input.currentText() not in ("zh", "jp", "en"):
            raise ProjectError(tr('请选择中文、日语或英语制作语种。'))

    def _collect_draft(self):
        return ToolProjectDraft(category=self.category, name=self.name_input.text(),
            parent_dir=Path(self.parent_input.text()), language=self.language_input.currentText())

    def _go_next(self):
        if self._busy:
            return
        try:
            self._validate_step()
        except ProjectError as exc:
            self.error_label.setText(localize_message(str(exc)))
            return
        if self.step_index < len(self._steps()) - 1:
            self.step_index += 1
            self._update_step()
            return
        self._busy = True
        self.error_label.clear()
        self._set_editable(False)
        self.next_button.setText(tr('正在创建…'))
        QThreadPool.globalInstance().start(_CreateToolProject(self.store, self._collect_draft(), self._signals))

    def _go_back(self):
        if not self._busy:
            super()._go_back()

    def _set_editable(self, enabled):
        self.pages.setEnabled(enabled)
        self.back_button.setEnabled(enabled and self.step_index > 0)
        self.next_button.setEnabled(enabled)
        self.close_button.setEnabled(enabled)

    @Slot(object, str)
    def _completed(self, path, error):
        self._busy = False
        self._set_editable(True)
        self.next_button.setText(tr('创建项目'))
        if error:
            self.error_label.setText(localize_message(error))
            return
        self._dirty = False
        self.error_label.clear()
        self.created.emit(str(path))

    def confirm_close(self):
        return False if self._busy else super().confirm_close()
