"""Shared recent-project card; project operations remain owned by the host."""
from __future__ import annotations

from voicepack_backend.ui_i18n import tr, localize_message

from PySide6.QtCore import QEvent, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLabel, QMessageBox, QToolButton, QVBoxLayout, QWidget

from .controls import ActionButton
from .project_store import ProjectError, RecentProject, canonical_language


CARD_STYLE = """
QPushButton#projectCard { background:#FFFFFF; color:#332E28; border:1px solid #E8E3DC;
    border-radius:12px; text-align:left; min-height:102px; padding:0; }
QPushButton#projectCard[compact="true"] { min-height:96px; }
QPushButton#projectCard:hover { background:#FFFCF9; border-color:#D9C2AB; }
QPushButton#projectCard:focus { background:#FFFCF9; border:1px solid #D87932; }
QPushButton#projectCard:pressed { background:#FFF1E5; border-color:#DA813F; }
QPushButton#projectCard[cardState="error"] { border-color:#E0BCAC; }
QPushButton#projectCard:disabled { background:#F7F5F2; color:#9B958E; }
QLabel#projectCardName { color:#302B26; font-size:15px; font-weight:600; background:transparent; }
QLabel#projectCardMeta, QLabel#projectCardOpened { color:#81786E; font-size:12px; background:transparent; }
QLabel#projectCardCompletion { color:#A86A37; font-size:12px; background:transparent; }
QToolButton#projectCardAction { color:#82766C; background:transparent; border:0;
    border-radius:7px; font-size:15px; padding:0; }
QToolButton#projectCardAction:hover, QToolButton#projectCardAction:focus {
    color:#A85B25; background:#FFF0E4; }
QToolButton#projectCardAction[danger="true"]:hover,
QToolButton#projectCardAction[danger="true"]:focus { color:#A74030; background:#FFF0EB; }
"""


class _CardAction(QToolButton):
    def mouseDoubleClickEvent(self, event):  # noqa: N802 - Qt API
        # The first click is the only action; never bubble into project opening.
        event.accept()


def _directory_icon():
    pixmap = QPixmap(18, 18)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor("#82766C"), 1.2, Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    path = QPainterPath()
    path.moveTo(2.5, 14.5)
    path.lineTo(2.5, 4.2)
    path.lineTo(7.3, 4.2)
    path.lineTo(9.1, 6.2)
    path.lineTo(15.5, 6.2)
    path.lineTo(15.5, 14.5)
    path.closeSubpath()
    painter.drawPath(path)
    painter.end()
    return QIcon(pixmap)


def relocate_recent_project(parent, store, entry):
    """Reuse the ID-checked relocation flow without opening a model workspace."""
    from voicepack_backend.project_paths import project_root_from_descriptor
    filename, _ = QFileDialog.getOpenFileName(parent, tr('重新定位项目描述'), str(entry.path.parent),
                                               tr('项目描述 (project.json)'))
    if not filename:
        return None
    expected = entry.config.get("project_id")
    if not expected:
        QMessageBox.warning(parent, tr('无法核对旧项目身份'),
            tr('旧最近记录没有项目 ID。请选择“打开已有项目”核对所选目录，不会自动合并。'))
        return None
    try:
        root = project_root_from_descriptor(filename)
        store.relocated(entry.path, root, expected)
        return root
    except (ProjectError, ValueError) as exc:
        QMessageBox.warning(parent, tr('重新定位失败'), localize_message(str(exc)))
        return None


class ProjectCard(ActionButton):
    """One open target, with independent hover/focus directory/removal actions.

    Completion is deliberately unknown until a filesystem monitor supplies a
    snapshot. Task history or the existence of generated audio is not progress.
    """
    remove_requested = Signal(object)
    open_directory_requested = Signal(object)

    def __init__(self, entry: RecentProject, parent: QWidget | None = None,
                 *, compact: bool = False):
        super().__init__("", parent)
        self.entry, self.compact = entry, bool(compact)
        self._hovered = False
        self._full_name = str(entry.config.get("name", entry.path.name))
        self.setObjectName("projectCard")
        self.setProperty("compact", bool(compact))
        self.setProperty("cardState", "error" if entry.error else "normal")
        self.setStyleSheet(CARD_STYLE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumHeight(98 if compact else 104)
        self.setMaximumHeight(98 if compact else 104)
        self.setMinimumWidth(0)
        self.setToolTip(str(entry.path) + ("\n" + entry.error if entry.error else ""))
        category = {"air": tr('空战'), "land": tr('陆战')}.get(entry.config.get("category"), tr('待定位'))
        language = canonical_language(str(entry.config.get("language", "")))
        language_label = {"zh": tr('中文'), "jp": tr('日语'), "en": tr('英语')}.get(language, language)
        workflow = tr('工具调用') if entry.config.get("workflow") == "tools" else tr('项目制作')
        count = len(entry.config.get("speakers", []))
        opened = (entry.last_opened_at.astimezone().strftime("%Y-%m-%d %H:%M")
                  if entry.last_opened_at else tr('未记录'))
        self.setAccessibleName(tr('打开项目 {value0}，{value1}，制作语种 {value2}，{value3} 位说话人，最近打开 {value4}', value0=self._full_name, value1=category, value2=language, value3=count, value4=opened))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(13 if compact else 18, 12, 13 if compact else 18, 12)
        layout.setSpacing(5)
        title = QHBoxLayout()
        title.setContentsMargins(0, 0, 0, 0)
        self.name_label = QLabel(self)
        self.name_label.setObjectName("projectCardName")
        self.name_label.setMinimumWidth(0)
        self.name_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        title.addWidget(self.name_label, 1)
        # Reserve space even while hidden so names never shift on hover.
        self.actions = QWidget(self)
        self.actions.setStyleSheet("background:transparent;")
        self.actions.setFixedWidth(57)
        self.actions.setFixedHeight(27)
        actions_layout = QHBoxLayout(self.actions)
        actions_layout.setContentsMargins(0, 0, 0, 0)
        actions_layout.setSpacing(3)
        self.directory_button = _CardAction(self.actions)
        self.directory_button.setObjectName("projectCardAction")
        self.directory_button.setIcon(_directory_icon())
        self.directory_button.setFixedSize(27, 27)
        self.directory_button.setToolTip(tr('打开项目目录'))
        self.directory_button.setAccessibleName(tr('打开项目目录 {value0}', value0=self._full_name))
        self.directory_button.clicked.connect(lambda: self.open_directory_requested.emit(entry))
        self.remove_button = _CardAction(self.actions)
        self.remove_button.setObjectName("projectCardAction")
        self.remove_button.setProperty("danger", True)
        self.remove_button.setText("×")
        self.remove_button.setFixedSize(27, 27)
        self.remove_button.setToolTip(tr('移除或删除项目'))
        self.remove_button.setAccessibleName(tr('移除或删除项目 {value0}', value0=self._full_name))
        self.remove_button.clicked.connect(lambda: self.remove_requested.emit(entry))
        for button in (self.directory_button, self.remove_button):
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            button.installEventFilter(self)
            actions_layout.addWidget(button)
        title.addWidget(self.actions)
        layout.addLayout(title)
        self.meta_label = QLabel(f"{category} · {language_label} · {workflow}", self)
        self.meta_label.setObjectName("projectCardMeta")
        self.meta_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(self.meta_label)
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        self.completion_label = QLabel(tr('成品待核验'), self)
        self.completion_label.setObjectName("projectCardCompletion")
        self.completion_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        footer.addWidget(self.completion_label, 1)
        self.opened_label = QLabel(tr('最近打开 {value0}', value0=opened), self)
        self.opened_label.setObjectName("projectCardOpened")
        self.opened_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.opened_label.setVisible(not compact)
        footer.addWidget(self.opened_label)
        layout.addLayout(footer)
        if entry.error:
            self.completion_label.setText(tr('位置失联 · 点击重新定位'))
        self._update_remove_visibility()
        self._elide_name()

    def bind_completion(self):
        """Attach the shared read-only, visibility-scoped filesystem binding."""
        from .project_completion import ProjectCompletionBinding
        if not hasattr(self, "completion_binding"):
            self.completion_binding = ProjectCompletionBinding(self, callback=self.set_completion_summary)
        self.completion_binding.set_context(self.entry.path, self.entry.config)

    def stop_completion(self):
        binding = getattr(self, "completion_binding", None)
        if binding is not None:
            binding.stop()

    def set_completion_summary(self, snapshot):
        """Display only a monitor's verified file counts, never invented values."""
        if self.entry.error:
            return
        values = snapshot or {}
        total = int(values.get("total", 0))
        completed = values.get("completed", {})
        completed = len(completed) if isinstance(completed, dict) else int(completed)
        unknown = values.get("unknown", {})
        unknown = len(unknown) if isinstance(unknown, dict) else int(unknown or 0)
        errors = values.get("errors", {})
        if errors or unknown:
            messages = "\n".join(str(value) for value in errors.values()) if isinstance(errors, dict) else str(errors)
            text = (tr('已确认 {value0}/{value1} · 部分待核验', value0=completed, value1=total) if total else
                    tr('成品待核验') if "待核验" in messages or "尚未初始化" in messages else tr('成品暂不可读取'))
        elif values.get("checking"):
            text = tr('成品核验中 · {value0}/{value1}', value0=completed, value1=total) if total else tr('成品核验中')
        elif total:
            text = tr('成品 {value0}/{value1} · {value2:.1%}', value0=completed, value1=total, value2=completed / total)
        else:
            text = tr('成品待核验')
        self.completion_label.setText(text)
        details = "\n".join(str(value) for value in errors.values()) if isinstance(errors, dict) else str(errors)
        self.completion_label.setToolTip(tr('按目标目录中的有效音频文件统计；不代表音质已通过验收。{value0}', value0="\n" + details if details else ""))

    def _elide_name(self):
        self.name_label.setText(self.name_label.fontMetrics().elidedText(
            self._full_name, Qt.TextElideMode.ElideRight,
            max(20, self.name_label.width() if self.name_label.width() > 1 else self.width() - 100)))

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._elide_name()

    def _update_remove_visibility(self):
        show = self._hovered or self.hasFocus() or any(
            item.hasFocus() for item in (self.directory_button, self.remove_button))
        for button in (self.directory_button, self.remove_button):
            button.setVisible(show)

    def eventFilter(self, watched, event):  # noqa: N802
        if event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            QTimer.singleShot(0, self._update_remove_visibility)
        return super().eventFilter(watched, event)

    def enterEvent(self, event):  # noqa: N802
        self._hovered = True
        self._update_remove_visibility()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self._hovered = False
        self._update_remove_visibility()
        super().leaveEvent(event)

    def focusInEvent(self, event):  # noqa: N802
        super().focusInEvent(event)
        self._update_remove_visibility()

    def focusOutEvent(self, event):  # noqa: N802
        super().focusOutEvent(event)
        QTimer.singleShot(0, self._update_remove_visibility)
