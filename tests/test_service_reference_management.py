"""Real card/PCM filesystem checks; fake model pair boundary, no GSV/ASR/DSP."""
import copy
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication

from tests.test_reference_audio import pcm_wav
from voicepack_backend.synthesis_draft import AudioDraftError
from voicepack_backend.reference_cards import CARD_FIELDS
from voicepack_backend.storage import file_hash, write_json
from voicepack_service.flow_ops import FlowOps
from voicepack_service.project_ops import ProjectOpsError


class ReferenceManagementServiceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="reference manager 中文 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "项目 空格"
        config = {"category": "air", "language": "zh", "speakers": [
            {"id": "speaker1", "name": "One"}, {"id": "speaker2", "name": "Two"}]}
        write_json(self.project / "project.json", config)
        write_json(self.project / "training_workspace.json", {"project_id": "project1"})
        self.session = {"path": self.project, "document": {"project_id": "project1"},
                        "speaker_id": "speaker1", "config": config}
        manager = SimpleNamespace(records=lambda *_: [], submit=Mock(side_effect=AssertionError("no model")))
        self.events = []
        self.train = SimpleNamespace(_require_session=lambda: self.session,
                                     _active_version=lambda: "v5turbo", task_manager=manager,
                                     require_model_context=lambda payload: None,
                                     _emit=lambda op, value: self.events.append((op, value)))
        self.ops = FlowOps(self.train)
        self.paths = patch("voicepack_backend.tool_paths.get_tool_paths", return_value=SimpleNamespace(
            export_ffmpeg=None, gsv_root=self.root / "unused-component"))
        self.paths.start()
        self.addCleanup(self.paths.stop)
        self.source = pcm_wav(self.root / "外部 素材" / "same.wav")
        self.text = "Exact source text. " * 36

    def save(self, **overrides):
        payload = {"name": "Calm", "source_audio": str(self.source), "prompt_text": self.text,
                   "prompt_lang": "en", "expected_revision": self.ops.cards_list()["revision"]}
        payload.update(overrides)
        return self.ops.cards_save(payload)

    def request(self, payload):
        pair = {"sovits_export": "fixture.pth", "gpt_export": "fixture.ckpt"}
        selection = {"error_code": "", "gpt": [], "sovits": []}
        bundle = SimpleNamespace(shared_root=self.root, local_source=None)
        with patch("voicepack_service.flow_ops.resolve_bundle", return_value=bundle), \
             patch.object(self.ops, "_usable_pairs", return_value=[pair]), \
             patch.object(self.ops, "_model_selection", return_value=(selection, pair)), \
             patch.object(self.ops, "_inference_device", return_value=("cpu", {"mode": "cpu"})), \
             patch.object(self.ops, "_synthesis_store", side_effect=AudioDraftError("no fixture draft")):
            return self.ops._infer_request(dict(text="Test.", **payload))

    def test_complete_read_and_explicit_language_with_legacy_list(self):
        saved = self.save()
        card_id = saved["cards"][0]["id"]
        self.assertEqual(saved["cards"][0]["prompt_text"], self.text)
        self.assertGreater(len(self.text), 200)
        loaded = self.ops.cards_get({"card_id": card_id})
        self.assertEqual(set(loaded["card"]), CARD_FIELDS)
        self.assertEqual(loaded["card"]["prompt_lang"], "en")
        self.assertEqual(loaded["project_id"], "project1")
        self.assertEqual(loaded["speaker_id"], "speaker1")
        self.assertEqual(self.ops.cards_list()["revision"], 1)

    def test_gsv_version_receives_only_its_supported_cfg_default(self):
        from voicepack_backend.inference import inference_inputs
        for version, cfg in (("v2ProPlus", 0), ("v4", 0), ("v5dev", 1.3), ("v5turbo", 0)):
            with self.subTest(version=version):
                self.train._active_version = lambda: version
                request = self.request({"ref_audio_path": str(self.source), "prompt_text": "Reference."})
                frozen = request.parameters
                self.assertEqual("cfg_rate" in frozen, version.startswith("v5"))
                self.assertEqual(inference_inputs(frozen, self.source, version)["cfg_rate"], cfg)

    def test_library_save_keeps_applied_bytes_until_explicit_reselection(self):
        card_id = self.save()["cards"][0]["id"]
        applied = self.ops.cards_get({"card_id": card_id})
        original = Path(applied["audio_path"]).read_bytes()
        replacement = pcm_wav(self.root / "另一个 目录" / "same.wav", seconds=5)
        self.save(card_id=card_id, source_audio=str(replacement), name="Urgent",
                  prompt_text="New exact text.", prompt_lang="all_ja", expected_card_revision=1)
        old_request = self.request({"card_id": card_id, "reference_card_snapshot": applied["card"]})
        self.assertEqual(Path(old_request.inputs["ref_audio_path"]).read_bytes(), original)
        self.assertEqual(old_request.parameters["prompt_text"], self.text.strip())
        self.assertEqual(old_request.parameters["prompt_lang"], "en")
        self.assertEqual(old_request.inputs["reference_card"]["card_revision"], 1)
        selected_again = self.ops.cards_get({"card_id": card_id})
        new_request = self.request({"card_id": card_id, "reference_card_snapshot": selected_again["card"]})
        self.assertNotEqual(new_request.inputs["ref_audio_path"], old_request.inputs["ref_audio_path"])
        self.assertEqual(new_request.parameters["prompt_text"], "New exact text.")
        self.assertEqual(new_request.parameters["prompt_lang"], "all_ja")
        # Historical clients sending only card_id retain their old latest-card contract.
        legacy = self.request({"card_id": card_id})
        self.assertEqual(legacy.inputs["ref_audio_path"], new_request.inputs["ref_audio_path"])

    def test_chinese_reference_and_japanese_target_are_independent(self):
        card = self.save(prompt_lang="all_zh")["cards"][0]
        request = self.request({"card_id": card["id"], "text_lang": "all_ja"})
        self.assertEqual(request.parameters["text_lang"], "all_ja")
        self.assertEqual(request.parameters["prompt_lang"], "all_zh")
        self.assertEqual(self.ops.cards_get({"card_id": card["id"]})["card"]["prompt_lang"], "all_zh")

    def test_snapshot_owner_path_and_sha_checks_are_not_bypassed(self):
        card_id = self.save()["cards"][0]["id"]
        applied = self.ops.cards_get({"card_id": card_id})["card"]
        # Content verification is deferred to the worker. The request must retain
        # the untrusted digest and the reference validator must reject those bytes.
        from voicepack_backend.reference_audio import ReferenceAudioError, validate_reference_audio
        bad = dict(applied, audio_sha256="0" * 64)
        frozen = self.request({"card_id": card_id, "reference_card_snapshot": bad}).inputs
        self.assertEqual(frozen["reference_card"]["audio_sha256"], bad["audio_sha256"])
        with self.assertRaisesRegex(ReferenceAudioError, "SHA-256"):
            validate_reference_audio(frozen["ref_audio_path"],
                                     expected_sha256=frozen["reference_card"]["audio_sha256"])
        for key, value in (("project_id", "another"), ("speaker_id", "speaker2"),
                           ("audio_path", str(self.source))):
            changed = dict(applied, **{key: value})
            with self.subTest(key=key), self.assertRaises(ProjectOpsError):
                self.request({"card_id": card_id, "reference_card_snapshot": changed})
        with self.assertRaises(ProjectOpsError):
            self.ops.cards_get({"card_id": card_id, "speaker_id": "speaker2"})

    def test_revision_conflict_and_missing_source_keep_existing_record_and_input(self):
        card_id = self.save()["cards"][0]["id"]
        store = self.ops._card_store()
        before = store.path.read_bytes()
        draft = {"card_id": card_id, "name": "My draft", "prompt_text": self.text,
                 "prompt_lang": "en", "expected_revision": 0, "expected_card_revision": 1}
        retained = copy.deepcopy(draft)
        with self.assertRaises(ProjectOpsError):
            self.ops.cards_save(draft)
        self.assertEqual(draft, retained)
        self.assertEqual(store.path.read_bytes(), before)
        with self.assertRaises(ProjectOpsError):
            self.save(card_id=card_id, source_audio=str(self.root / "missing.wav"), expected_card_revision=1)
        self.assertEqual(store.path.read_bytes(), before)

    def test_inspection_is_read_only_and_remove_preserves_external_and_applied_assets(self):
        digest = file_hash(self.source)
        app = QCoreApplication.instance() or QCoreApplication([])
        checked = self.ops.cards_inspect({"source_audio": str(self.source), "request_id": "fixture1"})
        self.assertEqual(checked["status"], "started")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not any(value.get("phase") == "done" for _, value in self.events):
            app.processEvents()
            time.sleep(.01)
        done = [value for op, value in self.events if op == "flow.cards.inspect.state" and value.get("phase") == "done"]
        self.assertEqual(len(done), 1)
        self.assertEqual(done[0]["result"]["duration_seconds"], 4)
        card_id = self.save()["cards"][0]["id"]
        applied = self.ops.cards_get({"card_id": card_id})
        self.ops.cards_remove({"card_id": card_id, "expected_revision": 1})
        self.assertEqual(file_hash(self.source), digest)
        self.assertTrue(Path(applied["audio_path"]).is_file())
        self.assertEqual(self.request({"card_id": card_id, "reference_card_snapshot": applied["card"]})
                         .parameters["prompt_lang"], "en")
        self.train.task_manager.submit.assert_not_called()

    def test_other_speaker_active_inference_locks_writes_but_not_reads(self):
        card_id = self.save()["cards"][0]["id"]
        store = self.ops._card_store()
        before = store.path.read_bytes()
        record = SimpleNamespace(request=SimpleNamespace(kind="inference", speaker_id="speaker2"), status="running")
        self.train.task_manager.records = Mock(return_value=[record])
        self.assertTrue(self.ops.cards_list()["locked"])
        self.assertEqual(self.train.task_manager.records.call_args.args, (self.project,))
        self.assertEqual(self.ops.cards_get({"card_id": card_id})["card"]["id"], card_id)
        with self.assertRaises(ProjectOpsError):
            self.save(card_id=card_id, name="Must not save")
        self.assertEqual(store.path.read_bytes(), before)
        record.status = "succeeded"
        self.assertFalse(self.ops.cards_list()["locked"])
        self.save(card_id=card_id, name="Unlocked")


if __name__ == "__main__":
    unittest.main()
