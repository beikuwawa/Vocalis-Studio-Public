"""工具枢纽（工具台页六个面板）的服务侧投影与迁移向导作业。

六个遗留工具从独立 Widgets 窗口收敛进主窗口后，服务侧只提供**数据**：

- 只读投影：工具包注册表与安装日志、手动导出失败清单、视频素材库。全部同步返回、
  只投影界面需要的字段，大列表截断并如实回报总数。
- 迁移向导：`plan → execute` 两步都走 QThreadPool 作业 + `tools.migration.state`
  事件。原因是 `project_migration` / `compact_migration` 会复制整个项目，几分钟都
  正常；而服务线程串行执行所有 op（service_main.py 文件头），在这里同步跑等于把
  整个服务卡死。
- 不新开窗口、不起 subprocess、不持有界面状态：选中签与面板可见性归前端。

迁移的判定一律交回 `voicepack_backend`：模式选择沿用 Widgets 迁移对话框的口径
（layout_version 2 且还不是精简存储 → 可选「备份并精简」，默认目标
`<源目录>_规范化`），这里只做参数校验、摘要投影与事件推送。
"""

from __future__ import annotations

import copy
import os
import threading
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from voicepack_service.project_ops import ProjectOps, ProjectOpsError

#: 素材库里当作「视频」的扩展名（与裁剪工具同一批容器；探测交给后续 op，不做 ffprobe）。
VIDEO_SUFFIXES = frozenset({
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".wmv", ".m4v", ".ts",
})
#: 素材扫描上限（只投影名字/大小/时间，超出的如实标记 truncated）。
CLIP_SCAN_LIMIT = 200
#: 手动失败清单投影上限。
MANUAL_ROW_LIMIT = 100
#: 迁移预检诊断投影上限（总数另回）。
MIGRATION_DIAGNOSTIC_LIMIT = 20
#: 作业进度事件的节流粒度（比例变化小于它就丢弃，几千个文件也不刷屏）。
PROGRESS_STEP = 0.02


def migration_capability(root) -> str:
    """这个项目能做什么迁移：copy（旧布局复制规范化）/ compact（备份并精简）/ none。

    口径与 Widgets 迁移对话框一致，判定交回 project_paths：
    - layout_version == 2 且还不是精简存储 → compact；
    - layout_version == 2 且已是精简存储 → none（后端会拒「重复规范化」）；
    - 其余（旧布局）→ copy。
    """
    from pathlib import Path

    from voicepack_backend.project_paths import compact_storage, read_project_descriptor

    try:
        descriptor = read_project_descriptor(Path(root))
    except Exception:  # noqa: BLE001 - 描述符坏了同样没有可做的迁移
        return "none"
    if descriptor.get("layout_version") != 2:
        return "copy"
    try:
        return "none" if compact_storage(descriptor=descriptor) else "compact"
    except Exception:  # noqa: BLE001
        return "none"


class _MigrationSignals(QObject):
    """作业线程 → 服务主线程（queued）。"""

    state = Signal(object)
    #: 完整预检计划只回主线程留存（供 execute 冻结使用），绝不过 IPC。
    planned = Signal(object)
    completed = Signal(object)
    reviewed = Signal(object)


class _MigrationJob(QRunnable):
    """预检或执行一次项目迁移；所有业务判定都在 voicepack_backend 里。"""

    def __init__(self, kind, source, mode, plan, signals, cancelled, *,
                 destination=None, record_path=None) -> None:
        super().__init__()
        self.kind = kind
        self.source = source
        self.mode = mode
        self.plan = plan
        self.signals = signals
        self.cancelled = cancelled
        self.destination = destination
        self.record_path = record_path

    # ---- 进度：不同后端回调的形状不同，统一成 done/total/ratio ----
    def _progress(self, stage, done=0, total=0):
        ratio = (done / total) if total else 0.0
        if stage == self._last_stage and abs(ratio - self._last_ratio) < PROGRESS_STEP:
            return
        self._last_stage = stage
        self._last_ratio = ratio
        self.signals.state.emit({
            "phase": "running",
            "stage": stage,
            "done": int(done),
            "total": int(total),
            "ratio": round(ratio, 4),
        })

    def _plan_progress(self, info):
        stage = str((info or {}).get("stage") or "planning")
        self._progress(stage, (info or {}).get("files") or 0, 0)

    def run(self) -> None:
        self._last_stage = ""
        self._last_ratio = -1.0
        try:
            if self.kind == "plan":
                self._run_plan()
            elif self.kind == "execute":
                self._run_execute()
            elif self.kind == "resume":
                self._run_resume()
            elif self.kind == "recover":
                self._run_recover()
            elif self.kind == "rollback.review":
                self._run_rollback_review()
            elif self.kind == "rollback.apply":
                self._run_rollback_apply()
        except Exception as exc:  # noqa: BLE001 - 后端异常一律落成失败事件，服务不倒
            code = "migration_cancelled" if self.cancelled.is_set() else "migration_failed"
            state = {"phase": "failed", "error_code": code, "detail": str(exc),
                     "operation": self.kind}
            if self.source is not None:
                state["source"] = str(self.source)
            if self.record_path is not None:
                state["record_path"] = str(self.record_path)
            if self.plan:
                from voicepack_backend.project_migration import MARKER
                from voicepack_backend.compact_migration import MARKER as COMPACT_MARKER
                state.update({key: self.plan.get(key) for key in
                    ("source", "destination", "project_id", "migration_id")})
                compact = self.plan.get("kind") == "compact-v1"
                stage = self.plan.get("stage_path") if compact else None
                if not compact and self.plan.get("destination") and self.plan.get("migration_id"):
                    stage = Path(self.plan["destination"]).parent / (".vocalis-migrating-" + self.plan["migration_id"])
                if stage:
                    journal = Path(stage) / (COMPACT_MARKER if compact else MARKER)
                    if journal.is_file():
                        state["journal"] = str(journal)
            self.signals.state.emit(state)

    def _run_plan(self) -> None:
        from voicepack_backend.compact_migration import plan_compact
        from voicepack_backend.project_migration import build_migration_plan

        compact_mode = self.mode == "compact"
        target = self.destination or self.source.with_name(self.source.name + "_规范化")
        plan = (plan_compact(self.source, cancelled=self.cancelled.is_set,
                             progress=self._plan_progress)
                if compact_mode else
                build_migration_plan(self.source, Path(target),
                                     cancelled=self.cancelled.is_set,
                                     progress=self._plan_progress))
        self._planned(plan)

    def _planned(self, plan):
        compact_mode = plan.get("kind") == "compact-v1"
        capability = migration_capability(self.source)
        diagnostics = plan.get("diagnostics") or []
        blocking = [row for row in diagnostics if row.get("blocking")]
        summary = {
            "phase": "planned",
            "mode": "compact" if compact_mode else "copy",
            "capability": capability,
            "compact_supported": capability == "compact",
            "source": str(plan.get("source") or ""),
            "destination": str(plan.get("destination") or ""),
            "project_id": str(plan.get("project_id") or ""),
            "migration_id": str(plan.get("migration_id") or ""),
            "plan_sha256": str(plan.get("plan_sha256") or ""),
            "backup": str(plan.get("backup") or ""),
            "file_count": int(plan.get("file_count") or 0),
            "total_bytes": int(plan.get("total_bytes") or 0),
            "free_bytes": int(plan.get("free_bytes") or 0),
            "blocking": len(blocking),
            "diagnostic_count": len(diagnostics),
            "diagnostics": [
                {"path": str(row.get("path") or ""),
                 "reason": str(row.get("reason") or ""),
                 "blocking": bool(row.get("blocking"))}
                for row in diagnostics[:MIGRATION_DIAGNOSTIC_LIMIT]
            ],
        }
        self.signals.planned.emit((plan, summary))

    def _run_execute(self) -> None:
        from voicepack_backend.compact_migration import execute_compact_migration
        from voicepack_backend.project_migration import execute_migration

        compact_mode = (self.plan or {}).get("kind") == "compact-v1"
        execute = execute_compact_migration if compact_mode else execute_migration
        result = execute(self.plan, cancelled=self.cancelled.is_set,
                         progress=self._execute_progress, resume=True)
        # A late cancel must not hide a directory the backend already published.
        self.signals.completed.emit(result)

    def _record(self, *, rollback=False):
        from voicepack_backend.storage import read_json
        data = read_json(self.record_path)
        field = "destination" if rollback else "source"
        if not isinstance(data, dict) or not data.get(field) or Path(data[field]).resolve() != self.source:
            raise ValueError("恢复记录不属于所选项目")
        return data

    def _run_resume(self):
        from voicepack_backend.project_migration import MARKER
        from voicepack_backend.compact_migration import MARKER as COMPACT_MARKER
        from voicepack_backend.storage import read_json
        data = self._record()
        marker = self.record_path.name in (MARKER, COMPACT_MARKER)
        if marker and data.get("status") in ("publishing", "published_index_pending", "completed", "ready_to_publish"):
            self._run_recover()
            return
        plan = read_json(self.record_path.parent / "plan.json") if marker else data
        required = {"source", "destination", "project_id", "migration_id", "plan_sha256", "files", "diagnostics"}
        if not isinstance(plan, dict) or required - plan.keys():
            raise ValueError("恢复清单缺少字段：" + ", ".join(sorted(required - (plan.keys() if isinstance(plan, dict) else ()))))
        if Path(plan["source"]).resolve() != self.source:
            raise ValueError("恢复清单不属于所选项目")
        self._planned(plan)

    def _run_recover(self):
        from voicepack_backend.project_migration import recover_published_migration
        self._record()
        result = recover_published_migration(self.record_path)
        self.signals.completed.emit(result)

    def _run_rollback_review(self):
        from voicepack_backend.project_migration import recover_published_migration, rollback_difference
        self._record(rollback=True)
        result = recover_published_migration(self.record_path)
        difference = rollback_difference(self.record_path)
        self.signals.reviewed.emit({"result": result, "difference": difference})

    def _run_rollback_apply(self):
        from voicepack_backend.project_migration import restore_original
        self._record(rollback=True)
        result = restore_original(self.record_path, acknowledged_new_data=True,
                                  cancelled=self.cancelled.is_set)
        result.update(source=result["destination"], destination=result["source"], rollback=True)
        self.signals.completed.emit(result)

    def _execute_progress(self, info):
        info = info or {}
        done = info.get("completed") or 0
        total = info.get("total") or 0
        self._progress(str(info.get("stage") or "copying"), done, total)


class ToolsOps:
    """工具枢纽的数据面（无界面状态；同一时刻只允许一个迁移作业）。"""

    def __init__(self, project_ops=None, *, busy_check=None,
                 migration_guard=None, migration_commit=None) -> None:
        self.project_ops = project_ops or ProjectOps()
        self._busy_check = busy_check
        self._migration_guard = migration_guard
        self._migration_commit = migration_commit
        self._send_event = None
        self._signals = _MigrationSignals()
        self._signals.state.connect(self._forward_state)
        self._signals.planned.connect(self._on_planned)
        self._signals.completed.connect(self._on_completed)
        self._signals.reviewed.connect(self._on_rollback_reviewed)
        self._job = None            # {"cancelled": Event}
        self._plan = None           # 完整 plan 只在服务侧留一份
        self._last = {}             # 最近一次投影（重开面板时回填）
        self._rollback = None       # 已展示的恢复差异；原后端在 apply 时重新核对
        self._manual_ops = None     # 手动调整域（懒建）
        self._packages_ops = None   # 工具包域（懒建）
        self._clip_ops = None       # 视频裁剪域（懒建）
        self._video_ops = None      # B 站视频下载域（懒建）
        self._installer_ops = None  # 组件安装器域（懒建）
        self._patch_ops = None

    # ---- 事件 ----
    def bind_events(self, send):
        self._send_event = send
        if self._manual_ops is not None:
            self._manual_ops.bind_events(send)
        if self._packages_ops is not None:
            self._packages_ops.bind_events(send)
        if self._clip_ops is not None:
            self._clip_ops.bind_events(send)
        if self._video_ops is not None:
            self._video_ops.bind_events(send)
        if self._installer_ops is not None:
            self._installer_ops.bind_events(send)

    def cancel_all(self) -> None:
        """服务收尾：把工具域所有在飞的作业取消令牌置位，安装器顺带杀进程树。

        `serve()` 的 finally 原来只收 pack/author/设备探测，四个面板与迁移不在其列；
        前端 `hasActiveWork()` 虽然会先弹确认，但确认后仍需服务端真的把活儿停掉，
        否则 `InstallerOps._ProcJob`（daemon 线程）会留在退出流程之外继续写 `tool/`。
        只动已懒建出来的域，不为了取消而构造一个新域。
        """
        for ops in (self._manual_ops, self._packages_ops, self._clip_ops, self._video_ops,
                    self._installer_ops, self._patch_ops):
            if ops is None:
                continue
            try:
                ops.cancel()
            except Exception:  # noqa: BLE001 - 收尾必须跑完，单域取消失败不能吞掉其它域
                pass
        job = self._job
        if job is not None:
            job.get("cancelled", threading.Event()).set()

    def manual(self):
        """手动调整域（懒建；与迁移共用同一 ProjectOps 的「已打开项目」）。"""
        if self._manual_ops is None:
            from voicepack_service.manual_ops import ManualOps

            self._manual_ops = ManualOps(self.project_ops)
            if self._send_event is not None:
                self._manual_ops.bind_events(self._send_event)
        return self._manual_ops

    def packages(self):
        """工具包域（懒建；写操作带忙门）。"""
        if self._packages_ops is None:
            from voicepack_service.toolpack_ops import ToolPackagesOps

            self._packages_ops = ToolPackagesOps(busy_check=self._busy_check)
            if self._send_event is not None:
                self._packages_ops.bind_events(self._send_event)
        return self._packages_ops

    def clip(self):
        """视频裁剪域（懒建）。"""
        if self._clip_ops is None:
            from voicepack_service.clip_ops import ClipOps

            self._clip_ops = ClipOps()
            if self._send_event is not None:
                self._clip_ops.bind_events(self._send_event)
        return self._clip_ops

    def video_download(self):
        """B 站视频下载域（懒建）。"""
        if self._video_ops is None:
            from voicepack_service.video_download_ops import VideoDownloadOps

            self._video_ops = VideoDownloadOps()
            if self._send_event is not None:
                self._video_ops.bind_events(self._send_event)
        return self._video_ops

    def installer(self):
        """组件安装器域（懒建；子进程全部无窗口）。"""
        if self._installer_ops is None:
            from voicepack_service.installer_ops import InstallerOps

            self._installer_ops = InstallerOps()
            if self._send_event is not None:
                self._installer_ops.bind_events(self._send_event)
        return self._installer_ops

    def handle(self, op: str, payload: dict):
        """tools.* 总路由：各域自己的 handlers 表，找不到回 None。"""
        if op.startswith("tools.patch."):
            if self._patch_ops is None:
                from voicepack_service.patch_ops import PatchOps
                self._patch_ops = PatchOps(self.project_ops, lambda event, state: self._send_event(event, state))
            return self._patch_ops.handle(op.removeprefix("tools.patch."), payload)
        if op.startswith("tools.installer."):
            return self.installer().handle(op, payload)
        if op.startswith("tools.clip."):
            return self.clip().handle(op, payload)
        if op.startswith("tools.video_download."):
            return self.video_download().handle(op, payload)
        if op.startswith("tools.manual."):
            return self.manual().handle(op, payload)
        if op.startswith("tools.packages."):
            return self.packages().handle(op, payload)
        handlers = {
            "tools.migration.state": lambda: self.migration_state(),
            "tools.migration.plan": lambda: self.migration_plan(payload),
            "tools.migration.execute": lambda: self.migration_execute(payload),
            "tools.migration.details": lambda: self.migration_details(payload),
            "tools.migration.resume": lambda: self.migration_resume(payload),
            "tools.migration.recover": lambda: self.migration_recover(payload),
            "tools.migration.rollback.review": lambda: self.migration_rollback_review(payload),
            "tools.migration.rollback.apply": lambda: self.migration_rollback_apply(payload),
            "tools.migration.cancel": lambda: self.migration_cancel(),
        }
        handler = handlers.get(op)
        return handler() if handler is not None else None

    def _emit_state(self, payload):
        self._last = copy.deepcopy(payload)
        if self._send_event is not None:
            self._send_event("tools.migration.state", payload)

    def _on_planned(self, pair):
        plan, summary = pair
        cancelled = self._job is not None and self._job["cancelled"].is_set()
        self._job = None
        if cancelled:
            self._emit_state({"phase": "cancelled", "source": summary["source"]})
            return
        self._plan = plan
        self._emit_state(summary)

    def _on_completed(self, result):
        result = copy.deepcopy(result)
        state = {**result, "phase": "published_index_pending", "result": result,
                 "indexed": False}
        try:
            if self._migration_commit is None:
                raise RuntimeError("目录已发布，项目索引尚待恢复。")
            project = self._migration_commit(copy.deepcopy(result))
        except Exception as exc:
            state.update(error_code="migration_index_pending", detail=str(exc))
        else:
            state.update(phase="done", indexed=True)
            if project is not None:
                state["project"] = copy.deepcopy(project)
        self._job = None
        self._emit_state(state)

    def _on_rollback_reviewed(self, value):
        cancelled = self._job is not None and self._job["cancelled"].is_set()
        self._job = None
        if cancelled:
            self._emit_state({"phase": "cancelled"})
            return
        self._rollback = copy.deepcopy(value)
        result = value["result"]
        self._emit_state({**result, "phase": "rollback_review",
            "difference_counts": {kind: len(rows) for kind, rows in value["difference"].items()}})

    def _forward_state(self, payload):
        # 作业线程的信号在主线程执行这里，与其它 op 同一线程顺序发事件。
        if payload.get("phase") == "failed" and self._job is not None \
                and self._job.get("cancelled", threading.Event()).is_set():
            payload = {**payload, "phase": "cancelled"}
        if payload.get("phase") in ("done", "failed", "cancelled"):
            self._job = None
        self._emit_state(payload)

    # ---- 只读投影 ----
    # ---- 迁移向导 ----
    def migration_state(self) -> dict:
        return copy.deepcopy(self._last)

    def migration_plan(self, payload: dict) -> dict:
        if self._job is not None:
            raise ProjectOpsError("migration_busy", {})
        raw = str(payload.get("source") or "").strip()
        if not raw:
            raise ProjectOpsError("bad_params", {"field": "source"})
        source = Path(raw)
        if not source.is_dir():
            raise ProjectOpsError("migration_source_missing", {"path": raw})
        source = source.resolve()
        wrapped = self._wrapped_root(source)
        if wrapped is None:
            raise ProjectOpsError("migration_not_project", {"path": str(source)})
        self._guard_migration(wrapped)
        mode = str(payload.get("mode") or "auto")
        if mode not in ("auto", "compact", "copy"):
            raise ProjectOpsError("bad_params", {"field": "mode"})
        capability = self._migration_capability(wrapped)
        if capability == "none":
            # 已经精简过的项目没有可做的迁移；这不是失败，界面给「无需迁移」空态。
            raise ProjectOpsError("migration_not_needed", {"path": str(wrapped)})
        if mode == "auto":
            mode = capability
        if mode == "compact" and capability != "compact":
            raise ProjectOpsError("migration_compact_unsupported", {})
        destination = str(payload.get("destination") or "").strip()
        if mode == "compact" and destination and Path(destination).resolve() != wrapped:
            raise ProjectOpsError("bad_params", {"field": "destination"})
        if destination:
            destination = Path(destination).resolve()
        self._plan = None
        self._rollback = None
        cancelled = threading.Event()
        self._job = {"cancelled": cancelled}
        self._emit_state({"phase": "planning", "source": str(wrapped)})
        QThreadPool.globalInstance().start(_MigrationJob(
            "plan", wrapped, mode, None, self._signals, cancelled, destination=destination))
        return {"status": "started", "mode": mode}

    def migration_execute(self, payload: dict) -> dict:
        if self._job is not None:
            raise ProjectOpsError("migration_busy", {})
        plan = self._plan
        if not plan:
            raise ProjectOpsError("migration_not_planned", {})
        if payload.get("confirmed") is not True:
            return {"status": "confirmation_required", "started": False}
        if not payload.get("expected_plan_sha256") or payload["expected_plan_sha256"] != plan.get("plan_sha256"):
            raise ProjectOpsError("migration_plan_changed", {})
        if any(row.get("blocking") for row in plan.get("diagnostics") or []):
            raise ProjectOpsError("migration_blocked", {})
        self._guard_migration(Path(plan["source"]))
        cancelled = threading.Event()
        self._job = {"cancelled": cancelled}
        self._emit_state({"phase": "executing", "mode": plan.get("kind") or "copy"})
        QThreadPool.globalInstance().start(_MigrationJob(
            "execute", None, None, copy.deepcopy(plan), self._signals, cancelled))
        return {"status": "started"}

    def migration_details(self, payload):
        kind = str(payload.get("kind") or "files")
        if kind == "differences":
            if not self._rollback:
                raise ProjectOpsError("migration_not_planned", {})
            rows = [{"kind": label, "path": path}
                    for label, paths in self._rollback["difference"].items() for path in paths]
            identity = {key: self._rollback["result"].get(key) for key in ("migration_id", "journal")}
        else:
            if kind not in ("files", "diagnostics", "references", "links"):
                raise ProjectOpsError("bad_params", {"field": "kind"})
            if not self._plan:
                raise ProjectOpsError("migration_not_planned", {})
            rows = self._plan.get(kind) or []
            identity = {key: self._plan.get(key) for key in ("migration_id", "plan_sha256", "project_id")}
        offset, limit = payload.get("offset", 0), payload.get("limit", 120)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 400:
            raise ProjectOpsError("bad_params", {"field": "offset/limit"})
        selected = copy.deepcopy(rows[offset:offset + limit])
        return {**identity, "kind": kind, "offset": offset, "total": len(rows),
                "returned": len(selected), "truncated": offset + len(selected) < len(rows), "items": selected}

    def _start_recovery(self, payload, operation):
        if self._job is not None:
            raise ProjectOpsError("migration_busy", {})
        source, record = payload.get("source"), payload.get("record_path")
        if not isinstance(record, str) or not record.strip():
            raise ProjectOpsError("bad_params", {"field": "record_path"})
        record = Path(record).resolve()
        if operation in ("resume", "recover") and (source is None or source == "" or isinstance(source, str) and not source.strip()):
            from voicepack_backend.storage import read_json
            try:
                data = read_json(record)
                source = data.get("source") if isinstance(data, dict) else None
                if not isinstance(source, str) or not source.strip():
                    raise ValueError("恢复记录缺少原项目位置")
            except (OSError, ValueError) as exc:
                raise ProjectOpsError("migration_failed", {"detail": str(exc)}) from exc
        if not isinstance(source, str) or not source.strip():
            raise ProjectOpsError("bad_params", {"field": "source"})
        source = Path(source).resolve()
        self._guard_migration(source)
        cancelled = threading.Event()
        self._job = {"cancelled": cancelled}
        self._emit_state({"phase": "recovering", "operation": operation, "source": str(source),
                          "record_path": str(record)})
        QThreadPool.globalInstance().start(_MigrationJob(operation, source, None, None,
            self._signals, cancelled, record_path=record))
        return {"status": "started", "operation": operation}

    def migration_resume(self, payload):
        return self._start_recovery(payload, "resume")

    def migration_recover(self, payload):
        return self._start_recovery(payload, "recover")

    def migration_rollback_review(self, payload):
        if self._job is not None:
            raise ProjectOpsError("migration_busy", {})
        self._rollback = None
        return self._start_recovery(payload, "rollback.review")

    def migration_rollback_apply(self, payload):
        if self._job is not None:
            raise ProjectOpsError("migration_busy", {})
        if not self._rollback:
            raise ProjectOpsError("migration_not_planned", {})
        if payload.get("confirmed") is not True:
            return {"status": "confirmation_required", "started": False}
        result = self._rollback["result"]
        if payload.get("expected_migration_id") != result["migration_id"]:
            raise ProjectOpsError("migration_plan_changed", {})
        return self._start_recovery({"source": result["destination"], "record_path": result["journal"]},
                                    "rollback.apply")

    def migration_cancel(self) -> dict:
        job = self._job
        if job is None:
            return {"cancelled": False}
        job["cancelled"].set()
        return {"cancelled": True}

    # ---- 内部 ----
    def _wrapped_root(self, source: Path):
        """把用户选的目录收敛到项目根；不是项目就回 None。"""
        from voicepack_backend.project_paths import project_descriptor_path

        for candidate in (source, source.parent, source.parent.parent):
            try:
                if candidate.is_dir() and project_descriptor_path(candidate,
                                                                  must_exist=False).is_file():
                    return candidate
            except Exception:  # noqa: BLE001 - 描述符损坏同样不算项目根
                continue
        return None

    def _migration_capability(self, root: Path) -> str:
        return migration_capability(root)

    def _require_not_open(self, root: Path) -> None:
        opened = self.project_ops.opened or {}
        current = opened.get("path")
        if current is None:
            return
        if os.path.normcase(str(Path(current))) == os.path.normcase(str(root)):
            raise ProjectOpsError("migration_project_open", {"path": str(root)})

    def _guard_migration(self, source):
        if self._migration_guard is not None:
            if self._migration_guard(Path(source)) is False:
                raise ProjectOpsError("migration_project_open", {"path": str(source)})
        else:
            self._require_not_open(Path(source))
