"""Build-only gain offsets on the VWS and RWR instruments confirmed by the routing pass."""
from pathlib import Path
import xml.etree.ElementTree as ET

from . import fmod, fmod_air_kill
from .rwr_eagle_common import new_id


def prepare(plan, routing, gains, sources, stack, observed, edits, cancelled):
    from .rwr_eagle import BANK, _xml_bytes

    directory = Path(plan["project_path"]).parent / "Metadata/Event"
    documents = {}
    offsets = {"vws": [], "rwr": []}
    touched = set()

    def offset(event, module, group):
        if (event, module) in touched:
            return
        touched.add((event, module))
        path = directory / (event + ".xml")
        if path not in documents:
            fmod._cancel_assets(cancelled)
            documents[path] = ET.fromstring(edits[path]) if path in edits else fmod._read_xml(path, observed)
        sound = documents[path].find(f"./object[@id='{module}']")
        if sound is None or sound.get("class") not in ("SingleSound", "SoundScatterer"):
            raise fmod.FmodError(f"已核对的 {group.upper()} 声音模块已变化：{module}")
        before = float(fmod._property(sound, "volume", "0"))
        after = before + gains[group]
        volume = sound.find("./property[@name='volume']")
        if volume is None:
            volume = ET.Element("property", name="volume")
            sound.insert(len(sound.findall("property")), volume)
            ET.SubElement(volume, "value")
        volume.find("value").text = format(after, ".12g")
        offsets[group].append({"event": event, "module": module, "baseline_db": before, "applied_db": after})

    if gains["vws"]:
        for row in routing["vws"]["events"]:
            offset(row["guid"], row["module"], "vws")
    if gains["rwr"]:
        for row in routing["events"]:
            for branch in row["branches"]:
                if branch["status"] != "connected":
                    continue
                # The connected branch owns one beep and one Vocalis voice. Applying
                # the same delta to these two instruments leaves other parameters alone.
                for original in branch["modules"]:
                    offset(row["guid"], original, "rwr")
                parameter = branch["parameter"]
                tag = "launch-timeline" if parameter == "timeline" else "radar-" + parameter
                offset(row["guid"], new_id(row["guid"], tag), "rwr")
    edits.update((path, _xml_bytes(doc)) for path, doc in documents.items())
    kill = fmod_air_kill.apply(plan, BANK, sources, gains["kill"], stack, observed, edits)
    return {"kill": kill, "offsets": offsets, "group_gains_db": gains}
