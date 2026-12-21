"""Read-only component information and defaults for future training profiles.

Uses SettingsWindow's small file-job runner and the existing package manager;
opening this page never discovers devices or executes a model.
"""
from __future__ import annotations

import copy
from pathlib import Path

from PySide6.QtCore import QThreadPool, Qt, Signal
from PySide6.QtWidgets import (QApplication, QFormLayout, QFrame, QHBoxLayout,
    QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from voicepack_backend.component_overview import (DirectorySizeCache,
    collect_tool_overview, model_version_overview)
from voicepack_backend.training_presets import (PRESET_VERSIONS,
    preset_parameter_definitions, program_training_defaults, recommended_batch,
    training_preset)
from voicepack_backend.ui_i18n import tr, localize_message
from .controls import ScrollSafeComboBox, ScrollSafeSpinBox, WrappingPathLabel


def size_text(value):
    if value is None:
        return tr('未知')
    size = float(value)
    for unit in ('B', 'KiB', 'MiB', 'GiB', 'TiB'):
        if size < 1024 or unit == 'TiB':
            return f'{size:.2f} {unit}'
        size /= 1024


def _label(text='', *, role='', parent=None):
    label = QLabel(text, parent)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setMinimumWidth(0)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    if role:
        label.setObjectName(role)
    return label


class ToolsComponentsPage(QWidget):
    saved = Signal(object)
    save_failed = Signal()
    saving_changed = Signal(bool)

    def __init__(self, parent=None, *, store, job_factory, project_store=None,
                 project_context=None, manager=None, paths=None,
                 overview_provider=None, versions_provider=None, size_cache=None):
        super().__init__(parent)
        self.store, self.job_factory = store, job_factory
        self.project_store, self.project_context = project_store, project_context
        self.manager, self.paths = manager, paths
        self.overview_provider = overview_provider or collect_tool_overview
        self.versions_provider = versions_provider or model_version_overview
        self.size_cache = size_cache or DirectorySizeCache()
        self._document = None
        self._baseline, self._jobs = {}, {}
        self._active, self._closed, self._filling, self.saving = False, False, False, False
        self._size_token = ''
        self._project_generation = 0
        self._build()

    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll)
        holder = QWidget()
        centered = QHBoxLayout(holder)
        centered.setContentsMargins(24, 24, 24, 20)
        self.content = QWidget()
        self.content.setMaximumWidth(680)
        self.content.setMinimumWidth(0)
        self.content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        centered.addWidget(self.content, 1)
        body = QVBoxLayout(self.content)
        body.setContentsMargins(0, 0, 12, 0)
        body.setSpacing(18)
        body.addWidget(_label(tr('工具与组件'), role='generalPageTitle'))
        body.addWidget(_label(tr('查看本机组件与项目占用，设置新训练配置的默认参数。'), role='generalSubtitle'))
        self.sections = []

        section, layout = self._section(tr('工具包'))
        body.addWidget(section)
        actions = QHBoxLayout()
        self.tools_refresh_button = QPushButton(tr('刷新'))
        self.tools_refresh_button.clicked.connect(self.refresh_tools)
        self.manage_button = QPushButton(tr('管理工具包'))
        self.manage_button.clicked.connect(self.manage_tools)
        actions.addWidget(self.tools_refresh_button)
        actions.addStretch()
        actions.addWidget(self.manage_button)
        layout.addLayout(actions)
        layout.addWidget(_label(tr('卸载仅移除注册记录，文件仍保留，不会释放磁盘空间。'), role='generalSubtitle'))
        self.tool_rows = QVBoxLayout()
        self.tool_rows.setSpacing(12)
        layout.addLayout(self.tool_rows)
        self.tools_status = _label(tr('打开此页后读取组件信息。'), role='profileStatus')
        layout.addWidget(self.tools_status)

        section, layout = self._section(tr('当前项目占用'))
        body.addWidget(section)
        self.project_combo = ScrollSafeComboBox()
        self.project_combo.addItem(tr('未选择项目'), None)
        self.project_combo.setMinimumWidth(0)
        self.project_combo.setSizeAdjustPolicy(ScrollSafeComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.project_combo.setMinimumContentsLength(8)
        self.project_combo.currentIndexChanged.connect(self._project_changed)
        layout.addWidget(self.project_combo)
        self.project_path = WrappingPathLabel('')
        self.project_path.setWordWrap(True)
        self.project_path.setMinimumWidth(0)
        self.project_path.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.project_path)
        self.project_status = _label(tr('未选择项目'), role='profileStatus')
        layout.addWidget(self.project_status)
        row = QHBoxLayout()
        self.refresh_project_button = QPushButton(tr('刷新统计'))
        self.refresh_project_button.clicked.connect(lambda: self.measure_project(force=True))
        self.cancel_project_button = QPushButton(tr('取消'))
        self.cancel_project_button.clicked.connect(self.cancel_project)
        self.refresh_project_button.setEnabled(False)
        self.cancel_project_button.setEnabled(False)
        row.addWidget(self.refresh_project_button)
        row.addWidget(self.cancel_project_button)
        row.addStretch()
        layout.addLayout(row)
        layout.addWidget(_label(tr('只统计文件逻辑大小；不读取音频或模型内容，不清理、不迁移。'), role='generalSubtitle'))

        section, layout = self._section(tr('全局默认训练预设'))
        body.addWidget(section)
        layout.addWidget(_label(tr('仅用于之后新建的训练配置；已有配置、打开的草稿和任务保持原值。'), role='generalSubtitle'))
        self.preset_form = QWidget()
        preset_layout = QVBoxLayout(self.preset_form)
        preset_layout.setContentsMargins(0, 0, 0, 0)
        preset_layout.setSpacing(18)
        self.preset_controls, self.recommendations = {}, {}
        for version in PRESET_VERSIONS:
            group = QWidget()
            fields = QVBoxLayout(group)
            fields.setContentsMargins(0, 0, 0, 0)
            heading = QHBoxLayout()
            heading.addWidget(_label(version, role='profileFieldTitle'), 1)
            reset = QPushButton(tr('恢复此版本默认值'))
            reset.clicked.connect(lambda _checked=False, v=version: self.reset_version(v))
            heading.addWidget(reset)
            fields.addLayout(heading)
            self.preset_controls[version] = {}
            definitions = preset_parameter_definitions(version)
            for stage, title in (('gpt', 'GPT'), ('sovits', 'SoVITS')):
                fields.addWidget(_label(title, role='profileFieldTitle'))
                form = QFormLayout()
                form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
                form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
                for key, caption in ((stage + '_epochs', '训练轮数'),
                                     (stage + '_save_every', '保存间隔（轮）'),
                                     ('batch_' + stage, '批大小')):
                    definition = definitions[key]
                    spin = ScrollSafeSpinBox()
                    spin.setRange(0 if definition['automatic'] else definition['minimum'], definition['maximum'])
                    if definition['automatic']:
                        spin.setSpecialValueText(tr('自动'))
                    spin.valueChanged.connect(self._changed)
                    self.preset_controls[version][key] = spin
                    caption_label = _label(tr(caption))
                    caption_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
                    form.addRow(caption_label, spin)
                fields.addLayout(form)
            recommendation = _label('', role='generalSubtitle')
            self.recommendations[version] = recommendation
            fields.addWidget(recommendation)
            preset_layout.addWidget(group)
        layout.addWidget(self.preset_form)
        self.status = _label('', role='profileStatus')
        layout.addWidget(self.status)
        footer = QHBoxLayout()
        footer.addStretch()
        self.save_button = QPushButton(tr('保存'))
        self.save_button.setMinimumWidth(92)
        self.save_button.setProperty('uiRole', 'primary')
        self.save_button.clicked.connect(self.save)
        footer.addWidget(self.save_button)
        layout.addLayout(footer)
        self.preset_form.setEnabled(False)
        self.save_button.setEnabled(False)

        section, layout = self._section(tr('可用模型版本'))
        body.addWidget(section)
        layout.addWidget(_label(tr('以下为当前组件声明的训练／推理能力及必要资源状态，不代表已完成实机验收。'), role='generalSubtitle'))
        self.model_rows = QVBoxLayout()
        layout.addLayout(self.model_rows)
        self.model_status = _label('', role='profileStatus')
        layout.addWidget(self.model_status)
        body.addStretch()
        self.scroll.setWidget(holder)

    def _section(self, title):
        widget = QFrame()
        widget.setObjectName('componentsSection')
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 10, 0, 10)
        layout.setSpacing(9)
        layout.addWidget(_label(title, role='profileSectionTitle'))
        self.sections.append(widget)
        return widget, layout

    def set_document(self, document, *, preserve_draft=True):
        dirty = self.is_dirty()
        self._document = copy.deepcopy(document)
        self._baseline = {v: training_preset(v, document) for v in PRESET_VERSIONS}
        if not preserve_draft or not dirty:
            self._fill(self._baseline)
        self._refresh_save()

    def _fill(self, values):
        self._filling = True
        try:
            for version, controls in self.preset_controls.items():
                for key, spin in controls.items():
                    spin.setValue(values[version][key] or 0)
        finally:
            self._filling = False

    def presets(self):
        return {v: {key: (None if key.startswith('batch_') and spin.value() == 0 else spin.value())
                    for key, spin in controls.items()} for v, controls in self.preset_controls.items()}

    def is_dirty(self):
        return self._document is not None and self.presets() != self._baseline

    def _changed(self, *_args):
        if not self._filling:
            self.status.setText(tr('有未保存的修改') if self.is_dirty() else '')
            self._refresh_save()

    def _refresh_save(self):
        self.preset_form.setEnabled(self._document is not None and not self.saving)
        self.save_button.setEnabled(self._document is not None and not self.saving and self.is_dirty())

    def reset_version(self, version):
        if self.saving or self._document is None:
            return
        values = self.presets()
        values[version] = program_training_defaults(version)
        self._fill(values)
        self._changed()

    def _run(self, kind, function, callback):
        if self._closed:
            return ''
        job = self.job_factory(kind, None)
        job.function = lambda: function(job.cancelled)
        self._jobs[job.token] = (job, callback)
        job.signals.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        QThreadPool.globalInstance().start(job)
        return job.token

    def _finished(self, token, _kind, result, error):
        entry = self._jobs.pop(token, None)
        if entry is not None and not self._closed:
            entry[1](result, error)

    def save(self, _checked=False):
        if self.saving or self._document is None or not self.is_dirty():
            return
        values, revision = self.presets(), self._document['revision']
        self.saving = True
        self.saving_changed.emit(True)
        self.status.setText(tr('正在保存…'))
        self._refresh_save()
        self._run('save_presets', lambda _cancel: self.store.save_training_presets(values, expected_revision=revision), self._saved)

    def _saved(self, result, error):
        self.saving = False
        if error:
            self.status.setText(tr('保存失败：{error}', error=localize_message(error)))
        else:
            self.set_document(result, preserve_draft=False)
            self.status.setText(tr('已保存，仅用于之后新建的训练配置'))
        self.saving_changed.emit(False)
        self._refresh_save()
        if error:
            self.save_failed.emit()
        else:
            self.saved.emit(copy.deepcopy(result))

    def activate(self):
        if self._active or self._closed:
            return
        self._active = True
        self.refresh_tools(force=False)
        self._load_projects()
        # Read an already cached, verified inventory only. Never request a probe.
        coordinator = getattr(QApplication.instance(), '_voicewt_device_inventory', None)
        inventories = getattr(coordinator, 'cache', {})
        runtime = None
        for inventory in reversed(list(inventories.values())):
            devices = [d for d in inventory.get('devices', []) if d.get('verified') is True and d.get('total_bytes', 0) > 0]
            if devices:
                card = max(devices, key=lambda d: (d.get('free_bytes', 0), d.get('device_id', '')))
                runtime = {'resolved_device': {'mode': 'cuda', 'total_bytes': card['total_bytes']}}
                break
        for version, label in self.recommendations.items():
            if runtime:
                label.setText(tr('缓存设备的自动批大小建议：GPT {gpt}／SoVITS {sovits}；实际任务仍会校验，不保证显存充足。',
                    gpt=recommended_batch(version, 'gpt', runtime), sovits=recommended_batch(version, 'sovits', runtime)))
            else:
                label.setText(tr('自动批大小按任务设备计算；尚无缓存的已验证设备信息，不在此启动检测。'))

    @staticmethod
    def _clear(layout):
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def refresh_tools(self, _checked=False, *, force=True):
        if any(job.kind == 'overview' for job, _ in self._jobs.values()):
            return
        self.tools_refresh_button.setEnabled(False)
        self.tools_status.setText(tr('正在读取组件信息…'))
        in_use = []
        if self.manager is not None and self.manager.has_active():
            in_use.append('vocalis.gsv')
            if any(str(getattr(record.request.kind, 'value', record.request.kind)) == 'asr'
                   and str(getattr(record.status, 'value', record.status)) in
                   {'queued', 'preflighting', 'running', 'cancelling'}
                   for record in self.manager.records()):
                in_use.append('vocalis.asr')
        exporter = getattr(QApplication.instance(), '_voicepack_audio_exports', None)
        if getattr(exporter, 'pending', None):
            in_use.append('vocalis.ffmpeg')
        def read(cancel):
            rows = self.overview_provider(paths=self.paths, in_use=in_use)
            for row in rows:
                measurements = []
                for root in row.get('roots', []):
                    if cancel.is_set():
                        break
                    measurements.append(self.size_cache.measure(root, cancel=cancel, force=force))
                row['measurements'] = measurements
            return rows, self.versions_provider(paths=self.paths)
        self._run('overview', read, self._tools_loaded)

    def _tools_loaded(self, result, error):
        self.tools_refresh_button.setEnabled(True)
        if error:
            self.tools_status.setText(tr('读取失败：{error}', error=localize_message(error)))
            return
        rows, versions = result
        self._clear(self.tool_rows)
        state_names = {'not_installed': '未安装', 'registered': '已注册', 'missing': '资源缺失',
                       'disabled': '已禁用', 'in_use': '使用中', 'ready': '资源就绪', 'available': '资源就绪',
                       'error': '读取失败', 'legacy': '内置组件', 'builtin': '内置组件',
                       'resources_ready': '资源就绪', 'missing_resources': '资源缺失', 'not_declared': '未声明'}
        for row in rows:
            self.tool_rows.addWidget(_label(tr(row['name']), role='profileFieldTitle'))
            state = tr(state_names.get(row.get('state'), '状态未知'))
            version = row.get('version') or tr('版本未知')
            measured = row.get('measurements', [])
            if row.get('shared_with'):
                size = tr('与 GSV 共用，不重复计量')
            elif measured and all(m.get('complete') and m.get('size_bytes') is not None for m in measured):
                size = size_text(sum(m['size_bytes'] for m in measured))
            else:
                size = tr('统计不完整') if measured else tr('未知')
            self.tool_rows.addWidget(_label(tr('{version} · {state} · {size}', version=version, state=state, size=size), role='generalSubtitle'))
            failures = [failure for measurement in measured for failure in measurement.get('errors', [])]
            if failures:
                detail = '\n'.join((str(failure.get('path', '')) + ': ' + str(failure.get('error', '')))
                    if isinstance(failure, dict) else str(failure) for failure in failures[:3])
                self.tool_rows.addWidget(_label(tr('统计失败：{error}', error=detail), role='profileFieldError'))
            path = WrappingPathLabel(row.get('path') or '\n'.join(map(str, row.get('roots', []))) or tr('未安装'))
            path.setWordWrap(True)
            path.setMinimumWidth(0)
            path.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            self.tool_rows.addWidget(path)
            details = row.get('details') or ''
            if row.get('shared_with'):
                details = tr('包含于 GSV 占用中；仅检查资源，不代表执行验收。')
            if isinstance(details, list):
                details = '\n'.join(map(str, details))
            if details:
                self.tool_rows.addWidget(_label(localize_message(str(details)), role='generalSubtitle'))
            if row.get('component_profile'):
                self.tool_rows.addWidget(_label(tr('组件身份：{profile}', profile=row['component_profile']), role='generalSubtitle'))
        self.tools_status.setText(tr('大小为文件逻辑大小；共享资源不重复累加。'))
        self._clear(self.model_rows)
        for row in versions:
            self.model_rows.addWidget(_label(row['version'], role='profileFieldTitle'))
            self.model_rows.addWidget(_label(tr('训练：{training} · 推理：{inference}',
                training=tr('已声明') if row.get('declared_training') else tr('未声明'),
                inference=tr('已声明') if row.get('declared_inference') else tr('未声明'))))
            self.model_rows.addWidget(_label(tr('训练资源：{training} · 推理资源：{inference}',
                training=tr('资源就绪') if row.get('training_ready') else tr('资源缺失'),
                inference=tr('资源就绪') if row.get('inference_ready') else tr('资源缺失')), role='generalSubtitle'))
            missing = row.get('missing', [])
            if missing:
                self.model_rows.addWidget(_label(tr('缺少必要资源：{resources}', resources=', '.join(map(str, missing))), role='generalSubtitle'))
        self.model_status.setText(tr('未在此页面加载模型或执行训练／推理。'))

    def manage_tools(self):
        from .tool_packages_dialog import ToolPackagesDialog
        dialog = ToolPackagesDialog(self, manager=self.manager, paths=self.paths)
        dialog.changed.connect(self.refresh_tools)
        dialog.exec()
        dialog.deleteLater()

    def _load_projects(self):
        def read(_cancel):
            if self.project_store is None:
                from .project_store import ProjectStore
                self.project_store = ProjectStore(settings_store=self.store)
            return self.project_store.list_recent_details(limit=100, include_unavailable=True)
        self._run('projects', read, self._projects_loaded)

    def _projects_loaded(self, result, error):
        if error:
            self.project_status.setText(tr('读取失败：{error}', error=localize_message(error)))
            return
        self.project_combo.blockSignals(True)
        self.project_combo.clear()
        self.project_combo.addItem(tr('未选择项目'), None)
        selected = 0
        for entry in result:
            self.project_combo.addItem(str(entry.config.get('name') or entry.path.name), str(entry.path))
            index = self.project_combo.count() - 1
            self.project_combo.setItemData(index, str(entry.path), Qt.ItemDataRole.ToolTipRole)
            if self.project_context and Path(entry.path).resolve() == Path(self.project_context).resolve():
                selected = index
        if self.project_context and not selected:
            self.project_combo.addItem(Path(self.project_context).name, str(self.project_context))
            selected = self.project_combo.count() - 1
        self.project_combo.setCurrentIndex(selected)
        self.project_combo.blockSignals(False)
        self._project_changed()

    def _project_changed(self, *_args):
        self.cancel_project(show_status=False)
        self.project_path.setText(self.project_combo.currentData() or '')
        self.refresh_project_button.setEnabled(bool(self.project_combo.currentData()))
        if self.project_combo.currentData():
            self.measure_project()
        else:
            self.project_status.setText(tr('未选择项目'))

    def measure_project(self, *, force=False):
        root = self.project_combo.currentData()
        if not root or self._size_token:
            return
        self._project_generation += 1
        generation = self._project_generation
        self.project_status.setText(tr('正在统计项目占用…'))
        self.refresh_project_button.setEnabled(False)
        self.cancel_project_button.setEnabled(True)
        def read(cancel):
            self.project_store.load_project(Path(root))
            return self.size_cache.measure(root, cancel=cancel, force=force)
        def done(result, error):
            if generation != self._project_generation:
                return
            self._size_token = ''
            self.refresh_project_button.setEnabled(True)
            self.cancel_project_button.setEnabled(False)
            if error:
                self.project_status.setText(tr('统计失败：{error}', error=localize_message(error)))
            else:
                message = tr('{size} · {count} 个文件 · {time}', size=size_text(result.get('size_bytes')),
                    count=result.get('file_count', 0), time=result.get('measured_at', ''))
                if result.get('cached'):
                    message += '\n' + tr('已使用缓存；需要时可手动刷新。')
                if not result.get('complete'):
                    message += '\n' + tr('统计不完整：{error}', error='; '.join(map(str, result.get('errors', []))) or tr('已取消'))
                if result.get('skipped_links'):
                    message += '\n' + tr('已跳过链接：{count}', count=result['skipped_links'])
                self.project_status.setText(message)
        self._size_token = self._run('project_size', read, done)

    def cancel_project(self, *, show_status=True):
        self._project_generation += 1
        if self._size_token:
            entry = self._jobs.pop(self._size_token, None)
            if entry:
                entry[0].cancelled.set()
            self._size_token = ''
            if show_status:
                self.project_status.setText(tr('统计已取消；可手动刷新。'))
        self.refresh_project_button.setEnabled(bool(self.project_combo.currentData()))
        self.cancel_project_button.setEnabled(False)

    def shutdown(self):
        self._closed = True
        for job, _callback in self._jobs.values():
            job.cancelled.set()
        self._jobs.clear()
        self._size_token = ''
