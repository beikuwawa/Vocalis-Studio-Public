from __future__ import annotations

import copy
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

from voicepack_backend import land_lyrics as lyrics
from voicepack_backend.storage import file_hash


class LandLyricsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.template = lyrics.load_default_land_template()

    def write_fixture(self, value=None):
        path = self.root / "fixture.xlsx"
        lyrics._write_workbook(path, value or self.template)
        return path

    def patch_cell(self, path, coordinate, text=None, formula=False):
        with zipfile.ZipFile(path) as book:
            members = {name: book.read(name) for name in book.namelist()}
        ns = {"s": lyrics._NS}
        sheet = ET.fromstring(members["xl/worksheets/sheet1.xml"])
        cell = sheet.find('.//s:c[@r="' + coordinate + '"]', ns)
        if formula:
            ET.SubElement(cell, "{" + lyrics._NS + "}f").text = "1+1"
        else:
            cell.find("s:is/s:t", ns).text = text
        members["xl/worksheets/sheet1.xml"] = ET.tostring(sheet, encoding="utf-8")
        with zipfile.ZipFile(path, "w") as book:
            for name, data in members.items():
                book.writestr(name, data)

    def semantic(self, value):
        keys = ("group_id", "stem", "filename", "description", "text", "family_id")
        return {item["item_id"]: tuple(item[key] for key in keys) for item in value["items"]}

    def test_committed_store_snapshot_exports_only_current_text_not_runtime_audio(self):
        rows = {row["item_id"]: copy.deepcopy(row) for row in self.template["items"]}
        first = self.template["items"][0]["item_id"]
        rows[first].update(text="当前用户正文", current_audio={"path": "private.wav"}, history=[{"private": True}])
        saved = lyrics.land_template_from_store({"initialized": True, "items": rows})
        self.assertEqual(saved["items"][0]["text"], "当前用户正文")
        self.assertNotIn("current_audio", saved["items"][0])
        self.assertNotIn("history", saved["items"][0])
        self.assertEqual(self.template["items"][0]["text"], "")
        path = self.root / "当前项目 台词.xlsx"
        lyrics.write_land_workbook(path, saved)
        self.assertEqual(self.semantic(lyrics.parse_land_workbook(path)), self.semantic(saved))

    def test_store_snapshot_refuses_missing_slots_or_changed_stable_mapping(self):
        rows = {row["item_id"]: copy.deepcopy(row) for row in self.template["items"]}
        first = next(iter(rows))
        with self.assertRaises(ValueError):
            lyrics.land_template_from_store({"initialized": False, "items": rows})
        del rows[first]
        with self.assertRaises(ValueError):
            lyrics.land_template_from_store({"initialized": True, "items": rows})
        rows[first] = dict(self.template["items"][0], filename="invented.wav")
        with self.assertRaises(ValueError):
            lyrics.land_template_from_store({"initialized": True, "items": rows})

    def test_bundled_authority_exact_counts_and_no_default_text(self):
        value = self.template
        self.assertEqual(value["source_kind"], "user-confirmed-local")
        self.assertEqual(value["source_sha256"], lyrics.SOURCE_SHA256)
        self.assertEqual(value["content_sha256"], lyrics.CONTENT_SHA256)
        self.assertEqual([group["label"] for group in value["groups"]], list(lyrics.GROUP_LABELS))
        self.assertEqual([len(group["item_ids"]) for group in value["groups"]], list(lyrics.GROUP_COUNTS))
        self.assertEqual(len(value["items"]), 1103)
        self.assertTrue(all(item["text"] == "" for item in value["items"]))
        self.assertEqual(len(value["families"]), 387)
        self.assertEqual(sum(f["policy_source"] == "explicit-singleton-no-family-evidence" for f in value["families"]), 194)
        self.assertEqual(self.semantic(value), self.semantic(lyrics.load_default_land_template()))

    def test_exact_dot_stem_and_explicit_engine_family(self):
        item = next(item for item in self.template["items"] if item["stem"] == "voice_message_driver_engine_ready_v1.1")
        self.assertEqual(item["filename"], "voice_message_driver_engine_ready_v1.1.wav")
        family = next(f for f in self.template["families"] if f["family_id"] == item["family_id"])
        self.assertEqual(family["stems"], ["voice_message_driver_engine_ready_v1", "voice_message_driver_engine_ready_v1.1", "voice_message_driver_engine_ready_v2", "voice_message_driver_engine_ready_v3"])
        self.assertEqual(family["policy_source"], "user-confirmed-explicit-exception")
        self.assertEqual(family["evidence"]["source_cells"], ["A363:B366"])

    def test_drone_singleton_and_chief_m_unchanged(self):
        item = next(item for item in self.template["items"] if item["stem"] == "voice_message_commander_drone")
        self.assertEqual(item["description"], "无人机")
        family = next(f for f in self.template["families"] if f["family_id"] == item["family_id"])
        self.assertEqual(family["member_ids"], [item["item_id"]])
        chief = next(g for g in self.template["groups"] if g["group_id"] == "crew:chief_m")
        self.assertEqual(chief["export_parts"], ["crew", "chief_m"])

    def test_read_write_roundtrip_preserves_exact_text_and_empty_text(self):
        self.template["items"][0]["text"] = "=不执行公式 & <标签>\n 中文  "
        target = self.root / "中文 空格.xlsx"
        result = lyrics.write_land_workbook(target, self.template)
        reread = lyrics.parse_land_workbook(target, expected_sha256=result["sha256"])
        self.assertEqual(self.semantic(self.template), self.semantic(reread))
        self.assertEqual(reread["workbook_format"], lyrics.WORKBOOK_FORMAT)
        self.assertEqual(reread["items"][1]["text"], "")

    def test_member_reorder_uses_identity_not_row_number(self):
        self.template["groups"][0]["item_ids"].reverse()
        path = self.write_fixture()
        reread = lyrics.parse_land_workbook(path)
        self.assertEqual(self.semantic(self.template), self.semantic(reread))
        self.assertEqual(reread["groups"][0]["item_ids"], self.template["groups"][0]["item_ids"])
        self.assertNotEqual(reread["items"][0]["source_row"], self.template["items"][-1]["source_row"])

    def test_sha_mismatch_rejected(self):
        with self.assertRaisesRegex(ValueError, "SHA256"):
            lyrics.parse_land_workbook(self.write_fixture(), "0" * 64)

    def test_unknown_group_and_duplicate_stem_rejected(self):
        path = self.write_fixture()
        self.patch_cell(path, "A2", "cheif_m")
        with self.assertRaisesRegex(ValueError, "未知陆战分组"):
            lyrics.parse_land_workbook(path)
        path = self.write_fixture()
        self.patch_cell(path, "A4", self.template["items"][0]["stem"])
        with self.assertRaisesRegex(ValueError, "触发名重复"):
            lyrics.parse_land_workbook(path)

    def test_missing_or_cross_group_slot_rejected(self):
        for replacement in ("unknown_new_trigger", self.template["items"][40]["stem"]):
            path = self.write_fixture()
            self.patch_cell(path, "A3", replacement)
            with self.subTest(replacement=replacement), self.assertRaisesRegex(ValueError, "槽位/分组不匹配"):
                lyrics.parse_land_workbook(path)

    def test_formula_header_and_invalid_text_rejected(self):
        path = self.write_fixture()
        self.patch_cell(path, "C3", formula=True)
        with self.assertRaisesRegex(ValueError, "含公式"):
            lyrics.parse_land_workbook(path)
        path = self.write_fixture()
        self.patch_cell(path, "B1", "不明表头")
        with self.assertRaisesRegex(ValueError, "缺少.*表头"):
            lyrics.parse_land_workbook(path)
        self.template["items"][0]["text"] = "bad\x00text"
        with self.assertRaisesRegex(ValueError, "无效文本"):
            lyrics.write_land_workbook(self.root / "bad.xlsx", self.template)

    def test_overwrite_requires_sha_and_keeps_exact_backup(self):
        path = self.root / "saved.xlsx"
        lyrics.write_land_workbook(path, self.template)
        old = path.read_bytes()
        self.template["items"][0]["text"] = "明确修改"
        for args in ({}, {"overwrite": True}, {"overwrite": True, "expected_existing_sha256": "0" * 64}):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, "确认覆盖"):
                lyrics.write_land_workbook(path, self.template, **args)
        result = lyrics.write_land_workbook(path, self.template, overwrite=True, expected_existing_sha256=file_hash(path))
        self.assertEqual(Path(result["backup_path"]).read_bytes(), old)
        self.assertEqual(lyrics.parse_land_workbook(path)["items"][0]["text"], "明确修改")

    def test_original_source_path_cannot_be_overwritten(self):
        path = self.write_fixture()
        self.template.update(source_path=str(path), workbook_format="source-workbook")
        old = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "不能覆盖.*原始"):
            lyrics.write_land_workbook(path, self.template, overwrite=True, expected_existing_sha256=file_hash(path))
        self.assertEqual(path.read_bytes(), old)

    def test_write_or_publish_failure_preserves_previous_file_and_draft(self):
        path = self.root / "previous.xlsx"
        lyrics.write_land_workbook(path, self.template)
        old = path.read_bytes()
        self.template["items"][0]["text"] = "不丢草稿"
        for name in ("_write_workbook", "os.replace"):
            with self.subTest(name=name), patch("voicepack_backend.land_lyrics." + name, side_effect=PermissionError("fixture denial")):
                with self.assertRaises(PermissionError):
                    lyrics.write_land_workbook(path, self.template, overwrite=True, expected_existing_sha256=file_hash(path))
            self.assertEqual(path.read_bytes(), old)
            self.assertEqual(self.template["items"][0]["text"], "不丢草稿")

    def test_corrupt_default_resource_rejected_without_fallback(self):
        tampered = copy.deepcopy(self.template)
        tampered["items"][0]["description"] = "changed"
        with patch.object(Path, "read_text", return_value=json.dumps(tampered)):
            with self.assertRaisesRegex(ValueError, "身份或内容校验失败"):
                lyrics.load_default_land_template()
        with patch.object(Path, "read_text", side_effect=FileNotFoundError("fixture missing")):
            with self.assertRaisesRegex(ValueError, "模板缺失"):
                lyrics.load_default_land_template()


if __name__ == "__main__":
    unittest.main()
