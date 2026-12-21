"""Shared packaging workflow. All filesystem work uses the existing audio pool."""
from __future__ import annotations

import copy
from pathlib import Path

from PySide6.QtCore import QObject, QFileSystemWatcher, QTimer, QUrl
from PySide6.QtGui import QDesktopServices

from voicepack_backend.ui_i18n import tr
from voicepack_backend.storage import object_hash
from .tool_export_completion import ToolExportCompletionMonitor


class PackagingController(QObject):
    def __init__(self, view, manager=None, *, exporter=None):
        super().__init__(view)
        self.view, self.manager = view, manager
        if exporter is None:
            from .audio_workspace import get_audio_export_coordinator
            exporter = get_audio_export_coordinator()
        self.exporter = exporter
        self.project, self.config = None, {}
        self.audit, self.fmod, self.distribution = {}, {}, {}
        self.generation, self._jobs = 0, {}
        self._active, self._refresh_pending = False, False
        self._closed, self._closing, self._shutdown_prepared = False, False, False
        self._monitor_key, self._monitor_snapshot = None, None
        self.monitor = ToolExportCompletionMonitor(self, include_gsv=True, include_air=True)
        self.monitor.changed.connect(self._completion_changed)
        self.watcher = QFileSystemWatcher(self)
        self.watcher.directoryChanged.connect(self._schedule_refresh)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(180)
        self.timer.timeout.connect(self.refresh)
        exporter.signals.finished.connect(self._finished)
        exporter.signals.message.connect(self._message)
        if hasattr(exporter.signals, 'land_missing_choice'):
            exporter.signals.land_missing_choice.connect(self._land_missing_choice)
        view.check_requested.connect(self.refresh)
        view.distribution_requested.connect(self.prepare_distribution)
        view.build_requested.connect(self.build)
        if hasattr(view, 'build_cancel_requested'):
            view.build_cancel_requested.connect(self.cancel_build)
        view.debug_requested.connect(self.open_debug)
        view.asset_sync_requested.connect(self.prepare_sync)
        view.external_sources_requested.connect(self.prepare_external_sources)
        view.project_file_selected.connect(self.associate_project)
        view.platform_selected.connect(self.select_platform)
        view.open_path_requested.connect(self.open_directory)
        from .export_controls import settings_bus
        settings_bus().changed.connect(self._settings_changed)

    def _busy(self, operation):
        return any(job['operation'] == operation and job['generation'] == self.generation
                   for job in self._jobs.values())

    def set_context(self, project, config):
        if self._closing:
            return False
        self._closed = False
        self._shutdown_prepared = False
        context = (Path(project).resolve(), copy.deepcopy(config)) if project and config else (None, {})
        if context == (self.project, self.config):
            if self.view.isVisible():
                self.activate()
            return True
        if any(self._busy(name) for name in ('fmod_build', 'distribute_air_exports', 'save_fmod_association',
                                             'synchronize_fmod_assets', 'accept_external_products')):
            self.view.show_status(tr('当前打包操作尚未结束，请完成后再切换项目。'))
            return False
        self.deactivate()
        for operation in {job['operation'] for job in self._jobs.values()}:
            self.view.set_busy(operation, False)
        self.generation += 1
        self.project, self.config = context
        self.audit, self.fmod, self.distribution = {}, {}, {}
        self._monitor_key, self._monitor_snapshot = None, None
        self.view.set_audit({})
        self.view.set_distribution({})
        self.view.set_fmod({})
        if self.view.isVisible():
            self.activate()
        return True

    def activate(self):
        if self._closed or self._closing or not self.project:
            return
        self._active = True
        if self.config.get('category') == 'land':
            self.inspect_fmod()
        else:
            self.refresh()

    def deactivate(self):
        self._active = False
        self.timer.stop()
        self.monitor.stop()
        self._monitor_key = None
        watches = self.watcher.directories()
        if watches:
            self.watcher.removePaths(watches)
        for identifier, job in list(self._jobs.items()):
            if job['operation'] in ('check_products', 'inspect_fmod', 'preview_air_distribution',
                                     'preview_fmod_sync', 'preview_external_products'):
                cancellation = self.exporter.pending.get(identifier)
                if cancellation is not None:
                    cancellation.set()

    def refuse_shutdown(self):
        """Check-only：True 表示后台构建/分配未完成，当前不能关闭（无副作用）。

        与 ``prepare_shutdown`` 共用同一份 busy 口径，供 ``confirm_close`` 预检；
        真正的两阶段关闭仍走 prepare/abort/commit。
        """
        return any(self._busy(name) for name in ('fmod_build', 'distribute_air_exports',
                'synchronize_fmod_assets', 'save_fmod_association', 'accept_external_products'))

    def prepare_shutdown(self):
        if self._closed or self._shutdown_prepared:
            return True
        if any(self._busy(name) for name in ('fmod_build', 'distribute_air_exports',
                'synchronize_fmod_assets', 'save_fmod_association', 'accept_external_products')):
            self.view.show_status(tr('后台构建或分配仍在执行，请等待结果后关闭。'))
            return False
        # Keep monitors and connections live until every workbench participant
        # agrees. Block new chained operations while another participant waits.
        self._closing = self._shutdown_prepared = True
        return True

    def abort_shutdown(self):
        if self._closed:
            return
        self._closing = self._shutdown_prepared = False
        if self._active and self._refresh_pending:
            self.timer.start(0)

    def commit_shutdown(self):
        if self._closed:
            return
        if not self._shutdown_prepared:
            raise RuntimeError('Packaging controller close was not prepared')
        self.deactivate()
        for operation in {job['operation'] for job in self._jobs.values()}:
            self.view.set_busy(operation, False)
        self._closed = True
        self._closing = False
        self.generation += 1

    def shutdown(self):
        if not self.prepare_shutdown():
            return False
        self.commit_shutdown()
        return True

    def _start(self, operation, *, intent='', **arguments):
        if self._closed or self._closing or not self.project or self._busy(operation):
            return ''
        try:
            identifier = self.exporter.start(dict(operation=operation, project_path=self.project,
                **arguments))
            self._jobs[identifier] = {'operation': operation, 'generation': self.generation,
                                      'intent': intent, 'frozen_fmod': {
                    key: copy.deepcopy(arguments[key]) for key in ('fmod_selection', 'fmod_executable')
                    if key in arguments}}
            self.view.set_busy(operation, True)
            return identifier
        except Exception as exc:
            self.view.show_status(str(exc))
            return ''

    def refresh(self):
        if self._closing:
            self._refresh_pending = True
            return
        if not self.project or not self._active:
            return
        if self.config.get('category') == 'land' and self._busy('fmod_build'):
            return
        if self._busy('check_products'):
            self._refresh_pending = True
            return
        self.view.show_status(tr('正在核对准确目录、文件名与支持格式…'))
        self._start('check_products', config=self.config, previous=self.audit)

    def _schedule_refresh(self, *_):
        if self._closing:
            self._refresh_pending = True
            return
        if self._active and not self.timer.isActive():
            self.timer.start()

    def _settings_changed(self, project, *_):
        if self.project and Path(project).resolve() == self.project:
            self._monitor_key = None
            self._schedule_refresh()

    def _completion_changed(self, snapshot):
        if snapshot.get('checking') or not self._active:
            return
        summary = {key: snapshot.get(key) for key in ('completed', 'incomplete', 'unknown', 'errors')}
        if summary != self._monitor_snapshot:
            self._monitor_snapshot = copy.deepcopy(summary)
            self._schedule_refresh()

    def inspect_fmod(self):
        if self._active:
            self._start('inspect_fmod', config=self.config, audit=copy.deepcopy(self.audit))

    def _applicable(self):
        return self.config.get('category') == 'air' and self.config.get('language') == 'zh'

    def prepare_distribution(self):
        if not self._applicable():
            self.view.show_status(tr('当前语言没有已确认的空战分配规则；成品核对和 FMOD 操作仍可使用。'))
            return
        if not self.audit.get('alignment_ok'):
            self.view.show_status(tr('请先核对并补齐准确目录下的成品。'))
            return
        self._start('preview_air_distribution', intent='confirm', language='zh')

    def prepare_external_sources(self):
        if self._applicable():
            self._start('preview_external_products', language='zh')

    def associate_project(self, path):
        revision = (self.fmod.get('association') or {}).get('revision')
        if type(revision) is not int or revision < 0:
            self.view.show_status(tr('请先完成 FMOD 工程关联核对，再保存。'))
            self.inspect_fmod()
            return
        self._start('save_fmod_association', fmod_project=path, platform='',
            expected_revision=revision)

    def select_platform(self, platform):
        if not self.fmod.get('project_path') or platform == self.fmod.get('platform'):
            return
        revision = (self.fmod.get('association') or {}).get('revision')
        if type(revision) is not int or revision < 0:
            self.view.show_status(tr('请先完成 FMOD 工程关联核对，再保存。'))
            self.inspect_fmod()
            return
        self._start('save_fmod_association', fmod_project=self.fmod['project_path'], platform=platform,
            expected_revision=revision)

    def prepare_sync(self):
        if not self.fmod.get('can_sync'):
            self.view.show_status(tr('素材映射不明确或成品尚未对齐，未同步。'))
            return
        self._start('preview_fmod_sync', config=self.config, previous=self.audit,
            expected_signature=self.audit['signature'],
            expected_association_revision=(self.fmod.get('association') or {}).get('revision'),
            **self._selection_arguments())

    def _selection_arguments(self):
        selection = self.fmod.get('selection')
        if not isinstance(selection, dict):
            return {}
        return {'fmod_selection': copy.deepcopy(selection),
                'fmod_executable': self.fmod.get('executable')}

    def build(self):
        self._update_fmod()
        land = self.config.get('category') == 'land'
        if not self.fmod.get('can_build'):
            message = tr('请先配置有效 FMOD 程序并关联工程。') if land else tr(
                '构建前请完成成品核对、适用分配，并关联有效的 FMOD 工程。')
            self.view.show_status(message)
            return
        if land:
            self._start('fmod_build', config=self.config, **self._selection_arguments())
            return
        self.view.show_status(tr('正在检查并备份替换关联工程素材，完成后构建 .bank…'))
        self._start('fmod_build', config=self.config, previous=self.audit,
            expected_signature=self.audit['signature'], fmod_project=self.fmod['project_path'],
            platform=self.fmod.get('platform', ''),
            expected_association_revision=(self.fmod.get('association') or {}).get('revision'),
            **self._selection_arguments())

    def open_debug(self):
        if not self.fmod.get('can_debug'):
            self.view.show_status(tr('请先配置有效 FMOD 程序并关联工程。'))
            return
        self._start('open_fmod_debug', **self._selection_arguments())

    def cancel_build(self):
        for identifier, job in self._jobs.items():
            if job['generation'] == self.generation and job['operation'] == 'fmod_build':
                cancellation = self.exporter.pending.get(identifier)
                if cancellation is not None:
                    cancellation.set()
                    if self.config.get('category') != 'land':
                        self.view.show_status(tr('正在取消构建；同步未完成时恢复原素材，已完成同步的备份保留。'))

    def _update_fmod(self):
        info = copy.deepcopy(self.fmod)
        # The backend owns version/project validity; file alignment is independent.
        backend_build = info.get('_backend_can_build', info.get('can_build', False))
        info['_backend_can_build'] = backend_build
        if self.config.get('category') == 'land':
            info['can_build'], info['can_sync'] = bool(backend_build), False
        else:
            aligned = bool(self.audit.get('alignment_ok') and
                (not self._applicable() or self.distribution.get('already_satisfied')))
            mapping = info.get('asset_mapping') or {}
            info['can_build'] = bool(backend_build and aligned and
                (mapping.get('verified') or mapping.get('can_synchronize')))
            info['can_sync'] = bool(backend_build and aligned and mapping.get('can_synchronize')
                                    and not mapping.get('verified'))
        self.fmod = info
        self.view.set_fmod(info)

    def _message(self, identifier, text):
        if self._closed:
            return
        job = self._jobs.get(identifier)
        if job and job['generation'] == self.generation:
            self.view.append_log(text)
            if job['operation'] == 'fmod_build':
                self.view.show_status(text)

    def _land_missing_choice(self, identifier, count, reply):
        job = self._jobs.get(identifier)
        if (job is None or job['operation'] != 'fmod_build' or job['generation'] != self.generation
                or job.get('land_choice_requested') or reply.done()):
            return
        job['land_choice_requested'] = True
        cancellation = self.exporter.pending.get(identifier)
        choice = 'cancel'
        try:
            if not self._closing and not self._closed and cancellation is not None and not cancellation.is_set():
                choice = self.view.confirm_land_missing(count)
        finally:
            if not reply.done():
                reply.set_result(choice)

    def _finished(self, identifier, result, error):
        job = self._jobs.pop(identifier, None)
        if job is None:
            if result and result.get('operation') in ('publish', 'export', 'distribute_air_exports'):
                self._schedule_refresh()
            return
        operation = job['operation']
        if self._closed or job['generation'] != self.generation:
            return
        self.view.set_busy(operation, False)
        cancelled = (result or {}).get('cancelled') or (result or {}).get('status') == 'cancelled'
        if operation == 'fmod_build':
            sync = (result or {}).get('asset_sync') or {}
            for path in sync.get('backups', []):
                self.view.append_log(tr('保留备份：{path}', path=path))
            if sync.get('manifest_path'):
                self.view.append_log(tr('恢复记录：{path}', path=sync['manifest_path']))
            if cancelled:
                self.view.append_log((result or {}).get('message') or tr('操作已取消'))
        if error or cancelled:
            if operation == 'check_products':
                self.audit = {'errors': [error], 'alignment_ok': False, 'items': [], 'issues': [], 'total': 0, 'ready': 0}
                self.view.set_audit(self.audit)
            if operation == 'preview_air_distribution':
                self.distribution = dict(result or {}, message=error)
                self.view.set_distribution(self.distribution)
            if operation == 'inspect_fmod':
                self.fmod = {'message': error or tr('操作已取消'), 'can_debug': False,
                             'can_build': False, '_backend_can_build': False, 'can_sync': False}
            self.view.show_status(error or (result or {}).get('message') or tr('操作已取消'))
            self._update_fmod()
            if operation == 'check_products' and self._refresh_pending and self._active:
                self._refresh_pending = False
                self._schedule_refresh()
            if operation == 'inspect_fmod' and result and result.get('cancelled') and self._active:
                self.inspect_fmod()
            return
        result = result or {}
        if operation == 'check_products':
            self.audit = result
            self.view.set_audit(result)
            context = result['_context']
            self.config = copy.deepcopy(context['config'])
            key = (str(self.project), result['language'], result['root'],
                   object_hash({'category': context['config'].get('category'), 'rows': context['rows']}))
            if self._active and key != self._monitor_key:
                self._monitor_key = key
                self.monitor.set_context(self.project, context['settings'], context['rows'], context['config'])
            if self._active:
                desired = set(result.get('watch_paths', []))
                current = set(self.watcher.directories())
                if current - desired:
                    self.watcher.removePaths(list(current - desired))
                failures = self.watcher.addPaths(list(desired - current)) if desired - current else []
                if failures:
                    self.view.show_status(tr('部分目录监控不可用，可点击重新核对：{paths}', paths='\n'.join(failures)))
            self.view.show_status(tr('文件对齐检查完成；音质和听感尚未验收。'))
            if self._applicable() and result.get('alignment_ok'):
                self._start('preview_air_distribution', intent='inspect', language='zh')
            self.inspect_fmod()
            if self._refresh_pending:
                self._refresh_pending = False
                self._schedule_refresh()
        elif operation == 'preview_air_distribution':
            self.distribution = result
            counts = (result.get('rules') or {}).get('targets', {})
            result['expected_counts'] = {name: value['expected_count'] for name, value in counts.items()}
            if result.get('already_satisfied'):
                result['message'] = tr('适用角色目录已满足当前规则，无需重复复制。')
            elif not result.get('ok'):
                result['message'] = tr('分配审计未通过，请检查来源修订、格式和缺失项。')
                self.view.append_log('\n'.join(str(issue) for issue in result.get('issues', [])))
            self.view.set_distribution(result)
            if (not self._closing and job['intent'] == 'confirm' and result.get('ok') and not result.get('already_satisfied')
                    and self.view.confirm_distribution(result.get('plan', result))):
                self._start('distribute_air_exports', language='zh', allow_external=True,
                    expected_input_signature=result['input_signature'])
        elif operation == 'distribute_air_exports':
            self.view.show_status(tr('空战分配完成；原始成品、all 和备份保留。'))
            self.refresh()
        elif operation == 'preview_external_products':
            if not self._closing and result.get('ok') and result.get('receipts') and self.view.confirm_external_sources(result):
                self._start('accept_external_products', language='zh', expected_signature=result['input_signature'])
            elif result.get('issues'):
                self.view.show_status(tr('外部成品来源预览未通过，未登记。'))
                self.view.append_log('\n'.join(str(issue) for issue in result['issues']))
        elif operation == 'accept_external_products':
            self.view.show_status(tr('外部成品来源已明确登记；旧生成和导出历史保留，未处理声音。'))
            self.refresh()
        elif operation == 'inspect_fmod':
            self.fmod = result
            self.fmod['_backend_can_build'] = result.get('can_build', False)
        elif operation == 'save_fmod_association':
            self.view.show_status(tr('FMOD 工程关联已保存；未启动或构建。'))
            self.inspect_fmod()
        elif operation == 'preview_fmod_sync':
            if not self._closing and result.get('can_synchronize') and self.view.confirm_asset_sync(result):
                self._start('synchronize_fmod_assets', config=self.config, previous=self.audit,
                    expected_signature=self.audit['signature'],
                    expected_association_revision=(self.fmod.get('association') or {}).get('revision'),
                    expected_mapping_signature=result['signature'], **job.get('frozen_fmod', {}))
            else:
                self.view.show_status(result.get('message') or tr('素材同步未执行。'))
        elif operation == 'synchronize_fmod_assets':
            if result.get('status') == 'succeeded':
                self.view.show_status(tr('已同步明确映射的素材并保留覆盖备份；未自动构建。'))
            else:
                self.view.show_status(tr('素材同步未完成，请查看错误和恢复记录；未自动构建。'))
            self.view.append_log(result.get('message') or result.get('error') or '')
            for path in result.get('updated', []):
                self.view.append_log(path)
            for path in result.get('backups', []):
                self.view.append_log(tr('保留备份：{path}', path=path))
            if result.get('manifest_path'):
                self.view.append_log(tr('恢复记录：{path}', path=result['manifest_path']))
            self.inspect_fmod()
        elif operation == 'fmod_build':
            from .author_adaptation_host import update_author_banks
            update_author_banks(self.view, result)
            self.view.append_log(result.get('message') or str(result))
            self.view.append_log(tr('FMOD 退出代码：{code}', code=result.get('exit_code')))
            if result.get('land_assets'):
                self.view.show_status(result.get('message') or '')
            elif result.get('status') == 'succeeded':
                self.view.show_status(tr('本次 FMOD 构建已确认新输出；实际路径见日志。'))
            else:
                self.view.show_status(result.get('message') or tr('本次构建未确认新的有效 .bank，请查看退出结果与日志。'))
            self.view.append_log('\n'.join(str(path) for path in result.get('output_paths', [])))
            if result.get('outputs'):
                self.view.append_log(tr('本次新增或更新的产物：\n{paths}', paths='\n'.join(result['outputs'])))
            if result.get('log_path'):
                self.view.append_log(tr('构建日志：{path}', path=result['log_path']))
        elif operation == 'open_fmod_debug':
            self.view.show_status(tr('已请求打开关联工程供手动调试；未自动构建。'))
        self._update_fmod()

    def open_directory(self, path):
        # A problem can list several exact candidate paths; no auto-move occurs.
        target = Path(str(path).splitlines()[0])
        if not target.is_dir():
            target = target.parent
        while not target.exists() and target != target.parent:
            target = target.parent
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
