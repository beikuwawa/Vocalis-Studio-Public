"""Card persistence and frozen provenance; no real GSV tasks are launched."""

import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_reference_audio import pcm_wav
from voicepack_backend.inference import inference_checkpoint, reference_card_snapshot
from voicepack_backend.reference_cards import ReferenceCardConflict, ReferenceCardError, ReferenceCardStore
from voicepack_backend.storage import file_hash, read_json, write_json


class ReferenceCardTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="cards 中文 空格 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "我的 项目"
        write_json(self.project / "project.json", {"category": "air", "speakers": [{"id": "speaker1"}, {"id": "speaker2"}]})
        write_json(self.project / "training_workspace.json", {"project_id": "project1"})
        self.store = ReferenceCardStore(self.project, "project1", "speaker1")
        self.source = pcm_wav(self.root / "外部 目录/reference.wav")
        self.source_hash = file_hash(self.source)

    def save(self, **extra):
        args = dict(name="平静", prompt_text="这是用户准确提供的参考文本。", prompt_lang="all_zh",
                    source_audio=self.source, expected_revision=self.store.load()["revision"])
        args.update(extra)
        return self.store.save_card(**args)

    def test_old_project_without_file_loads_empty_no_mutation(self):
        self.assertEqual(self.store.load()["cards"], [])
        self.assertEqual(self.store.load()["revision"], 0)
        self.assertFalse(self.store.root.exists())

    def test_copies_relative_audio_and_reopens_after_source_moved(self):
        doc = self.save()
        card = doc["cards"][0]
        managed = self.store.resolve_audio(card)
        self.assertEqual(doc["saved_card_id"], card["id"])
        self.assertFalse(Path(card["audio_path"]).is_absolute())
        self.assertIn("/reference_cards/assets/" + card["id"] + "/", card["audio_path"])
        self.assertEqual(file_hash(managed), self.source_hash)
        self.source.rename(self.source.with_name("已移动.wav"))
        reopened = ReferenceCardStore(self.project, "project1", "speaker1")
        self.assertEqual(reopened.resolve_audio(reopened.get(card["id"])), managed)

    def test_edit_label_text_reuses_managed_audio_stable_id(self):
        card = self.save()["cards"][0]
        original = self.store.resolve_audio(card)
        changed = self.save(card_id=card["id"], name="紧迫", prompt_text="不同的准确参考文本。",
                            source_audio=original, expected_card_revision=1)["cards"][0]
        self.assertEqual(changed["id"], card["id"])
        self.assertEqual(changed["card_revision"], 2)
        self.assertEqual(changed["audio_path"], card["audio_path"])
        self.assertEqual(card["prompt_text"], "这是用户准确提供的参考文本。")
        self.assertEqual(len(list((self.store.root / "assets").rglob("*.wav"))), 1)

    def test_audio_replacement_immutable_old_resource_preserved(self):
        card = self.save()["cards"][0]
        original = self.store.resolve_audio(card)
        new = pcm_wav(self.root / "第二个目录/reference.wav", seconds=5)
        changed = self.save(card_id=card["id"], source_audio=new)["cards"][0]
        self.assertNotEqual(changed["audio_path"], card["audio_path"])
        self.assertTrue(original.is_file())
        self.assertEqual(file_hash(original), self.source_hash)
        self.assertEqual(changed["duration_seconds"], 5)

    def test_same_source_names_and_labels_do_not_overwrite(self):
        first = self.save()["cards"][0]
        second_source = pcm_wav(self.root / "另一个/reference.wav", seconds=5)
        second_doc = self.save(source_audio=second_source)
        self.assertEqual(len(second_doc["cards"]), 2)
        second = second_doc["cards"][1]
        self.assertNotEqual(first["id"], second["id"])
        self.assertNotEqual(first["audio_path"], second["audio_path"])

    def test_removed_record_keeps_sources_and_old_task_audio(self):
        card = self.save()["cards"][0]
        original = self.store.resolve_audio(card)
        doc = self.store.remove_card(card["id"], expected_revision=1)
        self.assertFalse(doc["cards"])
        self.assertTrue(original.is_file())
        self.assertEqual(file_hash(self.source), self.source_hash)
        with self.assertRaises(ReferenceCardError):
            self.store.get(card["id"])

    def test_project_and_speaker_isolation(self):
        self.save()
        second = ReferenceCardStore(self.project, "project1", "speaker2")
        self.assertEqual(second.load()["cards"], [])
        with self.assertRaisesRegex(ReferenceCardError, "不属于"):
            ReferenceCardStore(self.project, "project1", "other")
        with self.assertRaisesRegex(ReferenceCardError, "项目 ID"):
            ReferenceCardStore(self.project, "other", "speaker1")

    def test_cas_and_removed_edit_never_recreates(self):
        card = self.save()["cards"][0]
        before = self.store.path.read_bytes()
        with self.assertRaises(ReferenceCardConflict):
            self.save(expected_revision=0)
        with self.assertRaises(ReferenceCardConflict):
            self.save(card_id=card["id"], expected_card_revision=3)
        self.assertEqual(self.store.path.read_bytes(), before)
        self.store.remove_card(card["id"], expected_revision=1)
        with self.assertRaises(ReferenceCardConflict):
            self.save(card_id=card["id"])

    def test_bad_audio_and_save_failure_keep_valid_previous(self):
        self.save()
        before = self.store.path.read_bytes()
        resources = set((self.store.root / "assets").rglob("*.wav"))
        bad = self.root / "坏.wav"
        bad.write_bytes(b"not audio")
        with self.assertRaises(ReferenceCardError):
            self.save(source_audio=bad)
        with patch("voicepack_backend.reference_cards.write_json", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(ReferenceCardError, "disk full"):
                self.save(name="新卡片")
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(set((self.store.root / "assets").rglob("*.wav")), resources)
        self.assertFalse(list(self.store.root.rglob("*.part*")))

    def test_active_job_guard_after_copy_rolls_back(self):
        self.save()
        before = self.store.path.read_bytes()
        resources = set((self.store.root / "assets").rglob("*.wav"))
        calls = [0]
        def guard():
            calls[0] += 1
            return calls[0] < 2
        with self.assertRaisesRegex(ReferenceCardError, "生成任务"):
            self.save(write_guard=guard)
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(set((self.store.root / "assets").rglob("*.wav")), resources)
        with self.assertRaises(ReferenceCardError):
            self.store.remove_card(self.store.load()["cards"][0]["id"], expected_revision=1, write_guard=lambda: False)

    def test_cas_checked_again_after_slow_copy_validation(self):
        from voicepack_backend.reference_audio import validate_reference_audio
        self.save()
        other = ReferenceCardStore(self.project, "project1", "speaker1")
        calls = [0]
        def during_validation(*args, **kwargs):
            checked = validate_reference_audio(*args, **kwargs)
            calls[0] += 1
            if calls[0] == 1:
                other.save_card(name="另一窗口", prompt_text="准确参考文本", prompt_lang="all_zh",
                    source_audio=self.source, expected_revision=1)
            return checked
        with patch("voicepack_backend.reference_cards.validate_reference_audio", side_effect=during_validation):
            with self.assertRaises(ReferenceCardConflict):
                self.save(name="写入冲突", expected_revision=1)
        current = self.store.load()
        self.assertEqual(current["revision"], 2)
        self.assertEqual([card["name"] for card in current["cards"]], ["平静", "另一窗口"])
        self.assertEqual(len(list((self.store.root / "assets").rglob("*.wav"))), 2)

    def test_missing_modified_resource_is_visible_but_not_resolvable(self):
        card = self.save()["cards"][0]
        path = self.store.resolve_audio(card)
        path.write_bytes(b"changed")
        self.assertEqual(len(self.store.load()["cards"]), 1)
        with self.assertRaisesRegex(ReferenceCardError, "SHA"):
            self.store.resolve_audio(card)
        path.unlink()
        with self.assertRaisesRegex(ReferenceCardError, "缺失"):
            self.store.resolve_audio(card)

    def test_strict_schema_and_path_traversal_preserves_index(self):
        doc = self.save()
        doc.pop("saved_card_id")
        doc["cards"][0]["audio_path"] = "../escaped.wav"
        write_json(self.store.path, doc)
        before = self.store.path.read_bytes()
        with self.assertRaises(ReferenceCardError):
            self.store.load()
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_invalid_required_fields_do_not_save_or_make_resources(self):
        for changes in ({"name": " "}, {"prompt_text": ""}, {"prompt_lang": "fr"}):
            with self.assertRaises(ReferenceCardError):
                self.save(**changes)
        self.assertFalse(self.store.root.exists())

    def test_provenance_deviation_does_not_mutate_card_and_freezes_text(self):
        card = self.save()["cards"][0]
        source = self.store.resolve_audio(card)
        provenance = self.store.provenance(card, current_reference=source, current_text=card["prompt_text"],
                                           current_language=card["prompt_lang"])
        self.assertFalse(provenance["deviated"])
        manual = self.store.provenance(card, current_reference=source, current_text="手动修改")
        self.assertTrue(manual["deviated"])
        request = {"task_id": "task1", "kind": "inference", "project_id": "project1", "project_path": str(self.project),
                   "speaker_id": "speaker1", "gsv_version": "v5turbo", "inputs": {"reference_card": manual},
                   "parameters": {"text": "新的生成文本"}}
        checkpoint = inference_checkpoint(request)
        manual["name"] = "modified after request"
        self.assertEqual(checkpoint["reference_card"]["name"], card["name"])
        self.assertEqual(self.store.get(card["id"])["prompt_text"], card["prompt_text"])
        bad = copy.deepcopy(request)
        bad["inputs"]["reference_card"]["speaker_id"] = "speaker2"
        with self.assertRaisesRegex(ValueError, "说话人"):
            reference_card_snapshot(bad)

    def test_real_preflight_uses_frozen_card_even_after_removal_and_allows_manual_deviation(self):
        from tests.test_inference_backend import InferenceContracts
        from voicepack_backend.inference import preflight_inference
        case = InferenceContracts("test_preflight_normal_and_hashes")
        case.setUp()
        self.addCleanup(case.doCleanups)
        store = ReferenceCardStore(case.project, "project1", "speaker1")
        card = store.save_card(name="测试参考", prompt_text="参考音频的文字", prompt_lang="zh",
            source_audio=case.reference, expected_revision=0)["cards"][0]
        managed = store.resolve_audio(card)
        request = copy.deepcopy(case.request)
        request["inputs"].update(ref_audio_path=str(managed), reference_card=store.provenance(card))
        request["parameters"]["prompt_lang"] = "zh"
        self.assertTrue(preflight_inference(request)["ok"])
        store.remove_card(card["id"], expected_revision=1)
        with patch("voicepack_backend.overlay.verify_source", return_value=({}, "fixture")):
            result = preflight_inference(request, verify_hashes=True)
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["resolved"]["reference_card"]["id"], card["id"])
        request["parameters"]["prompt_text"] = "手动修改后的文本"
        self.assertFalse(preflight_inference(request)["ok"])
        request["inputs"]["reference_card"]["deviated"] = True
        self.assertTrue(preflight_inference(request)["ok"])


if __name__ == "__main__":
    unittest.main()
