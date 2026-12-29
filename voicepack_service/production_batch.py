"""Private candidates for one production slot. Only explicit adoption can publish a track."""

from __future__ import annotations

import copy
import logging
import os
import random
import shutil
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import Event

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from voicepack_backend.audio_tracks import get_locked_track_record, track_record_is_current
from voicepack_backend.gsv_task_contract import ACTIVE_STATUSES, TaskStatus
from voicepack_backend.project_access import project_write_scope
from voicepack_backend.project_paths import inference_output_directory, processing_path
from voicepack_service.project_ops import ProjectOpsError


CURRENT_TRACK = -1  # 0 is the player's idle value. Generated choices start at 1.


@dataclass
class _Batch:
    identifier: str
    owner: object
    scope: str
    request: object
    seeds: list[int]
    directory: Path
    prior_track: tuple
    current_track: dict | None = None
    land_update: dict = field(default_factory=dict)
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
            "scoring_backend": self.backend, "candidates": [row["public"] for row in self.candidates],
            "current_track": self.current_track, **self.land_update}


class _Work(QRunnable):
    def __init__(self, identifier, operation, run, done):
        super().__init__()
        self.identifier, self.operation, self.work, self.done = identifier, operation, run, done

    def run(self):
        try:
            result, error = self.work(), ""
        except Exception as exc:
            result, error = None, str(exc) or type(exc).__name__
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

    def start(self, owner, scope, payload, request, row, track):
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
        if ((scope == "land" and "expected_track" in payload and payload["expected_track"] !=
             [track.get("base_id", ""), track.get("edit_revision", 0)])
                or "expected_gain_db" in payload and payload["expected_gain_db"] != track.get("gain_db", 0)):
            raise ProjectOpsError("submit_rejected", {"detail": "当前音轨已改变，请重新确认后生成。"})
        batch = _Batch(identifier, owner, scope, request, random.SystemRandom().sample(range(2 ** 32), count),
                       directory, _track_revision(current, track))
        try:
            with project_write_scope(project):
                directory.mkdir(parents=True, exist_ok=False)
                self._batches[identifier] = batch
                if current and track_record_is_current(track, current) and track.get("audio_path"):
                    self._work(batch, "compare", lambda: _snapshot_current(batch, current, track))
                else:
                    self._submit(batch, 1)
        except (OSError, ValueError, RuntimeError) as exc:
            if self._batches.pop(identifier, None) is not None:
                directory.rmdir()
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
        if batch is None or batch.working or batch.status not in ("queued", "running", "cancelling"):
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
        if batch.status == "adopted":
            return batch.snapshot()
        if batch.status == "adopting":
            raise ProjectOpsError("submit_rejected", {"detail": "正在导入已选择的音轨。"})
        self._cancel(batch)
        return batch.snapshot()

    def _cancel(self, batch):
        if batch.cancelled.is_set():
            return
        batch.cancelled.set()
        batch.candidates = []
        batch.current_track = None
        batch.status = "cancelling"
        self._publish(batch)
        for task_id in list(batch.tasks):
            if self.manager.get(task_id).status in ACTIVE_STATUSES:
                self.manager.cancel(task_id)
        if batch.identifier in self._batches and not batch.working:
            self._advance(batch)

    def adopt(self, scope, payload):
        batch = self._batches.get(payload.get("batch_id"))
        number = payload.get("number")
        if (batch is None or batch.scope != scope or batch.status != "ready"
                or type(number) is not int or number <= 0):
            raise ProjectOpsError("bad_params", {"field": "batch_id/number"})
        chosen = next((row for row in batch.candidates if row["public"]["number"] == number), None)
        if chosen is None:
            raise ProjectOpsError("bad_params", {"field": "number"})
        if (not self._active_target(batch)
                or payload.get("project_id", batch.request.project_id) != batch.request.project_id
                or payload.get("language", batch.language) != batch.language
                or payload.get("item_id", batch.item["item_id"]) != batch.item["item_id"]):
            raise ProjectOpsError("submit_rejected", {"detail": "项目、说话人或目标槽位已切换，请返回本批候选所属的工作区。"})
        batch.status, batch.detail, batch.land_update = "adopting", "", {}
        self._work(batch, "adopt", lambda: _adopt(batch, chosen))
        return self._publish(batch)

    @staticmethod
    def _active_target(batch):
        session = batch.owner.project_ops.opened or {}
        config = session.get("config") or {}
        training = getattr(batch.owner._completion_training(), "session", None) or {}
        return (session.get("path") == batch.request.project_path
                and config.get("project_id") == batch.request.project_id
                and config.get("category") == batch.scope
                and training.get("speaker_id") == batch.request.speaker_id)

    def _cleanup(self, batch, keep=""):
        if batch.working:
            return
        batch.current_track = None
        paths = [batch.directory]
        for task in batch.tasks:
            request = self.manager.get(task).request
            if task != keep and request.parameters.get("production_candidate_batch") == batch.identifier:
                paths.append(inference_output_directory(request.to_dict(task)))
        self._work(batch, "cleanup", lambda: _remove_paths(batch.request.project_path, paths))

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
        if operation == "compare" and not error:
            batch.current_track = result
            try:
                self._submit(batch, 1)
            except (OSError, ValueError, RuntimeError) as exc:
                error = str(exc)
            else:
                self._publish(batch)
                return
        if operation == "adopt":
            if error:
                # The original dialog may have gone away while committing.
                if self._shutting_down or not self._active_target(batch):
                    self._cancel(batch)
                    return
                batch.status, batch.detail = "ready", error
            else:
                batch.status, batch.candidates, batch.current_track = "adopted", [], None
                batch.owner._request_audio_states(batch.request.project_path, [batch.item["item_id"]],
                                                 batch.language if batch.scope == "air" else "")
                self._cleanup(batch, keep=result)
                return
        elif error:
            batch.status, batch.detail = "failed", error
            self._cleanup(batch)
            return
        else:
            batch.candidates, failures, batch.backend, batch.current_track = result
            batch.failures.update(failures)
            batch.detail = next(iter(batch.failures.values()), "")
            batch.status = "ready" if batch.candidates else "failed"
            if not batch.candidates:
                self._cleanup(batch)
                return
        self._publish(batch)
        self.settled.emit()


def _track_revision(item, track):
    # An empty air slot returns None, a land slot an empty mapping.
    return ((item or {}).get("audio_id", ""), track.get("base_id", ""), track.get("track_id", ""),
            track.get("edit_revision", 0), track.get("gain_db", 0),
            track.get("audio_path", ""), track.get("export_sha256", ""))


def _snapshot_current(batch, item, track):
    """Freeze exactly the edited, post-fader preview without publishing a delivery."""
    from voicepack_backend.audio_io import copy_verified, file_hash, file_token
    from voicepack_backend.audio_tracks import validate_track_record
    from voicepack_backend.track_delivery_pcm import _render_samples

    project = batch.request.project_path
    with project_write_scope(project):
        source, dest = Path(track["audio_path"]), batch.directory / "current.wav"
        if not source.is_file():
            return None
        validate_track_record(project, track, item, require_current=False, verify_file=False, _verify_source=False)
        spec = track["clip_specification"]
        gain = track.get("gain_db", 0)
        if gain:
            token = file_token(source)
            if file_hash(source) != track["export_sha256"]:
                raise ValueError("比较用剪辑文件已改变，请重新确认音轨。")
            _render_samples(source, dest, spec, dict(spec, gain_db=gain), batch.cancelled.is_set)
            if file_token(source) != token or (token is None and file_hash(source) != track["export_sha256"]):
                raise ValueError("准备试听时音轨文件已改变，请重新确认。")
        else:
            copy_verified(source, dest, track["export_sha256"], cancelled=batch.cancelled.is_set)
        return {"number": CURRENT_TRACK, "path": str(dest), "score": None,
                "duration_ms": round(spec["frames"] * 1000 / spec["sample_rate"])}


def _release_playing_file(action, path, error_info):
    # Closing the popup queues stopClip on the audio thread. On Windows its
    # reader can still own this WAV for a short time on first device startup.
    # Retry only that unlink on the existing cleanup worker, never the tree.
    error = error_info[1]
    if action is not os.unlink or not path.lower().endswith(".wav"):
        raise error
    for delay in (.02, .05, .1, .2, .4, .8):
        if getattr(error, "winerror", None) not in (32, 33):
            break
        time.sleep(delay)
        try:
            action(path)
            return
        except FileNotFoundError:
            return
        except OSError as exc:
            error = exc
    raise error


def _remove_paths(project, paths):
    errors = []
    with project_write_scope(project):
        for path in paths:
            try:
                if path.is_dir():
                    shutil.rmtree(path, onerror=_release_playing_file)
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
        current = dict(batch.current_track) if batch.current_track else None
        if not candidates or batch.cancelled.is_set():
            return candidates, failures, "", current
        try:
            from voicepack_backend.speaker_similarity import score_candidates
            reference = records[0].request.inputs.get("ref_audio_path")
            inputs = [(row["public"]["number"], row["public"]["path"]) for row in candidates]
            if current:
                inputs.append((CURRENT_TRACK, current["path"]))
            backend, scores = score_candidates(reference, inputs, cancelled=batch.cancelled.is_set)
        except (ImportError, OSError, ValueError, RuntimeError):
            return candidates, failures, "", current
        if current:
            current["score"] = scores.get(CURRENT_TRACK)
        for row in candidates:
            row["public"]["score"] = scores.get(row["public"]["number"])
        candidates.sort(key=lambda row: (row["public"]["score"] is None,
             -(row["public"]["score"] or 0), row["public"]["number"]))
        return candidates, failures, backend, current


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
    key = batch.item["item_id"]

    def load_slot():
        store = (land_voicepack.load_land_store_raw(project, slot_keys=(key,)) if land
                 else air_voicepack.load_air_store(project, language=batch.language, slot_ids=(key,)))
        return slot(store)

    def slot(store):
        return (store["items"] if land else store["languages"][batch.language]["items"])[key]

    if (request["parameters"].get("production_candidate_batch") != batch.identifier
            or batch.tasks.get(request["task_id"]) != choice["public"]["number"]):
        raise ValueError("候选与生成批次不一致，未替换当前音轨。")
    with project_write_scope(project):
        with _item_source_guard(project, {"scope": batch.scope, "trigger_id": key}):
            current = load_slot()
            source = batch.owner._audio_item(current)
            prior = (get_locked_track_record(project, source) or {}) if source else {}
            if current.get("pending_generated_audio") or _track_revision(source, prior) != batch.prior_track:
                raise ValueError("此槽位的音轨已更新，请重新生成候选。")
        if batch.current_track:
            from voicepack_backend.audio_io import file_hash
            if file_hash(prior["audio_path"]) != prior["export_sha256"]:
                raise ValueError("比较期间当前音轨的剪辑文件已改变，请重新生成候选。")
        # The adopter reserves the frozen lyrics/audio, then sealing rechecks the
        # prior track + gain under the publication lock. No slot lock across DSP.
        updated = adopter(project, request, choice["result"])
        summary = updated.get("apply_summary", {})
        if key not in summary.get("adopted", []):
            if land:
                batch.land_update = {"revision": updated["revision"]}
            raise ValueError("生成期间台词或音轨已改变，请重新生成候选。")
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
            current_audio = load_slot().get("current_audio") or {}
            if (current_audio.get("audio_id"), current_audio.get("task_id")) != (item["audio_id"], request["task_id"]):
                finish_generated_candidate(project, item, commit=False)
                raise
        finally:
            if land:
                from voicepack_service.land_ops import _land_audio_update
                try:
                    batch.land_update = _land_audio_update(project, key, item["audio_id"])
                except (OSError, ValueError, KeyError):
                    # A view read must not turn a committed task into a disposable candidate.
                    logging.getLogger(__name__).exception("Could not project committed batch slot %s", key)
        return request["task_id"]
