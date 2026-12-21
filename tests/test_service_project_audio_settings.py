"""Isolated real settings/directory IO; no models, Qt or audio processing."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend.export_settings import ExportSettingsStore, export_defaults
from voicepack_backend.project_paths import project_record
from voicepack_backend.storage import read_json, write_json
from voicepack_service.project_audio_settings_ops import ProjectAudioSettingsOps
from voicepack_service.project_ops import ProjectOps, ProjectOpsError


class ProjectAudioSettingsContractTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="project audio settings 中文 空格 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "项目 测试"
        self.project.mkdir()
        config = {"schema_version": 1, "layout_version": 1, "project_id": "audio_settings_test",
                  "category": "air", "name": "虚构测试", "workflow": "gsv", "language": "zh",
                  "speakers": [{"id": "speaker_main", "name": "虚构"}]}
        write_json(self.project / "project.json", config)
        self.projects = ProjectOps()
        self.projects.opened = {"path": self.project, "config": config}
        self.ops = ProjectAudioSettingsOps(self.projects)
        self.payload = {"project_id": config["project_id"]}
        self.settings_path = project_record(self.project, "export_settings.json")

    def request(self, settings=None, revision=0):
        return {**self.payload, "settings": settings or export_defaults(), "expected_revision": revision}

    def assert_code(self, expected, function, payload):
        with self.assertRaises(ProjectOpsError) as caught:
            function(payload)
        self.assertEqual(caught.exception.code, expected)
        return caught.exception

    def test_read_defaults_is_read_only_and_actual_root_is_resolved(self):
        result = self.ops.get(self.payload)
        self.assertEqual(result["settings"], export_defaults())
        self.assertEqual(result["revision"], 0)
        self.assertEqual(Path(result["export_root"]), self.project / "exports")
        self.assertFalse(self.settings_path.exists())
        self.assertFalse((self.project / "exports").exists())
        self.assertEqual(Path(result["settings_path"]), self.settings_path)

    def test_one_authority_save_reopen_and_only_one_writable_probe(self):
        settings = {**export_defaults(), "target_lufs": -12.5, "max_true_peak_dbtp": -1.5,
                    "sample_rate": 44100, "export_root": "本地 成品", "future_key": "preserved"}
        track = project_record(self.project, "audio_tracks.json")
        track.write_bytes(b'{"unchanged":"confirmed track"}')
        import voicepack_backend.export_settings as backend
        writable = backend.ensure_writable_directory
        with patch.object(backend, "ensure_writable_directory", wraps=writable) as probe:
            result = self.ops.save(self.request(settings))
        self.assertEqual(probe.call_count, 1)
        self.assertEqual(result["revision"], 1)
        self.assertTrue((self.project / "本地 成品").is_dir())
        self.assertEqual(read_json(self.settings_path)["settings"], settings)
        self.assertEqual(track.read_bytes(), b'{"unchanged":"confirmed track"}')
        self.assertEqual(ProjectAudioSettingsOps(self.projects).get(self.payload), result)
        self.assertEqual(ExportSettingsStore(self.project).load(), (settings, 1))

    def test_backend_cas_is_preserved_without_touching_other_settings(self):
        self.ops.save(self.request())
        before = self.settings_path.read_bytes()
        import voicepack_backend.export_settings as backend
        with patch.object(backend, "ensure_writable_directory") as probe:
            error = self.assert_code("project_audio_settings_revision_stale", self.ops.save,
                                     self.request({**export_defaults(), "target_lufs": -14}, revision=0))
        self.assertEqual(error.params["current"], 1)
        self.assertFalse(probe.called)
        self.assertEqual(self.settings_path.read_bytes(), before)

    def test_invalid_path_unwritable_and_bad_fields_preserve_saved_record(self):
        self.ops.save(self.request())
        before = self.settings_path.read_bytes()
        self.assert_code("project_audio_settings_invalid", self.ops.save,
                         self.request({**export_defaults(), "export_root": "../escape"}, 1))
        self.assert_code("project_audio_settings_invalid", self.ops.save,
                         self.request({**export_defaults(), "target_lufs": float("nan")}, 1))
        occupied = self.root / "这是文件"
        occupied.write_text("unchanged", encoding="utf-8")
        self.assert_code("project_audio_settings_write_failed", self.ops.save,
                         self.request({**export_defaults(), "export_root": str(occupied)}, 1))
        with patch("voicepack_backend.export_settings.ensure_writable_directory",
                   side_effect=PermissionError("simulated read-only directory")):
            self.assert_code("project_audio_settings_write_failed", self.ops.save,
                             self.request({**export_defaults(), "export_root": "另一个目录"}, 1))
        self.assert_code("bad_params", self.ops.save, self.request(revision=True))
        self.assertEqual(self.settings_path.read_bytes(), before)
        self.assertFalse((self.project / "另一个目录").exists())
        self.assertEqual(occupied.read_text(encoding="utf-8"), "unchanged")

    def test_malformed_authority_is_not_replaced(self):
        self.settings_path.write_text("{broken", encoding="utf-8")
        before = self.settings_path.read_bytes()
        self.assert_code("project_audio_settings_unreadable", self.ops.get, self.payload)
        self.assert_code("project_audio_settings_invalid", self.ops.save, self.request())
        self.assertEqual(self.settings_path.read_bytes(), before)

    def test_tools_land_use_same_context_and_stale_project_cannot_write(self):
        self.projects.opened["config"].update(category="land", workflow="tools")
        result = self.ops.save(self.request({**export_defaults(), "export_root": str(self.root / "外部 成品")}))
        self.assertEqual(Path(result["export_root"]), self.root / "外部 成品")
        self.assertEqual(self.ops.get(self.payload)["revision"], 1)
        before = self.settings_path.read_bytes()
        self.assert_code("project_audio_settings_stale_context", self.ops.save,
                         {**self.request(revision=1), "project_id": "another_project"})
        loader = ExportSettingsStore.load

        def switch_project(store):
            result = loader(store)
            self.projects.opened = None
            return result

        with patch.object(ExportSettingsStore, "load", switch_project):
            self.assert_code("project_audio_settings_stale_context", self.ops.get, self.payload)
        self.assertEqual(self.settings_path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
