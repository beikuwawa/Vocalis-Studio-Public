"""Pinned runtime identity gates against real small filesystem fixtures.

No ML packages, interpreter binaries, downloads or GPU are executed here.
"""

import copy
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import runtime_profile
from voicepack_backend.storage import file_hash, object_hash, read_json, write_json


class RuntimeProfileIdentityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="运行环境 身份 中文 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.shared = self.root / "app/tool/gsv"
        self.profile_id = "unified-py312-cu128-v1"
        self.directory = self.shared / "runtimes" / self.profile_id
        content = {
            "runtime/python.exe": b"fixture-python-not-executable",
            "runtime/python312.dll": b"fixture-python-dll",
            "runtime/python312._pth": b"python312.zip\n.\nLib/site-packages\nimport site\n",
            "runtime/Lib/site-packages/example.py": b"value = 42\n",
            "resources/nltk_data/example.txt": b"local data only\n",
            "resources/open_jtalk_dic_utf_8-1.11/sys.dic": b"dictionary fixture",
            "bin/ffmpeg.exe": b"fixture-not-a-real-ffmpeg",
            "bin/ffprobe.exe": b"fixture-not-a-real-ffprobe",
        }
        files = {}
        for relative, data in content.items():
            path = self.directory / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            files[relative] = {"size": len(data), "sha256": file_hash(path)}
        self.identity = {"schema_version": 1, "profile_id": self.profile_id,
                         "python": "3.12.10", "torch": "2.7.1+cu128", "files": files}
        self.manifest = self.directory / "profile.json"
        self.marker = self.shared / runtime_profile.SELECTION_NAME
        self.baseline = self.root / "fixture_baseline.json"
        self.publish_identity(self.identity)
        self.baseline_patch = patch.object(runtime_profile, "BASELINE_PATH", self.baseline)
        self.baseline_patch.start()
        self.addCleanup(self.baseline_patch.stop)
        runtime_profile._cache.clear()
        self.addCleanup(runtime_profile._cache.clear)

    def publish_identity(self, identity):
        fingerprint = object_hash(identity)
        write_json(self.manifest, {"identity": identity})
        write_json(self.marker, {"schema_version": 1, "profile_id": self.profile_id,
                                  "path": "runtimes/" + self.profile_id, "fingerprint": fingerprint})
        write_json(self.baseline, {"schema_version": 1, "profiles": {
            self.profile_id: {"fingerprint": fingerprint, "file_count": len(identity["files"])}}})

    def resolve(self):
        return runtime_profile.resolve_runtime(self.shared)

    def test_no_selection_marker_preserves_legacy_compatibility(self):
        self.marker.unlink()
        self.assertIsNone(self.resolve())
        self.assertEqual(runtime_profile.snapshot_runtime(self.shared), {})

    def test_selected_profile_resolves_same_identity_from_both_source_roots(self):
        selected = self.resolve()
        v5 = self.shared / "bundles/official-v5-a3035089"
        v5.mkdir(parents=True)
        second = runtime_profile.resolve_runtime(v5)
        self.assertEqual(selected, second)
        self.assertEqual(selected.runtime_dir, self.directory / "runtime")
        self.assertEqual(selected.python, self.directory / "runtime/python.exe")
        self.assertEqual(selected.resources, self.directory / "resources")

    def test_invalid_marker_is_hard_failure_not_legacy_fallback(self):
        self.marker.write_text("not json", encoding="utf8")
        with self.assertRaises(ValueError):
            self.resolve()

    def test_unknown_profile_is_rejected_even_with_complete_files(self):
        write_json(self.baseline, {"schema_version": 1, "profiles": {}})
        with self.assertRaisesRegex(ValueError, "未登记"):
            self.resolve()

    def test_mixed_manifest_identity_is_rejected(self):
        identity = copy.deepcopy(self.identity)
        identity["torch"] = "2.7.0+cu128"
        write_json(self.manifest, {"identity": identity})
        with self.assertRaises(ValueError):
            self.resolve()

    def test_unapproved_versions_rejected_even_if_test_baseline_is_rebound(self):
        identity = copy.deepcopy(self.identity)
        identity["python"] = "3.9.13"
        self.publish_identity(identity)
        with self.assertRaisesRegex(ValueError, "版本"):
            self.resolve()

    def test_critical_python_change_after_cached_resolution_is_rejected(self):
        self.resolve()
        path = self.directory / "runtime/python.exe"
        path.write_bytes(b"corrupted different interpreter")
        with self.assertRaisesRegex(ValueError, "关键文件"):
            self.resolve()

    def test_missing_critical_python_is_rejected(self):
        (self.directory / "runtime/python312.dll").unlink()
        with self.assertRaises(ValueError):
            self.resolve()

    def test_resource_content_sha_is_verified(self):
        profile = self.resolve()
        runtime_profile.verify_resources(profile)
        path = self.directory / "resources/nltk_data/example.txt"
        original = path.read_bytes()
        path.write_bytes(b"x" * len(original))
        with self.assertRaisesRegex(ValueError, "资源"):
            runtime_profile.verify_resources(profile)

    def test_utility_content_sha_is_verified(self):
        profile = self.resolve()
        (self.directory / "bin/ffmpeg.exe").write_bytes(b"wrong utility")
        with self.assertRaisesRegex(ValueError, "资源"):
            runtime_profile.verify_resources(profile)

    def test_selection_path_traversal_is_rejected(self):
        marker = read_json(self.marker)
        marker["path"] = "runtimes/../outside"
        write_json(self.marker, marker)
        with self.assertRaises(ValueError):
            self.resolve()

    def test_inventory_path_traversal_is_rejected(self):
        identity = copy.deepcopy(self.identity)
        identity["files"]["runtime/../outside"] = {"size": 1, "sha256": "a" * 64}
        self.publish_identity(identity)
        with self.assertRaisesRegex(ValueError, "条目"):
            self.resolve()

    def test_real_file_symlink_is_rejected(self):
        original = self.directory / "runtime/python.exe"
        target = self.root / "external-python.exe"
        target.write_bytes(original.read_bytes())
        original.unlink()
        original.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "链接|重解析"):
            self.resolve()

    def test_real_directory_symlink_is_rejected(self):
        path = self.directory / "resources/nltk_data"
        target = self.root / "external-nltk"
        path.rename(target)
        path.symlink_to(target, target_is_directory=True)
        profile = self.resolve()
        with self.assertRaisesRegex(ValueError, "链接|重解析"):
            runtime_profile.verify_resources(profile)

    def test_real_broken_marker_symlink_is_not_treated_as_missing_selection(self):
        self.marker.unlink()
        self.marker.symlink_to(self.root / "absent-selection.json")
        with self.assertRaisesRegex(ValueError, "链接|重解析"):
            self.resolve()

    def test_frozen_request_mismatch_is_rejected(self):
        frozen = {"runtime_profile": runtime_profile.snapshot_runtime(self.shared)}
        self.assertEqual(runtime_profile.validate_request_runtime(frozen, self.shared), frozen["runtime_profile"])
        frozen["runtime_profile"]["fingerprint"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "已冻结"):
            runtime_profile.validate_request_runtime(frozen, self.shared)

    def test_historical_request_without_profile_remains_readable(self):
        actual = runtime_profile.validate_request_runtime({}, self.shared)
        self.assertEqual(actual["profile_id"], self.profile_id)

    def test_full_verify_rejects_unknown_file(self):
        profile = self.resolve()
        runtime_profile.verify_runtime(profile, full=True)
        (self.directory / "runtime/unregistered.pyd").write_bytes(b"unexpected extension")
        with self.assertRaisesRegex(ValueError, "未知|缺失"):
            runtime_profile.verify_runtime(profile, full=True)

    def test_full_verify_rejects_missing_file(self):
        profile = self.resolve()
        (self.directory / "runtime/Lib/site-packages/example.py").unlink()
        with self.assertRaises(ValueError):
            runtime_profile.verify_runtime(profile, full=True)

    def test_full_verify_rejects_same_size_module_tamper(self):
        profile = self.resolve()
        path = self.directory / "runtime/Lib/site-packages/example.py"
        path.write_bytes(b"v" * path.stat().st_size)
        with self.assertRaisesRegex(ValueError, "校验"):
            runtime_profile.verify_runtime(profile, full=True)

    def test_regular_task_gate_rejects_unknown_and_missing_modules(self):
        profile = self.resolve()
        path = self.directory / "runtime/unregistered.pyd"
        path.write_bytes(b"unexpected extension")
        with self.assertRaises(ValueError):
            runtime_profile.verify_runtime(profile)
        path.unlink()
        (self.directory / "runtime/Lib/site-packages/example.py").unlink()
        with self.assertRaises(ValueError):
            runtime_profile.verify_runtime(profile)

    def test_source_matched_py312_cache_header_is_still_unknown(self):
        profile = self.resolve()
        source = self.directory / "runtime/Lib/site-packages/example.py"
        source_stat = source.stat()
        self.assertEqual(file_hash(source), profile.files[
            "runtime/Lib/site-packages/example.py"]["sha256"])
        cache = source.parent / "__pycache__/example.cpython-312.pyc"
        cache.parent.mkdir()
        # Valid 3.12 timestamp-header metadata, not executable 3.12 bytecode.
        # The inventory must reject the extra before inspecting its body.
        header = struct.pack("<4sIII", bytes.fromhex("cb0d0d0a"), 0,
                             int(source_stat.st_mtime) & 0xFFFFFFFF,
                             source_stat.st_size & 0xFFFFFFFF)
        cache.write_bytes(header + b"opaque fixture body; never executed")
        original = {path.relative_to(self.root).as_posix(): file_hash(path)
                    for path in self.root.rglob("*") if path.is_file()}
        expected_inventory = copy.deepcopy(profile.files)
        with self.assertRaisesRegex(ValueError, "缺失0，额外1") as caught:
            runtime_profile.verify_runtime(profile, full=False)
        self.assertIn("example.cpython-312.pyc", str(caught.exception))
        self.assertEqual(profile.files, expected_inventory)
        self.assertEqual(original, {
            path.relative_to(self.root).as_posix(): file_hash(path)
            for path in self.root.rglob("*") if path.is_file()})

    def test_inventory_diagnostics_count_all_changes_without_repair(self):
        profile = self.resolve()
        missing = ("resources/nltk_data/example.txt",
                   "runtime/Lib/site-packages/example.py")
        for relative in missing:
            (self.directory / relative).unlink()
        for index in range(4):
            (self.directory / ("runtime/unregistered_%d.pyd" % index)).write_bytes(
                b"non-executable unknown fixture")
        original = {path.relative_to(self.root).as_posix(): file_hash(path)
                    for path in self.root.rglob("*") if path.is_file()}
        expected_inventory = copy.deepcopy(profile.files)
        for full in (False, True):
            with self.subTest(full=full):
                with self.assertRaisesRegex(ValueError, "缺失2，额外4") as caught:
                    runtime_profile.verify_runtime(profile, full=full)
                detail = str(caught.exception)
                for relative in missing:
                    self.assertIn("缺失：" + relative, detail)
                for index in range(3):
                    self.assertIn("额外：runtime/unregistered_%d.pyd" % index, detail)
                self.assertNotIn("unregistered_3.pyd", detail)
                self.assertIn("未忽略任何文件", detail)
        self.assertEqual(profile.files, expected_inventory)
        self.assertEqual(original, {
            path.relative_to(self.root).as_posix(): file_hash(path)
            for path in self.root.rglob("*") if path.is_file()})

    def test_root_move_preserves_relative_layout_and_identity(self):
        before = runtime_profile.snapshot_runtime(self.shared)
        destination = self.root / "moved 中文 空格/app/tool/gsv"
        destination.parent.mkdir(parents=True)
        self.shared.rename(destination)
        selected = runtime_profile.resolve_runtime(destination)
        self.assertEqual(selected.fingerprint, before["fingerprint"])
        self.assertEqual(selected.runtime_dir, destination / "runtimes" / self.profile_id / "runtime")
        self.assertTrue(runtime_profile.verify_runtime(selected, full=True))


if __name__ == "__main__":
    unittest.main()
