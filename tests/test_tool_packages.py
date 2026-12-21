"""Small inert ZIP fixtures only; no Python/runtime/model executes in these tests."""

import copy
import hashlib
import json
import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import tool_packages as packages
from voicepack_backend.storage import file_hash, read_json, write_json


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class ToolPackageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="可选组件 测试_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.packages = self.root / "app" / "tool" / "packages"
        self.assets = {"runtime/python.exe": b"INERT fixture: never an executable\n",
                       "adapter/worker.py": b"raise AssertionError('MUST NEVER EXECUTE')\n",
                       "gsv/GPT_SoVITS/core.py": b"fixture_data_only = True\n",
                       "licenses/LICENSE": b"INERT TEST FIXTURE ONLY\n"}
        self.manifest = {"schema_version": 1, "tool_id": packages.GSV_TOOL_ID,
                         "version": "test-1", "name": "测试 GSV 适配包",
                         "protocol": {"task": 1, "session": 1},
                         "capabilities": ["inference", "asr", "sovits_train", "gpt_train"],
                         "platform": {"os": ["Windows"], "arch": ["AMD64"]},
                         "hardware": {"cpu": True, "cuda": True, "precisions": ["float32", "float16"],
                                      "min_compute_capability": "7.0"},
                         "runtime": {"python": "runtime/python.exe", "python_version": "3.12.10"},
                         "entry": {"path": "adapter/worker.py", "mode": "json-stdio"},
                         "host_binding": {"adapter": "vocalis.gsv.v1", "gsv_root": "gsv",
                                          "versions": ["v2ProPlus", "v4", "v5dev", "v5turbo"]},
                         "files": [], "licenses": ["licenses/LICENSE"]}
        self.archive, self.index = self.make_package()

    def make_package(self, *, version=None, manifest_change=None, assets=None, path=None,
                     extra=None, raw_manifest=None, compression=zipfile.ZIP_STORED):
        value = copy.deepcopy(self.manifest)
        if version:
            value["version"] = version
        files = self.assets if assets is None else assets
        value["files"] = [{"path": name, "size": len(raw), "sha256": sha(raw)} for name, raw in files.items()]
        if manifest_change:
            manifest_change(value)
        raw = raw_manifest or json.dumps(value, ensure_ascii=False).encode("utf-8")
        path = path or self.root / (value["version"] + ".zip")
        with zipfile.ZipFile(path, "w", compression=compression) as handle:
            for name, data in files.items():
                handle.writestr(name, data)
            handle.writestr(packages.MANIFEST_NAME, raw)
            if extra:
                for name, data in extra:
                    handle.writestr(name, data)
        index = {"schema_version": 1, "packages": [{"tool_id": packages.GSV_TOOL_ID,
                 "version": value["version"], "archive_sha256": file_hash(path),
                 "manifest_sha256": sha(raw), "publisher": "INERT TEST FIXTURE",
                 "source": "local-unittest-only; NOT a trusted production release"}]}
        return path, index

    def install(self, archive=None, index=None, **kwargs):
        return packages.install_package(archive or self.archive, self.packages,
                                        confirmed=True, trusted_sources=index or self.index, **kwargs)

    def status(self, index=None, **kwargs):
        return packages.read_registered_tools(self.packages, trusted_sources=index or self.index,
                                              **kwargs)["tools"][packages.GSV_TOOL_ID]

    def test_static_unknown_is_inspectable_not_installable_no_execution(self):
        report = packages.inspect_package(self.archive)
        self.assertFalse(report["trusted"])
        self.assertFalse(report["installable"])
        self.assertEqual(report["file_count"], 4)
        with self.assertRaisesRegex(packages.ToolPackageError, "未受信任"):
            packages.install_package(self.archive, self.packages, confirmed=True)
        self.assertFalse(self.packages.exists())

    def test_confirmation_required_before_any_install_write(self):
        with self.assertRaisesRegex(packages.ToolPackageError, "尚未确认"):
            packages.install_package(self.archive, self.packages, trusted_sources=self.index)
        self.assertFalse(self.packages.exists())

    def test_trusted_install_reads_registered_explicit_paths_and_hashes(self):
        result = self.install()
        status = self.status()
        self.assertTrue(status["available"])
        self.assertTrue(status["trusted"])
        self.assertEqual(status["active"], result["package_id"])
        self.assertEqual(Path(status["python"]).read_bytes(), self.assets["runtime/python.exe"])
        self.assertEqual(Path(status["bindings"]["gsv_root"]), Path(result["root"]) / "gsv")
        self.assertEqual(read_json(self.packages / ".journals" / (result["transaction_id"] + ".json"))["state"], "complete")

    def test_long_valid_version_has_valid_registry_and_rollback_id(self):
        archive, index = self.make_package(version="v" * 64)
        # A long package version is valid, but needs a launchable install root.
        self.packages = self.root / "p"
        result = self.install(archive, index)
        self.assertEqual(len(result["package_id"]), 81)
        self.assertTrue(self.status(index)["available"])
        packages.select_tool_version(self.packages, packages.GSV_TOOL_ID, result["package_id"], trusted_sources=index)

    def test_windows_runtime_path_utf16_258_259_260_boundary(self):
        prefix, suffix = str(self.root) + os.sep, os.sep + "python.exe"
        for size in (258, 259, 260):
            with self.subTest(size=size):
                filler = "x" * (size - len((prefix + suffix).encode("utf-16-le")) // 2)
                path = Path(prefix + filler + suffix)
                self.assertEqual(len(str(path).encode("utf-16-le")) // 2, size)
                if size < 260:
                    self.assertEqual(packages.validate_windows_runtime_path(path, system="Windows"), path)
                else:
                    with self.assertRaisesRegex(packages.ToolPackageError, "QProcess.*更短目录"):
                        packages.validate_windows_runtime_path(path, system="Windows")

    def test_windows_runtime_path_counts_non_bmp_as_two_units(self):
        prefix, suffix = str(self.root) + os.sep, os.sep + "python.exe"
        filler = "x" * (258 - len((prefix + suffix).encode("utf-16-le")) // 2)
        accepted = Path(prefix + filler + "高" + suffix)
        rejected = Path(prefix + filler + "😀" + suffix)
        self.assertEqual(len(str(accepted).encode("utf-16-le")) // 2, 259)
        self.assertEqual(len(str(rejected).encode("utf-16-le")) // 2, 260)
        packages.validate_windows_runtime_path(accepted, system="Windows")
        with self.assertRaisesRegex(packages.ToolPackageError, "当前260"):
            packages.validate_windows_runtime_path(rejected, system="Windows")

    def long_runtime_package(self, version="long-runtime"):
        relative = "runtime/" + "nested_" + "x" * 180 + "/python.exe"
        assets = dict(self.assets)
        assets[relative] = assets.pop("runtime/python.exe")
        archive, index = self.make_package(version=version, assets=assets,
            manifest_change=lambda value: value["runtime"].update(python=relative))
        return archive, index

    def test_long_runtime_rejected_before_install_writes_or_extract(self):
        archive, index = self.long_runtime_package()
        events = []
        with patch.object(packages.platform, "system", return_value="Windows"):
            with self.assertRaisesRegex(packages.ToolPackageError, "QProcess.*更短目录"):
                self.install(archive, index, progress=events.append)
        self.assertFalse(self.packages.exists())
        self.assertFalse(any(event["phase"] == "extracting" for event in events))

    def test_long_runtime_update_preserves_previous_active_and_journals(self):
        original = self.install()
        before = (self.packages / packages.REGISTRY_NAME).read_bytes()
        journals = {path.name: path.read_bytes() for path in (self.packages / ".journals").glob("*.json")}
        archive, new_index = self.long_runtime_package()
        index = {"schema_version": 1, "packages": self.index["packages"] + new_index["packages"]}
        with patch.object(packages.platform, "system", return_value="Windows"):
            with self.assertRaisesRegex(packages.ToolPackageError, "QProcess"):
                self.install(archive, index)
        self.assertEqual((self.packages / packages.REGISTRY_NAME).read_bytes(), before)
        self.assertEqual(self.status(index)["active"], original["package_id"])
        self.assertEqual({path.name: path.read_bytes() for path in (self.packages / ".journals").glob("*.json")}, journals)
        self.assertEqual(len(list((self.packages / packages.GSV_TOOL_ID).iterdir())), 1)

    def test_long_runtime_recovery_rejected_without_changing_prior_state(self):
        original = self.install()
        archive, new_index = self.long_runtime_package()
        index = {"schema_version": 1, "packages": self.index["packages"] + new_index["packages"]}
        cancelled = [False]
        def progress(event):
            if event["phase"] == "extracting":
                cancelled[0] = True
        # Emulate an old installer journal created before the launch-length
        # gate existed. Only its first inert member is written, never executed.
        with patch.object(packages, "validate_windows_runtime_path", side_effect=lambda path, **kw: path):
            with self.assertRaises(packages.ToolPackageCancelled):
                self.install(archive, index, cancel=lambda: cancelled[0], progress=progress)
        journal_path = next(path for path in (self.packages / ".journals").glob("*.json")
                            if read_json(path)["state"] == "cancelled")
        journal_before = journal_path.read_bytes()
        registry_before = (self.packages / packages.REGISTRY_NAME).read_bytes()
        with patch.object(packages.platform, "system", return_value="Windows"):
            with self.assertRaisesRegex(packages.ToolPackageError, "QProcess"):
                packages.recover_installation(self.packages, journal_path.stem,
                    confirmed=True, trusted_sources=index)
        self.assertEqual(journal_path.read_bytes(), journal_before)
        self.assertEqual((self.packages / packages.REGISTRY_NAME).read_bytes(), registry_before)
        self.assertEqual(self.status(index)["active"], original["package_id"])

    def test_existing_activation_rechecks_launch_path_without_registry_change(self):
        original = self.install()
        packages.set_tool_enabled(self.packages, packages.GSV_TOOL_ID, False)
        before = (self.packages / packages.REGISTRY_NAME).read_bytes()
        with patch.object(packages, "validate_windows_runtime_path",
                          side_effect=packages.ToolPackageError("QProcess path now too long")):
            with self.assertRaisesRegex(packages.ToolPackageError, "QProcess"):
                packages.set_tool_enabled(self.packages, packages.GSV_TOOL_ID, True, trusted_sources=self.index)
            with self.assertRaisesRegex(packages.ToolPackageError, "QProcess"):
                packages.select_tool_version(self.packages, packages.GSV_TOOL_ID, original["package_id"], trusted_sources=self.index)
        self.assertEqual((self.packages / packages.REGISTRY_NAME).read_bytes(), before)

    def long_native_package(self, version="long-native"):
        assets = dict(self.assets)
        assets["runtime/torch/" + "deep_" + "x" * 180 + "/asmjit.dll"] = b"INERT DLL FIXTURE, NEVER LOADED"
        return self.make_package(version=version, assets=assets)

    def test_short_python_does_not_hide_native_259_260_boundary(self):
        prefix, suffix = str(self.root) + os.sep, os.sep + "asmjit.dll"
        filler = "x" * (259 - len((prefix + suffix).encode("utf-16-le")) // 2)
        native = Path(prefix + filler + suffix)
        python = self.root / "python.exe"
        packages.validate_windows_runtime_path(python, native_paths=(native,), system="Windows")
        with self.assertRaisesRegex(packages.ToolPackageError, "原生库.*当前260"):
            packages.validate_windows_runtime_path(python,
                native_paths=(Path(prefix + filler + "x" + suffix),), system="Windows")

    def test_long_native_rejected_before_install_writes_or_extract(self):
        archive, index = self.long_native_package()
        events = []
        with patch.object(packages.platform, "system", return_value="Windows"):
            with self.assertRaisesRegex(packages.ToolPackageError, "原生库.*asmjit.dll"):
                self.install(archive, index, progress=events.append)
        self.assertFalse(self.packages.exists())
        self.assertFalse(any(event["phase"] == "extracting" for event in events))

    def test_long_native_update_and_recovery_keep_old_active_and_registry(self):
        original = self.install()
        archive, new_index = self.long_native_package()
        index = {"schema_version": 1, "packages": self.index["packages"] + new_index["packages"]}
        registry_path = self.packages / packages.REGISTRY_NAME
        before = registry_path.read_bytes()
        journals = {p.name: p.read_bytes() for p in (self.packages / ".journals").glob("*.json")}
        with patch.object(packages.platform, "system", return_value="Windows"):
            with self.assertRaisesRegex(packages.ToolPackageError, "原生库"):
                self.install(archive, index)
        self.assertEqual(registry_path.read_bytes(), before)
        self.assertEqual({p.name: p.read_bytes() for p in (self.packages / ".journals").glob("*.json")}, journals)
        cancelled = [False]
        def progress(event):
            if event["phase"] == "extracting":
                cancelled[0] = True
        with patch.object(packages, "validate_windows_runtime_path", side_effect=lambda path, **kw: path):
            with self.assertRaises(packages.ToolPackageCancelled):
                self.install(archive, index, cancel=lambda: cancelled[0], progress=progress)
        journal = next(p for p in (self.packages / ".journals").glob("*.json")
                       if read_json(p)["state"] == "cancelled")
        journal_before = journal.read_bytes()
        with patch.object(packages.platform, "system", return_value="Windows"):
            with self.assertRaisesRegex(packages.ToolPackageError, "原生库"):
                packages.recover_installation(self.packages, journal.stem, confirmed=True, trusted_sources=index)
        self.assertEqual(journal.read_bytes(), journal_before)
        self.assertEqual(registry_path.read_bytes(), before)
        self.assertEqual(self.status(index)["active"], original["package_id"])

    def test_metadata_fast_read_is_not_execution_authorization(self):
        self.install()
        with patch.object(packages, "_verify_tree", side_effect=AssertionError("no full hash in metadata")):
            status = self.status(verify_files=False)
        self.assertFalse(status["available"])
        self.assertFalse(status["verified_files"])
        self.assertIn("gsv_root", status["bindings"])

    def test_metadata_memo_is_small_deepcopied_and_full_verify_bypasses(self):
        self.install()
        original = packages._registered_version
        with patch.object(packages, "_registered_version", wraps=original) as validate:
            first = self.status(verify_files=False)
            self.assertNotIn("manifest", first)
            self.assertNotIn("files", first["manifest_summary"])
            first["bindings"]["gsv_root"] = "changed consumer copy"
            second = self.status(verify_files=False)
            self.assertEqual(validate.call_count, 1)
            self.assertNotEqual(first["bindings"], second["bindings"])
            self.assertFalse(second["available"])
            self.status()
            self.status()
            self.assertEqual(validate.call_count, 3)

    def test_metadata_memo_invalidates_dict_revocation_and_manifest_change(self):
        result = self.install()
        self.assertTrue(self.status(verify_files=False)["trusted"])
        self.index["packages"][0]["revoked"] = True
        self.assertFalse(self.status(verify_files=False).get("trusted", False))
        self.index["packages"][0]["revoked"] = False
        self.assertTrue(self.status(verify_files=False)["trusted"])
        path = Path(result["root"]) / packages.MANIFEST_NAME
        path.write_bytes(path.read_bytes() + b" ")
        self.assertIn("描述校验失败", self.status(verify_files=False)["reason"])

    def test_metadata_memo_invalidates_trust_file_and_registry_switch(self):
        original = self.install()
        path, index2 = self.make_package(version="cache-2")
        index = {"schema_version": 1, "packages": self.index["packages"] + index2["packages"]}
        catalog = self.root / "trusted-catalog.json"
        write_json(catalog, index)
        self.assertEqual(self.status(catalog, verify_files=False)["active"], original["package_id"])
        latest = self.install(path, index)
        self.assertEqual(self.status(catalog, verify_files=False)["active"], latest["package_id"])
        index["packages"][1]["revoked"] = True
        write_json(catalog, index)
        self.assertFalse(self.status(catalog, verify_files=False).get("trusted", False))
        packages.set_tool_enabled(self.packages, packages.GSV_TOOL_ID, False)
        self.assertFalse(self.status(catalog, verify_files=False)["enabled"])

    def test_metadata_cache_still_rejects_reparse_manifest_on_hit(self):
        result = self.install()
        self.status(verify_files=False)
        manifest = Path(result["root"]) / packages.MANIFEST_NAME
        real = Path.lstat
        def lstat(path, *args, **kwargs):
            info = real(path, *args, **kwargs)
            if path == manifest:
                class Linked:
                    st_mode = info.st_mode
                    st_file_attributes = 0x400
                return Linked()
            return info
        with patch.object(Path, "lstat", lstat), self.assertRaisesRegex(packages.ToolPackageError, "重解析点"):
            self.status(verify_files=False)

    def test_self_declared_publisher_does_not_create_trust(self):
        index = copy.deepcopy(self.index)
        index["packages"][0]["archive_sha256"] = "0" * 64
        self.assertFalse(packages.inspect_package(self.archive, trusted_sources=index)["trusted"])

    def test_revoked_and_duplicated_trust_entries_fail_closed(self):
        index = copy.deepcopy(self.index)
        index["packages"][0]["revoked"] = True
        self.assertFalse(packages.inspect_package(self.archive, trusted_sources=index)["trusted"])
        self.install()
        self.assertFalse(self.status(index)["available"])
        index = copy.deepcopy(self.index)
        index["packages"] *= 2
        with self.assertRaisesRegex(packages.ToolPackageError, "重复"):
            packages.inspect_package(self.archive, trusted_sources=index)

    def test_platform_incompatible_and_protocol_incompatible(self):
        self.assertFalse(packages.inspect_package(self.archive, trusted_sources=self.index,
                                                system="Linux", machine="AMD64")["installable"])
        path, _ = self.make_package(version="protocol", manifest_change=lambda m: m["protocol"].update(task=2))
        with self.assertRaisesRegex(packages.ToolPackageError, "协议不兼容"):
            packages.inspect_package(path)

    def test_only_known_gsv_binding_and_four_versions(self):
        for field, bad in (("adapter", "load.arbitrary.plugin"), ("versions", ["v1"])):
            with self.subTest(field=field):
                path, _ = self.make_package(version=field, manifest_change=lambda m: m["host_binding"].update({field: bad}))
                with self.assertRaises(packages.ToolPackageError):
                    packages.inspect_package(path)
        path, _ = self.make_package(version="other-id", manifest_change=lambda m: m.update(tool_id="arbitrary-tool"))
        with self.assertRaisesRegex(packages.ToolPackageError, "固定工具"):
            packages.inspect_package(path)

    def test_paths_traversal_absolute_ads_aliases_and_control_characters(self):
        for index, name in enumerate(("../escape", "/absolute", "C:/escape", "\\\\server\\escape",
                                      "a\\b", "a:stream", "a//b", "a/./b", "CON.txt", "a. ",
                                      "a/../b", "a/\x00b", "a/COM1.py", "a/space ", "a/*", "COM¹.txt", "CONOUT$")):
            with self.subTest(name=name):
                path, _ = self.make_package(version="bad-" + str(index), extra=[(name, b"bad")])
                with self.assertRaises(packages.ToolPackageError):
                    packages.inspect_package(path)
        self.assertFalse((self.root / "escape").exists())

    def test_case_collisions_extra_members_and_missing_members(self):
        for name in ("RUNTIME/PYTHON.EXE", "extra.exe"):
            path, _ = self.make_package(version="collision", extra=[(name, b"x")])
            with self.assertRaises(packages.ToolPackageError):
                packages.inspect_package(path)
        path, _ = self.make_package(version="missing", manifest_change=lambda m: m["files"].append(
            {"path": "missing.py", "size": 1, "sha256": sha(b"x")}))
        with self.assertRaisesRegex(packages.ToolPackageError, "清单不一致"):
            packages.inspect_package(path)

    def test_symlink_fifo_reparse_and_encryption_member_rejected(self):
        for mode in (stat.S_IFLNK | 0o777, stat.S_IFIFO | 0o644):
            info = zipfile.ZipInfo("evil")
            info.create_system = 3
            info.external_attr = mode << 16
            path, _ = self.make_package(version="special", extra=[(info, b"target")])
            with self.assertRaisesRegex(packages.ToolPackageError, "链接、特殊文件"):
                packages.inspect_package(path)
        info = zipfile.ZipInfo("junction")
        info.external_attr = 0x400
        path, _ = self.make_package(version="reparse", extra=[(info, b"")])
        with self.assertRaises(packages.ToolPackageError):
            packages.inspect_package(path)

    def test_zip_bomb_ratio_limits_and_manifest_limit(self):
        assets = dict(self.assets, **{"large.txt": b"A" * (1024 * 1024)})
        path, _ = self.make_package(version="bomb", assets=assets, compression=zipfile.ZIP_DEFLATED)
        with self.assertRaisesRegex(packages.ToolPackageError, "压缩比"):
            packages.inspect_package(path)
        for limits in ({"max_files": 2}, {"max_total_bytes": 10}, {"max_archive_bytes": 10},
                       {"max_manifest_bytes": 10}, {"max_ratio": float("nan")}):
            with self.subTest(limits=limits), self.assertRaises(packages.ToolPackageError):
                packages.inspect_package(self.archive, limits=limits)

    def test_duplicate_json_keys_and_nonfinite_are_invalid(self):
        for raw in (b'{"schema_version":1,"schema_version":1}', b'{"schema_version":NaN}'):
            path, _ = self.make_package(version="badjson", raw_manifest=raw)
            with self.assertRaises(packages.ToolPackageError):
                packages.inspect_package(path)

    def test_file_directory_collision_empty_directory_and_part_name(self):
        path, _ = self.make_package(version="dir", extra=[("unknown/", b"")])
        with self.assertRaises(packages.ToolPackageError):
            packages.inspect_package(path)
        assets = dict(self.assets, **{"gsv": b"file"})
        path, _ = self.make_package(version="prefix", assets=assets)
        with self.assertRaisesRegex(packages.ToolPackageError, "文件与目录"):
            packages.inspect_package(path)
        assets = dict(self.assets, **{"gsv/a.vocalis-part": b"file"})
        path, _ = self.make_package(version="partname", assets=assets)
        with self.assertRaises(packages.ToolPackageError):
            packages.inspect_package(path)

    def test_payload_hash_failure_never_registers(self):
        path, index = self.make_package(version="wrong-hash", manifest_change=lambda m: m["files"][0].update(sha256="0" * 64))
        with self.assertRaisesRegex(packages.ToolPackageError, "SHA-256"):
            self.install(path, index)
        self.assertFalse((self.packages / packages.REGISTRY_NAME).exists())
        self.assertFalse((self.packages / packages.GSV_TOOL_ID).exists())

    def test_cancel_extract_and_explicit_resume_revalidates_files(self):
        cancelled = [False]
        events = []
        def progress(event):
            events.append(event)
            # Aggregate progress is throttled, not one callback per file.
            # Cancel after extraction, before publication, then tamper the
            # residual runtime to prove recovery never trusts that staging.
            if event["phase"] == "extracting" and event["current"] == event["total"]:
                cancelled[0] = True
        with self.assertRaises(packages.ToolPackageCancelled):
            self.install(cancel=lambda: cancelled[0], progress=progress)
        transaction = next(e["transaction_id"] for e in events if e["phase"] == "extracting")
        self.assertFalse((self.packages / packages.REGISTRY_NAME).exists())
        stage = self.packages / ".staging" / transaction
        (stage / "runtime" / "python.exe").write_bytes(b"CORRUPTED STAGING")
        result = packages.recover_installation(self.packages, transaction, confirmed=True, trusted_sources=self.index)
        self.assertTrue(self.status()["available"])
        self.assertEqual((Path(result["root"]) / "runtime/python.exe").read_bytes(), self.assets["runtime/python.exe"])

    def test_cancel_during_large_member_resumes_partial_safely(self):
        assets = dict(self.assets, **{"gsv/large.bin": os.urandom(3 * 1024 * 1024)})
        path, index = self.make_package(version="mid-file", assets=assets)
        cancelled = [False]
        original_read = zipfile.ZipExtFile.read
        def read(stream, *args, **kwargs):
            result = original_read(stream, *args, **kwargs)
            if stream.name == "gsv/large.bin" and result:
                cancelled[0] = True
            return result
        with patch.object(zipfile.ZipExtFile, "read", read), self.assertRaises(packages.ToolPackageCancelled):
            self.install(path, index, cancel=lambda: cancelled[0])
        journals = list((self.packages / ".journals").glob("*.json"))
        self.assertEqual(len(journals), 1)
        result = packages.recover_installation(self.packages, journals[0].stem, confirmed=True, trusted_sources=index)
        self.assertEqual(file_hash(Path(result["root"]) / "gsv/large.bin"), sha(assets["gsv/large.bin"]))

    def test_recovery_rejects_modified_archive_and_tampered_path(self):
        cancelled = [False]
        def progress(event):
            if event["phase"] == "extracting":
                cancelled[0] = True
        with self.assertRaises(packages.ToolPackageCancelled):
            self.install(cancel=lambda: cancelled[0], progress=progress)
        journal_path = next((self.packages / ".journals").glob("*.json"))
        self.archive.write_bytes(self.archive.read_bytes() + b"changed")
        # Original exact allowlist no longer authorizes the new archive.
        with self.assertRaises(packages.ToolPackageError):
            packages.recover_installation(self.packages, journal_path.stem, confirmed=True, trusted_sources=self.index)
        journal = read_json(journal_path)
        journal["stage"] = "../../outside"
        write_json(journal_path, journal)
        with self.assertRaisesRegex(packages.ToolPackageError, "恢复记录损坏"):
            packages.recover_installation(self.packages, journal_path.stem, confirmed=True, trusted_sources=self.index)

    def test_crash_after_publish_before_registry_recovers_without_replace(self):
        with patch.object(packages, "_write_registry", side_effect=OSError("injected registry failure")):
            with self.assertRaisesRegex(OSError, "injected"):
                self.install()
        journal_path = next((self.packages / ".journals").glob("*.json"))
        value = read_json(journal_path)
        self.assertEqual(value["phase"], "published")
        destination = self.packages / value["destination"]
        old_hash = file_hash(destination / "runtime/python.exe")
        result = packages.recover_installation(self.packages, journal_path.stem, confirmed=True, trusted_sources=self.index)
        self.assertEqual(result["root"], str(destination))
        self.assertEqual(file_hash(destination / "runtime/python.exe"), old_hash)
        self.assertTrue(self.status()["available"])

    def test_actual_atomic_registry_replace_failure_preserves_previous_version(self):
        original = self.install()
        old_registry = (self.packages / packages.REGISTRY_NAME).read_bytes()
        archive2, index2 = self.make_package(version="atomic-2")
        index = {"schema_version": 1, "packages": self.index["packages"] + index2["packages"]}
        real_replace = os.replace
        def fail_registry(source, destination):
            if Path(destination) == self.packages / packages.REGISTRY_NAME:
                raise OSError("injected atomic replace failure")
            return real_replace(source, destination)
        with patch("voicepack_backend.storage.os.replace", fail_registry):
            with self.assertRaisesRegex(OSError, "injected atomic"):
                self.install(archive2, index)
        self.assertEqual((self.packages / packages.REGISTRY_NAME).read_bytes(), old_registry)
        self.assertEqual(self.status(index)["active"], original["package_id"])
        pending = [j for j in packages.read_installation_journals(self.packages) if j["state"] == "failed"]
        self.assertEqual(len(pending), 1)
        packages.recover_installation(self.packages, pending[0]["transaction_id"], confirmed=True, trusted_sources=index)
        self.assertEqual(self.status(index)["version"], "atomic-2")

    def test_update_keeps_previous_version_rollback_and_explicit_disable(self):
        original = self.install()
        archive2, index2 = self.make_package(version="test-2")
        index = {"schema_version": 1, "packages": self.index["packages"] + index2["packages"]}
        updated = self.install(archive2, index)
        self.assertNotEqual(original["root"], updated["root"])
        self.assertTrue(Path(original["root"]).is_dir())
        packages.select_tool_version(self.packages, packages.GSV_TOOL_ID, original["package_id"], trusted_sources=index)
        self.assertEqual(self.status(index)["root"], original["root"])
        packages.set_tool_enabled(self.packages, packages.GSV_TOOL_ID, False)
        self.assertTrue(self.status(index)["registered"])
        self.assertFalse(self.status(index)["enabled"])
        self.assertFalse(self.status(index)["available"])
        packages.set_tool_enabled(self.packages, packages.GSV_TOOL_ID, True, trusted_sources=index)
        self.assertTrue(self.status(index)["available"])

    def test_completed_recovery_does_not_undo_later_update(self):
        original = self.install()
        archive2, index2 = self.make_package(version="later-2")
        index = {"schema_version": 1, "packages": self.index["packages"] + index2["packages"]}
        latest = self.install(archive2, index)
        result = packages.recover_installation(self.packages, original["transaction_id"], confirmed=True, trusted_sources=index)
        self.assertEqual(result["state"], "already_complete")
        self.assertEqual(self.status(index)["active"], latest["package_id"])

    def test_deployment_lock_contention_refuses_without_replacing_registry(self):
        result = self.install()
        with packages.deployment_lock(self.packages):
            with self.assertRaisesRegex(ValueError, "另一个部署进程"):
                self.install()
        self.assertEqual(self.status()["active"], result["package_id"])

    def test_same_version_different_bytes_does_not_publish_or_replace(self):
        original = self.install()
        assets = dict(self.assets)
        assets["gsv/GPT_SoVITS/core.py"] = b"different\n"
        path, index2 = self.make_package(assets=assets, path=self.root / "different.zip")
        with self.assertRaisesRegex(packages.ToolPackageError, "相同版本"):
            self.install(path, index2)
        self.assertEqual(self.status()["active"], original["package_id"])
        self.assertEqual(len(list((self.packages / packages.GSV_TOOL_ID).iterdir())), 1)

    def test_tampered_runtime_or_manifest_fails_closed(self):
        result = self.install()
        root = Path(result["root"])
        (root / "runtime/python.exe").write_bytes(b"changed")
        self.assertFalse(self.status()["available"])
        self.assertIn("校验失败", self.status()["reason"])
        (root / packages.MANIFEST_NAME).write_text("{}", encoding="utf-8")
        self.assertIn("描述校验失败", self.status()["reason"])

    def test_registry_corruption_cannot_mean_unregistered_or_fallback(self):
        self.packages.mkdir(parents=True)
        (self.packages / packages.REGISTRY_NAME).write_text('{"schema_version":99}', encoding="utf-8")
        with self.assertRaisesRegex(packages.ToolPackageError, "损坏"):
            packages.read_registered_tools(self.packages)

    def test_registry_external_path_rejected_and_external_asset_preserved(self):
        result = self.install()
        external = self.root / "user models"
        external.mkdir()
        (external / "precious.pth").write_bytes(b"private model unchanged")
        value = read_json(self.packages / packages.REGISTRY_NAME)
        value["tools"][packages.GSV_TOOL_ID]["versions"][result["package_id"]]["path"] = str(external)
        write_json(self.packages / packages.REGISTRY_NAME, value)
        with self.assertRaises(packages.ToolPackageError):
            packages.uninstall_tool_version(self.packages, packages.GSV_TOOL_ID, result["package_id"], confirmed=True)
        self.assertEqual((external / "precious.pth").read_bytes(), b"private model unchanged")

    def test_busy_existing_session_blocks_state_changes_and_upgrade(self):
        result = self.install()
        busy = lambda tool, version: True
        for operation in (
                lambda: packages.set_tool_enabled(self.packages, packages.GSV_TOOL_ID, False, in_use=busy),
                lambda: packages.select_tool_version(self.packages, packages.GSV_TOOL_ID, result["package_id"], trusted_sources=self.index, in_use=busy),
                lambda: packages.uninstall_tool_version(self.packages, packages.GSV_TOOL_ID, result["package_id"], confirmed=True, in_use=busy),
                lambda: self.install(in_use=busy)):
            with self.assertRaisesRegex(packages.ToolPackageError, "仍被现有任务"):
                operation()
        self.assertTrue(self.status()["available"])

    def test_uninstall_requires_confirmation_retains_assets_and_disabled_record(self):
        result = self.install()
        with self.assertRaises(packages.ToolPackageError):
            packages.uninstall_tool_version(self.packages, packages.GSV_TOOL_ID, result["package_id"])
        receipt = packages.uninstall_tool_version(self.packages, packages.GSV_TOOL_ID, result["package_id"], confirmed=True)
        self.assertTrue(receipt["files_retained"])
        self.assertTrue(Path(result["root"]).is_dir())
        self.assertIsNone(self.status()["active"])
        self.assertFalse(self.status()["enabled"])
        packages.select_tool_version(self.packages, packages.GSV_TOOL_ID, result["package_id"], trusted_sources=self.index)
        self.assertTrue(self.status()["available"])

    def test_local_trust_index_file_not_package_supplied_index(self):
        path = self.root / "trusted-fixtures.json"
        write_json(path, self.index)
        self.assertTrue(packages.inspect_package(self.archive, trusted_sources=path)["trusted"])
        self.assertFalse(packages.inspect_package(self.archive)["trusted"])

    def test_empty_registry_does_not_require_trust_catalog_or_write(self):
        status = packages.read_registered_tools(self.packages, trusted_sources=self.root / "not-yet-created.json")
        self.assertEqual(status["tools"], {})
        self.assertFalse(self.packages.exists())

    def test_cancel_static_hash_does_not_create_registry_or_journal(self):
        with self.assertRaises(packages.ToolPackageCancelled):
            self.install(cancel=lambda: True)
        self.assertFalse(self.packages.exists())

    def test_development_builder_streams_only_explicit_allowlist_no_trust(self):
        source = self.root / "existing components"
        for name, data in self.assets.items():
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (source / "secret.wav").write_bytes(b"must not include")
        manifest = copy.deepcopy(self.manifest)
        manifest.pop("files")
        output = self.root / "开发组件 包.zip"
        report = packages.build_development_package(source, output, manifest=manifest, files=list(self.assets))
        self.assertTrue(report["development_only"])
        self.assertFalse(report["trusted"])
        with zipfile.ZipFile(output) as handle:
            self.assertNotIn("secret.wav", handle.namelist())
            for name, raw in self.assets.items():
                self.assertEqual(handle.read(name), raw)

    def test_builder_cancel_and_existing_archive_preserved(self):
        source = self.root / "src"
        source.mkdir()
        (source / "a").write_bytes(b"x")
        manifest = copy.deepcopy(self.manifest)
        manifest.pop("files")
        with self.assertRaises(packages.ToolPackageCancelled):
            packages.build_development_package(source, self.root / "cancelled.zip", manifest=manifest, files=["a"], cancel=lambda: True)
        self.assertFalse((self.root / "cancelled.zip").exists())
        with self.assertRaises(packages.ToolPackageError):
            packages.build_development_package(source, self.archive, manifest=manifest, files=["a"])

    def test_link_path_is_rejected_before_following(self):
        # Deterministic filesystem metadata injection, not a claim of real junction creation.
        real = Path.lstat
        def lstat(path, *args, **kwargs):
            info = real(path, *args, **kwargs)
            if path == self.archive:
                class Linked:
                    st_mode = info.st_mode
                    st_file_attributes = 0x400
                return Linked()
            return info
        with patch.object(Path, "lstat", lstat), self.assertRaisesRegex(packages.ToolPackageError, "重解析点"):
            packages.inspect_package(self.archive)


if __name__ == "__main__":
    unittest.main()
