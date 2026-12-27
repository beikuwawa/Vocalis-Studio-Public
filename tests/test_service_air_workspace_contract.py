"""Small real-file Air text/table contract; no Qt, models or audio processing."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import air_voicepack as air
from voicepack_backend.project_paths import project_record
from voicepack_backend.storage import file_hash, read_json, write_json
from voicepack_service.air_ops import AirOps
from voicepack_service.project_ops import ProjectOps, ProjectOpsError


class AirWorkspaceContractTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="air contract 中文 空格 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "项目 测试"
        self.project.mkdir()
        self.config = {"schema_version": 1, "layout_version": 1, "project_id": "air_contract",
                       "category": "air", "name": "虚构测试", "workflow": "gsv", "language": "zh",
                       "speakers": [{"id": "speaker_main", "name": "虚构"}]}
        write_json(self.project / "project.json", self.config)
        self.projects = ProjectOps()
        self.projects.opened = {"path": self.project, "config": copy.deepcopy(self.config)}
        self.ops = AirOps(self.projects)

    def payload(self, language="en", **extra):
        return {"project_id": "air_contract", "language": language, **extra}

    def ensure(self, language="en"):
        return self.ops.store_ensure(self.payload(language))

    def assert_code(self, code, function, *args):
        with self.assertRaises(ProjectOpsError) as caught:
            function(*args)
        self.assertEqual(caught.exception.code, code)

    def test_shared_authority_four_languages_and_read_only_get(self):
        path = project_record(self.project, air.STORE_NAME)
        initial = self.ops.store_get(self.payload())
        self.assertFalse(initial["initialized"])
        self.assertEqual(initial["counts"]["total"], 0)
        self.assertFalse(path.exists())
        for language, target in (("zh", "all_zh"), ("jp", "all_ja"), ("en", "en"), ("ru", "ru")):
            result = self.ensure(language)
            self.assertTrue(result["initialized"])
            self.assertEqual(result["counts"]["total"], 65)
            self.assertEqual(result["text_lang"], target)
            self.assertEqual(len(result["revision"]), 64)
            self.assertEqual(result["speaker_id"], "")
            before = path.read_bytes()
            self.assertEqual(self.ensure(language)["revision"], result["revision"])
            self.assertEqual(path.read_bytes(), before)
        row = self.ops.store_get(self.payload())["items"][0]
        self.assertTrue({"item_id", "filename", "description", "text", "text_revision", "ready",
                         "status", "has_audio", "group_id", "family_id", "section"}.issubset(row))
        selected = self.ops.store_get(self.payload(query="VWS_AHEAD", limit=1))
        self.assertEqual(selected["matched"], 1)
        self.assertEqual(selected["items"][0]["item_id"], "vws_ahead")
        self.assertEqual(self.ops.store_get(self.payload(limit=120))["returned"], 65)

    def test_text_cas_blank_isolation_and_history_preservation(self):
        self.ensure("zh")
        self.ensure("jp")
        result = self.ensure()
        store = air.load_air_store(self.project)
        item = store["languages"]["en"]["items"]["vws_ahead"]
        item["current_audio"] = {"audio_id": "kept_audio", "sha256": "frozen"}
        item["history"] = [{"audio_id": "kept_history"}]
        air.save_air_store(self.project, store)
        before = air.load_air_store(self.project)
        revision = self.ops.store_get(self.payload())["revision"]
        updated = self.ops.text_set(self.payload(item_id="vws_ahead", text="",
                                                expected_revision=revision))
        self.assertFalse(updated["item"]["ready"])
        self.assertEqual(updated["item"]["text"], "")
        self.assertGreater(updated["item"]["text_revision"], result["items"][0]["text_revision"])
        after = air.load_air_store(self.project)
        self.assertEqual(after["languages"]["zh"], before["languages"]["zh"])
        self.assertEqual(after["languages"]["jp"], before["languages"]["jp"])
        self.assertEqual(after["languages"]["en"]["items"]["vws_ahead"]["history"], item["history"])
        self.assertEqual(updated["item"]["audio_id"], "kept_audio")
        self.assert_code("air_revision_stale", self.ops.text_set,
                         self.payload(item_id="vws_ahead", text="late", expected_revision=revision))
        self.assert_code("air_project_stale", self.ops.store_get,
                         {"project_id": "wrong", "language": "en"})

    def test_tools_owner_and_optional_existing_training_selection(self):
        class NoTraining:
            session = None

            def _require_session(self):
                raise AssertionError("Text operations must not initialize training")

        self.ops = AirOps(self.projects, NoTraining())
        self.assertEqual(self.ensure()["speaker_id"], "")
        self.ops.train.session = {"path": self.project, "config": self.config,
                                  "speaker_id": "speaker_main"}
        self.assertEqual(self.ops.store_get(self.payload())["speaker_id"], "speaker_main")
        self.ops.train.session["path"] = self.root / "different"
        self.assertEqual(self.ops.store_get(self.payload())["speaker_id"], "")
        self.config.update(workflow="tools", speakers=[{"id": "audio_owner", "role": "tool_audio_owner"}])
        write_json(self.project / "project.json", self.config)
        self.projects.opened["config"] = copy.deepcopy(self.config)
        tools = self.ensure("jp")
        self.assertEqual(tools["speaker_id"], "audio_owner")
        self.assertEqual(tools["counts"]["needs_text"], 65)
        self.assertTrue(all(row["text"] == "" for row in tools["items"]))

    def test_real_xlsx_roundtrip_preview_adopt_and_overwrite_backup(self):
        initial = self.ensure()
        saved = self.ops.lyrics_export(self.payload(expected_revision=initial["revision"]))
        path = Path(saved["path"])
        original = path.read_bytes()
        self.assertEqual(len(air.read_air_mapping(path, language="en")["rows"]), 65)
        changed = self.ops.text_set(self.payload(item_id="vws_ahead", text="User edited text",
                                                expected_revision=saved["revision"]))
        preview = self.ops.lyrics_preview(self.payload(path=str(path)))
        self.assertEqual(preview["changed"], 1)
        self.assertEqual(preview["items"][0]["item_id"], "vws_ahead")
        adopted = self.ops.lyrics_adopt(self.payload(path=str(path), expected_revision=changed["revision"],
                                                   expected_sha256=preview["path_sha256"]))
        self.assertEqual(adopted["changed"], 1)
        self.assertEqual(adopted["items"][0]["text"], initial["items"][0]["text"])
        summary = self.ops.lyrics_export(self.payload(expected_revision=adopted["revision"]))
        self.assertTrue(summary["exists"])
        self.assertEqual(path.read_bytes(), original)
        replaced = self.ops.lyrics_export(self.payload(expected_revision=adopted["revision"], overwrite=True,
                                                      expected_sha256=summary["path_sha256"]))
        self.assertEqual(Path(replaced["backup_path"]).read_bytes(), original)
        self.assertEqual(replaced["sha256"], file_hash(path))

    def test_replaced_workbook_write_failure_and_late_project_switch(self):
        initial = self.ensure()
        path = self.root / "共享 台词.xlsx"
        saved = self.ops.lyrics_export(self.payload(path=str(path), expected_revision=initial["revision"]))
        preview = self.ops.lyrics_preview(self.payload(path=str(path)))
        path.write_bytes(path.read_bytes() + b"changed")  # Still readable ZIP, different content identity.
        self.assert_code("air_lyrics_stale", self.ops.lyrics_adopt,
                         self.payload(path=str(path), expected_revision=saved["revision"],
                                      expected_sha256=preview["path_sha256"]))
        old = path.read_bytes()
        with patch.object(air, "write_air_lyrics", side_effect=OSError("simulated read-only destination")):
            self.assert_code("air_lyrics_write_failed", self.ops.lyrics_export,
                             self.payload(path=str(path), expected_revision=saved["revision"], overwrite=True,
                                          expected_sha256=file_hash(path)))
        self.assertEqual(path.read_bytes(), old)
        before_store = project_record(self.project, air.STORE_NAME).read_bytes()
        reader = air.read_air_mapping

        def change_project(*args, **kwargs):
            result = reader(*args, **kwargs)
            self.projects.opened = None
            return result

        with patch.object(air, "read_air_mapping", side_effect=change_project):
            self.assert_code("air_project_stale", self.ops.lyrics_adopt,
                             self.payload(path=str(path), expected_revision=saved["revision"],
                                          expected_sha256=file_hash(path)))
        self.assertEqual(project_record(self.project, air.STORE_NAME).read_bytes(), before_store)

    def test_partial_partition_and_initialization_failure_do_not_reset(self):
        self.ensure()
        path = project_record(self.project, air.STORE_NAME)
        store = read_json(path)
        store["languages"]["en"]["items"].pop("vws_ahead")
        write_json(path, store)
        before = path.read_bytes()
        self.assert_code("air_language_invalid", self.ops.store_get, self.payload())
        self.assert_code("air_initialization_failed", self.ops.store_ensure, self.payload())
        self.assertEqual(path.read_bytes(), before)
        with patch.object(air, "ensure_air_language", side_effect=OSError("missing template")):
            self.assert_code("air_initialization_failed", self.ops.store_ensure, self.payload("jp"))
        self.assertEqual(path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
