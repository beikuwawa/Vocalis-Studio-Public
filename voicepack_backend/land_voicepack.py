"""Project-owned land slots and audited sources; no Qt, models or language store.

Generated sources keep their real inference provenance. Imported/copy/silence
sources have a separate immutable manifest and never manufacture a TaskRecord.
"""
import copy
import json
import os
import re
import shutil
import stat
import uuid
from fractions import Fraction
from pathlib import Path

from .annotations import _lock
from .air_voicepack import validate_filename
from .project_access import project_writer
from .project_paths import audio_path, owned_generated_path, project_identity, project_record, speaker_path, read_project_descriptor
from .project_relocation import audio_item_view, internal_reference, resolve_project_path
from .storage import contained_path, object_hash, read_json, safe_id, utc_now, write_json
from .audio_io import file_hash, cached_value, read_bytes
from . import compact_audio_storage as compact_audio
from . import audio_state


STORE_NAME = "land_voicepack.json"
SCHEMA_VERSION = 1
SOURCE_KINDS = ("external", "silence", "copy")
_PATH_FIELDS = ("path", "audio_path", "original_path", "request_task_path", "edit_manifest")
_SLOT_AUDIO_FIELDS = ("current_audio", "pending_generated_audio", "history", "last_error", "status", "task_diagnostics")


def land_lyrics_path(project):
    return project_record(project, STORE_NAME).with_name("land_lyrics_state.json")


def _undo_key(index):
    return f"{index:020d}"


def split_land_document(document):
    """Keep the template, text, and notes in JSON. Store mutable audio by slot/source."""
    lyrics = {key: value for key, value in document.items()
              if key not in ("sources", "undo", "retired_undo", "revision", "updated_at")}
    audio = {"revision": document["revision"], "undo_next": len(document["undo"]),
             "sources": dict(document["sources"])}
    for field, collection in (("items", "slots"), ("retired_items", "retired_slots")):
        if field not in document:
            continue
        lyrics[field] = {}
        audio[collection] = {}
        for key, row in document[field].items():
            lyrics[field][key] = {name: value for name, value in row.items() if name not in _SLOT_AUDIO_FIELDS}
            audio[collection][key] = {name: row[name] for name in _SLOT_AUDIO_FIELDS if name in row}
    for field in ("undo", "retired_undo"):
        if field in document:
            audio[field] = {_undo_key(index): value for index, value in enumerate(document[field])}
    if "updated_at" in document:
        audio["updated_at"] = document["updated_at"]
    return lyrics, audio


def merge_land_document(lyrics, audio):
    """Rebuild the historical document shape for existing callers and rollback."""
    value = dict(lyrics, revision=audio["revision"],
                 sources=audio.get("sources", {}), undo=[row for _, row in sorted(audio.get("undo", {}).items())])
    for field, collection in (("items", "slots"), ("retired_items", "retired_slots")):
        if field not in lyrics:
            continue
        slots = audio.get(collection, {})
        value[field] = {
            key: {**row, "current_audio": None, "history": [], "last_error": "",
                  "status": "pending" if row.get("ready") else "needs_text", **slots.get(key, {})}
            for key, row in lyrics[field].items()
        }
    if audio.get("retired_undo"):
        value["retired_undo"] = [row for _, row in sorted(audio["retired_undo"].items())]
    if "updated_at" in audio:
        value["updated_at"] = audio["updated_at"]
    return value


class _LandAudioView(dict):
    """Carry the undo revision used by the current operation, outside the public document."""


def _land_lyrics(project, identity, *, readonly=False):
    path = land_lyrics_path(project)
    journal = path.with_suffix(".text-rollback")
    if journal.exists():
        _recover_text(project, identity, path, journal)

    def read_lyrics():
        data = read_json(path)
        _validate_structure(merge_land_document(data, {"revision": 0}), identity)
        return data

    return cached_value(path, "land_lyrics", read_lyrics, readonly=readonly)


def _read_sql_land(project, identity, *, slot_keys=None, source_keys=None, family_id=None,
                   latest_undo=None):
    lyrics = _land_lyrics(project, identity)
    if family_id is not None:
        slot_keys = tuple(next((family["member_ids"] for family in lyrics["families"]
                                if family["family_id"] == family_id), ()))
    limited = slot_keys is not None or source_keys is not None or latest_undo is not None
    if limited:
        keys, filters, latest = {}, {}, {}
        if slot_keys is None:
            filters["slots"] = {}
        else:
            slot_keys = tuple(slot_keys)
            lyrics["items"] = {key: lyrics["items"][key] for key in slot_keys if key in lyrics["items"]}
            lyrics["order"] = [key for key in slot_keys if key in lyrics["items"]]
            keys["slots"] = slot_keys
        lyrics.pop("retired_items", None)
        if source_keys is not None:
            keys["sources"] = tuple(source_keys)
        if latest_undo:
            latest["undo"] = latest_undo
        elif latest_undo is None:
            filters["undo"] = {}
        audio = audio_state.read_index(project, "land", keys=keys, filters=filters, latest=latest)
    else:
        audio = audio_state.read_index(project, "land")
    view = _LandAudioView(merge_land_document(lyrics, audio))
    view.audio_revision = audio["revision"]
    view.undo_keys = sorted(audio["undo"])
    view.undo_next = audio.get("undo_next", len(view.undo_keys))
    return view


def _check_cancelled(cancelled):
    if cancelled and cancelled():
        raise InterruptedError("陆战音频来源操作已取消；原槽位保留")
    return False


def _project(project, project_id=None, speaker_id=None):
    root, identity, _ = _project_context(project, project_id, speaker_id)
    return root, identity


def _project_context(project, project_id, speaker_id):
    root = Path(project).resolve()
    descriptor = read_project_descriptor(root)
    if not isinstance(descriptor, dict) or descriptor.get("category") != "land":
        raise ValueError("该项目不是陆战项目")
    identity = project_identity(root, descriptor)
    if project_id is not None and identity != project_id:
        raise ValueError("陆战项目 ID 与冻结请求不一致")
    if speaker_id is not None:
        safe_id(speaker_id, "说话人 ID")
        if speaker_id not in {row.get("id") for row in descriptor.get("speakers", []) if isinstance(row, dict)}:
            raise ValueError("说话人不属于此陆战项目")
    return root, identity, descriptor


def source_guard(project):
    """Use the existing domain lock; mutations also hold project_write_scope."""
    return _lock(project_record(project, STORE_NAME))


def _text(value):
    if (not isinstance(value, str) or len(value) > 32767
            or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffd-\uffff]", value)):
        raise ValueError("陆战生成文本包含无效字符或超过长度限制")
    return value


def _slot_id(value):
    safe_id(value, "陆战条目 ID")
    if not re.fullmatch(r"[a-f0-9]{16,64}", value):
        raise ValueError("陆战条目 ID 必须为模板提供的稳定十六进制标识")
    return value


def _group_id(value):
    # Template IDs such as crew:chief_m are logical IDs, never path segments.
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9:_-]{1,160}", value):
        raise ValueError("陆战分组 ID 无效")
    return value


def _slot_identity(rows):
    fields = ("item_id", "group_id", "section", "stem", "filename", "description", "family_id")
    return object_hash([{field: row.get(field) for field in fields}
        for row in sorted(rows, key=lambda row: row["item_id"])])


def _empty(identity):
    return {"schema_version": SCHEMA_VERSION, "project_id": identity, "revision": 0,
        "initialized": False, "template": None, "groups": [], "families": [],
        "items": {}, "order": [], "sources": {}, "undo": []}


def _validate_structure(store, identity):
    if (not isinstance(store, dict) or store.get("schema_version") != SCHEMA_VERSION
            or store.get("project_id") != identity or type(store.get("revision")) is not int
            or store["revision"] < 0):
        raise ValueError("陆战项目记录版本、身份或修订无效；未重置原数据")
    if "languages" in store:
        raise ValueError("陆战记录不支持语言台词容器")
    for field, expected in (("groups", list), ("families", list), ("items", dict),
                            ("order", list), ("sources", dict), ("undo", list)):
        if not isinstance(store.get(field), expected):
            raise ValueError("陆战记录字段结构无效：" + field)
    initialized = store.get("initialized")
    if initialized is None:
        initialized = bool(store["items"] or store["order"] or store.get("template"))
        if not initialized and store["revision"] != 0:
            raise ValueError("缺少陆战初始化证明，不能把已使用空记录当作未初始化")
    if type(initialized) is not bool:
        raise ValueError("陆战初始化标记无效")
    if not initialized:
        if any(store[field] for field in ("items", "order", "groups", "sources", "undo")) or store.get("template"):
            raise ValueError("陆战初始化状态与已有数据冲突，未覆盖")
        return
    if not isinstance(store.get("template"), dict) or not store["items"] or not store["groups"]:
        raise ValueError("已初始化的陆战记录不完整，需检查原记录")
    if len(store["order"]) != len(set(store["order"])) or set(store["order"]) != set(store["items"]):
        raise ValueError("陆战条目顺序存在重复或部分缺项，未补表覆盖")
    group_ids = []
    for group in store["groups"]:
        if not isinstance(group, dict):
            raise ValueError("陆战分组记录无效")
        group_ids.append(_group_id(group.get("group_id")))
    if len(set(group_ids)) != len(group_ids):
        raise ValueError("陆战分组 ID 重复")
    for key, row in store["items"].items():
        if (not isinstance(row, dict) or _slot_id(key) != row.get("item_id")
                or row.get("group_id") not in group_ids
                or type(row.get("text_revision")) is not int or row["text_revision"] < 1
                or not isinstance(row.get("history"), list)
                or row.get("current_audio") is not None and not isinstance(row["current_audio"], dict)):
            raise ValueError("陆战条目结构或归属无效：" + str(key))
        _text(row.get("text"))
        validate_filename(row.get("filename"))
    template = store["template"]
    if (template.get("slot_identity_sha256") != _slot_identity(store["items"].values())
            or template.get("groups_sha256") != object_hash(store["groups"])
            or template.get("families_sha256") != object_hash(store["families"])):
        raise ValueError("陆战条目、分组或家族身份部分缺失／改变，未重置原数据")


def _view(project, store, audio_slots=None):
    """条目地址的读取投影：整批共用一份路径上下文。

    陆战可达 1112 个条目，每条目还要带上每条历史音频的 5 个字段。旧写法逐字段
    `resolve_project_path` 而不带上下文，每字段都重读+重解析项目描述符与迁移证明
    （与第六批 A2 的标注同病不同处）。上下文是只读快照，读完回验，语义与逐次读
    一致且更强（不会在一批里混用两份描述符/证明）。
    """
    from .project_relocation import project_path_context
    if audio_slots is None:
        value = copy.deepcopy(store)
        rows = value["items"].values()
    else:
        value = dict(store, items=dict(store["items"]))
        rows = []
        for key in audio_slots:
            row = value["items"].get(key)
            if row is not None:
                row = value["items"][key] = copy.deepcopy(row)
                rows.append(row)
    context = project_path_context(project)
    for row in rows:
        if row.get("current_audio"):
            row["current_audio"] = audio_item_view(project, row["current_audio"], _context=context)
        if row.get("pending_generated_audio"):
            row["pending_generated_audio"] = audio_item_view(project, row["pending_generated_audio"], _context=context)
        row["history"] = [audio_item_view(project, audio, _context=context) for audio in row["history"]]
    context.verify_unchanged()
    return value


def _read(project, identity, *, project_audio_paths=True, active_slots=True, include_tool_slots=False,
          audio_slots=None, slot_keys=None, source_keys=None, family_id=None, latest_undo=None):
    if audio_state.enabled(project):
        value = _read_sql_land(project, identity, slot_keys=slot_keys, source_keys=source_keys,
                               family_id=family_id, latest_undo=latest_undo)
    else:
        path = project_record(project, STORE_NAME)
        value = read_json(path) if path.is_file() else _empty(identity)
        _validate_structure(value, identity)
    if "initialized" not in value:
        value = dict(value, initialized=bool(value["items"] or value["order"] or value.get("template")))
    if active_slots and needs_land_template_upgrade(value):
        tools = read_project_descriptor(project).get("workflow") == "tools"
        if not tools or (include_tool_slots and needs_land_template_upgrade(value, tools=True)):
            if isinstance(value, _LandAudioView) and (slot_keys is not None or family_id is not None
                                                      or source_keys is not None or latest_undo is not None):
                value = _read_sql_land(project, identity)
            _extend_land_store(value, tools=tools)
    return _view(project, value, audio_slots) if project_audio_paths else value


def land_text_for(row, speaker_id, language):
    """An unscoped legacy line is the fallback until this speaker edits it."""
    return row.get("speaker_texts", {}).get(speaker_id, {}).get(language, row)


def land_source_speaker(row, language, default_speaker_id=None):
    return row.get("speaker_bindings", {}).get(language) or default_speaker_id


def resolve_land_item_speakers(parsed, config, default_speaker_id=None, *, speaker_mapping=None):
    """Resolve workbook names once. Row bindings on disk contain project IDs only."""
    if not parsed.get("has_speaker_column"):
        return None
    errors = parsed.setdefault("speaker_errors", [])
    invalid = {row["item_id"] for row in errors}
    lyrics = config.get("lyrics") or {}
    default = default_speaker_id or lyrics.get("default_speaker_id")
    speakers = config.get("speakers") or []
    ids = {speaker["id"] for speaker in speakers}
    if not default and len(speakers) == 1 and speakers[0].get("id") in ids:
        default = speakers[0]["id"]
    names = {speaker["name"]: speaker["id"] for speaker in speakers}
    names.update(lyrics.get("speaker_mapping") or {})
    names.update(speaker_mapping or {})
    assignments = parsed.get("speaker_assignments") or {}
    notes = parsed.get("notes") or {}
    omitted = set(parsed.get("omitted_item_ids", ()))
    column_items = set(parsed.get("speaker_column_item_ids", (row["item_id"] for row in parsed["items"])))
    result = {}
    for row in parsed["items"]:
        key = row["item_id"]
        if key not in column_items or key in invalid:
            continue
        name = assignments.get(key)
        if name:
            owner = names.get(name)
            if owner not in ids:
                errors.append({"item_id": key, "name": name, "filename": row["filename"],
                               "message": f"{row['filename']} 指定的说话人“{name}”不在当前项目。"})
                continue
        elif (key not in omitted and row["text"].strip()) or notes.get(key, "").strip():
            owner = default
            if owner not in ids:
                raise ValueError(f"{row['filename']} 未指定说话人，请先选择项目的默认说话人。")
        else:
            continue
        result[key] = owner
    return result


def _show_land_text(store, speaker_id, language, default_speaker_id=None, speaker_names=None):
    if not speaker_id:
        return store
    for row in store["items"].values():
        assigned = land_source_speaker(row, language, default_speaker_id)
        owner = assigned or speaker_id
        if assigned:
            row["source_speaker_id"] = assigned
            if speaker_names:
                row["source_speaker_name"] = speaker_names.get(assigned, "")
        row["note"] = row.get("speaker_notes", {}).get(owner, {}).get(language, "")
        entry = land_text_for(row, owner, language)
        if entry is row:
            continue
        row.update(text=entry["text"], text_revision=entry["text_revision"], ready=bool(entry["text"].strip()))
        current = row.get("current_audio")
        if current:
            row["status"] = ("completed" if current.get("text") == row["text"] and
                             current.get("text_revision") == row["text_revision"] else "stale")
        elif row["status"] != "failed":
            row["status"] = "pending" if row["ready"] else "needs_text"
    return store


def load_land_store(project, *, include_current_slots=False, speaker_id=None, language=None, default_speaker_id=None,
                    speaker_names=None, audio_slots=None, family_id=None):
    root, identity = _project(project)
    with source_guard(root):
        selective = audio_slots is not None or family_id is not None
        store = _read(root, identity, include_tool_slots=include_current_slots, audio_slots=audio_slots,
                      slot_keys=audio_slots, family_id=family_id, latest_undo=1 if selective else None)
        return _show_land_text(store, speaker_id, language, default_speaker_id, speaker_names)


def load_land_store_raw(project, *, include_current_slots=False, speaker_id=None, language=None,
                        default_speaker_id=None, speaker_names=None, slot_keys=None, family_id=None,
                        audio_metadata_only=False):
    """Read the authority without materialising row addresses.

    List/status projections do not consume absolute audio paths, so they must
    not pay for relocating every historical record on each refresh.
    """
    root, identity = _project(project)
    with source_guard(root):
        selective = slot_keys is not None or family_id is not None or audio_metadata_only
        store = _read(root, identity, project_audio_paths=False, include_tool_slots=include_current_slots,
                      slot_keys=slot_keys, family_id=family_id, latest_undo=1 if selective else None)
        return _show_land_text(store, speaker_id, language, default_speaker_id, speaker_names)


def _save(project, store, *, audio_slots=None, publish_track=None):
    # Targeted transactions begin with the storage view. Only their changed
    # rows need path conversion; other rows and old undo entries are untouched.
    if audio_slots is None:
        value = copy.deepcopy(store)
        rows = value["items"].values()
    else:
        value = dict(store, items=dict(store["items"]))
        rows = []
        for key in audio_slots:
            row = value["items"][key] = copy.deepcopy(value["items"][key])
            rows.append(row)
    value["updated_at"] = utc_now()
    if audio_slots is None or not isinstance(store, _LandAudioView):
        _validate_structure(value, value["project_id"])
    audios = []
    for row in rows:
        audios.extend(([row["current_audio"]] if row.get("current_audio") else [])
                      + ([row["pending_generated_audio"]] if row.get("pending_generated_audio") else []) + row["history"])
    if audio_slots is None:
        for operation in value["undo"]:
            if isinstance(operation, dict):
                audios.extend(change["before"] for change in operation.get("items", [])
                    if isinstance(change, dict) and isinstance(change.get("before"), dict))
    from .project_relocation import project_path_context
    context = project_path_context(project)
    for audio in audios:
        for field in _PATH_FIELDS:
            if audio.get(field):
                audio[field] = internal_reference(project, resolve_project_path(project, audio[field], _context=context))
    context.verify_unchanged()
    if audio_slots is not None and isinstance(store, _LandAudioView):
        # The document only contains audio for the selected slots. The shared
        # revision lease is checked by the caller before any pointer is written.
        slots = {row["item_id"]: {field: row[field] for field in _SLOT_AUDIO_FIELDS if field in row} for row in rows}
        old_keys = store.undo_keys
        retained = min(len(value["undo"]), len(old_keys))
        undo = dict(zip(old_keys, value["undo"][:retained]))
        sequence = store.undo_next
        for operation in value["undo"][retained:]:
            undo[_undo_key(sequence)] = operation
            sequence += 1
        index = {"revision": value["revision"], "updated_at": value["updated_at"], "slots": slots,
                 "undo_next": sequence, "sources": value["sources"], "undo": undo}
        changed = {"slots": slots, "sources": value["sources"], "undo": tuple(undo)[retained:]}
        removed = {"undo": old_keys[retained:]}

        def commit_sources():
            with audio_state.transaction(project):
                current = audio_state.read_index(project, "land", keys={})
                _revision(current, store.audio_revision)
                audio_state.write_index(project, "land", index, changed=changed, removed=removed)

        if publish_track is None:
            commit_sources()
        else:
            publish_track(value, commit_sources)
    elif audio_slots is None and audio_state.enabled(project):
        from .storage import write_text_atomic

        lyrics, index = split_land_document(value)
        path = land_lyrics_path(project)
        original = path.read_text(encoding="utf-8")
        replaced = False
        try:
            with audio_state.transaction(project):
                current = audio_state.read_index(project, "land", keys={})
                if isinstance(store, _LandAudioView):
                    _revision(current, store.audio_revision)
                audio_state.write_index(project, "land", index)
                write_json(path, lyrics)
                replaced = True
        except (Exception, KeyboardInterrupt):
            if replaced:
                write_text_atomic(path, original, newline="")
            raise
    else:
        write_json(project_record(project, STORE_NAME), value)
    return _view(project, value, audio_slots)


def _revision(store, expected):
    if type(expected) is not int or expected != store["revision"]:
        raise ValueError("陆战项目修订已改变，请刷新后重试；原数据未覆盖")


def _template_rows(template):
    if not isinstance(template, dict):
        raise ValueError("陆战模板必须为已验证对象")
    from .land_lyrics import validate_land_template
    validate_land_template(template)
    groups, rows, families = template.get("groups"), template.get("items"), template.get("families", [])
    if not isinstance(groups, list) or not groups or not isinstance(rows, list) or not rows or not isinstance(families, list):
        raise ValueError("陆战模板缺少分组、条目或有效家族列表")
    result, order = {}, []
    for original in rows:
        if not isinstance(original, dict):
            raise ValueError("陆战模板条目无效")
        row = copy.deepcopy(original)
        key = _slot_id(row.get("item_id"))
        if key in result:
            raise ValueError("陆战模板条目 ID 重复：" + key)
        for field in ("group_id", "section", "stem", "filename", "description", "text", "family_id"):
            if not isinstance(row.get(field), str):
                raise ValueError("陆战模板条目缺少字段：" + field)
        _text(row["text"])
        validate_filename(row["filename"])
        row.update(trigger_id=key, land_slot_id=key, text_revision=1, ready=bool(row["text"].strip()),
            status="pending" if row["text"].strip() else "needs_text", current_audio=None, history=[], last_error="")
        result[key] = row
        order.append(key)
    metadata = {key: copy.deepcopy(value) for key, value in template.items()
                if key not in ("groups", "items", "families", "notes", "speaker_assignments",
                               "speaker_roster", "speaker_errors", "speaker_column_item_ids", "has_speaker_column")}
    metadata.update(snapshot_sha256=object_hash(template), slot_identity_sha256=_slot_identity(result.values()),
        groups_sha256=object_hash(groups), families_sha256=object_hash(families))
    return metadata, copy.deepcopy(groups), copy.deepcopy(families), result, order


def needs_land_template_upgrade(store, *, tools=False):
    from .land_lyrics import LEGACY_TEMPLATE_VERSION, SEPTEMBER_TEMPLATE_VERSION, TEMPLATE_ID

    template = store.get("template") or {}
    return template.get("template_id") == TEMPLATE_ID and (
        template.get("version") == LEGACY_TEMPLATE_VERSION
        or (not tools and template.get("version") == SEPTEMBER_TEMPLATE_VERSION))


def land_store_template_state(project, *, tools=False):
    """Check the persisted template without resolving audio or taking a write lease."""
    root, identity = _project(project)
    with source_guard(root):
        store = _read(root, identity, project_audio_paths=False, active_slots=False)
        return store["initialized"], needs_land_template_upgrade(store, tools=tools)


def _extend_land_store(store, *, tools=False):
    from .land_lyrics import extend_land_template

    metadata = dict(store["template"])
    for field in ("snapshot_sha256", "slot_identity_sha256", "groups_sha256", "families_sha256"):
        metadata.pop(field, None)
    fields = ("item_id", "group_id", "section", "stem", "filename",
              "description", "text", "source_row", "family_id")
    metadata.update(groups=store["groups"], families=store["families"],
                    items=[{field: store["items"][key][field] for field in fields
                            if field in store["items"][key]} for key in store["order"]])
    metadata, groups, families, rows, order = _template_rows(extend_land_template(metadata, tools=tools))
    retired = store["items"].keys() - rows.keys()
    if retired:
        archive = store.setdefault("retired_items", {})
        for key in retired:
            archive[key] = store["items"].pop(key)
        # A batch undo may span both active and retired slots. Keep its original
        # history and offer undo only for the surviving current pointers.
        active_undo = []
        for operation in store["undo"]:
            changes = operation.get("items", [])
            remaining = [change for change in changes if change.get("item_id") not in retired]
            if len(remaining) == len(changes):
                active_undo.append(operation)
            else:
                store.setdefault("retired_undo", []).append(operation)
                if remaining:
                    active_undo.append(dict(operation, items=remaining))
        store["undo"] = active_undo
    store["items"].update((key, row) for key, row in rows.items() if key not in store["items"])
    store.update(template=metadata, groups=groups, families=families, order=order)


@project_writer("project")
def ensure_land_store(project, project_id, template=None, *, speaker_id=None, language=None, item_speakers=None):
    from .land_lyrics import extend_land_template, load_default_land_template, validate_land_template

    root, identity = _project(project, project_id, speaker_id)
    with source_guard(root):
        store = _read(root, identity, project_audio_paths=False, active_slots=False)
        tools = read_project_descriptor(root).get("workflow") == "tools"
        if store["initialized"]:
            if not needs_land_template_upgrade(store, tools=tools):
                return _view(root, store)
            _extend_land_store(store, tools=tools)
            store.update(revision=store["revision"] + 1, updated_at=utc_now())
            # Keep the original serialized audio fields, including undo/history references.
            _validate_structure(store, identity)
            if audio_state.enabled(root):
                return _save(root, store)
            write_json(project_record(root, STORE_NAME), store)
            return _view(root, store)
        if template is None:
            template = load_default_land_template(tools=tools)
        else:
            validate_land_template(template)
            template = extend_land_template(copy.deepcopy(template), tools=tools)
        metadata, groups, families, rows, order = _template_rows(template)
        if speaker_id:
            metadata.pop("omitted_item_ids", None)
            metadata.update(speaker_id=speaker_id, language=language)
            notes = template.get("notes", {})
            invalid = {error["item_id"] for error in template.get("speaker_errors", ())}
            for row in rows.values():
                if row["item_id"] in invalid:
                    row.update(text="", ready=False, status="needs_text")
                    continue
                owner = (item_speakers or {}).get(row["item_id"], speaker_id)
                if item_speakers is not None and row["item_id"] in item_speakers:
                    row.setdefault("speaker_bindings", {})[language] = owner
                if row["item_id"] in notes:
                    _set_scoped_note(row, notes[row["item_id"]], owner, language)
                if row["text"]:
                    text = row["text"]
                    row.update(text="", ready=False, status="needs_text")
                    _set_scoped_text(row, text, owner, language)
        if tools:
            # Tool projects adopt the audited trigger structure, never the
            # workbook's example/role lines as user supplied dialogue.
            for row in rows.values():
                row.update(text="", ready=False, status="needs_text")
            metadata["initial_text_policy"] = "tool_empty_v1"
        store.update(initialized=True, template=metadata, groups=groups, families=families,
            items=rows, order=order, revision=store["revision"] + 1, created_at=utc_now())
        return _save(root, store)


@project_writer("project")
def ensure_project_land_lyrics(project, config):
    """Initialize the existing slots and, if supplied at creation, the first speaker's lines."""
    from .land_lyrics import parse_land_import
    from .land_display_groups import production_groups
    root, identity = _project(project, config["project_id"])
    with source_guard(root):
        source = config.get("lyrics") or {}
        parsed = None
        if source.get("status") == "pending_parse" and source.get("source_path"):
            store = _read(root, identity, project_audio_paths=False, active_slots=False)
            if not store["initialized"]:
                parsed = parse_land_import(resolve_project_path(root, source["source_path"]),
                                           groups=production_groups(config))
        if parsed is not None:
            speaker = source.get("speaker_id") or config["speakers"][0]["id"]
            language = source.get("language") or config.get("language") or "zh"
            item_speakers = resolve_land_item_speakers(parsed, config)
            return ensure_land_store(root, identity, parsed, speaker_id=speaker, language=language,
                                     item_speakers=item_speakers)
        return ensure_land_store(root, identity)


def _set_scoped_text(row, text, speaker_id, language):
    if not isinstance(language, str) or not language.strip():
        raise ValueError("缺少当前陆战台词语种")
    previous = land_text_for(row, speaker_id, language)
    if text == previous["text"]:
        return False
    row.setdefault("speaker_texts", {}).setdefault(speaker_id, {})[language] = {
        "text": text, "text_revision": previous["text_revision"] + 1}
    return True


def _set_scoped_note(row, note, speaker_id, language):
    if not isinstance(language, str) or not language.strip():
        raise ValueError("缺少当前陆战注释语种")
    if not note.strip() or row.get("speaker_notes", {}).get(speaker_id, {}).get(language) == note:
        return False
    row.setdefault("speaker_notes", {}).setdefault(speaker_id, {})[language] = note
    return True


class LandTextConflict(ValueError):
    def __init__(self, revision, row):
        super().__init__("台词或归属已改变，请核对后重试；原数据未覆盖")
        self.revision = revision
        self.row = row


def _recover_text(project, identity, path, journal):
    """The JSON swap precedes SQLite COMMIT. Undo only our exact interrupted row."""
    with audio_state.transaction(project) as db:
        if not journal.exists():
            return
        entry = read_json(journal)
        if entry["project_id"] != identity:
            raise ValueError("未完成的台词保存与当前项目不一致")
        revision = audio_state.read_document(db, "land", keys={})["revision"]
        if revision == entry["revision"]:
            lyrics = read_json(path)
            key = _slot_id(entry["before"]["item_id"])
            if lyrics["items"][key] != entry["before"]:
                if object_hash(lyrics["items"][key]) != entry["after"]:
                    raise ValueError("台词记录已由外部更改；无法自动恢复上次保存")
                lyrics["items"][key] = entry["before"]
                _validate_structure(merge_land_document(lyrics, {"revision": 0}), identity)
                write_json(path, lyrics)
        journal.unlink()


def _save_land_text(project, lyrics, row, revision):
    """Commit a scoped text edit without reading or rewriting other audio rows."""
    from .storage import MAX_JSON_BYTES, retry_on_transient_handle, write_text_atomic

    path = land_lyrics_path(project)
    key = row["item_id"]
    updated = dict(lyrics, items={**lyrics["items"], key: row})
    # The existing lyrics file is one JSON document. Stage it before BEGIN
    # IMMEDIATE. The transient undo row is never a source for normal reads.
    data = json.dumps(updated, ensure_ascii=False, separators=(",", ":"))
    if len(data.encode("utf-8")) > MAX_JSON_BYTES:
        raise ValueError("台词文件超过读取上限，未写入更改")
    staged = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
    journal = path.with_suffix(".text-rollback")
    try:
        write_text_atomic(staged, data)
        published = staged.stat()
        with audio_state.transaction(project) as db:
            header = audio_state.read_document(db, "land", keys={})
            _revision(header, revision)
            if journal.exists():
                # A concurrent writer died between the read and this transaction.
                # Its swapped JSON may have been visible to this staged copy.
                raise ValueError("检测到未完成的台词写入，恢复后请重试")
            write_json(journal, {"project_id": lyrics["project_id"], "revision": revision,
                                 "before": lyrics["items"][key], "after": object_hash(row)})
            header.update(revision=revision + 1, updated_at=utc_now())
            audio_state.write_document(db, "land", header, changed={})
            retry_on_transient_handle(lambda: os.replace(staged, path))
    except (Exception, KeyboardInterrupt):
        if journal.exists():
            _recover_text(project, lyrics["project_id"], path, journal)
        raise
    finally:
        staged.unlink(missing_ok=True)
    # Reuse the already validated document for consecutive edits. A
    # different file identity must take the normal load/validation path.
    try:
        def committed():
            current = path.stat()
            if (not os.path.samestat(current, published) or current.st_size != published.st_size
                    or current.st_mtime_ns != published.st_mtime_ns):
                raise ValueError("台词文件已更换")
            return updated

        cached_value(path, "land_lyrics", committed, readonly=True)
    except (OSError, ValueError):
        pass  # Cache population is optional after commit.

    # COMMIT released SQLite's write lock. A different process may have
    # recovered our journal and installed its own. Only remove ours under
    # the same cross-process exclusion as the original swap.
    try:
        with audio_state.transaction(project):
            if journal.exists() and read_json(journal)["revision"] == revision:
                journal.unlink()
    except OSError:
        pass  # The advanced revision also makes recovery safe on next read.


def _edit_land_row(root, identity, config, key, text, expected, speaker_id, language, baseline):
    from .land_display_groups import display_section, production_groups

    if language != (config.get("language") or "zh"):
        raise ValueError("制作语种已切换，请重新选择台词")
    sql = audio_state.enabled(root)
    if sql:
        audio = audio_state.read_index(root, "land", keys={"slots": (key,)})
        lyrics = _land_lyrics(root, identity, readonly=True)
        revision = audio["revision"]
    else:
        lyrics = _read(root, identity, project_audio_paths=False)
        revision = lyrics["revision"]
    original = lyrics["items"].get(key)
    if original is None or display_section(original) not in production_groups(config):
        raise KeyError(key)
    default = (config.get("lyrics") or {}).get("default_speaker_id")
    names = {s["id"]: s["name"] for s in config["speakers"]}
    owner = land_source_speaker(original, language, default) or speaker_id
    if owner not in names:
        raise ValueError("绑定的说话人不属于此陆战项目")
    row = copy.deepcopy(original)

    def project_row():
        result = dict(row)
        if sql:
            result.update(audio["slots"].get(key, {}))
        return _show_land_text({"revision": revision, "items": {key: result}},
                               speaker_id, language, default, names)

    # Legacy callers must still match the whole revision. A newer revision is
    # safe only for an unchanged text owner, exact prior value and line revision.
    current = land_text_for(original, owner, language)
    actual = (current["text_revision"], current["text"],
              land_source_speaker(original, language, default) or "")
    stale = expected != revision if baseline is None else baseline != actual
    if type(expected) is not int or not 0 <= expected <= revision or stale:
        raise LandTextConflict(revision, project_row()["items"][key])
    if _set_scoped_text(row, text, owner, language):
        if sql:
            _save_land_text(root, lyrics, row, revision)
        else:
            lyrics["items"][key] = row
            lyrics["revision"] += 1
            _save(root, lyrics)
        revision += 1
    return project_row()


@project_writer("project")
def update_land_text(project, item_id, text, expected_revision, *, speaker_id=None, language=None,
                     project_id=None, row_only=False, baseline=None):
    text = _text(text)
    with source_guard(project):
        root, identity, config = _project_context(project, project_id, speaker_id)
        if row_only:
            return _edit_land_row(root, identity, config, _slot_id(item_id), text, expected_revision,
                                  speaker_id, language, baseline)
        store = _read(root, identity)
        _revision(store, expected_revision)
        row = store["items"].get(_slot_id(item_id))
        if row is None:
            raise ValueError("陆战条目不存在")
        if speaker_id:
            if _set_scoped_text(row, text, speaker_id, language):
                store["revision"] += 1
                store = _save(root, store)
            return _show_land_text(store, speaker_id, language)
        if row["text"] == text:
            return store
        row["text"] = text
        row["text_revision"] += 1
        row["ready"] = bool(text.strip())
        row["status"] = ("completed" if read_project_descriptor(root).get("workflow") == "tools"
            else "stale") if row.get("current_audio") else "pending" if row["ready"] else "needs_text"
        row["last_error"] = ""
        store["revision"] += 1
        return _save(root, store)


def _layout_identity(groups, families):
    """Compare membership, preserving the store's authoritative display order."""
    canonical_groups, canonical_families = copy.deepcopy(groups), copy.deepcopy(families)
    for group in canonical_groups:
        if "item_ids" in group:
            group["item_ids"] = sorted(group["item_ids"])
    for family in canonical_families:
        if "member_ids" in family or "stems" in family:
            family["membership"] = sorted(zip(family.pop("member_ids", []), family.pop("stems", [])))
    return object_hash({"groups": sorted(canonical_groups, key=lambda row: row["group_id"]),
        "families": sorted(canonical_families, key=lambda row: row["family_id"])})


@project_writer("project")
def adopt_land_texts(project, parsed_template, expected_revision, *, speaker_id=None, language=None,
                     item_speakers=None, keep_existing_sources=False):
    """Adopt an explicitly confirmed whole table in one CAS."""
    from .land_display_groups import display_section, production_groups
    root, identity = _project(project, speaker_id=speaker_id)
    metadata, groups, families, imported, _ = _template_rows(parsed_template)
    with source_guard(root):
        # Dialogue and notes share one atomic write. Audio references stay untouched.
        store = _read(root, identity, project_audio_paths=not speaker_id)
        _revision(store, expected_revision)
        if (not store["initialized"] or _slot_identity(imported.values()) != _slot_identity(store["items"].values())
                or _layout_identity(groups, families) != _layout_identity(store["groups"], store["families"])):
            raise ValueError("台词表的稳定条目、分组或家族与项目不一致，未采用")
        changed = []
        written, notes_written, bound = 0, 0, 0
        config = read_project_descriptor(root) if speaker_id else {}
        default = (config.get("lyrics") or {}).get("default_speaker_id")
        sections = production_groups(config) if speaker_id else ("crew", "radio")
        if item_speakers is not None and (not set(item_speakers) <= imported.keys()
                or not set(item_speakers.values()) <= {row["id"] for row in config["speakers"]}):
            raise ValueError("台词表说话人映射与当前项目不一致，请重新选择。")
        included = 0
        omitted = set(parsed_template.get("omitted_item_ids", ()))
        if speaker_id:
            metadata.pop("omitted_item_ids", None)
        notes = parsed_template.get("notes", {})
        invalid = {error["item_id"] for error in parsed_template.get("speaker_errors", ())}
        for key in store["order"]:
            row, text = store["items"][key], imported[key]["text"]
            if display_section(row) not in sections:
                continue
            included += 1
            if key in invalid:
                continue
            if speaker_id:
                owner = (item_speakers or {}).get(key, speaker_id)
                if item_speakers is None and keep_existing_sources:
                    owner = land_source_speaker(row, language, default) or speaker_id
                binding_changed = (key in (item_speakers or {}) and
                                   row.get("speaker_bindings", {}).get(language) != owner)
                if binding_changed:
                    row.setdefault("speaker_bindings", {})[language] = owner
                    bound += 1
                text_changed = key not in omitted and _set_scoped_text(row, text, owner, language)
                note_changed = key in notes and _set_scoped_note(row, notes[key], owner, language)
                if text_changed or note_changed or binding_changed:
                    changed.append(key)
                written += int(text_changed)
                notes_written += int(note_changed)
                continue
            if key in omitted or row["text"] == text:
                continue
            row.update(text=text, text_revision=row["text_revision"] + 1,
                ready=bool(text.strip()), last_error="")
            row["status"] = "stale" if row.get("current_audio") else "pending" if row["ready"] else "needs_text"
            changed.append(key)
            written += 1
        if changed:
            receipt = {"created_at": utc_now(), "template": metadata, "changed_item_ids": changed.copy()}
            if speaker_id:
                receipt.update(speaker_id=speaker_id, language=language)
            store.setdefault("text_imports", []).append(receipt)
            store["revision"] += 1
            if speaker_id:
                store["updated_at"] = utc_now()
                if audio_state.enabled(root):
                    store = _save(root, store)
                else:
                    write_json(project_record(root, STORE_NAME), store)
            else:
                store = _save(root, store)
        if speaker_id:
            store = _view(root, store)
        store["text_import_summary"] = {"changed": changed, "unchanged": included - len(changed),
            "import_counts": {**parsed_template.get("import_counts", {}), "written": written}}
        if speaker_id:
            store["text_import_summary"]["import_counts"].update(notes_written=notes_written, speakers_bound=bound)
            store["text_import_summary"]["speaker_errors"] = parsed_template.get("speaker_errors", [])
        return _show_land_text(store, speaker_id, language, default)


@project_writer("project")
def remember_land_lyrics_path(project, path, expected_revision):
    """Remember an already written/round-trip checked file; never write its bytes."""
    root, identity = _project(project)
    destination, _ = _regular_file(path)
    destination = destination.resolve()
    if destination.suffix.lower() != ".xlsx":
        raise ValueError("台词表保存位置必须是已保存的 .xlsx 文件")
    from .project_paths import protected_project_roots
    protected = [directory for directory in protected_project_roots(root) if directory != root / "台词"]
    protected.append(root / "台词" / "导入原表")
    from .tool_paths import get_tool_paths
    protected.extend(get_tool_paths().protected_directories(("tool", ".venv", "voicepack_backend", "voicepack_ui", ".git", ".codex", ".agents", ".aws")))
    if any(destination == directory.resolve() or directory.resolve() in destination.parents for directory in protected):
        raise ValueError("台词表保存位置不能指向导入原表、项目内部资源或程序组件")
    with source_guard(root):
        store = _read(root, identity)
        try:
            _revision(store, expected_revision)
        except ValueError as exc:
            raise ValueError("台词文件已保存，但保存位置偏好未更新：" + str(exc)) from exc
        descriptor = read_project_descriptor(root)
        originals = [descriptor.get("lyrics", {}).get(field) for field in ("source_path", "template_path")]
        for metadata in [store.get("template", {})] + [row.get("template", {}) for row in store.get("text_imports", [])]:
            if metadata.get("workbook_format") != "VocalisStudio.LandLyrics.Workbook":
                originals.append(metadata.get("source_path"))
        if any(value and resolve_project_path(root, value) == destination for value in originals):
            raise ValueError("不能将导入原始台词表记为覆盖保存目标，请另存为新文件")
        reference = internal_reference(root, destination)
        if store.get("lyrics_path") == reference:
            return store
        store["lyrics_path"] = reference
        store["revision"] += 1
        try:
            return _save(root, store)
        except OSError as exc:
            raise OSError("台词文件已保存，但保存位置记录写入失败：" + str(exc)) from exc


def freeze_land_item(store, item_id, overwrite=False):
    row = store.get("items", {}).get(_slot_id(item_id))
    if not store.get("initialized") or row is None:
        raise ValueError("陆战台词尚未初始化或条目不存在")
    if not row.get("ready") or not _text(row.get("text")).strip() or row.get("status") == "completed" and not overwrite:
        return None
    validate_filename(row["filename"])
    return {"item_id": item_id, "index": store["order"].index(item_id) + 1,
        "text": row["text"], "filename": row["filename"], "text_revision": row["text_revision"],
        "prior_audio_id": (row.get("current_audio") or {}).get("audio_id", ""),
        "land_slot_id": item_id, "group_id": row["group_id"], "scope": "land"}


def land_audio_item(row):
    current = row.get("current_audio")
    if not isinstance(current, dict) or not current:
        return {}
    result = copy.deepcopy(current)
    key = _slot_id(row["item_id"])
    result.update(scope="land", land_slot_id=key, trigger_id=key, item_id=key,
        filename=row["filename"], group_id=row["group_id"])
    return result


def _append_history(row, audio):
    existing = next((old for old in row["history"] if old.get("audio_id") == audio.get("audio_id")), None)
    if existing:
        if existing.get("sha256") != audio.get("sha256"):
            raise ValueError("陆战历史音频身份与摘要冲突")
        return False
    row["history"].append(copy.deepcopy(audio))
    return True


def _set_current(store, row, audio, record_undo=True):
    previous = copy.deepcopy(row.get("current_audio"))
    if previous:
        _append_history(row, previous)
    _append_history(row, audio)
    if record_undo:
        store["undo"].append({"kind": "audio", "created_at": utc_now(), "items": [{
            "item_id": row["item_id"], "before": previous, "after_audio_id": audio["audio_id"]}]})
    row.update(current_audio=copy.deepcopy(audio), status="completed", last_error="")


@project_writer("project")
def adopt_generated_result(project, request, inventory):
    """Independently verify real inference bytes, then CAS the frozen land slot."""
    if not isinstance(request, dict):
        request = request.to_dict(inventory["task_id"])
    request = copy.deepcopy(request)
    root, identity = _project(project, request.get("project_id"), request.get("speaker_id"))
    if resolve_project_path(root, request.get("project_path", "")) != root or request.get("kind") != "inference":
        raise ValueError("陆战生成请求不属于当前项目或任务类型")
    context = request.get("parameters", {}).get("land_context")
    if not isinstance(context, dict) or not isinstance(context.get("items"), list) or not context["items"]:
        raise ValueError("生成请求缺少冻结陆战条目")
    if context["items"] != request.get("parameters", {}).get("items"):
        raise ValueError("陆战上下文与实际冻结生成条目不一致")
    snapshots = {row.get("item_id"): row for row in context["items"] if isinstance(row, dict)}
    if len(snapshots) != len(context["items"]):
        raise ValueError("陆战冻结条目重复或无效")
    from .inference import validate_inference_items
    checked = validate_inference_items(request, inventory, project_root=root)
    task = safe_id(request.get("task_id"), "生成任务 ID")
    speaker = request["speaker_id"]
    from .export_settings import export_language
    language = export_language(context.get("language") or request.get("parameters", {}).get("text_lang", "zh"))
    summary = {"adopted": [], "conflicts": [], "failed": []}
    changed = False
    with source_guard(root):
        store = _read(root, identity, project_audio_paths=False, slot_keys=tuple(snapshots),
                      source_keys=(), latest_undo=1)
        default = (read_project_descriptor(root).get("lyrics") or {}).get("default_speaker_id")
        for output in checked["items"]:
            key = _slot_id(output["item_id"])
            row, frozen = store["items"].get(key), snapshots[key]
            if row is None or frozen.get("filename") != row["filename"] or frozen.get("group_id") != row["group_id"]:
                raise ValueError("陆战生成结果对应未知条目、文件名或分组")
            current = row.get("current_audio") or {}
            lyrics_language = frozen.get("lyrics_language") or context.get("language") or language
            source_speaker = frozen.get("source_speaker_id") or speaker
            current_source = row.get("speaker_bindings", {}).get(lyrics_language) or default or speaker
            lyrics = land_text_for(row, source_speaker, lyrics_language)
            # A newer desk/import candidate may be registered but not sealed yet.
            # Its predecessor is still current, so prior_audio_id alone is insufficient.
            same = (not row.get("pending_generated_audio") and current_source == source_speaker
                    and lyrics["text"] == frozen.get("text") and lyrics["text_revision"] == frozen.get("text_revision")
                    and current.get("audio_id", "") == frozen.get("prior_audio_id", ""))
            if output["status"] != "succeeded":
                if output["status"] == "failed":
                    diagnostics = row.setdefault("task_diagnostics", {})
                    if task not in diagnostics:
                        diagnostics[task] = {"status": "failed", "error": output.get("error", "生成失败"),
                            "text_revision": frozen.get("text_revision"), "created_at": utc_now()}
                        changed = True
                    if same:
                        row["last_error"] = output.get("error", "生成失败")
                        if not current:
                            row["status"] = "failed"
                    summary["failed"].append(key)
                continue
            if output.get("validated") is not True:
                raise ValueError("陆战结果尚未通过独立音频验证")
            path = owned_generated_path(root, speaker, output["audio_path"], task_id=task, language=language)
            identifier = task + "_" + key
            existing = next((old for old in [row.get("current_audio") or {}, row.get("pending_generated_audio") or {}] + row["history"]
                             if old.get("audio_id") == identifier), None)
            if existing:
                if existing.get("sha256") != output["sha256"]:
                    raise ValueError("重复生成事件的历史身份与音频 SHA 冲突")
                continue
            audio = {"audio_id": identifier, "source_kind": "generated", "scope": "land", "land_slot_id": key,
                "item_id": key, "trigger_id": key, "project_id": identity, "speaker_id": speaker, "task_id": task,
                "group_id": row["group_id"], "gsv_version": request.get("gsv_version"),
                "backend_bundle_id": request.get("backend_bundle_id", ""), "language": language,
                "lyrics_language": lyrics_language,
                "target_language": request.get("parameters", {}).get("text_lang", "all_zh"),
                "text": frozen["text"], "text_revision": frozen["text_revision"], "filename": row["filename"],
                "path": str(path), "audio_path": str(path), "sha256": output["sha256"],
                "original_path": str(path), "original_sha256": output["sha256"], "status": "succeeded",
                "created_at": utc_now(), "request_task_path": str(speaker_path(root, speaker, "tasks") / task)}
            replacing = frozen.get("replace_current_only") is True
            if frozen.get("source_speaker_id"):
                audio["source_speaker_id"] = frozen["source_speaker_id"]
            if same:
                if replacing:
                    audio.update(replace_current_only=True, replace_prior_audio_id=frozen.get("prior_audio_id", ""))
                    if "prior_track" in frozen:
                        audio["replace_prior_track"] = frozen["prior_track"]
                    if "prior_gain_db" in frozen:
                        audio["replace_prior_gain_db"] = frozen["prior_gain_db"]
                    row["pending_generated_audio"] = audio
                else:
                    _set_current(store, row, audio)
                summary["adopted"].append(key)
            else:
                audio["conflict"] = ("此槽已有待处理候选；未替换" if row.get("pending_generated_audio")
                                     else "生成期间文字或当前音频已改变；未替换")
                if not replacing:
                    _append_history(row, audio)
                summary["conflicts"].append(key)
            changed = True
        if changed:
            store["revision"] += 1
            store = _save(root, store, audio_slots=snapshots)
        store["apply_summary"] = summary
        return store


def _regular_file(path):
    path = Path(os.path.abspath(str(path)))
    for part in (path,) + tuple(path.parents):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("来源路径包含链接或重解析点，未导入")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("来源不是普通音频文件")
    return path, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def intentional_silence_info(path, expected_duration=None):
    """Decode explicit silence only; registration additionally requires 0.1 s.

    No finite LUFS, sample peak or normal-speech validation is invented. The
    optional duration lets confirmed silence clips retain their edited length.
    """
    def read():
        from .pcm_wav import read_pcm
        info, decoded = read_pcm(path)
        rate = info["sample_rate"]
        if info["channels"] not in (1, 2) or not 8000 <= rate <= 192000:
            raise ValueError("故意静音来源必须为完整非空整数 PCM WAV")
        if expected_duration is not None:
            duration = Fraction(str(expected_duration))
            if duration <= 0 or Fraction(info["frames"], rate) != duration:
                raise ValueError("故意静音来源时长必须严格为 %s 秒" % expected_duration)
        if any(decoded):
            raise ValueError("故意静音来源必须完整解码且所有采样严格为零")
        return dict(info, signal_status="intentional_silence")
    return cached_value(path, "intentional_silence:%s" % expected_duration, read)


def _source_info(path, kind, copy_origin=None, cancelled=None):
    _check_cancelled(cancelled)
    if kind == "silence":
        return intentional_silence_info(path, expected_duration=.1)
    if kind == "copy" and isinstance(copy_origin, dict) and copy_origin.get("intentional_silence") is True:
        if not copy_origin.get("land_locked_source"):
            raise ValueError("复制静音来源缺少原音轨的显式锁定证明")
        return intentional_silence_info(path)
    from .audio_processing import pcm_info, source_info
    inspect = source_info if kind == "external" else pcm_info
    result = inspect(path, cancelled=(lambda: _check_cancelled(cancelled)) if cancelled else None)
    if not 8000 <= result["sample_rate"] <= 192000 or result["channels"] not in (1, 2):
        raise ValueError("导入音频采样率或声道不支持")
    return result


def _copy_origin(project, source, metadata):
    item, track = metadata.get("source_item"), metadata.get("source_track")
    if not isinstance(item, dict) or not isinstance(track, dict):
        raise ValueError("复制来源缺少真实已就绪音轨及原条目证明")
    from .audio_tracks import validate_track_record
    validated = validate_track_record(project, track, item)
    if Path(validated["audio_path"]).resolve() != source.resolve() or file_hash(source) != validated["export_sha256"]:
        raise ValueError("复制来源不是已核验音轨的当前剪辑结果")
    if track.get("intentional_silence") is True and (item.get("scope") != "land"
            or item.get("source_kind") not in ("silence", "copy") or not track.get("land_locked_source")):
        raise ValueError("复制静音缺少明确陆战来源与已确认音轨证明")
    return {"project_id": track["project_id"], "speaker_id": track["speaker_id"],
        "item_id": item["item_id"], "track_id": track["track_id"], "base_id": track["base_id"],
        "edit_revision": track["edit_revision"], "sha256": track["export_sha256"],
        "base_sha256": track["base_sha256"],
        "processing_settings": copy.deepcopy(track["settings"]),
        "processing_identity": copy.deepcopy(track.get("processing_identity")),
        "measurement": copy.deepcopy(track.get("measurement")),
        "component": copy.deepcopy(track.get("component")),
        "manual_adjustment": copy.deepcopy(track.get("manual_adjustment")),
        "manual_parameters": copy.deepcopy(track.get("manual_parameters")),
        "manual_confirmation": copy.deepcopy(track.get("manual_confirmation")),
        "export_label": copy.deepcopy(track.get("export_label")),
        "intentional_silence": track.get("intentional_silence") is True,
        "land_locked_source": copy.deepcopy(track.get("land_locked_source"))}


def _stage_source(root, specification, cancelled=None, *, copy_cache=None):
    """Prepare private bytes before any slot in a multi-slot operation changes."""
    _check_cancelled(cancelled)
    kind = specification.get("kind")
    if kind not in SOURCE_KINDS:
        raise ValueError("不支持的陆战非生成来源类型")
    speaker_id = specification.get("speaker_id")
    _project(root, speaker_id=speaker_id)
    key = _slot_id(specification.get("slot_id"))
    metadata = specification.get("metadata")
    if metadata is not None and not isinstance(metadata, dict):
        raise ValueError("来源元数据必须为对象")
    metadata = copy.deepcopy(metadata or {})
    json.dumps(metadata, ensure_ascii=False, allow_nan=False)
    source, source_stat = _regular_file(specification.get("source_path"))
    if "completed_export" in metadata:
        if kind != "external":
            raise ValueError("已有目录成品证明仅可用于外部来源")
        from .land_audio import validate_completed_export_registration
        current_row = load_land_store(root, audio_slots=(key,))["items"].get(key)
        if current_row is None:
            raise ValueError("已有目录成品对应的槽位不存在")
        validate_completed_export_registration(root, current_row, source, speaker_id, metadata["completed_export"])
    cached = copy_cache.get(source) if copy_cache is not None and kind == "copy" else None
    proof = (metadata.get("source_item"), metadata.get("source_track"))
    reuse = cached is not None and cached[0] == proof
    copy_origin = (cached[1] if reuse else _copy_origin(root, source, metadata)) if kind == "copy" else None
    _check_cancelled(cancelled)
    source_id = uuid.uuid4().hex
    if kind in ("copy", "silence") and compact_audio.enabled(root):
        info = cached[2] if reuse else _source_info(source, kind, copy_origin, cancelled)
        # Allocation adopts the confirmed clip once into a project asset pool.
        # Each target retains its own source/base/undo identity, not another WAV.
        digest = copy_origin["sha256"] if kind == "copy" else file_hash(source)
        destination = cached[3] if reuse else compact_audio.adopt_asset(root, source, digest, cancelled)
        if not reuse and _source_info(destination, kind, copy_origin, cancelled) != info:
            raise ValueError("共享复制音频规格与已确认来源不一致")
        if kind == "copy" and copy_cache is not None and not reuse:
            copy_cache[source] = (proof, copy_origin, info, destination)
        return {"slot_id": key, "speaker_id": speaker_id, "source_id": source_id, "kind": kind,
            "source": source, "destination": destination, "manifest": None,
            "sha256": digest, "specification": info, "metadata": metadata,
            "copy_origin": copy_origin, "source_storage": compact_audio.STORAGE_MODE}
    compact_raw = compact_audio.enabled(root)
    if compact_raw:
        destination = compact_audio.land_source_path(root, speaker_id, source_id)
        directory = destination.parent
        directory.mkdir(parents=True, exist_ok=True)
        temporary = directory / ("." + source_id + ".source-copy.tmp")
    else:
        directory = contained_path(root, audio_path(root, speaker_id, "zh", "generated") / source_id)
        directory.mkdir(parents=True, exist_ok=False)
        temporary, destination = directory / ".source-copy.tmp", directory / "source.wav"
    from .land_audio import freeze_source_audio
    try:
        frozen = freeze_source_audio(root, source, destination, kind=kind,
            copy_origin=copy_origin, cancelled=cancelled)
    except BaseException:
        if not compact_raw:
            # The directory was just created by this call (exist_ok=False), so
            # a failed copy may remove its own container again.
            try:
                for child in directory.iterdir():
                    child.unlink(missing_ok=True)
                directory.rmdir()
            except OSError:
                pass
        raise
    if "completed_export" in metadata:
        validate_completed_export_registration(root, current_row, source, speaker_id, metadata["completed_export"])
        metadata["completed_export"]["source_sha256"] = frozen["sha256"]
    if metadata.get("reprocess_source_sha256") and frozen["sha256"] != metadata["reprocess_source_sha256"]:
        raise ValueError("未处理的导入副本已改变，未采用新版本或累计加工处理结果")
    return {"slot_id": key, "speaker_id": speaker_id, "source_id": source_id, "kind": kind,
        **frozen, "manifest": None if compact_raw else directory / "source.json",
        "metadata": metadata, "copy_origin": copy_origin,
        **({"source_storage": compact_audio.LAND_RAW_MODE} if compact_raw else {})}


def _cleanup_key(root, value):
    """Compare a stored reference and a staged path without trusting either form."""
    path = Path(value)
    if not path.is_absolute():
        path = resolve_project_path(root, path)
    return os.path.normcase(str(Path(path).resolve()))


def _discard_staged_sources(root, staged, *, air=False):
    """Compensating cleanup for a source transaction that never committed.

    Only bytes this batch itself created may disappear: the legacy private
    per-source directory and the flat import cache are named after a fresh
    ``source_id``.  The content-addressed adoption pool
    (``source_storage == compact_audio.STORAGE_MODE``) is shared by every slot
    that adopted the same bytes, so it is never deleted here even when no
    record references it yet.  Anything a committed store record still points
    at is equally untouchable.
    """
    if not staged:
        return
    referenced = set()
    try:
        if audio_state.enabled(root):
            keys = [item["source_id"] for item in staged]
            sources = audio_state.read_index(root, "air" if air else "land", keys={"sources": keys})["sources"]
        elif air:
            from .air_voicepack import load_air_store
            sources = load_air_store(root).get("audio_sources") or {}
        else:
            sources = load_land_store(root).get("sources") or {}
        for record in sources.values():
            if not isinstance(record, dict):
                continue
            for field in ("audio_path", "path", "original_path"):
                if record.get(field):
                    try:
                        referenced.add(_cleanup_key(root, record[field]))
                    except (OSError, ValueError):
                        pass
    except Exception:
        # An unreadable store cannot prove the copy is unreferenced: keep it.
        return
    for prepared in staged:
        destination = prepared.get("destination")
        if destination is None or prepared.get("source_storage") == compact_audio.STORAGE_MODE:
            continue
        try:
            destination = Path(destination)
            if _cleanup_key(root, destination) in referenced:
                continue
            destination.unlink(missing_ok=True)
        except (OSError, ValueError):
            continue
        directory = destination.parent
        if directory.name != prepared["source_id"]:
            continue  # shared flat cache folder; leave it for the cache planner
        try:
            directory.rmdir()
        except OSError:
            pass


@project_writer("project")
def register_land_sources(project, specs, expected_revision, cancelled=None, *, replace_current_only=False,
                          locked_track_settings=None, ffmpeg_path=None):
    """Freeze all bytes first, then one CAS/write and one multi-slot undo."""
    _check_cancelled(cancelled)
    root, identity = _project(project)
    if not isinstance(specs, list) or not specs or any(not isinstance(spec, dict) for spec in specs):
        raise ValueError("陆战来源事务必须包含明确的条目列表")
    specs = copy.deepcopy(specs)
    if replace_current_only and any(not (spec.get("metadata") or {}).get("completed_export") for spec in specs):
        raise ValueError("Current-only directory import requires exact completion proof")
    keys = [_slot_id(spec.get("slot_id")) for spec in specs]
    if len(keys) != len(set(keys)):
        raise ValueError("同一来源事务不能重复替换一个陆战条目")
    with source_guard(root):
        store = _read(root, identity, project_audio_paths=False, slot_keys=keys, source_keys=(), latest_undo=0)
        _revision(store, expected_revision)
        if any(key not in store["items"] for key in keys):
            raise ValueError("陆战来源对应的条目不存在")
    staged, copy_cache = [], {}
    try:
        for spec in specs:
            staged.append(_stage_source(root, spec, cancelled, copy_cache=copy_cache))
        return _commit_staged_sources(root, identity, staged, expected_revision, cancelled,
                                      replace_current_only=replace_current_only,
                                      locked_track_settings=locked_track_settings, ffmpeg_path=ffmpeg_path)
    except BaseException:
        # Failures after the copies exist must not leave unreferenced bytes.
        _discard_staged_sources(root, staged)
        raise


def track_version(track):
    """Clip and fader changes do not advance the land document revision."""
    return (track.get("base_id"), track.get("edit_revision"), track.get("export_sha256"), track.get("gain_db", 0))


def _commit_staged_sources(root, identity, staged, expected_revision, cancelled, *, replace_current_only=False,
                           desk_registration=None, locked_track_settings=None, ffmpeg_path=None):
    """Commit metadata for already staged bytes; caller owns byte cleanup."""
    from .export_settings import export_language
    with source_guard(root):
        _check_cancelled(cancelled)
        migrated = audio_state.enabled(root)
        keys = tuple(row["slot_id"] for row in staged)
        audio_slots = keys if migrated or (
            len(staged) == 1 and staged[0]["kind"] == "external"
            and desk_registration is None and not replace_current_only) else None
        store = _read(root, identity, project_audio_paths=audio_slots is None,
                      slot_keys=keys, source_keys=(), latest_undo=1)
        _revision(store, expected_revision)
        records = []
        config = read_project_descriptor(root)
        lyrics_language = config.get("language") or "zh"
        default_speaker = (config.get("lyrics") or {}).get("default_speaker_id")
        checked_assets = set()
        for prepared in staged:
            _check_cancelled(cancelled)
            key, source_id = prepared["slot_id"], prepared["source_id"]
            row = store["items"][key]
            # Even an untouched empty slot may have a project-level lyrics
            # binding. It is independent of who owns the imported WAV.
            source_speaker = land_source_speaker(row, lyrics_language, default_speaker)
            lyrics = land_text_for(row, source_speaker or prepared["speaker_id"], lyrics_language)
            target_language = prepared["metadata"].get("target_language") or prepared["metadata"].get("language") or "all_zh"
            if not isinstance(target_language, str) or not target_language.strip() or "\x00" in target_language:
                raise ValueError("来源生成语言参数无效")
            destination = internal_reference(root, prepared["destination"])
            proof = (destination, prepared["sha256"], prepared["kind"], object_hash(prepared["specification"]))
            if proof not in checked_assets:
                _regular_file(prepared["destination"])
                if (file_hash(prepared["destination"]) != prepared["sha256"]
                        or _source_info(prepared["destination"], prepared["kind"], prepared["copy_origin"], cancelled) != prepared["specification"]):
                    raise ValueError("暂存音频在提交前已改变，整批未采用")
                checked_assets.add(proof)
            record = {"schema_version": 1, "source_id": source_id, "source_kind": prepared["kind"], "kind": prepared["kind"],
                "audio_id": source_id, "scope": "land", "land_slot_id": key, "item_id": key, "trigger_id": key,
                "project_id": identity, "speaker_id": prepared["speaker_id"], "task_id": source_id,
                "group_id": row["group_id"], "text": lyrics["text"], "text_revision": lyrics["text_revision"],
                "filename": row["filename"], "language": export_language(target_language), "target_language": target_language,
                "audio_path": destination, "path": destination, "original_path": destination,
                "sha256": prepared["sha256"], "original_sha256": prepared["sha256"],
                "manifest_path": internal_reference(root, prepared["manifest"]) if prepared["manifest"] is not None else "",
                "specification": prepared["specification"],
                "status": "succeeded", "created_at": utc_now(), "external_source_path": str(prepared["source"]),
                "copy_origin": prepared["copy_origin"]}
            record.update(lyrics_language=lyrics_language, source_speaker_id=source_speaker or "")
            if "completed_export" in prepared["metadata"]:
                record["metadata"] = {"completed_export": copy.deepcopy(prepared["metadata"]["completed_export"])}
            if desk_registration is not None:
                record.setdefault("metadata", {})["desk_edit"] = desk_registration.proof(
                    prepared, identity, key, prepared["speaker_id"])
            if prepared["metadata"].get("completion_observed"):
                # A read-only watcher observation is not adoption/processing
                # proof. Keep it only to prevent an unchanged old export from
                # replacing an explicitly imported source after reopening.
                record.setdefault("metadata", {})["completion_observed"] = copy.deepcopy(
                    prepared["metadata"]["completion_observed"])
            replacement = prepared["metadata"].get("external_track_replacement")
            if replacement:
                current = row.get("current_audio") or {}
                if current.get("audio_id") != replacement["audio_id"]:
                    raise ValueError("导入期间原音轨已更换，未写入新来源")
                record.update(replace_current_only=True, replace_prior_audio_id=replacement["audio_id"],
                              replace_prior_track=replacement["track"], replace_prior_gain_db=replacement["gain"],
                              preserve_prior_audio=True)
                record.setdefault("metadata", {})["external_track_replacement"] = True
            if prepared.get("source_storage"):
                record["source_storage"] = prepared["source_storage"]
            else:
                write_json(prepared["manifest"], record)
                if read_json(prepared["manifest"]) != record:
                    raise ValueError("来源清单写入后核验失败")
            records.append(record)
        _check_cancelled(cancelled)
        changes = []
        for record in records:
            row = store["items"][record["land_slot_id"]]
            store["sources"][record["source_id"]] = copy.deepcopy(record)
            if (record.get("metadata") or {}).get("external_track_replacement"):
                row["pending_generated_audio"] = copy.deepcopy(record)
                continue
            changes.append({"item_id": row["item_id"], "before": copy.deepcopy(row.get("current_audio")),
                "after_audio_id": record["audio_id"]})
            if desk_registration is not None:
                desk_registration.stage(row, record)
            elif replace_current_only:
                row.update(current_audio=copy.deepcopy(record), status="completed", last_error="")
            else:
                _set_current(store, row, record, record_undo=False)
        if changes and not replace_current_only and desk_registration is None:
            store["undo"].append({"kind": "audio", "created_at": utc_now(), "items": changes})
        store["revision"] += 1
        _check_cancelled(cancelled)
        if locked_track_settings is None:
            return _save(root, store, audio_slots=audio_slots)

        from .audio_export import item_export_key
        from .land_audio import adopt_locked_land_copies

        frozen_tracks = {}
        for prepared in staged:
            metadata = prepared["metadata"]
            if prepared["kind"] == "copy":
                frozen_tracks[item_export_key(metadata["source_item"])] = track_version(metadata["source_track"])
            if metadata.get("prior_track"):
                frozen_tracks[item_export_key({"scope": "land", "item_id": prepared["slot_id"]})] = metadata["prior_track"]

        def publish_tracks(value, commit_sources):
            def commit_checked_sources():
                if frozen_tracks:
                    index = audio_state.read_index(root, "tracks", keys={"records": frozen_tracks})
                    for key, version in frozen_tracks.items():
                        if track_version(index["records"].get(key, {})) != version:
                            raise ValueError("确认后来源或目标音轨版本已改变，请重新预览")
                commit_sources()

            records = adopt_locked_land_copies(root, [land_audio_item(value["items"][key]) for key in keys],
                                              locked_track_settings, ffmpeg_path, cancelled,
                                              source_snapshot=value, commit_sources=commit_checked_sources)
            store.committed_tracks = records

        published = _save(root, store, audio_slots=audio_slots, publish_track=publish_tracks)
        published["committed_tracks"] = store.committed_tracks
        return published


def register_land_source(project, slot_id, source_path, kind, speaker_id, expected_revision, metadata=None, cancelled=None,
                         *, replace_current_only=False):
    return register_land_sources(project, [{"slot_id": slot_id, "source_path": source_path, "kind": kind,
        "speaker_id": speaker_id, "metadata": metadata}], expected_revision, cancelled=cancelled,
        replace_current_only=replace_current_only)


def candidate_lyrics(row, candidate, config):
    """Resolve only the registered candidate, never an IPC-supplied source kind."""
    language = candidate.get("lyrics_language") or candidate["language"]
    assigned = land_source_speaker(row, language, (config.get("lyrics") or {}).get("default_speaker_id"))
    frozen = candidate.get("source_speaker_id")
    if (candidate.get("source_kind") in SOURCE_KINDS and candidate.get("source_id")
            and candidate["source_id"] == candidate["audio_id"] == candidate["task_id"]):
        # Older manual entries omitted the binding on blank lines. New entries
        # explicitly freeze even the absence of a binding.
        if "source_speaker_id" in candidate and (assigned or "") != frozen:
            raise ValueError("目标槽位的台词绑定已改变，请重新确认；已保留当前音轨。")
        owner = assigned or candidate["speaker_id"]
    else:
        owner = frozen or candidate["speaker_id"]
        if (assigned or candidate["speaker_id"]) != owner:
            raise ValueError("台词来源已改变，生成结果未替换当前音轨")
    return land_text_for(row, owner, language)


def check_land_current_source(project, item, source=None, expected_sha=None, *, _snapshot=None, _undo=False, _preview=False):
    key = _slot_id(item.get("land_slot_id") or item.get("item_id"))
    with source_guard(project):
        root, identity, config = _project_context(project, item.get("project_id"), item.get("speaker_id"))
        store = _snapshot if _snapshot is not None else _read(
            root, identity, project_audio_paths=False, slot_keys=(key,), source_keys=(), latest_undo=0)
        row = store["items"].get(key)
        current = (row or {}).get("current_audio") or {}
        candidate = (row or {}).get("pending_generated_audio") or {}
        if (not _preview and item.get("replace_current_only") and candidate.get("audio_id") == item.get("audio_id")
                and candidate.get("replace_prior_audio_id", "") == current.get("audio_id", "")):
            current = candidate
        # Undo restores an already validated historical recording, never its
        # former text. Normal publishing must still match the current lyrics.
        historical = (_undo and _snapshot is not None and current is not candidate
                      and current.get("source_kind") in SOURCE_KINDS
                      and any(old.get("audio_id") == current.get("audio_id")
                              and old.get("sha256") == current.get("sha256")
                              for old in (row or {}).get("history", ())))
        tool_external = (config.get("workflow") == "tools"
            and current.get("source_kind") in SOURCE_KINDS)
        lyrics_language = current.get("lyrics_language") or item.get("language")
        source_speaker = current.get("source_speaker_id") or item.get("speaker_id")
        lyrics = (candidate_lyrics(row, candidate, config) if candidate and current is candidate
                  else land_text_for(row or {}, source_speaker, lyrics_language))
        if (not row or item.get("scope") != "land" or item.get("trigger_id") != key
                or current.get("audio_id") != item.get("audio_id")
                or current.get("sha256") != item.get("sha256")
                or current.get("speaker_id") != item.get("speaker_id")
                or current.get("task_id") != item.get("task_id")
                or current.get("text_revision") != item.get("text_revision") or current.get("text") != item.get("text")
                or (not _preview and not historical and not tool_external and (lyrics["text_revision"] != item.get("text_revision") or lyrics["text"] != item.get("text")))):
            raise ValueError("陆战当前音频或文字修订已改变，旧结果不可覆盖")
        path = resolve_project_path(root, current.get("audio_path") or current.get("path", ""))
        if source is not None and resolve_project_path(root, source) != path:
            raise ValueError("陆战当前音频路径与操作来源不一致")
        if expected_sha is not None and expected_sha != current.get("sha256"):
            raise ValueError("陆战当前音频 SHA 与冻结来源不一致")
    return True


def validate_land_source(project, item, source, project_id, speaker_id, source_id, *, _snapshot=None,
                         _checked_files=None, _undo=False, _preview=False):
    root, identity = _project(project, project_id, speaker_id)
    source_id = safe_id(source_id, "来源 ID")
    with source_guard(root):
        store = _snapshot if _snapshot is not None else _read(
            root, identity, project_audio_paths=False,
            slot_keys=(item["land_slot_id"],), source_keys=(source_id,), latest_undo=0)
        record = store["sources"].get(source_id)
        if not record or record.get("source_kind") not in SOURCE_KINDS:
            raise ValueError("非生成音频来源清单缺失或类型无效")
        if item.get("source_id") != source_id:
            raise ValueError("条目来源 ID 与冻结来源不一致")
        fields = {"source_id": source_id, "project_id": identity, "speaker_id": speaker_id,
            "scope": "land", "land_slot_id": item.get("land_slot_id"), "task_id": source_id,
            "audio_id": item.get("audio_id"), "item_id": item.get("item_id"), "sha256": item.get("sha256"),
            "source_kind": item.get("source_kind"), "text_revision": item.get("text_revision"),
            "text": item.get("text"), "filename": item.get("filename")}
        if any(record.get(field) != value for field, value in fields.items()):
            raise ValueError("陆战来源清单与条目归属不一致")
        mode = record.get("source_storage")
        if mode is not None and (mode not in (compact_audio.STORAGE_MODE, compact_audio.LAND_RAW_MODE)
                or not compact_audio.enabled(root)):
            raise ValueError("陆战来源存储版本未知或与项目不兼容")
        if record.get("source_storage") == compact_audio.STORAGE_MODE:
            origin = record.get("copy_origin")
            if (record["source_kind"] not in ("copy", "silence") or item.get("source_storage") != compact_audio.STORAGE_MODE
                    or record.get("manifest_path") or
                    (record["source_kind"] == "copy" and (not isinstance(origin, dict)
                        or origin.get("sha256") != record["sha256"] or origin.get("project_id") != identity))
                    or (record["source_kind"] == "silence" and origin is not None)):
                raise ValueError("陆战共享资产缺少明确的复制来源证明")
            path = compact_audio.asset_path(root, record["sha256"])
            if (resolve_project_path(root, source) != path
                    or resolve_project_path(root, record["audio_path"]) != path):
                raise ValueError("陆战共享资产不是登记的内容地址")
            proof = (path, record["sha256"], record["source_kind"], object_hash(record["specification"]))
            if _checked_files is None or proof not in _checked_files:
                compact_audio.regular_file(path)
                if (file_hash(path) != record["sha256"]
                        or _source_info(path, record["source_kind"], record["copy_origin"]) != record["specification"]):
                    raise ValueError("陆战共享资产内容或规格已改变")
                if _checked_files is not None:
                    _checked_files.add(proof)
            # The source registry is the sole authority in this format. Old
            # source.json files remain required only for the historical layout.
            check_land_current_source(root, item, path, record["sha256"], _snapshot=store, _undo=_undo, _preview=_preview)
            return copy.deepcopy(record)
        if record.get("source_storage") == compact_audio.LAND_RAW_MODE:
            path = compact_audio.land_source_path(root, speaker_id, source_id)
            if (record["source_kind"] != "external" or item.get("source_storage") != compact_audio.LAND_RAW_MODE
                    or record.get("manifest_path") or resolve_project_path(root, source) != path
                    or resolve_project_path(root, record["audio_path"]) != path):
                raise ValueError("陆战导入缓存与登记来源不一致")
            if path.is_file():
                _regular_file(path)
                if (file_hash(path) != record["sha256"]
                        or _source_info(path, "external") != record["specification"]):
                    raise ValueError("陆战导入缓存内容或规格已改变")
            else:
                from .audio_tracks import validate_adopted_land_source
                validate_adopted_land_source(root, record)
            check_land_current_source(root, item, path, record["sha256"], _snapshot=store, _undo=_undo, _preview=_preview)
            return copy.deepcopy(record)
        directory = audio_path(root, speaker_id, "zh", "generated") / source_id
        path = resolve_project_path(root, source)
        manifest = resolve_project_path(root, record["manifest_path"])
        # Historical immutable manifests may have a precisely verified compact
        # file mapping. Resolve the exact known names, never a broad flat root.
        expected_path = resolve_project_path(root, (directory / "source.wav").relative_to(root).as_posix())
        expected_manifest = resolve_project_path(root, (directory / "source.json").relative_to(root).as_posix())
        if path != expected_path or manifest != expected_manifest:
            raise ValueError("陆战来源不是受管副本或固定清单")
        _regular_file(path)
        _regular_file(manifest)
        if (resolve_project_path(root, record["audio_path"]) != path or read_json(manifest) != record
                or file_hash(path) != record["sha256"]
                or _source_info(path, record["source_kind"], record.get("copy_origin")) != record["specification"]):
            raise ValueError("陆战来源文件或清单已改变，未继续处理")
        check_land_current_source(root, item, path, record["sha256"], _snapshot=store, _undo=_undo, _preview=_preview)
        return copy.deepcopy(record)


@project_writer("project")
def undo_current_audio(project, expected_revision):
    """Restore only the latest current-pointer transaction, retaining all bytes."""
    root, identity = _project(project)
    with source_guard(root):
        migrated = audio_state.enabled(root)
        if migrated:
            store = _read(root, identity, project_audio_paths=False, slot_keys=(), source_keys=(), latest_undo=1)
        else:
            store = _read(root, identity)
        _revision(store, expected_revision)
        if not store["undo"]:
            return store
        operation = store["undo"][-1]
        if not isinstance(operation, dict) or operation.get("kind") != "audio" or not isinstance(operation.get("items"), list):
            raise ValueError("陆战撤销记录无效")
        keys = tuple(change["item_id"] for change in operation["items"])
        if migrated:
            prior_sources = [(change.get("before") or {}).get("source_id") for change in operation["items"]]
            store = _read(root, identity, project_audio_paths=False, slot_keys=keys,
                          source_keys=[key for key in prior_sources if key], latest_undo=1)
            _revision(store, expected_revision)
        for change in operation["items"]:
            row = store["items"].get(change.get("item_id"))
            if not row or (row.get("current_audio") or {}).get("audio_id") != change.get("after_audio_id"):
                raise ValueError("当前音频已改变，不能应用旧撤销记录")
        for change in operation["items"]:
            row = store["items"][change["item_id"]]
            previous = copy.deepcopy(change.get("before"))
            row["current_audio"] = previous
            if previous:
                lyrics = land_text_for(row, previous.get("source_speaker_id") or previous["speaker_id"],
                                       previous.get("lyrics_language") or previous["language"])
                matches = (previous.get("text") == lyrics["text"]
                           and previous.get("text_revision") == lyrics["text_revision"])
                row["status"] = "completed" if matches else "stale"
            else:
                row["status"] = "pending" if row["ready"] else "needs_text"
            row["last_error"] = ""
        store["undo"].pop()
        store["revision"] += 1
        if migrated:
            from .audio_tracks import restore_land_tracks

            restored_tracks = {}

            def publish_tracks(value, commit_sources):
                restored = restore_land_tracks(root, {key: land_audio_item(value["items"][key]) for key in keys},
                                               source_snapshot=value, commit_sources=commit_sources)
                restored_tracks.update(restored)

            saved = _save(root, store, audio_slots=keys, publish_track=publish_tracks)
            saved["committed_tracks"] = list(restored_tracks.values())
            return saved
        return _save(root, store)
