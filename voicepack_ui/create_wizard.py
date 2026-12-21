"""Compact, responsive second-layer project creation wizard."""

from __future__ import annotations

from voicepack_backend.ui_i18n import tr, localize_message

from pathlib import Path
from string import Template

from PySide6.QtCore import (
    Property, QEventLoop, QObject, QPropertyAnimation, QEasingCurve, QRectF,
    QRunnable, QSize, QThreadPool, Qt, Signal, Slot,
)
from PySide6.QtGui import QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup, QComboBox, QFileDialog, QFrame, QGraphicsBlurEffect,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QScrollArea,
    QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from voicepack_ui import theme
from voicepack_ui.controls import ActionButton, ScrollSafeComboBox
from voicepack_ui.motion import allow as wizard_motion_allow
from voicepack_backend.project_store import (
    ProjectDraft, ProjectError, ProjectStore, default_project_parent,
    validate_project_name, validate_xlsx,
)


# 输入框／按钮共用一个高度基准：正文行盒 + 上下内边距，同一页里的控件才能底部对齐。
CONTROL_HEIGHT = round(theme.font_size("body") * theme.LINE_HEIGHT["body"])   # 20
FIELD_HEIGHT = CONTROL_HEIGHT + theme.space("s") * 2         # 36：与按钮同高
CHOICE_COMPACT_HEIGHT = CONTROL_HEIGHT * 2 + theme.space("l")  # 56：两行选项按钮
# 字号/字重/圆角/间距全部取自 theme 令牌（P1-3）。QSS 里满是 {}，所以用 Template 的 $name。
WIZARD_STYLE = Template("""
QFrame#wizardPanel { background: #FFFFFF; border: 1px solid #ECE6DE; border-radius: ${card}px; }
QLabel#wizardEyebrow { color: #D47127; font-size: ${caption}px; font-weight: ${w_page}; }
QLabel#wizardTitle { color: #29251F; font-size: ${display}px; font-weight: ${w_page}; }
QLabel#wizardDescription, QLabel#wizardHint { color: #79726B; font-size: ${caption}px; }
QLabel#fieldLabel { color: #39342F; font-size: ${body}px; font-weight: ${w_section}; }
QLineEdit, QComboBox { background: #FFFFFF; color: #302B26; border: 1px solid #DED8D1;
    border-radius: ${control}px; padding: ${s}px ${m}px; min-height: ${ctl}px;
    font-size: ${body}px; }
QLineEdit:focus, QComboBox:focus { border: 1px solid #E77926; }
QLineEdit:read-only { background: #F8F6F2; color: #665F58; }
QComboBox#languageInput { padding: 0 34px 0 0; min-height: ${field}px; }
QComboBox#languageInput:hover { border-color: #C7B9AC; }
QComboBox#languageInput:focus { border-color: #E77926; }
QComboBox#languageInput:disabled { background: #F6F3EF; color: #A49A91; }
QComboBox#languageInput::drop-down { subcontrol-origin: padding; subcontrol-position: top right;
    width: 32px; border: 0; background: transparent; }
QComboBox#languageInput::down-arrow { image: url("__CHEVRON__"); width: 10px; height: 7px; }
QComboBox#languageInput QLineEdit { border: 0; border-radius: 0; background: transparent;
    padding: 0 0 0 ${m}px; min-height: 0; }
QComboBox#languageInput QLineEdit:focus { border: 0; }
QComboBox#languageInput QAbstractItemView { background: #FFFFFF; color: #302B26;
    border: 1px solid #DED8D1; border-radius: ${control}px;
    selection-background-color: #FFF1E4; selection-color: #302B26; }
QPushButton { min-height: ${ctl}px; border-radius: ${control}px; padding: ${s}px ${l}px;
    font-size: ${body}px; }
QPushButton#primary { background: #E77926; color: #FFFFFF; border: 1px solid #E77926; font-weight: ${w_page}; }
QPushButton#primary:hover { background: #D96C1C; }
QPushButton#primary:focus { border: 2px solid #9B4B11; }
QPushButton#primary:disabled { background: #F2C49F; border-color: #F2C49F; }
QPushButton#secondary { background: #FFFFFF; color: #514A43; border: 1px solid #DED8D1; }
QPushButton#secondary:hover, QPushButton#secondary:focus { border-color: #E77926; color: #C7651E; }
QPushButton#ghost { background: transparent; color: #776F67; border: 0; }
QPushButton#ghost:hover, QPushButton#ghost:focus { background: #F8F2EC; color: #B9601C; }
QPushButton#choiceTall, QPushButton#choiceCompact { text-align: left; background: #FCFBF9; color: #35302B;
    border: 1px solid #E5DED6; border-radius: ${row}px; padding: ${l}px ${xl}px;
    font-size: ${section}px; font-weight: ${w_section}; }
QPushButton#choiceTall { min-height: 145px; }
QPushButton#choiceCompact { min-height: ${compact}px; padding: ${s}px ${l}px; font-size: ${body}px; }
QPushButton#choiceTall:hover, QPushButton#choiceCompact:hover {
    border-color: #EAA36B; background: #FFFBF7; }
QPushButton#choiceTall:focus, QPushButton#choiceCompact:focus {
    border: 1px dashed #D47127; background: #FCFBF9; }
QPushButton#choiceTall:checked, QPushButton#choiceCompact:checked {
    border: 2px solid #E77926; background: #FFF8F0; }
QLabel#error { color: #B8402C; font-size: ${caption}px; }
QScrollArea { border: 0; background: transparent; }
QScrollArea > QWidget > QWidget { background: transparent; }
""").substitute(s=theme.space("s"), m=theme.space("m"), l=theme.space("l"),
                xl=theme.space("xl"), card=theme.radius("card"),
                control=theme.radius("control"), row=theme.radius("row"),
                caption=theme.font_size("caption"), body=theme.font_size("body"),
                section=theme.font_size("section"), display=theme.font_size("display"),
                w_section=theme.font_weight("section"), w_page=theme.font_weight("page"),
                ctl=CONTROL_HEIGHT, field=FIELD_HEIGHT, compact=CHOICE_COMPACT_HEIGHT)

BASE_STEPS = ("类别", "项目名称", "制作语种", "说话人")


class _CreateSignals(QObject):
    """Bridge a pool job's result back onto the GUI thread (queued connection)."""

    completed = Signal(object, str)


class _CreateProject(QRunnable):
    """Create the project folder off the GUI thread.

    `create_project` copies workbooks, fsyncs descriptors and renames staging
    directories: on a network/slow disk that is real blocking IO. The job only
    touches the store, never widgets; `_CreateSignals.completed` carries the
    result back through the wizard's event loop.
    """

    def __init__(self, store: ProjectStore, draft: ProjectDraft, signals: _CreateSignals) -> None:
        super().__init__()
        self.store, self.draft, self.signals = store, draft, signals

    def run(self) -> None:
        try:
            path, error = self.store.create_project(self.draft), ""
        except Exception as exc:   # noqa: BLE001 - surfaced verbatim in the wizard
            path, error = None, str(exc)
        try:
            self.signals.completed.emit(path, error)
        except RuntimeError:
            # The host wizard (and its bridge) was destroyed while the job ran;
            # the project was still created, nothing is left to notify.
            pass


class ProgressIndicator(QWidget):
    """Paints a moving current-step marker without rebuilding focusable widgets."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.steps: tuple[str, ...] = tuple(tr(step) for step in BASE_STEPS)
        self._position = 0.0
        self.setFixedHeight(46)

    def get_position(self) -> float:
        return self._position

    def set_position(self, value: float) -> None:
        self._position = value
        self.update()

    position = Property(float, get_position, set_position)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        count = len(self.steps)
        if not count:
            return
        gap = 10.0
        width = (self.width() - gap * (count - 1)) / count
        font = painter.font()
        # 9pt = 12px（96dpi），即 caption 档位；用令牌换算而不是再写一个中间字号。
        font.setPointSizeF(theme.font_size("caption") * 72 / 96)
        painter.setFont(font)
        for index, name in enumerate(self.steps):
            x = index * (width + gap)
            painter.setPen(theme.qcolor("#8E857C") if index > self._position else theme.qcolor("#B76527"))
            painter.drawText(QRectF(x, 0, width, 27), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, name)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.qcolor("#EDE8E2"))
            painter.drawRoundedRect(QRectF(x, 34, width, 5), 2.5, 2.5)
            if index < int(self._position):
                painter.setBrush(theme.qcolor("#E5A46E"))
                painter.drawRoundedRect(QRectF(x, 34, width, 5), 2.5, 2.5)
        marker_x = self._position * (width + gap)
        painter.setBrush(theme.qcolor("#E77926"))
        painter.drawRoundedRect(QRectF(marker_x, 34, width, 5), 2.5, 2.5)
        painter.end()


class CurrentPageStack(QStackedWidget):
    """Report only the visible step's preferred size to the panel layout."""

    def sizeHint(self) -> QSize:  # noqa: N802
        page = self.currentWidget()
        return page.sizeHint() if page is not None else super().sizeHint()

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        page = self.currentWidget()
        return page.minimumSizeHint() if page is not None else super().minimumSizeHint()


class CreationWizard(QWidget):
    created = Signal(str)
    dismissed = Signal()
    STEP_HEIGHTS = (550, 525, 430, 570, 580)

    def __init__(self, backdrop: QPixmap, store: ProjectStore, parent: QWidget,
                 animate: bool = True) -> None:
        super().__init__(parent)
        self.store = store
        self.category: str | None = None
        self.step_index = 0
        self._dirty = False
        self._busy = False
        self.animations_enabled = animate
        self._progress_animation: QPropertyAnimation | None = None
        self._last_step_index = 0
        self._step_focus: QWidget | None = None
        self.speaker_rows: list[tuple[QWidget, QLineEdit]] = []
        chevron = (Path(__file__).parent / "assets" / "chevron_down.svg").as_posix()
        theme.apply_style(self, WIZARD_STYLE.replace("__CHEVRON__", chevron))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self.backdrop = QLabel(self)
        self.backdrop.setPixmap(backdrop)
        self.backdrop.setScaledContents(True)
        blur = QGraphicsBlurEffect(self.backdrop)
        blur.setBlurRadius(12)
        self.backdrop.setGraphicsEffect(blur)
        self.scrim = QFrame(self)
        theme.apply_style(self.scrim, "background: rgba(34, 27, 21, 95); border: 0;")

        self.panel = QFrame(self)
        self.panel.setObjectName("wizardPanel")
        outer = QVBoxLayout(self.panel)
        outer.setContentsMargins(theme.space("xxl"), theme.space("xl"),
                                 theme.space("xxl"), theme.space("xl"))
        outer.setSpacing(0)

        top = QHBoxLayout()
        top.addWidget(self._label(tr('创建项目'), "wizardEyebrow"))
        top.addStretch()
        close_button = self._button(tr('关闭  ×'), "ghost")
        self.close_button = close_button
        close_button.setAccessibleName(tr('关闭创建向导'))
        close_button.clicked.connect(self.request_close)
        top.addWidget(close_button)
        outer.addLayout(top)
        outer.addSpacing(theme.space("s"))

        self.step_title = self._label("", "wizardTitle")
        self.step_description = self._label("", "wizardDescription")
        outer.addWidget(self.step_title)
        outer.addSpacing(theme.space("xs"))
        outer.addWidget(self.step_description)
        outer.addSpacing(theme.space("l"))

        self.progress = ProgressIndicator(self.panel)
        outer.addWidget(self.progress)
        outer.addSpacing(theme.space("l"))

        self.pages = CurrentPageStack(self.panel)
        for page in self._build_pages():
            self.pages.addWidget(page)
        self.pages.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        outer.addWidget(self.pages, 1)

        self.error_label = self._label("", "error")
        self.error_label.setFixedHeight(CONTROL_HEIGHT)
        outer.addWidget(self.error_label)
        outer.addSpacing(theme.space("s"))

        footer = QHBoxLayout()
        self.back_button = self._button(tr('上一步'), "secondary")
        self.back_button.clicked.connect(self._go_back)
        footer.addWidget(self.back_button)
        footer.addStretch()
        self.next_button = self._button(tr('下一步'), "primary")
        self.next_button.clicked.connect(self._go_next)
        footer.addWidget(self.next_button)
        outer.addLayout(footer)

        escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        escape.activated.connect(self.request_close)
        # Completion arrives from the pool thread; queued delivery guarantees the
        # widgets are only touched on the GUI thread. `_CreateSignals` is
        # parentless on purpose: a job may outlive this wizard (host destroyed).
        self._signals = _CreateSignals()
        self._signals.completed.connect(self._completed, Qt.ConnectionType.QueuedConnection)
        self._update_step()

    def _build_pages(self) -> tuple[QWidget, ...]:
        """The tools workflow reuses this shell without constructing GSV steps."""
        return (self._category_page(), self._name_page(), self._language_page(),
                self._speakers_page(), self._lyrics_page())

    def _step_descriptions(self) -> tuple[str, ...]:
        return (tr('选择项目类别，开始创建语音包项目。'), tr('填写项目身份与存储位置。'),
                tr('设置项目的初始制作语种。'), tr('为项目添加需要制作的说话人。'),
                tr('选择陆战台词表的准备方式。'))

    def _focus_widgets(self) -> tuple[QWidget, ...]:
        return (self.land_button if self.category == "land" else self.air_button,
                self.name_input, self.language_input,
                self.speaker_rows[0][1] if self.speaker_rows else self.next_button,
                self.file_button)

    @staticmethod
    def _label(text: str, name: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName(name)
        label.setWordWrap(True)
        return label

    @staticmethod
    def _button(text: str, name: str) -> ActionButton:
        button = ActionButton(text)
        button.setObjectName(name)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def _page(self, hint: str) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget(self.panel)
        layout = QVBoxLayout(page)
        # 1px 左右留白是给焦点描边用的，不是排版间距，保持字面量。
        layout.setContentsMargins(1, 0, 1, 0)
        layout.setSpacing(theme.space("s"))
        layout.addWidget(self._label(hint, "wizardHint"))
        layout.addSpacing(theme.space("xs"))
        return page, layout

    def _category_page(self) -> QWidget:
        page, layout = self._page(tr('先选择语音包类别。类别决定后续步骤和台词来源。'))
        choices = QHBoxLayout()
        choices.setSpacing(theme.space("l"))
        self.air_button = self._button(tr('空战\n\n使用内置中、日、英台词，可编辑和保存'), "choiceTall")
        self.land_button = self._button(tr('陆战\n\n可导入台词表，或稍后再导入'), "choiceTall")
        self.air_button.setCheckable(True)
        self.land_button.setCheckable(True)
        group = QButtonGroup(self)
        group.setExclusive(True)
        group.addButton(self.air_button)
        group.addButton(self.land_button)
        self.category_group = group
        self.air_button.clicked.connect(lambda: self._set_category("air"))
        self.land_button.clicked.connect(lambda: self._set_category("land"))
        choices.addWidget(self.air_button, 1)
        choices.addWidget(self.land_button, 1)
        layout.addStretch()
        layout.addLayout(choices)
        layout.addStretch()
        return page

    def _name_page(self) -> QWidget:
        page, layout = self._page(tr('为项目命名，并选择保存项目文件夹的位置。'))
        layout.addWidget(self._label(tr('项目名称'), "fieldLabel"))
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText(tr('例如：我的语音包'))
        self.name_input.setMaxLength(100)
        self.name_input.textEdited.connect(self._mark_dirty)
        self.name_input.returnPressed.connect(self._go_next)
        layout.addWidget(self.name_input)
        layout.addSpacing(theme.space("s"))
        layout.addWidget(self._label(tr('保存位置'), "fieldLabel"))
        browse_row = QHBoxLayout()
        # Freeze only this wizard's initial default. Later preference saves must
        # not replace a partially completed wizard or its single-project choice.
        default_error = ""
        try:
            initial_parent = str(default_project_parent(self.store.settings_store))
        except (OSError, ValueError) as exc:
            initial_parent = ""
            default_error = tr('无法读取默认项目保存位置：{value0} 请在设置中修正，或为本项目选择文件夹。', value0=exc)
        self.parent_input = QLineEdit(initial_parent)
        self.parent_input.setReadOnly(True)
        self.parent_input.setAccessibleName(tr('项目保存位置'))
        browse_row.addWidget(self.parent_input, 1)
        browse = self._button(tr('选择文件夹'), "secondary")
        browse.clicked.connect(self._choose_parent)
        browse_row.addWidget(browse)
        layout.addLayout(browse_row)
        self.default_location_error = self._label(default_error, "error")
        self.default_location_error.setVisible(bool(default_error))
        layout.addWidget(self.default_location_error)
        self.path_preview = self._label("", "wizardHint")
        layout.addWidget(self.path_preview)
        layout.addStretch()
        self.name_input.textChanged.connect(self._update_path_preview)
        self._update_path_preview()
        return page

    def _language_page(self) -> QWidget:
        page, layout = self._page(tr('选择初始制作语种。空战可在制作页切换中、日、英台词，参考语种独立设置。'))
        layout.addWidget(self._label(tr('制作语种'), "fieldLabel"))
        self.language_input = ScrollSafeComboBox()
        self.language_input.setMinimumHeight(42)
        self.language_input.setEditable(True)
        self.language_input.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.language_input.setObjectName("languageInput")
        self.language_input.addItems(("zh", "en", "jp"))
        self.language_input.setCurrentIndex(-1)
        self.language_input.lineEdit().setPlaceholderText(tr('选择常用语种，或输入自定义语种'))
        self.language_input.currentTextChanged.connect(self._mark_dirty)
        self.language_input.lineEdit().returnPressed.connect(self._go_next)
        layout.addWidget(self.language_input)
        layout.addWidget(self._label(tr('zh 中文    ·    en 英语    ·    jp 日语'), "wizardHint"))
        layout.addStretch()
        return page

    def _speakers_page(self) -> QWidget:
        page, layout = self._page(tr('至少填写一位说话人；不同说话人将拥有独立的数据集和模型目录。'))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        self.speakers_layout = QVBoxLayout(content)
        self.speakers_layout.setContentsMargins(0, 0, theme.space("s"), 0)
        self.speakers_layout.setSpacing(theme.space("s"))
        self.speakers_layout.addStretch()
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        add_button = self._button(tr('＋ 添加说话人'), "secondary")
        add_button.clicked.connect(lambda: self._add_speaker(mark_dirty=True))
        layout.addWidget(add_button, 0, Qt.AlignmentFlag.AlignLeft)
        self._add_speaker(mark_dirty=False)
        return page

    def _lyrics_page(self) -> QWidget:
        page, layout = self._page(tr('可导入陆战版 Vocalis 适配台词表。项目会保留原表，按槽位读取台词。'))
        scroll = QScrollArea(page)
        self.lyrics_scroll = scroll
        scroll.setWidgetResizable(True)
        scroll_content = QWidget()
        choices = QVBoxLayout(scroll_content)
        choices.setContentsMargins(0, 0, theme.space("s"), 0)
        choices.setSpacing(theme.space("s"))
        self.file_button = self._button(tr('选择已有台词表\n导入 Vocalis 适配台词表（.xlsx），兼容旧表'), "choiceCompact")
        self.later_button = self._button(tr('尚未制作台词\n项目中会保存空白的 Vocalis 适配台词表，填写后可再导入。'), "choiceCompact")
        self.file_button.setCheckable(True)
        self.later_button.setCheckable(True)
        group = QButtonGroup(self)
        group.setExclusive(True)
        group.addButton(self.file_button)
        group.addButton(self.later_button)
        self.lyrics_group = group
        self.file_button.clicked.connect(self._lyrics_choice_changed)
        self.later_button.clicked.connect(self._lyrics_choice_changed)
        choices.addWidget(self.file_button)
        file_row = QHBoxLayout()
        self.lyrics_filename = self._label(tr('尚未选择文件'), "wizardHint")
        file_row.addWidget(self.lyrics_filename, 1)
        self.choose_lyrics_button = self._button(tr('浏览 .xlsx'), "secondary")
        self.choose_lyrics_button.clicked.connect(self._choose_lyrics)
        file_row.addWidget(self.choose_lyrics_button)
        choices.addLayout(file_row)
        choices.addWidget(self.later_button)
        choices.addStretch()
        scroll.setWidget(scroll_content)
        layout.addWidget(scroll, 1)
        self.lyrics_source: Path | None = None
        self._lyrics_choice_changed(mark_dirty=False)
        return page

    def _add_speaker(self, *, mark_dirty: bool) -> None:
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(theme.space("s"))
        entry = QLineEdit()
        entry.setPlaceholderText(tr('说话人 {value0} 的名称', value0=len(self.speaker_rows) + 1))
        entry.setAccessibleName(tr('说话人名称'))
        entry.textEdited.connect(self._mark_dirty)
        entry.returnPressed.connect(self._go_next)
        line.addWidget(entry, 1)
        remove = self._button(tr('移除'), "ghost")
        remove.clicked.connect(lambda: self._remove_speaker(row))
        line.addWidget(remove)
        self.speakers_layout.insertWidget(self.speakers_layout.count() - 1, row)
        self.speaker_rows.append((row, entry))
        if mark_dirty:
            self._mark_dirty()
            entry.setFocus(Qt.FocusReason.OtherFocusReason)

    def _remove_speaker(self, row: QWidget) -> None:
        self.speaker_rows = [pair for pair in self.speaker_rows if pair[0] is not row]
        row.setVisible(False)   # 先隐藏：可见控件置空父级会闪成顶层小窗
        row.setParent(None)
        row.deleteLater()
        self._mark_dirty()

    def _set_category(self, category: str) -> None:
        self.category = category
        self._mark_dirty()
        self._update_step()

    def _choose_parent(self) -> None:
        current_text = self.parent_input.text()
        current = Path(current_text) if current_text else None
        start = (current if current.is_dir() else current.parent) if current is not None else ""
        selected = QFileDialog.getExistingDirectory(self, tr('选择项目保存位置'), str(start))
        if selected:
            self.parent_input.setText(selected)
            self.default_location_error.clear()
            self.default_location_error.hide()
            self._update_path_preview()
            self._mark_dirty()

    def _update_path_preview(self) -> None:
        name = self.name_input.text().strip() if hasattr(self, "name_input") else ""
        if not self.parent_input.text():
            self.path_preview.setText(tr('请选择项目保存父目录。'))
            return
        self.path_preview.setText(tr('将创建：{value0}', value0=Path(self.parent_input.text()) / (name or '项目名称')))

    def _choose_lyrics(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(self, tr('选择已填写的台词表'), "", tr('Excel 工作簿 (*.xlsx)'))
        if selected:
            self.lyrics_source = Path(selected)
            self.lyrics_filename.setText(self.lyrics_source.name)
            self.lyrics_filename.setToolTip(str(self.lyrics_source))
            self.file_button.setChecked(True)
            self._lyrics_choice_changed()

    def _lyrics_choice_changed(self, mark_dirty: bool = True) -> None:
        self.choose_lyrics_button.setEnabled(self.file_button.isChecked())
        self.lyrics_filename.setEnabled(self.file_button.isChecked())
        if mark_dirty:
            self._mark_dirty()

    def _mark_dirty(self, *_args) -> None:
        self._dirty = True
        self.error_label.clear()

    def _steps(self) -> tuple[str, ...]:
        return tuple(tr(step) for step in BASE_STEPS) + ((tr('台词导入'),) if self.category == "land" else ())

    def _update_step(self) -> None:
        steps = self._steps()
        self.step_index = min(self.step_index, len(steps) - 1)
        changed_page = self.step_index != self._last_step_index
        self.pages.setCurrentIndex(self.step_index)
        self.pages.updateGeometry()
        self.step_title.setText(steps[self.step_index])
        descriptions = self._step_descriptions()
        self.step_description.setText(tr('步骤 {value0} / {value1} · {value2}', value0=self.step_index + 1, value1=len(steps), value2=descriptions[self.step_index]))
        if self._progress_animation:
            self._progress_animation.stop()
        self.progress.steps = steps
        self.progress.setAccessibleName(tr('步骤 {value0} / {value1}：{value2}', value0=self.step_index + 1, value1=len(steps), value2=steps[self.step_index]))
        if self.animations_enabled and changed_page and wizard_motion_allow("page"):
            animation = QPropertyAnimation(self.progress, b"position", self)
            animation.setDuration(theme.MOTION["page"])
            animation.setStartValue(self.progress.position)
            animation.setEndValue(float(self.step_index))
            # 屏上横向位移用 InOutCubic（起止两端都减速）；入场/出场保持 Out*。
            animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
            self._progress_animation = animation
            animation.start()
        else:
            self.progress.position = float(self.step_index)
        self._last_step_index = self.step_index
        self.back_button.setEnabled(self.step_index > 0)
        self.next_button.setText(tr('创建项目') if self.step_index == len(steps) - 1 else tr('下一步'))
        self.next_button.setEnabled(self.step_index != 0 or self.category is not None)
        self.error_label.clear()
        if self.step_index == 4:
            self.lyrics_scroll.verticalScrollBar().setValue(0)
        self._position_panel()
        focus = self._focus_widgets()[self.step_index]
        self._step_focus = focus
        if self.isVisible():
            focus.setFocus(Qt.FocusReason.OtherFocusReason)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt naming convention
        super().showEvent(event)
        if self._step_focus is not None:
            self._step_focus.setFocus(Qt.FocusReason.OtherFocusReason)

    def stop_animations(self) -> None:
        if self._progress_animation is not None:
            self._progress_animation.stop()

    def _validate_step(self) -> None:
        if self.step_index == 0 and self.category is None:
            raise ProjectError(tr('请选择空战或陆战类别。'))
        if self.step_index == 1:
            if not self.parent_input.text() or not Path(self.parent_input.text()).is_absolute():
                raise ProjectError(tr('请选择完整的项目保存路径。'))
            validate_project_name(self.name_input.text(), Path(self.parent_input.text()))
        if self.step_index == 2 and not self.language_input.currentText().strip():
            raise ProjectError(tr('请选择或填写制作语种。'))
        if self.step_index == 3:
            names = [entry.text().strip() for _, entry in self.speaker_rows]
            if not names or any(not name for name in names):
                raise ProjectError(tr('请至少填写一位说话人，且名称不能为空。'))
            if len({name.casefold() for name in names}) != len(names):
                raise ProjectError(tr('说话人名称不能重复。'))
        if self.step_index == 4:
            if self.file_button.isChecked():
                if self.lyrics_source is None:
                    raise ProjectError(tr('请选择已填写的 .xlsx 台词表。'))
                validate_xlsx(self.lyrics_source)
            elif not self.later_button.isChecked():
                raise ProjectError(tr('请选择导入台词表或稍后导入。'))

    def _collect_draft(self) -> ProjectDraft:
        return ProjectDraft(
            category=self.category, name=self.name_input.text(),
            parent_dir=Path(self.parent_input.text()),
            language=self.language_input.currentText(),
            speakers=[entry.text() for _, entry in self.speaker_rows],
            lyrics_mode=("file" if self.file_button.isChecked() else "later") if self.category == "land" else None,
            lyrics_source=self.lyrics_source,
        )

    def _go_next(self) -> None:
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
        # Final step: creation (workbook copy + fsync + rename) runs on the pool,
        # never on the GUI thread. The button stays disabled until completion.
        self._busy = True
        self.error_label.clear()
        self._set_editable(False)
        self.next_button.setText(tr('正在创建…'))
        QThreadPool.globalInstance().start(
            _CreateProject(self.store, self._collect_draft(), self._signals))
        self._wait_for_completion()

    def _wait_for_completion(self) -> None:
        """Keep the GUI event loop turning until the pool job reports back.

        The disk work (workbook copy, fsync, staging rename) never runs on the
        GUI thread; this nested loop keeps painting, timers and the FPS badge
        alive while the result is pending. `_busy` blocks a second submit and
        `confirm_close()` vetoes closing, so no re-entrant action can start a
        duplicate creation. Long network drives stay responsive rather than
        freezing the whole window.
        """
        if not self._busy:
            return
        loop = QEventLoop()
        try:
            # Connected before `exec`: the queued `_completed` slot runs first
            # (it was connected in __init__), then quits the loop.
            self._signals.completed.connect(loop.quit, Qt.ConnectionType.QueuedConnection)
            if self._busy:
                loop.exec()
        finally:
            try:
                self._signals.completed.disconnect(loop.quit)
            except (RuntimeError, TypeError):
                # Host/wizard already gone (deleteLater ran inside the loop).
                pass

    def _set_editable(self, enabled: bool) -> None:
        """Busy state: fields, navigation and close are frozen in one place."""
        self.pages.setEnabled(enabled)
        self.back_button.setEnabled(enabled and self.step_index > 0)
        self.next_button.setEnabled(enabled)
        self.close_button.setEnabled(enabled)

    @Slot(object, str)
    def _completed(self, path, error) -> None:
        self._busy = False
        self._set_editable(True)
        self.next_button.setText(tr('创建项目'))
        if error:
            # Keep every entered value: the user can retry the same draft.
            self.error_label.setText(localize_message(error))
            return
        self._dirty = False
        self.error_label.clear()
        self.created.emit(str(path))

    def _go_back(self) -> None:
        if self.step_index > 0:
            self.step_index -= 1
            self._update_step()

    def confirm_close(self) -> bool:
        # A running creation owns the draft; veto until the job reports back.
        if self._busy:
            return False
        if not self._dirty:
            return True
        return QMessageBox.question(
            self, tr('放弃创建项目？'), tr('当前填写的内容尚未保存，确定放弃吗？'),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def request_close(self) -> None:
        if self.confirm_close():
            self.dismissed.emit()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming convention
        super().resizeEvent(event)
        self.backdrop.setGeometry(self.rect())
        self.scrim.setGeometry(self.rect())
        self._position_panel()
        self.backdrop.lower()
        self.scrim.raise_()
        self.panel.raise_()

    def _position_panel(self) -> None:
        if self.width() <= 0 or self.height() <= 0:
            return
        width = min(760, max(1, self.width() - 36))
        height = min(self.STEP_HEIGHTS[self.step_index], max(1, self.height() - 28))
        self.panel.setGeometry((self.width() - width) // 2,
                               (self.height() - height) // 2, width, height)
