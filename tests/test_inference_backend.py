"""Offline inference contracts; synthetic files here are never model evidence."""

import json
import math
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from voicepack_backend.inference import inference_inputs, list_pairs, model_records, preflight_inference, publish_pair
from voicepack_backend.storage import file_hash, write_json


class InferenceContracts(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="voicewt inference ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project, self.gsv = self.root / "项目", self.root / "gsv tool"
        self.speaker = self.project / "speakers/speaker1"
        self.project.mkdir()
        write_json(self.project / "project.json", {"speakers": [{"id": "speaker1", "name": "speaker"}]})
        write_json(self.project / "training_workspace.json", {"project_id": "project1"})
        self.records = []
        self.request = {"task_id": "infer1", "kind": "inference", "project_id": "project1",
                        "project_path": str(self.project), "speaker_id": "speaker1", "gsv_version": "v4",
                        "inputs": {"gsv_root": str(self.gsv)},
                        "parameters": {"text": "新的句子", "prompt_text": "参考音频的文字", "text_lang": "zh"}}
        for path in ("runtime/python.exe", "GPT_SoVITS/TTS_infer_pack/TTS.py",
                     "GPT_SoVITS/pretrained_models/gsv-v4-pretrained/vocoder.pth",
                     "GPT_SoVITS/pretrained_models/gsv-v4-pretrained/s2Gv4.pth",
                     "GPT_SoVITS/pretrained_models/fast_langdetect/lid.176.bin"):
            self.file(self.gsv / path)
        for folder in ("bert", "hubert"):
            for filename in ("config.json", "pytorch_model.bin", "tokenizer.json"):
                self.file(self.gsv / folder / filename)
        self.reference = self.project / "reference.wav"
        self.wav(self.reference)
        self.request["inputs"]["ref_audio_path"] = str(self.reference)
        self.base = self.gsv / "GPT_SoVITS/pretrained_models/gsv-v4-pretrained/s2Gv4.pth"
        for role, kind in (("sovits", "sovits_train"), ("gpt", "gpt_train")):
            run_dir = self.speaker / "models/v4" / role
            path = self.file(run_dir / "exports" / (role + ".pth"))
            frozen = dict(self.request, task_id=role, kind=kind,
                          parameters={"bert_path": "bert", "ssl_path": "hubert"})
            run = {"state": "succeeded", "validated": True, "task_id": role, "kind": kind,
                   "exports": [str(path)], "request": frozen, "dataset_id": "dataset1", "source_fingerprint": "fixture",
                   "base_model_hashes": {"pretrained_g": [{"path": str(self.base), "sha256": file_hash(self.base)}]}}
            write_json(run_dir / "run.json", run)
            self.records.append({"path": str(path), "sha256": file_hash(path), "task_id": role,
                                 "kind": kind, "verified_loadable": True, "gsv_version": "v4",
                                 "project_id": "project1", "speaker_id": "speaker1"})
            self.request["inputs"][role + "_export"] = str(path)
            self.request["inputs"][role + "_run"] = str(run_dir)
        write_json(self.speaker / "models/index.json", {"records": self.records})

    def file(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture, not an actual model")
        return path

    def wav(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(8000)
            audio.writeframes(b"".join(struct.pack("<h", int(5000 * math.sin(i / 4))) for i in range(32000)))

    def test_reads_only_verified_exports(self):
        self.assertEqual(len(model_records(self.project, "speaker1")), 2)
        self.records[0]["verified_loadable"] = False
        write_json(self.speaker / "models/index.json", {"records": self.records})
        self.assertFalse(preflight_inference(self.request)["ok"])

    def test_preflight_normal_and_hashes(self):
        self.assertTrue(preflight_inference(self.request)["ok"])
        with patch("voicepack_backend.overlay.verify_source", return_value=({}, "fixture")):
            self.assertTrue(preflight_inference(self.request, True)["ok"])
            Path(self.request["inputs"]["gpt_export"]).write_bytes(b"changed")
            self.assertIn("SHA", preflight_inference(self.request, True)["errors"][0])

    def test_model_must_match_speaker_version_project(self):
        for field, value in (("speaker_id", "other"), ("gsv_version", "v2"), ("project_id", "other")):
            original = self.records[0][field]
            self.records[0][field] = value
            write_json(self.speaker / "models/index.json", {"records": self.records})
            self.assertFalse(preflight_inference(self.request)["ok"])
            self.records[0][field] = original

    def test_pair_must_share_dataset(self):
        path = Path(self.request["inputs"]["gpt_run"]) / "run.json"
        run = json.loads(path.read_text(encoding="utf-8"))
        run["dataset_id"] = "other"
        write_json(path, run)
        self.assertIn("同一", preflight_inference(self.request)["errors"][0])

    def test_missing_dependency_and_empty_text_block(self):
        self.request["parameters"]["prompt_text"] = ""
        self.assertFalse(preflight_inference(self.request)["ok"])
        self.request["parameters"]["prompt_text"] = "参考文字"
        (self.gsv / "GPT_SoVITS/pretrained_models/gsv-v4-pretrained/vocoder.pth").unlink()
        self.assertIn("声码器", preflight_inference(self.request)["errors"][0])

    def test_run_record_rejected_if_unfinished(self):
        path = Path(self.request["inputs"]["sovits_run"]) / "run.json"
        run = json.loads(path.read_text(encoding="utf-8"))
        run["state"] = "cancelled"
        write_json(path, run)
        self.assertFalse(preflight_inference(self.request)["ok"])

    def test_jp_mapping_and_exact_sample_steps(self):
        result = inference_inputs({"text": "テスト", "prompt_text": "参考文字", "text_lang": "jp",
                                   "prompt_lang": "jp", "sampling_steps": 16}, self.reference)
        self.assertEqual(result["text_lang"], "ja")
        self.assertEqual(result["prompt_lang"], "ja")
        self.assertEqual(result["sample_steps"], 16)
        with self.assertRaises(ValueError):
            inference_inputs({"text": "test", "prompt_text": "ref", "sample_steps": 31}, self.reference)

    def test_cpu_half_is_not_silent_fallback(self):
        self.request["parameters"].update(device="cpu", is_half=True)
        self.assertFalse(preflight_inference(self.request)["ok"])
        self.request["parameters"]["is_half"] = False
        self.assertTrue(preflight_inference(self.request)["ok"])

    def test_outputs_cannot_escape_project(self):
        self.request["inputs"]["sovits_export"] = str(self.base)
        self.assertIn("超出", preflight_inference(self.request)["errors"][0])

    def test_saved_project_identity_and_speaker_must_match(self):
        write_json(self.project / "training_workspace.json", {"project_id": "different"})
        self.assertIn("项目ID", preflight_inference(self.request)["errors"][0])
        write_json(self.project / "training_workspace.json", {"project_id": "project1"})
        write_json(self.project / "project.json", {"speakers": [{"id": "different"}]})
        self.assertIn("说话人", preflight_inference(self.request)["errors"][0])

    def test_existing_task_state_must_be_successful_and_owned(self):
        state_path = self.speaker / "tasks/sovits/state.json"
        write_json(state_path, {"task_id": "sovits", "status": "failed", "request": self.request})
        self.assertIn("任务", preflight_inference(self.request)["errors"][0])
        owner = dict(self.request, kind="sovits_train", task_id="sovits")
        write_json(state_path, {"task_id": "sovits", "status": "succeeded", "request": owner})
        self.assertTrue(preflight_inference(self.request)["ok"])

    def test_publish_only_real_audio_and_separate_pair_index(self):
        check = preflight_inference(self.request)
        result = {"validated": True, "inference_verified": True, "task_id": "infer1", "project_id": "project1",
                  "speaker_id": "speaker1", "pair_id": check["resolved"]["pair_id"], "gsv_version": "v4",
                  "sovits_export": self.request["inputs"]["sovits_export"], "gpt_export": self.request["inputs"]["gpt_export"],
                  "sovits_sha256": self.records[0]["sha256"], "gpt_sha256": self.records[1]["sha256"],
                  "dataset_id": "dataset1", "dependencies": [], "reference": {}, "outputs": [str(self.reference)],
                  "audios": [{"path": str(self.reference), "sha256": file_hash(self.reference),
                              "finite": True, "non_silent": True}]}
        publish_pair(self.request, result)
        self.assertEqual(list_pairs(self.project, "speaker1")[0]["state"], "usable")
        request2 = dict(self.request, task_id="infer2")
        result2 = dict(result, task_id="infer2")
        publish_pair(request2, result2)
        self.assertEqual(len(list_pairs(self.project, "speaker1")), 2)
        self.assertEqual({item["task_id"] for item in list_pairs(self.project, "speaker1")}, {"infer1", "infer2"})
        publish_pair(request2, result2)
        self.assertEqual(len(list_pairs(self.project, "speaker1")), 2)
        self.assertEqual(len(model_records(self.project, "speaker1")), 2)
        result["audios"][0]["non_silent"] = False
        with self.assertRaises(ValueError):
            publish_pair(self.request, result)

    def test_generator_is_exhausted_before_accepting_audio(self):
        # numpy intentionally stays out of the light UI environment. Exercise
        # the runtime-only helper with its existing bundled dependency.
        root = Path(__file__).resolve().parents[1]
        runtime = root / "tool/gsv/runtime/python.exe"
        if not runtime.is_file():
            self.skipTest("bundled runtime unavailable")
        code = """
import sys
sys.path.insert(0, sys.argv[1])
import numpy as np
from voicepack_backend.inference import consume_audio
def bad():
    yield 16000, np.zeros(16000, dtype=np.int16)
    raise RuntimeError('real error after yielded fallback')
try:
    consume_audio(bad())
except RuntimeError as e:
    assert 'real error' in str(e)
else:
    raise AssertionError('exception was not consumed')
for values in (np.zeros(16000,dtype=np.int16), np.full(16000,np.nan), np.array([])):
    try:
        consume_audio(iter([(16000,values)]))
    except ValueError:
        pass
    else:
        raise AssertionError('invalid audio accepted')
rate, values, stats = consume_audio(iter([(16000, np.tile(np.array([-2000,2000],dtype=np.int16),8000))]))
assert rate == 16000 and stats['non_silent'] and stats['frames'] == 16000
print('runtime_audio_validation_passed')
"""
        outcome = subprocess.run([str(runtime), "-c", code, str(root)], capture_output=True, text=True, timeout=30)
        self.assertEqual(outcome.returncode, 0, outcome.stdout + outcome.stderr)
        self.assertIn("runtime_audio_validation_passed", outcome.stdout)


if __name__ == "__main__":
    unittest.main()
