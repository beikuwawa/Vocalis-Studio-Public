import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from voicepack_backend import audio_desk, project_paths
from voicepack_backend.project_store import ProjectDraft, ProjectStore
from voicepack_backend.tool_paths import get_tool_paths
from voicepack_service.desk_media_ops import DeskMediaOps


class DeskStashTests(unittest.TestCase):
    def setUp(self):
        if not Path(get_tool_paths().export_ffmpeg).is_file():
            self.skipTest("未部署调度台 FFmpeg")
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        root = Path(area.name)
        self.project = ProjectStore(recent_index=root / "recent.json").create_project(
            ProjectDraft(name="Desk", category="air", language="zh",
                         parent_dir=root, speakers=["QA"]))
        config = project_paths.read_project_descriptor(self.project)
        self.api = DeskMediaOps(SimpleNamespace(opened={"path": self.project, "config": config}))
        self.ctx = dict(project_path=str(self.project), project_id=config["project_id"])
        self.source = root / "10.wav"
        with wave.open(str(self.source), "wb") as out:
            out.setparams((1, 2, 48000, 0, "NONE", ""))
            out.writeframes(b"\x01\x00" * 1000 + b"\x02\x00" * 2000)
        self.original = self.source.read_bytes()
        self.item = self.op("add_file", path=str(self.source))["material"]

    def op(self, name, **payload):
        return self.api.run("desk.media." + name, {**self.ctx, **payload})

    def test_stash_preserves_source_and_uses_original_stem_for_descendants(self):
        first = self.op("save_as", material_id=self.item["id"], path=str(self.source),
                        overwrite=True, operations=[dict(op="keep", start=1000, end=3000)])["material"]
        first_path = Path(first["path"])
        self.assertTrue(first_path.is_relative_to(self.project))
        self.assertEqual(first_path.name, "10（1）.wav")
        self.assertFalse(first["source"])
        self.assertEqual(first["operations"], [])
        with wave.open(str(first_path), "rb") as audio:
            self.assertEqual(audio.readframes(4000), b"\x02\x00" * 2000)
        taken = first_path.with_name("10（2）.wav")
        taken.write_bytes(b"kept")
        second = self.op("save_as", material_id=first["id"])["material"]
        self.assertEqual(second["name"], "10（3）.wav")
        self.assertEqual(taken.read_bytes(), b"kept")
        self.assertEqual(len(self.op("list")["materials"]), 3)
        with self.assertRaisesRegex(ValueError, "没有绑定"):
            self.op("overwrite", material_id=self.item["id"], confirm_overwrite=True)
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_failed_publication_does_not_leave_partial_copy(self):
        with patch.object(audio_desk, "write_json", side_effect=OSError("full")):
            with self.assertRaisesRegex(OSError, "full"):
                self.op("save_as", material_id=self.item["id"])
        self.assertEqual(len(self.op("list")["materials"]), 1)
        self.assertEqual(self.op("save_as", material_id=self.item["id"])["material"]["name"], "10（1）.wav")
        self.assertEqual(self.source.read_bytes(), self.original)
