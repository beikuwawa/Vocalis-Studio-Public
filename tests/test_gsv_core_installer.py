"""Core installer regression fixtures: real small files; no network or ML imports."""
import contextlib
import hashlib
import io
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import component_plan, deployment, gsv_profile, setup_assets, setup_install, v5_deployment
from voicepack_backend.storage import file_hash, object_hash, read_json, write_json


class CoreInstallerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="core installer 中文 空格 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.app = self.root / "app"
        self.app.mkdir()
        (self.app / "main.py").write_text("# test fixture", encoding="utf-8")
        self.installer = setup_install.Installer(self.app)
        self.output = contextlib.redirect_stdout(io.StringIO())
        self.output.__enter__()
        self.addCleanup(self.output.__exit__, None, None, None)

    def source(self, kind="legacy"):
        source = self.installer.stage / ("v5-source-app/tool/gsv/bundles/" + v5_deployment.BUNDLE_ID
                                        if kind == "v5" else "legacy-extracted/source")
        source.mkdir(parents=True)
        count = 278 if kind == "v5" else 187
        names = ["webui.py"] + ["core/module_%03d.py" % index for index in range(count - 1)]
        files = {}
        for name in names:
            target = source / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("# fixture " + name, encoding="utf-8")
            files[name] = file_hash(target)
        original_name = "source_baseline_v5.json" if kind == "v5" else "source_baseline.json"
        baseline = {"schema_version": 1, "bundle": "fixture-upstream", "files": files}
        if kind == "v5":
            baseline["bundle"] = v5_deployment.BUNDLE_ID
            baseline["commit"] = v5_deployment.COMMIT
        folder = self.app / "voicepack_backend"
        write_json(folder / original_name, baseline)
        retained = {name: digest for name, digest in files.items() if not gsv_profile.removed_source(name)}
        core = dict(baseline, profile_id=gsv_profile.PROFILE_ID, upstream_baseline=original_name,
                    upstream_fingerprint=object_hash(files), files=retained,
                    removed_source_files=sorted(set(files) - set(retained)))
        write_json(folder / gsv_profile.BASELINES[original_name], core)
        webui = source / "webui.py"
        policy_path = folder / "gsv_core_removed_assets.json"
        policy = read_json(policy_path) if policy_path.is_file() else {
            "schema_version": 1, "profile_id": gsv_profile.PROFILE_ID,
            "files": {"legacy": {}, "v5": {}}}
        policy["files"][kind]["webui.py"] = {"size": webui.stat().st_size,
            "sha256": file_hash(webui), "reason": "test-only entrypoint fixture"}
        write_json(policy_path, policy)
        for relative in ("runtime/python.exe", "runtime/python39._pth", "runtime/ffmpeg.exe"):
            target = source / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"test fixture, not executable")
        pth = source / deployment.USERS_PTH
        pth.parent.mkdir(parents=True, exist_ok=True)
        for name in deployment.USERS_PATHS:
            (pth.parent / name).resolve().mkdir(parents=True, exist_ok=True)
        pth.write_text("\n".join("X:/original/path_%d" % index for index in range(6)) + "\n", encoding="utf-8")
        if kind == "v5":
            write_json(source / "component_manifest.json", {
                "bundle_id": v5_deployment.BUNDLE_ID, "commit": v5_deployment.COMMIT,
                "source_fingerprint": object_hash(files), "runtime": {"sentinel": "keep"}})
        return source, core

    def nested_source(self):
        source, expected = self.source()
        separate, nested_expected = self.source("v5")
        nested = source / "bundles" / v5_deployment.BUNDLE_ID
        nested.parent.mkdir(parents=True)
        separate.rename(nested)
        return source, nested, expected, nested_expected

    def test_nested_full_v5_is_projected_before_legacy_publication(self):
        source, nested, _expected, nested_expected = self.nested_source()
        component = read_json(nested / "component_manifest.json")
        component["files"] = {path.relative_to(nested).as_posix(): {
            "size": path.stat().st_size, "sha256": file_hash(path)}
            for path in nested.rglob("*") if path.is_file() and path.name != "component_manifest.json"}
        write_json(nested / "component_manifest.json", component)
        self.installer._project_owned_source(source)
        self.assertFalse((source / "webui.py").exists())
        self.assertFalse((nested / "webui.py").exists())
        manifest = read_json(nested / "component_manifest.json")
        self.assertEqual(manifest["source_fingerprint"], object_hash(nested_expected["files"]))
        self.assertEqual(manifest["runtime"], {"sentinel": "keep"})
        self.assertNotIn("webui.py", manifest["files"])
        deployment._verify_files(nested, manifest["files"])
        self.installer._project_owned_source(source)

    def test_unknown_nested_bundle_is_rejected_before_any_source_deletion(self):
        source, nested, _expected, _nested_expected = self.nested_source()
        unknown = nested.parent / "user-owned-other-bundle"
        unknown.mkdir()
        (unknown / "keep.txt").write_bytes(b"private")
        with self.assertRaisesRegex(setup_install.InstallError, "未知嵌套"):
            self.installer._project_owned_source(source)
        self.assertTrue((source / "webui.py").is_file())
        self.assertTrue((nested / "webui.py").is_file())
        self.assertEqual((unknown / "keep.txt").read_bytes(), b"private")

    def test_mixed_nested_component_identity_is_rejected_before_deletion(self):
        source, nested, _expected, _nested_expected = self.nested_source()
        original = read_json(nested / "component_manifest.json")
        for field, value in (("commit", "unknown commit"), ("source_fingerprint", "unknown source")):
            with self.subTest(field=field):
                manifest = dict(original)
                manifest[field] = value
                write_json(nested / "component_manifest.json", manifest)
                with self.assertRaises(setup_install.InstallError):
                    self.installer._project_owned_source(source)
                self.assertTrue((source / "webui.py").is_file())
                self.assertTrue((nested / "webui.py").is_file())

    def test_nested_interruption_resumes_offline_before_full_baseline_or_recopy(self):
        source, nested, _expected, _nested_expected = self.nested_source()
        write_json(self.installer.stage / "legacy-extracted.json", {
            "binding": {"archive_sha256": setup_install.LEGACY_SHA,
                        "archive_size": setup_install.LEGACY_SIZE}, "source": str(source)})
        real_write = gsv_profile.write_json
        def interrupted(path, payload, *args, **kwargs):
            if Path(path) == nested / gsv_profile.RECEIPT_NAME:
                raise OSError("test-only nested interruption")
            return real_write(path, payload, *args, **kwargs)
        with patch.object(gsv_profile, "write_json", side_effect=interrupted):
            with self.assertRaisesRegex(OSError, "nested interruption"):
                self.installer._project_owned_source(source)
        self.assertTrue((source / "webui.py").is_file())
        self.assertFalse((nested / "webui.py").exists())
        self.assertTrue((nested / gsv_profile.INTENT_NAME).is_file())
        with patch.object(v5_deployment, "download", side_effect=AssertionError("no download")):
            restored = self.installer._owned_source()
        self.assertEqual(restored, source)
        self.assertFalse((source / "webui.py").exists())
        self.assertFalse((nested / "webui.py").exists())
        self.installer._baseline(nested, v5=True)

    def test_nested_inventory_refresh_interruption_resumes_from_known_deletion_journals(self):
        source, nested, _expected, _nested_expected = self.nested_source()
        manifest_path = nested / "component_manifest.json"
        manifest = read_json(manifest_path)
        manifest["files"] = {path.relative_to(nested).as_posix(): {
            "size": path.stat().st_size, "sha256": file_hash(path)}
            for path in nested.rglob("*") if path.is_file() and path != manifest_path}
        write_json(manifest_path, manifest)
        with patch.object(self.installer, "_refresh_owned_v5_manifest", side_effect=OSError("test-only refresh interruption")):
            with self.assertRaisesRegex(OSError, "refresh interruption"):
                self.installer._project_owned_source(source)
        self.assertTrue((source / "webui.py").is_file())
        self.assertFalse((nested / "webui.py").exists())
        self.installer._project_owned_source(source)
        updated = read_json(manifest_path)
        self.assertNotIn("webui.py", updated["files"])
        deployment._verify_files(nested, updated["files"])

    def test_nested_tampered_deletion_journal_cannot_bless_missing_retained_asset(self):
        source, nested, _expected, _nested_expected = self.nested_source()
        keep = nested / "user-assets/keep.bin"
        keep.parent.mkdir()
        keep.write_bytes(b"user retained asset")
        manifest_path = nested / "component_manifest.json"
        manifest = read_json(manifest_path)
        manifest["files"] = {path.relative_to(nested).as_posix(): {
            "size": path.stat().st_size, "sha256": file_hash(path)}
            for path in nested.rglob("*") if path.is_file() and path != manifest_path}
        write_json(manifest_path, manifest)
        with patch.object(self.installer, "_refresh_owned_v5_manifest", side_effect=OSError("test-only interruption")):
            with self.assertRaises(OSError):
                self.installer._project_owned_source(source)
        intent_path = nested / gsv_profile.INTENT_NAME
        intent = read_json(intent_path)
        intent["targets"].append("user-assets/keep.bin")
        write_json(intent_path, intent)
        keep.unlink()
        before = manifest_path.read_bytes()
        with self.assertRaisesRegex(setup_install.InstallError, "非固定策略"):
            self.installer._project_owned_source(source)
        self.assertEqual(manifest_path.read_bytes(), before)
        self.assertIn("user-assets/keep.bin", read_json(manifest_path)["files"])
        self.assertTrue((source / "webui.py").is_file())

    def test_external_full_source_with_nested_v5_stays_unchanged(self):
        source, nested, _expected, _nested_expected = self.nested_source()
        external = self.root / "original external source"
        source.rename(external)
        before = {path.relative_to(external).as_posix(): path.read_bytes()
                  for path in external.rglob("*") if path.is_file()}
        self.installer.source = external
        owned = self.installer._owned_source()
        self.installer._project_owned_source(owned)
        after = {path.relative_to(external).as_posix(): path.read_bytes()
                 for path in external.rglob("*") if path.is_file()}
        self.assertEqual(before, after)
        self.assertFalse((owned / "bundles" / v5_deployment.BUNDLE_ID / "webui.py").exists())

    def test_existing_v5_runtime_check_does_not_prune_regenerated_caches(self):
        with patch.object(self.installer, "_v5_runtime", return_value=True), \
                patch.object(gsv_profile, "prune_generated_caches", side_effect=AssertionError("must stay read only")):
            self.assertEqual(self.installer._ensure_v5_runtime(), "verified_existing")

    def test_new_owned_v5_runtime_prunes_only_after_successful_dependency_verification(self):
        source, _expected = self.source("v5")
        self.installer._project_owned_source(source, v5=True)
        self.installer.v5.parent.mkdir(parents=True, exist_ok=True)
        source.rename(self.installer.v5)
        write_json(self.installer.stage / "v5-runtime-owner.json", {
            "bundle_id": v5_deployment.BUNDLE_ID, "root": str(self.installer.v5),
            "version": setup_install.INSTALL_VERSION})
        package = self.installer.v5 / "runtime/Lib/site-packages/example"
        package.mkdir(parents=True)
        py = package / "module.py"
        py.write_bytes(b"# keep this source")
        cache = package / "__pycache__/module.cpython-312.pyc"
        cache.parent.mkdir()
        cache.write_bytes(bytes.fromhex("cb0d0d0a") + struct.pack("<III", 0, 1, py.stat().st_size) + b"fixture")
        with patch.object(self.installer, "_v5_runtime", side_effect=[False, True]), \
                patch.object(self.installer, "_resume_v5_python"), \
                patch.object(v5_deployment, "dependencies"):
            self.assertEqual(self.installer._ensure_v5_runtime(), "installed")
        self.assertFalse(cache.exists())
        self.assertEqual(py.read_bytes(), b"# keep this source")
        self.assertEqual(read_json(self.installer.v5 / gsv_profile.CACHE_INTENT_NAME)["state"], "completed")

    def test_projection_is_private_strict_and_idempotent(self):
        source, expected = self.source()
        baseline = self.installer._project_owned_source(source)
        self.assertEqual(read_json(baseline), expected)
        self.assertFalse((source / "webui.py").exists())
        before = (source / gsv_profile.RECEIPT_NAME).read_bytes()
        self.installer._project_owned_source(source)
        self.assertEqual((source / gsv_profile.RECEIPT_NAME).read_bytes(), before)
        self.assertEqual(self.installer._baseline(source)[1], object_hash(expected["files"]))
        (source / "webui.py").write_text("# accidental repair", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "混入"):
            self.installer._baseline(source)

    def test_unowned_tree_never_projects_or_loses_files(self):
        external = self.root / "user source"
        external.mkdir()
        original = external / "webui.py"
        original.write_bytes(b"keep")
        with self.assertRaisesRegex(setup_install.InstallError, "私有暂存"):
            self.installer._project_owned_source(external)
        self.assertEqual(original.read_bytes(), b"keep")

    def test_bad_retained_source_stops_before_any_deletion(self):
        source, _expected = self.source()
        (source / "core/module_000.py").write_bytes(b"unapproved change")
        with self.assertRaises(ValueError):
            self.installer._project_owned_source(source)
        self.assertTrue((source / "webui.py").is_file())
        self.assertFalse((source / gsv_profile.RECEIPT_NAME).exists())

    def test_private_projection_publishes_and_repair_never_restores_removed_entrypoint(self):
        source, expected = self.source()
        with patch.object(self.installer, "_owned_source", return_value=source):
            self.assertEqual(self.installer._ensure_legacy(), "installed")
        self.assertFalse((self.installer.legacy / "webui.py").exists())
        self.assertTrue(self.installer._legacy())
        manifest = read_json(self.installer.tool / "component_manifest.json")
        self.assertEqual(manifest["source_fingerprint"], object_hash(expected["files"]))
        with patch.object(self.installer, "_owned_source", side_effect=AssertionError("no restore")):
            self.assertEqual(self.installer._ensure_legacy(), "verified_existing")
        self.assertFalse((self.installer.legacy / "webui.py").exists())
        pth = self.installer.legacy / deployment.USERS_PTH
        self.assertEqual(pth.read_text(encoding="utf-8").splitlines(), list(deployment.USERS_PATHS))
        self.assertFalse(any("uvr5" in value for value in deployment.USERS_PATHS))

    def test_v5_direct_source_repair_is_read_only_for_a_valid_core(self):
        source, _expected = self.source("v5")
        self.installer._project_owned_source(source, v5=True)
        target = self.installer.v5
        target.parent.mkdir(parents=True, exist_ok=True)
        source.rename(target)
        before = {path.relative_to(target).as_posix(): path.read_bytes()
                  for path in target.rglob("*") if path.is_file()}
        with patch.object(v5_deployment, "download", side_effect=AssertionError("network")), \
                patch.object(v5_deployment, "fetch_json", side_effect=AssertionError("network")):
            v5_deployment.source(self.app)
        after = {path.relative_to(target).as_posix(): path.read_bytes()
                 for path in target.rglob("*") if path.is_file()}
        self.assertEqual(before, after)
        self.assertNotIn("webui.py", after)

    def test_interrupted_private_projection_resumes_offline_without_reacquiring_archive(self):
        source, _expected = self.source()
        write_json(self.installer.stage / "legacy-extracted.json", {
            "binding": {"archive_sha256": setup_install.LEGACY_SHA,
                        "archive_size": setup_install.LEGACY_SIZE}, "source": str(source)})
        real_write = gsv_profile.write_json
        def interrupted(path, payload, *args, **kwargs):
            if Path(path).name == gsv_profile.RECEIPT_NAME:
                raise OSError("test-only interruption before marker")
            return real_write(path, payload, *args, **kwargs)
        with patch.object(gsv_profile, "write_json", side_effect=interrupted):
            with self.assertRaisesRegex(OSError, "test-only interruption"):
                self.installer._project_owned_source(source)
        self.assertFalse((source / "webui.py").exists())
        self.assertTrue((source / gsv_profile.INTENT_NAME).is_file())
        with patch.object(v5_deployment, "download", side_effect=AssertionError("no archive/network")):
            restored = self.installer._owned_source()
        self.assertEqual(restored, source)
        self.assertFalse((source / "webui.py").exists())
        self.assertTrue((source / gsv_profile.RECEIPT_NAME).is_file())
        self.installer._baseline(source)

    def test_v5_projection_resumes_a_parent_manifest_without_dropping_runtime(self):
        source, expected = self.source("v5")
        upstream = read_json(self.app / "voicepack_backend/source_baseline_v5.json")
        self.installer._project_owned_source(source, v5=True)
        component_path = source / "component_manifest.json"
        component = read_json(component_path)
        component["source_fingerprint"] = object_hash(upstream["files"])
        write_json(component_path, component)
        self.installer._project_owned_source(source, v5=True)
        updated = read_json(component_path)
        self.assertEqual(updated["source_fingerprint"], object_hash(expected["files"]))
        self.assertEqual(updated["runtime"], {"sentinel": "keep"})
        updated["source_fingerprint"] = "unknown fingerprint"
        write_json(component_path, updated)
        with self.assertRaises(ValueError):
            self.installer._project_owned_source(source, v5=True)
        self.assertEqual(read_json(component_path)["source_fingerprint"], "unknown fingerprint")

    def test_low_level_copy_cli_refuses_to_restore_an_unprojected_full_source(self):
        source = self.root / "external full source"
        source.mkdir()
        original = source / "webui.py"
        original.write_bytes(b"external original")
        with patch("sys.argv", ["deployment", "copy-gsv", "--source", str(source),
                                 "--tool-dir", str(self.app / "tool")]), \
                patch.object(deployment, "copy_gsv", side_effect=AssertionError("no raw publish")), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(deployment.main(), 1)
        self.assertEqual(original.read_bytes(), b"external original")
        self.assertFalse((self.app / "tool").exists())

    def test_every_model_component_installs_all_four_versions(self):
        for name in component_plan.MODEL_COMPONENTS:
            selected, _added = component_plan.resolve([name])
            self.assertTrue(set(component_plan.MODEL_COMPONENTS).issubset(selected), name)
        self.assertEqual(set(gsv_profile.RETAINED_VERSIONS),
                         {"v2ProPlus", "v4", "v5dev", "v5turbo"})

    def test_all_retained_model_files_are_pinned_and_removed_weights_are_not_candidates(self):
        installed = {"GPT_SoVITS/pretrained_models/" + name for name in setup_assets.MODEL_FILES}
        installed.update("GPT_SoVITS/pretrained_models/gsv-v5-pretrained/" + name
                         for name in v5_deployment.MODEL_FILES)
        self.assertTrue(set(gsv_profile.retained_model_paths()).issubset(installed))
        for name in ("gsv-v2final-pretrained/s1bert25hz-5kh-longer-epoch=12-step=369668.ckpt",
                     "gsv-v2final-pretrained/s2G2333k.pth", "gsv-v2final-pretrained/s2D2333k.pth",
                     "v2Pro/s2Gv2Pro.pth", "v2Pro/s2Dv2Pro.pth"):
            self.assertNotIn(name, setup_assets.MODEL_FILES)
        self.assertIn("s1v3.ckpt", setup_assets.MODEL_FILES)
        self.assertEqual(v5_deployment.TORCH_VERSION, "2.7.1")
        self.assertEqual(v5_deployment.TORCH_BUILD, "cu128")

    def test_v5_repair_cli_requires_explicit_confirmation_without_touching_helpers(self):
        with patch("sys.argv", ["v5_deployment", "source", "--app-root", str(self.app)]), \
                patch.object(v5_deployment, "source", side_effect=AssertionError("raw source download")), \
                patch.object(setup_install.Installer, "run", side_effect=AssertionError("install")):
            self.assertEqual(v5_deployment.main(), 1)
        self.assertFalse((self.app / "tool").exists())

    def test_confirmed_v5_repair_cli_routes_through_the_complete_model_installer(self):
        seen = []
        def installed(instance, *_args, **_kwargs):
            seen.append(instance.components)
            return {"status": "test-only"}
        for command in ("source", "models", "runtime", "dependencies"):
            with patch("sys.argv", ["v5_deployment", command, "--app-root", str(self.app), "--yes"]), \
                    patch.object(setup_install.Installer, "run", installed):
                self.assertEqual(v5_deployment.main(), 0)
        self.assertEqual(seen, [component_plan.MODEL_COMPONENTS] * 4)

    def test_no_minimum_space_or_size_target_is_in_the_installer(self):
        source = Path(setup_install.__file__).read_text(encoding="utf-8")
        self.assertNotIn("suggested = 60", source)
        self.assertIn("minimum_free_bytes=None", source)


if __name__ == "__main__":
    unittest.main()
