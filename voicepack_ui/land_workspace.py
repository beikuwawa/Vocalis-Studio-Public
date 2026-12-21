"""Virtualized land production view; execution remains in the shared coordinator.

The view never copies, decodes, normalizes or synthesizes audio.  Stable slot IDs
and the source table's explicit family mapping are retained at every boundary.
"""
from __future__ import annotations
from voicepack_backend.ui_i18n import tr, localize_message, current_ui_language

import copy
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import (QAbstractItemModel, QEvent, QModelIndex,
    QPersistentModelIndex, QRectF, QSize, Qt, Signal, QTimer)
from PySide6.QtGui import QPen
from PySide6.QtWidgets import (QAbstractItemDelegate, QAbstractItemView, QFrame,
    QHeaderView, QHBoxLayout, QLabel, QLineEdit, QMenu, QPlainTextEdit, QPushButton,
    QScrollArea, QSizePolicy, QSplitter, QStackedWidget, QStyledItemDelegate,
    QTabBar, QTreeView, QVBoxLayout, QWidget, QProgressBar, QStyle, QStyleOptionViewItem)

from voicepack_ui.air_waveform import WaveformEditor, native_track_timeline, paint_waveform
from voicepack_ui.controls import ScrollSafeComboBox
from voicepack_ui.export_controls import ExportPlaybackControls, ExportSettingsPanel
from voicepack_ui import theme
from voicepack_ui.media_player import AudioPlayer
from voicepack_ui.motion import animations_enabled
from voicepack_ui.inference_session_controls import InferenceSessionControls
from voicepack_ui.synthesis_settings import SynthesisSettingsPanel
from voicepack_ui.gsv_settings_section import SynthesisSettingsSection
from voicepack_ui.project_completion import ProjectCompletionBinding
from voicepack_ui.tool_completion_widgets import ProjectCompletionBar
from voicepack_ui.land_display_groups import (SECTION_LABELS, CATEGORY_ORDER,
    display_section, display_category, category_label, trigger_label)


# Every state a land slot can display.  Producers:
#   voicepack_ui/gsv_task_contract.TaskStatus ......... queued/preflighting/running/
#       cancelling/succeeded/partial/paused/failed/cancelled/interrupted
#   voicepack_backend/land_voicepack.py ............... incomplete/needs_text/pending/
#       completed/stale/failed plus the audio source labels
#   voicepack_backend/audio_preparation.py ............ preparing/pending/ready/
#       confirmation_required/error
#   voicepack_backend/audio_tracks.py ................. superseded (ready_status) and
#       the task states above; "missing" is the audit/receipt count for absent rows
#   voicepack_ui/land_controller.py ................... queued/failed/error/pending
# Keep this set and STATE_LABEL_TEXT identical: tests/test_land_state_labels.py
# asserts parity, so no backend state may fall back to a raw English token.
LAND_STATE_VALUES = (
    "incomplete", "empty", "needs_text", "pending", "queued", "preflighting",
    "running", "cancelling", "generating", "checking", "preparing", "needs_manual",
    "confirmation_required", "error", "failed", "ready", "completed", "external",
    "copied", "silence", "exported", "stale", "outdated", "succeeded", "partial",
    "paused", "cancelled", "interrupted", "superseded", "missing",
)
# zh/en/ja text is kept here instead of the shared catalog because this batch may
# only touch the land view; the wording matches ui_messages.json where a key exists.
STATE_LABEL_TEXT = {
    "incomplete": ("未制作", "Not created", "未制作"),
    "empty": ("未制作", "Not created", "未制作"),
    "needs_text": ("未制作 · 台词留空", "Not created · Text empty", "未制作 · 台詞は空欄"),
    "pending": ("等待处理", "Waiting for processing", "処理待ち"),
    "queued": ("排队中", "Queued", "待機中"),
    "preflighting": ("预检中", "Checking prerequisites", "事前確認中"),
    "running": ("生成中", "Generating", "生成中"),
    "cancelling": ("正在取消", "Cancelling", "キャンセル中"),
    "generating": ("生成中", "Generating", "生成中"),
    "checking": ("音轨待核验", "Track needs checking", "トラック確認待ち"),
    "preparing": ("声音处理中", "Processing audio", "音声処理中"),
    "needs_manual": ("待手动确认", "Needs manual confirmation", "手動確認待ち"),
    "confirmation_required": ("待确认", "Needs confirmation", "確認待ち"),
    "error": ("处理失败", "Processing failed", "処理に失敗"),
    "failed": ("失败 · 旧成果保留", "Failed · Previous results retained", "失敗 · 以前の成果は保持"),
    "ready": ("音轨就绪", "Track ready", "トラック準備完了"),
    "completed": ("音轨就绪", "Track ready", "トラック準備完了"),
    "external": ("外部音频", "External audio", "外部音声"),
    "copied": ("复制补齐", "Filled by copying", "コピーで補完"),
    "silence": ("0.1秒静音", "0.1 s silence", "0.1秒の無音"),
    "exported": ("已导出", "Exported", "書き出し済み"),
    "stale": ("文本已修改", "Text changed", "テキスト変更あり"),
    "outdated": ("来源待核对", "Source needs checking", "音源の確認が必要"),
    "succeeded": ("已完成", "Completed", "完了"),
    "partial": ("部分完成", "Partially complete", "一部完了"),
    "paused": ("已暂停", "Paused", "一時停止中"),
    "cancelled": ("已取消", "Cancelled", "キャンセル済み"),
    "interrupted": ("已中断", "Interrupted", "中断"),
    "superseded": ("已取代", "Superseded", "置き換え済み"),
    "missing": ("缺失", "Missing", "欠落"),
}


def state_labels(language=None):
    """Return ``{state: label}`` for one UI language without touching Qt."""
    language = language or current_ui_language()
    index = {"zh_CN": 0, "en": 1, "ja": 2}.get(language, 0)
    return {state: text[index] for state, text in STATE_LABEL_TEXT.items()}


STATE_LABELS = state_labels()
SOURCE_LABELS = {"generated": tr('生成'), "external": tr('外部'), "copied": tr('复制'), "copy": tr('复制'), "silence": tr('静音')}


def _category_display_label(category, groups):
    # Only these built-in presentation labels are localized. Mapping keys and
    # user-supplied group names remain unchanged.
    if category == "information":
        return tr("信息")
    if category == "situation":
        return tr("态势")
    return category_label(category, groups)


@dataclass
class _Node:
    kind: str
    identity: str
    data: dict
    parent_node: object = None
    children: list = field(default_factory=list)


def _records(value, identity_field):
    """Accept store dictionaries and ordered metadata lists without guessing keys."""
    if isinstance(value, dict):
        return {str(key): dict(record) for key, record in value.items() if isinstance(record, dict)}
    if isinstance(value, list):
        return {str(record.get(identity_field) or record.get("id")): dict(record)
            for record in value if isinstance(record, dict)}
    return {}


class LandTreeModel(QAbstractItemModel):
    textEdited = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.root = _Node("root", "", {})
        self.items, self.groups, self.families = {}, {}, {}
        self.order, self.checked, self.waves, self.states = [], set(), {}, {}
        self.export_completion = {}
        self.section, self.query, self.status_filter = "crew", "", "all"
        self.category = ""
        self.editable = True
        self.show_slot_checks = True
        self.slot_nodes, self.family_nodes = {}, {}

    def columnCount(self, parent=QModelIndex()):
        return 4

    def rowCount(self, parent=QModelIndex()):
        if parent.isValid() and parent.column() != 0:
            return 0
        return len(self.node(parent).children)

    def node(self, index):
        return index.internalPointer() if index.isValid() else self.root

    def index(self, row, column, parent=QModelIndex()):
        if row < 0 or column < 0 or column >= 4:
            return QModelIndex()
        children = self.node(parent).children
        return self.createIndex(row, column, children[row]) if row < len(children) else QModelIndex()

    def parent(self, index):
        if not index.isValid():
            return QModelIndex()
        parent = self.node(index).parent_node
        if parent is None or parent is self.root:
            return QModelIndex()
        return self.createIndex(parent.parent_node.children.index(parent), 0, parent)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return (tr('触发事件 / 变体'), tr('用户台词 · 双击编辑'), tr('音轨预览'), tr('音频操作'))[section]
        return None

    def state(self, item):
        if item.get("status") == "stale":
            return "stale"
        value = self.states.get(item.get("item_id", ""), {})
        if value.get("state"):
            return value["state"]
        state = item.get("status") or "incomplete"
        # The source registry's completed flag means source adoption, not a
        # verified processed track. A folded/reopened row must not fake readiness.
        if state in {"completed", "external", "copied", "copy", "silence", "exported", "ready"}:
            return "checking" if item.get("current_audio") else "incomplete"
        return state

    def ready(self, item):
        return self.state(item) in {"ready", "exported"}

    def set_export_completion(self, snapshot):
        """Read-only directory observations; never adopt audio or mark a track ready."""
        before = self.export_completion
        self.export_completion = copy.deepcopy(snapshot or {})
        for identity in self.slot_nodes:
            old = tuple((identity in before.get(key, {}), before.get(key, {}).get(identity))
                        for key in ('completed', 'unknown', 'incomplete'))
            new = tuple((identity in self.export_completion.get(key, {}),
                         self.export_completion.get(key, {}).get(identity))
                        for key in ('completed', 'unknown', 'incomplete'))
            if old != new:
                # Never touch the editable text cell: Qt may call setEditorData
                # for its live editor and replace an uncommitted user draft.
                for column in (0, 2):
                    index = self.index_for_slot(identity, column)
                    self.dataChanged.emit(index, index,
                        [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.DecorationRole,
                         Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.UserRole + 3])

    def completion_state(self, identity):
        return next((key for key in ('completed', 'unknown', 'incomplete')
                     if identity in self.export_completion.get(key, {})), '')

    def completion_summary(self, item):
        state = self.completion_state(item.get('item_id', ''))
        if state == 'completed':
            return tr('已有成品')
        origin = ((item.get('current_audio') or {}).get('metadata') or {}).get('completed_export')
        # An internal track that simply has not been exported is still valid.
        if not item.get('current_audio') or origin:
            return {'unknown': tr('成品待核验'), 'incomplete': tr('成品未就绪')}.get(state, '')
        return ''

    def folded_wave(self, item):
        identity = item.get('item_id', '')
        origin = ((item.get('current_audio') or {}).get('metadata') or {}).get('completed_export')
        if origin and self.completion_state(identity):
            completed = self.export_completion.get('completed', {}).get(identity, {})
            if (completed.get('path'), tuple(completed.get('fingerprint') or ())) != (
                    origin.get('path'), tuple(origin.get('fingerprint') or ())):
                # Do not show the prior file's waveform as a replacement's.
                # Preserve the editor/cache; selecting the row owns adoption.
                return {}
        return self.waves.get(identity, {})

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        node, column = self.node(index), index.column()
        row = node.data
        if role == Qt.ItemDataRole.UserRole:
            return row
        if role == Qt.ItemDataRole.UserRole + 1:
            return node.kind
        if role == Qt.ItemDataRole.UserRole + 2:
            return node.identity
        if role == Qt.ItemDataRole.UserRole + 3 and node.kind == "slot":
            return self.completion_summary(row)
        if role == Qt.ItemDataRole.SizeHintRole:
            return QSize(100, 60 if node.kind == "slot" else 44)
        if role == Qt.ItemDataRole.ToolTipRole:
            if node.kind == "slot":
                message = self.states.get(node.identity, {}).get("message", "")
                completion = self.completion_summary(row)
                completion_state = self.completion_state(node.identity)
                observation = self.export_completion.get(completion_state, {}).get(node.identity, '')
                details = observation.get('path', '') if isinstance(observation, dict) else str(observation)
                return "\n".join(filter(None, (row.get("filename", ""), row.get("description", ""), message,
                    completion, details,
                    tr('台词留空不会生成音频；需要空文件时请明确插入0.1秒静音。'))))
            return row.get("description") or row.get("label") or node.identity
        if (role == Qt.ItemDataRole.CheckStateRole and self.show_slot_checks
                and column == 0 and node.kind == "slot"):
            return Qt.CheckState.Checked if node.identity in self.checked else Qt.CheckState.Unchecked
        if role == Qt.ItemDataRole.ForegroundRole:
            # 槽位正文=近黑暖灰（钉 text），家族/分组行=次级暖灰（落 text_soft）。
            return theme.qcolor("#332f2b" if node.kind == "slot" else "#6b6259")
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            if node.kind != "slot":
                if column == 0:
                    return (row.get("source_key") or row.get("label") or node.identity
                        if node.kind == "family" else row.get("label") or node.identity)
                if column == 1:
                    count = sum(len(child.children) if child.kind == "family" else 1 for child in node.children)
                    return tr('{value_1} 个槽位', value_1=count) if count else ""
                return ""
            if column == 0:
                return row.get("filename") or row.get("stem") or node.identity
            if column == 1:
                return row.get("text", "")
        return None

    def flags(self, index):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if self.node(index).kind == "slot":
            flags |= Qt.ItemFlag.ItemIsDropEnabled
            if index.column() == 0 and self.show_slot_checks:
                flags |= Qt.ItemFlag.ItemIsUserCheckable
            if index.column() == 1 and self.editable:
                flags |= Qt.ItemFlag.ItemIsEditable
        return flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if not index.isValid() or self.node(index).kind != "slot":
            return False
        node = self.node(index)
        if role == Qt.ItemDataRole.CheckStateRole and index.column() == 0:
            if value == Qt.CheckState.Checked or value == Qt.CheckState.Checked.value:
                self.checked.add(node.identity)
            else:
                self.checked.discard(node.identity)
            self.dataChanged.emit(index, index, [role])
            return True
        if role == Qt.ItemDataRole.EditRole and index.column() == 1 and self.editable:
            text = str(value)
            if text != node.data.get("text", ""):
                node.data["text"] = text
                self.items[node.identity]["text"] = text
                self.dataChanged.emit(index, index, [role, Qt.ItemDataRole.DisplayRole])
                self.textEdited.emit(node.identity, text)
            return True
        return False

    def set_store(self, store):
        items = copy.deepcopy(store.get("items") or {})
        order = [value for value in store.get("order", []) if value in items]
        order.extend(value for value in items if value not in order)
        groups, families = _records(store.get("groups"), "group_id"), _records(store.get("families"), "family_id")
        previous = self.items
        self.items, self.order, self.groups, self.families = items, order, groups, families
        self.checked.intersection_update(self.items)
        visible = [identity for identity in order if self._included(items[identity])]
        if (visible == list(self.slot_nodes) and all(
                previous[identity].get("family_id") == items[identity].get("family_id")
                and previous[identity].get("group_id") == items[identity].get("group_id")
                for identity in visible)):
            # Completion/progress updates do not reset a 1103-row view or close an
            # unrelated live text editor. Only changed cells repaint.
            for identity in visible:
                node = self.slot_nodes[identity]
                before, after = node.data, items[identity]
                node.data = after
                if before != after:
                    number = node.parent_node.children.index(node)
                    for column, fields in enumerate((("stem", "status"), ("text",),
                            ("current_audio", "status"), ("current_audio", "status", "text"))):
                        if any(before.get(key) != after.get(key) for key in fields):
                            cell = self.createIndex(number, column, node)
                            self.dataChanged.emit(cell, cell)
        else:
            self.rebuild()

    def in_category(self, row):
        return (display_section(row) == self.section
            and (not self.category or display_category(row) == self.category))

    def _included(self, row):
        if not self.in_category(row):
            return False
        haystack = " ".join(str(row.get(key, "")) for key in ("stem", "filename", "description", "text"))
        if self.query and self.query.casefold() not in haystack.casefold():
            return False
        state = self.state(row)
        return (self.status_filter == "all" or
            self.status_filter == "incomplete" and not self.ready(row) or
            self.status_filter == "completed" and self.ready(row) or
            self.status_filter == "needs_manual" and state == "needs_manual" or
            self.status_filter == "failed" and state in {"failed", "error"} or
            self.status_filter == "empty_text" and not row.get("text", "").strip())

    def rebuild(self):
        self.beginResetModel()
        self.root = _Node("root", "", {})
        self.slot_nodes, self.family_nodes = {}, {}
        group_nodes = {}
        family_sizes = Counter(row.get("family_id") or identity for identity, row in self.items.items())
        for identity in self.order:
            row = self.items[identity]
            row.setdefault("item_id", identity)
            if not self._included(row):
                continue
            group_id = display_category(row)
            if group_id not in group_nodes:
                metadata = copy.deepcopy(self.groups.get(group_id, {}))
                metadata["label"] = _category_display_label(group_id, self.groups)
                group = _Node("group", group_id, metadata, self.root)
                self.root.children.append(group)
                group_nodes[group_id] = group
            group = group_nodes[group_id]
            # Family identity must come from the reviewed mapping, never a stem regex.
            family_id = str(row.get("family_id") or identity)
            if family_sizes[family_id] > 1:
                if family_id not in self.family_nodes:
                    metadata = copy.deepcopy(self.families.get(family_id, {}))
                    metadata["label"] = trigger_label(metadata, row) or family_id
                    family = _Node("family", family_id, metadata, group)
                    group.children.append(family)
                    self.family_nodes[family_id] = family
                parent = self.family_nodes[family_id]
            else:
                parent = group
            slot = _Node("slot", identity, row, parent)
            parent.children.append(slot)
            self.slot_nodes[identity] = slot
        self.endResetModel()

    def index_for_slot(self, identity, column=0):
        node = self.slot_nodes.get(identity)
        return self.createIndex(node.parent_node.children.index(node), column, node) if node else QModelIndex()

    def update_state(self, identity, state, message=""):
        self.states[identity] = {"state": state, "message": message}
        node = self.slot_nodes.get(identity)
        if node:
            row = node.parent_node.children.index(node)
            self.dataChanged.emit(self.createIndex(row, 0, node), self.createIndex(row, 3, node))


class LandTreeView(QTreeView):
    audioDropped = Signal(str, str)
    dropRejected = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)
        self.allow_import = True
        self._action_double_release = False
        # Parent resize events can precede this viewport's layout (especially
        # the first switch out of a hidden stacked page). Fit only after the
        # view has its actual size; coalesce data/layout events into one pass.
        self._column_resize_timer = QTimer(self)
        self._column_resize_timer.setSingleShot(True)
        self._column_resize_timer.timeout.connect(self._fit_columns)

    def schedule_column_resize(self):
        timer = getattr(self, "_column_resize_timer", None)
        if timer is not None and not timer.isActive():
            timer.start(0)

    def showEvent(self, event):
        super().showEvent(event)
        self.schedule_column_resize()

    def viewportEvent(self, event):
        result = super().viewportEvent(event)
        if event.type() == QEvent.Type.Resize:
            # Also covers scrollbar and internal splitter/layout changes which
            # do not necessarily resize the containing workspace.
            self.schedule_column_resize()
        return result

    def _fit_columns(self):
        if not self.isVisible() or self.model() is None or self.model().columnCount() != 4:
            return
        width = self.viewport().width()
        if width <= 0:
            return
        widths = [int(width * ratio) for ratio in (.27, .31, .21)]
        widths.append(width - sum(widths))
        for column, value in enumerate(widths):
            if self.columnWidth(column) != value:
                self.setColumnWidth(column, value)

    def mouseReleaseEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        if (event.button() == Qt.MouseButton.LeftButton and index.isValid()
                and index.data(Qt.ItemDataRole.UserRole + 1) == "slot" and index.column() in (2, 3)):
            if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
                # Ctrl/Shift are selection gestures, including over wave/action
                # cells. Leave native ExtendedSelection intact without acting.
                self._action_double_release = False
                super().mouseReleaseEvent(event)
                return
            if self._action_double_release:
                self._action_double_release = False
            else:
                self.itemDelegate().activate_at(index, event.position(), self.visualRect(index))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        if index.data(Qt.ItemDataRole.UserRole + 1) == "slot" and index.column() in (2, 3):
            if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
                self._action_double_release = False
                event.accept()
                return
            self._action_double_release = True
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    @staticmethod
    def _local_file(mime):
        urls = mime.urls() if mime.hasUrls() else []
        return urls[0].toLocalFile() if len(urls) == 1 and urls[0].isLocalFile() else ""

    def dragEnterEvent(self, event):
        if self.allow_import and self._local_file(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        if self.allow_import and index.data(Qt.ItemDataRole.UserRole + 1) == "slot" and self._local_file(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        path = self._local_file(event.mimeData())
        if self.allow_import and path and index.data(Qt.ItemDataRole.UserRole + 1) == "slot":
            self.audioDropped.emit(index.data(Qt.ItemDataRole.UserRole + 2), path)
            event.acceptProposedAction()
        else:
            self.dropRejected.emit(tr('请将一个本地音频文件拖到具体槽位；原文件不会移动。'))
            event.ignore()


class LandDelegate(QStyledItemDelegate):
    action = Signal(str, str)

    def __init__(self, model, parent=None):
        super().__init__(parent)
        self.model = model
        self.can_write, self.expanded_slot = True, ""
        self._active_editor = None
        self._active_index = QPersistentModelIndex()
        self._ignore_release = False
        # 自绘格子的取色发生在 paint() 里（theme.qcolor），theme._bindings 的 QSS 重放
        # 管不到它；换肤时显式刷一次视口，否则运行期换主题会把旧配色留在已画过的行上。
        theme.on_theme_changed(self._repaint_on_theme_change)

    def _repaint_on_theme_change(self, _mode: str) -> None:
        view = self.parent()
        if view is not None and hasattr(view, "viewport"):
            view.viewport().update()

    def createEditor(self, parent, option, index):
        editor = super().createEditor(parent, option, index)
        self._active_editor, self._active_index = editor, QPersistentModelIndex(index)
        if isinstance(editor, QLineEdit):
            editor.setPlaceholderText(tr('填写此槽位台词；空白不会自动生成'))
        return editor

    def destroyEditor(self, editor, index):
        if editor is self._active_editor:
            self._active_editor = None
            self._active_index = QPersistentModelIndex()
        super().destroyEditor(editor, index)

    def commit_active_editor(self):
        from shiboken6 import isValid
        editor = self._active_editor
        if editor is not None and self._active_index.isValid() and isValid(editor):
            self.commitData.emit(editor)
            self.closeEditor.emit(editor, QAbstractItemDelegate.EndEditHint.NoHint)
        self._active_editor, self._active_index = None, QPersistentModelIndex()

    @staticmethod
    def _buttons(rect):
        width = rect.width() / 3
        return [QRectF(rect.x() + part * width + 3, rect.y() + 17, width - 6, 28) for part in range(3)]

    def available(self, row, action):
        if action == "generate":
            return self.can_write and bool(row.get("text", "").strip())
        if action == "export":
            return bool(row.get("current_audio")) and row.get("status") != "stale"
        return bool(row.get("current_audio") or self.model.ready(row))

    def paint(self, painter, option, index):
        node = self.model.node(index)
        if node.kind != "slot":
            super().paint(painter, option, index)
            return
        row, column = node.data, index.column()
        if column == 1:
            super().paint(painter, option, index)
            if not row.get("text", ""):
                painter.save()
                painter.setPen(theme.qcolor("#aaa198"))
                painter.drawText(option.rect.adjusted(8, 0, -6, 0), Qt.AlignmentFlag.AlignVCenter,
                    tr('填写台词，或拖入已裁音频'))
                painter.restore()
            return
        if column == 0:
            state = self.model.state(row)
            source = (row.get("current_audio") or {}).get("source_kind", "")
            text = self.model.completion_summary(row) or STATE_LABELS.get(state, state)
            if source in SOURCE_LABELS and state not in {"incomplete", "generating", "preparing"}:
                text = SOURCE_LABELS[source] + " · " + text
            styled = QStyleOptionViewItem(option)
            self.initStyleOption(styled, index)
            styled.text = ""
            style = styled.widget.style()
            style.drawControl(QStyle.ControlElement.CE_ItemViewItem, styled, painter, styled.widget)
            check = style.subElementRect(QStyle.SubElement.SE_ItemViewItemCheckIndicator, styled, styled.widget)
            area = option.rect.adjusted(max(24, check.right() - option.rect.left() + 7), 9, -5, -6)
            painter.save()
            painter.setPen(theme.qcolor("#51463d"))
            painter.drawText(area.adjusted(0, 0, 0, -19), Qt.AlignmentFlag.AlignVCenter,
                option.fontMetrics.elidedText(str(index.data(Qt.ItemDataRole.DisplayRole)), Qt.TextElideMode.ElideRight, area.width()))
            font = painter.font()
            font.setPointSizeF(max(8, font.pointSizeF() - 1))
            painter.setFont(font)
            painter.setPen(theme.qcolor("#a16b3a" if state in {"needs_manual", "error", "failed"} else "#9a8d80"))
            painter.drawText(area.adjusted(0, 21, 0, 0), Qt.AlignmentFlag.AlignVCenter, text)
            painter.restore()
            return
        painter.save()
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        painter.fillRect(option.rect, theme.qcolor("#fff4e8") if selected or node.identity == self.expanded_slot else theme.qcolor("white"))
        if column == 2:
            wave = self.model.folded_wave(row)
            state = self.model.state(row)
            paint_waveform(painter, option.rect.adjusted(7, 7, -7, -7), wave.get("peaks", []),
                frames=wave.get("frames", 0), rate=wave.get("sample_rate", 48000),
                empty_label=self.model.completion_summary(row) or STATE_LABELS.get(state, tr('等待音轨')))
        elif column == 3:
            labels = (tr('播放'), tr('重生成') if row.get("current_audio") else tr('生成'), tr('导出'))
            for action, label, rect in zip(("play", "generate", "export"), labels, self._buttons(option.rect)):
                available = self.available(row, action)
                painter.setPen(QPen(theme.qcolor("#e18c46" if available else "#d9d3cd"), 1))
                painter.setBrush(theme.qcolor("#fffaf4") if available else theme.qcolor("#faf9f7"))
                painter.drawRoundedRect(rect, 6, 6)
                painter.setPen(theme.qcolor("#975b26" if available else "#b6afa8"))
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)
        painter.restore()

    def editorEvent(self, event, model, option, index):
        node = self.model.node(index)
        if node.kind != "slot" or index.column() not in (2, 3):
            return super().editorEvent(event, model, option, index)
        if (event.type() in (QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick)
                and event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)):
            return False
        if event.type() == QEvent.Type.MouseButtonDblClick:
            self._ignore_release = True
            return True
        if event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            if self._ignore_release:
                self._ignore_release = False
                return True
            if index.column() == 2:
                self.action.emit(node.identity, "expand")
            else:
                for action, rect in zip(("play", "generate", "export"), self._buttons(option.rect)):
                    if rect.contains(event.position()) and self.available(node.data, action):
                        self.action.emit(node.identity, action)
                        break
            return True
        return super().editorEvent(event, model, option, index)

    def activate_at(self, index, position, rectangle):
        # QTreeView does not consistently forward release events to delegates for
        # non-editable action cells.  The view routes those cells here once.
        node = self.model.node(index)
        if node.kind != "slot":
            return
        if index.column() == 2:
            self.action.emit(node.identity, "expand")
        elif index.column() == 3:
            for action, rect in zip(("play", "generate", "export"), self._buttons(rectangle)):
                if rect.contains(position) and self.available(node.data, action):
                    self.action.emit(node.identity, action)
                    break


class LandVoicepackWorkspace(QWidget):
    """The land page, with one shared editor/player and virtualized slot rows."""
    speaker_requested = Signal(str)
    task_submitted = Signal(str)
    free_requested = Signal()
    generate_requested = Signal(str)
    import_requested = Signal(str, str)
    silence_requested = Signal(str)
    allocation_requested = Signal(str, str)
    undo_allocation_requested = Signal()
    export_requested = Signal(list)
    edit_requested = Signal(str, str, object)
    text_changed = Signal(str, str)
    open_table_requested = Signal()
    save_table_requested = Signal()
    save_table_as_requested = Signal()
    reload_table_requested = Signal()
    retry_text_requested = Signal()
    slot_selected = Signal(str)
    playback_source_changed = Signal(str)
    playback_requested = Signal(str, str, bool)
    retry_requested = Signal(str)
    remedy_requested = Signal(str)
    cancel_requested = Signal()

    def __init__(self, parent=None, *, manager, ensure_identity=None, coordinator=None):
        super().__init__(parent)
        self.manager, self.coordinator, self.ensure_identity = manager, coordinator, ensure_identity
        self.project, self.config, self.project_id, self.speaker_id = None, None, "", ""
        self.store, self._descriptors, self._tracks = {}, {}, {}
        self._active_slot, self._busy, self._closed = "", False, False
        self._log_task_id = ""
        self._expanded, self._section_views = set(), {}
        self._section_categories = {}
        self._context_generation = 0
        self._build()

    def _build(self):
        self.setObjectName("landWorkspace")
        # 走 theme.apply_style（本仓换肤的唯一控件级通道）：vocalis-light 逐字节直通，
        # 其余主题按 HEX_ROLES 角色重映射并登记重放。字面量必须写满 6 位——三位缩写
        # 不被 theme._HEX 匹配，_map_token 会原样放行，深色里就剩一块没换肤的纯白底。
        theme.apply_style(self, "QWidget#landWorkspace {background:#ffffff;} QLabel#landMuted {color:#93877b;} QLabel#landError {color:#a65d27;}")
        outer = QVBoxLayout(self)
        self.outer_layout = outer
        outer.setContentsMargins(18, 10, 18, 12)
        outer.setSpacing(8)
        heading = QHBoxLayout()
        title = QLabel(tr('陆战语音制作'))
        self.heading = title
        theme.apply_style(title, "font-size:20px; font-weight:600; color:#302b26;")
        heading.addWidget(title)
        self.subtitle = QLabel(tr('逐槽制作 · 音轨处理后再裁剪'))
        self.subtitle.setObjectName("landMuted")
        heading.addWidget(self.subtitle, 1)
        self.more_button = QPushButton(tr('更多'))
        more = QMenu(self.more_button)
        more.addAction(tr('打开台词表…'), self.open_table_requested.emit)
        more.addAction(tr('台词表另存为…'), self.save_table_as_requested.emit)
        more.addAction(tr('重新载入台词'), self.reload_table_requested.emit)
        more.addAction(tr('重试保存台词'), self.retry_text_requested.emit)
        more.addAction(tr('待确认音轨…'), lambda: self.remedy_requested.emit(""))
        more.addAction(tr('自由文本合成'), self.free_requested.emit)
        self.more_button.setMenu(more)
        heading.addWidget(self.more_button)
        outer.addLayout(heading)
        self.completion_bar = ProjectCompletionBar(self)
        outer.addWidget(self.completion_bar)
        self.completion_binding = ProjectCompletionBinding(self, bar=self.completion_bar)

        self.settings_scroll = QScrollArea(self)
        self.settings_scroll.setWidgetResizable(True)
        self.settings_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.settings_scroll.setMinimumHeight(110)
        self.settings_scroll.setMaximumHeight(174)
        self.settings_panel = SynthesisSettingsPanel(self.settings_scroll, manager=self.manager,
            ensure_identity=self.ensure_identity)
        self.settings_panel.setObjectName("landSynthesisSettings")
        theme.apply_style(self.settings_panel, "QWidget#landSynthesisSettings {background:white;}")
        self.settings = self.settings_panel
        self.session_controls = InferenceSessionControls(self, manager=self.manager,
            request_factory=self.settings_panel.reference_request, changed=self.settings_panel.settings_changed)
        heading.insertWidget(2, self.session_controls, 1)
        self.settings_panel.speaker_requested.connect(self.speaker_requested)
        self.settings_scroll.setWidget(self.settings_panel)
        self.settings_section = SynthesisSettingsSection(self.settings_scroll, self)
        outer.addWidget(self.settings_section)
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        # 分隔线沿用本仓既有写法（air_workspace 同构）：HLine 的线色由 `color` 声明决定。
        # 已知偏差：_map_token 把 `color:` 的非文字落点统一改写成 text 角色，所以深色里
        # 这条线取 text（正文色）而不是 border（描边色）。实测把声明换成
        # `border:0;border-bottom:1px solid <同一浅灰>`（会落 border 角色）后，浅色基线里
        # 的线从第 19 行移到第 20 行——1px 的位移也是回归，故本批保持字面量不动，只登记。
        theme.apply_style(divider, "color:#eee7df;")
        outer.addWidget(divider)

        self.sections = QTabBar()
        self.sections.setExpanding(False)
        self.sections.setDrawBase(False)
        for section, label in SECTION_LABELS.items():
            self.sections.addTab(tr(label))
            self.sections.setTabData(self.sections.count() - 1, section)
        self.sections.currentChanged.connect(self._section_changed)
        outer.addWidget(self.sections)

        self.categories = QTabBar()
        self.categories.setObjectName("landCategories")
        self.categories.setProperty("uiRole", "category")
        self.categories.setExpanding(False)
        self.categories.setDrawBase(False)
        self.categories.setUsesScrollButtons(True)
        self.categories.currentChanged.connect(self._category_changed)
        outer.addWidget(self.categories)

        toolbar = QHBoxLayout()
        self.save_table_button = QPushButton(tr('保存台词表'))
        self.save_table_button.clicked.connect(self._save_table)
        toolbar.addWidget(self.save_table_button)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr('搜索触发、原文说明或用户台词'))
        self.search.textChanged.connect(self._filter_changed)
        toolbar.addWidget(self.search, 1)
        self.filter = ScrollSafeComboBox()
        for label, state in ((tr('全部状态'), "all"), (tr('未制作'), "incomplete"), (tr('音轨就绪'), "completed"),
                (tr('待手动确认'), "needs_manual"), (tr('失败'), "failed"), (tr('台词留空'), "empty_text")):
            self.filter.addItem(label, state)
        self.filter.currentIndexChanged.connect(self._filter_changed)
        toolbar.addWidget(self.filter)
        self.export_button = QPushButton(tr('导出'))
        export_menu = QMenu(self.export_button)
        export_menu.addAction(tr('导出选中槽位'), self._export_selected)
        export_menu.addAction(tr('导出当前分区已完成项'), lambda: self._export_scope(current=True))
        export_menu.addAction(tr('导出整包已完成项'), lambda: self._export_scope(current=False))
        self.export_button.setMenu(export_menu)
        toolbar.addWidget(self.export_button)
        outer.addLayout(toolbar)
        self.export_settings_panel = ExportSettingsPanel(self)
        settings_changed = getattr(self.export_settings_panel, 'settings_changed', None)
        if settings_changed is not None:
            settings_changed.connect(self.completion_binding.refresh)
        outer.addWidget(self.export_settings_panel)
        status = QHBoxLayout()
        self.summary = QLabel(tr('尚未打开陆战台词表'))
        self.summary.setObjectName("landMuted")
        status.addWidget(self.summary, 1)
        self.error_label = QLabel()
        self.error_label.setObjectName("landError")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        outer.addLayout(status)
        outer.addWidget(self.error_label)

        self.model = LandTreeModel(self)
        self.completion_binding.changed.connect(self.model.set_export_completion)
        # Selection and the existing allocation dialog remain available; leaf
        # checkboxes are no longer a second always-visible selection mechanism.
        self.model.show_slot_checks = False
        self.model.textEdited.connect(self._text_edited)
        self.tree = LandTreeView(self)
        self.table = self.tree
        self.tree.setModel(self.model)
        self.delegate = LandDelegate(self.model, self.tree)
        self.tree.setItemDelegate(self.delegate)
        self.delegate.action.connect(self._row_action)
        self.tree.setUniformRowHeights(False)
        self.tree.setAnimated(animations_enabled())
        self.tree.setIndentation(14)
        self.tree.setRootIsDecorated(True)
        self.tree.setAllColumnsShowFocus(True)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed)
        self.tree.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        theme.apply_style(self.tree, "QTreeView {border:1px solid #eee7df;border-radius:9px;background:white;alternate-background-color:#fcfaf7;outline:none;} QTreeView::item {border-bottom:1px solid #f4efea;} QTreeView::item:selected {background:#fff3e3;color:#40352b;} QHeaderView::section {border:0;border-bottom:1px solid #eee7df;background:#faf8f5;color:#88796a;padding:9px 6px;font-weight:400;} QHeaderView::section:first {border-top-left-radius:9px;} QHeaderView::section:last {border-top-right-radius:9px;}")
        self.tree.header().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.tree.header().setStretchLastSection(False)
        self.tree.expanded.connect(self._remember_expansion)
        self.tree.collapsed.connect(self._remember_collapse)
        self.tree.selectionModel().currentChanged.connect(self._selection_changed)
        self.tree.audioDropped.connect(self._import_drop)
        self.tree.dropRejected.connect(self.set_error)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._slot_menu)
        self.filter.wheel_scroll_area = self.tree
        self.export_settings_panel.set_scroll_area(self.tree)

        self.empty = QWidget()
        empty_layout = QVBoxLayout(self.empty)
        empty_layout.setContentsMargins(30, 18, 30, 18)
        empty_title = QLabel(tr('从一份台词表开始'))
        empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        theme.apply_style(empty_title, "font-size:16px;color:#6e5e4f;")
        note = QLabel(tr('打开已确认的陆战台词表。空白用户台词将保持空白，不会自动合成。'))
        note.setWordWrap(True)
        note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        note.setObjectName("landMuted")
        empty_open = QPushButton(tr('打开台词表…'))
        empty_open.setMaximumWidth(180)
        empty_open.clicked.connect(self.open_table_requested)
        empty_layout.addStretch(1)
        empty_layout.addWidget(empty_title)
        empty_layout.addWidget(note)
        empty_layout.addWidget(empty_open, 0, Qt.AlignmentFlag.AlignCenter)
        empty_layout.addStretch(1)
        self.list_stack = QStackedWidget()
        self.list_stack.addWidget(self.tree)
        self.list_stack.addWidget(self.empty)
        self.list_stack.setMinimumHeight(96)
        self.content = QSplitter(Qt.Orientation.Vertical)
        self.content.setChildrenCollapsible(False)
        self.content.addWidget(self.list_stack)

        self.editor = QScrollArea()
        self.editor.setWidgetResizable(True)
        self.editor.setFrameShape(QFrame.Shape.NoFrame)
        self.editor.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.editor.setMinimumHeight(100)
        self.editor_content = QWidget()
        self.editor_content.setObjectName("landTrackEditor")
        theme.apply_style(self.editor_content, "QWidget#landTrackEditor {background:white;}")
        self.editor.setWidget(self.editor_content)
        editor_layout = QVBoxLayout(self.editor_content)
        editor_layout.setContentsMargins(0, 5, 0, 0)
        editor_layout.setSpacing(5)
        editor_header = QHBoxLayout()
        self.edit_title = QLabel()
        theme.apply_style(self.edit_title, "font-weight:600;color:#655447;")
        editor_header.addWidget(self.edit_title, 1)
        self.collapse = QPushButton(tr('收起'))
        self.collapse.clicked.connect(self.collapse_editor)
        editor_header.addWidget(self.collapse)
        editor_layout.addLayout(editor_header)
        self.wave = WaveformEditor(self.editor)
        self.waveform = self.wave
        self.wave.setMinimumHeight(90)
        self.wave.setMaximumHeight(125)
        self.wave.selectionChanged.connect(self._wave_selection)
        self.wave.audioDropped.connect(self._wave_import_drop)
        self.wave.dropRejected.connect(self.set_error)
        self.wave.set_import_enabled(False)
        editor_layout.addWidget(self.wave)
        edit_row = QHBoxLayout()
        self.keep, self.remove, self.reselect = QPushButton(tr('保留选区')), QPushButton(tr('删除选区')), QPushButton(tr('重选'))
        self.undo, self.restore = QPushButton(tr('撤销裁剪')), QPushButton(tr('还原音轨'))
        for button in (self.keep, self.remove, self.reselect, self.undo, self.restore):
            edit_row.addWidget(button)
        edit_row.addStretch(1)
        self.keep.setToolTip(tr('只保留选区；裁剪基于已确认处理音轨，不重新调整响度。'))
        self.remove.setToolTip(tr('删除选区，保留两侧并拼接；不修改处理基底。'))
        self.reselect.setToolTip(tr('清空当前选区，不撤销已提交裁剪。'))
        self.keep.clicked.connect(lambda: self._edit("keep"))
        self.remove.clicked.connect(lambda: self._edit("remove"))
        self.reselect.clicked.connect(self.wave.clear_selection)
        self.undo.clicked.connect(lambda: self._edit("undo"))
        self.restore.clicked.connect(lambda: self._edit("restore"))
        editor_layout.addLayout(edit_row)
        self.playback_controls = ExportPlaybackControls(self.editor)
        self.playback_controls.source_changed.connect(self._source_changed)
        self.playback_controls.retry_requested.connect(self._retry)
        editor_layout.addWidget(self.playback_controls)
        self.remedy_button = QPushButton(tr('手动处理音轨'))
        self.remedy_button.clicked.connect(lambda: self.remedy_requested.emit(self._active_slot))
        self.remedy_button.hide()
        editor_layout.addWidget(self.remedy_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.player = AudioPlayer(self.editor, compact=True, time_precision_ms=True)
        editor_layout.addWidget(self.player)
        self.content.addWidget(self.editor)
        self.content.setStretchFactor(0, 3)
        self.content.setStretchFactor(1, 1)
        self.editor.hide()
        outer.addWidget(self.content, 1)

        self.family_tools = QWidget()
        tools = QHBoxLayout(self.family_tools)
        tools.setContentsMargins(0, 1, 0, 1)
        self.family_label = QLabel(tr('选择一个触发家族以补齐槽位'))
        self.family_label.setObjectName("landMuted")
        self.family_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        tools.addWidget(self.family_label, 1)
        self.fill_button, self.rearrange_button = QPushButton(tr('补齐空位')), QPushButton(tr('重排分配'))
        self.undo_allocation_button = QPushButton(tr('撤销分配'))
        self.silence_button = QPushButton(tr('插入0.1秒静音'))
        self.fill_button.setToolTip(tr('预览循环补齐缺失槽位；默认保留已有音轨。'))
        self.rearrange_button.setToolTip(tr('先查看源→目标分配预览；覆盖已有音轨须明确确认。'))
        self.silence_button.setToolTip(tr('只为当前槽位插入明确的0.1秒静音；空台词不会自动变成静音。'))
        self.fill_button.clicked.connect(lambda: self._allocate("fill"))
        self.rearrange_button.clicked.connect(lambda: self._allocate("rearrange"))
        self.undo_allocation_button.clicked.connect(self.undo_allocation_requested)
        self.silence_button.clicked.connect(self._silence)
        for button in (self.fill_button, self.rearrange_button, self.undo_allocation_button, self.silence_button):
            tools.addWidget(button)
        outer.addWidget(self.family_tools)
        task_row = QHBoxLayout()
        self.task_status = QLabel(tr('空白台词可编辑或拖入音频；每条音频独立制作。'))
        self.task_status.setObjectName("landMuted")
        self.task_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        task_row.addWidget(self.task_status, 1)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setMaximumWidth(160)
        self.progress.setMaximumHeight(18)
        # 页内自写的进度条样式保持原字面量（radius 5/4、chunk #ed9a50）：换成
        # theme.progress_qss() 的统一档（radius 8/7、@glass 描边、chunk #E77926）会
        # 改浅色基线，属外观改版、不在本批。只把通道换成 apply_style，深色按角色重映射。
        theme.apply_style(self.progress, "QProgressBar {border:1px solid #eee4d9;border-radius:5px;background:#faf7f3;text-align:center;} QProgressBar::chunk {background:#ed9a50;border-radius:4px;}")
        task_row.addWidget(self.progress)
        self.cancel = QPushButton(tr('取消'))
        self.cancel.setEnabled(False)
        self.cancel.clicked.connect(self.cancel_requested)
        task_row.addWidget(self.cancel)
        self.logs_button = QPushButton(tr('日志'))
        task_row.addWidget(self.logs_button)
        outer.addLayout(task_row)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.document().setMaximumBlockCount(800)
        self.log.setMaximumHeight(88)
        self.log.hide()
        self.logs_button.clicked.connect(self._toggle_log)
        outer.addWidget(self.log)
        self._refresh_actions()

    @property
    def dirty(self):
        controller = getattr(self, "controller", None)
        return bool(self.delegate._active_editor is not None or self.settings_panel.dirty
            or self.export_settings_panel.dirty or (controller is not None and controller.has_unsaved_writes))

    def set_context(self, project, config, project_id, speaker_id, preferred_version="v4"):
        if self._closed:
            raise ValueError(tr('陆战页面已关闭；请由项目路由建立新的页面，不能复活已释放控件。'))
        self.commit_active_editor()
        self.player.stop()
        changed = (self.project, self.project_id, self.speaker_id) != (Path(project).resolve(), project_id, speaker_id)
        self.project, self.config = Path(project).resolve(), config
        self.heading.setText(tr('{value_1} · 陆战语音制作', value_1=config.get('name', tr('陆战项目'))))
        self.project_id, self.speaker_id = project_id, speaker_id
        self._context_generation += 1
        if changed:
            self.collapse_editor()
            self._descriptors.clear()
            self._tracks.clear()
            self._expanded.clear()
            self._section_views.clear()
            self._section_categories.clear()
            self.set_store({})
        self.settings_panel.set_context(project, config, project_id, speaker_id, preferred_version)
        self.export_settings_panel.set_context(project, config)
        self.completion_binding.set_context(project, config)

    def commit_active_editor(self):
        self.delegate.commit_active_editor()

    def _text_edited(self, identity, text):
        # Keep the view's pending text across a local search/section refresh while
        # the shared coordinator serializes its authoritative project write.
        if identity in self.store.get("items", {}):
            self.store["items"][identity]["text"] = text
        self.text_changed.emit(identity, text)

    def set_store(self, store):
        live_index = self.delegate._active_index
        live_identity = live_index.data(Qt.ItemDataRole.UserRole + 2) if live_index.isValid() else ""
        store = copy.deepcopy(store or {})
        if live_identity and self.delegate._active_editor is not None and live_identity in store.get("items", {}):
            # The authoritative save is triggered explicitly at navigation/save/
            # generation boundaries, not by another slot finishing in background.
            store["items"][live_identity]["text"] = self.model.items[live_identity].get("text", "")
        for identity, row in store.get("items", {}).items():
            previous = self.store.get("items", {}).get(identity, {})
            before, after = previous.get("current_audio") or {}, row.get("current_audio") or {}
            identity_fields = ("audio_id", "source_id", "task_id", "sha256", "path", "audio_path")
            if previous and any(before.get(key) != after.get(key) for key in identity_fields):
                self._descriptors.pop(identity, None)
                self._tracks.pop(identity, None)
                self.model.waves.pop(identity, None)
                self.model.states[identity] = {"state": "preparing" if after else "incomplete", "message": ""}
                if identity == self._active_slot:
                    self.player.stop()
                    self.player.set_audio(None)
                    self.wave.set_wave({})
                    self.playback_controls.message(tr('新音频正在准备；旧成果保留在历史中。') if after else tr('尚无当前音轨'))
        old_ids = [item for item in self.model.order]
        old_top, selected = self.tree.verticalScrollBar().value(), self.current_slot_id()
        expanded = {node.identity for node in self.model.family_nodes.values()
            if self.tree.isExpanded(self.model.createIndex(node.parent_node.children.index(node), 0, node))}
        self._expanded.update(expanded)
        self.store = store
        self._sync_categories(store)
        self.model.set_store(self.store)
        # The category selector owns directory navigation; show only its triggers,
        # rather than expanding all directories into a second navigation tree.
        self.tree.setRootIndex(self.model.index(0, 0) if len(self.model.root.children) == 1 else QModelIndex())
        for row, group in enumerate(self.model.root.children):
            self.tree.setExpanded(self.model.index(row, 0), True)
            for number, family in enumerate(group.children):
                idx = self.model.index(number, 0, self.model.index(row, 0))
                self.tree.setExpanded(idx, bool(self.model.query) or family.identity in self._expanded)
        self.list_stack.setCurrentWidget(self.tree if self.model.items else self.empty)
        if selected in self.model.slot_nodes:
            self.tree.setCurrentIndex(self.model.index_for_slot(selected))
        elif self._active_slot and self._active_slot not in self.model.items:
            self.collapse_editor()
        if old_ids == self.model.order:
            self.tree.verticalScrollBar().setValue(old_top)
        self._summary()
        self._refresh_actions()
        self._resize_columns()
        self.completion_binding.refresh()

    def _sync_categories(self, store):
        groups = _records(store.get("groups"), "group_id")
        present = {display_category(row) for row in store.get("items", {}).values()
            if display_section(row) == self.model.section}
        order = [key for key in CATEGORY_ORDER.get(self.model.section, ()) if key in present]
        order.extend(sorted(present - set(order)))
        choices = [(key, _category_display_label(key, groups)) for key in order]
        previous = self.model.category or self._section_categories.get(self.model.section)
        selected = previous if previous in present else next(iter(order), "")
        existing = [(self.categories.tabData(i), self.categories.tabText(i)) for i in range(self.categories.count())]
        self.categories.blockSignals(True)
        try:
            if existing != choices:
                while self.categories.count():
                    self.categories.removeTab(0)
                for key, label in choices:
                    number = self.categories.addTab(label)
                    self.categories.setTabData(number, key)
            if selected:
                self.categories.setCurrentIndex(order.index(selected))
        finally:
            self.categories.blockSignals(False)
        self.model.category = selected
        self._section_categories[self.model.section] = selected
        self.categories.setVisible(bool(choices))

    def _view_key(self):
        return self.model.section, self.model.category

    def _category_changed(self, index):
        if index < 0 or not hasattr(self, "model"):
            return
        self.commit_active_editor()
        self._section_views[self._view_key()] = self.tree.verticalScrollBar().value()
        self.player.stop()
        self.collapse_editor()
        self.model.category = self.categories.tabData(index)
        self._section_categories[self.model.section] = self.model.category
        self.set_store(self.store)
        self.tree.verticalScrollBar().setValue(self._section_views.get(self._view_key(), 0))

    def _section_changed(self, index):
        self.commit_active_editor()
        self._section_views[self._view_key()] = self.tree.verticalScrollBar().value()
        self.player.stop()
        self.collapse_editor()
        self.model.section = self.sections.tabData(index)
        self.model.category = self._section_categories.get(self.model.section, "")
        self.set_store(self.store)
        self.tree.verticalScrollBar().setValue(self._section_views.get(self._view_key(), 0))

    def _filter_changed(self, *_):
        self.commit_active_editor()
        self.model.query, self.model.status_filter = self.search.text().strip(), self.filter.currentData()
        self.set_store(self.store)

    def _summary(self):
        all_rows = [self.model.items[key] for key in self.model.order]
        section_rows = [row for row in all_rows if display_section(row) == self.model.section]
        rows = [row for row in section_rows if self.model.in_category(row)]
        ready = sum(self.model.ready(row) for row in rows)
        checking = sum(self.model.state(row) == "checking" for row in rows)
        blank = sum(not row.get("text", "").strip() for row in rows)
        section = tr(SECTION_LABELS.get(self.model.section, ""))
        category = _category_display_label(self.model.category, self.model.groups)
        self.summary.setText(tr('{value_1} / {value_2}  {value_3} 槽位  ·  音轨就绪 {value_4}  ·  台词留空 {value_5}  ·  {value_6} {value_7}  ·  全表 {value_8}', value_1=section, value_2=category, value_3=len(rows), value_4=ready, value_5=blank, value_6=section, value_7=len(section_rows), value_8=len(all_rows)))
        if checking:
            self.summary.setText(tr('{value_1}  ·  待核验 {value_2}', value_1=self.summary.text(), value_2=checking))
        if self.model.items and not self.model.slot_nodes:
            self.summary.setText(tr('{value_1}  ·  当前筛选无匹配', value_1=self.summary.text()))

    def set_slot_state(self, identity, state, message=""):
        self.model.update_state(identity, state, message)
        self._summary()
        if identity == self._active_slot:
            self.playback_controls.message(message or STATE_LABELS.get(state, state))
            self.playback_controls.set_retry_state({"state": state}, enabled=not self._busy)
            self.remedy_button.setVisible(state in {"needs_manual", "confirmation_required"})
        self._refresh_actions()

    def select_slot(self, identity):
        row = self.model.items.get(identity)
        if not row:
            return False
        section = display_section(row)
        if section != self.model.section:
            for i in range(self.sections.count()):
                if self.sections.tabData(i) == section:
                    self.sections.setCurrentIndex(i)
                    break
        category = display_category(row)
        if category != self.model.category:
            for i in range(self.categories.count()):
                if self.categories.tabData(i) == category:
                    self.categories.setCurrentIndex(i)
                    break
        index = self.model.index_for_slot(identity)
        if not index.isValid():
            return False
        ancestor = index.parent()
        while ancestor.isValid():
            self.tree.setExpanded(ancestor, True)
            ancestor = ancestor.parent()
        self.tree.setCurrentIndex(index)
        self.tree.scrollTo(index, QAbstractItemView.ScrollHint.EnsureVisible)
        return True

    def current_slot_id(self):
        index = self.tree.currentIndex()
        return index.data(Qt.ItemDataRole.UserRole + 2) if index.data(Qt.ItemDataRole.UserRole + 1) == "slot" else ""

    def selected_slot_ids(self):
        ids = {index.data(Qt.ItemDataRole.UserRole + 2) for index in self.tree.selectionModel().selectedRows(0)
               if index.data(Qt.ItemDataRole.UserRole + 1) == "slot"}
        return [identity for identity in self.model.order if identity in ids
            and self.model.in_category(self.model.items[identity])]

    def current_family_id(self):
        index = self.tree.currentIndex()
        node = self.model.node(index)
        return node.identity if node.kind == "family" else node.data.get("family_id", "") if node.kind == "slot" else ""

    def _selection_changed(self, current, previous):
        self._refresh_actions()
        if current.data(Qt.ItemDataRole.UserRole + 1) == "slot":
            identity = current.data(Qt.ItemDataRole.UserRole + 2)
            self.slot_selected.emit(identity)

    def _remember_expansion(self, index):
        if index.data(Qt.ItemDataRole.UserRole + 1) == "family":
            self._expanded.add(index.data(Qt.ItemDataRole.UserRole + 2))

    def _remember_collapse(self, index):
        if index.data(Qt.ItemDataRole.UserRole + 1) == "family":
            self._expanded.discard(index.data(Qt.ItemDataRole.UserRole + 2))

    def _refresh_actions(self):
        family_id, slot_id = self.current_family_id(), self.current_slot_id()
        family = self.model.families.get(family_id, {})
        source_key = family.get("source_key", "")
        label = tr('单槽 · {value_1}', value_1=source_key[len('singleton:'):]) if source_key.startswith("singleton:") else source_key
        self.family_label.setText((label or family.get("label") or family.get("description") or family_id)
            if family_id else tr('选择一个触发家族以管理槽位'))
        self.family_label.setToolTip(self.family_label.text())
        count = sum(item.get("family_id") == family_id for item in self.model.items.values()) if family_id else 0
        for button in (self.fill_button, self.rearrange_button):
            button.setEnabled(count > 1 and not self._busy)
        self.silence_button.setEnabled(bool(slot_id) and not self._busy)
        self.undo_allocation_button.setEnabled(bool(self.store.get("allocation_history") or self.store.get("undo")) and not self._busy)
        self._wave_selection(self.wave.selection)

    def _row_action(self, identity, action):
        self.commit_active_editor()
        if identity not in self.model.items:
            return
        if action == "generate":
            if self.delegate.available(self.model.items[identity], action):
                self.generate_requested.emit(identity)
            return
        if action == "export":
            if self.delegate.available(self.model.items[identity], action):
                self.export_requested.emit([identity])
            return
        self.select_slot(identity)
        if action == "expand":
            if self._active_slot == identity and self.editor.isVisible():
                self.collapse_editor()
            else:
                self.expand_slot(identity)
        elif action == "play":
            # Playback is not an instruction to reveal the waveform editor.
            if self._activate_slot(identity):
                self.playback_requested.emit(identity, 'prepared', True)

    def _activate_slot(self, identity):
        """Retarget the one current track without changing editor visibility."""
        if identity not in self.model.items:
            return False
        if self._active_slot != identity:
            if self._busy or self.wave.selection:
                self.set_error(tr('当前音轨有未保存的选区或操作，已保留；请先完成或清空选区。'))
                if self._active_slot in self.model.items:
                    self.select_slot(self._active_slot)
                return False
            self.player.stop()
            self.player.set_audio(None)
            self._active_slot = identity
            self.wave.set_wave({})
            self._apply_playback(identity)
        elif not self.player.audio_path:
            self._apply_playback(identity)
        self.delegate.expanded_slot = identity if self.editor.isVisible() else ""
        row = self.model.items[identity]
        self.edit_title.setText(tr('{value_1}  ·  音轨编辑', value_1=row.get('stem') or identity))
        self.slot_selected.emit(identity)
        self._refresh_actions()
        self.tree.viewport().update()
        return True

    def expand_slot(self, identity):
        if not self._activate_slot(identity):
            return
        self.delegate.expanded_slot = identity
        self.editor.show()
        editor_height = 260 if self.height() >= 850 else 160
        self.content.setSizes([max(96, self.content.height() - editor_height), editor_height])
        self._compact_layout()
        self.tree.viewport().update()
        self._refresh_actions()
        generation = self._context_generation
        QTimer.singleShot(0, lambda: self._ensure_active_visible(identity, generation))

    def _ensure_active_visible(self, identity, generation):
        if not self._closed and identity == self._active_slot and generation == self._context_generation:
            index = self.model.index_for_slot(identity)
            if index.isValid():
                self.tree.scrollTo(index, QAbstractItemView.ScrollHint.EnsureVisible)

    def collapse_editor(self):
        self.player.stop()
        self.player.set_audio(None)
        self.editor.hide()
        self._active_slot, self.delegate.expanded_slot = "", ""
        self.wave.set_wave({})
        self.tree.viewport().update()
        self._compact_layout()

    def set_playback(self, identity, descriptor, track=None):
        """Apply a coordinator-verified path/identity; never start playback here."""
        if identity not in self.model.items:
            return
        self._descriptors[identity] = copy.deepcopy(descriptor or {})
        if track is not None:
            self._tracks[identity] = copy.deepcopy(track)
        wave = copy.deepcopy((descriptor or {}).get("wave") or {})
        for key in ("peaks", "frames", "sample_rate"):
            if key in (descriptor or {}):
                wave[key] = descriptor[key]
        if wave:
            self.model.waves[identity] = wave
            index = self.model.index_for_slot(identity, 2)
            if index.isValid():
                self.model.dataChanged.emit(index, index)
        if identity == self._active_slot:
            self._apply_playback(identity)

    def _apply_playback(self, identity):
        descriptor = self._descriptors.get(identity, {})
        source = 'prepared'
        if descriptor.get("source") and descriptor["source"] != source:
            self.player.stop()
            self.player.set_audio(None)
            self.wave.set_wave({})
            self.playback_controls.message(tr('音轨尚未就绪'))
            self._wave_selection(None)
            return
        path = descriptor.get("path") or descriptor.get("audio_path")
        # No fallback to current_audio/raw source: a missing processed track stays pending.
        self.player.stop()
        self.player.set_audio(path, expected_sha256=descriptor.get("sha256", ""),
            private_copy=bool(descriptor.get("private_copy")))
        wave = copy.deepcopy(descriptor.get("wave") or self.model.waves.get(identity, {}))
        track = self._tracks.get(identity)
        if track:
            frames, rate = native_track_timeline(track)
            if frames and rate:
                wave.update(frames=frames, sample_rate=rate)
        self.wave.set_wave(wave if path else {})
        self.playback_controls.message(descriptor.get("message") or (tr('已处理音轨 · 不会自动播放') if path else tr('音轨尚未就绪')))
        self.playback_controls.set_retry_state(descriptor.get("preparation"), enabled=not self._busy)
        self.remedy_button.setVisible(descriptor.get("state") in {"needs_manual", "confirmation_required"})
        self._wave_selection(None)

    def _source_changed(self, _source):
        # Keep one coordinator-verified current track, including callbacks from
        # historical playback mode state. Raw audio remains in the project.
        source = 'prepared'
        self.player.stop()
        self.player.set_audio(None)
        self.wave.set_wave({})
        self.playback_source_changed.emit(source)
        if self._active_slot:
            self.playback_requested.emit(self._active_slot, source, False)

    def _wave_selection(self, selection):
        available = bool(self._active_slot and self.player.audio_path and not self._busy)
        self.wave.set_import_enabled(bool(self._active_slot in self.model.items and not self._busy))
        self.keep.setEnabled(available and bool(selection))
        self.remove.setEnabled(available and bool(selection))
        self.reselect.setEnabled(bool(selection))
        self.undo.setEnabled(available)
        self.restore.setEnabled(available)

    def _edit(self, operation):
        if not self._active_slot or self._busy:
            return
        selection = self.wave.selection
        if operation in {"keep", "remove"} and not selection:
            return
        self.edit_requested.emit(self._active_slot, operation, selection)

    def _import_drop(self, identity, path):
        if not self._busy:
            self.commit_active_editor()
            self.import_requested.emit(identity, path)

    def _wave_import_drop(self, path):
        # The shared wave rejects drops over an active crop selection; retain
        # the same slot ownership and busy gate as the existing list importer.
        if self._active_slot in self.model.items and not self._busy:
            self._import_drop(self._active_slot, path)

    def _slot_menu(self, point):
        index = self.tree.indexAt(point)
        if index.data(Qt.ItemDataRole.UserRole + 1) != "slot":
            return
        identity = index.data(Qt.ItemDataRole.UserRole + 2)
        self.tree.setCurrentIndex(index)
        menu = QMenu(self.tree)
        load = menu.addAction(tr('导入已裁音频…'), lambda: self.import_requested.emit(identity, ""))
        silence = menu.addAction(tr('插入0.1秒静音'), lambda: self.silence_requested.emit(identity))
        manual = menu.addAction(tr('手动处理待确认音轨…'), lambda: self.remedy_requested.emit(identity))
        for action in (load, silence, manual):
            action.setEnabled(not self._busy)
        menu.exec(self.tree.viewport().mapToGlobal(point))

    def _allocate(self, mode):
        self.commit_active_editor()
        if not self._busy and self.current_family_id():
            self.allocation_requested.emit(self.current_family_id(), mode)

    def _silence(self):
        if not self._busy and self.current_slot_id():
            self.silence_requested.emit(self.current_slot_id())

    def _retry(self):
        if self._active_slot and not self._busy:
            self.retry_requested.emit(self._active_slot)

    def _save_table(self):
        self.commit_active_editor()
        self.save_table_requested.emit()

    def _export_selected(self):
        self.commit_active_editor()
        self.export_requested.emit(self.selected_slot_ids())

    def _export_scope(self, *, current):
        self.commit_active_editor()
        identities = [identity for identity in self.model.order
            if self.model.items[identity].get("current_audio") and self.model.items[identity].get("status") != "stale"
            and (not current or self.model.in_category(self.model.items[identity]))]
        self.export_requested.emit(identities)

    def set_busy(self, busy, message=""):
        self._busy = bool(busy)
        self.model.editable = self.delegate.can_write = not busy
        self.tree.allow_import = not busy
        self.cancel.setEnabled(bool(busy))
        self.save_table_button.setEnabled(not busy)
        self.settings_panel.setEnabled(not busy)
        self.more_button.setEnabled(not busy)
        if message:
            self.task_status.setText(localize_message(message))
        self.tree.viewport().update()
        self._refresh_actions()

    def set_progress(self, value, message=""):
        if value is None:
            self.progress.setRange(0, 0)
        else:
            self.progress.setRange(0, 100)
            self.progress.setValue(max(0, min(100, round(value))))
        if message:
            self.task_status.setText(localize_message(message))

    def set_error(self, message):
        self.error_label.setText(localize_message(str(message or "")))
        self.error_label.setVisible(bool(message))

    def set_log_task(self, task_id):
        """Follow one real task log; only read it while the panel is visible."""
        self._log_task_id = str(task_id or "")
        self._refresh_task_log()

    def _toggle_log(self):
        visible = not self.log.isVisible()
        self.log.setVisible(visible)
        if visible:
            self._refresh_task_log()

    def _refresh_task_log(self):
        # read_log() is synchronous file IO, so never call it for hidden panels
        # or on every record_changed notification (see set_log_task callers).
        if self._closed or not self.log.isVisible():
            return
        task_id = self._log_task_id
        reader = getattr(self.manager, "read_log", None)
        if not task_id or not callable(reader):
            self._show_log("")
            return
        try:
            text = reader(task_id)
        except (OSError, ValueError):
            text = ""
        self._show_log("\n".join(str(text or "").splitlines()[-1000:]))

    def _show_log(self, text):
        text = str(text or "")
        if text == self.log.toPlainText():
            return
        self.log.clear()
        if text:
            self.append_log(text)
        self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    def append_log(self, text):
        self.log.appendPlainText(str(text))

    def _resize_columns(self):
        if hasattr(self, "tree"):
            self.tree.schedule_column_resize()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._compact_layout()
        self._resize_columns()

    def _compact_layout(self):
        if not hasattr(self, "editor"):
            return
        compact = self.height() < 760
        self.outer_layout.setSpacing(5 if compact else 8)
        self.settings_scroll.setMinimumHeight(48 if compact else 90)
        self.settings_scroll.setMaximumHeight(80 if compact and not self.editor.isHidden()
            else 120 if compact else 150 if not self.editor.isHidden() else 174)
        self.settings_section.setContentHeight(self.settings_scroll.maximumHeight())

    def save_current(self):
        self.commit_active_editor()
        controller = getattr(self, "controller", None)
        if controller is not None and hasattr(controller, "flush_pending") and controller.flush_pending() is False:
            return False
        return bool(self.export_settings_panel.flush() and self.settings_panel.save_current())

    def shutdown(self):
        if self._closed:
            return True
        if not self.save_current():
            return False
        controller = getattr(self, "controller", None)
        if controller is not None and controller.shutdown() is False:
            return False
        if self.settings_panel.shutdown() is False:
            return False
        if hasattr(self.export_settings_panel, "shutdown") and self.export_settings_panel.shutdown() is False:
            return False
        self._closed = True
        self.completion_binding.stop()
        self.player.shutdown()
        self.session_controls.suspend()
        return True
