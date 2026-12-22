"""Project-local audio state. JSON payloads belong to individual indexed rows."""

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
from threading import local

from .project_access import project_write_scope
from .project_paths import project_record


COLLECTIONS = {
    "project": (),
    "exports": ("records", "pending"),
    "tracks": ("records", "bases", "render_cache"),
    "preparations": ("records", "requests", "candidates"),
    "land": ("slots", "sources", "undo", "retired_slots", "retired_undo"),
    "air": ("slots", "sources"),
}
FIELDS = ("owner", "task_id", "audio_id", "slot_id", "project_id", "speaker_id",
          "language", "state", "source_kind")
# For old projects with no navigation bookmark, use only the most recent
# ready track per speaker. The partial index is maintained on individual edits.
_READY_TRACK = (
    "namespace='tracks' AND collection='records' AND state='ready' "
    "AND json_extract(payload,'$.kind')='audio_track' "
    "AND json_extract(payload,'$.ready_status')='ready' "
    "AND coalesce(json_extract(payload,'$.base_id'),'')<>''"
)
_SEALED_AT = "coalesce(json_extract(payload,'$.sealed_at'),'')"
_SCHEMA = 1
_transactions = local()


class AudioStateError(OSError):
    """A live database could not be read or committed."""


def database_path(project):
    return project_record(project, "audio_tracks.json").with_name("audio_state.sqlite")


def activation_path(database):
    return database.with_suffix(".sqlite.active")


def enabled(project):
    path = database_path(project)
    try:
        path.lstat()
    except FileNotFoundError:
        try:
            activation_path(path).lstat()
        except FileNotFoundError:
            return False
    return True


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _connect(path, mode):
    db = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, isolation_level=None)
    try:
        if mode != "rwc" and db.execute("PRAGMA user_version").fetchone()[0] != _SCHEMA:
            raise sqlite3.DatabaseError("不支持的项目音轨数据库格式：" + str(path))
        return db
    except BaseException:
        db.close()
        raise


def create_database(path):
    """Initialize a private migration file before publishing it."""
    db = _connect(Path(path), "rwc")
    try:
        db.executescript(
            "CREATE TABLE audio_header (namespace TEXT PRIMARY KEY, payload TEXT NOT NULL);"
            "CREATE TABLE audio_row (namespace TEXT NOT NULL, collection TEXT NOT NULL, "
            "row_key TEXT NOT NULL, payload TEXT NOT NULL, "
            + ", ".join(name + " TEXT NOT NULL" for name in FIELDS)
            + ", PRIMARY KEY (namespace, collection, row_key)) WITHOUT ROWID;"
            + "".join(f"CREATE INDEX by_{name} ON audio_row"
                      f"(namespace, collection, {name});"
                      for name in ("owner", "task_id", "audio_id", "slot_id"))
            + "CREATE INDEX by_scope ON audio_row"
              "(namespace, collection, project_id, language, speaker_id, state);"
            + f"CREATE INDEX by_last_track ON audio_row(project_id,speaker_id,{_SEALED_AT} DESC) "
              f"WHERE {_READY_TRACK};"
            + f"PRAGMA user_version = {_SCHEMA};"
        )
        return db
    except BaseException:
        db.close()
        raise


@contextmanager
def _connection(project):
    path = database_path(project)
    active = getattr(_transactions, "connections", {}).get(path)
    if active is not None:
        yield active
        return
    db = _connect(path, "ro")
    try:
        db.execute("BEGIN")
        yield db
    finally:
        db.close()


@contextmanager
def transaction(project):
    """Nest audio writes under one SQLite commit and the existing project lease."""
    path = database_path(project)
    active = getattr(_transactions, "connections", None)
    if active is None:
        active = _transactions.connections = {}
    if path in active:
        yield active[path]
        return
    if not enabled(project):
        yield None
        return
    with project_write_scope(project):
        db = None
        try:
            db = _connect(path, "rw")
            db.execute("BEGIN IMMEDIATE")
            active[path] = db
            yield db
            db.commit()
        except sqlite3.Error as exc:
            raise AudioStateError(f"无法提交音轨数据库 {path}：{exc}") from exc
        finally:
            active.pop(path, None)
            if db is not None:
                db.close()  # Rolls back an uncommitted transaction on error.


def _selection(name, keys, owners, filters):
    conditions, params = [], []
    for column, options in (("row_key", keys), ("owner", owners)):
        if options is not None and name in options:
            values = tuple(options[name])
            if not values:
                return " AND 0", ()
            conditions.append(f"{column} IN ({','.join('?' for _ in values)})")
            params.extend(values)
    for field, value in (filters or {}).get(name, {}).items():
        if field not in FIELDS:
            raise ValueError("未知音轨索引字段：" + field)
        conditions.append(field + " = ?")
        params.append(value)
    return "".join(" AND " + clause for clause in conditions), params


def read_document(db, namespace, *, keys=None, owners=None, filters=None, latest=None):
    collections = COLLECTIONS[namespace]
    row = db.execute("SELECT payload FROM audio_header WHERE namespace = ?", (namespace,)).fetchone()
    if row is None:
        raise sqlite3.DatabaseError("项目音轨数据库缺少记录：" + namespace)
    value = json.loads(row[0])
    for name in collections:
        value[name] = {}
        if any(option is not None for option in (keys, owners, filters, latest)) and not any(
                name in (option or {}) for option in (keys, owners, filters, latest)):
            continue
        condition, params = _selection(name, keys, owners, filters)
        if name in (latest or {}):
            condition += " ORDER BY row_key DESC LIMIT ?"
            params = (*params, latest[name])
        rows = db.execute("SELECT row_key, payload FROM audio_row "
                          "WHERE namespace = ? AND collection = ?" + condition,
                          (namespace, name, *params))
        value[name].update((key, json.loads(payload)) for key, payload in rows)
    return value


def read_index(project, namespace, **selection):
    try:
        with _connection(project) as db:
            return read_document(db, namespace, **selection)
    except (sqlite3.Error, json.JSONDecodeError) as exc:
        raise AudioStateError(f"无法读取音轨数据库 {database_path(project)}：{exc}") from exc


def production_speakers(project, owner, speakers):
    """Navigation fallback. Existing databases can run the same query without a schema upgrade."""
    sql = (f"SELECT {_SEALED_AT} FROM audio_row WHERE {_READY_TRACK} "
           f"AND project_id=? AND speaker_id=? ORDER BY {_SEALED_AT} DESC LIMIT 1")
    try:
        with _connection(project) as db:
            if read_document(db, "tracks", keys={}).get("schema_version") != 1:
                raise AudioStateError("音轨登记版本无效：" + str(database_path(project)))
            last = {}
            for speaker in speakers:
                row = db.execute(sql, (owner, speaker)).fetchone()
                if row is not None:
                    last[speaker] = row[0]
            return sorted(last, key=last.get, reverse=True)
    except (sqlite3.Error, json.JSONDecodeError) as exc:
        raise AudioStateError(f"无法读取音轨数据库 {database_path(project)}：{exc}") from exc


def _indexed_values(namespace, collection, key, row):
    item = row.get("source_item") or row.get("item") or row.get("current_audio") or {}
    values = dict(item, **row)
    values["slot_id"] = (values.get("land_slot_id") or values.get("item_id")
                         or values.get("trigger_id"))
    values["state"] = values.get("state") or values.get("ready_status")
    if namespace == "preparations" and collection == "candidates" and item:
        from .audio_export import item_export_key
        values["owner"] = item_export_key(item)
    else:
        values["owner"] = key
    return tuple(str(values.get(name) or "") for name in FIELDS)


def write_document(db, namespace, value, *, changed=None, removed=None):
    collections = COLLECTIONS[namespace]
    header = {key: data for key, data in value.items() if key not in collections}
    db.execute("INSERT INTO audio_header VALUES (?, ?) ON CONFLICT(namespace) "
               "DO UPDATE SET payload=excluded.payload", (namespace, _encode(header)))
    for name in collections:
        rows = value.get(name, {})
        if changed is None:
            db.execute("DELETE FROM audio_row WHERE namespace=? AND collection=?", (namespace, name))
            selected = rows
        else:
            selected = changed.get(name, ())
        deleted = set((removed or {}).get(name, ()))
        deleted.update(key for key in selected if key not in rows)
        db.executemany("DELETE FROM audio_row WHERE namespace=? AND collection=? AND row_key=?",
                       ((namespace, name, key) for key in deleted))
        statement = "INSERT OR REPLACE INTO audio_row VALUES (" + ",".join("?" for _ in range(4 + len(FIELDS))) + ")"
        if namespace == "exports":
            statement = ("INSERT INTO audio_row VALUES (" + ",".join("?" for _ in range(4 + len(FIELDS)))
                         + ") ON CONFLICT(namespace,collection,row_key) DO UPDATE SET "
                         + ",".join(field + "=excluded." + field for field in ("payload", *FIELDS)))
        db.executemany(statement,
            ((namespace, name, key, _encode(rows[key]), *_indexed_values(namespace, name, key, rows[key]))
             for key in selected if key in rows and key not in deleted))


def write_index(project, namespace, value, *, changed=None, removed=None):
    with transaction(project) as db:
        if db is None:
            raise sqlite3.DatabaseError("项目音轨数据库尚未启用")
        write_document(db, namespace, value, changed=changed, removed=removed)
