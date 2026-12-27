"""Private candidates for one production slot. Only explicit adoption can publish a track."""

from __future__ import annotations

import copy
import random
import shutil
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import Event

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from voicepack_backend.audio_tracks import get_locked_track_record
from voicepack_backend.gsv_task_contract import ACTIVE_STATUSES, TaskStatus
from voicepack_backend.project_access import project_write_scope
from voicepack_backend.project_paths import inference_output_directory, processing_path
from voicepack_service.project_ops import ProjectOpsError


@dataclass
class _Batch:
    identifier: str
    owner: object
    scope: str
    request: object
    seeds: list[int]
    directory: Path
    prior_track: tuple
    tasks: dict[str, int] = field(default_factory=dict)
    failures: dict[int, str] = field(default_factory=dict)
    candidates: list[dict] = field(default_factory=list)
    status: str = "queued"
    detail: str = ""
    backend: str = ""
    completed: int = 0
    enqueued: bool = False
    working: bool = False
    cancelled: Event = field(default_factory=Event)
    last_update: dict | None = None

    @property
    def item(self):
        return self.request.parameters["items"][0]

    @property
    def language(self):
        return self.request.parameters[self.scope + "_context"]["language"]

    def snapshot(self):
        return {"batch_id": self.identifier, "project_path": str(self.request.project_path),
            "project_id": self.request.project_id, "speaker_id": self.request.speaker_id,
            "language": self.language, "item_id": self.item["item_id"], "filename": self.item["filename"],
            "text": self.item["text"], "requested": len(self.seeds), "completed": self.completed,
            "failed": len(self.failures), "status": self.status, "detail": self.detail,
            "scoring_backend": self.backend, "candidates": [row["public"] for row in self.candidates]}


class _Work(QRunnable):
    def __init__(self, identifier, operation, run, done):
        super().__init__()
        self.identifier, self.operation, self.work, self.done = identifier, operation, run, done

    def run(self):
        try:
            result, error = self.work(), ""
        except Exception as exc:
            result, error = None, str(exc)
        self.done.emit(self.identifier, self.operation, result, error)


class ProductionBatchOps(QObject):
    settled = Signal()
    _done = Signal(str, str, object, str)

    def __init__(self, manager, send):
        super().__init__()
        self.manager, self.send = manager, send
        self._batches, self._tasks = {}, {}
        self._shutting_down = False
        self._done.connect(self._work_finished)
        manager.record_changed.connect(self._record_changed)

    @property
    def pending(self):
        return any(batch.working or batch.status in ("queued", "running", "cancelling", "adopting")
                   for batch in self._batches.values())

    def shutdown(self):
        self._shutting_down = True
        for batch in list(self._batches.values()):
            if batch.status not in ("adopting", "adopted"):
                self._cancel(batch)

    def start(self, owner, scope, payload, request, row):
        identifier, count = payload.get("batch_id"), payload.get("count")
        try:
            if uuid.UUID(identifier).hex != identifier.replace("-", "").lower() or len(identifier) not in (32, 36):
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            raise ProjectOpsError("bad_params", {"field": "batch_id"})
        if type(count) is not int or not 2 <= count <= 10:
            raise ProjectOpsError("bad_params", {"field": "count"})
        item = request.parameters["items"][0]
        language = request.parameters[scope + "_context"]["language"]
        if identifier in self._batches or any(
                (b.request.project_id, b.language, b.item["item_id"]) == (request.project_id, language, item["item_id"])
                for b in self._batches.values()):
            raise ProjectOpsError("submit_rejected", {"detail": "此槽位已有一批生成候选。"})
        current = owner._audio_item(row)
        project = Path(request.project_path).resolve()
        directory = processing_path(project, "cache") / "production-batches" / uuid.UUID(identifier).hex
        batch = _Batch(identifier, owner, scope, request, random.SystemRandom().sample(range(2 ** 32), count),
                       directory, _track_revision(project, current))
        try:
            with project_write_scope(project):
                directory.mkdir(parents=True, exist_ok=False)
                self._batches[identifier] = batch
                try:
                    self._submit(batch, 1)
                except (OSError, ValueError, RuntimeError):
                    self._batches.pop(identifier)
                    directory.rmdir()
                    raise
        except (OSError, ValueError, RuntimeError) as exc:
            raise ProjectOpsError("submit_rejected", {"detail": str(exc)}) from exc
        return self._publish(batch)

    def _submit(self, batch, number, reference_task=""):
        params = copy.deepcopy(batch.request.parameters)
        params.update(seed=batch.seeds[number - 1], production_candidate_batch=batch.identifier)
        task_id = self.manager.submit(replace(batch.request, parameters=params), batch_reference_task=reference_task)
        batch.tasks[task_id] = number
        self._tasks[task_id] = batch.identifier

    def _publish(self, batch):
        snapshot = batch.snapshot()
        if snapshot != batch.last_update:
            batch.last_update = copy.deepcopy(snapshot)
            self.send(batch.scope + ".batch.changed", snapshot)
        return snapshot

    def _record_changed(self, task_id):
        batch = self._batches.get(self._tasks.get(task_id))
        if batch is None or batch.working:
            return
        record = self.manager.get(task_id)
        if (not batch.cancelled.is_set() and not batch.enqueued
                and record.status == TaskStatus.QUEUED and record.request.inputs.get("ref_audio_sha256")):
            batch.enqueued = True
            for number in range(2, len(batch.seeds) + 1):
                try:
                    self._submit(batch, number, task_id)
                except (OSError, ValueError, RuntimeError) as exc:
                    batch.failures[number] = str(exc)
        self._advance(batch)

    def _advance(self, batch):
        records = [self.manager.get(task_id) for task_id in batch.tasks]
        active = [record for record in records if record.status in ACTIVE_STATUSES]
        if batch.cancelled.is_set():
            if not active:
                self._cleanup(batch)
            return
        batch.completed = len(records) - len(active) + len(batch.failures)
        if active:
            batch.status = "queued" if all(record.status == TaskStatus.QUEUED for record in active) and not batch.completed else "running"
            self._publish(batch)
            return
        if not batch.enqueued:
            detail = records[0].error or records[0].message
            batch.failures.update({number: detail for number in range(1, len(batch.seeds) + 1)})
            batch.completed = len(batch.seeds)
            batch.status, batch.detail = "failed", detail
            self._cleanup(batch)
            return
        # Each candidate is a separate single-slot task. A checkpoint is not
        # an accepted result, even if the worker had already written a WAV.
        completed = []
        for record in records:
            if record.status == TaskStatus.SUCCEEDED:
                completed.append(record)
            else:
                batch.failures[batch.tasks[record.task_id]] = record.error or record.message
        if not completed:
            batch.status, batch.detail = "failed", next(iter(batch.failures.values()))
            self._cleanup(batch)
            return
        batch.status = "scoring"
        self._publish(batch)
        self._work(batch, "score", lambda: _prepare(batch, completed))

    def _work(self, batch, operation, run):
        batch.working = True
        QThreadPool.globalInstance().start(_Work(batch.identifier, operation, run, self._done))

    def cancel(self, scope, payload):
        batch = self._batches.get(payload.get("batch_id"))
        if batch is None or batch.scope != scope:
            return {"status": "cancelled", "batch_id": payload.get("batch_id")}
        if batch.status == "adopting":
            raise ProjectOpsError("submit_rejected", {"detail": "正在导入已选择的音轨。"})
        self._cancel(batch)
        return batch.snapshot()

    def _cancel(self, batch):
        if batch.cancelled.is_set():
            return
        batch.cancelled.set()
        batch.candidates = []
        batch.status = "cancelling"
        self._publish(batch)
        for task_id in list(batch.tasks):
            self.manager.cancel(task_id)
        if batch.identifier in self._batches and not batch.working:
            self._advance(batch)

    def adopt(self, scope, payload):
        batch = self._batches.get(payload.get("batch_id"))
        number = payload.get("number")
        if batch is None or batch.scope != scope or batch.status != "ready" or type(number) is not int:
            raise ProjectOpsError("bad_params", {"field": "batch_id/number"})
        chosen = next((row for row in batch.candidates if row["public"]["number"] == number), None)
        if chosen is None:
            raise ProjectOpsError("bad_params", {"field": "number"})
        session = batch.owner.project_ops.opened or {}
        config = session.get("config") or {}
        training = getattr(batch.owner._completion_training(), "session", None) or {}
        if (session.get("path") != batch.request.project_path or config.get("project_id") != batch.request.project_id
                or config.get("category") != scope or training.get("speaker_id") != batch.request.speaker_id):
            raise ProjectOpsError("submit_rejected", {"detail": "项目或说话人已切换，请返回本批候选所属的工作区。"})
        batch.status, batch.detail = "adopting", ""
        self._work(batch, "adopt", lambda: _adopt(batch, chosen))
        return self._publish(batch)

    def _cleanup(self, batch, keep=""):
        if batch.working:
            return
        task_dirs = [inference_output_directory(self.manager.get(task).request.to_dict(task))
                     for task in batch.tasks if task != keep]
        self._work(batch, "cleanup", lambda: _remove_paths(batch.request.project_path, [batch.directory, *task_dirs]))

    def _work_finished(self, identifier, operation, result, error):
        batch = self._batches[identifier]
        batch.working = False
        if operation == "cleanup":
            if batch.cancelled.is_set():
                batch.status = "cancelled"
            if error:
                batch.detail = (batch.detail + "；" if batch.detail else "") + "临时候选清理失败：" + error
            self._publish(batch)
            self._batches.pop(identifier)
            for task in batch.tasks:
                self._tasks.pop(task)
            self.settled.emit()
            return
        if batch.cancelled.is_set():
            self._cleanup(batch)
            return
        if operation == "adopt":
            if error:
                if self._shutting_down:
                    self._cancel(batch)
                    return
                batch.status, batch.detail = "ready", error
            else:
                batch.status, batch.candidates = "adopted", []
                batch.owner._request_audio_states(batch.request.project_path, [batch.item["item_id"]],
                                                 batch.language if batch.scope == "air" else "")
                self._cleanup(batch, keep=result)
                return
        elif error:
            batch.status, batch.detail = "failed", error
            self._cleanup(batch)
            return
        else:
            batch.candidates, failures, batch.backend = result
            batch.failures.update(failures)
            batch.detail = next(iter(batch.failures.values()), "")
            batch.status = "ready" if batch.candidates else "failed"
            if not batch.candidates:
                self._cleanup(batch)
                return
        self._publish(batch)
        self.settled.emit()


def _track_revision(project, item):
    track = (get_locked_track_record(project, item) or {}) if item else {}
    return track.get("track_id", ""), track.get("edit_revision", 0), track.get("gain_db", 0)


def _remove_paths(project, paths):
    errors = []
    with project_write_scope(project):
        for path in paths:
            try:
                if path.is_dir():
                    shutil.rmtree(path)
            except OSError as exc:
                errors.append(str(exc))
    if errors:
        raise OSError("；".join(errors))


def _prepare(batch, records):
    from voicepack_backend.audio_processing import component_identity, process_audio, settings_hash
    from voicepack_backend.inference import validate_inference_items
    from voicepack_backend.tool_paths import get_tool_paths

    project, settings = batch.request.project_path, batch.request.postprocess_settings
    candidates, failures = [], {}
    with project_write_scope(project):
        ffmpeg = get_tool_paths().export_ffmpeg
        component, signature = component_identity(ffmpeg), settings_hash(settings)
        for record in records:
            if batch.cancelled.is_set():
                break
            task_id = record.task_id
            number = batch.tasks[task_id]
            try:
                request = record.request.to_dict(task_id)
                checked = validate_inference_items(request, record.result_data, allow_pending=False)
                output = checked["items"][0]
                if not output["validated"]:
                    raise ValueError(output.get("error") or record.error or record.message)
                processed = process_audio(output["audio_path"], batch.directory / str(number),
                    settings, ffmpeg, cancelled=batch.cancelled.is_set, automatic_prepare=True)
                candidates.append({"request": request, "result": checked,
                    "receipt": {"source_sha256": output["sha256"], "settings_hash": signature,
                        "component_sha256": component["sha256"], "processed": processed},
                    "public": {"number": number, "path": processed["path"], "task_id": task_id,
                        "duration_ms": round(1000 * processed["duration"]),
                        "seed": output["audio"]["parameters"]["seed"], "score": None}})
            except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
                failures[number] = str(exc)
        if not candidates or batch.cancelled.is_set():
            return candidates, failures, ""
        try:
            from voicepack_backend.speaker_similarity import score_candidates
            reference = records[0].request.inputs["ref_audio_path"]
            backend, scores = score_candidates(reference,
                [(row["public"]["number"], row["public"]["path"]) for row in candidates],
                cancelled=batch.cancelled.is_set)
        except (ImportError, OSError, ValueError, RuntimeError):
            return candidates, failures, ""
        for row in candidates:
            row["public"]["score"] = scores.get(row["public"]["number"])
        candidates.sort(key=lambda row: (row["public"]["score"] is None,
             -(row["public"]["score"] or 0), row["public"]["number"]))
        return candidates, failures, backend


def _adopt(batch, choice):
    from voicepack_backend import air_voicepack, land_voicepack
    from voicepack_backend.audio_export import _item_source_guard
    from voicepack_backend.audio_preparation import prepare_audio_items
    from voicepack_backend.audio_tracks import finish_generated_candidate
    from voicepack_backend.tool_paths import get_tool_paths
    from voicepack_service.land_adoption import adopt_air_generated_result

    project, request = batch.request.project_path, choice["request"]
    land = batch.scope == "land"
    adopter = land_voicepack.adopt_generated_result if land else adopt_air_generated_result
    load_store = land_voicepack.load_land_store if land else air_voicepack.load_air_store
    key = batch.item["item_id"]

    def slot(store):
        return (store["items"] if land else store["languages"][batch.language]["items"])[key]

    with project_write_scope(project), _item_source_guard(project, {"scope": batch.scope, "trigger_id": key}):
        current = slot(load_store(project))
        if current.get("pending_generated_audio") or _track_revision(project, batch.owner._audio_item(current)) != batch.prior_track:
            raise ValueError("此槽位的音轨已更新；候选未覆盖当前音轨。")
        updated = adopter(project, request, choice["result"])
        summary = updated.get("apply_summary", {})
        if key not in summary.get("adopted", []):
            raise ValueError("生成期间台词或音轨已改变；候选未覆盖当前音轨。")
        row = slot(updated)
        item = batch.owner._audio_item(dict(row, current_audio=row["pending_generated_audio"]))
        try:
            prepared = prepare_audio_items([item], project_path=project, project_id=request["project_id"],
                speaker_id=request["speaker_id"], task_id=request["task_id"], settings=batch.request.postprocess_settings,
                ffmpeg_path=get_tool_paths().export_ffmpeg, processed_candidate=choice["receipt"])
            if not prepared["stats"]["ready"]:
                raise ValueError(next((entry["error"] for entry in prepared["failures"]), "候选音轨尚未就绪。"))
        except Exception:
            # Preparation diagnostics may fail after the track and slot already committed.
            current_audio = slot(load_store(project)).get("current_audio") or {}
            if (current_audio.get("audio_id"), current_audio.get("task_id")) == (item["audio_id"], request["task_id"]):
                return request["task_id"]
            finish_generated_candidate(project, item, commit=False)
            raise
        return request["task_id"]
