"""Installer protection tests: tiny local assets, no package downloads/GPU work."""

import hashlib
import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import setup_install as install
from voicepack_backend import setup_assets as assets
from voicepack_backend import deployment, v5_deployment, language_resources
from voicepack_backend.storage import file_hash, object_hash, read_json, write_json


def identity(payload):
    return {"size": len(payload), "sha256": hashlib.sha256(payload).hexdigest(),
            "git_blob": hashlib.sha1(b"blob " + str(len(payload)).encode() + b"\0" + payload).hexdigest()}


def write_file(root, relative, payload):
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    return target


def snapshot(root):
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*") if path.is_file()}


class SetupInstallerTests(unittest.TestCase):
    def setUp(self):
        self.output = contextlib.redirect_stdout(io.StringIO())
        self.output.__enter__()
        self.addCleanup(self.output.__exit__, None, None, None)
        temporary = tempfile.TemporaryDirectory(prefix="setup fixture_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.app = self.root / "中文 空格 application"
        self.app.mkdir()
        write_file(self.app, "main.py", b"# local test-only application\n")
        write_file(self.app, "projects/user/reference.wav", b"private reference fixture")
        write_file(self.app, "projects/user/project.json", b'{"private":true}')
        self.installer = install.Installer(self.app)
        self.shared_files = {"s1v3.ckpt": b"GPT shared test weights", "bert/config.json": b'{}',
                             "bert/pytorch_model.bin": b"BERT test weights"}
        self.resource_files = {"g2pw": {"g2pW.onnx": b"G2PW test weights", "config.py": b"test = True\n"},
                               "open_jtalk": {"sys.dic": b"Japanese dictionary test-only"}}
        self.resource_archives = {
            "g2pw": {"relative": "GPT_SoVITS/text/G2PWModel", "files": {
                name: identity(data) for name, data in self.resource_files["g2pw"].items()}},
            "open_jtalk": {"relative": "runtime/Lib/site-packages/pyopenjtalk/open_jtalk_dic_utf_8-1.11",
                           "files": {name: identity(data) for name, data in self.resource_files["open_jtalk"].items()}},
        }
        self.model_files = {name: b"test weights " + name.encode() for name in v5_deployment.MODEL_FILES}
        self.whisper_files = {"model.bin": b"Whisper test weights", "config.json": b'{}',
                              "tokenizer.json": b'{}', "preprocessor_config.json": b'{}',
                              "vocabulary.json": b'[]', "README.md": b"test-only model readme"}
        self.tagger_files = {name: b'{}' for name in language_resources.NLTK_ENG_FILES}
        for target, name, value in (
                (assets, "MODEL_FILES", {key: identity(data) for key, data in self.shared_files.items()}),
                (assets, "ARCHIVES", self.resource_archives),
                (v5_deployment, "MODEL_FILES", {key: (len(data), identity(data)["sha256"])
                                                for key, data in self.model_files.items()}),
                (deployment, "WHISPER_FILES", {key: identity(data) for key, data in self.whisper_files.items()}),
                (language_resources, "NLTK_ENG_IDENTITIES", {key: (len(data), identity(data)["sha256"])
                                                           for key, data in self.tagger_files.items()})):
            patched = patch.object(target, name, value)
            patched.start()
            self.addCleanup(patched.stop)

    def source_fixture(self, target, count, v5=False):
        files = {}
        for index in range(count):
            relative = "audited/test_%03d.py" % index
            path = write_file(target, relative, ("# %s fixture %d\n" % ("v5" if v5 else "legacy", index)).encode())
            files[relative] = file_hash(path)
        baseline = {"schema_version": 1, "bundle": v5_deployment.BUNDLE_ID if v5 else "legacy-test-only",
                    "files": files}
        if v5:
            baseline["commit"] = v5_deployment.COMMIT
        write_json(self.app / "voicepack_backend" / ("source_baseline_v5.json" if v5 else "source_baseline.json"), baseline)
        return baseline

    def legacy_fixture(self):
        target = self.installer.legacy
        baseline = self.source_fixture(target, 187)
        for relative, data in {"runtime/python.exe": b"test-only not-executable",
                               "runtime/ffmpeg.exe": b"test-only not-executable",
                               "runtime/python39._pth": b"python39.zip\n.\nLib/site-packages\nimport site\n",
                               deployment.USERS_PTH: ("\n".join(deployment.USERS_PATHS) + "\n").encode()}.items():
            write_file(target, relative, data)
        entries = {str(path.relative_to(target)).replace("\\", "/"): {
            "size": path.stat().st_size, "sha256": file_hash(path)} for path in target.rglob("*") if path.is_file()}
        write_json(self.installer.tool / "component_manifest.json", {
            "component": "gsv", "source_root": "Z:/absent-original-machine/GSV",
            "target_root": "Z:/absent-original-machine/tool/gsv", "source_fingerprint": object_hash(baseline["files"]),
            "files": entries, "status": "published"})

    def v5_fixture(self):
        baseline = self.source_fixture(self.installer.v5, 278, True)
        write_file(self.installer.v5, "runtime/python.exe", b"test-only V5 not-executable")
        write_json(self.installer.v5 / "component_manifest.json", {
            "bundle_id": v5_deployment.BUNDLE_ID, "commit": v5_deployment.COMMIT,
            "source_fingerprint": object_hash(baseline["files"]), "status": "runtime_installed",
            "runtime": {"python_version": "3.12.10", "torch": "2.7.1+cu128", "torchaudio": "2.7.1+cu128", "transformers": "4.51.3"}})
        for name, data in self.tagger_files.items():
            write_file(self.installer.v5, "resources/nltk_data/taggers/averaged_perceptron_tagger_eng/" + name, data)
        write_json(self.installer.v5 / "resources/language_resources_manifest.json", {
            "revision": language_resources.NLTK_RESOURCE_REVISION, "bundle_id": v5_deployment.BUNDLE_ID})

    def assets_fixture(self):
        for name, data in self.shared_files.items():
            write_file(self.installer.legacy, "GPT_SoVITS/pretrained_models/" + name, data)
        for group, details in self.resource_archives.items():
            for name, data in self.resource_files[group].items():
                write_file(self.installer.legacy, details["relative"] + "/" + name, data)
        for name, data in self.model_files.items():
            write_file(self.installer.legacy, "GPT_SoVITS/pretrained_models/gsv-v5-pretrained/" + name, data)
        write_json(self.installer.tool / "v5_models_manifest.json", {"revision": v5_deployment.MODEL_REVISION})
        for name, data in self.whisper_files.items():
            write_file(self.installer.legacy, "tools/asr/models/faster-whisper-large-v3/" + name, data)
        write_json(self.installer.tool / "faster_whisper_manifest.json", {"revision": deployment.HF_REVISION})
        entries = {}
        for name in ("ffmpeg.exe", "ffprobe.exe", "LICENSE.txt"):
            path = write_file(self.installer.tool / "ffmpeg", name, b"FFmpeg fixture " + name.encode())
            entries[name] = {"sha256": file_hash(path)}
        write_json(self.installer.tool / "ffmpeg/component_manifest.json", {
            "component": "export_ffmpeg", "archive_sha256": install.deploy_ffmpeg.ARCHIVE_SHA256, "files": entries})

    def complete_fixture(self):
        self.legacy_fixture()
        self.v5_fixture()
        self.assets_fixture()

    def test_dry_run_and_missing_check_are_offline_and_read_only(self):
        before = snapshot(self.app)
        with patch.object(v5_deployment, "download", side_effect=AssertionError("network forbidden")), \
                patch.object(assets, "download", side_effect=AssertionError("network forbidden")), \
                patch.object(subprocess, "run", side_effect=AssertionError("process forbidden")):
            result = self.installer.run(dry_run=True)
            self.assertEqual(result["status"], "dry_run")
            self.assertTrue(all(item["status"] == "missing" for item in result["components"]))
            with self.assertRaisesRegex(install.InstallError, "仅检查"):
                self.installer.run(check=True)
        self.assertEqual(snapshot(self.app), before)
        self.assertFalse(self.installer.stage.exists())

    def test_existing_components_verified_without_download_install_or_rewriting_receipts(self):
        self.complete_fixture()
        before = snapshot(self.installer.tool)
        def probe(_interpreter, version, torch_version):
            return {"python": version, "torch": torch_version, "torchaudio": torch_version,
                    "transformers": "4.51.3", "cuda_available": False}
        with patch.object(v5_deployment, "download", side_effect=AssertionError("download forbidden")), \
                patch.object(v5_deployment, "dependencies", side_effect=AssertionError("pip forbidden")), \
                patch.object(v5_deployment, "source", side_effect=AssertionError("source rewrite forbidden")), \
                patch.object(v5_deployment, "models", side_effect=AssertionError("model publishing forbidden")), \
                patch.object(deployment, "copy_gsv", side_effect=AssertionError("copy forbidden")), \
                patch.object(deployment, "publish_whisper", side_effect=AssertionError("publish forbidden")), \
                patch.object(assets, "download", side_effect=AssertionError("download forbidden")), \
                patch.object(install.deploy_ffmpeg, "deploy", side_effect=AssertionError("deployment forbidden")), \
                patch.object(install.deploy_ffmpeg, "verify_capabilities", return_value={"fixture": True}), \
                patch.object(self.installer, "_probe", side_effect=probe):
            result = self.installer.run()
        self.assertEqual(result["status"], "ready_for_app_validation")
        self.assertFalse(result["synthesis_verified"])
        self.assertEqual(snapshot(self.installer.tool), before)
        self.assertTrue(all(item["outcome"] == "verified_existing" for item in result["steps"] if item["component"] != "shared"))

    def test_original_machine_paths_are_provenance_not_runtime_dependencies(self):
        self.legacy_fixture()
        before = snapshot(self.installer.tool)
        self.assertTrue(self.installer._legacy(quick=True))
        self.assertTrue(self.installer._legacy())
        self.assertEqual(snapshot(self.installer.tool), before)

    def test_unknown_existing_target_stops_before_downloading_or_changing_user_files(self):
        write_file(self.installer.legacy, "user_model.pth", b"keep unrelated existing model")
        before = snapshot(self.app)
        with patch.object(v5_deployment, "download", side_effect=AssertionError("download forbidden")):
            with self.assertRaisesRegex(install.InstallError, "冲突"):
                self.installer.run()
        self.assertEqual(snapshot(self.app), before)

    def test_shared_asset_conflict_is_a_plan_conflict_and_blocks_all_installation_steps(self):
        self.complete_fixture()
        affected = self.installer.legacy / "GPT_SoVITS/pretrained_models/bert/pytorch_model.bin"
        affected.write_bytes(b"X" * len(self.shared_files["bert/pytorch_model.bin"]))
        before = snapshot(self.app)
        with patch.object(v5_deployment, "download", side_effect=AssertionError("download forbidden")), \
                patch.object(assets, "download", side_effect=AssertionError("download forbidden")), \
                patch.object(self.installer, "_step", side_effect=AssertionError("all installation steps forbidden")):
            plan = {entry["component"]: entry for entry in self.installer.plan()}
            self.assertEqual(plan["shared"]["status"], "conflict")
            self.assertEqual(plan["legacy"]["status"], "installed")
            with self.assertRaisesRegex(install.InstallError, "冲突"):
                self.installer.run()
        self.assertEqual(snapshot(self.app), before)
        self.assertFalse(self.installer.stage.exists())

    def test_a_user_supplied_source_drops_a_stale_skip_record_and_skips_the_acceptance(self):
        # 自带源是 copy_gsv 拷进来的，不是我们解压的树：上一次运行留下的跳过记录与它无关。
        # 留着会被发布后的验收当成"当前这次"的事实，让一份好端端的自带源安装报出驴唇不对
        # 马嘴的"跳过运行时 DLL 后 import 失败"。
        source = self.root / "外部源"
        source.mkdir(parents=True, exist_ok=True)
        self.source_fixture(source, 187)
        installer = install.Installer(self.app, source)
        installer.stage.mkdir(parents=True, exist_ok=True)
        stale = installer.stage / install.SKIP_RECORD_NAME
        stale.write_text('{"skipped": [{"path": "old/x.dll", "reason": "system_redundant"}]}',
                         encoding="utf-8")
        called = []
        with patch.object(installer, "_legacy", side_effect=[False, True]), \
                patch.object(installer, "_owned_source", return_value=source), \
                patch.object(installer, "_project_owned_source", return_value=self.app / "voicepack_backend/source_baseline.json"), \
                patch.object(install, "patch_owned_pth"), \
                patch.object(deployment, "copy_gsv"), \
                patch.object(install, "verify_deployed_skips",
                             side_effect=lambda *args, **kwargs: called.append(args)):
            self.assertEqual(installer._ensure_legacy(), "installed")
        self.assertFalse(stale.exists())
        self.assertEqual(called, [])

    def test_an_installer_owned_source_still_runs_the_skip_acceptance(self):
        # 反面：安装器自己解压（这里模拟"发布中断后续跑"）时，验收必须照跑——记录描述的
        # 正是这棵树。
        installer = install.Installer(self.app)
        installer.stage.mkdir(parents=True, exist_ok=True)
        called = []
        with patch.object(installer, "_legacy", side_effect=[False, True]), \
                patch.object(installer, "_owned_source", return_value=None), \
                patch.object(installer, "_drop_extraction_receipts"), \
                patch.object(install, "verify_deployed_skips",
                             side_effect=lambda *args, **kwargs: called.append(args)):
            self.assertEqual(installer._ensure_legacy(), "installed")
        self.assertEqual(len(called), 1)

    def test_changed_source_baseline_stops_before_patching_or_copying(self):
        source = self.root / "外部 GSV"
        self.source_fixture(source, 187)
        changed = write_file(source, "audited/test_003.py", b"unapproved change")
        old_source = snapshot(source)
        installer = install.Installer(self.app, source)
        with patch.object(deployment, "_copy_file", side_effect=AssertionError("copy forbidden")):
            with self.assertRaisesRegex(ValueError, "源码基线"):
                installer._owned_source()
        self.assertEqual(changed.read_bytes(), b"unapproved change")
        self.assertEqual(snapshot(source), old_source)
        self.assertFalse(installer.stage.exists())

    def test_owned_source_copy_and_pth_patch_keep_external_source_and_user_outputs(self):
        source = self.root / "外部 GSV 中文 空格"
        self.source_fixture(source, 187)
        pth = source / deployment.USERS_PTH
        for relative in deployment.USERS_PATHS:
            (pth.parent / relative).resolve().mkdir(parents=True, exist_ok=True)
        write_file(source, deployment.USERS_PTH, b"X:/old1\nX:/old2\nX:/old3\nX:/old4\nX:/old5\nX:/old6\n")
        write_file(source, "logs/private.log", b"keep log in external source")
        write_file(source, "GPT_weights_private/model.ckpt", b"keep private trained model")
        before = snapshot(source)
        installer = install.Installer(self.app, source)
        owned = installer._owned_source()
        install.patch_owned_pth(owned, installer.stage / "backups")
        self.assertEqual(snapshot(source), before)
        self.assertFalse((owned / "logs").exists())
        self.assertFalse((owned / "GPT_weights_private").exists())
        expected = [str((owned / deployment.USERS_PTH).parent.joinpath(value).resolve()) for value in deployment.USERS_PATHS]
        self.assertEqual((owned / deployment.USERS_PTH).read_text(encoding="utf-8").splitlines(), expected)
        self.assertEqual((installer.stage / "backups/users.pth.original").read_bytes(), before[deployment.USERS_PTH])

    def test_resume_receipt_cannot_be_reused_for_another_source(self):
        source = self.root / "first source"
        self.source_fixture(source, 187)
        installer = install.Installer(self.app, source)
        installer.stage.mkdir(parents=True)
        write_json(installer.stage / "legacy-source-copy.json", {"source": "different source", "fingerprint": "unknown"})
        before = snapshot(self.app)
        with self.assertRaisesRegex(install.InstallError, "另一来源"):
            installer._owned_source()
        self.assertEqual(snapshot(self.app), before)

    def test_unowned_source_copy_staging_is_not_adopted_or_overwritten(self):
        source = self.root / "external source"
        self.source_fixture(source, 187)
        write_file(self.installer.stage, "legacy-source-copy/user-private.txt", b"unknown source staging file")
        installer = install.Installer(self.app, source)
        before = snapshot(installer.stage)
        with self.assertRaises(install.InstallError):
            installer._owned_source()
        self.assertEqual(snapshot(installer.stage), before)

    def test_v5_downloaded_source_mismatch_does_not_rewrite_repository_baseline(self):
        expected = self.source_fixture(self.root / "expected V5", 278, True)
        before = (self.app / "voicepack_backend/source_baseline_v5.json").read_bytes()
        def upstream(shadow):
            observed = dict(expected, commit="different commit")
            write_json(shadow / "voicepack_backend/source_baseline_v5.json", observed)
        with patch.object(v5_deployment, "source", side_effect=upstream):
            with self.assertRaisesRegex(install.InstallError, "已审计V5基线"):
                self.installer._ensure_v5_source()
        self.assertEqual((self.app / "voicepack_backend/source_baseline_v5.json").read_bytes(), before)
        self.assertFalse(self.installer.v5.exists())

    def test_verified_v5_shadow_publish_preserves_repository_baseline(self):
        template = self.root / "matching V5 source"
        expected = self.source_fixture(template, 278, True)
        baseline_path = self.app / "voicepack_backend/source_baseline_v5.json"
        before = baseline_path.read_bytes()
        def upstream(shadow):
            target = shadow / "tool/gsv/bundles" / v5_deployment.BUNDLE_ID
            shutil.copytree(template, target)
            write_json(shadow / "voicepack_backend/source_baseline_v5.json", expected)
            write_json(target / "component_manifest.json", {
                "bundle_id": v5_deployment.BUNDLE_ID, "commit": v5_deployment.COMMIT,
                "source_fingerprint": object_hash(expected["files"])})
        # This test checks verified publication and unchanged repository inputs;
        # the strict core projection has its own real-file tests.
        with patch.object(v5_deployment, "source", side_effect=upstream), \
                patch.object(self.installer, "_project_owned_source", return_value=baseline_path):
            self.assertEqual(self.installer._ensure_v5_source(), "installed")
        self.assertEqual(baseline_path.read_bytes(), before)
        self.assertTrue(self.installer._v5_source())
        self.assertFalse((self.installer.stage / "v5-source-app/tool/gsv/bundles" / v5_deployment.BUNDLE_ID).exists())

    def test_failed_download_retains_partial_and_can_resume_without_touching_user_data(self):
        source = self.installer.stage / "legacy-extracted/GSV owned fixture"
        self.source_fixture(source, 187)
        before_private = snapshot(self.app / "projects")
        def interrupted(_url, destination, *_args):
            partial = Path(str(destination) + ".part")
            partial.parent.mkdir(parents=True, exist_ok=True)
            partial.write_bytes(b"test-only partial bytes")
            raise OSError("simulated connection lost")
        with patch.object(v5_deployment, "download", side_effect=interrupted):
            with self.assertRaisesRegex(OSError, "connection lost"):
                self.installer._owned_source()
        partial = self.installer.stage / "downloads/legacy.7z.part"
        self.assertEqual(partial.read_bytes(), b"test-only partial bytes")
        def resumed(_url, destination, *_args):
            self.assertTrue(Path(str(destination) + ".part").is_file())
            return write_file(self.installer.stage, "downloads/legacy.7z", b"test-only verified archive")
        with patch.object(v5_deployment, "download", side_effect=resumed), \
                patch.object(assets, "ensure_extractor", return_value=Path("test-only-extractor")), \
                patch.object(install, "extract_legacy", return_value=source):
            self.assertEqual(self.installer._owned_source(), source)
        self.assertEqual(snapshot(self.app / "projects"), before_private)
        self.assertEqual(read_json(self.installer.stage / "legacy-extracted.json")["source"], str(source))

    def test_unregistered_v5_runtime_is_not_mutated_by_pip(self):
        self.v5_fixture()
        manifest_path = self.installer.v5 / "component_manifest.json"
        manifest = read_json(manifest_path)
        manifest["runtime"]["torch"] = "unapproved"
        write_json(manifest_path, manifest)
        before = snapshot(self.installer.v5)
        with patch.object(v5_deployment, "dependencies", side_effect=AssertionError("pip forbidden")):
            with self.assertRaisesRegex(install.InstallError, "未知环境"):
                self.installer._ensure_v5_runtime()
        self.assertEqual(snapshot(self.installer.v5), before)

    def test_incomplete_dependency_install_is_not_reported_as_installed(self):
        self.v5_fixture()
        (self.installer.v5 / "runtime/python.exe").unlink()
        write_json(self.installer.stage / "v5-runtime-owner.json", {
            "bundle_id": v5_deployment.BUNDLE_ID, "root": str(self.installer.v5), "version": install.INSTALL_VERSION})
        with patch.object(v5_deployment, "dependencies", return_value=None), \
                patch.object(self.installer, "_resume_v5_python", return_value=None):
            with self.assertRaises(install.InstallError):
                self.installer._ensure_v5_runtime()

    def test_owned_v5_runtime_with_python_exe_resumes_missing_stdlib_without_touching_packages(self):
        runtime = self.installer.v5 / "runtime"
        files = {
            "python.exe": b"test-only executable already extracted",
            "python312.dll": b"test-only Python DLL",
            "python312.zip": b"test-only standard library ZIP payload",
            "python312._pth": b"python312.zip\n.\n# import site\n",
            "LICENSE.txt": b"test-only runtime license material",
        }
        archive = self.app / "runtime fixture.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            for relative, payload in files.items():
                bundle.writestr(relative, payload)
        archive_before = archive.read_bytes()
        archive_sha = hashlib.sha256(archive_before).hexdigest()
        write_file(runtime, "python.exe", files["python.exe"])
        write_file(runtime, "python312.dll", b"test-only interrupted DLL bytes")
        write_file(runtime, "Lib/site-packages/user-package/keep.txt", b"installed package must survive")
        write_file(runtime, "private-runtime-resource.txt", b"unrelated runtime material")
        before_packages = snapshot(runtime / "Lib/site-packages")
        before_private = snapshot(self.app / "projects")
        write_json(self.installer.stage / "v5-runtime-owner.json", {
            "bundle_id": v5_deployment.BUNDLE_ID, "root": str(self.installer.v5),
            "version": install.INSTALL_VERSION})

        # A real small ZIP exercises extraction; the downloader is a fixture
        # replacement and does not contact the official binary endpoint.
        def fixture_download(url, destination, expected_size, expected_sha):
            self.assertEqual(url, install.V5_PYTHON_URL)
            self.assertEqual(expected_size, len(archive_before))
            self.assertEqual(expected_sha, archive_sha)
            destination = Path(destination)
            self.assertEqual(destination, self.installer.tool / ".v5-staging/python-3.12.10-embed-amd64.zip")
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(archive, destination)
            self.assertEqual(file_hash(destination), expected_sha)
            return destination

        with patch.object(install, "V5_PYTHON_SIZE", len(archive_before)), \
                patch.object(install, "V5_PYTHON_SHA", archive_sha), \
                patch.object(v5_deployment, "download", side_effect=fixture_download) as download, \
                patch.object(v5_deployment, "dependencies", side_effect=AssertionError("pip forbidden")):
            self.installer._resume_v5_python(runtime)
        download.assert_called_once()
        for relative, payload in files.items():
            expected = install.V5_PTH_TEXT.encode("utf-8") if relative == "python312._pth" else payload
            self.assertEqual((runtime / relative).read_bytes(), expected)
        self.assertEqual(snapshot(runtime / "Lib/site-packages"), before_packages)
        self.assertEqual((runtime / "private-runtime-resource.txt").read_bytes(), b"unrelated runtime material")
        self.assertEqual(snapshot(self.app / "projects"), before_private)
        self.assertEqual(archive.read_bytes(), archive_before)
        self.assertFalse(list(runtime.glob("*.setup-part")))

    def test_failed_step_keeps_diagnostics_and_stops_later_installation(self):
        with patch.object(self.installer, "plan", return_value=[{"component": "legacy", "status": "missing"}]), \
                patch.object(self.installer, "_ensure_legacy", side_effect=OSError("fixture network interrupted")), \
                patch.object(self.installer, "_ensure_v5_source", side_effect=AssertionError("later step forbidden")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.installer.run()
        saved = read_json(self.installer.report_path)
        self.assertEqual(saved["status"], "failed")
        self.assertIn("interrupted", saved["error"])
        self.assertTrue(self.installer.report_path.with_suffix(".jsonl").is_file())
        self.assertEqual((self.app / "projects/user/reference.wav").read_bytes(), b"private reference fixture")

    def test_cli_failure_returns_nonzero_without_downloading_or_touching_workspace(self):
        before = snapshot(self.app)
        with patch.object(v5_deployment, "download", side_effect=AssertionError("network forbidden")):
            result = install.main(["--app-root", str(self.app), "--check", "--skip-whisper"])
        self.assertEqual(result, 1)
        self.assertEqual(snapshot(self.app), before)


class SetupArchiveSafetyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="setup archive_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_7z_list_rejects_paths_links_and_windows_duplicate_names(self):
        accepted = install.validate_7z_listing("Path = GSV/webui.py\nAttributes = A\n\nPath = GSV/runtime/python.exe\nAttributes = A\n")
        self.assertEqual(len(accepted), 2)
        for text in ("Path = ../outside\n", "Path = C:\\outside\n", "Path = /absolute\n",
                     "Path = GSV/link\nSymbolic Link = C:/outside\n",
                     "Path = GSV/link\nHard Link = outside\n",
                     "Path = GSV/File\n\nPath = GSV/file\n", "not a member listing"):
            with self.subTest(text=text), self.assertRaises(install.InstallError):
                install.validate_7z_listing(text)

    def test_windows_reserved_or_normalization_alias_archive_paths_are_rejected(self):
        for value in ("folder/CON.txt", "folder/nul", "folder/file. ", "folder./file", "folder /file", "folder/COM1.exe"):
            with self.subTest(value=value), self.assertRaises(install.InstallError):
                install.safe_archive_path(value)

    def test_zip_and_tar_reject_escape_and_links_before_writing_any_payload(self):
        for name, kind in (("zip", "escape"), ("zip", "link"), ("tar.gz", "escape"), ("tar.gz", "link")):
            with self.subTest(format=name, kind=kind):
                archive = self.root / (kind + "." + name)
                destination = self.root / ("extract " + name + kind)
                if name == "zip":
                    with zipfile.ZipFile(archive, "w") as bundle:
                        bundle.writestr("safe.txt", b"must not extract before validation")
                        if kind == "escape":
                            bundle.writestr("../outside.txt", b"unsafe")
                        else:
                            info = zipfile.ZipInfo("link")
                            info.create_system = 3
                            info.external_attr = (stat.S_IFLNK | 0o777) << 16
                            bundle.writestr(info, b"../outside")
                else:
                    with tarfile.open(archive, "w:gz") as bundle:
                        info = tarfile.TarInfo("safe.txt")
                        info.size = 4
                        bundle.addfile(info, io.BytesIO(b"safe"))
                        info = tarfile.TarInfo("../outside.txt" if kind == "escape" else "link")
                        if kind == "link":
                            info.type = tarfile.SYMTYPE
                            info.linkname = "../outside"
                        bundle.addfile(info, io.BytesIO(b""))
                with self.assertRaises(assets.AssetError):
                    assets._safe_extract(archive, destination)
                self.assertFalse(destination.exists())
                self.assertFalse((self.root / "outside.txt").exists())

    def test_asset_publish_does_not_replace_competing_target(self):
        source = write_file(self.root, "staged.bin", b"new bytes")
        target = write_file(self.root, "owned/target.bin", b"existing different bytes")
        with self.assertRaisesRegex(assets.AssetError, "发布竞争"):
            assets._publish_missing(source, target)
        self.assertEqual(target.read_bytes(), b"existing different bytes")
        self.assertEqual(source.read_bytes(), b"new bytes")

    def test_json_non_finite_resources_are_rejected_even_with_matching_hash(self):
        payload = b'{"value": NaN}'
        source = write_file(self.root, "invalid.json", payload)
        status, reason = assets._file_check(source, identity(payload))
        self.assertEqual(status, "conflict")
        self.assertIn("JSON", reason)

    def test_existing_extractor_receipt_must_authenticate_the_executable(self):
        write_file(self.root, "tool/7zip/x64/7za.exe", b"unverified executable must not run")
        write_json(self.root / "tool/7zip/component_manifest.json", {
            "release": "25.01", "origin": assets.SEVEN_ZIP_RELEASE, "files": {}})
        before = snapshot(self.root)
        with patch.object(assets, "download", side_effect=AssertionError("download forbidden")), \
                patch.object(subprocess, "run", side_effect=AssertionError("execute forbidden")):
            with self.assertRaises(assets.AssetError):
                assets.ensure_extractor(self.root)
        self.assertEqual(snapshot(self.root), before)


@unittest.skipUnless(os.name == "nt" and shutil.which("powershell.exe"), "requires Windows PowerShell")
class SetupBootstrapTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="setup PowerShell_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.ps = shutil.which("powershell.exe")
        self.source = Path(__file__).resolve().parents[1] / "scripts/install.ps1"

    @staticmethod
    def ps_literal(value):
        return "'" + str(value).replace("'", "''") + "'"

    def test_native_argument_quoting_roundtrips_chinese_spaces_quotes_and_trailing_slashes(self):
        values = ["D:\\中文 空格\\GSV source\\", "quote\"inside", "", "plain", "apostrophe's", "a!b"]
        code = (
            "$tokens = $null; $errors = $null\n"
            "$ast = [Management.Automation.Language.Parser]::ParseFile(" + self.ps_literal(self.source) + ", [ref]$tokens, [ref]$errors)\n"
            "$definitions = $ast.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst]}, $true)\n"
            "Invoke-Expression (($definitions | ForEach-Object {$_.Extent.Text}) -join [Environment]::NewLine)\n"
            "$Script:AppRoot = " + self.ps_literal(self.root) + "\n"
            "Invoke-Probe " + self.ps_literal(sys.executable) + " @('-I', '-c', " +
            self.ps_literal("import json,sys; print(json.dumps(sys.argv[1:]))") + ", " +
            ", ".join(self.ps_literal(value) for value in values) + ")\n")
        script = self.root / "argument test.ps1"
        script.write_text(code, encoding="utf-8-sig")
        result = subprocess.run([self.ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout.strip()), values)

    def test_invalid_existing_venv_is_preserved_without_download_or_tool_creation(self):
        app = self.root / "现有 中文 application"
        (app / "scripts").mkdir(parents=True)
        shutil.copy2(self.source, app / "scripts/install.ps1")
        write_file(app, "requirements.txt", b"PySide6==6.7.3\n")
        write_file(app, "voicepack_backend/setup_install.py", b"# placeholder not executed\n")
        write_file(app, ".venv/Scripts/python.exe", b"invalid existing interpreter to preserve")
        write_file(app, "private/user.wav", b"do not change user data")
        before = snapshot(app)
        result = subprocess.run([self.ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(app / "scripts/install.ps1"), "--yes"],
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Existing .venv", result.stdout)
        self.assertEqual(snapshot(app), before)
        self.assertFalse((app / "tool").exists())

    def test_running_application_guard_is_scoped_and_never_terminates_processes(self):
        code = (
            "$tokens = $null; $errors = $null\n"
            "$ast = [Management.Automation.Language.Parser]::ParseFile(" + self.ps_literal(self.source) + ", [ref]$tokens, [ref]$errors)\n"
            "$definitions = $ast.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst]}, $true)\n"
            "Invoke-Expression (($definitions | ForEach-Object {$_.Extent.Text}) -join [Environment]::NewLine)\n"
            "$Script:AppRoot = " + self.ps_literal(self.root) + "\n"
            "function Get-CimInstance { if ($Script:CimFails) {throw 'fixture CIM unavailable'}; return $Script:FakeProcesses }\n"
            "function Stop-Process {throw 'process termination forbidden'}\n"
            "$Script:CimFails = $false\n"
            "$results = @()\n"
            "$Script:FakeProcesses = @([pscustomobject]@{ProcessId=987654; ExecutablePath=(Join-Path $Script:AppRoot '.venv\\Scripts\\python.exe')})\n"
            "try {Assert-ApplicationStopped; $results += 'unexpectedly allowed'} catch {$results += $_.Exception.Message}\n"
            "$Script:FakeProcesses = @([pscustomobject]@{ProcessId=987654; ExecutablePath=(Join-Path ($Script:AppRoot + '-other') 'python.exe')})\n"
            "try {Assert-ApplicationStopped; $results += 'other application allowed'} catch {$results += $_.Exception.Message}\n"
            "$Script:FakeProcesses = @([pscustomobject]@{ProcessId=987654; ExecutablePath=$null})\n"
            "try {Assert-ApplicationStopped; $results += 'unexpectedly allowed unknown'} catch {$results += $_.Exception.Message}\n"
            "$Script:CimFails = $true\n"
            "try {Assert-ApplicationStopped; $results += 'unexpectedly allowed CIM failure'} catch {$results += $_.Exception.Message}\n"
            "$results | ConvertTo-Json -Compress\n")
        script = self.root / "process guard fixture.ps1"
        script.write_text(code, encoding="utf-8-sig")
        result = subprocess.run([self.ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        cases = json.loads(result.stdout.strip())
        self.assertIn("Close Vocalis Studio/GSV", cases[0])
        self.assertEqual(cases[1], "other application allowed")
        self.assertIn("Cannot determine", cases[2])
        self.assertIn("Cannot verify", cases[3])
        self.assertFalse(any("process termination forbidden" in text for text in cases))


if __name__ == "__main__":
    unittest.main()
