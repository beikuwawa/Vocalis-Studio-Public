"""Opt-in service diagnostics. Only known operation names and scalar facts leave IPC."""

import os
import threading
import time
from datetime import datetime
from pathlib import Path


_LIMIT = 4 * 1024 * 1024
_WRITE_LOCK = threading.Lock()
_OPS = {
    "train.session.set_project", "train.session.select_speaker", "train.snapshot",
    "train.draft.get", "train.draft.save", "flow.annotation.get",
    "settings.get", "settings.save.general", "settings.save.profile", "settings.save.training_presets",
    "flow.asr.models.get", "flow.asr.models.save", "flow.asr.settings.get", "flow.asr.settings.save",
    "flow.asr.start", "flow.asr.cancel",
    *("components.asr.models." + action for action in (
        "state", "capabilities", "select", "inspect", "cache", "import", "cancel", "download_plan", "download")),
}
_ERRORS = {
    "settings_busy": "设置正在使用", "settings_invalid": "设置读取或保存失败",
    "settings_conflict": "设置已变更", "bad_params": "参数无效", "speaker_unknown": "未找到说话人",
    "draft_invalid": "草稿读取或保存失败", "draft_conflict": "草稿已变更",
    "session_required": "项目会话尚未建立", "annotation_invalid": "标注读取失败",
    "asr_runtime_unavailable": "识别环境不可用", "asr_model_unavailable": "识别模型不可用",
    "asr_inventory_failed": "音频清单读取失败", "submit_rejected": "识别任务提交失败",
    "asr_busy": "识别任务仍在运行", "internal_error": "服务内部错误",
    "components_overview_failed": "组件读取失败", "service_busy": "服务忙",
}
_STATES = {"running": "识别中", "succeeded": "识别完成", "partial": "部分识别失败",
           "failed": "识别失败", "cancelled": "已取消识别", "interrupted": "识别中断"}


def _append(path, line):
    try:
        now = datetime.now().isoformat(timespec="milliseconds")
        data = f"{now} [service] pid={os.getpid()} {line}\r\n".encode("utf-8")
        # The Windows CRT opens this append-only handle with shared read/write.
        with _WRITE_LOCK, path.open("ab", buffering=0) as stream:
            if os.fstat(stream.fileno()).st_size + len(data) <= _LIMIT:
                stream.write(data)
    except (OSError, ValueError):
        pass


def _error(code):
    # Never emit free-form detail, params, filenames or exception messages.
    if not isinstance(code, str) or len(code) > 64 or not code.isascii() or not code.isidentifier():
        code = "unknown"
    return f"code={code} {_ERRORS.get(code, '操作失败')}"


class ServiceDiagnostic:
    def __init__(self):
        path = Path(os.environ.get("VOCALIS_DIAGNOSTIC_LOG", ""))
        self.path = path if path.is_absolute() else None
        self.pending = {}
        self.last_asr = None
        self.asr_timer = None

    def request(self, envelope):
        if self.path and envelope["kind"] == "req" and envelope["op"] in _OPS:
            self.pending[envelope["id"]] = time.perf_counter()
            _append(self.path, f"op={envelope['op']} id={envelope['id']} 开始处理")

    def sent(self, envelope, training):
        if not self.path:
            return
        try:
            op = envelope["op"]
            payload = envelope["payload"]
            if envelope["kind"] == "rep" and op in _OPS:
                start = self.pending.pop(envelope["id"], None)
                if start is None:
                    return
                elapsed = (time.perf_counter() - start) * 1000
                detail = self._success(op, payload) if envelope["ok"] else _error(payload.get("code"))
                _append(self.path, f"op={op} id={envelope['id']} elapsed_ms={elapsed:.1f} {detail}")
            elif envelope["kind"] == "event":
                self._event(op, payload, training)
        except Exception:
            pass  # Optional telemetry must not interrupt a delivered frame.

    @staticmethod
    def _success(op, payload):
        if op == "flow.asr.start":
            return "识别请求已接收，准备清单"
        if op == "components.asr.models.capabilities":
            return f"设备探测完成 available_devices={len(payload.get('devices', []))}"
        if op.startswith("components.asr.models.") and "available_models" in payload:
            return f"模型目录已读取 available={len(payload['available_models'])}"
        if op == "flow.asr.models.get":
            return f"模型目录已读取 available={sum(bool(row.get('usable')) for row in payload['models'])}"
        return "完成"

    def _event(self, op, data, training):
        if op == "components.asr.models.changed" and data.get("phase") in {"done", "selected", "failed", "cancelled"}:
            count = f" available={len(data['available_models'])}" if "available_models" in data else ""
            _append(self.path, f"op={op} phase={data['phase']}{count}")
        elif op == "flow.asr.failed":
            _append(self.path, f"op={op} {_error(data.get('code'))}")
        elif op == "flow.asr.done":
            _append(self.path, f"op={op} 识别任务已提交")
        elif op == "task.changed" and data.get("dataset_asr"):
            row = data["dataset_asr"]
            key, status = row["task_id"], row["status"]
            if status not in _STATES or self.last_asr == (key, status):
                return
            self.last_asr = (key, status)
            line = f"op={op} dataset_asr={status} {_STATES[status]}"
            if status == "running":
                self.asr_timer = (key, time.perf_counter())
            elif self.asr_timer and self.asr_timer[0] == key:
                line += f" elapsed_ms={(time.perf_counter() - self.asr_timer[1]) * 1000:.1f}"
                self.asr_timer = None
            record = training.task_manager.get(key) if training else None
            if record:
                result = record.result_data or {}
                engine = result.get("engine") or record.request.parameters.get("engine")
                if engine in {"funasr", "faster_whisper", "qwen_asr"}:
                    line += f" engine={engine}"
                if result.get("device") in {"cpu", "cuda"}:
                    line += f" device={result['device']}"
                if result.get("actual_compute_type") in {"float16", "float32", "int8", "int8_float16", "int8_float32"}:
                    line += f" compute={result['actual_compute_type']}"
            _append(self.path, line)

    def settings_failure(self, op, stage, reason, winerror, errno):
        if self.path and op in _OPS:
            if stage not in {"validation", "python_lock", "open", "read", "write", "LockFileEx",
                             "flock", "legacy_copy", "project_parent"}:
                stage = "unknown"
            if reason not in {"contention", "permission_denied", "system_error", "AppSettingsConflict",
                              "AppSettingsError", "AppSettingsFieldError"}:
                reason = "unknown"
            _append(self.path, f"op={op} tid={threading.get_native_id()} stage={stage} reason={reason} "
                    f"winerror={winerror if isinstance(winerror, int) else '-'} "
                    f"errno={errno if isinstance(errno, int) else '-'}")


diagnostic = ServiceDiagnostic()
