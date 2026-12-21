"""Pure device-selection contract tests; no Torch or real GPU tasks."""

import copy
import json
import os
import unittest
from unittest.mock import patch

from voicepack_backend.devices import (
    DeviceError, execution_environment, legacy_selection, resolve_device,
    selection_from_request,
)


def gpu(index, identity, free=8, verified=True, name="NVIDIA fixture"):
    return {
        "index": index, "device_id": identity, "name": name,
        "total_bytes": 24 * 1024 ** 3, "free_bytes": free * 1024 ** 3,
        "capability": [12, 0], "verified": verified,
        "supported_precisions": ["float32", "float16", "bfloat16"] if verified else [],
        "error": "" if verified else "fixture CUDA allocation failed",
    }


def inventory(*devices, **overrides):
    result = {"schema_version": 1, "devices": list(devices),
              "cpu_verified": True, "fingerprint": "fixture_inventory"}
    result.update(overrides)
    return result


class DeviceSelectionTests(unittest.TestCase):
    def test_uuid_selection_maps_physical_card_to_logical_zero(self):
        data = inventory(gpu(0, "GPU-first"), gpu(2, "GPU-second"))
        result = resolve_device({"mode": "cuda", "device_id": "GPU-second", "cuda_index": 2}, data)
        self.assertEqual((result["physical_index"], result["visible_mask"], result["logical_device"]),
                         (2, "GPU-second", "cuda:0"))
        self.assertEqual(result["supported_precisions"], ["float32", "float16", "bfloat16"])

    def test_uuid_survives_inventory_reordering(self):
        choice = {"mode": "cuda", "device_id": "GPU-stable", "cuda_index": 0}
        result = resolve_device(choice, inventory(gpu(0, "GPU-other"), gpu(1, "GPU-stable")))
        self.assertEqual(result["physical_index"], 1)
        self.assertEqual(result["device_id"], "GPU-stable")
        self.assertEqual(result["requested"], choice)

    def test_missing_uuid_does_not_choose_new_card_at_old_index(self):
        with self.assertRaisesRegex(DeviceError, "不存在|已变化"):
            resolve_device({"mode": "cuda", "device_id": "GPU-removed", "cuda_index": 0},
                           inventory(gpu(0, "GPU-replacement")))

    def test_explicit_missing_index_never_falls_back(self):
        with self.assertRaisesRegex(DeviceError, "不会回退 CPU"):
            resolve_device({"mode": "cuda", "cuda_index": 3}, inventory(gpu(0, "GPU-only")))

    def test_unverified_explicit_gpu_never_falls_back(self):
        with self.assertRaisesRegex(DeviceError, "allocation failed.*不会回退 CPU"):
            resolve_device({"mode": "cuda", "device_id": "GPU-broken"},
                           inventory(gpu(0, "GPU-broken", verified=False)))

    def test_ambiguous_uuid_and_index_are_rejected(self):
        for selection, data in (
            ({"mode": "cuda", "device_id": "GPU-duplicate"},
             inventory(gpu(0, "GPU-duplicate"), gpu(1, "GPU-duplicate"))),
            ({"mode": "cuda", "cuda_index": 0},
             inventory(gpu(0, "GPU-a"), gpu(0, "GPU-b"))),
        ):
            with self.subTest(selection=selection), self.assertRaises(DeviceError):
                resolve_device(selection, data)

    def test_auto_uses_most_free_verified_gpu(self):
        data = inventory(gpu(0, "GPU-small", free=4), gpu(1, "GPU-large", free=10),
                         gpu(2, "GPU-broken", free=20, verified=False))
        self.assertEqual(resolve_device({"mode": "auto"}, data)["device_id"], "GPU-large")

    def test_auto_tie_is_deterministic(self):
        self.assertEqual(resolve_device(None, inventory(gpu(2, "GPU-z"), gpu(1, "GPU-a")))["device_id"],
                         "GPU-a")

    def test_windows_display_adapters_are_not_cuda_inventory(self):
        data = inventory(gpu(1, "GPU-nvidia"), display_adapters=[
            {"index": 0, "name": "Intel Graphics", "device_id": "DISPLAY-intel"},
            {"index": 1, "name": "NVIDIA fixture", "device_id": "DISPLAY-nvidia"},
        ])
        self.assertEqual(resolve_device({"mode": "auto"}, data)["device_id"], "GPU-nvidia")
        with self.assertRaises(DeviceError):
            resolve_device({"mode": "cuda", "device_id": "DISPLAY-intel"}, data)
        with self.assertRaises(DeviceError):
            resolve_device({"mode": "cuda", "cuda_index": 0}, data)

    def test_auto_no_cuda_uses_cpu_with_reason(self):
        result = resolve_device(None, inventory())
        self.assertEqual((result["mode"], result["logical_device"], result["visible_mask"]),
                         ("cpu", "cpu", "-1"))
        self.assertTrue(result["reason"])
        self.assertEqual(result["supported_precisions"], ["float32"])

    def test_auto_failed_cuda_reports_failure_in_cpu_reason(self):
        result = resolve_device({"mode": "auto"}, inventory(gpu(0, "GPU-broken", verified=False)))
        self.assertEqual(result["mode"], "cpu")
        self.assertIn("fixture CUDA allocation failed", result["reason"])

    def test_explicit_cpu_hides_cuda_even_when_gpu_available(self):
        result = resolve_device({"mode": "cpu"}, inventory(gpu(0, "GPU-fast")))
        self.assertEqual(result["device_id"], "cpu")
        self.assertIsNone(result["physical_index"])
        self.assertEqual(result["visible_mask"], "-1")

    def test_cpu_unsupported_or_unverified_blocks_cpu_and_auto_fallback(self):
        cases = [(inventory(), False), (inventory(cpu_verified=False, cpu_error="fixture CPU failure"), True)]
        for data, supported in cases:
            for mode in ("cpu", "auto"):
                with self.subTest(mode=mode, supported=supported), self.assertRaises(DeviceError):
                    resolve_device({"mode": mode}, data, cpu_supported=supported)

    def test_cuda_does_not_require_cpu_support(self):
        result = resolve_device({"mode": "cuda", "cuda_index": 0}, inventory(gpu(0, "GPU-one")),
                                cpu_supported=False)
        self.assertEqual(result["mode"], "cuda")

    def test_invalid_modes_and_indexes_are_rejected(self):
        for selection in ({"mode": "intel"}, {"mode": "CUDA"}, {"mode": "cuda"},
                          {"mode": "cuda", "cuda_index": -1}, {"mode": "cuda", "cuda_index": True},
                          {"mode": "cuda", "cuda_index": "0"}):
            with self.subTest(selection=selection), self.assertRaises(DeviceError):
                resolve_device(selection, inventory(gpu(0, "GPU-one")))

    def test_no_uuid_requires_matching_fingerprint_after_inventory_change(self):
        choice = {"mode": "cuda", "cuda_index": 1, "inventory_fingerprint": "old_inventory"}
        with self.assertRaisesRegex(DeviceError, "没有稳定 UUID"):
            resolve_device(choice, inventory(gpu(1, "index:1:fixture")))
        data = inventory(gpu(1, "index:1:fixture"), fingerprint="old_inventory")
        self.assertEqual(resolve_device(choice, data)["visible_mask"], "1")

    def test_stable_uuid_does_not_depend_on_old_inventory_fingerprint(self):
        result = resolve_device({"mode": "cuda", "device_id": "GPU-stable",
                                 "inventory_fingerprint": "old_inventory"}, inventory(gpu(3, "GPU-stable")))
        self.assertEqual(result["visible_mask"], "GPU-stable")

    def test_selection_and_inventory_are_not_mutated(self):
        choice = {"mode": "cuda", "device_id": "GPU-one"}
        data = inventory(gpu(0, "GPU-one"))
        before = copy.deepcopy((choice, data))
        result = resolve_device(choice, data)
        result["requested"]["mode"] = "cpu"
        self.assertEqual((choice, data), before)

    def test_execution_environment_overrides_inherited_mask_without_mutating_process(self):
        result = resolve_device({"mode": "cuda", "device_id": "GPU-second"},
                                inventory(gpu(4, "GPU-second", name="模拟 NVIDIA 卡")))
        with patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": "0,1", "VOICEWT_DEVICE_MASK": "old"}):
            environment = execution_environment(result)
            self.assertEqual(os.environ["CUDA_VISIBLE_DEVICES"], "0,1")
            self.assertEqual(environment["CUDA_VISIBLE_DEVICES"], "GPU-second")
            self.assertEqual(environment["VOICEWT_DEVICE_MASK"], "GPU-second")
            self.assertEqual(environment["CUDA_DEVICE_ORDER"], "PCI_BUS_ID")
            self.assertEqual(json.loads(environment["VOICEWT_DEVICE_INFO"]), result)

    def test_cpu_execution_environment_removes_visible_gpus(self):
        environment = execution_environment(resolve_device({"mode": "cpu"}, inventory()))
        self.assertEqual(environment["CUDA_VISIBLE_DEVICES"], "-1")
        self.assertEqual(environment["VOICEWT_DEVICE_MASK"], "-1")


class LegacyDeviceSelectionTests(unittest.TestCase):
    def test_empty_and_single_legacy_choices(self):
        cases = [({}, {"mode": "auto"}), ({"device": "cpu"}, {"mode": "cpu"}),
                 ({"device": "auto"}, {"mode": "auto"}),
                 ({"device": "cuda"}, {"mode": "cuda", "cuda_index": 0}),
                 ({"device": "cuda:2"}, {"mode": "cuda", "cuda_index": 2}),
                 ({"gpu_sovits": " 3 "}, {"mode": "cuda", "cuda_index": 3})]
        for parameters, expected in cases:
            with self.subTest(parameters=parameters):
                self.assertEqual(legacy_selection(parameters), expected)

    def test_consistent_legacy_training_fields_keep_requested_card(self):
        parameters = {key: "2" for key in ("gpu_1a", "gpu_1b", "gpu_1c", "gpu_sovits", "gpu_gpt")}
        parameters["device"] = "cuda:2"
        original = copy.deepcopy(parameters)
        self.assertEqual(legacy_selection(parameters), {"mode": "cuda", "cuda_index": 2})
        self.assertEqual(parameters, original)

    def test_conflicting_legacy_fields_require_confirmation(self):
        for parameters in ({"gpu_1a": "0", "gpu_gpt": "1"}, {"device": "cpu", "gpu_1b": "0"},
                           {"device": "auto", "gpu_sovits": "0"}):
            with self.subTest(parameters=parameters), self.assertRaisesRegex(DeviceError, "冲突"):
                legacy_selection(parameters)

    def test_old_multi_card_and_invalid_values_are_not_silently_truncated(self):
        for value in ("0-1", "0,1", "0 1", "-1", "cuda:1", "GPU-uuid"):
            with self.subTest(value=value), self.assertRaisesRegex(DeviceError, "多卡|无效"):
                legacy_selection({"gpu_gpt": value})
        with self.assertRaises(DeviceError):
            legacy_selection({"device": "intel"})

    def test_explicit_new_selection_wins_without_modifying_old_fields(self):
        parameters = {"device_selection": {"mode": "cpu"}, "gpu_1a": "0-1", "device": "cuda"}
        original = copy.deepcopy(parameters)
        result = legacy_selection(parameters)
        result["mode"] = "auto"
        self.assertEqual(parameters, original)

    def test_request_level_selection_has_priority_over_parameter_selection(self):
        request = {"device_selection": {"mode": "cuda", "device_id": "GPU-direct"},
                   "parameters": {"device_selection": {"mode": "cpu"}, "device": "cuda"}}
        self.assertEqual(selection_from_request(request), request["device_selection"])
        request.pop("device_selection")
        self.assertEqual(selection_from_request(request), {"mode": "cpu"})
        self.assertEqual(selection_from_request({"parameters": {"device": "cuda:2"}}),
                         {"mode": "cuda", "cuda_index": 2})


if __name__ == "__main__":
    unittest.main()
