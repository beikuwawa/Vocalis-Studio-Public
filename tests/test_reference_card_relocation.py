"""Verified historical card addresses must match relocated reference sources.

All models/audio/projects here are isolated fixtures, not GPU acceptance.
"""
import copy
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend.inference import preflight_inference
from voicepack_backend.reference_cards import ReferenceCardStore
from voicepack_backend.storage import file_hash, read_json, write_json


def relocate_card(project, card, managed):
    """Keep the card's old bytes, as a real verified migration does."""
    target = managed.with_name("a" * 32 + ".wav")
    managed.rename(target)
    proof = project / "migration-proof.json"
    write_json(proof, {"schema_version": 1, "project_id": card["project_id"],
        "source_root": str(project.parent / "old project"), "destination_root": str(project),
        "files": {card["audio_path"]: {"destination": target.relative_to(project).as_posix(),
                   "sha256": card["audio_sha256"]}}})
    config = read_json(project / "project.json")
    config.update(project_id=card["project_id"], relocation_proof=proof.name,
                  relocation_proof_sha256=file_hash(proof))
    write_json(project / "project.json", config)
    return target, proof


class RelocatedCardPreflightTests(unittest.TestCase):
    def setUp(self):
        from tests.test_inference_backend import InferenceContracts
        fixture = InferenceContracts("test_preflight_normal_and_hashes")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.project = fixture.project
        self.store = ReferenceCardStore(self.project, "project1", "speaker1")
        self.card = self.store.save_card(name="平静", prompt_text="参考音频的文字", prompt_lang="zh",
            source_audio=fixture.reference, expected_revision=0)["cards"][0]
        self.index_bytes = self.store.path.read_bytes()
        managed = self.store.resolve_audio(self.card)
        self.source, self.proof = relocate_card(self.project, self.card, managed)
        private = self.project / "speakers/speaker1/tasks/infer1/reference.wav"
        private.parent.mkdir(parents=True)
        shutil.copyfile(self.source, private)
        self.request = copy.deepcopy(fixture.request)
        self.request["inputs"].update(ref_audio_path=str(private),
            source_ref_audio_path=str(self.source), ref_audio_sha256=file_hash(private),
            reference_card=self.store.provenance(self.card, current_reference=self.source,
                current_text=self.card["prompt_text"], current_language=self.card["prompt_lang"]))
        self.request["parameters"]["prompt_lang"] = "zh"

    def test_historical_address_accepts_verified_current_source_without_mutation(self):
        before = copy.deepcopy(self.request)
        self.assertFalse((self.project / self.card["audio_path"]).exists())
        self.assertFalse(self.request["inputs"]["reference_card"]["deviated"])
        with patch("voicepack_backend.overlay.verify_source", return_value=({}, "fixture")):
            result = preflight_inference(self.request, verify_hashes=True)
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["resolved"]["reference_card"], before["inputs"]["reference_card"])
        self.assertEqual(self.request, before)
        self.assertEqual(self.store.path.read_bytes(), self.index_bytes)

    def test_other_source_same_audio_still_rejected(self):
        other = self.project / "another-source.wav"
        shutil.copyfile(self.source, other)
        self.request["inputs"]["source_ref_audio_path"] = str(other)
        self.assertIn("偏离卡片", preflight_inference(self.request)["errors"][0])

    def test_text_and_language_mismatch_still_rejected(self):
        for field, value in (("prompt_text", "更改后的文本"), ("prompt_lang", "en")):
            with self.subTest(field=field):
                request = copy.deepcopy(self.request)
                request["parameters"][field] = value
                self.assertIn("偏离卡片", preflight_inference(request)["errors"][0])

    def test_card_owner_and_sha_checks_remain_active(self):
        for field, value in (("speaker_id", "speaker2"), ("audio_sha256", "b" * 64)):
            with self.subTest(field=field):
                request = copy.deepcopy(self.request)
                request["inputs"]["reference_card"][field] = value
                with patch("voicepack_backend.overlay.verify_source", return_value=({}, "fixture")):
                    result = preflight_inference(request, verify_hashes=True)
                self.assertFalse(result["ok"])
                self.assertIn("说话人" if field == "speaker_id" else "SHA", result["errors"][0])

    def test_modified_proof_cannot_authorize_historical_source(self):
        self.proof.write_bytes(self.proof.read_bytes() + b" ")
        result = preflight_inference(self.request)
        self.assertFalse(result["ok"])
        self.assertIn("迁移证明已改变", result["errors"][0])

    def test_missing_private_reference_is_not_repaired_or_substituted(self):
        Path(self.request["inputs"]["ref_audio_path"]).unlink()
        result = preflight_inference(self.request)
        self.assertFalse(result["ok"])
        self.assertIn("参考音频", result["errors"][0])


class RelocatedCardPickerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_visual_match_and_snapshot_use_same_verified_path(self):
        from tests.test_reference_cards_ui import ReferenceCardUiTests
        fixture = ReferenceCardUiTests("test_old_project_load_and_optional_manager_skip_do_not_write_cards")
        fixture.app = self.app
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        store = ReferenceCardStore(fixture.project, fixture.project_id, fixture.speakers[0])
        card = store.save_card(name="平静", prompt_text="准确参考文本", prompt_lang="all_zh",
            source_audio=fixture.reference(), expected_revision=0)["cards"][0]
        source, proof = relocate_card(fixture.project, card, store.resolve_audio(card))
        fixture.values.update(ref_audio_path=str(source), prompt_text=card["prompt_text"],
                              prompt_lang=card["prompt_lang"])
        from voicepack_ui.reference_cards import ReferenceCardPicker
        picker = ReferenceCardPicker(manager=fixture.manager, current_values=lambda: fixture.values)
        fixture.widgets.append(picker)
        picker.set_context(fixture.project, fixture.project_id, fixture.speakers[0], "v4")
        fixture.wait(lambda: not picker.busy)
        picker.set_selection({"card_id": card["id"], "card_revision": 1})
        picker.refresh_match()
        self.assertFalse(picker.selection()["modified"])
        self.assertFalse(picker.snapshot()["deviated"])
        fixture.values["prompt_text"] = "手动修改"
        picker.refresh_match()
        self.assertTrue(picker.selection()["modified"])
        self.assertTrue(picker.snapshot()["deviated"])
        proof.write_bytes(proof.read_bytes() + b" ")
        picker.refresh_match()
        self.assertTrue(picker.selection()["modified"])
        self.assertIn("路径校验失败", picker.status.text())
