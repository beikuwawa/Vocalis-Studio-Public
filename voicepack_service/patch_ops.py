"""Voice pack updates use their own small per-project mapping database.

The child production project owns audio, speakers and packaging via their normal
stores. Only user-approved correspondences and index metadata belong here.
"""
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import threading
import uuid

from voicepack_backend.project_store import ProjectDraft, ProjectStore, validate_project_name
from voicepack_service.project_ops import ProjectOpsError
from voicepack_service.tools_job import JobRunner


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _stamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _directory(base, key):
    if not isinstance(key, str) or uuid.UUID(key).hex != key:
        raise ValueError("更新项目标识无效。")
    folder = base / key
    if not folder.is_dir() or folder.resolve().parent != base.resolve():
        raise ValueError("找不到更新项目目录。")
    return folder


def _read(db):
    return json.loads(db.execute("SELECT settings FROM project").fetchone()[0])


def _save(db, settings):
    db.execute("UPDATE project SET settings=?", (_encoded(settings),))


def _summary(folder, settings):
    return {"id": folder.name, "name": settings["name"], "path": str(folder),
            "category": settings.get("category", ""), "stage": settings["stage"],
            "opened": settings["opened"]}


def _connect(folder):
    database = folder / "update.sqlite"
    return sqlite3.connect(database.as_uri() + "?mode=rw", uri=True)


def _create(base, name):
    name = validate_project_name(name, base)
    folder = base / uuid.uuid4().hex
    folder.mkdir(parents=True)
    settings = {"name": name, "opened": _stamp(), "stage": 1}
    with closing(sqlite3.connect(folder / "update.sqlite")) as db, db:
        db.executescript("""
            CREATE TABLE project(settings TEXT NOT NULL);
            CREATE TABLE audio(path TEXT PRIMARY KEY, size INTEGER, mtime_ns INTEGER);
            CREATE TABLE target(id TEXT PRIMARY KEY, pos INTEGER, data TEXT NOT NULL,
                                manual TEXT, silence TEXT);
        """)
        db.execute("INSERT INTO project VALUES (?)", (_encoded(settings),))
    return {**_summary(folder, settings), "rows": [], "files": []}


def _list(base):
    items, errors = [], []
    if base.exists():
        for path in base.glob("*/update.sqlite"):
            try:
                folder = _directory(base, path.parent.name)
                with closing(_connect(folder)) as db:
                    items.append(_summary(folder, _read(db)))
            except (ValueError, OSError, sqlite3.Error, KeyError, TypeError) as exc:
                errors.append(f"{path.parent.name}  {exc}")
    return {"projects": sorted(items, key=lambda p: p["opened"], reverse=True),
            "warning": "\n".join(errors)}


def _working_project(folder, settings):
    from voicepack_backend.project_paths import read_project_descriptor
    project = folder / settings["name"]
    if project.resolve().parent != folder.resolve():
        raise ValueError("制作项目不在本更新目录中。")
    if settings.get("work_id"):
        config = read_project_descriptor(project)
        if config["project_id"] != settings["work_id"]:
            raise ValueError("制作目录的项目身份已变化，未写入该项目。")
        if (config["category"] != settings["category"] or config["language"] != settings["language"]
                or (config["category"] == "land" and config.get("land_production_groups") != settings["groups"])):
            raise ValueError("制作项目的类型、语种或范围与本次更新不符。")
    return project


def _init_work(folder, settings):
    from voicepack_backend import audio_state_migration
    from voicepack_backend.project_paths import read_project_descriptor, project_descriptor_path
    from voicepack_backend.project_access import project_write_scope
    from voicepack_backend.storage import write_json
    from voicepack_backend.land_voicepack import ensure_project_land_lyrics
    from voicepack_backend.air_voicepack import ensure_air_language

    root = _working_project(folder, settings)
    if settings.get("work_id"):
        audio_state_migration.ensure(root)
        return
    if not root.exists():
        ProjectStore().create_project(ProjectDraft(name=settings["name"], parent_dir=folder,
            language=settings["language"], category=settings["category"],
            speakers=settings["speakers"], lyrics_mode="later"))
    config = read_project_descriptor(root)
    if (config["category"] != settings["category"] or config["language"] != settings["language"]
            or [s["name"] for s in config["speakers"]] != settings["speakers"]):
        raise ValueError("当前音轨、语种和说话人已归属本项目。如需更换制作类型，请另建更新项目。")
    if config["category"] == "land" and config.get("land_production_groups") != settings["groups"]:
        with project_write_scope(root):
            config["land_production_groups"] = settings["groups"]
            write_json(project_descriptor_path(root), config)
    audio_state_migration.ensure(root)
    if config["category"] == "air":
        ensure_air_language(root, settings["language"], config["project_id"])
    else:
        ensure_project_land_lyrics(root, config)
    settings["work_id"] = config["project_id"]


def _index(db, folder, settings, data, cancelled, before_commit):
    from voicepack_backend.air_voicepack import ENABLED_LANGUAGES
    from voicepack_backend.patch_index import build_index
    from voicepack_backend.patch_fmod import ProjectIndex, read_cache, add_land_slots
    from voicepack_backend.land_display_groups import production_groups

    engine_only = bool(data.get("engineOnly"))
    if engine_only:
        if not settings.get("work_id"):
            raise ValueError("请先完成第一次核对。")
        data = settings
    category, language = data["category"], data["language"]
    languages = ENABLED_LANGUAGES if category == "air" else ("zh", "jp", "en")
    if category not in ("air", "land") or language not in languages:
        raise ValueError("请选择空战或陆战和制作语种。")
    groups = list(production_groups({"land_production_groups": data["groups"]})) if category == "land" else []
    speakers = [name.strip() for name in data.get("speakers", []) if name.strip()] or ["默认"]
    audio, fspro = (Path(data[key].strip().strip('"')) for key in ("audioDir", "fspro"))
    if not audio.is_absolute() or not fspro.is_absolute():
        raise ValueError("请填写旧音频目录与新版 .fspro 的完整路径。")
    audio, fspro = audio.resolve(strict=True), fspro.resolve(strict=True)
    if not audio.is_dir() or not fspro.is_file() or fspro.suffix.lower() != ".fspro":
        raise ValueError("请分别选择音频目录和新版 .fspro 工程文件。")
    if (folder.is_relative_to(audio) or audio.is_relative_to(folder)
            or fspro.is_relative_to(folder) or folder.is_relative_to(fspro.parent)
            or audio.is_relative_to(fspro.parent) or fspro.is_relative_to(audio)):
        raise ValueError("旧音频、更新项目与 FMOD 工程应分别存放，避免扫描或写入原素材。")
    same_source = settings.get("audioDir") == str(audio)
    same_engine = settings.get("fspro") == str(fspro)
    if settings.get("work_id") and (category != settings["category"] or language != settings["language"]
            or speakers != settings["speakers"] or groups != settings["groups"]):
        raise ValueError("制作范围、语种与说话人已固定，请为其他范围新建更新项目。")
    old = {key: (size, time) for key, size, time in db.execute("SELECT * FROM audio")}
    inventory = ([dict(path=p, size=size, mtime_ns=stamp) for p, (size, stamp) in old.items()]
                 if engine_only else None)
    index = ProjectIndex(fspro, read_cache(db, settings))
    result = build_index(audio, fspro, category=category, language=language, groups=groups,
                         cancelled=cancelled, index=index, files=inventory)
    if before_commit:
        before_commit()
    if cancelled():
        return
    settings.update(category=category, language=language, speakers=speakers, groups=groups,
                    audioDir=str(audio), fspro=str(fspro), stage=2, reached=2)
    _init_work(folder, settings)
    if category == "land":
        add_land_slots(_working_project(folder, settings), settings["work_id"], result["rows"])
    files = {f["path"]: (f["size"], f["mtime_ns"]) for f in result["files"]}
    # A conflict becomes automatic only through a new explicit check, never on reopening.
    previous = {r[0]: r[1:] for r in db.execute("SELECT id, pos, data, manual, silence FROM target")}
    targets = {row["id"]: row for row in result["rows"]}
    if same_source and category == "air":
        from voicepack_backend.patch_index import kill_row
        for key, (_, raw, manual, _) in previous.items():
            if key not in targets and manual in files and json.loads(raw)["category"] == "kill":
                from voicepack_backend.air_voicepack import KILL_EFFECT_IDS
                try:
                    targets[key] = kill_row(KILL_EFFECT_IDS.index(key) + 1, fspro, index=index)
                except ValueError:
                    # No kill event on this project. Its old WAV becomes unused.
                    continue
    updates = []
    for pos, (key, row) in enumerate(targets.items()):
        _, prior, manual, silence = previous.get(key, (None,) * 4)
        if (prior and manual and same_source and not row.get("runtime_only") and not row.get("build_blocked")
                and (manual not in files or json.loads(prior).get("display_category") != row.get("display_category"))):
            row.update(status="review", source="", reason="原对应文件或目标分类已变更，请重新确认。")
            manual = None
        if not same_source or manual not in files or row.get("runtime_only") or row.get("build_blocked"):
            manual = None
        if row["status"] != "missing" and not same_source:
            silence = None
        values = (pos, _encoded(row), manual, silence)
        if previous.get(key) != values:
            updates.append((key, *values))
    if updates or not same_engine or not same_source or files != old or previous.keys() != targets.keys():
        settings.pop("publication", None)
    settings["engine_index"] = 1
    from voicepack_backend import patch_results
    with patch_results.batch(db, folder, settings, cancelled) as batch:
        for removed in previous.keys() - targets.keys():
            batch.remove(removed)
        index.save(db)
        db.executemany("DELETE FROM audio WHERE path=?", ((p,) for p in old.keys() - files.keys()))
        db.executemany("INSERT OR REPLACE INTO audio VALUES (?,?,?)",
                       ((p, *stat) for p, stat in files.items() if old.get(p) != stat))
        db.executemany("DELETE FROM target WHERE id=?", ((k,) for k in previous.keys() - targets.keys()))
        db.executemany("INSERT OR REPLACE INTO target VALUES (?,?,?,?,?)", updates)
        _save(db, settings)
    return (f"已核对工程，新增 {len(targets.keys() - previous.keys())} 条，"
            f"移出 {len(previous.keys() - targets.keys())} 条。")


def _saved_delivery(folder, settings):
    """Resume only the working project's active output and FMOD association."""
    from voicepack_backend.export_settings import ExportSettingsStore, resolve_export_root
    from voicepack_backend.fmod import load_fmod_association

    work = _working_project(folder, settings).resolve()
    saved = Path(settings["publication"])
    current = resolve_export_root(work, ExportSettingsStore(work).load()[0])
    # A portable copy can change only the prefix before the update UUID.
    if (not saved.is_absolute() or saved.parts[-4:] != current.parts[-4:]
            or current.parent != work / "更新输出" or not current.is_dir()
            or Path(load_fmod_association(work)["project_path"]) != Path(settings["fspro"])):
        return {}
    return {"work_id": settings["work_id"], "directory": str(current)}


def preview_source(project, result):
    """Resolve one stored correspondence without registering it as a project track."""
    from voicepack_backend.application_paths import get_app_paths
    from voicepack_backend.land_voicepack import _regular_file
    from voicepack_backend.patch_publish import _source
    from voicepack_backend.project_paths import processing_path

    base = Path(os.environ.get("VOCALIS_SETTINGS_DIR") or get_app_paths().data_dir) / "voicepack-updates"
    folder = _directory(base, project.parent.name)
    with closing(sqlite3.connect((folder / "update.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        settings = _read(db)
        if (folder / settings["name"] != project or settings.get("work_id") != result["project_id"]
                or settings["language"] != result["language"] or settings["category"] != result["category"]):
            raise ValueError("当前音轨与更新项目不一致。")
        entry = db.execute("SELECT data,manual,silence FROM target WHERE id=?", (result["item_id"],)).fetchone()
        if not entry:
            return None
        raw, manual, silence = entry
        row = json.loads(raw)
        if silence and not manual:
            path = (folder / silence).resolve(strict=True)
            if path.parent != (processing_path(project, "cache") / "update_silence").resolve():
                raise ValueError("静音占位路径与更新项目不一致。")
        else:
            source = manual or (row["source"] if row["status"] == "matched" else "")
            if not source:
                result["detail"] = ("来源需确认，请先手动对应。" if row["status"] == "review"
                                    else "缺少来源，可拖入音频或补齐静音。")
                return None
            stat = db.execute("SELECT size,mtime_ns FROM audio WHERE path=?", (source,)).fetchone()
            if not stat:
                raise ValueError("来源不在当前旧包索引中，请重新核对。")
            path = _source(Path(settings["audioDir"]), dict(source=source, source_size=stat[0],
                                                           source_mtime_ns=stat[1]))
    path, fingerprint = _regular_file(path)
    return dict(path=str(path), fingerprint=list(fingerprint), patch=True)


def _rows(db, folder, settings, slot=None, *, work=None, pending=False, batch=None):
    from voicepack_backend.patch_publish import track_states

    sql = """SELECT t.data,t.manual,t.silence,a.size,a.mtime_ns
             FROM target t LEFT JOIN acceptance q ON t.id=q.slot
             LEFT JOIN audio a ON a.path=coalesce(t.manual,json_extract(t.data,'$.source'))"""
    args = ()
    if slot:
        sql += " WHERE t.id=?"
        args = (slot,)
    elif pending:
        sql += " WHERE q.todo=1"
    rows = []
    for raw, manual, silence, size, mtime in db.execute(sql + " ORDER BY t.pos", args):
        row = json.loads(raw)
        row.setdefault("destinations", row["target"].split(" · ") if row["target"] else [])
        row.update(passed=False, invalid=False, todo=False, can_pass=False, silence_eligible=False)
        if silence:
            row.update(status="silence", silence_path=str(folder / silence), reason="0.1 秒静音占位")
        elif manual:
            row.update(source=manual, status="manual", reason="已确认对应关系")
        if row["source"]:
            row.update(source_size=size, source_mtime_ns=mtime)
        row["version"] = _encoded([row["status"], settings["audioDir"], row["source"], size, mtime])
        if silence:
            row["version"] = "silence:" + silence
        rows.append(row)
    concrete = [row for row in rows if not row.get("runtime_only") and not row.get("build_blocked")]
    if not concrete:
        return rows
    states = track_states(work or _working_project(folder, settings), settings["category"], settings["language"], concrete,
                          selected=batch.tracks if batch else None)
    for row in concrete:
        state = states.get(row["id"])
        if state and state.get("error"):
            row.update(status="review", track_error=True, reason=state["error"])
        elif state and row["status"] == "silence":
            row["held_revision"] = state["revision"]
            row["version"] += "|" + state["revision"]
        elif state:
            row.update(status="silence" if state["silence"] else "made", track_path=str(state["path"]),
                       revision=state["revision"], version="track:" + state["revision"], reason="已使用制作台当前音轨")
    return rows


def _apply(batch, rows, op):
    for row in rows:
        batch.apply(row, op)
    if batch.changed and batch.settings.pop("publication", None):
        _save(batch.db, batch.settings)
    return {"changed": rows, "warning": "\n".join(batch.warnings[:3])}


def _map(db, rows, data, settings):
    from voicepack_backend.patch_index import kill_row, validate_mapping

    key, source = data["slot"], data["source"]
    if not db.execute("SELECT 1 FROM audio WHERE path=?", (source,)).fetchone():
        raise ValueError("音频不在本项目的旧包索引内。")
    if key == "+kill" and settings["category"] == "air":
        ids = {r[0] for r in db.execute("SELECT id FROM target")}
        number = next((i for i in range(1, 11) if kill_row(i)["id"] not in ids), None)
        if not number:
            raise ValueError("击杀音效已达 10 条上限。")
        row = kill_row(number, settings["fspro"])
        validate_mapping(row, source, settings["audioDir"])
    else:
        row = next((r for r in rows if r["id"] == key), None)
        if not row:
            raise ValueError("对应的目标已变更。")
        if row.get("runtime_only") or row.get("build_blocked"):
            raise ValueError("缺少可以写入的工程目标。")
        if row.get("track_path") or row.get("track_error"):
            raise ValueError("该条目已有在轨版本，请在制作台替换。")
        if row["status"] in ("manual", "matched", "silence") and not data.get("confirmed"):
            raise ValueError("替换已有对应前请先确认。")
        validate_mapping(row, source, settings["audioDir"])
    if row["category"] in ("kill", "rwr"):
        for raw, manual in db.execute(
                "SELECT data, manual FROM target WHERE id<>? AND coalesce(manual,json_extract(data,'$.source'))=?",
                (key, source)):
            other = json.loads(raw)
            if other["category"] in ("kill", "rwr") and (manual or other["source"]) == source:
                raise ValueError("这条音频已用于 " + other["name"] + "，请选择另一条音频。")
    if key == "+kill":
        db.execute("INSERT INTO target VALUES (?,?,?,?,NULL)", (row["id"], len(ids), _encoded(row), source))
    else:
        db.execute("UPDATE target SET manual=?, silence=NULL WHERE id=?", (source, key))
    return row["id"]


def run(base, op, data, cancelled=lambda: False, before_commit=None):
    if op == "list":
        return _list(base)
    if op == "create":
        return _create(base, data["name"])
    folder = _directory(base, data["id"])
    with closing(_connect(folder)) as db:
        settings = _read(db)
        from voicepack_backend import patch_publish, patch_results
        from voicepack_backend.project_access import project_write_scope
        from voicepack_backend.patch_fmod import changed
        patch_results.schema(db)
        message = ""
        if op == "open" and settings.get("work_id"):
            from voicepack_backend import audio_state_migration
            audio_state_migration.ensure(_working_project(folder, settings))
            if not settings.get("engine_index") or changed(db, settings):
                previous = settings["stage"], settings.get("reached", 2)
                try:
                    _index(db, folder, settings, {"engineOnly": True}, cancelled, before_commit)
                    if cancelled():
                        return {}
                    settings["stage"], settings["reached"] = previous
                except (OSError, ValueError) as exc:
                    settings = _read(db)
                    message = f"工程未能重新核对，保留原清单：{exc}"
        if op == "index":
            _index(db, folder, settings, data, cancelled, before_commit)
            if cancelled():
                return {}
        if op == "open":
            settings["opened"] = _stamp()
            with db:
                _save(db, settings)
        if op in ("open", "index"):
            rows = []
            delivery = {}
            if settings.get("work_id"):
                with patch_results.batch(db, folder, settings, cancelled) as batch:
                    rows = _rows(db, folder, settings, batch=batch)
                    if settings.get("publication"):
                        delivery = _saved_delivery(folder, settings)
                        if delivery:
                            batch.published_rows = rows
                    warning = _apply(batch, rows, "resume" if message else op)["warning"]
                    message = message or warning
                    if not settings.get("publication"):
                        delivery = {}
                    elif delivery and settings["publication"] != delivery["directory"]:
                        settings["publication"] = delivery["directory"]
                        _save(db, settings)
            return {**settings, **_summary(folder, settings), "delivery": delivery,
                    "rows": rows, "warning": message,
                    "files": [r[0] for r in db.execute("SELECT path FROM audio ORDER BY path COLLATE NOCASE")]}
        if not settings.get("work_id"):
            raise ValueError("请先选择音频和工程并核对差异。")
        if op == "stage":
            step = int(data["stage"])
            if step not in (1, 2, 3, 4):
                raise ValueError("步骤不正确。")
            settings["stage"] = step
            settings["reached"] = max(step, settings.get("reached", 2))
            with db:
                _save(db, settings)
            return {"stage": step}
        work = _working_project(folder, settings)
        cat, lang = settings["category"], settings["language"]
        if op == "publish":
            if not settings.get("engine_index") or changed(db, settings):
                raise ValueError("请先重新核对当前工程的目标。")
            with patch_results.batch(db, folder, settings, cancelled) as batch:
                rows = [r for r in _rows(db, folder, settings, work=work)
                        if not r.get("runtime_only") and r["status"] != "optional"]
                _apply(batch, rows, "verify")
            for row in rows:
                if row.get("build_blocked"):
                    raise ValueError(row["name"] + "：" + row["reason"])
            blocked = [r for r in rows if not r["passed"] and r["category"] != "kill"]
            if blocked:
                raise ValueError(f"还有 {len(blocked)} 项未通过：{blocked[0]['name']}，请核对差异或重新制作。")
            with project_write_scope(work):
                result = patch_publish.publish(work, cat, lang, [r for r in rows if r["passed"]],
                                               Path(settings["audioDir"]), Path(settings["fspro"]), cancelled)
            settings["publication"] = str(result["directory"])
            result["work_id"] = settings["work_id"]
            with db:
                _save(db, settings)
            return result
        with patch_results.batch(db, folder, settings, cancelled) as batch:
            if op == "silence":
                rows = _rows(db, folder, settings, work=work, pending=True)
                for row in rows:
                    batch.apply(row, "verify")
                missing = [row for row in rows if row["silence_eligible"]]
                if not missing or data.get("count") != len(missing):
                    raise ValueError("待补数量已变更，请重新核对。")
                written = patch_publish.silence(work, cat, lang, missing, cancelled)
                patch_publish._check(cancelled)
                db.executemany("UPDATE target SET silence=? WHERE id=?",
                               ((str(Path(path).relative_to(folder)), key) for key, path in written.items()))
                for row in missing:
                    path = written[row["id"]]
                    row.update(status="silence", silence_path=str(path), reason="0.1 秒静音占位",
                               version="silence:" + str(Path(path).relative_to(folder)))
                    row.pop("track_path", None)
                    if version := row.pop("revision", ""):
                        row["version"] += "|" + version
                return _apply(batch, missing, op)
            if op not in ("refresh", "adopt", "map", "invalidate", "undo", "pass"):
                raise ValueError("无法识别的更新项目操作。")
            slot = data.get("slot")
            if not slot:
                raise ValueError("请选择本次更新中的条目。")
            rows = _rows(db, folder, settings, slot, work=work, batch=batch)
            if op == "map":
                slot = _map(db, rows, data, settings)
                rows = _rows(db, folder, settings, slot, work=work, batch=batch)
            if len(rows) != 1:
                raise ValueError("该条目不在当前工程范围内。")
            if op == "adopt":
                patch_publish.adopt_silence(work, cat, lang, data["speaker"], rows[0])
            if op in ("refresh", "adopt") and rows[0].get("silence_path"):
                prior = db.execute("SELECT observed FROM acceptance WHERE slot=?", (slot,)).fetchone()
                if op == "adopt" or (rows[0].get("held_revision") and prior and prior[0] != rows[0]["version"]):
                    db.execute("UPDATE target SET silence=NULL WHERE id=?", (slot,))
                    rows = _rows(db, folder, settings, slot, work=work, batch=batch)
            if op == "pass" and rows[0].get("revision", "") != data.get("revision", ""):
                raise ValueError("音轨已变化，请核对当前版本再通过。")
            result = _apply(batch, rows, op)
            if op == "refresh" and not batch.changed:
                return {"changed": []}
            return result


class PatchOps:
    def __init__(self, project_ops, emit):
        from voicepack_backend.application_paths import get_app_paths
        self.base = Path(os.environ.get("VOCALIS_SETTINGS_DIR") or get_app_paths().data_dir) / "voicepack-updates"
        self.project_ops = project_ops
        self._runner = JobRunner(emit, "tools.patch")
        self._gate = threading.Lock()
        self._committing = False

    def cancel(self):
        with self._gate:
            if self._committing:
                return {"cancelled": False}
            return self._runner.cancel()

    def handle(self, op, data):
        if op == "cancel":
            return self.cancel()
        if op == "attach":
            try:
                folder = _directory(self.base, data["id"])
                with closing(_connect(folder)) as db:
                    settings = _read(db)
                work = _working_project(folder, settings)
                if not settings.get("work_id"):
                    raise ValueError("请先完成音频与工程核对。")
                return {"opened": self.project_ops.open(str(work), settings["work_id"], _patch=True)}
            except (ValueError, OSError, sqlite3.Error) as exc:
                raise ProjectOpsError("project_invalid", {"detail": str(exc)}) from exc
        def execute(progress, cancelled):
            # Stop accepting cancellation once the scan has handed off to project creation.
            def begin_commit():
                with self._gate:
                    self._committing = True
                progress(1, "indexed")
            return run(self.base, op, data, cancelled, begin_commit)

        if not self._runner.running():
            self._committing = False
        return self._runner.start(op, execute)
