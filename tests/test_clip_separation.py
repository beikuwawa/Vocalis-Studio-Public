# -*- coding: utf-8 -*-
"""素材处理·去背景音乐：设置/校验/一次性 worker/导出接线（假 worker，不跑真模型）。

真模型验证需在隔离环境配真实权重另行执行。
"""
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
from array import array
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer

from voicepack_backend import clip_separation as sep
from voicepack_service.clip_ops import ClipOps
from voicepack_service.project_ops import ProjectOpsError

ROOT = Path(__file__).resolve().parents[1]
FAKE_WORKER = ROOT / "tests" / "fixtures" / "fake_separation_worker.py"
FAKE_ONNX_WORKER = ROOT / "tests" / "fixtures" / "fake_onnx_separation_worker.py"

_APP = None


def _app():
    global _APP
    if _APP is None:
        _APP = QCoreApplication.instance() or QCoreApplication(sys.argv[:1])
    return _APP


def _write_wav(path: Path, duration_ms: int = 1000, rate: int = 16000,
               amplitude: float = 6000.0) -> None:
    samples = array("h", (int(amplitude * math.sin(2 * math.pi * 440 * i / rate))
                         for i in range(int(rate * duration_ms / 1000))))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(samples.tobytes())


class _SeparationFixture(unittest.TestCase):
    """共享夹具：临时 settings/权重/假 worker 环境。

    默认使用 bs_roformer（Revive2 torch 路线，fake.ckpt + config.yaml）；
    Mini-ONNX 用例见 MiniBackendTests（自带 onnx 夹具与替身 worker）。
    """

    def setUp(self):
        _app()
        self.base = Path(tempfile.mkdtemp(prefix="clip_sep_"))
        self.addCleanup(lambda: shutil.rmtree(self.base, ignore_errors=True))
        self.settings = self.base / "settings"
        self.settings.mkdir()
        models = self.base / "models"
        models.mkdir()
        (models / "fake.ckpt").write_bytes(b"not-a-real-checkpoint")
        (models / "config.yaml").write_text("fake: true\n", encoding="utf-8")
        self.model = models / "fake.ckpt"
        self.python = str(Path(sys.executable))
        env = {
            "VOCALIS_SETTINGS_DIR": str(self.settings),
            "VOCALIS_SEPARATION_BACKEND": "bs_roformer",
            "VOCALIS_SEPARATION_PYTHON": self.python,
            "VOCALIS_SEPARATION_MODEL": str(self.model),
            "VOCALIS_SEPARATION_WORKER_SCRIPT": str(FAKE_WORKER),
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        # revive 后端也做依赖探测；夹具统一以替身放行，
        # 探测语义与缓存由 MiniBackendTests 的专项用例固定。
        probe = mock.patch.object(sep, "_probe_state", return_value=("ok", ""))
        probe.start()
        self.addCleanup(probe.stop)

    def _pump(self, start, timeout_ms=20000):
        self.events = getattr(self, "events", [])
        self.events.clear()
        start()
        loop = QEventLoop()
        tick = QTimer()
        tick.timeout.connect(
            lambda: loop.quit()
            if self.events and self.events[-1][1].get("phase") in
            ("done", "failed", "cancelled") else None)
        tick.start(50)
        guard = QTimer()
        guard.setSingleShot(True)
        guard.timeout.connect(loop.quit)
        guard.start(timeout_ms)
        loop.exec()
        return self.events[-1][1] if self.events else {"phase": "timeout"}

    def _open_timeline(self, path=None, duration_ms=2000):
        self.ops.timeline_open({"path": str(path or self.asset),
                                "duration_ms": duration_ms})


class SeparationBackendTests(_SeparationFixture):
    def test_settings_roundtrip_and_missing_reasons(self):
        status = sep.separation_status()
        self.assertTrue(status["configured"], status)
        self.assertEqual(status["config"], str(self.model.parent / "config.yaml"))
        with mock.patch.dict(os.environ, {"VOCALIS_SEPARATION_PYTHON": ""}), \
                mock.patch.object(sep, "_qsettings_value", return_value=""):
            status = sep.separation_status()
            self.assertFalse(status["configured"])
            self.assertEqual(status["code"], "separation_python_missing")
        with self.assertRaises(ValueError):
            sep.write_settings("", "")

    def test_revive_validation_requires_ckpt_and_config(self):
        missing_model = sep.validate_settings(self.python,
                                              str(self.base / "models" / "missing.ckpt"),
                                              "bs_roformer")
        self.assertEqual(missing_model["code"], "separation_model_missing")
        orphan_dir = self.base / "orphan"
        orphan_dir.mkdir()
        orphan = orphan_dir / "orphan.ckpt"
        orphan.write_bytes(b"fake")
        missing_config = sep.validate_settings(self.python, str(orphan), "bs_roformer")
        self.assertEqual(missing_config["code"], "separation_config_missing")

    def test_estimate_scales_with_duration(self):
        # revive2（旧基线）与 mini（新默认）各自按线性时长缩放。
        self.assertEqual(sep.estimate_seconds(0, "bs_roformer"), 22)
        self.assertEqual(sep.estimate_seconds(10_000, "bs_roformer"), 242)
        self.assertEqual(sep.estimate_seconds(0, "mini_onnx"), 1)
        self.assertEqual(sep.estimate_seconds(10_000, "mini_onnx"), 13)

    def test_validate_output_rejects_silent_short_and_non_pcm16(self):
        good = self.base / "good.wav"
        _write_wav(good, 1000)
        self.assertTrue(sep.validate_output(good, 1000)["ok"])
        silent = self.base / "silent.wav"
        _write_wav(silent, 1000, amplitude=0.0)
        self.assertEqual(sep.validate_output(silent, 1000)["code"],
                         "separation_output_silent")
        short = self.base / "short.wav"
        _write_wav(short, 500)
        self.assertEqual(sep.validate_output(short, 1000)["code"],
                         "separation_output_duration")

    def test_run_separation_returns_vocals_and_converts_pcm16(self):
        source = self.base / "clip.wav"
        _write_wav(source, 1000)
        result = sep.run_separation(source, self.base / "work")
        self.assertTrue(Path(result["vocals"]).is_file())
        converted = self.base / "out.wav"
        sep.convert_to_pcm16(Path(result["vocals"]), converted)
        self.assertTrue(sep.validate_output(converted, 1000)["ok"])

    def test_cancel_kills_hanging_worker(self):
        source = self.base / "clip.wav"
        _write_wav(source, 1000)
        cancel = threading.Event()
        outcome = []

        def run():
            try:
                with mock.patch.dict(os.environ, {"FAKE_SEPARATION_MODE": "hang"}):
                    sep.run_separation(source, self.base / "work", cancel_event=cancel)
            except BaseException as error:  # noqa: BLE001 - 给主线程断言
                outcome.append(str(error))

        thread = threading.Thread(target=run)
        thread.start()
        time.sleep(1.0)
        cancel.set()
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcome, ["separation_cancelled"])


class MiniBackendTests(unittest.TestCase):
    """mini_onnx 后端（默认）——校验、分派、估算。"""

    def setUp(self):
        _app()
        self.base = Path(tempfile.mkdtemp(prefix="clip_sep_mini_"))
        self.addCleanup(lambda: shutil.rmtree(self.base, ignore_errors=True))
        self.settings = self.base / "settings"
        self.settings.mkdir()
        models = self.base / "models"
        models.mkdir()
        (models / "fake.ckpt").write_bytes(b"c")
        (models / "config.yaml").write_text("fake: true\n", encoding="utf-8")
        (models / "freq_weights.onnx").write_bytes(b"onnx")
        self.onnx_model = models / "freq_weights.onnx"
        self.python = str(Path(sys.executable))
        env = {
            "VOCALIS_SETTINGS_DIR": str(self.settings),
            "VOCALIS_SEPARATION_BACKEND": "mini_onnx",
            "VOCALIS_SEPARATION_PYTHON": self.python,
            "VOCALIS_SEPARATION_MODEL": str(self.onnx_model),
            "VOCALIS_SEPARATION_ONNX_WORKER_SCRIPT": str(FAKE_ONNX_WORKER),
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        sep._DEPENDENCY_CACHE.clear()

    def _runtime_ok(self):
        """探测替身：按用例临时生效，避免顶掉缓存逻辑用例。"""
        return mock.patch.object(sep, "_probe_state", return_value=("ok", ""))

    def test_default_backend_and_normalization(self):
        self.assertEqual(sep.DEFAULT_BACKEND, "mini_onnx")
        self.assertEqual(sep.normalize_backend(""), "mini_onnx")
        self.assertEqual(sep.normalize_backend("junk"), "mini_onnx")
        self.assertEqual(sep.normalize_backend("bs_roformer"), "bs_roformer")

    def test_mini_validation_codes(self):
        with self._runtime_ok():
            status = sep.separation_status()
            self.assertTrue(status["configured"], status)
            self.assertEqual(status["backend"], "mini_onnx")
            self.assertEqual(status["config"], "")
        bad_ext = sep.validate_settings(self.python,
                                        str(self.base / "models" / "fake.ckpt"),
                                        "mini_onnx")
        self.assertEqual(bad_ext["code"], "separation_model_not_onnx")
        missing = sep.validate_settings(self.python, "", "mini_onnx")
        self.assertEqual(missing["code"], "separation_model_missing")
        with mock.patch.object(sep, "_probe_state",
                               return_value=("failed", "No module named 'numpy'")):
            status = sep.separation_status()
            self.assertFalse(status["configured"])
            self.assertEqual(status["code"], "separation_onnxruntime_missing")
            # B4：失败模块名必须进 detail，用户才能看到缺的是 numpy 不是 onnxruntime。
            self.assertIn("numpy", status["detail"])

    def _wait_probe(self, python, backend, want_state, timeout=8.0):
        """后台探测是异步的：轮询到目标状态（B7 用例共用）。"""
        deadline = time.monotonic() + timeout
        state = None
        while time.monotonic() < deadline:
            state, _ = sep._probe_state(python, backend)
            if state == want_state:
                return state
            time.sleep(0.02)
        self.fail("probe never reached %s (last=%s)" % (want_state, state))

    def test_dependency_probe_covers_all_modules_and_caches(self):
        # B4+B7：探测一次 import 全部依赖、后台回填缓存、成功结果不过期。
        sep._DEPENDENCY_CACHE.clear()
        with mock.patch.object(sep.subprocess, "run",
                               return_value=mock.Mock(returncode=0)) as run:
            started = time.monotonic()
            state, _ = sep._probe_state(self.python, sep.BACKEND_MINI)
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 0.1, "首次调用必须 100ms 内返回")
            self.assertEqual(state, "checking")
            self._wait_probe(self.python, sep.BACKEND_MINI, "ok")
            # 后台异步：探测命令在池线程里发生，等回填后再断言命令形状。
            command = run.call_args[0][0]
            self.assertIn("import onnxruntime, numpy, soundfile, scipy", command[-1])
            with mock.patch.object(sep.subprocess, "run") as run2:
                state, _ = sep._probe_state(self.python, sep.BACKEND_MINI)
                self.assertEqual(state, "ok")
                run2.assert_not_called()  # 成功缓存不过期：不再起子进程
        with mock.patch.object(sep.subprocess, "run",
                               return_value=mock.Mock(
                                   returncode=1,
                                   stderr="ModuleNotFoundError: No module named 'numpy'")):
            sep._DEPENDENCY_CACHE.clear()
            self._wait_probe(self.python, sep.BACKEND_MINI, "failed")
            state, detail = sep._probe_state(self.python, sep.BACKEND_MINI)
            self.assertEqual(state, "failed")
            self.assertIn("numpy", detail)
        sep._DEPENDENCY_CACHE.clear()

    def test_failed_probe_expires_and_reprobes(self):
        # B7：失败结果 60 秒过期重探，成功结果不过期（时间戳进缓存）。
        sep._DEPENDENCY_CACHE.clear()
        key = (self.python, sep.BACKEND_MINI)
        sep._DEPENDENCY_CACHE[key] = {"state": "failed", "detail": "x",
                                      "ts": time.monotonic() - 61.0}
        with mock.patch.object(sep.subprocess, "run",
                               return_value=mock.Mock(returncode=0)):
            state, _ = sep._probe_state(self.python, sep.BACKEND_MINI)
            self.assertEqual(state, "checking", "过期失败缓存必须触发重探")
            self._wait_probe(self.python, sep.BACKEND_MINI, "ok")
        sep._DEPENDENCY_CACHE.clear()

    def test_revive_backend_probe_covers_torch_stack(self):
        # B4 对称性：revive 校验也要探测 torch 栈，缺依赖在设置页就能看到。
        sep._DEPENDENCY_CACHE.clear()
        with mock.patch.object(sep.subprocess, "run",
                               return_value=mock.Mock(
                                   returncode=1,
                                   stderr="ModuleNotFoundError: No module named 'torch'")):
            state = sep.validate_settings(self.python,
                                          str(self.base / "models" / "fake.ckpt"),
                                          "bs_roformer")
            self.assertEqual(state["configured"], None)
            self.assertEqual(state["code"], "separation_checking")
            self._wait_probe(self.python, sep.BACKEND_REVIVE, "failed")
            state = sep.validate_settings(self.python,
                                          str(self.base / "models" / "fake.ckpt"),
                                          "bs_roformer")
            self.assertFalse(state["configured"])
            self.assertEqual(state["code"], "separation_deps_missing")
            self.assertIn("torch", state["detail"])
        sep._DEPENDENCY_CACHE.clear()

    def test_mini_worker_dispatch_shape(self):
        command = sep._worker_command(self.python, Path("in.wav"), self.base,
                                      str(self.onnx_model), Path("nope.yaml"),
                                      sep.BACKEND_MINI)
        # 夹具给了 ENV_ONNX_WORKER_SCRIPT → 命令头 = [python, 替身脚本]
        self.assertEqual(command[0], self.python)
        self.assertTrue(command[1].endswith("fake_onnx_separation_worker.py"))
        self.assertNotIn("--config", command)
        with mock.patch.dict(os.environ, {"VOCALIS_SEPARATION_ONNX_WORKER_SCRIPT": ""}):
            command = sep._worker_command(self.python, Path("in.wav"), self.base,
                                          str(self.onnx_model), Path("nope.yaml"),
                                          sep.BACKEND_MINI)
            joined = " ".join(command)
            self.assertIn("-m voicepack_backend.clip_separation_onnx_worker", joined)

    def test_run_separation_dispatches_to_onnx_worker(self):
        source = self.base / "clip.wav"
        _write_wav(source, 1000)
        with self._runtime_ok():
            result = sep.run_separation(source, self.base / "work")
        self.assertTrue(Path(result["vocals"]).is_file())
        converted = self.base / "out.wav"
        sep.convert_to_pcm16(Path(result["vocals"]), converted)
        self.assertTrue(sep.validate_output(converted, 1000)["ok"])

    def test_estimate_params_per_backend(self):
        self.assertEqual(sep.estimate_params("mini_onnx"), (1.0, 1.2))
        self.assertEqual(sep.estimate_params("bs_roformer"), (22.0, 22.0))
        self.assertEqual(sep.estimate_seconds(10_000, "mini_onnx"), 13)
        self.assertEqual(sep.estimate_seconds(10_000, "bs_roformer"), 242)


class ClipOpsBackendFieldTests(MiniBackendTests):
    """separation.get/set 的 backend 字段（缺省 mini_onnx，旧请求兼容）。"""

    def test_separation_get_reports_backend_and_estimates(self):
        with self._runtime_ok():
            ops = ClipOps()
            status = ops.separation_get()
            self.assertEqual(status["backend"], "mini_onnx")
            self.assertEqual(status["estimate_load_seconds"], 1.0)
            self.assertEqual(status["estimate_factor"], 1.2)

    def test_separation_set_without_backend_defaults_to_mini(self):
        with self._runtime_ok():
            ops = ClipOps()
            status = ops.separation_set({"python": self.python,
                                         "model": str(self.onnx_model)})
            self.assertEqual(status["backend"], "mini_onnx")
            self.assertTrue(status["configured"], status)

    def test_separation_set_with_backend_switches_and_persists(self):
        with self._runtime_ok():
            ops = ClipOps()
            # 撤环境覆盖走 INI 真值链（env 优先级高于偏好，属既定语义）。
            with mock.patch.dict(os.environ, {key: "" for key in (
                    "VOCALIS_SEPARATION_BACKEND", "VOCALIS_SEPARATION_MODEL",
                    "VOCALIS_SEPARATION_PYTHON")}):
                status = ops.separation_set({"python": self.python,
                                             "model": str(self.base / "models" / "fake.ckpt"),
                                             "backend": "bs_roformer"})
                self.assertEqual(status["backend"], "bs_roformer")
                again = ClipOps().separation_get()
                self.assertEqual(again["backend"], "bs_roformer")
                back = ops.separation_set({"python": self.python,
                                           "model": str(self.onnx_model)})
                self.assertEqual(back["backend"], "mini_onnx")


class ClipExportSeparationTests(_SeparationFixture):
    """ClipOps 导出接线：wav_separated 分段导出、防重名、取消清半成品。"""

    def setUp(self):
        super().setUp()
        self.library = self.base / "lib"
        self.asset = self.library / "clips" / "说话人甲" / "训练素材" / "clip-0001.wav"
        _write_wav(self.asset, 2000)
        self.out = self.base / "out"
        env = {"VOICEWT_CLIP_LIBRARY": str(self.library)}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ops = ClipOps()
        self.events = []
        self.ops.bind_events(lambda op, payload: self.events.append((op, dict(payload))))

    def test_export_writes_only_vocals_pcm16(self):
        self._open_timeline()
        result = self._pump(lambda: self.ops.export_start({
            "ranges": [[0, 2000]], "folder": str(self.out), "prefix": "sep",
            "format": "wav_separated", "naming": "auto"}))
        self.assertEqual(result["phase"], "done", result)
        files = sorted(self.out.glob("*.wav"))
        self.assertEqual([p.name for p in files], ["sep-1.wav"])
        self.assertEqual(files[0].read_bytes()[:4], b"RIFF")
        check = sep.validate_output(files[0], 2000)
        self.assertTrue(check["ok"], check)
        self.assertFalse((self.out / "sep-1_instrumental.wav").exists())

    def test_export_never_overwrites_existing_target(self):
        self._open_timeline()
        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / "sep-1.wav").write_bytes(b"keep me")
        result = self._pump(lambda: self.ops.export_start({
            "ranges": [[0, 1000]], "folder": str(self.out), "prefix": "sep",
            "format": "wav_separated", "naming": "auto"}))
        self.assertEqual(result["phase"], "done", result)
        self.assertEqual((self.out / "sep-1.wav").read_bytes(), b"keep me")
        self.assertEqual(sorted(p.name for p in self.out.glob("*.wav")),
                         ["sep-1.wav", "sep-2.wav"])

    def test_unconfigured_export_is_refused(self):
        self._open_timeline()
        with mock.patch.dict(os.environ, {"VOCALIS_SEPARATION_PYTHON": ""}), \
                mock.patch.object(sep, "_qsettings_value", return_value=""):
            with self.assertRaises(ProjectOpsError) as caught:
                self.ops.export_start({
                    "ranges": [[0, 1000]], "folder": str(self.out), "prefix": "sep",
                    "format": "wav_separated", "naming": "auto"})
        self.assertEqual(caught.exception.code, "separation_python_missing")

    def test_cancel_removes_partial_outputs(self):
        self._open_timeline()
        with mock.patch.dict(os.environ, {"FAKE_SEPARATION_MODE": "hang"}):
            self.events.clear()
            self.ops.export_start({
                "ranges": [[0, 1000]], "folder": str(self.out), "prefix": "sep",
                "format": "wav_separated", "naming": "auto"})
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                _app().processEvents()
                if any(str(payload.get("stage", "")).startswith("separation")
                       for _, payload in self.events):
                    break
                time.sleep(0.05)
            self.ops.cancel()
            deadline = time.monotonic() + 20
            terminal = None
            while time.monotonic() < deadline:
                _app().processEvents()
                if self.events and self.events[-1][1].get("phase") in (
                        "done", "failed", "cancelled"):
                    terminal = self.events[-1][1]
                    break
                time.sleep(0.05)
        self.assertEqual((terminal or {}).get("phase"), "cancelled", terminal)
        self.assertEqual(list(self.out.glob("*.wav")), [])
        leftovers = [p for p in (self.out / ".vocalis-sep-tmp").glob("*")
                     if p.is_dir()]
        self.assertEqual(leftovers, [], "取消后半成品临时目录改到导出目录下后必须清掉")
        self.assertFalse((self.out / ".vocalis-sep-tmp").exists(),
                         "用完即删：隐藏 scratch 父目录也必须移除")

    def test_scratch_root_same_volume_as_target(self):
        # B3：mkdtemp 必须带 dir= 指向导出目录下的隐藏子目录——scratch 与
        # target 恒同卷（os.replace 不跨卷），且不再落系统 TEMP。
        self._open_timeline()
        captured = {}
        real_mkdtemp = tempfile.mkdtemp

        def spy(*args, **kwargs):
            captured["dir"] = kwargs.get("dir")
            return real_mkdtemp(*args, **kwargs)

        with mock.patch("tempfile.mkdtemp", side_effect=spy):
            result = self._pump(lambda: self.ops.export_start({
                "ranges": [[0, 2000]], "folder": str(self.out), "prefix": "sep",
                "format": "wav_separated", "naming": "auto"}))
        self.assertEqual(result["phase"], "done", result)
        scratch_dir = captured.get("dir")
        self.assertIsNotNone(scratch_dir, "mkdtemp 必须带 dir=")
        scratch_dir = Path(scratch_dir)
        self.assertEqual(scratch_dir, self.out / ".vocalis-sep-tmp")
        # 与 target（out 下的成品 WAV）恒同卷：scratch 就在导出目录下。
        # 成品仍就位、scratch 用完即删。
        self.assertTrue((self.out / "sep-1.wav").exists())
        self.assertFalse((self.out / ".vocalis-sep-tmp").exists())

    def test_plain_wav_export_creates_no_scratch(self):
        # B3：普通（非分离）导出不得在导出目录建任何 scratch。
        self._open_timeline()
        result = self._pump(lambda: self.ops.export_start({
            "ranges": [[0, 2000]], "folder": str(self.out), "prefix": "plain",
            "format": "wav", "naming": "auto", "write_list": False}))
        self.assertEqual(result["phase"], "done", result)
        self.assertEqual([p.name for p in self.out.glob("*.wav")], ["plain-1.wav"])
        self.assertFalse((self.out / ".vocalis-sep-tmp").exists())


class BatchSeparationTests(_SeparationFixture):
    """整批一个 worker、逐项失败隔离、中途取消保留已完成段。"""

    def setUp(self):
        super().setUp()
        self.library = self.base / "lib"
        self.asset = self.library / "clips" / "说话人甲" / "训练素材" / "clip-0001.wav"
        _write_wav(self.asset, 3000)
        self.out = self.base / "out"
        env = {"VOICEWT_CLIP_LIBRARY": str(self.library)}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ops = ClipOps()
        self.events = []
        self.ops.bind_events(lambda op, payload: self.events.append((op, dict(payload))))

    def _export(self, ranges, timeout_ms=30000):
        self._open_timeline(duration_ms=3000)
        return self._pump(lambda: self.ops.export_start({
            "ranges": ranges, "folder": str(self.out), "prefix": "sep",
            "format": "wav_separated", "naming": "auto"}), timeout_ms)

    def test_batch_two_segments_one_worker(self):
        result = self._export([[0, 1000], [2000, 3000]])
        self.assertEqual(result["phase"], "done", result)
        files = sorted(self.out.glob("*.wav"))
        self.assertEqual([p.name for p in files], ["sep-1.wav", "sep-2.wav"])
        for path in files:
            self.assertTrue(sep.validate_output(path, 1000)["ok"], path)

    def test_batch_item_failure_does_not_affect_others(self):
        with mock.patch.dict(os.environ, {"FAKE_SEPARATION_MODE": "fail_second"}):
            result = self._export([[0, 1000], [1000, 2000], [2000, 3000]])
        self.assertEqual(result["phase"], "done", result)
        self.assertEqual(sorted(p.name for p in self.out.glob("*.wav")),
                         ["sep-1.wav", "sep-3.wav"])

    def test_batch_failure_rows_are_structured(self):
        # B8：校验失败行 code/detail 独立成字段（reason 保留拼接式显示文本）；
        # worker 报失败行同样结构化（code=separation_worker_failed）。
        self._open_timeline(duration_ms=3000)
        with mock.patch.dict(os.environ, {"FAKE_SEPARATION_MODE": "silent"}):
            result = self._export([[0, 1000], [1000, 2000]])
        self.assertEqual(result["phase"], "done", result)
        failures = (result.get("result") or {}).get("failures") or []
        self.assertEqual(len(failures), 2, failures)
        for row in failures:
            self.assertEqual(row["code"], "separation_output_silent")
            self.assertEqual(row["reason_code"], "separation_output_silent")
        self.assertEqual([p.name for p in self.out.glob("*.wav")], [])

    def test_batch_duplicate_rows_ignored(self):
        # M1：worker 重复行被按索引去重——成功项不被二次 finalize 改判失败。
        with mock.patch.dict(os.environ, {"FAKE_SEPARATION_MODE": "dup"}):
            result = self._export([[0, 1000], [1000, 2000]])
        self.assertEqual(result["phase"], "done", result)
        files = sorted(self.out.glob("*.wav"))
        self.assertEqual([p.name for p in files], ["sep-1.wav", "sep-2.wav"])
        result_payload = (result.get("result") or {})
        self.assertEqual(result_payload.get("files") or [], result_payload.get("files"),
                         "结果载荷可读")
        self.assertFalse(any(row.get("code") == "separation_output_invalid"
                             for row in (result_payload.get("failures") or [])),
                         "重复行不得改判失败")

    def test_batch_unknown_index_recorded(self):
        # M2：越界索引写入 failures（code=unexpected_index），不静默消失。
        with mock.patch.dict(os.environ, {"FAKE_SEPARATION_MODE": "wild_index"}):
            result = self._export([[0, 1000], [1000, 2000]])
        self.assertEqual(result["phase"], "done", result)
        payload = (result.get("result") or {})
        files = payload.get("files") or []
        self.assertEqual(len(files), 2, files)
        failures = payload.get("failures") or []
        self.assertEqual(len(failures), 2, failures)
        for row in failures:
            self.assertEqual(row["code"], "unexpected_index")
            self.assertEqual(row["filename"], "index-99")
        self.assertEqual(sorted(p.name for p in self.out.glob("*.wav")),
                         ["sep-1.wav", "sep-2.wav"])

    def test_batch_cancel_keeps_completed_segments(self):
        self.events.clear()
        with mock.patch.dict(os.environ, {"FAKE_SEPARATION_MODE": "hang_after_first"}):
            self._open_timeline(duration_ms=3000)
            self.ops.export_start({
                "ranges": [[0, 1000], [1000, 2000], [2000, 3000]],
                "folder": str(self.out), "prefix": "sep",
                "format": "wav_separated", "naming": "auto"})
            deadline = time.monotonic() + 30
            terminal = None
            cancelled_sent = False
            while time.monotonic() < deadline:
                _app().processEvents()
                if not cancelled_sent and (self.out / "sep-1.wav").is_file():
                    self.ops.cancel()
                    cancelled_sent = True
                if self.events and self.events[-1][1].get("phase") in (
                        "done", "failed", "cancelled"):
                    terminal = self.events[-1][1]
                    break
                time.sleep(0.05)
        self.assertEqual((terminal or {}).get("phase"), "cancelled", terminal)
        self.assertTrue((self.out / "sep-1.wav").is_file(), "已完成段必须保留")
        self.assertFalse((self.out / "sep-2.wav").exists())
        # 半成品 scratch = 导出目录/.vocalis-sep-tmp/clipsep_*，
        # TEMP 根不再有产品创建的 clipsep_*；全局 TEMP 扫描针对的是被取代的
        # 结构，且会误吃真实 TEMP 里既有实现留下的陈年残留（曾因隔离 TEMP
        # 复跑即绿、产品代码无缺陷而确认）。这里固定新契约位置：取消后导出
        # 目录下不得残留 .vocalis-sep-tmp（scratch 已 rmtree 且 sep_root 已被 rmdir）。
        self.assertFalse(
            (self.out / ".vocalis-sep-tmp").exists(),
            "取消后半成品临时目录必须清掉")


class MiniBatchWorkerTests(unittest.TestCase):
    """run_separation_batch 直连清单协议（假 ONNX worker）。"""

    def setUp(self):
        _app()
        self.base = Path(tempfile.mkdtemp(prefix="clip_batch_mini_"))
        self.addCleanup(lambda: shutil.rmtree(self.base, ignore_errors=True))
        env = {
            "VOCALIS_SEPARATION_BACKEND": "mini_onnx",
            "VOCALIS_SEPARATION_PYTHON": str(Path(sys.executable)),
            "VOCALIS_SEPARATION_MODEL": str(self.base / "freq_weights.onnx"),
            "VOCALIS_SEPARATION_ONNX_WORKER_SCRIPT": str(FAKE_ONNX_WORKER),
        }
        (self.base / "freq_weights.onnx").write_bytes(b"onnx")
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        runtime = mock.patch.object(sep, "_probe_state", return_value=("ok", ""))
        runtime.start()
        self.addCleanup(runtime.stop)
        sep._DEPENDENCY_CACHE.clear()

    def test_batch_manifest_two_items(self):
        seg_a = self.base / "a.wav"
        seg_b = self.base / "b.wav"
        _write_wav(seg_a, 1000)
        _write_wav(seg_b, 800)
        out_a = self.base / "wa" / "vocals_raw.wav"
        out_b = self.base / "wb" / "vocals_raw.wav"
        out_a.parent.mkdir(parents=True)
        out_b.parent.mkdir(parents=True)
        manifest = self.base / "manifest.json"
        manifest.write_text(json.dumps({"items": [
            {"index": 0, "input": str(seg_a), "output": str(out_a)},
            {"index": 1, "input": str(seg_b), "output": str(out_b)}]}),
            encoding="utf-8")
        got = []
        result = sep.run_separation_batch(
            manifest, on_item=lambda i, p: got.append((i, bool(p.get("ok")))))
        self.assertEqual(sorted(result["handled"]), [0, 1])
        self.assertEqual(got, [(0, True), (1, True)])
        for path, expected in ((out_a, 1000), (out_b, 800)):
            converted = path.with_name("c.wav")
            sep.convert_to_pcm16(path, converted)
            self.assertTrue(sep.validate_output(converted, expected)["ok"], path)

    def test_batch_cancel_between_items(self):
        seg_a = self.base / "a.wav"
        seg_b = self.base / "b.wav"
        _write_wav(seg_a, 1000)
        _write_wav(seg_b, 800)
        out_a = self.base / "wa" / "vocals_raw.wav"
        out_b = self.base / "wb" / "vocals_raw.wav"
        out_a.parent.mkdir(parents=True)
        out_b.parent.mkdir(parents=True)
        manifest = self.base / "manifest.json"
        manifest.write_text(json.dumps({"items": [
            {"index": 0, "input": str(seg_a), "output": str(out_a)},
            {"index": 1, "input": str(seg_b), "output": str(out_b)}]}),
            encoding="utf-8")
        cancel = threading.Event()
        got = []

        def on_item(index, payload):
            got.append(index)
            if index == 0:
                cancel.set()

        with mock.patch.dict(os.environ, {"FAKE_ONNX_SEPARATION_ITEM_DELAY": "0.8"}):
            with self.assertRaises(RuntimeError) as caught:
                sep.run_separation_batch(manifest, cancel_event=cancel,
                                         on_item=on_item)
        self.assertEqual(str(caught.exception), "separation_cancelled")
        self.assertEqual(got, [0])
        self.assertTrue(out_a.is_file(), "已完成项必须保留")
        # in-flight 项的落盘与清理归调用方（导出流在 finally 清 scratch，
        # BatchSeparationTests.test_batch_cancel_keeps_completed_segments 已覆盖）。


class OnnxWorkerImportFailureTests(unittest.TestCase):
    """B4：真缺依赖的环境里 worker 必须输出结构化错误（stdout 末行 JSON）。

    用 --without-pip venv（只有标准库，必缺 numpy）实跑 worker 模块；
    不下载、不安装任何包。
    """

    def test_worker_reports_import_failure_structured(self):
        venv_dir = Path(tempfile.mkdtemp(prefix="sep_venv_"))
        self.addCleanup(lambda: shutil.rmtree(venv_dir, ignore_errors=True))
        creation = subprocess.run(
            [sys.executable, "-m", "venv", "--without-pip", str(venv_dir)],
            capture_output=True, text=True, timeout=120)
        self.assertEqual(creation.returncode, 0, creation.stderr)
        venv_python = venv_dir / "Scripts" / "python.exe"
        self.assertTrue(venv_python.is_file())
        probe = subprocess.run(
            [str(venv_python), "-m", "voicepack_backend.clip_separation_onnx_worker",
             "--model", "whatever.onnx"],
            capture_output=True, text=True, timeout=60,
            cwd=str(ROOT), stdin=subprocess.DEVNULL)
        lines = [line for line in probe.stdout.splitlines() if line.strip()]
        self.assertTrue(lines, probe.stderr)
        payload = json.loads(lines[-1])
        self.assertFalse(payload["ok"])
        self.assertIn("import failed", payload["error"])
        self.assertIn("numpy", payload["error"])


class MelBandBackendTests(MiniBackendTests):
    """第三个后端（mel_band）：枚举/探测/命令分派/耗时估计都要与旧两条并行存在。"""

    def _ckpt(self):
        path = self.base / "models" / "MelBandRoformer.ckpt"
        if not path.is_file():
            path.write_bytes(b"ckpt")
        (path.parent / "config.yaml").write_text("model: {}\n", encoding="utf-8")
        return path

    def test_backend_enumeration_keeps_old_values(self):
        self.assertEqual(sep.BACKENDS, ("mini_onnx", "bs_roformer", "mel_band"))
        self.assertEqual(sep.normalize_backend("mel_band"), "mel_band")
        # 旧配置值与环境变量一个都不能变。
        self.assertEqual(sep.normalize_backend("bs_roformer"), "bs_roformer")
        self.assertEqual(sep.normalize_backend(""), "mini_onnx")
        self.assertEqual(sep.DEFAULT_BACKEND, "mini_onnx")

    def test_probe_snippet_per_backend(self):
        self.assertEqual(sep.probe_snippet("mel_band"), "import torch, mel_band_roformer")
        self.assertEqual(sep.probe_snippet("bs_roformer"), "import torch, bs_roformer")
        self.assertIn("onnxruntime", sep.probe_snippet("mini_onnx"))

    def test_validate_melband_requires_ckpt_and_config(self):
        ckpt = self._ckpt()
        with mock.patch.object(sep, "_probe_state", return_value=("ok", "")):
            state = sep.validate_settings(self.python, str(ckpt), "mel_band")
            self.assertTrue(state["configured"], state)
            (ckpt.parent / "config.yaml").unlink()
            state = sep.validate_settings(self.python, str(ckpt), "mel_band")
            self.assertEqual(state["code"], "separation_config_missing")
            (ckpt.parent / "config.yaml").write_text("model: {}\n", encoding="utf-8")
        # 缺的是 melband 包（不是 bs_roformer）：给单独的稳定码，提示才能指对命令。
        with mock.patch.object(sep, "_probe_state",
                               return_value=("failed", "No module named 'mel_band_roformer'")):
            state = sep.validate_settings(self.python, str(ckpt), "mel_band")
            self.assertEqual(state["code"], "separation_melband_deps_missing")
            self.assertIn("mel_band_roformer", state["detail"])

    def test_worker_commands_dispatch_melband(self):
        ckpt = self._ckpt()
        single = sep._worker_command(self.python, Path("in.wav"), Path("out"),
                                     str(ckpt), ckpt.parent / "config.yaml", "mel_band")
        joined = " ".join(single)
        self.assertIn("voicepack_backend.clip_separation_melband_worker", joined)
        self.assertIn("--config", joined)
        batch = sep._batch_worker_command(self.python, Path("m.json"), str(ckpt),
                                          ckpt.parent / "config.yaml", "mel_band")
        self.assertIn("clip_separation_melband_worker", " ".join(batch))
        # 旧路线分派不变。
        revive = sep._worker_command(self.python, Path("in.wav"), Path("out"),
                                     str(ckpt), ckpt.parent / "config.yaml", "bs_roformer")
        self.assertIn("voicepack_backend.clip_separation_worker", " ".join(revive))
        self.assertNotIn("melband", " ".join(revive))

    def test_estimate_per_backend_is_separate(self):
        self.assertEqual(sep.estimate_params("mini_onnx"), (1.0, 1.2))
        self.assertEqual(sep.estimate_params("bs_roformer"), (22.0, 22.0))
        # Mel-Band 是实测值（10s/44.1k/立体声：加载 21.6s、13.2x 实时）。
        self.assertEqual(sep.estimate_params("mel_band"), (21.6, 13.2))
        self.assertTrue(sep.estimate_known("mel_band"))

    def test_unknown_backend_before_measurement_says_so(self):
        # 未测得时不编造数字：把系数按 0 处理时 estimate_known 必须是 False。
        with mock.patch.object(sep, "MELBAND_ESTIMATE_FACTOR", 0.0):
            self.assertFalse(sep.estimate_known("mel_band"))
        self.assertTrue(sep.estimate_known("mini_onnx"))

    def test_status_payload_carries_estimate_known(self):
        ckpt = self._ckpt()
        from voicepack_service.clip_ops import ClipOps
        with mock.patch.object(sep, "_probe_state", return_value=("ok", "")):
            with mock.patch.dict(os.environ, {"VOCALIS_SEPARATION_BACKEND": "mel_band",
                                              "VOCALIS_SEPARATION_MODEL": str(ckpt)}):
                status = ClipOps().separation_get()
        self.assertEqual(status["backend"], "mel_band")
        self.assertEqual(status["estimate_load_seconds"], 21.6)
        self.assertEqual(status["estimate_factor"], 13.2)
        self.assertTrue(status["estimate_known"])


if __name__ == "__main__":
    unittest.main()

