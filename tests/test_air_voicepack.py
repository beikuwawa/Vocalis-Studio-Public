"""Mapping, draft and ownership tests; WAV fixtures are not synthesis evidence."""
import copy
import tempfile
import unittest
import wave
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from voicepack_backend.air_voicepack import (
    TEXT_OVERRIDES, apply_air_task_result, apply_air_edit, freeze_air_items, import_air_mapping,
    load_air_store, mapping_manifest, read_air_mapping, update_air_text, validate_filename,
)
from voicepack_backend.storage import file_hash, write_json
from voicepack_backend.audio_edits import new_edit_state, keep_selection, write_edit_wave


def workbook(path, replacements=None):
    cells = {"A1": "文件名", "E1": "中"}
    for number in range(2, 64):
        cells["A" + str(number)] = "trigger_%s" % number
        cells["E" + str(number)] = "原文%s" % number
    cells.update(E65="radar_lock", E66="missile_launch", A67="vws_low_consumables",
                 E67="vws_low_consumables（中）高度过低", E68="不应纳入", E69="不应纳入")
    cells.update(replacements or {})
    xml = '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
    for key, value in cells.items():
        xml += '<row r="%s"><c r="%s" t="inlineStr"><is><t>%s</t></is></c></row>' % (
            "".join(c for c in key if c.isdigit()), key, escape(value))
    xml += "</sheetData></worksheet>"
    with zipfile.ZipFile(path, "w") as book:
        book.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
            '<sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>')
        book.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
        book.writestr("xl/worksheets/sheet1.xml", xml)


class AirDraftTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="air 测试 空格 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "空战 项目"
        self.project.mkdir()
        write_json(self.project / "training_workspace.json", {"project_id": "project1"})
        self.xlsx = self.root / "台词.xlsx"
        workbook(self.xlsx)
        self.mapping = read_air_mapping(self.xlsx)

    def test_a_dtd_or_entity_declaration_in_the_workbook_is_refused(self):
        # Excel 生成的 XML 部件从不携带 DTD；<!DOCTYPE/<!ENTITY 只会来自构造的工作簿，
        # 实体扩展（billion laughs）能在 10–20 MB 的小文件里放大出 GB 级内存/CPU。
        crafted = self.root / "台词-实体.xlsx"
        with zipfile.ZipFile(crafted, "w") as book:
            book.writestr("xl/workbook.xml",
                '<?xml version="1.0"?><!DOCTYPE workbook [<!ENTITY laugh "ha">]>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                '<sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>')
            book.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
            book.writestr("xl/worksheets/sheet1.xml",
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData></sheetData></worksheet>')
        with self.assertRaisesRegex(ValueError, "DTD"):
            read_air_mapping(crafted)

    def prepare(self):
        return import_air_mapping(self.project, self.mapping)[0]

    def result(self, store, task="task1"):
        snapshot = freeze_air_items(store, ["trigger_2"])
        audio = self.project / "speakers/speaker1/tasks" / task / "audio.wav"
        audio.parent.mkdir(parents=True)
        with wave.open(str(audio), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(48000)
            wav.writeframes(b"\x10\x00" * 100)
        request = {"project_path": str(self.project), "project_id": "project1", "speaker_id": "speaker1",
                   "task_id": task, "gsv_version": "v5turbo", "parameters": {"air_voicepack": {"items": snapshot}}}
        result = {key: request[key] for key in ("project_id", "speaker_id", "task_id", "gsv_version")}
        result["items"] = [{"item_id": "trigger_2", "status": "succeeded", "audio_path": str(audio), "sha256": file_hash(audio)}]
        return request, result

    def test_exact_65_rows_and_19_user_overrides(self):
        self.assertEqual(self.mapping["stats"], {"total": 65, "ready": 65, "pending": 0})
        rows = {row["row"]: row for row in self.mapping["rows"]}
        self.assertEqual(len(TEXT_OVERRIDES), 19)
        for row, text in TEXT_OVERRIDES.items():
            self.assertEqual(rows[row]["text"], text)
        self.assertEqual(rows[16]["text"], "检查机翼")
        self.assertEqual(rows[49]["text"], "低")
        self.assertEqual(rows[65]["identifier_cell"], "E65")
        self.assertEqual(rows[65]["raw_chinese"], "radar_lock")
        self.assertEqual(rows[66]["filename"], "missile_launch.wav")
        self.assertEqual(rows[67]["filename"], "vws_low_consumables.wav")
        self.assertNotIn(64, rows)
        self.assertNotIn(68, rows)

    def test_excel_never_changed_and_missing_sheet_explicit(self):
        before = file_hash(self.xlsx)
        self.prepare()
        self.assertEqual(before, file_hash(self.xlsx))
        with self.assertRaisesRegex(ValueError, "实际工作表"):
            read_air_mapping(self.xlsx, "不存在")

    def test_unconfirmed_or_invalid_sources_reported(self):
        workbook(self.xlsx, {"A5": "BAD/NAME", "A6": "TRIGGER_2", "E7": "甲/乙", "E8": ""})
        mapping = read_air_mapping(self.xlsx)
        bad_rows = {issue["row"] for issue in mapping["issues"]}
        self.assertEqual(bad_rows, {5, 6, 7, 8})
        self.assertEqual(mapping["stats"]["total"], 65)
        self.assertEqual(mapping["stats"]["pending"], 4)

    def test_supplement_id_mismatch_is_not_guessed(self):
        workbook(self.xlsx, {"E65": "新中文不是文件名"})
        mapping = read_air_mapping(self.xlsx)
        self.assertTrue(any("用户确认" in issue["message"] for issue in mapping["issues"]))

    def test_reimport_keeps_edit_and_audio(self):
        store = self.prepare()
        request, result = self.result(store)
        apply_air_task_result(self.project, request, result)
        update_air_text(self.project, "trigger_2", "用户修改")
        store, changes = import_air_mapping(self.project, self.mapping)
        row = store["languages"]["zh"]["items"]["trigger_2"]
        self.assertEqual(row["text"], "用户修改")
        self.assertIsNotNone(row["current_audio"])
        self.assertEqual(row["status"], "stale")
        self.assertEqual(changes["conflicts"][0]["trigger_id"], "trigger_2")
        self.assertEqual(len(store["sources"]), 1)

    def test_reopen_keeps_identity_language_isolation_and_edit(self):
        self.prepare()
        update_air_text(self.project, "trigger_3", "新台词")
        store = load_air_store(self.project)
        self.assertEqual(store["project_id"], "project1")
        self.assertEqual(store["languages"]["en"]["items"], {})
        self.assertEqual(store["languages"]["zh"]["items"]["trigger_3"]["text_revision"], 2)
        self.assertEqual(freeze_air_items(store, language="en"), [])

    def test_frozen_request_does_not_follow_later_edit(self):
        store = self.prepare()
        request, result = self.result(store)
        update_air_text(self.project, "trigger_2", "新的文本")
        store = apply_air_task_result(self.project, request, result)
        row = store["languages"]["zh"]["items"]["trigger_2"]
        self.assertIsNone(row["current_audio"])
        self.assertEqual(row["history"][0]["text"], "十二点方向")
        self.assertEqual(store["apply_summary"]["conflicts"], ["trigger_2"])

    def test_failed_regeneration_never_discards_previous(self):
        store = self.prepare()
        request, result = self.result(store)
        store = apply_air_task_result(self.project, request, result)
        before = copy.deepcopy(store["languages"]["zh"]["items"]["trigger_2"]["current_audio"])
        failed_request = dict(request, task_id="failed2")
        failed_result = dict(result, task_id="failed2", items=[{"item_id": "trigger_2", "status": "failed", "error": "失败"}])
        store = apply_air_task_result(self.project, failed_request, failed_result)
        self.assertEqual(store["languages"]["zh"]["items"]["trigger_2"]["current_audio"], before)
        self.assertEqual(freeze_air_items(store, ["trigger_2"]), [])
        self.assertEqual(len(freeze_air_items(store, ["trigger_2"], overwrite=True)), 1)

    def test_edit_gets_distinct_identity_and_blocks_running_regeneration_overwrite(self):
        store = self.prepare()
        request, result = self.result(store)
        store = apply_air_task_result(self.project, request, result)
        original = copy.deepcopy(store["languages"]["zh"]["items"]["trigger_2"]["current_audio"])
        frozen = freeze_air_items(store, ["trigger_2"], overwrite=True)
        second_request, second_result = self.result(store, "task2")
        second_request["parameters"]["air_voicepack"]["items"] = frozen
        state = keep_selection(new_edit_state(original["path"]), 10, 90)
        owner = dict(request, item_id="trigger_2")
        edited = write_edit_wave(original["path"], state,
            self.project / "speakers/speaker1/audio/generated/edit1/edited.wav", owner)
        store = apply_air_edit(self.project, "trigger_2", edited, state, expected_audio_id=original["audio_id"])
        changed = store["languages"]["zh"]["items"]["trigger_2"]["current_audio"]
        self.assertNotEqual(changed["audio_id"], original["audio_id"])
        self.assertEqual(changed["previous_audio_id"], original["audio_id"])
        self.assertEqual(store["languages"]["zh"]["items"]["trigger_2"]["history"][0], original)
        store = apply_air_task_result(self.project, second_request, second_result)
        self.assertEqual(store["languages"]["zh"]["items"]["trigger_2"]["current_audio"], changed)
        self.assertEqual(store["apply_summary"]["conflicts"], ["trigger_2"])
        with self.assertRaisesRegex(ValueError, "已改变"):
            apply_air_edit(self.project, "trigger_2", edited, state, expected_audio_id=original["audio_id"])

    def test_same_result_is_idempotent_and_cross_speaker_is_checked(self):
        store = self.prepare()
        request, result = self.result(store)
        apply_air_task_result(self.project, request, result)
        store = apply_air_task_result(self.project, request, result)
        self.assertEqual(len(store["languages"]["zh"]["items"]["trigger_2"]["history"]), 1)
        result["speaker_id"] = "wrong"
        with self.assertRaisesRegex(ValueError, "归属"):
            apply_air_task_result(self.project, request, result)

    def test_historical_failure_replay_does_not_pollute_later_success(self):
        store = self.prepare()
        request, result = self.result(store)
        failure = dict(result, items=[{"item_id": "trigger_2", "status": "failed", "error": "较早失败"}])
        apply_air_task_result(self.project, request, failure)
        later_request, later_result = self.result(load_air_store(self.project), "later2")
        store = apply_air_task_result(self.project, later_request, later_result)
        self.assertEqual(store["languages"]["zh"]["items"]["trigger_2"]["last_error"], "")
        store = apply_air_task_result(self.project, request, failure)
        row = store["languages"]["zh"]["items"]["trigger_2"]
        self.assertEqual(row["last_error"], "")
        self.assertEqual(row["status"], "completed")
        self.assertEqual(row["current_audio"]["task_id"], "later2")
        self.assertEqual(row["task_diagnostics"]["task1"]["error"], "较早失败")

    def test_hash_change_and_unknown_item_block_publish(self):
        store = self.prepare()
        request, result = self.result(store)
        Path(result["items"][0]["audio_path"]).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "校验"):
            apply_air_task_result(self.project, request, result)
        result["items"][0]["item_id"] = "unknown"
        with self.assertRaisesRegex(ValueError, "未知"):
            apply_air_task_result(self.project, request, result)

    def test_mapping_manifest_contains_original_and_selection(self):
        store = self.prepare()
        manifest = mapping_manifest(store)
        row = next(item for item in manifest["rows"] if item["row"] == 54)
        self.assertEqual(row["raw_chinese"], "原文54")
        self.assertEqual(row["text"], "最大过载")
        self.assertEqual(manifest["stats"]["ready"], 65)

    def test_windows_filename_rules(self):
        for name in ("CON.wav", "aux.wav", "a/b.wav", "a.wav.", "a?.wav", "a.mp3", ""):
            with self.assertRaises(ValueError):
                validate_filename(name)
        self.assertEqual(validate_filename("vws_low_consumables.wav"), "vws_low_consumables.wav")

    def test_real_workbook_current_mapping(self):
        path = Path("D:/牢贝 空战 ver1.4.xlsx")
        if not path.is_file():
            self.skipTest("local reference spreadsheet unavailable")
        mapping = read_air_mapping(path)
        self.assertEqual(mapping["stats"], {"total": 65, "ready": 65, "pending": 0})
        self.assertEqual(mapping["source"]["sheet"], "Sheet1")
        self.assertEqual(mapping["rows"][0]["trigger_id"], "vws_ahead")


if __name__ == "__main__":
    unittest.main()
