"""Small real settings fixtures; no user profile, model or component scan."""
import tempfile
import unittest
import copy
from pathlib import Path
from unittest.mock import patch

from tests.test_app_settings import png_bytes
from voicepack_service.project_ops import ProjectOpsError
from voicepack_service.settings_ops import SettingsOps


class SettingsRestoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="settings 本地 ")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.ops = SettingsOps(self.directory, legacy_directory=self.directory / "no legacy")

    def test_directory_projection_is_actual_unique_store_and_plain_text_survives(self):
        initial = self.ops.get()
        self.assertEqual(Path(initial["settings_directory"]), self.ops.store.directory)
        profile = {"name": "Fixture Creator", "bio": "Local only",
                   "links": {"bilibili": "example.test/user", "fans": "Group 12345",
                             "contact": "fixture@example.test"}}
        saved = self.ops.save_profile({"profile": profile, "expected_revision": initial["revision"]})
        self.assertEqual(saved["profile"]["name"], profile["name"])
        self.assertEqual(saved["profile"]["links"]["fans"], "Group 12345")
        reopened = SettingsOps(self.directory, legacy_directory=self.directory / "no legacy").get()
        self.assertEqual(reopened["profile"], saved["profile"])

    def test_original_language_save_does_not_modify_profile_and_roundtrips(self):
        initial = self.ops.get()
        saved = self.ops.save_general({"general": {}, "ui_language": "ja",
                                       "expected_revision": initial["revision"]})
        self.assertEqual(saved["ui_language"], "ja")
        self.assertEqual(saved["profile"], initial["profile"])
        self.assertEqual(SettingsOps(self.directory).get()["ui_language"], "ja")

    def test_save_failure_keeps_json_avatar_and_replacement_source(self):
        initial = self.ops.get()
        source = self.directory / "user original.png"
        source.write_bytes(png_bytes())
        saved = self.ops.save_profile({"profile": {"name": "Saved"},
            "avatar": {"mode": "replace", "source_path": str(source)},
            "expected_revision": initial["revision"]})
        original_json = self.ops.store.path.read_bytes()
        original_source = source.read_bytes()
        managed = self.ops.store.avatar_path()
        original_managed = managed.read_bytes()
        with patch("voicepack_backend.app_settings.write_json", side_effect=PermissionError("fixture denied")):
            with self.assertRaises(ProjectOpsError):
                self.ops.save_profile({"profile": {"name": "Unsaved"},
                    "avatar": {"mode": "clear"}, "expected_revision": saved["revision"]})
        self.assertEqual(self.ops.store.path.read_bytes(), original_json)
        self.assertEqual(source.read_bytes(), original_source)
        self.assertEqual(managed.read_bytes(), original_managed)

    def test_stale_cas_rejected_without_overwriting_newer_profile(self):
        initial = self.ops.get()
        self.ops.save_profile({"profile": {"name": "Newer"}, "expected_revision": initial["revision"]})
        with self.assertRaises(ProjectOpsError) as caught:
            self.ops.save_profile({"profile": {"name": "Stale"}, "expected_revision": initial["revision"]})
        self.assertEqual(caught.exception.code, "settings_conflict")
        self.assertEqual(self.ops.get()["profile"]["name"], "Newer")

    def test_presets_use_original_definitions_only_future_profiles_and_same_json(self):
        from voicepack_backend.training_drafts import new_training_profile
        initial = self.ops.get()
        self.assertEqual(set(initial["preset_versions"]), {"v2ProPlus", "v4", "v5dev", "v5turbo"})
        self.assertEqual(len(initial["preset_definitions"]["v4"]), 6)
        old_profile = new_training_profile("v4", settings_store=self.ops.store)
        old_bytes = repr(old_profile)
        draft = copy.deepcopy(initial["training_presets"])
        draft["v4"]["gpt_epochs"] = 20
        draft["v4"]["batch_gpt"] = None
        saved = self.ops.save_training_presets({"training_presets": draft, "expected_revision": initial["revision"]})
        self.assertEqual(saved["training_presets"]["v4"]["gpt_epochs"], 20)
        self.assertIsNone(saved["training_presets"]["v4"]["batch_gpt"])
        self.assertEqual(saved["profile"], initial["profile"])
        self.assertEqual(saved["general"], initial["general"])
        self.assertEqual(repr(old_profile), old_bytes)
        self.assertEqual(new_training_profile("v4", settings_store=self.ops.store)["gpt_epochs"], 20)
        self.assertEqual(SettingsOps(self.directory).get()["training_presets"], saved["training_presets"])

    def test_presets_zero_is_not_automatic_and_invalid_values_do_not_publish(self):
        initial = self.ops.get()
        saved = self.ops.save_profile({"profile": {"name": "Preserved"}, "expected_revision": initial["revision"]})
        before = self.ops.store.path.read_bytes()
        for field, invalid in (("batch_gpt", 0), ("gpt_epochs", 999)):
            draft = copy.deepcopy(saved["training_presets"])
            draft["v4"][field] = invalid
            with self.assertRaises(ProjectOpsError):
                self.ops.save_training_presets({"training_presets": draft, "expected_revision": saved["revision"]})
            self.assertEqual(self.ops.store.path.read_bytes(), before)

    def test_presets_failure_preserves_draft_and_original_document(self):
        initial = self.ops.get()
        saved = self.ops.save_profile({"profile": {"name": "Preserved"}, "expected_revision": initial["revision"]})
        before = self.ops.store.path.read_bytes()
        draft = copy.deepcopy(saved["training_presets"])
        draft["v4"]["gpt_epochs"] = 20
        frozen = copy.deepcopy(draft)
        with patch("voicepack_backend.app_settings.write_json", side_effect=PermissionError("preset fixture denied")):
            with self.assertRaises(ProjectOpsError):
                self.ops.save_training_presets({"training_presets": draft, "expected_revision": saved["revision"]})
        self.assertEqual(draft, frozen)
        self.assertEqual(self.ops.store.path.read_bytes(), before)
        with self.assertRaises(ProjectOpsError) as caught:
            self.ops.save_training_presets({"training_presets": draft, "expected_revision": initial["revision"]})
        self.assertEqual(caught.exception.code, "settings_conflict")


if __name__ == "__main__":
    unittest.main()
