"""Explicit synthetic CUDA reports for UI tests; no process/Torch/GPU access."""

import copy
from unittest.mock import patch

from PySide6.QtCore import QObject, Signal

from voicepack_backend.bundles import resolve_bundle
from voicepack_backend.tool_paths import get_tool_paths


class FakeInventoryCoordinator(QObject):
    completed = Signal(str, object, str)
    progress = Signal(str, str)

    def __init__(self):
        super().__init__()
        self.requests = []

    @staticmethod
    def key_for(version):
        return str(resolve_bundle(version, get_tool_paths().gsv_root).runtime_python.resolve()) + "|" + version

    def request(self, version, manager=None, force=False):
        self.requests.append((version, manager, force))
        bundle = resolve_bundle(version, get_tool_paths().gsv_root)
        inventory = {
            "schema_version": 1, "synthetic": True, "probe_executed": False,
            "interpreter": str(bundle.runtime_python.resolve()), "python": "fixture",
            "torch_version": "fixture-no-torch", "cuda_build": "fixture",
            "fingerprint": "test-only-device-inventory", "cpu_verified": True,
            "gloo_available": True, "device_count": 1,
            "devices": [{"index": 0, "device_id": "GPU-test-only-5090", "name": "NVIDIA CUDA fixture",
                         "total_bytes": 32 * 1024 ** 3, "free_bytes": 30 * 1024 ** 3,
                         "capability": [12, 0], "verified": True,
                         "supported_precisions": ["float32", "float16", "bfloat16"], "error": ""}],
        }
        key = self.key_for(version)
        self.completed.emit(key, copy.deepcopy(inventory), "")
        return key


def install_fake_device_inventory(testcase):
    coordinator = FakeInventoryCoordinator()
    replacement = patch("voicepack_ui.device_controls.inventory_coordinator", return_value=coordinator)
    replacement.start()
    testcase.addCleanup(replacement.stop)
    testcase.device_coordinator = coordinator
    return coordinator
