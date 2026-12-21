"""Activated-runtime installer protection; all probes/network calls are fakes."""
import contextlib
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from voicepack_backend import setup_install, v5_deployment
from voicepack_backend.storage import write_json


class ActiveRuntimeInstallerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="统一安装 中文 空格 ")
        self.addCleanup(temporary.cleanup)
        self.app = Path(temporary.name)
        (self.app / "main.py").write_text("# fixture", encoding="utf-8")
        self.installer = setup_install.Installer(self.app)
        self.profile = SimpleNamespace(python=self.app / "tool/gsv/runtimes/test/runtime/python.exe")
        self.identity = {"profile_id": "unified-py312-cu128-v1", "fingerprint": "a" * 64}
        self.resolve = patch("voicepack_backend.runtime_profile.resolve_runtime", return_value=self.profile)
        self.resolve.start()
        self.addCleanup(self.resolve.stop)
        self.output = contextlib.redirect_stdout(io.StringIO())
        self.output.__enter__()
        self.addCleanup(self.output.__exit__, None, None, None)

    def snapshot(self):
        return {p.relative_to(self.app).as_posix(): p.read_bytes()
                for p in self.app.rglob("*") if p.is_file()}

    def probe_result(self):
        return {"python": "3.12.10", "torch": "2.7.1+cu128", "torchaudio": "2.7.1+cu128",
                "executable": str(self.profile.python), "transformers": "4.51.3",
                "cuda_available": False, "devices": [],
                "asr": {"faster_whisper": "1.1.1", "ctranslate2": "4.6.0",
                        "av": "14.2.0", "funasr": "1.0.27"}}

    def test_install_and_repair_refuse_before_plan_or_any_write(self):
        before = self.snapshot()
        with patch.object(self.installer, "plan", side_effect=AssertionError("plan must not run")), \
             patch.object(v5_deployment, "download", side_effect=AssertionError("network forbidden")):
            with self.assertRaisesRegex(setup_install.InstallError, "双环境安装／修复入口不可写入"):
                self.installer.run()
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.installer.stage.exists())

    def test_invalid_active_marker_is_not_treated_as_no_profile(self):
        before = self.snapshot()
        with patch("voicepack_backend.runtime_profile.resolve_runtime", side_effect=ValueError("登记无效")), \
             patch.object(v5_deployment, "download", side_effect=AssertionError("network forbidden")):
            with self.assertRaisesRegex(setup_install.InstallError, "登记无效"):
                self.installer.run()
        self.assertEqual(self.snapshot(), before)

    def test_dry_run_reports_block_without_probe_or_write(self):
        before = self.snapshot()
        with patch.object(self.installer, "plan", return_value=[]), \
             patch("voicepack_backend.runtime_profile.snapshot_runtime", return_value=self.identity), \
             patch.object(self.installer, "_probe", side_effect=AssertionError("dry run probe forbidden")):
            result = self.installer.run(dry_run=True)
        self.assertEqual(result["status"], "dry_run")
        self.assertTrue(result["installation_blocked"])
        self.assertEqual(result["runtime_profile"], self.identity)
        self.assertEqual(self.snapshot(), before)

    def test_check_uses_one_unified_probe_and_never_old_skip_probe(self):
        before = self.snapshot()
        plan = [{"component": name, "status": "installed"} for name in self.installer.components]
        with patch.object(self.installer, "plan", return_value=plan), \
             patch("voicepack_backend.runtime_profile.verify_runtime", return_value=self.identity) as verify, \
             patch("voicepack_backend.runtime_profile.snapshot_runtime", return_value=self.identity), \
             patch.object(self.installer, "_probe", return_value=self.probe_result()) as probe, \
             patch.object(self.installer, "_legacy", side_effect=AssertionError("legacy hash/import forbidden")), \
             patch.object(self.installer, "_verify_legacy_skips", side_effect=AssertionError("CP39 forbidden")), \
             patch.object(setup_install.deploy_ffmpeg, "verify_capabilities", return_value={}):
            result = self.installer.run(check=True)
        verify.assert_called_once_with(self.profile)
        probe.assert_called_once_with(self.profile.python, "3.12.10", "2.7.1+cu128", unified=True)
        self.assertEqual(set(result["probes"]), {"unified"})
        self.assertEqual(result["runtime_profile"], self.identity)
        self.assertEqual(self.snapshot(), before)

    def test_unified_probe_failure_has_no_legacy_fallback_or_retry(self):
        plan = [{"component": name, "status": "installed"} for name in self.installer.components]
        with patch.object(self.installer, "plan", return_value=plan), \
             patch("voicepack_backend.runtime_profile.verify_runtime", return_value=self.identity), \
             patch.object(self.installer, "_probe", side_effect=setup_install.InstallError("真实导入失败")) as probe:
            with self.assertRaisesRegex(setup_install.InstallError, "真实导入失败"):
                self.installer.run(check=True)
        self.assertEqual(probe.call_count, 1)

    def test_probe_requests_both_asr_engines_on_strict_path(self):
        done = SimpleNamespace(returncode=0, stderr="", stdout="VOICEWT_SETUP_PROBE=" + json.dumps(self.probe_result()))
        strict = str(self.profile.python.parent)
        with patch.dict(os.environ, {"PATH": "C:/Conda/Library/bin", "PYTHONPATH": "C:/Conda/python",
                                     "PYTHONHOME": "C:/Conda", "CUDA_VISIBLE_DEVICES": "9"}), \
             patch("voicepack_backend.portable_runtime.runtime_path", return_value=strict) as path, \
             patch.object(setup_install.subprocess, "run", return_value=done) as run:
            data = self.installer._probe(self.profile.python, "3.12.10", "2.7.1+cu128", unified=True)
        path.assert_called_once_with(self.installer.legacy, "C:/Conda/Library/bin")
        command = run.call_args.args[0]
        self.assertEqual(command[0], str(self.profile.python))
        self.assertEqual(command[-2:], ["asr", "unified"])
        self.assertIn("import funasr", command[4])
        env = run.call_args.kwargs["env"]
        self.assertEqual(env["PATH"], strict)
        for name in ("PYTHONPATH", "PYTHONHOME", "CUDA_VISIBLE_DEVICES", "_CUDA_VISIBLE_DEVICES"):
            self.assertNotIn(name, env)
        self.assertEqual(data["asr"]["funasr"], "1.0.27")

    def test_probe_rejects_incomplete_or_wrong_asr_identity(self):
        for change in ({"funasr": "wrong"}, {"av": None}):
            data = self.probe_result()
            data["asr"].update(change)
            done = SimpleNamespace(returncode=0, stderr="", stdout="VOICEWT_SETUP_PROBE=" + json.dumps(data))
            with patch("voicepack_backend.portable_runtime.runtime_path", return_value="strict"), \
                 patch.object(setup_install.subprocess, "run", return_value=done):
                with self.assertRaisesRegex(setup_install.InstallError, "ASR实测版本"):
                    self.installer._probe(self.profile.python, "3.12.10", "2.7.1+cu128", unified=True)

    def test_active_legacy_source_check_does_not_require_cp39_or_users_pth(self):
        write_json(self.installer.tool / "component_manifest.json", {
            "component": "gsv", "source_fingerprint": "source", "files": {"config.py": {}}})
        self.installer.legacy.mkdir(parents=True)
        with patch.object(self.installer, "_baseline", return_value=({}, "source")), \
             patch.object(setup_install.deployment, "_verify_files", side_effect=AssertionError("old runtime inventory forbidden")):
            self.assertTrue(self.installer._legacy())
        self.assertFalse((self.installer.legacy / "runtime/python.exe").exists())

    def test_active_v5_status_does_not_require_private_runtime(self):
        with patch.object(self.installer, "_v5_source", return_value=True):
            self.assertTrue(self.installer._v5_runtime())
        self.assertFalse((self.installer.v5 / "runtime/python.exe").exists())
        with patch.object(self.installer, "_v5_source", return_value=False):
            self.assertFalse(self.installer._v5_runtime())

    def test_direct_old_v5_runtime_and_dependencies_are_blocked_before_download(self):
        before = self.snapshot()
        with patch.object(v5_deployment, "download", side_effect=AssertionError("network forbidden")) as download:
            for operation in (v5_deployment.runtime, v5_deployment.dependencies):
                with self.assertRaisesRegex(ValueError, "禁止通过旧V5运行时"):
                    operation(self.app)
        download.assert_not_called()
        self.assertEqual(self.snapshot(), before)

    def test_public_v5_cli_cannot_bypass_installer_guard(self):
        before = self.snapshot()
        with patch("sys.argv", ["v5_deployment", "dependencies", "--yes", "--app-root", str(self.app)]), \
             patch.object(v5_deployment, "download", side_effect=AssertionError("network forbidden")) as download:
            self.assertEqual(v5_deployment.main(), 1)
        download.assert_not_called()
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
