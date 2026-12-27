"""Reusable table and language tests; generated workbook fixtures are not speech evidence."""
import copy
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

from tests.test_air_voicepack import workbook
from voicepack_backend.air_voicepack import (
    JAPANESE_TEXT_OVERRIDES, LYRICS_COLUMNS, LYRICS_FORMAT, _NS, _xlsx_cells,
    freeze_air_items, get_air_lyrics_path, import_air_mapping, load_air_store,
    read_air_mapping, save_air_store, update_air_text, write_air_lyrics,
)
from voicepack_backend.storage import file_hash, write_json


def alter_cell(path, sheet, coordinate, value=None, formula=None):
    with zipfile.ZipFile(path) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    filename = "xl/worksheets/sheet%s.xml" % sheet
    root = ET.fromstring(members[filename])
    cell = next(c for c in root.findall(".//s:c", _NS) if c.get("r") == coordinate)
    if formula is not None:
        ET.SubElement(cell, "{" + _NS["s"] + "}f").text = formula
    if value is not None:
        cell.find("s:is/s:t", _NS).text = value
    members[filename] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)


class AirLyricsTemplateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="台词表 中文 空格 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "中文 日语项目"
        self.project.mkdir()
        write_json(self.project / "training_workspace.json", {"project_id": "project1"})
        write_json(self.project / "project.json", {"name": "测试空战"})
        self.original = self.root / "原始 台词.xlsx"
        workbook(self.original, {"G%s" % n: "テスト（てすと）" for n in list(range(2, 64)) + [65, 66, 67]})
        self.zh = read_air_mapping(self.original)
        self.jp = read_air_mapping(self.original, language="jp")
        import_air_mapping(self.project, self.zh)

    def japanese(self):
        return import_air_mapping(self.project, self.jp, language="jp")[0]

    def saved(self, language="zh"):
        if language == "jp":
            self.japanese()
        return write_air_lyrics(self.project, language)

    def test_original_japanese_overrides_and_readings(self):
        self.assertEqual(self.jp["stats"], {"total": 65, "ready": 65, "pending": 0})
        for ordinal, text in JAPANESE_TEXT_OVERRIDES.items():
            self.assertEqual(self.jp["rows"][ordinal - 1]["text"], text)
        row = self.jp["rows"][1]
        self.assertEqual(row["text_cell"], "G3")
        self.assertEqual(row["text"], "テスト")
        self.assertEqual(row["pronunciation"], "てすと")
        self.assertEqual([r["trigger_id"] for r in self.zh["rows"]], [r["trigger_id"] for r in self.jp["rows"]])

    def test_real_original_japanese_65_rows_and_critical_choice(self):
        path = Path(os.environ.get("VOCALIS_TEST_AIR_XLSX") or
                    Path(__file__).with_name("fixtures") / "air-65.xlsx")
        if not path.is_file():
            self.skipTest("real source workbook not available")
        before = file_hash(path)
        mapping = read_air_mapping(path, language="jp")
        self.assertEqual(mapping["stats"], {"total": 65, "ready": 65, "pending": 0})
        for ordinal, text in JAPANESE_TEXT_OVERRIDES.items():
            self.assertEqual(mapping["rows"][ordinal - 1]["text"], text)
        self.assertEqual(mapping["rows"][18]["trigger_id"], "vws_critical_engine_vibration")
        self.assertFalse(any("（" in row["text"] or "(" in row["text"] or "/" in row["text"] for row in mapping["rows"]))
        self.assertEqual(file_hash(path), before)

    def test_standard_chinese_roundtrip_preserves_latest_text_and_metadata(self):
        update_air_text(self.project, "trigger_2", " 用户选定（正文）/不是候选清洗 ")
        store = load_air_store(self.project)
        row = store["languages"]["zh"]["items"]["trigger_2"]
        row.update(pronunciation="读音备注", notes="审核说明，不生成", filename="自定义 映射.wav")
        save_air_store(self.project, store)
        result = self.saved()
        mapping = read_air_mapping(result["path"])
        self.assertEqual(mapping["format"], LYRICS_FORMAT)
        self.assertEqual(mapping["source"]["origin_project_id"], "project1")
        row = mapping["rows"][0]
        self.assertEqual(row["text"], " 用户选定（正文）/不是候选清洗 ")
        self.assertEqual(row["pronunciation"], "读音备注")
        self.assertEqual(row["notes"], "审核说明，不生成")
        self.assertEqual(row["filename"], "自定义 映射.wav")
        _, cells = _xlsx_cells(result["path"], "台词")
        self.assertEqual(tuple(cells[chr(65 + i) + "1"]["value"] for i in range(7)), LYRICS_COLUMNS)

    def test_japanese_standard_keeps_edited_body_and_detects_own_language(self):
        self.japanese()
        update_air_text(self.project, "trigger_2", "編集本文（そのまま）", language="jp")
        result = write_air_lyrics(self.project, "jp")
        mapping = read_air_mapping(result["path"])  # default requested zh must not reinterpret it
        self.assertEqual(mapping["language"], "jp")
        self.assertEqual(mapping["rows"][0]["text"], "編集本文（そのまま）")
        with self.assertRaisesRegex(ValueError, "明确切换"):
            import_air_mapping(self.project, mapping)

    def test_empty_text_is_preserved_pending_and_cannot_generate(self):
        update_air_text(self.project, "trigger_2", "")
        result = self.saved()
        self.assertEqual(result["stats"], {"total": 65, "ready": 64, "pending": 1})
        mapping = read_air_mapping(result["path"])
        self.assertEqual(mapping["rows"][0]["text"], "")
        self.assertFalse(mapping["structural_errors"])
        self.assertEqual(freeze_air_items(load_air_store(self.project), ["trigger_2"]), [])

    def test_row_order_is_not_identity_and_new_project_requires_explicit_import(self):
        store = load_air_store(self.project)
        store["languages"]["zh"]["order"].reverse()
        save_air_store(self.project, store)
        result = self.saved()
        other = self.root / "新项目"
        other.mkdir()
        write_json(other / "training_workspace.json", {"project_id": "project2"})
        self.assertEqual(load_air_store(other)["languages"]["zh"]["items"], {})
        new, changes = import_air_mapping(other, read_air_mapping(result["path"]))
        self.assertEqual(new["languages"]["zh"]["order"], store["languages"]["zh"]["order"])
        self.assertEqual(len(changes["added"]), 65)

    def test_same_original_sha_keeps_two_language_sources_and_edits(self):
        self.japanese()
        update_air_text(self.project, "trigger_2", "中文修改")
        update_air_text(self.project, "trigger_2", "日本語編集", language="jp")
        store = load_air_store(self.project)
        self.assertEqual(len(store["sources"]), 2)
        self.assertEqual(store["languages"]["zh"]["items"]["trigger_2"]["text"], "中文修改")
        self.assertEqual(store["languages"]["jp"]["items"]["trigger_2"]["text"], "日本語編集")
        self.assertEqual(freeze_air_items(store, ["trigger_2"], language="jp")[0]["language"], "jp")

    def test_reimport_retains_user_audio_and_candidate_source(self):
        result = self.saved()
        update_air_text(self.project, "trigger_2", "我后改的文本")
        store = load_air_store(self.project)
        store["languages"]["zh"]["items"]["trigger_2"]["current_audio"] = {"audio_id": "kept"}
        save_air_store(self.project, store)
        store, changes = import_air_mapping(self.project, read_air_mapping(result["path"]))
        row = store["languages"]["zh"]["items"]["trigger_2"]
        self.assertEqual(row["text"], "我后改的文本")
        self.assertEqual(row["current_audio"], {"audio_id": "kept"})
        self.assertEqual(row["candidate_source"]["text"], "十二点方向")
        self.assertEqual(changes["conflicts"][0]["trigger_id"], "trigger_2")

    def test_structural_errors_reject_whole_import_and_report_multiple_rows(self):
        result = self.saved()
        alter_cell(result["path"], 1, "A3", "TRIGGER_2")
        alter_cell(result["path"], 1, "B4", "BAD/NAME.wav")
        alter_cell(result["path"], 1, "C5", "en")
        mapping = read_air_mapping(result["path"])
        rows = {issue["row"] for issue in mapping["structural_errors"]}
        self.assertEqual(rows, {3, 4, 5})
        before = file_hash(self.project / "air_voicepack.json")
        with self.assertRaisesRegex(ValueError, "项目未修改"):
            import_air_mapping(self.project, mapping)
        self.assertEqual(file_hash(self.project / "air_voicepack.json"), before)

    def test_formula_and_xml_invalid_character_are_rejected(self):
        result = self.saved()
        alter_cell(result["path"], 1, "D2", formula='"伪造正文"')
        mapping = read_air_mapping(result["path"])
        self.assertTrue(any("公式" in issue["message"] for issue in mapping["structural_errors"]))
        with self.assertRaisesRegex(ValueError, "结构错误"):
            import_air_mapping(self.project, mapping)
        for value in ("bad\x00", "bad\x01", "bad\ufffd"):
            with self.assertRaisesRegex(ValueError, "无效"):
                update_air_text(self.project, "trigger_2", value)

    def test_wrong_headers_and_format_version_are_explicit(self):
        result = self.saved()
        alter_cell(result["path"], 1, "D1", "错误文本列")
        with self.assertRaisesRegex(ValueError, "列名"):
            read_air_mapping(result["path"])
        other = write_air_lyrics(self.project, destination=self.root / "另存表.xlsx")
        alter_cell(other["path"], 2, "B2", "9")
        with self.assertRaisesRegex(ValueError, "版本"):
            read_air_mapping(other["path"])

    def test_missing_row_rejects_entire_import(self):
        mapping = copy.deepcopy(self.zh)
        mapping["rows"].pop()
        before = file_hash(self.project / "air_voicepack.json")
        with self.assertRaisesRegex(ValueError, "65"):
            import_air_mapping(self.project, mapping)
        self.assertEqual(file_hash(self.project / "air_voicepack.json"), before)

    def test_existing_mapping_and_other_language_reject_changed_trigger_set(self):
        for language, original in (("zh", self.zh), ("jp", self.jp)):
            mapping = copy.deepcopy(original)
            mapping["rows"][0]["trigger_id"] = "changed_stable_key"
            before = file_hash(self.project / "air_voicepack.json")
            with self.assertRaisesRegex(ValueError, "触发键集合不匹配"):
                import_air_mapping(self.project, mapping, language=language)
            self.assertEqual(file_hash(self.project / "air_voicepack.json"), before)

    def test_save_remembers_path_per_language_and_reopen(self):
        self.japanese()
        zh = self.saved()
        jp = write_air_lyrics(self.project, "jp", self.root / "外部 中文 空格" / "日语 台词.xlsx")
        self.assertNotEqual(zh["path"], jp["path"])
        self.assertEqual(get_air_lyrics_path(self.project, "zh"), Path(zh["path"]))
        self.assertEqual(get_air_lyrics_path(self.project, "jp"), Path(jp["path"]))
        store = load_air_store(self.project)
        self.assertFalse(Path(store["lyrics_files"]["zh"]["path"]).is_absolute())
        self.assertTrue(Path(store["lyrics_files"]["jp"]["path"]).is_absolute())

    def test_existing_target_requires_confirmation_sha_and_retains_backup(self):
        result = self.saved()
        path, original = Path(result["path"]), Path(result["path"]).read_bytes()
        with self.assertRaises(FileExistsError):
            write_air_lyrics(self.project)
        with self.assertRaisesRegex(ValueError, "已改变"):
            write_air_lyrics(self.project, replace=True, expected_target_sha="0" * 64)
        update_air_text(self.project, "trigger_2", "新正文")
        updated = write_air_lyrics(self.project, replace=True, expected_target_sha=result["sha256"])
        self.assertEqual(Path(updated["backup_path"]).read_bytes(), original)
        self.assertEqual(read_air_mapping(path)["rows"][0]["text"], "新正文")

    def test_original_and_foreign_imported_sources_cannot_be_overwritten(self):
        before = self.original.read_bytes()
        with self.assertRaisesRegex(ValueError, "原始"):
            write_air_lyrics(self.project, destination=self.original, replace=True, expected_target_sha=file_hash(self.original))
        self.assertEqual(self.original.read_bytes(), before)
        result = self.saved()
        other = self.root / "其他项目"
        other.mkdir()
        write_json(other / "training_workspace.json", {"project_id": "project2"})
        import_air_mapping(other, read_air_mapping(result["path"]))
        with self.assertRaisesRegex(ValueError, "原始"):
            write_air_lyrics(other, destination=result["path"], replace=True, expected_target_sha=result["sha256"])

    def test_self_saved_reimport_can_be_explicitly_replaced(self):
        result = self.saved()
        import_air_mapping(self.project, read_air_mapping(result["path"]))
        updated = write_air_lyrics(self.project, replace=True, expected_target_sha=result["sha256"])
        self.assertTrue(Path(updated["backup_path"]).is_file())

    def test_failed_write_preserves_target_record_and_input(self):
        result = self.saved()
        update_air_text(self.project, "trigger_2", "未丢失输入")
        before = Path(result["path"]).read_bytes()
        record = copy.deepcopy(load_air_store(self.project)["lyrics_files"])
        with patch("voicepack_backend.air_voicepack._write_lyrics_workbook", side_effect=PermissionError("不可写")):
            with self.assertRaisesRegex(PermissionError, "不可写"):
                write_air_lyrics(self.project, replace=True, expected_target_sha=result["sha256"])
        self.assertEqual(Path(result["path"]).read_bytes(), before)
        self.assertEqual(load_air_store(self.project)["lyrics_files"], record)
        self.assertEqual(load_air_store(self.project)["languages"]["zh"]["items"]["trigger_2"]["text"], "未丢失输入")

    def test_failed_index_commit_rolls_back_new_and_existing_target(self):
        result = self.saved()
        before = Path(result["path"]).read_bytes()
        update_air_text(self.project, "trigger_2", "新草稿")
        with patch("voicepack_backend.air_voicepack.save_air_store", side_effect=PermissionError("索引保存失败")):
            with self.assertRaisesRegex(PermissionError, "索引"):
                write_air_lyrics(self.project, replace=True, expected_target_sha=result["sha256"])
            new = self.root / "不能提交.xlsx"
            with self.assertRaises(PermissionError):
                write_air_lyrics(self.project, destination=new)
            self.assertFalse(new.exists())
        self.assertEqual(Path(result["path"]).read_bytes(), before)

    def test_managed_resource_directory_is_protected(self):
        for path in (self.project / "speakers/speaker1/台词.xlsx", self.project / "audio_processing/台词.xlsx"):
            with self.assertRaisesRegex(ValueError, "不能覆盖"):
                write_air_lyrics(self.project, destination=path)
            self.assertFalse(path.exists())

    def test_new_target_publication_does_not_overwrite_racing_file(self):
        target = self.root / "竞争 台词.xlsx"
        original_link = __import__("os").link
        def racing_link(source, destination):
            Path(destination).write_bytes(b"another writer")
            return original_link(source, destination)
        with patch("voicepack_backend.air_voicepack.os.link", side_effect=racing_link):
            with self.assertRaises(FileExistsError):
                write_air_lyrics(self.project, destination=target)
        self.assertEqual(target.read_bytes(), b"another writer")

    @unittest.skipUnless(os.name == "nt", "requires Windows exclusive rename semantics")
    def test_no_hardlink_windows_volume_uses_exclusive_rename(self):
        for code in (1, 50, 87):
            error = OSError("volume does not support hard links")
            error.winerror = code
            target = self.root / ("无硬链接 保存 %s.xlsx" % code)
            with patch("voicepack_backend.air_voicepack.os.link", side_effect=error):
                saved = write_air_lyrics(self.project, destination=target)
            self.assertEqual(read_air_mapping(target)["stats"], {"total": 65, "ready": 65, "pending": 0})
            self.assertEqual(file_hash(target), saved["sha256"])

    @unittest.skipUnless(os.name == "nt", "requires Windows exclusive rename semantics")
    def test_windows_rename_fallback_does_not_replace_raced_in_file(self):
        target = self.root / "不支持硬链接 竞争.xlsx"
        def unsupported_link(source, destination):
            Path(destination).write_bytes(b"another writer")
            error = OSError("hard link is unsupported")
            error.winerror = 50
            raise error
        with patch("voicepack_backend.air_voicepack.os.link", side_effect=unsupported_link):
            with self.assertRaises(FileExistsError):
                write_air_lyrics(self.project, destination=target)
        self.assertEqual(target.read_bytes(), b"another writer")
        self.assertNotIn("lyrics_files", load_air_store(self.project))

    def test_non_support_failure_is_not_silently_renamed(self):
        target = self.root / "拒绝访问.xlsx"
        error = PermissionError("access denied")
        error.winerror = 5
        with patch("voicepack_backend.air_voicepack.os.link", side_effect=error), \
                patch("voicepack_backend.air_voicepack.os.rename") as rename:
            with self.assertRaises(PermissionError):
                write_air_lyrics(self.project, destination=target)
            rename.assert_not_called()
        self.assertFalse(target.exists())

    def test_unsupported_language_and_invalid_original_id_do_not_mutate_project(self):
        with self.assertRaisesRegex(ValueError, "zh、jp、en 或 ru"):
            update_air_text(self.project, "trigger_2", "unsupported", language="fr")
        workbook(self.original, {"A5": "BAD/NAME"})
        mapping = read_air_mapping(self.original)
        before = file_hash(self.project / "air_voicepack.json")
        with self.assertRaisesRegex(ValueError, "结构错误"):
            import_air_mapping(self.project, mapping)
        self.assertEqual(file_hash(self.project / "air_voicepack.json"), before)


if __name__ == "__main__":
    unittest.main()
