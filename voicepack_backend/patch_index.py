"""Read-only source inventory and the existing FMOD packaging destinations.

This is a slot comparison. It makes no claims about an old Bank or whether
an Audio Table entry has a static ProgrammerSound reference.
"""
from collections import Counter, defaultdict
from pathlib import Path
import re

from . import air_voicepack, fmod, fmod_air_kill, fmod_rwr, rwr_eagle
from .air_distribution_rules import STANDARD_TRIGGER_IDS, build_distribution_sets
from .land_display_groups import display_category, production_groups
from .land_fmod_assets import _scan_audio
from .land_lyrics import land_item_id, load_default_land_template
from .fmod_vws_async import _registered, _refs
from .patch_fmod import ProjectIndex, air_routes, land_routes

# The same inputs accepted by air.audio.import / land.audio.import.
_AUDIO = frozenset((".wav", ".flac", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wma",
                    ".aiff", ".aif", ".alac"))
_RWR = {key: name for key, _, name, *_ in fmod_rwr.ROUTES}
_KILLS = {key.casefold() for key in air_voicepack.KILL_EFFECT_IDS}


def _inventory(directory, cancelled):
    root = Path(directory)
    if not root.is_absolute() or root.parent == root or not root.is_dir():
        raise ValueError(f"请选择可读的旧音频目录，不能选择整个盘符：{directory}")
    audio, _ = _scan_audio([root], _AUDIO, cancelled, "旧语音包")
    if not audio:
        raise ValueError(f"目录中没有支持的音频：{root}")
    files = []
    for path in sorted(audio, key=lambda p: str(p).casefold()):
        fmod._cancel_assets(cancelled)
        info = path.stat()
        if not info.st_size:
            raise ValueError(f"旧音频为空：{path}")
        files.append(dict(path=path.relative_to(root).as_posix(),
                          size=info.st_size, mtime_ns=info.st_mtime_ns))
    return files


def _row(item_id, name, category, destinations, **fields):
    return dict(id=item_id, name=name, category=category, target=" · ".join(destinations),
                destinations=list(destinations), source="", status="missing", reason="", candidates=[], **fields)


def _has_kill_event(project, index=None):
    if index is not None:
        return index.registered_events.get(fmod_air_kill.EVENT_ID) == [
            ("enemy_destr_by_plane", [rwr_eagle.BANK])]
    metadata = project.parent / "Metadata"
    if not (metadata / "Event" / (fmod_air_kill.EVENT_ID + ".xml")).is_file():
        return False
    event = _registered(metadata, "Event", fmod_air_kill.EVENT_ID)
    return (fmod._property(event, "name") == "enemy_destr_by_plane"
            and _refs(event, "banks") == [rwr_eagle.BANK])


def kill_row(number, fspro=None, *, index=None):
    if not 1 <= number <= len(air_voicepack.KILL_EFFECT_IDS):
        raise ValueError("击杀音效编号超出允许范围。")
    if fspro is not None:
        project = fmod._absolute(fspro)
        fmod._plain_directory_chain(project.parent / "Metadata" / "Event")
        if not rwr_eagle.recognizes(project) or not _has_kill_event(project, index):
            raise ValueError("当前工程没有可确认的击杀音效目标，请核对 aircraft_gui。")
    key = air_voicepack.KILL_EFFECT_IDS[number - 1]
    name = air_voicepack.KILL_EFFECT_FILENAMES[number - 1]
    row = _row(key, name, "kill", ["Assets/vocalis_kill_" + name],
               group_id=air_voicepack.KILL_EFFECT_GROUP, section="air")
    row["status"] = "optional"
    return row


def _pending(identifier, name, category, reason, blocked=False):
    row = _row("event:" + str(identifier), name, category, [], runtime_only=not blocked,
               build_blocked=blocked, section="air" if category == "vws" else category, group_id="")
    row.update(status="review", reason=reason)
    return row


def _air_targets(index, language, cancelled):
    project = index.project
    if language not in air_voicepack.ENABLED_LANGUAGES:
        raise ValueError("当前制作语种没有空战目标映射。")
    template, _ = air_voicepack._load_bundled_air_template(language=language)
    roles = build_distribution_sets(template["entries"])
    targets = defaultdict(list)
    aliases = defaultdict(list)
    for role, routes in roles.items():
        if role == "all":
            continue
        folder = project.parent / "Assets" / "vws" / role
        fmod._plain_directory_chain(folder)
        if not folder.is_dir():
            raise ValueError(f"工程缺少 VWS 目标目录：{folder}")
        for route in routes:
            key = route["trigger_id"]
            targets[key].append(f"Assets/vws/{role}/{route['filename']}")
            if route["alias"]:
                aliases[key].append(route["filename"])

    eagle = rwr_eagle.recognizes(project)
    if eagle:
        metadata = project.parent / "Metadata"
        for folder in ("Bank", "Event"):
            fmod._plain_directory_chain(metadata / folder)
        bank_doc = index.engine.banks.get(metadata / "Bank" / (rwr_eagle.BANK + ".xml"))
        banks = bank_doc.findall("./object[@class='Bank']") if bank_doc is not None else []
        if (len(banks) != 1 or banks[0].get("id") != rwr_eagle.BANK
                or fmod._property(banks[0], "name") != fmod.AIRCRAFT_GUI_BANK):
            raise ValueError("无法确认空战 aircraft_gui Bank。")
        index.watch(metadata / "Bank" / (rwr_eagle.BANK + ".xml"))
    elif not fmod_rwr.selected_rwr_project({"project_path": str(project), "source": "project"}):
        raise ValueError("未找到当前打包流程支持的 RWR 人声映射，请核对所选工程。")

    if eagle:
        index.registered_events = {guid: [] for guid in (*rwr_eagle.EVENTS.values(), fmod_air_kill.EVENT_ID)}
        routes, uncertain = air_routes(index, rwr_eagle.BANK, cancelled)
        # Verify identities from the same event read, including the unassigned sheets.
        for name, guid in rwr_eagle.EVENTS.items():
            events = index.registered_events[guid]
            if (len(events) != 1 or events[0][0] != name
                    or (rwr_eagle.BANK in events[0][1]) == name.endswith("_")):
                raise ValueError(f"所选工程 RWR 事件归属不匹配：{name}")
    else:
        banks = project.parent / "Metadata" / "Bank"
        fmod._plain_directory_chain(banks)
        ids = []
        for xml, doc in index.engine.banks.items():
            index.watch(xml)
            ids.extend(node.get("id") for node in doc.findall("./object[@class='Bank']")
                       if fmod._property(node, "name") == fmod.AIRCRAFT_GUI_BANK)
        if len(ids) != 1:
            raise ValueError("无法确认唯一的 aircraft_gui Bank。")
        routes, uncertain = air_routes(index, ids[0], cancelled)
    for key, name in _RWR.items():
        targets[key] = [("Assets/vocalis_rwr1127_" if eagle else "Assets/") + name]
    # A verified role/filename remains a replacement target even on an empty timeline.
    # Do not infer either the asset name or playback from a similar event name.
    by_path = {key.casefold(): key for key in routes}
    for key, paths in targets.items():
        if key in _RWR:
            continue
        for path in paths:
            asset = path[7:]
            if asset.casefold() in by_path:
                continue
            target = project.parent / path
            if target.is_file():
                index.watch(fmod._regular(target))
                by_path[asset.casefold()] = asset
            else:
                index.current[path] = (-1, 0, None)
    if not by_path:
        raise ValueError("所选工程没有可确认的 VWS 目标素材或静态音源。")
    rows, used = [], set()
    for entry in template["entries"]:
        key = entry["trigger_id"]
        assets = [by_path[p[7:].casefold()] for p in targets[key] if p[7:].casefold() in by_path]
        if key not in _RWR and not assets:
            continue
        used.update(assets)
        destinations = targets[key] if key in _RWR else ["Assets/" + p for p in assets]
        row = _row(key, entry["filename"], "rwr" if key in _RWR else "vws",
                   destinations, group_id="air", section="air", engine_assets=assets,
                   event_ids=sorted({guid for p in assets for guid in routes.get(p, ())}))
        if unwired := [p for p in assets if not routes.get(p)]:
            row["unwired_assets"] = unwired
        rows.append(row)
    for path in sorted(routes.keys() - used):
        row = _pending(path, Path(path).name, "vws",
                       "工程新增 VWS 目标，当前角色分配规则没有此路径，不能构建。", blocked=True)
        row.update(target="Assets/" + path, destinations=["Assets/" + path], event_ids=sorted(routes[path]))
        rows.append(row)
    rows.extend(_pending(guid, name, "vws", reason) for guid, name, reason in sorted(set(uncertain)))
    return rows, aliases, eagle


def _land_targets(index, groups, cancelled):
    selected = production_groups({"land_production_groups": groups})
    known = {(display_category(row), row["filename"].casefold()): row
             for row in load_default_land_template()["items"]}
    paths, events, dynamic = land_routes(index, selected, known, cancelled)
    rows, ids = [], set()
    for slot in [k for k in known if k in paths] + sorted(paths.keys() - known.keys()):
        key, _ = slot
        category = "crew" if key.startswith("crew:") else "radio"
        group = "information" if key == "additional_01" else key
        assets = sorted(paths[slot].values())
        filename = known[slot]["filename"] if slot in known else Path(assets[0]).name
        item_id = land_item_id(group, Path(filename).stem)
        if item_id in ids or (key == "situation" and slot not in known):
            rows.append(_pending(assets[0], filename, category,
                                 "已找到事件，但当前打包器不能唯一处理此路径：" + assets[0], blocked=True))
            continue
        ids.add(item_id)
        row = _row(item_id, filename, category, ["Assets/" + path for path in assets],
                   group_id=group, section="crew" if category == "crew" else group,
                   display_category=key, engine_assets=assets, event_ids=sorted(events[slot]))
        if not row["event_ids"]:
            row["reason"] = "已定位 Audio Table 素材，未找到静态事件引用。"
        rows.append(row)
    by_event = {}
    for item in sorted(set(dynamic)):
        row = _pending(*item)
        earlier = by_event.get(row["id"])
        if earlier:
            row["reason"] = earlier["reason"] + "；" + row["reason"]
            if earlier["build_blocked"]:
                row.update(build_blocked=True, runtime_only=False)
        by_event[row["id"]] = row
    rows.extend(by_event.values())
    return rows


def _beeper(path, root):
    parts = tuple(p.casefold() for p in (Path(root) / path).parts)
    stem = path.stem.casefold()
    return (("gui" in parts[-3:-1] and (stem in _RWR or parts[-2] == "rwr"))
            or "蜂鸣" in stem or bool(re.search(r"(?:^|[ _-])beep(?:er)?(?:$|[ _-])", stem)))


def validate_mapping(row, source_relative, audio_dir=""):
    """Reject known cross-category mistakes. Unknown custom names need human assignment."""
    path = Path(source_relative)
    if path.anchor or ".." in path.parts or path.suffix.casefold() not in _AUDIO:
        raise ValueError("只能选用本次旧音频目录中的有效音频。")
    if _beeper(path, audio_dir):
        raise ValueError("这是 RWR 蜂鸣器，不能替代人声或击杀音效。请在打包中设置蜂鸣方式。")
    stem = path.stem.casefold()
    known = ("rwr" if stem in _RWR else "kill" if stem in _KILLS else
             "vws" if stem in STANDARD_TRIGGER_IDS else None)
    if known and known != row["category"]:
        raise ValueError("已知空战音频与目标类别不一致，请核对 VWS、RWR 人声或击杀分类。")


def _hint(stem):
    # Cosmetic name similarity may produce a suggestion, never a binding.
    stem = re.sub(r"[\s_-]*(?:\(\d+\)|副本|copy)$", "", stem.casefold())
    return re.sub(r"[\s_.-]+", "_", stem)


def _match(row, paths, root):
    row["candidates"] = paths
    if not paths:
        return
    if len(paths) > 1:
        row.update(status="review", reason="有多个候选音频，请按相对路径确认。")
        return
    path = Path(paths[0])
    if path.name.casefold() != row["name"].casefold():
        row.update(status="review", reason="仅名称相近、别名或格式不同，请试听后确认。")
        return
    try:
        validate_mapping(row, paths[0], root)
    except ValueError as exc:
        row.update(status="review", reason=str(exc))
        return
    row.update(source=paths[0], status="matched")


def read_targets(fspro, category, language, groups, cancelled=None, *, index=None):
    """The same project reader is used by the update wizard and baseline review."""
    fmod._cancel_assets(cancelled)
    project = fmod._absolute(fspro)
    index = index or ProjectIndex(project)
    fmod._plain_directory_chain(project)
    info = fmod._project_info(project, count_audio_files=False)
    if Path(info["asset_mapping"]["assets_root"]) != project.parent / "Assets":
        raise ValueError("请使用工程内的 Assets 素材目录。")
    with index.engine.refresh(cancelled):
        if category == "air":
            rows, aliases, eagle = _air_targets(index, language, cancelled)
        elif category == "land":
            rows, aliases, eagle = _land_targets(index, groups, cancelled), {}, False
        else:
            raise ValueError("请选择空战或陆战。")
    return rows, aliases, eagle, info["project_version"]


def build_index(audio_dir, fspro, category="air", language="jp",
                groups=("crew", "radio"), cancelled=None, *, index=None, files=None):
    """Read only the selected audio tree's metadata and the selected project routes."""
    project = fmod._absolute(fspro)
    index = index or ProjectIndex(project)
    rows, aliases, eagle, _ = read_targets(project, category, language, groups, cancelled, index=index)

    if files is None:
        files = _inventory(audio_dir, cancelled)
    by_name = defaultdict(list)
    for item in files:
        path = Path(item["path"])
        by_name[_hint(path.stem)].append(item["path"])

    if eagle:
        present = [number for number, key in enumerate(air_voicepack.KILL_EFFECT_IDS, 1)
                   if by_name.get(_hint(key))]
        if present and _has_kill_event(project, index):
            rows.extend(kill_row(number) for number in present)

    names = Counter(r["name"].casefold() for r in rows if not r.get("runtime_only"))
    for row in rows:
        fmod._cancel_assets(cancelled)
        if row.get("runtime_only") or row.get("build_blocked"):
            continue
        hints = {_hint(Path(n).stem) for n in [row["name"], *aliases.get(row["id"], [])]}
        paths = sorted({p for hint in hints for p in by_name.get(hint, ())}, key=str.casefold)
        _match(row, paths, audio_dir)
        if row["status"] == "matched" and names[row["name"].casefold()] > 1:
            row.update(source="", status="review", reason="不同目标同名，请确认此音频的实际归属。")
    return {"rows": rows, "files": files}
