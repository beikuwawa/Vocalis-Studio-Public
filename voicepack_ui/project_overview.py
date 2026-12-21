"""Read-only phase-two project overview with land-workbook import."""

from __future__ import annotations

from voicepack_backend.ui_i18n import tr, localize_message

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QHBoxLayout, QLabel, QMessageBox,
    QScrollArea, QVBoxLayout, QWidget,
)

from voicepack_ui.controls import ActionButton
from voicepack_ui.project_store import ProjectError, ProjectStore, canonical_language


OVERVIEW_STYLE = """
QWidget#overview { background: #FAF9F6; }
QWidget#overviewContent { background: #FAF9F6; }
QLabel#eyebrow { color: #C76A24; font-size: 12px; font-weight: 700; }
QLabel#title { color: #29251F; font-size: 28px; font-weight: 700; }
QLabel#subtitle { color: #7F776F; font-size: 13px; }
QFrame#detailCard { background: #FFFFFF; border: 1px solid #EBE6E0; border-radius: 14px; }
QLabel#sectionTitle { color: #332E29; font-size: 17px; font-weight: 700; }
QLabel#detailLabel { color: #8B8177; font-size: 12px; }
QLabel#detailValue { color: #3E3832; font-size: 14px; }
QLabel#statusValue { color: #A75619; font-size: 14px; font-weight: 600; }
QPushButton#back { background: #FFFFFF; color: #574F47; border: 1px solid #DED8D0;
    border-radius: 9px; padding: 9px 15px; font-size: 13px; }
QPushButton#back:hover, QPushButton#back:focus { border-color: #E77926; color: #C7651E; }
QPushButton#import { background: #E77926; color: #FFFFFF; border: 1px solid #E77926;
    border-radius: 9px; padding: 10px 17px; font-size: 13px; font-weight: 700; }
QPushButton#import:hover, QPushButton#import:focus { background: #D96C1C; }
QPushButton#import:focus { border: 2px solid #9B4B11; }
QScrollArea { border: 0; background: transparent; }
"""


class ProjectOverview(QWidget):
    back_requested = Signal()
    updated = Signal()

    def __init__(self, store: ProjectStore, parent: QWidget | None = None,
                 show_back: bool = True) -> None:
        super().__init__(parent)
        self.store = store
        self.project_dir: Path | None = None
        self.config: dict | None = None
        self.setObjectName("overview")
        self.setStyleSheet(OVERVIEW_STYLE)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        viewport_palette = scroll.viewport().palette()
        viewport_palette.setColor(QPalette.ColorRole.Window, QColor("#FAF9F6"))
        scroll.viewport().setPalette(viewport_palette)
        scroll.viewport().setAutoFillBackground(True)
        content = QWidget()
        content.setObjectName("overviewContent")
        content.setMaximumWidth(1200)
        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        body = QVBoxLayout(content)
        body.setContentsMargins(45, 31, 45, 14)
        body.setSpacing(19)

        header = QHBoxLayout()
        heading = QVBoxLayout()
        heading.setSpacing(5)
        heading.addWidget(self._label(tr('项目概览'), "eyebrow"))
        self.title = self._label("", "title")
        heading.addWidget(self.title)
        self.subtitle = self._label("", "subtitle")
        heading.addWidget(self.subtitle)
        header.addLayout(heading, 1)
        if show_back:
            back = ActionButton(tr('← 返回首页'))
            back.setObjectName("back")
            back.setCursor(Qt.CursorShape.PointingHandCursor)
            back.clicked.connect(self.back_requested)
            header.addWidget(back, 0, Qt.AlignmentFlag.AlignTop)
        body.addLayout(header)

        facts = self._card(tr('基本信息'))
        facts_layout = facts.layout()
        self.category_value = self._detail(facts_layout, tr('类别'))
        self.language_value = self._detail(facts_layout, tr('制作语种'))
        self.created_value = self._detail(facts_layout, tr('创建时间'))
        self.path_value = self._detail(facts_layout, tr('项目位置'))
        body.addWidget(facts)

        speakers = self._card(tr('说话人'))
        self.speakers_layout = speakers.layout()
        body.addWidget(speakers)

        lyrics = self._card(tr('台词表'))
        lyrics_layout = lyrics.layout()
        self.lyrics_value = self._label("", "statusValue")
        lyrics_layout.addWidget(self.lyrics_value)
        self.lyrics_detail = self._label("", "detailValue")
        lyrics_layout.addWidget(self.lyrics_detail)
        self.import_button = ActionButton(tr('导入 .xlsx 台词表'))
        self.import_button.setObjectName("import")
        self.import_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.import_button.clicked.connect(self._import_lyrics)
        lyrics_layout.addWidget(self.import_button, 0, Qt.AlignmentFlag.AlignLeft)
        body.addWidget(lyrics)
        body.addStretch()

    @staticmethod
    def _label(text: str, name: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName(name)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return label

    def _card(self, title: str) -> QFrame:
        card = QFrame(self)
        card.setObjectName("detailCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(22, 19, 22, 20)
        layout.setSpacing(10)
        layout.addWidget(self._label(title, "sectionTitle"))
        return card

    def _detail(self, layout: QVBoxLayout, title: str) -> QLabel:
        row = QHBoxLayout()
        label = self._label(title, "detailLabel")
        label.setFixedWidth(96)
        row.addWidget(label, 0, Qt.AlignmentFlag.AlignTop)
        value = self._label("", "detailValue")
        row.addWidget(value, 1)
        layout.addLayout(row)
        return value

    def set_project(self, project_dir: Path, config: dict) -> None:
        self.project_dir = Path(project_dir)
        self.config = config
        self.title.setText(config["name"])
        self.subtitle.setText(tr('项目资料与台词表状态'))
        self.category_value.setText(tr('空战') if config["category"] == "air" else tr('陆战'))
        self.language_value.setText(canonical_language(config["language"]))
        created_at = config.get("created_at", "")
        try:
            shown_time = datetime.fromisoformat(created_at).astimezone().strftime("%Y-%m-%d %H:%M")
        except (TypeError, ValueError):
            shown_time = created_at or tr('未记录')
        self.created_value.setText(shown_time)
        self.path_value.setText(str(self.project_dir))

        while self.speakers_layout.count() > 1:
            item = self.speakers_layout.takeAt(1)
            old_widget = item.widget()
            if old_widget:
                old_widget.setParent(None)
                old_widget.deleteLater()
        for index, speaker in enumerate(config["speakers"], start=1):
            self.speakers_layout.addWidget(self._label(f"{index}. {speaker['name']}", "detailValue"))

        lyrics = config["lyrics"]
        if config["category"] == "air":
            self.lyrics_value.setText(tr('内置中、日、英台词可用'))
            self.lyrics_detail.setText(tr('可在制作页切换语种、编辑台词及保存可复用台词表。'))
            self.import_button.hide()
        elif lyrics.get("status") == "pending_import":
            self.lyrics_value.setText(tr('尚未导入台词表'))
            self.lyrics_detail.setText(tr('项目中已保存空白的 Vocalis 适配台词表，也可以在制作页打开兼容的 .xlsx 台词表。'))
            self.import_button.show()
        else:
            self.lyrics_value.setText(tr('原始台词表已保存'))
            self.lyrics_detail.setText(tr('原文件：{value0}。可在制作页按当前规范读取和编辑。', value0=lyrics.get('original_filename', tr('未知'))))
            self.import_button.hide()

    def _import_lyrics(self) -> None:
        if self.project_dir is None:
            return
        selected, _ = QFileDialog.getOpenFileName(self, tr('补导入陆战台词表'), "", tr('Excel 工作簿 (*.xlsx)'))
        if not selected:
            return
        try:
            config = self.store.import_lyrics(self.project_dir, Path(selected))
        except ProjectError as exc:
            QMessageBox.warning(self, tr('导入失败'), localize_message(str(exc)))
            return
        self.set_project(self.project_dir, config)
        self.updated.emit()
        QMessageBox.information(self, tr('已保存台词表'), tr('原始 .xlsx 已复制到项目目录，可在制作页按当前规范读取。'))
