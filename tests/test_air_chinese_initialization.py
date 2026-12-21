"""Reviewed Chinese defaults use the same safe language initializer; no models."""
import copy
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import air_voicepack as air
from voicepack_backend.storage import file_hash, object_hash, read_json, write_json


class AirChineseInitializationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="中文 首次加载 空格 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "已有日英 项目"
        self.project.mkdir()
        write_json(self.project / "training_workspace.json", {"project_id": "project1"})
        air.ensure_air_language(self.project, "jp", expected_project_id="project1")
        self.before = air.ensure_air_language(self.project, "en", expected_project_id="project1")
        self.path = self.project / air.STORE_NAME
        self.template = read_json(Path(air.__file__).parent / "data/air_lyrics_zh_v1.json")

    def initialize(self, **kwargs):
        return air.ensure_air_language(self.project, "zh", expected_project_id="project1", **kwargs)

    def test_empty_legacy_partition_initializes_exact_65_and_preserves_siblings(self):
        self.assertEqual(air.air_language_status(self.before, "zh")["state"], "uninitialized")
        result = self.initialize()
        for language in ("jp", "en"):
            self.assertEqual(result["languages"][language], self.before["languages"][language])
        part = result["languages"]["zh"]
        self.assertEqual([{key: part["items"][identity][key] for key in ("trigger_id", "filename", "text")}
            for identity in part["order"]], self.template["entries"])
        self.assertEqual(air.air_language_status(result, "zh")["ready"], 65)
        self.assertEqual(part["initialization"]["template_id"], "VocalisStudio.AirLyrics.ZH")
        self.assertEqual(part["items"]["vws_low"]["raw_chinese"], "低")

    def test_new_project_and_missing_partition_share_same_entry(self):
        fresh = air.ensure_air_language(self.root / "新中文", "zh", expected_project_id="new1")
        value = copy.deepcopy(self.before)
        value["languages"].pop("zh")
        air.save_air_store(self.project, value)
        self.assertEqual(self.initialize()["languages"]["zh"]["order"], fresh["languages"]["zh"]["order"])

    def test_read_only_load_status_do_not_initialize(self):
        before = self.path.read_bytes()
        for _ in range(3):
            self.assertEqual(air.air_language_status(air.load_air_store(self.project), "zh")["total"], 0)
        self.assertEqual(self.path.read_bytes(), before)

    def test_reopen_is_idempotent_and_does_not_require_template(self):
        expected = self.initialize()
        before = self.path.read_bytes()
        for _ in range(3):
            self.assertEqual(self.initialize(template_path=self.root / "missing.json"), expected)
            self.assertEqual(self.path.read_bytes(), before)

    def test_missing_marker_edits_cleared_text_audio_and_history_preserved(self):
        value = self.initialize()
        part = value["languages"]["zh"]
        part.pop("initialization")
        value["sources"] = [source for source in value["sources"] if source.get("language") != "zh"]
        first = part["items"]["vws_ahead"]
        first.update(text="用户已编辑", text_revision=7, user_edited=True,
            current_audio={"sha256": "kept", "edit_state": {"revision": 4}}, history=[{"source": "keep"}])
        part["items"]["vws_low"].update(text="", ready=False, user_edited=True, text_revision=8)
        expected = air.save_air_store(self.project, value)
        before = self.path.read_bytes()
        self.assertEqual(self.initialize(template_path=self.root / "missing.json"), expected)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(air.air_language_status(expected, "zh")["pending"], 1)

    def test_empty_partition_with_initialization_source_or_save_evidence_not_overwritten(self):
        for evidence in ("marker", "source", "saved"):
            with self.subTest(evidence=evidence):
                value = copy.deepcopy(self.before)
                if evidence == "marker":
                    value["languages"]["zh"]["initialization"] = {"state": "initialized"}
                elif evidence == "source":
                    value["sources"].append({"sha256": "old_zh_source"})  # Legacy defaults to zh.
                else:
                    value["lyrics_files"] = {"zh": {"path": "saved.xlsx"}}
                air.save_air_store(self.project, value)
                before = self.path.read_bytes()
                with self.assertRaisesRegex(ValueError, "原数据"):
                    self.initialize()
                self.assertEqual(self.path.read_bytes(), before)

    def test_partial_duplicate_or_mismatched_keys_are_not_reset(self):
        complete = self.initialize()
        def mismatch(part):
            row = part["items"].pop("vws_low")
            row["trigger_id"] = "unknown_low"
            part["items"]["unknown_low"] = row
            part["order"][part["order"].index("vws_low")] = "unknown_low"
        for mutate in (lambda part: part["items"].pop("vws_low"),
                lambda part: part["order"].append("vws_low"), mismatch):
            value = copy.deepcopy(complete)
            mutate(value["languages"]["zh"])
            air.save_air_store(self.project, value)
            before = self.path.read_bytes()
            with self.assertRaises(ValueError):
                self.initialize()
            self.assertEqual(self.path.read_bytes(), before)

    def test_missing_invalid_or_self_signed_template_rejected_then_retry(self):
        before = self.path.read_bytes()
        missing = self.root / "不存在.json"
        with self.assertRaisesRegex(ValueError, "中文.*缺少"):
            self.initialize(template_path=missing)
        for mutate in (lambda value: value.update(template_version=99),
                lambda value: value["entries"].pop(),
                lambda value: value["entries"][0].update(text="未经审核的正文")):
            changed = copy.deepcopy(self.template)
            mutate(changed)
            changed["entries_sha256"] = object_hash(changed["entries"])
            write_json(missing, changed)
            with self.assertRaises(ValueError):
                self.initialize(template_path=missing)
            self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(len(self.initialize()["languages"]["zh"]["items"]), 65)

    def test_atomic_write_failure_preserves_original_and_can_retry(self):
        before = self.path.read_bytes()
        with patch("voicepack_backend.storage.os.replace", side_effect=PermissionError("模拟写入失败")):
            with self.assertRaises(PermissionError):
                self.initialize()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(air.air_language_status(self.initialize(), "zh")["state"], "ready")

    def test_wrong_project_identity_does_not_write(self):
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "身份"):
            air.ensure_air_language(self.project, "zh", expected_project_id="another1")
        self.assertEqual(self.path.read_bytes(), before)

    def test_concurrent_import_wins_over_late_template_and_sibling_edit_survives(self):
        original = air._load_bundled_air_template
        def delayed(path=None, language="jp"):
            air.update_air_text(self.project, "vws_ahead", "saved English", "en")
            rows = [dict(row, language="zh", text="用户导入正文", ready=True, issues=[])
                for row in self.template["entries"]]
            air.import_air_mapping(self.project, {"language": "zh", "rows": rows,
                "source": {"language": "zh", "sha256": "user_import"}}, "zh")
            return original(path, language)
        with patch.object(air, "_load_bundled_air_template", side_effect=delayed):
            result = self.initialize()
        self.assertEqual(result["languages"]["zh"]["items"]["vws_ahead"]["text"], "用户导入正文")
        self.assertEqual(result["languages"]["en"]["items"]["vws_ahead"]["text"], "saved English")
        self.assertNotIn("initialization", result["languages"]["zh"])

    def test_concurrent_duplicate_requests_commit_once(self):
        with patch.object(air, "write_json", wraps=air.write_json) as write:
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: self.initialize(), range(2)))
        self.assertEqual(results[0], results[1])
        self.assertEqual(write.call_count, 1)

    def test_65_source_mapping_19_overrides_and_bundled_siblings_match(self):
        source = Path("D:/牢贝 空战 ver1.4.xlsx")
        if not source.is_file():
            self.skipTest("Original user workbook unavailable; portable resource tests remain applicable")
        before = file_hash(source)
        mapping = air.read_air_mapping(source, language="zh")
        self.assertEqual(before, self.template["source"]["sha256"])
        self.assertEqual(mapping["stats"], {"total": 65, "ready": 65, "pending": 0})
        entries = [{key: row[key] for key in ("trigger_id", "filename", "text")} for row in mapping["rows"]]
        self.assertEqual(entries, self.template["entries"])
        self.assertEqual(len(air.TEXT_OVERRIDES), 19)
        for row in mapping["rows"]:
            if row["row"] in air.TEXT_OVERRIDES:
                self.assertEqual(row["text"], air.TEXT_OVERRIDES[row["row"]])
        for language in ("jp", "en"):
            sibling, _ = air._load_bundled_air_template(language=language)
            self.assertEqual([(row["trigger_id"], row["filename"]) for row in sibling["entries"]],
                [(row["trigger_id"], row["filename"]) for row in entries])
        self.assertEqual(file_hash(source), before)

    def test_saved_xlsx_roundtrip_keeps_all_mappings_and_user_blank(self):
        self.initialize()
        air.update_air_text(self.project, "vws_ahead", "已保存的用户编辑", "zh")
        current = air.update_air_text(self.project, "vws_low", "", "zh")
        saved = air.write_air_lyrics(self.project, "zh")
        mapping = air.read_air_mapping(saved["path"], language="zh")
        self.assertEqual(mapping["stats"], {"total": 65, "ready": 64, "pending": 1})
        self.assertEqual([(r["trigger_id"], r["filename"], r["text"]) for r in mapping["rows"]],
            [(key, current["languages"]["zh"]["items"][key]["filename"],
                current["languages"]["zh"]["items"][key]["text"]) for key in current["languages"]["zh"]["order"]])

    def test_resource_packaging_includes_reviewed_chinese(self):
        rules = read_json(Path(air.__file__).resolve().parents[1] / "packaging/resource_rules.json")
        self.assertIn("voicepack_backend/data/air_lyrics_zh_v1.json", rules["required_source_resources"])


if __name__ == "__main__":
    unittest.main()
