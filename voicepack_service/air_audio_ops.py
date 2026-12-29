"""Air slot adapter for the existing preparation/track/edit/publication chain.

Only the air authority, CAS and directory routing differ. No inference, DSP,
queue or publication implementation lives here. RPCs freeze an AirOps context;
asynchronous events use item/job ownership, never the later active language.
"""
from __future__ import annotations

import copy
import wave
from contextlib import contextmanager
from pathlib import Path

from voicepack_backend import air_voicepack as air
from voicepack_service.air_ops import _projection
from voicepack_service.land_ops import AUDIO_SUFFIXES, LandOps
from voicepack_service.project_ops import ProjectOpsError


class AirAudioOps(LandOps):
    def __init__(self, air_ops, *, audio_backend):
        # audio_backend is the application's existing LandOps execution owner.
        # Requiring injection prevents another coordinator/processing backend.
        super().__init__(project_ops=air_ops.projects, settings_store=audio_backend.settings_store)
        self.air = air_ops
        self.audio_backend = audio_backend
        self._bound_context = None
        self.production_batch = None

    def thumbnails(self, payload, reply):
        with self._bind(payload):
            return super().thumbnails(payload, reply)

    @contextmanager
    def _bind(self, payload):
        context = self.air._context(payload)
        if not context.speaker_id:
            raise ProjectOpsError("session_required", {})
        previous = self._bound_context
        previous_flow = self.flow
        self._bound_context = context
        # Reuse GSV's existing reference-path protection without constructing a
        # model service for tools. Jobs freeze these paths at publication submit.
        self.flow = getattr(self.audio_backend, "flow", None) if context.workflow == "gsv" else None
        try:
            yield context
        finally:
            self._bound_context = previous
            self.flow = previous_flow

    def _context(self):
        if self._bound_context is None:
            raise ProjectOpsError("bad_params", {"field": "context"})
        self.air._assert_active(self._bound_context)
        return self._bound_context

    def _project_path(self):
        return self._context().project

    def _require_session(self):
        context = self._context()
        config = dict(self.air.projects.opened["config"], language=context.language)
        return {"path": context.project, "config": config, "speaker_id": context.speaker_id}

    def _initialized_store(self, project, *, audio_slots=None):
        context = self._context()
        if Path(project).resolve() != context.project:
            raise ProjectOpsError("air_project_stale", {})
        return self._partition_store(context, audio_slots=audio_slots)

    def _partition_store(self, context, *, audio_slots=None):
        store, _, revisions = self.air._read_snapshot(context, initialized=True, audio_slots=audio_slots)
        partition = store["languages"][context.language]
        items = partition["items"]
        order = list(partition["order"]) + air.kill_effect_ids(partition)
        if revisions is not None and audio_slots is not None:
            order = [key for key in order if key in audio_slots]
            items = {key: items[key] for key in order}
        return {"project_id": context.project_id, "revision": self.air._revision(store, context, revisions),
                "order": order, "items": {key: dict(row, item_id=key) for key, row in items.items()}}

    @staticmethod
    def _audio_item(row):
        return air.air_audio_item(row)

    def _export_directories(self, project, settings, rows, config, store):
        from voicepack_backend.product_context import export_paths

        return {key: path.parent for key, path in export_paths(project, settings, rows, config).items()}

    @staticmethod
    def _accept_preparation_item(item):
        # Generated air records predate the explicit external-source scope.
        # Use the same trigger/language distinction as item_export_key; a land
        # trigger is excluded explicitly even if its identifier looks similar.
        return (item.get("scope") != "land" and bool(item.get("trigger_id"))
                and item.get("language") in air.ENABLED_LANGUAGES)

    def _can_cancel_export(self, job):
        context = self._context()
        saved = job.get("context", {})
        return (saved.get("project_id") == context.project_id
                and saved.get("project_path") == str(context.project)
                and saved.get("language") == context.language)

    def _coordinator_instance(self):
        if self._coordinator is None:
            self._coordinator = self.audio_backend._coordinator_instance()
            self._coordinator.preparation_changed.connect(self._preparation_changed)
            self._coordinator.signals.progress.connect(self._export_progress)
            self._coordinator.signals.finished.connect(self._export_finished)
        return self._coordinator

    def _completion_owner(self):
        return self.audio_backend

    def _completion_training(self):
        return self.air.train

    def _completion_expected(self, payload):
        return self.air._expected(payload)

    def completion_start(self, payload):
        with self._bind(payload):
            return super().completion_start(payload)

    def completion_select(self, payload):
        with self._bind(payload):
            return super().completion_select(payload)

    def _adoption_instance(self):
        if self._adoption is None:
            from voicepack_service.land_adoption import LandAdoption, adopt_air_generated_result

            self._adoption = LandAdoption(self.air.train.task_manager, context_key="air_context",
                                         adopter=adopt_air_generated_result)
            self._adoption.adopted.connect(self._generated_adopted)
        return self._adoption

    def _generated_store(self, project, request):
        # Adoption can finish after the page, language or training selection has
        # changed. Only the submitted task's language selects the authority.
        context = (request.get("parameters") or {}).get("air_context") or {}
        language = context.get("language")
        if language not in air.ENABLED_LANGUAGES:
            raise ValueError("空战生成任务缺少冻结语言")
        store = air.load_air_store(project)
        status = air.air_language_status(store, language)
        if status["state"] != "ready":
            raise ValueError(status["message"] or "空战生成语言尚未初始化")
        return {"project_id": store["project_id"], "items": store["languages"][language]["items"]}

    def _emit(self, op, payload):
        op = "air." + op[len("land."):] if op.startswith("land.") else op
        super()._emit(op, payload)
        if self.production_batch is not None and op in ("air.generated", "air.audio.changed"):
            self.production_batch.observe(op, payload)

    def manual_prepared(self, payload):
        item = dict(payload["source_identity"], language=payload["language"], trigger_id=payload["item_id"])
        self._preparation_changed(payload["project_path"], "", {
            "item": item, "state": "ready", "track_id": payload["track_id"]})
        if self.production_batch is not None:
            self.production_batch.manual_adopted(payload)

    @staticmethod
    def _attach_context(result, context):
        return {**result, "project_path": str(context.project), "project_id": context.project_id,
                "language": context.language, "speaker_id": context.speaker_id}

    def audio_get(self, payload):
        with self._bind(payload) as context:
            result, revision = self._read_audio_slot(payload)
            result["revision"] = revision
            return {**self._attach_context({}, context), **result}

    def _audio_projection(self, project, row, item_id, *, directory_preview_only=None, patch_preview=False):
        result = super()._audio_projection(project, row, item_id, directory_preview_only=directory_preview_only,
                                           patch_preview=patch_preview)
        context = self._context()
        if context.workflow == "gsv":
            from voicepack_backend.audio_preparation import air_generation_recoveries, air_recovery_view
            pending = air_generation_recoveries(project, context.project_id, context.language,
                                                {item_id: row}, context.speaker_id)
            recovery = air_recovery_view(pending.get(item_id))
            result["manual_recovery"] = recovery
            if recovery and not result.get("has_audio"):
                result.update(state="needs_manual", detail=recovery["detail"])
        return result

    def audio_import(self, payload, reply=None):
        with self._bind(payload) as context:
            item_id, raw = payload.get("item_id"), payload.get("path")
            adding = payload.get("add_kill_effect") is True
            if not adding and (not isinstance(item_id, str) or not item_id):
                raise ProjectOpsError("bad_params", {"field": "item_id"})
            if not isinstance(raw, str) or not raw.strip() or not Path(raw).is_absolute():
                raise ProjectOpsError("bad_params", {"field": "path"})
            source = Path(raw)
            if source.suffix.lower() not in AUDIO_SUFFIXES or not source.is_file():
                raise ProjectOpsError("bad_params", {"field": "path"})
            settings = self._audio_settings(context.project)
            metadata = {"text": "", "postprocess_settings": copy.deepcopy(settings),
                "target_language": air.audio_target_language(context.language)}
            if context.workflow != "tools":
                metadata["production_draft"] = True
            elif not adding:
                observed = self._completed_observation(context.project, item_id, context.language)
                if observed:
                    metadata["completion_observed"] = observed

        def register():
            try:
                with self.air._write(context, payload, slot=None if adding else item_id,
                                     check_audio=True, allocate_kill=adding) as store:
                    items = store["languages"][context.language]["items"]
                    key = item_id
                    if adding:
                        key = next((k for k in air.KILL_EFFECT_IDS if k not in items), None)
                        if key is None:
                            raise ValueError("最多可添加 10 条击杀音效")
                        row = air.new_kill_effect(key, context.language)
                    else:
                        row = items.get(key)
                    if row is None:
                        raise ProjectOpsError("air_item_unknown", {"item_id": key})
                    if row.get("group_id") == air.KILL_EFFECT_GROUP and source.suffix.lower() != ".wav":
                        raise ValueError("请选择 WAV 击杀音效")
                    current = row.get("current_audio") or {}
                    metadata["text"] = row["text"]

                # Copy on the existing IO queue without holding the air lock.
                # The registry rechecks the exact target before committing it.
                updated = air.register_air_external_source(context.project, key, source, context.speaker_id,
                    language=context.language, expected_text_revision=row["text_revision"],
                    expected_audio_id=current.get("audio_id", ""), metadata=metadata,
                    expected_track=payload.get("expected_track"), expected_gain_db=payload.get("expected_gain_db"),
                    replace_current_only=context.workflow != "tools", add_kill_effect=adding)
                saved = updated["languages"][context.language]["items"][key]
                return updated["external_summary"]["item"], _projection(key, saved), self.air._revision(updated, context)
            except ProjectOpsError:
                raise
            except (OSError, ValueError, KeyError, EOFError, wave.Error) as exc:
                raise ProjectOpsError("land_audio_import_failed", {"detail": str(exc)}) from exc

        def prepare(result):
            item, projection, revision = result
            try:
                job = self._start_prepare(context.project, item, settings)
                if not job and item.get("replace_current_only"):
                    raise ValueError("音轨准备任务未启动，原音轨已保留")
            except Exception:
                if item.get("replace_current_only"):
                    from voicepack_backend.audio_tracks import finish_generated_candidate
                    finish_generated_candidate(context.project, item, commit=False)
                raise
            return self._attach_context({"item": projection, "revision": revision, "job_id": job,
                "state": "preparing" if job else "pending"}, context)

        if reply is None:
            return prepare(register())
        self._queue_audio_io(register, prepare, reply, "land_audio_import_failed")

    def _edit_context(self, payload):
        return self._bind(payload)

    def _edit_row_reader(self, project, payload):
        context = self._context()
        scoped = "expected_text_revision" in payload and "expected_audio_id" in payload
        expected = self.air._expected(payload) if not scoped and payload.get("operation") != "gain" else None

        def read():
            # Worker uses the frozen partition; it never changes _bound_context.
            key = payload["item_id"]
            store = self._partition_store(context, audio_slots=(key,))
            revision = store["revision"] if expected is not None else None
            if revision != expected:
                raise ProjectOpsError("air_revision_stale", {"current": revision})
            row = store["items"].get(key)
            if row is None:
                raise ProjectOpsError("air_item_unknown", {"item_id": key})
            if scoped:
                if (row["text_revision"] != payload["expected_text_revision"]
                        or (row.get("current_audio") or {}).get("audio_id", "") != payload["expected_audio_id"]):
                    raise ProjectOpsError("air_slot_changed", {"item": _projection(key, row)})
                revision = store["revision"]
            return row, revision
        return read

    def audio_retry(self, payload):
        with self._bind(payload) as context:
            key = payload.get("item_id")
            if not isinstance(key, str) or not key:
                raise ProjectOpsError("bad_params", {"field": "item_id"})
            with self.air._write(context, payload, slot=key, check_audio=True) as store:
                row = store["languages"][context.language]["items"].get(key)
                if not row:
                    raise ProjectOpsError("air_item_unknown", {"item_id": key})
                # Only sources with no sealed base can be retried.
                if payload.get("expected_track", ["", 0]) != ["", 0] or payload.get("expected_gain_db", 0):
                    raise ProjectOpsError("air_slot_changed", {"item": _projection(key, row)})
                return self._retry_audio_row(context.project, row)

    def audio_generate(self, payload, *, batch=None):
        with self._bind(payload) as context:
            if context.workflow != "gsv":
                raise ProjectOpsError("bad_params", {"field": "workflow"})
            if self.flow is None:
                raise ProjectOpsError("service_not_ready", {})
            # Flow owns the actual submission. It must be the same already
            # selected session; never create/reset a training draft here.
            session = getattr(getattr(self.flow, "train", None), "session", None)
            if (not isinstance(session, dict) or not session.get("path")
                    or Path(session["path"]).resolve() != context.project
                    or (session.get("config") or {}).get("project_id") != context.project_id
                    or session.get("speaker_id") != context.speaker_id):
                raise ProjectOpsError("session_required", {})
            item_id = payload.get("item_id")
            if not isinstance(item_id, str) or not item_id:
                raise ProjectOpsError("bad_params", {"field": "item_id"})
            with self.air._write(context, payload, slot=item_id, check_audio=True) as store:
                row = store["languages"][context.language]["items"].get(item_id)
                if row is None:
                    raise ProjectOpsError("air_item_unknown", {"item_id": item_id})
                if batch is None and row.get("current_audio") and payload.get("confirm_replace") is not True:
                    raise ProjectOpsError("land_audio_replace_requires_confirm", {"item_id": item_id})
                frozen = air.freeze_air_items(store, ids=[item_id], language=context.language, overwrite=True)
                if len(frozen) != 1:
                    raise ProjectOpsError("land_text_empty", {"item_id": item_id})
                frozen[0]["replace_current_only"] = True
                if batch is not None or "expected_text_revision" in payload:
                    from voicepack_backend.audio_tracks import get_locked_track_record

                    current = air.air_audio_item(row)
                    try:
                        track = (get_locked_track_record(context.project, current) or {}) if current else {}
                    except (OSError, ValueError, KeyError) as exc:
                        raise ProjectOpsError("land_audio_generate_failed", {"detail": str(exc)}) from exc
                    prior_track = [track.get("base_id", ""), track.get("edit_revision", 0)]
                    if "expected_track" in payload and payload["expected_track"] != prior_track:
                        raise ProjectOpsError("air_slot_changed", {"item": _projection(item_id, row)})
                    frozen[0]["prior_track"] = prior_track
                    frozen[0]["prior_gain_db"] = track.get("gain_db", 0)
                settings = copy.deepcopy(self._audio_settings(context.project))
                if batch is not None:
                    request = self.flow._slot_request(frozen, "air_context", language=context.language,
                        postprocess_settings=settings, synthesis=payload.get("synthesis"))
                    return batch.start(self, "air", payload, request, row, track)
                self._adoption_instance()
                task_id = self.flow.air_submit(frozen, context.language, postprocess_settings=settings,
                                                synthesis=payload.get("synthesis"))
                result = {"task_id": task_id}
                if "expected_text_revision" not in payload:
                    result["revision"] = self.air._revision(store, context)
            return self._attach_context(result, context)

    def _export_store_reader(self, project):
        context = self._context()
        return lambda: self._partition_store(context)

    def export_cancel(self, payload):
        with self._bind(payload) as context:
            return self._attach_context(super().export_cancel(payload), context)

    def handle(self, op, payload):
        if op.startswith("air.production_batch."):
            if self.production_batch is None:
                if op != "air.production_batch.start" and op != "air.production_batch.preview":
                    return {}
                from voicepack_service.air_production_batch import AirProductionBatch
                self.production_batch = AirProductionBatch(self)
            return self.production_batch.handle(op.rsplit(".", 1)[-1], payload)
        methods = {"air.audio.get": self.audio_get, "air.audio.import": self.audio_import,
                   "air.audio.edit": self.audio_edit, "air.audio.generate": self.audio_generate,
                   "air.audio.retry": self.audio_retry,
                   "air.export.preview": self.export_preview,
                   "air.export.start": self.export_start, "air.export.cancel": self.export_cancel,
                   "air.completion.start": self.completion_start, "air.completion.select": self.completion_select,
                   "air.completion.stop": self.completion_stop}
        handler = methods.get(op)
        if handler is None:
            raise ProjectOpsError("unknown_op", {"op": op})
        return handler(payload)
