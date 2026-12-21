"""Native component settings for explicitly selected local runtimes."""

from voicepack_backend.local_gsv import FAMILIES, LocalGsvStore, source_path_issue
from voicepack_service.project_ops import ProjectOpsError
from voicepack_service.tools_job import JobRunner


class LocalGsvOps:
    def __init__(self, manager_provider, emit, on_change, on_settled, register_asr_models=None):
        self._store = LocalGsvStore()
        self._manager_provider = manager_provider
        self._emit = emit
        self._on_change = on_change
        self._on_settled = on_settled
        self._register_asr_models = register_asr_models
        self._runner = JobRunner(self._finished, "components.gsv")
        self._pending = None
        self._waiting_on = None
        self._status = {}

    def state(self):
        snapshot = self._store.snapshot()
        native = snapshot["families"]["native"]
        active = native.get("active") or {}
        candidate = native.get("candidate") or {}
        # Display stale bindings without changing the saved source or its last report.
        same = candidate.get("root") == active.get("root")
        issue = source_path_issue(candidate)
        active_issue = "" if same else source_path_issue(active)
        if issue or active_issue:
            detail = candidate.get("detail", "")
            if issue:
                detail = ("已启用及候选来源的" if same else "候选来源的") + issue
            if active_issue:
                detail = (detail + "\n已启用来源的" + active_issue).strip()
            native["candidate"] = dict(candidate, detail=detail)
        for key, status in active.get("observations", {}).items():
            version, field = key.split("/", 1)
            checks = active.get("asr_checks", {}) if version == "asr" else active["capabilities"].get(version, {})
            if field in checks and (checks[field].get("available") or version == "asr"):
                checks[field] = dict(checks[field], **status)
        for family in ("legacy", "v5"):
            row = snapshot["families"][family]
            for version, source in row.get("retained_versions", {}).items():
                row["active"]["capabilities"][version] = {
                    task: dict(check, detail=f"沿用 {source['root']}。{check['detail']}")
                    for task, check in source["capabilities"][version].items()
                }
        return {**snapshot, "detection": self._status}

    def save_candidate(self, payload):
        self._require_idle()
        if payload.get("family") == "asr":
            raise ProjectOpsError("bad_params", {"field": "family"})
        self._store.save_candidate(payload)
        return self.state()

    def detect(self, payload):
        self._require_idle()
        family = payload.get("family")
        if family not in FAMILIES or family == "asr":
            raise ProjectOpsError("bad_params", {"field": "family"})
        return self._runner.start(family, lambda _progress, cancelled: self._store.detect(family, cancelled=cancelled))

    def running(self):
        return self._runner.running() or self._pending is not None

    def cancel(self):
        if self._pending is None:
            return self._runner.cancel()
        family = self._pending["family"]
        self._pending = None
        self._disconnect_idle()
        self._publish({"phase": "cancelled", "family": family})
        self._on_settled()
        return {"cancelled": True}

    def _require_idle(self):
        if self.running():
            raise ProjectOpsError("service_busy", {"detail": "正在检测或切换本地 GPT-SoVITS 来源"})

    def _publish(self, status):
        self._status = status
        self._emit("components.gsv.changed", self.state())

    def _finished(self, _event, payload):
        phase = payload["phase"]
        family = payload["operation"]
        if phase != "done":
            self._publish({"phase": phase, "family": family, "detail": payload.get("detail", "")})
            if phase in ("failed", "cancelled"):
                self._on_settled()
            return
        result = payload["result"]
        try:
            self._store.record_report(result)
        except (OSError, ValueError, RuntimeError) as exc:
            self._publish({"phase": "failed", "family": family, "detail": str(exc)})
            self._on_settled()
            return
        if not result.get("profile"):
            self._publish({"phase": "failed", "family": family, "detail": result.get("detail", ""),
                           "checks": result.get("checks", {})})
            self._on_settled()
            return
        self._pending = result
        self._activate_when_idle()

    def _disconnect_idle(self):
        if self._waiting_on is not None:
            self._waiting_on.idle.disconnect(self._activate_when_idle)
            self._waiting_on = None

    def _activate_when_idle(self):
        result = self._pending
        family = result["family"]
        manager = self._manager_provider()
        if manager is not None and (manager.has_active() or manager.has_live_session()):
            if self._waiting_on is None:
                self._waiting_on = manager
                manager.idle.connect(self._activate_when_idle)
            if manager.has_active():
                phase = "waiting_tasks"
            else:
                manager.release_inference_session()
                phase = "releasing"
            self._publish({"phase": phase, "family": family})
            return
        self._disconnect_idle()
        self._pending = None
        try:
            if manager is not None:
                manager.release_inference_session()
            self._store.activate(result)
            self._on_change()
        except (OSError, ValueError, RuntimeError) as exc:
            self._publish({"phase": "failed", "family": family, "detail": str(exc)})
        else:
            if family in ("legacy", "native") and self._register_asr_models is not None:
                self._register_asr_models(result["profile"])
            self._publish({"phase": "done", "family": family})
        self._on_settled()
