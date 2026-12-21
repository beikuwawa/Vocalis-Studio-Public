"""Optional card transcription on the existing ASR queue (no annotation writes).

Only options is synchronous/read-only. Existing JobRunner prepares/checks files;
its queued completion submits to the application's TaskManager on the Qt thread.
The edit context is carried unchanged, not reconstructed from a later UI session.
"""
from __future__ import annotations

import copy
import re
from pathlib import Path

from voicepack_backend.asr import (REFERENCE_TEXT, freeze_items, inspect_asr_request,
                                   reference_asr_language)
from voicepack_backend.audio_io import read_bytes
from voicepack_backend.gsv_task_contract import TaskRequest
from voicepack_backend.reference_audio import MAX_REFERENCE_BYTES, validate_reference_audio
from voicepack_backend.storage import file_hash
from voicepack_backend.tool_paths import get_tool_paths
from voicepack_service.project_ops import ProjectOpsError
from voicepack_service.tools_job import JobRunner
from voicepack_service.training_ops import asr_task_summary


class ReferenceAsrOps:
    def __init__(self, flow_ops):
        self.flow = flow_ops
        self._manager = None  # options/precheck do not create the real task catalog
        self.runner = JobRunner(self._job_event, "flow.reference_asr")
        self.pending = None
        self.abandoned = None
        self.current = None
        self.candidate = None
        self.task_id = ""
        self.sequence = 0

    def _task_manager(self):
        if self._manager is None:
            self._manager = self.flow.train.task_manager
            self._manager.record_changed.connect(self._task_changed)
        return self._manager

    def running(self):
        return bool(self.runner.running() or self.task_id)

    def cancel_all(self):
        return self.cancel({"reference_context": self.current["reference_context"]}) if self.current else {"cancelled": False}

    def options(self, payload=None):
        store = self.flow._card_store(payload)
        result = self.flow.asr_settings_get(dataset=False)
        if (payload or {}).get("prompt_lang"):
            result["settings"]["language"] = reference_asr_language(payload["prompt_lang"])
        return {**result, "project_id": store.project_id, "speaker_id": store.speaker_id,
                "project_path": str(store.project)}

    def _context(self, payload):
        store = self.flow._card_store(payload)
        context = copy.deepcopy(payload.get("reference_context"))
        required = {"intent_id", "generation", "card_id", "card_revision", "project_id",
                    "speaker_id", "audio_path", "prompt_lang", "text_sha256"}
        if (not isinstance(context, dict) or not required.issubset(context)
                or not isinstance(context["intent_id"], str) or not context["intent_id"]
                or type(context["generation"]) is not int or context["generation"] < 0
                or type(context["card_revision"]) is not int
                or not isinstance(context["card_id"], str)
                or not isinstance(context["text_sha256"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", context["text_sha256"])):
            raise ProjectOpsError("bad_params", {"field": "reference_context"})
        source = payload.get("source_audio")
        if (not isinstance(source, str) or not source or "\x00" in source
                or not Path(source).is_absolute()):
            raise ProjectOpsError("bad_params", {"field": "source_audio"})
        path = str(Path(source).resolve())
        if (context["project_id"] != store.project_id or context["speaker_id"] != store.speaker_id
                or context["audio_path"] != source
                or context["prompt_lang"] != payload.get("prompt_lang")):
            raise ProjectOpsError("bad_params", {"field": "reference_context"})
        return {"reference_context": context, "project_id": store.project_id,
                "speaker_id": store.speaker_id, "project_path": str(store.project),
                "source_audio": path}

    def _request(self, payload, scope):
        temporary = payload.get("settings") or {}
        if not isinstance(temporary, dict):
            raise ProjectOpsError("bad_params", {"field": "settings"})
        try:
            overrides = {**temporary, "language": reference_asr_language(scope["reference_context"]["prompt_lang"])}
            settings, _ = self.flow._asr_draft(dataset=False, overrides=overrides)
            self.flow._validate_asr_settings(settings)
            parameters = {key: settings[key] for key in
                ("engine", "model_id", "model_size", "device", "compute_type", "gpu_index", "language")}
            parameters.update(purpose=REFERENCE_TEXT, reference_context=copy.deepcopy(scope["reference_context"]))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ProjectOpsError("reference_asr_invalid", {"detail": str(exc)})
        source = Path(scope["source_audio"])
        return {"schema_version": 1, "protocol_version": 1, "kind": "asr", "preview": True,
            "project_id": scope["project_id"], "project_path": scope["project_path"],
            "speaker_id": scope["speaker_id"], "gsv_version": self.flow.train._active_version(),
            "inputs": {"audio_dir": str(source.parent),
                       "ref_audio_path": str(source)}, "parameters": parameters}

    def _bind_runtime(self, request, cancelled):
        runtime, parameters = self.flow._local_asr_binding(request["parameters"], cancelled=cancelled)
        request["inputs"].update(runtime)
        request["parameters"] = parameters

    def _inspect(self, request, cancelled):
        self._bind_runtime(request, cancelled)
        checked = inspect_asr_request(request)
        if not checked.get("ok"):
            raise ProjectOpsError("reference_asr_unavailable", {
                "detail": "\n".join(str(error) for error in checked.get("errors") or [])})
        return checked

    def _begin(self, action, scope, fn, **extra):
        if self.runner.running() or self.task_id:
            raise ProjectOpsError("asr_busy", {})
        self.sequence += 1
        operation = action + ":" + str(self.sequence)
        self.current = copy.deepcopy(scope)
        self.pending = {"action": action, "scope": copy.deepcopy(scope),
                        "operation": operation, **extra}
        self.candidate = None if action != "accept" else self.candidate
        return self.runner.start(operation, fn)

    def precheck(self, payload):
        scope = self._context(payload)
        request = self._request(payload, scope)
        return self._begin("precheck", scope,
            lambda _progress, cancelled: self._inspect(request, cancelled))

    def start(self, payload):
        scope = self._context(payload)
        if not self.flow._write_guard():
            raise ProjectOpsError("cards_busy", {})
        request = self._request(payload, scope)
        ffmpeg, version = get_tool_paths().export_ffmpeg, request["gsv_version"]
        def prepare(_progress, cancelled):
            self._bind_runtime(request, cancelled)
            path = Path(scope["source_audio"])
            checked = validate_reference_audio(path, ffmpeg_path=ffmpeg,
                gsv_version=version, cancelled=cancelled)
            inventory = freeze_items([path])
            # 第三次哈希走 audio_io 缓存：一次拿到字节与摘要，不再单独算一遍。
            audio, digest = read_bytes(path, with_digest=True)
            if digest != checked["sha256"] or digest != inventory["items"][0]["sha256"]:
                raise ValueError("准备识别时参考音频发生变化，请重新选择。")
            request["preview"] = False
            request["inputs"].update(source_audio_path=str(path), source_audio_sha256=digest)
            return {"request": request, "inventory": inventory, "audio": audio}
        return self._begin("prepare", scope, prepare)

    @staticmethod
    def _verify_source(scope, expected):
        path = Path(scope["source_audio"])
        before = path.stat()
        if not expected or not path.is_file() or before.st_size > MAX_REFERENCE_BYTES:
            raise ValueError("当前参考音频不存在、不是文件或超过64 MB限制。")
        digest, after = file_hash(path), path.stat()
        if (digest != expected or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns):
            raise ValueError("当前参考音频与本次识别SHA-256不一致；结果保留在原任务中。")

    def _emit(self, phase, scope, **values):
        self.flow._emit("flow.reference_asr.state", {**scope, "phase": phase, **values})

    def _job_event(self, _op, value):
        pending = self.pending
        if pending is None or pending["operation"] != value.get("operation"):
            if (self.abandoned and self.abandoned["operation"] == value.get("operation")
                    and value.get("phase") in ("done", "failed", "cancelled")):
                scope = self.abandoned["scope"]
                self.abandoned = None
                self._emit("cancelled", scope)
            return  # cancellation invalidates pending before a queued callback can submit
        action, scope = pending["action"], pending["scope"]
        phase = value.get("phase")
        if phase not in ("done", "failed", "cancelled"):
            self._emit({"precheck": "prechecking", "prepare": "preparing",
                        "verify": "verifying", "accept": "verifying"}[action], scope)
            return
        self.pending = None
        if phase != "done":
            self._emit("unavailable" if action == "precheck" and phase == "failed" else phase,
                scope, error_code=value.get("error_code", ""),
                detail=value.get("detail", ""), params=value.get("params") or {})
            return
        result = value.get("result") or {}
        if action == "precheck":
            self._emit("available", scope, warnings=result.get("warnings") or [])
        elif action == "prepare":
            try:
                # Recheck current owner and original library gate after asynchronous work.
                self.flow._card_store(scope)
                if not self.flow._write_guard():
                    raise ProjectOpsError("cards_busy", {})
                self.task_id = self._task_manager().submit(TaskRequest.from_dict(result["request"]),
                    inventory=result["inventory"], reference_audio=result["audio"])
                self._emit("queued", scope, task_id=self.task_id)
                self._task_changed(self.task_id)
            except Exception as exc:  # existing manager reports concrete preflight/ownership errors
                self.task_id = ""
                self._emit("failed", scope, error_code=getattr(exc, "code", "reference_asr_invalid"),
                    detail=str(exc), params=getattr(exc, "params", {}))
        elif action == "verify":
            self.candidate = {**scope, "text": result["text"], "task_id": pending["task_id"],
                              "source_sha256": pending["source_sha256"]}
            self._emit("candidate", scope, **{key: self.candidate[key] for key in
                ("text", "task_id", "source_sha256")})
        else:
            self.candidate = None
            self._emit("accepted", scope, text=result["text"], task_id=pending["task_id"],
                       source_sha256=pending["source_sha256"])

    def _task_changed(self, task_id):
        if task_id != self.task_id or not self.current:
            return
        record = self._task_manager().get(task_id)
        if record is None:
            return
        scope = copy.deepcopy(self.current)
        request = record.request
        if (request.parameters.get("purpose") != REFERENCE_TEXT
                or request.parameters.get("reference_context") != scope["reference_context"]
                or request.project_id != scope["project_id"] or request.speaker_id != scope["speaker_id"]
                or Path(request.project_path).resolve() != Path(scope["project_path"]).resolve()):
            return
        status = str(getattr(record.status, "value", record.status))
        if self.flow._is_active(record):
            state = asr_task_summary(record)
            self._emit(status, scope, task_id=task_id, detail=state["message"],
                       stage=state["stage"], progress=state["progress"])
            return
        self.task_id = ""
        if status != "succeeded":
            self._emit("cancelled" if status == "cancelled" else "failed", scope,
                task_id=task_id, detail=str(record.error or record.message or ""))
            return
        text = record.result_data.get("text", "")
        if not isinstance(text, str) or not text.strip():
            self._emit("failed", scope, task_id=task_id,
                       detail="识别结果没有有效文本；原文保持不变。")
            return
        expected = request.inputs.get("source_audio_sha256", "")
        def verify(_progress, _cancelled):
            self._verify_source(scope, expected)
            return {"text": text}
        self._begin("verify", scope, verify, task_id=task_id, source_sha256=expected)

    def accept(self, payload):
        scope = self._context(payload)
        candidate = copy.deepcopy(self.candidate)
        if (not candidate or candidate["reference_context"] != scope["reference_context"]
                or candidate["task_id"] != payload.get("task_id")):
            raise ProjectOpsError("bad_params", {"field": "reference_context"})
        if not self.flow._write_guard():
            raise ProjectOpsError("cards_busy", {})
        def verify(_progress, _cancelled):
            self._verify_source(scope, candidate["source_sha256"])
            return {"text": candidate["text"]}
        return self._begin("accept", scope, verify, task_id=candidate["task_id"],
                           source_sha256=candidate["source_sha256"])

    def cancel(self, payload):
        # Exact old context is cancellable after project navigation. No files are changed here.
        context = payload.get("reference_context")
        if not self.current or context != self.current["reference_context"]:
            return {"cancelled": False}
        if self.task_id and payload.get("task_id") and payload["task_id"] != self.task_id:
            return {"cancelled": False}
        scope = self.current
        self.abandoned = self.pending
        self.pending = None
        self.candidate = None
        cancelled = self.runner.cancel()["cancelled"]
        task_id, self.task_id = self.task_id, ""
        if task_id:
            cancelled = bool(self._task_manager().cancel(task_id)) or cancelled
        self.current = None
        self._emit("cancelling" if self.runner.running() else "cancelled", scope, task_id=task_id)
        return {"cancelled": cancelled}
