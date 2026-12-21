"""Asynchronous, project-scoped transcription and translation in the audio desk."""
import copy

from voicepack_backend import desk_language
from voicepack_backend.translation_segments import TranslationSegments
from voicepack_service.project_ops import ProjectOpsError
from voicepack_service.tools_job import JobRunner


def _translate(text, language, device, retry_rows, progress, cancelled):
    segments = TranslationSegments(text, retry_rows)
    total = len(segments.requests)
    progress(0, "准备翻译", phase="plan", rows=list(segments.rows), total=total)
    runtime = {"backend": "", "reason": ""}

    def report(event):
        if cancelled():
            return
        for key in runtime:
            if key in event:
                runtime[key] = event[key]
        phase = event.get("phase")
        if phase in ("loading", "ready"):
            progress(0, "正在加载翻译模型" if phase == "loading" else "翻译模型已就绪",
                     phase=phase, total=total, layers=event.get("layers", 0), **runtime)
        elif phase == "row":
            row = segments.accept(event)
            if row:
                count = total - len(segments.pending)
                progress(count / total, "正在翻译", phase="row", completed=count,
                         total=total, **row, **runtime)

    result = desk_language.translate_batch(segments.requests, language, device, cancelled, report)
    if cancelled():
        return {}
    for row in result["rows"]:
        report({**row, "phase": "row"})
    for missing in list(segments.pending):
        report({"phase": "row", "id": missing, "error": "本地模型缺少此行回执。"})
    return {**segments.result(), "language": language,
            "backend": result.get("backend", runtime["backend"]),
            "reason": result.get("reason", runtime["reason"])}


class DeskSpeechOps:
    def __init__(self, get_flow, media, emit):
        self.get_flow = get_flow
        self.media = media
        self.emit = emit
        self.context = {}
        self.install_status = {}
        self.runner = JobRunner(self._event, "audio_desk.speech")

    def running(self):
        return self.runner.running()

    def cancel_all(self):
        return self.runner.cancel()

    def _event(self, op, body):
        if self.context.get("request_id") == body.get("operation"):
            event = {**self.context, **body}
            if body.get("phase") in ("loading", "ready", "plan") or body.get("indeterminate"):
                event.pop("ratio", None)
            if self.context["action"] == "install":
                if body.get("phase") == "cancelled" and (body.get("result") or {}).get("ready"):
                    # The final directory rename already committed the install.
                    event.update(phase="done", error_code="", ratio=1)
                # A later query must use current component_state(), not yesterday's successful install.
                self.install_status = {k: v for k, v in event.items() if k != "result"}
            if body.get("phase") in ("done", "cancelled", "failed"):
                self.context = {}
            self.emit(op, event)

    def dispatch(self, op, payload):
        action = op.rsplit(".", 1)[-1]
        if action == "component":
            return {**desk_language.component_state(), "install": self.install_status}
        if action == "cancel":
            # Changing project can invalidate the UI context before the cancellation arrives.
            keys = ("request_id", "material_id")
            if self.context.get("action") != "install":
                keys += ("project_id", "project_path")
            if self.context and all(self.context[key] == payload.get(key) for key in keys):
                return self.runner.cancel()
            return {"cancelled": False}
        if action == "options":
            self.media._project(payload)
            settings = self._asr_options()
            return {"settings": {**settings, "model_id": settings["model_override"]},
                    "effective_model_id": settings["model_id"]}
        if action not in ("asr", "translate", "install", "configure"):
            raise ValueError("未知调度台操作。")
        if self.running():
            raise ProjectOpsError("asr_busy", {"detail": "请先取消当前语言任务。"})
        if action == "configure":
            result = desk_language.configure_translation(payload.get("field"), payload.get("path"))
            self.install_status = {}
            return result
        token = payload.get("request_id")
        if not isinstance(token, str) or not 0 < len(token) <= 128:
            raise ValueError("语言任务标识无效。")
        if action == "install":
            path = payload.get("path")
            if not isinstance(path, str) or not path:
                raise ValueError("请选择本地翻译组件包。")

            def install(progress, cancelled):
                def report(event):
                    percent = event.get("percent")
                    progress(percent / 100 if percent is not None else 0,
                             event.get("label") or "正在安装翻译组件", indeterminate=percent is None)
                return desk_language.install_translation(path, cancelled, report)

            self.context = {"action": action, "request_id": token, "material_id": "",
                            "project_id": "", "project_path": ""}
            return self.runner.start(token, install)
        project = self.media._project(payload)
        project_id = payload["project_id"]
        key = payload.get("material_id")
        if not isinstance(key, str) or not key:
            raise ValueError("素材所属项目已改变。")
        if action == "asr":
            from voicepack_backend.audio_desk import resolve_material
            from voicepack_service.flow_ops import FlowOps
            settings = self._asr_options(payload.get("settings"))
            FlowOps._validate_asr_settings(settings)
            operations = copy.deepcopy(payload.get("operations"))
            selection = copy.deepcopy(payload.get("selection"))

            def run(progress, cancelled):
                material = resolve_material(project, key)
                if operations is not None:
                    material = {**material, "operations": operations}
                return desk_language.recognize_selection(FlowOps, settings, material, selection, cancelled,
                                                         report=lambda label: progress(0, label))
        else:
            text, language = payload.get("text"), payload.get("language")
            if (not isinstance(text, str) or not text.strip() or not isinstance(language, str)
                    or language not in desk_language.LANGUAGES):
                raise ValueError("请先校对原文，再选择目标语言。")
            device = payload.get("device", "auto")
            if device not in ("auto", "cpu"):
                raise ValueError("请选择自动或 CPU 翻译。")
            retry_rows = payload.get("retry_rows")

            def run(progress, cancelled):
                return _translate(text, language, device, retry_rows, progress, cancelled)
        self.context = {"project_id": project_id, "project_path": payload["project_path"], "material_id": key,
                        "request_id": token, "action": action}
        return self.runner.start(token, run)

    def _asr_options(self, overrides=None):
        from voicepack_service.flow_ops import FlowOps
        config = self.media.projects.opened["config"]
        settings, _ = FlowOps._asr_draft_for_speaker({}, config.get("language") or "zh",
                                                     dataset=False, overrides=overrides)
        return settings
