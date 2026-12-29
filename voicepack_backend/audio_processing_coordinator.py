"""Shared audio job execution core: preparation, export and packaging jobs.

The same worker class, cancellation tokens, lease rules and the global
QThreadPool serve both Widgets and QCoreApplication-only hosts. Widget-only
adaptation (settings bus, GSV task takeover, playback source protection before
compact retirement) lives in voicepack_ui.audio_processing_coordinator, which
subclasses AudioExportCoordinator; this module never imports it.
"""
from __future__ import annotations

import copy
import json
import threading
import time
import traceback
import uuid
from collections import deque
from concurrent.futures import Future
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, QTimer

from voicepack_backend.project_paths import speaker_path, processing_path
from voicepack_backend.audio_export import export_audio_items, export_record_is_current, item_export_key
from voicepack_backend.storage import object_hash
from voicepack_backend.export_settings import processing_hash


class _ExportSignals(QObject):
    progress = Signal(str, int, int)
    message = Signal(str, str)
    stage = Signal(str, str)
    land_missing_choice = Signal(str, int, object)
    finished = Signal(str, object, str)
    preparation_changed = Signal(str, str, object)
    preparations_settled = Signal(str)
    delivery_changed = Signal(str, str, object)


class _ExportWorker(QRunnable):
    def __init__(self, identifier, arguments, signals, cancellation, settings_directory=None):
        super().__init__()
        self.identifier, self.arguments, self.signals, self.cancellation = identifier, arguments, signals, cancellation
        self.settings_directory = settings_directory

    def _choose_land_missing(self, count):
        decision = Future()
        self.signals.land_missing_choice.emit(self.identifier, count, decision)
        while not self.cancellation.is_set():
            try:
                return decision.result(timeout=.1)
            except TimeoutError:
                continue
        return "cancel"

    def run(self):
        from voicepack_backend.project_access import project_write_scope, ProjectBusyError, access_state
        try:
            from voicepack_backend.packaging_jobs import READ_ONLY_OPERATIONS
            from voicepack_backend.author_adaptation_jobs import AUTHOR_READ_ONLY_OPERATIONS
            if self.arguments.get("operation") in READ_ONLY_OPERATIONS | AUTHOR_READ_ONLY_OPERATIONS | {"retire_compact_sources"}:
                # Retirement takes a short exclusive lease after rereading
                # consumers. Never upgrade a shared lease held by this worker.
                self._run_with_lease()
                return
            project = self.arguments.get("project_path")
            lease = None
            deadline = time.monotonic() + 3
            # A short exclusive cache-retirement lease must not make the next
            # user export fail. Wait only before work starts, off the GUI. Never
            # retry the audio operation or wait through a persistent barrier.
            while lease is None:
                candidate = project_write_scope(project)
                try:
                    candidate.__enter__()
                    lease = candidate
                except ProjectBusyError:
                    if (self.cancellation.is_set() or time.monotonic() >= deadline
                            or (project and access_state(project).get("state") != "writable")):
                        raise
                    time.sleep(.025)
            try:
                self._run_with_lease()
            finally:
                lease.__exit__(None, None, None)
        except Exception as exc:
            self.signals.finished.emit(self.identifier, None, str(exc))

    def _run_with_lease(self):
        started = time.monotonic()
        trace = None
        try:
            from voicepack_backend.audio_preparation import prepare_audio_items, confirm_prepared_item, publish_prepared_items
            arguments = copy.deepcopy(self.arguments)
            operation = arguments.pop("operation", "export")
            signatures = arguments.pop("_ui_signatures", None)
            boundary = arguments.pop("_ui_boundary", None)
            if operation in ("prepare", "confirm_prepare", "restore_preparation", "adopt_preparation", "prepare_delivery"):
                from voicepack_backend.storage import write_json, utc_now
                from voicepack_backend.tool_paths import get_tool_paths
                trace = processing_path(Path(arguments["project_path"]), 'coordination') / (self.identifier + ".json")
                trace_data = {"job_id": self.identifier, "operation": operation, "started_at": utc_now(),
                    "arguments": json.loads(json.dumps(arguments, default=str)), "signatures": signatures,
                    "scheduling_boundary": boundary,
                    "component_path": str(arguments.get("ffmpeg_path") or get_tool_paths().export_ffmpeg)}
                write_json(trace, trace_data)
            callback = lambda done, total: self.signals.progress.emit(self.identifier, done, total)
            from voicepack_backend.packaging_jobs import PACKAGING_OPERATIONS
            from voicepack_backend.author_adaptation_jobs import AUTHOR_OPERATIONS, run_author_adaptation_job
            if operation in AUTHOR_OPERATIONS:
                result = run_author_adaptation_job(operation, arguments, self.cancellation, callback,
                    settings_directory=self.settings_directory)
            elif operation in PACKAGING_OPERATIONS:
                from voicepack_backend.packaging_jobs import run_packaging_job
                options = {}
                if operation == "fmod_build" and (arguments.get("config") or {}).get("category") == "land":
                    options["choose_land_missing"] = self._choose_land_missing
                result = run_packaging_job(operation, arguments, self.cancellation,
                    lambda text: self.signals.message.emit(self.identifier, str(text)),
                    settings_directory=self.settings_directory,
                    stage=lambda phase: self.signals.stage.emit(self.identifier, phase), **options)
            elif operation == "retire_compact_sources":
                from voicepack_backend.audio_tracks import retire_compact_raw_sources
                result = retire_compact_raw_sources(arguments["project_path"],
                    task_ids=arguments["task_ids"], active_task_ids=arguments.get("active_task_ids", ()),
                    protected_paths=arguments.get("protected_paths", ()), cancelled=self.cancellation.is_set)
            elif operation == "audit_air_distribution":
                from voicepack_backend.air_distribution import audit_air_distribution
                result = audit_air_distribution(**arguments, cancelled=self.cancellation.is_set)
            elif operation == "distribute_air_exports":
                # PackOps supplies session context to all operations; the role
                # distributor validates its own saved project descriptor.
                arguments.pop("config", None)
                from voicepack_backend.air_distribution import distribute_air_exports
                from voicepack_backend.air_distribution_rules import EXPECTED_COUNTS
                targets = [name for name in EXPECTED_COUNTS if name != 'all']
                offsets = {name: sum(EXPECTED_COUNTS[prior] for prior in targets[:index])
                           for index, name in enumerate(targets)}
                total = sum(EXPECTED_COUNTS[name] for name in targets)
                result = distribute_air_exports(**arguments, cancelled=self.cancellation.is_set,
                    progress=lambda event: callback(offsets[event["target"]] + event["done"], total))
            elif operation == "read_preparations":
                from voicepack_backend.audio_preparation import read_prepared_records
                records = read_prepared_records(arguments["project_path"])["records"]
                result = {"source_items": [dict(copy.deepcopy(row["source_item"]), project_id=row["project_id"]) for row in records.values()
                    if row.get("source_item") and row.get("ready_status") in ("ready", "confirmation_required")]}
            elif operation == "restore_preparation":
                from voicepack_backend.audio_preparation import get_prepared_record, get_preparation_request
                from voicepack_backend.audio_tracks import get_locked_track_record, validate_track_record
                from voicepack_backend.audio_export import _manual_item_scope
                from voicepack_backend.storage import object_hash
                from voicepack_backend.tool_paths import get_tool_paths
                item = arguments["items"][0]
                record = get_locked_track_record(arguments["project_path"], item)
                legacy = None
                validation_error = None
                # A worker only reads durable state. Whether "preparing" is
                # interrupted is decided by the GUI scheduler after the read,
                # while it can inspect owners which are still alive.
                request = get_preparation_request(arguments["project_path"], item, recover_interrupted=False)
                if request and request.get("scope_hash") != object_hash(_manual_item_scope(item)):
                    request = None
                if record:
                    try:
                        validate_track_record(arguments["project_path"], record, item,
                            cancelled=self.cancellation.is_set)
                    except (ValueError, OSError, TypeError, KeyError) as exc:
                        validation_error = str(exc)
                        record = None
                else:
                    candidate = get_prepared_record(arguments["project_path"], item)
                    if (candidate and candidate.get("ready_status") == "ready" and
                            _manual_item_scope(candidate.get("source_item", {})) == _manual_item_scope(item)):
                        # Passive recovery cannot write a track. The GUI must
                        # recheck ownership before scheduling explicit adoption.
                        legacy = candidate
                result = {"record": record, "request": request, "legacy_prepared": legacy}
                if validation_error is not None:
                    result.update(locked_track=True, validation_error=validation_error)
            elif operation == "adopt_preparation":
                from voicepack_backend.audio_tracks import seal_prepared_track
                if self.cancellation.is_set():
                    raise InterruptedError("旧音轨迁移已取消")
                if arguments.get("land_copy_batch"):
                    from voicepack_backend.land_audio import adopt_locked_land_copies
                    from voicepack_backend.tool_paths import get_tool_paths
                    records = adopt_locked_land_copies(arguments["project_path"], arguments["items"],
                        arguments["settings"], arguments.get("ffmpeg_path") or get_tool_paths().export_ffmpeg,
                        cancelled=self.cancellation.is_set)
                elif arguments.get("land_locked_source"):
                    from voicepack_backend.land_audio import adopt_locked_land_source
                    from voicepack_backend.tool_paths import get_tool_paths
                    records = [adopt_locked_land_source(arguments["project_path"], arguments["items"][0],
                        arguments["settings"], arguments.get("ffmpeg_path") or get_tool_paths().export_ffmpeg,
                        cancelled=self.cancellation.is_set)]
                else:
                    records = [seal_prepared_track(arguments["project_path"], arguments["items"][0],
                        arguments["legacy_prepared"], cancelled=self.cancellation.is_set)]
                count = len(records)
                result = {"items": records, "failures": [], "preview": True,
                    "stats": {"selected": len(arguments["items"]), "prepared": count, "ready": count}}
            elif operation == "prepare_delivery":
                from voicepack_backend.audio_tracks import render_track_delivery
                from voicepack_backend.tool_paths import get_tool_paths
                arguments.pop("_delivery_signature", None)
                item = arguments["items"][0]
                delivery = render_track_delivery(arguments["project_path"], item, arguments["track"],
                    arguments["settings"], arguments.get("ffmpeg_path") or get_tool_paths().export_ffmpeg,
                    work_directory=processing_path(Path(arguments["project_path"]), 'delivery') / self.identifier,
                    cancelled=self.cancellation.is_set)
                delivery.update(audio_path=delivery.get("path"), export_sha256=delivery.get("sha256"),
                    preparation_id=arguments["track"].get("preparation_id"),
                    source_track_sha256=arguments["track"].get("export_sha256"),
                    ready_status="ready")
                result = {"items": [delivery], "failures": [], "preview": True}
            elif operation == "confirm_prepare":
                item = arguments.get("item") or arguments["items"][0]
                if self.cancellation.is_set():
                    raise InterruptedError("处理确认已取消")
                result = confirm_prepared_item(arguments["project_path"], item,
                    prepared_id=arguments.get("prepared_id"),
                    exception_confirmed=arguments.get("exception_confirmed", False),
                    cancelled=self.cancellation.is_set)
                result = {"items": [result], "failures": [], "preview": True, "warnings": result.get("warnings", []),
                          "operation": operation, "stats": {"selected": 1, "prepared": 1}}
            elif operation == "prepare":
                arguments.pop("destination", None)
                for key in ("preview", "expected_targets", "manual_confirmation", "prepared_id", "exception_confirmed",
                            "replace_existing", "export_id", "publication_guard", "prepared_records", "sample_rate"):
                    arguments.pop(key, None)
                result = prepare_audio_items(**arguments, cancelled=self.cancellation.is_set, progress=callback)
            elif operation == "publish":
                result = publish_prepared_items(**arguments, cancelled=self.cancellation.is_set, progress=callback)
            else:
                result = export_audio_items(**arguments, cancelled=self.cancellation.is_set, progress=callback)
            result["operation"] = operation
            if self.cancellation.is_set() and not ((operation == "distribute_air_exports"
                    and result.get("status") == "completed") or
                    (operation.startswith("author_adaptation_") and result.get("author_committed") is True)):
                result["cancelled"] = True
            if trace:
                trace_data.update(elapsed_seconds=time.monotonic() - started,
                    result=json.loads(json.dumps(result, default=str)))
                write_json(trace, trace_data)
            self.signals.finished.emit(self.identifier, result, "")
        except Exception as exc:
            if trace:
                try:
                    trace_data.update(elapsed_seconds=time.monotonic() - started, error=str(exc))
                    write_json(trace, trace_data)
                except (OSError, ValueError):
                    pass
            interrupted = {"cancelled": True, "items": [], "failures": []} if self.cancellation.is_set() else None
            if getattr(exc, "report", None) is not None:
                interrupted = copy.deepcopy(exc.report)
                interrupted["cancelled"] = self.cancellation.is_set()
            if getattr(exc, "category", None):
                interrupted = {"items": [], "failures": [{"category": exc.category,
                    "error": str(exc), "item_id": self.arguments["items"][0].get("item_id"),
                    **getattr(exc, "details", {})}]}
            self.signals.finished.emit(self.identifier, interrupted, str(exc))


class AudioExportCoordinator(QObject):
    """Exports and up to two preparations continue when a page closes.

    ``settings_directory`` lets a non-Widgets host inject where packaging and
    author jobs read local settings from; ``None`` keeps the application
    default paths. The signal ``retirement_requested(project, task_id)`` asks
    the host to run its own consumer protection before scheduling compact
    source retirement; this core never deletes sources by itself.
    """
    preparation_changed = Signal(str, str, object)
    preparations_settled = Signal(str)
    delivery_changed = Signal(str, str, object)
    retirement_requested = Signal(str, str)

    def __init__(self, parent, *, settings_directory=None):
        super().__init__(parent)
        self.settings_directory = settings_directory
        self.signals = _ExportSignals(self)
        self.preparation_changed.connect(self.signals.preparation_changed)
        self.preparations_settled.connect(self.signals.preparations_settled)
        self.delivery_changed.connect(self.signals.delivery_changed)
        self.pending = {}
        self._arguments = {}
        self._preparations = {}
        self._latest_jobs = {}
        # Authority belongs to jobs, not the record used to paint a page.
        # Reentrant selection/restore callbacks must not steal it.
        self._preparation_owners = {}
        self._coordination_diagnostics = deque(maxlen=512)
        self._queued = deque()
        self._running_preparations = set()
        self._deliveries, self._delivery_jobs = {}, {}
        self.signals.finished.connect(self._finished)

    def start(self, arguments):
        arguments = copy.deepcopy(arguments)
        if arguments.get("operation") in ("prepare", "confirm_prepare", "restore_preparation", "adopt_preparation"):
            arguments["_ui_signatures"] = {item.get("item_id"): self._signature(
                dict(item, speaker_id=item.get("speaker_id") or arguments.get("speaker_id", ""),
                    task_id=item.get("task_id") or arguments.get("task_id", "")), arguments["settings"])
                for item in arguments.get("items", [])}
            operation = arguments["operation"]
            authoritative = self._authoritative_preparation(arguments)
            for item in arguments.get("items", []):
                key = self._key(arguments["project_path"], item,
                    arguments.get("speaker_id", ""), arguments.get("task_id", ""))
                signature = arguments["_ui_signatures"][item.get("item_id")]
                owner = self._active_owner(key, signature)
                replaces_adoption = (authoritative and operation in ("prepare", "confirm_prepare")
                    and owner and owner["operation"] == "adopt_preparation")
                if owner and (operation == "restore_preparation" or
                        (authoritative and owner["operation"] != "restore_preparation" and not replaces_adoption)):
                    self._trace_boundary(operation, key, signature, item,
                        "join_active_owner", owner["job_id"])
                    return owner["job_id"]
                if authoritative and owner:
                    self.pending[owner["job_id"]].set()
                    self._trace_boundary(operation, key, signature, item,
                        "active_preparation_replaces_restore_or_adoption", owner["job_id"])
                if authoritative and operation in ("prepare", "confirm_prepare"):
                    previous = self._active_owner(key)
                    if previous and previous["operation"] in ("restore_preparation", "adopt_preparation"):
                        self.pending[previous["job_id"]].set()
                        self._trace_boundary(operation, key, signature, item,
                            "new_source_replaces_restore_or_adoption", previous["job_id"])
                if operation == "restore_preparation":
                    active = self._active_owner(key, authoritative_only=True)
                    if active:
                        self._trace_boundary(operation, key, signature, item,
                            "passive_restore_waits_for_authoritative_source", active["job_id"])
                        return ""
        if arguments.get("operation") == "publish" and "prepared_records" not in arguments:
            arguments["prepared_records"] = {item["item_id"]: copy.deepcopy(record)
                for item in arguments.get("items", [])
                if (record := self._preparations.get(self._key(arguments["project_path"], item,
                    arguments.get("speaker_id", ""), arguments.get("task_id", ""))))
                and record.get("state") == "ready"}
        if arguments.get("settings") is not None and arguments.get("operation", "export") in ("prepare", "export"):
            encoding = arguments["settings"].get("encoding", "pcm_s16le")
            if arguments.get("manual_parameters") is not None:
                from voicepack_backend.manual_audio_processing import manual_identity
                identity = manual_identity(encoding=encoding)
            else:
                from voicepack_backend.audio_processing import processing_identity
                identity = processing_identity(automatic_prepare=arguments.get("operation") == "prepare", encoding=encoding)
            arguments.setdefault("processing_policy", identity)
        identifier = uuid.uuid4().hex
        self.pending[identifier] = threading.Event()
        self._arguments[identifier] = arguments
        if arguments.get("operation") in ("prepare", "confirm_prepare", "restore_preparation", "adopt_preparation"):
            for item in arguments.get("items", []):
                key = self._key(arguments["project_path"], item, arguments.get("speaker_id", ""), arguments.get("task_id", ""))
                signature = arguments["_ui_signatures"][item.get("item_id")]
                if (arguments["operation"] == "restore_preparation" or
                        self._authoritative_preparation(arguments)):
                    self._preparation_owners[(key, signature)] = {
                        "job_id": identifier, "operation": arguments["operation"], "signature": signature}
                    self._latest_jobs[key] = identifier
                arguments["_ui_boundary"] = self._trace_boundary(arguments["operation"],
                    key, signature, item, "scheduled", identifier)
            self._queued.append(identifier)
            QTimer.singleShot(0, self._drain)
        else:
            self._launch(identifier)
        return identifier

    @staticmethod
    def _authoritative_preparation(arguments):
        return (arguments.get("operation") in ("confirm_prepare", "adopt_preparation") or
            (arguments.get("operation") == "prepare" and arguments.get("manual_parameters") is None))

    def _active_owner(self, key, signature=None, authoritative_only=False):
        for (owned_key, owned_signature), owner in self._preparation_owners.items():
            if owned_key != key or (signature is not None and owned_signature != signature):
                continue
            cancellation = self.pending.get(owner["job_id"])
            if (cancellation is None or cancellation.is_set() or
                    self._latest_jobs.get(key) != owner["job_id"]):
                continue
            if authoritative_only and owner["operation"] == "restore_preparation":
                continue
            return owner
        return None

    @staticmethod
    def _registered_source(item):
        value = item.get("sha256")
        return (isinstance(value, str) and len(value) == 64 and
            all(character in "0123456789abcdefABCDEF" for character in value))

    def _trace_boundary(self, purpose, key, signature, item, reason, job_id=""):
        owner = self._active_owner(key, signature)
        entry = {"time_monotonic": time.monotonic(), "purpose": purpose,
            "project": key[0], "item_key": key[1], "item_id": item.get("item_id"),
            "task_id": item.get("task_id"), "source_sha256": item.get("sha256"),
            "signature": signature, "job_id": job_id,
            "active_owner": copy.deepcopy(owner), "reason": reason,
            "record_state": self._preparations.get(key, {}).get("state"),
            "stack": ["%s:%d:%s" % (Path(frame.filename).name, frame.lineno, frame.name)
                for frame in traceback.extract_stack(limit=9)[:-1]]}
        self._coordination_diagnostics.append(entry)
        return copy.deepcopy(entry)

    def coordination_diagnostics(self):
        """Bounded, cheap boundary evidence, suitable for acceptance log dumps."""
        return copy.deepcopy(list(self._coordination_diagnostics))

    def _launch(self, identifier):
        QThreadPool.globalInstance().start(_ExportWorker(identifier, self._arguments[identifier],
            self.signals, self.pending[identifier], settings_directory=self.settings_directory))

    def _drain(self):
        while self._queued and len(self._running_preparations) < 2:
            identifier = self._queued.popleft()
            if self.pending[identifier].is_set():
                self.signals.finished.emit(identifier, {"cancelled": True, "items": [], "failures": []}, "")
                continue
            self._running_preparations.add(identifier)
            self._launch(identifier)

    @staticmethod
    def _key(project, item, speaker_id="", task_id=""):
        return str(Path(project).resolve()), item_export_key(item, speaker_id, task_id)

    @staticmethod
    def _signature(item, settings):
        from voicepack_backend.audio_export import _manual_item_scope
        # Preferences and tools cannot invalidate an already-confirmed sound.
        # Source identity remains frozen even when the processed EDL changes.
        scoped = copy.deepcopy(item)
        scoped["filename"] = item.get("filename") or "%04d.wav" % item.get("index", 1)
        scoped["language"] = {"all_zh": "zh", "all_ja": "jp", "ja": "jp", "all_en": "en"}.get(
            item.get("language") or "zh", item.get("language") or "zh")
        return object_hash(_manual_item_scope(scoped))

    @staticmethod
    def _file_stat(record):
        try:
            stat = Path(record["audio_path"]).stat()
            return (stat.st_size, stat.st_mtime_ns)
        except (OSError, KeyError):
            return None

    def preparation_record(self, project, item, settings):
        record = self._preparations.get(self._key(project, item))
        if not record:
            return None
        if record.get("_signature") != self._signature(item, settings):
            return {**copy.deepcopy(record), "state": "outdated"}
        if record.get("state") == "ready" and record.get("track_id"):
            from voicepack_backend.audio_tracks import track_record_is_current
            if not track_record_is_current(record, item):
                return {**copy.deepcopy(record), "state": "outdated"}
        if record.get("state") == "ready" and (not self._file_stat(record) or
                record.get("_cache_stat") != self._file_stat(record)):
            return {**copy.deepcopy(record), "state": "error", "locked_track": bool(record.get("track_id")),
                    "error": "已确认音轨文件丢失或被修改，未重新处理原音频"}
        if record.get("state") == "ready" and record.get("base_audio_path"):
            base_stat = self._file_stat({"audio_path": record["base_audio_path"]})
            if not base_stat or record.get("_base_stat") != base_stat:
                return {**copy.deepcopy(record), "state": "error", "locked_track": True,
                        "error": "已确认音轨基底丢失或被修改，未重新处理原音频"}
        return copy.deepcopy(record)

    def refresh_track(self, project, item, record=None, *, notify=True):
        """Adopt a committed edit without scheduling sound processing."""
        if record is None:
            return self.load_track(project, item.get("project_id", ""), item, {})
        key = self._key(project, item)
        row = copy.deepcopy(record)
        row.update(state="ready", _signature=self._signature(item, {}), item=copy.deepcopy(item),
            _cache_stat=self._file_stat(row), locked_track=True)
        row["_base_stat"] = self._file_stat({"audio_path": row.get("base_audio_path", "")})
        # A replacement of this exact audio still owes its terminal event.
        # Its prior-track CAS will reject a concurrent edit. Stealing its job
        # here would also suppress cleanup of pending_generated_audio.
        active = self._arguments.get(self._latest_jobs.get(key), {})
        replacing = self._authoritative_preparation(active) and any(
            candidate.get("replace_current_only") and candidate["item_id"] == item["item_id"]
            and item.get("audio_id") and candidate.get("replace_prior_audio_id") == item["audio_id"]
            for candidate in active.get("items", ()))
        if not replacing:
            self._latest_jobs[key] = "track:%s:%s" % (row.get("base_id", ""), row.get("edit_revision", ""))
        self._preparations[key] = row
        self._deliveries.pop(key, None)
        if notify:
            self.preparation_changed.emit(*key, copy.deepcopy(row))
        if item.get("task_id"):
            QTimer.singleShot(0, lambda project=project, task=item["task_id"]:
                self.retirement_requested.emit(project, task))
        return row

    def load_track(self, project_path, project_id, item, settings, *, speaker_id="", task_id="", **extra):
        """Read one saved result; guarded legacy adoption is scheduled separately."""
        item = copy.deepcopy(item)
        item.setdefault("speaker_id", speaker_id)
        item.setdefault("task_id", task_id)
        item.setdefault("project_id", project_id)
        key, signature = self._key(project_path, item), self._signature(item, settings)
        if not self._registered_source(item):
            self._trace_boundary("load_track", key, signature, item, "wait_for_registered_source_sha")
            return ""
        owner = self._active_owner(key, signature)
        if owner:
            self._trace_boundary("load_track", key, signature, item,
                "join_matching_owner", owner["job_id"])
            return owner["job_id"]
        active = self._active_owner(key, authoritative_only=True)
        if active:
            self._trace_boundary("load_track", key, signature, item,
                "passive_restore_waits_for_authoritative_source", active["job_id"])
            return ""
        current = self.preparation_record(project_path, item, settings)
        if current and current.get("_signature") == signature and current.get("state") != "outdated":
            self._trace_boundary("load_track", key, signature, item, "reuse_current_record",
                current.get("job_id", ""))
            return current.get("job_id", "")
        arguments = dict(project_path=project_path, project_id=project_id, items=[item],
            speaker_id=item["speaker_id"], task_id=item["task_id"], settings=copy.deepcopy(settings),
            operation="restore_preparation", **extra)
        identifier = self.start(arguments)
        if not identifier:
            return ""
        self._preparations[key] = dict(state="checking", job_id=identifier, _signature=signature,
            item=item, project_id=project_id)
        self.preparation_changed.emit(*key, copy.deepcopy(self._preparations[key]))
        return identifier

    @staticmethod
    def _delivery_signature(track, settings, ffmpeg_path=None):
        from voicepack_backend.tool_paths import get_tool_paths
        # A cheap GUI-side change detector; the worker records and verifies the
        # component's SHA. Never hash a large executable in the event loop.
        component = Path(ffmpeg_path or get_tool_paths().export_ffmpeg)
        try:
            stat = component.stat()
            component_stamp = (str(component), stat.st_size, stat.st_mtime_ns)
        except OSError:
            component_stamp = (str(component), None, None)
        return object_hash({"base_id": track.get("base_id"), "track_id": track.get("track_id"),
            "base_sha256": track.get("base_sha256"), "processing_snapshot": track.get("settings"),
            "edit_revision": track.get("edit_revision"), "sha256": track.get("export_sha256"),
            "conversion_component": component_stamp,
            "format": settings.get("format", "wav"), "encoding": settings.get("encoding", "pcm_s16le"),
            "sample_rate": settings.get("sample_rate") or track.get("sample_rate"),
            "channels": settings.get("channels", 1)})

    def delivery_record(self, project, item, settings):
        key = self._key(project, item)
        track = self.preparation_record(project, item, settings)
        record = self._deliveries.get(key)
        if not track or track.get("state") != "ready" or not record:
            return None
        if record.get("_delivery_signature") != self._delivery_signature(track, settings, record.get("_component_path")):
            return None
        if record.get("state") == "ready" and record.get("_cache_stat") != self._file_stat(record):
            return {**copy.deepcopy(record), "state": "error", "error": "规格预览文件已改变，请重新准备规格预览"}
        return copy.deepcopy(record)

    def prepare_delivery(self, project_path, project_id, item, settings, *, speaker_id="", task_id="", **extra):
        item = dict(copy.deepcopy(item), speaker_id=item.get("speaker_id") or speaker_id,
            task_id=item.get("task_id") or task_id)
        key = self._key(project_path, item)
        track = self.preparation_record(project_path, item, settings)
        if not track or track.get("state") != "ready":
            self.load_track(project_path, project_id, item, settings)
            return ""
        existing = self.delivery_record(project_path, item, settings)
        if existing and existing.get("state") in ("preparing", "ready", "error"):
            return existing.get("job_id", "")
        signature = self._delivery_signature(track, settings, extra.get("ffmpeg_path"))
        identifier = self.start(dict(operation="prepare_delivery", project_path=project_path,
            project_id=project_id, items=[item], track=copy.deepcopy(track), settings=copy.deepcopy(settings),
            speaker_id=item["speaker_id"], task_id=item["task_id"], _delivery_signature=signature, **extra))
        self._delivery_jobs[key] = identifier
        self._deliveries[key] = dict(state="preparing", job_id=identifier, _delivery_signature=signature,
            _component_path=extra.get("ffmpeg_path"))
        self.delivery_changed.emit(*key, copy.deepcopy(self._deliveries[key]))
        return identifier

    def ensure_prepared(self, project_path, project_id, item, settings, *, speaker_id="", task_id="", force=False, **extra):
        item = copy.deepcopy(item)
        item.setdefault("speaker_id", speaker_id)
        item.setdefault("task_id", task_id)
        item.setdefault("project_id", project_id)
        key = self._key(project_path, item)
        signature = self._signature(item, settings)
        if not self._registered_source(item):
            self._trace_boundary("ensure_prepared", key, signature, item, "wait_for_registered_source_sha")
            return ""
        owner = self._active_owner(key, signature, authoritative_only=True)
        if owner:
            self._trace_boundary("ensure_prepared", key, signature, item,
                "join_matching_owner", owner["job_id"])
            return owner["job_id"]
        existing = self.preparation_record(project_path, item, settings)
        if existing and existing.get("_signature") == signature:
            if existing.get("job_id") in self.pending:
                job = existing["job_id"]
                if self._arguments.get(job, {}).get("operation") == "restore_preparation":
                    self.pending[job].set()  # New generation supersedes passive loading.
                else:
                    return job
            elif not force and existing.get("state") not in ("outdated",) and not existing.get("no_saved_outcome"):
                return existing.get("job_id", "")
        # Restore one requested item without running DSP. Persisted errors and
        # cancellations must be displayed, not retried by a paint/play event.
        operation = "prepare"
        arguments = dict(project_path=project_path, project_id=project_id,
            speaker_id=item["speaker_id"], task_id=item["task_id"], items=[item],
            settings=copy.deepcopy(settings), operation=operation, **extra)
        identifier = self.start(arguments)
        record = {"state": "checking" if operation == "restore_preparation" else "preparing", "job_id": identifier, "_signature": signature,
                  "source_sha256": item.get("sha256"), "settings_hash": processing_hash(settings),
                  "project_id": project_id, "item": item}
        if existing and existing.get("state") == "ready":
            record["_previous_ready"] = copy.deepcopy(existing)
        self._preparations[key] = record
        self.preparation_changed.emit(*key, copy.deepcopy(record))
        return identifier

    def retry_preparation(self, project_path, project_id, item, settings, *, speaker_id="", task_id="", **extra):
        """Exactly one explicit attempt, deduplicated while that attempt lives."""
        existing = self.preparation_record(project_path, item, settings)
        if existing and (existing.get("track_id") or existing.get("locked_track")):
            return ""  # A damaged locked base is never repaired by changing its sound.
        # Retry the generation's submitted preferences, not new global values.
        try:
            from voicepack_backend.storage import read_json
            request = read_json(speaker_path(project_path, item.get("speaker_id") or speaker_id, "tasks") / (item.get("task_id") or task_id) / "state.json").get("request", {})
            settings = request.get("postprocess_settings") or settings
        except (OSError, ValueError, TypeError):
            pass
        return self.ensure_prepared(project_path, project_id, item, settings,
            speaker_id=speaker_id, task_id=task_id, force=True, **extra)

    def _finished(self, identifier, result=None, error=""):
        arguments = self._arguments.pop(identifier, {})
        owned = {identity for identity, owner in self._preparation_owners.items()
            if owner["job_id"] == identifier}
        for identity in owned:
            self._preparation_owners.pop(identity, None)
        cancellation = self.pending.pop(identifier, None)
        self._running_preparations.discard(identifier)
        operation = arguments.get("operation")
        if (operation in ("restore_preparation", "adopt_preparation") and
                cancellation is not None and cancellation.is_set()):
            # Cancellation may arrive after the worker queued its completion.
            # It still revokes permission to schedule or adopt a passive result.
            result = dict(result or {}, cancelled=True)
        if operation == "prepare_delivery":
            item = arguments["items"][0]
            key = self._key(arguments["project_path"], item)
            if self._delivery_jobs.get(key) == identifier:
                track = self.preparation_record(arguments["project_path"], item, arguments["settings"])
                signature = arguments["_delivery_signature"]
                if track and track.get("state") == "ready" and signature == self._delivery_signature(track, arguments["settings"], arguments.get("ffmpeg_path")):
                    row = copy.deepcopy(next(iter((result or {}).get("items", [])), {}))
                    if not row:
                        row.update(next(iter((result or {}).get("failures", [])), {}))
                        row.update(track_id=track.get("track_id"), base_id=track.get("base_id"),
                            edit_revision=track.get("edit_revision"), source_track_sha256=track.get("export_sha256"))
                        from voicepack_backend.audio_tracks import delivery_specification
                        row["delivery_specification"] = delivery_specification(arguments["settings"], track)
                    row.update(state="ready" if row and not error and not (result or {}).get("cancelled") else "error",
                        error=error or ("规格预览已取消" if (result or {}).get("cancelled") else ""),
                        job_id=identifier, _delivery_signature=signature, _component_path=arguments.get("ffmpeg_path"))
                    row["_cache_stat"] = self._file_stat(row)
                    self._deliveries[key] = row
                    self.delivery_changed.emit(*key, copy.deepcopy(row))
            self._drain()
            return
        if operation == "restore_preparation":
            item = arguments["items"][0]
            key = self._key(arguments["project_path"], item)
            signature = arguments["_ui_signatures"][item["item_id"]]
            current = self._preparations.get(key)
            active = self._active_owner(key, signature, authoritative_only=True)
            if (self._latest_jobs.get(key) != identifier or (key, signature) not in owned or active):
                self._trace_boundary("restore_completed", key, signature, item,
                    "rejected_superseded_passive_result", identifier)
                self._drain()
                return
            record = copy.deepcopy((result or {}).get("record"))
            legacy = copy.deepcopy((result or {}).get("legacy_prepared"))
            request = (result or {}).get("request") or {}
            if request.get("state") == "preparing":
                # Read-only recovery cannot infer interruption in a pool
                # thread. At this boundary there is no matching live owner.
                request = dict(request, state="pending", previous_state="preparing",
                    reason="上次音频准备尚未完成，可继续准备；未自动重新运行")
            if error or (result or {}).get("cancelled") or (result or {}).get("validation_error"):
                record = {"state": "pending" if (result or {}).get("cancelled") else "error",
                          "error": error or (result or {}).get("validation_error") or "处理已取消，可明确继续处理",
                          "locked_track": (result or {}).get("locked_track", False)}
            elif record:
                record.update(state="ready", _cache_stat=self._file_stat(record), locked_track=True)
                record["_base_stat"] = self._file_stat({"audio_path": record.get("base_audio_path", "")})
            elif legacy:
                # Restore has no write authority. Only its still-current source
                # may create a separately owned, cancellable adoption job.
                from voicepack_backend.audio_export import _manual_item_scope
                if (_manual_item_scope(legacy.get("source_item", {})) != _manual_item_scope(item) or
                        (current and current.get("_signature") != signature)):
                    self._trace_boundary("restore_completed", key, signature, item,
                        "rejected_legacy_candidate_source", identifier)
                    self._drain()
                    return
                adoption = self.start(dict(project_path=arguments["project_path"],
                    project_id=arguments["project_id"], items=[item], settings=arguments["settings"],
                    speaker_id=item["speaker_id"], task_id=item["task_id"],
                    operation="adopt_preparation", legacy_prepared=legacy,
                    ffmpeg_path=arguments.get("ffmpeg_path")))
                row = dict(state="preparing", job_id=adoption, _signature=signature,
                    item=copy.deepcopy(item), project_id=arguments["project_id"],
                    preparation_purpose="adopt_preparation")
                self._preparations[key] = row
                self._trace_boundary("restore_completed", key, signature, item,
                    "scheduled_authoritative_legacy_adoption", adoption)
                self.preparation_changed.emit(*key, copy.deepcopy(row))
                self._drain()
                return
            elif request.get("state") in ("error", "needs_manual", "pending", "confirmation_required"):
                failure = request.get("failure") or {}
                record = {"state": "needs_manual" if request["state"] == "confirmation_required" else request["state"],
                    "error": request.get("reason") or failure.get("error", ""), "failure": copy.deepcopy(failure)}
            else:
                record = {"state": "pending", "no_saved_outcome": True,
                          "error": "尚无已确认音轨；读取、试听和导出未重新运行声音处理"}
            record.update(_signature=signature, job_id=identifier, item=copy.deepcopy(item),
                project_id=arguments["project_id"])
            self._preparations[key] = record
            self._trace_boundary("restore_completed", key, signature, item,
                "committed_passive_record", identifier)
            self.preparation_changed.emit(*key, copy.deepcopy(record))
            self.preparations_settled.emit(key[0])
        if operation in ("prepare", "confirm_prepare", "adopt_preparation"):
            project = str(Path(arguments["project_path"]).resolve())
            successes = {} if operation == "adopt_preparation" and (result or {}).get("cancelled") else {
                row.get("item_id"): row for row in (result or {}).get("items", [])}
            failures = {row.get("item_id"): row for row in (result or {}).get("failures", [])}
            for item in arguments.get("items", []):
                key = self._key(project, item, arguments.get("speaker_id", ""), arguments.get("task_id", ""))
                signature = arguments.get("_ui_signatures", {}).get(item.get("item_id")) or self._signature(item, arguments["settings"])
                if operation == "prepare" and arguments.get("manual_parameters") is not None:
                    # A remedy preview belongs to its dialog until consent.
                    # It cannot replace the default track merely by finishing.
                    continue
                if self._latest_jobs.get(key) != identifier or (key, signature) not in owned:
                    self._trace_boundary(operation + "_completed", key, signature, item,
                        "rejected_superseded_active_result", identifier)
                    continue  # Newer generation/edit ownership remains authoritative.
                current = self._preparations.get(key)
                row = copy.deepcopy(successes.get(item.get("item_id")))
                if row:
                    row["state"] = "ready" if row.get("ready_status") == "ready" else "needs_manual"
                    row["_cache_stat"] = self._file_stat(row)
                    if row.get("track_id"):
                        row.update(locked_track=True)
                        row["_base_stat"] = self._file_stat({"audio_path": row.get("base_audio_path", "")})
                else:
                    failure = copy.deepcopy(failures.get(item.get("item_id"), {}))
                    row = {"state": "pending" if (result or {}).get("cancelled") else
                        "needs_manual" if failure.get("remediable") is True else "error",
                        "error": error or failure.get("reason", failure.get("error", "处理未完成")), "failure": failure,
                        "locked_track": bool(failure.get("locked_track")) or
                            (operation == "adopt_preparation" and not (result or {}).get("cancelled"))}
                    previous = current if current and current.get("state") == "ready" else (current or {}).get("_previous_ready")
                    if (previous and previous.get("_signature") == signature and
                            export_record_is_current(previous, item, arguments["settings"]) and
                            self._file_stat(previous) == previous.get("_cache_stat") and self._file_stat(previous)):
                        row = copy.deepcopy(previous)
                        row["preparation_warning"] = error or failure.get("error") or "更新已取消，保留原有效音轨"
                row.update(_signature=signature, job_id=identifier, item=copy.deepcopy(item),
                    project_id=arguments.get("project_id", ""))
                self._preparations[key] = row
                self._trace_boundary(operation + "_completed", key, signature, item,
                    "committed_authoritative_record", identifier)
                self.preparation_changed.emit(*key, copy.deepcopy(row))
                if row.get("state") == "ready" and row.get("source_adoption"):
                    QTimer.singleShot(0, lambda project=project, task=item["task_id"]:
                        self.retirement_requested.emit(project, task))
            self.preparations_settled.emit(project)
        self._drain()

    def has_pending_preparations(self, project, task_id=None):
        project = str(Path(project).resolve())
        return any(str(Path(args.get("project_path", "")).resolve()) == project and
                   args.get("operation") in ("prepare", "confirm_prepare", "restore_preparation", "adopt_preparation") and
                   (not task_id or args.get("task_id") == task_id)
                   for args in self._arguments.values())

    def has_project_work(self, project):
        root = Path(project).resolve()
        return any(Path(args.get("project_path", "")).resolve() == root for args in self._arguments.values())

    def cancel_all(self):
        for cancellation in self.pending.values():
            cancellation.set()
