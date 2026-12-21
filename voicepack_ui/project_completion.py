"""Read-only bridge from an existing project to the shared completion monitor.

The bridge only loads saved settings and mappings in the existing thread pool.
It never initializes a language, creates a project record or consults model jobs.
"""
from __future__ import annotations

from voicepack_backend.ui_i18n import tr

import copy
import threading
import uuid
from pathlib import Path

from PySide6.QtCore import (QCoreApplication, QEvent, QObject, QRunnable,
                            QThreadPool, QTimer, Qt, Signal)
from PySide6.QtWidgets import QWidget

from voicepack_backend import product_context
from .tool_export_completion import ToolExportCompletionMonitor


class _LoadSignals(QObject):
    finished = Signal(str, int, object, str)


class _Load(QRunnable):
    def __init__(self, generation, project, config):
        super().__init__()
        self.identifier, self.generation = uuid.uuid4().hex, generation
        self.project, self.config = project, config
        self.cancelled = threading.Event()
        # Parentless signal object remains owned by the runnable until it ends.
        self.signals = _LoadSignals()

    def run(self):
        result, error = None, ''
        try:
            if not self.cancelled.is_set():
                result = product_context.load_product_context(self.project, self.config, self.cancelled)
        except Exception as exc:
            error = str(exc)
        try:
            self.signals.finished.emit(self.identifier, self.generation, result, error)
        except RuntimeError:
            pass  # The owning page may have been destroyed during a read.


class ProjectCompletionBinding(QObject):
    """Observe only the visible page's current project and production language.

    ``set_context(project, config)`` accepts the existing descriptor with its
    ``language`` overridden by the active air-production language, if needed.
    Callbacks receive the monitor snapshot shape; no audio/task state is counted.
    """
    changed = Signal(object)

    def __init__(self, parent: QWidget, *, callback=None, bar=None):
        if not isinstance(parent, QWidget):
            raise TypeError(tr('项目完成度必须由页面控件持有'))
        super().__init__(parent)
        self._page, self._callback, self._bar = parent, callback, bar
        self._context, self._active = None, None
        self._generation, self._jobs = 0, {}
        self._refresh_pending, self._disposed = False, False
        self.pool = QThreadPool.globalInstance()
        self.monitor = ToolExportCompletionMonitor(self, include_gsv=True, include_air=True)
        self.monitor.changed.connect(self._monitor_changed)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._launch)
        self.snapshot = self._empty(checking=False)
        parent.installEventFilter(self)
        parent.destroyed.connect(self._dispose)
        app = QCoreApplication.instance()
        if app is not None and hasattr(app, 'applicationStateChanged'):
            app.applicationStateChanged.connect(self._application_state)

    @staticmethod
    def _empty(*, checking, error=''):
        return {'completed': {}, 'total': 0, 'incomplete': {}, 'unknown': {},
                'errors': {'context': error} if error else {}, 'checking': checking}

    def set_context(self, project, config):
        context = ((Path(project).resolve(), copy.deepcopy(config))
                   if project is not None and config else None)
        if context == self._context:
            self.refresh()
            return
        self.stop()
        self._context = context
        self._publish(self._empty(checking=bool(self._context)))
        if self._context and self._page.isVisible():
            self.refresh()

    def refresh(self):
        if self._disposed or self._context is None or not self._page.isVisible():
            return
        if self._active:
            self._refresh_pending = True
            return
        if not self.timer.isActive():
            self.timer.start(0)

    def stop(self):
        """Cancel reads/watches; retain context so showing the page can resume."""
        self._generation += 1
        self.timer.stop()
        self._refresh_pending, self._active = False, None
        for job in self._jobs.values():
            job.cancelled.set()
        self.monitor.stop()

    def eventFilter(self, watched, event):  # noqa: N802 - Qt API
        if watched is self._page:
            if event.type() in (QEvent.Type.Show, QEvent.Type.ShowToParent):
                self.refresh()
            elif event.type() == QEvent.Type.Hide:
                self.stop()
        return super().eventFilter(watched, event)

    def _application_state(self, state):
        if state == Qt.ApplicationState.ApplicationActive:
            self.refresh()

    def _dispose(self, *_args):
        self._disposed = True
        self._callback = self._bar = None
        self.stop()

    def _launch(self):
        if self._disposed or self._active or not self._context or not self._page.isVisible():
            return
        project, config = self._context
        job = _Load(self._generation, project, copy.deepcopy(config))
        job.signals.finished.connect(self._loaded, Qt.ConnectionType.QueuedConnection)
        self._jobs[job.identifier], self._active = job, job.identifier
        state = copy.deepcopy(self.snapshot)
        state['checking'] = True
        self._publish(state)
        self.pool.start(job)

    def _loaded(self, identifier, generation, result, error):
        job = self._jobs.pop(identifier, None)
        if (self._disposed or generation != self._generation or job is None or
                identifier != self._active or not self._page.isVisible()):
            return
        self._active = None
        if self._refresh_pending:
            self._refresh_pending = False
            self.timer.start(0)
            return
        if error or result is None:
            self.monitor.stop()
            self._publish(self._empty(checking=False, error=error or tr('项目完成度读取已取消')))
            return
        settings, rows, config = result
        self.monitor.set_context(job.project, settings, rows, config)

    def _monitor_changed(self, snapshot):
        if not self._disposed and self._context and self._page.isVisible():
            self._publish(snapshot)

    def _publish(self, snapshot):
        if self._disposed:
            return
        self.snapshot = copy.deepcopy(snapshot)
        if self._bar is not None:
            done, total = len(snapshot['completed']), snapshot['total']
            unknown = max(0, total - done - len(snapshot['incomplete']))
            messages = list(snapshot.get('errors', {}).values())
            messages += list(snapshot.get('unknown', {}).values())[:3]
            message = '\n'.join(messages)
            self._bar.set_snapshot(done, total, unknown, snapshot['checking'], message)
            if not total and messages and not snapshot['checking']:
                # A missing mapping is not a verified empty project.
                self._bar.summary_label.setText(tr('项目成品 · 尚未初始化／待核验'))
        self.changed.emit(copy.deepcopy(snapshot))
        if self._callback is not None:
            self._callback(copy.deepcopy(snapshot))
