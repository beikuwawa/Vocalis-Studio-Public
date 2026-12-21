"""Real tiny metadata directories and original size helper; no installed tools scan."""
import copy
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication
from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.component_overview import DirectorySizeCache
from voicepack_backend.project_store import ProjectStore
from voicepack_service.component_ops import ComponentOps
from voicepack_service.project_ops import ProjectOps, ProjectOpsError


class ComponentSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="components 小夹具 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.gsv = self.root / "fixture gsv"
        self.ffmpeg = self.root / "fixture ffmpeg"
        self.gsv.mkdir(); self.ffmpeg.mkdir()
        (self.gsv / "weights.bin").write_bytes(b"12345")
        (self.gsv / "data.bin").write_bytes(b"12")
        (self.ffmpeg / "fixture.txt").write_bytes(b"123")
        self.rows = [{"tool_id": "gsv", "name": "GSV", "state": "builtin", "roots": [str(self.gsv)]},
                     {"tool_id": "asr", "name": "ASR", "state": "resources_ready", "shared_with": "vocalis.gsv", "roots": []},
                     {"tool_id": "ffmpeg", "name": "FFmpeg", "state": "resources_ready", "roots": [str(self.ffmpeg)]}]
        self.events = []

    def ops(self, **options):
        ops = ComponentOps(overview_provider=lambda **_kw: copy.deepcopy(self.rows),
            versions_provider=lambda **_kw: [{"version": version, "verified": False,
                "declared_training": True, "declared_inference": True, "training_ready": True,
                "inference_ready": True, "missing": []}
                for version in ("v2ProPlus", "v4", "v5dev", "v5turbo")], **options)
        ops.bind_events(lambda op, data: self.events.append((op, data)))
        return ops

    def wait(self, request):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.application.processEvents()
            for op, data in self.events:
                if data.get("request_id") == request and data.get("phase") in {"done", "failed", "cancelled"}:
                    self.assertEqual(op, "components.state")
                    return data
            time.sleep(.002)
        self.fail("tiny fixture job did not finish")

    def test_original_metadata_measurement_cache_force_and_no_content_reads(self):
        ops = self.ops()
        with patch("builtins.open", side_effect=AssertionError("content read forbidden")):
            ops.usage_start({"kind": "tools", "request_id": "first"})
            first = self.wait("first")
        self.assertEqual(first["phase"], "done")
        self.assertEqual(first["result"]["items"][0]["measurements"][0]["size_bytes"], 7)
        self.assertEqual(first["result"]["items"][1]["measurements"], [])
        (self.gsv / "weights.bin").write_bytes(b"123456789")
        ops.usage_start({"kind": "tools", "request_id": "cached"})
        cached = self.wait("cached")["result"]["items"][0]["measurements"][0]
        self.assertTrue(cached["cached"]); self.assertEqual(cached["size_bytes"], 7)
        ops.usage_start({"kind": "tools", "request_id": "force", "force": True})
        fresh = self.wait("force")["result"]["items"][0]["measurements"][0]
        self.assertFalse(fresh["cached"]); self.assertEqual(fresh["size_bytes"], 11)
        self.assertFalse(ops.running())

    def test_metadata_keeps_declared_four_versions_without_execution(self):
        metadata = self.ops().overview()
        self.assertEqual(len(metadata["models"]), 4)
        self.assertTrue(all(row["verified"] is False for row in metadata["models"]))
        self.assertEqual(metadata["items"][1]["shared_with"], "vocalis.gsv")
        self.assertTrue(all(row["gpt"] is None for row in metadata["batch_recommendations"].values()))

    def test_local_overview_reports_only_activated_capabilities(self):
        candidate = {"root": str(self.root / "candidate")}
        families = {"legacy": {"candidate": candidate}}
        ops = self.ops(local_sources_provider=lambda: {"families": families})
        empty = ops.overview()
        self.assertTrue(all(row["state"] == "unconfigured" and not row["missing"] for row in empty["models"]))

        available = {"available": True, "detail": "默认预训练权重缺失，仍可选择兼容的项目权重。"}
        train_entry = str(self.gsv / "s2_train.py")
        blocked = {"available": False, "detail": "torch：RuntimeError: CUDA dependency unavailable"}
        families["legacy"]["active"] = {
            "root": str(self.gsv), "python": str(self.gsv / "python.exe"),
            "capabilities": {
                "v2ProPlus": {key: available for key in ("inference", "dataset", "gpt_train", "sovits_train")},
                "v4": {"inference": available, "dataset": available, "gpt_train": blocked,
                       "sovits_train": {"available": False, "detail": "缺少本地文件 " + train_entry}},
            },
        }
        metadata = ops.overview()
        rows = {row["tool_id"]: row for row in metadata["items"]}
        models = {row["version"]: row for row in metadata["models"]}
        self.assertEqual(rows["vocalis.gsv.legacy"]["state"], "partially_ready")
        self.assertEqual(rows["vocalis.gsv.legacy"]["path"], str(self.gsv))
        self.assertEqual(rows["vocalis.gsv.legacy"]["missing"], [train_entry])
        for tool in ("vocalis.gsv.v5", "vocalis.gsv.cpufast", "vocalis.asr"):
            self.assertEqual(rows[tool]["state"], "unconfigured")
        self.assertEqual(models["v2ProPlus"]["training_state"], "resources_ready")
        self.assertEqual(models["v2ProPlus"]["missing"], [])
        self.assertEqual(models["v4"]["inference_state"], "resources_ready")
        self.assertEqual(models["v4"]["training_state"], "partially_ready")
        self.assertEqual(models["v4"]["training_detail"], blocked["detail"])
        for phase in ("failed", "cancelled"):
            families["legacy"]["report"] = {"phase": phase, "checks": {"v4": blocked}}
            self.assertEqual(ops.overview(), metadata)

    def test_project_scope_cancel_and_no_incomplete_cache(self):
        settings = AppSettingsStore(self.root / "settings", legacy_directory=self.root / "legacy")
        projects = ProjectOps(ProjectStore(self.root / "recent.json", settings_store=settings))
        created = projects.create({"name": "Fixture project", "category": "air", "workflow": "tools",
            "parent_dir": str(self.root / "projects"), "language": "en", "speakers": [], "layout_version": 2})
        entered, release = threading.Event(), threading.Event()
        class DelayedCache(DirectorySizeCache):
            def measure(self, path, cancel=None, **kwargs):
                entered.set(); release.wait(3)
                return super().measure(path, cancel=cancel, **kwargs)
        cache = DelayedCache()
        ops = self.ops(project_ops=projects, size_cache=cache)
        with self.assertRaises(ProjectOpsError):
            ops.usage_start({"kind": "project", "request_id": "not-known", "path": str(self.gsv)})
        ops.usage_start({"kind": "project", "request_id": "cancel-project", "path": created["path"]})
        self.assertTrue(entered.wait(2))
        ops.usage_cancel({"kind": "project"}); release.set()
        result = self.wait("cancel-project")
        self.assertEqual(result["phase"], "cancelled")
        self.assertEqual(result["path"], created["path"])
        self.assertFalse(cache._cache)
        self.assertFalse(ops.running())


if __name__ == "__main__":
    unittest.main()
