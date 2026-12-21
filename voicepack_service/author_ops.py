"""M4 B6 author.* op（docs/ipc_protocol.md §6）：AimerWT 作品适配服务侧。

分工与纪律：
- **纯委托**：资料/媒体/分发计划的全部判定都在
  `voicepack_backend.author_adaptation.AuthorAdaptationStore` 与
  `voicepack_backend.author_adaptation_jobs.run_author_adaptation_job`
  （B4.5 共享执行核同款 worker 池 + 取消令牌）；本模块只做会话、调度、投影、
  事件，不复制任何校验语义。
- **大负载不过 IPC**（协议 §2）：后端 preview 把封面/头像编成 base64 data URL——
  本模块把它**落成内容寻址缓存文件**（`<cache>/author_preview/<sha>.png`），
  信封只回 `{path, sha256}`；样音只回路径。`media` 全表、`entries` 原文等一律
  不进信封（plan 除外——它是构建必须回传的冻结清单，KB 级）。
- **表单权威在客户端**：编辑中的表单/媒体选择由 C++ 侧持有；服务只存权威文档
  （`author_work.json`，revision CAS）与执行作业。草稿自动保存是显式 op，
  不是第四种离开选项（docs/author_adaptation.md 的语义）。
- **单作业**：同一时刻一个 author 作业（preview/save/check/build），第二动作回
  `author_job_active`。预览是高频动作，也占这一格——客户端在作业在跑时只保留
  最后一次请求意图（与 Widgets `_cover_pending` 同语义，代次由客户端管）。
"""

from __future__ import annotations

import base64
import copy
import hashlib
import os
from pathlib import Path

from voicepack_service.project_ops import ProjectOps, ProjectOpsError

#: 预览图缓存条目上限告警阈值（只增不删与头像/peaks 缓存同款债务，见交付文档）。
AUTHOR_PREVIEW_CACHE = "author_preview"


class AuthorOps:
    """服务内的作品适配会话（单会话；多客户端一期不做，见 handoff §10.7）。"""

    def __init__(self, project_ops=None, *, coordinator=None, settings_directory=None,
                 cache_directory=None):
        self.project_ops = project_ops or ProjectOps()
        self.session = None
        self._coordinator = coordinator
        self._settings_directory = settings_directory
        self._cache_directory = Path(cache_directory) if cache_directory else None
        self._jobs = {}          # job_id -> {operation}
        self._sender = None
        self.document = {}       # 最近一次 load/save 的投影（重连补拉用）
        self._pending_preview = None  # 客户端在作业在跑时留下的最后一次预览意图

    # ------------------------------------------------------------ 事件接线

    def bind_events(self, sender):
        self._sender = sender

    def _emit(self, op, payload):
        if self._sender is None:
            return
        try:
            self._sender(op, payload)
        except Exception:  # 管道已死等；作业线程不因事件发送失败而崩
            pass

    def _emit_job(self, job_id, operation, status, *, result=None, code="", detail="",
                  progress_done=0, progress_total=0):
        payload = {"job_id": job_id, "operation": operation, "status": status,
                   "progress_done": int(progress_done), "progress_total": int(progress_total)}
        if result is not None:
            payload["result"] = result
        if code:
            payload["code"] = code
        if detail:
            payload["detail"] = detail
        self._emit("author.job", payload)

    # ---------------------------------------------------------------- 会话

    def open_session(self, path):
        raw = str(path or "").strip()
        if not raw:
            raise ProjectOpsError("bad_params", {"field": "path"})
        requested = Path(raw)
        try:
            requested = requested.resolve()
        except OSError as exc:
            raise ProjectOpsError("project_invalid", {"detail": str(exc)})
        if self.session is not None and Path(self.session["path"]).resolve() == requested:
            return self.document or self.load()
        if self._jobs:
            raise ProjectOpsError("author_job_active",
                                  {"operation": next(iter(self._jobs.values()))})
        opened = self.project_ops.opened
        if opened is None or Path(opened["path"]).resolve() != requested:
            self.project_ops.open(str(requested))
            opened = self.project_ops.opened
        if opened is None:
            raise ProjectOpsError("internal_error", {"op": "author.load"})
        self.session = {"path": Path(opened["path"]), "config": dict(opened["config"])}
        return self.load()

    def _require_session(self):
        if self.session is None:
            raise ProjectOpsError("author_session_required", {})

    def _store(self):
        from voicepack_backend.author_adaptation import AuthorAdaptationStore

        return AuthorAdaptationStore(self.session["path"])

    # ------------------------------------------------------------ 投影纯函数

    def _cache_dir(self):
        if self._cache_directory is not None:
            return self._cache_directory
        override = os.environ.get("VOCALIS_AUTHOR_CACHE", "").strip()
        if override:
            return Path(override)
        from voicepack_backend.application_paths import get_app_paths

        return get_app_paths().cache_dir / AUTHOR_PREVIEW_CACHE

    @staticmethod
    def _write_data_url(data_url, cache_dir):
        """data URL → 内容寻址 PNG 文件；信封只回 path+sha（协议 §2）。"""
        if not isinstance(data_url, str) or not data_url.startswith("data:image/"):
            raise ProjectOpsError("author_invalid", {"detail": "预览图数据地址无效"})
        head, _, payload = data_url.partition(";base64,")
        if not payload or not head.endswith("png"):
            raise ProjectOpsError("author_invalid", {"detail": "预览图必须是 PNG data URL"})
        try:
            raw = base64.b64decode(payload, validate=True)
        except (ValueError, TypeError) as exc:
            raise ProjectOpsError("author_invalid", {"detail": "预览图 base64 解码失败：%s" % exc})
        digest = hashlib.sha256(raw).hexdigest()
        target = Path(cache_dir) / ("%s.png" % digest)
        if not target.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".tmp-%s" % os.getpid())
            tmp.write_bytes(raw)
            os.replace(tmp, target)
        return {"path": str(target), "sha256": digest}

    def _project_preview(self, preview):
        out = {"cover": None, "avatars": {}, "audio_paths": {}, "error": ""}
        if not isinstance(preview, dict):
            return out
        try:
            if preview.get("cover_data_url"):
                out["cover"] = self._write_data_url(preview["cover_data_url"], self._cache_dir())
            for key, value in (preview.get("related_avatar_data_urls") or {}).items():
                out["avatars"][str(key)] = self._write_data_url(value, self._cache_dir())
        except ProjectOpsError as exc:
            # 单图解码失败不吞整份预览：封面置空 + error 透出（与 Widgets 同语义）。
            out["error"] = str(exc.params.get("detail") or exc)
        out["audio_paths"] = {str(key): str(value)
                              for key, value in (preview.get("audio_paths") or {}).items()}
        return out

    def _project_doc(self, result):
        media = result.get("media") or {}
        cover_id = result.get("cover_asset_id") or ""
        cover = media.get(cover_id) if cover_id else None
        draft = result.get("draft")
        return {
            "revision": int(result.get("revision") or 0),
            "work_id": str(result.get("work_id") or ""),
            "info": result.get("info") or {},
            "draft": ({"info": draft.get("info") or {},
                       "media_inputs": draft.get("media_inputs") or {}} if isinstance(draft, dict) else None),
            "cover_saved": bool(cover_id),
            "cover_source_name": str((cover or {}).get("source_name") or ""),
            "distributions_count": len(result.get("distributions") or []),
            "suggested_output_directory": str(result.get("suggested_output_directory") or ""),
            "preview": self._project_preview(result.get("preview") or {}),
            "preview_error": str(result.get("preview_error") or ""),
        }

    # ---------------------------------------------------------------- 同步 op

    def load(self):
        self._require_session()
        try:
            result = self._store().load(for_preview=True)
        except ValueError as exc:
            raise ProjectOpsError("author_invalid", {"detail": str(exc)})
        self.document = self._project_doc(result)
        return dict(self.document)

    def profile(self):
        """全局个人资料快照（只读；「应用个人资料」唯一数据源）。

        只读 settings 存储，毫秒级——不走作业池（作者窗的「应用个人资料」按钮
        不需要进度反馈）。目录解析与 `_settings_path` 同源：显式注入 > 环境变量
        （隔离测试）> 程序旁 `user_data`（生产）。
        """
        from voicepack_backend.app_settings import AppSettingsStore

        directory = self._settings_path()
        if directory is None:
            from voicepack_backend.application_paths import get_app_paths

            directory = get_app_paths().data_dir
        return {"profile": AppSettingsStore(directory).load()["profile"]}

    def draft_save(self, info, media_inputs, expected_revision):
        self._require_session()
        try:
            result = self._store().save_draft(info, expected_revision,
                                              media_inputs=media_inputs)
        except ValueError as exc:
            raise self._map_value_error(exc)
        self.document = self._project_doc(result)
        return dict(self.document)

    def draft_discard(self, expected_revision):
        self._require_session()
        try:
            result = self._store().clear_draft(expected_revision)
        except ValueError as exc:
            raise self._map_value_error(exc)
        self.document = self._project_doc(result)
        return dict(self.document)

    @staticmethod
    def _map_value_error(exc):
        from voicepack_backend.author_adaptation import AuthorAdaptationConflict

        if isinstance(exc, AuthorAdaptationConflict):
            return ProjectOpsError("author_conflict", {"detail": str(exc)})
        return ProjectOpsError("author_invalid", {"detail": str(exc)})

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
            self._coordinator = coordinator
        return self._coordinator

    def _current_job(self):
        if not self._jobs:
            return None
        job_id, operation = next(iter(self._jobs.items()))
        return {"job_id": job_id, "operation": operation}

    def _require_idle(self):
        current = self._current_job()
        if current is not None:
            raise ProjectOpsError("author_job_active", {"operation": current["operation"]})

    def _start(self, operation, arguments):
        self._require_idle()
        job_id = self._core().start(dict(operation=operation,
                                         project_path=str(self.session["path"]),
                                         config=copy.deepcopy(self.session["config"]),
                                         **arguments))
        if not job_id:
            raise ProjectOpsError("author_invalid", {"detail": "作业未调度"})
        self._jobs[job_id] = operation
        self._emit_job(job_id, operation, "running")
        return {"job_id": job_id, "operation": operation, "status": "running"}

    def _on_message(self, job_id, text):
        if job_id in self._jobs:
            self._emit("author.log", {"job_id": job_id, "line": str(text)})

    def _on_progress(self, job_id, done, total):
        operation = self._jobs.get(job_id)
        if operation is None:
            return
        self._emit_job(job_id, operation, "running", progress_done=done, progress_total=total)

    def _on_finished(self, job_id, result, error):
        operation = self._jobs.pop(job_id, None)
        if operation is None:
            return
        result = result or {}
        cancelled = bool(result.get("cancelled")) or isinstance(error, InterruptedError)
        if cancelled:
            status = "cancelled"
        elif error:
            status = "failed"
        else:
            status = "succeeded"
        projected = None
        code = detail = ""
        if status == "succeeded":
            try:
                projected = self._project_result(operation, result)
            except ProjectOpsError as exc:
                status, code, detail = "failed", exc.code, str(exc.params.get("detail") or exc)
        elif error:
            # 作业异常经执行核只剩 str(exc)（类型不可辨）——统一 author_invalid，
            # 冲突语义由 detail 原文承载（backend 文案自明）；同步 op 才有类型映射。
            code = "author_invalid"
            detail = str(error)
        self._emit_job(job_id, operation, status, result=projected, code=code, detail=detail)
        if status == "succeeded" and operation in ("author_adaptation_save",
                                                   "author_adaptation_draft",
                                                   "author_adaptation_discard_draft"):
            self.document = projected or self.document
        if status != "running":
            self._drain_pending_preview()

    def _project_result(self, operation, result):
        if operation == "author_adaptation_preview":
            return {"info": result.get("info") or {},
                    "preview": self._project_preview(result.get("preview") or {})}
        if operation in ("author_adaptation_save", "author_adaptation_draft",
                         "author_adaptation_discard_draft"):
            return self._project_doc(result)
        if operation == "author_adaptation_check":
            return {"plan": result.get("plan") or {}}
        if operation == "author_adaptation_build":
            return {
                "plan_id": str(result.get("plan_id") or ""),
                "output_path": str(result.get("output_path") or ""),
                "mode": str(result.get("mode") or ""),
                "backup_path": str(result.get("backup_path") or ""),
                "package_size_bytes": int(result.get("package_size_bytes") or 0),
                "files": [{"relative_path": str(row.get("relative_path") or ""),
                           "kind": str(row.get("kind") or ""),
                           "size": int(row.get("size") or 0)}
                          for row in (result.get("files") or [])],
                "revision": int(result.get("revision") or 0),
            }
        return {}

    # ---------------------------------------------------------------- 动作

    def preview(self, info, media_inputs):
        self._require_session()
        current = self._current_job()
        if current is not None:
            if current["operation"] == "author_adaptation_preview":
                # 高频输入：只保留最后一次意图（客户端代次防旧回调，服务不排队）。
                self._pending_preview = (info, media_inputs)
                return {"queued": True, "operation": current["operation"]}
            raise ProjectOpsError("author_job_active", {"operation": current["operation"]})
        return self._start("author_adaptation_preview",
                           {"info": info, "media_inputs": media_inputs or {}})

    def save(self, info, media_inputs, expected_revision):
        self._require_session()
        return self._start("author_adaptation_save",
                           {"info": info, "media_inputs": media_inputs or {},
                            "expected_revision": expected_revision})

    def check(self, bank_files, output_path, mode, info_bank, cover_bank):
        self._require_session()
        return self._start("author_adaptation_check",
                           {"bank_files": bank_files, "output_path": str(output_path or ""),
                            "mode": str(mode or "full"), "info_bank": bool(info_bank),
                            "cover_bank": bool(cover_bank)})

    def build(self, plan, overwrite_confirmed):
        self._require_session()
        if not isinstance(plan, dict) or not plan.get("plan_id"):
            raise ProjectOpsError("author_not_ready", {"reason": "plan_missing"})
        return self._start("author_adaptation_build",
                           {"plan": plan, "overwrite_confirmed": bool(overwrite_confirmed)})

    def cancel(self):
        current = self._current_job()
        if current is None:
            return {"cancelled": False}
        token = self._core().pending.get(current["job_id"])
        if token is None:
            raise ProjectOpsError("bad_params", {"field": "job_id"})
        token.set()
        return {"cancelled": True, "job_id": current["job_id"]}

    def _drain_pending_preview(self):
        """作业收尾后补跑被合并的最后一次预览意图（事件循环轮内串行）。"""
        pending, self._pending_preview = self._pending_preview, None
        if pending is None or self._jobs:
            return
        try:
            self.preview(*pending)
        except ProjectOpsError:
            pass

    def cancel_all(self):
        if self._coordinator is not None:
            self._coordinator.cancel_all()
