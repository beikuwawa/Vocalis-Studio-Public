"""M2 训练页 op：只读投影（第一步）+ 交互写路径（第二步）。

读语义严格对齐现有页面读路径（`training_workspace.py` 的 set_project /
_load_speaker / _profile / _refresh_datasets / _update_paths），写语义对齐
save_current / patch_speaker / merge_save 与 TaskManager 契约，不新造校验。

事件循环依赖（docs/frontend_m2_training.md §3 第二步）：service_main 的主线程
QCoreApplication.exec() 已就绪，TaskManager 的 QTimer/QProcess 信号在此派发；
任务输入检查仅在 worker 开跑前执行，页面加载与刷新不发起预检。

大负载纪律（协议 §2）：preflight 的 samples/resolved 不过 IPC（事件只投
ok/errors/warnings/counts/gates 投影）；任务日志只回路径+大小；损失曲线只传
TensorBoard 的真实标量和坐标，逐轮证据另供进度与权重筛选，不传原始批次日志。

本地化纪律（协议 §2/§6）：本模块对外只回稳定消息码 + 原始值参数；后端诊断
原文一律放 `detail`（日志/展开详情用），成文文案由 C++ 三语目录渲染。
"""

import copy
import json
import os
import re
from pathlib import Path

from PySide6.QtCore import QObject

from voicepack_backend.configuration import effective_batch, training_capacity_bytes
from voicepack_backend.device_preferences import (
    DevicePreferenceConflict,
    DevicePreferencesStore,
)
from voicepack_backend.devices import resolve_device
from voicepack_backend.project_paths import project_record, speaker_path
from voicepack_backend.storage import write_json, iter_dataset_dirs, dataset_directory, training_directory
from voicepack_backend.tool_paths import resolve_models
from voicepack_backend.training_loss import TensorBoardLossMonitor, TrainingLossMonitor, rank_epoch_stability
from voicepack_backend.version_policy import KNOWN_VERSIONS, version_unavailable_reason
from voicepack_backend.gsv_task_contract import ACTIVE_STATUSES, TaskRequest, training_order
from voicepack_backend.gsv_task_manager import TaskManager
from voicepack_backend.training_drafts import (
    V5_VERSIONS,
    VERSIONS,
    DraftConflict,
    DraftError,
    TrainingDraftStore,
    V5TrainingDraftStore,
    default_profile,
    default_v5_profile,
    new_training_profile,
)

from voicepack_service.project_ops import ProjectOps, ProjectOpsError

DATASET_LIMIT = 50
TASK_LIMIT = 50

# 训练页可提交的任务种类（training_workspace._buttons）；asr/inference 属
# 音频制作线（M3），在训练页 op 上是 bad_params。
TRAINING_KINDS = ("dataset_1a", "dataset_1b", "dataset_1c", "dataset_all",
                  "sovits_train", "gpt_train")

# 页面显示的训练参数（_load_profile 的控件来源），全部标量，KB 级以内。
PROFILE_KEYS = (
    "batch_sovits", "sovits_epochs", "sovits_save_every",
    "batch_gpt", "gpt_epochs", "gpt_save_every",
    "text_low_lr_rate", "lora_rank", "is_half", "gpt_precision",
    "sovits_save_latest", "sovits_save_weights",
    "gpt_save_latest", "gpt_save_weights", "gpt_dpo",
    "pretrained_g", "pretrained_d", "pretrained_gpt", "bert_path", "ssl_path",
)

# train.draft.save 的 inputs 白名单（speaker 级标量；annotation_revision 由
# 采纳流程经 annotation_revision 键记账，input_revision 只读不收）。
DRAFT_INPUT_KEYS = ("audio_dir", "list_path", "experiment_name",
                    "annotation_ready", "annotation_revision")

# 与页面 save_current 同规则（training_workspace.INVALID_NAME_CHARS/RESERVED_NAMES）
_INVALID_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"} | {
    prefix + str(number) for prefix in ("COM", "LPT") for number in range(1, 10)}

_CPU_BATCH_EXEMPT_VERSIONS = ("v5dev", "v5turbo")


def _status_value(status) -> str:
    return str(getattr(status, "value", status) or "")


def asr_task_summary(record) -> dict:
    if record is None:
        return {}
    status = _status_value(record.status)
    stage = str(record.stage or "")
    stats = dict((record.result_data or {}).get("stats") or {})
    processed, total = stats.get("processed"), stats.get("total")
    progress = -1.0
    if (stage == "asr_transcribe" or status in {"succeeded", "partial"}) and (
        status in {"running", "succeeded", "partial"}
        and isinstance(processed, int) and isinstance(total, int) and 0 <= processed <= total and total > 0
    ):
        progress = processed / total
    return {"task_id": str(record.task_id), "status": status, "stage": stage,
            "progress": progress, "stats": stats, "updated_at": str(record.updated_at or ""),
            "message": str(record.message or ""),
            "purpose": str((record.request.parameters or {}).get("purpose") or ""),
            "error_present": bool(record.error)}


def _profile_scalar(value):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def _valid_experiment_name(name: str) -> bool:
    return bool(name) and name not in {".", ".."} and not name.endswith((".", " ")) \
        and not _INVALID_NAME_CHARS.search(name) \
        and name.split(".")[0].upper() not in _RESERVED_NAMES


def _validate_profile_fields(version: str, fields: dict, defaults: dict) -> None:
    """先验证再落盘：字段类型不对就抛 DraftError，文件一个字节不动。

    defaults 键走类型校验（与 TrainingDraftStore.load 同源规则）；可选键
    gpt_precision 走 GPT_PRECISIONS 值域（_validate_gpt_precision 同语义）；
    其余未知键拒绝。
    """
    for key, value in fields.items():
        if key == "gpt_precision":
            if value is not None and value not in ("bf16-mixed", "32", "32-true"):
                raise DraftError("新 GPT 训练仅支持 BF16 或 FP32。")
            continue
        if key == "is_half":
            if not isinstance(value, bool):
                raise DraftError("is_half 须为布尔；原文件未被修改。")
            continue
        if key not in defaults:
            raise DraftError(f"未知训练参数：{key}")
        initial = defaults[key]
        if isinstance(initial, str):
            valid = isinstance(value, str)
        elif isinstance(initial, bool):
            valid = isinstance(value, bool)
        elif initial is None:
            valid = value is None or type(value) is int
        elif isinstance(initial, float):
            valid = type(value) in (int, float)
        else:
            valid = type(value) is int
        if not valid:
            raise DraftError(f"版本参数 {key} 无效；原文件未被修改。")


class TrainingOps:
    """服务内的训练页会话状态（单会话；多客户端一期不做，见 handoff §10.7）。"""

    def __init__(self, project_ops: ProjectOps | None = None,
                 task_manager: TaskManager | None = None) -> None:
        self.project_ops = project_ops or ProjectOps()
        self._task_manager = task_manager
        self.session: dict | None = None
        self._events_connected = False
        self._session_event_connected = False
        self._send_event = None  # bind_events 注入：Callable[[op, payload], None]
        self._device_inventory: dict | None = None
        self._device_stores: dict = {}
        self._probe = None  # M4.5 服务侧设备探测（device_probe.DeviceProbe，懒建）
        self._probe_injected = None  # 测试注入：DeviceProbe(runner=...)
        self._chart_readers = {}
        self._history_evidence = {}
        self._annotations = None
        self._annotation_edit_owners = {"training": QObject(), "review": QObject()}

    # ------------------------------------------------------------------ 事件

    def bind_events(self, send) -> None:
        """serve() 注入：send(op, payload) 把 event 帧写给客户端（主线程）。"""
        self._send_event = send
        self.annotations
        # TaskManager 信号（record_changed/task_event）在服务主线程派发，
        # 此处直接转协议 event；注入替身（无信号）时静默跳过。
        manager = self.task_manager
        if hasattr(manager, "record_changed") and not self._events_connected:
            manager.record_changed.connect(self._on_record_changed)
            manager.task_event.connect(self._on_task_event)
            self._events_connected = True
        session_signal = getattr(manager, "session_changed", None)
        if session_signal is not None and not self._session_event_connected:
            session_signal.connect(self._on_session_changed)
            self._session_event_connected = True

    def _on_session_changed(self, value) -> None:
        # 常驻推理会话状态。这里只转原始快照：warming/can_release 的判定留在
        # FlowOps.infer_session 一处，前端收到事件后回读投影，避免两处口径分叉。
        if isinstance(value, dict):
            self._emit("flow.infer.session.changed", {"state": copy.deepcopy(value)})

    def _emit(self, op: str, payload: dict) -> None:
        if self._send_event is not None:
            self._send_event(op, payload)

    def _on_record_changed(self, task_id: str) -> None:
        self.annotations.process_task(task_id)
        record = self.task_manager.get(task_id)
        if record is None or self.session is None:
            return
        try:
            same = Path(record.request.project_path).resolve() == self.session["path"]
        except (OSError, ValueError):
            return
        if same:
            change = {"task_id": task_id, "project_id": record.request.project_id,
                      "speaker_id": record.request.speaker_id}
            if _status_value(record.request.kind) in ("sovits_train", "gpt_train"):
                change.update(training_kind=_status_value(record.request.kind),
                              status=_status_value(record.status), stage=str(record.stage or ""))
                if change["status"] == "running" and record.request.speaker_id == self.session["speaker_id"]:
                    change["training_progress"] = self._progress_info(record)
            if (_status_value(record.request.kind) == "asr"
                    and self.session["speaker_id"] == record.request.speaker_id
                    and (record.request.parameters or {}).get("purpose", "dataset_annotation") == "dataset_annotation"):
                change["dataset_asr"] = asr_task_summary(record)
            if (_status_value(record.request.kind) in {"gpt_train", "sovits_train"}
                    and _status_value(record.status) in {"succeeded", "failed", "cancelled", "interrupted"}
                    and self.session["speaker_id"] == record.request.speaker_id
                    and self._active_version() == record.request.gsv_version):
                change["production"] = self._production_status()
            from voicepack_backend.workspace_canvas import task_station_change
            station = task_station_change(record)
            if station:
                change["canvas_task"] = station
            self._emit("task.changed", change)

    def _on_task_event(self, event) -> None:
        if getattr(event, "kind", None) is None:
            return
        if _status_value(event.kind) != "log" or self.session is None:
            return
        record = self.task_manager.get(event.task_id)
        if record is None:
            return
        try:
            same = Path(record.request.project_path).resolve() == self.session["path"]
        except (OSError, ValueError):
            return
        if same:
            self._emit("task.log", {"task_id": event.task_id,
                                    "message": str(getattr(event, "message", ""))})

    @property
    def task_manager(self) -> TaskManager:
        if self._task_manager is None:
            self._task_manager = TaskManager()
        return self._task_manager

    @property
    def annotations(self):
        if self._annotations is None:
            from voicepack_backend.annotation_coordinator import AnnotationCoordinator

            self._annotations = AnnotationCoordinator(
                self.task_manager, auto_ready=False, protect_existing_list=True,
                recover_on_start=False)
            self._annotations.annotation_changed.connect(
                lambda path, speaker, revision: self._annotation_registered(path, speaker, "applied"))
            self._annotations.candidate_added.connect(
                lambda path, speaker, revision: self._annotation_registered(path, speaker, "candidate"))
            self._annotations.apply_error.connect(self._annotation_error)
        return self._annotations

    def _annotation_registered(self, path, speaker_id, application):
        session = self.session
        if session is None or Path(path).resolve() != session["path"]:
            return
        session["document"] = session["store"].load()
        session["baseline"] = copy.deepcopy(session["document"])
        if speaker_id != session["speaker_id"]:
            return
        saved = self._speaker_row()
        self._emit("train.annotation.changed", {
            "project_path": str(session["path"]),
            "project_id": session["document"]["project_id"],
            "speaker_id": speaker_id, "application": application,
            "inputs": {key: str(saved.get(key) or "") for key in ("audio_dir", "list_path")},
            "annotation_ready": bool(saved.get("annotation_ready")),
            "input_revision": saved["input_revision"],
        })

    def _annotation_error(self, task_id, detail):
        record = self.task_manager.get(task_id)
        if record is not None:
            self._emit("train.annotation.error", {
                "project_path": str(record.request.project_path),
                "project_id": record.request.project_id,
                "speaker_id": record.request.speaker_id,
                "task_id": task_id, "detail": detail,
            })

    def annotation_editing(self, payload):
        owner = payload.get("owner")
        editing = payload.get("editing")
        if owner not in self._annotation_edit_owners or type(editing) is not bool:
            raise ProjectOpsError("bad_params", {"field": "owner/editing"})
        token = self._annotation_edit_owners[owner]
        if editing:
            session = self._require_session()
            if (payload.get("project_id") != session["document"]["project_id"]
                    or payload.get("speaker_id") != session["speaker_id"]
                    or not payload.get("project_path")
                    or Path(payload["project_path"]).resolve() != session["path"]):
                raise ProjectOpsError("annotation_editor_context_stale", {})
            self.annotations.clear_owner(token)
            self.annotations.set_editing(session["path"], session["speaker_id"], True, owner=token)
        else:
            self.annotations.clear_owner(token)
        return {"editing": editing}

    # ------------------------------------------------------------------ 会话

    def set_project(self, path: str, speaker_id: str | None = None) -> dict:
        requested = Path(str(path or "").strip())
        opened = self.project_ops.opened
        if opened is None or opened["path"] != requested.resolve():
            # 未走过 project.open（或路径变了）：走完整打开语义，不复制一套校验。
            self.project_ops.open(str(requested))
            opened = self.project_ops.opened
        if opened is None:
            raise ProjectOpsError("internal_error", {"op": "train.session.set_project"})
        speaker_id = speaker_id or opened.get("training_speaker_id") or opened.get("resume_speaker_id")
        if (not opened.get("training_speaker_id") or self.session is None or self.session["path"] != opened["path"]
                or self.session["config"]["project_id"] != opened["config"]["project_id"]):
            self._bind_project(opened, speaker_id)
        elif speaker_id and speaker_id != self.session["speaker_id"]:
            return self.select_speaker(speaker_id)
        return self.snapshot()

    def _bind_project(self, opened, speaker_id):
        project_dir, config = Path(opened["path"]), dict(opened["config"])
        store = TrainingDraftStore(project_dir, config)
        try:
            document = store.load()
            v5_store = V5TrainingDraftStore(project_dir, config, document["project_id"])
            v5_document = v5_store.load()
        except DraftError as exc:
            raise ProjectOpsError("draft_invalid", {"detail": str(exc)})
        if speaker_id and speaker_id not in {row["id"] for row in config["speakers"]}:
            raise ProjectOpsError("speaker_unknown", {"speaker_id": speaker_id})
        self.session = {
            "path": project_dir,
            "config": config,
            "store": store,
            "document": document,
            "baseline": copy.deepcopy(document),
            "v5_store": v5_store,
            "v5_document": v5_document,
            "v5_baseline": copy.deepcopy(v5_document),
            "speaker_id": speaker_id or config["speakers"][0]["id"],
        }
        self.task_manager.records(project_dir)
        self.annotations.recover(project_dir)
        self.session["document"] = store.load()
        self.session["baseline"] = copy.deepcopy(self.session["document"])
        self._chart_readers.clear()
        self._history_evidence.clear()

    def restore_production(self, speakers):
        """Bind the proven production owner before the first air/land request."""
        opened = self.project_ops.opened
        opened.pop("resume_speaker_id", None)
        self._bind_project(opened, speakers[0])
        for speaker in speakers:
            self.session["speaker_id"] = speaker
            if self._production_status(resolve_follow=True)["ready"]:
                opened["resume_speaker_id"] = speaker
                return speaker
        return ""

    def enter_production(self, payload):
        session = self._require_session()
        opened = self.project_ops.opened
        project_id = session["document"]["project_id"]
        speaker = session["speaker_id"]
        if (not opened or opened["path"] != session["path"] or opened["config"].get("workflow") == "tools"
                or not payload.get("path") or Path(payload["path"]).resolve() != session["path"]
                or payload.get("project_id") != project_id or payload.get("speaker_id") != speaker
                or payload.get("version") != self._active_version()):
            raise ProjectOpsError("session_required", {})
        status = self._production_status(resolve_follow=True)
        if not status["ready"]:
            params = {"detail": status["error_detail"]} if status.get("error_detail") else {}
            raise ProjectOpsError("model_not_ready", params)
        try:
            write_json(project_record(session["path"], "workspace_navigation.json"), {
                "schema_version": 1, "project_id": project_id, "speaker_id": speaker, "page": "production"})
        except (OSError, ValueError, RuntimeError) as exc:
            raise ProjectOpsError("project_invalid", {"detail": str(exc)}) from exc
        opened["resume_speaker_id"] = speaker
        return {"resume_speaker_id": speaker}

    def select_speaker(self, speaker_id: str) -> dict:
        self._require_session()
        if speaker_id not in self.session["document"]["speakers"]:
            raise ProjectOpsError("speaker_unknown", {"speaker_id": str(speaker_id)})
        self.session["speaker_id"] = speaker_id
        self._chart_readers.clear()
        self._history_evidence.clear()
        return self.snapshot()

    def _require_session(self) -> dict:
        if self.session is None:
            raise ProjectOpsError("session_required", {})
        return self.session

    # ------------------------------------------------------------------ 草稿读

    def _speaker_row(self) -> dict:
        session = self._require_session()
        document = session["document"]
        speaker_id = session["speaker_id"]
        saved = document["speakers"].get(speaker_id)
        if saved is None:
            raise ProjectOpsError("speaker_unknown", {"speaker_id": str(speaker_id)})
        return saved

    def _experiment_name(self, speaker_id=None) -> str:
        session = self._require_session()
        identifier = speaker_id or session["speaker_id"]
        return next(row["name"] for row in session["config"]["speakers"]
                    if row["id"] == identifier)

    @staticmethod
    def _speaker_version(speaker, document, v5_document):
        key = speaker["id"]
        return (speaker.get("model_training_version")
                or v5_document["speakers"].get(key, {}).get("selected_version")
                or document["speakers"][key].get("selected_version") or "")

    def _active_version(self) -> str:
        session = self._require_session()
        speaker = next(s for s in session["config"]["speakers"] if s["id"] == session["speaker_id"])
        return self._speaker_version(speaker, session["document"], session["v5_document"])

    def require_model_context(self, payload):
        session = self._require_session()
        if (("speaker_id" in payload and payload["speaker_id"] != session["speaker_id"])
                or ("project_path" in payload and Path(payload["project_path"]).resolve() != session["path"])):
            raise ProjectOpsError("session_required", {"detail": "项目或说话人已切换，请在当前说话人页面重新提交。"})
        requested = payload.get("gsv_version")
        if requested and requested != self._active_version():
            speaker = next(s for s in session["config"]["speakers"] if s["id"] == session["speaker_id"])
            raise ProjectOpsError("version_mismatch", {"detail": f"{speaker['name']} 当前使用 {self._active_version()}，请求使用 {requested}。"})

    def project_tts(self, payload, *, save=False):
        from contextlib import nullcontext
        from voicepack_backend.annotations import _lock
        from voicepack_backend.project_access import project_write_scope, ProjectBusyError
        from voicepack_backend.project_paths import project_descriptor_path, project_identity, read_project_descriptor

        opened = self.project_ops.opened
        if (not opened or not payload.get("path") or Path(payload["path"]).resolve() != opened["path"]
                or payload.get("project_id") != opened["config"]["project_id"]
                or opened["config"].get("workflow") == "tools"):
            raise ProjectOpsError("session_required", {})
        root = opened["path"]
        tts = self.project_ops.tts_options()
        engines = tts["engines"]
        changed = False
        try:
            descriptor = project_descriptor_path(root, must_exist=True)
            with (project_write_scope(root) if save else nullcontext()), (_lock(descriptor) if save else nullcontext()):
                config = read_project_descriptor(root)
                if not config.get("project_id"):
                    config["project_id"] = project_identity(root, config)
                if config.get("project_id") != payload["project_id"]:
                    raise ProjectOpsError("session_required", {})
                record = TrainingDraftStore(root, config).load()
                modern = V5TrainingDraftStore(root, config, record["project_id"]).load()
                if save:
                    version, key = payload.get("version"), payload.get("speaker_id")
                    if payload.get("engine") != "gpt_sovits" or version not in tts["versions"]:
                        raise ProjectOpsError("bad_params", {"field": "engine/version"})
                    if not engines:
                        raise ProjectOpsError("local_gsv_required", {"detail": "请先启用可推理的本地 GPT-SoVITS 来源。"})
                    speaker = next((s for s in config["speakers"] if s["id"] == key), None)
                    if speaker is None:
                        raise ProjectOpsError("speaker_unknown", {"speaker_id": key})
                    previous = self._speaker_version(speaker, record, modern)
                    if previous != payload.get("expected_version"):
                        raise ProjectOpsError("draft_conflict", {"detail": f"{speaker['name']} 的当前版本为 {previous}，请重新选择。"})
                    changed = previous != version
                    if changed or not speaker.get("model_training_version"):
                        config["tts_engine"] = "gpt_sovits"
                        speaker["model_training_version"] = version
                        write_json(descriptor, config)
                    opened["config"] = config
                    if self.session and self.session["path"] == root:
                        self.session["config"] = config
                rows = [{"id": s["id"], "name": s["name"], "version": self._speaker_version(s, record, modern)}
                        for s in config["speakers"]]
        except ProjectBusyError as exc:
            raise ProjectOpsError("project_busy", {"detail": str(exc)}) from exc
        except (OSError, ValueError, DraftError) as exc:
            raise ProjectOpsError("draft_invalid", {"detail": str(exc)}) from exc
        if changed and self._task_manager is not None:
            self._task_manager.invalidate_speaker_prewarm(config["project_id"], key, previous)
        result = {"project_id": config["project_id"], "path": str(root),
                  "engine": config.get("tts_engine", "gpt_sovits"), **tts, "speakers": rows}
        if changed:
            from voicepack_backend.workspace_canvas import speaker_training_lane
            records = self._task_manager.records() if self._task_manager is not None else ()
            current = (row for row in records if row.request.project_path == root
                       and row.request.project_id == config["project_id"])
            result["canvas_lane"] = speaker_training_lane(root, config, speaker, current)
        return result

    def _profile(self, version: str) -> dict:
        """与 TrainingWorkspace._profile 同语义：缺档时造新档但不落盘。"""
        session = self._require_session()
        speaker_id = session["speaker_id"]
        if version in V5_VERSIONS:
            profiles = session["v5_document"]["speakers"][speaker_id].setdefault("profiles", {})
            if version not in profiles:
                profiles[version] = new_training_profile(version)
            return {**default_v5_profile(version), **profiles[version]}
        profiles = self._speaker_row().setdefault("profiles", {})
        if version not in profiles:
            profiles[version] = new_training_profile(version)
        return {**default_profile(version), **profiles[version]}

    def _saved_profile(self, version: str) -> dict | None:
        session = self._require_session()
        if version in V5_VERSIONS:
            return session["v5_document"]["speakers"][session["speaker_id"]].get(
                "profiles", {}).get(version)
        return self._speaker_row().get("profiles", {}).get(version)

    def _gpt_precision(self, version, saved, source=None):
        if saved in ("32", "32-true", "bf16-mixed"):
            return saved
        selection = self._device_state()["selection"]
        if selection["mode"] == "cpu":
            return "32"
        if source is None:
            from voicepack_backend.local_gsv import LocalGsvStore
            family = "v5" if version in V5_VERSIONS else "legacy"
            source = LocalGsvStore().snapshot()["families"][family]["active"] or {}
        inventory = self._device_inventory or {}
        if inventory and (not inventory.get("interpreter") or
                          Path(inventory["interpreter"]) == Path(source.get("python") or "")):
            try:
                card = resolve_device(selection, inventory)
            except ValueError:
                return "32"
            return "bf16-mixed" if "bfloat16" in card["supported_precisions"] else "32"
        # Older source activations recorded native CUDA architecture and a successful
        # Torch kernel, but not a precision inventory. An unknown card stays at FP32.
        runtime = source.get("runtime") or {}
        cards = [row for row in runtime.get("devices", []) if row.get("usable")]
        if selection["mode"] == "cuda":
            cards = [row for row in cards if row["index"] == selection.get("cuda_index")]
        native_arch = [re.fullmatch(r"sm_(\d+)", row.get("architecture", "")) for row in cards]
        cuda = str(runtime.get("torch_cuda") or "").split(".")[0]
        if cuda.isdigit() and int(cuda) >= 11 and cards and all(m and int(m[1]) >= 80 for m in native_arch):
            return "bf16-mixed"
        return "32"

    def _profile_projection(self, version: str) -> tuple[dict, list]:
        """Project old precision defaults into the next task without rewriting history."""
        self._require_session()
        saved = self._saved_profile(version)
        # _profile 会在内存档 setdefault 新档——projection 用它之后 baseline 不受影响
        # （setdefault 只写 session 内存 document，显式 save 才落盘；与页面同语义）。
        merged = self._profile(version)
        defaults_applied = [key for key in PROFILE_KEYS
                            if not (isinstance(saved, dict) and key in saved)]
        projection = {key: _profile_scalar(merged.get(key)) for key in PROFILE_KEYS}
        projection["is_half"] = merged.get("is_half", True)
        projection["gpt_precision"] = self._gpt_precision(version, merged.get("gpt_precision"))
        return projection, defaults_applied

    def draft_get(self) -> dict:
        session = self._require_session()
        saved = self._speaker_row()
        version = self._active_version()
        profile, defaults_applied = self._profile_projection(version)
        return {
            "speaker_id": session["speaker_id"],
            "input_revision": int(saved.get("input_revision") or 0),
            "annotation_ready": bool(saved.get("annotation_ready")),
            "inputs": {
                "audio_dir": str(saved.get("audio_dir") or ""),
                "list_path": str(saved.get("list_path") or ""),
                "experiment_name": self._experiment_name(),
            },
            "selected_version": version,
            "legacy": {"selected_version": str(saved.get("selected_version") or "")},
            "v5": {"selected_version": str(session["v5_document"]["speakers"]
                                           [session["speaker_id"]].get("selected_version") or "")},
            "profile": profile,
            "weight_policy": self._weight_policy(),
            "defaults_applied": defaults_applied,
            "batch": self._batch_hint(version),
            "device": self._device_projection(),
            "datasets": self._dataset_options(),
        }

    def _dataset_options(self):
        from voicepack_backend.project_paths import speaker_path
        root = speaker_path(self.session["path"], self.session["speaker_id"], "formatted") / self._active_version()
        rows = []
        for directory in iter_dataset_dirs(root):
            path = directory / "manifest.json"
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                stages = data.get("stages", {})
                if not isinstance(stages, dict):
                    continue
                identifier = data.get("dataset_id") or directory.name
                rows.append({"id": identifier, "label": ("D-" + directory.name if directory.parent.name == "d" else identifier),
                             "stages": list(stages), "mtime": path.stat().st_mtime})
            except (OSError, ValueError, AttributeError):
                continue
        return sorted(rows, key=lambda row: row["mtime"], reverse=True)

    # ------------------------------------------------------------------ 草稿写

    def draft_save(self, patch: dict) -> dict:
        """显式保存：只有这次调用落盘；一次调用至多一次 input_revision 记账。

        白名单外键 = bad_params；实验名/字段校验失败 = 稳定码且文件字节不动
        （先验证再写入）；他人并发更新 = draft_conflict（乐观锁，原文件不动）。
        """
        session = self._require_session()
        if not isinstance(patch, dict):
            raise ProjectOpsError("bad_params", {"field": "patch"})
        unknown = set(patch) - {"speaker_id", "expected_input_revision",
                                "expected_device_revision", "inputs",
                                "selected_version", "profile", "device_selection"}
        if unknown:
            raise ProjectOpsError("bad_params", {"field": ",".join(sorted(unknown))})
        speaker_id = str(patch.get("speaker_id") or session["speaker_id"])
        if speaker_id not in session["document"]["speakers"]:
            raise ProjectOpsError("speaker_unknown", {"speaker_id": speaker_id})

        if patch.get("selected_version") is not None:
            speaker = next(s for s in session["config"]["speakers"] if s["id"] == speaker_id)
            version = self._speaker_version(speaker, session["document"], session["v5_document"])
            if patch["selected_version"] != version:
                raise ProjectOpsError("version_mismatch", {"detail": f"{speaker['name']} 当前使用 {version}，请在项目制作预选菜单更改版本。"})
        inputs = patch.get("inputs")
        if inputs is not None:
            if not isinstance(inputs, dict) or set(inputs) - set(DRAFT_INPUT_KEYS):
                raise ProjectOpsError("bad_params", {"field": "inputs"})
            inputs = dict(inputs, experiment_name=self._experiment_name(speaker_id))
            name = inputs.get("experiment_name")
            if name is not None and not _valid_experiment_name(str(name)):
                raise ProjectOpsError("experiment_name_invalid",
                                      {"experiment_name": str(name)})
            ready = inputs.get("annotation_ready")
            if ready is not None and not isinstance(ready, bool):
                raise ProjectOpsError("bad_params", {"field": "annotation_ready"})
            fields = {key: copy.deepcopy(inputs[key]) for key in inputs}
            if "annotation_ready" in fields:
                fields["annotation_ready"] = bool(fields["annotation_ready"])
            try:
                session["store"].patch_speaker(
                    speaker_id, fields,
                    expected_input_revision=patch.get("expected_input_revision"))
            except DraftConflict as exc:
                raise ProjectOpsError("draft_conflict", {"detail": str(exc)})
            except DraftError as exc:
                raise ProjectOpsError("draft_invalid", {"detail": str(exc)})
            session["document"] = session["store"].load()
            session["baseline"] = copy.deepcopy(session["document"])

        profile_patch = patch.get("profile")
        if profile_patch is not None:
            if not isinstance(profile_patch, dict) or not isinstance(
                    profile_patch.get("fields"), dict):
                raise ProjectOpsError("bad_params", {"field": "profile"})
            target_version = str(profile_patch.get("version") or self._active_version())
            fields = profile_patch["fields"]
            if target_version in V5_VERSIONS:
                defaults = default_v5_profile(target_version)
                profiles = session["v5_document"]["speakers"][speaker_id].setdefault("profiles", {})
            else:
                defaults = default_profile(target_version)
                profiles = session["document"]["speakers"][speaker_id].setdefault("profiles", {})
            try:
                # 先验证再进内存档；类型不合在写盘之前抛出（原文件不动）。
                _validate_profile_fields(target_version, fields, defaults)
                profiles.setdefault(target_version, {})
                profiles[target_version].update(copy.deepcopy(fields))
            except DraftError as exc:
                raise ProjectOpsError("draft_invalid", {"detail": str(exc)})
            if target_version in V5_VERSIONS:
                self._merge_v5(session)
            else:
                self._merge_legacy(session)

        selection_patch = patch.get("device_selection")
        if selection_patch is not None:
            store = self._device_store(speaker_id)
            state = store.load()
            expected = patch.get("expected_device_revision")
            try:
                store.save(selection_patch,
                           state["revision"] if expected is None else int(expected))
            except DevicePreferenceConflict as exc:
                raise ProjectOpsError("draft_conflict", {"detail": str(exc)})
            except (OSError, ValueError) as exc:  # 含 DevicePreferenceInvalid
                raise ProjectOpsError("draft_invalid", {"detail": str(exc)})

        result = self.draft_get()
        if patch.get("selected_version") is not None and speaker_id == session["speaker_id"]:
            result["production"] = self._production_status()
        return result

    def _merge_legacy(self, session: dict) -> None:
        try:
            session["document"] = session["store"].merge_save(
                session["document"], session["baseline"])
            session["baseline"] = copy.deepcopy(session["document"])
        except DraftConflict as exc:
            raise ProjectOpsError("draft_conflict", {"detail": str(exc)})
        except DraftError as exc:
            raise ProjectOpsError("draft_invalid", {"detail": str(exc)})

    def _merge_v5(self, session: dict) -> None:
        try:
            session["v5_document"] = session["v5_store"].merge_save(
                session["v5_document"], session["v5_baseline"])
            session["v5_baseline"] = copy.deepcopy(session["v5_document"])
        except DraftConflict as exc:
            raise ProjectOpsError("draft_conflict", {"detail": str(exc)})
        except DraftError as exc:
            raise ProjectOpsError("draft_invalid", {"detail": str(exc)})

    # ------------------------------------------------------------------ 设备

    def _device_store(self, speaker_id: str | None = None) -> DevicePreferencesStore:
        session = self._require_session()
        speaker_id = speaker_id or session["speaker_id"]
        key = (str(session["path"]), speaker_id)
        if key not in self._device_stores:
            self._device_stores[key] = DevicePreferencesStore(
                session["path"], session["document"]["project_id"], speaker_id)
        return self._device_stores[key]

    def _device_state(self) -> dict:
        try:
            return self._device_store().load()
        except (OSError, ValueError) as exc:
            raise ProjectOpsError("device_preferences_invalid", {"detail": str(exc)})

    def device_inventory(self, inventory) -> dict:
        """会话级设备库存注入（M2 客户端驱动；M4.5 起由服务探测回填，本 op 保留
        给测试与无探测期的显式注入）。

        fingerprint 未变化时 changed=false；库存更新本身不触发训练输入检查。
        """
        if not isinstance(inventory, dict) or not isinstance(inventory.get("devices"), list):
            raise ProjectOpsError("bad_params", {"field": "inventory"})
        fingerprint = inventory.get("fingerprint")
        if fingerprint is not None and not isinstance(fingerprint, str):
            raise ProjectOpsError("bad_params", {"field": "inventory.fingerprint"})
        changed = (self._device_inventory is None
                   or self._device_inventory.get("fingerprint") != fingerprint)
        self._device_inventory = inventory
        return {"applied": True, "changed": changed}

    # --------------------------------------------------- M4.5 服务侧设备探测

    def set_device_probe(self, probe) -> None:
        """测试注入：给一个 DeviceProbe(runner=…) 替身（不走 QProcess）。"""
        self._probe_injected = probe

    def _training_busy(self) -> bool:
        """有训练/预处理任务在跑时不探测（探测会 import torch，与训练抢显存）。"""
        manager = getattr(self, "task_manager", None)
        if manager is None or not hasattr(manager, "records"):
            return False
        rows = None
        try:
            rows = manager.records()
        except TypeError:
            # 真实 TaskManager 的 records 需要 (project_path, speaker_id)。
            try:
                session = self.session or {}
                rows = manager.records(str(session.get("path", "")),
                                       str(session.get("speaker_id", "")))
            except Exception:
                return False
        except Exception:
            return False
        try:
            for record in rows or ():
                state = str(getattr(record.status, "value", record.status))
                if state in ("preflighting", "running", "cancelling"):
                    return True
        except (AttributeError, TypeError):
            return False
        return False

    def _device_probe(self):
        if self._probe is None:
            from voicepack_service.device_probe import DeviceProbe

            probe = self._probe_injected or DeviceProbe(busy_check=self._training_busy)
            probe.completed.connect(self._on_device_probed)
            self._probe = probe
            self.task_manager.device_inventory_provider = probe.cached_inventory
        return self._probe

    def device_refresh(self, version=None, force=True) -> dict:
        """`train.device.refresh`：发起/复用一次真实探测，结果通过
        `train.device.inventory` 事件回推（inventory 或 error）。"""
        self._require_session()
        target = str(version or self._active_version())
        result = self._device_probe().request(target, force=bool(force))
        if result.get("state") == "unavailable":
            raise ProjectOpsError("device_probe_unavailable",
                                  {"detail": result.get("error", "")})
        return result

    def cancel_probe(self) -> None:
        """服务收尾：杀掉还在跑的探测进程（不留孤儿）。"""
        if self._probe is not None:
            self._probe.cancel_all()

    def _on_device_probed(self, key, version, inventory, error) -> None:
        """探测收尾：成功则落库存并推送事件，失败只推错误（库存不动）。"""
        payload = {"key": str(key), "version": str(version)}
        if error or not isinstance(inventory, dict) or not inventory.get("devices"):
            payload.update(state="failed", inventory={},
                           code="device_probe_failed", detail=str(error or "设备检测返回空结果"))
            self._emit("train.device.inventory", payload)
            return
        previous = self._device_inventory or {}
        changed = previous.get("fingerprint") != inventory.get("fingerprint")
        self._device_inventory = dict(inventory)
        payload.update(state="ready", inventory=dict(inventory), changed=bool(changed))
        self._emit("train.device.inventory", payload)

    def _effective_cpu(self) -> bool:
        return self._device_state()["selection"]["mode"] == "cpu"

    def _request_values(self) -> dict:
        selection = self._device_state()["selection"]
        if self._effective_cpu():
            device = "cpu"
        elif selection["mode"] == "cuda" and selection.get("cuda_index") is not None:
            device = "cuda:" + str(selection["cuda_index"])
        else:
            device = "cuda:0"
        return {"device_selection": selection, "device": device}

    def _device_gate(self, kind: str, version: str) -> dict | None:
        """设备门的结构化判定（页面 gate_reason 的消息码版，不含 Widgets 状态）。"""
        state = self._device_state()
        if state.get("requires_confirmation"):
            return {"code": "device_migration_confirmation",
                    "params": {"detail": str(state.get("migration_note") or "")}}
        inventory = self._device_inventory or {}
        selection = state["selection"]
        if selection["mode"] == "cuda":
            card = next((row for row in inventory.get("devices", [])
                         if row.get("device_id") == selection.get("device_id")), None)
            if not card or card.get("verified") is not True:
                return {"code": "device_not_verified",
                        "params": {"device_id": str(selection.get("device_id") or "")}}
        elif selection["mode"] == "auto" and not inventory:
            return {"code": "device_inventory_missing", "params": {}}
        if self._effective_cpu() and inventory.get("cpu_verified") is False:
            return {"code": "device_cpu_unverified", "params": {}}
        if (self._effective_cpu() and kind == "sovits_train"
                and version not in _CPU_BATCH_EXEMPT_VERSIONS
                and inventory.get("gloo_available") is False):
            return {"code": "device_gloo_missing", "params": {}}
        return None

    def _device_projection(self) -> dict:
        state = self._device_state()
        gate = self._device_gate("sovits_train", self._active_version())
        return {"selection": state["selection"], "revision": int(state["revision"]),
                "requires_confirmation": bool(state.get("requires_confirmation")),
                "effective_cpu": self._effective_cpu(),
                "gate": gate}

    def _batch_hint(self, version: str) -> dict:
        """自动批大小投影：只依赖所选卡**总量**（free_bytes 不得影响），

        手填值原样保留（manual），容量归档只在距上一个 8 GiB 档 ≤256 MiB 时
        发 capacity_tolerance_256mib（页面 _update_batch_hint 的消息码版）。
        """
        saved = self._saved_profile(version) or {}
        manual = {"batch_sovits": saved.get("batch_sovits"),
                  "batch_gpt": saved.get("batch_gpt")}
        inventory = self._device_inventory or {}
        try:
            if not inventory:
                raise ValueError("inventory missing")
            device = resolve_device(self._device_state()["selection"], inventory)
            runtime = {"resolved_device": device}
            sovits = effective_batch({"batch_sovits": None}, "batch_sovits", runtime, version)
            gpt = effective_batch({"batch_gpt": None}, "batch_gpt", runtime, version)
            total = device.get("total_bytes", 0)
            capacity = training_capacity_bytes(total)
            if device.get("mode") == "cpu" or not capacity:
                label = {"code": "cpu_or_unknown_vram", "params": {}}
            else:
                label = {"code": "selected_card_gib",
                         "params": {"gib": round(total / 1024 ** 3, 2)}}
            note = None
            if device.get("mode") == "cuda" and capacity != total:
                note = {"code": "capacity_tolerance_256mib",
                        "params": {"measured_bytes": int(total),
                                   "tier_bytes": int(capacity),
                                   "tier_gib": round(capacity / 1024 ** 3, 2)}}
            return {"sovits": sovits, "gpt": gpt, "capacity_bytes": int(capacity),
                    "capacity_note": note, "label": label, "manual": manual}
        except (OSError, ValueError, KeyError, TypeError):
            return {"sovits": None, "gpt": None, "capacity_bytes": 0,
                    "capacity_note": None,
                    "label": {"code": "inventory_missing", "params": {}},
                    "manual": manual}

    # ------------------------------------------------------------------ 请求合成

    def _request_payload(self, kind: str, version: str | None,
                         dataset_id: str | None) -> dict:
        """训练页 `_payload(kind)` 的服务侧同构（draft 已保存值 + 会话设备态）。"""
        session = self._require_session()
        if kind not in TRAINING_KINDS:
            raise ProjectOpsError("bad_params", {"field": "kind"})
        active = self._active_version()
        if version and version != active:
            name = next(s["name"] for s in session["config"]["speakers"] if s["id"] == session["speaker_id"])
            raise ProjectOpsError("version_mismatch", {"detail": f"{name} 已选择 {active}，本次训练请求为 {version}。",
                                                       "speaker_id": session["speaker_id"], "selected": active, "requested": version})
        version = active
        if version not in KNOWN_VERSIONS:
            raise ProjectOpsError("draft_invalid", {"detail": "不支持的 GSV 版本：" + version})
        saved = self._speaker_row()
        dataset_id = "" if dataset_id is None else str(dataset_id)
        if kind == "dataset_all":
            dataset_id = ""
        elif kind == "dataset_1a":
            # 1A 正常起新数据集；只有已选数据集缺 1A 且 1B 已验证时才并入。
            try:
                base = speaker_path(session["path"], session["speaker_id"], "formatted") / version
                path = dataset_directory(base, dataset_id) / "manifest.json" if dataset_id else None
                stages = json.loads(path.read_text(encoding="utf-8"))["stages"] if dataset_id else {}
            except (OSError, ValueError, KeyError):
                stages = {}
            if not stages.get("1b", {}).get("validated") or stages.get("1a", {}).get("validated"):
                dataset_id = ""
        profile = self._profile(version)
        from voicepack_backend.bundles import resolve_bundle

        try:
            bundle = resolve_bundle(version)
        except (OSError, ValueError) as exc:
            # 原生来源可声明早期版本。只有解析失败才按已退役版本提示。
            reason = version_unavailable_reason(version)
            if reason:
                raise ProjectOpsError("version_unavailable", {"detail": reason, "gsv_version": version}) from exc
            raise ProjectOpsError("local_gsv_required", {"detail": str(exc)}) from exc
        if kind == "gpt_train":
            profile = dict(profile, gpt_precision=self._gpt_precision(version, profile.get("gpt_precision"),
                                                                      bundle.local_source))
        return {
            "protocol_version": 1, "kind": kind,
            "project_id": session["document"]["project_id"],
            "project_path": str(session["path"]),
            "speaker_id": session["speaker_id"], "gsv_version": version,
            "inputs": {"gsv_root": str(bundle.shared_root),
                       "local_gsv_source": bundle.local_source,
                       "audio_dir": str(saved.get("audio_dir") or ""),
                       "list_path": str(saved.get("list_path") or "")},
            "parameters": {**self._resolved_models(version, profile, bundle),
                           "experiment_name": self._experiment_name(),
                           **self._request_values(),
                           "is_half": False if self._effective_cpu() else profile.get("is_half", True)},
            "dataset_id": dataset_id,
            "backend_bundle_id": "official-v5-a3035089" if version in V5_VERSIONS else "legacy-20250604",
        }

    # ------------------------------------------------------------------ 检查

    def check_start(self, version: str | None = None,
                    dataset_id: str | None = None) -> dict:
        """Compatibility for older frontends; starting a page check no longer does I/O."""
        self._require_session()
        return {"generation": 0, "state": "disabled", "partial": {}}

    def check_status(self) -> dict:
        self._require_session()
        return {"production": self._production_status(),
                "generation": 0, "job_active": False, "results": {}, "annotation": None}

    # ------------------------------------------------------------------ 任务提交

    def _require_session_record(self, task_id: str):
        session = self._require_session()
        record = self.task_manager.get(str(task_id or ""))
        if record is None:
            raise ProjectOpsError("task_not_found", {"task_id": str(task_id)})
        if (Path(record.request.project_path).resolve() != session["path"]
                or record.request.speaker_id != session["speaker_id"]):
            raise ProjectOpsError("task_not_found", {"task_id": str(task_id)})
        return record

    @staticmethod
    def _check_historical_gpt_precision(record):
        params = record.request.parameters
        precision = params.get("gpt_precision") or ("16-mixed" if params.get("is_half", True) else "32")
        selection = record.request.device_selection or params.get("device_selection", {})
        cpu = (selection.get("mode") == "cpu" or params.get("device") == "cpu"
               or (record.result_data or {}).get("resolved_device", {}).get("mode") == "cpu")
        if precision == "16-mixed" and not cpu:
            raise ProjectOpsError("submit_rejected", {"detail": "此 GPT 历史任务使用 FP16。请选 BF16 或 FP32 新建训练。"})

    @staticmethod
    def _bind_dataset(payload):
        from voicepack_backend.preflight import matching_datasets, read_samples, required_dataset_stages

        kind = payload["kind"]
        required = required_dataset_stages(kind)
        # Standalone 1B can start fresh or continue a single pending 1A.
        joining = kind == "dataset_1b" and not payload["dataset_id"]
        if not required and not joining:
            return
        inputs = payload["inputs"]
        samples = read_samples(inputs["list_path"], inputs["audio_dir"], payload["gsv_version"],
                               require_audio=kind.startswith("dataset_"))
        problems = []
        ids = [manifest["dataset_id"] for _, manifest in matching_datasets(
            payload, samples, ("1a",) if joining else required, problems)
            if not joining or not manifest["stages"].get("1b", {}).get("validated")]
        if not ids and joining:
            return
        if not ids:
            hint = ("所选数据集已失效，请重新选择。" if payload["dataset_id"] else
                    "未找到与当前说话人、版本和标注匹配的数据集。")
            raise ValueError(hint + (problems[0] if problems else
                             "请先完成 " + " / ".join(required).upper() + " 并验证产物。"))
        if len(ids) > 1:
            raise ProjectOpsError("submit_rejected", {"detail": "存在多份已验证的数据集，请选择本次使用的版本。",
                                                       "dataset_choices": ids})
        payload["dataset_id"] = ids[0]

    def task_submit(self, kind: str, version: str | None = None,
                    dataset_id: str | None = None,
                    confirm_fp16: bool = False) -> dict:
        session = self._require_session()
        version = str(version or self._active_version())
        payload = self._request_payload(kind, version, dataset_id)
        if kind in ("sovits_train", "gpt_train"):
            from voicepack_backend.training_weights import freeze_weight_policy
            total_key = "sovits_epochs" if kind == "sovits_train" else "gpt_epochs"
            frequency_key = "sovits_save_every" if kind == "sovits_train" else "gpt_save_every"
            policy = freeze_weight_policy(self._weight_policy(), int(payload["parameters"][total_key]),
                                          int(payload["parameters"][frequency_key]))
            if policy is not None:
                payload["parameters"]["weight_save_policy"] = policy
        precision = payload["parameters"].get("gpt_precision")
        try:
            self._bind_dataset(payload)
            request = TaskRequest.from_dict(payload)
            task_id = self.task_manager.submit(request)
        except ProjectOpsError:
            raise
        except (OSError, ValueError, RuntimeError) as exc:
            raise ProjectOpsError("submit_rejected", {"detail": str(exc)})
        record = self.task_manager.get(task_id)
        return {"task_id": task_id,
                "request_path": str(record.request_path),
                "frozen": {"kind": kind, "gsv_version": version,
                           "speaker_id": session["speaker_id"],
                           "experiment_name": payload["parameters"]["experiment_name"],
                           "gpt_precision": precision,
                           "dataset_id": payload["dataset_id"],
                           "device": payload["parameters"]["device"]}}

    def task_cancel(self, task_id: str) -> dict:
        record = self._require_session_record(task_id)
        active = _status_value(record.status) in {"queued", "preflighting", "running"}
        if not active:
            return {"cancelled": False, "reason_code": "task_not_active"}
        self.task_manager.cancel(record.task_id)
        return {"cancelled": True}

    def task_retry(self, task_id: str, confirm_fp16: bool = False) -> dict:
        record = self._require_session_record(task_id)
        kind = _status_value(record.request.kind)
        if kind == "inference" and _is_multi_item_inference(record):
            raise ProjectOpsError("retry_multi_item_forbidden", {"task_id": record.task_id})
        if kind == "gpt_train":
            self._check_historical_gpt_precision(record)
        try:
            if kind in ("sovits_train", "gpt_train", "dataset_1c") and not record.request.dataset_id:
                # A pre-fix request can be missing the ID. Resolve against the frozen
                # annotation, never the speaker now displayed by the window.
                payload = record.request.to_dict()
                try:
                    self._bind_dataset(payload)
                except ProjectOpsError as exc:
                    raise ValueError("此历史任务有多份匹配数据集，请在对应节点选择数据集后重新提交。") from exc
                new_id = self.task_manager.retry(record.task_id, dataset_id=payload["dataset_id"])
            else:
                new_id = self.task_manager.retry(record.task_id)
        except (OSError, ValueError, RuntimeError) as exc:
            raise ProjectOpsError("submit_rejected", {"detail": str(exc)})
        new_record = self.task_manager.get(new_id)
        return {"task_id": new_id, "retry_of": record.task_id,
                "request_path": str(new_record.request_path)}

    def task_reverify(self, task_id: str) -> dict:
        record = self._require_session_record(task_id)
        try:
            self.task_manager.reverify(record.task_id)
        except (OSError, ValueError, RuntimeError) as exc:
            raise ProjectOpsError("submit_rejected", {"detail": str(exc)}) from exc
        return {"task_id": record.task_id, "request_path": str(record.request_path)}

    def task_resume(self, task_id: str, epochs: int | None = None) -> dict:
        record = self._require_session_record(task_id)
        kind = _status_value(record.request.kind)
        if kind not in ("sovits_train", "gpt_train"):
            raise ProjectOpsError("resume_not_supported", {"task_id": record.task_id,
                                                            "kind": kind})
        if kind == "gpt_train":
            self._check_historical_gpt_precision(record)
        version = str(record.request.gsv_version)
        if version != self._active_version():
            raise ProjectOpsError("version_mismatch",
                                  {"gsv_version": version,
                                   "selected": self._active_version()})
        key = "sovits_epochs" if kind == "sovits_train" else "gpt_epochs"
        if epochs is None:
            epochs = int(self._profile(version).get(key) or 0)
        if type(epochs) is not int or epochs < 1:
            raise ProjectOpsError("bad_params", {"field": "epochs"})
        try:
            new_id = self.task_manager.resume(record.task_id, parameters={key: epochs})
        except (OSError, ValueError, RuntimeError) as exc:
            raise ProjectOpsError("submit_rejected", {"detail": str(exc)})
        new_record = self.task_manager.get(new_id)
        return {"task_id": new_id, "resume_of": record.task_id,
                "request_path": str(new_record.request_path),
                "epochs": epochs}

    # ------------------------------------------------------------------ 损失

    def _loss_log_path(self, record) -> tuple[Path | None, str]:
        """页面 _loss_log_path 的服务侧同构；回 source 码（train.log/worker.log）。"""
        evidence = record.task_dir / "training_evidence" / "rank-0.jsonl"
        if evidence.is_file():
            return evidence, "training_evidence/rank-0.jsonl"
        version = record.request.gsv_version
        if _status_value(record.request.kind) == "gpt_train":
            return record.task_dir / "worker.log", "worker.log"
        candidates = []
        model = (record.result_data or {}).get("model_dir")
        if not model:
            # 两个目录键只在 worker 发过 run.json 事件后才写进 result_data；老记录、
            # 事件丢失或在写盘前被取消的任务都会缺。此前直接退回 task_dir/train.log，
            # 而 GSV 训练脚本从不往那里写 → monitor 恒 ready=False，页面永远
            # 「等待损失日志…」。按 gsv_task_manager 发布 model_dir 的同一公式回推；
            # speaker_path 要读项目描述符，记录残缺时让它静默退回原路径，不能顶掉整个 op。
            try:
                base = speaker_path(record.request.project_path, record.request.speaker_id, "training") / version
                model = str(training_directory(base, record.task_id))
            except (OSError, ValueError, KeyError):
                model = None
        if model:
            # The formatted dataset can be reused by other tasks; only this run owns its checkpoints.
            candidates.append((Path(model) / "checkpoints" / "train.log", "train.log"))
            candidates.append((Path(model) / "train.log", "train.log"))
            candidates.append((Path(model) / ("logs_s2_%s" % version) / "train.log", "train.log"))
        for path, source in candidates:
            if path.is_file():
                return path, source
        if record.task_dir.joinpath("worker.log").is_file():
            return record.task_dir / "worker.log", "worker.log"
        return (candidates[0][0] if candidates else record.task_dir / "train.log"), \
            (candidates[0][1] if candidates else "train.log")

    def loss_get(self, task_id: str, cursor=None) -> dict:
        record = self._require_session_record(task_id)
        kind = _status_value(record.request.kind)
        if kind not in ("sovits_train", "gpt_train"):
            return {"placeholder_code": "not_a_training_task", "polling": False,
                    "series": {}, "series_names": [], "source": "", "records": [],
                    "epochs": [], "steps": [], "ready": False, "latest": None}
        polling = _status_value(record.status) in ACTIVE_STATUSES
        monitor = self._loss_monitor(record, kind)
        snapshot = monitor.snapshot(cursor)
        snapshot["progress_info"] = self._progress_info(record, monitor)
        snapshot["log_path"] = str(record.log_path)
        snapshot["mode"] = (record.request.parameters.get("weight_save_policy") or {}).get("mode", "legacy")
        snapshot.update(polling=polling, placeholder_code=("" if snapshot["ready"] else
                        "loss_read_failed" if snapshot["error"] else
                        "waiting_for_loss" if polling else "no_history_loss"))
        return snapshot

    def _loss_monitor(self, record, kind):
        evidence_path, _source = self._loss_log_path(record)
        model_dir = (record.result_data or {}).get("model_dir")
        if not model_dir:
            base = speaker_path(record.request.project_path, record.request.speaker_id, "training") / record.request.gsv_version
            model_dir = training_directory(base, record.task_id)
        path = Path(model_dir) / "checkpoints"
        reader_id, monitor = self._chart_readers.get(kind, (None, None))
        if reader_id != record.task_id or monitor.path != path:
            monitor = TensorBoardLossMonitor()
            self._chart_readers[kind] = record.task_id, monitor
            monitor.configure(kind, str(record.request.gsv_version), path, evidence_path,
                              self._history_evidence.pop(kind, None))
        else:
            monitor.poll_to_end(evidence_path)
        return monitor

    def _epoch_monitor(self, record, kind):
        path = self._loss_log_path(record)[0]
        task_id, monitor = self._chart_readers.get(kind, (None, None))
        if task_id == record.task_id:
            monitor.read_epochs(kind, record.request.gsv_version, path)
            return monitor
        reader = self._history_evidence.get(kind)
        if reader is None or reader.path != path:
            reader = self._history_evidence[kind] = TrainingLossMonitor()
            reader.configure(kind, record.request.gsv_version, path)
        else:
            reader.poll_to_end()
        return reader

    def _epoch_records(self, record, kind):
        if kind == "gpt_train":
            return self._loss_monitor(record, kind).weight_records()
        return self._epoch_monitor(record, kind).records()

    def _weight_policy(self):
        from voicepack_backend.app_settings import AppSettingsStore, AppSettingsError
        try:
            return AppSettingsStore().load().get("training_weight_policy")
        except AppSettingsError as exc:
            raise ProjectOpsError("draft_invalid", {"detail": str(exc)}) from exc

    def _progress_info(self, record, monitor=None):
        kind, status = _status_value(record.request.kind), _status_value(record.status)
        result = {"kind": kind, "stages": []}
        if kind in ("sovits_train", "gpt_train"):
            if monitor is None:
                monitor = self._epoch_monitor(record, kind)
            key = "sovits_epochs" if kind == "sovits_train" else "gpt_epochs"
            total = int(record.request.parameters.get(key) or 0)
            completed_ids = sorted(monitor.completed_epochs)
            completed = max(completed_ids, default=0)
            evidence = record.result_data or {}
            run = Path(evidence.get("model_dir") or "")
            if run.parent.name == "t" and run.name.isdecimal():
                result["display_id"] = "T-" + run.name
            if evidence.get("validated") and evidence.get("completed_epochs"):
                completed = int(evidence["completed_epochs"])
                completed_ids = list(range(1, completed + 1))
            result.update(total_epochs=total, completed_epochs=completed,
                          completed_epoch_ids=completed_ids)
            if total > 0:
                result["fraction"] = min(1., completed / total)
                if status == "running" and record.stage == kind and record.progress is not None:
                    result["fraction"] = min(1., max(result["fraction"], record.progress))
        elif kind.startswith("dataset_"):
            dataset_id = str((record.result_data or {}).get("dataset_id") or record.request.dataset_id or "")
            stages = {}
            if dataset_id:
                base = speaker_path(record.request.project_path, record.request.speaker_id, "formatted") / record.request.gsv_version
                path = dataset_directory(base, dataset_id) / "manifest.json"
                if path.is_file():
                    try:
                        stages = json.loads(path.read_text(encoding="utf-8")).get("stages", {})
                    except (OSError, ValueError):
                        stages = {}
            for key in ("1a", "1b", "1c"):
                state = "done" if stages.get(key, {}).get("validated") else "pending"
                if state != "done" and record.stage == key:
                    state = "running" if status in ACTIVE_STATUSES else status
                result["stages"].append({"key": key, "state": state})
        return result

    def _protected_weight_paths(self, record):
        from voicepack_backend.inference import list_pairs
        from voicepack_backend.synthesis_draft import selected_model_paths
        paths = selected_model_paths(record.request.project_path, record.request.project_id,
                                     record.request.speaker_id)
        for pair in list_pairs(record.request.project_path, record.request.speaker_id):
            for key in ("sovits_export", "gpt_export"):
                if pair.get(key):
                    paths.append(pair[key])
        for referenced in self.task_manager.records(record.request.project_path):
            for key in ("sovits_export", "gpt_export"):
                if referenced.request.inputs.get(key):
                    paths.append(referenced.request.inputs[key])
        return paths

    def weights_get(self, task_id):
        from voicepack_backend.training_weights import candidate_inventory
        record = self._require_session_record(task_id)
        kind = _status_value(record.request.kind)
        if kind not in ("sovits_train", "gpt_train"):
            return {"task_id": task_id, "rows": [], "can_filter": False, "mode": "legacy"}
        epoch_records = self._epoch_records(record, kind)
        metric = "total_loss" if kind == "gpt_train" else "g"
        ranks = {row["epoch"]: row for row in rank_epoch_stability(epoch_records, metric)}
        records = {row["epoch"]: row for row in epoch_records}
        candidates = candidate_inventory(record.request.to_dict(record.task_id), record.task_dir, record.result_data or {})
        protected = {os.path.normcase(str(Path(path).resolve())) for path in self._protected_weight_paths(record)}
        rows = []
        for candidate in candidates:
            epoch = candidate["epoch"]
            score = ranks.get(epoch, {})
            point = records.get(epoch, {})
            rows.append({**candidate, "saved": bool(candidate["exists"]),
                         "protected": candidate["protected"] or os.path.normcase(str(Path(candidate["path"]).resolve())) in protected,
                         "global_step": point.get("global_step", candidate.get("global_step")), "loss": score.get("loss"),
                         "stability": score.get("range"), "rank": score.get("rank")})
        represented = {row["epoch"] for row in rows}
        for epoch, point in records.items():
            if epoch in represented:
                continue
            score = ranks.get(epoch, {})
            rows.append({"id": "", "epoch": epoch, "global_step": point.get("global_step"),
                         "loss": score.get("loss"), "stability": score.get("range"), "rank": score.get("rank"),
                         "path": "", "exists": False, "saved": False, "protected": False})
        mode = (record.request.parameters.get("weight_save_policy") or {}).get("mode", "legacy")
        status = _status_value(record.status)
        if status == "succeeded":
            rows.sort(key=lambda row: (row["stability"] is None, row["stability"] or 0, row["epoch"], row["id"]))
        else:
            rows.sort(key=lambda row: row["epoch"])
        return {"task_id": task_id, "mode": mode, "rows": rows, "metric": metric,
                "status": status, "can_filter": mode == "manual" and status == "succeeded"
                and bool((record.result_data or {}).get("validated"))}

    def weights_retain(self, task_id, keep_ids, confirm_permanent_delete=False, *, finished=None):
        from voicepack_backend.project_access import project_write_scope
        from voicepack_backend.training_weights import retain_candidates
        record = self._require_session_record(task_id)
        if (_status_value(record.status) != "succeeded" or not (record.result_data or {}).get("validated")
                or (record.request.parameters.get("weight_save_policy") or {}).get("mode") != "manual"):
            raise ProjectOpsError("bad_params", {"field": "weight_save_policy"})

        def after_copy(error):
            try:
                if error:
                    raise ProjectOpsError("weights_retention_failed", {"detail": error})
                self._require_session_record(task_id)
                response = commit()
            except ProjectOpsError as exc:
                finished(None, exc)
            else:
                finished(response, None)

        def publish(keep):
            return self.task_manager.publish_gsv_weights(record, keep, on_complete=after_copy)

        def commit(defer=None):
            try:
                with project_write_scope(record.request.project_path):
                    receipt = retain_candidates(record.request.to_dict(record.task_id), record.task_dir,
                                                record.result_data or {}, keep_ids,
                                                protected_paths=self._protected_weight_paths(record),
                                                confirm_permanent_delete=confirm_permanent_delete,
                                                defer_for_copy=defer)
            except (OSError, ValueError) as exc:
                raise ProjectOpsError("weights_retention_failed", {"detail": str(exc)})
            if receipt is None:
                return None
            if receipt["deleted"]:
                self._on_record_changed(task_id)
            return {**self.weights_get(task_id), "retention": receipt}

        local = record.request.inputs.get("local_gsv_source")
        response = commit(publish if local and finished else None)
        if local and response and not response["retention"]["deleted"]:
            self.task_manager.publish_gsv_weights(record, set(keep_ids))
        return response

    # ------------------------------------------------------------------ 快照

    def _datasets(self, version: str) -> dict:
        session = self._require_session()
        root = speaker_path(session["path"], session["speaker_id"], "formatted") / version
        items = []
        if root.is_dir():
            for directory in iter_dataset_dirs(root):
                manifest = directory / "manifest.json"
                try:
                    data = json.loads(manifest.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                stages = data.get("stages", {}) if isinstance(data, dict) else {}
                items.append({
                    "id": data.get("dataset_id") or directory.name,
                    "mtime": manifest.stat().st_mtime,
                    "stages": [str(key) for key in stages],
                })
        items.sort(key=lambda item: item["mtime"], reverse=True)
        return {"items": items[:DATASET_LIMIT], "count": len(items),
                "truncated": len(items) > DATASET_LIMIT}

    @staticmethod
    def _resolved_models(version, profile, bundle):
        values = resolve_models(profile, shared_root=bundle.shared_root)
        source = bundle.local_source or {}
        if source.get("adapter") == "native":
            defaults = default_v5_profile(version) if version in V5_VERSIONS else default_profile(version)
            for key, configured in source.get("native_models", {}).get(version, {}).items():
                if key in defaults and profile.get(key) == defaults[key]:
                    values[key] = configured
        return values

    def _pretrained(self, version: str, profile: dict) -> dict:
        from voicepack_backend.bundles import resolve_bundle

        try:
            bundle = resolve_bundle(version)
            root = bundle.shared_root
            paths = self._resolved_models(version, profile, bundle)
        except (OSError, ValueError) as exc:
            return {"gsv_root": "", "gsv_root_exists": False, "entries": {}, "detail": str(exc)}
        entries = {}
        for key in ("pretrained_g", "pretrained_d", "pretrained_gpt", "bert_path", "ssl_path"):
            value = str(paths.get(key) or "")
            state = {"path": value, "exists": False, "error": ""}
            if value:
                try:
                    state["path"] = str(paths[key])
                    state["exists"] = Path(paths[key]).exists()
                except ValueError as exc:
                    state["error"] = str(exc)
            entries[key] = state
        return {"gsv_root": str(root), "gsv_root_exists": Path(root).is_dir(), "entries": entries}

    def _model_draft(self):
        from voicepack_backend.synthesis_draft import AudioDraftStore

        session = self._require_session()
        return AudioDraftStore(session["path"], session["document"]["project_id"], session["speaker_id"])

    def _external_model_configuration(self, version, settings=None, *, resolve_follow=False):
        from voicepack_backend.inference import external_model_configuration

        if settings is None:
            settings, _revision = self._model_draft().load()
        versions = settings.get("external_models")
        record = versions.get(version) if isinstance(versions, dict) else None
        if resolve_follow and isinstance(record, dict) and "follow_source" in record:
            from voicepack_backend.speaker_reuse import read_source

            source = record["follow_source"]
            try:
                origin = read_source(source["path"], source["project_id"], source["speaker_id"], include_cards=False)
                if origin["version"] != version:
                    raise ValueError("来源当前为 %s，目标说话人为 %s。" % (origin["version"] or "未设版本", version))
                pair = origin["pair"]
                if not origin["model_configured"] or not pair:
                    raise ValueError(origin.get("model_error") or "来源尚未保存可用的 GPT 和 SoVITS 组合。")
                detected = pair["external_sovits"]
                return {**pair, "configured": True, "ready": True, "error_detail": "",
                        "detected_version": detected["detected_version"], "weight_type": detected["weight_type"],
                        "base_path": (detected.get("base") or {}).get("path", "")}
            except (OSError, ValueError, KeyError, TypeError) as exc:
                return {"configured": True, "ready": False, "gpt_path": record.get("gpt_path", ""),
                        "sovits_path": record.get("sovits_path", ""),
                        "error_detail": f"跟随来源模型失败：{exc} 已保留导入时的模型配置，可手动保存以解除跟随。"}
        return external_model_configuration(settings, version, self._experiment_name())

    def _production_status(self, *, resolve_follow=False, external=None) -> dict:
        from voicepack_backend.inference import has_trained_pair

        session = self._require_session()
        project = session["path"]
        speaker = session["speaker_id"]
        version = self._active_version()
        project_id = session["document"]["project_id"]
        status = {"path": str(project), "speaker_id": speaker, "version": version, "ready": False}
        try:
            if external is None:
                external = self._external_model_configuration(version, resolve_follow=resolve_follow)
            if external["configured"]:
                status.update(ready=not external["error_detail"], model_source="external",
                              error_detail=external["error_detail"])
            else:
                status["ready"] = has_trained_pair(project, project_id, speaker, version)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            # An unreadable selection or index cannot unlock production or prevent training from opening.
            pass
        return status

    def snapshot(self) -> dict:
        session = self._require_session()
        config = session["config"]
        saved = self._speaker_row()
        version = self._active_version()
        profile = self._profile(version)
        speaker_config = next((row for row in config["speakers"]
                               if row["id"] == session["speaker_id"]), {})
        tasks = self._task_summaries(self._records())
        choices = self.project_ops.tts_options()["versions"]
        return {
            "path": str(session["path"]),
            "project": {
                "project_id": session["document"]["project_id"],
                "name": str(config.get("name") or ""),
                "category": str(config.get("category") or ""),
                "language": str(config.get("language") or ""),
                "workflow": str(config.get("workflow") or ""),
            },
            "speakers": [{"id": row["id"], "name": row["name"]} for row in config["speakers"]],
            "speaker_id": session["speaker_id"],
            "version": {
                "selected": version,
                "available": choices,
                "unavailable_reason": ("" if not version or version in choices else
                                       f"所选本地 GPT-SoVITS 尚未确认可执行 {version} 任务。"),
            },
            "has_draft": session["store"].path.exists(),
            "production": self._production_status(),
            "annotation": {
                "audio_dir": str(saved.get("audio_dir") or ""),
                "list_path": str(saved.get("list_path") or ""),
                "ready": bool(saved.get("annotation_ready")),
                "input_revision": int(saved.get("input_revision") or 0),
                "asr_metadata_path": str(saved.get("asr_metadata_path") or ""),
                "asr_candidate": bool(saved.get("asr_candidate_revision")),
            },
            "profile": {key: _profile_scalar(profile.get(key)) for key in PROFILE_KEYS},
            "datasets": self._datasets(version),
            "pretrained": self._pretrained(version, profile),
            "paths": {
                "dataset_path": str(speaker_config.get("dataset_path") or ""),
                "models_path": str(speaker_config.get("models_path") or ""),
                "draft_file": str(session["store"].path),
            },
            "tasks": tasks,
            # 页面切换语义：服务侧固定回 0，客户端据此复位阶段页（复刻
            # test_pipeline_nav 的「换项目/换说话人回到第一段」可观察部分）。
            "stage": 0,
        }

    # ------------------------------------------------------------------ 任务

    def _records(self) -> list:
        session = self._require_session()
        records = self.task_manager.records(session["path"], session["speaker_id"])
        project_id = session["config"]["project_id"]
        return [record for record in records if record.request.project_id == project_id]

    def _task_summaries(self, records: list) -> dict:
        items = []
        for record in records[:TASK_LIMIT]:
            kind = _status_value(record.request.kind)
            items.append({
                "task_id": record.task_id,
                "kind": kind,
                "gsv_version": str(getattr(record.request, "gsv_version", "") or ""),
                "status": _status_value(record.status),
                "stage": str(record.stage or ""),
                "progress": asr_task_summary(record)["progress"] if kind == "asr" else record.progress,
                "error_present": bool(record.error),
                "outputs_count": len(record.outputs),
                "active": _status_value(record.status) in {
                    "queued", "preflighting", "running", "cancelling"},
                "updated_at": str(record.updated_at or ""),
            })
        # A long history of inference tasks may push the last training run beyond the visible task list.
        charts = {}
        weights = {}
        current = {}
        for record in records:
            kind = _status_value(record.request.kind)
            if kind not in ("gpt_train", "sovits_train"):
                continue
            version = str(record.request.gsv_version)
            status = _status_value(record.status)
            kinds = charts.setdefault(version, {})
            order = training_order(status, record.created_at, record.retry_of, record.updated_at)
            if order > current.get((version, kind), ()):
                current[version, kind] = order
                kinds[kind] = {"task_id": record.task_id, "status": status, "active": status in ACTIVE_STATUSES,
                               "stage": str(record.stage or ""),
                               "validated": bool((record.result_data or {}).get("validated")),
                               "completed_epochs": (record.result_data or {}).get("completed_epochs"),
                               "total_epochs": record.request.parameters.get(kind.removesuffix("_train") + "_epochs"),
                               "priority": order[0]}
                # Never offer a previous manual run's cleanup on a newer task.
                if status == "succeeded" and (record.result_data or {}).get("validated"):
                    weights.setdefault(version, {})[kind] = record.task_id
                elif version in weights:
                    weights[version].pop(kind, None)
        return {"items": items, "count": len(records), "truncated": len(records) > TASK_LIMIT,
                "loss_tasks": charts, "weight_tasks": weights}

    def task_list(self) -> dict:
        return self._task_summaries(self._records())

    def task_detail(self, task_id: str) -> dict:
        session = self._require_session()
        record = self._require_session_record(task_id)
        stats = record.result_data.get("stats") if isinstance(record.result_data, dict) else None
        log_path = record.log_path
        log_size = log_path.stat().st_size if log_path.exists() else 0
        status = _status_value(record.status)
        kind = _status_value(record.request.kind)
        multi_synthesis = (kind == "inference"
                           and _is_multi_item_inference(record))
        executable = kind == "asr" or record.request.gsv_version in (
            "v2ProPlus", "v4", "v5dev", "v5turbo")
        return {
            "task_id": record.task_id,
            "kind": kind,
            "gsv_version": str(getattr(record.request, "gsv_version", "") or ""),
            "status": status,
            "stage": str(record.stage or ""),
            "message": str(record.message or ""),
            "progress": asr_task_summary(record)["progress"] if kind == "asr" else record.progress,
            "progress_info": self._progress_info(record),
            "weight_policy": record.request.parameters.get("weight_save_policy"),
            "error": str(record.error or ""),
            "retry_of": str(record.retry_of or ""),
            "stats": stats if isinstance(stats, dict) else {},
            "outputs_count": len(record.outputs),
            "current_file": str((record.result_data or {}).get("current_file") or ""),
            "log": {"path": str(log_path), "size": log_size},
            "request_path": str(record.request_path),
            "cancel_enabled": status in {"queued", "preflighting", "running"},
            "retry_enabled": bool(executable and not multi_synthesis and status in {
                "failed", "cancelled", "interrupted", "partial", "paused"}),
            "resume_enabled": bool(self.task_manager.can_resume(record.task_id)),
            "reverify_enabled": bool(self.task_manager.can_reverify(record.task_id)),
        }


def _is_multi_item_inference(record) -> bool:
    items = ((record.request.parameters or {}).get("items"),)
    return isinstance(items[0], list) and len(items[0]) > 1
