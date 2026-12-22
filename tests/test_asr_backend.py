"""Offline ASR contracts; stubs exercise orchestration, not recognition quality."""

import copy
import io
import json
import os
import queue
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from voicepack_backend import asr
from voicepack_backend.preflight import inspect_request
from voicepack_backend.storage import file_hash, read_json, write_json
from voicepack_backend.worker import Cancelled
from voicepack_backend.tool_paths import get_tool_paths


class AsrFixture(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="voicewt_asr_backend_")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.project = self.root / "中文项目 with spaces"
        self.project.mkdir()
        write_json(self.project / "project.json", {"language": "中文", "speakers": [{"id": "speaker_one"}, {"id": "speaker_two"}]})
        self.gsv = self.root / "GSV with spaces"
        for name in ("webui.py", "runtime/python.exe", "runtime/ffmpeg.exe"):
            path = self.gsv / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture only")
        defaults = asr.default_models(self.gsv)
        fw = Path(defaults["model_path"])
        fw.mkdir(parents=True)
        for name in ("model.bin", "config.json", "tokenizer.json", "preprocessor_config.json", "vocabulary.json"):
            (fw / name).write_bytes(b"fixture only")
        for key in ("funasr_path", "vad_path", "punc_path"):
            path = Path(defaults[key])
            path.mkdir()
            (path / "model.pt").write_bytes(b"fixture only")
            (path / "config.yaml").write_bytes(b"model: Placeholder\nmodel_conf: {}\n")
            write_json(path / "configuration.json", {"file_path_metas": {"init_param": "model.pt", "config": "config.yaml"}})
        self.audio = self.root / "输入语音 with spaces.wav"
        self.audio.write_bytes(b"fixture is not real audio")
        self.task_dir = self.project / ".tasks/task_one"
        self.task_dir.mkdir(parents=True)
        self.items_path = self.task_dir / "items.json"
        write_json(self.items_path, asr.freeze_items([self.audio]))
        self.request = {"kind": "asr", "task_id": "task_one", "project_id": "project_one",
                        "project_path": str(self.project), "speaker_id": "speaker_one", "gsv_version": "v4",
                        "inputs": {"_managed_runtime": True, "gsv_root": str(self.gsv), "audio_dir": str(self.root), "items_path": str(self.items_path),
                                   "items_sha256": file_hash(self.items_path)},
                        "parameters": {"engine": "faster_whisper", "model_size": "large-v3",
                                       "language": "zh", "device": "cpu", "compute_type": "float32", "gpu_index": 0}}

    def check(self, **parameters):
        request = copy.deepcopy(self.request)
        request["parameters"].update(parameters)
        return asr.inspect_asr_request(request)

    def worker(self):
        events = []
        cancelled = threading.Event()
        def check_cancel():
            if cancelled.is_set():
                raise Cancelled("fixture cancellation")
        worker = SimpleNamespace(request=copy.deepcopy(self.request), task_dir=self.task_dir, task_id="task_one",
            cancelled=cancelled, stage="validation", check_cancel=check_cancel,
            emit=lambda kind, message="", progress=None, data=None: events.append((kind, message, progress, data)),
            log=lambda text, stream="stdout": events.append(("log", text, None, {"stream": stream})))
        return worker, events

    def run_stub(self, recognizer=None, decoder=None):
        worker, events = self.worker()
        resolved = self.check()["resolved"]
        def load_engine(value):
            value.update(actual_device="cpu", capabilities={"fixture_only": True})
            return object()
        with patch.object(asr, "load_engine", side_effect=load_engine), \
             patch.object(asr, "decode_audio", side_effect=decoder or (lambda *args: [0.1]*16)), \
             patch.object(asr, "recognize", side_effect=recognizer or (lambda *args: ("测试 文本", "zh"))):
            result = asr.execute_asr(worker, resolved, {})
        return result, events

    def test_offline_request_has_real_identity_and_paths(self):
        result = inspect_request(self.request)
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["resolved"]["engine"], "faster_whisper")
        self.assertIn("dataset\\annotations", result["resolved"]["annotation_dir"])

    def test_missing_faster_whisper_is_blocked_without_fallback(self):
        Path(asr.default_models(self.gsv)["model_path"]).joinpath("model.bin").unlink()
        result = self.check()
        self.assertFalse(result["ok"])
        self.assertEqual(result["resolved"]["engine"], "faster_whisper")
        self.assertTrue(any("model.bin" in error for error in result["errors"]))

    def test_missing_tokenizer_is_blocked_before_network_fallback(self):
        Path(asr.default_models(self.gsv)["model_path"]).joinpath("tokenizer.json").unlink()
        self.assertFalse(self.check()["ok"])

    def test_missing_preprocessor_and_vocabulary_are_blocked(self):
        model = Path(asr.default_models(self.gsv)["model_path"])
        (model / "preprocessor_config.json").unlink()
        (model / "vocabulary.json").unlink()
        errors = self.check()["errors"]
        self.assertTrue(any("preprocessor_config" in error for error in errors))
        self.assertTrue(any("词表" in error for error in errors))

    def test_funasr_zh_is_explicit_and_float32_only(self):
        self.assertTrue(self.check(engine="funasr", compute_type="float32")["ok"])
        self.assertFalse(self.check(engine="funasr", compute_type="float16")["ok"])
        self.assertFalse(self.check(engine="funasr", compute_type="int8")["ok"])

    def test_old_yue_branch_is_explicitly_blocked(self):
        errors = self.check(engine="funasr", language="yue")["errors"]
        self.assertTrue(any("UniASR" in error for error in errors))

    def test_model_requirements_cannot_install(self):
        (Path(asr.default_models(self.gsv)["vad_path"]) / "requirements.txt").write_text("fictional_dependency", encoding="utf-8")
        self.assertFalse(self.check(engine="funasr")["ok"])

    def test_metadata_path_escape_is_blocked(self):
        path = Path(asr.default_models(self.gsv)["funasr_path"])
        write_json(path / "configuration.json", {"file_path_metas": {"init_param": "../../../../outside.pt"}})
        self.assertFalse(self.check(engine="funasr")["ok"])

    def test_project_jp_is_mapped_to_ja(self):
        request = copy.deepcopy(self.request)
        request["parameters"]["language"] = "jp"
        self.assertEqual(asr.inspect_asr_request(request)["resolved"]["language"], "ja")

    def test_unsupported_cpu_fp16_is_not_silently_changed(self):
        result = self.check(device="cpu", compute_type="float16")
        self.assertFalse(result["ok"])
        self.assertEqual(result["resolved"]["compute_type"], "float16")

    def test_frozen_inventory_cannot_be_changed(self):
        self.items_path.write_text("{}", encoding="utf-8")
        self.assertFalse(self.check()["ok"])

    def test_missing_individual_file_is_partial_candidate_not_fatal(self):
        self.audio.unlink()
        result = self.check()
        self.assertTrue(result["ok"], result["errors"])
        self.assertTrue(result["samples"][0]["input_error"])

    def test_duplicate_input_paths_are_deduplicated_at_freeze(self):
        self.assertEqual(len(asr.freeze_items([self.audio, self.audio])["items"]), 1)

    def test_duplicate_frozen_item_ids_are_rejected(self):
        data = read_json(self.items_path)
        data["items"].append(dict(data["items"][0]))
        write_json(self.items_path, data)
        self.request["inputs"]["items_sha256"] = file_hash(self.items_path)
        self.assertFalse(self.check()["ok"])

    def test_preview_is_read_only_and_needs_no_inventory(self):
        request = copy.deepcopy(self.request)
        request["preview"] = True
        request["inputs"].pop("items_path")
        request["inputs"].pop("items_sha256")
        before = set(self.project.rglob("*"))
        self.assertTrue(asr.inspect_asr_request(request)["ok"])
        self.assertEqual(set(self.project.rglob("*")), before)

    def test_asr_cannot_resume_training_checkpoint(self):
        self.request["resume_from"] = str(self.task_dir)
        self.assertFalse(self.check()["ok"])

    def test_offline_guard_blocks_network_and_restores_socket(self):
        original = socket.create_connection
        with asr.offline_guard():
            with self.assertRaisesRegex(RuntimeError, "离线"):
                socket.create_connection(("example.invalid", 443))
        self.assertIs(socket.create_connection, original)

    def test_generated_list_uses_stable_speaker_id(self):
        result, events = self.run_stub()
        text = Path(result["list_path"]).read_text(encoding="utf-8")
        self.assertIn("|speaker_one|ZH|测试 文本", text)
        metadata = read_json(result["metadata_path"])
        self.assertEqual(metadata["stats"], {"total": 1, "processed": 1, "succeeded": 1, "failed": 0, "skipped": 0, "pending": 0})
        self.assertEqual(metadata["items"][0]["sha256"], file_hash(self.audio))
        self.assertEqual(result["outcome"], "succeeded")

    def test_audio_source_folder_is_persisted_from_task_snapshot(self):
        original = Path(self.request["inputs"]["audio_dir"]).resolve()
        unrelated = self.root / "用户当前改成的目录 B"
        unrelated.mkdir()
        # A later UI parameter draft is not the frozen task input directory.
        self.request["parameters"]["audio_dir"] = str(unrelated)
        result, _events = self.run_stub()
        metadata = read_json(result["metadata_path"])
        self.assertEqual(metadata["audio_dir"], str(original))
        self.assertNotEqual(metadata["audio_dir"], str(unrelated))

    def test_partial_failure_is_not_fatal_and_keeps_journal(self):
        second = self.root / "second.wav"
        second.write_bytes(b"fixture two")
        write_json(self.items_path, asr.freeze_items([self.audio, second]))
        self.request["inputs"]["items_sha256"] = file_hash(self.items_path)
        def recognize(model, audio, item, *args):
            if item["path"] == str(second):
                raise ValueError("fixture decoder failure")
            return "已成功", "zh"
        result, events = self.run_stub(recognizer=recognize)
        self.assertEqual(result["outcome"], "partial")
        self.assertTrue(result["validated"])
        self.assertEqual(result["stats"]["failed"], 1)
        self.assertFalse(any(event[0] == "error" for event in events))
        self.assertEqual(len(Path(result["metadata_path"]).with_name("journal.jsonl").read_text(encoding="utf-8").splitlines()), 2)
        self.assertEqual(len(Path(result["list_path"]).read_text(encoding="utf-8").splitlines()), 1)

    def test_all_failed_leaves_metadata_without_validated_list(self):
        with self.assertRaisesRegex(ValueError, "全部音频"):
            self.run_stub(recognizer=lambda *args: ("", "zh"))
        metadata_path = Path(self.check()["resolved"]["annotation_dir"]) / "metadata.json"
        data = read_json(metadata_path)
        self.assertFalse(data["validated"])
        self.assertEqual(data["stats"]["failed"], 1)
        self.assertFalse(metadata_path.with_name("annotations.list").exists())

    def test_no_existing_output_is_overwritten(self):
        self.run_stub()
        with self.assertRaisesRegex(ValueError, "拒绝覆盖"):
            self.run_stub()

    def test_unsafe_text_and_language_do_not_enter_gsv_list(self):
        item = {"path": str(self.audio), "text": "含|分隔符", "language": "zh"}
        with self.assertRaises(ValueError):
            asr.annotation_line(item, "speaker_one")
        item.update(text="hello", language="fr")
        with self.assertRaises(ValueError):
            asr.annotation_line(item, "speaker_one")

    def test_explicit_whisper_zh_does_not_call_funasr(self):
        calls = []
        model = SimpleNamespace(transcribe=lambda *args, **kwargs: (
            [SimpleNamespace(text="中文结果")], SimpleNamespace(language="zh")))
        worker, events = self.worker()
        text, language = asr.recognize(model, [], {"item_id": "one"},
            {"engine": "faster_whisper", "language": "zh"}, worker)
        self.assertEqual((text, language), ("中文结果", "zh"))

    def test_unsupported_files_are_visible_and_skipped(self):
        unsupported = self.root / "readme.txt"
        unsupported.write_text("fixture unsupported", encoding="utf-8")
        write_json(self.items_path, asr.freeze_items([self.audio, unsupported]))
        self.request["inputs"]["items_sha256"] = file_hash(self.items_path)
        result, events = self.run_stub()
        self.assertEqual(result["stats"]["skipped"], 1)
        self.assertEqual(result["outcome"], "succeeded")
        metadata = read_json(result["metadata_path"])
        self.assertEqual(metadata["items"][1]["status"], "skipped")
        self.assertEqual(len(metadata["items"]), 2)

    def test_zero_byte_audio_is_a_per_file_error(self):
        self.audio.write_bytes(b"")
        write_json(self.items_path, asr.freeze_items([self.audio]))
        self.request["inputs"]["items_sha256"] = file_hash(self.items_path)
        result = self.check()
        self.assertTrue(result["ok"], result["errors"])
        self.assertIn("为空", result["samples"][0]["input_error"])

    def test_auto_keeps_actual_language_independent_of_project(self):
        self.request["parameters"]["language"] = "auto"
        result, _ = self.run_stub(recognizer=lambda *args: ("English", "en"))
        item = read_json(result["metadata_path"])["items"][0]
        self.assertEqual((item["status"], item["language"]), ("succeeded", "en"))

    def test_explicit_dataset_language_is_enforced_not_project_language(self):
        self.request["parameters"]["language"] = "ja"
        self.assertEqual(self.check()["resolved"]["expected_language"], "ja")
        with self.assertRaisesRegex(ValueError, "全部音频"):
            self.run_stub(recognizer=lambda *args: ("English", "en"))
        metadata_path = Path(self.check()["resolved"]["annotation_dir"]) / "metadata.json"
        failed = read_json(metadata_path)["items"][0]
        self.assertIn("与请求打标语种", failed["error"])
        self.assertEqual(failed["language"], "en")
        self.assertEqual(failed["text"], "English")

    def test_cancellation_keeps_pending_journal_without_success(self):
        worker, events = self.worker()
        resolved = self.check()["resolved"]
        def load(value):
            value.update(actual_device="cpu", capabilities={})
            worker.cancelled.set()
            return object()
        with patch.object(asr, "load_engine", side_effect=load):
            with self.assertRaises(Cancelled):
                asr.execute_asr(worker, resolved, {})
        metadata = read_json(Path(resolved["annotation_dir"]) / "metadata.json")
        self.assertEqual(metadata["outcome"], "cancelled")
        self.assertFalse(metadata["validated"])
        self.assertEqual(metadata["stats"]["pending"], 1)

    def test_frozen_training_list_preserves_managed_partial_guard(self):
        from voicepack_backend.annotations import AnnotationError
        request = copy.deepcopy(self.request)
        request["kind"] = "dataset_1a"
        source = self.project / "speakers/speaker_one/dataset/annotations/old/annotations.list"
        request["inputs"].update(source_list_path=str(source), list_path=str(self.task_dir / "input.list"))
        (self.task_dir / "input.list").write_text("audio.wav|speaker_one|ja|確認。\n", encoding="utf-8")
        with patch("voicepack_backend.annotations.validate_managed_list", side_effect=AnnotationError("partial not confirmed")) as guard:
            result = inspect_request(request)
        self.assertFalse(result["ok"])
        self.assertIn("partial not confirmed", result["errors"])
        guard.assert_called_once_with(str(self.project), "speaker_one", str(source), "project_one")

    def test_funasr_loads_all_three_local_models_without_checking_for_updates(self):
        class AutoModel:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
                self.model, self.vad_model, self.punc_model = object(), object(), object()

            def generate(self, **kwargs):
                raise AssertionError("loading must not start recognition")

        omega = SimpleNamespace(load=lambda _: {"model": "fixture"}, to_container=lambda cfg, resolve: cfg)
        auto = SimpleNamespace(auto_model=SimpleNamespace())
        utils = SimpleNamespace(install_model_requirements=SimpleNamespace())
        sdk = SimpleNamespace(AutoModel=AutoModel, auto=auto, utils=utils)
        modules = {"funasr": sdk, "funasr.auto": auto, "funasr.auto.auto_model": auto.auto_model,
                   "funasr.utils": utils, "funasr.utils.install_model_requirements": utils.install_model_requirements,
                   "torch": SimpleNamespace(), "omegaconf": SimpleNamespace(OmegaConf=omega)}
        for version in ("1.0.27", "1.3.22"):
            resolved = self.check(engine="funasr", compute_type="float32")["resolved"]
            caps = {"funasr": version, "compute_types_cpu": ["float32"], "_dll_handles": []}
            with self.subTest(version=version), patch.dict("sys.modules", modules), \
                    patch.object(asr, "asr_capabilities", return_value=caps), \
                    patch.object(asr, "_strict_funasr_load") as strict:
                model = asr.load_engine(resolved)
                self.assertTrue(model.kwargs["disable_update"])
                for cfg in (model.kwargs, model.kwargs["vad_kwargs"], model.kwargs["punc_kwargs"]):
                    self.assertIn("model_conf", cfg)
                    self.assertNotIn("init_param", cfg)
                self.assertEqual([call.args for call in strict.call_args_list], [
                    (component, str(Path(resolved[key]) / "model.pt"))
                    for component, key in ((model.model, "model_path"), (model.vad_model, "vad_path"),
                                           (model.punc_model, "punc_path"))])

    def test_funasr_probes_use_the_same_engine_contract_as_recognition(self):
        from voicepack_backend.local_gsv_probe import _check_funasr_interface

        registry = dict.fromkeys(("Paraformer", "FsmnVADStreaming", "CTTransformer"))
        sdk = SimpleNamespace(AutoModel=SimpleNamespace(generate=lambda: None))
        register = SimpleNamespace(tables=SimpleNamespace(model_classes=registry))
        with patch.dict("sys.modules", {"funasr": sdk, "funasr.register": register}), \
                patch("importlib.metadata.version", return_value="1.3.22"):
            _check_funasr_interface()
            del registry["CTTransformer"]
            with self.assertRaisesRegex(ValueError, "CTTransformer"):
                _check_funasr_interface()
            sdk.AutoModel.generate = None
            with self.assertRaisesRegex(ValueError, "1.3.22.*generate"):
                _check_funasr_interface()

    def test_funasr_auto_model_does_not_receive_duplicate_key_cfg(self):
        calls = []
        def generate(**kwargs):
            calls.append(kwargs)
            self.assertNotIn("key", kwargs)
            return [{"text": "真实SDK字段契约"}]
        model = SimpleNamespace(generate=generate)
        worker, events = self.worker()
        result = asr.recognize(model, [0.1], {"item_id": "stable_one"}, {"engine": "funasr"}, worker)
        self.assertEqual(result, ("真实SDK字段契约", "zh"))
        self.assertEqual(calls[0]["fs"], 16000)

    def test_bert_fast_tokenizer_does_not_require_unused_vocab_txt(self):
        from voicepack_backend.preflight import _model_directory
        directory = self.root / "local fast BERT"
        directory.mkdir()
        for name in ("config.json", "tokenizer.json", "pytorch_model.bin"):
            (directory / name).write_bytes(b"fixture only")
        errors = []
        _model_directory(str(directory), "BERT", errors)
        self.assertEqual(errors, [])
        (directory / "tokenizer.json").unlink()
        _model_directory(str(directory), "BERT", errors)
        self.assertTrue(any("tokenizer" in error for error in errors))

    def test_preview_reports_empty_and_missing_audio_folders(self):
        request = copy.deepcopy(self.request)
        request["preview"] = True
        request["inputs"].pop("items_path")
        empty = self.root / "empty audio folder"
        empty.mkdir()
        request["inputs"]["audio_dir"] = str(empty)
        result = asr.inspect_asr_request(request)
        self.assertFalse(result["ok"])
        self.assertTrue(any("没有支持" in error for error in result["errors"]))
        request["inputs"]["audio_dir"] = str(empty / "missing")
        self.assertFalse(asr.inspect_asr_request(request)["ok"])

    @unittest.skipUnless(os.name == "nt" and get_tool_paths().runtime_python.is_file(),
                         "requires the real audited Windows GSV runtime")
    def test_real_stdin_reader_does_not_deadlock_numpy_scipy_dlls(self):
        """No models loaded: reproduce the genuine pipe + DLL initialization."""
        from voicepack_ui.win_job import WindowsJob
        runtime = str(get_tool_paths().runtime_python)
        app_root = Path(__file__).resolve().parent.parent
        source = """
import sys, threading, queue
sys.path.insert(0, sys.argv[1])
from voicepack_backend.worker import Worker
worker=Worker.__new__(Worker)
worker.cancelled=threading.Event()
worker.commands=queue.Queue()
threading.Thread(target=worker.command_reader,daemon=True).start()
assert worker.commands.get(timeout=5)=='start'
import numpy
import scipy.special
print('DLL_IMPORT_COMPLETE',flush=True)
assert worker.commands.get(timeout=5)=='cancel'
assert worker.cancelled.is_set()
print('CANCEL_RECEIVED',flush=True)
"""
        process = subprocess.Popen([runtime, "-I", "-B", "-X", "utf8", "-u", "-c", source, str(app_root)],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   cwd=str(self.task_dir))
        job = WindowsJob()
        messages = queue.Queue()
        readers = []
        def reader(stream, name):
            for line in stream:
                messages.put((name, line.decode("utf-8", "replace").strip()))
        try:
            job.assign(process.pid)
            for name in ("stdout", "stderr"):
                thread = threading.Thread(target=reader, args=(getattr(process, name), name), daemon=True)
                thread.start()
                readers.append(thread)
            process.stdin.write(b'{"command":"start"}\n')
            process.stdin.flush()
            lines = []
            deadline = time.monotonic() + 20
            ready = False
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    stream, line = messages.get(timeout=.05)
                    lines.append(line)
                    if line == "DLL_IMPORT_COMPLETE":
                        ready = True
                        payload = '{"command":"cancel","note":"中文"}\n'.encode("utf-8")
                        process.stdin.write(payload[:len(payload)//2])
                        process.stdin.flush()
                        process.stdin.write(payload[len(payload)//2:])
                        process.stdin.flush()
                except queue.Empty:
                    pass
            self.assertTrue(ready, "DLL import stalled while IPC stayed open: " + repr(lines))
            self.assertEqual(process.wait(timeout=3), 0, repr(lines))
            for thread in readers:
                thread.join(timeout=2)
            while not messages.empty():
                lines.append(messages.get()[1])
            self.assertIn("CANCEL_RECEIVED", lines)
        finally:
            if process.poll() is None:
                job.terminate(2)
                process.wait(timeout=3)
            job.close()
            for stream in (process.stdin, process.stdout, process.stderr):
                stream.close()


if __name__ == "__main__":
    unittest.main()
