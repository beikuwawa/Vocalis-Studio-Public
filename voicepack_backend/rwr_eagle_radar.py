"""November 27 aircraft_gui radar parameter sheets."""
import xml.etree.ElementTree as ET

from .fmod import FmodError, _property
from .rwr_eagle_common import add_voice, voice_settings
from .rwr_eagle_profile import EVENTS


def _refs(node, name):
    return [d.text for d in node.findall(f"./relationship[@name='{name}']/destination")]


def _audio_files(objects, modules):
    result = []
    pending = list(modules)
    seen = set()
    while pending:
        ident = pending.pop()
        if ident in seen:
            continue
        seen.add(ident)
        obj = objects[ident]
        result.extend(_refs(obj, "audioFile"))
        pending.extend(_refs(obj, "sounds") + _refs(obj, "sound"))
    return sorted(set(result))


def _single_trigger(module):
    # FMOD 2.02 Spawn Total applies separately to each triggering of the scatterer.
    # The parameter sheet re-arms when the cursor leaves the original trigger range.
    scatter = module.get("class") == "SoundScatterer"
    key, value = ("totalSounds", "1") if scatter else ("looping", "false")
    prop = module.find(f"./property[@name='{key}']")
    if prop is None:
        if not scatter:
            return "原单发"
        prop = ET.Element("property", name=key)
        module.insert(len(module.findall("property")), prop)
        ET.SubElement(prop, "value")
    prop.find("value").text = value
    return "每次触发限一次调度" if scatter else "模块关闭循环"


def adapt_radar(document, event, presets, voice_ids, mode):
    if mode not in ("stock", "no_loop"):
        raise FmodError("雷达事件蜂鸣器循环模式无效")
    objects = {o.attrib["id"]: o for o in document.findall("object")}
    groups = [objects[i] for i in _refs(event, "groupTracks")]
    sheets = [objects[i] for i in _refs(event, "parameters")]
    names = []
    for sheet in sheets:
        keys = _refs(sheet, "preset")
        names.append(presets.get(keys[0]) if len(keys) == 1 else None)
    details = []
    for sheet, name in zip(sheets, names):
        modules = _refs(sheet, "modules")
        row = {"parameter": name, "sheet": sheet.attrib["id"], "modules": modules,
               "audio_files": _audio_files(objects, modules), "status": "preserved"}
        details.append(row)
        if name not in ("track", "launch"):
            row["reason"] = ("保留接触提示的原参数区、条件与素材" if name in ("volume", "new")
                             else "未识别的参数用途，保留原接线")
            continue
        if not modules:
            row["reason"] = "官方参数区未挂声音模块，保留空分支"
            continue
        if names.count(name) != 1 or len(modules) != 1:
            row["reason"] = "参数与声音模块没有唯一对应"
            continue

        ident = modules[0]
        module = objects[ident]
        kind = module.get("class")
        row["instrument"] = kind
        if kind not in ("SingleSound", "SoundScatterer") or not row["audio_files"]:
            row["reason"] = "未确认此类蜂鸣模块或其音频来源"
            continue
        owners = [g for g in groups if ident in _refs(g, "modules")]
        if (len(owners) != 1 or _refs(owners[0], "modules").count(ident) != 1
                or sum(_refs(s, "modules").count(ident) for s in sheets) != 1):
            row["reason"] = "蜂鸣模块不唯一归属于该参数区和一条音轨"
            continue
        group = owners[0]
        sound = add_voice(document, event, sheet, group, module, voice_ids[name], "radar-" + name)
        # Classify the official trigger before changing its beep. Speech has the
        # same lifetime on both settings, including native one-shot warnings.
        repeat = (_property(module, "totalSounds") is None if kind == "SoundScatterer"
                  else _property(module, "looping") == "true")
        row["stock_looping"] = repeat
        row.update(voice_settings(sound, repeat=repeat))
        # The generic warning holds the parameter high while the threat lasts.
        # Keep the trigger's cutoff, but speak only once per entry into the range.
        if event.get("id") == EVENTS["alarm_radar"]:
            sound.find("./property[@name='looping']/value").text = "false"
            row["voice_looping"] = False
        action = _single_trigger(module) if mode == "no_loop" else "保留原蜂鸣行为"
        row.update(status="connected", reason="同一参数区和音轨触发人声", beep=action,
                   group=group.attrib["id"], voice_file=voice_ids[name],
                   start=module.findtext("./property[@name='start']/value"),
                   length=module.findtext("./property[@name='length']/value"))
    return details
