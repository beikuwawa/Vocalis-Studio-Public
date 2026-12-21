"""Temporary, bank-scoped event and voice assets for the 11.27 aircraft project."""
import math
import os
import shutil
import uuid
import xml.etree.ElementTree as ET
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace

from . import fmod, fmod_rwr, product_context
from .fmod_air_profile import RWR_ROUTES
from .rwr_eagle_common import new_id
from .rwr_eagle_launch import adapt_launch
from .rwr_eagle_profile import EVENTS, PARAMETER_PRESETS
from .rwr_eagle_radar import adapt_radar


BANK = "{d5bab5d0-c653-4e3b-a5f0-e5711c067d7d}"
STUDIO_VERSIONS = ("2.02.22", "2.02.26")


def recognizes(project_file):
    events = Path(project_file).parent / "Metadata" / "Event"
    names = ("alarm_launch_detected_ch_s740", "alarm_radar_app_f9_5")
    return all((events / (EVENTS[name] + ".xml")).is_file() for name in names)


def _xml_bytes(root):
    ET.indent(root, space="\t")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


@contextmanager
def _temporary_file(path, *, content=None, source=None):
    fmod._plain_directory_chain(path)
    # Exclusive creation leaves existing registrations and assets untouched.
    target = path.open("xb")
    identity = None
    try:
        with target:
            if source is None:
                target.write(content)
            else:
                with Path(source["source"]).open("rb") as audio:
                    expected = source["source_identity"]
                    if product_context.file_identity(os.fstat(audio.fileno())) != expected:
                        raise fmod.FmodError("RWR 项目成品在准备期间改变。")
                    shutil.copyfileobj(audio, target)
                    if product_context.file_identity(os.fstat(audio.fileno())) != expected:
                        raise fmod.FmodError("RWR 项目成品在复制期间改变。")
        identity = fmod._identity(path)
        yield
    finally:
        if identity is not None and fmod._identity(path) != identity:
            raise fmod.FmodError(f"临时 RWR 素材在构建期间被修改，请检查：{path}")
        path.unlink()


def _check_routes(name, branches):
    # One scatterer with multiple candidates is still one instrument. Two
    # simultaneous modules referencing the very same AudioFile are not.
    issues = []
    for parameter in ("track", "launch") if name.startswith("alarm_radar") else ("timeline",):
        expected = RWR_ROUTES.get((name, parameter))
        if not expected and parameter == "timeline":
            continue  # The adapter never attaches speech to LWS/unknown launch events.
        rows = [b for b in branches if b["parameter"] == parameter]
        subject = f"{name} / {parameter}"
        if len(rows) != 1:
            issues.append(f"{subject} 应有 1 个参数区，发现 {len(rows)} 个")
            continue
        branch = rows[0]
        count = len(branch["modules"])
        required = 1 if expected else 0
        if count != required:
            issues.append(f"{subject} 应有 {required} 个声音模块，发现 {count} 个")
            continue
        if not expected:
            continue
        start, kind, repeating, assets = expected
        status = "preserved" if parameter == "timeline" else "connected"
        if branch["status"] != status or not branch.get("instrument"):
            issues.append(f"{subject}：{branch['reason']}")
            continue
        paths = tuple(sorted(path or "缺少 assetPath" for path in branch["official_assets"]))
        if paths != assets:
            issues.append(f"{subject} 应引用 {', '.join(assets)}，实际为 {', '.join(paths)}")
        if branch["instrument"] != kind or branch["stock_looping"] != repeating:
            issues.append(f"{subject} 的 {branch['instrument']} 类型或原始循环方式与基准不符")
        if parameter != "timeline":
            low = float(branch["start"] or 0)
            high = low + float(branch["length"])
            if not math.isclose(low, start, abs_tol=1e-9) or not math.isclose(high, 1, abs_tol=1e-9):
                issues.append(f"{subject} 应覆盖 {start:g}–1，实际区间 {low:g}–{high:g}")
    if issues:
        raise fmod.FmodError("；".join(issues))


def _prepare_rwr(plan, mode, observed, cancelled):
    if (plan.get("version") not in STUDIO_VERSIONS or plan.get("build_bank") != fmod.AIRCRAFT_GUI_BANK
            or mode not in ("stock", "no_loop")):
        raise fmod.FmodError("11.27 RWR 需要 FMOD Studio 2.02.22 或 2.02.26、aircraft_gui 和有效循环模式。")
    template = Path(plan["project_path"])
    root = template.parent
    metadata = root / "Metadata"
    for directory in ("Bank", "ParameterPreset", "Event", "AudioFile"):
        fmod._plain_directory_chain(metadata / directory)

    def read_object(folder, guid, cls):
        if not fmod._GUID.fullmatch(guid or ""):
            raise fmod.FmodError(f"11.27 {folder} 引用无效：{guid}")
        path = metadata / folder / (guid + ".xml")
        doc = fmod._read_xml(path, observed)
        matches = doc.findall(f"./object[@id='{guid}']")
        if len(matches) != 1 or matches[0].get("class") != cls:
            raise fmod.FmodError(f"11.27 工程对象不匹配：{path}")
        return doc, matches[0]

    try:
        _, bank = read_object("Bank", BANK, "Bank")
    except (OSError, ValueError) as exc:
        raise fmod.FmodError(f"aircraft_gui Bank 无法确认：{exc}") from exc
    if fmod._property(bank, "name") != fmod.AIRCRAFT_GUI_BANK:
        raise fmod.FmodError("无法确认 aircraft_gui Bank。")
    presets = {}
    for guid, parameter in PARAMETER_PRESETS.items():
        try:
            doc, preset = read_object("ParameterPreset", guid, "ParameterPreset")
            targets = preset.findall("./relationship[@name='parameter']/destination")
            actual = fmod._property(preset, "name")
            if (actual != parameter or len(targets) != 1 or targets[0].text in presets
                    or [p.get("id") for p in doc.findall("./object[@class='GameParameter']")] != [targets[0].text]):
                raise fmod.FmodError(f"参数名为 {actual}，GameParameter 未唯一匹配")
            presets[targets[0].text] = parameter
        except (OSError, ValueError) as exc:
            raise fmod.FmodError(f"alarm_radar / {parameter} 参数预设异常：{exc}") from exc
    voice_ids = {key: new_id(BANK, "audio-" + key) for _, key, *_ in fmod_rwr.ROUTES}
    rows, excluded, overlay, audio_files = [], [], {}, {}
    for name, guid in EVENTS.items():
        fmod._cancel_assets(cancelled)
        try:
            doc, event = read_object("Event", guid, "Event")
            assigned = [d.text for d in event.findall("./relationship[@name='banks']/destination")]
            if (fmod._property(event, "name") != name
                    or (BANK in assigned if name.endswith("_") else assigned != [BANK])):
                raise fmod.FmodError("事件名称或 aircraft_gui Bank 归属已改变")
            if BANK not in assigned:
                excluded.append({"event": name, "guid": guid, "reason": "未分配到 aircraft_gui"})
                continue
            if [n.text for n in event.findall("./relationship[@name='folder']/destination")] != [
                    "{89e1a698-0cd8-4190-a5c1-93b2b2a1e316}"]:
                raise fmod.FmodError("事件未归属基准 aircraft/gui 目录")
            if len({o.get("id") for o in doc.findall("object")}) != len(doc.findall("object")):
                raise fmod.FmodError("事件中存在重复对象 ID")
            adapt = adapt_radar if name.startswith("alarm_radar") else adapt_launch
            branches = adapt(doc, event, presets, voice_ids, mode)
            for branch in branches:
                for audio_id in branch["audio_files"]:
                    if audio_id not in audio_files:
                        audio_files[audio_id] = read_object("AudioFile", audio_id, "AudioFile")
                branch["official_assets"] = [fmod._property(audio_files[i][1], "assetPath")
                                             for i in branch["audio_files"]]
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise fmod.FmodError(f"事件 {name} 的对象或素材映射异常：{exc}") from exc
        _check_routes(name, branches)
        rows.append({"event": name, "guid": guid, "branches": branches})
        if any(branch["status"] == "connected" for branch in branches):
            overlay[metadata / "Event" / (guid + ".xml")] = _xml_bytes(doc)
    if len(rows) != 34 or len(excluded) != 2:
        raise fmod.FmodError("11.27 事件清单与实际 aircraft_gui 归属不一致。")
    report = {"profile": "2026-11-27", "mode": mode, "version": plan["version"],
              "bank": fmod.AIRCRAFT_GUI_BANK, "events": rows, "excluded": excluded, "voices": {}}
    return report, overlay, audio_files, voice_ids


def preflight(plan, *, mode="stock", kill_sources=(), cancelled=None):
    """Resolve only aircraft_gui routes, before staging or synchronizing any files."""
    from . import fmod_air_kill, fmod_vws_async

    observed = {}
    _prepare_rwr(plan, mode, observed, cancelled)
    fmod_vws_async.build_overlay(plan, observed, cancelled=cancelled)
    try:
        fmod_air_kill._prepare_instrument(plan, BANK, kill_sources, observed)
    except (OSError, ValueError, KeyError) as exc:
        raise fmod.FmodError(f"enemy_destr_by_plane / timeline：{exc}") from exc
    return observed


@contextmanager
def build_overlay(plan, project, mode, *, cancelled=None, group_gains=None, kill_sources=(), language=None):
    cancelled = cancelled or (lambda: False)
    sources = fmod_rwr._sources(project, SimpleNamespace(is_set=cancelled), language=language)
    root = Path(plan["project_path"]).parent
    metadata = root / "Metadata"
    observed = {}
    report, overlay, audio_files, voice_ids = _prepare_rwr(plan, mode, observed, cancelled)
    generic = next(r for r in report["events"] if r["event"] == "alarm_radar")
    vws_report = None
    if plan.get("product_assets", {}).get("direct_vws"):
        from . import fmod_vws_async
        vws_events, vws_report = fmod_vws_async.build_overlay(plan, observed, cancelled=cancelled)
        if overlay.keys() & vws_events.keys():
            raise fmod.FmodError("VWS 与 RWR 事件目标有重叠，未修改工程。")
        overlay.update(vws_events)
    with ExitStack() as stack:
        for row in sources:
            key = row["parameter"]
            branch = next(b for b in generic["branches"] if b["parameter"] == key)
            if branch["status"] != "connected" or len(branch["audio_files"]) != 1:
                raise fmod.FmodError(f"11.27 通用事件的 {key} 音轨不明确。")
            original, audio = audio_files[branch["audio_files"][0]]
            folder = audio.findall("./relationship[@name='masterAssetFolder']/destination")
            if len(folder) != 1 or not folder[0].text:
                raise fmod.FmodError("无法确认 11.27 工程的素材目录。")
            guid = voice_ids[key]
            target = "vocalis_rwr1127_" + Path(row["source"]).stem + ".wav"
            doc = ET.Element("objects", original.attrib)
            node = ET.SubElement(doc, "object", {"class": "AudioFile", "id": guid})
            for prop, value in (("assetPath", target), ("frequencyInKHz", row["audio"]["sample_rate"] / 1000),
                                ("channelCount", 1), ("length", row["audio"]["seconds"])):
                ET.SubElement(ET.SubElement(node, "property", name=prop), "value").text = str(value)
            rel = ET.SubElement(node, "relationship", name="masterAssetFolder")
            ET.SubElement(rel, "destination").text = folder[0].text
            stack.enter_context(_temporary_file(root / "Assets" / target, source=row))
            stack.enter_context(_temporary_file(metadata / "AudioFile" / (guid + ".xml"), content=_xml_bytes(doc)))
            report["voices"][key] = {"guid": guid, "source": row["source"], "asset": target, **row["audio"]}
        if vws_report is not None:
            report["vws"] = vws_report
        if group_gains is not None:
            from . import fmod_air_mix
            report["air_mix"] = fmod_air_mix.prepare(
                plan, report, group_gains, kill_sources, stack, observed, overlay, cancelled)
        backup = Path(plan["log_path"]).parent / ("rwr-events-" + uuid.uuid4().hex)
        stack.enter_context(fmod_rwr.temporary_event_overlay(overlay, backup, cancelled, expected=observed))
        if vws_report is not None:
            vws_report["verified_count"] = fmod_vws_async.verify_overlay(plan, vws_report, cancelled=cancelled)
            if vws_report["verified_count"] != vws_report["target_count"]:
                raise fmod.FmodError("VWS 异步属性回读与本次目标数量不一致。")
        yield report
