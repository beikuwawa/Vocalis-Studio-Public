"""Cross-scope FMOD event reads. No FMOD install, game or model is needed."""
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from voicepack_backend import fmod
from voicepack_backend.fmod_event_index import EventIndex
from voicepack_backend.patch_fmod import ProjectIndex


class EventIndexTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, VOCALIS_SETTINGS_DIR=str(root / "profile")))
        self.project = root / "engine" / "sounds.fspro"
        self.events = self.project.parent / "Metadata" / "Event"
        self.events.mkdir(parents=True)
        self.project.touch()
        self.bank = self.events.parent / "Bank" / "banks.xml"
        self.bank.parent.mkdir()
        self.bank.write_text("""<objects>
          <object class="Bank" id="a"><property name="name"><value>aircraft_gui</value></property></object>
          <object class="Bank" id="b"><property name="name"><value>crew_dialogs_ground</value></property></object>
        </objects>""")
        self.audio = self.events / "voice.xml"
        self.audio.write_text("""<objects>
          <object class="Event" id="vws">
            <relationship name="banks"><destination>a</destination></relationship>
            <relationship name="groupTracks"><destination>track</destination></relationship>
            <relationship name="timeline"><destination>time</destination></relationship>
          </object>
          <object id="time"><relationship name="modules"><destination>s</destination></relationship></object>
          <object id="track"><relationship name="modules"><destination>s</destination></relationship></object>
          <object id="s" class="SingleSound"><relationship name="audioFile"><destination>file</destination></relationship></object>
        </objects>""")
        self.crew = self.events / "crew.xml"
        self.crew.write_text("""<objects>
          <object class="Event" id="land">
            <relationship name="banks"><destination>b</destination></relationship>
            <relationship name="groupTracks"><destination>p</destination></relationship>
          </object>
          <object id="p" class="ProgrammerSound"><property name="name"><value>high/commander/hello</value></property></object>
        </objects>""")

    def read(self, *, air, project=None):
        index = ProjectIndex(project or self.project)
        with index.engine.refresh():
            rows = list(index.events({"a" if air else "b": True}, None, air=air))
        return [r[-1] for r in rows], set(index.current)

    def test_other_scope_reuses_events_and_only_changed_dependency_is_reread(self):
        targets, watched = self.read(air=True)
        self.assertEqual(targets, [["file"]])
        self.assertNotIn("Metadata/Event/crew.xml", watched)
        with patch.object(fmod, "_read_xml", wraps=fmod._read_xml) as read:
            self.assertEqual(self.read(air=False)[0], [["high/commander/hello"]])
            read.assert_not_called()
            self.crew.write_text(self.crew.read_text().replace("hello", "welcome"))
            self.assertEqual(self.read(air=False)[0], [["high/commander/welcome"]])
            self.assertEqual([a.args[0] for a in read.call_args_list], [self.crew])
            self.audio.unlink()
            self.assertEqual(self.read(air=True)[0], [])
            self.bank.write_text(self.bank.read_text().replace("crew_dialogs_ground", "unrelated"))
            self.read(air=True)
            self.assertEqual([a.args[0] for a in read.call_args_list], [self.crew, self.bank, self.crew])

    def test_distinct_project_and_cancelled_refresh_cannot_leak_results(self):
        other = self.project.parent.with_name("other")
        shutil.copytree(self.project.parent, other)
        self.read(air=True)
        self.audio.write_text(self.audio.read_text().replace("file", "other file"))
        with self.assertRaises(InterruptedError):
            with EventIndex(self.project).refresh() as index:
                list(index.events())
                raise InterruptedError
        with patch.object(fmod, "_read_xml", wraps=fmod._read_xml) as read:
            self.assertEqual(self.read(air=True)[0], [["other file"]])
            self.assertEqual([a.args[0] for a in read.call_args_list], [self.audio])
            self.assertEqual(self.read(air=True, project=other / self.project.name)[0], [["file"]])
            self.assertEqual(read.call_count, 4)
