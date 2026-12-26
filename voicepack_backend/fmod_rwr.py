"""Opt-in preparation of a separate FMOD RWR audition project. Never launches FMOD."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import xml.etree.ElementTree as ET
import json
import os
import re
import shutil
import stat
import sys
import threading
import uuid
from pathlib import Path

from . import fmod, product_context
from .air_voicepack import ENABLED_LANGUAGES
from .application_paths import ApplicationPaths, get_app_paths
from .project_paths import read_project_descriptor
from .storage import write_text_atomic

RADAR = "{05ab9b51-0b9f-49d0-b1c9-db6999adf4f8}"
STANDALONE = "{dacdd940-f533-45dc-82ff-2a1ed9059071}"
EXTRA_TRACK = "{2fd83255-797b-4405-a4cd-824c38640d3f}"
EXTRA_MIXER = "{99b4e675-e1ed-44d4-88e3-2cba2ae4c9d4}"
RADAR_BUS = "{d2843c0d-0a7f-4d66-910b-75d8fe1aae6e}"
STANDALONE_BEEP = "{e47a09f0-3a98-4075-b1e2-cfd10041ae63}"
# Slots are stable IDs, not path patterns. Source paths come from the saved mapping.
# The other columns describe the observed, approved July topology.
ROUTES = (
    ("radar_lock", "track", "radar_lock.wav",
     "{8d581477-7343-4eb9-9282-b986e041bd82}", "{8b2e7a08-6a6d-4f95-8598-6324c8c612f4}",
     "{0aa68fc4-97fc-4859-b56d-2dc11a743bac}", "{aabe047c-d921-4532-accf-87823cf5b68a}",
     "{7eeb1c7f-4bc4-49c9-890d-58323b20cf91}", "{8711ca8c-9eb4-45d9-b2f5-fb99be466345}",
     "{388ac830-59fb-438d-a308-52141bc9997b}"),
    ("missile_launch", "launch", "missile_launch.wav",
     "{87227b80-e750-4b76-acca-45667dcbaa1f}", "{428a4ada-bd85-4d1e-ae1c-c16075def16c}",
     "{01de2e4b-a740-43ec-9807-fec5dba6f805}", "{ab10115e-9b20-4912-98ef-679db6751b4b}",
     "{5d5e256c-b065-499c-8381-d061d45a7a37}", "{13a7ed70-f99e-4392-b6b6-d6e5ed9cc808}",
     "{f1cc18c3-9340-49c9-9a12-29aab877d5c3}"),
)


def _fail(detail):
    raise fmod.FmodError("带蜂鸣 RWR：{}".format(detail))


def _object(document, kind, identifier):
    matches = [node for node in document.findall("object") if node.get("id") == identifier]
    if len(matches) != 1 or matches[0].get("class") != kind:
        _fail("模板缺少唯一的 {} {}，未猜测替代对象。".format(kind, identifier))
    return matches[0]


def _destinations(node, name):
    matches = node.findall("./relationship[@name='%s']" % name)
    if len(matches) != 1:
        _fail("模板关系不唯一：{} / {}。".format(node.get("id"), name))
    return [child.text for child in matches[0].findall("destination")]


def _expect_destinations(node, name, expected):
    if _destinations(node, name) != list(expected):
        _fail("模板关系与已核对版本不同：{} / {}。".format(node.get("id"), name))


def _header(path, stage_info=False):
    fmod._plain_directory_chain(path)
    fmod._regular(path)
    result = product_context.wav_header(path, details=True)
    if result["codec"] != 1 or result["channels"] != 1 or result["bits"] not in (16, 24, 32):
        _fail("RWR 人声必须是 16、24 或 32 位单声道整数 PCM WAV：{}。".format(path))
    facts = {"frames": result["frames"], "sample_rate": result["sample_rate"],
             "seconds": result["frames"] / result["sample_rate"]}
    return (facts, result["fingerprint"]) if stage_info else facts


def _template(template):
    fmod._plain_directory_chain(template)
    template = fmod._regular(template).resolve()
    root = template.parent
    saved = fmod._project_info(template)
    if (Path(saved["asset_mapping"]["assets_root"]) != root / "Assets"
            or any(root / "Build" not in (Path(out), *Path(out).parents)
                   for out in saved["output_paths"])):
        _fail("模板必须使用同目录 Assets 与 Build；不将外部路径带入试制副本。")
    # Explicit absolute paths can resolve inside the template, yet escape the
    # copy when opened, so only accept relocatable default paths.
    observed = {}
    def xml(relative):
        p = root / relative
        fmod._plain_directory_chain(p)
        return fmod._read_xml(p, observed)
    workspace = xml("Metadata/Workspace.xml").find("./object[@class='Workspace']")
    if any(fmod._workspace_directory(workspace, key) not in ("", default)
           for key, default in (("sharedAudioSourceDirectory", "Assets"),
                                ("builtBanksOutputDirectory", "Build"))):
        _fail("模板使用非标准相对目录，未复制外部引用。")
    radar = xml("Metadata/Event/" + RADAR + ".xml")
    standalone = xml("Metadata/Event/" + STANDALONE + ".xml")
    event = _object(radar, "Event", RADAR)
    if (fmod._property(event, "name") != "alarm_radar"
            or _destinations(event, "groupTracks").count(EXTRA_TRACK) != 1):
        _fail("模板不是已核对的 alarm_radar 双人声轨版本。")
    extra_track = _object(radar, "GroupTrack", EXTRA_TRACK)
    _expect_destinations(extra_track, "modules", [row[4] for row in ROUTES])
    _expect_destinations(extra_track, "mixerGroup", [EXTRA_MIXER])
    _expect_destinations(_object(radar, "EventMixerGroup", EXTRA_MIXER), "output", [RADAR_BUS])
    standalone_event = _object(standalone, "Event", STANDALONE)
    if fmod._property(standalone_event, "name") != "alarm_launch_detected":
        _fail("独立导弹事件不符合模板。")
    timeline = _destinations(standalone_event, "timeline")
    if len(timeline) != 1:
        _fail("独立导弹事件的时间线不唯一。")
    _expect_destinations(_object(standalone, "Timeline", timeline[0]), "modules", [STANDALONE_BEEP])
    _expect_destinations(_object(standalone, "SingleSound", STANDALONE_BEEP), "audioFile", [ROUTES[1][5]])
    for _, parameter, name, audio_id, voice, beep_id, beep, proxy, preset, parameter_id in ROUTES:
        registered = _object(xml("Metadata/AudioFile/" + audio_id + ".xml"), "AudioFile", audio_id)
        original = _object(xml("Metadata/AudioFile/" + beep_id + ".xml"), "AudioFile", beep_id)
        if (fmod._property(registered, "assetPath") != name
                or fmod._property(registered, "channelCount") != "1"
                or fmod._property(original, "assetPath") != "gui/" + name):
            _fail("模板的人声路径与原蜂鸣路径不匹配：{}。".format(name))
        for key in ("length", "frequencyInKHz"):
            if fmod._property(registered, key) is None:
                _fail("AudioFile 缺少现有 {}，未插入新字段。".format(key))
        _expect_destinations(_object(radar, "SingleSound", voice), "audioFile", [audio_id])
        _expect_destinations(_object(radar, "SingleSound", beep), "audioFile", [beep_id])
        _expect_destinations(_object(radar, "ParameterProxy", proxy), "modules", [beep, voice])
        _expect_destinations(_object(radar, "ParameterProxy", proxy), "preset", [parameter_id])
        parameters = xml("Metadata/ParameterPreset/" + preset + ".xml")
        preset_node = _object(parameters, "ParameterPreset", preset)
        if fmod._property(preset_node, "name") != parameter:
            _fail("模板参数名称不符：{}。".format(parameter))
        _expect_destinations(preset_node, "parameter", [parameter_id])
        _object(parameters, "GameParameter", parameter_id)
        for audio in (root / "Assets" / name, root / "Assets" / "gui" / name):
            fmod._plain_directory_chain(audio)
            fmod._regular(audio)
    return template


def _sources(project, cancellation, *, language=None):
    descriptor = read_project_descriptor(project)
    if language is not None:
        descriptor = dict(descriptor, language=language)
    config = product_context.load_product_context(project, descriptor, cancellation)
    if config is None:
        raise InterruptedError("RWR preparation cancelled")
    settings, rows, config = config
    if config.get("category") != "air" or config.get("language") not in ENABLED_LANGUAGES:
        _fail("当前项目或制作语种没有已确认的空战 RWR 素材映射。")
    slots = {route[0] for route in ROUTES}
    selected = [row for row in rows if row["item_id"] in slots]
    if len(selected) != len(slots) or {row["item_id"] for row in selected} != slots:
        _fail("没有同时找到敌跟踪与敌导弹两个权威导出槽位。")
    paths = product_context.export_paths(project, settings, selected, config)
    rows = []
    for slot, parameter, target, audio_id, *_ in ROUTES:
        src = paths[slot]
        facts, fingerprint = _header(src, stage_info=True)
        rows.append({"slot": slot, "parameter": parameter, "source": str(src),
                     "target": "Assets/" + target, "metadata": "Metadata/AudioFile/" + audio_id + ".xml",
                     "audio": facts, "source_identity": fingerprint})
    if rows[0]["source_identity"][:2] == rows[1]["source_identity"][:2]:
        _fail("两个槽位解析到同一文件，未用一个素材覆盖两处。")
    return rows


def _files(template, cancellation):
    """Enumerate only editable sources, not built banks/profile/cache/backup."""
    root = template.parent
    out = {}
    def gather(path):
        fmod._cancel_assets(cancellation.is_set)
        item = path.lstat()
        if path.is_symlink() or getattr(item, "st_file_attributes", 0) & 0x400:
            _fail("模板包含链接：{}。".format(path))
        if stat.S_ISDIR(item.st_mode):
            for child in sorted(path.iterdir()):
                gather(child)
        else:
            out[path.relative_to(root)] = fmod._identity(fmod._regular(path))
    gather(template)
    for name in ("Assets", "Metadata", "Mixing Desk", "Scripts"):
        directory = root / name
        if directory.exists() or directory.is_symlink():
            gather(directory)
    return out


def _copy_checked(src, dst, identity, cancellation, identify=fmod._identity):
    fmod._cancel_assets(cancellation.is_set)
    fmod._regular(src)
    if identify(src) != identity:
        _fail("源文件在预览后改变：{}。".format(src))
    dst.parent.mkdir(parents=True, exist_ok=True)
    with src.open("rb") as source, dst.open("xb") as target:
        while True:
            fmod._cancel_assets(cancellation.is_set)
            block = source.read(1024 * 1024)
            if not block:
                break
            target.write(block)
    if identify(src) != identity or dst.stat().st_size != src.stat().st_size:
        _fail("源文件在复制期间改变：{}。".format(src))


def _patch_audio_file(stage, row):
    path = stage / row["metadata"]
    value = path.read_bytes()
    audio = row["audio"]
    # Template structure was parsed/verified; replace only the text cells and
    # preserve byte-for-byte all other XML (including comments/whitespace).
    edits = {"length": format(audio["seconds"], ".17g"),
             "frequencyInKHz": format(audio["sample_rate"] / 1000, ".12g")}
    for field, replacement in edits.items():
        target = rb'(<property name="' + field.encode("ascii") + rb'">\s*<value>)[^<]+(</value>)'
        value, count = re.subn(target, lambda m: m[1] + replacement.encode("ascii") + m[2], value)
        if count != 1:
            _fail("未找到唯一的音频属性文本：{} / {}。".format(path, field))
    path.write_bytes(value)
    document = fmod._read_xml(path, {})
    for field, replacement in edits.items():
        if (len(document.findall("object")) != 1
                or fmod._property(document.find("object"), field) != replacement):
            _fail("写入后无法核实 {}。".format(path))

RWR_BANK_NAMES = ("aircraft_gui.bank", "aircraft_gui.assets.bank")


def selected_rwr_project(selection):
    """Use the selected path only; detect the July profile by actual metadata."""
    if not selection.get("project_path"):
        return None
    project = fmod._absolute(selection["project_path"])
    root = project.parent
    fmod._plain_directory_chain(project)
    fmod._regular(project)
    radar_path = root / "Metadata/Event" / (RADAR + ".xml")
    expected_audio = [root / "Metadata/AudioFile" / (row[3] + ".xml") for row in ROUTES]
    recognized = any(path.exists() or path.is_symlink() for path in expected_audio)
    if not recognized and (radar_path.exists() or radar_path.is_symlink()):
        fmod._plain_directory_chain(radar_path)
        radar = fmod._read_xml(radar_path, {})
        recognized = any(o.get("id") == EXTRA_TRACK for o in radar.findall("./object"))
    if not recognized:
        return None  # Ordinary project, no RWR modifications.
    if selection.get("source") != "project":
        _fail("已找到带蜂鸣 RWR 结构；请在当前项目中显式选择要构建的 .fspro，不自动改全局默认工程。")
    try:
        return _template(project)
    except (OSError, ValueError) as exc:
        raise fmod.FmodError("选定 FMOD 工程的带蜂鸣 RWR 路由不完整：{}".format(exc)) from exc

def apply_working_copy(engine, rows, synchronized, cancellation, *, backup_base=None):
    """Update only two voices and their metadata in the selected reusable copy."""
    engine_file = Path(engine["project_path"])
    root = engine_file.parent
    if len(rows) != 2:
        _fail("必须同时提供两条 RWR 成品。")
    keymap = tuple((x["slot"], x["target"], x["metadata"]) for x in rows)
    required = tuple((r[0], "Assets/" + r[2], "Metadata/AudioFile/" + r[3] + ".xml") for r in ROUTES)
    if keymap != required:
        _fail("RWR 更新范围与已核实模板不一致。")
    backup_base = fmod._absolute(backup_base or get_app_paths().cache_dir / "fmod-rwr-backups")
    if (root in (backup_base, *backup_base.parents) or
            backup_base.drive.casefold() != root.drive.casefold()):
        _fail("RWR 备份须位于 FMOD 工程之外、与工程在同一磁盘，以便原子替换。")
    fmod._plain_directory_chain(backup_base)
    backup = backup_base / uuid.uuid4().hex
    backup.mkdir(parents=True, exist_ok=False)
    temps = backup / "prepared"
    replaced = []
    pending = []
    metadata_updates = {}
    def stamp(path):
        return product_context.file_identity(path.stat())
    try:
        # Preserve bytes of old banks in the reused copy; originals are never opened.
        # No synthesis or WAV rewrite is done for files which already match.
        for path, identity in engine["baseline"].items():
            old = Path(path)
            if root not in old.parents or old.stat().st_nlink > 1:
                _fail("现有 Bank 指向工作副本之外或有硬链接。")
            _copy_checked(old, backup / "previous_banks" / old.relative_to(root), identity, cancellation)
        for row in rows:
            old, xml = root / row["target"], root / row["metadata"]
            src = Path(row["source"])
            fmod._plain_directory_chain(old)
            fmod._plain_directory_chain(xml)
            if stamp(src) != row["source_identity"]:
                _fail("成品在同步期间已变化。")
            hold = temps / row["metadata"]
            expected_xml = fmod._identity(fmod._regular(xml))
            if synchronized["metadata_identities"].get(str(xml)) != expected_xml:
                _fail("RWR 元数据在匹配以后变化。")
            hold.parent.mkdir(parents=True, exist_ok=True)
            hold.write_bytes(xml.read_bytes())
            _patch_audio_file(temps, row)
            if hold.read_bytes() != xml.read_bytes():
                pending.append((xml, hold, expected_xml))
            old_id = fmod._identity(fmod._regular(old))
            same = src.stat().st_size == old.stat().st_size and src.read_bytes() == old.read_bytes()
            if not same:
                staged_audio = temps / row["target"]
                _copy_checked(src, staged_audio, row["source_identity"], cancellation, identify=stamp)
                if _header(staged_audio) != row["audio"]:
                    _fail("RWR 人声复制后规格不一致。")
                pending.append((old, staged_audio, old_id))
            if stamp(src) != row["source_identity"]:
                _fail("成品在 RWR 复制期间已变化。")
        for path, _, identity in pending:
            _copy_checked(path, backup / "originals" / path.relative_to(root), identity, cancellation)
        for path, prepared, identity in pending:
            fmod._cancel_assets(cancellation.is_set)
            if fmod._identity(fmod._regular(path)) != identity:
                _fail("工作副本已变化，未覆盖。")
            os.replace(prepared, path)
            replaced.append((path, fmod._identity(path)))
            if path.suffix == ".xml":
                metadata_updates[str(path)] = fmod._identity(path)
        fmod._cancel_assets(cancellation.is_set)
        for row in rows:
            if stamp(Path(row["source"])) != row["source_identity"]:
                _fail("成品在发布期间已变化。")
    except Exception as exc:
        failures = []
        for path, identity in reversed(replaced):
            try:
                if fmod._identity(path) != identity:
                    _fail("工作副本被其他操作改变，未覆盖。")
                restore = temps / ("restore-" + uuid.uuid4().hex)
                source = backup / "originals" / path.relative_to(root)
                _copy_checked(source, restore, fmod._identity(source), threading.Event())
                os.replace(restore, path)
            except (OSError, ValueError) as recovery:
                failures.append("{}: {}".format(path, recovery))
        if failures:
            raise fmod.FmodError("RWR 恢复不完整，备份：{}；{}".format(backup, "; ".join(failures))) from exc
        raise
    if temps.is_dir():
        shutil.rmtree(temps)
    if metadata_updates:
        metadata_updates[str(root / "Metadata/AudioFile")] = fmod._identity(root / "Metadata/AudioFile")
    guards = {str(Path(row["source"])): fmod._identity(Path(row["source"])) for row in rows}
    guards.update({str(root / row["target"]): fmod._identity(root / row["target"]) for row in rows})
    return metadata_updates, str(backup), guards



def _beep_seconds(path):
    fmod._plain_directory_chain(path)
    path = fmod._regular(path)
    # The July project gives its original Vorbis assets a .wav extension.
    with path.open("rb") as audio:
        header = audio.read(27)
        if header.startswith(b"OggS"):
            packet = audio.read(header[26] + 16)[header[26]:]
            rate = int.from_bytes(packet[12:16], "little")
            size = audio.seek(0, os.SEEK_END)
            audio.seek(max(0, size - 65307))
            ending = audio.read()
            last = ending.rfind(b"OggS")
            if (packet.startswith(b"\x01vorbis") and rate and last >= 0
                    and len(ending) - last >= 27 and ending[last + 5] & 4
                    and ending[last + 14:last + 18] == header[14:18]):
                frames = int.from_bytes(ending[last + 6:last + 14], "little", signed=True)
                if frames > 0:
                    return frames / rate
            raise fmod.FmodError(f"无法读取原版蜂鸣的 Vorbis 时长：{path}")
    facts = product_context.wav_header(path, details=True)
    return facts["frames"] / facts["sample_rate"]


def _linked_object(document, source, relation, kind):
    ids = _destinations(source, relation)
    if len(ids) != 1:
        raise fmod.FmodError(f"RWR 循环关闭：无法定位唯一的 {relation}。")
    return _object(document, kind, ids[0])


def _xml_property(node, name, value):
    prop = node.find(f"./property[@name='{name}']")
    if prop is None:
        prop = ET.SubElement(node, "property", {"name": name})
        ET.SubElement(prop, "value")
    prop.find("value").text = value


def _append_destination(node, name, identifier):
    rel = node.find(f"./relationship[@name='{name}']")
    if rel is None:
        rel = ET.Element("relationship", {"name": name})
        # FMOD lists timeline modules before its loop markers.
        marker = node.find("./relationship[@name='markers']")
        if marker is None:
            node.append(rel)
        else:
            node.insert(list(node).index(marker), rel)
    if not any(item.text == identifier for item in rel.findall("destination")):
        ET.SubElement(rel, "destination").text = identifier


def _add_author_track(document, event, route, beep_seconds, voice_seconds, *, radar_range=None):
    is_radar = event.get("id") == RADAR
    event_id = event.get("id")
    def new_id(label):
        return "{" + str(uuid.uuid5(uuid.UUID(event_id.strip("{}")), "rwr-no-loop/" + label)) + "}"

    if is_radar:
        track_id = "{bc62aea9-1af8-49bb-9e30-b7d79c452749}"
        sound_id = "{d208836c-ebda-48c9-809b-0319bd57e300}"
        mixer_id = "{63bcfe56-8c24-4257-ae94-f14dec205243}"
        chain_id = "{bfcf5ed9-0161-4691-9aa9-18ffc131e0e0}"
        panner_id = "{1d6e8c47-1b69-47e8-8294-ac9f8cc483de}"
        fader_id = "{698b4905-5e38-437f-9a3c-1c8b36dda499}"
    else:
        track_id, chain_id, panner_id, fader_id = map(new_id, ("track", "chain", "panner", "fader"))
        sound_id = "{6dc2414c-9993-4cec-8066-50d4e6270253}"
        mixer_id = "{ccbd748a-8e5e-4605-9428-2329e283d130}"

    timeline = _linked_object(document, event, "timeline", "Timeline")
    region = _linked_object(document, timeline, "markers", "LoopRegion")
    expected_region = ("{a39ccfe4-fd53-4603-978f-66a68bd99f63}" if is_radar
                       else "{4aedef2e-cee4-4c79-9fd4-5f264b824c2e}")
    _expect_destinations(region, "timeline", [timeline.get("id")])
    if region.get("id") != expected_region:
        raise fmod.FmodError("RWR 循环关闭：无法确认作者指定的 LoopRegion。")
    event_mixer = _linked_object(document, event, "mixer", "EventMixer")
    master = _linked_object(document, event_mixer, "masterBus", "EventMixerMaster")
    if is_radar and master.get("id") != RADAR_BUS:
        raise fmod.FmodError("RWR 循环关闭：雷达主总线与作者接线不符。")

    automatable = _linked_object(document, event, "automatableProperties", "EventAutomatableProperties")
    _xml_property(automatable, "voiceStealing", "4")
    voice_stealing = automatable.find("./property[@name='voiceStealing']")
    max_voices = automatable.find("./property[@name='maxVoices']")
    automatable.remove(voice_stealing)
    automatable.insert(list(automatable).index(max_voices) + 1, voice_stealing)
    _xml_property(region, "position", format(beep_seconds, ".17g"))
    _xml_property(region, "length", format(voice_seconds, ".17g"))

    new_objects = []
    for kind, identifier in (("GroupTrack", track_id), ("SingleSound", sound_id),
                             ("EventMixerGroup", mixer_id), ("MixerBusEffectChain", chain_id),
                             ("MixerBusPanner", panner_id), ("MixerBusFader", fader_id)):
        if document.find(f"./object[@id='{identifier}']") is not None:
            raise fmod.FmodError(f"RWR 循环关闭：作者接线对象已存在，未重复插入：{identifier}")
        new_objects.append(ET.Element("object", {"class": kind, "id": identifier}))
    track, voice, mixer, chain, _, _ = new_objects
    for name, value in (
        ("start", format(max(0.05, beep_seconds), ".17g")),
        ("length", format(max(0.2, voice_seconds), ".17g")),
        ("isAsync", "true"), ("isCutoff", "false"), ("looping", "false"),
    ):
        _xml_property(voice, name, value)
    # The July project already registers the same two voices at distinct asset paths.
    _append_destination(voice, "audioFile", route[3])
    if radar_range is not None:
        # Moving from the track parameter to the timeline must not make the
        # tracking line play on unrelated contact or launch alerts.
        condition_id = new_id("track-condition")
        condition = ET.Element("object", {"class": "ParameterCondition", "id": condition_id})
        _xml_property(condition, "minimum", radar_range[0])
        _xml_property(condition, "maximum", radar_range[1])
        _append_destination(condition, "parameter", route[-1])
        _append_destination(voice, "triggerConditions", condition_id)
        new_objects.append(condition)
    _append_destination(track, "modules", sound_id)
    _append_destination(track, "mixerGroup", mixer_id)
    _xml_property(mixer, "volume", "10" if is_radar else "6")
    _xml_property(mixer, "name", "alram_track" if is_radar else "alram_launch")
    _append_destination(mixer, "effectChain", chain_id)
    _append_destination(mixer, "panner", panner_id)
    _append_destination(mixer, "output", master.get("id"))
    _append_destination(chain, "effects", fader_id)
    _append_destination(timeline, "modules", sound_id)
    _append_destination(event, "groupTracks", track_id)
    if is_radar:
        group_tracks = event.find("./relationship[@name='groupTracks']")
        last = group_tracks[-1]
        group_tracks.remove(last)
        group_tracks.insert(2, last)
    offset = list(document).index(region)
    for index, node in enumerate(new_objects, offset):
        document.insert(index, node)


def no_loop_event_overlay(engine, rows=None, *, observed=None):
    """Apply the author's timeline routes to the July template in memory."""
    root = Path(engine["project_path"]).parent
    paths = [root / "Metadata/Event" / (identifier + ".xml") for identifier in (RADAR, STANDALONE)]
    docs = []
    if observed is None:
        observed = {}
    for path in paths:
        fmod._plain_directory_chain(path)
        docs.append(fmod._read_xml(path, observed))
    radar, standalone = docs
    radar_event = _object(radar, "Event", RADAR)
    launch_event = _object(standalone, "Event", STANDALONE)
    if [fmod._property(event, "name") for event in (radar_event, launch_event)] != [
        "alarm_radar", "alarm_launch_detected",
    ]:
        raise fmod.FmodError("RWR 循环关闭：目标事件不匹配。")

    track, missile = ROUTES
    for route in ROUTES:
        beep = _object(radar, "SingleSound", route[6])
        _expect_destinations(beep, "audioFile", [route[5]])
        _xml_property(beep, "looping", "false")
    launch_beep = _object(standalone, "SingleSound", STANDALONE_BEEP)
    _expect_destinations(launch_beep, "audioFile", [missile[5]])
    _expect_destinations(_linked_object(standalone, launch_event, "timeline", "Timeline"),
                         "modules", [STANDALONE_BEEP])
    _xml_property(launch_beep, "looping", "false")
    if launch_beep.find("./property[@name='start']") is not None:
        _xml_property(launch_beep, "start", "0")

    old_track = _object(radar, "SingleSound", track[4])
    _expect_destinations(old_track, "audioFile", [track[3]])
    threshold = fmod._property(old_track, "start")
    range_end = format(float(threshold) + float(fmod._property(old_track, "length")), ".17g")
    old_group = _object(radar, "GroupTrack", EXTRA_TRACK)
    track_proxy = _object(radar, "ParameterProxy", track[7])
    _expect_destinations(old_group, "modules", [track[4], missile[4]])
    _expect_destinations(track_proxy, "modules", [track[6], track[4]])
    for owner in (old_group, track_proxy):
        modules = owner.find("./relationship[@name='modules']")
        modules.remove(next(dest for dest in modules if dest.text == track[4]))
    radar.remove(old_track)
    # The author's second timeline belongs to the standalone event. Keep the
    # separate launch-parameter voice on its existing path within alarm_radar.
    _xml_property(_object(radar, "SingleSound", missile[4]), "looping", "false")

    voices = ({row["slot"]: row["audio"]["seconds"] for row in rows} if rows is not None
              else {route[0]: _header(root / "Assets" / route[2])["seconds"] for route in ROUTES})
    for doc, event, route in ((radar, radar_event, track), (standalone, launch_event, missile)):
        beep_seconds = _beep_seconds(root / "Assets/gui" / route[2])
        _add_author_track(doc, event, route, beep_seconds, voices[route[0]],
                          radar_range=(threshold, range_end) if doc is radar else None)
        ET.indent(doc, space="\t")
    return dict(zip(paths, (ET.tostring(doc, encoding="utf-8", xml_declaration=True) for doc in docs)))


@contextmanager
def temporary_event_overlay(overlay, backup, cancelled=None, *, expected=None):
    """The caller holds the build lease; restore the stock routes on every exit."""
    originals, applied = {}, {}
    backup = Path(backup) / "event_originals"
    backup.mkdir(parents=True, exist_ok=False)
    for path in overlay:
        identity = fmod._identity(path)
        if expected is not None and identity != expected[str(path)]:
            raise fmod.FmodError("RWR 事件在准备后改变，未覆盖。")
        originals[path] = (path.read_bytes(), identity)
        (backup / path.name).write_bytes(originals[path][0])
    try:
        for path, data in overlay.items():
            fmod._cancel_assets(cancelled)
            if fmod._identity(path) != originals[path][1]:
                raise fmod.FmodError("RWR 事件在构建前改变，未覆盖。")
            write_text_atomic(path, data.decode("utf-8"), newline="")
            applied[path] = fmod._identity(path)
        yield
    finally:
        failures = []
        for path, identity in reversed(list(applied.items())):
            try:
                if fmod._identity(path) != identity:
                    raise fmod.FmodError("临时 RWR 事件被其他操作改变，未覆盖。")
                write_text_atomic(path, originals[path][0].decode("utf-8"), newline="")
            except (OSError, ValueError) as exc:
                failures.append("{}: {}".format(path, exc))
        if failures:
            raise fmod.FmodError("RWR 接线恢复不完整，原文件备份：{}；{}".format(
                backup, "; ".join(failures)))


def run_rwr(project, template, *, staging_parent=None, cancellation=None):
    """Preview by default. With staging_parent, prepare one new copy (no launch)."""
    cancellation = threading.Event() if cancellation is None else cancellation
    project = fmod._absolute(project)
    template = fmod._absolute(template)
    fmod._plain_directory_chain(project)
    fmod._plain_directory_chain(template)
    if not project.is_dir():
        _fail("项目目录不存在。")
    project = project.resolve()
    with fmod._lease_guard(template):
        template = _template(template)
        rows = _sources(project, cancellation)
        payload = {"operation": "prepare_rwr_with_beep", "template": str(template),
                   "prepared_project": None,
                   "tracks": [{k: v for k, v in row.items() if k != "source_identity"} for row in rows]}
        if staging_parent is None:
            return payload
        parent = fmod._absolute(staging_parent)
        fmod._plain_directory_chain(parent)
        if not parent.is_dir():
            _fail("试制输出父目录必须已存在。")
        parent = parent.resolve()
        if any(where in (parent, *parent.parents) for where in (project, template.parent)):
            _fail("试制副本不能放在 Vocalis 项目或 FMOD 模板内部。")
        manifest = _files(template, cancellation)
        token = uuid.uuid4().hex
        stage = parent / (".vocalis-rwr-preparing-" + token)
        output = parent / ("rwr-with-beep-" + token)
        stage.mkdir()
        try:
            replacements = {Path(r["target"]): r for r in rows}
            # Original assets were already seen and are tracked by manifest; for
            # these two stage paths copy the authoritative output directly.
            for relative, identity in manifest.items():
                if relative in replacements:
                    row = replacements[relative]
                    def stamp(path):
                        return product_context.file_identity(path.stat())
                    _copy_checked(Path(row["source"]), stage / relative, row["source_identity"],
                                  cancellation, identify=stamp)
                    if _header(stage / relative) != row["audio"]:
                        _fail("试制人声音频复制后格式不一致。")
                else:
                    _copy_checked(template.parent / relative, stage / relative, identity, cancellation)
            for row in rows:
                _patch_audio_file(stage, row)
            _template(stage / template.name)
            if _files(template, cancellation) != manifest or _sources(project, cancellation) != rows:
                _fail("准备期间模板或成品变化，没有发布试制副本。")
            fmod._cancel_assets(cancellation.is_set)
            if output.exists():
                _fail("试制输出目录已存在，未覆盖。")
            stage.rename(output)
        except BaseException:
            # This scope owns only the unique stage directory that it created.
            shutil.rmtree(stage)
            raise
        payload["prepared_project"] = str(output / template.name)
        return payload


def main(argv=None):
    parser = argparse.ArgumentParser(description="准备带原版蜂鸣的 FMOD RWR 独立工程，不打开或构建 FMOD。")
    parser.add_argument("--project", required=True, help="Vocalis 空战项目目录")
    parser.add_argument("--template", required=True, help="已调过 RWR 的 FMOD .fspro 模板")
    parser.add_argument("--staging-parent", help="独立试制父目录；必须已存在")
    parser.add_argument("--prepare-copy", action="store_true", help="显式写出副本；默认仅预览")
    args = parser.parse_args(argv)
    if bool(args.staging_parent) != args.prepare_copy:
        parser.error("--prepare-copy 和 --staging-parent 必须一起给出；否则省略两项仅预览。")
    try:
        print(json.dumps(run_rwr(args.project, args.template, staging_parent=args.staging_parent),
                         ensure_ascii=False, indent=2))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
