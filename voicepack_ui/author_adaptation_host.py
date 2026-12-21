"""One nonmodal author window, owned by the current packaging page.

This module performs no package/file inspection. Confirmed FMOD output paths
are cached as input candidates; the existing background worker validates them.
"""
from __future__ import annotations

import copy
import os
import weakref
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QRectF, QTimer, Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QGraphicsBlurEffect, QGraphicsScene, QLabel
from shiboken6 import isValid

from voicepack_backend.ui_i18n import tr


_HOST_ATTRIBUTE = '_vocalis_author_adaptation_host'
_BANK_ATTRIBUTE = '_author_confirmed_bank_candidates'


def _context(project, config):
    """Small in-memory identity; never scan/hash a project or bank here."""
    if not project:
        return None
    return (os.path.normcase(os.path.abspath(os.fspath(project))), copy.deepcopy(config or {}))


def _live(reference):
    value = reference() if reference is not None else None
    return value if value is not None and isValid(value) else None


class _BackgroundBlur(QLabel):
    """Blur a separate snapshot layer, leaving every original effect intact."""
    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName('authorBackgroundBlur')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setScaledContents(True)
        self._blur_scene = QGraphicsScene(self)
        self._blur_item = self._blur_scene.addPixmap(QPixmap())
        effect = QGraphicsBlurEffect()
        effect.setBlurRadius(9)
        effect.setBlurHints(QGraphicsBlurEffect.BlurHint.PerformanceHint)
        self._blur_item.setGraphicsEffect(effect)
        self._parent = weakref.ref(parent)
        self._released = False
        self._snapshot_dpr = None
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self.refresh)
        parent.installEventFilter(self)
        self.setGeometry(parent.rect())
        # The host creates this before mapping the editor. Prepare and show
        # the single static background before the foreground window appears.
        self.refresh()

    def refresh(self):
        parent = _live(self._parent)
        if self._released or parent is None:
            return
        self.hide()  # Never take another snapshot of this snapshot layer.
        self.setGeometry(parent.rect())
        source = parent.grab()
        # Bake the blur once at the actual capture DPR. QLabel resizing then
        # scales pixels; it does not apply a live effect to every paint.
        self._blur_item.setPixmap(source)
        bounds = QRectF(parent.rect())
        self._blur_scene.setSceneRect(bounds)
        blurred = QPixmap(source.size())
        blurred.setDevicePixelRatio(source.devicePixelRatioF())
        blurred.fill(Qt.GlobalColor.transparent)
        painter = QPainter(blurred)
        try:
            self._blur_scene.render(painter, bounds, bounds)
        finally:
            painter.end()
        self.setPixmap(blurred)
        self._snapshot_dpr = parent.devicePixelRatioF()
        if parent.isVisible():
            self.show()
            self.raise_()

    def eventFilter(self, watched, event):
        if not self._released:
            if event.type() == QEvent.Type.Resize:
                self.setGeometry(watched.rect())
                if self._snapshot_dpr is not None and self._snapshot_dpr != watched.devicePixelRatioF():
                    self._refresh_timer.start(120)
            elif event.type() == QEvent.Type.Show:
                self.setGeometry(watched.rect())
                if self._snapshot_dpr is None or self._snapshot_dpr != watched.devicePixelRatioF():
                    self._refresh_timer.start(120)
                else:
                    self.show()
                    self.raise_()
        return False

    def release(self):
        if self._released:
            return
        self._released = True
        self._refresh_timer.stop()
        parent = _live(self._parent)
        if parent is not None:
            parent.removeEventFilter(self)
        self.hide()
        self.deleteLater()


class _AuthorHost(QObject):
    def __init__(self, application):
        super().__init__(application)
        self.window = None
        self._owner = None
        self.context = None
        self.overlay = None
        self._generation = 0
        self._applied_banks = None
        self._closing_request = False
        application.aboutToQuit.connect(self._forget)

    def owner(self):
        return _live(self._owner)

    def _forget(self, generation=None):
        if generation is not None and generation != self._generation:
            return
        overlay, self.overlay = self.overlay, None
        if overlay is not None and isValid(overlay):
            overlay.release()
        self.window = self._owner = self.context = self._applied_banks = None

    def current_window(self):
        if self.window is not None and not isValid(self.window):
            self._forget()
        return self.window

    def close_owned(self, page):
        window = self.current_window()
        if window is None or self.owner() is not page:
            return True
        return self._request_close(window)

    def _request_close(self, window):
        # Save can be asynchronous: False means the caller must stop this
        # close/switch action and retry after the user's save has completed.
        if self._closing_request:
            return False
        self._closing_request = True
        try:
            generation = self._generation
            accepted = bool(window.request_close())
            if accepted:
                self._forget(generation)
            return accepted
        finally:
            self._closing_request = False

    def _banks(self, page):
        cached = getattr(page, _BANK_ATTRIBUTE, None)
        return (copy.deepcopy(cached['files']) if cached and
                cached['context'] == _context(page.project, page.config) else [])

    def _apply_banks(self, page, window):
        rows = self._banks(page)
        if rows == self._applied_banks:
            return
        # A writing/checking editor may refuse this update. Keep it cached,
        # then apply only on the next explicit open/update when it accepts.
        if window.set_package_context(rows) is not False:
            self._applied_banks = copy.deepcopy(rows)

    def open(self, page, factory):
        if self._closing_request:
            return None
        context = _context(page.project, page.config)
        if context is None:
            raise ValueError(tr('请先打开项目。'))
        window = self.current_window()
        if window is not None:
            if self.owner() is page and context == self.context:
                self._apply_banks(page, window)
                window.showNormal() if window.isMinimized() else window.show()
                window.raise_()
                window.activateWindow()
                return window
            if not self._request_close(window):
                return None
        parent = page.window()
        window = factory(page.project, copy.deepcopy(page.config), parent=parent,
                         exporter=page.controller.exporter)
        self._generation += 1
        generation = self._generation
        self.window, self._owner, self.context = window, weakref.ref(page), context
        self._applied_banks = None
        window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        window.closed.connect(lambda: self._forget(generation))
        window.destroyed.connect(lambda *_: self._forget(generation))
        try:
            self._apply_banks(page, window)
            prepare = getattr(window, '_prepare_open', None)
            if callable(prepare):
                prepare()
            self.overlay = _BackgroundBlur(parent)
            window.show()
            window.raise_()
            window.activateWindow()
        except Exception:
            self._forget(generation)
            window.deleteLater()
            raise
        return window


def _host():
    application = QApplication.instance()
    if application is None:
        raise RuntimeError('Author adaptation requires the existing QApplication')
    host = getattr(application, _HOST_ATTRIBUTE, None)
    if host is None or not isValid(host):
        host = _AuthorHost(application)
        setattr(application, _HOST_ATTRIBUTE, host)
    return host


def open_author_adaptation(page, window_factory=None):
    if window_factory is None:
        from .author_adaptation_window import AuthorAdaptationWindow
        window_factory = AuthorAdaptationWindow
    return _host().open(page, window_factory)


def prepare_author_close(page):
    """A veto leaves the main producer and the author's draft untouched."""
    return _host().close_owned(page)


def author_context_change_allowed(page, newproject, config):
    host = _host()
    if (host.owner() is page and host.current_window() is not None
            and _context(newproject, config) != host.context):
        return host.close_owned(page)
    return True


def update_author_banks(page, result):
    """Cache only successful explicit FMOD outputs; no disk lookup or hashing."""
    if (not isinstance(result, dict) or result.get('operation') != 'fmod_build'
            or result.get('status') != 'succeeded' or result.get('cancelled')):
        return False
    outputs = result.get('outputs')
    if not isinstance(outputs, (list, tuple)) or not outputs:
        return False
    rows, seen = [], set()
    for value in outputs:
        if not isinstance(value, (str, os.PathLike)):
            return False
        path = Path(value)
        if not path.is_absolute() or path.suffix.casefold() != '.bank':
            return False
        key = os.path.normcase(os.path.abspath(os.fspath(path)))
        if key in seen:
            continue
        seen.add(key)
        rows.append({'path': str(path), 'relative_path': path.name})
    if not rows or _context(page.project, page.config) is None:
        return False
    setattr(page, _BANK_ATTRIBUTE, {'context': _context(page.project, page.config),
                                  'files': copy.deepcopy(rows)})
    host = _host()
    window = host.current_window()
    if window is not None and host.owner() is page and host.context == _context(page.project, page.config):
        host._apply_banks(page, window)
    return True
