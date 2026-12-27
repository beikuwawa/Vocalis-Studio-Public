"""四阶段工作台 op（M5.3）：`flow.*`。

阶段映射（docs/frontend_m5_trainflow.md §8）：
- 01 音频标注：`flow.annotation.get` / `flow.annotation.waveform` /
  `flow.annotation.review` / `flow.asr.start`
- 02 数据集格式化：`flow.dataset.inspect`（执行走既有 `task.submit(dataset_*)`）
- 04 推理生成：`flow.infer.history` / `flow.infer.start`

纪律：
- 会话复用 `TrainingOps`（同一项目/说话人/版本），不复制一套打开校验；
- 标注读写全部经 `AnnotationStore`（CAS、原子换入、部分采用确认都在后端）；
- ASR 清单冻结与推理请求合成全部在服务侧完成，客户端不拼冻结值；
- 大块数据不过 IPC：波形是内容寻址 peaks 文件 + SHA；日志只回尾部行；
- 服务主线程只做投影与提交；SHA 扫描在 QThreadPool，结果经 queued 信号回主线程。
"""

import copy
import hashlib
import json
import os
import stat
import threading
import wave
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from voicepack_backend.bundles import (
    CPUFAST_BUNDLE,
    CPUFAST_VERSIONS,
    LEGACY_BUNDLE,
    V5_BUNDLE,
    V5_VERSIONS,
    resolve_bundle,
)
from voicepack_backend.project_access import ProjectBusyError
from voicepack_backend.reference_cards import ReferenceCardConflict, ReferenceCardError

from voicepack_backend.annotations import (
    AnnotationConflict,
    AnnotationError,
    AnnotationStore,
    preview_list_sources,
    prepare_asr_inventory,
    review_summary,
    row_stats,
)
from voicepack_backend.synthesis_draft import (
    AudioDraftError,
    AudioDraftStore,
    V5AudioDraftStore,
    synthesis_defaults,
    validate_synthesis_settings,
)
from voicepack_backend.gsv_task_contract import TaskKind, TaskRequest

from voicepack_service.audio_ops import PEAKS_COLUMNS, encode_peaks
from voicepack_service.project_ops import ProjectOpsError
from voicepack_service.training_ops import asr_task_summary

#: 推理历史一次最多投影多少条（KB 级）。
INFERENCE_HISTORY_LIMIT = 30
#: 格式化日志尾部行数（与 pack.log_tail 同口径，原样展示不翻译）。
DATASET_LOG_TAIL = 40
#: 01 列表一次最多投影多少条（121 条数据集常见；行文本全文下发，不截断）。
ANNOTATION_ROW_LIMIT = 240

#: 合成参数默认值——与 Widgets 共用同一 backend 模块（不再维护服务侧镜像）。
SYNTHESIS_DEFAULTS = synthesis_defaults()

#: 04 页可编辑的参数（与 Widgets 高级面板同一字段集；设备/参考音频/CPUFast 另行管理）。
SYNTHESIS_EDITABLE = (
    "top_k", "top_p", "temperature", "repetition_penalty", "speed_factor",
    "batch_size", "batch_threshold", "fragment_interval", "text_split_method", "text_lang",
    "split_bucket", "parallel_infer", "is_half", "seed", "sample_steps",
    "cfg_rate", "use_cuda_graph", "use_flash_attention",
)

_V5_LANGUAGES = {"zh": "all_zh", "ja": "all_ja", "jp": "all_ja", "en": "en"}

_LANGUAGE_CODES = {"zh": "all_zh", "ja": "all_ja", "jp": "all_ja", "en": "en",
                   "all_en": "en"}  # 兼容旧服务生成的无效英语目标别名；不改参考语言。

_AUDIO_SUFFIXES = frozenset((".wav", ".flac", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wma",
                             ".aiff", ".aif"))

# 常驻推理会话：QML 前端只有一个 04 页，owner 用固定串即可（Widgets 侧按窗口实例
# 生成 uuid，是因为它可能同开多扇制作页）。可见性 owner 不注销会让会话既不进空闲
# 释放、也进不了「页面在前景」判定。
_SESSION_OWNER = "qml-infer-page"
# 与 voicepack_ui/inference_session_controls.py 的 _WARMING_STATES / 释放按钮可用集
# 同口径；两处不一致会让 QML 显示的会话状态和 Widgets 互相矛盾。
_SESSION_WARMING = frozenset(("starting", "warming", "preflighting", "checking", "loading"))
_SESSION_RELEASABLE = _SESSION_WARMING | frozenset(("ready", "idle", "queued", "waiting"))


def _duration_ms(path: Path) -> int:
    """只读 WAV 头；非 WAV 或损坏返回 0（不阻塞投影，页面显示 —）。"""
    try:
        with wave.open(str(path), "rb") as handle:
            rate = handle.getframerate() or 0
            frames = handle.getnframes() or 0
    except (OSError, EOFError, wave.Error):
        return 0
    return int(round(frames * 1000.0 / rate)) if rate else 0


def _tail_lines(path: Path, limit: int) -> list:
    if not path.is_file():
        return []
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 64 * 1024))
            blob = handle.read()
    except OSError:
        return []
    lines = blob.decode("utf-8", "replace").splitlines()
    return lines[-limit:]


class _AsrSignals(QObject):
    """冻结清单线程 → 服务主线程（queued）。"""

    progress = Signal(object, int, int)
    done = Signal(object, object, object)
    failed = Signal(object, str, str)


class _AsrInventory(QRunnable):
    def __init__(self, request, bind, signals: _AsrSignals, cancelled: threading.Event) -> None:
        super().__init__()
        self.request = request
        self.bind = bind
        self.signals = signals
        self.cancelled = cancelled

    def run(self) -> None:
        try:
            runtime, parameters = self.bind(self.request.parameters, cancelled=self.cancelled.is_set)
            if self.cancelled.is_set():
                return
            request = replace(self.request, inputs={**self.request.inputs, **runtime}, parameters=parameters)
            inventory = prepare_asr_inventory(
                request.inputs["audio_dir"],
                progress=lambda done, total: self.signals.progress.emit(self.cancelled, done, total))
        except ProjectOpsError as exc:
            if not self.cancelled.is_set():
                self.signals.failed.emit(self.cancelled, exc.code, exc.params.get("detail", str(exc)))
            return
        except (AnnotationError, OSError, ValueError) as exc:
            self.signals.failed.emit(self.cancelled, "asr_inventory_failed", str(exc))
            return
        if self.cancelled.is_set():
            return
        self.signals.done.emit(self.cancelled, request, inventory)


class _ExportSignals(QObject):
    """导出线程 → 服务主线程（queued）。"""

    progress = Signal(int, int)
    done = Signal(str, int, int)
    failed = Signal(str, str)


class _ExportJob(QRunnable):
    """把推理任务的真实产物导出到用户选定的新目录（后端做全部校验与事务）。"""

    def __init__(self, session, destination, items, sample_rate, signals, cancelled) -> None:
        super().__init__()
        self.session = session
        self.destination = destination
        self.items = items
        self.sample_rate = sample_rate
        self.signals = signals
        self.cancelled = cancelled

    def run(self) -> None:
        from voicepack_backend.audio_export import export_audio_items

        try:
            manifest = export_audio_items(
                self.items, self.destination,
                project_path=self.session["path"],
                speaker_id=self.session["speaker_id"],
                task_id=self.items[0]["task_id"],
                project_id=self.session["document"]["project_id"],
                sample_rate=self.sample_rate,
                cancelled=self.cancelled.is_set,
                progress=lambda done, total: self.signals.progress.emit(int(done), int(total)),
            )
        except Exception as exc:  # 后端校验/IO/取消都走失败事件，服务不倒
            code = "export_cancelled" if self.cancelled.is_set() else "export_failed"
            self.signals.failed.emit(code, str(exc))
            return
        rows = manifest.get("items") or []
        total_bytes = sum(int(row.get("size") or 0) for row in rows)
        self.signals.done.emit(str(manifest.get("destination") or self.destination),
                               len(rows), total_bytes)


class FlowOps:
    """四阶段工作台的服务侧会话（复用 TrainingOps 的同一会话）。"""

    def __init__(self, training_ops) -> None:
        self.train = training_ops
        self._duration_cache: dict = {}
        self._asr_signals = _AsrSignals()
        self._asr_signals.progress.connect(self._on_asr_progress)
        self._asr_signals.done.connect(self._on_asr_inventory)
        self._asr_signals.failed.connect(self._on_asr_failed)
        self._asr_job = None
        self._export_signals = _ExportSignals()
        self._export_signals.progress.connect(self._on_export_progress)
        self._export_signals.done.connect(self._on_export_done)
        self._export_signals.failed.connect(self._on_export_failed)
        self._export_job = None

    # ------------------------------------------------------------------ 公共

    def _session(self) -> dict:
        return self.train._require_session()

    def _store(self) -> AnnotationStore:
        session = self._session()
        try:
            return AnnotationStore(session["path"], session["speaker_id"],
                                   session["document"]["project_id"])
        except (AnnotationError, OSError, KeyError) as exc:
            raise ProjectOpsError("annotation_invalid", {"detail": str(exc)})

    def _emit(self, op: str, payload: dict) -> None:
        self.train._emit(op, payload)

    def _records(self, kind: str) -> list:
        session = self._session()
        records = self.train.task_manager.records(session["path"], session["speaker_id"])
        return [record for record in records
                if str(getattr(record.request.kind, "value", record.request.kind)) == kind]

    def _audio_metadata(self, path: Path) -> tuple[int, bool]:
        try:
            info = path.stat()
        except OSError:
            return 0, False
        if not stat.S_ISREG(info.st_mode) or not info.st_size:
            return 0, False
        key = (str(path), info.st_size, info.st_mtime_ns)
        if key not in self._duration_cache:
            if len(self._duration_cache) > 2048:
                self._duration_cache.clear()
            self._duration_cache[key] = _duration_ms(path)
        return self._duration_cache[key], True

    # -------------------------------------------------------------- 01 标注读

    def annotation_get(self, *, summary_only=False) -> dict:
        session = self._session()
        store = self._store()
        revision = ""
        rows = []
        stats = {"total": 0, "succeeded": 0, "failed": 0, "skipped": 0, "pending": 0,
                 "reviewed": 0, "unreviewed": 0, "total_ms": 0}
        try:
            if summary_only:
                # 概览只需要已发布的修订号和计数。详细行按需在后台分页打开。
                index = store._index()
                revision = index.get("active_revision", "")
                if revision:
                    stats.update(index["revisions"][revision]["stats"])
            else:
                revision = store.current_revision()
            if revision and not summary_only:
                record = store.read_revision(revision)
                rows = record["rows"]
                stats.update(row_stats(rows))
                stats.update(review_summary(rows))
        except (AnnotationError, OSError, ValueError, KeyError) as exc:
            raise ProjectOpsError("annotation_invalid", {"detail": str(exc)})

        projected, total_ms = [], 0
        for row in rows[:ANNOTATION_ROW_LIMIT]:
            path = Path(row["path"])
            duration, audio_available = self._audio_metadata(path)
            total_ms += duration
            projected.append({
                "item_id": str(row["item_id"]),
                "name": str(row.get("name") or path.name),
                # 全文下发：客户端把行文本当编辑底稿回写，截断会把长句改短。
                "text": str(row.get("text") or ""),
                "status": str(row.get("status") or ""),
                "reviewed": bool(row.get("reviewed")),
                "language": _LANGUAGE_CODES.get(str(row.get("language") or ""),
                                                str(row.get("language") or "")),
                "edited": bool(row.get("edited")),
                "duration_ms": duration,
                "audio_available": audio_available,
                "error": str(row.get("error") or "")[:200],
                "audio_path": str(path),
            })
        stats["total_ms"] = total_ms
        stats["truncated"] = len(rows) > ANNOTATION_ROW_LIMIT

        saved = self.train._speaker_row()
        asr_record = self._latest_asr()
        return {
            "revision": revision,
            "audio_dir": str(saved.get("audio_dir") or ""),
            "list_path": str(saved.get("list_path") or ""),
            "asr_metadata_path": str(saved.get("asr_metadata_path") or ""),
            "ready": bool(saved.get("annotation_ready")),
            "rows": projected,
            "stats": stats,
            "truncated": len(rows) > ANNOTATION_ROW_LIMIT,
            "asr": asr_task_summary(asr_record),
            "dataset_language": (asr_record.request.parameters or {}).get("language", "") if asr_record else "",
            "settings": self._asr_settings(),
            "busy": self._owns_asr_inventory(session),
            "project": self._project_block(session),
        }

    def _project_block(self, session: dict) -> dict:
        """页头共用的项目身份。说话人可读名必须一起给：路径里只有稳定 ID
        （speakers\\<hash>\\…），前端没有名字就只能把 ID 当文案显示。"""
        config = session["config"]
        speaker = next((row for row in config.get("speakers") or []
                        if row.get("id") == session["speaker_id"]), {})
        return {
            "name": str(config.get("name") or ""),
            "language": str(config.get("language") or ""),
            "speaker_name": str(speaker.get("name") or ""),
            "speaker_id": session["speaker_id"],
            "speakers": [{"id": row["id"], "name": row["name"]}
                         for row in config.get("speakers") or []],
        }

    def _latest_asr(self):
        try:
            records = self._records("asr")
        except (ProjectOpsError, OSError, KeyError):
            return None
        # Reference transcription has its own exact-task cancel/result UI. Missing
        # purpose is the historical dataset contract, not a reference request.
        return next((record for record in records if
            (record.request.parameters or {}).get("purpose", "dataset_annotation")
            == "dataset_annotation"), None)

    @classmethod
    def _local_asr_binding(cls, parameters, *, cancelled=None):
        from voicepack_backend.asr_models import AsrModelStore
        from voicepack_backend.asr_runtime_selection import select_asr_runtime

        engine, model_id = parameters["engine"], parameters["model_id"]
        try:
            models = AsrModelStore().task_models(engine, model_id, cancelled=cancelled)
        except (OSError, ValueError) as exc:
            raise ProjectOpsError("asr_model_unavailable", {"detail": str(exc)}) from exc
        try:
            model = next((r for r in models if r["id"] == model_id and r["engine"] == engine), None)
            runtime = select_asr_runtime(engine, parameters["device"], parameters["compute_type"],
                                         parameters["gpu_index"], model=model, model_id=model_id, cancelled=cancelled)
        except (OSError, ValueError, RuntimeError) as exc:
            raise ProjectOpsError("asr_runtime_unavailable", {"detail": str(exc)}) from exc
        selected = runtime["model"]
        paths = {key: selected[key] for key in ("model_path", "vad_path", "punc_path") if selected.get(key)}
        return runtime["inputs"], {**parameters, **paths, "model_size": selected["model_size"],
                                   "resolved_model_id": selected["id"], "device": runtime["device"],
                                   "compute_type": runtime["compute_type"]}

    def _asr_settings(self) -> dict:
        from voicepack_backend.asr import model_sizes

        config = self.asr_settings_get()
        defaults = config["settings"]
        row = next((r for r in config["options"]["models"] if r["id"] == config["effective_model_id"]), {})
        return {**defaults, "model_path": row.get("model_path", ""), "model_exists": row.get("model_found", False),
                "sizes": model_sizes(), "detail": row.get("detail", "")}

    # ------------------------------------------------------------ 01 波形/校对

    def _row(self, item_id: str) -> dict:
        store = self._store()
        revision = store.current_revision()
        if not revision:
            raise ProjectOpsError("annotation_empty", {})
        try:
            rows = store.read_revision(revision)["rows"]
        except (AnnotationError, OSError, ValueError) as exc:
            raise ProjectOpsError("annotation_invalid", {"detail": str(exc)})
        for row in rows:
            if str(row.get("item_id")) == item_id:
                return row
        raise ProjectOpsError("annotation_item_unknown", {"item_id": item_id})

    def annotation_waveform(self, item_id: str, bins=PEAKS_COLUMNS) -> dict:
        if not isinstance(item_id, str) or not item_id:
            raise ProjectOpsError("bad_params", {"field": "item_id"})
        try:
            columns = int(bins)
        except (TypeError, ValueError):
            raise ProjectOpsError("bad_params", {"field": "bins"})
        if not 1 <= columns <= 4096:
            raise ProjectOpsError("bad_params", {"field": "bins"})
        row = self._row(item_id)
        path = Path(row["path"])
        if not path.is_file():
            raise ProjectOpsError("audio_missing", {"item_id": item_id, "path": str(path)})

        from voicepack_backend.audio_edits import read_pcm_wave, waveform_peaks
        from voicepack_service.audio_ops import AudioOps

        try:
            pcm = read_pcm_wave(path)
            peaks = waveform_peaks(pcm, bins=columns)
        except (OSError, ValueError, EOFError) as exc:
            raise ProjectOpsError("audio_unreadable", {"item_id": item_id, "detail": str(exc)})
        if not peaks:
            raise ProjectOpsError("audio_unreadable", {"item_id": item_id, "detail": "empty"})
        blob = encode_peaks(peaks)
        digest = hashlib.sha256(blob).hexdigest()
        try:
            target = AudioOps._write_peaks(digest, blob)
        except OSError as exc:
            raise ProjectOpsError("audio_unreadable",
                                  {"item_id": item_id, "detail": "peaks 缓存不可写：%s" % exc})
        return {
            "item_id": item_id,
            "audio_path": str(path),
            "duration_ms": int(round(float(pcm.get("duration") or 0.0) * 1000.0)),
            "sample_rate": int(pcm.get("rate") or 0),
            "channels": int(pcm.get("channels") or 0),
            "peaks": {"path": str(target), "sha256": digest, "columns": len(peaks)},
        }

    def annotation_review(self, item_id: str, text=None, reviewed=None) -> dict:
        if not isinstance(item_id, str) or not item_id:
            raise ProjectOpsError("bad_params", {"field": "item_id"})
        store = self._store()
        revision = store.current_revision()
        if not revision:
            raise ProjectOpsError("annotation_empty", {})
        try:
            record = store.read_revision(revision)
        except (AnnotationError, OSError, ValueError) as exc:
            raise ProjectOpsError("annotation_invalid", {"detail": str(exc)})
        rows = copy.deepcopy(record["rows"])
        target = next((row for row in rows if str(row.get("item_id")) == item_id), None)
        if target is None:
            raise ProjectOpsError("annotation_item_unknown", {"item_id": item_id})
        if text is not None:
            if not isinstance(text, str):
                raise ProjectOpsError("bad_params", {"field": "text"})
            value = text.strip()
            if target.get("status") == "succeeded" and not value:
                raise ProjectOpsError("bad_params", {"field": "text"})
            if value != str(target.get("text") or ""):
                target["text"] = value
                target["edited"] = True
        if reviewed is not None:
            target["reviewed"] = bool(reviewed)
        try:
            store.save_revision(rows, expected_revision=revision, allow_partial=True,
                                base_revision=revision)
        except AnnotationConflict as exc:
            raise ProjectOpsError("annotation_conflict", {"detail": str(exc)})
        except (AnnotationError, OSError, ValueError) as exc:
            raise ProjectOpsError("annotation_save_failed", {"detail": str(exc)})
        return self.annotation_get()

    # ------------------------------------------------- 01 外部标注导入 / 另存 / 采纳

    def _annotation_session(self, payload):
        session = self._session()
        if (payload.get("speaker_id", session["speaker_id"]) != session["speaker_id"]
                or payload.get("project_id", session["document"]["project_id"]) != session["document"]["project_id"]):
            raise ProjectOpsError("annotation_editor_context_stale", {})
        return session

    def annotation_import(self, payload: dict) -> dict:
        """导入外部 .list：必须显式确认「外部标签映射到当前说话人」。

        与 Widgets 的标注导入同一后端入口（`AnnotationStore.import_list`），
        不新造校验；未确认映射、多说话人标签混入都由后端拒绝且原文件不动。
        """
        list_path = str(payload.get("list_path") or "")
        if not list_path:
            raise ProjectOpsError("bad_params", {"field": "list_path"})
        session = self._annotation_session(payload)
        speaker = session["speaker_id"]
        project_id = session["document"]["project_id"]
        store = self._store()
        drafts = session["store"]
        saved = drafts.load()["speakers"][speaker]
        expected = store.current_revision()
        if payload.get("preview_only") is True:
            try:
                locations = preview_list_sources(list_path, str(payload.get("audio_dir", saved.get("audio_dir")) or ""))
            except (OSError, ValueError) as exc:
                raise ProjectOpsError("annotation_invalid", {"detail": str(exc)}) from exc
            source_labels = sorted(locations)
            return {"source_labels": source_labels, "source_locations": [locations[s] for s in source_labels],
                    "project_id": project_id, "speaker_id": speaker,
                    "speaker_name": self._project_block(session)["speaker_name"],
                    "expected_revision": expected, "input_revision": saved["input_revision"]}
        if payload.get("confirmed_mapping") is not True:
            raise ProjectOpsError("annotation_mapping_unconfirmed", {})
        if (payload.get("expected_revision", expected) != expected
                or payload.get("input_revision", saved["input_revision"]) != saved["input_revision"]):
            raise ProjectOpsError("annotation_conflict", {"detail": "当前标注或说话人输入已改变，请重新确认导入。"})
        labels = payload.get("source_labels")
        if labels is not None and (not isinstance(labels, list)
                                   or not all(isinstance(item, str) for item in labels)):
            raise ProjectOpsError("bad_params", {"field": "source_labels"})
        try:
            record = store.import_list(list_path,
                                       audio_dir=str(payload.get("audio_dir", saved.get("audio_dir")) or ""),
                                       use_selected_directory=payload.get("use_selected_directory") is True,
                                       confirmed_mapping=True,
                                       source_labels=labels,
                                       mark_reviewed=payload.get("mark_reviewed") is True,
                                       expected_revision=expected, activate=False)
        except AnnotationConflict as exc:
            raise ProjectOpsError("annotation_conflict", {"detail": str(exc)})
        except (AnnotationError, OSError, ValueError) as exc:
            raise ProjectOpsError("annotation_save_failed", {"detail": str(exc)})
        if payload.get("activate", True):
            result = self.annotation_adopt({"revision": record["revision"],
                                            "summary_only": payload.get("summary_only") is True},
                                           expected_revision=expected, expected_input=saved["input_revision"])
        else:
            result = self.annotation_get()
        result["imported"] = {"revision": record.get("revision", ""),
                              "rows": len(record.get("rows") or []),
                              "source": str(list_path),
                              "input_revision": session["document"]["speakers"][speaker]["input_revision"]}
        return result

    def annotation_export(self, payload: dict) -> dict:
        """另存当前（或指定）修订为 .list：后端禁止覆盖原音频/原外部标注。"""
        destination = str(payload.get("destination") or "")
        if not destination:
            raise ProjectOpsError("bad_params", {"field": "destination"})
        self._annotation_session(payload)
        store = self._store()
        try:
            path = store.export_list(destination,
                                     revision=str(payload.get("revision") or "") or None)
        except (AnnotationError, OSError, ValueError) as exc:
            raise ProjectOpsError("annotation_export_failed", {"detail": str(exc)})
        return {"path": str(path)}

    def annotation_candidates(self) -> dict:
        """列出尚未采用的 ASR 候选修订（index.json 里 candidate=true 的档）。"""
        store = self._store()
        try:
            index = store._index()
        except (AnnotationError, OSError, ValueError) as exc:
            raise ProjectOpsError("annotation_invalid", {"detail": str(exc)})
        active = index.get("active_revision", "")
        items = []
        for revision, entry in sorted((index.get("revisions") or {}).items(),
                                      key=lambda row: str((row[1] or {}).get("created_at") or ""),
                                      reverse=True):
            if not isinstance(entry, dict) or not entry.get("candidate"):
                continue
            stats = entry.get("stats") or {}
            items.append({"revision": str(revision),
                          "created_at": str(entry.get("created_at") or ""),
                          "source_task_id": str(entry.get("source_task_id") or ""),
                          "active": str(revision) == active,
                          "partial_confirmed": bool(entry.get("partial_confirmed")),
                          "stats": {key: int(stats.get(key) or 0) for key in
                                    ("total", "processed", "succeeded", "failed", "skipped",
                                     "pending")}})
        return {"items": items, "count": len(items), "active_revision": active}

    def annotation_adopt(self, payload: dict, *, expected_revision=None, expected_input=None) -> dict:
        """采纳候选修订为当前标注：activate_revision + 草稿指针一起换。

        镜像 `voicepack_ui/annotation_coordinator._adopt` 的语义（那个模块顶层导入
        QtWidgets，服务不得加载）：CAS 换 active_revision → 写草稿指针；草稿写失败
        只回滚自己刚设的指针，保留历史文件。
        """
        from voicepack_backend.annotations import _lock

        revision = str(payload.get("revision") or "")
        if not revision:
            raise ProjectOpsError("bad_params", {"field": "revision"})
        confirmed = bool(payload.get("confirmed_partial"))
        session = self._session()
        store = self._store()
        # activate_revision 在租约内完整校验后才发布，不在锁外预读两遍。
        drafts = session["store"]
        with _lock(drafts.path):
            document = drafts.load()
            saved = document["speakers"][session["speaker_id"]]
            expected = store.current_revision() if expected_revision is None else expected_revision
            if expected_input is not None and saved["input_revision"] != expected_input:
                raise ProjectOpsError("annotation_conflict", {"detail": "说话人输入已改变，请重新确认导入。"})
            try:
                active = store.activate_revision(revision, expected_revision=expected,
                                                 confirmed_partial=confirmed)
            except AnnotationConflict as exc:
                raise ProjectOpsError("annotation_conflict", {"detail": str(exc)})
            except (AnnotationError, OSError, ValueError) as exc:
                raise ProjectOpsError("annotation_save_failed", {"detail": str(exc)})
            try:
                drafts.patch_speaker(session["speaker_id"], {
                    "list_path": active["list_path"],
                    "audio_dir": active.get("audio_dir", ""),
                    "annotation_revision": active["revision"],
                    "annotation_state": "partial" if active["stats"]["failed"]
                    + active["stats"]["pending"] else "ready",
                    "annotation_ready": True,
                    "asr_task_id": active.get("source_task_id") or active.get("task_id") or "",
                    "asr_candidate_revision": "",
                    "asr_stats": active["stats"],
                    "asr_metadata_path": active["metadata_path"],
                }, expected_input_revision=saved["input_revision"])
            except (OSError, ValueError) as exc:
                with _lock(store.index_path):
                    index = store._index()
                    if index.get("active_revision") == active["revision"]:
                        index["active_revision"] = expected
                        from voicepack_backend.storage import write_json

                        write_json(store.index_path, index)
                raise ProjectOpsError("annotation_save_failed", {"detail": str(exc)})
        # patch_speaker 已把新指针写盘：会话缓存必须回读权威档，否则随后的
        # flow.annotation.get 还会拿旧 `annotation_ready` 报「未就绪」。
        session["document"] = drafts.load()
        session["baseline"] = copy.deepcopy(session["document"])
        result = self.annotation_get(summary_only=True) if payload.get("summary_only") is True else self.annotation_get()
        result["adopted"] = {"revision": active["revision"], "stats": active["stats"]}
        return result

    # ------------------------------------------------- 04 参考卡片（ReferenceCardStore）

    def _card_store(self, payload=None):
        from voicepack_backend.tool_paths import get_tool_paths
        from voicepack_backend.reference_cards import ReferenceCardStore

        session = self._session()
        if (isinstance(payload, dict) and "project_path" in payload
                and Path(payload["project_path"]).resolve() != Path(session["path"]).resolve()):
            raise ProjectOpsError("cards_invalid", {"detail": "参考卡片归属与当前项目位置不一致。"})
        for field, current in (("project_id", session["document"]["project_id"]),
                               ("speaker_id", session["speaker_id"])):
            if isinstance(payload, dict) and field in payload and payload[field] != current:
                raise ProjectOpsError("cards_invalid", {"detail": "参考卡片归属与当前项目或说话人不一致。"})
        try:
            return ReferenceCardStore(session["path"], session["document"]["project_id"],
                                      session["speaker_id"],
                                      ffmpeg_path=get_tool_paths().export_ffmpeg)
        except ProjectBusyError as exc:
            raise ProjectOpsError("cards_busy", {"detail": str(exc)})
        except OSError as exc:
            raise ProjectOpsError("cards_unavailable", {"detail": str(exc)})
        except (ValueError, KeyError) as exc:
            raise ProjectOpsError("cards_invalid", {"detail": str(exc)})

    @staticmethod
    def _card_error(exc):
        """Map card-store failures without folding busy/IO into 'invalid'.

        ProjectBusyError is a ValueError subclass and must be checked first;
        OSError means the store could not be read/written (permissions, read-only
        share), which the UI should present as temporarily unavailable rather
        than as malformed card data.
        """
        if isinstance(exc, ProjectBusyError):
            return ProjectOpsError("cards_busy", {"detail": str(exc)})
        if isinstance(exc, OSError):
            return ProjectOpsError("cards_unavailable", {"detail": str(exc)})
        return ProjectOpsError("cards_invalid", {"detail": str(exc)})

    def _cards_flat(self, payload=None) -> dict:
        store = self._card_store(payload)
        try:
            document = store.load()
        except ProjectBusyError as exc:
            raise ProjectOpsError("cards_busy", {"detail": str(exc)})
        except OSError as exc:
            raise ProjectOpsError("cards_unavailable", {"detail": str(exc)})
        except ValueError as exc:
            raise ProjectOpsError("cards_invalid", {"detail": str(exc)})
        cards = []
        for card in document.get("cards") or []:
            try:
                store.resolve_audio(card, verify_hash=False)
                available = True
            except (OSError, ValueError):
                available = False
            cards.append({
                "id": str(card.get("id") or ""),
                "name": str(card.get("name") or ""),
                "prompt_text": str(card.get("prompt_text") or ""),
                "prompt_lang": str(card.get("prompt_lang") or ""),
                "card_revision": int(card.get("card_revision") or 0),
                "duration_seconds": float(card.get("duration_seconds") or 0.0),
                "updated_at": str(card.get("updated_at") or ""),
                "available": available,
            })
        session = self._session()
        speaker = next((row for row in session["config"].get("speakers", [])
                        if row.get("id") == store.speaker_id), {})
        return {"revision": int(document.get("revision") or 0), "cards": cards,
                "count": len(cards), "project_id": store.project_id,
                "project_path": str(store.project), "speaker_id": store.speaker_id,
                "speaker_name": str(speaker.get("name") or store.speaker_id),
                "version": self.train._active_version(), "locked": not self._write_guard()}

    def cards_list(self, payload=None) -> dict:
        return self._cards_flat(payload)

    def cards_get(self, payload: dict) -> dict:
        """Read a complete, verified card; selection is separate from library saves."""
        store = self._card_store(payload)
        card_id = str(payload.get("card_id") or "")
        if not card_id:
            raise ProjectOpsError("bad_params", {"field": "card_id"})
        try:
            document = store.load()
            card = next((row for row in document["cards"] if row["id"] == card_id), None)
            if card is None:
                raise ReferenceCardError("参考卡片不存在或已移除。")
            path = store.resolve_audio(card)
        except (ReferenceCardError, ProjectBusyError, OSError, ValueError) as exc:
            raise self._card_error(exc)
        return {"revision": document["revision"], "card": copy.deepcopy(card),
                "audio_path": str(path), "project_id": store.project_id,
                "project_path": str(store.project), "speaker_id": store.speaker_id}

    def cards_inspect(self, payload: dict) -> dict:
        """Read-only shared reference validation; never transcribes or plays."""
        from voicepack_backend.reference_audio import validate_reference_audio
        from voicepack_backend.tool_paths import get_tool_paths
        from voicepack_service.tools_job import JobRunner
        store = self._card_store(payload)
        source = str(payload.get("source_audio") or "")
        if not source:
            raise ProjectOpsError("bad_params", {"field": "source_audio"})
        request_id = str(payload.get("request_id") or "")
        if not request_id:
            raise ProjectOpsError("bad_params", {"field": "request_id"})
        ffmpeg, version = get_tool_paths().export_ffmpeg, self.train._active_version()
        scope = {"project_id": store.project_id, "speaker_id": store.speaker_id,
                 "project_path": str(store.project), "request_id": request_id}
        runner = getattr(self, "_cards_inspection", None)
        if runner is None:
            runner = self._cards_inspection = JobRunner(self._emit, "flow.cards.inspect")
        def inspect(_progress, cancelled):
            try:
                checked = validate_reference_audio(source, ffmpeg_path=ffmpeg,
                                                   gsv_version=version, cancelled=cancelled)
            except (OSError, ValueError) as exc:
                raise self._card_error(exc)
            return {**scope, "source_audio": source, "duration_seconds": checked["duration_seconds"]}
        return runner.start("inspect:" + request_id, inspect)

    def cards_inspect_cancel(self) -> dict:
        runner = getattr(self, "_cards_inspection", None)
        return runner.cancel() if runner is not None else {"cancelled": False}

    def _cards_summary(self) -> dict:
        # 卡片不可读时不能让 04 页整块选项失败：给出稳定码，页面显示「未读取」。
        try:
            document = self._cards_flat()
        except ProjectOpsError as exc:
            return {"count": 0, "revision": 0, "code": exc.code}
        return {"count": document["count"], "revision": document["revision"], "code": ""}

    def _write_guard(self):
        """与 Widgets 同规则：生成任务运行中不改卡片（卡片副本是生成的输入）。"""
        session = self._session()
        records = self.train.task_manager.records(session["path"])
        return not any(self._is_active(record) and str(getattr(record.request.kind, "value", record.request.kind)) == "inference"
                       for record in records)

    def cards_save(self, payload: dict) -> dict:
        store = self._card_store(payload)
        source = str(payload.get("source_audio") or "")
        card_id = str(payload.get("card_id") or "")
        if not source and card_id:
            # 编辑已有卡片：只改名称/文本/语种时复用卡片的受管副本，
            # 不要求 UI 回传项目内路径（也不暴露绝对路径）。
            try:
                source = str(store.resolve_audio(store.get(card_id)))
            except (ReferenceCardError, ProjectBusyError, OSError, ValueError) as exc:
                raise self._card_error(exc)
        if not source:
            raise ProjectOpsError("bad_params", {"field": "source_audio"})
        try:
            expected_revision = int(payload.get("expected_revision", 0))
        except (TypeError, ValueError):
            raise ProjectOpsError("bad_params", {"field": "expected_revision"})
        try:
            saved = store.save_card(name=str(payload.get("name") or ""),
                            prompt_text=str(payload.get("prompt_text") or ""),
                            prompt_lang=str(payload.get("prompt_lang") or ""),
                            source_audio=source,
                            expected_revision=expected_revision,
                            card_id=card_id,
                            expected_card_revision=payload.get("expected_card_revision"),
                            gsv_version=self.train._active_version(),
                            write_guard=self._write_guard)
        except ReferenceCardConflict as exc:
            raise ProjectOpsError("cards_conflict", {"detail": str(exc)})
        except (ReferenceCardError, ProjectBusyError, OSError, ValueError) as exc:
            raise self._card_error(exc)
        result = self._cards_flat()
        result["saved_card_id"] = str(saved.get("saved_card_id") or "")
        return result

    def cards_remove(self, payload: dict) -> dict:
        store = self._card_store(payload)
        card_id = str(payload.get("card_id") or "")
        if not card_id:
            raise ProjectOpsError("bad_params", {"field": "card_id"})
        try:
            expected_revision = int(payload.get("expected_revision", 0))
        except (TypeError, ValueError):
            raise ProjectOpsError("bad_params", {"field": "expected_revision"})
        try:
            store.remove_card(card_id, expected_revision=expected_revision,
                              write_guard=self._write_guard)
        except ReferenceCardConflict as exc:
            raise ProjectOpsError("cards_conflict", {"detail": str(exc)})
        except (ReferenceCardError, ProjectBusyError, OSError, ValueError) as exc:
            raise self._card_error(exc)
        return self._cards_flat()

    # ------------------------------------------------- 04 合成参数（项目草稿）
    def _synthesis_store(self):
        """当前说话人/版本的合成草稿（与 Widgets 共用 audio_workspace*.json）。"""
        session = self._session()
        version = self.train._active_version()
        language = str(session["config"].get("language") or "zh")
        if version in V5_VERSIONS:
            store = V5AudioDraftStore(session["path"], session["document"]["project_id"],
                                      session["speaker_id"])
            return store, version, _V5_LANGUAGES.get(language, language), True
        store = AudioDraftStore(session["path"], session["document"]["project_id"],
                                session["speaker_id"])
        return store, version, language, False

    def synthesis_get(self) -> dict:
        store, version, language, v5 = self._synthesis_store()
        try:
            data, revision = store.load(language)
        except AudioDraftError as exc:
            raise ProjectOpsError("draft_invalid", {"detail": str(exc)})
        settings = data["profiles"][version] if v5 else data
        reference = {key: str(settings.get(key) or "")
                     for key in ("ref_audio_path", "prompt_text", "prompt_lang")}
        selection = settings.get("reference_card_selection") or {}
        if selection:
            reference.update(selection)
        elif settings.get("reference_annotation_item_id"):
            reference["annotation_item_id"] = settings["reference_annotation_item_id"]
        step_choices = []
        if version in ("v3", "v4", *V5_VERSIONS):
            try:
                bundle = resolve_bundle(version)
                if (bundle.runtime_python.is_file()
                        and (bundle.source_root / "GPT_SoVITS/TTS_infer_pack/TTS.py").is_file()):
                    step_choices = [4, 8, 16, 32]
            except (OSError, ValueError):
                pass
        target = settings.get("text_lang") or language
        return {
            "version": version,
            "reference": reference,
            "sample_step_choices": step_choices,
            "revision": int(revision),
            "settings": {**{key: copy.deepcopy(settings[key]) for key in SYNTHESIS_EDITABLE
                            if key in settings}, "text_lang": _LANGUAGE_CODES.get(target, target)},
            "defaults": {key: copy.deepcopy(SYNTHESIS_DEFAULTS[key])
                         for key in SYNTHESIS_EDITABLE if key in SYNTHESIS_DEFAULTS},
            "ref_text_free": version == "v2ProPlus",
        }

    def synthesis_save(self, payload: dict) -> dict:
        store, version, language, v5 = self._synthesis_store()
        try:
            expected = int(payload.get("expected_revision", 0))
        except (TypeError, ValueError):
            raise ProjectOpsError("bad_params", {"field": "expected_revision"})
        incoming = payload.get("settings")
        if not isinstance(incoming, dict):
            raise ProjectOpsError("bad_params", {"field": "settings"})
        try:
            data, revision = store.load(language)
            if int(revision) != expected:
                raise ProjectOpsError("draft_conflict", {"detail": "expected_revision"})
            base = data["profiles"][version] if v5 else data
            settings = copy.deepcopy(base)
            for key in SYNTHESIS_EDITABLE:
                if key in incoming:
                    settings[key] = copy.deepcopy(incoming[key])
            if ("text_lang" in incoming and incoming["text_lang"] != base.get("text_lang")
                    and incoming["text_lang"] not in ("all_zh", "all_ja", "en")):
                raise ProjectOpsError("bad_params", {"field": "text_lang"})
            if "reference" in payload:
                settings.update(self._synthesis_reference_fields(payload["reference"]))
            validate_synthesis_settings(settings)
            if (type(settings.get("sample_steps")) is not int
                    or settings["sample_steps"] not in (4, 8, 16, 32)):
                raise ProjectOpsError("draft_invalid", {"detail": "sample_steps"})
            if (type(settings.get("seed")) is not int
                    or not -1 <= settings["seed"] <= 4294967295):
                raise ProjectOpsError("draft_invalid", {"detail": "seed"})
            if v5 and (type(settings.get("cfg_rate")) not in (int, float)
                       or not 0 <= settings["cfg_rate"] <= 10):
                raise ProjectOpsError("draft_invalid", {"detail": "cfg_rate"})
            if v5:
                data["profiles"][version] = settings
                data["selected_version"] = version
                store.save(data, expected)
            else:
                store.save(settings, expected)
        except ProjectOpsError:
            raise
        except AudioDraftError as exc:
            raise ProjectOpsError("draft_invalid", {"detail": str(exc)})
        except (OSError, ValueError) as exc:
            raise ProjectOpsError("draft_invalid", {"detail": str(exc)})
        return self.synthesis_get()

    def _annotation_reference(self, item_id):
        store = self._store()
        revision = store.current_revision()
        rows = store.read_revision(revision)["rows"] if revision else []
        row = next((row for row in rows if row.get("item_id") == item_id), None)
        if row is None or not row.get("reviewed") or not str(row.get("text") or "").strip():
            raise ProjectOpsError("bad_params", {"field": "annotation_item_id"})
        language = str(row.get("language") or "")
        return {"ref_audio_path": str(row["path"]), "prompt_text": str(row["text"]),
                "prompt_lang": _LANGUAGE_CODES.get(language, language)}

    def _synthesis_reference_fields(self, reference):
        if not isinstance(reference, dict):
            raise ProjectOpsError("bad_params", {"field": "reference"})
        card_id = str(reference.get("card_id") or "")
        if card_id:
            store = self._card_store()
            card = reference.get("reference_card_snapshot")
            if card is None:
                card = store.get(card_id)
            if not isinstance(card, dict) or card.get("id") != card_id:
                raise ProjectOpsError("bad_params", {"field": "reference_card_snapshot"})
            # Saving a selection only validates its metadata/path. Generation
            # still verifies the immutable audio bytes through _infer_request.
            path = store.resolve_audio(card, verify_hash=False)
            return {"ref_audio_path": str(path), "prompt_text": card["prompt_text"],
                    "prompt_lang": card["prompt_lang"], "reference_annotation_item_id": "",
                    "reference_card_selection": {"card_id": card_id,
                                                  "card_revision": card["card_revision"]}}
        item_id = str(reference.get("annotation_item_id") or "")
        if item_id:
            return {**self._annotation_reference(item_id), "reference_card_selection": {},
                    "reference_annotation_item_id": item_id}
        return {"ref_audio_path": "", "prompt_text": "", "prompt_lang": "",
                "reference_card_selection": {}, "reference_annotation_item_id": ""}

    # ------------------------------------------------------ 04 CPUFast 后端可用性

    def _cpufast_state(self, version: str, device: str) -> dict:
        """CPUFast 只在「CPU 设备 + v2ProPlus + 包真能解析」三条同时成立时可选。

        与 Widgets 同判据；不满足时给稳定码，页面据此置灰，不静默换后端。
        """
        if version not in CPUFAST_VERSIONS:
            return {"selectable": False, "code": "cpufast_version", "bundle": ""}
        if device != "cpu":
            return {"selectable": False, "code": "cpufast_needs_cpu", "bundle": ""}
        try:
            bundle = resolve_bundle(version, None, CPUFAST_BUNDLE)
        except (OSError, ValueError):
            return {"selectable": False, "code": "cpufast_unavailable", "bundle": ""}
        return {"selectable": True, "code": "", "bundle": str(bundle.bundle_id)}

    # ------------------------------------------------- 01 ASR 设置（逐说话人草稿）
    def asr_models_get(self) -> dict:
        from voicepack_backend.asr_models import AsrModelStore
        from voicepack_backend.asr_session import session_state
        return {"models": AsrModelStore().catalog(session=session_state())["catalog"]}

    def asr_models_save(self, payload: dict) -> dict:
        raise ProjectOpsError("local_gsv_required", {})

    def _asr_draft(self, *, dataset: bool, overrides=None):
        saved = self.train._speaker_row()
        language = self._session()["config"].get("language") or "zh"
        return self._asr_draft_for_speaker(saved, language, dataset=dataset, overrides=overrides)

    @staticmethod
    def _asr_draft_for_speaker(saved, language, *, dataset: bool, overrides=None):
        from voicepack_backend.training_drafts import default_asr
        from voicepack_backend.asr_models import AsrModelStore

        if overrides is not None and not isinstance(overrides, dict):
            raise ProjectOpsError("bad_params", {"field": "settings"})
        read_only = overrides is None
        overrides = overrides or {}
        prior_defaults = default_asr(language)
        draft = (saved.get("asr") or {}) if dataset else {}
        if draft == prior_defaults:
            draft = {}
        store = AsrModelStore()
        preferred = overrides.get("model_id", draft.get("model_id"))
        state = None
        try:
            state = store.state()
            choice = store.selected(state, model_id=preferred)
        except (ValueError, OSError) as exc:
            # An unregistered ID must not prevent reading the speaker's draft.
            # Save and start always pass overrides (including an empty dict).
            missing = preferred or (state or {}).get("selected_model_id")
            if not (dataset and read_only and state is not None and isinstance(missing, str) and missing):
                raise ProjectOpsError("bad_params", {"field": "model_id", "detail": str(exc)}) from exc
            choice = {"model_id": missing, "engine": "", "model_size": ""}
        defaults = {**prior_defaults, **choice, "language": "zh" if dataset else prior_defaults["language"],
                    "device": "auto", "compute_type": "auto"}
        if choice["engine"] == "funasr":
            defaults["language"] = "zh"
        settings = {**defaults, **draft, **choice}
        for name in ("language", "device", "compute_type", "gpu_index"):
            if overrides.get(name) is not None:
                settings[name] = overrides[name]
        if choice["engine"] == "funasr":
            if "language" not in overrides:
                settings["language"] = "zh"
            if "compute_type" not in overrides and settings["compute_type"] not in ("float32", "auto"):
                settings["compute_type"] = "auto"
        if choice["engine"] == "qwen_asr" and "compute_type" not in overrides and settings["compute_type"] == "int8":
            settings["compute_type"] = "auto"
        settings["model_override"] = choice["model_id"] if preferred else ""
        return settings, defaults

    def asr_settings_get(self, *, dataset: bool = True) -> dict:
        from voicepack_backend.asr_runtime_component import component_receipt
        from voicepack_backend.local_gsv import LocalGsvStore

        settings, defaults = self._asr_draft(dataset=dataset)
        local_gsv = bool(LocalGsvStore().snapshot()["families"]["legacy"]["active"])
        options = self.asr_models_get()["models"]
        component_installed = any(row["source"] == "component" for row in options) or component_receipt() is not None
        runtime_detail = "" if local_gsv or component_installed else (
            "尚未启用本地 GPT-SoVITS，也未安装独立 ASR 组件。")
        keys = ("engine", "model_id", "model_size", "language", "compute_type", "device", "gpu_index")
        precisions = ["float16", "float32"] if dataset else ["float32", "float16", "int8"]
        if settings["engine"] == "funasr":
            precisions = ["float32"]
        elif settings["engine"] == "qwen_asr":
            precisions = ["float32", "float16"]
        return {
            "revision": int(settings.get("settings_revision") or 0),
            "effective_model_id": settings["model_id"],
            "settings": {**{key: settings.get(key) for key in keys}, "model_id": settings["model_override"]},
            "defaults": {key: copy.deepcopy(defaults[key]) for key in keys},
            "options": {
                "engines": ["faster_whisper", "funasr", "qwen_asr"],
                "sizes": ["large-v3"],
                "models": options,
                "local_gsv_configured": local_gsv,
                "runtime_installed": component_installed,
                "runtime_detail": runtime_detail,
                "languages": ["auto", "zh", "en", "ja", "ko", "yue"],
                "funasr_languages": ["zh"],
                "compute_types": precisions,
                "devices": ["auto", "cuda", "cpu"],
            },
        }

    @staticmethod
    def _validate_asr_settings(settings):
        if settings["device"] not in ("auto", "cuda", "cpu"):
            raise ProjectOpsError("bad_params", {"field": "device"})
        if settings["compute_type"] not in ("auto", "float32", "float16", "int8"):
            raise ProjectOpsError("bad_params", {"field": "compute_type"})
        if settings["language"] not in ("auto", "zh", "en", "ja", "ko", "yue") or (
                settings["engine"] == "funasr" and settings["language"] != "zh"):
            raise ProjectOpsError("bad_params", {"field": "language"})
        index = settings["gpu_index"]
        if isinstance(index, str) and index.isascii() and index.isdigit():
            index = int(index)
        if type(index) is not int or index < 0:
            raise ProjectOpsError("bad_params", {"field": "gpu_index"})
        settings["gpu_index"] = index

    def asr_settings_save(self, payload: dict) -> dict:
        from voicepack_backend.training_drafts import DraftConflict, DraftError

        session = self._session()
        saved = self.train._speaker_row()
        try:
            expected = int(payload.get("expected_revision", 0))
        except (TypeError, ValueError):
            raise ProjectOpsError("bad_params", {"field": "expected_revision"})
        current = saved.get("asr") if isinstance(saved.get("asr"), dict) else {}
        if int(current.get("settings_revision") or 0) != expected:
            raise ProjectOpsError("draft_conflict", {"detail": "expected_revision"})

        incoming = payload.get("settings")
        if not isinstance(incoming, dict):
            raise ProjectOpsError("bad_params", {"field": "settings"})
        settings, _ = self._asr_draft(dataset=True, overrides=incoming)
        self._validate_asr_settings(settings)
        settings["settings_revision"] = expected + 1

        try:
            # 两个计数器互不相干：settings_revision 管 ASR 设置本身，
            # patch_speaker 的 CAS 比的是说话人输入档（input_revision）。
            session["store"].patch_speaker(
                session["speaker_id"], {"asr": {**current, **{k: settings[k] for k in
                    ("language", "compute_type", "device", "gpu_index", "settings_revision")},
                    "model_id": incoming.get("model_id", current.get("model_id", ""))}},
                expected_input_revision=int(saved.get("input_revision") or 0))
            session["document"] = session["store"].load()
        except DraftConflict as exc:
            raise ProjectOpsError("draft_conflict", {"detail": str(exc)})
        except DraftError as exc:
            raise ProjectOpsError("draft_invalid", {"detail": str(exc)})
        return self.asr_settings_get()

    # ---------------------------------------------------------------- 01 ASR 启动

    def asr_start(self, payload: dict) -> dict:
        if self._asr_job is not None:
            raise ProjectOpsError("asr_busy", {})
        session = self._session()
        saved = self.train._speaker_row()
        audio_dir = Path(str(saved.get("audio_dir") or ""))
        if not str(saved.get("audio_dir") or "") or not audio_dir.is_dir():
            raise ProjectOpsError("bad_params", {"field": "audio_dir"})
        if any(self._is_active(record) for record in self._records("asr")):
            raise ProjectOpsError("asr_busy", {})

        values, _ = self._asr_draft(dataset=True, overrides=payload)
        self._validate_asr_settings(values)
        parameters = {
            "purpose": "dataset_annotation",
            "engine": str(values["engine"]),
            "model_size": str(values["model_size"]),
            "language": str(values["language"]),
            "compute_type": str(values["compute_type"]),
            "device": str(values["device"]),
            "gpu_index": int(values["gpu_index"]),
            "model_id": values["model_id"],
            "input_revision": int(saved.get("input_revision") or 0),
            "annotation_revision": str(saved.get("annotation_revision") or ""),
            "source_list_path": str(saved.get("list_path") or ""),
        }
        request = TaskRequest(
            kind=TaskKind.ASR,
            project_id=session["document"]["project_id"],
            project_path=session["path"],
            speaker_id=session["speaker_id"],
            gsv_version=self.train._active_version(),
            inputs={"audio_dir": str(audio_dir)},
            parameters=parameters,
        )
        cancelled = threading.Event()
        self._asr_job = {"cancelled": cancelled,
                         "owner": {"project_id": request.project_id, "speaker_id": request.speaker_id}}
        QThreadPool.globalInstance().start(_AsrInventory(request, self._local_asr_binding,
                                                        self._asr_signals, cancelled))
        return {"state": "started"}

    @staticmethod
    def _is_active(record) -> bool:
        return str(getattr(record.status, "value", record.status)) in {
            "queued", "preflighting", "running", "cancelling"}

    def _owns_asr_inventory(self, session: dict) -> bool:
        return self._asr_job is not None and self._asr_job["owner"] == {
            "project_id": session["document"]["project_id"], "speaker_id": session["speaker_id"]}

    def asr_cancel(self) -> dict:
        job = self._asr_job
        if job is not None and self._owns_asr_inventory(self._session()):
            job["cancelled"].set()
            self._asr_job = None
            return {"cancelled": True}
        # 清单阶段一提交任务就把自己清空了（_on_asr_inventory 末尾），所以 ASR 真在
        # 跑的那段时间里只读本地标志恒回 cancelled:false——那正是用户点取消的时刻。
        record = self._latest_asr()
        if record is not None and self._is_active(record):
            return {"cancelled": bool(self.train.task_manager.cancel(str(record.task_id)))}
        return {"cancelled": False}

    def _on_asr_progress(self, cancelled, done: int, total: int) -> None:
        if self._asr_job is None or self._asr_job["cancelled"] is not cancelled:
            return
        self._emit("flow.asr.progress", {**self._asr_job["owner"], "processed": int(done), "total": int(total)})

    def _on_asr_failed(self, cancelled, code: str, detail: str) -> None:
        if self._asr_job is None or self._asr_job["cancelled"] is not cancelled:
            return
        owner = self._asr_job["owner"]
        self._asr_job = None
        self._emit("flow.asr.failed", {**owner, "code": code, "detail": detail})

    def _on_asr_inventory(self, cancelled, request, inventory) -> None:
        job = self._asr_job
        if job is None or job["cancelled"] is not cancelled or cancelled.is_set():
            return
        self._asr_job = None
        try:
            task_id = self.train.task_manager.submit(request, inventory=inventory)
        except (OSError, ValueError, RuntimeError, ProjectOpsError) as exc:
            self._emit("flow.asr.failed", {**job["owner"], "code": "submit_rejected", "detail": str(exc)})
            return
        self._emit("flow.asr.done", {**job["owner"], "task_id": str(task_id)})
        self._emit("task.changed", {**job["owner"], "task_id": str(task_id)})

    # ------------------------------------------------------------ 02 数据集

    def dataset_inspect(self) -> dict:
        from voicepack_backend.storage import iter_dataset_dirs
        from voicepack_backend.project_paths import speaker_path

        session = self._session()
        version = self.train._active_version()
        root = speaker_path(session["path"], session["speaker_id"], "formatted") / version
        saved = self.train._speaker_row()
        # Compatibility field: an existing list can bypass optional ASR;
        # actual input validity remains the submitted task's responsibility.
        annotation_ready = bool(str(saved.get("list_path") or "").strip())

        dataset_id, manifest = "", {}
        candidates = []
        if root.is_dir():
            for directory in iter_dataset_dirs(root):
                entry = directory / "manifest.json"
                try:
                    candidates.append((entry.stat().st_mtime, entry))
                except OSError:
                    continue
            candidates.sort(reverse=True)
        if candidates:
            manifest_path = candidates[0][1]
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                manifest = {}
            if not isinstance(manifest, dict):
                manifest = {}
            dataset_id = manifest.get("dataset_id") or ""

        stages = {}
        artifacts = {}
        for name in ("1a", "1b", "1c"):
            record = (manifest.get("stages") or {}).get(name) or {}
            files = [str(path) for path in record.get("artifacts") or []]
            stages[name] = {
                "validated": bool(record.get("validated")),
                "task_id": str(record.get("task_id") or ""),
                "completed_at": str(record.get("completed_at") or ""),
                "count": len(files),
            }
            for path in files:
                file_path = Path(path)
                key = _artifact_group(file_path)
                entry = artifacts.setdefault(key, {"name": key, "count": 0, "size_bytes": 0})
                entry["count"] += 1
                try:
                    entry["size_bytes"] += file_path.stat().st_size
                except OSError:
                    pass

        ready = bool(dataset_id) and annotation_ready and all(
            stage["validated"] for stage in stages.values())

        records = self._dataset_records()
        latest = records[0] if records else None
        log_path = Path(getattr(latest, "log_path", "") or "") if latest else None
        log_tail = _tail_lines(log_path, DATASET_LOG_TAIL) if log_path else []
        task = {}
        if latest is not None:
            task = {
                "task_id": str(latest.task_id),
                "kind": str(getattr(latest.request.kind, "value", latest.request.kind)),
                "status": str(getattr(latest.status, "value", latest.status)),
                "progress": float(latest.progress or 0.0),
                "updated_at": str(latest.updated_at or ""),
                "error_present": bool(latest.error),
            }
        return {
            "version": version,
            "formatted_root": str(root),
            "dataset_id": dataset_id,
            "dataset_path": str(manifest_path.parent) if dataset_id else "",
            "stages": stages,
            "artifacts": [artifacts[key] for key in sorted(artifacts)],
            "counts": (manifest.get("stats") or {}) if isinstance(manifest.get("stats"), dict) else {},
            "annotation_ready": annotation_ready,
            "ready": ready,
            "task": task,
            "log": {
                "task_id": str(latest.task_id) if latest else "",
                "path": str(latest.log_path) if latest else "",
                "lines": log_tail,
            },
            "checks": {},
            "checking": False,
            "project": self._project_block(session),
            "data": {
                "audio_dir": str(saved.get("audio_dir") or ""),
                "list_path": str(saved.get("list_path") or ""),
            },
        }

    def _dataset_records(self) -> list:
        session = self._session()
        records = self.train.task_manager.records(session["path"], session["speaker_id"])
        wanted = {"dataset_1a", "dataset_1b", "dataset_1c", "dataset_all"}
        return [record for record in records
                if str(getattr(record.request.kind, "value", record.request.kind)) in wanted]

    # -------------------------------------------------------------- 04 推理

    def infer_history(self) -> dict:
        records = self._records("inference")[:INFERENCE_HISTORY_LIMIT]
        items = []
        for record in records:
            status = str(getattr(record.status, "value", record.status))
            paths = record.outputs if status in ("succeeded", "partial") else ()
            if paths and record.result_data.get("checkpoint_protocol") == 1:
                # Only play outputs verified by this task, never arbitrary paths
                # from an intermediate worker event or the reference card.
                paths = [row["audio_path"] for row in record.result_data["items"]
                         if row.get("status") == "succeeded" and row.get("validated") is True]
            outputs = []
            for path in paths or ():
                try:
                    file_path = Path(path)
                    outputs.append({
                        "path": str(file_path),
                        "duration_ms": self._audio_metadata(file_path)[0]
                        if file_path.suffix.lower() == ".wav" else 0,
                    })
                except (TypeError, ValueError):
                    continue
            items.append({
                "task_id": str(record.task_id),
                "status": status,
                "error": str(record.error or ""),
                "stage": str(getattr(record, "stage", "") or ""),
                "progress": float(record.progress or 0.0),
                "updated_at": str(record.updated_at or ""),
                "gsv_version": str(getattr(record.request, "gsv_version", "") or ""),
                "model_selection": copy.deepcopy(record.request.parameters.get("model_selection", {})),
                "outputs": outputs,
                "error_present": bool(record.error),
            })
        return {"items": items, "count": len(items)}

    def infer_options(self) -> dict:
        from voicepack_backend.devices import selection_key

        session = self._session()
        version = self.train._active_version()
        pairs = self._usable_pairs(version)
        model_selection, selected_pair = self._model_selection(version, pairs)
        if model_selection.get("source") == "external":
            pairs = [selected_pair] if selected_pair else []
        device, device_selection = self._inference_device()
        return {
            "version": version,
            "models": [{"model_id": str(row.get("pair_id") or ""),
                        "model_source": str(row.get("model_source") or ""),
                        "dataset_id": str(row.get("dataset_id") or ""),
                        "created_at": str(row.get("created_at") or "")} for row in pairs],
            "ready": bool(selected_pair),
            "model_selection": model_selection,
            "selected_models": {role: next(
                (copy.deepcopy(row) for row in model_selection[role]
                 if row["path"] == selected_pair[role + "_export"]),
                {"path": selected_pair[role + "_export"],
                 "model_source": selected_pair.get("model_source", ""), "epoch": None})
                for role in ("gpt", "sovits")} if selected_pair else {},
            "device": device,
            "device_selection": device_selection,
            "device_key": selection_key(device_selection),
            "backend_bundle_id": ((selected_pair or {}).get("backend_bundle_id")
                                  or (V5_BUNDLE if version in V5_VERSIONS else LEGACY_BUNDLE)),
            "cpufast": self._cpufast_state(version, device),
            "cards": self._cards_summary(),
            "synthesis": copy.deepcopy(SYNTHESIS_DEFAULTS),
            "project": self._project_block(session),
            "production": self.train._production_status(external=model_selection.get("external")),
        }

    def models_external_get(self) -> dict:
        session = self._session()
        version = self.train._active_version()
        try:
            settings, revision = self.train._model_draft().load()
            state = self.train._external_model_configuration(version, settings=settings)
        except (OSError, ValueError) as exc:
            raise ProjectOpsError("draft_invalid", {"detail": str(exc)}) from exc
        from voicepack_backend.inference import trained_model_inventory

        inventory = trained_model_inventory(session["path"], session["document"]["project_id"],
                                            session["speaker_id"], version)
        saved = settings.get("model_selection", {}).get(version, {})
        correction_from = ""
        # An old release could store this speaker's v4 LoRA under v2PP.
        # Offer that pair as an unsaved draft only when the target is free.
        if not state["configured"] and not saved and version in ("v2ProPlus", "v4"):
            prior_version = "v2ProPlus" if version == "v4" else "v4"
            prior = self.train._external_model_configuration(prior_version, settings=settings)
            if prior.get("mismatch") and prior.get("detected_version") == version:
                correction_from = prior_version
                state.update(gpt_path=prior["gpt_path"], sovits_path=prior["sovits_path"])
        candidates = {}
        initial = {}
        for role, rows in inventory.items():
            ordered = sorted(rows, key=lambda row: (row["created_at"], bool(row["_export"]["record"].get("final")),
                                                   row["epoch"] or 0), reverse=True)
            candidates[role] = [{k: v for k, v in row.items() if k != "_export"} for row in ordered]
            if state["configured"] or correction_from:
                selected = next((row for row in ordered if row["path"] == state[role + "_path"]), None)
            elif role in saved:
                selected = next((row for row in ordered if row["id"] == saved[role].get("id")), None)
            else:
                selected = next((row for row in ordered if row["_export"]["record"].get("final")), None)
                selected = selected or (ordered[0] if ordered else None)
            initial[role] = selected["id"] if selected else ""
        from voicepack_backend.local_gsv import LocalGsvStore
        from voicepack_backend.native_gsv_catalog import weight_candidates
        local = LocalGsvStore().snapshot()["families"]["native"].get("active")
        for role, rows in weight_candidates(local, version).items():
            known = {row["path"] for row in candidates[role]}
            candidates[role].extend(row for row in rows if row["path"] not in known)
        return {**self._external_model_view(state), "version": version,
                "selection_recorded": bool(state["configured"] or saved),
                "binding_revision": revision, "correction_from": correction_from,
                "trained_candidates": candidates, "trained_initial": initial,
                "speaker_id": session["speaker_id"], "project": {
                    **self._project_block(session), "project_id": session["document"]["project_id"],
                    "path": str(session["path"]),
                }}

    @staticmethod
    def _external_model_view(state):
        return {key: state[key] for key in ("configured", "gpt_path", "sovits_path", "error_detail",
                "detected_version", "weight_type", "base_path", "mismatch") if key in state}

    def _external_model_context(self, payload):
        session = self._session()
        version = self.train._active_version()
        if (not version or payload.get("version") != version
                or payload.get("speaker_id") != session["speaker_id"]
                or payload.get("project_id", session["document"]["project_id"]) != session["document"]["project_id"]
                or Path(str(payload.get("project_path", session["path"]))).resolve() != session["path"]):
            raise ProjectOpsError("session_required", {})
        return session, version

    def models_external_inspect(self, payload, reply=None):
        from voicepack_backend.inference import inspect_external_binding

        _, version = self._external_model_context(payload)
        name = self.train._experiment_name()
        path, base = payload.get("sovits_path"), payload.get("base_path")
        if not isinstance(path, str) or (base is not None and not isinstance(base, str)):
            raise ProjectOpsError("bad_params", {"field": "sovits_path"})
        try:
            settings, _ = self.train._model_draft().load()
        except (OSError, ValueError) as exc:
            raise ProjectOpsError("draft_invalid", {"detail": str(exc)}) from exc
        versions = settings.get("external_models", {})
        stored = versions.get(version) if isinstance(versions, dict) else None
        stored = stored if isinstance(stored, dict) else {}
        saved = stored.get("external_sovits") if stored.get("sovits_path") == path else None

        def inspect():
            result = inspect_external_binding(path, version, speaker_name=name, base_path=base,
                                              saved=saved if isinstance(saved, dict) else None, for_save=True)
            result.pop("external_sovits")
            return result
        if reply is None:
            return inspect()
        # The first base verification may read the whole checkpoint. The
        # callback owns only this request's frozen values and IPC reply.
        QThreadPool.globalInstance().start(lambda: reply(inspect()))

    def models_external_update(self, payload: dict, *, restore=False) -> dict:
        from voicepack_backend.inference import (
            inspect_external_binding, trained_model_inventory, trained_pair_from_exports, validate_external_model_paths,
        )

        session, version = self._external_model_context(payload)
        store = self.train._model_draft()
        try:
            settings, revision = store.load()
            versions = settings.get("external_models", {})
            if not isinstance(versions, dict):
                raise AudioDraftError("Invalid external model configuration")
            if payload.get("binding_revision", revision) != revision:
                raise AudioDraftError("模型配置已在另一窗口更新，请重新打开后保存。")
        except (AudioDraftError, OSError, ValueError) as exc:
            raise ProjectOpsError("draft_invalid", {"detail": str(exc)}) from exc
        correction_from = payload.get("correction_from") or ""
        trained = {}
        if not restore:
            try:
                paths = {role: payload.get(role + "_path") for role in ("gpt", "sovits")}
                ids = {role: payload.get(role + "_model_id") for role in paths if payload.get(role + "_model_id")}
                if ids:
                    inventory = trained_model_inventory(session["path"], session["document"]["project_id"],
                                                        session["speaker_id"], version)
                    for role, model_id in ids.items():
                        row = next((row for row in inventory[role] if row["id"] == model_id), None)
                        if row is None:
                            raise ValueError("所选 %s 项目权重已缺失或不可用" % role)
                        trained[role] = row
                        paths[role] = row["path"]
                if len(trained) == 2:
                    trained_pair_from_exports({role: row["_export"] for role, row in trained.items()},
                                              version, session["speaker_id"])
                    pair = None
                else:
                    pair = validate_external_model_paths(paths["gpt"], paths["sovits"])
                    previous = versions.get(version)
                    previous = previous if isinstance(previous, dict) else {}
                    saved = previous.get("external_sovits") if previous.get("sovits_path") == pair["sovits_path"] else None
                    inspected = inspect_external_binding(pair["sovits_path"], version,
                        speaker_name=self.train._experiment_name(), base_path=payload.get("base_path"),
                        saved=saved if isinstance(saved, dict) else None,
                        identity=pair["file_identities"]["sovits"], for_save=True)
                    if not inspected["ready"]:
                        raise ValueError(inspected["error_detail"])
                    if inspected["external_sovits"]["sovits_identity"] != pair["file_identities"]["sovits"]:
                        raise ValueError("SoVITS 权重在配置期间变更，请重新选择。")
                    pair["external_sovits"] = inspected["external_sovits"]
            except (OSError, ValueError) as exc:
                raise ProjectOpsError("infer_model_selection_invalid", {"detail": str(exc)}) from exc
        try:
            if restore:
                if version in versions:
                    del versions[version]
                    store.save(settings, revision)
            elif len(trained) == 2:
                root = Path(session["path"]).resolve()
                selected = {}
                for role, row in trained.items():
                    selected[role] = {key: copy.deepcopy(value) for key, value in row.items() if key != "_export"}
                    selected[role]["path"] = Path(row["path"]).relative_to(root).as_posix()
                versions.pop(version, None)
                settings.setdefault("model_selection", {})[version] = selected
                store.save(settings, revision)
            else:
                if correction_from:
                    if (correction_from == version or correction_from not in ("v2ProPlus", "v4")
                            or version in versions or settings.get("model_selection", {}).get(version)
                            or payload.get("binding_revision") != revision):
                        raise AudioDraftError("目标版本已有模型配置或原配置已变更，请重新打开核对。")
                    old = self.train._external_model_configuration(correction_from, settings=settings)
                    if (old.get("mismatch") and old.get("detected_version") == version
                            and old["gpt_path"] == pair["gpt_path"] and old["sovits_path"] == pair["sovits_path"]):
                        del versions[correction_from]
                settings.setdefault("external_models", {})[version] = pair
                store.save(settings, revision)
        except (AudioDraftError, OSError, ValueError) as exc:
            raise ProjectOpsError("draft_invalid", {"detail": str(exc)}) from exc
        options = self.infer_options()
        self._emit("flow.models.external.changed", {"production": options["production"]})
        return options

    def models_select(self, payload: dict) -> dict:
        from voicepack_backend.inference import trained_model_inventory

        session = self._session()
        version = self.train._active_version()
        role = payload.get("role")
        model_id = payload.get("model_id")
        if role not in ("gpt", "sovits") or not isinstance(model_id, str) or not model_id:
            raise ProjectOpsError("bad_params", {"field": "model_selection"})
        if model_id == "external-" + role:
            options = self.infer_options()
            if options["model_selection"].get("source") == "external":
                return options
            raise ProjectOpsError("infer_model_selection_invalid", {"role": role, "model_id": model_id})
        inventory = trained_model_inventory(session["path"], session["document"]["project_id"],
                                            session["speaker_id"], version)
        candidate = next((row for row in inventory[role] if row["id"] == model_id), None)
        if candidate is None:
            raise ProjectOpsError("infer_model_selection_invalid", {"role": role, "model_id": model_id})
        store = AudioDraftStore(session["path"], session["document"]["project_id"], session["speaker_id"])
        try:
            settings, revision = store.load()
            models = settings.setdefault("model_selection", {}).setdefault(version, {})
            models[role] = {key: copy.deepcopy(value) for key, value in candidate.items() if key != "_export"}
            models[role]["path"] = Path(candidate["path"]).relative_to(Path(session["path"]).resolve()).as_posix()
            external = settings.get("external_models", {}).get(version)
            if isinstance(external, dict) and "follow_source" in external:
                del settings["external_models"][version]
            store.save(settings, revision)
        except (AudioDraftError, OSError, ValueError) as exc:
            raise ProjectOpsError("draft_invalid", {"detail": str(exc)})
        return self.infer_options()

    def _model_selection(self, version: str, pairs: list):
        from voicepack_backend.inference import trained_model_inventory, trained_pair_from_exports

        session = self._session()
        snapshot = {"version": version, "selected_gpt": "", "selected_sovits": "",
                    "explicit": False, "error_code": "", "error_detail": "", "gpt": [], "sovits": []}
        try:
            settings, _revision = self.train._model_draft().load()
            external = self.train._external_model_configuration(version, settings=settings, resolve_follow=True)
            snapshot["external"] = self._external_model_view(external)
            if external["configured"]:
                snapshot.update(source="external", explicit=True)
                for role in ("gpt", "sovits"):
                    path = external[role + "_path"]
                    if not path:
                        continue
                    model_id = "external-" + role
                    snapshot["selected_" + role] = model_id
                    snapshot[role] = [{"id": model_id, "gsv_version": version, "path": path,
                                       "name": Path(path).name, "epoch": None, "task_id": "",
                                       "model_source": "external"}]
                if external["error_detail"]:
                    raise ValueError(external["error_detail"])
                return snapshot, {"model_source": "external", "gpt_export": external["gpt_path"],
                                  "sovits_export": external["sovits_path"],
                                  "external_model_files": external["file_identities"],
                                  "external_sovits": external["external_sovits"]}
            inventory = trained_model_inventory(session["path"], session["document"]["project_id"],
                                                session["speaker_id"], version)
            for role, candidates in inventory.items():
                snapshot[role] = [{key: copy.deepcopy(value) for key, value in row.items() if key != "_export"}
                                  for row in candidates]
            selected = settings.get("model_selection", {}).get(version, {})
            snapshot["explicit"] = bool(selected)
            default = pairs[0] if pairs else None
            chosen = {}
            for role in ("gpt", "sovits"):
                if role in selected:
                    model_id = selected[role]["id"]
                    snapshot["selected_" + role] = model_id
                    chosen[role] = next((row for row in inventory[role] if row["id"] == model_id), None)
                    if chosen[role] is None:
                        raise ValueError("Selected %s inference weight is missing or no longer valid: %s"
                                         % (role, selected[role]["path"]))
                elif default:
                    chosen[role] = next((row for row in inventory[role]
                                         if row["path"] == default[role + "_export"]), None)
                    snapshot["selected_" + role] = chosen[role]["id"] if chosen[role] else ""
            if not selected:
                return snapshot, default
            if any(not chosen.get(role) for role in ("gpt", "sovits")):
                raise ValueError("Choose both a GPT and a SoVITS inference weight")
            pair = trained_pair_from_exports({role: row["_export"] for role, row in chosen.items()},
                                            version, session["speaker_id"])
            return snapshot, pair
        except (AudioDraftError, OSError, ValueError) as exc:
            snapshot.update(error_code="infer_model_selection_invalid", error_detail=str(exc))
            return snapshot, None

    def _usable_pairs(self, version: str) -> list:
        from voicepack_backend.inference import latest_trained_pair, list_pairs

        session = self._session()
        try:
            pairs = list_pairs(session["path"], session["speaker_id"])
            trained = latest_trained_pair(session["path"], session["document"]["project_id"],
                                          session["speaker_id"], version)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return []
        usable = [row for row in pairs
                  if row.get("status") == "usable"
                  and row.get("verified_synthesis") is True
                  and row.get("model_source") != "external"
                  and row.get("project_id") == session["document"]["project_id"]
                  and row.get("speaker_id") == session["speaker_id"]
                  and row.get("gsv_version") == version
                  and row.get("sovits_export") and row.get("gpt_export")]
        usable.sort(key=lambda row: str(row.get("verified_at") or row.get("created_at") or ""), reverse=True)
        if trained:
            # Keep the exact current final paths even if an earlier run produced
            # byte-identical weights. Only publish_pair can register an audition.
            same = next((row for row in usable if row.get("pair_id") == trained["pair_id"]
                         and row["gpt_export"] == trained["gpt_export"]
                         and row["sovits_export"] == trained["sovits_export"]), None)
            return [same or trained] + [row for row in usable if row is not same]
        return usable

    def _inference_device(self):
        try:
            selection = self.train._device_state()["selection"]
        except (ProjectOpsError, OSError, ValueError, KeyError):
            selection = {"mode": "auto"}
        inventory = self.train._device_inventory
        if inventory:
            from voicepack_backend.devices import resolve_device

            try:
                device = resolve_device(selection, inventory)
                if device.get("mode") == "cuda":
                    selection = dict(selection, mode="cuda", device_id=device["device_id"],
                                     cuda_index=device.get("physical_index"),
                                     inventory_fingerprint=inventory.get("fingerprint"))
                    return device["logical_device"], selection
                if device.get("mode") == "cpu" and selection.get("mode") == "cpu":
                    return "cpu", selection
            except (OSError, ValueError, KeyError):
                pass
        if selection.get("mode") == "cpu":
            return "cpu", selection
        index = selection.get("cuda_index")
        return "cuda:%d" % (index if isinstance(index, int) and index >= 0 else 0), selection

    def reference_paths(self):
        """当前说话人草稿里的参考音频（含辅助参考），用于导出的只读保护清单。"""
        try:
            store, version, language, v5 = self._synthesis_store()
            data, _revision = store.load(language)
            draft = data["profiles"][version] if v5 else data
        except (AudioDraftError, OSError, ValueError, KeyError):
            return []
        values = [str(draft.get("ref_audio_path") or "")]
        values.extend(str(value) for value in (draft.get("aux_ref_audio_paths") or []))
        return [value for value in dict.fromkeys(values) if value]

    def land_submit(self, frozen_items, *, postprocess_settings=None, synthesis=None) -> str:
        """Submit one frozen land slot through the common inference builder."""
        return self._slot_submit(frozen_items, "land_context", postprocess_settings=postprocess_settings,
                                 synthesis=synthesis)

    def air_submit(self, frozen_items, language, *, postprocess_settings=None, synthesis=None) -> str:
        """Submit one air slot; target language never rewrites reference language."""
        return self._slot_submit(frozen_items, "air_context", language=language,
                                 postprocess_settings=postprocess_settings, synthesis=synthesis)

    def _slot_submit(self, frozen_items, context_key, *, language=None, postprocess_settings=None, synthesis=None) -> str:
        request = self._slot_request(frozen_items, context_key, language=language,
            postprocess_settings=postprocess_settings, synthesis=synthesis)
        try:
            task_id = self.train.task_manager.submit(request)
        except (OSError, ValueError, RuntimeError) as exc:
            raise ProjectOpsError("submit_rejected", {"detail": str(exc)})
        self._emit("task.changed", {"task_id": str(task_id)})
        return str(task_id)

    def _slot_request(self, frozen_items, context_key, *, language=None, postprocess_settings=None, synthesis=None):
        # This UI has only single-slot generation. Worker inventory support for
        # historical multi-item tasks is unchanged.
        if (not isinstance(frozen_items, list) or len(frozen_items) != 1
                or not isinstance(frozen_items[0], dict)):
            raise ProjectOpsError("bad_params", {"field": "items"})
        if postprocess_settings is not None and not isinstance(postprocess_settings, dict):
            raise ProjectOpsError("bad_params", {"field": "postprocess_settings"})
        if context_key == "air_context":
            from voicepack_backend import air_voicepack as air
            if language not in air.ENABLED_LANGUAGES:
                raise ProjectOpsError("bad_params", {"field": "language"})
        session = self._session()
        if session["config"].get("workflow", "gsv") == "tools":
            raise ProjectOpsError("bad_params", {"field": "workflow"})
        category = "air" if context_key == "air_context" else "land"
        if session["config"].get("category") != category:
            raise ProjectOpsError("bad_params", {"field": "category"})
        if category == "air" and language == "ru":
            raise ProjectOpsError("air_russian_gsv_unsupported", {})
        try:
            store, version, draft_language, v5 = self._synthesis_store()
            data, _revision = store.load(draft_language)
            draft = data["profiles"][version] if v5 else data
        except (AudioDraftError, OSError, ValueError, KeyError) as exc:
            raise ProjectOpsError("draft_invalid", {"detail": str(exc)})
        if synthesis is None:
            incoming = {key: str(draft.get(key) or "")
                        for key in ("ref_audio_path", "prompt_text", "prompt_lang")}
        elif isinstance(synthesis, dict):
            incoming = {key: copy.deepcopy(value) for key, value in synthesis.items()
                        if key in SYNTHESIS_EDITABLE or key in
                        ("card_id", "reference_card_snapshot", "annotation_item_id", "speaker_id", "project_path", "gsv_version")}
            # A card supplies its own bound reference fields in _infer_request.
            if not incoming.get("card_id"):
                if incoming.get("annotation_item_id"):
                    try:
                        incoming.update(self._annotation_reference(incoming["annotation_item_id"]))
                    except ProjectOpsError as exc:
                        if exc.code != "bad_params":
                            raise
                        raise ProjectOpsError(category + "_audio_reference_missing", {}) from exc
                else:
                    # A production selection must belong to this speaker's card or annotation.
                    incoming.pop("ref_audio_path", None)
        else:
            raise ProjectOpsError("bad_params", {"field": "synthesis"})
        # The voice language is selectable. The frozen context still owns the output slot and path.
        target_language = incoming.get("text_lang") or language or draft.get("text_lang") or draft_language
        if category == "air" and target_language == "ru":
            target_language = air.audio_target_language(language)
        incoming.update({"text": str(frozen_items[0].get("text") or ""),
                         "text_lang": _LANGUAGE_CODES.get(target_language, target_language)})
        request = self._infer_request(incoming, slot_reference_error=category + "_audio_reference_missing")
        from dataclasses import replace

        parameters = copy.deepcopy(request.parameters)
        parameters["items"] = copy.deepcopy(frozen_items)
        parameters[context_key] = {"items": copy.deepcopy(frozen_items),
                                   "language": language if language is not None else draft_language}
        return replace(request, parameters=parameters, postprocess_settings=copy.deepcopy(
            postprocess_settings if postprocess_settings is not None else request.postprocess_settings))

    def infer_start(self, payload: dict) -> dict:
        text = str(payload.get("text") or "").strip()
        if not text:
            raise ProjectOpsError("bad_params", {"field": "text"})
        if len(text) > 2000:
            raise ProjectOpsError("bad_params", {"field": "text"})
        request = self._infer_request(payload)
        try:
            task_id = self.train.task_manager.submit(request)
        except (OSError, ValueError, RuntimeError) as exc:
            raise ProjectOpsError("submit_rejected", {"detail": str(exc)})
        self._emit("task.changed", {"task_id": str(task_id)})
        return {"task_id": str(task_id)}

    def _infer_request(self, payload: dict, *, slot_reference_error=None) -> TaskRequest:
        """04 页当前选择 → 完整推理请求。

        生成与预热共用这一份构造：两条路径必须落在同一个会话身份上，否则预热过的
        会话在真生成时又要重载。目标文本不在此校验——预热允许还没填文本。
        """
        session = self._session()
        self.train.require_model_context(payload)
        text = str(payload.get("text") or "").strip()
        if (payload.get("text_lang") or session["config"].get("language")) == "ru":
            raise ProjectOpsError("air_russian_gsv_unsupported", {})
        card_row = None
        card_store = None
        card_id = str(payload.get("card_id") or "")
        applied_card = payload.get("reference_card_snapshot")
        if applied_card is not None:
            if not isinstance(applied_card, dict) or not card_id or applied_card.get("id") != card_id:
                raise ProjectOpsError("bad_params", {"field": "reference_card_snapshot"})
            card_store = self._card_store()
            try:
                # Content is checked once on the worker's managed snapshot.
                reference = card_store.resolve_audio(applied_card, verify_hash=False)
                card_row = copy.deepcopy(applied_card)
            except (ValueError, OSError) as exc:
                raise ProjectOpsError(slot_reference_error or "cards_audio_unavailable",
                                      {"card_id": card_id, "detail": str(exc)})
        elif card_id:
            card_store = self._card_store()
            try:
                card_row = card_store.get(card_id)
            except (ValueError, OSError) as exc:
                raise ProjectOpsError(slot_reference_error or "cards_card_unknown",
                                      {"card_id": card_id, "detail": str(exc)})
            try:
                reference = card_store.resolve_audio(card_row, verify_hash=False)
            except (ValueError, OSError) as exc:
                raise ProjectOpsError(slot_reference_error or "cards_audio_unavailable",
                                      {"card_id": card_id, "detail": str(exc)})
        else:
            reference = Path(str(payload.get("ref_audio_path") or ""))
            if not str(payload.get("ref_audio_path") or "") or not reference.is_file() \
                    or reference.suffix.lower() not in _AUDIO_SUFFIXES:
                raise ProjectOpsError(slot_reference_error or "bad_params", {"field": "ref_audio_path"})
            try:
                reference = reference.resolve()
            except OSError:
                raise ProjectOpsError(slot_reference_error or "bad_params", {"field": "ref_audio_path"})

        prompt_text = str(payload.get("prompt_text") or "").strip()
        prompt_lang = str(payload.get("prompt_lang") or "").strip()
        if card_row:
            # 卡片是「参考音频 + 准确对应文本」的成对预设：缺省用卡片值，显式传入仍可覆盖。
            prompt_text = prompt_text or str(card_row.get("prompt_text") or "").strip()
            prompt_lang = prompt_lang or str(card_row.get("prompt_lang") or "").strip()
        if slot_reference_error and not prompt_text:
            raise ProjectOpsError(slot_reference_error, {})

        version = self.train._active_version()
        pairs = self._usable_pairs(version)
        model_selection, pair = self._model_selection(version, pairs)
        if model_selection["error_code"]:
            raise ProjectOpsError(model_selection["error_code"], {"detail": model_selection["error_detail"]})
        if not pair:
            raise ProjectOpsError("infer_model_missing", {"gsv_version": version})
        ref_text_free = version == "v2ProPlus"
        if not ref_text_free and not prompt_text:
            raise ProjectOpsError("bad_params", {"field": "prompt_text"})

        language = _LANGUAGE_CODES.get(
            str(session["config"].get("language") or "zh"),
            str(session["config"].get("language") or "zh"))
        device, selection = self._inference_device()
        # 以当前说话人草稿为底（与 Widgets 同一权威记录），再叠加本次显式参数。
        # 草稿读失败不挡生成：退回默认值，用户仍可在 04 页重新保存修复。
        settings = copy.deepcopy(SYNTHESIS_DEFAULTS)
        try:
            store, _, draft_language, v5 = self._synthesis_store()
            data, _revision = store.load(draft_language)
            draft = data["profiles"][version] if v5 else data
            settings.update({key: copy.deepcopy(draft[key])
                             for key in SYNTHESIS_EDITABLE if key in draft})
        except (AudioDraftError, OSError, ValueError, KeyError):
            pass
        for key in SYNTHESIS_EDITABLE:
            if payload.get(key) is not None:
                settings[key] = payload[key]
        try:
            validate_synthesis_settings(settings)
        except AudioDraftError as exc:
            raise ProjectOpsError("bad_params", {"field": "synthesis", "detail": str(exc)})
        parameters = settings
        target = settings.get("text_lang") or language
        if not isinstance(target, str):
            raise ProjectOpsError("bad_params", {"field": "text_lang"})
        card_snapshot = {}
        if card_row:
            card_snapshot = card_store.provenance(
                card_row, current_reference=str(reference),
                current_text=prompt_text, current_language=prompt_lang)
        parameters.update({
            "text": text,
            "text_lang": _LANGUAGE_CODES.get(target, target),
            "prompt_text": prompt_text,
            "prompt_lang": prompt_lang or language,
            "sample_steps": int(settings.get("sample_steps", 32)),
            "seed": int(settings.get("seed", 42)),
            "model_source": str(pair.get("model_source") or "finetuned"),
            "model_selection": {"gsv_version": version, **{
                role: next((copy.deepcopy(row) for row in model_selection[role]
                            if row["path"] == pair[role + "_export"]),
                           {"path": pair[role + "_export"], "epoch": None, "task_id": ""})
                for role in ("gpt", "sovits")}},
            "device": device,
            "device_selection": copy.deepcopy(selection),
            "is_half": bool(settings.get("is_half", True)) and device != "cpu",
            "ref_text_free": bool(ref_text_free and not prompt_text),
        })
        if pair.get("model_source") == "external":
            parameters["external_model_files"] = copy.deepcopy(pair["external_model_files"])
            parameters["external_sovits"] = copy.deepcopy(pair["external_sovits"])
        use_cpufast = payload.get("cpufast") is True
        if use_cpufast:
            # CPUFast 只换 backend_bundle_id，不是生成参数；门不成立时报稳定码，
            # 不静默回退到原后端（与 Widgets 的显式开关语义一致）。
            state = self._cpufast_state(version, device)
            if not state["selectable"]:
                raise ProjectOpsError(state["code"] or "cpufast_unavailable",
                                      {"gsv_version": version})
        if version in V5_VERSIONS:
            parameters.setdefault("cfg_rate", 0.0 if version == "v5turbo" else 1.3)
            parameters.setdefault("use_cuda_graph", False)
            parameters.setdefault("use_flash_attention", False)
            if device == "cpu":
                parameters.update(use_cuda_graph=False, use_flash_attention=False)
        parameters.pop("cpufast", None)

        bundle_id = (CPUFAST_BUNDLE if use_cpufast else str(pair.get("backend_bundle_id") or "")
                     or (V5_BUNDLE if version in V5_VERSIONS else LEGACY_BUNDLE))
        try:
            bundle = resolve_bundle(version, bundle_id=bundle_id)
        except (OSError, ValueError) as exc:
            raise ProjectOpsError("local_gsv_required", {"detail": str(exc)}) from exc
        request = TaskRequest(
            kind=TaskKind.INFERENCE,
            project_id=session["document"]["project_id"],
            project_path=session["path"],
            speaker_id=session["speaker_id"],
            gsv_version=version,
            inputs={
                "gsv_root": str(bundle.shared_root),
                "local_gsv_source": bundle.local_source,
                "sovits_export": str(pair.get("sovits_export") or ""),
                "gpt_export": str(pair.get("gpt_export") or ""),
                "sovits_run": str(pair.get("sovits_run") or ""),
                "gpt_run": str(pair.get("gpt_run") or ""),
                "ref_audio_path": str(reference),
                **({"reference_card": card_snapshot} if card_snapshot else {})},
            parameters=parameters,
            dataset_id=str(pair.get("dataset_id") or ""),
            backend_bundle_id=bundle_id,
        )
        return request

    # ------------------------------------------------ 04 常驻推理会话控制面

    def _session_control(self):
        """TaskManager 的会话控制面。注入的替身与一次性诊断后端没有这四个方法，
        此时回 None，让页面显示「不支持」而不是假装预热过。"""
        manager = self.train.task_manager
        if not all(callable(getattr(manager, name, None)) for name in
                   ("session_snapshot", "request_prewarm", "release_inference_session",
                    "set_inference_page_visible")):
            return None
        return manager

    def infer_session(self) -> dict:
        manager = self._session_control()
        if manager is None:
            return {"supported": False, "state": {}, "warming": False,
                    "can_release": False}
        state = dict(manager.session_snapshot() or {})
        status = str(state.get("state") or state.get("status") or "")
        return {"supported": True, "state": state,
                "warming": status in _SESSION_WARMING,
                "can_release": status in _SESSION_RELEASABLE
                and bool(state.get("session_id") or state.get("pid")
                         or status not in {"idle", "queued", "waiting"})}

    def infer_prewarm(self, payload: dict) -> dict:
        manager = self._session_control()
        if manager is None:
            return {"accepted": False, "reason": "session_unsupported"}
        try:
            request = self._infer_request(payload)
        except ProjectOpsError as exc:
            # 尽力而为：模型对没选、参考没填时不该弹错，页面照常能用。
            return {"accepted": False, "reason": exc.code}
        return {"accepted": bool(manager.request_prewarm(request, _SESSION_OWNER)),
                "reason": ""}

    def infer_release(self) -> dict:
        manager = self._session_control()
        if manager is None:
            return {"accepted": False, "reason": "session_unsupported"}
        if not manager.release_inference_session():
            # 有任务正在占用会话时后端拒绝释放，不是失败：让页面知道没放成。
            return {"accepted": False, "reason": "session_busy"}
        state = manager.session_snapshot()
        return {"accepted": True, "reason": "", "state": {
            key: state.get(key) for key in ("state", "live", "session_id", "pid")}}

    def infer_visible(self, payload: dict) -> dict:
        manager = self._session_control()
        visible = payload.get("visible") is True
        if manager is None:
            return {"visible": False, "reason": "session_unsupported"}
        manager.set_inference_page_visible(_SESSION_OWNER, visible)
        return {"visible": visible, "reason": ""}

    # ------------------------------------------------------- 04 导出成品（音频）

    def export_items(self, *, task_id: str = "", selected_path: str = "") -> list:
        """成功推理任务的**逐项已验证清单** → 导出条目。

        只认清单里 `status=succeeded` 且 `validated=True` 的条目（后端同样要求
        逐项 SHA-256 与归属）；只有产物路径、没有验证清单的历史任务不导出，
        不让后端去猜。
        """
        session = self._session()
        items = []
        seen = set()
        for record in self._records("inference"):
            if task_id and str(record.task_id) != task_id:
                continue
            if str(getattr(record.status, "value", record.status)) != "succeeded":
                continue
            for index, row in enumerate((record.result_data or {}).get("items") or ()):
                if not isinstance(row, dict):
                    continue
                if row.get("status") != "succeeded" or row.get("validated") is not True:
                    continue
                sha = str(row.get("sha256") or "")
                audio_path = str(row.get("audio_path") or "")
                if len(sha) != 64 or not audio_path:
                    continue
                file_path = Path(audio_path)
                if selected_path and file_path != Path(selected_path):
                    continue
                if file_path.suffix.lower() != ".wav" or not file_path.is_file():
                    continue
                name = file_path.name
                if name.casefold() in seen:
                    # 不同任务的产物可能同名：加任务前缀而不是让整批导出失败。
                    name = "%s_%s" % (str(record.task_id)[:8], name)
                seen.add(name.casefold())
                items.append({
                    "item_id": str(row.get("item_id") or "%s:%d" % (record.task_id, index)),
                    "task_id": str(record.task_id),
                    "speaker_id": session["speaker_id"],
                    "audio_path": str(file_path),
                    "sha256": sha,
                    "status": "succeeded",
                    "filename": name,
                })
        return items

    def export_start(self, payload: dict) -> dict:
        if self._export_job is not None:
            raise ProjectOpsError("export_busy", {})
        raw = str(payload.get("destination") or "").strip()
        if not raw:
            raise ProjectOpsError("bad_params", {"field": "destination"})
        sample_rate = payload.get("sample_rate")
        if sample_rate not in (None, 16000, 22050, 32000, 44100, 48000):
            raise ProjectOpsError("bad_params", {"field": "sample_rate"})
        task_id = str(payload.get("task_id") or "")
        audio_path = str(payload.get("audio_path") or "")
        if bool(task_id) != bool(audio_path):
            raise ProjectOpsError("bad_params", {"field": "task_id / audio_path"})
        items = self.export_items(task_id=task_id, selected_path=audio_path)
        if not items:
            raise ProjectOpsError("export_nothing", {})
        session = self._session()
        cancelled = threading.Event()
        self._export_job = {"cancelled": cancelled}
        QThreadPool.globalInstance().start(_ExportJob(
            session, Path(raw), items, sample_rate, self._export_signals, cancelled))
        return {"state": "started", "files": len(items)}

    def export_cancel(self) -> dict:
        job = self._export_job
        if job is None:
            return {"cancelled": False}
        job["cancelled"].set()
        self._export_job = None
        return {"cancelled": True}

    def _on_export_progress(self, done: int, total: int) -> None:
        self._emit("flow.export.progress", {"done": int(done), "total": int(total)})

    def _on_export_done(self, destination: str, files: int, total_bytes: int) -> None:
        self._export_job = None
        self._emit("flow.export.done", {"destination": destination, "files": int(files),
                                        "bytes": int(total_bytes)})

    def _on_export_failed(self, code: str, detail: str) -> None:
        self._export_job = None
        self._emit("flow.export.failed", {"code": code, "detail": detail})


def _artifact_group(path: Path) -> str:
    name = path.name
    if name in {"2-name2text.txt", "6-name2semantic.tsv"}:
        return name
    for parent in (path, *path.parents):
        if parent.name in {"3-bert", "4-cnhubert", "5-wav32k"}:
            return parent.name + "/"
    return name
