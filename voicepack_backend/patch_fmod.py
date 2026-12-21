"""Read the selected project's playable routes. No dependency on an old Bank."""
from collections import defaultdict
from contextlib import closing
from functools import lru_cache
import json
from pathlib import Path
import sqlite3

from . import fmod
from .fmod_event_index import EventIndex
from .fmod_vws_async import _registered, _refs
from .land_fmod_keys import _bank_bindings, _EVENT_BANKS, _land_route


def _stamp(path):
    stat = path.stat()
    return (stat.st_size, stat.st_mtime_ns)


class ProjectIndex:
    """Only the selected scope's dependency stamps belong to the update project."""

    def __init__(self, project, cache=None):
        self.project = project
        self.root = project.parent
        self.metadata = self.root / "Metadata"
        self.old, self.current = cache or {}, {}
        self.engine = EventIndex(project)
        self.registered_events = {}
        self.watch(project)

    def watch(self, path):
        self.current[path.relative_to(self.root).as_posix()] = (*_stamp(path), None)

    def events(self, banks, cancelled, *, air=False):
        self.watch(self.metadata / "Event")
        for filename, stamp, rows in self.engine.events(cancelled):
            key = "Metadata/Event/" + filename
            for guid, name, refs, _, parents, sounds, keys in rows:
                if air and guid in self.registered_events and filename.casefold() == (guid + ".xml").casefold():
                    self.registered_events[guid].append((name, refs))
                    self.current[key] = (*stamp, None)
                for bank in banks.keys() & set(refs):
                    if air and sounds is None:
                        raise fmod.FmodError(f"事件 {name} 的音轨或时间轴引用不完整。")
                    self.current[key] = (*stamp, None)
                    yield bank, guid, name, parents, sounds if air else keys

    def save(self, db):
        db.execute("CREATE TABLE IF NOT EXISTS engine_file(path TEXT PRIMARY KEY, size INTEGER,"
                   " mtime INTEGER, edges TEXT)")
        db.executemany("DELETE FROM engine_file WHERE path=?", ((p,) for p in self.old.keys()-self.current.keys()))
        db.executemany("INSERT OR REPLACE INTO engine_file VALUES (?,?,?,?)",
                       ((p, *value) for p, value in self.current.items() if self.old.get(p) != value))

    def object(self, kind, guid):
        if not fmod._GUID.fullmatch(guid or ""):
            raise fmod.FmodError(f"VWS {kind} 的 FMOD 对象 ID 无效：{guid}")
        path = self.metadata / kind / (guid + ".xml")
        node = self.engine.xml(path, lambda: _registered(self.metadata, kind, guid))
        self.watch(path)
        return node


def read_cache(db, settings):
    if not settings.get("engine_index"):
        return {}
    return {p: (size, stamp, edges) for p, size, stamp, edges in db.execute("SELECT * FROM engine_file")}


def changed(db, settings):
    """Only dependencies of the selected scope. No Event or Assets enumeration on reopen."""
    root = Path(settings["fspro"]).parent
    try:
        for path, size, stamp in db.execute("SELECT path,size,mtime FROM engine_file WHERE edges IS NULL OR edges<>''"):
            source = root / fmod._asset_relative(path)
            if size == -1:
                if source.exists():
                    return True
            elif _stamp(source) != (size, stamp):
                return True
    except OSError:
        return True
    return False


def confirmed_targets(project, project_id, *, fspro=None):
    """Read an update's active targets from its existing DB, never from a neighbouring project."""
    folder = Path(project).resolve().parent
    if folder.parent.name != "voicepack-updates" or len(folder.name) != 32:
        return None
    uri = (folder / "update.sqlite").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        settings = json.loads(db.execute("SELECT settings FROM project").fetchone()[0])
        if settings.get("work_id") != project_id or Path(project).name != settings["name"]:
            raise ValueError("更新工程与当前项目身份不一致。")
        if not settings.get("engine_index"):
            if fspro:
                raise ValueError("此更新项目尚未按当前工程核对，请先重新读取工程目标。")
            return None
        if fspro and (Path(fspro).resolve() != Path(settings["fspro"]) or changed(db, settings)):
            raise ValueError("新版工程或目标元数据已变化，请在核对差异中重新读取工程后另存。")
        if fspro and not settings.get("publication"):
            raise ValueError("工程目标或对应关系已变化，请重新另存当前清单后再构建。")
        rows = []
        for (data,) in db.execute("SELECT data FROM target ORDER BY pos"):
            row = json.loads(data)
            if row.get("build_blocked"):
                raise ValueError(row["name"] + "：" + row["reason"])
            if not row.get("runtime_only"):
                rows.append(row)
        return rows


def add_land_slots(project, project_id, targets):
    """Extend only this update's lyric metadata. Removed keys keep their tracks."""
    from . import land_voicepack as land
    from .project_access import project_write_scope
    from .storage import object_hash, read_json, write_json

    with project_write_scope(project), land.source_guard(project):
        path = land.land_lyrics_path(project)
        lyrics = read_json(path)
        if lyrics["project_id"] != project_id:
            raise ValueError("陆战音轨项目身份不匹配。")
        additions = [r for r in targets if not r.get("runtime_only") and not r.get("build_blocked")
                     and r["id"] not in lyrics["items"]]
        if not additions:
            return
        land._validate_structure(land.merge_land_document(lyrics, {"revision": 0}), project_id)
        groups = {g["group_id"]: g for g in lyrics["groups"]}
        for row in additions:
            key, group = row["id"], row["group_id"]
            stem = Path(row["name"]).stem
            family = object_hash(["update", group, stem])
            lyrics["items"][key] = dict(item_id=key, trigger_id=key, land_slot_id=key, group_id=group,
                section=row["section"], filename=row["name"], stem=stem, description=stem, family_id=family,
                text="", ready=False, text_revision=1, patch_category=row["display_category"])
            lyrics["order"].append(key)
            groups[group]["item_ids"].append(key)
            lyrics["families"].append(dict(family_id=family, group_id=group, source_key="singleton:" + stem,
                                          member_ids=[key], stems=[stem]))
        lyrics["template"].update(slot_identity_sha256=land._slot_identity(lyrics["items"].values()),
                                  groups_sha256=object_hash(lyrics["groups"]),
                                  families_sha256=object_hash(lyrics["families"]))
        write_json(path, lyrics)


def air_routes(index, bank, cancelled):
    """Only reachable instruments in this Bank's VWS event folders are eligible."""
    for folder in ("EventFolder", "AudioFile"):
        fmod._plain_directory_chain(index.metadata / folder)

    @lru_cache(None)
    def folders(guid):
        folder = index.object("EventFolder", guid)
        parent = _refs(folder, "folder")
        return (folders(parent[0]) if parent else ()) + (fmod._property(folder, "name"),)

    routes, dynamic = defaultdict(set), []
    for _, event, name, parents, keys in index.events({bank: True}, cancelled, air=True):
        if len(parents) != 1:
            continue
        path = folders(parents[0])
        if path[:-1] != ("Master", "aircraft", "gui", "vws"):
            continue
        if not keys:
            dynamic.append((event, name, "VWS 事件没有可定位的静态音源"))
        for guid in keys:
            source = index.object("AudioFile", guid)
            asset = fmod._asset_relative(fmod._property(source, "assetPath"))
            if len(asset.parts) == 3 and asset.parts[:2] == ("vws", path[-1]):
                routes[asset.as_posix()].add(event)
            else:
                dynamic.append((event, name, "VWS 事件的音源未绑定到同一角色目录"))
    return routes, dynamic


def _explicit_keys(index, table):
    """FMOD's existing keys.txt form maps an arbitrary playback key to a relative file."""
    path = index.root / "Assets" / table / "keys.txt"
    fmod._plain_directory_chain(path)
    if not path.is_file():
        index.current[path.relative_to(index.root).as_posix()] = (-1, 0, None)
        return None
    index.watch(path)
    keys = {}
    with fmod._regular(path).open(encoding="utf-8-sig") as file:
        for line in file:
            if not line.strip():
                continue
            key, delimiter, value = line.partition(",")
            key = key.strip()
            if not key or not delimiter or not value.strip() or key in keys:
                raise ValueError(f"Audio Table 的键为空、重复或未指定目标：{path} / {key}")
            keys[key] = fmod._asset_relative(value.strip())
    return keys


def land_routes(index, groups, known, cancelled):
    from .land_fmod_assets import _slot_key, _AUDIO_SUFFIXES, _scan_audio
    from .land_lyrics import ROLES, retired_commander_ids, land_item_id
    from .air_voicepack import validate_filename

    banks = {fmod.LAND_GROUP_BANKS[group] for group in groups}
    selected = {name: bank for name, bank in _EVENT_BANKS.items() if bank in banks}
    folder = index.metadata / "Bank"
    fmod._plain_directory_chain(folder)
    index.watch(folder)
    bindings = _bank_bindings(folder, cancelled, selected, documents=index.engine.banks)
    selected_names = selected.keys() | set(selected.values())
    for path, doc in index.engine.banks.items():
        if any(fmod._property(bank, "name") in selected_names
               for bank in doc.findall("./object[@class='Bank']")):
            index.watch(path)
    tables = {table: _explicit_keys(index, table) for _, table in bindings.values()}
    paths, events, dynamic = defaultdict(dict), defaultdict(set), []
    for bank, guid, name, _, keys in index.events(bindings, cancelled):
        event, table = bindings[bank]
        group = "crew" if event == "crew_dialogs_ground" else "radio"
        if not keys or not all(keys):
            dynamic.append((guid, name, group, "事件未提供可确定的编程音源键"))
        for key in filter(None, keys):
            if tables[table] is not None:
                source = tables[table].get(key)
                if source is None:
                    dynamic.append((guid, name, group, "Audio Table 中无法确定此键：" + key))
                    continue
                relative = source.with_suffix("")
            else:
                relative = fmod._asset_relative(key)
            if not _land_route(event, relative.parts):
                if relative.parts[0] in ("high", "med", "voice_messages") or group == "crew":
                    dynamic.append((guid, name, group, "无法定位所选范围内的编程音源：" + key))
                continue
            if group == "radio" and len(relative.parts) == 1:
                # Other common-bank mission/pilot sounds are not the situation voice scope.
                if not relative.name.startswith(("pilot_capture_gm_", "pilot_capture_zone_", "pilot_tickets_lead_")):
                    if relative.name.startswith("voice_message_"):
                        dynamic.append((guid, name, group, "无线电目录归属不明确：" + key))
                    continue
            if tables[table] is not None and source.suffix.casefold() != ".wav":
                dynamic.append((guid, name, group, "显式映射的目标不是 WAV，当前打包器无法写入：" + str(source), True))
                continue
            filename = validate_filename(relative.name + ".wav")
            destination = table / relative.parent / filename
            slot = _slot_key(destination)
            if slot is None:
                continue
            if (slot[0] == "crew:commander" and land_item_id(slot[0], relative.name) in retired_commander_ids()
                    and tables[table] is None):
                # The 11.27 XML retains obsolete commander keys; they are not mandatory inventory.
                continue
            paths[slot][destination.as_posix().casefold()] = destination.as_posix()
            events[slot].add(guid)

    # Includes proven table keys without a statically named ProgrammerSound.
    for event, table in bindings.values():
        if tables[table] is not None:
            continue
        root = index.root / "Assets" / table
        if event == "crew_dialogs_ground":
            folders = [root / level / role for level in ("med", "high") for role in ROLES]
        else:
            folders = [root / "voice_messages" / f"voice{n}" / leaf
                       for n in range(1, 5) for leaf in ("", "additional_01")]
        audio, _ = _scan_audio(folders, _AUDIO_SUFFIXES, cancelled, "Audio Table", recursive=False)
        for source in audio:
            relative = source.relative_to(index.root / "Assets").with_suffix(".wav")
            slot = _slot_key(relative)
            if slot in known:
                key = relative.as_posix().casefold()
                if key not in paths[slot]:
                    paths[slot][key] = relative.as_posix()
                    index.watch(source)
            elif slot not in paths:
                dynamic.append((relative.as_posix(), source.name, "crew" if slot[0].startswith("crew:") else "radio",
                                "Audio Table 中有素材，未证实该键的事件归属"))
    return paths, events, dynamic
