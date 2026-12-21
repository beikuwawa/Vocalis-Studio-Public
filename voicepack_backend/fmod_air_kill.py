"""Attach the optional finished air-kill WAVs to the November 27 plane event."""
from math import isfinite
from pathlib import Path
import uuid
import xml.etree.ElementTree as ET

from . import fmod, product_context
from .air_voicepack import KILL_EFFECT_FILENAMES


EVENT_ID = "{99d19487-6854-4dee-8ad5-2fa49ca03944}"
PRODUCT_NAMES = {name.casefold(): name for name in KILL_EFFECT_FILENAMES}


def product_directory_stamp(project, config, settings):
    from .export_settings import export_directory
    from .project_paths import project_record

    directory = export_directory(project, config, settings, language=config["language"], air=True)
    stamps = []
    for path in (directory, project_record(project, "export_settings.json")):
        try:
            stamps.append(path.stat().st_mtime_ns)
        except FileNotFoundError:
            stamps.append(None)
    return stamps


def products(project, config, settings):
    from .export_settings import export_directory

    directory = export_directory(project, config, settings, language=config["language"], air=True)
    fmod._plain_directory_chain(directory)
    if not directory.is_dir():
        return []
    sources, issues = inspect_candidates(directory.iterdir())
    if issues:
        raise fmod.FmodError(issues[0]["current_path"] + "：" + issues[0]["message"])
    return sources


def inspect_candidates(paths):
    """Inspect optional files once, in instrument order, using the audit's inventory when available."""
    candidates = {}
    for path in paths:
        name = PRODUCT_NAMES.get(path.name.casefold())
        if name is not None:
            candidates.setdefault(name, []).append(path)
    sources, issues = [], []
    for name in KILL_EFFECT_FILENAMES:
        matches = candidates.get(name)
        if not matches:
            continue
        if len(matches) > 1:
            issues.append(dict(trigger=name, status="conflict", current_path="\n".join(map(str, matches)),
                               message="击杀音效正式位置存在多个同名文件。"))
            continue
        path = matches[0]
        try:
            fmod._regular(path)
            facts = product_context.wav_header(path, details=True)
            sources.append({"name": name, "source": str(path), "source_identity": facts["fingerprint"],
                            "rate": facts["sample_rate"], "channels": facts["channels"],
                            "seconds": facts["frames"] / facts["sample_rate"]})
        except (OSError, ValueError) as exc:
            issues.append(dict(trigger=name, status="unreadable" if isinstance(exc, OSError) else "invalid",
                               current_path=str(path), message=str(exc)))
    return sources, issues


def _guid(tag):
    return "{%s}" % uuid.uuid5(uuid.UUID(EVENT_ID), "Vocalis/air-kill/" + tag)


def _refs(obj, relation):
    return [dest.text for dest in obj.findall(f"./relationship[@name='{relation}']/destination")]


def _property(node, key, value):
    ET.SubElement(ET.SubElement(node, "property", name=key), "value").text = str(value)


def _rel(node, key, *targets):
    relation = ET.SubElement(node, "relationship", name=key)
    for target in targets:
        ET.SubElement(relation, "destination").text = target


def _add_audio_track(doc, event, master_id, multi_id):
    track_id = _guid("track")
    bus_id = _guid("mixer-group")
    chain_id = _guid("effect-chain")
    fader_id = _guid("fader")
    panner_id = _guid("panner")
    track = ET.SubElement(doc, "object", {"class": "GroupTrack", "id": track_id})
    _rel(track, "modules", multi_id)
    _rel(track, "mixerGroup", bus_id)
    ET.SubElement(event.find("./relationship[@name='groupTracks']"), "destination").text = track_id

    bus = ET.SubElement(doc, "object", {"class": "EventMixerGroup", "id": bus_id})
    _property(bus, "volume", "6")
    _property(bus, "name", "Audio 1")
    _rel(bus, "effectChain", chain_id)
    _rel(bus, "panner", panner_id)
    _rel(bus, "output", master_id)
    chain = ET.SubElement(doc, "object", {"class": "MixerBusEffectChain", "id": chain_id})
    _rel(chain, "effects", fader_id)
    ET.SubElement(doc, "object", {"class": "MixerBusFader", "id": fader_id})
    ET.SubElement(doc, "object", {"class": "MixerBusPanner", "id": panner_id})


def _event_sounds(event, objects, directory, observed):
    """Locate the stock sound and any existing playlist by their track and timeline, not track order."""
    timelines = _refs(event, "timeline")
    timeline = objects.get(timelines[0]) if len(timelines) == 1 else None
    if timeline is None or timeline.get("class") != "Timeline":
        raise fmod.FmodError("击杀事件的时间轴缺失或不唯一。")
    scheduled = _refs(timeline, "modules")
    owners = {}
    for track_id in _refs(event, "groupTracks"):
        track = objects.get(track_id)
        if track is None or track.get("class") != "GroupTrack":
            raise fmod.FmodError("击杀事件有无法确认的音轨引用。")
        for module_id in _refs(track, "modules"):
            owners.setdefault(module_id, []).append(track)

    stock, playlists = [], []
    for key in dict.fromkeys([*owners, *scheduled]):
        node = objects.get(key)
        if node is None:
            raise fmod.FmodError(f"击杀事件缺少音轨模块：{key}")
        if node.get("class") == "MultiSound":
            playlists.append(node)
        elif node.get("class") == "SingleSound" and key in scheduled:
            files = _refs(node, "audioFile")
            if len(files) != 1 or files[0] != "{%s}" % uuid.UUID(files[0]):
                raise fmod.FmodError("击杀事件原始 SingleSound 的 AudioFile 不唯一。")
            registration = fmod._read_xml(directory / (files[0] + ".xml"), observed)
            original = registration.find(f"./object[@class='AudioFile'][@id='{files[0]}']")
            if original is not None and fmod._property(original, "assetPath") == "gui/obj_complete.wav":
                stock.append((node, registration, original))
    if len(stock) != 1:
        raise fmod.FmodError("击杀事件中引用 gui/obj_complete.wav 的原单声缺失或不唯一。")
    if len(playlists) > 1:
        raise fmod.FmodError("击杀事件存在多个 MultiSound，无法唯一确定击杀音效目标。")
    sound, registration, original = stock[0]
    for node in [sound, *playlists]:
        key = node.get("id")
        if len(owners.get(key, [])) != 1 or scheduled.count(key) != 1:
            raise fmod.FmodError(f"不能确认击杀事件中 {node.get('class')} 的音轨与时间轴归属：{key}")
    playlist = None
    if playlists:
        multi = playlists[0]
        playlist = (multi, owners[multi.get("id")][0])
    return timeline, sound, registration, original, playlist


def _check_playlist(multi, track, objects, master, end):
    key = multi.get("id")
    buses = _refs(track, "mixerGroup")
    bus = objects.get(buses[0]) if len(buses) == 1 else None
    if (_refs(track, "modules") != [key] or bus is None or bus.get("class") != "EventMixerGroup"
            or _refs(bus, "output") != [master]
            or any(buses[0] in _refs(other, "mixerGroup") for other in objects.values()
                   if other.get("class") == "GroupTrack" and other is not track)):
        raise fmod.FmodError(f"已有 MultiSound 不在独立接至事件 Master 的音轨上：{key}")
    if _refs(multi, "sounds") or len(multi.findall("./relationship[@name='sounds']")) > 1:
        raise fmod.FmodError(f"已有 MultiSound 包含素材或播放列表不唯一，未覆盖：{key}")
    try:
        aligned = float(fmod._property(multi, "start", "0")) == 0 and float(fmod._property(multi, "length")) == end
    except (TypeError, ValueError):
        aligned = False
    if not aligned:
        raise fmod.FmodError(f"已有 MultiSound 与原击杀时间轴边界不一致：{key}")
    if (fmod._property(multi, "isAsync") != "true" or fmod._property(multi, "looping", "false") != "false"
            or fmod._property(multi, "playlistMode") is not None or fmod._property(multi, "playCount", "1") != "1"):
        raise fmod.FmodError(f"无法确认已有 MultiSound 为异步、默认随机且不循环播放：{key}")


def _prepare_instrument(plan, bank_id, sources, observed):
    """Only resolve and edit the in-memory event. No material writes during preflight."""
    from .fmod_rwr import _append_destination
    root = Path(plan["project_path"]).parent
    path = root / "Metadata/Event" / (EVENT_ID + ".xml")
    doc = fmod._read_xml(path, observed)
    objects = {node.get("id"): node for node in doc.findall("object")}
    event = objects.get(EVENT_ID)
    multi_id = _guid("playlist")
    if multi_id in objects:
        raise fmod.FmodError(f"选定工程保留有未还原的击杀音效接线，请恢复该事件的原件：{path}")
    if not sources:
        return None
    if (event is None or event.get("class") != "Event" or fmod._property(event, "name") != "enemy_destr_by_plane"
            or _refs(event, "banks") != [bank_id]):
        raise fmod.FmodError(f"击杀音效事件不属于预期的 aircraft_gui：{path}")
    if len(objects) != len(doc.findall("object")):
        raise fmod.FmodError("击杀事件含有重复对象 ID，无法唯一确认接线。")
    directory = root / "Metadata/AudioFile"
    timeline, sound, registration, original, playlist = _event_sounds(event, objects, directory, observed)
    folder = _refs(original, "masterAssetFolder")
    if len(folder) != 1:
        raise fmod.FmodError("击杀事件原 AudioFile 的素材目录不唯一。")

    master_tracks = _refs(event, "masterTrack")
    master_track = objects.get(master_tracks[0]) if len(master_tracks) == 1 else None
    buses = _refs(master_track, "mixerGroup") if master_track is not None else []
    if len(buses) != 1 or objects.get(buses[0]) is None or objects[buses[0]].get("class") != "EventMixerMaster":
        raise fmod.FmodError("无法确认击杀事件的 Master 输出音轨。")
    try:
        end = float(fmod._property(sound, "start", "0")) + float(fmod._property(sound, "length"))
    except (TypeError, ValueError) as exc:
        raise fmod.FmodError("无法读取原击杀单声的时间轴边界。") from exc
    if not isfinite(end) or end <= 0:
        raise fmod.FmodError("原击杀单声的时间轴边界无效。")

    if playlist is None:
        if any(node.get("class") == "EventMixerGroup" and fmod._property(node, "name") == "Audio 1"
               for node in objects.values()):
            raise fmod.FmodError("已有 Audio 1 音轨，但未找到可确认的空 MultiSound，未重复创建。")
        if any(_guid(tag) in objects for tag in ("track", "mixer-group", "effect-chain", "fader", "panner")):
            raise fmod.FmodError("击杀音轨的预留对象 ID 已占用，未创建新音轨。")
        _add_audio_track(doc, event, buses[0], multi_id)
        multi = ET.SubElement(doc, "object", {"class": "MultiSound", "id": multi_id})
        _property(multi, "start", "0")
        _property(multi, "length", format(end, ".15g"))
        _property(multi, "isAsync", "true")
        _property(multi, "looping", "false")
        _append_destination(timeline, "modules", multi_id)
    else:
        multi, track = playlist
        _check_playlist(multi, track, objects, buses[0], end)
    return path, doc, objects, multi, registration, folder


def apply(plan, bank_id, sources, gain, stack, observed, overlay):
    from .fmod_rwr import _append_destination, _xml_property
    from .rwr_eagle import _temporary_file, _xml_bytes

    prepared = _prepare_instrument(plan, bank_id, sources, observed)
    if prepared is None:
        return {"count": 0}
    path, doc, objects, multi, registration, folder = prepared
    root = Path(plan["project_path"]).parent
    directory = root / "Metadata/AudioFile"
    multi_id = multi.get("id")
    if fmod._property(multi, "volume") != format(gain, "g"):
        _xml_property(multi, "volume", format(gain, "g"))
    # FMOD 2.02's default shuffle picks one random playlist entry per trigger.
    for row in sources:
        name = row["name"]
        audio_id = _guid("asset/" + name)
        asset = "vocalis_kill_" + name
        child_id = _guid("sound/" + name)
        if child_id in objects:
            raise fmod.FmodError(f"击杀音效模块 ID 已占用：{child_id}")
        _append_destination(multi, "sounds", child_id)
        child = ET.SubElement(doc, "object", {"class": "SingleSound", "id": child_id})
        _rel(child, "audioFile", audio_id)
        audio_doc = ET.Element("objects", registration.attrib)
        node = ET.SubElement(audio_doc, "object", {"class": "AudioFile", "id": audio_id})
        for key, value in (("assetPath", asset), ("frequencyInKHz", row["rate"] / 1000),
                           ("channelCount", row["channels"]), ("length", row["seconds"])):
            _property(node, key, value)
        _rel(node, "masterAssetFolder", *folder)
        stack.enter_context(_temporary_file(root / "Assets" / asset, source=row))
        stack.enter_context(_temporary_file(directory / (audio_id + ".xml"), content=_xml_bytes(audio_doc)))
    overlay[path] = _xml_bytes(doc)
    return {"count": len(sources), "event": EVENT_ID, "instrument": multi_id, "gain_db": gain,
            "files": [row["name"] for row in sources]}
