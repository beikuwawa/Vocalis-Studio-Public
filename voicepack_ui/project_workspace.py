"""Top-level project workspace; the creation wizard is its second layer."""

from __future__ import annotations

from voicepack_backend.ui_i18n import tr, localize_message

from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QPropertyAnimation, QEasingCurve, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QMainWindow, QMessageBox, QScrollArea,
    QStackedLayout, QStackedWidget, QVBoxLayout, QWidget, QFileDialog, QMenu,
)

from voicepack_ui.controls import ActionButton
from voicepack_ui.create_wizard import CreationWizard
from voicepack_ui.project_overview import ProjectOverview
from voicepack_ui.project_store import ProjectError, ProjectStore, RecentProject
from voicepack_ui.project_card import ProjectCard, relocate_recent_project
from voicepack_ui.training_drafts import DraftError
from voicepack_ui.training_workspace import TrainingWorkspace
from voicepack_backend.project_paths import project_root_from_descriptor


STYLE = """
QMainWindow, QWidget#workspaceRoot, QWidget#workspaceBase, QWidget#landing {
    background: #FAF9F6;
}
QFrame#workspaceHeader { background: #FFFFFF; border: 0; border-bottom: 1px solid #ECE8E2; }
QLabel#workspaceTitle { color: #302B26; font-size: 20px; font-weight: 700; }
QLabel#landingHint { color: #7E766E; font-size: 13px; }
QLabel#recentHeading { color: #39342E; font-size: 19px; font-weight: 700; }
QFrame#recentCard { background: #FFFFFF; border: 1px solid #EBE5DE;
    border-radius: 16px; }
QPushButton#workspaceBack { background: #FFFFFF; color: #514A43;
    border: 1px solid #E5DED6; border-radius: 9px; padding: 9px 14px; }
QPushButton#workspaceBack:hover, QPushButton#workspaceBack:focus { border-color: #E77926; color: #BA5D17; }
QPushButton#newProject { background: #E77926; color: #FFFFFF; border: 1px solid #E77926;
    border-radius: 10px; padding: 12px 20px; font-size: 14px; font-weight: 700; }
QPushButton#newProject:hover { background: #D86C20; }
QPushButton#newProject:focus { border: 2px solid #9B4B11; }
"""


class _RemovalEvents(QObject):
    finished = Signal(object, str)


class _RemoveProjectJob(QRunnable):
    def __init__(self, root, identity, events, hwnd, *, restore=False):
        super().__init__()
        self.root, self.identity, self.events, self.hwnd = root, identity, events, hwnd
        self.restore = restore

    def run(self):
        try:
            from voicepack_backend.project_removal import recycle_project, restore_recycled_project
            result = (restore_recycled_project(self.root, self.identity) if self.restore else
                      recycle_project(self.root, self.identity, owner_hwnd=self.hwnd))
            self.events.finished.emit(result, "")
        except Exception as exc:
            self.events.finished.emit(None, localize_message(str(exc)))


class RecentProjectRow(ProjectCard):
    """Backwards-compatible name for the shared project card."""



class ProjectWorkspaceWindow(QMainWindow):
    closed = Signal()
    tools_project_requested = Signal(str)

    def __init__(self, store: ProjectStore, animate: bool = True) -> None:
        super().__init__()
        self.store = store
        self.animations_enabled = animate
        self.wizard: CreationWizard | None = None
        self._fade: QPropertyAnimation | None = None
        self._removal_busy = False
        self._removal_events = _RemovalEvents(self)
        self._removal_events.finished.connect(self._project_removed, Qt.ConnectionType.QueuedConnection)
        self.setWindowTitle(tr('项目制作 · 战争雷霆语音包制作软件'))
        self.setMinimumSize(900, 600)
        screen = QGuiApplication.primaryScreen()
        available = screen.availableGeometry() if screen else None
        if available:
            width = max(900, min(available.width(), round(available.width() * .85)))
            height = max(600, min(available.height(), round(available.height() * .85)))
            self.resize(width, height)
            self.move(available.center().x() - width // 2, available.center().y() - height // 2)
        else:
            self.resize(1100, 720)
        self.setStyleSheet(STYLE)

        root = QWidget(self)
        root.setObjectName("workspaceRoot")
        self.setCentralWidget(root)
        self.layers = QStackedLayout(root)
        self.layers.setStackingMode(QStackedLayout.StackingMode.StackAll)
        self.base = QWidget(root)
        self.base.setObjectName("workspaceBase")
        self.layers.addWidget(self.base)
        layout = QVBoxLayout(self.base)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QFrame(self.base)
        header.setObjectName("workspaceHeader")
        header.setFixedHeight(68)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(32, 0, 32, 0)
        header_layout.setSpacing(16)
        self.back_button = ActionButton(tr('← 返回首页'))
        self.back_button.setObjectName("workspaceBack")
        self.back_button.clicked.connect(self.close)
        header_layout.addWidget(self.back_button)
        heading = QLabel(tr('项目制作'))
        heading.setObjectName("workspaceTitle")
        header_layout.addWidget(heading)
        header_layout.addStretch()
        self.open_existing_button = ActionButton(tr('项目管理'))
        self.open_existing_button.setObjectName("workspaceBack")
        self.project_menu = QMenu(self.open_existing_button)
        self.project_menu.addAction(tr('打开已有项目'), self._open_existing)
        self.project_menu.addAction(tr('恢复迁移记录'), self._recover_migration)
        self.migration_button = self.project_menu.addAction(tr('规范化迁移'), self._migration_check)
        self.migration_button.setVisible(False)
        self.open_existing_button.setMenu(self.project_menu)
        header_layout.addWidget(self.open_existing_button)
        self.recent_button = ActionButton(tr('← 最近项目'))
        self.recent_button.setObjectName("workspaceBack")
        self.recent_button.clicked.connect(self.show_recent)
        self.recent_button.hide()
        header_layout.addWidget(self.recent_button)
        self.overview_button = ActionButton(tr('项目概览'))
        self.overview_button.setObjectName("workspaceBack")
        self.overview_button.clicked.connect(self._toggle_overview)
        self.overview_button.hide()
        header_layout.addWidget(self.overview_button)
        self.new_button = ActionButton(tr('＋ 新建项目'))
        self.new_button.setObjectName("newProject")
        self.new_button.clicked.connect(self.open_wizard)
        header_layout.addWidget(self.new_button)
        layout.addWidget(header)

        self.pages = QStackedWidget(self.base)
        self.landing = self._build_landing()
        self.pages.addWidget(self.landing)
        self.overview = ProjectOverview(self.store, self.pages, show_back=False)
        self.overview.updated.connect(self.refresh_recent)
        self.pages.addWidget(self.overview)
        self.training = TrainingWorkspace(self.pages)
        self.pages.addWidget(self.training)
        layout.addWidget(self.pages, 1)
        self.refresh_recent()

    def _build_landing(self) -> QWidget:
        page = QWidget(self.pages)
        page.setObjectName("landing")
        scroll = QScrollArea(page)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        content = QWidget()
        content.setObjectName("landing")
        scroll.setWidget(content)
        body = QVBoxLayout(content)
        body.setContentsMargins(32, 28, 32, 35)
        body.setSpacing(0)

        recent = QFrame(content)
        recent.setObjectName("recentCard")
        self.recent_panel = recent
        recent_layout = QVBoxLayout(recent)
        recent_layout.setContentsMargins(26, 22, 26, 26)
        recent_layout.setSpacing(16)
        recent_heading = QLabel(tr('最近项目'))
        recent_heading.setObjectName("recentHeading")
        recent_layout.addWidget(recent_heading)
        self.recent_layout = QVBoxLayout()
        self.recent_layout.setSpacing(7)
        recent_layout.addLayout(self.recent_layout)
        body.addWidget(recent)
        body.addStretch()
        return page

    def refresh_recent(self) -> None:
        while self.recent_layout.count():
            item = self.recent_layout.takeAt(0)
            widget = item.widget()
            if widget:
                if isinstance(widget, ProjectCard):
                    widget.stop_completion()
                widget.setParent(None)
                widget.deleteLater()
        recent = self.store.list_recent_details(limit=12, include_unavailable=True)
        if not recent:
            label = QLabel(tr('暂无项目，点击右上角新建项目'))
            label.setObjectName("landingHint")
            label.setMinimumHeight(55)
            self.recent_layout.addWidget(label)
            return
        for entry in recent:
            row = RecentProjectRow(entry, self.recent_panel)
            row.remove_requested.connect(self._remove_recent)
            row.open_directory_requested.connect(self._open_recent_directory)
            row.clicked.connect(lambda _checked=False, entry=entry:
                                self._relocate(entry) if entry.error else self.open_project(entry.path))
            self.recent_layout.addWidget(row)
            if not entry.error:
                row.bind_completion()

    def _open_recent_directory(self, entry):
        if not entry.path.is_dir():
            QMessageBox.warning(self, tr('目录不可用'), tr('项目目录已失联，请先重新定位。'))
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(entry.path))):
            QMessageBox.warning(self, tr('无法打开目录'), tr('系统未能打开项目目录。'))

    def _removal_choice(self, entry):
        dialog = QMessageBox(self)
        dialog.setWindowTitle(tr('移除或删除项目'))
        dialog.setText(tr('项目：{name}\n位置：{path}', name=entry.config["name"], path=entry.path.resolve()))
        dialog.setInformativeText(tr('仅移除列表不会改动项目文件。磁盘删除会交由 Windows 回收站处理；外部引用不会删除。'))
        keep = dialog.addButton(tr('仅移除列表，保留项目文件'), QMessageBox.ButtonRole.ActionRole)
        erase = dialog.addButton(tr('删除项目及其磁盘文件'), QMessageBox.ButtonRole.DestructiveRole)
        cancel = dialog.addButton(tr('取消'), QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.exec()
        return "delete" if dialog.clickedButton() is erase else "keep" if dialog.clickedButton() is keep else "cancel"

    def _remove_recent(self, entry: RecentProject) -> None:
        if self._removal_busy:
            return
        choice = self._removal_choice(entry)
        if choice == "delete":
            self._delete_project(entry)
            return
        if choice != "keep":
            return
        try:
            self.store.remove_recent(entry.path)
        except ProjectError as exc:
            QMessageBox.warning(self, tr('无法移除项目'), localize_message(str(exc)))
            return
        self.refresh_recent()

    def _delete_project(self, entry, *, restore=False):
        if self._removal_busy:
            return
        from .audio_workspace import get_audio_export_coordinator
        manager = self.training.task_manager
        exporter = get_audio_export_coordinator()
        if manager.has_active(entry.path) or exporter.has_project_work(entry.path):
            QMessageBox.information(self, tr('项目仍在使用'), tr('请等待生成、训练、音频处理和导出结束，再删除项目。'))
            return
        if manager.has_live_session():
            QMessageBox.information(self, tr('请先释放推理会话'), tr('请先在制作页点击“释放”，等待后台进程退出后再删除项目。'))
            return
        current = getattr(self.training, "project_dir", None)
        if not restore and current and Path(current).resolve() == entry.path.resolve():
            if not self.training.save_current() or not self.training.audio_workspace.shutdown():
                return
        identity = entry.config.get("project_id")
        if not identity:
            QMessageBox.warning(self, tr('无法核对项目'), tr('此最近记录缺少项目 ID；请先打开项目核对身份。可仅移除列表。'))
            return
        self._removal_busy = True
        self._removal_mode = "restore" if restore else "delete"
        self._removal_entry = entry
        self.recent_panel.setEnabled(False)
        self.new_button.setEnabled(False)
        self.open_existing_button.setEnabled(False)
        self.back_button.setEnabled(False)
        self.statusBar().showMessage(tr('正在核验并恢复项目写入…') if restore else tr('正在检查项目并交由 Windows 回收站处理…'))
        QThreadPool.globalInstance().start(_RemoveProjectJob(entry.path, identity,
            self._removal_events, int(self.winId()), restore=restore))

    def _project_removed(self, result, error):
        entry = self._removal_entry
        self._removal_busy = False
        self.recent_panel.setEnabled(True)
        self.new_button.setEnabled(True)
        self.open_existing_button.setEnabled(True)
        self.back_button.setEnabled(True)
        if error:
            self.statusBar().showMessage(tr('项目操作未完成：{value0}', value0=localize_message(error)))
            QMessageBox.warning(self, tr('项目操作未完成'), localize_message(error))
            return
        if self._removal_mode == "restore":
            self.statusBar().showMessage(tr('项目写入已恢复。'), 10000)
            self.open_project(entry.path)
            return
        try:
            self.store.remove_recent(entry.path)
        except ProjectError as exc:
            QMessageBox.warning(self, tr('项目已移至回收站'), tr('项目文件已移除，但最近列表尚未更新：{value0}', value0=localize_message(str(exc))))
        self.statusBar().showMessage(tr('项目已移至回收站；外部资源保持原样。'), 10000)
        self.pages.setCurrentWidget(self.landing)
        self.refresh_recent()

    def _open_existing(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, tr('打开项目描述'), "", tr('项目描述 (project.json)'))
        if filename:
            try:
                self.open_project(project_root_from_descriptor(filename))
            except ValueError as exc:
                QMessageBox.warning(self, tr('无法打开项目'), localize_message(str(exc)))

    def _recover_migration(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, tr('恢复迁移记录'), '', tr('迁移记录 (*.json)'))
        if not filename:
            return
        try:
            from voicepack_backend.storage import read_json
            data = read_json(filename)
            source = Path(data['source']).resolve()
            self.store.load_project(source)  # Identity read only; a write barrier is expected.
            self._migration_check(source, filename)
        except (OSError, ValueError, KeyError) as exc:
            QMessageBox.warning(self, tr('无法恢复迁移'), localize_message(str(exc)))

    def _migration_check(self, project=None, recovery_path=None) -> None:
        previous_project = getattr(self.training, 'project_dir', None)
        project = project or previous_project
        if project:
            if not self.training.save_current():
                return
            from .project_migration_dialog import ProjectMigrationDialog
            from .audio_workspace import get_audio_export_coordinator
            manager = self.training.task_manager
            exporter = get_audio_export_coordinator()
            if manager.has_active(project) or exporter.has_project_work(project) or (
                    previous_project and previous_project != project and (
                    manager.has_active(previous_project) or exporter.has_project_work(previous_project))):
                QMessageBox.information(self, tr('项目仍在使用'), tr('请等待当前生成、训练、处理和导出完成，或通过现有取消入口停止后再迁移。'))
                return
            self.pages.setCurrentWidget(self.landing)
            manager.release_inference_session()
            closed = False
            migrated = False
            def before_execute():
                nonlocal closed
                if manager.has_active(project) or exporter.has_project_work(project) or manager.has_live_session():
                    return False
                if not closed:
                    closed = self.training.audio_workspace.shutdown()
                return closed
            dialog = ProjectMigrationDialog(project, self, before_execute=before_execute)
            def committed(result):
                nonlocal migrated
                migrated = True  # Publication happened even if index update fails.
                try:
                    target = Path(result['destination'])
                    config = self.store.load_project(target)
                    manager.rebind_project_location(result['source'], target, result['project_id'])
                    self.store.relocated(Path(result['source']), target, result['project_id'])
                    from voicepack_backend.project_migration import mark_migration_indexed
                    if not result.get('rollback'):
                        mark_migration_indexed(result)
                    self.training.set_project(target, config)
                    self.overview.set_project(target, config)
                    self.pages.setCurrentWidget(self.training)
                    self.refresh_recent()
                    dialog.accept()
                except (OSError, ValueError, RuntimeError) as exc:
                    dialog.status.setText(tr('目标已发布，索引尚待恢复：{value0}。请使用恢复迁移选择：{value1}', value0=localize_message(str(exc)), value1=result['journal']))
            dialog.migrated.connect(committed)
            if recovery_path:
                from PySide6.QtCore import QTimer
                QTimer.singleShot(0, lambda: dialog._resume(recovery_path))
            dialog.exec()
            if not migrated:
                if closed and previous_project:
                    self.training.set_project(previous_project, self.store.load_project(previous_project))
                self.pages.setCurrentWidget(self.training if previous_project else self.landing)

    def _relocate(self, entry) -> None:
        root = relocate_recent_project(self, self.store, entry)
        if root is not None:
            self.open_project(root)

    def open_project(self, project_dir: Path) -> bool:
        if (self.training.dirty or self.training.audio_workspace.dirty) and not self.training.save_current():
            return False
        try:
            config = self.store.load_project(project_dir)
            if config.get("workflow") == "tools":
                self.tools_project_requested.emit(str(project_dir))
                return True
            from voicepack_backend.project_access import assert_project_writable, access_state
            if access_state(project_dir).get("state") == "deleting":
                answer = QMessageBox.question(self, tr('恢复已还原的项目'),
                    tr('此项目保留了未关闭的删除记录，可能已从回收站还原或上次删除中断。\n项目：{name}\n位置：{path}\n\n是否核验身份后恢复使用？', name=config["name"], path=Path(project_dir).resolve()),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No)
                if answer == QMessageBox.StandardButton.Yes:
                    self._delete_project(RecentProject(Path(project_dir).resolve(), config, None), restore=True)
                return False
            assert_project_writable(project_dir)
        except (ProjectError, ValueError) as exc:
            QMessageBox.warning(self, tr('无法打开项目'), localize_message(str(exc)))
            self.refresh_recent()
            return False
        other_locations = [p for p in self.store.locations_for_id(config["project_id"])
                           if p.resolve() != Path(project_dir).resolve()]
        if other_locations and QMessageBox.question(self, tr('同 ID 的项目副本'),
                tr('已记录同一项目的其他位置：\n{value0}\n\n本次打开：{value1}\n各副本不会合并。是否选择此位置？', value0="\n".join(map(str, other_locations)), value1=str(project_dir)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return False
        # Selecting a location also changes task lookup ownership. Keeping the
        # old catalog entries would make the same task IDs collide on reopen.
        manager = self.training.task_manager
        old_locations = {record.request.project_path.resolve() for record in manager.records()
            if record.request.project_id == config['project_id']
            and record.request.project_path.resolve() != Path(project_dir).resolve()}
        try:
            from .audio_workspace import get_audio_export_coordinator
            exporter = get_audio_export_coordinator()
            for old in old_locations:
                if manager.has_active(old) or exporter.has_project_work(old):
                    raise ValueError(tr('同 ID 的另一位置仍有任务，请结束后再切换位置。'))
            from voicepack_backend import audio_state_migration
            audio_state_migration.ensure(project_dir)
            for old in old_locations:
                manager.rebind_project_location(old, project_dir, config['project_id'])
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, tr('项目位置未切换'), localize_message(str(exc)))
            return False
        try:
            with manager.open_project_discovery(project_dir):
                self.training.set_project(project_dir, config)
        except DraftError as exc:
            QMessageBox.warning(self, tr('训练草稿无法打开'), localize_message(str(exc)))
            return False
        try:
            self.store.record_opened(project_dir)
        except ProjectError as exc:
            QMessageBox.warning(self, tr('最近项目记录'), localize_message(str(exc)))
        self.overview.set_project(project_dir, config)
        self.pages.setCurrentWidget(self.training)
        self.recent_button.show()
        self.overview_button.setText(tr('项目概览'))
        self.overview_button.show()
        self.migration_button.setVisible(True)
        self.refresh_recent()
        return True

    def show_recent(self) -> None:
        if (self.training.dirty or self.training.audio_workspace.dirty) and not self.training.save_current():
            return
        self.pages.setCurrentWidget(self.landing)
        self.recent_button.hide()
        self.overview_button.hide()
        self.migration_button.setVisible(False)
        self.refresh_recent()

    def show_overview(self) -> None:
        if (self.training.dirty or self.training.audio_workspace.dirty) and not self.training.save_current():
            return
        self.pages.setCurrentWidget(self.overview)
        self.overview_button.setText(tr('返回训练'))

    def show_training(self) -> None:
        self.pages.setCurrentWidget(self.training)
        self.overview_button.setText(tr('项目概览'))
        self.overview_button.show()

    def _toggle_overview(self) -> None:
        if self.pages.currentWidget() is self.overview:
            self.show_training()
        else:
            self.show_overview()

    def open_wizard(self) -> None:
        if self.wizard is not None:
            return
        backdrop = self.base.grab()
        wizard = CreationWizard(backdrop, self.store, self.centralWidget(), self.animations_enabled)
        self.wizard = wizard
        wizard.dismissed.connect(self._hide_wizard)
        wizard.created.connect(self._wizard_created)
        self.layers.addWidget(wizard)
        self.base.setEnabled(False)
        wizard.show()
        wizard.raise_()

    def _hide_wizard(self) -> None:
        if self.wizard is None:
            return
        wizard = self.wizard
        self.wizard = None
        wizard.stop_animations()
        self.layers.removeWidget(wizard)
        wizard.hide()
        wizard.deleteLater()
        self.base.setEnabled(True)

    def _wizard_created(self, path: str) -> None:
        self._hide_wizard()
        self.open_project(Path(path))

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self.animations_enabled and self._fade is None:
            self.setWindowOpacity(.92)
            animation = QPropertyAnimation(self, b"windowOpacity", self)
            animation.setDuration(170)
            animation.setStartValue(.92)
            animation.setEndValue(1.0)
            animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._fade = animation
            animation.start()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._removal_busy:
            QMessageBox.information(self, tr('正在处理项目'), tr('请先完成或取消 Windows 回收站操作。'))
            event.ignore()
            return
        if self.wizard is not None and not self.wizard.confirm_close():
            event.ignore()
            return
        if not self.training.confirm_close():
            event.ignore()
            return
        self._hide_wizard()
        self.closed.emit()
        super().closeEvent(event)
