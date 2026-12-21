# -*- coding: utf-8 -*-
"""视频裁剪域（tools.clip.*）：真 ffmpeg 的端到端钉子。

用一个 3 秒测试源（0–1s 有声 / 1–2s 静音 / 2–3s 有声）跑完整链路：
库扫描 → 探测 → 缩略图 → 胶片带 → 静音检出 → 时间轴编辑 → 台词表 → 导出。
没有 ffmpeg 的机器直接 skip（不伪造结果）。
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer

from voicepack_service.clip_ops import ClipOps
from voicepack_service.project_ops import ProjectOpsError

_APP = None


def _app():
    global _APP
    if _APP is None:
        _APP = QCoreApplication.instance() or QCoreApplication(sys.argv[:1])
    return _APP


def _ffmpeg():
    """造测试源用隔离 ffmpeg（带 libx264）；运行期探测/静音用 tool_paths 那份。"""
    bundled = Path(__file__).resolve().parents[1] / "tool" / "ffmpeg" / "ffmpeg.exe"
    if bundled.is_file():
        return bundled
    from voicepack_backend.tool_paths import get_tool_paths

    return get_tool_paths().ffmpeg


class ClipPipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _app()
        if not Path(_ffmpeg()).is_file():
            raise unittest.SkipTest("没有可用的 ffmpeg")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="clip_ops_"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.library = self.tmp / "lib"
        folder = self.library / "clips" / "说话人甲"
        folder.mkdir(parents=True)
        self.video = folder / "测试片段.mp4"
        subprocess.run([
            str(_ffmpeg()), "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=duration=3:size=320x240:rate=10",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1:sample_rate=44100",
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=1",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1:sample_rate=44100",
            "-filter_complex", "[1][2][3]concat=n=3:v=0:a=1[a]",
            "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", "-y", str(self.video),
        ], check=True, capture_output=True)
        self._env = mock.patch.dict(os.environ, {"VOICEWT_CLIP_LIBRARY": str(self.library)})
        self._env.start()
        self.addCleanup(self._env.stop)
        self.ops = ClipOps()
        self.events = []
        self.ops.bind_events(lambda op, payload: self.events.append((op, dict(payload))))

    # ---- 作业泵 ----
    def _run(self, start, timeout_ms=120000):
        self.events.clear()
        start()
        loop = QEventLoop()
        tick = QTimer()
        tick.timeout.connect(
            lambda: loop.quit()
            if self.events and self.events[-1][1].get("phase") in ("done", "failed", "cancelled")
            else None)
        tick.start(50)
        guard = QTimer()
        guard.setSingleShot(True)
        guard.timeout.connect(loop.quit)
        guard.start(timeout_ms)
        loop.exec()
        return self.events[-1][1] if self.events else {"phase": "timeout"}

    def _probed(self):
        result = self._run(lambda: self.ops.probe({"path": str(self.video)}))
        self.assertEqual(result["phase"], "done", result)
        return result["result"]["asset"]

    # ---- 用例 ----
    def test_library_scans_speaker_folders(self):
        payload = self.ops.library_get()
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["speakers"], ["说话人甲"])
        self.assertEqual(payload["assets"][0]["name"], "测试片段")

    def test_library_ignores_internal_cache_dirs(self):
        """缩略图/胶片带缓存目录不进 speakers，里面的视频也不进 assets。

        回归：预热真实素材缓存后侧栏多出 `.thumbs` / `.strips`
        两个假说话人；同时避免缓存子树里出现视频扩展名时被误列为素材。
        """
        from voicepack_backend import video_clip_service as vcs

        root = self.library / "clips"
        for hidden in (vcs.THUMBNAIL_DIR_NAME, vcs.FILMSTRIP_DIR_NAME):
            cache = root / hidden
            cache.mkdir(parents=True, exist_ok=True)
            # 故意放一个视频文件，确认整棵缓存子树都被跳过。
            shutil.copy2(self.video, cache / "缓存片段.mp4")
        payload = self.ops.library_get()
        self.assertEqual(payload["speakers"], ["说话人甲"])
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["assets"][0]["name"], "测试片段")

    def test_probe_reads_real_metadata(self):
        asset = self._probed()
        self.assertEqual(asset["duration_ms"], 3000)
        self.assertEqual((asset["width"], asset["height"]), (320, 240))
        self.assertTrue(asset["has_audio"])

    def test_thumbnail_and_filmstrip_are_files_not_payloads(self):
        self._probed()
        thumb = self._run(lambda: self.ops.thumbnail({"path": str(self.video)}))
        self.assertEqual(thumb["phase"], "done")
        self.assertTrue(Path(thumb["result"]["path"]).is_file())
        self.assertEqual(len(thumb["result"]["sha256"]), 64)
        strip = self._run(lambda: self.ops.filmstrip(
            {"path": str(self.video), "duration_ms": 3000}))
        self.assertEqual(strip["phase"], "done")
        self.assertTrue(Path(strip["result"]["path"]).is_file())
        self.assertGreaterEqual(strip["result"]["frames"], 16)

    def test_silence_detects_the_known_gap(self):
        result = self._run(lambda: self.ops.silence(
            {"path": str(self.video), "start_ms": 0, "end_ms": 3000}))
        self.assertEqual(result["phase"], "done", result)
        self.assertEqual(result["result"]["silence"], [[1000, 2000]])
        self.assertEqual(result["result"]["speech"], [[0, 1000], [2000, 3000]])

    def test_timeline_edit_script_and_preview(self):
        self.ops.timeline_open({"path": str(self.video), "duration_ms": 3000})
        self.assertEqual(len(self.ops.timeline_op({"op": "seek", "value": 1500})["segments"]), 1)
        self.ops.timeline_op({"op": "select", "value": 1500})
        split = self.ops.timeline_op({"op": "split", "value": 1500})
        self.assertEqual(len(split["segments"]), 2)
        self.assertEqual(split["segments"][0]["end"], 1500)
        script = self.ops.script_set({"index": 0, "text": "第一句", "export": False})
        self.assertEqual(script["segments"][0]["text"], "第一句")
        self.assertFalse(script["segments"][0]["export"])
        self.assertTrue(self.ops.timeline_op({"op": "undo"})["can_redo"])
        names = self.ops.paths_preview({"prefix": "测试", "format": "wav", "count": 2})["names"]
        self.assertEqual(len(names), 2)
        self.assertTrue(names[0].endswith(".wav"))

    def test_export_writes_checked_segments(self):
        self._probed()
        self.ops.timeline_open({"path": str(self.video), "duration_ms": 3000})
        result = self._run(lambda: self.ops.export_start(
            {"folder": str(self.library), "prefix": "成品", "format": "wav"}))
        self.assertEqual(result["phase"], "done", result)
        files = result["result"]["files"]
        self.assertEqual(len(files), 1)
        self.assertTrue(Path(files[0]["path"]).is_file())
        self.assertEqual(result["result"]["failures"], [])

    def test_export_without_checked_segments_is_a_stable_code(self):
        self.ops.timeline_open({"path": str(self.video), "duration_ms": 3000})
        self.ops.script_set({"index": 0, "export": False})
        with self.assertRaises(ProjectOpsError) as ctx:
            self.ops.export_start({"format": "wav"})
        self.assertEqual(ctx.exception.code, "tools_clip_nothing_checked")

    def test_set_root_is_locked_under_env_override(self):
        with self.assertRaises(ProjectOpsError) as ctx:
            self.ops.library_set_root({"path": str(self.tmp)})
        self.assertEqual(ctx.exception.code, "tools_clip_root_locked")


    def test_silence_parameters_get_stable_codes(self):
        """M1：坏参数要回 bad_params，不能靠 ValueError 掉进 internal_error。"""
        cases = [
            ({"start_ms": "x"}, "start_ms"),
            ({"end_ms": "y"}, "end_ms"),
            ({"noise_db": "abc"}, "noise_db"),
            ({"min_silence_ms": -1}, "min_silence_ms"),
            ({"noise_db": 3}, "noise_db"),
            ({"start_ms": True}, "start_ms"),
        ]
        for extra, field in cases:
            payload = {"path": str(self.video), "start_ms": 0, "end_ms": 3000}
            payload.update(extra)
            with self.subTest(field=field):
                with self.assertRaises(ProjectOpsError) as ctx:
                    self.ops.silence(payload)
                self.assertEqual(ctx.exception.code, "bad_params")
                self.assertEqual(ctx.exception.params.get("field"), field)

    def _captured_silence_command(self, payload):
        from voicepack_service import tools_job

        captured = {}

        def fake_run(command, cancelled, **kwargs):
            captured["command"] = command
            captured["kwargs"] = kwargs
            return "ok", 0, ""

        with mock.patch.object(tools_job, "run_cancellable", fake_run):
            result = self._run(lambda: self.ops.silence(payload))
        return result, captured

    def test_silence_defaults_match_the_old_page_and_zero_survives(self):
        """默认值与 0 dB：旧页面是 −35 dB / 250 ms，`or DEFAULT` 还会把 0 吞成默认。"""
        result, captured = self._captured_silence_command(
            {"path": str(self.video), "start_ms": 0, "end_ms": 3000})
        self.assertEqual(result["phase"], "done", result)
        self.assertIn("silencedetect=noise=-35.0dB:d=0.250", " ".join(captured["command"]))

        result, captured = self._captured_silence_command(
            {"path": str(self.video), "start_ms": 0, "end_ms": 3000, "noise_db": 0,
             "min_silence_ms": 0})
        self.assertIn("silencedetect=noise=0.0dB:d=0.000", " ".join(captured["command"]))

    def test_silence_timeout_is_reported_as_failure_not_done(self):
        """超时不是「没检出到静音」：残段 stderr 解析出空区间，报 done 就是假成功。"""
        from voicepack_service import tools_job

        with mock.patch.object(tools_job, "run_cancellable",
                               lambda command, cancelled, **kw: ("timeout", 1, "")):
            result = self._run(lambda: self.ops.silence(
                {"path": str(self.video), "start_ms": 0, "end_ms": 3000}))
        self.assertEqual(result["phase"], "failed", result)
        self.assertEqual(result["error_code"], "tools_clip_silence_timeout")

    def test_silence_child_failure_keeps_its_code(self):
        from voicepack_service import tools_job

        with mock.patch.object(tools_job, "run_cancellable",
                               lambda command, cancelled, **kw: ("failed", 1, "no stream")):
            result = self._run(lambda: self.ops.silence(
                {"path": str(self.video), "start_ms": 0, "end_ms": 3000}))
        self.assertEqual(result["error_code"], "tools_clip_silence_failed")

    def test_speech_ranges_drop_short_and_merge_nearby(self):
        """语音段后处理与旧页面同源（clip_tool_page.py:2730-2753）：分段数会不一样。"""
        # 10 ms 的静音把一段语音切成两半，间隔 <150 ms → 合并回一句
        self.assertEqual(ClipOps._speech_ranges([[1000, 1010]], 0, 3000), [[0, 3000]])
        # 100 ms 的“语音”短于 300 ms → 丢弃（咔哒声不成句）
        self.assertEqual(ClipOps._speech_ranges([[900, 1000], [1100, 1200]], 0, 3000),
                         [[0, 900], [1200, 3000]])
        # 与旧版一致的常规结果：0–1000 与 2000–3000 两段
        self.assertEqual(ClipOps._speech_ranges([[1000, 2000]], 0, 3000),
                         [[0, 1000], [2000, 3000]])


if __name__ == "__main__":
    unittest.main()
