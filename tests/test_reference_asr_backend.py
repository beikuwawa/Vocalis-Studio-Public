"""Reference-text ASR orchestration tests; SDK doubles are not real recognition."""

import copy
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from voicepack_backend import asr
from voicepack_backend.storage import file_hash, read_json, write_json
from voicepack_backend.worker import Cancelled


class ReferenceAsrBackendTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="reference_asr_backend_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "参考项目 with spaces"
        self.project.mkdir()
        write_json(self.project / "project.json", {
            "language": "zh", "speakers": [{"id": "speaker_one"}, {"id": "speaker_two"}]})
        self.task_dir = self.project / "speakers/speaker_one/tasks/task_one"
        self.task_dir.mkdir(parents=True)
        self.gsv = self.root / "GSV with spaces"
        for name in ("webui.py", "runtime/python.exe", "runtime/ffmpeg.exe"):
            path = self.gsv / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"test fixture only")
        model = Path(asr.default_models(self.gsv)["model_path"])
        model.mkdir(parents=True)
        for name in ("model.bin", "config.json", "tokenizer.json", "preprocessor_config.json", "vocabulary.json"):
            (model / name).write_bytes(b"test fixture only")
        self.source = self.root / "用户参考 source.wav"
        self.source.write_bytes(b"immutable audio fixture")
        self.audio = self.task_dir / "reference_input.wav"
        self.audio.write_bytes(self.source.read_bytes())
        self.items_path = self.task_dir / "items.json"
        write_json(self.items_path, asr.freeze_items([self.audio]))
        self.request = {
            "kind": "asr", "task_id": "task_one", "project_id": "project_one",
            "project_path": str(self.project), "speaker_id": "speaker_one", "gsv_version": "v5turbo",
            "inputs": {"_managed_runtime": True, "gsv_root": str(self.gsv), "audio_dir": str(self.task_dir),
                       "ref_audio_path": str(self.audio), "source_audio_path": str(self.source),
                       "source_audio_sha256": file_hash(self.source), "items_path": str(self.items_path),
                       "items_sha256": file_hash(self.items_path)},
            "parameters": {"purpose": "reference_text", "engine": "faster_whisper",
                           "model_size": "large-v3", "language": "en", "device": "cpu",
                           "compute_type": "float32", "gpu_index": 0}}
        self.annotation = self.project / "speakers/speaker_one/dataset/annotations/index.json"
        write_json(self.annotation, {"unchanged_training_index": True})
        self.annotation_sha = file_hash(self.annotation)

    def run_stub(self, *, language=None, text="Actual recognized candidate.", frames=64000, callback=None):
        request = copy.deepcopy(self.request)
        check = asr.inspect_asr_request(request)
        self.assertTrue(check["ok"], check["errors"])
        cancelled = threading.Event()
        events = []

        def check_cancel():
            if cancelled.is_set():
                raise Cancelled("test cancellation")

        worker = SimpleNamespace(request=request, task_id=request["task_id"], task_dir=self.task_dir,
            stage="", cancelled=cancelled, check_cancel=check_cancel,
            emit=lambda *args, **kwargs: events.append((args, kwargs)), log=lambda *args: None)

        def load_engine(resolved):
            resolved.update(actual_device="cpu", capabilities={"test_double": True})
            return object()

        def recognize(*args):
            if callback:
                callback(worker)
            expected = check["resolved"]["language"]
            return text, language or ("en" if expected == "auto" else expected)

        with patch.object(asr, "load_engine", side_effect=load_engine), \
                patch.object(asr, "decode_audio", return_value=[.1] * frames), \
                patch.object(asr, "recognize", side_effect=recognize):
            result = asr.execute_asr(worker, check["resolved"], {})
        return result, events

    def test_default_purpose_keeps_dataset_and_explicit_recognition_language(self):
        request = copy.deepcopy(self.request)
        request["parameters"].pop("purpose")
        self.assertEqual(asr.asr_purpose(request), "dataset_annotation")
        check = asr.inspect_asr_request(request)
        self.assertTrue(check["ok"], check["errors"])
        self.assertEqual(check["resolved"]["expected_language"], "en")
        self.assertIn("dataset", check["resolved"]["annotation_dir"])

    def test_invalid_purpose_is_not_silently_defaulted(self):
        for value in (None, "reference", False, {}, ""):
            request = copy.deepcopy(self.request)
            request["parameters"]["purpose"] = value
            with self.subTest(value=value):
                self.assertFalse(asr.inspect_asr_request(request)["ok"])

    def test_reference_language_is_independent_and_aliases_are_mapped(self):
        for value, expected in (("en", "en"), ("jp", "ja"), ("all_ja", "ja"), ("all_zh", "zh")):
            request = copy.deepcopy(self.request)
            request["parameters"]["language"] = value
            check = asr.inspect_asr_request(request)
            with self.subTest(value=value):
                self.assertTrue(check["ok"], check["errors"])
                self.assertEqual(check["resolved"]["expected_language"], expected)
                self.assertEqual(check["resolved"]["project_language"], "zh")

    def test_preview_checks_only_selected_file_not_directory_audio(self):
        request = copy.deepcopy(self.request)
        request["preview"] = True
        request["inputs"].pop("items_path")
        request["inputs"].pop("items_sha256")
        self.assertTrue(asr.inspect_asr_request(request)["ok"])
        request["inputs"]["ref_audio_path"] = str(self.task_dir / "missing.wav")
        self.assertFalse(asr.inspect_asr_request(request)["ok"])

    def test_reference_requires_exactly_one_task_private_input(self):
        second = self.task_dir / "other.wav"
        second.write_bytes(self.audio.read_bytes())
        write_json(self.items_path, asr.freeze_items([self.audio, second]))
        self.request["inputs"]["items_sha256"] = file_hash(self.items_path)
        self.assertFalse(asr.inspect_asr_request(self.request)["ok"])
        write_json(self.items_path, asr.freeze_items([self.source]))
        self.request["inputs"]["items_sha256"] = file_hash(self.items_path)
        errors = asr.inspect_asr_request(self.request)["errors"]
        self.assertTrue(any("超出" in value for value in errors))

    def test_reference_rejects_training_merge_fields_and_bad_source_hash(self):
        for key, value in (("parent_revision", "previous"), ("retry_source_manifest", str(self.annotation))):
            request = copy.deepcopy(self.request)
            request["parameters"][key] = value
            self.assertFalse(asr.inspect_asr_request(request)["ok"])
        self.request["inputs"]["source_audio_sha256"] = "0" * 64
        self.assertFalse(asr.inspect_asr_request(self.request)["ok"])

    def test_missing_model_still_blocks_without_other_engine(self):
        Path(asr.default_models(self.gsv)["model_path"]).joinpath("model.bin").unlink()
        check = asr.inspect_asr_request(self.request)
        self.assertFalse(check["ok"])
        self.assertEqual(check["resolved"]["engine"], "faster_whisper")

    def test_source_moved_private_input_remains_valid(self):
        self.source.rename(self.root / "moved.wav")
        result, _ = self.run_stub()
        checked = asr.validate_reference_asr_result(self.request, result)
        self.assertEqual(checked["transcript"]["source_audio_path"], str(self.source))
        self.assertEqual(result["text"], "Actual recognized candidate.")
        self.assertEqual(file_hash(self.annotation), self.annotation_sha)

    def test_candidate_has_private_json_outputs_and_no_list_or_training_revision(self):
        result, _ = self.run_stub(text="  One | two\nthree.  ")
        checked = asr.validate_reference_asr_result(self.request, result)
        self.assertEqual(result["text"], "One | two three.")
        self.assertEqual(result["purpose"], "reference_text")
        self.assertFalse(result["human_reviewed"])
        self.assertEqual(result["stats"], {"total": 1, "processed": 1, "succeeded": 1,
                                          "failed": 0, "skipped": 0, "pending": 0})
        self.assertEqual(set(Path(p).name for p in result["outputs"]), {"metadata.json", "transcript.json"})
        self.assertFalse(list(self.task_dir.rglob("*.list")))
        self.assertNotIn("annotation_revision", checked)
        self.assertEqual(file_hash(self.annotation), self.annotation_sha)

    def test_auto_language_does_not_force_project_language(self):
        self.request["parameters"]["language"] = "auto"
        result, _ = self.run_stub(language="ja", text="テストです。")
        self.assertEqual(result["language"], "ja")
        self.assertEqual(asr.validate_reference_asr_result(self.request, result)["transcript"]["language"], "ja")

    def test_wrong_detected_language_and_empty_text_are_failure_not_candidates(self):
        for language, text in (("zh", "中文"), ("en", "  "), ("en", "bad\x00text")):
            with self.subTest(language=language, text=text):
                directory = asr.reference_asr_dir(self.request)
                if directory.exists():
                    import shutil
                    directory.resolve().relative_to(self.task_dir.resolve())
                    shutil.rmtree(directory)
                with self.assertRaisesRegex(ValueError, "没有可用文本"):
                    self.run_stub(language=language, text=text)
                metadata = read_json(directory / "metadata.json")
                self.assertFalse(metadata["validated"])
                self.assertEqual(metadata["stats"]["failed"], 1)
                self.assertFalse((directory / "transcript.json").exists())
                self.assertEqual(file_hash(self.annotation), self.annotation_sha)

    def test_invalid_duration_is_not_automatically_cropped(self):
        with self.assertRaisesRegex(ValueError, "没有可用文本"):
            self.run_stub(frames=47999)
        metadata = read_json(asr.reference_asr_dir(self.request) / "metadata.json")
        self.assertIn("未自动裁剪", metadata["items"][0]["error"])

    def test_cancel_does_not_publish_candidate_or_touch_training(self):
        with self.assertRaises(Cancelled):
            self.run_stub(callback=lambda worker: worker.cancelled.set())
        directory = asr.reference_asr_dir(self.request)
        metadata = read_json(directory / "metadata.json")
        self.assertEqual(metadata["outcome"], "cancelled")
        self.assertFalse(metadata["validated"])
        self.assertFalse((directory / "transcript.json").exists())
        self.assertEqual(file_hash(self.annotation), self.annotation_sha)

    def test_validator_rejects_wrong_identity_counts_reviewed_and_outputs(self):
        result, _ = self.run_stub()
        variants = (("speaker_id", "speaker_two"), ("purpose", "dataset_annotation"),
                    ("stats", dict(result["stats"], succeeded=0)), ("human_reviewed", True),
                    ("text", "unrelated"), ("outputs", result["outputs"] + result["outputs"][:1]),
                    ("source_audio_sha256", "0" * 64), ("transcript_path", str(self.annotation)))
        for key, value in variants:
            bad = dict(result, **{key: value})
            with self.subTest(key=key), self.assertRaises(ValueError):
                asr.validate_reference_asr_result(self.request, bad)

    def test_validator_rejects_changed_transcript_and_private_audio(self):
        result, _ = self.run_stub()
        transcript = Path(result["transcript_path"])
        saved = transcript.read_bytes()
        data = json.loads(saved)
        data["text"] = "Changed candidate."
        write_json(transcript, data)
        with self.assertRaises(ValueError):
            asr.validate_reference_asr_result(self.request, result)
        transcript.write_bytes(saved)
        self.audio.write_bytes(b"different content")
        with self.assertRaises(ValueError):
            asr.validate_reference_asr_result(self.request, result)


if __name__ == "__main__":
    unittest.main()
