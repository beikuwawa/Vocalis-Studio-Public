"""Activate project audio storage once and support latest-state rollback."""

import argparse
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import stat
from tempfile import mkstemp
import os
import uuid

from . import audio_state
from .air_voicepack import air_lyrics_path, merge_air_document, split_air_document
from .project_access import migration_barrier
from .project_paths import project_record, read_project_descriptor
from .storage import (_write_json_unlocked, AUDIO_TRACK_INDEX_BYTES,
                      read_audio_track_index, read_json)


_FILES = {
    "exports": "audio_exports.json",
    "tracks": "audio_tracks.json",
    "preparations": "audio_preparations.json",
    "land": "land_voicepack.json",
    "air": "air_voicepack.json",
}


def _legacy_exports(project, identity):
    from .audio_export import _raw_export_records
    value = _raw_export_records(project_record(project, "audio_exports.json"))
    if value.get("project_id") and value["project_id"] != identity:
        raise ValueError("导出登记项目 ID 不一致")
    for key, row in value["records"].items():
        if (not isinstance(row, dict) or row.get("export_key", key) != key
                or (row.get("project_id") and row["project_id"] != identity)):
            raise ValueError("导出登记归属或键不一致：" + key)
    value["pending"] = {}
    return value


def _legacy_documents(project, descriptor):
    from .air_voicepack import load_air_store
    from .land_voicepack import _empty, land_lyrics_path, split_land_document

    documents = {}
    lyrics = {}
    for namespace, name in _FILES.items():
        if namespace == "exports":
            documents[namespace] = _legacy_exports(project, descriptor["project_id"])
            continue
        path = project_record(project, name)
        if not path.exists():
            if namespace == "land" and descriptor["category"] == "land":
                document = _empty(descriptor["project_id"])
            elif namespace == "air" and descriptor["category"] == "air":
                document = load_air_store(project)
                document["project_id"] = descriptor["project_id"]
            else:
                document = None
        else:
            document = read_audio_track_index(path) if namespace == "tracks" else read_json(path)
        if document is None:
            documents[namespace] = ({"schema_version": 1, "revision": 0}
                                    if namespace in ("tracks", "preparations") else {})
        elif namespace == "land":
            lyrics[land_lyrics_path(project)], documents[namespace] = split_land_document(document)
        elif namespace == "air":
            lyrics[air_lyrics_path(project)], documents[namespace] = split_air_document(document)
        else:
            documents[namespace] = document
        for name in audio_state.COLLECTIONS[namespace]:
            if not isinstance(documents[namespace].setdefault(name, {}), dict):
                raise ValueError("项目音轨记录无法迁移：" + namespace + "." + name)
    return documents, lyrics


def _report(documents):
    return {namespace: {name: len(value[name]) for name in audio_state.COLLECTIONS[namespace]}
            for namespace, value in documents.items()}


def _merge_later_receipts(project, identity):
    """Build 120 published into JSON even when a build 119 SQLite index existed."""
    from .audio_export import _publication_lock, _register_export
    from .audio_io import file_hash
    from .product_context import file_identity
    from .project_relocation import project_path_context, resolve_project_path

    path = project_record(project, "audio_exports.json")
    if not path.is_file():
        return
    with _publication_lock(path):
        if audio_state.read_index(project, "project").get("exports_json_checked"):
            return
        incoming = _legacy_exports(project, identity)["records"]
        current = audio_state.read_index(project, "exports", keys={"records": incoming})["records"]
        context = project_path_context(project)
        verified = []
        for key, row in incoming.items():
            previous = current.get(key)
            if (not row.get("export_id") or row.get("status") != "succeeded" or row.get("preview")
                    or not row.get("audio_path") or row.get("project_id") != identity):
                continue
            if previous and (row["export_id"] == previous.get("export_id")
                             or row["export_id"] == previous.get("previous_export_id")
                             or (row.get("created_at") or "") <= (previous.get("created_at") or "")):
                continue
            # Only a demonstrably later publication can displace a SQLite receipt.
            # A copied file with matching bytes or a rewritten file with the same name is insufficient.
            target = resolve_project_path(project, row["audio_path"], _context=context)
            try:
                stamp = target.lstat()
            except FileNotFoundError:
                continue
            if (not stat.S_ISREG(stamp.st_mode) or getattr(stamp, "st_file_attributes", 0) & 0x400
                    or list(file_identity(stamp)) != row.get("published_fingerprint")
                    or file_hash(target) != row.get("export_sha256")):
                continue
            verified.append(row)
        context.verify_unchanged()
        with audio_state.transaction(project) as db:
            info = audio_state.read_document(db, "project")
            if verified:
                _register_export(project, verified)
            audio_state.write_document(db, "project", dict(info, exports_json_checked=True))


def ensure(project):
    """Only on creation or confirmed opening, never for catalog/preview reads."""
    try:
        if not audio_state.enabled(project):
            migrate(project)
            return
        with audio_state._connection(project) as db:
            info = audio_state.read_document(db, "project")
            pending = db.execute("SELECT 1 FROM audio_row WHERE namespace='exports' "
                                 "AND collection='pending' LIMIT 1").fetchone()
        if info.get("exports_version") == 1:
            if pending:
                from .audio_export import recover_exports
                recover_exports(project)
            if not info.get("exports_json_checked"):
                _merge_later_receipts(project, info["project_id"])
            return
        # An existing V1 database already owns the tracks. Only import receipts.
        with audio_state.transaction(project) as db:
            info = audio_state.read_document(db, "project")
            if "exports_version" in info:
                if info["exports_version"] != 1:
                    raise ValueError("不支持的项目导出登记版本")
                return
            value = _legacy_exports(project, info["project_id"])
            audio_state.write_document(db, "exports", value)
            audio_state.write_document(db, "project", dict(info, exports_version=1, exports_json_checked=True))
    except sqlite3.Error as exc:
        raise audio_state.AudioStateError(f"音轨数据库初始化失败：{exc}") from exc



def migrate(project):
    """Build and verify a private DB before making it authoritative."""
    project = Path(project).resolve(strict=True)
    descriptor = read_project_descriptor(project)
    if not descriptor.get("project_id"):
        from .project_paths import project_identity
        descriptor["project_id"] = project_identity(project, descriptor)
    path = audio_state.database_path(project)
    marker = audio_state.activation_path(path)
    with migration_barrier(project, "audio-sqlite-" + uuid.uuid4().hex):
        if audio_state.enabled(project):
            raise ValueError("项目音轨数据库已启用：" + str(path))
        documents, lyrics = _legacy_documents(project, descriptor)
        documents["project"] = {"project_id": descriptor["project_id"], "exports_version": 1, "exports_json_checked": True}
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = mkstemp(dir=path.parent, prefix=".audio-state-", suffix=".sqlite")
        os.close(fd)
        staged = Path(name)
        written = []
        try:
            with closing(audio_state.create_database(staged)) as db:
                db.execute("BEGIN")
                for namespace, document in documents.items():
                    audio_state.write_document(db, namespace, document)
                db.commit()
                if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise ValueError("项目音轨数据库校验失败")
                for namespace, document in documents.items():
                    if audio_state.read_document(db, namespace) != document:
                        raise ValueError("项目音轨迁移回读不一致：" + namespace)
            for destination, document in lyrics.items():
                if destination.exists():
                    raise FileExistsError("台词快照已存在，未覆盖：" + str(destination))
                _write_json_unlocked(destination, document)
                written.append(destination)
                if read_json(destination) != document:
                    raise ValueError("台词快照回读不一致：" + str(destination))
            marker.touch(exist_ok=False)
            written.append(marker)
            staged.replace(path)
        except BaseException:
            for created in reversed(written):
                created.unlink()
            raise
        finally:
            staged.unlink(missing_ok=True)
    return _report(documents)


def rollback(project):
    """Publish JSON from the newest DB state, preserving the pre-migration originals."""
    from .land_voicepack import land_lyrics_path, merge_land_document

    project = Path(project).resolve(strict=True)
    if audio_state.enabled(project):
        ensure(project)
    path = audio_state.database_path(project)
    with migration_barrier(project, "audio-json-" + uuid.uuid4().hex):
        if not audio_state.enabled(project):
            raise ValueError("项目音轨数据库尚未启用")
        documents = {namespace: audio_state.read_index(project, namespace) for namespace in _FILES}
        documents["exports"].pop("pending")
        archive = path.parent / (".audio-state-rollback-" + uuid.uuid4().hex)
        archive.mkdir()
        for namespace, merge, lyrics in (
                ("air", merge_air_document, air_lyrics_path(project)),
                ("land", merge_land_document, land_lyrics_path(project))):
            if lyrics.is_file():
                documents[namespace] = merge(read_json(lyrics), documents[namespace])
            else:
                if any(documents[namespace].get(name) for name in audio_state.COLLECTIONS[namespace]):
                    raise ValueError("缺少项目台词记录：" + str(lyrics))
                del documents[namespace]
        for namespace, document in documents.items():
            destination = project_record(project, _FILES[namespace])
            if destination.exists():
                shutil.copyfile(destination, archive / destination.name)
            _write_json_unlocked(destination, document,
                                 limit=AUDIO_TRACK_INDEX_BYTES if namespace == "tracks" else None)
            read = read_audio_track_index if namespace == "tracks" else read_json
            if read(destination) != document:
                raise ValueError("最新兼容快照回读不一致：" + str(destination))
        marker = audio_state.activation_path(path)
        marker.unlink(missing_ok=True)
        try:
            path.replace(archive / path.name)
        except OSError:
            marker.touch(exist_ok=True)
            raise
        for lyrics in (air_lyrics_path(project), land_lyrics_path(project)):
            if lyrics.is_file():
                lyrics.replace(archive / lyrics.name)
    return str(archive)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("migrate", "rollback"))
    parser.add_argument("project", type=Path)
    args = parser.parse_args()
    print((migrate if args.operation == "migrate" else rollback)(args.project))


if __name__ == "__main__":
    main()
