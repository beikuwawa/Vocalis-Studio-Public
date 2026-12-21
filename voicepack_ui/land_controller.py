"""Land view adapter to the existing project, model and audio coordinators.

This module owns no model worker, audio algorithm or alternate export backend.
All model requests are single-slot immutable TaskRequests. File operations and
wave analysis use one bounded I/O pool, with project/speaker/generation guards.
"""
from __future__ import annotations
from voicepack_backend.ui_i18n import tr, localize_message

import copy
import threading
import time
import uuid
import wave
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QEventLoop, QTimer, Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout)

from voicepack_backend.audio_edits import read_pcm_wave, waveform_peaks
from voicepack_backend.audio_export import get_export_record, item_export_key, read_manual_failures
from voicepack_backend.audio_tracks import (commit_track_edit, get_track,
    restore_land_track, validate_track_record)
from voicepack_backend.land_allocation import build_allocation_plan
from voicepack_backend.land_lyrics import (land_template_from_store, parse_land_workbook,
    write_land_workbook)
from voicepack_backend.land_voicepack import (ensure_land_store, freeze_land_item,
    land_audio_item, load_land_store, register_land_source, register_land_sources,
    undo_current_audio, update_land_text)
from voicepack_backend.project_access import project_write_scope
from voicepack_backend.project_paths import LAND_LYRICS_TEMPLATE, lyrics_directory, processing_path
from voicepack_backend.storage import file_hash
from voicepack_backend.tool_paths import get_tool_paths
from voicepack_backend.export_settings import land_export_directories
from voicepack_ui.air_waveform import native_track_timeline
from voicepack_ui.audio_playback_source import resolve_playback_source
from voicepack_ui import theme
from voicepack_ui.controls import ScrollSafeComboBox
from voicepack_ui.export_controls import (confirm_export_targets, reference_protected_paths,
    choose_track_peak_action)
from voicepack_backend.gsv_task_contract import ACTIVE_STATUSES
from voicepack_ui.land_coordinator import get_land_coordinator


class LandTextConflict(ValueError):
    """The project row changed outside this window; this draft was not written.

    A local write failure is *not* a conflict: it leaves the confirmed text
    chain untouched so the next edit/retry can save normally.  Only the real
    compare-and-swap mismatch raises this distinct type, which UI and retry
    paths can tell apart from ordinary IO errors.
    """


class _Signals(QObject):
    completed = Signal(str, object, str, str)


class _Work(QRunnable):
    def __init__(self, token, function, cancelled, signals):
        super().__init__()
        self.token, self.function, self.cancelled, self.signals = token, function, cancelled, signals

    def run(self):
        result, error, error_kind = None, "", ""
        try:
            if self.cancelled.is_set():
                raise ValueError(tr('操作已取消，尚未写入项目'))
            result = self.function(self.cancelled.is_set)
        except Exception as exc:
            error, error_kind = str(exc), type(exc).__name__
        try:
            self.signals.completed.emit(self.token, result, error, error_kind)
        except RuntimeError:
            pass


def _operation_label(name):
    # Scheduling keys remain stable; only their presentation is localized.
    operation, separator, identity = name.partition(":")
    return tr(operation) + ((": " + identity) if separator else "")


class LandWorkspaceController(QObject):
    def __init__(self, view, manager, *, exporter=None, coordinator=None):
        super().__init__(view)
        self.view, self.manager = view, manager
        if exporter is None:
            from voicepack_ui.audio_workspace import get_audio_export_coordinator
            exporter = get_audio_export_coordinator()
        self.exporter = exporter
        self.coordinator = coordinator or get_land_coordinator(manager)
        self.project, self.project_id, self.speaker_id, self.config = None, "", "", {}
        self.store, self._jobs, self._write_errors = {}, {}, {}
        self._generation, self._closed = 0, False
        self._submitting = False
        self._closing, self._shutdown_prepared = False, False
        self._close_visible_timer = None
        self._callback_depth = 0
        self._task_ids, self._export_jobs, self._wave_jobs = set(), {}, {}
        self._job_ids, self._auto_remedy_seen, self._cancelled_tasks = set(), set(), set()
        self._preparation_sources = {}
        self._modes, self._play_intent, self._wave_signatures = {}, {}, {}
        self._text_chain, self._failed_texts = {}, {}
        self._text_lock = threading.Lock()
        self._text_conflicts = set()
        self._log_task_id, self._slot_tasks = "", {}
        self._completion_snapshot, self._completion_seen = {}, {}
        self._completion_jobs, self._completion_failed, self._completion_blocked = {}, {}, {}
        self.signals = _Signals(self)
        self.signals.completed.connect(self._completed, Qt.ConnectionType.QueuedConnection)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        view.controller = self
        self._connect()

    def _connect(self):
        v = self.view
        v.generate_requested.connect(self.generate)
        v.text_changed.connect(self.edit_text)
        v.slot_selected.connect(self.select_slot)
        v.playback_requested.connect(self.playback)
        v.import_requested.connect(self.import_audio)
        v.silence_requested.connect(self.insert_silence)
        v.allocation_requested.connect(self.allocate)
        v.undo_allocation_requested.connect(self.undo_allocation)
        v.edit_requested.connect(self.edit_track)
        v.export_requested.connect(self.export)
        v.retry_requested.connect(self.retry)
        v.remedy_requested.connect(self.open_manual)
        v.open_table_requested.connect(self.open_table)
        v.save_table_requested.connect(self.save_table)
        v.save_table_as_requested.connect(lambda: self.save_table(choose=True))
        v.reload_table_requested.connect(self.reload_table)
        v.retry_text_requested.connect(self.retry_texts)
        v.cancel_requested.connect(self.cancel)
        v.export_settings_panel.settings_changed.connect(self._settings_changed)
        self.manager.record_changed.connect(self._task_changed)
        self.coordinator.updated.connect(self._adopted)
        self.exporter.attach_manager(self.manager)
        self.exporter.signals.preparation_changed.connect(self._prepared)
        self.exporter.signals.preparations_settled.connect(self._settled)
        self.exporter.signals.delivery_changed.connect(self._delivered)
        self.exporter.signals.finished.connect(self._export_finished)
        self.exporter.signals.progress.connect(self._export_progress)
        self._completion_owner = (getattr(v, 'completion_binding', None) or
                                  getattr(v, 'completion_monitor', None))
        if self._completion_owner is not None:
            self._completion_owner.changed.connect(self._completion_changed)
        self._visible_timer = QTimer(self)
        self._visible_timer.setSingleShot(True)
        self._visible_timer.setInterval(100)
        self._visible_timer.timeout.connect(self._visible_tracks)
        v.tree.verticalScrollBar().valueChanged.connect(self._queue_visible_tracks)
        v.tree.expanded.connect(self._queue_visible_tracks)

    def _queue_visible_tracks(self, *_):
        if not self._closed and not self._closing:
            self._visible_timer.start()

    def _scope(self):
        return self.project, self.project_id, self.speaker_id, self._generation

    @property
    def has_unsaved_writes(self):
        return bool(self._failed_texts or self._write_errors or any(job["writing"]
            and job["scope"] == self._scope() for job in self._jobs.values()))

    @staticmethod
    def _audio_identity(item):
        return tuple((item or {}).get(field) for field in ("project_id", "speaker_id", "item_id",
            "audio_id", "source_id", "task_id", "sha256", "text_revision"))

    def _schedule(self, name, function, callback=None, *, writing=False, on_error=None):
        if (self._closed or self.project is None
                or self._closing and not self._callback_depth):
            return ""
        token, cancelled = uuid.uuid4().hex, threading.Event()
        self._jobs[token] = {"scope": self._scope(), "name": name, "callback": callback,
            "on_error": on_error, "writing": writing, "cancelled": cancelled}
        self.pool.start(_Work(token, function, cancelled, self.signals))
        return token

    def _completed(self, token, result, error, error_kind=""):
        job = self._jobs.pop(token, None)
        if not job:
            return
        # An already accepted operation may finish its transaction chain while
        # closing. Unrelated signals cannot submit a new operation in that gap.
        self._callback_depth += 1
        try:
            # 旧 scope 的结果会被丢弃（切页后不得再落到新上下文）。
            if self._closed or job["scope"] != self._scope():
                return
            if error:
                if job["writing"]:
                    self._write_errors[job["name"]] = error
                if error_kind == LandTextConflict.__name__ and job["name"].startswith("保存台词:"):
                    self._text_conflicts.add(job["name"].partition(":")[2])
                self.view.set_error(tr('{value_1}失败：{value_2}', value_1=_operation_label(job['name']), value_2=localize_message(error)))
                if job["on_error"]:
                    job["on_error"](error)
            else:
                self._write_errors.pop(job["name"], None)
                if job["name"].startswith("保存台词:"):
                    self._text_conflicts.discard(job["name"].partition(":")[2])
                if job["callback"]:
                    try:
                        job["callback"](result)
                    except (ValueError, OSError, TypeError) as exc:
                        self.view.set_error(tr('{value_1}的后续登记失败，已有文件保留：{value_2}', value_1=_operation_label(job['name']), value_2=localize_message(str(exc))))
        finally:
            self._callback_depth -= 1
            # 旧 scope 的结果会被丢弃，但它占用的 busy 状态必须一并释放；
            # 否则切页后返回会停在一个永远 busy、表格空白的页面。
            if not self._closed:
                self._refresh_busy()

    def set_context(self, project, config, project_id, speaker_id, preferred_version="v4"):
        if self._closed:
            raise ValueError(tr('陆战协调页面已关闭；需要由路由重建，不能复用已断开信号的对象。'))
        if self.project is not None and not self.flush_pending():
            raise ValueError(tr('陆战文本或文件写入尚未成功，未切换项目'))
        self._generation += 1
        self.project, self.project_id, self.speaker_id = Path(project).resolve(), project_id, speaker_id
        self.config = copy.deepcopy(config)
        self.store = {}
        self._task_ids.clear()
        self._job_ids.clear()
        self._wave_jobs.clear()
        self._wave_signatures.clear()
        self._play_intent.clear()
        self._text_chain.clear()
        self._failed_texts.clear()
        self._text_conflicts.clear()
        self._log_task_id, self._slot_tasks = "", {}
        self._reset_completed_sources()
        self.view.set_error("")
        self.reload_table()

    def reload_table(self):
        if self._closed or self._closing or not self.project or any(
                job["name"] == "载入台词" and job["scope"] == self._scope()
                for job in self._jobs.values()):
            return
        project, identity, config = self.project, self.project_id, copy.deepcopy(self.config)
        self.view.task_status.setText(tr('正在载入已确认的陆战槽位…'))
        def initialize(_):
            from voicepack_backend.land_voicepack import land_store_template_state
            tools = config.get("workflow") == "tools"
            initialized, needs_upgrade = land_store_template_state(project, tools=tools)
            if initialized:
                return ensure_land_store(project, identity) if needs_upgrade else load_land_store(project)
            lyrics = config.get("lyrics") or {}
            template = None
            if lyrics.get("status") == "pending_parse" and lyrics.get("source_path"):
                from voicepack_backend.project_relocation import resolve_project_path
                source = resolve_project_path(project, lyrics["source_path"])
                template = parse_land_workbook(source, tools=tools)
            return ensure_land_store(project, identity, template=template)
        self._schedule("载入台词", initialize, self._set_store,
            on_error=lambda error: self.view.summary.setText(tr('陆战台词加载失败 · 更多 → 重新载入台词 · {value_1}', value_1=localize_message(error))))
        self._refresh_busy()

    def _set_store(self, store):
        if store.get("project_id") != self.project_id:
            raise ValueError(tr('后台台词不属于当前项目，未显示'))
        if store.get("revision", 0) < self.store.get("revision", 0):
            return
        for identity, row in store.get("items", {}).items():
            before = self._item(identity)
            after = self._audio_item(row)
            if self._audio_identity(before) != self._audio_identity(after):
                self._wave_jobs.pop(identity, None)
                self._wave_signatures.pop(identity, None)
                self._play_intent.pop(identity, None)
        self.store = copy.deepcopy(store)
        shown = copy.deepcopy(store)
        for identity, text in self._failed_texts.items():
            if identity in shown["items"]:
                shown["items"][identity]["text"] = text
        for identity in list(self._text_chain):
            if identity not in self._failed_texts and not any(job["name"] == "保存台词:" + identity for job in self._jobs.values()):
                with self._text_lock:
                    self._text_chain.pop(identity, None)
        self.view.set_store(shown)
        if not self._closing:
            self._visible_timer.start()
        self._refresh_busy()

    def flush_pending(self, timeout=8):
        self._callback_depth += 1
        try:
            self.view.commit_active_editor()
        finally:
            self._callback_depth -= 1
        deadline = time.monotonic() + timeout
        while any(job["writing"] for job in self._jobs.values()) and time.monotonic() < deadline:
            loop = QEventLoop()
            QTimer.singleShot(20, loop.quit)
            loop.exec()
        if any(job["writing"] for job in self._jobs.values()):
            self.view.set_error(tr('项目写入仍在进行，请稍后重试；当前输入保留。'))
            return False
        if self._write_errors:
            self.view.set_error(tr('有未成功保存的修改：{value_1}', value_1='；'.join(self._write_errors.values())))
            return False
        return True

    def edit_text(self, identity, text):
        if self._closing and not self._callback_depth:
            return
        if identity not in self.store.get("items", {}):
            return
        project, text = self.project, str(text)
        row = self.store["items"][identity]
        def write(_):
            current = load_land_store(project)
            actual = current["items"][identity]
            # The chain only advances after a successful write (done/worker
            # below).  A local OSError therefore leaves it at the last
            # confirmed revision and the next edit/retry stays conflict-free.
            with self._text_lock:
                expected_revision, expected_text = self._text_chain.get(
                    identity, (row["text_revision"], row["text"]))
            if actual["text_revision"] != expected_revision or actual["text"] != expected_text:
                if actual["text_revision"] == expected_revision and actual["text"] == text:
                    # Another window already saved the identical text; adopting
                    # it is not an overwrite of newer content.
                    with self._text_lock:
                        self._text_chain[identity] = (actual["text_revision"], actual["text"])
                    return current
                raise LandTextConflict(tr('此槽位已被另一窗口修改，未覆盖较新正文；当前草稿保留，可明确重试并核对差异。'))
            store = update_land_text(project, identity, text, current["revision"])
            saved = store["items"][identity]
            # Advance immediately on the worker thread so an already queued
            # second edit (pool is serial) compares against the real new row
            # instead of racing the GUI-side done() slot.
            with self._text_lock:
                confirmed = self._text_chain.get(identity)
                if confirmed is None or saved["text_revision"] >= confirmed[0]:
                    self._text_chain[identity] = (saved["text_revision"], saved["text"])
            return store
        def done(store):
            self._failed_texts.pop(identity, None)
            self._text_conflicts.discard(identity)
            saved = (store.get("items") or {}).get(identity) or {}
            if saved:
                with self._text_lock:
                    confirmed = self._text_chain.get(identity)
                    if confirmed is None or saved.get("text_revision", 0) >= confirmed[0]:
                        self._text_chain[identity] = (saved["text_revision"], saved["text"])
            self._set_store(store)
        def failed(error):
            # Keep the last confirmed revision; a later edit or retry reads it.
            self._failed_texts[identity] = text
        self._schedule("保存台词:" + identity, write, done, writing=True, on_error=failed)

    def retry_texts(self):
        if self._closing:
            return
        if not self._failed_texts:
            self.view.set_error(tr('暂无未保存的台词。'))
            return
        project, pending = self.project, copy.deepcopy(self._failed_texts)
        def reviewed(current):
            if not self._confirm(tr('重试保存台词'), tr('将保留的 {value_1} 条草稿写入项目。若其他窗口已修改相同槽位，此次确认明确采用本窗口草稿；音频和历史保留。继续？', value_1=len(pending))):
                return
            for identity, text in pending.items():
                row = current["items"][identity]
                with self._text_lock:
                    self._text_chain[identity] = (row["text_revision"], row["text"])
                self.edit_text(identity, text)
        self._schedule("读取台词冲突", lambda _: load_land_store(project), reviewed)

    def _settings(self, *, frozen=False):
        return copy.deepcopy(self.view.export_settings_panel.snapshot() if frozen else self.view.export_settings_panel.values())

    def _row(self, identity):
        return self.store.get("items", {}).get(identity)

    def _item(self, identity):
        row = self._row(identity)
        return self._audio_item(row) if row else {}

    def _audio_item(self, row):
        return land_audio_item(row)

    def _export_routes(self, project, settings, rows):
        return land_export_directories(project, settings, rows)

    def _manual_scope(self):
        return "land"

    def generate(self, identity):
        if self._closing:
            return
        if self._submitting:
            return
        self._submitting = True
        try:
            if not self.flush_pending():
                return
            row = self._row(identity)
            if not row or not row.get("text", "").strip():
                raise ValueError(tr('此槽位台词为空；请填写台词或明确导入音频/插入静音'))
            if row.get("current_audio") and not self._confirm(tr('重新生成'), tr('新生成成功后采用新结果；旧音频及其音轨保留在历史中。继续？')):
                return
            if not self.view.settings_panel.save_current():
                return
            frozen = freeze_land_item(self.store, identity, overwrite=True)
            if not frozen:
                raise ValueError(tr('此槽位尚无可生成正文'))
            context = {"items": [copy.deepcopy(frozen)]}
            request = self.view.settings_panel.request_for_items([frozen], context, context_key="land_context")
            request = replace(request, postprocess_settings=self._settings(frozen=True))
            task_id = self.manager.submit(request)
            self.view.session_controls.generation_started()
            self._task_ids.add(task_id)
            self._slot_tasks[identity] = task_id
            self._log_task_id = task_id
            self.view.set_log_task(task_id)
            self.view.task_submitted.emit(task_id)
            self.view.set_slot_state(identity, "queued", tr('文本、模型、参考与处理设置已冻结'))
            self.view.set_error("")
            self._refresh_busy()
        except (ValueError, OSError) as exc:
            self.view.set_error(tr('无法生成：{value_1}', value_1=localize_message(str(exc))))
        finally:
            self._submitting = False

    def _task_changed(self, task_id):
        if self._closed or self.project is None:
            return
        record = self.manager.get(task_id)
        if (not record or Path(record.request.project_path).resolve() != self.project
                or record.request.speaker_id != self.speaker_id
                or not record.request.parameters.get("land_context")):
            return
        self._task_ids.add(task_id)
        for item in record.request.parameters["land_context"]["items"]:
            identity = item["item_id"]
            self._slot_tasks[identity] = task_id
            if record.status in ACTIVE_STATUSES:
                self.view.set_slot_state(identity, str(record.status), record.message or record.stage)
            elif str(record.status) in {"failed", "cancelled", "interrupted"}:
                self.view.set_slot_state(identity, "failed", record.error or record.message)
        selected = self._selected_identity()
        if selected:
            self._log_task_id = self._slot_tasks.get(selected, "")
        else:
            self._log_task_id = task_id
        self.view.set_log_task(self._log_task_id)
        self.view.set_progress(None if record.progress is None and record.status in ACTIVE_STATUSES
            else (record.progress or 0) * 100, str(record.message or record.stage or record.status))
        self._refresh_busy()

    def _adopted(self, project, store, task_id, error):
        if self._closed or self.project is None or Path(project).resolve() != self.project:
            return
        owner = self.manager.get(task_id)
        if (not owner or owner.request.speaker_id != self.speaker_id
                or owner.request.project_id != self.project_id):
            return
        if error:
            self.view.set_error(tr('生成产物登记失败；实际文件保留：{value_1}', value_1=localize_message(str(error))))
        elif store:
            self._set_store(store)
            for identity in store.get("apply_summary", {}).get("adopted", []):
                self.select_slot(identity)
        self._refresh_busy()

    def _refresh_busy(self):
        active = []
        if self.project is not None:
            active = [record for record in self.manager.records()
                if record.status in ACTIVE_STATUSES and Path(record.request.project_path).resolve() == self.project]
        writes = any((job["writing"] and not job["name"].startswith("保存台词:"))
            or job["name"] == "载入台词" for job in self._jobs.values())
        exports = any(job["scope"] == self._scope() for job in self._export_jobs.values())
        self.view.set_busy(bool(active or writes or exports))

    def select_slot(self, identity):
        if self._closed or self._closing:
            return
        if self._selected_identity() == identity and self._adopt_completed(identity):
            return
        if self._selected_identity() == identity:
            # Visible-track prefetch also calls select_slot(); only the slot the
            # user actually selected owns the log panel.
            self._log_task_id = self._slot_tasks.get(identity, "")
            self.view.set_log_task(self._log_task_id)
        item = self._item(identity)
        if not item or identity in self._completion_blocked:
            return
        settings = self._settings()
        self.exporter.load_track(self.project, self.project_id, item, settings,
            speaker_id=item["speaker_id"], task_id=item["task_id"])
        self._bind(identity)

    def _reset_completed_sources(self):
        enable_wave = getattr(getattr(self.view, 'wave', None), 'setEnabled', None)
        if callable(enable_wave):
            enable_wave(True)
        for token in self._completion_jobs.values():
            if token in self._jobs:
                self._jobs[token]['cancelled'].set()
        self._completion_snapshot, self._completion_seen = {}, {}
        self._completion_jobs, self._completion_failed, self._completion_blocked = {}, {}, {}

    def _selected_identity(self):
        selected = getattr(self.view, '_active_slot', '')
        current = getattr(self.view, 'current_slot_id', None)
        return (current() if callable(current) else '') or selected

    def _completion_context_matches(self):
        owner = self._completion_owner
        context = getattr(owner, '_context', None)
        if not context or not self.project or Path(context[0]).resolve() != self.project:
            return False
        config = context[-1]
        return (config.get('project_id') in (None, '', self.project_id) and
                (self.config.get('category') != 'air' or
                 config.get('language') == getattr(self, 'language', self.config.get('language'))))

    @staticmethod
    def _completed_identity(completed):
        return (str((completed or {}).get('path', '')), tuple((completed or {}).get('fingerprint') or ()))

    def _observed_completion(self, identity):
        """Freeze the existing observation only; no new filesystem operation."""
        if not self._completion_context_matches():
            return None
        snapshot = (self._completion_snapshot or getattr(self._completion_owner, 'snapshot', None) or
                    getattr(self.view, '_completion_snapshot', None) or {})
        completed = snapshot.get('completed', {}).get(identity)
        if not completed or not completed.get('path') or not completed.get('fingerprint'):
            return None
        return {'path': str(completed['path']), 'fingerprint': list(completed['fingerprint'])}

    def _completion_changed(self, snapshot):
        if self._closed or self._closing or not self._completion_context_matches():
            return
        self._completion_snapshot = copy.deepcopy(snapshot)
        identity = self._selected_identity()
        if identity and self._row(identity):
            self.select_slot(identity)

    def _completion_unsaved(self, identity):
        if self.has_unsaved_writes or getattr(self.view, '_text_dirty', False):
            return True
        tree = getattr(self.view, 'tree', None)
        if tree is not None and tree.state() == QAbstractItemView.State.EditingState:
            return True
        wave = getattr(self.view, 'wave', None)
        return identity == getattr(self.view, '_active_slot', '') and bool(getattr(wave, 'selection', None))

    def _completion_warning(self, identity, message):
        self._completion_blocked[identity] = message
        self._play_intent.pop(identity, None)
        self._wave_jobs.pop(identity, None)
        self._wave_signatures.pop(identity, None)
        # Keep the private base and unsaved selection visible. Only playback
        # stops: an old waveform must never masquerade as the changed file.
        if identity == getattr(self.view, '_active_slot', ''):
            self.view.player.stop()
            self.view.player.set_audio(None)
        self.view.set_slot_state(identity, 'error', message)
        self.view.set_error(message)

    def _adopt_completed(self, identity):
        """Consume the existing exact-route snapshot, never create a scanner."""
        if not self._completion_context_matches():
            return False
        has_active = getattr(getattr(self, 'manager', None), 'has_active', None)
        if callable(has_active) and has_active(self.project):
            # A previous export must not compete with the new generation's
            # source registration. Existing private tracks remain readable.
            return False
        if not self._completion_snapshot:
            self._completion_snapshot = copy.deepcopy(getattr(self._completion_owner, 'snapshot', None) or
                getattr(self.view, '_completion_snapshot', None) or {})
        row = self._row(identity)
        if not row:
            return False
        completed = self._completion_snapshot.get('completed', {}).get(identity)
        if not completed:
            metadata = (row.get('current_audio') or {}).get('metadata') or {}
            prior = metadata.get('completed_export')
            reason = (self._completion_snapshot.get('incomplete', {}).get(identity) or
                      self._completion_snapshot.get('unknown', {}).get(identity))
            if reason and isinstance(metadata.get('completion_observed'), dict) and not prior:
                # This source merely observed a pre-existing export when the
                # user explicitly imported independent audio. Its private base
                # does not depend on that unrelated directory file surviving.
                self._completion_blocked.pop(identity, None)
                self.view.set_error(tr('正式成品已移走、改变或无法读取；项目内原音轨与历史保留。{reason}', reason=localize_message(str(reason))))
                return False
            if reason and (prior or identity in self._completion_seen):
                self._completion_warning(identity, tr('正式成品已移走、改变或无法读取；项目内原音轨与历史保留。{reason}', reason=localize_message(str(reason))))
                return True
            return False
        signature = self._completed_identity(completed)
        current_identity = self._audio_identity(self._item(identity))
        if identity in self._completion_jobs:
            return True
        if self._completion_seen.get(identity) == (signature, current_identity):
            self._completion_blocked.pop(identity, None)
            return False
        observed = ((row.get('current_audio') or {}).get('metadata') or {}).get('completion_observed')
        if isinstance(observed, dict) and self._completed_identity(observed) == signature:
            self._completion_seen[identity] = (signature, current_identity)
            self._completion_blocked.pop(identity, None)
            return False
        if self._completion_failed.get(identity) == (signature, current_identity):
            return True  # A refresh is not permission to retry a failed write.
        if self._completion_unsaved(identity):
            self._completion_warning(identity, tr('正式成品有更新；请先保存文字、完成或清除选区，再重新选择此槽位。当前编辑未覆盖。'))
            return True
        project, speaker, config = self.project, self.speaker_id, copy.deepcopy(self.config)
        if config.get('category') == 'air':
            config['language'] = getattr(self, 'language', config.get('language'))
        row, completed = copy.deepcopy(row), copy.deepcopy(completed)
        settings, revision = self._settings(), self.store.get('revision')
        name = '载入正式成品:' + identity
        self._completion_blocked[identity] = tr('正在载入已核验的正式成品…')
        self._play_intent.pop(identity, None)
        enable_wave = getattr(getattr(self.view, 'wave', None), 'setEnabled', None)
        if callable(enable_wave):
            enable_wave(False)
        def adopt(cancelled):
            from voicepack_backend.land_audio import adopt_completed_export
            return adopt_completed_export(project, row, completed, settings, config,
                speaker_id=speaker, expected_revision=revision, cancelled=cancelled)
        def done(result):
            if callable(enable_wave):
                enable_wave(True)
            if self._audio_identity(self._item(identity)) != current_identity:
                self._completion_jobs.pop(identity, None)
                return
            self._set_store(result['store'])
            item, track = self._item(identity), result['track']
            fresh = self._completion_snapshot.get('completed', {}).get(identity)
            if self._completed_identity(fresh) != signature:
                self._completion_jobs.pop(identity, None)
                self._completion_warning(identity, tr('正式成品有更新；请先保存文字、完成或清除选区，再重新选择此槽位。当前编辑未覆盖。'))
                if fresh and self._selected_identity() == identity and not self._completion_unsaved(identity):
                    self.select_slot(identity)
                return
            self._completion_seen[identity] = (signature, self._audio_identity(item))
            self._completion_blocked.pop(identity, None)
            self._completion_failed.pop(identity, None)
            self._completion_jobs.pop(identity, None)
            self._wave_jobs.pop(identity, None)
            self._wave_signatures.pop(identity, None)
            self.exporter.refresh_track(project, item, track)
            self._bind(identity)
        def failed(error):
            if callable(enable_wave):
                enable_wave(True)
            self._completion_jobs.pop(identity, None)
            self._write_errors.pop(name, None)
            self._completion_failed[identity] = (signature, current_identity)
            message = tr('正式成品载入失败，原音轨保留；可重试。{reason}', reason=localize_message(str(error)))
            self._completion_warning(identity, message)
            def read_current(_cancelled):
                if config.get('category') == 'air':
                    from voicepack_backend.air_voicepack import load_air_store
                    return load_air_store(project)
                return load_land_store(project)
            def restored(store):
                self._set_store(store)
                self._completion_failed[identity] = (signature, self._audio_identity(self._item(identity)))
                self._completion_warning(identity, message)
            self._schedule('读取已登记音频', read_current, restored)
        self._completion_jobs[identity] = self._schedule(name, adopt, done, writing=True, on_error=failed)
        self.view.set_slot_state(identity, 'pending', self._completion_blocked[identity])
        self._refresh_busy()
        return True

    def _visible_tracks(self):
        if self._closed or self._closing or not self.project:
            return
        tree = self.view.tree
        index = tree.indexAt(tree.viewport().rect().topLeft())
        if not index.isValid():
            index = self.view.model.index(0, 0)
        visited = 0
        while index.isValid() and visited < 32:
            if tree.visualRect(index).top() > tree.viewport().height():
                break
            if index.data(Qt.ItemDataRole.UserRole + 1) == "slot":
                self.select_slot(index.data(Qt.ItemDataRole.UserRole + 2))
            index = tree.indexBelow(index)
            visited += 1

    def playback(self, identity, mode, user_play=False):
        if identity not in self.store.get("items", {}):
            return
        self._modes[identity] = 'prepared'
        if user_play:
            self._play_intent[identity] = (self._scope(), self._audio_identity(self._item(identity)), self._modes[identity])
        else:
            self._play_intent.pop(identity, None)
        self.select_slot(identity)

    def _bind(self, identity):
        if self._closing or identity in self._completion_blocked:
            return
        item = self._item(identity)
        if not item:
            return
        settings = self._settings()
        prepared = self.exporter.preparation_record(self.project, item, settings)
        state = (prepared or {}).get("state", "pending")
        self.view.set_slot_state(identity, state, (prepared or {}).get("error", ""))
        mode = 'prepared'
        token = (self._scope(), self._audio_identity(item), mode,
            (prepared or {}).get("base_id"), (prepared or {}).get("edit_revision"),
            (prepared or {}).get("export_sha256"), state)
        if self._wave_jobs.get(identity) == token:
            return
        if self._wave_signatures.get(identity) == token:
            self._play_ready(identity, item, mode)
            return
        self._wave_jobs[identity] = token
        project = self.project
        def read(_):
            exported = get_export_record(project, item)
            descriptor = resolve_playback_source(mode, item, settings, prepared, exported)
            descriptor.update(source=mode, preparation=copy.deepcopy(prepared))
            if item.get("source_kind") != "generated":
                provenance = {"external": tr('外部原音频副本已保留'), "copy": tr('已确认复制来源已保留'),
                    "silence": tr('指定静音文件已保留')}.get(item.get("source_kind"), tr('原音频副本已保留'))
                descriptor["message"] = descriptor.get("message", "").replace(tr('GSV生成音频已保留'), provenance)
            path = descriptor.get("path")
            if path:
                if file_hash(path) != descriptor["sha256"]:
                    raise ValueError(tr('试听文件已改变；没有用缓存或原音频冒充当前结果'))
                pcm = read_pcm_wave(path)
                frames, rate = native_track_timeline(prepared or {})
                if not frames or not rate:
                    raise ValueError(tr('已处理音轨缺少明确的基底时间坐标'))
                if abs(pcm["frames"] / pcm["rate"] - frames / rate) > max(1 / pcm["rate"], 1 / rate) + 1e-9:
                    raise ValueError(tr('试听规格与基底时长不一致，未混用选区坐标'))
                descriptor["wave"] = {"peaks": waveform_peaks(pcm, bins=600), "frames": frames, "sample_rate": rate}
                descriptor["private_copy"] = descriptor.get("role") == "export"
            return descriptor
        def done(descriptor):
            latest = self.exporter.preparation_record(self.project, self._item(identity), self._settings()) or {}
            if (self._wave_jobs.get(identity) != token
                    or self._audio_identity(self._item(identity)) != self._audio_identity(item)
                    or identity in self._completion_blocked
                    or any(latest.get(field) != (prepared or {}).get(field)
                        for field in ("base_id", "edit_revision", "export_sha256", "state"))):
                return
            self._wave_jobs.pop(identity, None)
            self._wave_signatures[identity] = token
            self.view.set_playback(identity, descriptor, prepared)
            self._play_ready(identity, item, mode)
        def failed(error):
            if self._wave_jobs.get(identity) == token:
                self._wave_jobs.pop(identity, None)
                self.view.set_playback(identity, {"source": mode, "state": "error", "message": error})
        self._schedule("读取音轨", read, done, on_error=failed)

    def _play_ready(self, identity, item, mode):
        descriptor = self.view._descriptors.get(identity) or {}
        if (identity == self.view._active_slot and descriptor.get("path")
                and descriptor.get("source") == mode
                and self._play_intent.get(identity) == (self._scope(), self._audio_identity(item), mode)):
            self._play_intent.pop(identity, None)
            self.view.player.replay()

    def _prepared(self, project, key, record):
        if self._closed or not self.project or Path(project).resolve() != self.project:
            return
        for identity, row in self.store.get("items", {}).items():
            item = self._audio_item(row)
            if item and item_export_key(item) == key:
                self._wave_signatures.pop(identity, None)
                self._bind(identity)
                break

    def _delivered(self, project, key, record):
        self._prepared(project, key, record)

    def _settings_changed(self, *_):
        # Sound settings do not invalidate an existing confirmed base. Only the
        # selected delivery specification may need a new private conversion.
        self._wave_signatures.clear()
        if self.view._active_slot:
            self.select_slot(self.view._active_slot)

    def _confirm(self, title, message):
        return QMessageBox.question(self.view, title, message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes

    def import_audio(self, identity, path):
        if self._closing:
            return
        if not self.flush_pending() or identity not in self.store.get("items", {}):
            return
        if not path:
            path, _ = QFileDialog.getOpenFileName(self.view, tr('导入已裁音频'), "", tr('PCM WAV (*.wav);;所有文件 (*)'))
        if not path:
            return
        row = self._row(identity)
        if row.get("current_audio") and not self._confirm(tr('替换当前音频'), tr('导入副本会成为此槽位的新来源；旧成果保留在历史中。继续？')):
            return
        try:
            settings = self._settings(frozen=True)
            language = self.view.settings_panel.settings().get("text_lang", "all_zh")
        except (ValueError, OSError) as exc:
            self.view.set_error(str(exc))
            return
        project, speaker, revision = self.project, self.speaker_id, self.store["revision"]
        metadata = {'target_language': language}
        observed = self._observed_completion(identity)
        if observed:
            metadata['completion_observed'] = observed
        self._schedule("导入音频", lambda cancelled: register_land_source(project, identity, path, "external", speaker,
            revision, metadata=metadata, cancelled=cancelled),
            lambda store: self._registered(store, [identity], settings), writing=True)
        self._refresh_busy()

    def _registered(self, store, identities, settings):
        # An explicit import/copy/silence action wins over the directory result
        # already observed at that moment. Bind the observation to the NEW
        # source before set_store emits any completion/selection callbacks.
        # A later path/fingerprint change remains eligible for normal adoption.
        snapshot = self._completion_snapshot
        if not snapshot:
            snapshot = (getattr(self._completion_owner, 'snapshot', None) or
                        getattr(self.view, '_completion_snapshot', None) or {})
        rows = store.get('items', {})
        if self.config.get('category') == 'air':
            rows = store.get('languages', {}).get(getattr(self, 'language', ''), {}).get('items', {})
        for identity in identities:
            self._completion_seen.pop(identity, None)
            self._completion_failed.pop(identity, None)
            self._completion_blocked.pop(identity, None)
            completed = snapshot.get('completed', {}).get(identity)
            row = rows.get(identity)
            if completed and row:
                self._completion_seen[identity] = (self._completed_identity(completed),
                    self._audio_identity(self._audio_item(row)))
        self._set_store(store)
        for identity in identities:
            item = self._item(identity)
            if not item:
                continue
            if item.get("source_kind") in {"copy", "silence"}:
                job_id = self.exporter.adopt_land_source(self.project, self.project_id, item, settings,
                    ffmpeg_path=str(get_tool_paths().export_ffmpeg))
            else:
                job_id = self.exporter.ensure_prepared(self.project, self.project_id, item, settings,
                    ffmpeg_path=str(get_tool_paths().export_ffmpeg))
            if job_id:
                self._job_ids.add(job_id)
                self._preparation_sources[job_id] = item["task_id"]
            self._wave_signatures.pop(identity, None)
            self.select_slot(identity)

    def insert_silence(self, identity):
        if self._closing:
            return
        if not self.flush_pending() or identity not in self.store.get("items", {}):
            return
        if not self._confirm(tr('插入0.1秒静音'), tr('为此槽位保存明确的0.1秒全零PCM文件。不会做响度统一或填入台词；旧音频保留历史。继续？')):
            return
        try:
            settings = self._settings(frozen=True)
            language = self.view.settings_panel.settings().get("text_lang", "all_zh")
        except (ValueError, OSError) as exc:
            self.view.set_error(str(exc))
            return
        project, speaker, revision = self.project, self.speaker_id, self.store["revision"]
        def create(cancelled):
            with project_write_scope(project):
                directory = processing_path(project, "cache") / "land_silence" / uuid.uuid4().hex
                directory.mkdir(parents=True, exist_ok=False)
                path = directory / "0.1s.wav"
                with wave.open(str(path), "wb") as audio:
                    audio.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
                    audio.writeframes(b"\0\0" * 4800)
                return register_land_source(project, identity, path, "silence", speaker, revision,
                    metadata={"target_language": language}, cancelled=cancelled)
        self._schedule("插入静音", create, lambda store: self._registered(store, [identity], settings), writing=True)
        self._refresh_busy()

    def allocate(self, family_id, mode):
        if self._closing:
            return
        if not self.flush_pending():
            return
        families = self.store.get("families", [])
        family = next((family for family in families if family["family_id"] == family_id), None)
        if not family:
            self.view.set_error(tr('没有来自已审核映射的触发家族；未推测合并'))
            return
        project, speaker, store = self.project, self.speaker_id, copy.deepcopy(self.store)
        selected = self.view.selected_slot_ids()
        def sources(_):
            ready = {}
            for identity in family["member_ids"]:
                item = self._audio_item(store["items"][identity])
                if not item:
                    continue
                track = get_track(project, item, verify_file=True)
                if track:
                    validate_track_record(project, track, item)
                    ready[identity] = {"item": item, "track": track}
            return ready
        def preview(ready):
            plan = self._confirm_allocation(family, store, ready, mode, selected)
            if plan is None:
                return
            specs = []
            for assignment in plan.assignments:
                if assignment.action == "keep":
                    continue
                source = ready[assignment.source_slot_id]
                specs.append({"slot_id": assignment.target_slot_id, "source_path": source["track"]["audio_path"],
                    "kind": "copy", "speaker_id": speaker, "metadata": {"source_item": source["item"],
                        "source_track": source["track"], "target_language": source["item"].get("target_language", "all_zh")}})
            if not specs:
                self.view.task_status.setText(tr('没有需要写入的槽位；已有成果保持不变。'))
                return
            settings = self._settings(frozen=True)
            identities = [spec["slot_id"] for spec in specs]
            self._schedule("分配槽位", lambda cancelled: register_land_sources(project, specs, store["revision"], cancelled=cancelled),
                lambda result: self._registered(result, identities, settings), writing=True)
            self._refresh_busy()
        self._schedule("核对分配来源", sources, preview)

    def _confirm_allocation(self, family, store, ready, mode, selected):
        if not ready:
            self.view.set_error(tr('当前家族还没有经过确认的可复制音轨。'))
            return None
        dialog = QDialog(self.view)
        dialog.setWindowTitle(tr('槽位分配预览'))
        dialog.resize(820, 580)
        theme.apply_style(dialog,
            "QListWidget, QTableWidget { background: white; border: 1px solid #DED8D0;"
            " border-radius: %dpx; gridline-color: transparent; }"
            "QHeaderView { background: transparent; border: 0; }"
            "QHeaderView::section { background: #FAF8F5; color: #716B65; border: 0;"
            " border-bottom: 1px solid #DED8D0; padding: 6px 8px; }"
            "QHeaderView::section:first { border-top-left-radius: %dpx; }"
            "QHeaderView::section:last { border-top-right-radius: %dpx; }"
            % ((theme.radius("control"),) * 3))
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(tr('明确选择来源，再核对源 → 目标。音轨内容先暂存，确认前不写入任何槽位。')))
        selector = QListWidget()
        selector.setMaximumHeight(125)
        chosen = set(selected) & set(ready)
        if not chosen:
            chosen = {key for key, value in ready.items() if value["item"].get("source_kind") != "copy"} or set(ready)
        for identity in family["member_ids"]:
            if identity in ready:
                option = QListWidgetItem(store["items"][identity]["filename"])
                option.setData(Qt.ItemDataRole.UserRole, identity)
                option.setFlags(option.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                option.setCheckState(Qt.CheckState.Checked if identity in chosen else Qt.CheckState.Unchecked)
                selector.addItem(option)
        layout.addWidget(selector)
        modes = ScrollSafeComboBox()
        modes.addItem(tr('仅补齐空位 · 循环复制，保留已有槽位'), "fill")
        modes.addItem(tr('重排分配 · 循环填入全部槽位'), "rearrange")
        modes.addItem(tr('旧平均分配 · 三元组（至少9槽且3整除）'), "average")
        modes.setCurrentIndex(modes.findData(mode))
        layout.addWidget(modes)
        table = QTableWidget(0, 3)
        table.setHorizontalHeaderLabels([tr('来源音轨'), tr('目标文件'), tr('操作')])
        table.setEditTriggers(table.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setStretchLastSection(True)
        table.setColumnWidth(0, 300)
        table.setColumnWidth(1, 300)
        layout.addWidget(table, 1)
        status = QLabel()
        status.setWordWrap(True)
        layout.addWidget(status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        apply = buttons.addButton(tr('确认分配'), QDialogButtonBox.ButtonRole.AcceptRole)
        apply.setStyleSheet("background:#eb943f;color:white;padding:7px 16px;border:0;border-radius:6px;")
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        value = {"plan": None}
        def update(*_):
            ids = [selector.item(index).data(Qt.ItemDataRole.UserRole) for index in range(selector.count())
                if selector.item(index).checkState() == Qt.CheckState.Checked]
            try:
                occupied = [identity for identity in family["member_ids"] if store["items"][identity].get("current_audio")]
                plan = build_allocation_plan(family["family_id"], family["member_ids"], ids, occupied,
                    mode=modes.currentData())
                value["plan"] = plan
                table.setRowCount(len(plan.assignments))
                for number, entry in enumerate(plan.assignments):
                    for column, text in enumerate((store["items"][entry.source_slot_id]["filename"],
                            store["items"][entry.target_slot_id]["filename"],
                            {"keep": tr('保留'), "overwrite": tr('替换并保留历史'), "fill": tr('填入空位')}[entry.action])):
                        table.setItem(number, column, QTableWidgetItem(text))
                status.setText(tr('写入 {value_1} 槽 · 保留 {value_2} 槽{value_3}', value_1=sum((entry.action != 'keep' for entry in plan.assignments)), value_2=len(plan.preserved_slot_ids), value_3=tr(' · 将覆盖已有当前音频，点击确认即明确同意；历史和撤销保留。') if plan.requires_overwrite_confirmation else tr(' · 不覆盖已有音轨。')))
                apply.setEnabled(bool(plan.assignments))
            except ValueError as exc:
                value["plan"] = None
                table.setRowCount(0)
                status.setText(str(exc))
                apply.setEnabled(False)
        selector.itemChanged.connect(update)
        modes.currentIndexChanged.connect(update)
        apply.clicked.connect(dialog.accept)
        update()
        return value["plan"] if dialog.exec() == QDialog.DialogCode.Accepted else None

    def undo_allocation(self):
        if self._closing:
            return
        if not self.flush_pending() or not self.store.get("undo"):
            return
        if not self._confirm(tr('撤销上次音频变更'), tr('恢复上次操作前的槽位音频和已确认音轨。原文件、音轨基底和历史不会删除。继续？')):
            return
        project, revision = self.project, self.store["revision"]
        changed = [entry["item_id"] for entry in self.store["undo"][-1]["items"]]
        def undo(_):
            store = undo_current_audio(project, revision)
            records = {}
            for identity in changed:
                item = land_audio_item(store["items"][identity])
                if item:
                    records[identity] = restore_land_track(project, item)
            return store, records
        def done(result):
            store, records = result
            self._set_store(store)
            for identity, track in records.items():
                if track:
                    self.exporter.refresh_track(project, self._item(identity), track)
                self._wave_signatures.pop(identity, None)
                self.select_slot(identity)
        self._schedule("撤销分配", undo, done, writing=True)
        self._refresh_busy()

    def edit_track(self, identity, operation, selection):
        if self._closing:
            return
        item = self._item(identity)
        track = self.exporter.preparation_record(self.project, item, self._settings()) if item else None
        if not track or track.get("state") != "ready":
            self.view.set_error(tr('已确认音轨尚未就绪，不能裁剪或撤销；没有重新运行响度处理。'))
            return
        project = self.project
        def done(record):
            self._wave_signatures.pop(identity, None)
            self.exporter.refresh_track(project, item, record)
        self._schedule("剪辑音轨", lambda cancelled: commit_track_edit(project, item, track, operation, selection,
            cancelled=cancelled), done, writing=True)
        self._refresh_busy()

    def export(self, identities, *, delivery_override=None):
        if self._closing:
            return
        if not self.flush_pending() or not identities:
            return
        try:
            settings = self._settings(frozen=True)
            if delivery_override:
                settings.update(copy.deepcopy(delivery_override))
            project, scope = self.project, self._scope()
            rows = {identity: copy.deepcopy(self._row(identity)) for identity in identities if self._row(identity)}
            frozen_items = {identity: self._audio_item(row) for identity, row in rows.items() if row.get("current_audio")}
            def inspect(_):
                found = {}
                routes = self._export_routes(project, settings, [rows[identity] for identity in frozen_items])
                for identity, item in frozen_items.items():
                    if rows[identity].get("status") == "stale":
                        continue
                    track = get_track(project, item, verify_file=True)
                    if track:
                        found[identity] = (track, routes[identity])
                return found
            self._schedule("核验导出音轨", inspect,
                lambda found: self._publish_verified(rows, frozen_items, found, settings, scope))
            self.view.task_status.setText(tr('正在核验已有音轨，随后安全导出；不会运行响度处理。'))
        except (ValueError, OSError) as exc:
            self.view.set_error(tr('无法导出：{value_1}', value_1=localize_message(str(exc))))

    def _publish_verified(self, rows, frozen_items, found, settings, scope):
        if self._scope() != scope:
            return
        try:
            by_group = {}
            blocked = []
            for identity, row in rows.items():
                item = frozen_items.get(identity)
                candidate = found.get(identity)
                if not item or not candidate or self._audio_identity(self._item(identity)) != self._audio_identity(item):
                    blocked.append(row["filename"] if row else identity)
                    continue
                track, destination = candidate
                self.exporter.refresh_track(self.project, item, track)
                by_group.setdefault(str(destination), []).append((item, track))
            for destination, pairs in by_group.items():
                items = [pair[0] for pair in pairs]
                expected, replace_existing = confirm_export_targets(self.view, destination, items)
                if expected is None or self._scope() != scope:
                    continue
                arguments = {"operation": "publish", "items": items, "destination": destination,
                    "project_path": self.project, "project_id": self.project_id, "speaker_id": self.speaker_id,
                    "task_id": uuid.uuid4().hex, "settings": settings, "preview": False,
                    "track_records": {item["item_id"]: record for item, record in pairs},
                    "replace_existing": replace_existing, "expected_targets": expected,
                    "ffmpeg_path": str(get_tool_paths().export_ffmpeg),
                    "protected_paths": reference_protected_paths(current=self.view.settings_panel.settings())}
                identifier = self.exporter.start(arguments)
                self._export_jobs[identifier] = {"scope": scope, "items": items, "destination": str(destination)}
            if blocked:
                self.view.set_error(tr('{value_1} 槽未导出：文本已修改或音轨尚未确认。{value_2}', value_1=len(blocked), value_2='、'.join(blocked[:5])))
            self._refresh_busy()
        except (ValueError, OSError) as exc:
            self.view.set_error(tr('无法导出：{value_1}', value_1=localize_message(str(exc))))

    def _export_progress(self, identifier, done, total):
        if identifier in self._export_jobs:
            self.view.set_progress(done / max(1, total) * 100, tr('安全导出 {value_1}/{value_2} · 不重复响度处理', value_1=done, value_2=total))

    def _export_finished(self, identifier, result, error):
        job = self._export_jobs.pop(identifier, None)
        self._job_ids.discard(identifier)
        self._preparation_sources.pop(identifier, None)
        if not job or job["scope"] != self._scope() or self._closed:
            return
        if error:
            self.view.set_error(tr('导出失败，旧成品和原音频保留：{value_1}', value_1=localize_message(error)))
        else:
            self.view.task_status.setText(tr('导出完成 · {value_1}', value_1=job['destination']))
            failures = (result or {}).get("failures", [])
            if failures:
                self.view.set_error(tr('{value_1} 条未发布；其余成功项保留。{value_2}', value_1=len(failures), value_2=str(failures[0].get('error', ''))))
            for item in job["items"]:
                identity = item["item_id"]
                self._wave_signatures.pop(identity, None)
                self.select_slot(identity)
        peak_failure = next((entry for entry in (result or {}).get("failures", [])
            if entry.get("category") == "track_peak_exceeded" or entry.get("code") == "track_peak_exceeded"), None)
        if peak_failure and not (result or {}).get("cancelled"):
            scope = self._scope()
            QTimer.singleShot(0, lambda: self._peak_action(peak_failure)
                if not self._closed and self._scope() == scope else None)
        self._refresh_busy()

    def _peak_action(self, failure):
        action = choose_track_peak_action(self.view, failure)
        if action == "adjust":
            self.view.export_settings_panel.toggle.setChecked(True)
            self.view.export_settings_panel.rate.setFocus()
        elif action == "native":
            specification = failure.get("native_specification") or {}
            identity = failure.get("item_id")
            if identity and specification.get("sample_rate") and specification.get("channels"):
                self.export([identity], delivery_override={"sample_rate": None,
                    "channels": specification["channels"], "format": "wav", "encoding": "pcm_s16le"})

    def retry(self, identity):
        if self._closing:
            return
        if identity in self._completion_failed:
            self._completion_failed.pop(identity, None)
            if self._adopt_completed(identity):
                return
        item = self._item(identity)
        if item:
            identifier = self.exporter.retry_preparation(self.project, self.project_id, item, self._settings(),
                ffmpeg_path=str(get_tool_paths().export_ffmpeg))
            if identifier:
                self._job_ids.add(identifier)
                self._preparation_sources[identifier] = item["task_id"]
                self._cancelled_tasks.discard(item["task_id"])

    def _settled(self, project):
        if self._closed or self._closing or not self.project or Path(project).resolve() != self.project or not self.view.isVisible():
            return
        self.open_manual(automatic=True)

    def open_manual(self, identity="", *, automatic=False):
        if not self.project or self._closed or self._closing:
            return
        project, scope = self.project, self._scope()
        current = {key: self._audio_identity(self._item(key)) for key in self.store.get("order", [])}
        def read(_):
            values = read_manual_failures(project)
            return [value for value in values if value.get("project_id") == scope[1]
                and value.get("speaker_id") == scope[2]
                and value.get("status") == "pending" and value.get("remediable")
                and (value.get("item") or {}).get("scope", "air") == self._manual_scope()
                and (not identity or value["item"].get("item_id") == identity)
                and current.get(value["item"].get("item_id")) == self._audio_identity(value["item"])
                and (not automatic or value.get("task_id") not in self._cancelled_tasks)]
        def done(failures):
            failures = [entry for entry in failures if self._audio_identity(entry["item"])
                == self._audio_identity(self._item(entry["item"].get("item_id")))]
            if automatic:
                failures = [entry for entry in failures if entry["failure_id"] not in self._auto_remedy_seen]
            if not failures:
                if not automatic:
                    self.view.set_error(tr('没有可手动处理的有效响度失败；缺失、损坏或静音请按具体错误处理。'))
                return
            self._auto_remedy_seen.update(entry["failure_id"] for entry in failures)
            from voicepack_ui.manual_export_support import open_manual_remedies
            open_manual_remedies(self.view, coordinator=self.exporter, settings_panel=self.view.export_settings_panel,
                exported=self._queue_visible_tracks, failures=failures, purpose="prepare")
        self._schedule("读取手动处理记录", read, done)

    def _save_path(self):
        remembered = self.store.get("lyrics_path")
        if remembered:
            from voicepack_backend.project_relocation import resolve_project_path
            return resolve_project_path(self.project, remembered)
        return lyrics_directory(self.project, "user") / (self.config.get("name", "陆战项目") + "_" + LAND_LYRICS_TEMPLATE)

    def save_table(self, *, choose=False):
        if self._closing:
            return
        if not self.flush_pending():
            return
        initial = self._save_path()
        path = str(initial)
        if choose:
            path, _ = QFileDialog.getSaveFileName(self.view, tr('台词表另存为'), str(initial), tr('Excel台词表 (*.xlsx)'))
            if not path:
                return
        destination, project = Path(path), self.project
        def inspect(_):
            current = load_land_store(project)
            return current, file_hash(destination) if destination.exists() else None
        def inspected(values):
            frozen_store, expected = values
            if expected is not None and not self._confirm(tr('台词表已存在'), tr('替换此文件并保留备份？原始已审核表不允许覆盖。')):
                return
            def save(_):
                with project_write_scope(project):
                    value = land_template_from_store(frozen_store)
                    result = write_land_workbook(destination, value, overwrite=expected is not None,
                        expected_existing_sha256=expected)
                    try:
                        from voicepack_backend.land_voicepack import remember_land_lyrics_path
                        remembered = remember_land_lyrics_path(project, str(destination), frozen_store["revision"])
                    except (ValueError, OSError) as exc:
                        result["preference_error"] = str(exc)
                        remembered = None
                    return result, remembered
            def saved(values):
                result, remembered = values
                if remembered is not None:
                    self._set_store(remembered)
                self.view.task_status.setText(tr('台词表已保存 · {value_1}', value_1=result['path']))
                if result.get("preference_error"):
                    self.view.set_error(tr('文件已保存，但保存位置未登记；请保留此路径：{value_1} · {value_2}', value_1=result['path'], value_2=result['preference_error']))
            self._schedule("保存台词表", save, saved, writing=True)
            self._refresh_busy()
        self._schedule("核对保存目标", inspect, inspected)

    def open_table(self):
        if self._closing:
            return
        if not self.flush_pending():
            return
        path, _ = QFileDialog.getOpenFileName(self.view, tr('打开陆战台词表'), str(self._save_path().parent), tr('Excel台词表 (*.xlsx)'))
        if not path:
            return
        project, revision, previous = self.project, self.store["revision"], copy.deepcopy(self.store)
        def parsed(value):
            omitted = set(value.get("omitted_item_ids", ()))
            changes = [row for row in value["items"] if row["item_id"] not in omitted
                       and previous["items"][row["item_id"]]["text"] != row["text"]]
            if not changes:
                self.view.task_status.setText(tr('台词表与当前项目一致；未改变任何音频或台词。'))
                return
            if not self._confirm(tr('采用表中用户台词'), tr('{value_1} 槽台词不同。明确采用后更新文字，保留音频、剪辑及历史，并标记受影响旧音频过期。继续？', value_1=len(changes))):
                return
            def write(_):
                from voicepack_backend.land_voicepack import adopt_land_texts
                return adopt_land_texts(project, value, revision)
            self._schedule("采用台词表", write, self._set_store, writing=True)
            self._refresh_busy()
        tools = self.config.get("workflow") == "tools"
        self._schedule("读取台词表", lambda _: parse_land_workbook(path, tools=tools), parsed)

    def cancel(self):
        for identifier in self._task_ids:
            record = self.manager.get(identifier)
            if record and record.status in ACTIVE_STATUSES:
                self._cancelled_tasks.add(identifier)
                self.manager.cancel(identifier)
        for identifier in set(self._job_ids) | set(self._export_jobs):
            cancelled = self.exporter.pending.get(identifier)
            if cancelled:
                if identifier in self._preparation_sources:
                    self._cancelled_tasks.add(self._preparation_sources[identifier])
                cancelled.set()
        for job in self._jobs.values():
            job["cancelled"].set()
        self._play_intent.clear()
        self.view.task_status.setText(tr('正在安全取消；已完成音轨和旧成果保留，文件提交等待安全边界。'))

    def prepare_shutdown(self, timeout=5):
        """Drain existing callbacks without invalidating their current owner."""
        if self._closed:
            return True
        if self._shutdown_prepared:
            return True
        if self._closing:
            return False
        self._close_visible_timer = (self._visible_timer.isActive(), self._visible_timer.remainingTime())
        self._closing = True
        self._visible_timer.stop()
        if not self.flush_pending():
            self.abort_shutdown()
            return False
        deadline = time.monotonic() + timeout
        while (self.pool.activeThreadCount() or self._jobs or self._callback_depth) and time.monotonic() < deadline:
            loop = QEventLoop()
            QTimer.singleShot(20, loop.quit)
            loop.exec()
        if self.pool.activeThreadCount() or self._jobs or self._callback_depth:
            self.view.set_error(tr('正在结束当前文件读取，请稍后关闭。'))
            self.abort_shutdown()
            return False
        # A read completion can have submitted an already accepted save while
        # we pumped Qt. Its failure is a veto too, not just a drained queue.
        if not self.flush_pending() or self._failed_texts:
            self.abort_shutdown()
            return False
        self._shutdown_prepared = True
        return True

    def abort_shutdown(self):
        if self._closed:
            return
        visible_timer, self._close_visible_timer = self._close_visible_timer, None
        self._closing = self._shutdown_prepared = False
        if visible_timer and visible_timer[0]:
            self._visible_timer.start(max(0, visible_timer[1]))
        self._refresh_busy()

    def commit_shutdown(self):
        if self._closed:
            return
        if not self._shutdown_prepared:
            raise RuntimeError('Slot controller close was not prepared')
        self._closed = True
        self._closing = False
        self._close_visible_timer = None
        self._generation += 1
        self._visible_timer.stop()
        self._play_intent.clear()
        from voicepack_ui.manual_export_support import close_manual_remedies
        close_manual_remedies(self.view)
        for signal, callback in ((self.manager.record_changed, self._task_changed),
                (self.coordinator.updated, self._adopted),
                (self.exporter.signals.preparation_changed, self._prepared),
                (self.exporter.signals.preparations_settled, self._settled),
                (self.exporter.signals.delivery_changed, self._delivered),
                (self.exporter.signals.finished, self._export_finished),
                (self.exporter.signals.progress, self._export_progress)):
            try:
                signal.disconnect(callback)
            except RuntimeError:
                pass
        if self._completion_owner is not None:
            try:
                self._completion_owner.changed.disconnect(self._completion_changed)
            except RuntimeError:
                pass

    def shutdown(self):
        if not self.prepare_shutdown():
            return False
        self.commit_shutdown()
        return True
