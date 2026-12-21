"""CPU-only generated-cache safety: real small files, never runtime execution."""
import os
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import gsv_profile
from voicepack_backend.storage import file_hash, object_hash, read_json, write_json


class GeneratedCacheTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="cache owned 中文 空格 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def cache(self, module="module", kind="legacy", flags=0, magic=None,
              tag=None, source=True, timestamp_delta=0):
        expected_tag, expected_magic = gsv_profile.CACHE_FORMATS[kind]
        parent = self.root / "runtime/Lib/site-packages/package"
        parent.mkdir(parents=True, exist_ok=True)
        source_path = parent / (module + ".py")
        if source:
            source_path.write_bytes(b"# retained source, not executable in this test\n")
            os.utime(source_path, (1700000000, 1700000000))
        length = source_path.stat().st_size if source else 10
        header = (magic or expected_magic) + struct.pack("<III", flags, 1700000000 + timestamp_delta, length)
        target = parent / "__pycache__" / (module + "." + (tag or expected_tag) + ".pyc")
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(header + b"fixture cache body")
        return target, source_path

    def test_requires_explicit_private_ownership(self):
        cache, _source = self.cache()
        with self.assertRaisesRegex(ValueError, "暂存"):
            gsv_profile.prune_generated_caches(self.root)
        self.assertTrue(cache.is_file())

    def test_both_pinned_runtime_formats_are_pruned_with_full_receipts(self):
        for kind in ("legacy", "v5"):
            with self.subTest(kind=kind):
                cache, source = self.cache(module=kind, kind=kind)
                before = source.read_bytes()
                planned = gsv_profile.plan_generated_caches(self.root, kind)
                self.assertEqual([row["path"] for row in planned], [cache.relative_to(self.root).as_posix()])
                self.assertTrue(cache.is_file(), "planning is read-only")
                result = gsv_profile.prune_generated_caches(self.root, kind, owned_staging=True)
                self.assertEqual(result["files"], planned)
                self.assertEqual(result["state"], "completed")
                self.assertEqual(result["removed_bytes"], planned[0]["size"])
                self.assertEqual(source.read_bytes(), before)
                self.assertFalse(cache.exists())
                # This test's two target runtimes have separate journals in real installs.
                (self.root / gsv_profile.CACHE_INTENT_NAME).unlink()

    def test_hash_sourceless_unknown_and_stdlib_bytecode_are_preserved(self):
        kept = []
        for module, options in (("unchecked", {"flags": 1}), ("checked", {"flags": 3}),
                ("unknownflag", {"flags": 8}), ("unknownmagic", {"magic": b"abcd"}),
                ("wrongtag", {"tag": "cpython-312"}), ("sourceless", {"source": False})):
            cache, _source = self.cache(module=module, **options)
            kept.append(cache)
        standalone = self.root / "runtime/legacy.pyc"
        standalone.write_bytes(b"sourceless old layout")
        archive = self.root / "runtime/python39.zip"
        with zipfile.ZipFile(archive, "w") as output:
            output.writestr("importlib/util.pyc", b"\x61\x0d\x0d\x0a" + struct.pack("<I", 1) + b"12345678")
        before = {path: path.read_bytes() for path in kept + [standalone, archive]}
        self.assertEqual(gsv_profile.plan_generated_caches(self.root), [])
        gsv_profile.prune_generated_caches(self.root, owned_staging=True)
        self.assertEqual({path: path.read_bytes() for path in before}, before)

    def test_copied_source_timestamp_mismatch_is_regenerable_not_corruption(self):
        cache, source = self.cache(timestamp_delta=5)
        before = source.read_bytes()
        plan = gsv_profile.plan_generated_caches(self.root)
        self.assertFalse(plan[0]["timestamp_matches_source"])
        gsv_profile.prune_generated_caches(self.root, owned_staging=True)
        self.assertFalse(cache.exists())
        self.assertEqual(source.read_bytes(), before)

    def test_nested_bundle_is_not_processed_under_the_legacy_interpreter(self):
        cache, source = self.cache(kind="v5")
        nested = self.root / "bundles/official-v5-a3035089"
        nested.mkdir(parents=True)
        (self.root / "runtime").rename(nested / "runtime")
        nested_cache = nested / cache.relative_to(self.root)
        self.assertEqual(gsv_profile.plan_generated_caches(self.root), [])
        self.assertTrue(nested_cache.is_file())
        self.assertEqual(len(gsv_profile.plan_generated_caches(nested, "v5")), 1)

    def test_interrupted_deletion_resumes_without_recreating_cache(self):
        first, _source = self.cache(module="first")
        second, _source = self.cache(module="second")
        real_unlink = Path.unlink
        def interrupted(path, *args, **kwargs):
            if path == second:
                raise OSError("test-only cache interruption")
            return real_unlink(path, *args, **kwargs)
        with patch.object(Path, "unlink", interrupted):
            with self.assertRaisesRegex(OSError, "cache interruption"):
                gsv_profile.prune_generated_caches(self.root, owned_staging=True)
        self.assertFalse(first.exists())
        self.assertTrue(second.is_file())
        self.assertEqual(read_json(self.root / gsv_profile.CACHE_INTENT_NAME)["state"], "pruning")
        result = gsv_profile.prune_generated_caches(self.root, owned_staging=True)
        self.assertEqual(result["state"], "completed")
        self.assertFalse(second.exists())

    def test_changed_cache_during_resume_is_rejected_without_deleting_other_cache(self):
        first, _source = self.cache(module="first")
        second, _source = self.cache(module="second")
        real_unlink = Path.unlink
        def interrupted(path, *args, **kwargs):
            if path == first:
                raise OSError("test-only before first deletion")
            return real_unlink(path, *args, **kwargs)
        with patch.object(Path, "unlink", interrupted):
            with self.assertRaises(OSError):
                gsv_profile.prune_generated_caches(self.root, owned_staging=True)
        first.write_bytes(b"user replaced candidate")
        before = second.read_bytes()
        with self.assertRaisesRegex(ValueError, "变化"):
            gsv_profile.prune_generated_caches(self.root, owned_staging=True)
        self.assertEqual(first.read_bytes(), b"user replaced candidate")
        self.assertEqual(second.read_bytes(), before)

    def test_changed_source_during_resume_is_rejected(self):
        cache, source = self.cache()
        real_unlink = Path.unlink
        def interrupted(path, *args, **kwargs):
            if path == cache:
                raise OSError("test-only pending cache")
            return real_unlink(path, *args, **kwargs)
        with patch.object(Path, "unlink", interrupted):
            with self.assertRaises(OSError):
                gsv_profile.prune_generated_caches(self.root, owned_staging=True)
        source.write_bytes(b"new user source")
        with self.assertRaisesRegex(ValueError, "源码变化"):
            gsv_profile.prune_generated_caches(self.root, owned_staging=True)
        self.assertTrue(cache.is_file())

    def test_reparse_candidate_is_rejected_without_following_or_deletion(self):
        cache, source = self.cache()
        real_reject = gsv_profile.reject_reparse_path
        def rejected(path):
            if Path(path) == cache:
                raise ValueError("test-only 重解析点")
            return real_reject(path)
        with patch.object(gsv_profile, "reject_reparse_path", side_effect=rejected):
            with self.assertRaisesRegex(ValueError, "重解析点"):
                gsv_profile.plan_generated_caches(self.root)
        self.assertTrue(cache.is_file())
        self.assertTrue(source.is_file())

    def test_regenerated_caches_get_a_new_frozen_batch(self):
        cache, _source = self.cache()
        first = gsv_profile.prune_generated_caches(self.root, owned_staging=True)
        self.cache()
        second = gsv_profile.prune_generated_caches(self.root, owned_staging=True)
        self.assertFalse(cache.exists())
        self.assertEqual(second["previous_batches"][0]["files_fingerprint"], first["files_fingerprint"])

    def test_missing_cache_inventory_requires_exact_format_source_and_original_hash(self):
        cache, source = self.cache(kind="v5")
        relative = cache.relative_to(self.root).as_posix()
        original = {relative: {"size": cache.stat().st_size, "sha256": file_hash(cache)}}
        gsv_profile.prune_generated_caches(self.root, "v5", owned_staging=True)
        self.assertEqual(gsv_profile.verified_cache_removal_paths(self.root, "v5", original), {relative})
        journal_path = self.root / gsv_profile.CACHE_INTENT_NAME
        genuine = read_json(journal_path)
        for field, value in (("path", "user-assets/keep.bin"), ("source_sha256", "unknown"), ("source_sha256", None),
                             ("header_hex", (bytes.fromhex("cb0d0d0a") + struct.pack("<III", 1, 1, 1)).hex())):
            with self.subTest(field=field):
                tampered = dict(genuine, files=[dict(genuine["files"][0], **{field: value})])
                tampered["files_fingerprint"] = object_hash(tampered["files"])
                write_json(journal_path, tampered)
                with self.assertRaises(ValueError):
                    gsv_profile.verified_cache_removal_paths(self.root, "v5", original)
        write_json(journal_path, genuine)
        original[relative]["sha256"] = "different original cache"
        with self.assertRaisesRegex(ValueError, "原组件库存"):
            gsv_profile.verified_cache_removal_paths(self.root, "v5", original)

    def test_unknown_projection_asset_rejects_before_any_cache_or_source_change(self):
        from tests.test_gsv_core_profile import CoreProfileSafetyTests
        for relative in ("tools/uvr5/user-model.pth",
                         "runtime/Lib/site-packages/gradio/user-note.txt"):
            with self.subTest(relative=relative):
                fixture = CoreProfileSafetyTests("test_projection_requires_explicit_owned_stage")
                fixture.setUp()
                self.addCleanup(fixture.doCleanups)
                self.root = fixture.source
                cache, source = self.cache()
                unknown = fixture.source / relative
                unknown.parent.mkdir(parents=True, exist_ok=True)
                unknown.write_bytes(b"user material must survive")
                paths = (cache, source, unknown, fixture.source / "webui.py")
                before = {path: file_hash(path) for path in paths}
                with self.assertRaisesRegex(ValueError, "未知|改写"):
                    fixture.project()
                self.assertEqual({path: file_hash(path) for path in paths}, before)
                self.assertFalse((self.root / gsv_profile.CACHE_INTENT_NAME).exists())


if __name__ == "__main__":
    unittest.main()
