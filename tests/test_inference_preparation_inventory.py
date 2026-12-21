"""Real WAV inventory validation; no GSV inference or DSP runs in these tests."""
import array
import copy
import math
import tempfile
import unittest
import wave
from pathlib import Path

from voicepack_backend.audio_export import _validate_item_owner
from voicepack_backend.audio_preparation import get_preparation_request
from voicepack_backend.inference import inference_checkpoint
from voicepack_backend.storage import file_hash, read_json, write_json


class InferencePreparationInventoryTests(unittest.TestCase):
    def setUp(self):
        directory = Path(__file__).resolve().parents[1] / "verification/test_tmp"
        directory.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix="库存 中文 space ", dir=directory)
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name).resolve()
        self.task = self.project / "speakers/s1/tasks/t1"
        self.source = self.project / "speakers/s1/audio/generated/t1/语音.wav"
        self.source.parent.mkdir(parents=True)
        samples = array.array("h", (round(6000 * math.sin(2 * math.pi * 350 * i / 24000))
            for i in range(24000)))
        with wave.open(str(self.source), "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(24000)
            stream.writeframes(samples.tobytes())
        self.request = {"kind": "inference", "task_id": "t1", "project_id": "p1",
            "project_path": str(self.project), "speaker_id": "s1", "gsv_version": "v5turbo",
            "inputs": {}, "parameters": {"items": [{"item_id": "trigger1", "index": 1,
                "text": "此处为明确标注的非语音测试夹具"}]}}
        self.item = dict(self.request["parameters"]["items"][0], status="succeeded", validated=True,
            speaker_id="s1", task_id="t1", trigger_id="trigger1", language="zh",
            audio_path=str(self.source), sha256=file_hash(self.source), filename="trigger1.wav")
        self.inventory = inference_checkpoint(self.request, [self.item], "succeeded")
        self.inventory.pop("checkpoint")  # The real final result intentionally has no marker.
        self.state_path = self.task / "state.json"
        self.checkpoint_path = self.task / "inference_checkpoint.json"
        self.write_state(inference_checkpoint(self.request), status="running")
        write_json(self.checkpoint_path, self.inventory)

    def write_state(self, result, status="running"):
        write_json(self.state_path, {"task_id": "t1", "status": status,
            "request": copy.deepcopy(self.request), "result_data": copy.deepcopy(result)})

    def validate(self, item=None):
        return _validate_item_owner(self.project, self.source, item or self.item, "s1", "t1", "p1")

    def test_final_inventory_without_marker_bridges_delayed_terminal_state(self):
        before = self.state_path.read_bytes()
        self.assertNotIn("checkpoint", read_json(self.checkpoint_path))
        self.assertEqual(self.validate(), self.request)
        self.assertEqual(self.state_path.read_bytes(), before, "validation must not mutate task state")

    def test_incremental_checkpoint_and_final_inventory_share_full_validation(self):
        incremental = inference_checkpoint(self.request, [self.item], "running")
        write_json(self.checkpoint_path, incremental)
        self.assertEqual(self.validate(), self.request)
        incremental["items"][0]["text"] = "篡改后的文本"
        write_json(self.checkpoint_path, incremental)
        with self.assertRaisesRegex(ValueError, "冻结文本"):
            self.validate()

    def test_modern_terminal_state_revalidates_file_instead_of_trusting_flags(self):
        self.write_state(self.inventory, status="succeeded")
        self.checkpoint_path.unlink()
        self.assertEqual(self.validate(), self.request)
        self.source.write_bytes(b"damaged WAV despite producer validated=True")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.validate()

    def test_missing_kind_never_bypasses_protocol_inventory_validation(self):
        self.request.pop("kind")
        self.write_state(inference_checkpoint(self.request))
        bad = copy.deepcopy(self.inventory)
        bad["items"][0]["index"] = 2
        write_json(self.checkpoint_path, bad)
        with self.assertRaisesRegex(ValueError, "冻结文本或行号"):
            self.validate()

    def test_wrong_checkpoint_owners_or_version_are_rejected(self):
        for field in ("project_id", "speaker_id", "task_id", "gsv_version"):
            with self.subTest(field=field):
                bad = copy.deepcopy(self.inventory)
                bad[field] = "wrong"
                write_json(self.checkpoint_path, bad)
                with self.assertRaisesRegex(ValueError, "协议或任务归属"):
                    self.validate()

    def test_missing_duplicate_or_extra_inventory_cannot_authorize_source(self):
        for change in ("missing", "duplicate", "extra"):
            with self.subTest(change=change):
                bad = copy.deepcopy(self.inventory)
                if change == "missing":
                    bad["items"] = []
                else:
                    extra = copy.deepcopy(bad["items"][0])
                    if change == "extra":
                        extra["item_id"] = "not_frozen"
                    bad["items"].append(extra)
                write_json(self.checkpoint_path, bad)
                with self.assertRaisesRegex(ValueError, "冻结条目"):
                    self.validate()

    def test_audio_outside_the_task_roots_cannot_authorize_source(self):
        unrelated = self.project / "speakers/s1/reference_cards/audio.wav"
        unrelated.parent.mkdir(parents=True)
        unrelated.write_bytes(self.source.read_bytes())
        bad = copy.deepcopy(self.inventory)
        bad["items"][0]["audio_path"] = str(unrelated)
        write_json(self.checkpoint_path, bad)
        with self.assertRaisesRegex(ValueError, "本任务生成目录"):
            self.validate()

    def test_bad_audio_with_fresh_hash_still_fails_decode_or_signal_checks(self):
        for kind in ("damaged", "silent", "truncated"):
            with self.subTest(kind=kind):
                if kind == "damaged":
                    self.source.write_bytes(b"not an audio file")
                else:
                    with wave.open(str(self.source), "wb") as stream:
                        stream.setnchannels(1)
                        stream.setsampwidth(2)
                        stream.setframerate(24000)
                        stream.writeframes(b"\0\0" * 24000)
                    if kind == "truncated":
                        self.source.write_bytes(self.source.read_bytes()[:-100])
                bad = copy.deepcopy(self.inventory)
                bad["items"][0]["sha256"] = file_hash(self.source)
                write_json(self.checkpoint_path, bad)
                with self.assertRaisesRegex(ValueError, "验证失败"):
                    self.validate(dict(self.item, sha256=file_hash(self.source)))

    def test_mismatched_item_hash_and_request_task_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "未找到匹配"):
            self.validate(dict(self.item, sha256="0" * 64))
        self.request["task_id"] = "other"
        self.write_state({"items": []})
        with self.assertRaisesRegex(ValueError, "归属"):
            self.validate()

    def test_legacy_nonprotocol_state_remains_compatible(self):
        legacy_request = copy.deepcopy(self.request)
        legacy_request.pop("parameters")
        legacy_request.pop("kind")
        write_json(self.state_path, {"task_id": "t1", "status": "succeeded",
            "request": legacy_request, "result_data": {"items": [self.item]}})
        self.checkpoint_path.unlink()
        self.assertEqual(self.validate(), legacy_request)

    def test_durable_request_helper_is_detached_and_recovers_interrupted_copy(self):
        metadata = {"schema_version": 1, "revision": 1, "records": {}, "candidates": {},
            "requests": {"air:zh:trigger1": {"state": "preparing", "source_item": self.item,
                "scope_hash": "scope", "settings_hash": "settings"}}}
        path = self.project / "audio_preparations.json"
        write_json(path, metadata)
        before = path.read_bytes()
        recovered = get_preparation_request(self.project, self.item, recover_interrupted=True)
        self.assertEqual(recovered["state"], "pending")
        recovered["source_item"]["text"] = "only this returned copy changes"
        current = get_preparation_request(self.project, self.item)
        self.assertEqual(current["state"], "preparing")
        self.assertEqual(current["source_item"]["text"], self.item["text"])
        self.assertEqual(path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
