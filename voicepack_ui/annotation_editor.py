"""Native, revision-based annotation review for a fixed project speaker."""

from __future__ import annotations

from voicepack_backend.ui_i18n import tr, localize_message

from voicepack_backend.project_paths import project_descriptor_path

import copy
import json
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit,
    QPushButton, QSplitter, QVBoxLayout, QWidget, QFileDialog,
)

from voicepack_backend.annotations import AnnotationError, AnnotationStore
from voicepack_ui.controls import ScrollSafeComboBox
from voicepack_ui.media_player import AudioPlayer

EDITOR_STYLE = """
QDialog { background: #FAF9F6; color: #302B26; }
QLabel { background: transparent; color: #655D54; }
QLabel#annotationHeader { color: #302B26; font-size: 15px; font-weight: 600; padding: 4px 0; }
QLineEdit, QPlainTextEdit, QListWidget { background: white; color: #302B26;
    border: 1px solid #DED8D0; border-radius: 7px; padding: 7px; }
QLineEdit:focus, QPlainTextEdit:focus { border-color: #E77926; }
QLineEdit:read-only { background: #F4F2EE; color: #756C63; }
QPlainTextEdit { padding: 12px; font-size: 14px; }
QListWidget::item { padding: 9px 6px; border-bottom: 1px solid #F2EEE8; }
QListWidget::item:selected { color: #A8541A; background: #FFF1E6; }
QPushButton { border: 1px solid #DED8D0; background: white; color: #4D443C;
    border-radius: 7px; padding: 7px 14px; }
QPushButton:hover:enabled, QPushButton:focus:enabled { color: #B45B20; border-color: #E77926; }
QPushButton:disabled { color: #ADA59D; background: #F2F0EC; }
QPushButton#saveRevision { background: #E77926; color: white; border-color: #E77926; font-weight: 600; }
QSplitter::handle { background: transparent; width: 8px; }
"""

def _editor_style():
    return EDITOR_STYLE.replace("__CHEVRON__", (Path(__file__).parent / "assets/chevron_down.svg").as_posix())


class AnnotationImportDialog(QDialog):
    """Require an explicit external speaker-label mapping before importing."""

    def __init__(self, list_path: str | Path, speaker_id: str, *, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr('确认标注归属'))
        self.setStyleSheet(_editor_style())
        self.resize(540, 280)
        labels = set()
        for number, line in enumerate(Path(list_path).read_text(encoding="utf-8-sig").splitlines(), 1):
            if not line.strip():
                continue
            fields = line.split("|")
            if len(fields) != 4 or not all(field.strip() for field in fields):
                raise AnnotationError('标注第 {value0} 行必须是四个非空字段。' .format(value0=(number)))
            labels.add(fields[1].strip())
        if not labels:
            raise AnnotationError('标注文件为空。')
        self.labels = sorted(labels)
        layout = QVBoxLayout(self)
        explanation = QLabel(tr('将外部标注的副本存入当前项目，并归属于说话人 {value0}。\n原标注和音频保持不变。', value0=(speaker_id)))
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        source = QLabel(str(Path(list_path).resolve()))
        source.setWordWrap(True)
        source.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(source)
        self.label_combo = ScrollSafeComboBox()
        if len(self.labels) > 1:
            self.label_combo.addItem(tr('请选择单个来源说话人标签'), None)
            for label in self.labels:
                self.label_combo.addItem(tr('仅导入：{value0}', value0=(label)), label)
        else:
            self.label_combo.addItem(tr('来源标签：{value0}', value0=(self.labels[0])), self.labels[0])
        layout.addWidget(self.label_combo)
        self.confirmed_checkbox = QCheckBox(tr('我确认所选标注属于当前说话人'))
        layout.addWidget(self.confirmed_checkbox)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr('确认并导入副本'))
        buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        def update_confirmation():
            buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(
                self.confirmed_checkbox.isChecked() and self.label_combo.currentData() is not None)
        self.confirmed_checkbox.toggled.connect(update_confirmation)
        self.label_combo.currentIndexChanged.connect(update_confirmation)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @property
    def source_labels(self) -> list[str]:
        selected = self.label_combo.currentData()
        return [selected] if selected is not None else []

    def accept(self) -> None:
        if self.confirmed_checkbox.isChecked() and self.source_labels:
            super().accept()


class AnnotationEditorDialog(QDialog):
    saved = Signal(dict)
    dirtyChanged = Signal(bool)

    def __init__(self, project_path: str | Path, speaker_id: str, revision=None, *,
                 parent=None, ffmpeg_path: str | Path | None = None, store=None) -> None:
        super().__init__(parent)
        self.project_path = Path(project_path).resolve()
        self.speaker_id = speaker_id
        config = json.loads((project_descriptor_path(self.project_path)).read_text(encoding="utf-8"))
        self.speaker_name = next((speaker["name"] for speaker in config["speakers"]
                                  if speaker["id"] == speaker_id), speaker_id)
        self.store = store or AnnotationStore(self.project_path, speaker_id)
        if isinstance(revision, dict):
            if revision.get("speaker_id") != speaker_id or revision.get("project_id") != self.store.project_id:
                raise AnnotationError('标注版本不属于当前项目说话人。')
            revision = revision["revision"]
        self.revision = copy.deepcopy(self.store.read_revision(revision))
        self.expected_revision = self.revision.get("active_revision", self.store.current_revision())
        self.base_revision = self.revision["revision"]
        self.rows = copy.deepcopy(self.revision["rows"])
        self._baseline = copy.deepcopy(self.rows)
        self._dirty = False
        self._loading = False
        self._current_index = -1
        self._closing = False
        self.setWindowTitle(tr('标注校对'))
        self.setStyleSheet(_editor_style())
        self.resize(1040, 700)
        self.setMinimumSize(760, 520)
        self._build_ui(ffmpeg_path)
        self._refresh_list()
        self._update_header()

    @classmethod
    def from_external_list(cls, project_path, speaker_id, list_path, *, audio_dir="", parent=None,
                           ffmpeg_path=None, store=None):
        store = store or AnnotationStore(project_path, speaker_id)
        expected = store.current_revision()
        mapping = AnnotationImportDialog(list_path, speaker_id, parent=parent)
        if (mapping.exec() != QDialog.DialogCode.Accepted or not mapping.confirmed_checkbox.isChecked()
                or not mapping.source_labels):
            return None
        record = store.import_list(list_path, audio_dir=audio_dir, confirmed_mapping=True,
                                   source_labels=mapping.source_labels, expected_revision=expected)
        return cls(project_path, speaker_id, record, parent=parent, ffmpeg_path=ffmpeg_path, store=store)

    @property
    def dirty(self) -> bool:
        return self._dirty

    def _build_ui(self, ffmpeg_path) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 18)
        layout.setSpacing(12)
        self.header_label = QLabel()
        self.header_label.setObjectName("annotationHeader")
        self.header_label.setWordWrap(True)
        self.header_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.header_label)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(tr('搜索文件名、文本或状态'))
        self.filter_combo = ScrollSafeComboBox()
        for label, key in ((tr('全部条目'), "all"), (tr('尚未校对'), "unreviewed"), (tr('失败或空文本'), "failed")):
            self.filter_combo.addItem(label, key)
        self.entry_list = QListWidget()
        self.entry_list.setMinimumWidth(220)
        self.count_label = QLabel()
        left_layout.addWidget(self.search_edit)
        left_layout.addWidget(self.filter_combo)
        left_layout.addWidget(self.entry_list, 1)
        left_layout.addWidget(self.count_label)
        splitter.addWidget(left)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(10, 0, 0, 0)
        form = QFormLayout()
        self.path_edit = QLineEdit()
        self.path_edit.setReadOnly(True)
        self.meta_label = QLabel()
        self.meta_label.setWordWrap(True)
        self.meta_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow(tr('原音频'), self.path_edit)
        form.addRow(tr('只读信息'), self.meta_label)
        right_layout.addLayout(form)
        self.audio_player = AudioPlayer(right, ffmpeg_path=ffmpeg_path)
        right_layout.addWidget(self.audio_player)
        self.text_edit = QPlainTextEdit()
        self.text_edit.setPlaceholderText(tr('在这里校对当前音频的文本'))
        right_layout.addWidget(self.text_edit, 1)
        self.reviewed_checkbox = QCheckBox(tr('此条已校对'))
        right_layout.addWidget(self.reviewed_checkbox)
        navigation = QHBoxLayout()
        self.previous_button = QPushButton(tr('上一条'))
        self.next_button = QPushButton(tr('下一条'))
        navigation.addWidget(self.previous_button)
        navigation.addWidget(self.next_button)
        navigation.addStretch()
        right_layout.addLayout(navigation)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        layout.addWidget(splitter, 1)
        self.status_label = QLabel(tr('保存将创建新的标注版本，原标注与原音频不改写。'))
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.save_button = QPushButton(tr('保存新版本'))
        self.save_button.setObjectName("saveRevision")
        self.save_as_button = QPushButton(tr('另存为 .list'))
        self.close_button = QPushButton(tr('关闭'))
        for button in (self.save_button, self.save_as_button, self.close_button):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.search_edit.textChanged.connect(self._refresh_list)
        self.filter_combo.currentIndexChanged.connect(self._refresh_list)
        self.entry_list.currentItemChanged.connect(self._selection_changed)
        self.text_edit.textChanged.connect(self._text_changed)
        self.reviewed_checkbox.toggled.connect(self._review_changed)
        self.previous_button.clicked.connect(lambda: self._navigate(-1))
        self.next_button.clicked.connect(lambda: self._navigate(1))
        self.save_button.clicked.connect(self.save_revision)
        self.save_as_button.clicked.connect(self.save_as)
        self.close_button.clicked.connect(self.reject)

    @staticmethod
    def _valid_text(row: dict) -> bool:
        return bool(str(row.get("text", "")).strip()) and row.get("status") in ("succeeded", "ok")

    def _editable_row(self, row: dict) -> bool:
        if row.get("status") == "skipped":
            return False
        return not (row.get("status") in ("failed", "pending")
                    and row.get("language") != self.store.language)

    def _item_text(self, row: dict) -> str:
        marker = tr('已校对') if row.get("reviewed") else tr('未校对')
        if row.get("status") == "skipped":
            marker = tr('已跳过')
        elif not self._editable_row(row):
            marker = tr('需固定语种重试')
        elif not self._valid_text(row):
            marker = tr('待补文本')
        return f"{row.get('name') or Path(row['path']).name} · {marker}"

    def _refresh_list(self, *unused) -> None:
        selected = self._current_index
        query = self.search_edit.text().casefold().strip()
        mode = self.filter_combo.currentData()
        self.entry_list.blockSignals(True)
        self.entry_list.clear()
        chosen = None
        for index, row in enumerate(self.rows):
            if mode == "unreviewed" and (row.get("reviewed") or row.get("status") == "skipped"):
                continue
            if mode == "failed" and row.get("status") not in ("failed", "pending"):
                continue
            haystack = " ".join(str(row.get(key, "")) for key in ("name", "path", "text", "status")).casefold()
            if query and query not in haystack:
                continue
            item = QListWidgetItem(self._item_text(row))
            item.setData(Qt.ItemDataRole.UserRole, index)
            self.entry_list.addItem(item)
            if index == selected:
                chosen = item
        self.entry_list.blockSignals(False)
        self.entry_list.setCurrentItem(chosen or self.entry_list.item(0))
        self._selection_changed(self.entry_list.currentItem(), None)

    def _selection_changed(self, current, previous) -> None:
        index = current.data(Qt.ItemDataRole.UserRole) if current is not None else -1
        changed = index != self._current_index
        self._current_index = index
        self._loading = True
        self.text_edit.setEnabled(index >= 0)
        self.reviewed_checkbox.setEnabled(index >= 0)
        if index >= 0:
            row = self.rows[index]
            self.text_edit.setEnabled(self._editable_row(row))
            self.path_edit.setText(str(row["path"]))
            self.path_edit.setToolTip(str(row["path"]))
            self.text_edit.setPlainText(row.get("text", ""))
            self.reviewed_checkbox.setChecked(bool(row.get("reviewed")))
            self.reviewed_checkbox.setEnabled(self._valid_text(row))
            self._update_row_metadata(row)
            if changed:
                self.audio_player.set_audio(row["path"])
        else:
            self.path_edit.clear()
            self.text_edit.clear()
            self.meta_label.setText(tr('没有匹配条目。'))
            self.reviewed_checkbox.setChecked(False)
            if changed:
                self.audio_player.set_audio(None)
        self._loading = False
        position = self.entry_list.currentRow()
        self.previous_button.setEnabled(position > 0)
        self.next_button.setEnabled(0 <= position < self.entry_list.count() - 1)
        self.count_label.setText(tr('显示 {value0} / {value1} 条；当前 {value2}', value0=(self.entry_list.count()), value1=(len(self.rows)), value2=(position + 1)))

    def _update_row_metadata(self, row: dict) -> None:
        status = {"succeeded": tr('成功'), "ok": tr('成功'), "failed": tr('失败'), "pending": tr('待处理'), "skipped": tr('已跳过')}.get(row.get("status"), row.get("status", ""))
        source_label = row.get("source_label") or row.get("speaker_label", "")
        details = tr('语种：{value0}；来源标签：{value1}；状态：{value2}', value0=(row.get('language', '')), value1=(source_label), value2=(status))
        if row.get("sha256"):
            details += tr('\n原音频 SHA256：{value0}', value0=(row["sha256"]))
        if row.get("error"):
            details += tr('\n错误或跳过原因：{value0}', value0=(localize_message(str(row["error"]))))
        if row.get("status") in ("failed", "pending") and not self._editable_row(row):
            details += tr('\n识别语种与项目不一致；请按项目制作语种重新识别，不改写此条语种。')
        self.meta_label.setText(details)

    def _navigate(self, direction: int) -> None:
        destination = self.entry_list.currentRow() + direction
        if 0 <= destination < self.entry_list.count():
            self.entry_list.setCurrentRow(destination)

    def _text_changed(self) -> None:
        if self._loading or self._current_index < 0:
            return
        row = self.rows[self._current_index]
        if not self._editable_row(row):
            return
        text = self.text_edit.toPlainText()
        if row.get("text", "") == text:
            return
        row.update(text=text, edited=True, reviewed=False,
                   status="succeeded" if text.strip() else "failed", error="" if text.strip() else "文本为空。")
        self.reviewed_checkbox.blockSignals(True)
        self.reviewed_checkbox.setChecked(False)
        self.reviewed_checkbox.setEnabled(self._valid_text(row))
        self.reviewed_checkbox.blockSignals(False)
        self._update_current_item()
        self._update_row_metadata(row)
        self._recompute_dirty()

    def _review_changed(self, reviewed: bool) -> None:
        if self._loading or self._current_index < 0:
            return
        if not self._editable_row(self.rows[self._current_index]):
            return
        self.rows[self._current_index]["reviewed"] = bool(reviewed)
        self._update_current_item()
        self._recompute_dirty()

    def _update_current_item(self) -> None:
        item = self.entry_list.currentItem()
        if item is not None:
            item.setText(self._item_text(self.rows[self._current_index]))

    def _set_dirty(self, dirty: bool) -> None:
        if self._dirty != dirty:
            self._dirty = dirty
            self.dirtyChanged.emit(dirty)
        self.setWindowTitle(tr('标注校对{value0}', value0=(tr(" · 未保存") if dirty else "")))

    def _recompute_dirty(self) -> None:
        self._set_dirty(self.rows != self._baseline)

    def _update_header(self) -> None:
        self.header_label.setText(tr('项目：{value0}\u3000说话人：{value1}\n标注版本：{value2}', value0=(self.project_path.name), value1=(self.speaker_name), value2=(self.base_revision)))
        self.header_label.setToolTip(tr('项目：{value0}\n说话人 ID：{value1}', value0=(self.project_path), value1=(self.speaker_id)))

    def _confirm_partial(self) -> bool:
        missing = sum(row.get("status") in ("failed", "pending") for row in self.rows)
        if not missing:
            return True
        answer = QMessageBox.question(self, tr('保存部分标注'), tr('仍有 {value0} 条缺少可用文本。确认保存部分标注？\n训练只会使用有效条目。', value0=(missing)),
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        return answer == QMessageBox.StandardButton.Yes

    def save_revision(self) -> bool:
        if not self.dirty and self.base_revision == self.expected_revision:
            return True
        if not self._confirm_partial():
            return False
        try:
            record = self.store.save_revision(copy.deepcopy(self.rows), expected_revision=self.expected_revision,
                                              base_revision=self.base_revision,
                                              allow_partial=any(row.get("status") in ("failed", "pending") for row in self.rows),
                                              source_task_id=self.revision.get("source_task_id", ""))
        except (AnnotationError, OSError, ValueError) as exc:
            QMessageBox.warning(self, tr('标注未保存'), localize_message(str(exc)))
            self.status_label.setText(str(exc))
            return False
        self.revision = copy.deepcopy(record)
        self.expected_revision = record["revision"]
        self.base_revision = record["revision"]
        self.rows = copy.deepcopy(record["rows"])
        self._baseline = copy.deepcopy(self.rows)
        self._set_dirty(False)
        self._refresh_list()
        self._update_header()
        self.status_label.setText(tr('已保存新标注版本：{value0}', value0=(str(record["list_path"]))))
        self.saved.emit(copy.deepcopy(record))
        return True

    def save_as(self) -> bool:
        destination, _ = QFileDialog.getSaveFileName(self, tr('标注另存为'), str(self.project_path / "校对标注.list"), tr('GSV 标注 (*.list)'))
        if not destination:
            return False
        try:
            output = Path(destination).resolve()
            original = self.revision.get("imported_from")
            if ((original and output == Path(original).resolve())
                    or any(output == Path(row["path"]).resolve() for row in self.rows)):
                raise AnnotationError('另存为须选择副本路径，不能覆盖原标注或原音频。')
            if self.dirty and not self.save_revision():
                return False
            path = self.store.export_list(destination, revision=self.base_revision)
        except (AnnotationError, OSError, ValueError) as exc:
            QMessageBox.warning(self, tr('另存为失败'), localize_message(str(exc)))
            return False
        self.status_label.setText(tr('已导出副本：{value0}', value0=(str(path))))
        return True

    def confirm_close(self) -> bool:
        if not self.dirty:
            return True
        answer = QMessageBox.question(self, tr('尚有未保存修改'), tr('关闭前保存新的标注版本？'),
                                      QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                                      QMessageBox.StandardButton.Cancel)
        if answer == QMessageBox.StandardButton.Save:
            return self.save_revision()
        return answer == QMessageBox.StandardButton.Discard

    def reject(self) -> None:
        if self._closing or not self.confirm_close():
            return
        self.finish_confirmed_close()

    def finish_confirmed_close(self) -> None:
        """Finish a host-approved close after every editor/draft check passed."""
        if self._closing:
            return
        self._closing = True
        self.audio_player.shutdown()
        self._set_dirty(False)
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._closing or self.confirm_close():
            self._closing = True
            self.audio_player.shutdown()
            self._set_dirty(False)
            event.accept()
        else:
            event.ignore()
