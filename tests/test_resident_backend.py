"""Resident contract/cache tests. No model imports and no simulated GPU claims."""
import copy
import io
import json
import tempfile
import unittest
import zipfile
import zipimport
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from voicepack_backend.inference import inference_inputs
from voicepack_backend.resident_inference import (InferenceEngine, SessionRebuildRequired,
    empty_prompt_cache, normalized_prompt, reference_identity)
from voicepack_backend.resident_worker import SessionHost
from voicepack_backend.resident_environment import ResidentEnvironment, ResidentEnvironmentChanged
from voicepack_backend.storage import file_hash, write_json


class ResidentCacheTests(unittest.TestCase):
    def test_legacy_sovits_config_only_adapts_empty_hparams_constructors(self):
        import pickle
        import pickletools
        from voicepack_backend.resident_inference import _ExternalSoVITSConfig, _legacy_hparams

        config = _ExternalSoVITSConfig()
        config.train = _ExternalSoVITSConfig()
        config.train.pretrained_s2G = "s2Gv4.pth"
        with patch.dict("sys.modules", {"utils": SimpleNamespace(HParams=_ExternalSoVITSConfig)}):
            data = pickle.dumps({"config": config}, protocol=2)
        ops = [(op.name, arg) for op, arg, _ in pickletools.genops(_legacy_hparams(data))]
        self.assertEqual([a for op, a in ops if op == "GLOBAL"], ["collections OrderedDict"])
        self.assertEqual(ops.count(("REDUCE", None)), 2)
        self.assertIn(("BINUNICODE", "s2Gv4.pth"), ops)
        plain = pickle.dumps({"label": "cutils\nHParams\n"}, protocol=2)
        self.assertEqual(_legacy_hparams(plain), plain)
        with self.assertRaisesRegex(ValueError, "构造参数"):
            _legacy_hparams(data.replace(b")\x81", b"N\x81", 1))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="resident 中文 空格 ")
        self.root = Path(self.temp.name)
        self.paths = [self.root / value for value in ("reference.wav", "one.wav", "two.wav")]
        for index, path in enumerate(self.paths):
            path.write_bytes(bytes([index + 1]) * 20)
        self.item = {"ref_audio_path": str(self.paths[0]), "aux_ref_audio_paths": [str(p) for p in self.paths[1:]],
                     "prompt_text": "准确文本", "prompt_lang": "zh", "text_lang": "zh", "text": "真实目标"}

    def tearDown(self):
        self.temp.cleanup()

    def key(self, item=None, pair="pair"):
        return reference_identity(item or self.item, pair, "frontend", {"uuid": "test"}, {"。", ".", "!"})

    def test_cache_content_order_language_model_identity(self):
        key = self.key()
        self.assertNotEqual(key, self.key(dict(self.item, prompt_lang="ja")))
        self.assertNotEqual(key, self.key(dict(self.item, aux_ref_audio_paths=list(reversed(self.item["aux_ref_audio_paths"])))))
        self.assertNotEqual(key, self.key(pair="new-pair"))
        self.paths[0].write_bytes(b"changed at same path")
        self.assertNotEqual(key, self.key())

    def test_reference_identity_reuses_checked_hashes_without_reopening_files(self):
        from voicepack_backend.storage import file_hash

        expected = self.key()
        audio = file_hash(self.paths[0])
        auxiliary = {str(path): file_hash(path) for path in self.paths[1:]}
        with patch("voicepack_backend.resident_inference.file_hash", side_effect=AssertionError("reread")):
            actual = reference_identity(self.item, "pair", "frontend", {"uuid": "test"}, {chr(12290), ".", "!"},
                                        audio_sha256=audio, auxiliary_sha256=auxiliary)
        self.assertEqual(actual, expected)

    def test_copy_path_same_content_hits_and_rebinds_request_paths(self):
        runtime = InferenceEngine({"overlay": str(self.root)}, self.root / "work")
        runtime.module = SimpleNamespace(splits={"。", "."})
        runtime.pair_key, runtime.compatibility_key = "pair", "frontend"
        calls = []
        class FakeEngine:
            prompt_cache = empty_prompt_cache()
            def set_ref_audio(self, value):
                calls.append(("ref", value)); self.prompt_cache.update(ref_audio_path=value, refer_spec=["main"])
            def _get_ref_spec(self, value):
                calls.append(("aux", value)); return value
        runtime.engine = FakeEngine()
        runtime.engine.text_preprocessor = SimpleNamespace(segment_and_extract_feature_for_text=lambda *args: ([1], "tensor", "normalized"))
        resolved = {"items": [dict(self.item, text_lang="en")], "resolved_device": {"uuid": "test"}}
        with patch("voicepack_backend.resident_inference.importlib.import_module"):
            runtime._warm_reference(resolved, {"gsv_version": "v5turbo"})
        self.assertFalse(runtime.reference_cache_hit)
        old_calls = len(calls)
        copied = []
        for path in self.paths:
            target = self.root / ("new " + path.name); target.write_bytes(path.read_bytes()); copied.append(str(target))
        resolved["items"][0].update(ref_audio_path=copied[0], aux_ref_audio_paths=copied[1:])
        with patch("voicepack_backend.resident_inference.importlib.import_module"):
            runtime._warm_reference(resolved, {"gsv_version": "v5turbo"})
        self.assertTrue(runtime.reference_cache_hit)
        self.assertEqual(len(calls), old_calls)
        self.assertEqual(runtime.engine.prompt_cache["ref_audio_path"], copied[0])
        self.assertEqual(runtime.engine.prompt_cache["aux_ref_audio_paths"], copied[1:])
        self.assertEqual(runtime.counts["reference_audio"], 1)

    def test_prompt_uses_actual_official_punctuation_and_warm_allows_empty_target_only(self):
        self.assertEqual(normalized_prompt(self.item, {"。", "."}), "准确文本。")
        self.assertEqual(normalized_prompt(dict(self.item, prompt_lang="en"), {"。", "."}), "准确文本.")
        params = dict(text="", prompt_text="真实参考", prompt_lang="zh")
        with self.assertRaises(ValueError):
            inference_inputs(params, "r.wav", "v5turbo")
        warm = inference_inputs(params, "r.wav", "v5turbo", warmup=True)
        self.assertEqual(warm["text"], "")
        self.assertEqual(warm["prompt_text"], "真实参考")

    def test_legacy_text_free_warm_does_not_extract_reference_text_features(self):
        """The ordinary no-prompt semantic path survives resident prewarming."""
        params = dict(text="真实目标", prompt_text="保存但不参与生成的文本", prompt_lang="zh", ref_text_free=True)
        item = inference_inputs(params, str(self.paths[0]), "v2")
        self.assertEqual(item["prompt_text"], "")
        runtime = InferenceEngine({"overlay": str(self.root)}, self.root / "work")
        runtime.module = SimpleNamespace(splits={"。", "."})
        runtime.pair_key, runtime.compatibility_key = "pair", "frontend"
        calls = []
        class FakeEngine:
            prompt_cache = empty_prompt_cache()
            def set_ref_audio(self, value):
                calls.append("audio")
                self.prompt_cache.update(ref_audio_path=value, refer_spec=["main"])
            def _get_ref_spec(self, value):
                return value
        runtime.engine = FakeEngine()
        runtime.engine.text_preprocessor = SimpleNamespace(segment_and_extract_feature_for_text=lambda *args: self.fail("text-free mode extracted prompt text"))
        with patch("voicepack_backend.resident_inference.importlib.import_module"):
            runtime._warm_reference({"items": [item], "resolved_device": {"uuid": "test"}}, {"gsv_version": "v2"})
        self.assertEqual(calls, ["audio"])
        self.assertIsNone(runtime.engine.prompt_cache["prompt_text"])
        self.assertEqual(runtime.counts["reference_text"], 0)
        with self.assertRaisesRegex(ValueError, "不支持无参考文本模式"):
            inference_inputs(params, str(self.paths[0]), "v5turbo", warmup=True)

    def test_pair_switch_failure_poisons_engine_and_does_not_reuse_half_pair(self):
        runtime = InferenceEngine({"overlay": str(self.root)}, self.root / "work")
        runtime.module = SimpleNamespace()
        runtime.engine = SimpleNamespace(init_t2s_weights=lambda value: None,
            init_vits_weights=lambda value: (_ for _ in ()).throw(RuntimeError("failed midway")))
        runtime.compatibility_key, runtime.pair_key = "same", "old"
        resolved = {"sovits": {"path": "s.pth"}, "gpt": {"path": "g.ckpt"}, "model_source": "finetuned"}
        checkpoint = SimpleNamespace(get_sovits_version_from_path_fast=lambda value: (None, "v5turbo", True))
        with patch.dict("sys.modules", {"process_ckpt": checkpoint}), patch.object(runtime, "_keys", return_value=("same", "new", {})), patch.object(runtime, "_config"):
            with self.assertRaisesRegex(RuntimeError, "failed midway"):
                runtime.acquire(resolved, {"gsv_version": "v5turbo"}, lambda *a, **k: None)
        self.assertFalse(runtime.healthy)
        with self.assertRaisesRegex(RuntimeError, "已失效"):
            runtime.acquire(resolved, {"gsv_version": "v5turbo"}, lambda *a, **k: None)

    def test_model_only_warmup_defers_reference_features_until_generation(self):
        runtime = InferenceEngine({"overlay": str(self.root)}, self.root / "work")
        runtime.module = SimpleNamespace()
        runtime.engine = SimpleNamespace()
        runtime.compatibility_key, runtime.pair_key = "same", "pair"
        resolved = {"sovits": {"path": "s.pth"}, "model_source": "finetuned"}
        request = {"gsv_version": "v4"}
        checkpoint = SimpleNamespace(get_sovits_version_from_path_fast=lambda _: (None, "v4", False))
        with (patch.dict("sys.modules", {"process_ckpt": checkpoint}),
              patch.object(runtime, "_keys", return_value=("same", "pair", {})),
              patch.object(runtime, "_verify_engine"),
              patch.object(runtime, "_commit_model_files"),
              patch.object(runtime, "_warm_reference") as prepare):
            self.assertIs(runtime.acquire(resolved, request, lambda *a, **k: None,
                                          prepare_reference=False), runtime.engine)
            prepare.assert_not_called()
            self.assertEqual(runtime.timings["reference_prepare_seconds"], 0.)
            self.assertIsNone(runtime.reference_key)
            self.assertIs(runtime.acquire(resolved, request, lambda *a, **k: None), runtime.engine)
            prepare.assert_called_once_with(resolved, request)

    def test_incompatible_identity_requires_rebuild_before_model_method(self):
        runtime = InferenceEngine({"overlay": str(self.root)}, self.root / "work")
        runtime.engine = SimpleNamespace()
        runtime.compatibility_key = "old-device"
        with patch.object(runtime, "_keys", return_value=("new-device", "pair", {})):
            with self.assertRaises(SessionRebuildRequired):
                runtime.acquire({}, {}, lambda *a, **k: None)

    def test_cold_parallel_model_evidence_rejects_replaced_weight(self):
        runtime = InferenceEngine({"overlay": str(self.root)}, self.root / "work")
        resolved = {"gpt": {"path": str(self.paths[0]), "sha256": file_hash(self.paths[0])},
                    "sovits": {"path": str(self.paths[1]), "sha256": file_hash(self.paths[1])},
                    "dependencies": []}
        verified = InferenceEngine.verify_cold_model_files(resolved, lambda: None)
        runtime._prepare_model_files(resolved, verified)
        self.assertEqual(len(runtime._candidate_model_files), 2)
        self.paths[0].write_bytes(b"replacement weights")
        with self.assertRaises((SessionRebuildRequired, ValueError)):
            runtime._prepare_model_files(resolved, verified)
        self.assertIsNone(runtime._candidate_model_files)

    def test_actual_loaded_pair_paths_checked_before_ready(self):
        runtime = InferenceEngine({"overlay": str(self.root)}, self.root / "work")
        runtime.engine = SimpleNamespace(configs=SimpleNamespace(device="cuda:0", version="v5turbo", is_half=True,
            t2s_weights_path=str(self.root / "wrong.ckpt"), vits_weights_path=str(self.root / "s.pth")))
        resolved = {"resolved_device": {"logical_device": "cuda:0"}, "is_half": True,
            "gpt": {"path": str(self.root / "g.ckpt")}, "sovits": {"path": str(self.root / "s.pth")}}
        with patch("voicepack_backend.training_evidence.assert_execution_device"):
            with self.assertRaisesRegex(ValueError, "完整模型配对"):
                runtime._verify_engine(resolved, {"gsv_version": "v5turbo"})

    def test_finite_scan_explicitly_only_requested_after_model_load(self):
        runtime = InferenceEngine({"overlay": str(self.root)}, self.root / "work")
        tensor = SimpleNamespace(detach=lambda: "detached-real-model-in-production")
        runtime.engine = SimpleNamespace(configs=SimpleNamespace(device="cuda:0", version="v5turbo", is_half=True,
            t2s_weights_path=str(self.root / "g.ckpt"), vits_weights_path=str(self.root / "s.pth")),
            t2s_model=SimpleNamespace(parameters=lambda: [tensor], buffers=lambda: []))
        resolved = {"resolved_device": {"logical_device": "cuda:0"}, "is_half": True,
            "gpt": {"path": str(self.root / "g.ckpt")}, "sovits": {"path": str(self.root / "s.pth")}}
        with patch("voicepack_backend.training_evidence.assert_execution_device"), patch.object(runtime, "_record"), patch("voicepack_backend.training_evidence.assert_finite_tree") as finite:
            runtime._verify_engine(resolved, {"gsv_version": "v5turbo"})
            finite.assert_not_called()
            runtime._verify_engine(resolved, {"gsv_version": "v5turbo"}, verify_finite=True)
            self.assertEqual(finite.call_count, 1)


class ResidentProtocolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="session protocol ")
        self.root = Path(self.temp.name)
        self.config = self.root / "config.json"
        write_json(self.config, {"session_id": "s", "session_generation": 3, "session_dir": str(self.root)})
        self.host = SessionHost(self.config)
        self.host.protocol_stream = io.StringIO()

    def tearDown(self):
        self.host.log_handle.close(); self.host.events_handle.close()
        self.temp.cleanup()

    def test_old_generation_rejected_and_wrong_request_cannot_cancel(self):
        self.host.receive_command({"command": "execute", "session_id": "s", "session_generation": 2})
        self.assertTrue(self.host.commands.empty())
        self.host.context, self.host.request_id = SimpleNamespace(), "r-current"
        self.host.receive_command({"command": "cancel", "session_id": "s", "session_generation": 3, "request_id": "r-old"})
        self.assertFalse(self.host.cancelled.is_set())
        self.host.receive_command({"command": "cancel", "session_id": "s", "session_generation": 3, "request_id": "r-current"})
        self.assertTrue(self.host.cancelled.is_set())

    def test_warmup_has_no_task_result_or_generated_audio(self):
        path = self.root / "warmups" / "r" / "request.json"
        reference = self.root / "source.wav"
        reference.write_bytes(b"test-only audio freeze")
        write_json(path, {"kind": "inference", "task_id": "", "project_path": str(self.root), "project_id": "project",
                          "speaker_id": "speaker", "gsv_version": "v5turbo", "inputs": {"ref_audio_path": str(reference)},
                          "parameters": {}})
        calls = []
        engine = SimpleNamespace(acquire=lambda *a, **kw: calls.append(("warm", kw)),
            end_request=lambda: calls.append("clear"),
            info=lambda: {"engine_id": "fake-only-test", "healthy": True})
        def initialized(resolved):
            self.host.engine = engine
        expected = file_hash(reference)
        resolved = {"gpt": {"path": str(reference), "sha256": expected},
                    "sovits": {"path": str(reference), "sha256": expected}, "dependencies": []}
        with patch("voicepack_backend.resident_worker.validate_request_relocation"), patch("voicepack_backend.resident_worker.preflight_inference", return_value={"ok": True, "resolved": resolved}), patch.object(self.host, "_initialize", side_effect=initialized), patch.object(self.host, "_capture_environment"):
            self.assertTrue(self.host.operation({"command": "warmup", "request_id": "r", "request_path": str(path)}))
        events = [json.loads(line) for line in self.host.protocol_stream.getvalue().splitlines()]
        kind, arguments = calls[0]
        self.assertEqual(kind, "warm")
        self.assertIs(arguments["prepare_reference"], False)
        self.assertEqual([row["digest"] for row in arguments["cold_verified"].values()], [expected])
        self.assertEqual(calls[1:], ["clear"])
        self.assertFalse(any(event["kind"] == "result" for event in events))
        self.assertTrue(all(not event["task_id"] for event in events))
        done = events[-1]
        self.assertEqual(done["kind"], "request_done")
        self.assertTrue(done["data"]["cleanup_complete"])
        self.assertFalse((self.root / "speakers").exists())

    def test_resource_change_marks_engine_unhealthy_before_any_reuse(self):
        engine = SimpleNamespace(healthy=True, reference_key="old-features", end_request=lambda: None)
        engine.info = lambda: {"healthy": engine.healthy}
        self.host.engine = engine
        self.host.environment_identity = SimpleNamespace(verify=lambda: (_ for _ in ()).throw(ResidentEnvironmentChanged("resource replaced")))
        context = SimpleNamespace(task_id="", log_handle=None)
        with patch.object(self.host, "_context", return_value=context), patch.object(self.host, "_initialize", side_effect=AssertionError("reused old environment")):
            healthy = self.host.operation({"command": "warmup", "request_id": "next", "request_path": str(self.root / "request.json")})
        self.assertFalse(healthy)
        self.assertFalse(engine.healthy)
        self.assertIsNone(engine.reference_key)
        done = json.loads(self.host.protocol_stream.getvalue().splitlines()[-1])
        self.assertEqual(done["kind"], "request_done")
        self.assertTrue(done["data"]["cleanup_complete"])
        self.assertFalse(done["data"]["healthy"])


class ResidentEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="resident environment ")
        self.root = Path(self.temp.name)
        self.resource = self.root / "g2pW.onnx"
        self.module = self.root / "loaded.py"
        self.library = self.root / "loaded.dll"
        for path in (self.resource, self.module, self.library):
            path.write_bytes(b"actual test fixture bytes")
        self.environment = ResidentEnvironment(self.root, self.root, self.root, self.root)
        self.resources = {self.resource}
        self.loaded = {self.module, self.library}
        self.resource_patch = patch.object(self.environment, "_resource_files", side_effect=lambda: set(self.resources))
        self.loaded_patch = patch.object(self.environment, "_loaded_files", side_effect=lambda: set(self.loaded))
        self.resource_patch.start(); self.loaded_patch.start()

    def tearDown(self):
        self.resource_patch.stop(); self.loaded_patch.stop()
        self.temp.cleanup()

    def test_unchanged_warm_request_uses_stat_gate_without_rehash(self):
        first = self.environment.capture()
        with patch("voicepack_backend.resident_environment.file_hash", side_effect=AssertionError("unexpected warm hash")):
            self.environment.verify()
            second = self.environment.capture()
        self.assertEqual(first["fingerprint"], second["fingerprint"])
        self.assertEqual(second["file_count"], 3)

    def test_language_resource_deleted_or_rewritten_rejects_old_cache(self):
        self.environment.capture()
        self.resource.unlink()
        with self.assertRaises(ResidentEnvironmentChanged):
            self.environment.verify()
        self.resource.write_bytes(b"changed resource bytes")
        with self.assertRaises(ResidentEnvironmentChanged):
            self.environment.verify()

    def test_loaded_module_or_dll_change_invalidates_session(self):
        self.environment.capture()
        for path in (self.module, self.library):
            original = path.read_bytes()
            path.write_bytes(original + b"updated")
            with self.assertRaisesRegex(ResidentEnvironmentChanged, "必须重建会话"):
                self.environment.verify()
            path.write_bytes(original)
            # A touch is also conservatively an invalidation, even if bytes are
            # restored. This test starts a new manifest before the next case.
            self.environment.files = {}; self.environment.capture()

    def test_new_language_resource_invalidates_resource_set(self):
        self.environment.capture()
        added = self.root / "new dictionary.json"; added.write_text("{}")
        self.resources.add(added)
        with self.assertRaisesRegex(ResidentEnvironmentChanged, "资源集合"):
            self.environment.verify()

    def test_new_loaded_module_is_captured_once_with_separate_identity(self):
        first = self.environment.capture()
        added = self.root / "new imported.py"; added.write_text("# module test")
        self.loaded.add(added)
        second = self.environment.capture()
        self.assertNotEqual(first["fingerprint"], second["fingerprint"])
        self.assertEqual(second["file_count"], 4)

    def test_embedded_stdlib_member_tracks_archive_bytes(self):
        self.loaded_patch.stop()
        archive = self.root / "python312.zip"; archive.write_bytes(b"test archive identity")
        member = SimpleNamespace(__file__=str(archive / "stdlib_member.py"))
        with patch.dict("sys.modules", {"resident_fake_zip_import": member}), patch("voicepack_backend.portable_runtime.native_library_paths", return_value=[]):
            found = self.environment._loaded_files()
        self.assertIn(archive, found)
        self.assertNotIn(archive / "stdlib_member.py", found)
        self.loaded_patch.start()

    def test_zipimport_tracks_actual_loader_archive_without_extension_rule(self):
        self.loaded_patch.stop()
        try:
            for extension in ("zip", "egg", "bundle"):
                with self.subTest(extension=extension):
                    archive = self.root / ("imported." + extension)
                    with zipfile.ZipFile(archive, "w") as zipped:
                        zipped.writestr("module.py", "value = 1\n")
                    loader = zipimport.zipimporter(str(archive))
                    member = SimpleNamespace(__file__=str(archive / "module.py"),
                        __spec__=SimpleNamespace(loader=loader), __loader__=loader)
                    with patch.dict("sys.modules", {"resident_archive_import": member}), patch("voicepack_backend.portable_runtime.native_library_paths", return_value=[]):
                        found = self.environment._loaded_files()
                    self.assertIn(archive, found)
                    self.assertNotIn(archive / "module.py", found)
        finally:
            self.loaded_patch.start()

    def test_loader_archive_fallback_and_directory_egg_keep_source_identity(self):
        self.loaded_patch.stop()
        try:
            archive = self.root / "fallback.egg"
            with zipfile.ZipFile(archive, "w") as zipped:
                zipped.writestr("module.py", "value = 1\n")
            member = SimpleNamespace(__file__=str(archive / "module.py"),
                __spec__=SimpleNamespace(loader=None), __loader__=zipimport.zipimporter(str(archive)))
            directory = self.root / "directory.egg"; directory.mkdir()
            source = directory / "module.py"; source.write_text("value = 1\n")
            ordinary = SimpleNamespace(__file__=str(source), __loader__=SimpleNamespace(archive=str(directory)))
            with patch.dict("sys.modules", {"resident_archive_import": member, "resident_directory_import": ordinary}), patch("voicepack_backend.portable_runtime.native_library_paths", return_value=[]):
                found = self.environment._loaded_files()
            self.assertIn(archive, found)
            self.assertIn(source, found)
            self.assertNotIn(directory, found)
        finally:
            self.loaded_patch.start()

    def test_imported_archive_change_or_missing_rejects_cached_identity(self):
        archive = self.root / "imported.egg"
        with zipfile.ZipFile(archive, "w") as zipped:
            zipped.writestr("module.py", "value = 1\n")
        self.loaded = {archive}
        self.environment.capture()
        archive.write_bytes(archive.read_bytes() + b"new archive bytes")
        with self.assertRaises(ResidentEnvironmentChanged):
            self.environment.verify()
        archive.unlink()
        with self.assertRaises(ResidentEnvironmentChanged):
            self.environment.verify()

    def test_missing_loader_archive_and_ordinary_source_fail_closed(self):
        self.loaded_patch.stop()
        try:
            archive = self.root / "missing.egg"
            missing = self.root / "missing_source.py"
            member = SimpleNamespace(__file__=str(archive / "module.py"),
                __spec__=SimpleNamespace(loader=SimpleNamespace(archive=str(archive))))
            ordinary = SimpleNamespace(__file__=str(missing))
            with patch.dict("sys.modules", {"resident_archive_import": member, "resident_source_import": ordinary}), patch("voicepack_backend.portable_runtime.native_library_paths", return_value=[]):
                found = self.environment._loaded_files()
            self.assertIn(archive, found)
            self.assertIn(missing, found)
            with patch.object(self.environment, "_loaded_files", return_value={archive}):
                with self.assertRaises(ResidentEnvironmentChanged):
                    self.environment.capture()
            with patch.object(self.environment, "_loaded_files", return_value={missing}):
                with self.assertRaises(ResidentEnvironmentChanged):
                    self.environment.capture()
        finally:
            self.loaded_patch.start()

    def test_frozen_stdlib_tracks_python_binary_not_virtual_source(self):
        import sys
        self.loaded_patch.stop()
        binary = self.root / ("python%s%s.dll" % sys.version_info[:2]); binary.write_bytes(b"frozen stdlib binary")
        member = SimpleNamespace(__file__=str(self.root / "Lib/_collections_abc.py"),
                                 __spec__=SimpleNamespace(origin="frozen"))
        with patch.dict("sys.modules", {"resident_fake_frozen_import": member}), patch("voicepack_backend.portable_runtime.native_library_paths", return_value=[]):
            found = self.environment._loaded_files()
        self.assertIn(binary, found)
        self.assertNotIn(self.root / "Lib/_collections_abc.py", found)
        self.loaded_patch.start()


if __name__ == "__main__":
    unittest.main()
