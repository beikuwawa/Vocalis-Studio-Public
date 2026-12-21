"""Set async only on playable single instruments for the mapped 11.27 VWS assets."""
from functools import lru_cache
from pathlib import Path
import uuid
import xml.etree.ElementTree as ET

from . import fmod
from .fmod_air_profile import VWS_EVENTS, XIAO_ALIASES


def _refs(obj, relation):
    return [d.text for d in obj.findall(f"./relationship[@name='{relation}']/destination")]


def _registered(metadata, kind, guid, observed=None):
    if not guid or guid != "{%s}" % uuid.UUID(guid):
        raise fmod.FmodError(f"VWS {kind} 的 FMOD 对象 ID 无效：{guid}")
    doc = fmod._read_xml(metadata / kind / (guid + ".xml"), observed if observed is not None else {})
    classes = ("EventFolder", "MasterEventFolder") if kind == "EventFolder" else (kind,)
    objects = [node for node in doc.findall(f"./object[@id='{guid}']") if node.get("class") in classes]
    if len(objects) != 1:
        raise fmod.FmodError(f"VWS 无法确认 {kind} 的唯一登记：{guid}")
    return objects[0]


def _played_instruments(document, event):
    objects = {node.get("id"): node for node in document.findall("object")}
    # A timeline instrument has two owners: its audio track and its timeline.
    tracks = _refs(event, "masterTrack") + _refs(event, "groupTracks")
    track_modules = {guid for track in tracks for guid in _refs(objects[track], "modules")}
    sheet_modules = {guid for sheet in _refs(event, "timeline")
                     for guid in _refs(objects[sheet], "modules")}
    return [node for node in document.findall("./object[@class='SingleSound']")
            if node.get("id") in track_modules and node.get("id") in sheet_modules]


def _vws_sheet(doc, guid, role, name, bank, folder_path, asset_path):
    event_path = f"event:/aircraft/gui/vws/{role}/{name}"
    objects = {node.get("id"): node for node in doc.findall("object")}
    event = objects.get(guid)
    if (event is None or event.get("class") != "Event" or fmod._property(event, "name") != name
            or len(objects) != len(doc.findall("object")) or _refs(event, "banks") != [bank]):
        raise fmod.FmodError(f"{event_path} 的事件或 aircraft_gui 归属不匹配。")
    folders = _refs(event, "folder")
    if len(folders) != 1 or folder_path(folders[0]) != ("Master", "aircraft", "gui", "vws", role):
        raise fmod.FmodError(f"{event_path} 的事件目录与角色不符。")
    sheets = _refs(event, "timeline")
    tracks = _refs(event, "masterTrack") + _refs(event, "groupTracks")
    if len(sheets) != 1 or sheets[0] not in objects or any(i not in objects for i in tracks):
        raise fmod.FmodError(f"{event_path} 的时间轴或音轨引用不完整。")
    modules = _refs(objects[sheets[0]], "modules")
    owned = [i for track in tracks for i in _refs(objects[track], "modules")]
    if not modules and not owned:
        return event_path, None, None, None
    if len(modules) != 1 or modules != owned:
        raise fmod.FmodError(f"{event_path} 时间轴 {len(modules)} 个声音模块、音轨 {len(owned)} 个或引用不一致。")
    sound = objects.get(modules[0])
    if sound is None or sound.get("class") != "SingleSound" or len(_refs(sound, "audioFile")) != 1:
        raise fmod.FmodError(f"{event_path} 未找到唯一的单声模块与 AudioFile。")
    audio = _refs(sound, "audioFile")[0]
    asset = asset_path(audio)
    stem = XIAO_ALIASES.get(name, name) if role == "xiao906" else name
    if (asset or "").replace("\\", "/").casefold() != f"vws/{role}/{stem}.wav".casefold():
        raise fmod.FmodError(f"{event_path} 应对应 {stem}.wav，实际为 {asset}。")
    return event_path, sound, audio, asset


def build_overlay(ready, observed, *, cancelled=None):
    """Discover bank, event-folder, track, timeline, and AudioFile ownership before changing a property."""
    from .rwr_eagle import BANK

    if ready.get("build_bank") != fmod.AIRCRAFT_GUI_BANK:
        raise fmod.FmodError("VWS 异步仅适用于 aircraft_gui。")
    metadata = Path(ready["project_path"]).parent / "Metadata"
    for directory in ("Bank", "Event", "EventFolder", "AudioFile"):
        fmod._plain_directory_chain(metadata / directory)
    if fmod._property(_registered(metadata, "Bank", BANK), "name") != fmod.AIRCRAFT_GUI_BANK:
        raise fmod.FmodError("未确认 11.27 的 aircraft_gui Bank。")

    products = ready.get("product_assets")
    paths = {fmod._asset_relative(row["relative_path"]).as_posix().casefold()
             for row in products["mappings"]} if products else set()

    @lru_cache(None)
    def folder_path(guid):
        folder = _registered(metadata, "EventFolder", guid, observed)
        parents = _refs(folder, "folder")
        parent = folder_path(parents[0]) if parents else ()
        return parent + (fmod._property(folder, "name"),)

    @lru_cache(None)
    def asset_path(guid):
        return fmod._property(_registered(metadata, "AudioFile", guid, observed), "assetPath")

    overlay, rows, matched, empty_events = {}, [], set(), []
    for guid, (role, name) in VWS_EVENTS.items():
        path = metadata / "Event" / (guid + ".xml")
        fmod._cancel_assets(cancelled)
        try:
            doc = fmod._read_xml(path, observed)
            event_path, sound, audio, asset = _vws_sheet(doc, guid, role, name, BANK, folder_path, asset_path)
        except (OSError, ValueError, RecursionError) as exc:
            raise fmod.FmodError(f"VWS {role}/{name}：{exc}") from exc
        if sound is None:
            empty_events.append(event_path)
            continue
        key = asset.replace("\\", "/").casefold()
        if products and key not in paths:
            continue
        matched.add(key)
        previous = fmod._property(sound, "isAsync")
        rows.append(dict(event=name, event_path=event_path, guid=guid, module=sound.get("id"),
                         role=role, asset=asset, registered_audio_file=audio, previous=previous))
        if previous not in (None, "true", "false"):
            raise fmod.FmodError(f"VWS isAsync 的现有值无法识别：{event_path} ({previous})")
        if not products or previous == "true":
            continue
        if previous is None:
            prop = ET.Element("property", {"name": "isAsync"})
            sound.insert(len(sound.findall("property")), prop)
            ET.SubElement(prop, "value").text = "true"
        else:
            sound.find("./property[@name='isAsync']/value").text = "true"
        ET.indent(doc, space="\t")
        overlay[path] = b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(doc, encoding="utf-8") + b"\n"
    return overlay, dict(target_count=len(rows), changed_count=sum(r["previous"] != "true" for r in rows),
                         events=rows, empty_events=empty_events, unreferenced_assets=sorted(paths - matched))


def verify_overlay(ready, report, *, cancelled=None):
    """Read the installed event XML, including module ownership and its original AudioFile binding."""
    metadata = Path(ready["project_path"]).parent / "Metadata"
    count = 0
    for row in report["events"]:
        fmod._cancel_assets(cancelled)
        guid = row["guid"]
        doc = fmod._read_xml(metadata / "Event" / (guid + ".xml"), {})
        event = doc.find(f"./object[@class='Event'][@id='{guid}']")
        instruments = _played_instruments(doc, event) if event is not None else []
        sound = next((node for node in instruments if node.get("id") == row["module"]), None)
        if (sound is None or fmod._property(sound, "isAsync") != "true"
                or _refs(sound, "audioFile") != [row["registered_audio_file"]]):
            raise fmod.FmodError("写入后回读 VWS 异步失败：" + row["event_path"])
        count += 1
    return count
