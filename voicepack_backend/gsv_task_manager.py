"""Application-owned, serial GSV jobs with durable records and streamed events."""

from __future__ import annotations

from voicepack_backend.project_paths import project_descriptor_path

from voicepack_backend.project_paths import speaker_path, project_layout, speaker_resource_roots, owned_generated_path
from voicepack_backend.project_access import file_lease, project_write_scope, project_writer
from voicepack_backend.project_paths import project_record
import codecs
import copy
import json
import os
import shutil
import threading
import time
import uuid
import hashlib
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QStandardPaths, QTimer, Signal, QRunnable, QThreadPool

# 顶层不得拉 QtWidgets：常驻服务（voicepack_service）只允许 QtCore，任务记录/提交/
# 取消逻辑要在无 Widgets 的服务进程里复用。QApplication 只在 GUI 单例入口用，
# 已下沉到 get_task_manager() 内部。

from voicepack_backend.gsv_task_contract import ACTIVE_STATUSES, EventKind, TaskEvent, TaskKind, TaskRequest, TaskStatus
from voicepack_backend.project_store import _atomic_json_write
from voicepack_backend.storage import exclusive_store_lease, read_json, training_directory
from voicepack_backend.win_job import WindowsJob
from voicepack_backend.worker_entries import worker_script


_TRAINING = (TaskKind.GPT_TRAIN, TaskKind.SOVITS_TRAIN)


class TaskManagerError(ValueError):
    """A task could not be safely recorded or started."""


class _PrepareReferences(QRunnable):
    def __init__(self, cache, request, captured, identifier, finished):
        super().__init__()
        self.cache, self.request, self.captured = cache, request, captured
        self.identifier, self.finished = identifier, finished

    def run(self):
        from voicepack_backend.project_access import project_write_scope
        try:
            with project_write_scope(self.request["project_path"]):
                result = self.cache.prepare(self.request, self.captured)
            self.finished.emit(self.identifier, result, "")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.finished.emit(self.identifier, None, str(exc))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


_final_path_cache: dict[str, str] = {}


def _resolved_key(path: Path) -> str:
    """带记忆的 normcase(resolve())：打开项目时同批路径会被过滤上百次。

    记录的 request.project_path 在记录存活期内不可变（重定位是整条替换记录），
    同一会话内项目目录也不重映射，所以按 normcase 后的路径串记忆是安全的；
    缓存有界，满了整体清空重算，不无界增长。
    """
    key = os.path.normcase(str(path))
    value = _final_path_cache.get(key)
    if value is None:
        value = os.path.normcase(str(Path(path).resolve()))
        if len(_final_path_cache) >= 4096:
            _final_path_cache.clear()
        _final_path_cache[key] = value
    return value


def _same_path(first: Path, second: Path) -> bool:
    return _resolved_key(first) == _resolved_key(second)


@dataclass
class TaskRecord:
    task_id: str
    request: TaskRequest
    task_dir: Path
    status: TaskStatus = TaskStatus.QUEUED
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    stage: str = ""
    message: str = "等待执行"
    progress: float | None = None
    outputs: list[str] = field(default_factory=list)
    result_data: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    retry_of: str = ""
    pid: int | None = None

    @property
    def request_path(self) -> Path:
        return self.task_dir / "request.json"

    @property
    def state_path(self) -> Path:
        return self.task_dir / "state.json"

    @property
    def log_path(self) -> Path:
        return self.task_dir / "task.log"

    @property
    def event_log_path(self) -> Path:
        return self.task_dir / "events.jsonl"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1, "task_id": self.task_id,
            "request": self.request.to_dict(self.task_id), "task_dir": str(self.task_dir),
            "status": str(self.status), "created_at": self.created_at,
            "updated_at": self.updated_at, "stage": self.stage,
            "message": self.message, "progress": self.progress,
            "outputs": self.outputs, "result_data": self.result_data,
            "error": self.error, "retry_of": self.retry_of, "pid": self.pid,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskRecord:
        if data.get("schema_version") != 1:
            raise TaskManagerError("任务记录版本不受支持。")
        return cls(
            task_id=data["task_id"], request=TaskRequest.from_dict(data["request"]),
            task_dir=Path(data["task_dir"]), status=TaskStatus(data["status"]),
            created_at=data["created_at"], updated_at=data["updated_at"],
            stage=data.get("stage", ""), message=data.get("message", ""),
            progress=data.get("progress"), outputs=list(data.get("outputs", [])),
            result_data=dict(data.get("result_data", {})), error=data.get("error", ""),
            retry_of=data.get("retry_of", ""), pid=data.get("pid"),
        )


class TaskManager(QObject):
    record_changed = Signal(str)
    task_event = Signal(object)
    idle = Signal()
    session_changed = Signal(dict)
    _references_ready = Signal(str, object, str)
    _asr_worker_message = Signal(str, str, object)
    _gsv_weights_copied = Signal(str, object)

    def __init__(self, parent: QObject | None = None, *, catalog_dir: Path | None = None,
                 runtime_python: Path | None = None, worker_path: Path | None = None,
                 cancel_grace_ms: int = 2500, gsv_root: Path | None = None) -> None:
        super().__init__(parent)
        self._default_catalog = catalog_dir is None
        self._legacy_catalog_dir = None
        if catalog_dir is None:
            from voicepack_backend.application_paths import get_app_paths
            catalog_dir = get_app_paths().data_dir / "tasks"
            old_directory = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
            if old_directory:
                legacy = Path(old_directory) / "tasks"
                if legacy.resolve() != catalog_dir.resolve():
                    self._legacy_catalog_dir = legacy
        self.catalog_dir = Path(catalog_dir)
        self.catalog_path = self.catalog_dir / "catalog.json"
        self.runtime_python = Path(runtime_python) if runtime_python is not None else None
        self.gsv_root = Path(gsv_root).resolve() if gsv_root is not None else None
        self._runtime_injected = runtime_python is not None or worker_path is not None
        self.device_inventory_provider = None
        self.worker_path = Path(worker_path) if worker_path is not None else worker_script("worker")
        self.cancel_grace_ms = cancel_grace_ms
        self.catalog_errors: list[str] = []
        self._records: dict[str, TaskRecord] = {}
        self._discovered_projects: set[str] = set()
        self._project_open_discovery: list[dict[str, Any]] = []
        self._resume_cache: dict[str, tuple[str, bool]] = {}
        from voicepack_backend.inference_references import ReferenceSnapshots
        self._reference_snapshots = ReferenceSnapshots()
        self._reference_pending = set()
        self._prewarm_preparations = {}
        self._references_ready.connect(self._prepared_references)
        self._queue: deque[str] = deque()
        self._active_id: str | None = None
        self._process: QProcess | None = None
        self._asr_cancel: threading.Event | None = None
        self._asr_worker_message.connect(self._receive_asr_worker_message)
        self._copying_weights = {}
        self._training_leases = {}
        self._weight_copy_callbacks = {}
        self._gsv_weights_copied.connect(self._finish_gsv_weight_copy)
        self._job: WindowsJob | None = None
        self._streams: dict[str, Any] = {}
        self._stdout_buffer = ""
        self._stdout_decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._stderr_decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._parse_pending = False
        self._finished: tuple[int, QProcess.ExitStatus] | None = None
        self._finished_at = 0.0
        self._result_seen = False
        self._error_seen = False
        self._shutting_down = False
        self._component_operation = False
        self._changed: set[str] = set()
        self._needs_save: set[str] = set()
        self._state_write_retries: dict[str, dict[str, Any]] = {}
        self._pump_timer = QTimer(self)
        self._pump_timer.setSingleShot(True)
        self._pump_timer.timeout.connect(self._pump)
        self._parse_timer = QTimer(self)
        self._parse_timer.setSingleShot(True)
        self._parse_timer.timeout.connect(self._parse_stdout)
        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.timeout.connect(self.idle.emit)
        self._cancel_timer = QTimer(self)
        self._cancel_timer.setSingleShot(True)
        self._cancel_timer.timeout.connect(self._force_active_cancel)
        self._notify_timer = QTimer(self)
        self._notify_timer.setInterval(75)
        self._notify_timer.timeout.connect(self._flush_notifications)
        self._save_timer = QTimer(self)
        self._save_timer.setInterval(1000)
        self._save_timer.timeout.connect(self._flush_states)
        self._finish_timer = QTimer(self)
        self._finish_timer.setInterval(75)
        self._finish_timer.timeout.connect(self._check_finished)
        from voicepack_ui.inference_session import InferenceSession
        self._resident = InferenceSession(self)
        self._resident.changed.connect(self.session_changed)
        self._resident_active = False
        self._load_catalog()

    def session_snapshot(self) -> dict:
        return copy.deepcopy(self._resident.state)

    def set_inference_page_visible(self, owner: str, visible: bool) -> None:
        self._resident.visible(owner, visible)

    def request_prewarm(self, request: TaskRequest, owner: str = "") -> bool:
        from voicepack_ui.inference_session import one_shot_only
        if (self._component_operation or not self._resident_enabled()
                or self._resident.suppressed
                or request.kind != TaskKind.INFERENCE or one_shot_only(request.to_dict())):
            return False
        try:
            from voicepack_backend.project_access import assert_project_writable
            from voicepack_backend.bundles import freeze_execution_source
            assert_project_writable(request.project_path)
            data = request.to_dict()
            if self._runtime_injected or self.gsv_root is not None:
                # 与 submit 同序：运行环境被注入或指定了 gsv_root 时先落到那棵树再冻结来源。
                # 先冻结会拿到本地来源身份，预热与首条真实任务的路由不一致，会话刚热好就被重建。
                from voicepack_backend.relocation import normalize_request
                data = normalize_request(data, self.gsv_root or Path(data["inputs"].get("gsv_root", "")))
                data["inputs"]["_managed_runtime"] = True
            else:
                data["inputs"].pop("_managed_runtime", None)
            freeze_execution_source(data)
            captured = self._reference_snapshots.capture(data)
            identifier = "warm:" + uuid.uuid4().hex
            self._prewarm_preparations[owner] = (identifier, request.project_id, request.speaker_id, request.gsv_version)
            QThreadPool.globalInstance().start(_PrepareReferences(
                self._reference_snapshots, data, captured, identifier, self._references_ready))
            return True
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self._resident._state("failed", f"预热不可用：{exc}")
            return False

    def _prepared_references(self, identifier, data, error):
        if identifier.startswith("warm:"):
            owners = [owner for owner, current in self._prewarm_preparations.items() if current[0] == identifier]
            if not owners or self._shutting_down:
                return
            owner = owners[0]
            del self._prewarm_preparations[owner]
            if owner and owner not in self._resident.visible_owners:
                return
            if error:
                self._resident._state("failed", "参考音频准备失败：" + error)
            else:
                self._resident.enqueue_warm(TaskRequest.from_dict(data), owner)
            return
        self._reference_pending.discard(identifier)
        record = self._records.get(identifier)
        if record is None or record.status != TaskStatus.QUEUED:
            return
        if not error:
            try:
                record.request = TaskRequest.from_dict(data)
                payload = record.request.to_dict(identifier)
                payload["retry_of"] = record.retry_of
                _atomic_json_write(record.request_path, payload)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                error = str(exc)
        if error:
            record.status, record.error = TaskStatus.FAILED, error
            record.message = "参考音频准备失败：" + error
        self._persist_safe(record)
        self.record_changed.emit(identifier)
        self._pump_timer.start(0)

    def invalidate_speaker_prewarm(self, project_id, speaker_id, version):
        for owner, preparation in list(self._prewarm_preparations.items()):
            if preparation[1:] == (project_id, speaker_id, version):
                del self._prewarm_preparations[owner]
        self._resident.invalidate_speaker(project_id, speaker_id, version)

    def release_inference_session(self) -> bool:
        self._prewarm_preparations.clear()
        if self._resident_active:
            return False
        return self._resident.stop(explicit=True)

    def has_live_session(self) -> bool:
        return self._resident.live

    def _resident_enabled(self) -> bool:
        # Injected workers keep their historical one-shot test/diagnostic contract.
        return not self._runtime_injected and os.environ.get("VOICEWT_INFERENCE_ONESHOT") != "1"

    def _resident_done(self, task_id: str, code: int) -> None:
        if not self._resident_active or task_id != self._active_id:
            return
        self._finished = (code, QProcess.ExitStatus.NormalExit if code == 0 else QProcess.ExitStatus.CrashExit)
        self._finished_at = time.monotonic()
        self._check_finished()

    def get(self, task_id: str) -> TaskRecord | None:
        return self._records.get(task_id)

    @contextmanager
    def open_project_discovery(self, project_path: Path):
        """Coalesce ordinary recovery only within one synchronous open call.

        Explicit records(refresh=True) and explicit reconciliation still scan.
        This scope holds no task/path views and cannot survive a project open.
        """
        scope = {"key": os.path.normcase(str(Path(project_path).resolve())), "discovered": False}
        self._project_open_discovery.append(scope)
        try:
            yield
        finally:
            self._project_open_discovery.pop()

    def has_open_project_discovery(self, project_path: Path) -> bool:
        key = os.path.normcase(str(Path(project_path).resolve()))
        for scope in reversed(self._project_open_discovery):
            if scope["key"] == key:
                return bool(scope["discovered"])
        return False

    def records(self, project_path: Path | None = None, speaker_id: str | None = None,
                *, refresh: bool = False) -> list[TaskRecord]:
        if project_path is not None:
            key = os.path.normcase(str(Path(project_path).resolve()))
            if refresh or key not in self._discovered_projects:
                self._discover_project(Path(project_path))
                self._discovered_projects.add(key)
                for scope in self._project_open_discovery:
                    if scope["key"] == key:
                        scope["discovered"] = True
        matches = [record for record in self._records.values()
                   if (project_path is None or _same_path(record.request.project_path, Path(project_path)))
                   and (speaker_id is None or record.request.speaker_id == speaker_id)]
        # 毫秒时间相同的原任务与重试记录，不能依赖磁盘发现顺序。
        return sorted(matches, key=lambda record: (record.created_at, bool(record.retry_of), record.updated_at),
                      reverse=True)

    def has_active(self, project_path: Path | None = None) -> bool:
        return any((record.status in ACTIVE_STATUSES or record.task_id in self._copying_weights) and (
            project_path is None or _same_path(record.request.project_path, Path(project_path))
        ) for record in self._records.values())

    @project_writer('request', 'project_path')
    def submit(self, request: TaskRequest, *, retry_of: str = "", inventory: dict | None = None,
               reference_audio: bytes | None = None, batch_reference_task: str = "") -> str:
        if self._shutting_down:
            raise TaskManagerError("任务管理器正在关闭，不能提交新任务。")
        if self._component_operation:
            raise TaskManagerError("可选组件正在更新；请等待文件操作完成后再提交模型任务。")
        # Copy mutable dictionaries before a UI can change its speaker or profile.
        request = replace(request, kind=TaskKind(request.kind),
                          project_path=Path(request.project_path).resolve(),
                          inputs=copy.deepcopy(request.inputs), parameters=copy.deepcopy(request.parameters),
                          relocation=copy.deepcopy(request.relocation),
                          device_selection=copy.deepcopy(request.device_selection or
                              (request.parameters.get("device_selection", {}) if request.kind != TaskKind.ASR else {})),
                          expected_outputs=tuple(Path(path).resolve() for path in request.expected_outputs),
                          resume_from=Path(request.resume_from).resolve() if request.resume_from else None)
        try:
            from voicepack_backend.bundles import freeze_execution_source
            normalized = request.to_dict()
            if self._runtime_injected or self.gsv_root is not None:
                from voicepack_backend.relocation import normalize_request
                target = self.gsv_root or Path(request.inputs.get("gsv_root", ""))
                normalized = normalize_request(normalized, target)
                normalized["inputs"]["_managed_runtime"] = True
            else:
                normalized["inputs"].pop("_managed_runtime", None)
                if retry_of and request.kind != TaskKind.ASR:
                    frozen = normalized["inputs"].pop("local_gsv_source", None)
                    from voicepack_backend.bundles import request_bundle
                    active = request_bundle(normalized).local_source
                    if (not active or not frozen or not frozen.get("identity")
                            or active["identity"] != frozen["identity"] or active["family"] != frozen["family"]):
                        raise ValueError("原任务的运行环境未启用或无法证明兼容；请重选原来源，或新建任务。")
            bundle = freeze_execution_source(normalized)
            if request.kind != TaskKind.ASR:
                from voicepack_backend.version_policy import require_supported_version
                require_supported_version(request.gsv_version, local_source=bundle.local_source)
            request = TaskRequest.from_dict(normalized)
            if retry_of and request.relocation:
                request.relocation["historical_task_id"] = retry_of
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise TaskManagerError(f"无法安全迁移任务工具路径，未启动后台：{exc}") from exc
        self._speaker_dir(request)
        frozen_inventory = None
        frozen_asr_audio = None
        frozen_list = None
        reference_capture = None
        if request.kind == TaskKind.ASR:
            try:
                from voicepack_backend.asr import asr_purpose
                purpose = asr_purpose(request.to_dict())
                if inventory is None:
                    source = request.inputs.get("inventory_path") or request.inputs.get("items_path")
                    if not source:
                        raise TaskManagerError("ASR须先完成异步音频清单扫描，再提交冻结清单。")
                    inventory = json.loads(Path(source).read_text(encoding="utf-8-sig"))
                frozen_inventory = copy.deepcopy(inventory)
                items = frozen_inventory.get("items")
                if not isinstance(items, list) or not items:
                    raise TaskManagerError("ASR冻结输入清单为空或无效。")
                if purpose == "reference_text":
                    if len(items) != 1 or items[0].get("skip_reason"):
                        raise TaskManagerError("参考文本识别必须冻结一条有效音频。")
                    item = items[0]
                    source_audio = Path(item["path"])
                    from voicepack_backend.reference_audio import MAX_REFERENCE_BYTES
                    if item["size"] > MAX_REFERENCE_BYTES:
                        raise TaskManagerError("参考音频超过64MB。")
                    frozen_asr_audio = reference_audio if reference_audio is not None else source_audio.read_bytes()
                    if (not isinstance(frozen_asr_audio, bytes) or len(frozen_asr_audio) != item["size"]
                            or hashlib.sha256(frozen_asr_audio).hexdigest() != item["sha256"]):
                        raise TaskManagerError("参考识别音频与冻结指纹不一致，未提交。")
                    request.inputs.setdefault("source_audio_path", str(source_audio.resolve()))
                    request.inputs.setdefault("source_audio_sha256", item["sha256"])
                    if request.inputs["source_audio_sha256"] != item["sha256"]:
                        raise TaskManagerError("参考识别来源SHA与输入副本不一致。")
                request.inputs["inventory_signature"] = hashlib.sha256(json.dumps(items, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
                request.inputs.pop("inventory_path", None)
                draft_path = project_record(request.project_path, "training_workspace.json")
                if draft_path.is_file():
                    draft = json.loads(draft_path.read_text(encoding="utf-8"))
                    saved = draft["speakers"][request.speaker_id]
                    if draft["project_id"] != request.project_id:
                        raise TaskManagerError("ASR请求的项目ID与已保存草稿不一致。")
                    if purpose == "dataset_annotation":
                        request.parameters.setdefault("input_revision", saved.get("input_revision", 0))
                        request.parameters.setdefault("source_list_path", saved.get("list_path", ""))
                        request.parameters.setdefault("annotation_revision", saved.get("annotation_revision", ""))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise TaskManagerError(f"无法冻结ASR请求：{exc}") from exc
        elif request.kind == TaskKind.INFERENCE:
            from voicepack_backend.inference import inference_checkpoint
            # Validate complete item/context identities before allocating files.
            inference_checkpoint(request.to_dict("validation"))
            if request.parameters.get("seed") == -1:
                request.parameters["seed"] = uuid.uuid4().int & 0xffffffff
                request.parameters["requested_seed"] = -1
            auxiliary = request.parameters.get("aux_ref_audio_paths", [])
            if not isinstance(auxiliary, list) or len(auxiliary) > 20 or any(not isinstance(path, str) or not path for path in auxiliary):
                raise TaskManagerError("辅助参考音频须为最多20个文件的路径列表。")
            if len({os.path.normcase(str(Path(path).resolve())) for path in auxiliary}) != len(auxiliary):
                raise TaskManagerError("辅助参考音频重复。")
            if batch_reference_task:
                source = self._records[batch_reference_task].request
                batch_key = "air_production_batch" if request.parameters.get("air_production_batch") else "production_candidate_batch"
                if (not request.parameters.get(batch_key) or
                        source.parameters.get(batch_key) != request.parameters[batch_key] or
                        (source.project_path, source.project_id, source.speaker_id) !=
                        (request.project_path, request.project_id, request.speaker_id) or
                        source.inputs.get("source_ref_audio_path") != str(Path(request.inputs["ref_audio_path"]).resolve()) or
                        source.inputs.get("source_aux_ref_audio_paths") != [str(Path(path).resolve()) for path in auxiliary] or
                        not source.inputs.get("ref_audio_sha256")):
                    raise TaskManagerError("本条任务与本批冻结的参考音频不一致，无法沿用。")
                for key in ("ref_audio_path", "ref_audio_sha256", "source_ref_audio_path", "source_aux_ref_audio_paths",
                            "aux_ref_audio_hashes", "reference_source_identity"):
                    request.inputs[key] = copy.deepcopy(source.inputs[key])
                request.parameters["aux_ref_audio_paths"] = copy.deepcopy(source.parameters["aux_ref_audio_paths"])
            else:
                reference_capture = self._reference_snapshots.capture(request.to_dict())
                request.inputs["reference_source_identity"] = reference_capture
        elif request.inputs.get("list_path"):
            source = Path(request.inputs["list_path"])
            if source.is_file():
                try:
                    frozen_list = source.read_bytes()
                    request.inputs.setdefault("source_list_path", str(source.resolve()))
                    request.inputs["list_sha256"] = hashlib.sha256(frozen_list).hexdigest()
                except OSError as exc:
                    raise TaskManagerError(f"无法冻结标注文件：{exc}") from exc
        signature = self._signature(request)
        for existing in self._records.values():
            if existing.status in ACTIVE_STATUSES and self._signature(existing.request) == signature:
                return existing.task_id
        task_id = uuid.uuid4().hex
        record = TaskRecord(task_id, request, speaker_path(request.project_path, request.speaker_id, "tasks") / task_id, retry_of=retry_of)
        created_task_dir = False
        try:
            record.task_dir.mkdir(parents=True, exist_ok=False)
            created_task_dir = True
            if request.kind in _TRAINING:
                self._claim_training(record)
            if frozen_inventory is not None:
                if frozen_asr_audio is not None:
                    item = frozen_inventory["items"][0]
                    audio_path = record.task_dir / ("reference_input" + Path(item["path"]).suffix.lower())
                    with audio_path.open("xb") as handle:
                        handle.write(frozen_asr_audio)
                        handle.flush()
                        os.fsync(handle.fileno())
                    stat = audio_path.stat()
                    from voicepack_backend.runtime_file_identity import file_change_token
                    item.update(path=str(audio_path.resolve()), name=audio_path.name,
                                size=stat.st_size, mtime_ns=stat.st_mtime_ns,
                                ino=stat.st_ino, ctime_ns=stat.st_ctime_ns,
                                file_change_token=file_change_token(audio_path))
                    request.inputs["audio_dir"] = str(record.task_dir)
                    request.inputs["ref_audio_path"] = str(audio_path.resolve())
                items_path = record.task_dir / "items.json"
                _atomic_json_write(items_path, frozen_inventory)
                request.inputs["items_path"] = str(items_path)
                request.inputs["items_sha256"] = hashlib.sha256(items_path.read_bytes()).hexdigest()
            if frozen_list is not None:
                list_path = record.task_dir / "submitted.list"
                with list_path.open("xb") as handle:
                    handle.write(frozen_list)
                    handle.flush()
                    os.fsync(handle.fileno())
                request.inputs["list_path"] = str(list_path)
            payload = request.to_dict(task_id)
            payload["retry_of"] = retry_of
            _atomic_json_write(record.request_path, payload)
            if request.kind == TaskKind.INFERENCE:
                record.result_data = inference_checkpoint(payload)
                _atomic_json_write(record.task_dir / "inference_checkpoint.json", record.result_data)
            _atomic_json_write(record.state_path, record.to_dict())
            for name in ("task.log", "events.jsonl", "stdout.log", "stderr.log"):
                (record.task_dir / name).touch(exist_ok=False)
            self._records[task_id] = record
            self._save_catalog()
        except (OSError, TypeError, ValueError) as exc:
            self._records.pop(task_id, None)
            self._release_training(task_id)
            if created_task_dir:
                # The state.json may already exist even though the catalog write
                # failed. Leaving it behind makes discovery later report a task
                # that was never accepted; remove only what this call created.
                self._remove_unregistered_task_dir(record.task_dir)
            raise TaskManagerError(f"无法保存任务，未启动后台：{exc}") from exc
        if reference_capture is not None:
            self._reference_pending.add(task_id)
            QThreadPool.globalInstance().start(_PrepareReferences(
                self._reference_snapshots, request.to_dict(task_id), reference_capture,
                task_id, self._references_ready))
        self._queue.append(task_id)
        self.record_changed.emit(task_id)
        self._pump_timer.start(0)
        return task_id

    def _claim_training(self, record):
        # Same task-exclusive lease used by manual weight selection. Held
        # through Job0, never the speaker's shared model index during loading.
        lease = file_lease(record.task_dir, lock_name=".weight-selection.lock")
        self._training_leases[record.task_id] = lease.__enter__()

    def _release_training(self, task_id):
        lease = self._training_leases.pop(task_id, None)
        if lease is not None:
            lease.__exit__(None, None, None)

    def can_reverify(self, task_id: str) -> bool:
        record = self.get(task_id)
        if (not record or record.request.kind not in _TRAINING or record.pid is not None
                or task_id in self._copying_weights or task_id in self._training_leases
                or task_id in self._state_write_retries
                or not record.request.inputs.get("local_gsv_source")
                or self._legacy_state_read_only(record)):
            return False
        # A cancelled training run is never eligible. An interruption of an
        # explicit verification-only attempt can be retried without training.
        failed_final = record.status == TaskStatus.FAILED and record.stage == "verify_weights"
        previous_check = (record.result_data.get("verification_only") is True and
                          record.status in (TaskStatus.INTERRUPTED, TaskStatus.FAILED, TaskStatus.CANCELLED))
        return bool((failed_final or previous_check) and (record.task_dir / "weight_validation.json").is_file())

    def reverify(self, task_id: str) -> str:
        """Queue just the original final gate. No new request, model directory or training."""
        record = self._terminal_record(task_id)
        if self._shutting_down or self._component_operation:
            raise TaskManagerError("正在退出或更新组件，暂不能复核权重。")
        if not self.can_reverify(task_id):
            raise TaskManagerError("仅支持训练已结束、末轮复核未通过且未在另存的任务。")
        request = record.request
        with project_write_scope(request.project_path):
            self._speaker_dir(request)
            expected = speaker_path(request.project_path, request.speaker_id, "tasks") / task_id
            if record.task_dir.resolve() != expected.resolve():
                raise TaskManagerError("复核目录与原任务不一致。")
            self._claim_training(record)
            try:
                saved = read_json(record.state_path)
                if (saved.get("task_id") != task_id or saved.get("status") != str(record.status)
                        or saved.get("updated_at") != record.updated_at or saved.get("pid") is not None
                        or saved.get("stage") != record.stage or saved.get("request") != request.to_dict(task_id)
                        or read_json(record.request_path) != dict(request.to_dict(task_id), retry_of=record.retry_of)):
                    raise TaskManagerError("原训练任务已变化，请重新读取任务记录。")
                if record.result_data.get("reconcile_pending"):
                    self._reconcile_model_records(record)
                    if record.result_data.get("reconcile_pending"):
                        raise TaskManagerError(record.error)
                queued = replace(record, status=TaskStatus.QUEUED, message="等待复核原任务权重，不重新训练",
                                 updated_at=_now(), progress=None, error="", outputs=[],
                                 result_data={"verification_only": True})
                _atomic_json_write(queued.state_path, queued.to_dict())
            except BaseException:
                self._release_training(task_id)
                raise
        self._records[task_id] = queued
        self._resume_cache.pop(task_id, None)
        self._queue.append(task_id)
        self.record_changed.emit(task_id)
        self._pump_timer.start(0)
        return task_id

    def retry(self, task_id: str, *, dataset_id: str = "") -> str:
        record = self._terminal_record(task_id)
        self._require_retryable(record)
        request = replace(record.request, resume_from=None, dataset_id=record.request.dataset_id or dataset_id)
        return self.submit(request, retry_of=task_id)

    @staticmethod
    def _require_retryable(record):
        if record.request.parameters.get("production_candidate_batch"):
            raise TaskManagerError("请从语音制作页重新生成一批候选。")

    def inference_success_items(self, task_id: str) -> list[dict[str, Any]]:
        """Playable verified items also survive pause, cancellation and restart."""
        record = self._records.get(task_id)
        if not record or record.request.kind != TaskKind.INFERENCE or not record.result_data.get("items"):
            return []
        from voicepack_backend.inference import validate_inference_items
        try:
            checked = validate_inference_items(record.request.to_dict(task_id), record.result_data)
            return [copy.deepcopy(item) for item in checked["items"] if item["status"] == "succeeded" and item["validated"]]
        except (OSError, ValueError, KeyError, TypeError):
            return []

    def retry_failed_inference(self, task_id: str, *, include_pending: bool = True) -> str:
        """UI alias; the original immutable request supplies model and ownership."""
        record = self._terminal_record(task_id)
        if record.request.kind != TaskKind.INFERENCE:
            raise TaskManagerError("此任务不是音频合成任务。")
        return self.retry_failed(task_id, include_pending=include_pending)

    def retry_failed(self, task_id: str, parameters: dict[str, Any] | None = None, *, include_pending: bool = True) -> str:
        record = self._terminal_record(task_id)
        self._require_retryable(record)
        if record.request.kind == TaskKind.INFERENCE:
            if parameters:
                raise TaskManagerError("合成失败项重试使用原任务冻结参数；修改参数请新建任务。")
            from voicepack_backend.inference import retry_failed_inference
            try:
                payload = retry_failed_inference(record.request.to_dict(record.task_id), record.result_data, include_pending=include_pending)
                return self.submit(TaskRequest.from_dict(payload), retry_of=task_id)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise TaskManagerError(f"无法重试合成失败条目：{exc}") from exc
        if record.request.kind != TaskKind.ASR:
            raise TaskManagerError("只有ASR任务支持失败项重试。")
        if (record.request.inputs.get("asr_runtime") or record.request.inputs.get("local_gsv_source")) and parameters and (
                set(parameters) - {"language"}):
            raise TaskManagerError("重试沿用已选 ASR 运行环境、设备和模型。请在识别界面修改设置后新建任务。")
        try:
            from voicepack_backend.asr import asr_purpose
            if asr_purpose(record.request.to_dict()) == "reference_text":
                source = json.loads(Path(record.request.inputs["items_path"]).read_text(encoding="utf-8"))
                if record.status == TaskStatus.SUCCEEDED:
                    raise TaskManagerError("参考文本已成功识别，重新识别请从编辑页提交。")
                values = copy.deepcopy(record.request.parameters)
                if parameters:
                    allowed = {"engine", "model_size", "language", "device", "compute_type", "gpu_index",
                               "model_path", "vad_path", "punc_path"}
                    if set(parameters) - allowed:
                        raise TaskManagerError("参考识别重试只能修改ASR设置。")
                    values.update(copy.deepcopy(parameters))
                return self.submit(replace(record.request, parameters=values, resume_from=None),
                                   retry_of=task_id, inventory=source)
            from voicepack_backend.annotations import AnnotationStore
            store = AnnotationStore(record.request.project_path, record.request.speaker_id, record.request.project_id)
            metadata_path = Path(record.result_data.get("metadata_path") or store.root / task_id / "metadata.json")
            if not metadata_path.resolve().is_relative_to(store.root):
                raise TaskManagerError("ASR结果目录不属于目标说话人。")
            metadata = json.loads(metadata_path.read_text(encoding="utf-8")) if metadata_path.is_file() else {}
            if metadata and (metadata.get("project_id") != record.request.project_id or metadata.get("speaker_id") != record.request.speaker_id):
                raise TaskManagerError("ASR结果归属不一致。")
            source = json.loads(Path(record.request.inputs["items_path"]).read_text(encoding="utf-8"))
            statuses = {item["item_id"]: item.get("status", "pending") for item in metadata.get("items", [])}
            items = [item for item in source["items"] if not item.get("skip_reason")
                     and statuses.get(item["item_id"], "pending") in {"failed", "pending"}]
            if not items:
                raise TaskManagerError("没有失败或未处理的音频可重试。")
            values = copy.deepcopy(record.request.parameters)
            if parameters:
                allowed = {"engine", "model_size", "language", "device", "compute_type", "gpu_index",
                           "model_path", "funasr_path", "vad_path", "punc_path", "profiles"}
                if set(parameters) - allowed:
                    raise TaskManagerError("失败项重试只能修改ASR引擎、模型、语种或设备设置。")
                values.update(copy.deepcopy(parameters))
            parent = metadata.get("revision") or metadata.get("task_id") or ""
            active = store.current_revision()
            if active:
                current = store.read_revision(active)
                original = {item["item_id"]: item.get("sha256") for item in source["items"]}
                identities = {row["item_id"]: row.get("sha256") for row in current["rows"]}
                if original == identities and all(row["speaker_label"] == record.request.speaker_id for row in current["rows"]):
                    parent = active
                    # An explicitly adopted/corrected descendant remains the
                    # base; an unrelated new list keeps the original stale guard.
                    for key in ("input_revision", "source_list_path", "annotation_revision"):
                        values.pop(key, None)
            values["retry_source_manifest"] = str(metadata_path) if metadata_path.is_file() else ""
            values["parent_revision"] = parent
            return self.submit(replace(record.request, parameters=values, resume_from=None),
                               retry_of=task_id, inventory=dict(source, items=items))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise TaskManagerError(f"失败项重试未提交：{exc}") from exc

    def resume(self, task_id: str, parameters: dict[str, Any] | None = None) -> str:
        record = self._terminal_record(task_id)
        if record.request.kind not in {TaskKind.SOVITS_TRAIN, TaskKind.GPT_TRAIN}:
            raise TaskManagerError("只有训练任务支持从检查点恢复；格式化任务请重试。")
        values = copy.deepcopy(record.request.parameters)
        if parameters:
            key = "sovits_epochs" if record.request.kind == TaskKind.SOVITS_TRAIN else "gpt_epochs"
            if set(parameters) - {key}:
                raise TaskManagerError("续训只允许修改当前训练类型的总轮数。")
            value = parameters.get(key)
            if type(value) is not int or value < 1:
                raise TaskManagerError("续训总轮数须为正整数。")
            values[key] = value
        return self.submit(replace(record.request, resume_from=record.task_dir, parameters=values), retry_of=task_id)

    def can_resume(self, task_id: str) -> bool:
        """A checkpoint candidate exists; the worker still verifies its identity."""
        record = self._records.get(task_id)
        if record is None or record.status in ACTIVE_STATUSES or record.request.kind not in {
            TaskKind.SOVITS_TRAIN, TaskKind.GPT_TRAIN,
        }:
            return False
        cached = self._resume_cache.get(task_id)
        if cached and cached[0] == record.updated_at:
            return cached[1]
        try:
            self._speaker_dir(record.request)
            training_dir = speaker_path(record.request.project_path, record.request.speaker_id, "training")
            model_dir = training_directory(training_dir / record.request.gsv_version, task_id)
            run_path = model_dir / "run.json"
            if run_path.is_file():
                data = json.loads(run_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    record.result_data.update({key: data[key] for key in (
                        "model_dir", "checkpoints", "exports", "resumable", "dataset_id", "dataset_dir",
                    ) if key in data})
            checkpoint_dir = model_dir / "checkpoints"
            if record.request.kind == TaskKind.GPT_TRAIN:
                candidates = list((checkpoint_dir / "ckpt").glob("*.ckpt"))
            else:
                candidates = list(checkpoint_dir.glob("G_*.pth"))
                if record.request.gsv_version != "v4" and not any(
                    path.is_file() and path.stat().st_size > 0 for path in checkpoint_dir.glob("D_*.pth")
                ):
                    candidates = []
            result = any(path.is_file() and path.stat().st_size > 0 for path in candidates)
            record.result_data["resumable"] = result
            if result:
                record.result_data["model_dir"] = str(model_dir)
                record.result_data["checkpoints"] = [str(path) for path in candidates]
        except (OSError, ValueError, TypeError):
            result = False
        self._resume_cache[task_id] = (record.updated_at, result)
        return result

    def cancel(self, task_id: str) -> bool:
        record = self._records.get(task_id)
        if record is None or record.status not in ACTIVE_STATUSES:
            return False
        if record.status == TaskStatus.QUEUED:
            record.status, record.message = TaskStatus.CANCELLED, "排队任务已取消"
            self._queue = deque(item for item in self._queue if item != task_id)
            self._recover_inference_checkpoint(record, outcome="cancelled")
            self._persist_safe(record)
            self._release_training(task_id)
            self.record_changed.emit(task_id)
            self._pump_timer.start(0)
            self._emit_idle_if_needed()
            return True
        if record.status == TaskStatus.CANCELLING:
            return True
        record.status, record.message = TaskStatus.CANCELLING, "正在停止任务和子进程"
        self._persist_safe(record)
        self.record_changed.emit(task_id)
        if self._resident_active:
            self._resident.cancel()
        elif self._asr_cancel is not None:
            self._asr_cancel.set()
        elif self._process is not None and self._process.state() == QProcess.ProcessState.Running:
            self._process.write(b'{"command":"cancel"}\n')
        self._cancel_timer.start(self.cancel_grace_ms)
        return True

    def shutdown(self) -> None:
        from voicepack_backend.asr_session import release_idle
        self._shutting_down = True
        for record in list(self._records.values()):
            if record.status in ACTIVE_STATUSES:
                self.cancel(record.task_id)
        self._resident.pending_warm = None
        self._resident.stop("软件退出，释放推理会话")
        release_idle()
        self._emit_idle_if_needed()

    def shutdown_complete(self) -> bool:
        return (self._shutting_down and self._active_id is None
                and not self.has_active() and not self._resident.live)

    def read_log(self, task_id: str, max_bytes: int = 200_000) -> str:
        record = self._records.get(task_id)
        if record is None:
            return ""
        handle = self._streams.get("task") if task_id == self._active_id else None
        try:
            if handle is not None:
                handle.flush()
            with record.log_path.open("rb") as source:
                source.seek(max(0, source.seek(0, 2) - max_bytes))
                return source.read().decode("utf-8", errors="replace")
        except OSError as exc:
            return f"读取日志失败：{exc}"

    @staticmethod
    def _signature(request: TaskRequest) -> str:
        data = request.to_dict()
        data.pop("relocation", None)
        data["inputs"] = dict(data["inputs"])
        if request.kind == TaskKind.ASR:
            for key in ("items_path", "items_sha256", "inventory_path"):
                data["inputs"].pop(key, None)
        elif request.kind == TaskKind.INFERENCE:
            data["inputs"].pop("ref_audio_sha256", None)
            data["inputs"]["ref_audio_path"] = data["inputs"].get("source_ref_audio_path") or data["inputs"].get("ref_audio_path", "")
            data["inputs"].pop("source_ref_audio_path", None)
            data["parameters"] = copy.deepcopy(data["parameters"])
            if data["parameters"].get("requested_seed") == -1:
                data["parameters"]["seed"] = -1
                data["parameters"].pop("requested_seed", None)
            data["parameters"]["aux_ref_audio_paths"] = data["inputs"].get("source_aux_ref_audio_paths", data["parameters"].get("aux_ref_audio_paths", []))
            data["inputs"].pop("source_aux_ref_audio_paths", None)
            data["inputs"].pop("aux_ref_audio_hashes", None)
        elif data["inputs"].get("source_list_path"):
            data["inputs"]["list_path"] = data["inputs"]["source_list_path"]
        return json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False)

    @staticmethod
    def _speaker_dir(request: TaskRequest) -> Path:
        try:
            # Descriptors may be saved by editors with a UTF-8 BOM; the project
            # store already accepts utf-8-sig and these reads must agree.
            config = json.loads((project_descriptor_path(request.project_path)).read_text(encoding="utf-8-sig"))
            if (request.kind in _TRAINING and request.inputs.get("local_gsv_source")
                    and config.get("project_id") != request.project_id):
                raise ValueError("项目身份已变化")
            speaker = next(item for item in config["speakers"] if item["id"] == request.speaker_id)
            dataset_dir = (request.project_path / speaker["dataset_path"]).resolve()
            model_dir = (request.project_path / speaker["models_path"]).resolve()
            root = request.project_path.resolve()
            if (not dataset_dir.is_relative_to(root) or not model_dir.is_relative_to(root)
                    or (project_layout(root) == 1 and dataset_dir.parent != model_dir.parent) or not dataset_dir.is_dir() or not model_dir.is_dir()):
                raise ValueError("说话人目录无效")
            return dataset_dir.parent
        except (OSError, ValueError, KeyError, TypeError, StopIteration) as exc:
            raise TaskManagerError(f"无法确定任务的项目及说话人归属：{exc}") from exc

    def _terminal_record(self, task_id: str) -> TaskRecord:
        record = self._records.get(task_id)
        if record is None or record.status in ACTIVE_STATUSES:
            raise TaskManagerError("请选择已结束的任务。")
        return record

    def _load_catalog(self) -> None:
        path = self.catalog_path
        if not path.exists() and self._legacy_catalog_dir is not None:
            legacy = self._legacy_catalog_dir / "catalog.json"
            if legacy.is_file():
                path = legacy
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("schema_version") != 1 or not isinstance(data.get("tasks"), list):
                raise ValueError("目录索引格式不受支持")
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            raise TaskManagerError(f"无法读取任务目录索引；原文件未修改：{exc}") from exc
        for entry in data["tasks"]:
            try:
                self._load_record(Path(entry["state_path"]))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self.catalog_errors.append(f"任务记录无法读取：{exc}")

    def _load_record(self, path: Path) -> None:
        document = json.loads(path.read_text(encoding="utf-8"))
        from voicepack_backend.project_access import project_root_for
        from voicepack_backend.project_relocation import task_record_view
        project = project_root_for(path)
        if project is not None:
            document = task_record_view(project, document)
        record = TaskRecord.from_dict(document)
        if record.task_id in self._records:
            previous = self._records[record.task_id]
            if _resolved_key(previous.state_path) != _resolved_key(path):
                raise TaskManagerError("同一任务 ID 出现在不同项目副本；未合并或替换已载入记录："
                    + str(previous.state_path) + " / " + str(path))
            return
        if _resolved_key(record.task_dir) != _resolved_key(path.parent):
            raise TaskManagerError("任务目录与索引不一致")
        # A second client discovering a live run must not interrupt or revoke it.
        reconcile = (not self._legacy_state_read_only(record)
                     and (record.status in ACTIVE_STATUSES or record.result_data.get("reconcile_pending")
                          or self._reconciliation_pending(record)))
        if record.request.kind in _TRAINING and reconcile:
            with project_write_scope(record.request.project_path), file_lease(
                    record.task_dir, lock_name=".weight-selection.lock"):
                if read_json(path).get("updated_at") != record.updated_at:
                    raise TaskManagerError("任务在读取期间发生变化，请重新打开任务记录。")
                self._accept_loaded_record(record, path, reconcile)
            return
        self._accept_loaded_record(record, path, reconcile)

    def _accept_loaded_record(self, record, path, reconcile):
        self._records[record.task_id] = record
        if record.status in ACTIVE_STATUSES:
            record.status, record.message = TaskStatus.INTERRUPTED, "上次应用退出时任务尚未结束；未自动重启"
            record.pid = None
            if self._legacy_state_read_only(record):
                record.message += "；旧应用数据目录仅供读取"
                self.catalog_errors.append("旧应用目录任务只读，未回写原记录：" + str(path))
                return
        if reconcile:
            # A previous load may have been unable to revoke an interrupted run
            # (locked index/run.json, read-only share, crash mid-reconcile). Keep
            # retrying on discovery/load until the stale records are gone.
            self._reconcile_interrupted_record(record)
            self._persist_safe(record)

    def _reconcile_interrupted_record(self, record: TaskRecord) -> None:
        record.result_data["reconcile_pending"] = True
        self._recover_inference_checkpoint(record, outcome="interrupted")
        self._reconcile_model_records(record)
        self._reconcile_asr_record(record)
        record.result_data["reconcile_pending"] = self._reconciliation_pending(record)

    def _reconciliation_pending(self, record: TaskRecord) -> bool:
        """True while evidence of an unreconciled interrupted run remains."""
        if record.status not in {TaskStatus.INTERRUPTED, TaskStatus.FAILED, TaskStatus.CANCELLED}:
            return False
        kind = record.request.kind
        try:
            if kind == TaskKind.INFERENCE:
                checkpoint = record.task_dir / "inference_checkpoint.json"
                if checkpoint.is_file():
                    data = json.loads(checkpoint.read_text(encoding="utf-8"))
                    if data.get("items") and data.get("outcome") in ("pending", "running"):
                        return True
                return record.result_data.get("registered") is True
            if kind in {TaskKind.SOVITS_TRAIN, TaskKind.GPT_TRAIN}:
                index_path = speaker_path(record.request.project_path, record.request.speaker_id, "models") / "index.json"
                if index_path.is_file():
                    index = json.loads(index_path.read_text(encoding="utf-8"))
                    if any(isinstance(row, dict) and row.get("task_id") == record.task_id
                           for row in index.get("records") or []):
                        return True
                training_dir = speaker_path(record.request.project_path, record.request.speaker_id, "training")
                run_path = training_directory(training_dir / record.request.gsv_version, record.task_id) / "run.json"
                if run_path.is_file():
                    run = json.loads(run_path.read_text(encoding="utf-8"))
                    if run.get("task_id") == record.task_id and run.get("registered") is not False:
                        return True
                return False
            if kind == TaskKind.ASR:
                from voicepack_backend.asr import asr_purpose, reference_asr_dir
                if asr_purpose(record.request.to_dict()) == "reference_text":
                    path = reference_asr_dir(record.request.to_dict(record.task_id)) / "metadata.json"
                else:
                    from voicepack_backend.annotations import AnnotationStore
                    store = AnnotationStore(record.request.project_path, record.request.speaker_id,
                                            record.request.project_id)
                    path = store.root / record.task_id / "metadata.json"
                if path.is_file():
                    metadata = json.loads(path.read_text(encoding="utf-8"))
                    return metadata.get("validated") is not False
                return False
        except (OSError, ValueError, KeyError, TypeError):
            # Unreadable evidence is not proof of a clean finish; keep pending.
            return True
        return False

    def _discover_project(self, root: Path) -> None:
        # Discover once per opened project, not on every streamed UI notification.
        config = json.loads((project_descriptor_path(root)).read_text(encoding="utf-8-sig"))
        paths = (path for speaker in config["speakers"] for path in speaker_path(root, speaker["id"], "tasks").glob("*/state.json"))
        for path in paths:
            try:
                self._load_record(path)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                message = f"任务记录无法读取：{path}：{exc}"
                if message not in self.catalog_errors:
                    self.catalog_errors.append(message)

    @staticmethod
    def _remove_unregistered_task_dir(task_dir: Path) -> None:
        """Best-effort cleanup of a task directory this submit call created.

        Windows virus scanners and indexers may briefly hold the just-written
        JSON/log files; retry a few times and then leave the directory in place
        rather than masking the original save failure.
        """
        for attempt in range(5):
            try:
                shutil.rmtree(task_dir)
                return
            except FileNotFoundError:
                return
            except OSError:
                if attempt == 4:
                    return
                time.sleep(0.1 * (attempt + 1))

    def _save_catalog(self) -> None:
        if self._default_catalog:
            from voicepack_backend.application_paths import get_app_paths
            get_app_paths().ensure_directory(self.catalog_dir)
        else:
            # 锁文件必须在目录里才能打开；原先是 `_atomic_json_write` 顺手建父目录，
            # 上锁后这一步得自己做（非默认 catalog 首次写入时目录可能还不存在）。
            self.catalog_dir.mkdir(parents=True, exist_ok=True)
        from voicepack_backend.project_access import file_lease
        # catalog 也是整表写回（`tasks` 来自本进程的 _records），所以与最近项目索引同口径
        # 上跨进程独占租约（B3-2）：单实例门已挡住两个 GUI 进程，这里再挡住非 GUI 写入者
        # （剖析/验证脚本、按老路直接起模块的进程）。拿不到就报错，不静默覆盖别人的表。
        with file_lease(self.catalog_dir, lock_name=".vocalis-task-catalog.lock"):
            _atomic_json_write(self.catalog_path, {
                "schema_version": 1,
                "tasks": [{"task_id": record.task_id, "state_path": str(record.state_path)}
                          for record in self._records.values()],
            })

    def _legacy_state_read_only(self, record: TaskRecord) -> bool:
        return (self._legacy_catalog_dir is not None
                and record.state_path.resolve().is_relative_to(self._legacy_catalog_dir.resolve()))

    def rebind_project_location(self, old_path: Path, new_path: Path, project_id: str) -> None:
        """Explicit user-selected location; no task merging or history rewrite."""
        from voicepack_backend.project_relocation import task_record_view
        old_path, new_path = Path(old_path).resolve(), Path(new_path).resolve()
        if self.has_active(old_path) or self.has_active(new_path):
            raise TaskManagerError("项目仍有活动任务，不能重新绑定目录")
        config = json.loads((project_descriptor_path(new_path)).read_text(encoding="utf-8-sig"))
        from voicepack_backend.project_paths import project_identity
        if project_identity(new_path, config) != project_id:
            raise TaskManagerError("新位置项目身份不匹配")
        replacement = dict(self._records)
        for key, record in list(replacement.items()):
            if record.request.project_path.resolve() == old_path:
                if record.request.project_id != project_id:
                    raise TaskManagerError("原任务目录存在项目身份冲突")
                del replacement[key]
        for speaker in config["speakers"]:
            for path in speaker_path(new_path, speaker["id"], "tasks").glob("*/state.json"):
                data = task_record_view(new_path, json.loads(path.read_text(encoding="utf-8")))
                record = TaskRecord.from_dict(data)
                if record.status in ACTIVE_STATUSES or record.task_dir.resolve() != path.parent.resolve():
                    raise TaskManagerError("目标任务仍活动或目录不匹配")
                existing = replacement.get(record.task_id)
                if existing and existing.state_path.resolve() != path.resolve():
                    raise TaskManagerError("另一个已打开副本占用相同任务 ID；未合并")
                replacement[record.task_id] = record
        previous = self._records
        self._records = replacement
        try:
            self._save_catalog()
        except Exception:
            self._records = previous
            raise
        self._discovered_projects.discard(os.path.normcase(str(old_path)))
        self._discovered_projects.add(os.path.normcase(str(new_path)))

    @staticmethod
    def _state_replace_denied(error: BaseException, record: TaskRecord) -> bool:
        # A Windows reader may share READ/WRITE but not DELETE. Retrying only
        # this atomic state replacement keeps disk-full/open/path failures fatal.
        target = getattr(error, "filename2", None)
        return (getattr(error, "winerror", None) in {5, 32, 33} and target is not None
                and os.path.normcase(os.path.abspath(str(target))) ==
                os.path.normcase(os.path.abspath(str(record.state_path))))

    def _state_write_diagnostic(self, record: TaskRecord, error: BaseException,
                                attempt: int, action: str) -> None:
        try:
            with (record.task_dir / "state_persistence.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(dict(time=_now(), task_id=record.task_id,
                    attempt=attempt, max_attempts=5, action=action,
                    winerror=getattr(error, "winerror", None), error=str(error),
                    target=str(record.state_path), status=record.status.value), ensure_ascii=False) + "\n")
        except OSError:
            # Diagnostics cannot turn an unavailable destination into success.
            pass

    def _persist_safe(self, record: TaskRecord) -> bool:
        if self._legacy_state_read_only(record):
            self._needs_save.discard(record.task_id)
            self._state_write_retries.pop(record.task_id, None)
            return False
        retry = self._state_write_retries.get(record.task_id)
        if retry and (retry.get("exhausted") or time.monotonic() < retry["next_at"]):
            return False
        record.updated_at = _now()
        try:
            _atomic_json_write(record.state_path, record.to_dict())
            self._needs_save.discard(record.task_id)
            self._state_write_retries.pop(record.task_id, None)
            if not any(not item.get("exhausted") for item in self._state_write_retries.values()):
                self._save_timer.setInterval(1000)
            return True
        except (OSError, ValueError, TypeError) as exc:
            if self._state_replace_denied(exc, record):
                attempt = (retry or {}).get("attempts", 0) + 1
                deferred = attempt < 5
                self._state_write_retries[record.task_id] = dict(attempts=attempt,
                    next_at=time.monotonic() + 0.1, exhausted=not deferred)
                self._state_write_diagnostic(record, exc, attempt,
                    "deferred_state_replace" if deferred else "state_replace_exhausted")
                if deferred:
                    self._needs_save.add(record.task_id)
                    if self._save_timer.interval() != 100:
                        self._save_timer.setInterval(100)
                    if not self._save_timer.isActive():
                        self._save_timer.start()
                    return False
                self._needs_save.discard(record.task_id)
            record.error = f"保存任务状态失败：{exc}"
            if (record.request.kind in _TRAINING and record.status == TaskStatus.SUCCEEDED
                    and record.result_data.get("registered") and record.result_data.get("gsv_weight_copies")):
                # The verified task and project index were already durably committed.
                record.message = "项目权重已登记，但本地 GSV 另存回执未能保存"
                self._needs_save.discard(record.task_id)
                return False
            if record.status in {TaskStatus.SUCCEEDED, TaskStatus.PARTIAL}:
                record.status, record.message = TaskStatus.FAILED, "产物生成，但任务状态未能保存"
            if record.task_id == self._active_id:
                self._error_seen = True
                self._force_cancel(record.task_id)
            return False

    def _mark_changed(self, record: TaskRecord) -> None:
        record.updated_at = _now()
        self._changed.add(record.task_id)
        self._needs_save.add(record.task_id)
        if not self._notify_timer.isActive():
            self._notify_timer.start()
        if not self._save_timer.isActive():
            self._save_timer.start()

    def _flush_notifications(self) -> None:
        changed, self._changed = self._changed, set()
        for task_id in changed:
            self.record_changed.emit(task_id)
        if not self._changed:
            self._notify_timer.stop()

    def _flush_states(self) -> None:
        for task_id in tuple(self._needs_save):
            if task_id == self._active_id and self._finished is not None:
                # Completion retries must persist the terminal payload, not
                # the temporary active status shown while that write waits.
                continue
            self._persist_safe(self._records[task_id])
        for stream in self._streams.values():
            try:
                stream.flush()
            except OSError as exc:
                self._storage_failure(exc)
        if not self._needs_save:
            self._save_timer.stop()

    def _pump(self) -> None:
        if self._active_id is not None or self._shutting_down or self._component_operation:
            return
        while self._queue:
            task_id = self._queue.popleft()
            record = self._records[task_id]
            if record.status != TaskStatus.QUEUED:
                continue
            if task_id in self._reference_pending:
                self._queue.appendleft(task_id)
                return
            if self._resident.live and record.request.kind != TaskKind.INFERENCE:
                self._queue.appendleft(task_id)
                self._resident.stop("其他模型任务需要GPU，先释放推理会话")
                return
            self._launch(record)
            return
        if not self._resident.busy and not self._shutting_down:
            self._resident.warm_if_idle()
        self._emit_idle_if_needed()

    def _launch(self, record: TaskRecord) -> None:
        from voicepack_ui.inference_session import one_shot_only
        asr_source = None
        if (not self._runtime_injected and record.request.kind == TaskKind.ASR
                and record.request.parameters.get("engine") in ("faster_whisper", "funasr", "qwen_asr")):
            asr_source = record.request.inputs.get("local_gsv_source") or record.request.inputs.get("asr_runtime")
        if not asr_source:
            from voicepack_backend.asr_session import release_idle
            release_idle()
        if (record.request.kind == TaskKind.INFERENCE and self._resident_enabled()
                and not one_shot_only(record.request.to_dict(record.task_id))):
            try:
                if not self._resident.can_execute(record.request.to_dict(record.task_id)):
                    self._queue.appendleft(record.task_id)
                    return
                self._active_id = record.task_id
                self._resident_active = True
                self._finished = None
                self._result_seen = self._error_seen = False
                self._streams = {
                    "stdout": (record.task_dir / "stdout.log").open("ab"),
                    "stderr": (record.task_dir / "stderr.log").open("ab"),
                    "task": record.log_path.open("a", encoding="utf-8"),
                    "events": record.event_log_path.open("a", encoding="utf-8"),
                }
                record.status, record.message = TaskStatus.PREFLIGHTING, "正在准备常驻推理请求"
                self._persist_safe(record)
                self.record_changed.emit(record.task_id)
                self._resident.execute(record)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self._active_id = record.task_id
                self._resident_active = True
                record.error, self._error_seen = str(exc), True
                self._resident_done(record.task_id, 1)
            return
        self._active_id = record.task_id
        self._finished = None
        self._result_seen = self._error_seen = False
        self._stdout_buffer = ""
        self._stdout_decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._stderr_decoder = codecs.getincrementaldecoder("utf-8")("replace")
        record.status, record.message = TaskStatus.PREFLIGHTING, "正在启动任务并检查环境"
        self._persist_safe(record)
        self.record_changed.emit(record.task_id)
        try:
            from voicepack_backend.bundles import request_bundle
            bundle = request_bundle(record.request.to_dict())
            execution_root = bundle.source_root
            python = bundle.runtime_python if bundle.asr_runtime is not None else self.runtime_python or bundle.runtime_python
            if not python.is_file() or not self.worker_path.is_file():
                raise TaskManagerError("后台 Python 或任务适配脚本不存在。")
            scratch = record.task_dir / "scratch"
            scratch.mkdir(exist_ok=True)
            self._streams = {
                "stdout": (record.task_dir / "stdout.log").open("ab"),
                "stderr": (record.task_dir / "stderr.log").open("ab"),
                "task": record.log_path.open("a", encoding="utf-8"),
                "events": record.event_log_path.open("a", encoding="utf-8"),
            }
            if asr_source:
                self._start_asr_task(record, asr_source)
                return
            self._job = WindowsJob()
            process = QProcess(self)
            self._process = process
            process.setProgram(str(python))
            mode = "utf8=0" if bundle.local_source is not None else "utf8"
            arguments = ["-I", "-B", "-X", mode, "-u", str(self.worker_path.resolve()), "--request", str(record.request_path)]
            if record.request.kind in _TRAINING and record.result_data.get("verification_only"):
                arguments.append("--reverify")
            process.setArguments(arguments)
            process.setWorkingDirectory(str(scratch))
            from voicepack_backend.application_paths import get_app_paths
            environment = QProcessEnvironment()
            for key, value in get_app_paths().child_environment().items():
                environment.insert(key, value)
            if record.request.kind != TaskKind.ASR:
                environment.insert("VOICEWT_INHERITED_CUDA_MASK", environment.value("CUDA_VISIBLE_DEVICES"))
                environment.remove("CUDA_VISIBLE_DEVICES")
                environment.remove("_CUDA_VISIBLE_DEVICES")
            environment.insert("PYTHONIOENCODING", "utf-8")
            environment.insert("PYTHONUNBUFFERED", "1")
            environment.insert("TEMP", str(scratch))
            environment.insert("TMP", str(scratch))
            for key, folder in (("NUMBA_CACHE_DIR", "numba"), ("MPLCONFIGDIR", "matplotlib"),
                                ("TORCH_EXTENSIONS_DIR", "torch_extensions")):
                environment.insert(key, str(record.task_dir / "cache" / folder))
            if execution_root.is_dir():
                from voicepack_backend.portable_runtime import runtime_path
                environment.insert("PATH", runtime_path(execution_root, environment.value("PATH"),
                                                        local_source=bundle.local_source,
                                                        standalone=bundle.asr_runtime is not None))
            process.setProcessEnvironment(environment)
            process.started.connect(self._on_started)
            process.readyReadStandardOutput.connect(self._on_stdout)
            process.readyReadStandardError.connect(self._on_stderr)
            process.finished.connect(self._on_finished)
            process.errorOccurred.connect(self._on_process_error)
            process.start()
        except (OSError, ValueError) as exc:
            record.error = str(exc)
            self._error_seen = True
            self._finished = (1, QProcess.ExitStatus.CrashExit)
            self._check_finished()

    def _start_asr_task(self, record, source):
        from voicepack_backend.asr_session import run_task

        cancel = threading.Event()
        self._asr_cancel = cancel
        task_id = record.task_id

        def send(kind, payload):
            self._asr_worker_message.emit(task_id, kind, payload)

        def run():
            try:
                code = run_task(source, record.request.parameters, record.request_path,
                                cancelled=cancel.is_set, event=lambda entry: send("event", entry),
                                started=lambda pid: send("started", pid))
            except Exception as exc:
                send("error", str(exc))
                code = 1
            send("finished", code)

        QThreadPool.globalInstance().start(run)

    def _receive_asr_worker_message(self, task_id, kind, payload):
        if task_id != self._active_id or self._asr_cancel is None:
            return
        record = self._records[task_id]
        if kind == "started":
            record.pid = payload
            self._persist_safe(record)
            self.record_changed.emit(task_id)
        elif kind == "event":
            line = json.dumps(payload, ensure_ascii=False)
            try:
                self._streams["stdout"].write((line + "\n").encode("utf-8"))
                if payload.get("data", {}).get("stream") == "stderr":
                    self._streams["stderr"].write((str(payload.get("message", "")) + "\n").encode("utf-8"))
            except OSError as exc:
                self._storage_failure(exc)
            self._handle_line(line)
        elif kind == "error":
            self._emit_event(TaskEvent(EventKind.ERROR, task_id, payload))
        elif kind == "finished":
            self._asr_cancel = None
            self._finished = (payload, QProcess.ExitStatus.NormalExit)
            self._finished_at = time.monotonic()
            self._check_finished()

    def _on_started(self) -> None:
        record = self._records[self._active_id]
        try:
            record.pid = int(self._process.processId())
            self._job.assign(record.pid)
            self._persist_safe(record)
            if record.error or record.status == TaskStatus.CANCELLING:
                self._force_cancel(record.task_id)
                return
            self._process.write(b'{"command":"start"}\n')
        except OSError as exc:
            record.error, self._error_seen = str(exc), True
            self._process.kill()
        self.record_changed.emit(record.task_id)

    def _on_stdout(self) -> None:
        if self._process is None:
            return
        raw = bytes(self._process.readAllStandardOutput())
        if raw:
            try:
                self._streams["stdout"].write(raw)
            except OSError as exc:
                self._storage_failure(exc)
            self._stdout_buffer += self._stdout_decoder.decode(raw)
            self._schedule_parse()

    def _schedule_parse(self) -> None:
        if not self._parse_pending:
            self._parse_pending = True
            self._parse_timer.start(0)

    def _parse_stdout(self) -> None:
        self._parse_pending = False
        if self._active_id is None:
            return
        # Bound each drain so a verbose worker cannot monopolize the GUI loop.
        for _ in range(128):
            if "\n" not in self._stdout_buffer:
                break
            line, self._stdout_buffer = self._stdout_buffer.split("\n", 1)
            self._handle_line(line.rstrip("\r"))
        if "\n" in self._stdout_buffer:
            self._schedule_parse()
        elif self._finished is not None:
            if self._stdout_buffer:
                line, self._stdout_buffer = self._stdout_buffer, ""
                self._handle_line(line)
            self._check_finished()

    def _on_stderr(self) -> None:
        if self._process is None:
            return
        raw = bytes(self._process.readAllStandardError())
        if raw:
            try:
                self._streams["stderr"].write(raw)
            except OSError as exc:
                self._storage_failure(exc)
            message = self._stderr_decoder.decode(raw)
            self._emit_event(TaskEvent(EventKind.LOG, self._active_id, message, data={"stream": "stderr"}))

    def _handle_line(self, line: str) -> None:
        if not line:
            return
        try:
            payload = json.loads(line)
            if not isinstance(payload, dict) or payload.get("task_id") != self._active_id:
                raise ValueError("不是当前任务的协议事件")
            if payload.get("protocol_version") != 1:
                raise ValueError("任务事件协议版本不受支持")
            data = dict(payload.get("data") or {})
            if payload.get("stage"):
                data["stage"] = payload["stage"]
            progress = payload.get("progress")
            if progress is not None:
                progress = float(progress)
                if not 0 <= progress <= 1:
                    raise ValueError("进度超出范围")
            event = TaskEvent(EventKind(payload["kind"]), self._active_id,
                              str(payload.get("message", "")), progress, data)
        except (ValueError, TypeError, KeyError):
            event = TaskEvent(EventKind.LOG, self._active_id, line, data={"stream": "stdout"})
        self._emit_event(event)

    def _emit_event(self, event: TaskEvent) -> None:
        record = self._records[event.task_id]
        if self._streams:
            try:
                self._streams["events"].write(json.dumps({
                    "time": _now(), "kind": str(event.kind), "task_id": event.task_id,
                    "message": event.message, "progress": event.progress, "data": event.data,
                }, ensure_ascii=False) + "\n")
                if event.message:
                    self._streams["task"].write(f"[{_now()}] {event.message}\n")
            except OSError as exc:
                self._storage_failure(exc)
        # Keep cleanup diagnostics in the log without replacing the inference
        # failure or its stage with a later event.
        if record.request.kind == TaskKind.INFERENCE and self._error_seen:
            self.task_event.emit(event)
            return
        if event.data.get("stage"):
            record.stage = str(event.data["stage"])
        for device_key in ("resolved_device", "actual_devices", "device_evidence"):
            if device_key in event.data:
                record.result_data[device_key] = copy.deepcopy(event.data[device_key])
        if event.kind in {EventKind.STARTED, EventKind.PROGRESS} and record.status != TaskStatus.CANCELLING:
            record.status = (TaskStatus.PREFLIGHTING if event.data.get("stage") == "validation"
                             else TaskStatus.RUNNING)
        if event.kind == EventKind.PROGRESS:
            record.progress = event.progress
        if event.kind in {EventKind.STARTED, EventKind.PROGRESS} and event.message:
            record.message = event.message
        if event.kind == EventKind.ERROR:
            record.error = event.message or "后台报告任务失败"
            self._error_seen = True
        # The worker reports checkpoint metadata even when cancellation has no result.
        for key in ("resumable", "model_dir", "checkpoints", "exports", "dataset_id", "dataset_dir",
                    "stats", "metadata_path", "manifest_path", "list_path", "annotation_revision", "current_file",
                    "items", "audios", "outcome", "retry_items", "pause_reason", "fatal_error_type", "air_context"):
            if key in event.data:
                record.result_data[key] = copy.deepcopy(event.data[key])
        if record.request.kind == TaskKind.INFERENCE and event.data.get("checkpoint"):
            owners = {"task_id": record.task_id, "project_id": record.request.project_id,
                      "speaker_id": record.request.speaker_id, "gsv_version": record.request.gsv_version}
            if all(event.data.get(key) == value for key, value in owners.items()):
                record.result_data.update(copy.deepcopy(event.data))
        if event.kind == EventKind.ERROR and record.request.kind == TaskKind.INFERENCE:
            # Failed batches retain their frozen item identities for failed-only
            # retry. Ownership comes from the worker's bound result, never the
            # currently selected UI speaker. An error is not playable success.
            owners = {"task_id": record.task_id, "project_id": record.request.project_id,
                      "speaker_id": record.request.speaker_id,
                      "gsv_version": record.request.gsv_version}
            if event.data.get("items"):
                if all(event.data.get(key) == value for key, value in owners.items()):
                    record.result_data.update(owners)
                else:
                    record.error += "\n失败结果归属与冻结请求不一致，已阻止失败项重试。"
            checkpoint_verified = bool(event.data.get("checkpoint_protocol") == 1
                                       and all(event.data.get(key) == value for key, value in owners.items())
                                       and any(row.get("status") == "succeeded" and row.get("validated") is True for row in event.data.get("items", [])))
            record.result_data.update(validated=checkpoint_verified, verified_synthesis=False, inference_verified=False)
        if event.kind == EventKind.RESULT:
            self._result_seen = True
            # Final inventories are complete. Do not retain the submission-time
            # pending checkpoint when a legacy worker returns its older result.
            if record.request.kind == TaskKind.INFERENCE:
                device_data = {key: copy.deepcopy(record.result_data[key]) for key in
                               ("resolved_device", "actual_devices", "device_evidence") if key in record.result_data}
                record.result_data = dict(device_data, **copy.deepcopy(event.data))
            else:
                record.result_data.update(copy.deepcopy(event.data))
            outputs = event.data.get("outputs", [])
            record.outputs = [str(path) for path in outputs] if isinstance(outputs, list) else []
        self._mark_changed(record)
        self.task_event.emit(event)

    def _on_process_error(self, error: QProcess.ProcessError) -> None:
        if self._active_id is None:
            return
        record = self._records[self._active_id]
        if record.status != TaskStatus.CANCELLING and not (
                record.request.kind == TaskKind.INFERENCE and self._error_seen):
            record.error = self._process.errorString()
            self._error_seen = True
        if error == QProcess.ProcessError.FailedToStart:
            self._finished = (1, QProcess.ExitStatus.CrashExit)
            self._check_finished()

    def _on_finished(self, exit_code: int, exit_status: QProcess.ExitStatus) -> None:
        self._on_stdout()
        self._on_stderr()
        self._stdout_buffer += self._stdout_decoder.decode(b"", final=True)
        self._finished = (exit_code, exit_status)
        self._finished_at = time.monotonic()
        self._schedule_parse()
        self._finish_timer.start()

    def _force_cancel(self, task_id: str) -> None:
        if self._active_id != task_id:
            return
        if self._asr_cancel is not None:
            self._asr_cancel.set()
            return
        if self._resident_active:
            self._resident.terminate()
            return
        try:
            if self._job is not None:
                self._job.terminate()
        except OSError as exc:
            self._records[task_id].error = str(exc)
            self._error_seen = True
        if self._process is not None and self._process.state() != QProcess.ProcessState.NotRunning:
            self._process.kill()
        self._finish_timer.start()

    def _force_active_cancel(self) -> None:
        if self._active_id is not None:
            self._force_cancel(self._active_id)

    def _storage_failure(self, error: OSError) -> None:
        if self._active_id is not None:
            record = self._records[self._active_id]
            record.error = f"保存任务日志失败：{error}"
            self._error_seen = True
            self._force_cancel(record.task_id)

    def _close_streams(self) -> None:
        streams, self._streams = self._streams, {}
        for stream in streams.values():
            try:
                stream.close()
            except OSError as exc:
                self._storage_failure(exc)

    def _check_finished(self) -> None:
        if self._active_id is None or self._finished is None or self._parse_pending or self._stdout_buffer:
            return
        record = self._records[self._active_id]
        previous_status = record.status
        try:
            children = self._job.active_processes() if self._job is not None else 0
        except OSError as exc:
            record.error, self._error_seen = str(exc), True
            self._force_cancel(record.task_id)
            children = 1
        if children:
            if self._finished_at and time.monotonic() - self._finished_at > 5:
                if record.status != TaskStatus.CANCELLING:
                    record.error, self._error_seen = "任务主进程结束后仍有子进程，已请求停止整个进程组。", True
                self._force_cancel(record.task_id)
            self._finish_timer.start()
            return
        exit_code, exit_status = self._finished
        self._close_streams()
        resident_failed = (self._resident_active and record.result_data.get("outcome") in ("failed", "paused")
                           and (self._result_seen or self._error_seen))
        if record.status == TaskStatus.CANCELLING and not resident_failed:
            record.status, record.message = TaskStatus.CANCELLED, "任务及全部子进程已取消"
            self._recover_inference_checkpoint(record, outcome="cancelled")
        elif (record.request.kind == TaskKind.INFERENCE and record.result_data.get("outcome") == "paused"
              and record.result_data.get("checkpoint_protocol") == 1
              and record.result_data.get("pause_reason")
              and all(record.result_data.get(key) == expected for key, expected in
                      (("task_id", record.task_id), ("project_id", record.request.project_id),
                       ("speaker_id", record.request.speaker_id), ("gsv_version", record.request.gsv_version)))):
            record.error = record.result_data["pause_reason"]
            self._recover_inference_checkpoint(record, outcome="paused")
            record.status, record.message = TaskStatus.PAUSED, "批量生成已暂停；已完成音频保留"
        else:
            clean_exit = exit_code == 0 and exit_status == QProcess.ExitStatus.NormalExit and not self._error_seen
            error = self._result_error(record) if clean_exit or record.request.kind != TaskKind.INFERENCE else ""
            if clean_exit and not error:
                partial = record.request.kind in {TaskKind.ASR, TaskKind.INFERENCE} and record.result_data.get("outcome") == "partial"
                record.status = TaskStatus.PARTIAL if partial else TaskStatus.SUCCEEDED
                record.message = ("部分文本合成完成；失败条目可单独重试" if record.request.kind == TaskKind.INFERENCE
                                  else "部分音频识别完成；采用成功项前需确认") if partial else "任务完成，产物已验证"
                record.progress = 1.0
            else:
                record.status, record.message = TaskStatus.FAILED, "任务失败"
                record.error = record.error or error or f"后台进程退出码：{exit_code}"
                self._recover_inference_checkpoint(record, outcome="failed" if self._result_seen or self._error_seen else "")
                if (record.request.kind == TaskKind.INFERENCE and record.result_data.get("outcome") == "paused"
                        and not record.result_data.get("checkpoint_error")):
                    record.status, record.message = TaskStatus.PAUSED, "批量生成已暂停；已完成音频保留"
        record.pid = None
        if record.status in {TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.PAUSED}:
            self._reconcile_model_records(record)
            self._reconcile_asr_record(record)
        if not (record.status == TaskStatus.SUCCEEDED and record.result_data.get("training_files")):
            self.can_resume(record.task_id)
        terminal_status = record.status
        if (terminal_status == TaskStatus.SUCCEEDED and record.request.kind in _TRAINING
                and record.result_data.get("training_files")):
            persisted = self._register_training(record)
        else:
            persisted = self._persist_safe(record)
        if not persisted:
            retry = self._state_write_retries.get(record.task_id)
            if retry and not retry.get("exhausted"):
                # A successful inference is not complete until its state is
                # durable. Existing Qt timers retry without blocking the GUI,
                # rerunning inference/DSP, or advancing the serial GPU queue.
                record.status = previous_status
                record.message = "正在保存任务完成记录"
                self._finish_timer.start()
                return
        if terminal_status in {TaskStatus.SUCCEEDED, TaskStatus.PARTIAL} and record.status == TaskStatus.FAILED:
            # The worker may have committed its index before the final app state
            # write failed. A task shown as failed cannot leave that registration.
            self._reconcile_model_records(record)
            self._reconcile_asr_record(record)
            self._persist_safe(record)
        self._cancel_timer.stop()
        self._finish_timer.stop()
        if self._job is not None:
            self._job.close()
        self._job = None
        if self._process is not None:
            self._process.deleteLater()
        self._process = None
        self._active_id = None
        self._resident_active = False
        if self._resident.release_after_task == record.task_id:
            self._resident.release_after_task = None
            self._resident.stop("说话人的模型版本已更改")
        self._finished = None
        self._changed.discard(record.task_id)
        self._release_training(record.task_id)
        if record.status in {TaskStatus.SUCCEEDED, TaskStatus.FAILED} and record.request.inputs.get("local_gsv_source"):
            from voicepack_backend.local_gsv import LocalGsvStore
            try:
                LocalGsvStore().record_execution(record.request, record.status == TaskStatus.SUCCEEDED,
                                                 record.error or record.message)
            except (OSError, ValueError, RuntimeError) as exc:
                self._storage_failure(exc)
        if record.status == TaskStatus.SUCCEEDED and record.request.kind in (TaskKind.GPT_TRAIN, TaskKind.SOVITS_TRAIN):
            self.publish_gsv_weights(record)
        self.record_changed.emit(record.task_id)
        self._pump_timer.start(0)
        self._emit_idle_if_needed()

    def publish_gsv_weights(self, record, keep_ids=None, *, on_complete=None):
        """Mirror this successful task's retained exports using its frozen source profile."""
        if (record.status != TaskStatus.SUCCEEDED or not record.result_data.get("validated")
                or not record.request.inputs.get("local_gsv_source")):
            return
        request = copy.deepcopy(record.request.to_dict(record.task_id))
        policy = request["parameters"].get("weight_save_policy") or {}
        pending = self._copying_weights.get(record.task_id, set())
        receipts = record.result_data.get("gsv_weight_copies", {})
        if keep_ids is not None and not (pending or receipts):
            return  # A historical run had no GSV publication; keep its original retention behavior.
        records = []
        for row in record.result_data.get("model_records", []):
            if keep_ids is not None:
                if f"{record.task_id}:{row.get('epoch')}" not in keep_ids:
                    continue
            elif policy.get("mode") == "manual" and not row.get("final") and row.get("epoch") not in policy.get("epochs", []):
                continue
            path = row["path"]
            if path not in pending and not receipts.get(path, {}).get("path"):
                records.append(dict(row))
        if on_complete and (pending or records):
            if record.task_id in self._weight_copy_callbacks:
                raise ValueError("正在另存本次任务的推理权重，请等待保存完成。")
            self._weight_copy_callbacks[record.task_id] = on_complete
        if not records:
            return bool(pending)
        self._copying_weights.setdefault(record.task_id, set()).update(row["path"] for row in records)
        from voicepack_backend.training_weights import copy_retained_gsv_weights

        def run():
            try:
                with project_write_scope(request["project_path"]), file_lease(
                        record.task_dir, lock_name=".weight-selection.lock"):
                    outcomes = copy_retained_gsv_weights(request, records)
            except Exception as exc:
                root = request["inputs"]["local_gsv_source"].get("root", "")
                outcomes = {row["path"]: {"error": f"{root}：{exc}"} for row in records}
            self._gsv_weights_copied.emit(request["task_id"], outcomes)

        if on_complete:
            # A manual retention callback runs inside the same selection lease.
            QTimer.singleShot(0, lambda: QThreadPool.globalInstance().start(run))
        else:
            QThreadPool.globalInstance().start(run)
        return True

    def _finish_gsv_weight_copy(self, task_id, outcomes):
        record = self._records[task_id]
        pending = self._copying_weights[task_id]
        pending.difference_update(outcomes)
        if not pending:
            del self._copying_weights[task_id]
        receipts = record.result_data.setdefault("gsv_weight_copies", {})
        receipts.update(outcomes)
        errors = list(dict.fromkeys(row["error"] for row in receipts.values() if row.get("error")))
        record.message = ("项目训练完成，本地 GSV 权重另存失败：" + "；".join(errors)
                          if errors else "任务完成，项目权重已另存至本地 GSV")
        persisted = self._persist_safe(record)
        if not pending:
            callback = self._weight_copy_callbacks.pop(task_id, None)
            if callback:
                callback(record.message if errors else "" if persisted else record.error or "保存权重回执失败。")
        self.record_changed.emit(task_id)
        self._emit_idle_if_needed()

    def _result_error(self, record: TaskRecord) -> str:
        if not self._result_seen or record.result_data.get("validated") is not True:
            return "后台未返回经验证的完成结果；退出码为零不代表成功。"
        if not record.outputs:
            return "完成结果未提供产物清单。"
        if (record.request.kind in _TRAINING and record.request.inputs.get("local_gsv_source")
                and not record.result_data.get("training_files")):
            return "未返回原训练产物的加载凭据。"
        if record.request.kind == TaskKind.ASR:
            try:
                from voicepack_backend.asr import asr_purpose, validate_reference_asr_result
                if asr_purpose(record.request.to_dict()) == "reference_text":
                    validate_reference_asr_result(record.request.to_dict(record.task_id), record.result_data)
                    return ""
                from voicepack_backend.annotations import AnnotationStore
                store = AnnotationStore(record.request.project_path, record.request.speaker_id, record.request.project_id)
                data = store.read_manifest(record.result_data["metadata_path"])
                if data.get("validated") is not True or data.get("task_id") != record.task_id:
                    return "ASR标注清单没有验证或任务归属不一致。"
                stats = dict(record.result_data.get("stats") or {})
                stats.setdefault("skipped", 0)
                if stats != data["stats"] or not stats["succeeded"]:
                    return "ASR完成计数与逐项结果不一致或没有成功标注。"
                expected = "partial" if stats["failed"] + stats["pending"] else "succeeded"
                if record.result_data.get("outcome") != expected or data.get("outcome") != expected:
                    return "ASR部分完成状态与逐项结果不一致。"
                frozen = json.loads(Path(record.request.inputs["items_path"]).read_text(encoding="utf-8"))["items"]
                identities = {item["item_id"]: (item["path"], item["sha256"]) for item in frozen}
                actual = {row["item_id"]: (row["path"], row["sha256"]) for row in data["rows"]}
                if identities != actual:
                    return "ASR输出与本任务冻结音频清单不一致。"
            except (OSError, ValueError, KeyError, TypeError) as exc:
                return f"ASR标注结果验证失败：{exc}"
        verified_audio_paths = set()
        if record.request.kind == TaskKind.INFERENCE:
            data = record.result_data
            verified_result = (data.get("verified_synthesis") is True
                               or data.get("outcome") == "partial" and data.get("validated") is True)
            if (not verified_result or not data.get("pair_id")
                    or data.get("task_id") != record.task_id
                    or data.get("speaker_id") != record.request.speaker_id
                    or data.get("project_id") != record.request.project_id):
                return "推理结果没有验证或项目／说话人／任务归属不一致。"
            if "items" in data:
                try:
                    from voicepack_backend.inference import inference_items, validate_inference_items
                    if data.get("checkpoint_protocol") == 1:
                        checked = validate_inference_items(record.request.to_dict(record.task_id), data, allow_pending=False)
                        if any(row.get("validation_error") for row in checked["items"]):
                            return "合成条目音频未通过独立WAV与SHA验证。"
                        record.result_data.update(items=checked["items"], air_context=checked["air_context"])
                    frozen = inference_items(record.request.parameters)
                    items, stats = data["items"], data["stats"]
                    expected = {row["item_id"]: row["text"] for row in frozen}
                    actual = {row["item_id"]: row["text"] for row in items}
                    if (len(items) != len(expected) or actual != expected
                            or any(row.get("status") not in {"succeeded", "failed"} for row in items)):
                        return "合成结果与冻结文本条目不一致。"
                    succeeded = sum(row["status"] == "succeeded" for row in items)
                    failed = len(items) - succeeded
                    if (stats.get("total") != len(items) or stats.get("processed") != len(items)
                            or stats.get("succeeded") != succeeded or stats.get("failed") != failed or not succeeded):
                        return "合成实际计数与逐项结果不一致。"
                    outcome = "partial" if failed else "succeeded"
                    if data.get("outcome") != outcome:
                        return "合成部分完成状态与结果不一致。"
                    from voicepack_backend.storage import file_hash
                    for item in items:
                        if item["status"] == "succeeded":
                            path = Path(item["audio_path"])
                            if project_layout(record.request.project_path) == 1:
                                if not path.resolve().is_relative_to(self._speaker_dir(record.request)):
                                    return "合成条目路径不属于任务说话人。"
                            else:
                                owned_generated_path(record.request.project_path, record.request.speaker_id, path, task_id=record.task_id)
                            if data.get("checkpoint_protocol") == 1:
                                verified_audio_paths.add(path.resolve())
                            elif not path.is_file() or file_hash(path) != item["sha256"]:
                                return "合成条目文件缺失或 SHA-256 不匹配。"
                        elif not item.get("error"):
                            return "失败条目缺少错误诊断。"
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    return f"合成逐项结果验证失败：{exc}"
        try:
            self._speaker_dir(record.request)
            roots = speaker_resource_roots(record.request.project_path, record.request.speaker_id)
            for value in record.outputs:
                path = Path(value)
                resolved = path.resolve()
                # Compact layouts store raw audio in a shared cache. Only allow
                # exact files already checked for this task, its speaker and SHA.
                if not path.is_absolute() or (resolved not in verified_audio_paths
                        and not any(resolved.is_relative_to(root) for root in roots)):
                    return "后台产物路径不属于本任务的项目说话人。"
                if not path.exists() or path.is_file() and path.stat().st_size == 0:
                    return f"后台产物不存在或为空：{path}"
            for path in record.request.expected_outputs:
                if not path.exists() or path.is_file() and path.stat().st_size == 0:
                    return f"任务预期产物不存在或为空：{path}"
        except (OSError, ValueError):
            return "任务结束时无法验证项目目录或产物。"
        return ""

    def _recover_inference_checkpoint(self, record: TaskRecord, *, outcome: str = "") -> None:
        """Called only after all writers stop; completed items remain independently usable."""
        if record.request.kind != TaskKind.INFERENCE:
            return
        from voicepack_backend.inference import validate_inference_items
        record.result_data.update(validated=False, verified_synthesis=False, inference_verified=False)
        record.outputs = []
        try:
            checkpoint = record.task_dir / "inference_checkpoint.json"
            data = json.loads(checkpoint.read_text(encoding="utf-8")) if checkpoint.is_file() else record.result_data
            if not data.get("items"):
                return
            checked = validate_inference_items(record.request.to_dict(record.task_id), data)
            # A worker can exit after writing the checkpoint but before its
            # ERROR event reaches Qt. Recover the recorded cause in that case.
            if (checked.get("outcome") == "paused" and checked.get("pause_reason")
                    and not record.result_data.get("pause_reason")):
                record.error = checked["pause_reason"]
                record.stage = checked.get("stage") or record.stage
            if outcome:
                checked["outcome"] = outcome
            elif checked.get("outcome") in ("pending", "running"):
                checked["outcome"] = "paused"
                checked["pause_reason"] = record.error or "推理进程意外结束"
            checked.update(verified_synthesis=False, inference_verified=False)
            record.result_data.update(checked)
            record.outputs = list(checked["outputs"])
            _atomic_json_write(checkpoint, checked)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            record.result_data["checkpoint_error"] = str(exc)
            record.error += "\n恢复推理逐项清单失败：" + str(exc)

    def _reconcile_asr_record(self, record: TaskRecord) -> None:
        if record.request.kind != TaskKind.ASR:
            return
        try:
            from voicepack_backend.asr import asr_purpose, reference_asr_dir
            if asr_purpose(record.request.to_dict()) == "reference_text":
                path = reference_asr_dir(record.request.to_dict(record.task_id)) / "metadata.json"
                record.result_data["metadata_path"] = str(path)
                if path.is_file():
                    metadata = json.loads(path.read_text(encoding="utf-8"))
                    if any(metadata.get(key) != expected for key, expected in (
                        ("task_id", record.task_id), ("project_id", record.request.project_id),
                        ("speaker_id", record.request.speaker_id), ("purpose", "reference_text"))):
                        raise TaskManagerError("参考识别运行记录归属不一致。")
                    metadata.update(validated=False, outcome=str(record.status), ended_at=_now(),
                                    error=record.error or record.message)
                    _atomic_json_write(path, metadata)
                    record.result_data.update(stats=metadata.get("stats", {}), validated=False,
                                              outcome=str(record.status), purpose="reference_text")
                return
            from voicepack_backend.annotations import AnnotationStore
            from voicepack_backend.storage import contained_path
            store = AnnotationStore(record.request.project_path, record.request.speaker_id, record.request.project_id)
            path = contained_path(store.root, store.root / record.task_id / "metadata.json")
            record.result_data["metadata_path"] = str(path)
            if path.is_file():
                metadata = json.loads(path.read_text(encoding="utf-8"))
                if metadata.get("task_id") != record.task_id or metadata.get("speaker_id") != record.request.speaker_id or metadata.get("project_id") != record.request.project_id:
                    raise TaskManagerError("ASR运行记录归属不一致，未覆盖原文件。")
                metadata.update(validated=False, outcome=str(record.status), ended_at=_now(), error=record.error or record.message)
                _atomic_json_write(path, metadata)
                record.result_data.update(stats=metadata.get("stats", {}), validated=False,
                                          outcome=str(record.status), annotation_revision=metadata.get("revision", record.task_id))
        except (OSError, ValueError, TypeError) as exc:
            detail = f"保存ASR中断记录失败：{exc}"
            record.error = f"{record.error}\n{detail}" if record.error else detail

    @contextmanager
    def _model_documents(self, record):
        """Serialize the speaker index and its per-task run, in project → store order."""
        request = record.request
        with project_write_scope(request.project_path):
            self._speaker_dir(request)
            models = speaker_path(request.project_path, request.speaker_id, "models")
            training = speaker_path(request.project_path, request.speaker_id, "training")
            directory = training_directory(training / request.gsv_version, record.task_id)
            index_path, run_path = models / "index.json", directory / "run.json"
            if (not models.is_relative_to(request.project_path) or not directory.is_relative_to(training)
                    or not index_path.resolve().is_relative_to(models)
                    or not run_path.resolve().is_relative_to(directory)):
                raise TaskManagerError("模型索引或运行记录路径超出私有目录。")
            with exclusive_store_lease(index_path):
                index = read_json(index_path) if index_path.is_file() else {"schema_version": 1, "records": []}
                if not isinstance(index, dict) or not isinstance(index.get("records"), list):
                    raise TaskManagerError("模型索引格式无效，未覆盖原文件。")
                run = read_json(run_path) if run_path.is_file() else None
                if run is not None and (not isinstance(run, dict) or run.get("task_id") != record.task_id):
                    raise TaskManagerError("模型运行记录归属不一致，未覆盖原文件。")
                yield index_path, index, run_path, run

    def _register_training(self, record):
        """Job0 only. Publish the worker's checked records or roll them back before unlock."""
        from .training_weights import training_file_stamps
        data, request = record.result_data, record.request
        try:
            with self._model_documents(record) as (index_path, index, run_path, run):
                records = data["model_records"]
                receipt = data["training_validation"]
                epoch_key = "gpt_epochs" if request.kind == TaskKind.GPT_TRAIN else "sovits_epochs"
                if (not run or run.get("request") != dict(request.to_dict(record.task_id), retry_of=record.retry_of)
                        or Path(data["model_dir"]) != run_path.parent or run["dataset_id"] != data["dataset_id"]
                        or not records or [row["path"] for row in records] != data["exports"]
                        or not all(row["task_id"] == record.task_id and row["verified_loadable"] for row in records)
                        or not receipt.get("validated") or not receipt.get("checkpoint_export_match")
                        or not receipt.get("finite_weights") or receipt["completed_epochs"] != request.parameters[epoch_key]
                        or training_file_stamps(record.outputs) != data["training_files"]):
                    raise TaskManagerError("末轮验证结果、权重或冻结任务已变化，未登记模型。")
                if any(row.get("task_id") == record.task_id for row in index["records"]):
                    raise TaskManagerError("本次训练已有模型登记，未重复写入。")
                finished = dict(run, state="succeeded", completed_at=_now(), validated=True, registered=True,
                                resumable=True, exports=data["exports"], checkpoints=data["checkpoints"],
                                model_records=records, training_validation=receipt)
                for key in ("error", "ended_at", "cancelled"):
                    finished.pop(key, None)
                if data.get("elapsed_seconds") is not None:
                    finished["elapsed_seconds"] = data["elapsed_seconds"]
                _atomic_json_write(run_path, finished)
                published = committed = False
                try:
                    _atomic_json_write(index_path, dict(index, records=index["records"] + records))
                    published = True
                    data["registered"] = True
                    committed = self._persist_safe(record)
                    return committed
                finally:
                    # Never leave a published model between deferred state writes.
                    if not committed:
                        data["registered"] = False
                        if published:
                            _atomic_json_write(index_path, index)
                        _atomic_json_write(run_path, run)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            record.status, record.message = TaskStatus.FAILED, "权重复核后登记失败，原文件已保留"
            record.error = str(exc)
        return False

    def _reconcile_model_records(self, record: TaskRecord) -> None:
        """Revoke only this failed/cancelled run after every writer has exited."""
        if record.request.kind == TaskKind.INFERENCE:
            try:
                path = speaker_path(record.request.project_path, record.request.speaker_id, "models") / "pairs.json"
                if path.is_file():
                    data = json.loads(path.read_text(encoding="utf-8"))
                    data["records"] = [item for item in data["records"] if item.get("task_id") != record.task_id]
                    _atomic_json_write(path, data)
                record.result_data["registered"] = False
            except (OSError, ValueError, TypeError, KeyError) as exc:
                record.error += f"\n撤销未成功推理的模型配对登记失败：{exc}"
            return
        if record.request.kind not in {TaskKind.SOVITS_TRAIN, TaskKind.GPT_TRAIN}:
            return
        record.result_data.update(registered=False, validated=False, model_records=[])
        record.outputs = []
        try:
            changed = False
            with self._model_documents(record) as (index_path, index, run_path, run):
                original = index["records"]
                kept = [entry for entry in original if not isinstance(entry, dict)
                        or entry.get("task_id") != record.task_id]
                if len(kept) != len(original):
                    index["records"] = kept
                    _atomic_json_write(index_path, index)
                    changed = True
                if run is not None:
                    run.update(state=str(record.status), validated=False, registered=False, model_records=[],
                               ended_at=_now(), error=record.error or record.message)
                    if record.result_data.get("verification_only"):
                        run["verification_only"] = True
                    else:
                        run.update(cancelled=record.status == TaskStatus.CANCELLED, log_path=str(record.task_dir / "worker.log"))
                        run.update({k: record.result_data[k] for k in ("model_dir", "checkpoints", "resumable")
                                    if k in record.result_data})
                    _atomic_json_write(run_path, run)
                    changed = True
            record.result_data.pop("reconcile_pending", None)
            if changed:
                message = "任务未成功完成，已撤销本任务的模型登记；检查点与产物文件已保留。"
                with record.log_path.open("a", encoding="utf-8") as handle:
                    handle.write(f"[{_now()}] {message}\n")
                self.task_event.emit(TaskEvent(EventKind.LOG, record.task_id, message))
        except (OSError, ValueError, TypeError) as exc:
            record.result_data["reconcile_pending"] = True
            detail = f"撤销本任务模型登记失败：{exc}"
            record.error = f"{record.error}\n{detail}" if record.error else detail

    def _emit_idle_if_needed(self) -> None:
        if (self._active_id is None and not self.has_active() and
                (not self._shutting_down or not self._resident.live)):
            self._idle_timer.start(0)

    def dispose(self) -> None:
        """Emergency application teardown: job handle closure kills all descendants."""
        self._shutting_down = True
        self._resident.dispose()
        if self._asr_cancel is not None:
            self._asr_cancel.set()
            self._asr_cancel = None
        for timer in (self._pump_timer, self._parse_timer, self._idle_timer, self._cancel_timer,
                      self._notify_timer, self._save_timer, self._finish_timer):
            timer.stop()
        process = self._process
        self._process = None
        if process is not None:
            for channel in (process.started, process.readyReadStandardOutput,
                            process.readyReadStandardError, process.finished,
                            process.errorOccurred):
                channel.disconnect()
        if self._job is not None:
            self._job.close()
            self._job = None
        if process is not None:
            if process.state() != QProcess.ProcessState.NotRunning:
                process.kill()
            process.deleteLater()
        self._close_streams()

        for task_id in list(self._training_leases):
            self._release_training(task_id)


def get_task_manager() -> TaskManager:
    # QtWidgets 只在 UI 侧取单例时才导入（b39fa45 拆分意图：服务进程
    # import 本模块不得拉 QtWidgets——该函数内 import 是当时漏补的一半）。
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        raise TaskManagerError("任务管理器需要已启动的 QApplication。")
    manager = getattr(app, "_voicewt_task_manager", None)
    if manager is None:
        manager = TaskManager(app)
        app._voicewt_task_manager = manager
        app.aboutToQuit.connect(manager.dispose)
    return manager
