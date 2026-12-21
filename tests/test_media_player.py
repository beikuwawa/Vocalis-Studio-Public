"""Bounded native playback lifecycle regression, isolated from the test runner."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import shutil
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path


def playback_scenario(path: Path, mode: str, loops: int = 1) -> dict:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QFont
    from PySide6.QtMultimedia import QMediaPlayer
    from PySide6.QtWidgets import QApplication
    from voicepack_ui.media_player import AudioPlayer

    app = QApplication([])
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei UI", 10))
    widget = AudioPlayer()
    widget.audio_output.setVolume(0)
    errors = []
    widget.player.errorOccurred.connect(lambda error, message: errors.append(message))
    widget.set_audio(path)

    def wait(predicate, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.processEvents()
            if predicate():
                return
            time.sleep(.005)
        raise TimeoutError("Native playback signal did not arrive")

    print("duration", flush=True)
    if mode == "rapid_sources":
        # Match edit completion: stop/reload old source, select the newly
        # committed WAV twice, and click replay before LoadedMedia arrives.
        with tempfile.TemporaryDirectory(prefix="native_source_switch_") as temporary:
            copies = [Path(temporary) / f"修订 {number}.wav" for number in range(3)]
            for copy in copies:
                shutil.copyfile(path, copy)
            for number in range(loops):
                print("rapid_stop_and_source", number, flush=True)
                widget.stop()
                selected = copies[number % len(copies)]
                widget.set_audio(selected)
                generation = widget._generation
                widget.set_audio(selected)
                assert widget._generation == generation, "Same source unnecessarily reloaded"
                widget.replay()
                print("rapid_wait_playing", number, flush=True)
                wait(lambda: widget.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState)
                print("rapid_wait_end", number, flush=True)
                wait(lambda: widget.player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia, 12)
                assert not widget._want_play, "End of media retained a stale automatic replay request"
            widget.shutdown()
            app.processEvents()
        print("complete", flush=True)
        return {"completed": True, "loops": loops, "mode": mode,
                "plugins": loaded_multimedia_plugins(), "qt_backend": os.environ.get("QT_MEDIA_BACKEND", "default")}
    wait(lambda: widget.player.duration() > 0)
    plugins = loaded_multimedia_plugins()
    print("media_plugins", json.dumps(plugins), flush=True)
    if mode == "sequence":
        for number in range(loops):
            print("sequence_play", number, flush=True)
            widget.toggle_playback()
            wait(lambda: widget.player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia, 12)
            print("sequence_replay", number, flush=True)
            widget.replay()
            wait(lambda: widget.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState)
            wait(lambda: widget.player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia, 12)
            print("sequence_change_source", number, flush=True)
            widget.set_audio(path)
            wait(lambda: widget.player.duration() > 0)
        print("sequence_shutdown", flush=True)
        widget.shutdown()
        app.processEvents()
        print("complete", flush=True)
        return {"completed": True, "loops": loops, "mode": mode, "plugins": plugins,
                "qt_backend": os.environ.get("QT_MEDIA_BACKEND", "default")}
    for number in range(loops):
        print("first_play", number, flush=True)
        widget.toggle_playback()
        wait(lambda: widget.player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia)
        print("restart", number, flush=True)
        widget.toggle_playback()
        wait(lambda: widget.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState)
        print("stop", mode, number, flush=True)
        started = time.monotonic()
        if mode == "native":
            widget.player.stop()
        elif mode == "pause":
            widget.player.pause()
            widget.player.setPosition(0)
        elif mode == "pause_clear":
            widget.player.pause()
            widget.player.setSource(__import__("PySide6.QtCore", fromlist=["QUrl"]).QUrl())
        elif mode == "deferred":
            done = []
            QTimer.singleShot(0, lambda: (widget.player.stop(), done.append(True)))
            wait(lambda: done)
        else:
            widget.stop()
        assert time.monotonic() - started < 1, "Stop blocked the caller"
        print("stopped", number, flush=True)
        if mode == "pause_clear":
            widget.set_audio(path)
            wait(lambda: widget.player.duration() > 0)
        elif mode == "widget":
            assert widget.player.playbackState() == QMediaPlayer.PlaybackState.StoppedState
            wait(lambda: widget.player.duration() > 0)
            assert widget.player.position() == 0
    if mode == "widget":
        print("change_source_while_playing", flush=True)
        widget.toggle_playback()
        wait(lambda: widget.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState)
        widget.set_audio(None)
        assert widget.player.source().isEmpty()
        widget.set_audio(path)
        wait(lambda: widget.player.duration() > 0)
        widget.toggle_playback()
        wait(lambda: widget.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState)
    print("shutdown", flush=True)
    started = time.monotonic()
    widget.shutdown()
    assert time.monotonic() - started < 1, "Shutdown blocked the caller"
    app.processEvents()
    assert not errors, errors
    print("complete", flush=True)
    return {"completed": True, "loops": loops, "mode": mode, "plugins": plugins,
            "qt_backend": os.environ.get("QT_MEDIA_BACKEND", "default")}


def loaded_multimedia_plugins():
    """Record the multimedia DLL actually loaded in this probe process."""
    if os.name != "nt":
        return []
    import ctypes
    from ctypes import wintypes
    kernel, psapi = ctypes.WinDLL("kernel32"), ctypes.WinDLL("psapi")
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    handle = kernel.GetCurrentProcess()
    psapi.EnumProcessModules.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.HMODULE), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    psapi.EnumProcessModules.restype = wintypes.BOOL
    psapi.GetModuleFileNameExW.argtypes = [wintypes.HANDLE, wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
    psapi.GetModuleFileNameExW.restype = wintypes.DWORD
    modules = (wintypes.HMODULE * 2048)()
    needed = wintypes.DWORD()
    if not psapi.EnumProcessModules(handle, modules, ctypes.sizeof(modules), ctypes.byref(needed)):
        return []
    paths = []
    for module in modules[:min(len(modules), needed.value // ctypes.sizeof(wintypes.HMODULE))]:
        buffer = ctypes.create_unicode_buffer(32768)
        if psapi.GetModuleFileNameExW(handle, module, buffer, len(buffer)) and "mediaplugin" in buffer.value.casefold():
            paths.append(buffer.value)
    return paths


def bounded_native_probe(path, *, mode="widget", loops=3, backend=None, timeout=20):
    """Bound the actual multimedia subprocess, including Windows descendants."""
    root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    if backend is not None:
        environment["QT_MEDIA_BACKEND"] = backend
    # Windows venv executables are launchers. Directly invoking their base
    # interpreter avoids a child escaping the Job before its parent is assigned;
    # PYTHONPATH fixes imports to the exact application dependencies. A worktree
    # without its own .venv falls back to the running interpreter's site-packages
    # (sys._base_executable sees the base interpreter, not the venv's site-packages).
    executable = getattr(sys, "_base_executable", sys.executable) if os.name == "nt" else sys.executable
    local_dependencies = root / ".venv" / "Lib" / "site-packages"
    if not local_dependencies.is_dir():
        local_dependencies = Path(sys.prefix) / "Lib" / "site-packages"
    environment["PYTHONPATH"] = os.pathsep.join([str(local_dependencies), str(root)])
    environment["PYTHONNOUSERSITE"] = "1"
    process = subprocess.Popen([executable, "-X", "utf8", "-u", "-B", "-m", "tests.test_media_player",
        "--wait-start", "--scenario", mode, "--audio", str(path), "--loops", str(loops)],
        cwd=root, env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8")
    job = None
    try:
        if os.name == "nt":
            from voicepack_ui.win_job import WindowsJob
            job = WindowsJob()
            job.assign(process.pid)
        try:
            stdout, stderr = process.communicate("start\n", timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            if job:
                job.terminate()
            else:
                process.kill()
            stdout, stderr = process.communicate(timeout=5)
            raise TimeoutError(f"Native playback exceeded {timeout}s\n{stdout}\n{stderr}") from exc
        return subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)
    finally:
        if process.poll() is None:
            if job:
                job.terminate()
            else:
                process.kill()
            process.wait(timeout=5)
        if job:
            job.close()


class MediaPlayerLifecycleTests(unittest.TestCase):
    def test_native_end_restart_immediate_stop_and_close_remain_bounded(self):
        with tempfile.TemporaryDirectory(prefix="audio_lifecycle_test_") as directory:
            audio = Path(directory) / "中文 空格.wav"
            with wave.open(str(audio), "wb") as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(44100)
                output.writeframes(b"\x10\x00\xf0\xff" * 4410)
            result = bounded_native_probe(audio, loops=3, timeout=15)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('"completed": true', result.stdout)

    @unittest.skipUnless(os.name == "nt", "WMF is a Windows native multimedia backend")
    def test_native_pending_replay_survives_fast_source_changes(self):
        with tempfile.TemporaryDirectory(prefix="audio_pending_play_") as directory:
            audio = Path(directory) / "等待加载 中文.wav"
            with wave.open(str(audio), "wb") as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(48000)
                output.writeframes(b"\x10\x00\xf0\xff" * 4800)
            for backend in ("windows", "ffmpeg"):
                with self.subTest(backend=backend):
                    result = bounded_native_probe(audio, mode="rapid_sources", loops=8, backend=backend, timeout=20)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn('"completed": true', result.stdout)


if __name__ == "__main__":
    if "--scenario" in sys.argv:
        parser = argparse.ArgumentParser()
        parser.add_argument("--scenario", required=True)
        parser.add_argument("--audio", type=Path, required=True)
        parser.add_argument("--loops", type=int, default=1)
        parser.add_argument("--wait-start", action="store_true")
        args = parser.parse_args()
        if args.wait_start:
            assert sys.stdin.readline().strip() == "start"
        print(json.dumps(playback_scenario(args.audio, args.scenario, args.loops)), flush=True)
    else:
        unittest.main()
