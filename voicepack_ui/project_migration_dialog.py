"""One checked plan, explicit copy confirmation, and recoverable publication."""

from voicepack_backend.ui_i18n import tr, localize_message
import threading
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QFileDialog, QPlainTextEdit, QMessageBox, QCheckBox)

from voicepack_ui import theme
from voicepack_backend.project_migration import (build_migration_plan, execute_migration,
    recover_published_migration, rollback_difference, restore_original, MARKER)
from voicepack_backend.storage import read_json
from voicepack_backend.compact_migration import (plan_compact, execute_compact_migration,
    MARKER as COMPACT_MARKER)
from voicepack_backend.project_paths import read_project_descriptor, compact_storage


class _Events(QObject):
    completed = Signal(object, str)
    progress = Signal(object)


class _Execute(QRunnable):
    def __init__(self, plan, stop, events):
        super().__init__()
        self.plan, self.stop, self.events = plan, stop, events

    def run(self):
        try:
            execute = execute_compact_migration if self.plan.get('kind') == 'compact-v1' else execute_migration
            result = execute(self.plan, cancelled=self.stop.is_set,
                                       progress=self.events.progress.emit, resume=True)
            self.events.completed.emit(result, "")
        except Exception as exc:
            self.events.completed.emit(None, localize_message(str(exc)))


class _Check(QRunnable):
    def __init__(self, source, target, stop, events, *, compact=False):
        super().__init__()
        self.source, self.target, self.stop, self.events = source, target, stop, events
        self.compact = compact

    def run(self):
        try:
            result = (plan_compact(self.source, cancelled=self.stop.is_set) if self.compact else
                build_migration_plan(self.source, self.target, cancelled=self.stop.is_set))
            self.events.completed.emit(result, "")
        except Exception as exc:
            self.events.completed.emit(None, localize_message(str(exc)))


class _Recovery(QRunnable):
    def __init__(self, journal, events, *, apply=False, stop=None):
        super().__init__()
        self.journal, self.events, self.apply, self.stop = journal, events, apply, stop

    def run(self):
        try:
            if self.apply:
                result = restore_original(self.journal, acknowledged_new_data=True,
                    cancelled=self.stop.is_set if self.stop else None)
                result.update(source=result['destination'], destination=result['source'], rollback=True)
            else:
                result = recover_published_migration(self.journal)
                result.update(rollback_review=True, difference=rollback_difference(self.journal))
            self.events.completed.emit(result, '')
        except Exception as exc:
            self.events.completed.emit(None, localize_message(str(exc)))


class ProjectMigrationDialog(QDialog):
    migrated = Signal(object)

    def __init__(self, source, parent=None, *, before_execute=None):
        super().__init__(parent)
        self.source = Path(source).resolve()
        self.setWindowTitle(tr('项目迁移检查'))
        self.resize(780, 560)
        theme.apply_style(self, "QDialog{background:white;color:#39342e} "
            "QDialog>QLabel{font-size:%dpx;} "
            "QPushButton{padding:%dpx %dpx;border:1px solid #e5ded6;border-radius:%dpx;"
            "background:white;font-size:%dpx;} "
            "QLineEdit,QPlainTextEdit{border:1px solid #e5ded6;border-radius:%dpx;"
            "padding:%dpx;background:white;font-size:%dpx;}"
            % (theme.font_size("body"), theme.space("s"), theme.space("l"),
               theme.radius("chip"), theme.font_size("body"), theme.radius("control"),
               theme.space("s"), theme.font_size("body")))
        self.stop = threading.Event()
        self.events = _Events()
        self.events.completed.connect(self._completed)
        self.events.progress.connect(self._progress)
        self.before_execute = before_execute
        self._executing = False
        self._checking = False
        self.plan = None
        layout = QVBoxLayout(self)
        title = QLabel(tr('规范化迁移 · 先检查清单'))
        theme.apply_style(title, "font-size:%dpx;font-weight:%d;color:#39342e"
            % (theme.font_size("page"), theme.font_weight("section")))
        layout.addWidget(title)
        origin = QLabel(tr('原项目：{value0}', value0=str(self.source)))
        origin.setWordWrap(True)
        layout.addWidget(origin)
        config = read_project_descriptor(self.source)
        self.compact = QCheckBox(tr('原位置精简目录（保留完整相邻备份）'))
        self.compact.setChecked(config.get('layout_version') == 2 and not compact_storage(descriptor=config))
        self.compact.setEnabled(not compact_storage(descriptor=config) and config.get('layout_version') == 2)
        self.compact.toggled.connect(self._mode_changed)
        layout.addWidget(self.compact)
        row = QHBoxLayout()
        self.target = QLineEdit(str(self.source.with_name(self.source.name + "_规范化")))
        self.choose = QPushButton(tr('更改'))
        self.choose.clicked.connect(self._choose)
        row.addWidget(self.target,1);row.addWidget(self.choose)
        layout.addLayout(row)
        self.status = QLabel(tr('本次检查只读取原项目，不搬移文件、不启动模型或音频处理。'))
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.report = QPlainTextEdit()
        self.report.setReadOnly(True)
        layout.addWidget(self.report,1)
        footer = QHBoxLayout()
        footer.addStretch()
        self.check = QPushButton(tr('检查清单'))
        theme.apply_style(self.check, "background:#e77926;color:white")
        self.check.clicked.connect(self._start)
        self.execute = QPushButton(tr('确认复制迁移'))
        self.execute.setEnabled(False)
        self.execute.clicked.connect(self._execute)
        self.resume = QPushButton(tr('恢复迁移'))
        self.resume.clicked.connect(self._resume)
        self.rollback = QPushButton(tr('恢复原位置'))
        self.rollback.clicked.connect(self._rollback)
        self.cancel = QPushButton(tr('关闭'))
        self.cancel.clicked.connect(self.reject)
        footer.addWidget(self.rollback);footer.addWidget(self.resume);footer.addWidget(self.check);footer.addWidget(self.execute);footer.addWidget(self.cancel)
        layout.addLayout(footer)
        self._mode_changed()

    def _mode_changed(self, _checked=False):
        if self._checking:
            return
        compact = self.compact.isChecked()
        self.plan = None
        self.execute.setEnabled(False)
        self.execute.setText(tr('确认备份并精简') if compact else tr('确认复制迁移'))
        self.target.setText(str(self.source if compact else self.source.with_name(self.source.name + '_规范化')))
        self.target.setReadOnly(compact)
        self.choose.setEnabled(not compact)

    def _choose(self):
        parent = QFileDialog.getExistingDirectory(self,tr('选择目标父目录'),str(self.source.parent))
        if parent:
            self.target.setText(str(Path(parent)/(self.source.name+"_规范化")))

    def _start(self):
        if self._checking:
            return
        self._checking = True
        self.plan = None
        self.execute.setEnabled(False)
        self.stop.clear()
        self.target.setEnabled(False);self.choose.setEnabled(False);self.check.setEnabled(False)
        self.compact.setEnabled(False)
        self.status.setText(tr('正在读取文件及归属记录…'))
        QThreadPool.globalInstance().start(_Check(self.source,Path(self.target.text()),self.stop,self.events,
            compact=self.compact.isChecked()))

    def _completed(self, plan, error):
        was_executing = self._executing
        self._executing = False
        self._checking = False
        # Descriptor refresh is ancillary: a vanished/unreadable source must
        # not replace the worker's original error or suppress a published or
        # recovered result. Recovery controls remain usable without this read.
        source_error = ""
        try:
            current_config = read_project_descriptor(self.source)
            can_compact = current_config.get('layout_version') == 2 and not compact_storage(descriptor=current_config)
        except (OSError, ValueError) as exc:
            source_error = tr('原项目当前不可读取：{value0}。请恢复原位置后重新检查。', value0=localize_message(str(exc)))
            can_compact = False
        source_available = not source_error
        self.target.setEnabled(source_available)
        self.check.setEnabled(source_available)
        self.compact.setEnabled(source_available and can_compact)
        self.choose.setEnabled(source_available and not self.compact.isChecked())
        for control in (self.target, self.check, self.compact, self.choose, self.execute):
            control.setToolTip(source_error)
        if not source_available:
            self.execute.setEnabled(False)
        self.resume.setEnabled(True)
        self.rollback.setEnabled(True)
        self.cancel.setText(tr('关闭'))
        if was_executing:
            self.execute.setEnabled(source_available and self.plan is not None)
            if error:
                self.status.setText(tr('迁移未完成：{value0}。原目录保留，可按原清单恢复。', value0=localize_message(error)))
            elif plan:
                self.status.setText(tr('校验与发布完成，正在更新项目索引…'))
                self.execute.setEnabled(False)
                self.migrated.emit(plan)
            return
        if self.stop.is_set():
            return
        if error:
            # 「原因 + 下一步」：error 是后台抛出的人话原因，正文再给一条现在能做的动作。
            self.status.setText("检查失败：" + localize_message(error) + "。原项目未被改动；请修正后重新「检查清单」。")
            return
        if plan.get('rollback_review'):
            difference = plan['difference']
            kinds = {'added': tr('新增'), 'changed': tr('改变'), 'missing': tr('缺失')}
            self.report.setPlainText('\n'.join(kinds.get(kind, kind) + ': ' + name for kind, names in difference.items() for name in names))
            if QMessageBox.question(self, tr('恢复原位置'),
                    tr('恢复：{path}\n当前目标和全部新增成果继续保留，不合并、不删除。\n新增 {added}，改变 {changed}，缺失 {missing}。\n确认已查看差异并选择原位置？',
                       path=plan['source'], added=len(difference['added']), changed=len(difference['changed']), missing=len(difference['missing'])),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
                self._executing = self._checking = True
                self.check.setEnabled(False); self.execute.setEnabled(False)
                self.resume.setEnabled(False); self.rollback.setEnabled(False)
                QThreadPool.globalInstance().start(_Recovery(plan['journal'], self.events, apply=True, stop=self.stop))
            return
        self.plan = plan
        self.compact.blockSignals(True)
        self.compact.setChecked(plan.get('kind') == 'compact-v1')
        self.compact.blockSignals(False)
        self.target.setReadOnly(self.compact.isChecked())
        self.choose.setEnabled(source_available and not self.compact.isChecked())
        self.execute.setText(tr('确认备份并精简') if self.compact.isChecked() else tr('确认复制迁移'))
        issues = plan['diagnostics']
        self.execute.setEnabled(source_available and not any(row.get('blocking') for row in issues))
        self.status.setText(source_error or tr('检查完成：{count} 个文件，{size:.2f} MiB。请核对清单后确认；复制并验证通过后才切换。',
                               count=plan['file_count'], size=plan['total_bytes']/1024**2))
        lines = [tr('项目 ID：{value0}', value0=plan['project_id']),tr('目标：{value0}', value0=plan['destination']),
                 tr('原目录保留；外部引用不复制；未知文件保留原相对路径记录。'), "", tr('需要核对：')]
        if plan.get('kind') == 'compact-v1':
            lines.insert(2, tr('完整备份：{value0}', value0=plan['backup']))
        lines += ["%s  %s" % (row['path'], localize_message(row['reason'])) for row in issues]
        lines += ["", tr('旧路径 → 规范路径：')]
        lines += ["%s → %s [%s]" % (row['source'],row['destination'],row['role']) for row in plan['files']]
        self.report.setPlainText("\n".join(lines))

    def _progress(self, event):
        self.status.setText("%s %s/%s  %s" % (localize_message(event.get('stage','')), event.get('completed',''),
            event.get('total',''), event.get('path','')))

    def _execute(self):
        if self._checking or not self.plan:
            return
        if Path(self.target.text()).resolve() != Path(self.plan['destination']):
            self.status.setText(tr('目标已修改，请重新检查清单。'))
            return
        if self.before_execute and not self.before_execute():
            self.status.setText(tr('项目仍有任务、文件操作或会话正在退出。请等待完成后重试；未强制终止任务。'))
            return
        message = (tr('原位置：\n{value0}\n完整备份：\n{value1}\n\n复制与只读试开通过后替换原位置；备份不删除。是否执行？', value0=self.plan['destination'], value1=self.plan['backup']) if self.plan.get('kind') == 'compact-v1' else
            tr('将复制到：\n{value0}\n\n原目录保留。目标校验通过后切换，原目录暂停写入以防分叉。是否执行？', value0=self.plan['destination']))
        if QMessageBox.question(self, tr('确认目录迁移'), message,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self._executing = self._checking = True
        self.stop.clear()
        self.target.setEnabled(False);self.choose.setEnabled(False);self.check.setEnabled(False)
        self.compact.setEnabled(False)
        self.execute.setEnabled(False);self.resume.setEnabled(False);self.rollback.setEnabled(False);self.cancel.setText(tr('取消迁移'))
        QThreadPool.globalInstance().start(_Execute(self.plan,self.stop,self.events))

    def _resume(self, filename=None):
        if self._checking:
            return
        if not filename:
            filename, _ = QFileDialog.getOpenFileName(self,tr('选择迁移清单或恢复记录'),str(self.source.parent),tr('迁移记录 (*.json)'))
        if not filename:
            return
        try:
            path = Path(filename)
            data = read_json(path)
            if Path(data.get('source','')).resolve() != self.source:
                raise ValueError(tr('恢复记录不属于当前项目'))
            if path.name in (MARKER, COMPACT_MARKER) and data.get('status') in ('publishing','published_index_pending','completed','ready_to_publish'):
                if self.before_execute and not self.before_execute():
                    self.status.setText(tr('项目仍在使用，请等待任务和会话退出后恢复索引。'))
                    return
                self.migrated.emit(recover_published_migration(path))
                return
            plan = read_json(path.parent/'plan.json') if path.name in (MARKER, COMPACT_MARKER) else data
            self.target.setText(plan['destination'])
            self._completed(plan, "")
        except (OSError, ValueError, KeyError) as exc:
            self.status.setText(tr('恢复记录不可用：{value0}', value0=localize_message(str(exc))))

    def _rollback(self):
        if self._checking:
            return
        if self.before_execute and not self.before_execute():
            self.status.setText(tr('项目仍在使用，请等待任务和会话退出。'))
            return
        filename, _ = QFileDialog.getOpenFileName(self, tr('选择已完成迁移的恢复记录'), str(self.source.parent), tr('迁移记录 (*.json)'))
        if not filename:
            return
        try:
            data = read_json(filename)
            if Path(data['destination']).resolve() != self.source:
                raise ValueError(tr('当前项目不是此记录的迁移目标'))
        except (OSError, ValueError, KeyError) as exc:
            self.status.setText(localize_message(str(exc))); return
        self._checking = True
        self.stop.clear()
        self.check.setEnabled(False); self.execute.setEnabled(False)
        self.resume.setEnabled(False); self.rollback.setEnabled(False)
        self.status.setText(tr('正在核对迁移后新增和修改的成果…'))
        QThreadPool.globalInstance().start(_Recovery(filename, self.events))

    def reject(self):
        self.stop.set()
        if self._checking:
            self.status.setText(tr('正在安全停止，保留原项目和已校验的暂存文件…'))
            return
        super().reject()

    def closeEvent(self,event):
        self.stop.set()
        if self._checking:
            event.ignore()
            return
        super().closeEvent(event)
