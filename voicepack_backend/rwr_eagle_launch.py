"""11.27 aircraft_gui launch-detected timelines."""
import math

from .fmod import FmodError, _property
from .fmod_air_profile import RWR_ROUTES


_PRESERVE = {
    "alarm_launch_detected_l150_lws": "LWS 事件与 l150_lws 素材，保留激光告警",
    "alarm_launch_detected_uk_praetorian_lws": "LWS 事件借用 ef2000_radar_lock 素材，保留激光告警",
    "alarm_launch_detected_us_an_avr_2": "AVR-2 发射系列事件使用 us_an_avr2_lws，保留激光告警",
    "alarm_launch_detected_ch_s740": "四个 j10_alert 模块在时间轴上组成一条节奏；XML 仅声明 volume，没有独立证据区分导弹或激光告警",
}


def _refs(node, name):
    return [d.text for d in node.findall(f"./relationship[@name='{name}']/destination")]


def adapt_launch(document, event, presets, voice_ids, mode):
    if mode not in ("stock", "no_loop"):
        raise FmodError("独立告警蜂鸣器循环模式无效")
    name = _property(event, "name")
    objects = {node.attrib["id"]: node for node in document.findall("object")}
    sheets = [objects[key] for key in _refs(event, "timeline")]
    groups = [objects[key] for key in _refs(event, "groupTracks")]
    params = [objects[key] for key in _refs(event, "parameters")]
    modules = [key for sheet in sheets for key in _refs(sheet, "modules")]
    row = {"parameter": "timeline", "status": "preserved", "modules": modules,
           "audio_files": [a for key in modules for a in _refs(objects[key], "audioFile")]}
    if len(sheets) == 1:
        row["sheet"] = sheets[0].attrib["id"]
    if (name, "timeline") not in RWR_ROUTES:
        row["reason"] = _PRESERVE.get(name, "此独立事件的告警用途没有核实")
        return [row]
    if (len(sheets) != 1 or sheets[0].get("class") != "Timeline"
            or len(groups) != 1 or len(modules) != 1 or _refs(groups[0], "modules") != modules
            or len(params) != 1 or _refs(params[0], "modules")
            or [presets.get(key) for key in _refs(params[0], "preset")] != ["volume"]):
        row["reason"] = "未能确认 11.27 单一告警音轨、时间轴及音量参数的组合"
        return [row]
    sheet, group, beep = sheets[0], groups[0], objects[modules[0]]
    markers = _refs(sheet, "markers")
    if (beep.get("class") != "SingleSound" or len(row["audio_files"]) != 1
            or _refs(beep, "triggerConditions") or _refs(beep, "modulators")
            or _property(beep, "isAsync") != "true" or _property(beep, "looping") != "true"
            or len(markers) != 1 or objects[markers[0]].get("class") != "LoopRegion"):
        row["reason"] = "未能确认唯一的异步蜂鸣和循环区，保留原时序"
        return [row]
    loop = objects[markers[0]]
    period = float(_property(loop, "length"))
    if (not math.isfinite(period) or period <= 0 or float(_property(loop, "position")) != 0
            or float(_property(beep, "start", "0")) != 0
            or not math.isclose(float(_property(beep, "length")), period)
            or _refs(loop, "timeline") != [sheet.attrib["id"]] or _refs(loop, "triggerConditions")):
        row["reason"] = "循环区与首声触发区未对齐，保留原时序"
        return [row]

    # Independent warnings always keep their stock timeline, even in no_loop mode.
    row.update(reason="保留原版", group=group.attrib["id"],
               instrument=beep.get("class"), stock_looping=True,
               beep="保留原蜂鸣和原时间轴循环区", loop=markers[0],
               loop_position_seconds=float(_property(loop, "position")))
    return [row]
