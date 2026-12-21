"""Native ASR model registration and explicitly confirmed downloads."""

from PySide6.QtCore import QObject, Signal

from voicepack_backend.asr_model_downloads import download_model, download_plan
from voicepack_backend.asr_models import AsrModelStore
from voicepack_service.project_ops import ProjectOpsError
from voicepack_service.tools_job import JobRunner


class AsrModelsOps(QObject):
    sessionChanged = Signal(object)

    def __init__(self, emit, on_settled=None):
        super().__init__()
        from voicepack_backend.asr_session import subscribe_state

        self.store = AsrModelStore()
        self._emit = emit
        self._on_settled = on_settled
        self._runner = JobRunner(self._changed, "components.asr.models")
        self._plan = None
        self._cache_result = {}
        self._inspect_scope = None
        self._pending_inspect = None
        self.sessionChanged.connect(self._session_changed)
        self._unsubscribe = subscribe_state(self.sessionChanged.emit)
        self.destroyed.connect(self._unsubscribe)

    def running(self):
        return self._runner.running()

    def cancel_all(self):
        return self.cancel()

    def cancel(self):
        self._plan = None
        self._pending_inspect = None
        return self._runner.cancel()

    def state(self, *, session=None):
        from voicepack_backend.asr_session import session_state

        download = self._runner.snapshot()
        resolving = self.running() and download.get("operation") in ("inspect", "gsv_cache_probe")
        if download.get("operation") in ("inspect", "gsv_cache_probe"):
            download = {}
        if download.get("phase") == "cancelled" and download.get("result", {}).get("files", 0) > 0:
            # The completion result only exists after the native files and registration were committed.
            download["phase"] = "done"
            download.pop("error_code", None)
        data = self.store.state()
        return {**data, **self.store.catalog(data, session if session is not None else session_state()),
                "download": download, "resolving": resolving, "gsv_cache": dict(self._cache_result)}

    def _session_changed(self, session):
        self._emit("components.asr.models.changed", {**self.state(session=session), "phase": "session"})

    def select(self, payload):
        model_id = payload.get("model_id")
        try:
            self.store.select(model_id)
        except (ValueError, OSError) as exc:
            raise ProjectOpsError("bad_params", {"detail": str(exc)}) from exc
        state = self.state()
        self._emit("components.asr.models.changed", {**state, "phase": "selected"})
        return state

    def inspect(self, payload, *, force=True):
        root, python = payload["root"], payload.get("python")
        scope = self.store.binding_scope(root, python)
        if self.running():
            if self._runner.snapshot().get("operation") == "inspect" and scope == self._inspect_scope:
                self._pending_inspect = None
            elif force or scope != self._inspect_scope:
                if self._pending_inspect and self._pending_inspect[0] == payload:
                    force = force or self._pending_inspect[1]
                self._pending_inspect = (dict(payload), force)
            return self.state()
        before = self.store.state()
        saved = before.get("whisper_resolution", {})
        persisted = (saved.get("files") and before.get("runtime_checks") is not None and
                     all(saved.get(k) == v for k, v in scope.items()))
        if not force and (scope == self._inspect_scope or persisted):
            self._inspect_scope = scope
            return self.state()
        if self._inspect_scope != scope:
            self._cache_result = {}
        self._inspect_scope = scope
        if force:
            self._plan = None

        def inspect_in_worker(_progress, cancelled):
            self.store.inspect(root, python=python, force=force, cancelled=cancelled)
            return {}

        self._runner.start("inspect", inspect_in_worker)
        return self.state()

    def link_gsv_cache(self, profile, request_id):
        self._require_idle()
        if not profile.get("root") or not profile.get("python"):
            raise ProjectOpsError("bad_params", {"detail": "请先选择并启用本地 GPT-SoVITS。"})
        if not isinstance(request_id, str) or not request_id or len(request_id) > 128:
            raise ProjectOpsError("bad_params", {"detail": "缺少本次缓存定位的请求标识。"})
        self._cache_result = {"request_id": request_id, "status": "locating"}
        self._runner.start("gsv_cache_probe", lambda _, cancelled:
                           self.store.link_whisper_cache(profile, request_id, cancelled))
        return self.state()

    def cache(self, payload):
        return self._register(self.store.cache, payload.get("path"))

    def import_model(self, payload):
        return self._register(self.store.import_model, payload)

    def _register(self, register, argument):
        self._require_idle()
        try:
            register(argument)
        except (OSError, RuntimeError, ValueError) as exc:
            raise ProjectOpsError("bad_params", {"detail": str(exc)}) from exc
        self._plan = None
        state = self.state()
        self._emit("components.asr.models.changed", {**state, "phase": "done"})
        return state

    def _require_idle(self):
        if self.running():
            raise ProjectOpsError("service_busy", {"detail": "正在下载或补齐 ASR 模型"})

    def download_plan(self, payload):
        self._require_idle()
        self._plan = None
        try:
            plan = download_plan(self.store, payload.get("engine"))
        except (OSError, RuntimeError, ValueError) as exc:
            raise ProjectOpsError("bad_params", {"detail": str(exc)}) from exc
        self._plan = plan
        return {"engine": plan["engine"], "root": plan["root"], "target_path": plan["target_path"],
                "bytes": plan["bytes"], "files": [{"path": item["path"], "bytes": item["bytes"]}
                                                   for item in plan["files"]]}

    def download(self, payload):
        self._require_idle()
        plan = self._plan
        if "source" in payload or not plan or plan["engine"] != payload.get("engine") or not plan["files"]:
            raise ProjectOpsError("bad_params", {"detail": "请先核对待补齐文件、下载大小及目标，再确认下载。"})
        self._plan = None
        return self._runner.start(plan["engine"], lambda progress, cancelled:
                                  download_model(self.store, plan, progress, cancelled))

    def _changed(self, _event, payload):
        phase = payload["phase"]
        settled = phase in ("done", "failed", "cancelled")
        operation = payload["operation"]
        if settled and operation == "gsv_cache_probe":
            if payload.get("result", {}).get("status"):
                self._cache_result = dict(payload["result"])
            else:
                self._cache_result.update(status=phase, detail=payload.get("detail", ""))
        inspecting = operation in ("inspect", "gsv_cache_probe")
        pending = self._pending_inspect if settled else None
        if pending:
            self._pending_inspect = None
            if inspecting:
                current = self.inspect(pending[0], force=pending[1])
                if not self.running():
                    self._emit("components.asr.models.changed", {**current, "phase": "done"})
                    if self._on_settled:
                        self._on_settled()
                return
        state = self.state()
        self._emit("components.asr.models.changed", {**state, "phase": phase if inspecting else state["download"]["phase"],
                                                     "detail": payload.get("detail", "")})
        if self._on_settled and settled:
            self._on_settled()
        if pending:
            self.inspect(pending[0], force=pending[1])
