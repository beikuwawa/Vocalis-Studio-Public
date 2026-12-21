"""Small optional-component view over the existing installer/file task pool."""
from __future__ import annotations
from voicepack_backend.ui_i18n import tr, localize_message

import threading
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, Slot
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QInputDialog)

from voicepack_backend import tool_packages as packages
from voicepack_backend.tool_paths import get_tool_paths
from voicepack_ui import theme


class _Signals(QObject):
    finished = Signal(object, str)
    progress = Signal(object)


class _FileOperation(QRunnable):
    def __init__(self, function, signals):
        super().__init__()
        self.function, self.signals = function, signals

    def run(self):
        try:
            result, error = self.function(), ""
        except packages.ToolPackageConflict as exc:
            result, error = {"same_version_conflict": exc.versions}, ""
        except Exception as exc:
            result, error = None, str(exc)
        try:
            self.signals.finished.emit(result, error)
        except RuntimeError:
            pass


class ToolPackagesDialog(QDialog):
    """No dynamic imports from a package and no model/installation subprocess."""
    changed = Signal()

    def __init__(self, parent=None, *, manager=None, paths=None, trusted_sources=None):
        super().__init__(parent)
        self.paths = paths or get_tool_paths()
        self.trust = trusted_sources if trusted_sources is not None else self.paths.tool_trust_path
        self.manager = manager
        self._busy = self._close_when_done = False
        self._cancel = threading.Event()
        self._report = None
        self._completion = None
        self._signals = _Signals(self)
        self._signals.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        self._signals.progress.connect(self._progress, Qt.ConnectionType.QueuedConnection)
        self.setWindowTitle(tr('可选工具包'))
        self.setMinimumSize(580, 390)
        self.resize(720, 480)
        self.setAcceptDrops(True)
        theme.apply_style(self,
            "QDialog{background:#FAF9F6} QLabel{color:#514A43} "
            "QPushButton{padding:7px 12px;border:1px solid #E5DED6;border-radius:7px;background:white} "
            "QPushButton#primary{background:#E77926;color:white;border:0} "
            "QTreeWidget{background:white;border:1px solid #EBE5DE;border-radius:%dpx} "
            "QHeaderView{background:transparent;border:0} "
            "QHeaderView::section{background:#FAF9F6;color:#716B65;border:0;"
            "border-bottom:1px solid #EBE5DE;padding:4px 8px} "
            "QHeaderView::section:first{border-top-left-radius:%dpx} "
            "QHeaderView::section:last{border-top-right-radius:%dpx}"
            % ((theme.radius("control"),) * 3))
        body = QVBoxLayout(self)
        body.setContentsMargins(20, 18, 20, 18)
        heading = QLabel(tr('GSV是可选能力'))
        heading.setStyleSheet("font-size:20px;font-weight:700")
        body.addWidget(heading)
        note = QLabel(tr('训练、单条推理和ASR由独立组件提供；未安装时仍可管理台词及已有音轨。\n拖入规范ZIP或选择文件。检查不会执行包内代码；普通官方压缩包不能直接导入。'))
        note.setWordWrap(True)
        body.addWidget(note)
        top = QHBoxLayout()
        self.choose_button = QPushButton(tr('选择组件包…'))
        self.choose_button.clicked.connect(self.choose_archive)
        top.addWidget(self.choose_button)
        self.install_button = QPushButton(tr('确认安装'))
        self.install_button.setObjectName("primary")
        self.install_button.clicked.connect(self.install_selected)
        self.install_button.setEnabled(False)
        top.addWidget(self.install_button)
        top.addStretch()
        body.addLayout(top)
        self.archive_label = QLabel(tr('尚未选择组件包'))
        self.archive_label.setWordWrap(True)
        body.addWidget(self.archive_label)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([tr('已注册版本'), tr('状态'), tr('能力')])
        self.tree.setRootIsDecorated(False)
        self.tree.setColumnWidth(0, 220)
        body.addWidget(self.tree, 1)
        actions = QHBoxLayout()
        self.activate_button = QPushButton(tr('使用此版本'))
        self.activate_button.clicked.connect(self.activate_selected)
        self.disable_button = QPushButton(tr('禁用'))
        self.disable_button.clicked.connect(self.disable_selected)
        self.uninstall_button = QPushButton(tr('卸载'))
        self.uninstall_button.clicked.connect(self.uninstall_selected)
        self.recover_button = QPushButton(tr('恢复中断…'))
        self.recover_button.clicked.connect(self.recover)
        for button in (self.activate_button, self.disable_button, self.uninstall_button, self.recover_button):
            actions.addWidget(button)
        actions.addStretch()
        body.addLayout(actions)
        self.status = QLabel(tr('来源信任与文件完整性分别检查；自带hash不等于可信发行者。'))
        self.status.setWordWrap(True)
        body.addWidget(self.status)
        footer = QHBoxLayout()
        footer.addStretch()
        self.cancel_button = QPushButton(tr('取消处理'))
        self.cancel_button.clicked.connect(self._cancel.set)
        self.cancel_button.hide()
        footer.addWidget(self.cancel_button)
        self.close_button = QPushButton(tr('关闭'))
        self.close_button.clicked.connect(self.close)
        footer.addWidget(self.close_button)
        body.addLayout(footer)
        self.refresh()

    def _in_use(self, *_):
        inventory = getattr(QApplication.instance(), "_voicewt_device_inventory", None)
        if inventory is not None and inventory.process is not None:
            return True
        return bool(self.manager is not None and (self.manager.has_active()
            or getattr(self.manager, "has_live_session", lambda: False)()))

    def _guard_idle(self):
        if self.manager is None:
            self.status.setText(tr('安装器仅做静态检查。请启动主程序，在“可选工具包”中确认安装或切换，以核对任务和会话状态。'))
            return False
        if self.manager is not None and getattr(self.manager, "_component_operation", False):
            self.status.setText(tr('另一个组件操作尚未完成，请等待后重试。'))
            return False
        if self._in_use():
            self.status.setText(tr('组件仍有任务／推理会话。请先完成任务并使用原“释放”入口，再更改组件。'))
            return False
        return True

    def refresh(self):
        self.tree.clear()
        try:
            data = packages.read_registered_tools(self.paths.packages_root,
                trusted_sources=self.trust, verify_files=False)
            for identifier, tool in data["tools"].items():
                for package_id, value in tool["installed_versions"].items():
                    active = package_id == tool.get("active")
                    state = tr('当前 · 执行前预检') if active and tool["enabled"] else tr('已禁用') if active else tr('保留版本')
                    if value.get("uninstalled_at"):
                        state = tr('已卸载 · 文件保留')
                    row = QTreeWidgetItem([value["version"], state, "、".join(tool.get("capabilities", []))])
                    row.setData(0, Qt.ItemDataRole.UserRole, (identifier, package_id))
                    row.setToolTip(0, tool.get("reason", ""))
                    self.tree.addTopLevelItem(row)
        except (OSError, ValueError, TypeError) as exc:
            self.status.setText(tr('注册记录不可用：{value_1}', value_1=localize_message(str(exc))))

    def choose_archive(self):
        path, _ = QFileDialog.getOpenFileName(self, tr('选择Vocalis适配组件包'), "", tr('规范组件包 (*.zip)'))
        if path:
            self.inspect_archive(path)

    def inspect_archive(self, path):
        if self._busy:
            return
        packages.close_inspection(self._report)
        self._report = None
        self.install_button.setEnabled(False)
        self.archive_label.setText(tr('{value_1} · 静态检查中…', value_1=Path(path).name))
        self.archive_label.setToolTip(str(path))
        self._start(lambda: packages.inspect_package(path, trusted_sources=self.trust,
            cancel=self._cancel.is_set, progress=self._signals.progress.emit), self._inspected)

    def _inspected(self, result):
        self._report = result
        manifest = result["manifest"]
        publisher = (result.get("trust") or {}).get("publisher", tr('未确认来源'))
        self.archive_label.setText("%s · %s · %s" % (manifest["name"], manifest["version"], publisher))
        self.status.setText(tr('{value_1}{value_2}', value_1=localize_message(result['reason']), value_2=tr('；%s个文件，解包%s字节。') % (result['file_count'], result['total_bytes'])))
        self.install_button.setEnabled(bool(result["installable"]) and self.manager is not None)
        if self.manager is None:
            self.status.setText(tr('{value_1} 安装器仅静态检查；请在主程序确认安装。', value_1=self.status.text()))

    def install_selected(self):
        if not self._report or not self._report.get("installable") or not self._guard_idle():
            return
        report = self._report
        answer = QMessageBox.question(self, tr('安装可选组件'), tr('来源及完整性检查已通过。安装并注册 %s %s？\n旧版本和项目模型均保留。') %
            (report["manifest"]["name"], report["manifest"]["version"]),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes:
            self._install_report(report)

    def _install_report(self, report, *, force=False):
        self._start(lambda: packages.install_package(report["archive"], self.paths.packages_root,
            confirmed=True, trusted_sources=self.trust, cancel=self._cancel.is_set,
            progress=self._signals.progress.emit, in_use=self._in_use, inspection=report, force=force),
            lambda result: self._installation_finished(result, lambda: self._install_report(report, force=True)),
            mutating=True)

    def _installation_finished(self, result, confirmed_retry):
        if "same_version_conflict" not in result:
            self._changed(result)
            return
        if self._close_when_done:
            return
        answer = QMessageBox.question(self, tr('确认替换同版本内容'),
            tr('此版本已安装不同内容。新包仍须通过当前外部可信来源校验。\n是否切换到本次检查的新内容？旧组件文件和回退版本均保留。'),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes:
            confirmed_retry()
        else:
            self.status.setText(tr('已取消同版本替换；旧组件及注册保持不变。'))

    def _selection(self):
        row = self.tree.currentItem()
        if row is None:
            self.status.setText(tr('请先选择已注册版本。'))
            return None
        return row.data(0, Qt.ItemDataRole.UserRole)

    def activate_selected(self):
        selected = self._selection()
        if selected and self._guard_idle():
            self._start(lambda: packages.select_tool_version(self.paths.packages_root, *selected,
                trusted_sources=self.trust, in_use=self._in_use), self._changed, mutating=True)

    def disable_selected(self):
        selected = self._selection()
        if selected and self._guard_idle():
            self._start(lambda: packages.set_tool_enabled(self.paths.packages_root, selected[0], False,
                trusted_sources=self.trust, in_use=self._in_use), self._changed, mutating=True)

    def uninstall_selected(self):
        selected = self._selection()
        if not selected or not self._guard_idle():
            return
        if QMessageBox.question(self, tr('卸载组件'), tr('停止使用此版本？\n组件文件保留以便回退；项目、模型和音频不删除。'),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self._start(lambda: packages.uninstall_tool_version(self.paths.packages_root, *selected,
                confirmed=True, in_use=self._in_use), self._changed, mutating=True)

    def recover(self):
        if not self._guard_idle():
            return
        try:
            identifiers = [row["transaction_id"] for row in packages.read_installation_journals(self.paths.packages_root)
                           if row.get("state") != "complete"]
        except (OSError, ValueError, TypeError) as exc:
            self.status.setText(tr('安装记录不可用：{value_1}', value_1=localize_message(str(exc))))
            return
        if not identifiers:
            self.status.setText(tr('没有可恢复的安装记录。'))
            return
        identifier, accepted = QInputDialog.getItem(self, tr('恢复组件安装'), tr('选择安装记录'), identifiers, 0, False)
        if accepted:
            self._recover_identifier(identifier)

    def _recover_identifier(self, identifier, *, force=False):
        self._start(lambda: packages.recover_installation(self.paths.packages_root, identifier,
            confirmed=True, trusted_sources=self.trust, cancel=self._cancel.is_set,
            progress=self._signals.progress.emit, in_use=self._in_use, force=force),
            lambda result: self._installation_finished(result, lambda: self._recover_identifier(identifier, force=True)),
            mutating=True)

    def _changed(self, _result):
        self.status.setText(tr('组件记录已更新；后续模型任务使用新选择，已有项目成果保持原样。'))
        self.refresh()
        self.changed.emit()

    def _start(self, function, completion, *, mutating=False):
        if self._busy:
            return
        if mutating and not self._guard_idle():
            return
        self._busy, self._completion = True, completion
        if mutating and self.manager is not None:
            self.manager._component_operation = self
            # A prewarm prepared for the former component must not run after
            # registration changes. Only a later page/request may resubmit it.
            resident = getattr(self.manager, "_resident", None)
            if resident is not None:
                resident.pending_warm = None
        self._cancel.clear()
        for button in (self.choose_button, self.install_button, self.activate_button, self.disable_button,
                       self.uninstall_button, self.recover_button):
            button.setEnabled(False)
        self.cancel_button.show()
        QThreadPool.globalInstance().start(_FileOperation(function, self._signals))

    @Slot(object, str)
    def _finished(self, result, error):
        completion, self._completion = self._completion, None
        self._busy = False
        if self.manager is not None and getattr(self.manager, "_component_operation", None) is self:
            self.manager._component_operation = False
        self.cancel_button.hide()
        for button in (self.choose_button, self.activate_button, self.disable_button, self.uninstall_button, self.recover_button):
            button.setEnabled(True)
        if error:
            self.status.setText(localize_message(error))
        elif completion:
            try:
                completion(result)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self.status.setText(tr('组件结果无法读取：{value_1}', value_1=localize_message(str(exc))))
        self.install_button.setEnabled(not self._busy and bool(self._report and self._report.get("installable"))
                                       and self.manager is not None)
        if self._close_when_done:
            self.close()

    @Slot(object)
    def _progress(self, event):
        labels = {"checking_archive": tr('校验中'), "checked": tr('校验完成'), "extracting": tr('解压中'),
                  "checking_existing": tr('校验已发布内容'), "complete": tr('完成')}
        self.status.setText(tr('组件检查／安装 · {value_1}{value_2}', value_1=labels.get(event.get('phase'), str(event.get('phase', ''))), value_2=tr(' · %s / %s 字节') % (event['current_bytes'], event['total_bytes']) if 'total_bytes' in event else ''))

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if not self._busy and len(urls) == 1 and urls[0].isLocalFile() and Path(urls[0].toLocalFile()).suffix.lower() == ".zip":
            event.acceptProposedAction()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if not self._busy and len(urls) == 1 and urls[0].isLocalFile():
            event.acceptProposedAction()
            self.inspect_archive(urls[0].toLocalFile())

    def closeEvent(self, event):
        if self._busy:
            self._close_when_done = True
            self._cancel.set()
            self.status.setText(tr('正在取消组件文件处理；旧版本保持可用。'))
            event.ignore()
            return
        packages.close_inspection(self._report)
        self._report = None
        super().closeEvent(event)

    def reject(self):
        # Esc uses reject(), not necessarily closeEvent(). Keep QObject signals
        # and the manager barrier alive until the file worker really finishes.
        if self._busy:
            self._close_when_done = True
            self._cancel.set()
            self.status.setText(tr('正在取消组件文件处理，请稍候。'))
            return
        packages.close_inspection(self._report)
        self._report = None
        super().reject()

    def done(self, result):
        if self._busy:
            self._close_when_done = True
            self._cancel.set()
            return
        packages.close_inspection(self._report)
        self._report = None
        super().done(result)
