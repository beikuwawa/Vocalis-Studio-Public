"""Small filesystem fixtures only: no installed tools, Qt windows or models."""

import json
import os
import stat
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from voicepack_backend.bundles import V5_BUNDLE, V5_VERSIONS
from voicepack_backend.component_overview import (
    DirectorySizeCache, collect_tool_overview, model_version_overview)
from voicepack_backend.configuration import config_template, training_entry
from voicepack_backend.gsv_profile import retained_model_paths
from voicepack_backend.tool_paths import ToolPaths
from voicepack_backend.version_policy import SUPPORTED_VERSIONS


class ComponentOverviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.paths = ToolPaths(self.root)

    def file(self, relative, content=b"fixture"):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def json(self, relative, value):
        return self.file(relative, json.dumps(value).encode("utf-8"))

    def model_fixture(self):
        gsv = self.paths.tool_dir / "gsv"
        for relative in retained_model_paths():
            self.file(gsv / relative)
        for relative in ("chinese-roberta-wwm-ext-large/config.json",
                         "chinese-roberta-wwm-ext-large/tokenizer.json",
                         "chinese-roberta-wwm-ext-large/pytorch_model.bin",
                         "chinese-hubert-base/config.json",
                         "chinese-hubert-base/preprocessor_config.json",
                         "chinese-hubert-base/pytorch_model.bin",
                         "fast_langdetect/lid.176.bin"):
            self.file(gsv / "GPT_SoVITS/pretrained_models" / relative)
        for version in SUPPORTED_VERSIONS:
            source = gsv / "bundles" / V5_BUNDLE if version in V5_VERSIONS else gsv
            for relative in ("runtime/python.exe", "GPT_SoVITS/TTS_infer_pack/TTS.py",
                             "GPT_SoVITS/prepare_datasets/1-get-text.py",
                             "GPT_SoVITS/prepare_datasets/2-get-hubert-wav32k.py",
                             "GPT_SoVITS/prepare_datasets/3-get-semantic.py"):
                self.file(source / relative)
            for kind in ("sovits_train", "gpt_train"):
                self.file(source / training_entry(version, kind))
                self.file(source / config_template(version, kind))
        return gsv

    def test_metadata_size_categories_and_hardlink_without_content_reads(self):
        dataset = self.file("项目 空格/dataset/a.wav", b"12345")
        self.file("项目 空格/models/b.pth", b"123")
        self.file("项目 空格/info.json", b"12")
        # The restricted Windows filesystem denies creating hardlinks. Model
        # only DirEntry's native identity; bytes/paths remain real fixtures.
        self.file(dataset.with_name("copy.wav"), b"12345")
        original_scandir = os.scandir
        @contextmanager
        def identity_scandir(path):
            with original_scandir(path) as entries:
                yield (SimpleNamespace(name=entry.name, stat=lambda follow_symlinks=False, entry=entry:
                    dataset.stat() if entry.name == "copy.wav" else entry.stat(follow_symlinks=follow_symlinks))
                    for entry in entries)
        cache = DirectorySizeCache()
        with patch.object(Path, "open", side_effect=AssertionError("content read")), \
             patch("os.scandir", side_effect=identity_scandir):
            result = cache.measure(dataset.parent.parent,
                categories={"datasets": [dataset.parent], "models": [dataset.parent.parent / "models"]})
        self.assertTrue(result["complete"])
        self.assertEqual(result["size_bytes"], 10)
        self.assertEqual(result["file_count"], 3)
        self.assertEqual(result["skipped_duplicates"], 1)
        self.assertEqual(result["categories"], {"datasets": 5, "models": 3, "other": 2})

    def test_cache_refresh_cancellation_and_cache_bound(self):
        target = self.file("project/a", b"abc").parent
        cache = DirectorySizeCache(max_entries=1)
        first = cache.measure(target)
        self.file("project/b", b"de")
        with patch("os.scandir", side_effect=AssertionError("cached traversal")):
            self.assertEqual(cache.measure(target)["size_bytes"], first["size_bytes"])
        updated = cache.measure(target, force=True)
        self.assertEqual(updated["size_bytes"], 5)
        cancelled = threading.Event()
        cancelled.set()
        self.assertTrue(cache.measure(target, cancel=cancelled)["cancelled"])
        other = self.file("other/a").parent
        cache.measure(other)
        self.assertFalse(cache.measure(target)["cached"])

    def test_missing_and_partial_statistics_do_not_claim_zero_or_complete(self):
        cache = DirectorySizeCache()
        missing = cache.measure(self.root / "missing")
        self.assertIsNone(missing["size_bytes"])
        self.assertFalse(missing["complete"])
        self.file("project/a", b"abc")
        blocked = self.root / "project/blocked"
        blocked.mkdir()
        original = os.scandir
        def scandir(path):
            if Path(path) == blocked:
                raise PermissionError("fixture denied")
            return original(path)
        with patch("os.scandir", side_effect=scandir):
            result = cache.measure(blocked.parent)
        self.assertEqual(result["size_bytes"], 3)
        self.assertFalse(result["complete"])
        self.assertEqual(result["error_count"], 1)

    def test_root_and_child_reparse_points_are_not_followed(self):
        target = self.file("project/a").parent
        original = Path.lstat
        def root_link(path):
            if path == target:
                info = original(path)
                return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=0x400)
            return original(path)
        with patch.object(Path, "lstat", root_link), patch("os.scandir", side_effect=AssertionError("followed link")):
            result = DirectorySizeCache().measure(target)
        self.assertIsNone(result["size_bytes"])
        self.assertFalse(result["complete"])
        # A synthetic DirEntry reparse directory proves traversal is excluded
        # without needing developer-mode symlink privileges on Windows.
        item = SimpleNamespace(name="outside", stat=lambda **kw:
            SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400))
        class Entries:
            def __enter__(self): return iter([item])
            def __exit__(self, *args): return False
        with patch("os.scandir", return_value=Entries()) as scanner:
            result = DirectorySizeCache().measure(target)
        self.assertEqual(scanner.call_count, 1)
        self.assertEqual(result["skipped_links"], 1)

    def test_absent_builtin_and_separate_ffmpeg_inventory(self):
        absent = collect_tool_overview(self.paths)
        self.assertEqual(len(absent), 3)
        self.assertTrue(all(row["state"] == "not_installed" for row in absent))
        self.file("tool/ffmpeg/ffmpeg.exe")
        self.file("tool/ffmpeg/ffprobe.exe")
        self.json("tool/ffmpeg/component_manifest.json", {"component": "export_ffmpeg", "version": "fixture-1"})
        rows = collect_tool_overview(self.paths)
        ffmpeg = next(row for row in rows if row["tool_id"] == "vocalis.ffmpeg")
        asr = next(row for row in rows if row["tool_id"] == "vocalis.asr")
        self.assertEqual(ffmpeg["version"], "fixture-1")
        self.assertEqual(ffmpeg["state"], "resources_ready")
        self.assertFalse(ffmpeg["verified"])
        self.assertEqual(asr["roots"], [])
        self.assertEqual(asr["shared_with"], "vocalis.gsv")

    def test_registered_disabled_does_not_revive_builtin_and_retains_size_roots(self):
        self.model_fixture()
        state = {"enabled": False, "active": None, "registered": True,
            "installed_versions": {"old": {"path": "vocalis.gsv/old"}}, "reason": "disabled"}
        with patch.object(self.paths, "optional_gsv_state", return_value=state):
            tools = collect_tool_overview(self.paths)
            models = model_version_overview(self.paths)
        self.assertEqual(tools[0]["state"], "disabled")
        self.assertEqual(tools[0]["roots"], [str(self.paths.packages_root / "vocalis.gsv/old")])
        self.assertNotIn(str(self.paths.tool_dir / "gsv"), tools[0]["roots"])
        self.assertTrue(all(row["state"] == "disabled" and not row["inference_ready"] for row in models))
        # Registered metadata must narrow the app's broader adapter mapping.
        active = dict(state, enabled=True, active="old", trusted=True, version="fixture-package",
            bindings={"gsv_root": str(self.paths.packages_root / "vocalis.gsv/old/gsv")},
            versions=["v4"], capabilities=["inference"])
        with patch.object(self.paths, "optional_gsv_state", return_value=active):
            models = model_version_overview(self.paths)
            tools = collect_tool_overview(self.paths, in_use=["vocalis.gsv"])
        self.assertEqual(tools[0]["version"], "fixture-package")
        self.assertEqual(tools[0]["state"], "in_use")
        self.assertEqual([row["version"] for row in models if row["declared_inference"]], ["v4"])
        self.assertTrue(all(not row["declared_training"] for row in models))
        corrupt = {"registered": True, "enabled": False, "active": None, "reason": "unreadable registry"}
        with patch.object(self.paths, "optional_gsv_state", return_value=corrupt):
            tools = collect_tool_overview(self.paths)
            models = model_version_overview(self.paths)
        self.assertEqual(tools[0]["state"], "error")
        self.assertEqual(tools[1]["state"], "error")
        self.assertTrue(all(row["state"] == "error" for row in models))

    def test_capability_mapping_resource_checks_and_invalid_selection_fail_closed(self):
        gsv = self.model_fixture()
        with patch("voicepack_backend.storage.file_hash", side_effect=AssertionError("hashed resource")), \
             patch("voicepack_backend.runtime_profile.resolve_runtime", side_effect=AssertionError("runtime launched/gated")):
            rows = model_version_overview(self.paths)
        self.assertEqual(tuple(row["version"] for row in rows), SUPPORTED_VERSIONS)
        self.assertTrue(all(row["training_ready"] and row["inference_ready"] and not row["verified"] for row in rows))
        (gsv / "GPT_SoVITS/pretrained_models/v2Pro/s2Dv2ProPlus.pth").unlink()
        row = model_version_overview(self.paths)[0]
        self.assertFalse(row["training_ready"])
        self.assertTrue(row["inference_ready"])
        self.json(gsv / "runtime_selection.json", {"schema_version": 1, "profile_id": "unknown", "path": "runtimes/unknown"})
        rows = model_version_overview(self.paths)
        self.assertTrue(all(not row["training_ready"] and not row["inference_ready"] for row in rows))
        self.assertTrue(all(row["details"] for row in rows))


if __name__ == "__main__":
    unittest.main()
