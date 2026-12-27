"""Thin ``air.*`` text/table operations over the existing air authority.

The opened project is injected by ProjectOps. Reading or editing this surface
never constructs a training session, starts inference, prepares audio, or exports
audio. ``revision`` is the existing language-partition digest, not a second
persisted revision counter. Row ``text_revision`` remains the backend integer.
"""
from __future__ import annotations

import re
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from voicepack_backend import air_voicepack as air
from voicepack_backend.project_access import ProjectBusyError, project_write_scope
from voicepack_backend.project_paths import project_record
from voicepack_backend.storage import file_hash, object_hash
from voicepack_service.project_ops import ProjectOpsError


AIR_ROW_LIMIT = 65
AIR_ROW_MAX = 400  # Accept the shared controller's bounded page size (default 120).
_SHA = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class _Context:
    project: Path
    project_id: str
    language: str
    name: str
    workflow: str
    speaker_id: str


def _integer(value, default=0):
    return value if type(value) is int else default


def _projection(key, row):
    audio = row.get("current_audio")
    audio = audio if isinstance(audio, dict) else {}
    return {
        "item_id": key, "trigger_id": key, "group_id": row.get("group_id", ""), "section": "",
        "family_id": air.KILL_EFFECT_GROUP if row.get("group_id") == air.KILL_EFFECT_GROUP else "",
        "filename": str(row.get("filename") or ""),
        "description": str(row.get("description") or row.get("raw_chinese") or key),
        "text": str(row.get("text") or ""),
        "text_revision": _integer(row.get("text_revision")),
        "ready": bool(row.get("ready")), "status": str(row.get("status") or ""),
        "error_present": bool(row.get("last_error")), "has_audio": bool(audio),
        "audio_id": str(audio.get("audio_id") or ""), "audio_state": str(audio.get("state") or ""),
    }


class AirOps:
    """ProjectOps-owned context; an existing training selection is optional."""

    def __init__(self, project_ops, training_ops=None, *, preset_root=None):
        from voicepack_service.lyrics_presets import LyricsPresets

        self.projects = project_ops
        self.train = training_ops
        self.presets = LyricsPresets(preset_root, project_ops)

    def _context(self, payload):
        if not isinstance(payload, dict):
            raise ProjectOpsError("bad_params", {"field": "payload"})
        opened = self.projects.opened
        if not isinstance(opened, dict) or not opened.get("path") or not isinstance(opened.get("config"), dict):
            raise ProjectOpsError("project_not_open", {})
        config = opened["config"]
        if config.get("category") != "air":
            raise ProjectOpsError("air_category_mismatch", {"category": str(config.get("category") or "")})
        project_id = config.get("project_id")
        if not isinstance(project_id, str) or not project_id:
            raise ProjectOpsError("project_invalid", {"detail": "Opened project has no stable project_id"})
        if payload.get("project_id") != project_id:
            raise ProjectOpsError("air_project_stale", {})
        language = payload.get("language")
        if language not in air.ENABLED_LANGUAGES:
            raise ProjectOpsError("bad_params", {"field": "language"})
        project = Path(opened["path"]).resolve()
        workflow = str(config.get("workflow") or "gsv")
        speakers = config.get("speakers") or []
        speaker_id = ""
        if workflow == "tools":
            owners = [row for row in speakers if isinstance(row, dict) and row.get("role") == "tool_audio_owner"]
            if len(owners) != 1 or not owners[0].get("id"):
                raise ProjectOpsError("air_owner_invalid", {})
            speaker_id = str(owners[0]["id"])
        elif self.train is not None:
            # Do not call _require_session()/set_project(): they may create drafts.
            session = getattr(self.train, "session", None)
            if isinstance(session, dict) and session.get("path"):
                same_project = Path(session["path"]).resolve() == project
                session_config = session.get("config") or {}
                candidate = str(session.get("speaker_id") or "")
                if (same_project and session_config.get("project_id") == project_id
                        and any(isinstance(row, dict) and row.get("id") == candidate for row in speakers)):
                    speaker_id = candidate
        return _Context(project, project_id, language, str(config.get("name") or project.name),
                        workflow, speaker_id)

    def _assert_active(self, context):
        opened = self.projects.opened
        config = opened.get("config", {}) if isinstance(opened, dict) else {}
        if (not isinstance(opened, dict) or not opened.get("path")
                or not isinstance(config, dict)
                or Path(opened["path"]).resolve() != context.project
                or config.get("project_id") != context.project_id
                or config.get("category") != "air"
                or str(config.get("workflow") or "gsv") != context.workflow):
            raise ProjectOpsError("air_project_stale", {})

    @staticmethod
    def _revision(store, context, revisions=None):
        from voicepack_backend import audio_state
        if revisions is None and audio_state.enabled(context.project):
            revisions = audio_state.read_index(context.project, "air", keys={}).get("language_revisions", {})
        if revisions is not None:
            return object_hash([context.project_id, context.language, revisions.get(context.language, 0)])
        return object_hash(store["languages"].get(context.language, {"order": [], "items": {}}))

    @staticmethod
    def _expected(payload):
        value = payload.get("expected_revision")
        if not isinstance(value, str) or not _SHA.fullmatch(value):
            raise ProjectOpsError("bad_params", {"field": "expected_revision"})
        return value

    def _load(self, context, *, initialized=False):
        store, status, _ = self._read_snapshot(context, initialized=initialized)
        return store, status

    def _read_snapshot(self, context, *, initialized=False, audio_slots=None):
        try:
            store, revisions = air.load_air_snapshot(context.project, language=context.language, slot_ids=audio_slots)
            if store.get("project_id") != context.project_id:
                raise ProjectOpsError("air_project_stale", {})
            status = air.air_language_status(store, context.language)
        except ProjectOpsError:
            raise
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ProjectOpsError("air_store_unreadable", {"detail": str(exc)}) from exc
        if status["state"] == "invalid":
            raise ProjectOpsError("air_language_invalid", {"language": context.language, "detail": status["message"]})
        if initialized and status["state"] != "ready":
            raise ProjectOpsError("air_not_initialized", {"language": context.language})
        return store, status, revisions

    def _snapshot(self, context, store, status, payload):
        limit = payload.get("limit", AIR_ROW_LIMIT)
        offset = payload.get("offset", 0)
        query = payload.get("query", "")
        if type(limit) is not int or not 1 <= limit <= AIR_ROW_MAX:
            raise ProjectOpsError("bad_params", {"field": "limit"})
        if type(offset) is not int or offset < 0:
            raise ProjectOpsError("bad_params", {"field": "offset"})
        if not isinstance(query, str):
            raise ProjectOpsError("bad_params", {"field": "query"})
        partition = store["languages"].get(context.language, {"order": [], "items": {}})
        rows = partition.get("items", {})
        order = list(partition.get("order", []))
        counts = {"total": len(order), "ready": 0, "needs_text": 0, "stale": 0,
                  "completed": 0, "with_audio": 0}
        for key in order:
            row = rows[key]
            counts["ready"] += bool(row.get("ready"))
            counts["needs_text"] += not bool(str(row.get("text") or "").strip())
            counts["stale"] += row.get("status") == "stale"
            counts["completed"] += row.get("status") == "completed"
            counts["with_audio"] += bool(row.get("current_audio"))
        effects = air.kill_effect_ids(partition)
        order.extend(effects)
        if query:
            needle = query.casefold()
            order = [key for key in order if any(needle in str(value).casefold() for value in
                     (key, rows[key].get("filename", ""), rows[key].get("text", "")))]
        revision = self._revision(store, context)
        try:
            lyrics_path = str(air.get_air_lyrics_path(context.project, context.language, context.name))
        except (OSError, ValueError, KeyError) as exc:
            raise ProjectOpsError("air_store_unreadable", {"detail": str(exc)}) from exc
        window = order[offset:offset + limit]
        from voicepack_backend.audio_preparation import air_generation_recoveries, air_recovery_view
        recoveries = air_generation_recoveries(context.project, context.project_id, context.language,
            {key: rows[key] for key in window}, context.speaker_id) if context.workflow == "gsv" else {}
        self._assert_active(context)
        return {"project_id": context.project_id, "language": context.language, "revision": revision,
                "language_revision": revision, "initialized": status["state"] == "ready",
                "initialization_state": status["state"], "workflow": context.workflow,
                "speaker_id": context.speaker_id, "text_lang": air.audio_target_language(context.language),
                "lyrics_path": lyrics_path, "counts": counts, "groups": [], "families": [],
                "offset": offset, "returned": len(window), "matched": len(order), "kill_effect_count": len(effects),
                "truncated": offset + len(window) < len(order),
                "items": [dict(_projection(key, rows[key]), manual_recovery=air_recovery_view(recoveries.get(key)))
                          for key in window]}

    def store_get(self, payload):
        context = self._context(payload)
        store, status = self._load(context)
        return self._snapshot(context, store, status, payload)

    def store_ensure(self, payload):
        context = self._context(payload)
        try:
            self._assert_active(context)
            air.ensure_air_language(context.project, context.language, expected_project_id=context.project_id)
        except ProjectOpsError:
            raise
        except ProjectBusyError as exc:
            raise ProjectOpsError("project_busy", {"detail": str(exc)}) from exc
        except (OSError, ValueError, KeyError) as exc:
            raise ProjectOpsError("air_initialization_failed", {"language": context.language, "detail": str(exc)}) from exc
        store, status = self._load(context, initialized=True)
        return self._snapshot(context, store, status, payload)

    @contextmanager
    def _write(self, context, payload, *, slot=None, check_audio=False, allocate_kill=False):
        # Older clients and table-wide operations still carry the full-table CAS.
        by_slot = slot is not None and (
            "expected_text_revision" in payload or "expected_audio_id" in payload)
        expected = payload.get("expected_text_revision") if by_slot else self._expected(payload)
        if by_slot:
            if type(expected) is not int or expected < 1:
                raise ProjectOpsError("bad_params", {"field": "expected_text_revision"})
            if check_audio and not isinstance(payload.get("expected_audio_id"), str):
                raise ProjectOpsError("bad_params", {"field": "expected_audio_id"})
        try:
            with project_write_scope(context.project), air._lock(project_record(context.project, air.STORE_NAME)):
                self._assert_active(context)
                # A new kill sound reserves an empty key. No existing row is
                # replaced; registration checks the vacancy again after copying.
                selected = () if allocate_kill else (slot,) if by_slot and check_audio else None
                store, _, revisions = self._read_snapshot(context, initialized=True, audio_slots=selected)
                if by_slot:
                    row = store["languages"][context.language]["items"].get(slot)
                    if row is None:
                        raise ProjectOpsError("air_item_unknown", {"item_id": slot})
                    current_audio = (row.get("current_audio") or {}).get("audio_id", "")
                    if (row.get("text_revision") != expected
                            or check_audio and current_audio != payload["expected_audio_id"]):
                        raise ProjectOpsError("air_slot_changed", {"item": _projection(slot, row)})
                elif not allocate_kill:
                    current = self._revision(store, context, revisions)
                    if current != expected:
                        raise ProjectOpsError("air_revision_stale", {"current": current})
                yield store
        except ProjectBusyError as exc:
            raise ProjectOpsError("project_busy", {"detail": str(exc)}) from exc

    def text_set(self, payload):
        context = self._context(payload)
        item_id, text = payload.get("item_id"), payload.get("text")
        if not isinstance(item_id, str) or not item_id:
            raise ProjectOpsError("bad_params", {"field": "item_id"})
        if not isinstance(text, str) or len(text) > 32767:
            raise ProjectOpsError("bad_params", {"field": "text"})
        try:
            with self._write(context, payload, slot=item_id) as store:
                if item_id not in store["languages"][context.language]["items"]:
                    raise ProjectOpsError("air_item_unknown", {"item_id": item_id})
                updated = air.update_air_text(context.project, item_id, text, context.language)
        except ProjectOpsError:
            raise
        except (OSError, ValueError, KeyError) as exc:
            raise ProjectOpsError("air_write_rejected", {"detail": str(exc)}) from exc
        self._assert_active(context)
        revision = self._revision(updated, context)
        return {"project_id": context.project_id, "language": context.language, "revision": revision,
                "item": _projection(item_id, updated["languages"][context.language]["items"][item_id])}

    @staticmethod
    def _workbook_path(payload):
        raw = payload.get("path")
        if not isinstance(raw, str) or not raw.strip():
            raise ProjectOpsError("bad_params", {"field": "path"})
        path = Path(raw)
        if not path.is_absolute() or path.suffix.lower() != ".xlsx":
            raise ProjectOpsError("bad_params", {"field": "path"})
        return path

    def _mapping(self, context, store, path, expected_sha=None):
        try:
            mapping = air.read_air_mapping(path, language=context.language)
            digest = mapping["source"]["sha256"]
            # The backend reader already verifies its before/after content SHA;
            # reuse that checked identity instead of scanning the table again.
            if expected_sha is not None and digest != expected_sha:
                raise ProjectOpsError("air_lyrics_stale", {})
            rows = mapping["rows"]
            problems = mapping.get("structural_errors", []) + air._mapping_structure(rows, context.language)
            partition = store["languages"][context.language]
            incoming = {row["trigger_id"]: row for row in rows}
            if (mapping.get("language") != context.language or problems
                    or set(incoming) != set(air.voice_items(partition))
                    or any(row["filename"] != partition["items"][key]["filename"] for key, row in incoming.items())):
                raise ProjectOpsError("air_lyrics_invalid", {"detail": str(problems or "Trigger keys, filenames or language differ")})
        except ProjectOpsError:
            raise
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ProjectOpsError("air_lyrics_invalid", {"detail": str(exc)}) from exc
        self._assert_active(context)
        return mapping

    def lyrics_presets(self, payload):
        context = self._context(payload)
        return self.presets.list("air", context.language)

    def lyrics_selection(self, payload, action):
        context = self._context(payload)
        scope = [context.project_id, "air", context.language]
        selection = {}
        try:
            if action == "list":
                return self.presets.selection_list(scope)
            store, status = self._load(context, initialized=True)
            identifier = payload.get("id")
            if action == "enter":
                selection = self.presets.selection_status(scope)
                identifier = selection["remembered_id"]
                if not identifier:
                    return {"applied": False, **selection}
            if action == "restore":
                template, _ = air._load_bundled_air_template(language=context.language)
                mapping = {"language": context.language, "rows": template["entries"]}
                identifier = ""
            else:
                path = self.presets.selection_path(identifier, "air", context.language)
                mapping = self._mapping(context, store, path)
            if action == "preview":
                return {"id": identifier, "name": path.stem, "count": len(mapping["rows"]),
                        "revision": self._revision(store, context),
                        "rows": [{"key": row["trigger_id"], "filename": row["filename"], "text": row["text"]}
                                 for row in mapping["rows"]]}
            remember = True if action == "enter" else False if action == "restore" else payload.get("remember")
            if type(remember) is not bool:
                raise ProjectOpsError("bad_params", {"field": "remember"})
            from voicepack_backend import audio_state
            path_to_restore = (air.air_lyrics_path(context.project) if audio_state.enabled(context.project)
                               else project_record(context.project, air.STORE_NAME))
            with self._write(context, payload) as current, audio_state.transaction(context.project):
                # The RPC revision is already checked under the project lock.
                # The workbook adapter compares the actual language partition.
                expected = object_hash(current["languages"][context.language])
                updated, selection = self.presets.apply_selection(scope, identifier, remember,
                    path_to_restore,
                    lambda: air.adopt_air_mapping(context.project, mapping, context.language,
                        expected_language_sha=expected, expected_project_id=context.project_id))
            return {**self._snapshot(context, updated, status, payload), **selection, "applied": True}
        except (OSError, ValueError, KeyError, BadZipFile, ParseError, ProjectOpsError) as exc:
            if action == "enter":
                return {"applied": False, "warning_code": "lyrics_default_unavailable", "detail": str(exc), **selection}
            if isinstance(exc, ProjectOpsError):
                raise
            raise ProjectOpsError("air_lyrics_invalid", {"detail": str(exc)}) from exc

    def _lyrics_input(self, context, payload):
        if "preset_name" in payload:
            return self.presets.path(payload, "air", context.language)
        return self.presets.check_read_path(self._workbook_path(payload), "air", context.language)

    def lyrics_preview(self, payload):
        context = self._context(payload)
        store, _ = self._load(context, initialized=True)
        mapping = self._mapping(context, store, self._lyrics_input(context, payload))
        incoming = {row["trigger_id"]: row for row in mapping["rows"]}
        partition = store["languages"][context.language]
        changes = [{"item_id": key, "filename": row["filename"], "text": incoming[key]["text"]}
                   for key, row in air.voice_items(partition).items() if row["text"] != incoming[key]["text"]]
        return {"project_id": context.project_id, "language": context.language,
                "revision": self._revision(store, context), "path_sha256": mapping["source"]["sha256"],
                "changed": len(changes), "unchanged": len(incoming) - len(changes),
                "truncated": False, "items": changes}

    def lyrics_adopt(self, payload):
        context = self._context(payload)
        digest = payload.get("expected_sha256")
        if not isinstance(digest, str) or not _SHA.fullmatch(digest):
            raise ProjectOpsError("bad_params", {"field": "expected_sha256"})
        store, _ = self._load(context, initialized=True)
        mapping = self._mapping(context, store, self._lyrics_input(context, payload), digest)
        try:
            with self._write(context, payload) as current:
                expected = object_hash(current["languages"][context.language])
                changed = sum(current["languages"][context.language]["items"][row["trigger_id"]]["text"]
                              != row["text"] for row in mapping["rows"])
                updated = air.adopt_air_mapping(context.project, mapping, context.language,
                    expected_language_sha=expected, expected_project_id=context.project_id)
        except ProjectOpsError:
            raise
        except (OSError, ValueError, KeyError) as exc:
            raise ProjectOpsError("air_write_rejected", {"detail": str(exc)}) from exc
        result = self._snapshot(context, updated, air.air_language_status(updated, context.language), {})
        result["changed"] = changed
        return result

    def lyrics_export(self, payload):
        context = self._context(payload)
        expected = self._expected(payload)
        store, _ = self._load(context, initialized=True)
        if self._revision(store, context) != expected:
            raise ProjectOpsError("air_revision_stale", {"current": self._revision(store, context)})
        preset = "preset_name" in payload
        if preset:
            path = self.presets.create_path(payload, "air", context.language)
        else:
            path = (self._workbook_path(payload) if payload.get("path") else
                    air.get_air_lyrics_path(context.project, context.language, context.name))
        overwrite = payload.get("overwrite", False)
        if type(overwrite) is not bool:
            raise ProjectOpsError("bad_params", {"field": "overwrite"})
        try:
            if preset and path.exists():
                raise ProjectOpsError("lyrics_preset_exists", {})
            air._protect_lyrics_destination(context.project, store, context.language, path)
            if path.is_file() and not overwrite:
                self._assert_active(context)
                return {"project_id": context.project_id, "language": context.language, "exists": True,
                        "path": str(path), "path_sha256": file_hash(path), "revision": expected}
            with self._write(context, payload):
                result = air.write_air_lyrics(context.project, context.language, destination=path,
                    project_name=context.name, replace=False if preset else overwrite,
                    expected_target_sha=None if preset else payload.get("expected_sha256"), remember_path=not preset)
        except ProjectOpsError:
            raise
        except FileExistsError as exc:
            if preset:
                raise ProjectOpsError("lyrics_preset_exists", {}) from exc
            raise ProjectOpsError("air_lyrics_write_failed", {"detail": str(exc)}) from exc
        except (OSError, ValueError, KeyError) as exc:
            raise ProjectOpsError("air_lyrics_write_failed", {"detail": str(exc)}) from exc
        self._assert_active(context)
        return {"project_id": context.project_id, "language": context.language, "exists": False,
                "path": result["path"], "sha256": result["sha256"],
                "backup_path": result["backup_path"], "registered": True,
                "revision": self._revision(result["store"], context)}

    def create_kill_effect(self, payload):
        context = self._context(payload)
        with self._write(context, payload, allocate_kill=True) as store:
            partition = store["languages"][context.language]
            key = next((candidate for candidate in air.KILL_EFFECT_IDS if candidate not in partition["items"]), None)
            if key is None:
                raise ProjectOpsError("land_audio_import_failed", {"detail": "最多可添加 10 条击杀音效"})
            partition["items"][key] = air.new_kill_effect(key, context.language)
            air.save_air_store(context.project, store, language=context.language, slot_ids=(key,))
            # Include the new slot after the 65 voice rows and the committed revision.
            store, status = self._load(context, initialized=True)
            snapshot = self._snapshot(context, store, status, {"limit": AIR_ROW_MAX})
        return dict(snapshot, created_item_id=key)

    def remove_kill_effect(self, payload):
        context = self._context(payload)
        key = payload.get("item_id")
        if key not in air.KILL_EFFECT_IDS:
            raise ProjectOpsError("air_item_unknown", {"item_id": key})
        with self._write(context, payload, slot=key, check_audio=True) as store:
            partition = store["languages"][context.language]
            if key not in air.kill_effect_ids(partition):
                raise ProjectOpsError("air_item_unknown", {"item_id": key})
            row = partition["items"][key]
            if row.get("pending_generated_audio"):
                raise ProjectOpsError("air_slot_changed", {"item": _projection(key, row)})
            if "expected_track" in payload:
                from voicepack_backend.audio_tracks import get_locked_track_record
                item = air.air_audio_item(row)
                track = (get_locked_track_record(context.project, item) or {}) if item else {}
                if (payload["expected_track"] != [track.get("base_id", ""), track.get("edit_revision", 0)]
                        or payload.get("expected_gain_db") != track.get("gain_db", 0)):
                    raise ProjectOpsError("air_slot_changed", {"item": _projection(key, row)})
            del partition["items"][key]
            air.save_air_store(context.project, store, language=context.language, slot_ids=(key,))
            return {"revision": self._revision(store, context)}

    def handle(self, operation, payload):
        prefix = "air.lyrics.selection."
        if operation.startswith(prefix) and operation[len(prefix):] in ("list", "preview", "open", "restore", "enter"):
            return self.lyrics_selection(payload, operation[len(prefix):])
        methods = {"air.store.ensure": self.store_ensure, "air.store.get": self.store_get,
                   "air.kill.create": self.create_kill_effect, "air.kill.remove": self.remove_kill_effect,
                   "air.text.set": self.text_set, "air.lyrics.preview": self.lyrics_preview,
                   "air.lyrics.adopt": self.lyrics_adopt, "air.lyrics.export": self.lyrics_export,
                   "air.lyrics.presets": self.lyrics_presets}
        if operation not in methods:
            raise ProjectOpsError("unknown_op", {"op": operation})
        return methods[operation](payload)
