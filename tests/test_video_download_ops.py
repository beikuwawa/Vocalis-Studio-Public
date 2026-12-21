# -*- coding: utf-8 -*-
"""tools.video_download.* op 作业核测试（假 worker，不联网）。"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer

from voicepack_service.project_ops import ProjectOpsError
from voicepack_service.video_download_ops import VideoDownloadOps

ROOT = Path(__file__).resolve().parents[1]
FAKE_WORKER = ROOT / "tests" / "fixtures" / "fake_video_download_worker.py"
URL = "https://www.bilibili.com/video/BV1xx411c7mD"

_APP = None


def _app():
    global _APP
    if _APP is None:
        _APP = QCoreApplication.instance() or QCoreApplication(sys.argv[:1])
    return _APP


class VideoDownloadOpsTests(unittest.TestCase):
    def setUp(self):
        _app()
        self.base = Path(tempfile.mkdtemp(prefix="video_dl_ops_"))
        self.addCleanup(lambda: shutil.rmtree(self.base, ignore_errors=True))
        self.settings = self.base / "settings"
        self.settings.mkdir()
        self.out = self.base / "downloads"
        self.out.mkdir()
        patcher = mock.patch.dict(os.environ, {
            "VOCALIS_SETTINGS_DIR": str(self.settings),
            "VOCALIS_VIDEO_DOWNLOAD_PYTHON": "",
            "VOCALIS_VIDEO_DOWNLOAD_DIR": "",
            "VOCALIS_VIDEO_DOWNLOAD_WORKER_SCRIPT": str(FAKE_WORKER),
            "VOCALIS_VIDEO_DOWNLOAD_SKIP_PROBE": "1",
        })
        patcher.start()
        self.addCleanup(patcher.stop)
        self.events = []
        self.ops = VideoDownloadOps()
        self.ops.bind_events(lambda op, payload: self.events.append((op, dict(payload))))
        self.ops.handle("tools.video_download.settings.set",
                        {"python": sys.executable, "directory": str(self.out)})
        self.events.clear()

    def _pump(self, predicate, timeout_ms=20000):
        loop = QEventLoop()
        tick = QTimer()
        tick.timeout.connect(lambda: loop.quit() if predicate() else None)
        tick.start(50)
        guard = QTimer()
        guard.setSingleShot(True)
        guard.timeout.connect(loop.quit)
        guard.start(timeout_ms)
        loop.exec()
        tick.stop()
        guard.stop()
        return predicate()

    def _terminal(self):
        return bool(self.events) and self.events[-1][1].get("phase") in (
            "done", "failed", "cancelled")

    def test_op_table_settings_probe_and_routing(self):
        settings = self.ops.handle("tools.video_download.settings.get", {})
        self.assertEqual(settings["python"], sys.executable)
        self.assertEqual(settings["directory"], str(self.out))
        self.assertEqual(settings["effective_directory"], str(self.out))
        other = self.base / "other_out"
        other.mkdir()
        updated = self.ops.handle("tools.video_download.settings.set",
                                  {"directory": str(other)})
        self.assertEqual(updated["directory"], str(other))
        self.assertEqual(updated["python"], sys.executable)
        probe = self.ops.handle("tools.video_download.probe", {})
        self.assertTrue(probe["ok"])
        self.assertEqual(probe["version"], "skipped")
        self.assertIsInstance(self.ops.handle("tools.video_download.state", {}), dict)
        self.assertEqual(self.ops.handle("tools.video_download.cancel", {}),
                         {"cancelled": False})
        with self.assertRaises(ProjectOpsError) as caught:
            self.ops.handle("tools.video_download.start", {"url": "https://example.com/x"})
        self.assertEqual(caught.exception.code, "video_download_url_host")
        self.assertIsNone(self.ops.handle("tools.video_download.unknown", {}))

    def test_second_start_busy_cancel_terminal_and_state(self):
        with mock.patch.dict(os.environ, {"FAKE_VIDEO_DOWNLOAD_MODE": "hang"}):
            started = self.ops.handle("tools.video_download.start",
                                      {"url": URL, "quality": "480p", "merge": True})
            self.assertEqual(started, {"status": "started", "operation": "download"})
            with self.assertRaises(ProjectOpsError) as caught:
                self.ops.handle("tools.video_download.start", {"url": URL})
            self.assertEqual(caught.exception.code, "tools_video_download_busy")
            self.assertTrue(self._pump(
                lambda: any(item[1].get("phase") == "running"
                            and item[1].get("ratio", 0) > 0 for item in self.events)))
            cancel = self.ops.handle("tools.video_download.cancel", {})
            self.assertEqual(cancel, {"cancelled": True})
            self.assertTrue(self._pump(self._terminal))
        self.assertEqual(self.events[-1][1]["phase"], "cancelled")
        self.assertTrue(all(op == "tools.video_download.state" for op, _ in self.events))
        state = self.ops.handle("tools.video_download.state", {})
        self.assertEqual(state["phase"], "cancelled")
        self.assertEqual(state, self.events[-1][1])

    def test_state_returns_latest_done_projection(self):
        with mock.patch.dict(os.environ, {"FAKE_VIDEO_DOWNLOAD_MODE": "default"}):
            started = self.ops.handle("tools.video_download.start",
                                      {"url": URL, "quality": "720p", "merge": True})
            self.assertEqual(started["status"], "started")
            self.assertTrue(self._pump(self._terminal))
        last = self.events[-1][1]
        self.assertEqual(last["phase"], "done", last)
        result = last["result"]
        self.assertTrue(Path(result["file"]).is_file())
        self.assertEqual(result["filename"], "fake-video.mp4")
        state = self.ops.handle("tools.video_download.state", {})
        self.assertEqual(state, last)
        ratios = [item[1].get("ratio") for item in self.events
                  if item[1].get("phase") == "running" and "log" not in item[1]]
        self.assertTrue(any(value and value > 0.2 for value in ratios))


if __name__ == "__main__":
    unittest.main()
