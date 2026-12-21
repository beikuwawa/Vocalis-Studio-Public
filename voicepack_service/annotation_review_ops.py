"""Revision-based review over the existing Flow session and AnnotationStore.

The cached record is only an immutable editor read snapshot. Saves merge stable
ID patches into the complete original revision, never an IPC page or 240-row UI
projection. IO uses the existing JobRunner/global pool, not a second backend.
"""
import copy
import uuid
from pathlib import Path
from types import SimpleNamespace

from voicepack_backend.annotations import (
    AnnotationConflict, AnnotationError, AnnotationStore, _AUDIO_EXTENSIONS, _lock,
    review_summary, row_stats,
)
from voicepack_backend.project_access import ProjectBusyError, project_write_scope
from voicepack_backend.storage import exclusive_store_lease
from voicepack_service.project_ops import ProjectOpsError
from voicepack_service.tools_job import JobRunner


class _ExpectedDrafts:
    """Delegate the original transaction while retaining its approved input CAS."""
    def __init__(self, store, speaker, expected):
        self.store, self.speaker, self.expected, self.committed = store, speaker, expected, False
        self.path = store.path

    def load(self):
        document = self.store.load()
        if not self.committed and document["speakers"][self.speaker]["input_revision"] != self.expected:
            raise AnnotationConflict("说话人输入已改变，未采用过期校对结果。")
        return document

    def patch_speaker(self, speaker, patch, expected_input_revision=None):
        if speaker != self.speaker or expected_input_revision != self.expected:
            raise AnnotationConflict("校对采用的输入修订与确认范围不一致。")
        document = self.store.patch_speaker(speaker, patch, expected_input_revision=self.expected)
        self.committed = True
        return document


class AnnotationReviewOps:
    def __init__(self, flow_ops):
        self.flow = flow_ops
        self._sender = None
        self._pending = None
        self._record = None
        self._context = None
        self._view_id = ""
        self._input_revision = 0
        self._language = ""
        self._names = {}
        self._runner = JobRunner(self._event, "flow.annotation.editor")

    def bind_events(self, sender):
        self._sender = sender

    def _scope(self, payload, *, owner_required=True):
        session = self.flow._session()
        context = {"project_id": str(session["document"]["project_id"]),
                   "project_path": str(Path(session["path"]).resolve()),
                   "speaker_id": str(session["speaker_id"])}
        for key, value in context.items():
            if key == "speaker_id" and not owner_required and not payload.get(key):
                continue
            if key in payload and str(payload[key]) != value:
                raise ProjectOpsError("annotation_editor_context_stale", {})
        if not payload.get("project_id") or not payload.get("project_path"):
            raise ProjectOpsError("bad_params", {"field": "project_id/project_path"})
        generation = payload.get("generation")
        if type(generation) is not int or generation < 0:
            raise ProjectOpsError("bad_params", {"field": "generation"})
        context["generation"] = generation
        return session, context

    def _view(self, payload):
        session, context = self._scope(payload)
        if (context != self._context or not self._record
                or payload.get("view_id") != self._view_id):
            raise ProjectOpsError("annotation_editor_context_stale", {})
        if payload.get("base_revision") != self._record["revision"]:
            raise ProjectOpsError("annotation_conflict", {"detail": "标注底稿版本已改变，请重新打开。"})
        return session, context

    @staticmethod
    def _frozen_session(session):
        return {**session, "config": copy.deepcopy(session["config"]),
                "document": copy.deepcopy(session["document"])}

    def _start(self, operation, context, work):
        if self._runner.running():
            raise ProjectOpsError("annotation_editor_busy", {})
        self._pending = {"operation": operation, "context": copy.deepcopy(context)}

        def guarded(progress, cancelled):
            try:
                return work(progress, cancelled)
            except AnnotationConflict as exc:
                raise ProjectOpsError("annotation_conflict", {"detail": str(exc)})
            except (AnnotationError, ProjectBusyError, OSError, ValueError) as exc:
                code = {"save": "annotation_save_failed", "export": "annotation_export_failed",
                        "waveform": "audio_unreadable"}.get(operation, "annotation_invalid")
                raise ProjectOpsError(code, {"detail": str(exc)})

        return {**self._runner.start(operation, guarded), **context}

    def _event(self, op, payload):
        pending = self._pending or {}
        context = pending.get("context") or {}
        value = {**payload, **context}
        if payload.get("phase") == "done" and pending.get("operation") in ("open", "save"):
            result = payload.get("result") or {}
            self._record = result["record"]
            self._context = copy.deepcopy(context)
            self._view_id = uuid.uuid4().hex
            self._input_revision = result["input_revision"]
            self._language = result["language"]
            self._names = result.get("names", self._names)
            self._stats = row_stats(self._record["rows"])
            self._review = review_summary(self._record["rows"])
            value["result"] = self._page(0, 200)
            # Only update the live session cache if it is still the same owner.
            if pending.get("operation") == "save":
                self._update_session(context, result["document"])
        elif payload.get("phase") == "done" and pending.get("operation") == "adopt":
            result = payload.get("result") or {}
            value["session_updated"] = self._update_session(context, result["document"])
            value["result"] = {"adopted": result["adopted"]}
        if self._sender:
            self._sender(op, value)

    def _update_session(self, context, document):
        try:
            current = self.flow._session()
        except ProjectOpsError:
            current = None
        if (current and str(Path(current["path"]).resolve()) == context.get("project_path")
                and current["speaker_id"] == context.get("speaker_id")
                and current["document"]["project_id"] == context.get("project_id")):
            current["document"] = document
            current["baseline"] = copy.deepcopy(document)
            self.flow.train._annotation_registered(context["project_path"],
                                                   context["speaker_id"], "applied")
            return True
        return False

    def candidates(self, payload):
        session, context = self._scope(payload, owner_required=False)
        result = self.flow.annotation_candidates()
        document = session["store"].load()
        return {**result, **context,
                "expected_revision": result["active_revision"],
                "input_revision": document["speakers"][context["speaker_id"]]["input_revision"]}

    def adopt(self, payload):
        session, context = self._scope(payload)
        frozen = self._frozen_session(session)
        revision, expected = payload.get("revision"), payload.get("expected_revision")
        expected_input = payload.get("input_revision")
        if not isinstance(revision, str) or not revision or not isinstance(expected, str) or type(expected_input) is not int:
            raise ProjectOpsError("bad_params", {"field": "revision/expected_revision/input_revision"})
        confirmed = payload.get("confirmed_partial") is True

        def work(_progress, _cancelled):
            from voicepack_service.flow_ops import FlowOps
            store = AnnotationStore(frozen["path"], context["speaker_id"], context["project_id"])
            drafts = frozen["store"]
            with project_write_scope(frozen["path"]), _lock(drafts.path), _lock(store.index_path):
                with exclusive_store_lease(store.index_path, lock_dir=store.root.parent):
                    document = drafts.load()
                    if (store.current_revision() != expected or
                            document["speakers"][context["speaker_id"]]["input_revision"] != expected_input):
                        raise AnnotationConflict("当前标注或说话人输入已改变，请重新加载候选。")
                    record = store.read_revision(revision)
                    if record["stats"]["failed"] + record["stats"]["pending"] and not confirmed:
                        raise ProjectOpsError("annotation_partial_unconfirmed", {})
                    transaction_session = {**frozen, "store": _ExpectedDrafts(drafts, context["speaker_id"], expected_input)}
                    transaction = SimpleNamespace(_session=lambda: transaction_session, _store=lambda: store,
                                                  annotation_get=lambda: {})
                    result = FlowOps.annotation_adopt(transaction, {"revision": revision,
                                                                  "confirmed_partial": confirmed})
            return {"adopted": result["adopted"], "document": drafts.load()}

        return self._start("adopt", context, work)

    @staticmethod
    def _dataset_rows(directory, rows):
        # 预览只列 ASR 会读取的本层音频。路径相同才显示当前标注，不能用
        # 其它目录的同名条目。提交 ASR 时再交给原清单流程校验、冻结音频。
        if not directory:
            return []
        root = Path(directory).resolve()
        labels = {Path(row["path"]): row for row in rows}
        result = []
        for path in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
            if path.suffix.lower() not in _AUDIO_EXTENSIONS or not path.is_file():
                continue
            row = labels.get(path, {})
            result.append({"item_id": row.get("item_id", str(path)), "path": str(path),
                           "name": path.name, "status": row.get("status", "pending"),
                           "text": row.get("text", "")})
        return result

    @staticmethod
    def _review_language(record, legacy):
        return record.get("language") or (record.get("asr_source") or {}).get("language") or legacy

    @staticmethod
    def _editable(row, language):
        if row.get("status") == "skipped":
            return False
        if row.get("status") in ("failed", "pending"):
            from voicepack_backend.configuration import LANGUAGES
            actual = row.get("language")
            return actual in LANGUAGES.values() and language in ("auto", actual)
        return True

    def open(self, payload):
        session, context = self._scope(payload, owner_required=False)
        frozen = self._frozen_session(session)
        revision = str(payload.get("revision") or "")

        def work(_progress, cancelled):
            if cancelled():
                return {}
            store = AnnotationStore(frozen["path"], context["speaker_id"], context["project_id"])
            if "dataset_directory" in payload:
                current = store.current_revision()
                rows = store.read_revision(current)["rows"] if current else []
                record = {"dataset": True, "revision": current, "active_revision": current,
                          "rows": self._dataset_rows(payload["dataset_directory"], rows)}
            else:
                record = store.read_revision(revision or None)
            document = frozen["store"].load()
            speaker = next((row for row in frozen["config"].get("speakers", [])
                            if row.get("id") == context["speaker_id"]), {})
            return {"record": record, "language": self._review_language(record, store.language),
                    "names": {"project_name": frozen["config"].get("name", ""), "speaker_name": speaker.get("name", "")},
                    "input_revision": document["speakers"][context["speaker_id"]]["input_revision"]}

        return self._start("open", context, work)

    def _page(self, offset, limit):
        record = self._record
        metadata = {key: copy.deepcopy(value) for key, value in record.items()
                    if key not in ("rows", "items", "results")}
        rows = []
        language = self._language
        for source in record["rows"][offset:offset + limit]:
            row = copy.deepcopy(source)
            row["editable"] = not record.get("dataset") and self._editable(row, language)
            rows.append(row)
        return {**self._context, **self._names, "view_id": self._view_id, "base_revision": record["revision"],
                "expected_revision": record["active_revision"], "input_revision": self._input_revision,
                "language": language, "metadata": metadata, "stats": self._stats,
                "review": self._review, "total": len(record["rows"]),
                "offset": offset, "returned": len(rows), "rows": rows}

    def page(self, payload):
        self._view(payload)
        offset, limit = payload.get("offset", 0), payload.get("limit", 200)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200:
            raise ProjectOpsError("bad_params", {"field": "offset/limit"})
        return self._page(offset, limit)

    @staticmethod
    def _merge(language, rows, changes):
        if not isinstance(changes, list):
            raise ProjectOpsError("bad_params", {"field": "changes"})
        by_id, seen = {row["item_id"]: row for row in rows}, set()
        for change in changes:
            if not isinstance(change, dict) or set(change) - {"item_id", "text", "reviewed"}:
                raise ProjectOpsError("bad_params", {"field": "changes"})
            identity = change.get("item_id")
            if identity not in by_id or identity in seen:
                raise ProjectOpsError("annotation_item_unknown", {"item_id": str(identity or "")})
            seen.add(identity)
            row = by_id[identity]
            if not AnnotationReviewOps._editable(row, language):
                raise ProjectOpsError("bad_params", {"field": "changes.editable"})
            if "text" in change:
                text = change["text"]
                if not isinstance(text, str):
                    raise ProjectOpsError("bad_params", {"field": "text"})
                row.update(text=text, edited=True, reviewed=False,
                           status="succeeded" if text.strip() else "failed",
                           error="" if text.strip() else "文本为空。")
            if "reviewed" in change:
                reviewed = change["reviewed"]
                if type(reviewed) is not bool or (reviewed and not (
                        row.get("status") in ("succeeded", "ok") and str(row.get("text", "")).strip())):
                    raise ProjectOpsError("bad_params", {"field": "reviewed"})
                row["reviewed"] = reviewed
        return rows

    def save(self, payload):
        session, context = self._view(payload)
        if self._record.get("dataset"):
            raise ProjectOpsError("annotation_editor_context_stale", {})
        frozen = self._frozen_session(session)
        expected = payload.get("expected_revision")
        if expected != self._record["active_revision"] or payload.get("input_revision") != self._input_revision:
            raise ProjectOpsError("annotation_conflict", {"detail": "标注或输入底稿版本已改变。"})
        base, changes = self._record["revision"], copy.deepcopy(payload.get("changes"))
        expected_input = self._input_revision
        confirmed = payload.get("confirmed_partial") is True

        def work(_progress, _cancelled):
            from voicepack_service.flow_ops import FlowOps
            store = AnnotationStore(frozen["path"], context["speaker_id"], context["project_id"])
            drafts = frozen["store"]
            with project_write_scope(frozen["path"]), _lock(drafts.path), _lock(store.index_path):
                with exclusive_store_lease(store.index_path, lock_dir=store.root.parent):
                    document = drafts.load()
                    if (store.current_revision() != expected
                            or document["speakers"][context["speaker_id"]]["input_revision"] != expected_input):
                        raise AnnotationConflict("当前标注或说话人输入已改变，请重新打开后保存。")
                    record = store.read_revision(base)
                    language = self._review_language(record, store.language)
                    rows = self._merge(language, copy.deepcopy(record["rows"]), changes)
                    if any(row.get("status") in ("failed", "pending") for row in rows) and not confirmed:
                        raise ProjectOpsError("annotation_partial_unconfirmed", {})
                    candidate = store.save_revision(rows, expected_revision=expected, activate=False,
                        base_revision=base, source_task_id=record.get("source_task_id", ""))
                    # The original Flow transaction owns pointer activation and
                    # draft rollback. Its session is frozen, not the later UI's.
                    transaction_session = {**frozen, "store": _ExpectedDrafts(drafts, context["speaker_id"], expected_input)}
                    transaction = SimpleNamespace(_session=lambda: transaction_session, _store=lambda: store,
                                                  annotation_get=lambda: {})
                    FlowOps.annotation_adopt(transaction, {"revision": candidate["revision"],
                                                          "confirmed_partial": confirmed})
                    # register_result 已回读本次不可变修订，采用只更新索引指针。
                    saved = dict(candidate, active_revision=candidate["revision"])
                    document = transaction_session["document"]
            return {"record": saved, "document": document, "language": language,
                    "input_revision": document["speakers"][context["speaker_id"]]["input_revision"]}

        return self._start("save", context, work)

    def export(self, payload):
        session, context = self._view(payload)
        base = self._record["revision"]
        destination = payload.get("destination")
        if not isinstance(destination, str) or not Path(destination).is_absolute():
            raise ProjectOpsError("bad_params", {"field": "destination"})

        def work(_progress, _cancelled):
            store = AnnotationStore(context["project_path"], context["speaker_id"], context["project_id"])
            return {"path": str(store.export_list(destination, revision=base))}

        return self._start("export", context, work)

    def waveform(self, payload):
        _session, context = self._view(payload)
        identity = payload.get("item_id")
        row = next((copy.deepcopy(row) for row in self._record["rows"] if row["item_id"] == identity), None)
        if row is None:
            raise ProjectOpsError("annotation_item_unknown", {"item_id": str(identity or "")})

        def work(_progress, _cancelled):
            from voicepack_service.flow_ops import FlowOps
            return FlowOps.annotation_waveform(SimpleNamespace(_row=lambda _identity: row), identity)

        return self._start("waveform", context, work)
