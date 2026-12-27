"""Production-project preset selection using real isolated JSON/XLSX files."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import air_voicepack, land_voicepack
from voicepack_backend.app_settings import AppSettingsStore, settings_defaults
from voicepack_backend.project_paths import project_record
from voicepack_backend.project_store import ProjectStore
from voicepack_backend.storage import read_json, write_json
from voicepack_service.air_ops import AirOps
from voicepack_service.land_ops import LandOps
from voicepack_service.project_ops import ProjectOps, ProjectOpsError
from voicepack_service.training_ops import TrainingOps


class LyricsSelectionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="lyrics selection 中文 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.settings = self.root / "程序" / "user_data"
        self.project_store = ProjectStore(self.root / "recent.json", settings_store=AppSettingsStore(self.settings))

    def project(self, name, category, language="en"):
        projects = ProjectOps(self.project_store)
        created = projects.create({"workflow": "gsv", "category": category, "name": name,
            "parent_dir": str(self.root / "projects"), "language": language,
            "speakers": ["测试说话人"], "lyrics_mode": "later"})
        training = TrainingOps(projects)
        training.session = {"path": Path(created["path"]), "config": created["config"],
                            "speaker_id": created["config"]["speakers"][0]["id"]}
        ops = AirOps(projects, training) if category == "air" else LandOps(training, project_ops=projects)
        args = {"project_id": created["config"]["project_id"]}
        if category == "air":
            args["language"] = language
        ops.store_ensure(args)
        return ops, args, Path(created["path"])

    def choose(self, ops, args, action, **fields):
        if action in ("open", "restore", "enter"):
            fields.setdefault("expected_revision", ops.store_get(args)["revision"])
        return ops.lyrics_selection({**args, **fields}, action)

    def edit(self, ops, args, text):
        store = ops.store_get(args)
        return ops.text_set({**args, "item_id": store["items"][0]["item_id"],
                            "expected_revision": store["revision"], "text": text})

    def preset(self, ops, args, name, text):
        self.edit(ops, args, text)
        if isinstance(ops, AirOps):
            path = ops.presets.create_path({"preset_name": name}, "air", args["language"])
            project = Path(ops.projects.opened["path"])
            air_voicepack._write_lyrics_workbook(path, air_voicepack.load_air_store(project), args["language"], "Fixture")
        else:
            result = ops.lyrics_export({**args, "preset_name": name,
                                       "expected_revision": ops.store_get(args)["revision"]})
            path = Path(result["path"])
        return path.relative_to(self.settings / "lyrics_presets").as_posix()

    def reopened(self, ops):
        projects = ProjectOps(self.project_store)
        projects.open(str(ops.projects.opened["path"] if isinstance(ops, AirOps) else ops.project_ops.opened["path"]))
        training = TrainingOps(projects)
        training.session = {"path": Path(projects.opened["path"]), "config": projects.opened["config"],
                            "speaker_id": projects.opened["config"]["speakers"][0]["id"]}
        return AirOps(projects, training) if isinstance(ops, AirOps) else LandOps(training, project_ops=projects)

    def test_selection_preview_cancel_do_not_write_and_empty_folder_stays_empty(self):
        for category, count in (("air", 65), ("land", 1103)):
            with self.subTest(category=category):
                ops, args, project = self.project(category, category)
                folder = self.settings / "lyrics_presets" / category
                self.assertFalse(folder.exists())
                result = self.choose(ops, args, "list")
                self.assertEqual(result["presets"], [])
                self.assertFalse(folder.exists())
                identifier = self.preset(ops, args, "已保存", "Preview only")
                self.edit(ops, args, "Current project text")
                record = project_record(project, category + "_voicepack.json")
                before = record.read_bytes()
                self.assertFalse((self.settings / "app_settings.json").exists())
                listed = self.choose(ops, args, "list")
                self.assertEqual(listed["presets"][0]["id"], identifier)
                preview = self.choose(ops, args, "preview", id=identifier)
                self.assertEqual(preview["count"], count)
                self.assertEqual(preview["rows"][0]["text"], "Preview only")
                self.assertEqual(record.read_bytes(), before)
                self.assertFalse((self.settings / "app_settings.json").exists())

    def test_remember_temporary_clear_and_reopen_both_production_categories(self):
        for category in ("air", "land"):
            with self.subTest(category=category):
                ops, args, _ = self.project(category, category)
                first = self.preset(ops, args, "First", "First text")
                second = self.preset(ops, args, "Second", "Second text")
                saved = self.choose(ops, args, "open", id=first, remember=True)
                self.assertEqual(saved["remembered_id"], first)
                temporary = self.choose(ops, args, "open", id=second, remember=False)
                self.assertEqual(temporary["remembered_id"], first)
                self.assertEqual(ops.store_get(args)["items"][0]["text"], "Second text")
                reopened = self.reopened(ops)
                restored = self.choose(reopened, args, "enter")
                self.assertTrue(restored["applied"])
                self.assertEqual(reopened.store_get(args)["items"][0]["text"], "First text")
                cleared = self.choose(reopened, args, "open", id=first, remember=False)
                self.assertEqual(cleared["remembered_id"], "")
                self.edit(reopened, args, "Kept project edit")
                again = self.reopened(reopened)
                self.assertFalse(self.choose(again, args, "enter")["applied"])
                self.assertEqual(again.store_get(args)["items"][0]["text"], "Kept project edit")

    def test_scope_isolates_projects_and_air_languages(self):
        ops, args, _ = self.project("Air first", "air")
        identifier = self.preset(ops, args, "English", "English selected")
        self.choose(ops, args, "open", id=identifier, remember=True)
        for language in ("zh", "jp"):
            other = {**args, "language": language}
            ops.store_ensure(other)
            self.assertEqual(self.choose(ops, other, "list")["remembered_id"], "")
            self.assertFalse(self.choose(ops, other, "enter")["applied"])
            with self.assertRaises(ProjectOpsError):
                self.choose(ops, other, "open", id=identifier, remember=True)
        other, other_args, _ = self.project("Air second", "air")
        self.assertEqual(self.choose(other, other_args, "list")["remembered_id"], "")
        self.assertFalse(self.choose(other, other_args, "enter")["applied"])
        self.assertEqual(self.choose(ops, args, "list")["remembered_id"], identifier)

    def test_restore_keeps_presets_audio_history_and_other_partitions(self):
        for category in ("air", "land"):
            with self.subTest(category=category):
                ops, args, project = self.project(category, category)
                initial_text = ops.store_get(args)["items"][0]["text"]
                identifier = self.preset(ops, args, "Original", "Customized")
                self.choose(ops, args, "open", id=identifier, remember=True)
                path = self.settings / "lyrics_presets" / identifier
                original = path.read_bytes()
                record = project_record(project, category + "_voicepack.json")
                data = read_json(record)
                rows = data["languages"]["en"]["items"] if category == "air" else data["items"]
                key = next(iter(rows))
                audio = {"audio_id": "kept-audio", "sha256": "evidence", "state": "ready"}
                rows[key]["current_audio"] = copy.deepcopy(audio)
                rows[key]["history"] = [{"audio_id": "old-audio"}]
                write_json(record, data)
                result = self.choose(ops, args, "restore")
                self.assertTrue(result["current"]["builtin"])
                self.assertEqual(result["remembered_id"], "")
                restored = read_json(record)
                after = restored["languages"]["en"]["items"][key] if category == "air" else restored["items"][key]
                self.assertEqual(after["text"], initial_text)
                self.assertEqual(after["current_audio"], audio)
                self.assertEqual(after["history"], rows[key]["history"])
                self.assertEqual(path.read_bytes(), original)
                reopened = self.reopened(ops)
                self.assertFalse(self.choose(reopened, args, "enter")["applied"])
                self.assertTrue(path.exists())

    def test_missing_or_corrupt_default_keeps_current_and_preferences(self):
        for category in ("air", "land"):
            with self.subTest(category=category):
                ops, args, project = self.project(category, category)
                identifier = self.preset(ops, args, "Remembered", "Saved")
                self.choose(ops, args, "open", id=identifier, remember=True)
                self.edit(ops, args, "Keep me")
                record = project_record(project, category + "_voicepack.json")
                before, settings = record.read_bytes(), (self.settings / "app_settings.json").read_bytes()
                path = self.settings / "lyrics_presets" / identifier
                path.unlink()
                for bad in (False, True):
                    if bad:
                        path.write_bytes(b"broken workbook")
                    result = self.choose(self.reopened(ops), args, "enter")
                    self.assertFalse(result["applied"])
                    self.assertEqual(result["warning_code"], "lyrics_default_unavailable")
                    self.assertEqual(result["remembered_id"], identifier)
                    self.assertEqual(record.read_bytes(), before)
                    self.assertEqual((self.settings / "app_settings.json").read_bytes(), settings)

    def test_preference_failure_rolls_back_text_bytes_and_preserves_other_settings(self):
        for category in ("air", "land"):
            with self.subTest(category=category):
                ops, args, project = self.project(category, category)
                identifier = self.preset(ops, args, "Failure", "Proposed")
                self.edit(ops, args, "Existing")
                document = settings_defaults()
                document["profile"]["name"] = "Fictional profile"
                document["extra_compatible_field"] = {"keep": True}
                write_json(self.settings / "app_settings.json", document)
                record = project_record(project, category + "_voicepack.json")
                before = record.read_bytes()
                original_settings = (self.settings / "app_settings.json").read_bytes()
                with patch("voicepack_backend.app_settings.write_json", side_effect=PermissionError("injected denial")):
                    with self.assertRaises(ProjectOpsError):
                        self.choose(ops, args, "open", id=identifier, remember=True)
                self.assertEqual(record.read_bytes(), before)
                self.assertEqual((self.settings / "app_settings.json").read_bytes(), original_settings)
                self.choose(ops, args, "open", id=identifier, remember=True)
                saved = read_json(self.settings / "app_settings.json")
                self.assertEqual(saved["profile"], document["profile"])
                self.assertEqual(saved["extra_compatible_field"], document["extra_compatible_field"])

    def test_stale_revision_and_path_escape_fail_without_changes(self):
        for category in ("air", "land"):
            with self.subTest(category=category):
                ops, args, project = self.project(category, category)
                identifier = self.preset(ops, args, "Valid", "Saved")
                stale = ops.store_get(args)["revision"]
                self.edit(ops, args, "Newer edit")
                record = project_record(project, category + "_voicepack.json")
                before = record.read_bytes()
                with self.assertRaises(ProjectOpsError):
                    self.choose(ops, args, "open", id=identifier, remember=True, expected_revision=stale)
                for malicious in ("../other.xlsx", identifier.rsplit("/", 1)[0] + "/../other.xlsx"):
                    with self.assertRaises(ProjectOpsError):
                        self.choose(ops, args, "preview", id=malicious)
                self.assertEqual(record.read_bytes(), before)
                self.assertFalse((self.settings / "app_settings.json").exists())

    def test_air_four_language_restore_preserves_unselected_partitions(self):
        ops, args, project = self.project("四语", "air", "zh")
        for language in ("zh", "jp", "en", "ru"):
            ops.store_ensure({**args, "language": language})
        for language in ("zh", "jp", "en", "ru"):
            scope = {**args, "language": language}
            before = air_voicepack.load_air_store(project)
            self.edit(ops, scope, "Temporary change")
            self.choose(ops, scope, "restore")
            after = air_voicepack.load_air_store(project)
            template, _ = air_voicepack._load_bundled_air_template(language=language)
            actual = after["languages"][language]
            self.assertEqual([(actual["items"][row["trigger_id"]]["filename"],
                               actual["items"][row["trigger_id"]]["text"]) for row in template["entries"]],
                             [(row["filename"], row["text"]) for row in template["entries"]])
            for other in set(("zh", "jp", "en", "ru")) - {language}:
                self.assertEqual(after["languages"][other], before["languages"][other])


if __name__ == "__main__":
    unittest.main()
