"""Portable reviewed-template initialization; no GSV or DSP is executed."""
import copy
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import voicepack_backend.air_voicepack as air
from voicepack_backend.storage import file_hash, object_hash, read_json, write_json


class AirLanguageInitializationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="日语 初始化 中文 空格 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "旧中文 项目"
        self.project.mkdir()
        write_json(self.project / "training_workspace.json", {"project_id": "project1"})
        self.template_path = Path(air.__file__).resolve().parent / "data/air_lyrics_jp_v1.json"
        self.template = read_json(self.template_path)
        rows = [dict(entry, language="zh", text="测试中文%s" % number,
                     raw_text="测试夹具", raw_chinese="测试夹具", pronunciation="", notes="",
                     ready=True, issues=[], row=number) for number, entry in enumerate(self.template["entries"], 1)]
        mapping = {"language": "zh", "rows": rows, "issues": [], "source": {
            "sha256": "fixture_zh", "language": "zh", "kind": "test_fixture"}}
        self.before = air.import_air_mapping(self.project, mapping)[0]

    @property
    def store_path(self):
        return self.project / air.STORE_NAME

    def initialize(self, **kwargs):
        return air.ensure_air_language(self.project, "jp", expected_project_id="project1", **kwargs)

    def persist(self, value):
        return air.save_air_store(self.project, value)

    def modified_template(self, modify):
        value = copy.deepcopy(self.template)
        modify(value)
        path = self.root / "组件 中文 空格/日语 模板.json"
        write_json(path, value)
        return path

    def test_legacy_chinese_first_switch_uses_all_reviewed_65(self):
        self.before["sources"][0].pop("language")  # Old source metadata defaults to zh.
        self.before["languages"]["zh"]["items"]["vws_ahead"].update(
            current_audio={"sha256": "private_audio", "edit_state": {"revision": 8}},
            history=[{"source": "preserved"}])
        before = self.persist(self.before)
        self.assertEqual(air.air_language_status(before, "jp")["state"], "uninitialized")
        result = self.initialize()
        self.assertEqual(result["languages"]["zh"], before["languages"]["zh"])
        self.assertEqual(result["languages"]["en"], before["languages"]["en"])
        self.assertEqual(air.air_language_status(result, "jp")["state"], "ready")
        self.assertEqual([(row["trigger_id"], row["filename"], row["text"]) for row in self.template["entries"]],
                         [(key, result["languages"]["jp"]["items"][key]["filename"],
                           result["languages"]["jp"]["items"][key]["text"]) for key in result["languages"]["jp"]["order"]])
        self.assertEqual(result["sources"][:-1], before["sources"])
        self.assertEqual(result["sources"][-1]["kind"], "bundled_template")
        self.assertNotIn("path", result["sources"][-1])

    def test_missing_partition_is_initialized_without_affecting_chinese(self):
        self.before["languages"].pop("jp")
        self.persist(self.before)
        self.assertEqual(len(self.initialize()["languages"]["jp"]["items"]), 65)

    def test_new_project_and_existing_project_share_same_entry(self):
        fresh = self.root / "新 项目"
        result = air.ensure_air_language(fresh, "jp", expected_project_id="new1")
        self.assertEqual(result["project_id"], "new1")
        self.assertEqual(result["languages"]["jp"]["order"], self.initialize()["languages"]["jp"]["order"])

    def test_read_only_status_and_load_do_not_initialize(self):
        before = self.store_path.read_bytes()
        for _ in range(3):
            self.assertEqual(air.air_language_status(air.load_air_store(self.project), "jp")["total"], 0)
        self.assertEqual(self.store_path.read_bytes(), before)

    def test_reopen_and_repeated_switch_are_byte_idempotent(self):
        result = self.initialize()
        before = self.store_path.read_bytes()
        for _ in range(4):
            self.assertEqual(self.initialize(), result)
            self.assertEqual(self.store_path.read_bytes(), before)
        self.assertEqual(len([source for source in result["sources"] if source.get("language") == "jp"]), 1)

    def test_existing_edit_and_manually_cleared_text_preserved_without_marker(self):
        value = self.initialize()
        value["languages"]["jp"].pop("initialization")
        value["sources"] = [source for source in value["sources"] if source.get("language", "zh") != "jp"]
        first = value["languages"]["jp"]["items"]["vws_ahead"]
        first.update(text="", ready=False, user_edited=True, text_revision=4, status="pending",
                     current_audio={"source_sha": "old"}, history=[{"edit_state": "preserved"}])
        second = value["languages"]["jp"]["items"]["vws_airbrake"]
        second.update(text="ユーザー編集", text_revision=7)
        value = self.persist(value)
        before = self.store_path.read_bytes()
        self.assertEqual(air.air_language_status(value, "jp")["state"], "ready")
        self.assertEqual(air.air_language_status(value, "jp")["pending"], 1)
        self.assertEqual(self.initialize(template_path=self.root / "不存在.json"), value)
        self.assertEqual(self.store_path.read_bytes(), before)

    def test_explicit_initialized_empty_partition_is_never_replaced(self):
        self.before["languages"]["jp"]["initialization"] = {"state": "initialized", "method": "import"}
        self.persist(self.before)
        before = self.store_path.read_bytes()
        with self.assertRaisesRegex(ValueError, "存在初始化.*条目为空"):
            self.initialize()
        self.assertEqual(self.store_path.read_bytes(), before)

    def test_import_or_saved_table_evidence_prevents_empty_overwrite(self):
        for marker in ("source", "saved", "audio", "edits"):
            with self.subTest(marker=marker):
                value = copy.deepcopy(self.before)
                if marker == "source":
                    value["sources"].append({"language": "jp", "sha256": "previous_import"})
                elif marker == "saved":
                    value["lyrics_files"] = {"jp": {"path": "previous.xlsx"}}
                else:
                    value["languages"]["jp"][marker] = {"prior": "do not overwrite"}
                self.persist(value)
                before = self.store_path.read_bytes()
                with self.assertRaisesRegex(ValueError, "条目为空"):
                    self.initialize()
                self.assertEqual(self.store_path.read_bytes(), before)

    def test_initialization_preserves_additional_empty_partition_metadata(self):
        self.before["languages"]["jp"]["history"] = []
        self.before["languages"]["jp"]["custom_metadata"] = {"keep": "value"}
        self.persist(self.before)
        result = self.initialize()
        self.assertEqual(result["languages"]["jp"]["history"], [])
        self.assertEqual(result["languages"]["jp"]["custom_metadata"], {"keep": "value"})

    def test_partial_missing_item_diagnostic_keeps_all_data(self):
        value = self.initialize()
        value["languages"]["jp"]["items"].pop("vws_ahead")
        self.persist(value)
        before = self.store_path.read_bytes()
        status = air.air_language_status(value, "jp")
        self.assertEqual(status["state"], "invalid")
        self.assertIn("vws_ahead", status["message"])
        with self.assertRaisesRegex(ValueError, "缺失条目"):
            self.initialize()
        self.assertEqual(self.store_path.read_bytes(), before)

    def test_order_duplicate_or_identity_mismatch_is_explicit(self):
        for kind in ("order", "identity", "language", "invalid_text"):
            with self.subTest(kind=kind):
                value = self.initialize()
                if kind == "order":
                    value["languages"]["jp"]["order"][1] = "vws_ahead"
                else:
                    item = value["languages"]["jp"]["items"]["vws_ahead"]
                    item[{"identity": "trigger_id", "language": "language", "invalid_text": "text"}[kind]] = {
                        "identity": "different", "language": "zh", "invalid_text": "\x00"}[kind]
                self.assertEqual(air.air_language_status(value, "jp")["state"], "invalid")

    def test_existing_japanese_65_with_replaced_stable_key_is_diagnosed(self):
        value = self.initialize()
        partition = value["languages"]["jp"]
        row = partition["items"].pop("vws_ahead")
        row.update(trigger_id="replacement_key", filename="replacement_key.wav")
        partition["items"]["replacement_key"] = row
        partition["order"][0] = "replacement_key"
        self.persist(value)
        before = self.store_path.read_bytes()
        status = air.air_language_status(value, "jp")
        self.assertEqual(status["state"], "invalid")
        self.assertIn("缺少：vws_ahead", status["message"])
        self.assertIn("新增：replacement_key", status["message"])
        with patch.object(air, "_load_bundled_air_template", side_effect=AssertionError("saved data must not load template")):
            with self.assertRaisesRegex(ValueError, "稳定触发键不匹配"):
                self.initialize()
        self.assertEqual(self.store_path.read_bytes(), before)

    def test_saved_japanese_key_check_ignores_order_and_text_differences(self):
        value = self.initialize()
        partition = value["languages"]["jp"]
        partition["order"].reverse()
        partition["items"]["vws_ahead"].update(text="ユーザーの選択", user_edited=True)
        self.persist(value)
        before = self.store_path.read_bytes()
        self.assertEqual(air.air_language_status(value, "jp")["state"], "ready")
        self.initialize(template_path=self.root / "missing.json")
        self.assertEqual(self.store_path.read_bytes(), before)

    def test_invalid_partition_types_report_without_writing(self):
        for partition in (None, [], {"order": None, "items": {}}, {"order": [], "items": []}):
            with self.subTest(partition=partition):
                value = copy.deepcopy(self.before)
                value["languages"]["jp"] = partition
                self.persist(value)
                before = self.store_path.read_bytes()
                with self.assertRaisesRegex(ValueError, "结构无效|必须为"):
                    self.initialize()
                self.assertEqual(self.store_path.read_bytes(), before)

    def test_missing_template_failure_can_retry_without_losing_chinese(self):
        before = self.store_path.read_bytes()
        with self.assertRaisesRegex(ValueError, "缺少随附审核模板"):
            self.initialize(template_path=self.root / "缺失.json")
        self.assertEqual(self.store_path.read_bytes(), before)
        self.assertEqual(len(self.initialize()["languages"]["jp"]["items"]), 65)

    def test_template_invalid_format_is_rejected(self):
        for field, value in (("schema_version", 2), ("language", "zh"), ("template_version", 9), ("template_id", "other")):
            with self.subTest(field=field):
                path = self.modified_template(lambda template: template.update({field: value}))
                before = self.store_path.read_bytes()
                with self.assertRaisesRegex(ValueError, "格式或版本无效"):
                    self.initialize(template_path=path)
                self.assertEqual(self.store_path.read_bytes(), before)

    def test_template_missing_duplicate_key_and_empty_body_rejected(self):
        alterations = [lambda template: template["entries"].pop(),
                       lambda template: template["entries"][0].update(trigger_id=template["entries"][1]["trigger_id"]),
                       lambda template: template["entries"][0].update(text=""),
                       lambda template: template["entries"][0].update(filename="bad/file.wav")]
        for alter in alterations:
            with self.subTest(alter=alter):
                path = self.modified_template(alter)
                before = self.store_path.read_bytes()
                with self.assertRaisesRegex(ValueError, "条目无效"):
                    self.initialize(template_path=path)
                self.assertEqual(self.store_path.read_bytes(), before)

    def test_template_reviewed_body_fingerprint_cannot_be_self_replaced(self):
        def change(template):
            template["entries"][0]["text"] = "未经审核的新正文"
            template["entries_sha256"] = object_hash(template["entries"])
        path = self.modified_template(change)
        before = self.store_path.read_bytes()
        with self.assertRaisesRegex(ValueError, "审核模板校验不匹配"):
            self.initialize(template_path=path)
        self.assertEqual(self.store_path.read_bytes(), before)

    def test_template_utf8_decode_failure_is_clear(self):
        path = self.root / "损坏.json"
        path.write_bytes(b"invalid json")
        with self.assertRaisesRegex(ValueError, "无法读取随附模板"):
            self.initialize(template_path=path)

    def test_template_reading_from_chinese_space_path_and_different_cwd(self):
        path = self.modified_template(lambda template: None)
        previous = Path.cwd()
        try:
            os.chdir(self.root)
            result = self.initialize(template_path=path)
        finally:
            os.chdir(previous)
        self.assertEqual(result["languages"]["jp"]["items"]["vws_ahead"]["text"], "12時方向")

    def test_project_identity_mismatch_never_writes(self):
        before = self.store_path.read_bytes()
        with self.assertRaisesRegex(ValueError, "项目身份已改变"):
            air.ensure_air_language(self.project, "jp", expected_project_id="different")
        self.assertEqual(self.store_path.read_bytes(), before)

    def test_template_key_set_mismatch_does_not_guess_mapping(self):
        value = copy.deepcopy(self.before)
        row = value["languages"]["zh"]["items"].pop("vws_ahead")
        row.update(trigger_id="custom_key", filename="custom_key.wav")
        value["languages"]["zh"]["items"]["custom_key"] = row
        value["languages"]["zh"]["order"][0] = "custom_key"
        self.persist(value)
        before = self.store_path.read_bytes()
        with self.assertRaisesRegex(ValueError, "触发键不匹配"):
            self.initialize()
        self.assertEqual(self.store_path.read_bytes(), before)

    def test_write_failure_preserves_store_and_retry_initializes_once(self):
        before = self.store_path.read_bytes()
        with patch.object(air, "write_json", side_effect=OSError("模拟不可写")):
            with self.assertRaisesRegex(OSError, "不可写"):
                self.initialize()
        self.assertEqual(self.store_path.read_bytes(), before)
        self.assertEqual(len(self.initialize()["languages"]["jp"]["items"]), 65)

    def test_atomic_publish_failure_preserves_store_bytes(self):
        before = self.store_path.read_bytes()
        with patch("voicepack_backend.storage.os.replace", side_effect=OSError("模拟发布失败")):
            with self.assertRaisesRegex(OSError, "发布失败"):
                self.initialize()
        self.assertEqual(self.store_path.read_bytes(), before)
        self.assertFalse(list(self.project.glob(".air_voicepack.json*.tmp")))

    def test_concurrent_chinese_edit_survives_template_load(self):
        original = air._load_bundled_air_template
        entered, edited = threading.Event(), threading.Event()
        def delayed(template_path=None):
            entered.set()
            self.assertTrue(edited.wait(5))
            return original(template_path)
        with patch.object(air, "_load_bundled_air_template", side_effect=delayed):
            with ThreadPoolExecutor(max_workers=2) as executor:
                pending = executor.submit(self.initialize)
                self.assertTrue(entered.wait(5))
                air.update_air_text(self.project, "vws_ahead", "并发已保存编辑")
                edited.set()
                result = pending.result(timeout=5)
        self.assertEqual(result["languages"]["zh"]["items"]["vws_ahead"]["text"], "并发已保存编辑")

    def test_concurrent_import_survives_late_initialization(self):
        original = air._load_bundled_air_template
        def import_first(template_path=None):
            mapping = {"language": "jp", "rows": [dict(entry, language="jp", text="用户导入%s" % number,
                        ready=True, issues=[]) for number, entry in enumerate(self.template["entries"], 1)],
                        "issues": [], "source": {"sha256": "imported_jp", "language": "jp"}}
            air.import_air_mapping(self.project, mapping, "jp")
            return original(template_path)
        with patch.object(air, "_load_bundled_air_template", side_effect=import_first):
            result = self.initialize()
        self.assertEqual(result["languages"]["jp"]["items"]["vws_ahead"]["text"], "用户导入1")
        self.assertNotIn("initialization", result["languages"]["jp"])
        self.assertEqual(result["sources"][-1]["sha256"], "imported_jp")

    def test_two_initialization_requests_only_commit_once(self):
        original = air.write_json
        with patch.object(air, "write_json", wraps=original) as write:
            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(executor.map(lambda _: self.initialize(), range(2)))
        self.assertEqual(results[0], results[1])
        self.assertEqual(write.call_count, 1)

    def test_chinese_entry_never_automatically_imports_or_rewrites(self):
        before = self.store_path.read_bytes()
        self.assertEqual(air.ensure_air_language(self.project, "zh"), self.before)
        self.assertEqual(self.store_path.read_bytes(), before)

    def test_saved_japanese_xlsx_roundtrip_all_65_matches_reviewed_template(self):
        store = self.initialize()
        result = air.write_air_lyrics(self.project, "jp")
        mapping = air.read_air_mapping(result["path"], language="jp")
        expected = [(entry["trigger_id"], entry["filename"], entry["text"]) for entry in self.template["entries"]]
        self.assertEqual([(row["trigger_id"], row["filename"], row["text"]) for row in mapping["rows"]], expected)
        self.assertEqual(mapping["stats"], {"total": 65, "ready": 65, "pending": 0})
        self.assertEqual(air.load_air_store(self.project)["languages"]["zh"], store["languages"]["zh"])


if __name__ == "__main__":
    unittest.main()
