"""Native author editor with a presentation-only, local WebEngine card.

All record/media I/O uses the existing AudioExportCoordinator. The narrow web
bridge only presents JSON; it cannot open files, navigate or execute actions.
"""
from __future__ import annotations

import copy
import json
import time
import uuid
from pathlib import Path

from PySide6.QtCore import (QEasingCurve, QObject, QPropertyAnimation, QRect,
    QTimer, Qt, QUrl, Signal, Slot)
from PySide6.QtGui import QColor, QPainter, QPalette
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QFormLayout, QFrame, QGridLayout,
    QApplication, QHBoxLayout, QLabel, QLineEdit, QListWidget, QMainWindow, QMessageBox,
    QPushButton, QScrollArea, QSizePolicy, QSplitter, QStackedLayout, QStackedWidget, QTextEdit, QVBoxLayout, QWidget)
from shiboken6 import isValid

from voicepack_backend.ui_i18n import tr, localize_message
from voicepack_backend.author_adaptation import (AuthorAdaptationError, HTTP_LINK_FIELDS,
    validate_link_field)
from .controls import ScrollSafeComboBox
from .media_player import AudioPlayer
from .motion import animations_enabled


STYLE = """
QWidget{font-family:"Segoe UI","Microsoft YaHei UI","Microsoft YaHei";}
QWidget#authorSurface,QWidget#authorPage{background:#faf8f5;color:#43392f}
QLabel#authorHeading{font-size:22px;font-weight:600;color:#39342f}
QLabel#authorStatus{color:#9b673e;font-size:12px}
QLabel#authorGroupTitle{font-size:14px;font-weight:600;color:#4c4035}
QLabel#authorFieldTitle{font-size:12px;font-weight:500;color:#817466}
QFrame#authorGroup,QFrame#authorRelated{background:#fff;border:1px solid #e7e0d7;border-radius:11px}
QFrame#authorFooter{border:0;border-top:1px solid #e8e1d8;background:transparent}
QLineEdit,QTextEdit,QListWidget{background:#fffefd;border:1px solid #e0d9d0;border-radius:7px;padding:6px 9px;selection-background-color:#f8ddc5}
QLineEdit{min-height:19px}
QLineEdit:hover,QTextEdit:hover{border-color:#cdbca9}
QLineEdit:focus,QTextEdit:focus{border-color:#e77926;background:#fff}
QCheckBox{spacing:7px;padding:2px 0;color:#65574a}
QPushButton[authorStep="true"]{border:1px solid transparent;background:transparent;padding:7px 12px;color:#958677}
QPushButton[authorStep="true"]:hover{background:#f4eee6;color:#6b5746}
QPushButton[authorStep="true"]:checked{background:#fff0e2;color:#a65b25}
QPushButton[authorStep="true"]:pressed{background:#f9e3cd;color:#915122}
QPushButton[authorStep="true"]:focus{border:1px solid #e77926}
QPushButton[uiRole="primary"]:pressed:enabled{background:#c75f1a;border-color:#c75f1a}
QFrame#authorStepIndicator{background:#e77926;border:0;border-radius:1px}
QSplitter::handle:horizontal{background:transparent;width:16px}
QSplitter::handle:horizontal:hover{background:#f0e7dc}
"""

LANGUAGE_LABELS = {'中':'中文','英':'英语','俄':'俄语','德':'德语','日':'日语',
                   '法':'法语','意':'意大利语','瑞':'瑞典语','西':'西班牙语'}


def _warm_opaque_surface(widget):
    palette = widget.palette()
    palette.setColor(QPalette.ColorRole.Window, QColor('#faf8f5'))
    widget.setPalette(palette)
    widget.setAutoFillBackground(True)
    widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)


class _PreviewBridge(QObject):
    changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._state, self._revision = {}, 0

    @Slot(result=str)
    def snapshot(self):
        return json.dumps({**self._state, '_revision': self._revision, '_reset': True}, ensure_ascii=False)

    def publish(self, value):
        patch = {}
        for key, item in value.items():
            old = self._state.get(key)
            if item == old and key in self._state:
                continue
            if key in ('info', 'labels') and isinstance(old, dict) and isinstance(item, dict):
                patch[key] = {name: field for name, field in item.items()
                    if name not in old or field != old[name]}
                patch[key].update({name: None for name in old if name not in item})
            else:
                patch[key] = item
        patch.update({key: None for key in self._state if key not in value})
        if not patch:
            return
        self._state = copy.deepcopy(value)
        self._revision += 1
        self.changed.emit(json.dumps({**patch, '_revision': self._revision}, ensure_ascii=False))


class _BrowserLifetime(QObject):
    """Keep profile and page alive independently of the editor's Python wrapper.

    A view's destroyed signal does not prove its child page has been destroyed.
    Retire the page first and only schedule profile deletion from page.destroyed.
    The application parent also protects teardown on parent-window destruction.
    """
    def __init__(self, profile, page, view):
        application = QApplication.instance()
        super().__init__(application)
        self.profile, self.page = profile, page
        self._retiring = False
        page.setParent(self)
        profile.setParent(self)
        view.destroyed.connect(self.shutdown)
        page.destroyed.connect(self._page_destroyed)
        profile.destroyed.connect(self._profile_destroyed)
        application.aboutToQuit.connect(self.shutdown)

    def shutdown(self, *_):
        if self._retiring:
            return
        self._retiring = True
        if isValid(self.page):
            self.page.setWebChannel(None)
            self.page.deleteLater()
        else:
            self._page_destroyed()

    def _page_destroyed(self, *_):
        if isValid(self.profile):
            self.profile.deleteLater()
        else:
            self._profile_destroyed()

    def _profile_destroyed(self, *_):
        self.deleteLater()


class _PreviewStatus(QObject):
    """Native failure feedback; never retries or disables the editing form."""
    failed = Signal(str)
    def __init__(self, label, view, page, parent=None):
        super().__init__(parent)
        self.label = label
        self._terminal_detail = ''
        view.loadFinished.connect(self._loaded)
        page.renderProcessTerminated.connect(self._terminated)

    def _loaded(self, success):
        if not success and not self._terminal_detail:
            self._show('loadFinished=false')

    def _terminated(self, status, code):
        self._terminal_detail = f'{status}; code={code}'
        self._show(self._terminal_detail)

    def _show(self, detail):
        if isValid(self.label):
            self.label.setText(tr('卡片预览未能加载，作品资料仍可编辑和保存。')+'\n'+str(detail))
            self.label.show()
            self.failed.emit(str(detail))


class LocalAuthorCard(QWidget):
    """Off-record WebEngine profile, with only four local resources permitted."""
    def __init__(self, parent=None, *, cache_directory=None):
        super().__init__(parent)
        self._cache_directory = cache_directory
        self._closed, self._pending_snapshot = False, None
        self._sent_initial_snapshot = False
        self._initialization_attempted = False
        self._view_ready = self._document_loaded = False
        self._gate_failed = False
        self._load_generation = 0
        self._probe_inflight = False
        self._ready_candidate = None
        self._ready_deadline = None
        self._first_frame_timer = QTimer(self)
        self._first_frame_timer.setInterval(33)
        self._first_frame_timer.timeout.connect(self._probe_first_frame)
        self._reveal_timer = QTimer(self)
        self._reveal_timer.setSingleShot(True)
        self._reveal_timer.setInterval(16)
        self._reveal_timer.timeout.connect(self._reveal_first_frame)
        self.web = self._page = self._profile = self._lifetime = self._bridge = None
        self._publish_timer = QTimer(self)
        self._publish_timer.setSingleShot(True)
        self._publish_timer.setInterval(55)
        self._publish_timer.timeout.connect(self._flush_snapshot)
        self._init_timer = QTimer(self)
        self._init_timer.setSingleShot(True)
        self._init_timer.setInterval(16)
        self._init_timer.timeout.connect(self._initialize_webengine)
        _warm_opaque_surface(self)
        self._stack = QStackedLayout(self)
        self._stack.setContentsMargins(0, 0, 0, 0)
        self._stack.setStackingMode(QStackedLayout.StackingMode.StackAll)
        self._cover_layer = QWidget(self)
        _warm_opaque_surface(self._cover_layer)
        box = QVBoxLayout(self._cover_layer)
        box.setContentsMargins(0, 0, 0, 0)
        self.error_label = QLabel(tr('正在初始化卡片预览…'))
        self.error_label.setTextFormat(Qt.TextFormat.PlainText)
        self.error_label.setWordWrap(True)
        self.error_label.setMinimumWidth(0)
        self.error_label.setStyleSheet('color:#a45f2b;padding:8px;')
        box.addWidget(self.error_label)
        box.addStretch()
        self._stack.addWidget(self._cover_layer)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._closed and not self._initialization_attempted and not self._init_timer.isActive():
            self._init_timer.start()

    def _prepare_surface(self):
        # Inserting WebEngine after the top-level is mapped can replace its
        # native rendering surface (Hide/WinIdChange/Show on this Qt build).
        # Construct that surface while hidden; document/media work stays async.
        if not self._closed and not self._initialization_attempted:
            self._init_timer.stop()
            self._initialize_webengine()

    def _initialize_webengine(self):
        if self._closed or self.web is not None:
            return
        self._initialization_attempted = True
        try:
            self._create_webengine()
        except Exception as exc:
            self.error_label.setText(tr('卡片预览未能加载，作品资料仍可编辑和保存。')+'\n'+str(exc))
            self.error_label.show()

    def _create_webengine(self):
        # QWidget/WebEngine objects remain on the GUI thread. A clear loading
        # state is painted first; initialization is not moved to app startup.
        from PySide6.QtWebEngineCore import (QWebEnginePage, QWebEngineProfile,
            QWebEngineSettings, QWebEngineUrlRequestInterceptor)
        from PySide6.QtWebEngineWidgets import QWebEngineView
        from PySide6.QtWebChannel import QWebChannel
        from voicepack_backend.application_paths import get_app_paths
        assets = Path(__file__).resolve().parent / 'assets' / 'author_adaptation'
        if not (assets / 'index.html').is_file():
            raise ValueError(tr('适配页面资源缺失。'))
        allowed = {QUrl.fromLocalFile(str(assets / name)).toString()
                   for name in ('index.html', 'card.css', 'card.js')}
        main_url = QUrl.fromLocalFile(str(assets / 'index.html'))

        class Guard(QWebEngineUrlRequestInterceptor):
            def interceptRequest(self, request):
                url = request.requestUrl().toString()
                permitted = (url in allowed or url == 'qrc:///qtwebchannel/qwebchannel.js'
                    or url.lower().startswith('data:image/'))
                if not permitted:
                    request.block(True)

        class Page(QWebEnginePage):
            def acceptNavigationRequest(self, url, kind, isMainFrame):
                return url == main_url or url.toString() == 'about:blank'

            def createWindow(self, kind):
                return None

        paths = get_app_paths()
        folder = Path(self._cache_directory) if self._cache_directory else paths.cache_dir / 'author_adaptation'
        paths.ensure_directory(folder)
        self._profile = QWebEngineProfile(self)
        self._profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies)
        self._profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.MemoryHttpCache)
        self._profile.setCachePath(str(folder))
        self._profile.setPersistentStoragePath(str(folder))
        self._guard = Guard(self._profile)
        self._profile.setUrlRequestInterceptor(self._guard)
        self.web = QWebEngineView(self)
        self._page = Page(self._profile)
        self._page.setBackgroundColor(QColor('#faf8f5'))
        self.web.setStyleSheet('background:#faf8f5;')
        self._lifetime = _BrowserLifetime(self._profile, self._page, self.web)
        self._page.settings().setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, False)
        self._page.settings().setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False)
        self._page.settings().setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True)
        self._page.settings().setAttribute(QWebEngineSettings.WebAttribute.PluginsEnabled, False)
        self._channel = QWebChannel(self._page)
        self._bridge = _PreviewBridge(self._channel)
        self._channel.registerObject('preview', self._bridge)
        self._page.setWebChannel(self._channel)
        self.web.setPage(self._page)
        self._status_monitor = _PreviewStatus(self.error_label,self.web,self._page,self)
        self._status_monitor.failed.connect(self._first_frame_failed)
        self.web.loadStarted.connect(self._page_loading)
        self.web.loadFinished.connect(self._page_loaded)
        # StackAll keeps Chromium rendering behind a fixed, opaque surface.
        # Hiding the view itself can throttle its first-frame RAF callbacks.
        self._stack.addWidget(self.web)
        self._stack.setCurrentWidget(self._cover_layer)
        self._cover_layer.raise_()
        self._flush_snapshot()
        self.web.setUrl(main_url)

    def _page_loading(self):
        self._load_generation += 1
        self._document_loaded = self._view_ready = False
        self._gate_failed = False
        self._probe_inflight = False
        self._ready_candidate = None
        self._first_frame_timer.stop()
        self._reveal_timer.stop()
        self._cover_layer.show()
        self._stack.setCurrentWidget(self._cover_layer)
        self._cover_layer.raise_()

    def _page_loaded(self, success):
        if self._closed or self._gate_failed or not success:
            return
        self._document_loaded = True
        self._ready_deadline = None
        self._first_frame_timer.start()

    def _probe_first_frame(self):
        if self._closed or self._view_ready or not self._document_loaded:
            self._first_frame_timer.stop()
            return
        if self._probe_inflight or self._bridge is None or not self._sent_initial_snapshot:
            return
        if self._ready_deadline is None:
            self._ready_deadline = time.monotonic()+5
        if time.monotonic() >= self._ready_deadline:
            self._first_frame_failed('first-card readiness timed out')
            return
        self._probe_inflight = True
        generation, page = self._load_generation, self._page
        page.runJavaScript('JSON.stringify(window.authorCardFirstFrame || null)', 0,
            lambda value: self._first_frame_checked(value, generation, page))

    def _first_frame_checked(self, value, generation, page):
        if not isValid(self) or self._closed or generation!=self._load_generation or page is not self._page:
            return
        self._probe_inflight = False
        try:
            status = json.loads(value) if isinstance(value, str) else None
        except ValueError:
            return
        if not isinstance(status, dict):
            return
        if self._bridge is None or status.get('revision') != self._bridge._revision:
            return
        if status.get('error'):
            self._first_frame_failed(tr('封面预览无法加载'))
        elif (status.get('ready') is True and self._bridge is not None
                and status.get('revision') == self._bridge._revision
                and status.get('width',0)>0 and status.get('height',0)>0):
            self._ready_candidate = (generation, status['revision'])
            self._reveal_timer.start()

    def _reveal_first_frame(self):
        if (self._closed or not self._document_loaded or self._view_ready or self._bridge is None
                or self._ready_candidate != (self._load_generation,self._bridge._revision)):
            return
        self._view_ready = True
        self._first_frame_timer.stop()
        self.error_label.hide()
        self._stack.setCurrentWidget(self.web)
        self._cover_layer.hide()

    def _first_frame_failed(self, detail):
        if self._closed:
            return
        self._load_generation += 1
        self._gate_failed = True
        self._document_loaded = self._view_ready = False
        self._probe_inflight = False
        self._ready_candidate = None
        self._first_frame_timer.stop()
        self._reveal_timer.stop()
        self.error_label.setText(tr('卡片预览未能加载，作品资料仍可编辑和保存。')+'\n'+str(detail))
        self.error_label.show()
        self._cover_layer.show()
        self._stack.setCurrentWidget(self._cover_layer)
        self._cover_layer.raise_()

    def set_snapshot(self, value):
        if not self._closed:
            self._pending_snapshot = value
            if self._bridge is not None and not self._sent_initial_snapshot:
                self._flush_snapshot()  # first real content never waits for input coalescing
            elif not self._publish_timer.isActive():
                self._publish_timer.start()

    def _flush_snapshot(self):
        self._publish_timer.stop()
        if not self._closed and self._bridge is not None and isValid(self._bridge) and self._pending_snapshot is not None:
            self._bridge.publish(self._pending_snapshot)
            self._sent_initial_snapshot = True

    def shutdown(self):
        if self._closed:
            return
        self._closed = True
        self._init_timer.stop()
        self._publish_timer.stop()
        self._first_frame_timer.stop()
        self._reveal_timer.stop()
        self._pending_snapshot = None
        if self.web is not None and isValid(self.web):
            self.web.stop()
            self.web.close()
            self.web.deleteLater()
        if self._lifetime is not None and isValid(self._lifetime):
            self._lifetime.shutdown()  # only page.destroyed can retire profile


class _AudioItems(QWidget):
    changed = Signal()
    audition = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows, self.paths = [], {}
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        self.list = QListWidget()
        self.list.setMaximumHeight(110)
        box.addWidget(self.list)
        bar = QHBoxLayout()
        self.add = QPushButton(tr('添加样音'))
        self.remove = QPushButton(tr('移除'))
        self.play = QPushButton(tr('试听'))
        bar.addWidget(self.add); bar.addWidget(self.remove); bar.addWidget(self.play); bar.addStretch()
        box.addLayout(bar)
        self.add.clicked.connect(self.choose)
        self.remove.clicked.connect(self.drop)
        self.play.clicked.connect(self.audition_current)
        self.list.currentRowChanged.connect(self._buttons)
        self._buttons()

    def set_rows(self, rows, paths=None):
        self.rows = copy.deepcopy(rows or [])
        self.paths = dict(paths or {})
        self.list.clear()
        for item in self.rows:
            self.list.addItem(str(item.get('display_name') or item.get('source_name') or tr('样音')))
        self._buttons()

    def _buttons(self, *_):
        self.add.setEnabled(len(self.rows) < 3)
        self.remove.setEnabled(self.list.currentRow() >= 0)
        self.play.setEnabled(self.list.currentRow() >= 0)

    def choose(self):
        if len(self.rows) >= 3:
            return
        path, _ = QFileDialog.getOpenFileName(self, tr('选择样音'), '', tr('音频文件 (*.wav *.mp3)'))
        if path:
            identifier = uuid.uuid4().hex
            self.rows.append({'id': identifier, 'display_name': Path(path).stem,
                'source_name': Path(path).name, 'source_file': '', 'ext': Path(path).suffix.lower()})
            self.paths[identifier] = path
            self.list.addItem(Path(path).stem)
            self.list.setCurrentRow(len(self.rows)-1)
            self._buttons()
            self.changed.emit()

    def drop(self):
        index = self.list.currentRow()
        if index < 0:
            return
        self.paths.pop(str(self.rows[index].get('id')), None)
        self.rows.pop(index)
        self.list.takeItem(index)
        self._buttons()
        self.changed.emit()

    def audition_current(self):
        index = self.list.currentRow()
        if index >= 0:
            path = self.paths.get(str(self.rows[index].get('id')), '')
            if path:
                self.audition.emit(str(path))


class _Related(QFrame):
    changed = Signal()
    audition = Signal(str)

    def __init__(self, value, parent=None):
        super().__init__(parent)
        self.value = copy.deepcopy(value)
        self.value.setdefault('id', uuid.uuid4().hex)
        self.avatar_input = None
        self.setObjectName('authorRelated')
        box = QVBoxLayout(self)
        form = QFormLayout()
        self.fields = {}
        for key, title in (('name','作品名称'),('description','简介'),('link','作品链接')):
            edit = QLineEdit(str(value.get(key) or ''))
            form.addRow(tr(title), edit)
            edit.textChanged.connect(self.changed)
            self.fields[key] = edit
        box.addLayout(form)
        self.avatar = QPushButton(tr('选择关联作品图片'))
        self.avatar.clicked.connect(self.choose_avatar)
        box.addWidget(self.avatar)
        self.audio = _AudioItems()
        self.audio.set_rows(value.get('preview_audio_files', []))
        self.audio.changed.connect(self.changed)
        self.audio.audition.connect(self.audition)
        box.addWidget(self.audio)

    def choose_avatar(self):
        path, _ = QFileDialog.getOpenFileName(self, tr('选择关联作品图片'), '', tr('图片 (*.png *.jpg *.jpeg *.webp)'))
        if path:
            self.avatar_input = path
            self.avatar.setText(Path(path).name)
            self.changed.emit()

    def info(self):
        return {**self.value, **{key: edit.text() for key, edit in self.fields.items()},
                'preview_audio_files': copy.deepcopy(self.audio.rows)}


class _DeferredAuthorPlayer(QWidget):
    """Create the unchanged shared player only when the media step is used."""
    def __init__(self, factory, parent=None):
        super().__init__(parent)
        self._factory, self._player, self._closed = factory, None, False
        self._attempted = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._ensure_player)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        self._loading = QLabel(tr('正在准备试听…'))
        self._loading.setTextFormat(Qt.TextFormat.PlainText)
        self._loading.setWordWrap(True)
        self._loading.setMinimumWidth(0)
        box.addWidget(self._loading)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._closed and not self._attempted and not self._timer.isActive():
            self._timer.start()

    def _ensure_player(self):
        self._timer.stop()
        if self._closed or self._player is not None:
            return
        self._attempted = True
        try:
            self._player = self._factory()
        except Exception as exc:
            self._loading.setText(tr('试听组件未能加载。')+'\n'+str(exc))
            self._loading.show()
            return
        self.layout().addWidget(self._player)
        self._loading.hide()

    def set_audio(self, *args, **kwargs):
        self._ensure_player()
        if self._player is not None:
            self._player.set_audio(*args, **kwargs)

    def stop(self):
        if self._player is not None:
            self._player.stop()

    def shutdown(self):
        self._closed = True
        self._timer.stop()
        if self._player is not None:
            self._player.shutdown()


class AuthorAdaptationWindow(QMainWindow):
    closed = Signal()
    saved = Signal(object)

    def __init__(self, project, config, parent=None, *, exporter=None, preview_factory=None, player_factory=None):
        super().__init__(parent, Qt.WindowType.Window)
        _warm_opaque_surface(self)
        if exporter is None:
            from .audio_workspace import get_audio_export_coordinator
            exporter = get_audio_export_coordinator()
        self.exporter = exporter
        self.project, self.config = None, {}
        self._context = self._media_generation = self._cover_generation = 0
        self._cover_preview_job = None
        self._cover_pending = False
        self._link_error_status = self._cover_error_status = ''
        self._jobs, self._document, self._baseline, self._media_inputs = {}, {}, {}, {}
        self._profile = self._plan = None
        self._extra_languages, self._extra_tags = [], []
        self._bank_files = []
        self._closing_after_save = self._closed = self._reading = False
        self._closing_after_discard = False
        self._splitter_initialized = False
        self._visual_columns = None
        self._display_columns = None
        self._geometry_timer = QTimer(self)
        self._geometry_timer.setSingleShot(True)
        self._geometry_timer.setInterval(16)
        self._geometry_timer.timeout.connect(self._update_visual_geometry)
        self.setWindowTitle(tr('AimerWT 作品适配'))
        self.resize(1220, 660)
        self.setMinimumSize(860, 600)
        self.setStyleSheet(STYLE)
        self._build(preview_factory or LocalAuthorCard,
            player_factory or (lambda: _DeferredAuthorPlayer(AudioPlayer)))
        self.exporter.signals.finished.connect(self._finished)
        self.exporter.signals.message.connect(self._message)
        self.exporter.signals.progress.connect(self._progress)
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(180)
        self._preview_timer.timeout.connect(self._refresh_media_preview)
        self._draft_timer = QTimer(self)
        self._draft_timer.setSingleShot(True)
        self._draft_timer.setInterval(1000)
        self._draft_timer.timeout.connect(self._save_draft)
        self.set_context(project, config)

    @staticmethod
    def _label(text):
        widget = QLabel(text)
        widget.setTextFormat(Qt.TextFormat.PlainText)
        widget.setWordWrap(True)
        widget.setMinimumWidth(0)
        return widget

    def _build(self, preview_factory, player_factory):
        root = QWidget()
        _warm_opaque_surface(root)
        root.setObjectName('authorSurface')
        self.setCentralWidget(root)
        box = QVBoxLayout(root)
        box.setContentsMargins(22, 16, 22, 14)
        box.setSpacing(12)
        heading = self._label(tr('AimerWT 作品适配'))
        heading.setObjectName('authorHeading')
        box.addWidget(heading)
        self.tabs = []
        self.step_bar = QWidget()
        bar = QHBoxLayout(self.step_bar)
        bar.setContentsMargins(0, 0, 0, 7)
        bar.setSpacing(6)
        for index, title in enumerate(('作品信息','封面与试听','兼容检查')):
            button = QPushButton(tr(title))
            button.setCheckable(True)
            button.setProperty('authorStep', True)
            button.clicked.connect(lambda checked=False, page=index: self._select_page(page))
            bar.addWidget(button)
            self.tabs.append(button)
        bar.addStretch()
        self.step_indicator = QFrame(self.step_bar)
        self.step_indicator.setObjectName('authorStepIndicator')
        self.step_indicator.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._step_animation = QPropertyAnimation(self.step_indicator, b'geometry', self)
        self._step_animation.setDuration(120)
        self._step_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        box.addWidget(self.step_bar)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter = splitter
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(16)
        splitter.splitterMoved.connect(lambda *_: self._geometry_timer.start())
        self.pages = QStackedWidget()
        self.pages.setMinimumWidth(0)
        self.pages.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        splitter.addWidget(self.pages)
        preview_column = QWidget()
        preview_column.setMinimumWidth(300)
        preview_layout = QVBoxLayout(preview_column)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.setSpacing(0)
        self.preview = preview_factory()
        self.preview.setMinimumWidth(300)
        self.preview.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        preview_layout.addWidget(self.preview)
        preview_layout.addStretch()
        splitter.addWidget(preview_column)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        box.addWidget(splitter, 1)
        self.fields = {}
        self._link_errors = {}
        field_widgets = {}
        information, form_box = self._page()
        self.pages.addWidget(information)
        for key, title in (('title','作品名称'),('author','作者'),('version','版本'),('date','更新日期'),
                          ('note','简介'),('full_desc','详细说明'),('version_note','本版本说明'),
                          ('link_video','视频链接'),('link_wtlive','WT Live'),('link_bilibili','B站'),
                          ('link_liker','WT Liker'),('link_qq_group','粉丝群'),('link_feedback','联系方式')):
            edit = QTextEdit() if key in ('full_desc','version_note') else QLineEdit()
            edit.setMinimumWidth(0)
            if isinstance(edit, QTextEdit):
                edit.setMinimumHeight(58)
                edit.setMaximumHeight(78)
            edit.textChanged.connect(self._changed)
            self.fields[key] = edit
            field = QWidget()
            field.setMinimumWidth(0)
            layout = QVBoxLayout(field)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(5)
            label = self._label(tr(title))
            label.setObjectName('authorFieldTitle')
            layout.addWidget(label)
            layout.addWidget(edit)
            if key.startswith('link_'):
                error = self._label('')
                error.setStyleSheet('color:#a45f2b;font-size:12px;')
                error.hide()
                layout.addWidget(error)
                self._link_errors[key] = error
            field_widgets[key] = field
        details, details_box, details_header = self._group('作品资料')
        self.apply_profile = QPushButton(tr('应用个人资料'))
        self.apply_profile.clicked.connect(self._apply_profile)
        self.apply_profile.setEnabled(False)
        details_header.addWidget(self.apply_profile)
        detail_grid = QGridLayout()
        detail_grid.setHorizontalSpacing(12)
        detail_grid.setVerticalSpacing(12)
        for column in range(4):
            detail_grid.setColumnStretch(column, 1)
        detail_grid.addWidget(field_widgets['title'], 0, 0, 1, 4)
        detail_grid.addWidget(field_widgets['author'], 1, 0, 1, 2)
        detail_grid.addWidget(field_widgets['version'], 1, 2)
        detail_grid.addWidget(field_widgets['date'], 1, 3)
        detail_grid.addWidget(field_widgets['note'], 2, 0, 1, 4)
        detail_grid.addWidget(field_widgets['full_desc'], 3, 0, 1, 2)
        detail_grid.addWidget(field_widgets['version_note'], 3, 2, 1, 2)
        details_box.addLayout(detail_grid)
        hint = self._label(tr('仅明确应用时复制个人资料；之后作品信息独立保存。'))
        hint.setObjectName('authorFieldTitle')
        details_box.addWidget(hint)
        form_box.addWidget(details)
        display, display_box, _ = self._group('展示信息')
        self.languages, self.tags = {}, {}
        language_block = QWidget()
        language_layout = QVBoxLayout(language_block)
        language_layout.setContentsMargins(0, 0, 0, 0)
        language_layout.setSpacing(8)
        language_layout.addWidget(self._label(tr('语言（最多3项）')))
        row = QGridLayout()
        row.setHorizontalSpacing(10)
        row.setVerticalSpacing(4)
        for index,(code,label) in enumerate(LANGUAGE_LABELS.items()):
            check = QCheckBox(tr(label))
            self.languages[code] = check
            check.toggled.connect(self._language_changed)
            row.addWidget(check,index//3,index%3)
        language_layout.addLayout(row)
        language_layout.addStretch()
        tag_block = QWidget()
        tag_layout = QVBoxLayout(tag_block)
        tag_layout.setContentsMargins(0, 0, 0, 0)
        tag_layout.setSpacing(8)
        tag_layout.addWidget(self._label(tr('模块标签')))
        tag_grid = QGridLayout()
        tag_grid.setHorizontalSpacing(10)
        tag_grid.setVerticalSpacing(4)
        for index,title in enumerate(('陆战','空战','海战','无线电','导弹音效','音乐包','降噪包','飞行员语音')):
            check = QCheckBox(tr(title))
            check.toggled.connect(self._changed)
            self.tags[title] = check
            tag_grid.addWidget(check,index//2,index%2)
        tag_layout.addLayout(tag_grid)
        tag_layout.addStretch()
        self._display_blocks = (language_block, tag_block)
        self._display_grid = QGridLayout()
        self._display_grid.setHorizontalSpacing(22)
        self._display_grid.setVerticalSpacing(16)
        display_box.addLayout(self._display_grid)
        form_box.addWidget(display)
        links, links_box, _ = self._group('链接')
        self._link_fields = [field_widgets[key] for key in
            ('link_video','link_wtlive','link_bilibili','link_liker','link_qq_group','link_feedback')]
        self._links_grid = QGridLayout()
        self._links_grid.setHorizontalSpacing(12)
        self._links_grid.setVerticalSpacing(12)
        links_box.addLayout(self._links_grid)
        form_box.addWidget(links)
        form_box.addStretch()
        media, media_box = self._page()
        self.pages.addWidget(media)
        cover_group, cover_box, cover_header = self._group('选择封面')
        self.cover = QPushButton(tr('选择封面'))
        self.cover.clicked.connect(self._choose_cover)
        self.cover_name = self._label(tr('尚未选择封面'))
        self.clear_cover = QPushButton(tr('移除封面'))
        self.clear_cover.clicked.connect(self._clear_cover)
        cover_header.addWidget(self.cover)
        cover_header.addWidget(self.clear_cover)
        cover_box.addWidget(self.cover_name)
        media_box.addWidget(cover_group)
        sample_group, sample_box, _ = self._group('作品样音（最多3条）')
        self.audio = _AudioItems()
        self.audio.changed.connect(self._media_changed)
        self.audio.audition.connect(self._audition)
        sample_box.addWidget(self.audio)
        self.random_preview = QCheckBox(tr('使用 bank 随机试听'))
        self.random_preview.toggled.connect(self._changed)
        sample_box.addWidget(self.random_preview)
        self.player = player_factory()
        sample_box.addWidget(self.player)
        media_box.addWidget(sample_group)
        related_group, related_box, related_header = self._group('关联作品（最多2项）')
        self.related_box = QVBoxLayout()
        self.related_box.setSpacing(10)
        self.related = []
        related_box.addLayout(self.related_box)
        self.add_related = QPushButton(tr('添加关联作品'))
        self.add_related.clicked.connect(self._add_related)
        related_header.addWidget(self.add_related)
        media_box.addWidget(related_group)
        media_box.addStretch()
        compatibility, check_box = self._page()
        self.pages.addWidget(compatibility)
        package_group, package_box, _ = self._group('兼容检查')
        package_box.addWidget(self._label(tr('仅检查适配包结构与资料兼容，不代表游戏加载或音质验收。')))
        self.output = QLineEdit()
        self.output.setMinimumWidth(0)
        self.choose_output = QPushButton(tr('选择保存位置'))
        self.choose_output.clicked.connect(self._choose_output)
        output_row = QHBoxLayout()
        output_row.addWidget(self.output, 1)
        output_row.addWidget(self.choose_output)
        package_box.addLayout(output_row)
        self.mode = ScrollSafeComboBox()
        self.mode.addItem(tr('完整适配包'), 'full')
        self.mode.addItem(tr('分离资料包'), 'split')
        package_box.addWidget(self.mode)
        self.info_bank = QCheckBox(tr('使用 info.bank 兼容命名'))
        self.cover_bank = QCheckBox(tr('附带真 PNG cover.bank'))
        package_box.addWidget(self.info_bank); package_box.addWidget(self.cover_bank)
        self.output.textChanged.connect(self._invalidate_plan)
        self.mode.currentIndexChanged.connect(self._invalidate_plan)
        self.info_bank.toggled.connect(self._invalidate_plan)
        self.cover_bank.toggled.connect(self._invalidate_plan)
        check_box.addWidget(package_group)
        bank_group, bank_box, bank_header = self._group('选择 bank 文件')
        self.file_list = QListWidget()
        self.file_list.setMaximumHeight(130)
        bank_box.addWidget(self.file_list)
        self.choose_banks = QPushButton(tr('选择 bank 文件'))
        self.choose_banks.clicked.connect(self._choose_banks)
        self.remove_bank = QPushButton(tr('移除所选 bank'))
        self.remove_bank.clicked.connect(self._remove_bank)
        self._bank_actions = QGridLayout()
        self._bank_actions.setSpacing(8)
        self._bank_action_buttons = (self.choose_banks, self.remove_bank)
        self._bank_action_columns = None
        bank_box.addLayout(self._bank_actions)
        bank_box.addWidget(self._label(tr('仅引用所选文件，不移动或改写原始 bank。')))
        check_box.addWidget(bank_group)
        result_group, result_box, result_header = self._group('检查兼容性')
        self.check_button = QPushButton(tr('检查兼容性'))
        self.check_button.clicked.connect(self.check_compatibility)
        result_header.addWidget(self.check_button)
        self.report = QTextEdit()
        self.report.setReadOnly(True)
        self.report.setMinimumHeight(130)
        result_box.addWidget(self.report)
        check_box.addWidget(result_group)
        check_box.addStretch()
        self.status = self._label('')
        self.status.setObjectName('authorStatus')
        box.addWidget(self.status)
        footer_frame = QFrame()
        footer_frame.setObjectName('authorFooter')
        footer = QHBoxLayout(footer_frame)
        footer.setContentsMargins(0, 10, 0, 0)
        self.back = QPushButton(tr('返回'))
        self.back.clicked.connect(lambda: self._select_page(max(0,self.pages.currentIndex()-1)))
        self.cancel = QPushButton(tr('取消操作'))
        self.cancel.clicked.connect(self._cancel_jobs)
        self.primary = QPushButton(tr('保存资料'))
        self.primary.setMinimumWidth(max(self.primary.fontMetrics().horizontalAdvance(tr(text))
            for text in ('保存资料','保存并继续','导出适配包'))+36)
        self.primary.setProperty('uiRole','primary')
        self.primary.clicked.connect(self._primary)
        footer.addWidget(self.back); footer.addStretch(); footer.addWidget(self.cancel); footer.addWidget(self.primary)
        box.addWidget(footer_frame)
        self._select_page(0)
        self._geometry_timer.start()

    def _group(self, title):
        frame = QFrame()
        frame.setObjectName('authorGroup')
        frame.setMinimumWidth(0)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(12)
        header = QHBoxLayout()
        header.setSpacing(8)
        label = self._label(tr(title))
        label.setObjectName('authorGroupTitle')
        header.addWidget(label)
        header.addStretch()
        layout.addLayout(header)
        return frame, layout, header

    def _prepare_open(self):
        self.ensurePolished()
        # Activate both levels before mapping the native window, rather than
        # visibly correcting the initial splitter in a later event turn.
        for _ in range(2):
            self.layout().activate()
            self.centralWidget().layout().activate()
            self._initialize_splitter()
            for widget in (self.pages, self.splitter.widget(1), self.preview):
                if widget.layout() is not None:
                    widget.layout().activate()
            self._update_visual_geometry()
        prepare_surface = getattr(self.preview, '_prepare_surface', None)
        if callable(prepare_surface):
            prepare_surface()
            self.centralWidget().layout().activate()
            self.splitter.widget(1).layout().activate()
            if self.preview.layout() is not None:
                self.preview.layout().activate()
            self._update_visual_geometry()
        self._geometry_timer.stop()

    def showEvent(self, event):
        if not self._splitter_initialized:
            self._prepare_open()
        super().showEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor('#faf8f5'))
        painter.end()
        super().paintEvent(event)

    def _initialize_splitter(self):
        if self._closed or self._splitter_initialized or not isValid(self.splitter):
            return
        available = max(0,self.splitter.width()-self.splitter.handleWidth())
        if available:
            left = round(available*2/3)
            self.splitter.setSizes([left,available-left])
            self._splitter_initialized = True
            self._update_visual_geometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, '_geometry_timer'):
            self._geometry_timer.start()

    def _update_visual_geometry(self):
        if self._closed or not hasattr(self, 'preview') or not isValid(self.preview):
            return
        # The local card has a 690:300 canvas plus its small label and help text.
        # Only the presentation height follows width; the splitter remains draggable.
        preview_height = round(max(0, self.preview.width()-4)/2.3)+104
        if self.preview.height() != preview_height:
            self.preview.setFixedHeight(preview_height)
        columns = 2 if self.pages.width() >= 640 else 1
        display_spacing = self._display_grid.horizontalSpacing()
        display_minimum = sum(block.minimumSizeHint().width() for block in self._display_blocks)
        page_scrollbar = self.pages.widget(0).verticalScrollBar().sizeHint().width()
        page_margins = self.pages.widget(0).widget().layout().contentsMargins()
        group_margins = self._display_grid.parentWidget().layout().contentsMargins()
        horizontal_inset = (page_margins.left()+page_margins.right()+
                            group_margins.left()+group_margins.right())
        display_columns = 2 if self.pages.width() >= display_minimum+display_spacing+horizontal_inset+page_scrollbar else 1
        if display_columns != self._display_columns:
            self._display_columns = display_columns
            for widget in self._display_blocks:
                self._display_grid.removeWidget(widget)
            for index, widget in enumerate(self._display_blocks):
                self._display_grid.addWidget(widget, index//display_columns, index%display_columns)
            for column in range(2):
                self._display_grid.setColumnStretch(column, 1 if column < display_columns else 0)
        if columns != self._visual_columns:
            self._visual_columns = columns
            for widget in self._link_fields:
                self._links_grid.removeWidget(widget)
            for index, widget in enumerate(self._link_fields):
                self._links_grid.addWidget(widget, index//columns, index%columns)
            for column in range(2):
                self._links_grid.setColumnStretch(column, 1 if column < columns else 0)
        bank_minimum = sum(button.minimumSizeHint().width() for button in self._bank_action_buttons)
        bank_page_margins = self.pages.widget(2).widget().layout().contentsMargins()
        bank_group_margins = self._bank_actions.parentWidget().layout().contentsMargins()
        bank_inset = (bank_page_margins.left()+bank_page_margins.right()+
                      bank_group_margins.left()+bank_group_margins.right())
        bank_scrollbar = self.pages.widget(2).verticalScrollBar().sizeHint().width()
        bank_columns = 2 if self.pages.width() >= bank_minimum+self._bank_actions.horizontalSpacing()+bank_inset+bank_scrollbar else 1
        if bank_columns != self._bank_action_columns:
            self._bank_action_columns = bank_columns
            for button in self._bank_action_buttons:
                self._bank_actions.removeWidget(button)
            for index, button in enumerate(self._bank_action_buttons):
                self._bank_actions.addWidget(button, index//bank_columns, index%bank_columns,
                                             Qt.AlignmentFlag.AlignLeft)
            for column in range(3):
                self._bank_actions.setColumnStretch(column, 1 if column == bank_columns else 0)
        self._position_step_indicator()

    def _position_step_indicator(self, animate=False):
        button = self.tabs[self.pages.currentIndex()]
        geometry = button.geometry()
        target = QRect(geometry.left()+12, self.step_bar.height()-3,
                       max(1, geometry.width()-24), 2)
        self._step_animation.stop()
        if animate and self.isVisible() and animations_enabled():
            self._step_animation.setStartValue(self.step_indicator.geometry())
            self._step_animation.setEndValue(target)
            self._step_animation.start()
        else:
            self.step_indicator.setGeometry(target)
        self.step_indicator.raise_()

    def _page(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName('authorPage')
        body.setMinimumWidth(0)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 2, 10, 8)
        layout.setSpacing(14)
        scroll.setWidget(body)
        return scroll, layout

    def set_profile_snapshot(self, profile):
        self._profile = copy.deepcopy(profile) if isinstance(profile, dict) else None
        self.apply_profile.setEnabled(bool(self._profile) and not self._busy())

    def set_package_context(self, bank_files, output_path=''):
        if self._busy(writing=True) or any(job['context']==self._context and
                job['operation']=='author_adaptation_check' for job in self._jobs.values()):
            return False
        if self._bank_files==list(bank_files or []) and (not output_path or self.output.text()==str(output_path)):
            return True
        self._bank_files = copy.deepcopy(bank_files or [])
        self.file_list.clear()
        for item in self._bank_files:
            self.file_list.addItem(str(item.get('relative_path') or item.get('path') or ''))
        if output_path:
            self.output.setText(str(output_path))
        self._invalidate_plan()
        return True

    def set_context(self, project, config):
        context = str(Path(project).resolve())
        if context == self.project:
            return True
        if self._busy(writing=True) or (self.project is not None and self.dirty()):
            self._status(tr('请先保存或放弃当前修改，再切换项目。'))
            return False
        self._cancel_jobs()
        self._context += 1
        self._media_generation += 1
        self._cover_generation += 1
        self._cover_pending = False
        self._cover_preview_job = None
        self._preview_timer.stop()
        self.project, self.config = context, copy.deepcopy(config)
        self._document, self._baseline, self._media_inputs, self._profile = {}, {}, {}, None
        self._bank_files = []
        self.file_list.clear()
        self.output.clear()
        self.report.clear()
        self.player.stop()
        self._plan = None
        self._dispatch('author_adaptation_load')
        return True

    def dirty(self):
        return bool(self._document) and (self._info() != self._baseline or bool(self._media_inputs)
                                        or self._document.get('draft') is not None)

    def _info(self):
        info = copy.deepcopy(self._document.get('info') or {})
        for key, edit in self.fields.items():
            if key=='version_note':
                continue
            info[key] = edit.toPlainText() if isinstance(edit, QTextEdit) else edit.text()
        notes = copy.deepcopy(getattr(self,'_version_note_rows',[]))
        note = self.fields['version_note'].toPlainText()
        if note!=getattr(self,'_version_note_text',''):
            version = self.fields['version'].text()
            notes = [row for row in notes if row.get('version')!=version]
            if note:
                notes.append({'version':version,'note':note})
        info['version_note'] = notes
        info['language'] = self._extra_languages+[key for key,check in self.languages.items() if check.isChecked()]
        info['tags'] = self._extra_tags+[key for key,check in self.tags.items() if check.isChecked()]
        info['preview_audio_files'] = copy.deepcopy(self.audio.rows)
        info['related_voicepacks'] = [row.info() for row in self.related]
        info['preview_use_random_bank'] = self.random_preview.isChecked()
        return info

    def _fill(self, document):
        self._reading = True
        self._draft_timer.stop()
        self._plan = None
        self._media_generation += 1  # late thumbnails cannot supersede committed assets
        self._cover_generation += 1
        self._cover_pending = False
        self._cover_preview_job = None
        self._preview_timer.stop()
        self.player.stop()
        self._document = copy.deepcopy(document)
        info = document.get('info') or {}
        self._version_note_rows = copy.deepcopy(info.get('version_note',[]))
        self._version_note_text = next((str(row.get('note') or '') for row in self._version_note_rows
            if row.get('version')==info.get('version')), '')
        self._extra_languages = [value for value in info.get('language',[]) if value not in self.languages]
        self._extra_tags = [value for value in info.get('tags',[]) if value not in self.tags]
        for key,edit in self.fields.items():
            value = self._version_note_text if key=='version_note' else str(info.get(key) or '')
            edit.setPlainText(value) if isinstance(edit,QTextEdit) else edit.setText(value)
        for key,check in self.languages.items():
            check.setChecked(key in info.get('language',[]))
        for key,check in self.tags.items():
            check.setChecked(key in info.get('tags',[]))
        preview = document.get('preview') or {}
        self._preview_data = preview
        if not self.output.text() and document.get('suggested_output_directory'):
            folder = Path(document['suggested_output_directory'])
            name = str(self.config.get('name') or 'Voicepack')+'(AimerWT).bank'
            self.output.setText(str(folder/name if self.mode.currentData()=='full' else folder))
        self.audio.set_rows(info.get('preview_audio_files',[]), preview.get('audio_paths',{}))
        self.random_preview.setChecked(bool(info.get('preview_use_random_bank',not self.audio.rows)))
        self.cover_name.setText(str((document.get('media') or {}).get('cover') or tr('封面已保存')
            if preview.get('cover_data_url') else tr('尚未选择封面')))
        while self.related:
            row = self.related.pop()
            self.related_box.removeWidget(row)
            row.deleteLater()
        for value in info.get('related_voicepacks',[])[:2]:
            self._add_related(value)
            self.related[-1].audio.paths = dict(preview.get('audio_paths',{}))
        self._media_inputs = {}
        self._baseline = self._info()
        self._reading = False
        draft = document.get('draft')
        if isinstance(draft,dict) and isinstance(draft.get('info'),dict):
            baseline = copy.deepcopy(self._baseline)
            self._fill({**document,'info':draft['info'],'draft':None})
            self._document = copy.deepcopy(document)
            self._baseline = baseline
            self._media_inputs = copy.deepcopy(draft.get('media_inputs') or {})
        self._publish_card()
        self._validate_link_fields()
        self._update()

    def _validate_link_fields(self):
        valid = True
        for key, label in self._link_errors.items():
            try:
                validate_link_field(key, self.fields[key].text())
                message = ''
            except AuthorAdaptationError as exc:
                message = (tr('请输入包含主机名的完整 HTTP/HTTPS 链接。')
                    if key in HTTP_LINK_FIELDS else localize_message(str(exc)))
                valid = False
            label.setText(message)
            label.setVisible(bool(message))
        if valid and self._link_error_status:
            if self.status.text() == self._link_error_status:
                self._status('')
            self._link_error_status = ''
        return valid

    def _changed(self, *_):
        if self._reading or not self._document:
            return
        self._media_generation += 1
        self._validate_link_fields()
        self._invalidate_plan()
        self._publish_card()
        self._draft_timer.start()

    def _language_changed(self, *_):
        selected = len(self._extra_languages)+sum(check.isChecked() for check in self.languages.values())
        for check in self.languages.values():
            check.setEnabled(check.isChecked() or selected<3)
        self._changed()

    def _media_changed(self):
        if self._reading:
            return
        self.player.stop()
        selected = {str(item.get('id')):self.audio.paths[str(item.get('id'))]
            for item in self.audio.rows if str(item.get('id')) in self.audio.paths and not item.get('source_file')}
        if selected:
            self._media_inputs['preview_audio_files'] = selected
        else:
            self._media_inputs.pop('preview_audio_files',None)
        self._changed()
        if selected:
            self.random_preview.setChecked(False)

    def _add_related(self, value=None):
        if len(self.related)>=2:
            return
        row = _Related(value if isinstance(value,dict) else {'id':uuid.uuid4().hex})
        row.changed.connect(self._related_changed)
        row.audition.connect(self._audition)
        remove = QPushButton(tr('移除关联作品'))
        remove.clicked.connect(lambda checked=False,current=row:self._remove_related(current))
        row.layout().addWidget(remove)
        self.related.append(row)
        self.related_box.addWidget(row)
        self.add_related.setEnabled(len(self.related)<2)
        self._changed()

    def _remove_related(self, row):
        self.related.remove(row)
        self.related_box.removeWidget(row)
        row.deleteLater()
        self.add_related.setEnabled(True)
        self._related_changed()

    def _related_changed(self):
        self.player.stop()
        pending = self._media_inputs.get('related_voicepacks', {})
        media = {}
        for row in self.related:
            # Restored drafts own pending choices even when this row has not
            # selected a new image. Carry only avatar intent for this stable
            # ID; audio selections and removed rows must still be rebuilt.
            previous = pending.get(str(row.value['id']), {})
            value = {key: previous[key] for key in ('avatar', 'clear_avatar') if key in previous}
            if row.avatar_input:
                value['avatar'] = row.avatar_input
                value.pop('clear_avatar', None)
            audio = {str(item.get('id')):row.audio.paths[str(item.get('id'))]
                for item in row.audio.rows if str(item.get('id')) in row.audio.paths and not item.get('source_file')}
            if audio:
                value['preview_audio_files'] = audio
            if value:
                media[str(row.value['id'])] = value
        if media:
            self._media_inputs['related_voicepacks'] = media
        else:
            self._media_inputs.pop('related_voicepacks',None)
        self._changed()

    def _choose_cover(self):
        path,_ = QFileDialog.getOpenFileName(self,tr('选择封面'),'',tr('图片 (*.png *.jpg *.jpeg *.webp)'))
        if path:
            self._cover_generation += 1
            self._cover_pending = True
            if self.status.text() == self._cover_error_status:
                self._status('')
            self._cover_error_status = ''
            self._media_inputs.pop('clear_cover',None)
            self._media_inputs['cover'] = path
            self.cover_name.setText(Path(path).name)
            self._changed()
            self._preview_timer.start()

    def _clear_cover(self):
        self._cover_generation += 1
        self._cover_pending = False
        self._cover_preview_job = None
        self._preview_timer.stop()
        self._media_inputs.pop('cover',None)
        self._media_inputs['clear_cover'] = True
        self._preview_data = {**getattr(self,'_preview_data',{}),'cover_data_url':''}
        self.cover_name.setText(tr('尚未选择封面'))
        if self.status.text() == self._cover_error_status:
            self._status('')
        self._cover_error_status = ''
        self._changed()

    def _refresh_media_preview(self):
        if self._document and not self._closed:
            # Cover decoding must not depend on incomplete/invalid form fields
            # or unrelated samples. Reuse the existing read-only media worker.
            info = copy.deepcopy(self._document['info'])
            info['preview_audio_files'] = []
            info['related_voicepacks'] = []
            inputs = {key: copy.deepcopy(self._media_inputs[key]) for key in
                ('cover', 'clear_cover') if key in self._media_inputs}
            self._dispatch('author_adaptation_preview',info=info,media_inputs=inputs)

    def _apply_profile(self):
        if not self._profile:
            return
        profile = copy.deepcopy(self._profile)
        self.fields['author'].setText(str(profile.get('name') or ''))
        mapping = {'bilibili':'link_bilibili','wtlive':'link_wtlive','wtliker':'link_liker',
                   'fans':'link_qq_group','contact':'link_feedback'}
        for source,target in mapping.items():
            self.fields[target].setText(str((profile.get('links') or {}).get(source) or ''))
        self._status(tr('个人资料已复制到草稿，保存后生效。'))

    def _audition(self, path):
        self.player.stop()
        self.player.set_audio(path)

    def _choose_output(self):
        if self.mode.currentData()=='full':
            current = self.output.text()
            if not current.lower().endswith('.bank'):
                current = str(Path(current) / 'Voicepack(AimerWT).bank') if current else 'Voicepack(AimerWT).bank'
            path,_ = QFileDialog.getSaveFileName(self,tr('选择适配包保存位置'),current,tr('AimerWT 适配包 (*.bank)'))
        else:
            path = QFileDialog.getExistingDirectory(self,tr('选择输出目录'),self.output.text())
        if path:
            self.output.setText(path)

    def _choose_banks(self):
        paths,_ = QFileDialog.getOpenFileNames(self,tr('选择 bank 文件'),'',tr('FMOD bank (*.bank)'))
        if paths:
            names = [Path(path).name.casefold() for path in paths]
            if len(names)!=len(set(names)):
                self._status(tr('所选 bank 存在重复文件名，请分别核对；当前清单保留。'))
                return
            self.set_package_context([{'path':path,'relative_path':Path(path).name} for path in paths])

    def _remove_bank(self):
        index = self.file_list.currentRow()
        if index>=0:
            rows = copy.deepcopy(self._bank_files)
            rows.pop(index)
            self.set_package_context(rows)

    def _invalidate_plan(self, *_):
        self._plan = None
        self._update()

    def _select_page(self, page):
        if self._busy(writing=True):
            return
        self.pages.setCurrentIndex(page)
        for index,button in enumerate(self.tabs):
            button.setChecked(index==page)
        self._update()
        self._position_step_indicator(animate=True)

    def _primary(self):
        if self.pages.currentIndex()<2:
            self.save(next_page=self.pages.currentIndex()+1)
        else:
            self.export_package()

    def save(self, *, next_page=None):
        if self._busy() or not self._document:
            return False
        if not self._validate_link_fields():
            self._link_error_status = tr('请修正标出的链接后再保存。')
            self._status(self._link_error_status)
            return False
        self._draft_timer.stop()
        return self._dispatch('author_adaptation_save',info=self._info(),
            media_inputs=copy.deepcopy(self._media_inputs),
            expected_revision=self._document.get('revision',0),_next_page=next_page)

    def _save_draft(self):
        if self._busy() or not self.dirty() or self._closed:
            return
        self._dispatch('author_adaptation_draft',info=self._info(),media_inputs=copy.deepcopy(self._media_inputs),
            expected_revision=self._document.get('revision',0))

    def check_compatibility(self):
        if self._busy() or not self._document:
            return
        if self.dirty():
            self._status(tr('请先保存作品信息，再检查适配包。'))
            return
        self._dispatch('author_adaptation_check',bank_files=copy.deepcopy(self._bank_files),
            output_path=self.output.text(),mode=self.mode.currentData(),
            info_bank=self.info_bank.isChecked(),cover_bank=self.cover_bank.isChecked())

    def export_package(self):
        if not self._plan or self._busy() or self.dirty():
            self._status(tr('请先保存并完成兼容检查。'))
            return
        overwrite = False
        if self._plan.get('target',{}).get('exists'):
            if QMessageBox.question(self,tr('确认替换'),tr('目标文件已存在。替换前将保留备份，是否继续？'),
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:
                return
            overwrite = True
        self._dispatch('author_adaptation_build',plan=copy.deepcopy(self._plan),overwrite_confirmed=overwrite)

    def _dispatch(self, operation, **payload):
        private = {key:payload.pop(key) for key in list(payload) if key.startswith('_')}
        arguments = {'operation':operation,'project_path':self.project,'config':copy.deepcopy(self.config),**payload}
        identifier = self.exporter.start(arguments)
        if not identifier:
            self._status(tr('未能提交适配操作。'))
            return False
        self._jobs[identifier] = {'operation':operation,'context':self._context,
            'media_generation':self._media_generation,'cover_generation':self._cover_generation,**private}
        if operation == 'author_adaptation_preview':
            self._cover_preview_job = identifier
        stages = {'author_adaptation_load':'正在读取作品资料…','author_adaptation_save':'正在保存作品资料…',
                  'author_adaptation_check':'正在检查适配包…','author_adaptation_build':'正在导出适配包…'}
        if operation in stages:
            self._status(tr(stages[operation]))
        self._update()
        return True

    def _busy(self, writing=False):
        operations = (('author_adaptation_save','author_adaptation_build','author_adaptation_draft',
                       'author_adaptation_discard_draft') if writing else
            ('author_adaptation_load','author_adaptation_save','author_adaptation_check','author_adaptation_build',
             'author_adaptation_draft','author_adaptation_discard_draft'))
        return any(job['context']==self._context and job['operation'] in operations for job in self._jobs.values())

    def _message(self, identifier, message):
        job = self._jobs.get(identifier)
        if job and job['context']==self._context and not self._closed:
            self._status(localize_message(str(message)))

    def _progress(self, identifier, done, total):
        job = self._jobs.get(identifier)
        if job and job['context']==self._context and not self._closed:
            self._status(tr('正在处理：{done}/{total}',done=done,total=total))

    def _finished(self, identifier, result, error):
        job = self._jobs.pop(identifier,None)
        if not job or job['context']!=self._context or self._closed:
            return
        operation = job['operation']
        if operation=='author_adaptation_preview' and (job['cover_generation']!=self._cover_generation
                or identifier!=self._cover_preview_job):
            self._update()
            return
        if error:
            self._status(tr('操作失败：{error}',error=localize_message(str(error))))
            if operation == 'author_adaptation_preview':
                self._cover_pending = False
                self._cover_error_status = self.status.text()
                self._preview_data = {**getattr(self,'_preview_data',{}),'cover_data_url':''}
                self._publish_card()
            elif operation in ('author_adaptation_save', 'author_adaptation_draft') and not self._validate_link_fields():
                self._link_error_status = self.status.text()
            self._closing_after_save = False
            self._closing_after_discard = False
            self._update()
            return
        result = result or {}
        if operation=='author_adaptation_load':
            self._fill(result)
            self._dispatch('author_adaptation_profile')
            self._status(result.get('preview_error') or (tr('已恢复未保存草稿，请核对后保存。')
                if result.get('draft') else tr('作品资料已载入。')))
        elif operation=='author_adaptation_profile':
            self.set_profile_snapshot(result.get('profile',result))
        elif operation=='author_adaptation_draft':
            self._document['revision'] = result['revision']
            self._document['draft'] = result.get('draft')
            self._status(tr('草稿已保留，尚未正式保存作品。'))
        elif operation=='author_adaptation_discard_draft':
            self._document['revision'] = result['revision']
            self._document['draft'] = None
            if self._closing_after_discard:
                self._closing_after_discard = False
                self._baseline = self._info()
                self._media_inputs = {}
                self.close()
        elif operation=='author_adaptation_preview':
            self._cover_pending = False
            self._preview_data = {**getattr(self,'_preview_data',{}),
                'cover_data_url':result.get('preview',result).get('cover_data_url','')}
            if self.status.text() == self._cover_error_status:
                self._status('')
            self._cover_error_status = ''
            self._publish_card()
        elif operation=='author_adaptation_save':
            self._fill(result)
            self.saved.emit(copy.deepcopy(result))
            self._status(tr('作品资料已保存。'))
            if self._closing_after_save:
                self._closing_after_save = False
                self.close()
            elif job.get('_next_page') is not None:
                self._select_page(job['_next_page'])
                if job['_next_page']==2:
                    self.check_compatibility()
        elif operation=='author_adaptation_check':
            self._plan = result.get('plan',result)
            entries = self._plan.get('entries',[])
            self.report.setPlainText(tr('输出：{path}',path=self._plan.get('output_path',''))+'\n\n'+
                '\n'.join(str(item.get('relative_path','')) for item in entries))
            self._status(tr('兼容检查完成；这不是游戏验收。'))
        elif operation=='author_adaptation_build':
            revision = result.get('revision')
            if type(revision) is int and revision>=self._document.get('revision',0):
                self._document['revision'] = revision
            size = result.get('package_size_bytes')
            if type(size) is int and size>=0:
                self._preview_data = {**getattr(self,'_preview_data',{}),'size_str':f'{size/(1024**2):.2f} MiB'}
                self._publish_card()
            self._plan = None
            self.report.setPlainText(json.dumps(result,ensure_ascii=False,indent=2))
            self._status(tr('适配包已导出。'))
        self._update()

    def _publish_card(self):
        if not self._document:
            return
        preview = getattr(self,'_preview_data',{})
        self.preview.set_snapshot({'info':self._info(),'cover_data_url':preview.get('cover_data_url',''),
            'size_str':preview.get('size_str','—'),'labels':{
            'card_preview':tr('用户端列表卡片'),'presentation_only':tr('卡片仅用于展示；所有图标均不执行外链或加载。'),
            'untitled':tr('未命名作品'),'unknown_author':tr('未知作者'),'updated':tr('更新于'),
            'no_description':tr('暂无简介'),'video':tr('视频'),'bilibili':tr('B站'),'load':tr('加载'),
            'language_names':{key:tr(label) for key,label in LANGUAGE_LABELS.items()},
            'tag_names':{key:tr(key) for key in self.tags},'cover_load_failed':tr('封面预览无法加载'),
            'cover_is_pending':self._cover_pending,'cover_pending':tr('正在准备封面…'),
            'reduce_motion':not animations_enabled()}})

    def _status(self, message):
        self.status.setText(str(message))

    def _update(self):
        if not hasattr(self,'primary'):
            return
        busy = self._busy()
        self.pages.setEnabled(not busy)
        for tab in self.tabs:
            tab.setEnabled(not busy)
        self.cancel.setEnabled(busy)
        self.back.setEnabled(not busy and self.pages.currentIndex()>0)
        self.apply_profile.setEnabled(bool(self._profile) and not busy)
        self.primary.setText(tr('导出适配包') if self.pages.currentIndex()==2 else
            tr('保存资料') if self.pages.currentIndex()==0 else tr('保存并继续'))
        self.primary.setEnabled(not busy and bool(self._document) and
            (self.pages.currentIndex()<2 or bool(self._plan) and not self.dirty()))

    def _cancel_jobs(self):
        self._closing_after_save = self._closing_after_discard = False
        for identifier,job in self._jobs.items():
            if job['context']==self._context:
                job['_next_page'] = None
                cancellation = self.exporter.pending.get(identifier)
                if cancellation is not None:
                    cancellation.set()
        if self._busy():
            self._status(tr('已请求取消，正在等待安全结束。'))

    def request_close(self):
        return self.close()

    def closeEvent(self, event):
        if self._closed:
            event.accept()
            return
        # Standard confirmation dialogs run a nested Qt event loop. A delayed
        # draft write must not begin while the user is choosing Save/Discard.
        self._draft_timer.stop()
        self._preview_timer.stop()
        if self._busy():
            self._status(tr('操作尚未结束，请稍候或取消。'))
            event.ignore()
            return
        if self.dirty():
            choice = QMessageBox.question(self,tr('未保存修改'),tr('是否保存当前作品资料？'),
                QMessageBox.StandardButton.Save|QMessageBox.StandardButton.Discard|QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Save)
            if choice==QMessageBox.StandardButton.Cancel:
                self._draft_timer.start()
                if self._media_inputs.get('cover'):
                    self._preview_timer.start()
                event.ignore()
                return
            if choice==QMessageBox.StandardButton.Save:
                # Only an accepted dispatch may arm the close. save() bails on
                # busy/no document/invalid links and _dispatch reports a failed
                # submission; a lingering flag would close on a later save.
                self._closing_after_save = True
                if not self.save():
                    self._closing_after_save = False
                event.ignore()
                return
            if self._document.get('draft'):
                self._draft_timer.stop()
                self._closing_after_discard = True
                if not self._dispatch('author_adaptation_discard_draft',
                        expected_revision=self._document.get('revision',0)):
                    self._closing_after_discard = False
                event.ignore()
                return
        self._closed = True
        self._cancel_jobs()
        self._context += 1
        self._preview_timer.stop()
        self._draft_timer.stop()
        self.player.shutdown()
        self.preview.shutdown()
        try:
            self.exporter.signals.finished.disconnect(self._finished)
            self.exporter.signals.message.disconnect(self._message)
            self.exporter.signals.progress.disconnect(self._progress)
        except RuntimeError:
            pass
        self.closed.emit()
        event.accept()
