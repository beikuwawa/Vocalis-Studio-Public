"""Pinned V5/legacy routing checks: no GPU or model tasks are started."""

import tempfile
import unittest
import ast
import json
import copy
from pathlib import Path
from unittest.mock import patch

from voicepack_backend.bundles import (LEGACY_BUNDLE, V5_BUNDLE, request_bundle,
                                       resolve_bundle, source_bundle, pretrained_paths,
                                       acceleration_capabilities, snapshot_identity)
from voicepack_backend.configuration import training_entry, build_training_config, config_template
from voicepack_backend.overlay import make_overlay, verify_source
from voicepack_backend.preflight import inspect_request
from voicepack_backend.tool_paths import get_tool_paths
from voicepack_backend.storage import file_hash, object_hash, read_json
from voicepack_backend.language_resources import (language_environment, disable_open_jtalk_download,
                                                   OPEN_JTALK_FILES, NLTK_ENG_FILES, verify_language_resources)
from tests.test_gsv_backend import BackendFixture


class BundleTests(unittest.TestCase):
    def test_old_request_defaults_to_legacy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "tool/gsv"
            bundle = request_bundle({"gsv_version": "v4", "inputs": {"gsv_root": str(root)}})
            self.assertEqual(bundle.bundle_id, LEGACY_BUNDLE)
            self.assertEqual(bundle.source_root, root.resolve())
            self.assertEqual(bundle.runtime_python, root.resolve() / "runtime/python.exe")

    def test_both_v5_branches_use_private_runtime_and_shared_models(self):
        with tempfile.TemporaryDirectory(prefix="中文 空格 ") as directory:
            root = Path(directory) / "tool/gsv"
            for version in ("v5dev", "v5turbo"):
                bundle = resolve_bundle(version, root)
                self.assertEqual(bundle.bundle_id, V5_BUNDLE)
                self.assertEqual(bundle.shared_root, root.resolve())
                self.assertEqual(bundle.source_root, root.resolve() / "bundles" / V5_BUNDLE)
                self.assertEqual(bundle.ffmpeg, root.resolve() / "runtime/ffmpeg.exe")
                self.assertEqual(source_bundle(bundle.source_root), bundle)

    def test_incompatible_explicit_bundle_is_blocked(self):
        for version, bundle in (("v4", V5_BUNDLE), ("v5turbo", LEGACY_BUNDLE), ("v5dev", "untrusted")):
            with self.assertRaises(ValueError):
                resolve_bundle(version, Path("tool/gsv"), bundle)

    def test_asr_stays_in_legacy_runtime_with_v5_training_selected(self):
        for version in ("v5dev", "v5turbo"):
            bundle = request_bundle({"kind": "asr", "gsv_version": version,
                "backend_bundle_id": V5_BUNDLE, "inputs": {"gsv_root": str(Path("tool/gsv"))}})
            self.assertEqual(bundle.bundle_id, LEGACY_BUNDLE)
            self.assertEqual(bundle.source_root, Path("tool/gsv").resolve())

    def test_acceleration_metadata_does_not_enable_uninstalled_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "tool/gsv"
            for version in ("v4", "v5dev", "v5turbo"):
                report = acceleration_capabilities(version, root)
                self.assertFalse(report["use_cuda_graph"]["available"])
                self.assertFalse(report["use_flash_attention"]["available"])
                self.assertTrue(report["use_cuda_graph"]["reason"])

    def test_acceleration_graph_ready_flash_requires_native_install_proof(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "tool/gsv"
            bundle = resolve_bundle("v5turbo", root)
            for relative in ("runtime/python.exe", "tools/acceleration.py", "GPT_SoVITS/Accel/adapter.py",
                    "GPT_SoVITS/Accel/PyTorch/AR/backends/torch_static_cuda_graph.py",
                    "GPT_SoVITS/Accel/PyTorch/AR/backends/flash_attn_varlen_cuda_graph.py"):
                path = bundle.source_root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture-only", encoding="utf8")
            manifest = {"bundle_id": V5_BUNDLE, "commit": "a3035089c65ca63eb7777a4b0dafd198ebe36cda",
                "source_fingerprint": snapshot_identity(bundle)["source_fingerprint"],
                "status": "runtime_installed", "runtime": {"torch": "2.7.1+cu128", "flash_attention_installed": False}}
            path = bundle.source_root / "component_manifest.json"
            path.write_text(json.dumps(manifest), encoding="utf8")
            report = acceleration_capabilities("v5turbo", root)
            self.assertTrue(report["use_cuda_graph"]["available"])
            self.assertTrue(report["use_cuda_graph"]["requestable"])
            self.assertFalse(report["use_cuda_graph"]["verified"])
            self.assertFalse(report["use_flash_attention"]["available"])
            manifest["runtime"]["flash_attention_installed"] = True
            path.write_text(json.dumps(manifest), encoding="utf8")
            self.assertFalse(acceleration_capabilities("v5turbo", root)["use_flash_attention"]["available"])
            native = bundle.runtime_python.parent / "Lib/site-packages/flash_attn_2_cuda.pyd"
            native.parent.mkdir(parents=True)
            native.write_bytes(b"fixture-only")
            self.assertTrue(acceleration_capabilities("v5turbo", root)["use_flash_attention"]["available"])
            manifest["source_fingerprint"] = "unapproved"
            path.write_text(json.dumps(manifest), encoding="utf8")
            self.assertFalse(acceleration_capabilities("v5turbo", root)["use_cuda_graph"]["available"])

    def test_v5_dictionary_is_shared_data_without_python_path_injection(self):
        with tempfile.TemporaryDirectory(prefix="日语 数据 ") as directory:
            shared = Path(directory) / "tool/gsv"
            source = resolve_bundle("v5turbo", shared).source_root
            with self.assertRaisesRegex(ValueError, "sys.dic"):
                language_environment(source, shared)
            dictionary = shared / "runtime/Lib/site-packages/pyopenjtalk/open_jtalk_dic_utf_8-1.11"
            dictionary.mkdir(parents=True)
            for name in OPEN_JTALK_FILES:
                (dictionary / name).write_bytes(b"fixture-only")
            tagger = source / "resources/nltk_data/taggers/averaged_perceptron_tagger_eng"
            tagger.mkdir(parents=True)
            for name in NLTK_ENG_FILES:
                (tagger / name).write_bytes(b"fixture-only")
            nltk = shared / "runtime/Lib/site-packages/nltk_data"
            nltk.mkdir()
            env = language_environment(source, shared)
            self.assertEqual(env["OPEN_JTALK_DICT_DIR"], str(dictionary.resolve()))
            import os
            self.assertEqual(env["NLTK_DATA"], os.pathsep.join((str(source / "resources/nltk_data"), str(nltk.resolve()))))
            self.assertNotIn("PYTHONPATH", env)
            (dictionary / "matrix.bin").write_bytes(b"")
            with self.assertRaisesRegex(ValueError, "matrix.bin"):
                language_environment(source, shared)
            (dictionary / "matrix.bin").write_bytes(b"fixture-only")
            (tagger / NLTK_ENG_FILES[0]).unlink()
            with self.assertRaisesRegex(ValueError, "weights.json"):
                language_environment(source, shared)

    def test_open_jtalk_real_download_entry_is_disabled(self):
        import types
        sdk = types.SimpleNamespace(OPEN_JTALK_DICT_DIR=b"missing-dictionary",
                                    _extract_dic=lambda: self.fail("download called"))
        self.assertEqual(disable_open_jtalk_download(sdk), "_extract_dic")
        with self.assertRaisesRegex(RuntimeError, "missing-dictionary"):
            sdk._extract_dic()
        with self.assertRaisesRegex(RuntimeError, "未核实"):
            disable_open_jtalk_download(types.SimpleNamespace())

    def test_published_v5_nltk_resource_bytes_and_metadata_are_verified(self):
        bundle = resolve_bundle("v5turbo", get_tool_paths().gsv_root)
        manifest = bundle.source_root / "resources/language_resources_manifest.json"
        if not manifest.is_file():
            self.skipTest("明确部署的V5 NLTK资源尚未发布")
        verify_language_resources(bundle.source_root)
        env = language_environment(bundle.source_root, bundle.shared_root)
        import os
        self.assertEqual(env["NLTK_DATA"].split(os.pathsep)[0], str(bundle.source_root / "resources/nltk_data"))


class V5ConfigurationTests(BackendFixture):
    def v5_request(self, kind="dataset_1a"):
        request = self.request("v4", kind)
        request["gsv_version"] = "v5turbo"
        request["backend_bundle_id"] = V5_BUNDLE
        bundle = request_bundle(request)
        dictionary = bundle.shared_root / "runtime/Lib/site-packages/pyopenjtalk/open_jtalk_dic_utf_8-1.11"
        dictionary.mkdir(parents=True)
        for name in OPEN_JTALK_FILES:
            (dictionary / name).write_bytes(b"fixture-only")
        tagger = bundle.source_root / "resources/nltk_data/taggers/averaged_perceptron_tagger_eng"
        tagger.mkdir(parents=True)
        for name in NLTK_ENG_FILES:
            (tagger / name).write_bytes(b"fixture-only")
        for relative, payload in (("webui.py", "# fixture"), ("runtime/python.exe", "fixture"),
                                  ("GPT_SoVITS/configs/s2.json", '{"train":{},"data":{},"model":{}}'),
                                  ("GPT_SoVITS/configs/s1longer-v2.yaml", 'train: {}')):
            path = bundle.source_root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(payload, encoding="utf8")
        request["parameters"].update({key: value for key, value in pretrained_paths("v5turbo", self.gsv).items()
                                      if key in request["parameters"]})
        for key in ("pretrained_g", "pretrained_gpt"):
            path = Path(request["parameters"][key])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture-only")
        return request

    def test_format_preflight_uses_source_runtime_and_shared_models(self):
        request = self.v5_request()
        report = inspect_request(request)
        self.assertTrue(report["ok"], report["errors"])
        bundle = request_bundle(request)
        self.assertEqual(report["runtime_python"], str(bundle.runtime_python))
        self.assertEqual(report["resolved"]["gsv_root"], str(bundle.source_root))
        self.assertEqual(report["resolved"]["shared_root"], str(bundle.shared_root))
        self.assertEqual(report["resolved"]["pretrained_g"], request["parameters"]["pretrained_g"])

    def test_v5_config_routes_lora_without_discriminator(self):
        request = self.v5_request("sovits_train")
        resolved = {"dataset_dir": str(self.root / "data"), "model_dir": str(self.root / "models"),
                    "pretrained_g": request["parameters"]["pretrained_g"], "pretrained_d": "", "gpu_sovits": "0"}
        template = {"train": {}, "data": {}, "model": {}}
        cfg = build_training_config(request, resolved, {"is_half": True}, template)
        self.assertEqual(training_entry("v5turbo", "sovits_train"), "GPT_SoVITS/s2_train_v3_lora.py")
        self.assertEqual(training_entry("v5dev", "gpt_train"), "GPT_SoVITS/s1_train.py")
        self.assertEqual(config_template("v5turbo", "gpt_train"), "GPT_SoVITS/configs/s1longer-v2.yaml")
        self.assertEqual(cfg["model"]["version"], "v5turbo")
        self.assertEqual(cfg["train"]["lora_rank"], 32)
        self.assertEqual(cfg["train"]["pretrained_s2D"], "")
        self.assertEqual(template, {"train": {}, "data": {}, "model": {}})

    def test_missing_bundle_runtime_blocks_execution(self):
        request = self.v5_request()
        request_bundle(request).runtime_python.unlink()
        report = inspect_request(request)
        self.assertFalse(report["ok"])
        self.assertTrue(any("Python" in message for message in report["errors"]))

    def test_legacy_manifest_does_not_cross_into_v5(self):
        request = self.v5_request("gpt_train")
        path = self.dataset(request)
        # Old manifests with no bundle ID remain legacy, even if their paths
        # or a manually edited version name look like a new V5 request.
        report = inspect_request(request)
        self.assertFalse(report["ok"])
        self.assertTrue(any("数据集" in message for message in report["errors"]))


class OfficialOverlayTests(unittest.TestCase):
    def test_pinned_v5_source_and_guards_parse_without_model_imports(self):
        bundle = resolve_bundle("v5turbo", get_tool_paths().gsv_root)
        if not bundle.source_root.is_dir():
            self.skipTest("Pinned V5 source is not installed")
        with tempfile.TemporaryDirectory() as directory:
            overlay, fingerprint = make_overlay(bundle.source_root, Path(directory))
            baseline_dir = Path(__file__).resolve().parents[1] / "voicepack_backend"
            full_fingerprint = "92146a399f2adca1daebbb3097fd31498c85a5d00e29bd3169afec7fa2e1bc06"
            core_fingerprint = "274219b55c5ae356f3044e1c72c96c4198dfd3224ebf3134234c7083646581fa"
            core_baseline_sha = "8fea905dd1f02101e529298dca7a2d2413aa633b6ff01ea6df9bea76846b4fa1"
            full = read_json(baseline_dir / "source_baseline_v5.json")
            self.assertEqual(object_hash(full["files"]), full_fingerprint)
            marker = bundle.source_root / "gsv_profile.json"
            if marker.is_file():
                core_path = baseline_dir / "source_baseline_core_v5.json"
                core = read_json(core_path)
                receipt = read_json(marker)
                self.assertEqual(core.get("commit"), full.get("commit"))
                self.assertEqual(core["upstream_fingerprint"], full_fingerprint)
                self.assertEqual(object_hash(core["files"]), core_fingerprint)
                self.assertEqual(file_hash(core_path), core_baseline_sha)
                self.assertEqual(receipt["profile_id"], "vocalis-gsv-core-v1")
                self.assertEqual(receipt["upstream_fingerprint"], full_fingerprint)
                self.assertEqual(receipt["source_fingerprint"], core_fingerprint)
                self.assertEqual(receipt["baseline_sha256"], core_baseline_sha)
                self.assertEqual(fingerprint, core_fingerprint)
            else:
                self.assertEqual(fingerprint, full_fingerprint)
            for script in overlay.rglob("*.py"):
                ast.parse(script.read_text(encoding="utf8"))
            trainer = (overlay / "GPT_SoVITS/s2_train_v3_lora.py").read_text(encoding="utf8")
            self.assertIn("EpochEvidence", trainer)
            self.assertIn("assert_finite_gradients", trainer)
            self.assertIn("reject_resume_fallback()", trainer)
            self.assertIn('os.environ["MASTER_ADDR"] = "127.0.0.1"', trainer)
            self.assertIn("epoch == hps.train.epochs", trainer)
            segmenter = (overlay / "GPT_SoVITS/text/LangSegmenter/langsegmenter.py").read_text(encoding="utf8")
            self.assertIn(repr(str(bundle.shared_root / "GPT_SoVITS/pretrained_models/fast_langdetect")), segmenter)
            self.assertIn("_voicewt_no_model_download", segmenter)


if __name__ == "__main__":
    unittest.main()
