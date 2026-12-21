"""Disk representation of the Land voicepack only; in-memory rows stay schema v1."""
import copy
import json


_VERSION = 2


def _map_records(store, convert):
    """Visit only documented audio positions; text and unrelated metadata are opaque."""
    value = dict(store)
    rows = {}
    for key, original in store["items"].items():
        row = dict(original)
        for field in ("current_audio", "pending_generated_audio"):
            if field in row and row[field] is not None:
                row[field] = convert(row[field])
        if "history" in row:
            row["history"] = [convert(entry) for entry in row["history"]]
        rows[key] = row
    value["items"] = rows
    if "sources" in store:
        value["sources"] = {key: convert(entry) for key, entry in store["sources"].items()}
    if "undo" in store:
        value["undo"] = []
        for original in store["undo"]:
            if not isinstance(original, dict) or not isinstance(original.get("items"), list):
                value["undo"].append(original)
                continue
            operation = dict(original, items=[])
            for change in original["items"]:
                if isinstance(change, dict) and change.get("before") is not None:
                    change = dict(change, before=convert(change["before"]))
                operation["items"].append(change)
            value["undo"].append(operation)
    return value


def encode(store):
    """Pool equal immutable records, keeping distinct revisions of one ID distinct."""
    if (not isinstance(store, dict) or store.get("schema_version") != 1
            or not isinstance(store.get("items"), dict)):
        return store

    audio, audio_ids, copy_origins, origin_ids = {}, {}, {}, {}

    def pool(value, table, ids, base):
        key = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        if key in ids:
            return ids[key]
        identifier = base
        if identifier in table:
            index = 2
            while "%s#%d" % (base, index) in table:
                index += 1
            identifier = "%s#%d" % (base, index)
        table[identifier] = value
        ids[key] = identifier
        return identifier

    def reference(record):
        if not isinstance(record, dict):
            raise ValueError("陆战音频记录必须是对象，原文件未修改")
        packed = dict(record)
        origin = record.get("copy_origin")
        origin_id = None
        if isinstance(origin, dict):
            origin_id = pool(origin, copy_origins, origin_ids, "copy-%d" % len(copy_origins))
            packed.pop("copy_origin")
        identifier = record.get("audio_id") or record.get("source_id") or "audio-%d" % len(audio)
        return pool([packed, origin_id], audio, audio_ids, str(identifier))

    value = _map_records(store, reference)
    if not audio:
        return store
    value.update(schema_version=_VERSION, audio_records=audio, audio_copy_origins=copy_origins)
    return value


def decode(store):
    """A v1 file needs no migration on open; v2 expands before business logic sees it."""
    if not isinstance(store, dict) or store.get("schema_version") != _VERSION:
        return store
    records, origins = store.get("audio_records"), store.get("audio_copy_origins")
    if not isinstance(records, dict) or not isinstance(origins, dict):
        raise ValueError("陆战音频记录表缺失或无效")

    def resolve(identifier):
        entry = records.get(identifier) if isinstance(identifier, str) else None
        if not isinstance(entry, list) or len(entry) != 2 or not isinstance(entry[0], dict):
            raise ValueError("陆战音频记录引用无效：%r" % (identifier,))
        record, origin_id = copy.deepcopy(entry[0]), entry[1]
        if origin_id is not None:
            origin = origins.get(origin_id) if isinstance(origin_id, str) else None
            if not isinstance(origin, dict) or "copy_origin" in record:
                raise ValueError("陆战复制来源引用无效：%r" % (origin_id,))
            record["copy_origin"] = copy.deepcopy(origin)
        return record

    try:
        value = _map_records(store, resolve)
    except (KeyError, AttributeError, TypeError) as exc:
        raise ValueError("陆战音频记录索引结构无效") from exc
    value["schema_version"] = 1
    value.pop("audio_records")
    value.pop("audio_copy_origins")
    return value
