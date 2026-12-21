"""Project/speaker reference presets; no model or generation backend is created."""
from __future__ import annotations

from voicepack_backend.ui_i18n import tr, localize_message

from voicepack_backend.project_paths import project_descriptor_path

import copy
import json
import threading
import uuid
from pathlib import Path
from string import Template

from PySide6.QtCore import QObject, QPoint, QSize, Property, QPropertyAnimation, QEasingCurve, QRunnable, QThreadPool, QTimer, Qt, Signal
from PySide6.QtGui import QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QFormLayout,
    QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QToolButton,
    QVBoxLayout, QWidget)
from shiboken6 import isValid

from voicepack_backend.reference_cards import ReferenceCardStore
from voicepack_backend.reference_audio import validate_reference_audio
from voicepack_backend.tool_paths import get_tool_paths
from voicepack_ui import theme
from voicepack_ui.controls import ActionButton, EmptyState, HelpBadge, ScrollSafeComboBox
from voicepack_backend.gsv_task_contract import ACTIVE_STATUSES, TaskKind
from voicepack_ui.media_player import AudioPlayer
from voicepack_ui.motion import allow as motion_allow


_STYLE = Template("""
QWidget#referencePicker { background:transparent; }
QWidget#referencePicker QLabel { font-size:${body}px; }
QLabel#referenceHint { color:#817970; font-size:${caption}px; }
/* 空态三件套的文字层（P2-3）：角色与首页/落地页的 emptyTitle、emptyHint 完全一致，
   字号字重取令牌、颜色取 theme 已登记的 text / text_soft 角色值，不新造颜色。
   必须带上 QDialog#referenceManager 前缀：本页那条 `QDialog#referenceManager QLabel`（0,1,2）
   比裸的 `QLabel#emptyTitle`（0,1,1）更具体，不加前缀标题会掉回 14px 的正文灰。 */
QDialog#referenceManager QLabel#emptyTitle { color:#302B26; font-size:${section}px; font-weight:${w_page}; }
QDialog#referenceManager QLabel#emptyHint { color:#817970; font-size:${caption}px; }
QPushButton#referenceChip { background:white; color:#64574B; border:1px solid #E5DFD8;
 border-radius:${chip}px; padding:${xs}px ${m}px; font-size:${body}px; }
QPushButton#referenceChip:checked { background:#FFF1E5; color:#A75419; border-color:#E77926; }
QPushButton#referenceChip:hover:enabled, QPushButton#referenceChip:focus:enabled { border-color:#E77926; }
QPushButton#referenceChip:disabled { color:#AEA69D; background:#F5F2EE; }
QDialog#referenceManager { background:#FAF9F6; color:#302B27; }
QWidget#referenceForm, QScrollArea#referenceEditorScroll { background:#FAF9F6; }
QDialog#referenceManager QLabel { color:#655D54; font-size:${body}px; }
QDialog#referenceManager QLineEdit, QDialog#referenceManager QPlainTextEdit,
QDialog#referenceManager QListWidget, QDialog#referenceManager QComboBox {
 background:white; border:1px solid #DDD6CE; border-radius:${control}px; padding:${s}px;
 color:#302B27; font-size:${body}px; }
QDialog#referenceManager QLineEdit:focus, QDialog#referenceManager QPlainTextEdit:focus {
 border-color:#E77926; }
/* The embedded row owns its spacing. Extra item padding clips its labels. */
QDialog#referenceManager QListWidget::item { padding:0; }
QDialog#referenceManager QListWidget::item:selected { background:#FFF1E5; color:#A75419; }
QDialog#referenceManager QPushButton { background:white; border:1px solid #DDD6CE;
 border-radius:${control}px; padding:${s}px ${m}px; color:#4D443C; font-size:${body}px; }
QDialog#referenceManager QPushButton:disabled { color:#ADA59D; background:#F2F0EC; }
QDialog#referenceManager QPushButton#saveReference { background:#E77926; color:white; border-color:#E77926; }
QDialog#referenceManager QComboBox { padding-right:28px; }
QDialog#referenceManager QComboBox::drop-down { width:25px; border:0; background:transparent; }
QDialog#referenceManager QComboBox::down-arrow { image:url('__CHEVRON__'); width:10px; height:7px; }
""").substitute(xs=theme.space("xs"), s=theme.space("s"), m=theme.space("m"),
                chip=theme.radius("chip"), control=theme.radius("control"),
                caption=theme.font_size("caption"), body=theme.font_size("body"),
                section=theme.font_size("section"), w_page=theme.font_weight("page"))


def _style():
    return _STYLE.replace("__CHEVRON__", (Path(__file__).parent / "assets/chevron_down.svg").as_posix())


def _active_inference(manager, project):
    if manager is None or project is None:
        return False
    return any(record.request.kind == TaskKind.INFERENCE and record.status in ACTIVE_STATUSES
               for record in manager.records(project))


def _guard_event(blocked):
    if blocked.is_set():
        raise ValueError('项目正在生成音频，或管理窗口已关闭；未提交卡片修改。')
    return True


class _IoSignals(QObject):
    completed = Signal(str, object, str)


class _IoWork(QRunnable):
    def __init__(self, identifier, function, signals):
        super().__init__()
        self.identifier, self.function, self.signals = identifier, function, signals

    def run(self):
        try:
            value, error = self.function(), ""
        except Exception as exc:
            value, error = None, str(exc) or type(exc).__name__
        self.signals.completed.emit(self.identifier, value, error)


class ReferenceCardCoordinator(QObject):
    """Application-owned file work on the existing Qt pool, not a task queue."""
    library_changed = Signal(str, str, object)
    completed = Signal(str, object, str)

    def __init__(self, parent):
        super().__init__(parent)
        self.signals = _IoSignals(self)
        self.signals.completed.connect(self._finished)
        self._pending = {}

    def start(self, function, *, project=None, speaker_id="", writing=False):
        identifier = uuid.uuid4().hex
        self._pending[identifier] = (str(Path(project).resolve()) if project else "", speaker_id, writing)
        QThreadPool.globalInstance().start(_IoWork(identifier, function, self.signals))
        return identifier

    def _finished(self, identifier, value, error):
        context = self._pending.pop(identifier, None)
        if context and context[2] and not error:
            self.library_changed.emit(context[0], context[1], value)
        self.completed.emit(identifier, value, error)


def get_reference_card_coordinator():
    app = QApplication.instance()
    if app is None:
        raise RuntimeError('参考卡片需要运行中的应用界面。')
    coordinator = getattr(app, "_reference_card_coordinator", None)
    if coordinator is None:
        coordinator = ReferenceCardCoordinator(app)
        app._reference_card_coordinator = coordinator
    return coordinator


class ReferenceAudioDropArea(QFrame):
    """A single local audio source; dropping never copies, saves or plays it."""
    file_dropped = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("referenceAudioDrop")
        self.setAcceptDrops(True)
        self._writable = True
        theme.apply_style(self, "QFrame#referenceAudioDrop { background:#FFFDFC;"
            " border:1px dashed #DDD2C5; border-radius:%dpx; }" % theme.radius("control"))
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(theme.space("m"), theme.space("s"),
                                     theme.space("m"), theme.space("s"))
        line = QHBoxLayout()
        self.filename = QLabel(tr('拖入一条参考音频，或点击选择'))
        self.filename.setWordWrap(True)
        line.addWidget(self.filename, 1)
        self.browse_button = QPushButton(tr('选择音频…'))
        line.addWidget(self.browse_button)
        self.body.addLayout(line)
        self.hint = QLabel(tr('使用自己的3～10秒参考；拖入不会自动识别或播放。'))
        self.hint.setWordWrap(True)
        self.body.addWidget(self.hint)
        self.player_host = QVBoxLayout()
        self.body.addLayout(self.player_host)

    def set_path(self, path):
        self.filename.setText(Path(path).name if path else tr('拖入一条参考音频，或点击选择'))
        self.filename.setToolTip(path or "")
        loaded = bool(path)
        self.hint.setVisible(not loaded)
        self.browse_button.setText(tr('更换') if loaded else tr('选择音频…'))
        self.setMinimumHeight(0 if loaded else 118)
        theme.apply_style(self, "QFrame#referenceAudioDrop { background:white; border:1px %s #DDD2C5;"
            " border-radius:%dpx; }" % ("solid" if loaded else "dashed", theme.radius("control")))

    def _path(self, event):
        if not self._writable or not event.mimeData().hasUrls():
            return None
        urls = event.mimeData().urls()
        if len(urls) != 1 or not urls[0].isLocalFile():
            return None
        path = Path(urls[0].toLocalFile())
        return str(path.resolve()) if path.is_file() else None

    def set_writable(self, writable):
        # Disabling the containing frame would also disable its read-only
        # native player. Reject drops independently from playback controls.
        self._writable = bool(writable)

    def dragEnterEvent(self, event):
        if self._path(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        path = self._path(event)
        if path:
            self.file_dropped.emit(path)
            event.acceptProposedAction()
        else:
            event.ignore()


class _ReferenceListBody(QFrame):
    selected = Signal()
    edit_requested = Signal()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            # Selection is committed on release below. Do not leave the
            # enclosing item view in a drag/press state with no matching release.
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self.childAt(event.position().toPoint()) is not None:
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self.selected.emit()
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        # Disabled child controls may route mouse events to the header. Their
        # screen area remains an independent control, never an edit target.
        if self.childAt(event.position().toPoint()) is not None:
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self.edit_requested.emit()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)


class _ReferenceControlButton(QPushButton):
    def mouseDoubleClickEvent(self, event):
        # QWidget's default double-click handling bubbles to its parent. A
        # header control must never become an edit command on that parent.
        event.accept()


class _ReferencePreviewToggle(QToolButton):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.angle = 0.0
        self.setFixedSize(30, 30)
        self.setToolTip(tr('展开试听'))
        self.setAccessibleName(tr('展开试听'))
        theme.apply_style(self, "QToolButton { background:transparent;"
            " border:1px solid #E3DCD4; border-radius:%dpx; }"
            " QToolButton:hover { background:#FFF1E5; }" % theme.radius("chip"))

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(self.width() / 2, self.height() / 2)
        painter.rotate(self.angle)
        painter.setPen(QPen(theme.qcolor("#756B60"), 1.5, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        path = QPainterPath()
        path.moveTo(-2.5, -4)
        path.lineTo(2, 0)
        path.lineTo(-2.5, 4)
        painter.drawPath(path)

    def mouseDoubleClickEvent(self, event):
        event.accept()


class _ReferenceListTile(QFrame):
    """Header-only edit gesture; lazy read-only preview in the same row."""
    selected = Signal()
    edit_requested = Signal()
    delete_requested = Signal()
    height_changed = Signal()
    playback_requested = Signal()

    def __init__(self, card, project, *, ffmpeg_path, parent=None):
        super().__init__(parent)
        self.card_id = card["id"]
        self.audio_path = Path(project) / card["audio_path"]
        self.ffmpeg_path = ffmpeg_path
        self.player = None
        self.is_expanded = False
        self._expansion = 0.0
        self._preview_height = 0
        self._closed = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.body = _ReferenceListBody()
        self.body.setToolTip(tr('双击编辑参考卡片'))
        self.body.selected.connect(self.selected)
        self.body.edit_requested.connect(self.edit_requested)
        line = QHBoxLayout(self.body)
        line.setContentsMargins(theme.space("m"), theme.space("s"),
                                theme.space("s"), theme.space("s"))
        text = QVBoxLayout()
        name = QLabel(card["name"])
        name.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        theme.apply_style(name, "font-size:%dpx; font-weight:%d; color:#40362C;"
            % (theme.font_size("body"), theme.font_weight("section")))
        text.addWidget(name)
        language = {"all_zh": tr('zh · 中文'), "all_ja": tr('jp · 日语'), "en": tr('en · 英语')}.get(card["prompt_lang"], card["prompt_lang"])
        details = QLabel(tr('{value0:.2f} 秒 · {value1}', value0=(card['duration_seconds']), value1=(language)))
        details.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        details.setWordWrap(True)
        theme.apply_style(details, "font-size:%dpx; color:#8A7D70;" % theme.font_size("caption"))
        # 次要行比主行低一档：字号走 caption，左边缩进一个 xs 让它与名称错开。
        details.setContentsMargins(theme.space("xs"), 0, 0, 0)
        text.addWidget(details)
        line.addLayout(text, 1)
        self.toggle_button = _ReferencePreviewToggle(self.body)
        self.toggle_button.clicked.connect(self.toggle_preview)
        line.addWidget(self.toggle_button)
        self.delete_button = _ReferenceControlButton("×", self.body)
        self.delete_button.setFixedSize(30, 30)
        self.delete_button.setToolTip(tr('删除参考'))
        self.delete_button.setAccessibleName(tr('删除参考'))
        theme.apply_style(self.delete_button, "QPushButton { background:transparent; border:0;"
            " color:#8A7D70; padding:0; font-size:%dpx; }"
            " QPushButton:hover:enabled { color:#B94F35; background:#FFF1E5; }"
            % theme.font_size("section"))
        self.delete_button.clicked.connect(self.delete_requested)
        line.addWidget(self.delete_button)
        layout.addWidget(self.body)
        self.preview_host = QFrame()
        self.preview_layout = QVBoxLayout(self.preview_host)
        self.preview_layout.setContentsMargins(theme.space("m"), 0,
                                          theme.space("s"), theme.space("s"))
        self.preview_host.setFixedHeight(0)
        self.preview_host.hide()
        layout.addWidget(self.preview_host)
        self.animation = QPropertyAnimation(self, b"expansion", self)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.finished.connect(self._finish_transition)

    def _get_expansion(self):
        return self._expansion

    def _set_expansion(self, value):
        self._expansion = max(0.0, min(1.0, float(value)))
        self.toggle_button.angle = 90 * self._expansion
        self.toggle_button.update()
        self.preview_host.setFixedHeight(round(self._preview_height * self._expansion))
        self.preview_host.setVisible(self._expansion > 0)
        self.height_changed.emit()

    expansion = Property(float, _get_expansion, _set_expansion)

    def row_height(self):
        return self.body.sizeHint().height() + round(self._preview_height * self._expansion)

    def toggle_preview(self):
        self.set_expanded(not self.is_expanded)

    def set_expanded(self, expanded, *, animate=True):
        if self._closed:
            return
        self.is_expanded = bool(expanded)
        if self.is_expanded and self.player is None:
            self.player = AudioPlayer(ffmpeg_path=self.ffmpeg_path, compact=True)
            self.preview_layout.addWidget(self.player)
            self.player.ensurePolished()
            self.player.set_audio(self.audio_path)
            self.player.play_button.clicked.connect(self.playback_requested)
            self.player.failed.connect(lambda *_: self._update_preview_height())
            self._update_preview_height()
        if not self.is_expanded and self.player is not None:
            self.player.stop()
        self.toggle_button.setToolTip(tr('收起试听') if self.is_expanded else tr('展开试听'))
        self.toggle_button.setAccessibleName(self.toggle_button.toolTip())
        self.animation.stop()
        target = 1.0 if self.is_expanded else 0.0
        if animate and self.isVisible() and motion_allow("press"):
            self.animation.setStartValue(self._expansion)
            self.animation.setEndValue(target)
            self.animation.setDuration(theme.MOTION["press"])
            self.animation.start()
        else:
            self._set_expansion(target)

    def _update_preview_height(self):
        if self.player is not None:
            self._preview_height = self.player.sizeHint().height() + 10
            self._set_expansion(self._expansion)

    def _finish_transition(self):
        self._set_expansion(1.0 if self.is_expanded else 0.0)

    def stop(self):
        if self.player is not None:
            self.player.stop()

    def shutdown(self):
        self._closed = True
        self.animation.stop()
        if self.player is not None:
            self.player.shutdown()


class ReferenceCardManagerDialog(QDialog):
    """One window with library/edit pages; saving never applies or generates."""
    editor_changed = Signal()
    navigation_changed = Signal(str)
    audio_validation_changed = Signal()
    gate_changed = Signal()

    def __init__(self, project, project_id, speaker_id, version, *, manager,
                 current_values=None, ensure_identity=None, parent=None):
        super().__init__(parent)
        # A closed manager must free its card list and editor tree. Qt retires
        # the C++ widget on an accepted close; hosts drop their Python refs.
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setObjectName("referenceManager")
        self.setWindowTitle(tr('参考管理'))
        theme.apply_style(self, _style())
        self.resize(760, 650)
        self.setMinimumSize(620, 480)
        self.project = Path(project).resolve()
        self.project_id, self.speaker_id, self._version = project_id, speaker_id, version
        self.manager, self.current_values, self.ensure_identity = manager, current_values, ensure_identity
        self.store = ReferenceCardStore(self.project, project_id, speaker_id, ffmpeg_path=get_tool_paths().ffmpeg)
        self.document = {"revision": 0, "cards": []}
        self.dirty = self._loading = self._closed = False
        self._editing_id, self._editing_revision, self._job_id = "", None, ""
        self._locked, self._lock_reason = False, ""
        self._write_blocked = threading.Event()
        self._pending_navigation = None
        self._list_generation = self._audio_generation = 0
        self._audio_check_id = ""
        self._audio_valid, self._audio_error = None, tr('请选择自己的参考音频。')
        self._library_anchor = None
        self._page_animation = None
        try:
            config = json.loads((project_descriptor_path(self.project)).read_text(encoding="utf-8"))
            self.speaker_name = next(row["name"] for row in config["speakers"] if row["id"] == speaker_id)
        except (OSError, ValueError, TypeError, KeyError, StopIteration):
            self.speaker_name = speaker_id
        self.coordinator = get_reference_card_coordinator()
        self.coordinator.completed.connect(self._completed)
        self.coordinator.library_changed.connect(self._library_changed)
        if manager is not None:
            manager.record_changed.connect(self._task_changed)
        self._build()
        self.reload()
        # Local import avoids the controller's read-only lock helper import
        # creating a module cycle. It reuses the application's ASR queue.
        from voicepack_ui.reference_asr import ReferenceAsrController
        self.asr_controller = ReferenceAsrController(self)
        self._asr_controller = self.asr_controller
        self.asr_controls = self.asr_controller.controls

    @property
    def version(self):
        return self._version

    @version.setter
    def version(self, value):
        changed = self._version != value
        self._version = value
        if changed and hasattr(self, "audio_edit") and not self._closed:
            self._check_audio()
            self.editor_changed.emit()

    @property
    def busy(self):
        return bool(self._job_id)

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.space("l"), theme.space("l"),
                                  theme.space("l"), theme.space("l"))
        layout.setSpacing(theme.space("m"))
        self.stack = QStackedWidget()
        self.library_page = QWidget()
        library = QVBoxLayout(self.library_page)
        library.setContentsMargins(0, 0, 0, 0)
        library.setSpacing(theme.space("s"))
        heading = QHBoxLayout()
        title = QLabel(tr('参考管理'))
        theme.apply_style(title, "font-size:%dpx; font-weight:%d; color:#302B27;"
            % (theme.font_size("page"), theme.font_weight("section")))
        heading.addWidget(title, 1)
        self.speaker_label = QLabel(self.speaker_name)
        self.speaker_label.setToolTip(tr('当前说话人的项目内参考卡片'))
        heading.addWidget(self.speaker_label)
        self.new_button = QPushButton(tr('＋ 新增参考'))
        self.new_button.setObjectName("saveReference")
        self.new_button.clicked.connect(lambda: self.new_card())
        heading.addWidget(self.new_button)
        library.addLayout(heading)
        # 常驻说明收进 ⓘ（P2-3）：正文只留一句摘要，全文交给 HelpBadge 的 tooltip 与点击。
        # 这条是建页时就写死的说明，不随操作变化，所以属于该收的长文；ⓘ 用 addWidget 加进
        # 库页原有的竖向布局（摘要行的紧接下一条），不新建容器、不改布局层级。
        hint = QLabel("保存参考音频与准确文本")
        hint.setWordWrap(True)
        library.addWidget(hint)
        library.addWidget(HelpBadge("保存自己的参考音频和准确文本；标签用于区分参考，不保证生成指定情绪。"),
                          0, Qt.AlignmentFlag.AlignLeft)
        self.library_count = QLabel(tr('正在读取…'))
        library.addWidget(self.library_count)
        self.card_list = QListWidget()
        self.card_list.setSpacing(theme.space("xs"))
        self.card_list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.card_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        # Only the row header's double-click signal edits. QListWidget-level
        # activation would also catch events bubbling from preview controls.
        library.addWidget(self.card_list, 1)
        # 空态三件套（插画 + 一句引导 + 主 CTA）走公共件 controls.EmptyState（P2-3）。
        # 竖排：这里替的是卡片列表本体，是本窗口最高的区域——默认 760×650 时标题/说明/计数三行
        # 只吃掉约 90px，最小 620×480 时也还剩约 350px，竖排（约 284px）放得下，主 CTA 不会掉到
        # 折线以下；横排留给首页、落地页那种矮区。属性名 empty_state 保持不变（可见性按它切换）。
        self.empty_state = EmptyState("还没有参考卡片",
                                      "先保存 3–5 张参考，也可以只保存一张；之后生成时可直接选。",
                                      "＋ 新增参考", horizontal=False, parent=self.library_page)
        # 主 CTA 沿用本页右上角那条橙色规则（同一动作、同一措辞、同一外观）：改 objectName 只为
        # 不再新增第三套按钮样式；点击连的也是 new_card 这个已有入口，与 new_button 完全同路。
        self.empty_state.button.setObjectName("saveReference")
        self.empty_state.button.clicked.connect(lambda: self.new_card())
        library.addWidget(self.empty_state)
        self.empty_filler = QWidget()
        library.addWidget(self.empty_filler, 1)
        self.stack.addWidget(self.library_page)

        self.editor_page = QWidget()
        editor = QVBoxLayout(self.editor_page)
        editor.setContentsMargins(0, 0, 0, 0)
        editor.setSpacing(theme.space("m"))
        heading = QHBoxLayout()
        self.back_button = QPushButton(tr('← 返回卡片列表'))
        self.back_button.clicked.connect(self.back_to_library)
        heading.addWidget(self.back_button)
        self.editor_title = QLabel(tr('新增参考卡片'))
        theme.apply_style(self.editor_title, "font-size:%dpx; font-weight:%d; color:#302B27;"
            % (theme.font_size("page"), theme.font_weight("section")))
        heading.addWidget(self.editor_title, 1)
        self.remove_button = QPushButton(tr('移除卡片'))
        self.remove_button.clicked.connect(self.remove_card)
        self.remove_button.hide()
        heading.addWidget(self.remove_button)
        editor.addLayout(heading)
        self.editor_scroll = QScrollArea()
        self.editor_scroll.setObjectName("referenceEditorScroll")
        self.editor_scroll.setWidgetResizable(True)
        self.editor_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        form_widget = QWidget()
        form_widget.setObjectName("referenceForm")
        body = QVBoxLayout(form_widget)
        body.setContentsMargins(0, 0, theme.space("s"), 0)
        body.setSpacing(theme.space("s"))
        form = QFormLayout()
        self.name_edit, self.audio_edit = QLineEdit(), QLineEdit()
        self.name_edit.setPlaceholderText(tr('例如：平静、急促；可使用任意自定义标签'))
        form.addRow(tr('卡片名称'), self.name_edit)
        self.language_combo = ScrollSafeComboBox()
        for label, code in ((tr('zh · 中文'), "all_zh"), (tr('en · 英语'), "en"), (tr('jp · 日语'), "all_ja")):
            self.language_combo.addItem(label, code)
        body.addLayout(form)
        body.addWidget(QLabel(tr('参考音频')))
        self.audio_drop = ReferenceAudioDropArea()
        self.browse_button = self.audio_drop.browse_button
        self.browse_button.clicked.connect(self._browse)
        self.audio_drop.file_dropped.connect(self._drop_audio)
        body.addWidget(self.audio_drop)
        # Keep this public field as the canonical source for host integrations,
        # tests and frozen requests; the compact UI displays only its filename.
        self.audio_edit.hide()
        body.addWidget(self.audio_edit)
        self.player = AudioPlayer(ffmpeg_path=get_tool_paths().ffmpeg, compact=True)
        self.audio_drop.player_host.addWidget(self.player)
        self.preview_button = QPushButton(tr('试听当前参考'))
        self.preview_button.clicked.connect(self.preview)
        self.preview_button.hide()  # compatibility action; player owns visible play/pause
        body.addWidget(self.preview_button)
        self.audio_status = QLabel()
        self.audio_status.setWordWrap(True)
        body.addWidget(self.audio_status)
        self.audio_warning = QLabel(tr('音频已更换，请核对文本。'))
        self.audio_warning.setWordWrap(True)
        theme.apply_style(self.audio_warning, "color:#A75419;")
        self.audio_warning.hide()
        body.addWidget(self.audio_warning)
        text_heading = QHBoxLayout()
        text_heading.addWidget(QLabel(tr('准确对应的参考文本')), 1)
        self.language_combo.setMaximumWidth(142)
        self.language_combo.setToolTip(tr('参考音频实际说出的语言'))
        text_heading.addWidget(self.language_combo)
        self.asr_button = QPushButton(tr('识别文本'))
        self.asr_button.setEnabled(False)
        self.asr_button.setToolTip(tr('参考文本识别由现有ASR任务接口接入；识别结果需确认后填入。'))
        text_heading.addWidget(self.asr_button)
        body.addLayout(text_heading)
        self.text_edit = QPlainTextEdit()
        self.text_edit.setPlaceholderText(tr('逐字填写音频实际说出的文本，或识别后核对；保存不会自动应用上方设置。'))
        self.text_edit.setMinimumHeight(116)
        body.addWidget(self.text_edit)
        self.asr_status = QLabel()
        self.asr_status.setWordWrap(True)
        body.addWidget(self.asr_status)
        self.candidate_area = QWidget()
        self.candidate_layout = QVBoxLayout(self.candidate_area)
        self.candidate_layout.setContentsMargins(0, 0, 0, 0)
        self.candidate_area.hide()
        body.addWidget(self.candidate_area)
        self.asr_advanced_host = QWidget()
        self.asr_advanced_layout = QVBoxLayout(self.asr_advanced_host)
        self.asr_advanced_layout.setContentsMargins(0, 0, 0, 0)
        self.asr_advanced_host.hide()
        body.addWidget(self.asr_advanced_host)
        self.form_status = QLabel()
        self.form_status.setWordWrap(True)
        body.addWidget(self.form_status)
        body.addStretch()
        self.editor_scroll.setWidget(form_widget)
        editor.addWidget(self.editor_scroll, 1)
        buttons = QHBoxLayout()
        self.use_current_button = QPushButton(tr('填入上方当前参考'))
        self.use_current_button.clicked.connect(self.use_current)
        self.use_current_button.hide()
        buttons.addWidget(self.use_current_button)
        buttons.addStretch()
        self.save_as_button = QPushButton(tr('另存为新卡片'))
        self.save_as_button.clicked.connect(lambda: self.save_card(as_new=True))
        self.save_as_button.hide()
        buttons.addWidget(self.save_as_button)
        self.save_button = QPushButton(tr('保存'))
        self.save_button.setObjectName("saveReference")
        self.save_button.clicked.connect(self.save_card)
        buttons.addWidget(self.save_button)
        editor.addLayout(buttons)
        self.stack.addWidget(self.editor_page)
        layout.addWidget(self.stack, 1)
        footer = QHBoxLayout()
        self.status = QLabel("")
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        self.close_button = QPushButton(tr('关闭'))
        self.close_button.clicked.connect(self.close)
        self.close_button.hide()
        footer.addWidget(self.close_button)
        layout.addLayout(footer)
        self.name_edit.textChanged.connect(self._changed)
        self.audio_edit.textChanged.connect(self._audio_changed)
        self.text_edit.textChanged.connect(self._changed)
        self.language_combo.currentIndexChanged.connect(self._changed)
        # 空态主 CTA 与右上角「＋ 新增参考」是同一个入口，因此进同一份写权限清单：
        # 生成中/只读锁定时两者一起灰，不会留一个还能点的新增按钮（点击本身另有 _can_write 兜底）。
        self._write_controls = (self.name_edit, self.audio_edit, self.text_edit, self.language_combo,
            self.browse_button, self.new_button, self.empty_state.button, self.remove_button,
            self.use_current_button, self.save_as_button, self.save_button)
        self._tile_controls = []
        self._tiles = {}
        self._show_library(stop=False)

    def attach_asr_panel(self, *, advanced=None, candidate=None):
        """Attach app-owned ASR controls without creating a second backend."""
        if advanced is not None:
            self.asr_advanced_layout.addWidget(advanced)
            self.asr_advanced_host.show()
        if candidate is not None:
            self.candidate_layout.addWidget(candidate)
            self.candidate_area.show()

    def get_editor_values(self):
        return {"name": self.name_edit.text(), "ref_audio_path": self.audio_edit.text().strip(),
                "prompt_text": self.text_edit.toPlainText(), "prompt_lang": self.language_combo.currentData()}

    def audio_validation_state(self):
        return self._audio_valid, self._audio_error

    def _changed(self, *_):
        if not self._loading:
            self.dirty = True
            self.form_status.setText(tr('未保存；保存不会改变上方当前参考，也不会启动生成。'))
            self.editor_changed.emit()

    def _audio_changed(self, *_):
        if self._loading:
            return
        self._changed()
        self.audio_warning.setVisible(bool(self.text_edit.toPlainText().strip()))
        self._check_audio()

    def _drop_audio(self, path):
        if self._can_write():
            self.audio_edit.setText(path)

    def _check_audio(self):
        self._audio_generation += 1
        generation = self._audio_generation
        source = self.audio_edit.text().strip()
        self.audio_drop.set_path(source)
        self.player.setVisible(bool(source))
        self.player.set_audio(None)
        self._audio_valid = None
        self._audio_error = tr('正在检查参考音频…') if source else tr('请选择自己的参考音频。')
        self.audio_status.setText(localize_message(self._audio_error))
        self.audio_validation_changed.emit()
        if not source:
            self._audio_check_id = ""
            return
        version, ffmpeg = self.version, get_tool_paths().ffmpeg
        self._audio_check_id = self.coordinator.start(lambda: (generation, source,
            validate_reference_audio(source, ffmpeg_path=ffmpeg, gsv_version=version)))

    def _task_changed(self, *_):
        self._gate()

    def set_locked(self, locked, reason=""):
        self._locked, self._lock_reason = bool(locked), reason
        self._gate()

    def _gate(self):
        locked = self._locked or _active_inference(self.manager, self.project)
        if locked or self._closed:
            self._write_blocked.set()
        else:
            self._write_blocked.clear()
        writable = not locked and not self.busy and not self._closed
        for control in self._write_controls:
            control.setEnabled(writable)
        self.audio_drop.set_writable(writable)
        # Read-only preview remains accessible during project synthesis.
        self.player.setEnabled(not self._closed)
        self.remove_button.setEnabled(writable and bool(self._editing_id))
        self.use_current_button.setEnabled(writable and self.current_values is not None)
        # Keep the explicit copy API for existing integrations, without a
        # second, visually competing save command in the normal editor.
        self.save_as_button.hide()
        self.card_list.setEnabled(not self.busy)
        self.back_button.setEnabled(not self.busy)
        for control in self._tile_controls:
            control.setEnabled(writable)
        for tile in self._tiles.values():
            tile.toggle_button.setEnabled(not self.busy and not self._closed)
        if locked:
            self.status.setText(localize_message(self._lock_reason) if self._lock_reason else tr('项目正在生成音频，卡片管理为只读；仍可试听。'))
        self.gate_changed.emit()

    def _can_write(self):
        if self.busy or self._closed:
            return False
        if self._locked or _active_inference(self.manager, self.project):
            self.status.setText(localize_message(self._lock_reason) if self._lock_reason else tr('任务结束后才能修改参考卡片。'))
            self._gate()
            return False
        return True

    def reload(self):
        if self.busy or self._closed:
            return
        self._job_kind = "load"
        self._job_id = self.coordinator.start(self.store.load)
        self.status.setText(tr('正在读取项目内卡片…'))
        self._gate()

    def _capture_anchor(self):
        # Account for the list's styled inset and partially visible rows.
        top = next((self.card_list.item(index) for index in range(self.card_list.count())
            if self.card_list.visualItemRect(self.card_list.item(index)).bottom() > 0
            and self.card_list.visualItemRect(self.card_list.item(index)).top() < self.card_list.viewport().height()), None)
        current = self.card_list.currentItem()
        return {"top": top.data(Qt.ItemDataRole.UserRole) if top else "",
            "offset": self.card_list.visualItemRect(top).top() if top else 0,
            "value": self.card_list.verticalScrollBar().value(),
            "selected": current.data(Qt.ItemDataRole.UserRole) if current else ""}

    def _restore_anchor(self, anchor):
        if not anchor:
            return
        self.card_list.doItemsLayout()
        target = next((self.card_list.item(index) for index in range(self.card_list.count())
            if self.card_list.item(index).data(Qt.ItemDataRole.UserRole) == anchor["top"]), None)
        if target:
            self.card_list.scrollToItem(target, QListWidget.ScrollHint.PositionAtTop)
            offset = self.card_list.visualItemRect(target).top()
            self.card_list.verticalScrollBar().setValue(self.card_list.verticalScrollBar().value() + offset - anchor["offset"])
        else:
            self.card_list.verticalScrollBar().setValue(anchor["value"])

    def _populate(self):
        anchor = (self._library_anchor if self.stack.currentWidget() is self.editor_page else None) or self._capture_anchor()
        expanded = {key for key, tile in self._tiles.items() if tile.is_expanded}
        for tile in self._tiles.values():
            tile.shutdown()
        self._list_generation += 1
        generation = self._list_generation
        selected = anchor.get("selected") or self._editing_id
        self._loading = True
        try:
            self.card_list.clear()
            self._tile_controls = []
            self._tiles = {}
            for card in self.document["cards"]:
                identifier = card["id"]
                item = QListWidgetItem()
                item.setData(Qt.ItemDataRole.UserRole, identifier)
                item.setToolTip(card["prompt_text"])
                tile = _ReferenceListTile(card, self.project, ffmpeg_path=get_tool_paths().ffmpeg)
                tile.edit_requested.connect(lambda key=identifier: self.edit_card(key))
                tile.selected.connect(lambda selected=item: self.card_list.setCurrentItem(selected))
                tile.delete_requested.connect(lambda key=identifier: self._remove_from_library(key))
                tile.height_changed.connect(lambda key=identifier: self._resize_tile(key))
                tile.playback_requested.connect(lambda key=identifier: self._stop_list_previews(except_id=key))
                self._tile_controls.append(tile.delete_button)
                self._tiles[identifier] = tile
                item.setSizeHint(QSize(0, tile.row_height()))
                self.card_list.addItem(item)
                self.card_list.setItemWidget(item, tile)
                if identifier in expanded:
                    tile.set_expanded(True, animate=False)
                if identifier == selected:
                    self.card_list.setCurrentItem(item)
            has_cards = bool(self.document["cards"])
            self.card_list.setVisible(has_cards)
            self.empty_state.setVisible(not has_cards)
            self.empty_filler.setVisible(not has_cards)
            self.library_count.setText(tr('共 {value0} 张 · 当前说话人的项目内参考', value0=(len(self.document['cards']))))
        finally:
            self._loading = False
        self._restore_anchor(anchor)
        QTimer.singleShot(0, lambda: self._restore_anchor(anchor) if generation == self._list_generation and not self._closed else None)

    def _resize_tile(self, identifier):
        if self._closed:
            return
        tile = self._tiles.get(identifier)
        if tile is None:
            return
        # Keep the visible top row and pixel offset while the item grows. No
        # selection/scrollToItem command is issued by an animation frame.
        anchor = self._capture_anchor()
        for index in range(self.card_list.count()):
            item = self.card_list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == identifier:
                item.setSizeHint(QSize(0, tile.row_height()))
                break
        self._restore_anchor(anchor)

    def _stop_list_previews(self, *, except_id=""):
        for identifier, tile in self._tiles.items():
            if identifier != except_id:
                tile.stop()

    def _library_changed(self, project, speaker_id, document):
        if not self._closed and str(self.project) == project and self.speaker_id == speaker_id:
            if document["revision"] < self.document["revision"]:
                return
            self.document = copy.deepcopy(document)
            self._populate()
            if self._editing_id and not any(card["id"] == self._editing_id for card in self.document["cards"]):
                self._editing_id, self._editing_revision = "", None
                self.form_status.setText(tr('此卡片已被移除；当前输入保留，尚未保存为新卡片。'))
            self._gate()

    def _completed(self, identifier, value, error):
        if identifier == self._audio_check_id:
            self._audio_check_id = ""
            if self._closed:
                return
            if error:
                self._audio_valid, self._audio_error = False, error
                self.audio_status.setText(tr('参考不可用：{value0}', value0=(localize_message(error))))
            elif value[0] == self._audio_generation and value[1] == self.audio_edit.text().strip():
                self._audio_valid, self._audio_error = True, ""
                self.audio_status.setText(tr('可用参考 · {value0:.2f} 秒 · 原音频保持不变', value0=(value[2]['duration_seconds'])))
                self.player.set_audio(value[1])
            else:
                return
            self.audio_validation_changed.emit()
            self._gate()
            return
        if identifier != self._job_id or self._closed:
            return
        kind = self._job_kind
        self._job_id = ""
        if error:
            self._pending_navigation = None
            self.status.setText(tr('卡片未保存：{value0}', value0=(localize_message(error))) if kind != "load" else tr('卡片读取失败：{value0}', value0=(localize_message(error))))
            self._gate()
            return
        # 任何一种完成结果都可能比 library_changed 送来的快照旧；旧快照不能覆盖新文档。
        if value.get("revision", self.document["revision"]) < self.document["revision"]:
            value = self.document
        self.document = copy.deepcopy(value)
        if kind == "save":
            self._editing_id = value.get("saved_card_id", self._editing_id)
            self.dirty = False
        elif kind == "remove":
            self._editing_id, self._editing_revision = "", None
            self.dirty = False
        self._populate()
        self.status.setText(tr('卡片已更新，重新选择后应用。') if kind == "save" else
            tr('卡片已移除；原始音频与已有成果保持可用。') if kind == "remove" else
            tr('共 {value0} 张卡片；无需重新训练。', value0=(len(self.document['cards']))))
        pending, self._pending_navigation = self._pending_navigation, None
        if kind == "save":
            saved = self._editing_id
            if saved:
                card = next((row for row in self.document["cards"] if row["id"] == saved), None)
                if card is None:
                    # 并发删除/旧快照覆盖：表单不能继续指向一张已不存在的卡片。
                    self._editing_id, self._editing_revision = "", None
                else:
                    self._editing_revision = card["card_revision"]
                    self._fill({"name": card["name"], "ref_audio_path": str(self.project / card["audio_path"]),
                        "prompt_text": card["prompt_text"], "prompt_lang": card["prompt_lang"]})
            if pending:
                pending()
            else:
                self._show_library(focus_id=saved)
        elif kind == "remove":
            self._show_library()
        elif kind == "load":
            edit_id = getattr(self, "_edit_after_load", "")
            new_intent = getattr(self, "_new_after_load", False)
            self._edit_after_load, self._new_after_load = "", False
            if edit_id:
                self.edit_card(edit_id, force=True)
            elif new_intent:
                self.new_card(self.current_values() if self.current_values else {}, force=True)
            elif self.stack.currentWidget() is not self.editor_page:
                self._show_library(stop=False)
        self._gate()

    def _confirm_discard(self):
        """Compatibility hook: discard/continue only; navigation adds save."""
        if not self.dirty:
            return True
        return QMessageBox.question(self, tr('未保存的卡片'), tr('是否放弃当前编辑？'),
            QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel) in (QMessageBox.StandardButton.Discard, QMessageBox.StandardButton.Yes)

    def _navigate(self, action):
        if self.busy:
            self.status.setText(tr('正在完成文件操作，请稍后返回或关闭。'))
            return False
        if self.dirty:
            choice = self._navigation_choice()
            if choice == QMessageBox.StandardButton.Save:
                self._pending_navigation = action
                if not self.save_card():
                    self._pending_navigation = None
                return False
            if choice not in (QMessageBox.StandardButton.Discard, QMessageBox.StandardButton.Yes):
                return False
            self.dirty = False
        action()
        return True

    def _navigation_choice(self):
        return QMessageBox.question(self, tr('卡片尚未保存'), tr('保存本次修改后离开，还是放弃修改？'),
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)

    def _fill(self, values):
        self._loading = True
        try:
            self.name_edit.setText(values.get("name", ""))
            self.audio_edit.setText(values.get("ref_audio_path", ""))
            self.text_edit.setPlainText(values.get("prompt_text", ""))
            language = values.get("prompt_lang", "all_zh")
            index = self.language_combo.findData(language)
            if index < 0:
                self.language_combo.addItem(tr('{value0}（保存值）', value0=(str(language))), language)
                index = self.language_combo.count() - 1
            self.language_combo.setCurrentIndex(index)
        finally:
            self._loading = False
        self.dirty = False
        self.form_status.clear()
        self.audio_warning.hide()
        self._check_audio()
        self.editor_changed.emit()

    def _show_editor(self):
        if self.stack.currentWidget() is not self.editor_page:
            self._library_anchor = self._capture_anchor()
        self.player.stop()
        self._stop_list_previews()
        self.audio_drop.player_host.addWidget(self.player)
        self.stack.setCurrentWidget(self.editor_page)
        self._transition(self.editor_page, 8)
        self.editor_title.setText(tr('编辑参考卡片') if self._editing_id else tr('新增参考卡片'))
        self.navigation_changed.emit("editor")
        self._gate()

    def _show_library(self, *, focus_id="", stop=True):
        if stop and hasattr(self, "player"):
            self.player.stop()
        self.stack.setCurrentWidget(self.library_page)
        self._transition(self.library_page, -8)
        self._audio_generation += 1
        self._audio_check_id = ""
        self.navigation_changed.emit("library")
        self._restore_anchor(self._library_anchor)
        self._library_anchor = None
        if focus_id:
            for index in range(self.card_list.count()):
                item = self.card_list.item(index)
                if item.data(Qt.ItemDataRole.UserRole) == focus_id:
                    self.card_list.setCurrentItem(item)
                    break
        self._gate()

    def _transition(self, page, offset):
        # Content is always fully visible; motion never gates rendering.
        if self._page_animation is not None:
            self._page_animation.stop()
            self._page_animation.targetObject().move(QPoint(0, 0))
            self._page_animation.deleteLater()
            self._page_animation = None
        page.move(QPoint(0, 0))
        if not self.isVisible() or not motion_allow("page"):
            return
        # 滑入属于入场（offset→0），缓动保持 Out*；时长取 MOTION["page"]（A4）。
        animation = QPropertyAnimation(page, b"pos", self)
        animation.setDuration(theme.MOTION["page"])
        animation.setStartValue(QPoint(offset, 0))
        animation.setEndValue(QPoint(0, 0))
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._page_animation = animation
        animation.start()

    def back_to_library(self):
        return self._navigate(self._discard_to_library)

    def _discard_to_library(self):
        self.dirty = False
        self._show_library()

    def new_card(self, values=None, *, force=False):
        def start():
            self._editing_id, self._editing_revision = "", None
            self._fill(values if values is not None else (self.current_values() if self.current_values else {}))
            self._show_editor()
        if force:
            start()
            return True
        if not self._can_write():
            return False
        return self._navigate(start)

    def edit_card(self, identifier, *, use_current=False, force=False):
        card = next((card for card in self.document["cards"] if card["id"] == identifier), None)
        if card is None:
            self.status.setText(tr('卡片已不存在，请刷新后重试。'))
            return False
        def start():
            self._editing_id, self._editing_revision = identifier, card["card_revision"]
            self._fill({"name": card["name"], "ref_audio_path": str(self.project / card["audio_path"]),
                        "prompt_text": card["prompt_text"], "prompt_lang": card["prompt_lang"]})
            self._show_editor()
            if use_current and self._can_write():
                self.use_current()
        if force:
            start()
            return True
        return self._navigate(start)

    def use_current(self):
        if not self._can_write() or self.current_values is None:
            return
        values = self.current_values()
        name = self.name_edit.text()
        self._fill({**values, "name": name})
        self._changed()

    def _browse(self):
        if not self._can_write():
            return
        path, _ = QFileDialog.getOpenFileName(self, tr('选择自己的参考音频'), self.audio_edit.text(),
            tr('音频 (*.wav *.flac *.mp3 *.m4a *.ogg *.opus);;所有文件 (*)'))
        if path:
            self.audio_edit.setText(path)

    def preview(self):
        self.player.set_audio(self.audio_edit.text().strip() or None)
        if self.player.audio_path and self.player.audio_path.is_file():
            self.player.toggle_playback()

    def preview_card(self, identifier):
        if self.busy or self._closed:
            return
        card = next((row for row in self.document["cards"] if row["id"] == identifier), None)
        if card is None:
            return
        # Managed immutable resources were verified before publication. Native
        # playback still reports missing/undecodable audio through AudioPlayer.
        self.player.set_audio(self.project / card["audio_path"])
        if self.player.audio_path and self.player.audio_path.is_file():
            self.player.toggle_playback()

    def save_card(self, as_new=False):
        if not self._can_write():
            return False
        try:
            if self.ensure_identity:
                self.ensure_identity()
            values = dict(name=self.name_edit.text(), prompt_text=self.text_edit.toPlainText(),
                prompt_lang=self.language_combo.currentData(), source_audio=self.audio_edit.text().strip(),
                expected_revision=self.document["revision"], card_id="" if as_new else self._editing_id,
                expected_card_revision=None if as_new else self._editing_revision, gsv_version=self.version,
                write_guard=lambda blocked=self._write_blocked: _guard_event(blocked))
            if not values["name"].strip() or not values["prompt_text"].strip() or not values["source_audio"]:
                raise ValueError('请填写卡片名称、参考音频和准确对应的文本。')
        except (OSError, ValueError) as exc:
            self.status.setText(tr('卡片未保存：{value0}', value0=(localize_message(str(exc)))))
            return False
        self._job_kind = "save"
        self._job_id = self.coordinator.start(lambda: self.store.save_card(**values),
            project=self.project, speaker_id=self.speaker_id, writing=True)
        self.status.setText(tr('正在复制、完整解码并保存；验证通过后才登记卡片…'))
        self._gate()
        return True

    def _remove_from_library(self, identifier):
        if not self._can_write():
            return
        self._editing_id = identifier
        self.remove_card()

    def remove_card(self, confirmed=False):
        if not self._can_write() or not self._editing_id:
            return
        if not confirmed and QMessageBox.question(self, tr('移除参考卡片'), tr('确认移除这张卡片？不会删除用户原始音频或已有生成成果。'),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        identifier, revision = self._editing_id, self.document["revision"]
        self.player.stop()
        if identifier in self._tiles:
            self._tiles[identifier].stop()
        self._job_kind = "remove"
        self._job_id = self.coordinator.start(lambda: self.store.remove_card(identifier,
            expected_revision=revision, write_guard=lambda blocked=self._write_blocked: _guard_event(blocked)),
            project=self.project, speaker_id=self.speaker_id, writing=True)
        self._gate()

    def closeEvent(self, event):
        if self.busy:
            self.status.setText(tr('正在完成文件操作，请稍后关闭；原有卡片保持可用。'))
            event.ignore()
            return
        if self.dirty:
            choice = self._navigation_choice()
            if choice == QMessageBox.StandardButton.Save:
                self._pending_navigation = self.close
                if not self.save_card():
                    self._pending_navigation = None
                event.ignore()
                return
            if choice not in (QMessageBox.StandardButton.Discard, QMessageBox.StandardButton.Yes):
                event.ignore()
                return
            self.dirty = False
        self._closed = True
        # 管理器是 app 级单例 coordinator 的接收方；不主动断开，关闭的对话框会继续
        # 接收每次任务完成/库变更并保持整棵控件树存活。
        for signal, slot in ((self.coordinator.completed, self._completed),
                             (self.coordinator.library_changed, self._library_changed),
                             (getattr(self.manager, "record_changed", None), self._task_changed)):
            if signal is None:
                continue
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        if self._page_animation is not None:
            self._page_animation.stop()
        self._write_blocked.set()
        self._audio_generation += 1
        self._audio_check_id = ""
        self.navigation_changed.emit("closed")
        if hasattr(self, "asr_controller"):
            self.asr_controller.shutdown()
        self.player.shutdown()
        for tile in self._tiles.values():
            tile.shutdown()
        event.accept()

    def reject(self):
        self.close()


def _live_dialogs(dialogs):
    """Hosts keep dialog wrappers; WA_DeleteOnClose retires the C++ windows."""
    return [dialog for dialog in dialogs if isValid(dialog)]


class ReferenceCardPicker(QWidget):
    """Only explicitly applies a reference trio; hosts keep all other settings."""
    apply_requested = Signal(dict)
    selection_changed = Signal(dict)
    library_changed = Signal()
    busy_changed = Signal()

    def __init__(self, parent=None, *, manager, current_values, ensure_identity=None):
        super().__init__(parent)
        self.setObjectName("referencePicker")
        theme.apply_style(self, _style())
        self.manager, self.current_values, self.ensure_identity = manager, current_values, ensure_identity
        self.project = None
        self.project_id = self.speaker_id = ""
        self.version = "v4"
        self.document = {"revision": 0, "cards": []}
        self._selection = {}
        self._locked, self._lock_reason, self._closed = False, "", False
        self._job_id, self._job_kind, self._context_generation = "", "", 0
        self._library_ready = False
        self._load_error = ""
        self._dialogs, self.buttons = [], {}
        self.coordinator = get_reference_card_coordinator()
        self.coordinator.completed.connect(self._completed)
        self.coordinator.library_changed.connect(self._library_changed)
        if manager is not None:
            manager.record_changed.connect(self._task_changed)
        self._build()

    @property
    def busy(self):
        return bool(self._job_id)

    @property
    def cards(self):
        return self.document["cards"]

    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(theme.space("xs"))
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(QLabel(tr('参考音频卡片')))
        self.status = QLabel(tr('可选；不使用卡片也可手动选择参考。'))
        self.status.setObjectName("referenceHint")
        self.status.setWordWrap(True)
        self.status.setMinimumWidth(0)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        top.addWidget(self.status, 1)
        self.save_as_button = QPushButton(tr('保存当前为卡片'))
        self.save_as_button.clicked.connect(self.save_current_as_card)
        top.addWidget(self.save_as_button)
        self.update_button = QPushButton(tr('更新选中卡片'))
        self.update_button.clicked.connect(self.update_selected_card)
        self.update_button.hide()
        top.addWidget(self.update_button)
        self.manage_button = QPushButton(tr('管理…'))
        self.manage_button.clicked.connect(self.open_manager)
        top.addWidget(self.manage_button)
        outer.addLayout(top)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.setFixedHeight(44)
        self.content = QWidget()
        self.chip_layout = QHBoxLayout(self.content)
        self.chip_layout.setContentsMargins(0, 0, 0, 0)
        self.chip_layout.setSpacing(theme.space("s"))
        self.scroll.setWidget(self.content)
        outer.addWidget(self.scroll)

    def set_context(self, project, project_id, speaker_id, version, selection=None):
        context = (Path(project).resolve(), project_id, speaker_id)
        changed = context != (self.project, self.project_id, self.speaker_id)
        changed_version = self.version != version
        self.project, self.project_id, self.speaker_id = context
        self.version, self._closed = version, False
        self.store = ReferenceCardStore(self.project, project_id, speaker_id, ffmpeg_path=get_tool_paths().ffmpeg)
        if changed:
            self._context_generation += 1
            self._selection = copy.deepcopy(selection or {})
            self.document = {"revision": 0, "cards": []}
        elif selection is not None:
            self._selection = copy.deepcopy(selection)
        if changed_version and not changed:
            self._context_generation += 1
        for dialog in _live_dialogs(self._dialogs):
            if not dialog._closed and (dialog.project, dialog.project_id, dialog.speaker_id) == context:
                dialog.version = version
        if not changed and not changed_version and self._library_ready:
            # Saving a synthesis draft reloads its form synchronously. Its
            # unchanged card context must remain ready so the immediately
            # following frozen request can use the freshly saved reference.
            # In-app card mutations already broadcast the complete new index.
            self.refresh_match()
            return
        self.reload()

    def set_selection(self, selection):
        self._selection = copy.deepcopy(selection or {})
        self.refresh_match()

    def selection(self):
        return copy.deepcopy(self._selection)

    def snapshot(self):
        identifier = self._selection.get("card_id")
        card = next((row for row in self.cards if row["id"] == identifier), None)
        if card is None:
            return {}
        values = self.current_values()
        result = self.store.provenance(card, current_reference=values.get("ref_audio_path", ""),
            current_text=values.get("prompt_text", ""), current_language=values.get("prompt_lang", ""))
        result["applied_card_revision"] = self._selection.get("card_revision")
        result["saved_card_revision"] = card["card_revision"]
        result["deviated"] = result["deviated"] or result["applied_card_revision"] != card["card_revision"]
        return result

    def reload(self):
        if self.project is None or self._closed:
            return
        generation = self._context_generation
        store = self.store
        self._library_ready = False
        self._load_error = ""
        self._job_kind = "load"
        self._job_id = self.coordinator.start(lambda: (generation, store.load()))
        self.status.setText(tr('正在读取参考卡片…'))
        self._gate()
        self.busy_changed.emit()

    def _rebuild(self):
        while self.chip_layout.count():
            item = self.chip_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.buttons = {}
        if not self.cards:
            empty = QLabel(tr('尚无卡片，点击“管理”添加自己的参考。'))
            empty.setObjectName("referenceHint")
            self.chip_layout.addWidget(empty)
        for card in self.cards:
            button = ActionButton(card["name"])
            button.setObjectName("referenceChip")
            button.setCheckable(True)
            button.setToolTip(card["name"] + "\n" + card["prompt_text"])
            button.clicked.connect(lambda _=False, identifier=card["id"]: self.select_card(identifier))
            self.chip_layout.addWidget(button)
            self.buttons[card["id"]] = button
        self.chip_layout.addStretch()
        self.refresh_match()

    def _completed(self, identifier, value, error):
        if identifier != self._job_id or self._closed:
            return
        kind = self._job_kind
        self._job_id = ""
        if error:
            if kind == "load":
                self._load_error = error
            self.status.setText(tr('参考卡片不可用：{value0}', value0=(localize_message(error))))
            self.status.setToolTip(self.status.text())
            self._gate()
            self.busy_changed.emit()
            return
        generation, result = value
        if generation != self._context_generation:
            self._gate()
            self.busy_changed.emit()
            return
        if kind == "load":
            if result["revision"] >= self.document["revision"]:
                self.document = result
            self._library_ready = True
            self._rebuild()
        elif kind == "apply":
            if self._locked or _active_inference(self.manager, self.project):
                self.status.setText(tr('任务已经开始，未切换参考；任务结束后可再次点击。'))
            else:
                self._selection = {"card_id": result["card_id"], "card_revision": result["card_revision"], "modified": False}
                self.apply_requested.emit(result)
                self.refresh_match()
                self.selection_changed.emit(self.selection())
        self._gate()
        self.busy_changed.emit()

    def _library_changed(self, project, speaker_id, document):
        if self.project is not None and not self._closed and str(self.project) == project and self.speaker_id == speaker_id:
            if document["revision"] < self.document["revision"]:
                return
            self.document = copy.deepcopy(document)
            self._library_ready = True
            self._rebuild()
            self.library_changed.emit()

    def select_card(self, identifier):
        if self.project is None or self.busy or not self._library_ready or self._closed or self._locked or _active_inference(self.manager, self.project):
            self._gate()
            return False
        card = next((row for row in self.cards if row["id"] == identifier), None)
        if card is None:
            self.status.setText(tr('卡片不存在，请刷新后重试。'))
            return False
        card = copy.deepcopy(card)
        generation, store = self._context_generation, self.store
        def resolve():
            path = store.resolve_audio(card)
            return generation, {"ref_audio_path": str(path), "prompt_text": card["prompt_text"],
                "prompt_lang": card["prompt_lang"], "card_id": card["id"],
                "card_revision": card["card_revision"], "name": card["name"]}
        self._job_kind = "apply"
        self._job_id = self.coordinator.start(resolve)
        self._gate()
        self.busy_changed.emit()
        return True

    def refresh_match(self):
        if self.project is None or self._closed:
            return
        if not self._library_ready:
            # A saved selection is not a missing card while its project index
            # is still being loaded (or the load failed). Only a complete,
            # current-context library may invalidate that stable selection.
            self._gate()
            return
        identifier = self._selection.get("card_id", "")
        card = next((row for row in self.cards if row["id"] == identifier), None)
        values = self.current_values()
        previous = copy.deepcopy(self._selection)
        if card is not None:
            from voicepack_backend.project_relocation import equivalent_project_path
            path_error = ""
            try:
                matched_path = equivalent_project_path(self.project,
                    values.get("ref_audio_path") or ".", card["audio_path"])
            except (OSError, ValueError) as exc:
                matched_path = False
                path_error = tr('；参考路径校验失败：{value0}', value0=(localize_message(str(exc))))
            changed_card = self._selection.get("card_revision") != card["card_revision"]
            modified = changed_card or not matched_path or values.get("prompt_text", "") != card["prompt_text"] or values.get("prompt_lang") != card["prompt_lang"]
            self._selection["modified"] = modified
            warning = tr('；当前无参考文本模式不会使用文本') if values.get("ref_text_free") else ""
            status_template = ('卡片已更新，当前参考未同步 · {name}{warning}{detail}' if changed_card else
                '当前参考已修改，未保存到卡片 · {name}{warning}{detail}' if modified else '当前卡片 · {name}{warning}{detail}')
            self.status.setText(tr(status_template, name=card['name'], warning=warning, detail=path_error))
        elif identifier:
            self._selection = {}
            self.status.setText(tr('选中的卡片已移除；当前手动参考保留。'))
        else:
            self.status.setText(tr('可选；点击只切换参考，不启动生成。'))
        self.status.setToolTip(self.status.text())
        self.update_button.setVisible(bool(card and self._selection.get("modified")))
        for key, button in self.buttons.items():
            button.setChecked(key == identifier)
        if previous != self._selection:
            self.selection_changed.emit(self.selection())
        self._gate()

    def _task_changed(self, *_):
        self._gate()

    def set_locked(self, locked, reason=""):
        self._locked, self._lock_reason = bool(locked), reason
        self._gate()

    def is_locked(self):
        return self._locked or _active_inference(self.manager, self.project)

    def ready_reason(self):
        if self.busy and self._job_kind == "apply":
            return tr('正在核验并切换参考卡片，请稍后再生成。')
        if self._selection.get("card_id") and not self._library_ready:
            return tr('选中参考卡片尚未读取：{value0}', value0=(self._load_error)) if self._load_error else tr('正在读取已选参考卡片，请稍后再生成。')
        return ""

    def confirm_context_change(self):
        self._dialogs = _live_dialogs(self._dialogs)
        for dialog in self._dialogs:
            if not dialog._closed:
                dialog.close()
                if not dialog._closed:
                    return False
        self._dialogs = [dialog for dialog in _live_dialogs(self._dialogs) if not dialog._closed]
        return True

    def _gate(self):
        locked = self._locked or _active_inference(self.manager, self.project)
        writable = self.project is not None and not locked and not self.busy and not self._closed
        for identifier, button in self.buttons.items():
            # QPushButton toggles before its asynchronous validation finishes.
            # A pending/failed click must not look like an applied reference.
            button.setChecked(identifier == self._selection.get("card_id"))
            button.setEnabled(writable and self._library_ready)
        self.save_as_button.setEnabled(writable)
        self.update_button.setEnabled(writable)
        self.manage_button.setEnabled(self.project is not None and not self._closed)
        self.manage_button.setToolTip(tr('生成任务运行中，管理窗口只读，可试听。') if locked else tr('新增、编辑、试听及移除卡片'))
        self._dialogs = _live_dialogs(self._dialogs)
        for dialog in self._dialogs:
            if not dialog._closed:
                dialog.set_locked(locked, self._lock_reason)

    def open_manager(self):
        if self.project is None or self._closed:
            return None
        # 已关闭的管理器不再参与复用，也顺手从列表里摘掉，避免每次开窗累积。
        self._dialogs = [dialog for dialog in _live_dialogs(self._dialogs) if not dialog._closed]
        context = (self.project, self.project_id, self.speaker_id)
        dialog = next((dialog for dialog in self._dialogs if not dialog._closed and
            (dialog.project, dialog.project_id, dialog.speaker_id) == context), None)
        if dialog is None:
            dialog = ReferenceCardManagerDialog(*context, self.version, manager=self.manager,
                current_values=self.current_values, ensure_identity=self.ensure_identity, parent=self.window())
            self._dialogs.append(dialog)
        self._gate()
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    def save_current_as_card(self):
        if self._locked or _active_inference(self.manager, self.project) or self.busy:
            return
        dialog = self.open_manager()
        if dialog and not dialog.busy:
            dialog.new_card(self.current_values())
        elif dialog:
            dialog._new_after_load = True

    def update_selected_card(self):
        if self._locked or _active_inference(self.manager, self.project) or self.busy:
            return
        dialog = self.open_manager()
        if dialog:
            identifier = self._selection.get("card_id", "")
            if dialog.busy:
                dialog._edit_after_load = identifier
            else:
                # Existing-card editing begins with its stored values. The
                # explicit "fill current reference" action remains available.
                dialog.edit_card(identifier)

    def shutdown(self):
        self._dialogs = _live_dialogs(self._dialogs)
        for dialog in self._dialogs:
            if not dialog._closed:
                dialog.close()
                if not dialog._closed:
                    return False
        # Closed managers own no further resources; keep no stale wrappers.
        self._dialogs = []
        self._closed = True
        self._context_generation += 1
        for signal, slot in ((self.coordinator.completed, self._completed),
                             (self.coordinator.library_changed, self._library_changed),
                             (getattr(self.manager, "record_changed", None), self._task_changed)):
            if signal is None:
                continue
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        return True
