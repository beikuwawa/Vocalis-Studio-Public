"""Read-only, bounded filesystem completion monitor (land tools by default).

Completion means a stable, non-empty WAV container exists at the authoritative
export route. It is not a synthesis, loudness or subjective quality verdict.
No project record, task, source audio or export history is written here.
"""
from voicepack_backend.ui_i18n import tr, localize_message
import copy
import stat
import threading
import uuid
from pathlib import Path

from PySide6.QtCore import (QCoreApplication, QFileSystemWatcher, QObject,
                            QRunnable, QThreadPool, QTimer, Qt, Signal)
from shiboken6 import isValid

from voicepack_backend import product_context
from voicepack_backend.export_settings import resolve_export_root


def _export_paths(project, settings, rows, config, *, land_candidates=False):
    return product_context.export_paths(project, settings, rows, config, land_candidates=land_candidates)


def _wav_header(path, *, details=False):
    return product_context.wav_header(path, details=details)


def _route_choices(route):
    return route if isinstance(route, tuple) else (route,)


def _watch_paths(root, paths, cancelled):
    directories, files, examined = set(), set(), set()
    targets = {path for route in paths.values() for path in _route_choices(route)}
    for path in (Path(root), *targets):
        if cancelled.is_set():
            break
        candidate = path if path == Path(root) else path.parent
        while candidate not in examined:
            examined.add(candidate)
            try:
                mode = candidate.stat().st_mode
                if stat.S_ISDIR(mode):
                    directories.add(str(candidate))
                    break
            except FileNotFoundError:
                pass
            except OSError:
                break
            parent = candidate.parent
            if parent == candidate:
                break
            candidate = parent
        if path != Path(root):
            try:
                if stat.S_ISREG(path.stat().st_mode):
                    files.add(str(path))
            except OSError:
                pass
    return directories, files


def _scan(paths, identities, previous, cancelled, stable_seconds, *, playable=False, project=None):
    def probe(path, header):
        if project is None:
            if path.is_symlink():
                raise ValueError(tr('目标是链接，未将其计为成品'))
            return header(path), ''
        return product_context.observed_header(project, path, header, header is not _wav_header)

    results, candidates = {}, {}
    for identity in identities:
        if cancelled.is_set():
            return {}
        choices = _route_choices(paths[identity])
        header = product_context.land_export_header if playable or len(choices) > 1 else _wav_header
        for path in choices:
            try:
                fingerprint, revision = probe(path, header)
            except FileNotFoundError:
                issue = {'state': 'incomplete', 'reason': tr('目标文件尚不存在')}
            except BlockingIOError as exc:
                issue = {'state': 'unstable', 'reason': str(exc)}
            except OSError as exc:
                issue = {'state': 'unknown', 'reason': tr('无法读取目标文件：{value_1}', value_1=localize_message(str(exc)))}
            except ValueError as exc:
                issue = {'state': 'incomplete', 'reason': str(exc)}
            else:
                result = {'state': 'completed', 'path': str(path), 'fingerprint': fingerprint}
                if revision:
                    result['notification'] = revision
                if previous.get(identity) == result:
                    results[identity] = result
                else:
                    candidates[identity] = (path, result, header)
                break
            if path == choices[0]:
                results[identity] = issue
    if candidates and cancelled.wait(stable_seconds):
        return {}
    for identity, (path, result, header) in candidates.items():
        if cancelled.is_set():
            return {}
        try:
            if probe(path, header) != (result['fingerprint'], result.get('notification', '')):
                results[identity] = {'state': 'unstable', 'reason': tr('文件仍在写入，等待稳定')}
            else:
                results[identity] = result
        except FileNotFoundError:
            results[identity] = {'state': 'incomplete', 'reason': tr('目标文件已移走')}
        except BlockingIOError as exc:
            results[identity] = {'state': 'unstable', 'reason': str(exc)}
        except OSError as exc:
            results[identity] = {'state': 'unknown', 'reason': tr('无法读取目标文件：{value_1}', value_1=localize_message(str(exc)))}
        except ValueError as exc:
            results[identity] = {'state': 'incomplete', 'reason': str(exc)}
    return results


class _Signals(QObject):
    finished = Signal(str, int, object)


def _cancel_teardown(shutdown, jobs):
    """Destruction callback uses Python tokens, never an already-deleted widget."""
    shutdown.set()
    for job in list(jobs.values()):
        job.cancelled.set()


class _Scan(QRunnable):
    def __init__(self, generation, project, settings, rows, paths, identities, previous,
                 cancelled, stable_seconds, config=None, shutdown=None):
        super().__init__()
        self.identifier, self.generation = uuid.uuid4().hex, generation
        self.project, self.settings, self.rows = project, settings, rows
        self.paths, self.identities, self.previous = paths, identities, previous
        self.cancelled, self.stable_seconds = cancelled, stable_seconds
        self.config = config or {}
        self.signals = _Signals()
        self.shutdown = shutdown or threading.Event()
        self.finished_event = threading.Event()
        self.delivery_state = 'pending'

    def run(self):
        result = {}
        try:
            if self.cancelled.is_set() or self.shutdown.is_set():
                return
            root = resolve_export_root(self.project, self.settings)
            paths = self.paths
            if paths is None:
                paths = _export_paths(self.project, self.settings, self.rows, self.config, land_candidates=True)
            values = _scan(paths, self.identities, self.previous, self.cancelled, self.stable_seconds,
                           project=self.project, playable=self.config.get('workflow') == 'gsv' or self.config.get('require_playable', False))
            result = {'paths': paths, 'values': values,
                      'watches': _watch_paths(root, {key: paths[key] for key in self.identities}, self.cancelled)}
            if self.paths is None:
                # The routes are fixed for this watch generation. Resolve notifications
                # for a file or any watched ancestor without walking all slots again.
                affected = {}
                for identity, route in paths.items():
                    for target in _route_choices(route):
                        for path in (target, *target.parents):
                            affected.setdefault(path, set()).add(identity)
                result['affected'] = affected
        except Exception as exc:
            result = {'error': str(exc)}
        finally:
            try:
                if self.shutdown.is_set():
                    self.delivery_state = 'shutdown'
                elif not isValid(self.signals):
                    self.delivery_state = 'receiver_unavailable'
                else:
                    try:
                        self.signals.finished.emit(self.identifier, self.generation, result)
                        self.delivery_state = 'delivered'
                    except RuntimeError:
                        # Qt can destroy this parentless signal carrier after
                        # isValid, while a global-pool read finishes at exit.
                        # There is no live receiver to notify in this case.
                        if isValid(self.signals):
                            raise
                        self.delivery_state = 'receiver_unavailable'
            finally:
                self.finished_event.set()


class ToolExportCompletionMonitor(QObject):
    """GUI-owned monitor. ``changed`` snapshots are ephemeral, never authority.

    completed maps stable item IDs to exact paths; incomplete is a known absent
    or invalid container, unknown is an IO/authority failure. ``checking`` is
    true while a bounded scan/stability retry is pending. No periodic polling.
    """
    changed = Signal(object)

    def __init__(self, parent=None, *, pool=None, debounce_ms=160, stable_ms=120,
                 include_gsv=False, include_air=False):
        super().__init__(parent)
        self.pool = pool or QThreadPool.globalInstance()
        self.include_gsv, self.include_air = bool(include_gsv), bool(include_air)
        # On Windows adding the first file to a watched directory can close
        # the directory handle under Qt's waiting thread. Keep the sets disjoint.
        self.file_watcher = self._new_watcher(files=True)
        self.directory_watcher = self._new_watcher(files=False)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(debounce_ms)
        self.timer.timeout.connect(self._launch)
        self.stable_seconds = max(0, stable_ms) / 1000
        self.generation = 0
        self._jobs, self._active, self._context = {}, None, None
        self._affected = {}
        self._paths, self._values, self._pending, self._retries = None, {}, set(), {}
        self._errors = {}
        self._shutdown_token = threading.Event()
        # A parent may be deleted without an explicit stop() (including Qt's
        # application teardown). Cancel pure read jobs before their next probe.
        self.destroyed.connect(lambda _obj=None, token=self._shutdown_token, jobs=self._jobs:
                               _cancel_teardown(token, jobs))
        app = QCoreApplication.instance()
        if app is not None and hasattr(app, 'applicationStateChanged'):
            app.applicationStateChanged.connect(self._application_state)
        if app is not None:
            app.aboutToQuit.connect(self._shutdown)

    def _new_watcher(self, *, files, retiring=None):
        if retiring is not None:
            # Qt 6.7 on Windows closes live notification handles in removePaths.
            # Destruction stops and joins the wait threads before closing them.
            retiring.blockSignals(True)
            retiring.deleteLater()
        watcher = QFileSystemWatcher(self)
        if files:
            watcher.fileChanged.connect(self._file_changed)
        else:
            watcher.directoryChanged.connect(self._filesystem_changed)
        return watcher

    def _update_watches(self, directories, files, incremental):
        failed = []
        attached = False
        for is_file, desired in ((False, directories), (True, files)):
            watcher = self.file_watcher if is_file else self.directory_watcher
            current = set(watcher.files() if is_file else watcher.directories())
            # Partial scans know nothing about unrelated routes.
            if not incremental and current - desired:
                watcher = self._new_watcher(files=is_file, retiring=watcher)
                if is_file:
                    self.file_watcher = watcher
                else:
                    self.directory_watcher = watcher
                current.clear()
            added = desired - current
            if added:
                missed = watcher.addPaths(list(added))
                failed.extend(missed)
                attached |= len(missed) < len(added)
        return failed, attached

    def set_context(self, project, settings, rows, config):
        self.stop()
        if ((config.get('workflow') != 'tools' and not self.include_gsv) or
                config.get('category') not in ('land', 'air') or
                config.get('category') == 'air' and not self.include_air):
            return
        frozen = list(rows.values()) if isinstance(rows, dict) else list(rows)
        if config.get('category') == 'air':
            frozen = [dict(row, item_id=row.get('trigger_id', row.get('item_id'))) for row in frozen]
        identities = [row['item_id'] for row in frozen]
        if (any(not isinstance(identity, str) or not identity for identity in identities) or
                len(set(identities)) != len(identities)):
            self._errors = {'context': tr('缺失或重复的稳定条目ID，未开始统计')}
            self._emit()
            return
        self._context = (Path(project).resolve(), copy.deepcopy(settings), copy.deepcopy(frozen),
                         copy.deepcopy(config))
        self.refresh()

    def refresh(self):
        if self._context is None:
            return
        self._retries.clear()
        self._pending.update(row['item_id'] for row in self._context[2])
        # QTimer.start(0) would also disable debouncing on every later start().
        self.timer.stop()
        self._emit()
        self._launch()

    def stop(self):
        self.generation += 1
        self.timer.stop()
        for identifier, job in list(self._jobs.items()):
            job.cancelled.set()
            if job.finished_event.is_set():
                self._jobs.pop(identifier, None)
        self._active, self._context, self._paths = None, None, None
        self._affected.clear()
        self._values, self._pending, self._retries, self._errors = {}, set(), {}, {}
        self._update_watches(set(), set(), incremental=False)

    def _application_state(self, state):
        if state == Qt.ApplicationState.ApplicationActive:
            self.refresh()

    def _shutdown(self):
        self._shutdown_token.set()
        self.stop()

    def _file_changed(self, value):
        if self._context is not None:
            from voicepack_backend.workspace_canvas import invalidate_production
            product_context.forget_header(self._context[0], Path(value))
            invalidate_production(self._context[0])
        self._filesystem_changed(value)

    def _filesystem_changed(self, value):
        if self._context is None:
            return
        affected = self._affected.get(Path(value))
        if not affected:
            return
        checking = self._active or self._pending or self.timer.isActive()
        self._pending.update(affected)
        for identity in affected:
            self._retries.pop(identity, None)
        self.timer.start()
        if not checking:
            self._emit()

    def _launch(self):
        if (self._shutdown_token.is_set() or self._context is None or self._active or
                not self._pending):
            return
        identities, self._pending = set(self._pending), set()
        project, settings, rows, config = self._context
        job = _Scan(self.generation, project, settings, rows, self._paths, identities,
                    copy.deepcopy(self._values), threading.Event(), self.stable_seconds, config,
                    self._shutdown_token)
        job.signals.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        self._jobs[job.identifier] = job
        self._active = job.identifier
        self.pool.start(job)

    def _finished(self, identifier, generation, result):
        job = self._jobs.pop(identifier, None)
        if generation != self.generation or self._context is None or job is None:
            return
        if identifier != self._active:
            return
        self._active = None
        self._errors = {}
        if result.get('error'):
            self._errors['context'] = result['error']
            for identity in job.identities:
                self._values[identity] = {'state': 'unknown', 'reason': result['error']}
        else:
            if self._paths is None:
                self._affected = result['affected']
            self._paths = result['paths']
            self._values.update(result['values'])
            failed, attached = self._update_watches(
                *result['watches'], incremental=len(job.identities) != len(self._paths))
            if failed:
                self._errors['watch'] = tr('目录监控不可用，返回前台时重新核验：{value_1}', value_1='、'.join(failed))
            if attached:
                # Close the finite scan-to-watch gap: a file may have appeared
                # after its first probe but before its directory was watched.
                # This runs once per newly attached watch, never as polling.
                self._pending.update(job.identities)
            for identity, value in result['values'].items():
                if value['state'] == 'unstable':
                    count = self._retries.get(identity, 0)
                    if count < 3:
                        self._retries[identity] = count + 1
                        self._pending.add(identity)
                    else:
                        self._values[identity] = {'state': 'unknown', 'reason': tr('文件持续变化，写入完成后返回前台重新核验')}
        if self._pending:
            self.timer.start()
        self._emit()

    def _emit(self):
        completed, incomplete, unknown = {}, {}, {}
        for identity, value in self._values.items():
            if value['state'] == 'completed':
                completed[identity] = copy.deepcopy(value)
            elif value['state'] == 'incomplete':
                incomplete[identity] = value.get('reason', '')
            else:
                unknown[identity] = value.get('reason', '')
        self.changed.emit({'generation': self.generation, 'completed': completed,
            'incomplete': incomplete, 'unknown': unknown, 'errors': dict(self._errors),
            'total': len(self._context[2]) if self._context else 0,
            'checking': bool(self._active or self._pending or self.timer.isActive())})
