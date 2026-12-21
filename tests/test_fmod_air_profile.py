"""Read-only acceptance rules for the aircraft_gui event composer."""
import unittest
from xml.etree import ElementTree as ET

from voicepack_backend import fmod, rwr_eagle
from voicepack_backend.rwr_eagle_radar import adapt_radar


class IndependentLaunchTests(unittest.TestCase):
    def test_missile_timelines_are_read_only_in_both_beep_modes(self):
        names = ("alarm_launch_detected", "alarm_launch_detected_ch_mlws",
                 "alarm_launch_detected_fr_ddm2000", "alarm_launch_detected_fr_spectra_mlws",
                 "alarm_launch_detected_il_paws_2", "alarm_launch_detected_us_an_aar_47")
        for name in names:
            for mode in ("stock", "no_loop"):
                with self.subTest(event=name, mode=mode):
                    doc = ET.fromstring(f"""<objects>
                        <object class="Event" id="{rwr_eagle.EVENTS[name]}">
                            <property name="name"><value>{name}</value></property>
                            <relationship name="timeline"><destination>t</destination></relationship>
                            <relationship name="groupTracks"><destination>g</destination></relationship>
                            <relationship name="parameters"><destination>p</destination></relationship>
                        </object>
                        <object class="Timeline" id="t">
                            <relationship name="modules"><destination>b</destination></relationship>
                            <relationship name="markers"><destination>l</destination></relationship>
                        </object>
                        <object class="GroupTrack" id="g">
                            <relationship name="modules"><destination>b</destination></relationship>
                        </object>
                        <object class="ParameterProxy" id="p">
                            <relationship name="preset"><destination>volume</destination></relationship>
                        </object>
                        <object class="SingleSound" id="b">
                            <property name="isAsync"><value>true</value></property>
                            <property name="looping"><value>true</value></property>
                            <property name="length"><value>0.5</value></property>
                            <relationship name="audioFile"><destination>original</destination></relationship>
                        </object>
                        <object class="LoopRegion" id="l">
                            <property name="position"><value>0</value></property>
                            <property name="length"><value>0.5</value></property>
                            <relationship name="timeline"><destination>t</destination></relationship>
                        </object>
                    </objects>""")
                    before = ET.tostring(doc)
                    row, = rwr_eagle.adapt_launch(doc, doc.find("object"), {"volume": "volume"},
                                                  {"launch": "voice_launch"}, mode)
                    self.assertEqual(ET.tostring(doc), before)
                    self.assertEqual((row["status"], row["reason"]), ("preserved", "保留原版"))
                    self.assertNotIn("voice_file", row)
                    row["official_assets"] = rwr_eagle.RWR_ROUTES[name, "timeline"][3]
                    rwr_eagle._check_routes(name, [row])
                    row["official_assets"] = ["gui/wrong.wav"]
                    with self.assertRaisesRegex(fmod.FmodError, name + " / timeline"):
                        rwr_eagle._check_routes(name, [row])


class RadarRoutesTests(unittest.TestCase):
    def _routes(self, *, duplicate=(), mode="stock"):
        doc = ET.fromstring("""<objects>
            <object class="Event" id="{05ab9b51-0b9f-49d0-b1c9-db6999adf4f8}">
                <relationship name="groupTracks"><destination>g</destination></relationship>
                <relationship name="parameters"><destination>p1</destination><destination>p2</destination></relationship>
            </object>
            <object class="GroupTrack" id="g"><relationship name="modules"/></object>
        </objects>""")
        group = doc.find("./object[@id='g']/relationship")
        paths = {"track": "gui/radar_lock.wav", "launch": "gui/missile_launch.wav"}
        for num, parameter in enumerate(paths, 1):
            sheet = ET.SubElement(doc, "object", {"class": "ParameterProxy", "id": f"p{num}"})
            refs = ET.SubElement(sheet, "relationship", name="modules")
            ET.SubElement(ET.SubElement(sheet, "relationship", name="preset"), "destination").text = parameter
            start = (0.95, 0.5)[num - 1]
            for n in range(2 if parameter in duplicate else 1):
                key = f"sound{num}_{n}"
                ET.SubElement(group, "destination").text = key
                ET.SubElement(refs, "destination").text = key
                sound = ET.SubElement(doc, "object", {"class": "SingleSound", "id": key})
                for prop, value in (("start", start), ("length", 1 - start), ("looping", "true")):
                    ET.SubElement(ET.SubElement(sound, "property", name=prop), "value").text = str(value)
                ET.SubElement(ET.SubElement(sound, "relationship", name="audioFile"), "destination").text = parameter
        branches = adapt_radar(doc, doc.find("object"), {k: k for k in paths},
                               {k: "voice_" + k for k in paths}, mode)
        for row in branches:
            row["official_assets"] = [paths[i] for i in row["audio_files"]]
        return branches, doc

    def test_same_file_twice_still_rejected_by_instrument_count(self):
        for key in ("track", "launch"):
            with self.subTest(parameter=key):
                rows, _ = self._routes(duplicate=(key,))
                self.assertEqual([len(r["audio_files"]) for r in rows], [1, 1])
                with self.assertRaisesRegex(fmod.FmodError, "alarm_radar / " + key + ".*2 个"):
                    rwr_eagle._check_routes("alarm_radar", rows)

    def test_only_one_voice_for_each_parameter_on_both_modes(self):
        for mode, looping in (("stock", "true"), ("no_loop", "false")):
            rows, doc = self._routes(mode=mode)
            rwr_eagle._check_routes("alarm_radar", rows)
            for number, row in enumerate(rows, 1):
                sheet = doc.find(f"./object[@id='p{number}']")
                directions = sheet.findall("./relationship[@name='modules']/destination")
                self.assertEqual(len(directions), 2)
                beep, voice = [doc.find(f"./object[@id='{d.text}']") for d in directions]
                self.assertEqual(fmod._property(beep, "looping"), looping)
                self.assertEqual(fmod._property(voice, "looping"), "false")
                self.assertEqual(fmod._property(voice, "isCutoff"), "true")
                self.assertEqual(voice.findtext("./relationship[@name='audioFile']/destination"),
                                 "voice_" + row["parameter"])

    def test_swapped_audio_and_trigger_range_are_not_accepted(self):
        rows, _ = self._routes()
        rows[0]["start"] = "0.42"
        rows[1]["official_assets"] = rows[0]["official_assets"]
        with self.assertRaisesRegex(fmod.FmodError, "track.*0.42.*launch.*radar_lock"):
            rwr_eagle._check_routes("alarm_radar", rows)
