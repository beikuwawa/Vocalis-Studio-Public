"""工具枢纽 · 手动调整（原 `voicepack_ui/manual_export_dialog.py` 的服务侧）。

功能范围与旧对话框 1:1：失败清单 → 逐条增益/峰值限制 → 试听预览（真 ffmpeg 处理、
真响度测量）→ 响度例外确认 → 按当前试听效果重新导出 → 写回 remedies。

与旧版的两处**必要**差异（任务书 D.0.1 允许的语义调整之外，这里是因为没有 Widgets）：
- 覆盖确认不再弹 `QMessageBox`，改为 `tools.manual.targets` 返回目标冲突清单，
  由同窗面板确认后以 `replace_existing=true` 重发；
- 预览结果只回投影（路径 / SHA / 测量值 / 是否通过），完整记录留服务侧，
  导出时再与当前参数比对，避免「旧试听配新增益」。

作业模型：预览与导出都交给 `AudioExportCoordinator`（与 Widgets 同源，不新写
ffmpeg 线程），进度/消息/完成经 `tools.manual.state` 事件回推。
"""

from __future__ import annotations

import copy
from pathlib import Path

from voicepack_backend.project_paths import AIR_LANGUAGES
from voicepack_service.project_ops import ProjectOps, ProjectOpsError

#: 预览记录在服务侧保留的上限（每条一个 dict，几 KB；防止长时间不关面板涨到无限）。
PREVIEW_KEEP = 8
_SOURCE_FIELDS = ("project_id", "speaker_id", "item_id", "audio_id", "source_id",
                  "task_id", "sha256", "text_revision")


def _finite_gain(value) -> float:
    if isinstance(value, bool) or value is None:
        raise ProjectOpsError("tools_manual_bad_params", {"field": "gain_db"})
    try:
        gain = float(value)
    except (TypeError, ValueError) as exc:
        raise ProjectOpsError("tools_manual_bad_params", {"field": "gain_db"}) from exc
    from voicepack_backend.audio_export import MANUAL_GAIN_RANGE

    if not MANUAL_GAIN_RANGE[0] <= gain <= MANUAL_GAIN_RANGE[1]:
        raise ProjectOpsError("tools_manual_bad_params", {"field": "gain_db"})
    return gain


#: 两种用途：export=失败项重新导出；prepare=调整后进音轨，不写正式导出目录。
MANUAL_PURPOSES = ("export", "prepare")


def _purpose(payload: dict) -> str:
    value = str(payload.get("purpose") or "export")
    if value not in MANUAL_PURPOSES:
        raise ProjectOpsError("bad_params", {"field": "purpose"})
    return value


class ManualOps:
    """手动调整域：读 remedis、跑预览、确认后重新导出。"""

    def __init__(self, project_ops, *, coordinator=None, settings_directory=None,
                 settings_provider=None) -> None:
        self.project_ops = project_ops or ProjectOps()
        self._coordinator = coordinator
        self._settings_directory = settings_directory
        #: 当前导出设置的现值来源（旧版 ManualExportDialog.settings_provider）。
        #: 缺省时从项目的 ExportSettingsStore 读；测试可注入夹具。
        self._settings_provider = settings_provider
        self._emit = None
        self._jobs = {}          # job_id -> {"failure": dict, "preview": bool}
        self._previews = {}      # failure_id -> {"record": dict, "params": dict, "project": str}
        self._last = {}

    # ---- 事件 ----
    def bind_events(self, emit):
        self._emit = emit

    def _context(self, payload):
        """Optional production scope; legacy unscoped tools calls remain valid."""
        if not isinstance(payload, dict):
            raise ProjectOpsError("bad_params", {"field": "payload"})
        if "context" not in payload:
            return None
        raw = payload["context"]
        if not isinstance(raw, dict) or "purpose" not in payload:
            raise ProjectOpsError("bad_params", {"field": "context/purpose"})
        purpose = _purpose(payload)
        opened = self.project_ops.opened or {}
        config = opened.get("config") or {}
        project_id, owner = raw.get("project_id"), raw.get("speaker_id", raw.get("owner_id"))
        if (not opened.get("path") or not isinstance(config, dict)
                or not isinstance(project_id, str) or not project_id
                or project_id != config.get("project_id")):
            raise ProjectOpsError("tools_manual_context_stale", {})
        project = Path(opened["path"]).resolve()
        if "project_path" in raw:
            location = raw["project_path"]
            if (not isinstance(location, str) or not Path(location).is_absolute()
                    or Path(location).resolve() != project):
                raise ProjectOpsError("tools_manual_context_stale", {})
        if (not isinstance(owner, str) or not owner or (raw.get("owner_id") is not None
                and raw.get("speaker_id") is not None and raw["owner_id"] != owner)):
            raise ProjectOpsError("bad_params", {"field": "speaker_id"})
        speakers = config.get("speakers") or []
        if config.get("workflow") == "tools":
            owners = [row.get("id") for row in speakers if isinstance(row, dict)
                      and row.get("role") == "tool_audio_owner"]
            if owners != [owner]:
                raise ProjectOpsError("tools_manual_context_stale", {})
        elif owner not in [row.get("id") for row in speakers if isinstance(row, dict)]:
            raise ProjectOpsError("tools_manual_context_stale", {})
        scope, language = raw.get("scope"), raw.get("language", "")
        if scope not in ("air", "land") or scope != config.get("category"):
            raise ProjectOpsError("tools_manual_context_stale", {})
        if (not isinstance(language, str) or (scope == "air" and language not in AIR_LANGUAGES)):
            raise ProjectOpsError("bad_params", {"field": "language"})
        generation, item_id = raw.get("generation"), raw.get("item_id", "")
        failure_ids, prepared_id = raw.get("failure_ids", []), raw.get("preparation_id", "")
        if (type(generation) is not int or generation < 0 or not isinstance(item_id, str)
                or not isinstance(prepared_id, str) or not isinstance(failure_ids, list)
                or any(not isinstance(value, str) or not value for value in failure_ids)
                or len(set(failure_ids)) != len(failure_ids)):
            raise ProjectOpsError("bad_params", {"field": "context"})
        return {"project_id": project_id, "project_path": str(project),
                "speaker_id": owner, "scope": scope, "language": language, "item_id": item_id,
                "failure_ids": list(failure_ids), "generation": generation, "purpose": purpose,
                "preparation_id": prepared_id}

    @staticmethod
    def _context_key(context):
        if context is None:
            return None
        return {key: value for key, value in context.items() if key != "preparation_id"}

    def _current_sources(self, context, *, restore_failure=None):
        """Resolve the requested source metadata before queueing audio work."""
        try:
            slot_ids = (context["item_id"],) if context["item_id"] else None
            if context["scope"] == "air":
                from voicepack_backend.air_voicepack import load_air_store, air_audio_item
                store = load_air_store(context["project_path"], language=context["language"],
                                       slot_ids=slot_ids)
                rows = store["languages"][context["language"]]["items"]
                project_item = air_audio_item
            else:
                from voicepack_backend.land_voicepack import load_land_store, land_audio_item
                store = load_land_store(context["project_path"], audio_slots=slot_ids)
                rows, project_item = store["items"], land_audio_item
            if store.get("project_id") != context["project_id"]:
                raise ProjectOpsError("tools_manual_context_stale", {})
            if context["item_id"]:
                rows = {context["item_id"]: rows[context["item_id"]]} if context["item_id"] in rows else {}
            sources = {key: project_item(row) for key, row in rows.items() if row.get("current_audio")}
            if context["scope"] == "air" and context["purpose"] == "prepare":
                from voicepack_backend.audio_preparation import air_generation_recoveries
                recoveries = air_generation_recoveries(context["project_path"], context["project_id"],
                    context["language"], rows, context["speaker_id"])
                for key, entry in recoveries.items():
                    sources[key] = dict(entry["item"], recovery_failure_id=entry["failure_id"])
                    if (restore_failure and not rows[key].get("pending_generated_audio")
                            and self._matches_failure(restore_failure, context, {key: sources[key]})):
                        # Called under the air store lock immediately before an explicit preview.
                        from voicepack_backend.air_voicepack import save_air_store
                        rows[key]["pending_generated_audio"] = copy.deepcopy(entry["item"])
                        save_air_store(context["project_path"], store, language=context["language"],
                                       slot_ids=slot_ids)
            return sources
        except ProjectOpsError:
            raise
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ProjectOpsError("tools_manual_context_invalid", {"detail": str(exc)}) from exc

    @staticmethod
    def _matches_failure(row, context, sources):
        item = row.get("item") or {}
        key = str(item.get("item_id") or item.get("trigger_id") or "")
        current = sources.get(key) or {}
        if (row.get("project_id") != context["project_id"]
                or str(row.get("speaker_id") or item.get("speaker_id") or "") != context["speaker_id"]
                or str(row.get("purpose") or "export") != context["purpose"]
                or str(item.get("scope") or context["scope"]) != context["scope"]
                or (context["scope"] == "air" and item.get("language", "zh") != context["language"])
                or (context["item_id"] and key != context["item_id"])
                or (context["failure_ids"] and row.get("failure_id") not in context["failure_ids"])
                or not current):
            return False
        if (item.get("replace_current_only") and context["scope"] == "air" and context["purpose"] == "prepare"
                and current.get("recovery_failure_id") != row.get("failure_id")):
            return False
        return all(item.get(field) == current.get(field) for field in _SOURCE_FIELDS)

    def _request_failure(self, payload, *, restore_candidate=False):
        context = self._context(payload)
        failure = self._failure(payload.get("failure_id"))
        if context is not None:
            if (restore_candidate and context["scope"] == "air" and context["purpose"] == "prepare"
                    and (failure.get("item") or {}).get("replace_current_only")):
                from voicepack_backend import air_voicepack
                from voicepack_backend.project_access import project_write_scope
                from voicepack_backend.project_paths import project_record
                project = Path(context["project_path"])
                with project_write_scope(project), air_voicepack._lock(project_record(project, air_voicepack.STORE_NAME)):
                    sources = self._current_sources(context, restore_failure=failure)
            else:
                sources = self._current_sources(context)
            if not self._matches_failure(failure, context, sources):
                raise ProjectOpsError("tools_manual_context_stale", {})
        return failure, context

    @staticmethod
    def _identity(failure, project, context=None):
        item = failure.get("item") or {}
        value = {"project_path": str(Path(project).resolve()),
                 "project_id": str(failure.get("project_id") or item.get("project_id") or ""),
                 "speaker_id": str(failure.get("speaker_id") or item.get("speaker_id") or ""),
                 "scope": str(item.get("scope") or (context or {}).get("scope") or "air"),
                 "language": str(item.get("language") or (context or {}).get("language") or ""),
                 "item_id": str(item.get("item_id") or item.get("trigger_id") or ""),
                 "source_identity": {field: item.get(field) for field in _SOURCE_FIELDS},
                 "purpose": str((context or {}).get("purpose") or failure.get("purpose") or "export")}
        if context is not None:
            value.update(context=copy.deepcopy(context), context_generation=context["generation"])
        return value

    def _job_event(self, job, payload):
        event = {**self._identity(job["failure"], job["project"], job.get("context")), **payload}
        job["state"] = event
        self._event(event)

    def _event(self, payload):
        self._last = dict(payload)
        if self._emit is not None:
            self._emit("tools.manual.state", payload)

    # ---- coordinator ----
    def _core(self):
        if self._coordinator is None:
            from voicepack_backend.audio_processing_coordinator import AudioExportCoordinator

            coordinator = AudioExportCoordinator(None, settings_directory=self._settings_directory)
            coordinator.signals.finished.connect(self._on_finished)
            coordinator.signals.message.connect(self._on_message)
            coordinator.signals.progress.connect(self._on_progress)
            self._coordinator = coordinator
        return self._coordinator

    def _on_progress(self, job_id, done, total):
        job = self._jobs.get(job_id)
        if job is None:
            return
        ratio = (done / total) if total else 0.0
        self._job_event(job, {"phase": "running", "job_id": job_id, "ratio": round(ratio, 4),
                     "preview": job["preview"], "failure_id": job["failure"].get("failure_id")})

    def _on_message(self, job_id, text):
        job = self._jobs.get(job_id)
        if job is None:
            return
        # 单行状态，不是日志正文：日志正文按协议 §2 不进 IPC。
        self._job_event(job, {"phase": "running", "job_id": job_id, "stage": str(text)[-200:],
                     "preview": job["preview"], "failure_id": job["failure"].get("failure_id")})

    def _on_finished(self, job_id, result, error):
        job = self._jobs.pop(job_id, None)
        if job is None:
            return
        failure = job["failure"]
        failure_id = str(failure.get("failure_id") or "")
        result = result or {}
        if error:
            self._job_event(job, {"phase": "failed", "job_id": job_id, "failure_id": failure_id,
                         "preview": job["preview"], "error_code": "tools_manual_job_failed",
                         "detail": str(error)})
            return
        if result.get("cancelled") or job["cancel"].is_set():
            self._job_event(job, {"phase": "cancelled", "job_id": job_id, "failure_id": failure_id,
                         "preview": job["preview"]})
            return
        if job.get("operation") == "confirm_prepare":
            # 确认进音轨：只回报音轨路径，不写正式导出目录。
            rows = result.get("items") or []
            record = rows[0] if rows else {}
            if (result.get("failures") or not isinstance(record, dict)
                    or record.get("ready_status") != "ready" or not record.get("audio_path")
                    or not record.get("preparation_id")
                    or record.get("preparation_id") != job.get("prepared_id")):
                self._job_event(job, {"phase": "failed", "job_id": job_id,
                    "failure_id": failure_id, "preview": False, "prepared": False,
                    "error_code": "tools_manual_job_failed",
                    "detail": "音轨确认未返回匹配的就绪结果"})
                return
            payload = {
                "phase": "done", "job_id": job_id, "failure_id": failure_id,
                "preview": False, "prepared": True, "purpose": "prepare",
                "state": "ready", "preparation_id": record["preparation_id"],
                "base_id": str(record.get("base_id") or ""),
                "track_id": str(record.get("track_id") or ""),
                "audio_path": str(record.get("audio_path") or ""),
                "audio_sha256": str(record.get("export_sha256") or record.get("sha256") or ""),
                "failures": [str(row.get("error") or row.get("message") or "")
                             for row in (result.get("failures") or [])],
            }
            self._job_event(job, payload)
            if self._emit is not None:
                # Independent notification for the existing slot controller:
                # reread the sealed track, never schedule preparation again.
                self._emit("tools.manual.prepared", {
                    **self._identity(failure, job["project"], job.get("context")), **payload})
            return
        if job["preview"]:
            # 协调器回的是整批 manifest：真正的试听记录在 items[] 里（audio_export.py:951-1027
            # 逐条构造，带 measurement/export_sha256/audio_path）。旧对话框同样按 item_id
            # 取那一条（manual_export_dialog.py:584-586）。
            item = failure.get("item") or {}
            record = next((row for row in (result.get("items") or [])
                           if str(row.get("item_id")) == str(item.get("item_id"))
                           and row.get("status") == "succeeded"), None)
            if record is None:
                failures = result.get("failures") or []
                blocker = next((row for row in failures
                                if row.get("category") == "limiter_required"), None)
                self._job_event(job, {"phase": "failed", "job_id": job_id, "failure_id": failure_id,
                             "preview": True, "error_code": "tools_manual_job_failed",
                             "limiter_required": blocker is not None,
                             "detail": "；".join(str(row.get("error") or row.get("message") or "")
                                                 for row in failures)[:400]})
                return
            self._store_preview(failure_id, record, job["params"], job["project"], job.get("context"))
            self._job_event(job, self._preview_projection(failure_id, record, result))
            return
        self._job_event(job, {
            "phase": "done",
            "job_id": job_id,
            "failure_id": failure_id,
            "preview": False,
            "exported": [str(row.get("destination") or row.get("path") or "")
                         for row in (result.get("items") or [])],
            "failures": [str(row.get("error") or row.get("message") or "")
                         for row in (result.get("failures") or [])],
        })

    def _store_preview(self, failure_id, record, params, project, context=None):
        self._previews[failure_id] = {"record": copy.deepcopy(record), "params": dict(params),
                                      "project": str(project), "context": copy.deepcopy(context)}
        while len(self._previews) > PREVIEW_KEEP:
            self._previews.pop(next(iter(self._previews)))

    def _preview_projection(self, failure_id, record, manifest=None):
        # 字段名以逐条 record 为准（audio_export.py:951-1027）：路径在 audio_path、
        # 摘要在 export_sha256；record["preview"] 是布尔标记而不是路径字典。
        measurement = record.get("measurement") or {}
        return {
            "phase": "preview_ready",
            "failure_id": failure_id,
            "preview": True,
            "preview_path": str(record.get("audio_path") or ""),
            "preview_sha256": str(record.get("export_sha256") or record.get("sha256") or ""),
            "item_id": str(record.get("item_id") or ""),
            "preparation_id": str(record.get("preparation_id") or ""),
            "filename": str(record.get("filename") or ""),
            "source_sha256": str(record.get("source_sha256") or ""),
            "log_directory": str(record.get("log_directory") or ""),
            "accepted": bool(measurement.get("accepted")),
            "loudness_status": str(measurement.get("integrated_loudness_status") or ""),
            "integrated_lufs": measurement.get("integrated_lufs"),
            "true_peak_dbtp": measurement.get("true_peak_dbtp"),
            "requested_gain_db": measurement.get("requested_gain_db"),
            "limiter_enabled": bool(measurement.get("limiter_enabled")),
            "warnings": [str(row.get("error") if isinstance(row, dict) else row)
                         for row in ((manifest or {}).get("warnings") or [])],
        }

    # ---- 查询 ----
    def _project(self) -> Path:
        opened = self.project_ops.opened or {}
        root = opened.get("path")
        if root is None:
            raise ProjectOpsError("tools_manual_no_project", {})
        return Path(root)

    def _failures(self, *, failure_id=None, item_id=None):
        from voicepack_backend.audio_export import read_manual_failures

        return read_manual_failures(self._project(), failure_id=failure_id, item_id=item_id)

    def _failure(self, failure_id: str):
        if isinstance(failure_id, str) and failure_id:
            rows = self._failures(failure_id=failure_id)
            if rows:
                return rows[0]
        raise ProjectOpsError("tools_manual_failure_unknown", {"failure_id": failure_id})

    def list(self, payload: dict | None = None) -> dict:
        purpose = _purpose(payload or {})
        context = self._context(payload or {})
        opened = self.project_ops.opened or {}
        root = opened.get("path")
        if root is None:
            return {"items": [], "count": 0, "reason": "no_project", "purpose": purpose}
        # 旧版对话框按 purpose 拿不同的失败清单；服务侧 list 以前对两者一视同仁，
        # 于是「音轨准备」和「导出失败」会混在一张表里。存量记录没有 purpose
        # 字段时按 export 处理，不丢老项目数据。
        with_details = bool(context and purpose == "prepare" and context["item_id"]
                            and (payload or {}).get("with_details") is True)
        failure_id = context["failure_ids"][0] if with_details and len(context["failure_ids"]) == 1 else None
        rows = [row for row in self._failures(failure_id=failure_id, item_id=context["item_id"] if with_details else None)
                if str(row.get("purpose") or "export") == purpose]
        if context is not None:
            sources = self._current_sources(context)
            rows = [row for row in rows if self._matches_failure(row, context, sources)]
        items = []
        for row in rows[:100]:
            item = row.get("item") or {}
            items.append({
                "failure_id": str(row.get("failure_id") or ""),
                "status": str(row.get("status") or ""),
                "category": str(row.get("category") or ""),
                "error": str(row.get("error") or ""),
                "filename": str(row.get("filename") or item.get("filename") or ""),
                "text": str(item.get("text") or ""),
                "speaker_id": str(row.get("speaker_id") or ""),
                "item_id": str(item.get("item_id") or item.get("trigger_id") or ""),
                "language": str(item.get("language") or ""),
                "remediable": bool(row.get("remediable")),
                # 时长列（M4）：服务端以前只投影文件名/状态，前端要显示时长
                # 只能再发一条 details。缺失时如实给 None，不编 0。
                "duration": row.get("source_duration", item.get("duration")),
            })
        result = {"items": items, "count": len(rows), "truncated": len(rows) > len(items),
                  "project": str(root), "purpose": purpose,
                  "project_id": str(opened.get("config", {}).get("project_id") or ""),
                  **({"context": context} if context is not None else {})}
        if with_details:
            if failure_id and not rows:
                raise ProjectOpsError("tools_manual_context_stale", {})
            result["details"] = self._details(rows[0], context) if rows else {}
            result["job_state"] = next((dict(job["state"]) for job in self._jobs.values()
                if rows and job["failure"].get("failure_id") == rows[0]["failure_id"]
                and self._context_key(job.get("context")) == self._context_key(context)), {})
        return result

    def details(self, payload: dict) -> dict:
        row, context = self._request_failure(payload)
        return self._details(row, context)

    def _details(self, row, context):
        item = row.get("item") or {}
        settings = row.get("settings") or {}
        return {
            **self._identity(row, self._project(), context),
            "failure_id": str(row.get("failure_id") or ""),
            "filename": str(item.get("filename") or row.get("filename") or ""),
            "text": str(item.get("text") or ""),
            "duration": row.get("source_duration", item.get("duration")),
            "error": str(row.get("error") or ""),
            "category": str(row.get("category") or ""),
            "source_sha256": str(row.get("source_sha256") or item.get("sha256") or ""),
            # 对比播放：原编辑源路径（试听效果走 preview_path，两者分开）。
            "source_path": str(item.get("audio_path") or row.get("source_path") or ""),
            "destination": str(row.get("destination") or ""),
            "settings": {
                "target_lufs": settings.get("target_lufs"),
                "tolerance_lu": settings.get("tolerance_lu"),
                "max_true_peak_dbtp": settings.get("max_true_peak_dbtp"),
            },
            "preview_ready": (str(row.get("failure_id")) in self._previews
                and (context is None or self._context_key(self._previews[str(row["failure_id"])].get("context"))
                     == self._context_key(context))),
        }

    def params_set(self, payload: dict) -> dict:
        """校验一次调整参数并回身份摘要（不落盘；预览时才冻结）。"""
        from voicepack_backend.audio_processing import settings_hash
        from voicepack_backend.manual_audio_processing import manual_identity

        row, context = self._request_failure(payload)
        gain = _finite_gain(payload.get("gain_db"))
        limiter = payload.get("limiter_enabled")
        if not isinstance(limiter, bool):
            raise ProjectOpsError("tools_manual_bad_params", {"field": "limiter_enabled"})
        return {
            **self._identity(row, self._project(), context),
            "gain_db": gain,
            "limiter_enabled": limiter,
            "settings_hash": settings_hash(row.get("settings") or ""),
            "processing_identity": manual_identity(encoding=(row.get("settings") or {}).get("encoding", "pcm_s16le")),
        }

    # ---- 预览 / 导出 ----
    @staticmethod
    def _export_target(project, failure):
        from voicepack_backend.air_voicepack import validate_filename
        from voicepack_backend.export_settings import export_directory, land_export_directory
        from voicepack_backend.project_paths import project_identity, read_project_descriptor

        item = failure["item"]
        filename = validate_filename(item.get("filename"))
        if failure.get("destination"):
            return Path(failure["destination"]) / filename

        config = read_project_descriptor(project)
        if failure.get("project_id") != project_identity(project, config):
            raise ValueError("补救记录缺少可验证的项目归属，无法恢复成品路径")
        settings = failure["settings"]
        key = item.get("land_slot_id") or item.get("trigger_id")
        if key and config["category"] == "land":
            from voicepack_backend.land_voicepack import load_land_store

            store = load_land_store(project)
            row = store["items"].get(key)
            if (store.get("project_id") != failure["project_id"] or not row
                    or row["filename"] != filename):
                raise ValueError("补救记录与陆战槽位映射不一致，无法恢复成品路径")
            return land_export_directory(project, settings, row) / filename
        language = item.get("language") or config.get("language", "zh")
        if key:
            from voicepack_backend.product_context import export_paths

            row = {"item_id": key, "trigger_id": key, "filename": filename}
            return export_paths(project, settings, [row], dict(config, language=language))[key]
        return export_directory(project, config, settings, language=language,
                                task_id=failure.get("task_id") or item.get("task_id")) / filename

    def _arguments(self, failure, *, gain, limiter, preview, purpose="export", context=None):
        from voicepack_backend.project_paths import processing_path
        from voicepack_backend.tool_paths import get_tool_paths

        item = copy.deepcopy(failure["item"])
        project = Path(context["project_path"]) if context is not None else self._project()
        arguments = dict(
            items=[item],
            destination=(str(failure.get("destination") or processing_path(project, "cache"))
                         if preview else str(self._export_target(project, failure).parent)),
            project_path=str(project),
            project_id=(context["project_id"] if context is not None else
                        str((self.project_ops.opened or {}).get("config", {}).get("project_id") or "")),
            speaker_id=failure.get("speaker_id") or item.get("speaker_id", ""),
            task_id=failure.get("task_id") or item.get("task_id", ""),
            settings=copy.deepcopy(failure["settings"]),
            preview=preview,
            protected_paths=copy.deepcopy(failure.get("protected_paths", [])),
            ffmpeg_path=str(get_tool_paths().export_ffmpeg),
            manual_parameters={"gain_db": gain, "limiter_enabled": limiter},
            manual_failure_id=failure.get("failure_id"),
        )
        # 旧版 prepare 模式的预览走 coordinator 的 operation="prepare" 分支：
        # 写出待确认的音轨准备记录，绝不发布到正式导出目录。
        if purpose == "prepare" and preview:
            arguments["operation"] = "prepare"
        return arguments

    def preview_start(self, payload: dict) -> dict:
        purpose = _purpose(payload)
        if any(job["failure"].get("failure_id") == payload.get("failure_id") for job in self._jobs.values()):
            raise ProjectOpsError("tools_manual_busy", {})
        # 作用域先于参数：越权的 payload 必须报 context_stale，不能被 gain/limiter 的形状检查提前顶掉。
        failure, context = self._request_failure(payload, restore_candidate=True)
        gain = _finite_gain(payload.get("gain_db"))
        limiter = payload.get("limiter_enabled")
        if not isinstance(limiter, bool):
            raise ProjectOpsError("tools_manual_bad_params", {"field": "limiter_enabled"})
        arguments = self._arguments(failure, gain=gain, limiter=limiter,
                                    preview=True, purpose=purpose, context=context)
        if context is not None and purpose == "prepare":
            arguments["slot_manual_preview"] = True
        job_id = self._core().start(arguments)
        if not job_id:
            raise ProjectOpsError("tools_manual_job_failed", {"detail": "作业未调度"})
        self._jobs[job_id] = {"failure": failure, "preview": True, "cancel": self._core().pending[job_id],
                              "params": {"gain_db": gain, "limiter_enabled": limiter},
                              "purpose": purpose, "project": Path(arguments["project_path"]),
                              "context": copy.deepcopy(context)}
        self._job_event(self._jobs[job_id], {"phase": "running", "job_id": job_id, "preview": True, "ratio": 0.0,
                     "purpose": purpose, "failure_id": failure.get("failure_id")})
        return {"status": "started", "job_id": job_id}

    def targets(self, payload: dict) -> dict:
        failure, context = self._request_failure(payload)
        project = Path(context["project_path"]) if context else self._project()
        target = self._export_target(project, failure)
        return {"destination": str(target.parent), "target": str(target),
                "conflict": target.is_file()}

    def confirm(self, payload: dict) -> dict:
        """预览记录与当前参数比对；需要响度例外时如实回报。"""
        failure, context = self._request_failure(payload)
        record = self._preview_record(failure, require_params=True, context=context)
        measurement = record.get("measurement") or {}
        state = str(measurement.get("integrated_loudness_status") or "")
        if state not in ("met", "unmeasurable", "target_unmet"):
            raise ProjectOpsError("tools_manual_preview_stale", {"reason": "measurement"})
        from voicepack_backend.audio_export import build_manual_confirmation, needs_exception
        preparation = failure.get("purpose") == "prepare"
        exception = needs_exception(record, for_preparation=preparation)[0]
        if exception and payload.get("exception_confirmed") is not True:
            return {"ok": False, "needs_exception": True,
                    "loudness_status": state,
                    "integrated_lufs": measurement.get("integrated_lufs"),
                    "true_peak_dbtp": measurement.get("true_peak_dbtp")}
        build_manual_confirmation(record, failure["item"],
                                  exception_confirmed=bool(payload.get("exception_confirmed")),
                                  for_preparation=preparation)
        return {"ok": True, "needs_exception": False, "loudness_status": state}

    def export_start(self, payload: dict) -> dict:
        # prepare 模式只确认进音轨，永不写正式导出目录。
        if _purpose(payload) == "prepare":
            raise ProjectOpsError("tools_manual_prepare_no_export", {})
        failure, context = self._request_failure(payload)
        record = self._preview_record(failure, require_params=True, context=context)
        measurement = record.get("measurement") or {}
        exception = bool(payload.get("exception_confirmed"))
        if (measurement.get("integrated_loudness_status") in ("unmeasurable", "target_unmet")
                and not exception):
            raise ProjectOpsError("tools_manual_exception_required", {})
        from voicepack_backend.audio_export import build_manual_confirmation

        confirmation = build_manual_confirmation(record, failure["item"],
                                                 exception_confirmed=exception)
        params = self._previews[str(failure.get("failure_id"))]["params"]
        arguments = self._arguments(failure, gain=params["gain_db"],
                                    limiter=params["limiter_enabled"], preview=False, context=context)
        replace = bool(payload.get("replace_existing"))
        expected = {}
        target = Path(str(arguments["destination"])) / str((failure.get("item") or {}).get("filename") or "")
        if target.is_file():
            from voicepack_backend.audio_export import file_hash

            expected[str(target)] = file_hash(target)
            if not replace:
                raise ProjectOpsError("tools_manual_target_exists", {"name": target.name})
        else:
            expected[str(target)] = None
        arguments.update(expected_targets=expected, replace_existing=replace,
                         manual_confirmation={failure["item"]["item_id"]: confirmation})
        job_id = self._core().start(arguments)
        if not job_id:
            raise ProjectOpsError("tools_manual_job_failed", {"detail": "作业未调度"})
        self._jobs[job_id] = {"failure": failure, "preview": False,
                              "cancel": self._core().pending[job_id],
                              "params": dict(params), "project": Path(arguments["project_path"]),
                              "context": copy.deepcopy(context)}
        self._job_event(self._jobs[job_id], {"phase": "running", "job_id": job_id, "preview": False, "ratio": 0.0,
                     "failure_id": failure.get("failure_id")})
        return {"status": "started", "job_id": job_id}

    def _current_settings(self) -> dict:
        """当前项目导出设置的**现值**，不是失败记录里冻结的那份存量。

        旧版 ``manual_export_dialog._settings_current`` 用 ``settings_provider()``
        读面板当前值；服务侧没有面板，权威是项目里的 ExportSettingsStore。
        """
        if self._settings_provider is not None:
            return copy.deepcopy(self._settings_provider())
        from voicepack_backend.export_settings import ExportSettingsStore

        settings, _revision = ExportSettingsStore(self._project()).load()
        return settings

    def prepare_confirm(self, payload: dict) -> dict:
        """prepare 模式：把试听效果确认为音轨，走 coordinator.confirm_prepare。

        与 export_start 的区别：不发布到正式导出目录、不写 expected_targets /
        manual_confirmation；采用时保留该次试听实测值。
        """
        failure, context = self._request_failure(payload)
        if context is not None and not context["preparation_id"]:
            raise ProjectOpsError("bad_params", {"field": "context.preparation_id"})
        record = self._preview_record(failure, require_params=True, context=context)
        measurement = record.get("measurement") or {}
        state = str(measurement.get("integrated_loudness_status") or "")
        if state not in ("met", "unmeasurable", "target_unmet"):
            raise ProjectOpsError("tools_manual_preview_stale", {"reason": "measurement"})
        item = copy.deepcopy(failure.get("item") or {})
        arguments = dict(
            operation="confirm_prepare",
            items=[item],
            project_path=context["project_path"] if context is not None else str(self._project()),
            project_id=(context["project_id"] if context is not None else
                        str((self.project_ops.opened or {}).get("config", {}).get("project_id") or "")),
            speaker_id=failure.get("speaker_id") or item.get("speaker_id", ""),
            task_id=failure.get("task_id") or item.get("task_id", ""),
            prepared_id=record.get("preparation_id"),
            exception_confirmed=False,
            settings=copy.deepcopy(failure.get("settings") or {}),
        )
        job_id = self._core().start(arguments)
        if not job_id:
            raise ProjectOpsError("tools_manual_job_failed", {"detail": "作业未调度"})
        params = dict(self._previews[str(failure.get("failure_id"))]["params"])
        self._jobs[job_id] = {"failure": failure, "preview": False,
                              "operation": "confirm_prepare",
                              "cancel": self._core().pending[job_id],
                              "params": params, "purpose": "prepare",
                              "project": Path(arguments["project_path"]),
                              "prepared_id": record.get("preparation_id"),
                              "context": copy.deepcopy(context)}
        self._job_event(self._jobs[job_id], {"phase": "running", "job_id": job_id, "preview": False,
                     "prepared": True, "purpose": "prepare", "ratio": 0.0,
                     "failure_id": failure.get("failure_id")})
        return {"status": "started", "job_id": job_id}

    def _preview_record(self, failure, *, require_params: bool, context=None) -> dict:
        """试听记录是否还能复用：判定唯一实现在 audio_export.preview_mismatch_reason。"""
        from voicepack_backend.audio_export import preview_mismatch_reason

        entry = self._previews.get(str(failure.get("failure_id")))
        if not entry:
            raise ProjectOpsError("tools_manual_preview_missing", {})
        record = entry["record"]
        if context is not None and (self._context_key(entry.get("context")) != self._context_key(context)
                or entry.get("project") != context["project_path"]
                or (context["preparation_id"] and record.get("preparation_id") != context["preparation_id"])):
            raise ProjectOpsError("tools_manual_context_stale", {})
        settings_error = None
        try:
            current = self._current_settings()
            if (failure.get("purpose") == "prepare"
                    and (self.project_ops.opened or {}).get("config", {}).get("workflow") != "tools"):
                # Compare the clip's frozen rate even if the product rate has since changed.
                current["sample_rate"] = failure["settings"].get("sample_rate")
        except (ValueError, OSError, RuntimeError, TypeError) as exc:
            # 读不到当前设置时仍先判条目/身份，最后才报设置不可读——
            # 原先也是「条目不符优先于设置不可读」。
            current, settings_error = None, exc
        expected = entry["params"] if require_params else None
        reason = preview_mismatch_reason(
            record, failure, current,
            expected_params=({"gain_db": expected["gain_db"],
                              "limiter_enabled": expected["limiter_enabled"]}
                             if expected is not None else None))
        if reason == "project_settings":
            raise ProjectOpsError("tools_manual_settings_changed", {})
        if reason == "settings":
            raise ProjectOpsError("tools_manual_preview_stale", {"reason": "settings"})
        if reason == "measurement":
            # 线上参数名沿用 "params"（旧事件与前端文案按它区分）。
            raise ProjectOpsError("tools_manual_preview_stale", {"reason": "params"})
        if reason:
            raise ProjectOpsError("tools_manual_preview_stale", {"reason": reason})
        if settings_error is not None:
            raise ProjectOpsError("tools_manual_settings_changed",
                                  {"detail": str(settings_error)[:200]}) from settings_error
        return record

    def cancel(self, payload=None) -> dict:
        context = self._context(payload or {})
        cancelled = False
        for job in list(self._jobs.values()):
            if context is not None and self._context_key(job.get("context")) != self._context_key(context):
                continue
            job["cancel"].set()
            cancelled = True
        return {"cancelled": cancelled}

    def state(self, payload=None) -> dict:
        context = self._context(payload or {})
        if context is not None and self._context_key(self._last.get("context")) != self._context_key(context):
            return {}
        return dict(self._last)

    # ---- 路由 ----
    def handle(self, op: str, payload: dict) -> dict:
        handlers = {
            "tools.manual.list": lambda: self.list(payload),
            "tools.manual.details": lambda: self.details(payload),
            "tools.manual.params.set": lambda: self.params_set(payload),
            "tools.manual.targets": lambda: self.targets(payload),
            "tools.manual.preview.start": lambda: self.preview_start(payload),
            "tools.manual.confirm": lambda: self.confirm(payload),
            "tools.manual.prepare.confirm": lambda: self.prepare_confirm(payload),
            "tools.manual.export.start": lambda: self.export_start(payload),
            "tools.manual.cancel": lambda: self.cancel(payload),
            "tools.manual.state": lambda: self.state(payload),
        }
        handler = handlers.get(op)
        if handler is None:
            return None
        return handler()
