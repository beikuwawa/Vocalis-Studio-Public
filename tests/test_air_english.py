"""Reviewed English templates, isolated projects and explicit table adoption."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import air_voicepack as air
from voicepack_backend.storage import file_hash, object_hash, read_json, write_json


class AirEnglishTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="英语 中文 空格 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "旧中文日语 项目"
        self.project.mkdir()
        write_json(self.project / "training_workspace.json", {"project_id": "project1"})
        self.template = read_json(Path(air.__file__).parent / "data/air_lyrics_en_v1.json")
        jp = air.ensure_air_language(self.project, "jp", expected_project_id="project1")
        rows = [dict(row, language="zh", text="测试正文", ready=True, issues=[])
                for row in self.template["entries"]]
        self.before, _ = air.import_air_mapping(self.project, {"language": "zh", "rows": rows,
            "source": {"sha256": "test", "language": "zh"}}, "zh")
        self.path = self.project / air.STORE_NAME

    def initialize(self, **kw):
        return air.ensure_air_language(self.project, "en", expected_project_id="project1", **kw)

    def test_old_and_new_project_have_exact_reviewed_rows(self):
        self.assertEqual(air.air_language_status(self.before, "en")["state"], "uninitialized")
        result = self.initialize()
        for language in ("zh", "jp"):
            self.assertEqual(result["languages"][language], self.before["languages"][language])
        part = result["languages"]["en"]
        self.assertEqual([{f: part["items"][key][f] for f in ("trigger_id", "filename", "text")}
                          for key in part["order"]], self.template["entries"])
        self.assertEqual(part["initialization"]["template_id"], "VocalisStudio.AirLyrics.EN")
        new = air.ensure_air_language(self.root / "新 English", "en", expected_project_id="new1")
        self.assertEqual(new["languages"]["en"]["order"], part["order"])

    def test_real_source_all_65_matches_bundle_and_user_choices(self):
        source = Path("D:/牢贝 空战 ver1.4.xlsx")
        if not source.exists():
            self.skipTest("Original workbook unavailable; portable template tests still run")
        before = file_hash(source)
        mapping = air.read_air_mapping(source, language="en")
        self.assertEqual(mapping["stats"], {"total": 65, "ready": 65, "pending": 0})
        actual = [{f: row[f] for f in ("trigger_id", "filename", "text")} for row in mapping["rows"]]
        self.assertEqual(actual, self.template["entries"])
        for number, text in ((4,"target"),(18,"bank angle"),(48,"low"),(12,"chaff  flare low.")):
            self.assertEqual(actual[number-1]["text"], text)
        self.assertEqual(len({r["trigger_id"] for r in actual}), 65)
        self.assertEqual(file_hash(source), before)

    def test_idempotent_reopen_and_cleared_text_without_marker(self):
        store = self.initialize()
        air.update_air_text(self.project, "vws_ahead", "edited English", "en")
        store = air.update_air_text(self.project, "vws_low", "", "en")
        store["languages"]["en"].pop("initialization")
        store["sources"] = [s for s in store["sources"] if s.get("language") != "en"]
        store["languages"]["en"]["items"]["vws_low"].update(current_audio={"id":"kept"},history=[{"edit":"kept"}])
        store = air.save_air_store(self.project, store)
        before = self.path.read_bytes()
        for _ in range(3):
            self.assertEqual(self.initialize(template_path=self.root / "missing.json"), store)
            self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(air.air_language_status(store,"en")["pending"], 1)
        self.assertEqual(air.freeze_air_items(store,["vws_low"],"en"), [])

    def test_partial_or_explicitly_cleared_partitions_not_reset(self):
        good = self.initialize()
        for mutation in (lambda p:p["items"].pop("vws_low"),
                         lambda p:p.update(order=[],items={}),
                         lambda p:p["order"].append(p["order"][0])):
            store = copy.deepcopy(good); mutation(store["languages"]["en"])
            air.save_air_store(self.project, store); before = self.path.read_bytes()
            with self.assertRaises(ValueError): self.initialize()
            self.assertEqual(self.path.read_bytes(), before)

    def test_missing_invalid_tampered_template_then_explicit_retry(self):
        before = self.path.read_bytes()
        bad = self.root / "bad.json"
        for change in (lambda t:t.update(language="jp"), lambda t:t.update(template_version=99),
                       lambda t:t["entries"].pop(), lambda t:t["entries"][0].update(text="unreviewed")):
            value = copy.deepcopy(self.template); change(value); write_json(bad,value)
            with self.assertRaises(ValueError): self.initialize(template_path=bad)
            self.assertEqual(self.path.read_bytes(),before)
        with self.assertRaisesRegex(ValueError,"英语.*缺少"):
            self.initialize(template_path=self.root/"missing.json")
        with patch("voicepack_backend.storage.os.replace",side_effect=PermissionError("simulated write failure")):
            with self.assertRaises(PermissionError): self.initialize()
        self.assertEqual(self.path.read_bytes(),before)
        self.assertEqual(len(self.initialize()["languages"]["en"]["items"]),65)

    def test_concurrent_edit_and_import_win_over_late_initializer(self):
        loader = air._load_bundled_air_template
        def interleave(path=None,language="jp"):
            air.update_air_text(self.project,"vws_ahead","new Chinese","zh")
            rows = [dict(r,language="en",text="user imported",ready=True,issues=[]) for r in self.template["entries"]]
            air.import_air_mapping(self.project,{"language":"en","rows":rows,"source":{"sha256":"user"}},"en")
            return loader(path,language)
        with patch.object(air,"_load_bundled_air_template",side_effect=interleave):
            result=self.initialize()
        self.assertEqual(result["languages"]["zh"]["items"]["vws_ahead"]["text"],"new Chinese")
        self.assertEqual(result["languages"]["en"]["items"]["vws_ahead"]["text"],"user imported")
        self.assertNotIn("initialization",result["languages"]["en"])

    def saved_mapping(self):
        self.initialize()
        air.update_air_text(self.project,"vws_ahead","saved English","en")
        air.update_air_text(self.project,"vws_low","","en")
        store=air.load_air_store(self.project);store["languages"]["en"]["order"].reverse()
        air.save_air_store(self.project,store)
        output=air.write_air_lyrics(self.project,"en")
        mapping=air.read_air_mapping(output["path"],language="en")
        self.assertEqual(mapping["rows"][0]["trigger_id"],"vws_low_consumables")
        self.assertEqual(mapping["stats"],{"total":65,"ready":64,"pending":1})
        return mapping

    def test_saved_table_explicit_adoption_preserves_audio_and_other_languages(self):
        mapping=self.saved_mapping()
        fresh=self.root/"new project";air.ensure_air_language(fresh,"en",expected_project_id="new1")
        before,_=air.import_air_mapping(fresh,mapping,"en")
        item=before["languages"]["en"]["items"]["vws_ahead"]
        item.update(current_audio={"id":"private"},history=[{"trim":123}])
        before=air.save_air_store(fresh,before)
        adopted=air.adopt_air_mapping(fresh,mapping,"en",expected_project_id="new1",
            expected_language_sha=object_hash(before["languages"]["en"]))
        row=adopted["languages"]["en"]["items"]["vws_ahead"]
        self.assertEqual((row["text"],row["status"]),("saved English","stale"))
        self.assertEqual(row["current_audio"],item["current_audio"]); self.assertEqual(row["history"],item["history"])
        self.assertEqual(adopted["languages"]["en"]["items"]["vws_low"]["text"],"")
        self.assertEqual(adopted["languages"]["zh"],before["languages"]["zh"])

    def test_confirmation_revision_guard_and_failed_write_keep_data(self):
        mapping=self.saved_mapping();store=air.load_air_store(self.project)
        kwargs=dict(expected_project_id="project1",expected_language_sha=object_hash(store["languages"]["en"]))
        with patch("voicepack_backend.storage.os.replace",side_effect=PermissionError("simulated")):
            with self.assertRaises(PermissionError): air.adopt_air_mapping(self.project,mapping,"en",**kwargs)
        self.assertEqual(air.load_air_store(self.project),store)
        air.update_air_text(self.project,"vws_ahead","newer edit","en")
        before=self.path.read_bytes()
        with self.assertRaisesRegex(ValueError,"确认期间"):
            air.adopt_air_mapping(self.project,mapping,"en",**kwargs)
        self.assertEqual(self.path.read_bytes(),before)

    def test_adoption_keeps_unresolved_source_candidate_blocked(self):
        self.initialize()
        mapping = {"language": "en", "rows": [dict(row, language="en", ready=True, issues=[])
                   for row in self.template["entries"]]}
        mapping["rows"][3].update(ready=False, issues=["原表已选英语候选缺失，请核对该触发正文"])
        current = air.load_air_store(self.project)
        result = air.adopt_air_mapping(self.project, mapping, "en", expected_project_id="project1",
            expected_language_sha=object_hash(current["languages"]["en"]))
        self.assertFalse(result["languages"]["en"]["items"]["vws_attack_air"]["ready"])
        self.assertEqual(air.freeze_air_items(result, ["vws_attack_air"], "en"), [])

    def test_en_target_and_reference_are_independent(self):
        from voicepack_backend.inference import inference_inputs
        result=inference_inputs({"text":"target","text_lang":air.GSV_TARGET_LANGUAGES["en"],
            "prompt_text":"可靠参考正文","prompt_lang":"all_zh"},"reference.wav","v5turbo")
        self.assertEqual((result["text_lang"],result["prompt_lang"]),("en","all_zh"))


if __name__ == "__main__":
    unittest.main()
