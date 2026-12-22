"""Device execution tests use inventory/tensor substitutes, never real models."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from voicepack_backend.configuration import build_training_config, validate_device_request, task_precision
from voicepack_backend.devices import cuda_uuid, cuda_runtime_uuid, execution_environment
from voicepack_backend.inference import install_speaker_verification_device_guard
from voicepack_backend.training_evidence import assert_execution_device, record_device_evidence
from voicepack_backend.worker import Worker


def inventory(gloo=True):
    return {"schema_version": 1, "cpu_verified": True, "gloo_available": gloo,
            "devices": [{"index": 2, "device_id": "GPU-12345678-1234-4321-abcd-123456789abc", "name": "Test GPU",
                         "verified": True, "total_bytes": 24 * 1024 ** 3, "free_bytes": 20 * 1024 ** 3,
                         "capability": [8, 9], "supported_precisions": ["float32", "float16"]}]}


class FakeProcess:
    def __init__(self, value):
        self.value = value
        self.returncode = 0
        self.killed = False

    def communicate(self, timeout=None):
        return json.dumps(self.value).encode("utf-8"), b""

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return 0


class DeviceExecution(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="voicewt_device_中文 ")
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name)
        self.task = self.project / "speakers/speaker/tasks/task"
        self.task.mkdir(parents=True)
        (self.task / "scratch").mkdir()
        self.env = patch.dict(os.environ)
        self.env.start()
        self.addCleanup(self.env.stop)
        for key in ("VOICEWT_DEVICE_INFO", "VOICEWT_DEVICE_MASK", "CUDA_VISIBLE_DEVICES", "_CUDA_VISIBLE_DEVICES", "VOICEWT_INHERITED_CUDA_MASK"):
            os.environ.pop(key, None)

    def worker(self, params=None, selection=None, kind="inference"):
        request = {"task_id": "task", "project_id": "project", "project_path": str(self.project),
                   "speaker_id": "speaker", "kind": kind, "gsv_version": "v5turbo", "parameters": params or {}}
        if selection is not None:
            request["device_selection"] = selection
        (self.task / "request.json").write_text(json.dumps(request), encoding="utf-8")
        result = Worker(self.task / "request.json")
        result.log = lambda *args, **kwargs: None
        result.emit = lambda *args, **kwargs: None
        return result

    def run_probe(self, worker, report=None):
        process = FakeProcess(report or inventory())
        resolved = {"runtime_python": "test-only-python.exe", "gsv_root": str(self.project / "gsv")}
        with patch("voicepack_backend.worker.subprocess.Popen", return_value=process) as popen, \
                patch("voicepack_backend.worker.runtime_path", return_value="test-only-path"):
            result = worker.prepare_device(resolved)
        return result, resolved, popen.call_args

    def test_nonzero_physical_device_is_selected_by_uuid_without_inherited_mask(self):
        os.environ.update(CUDA_VISIBLE_DEVICES="GPU-unrelated", _CUDA_VISIBLE_DEVICES="7")
        worker = self.worker({"device": "cuda:2", "is_half": True})
        info, resolved, call = self.run_probe(worker)
        self.assertEqual(info["physical_index"], 2)
        self.assertEqual(info["visible_mask"], "GPU-12345678-1234-4321-abcd-123456789abc")
        self.assertEqual(info["logical_device"], "cuda:0")
        self.assertNotIn("CUDA_VISIBLE_DEVICES", call.kwargs["env"])
        self.assertNotIn("_CUDA_VISIBLE_DEVICES", call.kwargs["env"])
        self.assertEqual(os.environ["CUDA_VISIBLE_DEVICES"], "GPU-12345678-1234-4321-abcd-123456789abc")
        self.assertEqual(json.loads((self.task / "resolved_device.json").read_text())["physical_index"], 2)
        worker.resolve_devices(resolved, {"gpu_names": ["Test GPU"]})
        self.assertEqual(resolved["gpu_sovits"], "0")
        self.assertEqual(resolved["gpu_1a"], "0")

    def test_auto_cpu_preserves_requested_half_and_records_fp32(self):
        worker = self.worker({"is_half": True, "use_cuda_graph": True}, {"mode": "auto"})
        report = inventory(); report["devices"] = []
        info, resolved, call = self.run_probe(worker, report)
        self.assertEqual(info["mode"], "cpu")
        self.assertEqual(info["effective_precision"], "float32")
        self.assertTrue(info["requested_precision"]["is_half"])
        self.assertTrue(worker.request["parameters"]["is_half"])
        self.assertEqual(os.environ["CUDA_VISIBLE_DEVICES"], info["visible_mask"])
        self.assertEqual(info["visible_mask"], "-1")

    def test_ui_preserved_inherited_mask_is_recorded_but_never_applied(self):
        os.environ["VOICEWT_INHERITED_CUDA_MASK"] = "GPU-unrelated"
        worker = self.worker(selection={"mode": "cuda", "cuda_index": 2})
        info, _, call = self.run_probe(worker)
        saved = json.loads((self.task / "device_inventory.json").read_text())
        self.assertEqual(saved["parent_inherited_mask"], "GPU-unrelated")
        self.assertNotIn("CUDA_VISIBLE_DEVICES", call.kwargs["env"])
        self.assertEqual(os.environ["CUDA_VISIBLE_DEVICES"], info["visible_mask"])

    def test_pro_embedding_guards_measure_wrapper_and_real_network_inputs(self):
        measured = []
        model = SimpleNamespace(forward3=lambda features: "embedding:" + features)
        verifier = SimpleNamespace(embedding_model=model)
        verifier.compute_embedding3 = lambda wave: model.forward3("feature:" + wave)
        engine = SimpleNamespace(sv_model=verifier)
        install_speaker_verification_device_guard(engine, lambda *args: measured.append(args))
        self.assertEqual(verifier.compute_embedding3("wave"), "embedding:feature:wave")
        self.assertEqual([row[0] for row in measured], ["inference.sv_model.loaded",
                         "inference.sv_model.waveform_input", "inference.sv_model.feature_input"])
        self.assertTrue(all(row[1] is model for row in measured))
        self.assertEqual(measured[1][2], (("wave",), {}))
        self.assertEqual(measured[2][2], (("feature:wave",), {}))

    def test_non_pro_engine_has_no_speaker_guard_or_fake_evidence(self):
        measured = []
        install_speaker_verification_device_guard(SimpleNamespace(sv_model=None), lambda *args: measured.append(args))
        self.assertEqual(measured, [])

    def test_explicit_invalid_gpu_fails_instead_of_falling_back(self):
        worker = self.worker(selection={"mode": "cuda", "cuda_index": 1})
        with self.assertRaisesRegex(ValueError, "不存在"):
            self.run_probe(worker)
        self.assertIsNone(worker.resolved_device)

    def test_cpu_sovits_requires_gloo(self):
        worker = self.worker(selection={"mode": "cpu"}, kind="sovits_train")
        with self.assertRaisesRegex(ValueError, "Gloo"):
            self.run_probe(worker, inventory(gloo=False))

    def test_legacy_conflicting_fields_are_not_silently_changed(self):
        with self.assertRaisesRegex(ValueError, "冲突"):
            validate_device_request({"parameters": {"device": "cuda:2", "gpu_gpt": "0"}})
        with self.assertRaisesRegex(ValueError, "多卡"):
            validate_device_request({"parameters": {"gpu_1a": "0-1"}})

    def test_explicit_selection_keeps_legacy_preferences_as_history(self):
        request = {"device_selection": {"mode": "cpu"},
                   "parameters": {"device": "cuda:2", "gpu_1a": "0-1"}}
        self.assertEqual(validate_device_request(request), {"mode": "cpu"})
        self.assertEqual(request["parameters"]["gpu_1a"], "0-1")

    def test_cpu_training_config_overrides_gpu_precision_without_mutating_request(self):
        request = {"kind": "gpt_train", "gsv_version": "v5turbo", "speaker_id": "speaker",
                   "parameters": {"gpt_epochs": 2, "gpt_save_every": 1, "batch_gpt": 2,
                                  "gpt_precision": "bf16-mixed"}}
        resolved = {"dataset_dir": "private dataset", "model_dir": "private models",
                    "pretrained_gpt": "local GPT.ckpt", "resolved_device": {"mode": "cpu"}}
        config = build_training_config(request, resolved, {"is_half": False, "ram_gib": 16}, {"train": {}})
        self.assertEqual(config["train"]["precision"], "32")
        self.assertEqual(request["parameters"]["gpt_precision"], "bf16-mixed")

    def test_gpt_actual_precision_is_independent_of_inference_half_preference(self):
        for value, expected in (("32", "float32"), ("32-true", "float32"),
                                ("16-mixed", "float16"), ("bf16-mixed", "bfloat16")):
            with self.subTest(value=value):
                info = task_precision({"kind": "gpt_train", "parameters": {"is_half": True, "gpt_precision": value}},
                                      {"mode": "cuda"}, {"train": {"precision": "16-mixed"}})
                self.assertEqual(info["training_precision"], value)
                self.assertEqual(info["effective_precision"], expected)
                self.assertEqual(info["preprocessing_precision"], "float16")

    def test_gpt_fp32_probe_record_and_precision_support_gate(self):
        worker = self.worker({"gpt_precision": "32", "is_half": True}, {"mode": "cuda", "cuda_index": 2}, "gpt_train")
        info, _, _ = self.run_probe(worker)
        self.assertEqual(info["effective_precision"], "float32")
        self.assertEqual(info["training_precision"], "32")
        worker = self.worker({"gpt_precision": "bf16-mixed"}, {"mode": "cuda", "cuda_index": 2}, "gpt_train")
        with self.assertRaisesRegex(ValueError, "bfloat16"):
            self.run_probe(worker)

    def test_cpu_forces_lightning_fp32_and_disables_sovits_amp(self):
        gpt = task_precision({"kind": "gpt_train", "parameters": {"gpt_precision": "bf16-mixed"}},
                             {"mode": "cpu"}, {"train": {"precision": "16-mixed"}})
        self.assertEqual(gpt["training_precision"], "bf16-mixed")
        self.assertEqual(gpt["effective_training_precision"], "32")
        self.assertFalse(gpt["amp_enabled"])
        sovits = task_precision({"kind": "sovits_train", "parameters": {}},
                                {"mode": "cpu"}, {"train": {"fp16_run": True}})
        self.assertEqual(sovits["training_precision"], {"fp16_run": True})
        self.assertEqual(sovits["effective_training_precision"], {"fp16_run": False})

    def test_sovits_precision_uses_real_template_amp_flag(self):
        info = task_precision({"kind": "sovits_train", "parameters": {"is_half": True}},
                              {"mode": "cuda"}, {"train": {"fp16_run": False}})
        self.assertEqual(info["effective_precision"], "float32")
        self.assertFalse(info["amp_enabled"])

    def fake_torch(self, uuid="12345678-1234-4321-abcd-123456789abc", count=1):
        class Tensor:
            def __init__(self, device): self.device = device
        torch = SimpleNamespace(__version__="2.5.1", version=SimpleNamespace(cuda="12.4"), is_tensor=lambda value: isinstance(value, Tensor))
        torch.cuda = SimpleNamespace(device_count=lambda: count, is_available=lambda: bool(count),
                                     set_device=lambda number: None,
                                     get_device_properties=lambda number: SimpleNamespace(name="Test GPU", uuid=uuid))
        return torch, Tensor

    def test_cuda_uuid_byte_and_text_forms_match(self):
        expected = inventory()["devices"][0]["device_id"]
        raw = expected[4:].replace("-", "")
        for value in (expected.upper(), expected.lower(), raw, expected.encode() + b"\x00",
                      bytes.fromhex(raw), bytearray.fromhex(raw)):
            self.assertEqual(cuda_uuid(value), expected)
        for value in (None, "0", "GPU-xyz", "GPU-", bytes(16), "MIG-" + raw):
            self.assertIsNone(cuda_uuid(value))

    def test_missing_torch_uuid_uses_masked_logical_device(self):
        expected = inventory()["devices"][0]["device_id"]
        with patch("voicepack_backend.devices._driver_uuid", return_value=expected) as driver:
            with patch.dict(os.environ, CUDA_VISIBLE_DEVICES=expected):
                self.assertEqual(cuda_runtime_uuid(SimpleNamespace(name="Test GPU"), 0), expected)
                self.assertEqual(cuda_runtime_uuid(SimpleNamespace(uuid=expected[4:].upper()), 0), expected)
        driver.assert_called_once_with(0, expected)

    def test_resident_uuid_remapping_and_proof(self):
        expected = inventory()["devices"][0]["device_id"]
        for actual in (None, "GPU-87654321-1234-4321-abcd-123456789abc", expected):
            w = self.worker(selection={"mode": "auto"})
            row = dict(inventory()["devices"][0], index=0, device_id=actual, uuid=actual,
                       tests={"float16": {"passed": True}})
            report = dict(devices=[row], timings={}, torch_version="2.4.1", cuda_build="12.4")
            with patch("voicepack_backend.worker.nvml_auto_device", return_value=(expected, 3, 2)), \
                    patch("voicepack_backend.worker.probe_devices", return_value=report), \
                    patch("voicepack_backend.worker.runtime_path", return_value="test-only-path"):
                if actual == expected:
                    result = w.prepare_device({"gsv_root": "."}, resident=True)
                    self.assertEqual((result["physical_index"], result["logical_device"]), (2, "cuda:0"))
                    self.assertIsNone(result["routing_cuda_index"])
                else:
                    with self.assertRaisesRegex(RuntimeError, "不一致" if actual else "无法核实") as caught:
                        w.prepare_device({"gsv_root": "."}, resident=True)
                    for field in (expected, actual or "不可用", "cuda:0", "物理编号=2", "2.4.1", "12.4"):
                        self.assertIn(field, str(caught.exception))

    def test_resident_does_not_trust_cached_ordinal_without_identity(self):
        worker = self.worker(selection={"mode": "cuda", "cuda_index": 2})
        cached = dict(inventory(), interpreter="qa.exe")
        cached["devices"][0]["device_id"] = "index:2:Test GPU"
        row = dict(cached["devices"][0], index=0, uuid=None)
        report = dict(devices=[row], timings={}, torch_version="2.0.0+cu118", cuda_build="11.8")
        with patch("voicepack_backend.worker.probe_devices", return_value=report) as probe, \
                patch("voicepack_backend.worker.runtime_path", return_value="test-only-path"):
            with self.assertRaisesRegex(RuntimeError, "无法核实.*cuda:0.*2.0.0.*11.8"):
                worker.prepare_device({"runtime_python": "qa.exe", "gsv_root": "."},
                                      resident=True, managed_inventory=cached)
        probe.assert_called_once()

    def test_actual_uuid_must_match_even_when_model_names_are_equal(self):
        info, _, _ = self.run_probe(self.worker(selection={"mode": "cuda", "cuda_index": 2}))
        torch, _ = self.fake_torch(uuid="87654321-1234-4321-abcd-123456789abc")
        with self.assertRaisesRegex(RuntimeError, "UUID"):
            assert_execution_device(torch)

    def test_child_mask_cannot_be_rewritten(self):
        self.run_probe(self.worker(selection={"mode": "cuda", "cuda_index": 2}))
        os.environ["CUDA_VISIBLE_DEVICES"] = "0"
        torch, _ = self.fake_torch()
        with self.assertRaisesRegex(ValueError, "被改写"):
            assert_execution_device(torch)

    def test_measured_model_and_input_evidence_uses_private_directory(self):
        self.run_probe(self.worker(selection={"mode": "cuda", "cuda_index": 2}))
        os.environ["VOICEWT_DEVICE_EVIDENCE_DIR"] = str(self.task / "device_evidence")
        torch, Tensor = self.fake_torch()
        model = SimpleNamespace(parameters=lambda: iter([Tensor("cuda:0")]), buffers=lambda: iter([]))
        with patch.dict("sys.modules", torch=torch):
            record = record_device_evidence("test-only-model", model, Tensor("cuda:0"))
            with self.assertRaisesRegex(RuntimeError, "张量设备"):
                record_device_evidence("test-only-bad-input", model, Tensor("cpu"))
        self.assertEqual(record["input_devices"], ["cuda:0"])
        records = list((self.task / "device_evidence").glob("*.jsonl"))
        self.assertEqual(len(records), 1)
        self.assertEqual(json.loads(records[0].read_text())["resolved_device"]["actual_uuid"], "GPU-12345678-1234-4321-abcd-123456789abc")


if __name__ == "__main__":
    unittest.main()
