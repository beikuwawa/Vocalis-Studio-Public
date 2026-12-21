"""Portable defaults use the application root; no real profile or system env."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from voicepack_backend.application_paths import ApplicationPaths, ApplicationDataError


class ApplicationPathsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "程序 中文"
        self.paths = ApplicationPaths(self.root)

    def test_default_frozen_root_is_executable_not_unpack_or_cwd(self):
        executable = self.root / "Vocalis.exe"
        with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", str(executable)), patch.object(
                sys, "_MEIPASS", str(self.root / "unpack"), create=True), patch("pathlib.Path.cwd", side_effect=AssertionError("cwd")):
            paths = ApplicationPaths()
        self.assertEqual(paths.data_dir, executable.parent / "user_data")
        self.assertNotIn("unpack", str(paths.data_dir))

    def test_paths_are_owned_and_created_only_when_requested(self):
        self.assertFalse(self.root.exists())
        for name in ("cache", "temp", "logs", "outputs", "projects"):
            path = getattr(self.paths, name + "_dir")
            self.assertEqual(path, self.root / "user_data" / name)
        self.paths.ensure_directory(self.paths.temp_dir)
        self.assertEqual(list(self.paths.temp_dir.iterdir()), [])

    def test_unwritable_directory_is_explicit_no_fallback(self):
        with patch("voicepack_backend.application_paths.tempfile.mkstemp", side_effect=PermissionError("blocked")) as create:
            with self.assertRaisesRegex(ApplicationDataError, "未回退系统盘"):
                self.paths.ensure_directory(self.paths.cache_dir)
        self.assertEqual(create.call_count, 1)
        self.assertEqual(create.call_args.kwargs["dir"], str(self.paths.cache_dir))

    def test_child_environment_does_not_modify_parent_or_device(self):
        previous = dict(os.environ)
        env = self.paths.child_environment({"TEMP": "old-system-temp", "CUDA_VISIBLE_DEVICES": "GPU-test"})
        self.assertEqual(dict(os.environ), previous)
        self.assertEqual(env["TEMP"], str(self.paths.temp_dir))
        self.assertEqual(env["TMP"], str(self.paths.temp_dir))
        self.assertEqual(env["CUDA_VISIBLE_DEVICES"], "GPU-test")
        pipeline_file = str(self.paths.cache_dir / "qtquick-pipeline.cache")
        self.assertEqual(env["QSG_RHI_PIPELINE_CACHE_LOAD"], pipeline_file)
        self.assertEqual(env["QSG_RHI_PIPELINE_CACHE_SAVE"], pipeline_file)
        for key in ("HF_HOME", "TORCH_HOME", "PIP_CACHE_DIR", "PYTHONPYCACHEPREFIX"):
            self.assertTrue(Path(env[key]).is_relative_to(self.paths.cache_dir))

    def test_process_setup_is_scoped_no_system_configuration(self):
        previous = dict(os.environ)
        with patch.dict(os.environ), patch.object(tempfile, "tempdir", None), patch.object(sys, "pycache_prefix", None):
            self.paths.configure_current_process()
            self.assertEqual(tempfile.gettempdir(), str(self.paths.temp_dir))
            self.assertEqual(sys.pycache_prefix, str(self.paths.cache_dir / "python"))
            self.assertEqual(os.environ["PIP_CACHE_DIR"], str(self.paths.cache_dir / "pip"))
        self.assertEqual(dict(os.environ), previous)

    def test_cli_environment_restores_even_on_failure(self):
        previous = dict(os.environ)
        old_temp, old_prefix = tempfile.tempdir, sys.pycache_prefix
        with self.assertRaisesRegex(RuntimeError, "test-stop"):
            with self.paths.process_environment():
                self.assertEqual(os.environ["TEMP"], str(self.paths.temp_dir))
                raise RuntimeError("test-stop")
        self.assertEqual(dict(os.environ), previous)
        self.assertEqual((tempfile.tempdir, sys.pycache_prefix), (old_temp, old_prefix))


if __name__ == '__main__':
    unittest.main()
