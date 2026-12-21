"""FMOD instrument wiring shared by the November 27 radar and launch events."""
from copy import deepcopy
import uuid
import xml.etree.ElementTree as ET

from .fmod import FmodError, _property


def new_id(uuid_text_or_object, tag):
    source = (uuid_text_or_object.attrib["id"] if isinstance(uuid_text_or_object, ET.Element)
              else str(uuid_text_or_object))
    return "{%s}" % uuid.uuid5(uuid.UUID(source), "Vocalis/20261127/RWR/" + tag)


def voice_settings(sound, *, repeat):
    """Set the instrument's gain; cut sustained speech as soon as its trigger releases."""
    volume_db = 6
    volume = ET.Element("property", name="volume")
    sound.insert(len(sound.findall("property")), volume)
    ET.SubElement(volume, "value").text = str(volume_db)
    if repeat:
        for key in ("looping", "isCutoff"):
            sound.find(f"./property[@name='{key}']/value").text = "true"
    return {"voice_volume_db": volume_db, "voice_looping": repeat}


def add_voice(document, event, sheet, group, template, voice_id, tag, *, start=None, length=None):
    instrument_id = new_id(event, tag)
    template_id = template.attrib["id"]
    owners = []
    for owner in (sheet, group):
        relations = owner.findall("./relationship[@name='modules']")
        if len(relations) != 1 or [d.text for d in relations[0].findall("destination")].count(template_id) != 1:
            raise FmodError("新增人声未找到原模块唯一的参数区或音轨归属。")
        if any(d.text == instrument_id for d in relations[0].findall("destination")):
            raise FmodError("该分支已有人声触发引用。")
        owners.append(relations[0])

    objects = {node.attrib["id"]: node for node in document.findall("object")}
    if instrument_id in objects:
        raise FmodError("新增人声模块的 ID 已被占用。")
    if start is None:
        start = _property(template, "start", "0")
    if length is None:
        length = _property(template, "length")
    if length is None or float(length) <= 0:
        raise FmodError("未取得原告警的有效触发区长度。")
    sound = ET.Element("object", {"class": "SingleSound", "id": instrument_id})
    for key, value in (("start", start), ("length", length), ("isAsync", "true"),
                       ("isCutoff", "false"), ("looping", "false")):
        ET.SubElement(ET.SubElement(sound, "property", name=key), "value").text = str(value)
    conditions = []
    targets = template.findall("./relationship[@name='triggerConditions']/destination")
    if targets:
        relationship = ET.SubElement(sound, "relationship", name="triggerConditions")
        for dest in targets:
            condition = objects.get(dest.text)
            if condition is None or condition.get("class") != "ParameterCondition":
                raise FmodError("此人声分支的触发条件未识别。")
            ident = new_id(instrument_id, condition.attrib["id"])
            if ident in objects or any(c.get("id") == ident for c in conditions):
                raise FmodError("新增人声模块的条件 ID 已被占用。")
            clone = deepcopy(condition)
            clone.set("id", ident)
            conditions.append(clone)
            ET.SubElement(relationship, "destination").text = ident
    ET.SubElement(ET.SubElement(sound, "relationship", name="audioFile"), "destination").text = voice_id
    document.extend([sound, *conditions])
    for relation in owners:
        ET.SubElement(relation, "destination").text = instrument_id
    return sound
