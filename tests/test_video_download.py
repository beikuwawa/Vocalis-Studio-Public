# -*- coding: utf-8 -*-
"""B 站视频下载后端测试（假 worker，不联网、不调用真实 yt-dlp）。"""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
FAKE_WORKER = ROOT / "tests" / "fixtures" / "fake_video_download_worker.py"

from voicepack_backend import video_download as vd  # noqa: E402

URLS_OK = [
    "https://www.bilibili.com/video/BV1xx411c7mD",
    "https://bilibili.com/video/BV1xx411c7mD",
    "https://m.bilibili.com/video/BV1xx411c7mD",
    "https://b23.tv/abc123",
    "http://www.bilibili.com/video/av12345",
]


class _Base(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="video_dl_test_"))
        self.addCleanup(lambda: shutil.rmtree(self.base, ignore_errors=True))
        self.settings = self.base / "settings"
        self.settings.mkdir()
        self.out = self.base / "downloads"
        self.out.mkdir()
        self.env = mock.patch.dict(os.environ, {
            "VOCALIS_SETTINGS_DIR": str(self.settings),
            "VOCALIS_VIDEO_DOWNLOAD_PYTHON": "",
            "VOCALIS_VIDEO_DOWNLOAD_DIR": "",
            "VOCALIS_VIDEO_DOWNLOAD_WORKER_SCRIPT": str(FAKE_WORKER),
            "VOCALIS_VIDEO_DOWNLOAD_SKIP_PROBE": "",
            "VOICEWT_CLIP_LIBRARY": str(self.base / "library"),
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        vd.clear_probe_cache()

    def _worker_env(self, **extra):
        values = {
            "VOCALIS_VIDEO_DOWNLOAD_PYTHON": sys.executable,
            "VOCALIS_VIDEO_DOWNLOAD_DIR": str(self.out),
        }
        values.update(extra)
        patcher = mock.patch.dict(os.environ, values)
        patcher.start()
        self.addCleanup(patcher.stop)


class SettingsAndUrlTests(_Base):
    def test_worker_uses_only_the_optional_user_cookie_path(self):
        from argparse import Namespace
        from voicepack_backend import video_download_worker as worker

        args = Namespace(quality="480p", output_dir=str(self.out), merge=True,
                         cookie_file="", ffmpeg_location="")
        options = worker.build_options(args, worker._DownloadState(True))
        self.assertNotIn("cookiesfrombrowser", options)
        self.assertNotIn("cookiefile", options)
        args.cookie_file = str(self.base / "manual.txt")
        options = worker.build_options(args, worker._DownloadState(True))
        self.assertNotIn("cookiesfrombrowser", options)
        self.assertEqual(options["cookiefile"], args.cookie_file)

    def test_settings_roundtrip(self):
        before = vd.read_settings()
        self.assertEqual(before, {"python": "", "directory": ""})
        status = vd.write_settings(python=sys.executable, directory=str(self.out))
        self.assertEqual(status["python"], sys.executable)
        self.assertEqual(status["directory"], str(self.out))
        self.assertEqual(status["effective_directory"], str(self.out))
        self.assertTrue(status["configured"])
        got = vd.read_settings()
        self.assertEqual(got["python"], sys.executable)
        self.assertEqual(got["directory"], str(self.out))
        status = vd.write_settings(directory="")
        self.assertEqual(status["directory"], "")
        self.assertEqual(vd.read_settings()["python"], sys.executable)
        self.assertTrue(status["effective_directory"].endswith("clips"))

    def test_url_validation_accepts_four_hosts_and_http_https(self):
        for url in URLS_OK:
            with self.subTest(url=url):
                self.assertEqual(vd.validate_url(url), url)
        with self.assertRaises(ValueError) as caught:
            vd.validate_url("https://example.com/video/BV1")
        self.assertEqual(str(caught.exception), "video_download_url_host")
        with self.assertRaises(ValueError) as caught:
            vd.validate_url("ftp://www.bilibili.com/video/BV1")
        self.assertEqual(str(caught.exception), "video_download_url_scheme")
        with self.assertRaises(ValueError) as caught:
            vd.validate_url("javascript:alert(1)")
        self.assertEqual(str(caught.exception), "video_download_url_scheme")
        with self.assertRaises(ValueError):
            vd.validate_url("")


class ProbeTests(_Base):
    def _completed(self, stdout):
        return subprocess.CompletedProcess(["python"], 0, stdout=stdout, stderr="")

    def test_probe_success_and_cache(self):
        payload = '{"ok": true, "version": "2026.01.01", "curl_cffi": true}\n'
        with mock.patch.object(vd.subprocess, "run", return_value=self._completed(payload)) as run:
            first = vd.probe_environment(sys.executable)
            second = vd.probe_environment(sys.executable)
        self.assertTrue(first["ok"])
        self.assertEqual(first["version"], "2026.01.01")
        self.assertTrue(first["curl_cffi"])
        self.assertEqual(second, first)
        self.assertEqual(run.call_count, 1)

    def test_probe_failure_and_missing_python(self):
        payload = '{"ok": false, "detail": "No module named yt_dlp"}\n'
        with mock.patch.object(vd.subprocess, "run", return_value=self._completed(payload)):
            result = vd.probe_environment(sys.executable)
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "video_download_ytdlp_missing")
        self.assertIn("yt_dlp", result["detail"])
        missing = vd.probe_environment(str(self.base / "no-such-python.exe"))
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["code"], "video_download_python_missing")
        self.assertFalse(vd.probe_environment("")["ok"])

    def test_probe_timeout_or_process_error_is_probe_failed(self):
        with mock.patch.object(vd.subprocess, "run",
                               side_effect=subprocess.TimeoutExpired("python", 30)):
            result = vd.probe_environment(sys.executable)
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "video_download_probe_failed")

    def test_probe_skip_hook(self):
        with mock.patch.dict(os.environ, {"VOCALIS_VIDEO_DOWNLOAD_SKIP_PROBE": "1"}):
            result = vd.probe_environment(sys.executable)
        self.assertTrue(result["ok"])
        self.assertEqual(result["version"], "skipped")

    def test_probe_caches_failure(self):
        payload = '{"ok": false, "detail": "missing"}\n'
        with mock.patch.object(vd.subprocess, "run", return_value=self._completed(payload)) as run:
            first = vd.probe_environment(sys.executable)
            second = vd.probe_environment(sys.executable)
        self.assertFalse(first["ok"])
        self.assertEqual(second["code"], first["code"])
        self.assertEqual(run.call_count, 1)


class DownloadTests(_Base):
    def test_normal_download_returns_file_and_progress(self):
        self._worker_env()
        progress = []
        logs = []

        def on_progress(ratio, stage, **details):
            progress.append((ratio, stage, details))

        def on_log(message):
            logs.append(message)

        result = vd.run_download(
            "https://www.bilibili.com/video/BV1xx411c7mD", self.out,
            quality="720p", merge=True, python=sys.executable,
            on_progress=on_progress, on_log=on_log)
        target = Path(result["file"])
        self.assertTrue(target.is_file())
        self.assertEqual(target.read_text(encoding="utf-8"), "fake-video-data")
        self.assertEqual(result["filename"], "fake-video.mp4")
        self.assertEqual(Path(result["directory"]), self.out.resolve())
        ratios = [round(item[0], 2) for item in progress]
        self.assertIn(0.25, ratios)
        self.assertIn(0.75, ratios)
        self.assertIn(0.99, ratios)
        stages = [item[1] for item in progress]
        self.assertIn("video", stages)
        self.assertIn("audio", stages)
        self.assertIn("merging", stages)
        details = next(item[2] for item in progress if item[1] == "video")
        self.assertEqual(details["downloaded_bytes"], 25)
        self.assertEqual(details["total_bytes"], 100)
        self.assertIn("fake worker start", logs)
        self.assertIn("fake worker done", logs)

    def test_worker_failure_has_stable_code(self):
        self._worker_env(FAKE_VIDEO_DOWNLOAD_MODE="fail")
        with self.assertRaises(RuntimeError) as caught:
            vd.run_download("https://www.bilibili.com/video/BV1xx411c7mD",
                            self.out, python=sys.executable)
        self.assertTrue(str(caught.exception).startswith("video_download_failed:"))
        self.assertIn("fake failure", str(caught.exception))

    def _wait_for_partials(self):
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            for directory in self.out.glob(".vocalis-dl-*"):
                paths = [directory / name for name in
                         ("fake-video.mp4.part", "fake-video.ytdl", "fake-video.temp")]
                if all(path.exists() for path in paths):
                    return paths
            time.sleep(0.05)
        self.fail("worker 未写出临时文件")

    def test_cancel_kills_hanging_worker_and_cleans_partials(self):
        self._worker_env(FAKE_VIDEO_DOWNLOAD_MODE="hang")
        cancel = threading.Event()
        outcome = []

        def run():
            try:
                vd.run_download("https://www.bilibili.com/video/BV1xx411c7mD",
                                self.out, python=sys.executable, cancel_event=cancel)
            except BaseException as error:  # noqa: BLE001 - 给主线程断言
                outcome.append(error)

        thread = threading.Thread(target=run)
        thread.start()
        try:
            partials = self._wait_for_partials()
        finally:
            cancel.set()
            thread.join(15)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(outcome), 1)
        self.assertEqual(str(outcome[0]), "video_download_cancelled")
        for path in partials:
            self.assertFalse(path.exists(), str(path))

    def test_cancel_does_not_delete_pre_existing_partials(self):
        self._worker_env(FAKE_VIDEO_DOWNLOAD_MODE="hang")
        partials = [self.out / "fake-video.mp4.part", self.out / "fake-video.ytdl",
                    self.out / "fake-video.temp"]
        for index, path in enumerate(partials):
            path.write_bytes(("old-%d" % index).encode("utf-8"))
        cancel = threading.Event()
        outcome = []

        def run():
            try:
                vd.run_download("https://www.bilibili.com/video/BV1xx411c7mD",
                                self.out, python=sys.executable, cancel_event=cancel)
            except BaseException as error:  # noqa: BLE001 - 给主线程断言
                outcome.append(error)

        thread = threading.Thread(target=run)
        thread.start()
        concurrent = self.out / "another-download.part"
        try:
            self._wait_for_partials()
            concurrent.write_bytes(b"concurrent")
        finally:
            cancel.set()
            thread.join(15)
        self.assertFalse(thread.is_alive())
        self.assertEqual([str(item) for item in outcome], ["video_download_cancelled"])
        for index, path in enumerate(partials):
            self.assertEqual(path.read_bytes(), ("old-%d" % index).encode("utf-8"))
        self.assertEqual(concurrent.read_bytes(), b"concurrent")
        self.assertFalse(list(self.out.glob(".vocalis-dl-*")))

    def test_output_outside_save_directory_is_rejected_and_kept(self):
        escaped = self.base / "outside" / "escaped.mp4"
        self._worker_env(FAKE_VIDEO_DOWNLOAD_MODE="escape",
                         FAKE_VIDEO_DOWNLOAD_ESCAPE=str(escaped))
        with self.assertRaises(RuntimeError) as caught:
            vd.run_download("https://www.bilibili.com/video/BV1xx411c7mD",
                            self.out, python=sys.executable)
        message = str(caught.exception)
        self.assertTrue(message.startswith("video_download_output_outside:"))
        self.assertIn(str(escaped), message)
        self.assertTrue(escaped.is_file())
        self.assertEqual(escaped.read_bytes(), b"escaped")

    def test_run_download_rejects_bad_url_and_missing_cookies(self):
        self._worker_env()
        with self.assertRaises(ValueError):
            vd.run_download("https://example.com/video", self.out, python=sys.executable)
        with self.assertRaises(RuntimeError) as caught:
            vd.run_download("https://www.bilibili.com/video/BV1xx411c7mD", self.out,
                            python=sys.executable,
                            cookie_file=str(self.base / "missing_cookies.txt"))
        self.assertTrue(str(caught.exception).startswith("video_download_cookie_missing:"))


if __name__ == "__main__":
    unittest.main()
