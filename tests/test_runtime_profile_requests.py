"""Request/session profile boundaries with substitutes; no model/GPU execution."""

import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from voicepack_backend import runtime_profile
from voicepack_backend.resident_inference import InferenceEngine
from voicepack_backend.resident_worker import SessionHost
from voicepack_backend.storage import write_json
from voicepack_backend.worker import Worker
from voicepack_ui.gsv_task_contract import TaskKind, TaskRequest
from voicepack_ui.inference_session import session_route


class RuntimeProfileRequestTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="环境请求 中文 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.shared = self.root / "tool/gsv"
        self.shared.mkdir(parents=True)
        self.profile_a = {"profile_id": "unified-py312-cu128-v1", "fingerprint": "a" * 64}
        self.profile_b = dict(self.profile_a, fingerprint="b" * 64)
        self.request = {"kind": "inference", "project_id": "project-fixture",
                        "project_path": str(self.root), "speaker_id": "speaker-fixture",
                        "gsv_version": "v5turbo", "task_id": "task-fixture",
                        "inputs": {"gsv_root": str(self.shared)}, "parameters": {"is_half": True}}

    def test_historical_taskrequest_without_profile_roundtrips_old_schema(self):
        request = TaskRequest.from_dict(self.request)
        self.assertEqual(request.runtime_profile, {})
        self.assertNotIn("runtime_profile", request.to_dict())
        self.assertEqual(request.to_dict()["protocol_version"], 1)
        self.assertEqual(request.kind, TaskKind.INFERENCE)

    def test_new_taskrequest_profile_roundtrips_without_changing_other_fields(self):
        payload = copy.deepcopy(self.request)
        payload["runtime_profile"] = copy.deepcopy(self.profile_a)
        request = TaskRequest.from_dict(payload)
        encoded = request.to_dict("task-fixture")
        self.assertEqual(encoded["runtime_profile"], self.profile_a)
        self.assertEqual(encoded["inputs"], self.request["inputs"])
        self.assertEqual(encoded["parameters"], self.request["parameters"])
        payload["runtime_profile"]["fingerprint"] = "changed outside decoded request"
        self.assertEqual(request.runtime_profile, self.profile_a)

    def test_frozen_profile_change_rejected_by_actual_request_validator(self):
        request = dict(self.request, runtime_profile=self.profile_a)
        with patch.object(runtime_profile, "snapshot_runtime", return_value=self.profile_b):
            with self.assertRaisesRegex(ValueError, "已冻结"):
                runtime_profile.validate_request_runtime(request, self.shared)

    def test_session_route_same_profile_stable_different_profile_not_reused(self):
        python = self.root / "fixture-python.exe"
        python.write_bytes(b"identity fixture, never executed")
        bundle = SimpleNamespace(runtime_python=python, shared_root=self.shared)
        with patch("voicepack_backend.bundles.request_bundle", return_value=bundle), \
                patch("voicepack_backend.bundles.snapshot_identity", return_value={"bundle_id": "fixture"}), \
                patch.object(runtime_profile, "snapshot_runtime", return_value=self.profile_a):
            first, _, _ = session_route(self.request)
            repeated, _, _ = session_route(self.request)
        with patch("voicepack_backend.bundles.request_bundle", return_value=bundle), \
                patch("voicepack_backend.bundles.snapshot_identity", return_value={"bundle_id": "fixture"}), \
                patch.object(runtime_profile, "snapshot_runtime", return_value=self.profile_b):
            changed, _, _ = session_route(self.request)
        self.assertEqual(first, repeated)
        self.assertNotEqual(first, changed)

    def test_resident_engine_key_includes_profile_without_changing_pair(self):
        overlay = self.root / "overlay"
        overlay.mkdir()
        write_json(overlay / "source_manifest.json", {"source_fingerprint": "fixture-source"})
        engine = InferenceEngine({"overlay": str(overlay)}, self.root / "engine")
        resolved = {"backend_bundle_id": "fixture-v5", "gsv_root": str(self.shared),
                    "shared_root": str(self.shared), "runtime_profile": self.profile_a,
                    "resolved_device": {"device_id": "fixture-UUID", "visible_mask": "fixture-UUID",
                                        "effective_precision": "float16"},
                    "gpt": {"sha256": "g" * 64}, "sovits": {"sha256": "s" * 64},
                    "dependencies": [{"role": "sovits_base", "sha256": "b" * 64}]}
        first, first_pair, _ = engine._keys(resolved, self.request)
        resolved["runtime_profile"] = self.profile_b
        changed, second_pair, _ = engine._keys(resolved, self.request)
        self.assertNotEqual(first, changed)
        self.assertEqual(first_pair, second_pair)

    def test_worker_wrong_actual_interpreter_rejected_before_any_device_probe(self):
        directory = self.root / "tasks/task-fixture"
        directory.mkdir(parents=True)
        request_path = directory / "request.json"
        write_json(request_path, self.request)
        worker = Worker(request_path)
        worker.wait_start = Mock()
        worker.emit = Mock()
        worker.prepare_device = Mock(side_effect=AssertionError("device probe must not run"))
        selected = SimpleNamespace(python=self.root / "different-python.exe")
        check = {"ok": True, "runtime_python": str(selected.python),
                 "resolved": {"shared_root": str(self.shared), "gsv_root": str(self.shared)}}
        try:
            with patch("voicepack_backend.worker.validate_request_relocation"), \
                    patch("voicepack_backend.worker.inspect_request", return_value=check), \
                    patch.object(runtime_profile, "validate_request_runtime", return_value=self.profile_a), \
                    patch.object(runtime_profile, "resolve_runtime", return_value=selected), \
                    patch.object(runtime_profile, "verify_runtime") as verify:
                with self.assertRaisesRegex(ValueError, "解释器"):
                    worker.execute()
            verify.assert_not_called()
            worker.prepare_device.assert_not_called()
        finally:
            if worker.log_handle:
                worker.log_handle.close()

    def test_resident_wrong_actual_interpreter_rejected_before_device_probe(self):
        host = SessionHost.__new__(SessionHost)
        host.context = SimpleNamespace(request=self.request)
        host.device = None
        resolved = {"gsv_root": str(self.shared), "shared_root": str(self.shared)}
        selected = SimpleNamespace(python=self.root / "different-python.exe")
        with patch.object(runtime_profile, "validate_request_runtime", return_value=self.profile_a), \
                patch.object(runtime_profile, "resolve_runtime", return_value=selected), \
                patch.object(runtime_profile, "verify_runtime") as verify:
            with self.assertRaisesRegex(ValueError, "解释器"):
                host._initialize(resolved)
        verify.assert_not_called()

    def test_matching_resident_interpreter_verifies_before_first_device_probe(self):
        host = SessionHost.__new__(SessionHost)
        host.context = SimpleNamespace(request=self.request, prepare_device=Mock(side_effect=StopIteration))
        host.device = None
        host.state = Mock()
        selected = SimpleNamespace(python=Path(sys.executable))
        resolved = {"gsv_root": str(self.shared), "shared_root": str(self.shared)}
        with patch.object(runtime_profile, "validate_request_runtime", return_value=self.profile_a), \
                patch.object(runtime_profile, "resolve_runtime", return_value=selected), \
                patch.object(runtime_profile, "verify_runtime") as verify:
            with self.assertRaises(StopIteration):
                host._initialize(resolved)
        verify.assert_called_once_with(selected)
        host.context.prepare_device.assert_called_once_with(resolved)


if __name__ == "__main__":
    unittest.main()
