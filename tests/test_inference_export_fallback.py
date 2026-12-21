"""_export 在不显式给训练目录时的回退定位必须可用（F821：safe_id 未导入）。

`preflight_inference` 只把 (ValueError, OSError, KeyError, TypeError, wave.Error) 收成
errors 列表；NameError 不在其中，会直接穿透到 GUI 调用方，所以这条路径曾经是崩溃而非报错。
"""

import math
import struct
import tempfile
import unittest
import wave
from pathlib import Path

from voicepack_backend.inference import preflight_inference
from voicepack_backend.storage import file_hash, write_json


class ExportRunDirectoryFallback(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="voicewt inference fallback ")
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
                   "exports": [str(path)], "request": frozen, "dataset_id": "dataset1",
                   "source_fingerprint": "fixture",
                   "base_model_hashes": {"pretrained_g": [{"path": str(self.base), "sha256": file_hash(self.base)}]}}
            write_json(run_dir / "run.json", run)
            self.records.append({"path": str(path), "sha256": file_hash(path), "task_id": role,
                                 "kind": kind, "verified_loadable": True, "gsv_version": "v4",
                                 "project_id": "project1", "speaker_id": "speaker1"})
            self.request["inputs"][role + "_export"] = str(path)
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

    def test_run_directory_is_derived_from_version_and_task_id(self):
        # 夹具刻意不写 inputs["<role>_run"]：回退分支必须自己拼出 models/v4/<task_id>。
        self.assertNotIn("sovits_run", self.request["inputs"])
        self.assertNotIn("gpt_run", self.request["inputs"])
        result = preflight_inference(self.request)
        self.assertEqual(result["errors"], [])
        self.assertTrue(result["ok"])

    def test_derived_run_directory_is_reachable_and_identical_to_the_explicit_one(self):
        fallback = preflight_inference(self.request)
        explicit = dict(self.request, inputs=dict(
            self.request["inputs"],
            sovits_run=str(self.speaker / "models/v4/sovits"),
            gpt_run=str(self.speaker / "models/v4/gpt")))
        same = preflight_inference(explicit)
        self.assertTrue(fallback["ok"], fallback["errors"])
        self.assertTrue(same["ok"], same["errors"])
        self.assertEqual(fallback["resolved"]["sovits"]["run_dir"], same["resolved"]["sovits"]["run_dir"])

    def test_hostile_task_id_is_rejected_instead_of_escaping_the_speaker_tree(self):
        # safe_id 的意义就在这里：越界 ID 必须变成可捕获的 ValueError，而不是拼出一条逃逸路径。
        self.records[0]["task_id"] = "../evil"
        write_json(self.speaker / "models/index.json", {"records": self.records})
        result = preflight_inference(self.request)
        self.assertFalse(result["ok"])
        self.assertIn("无效的ID", result["errors"][0])


if __name__ == "__main__":
    unittest.main()
