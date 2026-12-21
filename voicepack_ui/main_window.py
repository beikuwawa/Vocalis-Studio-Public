"""Home dashboard and entry to the project workspace."""

from voicepack_backend.ui_i18n import tr, localize_message

import copy
from pathlib import Path

from PySide6.QtCore import QTimer, QThreadPool, Qt
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QScrollArea,
    QSizePolicy,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from voicepack_ui.card_config import CARDS
from voicepack_ui.controls import ActionButton
from voicepack_ui.feature_card import FeatureCard
from voicepack_ui.motion import animations_enabled as system_animations_enabled
from voicepack_ui.project_store import ProjectError, ProjectStore
from voicepack_ui.project_card import ProjectCard, relocate_recent_project
from voicepack_ui.project_workspace import (ProjectWorkspaceWindow, _RemovalEvents, _RemoveProjectJob)
from voicepack_ui.gsv_task_manager import get_task_manager
from voicepack_ui.profile_avatar import AvatarWidget
from voicepack_ui.settings_window import _Job, default_profile_store, read_saved_profile


STYLE = """
QMainWindow, QWidget#root, QWidget#rightArea {
    background: #FAF9F6;
}
QFrame#sidebar {
    background: #FFFFFF;
    border: 0;
    border-right: 1px solid #EBE7E1;
}
QLabel#sidebarHeading {
    color: #302C28;
    font-size: 17px;
    font-weight: 700;
}
QLabel#sidebarCaption {
    color: #716B65;
    font-size: 12px;
    font-weight: 600;
}
QLabel#sidebarValue {
    color: #79736D;
    font-size: 13px;
}
QLabel#sidebarFooter {
    color: #A7A09A;
    font-size: 10px;
}
QFrame#sidebarPanel {
    background: #FAF9F7;
    border: 1px solid #EFEBE5;
    border-radius: 10px;
}
QFrame#sideDivider {
    background: #EDE8E2;
    border: 0;
}
QLabel#greetingTitle {
    color: #292622;
    font-size: 26px;
    font-weight: 700;
}
QLabel#greetingSubtitle {
    color: #817B75;
    font-size: 13px;
}
QPushButton#recentProject {
    background: transparent;
    color: #4E4740;
    border: 0;
    border-radius: 7px;
    text-align: left;
    padding: 8px 9px;
    font-size: 12px;
}
QPushButton#recentProject:hover, QPushButton#recentProject:focus {
    background: #FFF3E8;
    color: #B85F1C;
}
QMessageBox {
    background: #FFFFFF;
}
QMessageBox QLabel {
    color: #333333;
    font-size: 11px;
}
QMessageBox QPushButton {
    min-width: 72px;
    padding: 6px 12px;
    border-radius: 7px;
    background: #FFFEFC;
    color: #51483F;
    border: 1px solid #E3DCD4;
}
QMessageBox QPushButton:hover {
    background: #F5F2ED;
    border-color: #CDBEAF;
}
QMessageBox QPushButton:default {
    background: #E77926;
    color: #FFFFFF;
    border-color: #E77926;
}
QMessageBox QPushButton:default:hover {
    background: #D96D20;
}
"""


class MainWindow(QMainWindow):
    def __init__(self, animate: bool | None = None, store: ProjectStore | None = None, *,
                 profile_store=None) -> None:
        super().__init__()
        self.setWindowTitle(tr('战争雷霆语音包制作软件'))
        self.resize(1280, 800)
        self.setMinimumSize(960, 640)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setStyleSheet(STYLE)
        self.animations_enabled = system_animations_enabled() if animate is None else animate
        self._intro_started = False
        self._initial_focus_set = False
        self.cards: list[FeatureCard] = []
        if profile_store is None:
            profile_store = (store.settings_store if isinstance(store, ProjectStore)
                             else default_profile_store())
        self.profile_store = profile_store
        self.store = store or ProjectStore(settings_store=self.profile_store)
        # Production creation shells and settings share one JSON authority.
        # Keep explicitly injected stores usable by existing callers/tests.
        if isinstance(self.store, ProjectStore):
            self.store.settings_store = self.profile_store
        self._profile_document = None
        self._profile_load_job = None
        self._profile_generation = 0
        self._profile_closed = False
        self.project_window: ProjectWorkspaceWindow | None = None
        self.settings_window = None
        self._recent_buttons: list[tuple[ProjectCard, str]] = []
        self._removal_busy = False
        self._removal_events = _RemovalEvents(self)
        self._removal_events.finished.connect(self._project_removed, Qt.ConnectionType.QueuedConnection)
        self.task_manager = get_task_manager()
        self._quitting = False
        self.task_manager.record_changed.connect(self._refresh_task_summary)
        self.task_manager.idle.connect(self._finish_quit)

        root = QWidget(self)
        root.setObjectName("root")
        self.setCentralWidget(root)
        self.home = QWidget(root)
        self.home.setObjectName("root")
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.addWidget(self.home)
        page_layout = QHBoxLayout(self.home)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(0)

        self.sidebar = QFrame(self.home)
        self.sidebar.setObjectName("sidebar")
        page_layout.addWidget(self.sidebar)
        sidebar_layout = QVBoxLayout(self.sidebar)
        sidebar_layout.setContentsMargins(21, 28, 21, 22)
        sidebar_layout.setSpacing(0)

        self.info_area = QWidget(self.sidebar)
        info_layout = QVBoxLayout(self.info_area)
        info_layout.setContentsMargins(0, 0, 0, 0)
        info_layout.setSpacing(0)
        info_layout.addWidget(self._label(tr('信息'), "sidebarHeading"))
        info_layout.addSpacing(22)
        info_layout.addWidget(self._label(tr('最近项目'), "sidebarCaption"))
        info_layout.addSpacing(10)
        self.recent_panel = QFrame(self.sidebar)
        self.recent_panel.setObjectName("recentCardsContainer")
        self.recent_panel.setStyleSheet("QFrame#recentCardsContainer {background:transparent;border:0;}")
        self.recent_layout = QVBoxLayout(self.recent_panel)
        self.recent_layout.setContentsMargins(0, 0, 0, 0)
        self.recent_layout.setSpacing(7)
        self.recent_scroll = QScrollArea(self.sidebar)
        self.recent_scroll.setWidgetResizable(True)
        self.recent_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.recent_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.recent_scroll.setMaximumHeight(288)
        self.recent_scroll.setMinimumHeight(98)
        self.recent_scroll.setStyleSheet("QScrollArea { background:transparent;border:0; }")
        self.recent_scroll.setWidget(self.recent_panel)
        info_layout.addWidget(self.recent_scroll)
        sidebar_layout.addWidget(self.info_area)

        sidebar_layout.addSpacing(29)
        divider = QFrame(self.sidebar)
        divider.setObjectName("sideDivider")
        divider.setFixedHeight(1)
        sidebar_layout.addWidget(divider)
        sidebar_layout.addSpacing(27)

        self.status_area = QWidget(self.sidebar)
        status_layout = QVBoxLayout(self.status_area)
        status_layout.setContentsMargins(0, 0, 0, 0)
        status_layout.setSpacing(0)
        status_layout.addWidget(self._label(tr('状态'), "sidebarHeading"))
        status_layout.addSpacing(22)
        status_layout.addWidget(self._label(tr('项目流程'), "sidebarCaption"))
        status_layout.addSpacing(10)
        status_panel = self._sidebar_panel(tr('创建与概览可用'))
        status_layout.addWidget(status_panel)
        status_layout.addSpacing(12)
        self.task_summary = self._label(tr('尚无后台任务'), "sidebarValue")
        self.task_summary.setWordWrap(True)
        status_layout.addWidget(self.task_summary)
        self.task_open_button = ActionButton(tr('查看后台任务'), self.status_area)
        self.task_open_button.setObjectName("recentProject")
        self.task_open_button.clicked.connect(self._open_running_task)
        self.task_open_button.hide()
        status_layout.addWidget(self.task_open_button)
        self.tools_button = ActionButton(tr('可选工具包…'), self.status_area)
        self.tools_button.setObjectName("recentProject")
        self.tools_button.clicked.connect(self._manage_tools)
        status_layout.addWidget(self.tools_button)
        sidebar_layout.addWidget(self.status_area)
        sidebar_layout.addStretch(1)
        sidebar_layout.addWidget(self._label(tr('项目与模型训练工作区'), "sidebarFooter"))

        right_area = QWidget(self.home)
        right_area.setObjectName("rightArea")
        page_layout.addWidget(right_area, 1)
        right_layout = QVBoxLayout(right_area)
        right_layout.setContentsMargins(28, 24, 28, 24)
        right_layout.setSpacing(0)

        greeting = QWidget(right_area)
        greeting.setFixedHeight(90)
        greeting_layout = QHBoxLayout(greeting)
        greeting_layout.setContentsMargins(10, 0, 0, 8)
        greeting_layout.setSpacing(14)
        self.profile_avatar = AvatarWidget(greeting, diameter=56)
        self.profile_avatar.setFixedSize(56, 56)
        greeting_layout.addWidget(self.profile_avatar, 0, Qt.AlignmentFlag.AlignVCenter)
        greeting_text = QVBoxLayout()
        greeting_text.setContentsMargins(0, 0, 0, 0)
        greeting_text.setSpacing(3)
        self.profile_name = self._label(tr('你好，创作者'), "greetingTitle")
        self.profile_name.setTextFormat(Qt.TextFormat.PlainText)
        self.profile_name.setMinimumWidth(0)
        self.profile_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        greeting_text.addWidget(self.profile_name)
        greeting_text.addWidget(self._label(tr('今天要创作什么？'), "greetingSubtitle"))
        greeting_layout.addLayout(greeting_text, 1)
        right_layout.addWidget(greeting)
        right_layout.addSpacing(8)

        card_area = QWidget(right_area)
        right_layout.addWidget(card_area, 1)
        grid = QGridLayout(card_area)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        grid.setRowStretch(0, 1)
        grid.setRowStretch(1, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        for index, config in enumerate(CARDS):
            card = FeatureCard(config, self.animations_enabled, card_area)
            card.clicked.connect(self._on_card_clicked)
            grid.addWidget(card, index // 2, index % 2)
            self.cards.append(card)

        self._refresh_recent()
        self._update_sidebar_width()
        self._refresh_task_summary()
        self._load_profile()

    def _cancel_profile_load(self):
        job, self._profile_load_job = self._profile_load_job, None
        if job is not None:
            job.cancelled.set()

    def _load_profile(self):
        self._cancel_profile_load()
        self._profile_generation += 1
        job = _Job("home-profile", lambda: read_saved_profile(self.profile_store))
        job.profile_generation = self._profile_generation
        job.signals.finished.connect(self._profile_loaded, Qt.ConnectionType.QueuedConnection)
        self._profile_load_job = job
        QThreadPool.globalInstance().start(job)

    def _profile_loaded(self, token, _kind, result, error):
        job = self._profile_load_job
        if (self._profile_closed or job is None or token != job.token
                or job.profile_generation != self._profile_generation):
            return
        self._profile_load_job = None
        if error:
            self.statusBar().showMessage(tr('个人资料读取失败：{value0}', value0=localize_message(error)))
            return
        document, image, warning = result
        self._apply_profile(document, image)
        if warning:
            self.statusBar().showMessage(tr('个人头像读取失败：{value0}', value0=warning))

    def _apply_profile(self, document, image):
        self._profile_document = copy.deepcopy(document)
        name = document["profile"].get("name", "")
        self.profile_name.setText(tr('你好，{value0}', value0=name if name.strip() else tr('创作者')))
        self.profile_name.setToolTip(name if name.strip() else "")
        self.profile_avatar.set_image(image)

    def _profile_saved(self, document, image):
        # A saved settings revision is authoritative over any earlier startup
        # read. Draft edits never emit this signal and cannot update the home.
        if self._profile_closed:
            return
        self._profile_generation += 1
        self._cancel_profile_load()
        self._apply_profile(document, image)

    @staticmethod
    def _label(text: str, object_name: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName(object_name)
        label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        return label

    def _sidebar_panel(self, text: str) -> QFrame:
        panel = QFrame(self.sidebar)
        panel.setObjectName("sidebarPanel")
        panel.setFixedHeight(72)
        layout = QHBoxLayout(panel)
        layout.setContentsMargins(15, 0, 12, 0)
        label = self._label(text, "sidebarValue")
        label.setWordWrap(True)
        layout.addWidget(label)
        return panel

    def _update_sidebar_width(self) -> None:
        width = max(236, min(360, round(self.width() * 0.235)))
        if self.sidebar.width() != width:
            self.sidebar.setFixedWidth(width)
            self._elide_recent_buttons()

    def _elide_recent_buttons(self) -> None:
        for button, _name in self._recent_buttons:
            button._elide_name()

    def _refresh_recent(self) -> None:
        while self.recent_layout.count():
            item = self.recent_layout.takeAt(0)
            old_widget = item.widget()
            if old_widget:
                if isinstance(old_widget, ProjectCard):
                    old_widget.stop_completion()
                old_widget.setParent(None)
                old_widget.deleteLater()
        self._recent_buttons.clear()
        recent = self.store.list_recent_details(limit=5, include_unavailable=True)
        if not recent:
            empty = self._label(tr('暂无项目'), "sidebarValue")
            empty.setMinimumHeight(58)
            empty.setContentsMargins(9, 0, 0, 0)
            self.recent_layout.addWidget(empty)
            return
        for entry in recent:
            button = ProjectCard(entry, self.recent_panel, compact=True)
            button.clicked.connect(lambda _checked=False, entry=entry: self._open_recent(entry))
            button.open_directory_requested.connect(self._open_recent_directory)
            button.remove_requested.connect(self._remove_recent)
            self.recent_layout.addWidget(button)
            self._recent_buttons.append((button, entry.config["name"]))
            if not entry.error:
                button.bind_completion()
        self._elide_recent_buttons()

    def _open_recent(self, entry):
        if entry.error:
            root = relocate_recent_project(self, self.store, entry)
            if root is not None:
                self._open_project(root)
            return
        self._open_project(entry.path)

    def _open_recent_directory(self, entry):
        ProjectWorkspaceWindow._open_recent_directory(self, entry)

    def _removal_choice(self, entry):
        return ProjectWorkspaceWindow._removal_choice(self, entry)

    def _remove_recent(self, entry):
        if self._removal_busy:
            return
        choice = self._removal_choice(entry)
        if choice == "delete":
            self._delete_project(entry)
        elif choice == "keep":
            try:
                self.store.remove_recent(entry.path)
            except ProjectError as exc:
                QMessageBox.warning(self, tr('无法移除项目'), localize_message(str(exc)))
                return
            self._refresh_recent()

    def _delete_project(self, entry):
        # Same audited recycle job and activity guards as the project landing
        # screen. Never create a training workspace just to remove a card.
        if self._removal_busy:
            return
        from .audio_workspace import get_audio_export_coordinator
        if self.task_manager.has_active(entry.path) or get_audio_export_coordinator().has_project_work(entry.path):
            QMessageBox.information(self, tr('项目仍在使用'), tr('请等待生成、训练、音频处理和导出结束，再删除项目。'))
            return
        if self.task_manager.has_live_session():
            QMessageBox.information(self, tr('请先释放推理会话'), tr('请先在制作页点击“释放”，等待后台进程退出后再删除项目。'))
            return
        if self.project_window is not None:
            QMessageBox.information(self, tr('项目窗口仍在使用'), tr('请先返回首页，再删除项目。'))
            return
        identity = entry.config.get("project_id")
        if not identity:
            QMessageBox.warning(self, tr('无法核对项目'), tr('此最近记录缺少项目 ID；请先打开项目核对身份。可仅移除列表。'))
            return
        self._removal_busy, self._removal_entry = True, entry
        self.recent_panel.setEnabled(False)
        self.statusBar().showMessage(tr('正在检查项目并交由 Windows 回收站处理…'))
        QThreadPool.globalInstance().start(_RemoveProjectJob(entry.path, identity,
            self._removal_events, int(self.winId())))

    def _project_removed(self, result, error):
        entry = self._removal_entry
        self._removal_busy = False
        self.recent_panel.setEnabled(True)
        if error:
            self.statusBar().showMessage(tr('项目操作未完成：{value0}', value0=localize_message(error)))
            QMessageBox.warning(self, tr('项目操作未完成'), localize_message(error))
            return
        try:
            self.store.remove_recent(entry.path)
        except ProjectError as exc:
            QMessageBox.warning(self, tr('项目已移至回收站'), tr('项目文件已移除，但最近列表尚未更新：{value0}', value0=localize_message(str(exc))))
        self.statusBar().showMessage(tr('项目已移至回收站；外部资源保持原样。'), 10000)
        self._refresh_recent()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming convention
        super().resizeEvent(event)
        if hasattr(self, "sidebar"):
            self._update_sidebar_width()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt naming convention
        super().showEvent(event)
        if not self._initial_focus_set:
            self._initial_focus_set = True
            self.setFocus(Qt.FocusReason.OtherFocusReason)
        if self.animations_enabled and not self._intro_started:
            self._intro_started = True
            QTimer.singleShot(50, self._start_card_intro)

    def _start_card_intro(self) -> None:
        for index, card in enumerate(self.cards):
            card.start_intro(index * 80)

    def _on_card_clicked(self, card_id: str) -> None:
        if card_id == "project":
            self._open_workspace()
        elif card_id == "tools":
            self._open_tools()
        elif card_id == "settings":
            self._open_settings()
        else:
            QMessageBox.information(self, tr('功能未开放'), tr('该功能将在后续阶段实现'))

    def _open_settings(self):
        if self.settings_window is None:
            from .settings_window import SettingsWindow
            workspace = self.project_window
            current = getattr(workspace, 'project', None)
            if current is None:
                current = getattr(getattr(workspace, 'training', None), 'project_dir', None)
            self.settings_window = SettingsWindow(store=self.profile_store,
                project_store=self.store, project_context=current, manager=self.task_manager)
            self.settings_window.closed.connect(self._settings_closed)
            self.settings_window.profile_saved.connect(self._profile_saved)
        self.settings_window.show()
        self.settings_window.raise_()
        self.settings_window.activateWindow()
        self.hide()

    def _settings_closed(self):
        previous, self.settings_window = self.settings_window, None
        if previous is not None:
            previous.deleteLater()
        if not self._quitting:
            self.show()
            self.raise_()
            self.activateWindow()

    def _open_workspace(self, project_dir: Path | None = None) -> None:
        if self.project_window is not None:
            if project_dir is not None:
                self.project_window.open_project(project_dir)
            self.project_window.raise_()
            self.project_window.activateWindow()
            return
        workspace = ProjectWorkspaceWindow(self.store, self.animations_enabled)
        workspace.closed.connect(self._workspace_closed)
        workspace.tools_project_requested.connect(self._route_tools_project)
        self.project_window = workspace
        workspace.show()
        self.hide()
        if project_dir is not None:
            workspace.open_project(project_dir)

    def _workspace_closed(self) -> None:
        previous = self.project_window
        self.project_window = None
        if previous is not None:
            previous.deleteLater()
        self._refresh_recent()
        self.show()
        self.raise_()
        self.activateWindow()

    def _open_project(self, project_dir: Path) -> None:
        try:
            if self.store.load_project(project_dir).get("workflow") == "tools":
                self._open_tools(project_dir)
                return
        except ValueError as exc:
            QMessageBox.warning(self, tr('无法打开项目'), localize_message(str(exc)))
            return
        self._open_workspace(project_dir)

    def _route_tools_project(self, path):
        previous = self.project_window
        if previous is not None and not previous.close():
            return
        QTimer.singleShot(0, lambda: self._open_tools(Path(path)))

    def _open_tools(self, project_dir=None):
        from .tools_window import ToolsProjectWindow
        if self.project_window is not None:
            if isinstance(self.project_window, ToolsProjectWindow):
                if project_dir is not None:
                    self.project_window.open_project(project_dir)
                self.project_window.raise_()
                self.project_window.activateWindow()
            return
        workspace = ToolsProjectWindow(self.store, self.task_manager)
        workspace.closed.connect(self._workspace_closed)
        self.project_window = workspace
        workspace.show()
        self.hide()
        if project_dir is not None:
            workspace.open_project(project_dir)

    def _manage_tools(self):
        from .tool_packages_dialog import ToolPackagesDialog
        dialog = ToolPackagesDialog(self, manager=self.task_manager)
        dialog.exec()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt naming convention
        if self.settings_window is not None and not self.settings_window.close():
            event.ignore()
            return
        component = getattr(self.task_manager, "_component_operation", None)
        if component:
            component.close()
            event.ignore()
            QTimer.singleShot(100, self.close)
            return
        if self.task_manager.has_active() or getattr(self.task_manager, "has_live_session", lambda: False)():
            if not self._quitting:
                if self.task_manager.has_active():
                    answer = QMessageBox.question(self, tr('退出软件'), tr('后台仍有任务。退出将取消运行与排队任务，并等待进程结束。是否退出？'),
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No)
                    if answer != QMessageBox.StandardButton.Yes:
                        event.ignore()
                        return
                self._quitting = True
                self._profile_closed = True
                self._cancel_profile_load()
                # The quit request is already confirmed; do not let a new
                # workspace keep QApplication alive during asynchronous cleanup.
                self.setEnabled(False)
                self.task_manager.shutdown()
            event.ignore()
            return
        self._profile_closed = True
        self._cancel_profile_load()
        super().closeEvent(event)

    def _refresh_task_summary(self, *_args) -> None:
        if not hasattr(self, "task_summary"):
            return
        active = [record for record in self.task_manager.records()
                  if record.status.value in {"queued", "preflighting", "running", "cancelling"}]
        self.task_summary.setText(tr('后台任务 {value0} 项 · 关闭制作窗口后继续运行', value0=len(active)) if active else tr('尚无运行中的后台任务'))
        self.task_open_button.setVisible(bool(active))

    def _open_running_task(self) -> None:
        active = [record for record in self.task_manager.records()
                  if record.status.value in {"queued", "preflighting", "running", "cancelling"}]
        if active:
            self._open_workspace(active[0].request.project_path)

    def _finish_quit(self) -> None:
        if self._quitting:
            QTimer.singleShot(0, self.close)
