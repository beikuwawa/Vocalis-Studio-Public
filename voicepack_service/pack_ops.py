"""M4 B5 校对打包 op（docs/ipc_protocol.md §6）：`pack.*` 服务侧会话与作业。

分工与纪律：
- **纯委托**：所有业务判定都在 `voicepack_backend.packaging_jobs.run_packaging_job`
  （成品核对 / FMOD 关联 / 素材映射 / 同步 / 构建）与 `voicepack_backend.fmod`
  的无头链里；本模块只做「会话、参数冻结、作业调度、投影、事件」，不复制任何
  边界语义（签名、CAS、备份恢复一律由后端裁决）。
- **作业核复用**：长任务走 M4 B4.5 抽出的共享执行核
  `voicepack_backend.audio_processing_coordinator.AudioExportCoordinator`
  （QThreadPool + 取消令牌 + 完成回调恰好一次），与 Widgets 侧同源；本模块
  不新建线程、不新建队列。
- **大负载不过 IPC**（协议 §2）：状态只投影计数与前 40 条问题，完整表按原
  核对快照有界分页；素材映射回计数、签名和陆战提醒路径，日志逐行推送（`pack.log`）。
- **单作业**：同一时刻只跑一个打包作业（含链路续跑），避免两套写租约互相打架
  （Widgets 侧 `_busy` 门同口径）。

状态归属：`self.audit_view` / `self.fmod` / `self.distribution` 是**已收尾作业的投影**，
`self._audit_raw` / `self._fmod_raw` 保留后端原始结果（含 `_context`、素材清单），
供下一次作业作为冻结输入使用——与 Widgets 侧 `previous=self.audit` 同义。
（投影属性带 `_view` 后缀，避免与 `audit()` 动作同名。）
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from collections import deque
from pathlib import Path

from voicepack_backend.air_voicepack import ENABLED_LANGUAGES
from voicepack_service.project_ops import ProjectOps, ProjectOpsError

#: 核对问题投影上限（KB 级；总数另由 `issue_count` 交还）。
PACK_ISSUE_LIMIT = 40
#: 诊断日志保留行数（`pack.state.log_tail` 与重连回填用）。
PACK_LOG_LIMIT = 400
PACK_LOG_TAIL = 200
#: 工程平台/输出路径投影上限（正常远小于此）。
PACK_PLATFORM_LIMIT = 16
PACK_OUTPUT_LIMIT = 8
#: 分配问题投影上限。
PACK_DISTRIBUTION_ISSUE_LIMIT = 20
PACK_ROWS_LIMIT = 400

#: 会改动项目或工程的作业（切换项目/退出前必须为空）。
WRITE_OPERATIONS = frozenset({
    "save_fmod_association",
    "synchronize_fmod_assets",
    "fmod_build",
    "distribute_air_exports",
    "accept_external_products",
})


class PackOps:
    """服务内的校对打包会话（单会话；多客户端一期不做，见 handoff §10.7）。"""

    def __init__(self, project_ops=None, *, coordinator=None, settings_directory=None):
        self.project_ops = project_ops or ProjectOps()
        self.session = None
        self._coordinator = coordinator
        self._settings_directory = settings_directory
        self._jobs = {}          # job_id -> {operation, progress_done, progress_total}
        self._sender = None
        self.audit_view = {}
        self._audit_raw = {}
        self._all_output_path = ""
        self.fmod = {}
        self._fmod_raw = {}
        self._pending_fmod_check = None
        self.distribution = {}
        self._distribution_raw = {}
        self._external_raw = {}
        self._external_signature = ""
        self._completed_bank_candidates = []
        self._mapping_signature = ""
        self._distribution_signature = ""
        self._logs = deque(maxlen=PACK_LOG_LIMIT)
        self._association = {"project_path": "", "platform": "", "revision": 0}
        self._association_error = ""
        self._group_gains = None
        self._last_build = {}
        self._bank_directory = ""

    # ------------------------------------------------------------ 事件接线

    def bind_events(self, sender):
        """绑定协议事件发送器（幂等）：sender(op, payload) → 发 event 帧。"""
        self._sender = sender

    def _emit(self, op, payload):
        if self._sender is None:
            return
        try:
            self._sender(op, payload)
        except Exception:  # 管道已死等；作业线程不因事件发送失败而崩
            pass

    def _emit_job(self, job_id, operation, status, *, progress_done=0, progress_total=0,
                  code="", detail="", open_all_path="", stage=""):
        payload = {"job_id": job_id, "operation": operation, "status": status,
                   "progress_done": int(progress_done), "progress_total": int(progress_total)}
        payload.update(self._context())
        if stage:
            payload["stage"] = stage
        if code:
            payload["code"] = code
        if detail:
            payload["detail"] = detail
        if open_all_path:
            payload["open_all_path"] = open_all_path
        self._emit("pack.job", payload)

    def _emit_state(self):
        try:
            self._emit("pack.state", self.snapshot())
        except ProjectOpsError:
            pass

    # ---------------------------------------------------------------- 会话

    def open_session(self, path, project_id=None, language=None):
        raw = str(path or "").strip()
        if not raw:
            raise ProjectOpsError("bad_params", {"field": "path"})
        requested = Path(raw)
        try:
            requested = requested.resolve()
        except OSError as exc:
            raise ProjectOpsError("project_invalid", {"detail": str(exc)})

        same_path = self.session is not None and Path(self.session["path"]).resolve() == requested
        if same_path:
            expected_id = str(project_id or "")
            if expected_id and expected_id != self.session["project_id"]:
                raise ProjectOpsError("pack_not_ready", {"reason": "project_changed"})
            requested_language = self._session_language(self.session["category"],
                self.session["language"], language)
            opened = self.project_ops.opened
            scope_changed = (self.session["category"] == "land" and opened
                             and Path(opened["path"]).resolve() == requested
                             and self.session["config"].get("land_production_groups")
                             != opened["config"].get("land_production_groups"))
            if (requested_language == self.session["language"] and not scope_changed
                    and not self.session.get("update_published")):
                return self.snapshot()
        if self._jobs:
            # 与 Widgets 侧 set_context 同口径：作业未收尾不换项目（避免两套租约）。
            raise ProjectOpsError("pack_job_active",
                                  {"operation": next(iter(self._jobs.values()))["operation"]})

        opened = self.project_ops.opened
        if opened is None or Path(opened["path"]).resolve() != requested:
            self.project_ops.open(str(requested))
            opened = self.project_ops.opened
        if opened is None:
            raise ProjectOpsError("internal_error", {"op": "pack.session.open"})

        root, config = Path(opened["path"]), dict(opened["config"])
        actual_id = str(config.get("project_id") or "")
        if project_id and str(project_id) != actual_id:
            raise ProjectOpsError("pack_not_ready", {"reason": "project_changed"})
        category = str(config.get("category") or "")
        active_language = self._session_language(category, config.get("language"), language)
        # 当前制作语言只是会话输入；不回写 ProjectOps 或描述文件。
        if category == "air":
            config["language"] = active_language
        self.session = {
            "path": root,
            "config": config,
            "name": str(config.get("name") or root.name),
            "project_id": actual_id,
            "category": category,
            "language": active_language,
            "workflow": str(config.get("workflow") or ""),
        }
        # 换项目 = 丢弃全部投影（stale 防护靠会话本身，不靠时间戳）。
        self.audit_view, self._audit_raw = {}, {}
        self._all_output_path = ""
        self.fmod, self._fmod_raw = {}, {}
        self._pending_fmod_check = None
        self.distribution = {}
        self._distribution_raw, self._external_raw = {}, {}
        self._external_signature = ""
        self._mapping_signature = self._distribution_signature = ""
        self._logs.clear()
        self._last_build = {}
        self._bank_directory = ""
        self._completed_bank_candidates = []
        self._load_association()
        return self.snapshot()

    @staticmethod
    def _session_language(category, default, requested):
        if category != "air":
            return str(default or "")  # 陆战没有台词语言容器。
        value = str(default or "zh") if requested is None else str(requested)
        if value not in ENABLED_LANGUAGES:
            raise ProjectOpsError("bad_params", {"field": "language"})
        return value

    def _context(self):
        if self.session is None:
            return {}
        return {"project_id": self.session["project_id"],
                "project_path": str(self.session["path"]),
                "language": self.session["language"]}

    def _require_context(self, payload):
        self._require_session()
        for field, actual in self._context().items():
            if field in payload and str(payload[field]) != actual:
                raise ProjectOpsError("pack_not_ready", {"reason": "project_changed"})

    def _load_association(self):
        from voicepack_backend.fmod import load_fmod_association, load_fmod_preferences

        try:
            from voicepack_backend.fmod_bank_delivery import last_directory
            self._bank_directory = last_directory(self.session["path"], self.session["category"], self.session["language"])
            if self.session["category"] == "air":
                self._association, self._group_gains = load_fmod_preferences(self.session["path"])
            else:
                self._association = load_fmod_association(self.session["path"])
                self._group_gains = {}
            self._association_error = ""
        except (OSError, ValueError) as exc:
            self._association = {"project_path": "", "platform": "", "revision": 0}
            self._association_error = str(exc)
            self._group_gains = None
        self.fmod = {
            "state": "failed" if self._association_error else "idle",
            "executable": "", "executable_error": "", "version": "", "project_path": "",
            "project_error": "", "build_error": "",
            "can_build": False, "can_debug": False, "platforms": [], "platform": "",
            "output_paths": [], "message": self._association_error,
            "selection_source": "", "association": dict(self._association),
            "mapping": self._mapping_projection({}),
        }

    def _require_session(self):
        if self.session is None:
            raise ProjectOpsError("pack_session_required", {})

    # ---------------------------------------------------------------- 快照

    def snapshot(self, *, returning=False):
        self._require_session()
        context = self._audit_raw.get("_context")
        if returning and context and self.session["category"] == "air" and not self._current_job():
            from voicepack_backend.fmod_air_kill import product_directory_stamp
            try:
                stamp = product_directory_stamp(self.session["path"], context["config"], context["settings"])
            except (ValueError, OSError):
                stamp = False
            if stamp != self._audit_raw.get("kill_directory_stamp"):
                self.audit()
        blockers = self._build_blockers()
        job = self._current_job()
        pending = job.get("land_missing_choice") if job else None
        return {
            **self._context(),
            "path": str(self.session["path"]),
            "name": self.session["name"],
            "category": self.session["category"],
            "language": self.session["language"],
            "workflow": self.session["workflow"],
            "audit": self._audit_projection(),
            "group_gains_db": dict(self._group_gains or {}),
            "kill_count": int(self._audit_raw.get("kill_count", 0)),
            "all_output_path": self._all_output_path,
            "bank_directory": self._bank_directory,
            "fmod": dict(self.fmod or self._empty_fmod()),
            "distribution": self._distribution_projection(),
            "external": self._external_projection(),
            "last_build": copy.deepcopy(self._last_build),
            "land_missing_confirmation": {"job_id": job["job_id"], "missing_count": pending[0]} if pending else {},
            "completed_bank_candidates": copy.deepcopy(self._completed_bank_candidates),
            "can_build": not blockers,
            "blockers": blockers,
            "job": self._job_projection(),
            "log_tail": list(self._logs)[-PACK_LOG_TAIL:],
        }

    def _empty_fmod(self):
        return {
            "state": "idle", "executable": "", "executable_error": "", "version": "",
            "project_path": "", "project_error": "", "build_error": "",
            "can_build": False, "can_debug": False, "platforms": [], "platform": "",
            "output_paths": [], "message": "", "selection_source": "",
            "association": dict(self._association), "mapping": self._mapping_projection({}),
        }

    def settings_saved(self, changed, general):
        if not self.session or ("fmod_executable" not in changed
                and ("fmod_project" not in changed or self._association.get("project_path"))):
            return
        opened = self.project_ops.opened
        if not opened or Path(opened["path"]) != self.session["path"] or (
                opened["config"].get("project_id") != self.session["project_id"]):
            return
        self._refresh_fmod(fmod_project=general["fmod_project"], fmod_executable=general["fmod_executable"])

    def _refresh_fmod(self, *, fmod_project=None, fmod_executable=""):
        # Only the engine selection changed. Keep the current product audit and
        # distribution, but never submit their old FMOD mapping to another engine.
        self._fmod_raw = {}
        self._mapping_signature = ""
        self.fmod = self._empty_fmod()
        self.fmod.update(state="checking", executable=fmod_executable,
                         project_path=self._association["project_path"] or fmod_project or "",
                         platform=self._association["platform"])
        # Empty for an explicit project association. A settings commit already
        # supplied both paths, so its check need not compete for the settings lock.
        self._pending_fmod_check = {} if fmod_project is None else {
            "fmod_project": fmod_project, "fmod_executable": fmod_executable}
        self._inspect_when_idle()
        self._emit_state()

    def _inspect_when_idle(self):
        if self._pending_fmod_check is None or self._jobs:
            return
        try:
            self.inspect()
        except (OSError, RuntimeError, ValueError, ProjectOpsError) as exc:
            self._pending_fmod_check = None
            self.fmod.update(state="failed", project_error=str(exc))

    def _job_projection(self):
        if not self._jobs:
            return {}
        job_id, job = next(iter(self._jobs.items()))
        return {"job_id": job_id, "operation": job["operation"], "status": "running",
                **self._context(),
                "progress_done": job["progress_done"],
                "progress_total": job["progress_total"], "stage": job.get("stage", "")}

    def _current_job(self):
        if not self._jobs:
            return None
        job_id, job = next(iter(self._jobs.items()))
        return dict(job, job_id=job_id)

    def _checking(self, operation):
        current = self._current_job()
        return bool(current and current["operation"] == operation)

    def _audit_projection(self):
        if self.audit_view:
            return dict(self.audit_view)
        return {"state": "checking" if self._checking("check_products") else "idle",
                "signature": "", "alignment_ok": False, "ready": 0, "total": 0,
                "issue_count": 0, "issues": [], "groups": [], "errors": [],
                "language": self.session["language"] if self.session else "",
                "root": str(self._fmod_raw.get("product_root") or "")}

    def _distribution_projection(self):
        if not self._distribution_applicable():
            return {"applicable": False, "state": "idle", "ok": False, "already_satisfied": False,
                    "counts": {}, "issue_count": 0, "issues": [], "signature": "", "message": ""}
        if not self.distribution:
            return {"applicable": True, "state": "idle", "ok": False, "already_satisfied": False,
                    "counts": {}, "issue_count": 0, "issues": [], "signature": "", "message": ""}
        return dict(self.distribution)

    def _distribution_applicable(self):
        return bool(self.session and self.session["category"] == "air"
                    and self.session["language"] in ENABLED_LANGUAGES)

    def _external_available(self):
        return self._distribution_applicable() and bool(
            self._distribution_raw.get("can_accept_external") or any(
                row.get("code") in ("registered_export_conflict", "stale_registered_export")
                for row in self._distribution_raw.get("issues", []) if isinstance(row, dict)))

    def _external_projection(self):
        raw = self._external_raw
        receipts, issues = raw.get("receipts") or [], raw.get("issues") or []
        return {"applicable": self._distribution_applicable(), "available": self._external_available(),
                "state": "ready" if raw else "idle", "ok": bool(raw.get("ok")),
                "signature": self._external_signature, "source_root": str(raw.get("source_root") or ""),
                "counts": dict(raw.get("counts") or {}), "receipt_count": len(receipts),
                "receipts": [{key: str(row.get(key) or "") for key in
                    ("trigger_id", "filename", "path", "previous_code", "previous_reason")}
                    for row in receipts[:PACK_ROWS_LIMIT]],
                "issue_count": len(issues), "issues": copy.deepcopy(issues[:PACK_ROWS_LIMIT]),
                "truncated": len(receipts) > PACK_ROWS_LIMIT or len(issues) > PACK_ROWS_LIMIT}

    # ------------------------------------------------------------ 前置与门

    def _build_blockers(self):
        blockers = []
        land = self.session and self.session["category"] == "land"
        if not land:
            if self._group_gains is None:
                blockers.append("fmod_invalid")
            if not self._audit_raw:
                blockers.append("audit_missing")
            elif not self._audit_raw.get("alignment_ok"):
                blockers.append("audit_not_aligned")
        if self._distribution_applicable():
            if not (self.distribution or {}).get("already_satisfied"):
                blockers.append("distribution_required")
        fmod = self.fmod or {}
        if not fmod.get("can_build"):
            blockers.append("fmod_invalid")
        elif not land:
            mapping = fmod.get("mapping") or {}
            if not (mapping.get("verified") or mapping.get("can_synchronize")):
                blockers.append("fmod_mapping_unverified")
        if self._jobs:
            blockers.append("pack_job_active")
        return blockers

    @staticmethod
    def _first(blockers, *names):
        for name in names:
            if name in blockers:
                return name
        return blockers[0] if blockers else ""

    def _require_idle(self):
        current = self._current_job()
        if current is not None:
            raise ProjectOpsError("pack_job_active", {"operation": current["operation"]})

    # ---------------------------------------------------------------- 作业核

    def _settings_path(self):
        if self._settings_directory is not None:
            return Path(self._settings_directory)
        override = os.environ.get("VOCALIS_SETTINGS_DIR", "").strip()
        return Path(override) if override else None

    def _core(self):
        if self._coordinator is None:
            from voicepack_backend.audio_processing_coordinator import AudioExportCoordinator

            coordinator = AudioExportCoordinator(None, settings_directory=self._settings_path())
            coordinator.signals.finished.connect(self._on_finished)
            coordinator.signals.message.connect(self._on_message)
            coordinator.signals.progress.connect(self._on_progress)
            coordinator.signals.stage.connect(self._on_stage)
            coordinator.signals.land_missing_choice.connect(self._on_land_missing_choice)
            self._coordinator = coordinator
        return self._coordinator

    def _on_message(self, job_id, text):
        job = self._jobs.get(job_id)
        if job is None:
            return
        self._append_log(str(text))
        self._emit("pack.log", {"job_id": job_id, "line": str(text), **self._context()})

    def _on_stage(self, job_id, phase):
        job = self._jobs.get(job_id)
        if job is None or job["operation"] != "fmod_build":
            return
        if phase not in {"audit", "sync", "rwr", "compile", "verify"}:
            return
        job.update(stage=phase, progress_done=0, progress_total=0)
        self._emit_job(job_id, job["operation"], "running", stage=phase)

    def _on_land_missing_choice(self, job_id, count, decision):
        job = self._jobs.get(job_id)
        token = self._core().pending.get(job_id)
        if job is None or token is None or token.is_set():
            decision.set_result("cancel")
            return
        job["land_missing_choice"] = (count, decision)
        self._emit_state()

    def confirm_missing(self, job_id, choice):
        self._require_session()
        if choice not in ("silence", "empty", "cancel"):
            raise ProjectOpsError("bad_params", {"field": "choice"})
        pending = self._jobs.get(str(job_id), {}).pop("land_missing_choice", None)
        if pending is None:
            raise ProjectOpsError("pack_job_unknown", {"job_id": job_id})
        pending[1].set_result(choice)
        self._emit_state()
        return {"job_id": job_id, "choice": choice}

    def _on_progress(self, job_id, done, total):
        job = self._jobs.get(job_id)
        if job is None:
            return
        job["progress_done"], job["progress_total"] = int(done), int(total)
        self._emit_job(job_id, job["operation"], "running",
                       progress_done=done, progress_total=total, stage=job.get("stage", ""))

    def _append_log(self, line, *, emit_job=None):
        if not line:
            return
        self._logs.append(line)
        if emit_job is not None:
            self._emit("pack.log", {"job_id": emit_job, "line": line, **self._context()})

    def _selection_arguments(self):
        selection = (self._fmod_raw or {}).get("selection")
        if not isinstance(selection, dict) or not selection.get("association"):
            return {}
        return {"fmod_selection": copy.deepcopy(selection),
                "fmod_executable": self._fmod_raw.get("executable", ""),
                "fmod_executable_source": self._fmod_raw.get("executable_source", "")}

    def _argument_for(self, operation, **extra):
        root = str(self.session["path"])
        arguments = {"project_path": root, "config": copy.deepcopy(self.session["config"])}
        if self.session["category"] == "land" and self.project_ops.opened:
            current = self.project_ops.opened
            if str(current["path"]) == root and "land_production_groups" in current["config"]:
                arguments["config"]["land_production_groups"] = list(current["config"]["land_production_groups"])
        if self._distribution_applicable():
            arguments["language"] = self.session["language"]
        if operation == "check_products":
            if self._audit_raw:
                arguments["previous"] = self._audit_raw
        elif operation == "inspect_fmod":
            if self._pending_fmod_check:
                arguments["saved_fmod"] = self._pending_fmod_check
            if self._audit_raw:
                arguments["audit"] = self._audit_raw
            if self._distribution_raw:
                arguments["distribution_preview"] = copy.deepcopy(self._distribution_raw)
        elif operation == "distribute_air_exports":
            arguments["allow_external"] = True
            arguments["directory_authority"] = True
            arguments["expected_input_signature"] = self._distribution_signature
            arguments["preview"] = copy.deepcopy(self._distribution_raw)
        elif operation == "accept_external_products":
            arguments["expected_signature"] = self._external_signature
        elif operation == "fmod_build" and self.session["category"] == "land":
            arguments.update(self._selection_arguments())
        elif operation in ("preview_fmod_sync", "synchronize_fmod_assets", "fmod_build"):
            if not self._audit_raw:
                raise ProjectOpsError("pack_not_ready", {"reason": "audit_missing"})
            arguments["previous"] = self._audit_raw
            arguments["distribution_preview"] = copy.deepcopy(self._distribution_raw)
            arguments["expected_signature"] = self._audit_raw.get("signature", "")
            arguments["expected_association_revision"] = self._association.get("revision")
            selection = (self._fmod_raw or {}).get("selection")
            arguments["fmod_project"] = (selection or {}).get("project_path", "")
            arguments["platform"] = (selection or {}).get("platform", "")
            arguments.update(self._selection_arguments())
            if operation == "synchronize_fmod_assets":
                arguments["expected_mapping_signature"] = self._mapping_signature
                arguments["mapping_plan"] = copy.deepcopy(self._fmod_raw.get("asset_mapping"))
        elif operation == "open_fmod_debug":
            arguments.update(self._selection_arguments())
        arguments.update(extra)
        return arguments

    def _start(self, operation, arguments):
        self._require_idle()
        job_id = self._core().start(dict(operation=operation, **arguments))
        if not job_id:
            raise ProjectOpsError("pack_failed", {"detail": "作业未调度"})
        self._jobs[job_id] = {"operation": operation, "progress_done": 0, "progress_total": 0}
        if operation == "inspect_fmod":
            self._pending_fmod_check = None
        self._emit_job(job_id, operation, "running")
        return {"job_id": job_id, "operation": operation, "status": "running", **self._context()}

    def _chain(self, *operations):
        """链路续跑：按序尝试下一个作业（第一个能起的就用）。"""
        for operation in operations:
            if operation == "preview_air_distribution" and not self._distribution_applicable():
                continue
            try:
                return self._start(operation, self._argument_for(operation))
            except ProjectOpsError:
                continue
        return None

    def _on_finished(self, job_id, result, error):
        job = self._jobs.pop(job_id, None)
        if job is None:
            return
        operation = job["operation"]
        if self._pending_fmod_check is not None and operation in ("inspect_fmod", "preview_fmod_sync"):
            self._emit_job(job_id, operation, "cancelled", detail="FMOD 路径已更改，旧检查结果已失效。")
            self._inspect_when_idle()
            self._emit_state()
            return
        result = result or {}
        if operation == "synchronize_fmod_assets" and result.get("status") == "failed":
            error = error or result.get("error") or result.get("message")
        cancelled = bool(result.get("cancelled")) or result.get("status") == "cancelled"
        status = "cancelled" if cancelled else ("failed" if error else "succeeded")
        open_all_path = (self._all_output_path if status == "succeeded"
                         and operation == "synchronize_fmod_assets"
                         and self._distribution_applicable() else "")
        detail = str(error or "")
        reported_status = status
        if operation == "fmod_build" and status == "succeeded" and result.get("status") != "succeeded":
            # A normal worker return is not necessarily a successful FMOD build.
            # Keep the full backend result for review, but emit a truthful UI terminal event.
            reported_status = "failed"
            detail = str(result.get("message") or "FMOD build did not confirm new Bank files.")
        self._emit_job(job_id, operation, reported_status,
                       code="pack_failed" if reported_status == "failed" else "",
                       detail=detail, open_all_path=open_all_path)
        if operation == "fmod_build" and status in ("failed", "cancelled"):
            self._last_build = {"status": status, "message": detail or str(result.get("message") or "")}
        if status == "failed":
            # 失败不覆盖已有可信投影；核对/检查类自身状态转 failed（面板要能显示为什么）。
            self._append_log(str(error), emit_job=job_id)
            if operation == "check_products":
                self.audit_view = {"state": "failed", "signature": "", "alignment_ok": False,
                              "ready": 0, "total": 0, "issue_count": 1,
                              "issues": [{"status": "error", "section": "", "category": "",
                                          "trigger": "", "filename": "", "expected_path": "",
                                          "current_path": "", "message": str(error)}],
                              "groups": [], "errors": [str(error)],
                              "language": self.session["language"], "root": ""}
                if self._distribution_applicable():
                    self._audit_raw = {}
                    self._external_raw, self._external_signature = {}, ""
                    self._reset_distribution_from_audit({})
            elif operation == "inspect_fmod":
                self._fmod_raw = {}
                self._mapping_signature = ""
                self.fmod.update(state="failed", can_build=False, can_debug=False,
                                 mapping=self._mapping_projection({}), message=str(error), project_error=str(error))
        elif status == "cancelled":
            self._append_log("cancelled", emit_job=job_id)
            if operation == "fmod_build" and (result.get("land_assets") or result.get("bank_save_status")):
                self._apply_result(operation, result)
        else:
            self._apply_result(operation, result)
            if operation == "check_products":
                if self._distribution_applicable() and self._audit_raw.get("alignment_ok"):
                    self._chain("preview_air_distribution", "inspect_fmod")
                else:
                    self._chain("inspect_fmod")
            elif (operation in ("preview_air_distribution", "synchronize_fmod_assets")
                    or operation == "fmod_build" and self.session["category"] != "land"):
                self._chain("inspect_fmod")
            elif operation in ("distribute_air_exports", "accept_external_products"):
                self._chain("check_products")
        self._inspect_when_idle()
        self._emit_state()

    def _reset_distribution_from_audit(self, audit):
        self._distribution_raw, self._distribution_signature = {}, ""
        self.distribution = {}
        if audit.get("items") and not audit.get("alignment_ok"):
            missing = sum(item["status"] == "missing" for item in audit["items"])
            ready = audit["ready"]
            self.distribution = self._project_distribution({
                "counts": {"ready": ready, "missing": missing,
                           "invalid": audit["total"] - ready - missing},
            })

    def _apply_result(self, operation, result):
        if operation == "check_products":
            self._audit_raw = result
            self.audit_view = self._project_audit(result)
            if self._distribution_applicable():
                self._reset_distribution_from_audit(result)
            context = result.get("_context")
            self._all_output_path = ""
            if context and context["config"].get("category") == "air":
                from voicepack_backend.export_settings import export_directory
                destination = export_directory(self.session["path"], context["config"],
                    context["settings"], language=context["config"]["language"], air=True)
                if destination.name == "all":
                    self._all_output_path = str(destination)
            self._external_raw, self._external_signature = {}, ""
        elif operation == "inspect_fmod":
            self._fmod_raw = result
            self.fmod = self._project_fmod(result)
        elif operation == "preview_fmod_sync":
            mapping = result or {}
            self._fmod_raw = dict(self._fmod_raw or {}, asset_mapping=mapping)
            self.fmod = self._project_fmod(self._fmod_raw) if self._fmod_raw else self.fmod
            self._mapping_signature = str(mapping.get("signature") or "")
        elif operation == "synchronize_fmod_assets":
            self._append_log(str(result.get("message") or result.get("status") or ""))
            for path in result.get("updated") or []:
                self._append_log(str(path))
            for path in result.get("backups") or []:
                self._append_log("backup: %s" % path)
            if result.get("manifest_path"):
                self._append_log("restore manifest: %s" % result["manifest_path"])
            self._mapping_signature = ""
        elif operation == "preview_air_distribution":
            # The worker adds its operation tag to the result envelope after
            # the distributor signs the plan. Do not feed it back as signed data.
            self._distribution_raw = {key: value for key, value in result.items() if key != "operation"}
            self._distribution_signature = str(result.get("input_signature") or "")
            self.distribution = self._project_distribution(result)
        elif operation == "distribute_air_exports":
            detail = result.get("message") or result.get("status")
            if detail:
                self._append_log(f"空战分配 · {detail}")
            self._distribution_signature = ""
            self.distribution = dict(self.distribution or {}, state="applied")
        elif operation == "preview_external_products":
            self._external_raw = result
            self._external_signature = str(result.get("input_signature") or "")
        elif operation == "accept_external_products":
            self._append_log("accepted=%s" % result.get("accepted", 0))
            self._external_raw, self._external_signature = {}, ""
        elif operation == "fmod_build":
            self._last_build = {
                "status": str(result.get("status") or ""),
                "exit_code": result.get("exit_code"),
                "output_paths": [str(p) for p in (result.get("output_paths") or [])][:PACK_OUTPUT_LIMIT],
                "outputs": [str(p) for p in (result.get("outputs") or [])][:PACK_OUTPUT_LIMIT],
                "log_path": str(result.get("log_path") or ""),
                "message": str(result.get("message") or ""),
            }
            if result.get("bank_save_status"):
                self._last_build.update(bank_save_status=result["bank_save_status"],
                                        saved_banks=result.get("saved_banks", []),
                                        bank_directory=result.get("bank_directory", ""))
            if result.get("bank_save_status") == "succeeded":
                self._bank_directory = result["bank_directory"]
            land_assets = result.get("land_assets")
            if land_assets is not None:
                self._last_build["land_assets"] = dict(land_assets)
                self._last_build["land_asset_report"] = str(result.get("land_asset_report") or "")
            if result.get("status") == "succeeded" and not result.get("cancelled"):
                candidates = self._bank_candidates(result.get("outputs"))
                if candidates:
                    self._completed_bank_candidates = candidates
            self._append_log(str(result.get("message") or ""))
            self._append_log("exit_code=%s" % result.get("exit_code"))
            for path in result.get("output_paths") or []:
                self._append_log(str(path))
            if result.get("log_path"):
                self._append_log("build log: %s" % result["log_path"])
        elif operation == "save_fmod_association":
            association = result.get("association") or {}
            self._association = {"project_path": str(association.get("project_path") or ""),
                                 "platform": str(association.get("platform") or ""),
                                 "revision": int(association.get("revision") or 0)}
            self._refresh_fmod()

    # ------------------------------------------------------------ 投影纯函数

    @staticmethod
    def _bank_candidates(outputs):
        """与原作者入口同口径：只有本次成功构建实际返回的 bank，不探测目录。"""
        if not isinstance(outputs, (list, tuple)):
            return []
        candidates, seen = [], set()
        for raw in outputs:
            if not isinstance(raw, (str, os.PathLike)):
                return []
            path = Path(raw)
            if not path.is_absolute() or path.suffix.lower() != ".bank":
                return []
            key = os.path.normcase(os.path.abspath(os.fspath(path)))
            if key not in seen:
                seen.add(key)
                candidates.append({"path": str(path), "relative_path": path.name})
        return candidates

    @staticmethod
    def _display_section(row):
        section = str(row.get("section") or "")
        return "radio" if section in ("radio", "information", "situation", "additional_01") else section

    @staticmethod
    def _page_bounds(payload):
        offset, limit = payload.get("offset", 0), payload.get("limit", 120)
        if type(offset) is not int or offset < 0:
            raise ProjectOpsError("bad_params", {"field": "offset"})
        if type(limit) is not int or not 1 <= limit <= PACK_ROWS_LIMIT:
            raise ProjectOpsError("bad_params", {"field": "limit"})
        return offset, limit

    @staticmethod
    def _row_key(row):
        identity = [row.get(field, "") for field in
            ("item_id", "status", "section", "category", "trigger", "filename", "expected_path", "current_path")]
        return hashlib.sha256(json.dumps(identity, ensure_ascii=False,
            separators=(",", ":")).encode("utf-8")).hexdigest()

    @staticmethod
    def _issue_row(row):
        expected = row.get("expected_path")
        if isinstance(expected, list):
            expected = "\n".join(str(item) for item in expected)
        return {
            "item_id": str(row.get("item_id") or ""),
            "status": str(row.get("status") or ""),
            "section": str(row.get("section") or ""),
            "category": str(row.get("category") or ""),
            "trigger": str(row.get("trigger") or ""),
            "filename": str(row.get("filename") or ""),
            "expected_path": str(expected or ""),
            "current_path": str(row.get("current_path") or ""),
            "message": str(row.get("message") or ""),
        }

    def _project_audit(self, result):
        issues = [self._issue_row(row) for row in (result.get("issues") or [])]
        return {
            "state": "ready",
            "signature": str(result.get("signature") or ""),
            "alignment_ok": bool(result.get("alignment_ok")),
            "ready": int(result.get("ready") or 0),
            "total": int(result.get("total") or 0),
            "issue_count": len(issues),
            "issues": issues[:PACK_ISSUE_LIMIT],
            "groups": [{"section": str(g.get("section") or ""),
                        "category": str(g.get("category") or ""),
                        "ready": int(g.get("ready") or 0),
                        "total": int(g.get("total") or 0)}
                       for g in (result.get("groups") or [])],
            "errors": [str(item) for item in (result.get("errors") or [])][:5],
            "language": str(result.get("language") or ""),
            "root": str(result.get("root") or ""),
        }

    def _mapping_projection(self, mapping):
        mapping = mapping or {}

        def count(key):
            value = mapping.get(key)
            return len(value) if isinstance(value, list) else 0

        return {
            "rwr_modes": [value for value in (mapping.get("rwr_modes") or [])
                          if value in ("stock", "no_loop")],
            "rwr_no_loop_error": str(mapping.get("rwr_no_loop_error") or ""),
            "verified": bool(mapping.get("verified")),
            "can_synchronize": bool(mapping.get("can_synchronize")),
            "required_count": int(mapping.get("required_count") or count("products")),
            "registered_count": int(mapping.get("registered_count") or 0),
            "matched_count": int(mapping.get("matched") or 0),
            "mapping_count": count("mappings"),
            "missing_count": count("missing"),
            "mismatch_count": count("mismatches"),
            "unmapped_count": count("unmapped"),
            "metadata_error_count": count("metadata_errors"),
            "asset_warning_paths": [row["relative_path"] for row in mapping.get("asset_warnings", [])],
            "scope": str(mapping.get("scope") or ""),
            "message": str(mapping.get("message") or ""),
            "signature": str(mapping.get("signature") or ""),
            "assets_root": str(mapping.get("assets_root") or ""),
        }

    def _project_fmod(self, result):
        association = result.get("association") or self._association
        selection = result.get("selection") or {}
        self._association = {"project_path": str(association.get("project_path") or ""),
                             "platform": str(association.get("platform") or ""),
                             "revision": int(association.get("revision") or 0)}
        return {
            "state": "ready" if result.get("can_build") else "failed",
            "executable": str(result.get("executable") or ""),
            "executable_error": str(result.get("executable_error") or ""),
            "version": str(result.get("version") or ""),
            "project_path": str(result.get("project_path") or ""),
            "project_error": str(result.get("project_error") or ""),
            "build_error": str(result.get("build_error") or ""),
            "can_build": bool(result.get("can_build")),
            "can_debug": bool(result.get("can_debug")),
            "platforms": [str(item) for item in (result.get("platforms") or [])][:PACK_PLATFORM_LIMIT],
            "platform": str(result.get("platform") or ""),
            "output_paths": [str(item) for item in (result.get("output_paths") or [])][:PACK_OUTPUT_LIMIT],
            "message": str(result.get("message") or ""),
            "selection_source": str(selection.get("source") or ""),
            "association": dict(self._association),
            "mapping": self._mapping_projection(result.get("asset_mapping")),
        }

    def _project_distribution(self, result):
        issues = [{"trigger_id": str(row.get("trigger_id") or ""),
                   "filename": str(row.get("filename") or ""),
                   "status": str(row.get("status") or ""),
                   "code": str(row.get("code") or ""),
                   "reason": str(row.get("reason") or "")}
                  for row in (result.get("issues") or []) if isinstance(row, dict)]
        targets = []
        for row in (result.get("targets") or [])[:4]:
            if not isinstance(row, dict):
                continue
            targets.append({"name": str(row.get("name") or ""),
                            "expected": int(row.get("expected") or 0),
                            "missing": len(row.get("missing") or []),
                            "overwrites": len(row.get("overwrites") or []),
                            "unchanged": len(row.get("unchanged") or []),
                            "extras": len(row.get("extras") or [])})
        return {
            "applicable": True,
            "state": "ready",
            "ok": bool(result.get("ok")),
            "already_satisfied": bool(result.get("already_satisfied")),
            "counts": {str(key): int(value) for key, value in (result.get("counts") or {}).items()},
            "issue_count": len(issues),
            "issues": issues[:PACK_DISTRIBUTION_ISSUE_LIMIT],
            "targets": targets,
            "signature": str(result.get("input_signature") or ""),
            "message": "",
        }

    # ---------------------------------------------------------------- 动作

    def audit_rows(self, payload):
        """读取已完成核对快照，既不重跑 audit，也不重新打开任何成品文件。"""
        self._require_context(payload)
        signature = str(payload.get("expected_signature") or "")
        if not signature or signature != self._audit_raw.get("signature"):
            raise ProjectOpsError("pack_not_ready", {"reason": "preview_stale"})
        mode = payload.get("mode", "issues")
        if mode not in ("issues", "all"):
            raise ProjectOpsError("bad_params", {"field": "mode"})
        offset, limit = self._page_bounds(payload)
        raw = self._audit_raw
        source = raw.get("issues") or []
        if mode == "all":
            source = list(raw.get("items") or [])
            # 与原页面 all 视图一致：额外错误/警告不能被 expected items 遮掉。
            def native_key(row):
                normalized = self._issue_row(row)
                return tuple(normalized[key] for key in
                    ("status", "expected_path", "current_path", "trigger"))
            seen = {native_key(row) for row in source}
            for row in raw.get("issues") or []:
                key = native_key(row)
                if key not in seen:
                    source.append(row)
                    seen.add(key)
        rows = [self._issue_row(row) for row in source]
        total = len(rows)
        section, category = str(payload.get("section") or ""), str(payload.get("category") or "")
        rows = [row for row in rows if (not section or self._display_section(row) == section)
                and (not category or row["category"] == category)]
        matched = len(rows)
        page = []
        for row in rows[offset:offset + limit]:
            page.append(dict(row, row_key=self._row_key(row), display_section=self._display_section(row)))
        return {**self._context(), "signature": signature, "mode": mode,
                "total": total, "matched": matched, "offset": offset,
                "returned": len(page), "truncated": offset + len(page) < matched,
                "expected_total": int(raw.get("total") or 0), "ready": int(raw.get("ready") or 0),
                "issue_count": len(raw.get("issues") or []),
                "groups": copy.deepcopy(self._project_audit(raw)["groups"]), "items": page}

    def distribution_details(self, payload):
        """只分页投影已冻结的分配预览；覆盖确认仍由原签名/发布链裁决。"""
        self._require_context(payload)
        signature = str(payload.get("expected_input_signature") or "")
        if not signature or signature != self._distribution_signature:
            raise ProjectOpsError("pack_not_ready", {"reason": "preview_stale"})
        offset, limit = self._page_bounds(payload)
        target_filter, kind_filter = str(payload.get("target") or ""), str(payload.get("kind") or "")
        kinds = ("missing", "overwrites", "unchanged", "extras")
        if kind_filter and kind_filter not in kinds:
            raise ProjectOpsError("bad_params", {"field": "kind"})
        rows, targets = [], []
        for target in self._distribution_raw.get("targets") or []:
            name = str(target.get("name") or "")
            targets.append({"name": name, "path": str(target.get("path") or ""),
                "expected": int(target.get("expected") or 0),
                **{kind: len(target.get(kind) or []) for kind in kinds}})
            for kind in kinds:
                for value in target.get(kind) or []:
                    row = {key: str(value.get(key) or "") for key in
                        ("filename", "path", "source_path", "reason", "trigger_id")} if isinstance(value, dict) else {
                            "filename": str(value), "path": str(value), "source_path": "", "reason": "", "trigger_id": ""}
                    rows.append(dict(row, target=name, kind=kind))
        total = len(rows)
        rows = [row for row in rows if (not target_filter or row["target"] == target_filter)
                and (not kind_filter or row["kind"] == kind_filter)]
        page = rows[offset:offset + limit]
        return {**self._context(), "signature": signature,
                "source_root": str(self._distribution_raw.get("source_root") or ""),
                "targets": targets, "items": page, "total": total, "matched": len(rows),
                "offset": offset, "returned": len(page), "truncated": offset + len(page) < len(rows)}

    def external_preview(self, payload=None):
        self._require_context(payload or {})
        self._require_idle()
        if not self._distribution_applicable():
            raise ProjectOpsError("pack_not_ready", {"reason": "distribution_not_applicable"})
        return self._start("preview_external_products", self._argument_for("preview_external_products"))

    def external_apply(self, expected_signature, confirmed=False, payload=None):
        self._require_context(payload or {})
        self._require_idle()
        if confirmed is not True:
            return {"applied": False, **self._context()}
        signature = str(expected_signature or "")
        if not self._distribution_applicable() or not signature or signature != self._external_signature:
            raise ProjectOpsError("pack_not_ready", {"reason": "preview_stale"})
        if not self._external_raw.get("ok"):
            raise ProjectOpsError("pack_not_ready", {"reason": "distribution_required"})
        return self._start("accept_external_products", self._argument_for("accept_external_products"))

    def audit(self):
        self._require_session()
        self._require_idle()
        return self._start("check_products", self._argument_for("check_products"))

    def inspect(self):
        self._require_session()
        self._require_idle()
        return self._start("inspect_fmod", self._argument_for("inspect_fmod"))

    def save_association(self, fmod_project, platform, expected_revision):
        from voicepack_backend.fmod import save_fmod_association

        self._require_session()
        self._require_idle()
        if not isinstance(fmod_project, str) or not fmod_project.strip():
            raise ProjectOpsError("bad_params", {"field": "fmod_project"})
        if type(expected_revision) is not int or expected_revision < 0:
            raise ProjectOpsError("pack_not_ready", {"reason": "revision_missing"})
        try:
            association = save_fmod_association(self.session["path"], fmod_project.strip(),
                                                platform if isinstance(platform, str) else "",
                                                expected_revision=expected_revision)
        except (OSError, ValueError) as exc:
            raise ProjectOpsError("pack_failed", {"detail": str(exc)})
        self._apply_result("save_fmod_association", {"association": association})
        return {"association": dict(association)}

    def save_group_gain(self, payload):
        from voicepack_backend.fmod import load_fmod_preferences, save_fmod_group_gain

        self._require_context(payload)
        self._require_idle()
        group = payload.get("group")
        if self.session["category"] != "air" or group not in ("vws", "rwr", "kill"):
            raise ProjectOpsError("bad_params", {"field": "group"})
        try:
            self._group_gains = save_fmod_group_gain(self.session["path"], group, payload.get("gain"),
                                                     payload.get("expected_gain"))
        except (OSError, ValueError) as exc:
            try:
                _, self._group_gains = load_fmod_preferences(self.session["path"])
            except (OSError, ValueError):
                self._group_gains = None
            self._emit_state()
            raise ProjectOpsError("pack_failed", {"detail": str(exc)})
        return {"group_gains_db": dict(self._group_gains)}

    def sync_preview(self):
        self._require_session()
        self._require_idle()
        if self.session["category"] == "land":
            raise ProjectOpsError("pack_failed", {"detail": "陆战素材只随构建任务一次对照并原地替换。"})
        blockers = self._build_blockers()
        reason = self._first(blockers, "audit_missing", "audit_not_aligned",
                             "fmod_invalid", "fmod_mapping_unverified")
        if reason:
            raise ProjectOpsError("pack_not_ready", {"reason": reason})
        return self._start("preview_fmod_sync", self._argument_for("preview_fmod_sync"))

    def sync_apply(self, expected_mapping_signature):
        self._require_session()
        self._require_idle()
        signature = str(expected_mapping_signature or "")
        if not signature or signature != self._mapping_signature:
            raise ProjectOpsError("pack_not_ready", {"reason": "preview_stale"})
        mapping = (self.fmod or {}).get("mapping") or {}
        if not mapping.get("can_synchronize"):
            raise ProjectOpsError("pack_not_ready", {"reason": "fmod_mapping_unverified"})
        return self._start("synchronize_fmod_assets",
                           self._argument_for("synchronize_fmod_assets"))

    def build(self, rwr_beep_mode="stock", *, land_replace_prompt=False):
        self._require_session()
        self._require_idle()
        if self.session["category"] == "land" and land_replace_prompt is not True:
            raise ProjectOpsError("pack_failed", {"detail": "请使用支持陆战素材清理和缺成品确认的新前端再构建。"})
        blockers = self._build_blockers()
        if blockers:
            raise ProjectOpsError("pack_not_ready", {"reason": blockers[0]})
        if rwr_beep_mode not in ("stock", "no_loop"):
            raise ProjectOpsError("pack_failed", {"detail": "Unsupported RWR mode."})
        arguments = self._argument_for("fmod_build", rwr_beep_mode=rwr_beep_mode)
        if self.session["category"] == "air":
            arguments["group_gains_db"] = dict(self._group_gains)
        job = self._start("fmod_build", arguments)
        self._last_build = {}
        return job

    def build_cancel(self):
        self._require_session()
        current = self._current_job()
        if current is None or current["operation"] != "fmod_build":
            return {"cancelled": False}
        token = self._core().pending.get(current["job_id"])
        if token is None:
            raise ProjectOpsError("pack_job_unknown", {"job_id": current["job_id"]})
        token.set()
        if self._jobs[current["job_id"]].pop("land_missing_choice", None):
            self._emit_state()
        self._append_log("cancel requested", emit_job=current["job_id"])
        return {"cancelled": True, "job_id": current["job_id"]}

    def debug_open(self):
        self._require_session()
        self._require_idle()
        fmod = self.fmod or {}
        if not fmod.get("can_debug"):
            raise ProjectOpsError("pack_not_ready", {"reason": "fmod_invalid"})
        return self._start("open_fmod_debug", self._argument_for("open_fmod_debug"))

    def distribution_preview(self):
        self._require_session()
        self._require_idle()
        if not self._distribution_applicable():
            raise ProjectOpsError("pack_not_ready", {"reason": "distribution_not_applicable"})
        if not self._audit_raw:
            raise ProjectOpsError("pack_not_ready", {"reason": "audit_missing"})
        return self._start("preview_air_distribution",
                           self._argument_for("preview_air_distribution"))

    def distribution_apply(self, expected_input_signature):
        self._require_session()
        self._require_idle()
        signature = str(expected_input_signature or "")
        if not signature or signature != self._distribution_signature:
            raise ProjectOpsError("pack_not_ready", {"reason": "preview_stale"})
        if not (self.distribution or {}).get("ok"):
            raise ProjectOpsError("pack_not_ready", {"reason": "distribution_required"})
        return self._start("distribute_air_exports",
                           self._argument_for("distribute_air_exports"))

    # ---------------------------------------------------------------- 收尾

    def cancel_all(self):
        if self._coordinator is not None:
            self._coordinator.cancel_all()

    def has_running_write(self):
        return any(job["operation"] in WRITE_OPERATIONS for job in self._jobs.values())
