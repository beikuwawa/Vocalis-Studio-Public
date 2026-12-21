"""Activated runtime routing; fake component paths never launch model code."""

import copy
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests import test_asr_backend as asr_fixtures
from tests import test_gsv_backend as training_fixtures
from voicepack_backend import asr
from voicepack_backend.bundles import (LEGACY_BUNDLE, V5_BUNDLE, request_bundle,
                                      resolve_bundle, snapshot_identity)
from voicepack_backend.tool_paths import ToolPaths


class RuntimeProfileRouteTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="统一运行 环境 ")
        self.addCleanup(directory.cleanup)
        self.app = Path(directory.name)
        self.paths = ToolPaths(self.app)
        base = self.paths.gsv_root / "runtimes/unified-py312-cu128-v1"
        self.profile = SimpleNamespace(
            runtime_dir=base / "runtime", python=base / "runtime/python.exe",
            resources=base / "resources", ffmpeg=base / "bin/ffmpeg.exe",
            ffprobe=base / "bin/ffprobe.exe", profile_id="unified-py312-cu128-v1",
            fingerprint="a" * 64)
        self.identity = {"profile_id": self.profile.profile_id,
                         "fingerprint": self.profile.fingerprint}

    def test_four_source_bundles_share_only_explicitly_activated_runtime(self):
        for version in ("v2ProPlus", "v4", "v5dev", "v5turbo"):
            with self.subTest(version=version):
                bundle = resolve_bundle(version, self.paths.gsv_root)
                before = snapshot_identity(bundle)
                source, shared = bundle.source_root, bundle.shared_root
                with patch("voicepack_backend.runtime_profile.resolve_runtime", return_value=self.profile):
                    self.assertEqual(bundle.runtime_python, self.profile.python)
                    self.assertEqual(bundle.ffmpeg, self.profile.ffmpeg)
                    self.assertEqual(bundle.ffprobe, self.profile.ffprobe)
                    self.assertEqual(bundle.source_root, source)
                    self.assertEqual(bundle.shared_root, shared)
                    self.assertEqual(snapshot_identity(bundle), before)
                expected = V5_BUNDLE if version.startswith("v5") else LEGACY_BUNDLE
                self.assertEqual(bundle.bundle_id, expected)

    def test_absent_activation_preserves_old_routes(self):
        with patch("voicepack_backend.runtime_profile.resolve_runtime", return_value=None):
            self.assertEqual(self.paths.runtime_python, self.paths.gsv_root / "runtime/python.exe")
            self.assertEqual(self.paths.ffmpeg, self.paths.gsv_root / "runtime/ffmpeg.exe")
            self.assertEqual(self.paths.ffprobe, self.paths.gsv_root / "runtime/ffprobe.exe")
            v5 = resolve_bundle("v5dev", self.paths.gsv_root)
            self.assertEqual(v5.runtime_python, v5.source_root / "runtime/python.exe")

    def test_tool_and_asr_source_routes_use_shared_profile(self):
        with patch("voicepack_backend.runtime_profile.resolve_runtime", return_value=self.profile):
            self.assertEqual(self.paths.runtime_python, self.profile.python)
            self.assertEqual(self.paths.ffmpeg, self.profile.ffmpeg)
            self.assertEqual(self.paths.ffprobe, self.profile.ffprobe)
            for version in ("v2ProPlus", "v4", "v5dev", "v5turbo"):
                bundle = request_bundle({"kind": "asr", "gsv_version": version,
                    "backend_bundle_id": V5_BUNDLE,
                    "inputs": {"gsv_root": str(self.paths.gsv_root)}})
                self.assertEqual(bundle.bundle_id, LEGACY_BUNDLE)
                self.assertEqual(bundle.runtime_python, self.profile.python)

    def test_invalid_activation_never_uses_existing_legacy_python(self):
        legacy = self.paths.gsv_root / "runtime/python.exe"
        legacy.parent.mkdir(parents=True)
        legacy.write_bytes(b"existing but not an approved fallback")
        with patch("voicepack_backend.runtime_profile.resolve_runtime",
                   side_effect=ValueError("统一运行环境登记已改变")):
            for getter in (lambda: self.paths.runtime_python,
                           lambda: resolve_bundle("v4", self.paths.gsv_root).runtime_python,
                           lambda: self.paths.ffmpeg,
                           lambda: resolve_bundle("v5dev", self.paths.gsv_root).ffprobe):
                with self.assertRaisesRegex(ValueError, "登记已改变"):
                    getter()

    def _asr_fixture(self):
        case = asr_fixtures.AsrFixture("test_offline_request_has_real_identity_and_paths")
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def test_asr_preflight_records_active_runtime_and_utility(self):
        case = self._asr_fixture()
        for path in (self.profile.python, self.profile.ffmpeg, self.profile.ffprobe):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"test-only component path")
        with patch("voicepack_backend.runtime_profile.resolve_runtime", return_value=self.profile), \
             patch("voicepack_backend.runtime_profile.snapshot_runtime", return_value=self.identity):
            result = asr.inspect_asr_request(case.request)
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["runtime_python"], str(self.profile.python))
        self.assertEqual(result["resolved"]["ffmpeg"], str(self.profile.ffmpeg))
        self.assertEqual(result["resolved"]["ffprobe"], str(self.profile.ffprobe))
        self.assertEqual(result["resolved"]["runtime_profile"], self.identity)
        self.assertEqual(result["resolved"]["backend_bundle_id"], LEGACY_BUNDLE)

    def test_asr_invalid_marker_is_diagnostic_not_fallback(self):
        case = self._asr_fixture()
        with patch("voicepack_backend.runtime_profile.snapshot_runtime",
                   side_effect=ValueError("统一运行环境验证失败")):
            result = asr.inspect_asr_request(case.request)
        self.assertFalse(result["ok"])
        self.assertTrue(any("统一运行环境验证失败" in value for value in result["errors"]))

    def test_training_preflight_keeps_source_and_records_runtime_separately(self):
        case = training_fixtures.BackendFixture()
        case.setUp()
        self.addCleanup(case.doCleanups)
        request = case.request("v4", "dataset_1a")
        for path in (self.profile.python, self.profile.ffmpeg, self.profile.ffprobe):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"test-only component path")
        from voicepack_backend.preflight import inspect_request
        with patch("voicepack_backend.runtime_profile.resolve_runtime", return_value=self.profile), \
             patch("voicepack_backend.runtime_profile.snapshot_runtime", return_value=self.identity), \
             patch("voicepack_backend.language_resources.language_environment", return_value={}):
            result = inspect_request(request)
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["runtime_python"], str(self.profile.python))
        self.assertEqual(result["resolved"]["gsv_root"], str(case.gsv.resolve()))
        self.assertEqual(result["resolved"]["backend_bundle_id"], LEGACY_BUNDLE)
        self.assertEqual(result["resolved"]["runtime_profile"], self.identity)
        self.assertEqual(result["resolved"]["ffmpeg"], str(self.profile.ffmpeg))
        self.assertEqual(result["resolved"]["ffprobe"], str(self.profile.ffprobe))

    def test_asr_decoder_uses_preflight_absolute_utility(self):
        case = self._asr_fixture()
        result = asr.inspect_asr_request(case.request)
        self.assertTrue(result["ok"], result["errors"])
        resolved = dict(result["resolved"], ffmpeg=str(self.profile.ffmpeg))
        item = asr.read_frozen_items(case.items_path)[0]
        process = Mock(returncode=0)
        process.communicate.return_value = (struct.pack("<4f", .1, -.1, .2, -.2), b"")
        process.poll.return_value = 0
        worker = SimpleNamespace(task_dir=case.task_dir, child_processes=[], check_cancel=lambda: None)
        # The GUI environment deliberately does not carry NumPy/GSV. This
        # test checks decoder routing/cleanup, not numerical decode accuracy.
        audio_fixture = SimpleNamespace(size=4)
        audio_fixture.copy = lambda: audio_fixture
        numpy = SimpleNamespace(float32="float32", frombuffer=lambda *a, **k: audio_fixture,
            isfinite=lambda value: SimpleNamespace(all=lambda: True),
            abs=lambda value: SimpleNamespace(max=lambda: .2))
        with patch.object(asr.subprocess, "Popen", return_value=process) as start, \
             patch.dict(sys.modules, {"numpy": numpy}):
            audio = asr.decode_audio(worker, item, resolved, {})
        self.assertEqual(start.call_args.args[0][0], str(self.profile.ffmpeg))
        self.assertEqual(audio.size, 4)
        self.assertEqual(worker.child_processes, [])

    def test_asr_new_metadata_keeps_separate_runtime_identity(self):
        case = self._asr_fixture()
        worker, _ = case.worker()
        resolved = case.check()["resolved"]
        resolved["runtime_profile"] = copy.deepcopy(self.identity)

        def engine(value):
            value.update(actual_device="cpu", capabilities={"fixture_only": True})
            return object()

        with patch.object(asr, "load_engine", side_effect=engine), \
             patch.object(asr, "decode_audio", return_value=[.1] * 16000), \
             patch.object(asr, "recognize", return_value=("测试", "zh")):
            result = asr.execute_asr(worker, resolved, {})
        from voicepack_backend.storage import read_json
        metadata = read_json(result["metadata_path"])
        self.assertEqual(metadata["runtime_profile"], self.identity)
        self.assertEqual(metadata["engine"], "faster_whisper")


if __name__ == "__main__":
    unittest.main()
