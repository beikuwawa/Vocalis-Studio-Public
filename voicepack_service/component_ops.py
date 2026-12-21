"""`components.overview`（M5-A）：应用侧工具组件的只读概览。

本地 GSV 状态来自最近启用的能力结果，独立工具沿用只读概览。磁盘占用单独测量。
"""

import os
from pathlib import Path

from voicepack_service.project_ops import ProjectOpsError
from voicepack_service.tools_job import JobRunner
from voicepack_backend.component_overview import (DirectorySizeCache, collect_tool_overview,
    export_tool_overview, model_version_overview)


_FILE_FAILURES = ("缺少本地文件 ", "缺少本地模型参数 ", "缺少本地文本模型词表 ",
                  "缺少 Faster-Whisper 词表 ", "funasr_path缺少文件或文件为空：",
                  "vad_path缺少文件或文件为空：", "punc_path缺少文件或文件为空：")


def _local_capability_status(profile, checks):
    if not profile:
        return "unconfigured", [], []
    ready = [check.get("available") is True for check in checks]
    missing, issues = [], []
    for check, available in zip(checks, ready):
        if available:
            continue
        # Old and current receipts join individual diagnostic messages with this delimiter.
        for issue in (check.get("detail") or "").split("；"):
            if not issue:
                continue
            prefix = next((part for part in _FILE_FAILURES if issue.startswith(part)), "")
            path = issue[len(prefix):] if prefix else ""
            if path and os.path.isabs(path):
                missing.append(path)
            else:
                issues.append(issue)
    if ready and all(ready):
        state = "resources_ready"
    elif any(ready):
        state = "partially_ready"
    elif missing and not issues:
        state = "missing_resources"
    else:
        state = "capability_error"
    return state, list(dict.fromkeys(missing)), list(dict.fromkeys(issues))


def _row(entry: dict) -> dict:
    return {
        "tool_id": str(entry.get("tool_id") or ""),
        "name": str(entry.get("name") or ""),
        "version": str(entry.get("version") or ""),
        "path": str(entry.get("path") or ""),
        "state": str(entry.get("state") or ""),
        "source": str(entry.get("source") or ""),
        "verified": bool(entry.get("verified")),
        "shared_with": str(entry.get("shared_with") or ""),
        "component_profile": str(entry.get("component_profile") or ""),
        "roots": [str(item) for item in (entry.get("roots") or [])][:8],
        "details": [str(item) for item in (entry.get("details") or [])][:6],
        "missing": [str(item) for item in (entry.get("missing") or [])],
    }


class ComponentOps:
    def __init__(self, project_ops=None, *, paths=None, size_cache=None,
                 overview_provider=None, versions_provider=None, in_use_provider=None, inventory_provider=None,
                 local_sources_provider=None):
        self.project_ops = project_ops
        self.paths = paths
        self._cache = size_cache or DirectorySizeCache()
        self._overview = overview_provider or collect_tool_overview
        self._versions = versions_provider or model_version_overview
        self._local_sources = local_sources_provider
        self._in_use = in_use_provider or (lambda: ())
        self._inventory = inventory_provider or (lambda: None)
        self._emit = None
        self._contexts = {}
        self._runners = {kind: JobRunner(lambda op, data, k=kind: self._forward(k, op, data), "components")
                         for kind in ("tools", "project")}

    def bind_events(self, emit):
        self._emit = emit

    def _forward(self, kind, op, data):
        if self._emit is not None:
            self._emit(op, dict(data, kind=kind, **self._contexts.get(kind, {})))

    def overview(self) -> dict:
        try:
            if self._local_sources is None:
                rows = self._overview(paths=self.paths, in_use=self._in_use())
                models = self._versions(paths=self.paths)
            else:
                rows, models = self._local_overview(self._in_use())
        except (OSError, ValueError, KeyError) as exc:
            # 概览失败不得伪装成「未安装」：显式交回错误码。
            raise ProjectOpsError("components_overview_failed", {"detail": str(exc)})
        from voicepack_backend.training_presets import PRESET_VERSIONS, recommended_batch
        cards = [row for row in (self._inventory() or {}).get("devices", ())
                 if row.get("verified") is True and row.get("total_bytes", 0) > 0]
        runtime = {}
        if cards:
            card = max(cards, key=lambda row: (row.get("free_bytes", 0), row.get("device_id", "")))
            runtime = {"resolved_device": {"mode": "cuda", "total_bytes": card["total_bytes"]}}
        recommendations = {version: {stage: recommended_batch(version, stage, runtime)
                                     for stage in ("gpt", "sovits")} for version in PRESET_VERSIONS}
        return {"items": [_row(row) for row in rows], "count": len(rows), "models": models,
                "batch_recommendations": recommendations}

    def _local_overview(self, in_use):
        from voicepack_backend.local_gsv import VERSIONS, version_source

        families = self._local_sources()["families"]
        rows = [export_tool_overview(self.paths, in_use)]
        models = []
        for family, label in (("legacy", "GPT-SoVITS Pro Plus / V4"), ("v5", "GPT-SoVITS V5"),
                              ("cpufast", "GPT-SoVITS CPUFast")):
            row = families.get(family, {})
            profile = row.get("active") or {}
            roots = list(dict.fromkeys(profile[key] for key in ("root", "resources") if profile.get(key)))
            checks = []
            for version in VERSIONS[family]:
                source = version_source(row, version) or {}
                if source.get("root") and source["root"] not in roots:
                    roots.append(source["root"])
                version_checks = source.get("capabilities", {}).get(version, {})
                inference = (version_checks.get("inference", {}),)
                checks.extend(inference)
                if family == "cpufast":
                    continue
                training = tuple(version_checks.get(key, {}) for key in ("dataset", "gpt_train", "sovits_train"))
                checks.extend(training)
                state, missing, _ = _local_capability_status(source, inference + training)
                training_state, _, training_issues = _local_capability_status(source, training)
                inference_state, _, inference_issues = _local_capability_status(source, inference)
                models.append({"version": version, "source_path": source.get("root", ""), "state": state,
                               "training_ready": training_state == "resources_ready",
                               "inference_ready": inference_state == "resources_ready",
                               "training_state": training_state, "inference_state": inference_state,
                               "training_detail": "\n".join(training_issues), "inference_detail": "\n".join(inference_issues),
                               "runtime": {"python": source.get("python", "")}, "missing": missing})
            state, missing, issues = _local_capability_status(profile, checks)
            details = ([profile["python"]] if profile.get("python") else []) + roots[1:] + issues
            rows.append({"tool_id": "vocalis.gsv." + family,
                         "name": label, "path": profile.get("root", ""),
                         "roots": roots,
                         "state": state, "source": "local", "details": details, "missing": missing})
        from voicepack_backend.asr_runtime_component import runtime_binding
        from voicepack_backend.asr_models import AsrModelStore
        from voicepack_backend.asr_session import session_state

        catalog = AsrModelStore().catalog(session=session_state())
        selected = next(row for row in catalog["catalog"] if row["id"] == catalog["selected_model_id"])
        labels = {"component": "独立组件", "gsv_native": "GSV 本地", "gsv_hf": "GSV HF 缓存", "custom": "已登记的本地模型"}
        origin = labels.get(selected["source"], "未找到所选模型")
        details = [f'当前选择：{selected["label"]} · {origin}']
        if selected.get("detail"):
            details.append(selected["detail"])
        legacy = families.get("legacy", {}).get("active") or {}
        roots = []
        if selected["usable"]:
            runtime_path = selected["model_path"]
            runtime_state = "resources_ready"
            details.append(selected["runtime_path"])
        elif legacy.get("python"):
            runtime_path = legacy["root"]
            runtime_state = "asr_local_configured"
            details.insert(0, legacy["python"])
        else:
            try:
                runtime = runtime_binding()
                runtime_path = str(Path(runtime["python"]).parent)
                runtime_state = "asr_cpu_fallback"
                roots = [runtime_path]
            except (OSError, ValueError):
                runtime_path, runtime_state = "", "unconfigured"
        rows.append({"tool_id": "vocalis.asr", "name": "ASR", "path": runtime_path,
                     "roots": roots, "state": runtime_state,
                     "source": "local", "details": details})
        return rows, models

    def projects(self):
        if self.project_ops is None:
            return {"entries": []}
        # Same bounded recent list as the native page, not a workspace search.
        entries = self.project_ops.store.list_recent_details(limit=100, include_unavailable=True)
        rows = [{"path": str(entry.path), "name": str((entry.config or {}).get("name") or entry.path.name),
                 "available": not entry.error, "error": str(entry.error or "")}
                for entry in entries]
        opened = self.project_ops.opened or {}
        if opened.get("path") and not any(os.path.normcase(row["path"]) == os.path.normcase(str(opened["path"])) for row in rows):
            rows.append({"path": str(opened["path"]),
                         "name": str(opened.get("config", {}).get("name") or Path(opened["path"]).name),
                         "available": True, "error": ""})
        return {"entries": rows, "current_path": str(opened.get("path") or "")}

    def usage_start(self, payload):
        kind = payload.get("kind")
        if kind not in self._runners:
            raise ProjectOpsError("bad_params", {"field": "kind"})
        force = payload.get("force", False)
        request_id = payload.get("request_id")
        if type(force) is not bool or not isinstance(request_id, str) or not request_id or len(request_id) > 128:
            raise ProjectOpsError("bad_params", {"field": "request_id/force"})
        runner = self._runners[kind]
        if runner.running():
            raise ProjectOpsError("tools_components_busy", {"operation": kind})
        root = ""
        if kind == "project":
            raw = payload.get("path")
            if not isinstance(raw, str) or not raw or not Path(raw).is_absolute() or self.project_ops is None:
                raise ProjectOpsError("bad_params", {"field": "path"})
            root = str(Path(raw))
            known = {os.path.normcase(row["path"]) for row in self.projects()["entries"]}
            if os.path.normcase(root) not in known:
                raise ProjectOpsError("bad_params", {"field": "path"})
            try:
                self.project_ops.store.load_project(Path(root))
            except (OSError, ValueError) as exc:
                raise ProjectOpsError("project_invalid", {"detail": str(exc)}) from exc
        self._contexts[kind] = {"request_id": request_id, "path": root}
        in_use = tuple(self._in_use())
        def work(progress, cancelled):
            if kind == "project":
                return {"measurement": self._cache.measure(root, cancel=cancelled, force=force)}
            rows = self._local_overview(in_use)[0] if self._local_sources else self._overview(paths=self.paths, in_use=in_use)
            for index, row in enumerate(rows):
                measurements = []
                for folder in row.get("roots", ()):
                    if cancelled():
                        break
                    measurements.append(self._cache.measure(folder, cancel=cancelled, force=force))
                row["measurements"] = measurements
                progress((index + 1) / max(1, len(rows)))
            return {"items": rows}
        return dict(runner.start(kind, work), kind=kind, request_id=request_id, path=root)

    def usage_cancel(self, payload=None):
        kind = (payload or {}).get("kind", "all")
        if kind not in ("all", "tools", "project"):
            raise ProjectOpsError("bad_params", {"field": "kind"})
        return {key: runner.cancel() for key, runner in self._runners.items() if kind == "all" or key == kind}

    def usage_state(self):
        return {key: dict(runner.snapshot(), kind=key, **self._contexts.get(key, {}))
                for key, runner in self._runners.items()}

    def cancel_all(self):
        self.usage_cancel()

    def running(self):
        return any(runner.running() for runner in self._runners.values())
