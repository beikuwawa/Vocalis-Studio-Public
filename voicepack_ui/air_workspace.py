"""Air-only voice-pack editing, reusing the application's synthesis task manager."""
from __future__ import annotations
from voicepack_backend.ui_i18n import tr, localize_message

import copy
import threading
import time
import uuid
from datetime import datetime
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import (QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt, Signal, QObject,
    QRunnable, QThreadPool, QTimer, QVariantAnimation, QEasingCurve, QRectF, QEventLoop, QUrl, Slot)
from PySide6.QtGui import QColor, QPainter, QDesktopServices
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QLineEdit, QTableView, QStyledItemDelegate, QHeaderView, QAbstractItemView,
    QFileDialog, QMessageBox, QMenu, QProgressBar, QPlainTextEdit, QScrollArea, QFrame,
    QStackedWidget, QApplication, QSizePolicy, QAbstractItemDelegate)

from voicepack_backend.air_voicepack import (load_air_store, read_air_mapping,
    import_air_mapping, update_air_text, freeze_air_items, apply_air_task_result,
    write_mapping_manifest, get_air_lyrics_path, write_air_lyrics,
    ensure_air_language, air_language_status, adopt_air_mapping,
    ENABLED_LANGUAGES, LANGUAGE_LABELS, GSV_TARGET_LANGUAGES, BUNDLED_TEMPLATES)
from voicepack_backend.audio_edits import waveform_peaks, read_pcm_wave
from voicepack_backend.audio_tracks import commit_track_edit, track_record_is_current
from voicepack_ui.audio_workspace import AudioWorkspace, get_audio_export_coordinator
from voicepack_ui.synthesis_settings import SynthesisSettingsPanel
from voicepack_ui.gsv_settings_section import SynthesisSettingsSection
from voicepack_ui.project_completion import ProjectCompletionBinding
from voicepack_ui.tool_completion_widgets import ProjectCompletionBar
from voicepack_ui.device_controls import TaskDeviceSummaryLabel
from voicepack_ui.air_coordinator import get_air_coordinator
from voicepack_ui.air_waveform import WaveformEditor, paint_waveform, native_track_timeline
from voicepack_ui.controls import ScrollSafeComboBox
from voicepack_ui.gsv_task_contract import TaskStatus, ACTIVE_STATUSES
from voicepack_ui.media_player import AudioPlayer
from voicepack_ui.motion import animations_enabled
from voicepack_ui.export_controls import (ExportSettingsPanel, ExportPlaybackControls,
    confirm_export_targets, reference_protected_paths, preparation_message, choose_track_peak_action,
    blocked_track_summary)
from voicepack_ui.audio_playback_source import normalize_playback_mode, resolve_playback_source
from voicepack_ui.audio_processing_coordinator import air_audio_item
from voicepack_backend.export_settings import export_directory
from voicepack_backend.audio_export import get_export_record, item_export_key
from voicepack_backend.tool_paths import get_tool_paths
from voicepack_backend.storage import file_hash


class _Signals(QObject):
    completed = Signal(str, object, str)


class _Work(QRunnable):
    def __init__(self, key, fn, signals):
        super().__init__()
        self.key, self.fn, self.signals = key, fn, signals

    def run(self):
        try:
            value, error = self.fn(), ''
        except Exception as exc:
            value, error = None, str(exc)
        try:
            self.signals.completed.emit(self.key, value, error)
        except RuntimeError:
            pass


class AirTableModel(QAbstractTableModel):
    textEdited = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows, self.waves = [], {}
        self.wave_states = {}
        self.export_completion = {}
        self.query, self.filter = '', 'all'
        self.editable = True

    def set_export_completion(self, snapshot):
        """Refresh collapsed summaries from the monitor, without loading audio."""
        if self.export_completion == snapshot:
            return
        self.export_completion = copy.deepcopy(snapshot)
        if self.rows:
            for column in (0, 2):
                self.dataChanged.emit(self.index(0, column), self.index(len(self.rows) - 1, column),
                    [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole])

    def completion_state(self, trigger):
        for state in ('completed', 'unknown', 'incomplete'):
            if trigger in self.export_completion.get(state, {}):
                return state
        if self.export_completion.get('errors') or self.export_completion.get('checking'):
            return 'unknown'
        return ''

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 4

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return (tr('触发事件'), tr('生成文本 · 可编辑'), tr('音频预览 · 点击展开'), tr('音频操作'))[section]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row, col = self.rows[index.row()], index.column()
        if role == Qt.ItemDataRole.UserRole:
            return row
        if role == Qt.ItemDataRole.ToolTipRole:
            trigger = row['trigger_id']
            completion = self.export_completion.get('completed', {}).get(trigger, {})
            reason = (self.export_completion.get('unknown', {}).get(trigger) or
                      self.export_completion.get('incomplete', {}).get(trigger))
            details = [row['filename'], row.get('raw_text', row.get('raw_chinese', '')),
                       *row.get('issues', []), completion.get('path', ''),
                       localize_message(str(reason)) if reason else '']
            return '\n'.join(part for part in details if part)
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            if col == 0:
                states = {'completed': tr('已完成'), 'stale': tr('文本已修改 · 需重新生成'),
                          'failed': tr('失败 · 原音频保留'), 'incomplete': tr('未完成'), 'pending': tr('待确认')}
                status = states.get(row.get('status'), tr('未完成'))
                completion_state = self.completion_state(row['trigger_id'])
                if completion_state == 'completed':
                    status = tr('已有成品') + (' · ' + status if row.get('status') == 'stale' else '')
                elif not row.get('current_audio') or ((row['current_audio'].get('metadata') or {}).get('completed_export')):
                    if completion_state == 'unknown':
                        status = tr('成品待核验')
                    elif completion_state == 'incomplete':
                        status = tr('成品未就绪')
                return tr('{value_1}\n{value_2}', value_1=row['trigger_id'], value_2=status)
            if col == 1:
                return row.get('text', '')
        if role == Qt.ItemDataRole.ForegroundRole:
            return QColor('#a3622f' if row.get('status') == 'stale' else '#33302d')

    def flags(self, index):
        flags = super().flags(index)
        if index.column() == 1 and self.editable:
            flags |= Qt.ItemFlag.ItemIsEditable
        return flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        row = self.rows[index.row()]
        if role == Qt.ItemDataRole.EditRole and index.column() == 1:
            if str(value) != row['text']:
                row['text'] = str(value)
                self.dataChanged.emit(index, index, [role, Qt.ItemDataRole.DisplayRole])
                self.textEdited.emit(row['trigger_id'], str(value))
            return True
        return False

    def replace_rows(self, rows):
        wanted = [copy.deepcopy(row) for row in rows if (not self.query or
            self.query.casefold() in (row['trigger_id'] + row.get('text', '')).casefold()) and
            (self.filter == 'all' or row.get('status') == self.filter or
             self.filter == 'incomplete' and row.get('status') != 'completed')]
        if [x['trigger_id'] for x in wanted] == [x['trigger_id'] for x in self.rows]:
            previous = self.rows
            self.rows = wanted
            # A backend result must not refresh an unrelated live text editor.
            fields = (('trigger_id', 'status'), ('text',), ('current_audio',),
                      ('current_audio', 'status', 'ready'))
            for row_number, (before, after) in enumerate(zip(previous, wanted)):
                for column, keys in enumerate(fields):
                    if any(before.get(key) != after.get(key) for key in keys):
                        cell = self.index(row_number, column)
                        self.dataChanged.emit(cell, cell)
        else:
            self.beginResetModel()
            self.rows = wanted
            self.endResetModel()


class AirTableView(QTableView):
    """Drop a single local source onto its explicit audio row, not a filename match."""
    audioDropped = Signal(str, str)
    dropRejected = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.allow_import = False
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)

    def dragEnterEvent(self, event):
        if self.allow_import and WaveformEditor.local_file(event.mimeData()):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        if self.allow_import and index.isValid() and index.column() == 2 and WaveformEditor.local_file(event.mimeData()):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        path = WaveformEditor.local_file(event.mimeData())
        if self.allow_import and index.isValid() and index.column() == 2 and path:
            row = index.data(Qt.ItemDataRole.UserRole)
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            self.audioDropped.emit(row['trigger_id'], path)
        else:
            self.dropRejected.emit(tr('请将一个本地音频文件拖到具体槽位；原文件不会移动。'))
            event.ignore()


class AirDelegate(QStyledItemDelegate):
    action = Signal(str, str)

    def __init__(self, model, parent):
        super().__init__(parent)
        self.model = model
        self.expanded = ''
        self.can_generate = False
        self._active_editor = None
        self._active_index = QPersistentModelIndex()

    def createEditor(self, parent, option, index):
        editor = super().createEditor(parent, option, index)
        self._active_editor, self._active_index = editor, QPersistentModelIndex(index)
        return editor

    def destroyEditor(self, editor, index):
        if editor is self._active_editor:
            self._active_editor = None
            self._active_index = QPersistentModelIndex()
        super().destroyEditor(editor, index)

    def commit_active_editor(self):
        editor = self._active_editor
        if editor is None or not self._active_index.isValid():
            return
        from shiboken6 import isValid
        if not isValid(editor):
            self._active_editor = None
            self._active_index = QPersistentModelIndex()
            return
        # Save/open/language changes must include the text still inside Qt's editor.
        self.commitData.emit(editor)
        self.closeEditor.emit(editor, QAbstractItemDelegate.EndEditHint.NoHint)
        self._active_editor = None
        self._active_index = QPersistentModelIndex()

    @staticmethod
    def empty_wave_label(row, state=None, completion_state=''):
        if completion_state == 'completed':
            return tr('已有成品')
        origin = ((row.get('current_audio') or {}).get('metadata') or {}).get('completed_export')
        if not row.get('current_audio') or origin:
            if completion_state == 'unknown':
                return tr('成品待核验')
            if completion_state == 'incomplete':
                return tr('成品未就绪')
        if not row.get('current_audio'):
            return tr('等待生成')
        return {'checking': tr('正在核对音轨'), 'preparing': tr('响度处理中'),
            'needs_manual': tr('待手动处理'), 'confirmation_required': tr('待手动处理'),
            'error': tr('处理失败'), 'outdated': tr('音轨待更新'), 'missing': tr('音轨文件不可用'),
            'ready': tr('波形载入中')}.get(state, tr('音轨尚未载入'))

    def paint(self, painter, option, index):
        row = index.data(Qt.ItemDataRole.UserRole)
        if not row:
            return
        option.rect.setHeight(min(72, option.rect.height()))
        if index.column() not in (2, 3):
            super().paint(painter, option, index)
            return
        painter.save()
        painter.fillRect(option.rect, QColor('#fffaf5') if row['trigger_id'] == self.expanded else QColor('white'))
        if index.column() == 2:
            if row['trigger_id'] != self.expanded:
                wave = self.model.waves.get(row['trigger_id'], {})
                completion_state = self.model.completion_state(row['trigger_id'])
                origin = ((row.get('current_audio') or {}).get('metadata') or {}).get('completed_export')
                if origin and completion_state:
                    completed = self.model.export_completion.get('completed', {}).get(row['trigger_id'], {})
                    if (completed.get('path'), tuple(completed.get('fingerprint') or ())) != (
                            origin.get('path'), tuple(origin.get('fingerprint') or ())):
                        # An old private waveform is not the replacement file's
                        # waveform. Only update its placeholder until selected.
                        wave = {}
                paint_waveform(painter, option.rect.adjusted(8, 8, -8, -8), wave.get('peaks', []),
                    frames=wave.get('frames', 0), rate=wave.get('sample_rate', 48000),
                    empty_label=self.empty_wave_label(row, self.model.wave_states.get(row['trigger_id']),
                        completion_state))
        else:
            labels = (tr('播放'), tr('重新生成') if row.get('current_audio') else tr('生成'), tr('导出'))
            width = option.rect.width() / 3
            for i, label in enumerate(labels):
                box = QRectF(option.rect.x() + i * width + 3, option.rect.y() + 23, width - 6, 27)
                available = (self.can_generate and row.get('ready')) if i == 1 else bool(row.get('current_audio'))
                if i == 2:
                    available = row.get('status') == 'completed'
                painter.setPen(QColor('#e58a40' if available else '#b9b4af'))
                painter.drawRoundedRect(box, 5, 5)
                painter.drawText(box, Qt.AlignmentFlag.AlignCenter, label)
        painter.restore()

    def editorEvent(self, event, model, option, index):
        from PySide6.QtCore import QEvent
        if index.column() in (2, 3) and event.type() == QEvent.Type.MouseButtonRelease:
            if event.button() != Qt.MouseButton.LeftButton:
                return False
            if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
                return False
            row = index.data(Qt.ItemDataRole.UserRole)
            if index.column() == 2:
                self.action.emit(row['trigger_id'], 'expand')
            else:
                part = min(2, max(0, int((event.position().x() - option.rect.x()) / max(1, option.rect.width()) * 3)))
                self.action.emit(row['trigger_id'], ('play', 'generate', 'export')[part])
            return True
        return super().editorEvent(event, model, option, index)


class AirVoicepackWorkspace(QWidget):
    speaker_requested = Signal(str)
    task_submitted = Signal(str)
    free_requested = Signal()

    def __init__(self, parent=None, *, manager, ensure_identity=None):
        super().__init__(parent)
        self.manager, self.ensure_identity = manager, ensure_identity
        self.project = None
        self.project_id = self.speaker_id = ''
        self.config, self.store = None, {}
        self._closed, self._writes, self._serial = False, 0, 0
        self._jobs, self._wave_pending, self._applied = {}, set(), set()
        self._expanded, self._task_id, self._export_id = '', '', ''
        self._export_jobs, self._playback_modes, self._effect_previews = {}, {}, {}
        self._preparation_failures, self._remedy_notified = {}, set()
        self._playback_trigger = ''
        self._export_submitting = False
        self._closing = False
        self._transition_rows = []
        self._animation_fraction = 1.0
        self._wave_start_rect = None
        self._wave_start_scroll = 0
        self._edit_busy = False
        self._language_loading = False
        self._active_language = 'zh'
        self._view_generation = 0
        self._language_views = {}
        self._language_initializations, self._language_job_keys = {}, {}
        self._language_errors = {}
        self._text_pending, self._text_errors = {}, {}
        self._text_sequences = {}
        self._completed_snapshot, self._completed_jobs = {}, {}
        self._completed_attempts, self._completed_problems = set(), {}
        self._audio_import_cancel, self._audio_import_job = None, ''
        self._cancelled_import_sources = set()
        self._lyrics_saving = False
        self._flushing_text = False
        self.signals = _Signals(self)
        self.signals.completed.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        self.io_pool = QThreadPool(self)
        self.io_pool.setMaxThreadCount(1)
        self.wave_pool = QThreadPool(self)
        self.wave_pool.setMaxThreadCount(2)
        self._build(ensure_identity)
        self.coordinator = get_air_coordinator(manager)
        self.coordinator.updated.connect(self._air_updated)
        self.manager.record_changed.connect(self._task_changed)
        self.exporter = get_audio_export_coordinator()
        self.exporter.signals.finished.connect(self._export_finished)
        self.exporter.signals.progress.connect(self._export_progress)
        if hasattr(self.exporter.signals, 'preparation_changed'):
            self.exporter.signals.preparation_changed.connect(self._preparation_changed)
            self.exporter.signals.preparations_settled.connect(self._preparations_settled)
        if hasattr(self.exporter.signals, 'delivery_changed'):
            self.exporter.signals.delivery_changed.connect(self._delivery_changed)
        if hasattr(self.exporter, 'attach_manager'):
            self.exporter.attach_manager(manager)
        self._page_signals_connected = True
        self._timer = QTimer(self)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self._refresh_task)
        self._timer.start()

    @property
    def dirty(self):
        return bool(self._writes or self._text_pending or self.delegate._active_editor is not None
                    or self.settings_panel.dirty or self.export_settings_panel.dirty)

    def _build(self, ensure_identity):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 12, 20, 14)
        outer.setSpacing(9)
        title = QHBoxLayout()
        self.heading = QLabel(tr('空战语音包'))
        self.heading.setObjectName('trainingTitle')
        title.addWidget(self.heading)
        title.addStretch()
        self.save_button = QPushButton(tr('保存草稿'))
        self.save_button.clicked.connect(self.save_current)
        title.addWidget(self.save_button)
        self.more_button = QPushButton(tr('更多'))
        self.more_button.setProperty('uiRole', 'menu')
        title.addWidget(self.more_button)
        menu = QMenu(self.more_button)
        menu.addAction(tr('自由文本合成'), self.free_requested.emit)
        self.open_lyrics_action = menu.addAction(tr('打开台词表…'), self.import_lyrics)
        self.save_lyrics_as_action = menu.addAction(tr('台词表另存为…'), lambda: self.save_lyrics(choose=True))
        self.open_lyrics_directory_action = menu.addAction(tr('打开台词表保存目录'), self.open_lyrics_directory)
        self.retry_text_action = menu.addAction(tr('重试保存未提交文本'), self.retry_text_writes)
        menu.addAction(tr('查看65项映射清单'), self.show_mapping)
        menu.addAction(tr('导出映射清单…'), self.export_mapping)
        menu.addAction(tr('打开项目目录'), self.open_directory)
        self.more_button.setMenu(menu)
        outer.addLayout(title)
        self.completion_bar = ProjectCompletionBar(self)
        outer.addWidget(self.completion_bar)
        self.completion_binding = ProjectCompletionBinding(self, bar=self.completion_bar)
        self.completion_binding.changed.connect(self._completed_changed)
        settings_scroll = QScrollArea(self)
        settings_scroll.setWidgetResizable(True)
        settings_scroll.setFrameShape(QFrame.Shape.NoFrame)
        settings_scroll.setMaximumHeight(238)
        settings_scroll.setMinimumHeight(160)
        self.settings_panel = SynthesisSettingsPanel(settings_scroll, manager=self.manager, ensure_identity=ensure_identity)
        self.settings_panel.setObjectName('airSynthesisSettings')
        self.settings_panel.setStyleSheet('QWidget#airSynthesisSettings { background:white; }')
        self.settings_panel.speaker_requested.connect(self.speaker_requested)
        self.settings_panel.lock_target_language('all_zh')
        settings_scroll.setWidget(self.settings_panel)
        self.settings_scroll = settings_scroll
        self.settings_section = SynthesisSettingsSection(settings_scroll, self)
        outer.addWidget(self.settings_section)
        from voicepack_ui.inference_session_controls import InferenceSessionControls
        self.session_controls = InferenceSessionControls(self, manager=self.manager,
            request_factory=self.settings_panel.reference_request,
            changed=self.settings_panel.settings_changed)
        title.insertWidget(1, self.session_controls, 1)
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet('color:#eadfd5;')
        outer.addWidget(line)
        toolbar = QHBoxLayout()
        self.language = ScrollSafeComboBox()
        for label, value in ((tr('zh · 中文'), 'zh'), (tr('en · 英语'), 'en'), (tr('jp · 日语'), 'jp')):
            self.language.addItem(label, value)
        self.language.setToolTip(tr('中文、日语与英语台词、音轨和导出分别保存。'))
        self.language.currentIndexChanged.connect(self._language_changed)
        toolbar.addWidget(self.language)
        self.import_button = QPushButton(tr('保存台词表'))
        self.lyrics_save_button = self.import_button
        self.import_button.clicked.connect(self.save_lyrics)
        toolbar.addWidget(self.import_button)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr('搜索触发或台词'))
        self.search.textChanged.connect(self._filter)
        toolbar.addWidget(self.search, 1)
        self.filter = ScrollSafeComboBox()
        for label, data in ((tr('全部状态'), 'all'), (tr('未完成'), 'incomplete'), (tr('已完成'), 'completed'), (tr('失败'), 'failed'), (tr('文本已修改'), 'stale')):
            self.filter.addItem(label, data)
        self.filter.currentIndexChanged.connect(self._filter)
        toolbar.addWidget(self.filter)
        self.export_button = QPushButton(tr('导出'))
        self.export_button.setProperty('uiRole', 'menu')
        export_menu = QMenu(self.export_button)
        export_menu.addAction(tr('导出选中项…'), lambda: self.export_rows(selected=True))
        export_menu.addAction(tr('导出全部已完成项…'), self.export_rows)
        export_menu.addSeparator()
        export_menu.addAction(tr('手动调整失败项…'), self.open_manual_export)
        self.export_button.setMenu(export_menu)
        toolbar.addWidget(self.export_button)
        outer.addLayout(toolbar)
        self.export_settings_panel = ExportSettingsPanel(self)
        self.export_settings_panel.settings_changed.connect(self._export_settings_changed)
        outer.addWidget(self.export_settings_panel)
        self.summary = QLabel(tr('尚未打开台词。请从“更多 → 打开台词表”读取空战表格。'))
        self.summary.setWordWrap(True)
        language_status = QHBoxLayout()
        language_status.addWidget(self.summary, 1)
        self.retry_language_button = QPushButton(tr('重试加载台词'))
        self.retry_language_button.clicked.connect(self.retry_language_initialization)
        self.retry_language_button.hide()
        language_status.addWidget(self.retry_language_button)
        outer.addLayout(language_status)
        self.model = AirTableModel(self)
        self.model.textEdited.connect(self.edit_text)
        self.table = AirTableView(self)
        self.table.setModel(self.model)
        self.table.selectionModel().currentRowChanged.connect(self._selected_track)
        self.table.audioDropped.connect(self.import_audio)
        self.table.dropRejected.connect(self.summary.setText)
        self.filter.wheel_scroll_area = self.table
        self.export_settings_panel.set_scroll_area(self.table)
        self.delegate = AirDelegate(self.model, self.table)
        self.delegate.action.connect(self.row_action)
        self.table.setItemDelegate(self.delegate)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(72)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.setWordWrap(True)
        self.table.setStyleSheet('QTableView {background:white;border:1px solid #e8e1da;border-radius:8px;gridline-color:#f0ebe7;} QHeaderView::section {background:#faf8f5;border:0;border-bottom:1px solid #e8e1da;padding:8px;color:#71665c;}')
        self.table.viewport().installEventFilter(self)
        self.table.verticalScrollBar().valueChanged.connect(self._position_editor)
        self.table.verticalScrollBar().valueChanged.connect(self._load_visible_waves)
        outer.addWidget(self.table, 1)
        self.wave = WaveformEditor(self.table.viewport())
        self.wave.audioDropped.connect(self._import_current_audio)
        self.wave.dropRejected.connect(self.summary.setText)
        self.wave.hide()
        self.edit_controls = QWidget(self.table.viewport())
        ec = QHBoxLayout(self.edit_controls)
        ec.setContentsMargins(0, 0, 0, 0)
        self.keep = QPushButton(tr('✓ 保留选区'))
        self.remove = QPushButton(tr('✕ 删除选区'))
        self.reselect = QPushButton(tr('重选'))
        self.undo = QPushButton(tr('撤销裁剪'))
        self.restore = QPushButton(tr('还原音轨'))
        self.collapse = QPushButton(tr('收起'))
        for button in (self.keep, self.remove, self.reselect, self.undo, self.restore, self.collapse):
            ec.addWidget(button)
        self.keep.setToolTip(tr('只保留选区，删除外部音频；原始文件不会修改。'))
        self.remove.setToolTip(tr('删除选区，将保留的两侧按顺序拼接。'))
        self.reselect.setToolTip(tr('清空选区，不重置已提交裁剪。'))
        self.keep.clicked.connect(lambda: self.trim('keep'))
        self.remove.clicked.connect(lambda: self.trim('remove'))
        self.reselect.clicked.connect(self.wave.clear_selection)
        self.undo.clicked.connect(lambda: self.trim('undo'))
        self.restore.clicked.connect(lambda: self.trim('restore'))
        self.collapse.clicked.connect(lambda: self.expand_row(''))
        self.wave.selectionChanged.connect(self._selection_changed)
        self.edit_controls.hide()
        self.playback_controls = ExportPlaybackControls(self)
        self.playback_controls.retry_requested.connect(self.retry_preparation)
        self.playback_controls.source_changed.connect(self._set_playback_source)
        outer.addWidget(self.playback_controls)
        self.playback_controls.hide()
        self.player = AudioPlayer(self)
        self.player.setMaximumHeight(68)
        outer.addWidget(self.player)
        task_bar = QHBoxLayout()
        self.task_status = QLabel(tr('尚无任务'))
        self.task_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        task_bar.addWidget(self.task_status, 2)
        self.progress = QProgressBar()
        self.progress.setStyleSheet('QProgressBar { border:1px solid #e6dfd7; border-radius:5px;'
            ' background:white; text-align:center; color:#554b43; min-height:18px; }'
            ' QProgressBar::chunk { background:#f1a364; border-radius:4px; }')
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        task_bar.addWidget(self.progress, 1)
        self.cancel = QPushButton(tr('取消'))
        self.cancel.clicked.connect(self.cancel_task)
        self.retry = QPushButton(tr('重试当前条目'))
        self.retry.clicked.connect(self.retry_failed)
        self.logs_button = QPushButton(tr('日志'))
        self.logs_button.setCheckable(True)
        task_bar.addWidget(self.cancel)
        task_bar.addWidget(self.retry)
        task_bar.addWidget(self.logs_button)
        outer.addLayout(task_bar)
        self.task_device_summary = TaskDeviceSummaryLabel(self)
        outer.addWidget(self.task_device_summary)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.document().setMaximumBlockCount(1000)
        self.log.setMaximumHeight(110)
        self.log.hide()
        self.logs_button.clicked.connect(lambda: self.log.setVisible(not self.log.isVisible()))
        outer.addWidget(self.log)
        self.animation = QVariantAnimation(self)
        self.animation.setDuration(170)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.valueChanged.connect(self._animate_height)
        self.animation.finished.connect(self._finish_animation)
        self._resize_columns()
        self.settings_panel.settings_changed.connect(self._gate)
        self.export_settings_panel.toggle.toggled.connect(self._resize_export_layout)
        self.export_settings_panel.processing_toggle.toggled.connect(self._resize_export_layout)

    def _job(self, fn, callback, *, writing=False, wave=False, on_error=None, scoped=False):
        if self._closed:
            return None
        key = uuid.uuid4().hex
        scope = (self._active_language, self._view_generation) if scoped or wave else None
        self._jobs[key] = (self.project, callback, writing, on_error, scope)
        if writing:
            self._writes += 1
        (self.wave_pool if wave else self.io_pool).start(_Work(key, fn, self.signals))
        self._gate()
        return key

    @Slot(str, object, str)
    def _finished(self, key, value, error):
        project, callback, writing, on_error, scope = self._jobs.get(key, (None, None, False, None, None))
        try:
            if key in self._language_job_keys:
                self._finish_language_initialization(key, value, error)
            elif (callback and project == self.project and not self._closed and
                    (scope is None or scope == (self._active_language, self._view_generation))):
                if error:
                    if on_error:
                        on_error(error)
                    self.summary.setText(tr('操作失败，原数据保留：{value_1}', value_1=localize_message(error)))
                    self._edit_busy = False
                else:
                    callback(value)
        finally:
            # File dialogs/identity saving can enter a nested Qt event loop.
            # Keep this job in-flight until its callback and any chained import
            # submission have returned, so closing/readiness cannot see a gap.
            self._jobs.pop(key, None)
            if key == self._audio_import_job:
                self._audio_import_cancel, self._audio_import_job = None, ''
            if writing:
                self._writes -= 1
            self._gate()

    def set_context(self, project, config, project_id, speaker_id, preferred_version='v4'):
        project = Path(project).resolve()
        project_changed = self.project != project
        if project_changed or self.speaker_id != speaker_id:
            self._completed_snapshot, self._completed_problems, self._completed_jobs = {}, {}, {}
            self.model.set_export_completion({})
            self._completed_attempts.clear()
            self.wave.setEnabled(True)
        if (self.project and (project_changed or self.speaker_id != speaker_id) and
                not self._flush_text_writes()):
            raise ValueError(tr('当前文本尚未提交，未切换项目或说话人。'))
        if project_changed or self.speaker_id != speaker_id:
            from .manual_export_support import close_manual_remedies
            close_manual_remedies(self)
        if self._closed:
            replacement = AudioPlayer(ffmpeg_path=get_tool_paths().ffmpeg)
            replacement.setMaximumHeight(68)
            self.layout().replaceWidget(self.player, replacement)
            self.player.deleteLater()
            self.player = replacement
        if not self._page_signals_connected:
            self.coordinator.updated.connect(self._air_updated)
            self.manager.record_changed.connect(self._task_changed)
            self.exporter.signals.finished.connect(self._export_finished)
            self.exporter.signals.progress.connect(self._export_progress)
            if hasattr(self.exporter.signals, 'preparation_changed'):
                self.exporter.signals.preparation_changed.connect(self._preparation_changed)
                self.exporter.signals.preparations_settled.connect(self._preparations_settled)
            if hasattr(self.exporter.signals, 'delivery_changed'):
                self.exporter.signals.delivery_changed.connect(self._delivery_changed)
            self._page_signals_connected = True
        if self._export_id and self._export_id not in self.exporter.pending:
            self._export_jobs.pop(self._export_id, None)
            self._export_id = ''
        if project_changed:
            # Settings emit while the new store is still loading. Never bind
            # the previous project's same-named trigger under the new path.
            self.animation.stop()
            self._expanded = self.delegate.expanded = self._playback_trigger = ''
            self._transition_rows = []
            self._closing = False
            self.store = {}
            self._view_generation += 1
            self._language_views.clear()
            self._text_pending.clear()
            self._text_errors.clear()
            self._text_sequences.clear()
            initial_language = {'jp': 'jp', 'ja': 'jp', '日本語': 'jp', '日语': 'jp',
                                'en': 'en', 'English': 'en', '英语': 'en'}.get(config.get('language'), 'zh')
            self._language_loading = True
            self._active_language = initial_language
            self.language.setCurrentIndex(self.language.findData(initial_language))
            self._language_loading = False
            self.model.waves.clear()
            self.model.wave_states.clear()
            self._playback_modes.clear()
            self._effect_previews.clear()
            self._completed_snapshot, self._completed_problems = {}, {}
            self._completed_attempts.clear()
            self.model.replace_rows([])
            self._clear_playback()
        self.project, self.config = project, config
        self.project_id, self.speaker_id = project_id, speaker_id
        self._closed = False
        self.heading.setText(tr('{value_1} · 空战语音包', value_1=config['name']))
        self.settings_panel.set_context(project, config, project_id, speaker_id, preferred_version)
        self.settings_panel.lock_target_language(self._gsv_target_language())
        self.export_settings_panel.set_context(project, config)
        self.completion_binding.set_context(project, dict(config, language=self._active_language))
        self._timer.start()
        self._job(lambda: load_air_store(project), self._set_store)
        self.coordinator.reconcile(project, reuse_open_discovery=True)
        records = [r for r in self.manager.records(self.project) if
                   self._request_language(r.request) == self._active_language]
        self._task_id = records[0].task_id if records else ''
        self._refresh_task()

    def _rows(self):
        language = self.store.get('languages', {}).get(self._active_language, {})
        if not isinstance(language, dict):
            return []
        items, order = language.get('items', {}), language.get('order', [])
        if not isinstance(items, dict) or not isinstance(order, list):
            return []
        # Invalid partitions are diagnosed explicitly by air_language_status;
        # showing their intact rows must not crash or overwrite the partition.
        return [items[key] for key in order if isinstance(key, str) and key in items
                and isinstance(items[key], dict) and items[key].get('trigger_id') == key
                and isinstance(items[key].get('filename'), str) and isinstance(items[key].get('text'), str)]

    def _language_key(self, language=None):
        return (self.project, self.project_id, language or self._active_language)

    def _language_status(self):
        if not self.store:
            return {'state': 'uninitialized', 'message': tr('正在读取项目台词…')}
        return air_language_status(self.store, self._active_language)

    def _refresh_language_summary(self):
        status = self._language_status()
        key = self._language_key()
        label = tr(LANGUAGE_LABELS[self._active_language])
        error = self._language_errors.get(key, '')
        initializing = key in self._language_initializations
        self.retry_language_button.setVisible(bool(error or status['state'] == 'invalid') and self._active_language in BUNDLED_TEMPLATES)
        self.retry_language_button.setEnabled(not initializing and not self._closed)
        if initializing:
            self.summary.setText(tr('{value_1}台词正在加载… · 正在核验随附审核模板，未启动生成。', value_1=label))
        elif error:
            self.summary.setText(tr('{value_1}台词加载失败，原数据保留：{value_2}', value_1=label, value_2=localize_message(error)))
        elif status['state'] == 'invalid':
            self.summary.setText(tr('{value_1}台词数据需要检查，现有数据保留：{value_2}', value_1=label, value_2=status['message']))
        elif status['state'] == 'uninitialized':
            self.summary.setText(tr('{value_1}台词尚未加载。{value_2}', value_1=label, value_2=tr('正在准备随附审核模板。') if self._active_language in BUNDLED_TEMPLATES else tr('请从“更多 → 打开台词表”读取空战表格。')))
        else:
            rows = self._rows()
            completed = sum(row.get('status') == 'completed' for row in rows)
            ready = sum(bool(row.get('ready')) for row in rows)
            self.summary.setText(tr('共 {value_1} 项 · 文本可生成 {value_2} · 文本待确认 {value_3} · 完成 {value_4} · {value_5} {value_6}{value_7}', value_1=len(rows), value_2=ready, value_3=len(rows) - ready, value_4=completed, value_5=label, value_6=self._active_language, value_7=tr(' · 当前显示 {value_1} 项', value_1=self.model.rowCount()) if self.model.rowCount() != len(rows) else ''))
        self.summary.setToolTip(error or '\n'.join(status.get('errors', [])))

    def _ensure_active_language(self, *, retry=False):
        """One async initialization entry for new and existing projects."""
        if self._closed or not self.project or not self.store or self._active_language not in BUNDLED_TEMPLATES:
            return
        key = self._language_key()
        status = self._language_status()
        if key in self._language_initializations:
            self._refresh_language_summary()
            return
        if status['state'] == 'ready':
            self._language_errors.pop(key, None)
            self._refresh_language_summary()
            return
        if not retry and (status['state'] != 'uninitialized' or key in self._language_errors):
            self._refresh_language_summary()
            return
        self._language_errors.pop(key, None)
        project, project_id, language = key
        context_generation = self._view_generation
        job = self._job(lambda: ensure_air_language(project, language, expected_project_id=project_id),
            lambda _: None)
        if job:
            self._language_initializations[key] = job
            self._language_job_keys[job] = (key, context_generation)
            self._refresh_language_summary()

    def _finish_language_initialization(self, job, store, error):
        key, generation = self._language_job_keys.pop(job)
        if self._language_initializations.get(key) == job:
            self._language_initializations.pop(key, None)
        if error:
            self._language_errors[key] = error
        else:
            self._language_errors.pop(key, None)
        if self._closed or key[:2] != (self.project, self.project_id):
            return
        if generation != self._view_generation or key[2] != self._active_language:
            # An initialization may safely finish in its original project.
            # Its old view snapshot must not replace edits in the new view.
            if key[2] == self._active_language:
                self._job(lambda: load_air_store(key[0]), self._set_store, scoped=True)
            return
        if error:
            self._refresh_language_summary()
            return
        self._set_store(store)

    def retry_language_initialization(self):
        # Only an explicit click retries a failed read/write. Repaints, filters,
        # selection and page reopening never loop a failed initialization.
        self._ensure_active_language(retry=True)

    def _gsv_target_language(self):
        return GSV_TARGET_LANGUAGES[self._active_language]

    def _language_changed(self, *_):
        if self._language_loading or not hasattr(self, 'table'):
            return
        target = self.language.currentData()
        previous = self._active_language
        if target == previous:
            return
        if target not in ENABLED_LANGUAGES or not self._flush_text_writes():
            self._language_loading = True
            self.language.setCurrentIndex(self.language.findData(previous))
            self._language_loading = False
            return
        from .manual_export_support import close_manual_remedies
        close_manual_remedies(self)
        self._language_views[previous] = {
            'scroll': self.table.verticalScrollBar().value(),
            'selected': {self.model.rows[index.row()]['trigger_id']
                         for index in self.table.selectionModel().selectedRows()}}
        self._active_language = target
        self._view_generation += 1
        self._completed_snapshot, self._completed_problems, self._completed_jobs = {}, {}, {}
        self.model.set_export_completion({})
        self._completed_attempts.clear()
        self.wave.setEnabled(True)
        self.animation.stop()
        self._expanded = self.delegate.expanded = self._playback_trigger = ''
        self._transition_rows = []
        self._wave_pending.clear()
        self.model.waves.clear()
        self.model.wave_states.clear()
        self.table.clearSelection()
        self._clear_playback()
        self.completion_binding.set_context(self.project, dict(self.config, language=target))
        self.settings_panel.lock_target_language(self._gsv_target_language())
        self._set_store(self.store)
        for number in range(self.model.rowCount()):
            self.table.setRowHeight(number, 72)
        view = self._language_views.get(target, {})
        self.table.doItemsLayout()
        self.table.verticalScrollBar().setValue(view.get('scroll', 0))
        from PySide6.QtCore import QItemSelectionModel
        for number, row in enumerate(self.model.rows):
            if row['trigger_id'] in view.get('selected', set()):
                self.table.selectionModel().select(self.model.index(number, 0),
                    QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        records = [record for record in self.manager.records(self.project) if
                   self._request_language(record.request) == target]
        self._task_id = records[0].task_id if records else ''
        self._refresh_task()
        self._preparations_settled(str(self.project))

    @staticmethod
    def _request_language(request):
        context = request.parameters.get('air_voicepack') or request.parameters.get('air_context') or {}
        return context.get('language', 'zh') if context else None

    def _set_store(self, store):
        if self.project_id and store.get('project_id') != self.project_id:
            return
        if store.get('project_id') == self.store.get('project_id'):
            try:
                if datetime.fromisoformat(store['updated_at']) < datetime.fromisoformat(self.store['updated_at']):
                    return
            except (KeyError, ValueError, TypeError):
                pass
        previous_audio = {row['trigger_id']: row.get('current_audio') for row in self._rows()}
        self.store = copy.deepcopy(store)
        # Keep failed or newer edits visible until their own ordered write succeeds.
        for (language, trigger), text in self._text_pending.items():
            row = self.store.get('languages', {}).get(language, {}).get('items', {}).get(trigger)
            if row is not None:
                row['text'] = text
                row['ready'] = bool(text.strip())
                if row.get('current_audio'):
                    row['status'] = 'stale'
        for row in self._rows():
            audio = row.get('current_audio')
            old_audio = previous_audio.get(row['trigger_id'])
            if audio and old_audio and any(audio.get(field) != old_audio.get(field) for field in ('audio_id', 'sha256')):
                self._playback_modes[item_export_key(self._audio_item(row))] = 'prepared'
                self.model.waves.pop(row['trigger_id'], None)
        scrollbar = self.table.verticalScrollBar()
        position = scrollbar.value()
        previous_order = [row['trigger_id'] for row in self.model.rows]
        self.model.replace_rows(self._rows())
        if previous_order != [row['trigger_id'] for row in self.model.rows]:
            # Qt defers a reset model's item layout. Establish the new scroll
            # range before restoring the anchor or publishing import readiness;
            # otherwise an immediate scroll can be clamped to the old range.
            self.table.doItemsLayout()
        scrollbar.setValue(position)
        self._refresh_language_summary()
        self._ensure_active_language()
        self._position_editor()
        self._load_visible_waves()
        playback_row = self._current_playback_row()
        if playback_row and playback_row.get("current_audio"):
            self._bind_playback(playback_row)
        else:
            self._clear_playback()
        self._gate()

        # Mappings can finish their first safe initialization after the page's
        # descriptor was loaded. This only rereads saved authority, never ensure
        # or any audio/model operation.
        self.completion_binding.refresh()

    def _selected_track(self, current, _previous=None):
        if not current.isValid() or current.row() >= len(self.model.rows):
            return
        row = self.model.rows[current.row()]
        # Qt row selection is independent of the explicitly opened editor.
        # In particular, Ctrl/Shift or a text-cell click must not retarget it.
        if self._expanded:
            return
        if self.wave.selection or self._edit_busy:
            return
        if row['trigger_id'] != self._playback_trigger:
            self._clear_playback()
        self._playback_trigger = row['trigger_id']
        if self._adopt_completed_row(row):
            return
        if row.get('current_audio'):
            self._bind_playback(row)
        else:
            self._clear_playback()

    def _completed_changed(self, snapshot):
        self._completed_snapshot = copy.deepcopy(snapshot)
        if self._closed or not self.project:
            return
        # The completion snapshot is sufficient for a collapsed row's status.
        # Adoption and wave decoding remain limited to the selected/current item.
        self.model.set_export_completion(snapshot)
        row = self._current_playback_row()
        if row:
            pending = self._adopt_completed_row(row)
            if not pending and row.get('current_audio') and not self.wave.selection and not self._edit_busy:
                self._bind_playback(row)
                self._load_visible_waves()

    def _adopt_completed_row(self, row):
        """Consume only the shared monitor's exact, stable mapped destination."""
        if self._closed or not self.project or self._completed_snapshot.get('checking'):
            return False
        trigger = row['trigger_id']
        completed = self._completed_snapshot.get('completed', {}).get(trigger)
        origin = ((row.get('current_audio') or {}).get('metadata') or {}).get('completed_export')
        if not completed:
            if origin and (trigger in self._completed_snapshot.get('incomplete', {}) or
                           trigger in self._completed_snapshot.get('unknown', {})):
                reason = (self._completed_snapshot.get('unknown', {}).get(trigger) or
                          self._completed_snapshot.get('incomplete', {}).get(trigger))
                self._completed_problems[trigger] = str(reason)
                self.playback_controls.message(tr('成品文件不可用：{error}；项目内原音轨及编辑记录保留。', error=localize_message(str(reason))))
                self.player.stop()
            return False
        self._completed_problems.pop(trigger, None)
        stamp = (str(completed.get('path', '')), tuple(completed.get('fingerprint') or ()))
        observed = ((row.get('current_audio') or {}).get('metadata') or {}).get('completion_observed') or {}
        if observed and (str(observed.get('path', '')), tuple(observed.get('fingerprint') or ())) == stamp:
            return False
        if origin and (str(origin.get('path', '')), tuple(origin.get('fingerprint') or ())) == stamp:
            existing = self._prepared_record(self._audio_item(row)) or {}
            if existing.get('state') == 'ready':
                return False
        attempt = (str(self.project), self.speaker_id, self._active_language, self._view_generation, trigger, stamp)
        if attempt in self._completed_attempts or trigger in self._completed_jobs:
            return trigger in self._completed_jobs or trigger in self._completed_problems
        if (self._writes or self._edit_busy or self._export_id or self._text_pending or
                self.delegate._active_editor is not None or self.wave.selection):
            self.player.stop()
            self.summary.setText(tr('检测到本地成品，当前编辑尚未保存；原音轨已保留，完成编辑后重新选择此项。'))
            return False
        if self.manager.has_active(self.project):
            return False
        from voicepack_backend.land_audio import adopt_completed_export
        project, speaker, language, generation = self.project, self.speaker_id, self._active_language, self._view_generation
        config = dict(self.config, language=language)
        settings = copy.deepcopy(self.export_settings_panel.values())
        row = copy.deepcopy(row)
        self._completed_attempts.add(attempt)
        self._completed_jobs[trigger] = attempt
        self.wave.setEnabled(False)
        self.player.stop()
        self.playback_controls.show()
        self.playback_controls.message(tr('正在载入已完成音频，不进行响度处理…'))

        def done(result):
            self._completed_jobs.pop(trigger, None)
            self.wave.setEnabled(True)
            if (self.project, self.speaker_id, self._active_language, self._view_generation) != (project, speaker, language, generation):
                return
            item, track = result['item'], result['track']
            self.exporter.refresh_track(project, item, track)
            self._set_store(result['store'])

        def failed(error):
            self._completed_jobs.pop(trigger, None)
            self.wave.setEnabled(True)
            self._completed_problems[trigger] = error
            self.playback_controls.message(tr('成品音频载入失败：{error}', error=localize_message(error)))
            self.playback_controls.retry_button.show()
            self.playback_controls.retry_button.setEnabled(True)
            # Registration may have committed before a later copy/seal failed.
            # Read its authority back so an explicit retry resumes that source,
            # without inventing a second source or entering ordinary DSP.
            self._job(lambda: load_air_store(project), self._set_store, scoped=True)

        self._job(lambda: adopt_completed_export(project, row, copy.deepcopy(completed), settings, config,
            speaker_id=speaker), done, writing=True, scoped=True, on_error=failed)
        return True

    def _import_current_audio(self, path):
        self.import_audio(self._expanded or self._playback_trigger, path)

    def import_audio(self, trigger, path):
        """Use the existing external registry and once-only preparation pipeline."""
        if (not self.project or self._closed or self._writes or self._edit_busy or self._export_id
                or self._audio_import_cancel is not None or self.manager.has_active(self.project)):
            return
        if self.wave.selection:
            self.summary.setText(tr('当前音轨有未保存的选区或操作，已保留；请先完成或清空选区。'))
            return
        if not path or not self._flush_text_writes():
            return
        row = next((entry for entry in self._rows() if entry['trigger_id'] == trigger), None)
        if not row:
            self.summary.setText(tr('请选择当前槽位，并且只拖入一个本地音频文件。'))
            return
        if row.get('current_audio') and QMessageBox.question(self, tr('替换当前音轨'),
                tr('采用新来源后处理一次；旧音轨保留历史。继续？'),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        try:
            settings = copy.deepcopy(self.export_settings_panel.snapshot())
        except (ValueError, OSError) as exc:
            self.summary.setText(localize_message(str(exc)))
            return
        from voicepack_backend.air_voicepack import register_air_external_source
        project, speaker, language = self.project, self.speaker_id, self._active_language
        row, token = copy.deepcopy(row), threading.Event()
        observed = copy.deepcopy(self._completed_snapshot.get('completed', {}).get(trigger))
        self._audio_import_cancel = token
        self.player.stop()

        def register():
            return register_air_external_source(project, trigger, path, speaker, language=language,
                expected_text_revision=row['text_revision'],
                expected_audio_id=(row.get('current_audio') or {}).get('audio_id', ''),
                metadata={'text': row['text'], 'postprocess_settings': settings,
                    'completion_observed': observed}, cancelled=token.is_set)

        def registered(store):
            item = copy.deepcopy(store['external_summary']['item'])
            self._completed_problems.pop(trigger, None)
            completed = self._completed_snapshot.get('completed', {}).get(trigger)
            if completed:
                # The explicit new source wins over an unchanged older export.
                # A later directory-file replacement has a new fingerprint.
                stamp = (str(completed.get('path', '')), tuple(completed.get('fingerprint') or ()))
                self._completed_attempts.add((str(project), speaker, language,
                    self._view_generation, trigger, stamp))
            self._playback_trigger = trigger
            if token.is_set():
                self._cancelled_import_sources.add(item['task_id'])
            else:
                identifier = self.exporter.ensure_prepared(project, self.project_id, item, settings,
                    speaker_id=speaker, task_id=item['task_id'], ffmpeg_path=str(get_tool_paths().export_ffmpeg))
                if identifier:
                    self._export_id = identifier
                    self._export_jobs[identifier] = {'operation': 'import_audio', 'project': project,
                        'language': language, 'items': [item], 'source_id': item['task_id']}
            self._set_store(store)
            self._refresh_task()

        self._audio_import_job = self._job(register, registered, writing=True, scoped=True)
        self._refresh_task()

    def import_lyrics(self, path=None):
        if not self._flush_text_writes():
            return
        if not isinstance(path, (str, Path)):
            path, _ = QFileDialog.getOpenFileName(self, tr('打开空战台词表（不修改来源）'),
                str(self.project or ''), 'Excel (*.xlsx)')
        if not path or not self.project:
            return
        project, language = self.project, self._active_language
        self.summary.setText(tr('正在只读核验台词表与65项映射…'))
        self._job(lambda: read_air_mapping(path, language=language),
                  lambda mapping: self._confirm_import(project, mapping), scoped=True)

    def _confirm_import(self, project, mapping):
        if mapping.get('structural_errors'):
            details = '\n'.join(f"{issue.get('cell', tr('条目'))}：{issue['message']}"
                                for issue in mapping['structural_errors'])
            self.summary.setText(tr('台词表结构无效，当前台词和音频未更改：{value_1}', value_1=details))
            self.summary.setToolTip(details)
            return
        language = mapping.get('language', self._active_language)
        if language not in ENABLED_LANGUAGES:
            self.summary.setText(tr('台词表语言必须为中文、日语或英语。'))
            return
        if language != self._active_language:
            self.language.setCurrentIndex(self.language.findData(language))
            if self._active_language != language:
                return
        if self.ensure_identity is not None:
            self.ensure_identity()
        if mapping.get('issues'):
            details = '\n'.join(f"{issue['cell']}：{issue['message']}" for issue in mapping['issues'])
            QMessageBox.warning(self, tr('发现真实映射问题'), tr('{value_1}\n这些条目将保留并标明问题，不会静默跳过。', value_1=details))
        if self._rows():
            reply = QMessageBox.question(self, tr('合并台词来源'),
                tr('将核验并合并新来源。用户编辑与已生成音频不会覆盖；有差异的源台词会保留为待采用更新。继续？'))
            if reply != QMessageBox.StandardButton.Yes:
                return
        def work():
            store, changes = import_air_mapping(project, mapping, language=language)
            diagnostic_path = project / 'air_voicepack' / 'mapping'
            if language != 'zh':
                diagnostic_path /= language
            write_mapping_manifest(store, diagnostic_path, language)
            return store, changes
        def imported(value):
            self._set_store(value[0])
            conflicts = value[1].get('conflicts', [])
            if conflicts and self.project == project and self._active_language == language and not self._closed:
                from voicepack_backend.storage import object_hash
                expected_sha = object_hash(value[0]['languages'][language])
                expected_id = value[0]['project_id']
                dialog = QMessageBox(self)
                dialog.setWindowTitle(tr('新来源差异已保留'))
                dialog.setText(tr('{value_1} 项存在来源差异；现有编辑与音频未覆盖。', value_1=len(conflicts)))
                dialog.setInformativeText(tr('采用表中正文会更新当前语言文本。音频、剪辑及历史保留，文本改变的旧音频标为待重新生成。'))
                dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
                dialog.button(QMessageBox.StandardButton.Yes).setText(tr('采用表中正文'))
                dialog.button(QMessageBox.StandardButton.Cancel).setText(tr('保留当前文本'))
                dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)
                import json
                dialog.setDetailedText(json.dumps(conflicts, ensure_ascii=False, indent=2))
                if dialog.exec() == QMessageBox.StandardButton.Yes:
                    self._job(lambda: adopt_air_mapping(project, mapping, language,
                        expected_language_sha=expected_sha, expected_project_id=expected_id),
                        self._set_store, writing=True, scoped=True)
        self._job(work, imported, writing=True)

    def edit_text(self, trigger, text, language=None):
        project, language = self.project, language or self._active_language
        key = language, trigger
        sequence = self._text_sequences.get(key, 0) + 1
        self._text_sequences[key] = sequence
        self._text_pending[key] = text
        self._text_errors.pop(key, None)
        def saved(store):
            if self._text_sequences.get(key) == sequence:
                self._text_pending.pop(key, None)
                self._text_errors.pop(key, None)
            self._set_store(store)
        def failed(error):
            if self._text_sequences.get(key) == sequence:
                self._text_errors[key] = error
        self._job(lambda: update_air_text(project, trigger, text, language=language),
                  saved, writing=True, on_error=failed)

    def retry_text_writes(self):
        for (language, trigger), _error in list(self._text_errors.items()):
            text = self._text_pending.get((language, trigger))
            if text is not None:
                self.edit_text(trigger, text, language=language)

    def _flush_text_writes(self, *, retry=False):
        if self._flushing_text:
            self.summary.setText(tr('文本正在提交，请等待当前保存完成。'))
            return False
        self._flushing_text = True
        try:
            return self._wait_text_writes(retry=retry)
        finally:
            self._flushing_text = False
            self._gate()

    def _wait_text_writes(self, *, retry=False):
        self.delegate.commit_active_editor()
        if retry:
            self.retry_text_writes()
        deadline = time.monotonic() + 5
        while self._writes and time.monotonic() < deadline:
            loop = QEventLoop()
            QTimer.singleShot(20, loop.quit)
            loop.exec()
        if self._writes:
            self.summary.setText(tr('文本仍在安全写入，请等待完成后再保存或切换。'))
            return False
        if self._text_errors:
            details = '；'.join(f'{language}/{trigger}：{error}' for (language, trigger), error in self._text_errors.items())
            self.summary.setText(tr('文本未提交，输入已保留；可重试保存：{value_1}', value_1=details))
            return False
        return True

    def save_lyrics(self, _checked=False, *, destination=None, choose=False):
        if not self.project or self._lyrics_saving or not self._flush_text_writes(retry=True):
            return
        project, language = self.project, self._active_language
        name = self.config.get('name', '')
        try:
            suggested = get_air_lyrics_path(project, language=language, project_name=name)
            if choose:
                destination, _ = QFileDialog.getSaveFileName(self, tr('保存可复用台词表'),
                    str(suggested), 'Excel (*.xlsx)')
                if not destination:
                    return
            path = Path(destination).resolve() if destination else suggested
            if path.suffix.lower() != '.xlsx':
                path = path.with_suffix('.xlsx')
            expected, replace_existing = None, False
            if path.exists():
                expected = file_hash(path)
                reply = QMessageBox.question(self, tr('台词表已存在'),
                    tr('{value_1}\n替换此台词表并保留备份？', value_1=path),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No)
                if reply != QMessageBox.StandardButton.Yes:
                    return
                replace_existing = True
            self._lyrics_saving = True
            self.summary.setText(tr('正在保存最新已提交文本与触发映射…'))
            def work():
                return write_air_lyrics(project, language=language, destination=path,
                    project_name=name, replace=replace_existing, expected_target_sha=expected)
            def done(result):
                self._lyrics_saving = False
                if result.get('store'):
                    self._set_store(result['store'])
                self.summary.setText(tr('台词表已保存：{value_1}{value_2}', value_1=str(result['path']), value_2=tr(' · 旧文件备份：') + str(result['backup_path']) if result.get('backup_path') else ''))
                self.summary.setToolTip(str(result['path']))
            def failed(_error):
                self._lyrics_saving = False
            self._job(work, done, writing=True, on_error=failed)
        except (OSError, ValueError) as exc:
            self._lyrics_saving = False
            self.summary.setText(tr('台词表未保存，原文件和输入保留：{value_1}', value_1=localize_message(str(exc))))

    def open_lyrics_directory(self):
        if not self.project:
            return
        try:
            path = get_air_lyrics_path(self.project, self._active_language, self.config.get('name', '')).parent
            path.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        except (OSError, ValueError) as exc:
            self.summary.setText(tr('无法打开台词表保存目录：{value_1}', value_1=localize_message(str(exc))))

    def _filter(self, *_):
        self.model.query, self.model.filter = self.search.text(), self.filter.currentData()
        self.model.replace_rows(self._rows())
        if not any(row['trigger_id'] == self._expanded for row in self.model.rows):
            self.expand_row('')
        self._load_visible_waves()
        self._refresh_language_summary()

    def _gate(self):
        active = bool(self.project and any(r.status in ACTIVE_STATUSES and r.request.parameters.get('air_voicepack')
            for r in self.manager.records(self.project)))
        reason = self.settings_panel.gate_reason() if self.project else tr('尚未选择项目。')
        initialized = bool(self.store and self._language_status()['state'] == 'ready')
        self.import_button.setEnabled(bool(self.project) and initialized and not self._writes)
        self.open_lyrics_action.setEnabled(bool(self.project) and not self._writes)
        self.save_lyrics_as_action.setEnabled(bool(self.project) and initialized and not self._writes)
        self.retry_text_action.setEnabled(bool(self._text_errors) and not self._writes)
        self.language.setEnabled(bool(self.project) and not self._writes and not self._edit_busy)
        self.model.editable = initialized and not self._lyrics_saving and not self._flushing_text
        self.delegate.can_generate = not reason and not active and not self._writes and not self._text_errors and not self._closed
        self.delegate.can_generate = self.delegate.can_generate and not self._export_id and self._audio_import_cancel is None
        can_import = (bool(self.project) and initialized and not active and not self._writes and
            not self._closed and not self._edit_busy and not self._export_id and self._audio_import_cancel is None)
        self.table.allow_import = can_import
        self.wave.set_import_enabled(can_import and bool(self._expanded or self._playback_trigger))
        self.export_button.setEnabled(bool(self.project) and not self._export_id and not self._export_submitting)
        self.playback_controls.retry_button.setEnabled(bool(self._current_playback_row()) and not self._export_id and not self._export_submitting)
        self.table.viewport().update()

    def generate_one(self, trigger, overwrite=False):
        """Freeze one explicit trigger; selection never starts synthesis."""
        if not self.project or not self._flush_text_writes():
            return
        try:
            if not isinstance(trigger, str) or not trigger:
                raise ValueError(tr('请通过台词行的生成按钮逐条制作。'))
            reason = self.settings_panel.gate_reason()
            if reason:
                raise ValueError(reason)
            if any(r.status in ACTIVE_STATUSES and r.request.parameters.get('air_voicepack') for r in self.manager.records(self.project)):
                raise ValueError(tr('本项目已有空战合成任务，结束后可继续提交。'))
            items = freeze_air_items(self.store, ids=[trigger], language=self._active_language, overwrite=overwrite)
            if not items:
                self.summary.setText(tr('该条目已完成或文本不可生成；请检查该行状态，已有音频可在该行重新生成。'))
                return
            if len(items) != 1 or items[0]['item_id'] != trigger:
                raise ValueError(tr('单条生成请求与所选触发不匹配。'))
            if not self.save_current():
                return
            context = {'language': self._active_language, 'items': copy.deepcopy(items)}
            request = self.settings_panel.request_for_items(items, context)
            parameters = copy.deepcopy(request.parameters)
            parameters.update(items=copy.deepcopy(items), air_voicepack=context, text=items[0]['text'], text_lang=self._gsv_target_language())
            request = replace(request, parameters=parameters, postprocess_settings=self.export_settings_panel.snapshot())
            self._task_id = self.manager.submit(request)
            self.session_controls.generation_started()
            self.task_submitted.emit(self._task_id)
            self.summary.setText(tr('已冻结此条台词、模型和参考设置；运行中编辑不会改变本次任务。'))
            self._gate()
        except (ValueError, OSError) as exc:
            self.summary.setText(tr('无法开始生成：{value_1}', value_1=localize_message(str(exc))))

    def row_action(self, trigger, action):
        row = next((row for row in self._rows() if row['trigger_id'] == trigger), None)
        if not row:
            return
        if action == 'expand':
            self.expand_row('' if trigger == self._expanded else trigger)
        elif action == 'play' and row.get('current_audio'):
            if trigger != self._expanded and (self.wave.selection or self._edit_busy):
                self.summary.setText(tr('当前音轨有未保存的选区或操作，已保留；请先完成或清空选区。'))
                return
            self._playback_trigger = trigger
            self._bind_playback(row)
            self.player.replay()
        elif action == 'generate':
            if not self.delegate.can_generate or not row.get('ready'):
                self.summary.setText(tr('无法生成：{value_1}', value_1=self.settings_panel.gate_reason() or tr('任务运行中、草稿写入中或文本待确认。')))
                return
            if row.get('current_audio'):
                if QMessageBox.question(self, tr('重新生成'), tr('新结果成功后才替换当前音频；失败时旧结果保留。继续？')) != QMessageBox.StandardButton.Yes:
                    return
            self.generate_one(trigger, overwrite=True)
        elif action == 'export':
            self.export_rows(ids=[trigger])

    def _task_changed(self, identifier):
        record = self.manager.get(identifier)
        if not record or not self.project or record.request.project_path != self.project or self._request_language(record.request) is None:
            return
        if self._request_language(record.request) == self._active_language:
            self._task_id = identifier
            self._refresh_task()
        self._preparations_settled(str(self.project))

    def _air_updated(self, project, store, task_id, error):
        if self.project != Path(project).resolve() or self._closed:
            return
        if error:
            self.summary.setText(tr('音频登记失败，产物仍保留，可重新打开重试：{value_1}', value_1=localize_message(error)))
        elif store is not None:
            self._set_store(store)
            conflicts = store.get('apply_summary', {}).get('conflicts', [])
            if conflicts:
                self.summary.setText(tr('{value_1} 项运行期间已编辑或改变音频，生成结果保留在历史中，未覆盖当前成果。', value_1=len(conflicts)))

    def _refresh_task(self):
        record = self.manager.get(self._task_id) if self._task_id else None
        self.task_device_summary.set_record(record)
        if self._export_id or self._audio_import_cancel is not None:
            self.cancel.setEnabled(True)
            self.task_status.setText(tr('音轨或导出处理中'))
            self.progress.setRange(0, 0)
            return
        if not record:
            self.cancel.setEnabled(False)
            self.retry.setEnabled(False)
            self.task_status.setText(tr('当前语言尚无生成任务'))
            self.progress.setRange(0, 100)
            self.progress.setValue(0)
            return
        names = {'queued': tr('排队'), 'preflighting': tr('预检'), 'running': tr('运行中'), 'cancelling': tr('取消中'),
            'succeeded': tr('完成'), 'partial': tr('部分完成'), 'paused': tr('已暂停'), 'cancelled': tr('已取消'), 'failed': tr('失败'), 'interrupted': tr('中断')}
        stats = (record.result_data or {}).get('stats', {})
        counts = tr(' · 成功 {value_1}／失败 {value_2}／未执行 {value_3}', value_1=stats.get('succeeded', 0), value_2=stats.get('failed', 0), value_3=stats.get('pending', 0)) if stats else ''
        self.task_status.setText(names.get(str(record.status), str(record.status)) + ' · ' + localize_message(str(record.message or record.stage or '')) + counts +
                                 (' · ' + localize_message(record.error[:120]) if record.error else ''))
        self.task_status.setToolTip(self.task_status.text())
        self.progress.setRange(0, 0 if record.progress is None and record.status in ACTIVE_STATUSES else 100)
        if record.progress is not None:
            self.progress.setValue(round(record.progress * 100))
        self.cancel.setEnabled(record.status in ACTIVE_STATUSES)
        single = AudioWorkspace._is_single_request(record)
        self.retry.setEnabled(single and record.status not in ACTIVE_STATUSES and str(record.status) in ('partial', 'paused', 'failed', 'cancelled', 'interrupted'))
        self.retry.setToolTip(tr('使用原冻结参数重试此条台词。') if single else
            tr('历史多条任务不再提供批量重试；请在需要重做的台词行逐条生成。'))
        if self.log.isVisible():
            text = '\n'.join(self.manager.read_log(record.task_id).splitlines()[-1000:])
            if text != self.log.toPlainText():
                self.log.setPlainText(text)
                self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())
        self._gate()

    def cancel_task(self):
        if self._audio_import_cancel is not None:
            self._audio_import_cancel.set()
            self.summary.setText(tr('正在取消音频处理；已成功项及旧文件保留。'))
            return
        if self._export_id:
            job = self._export_jobs.get(self._export_id, {})
            if job.get('operation') == 'import_audio':
                self._cancelled_import_sources.add(job['source_id'])
            cancellation = self.exporter.pending.get(self._export_id)
            if cancellation:
                cancellation.set()
                self.summary.setText(tr('正在取消音频处理；已成功项及旧文件保留。'))
            return
        if self._task_id:
            self.manager.cancel(self._task_id)

    def retry_failed(self):
        try:
            record = self.manager.get(self._task_id) if self._task_id else None
            if not AudioWorkspace._is_single_request(record):
                raise ValueError(tr('历史多条任务不能批量重试，请在对应台词行逐条生成。'))
            self._task_id = self.manager.retry_failed_inference(self._task_id)
            self.task_submitted.emit(self._task_id)
        except (ValueError, OSError) as exc:
            self.summary.setText(tr('无法重试：{value_1}', value_1=localize_message(str(exc))))

    def _resize_columns(self):
        width = max(650, self.table.viewport().width() - 4)
        for i, fraction in enumerate((.23, .30, .26, .21)):
            self.table.setColumnWidth(i, round(width * fraction))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Keep the real lyric list usable at 960x640; settings remain independently
        # scrollable instead of forcing their full preferred height on the table.
        if hasattr(self, 'settings_scroll'):
            expanded = self.export_settings_panel.toggle.isChecked() or self.export_settings_panel.processing_toggle.isChecked()
            reserve = (590 if self.export_settings_panel.toggle.isChecked() and self.export_settings_panel.processing_toggle.isChecked()
                else 550 if expanded else 430)
            settings_height = max(40 if expanded else 100, min(238, self.height() - reserve))
            self.export_settings_panel.details.setMaximumHeight(110 if self.height() < 720 else 172)
            self.export_settings_panel.processing_details.setMaximumHeight(88 if self.height() < 720 else 100)
            self.settings_scroll.setMinimumHeight(settings_height)
            self.settings_scroll.setMaximumHeight(settings_height)
            self.settings_section.setContentHeight(settings_height)

    def _resize_export_layout(self, *_):
        from PySide6.QtGui import QResizeEvent
        self.resizeEvent(QResizeEvent(self.size(), self.size()))

    def eventFilter(self, watched, event):
        from PySide6.QtCore import QEvent
        if watched is self.table.viewport() and event.type() == QEvent.Type.Resize:
            self._resize_columns()
            self._position_editor()
        return super().eventFilter(watched, event)

    def _load_visible_waves(self, *_):
        if self._closed or not self.project:
            return
        top = max(0, self.table.rowAt(0))
        bottom = self.table.rowAt(self.table.viewport().height() - 1)
        if bottom < 0:
            bottom = min(len(self.model.rows) - 1, top + 12)
        for row in self.model.rows[top:bottom + 1]:
            audio = row.get('current_audio')
            if not audio:
                continue
            item = self._audio_item(row)
            self._load_track(item)
            source_descriptor = self._playback_descriptor(row)
            if self.model.wave_states.get(row['trigger_id']) != source_descriptor['state']:
                self.model.wave_states[row['trigger_id']] = source_descriptor['state']
                self.table.viewport().update()
            if not source_descriptor['path']:
                if row['trigger_id'] in self.model.waves:
                    self.model.waves.pop(row['trigger_id'], None)
                    self.table.viewport().update()
                if self._expanded == row['trigger_id']:
                    self.wave.set_wave({'peaks': [], 'frames': 0, 'sample_rate': 48000})
                continue
            trigger = row['trigger_id']
            signature = (audio['sha256'], source_descriptor['preparation_id'],
                source_descriptor['sha256'], source_descriptor['path'], source_descriptor['role'])
            if self.model.waves.get(trigger, {}).get('signature') == signature or (trigger, signature) in self._wave_pending:
                continue
            if trigger in self.model.waves:
                self.model.waves.pop(trigger, None)
                self.table.viewport().update()
                if self._expanded == trigger:
                    self.wave.set_wave({})
            self._wave_pending.add((trigger, signature))
            path = source_descriptor['path']
            track = copy.deepcopy(self._prepared_record(item))
            def work(path=path, track=track, signature=signature):
                if signature[2] and file_hash(path) != signature[2]:
                    raise ValueError(tr('音轨文件已改变，当前波形不能使用旧准备记录。'))
                pcm = read_pcm_wave(path)
                # The selected delivery supplies amplitude. Crop coordinates
                # stay in the current clip's native processed-base timeline.
                frames, rate = native_track_timeline(track)
                if frames is None or rate is None:
                    clip = read_pcm_wave(track['audio_path'])
                    frames, rate = clip['frame_count'], clip['rate']
                duration_difference = abs(pcm['frame_count'] / pcm['rate'] - frames / rate)
                if duration_difference > max(1 / pcm['rate'], 1 / rate) + 1e-9:
                    raise ValueError(tr('导出规格预览与音轨时长不匹配，不能映射裁剪选区。'))
                return {'peaks': waveform_peaks(pcm, bins=600), 'frames': frames,
                        'sample_rate': rate, 'signature': signature}
            def done(value, trigger=trigger, signature=signature):
                self._wave_pending.discard((trigger, signature))
                current = next((row.get('current_audio') for row in self._rows() if row['trigger_id'] == trigger), None)
                if not current or current['sha256'] != signature[0]:
                    return
                current_row = next((row for row in self._rows() if row['trigger_id'] == trigger), None)
                latest_source = self._playback_descriptor(current_row)
                latest = (current['sha256'], latest_source['preparation_id'], latest_source['sha256'],
                    latest_source['path'], latest_source['role'])
                if latest != signature:
                    return
                self.model.waves[trigger] = value
                self.table.viewport().update()
                if self._expanded == trigger:
                    self.wave.set_wave(value)
            def failed(error, trigger=trigger, signature=signature):
                self._wave_pending.discard((trigger, signature))
                current_row = next((entry for entry in self._rows() if entry['trigger_id'] == trigger), None)
                if not current_row or not current_row.get('current_audio'):
                    return
                latest_source = self._playback_descriptor(current_row)
                latest = (current_row['current_audio']['sha256'], latest_source['preparation_id'],
                    latest_source['sha256'], latest_source['path'], latest_source['role'])
                if latest != signature:
                    return
                self.model.waves[trigger] = {'signature': signature, 'peaks': [], 'frames': 0,
                    'sample_rate': 48000, 'error': error}
                self.model.wave_states[trigger] = 'error'
                if self._expanded == trigger:
                    self.wave.set_wave({})
                playback_row = self._current_playback_row()
                if playback_row and playback_row['trigger_id'] == trigger:
                    self.player.set_audio(None)
                    self.playback_controls.message(tr('音轨文件校验失败：{value_1}', value_1=localize_message(error)))
            self._job(work, done, wave=True,
                      on_error=failed)

    def expand_row(self, trigger):
        if trigger != self._expanded and (self.wave.selection or self._edit_busy):
            self.summary.setText(tr('当前音轨有未保存的选区或操作，已保留；请先完成或清空选区。'))
            return
        self.animation.stop()
        old = self._expanded
        row = next((r for r in self.model.rows if r['trigger_id'] == trigger), None)
        if trigger and not row:
            return
        self._closing = not bool(trigger)
        if not trigger and not any(r['trigger_id'] == old for r in self.model.rows):
            self._finish_animation()
            return
        if self.wave.isVisible():
            self._wave_start_rect = QRectF(self.wave.geometry())
        elif trigger:
            number = next(i for i, item in enumerate(self.model.rows) if item['trigger_id'] == trigger)
            compact = self.table.visualRect(self.model.index(number, 2)).adjusted(8, 8, -8, -8)
            self._wave_start_rect = QRectF(compact.x(), self.table.rowViewportPosition(number) + 8, compact.width(), 56)
        self._wave_start_scroll = self.table.verticalScrollBar().value()
        self._animation_fraction = 0.0
        self._transition_rows = []
        for i, item in enumerate(self.model.rows):
            height = self.table.rowHeight(i)
            target = 222 if item['trigger_id'] == trigger else 72
            if height != target:
                self._transition_rows.append((item['trigger_id'], height, target))
        self._expanded, self.delegate.expanded = trigger or old, trigger or old
        if trigger:
            self.wave.set_wave(self.model.waves.get(trigger, {}))
            self._playback_trigger = trigger
            self._bind_playback(row)
            self.wave.show()
        self.animation.setStartValue(0.0)
        self.animation.setEndValue(1.0)
        if animations_enabled():
            self.animation.start()
        else:
            self._animate_height(1.0)
            self._finish_animation()
        self._selection_changed(None)
        self._load_visible_waves()
        self._gate()

    def _animate_height(self, value):
        self._animation_fraction = float(value)
        by_key = {key: (start, end) for key, start, end in self._transition_rows}
        for i, row in enumerate(self.model.rows):
            if row['trigger_id'] in by_key:
                start, end = by_key[row['trigger_id']]
                self.table.setRowHeight(i, round(start + (end - start) * float(value)))
        self._position_editor()

    def _finish_animation(self):
        if self._closing:
            self._expanded, self.delegate.expanded = '', ''
            self.wave.hide()
            self.edit_controls.hide()
        self.table.viewport().update()

    def _position_editor(self, *_):
        for i, row in enumerate(self.model.rows):
            if row['trigger_id'] == self._expanded:
                height = self.table.rowHeight(i)
                amount = self._animation_fraction
                compact = self.table.visualRect(self.model.index(i, 2)).adjusted(8, 8, -8, -8)
                y = self.table.rowViewportPosition(i)
                target = (QRectF(compact.x(), y + 8, compact.width(), 56) if self._closing else
                          QRectF(12, y + 76, self.table.viewport().width() - 24, 91))
                start = QRectF(self._wave_start_rect or target)
                start.translate(0, self._wave_start_scroll - self.table.verticalScrollBar().value())
                rect = QRectF(start.x() + (target.x() - start.x()) * amount,
                    start.y() + (target.y() - start.y()) * amount,
                    start.width() + (target.width() - start.width()) * amount,
                    start.height() + (target.height() - start.height()) * amount)
                self.wave.setGeometry(rect.toRect())
                self.edit_controls.setGeometry(12, y + 176, self.table.viewport().width() - 24, 36)
                self.edit_controls.setVisible(not self._closing and amount > .8)
                self.wave.raise_()
                self.edit_controls.raise_()
                return

    def _selection_changed(self, selection):
        valid = bool(selection and selection[1] > selection[0] and not self._edit_busy)
        self.keep.setEnabled(valid)
        self.remove.setEnabled(valid and selection[1] - selection[0] < self.wave.frames)
        row = next((r for r in self._rows() if r['trigger_id'] == self._expanded), {})
        track = self._prepared_record(self._audio_item(row)) if row.get('current_audio') else None
        state = (track or {}).get('edit_state') or {}
        self.undo.setEnabled(bool(state.get('undo')) and not self._edit_busy)
        self.restore.setEnabled(bool(state and state.get('segments') != [[0, state.get('original_frames')]]) and not self._edit_busy)

    def trim(self, operation):
        row = next((r for r in self._rows() if r['trigger_id'] == self._expanded), None)
        if not row or not row.get('current_audio') or self._edit_busy:
            return
        if operation in ('keep', 'remove') and not self.wave.selection:
            return
        item = copy.deepcopy(self._audio_item(row))
        track = copy.deepcopy(self._prepared_record(item))
        if not track or track.get('state') != 'ready' or not track_record_is_current(track, item):
            self.summary.setText(tr('音轨尚未就绪；请检查生成任务或手动确认。'))
            return
        trigger, project, selection = row['trigger_id'], self.project, self.wave.selection
        self._edit_busy = True
        self.player.stop()
        self._selection_changed(None)
        def work():
            return commit_track_edit(project, item, track, operation, selection=selection)
        def done(updated_track):
            self._edit_busy = False
            current_row = next((r for r in self._rows() if r['trigger_id'] == trigger), None)
            self.exporter.refresh_track(project, item, updated_track)
            if not current_row or not track_record_is_current(updated_track, self._audio_item(current_row)):
                return
            self._playback_modes[item_export_key(self._audio_item(current_row))] = 'prepared'
            self.model.waves.pop(trigger, None)
            self._bind_playback(current_row)
            self.wave.clear_selection()
            self._selection_changed(None)
            self._load_visible_waves()
        def failed(_):
            self._edit_busy = False
            self._selection_changed(self.wave.selection)
        self._job(work, done, writing=True, on_error=failed)

    def _audio_item(self, row):
        return air_audio_item(row, self.language.currentData())

    def _start_export(self, rows, *, destination=None, delivery_settings_override=None):
        if not self.project or self._export_id or self._export_submitting or not rows:
            return
        self._export_submitting = True
        project, project_id, speaker_id, config = self.project, self.project_id, self.speaker_id, copy.deepcopy(self.config)
        rows, language = copy.deepcopy(rows), self.language.currentData()
        try:
            protected = reference_protected_paths(current=self.settings_panel.settings())
            for row in rows:
                owner = self.manager.get(row["current_audio"].get("task_id", ""))
                if owner:
                    protected.extend(reference_protected_paths(owner.request))
            settings = self.export_settings_panel.snapshot()
            if delivery_settings_override:
                settings.update(copy.deepcopy(delivery_settings_override))
            if self.project != project or self.speaker_id != speaker_id or self._active_language != language:
                return
            if not isinstance(destination, (str, Path)):
                destination = export_directory(project, config, settings, language=language, air=True)
            items = [self._audio_item(row) for row in rows]
            for item in items:
                self._load_track(item)
            blocked = []
            blocked = [item for item in items if (self._prepared_record(item) or {}).get('state') != 'ready']
            if blocked:
                blocked_ids = {item['item_id'] for item in blocked}
                items = [item for item in items if item['item_id'] not in blocked_ids]
                if not items:
                    details = blocked_track_summary([self._prepared_record(item) for item in blocked])
                    self.summary.setText(tr('{value_1} 项音轨尚未就绪（{value_2}）；请检查生成任务或手动确认后再导出。', value_1=len(blocked), value_2=details))
                    return
            prepared_records = {item['item_id']: copy.deepcopy(self._prepared_record(item)) for item in items}
            expected, replace = confirm_export_targets(self, destination, items)
            if expected is None or self.project != project or self.speaker_id != speaker_id or self._active_language != language:
                return
            identifier = self.exporter.start({'operation': 'publish', 'items': items, 'destination': destination,
                'project_path': project, 'project_id': project_id, 'speaker_id': speaker_id,
                'task_id': uuid.uuid4().hex, 'settings': settings, 'preview': False,
                'track_records': prepared_records,
                'replace_existing': replace, 'expected_targets': expected,
                'ffmpeg_path': str(get_tool_paths().export_ffmpeg), 'protected_paths': protected})
            self._export_id = identifier
            self._export_jobs[identifier] = {'project': project, 'language': language,
                'items': items, 'settings': settings, 'not_ready': blocked, 'destination': destination}
            self.summary.setText(tr('导出处理中：{value_1} 项；目标 {value_2}{value_3}', value_1=len(items), value_2=destination, value_3=tr(' · 未就绪 {value_1} 项未发布', value_1=len(blocked)) if blocked else ''))
            if blocked:
                self.summary.setToolTip(tr('未就绪：\n{value_1}', value_1='\n'.join((item['filename'] + ' · ' + preparation_message(self._prepared_record(item)) for item in blocked))))
        except (ValueError, OSError) as exc:
            self.summary.setText(tr('无法开始音频处理：{value_1}', value_1=localize_message(str(exc))))
        finally:
            self._export_submitting = False
            self._gate()
            self._refresh_task()

    def export_rows(self, selected=False, ids=None, destination=None):
        if selected:
            ids = {self.model.rows[i.row()]['trigger_id'] for i in self.table.selectionModel().selectedRows()}
        rows = [row for row in self._rows() if (ids is None or row['trigger_id'] in ids) and row.get('status') == 'completed']
        if not rows:
            self.summary.setText(tr('没有可导出的最新已完成项；旧音频或未完成项不会静默导出。'))
            return
        self._start_export(rows, destination=destination)

    def retry_preparation(self):
        row = self._current_playback_row()
        if row and row['trigger_id'] in self._completed_problems:
            trigger = row['trigger_id']
            self._completed_attempts = {attempt for attempt in self._completed_attempts if attempt[4] != trigger}
            self._completed_problems.pop(trigger, None)
            self._adopt_completed_row(row)
            return
        if row and row.get('current_audio'):
            retry = getattr(self.exporter, 'retry_preparation', None)
            if callable(retry) and not self.export_settings_panel.dirty and not self._export_id:
                item = self._audio_item(row)
                track = self._prepared_record(item) or {}
                if track.get('track_id') or track.get('base_id') or track.get('locked_track'):
                    self.summary.setText(tr('已保存音轨不能重新执行处理；请检查文件或重新生成。'))
                    return
                retry(project_path=self.project, project_id=self.project_id, item=item,
                    settings=self.export_settings_panel.values(), speaker_id=item.get('speaker_id', self.speaker_id),
                    task_id=item.get('task_id', ''))

    def _export_progress(self, identifier, done, total):
        if identifier == self._export_id:
            operation = self._export_jobs.get(identifier, {}).get('operation')
            self.summary.setText(tr('成品复制 {value_1}/{value_2}，all保留。', value_1=done, value_2=total) if operation == 'distribute_air_exports'
                else tr('音频处理 {value_1}/{value_2}，原音频保持不变。', value_1=done, value_2=total))

    def distribute_chinese_exports(self):
        if not self.project or self._export_id or self._closed:
            return
        if self.config.get('layout_version', 1) != 2:
            QMessageBox.information(self, tr('分配中文成品'), tr('请先通过项目管理完成规范化迁移，再分配中文all成品。'))
            return
        if not self._flush_text_writes():
            return
        self._start_distribution_job('audit_air_distribution')

    def _start_distribution_job(self, operation, input_signature=None):
        arguments = {'operation': operation, 'project_path': self.project, 'language': 'zh'}
        if input_signature is not None:
            arguments['expected_input_signature'] = input_signature
        identifier = self.exporter.start(arguments)
        self._export_id = identifier
        self._export_jobs[identifier] = {'project': self.project, 'operation': operation,
            'view_generation': self._view_generation}
        self.summary.setText(tr('正在核对中文65项正式成品…') if operation == 'audit_air_distribution'
                             else tr('正在复制已核验中文成品，all保留…'))
        self._gate()

    def _distribution_finished(self, job, result, error):
        if (result or {}).get('cancelled'):
            self.summary.setText(tr('分配已取消；all和原目标成果保留。'))
            return
        issues = (result or {}).get('issues', [])
        if error or issues or (job['operation'] == 'audit_air_distribution' and not (result or {}).get('ok')):
            message = localize_message(error) or tr('中文65项正式成品尚不完整或含旧修订，三个目录未发布。')
            self.summary.setText(message)
            dialog = QMessageBox(self)
            dialog.setWindowTitle(tr('中文成品分配未完成'))
            dialog.setIcon(QMessageBox.Icon.Warning)
            counts = (result or {}).get('counts', {})
            dialog.setText(message)
            dialog.setInformativeText(tr('已核验 %s / 65；缺少登记 %s；过期或无效 %s。') % (
                counts.get('ready', 0), counts.get('missing', 0), counts.get('invalid', 0)))
            dialog.setDetailedText('\n'.join('%s：%s' % (row.get('filename', ''), row.get('reason', '')) for row in issues))
            dialog.exec()
            return
        if job['operation'] == 'audit_air_distribution':
            answer = QMessageBox.question(self, tr('分配中文正式成品'),
                tr('已核验中文all的65项当前正式成品。\n将复制至betty（62）、rita（59）、xiao906（43），all保留。\n现存目标目录含额外文件时完整保留到备份目录，再发布本次集合。继续？'),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if answer == QMessageBox.StandardButton.Yes:
                self._start_distribution_job('distribute_air_exports', result['input_signature'])
            return
        self.summary.setText(tr('中文成品分配完成：betty 62、rita 59、xiao906 43；all 65项保留。'))

    def _export_finished(self, identifier, result, error):
        job = self._export_jobs.pop(identifier, None)
        if identifier != self._export_id:
            return
        self._export_id = ''
        self._gate()
        self._refresh_task()
        if job and job.get('operation') in ('audit_air_distribution', 'distribute_air_exports'):
            if (job['project'] == self.project and not self._closed
                    and job.get('view_generation') == self._view_generation):
                self._distribution_finished(job, result, error)
            return
        if job and job.get('operation') == 'import_audio':
            if job['project'] == self.project and job['language'] == self._active_language and not self._closed:
                self._load_visible_waves()
                if error:
                    self.summary.setText(tr('音频处理失败：{value_1}', value_1=localize_message(error)))
                QTimer.singleShot(0, lambda: self._preparations_settled(str(job['project'])) if not self._closed else None)
            return
        if self.project:
            settled_project = str(self.project)
            QTimer.singleShot(0, lambda: self._preparations_settled(settled_project) if not self._closed else None)
        if not job or job['project'] != self.project or self._closed or job.get('language', 'zh') != self._active_language:
            return
        if error:
            self.summary.setText(tr('音频处理失败：{value_1}', value_1=localize_message(error)))
            peak_failure = next((entry for entry in (result or {}).get('failures', [])
                if entry.get('category') == 'track_peak_exceeded' or entry.get('code') == 'track_peak_exceeded'), None)
            if peak_failure and not (result or {}).get('cancelled'):
                context = self.project, self.speaker_id, self._active_language, self._view_generation
                QTimer.singleShot(0, lambda: self._handle_track_peak_failure(peak_failure, job)
                    if not self._closed and (self.project, self.speaker_id, self._active_language, self._view_generation) == context else None)
            return
        failures = result.get('failures', [])
        self.summary.setText(tr('导出成功 {value_1} 项，失败 {value_2} 项{value_3}{value_4}。{value_5}', value_1=len(result.get('items', [])), value_2=len(failures), value_3=tr('，未就绪 {value_1} 项未发布', value_1=len(job['not_ready'])) if job.get('not_ready') else '', value_4=tr('，已取消') if result.get('cancelled') else '', value_5=str(result.get('destination', ''))))
        if failures:
            errors = '\n'.join(str(row.get('error', '')) for row in failures)
            self.summary.setToolTip(errors)
            self.summary.setText(self.summary.text() + '\n' + errors[:650])
        if result.get('warnings'):
            warnings = '\n'.join(str(entry.get('error', '')) for entry in result['warnings'])
            self.summary.setText(tr('{value_1}\n文件已验证成功，记录提示：{value_2}', value_1=self.summary.text(), value_2=warnings[:400]))
            self.summary.setToolTip(self.summary.toolTip() + '\n' + warnings)
        for output in result.get('items', []):
            item = next((entry for entry in job['items'] if entry.get('item_id') == output.get('item_id')), None)
            row = next((entry for entry in self._rows() if entry['trigger_id'] == output.get('trigger_id', output.get('item_id'))), None)
            if not item or not row or not row.get('current_audio') or row['current_audio'].get('sha256') != item.get('sha256'):
                continue
            key = item_export_key(item)
            self._playback_modes[key] = 'prepared'
            self.model.waves.pop(row['trigger_id'], None)
        row = self._current_playback_row()
        if row:
            self._bind_playback(row)
        self._load_visible_waves()

        remedies = [entry for entry in failures if entry.get('remediable') and entry.get('failure_id')]
        peak_failure = next((entry for entry in failures if entry.get('category') == 'track_peak_exceeded'
            or entry.get('code') == 'track_peak_exceeded'), None)
        if peak_failure and not result.get('cancelled'):
            context = self.project, self.speaker_id, self._active_language, self._view_generation
            QTimer.singleShot(0, lambda: self._handle_track_peak_failure(peak_failure, job)
                if not self._closed and (self.project, self.speaker_id, self._active_language, self._view_generation) == context else None)
        if remedies and not result.get('cancelled'):
            context = self.project, self.speaker_id, self._active_language, self._view_generation
            # Open one consolidated recovery window only after all batch items
            # have finished. A context change must not open the old project's UI.
            QTimer.singleShot(0, lambda: self.open_manual_export(remedies)
                if not self._closed and (self.project, self.speaker_id, self._active_language, self._view_generation) == context else None)

    def _handle_track_peak_failure(self, failure, job):
        action = choose_track_peak_action(self, failure)
        if action == 'adjust':
            self.export_settings_panel.toggle.setChecked(True)
            self.export_settings_panel.rate.setFocus()
        elif action == 'native':
            row = next((entry for entry in self._rows() if entry['trigger_id'] == failure.get('item_id')), None)
            specification = failure.get('native_specification') or {}
            if row and specification.get('sample_rate') and specification.get('channels'):
                self._start_export([row], destination=job.get('destination'), delivery_settings_override={
                    'sample_rate': None, 'channels': specification['channels'],
                    'format': 'wav', 'encoding': specification.get('encoding', 'pcm_s16le')})

    def open_manual_export(self, failures=None):
        if isinstance(failures, bool):
            failures = None
        if self._export_id:
            self.summary.setText(tr('请等待当前导出结束，再手动调整失败项。'))
            return
        if failures is None:
            from voicepack_backend.audio_export import read_manual_failures
            failures = read_manual_failures(self.project)
        failures = [failure for failure in failures if
                    (failure.get('item') or {}).get('language', 'zh') == self._active_language]
        from .manual_export_support import open_manual_remedies
        open_manual_remedies(self, coordinator=self.exporter, settings_panel=self.export_settings_panel,
            exported=self._manual_exported, failures=failures, purpose='prepare')

    def _manual_exported(self, record):
        if (self._closed or record.get('project_id') != self.project_id or
                record.get('language', 'zh') != self._active_language):
            return
        row = next((entry for entry in self._rows() if entry['trigger_id'] == record.get('trigger_id')), None)
        if not row or not row.get('current_audio'):
            return
        item = self._audio_item(row)
        if any(record.get(field) != item.get(field) for field in ('speaker_id', 'task_id')):
            return
        if not track_record_is_current(record, item):
            self.summary.setText(tr('手动导出已保存，但当前编辑已变化，导出版本待更新。'))
            return
        self._playback_modes[item_export_key(item)] = 'prepared'
        self.summary.setText(tr('{value_1} · {value_2}', value_1=tr('音轨已就绪 · 尚未导出') if record.get('preparation_id') else record.get('export_label', tr('手动导出成功')), value_2=record['audio_path']))
        self._load_visible_waves()
        current = self._current_playback_row()
        if current and current['trigger_id'] == row['trigger_id']:
            self._bind_playback(row)

    def _current_playback_row(self):
        return next((row for row in self._rows() if row['trigger_id'] == (self._expanded or self._playback_trigger)), None)

    def _set_playback_source(self, mode):
        row = self._current_playback_row()
        if row and row.get('current_audio'):
            self._playback_modes[item_export_key(self._audio_item(row))] = 'prepared'
            self._bind_playback(row)
            self._load_visible_waves()

    def _export_settings_changed(self, *_):
        if hasattr(self, 'completion_binding'):
            self.completion_binding.refresh()
        if hasattr(self, 'playback_controls'):
            row = self._current_playback_row()
            if row and row.get('current_audio'):
                self._bind_playback(row)
            else:
                self._clear_playback()
            self._load_visible_waves()

    def _prepared_record(self, item):
        lookup = getattr(self.exporter, 'preparation_record', None)
        return lookup(self.project, item, self.export_settings_panel.values()) if callable(lookup) else None

    def _load_track(self, item):
        load = getattr(self.exporter, 'load_track', None)
        if not callable(load) or not self.project or self._closed:
            return ''
        return load(project_path=self.project, project_id=self.project_id, item=copy.deepcopy(item),
            settings=self.export_settings_panel.values(), speaker_id=item.get('speaker_id', self.speaker_id),
            task_id=item.get('task_id', ''))

    def _delivery_changed(self, project, key, record):
        if self._closed or not self.project or Path(project).resolve() != self.project:
            return
        affected = next((row for row in self._rows() if row.get('current_audio') and
            item_export_key(self._audio_item(row)) == key), None)
        if not affected:
            return
        self.model.waves.pop(affected['trigger_id'], None)
        current = self._current_playback_row()
        if current and current['trigger_id'] == affected['trigger_id']:
            self._bind_playback(current)
        self._load_visible_waves()

    def _preparation_changed(self, project, key, record):
        if self._closed or not self.project or Path(project).resolve() != self.project:
            return
        affected = next((row for row in self._rows() if row.get('current_audio') and item_export_key(self._audio_item(row)) == key), None)
        if affected is None:
            return
        if record.get('state') == 'ready':
            self._playback_modes[key] = normalize_playback_mode(self._playback_modes.get(key))
        self.model.waves.pop(affected['trigger_id'], None)
        self.table.viewport().update()
        self._load_visible_waves()
        current = self._current_playback_row()
        if current and current['trigger_id'] == affected['trigger_id']:
            self._bind_playback(current)
        if record.get('state') in ('needs_manual', 'error'):
            self.summary.setText(preparation_message(record))
        failure = record.get('failure') or {}
        if failure.get('remediable') and failure.get('failure_id'):
            self._preparation_failures[failure['failure_id']] = copy.deepcopy(failure)

    def _preparations_settled(self, project):
        if self._closed or not self.project or Path(project).resolve() != self.project:
            return
        pending = self.exporter.has_pending_preparations(project)
        if pending:
            return
        if self._export_id:
            return
        failures = []
        for key, failure in self._preparation_failures.items():
            if (key in self._remedy_notified or failure.get('project_id') != self.project_id or
                    failure.get('speaker_id') != self.speaker_id):
                continue
            task = self.manager.get(failure.get('task_id', ''))
            if (task and Path(task.request.project_path).resolve() == self.project and
                    self._request_language(task.request) == self._active_language and
                    task.status not in ACTIVE_STATUSES and task.status != TaskStatus.CANCELLED):
                failures.append(failure)
            elif not task and failure.get('task_id') not in self._cancelled_import_sources:
                # Registered external sources are not GSV tasks. Match the
                # actual current registry identity instead of inventing one.
                item = failure.get('item') or {}
                row = next((entry for entry in self._rows()
                            if entry['trigger_id'] == item.get('trigger_id', item.get('item_id'))), None)
                current = row.get('current_audio') or {} if row else {}
                if (current.get('source_kind') == 'external' and item.get('scope') == 'air'
                        and current.get('task_id') == failure.get('task_id') == item.get('task_id')
                        and current.get('audio_id') == item.get('audio_id')
                        and current.get('sha256') == item.get('sha256')
                        and item.get('language') == self._active_language):
                    failures.append(failure)
        if failures:
            self._remedy_notified.update(value['failure_id'] for value in failures)
            settled_context = self.project, self.speaker_id, self._active_language, self._view_generation
            QTimer.singleShot(0, lambda: self.open_manual_export(failures)
                if not self._closed and (self.project, self.speaker_id, self._active_language, self._view_generation) == settled_context else None)

    def _playback_descriptor(self, row):
        item = self._audio_item(row)
        key = item_export_key(item)
        record_error = ""
        try:
            record = get_export_record(self.project, item)
        except (ValueError, OSError) as exc:
            record, record_error = None, tr('导出记录无法读取：{value_1}', value_1=localize_message(str(exc)))
        settings = self.export_settings_panel.values()
        mode = 'prepared'
        self._playback_modes[key] = mode
        descriptor = resolve_playback_source(mode, item, settings, self._prepared_record(item),
            record)
        if row['trigger_id'] in self._completed_problems:
            descriptor.update(state='error', path=None,
                message=tr('成品文件不可用：{error}；项目内原音轨及编辑记录保留。',
                    error=localize_message(str(self._completed_problems[row['trigger_id']]))))
        if record_error:
            descriptor['message'] += ' · ' + record_error
        return descriptor

    def _clear_playback(self):
        self.player.set_audio(None)
        self.player.set_time_precision_ms(False)
        self.playback_controls.set_source('prepared')
        self.playback_controls.set_retry_state(None)
        self.playback_controls.message('')
        self.playback_controls.hide()
        self.wave.set_wave({})
        self.wave.hide()
        self.edit_controls.hide()

    def _bind_playback(self, row):
        if not row or not isinstance(row.get('current_audio'), dict) or not row['current_audio']:
            self._clear_playback()
            return
        item = self._audio_item(row)
        self._load_track(item)
        descriptor = self._playback_descriptor(row)
        path, expected = descriptor['path'], descriptor['sha256']
        self.playback_controls.show()
        self.playback_controls.set_source(descriptor['mode'])
        self.playback_controls.set_retry_state(self._prepared_record(item), enabled=not self._export_id)
        self.playback_controls.message(descriptor['message'])
        self.player.set_time_precision_ms(descriptor['manual_adjustment'])
        resolved = Path(path).resolve() if path else None
        if (self.player.audio_path != resolved or getattr(self.player, '_expected_sha256', '') != expected
                or getattr(self.player, '_private_copy', False) != (descriptor['role'] == 'export')):
            # Native Windows decoders otherwise retain the publish target's
            # handle. Keep its audited identity, but decode an identical copy.
            self.player.set_audio(path, expected_sha256=expected, private_copy=descriptor['role'] == 'export')

    def show_mapping(self):
        from PySide6.QtWidgets import QDialog
        from voicepack_backend.air_voicepack import mapping_manifest
        import json
        dialog = QDialog(self)
        dialog.setWindowTitle(tr('空战65项映射核验清单'))
        dialog.resize(980, 680)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText(json.dumps(mapping_manifest(self.store, self._active_language), ensure_ascii=False, indent=2))
        layout.addWidget(text)
        dialog.exec()

    def export_mapping(self):
        if self.project:
            project, language, store = self.project, self._active_language, copy.deepcopy(self.store)
            destination = project / 'air_voicepack/mapping'
            if language != 'zh':
                destination /= language
            def write_mapping():
                write_mapping_manifest(store, destination, language)
                return destination
            self._job(write_mapping,
                      lambda saved: self.summary.setText(tr('映射清单已保存到：{path}', path=str(saved))),
                      scoped=True)

    def open_directory(self):
        if self.project:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.project)))

    def save_current(self):
        if not self._flush_text_writes():
            return False
        if not self.export_settings_panel.flush():
            return False
        # A text-only save/close must not demand a GPU selection while its
        # asynchronous inventory is still pending. Real setting edits retain
        # the existing device validation and optimistic-revision checks.
        return self.settings_panel.save_current() if self.settings_panel.dirty else True

    def shutdown(self):
        if self._closed:
            return True
        if not self.save_current():
            return False
        if self._audio_import_cancel is not None:
            self._audio_import_cancel.set()
        if not self.export_settings_panel.shutdown():
            return False
        from .manual_export_support import close_manual_remedies
        close_manual_remedies(self)
        self._closed = True
        self._timer.stop()
        self.animation.stop()
        # Non-writing reads/wave analysis also retain callbacks into this page.
        # Let their runnable and queued completion leave before Qt child teardown.
        deadline = time.monotonic() + 5
        while (self._jobs or self.io_pool.activeThreadCount() or self.wave_pool.activeThreadCount()) and time.monotonic() < deadline:
            loop = QEventLoop()
            QTimer.singleShot(20, loop.quit)
            loop.exec()
        if self._jobs or self.io_pool.activeThreadCount() or self.wave_pool.activeThreadCount():
            self._closed = False
            self._timer.start()
            self.export_settings_panel.set_context(self.project, self.config)
            self.summary.setText(tr('正在结束音频读取或文件操作，请稍后再关闭。'))
            return False
        self._jobs.clear()
        self._wave_pending.clear()
        if self.settings_panel.shutdown() is False:
            self._closed = False
            self._timer.start()
            self.export_settings_panel.set_context(self.project, self.config)
            return False
        if self._page_signals_connected:
            self.coordinator.updated.disconnect(self._air_updated)
            self.manager.record_changed.disconnect(self._task_changed)
            self.exporter.signals.finished.disconnect(self._export_finished)
            self.exporter.signals.progress.disconnect(self._export_progress)
            if hasattr(self.exporter.signals, 'preparation_changed'):
                self.exporter.signals.preparation_changed.disconnect(self._preparation_changed)
                self.exporter.signals.preparations_settled.disconnect(self._preparations_settled)
            if hasattr(self.exporter.signals, 'delivery_changed'):
                self.exporter.signals.delivery_changed.disconnect(self._delivery_changed)
            self._page_signals_connected = False
        self.task_device_summary.shutdown()
        self.completion_binding.stop()
        self.player.shutdown()
        self.session_controls.suspend()
        return True


class AudioPageRouter(QWidget):
    """Select air management or existing land/free synthesis, sharing one manager."""
    speaker_requested = Signal(str)
    task_submitted = Signal(str)

    def __init__(self, parent=None, *, manager, ensure_identity=None):
        super().__init__(parent)
        self.manager, self.ensure_identity = manager, ensure_identity
        self._context, self.air, self.land, self.free = None, None, None, None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.back = QPushButton(tr('← 返回制作'))
        self.back.clicked.connect(self.show_production)
        self.back.hide()
        layout.addWidget(self.back)
        self.pages = QStackedWidget(self)
        layout.addWidget(self.pages)

    @property
    def dirty(self):
        return any(self._page_dirty(page) for page in (self.air, self.land, self.free))

    @staticmethod
    def _page_dirty(page):
        return bool(page and (page.dirty or page.export_settings_panel.dirty))

    @staticmethod
    def _save_page(page):
        if not page:
            return True
        if not page.export_settings_panel.flush():
            return False
        return page.save_current() if page.dirty else True

    def _connect(self, page):
        page.speaker_requested.connect(self.speaker_requested)
        page.task_submitted.connect(self.task_submitted)
        self.pages.addWidget(page)

    def set_context(self, project, config, project_id, speaker_id, preferred_version='v4'):
        current = self.pages.currentWidget()
        if current and not self._save_page(current):
            return False
        # A hidden land page can still own a pending user text transaction.
        # Flush its old context before changing either the router or view.
        if self.land and not self.land.controller.flush_pending():
            return False
        keep_free = bool(self._context and Path(self._context[0]).resolve() == Path(project).resolve()
                         and self.pages.currentWidget() is self.free and self.free is not None)
        self._context = (project, config, project_id, speaker_id, preferred_version)
        if not keep_free:
            self.show_production()
        else:
            self.show_free()
        return True

    def show_production(self):
        if self._context and self._context[1]['category'] == 'land':
            self.show_land()
        else:
            self.show_air()

    def show_land(self):
        if not self._context:
            return
        current = self.pages.currentWidget()
        if self._page_dirty(current) and not self._save_page(current):
            return
        if self.land is not None and self.land._closed:
            retired = self.land
            self.pages.removeWidget(retired)
            self.land = None
            retired.deleteLater()
        if self.land is None:
            from voicepack_ui.land_workspace import LandVoicepackWorkspace
            from voicepack_ui.land_controller import LandWorkspaceController
            self.land = LandVoicepackWorkspace(self.pages, manager=self.manager,
                ensure_identity=self.ensure_identity)
            self.land.controller = LandWorkspaceController(self.land, self.manager)
            self.land.free_requested.connect(self.show_free)
            self._connect(self.land)
        elif not self.land.controller.flush_pending():
            return
        for page in (self.air, self.free):
            if page:
                page.player.stop()
        self.land.set_context(*self._context)
        self.land.controller.set_context(*self._context)
        self.land.settings_panel.parameters_editor.device_controls.detect()
        self.pages.setCurrentWidget(self.land)
        self.back.hide()

    def show_air(self):
        if not self._context:
            return
        current = self.pages.currentWidget()
        if self._page_dirty(current) and not self._save_page(current):
            return
        if self.air is None:
            self.air = AirVoicepackWorkspace(self.pages, manager=self.manager, ensure_identity=self.ensure_identity)
            self.air.free_requested.connect(self.show_free)
            self._connect(self.air)
        for page in (self.land, self.free):
            if page:
                page.player.stop()
        self.air.set_context(*self._context)
        self.air.settings_panel.parameters_editor.device_controls.detect()
        self.pages.setCurrentWidget(self.air)
        self.back.hide()

    def show_free(self):
        if not self._context:
            return
        current = self.pages.currentWidget()
        if self._page_dirty(current) and not self._save_page(current):
            return
        if self.free is None:
            self.free = AudioWorkspace(self.pages, manager=self.manager, ensure_identity=self.ensure_identity)
            self._connect(self.free)
        for page in (self.air, self.land):
            if page:
                page.player.stop()
        self.free.set_context(*self._context)
        self.free.parameters_editor.device_controls.detect()
        self.pages.setCurrentWidget(self.free)
        self.back.setVisible(True)

    def save_current(self):
        for candidate in (self.air, self.land, self.free):
            if candidate and not candidate.export_settings_panel.flush():
                return False
        page = self.pages.currentWidget()
        return self._save_page(page)

    def shutdown(self):
        if not self.save_current():
            return False
        for page in (self.air, self.land, self.free):
            if page and page.shutdown() is False:
                return False
        return True

    def __getattr__(self, name):
        # Preserve the old audio-page facade for integrations when free synthesis
        # is explicitly opened. No extra page is constructed by this accessor.
        pages = self.__dict__.get('pages')
        page = pages.currentWidget() if pages is not None else None
        if page is not None and hasattr(page, name):
            return getattr(page, name)
        raise AttributeError(name)
