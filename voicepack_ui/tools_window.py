"""Project shell for the audio-only workbench; no training UI is constructed.

T6 第二批③拆壳（与 clip_tool_window 同法）：顶层窗壳只剩窗框、返回与标题；
打开项目、最近工具项目、新建项目、空态与工作台栈全部下沉到 `ToolsProjectPage`——
单窗口壳（StudioWindow 的「音频工具」路由页）与遗留双窗口形态共用同一份内容层，
业务调用链（项目身份核验、写保护、回收站边界）照原样保留。
"""
from voicepack_backend.ui_i18n import tr, localize_message
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QLabel, QMainWindow,
    QMenu, QMessageBox, QPushButton, QStackedLayout, QStackedWidget, QVBoxLayout, QWidget)

from voicepack_backend.export_settings import resolve_export_root, ensure_writable_directory
from voicepack_backend.project_paths import project_root_from_descriptor
from voicepack_backend.audio_export import get_export_record
from voicepack_ui.controls import warning_box
from voicepack_backend.project_store import ProjectStore
from voicepack_ui.tool_creation import ToolCreationWizard
from voicepack_ui.motion import animations_enabled as system_animations_enabled
from voicepack_ui import theme
from voicepack_ui.tools_workbench import ToolsWorkbench
from voicepack_ui.tools_controller import ToolsWorkspaceController


class ToolsProjectPage(QWidget):
    """工具项目内容层：打开/最近/新建 + 空态 ↔ `ToolsWorkbench`。

    只做容器与装配，不建训练 UI。宿主（窗壳或单窗口壳）负责顶层窗框、
    返回导航与标题；页面用 `project_opened` 把项目名报给宿主。
    """

    #: 打开（或新建后打开）了一个工具项目；携带项目名。
    project_opened = Signal(str)

    def __init__(self, store: ProjectStore, manager, parent=None, *, animate=None):
        super().__init__(parent)
        self.store, self.manager = store, manager
        self.animations_enabled = system_animations_enabled() if animate is None else animate
        self.wizard = None
        self.view = self.controller = None
        self.project = None
        # 向导是覆盖层（StackAll）：与原窗壳同构，向导盖在 base 上面而不是替换它。
        self.layers = QStackedLayout(self)
        self.layers.setContentsMargins(10, 8, 10, 8)
        self.layers.setStackingMode(QStackedLayout.StackingMode.StackAll)
        self.base = QWidget()
        self.layers.addWidget(self.base)
        layout = QVBoxLayout(self.base)
        layout.setContentsMargins(0, 0, 0, 0)
        header = QHBoxLayout()
        header.addStretch()
        self.open_button = QPushButton(tr('打开项目'))
        self.open_button.clicked.connect(self._choose_project)
        header.addWidget(self.open_button)
        self.recent = QPushButton(tr('最近工具项目'))
        self.recent_menu = QMenu(self.recent)
        self.recent_menu.aboutToShow.connect(self._recent_menu)
        self.recent.setMenu(self.recent_menu)
        header.addWidget(self.recent)
        self.create_button = QPushButton(tr('＋ 新建项目'))
        self.create_button.clicked.connect(self.open_wizard)
        header.addWidget(self.create_button)
        layout.addLayout(header)
        self.stack = QStackedWidget()
        empty = QWidget()
        empty_layout = QVBoxLayout(empty)
        empty_layout.addStretch()
        title = QLabel(tr('从一条音频开始制作'))
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        theme.apply_style(title, "font-size:%dpx;font-weight:600;" % theme.font_size("display"))
        empty_layout.addWidget(title)
        note = QLabel(tr('新建空战或陆战项目，选择触发后逐条拖入音频。\n无需模型、训练或说话人配置。'))
        note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        note.setWordWrap(True)
        empty_layout.addWidget(note)
        self.begin_button = QPushButton(tr('新建项目'))
        self.begin_button.clicked.connect(self.open_wizard)
        empty_layout.addWidget(self.begin_button, 0, Qt.AlignmentFlag.AlignCenter)
        empty_layout.addStretch()
        self.stack.addWidget(empty)
        layout.addWidget(self.stack, 1)

    def _recent_menu(self):
        self.recent_menu.clear()
        values = [entry for entry in self.store.list_recent_details(include_unavailable=True)
                  if entry.config.get("workflow") == "tools"]
        for entry in values:
            action = self.recent_menu.addAction(entry.config["name"])
            action.setToolTip(str(entry.path))
            action.triggered.connect(lambda _=False, path=entry.path: self.open_project(path))
        if not values:
            self.recent_menu.addAction(tr('暂无工具项目')).setEnabled(False)

    def open_wizard(self):
        if self.wizard is not None:
            return
        wizard = ToolCreationWizard(self.base.grab(), self.store, self,
                                    self.animations_enabled)
        self.wizard = wizard
        wizard.dismissed.connect(self._hide_wizard)
        wizard.created.connect(self._wizard_created)
        self.layers.addWidget(wizard)
        self.base.setEnabled(False)
        wizard.show()
        wizard.raise_()

    def _hide_wizard(self):
        if self.wizard is None:
            return
        wizard, self.wizard = self.wizard, None
        wizard.stop_animations()
        self.layers.removeWidget(wizard)
        wizard.hide()
        wizard.deleteLater()
        self.base.setEnabled(True)

    def _wizard_created(self, path):
        self._hide_wizard()
        self.open_project(Path(path))

    def _choose_project(self):
        value, _ = QFileDialog.getOpenFileName(self, tr('打开工具项目描述'), "", tr('项目描述 (project.json)'))
        if value:
            try:
                self.open_project(project_root_from_descriptor(value))
            except (OSError, ValueError) as exc:
                warning_box(self, tr('无法打开项目'), localize_message(str(exc)),
                            "确认所选文件是工具项目的 project.json 后重选。")

    def open_project(self, project):
        try:
            config = self.store.load_project(project)
            if config.get("workflow") != "tools":
                raise ValueError(tr('这是普通GSV项目，请通过首页“制作项目”打开；未改变项目。'))
            from voicepack_backend.project_access import assert_project_writable
            assert_project_writable(project)
            other = [path for path in self.store.locations_for_id(config["project_id"])
                     if path.resolve() != Path(project).resolve()]
            if other and QMessageBox.question(self, tr('同ID项目位置'),
                    tr('已记录其他位置：\n{locations}\n本次仅打开当前位置，不合并。继续？', locations='\n'.join(map(str, other))),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return False
            if not self._settle():
                return False
            from voicepack_backend import audio_state_migration
            audio_state_migration.ensure(project)
            previous = self.view
            view = ToolsWorkbench(manager=self.manager)
            owner = config["speakers"][0]["id"]
            view.set_context(project, config, config["project_id"], owner)
            controller = ToolsWorkspaceController(view, self.manager)
            self.view, self.controller = view, controller
            self.project = Path(project).resolve()
            self.stack.addWidget(view)
            self.stack.setCurrentWidget(view)
            controller.set_context(project, config, config["project_id"], owner)
            view.open_output_requested.connect(self.open_output)
            if hasattr(view, "locate_export_requested"):
                view.locate_export_requested.connect(self.locate_export)
            if hasattr(view, "apply_processing_requested"):
                view.apply_processing_requested.connect(controller.apply_processing_settings)
            if previous:
                self.stack.removeWidget(previous)
                previous.deleteLater()
            self.store.record_opened(project, config=config)
            self.project_opened.emit(config['name'])
            return True
        except (OSError, ValueError) as exc:
            warning_box(self, tr('无法打开工具项目'), localize_message(str(exc)),
                        "确认项目目录完整后，从「打开工具项目」重选。")
            return False

    def open_output(self):
        if not self.view:
            return
        try:
            root = resolve_export_root(self.project, self.view.export_settings_panel.snapshot())
            ensure_writable_directory(root)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(root)))
        except (OSError, ValueError) as exc:
            self.view.set_error(tr('无法打开成品目录：{value_1}', value_1=localize_message(str(exc))))

    def locate_export(self, identity=""):
        identity = identity or (self.view._active_slot if self.view else "")
        if not self.controller or not identity:
            return
        # Correctly named external products count too, even without a model
        # source or a software-published history entry for that slot.
        observed = getattr(self.view, "_completion_snapshot", {}).get("completed", {}).get(identity)
        if observed and self.view.config.get("category") == "land":
            path = Path(observed["path"])
            if not path.is_file():
                self.view.set_error(tr('当前成品已被移动，请检查导出目录；正在重新核验完成度。'))
                self.view.completion_monitor.refresh()
                return
            from PySide6.QtCore import QProcess
            QProcess.startDetached("explorer.exe", ["/select,", str(path)])
            return
        item = self.controller._item(identity)
        if not item:
            self.view.set_error(tr('当前槽位尚无已导出文件。'))
            return
        # Reading the lightweight index is immediate; filesystem/audio validation
        # remains in the existing playback/export controller, not a model task.
        record = get_export_record(self.project, item)
        path = Path((record or {}).get("audio_path", ""))
        if not record or not path.is_file():
            self.view.set_error(tr('当前正式导出文件不存在，请先导出或检查文件是否被移动。'))
            return
        from PySide6.QtCore import QProcess
        QProcess.startDetached("explorer.exe", ["/select,", str(path)])

    def _settle(self):
        # The workbench owns the whole close transaction. Closing its slot
        # controller first leaves the still-visible page dead if FMOD or a
        # settings write subsequently refuses the close.
        if self.view is not None:
            return self.view.shutdown()
        return self.controller is None or self.controller.shutdown()

    def confirm_leave(self) -> bool:
        """壳收编后的离开保护：向导确认 + 工作台/控制器收尾；被拦就停在原页。"""
        if self.wizard is not None and not self.wizard.confirm_close():
            return False
        if not self._settle():
            return False
        self._hide_wizard()
        return True


class ToolsProjectWindow(QMainWindow):
    closed = Signal()

    def __init__(self, store: ProjectStore, manager, parent=None, *, animate=None):
        super().__init__(parent)
        self.store, self.manager = store, manager
        self.animations_enabled = system_animations_enabled() if animate is None else animate
        self.setWindowTitle(tr('工具调用 · Vocalis Studio'))
        self.setMinimumSize(820, 620)
        self.resize(1240, 820)
        theme.apply_style(self, "QMainWindow{background:#faf9f6;} QLabel{color:#51463b;}")
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(10, 8, 10, 0)
        header = QHBoxLayout()
        back = QPushButton(tr('← 首页'))
        back.clicked.connect(self.close)
        header.addWidget(back)
        header.addWidget(QLabel(tr('工具调用')))
        header.addStretch()
        outer.addLayout(header)
        self.page = ToolsProjectPage(store, manager, central, animate=animate)
        self.page.project_opened.connect(self._project_opened)
        outer.addWidget(self.page, 1)

    def _project_opened(self, name: str) -> None:
        self.setWindowTitle(tr('{value_1} · 工具调用 · Vocalis Studio', value_1=name))

    # —— 兼容直通：原窗壳属性面（既有测试与 MainWindow._open_tools 按这些名字断言）——

    @property
    def base(self):
        return self.page.base

    @property
    def layers(self):
        return self.page.layers

    @property
    def stack(self):
        return self.page.stack

    @property
    def begin_button(self):
        return self.page.begin_button

    @property
    def create_button(self):
        return self.page.create_button

    @property
    def wizard(self):
        return self.page.wizard

    @property
    def view(self):
        return self.page.view

    @view.setter
    def view(self, value):
        self.page.view = value

    @property
    def controller(self):
        return self.page.controller

    @controller.setter
    def controller(self, value):
        self.page.controller = value

    @property
    def project(self):
        return self.page.project

    @project.setter
    def project(self, value):
        self.page.project = value

    def open_wizard(self):
        self.page.open_wizard()

    def open_project(self, project):
        return self.page.open_project(project)

    def open_output(self):
        self.page.open_output()

    def locate_export(self, identity=""):
        self.page.locate_export(identity)

    # 关闭事务只在内容层实现一次；窗壳按原单类名称直通，便于既有/上游测试
    # 以 ``ToolsProjectWindow._settle(host)`` 的鸭子类型方式断言（host 只需
    # 具备 view/controller 两个属性）。
    def _settle(self):
        return ToolsProjectPage._settle(self)

    def confirm_leave(self):
        if self.page.wizard is not None and not self.page.wizard.confirm_close():
            return False
        if not self._settle():
            return False
        self.page._hide_wizard()
        return True

    def closeEvent(self, event):
        if not self.page.confirm_leave():
            event.ignore()
            return
        event.accept()
        self.closed.emit()
