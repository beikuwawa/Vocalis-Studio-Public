# Copyright (C) 2026 Diderde
# SPDX-License-Identifier: GPL-3.0-only
"""台词表：与时间轴同模型的第二视图（一段一条台词）。

行 = `ClipTimelineModel.segments`，不持有第二份段表。台词（text）与导出
勾选（export）存在同一批 `ClipSegment` 上，时间轴负责切点，这里负责内容。
选中行与 `model.selected` 双向同步；点击行只寻址不播放，▶ 才做单段试听。

编辑走单元格内嵌 `QLineEdit`：双击行或 F2 进入，Enter/失焦提交，
Esc 只取消本次编辑、不退出页面。编辑期间 `refresh()` 直接返回，避免重建
表格把输入框连光标一起换掉。
"""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
)

from voicepack_backend.video_clip_service import ClipSegment, ClipTimelineModel
from voicepack_ui import theme
from voicepack_ui.clip_timeline import format_clock, format_tc

_COLUMNS = ("#", "入点", "出点", "时长", "台词", "导出", "▶")
_TEXT_COL = 4
_EXPORT_COL = 5
_PLAY_COL = 6

SCRIPT_QSS = """
QTableWidget#clipScriptTable {
    background-color: #FFFFFF; alternate-background-color: #FAFAFA;
    border: 1px solid #E0E0E0; border-radius: 10px;
    font-size: 12px; outline: none; }
QTableWidget#clipScriptTable::item {
    padding: 2px 6px; color: #302C28; border: none; }
QTableWidget#clipScriptTable::item:selected {
    background-color: #FFF3E8; color: #B85F1C; }
QTableWidget#clipScriptTable QHeaderView::section {
    background-color: #FAFAFA; color: #817970; border: none;
    border-bottom: 1px solid #E0E0E0; padding: 4px 6px;
    font-size: 11px; font-weight: 600; }
QTableWidget#clipScriptTable QLineEdit {
    background-color: #FFFFFF; border: 1px solid #E77926;
    border-radius: 5px; padding: 1px 5px; color: #302C28;
    font-size: 12px; }
QToolButton#clipScriptPlay {
    background-color: #FFFFFF; border: 1px solid #E0E0E0;
    border-radius: 6px; padding: 0; margin: 1px;
    color: #817970; font-size: 11px; }
QToolButton#clipScriptPlay:hover {
    background-color: #FFF3E8; border-color: #E77926; color: #B85F1C; }
QLabel#clipScriptEmpty { color: #817970; font-size: 12px; }
"""


class ClipScriptTable(QTableWidget):
    """一段一条台词的表格视图；只读写传入的 `ClipTimelineModel`。"""

    #: 点击行 → 把播放头移到该段起点（不播放）
    seek_requested = Signal(int)
    #: ▶ 单段试听：(start_ms, end_ms)；暂停由页面按播放位置负责
    play_requested = Signal(int, int)
    #: 表格选中行已写回 model.selected
    selection_changed = Signal()
    #: 台词已提交进模型（页面据此刷新未导出保护/摘要）
    text_committed = Signal()
    #: 勾选已写回模型
    export_toggled = Signal()
    #: 非编辑态空格：转发页面播放/暂停
    toggle_play_requested = Signal()

    def __init__(self, parent=None, *,
                 timecode: Callable[[int], str] | None = None,
                 duration: Callable[[int], str] | None = None) -> None:
        super().__init__(0, len(_COLUMNS), parent)
        self._model: ClipTimelineModel | None = None
        self._timecode = timecode or (lambda ms: format_tc(ms, None))
        self._duration = duration or format_clock
        self._populating = False
        self._editor: QLineEdit | None = None
        self._editor_row = -1
        #: 重建次数（测试用来确认编辑提交没有同步重建）
        self._build_count = 0
        self.setObjectName("clipScriptTable")
        self.setAccessibleName("台词表")
        self.setToolTip("一段一条台词：双击台词编辑，勾选决定「导出勾选段」导出哪些段")
        self.setHorizontalHeaderLabels(list(_COLUMNS))
        self.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(28)
        header = self.horizontalHeader()
        header.setHighlightSections(False)
        header.setStretchLastSection(False)
        for column, mode in (
                (0, QHeaderView.ResizeMode.Fixed),
                (1, QHeaderView.ResizeMode.ResizeToContents),
                (2, QHeaderView.ResizeMode.ResizeToContents),
                (3, QHeaderView.ResizeMode.ResizeToContents),
                (_TEXT_COL, QHeaderView.ResizeMode.Stretch),
                (_EXPORT_COL, QHeaderView.ResizeMode.Fixed),
                (_PLAY_COL, QHeaderView.ResizeMode.Fixed)):
            header.setSectionResizeMode(column, mode)
        self.setColumnWidth(0, 36)
        self.setColumnWidth(_EXPORT_COL, 46)
        self.setColumnWidth(_PLAY_COL, 38)
        header.setToolTip("时码与时间轴一致：有 fps 用帧号，否则 HH:MM:SS.CC")
        # 空态覆盖在视口上：不另占垂直空间，也不挡住表头
        self._empty = QLabel("导入素材后在这里整理台词", self.viewport())
        self._empty.setObjectName("clipScriptEmpty")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._empty.setVisible(True)
        theme.apply_style(self, SCRIPT_QSS)
        self.cellClicked.connect(self._on_cell_clicked)
        self.itemSelectionChanged.connect(self._on_selection_changed)

    # ---------------------------------------------------------------- 数据

    def model(self) -> ClipTimelineModel | None:
        return self._model

    def set_model(self, model: ClipTimelineModel | None) -> None:
        if self._editor is not None and model is not self._model:
            # 换素材/换模型时把未提交的编辑写回旧模型，别落到新模型的同号行
            self._commit_edit()
        self._model = model
        self.refresh()

    def refresh(self) -> None:
        """按模型重建行；编辑中直接返回（防输入框与光标被换掉）。"""
        if self._editor is not None:
            return
        segments: list[ClipSegment] = (
            list(self._model.segments) if self._model is not None else [])
        self._populating = True
        try:
            self.setRowCount(0)
            self.setRowCount(len(segments))
            for row, segment in enumerate(segments):
                self._fill_row(row, segment)
        finally:
            self._populating = False
        self._build_count += 1
        self._empty.setVisible(not segments)
        self._place_empty()
        self.sync_selection()

    def _fill_row(self, row: int, segment: ClipSegment) -> None:
        number = QTableWidgetItem(str(row + 1))
        number.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setItem(row, 0, number)
        values = (
            self._timecode(segment.start_ms),
            self._timecode(segment.end_ms),
            self._duration(segment.end_ms - segment.start_ms),
        )
        for column, text in zip((1, 2, 3), values):
            item = QTableWidgetItem(text)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled
                          | Qt.ItemFlag.ItemIsSelectable)
            self.setItem(row, column, item)
        text_item = QTableWidgetItem(segment.text)
        text_item.setToolTip(segment.text or "双击输入这一段的台词")
        self.setItem(row, _TEXT_COL, text_item)
        checkbox = QCheckBox()
        checkbox.setChecked(segment.export)
        checkbox.setToolTip("勾选后参与「导出勾选段」；Ctrl+E 有选中段时仍只导选中段")
        checkbox.setAccessibleName("导出第 %d 段" % (row + 1))
        checkbox.toggled.connect(
            lambda checked, index=row: self._on_export_toggled(index, checked))
        self.setCellWidget(row, _EXPORT_COL, checkbox)
        play = QToolButton()
        play.setObjectName("clipScriptPlay")
        play.setText("▶")
        play.setToolTip("试听本段：从入点播放到出点后自动暂停")
        play.setAccessibleName("试听第 %d 段" % (row + 1))
        play.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        play.clicked.connect(
            lambda _checked=False, index=row: self._on_play_clicked(index))
        self.setCellWidget(row, _PLAY_COL, play)

    # ---------------------------------------------------------------- 同步

    def sync_selection(self) -> None:
        """模型选中 → 表格当前行；滚动到可见。"""
        model = self._model
        self.blockSignals(True)
        try:
            if (model is None or model.selected is None
                    or not 0 <= model.selected < len(model.segments)
                    or model.selected >= self.rowCount()):
                self.clearSelection()
                return
            self.setCurrentCell(model.selected, 0)
            item = self.item(model.selected, 0)
            if item is not None:
                self.scrollToItem(
                    item, QAbstractItemView.ScrollHint.EnsureVisible)
        finally:
            self.blockSignals(False)

    def _on_selection_changed(self) -> None:
        if self._populating or self._model is None:
            return
        row = self.currentRow()
        if not 0 <= row < len(self._model.segments):
            return
        if self._model.selected == row:
            return
        self._model.selected = row
        self.selection_changed.emit()

    def _on_cell_clicked(self, row: int, _column: int) -> None:
        if self._model is None or not 0 <= row < len(self._model.segments):
            return
        if self._editor is not None:
            return  # 点另一格先由失焦提交处理，寻址下一轮再说
        self.seek_requested.emit(self._model.segments[row].start_ms)

    def _on_export_toggled(self, row: int, checked: bool) -> None:
        if self._populating or self._model is None:
            return
        if self._model.set_export(row, checked):
            self.export_toggled.emit()

    def _on_play_clicked(self, row: int) -> None:
        if self._model is None or not 0 <= row < len(self._model.segments):
            return
        segment = self._model.segments[row]
        self.play_requested.emit(segment.start_ms, segment.end_ms)

    # ---------------------------------------------------------------- 编辑

    def _begin_edit(self, row: int) -> None:
        if self._model is None or not 0 <= row < len(self._model.segments):
            return
        if self._editor is not None:
            if self._editor_row == row:
                self._editor.setFocus(Qt.FocusReason.OtherFocusReason)
                return
            self._commit_edit()
            if self._editor is not None:
                return
        segment = self._model.segments[row]
        self.setCurrentCell(row, _TEXT_COL)
        editor = QLineEdit(segment.text, self)
        editor.setObjectName("clipScriptEditor")
        editor.setAccessibleName("第 %d 段台词" % (row + 1))
        editor.setMaxLength(2000)
        editor.installEventFilter(self)
        editor.editingFinished.connect(self._commit_edit)
        self.setCellWidget(row, _TEXT_COL, editor)
        self._editor = editor
        self._editor_row = row
        editor.setFocus(Qt.FocusReason.MouseFocusReason)
        editor.selectAll()

    def _drop_editor(self) -> QLineEdit | None:
        editor, row = self._editor, self._editor_row
        if editor is None:
            return None
        self._editor = None
        self._editor_row = -1
        self.setCellWidget(row, _TEXT_COL, None)
        editor.hide()
        editor.deleteLater()
        return editor

    def _commit_edit(self) -> None:
        editor = self._editor
        if editor is None:
            return
        row = self._editor_row
        text = editor.text()
        self._drop_editor()
        model = self._model
        if model is None or not 0 <= row < len(model.segments):
            return
        if not model.set_text(row, text):
            # 去空白/未变化：把显示改回模型值，别在表里留一份"看起来改过"的文字
            item = self.item(row, _TEXT_COL)
            if item is not None:
                item.setText(model.segments[row].text)
                item.setToolTip(model.segments[row].text
                                or "双击输入这一段的台词")
            return
        item = self.item(row, _TEXT_COL)
        if item is not None:
            item.setText(model.segments[row].text)
            item.setToolTip(model.segments[row].text)
        self.text_committed.emit()

    def _cancel_edit(self) -> None:
        if self._editor is None:
            return
        self._drop_editor()
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def eventFilter(self, watched, event) -> bool:
        if watched is self._editor and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key.Key_Escape:
                self._cancel_edit()
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._commit_edit()
                self.setFocus(Qt.FocusReason.OtherFocusReason)
                return True
        return super().eventFilter(watched, event)

    # ---------------------------------------------------------------- 交互

    def mouseDoubleClickEvent(self, event) -> None:
        index = self.indexAt(event.position().toPoint())
        if index.isValid() and index.column() == _TEXT_COL:
            self._begin_edit(index.row())
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key in (Qt.Key.Key_F2, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self._editor is None and self.currentRow() >= 0:
                self._begin_edit(self.currentRow())
                event.accept()
                return
        elif key == Qt.Key.Key_Space:
            self.toggle_play_requested.emit()
            event.accept()
            return
        elif key == Qt.Key.Key_Escape:
            if self._editor is not None:
                self._cancel_edit()
                event.accept()
                return
            # 非编辑态不吞 Esc：交给页面/壳层的既有返回逻辑
        super().keyPressEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place_empty()

    def _place_empty(self) -> None:
        self._empty.setGeometry(self.viewport().rect())
