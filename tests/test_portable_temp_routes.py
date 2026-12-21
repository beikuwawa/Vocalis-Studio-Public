"""Small path-routing checks; mocked tools never install or load a model."""
import hashlib
import os
import struct
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend.application_paths import ApplicationDataError, ApplicationPaths
from voicepack_backend import deployment, pip_fallback, reference_audio, runtime_probe, tool_packages


class PortableTemporaryRoutesTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(__file__).resolve().parents[1] / "verification" / "test_tmp"
        scratch.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(prefix="portable routes ", dir=str(scratch))
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.paths = ApplicationPaths(self.root / "应用 目录")

    def test_pip_isolated_receives_explicit_portable_cache(self):
        calls = []
        with patch.object(pip_fallback, "get_app_paths", return_value=self.paths):
            result = pip_fallback.run_fallback("requirements.txt",
                run_pip=lambda args: (calls.append(args) or (0, "done")))
        self.assertEqual(result["decision"], "installed")
        args = calls[0]
        self.assertIn("--isolated", args)
        self.assertEqual(args[args.index("--cache-dir") + 1], str(self.paths.cache_dir / "pip"))

    def test_pip_preserves_explicit_cache_and_stages_under_application(self):
        calls = []
        def run(args):
            calls.append(args)
            if "download" in args:
                staging = Path(args[args.index("--dest") + 1])
                self.assertEqual(staging.parent, self.paths.temp_dir)
                self.assertTrue(staging.is_dir())
                return 1, "test: offline download failure"
            return 1, "ERROR: [Errno 13] Permission denied: 'shiboken6/concrt140.dll'"
        with patch.object(pip_fallback, "get_app_paths", return_value=self.paths):
            result = pip_fallback.run_fallback("requirements.txt", cache_dir="caller-cache", run_pip=run)
        self.assertEqual(result["decision"], "failed")
        self.assertEqual(len(calls), 2)
        for args in calls:
            self.assertEqual(args[args.index("--cache-dir") + 1], "caller-cache")
        self.assertFalse(list(self.paths.temp_dir.glob("voicewt-pip-fallback-*")))

    def test_pip_subprocess_environment_is_process_local(self):
        before = dict(os.environ)
        done = types.SimpleNamespace(returncode=0, stdout="done", stderr="")
        with patch.object(pip_fallback, "get_app_paths", return_value=self.paths), \
                patch.object(pip_fallback.subprocess, "run", return_value=done) as run:
            self.assertEqual(pip_fallback._default_run_pip(["fake", "pip"])[0], 0)
            self.assertTrue(pip_fallback._default_verify_imports(("fake_module",))[0])
        for call in run.call_args_list:
            env = call.kwargs["env"]
            self.assertEqual(env["TEMP"], str(self.paths.temp_dir))
            self.assertEqual(env["PIP_CACHE_DIR"], str(self.paths.cache_dir / "pip"))
        self.assertEqual(dict(os.environ), before)

    def _decode_with_fake_ffmpeg(self, work_dir=None):
        ffmpeg = self.root / "fake ffmpeg.exe"
        ffmpeg.write_bytes(b"inert fixture")
        seen = []
        class Process:
            returncode = 0
            def poll(self): return 0
            def wait(self): return 0
        def launch(command, **kwargs):
            seen.append(kwargs)
            Path(command[-1]).write_bytes(struct.pack("<f", .1) * 64000)
            return Process()
        with patch.object(reference_audio, "get_app_paths", return_value=self.paths), \
                patch.object(reference_audio.subprocess, "Popen", side_effect=launch):
            frames, _ = reference_audio._ffmpeg_frames(self.root / "fake.mp3", ffmpeg, 5, None, work_dir)
        self.assertEqual(frames, 64000)
        self.assertEqual(seen[0]["env"]["TEMP"], str(self.paths.temp_dir))
        self.assertFalse(Path(seen[0]["cwd"]).exists())
        return Path(seen[0]["cwd"]).parent

    def test_reference_default_decoder_temp_belongs_to_application(self):
        self.assertEqual(self._decode_with_fake_ffmpeg(), self.paths.temp_dir)

    def test_reference_explicit_project_workdir_is_preserved(self):
        work_dir = self.root / "project work"
        work_dir.mkdir()
        self.assertEqual(self._decode_with_fake_ffmpeg(work_dir), work_dir)

    def test_unwritable_directory_fails_without_system_temp_fallback(self):
        with patch.object(self.paths, "ensure_directory", side_effect=ApplicationDataError("不可写")), \
                patch.object(pip_fallback, "get_app_paths", return_value=self.paths):
            run = unittest.mock.Mock()
            result = pip_fallback.run_fallback("requirements.txt", run_pip=run)
        self.assertEqual(result["decision"], "failed")
        self.assertIn("不可写", result["reason"])
        run.assert_not_called()

    def test_posix_archive_snapshot_uses_portable_temp(self):
        archive = self.root / "inert.zip"
        archive.write_bytes(b"inert fixture")
        proxy = types.SimpleNamespace(**{name: getattr(os, name) for name in dir(os)})
        proxy.name = "posix"
        original = tempfile.TemporaryFile
        directories = []
        def temporary_file(*args, **kwargs):
            directories.append(kwargs.get("dir"))
            return original(*args, **kwargs)
        with patch.object(tool_packages, "os", proxy), \
                patch.object(tool_packages, "get_app_paths", return_value=self.paths), \
                patch.object(tool_packages.tempfile, "TemporaryFile", side_effect=temporary_file), \
                patch.object(tool_packages, "_hash_stream", side_effect=RuntimeError("stop before ZIP parsing")):
            with self.assertRaisesRegex(tool_packages.ToolPackageError, "stop before ZIP"):
                tool_packages.inspect_package(archive)
        self.assertEqual(directories, [str(self.paths.temp_dir)])

    def test_runtime_probe_inherits_portable_temp_preserves_explicit_cache(self):
        output = self.root / "probe.json"
        seen = {}
        def capabilities(_root):
            seen.update(os.environ)
            return {"test": "no model loaded"}
        with patch.dict(os.environ), \
                patch("voicepack_backend.application_paths.get_app_paths", return_value=self.paths), \
                patch("voicepack_backend.asr.asr_capabilities", side_effect=capabilities), \
                patch("sys.argv", ["runtime_probe", "--gsv-root", str(self.root), "--output", str(output),
                                   "--asr-capabilities"]):
            runtime_probe.main()
        self.assertTrue(output.is_file())
        self.assertEqual(seen["TEMP"], str(self.paths.temp_dir))
        self.assertEqual(seen["TORCH_HOME"], str(self.root / ".probe_cache/runtime_cache/torch"))
        self.assertEqual(seen["HF_HUB_CACHE"],
                         str(self.root / ".probe_cache/runtime_cache/huggingface/hub"))

    def test_deployment_default_source_candidate_is_app_cache(self):
        self.assertEqual(deployment.DEFAULT_CACHE,
            ApplicationPaths().cache_dir / "huggingface/hub/models--Systran--faster-whisper-large-v3/snapshots" /
            deployment.HF_REVISION)

    def test_integrity_playback_copy_uses_portable_temp(self):
        from voicepack_ui import media_player
        source = self.root / "音频 source.wav"
        data = b"inert fixture for integrity copy, no decoding"
        source.write_bytes(data)
        signals = media_player._IntegritySignals()
        events = []
        signals.finished.connect(lambda *args: events.append(args))
        worker = media_player._IntegrityWorker(signals, 1, 1, source,
            hashlib.sha256(data).hexdigest(), private_copy=True)
        with patch.object(media_player, "get_app_paths", return_value=self.paths):
            worker.run()
        self.assertEqual(len(events), 1)
        self.assertFalse(events[0][3])
        snapshot = events[0][4]["snapshot"]
        copied = Path(snapshot["path"])
        self.assertEqual(copied.parent.parent, self.paths.temp_dir)
        self.assertEqual(copied.read_bytes(), data)
        snapshot["temporary"].cleanup()

    def test_pcm_preview_process_receives_portable_environment(self):
        from PySide6.QtCore import QProcess
        from PySide6.QtWidgets import QApplication
        from voicepack_ui import media_player
        app = QApplication.instance() or QApplication([])
        widget = media_player.AudioPlayer()
        source = self.root / "inert source.wav"
        source.write_bytes(b"fixture, never decoded")
        ffmpeg = self.root / "fake ffmpeg.exe"
        ffmpeg.write_bytes(b"fixture, never executed")
        widget.audio_path, widget.ffmpeg_path = source, ffmpeg
        processes = []
        def factory(parent):
            process = QProcess(parent)
            process.start = unittest.mock.Mock()
            processes.append(process)
            return process
        with patch.object(media_player, "get_app_paths", return_value=self.paths), \
                patch.object(media_player, "QProcess", side_effect=factory):
            widget._start_fallback("test-only")
        self.assertEqual(len(processes), 1)
        entry = widget._conversion
        self.assertEqual(entry["output"].parent.parent, self.paths.temp_dir)
        self.assertEqual(processes[0].processEnvironment().value("TEMP"), str(self.paths.temp_dir))
        self.assertEqual(processes[0].processEnvironment().value("HF_HOME"),
                         str(self.paths.cache_dir / "huggingface"))
        processes[0].start.assert_called_once()
        widget._conversion = None
        entry["temporary"].cleanup()
        widget.shutdown()
        processes[0].deleteLater()
        widget.deleteLater()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
