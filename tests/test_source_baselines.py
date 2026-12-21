"""Small immutable-identity and overlay regression tests; no model/runtime work."""
import ast
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import source_baselines as registry
from voicepack_backend.bundles import resolve_bundle, snapshot_identity, V5_COMMIT
from voicepack_backend.deployment import _baseline, DeploymentError
from voicepack_backend.overlay import patched_source
from voicepack_backend.storage import file_hash, object_hash, read_json, write_json
from voicepack_backend.tool_paths import ToolPaths, managed_relative
from voicepack_backend.relocation import ComponentProof


class SourceBaselineTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="baseline 中文 空格 ")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.baselines = self.root / "audited"
        self.baselines.mkdir()
        self.source = self.root / "tool/gsv"
        self.source.mkdir(parents=True)
        self.records = []
        for number, name in enumerate(registry.LEGACY_BASELINE_NAMES):
            payload = ("source identity %d" % number).encode()
            import hashlib
            document = {"schema_version": 1, "bundle": "fixture-identity-%d" % number,
                "files": {"audited/file_%03d.py" % index: hashlib.sha256(payload).hexdigest()
                          for index in range(187)}}
            write_json(self.baselines / name, document)
            self.records.append((document, payload))

    def install(self, number, manifest=False):
        document, payload = self.records[number]
        for relative in document["files"]:
            path = self.source / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
        if manifest:
            write_json(self.source.parent / "component_manifest.json", {
                "component": "gsv", "source_fingerprint": object_hash(document["files"])})
        return document

    def test_unmanifested_each_full_tree_selects_own_identity(self):
        for number in range(2):
            self.install(number)
            path = registry.select_baseline_path(self.source, self.baselines)
            self.assertEqual(path.name, registry.LEGACY_BASELINE_NAMES[number])

    def test_manifest_identity_cannot_fall_back_to_other_tree(self):
        self.install(1, manifest=True)
        self.install(0)
        with self.assertRaisesRegex(ValueError, "校验失败"):
            registry.select_baseline_path(self.source, self.baselines)

    def test_unknown_fingerprint_is_rejected_even_for_valid_tree(self):
        self.install(1)
        write_json(self.source.parent / "component_manifest.json", {
            "component": "gsv", "source_fingerprint": "f" * 64})
        with self.assertRaisesRegex(ValueError, "未知GSV源码指纹"):
            registry.select_baseline_path(self.source, self.baselines)

    def test_partial_or_mixed_tree_is_not_union_of_baselines(self):
        self.install(1)
        (self.source / "audited/file_186.py").write_bytes(self.records[0][1])
        with self.assertRaisesRegex(ValueError, "未唯一匹配"):
            registry.select_baseline_path(self.source, self.baselines)

    def test_last_audited_file_must_be_verified(self):
        self.install(0, manifest=True)
        (self.source / "audited/file_186.py").write_text("changed", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "file_186"):
            registry.select_baseline_path(self.source, self.baselines)

    def test_explicit_small_baseline_is_still_supported(self):
        path = self.source / "tiny.py"
        path.write_text("tiny = True", encoding="utf8")
        baseline = self.root / "injected.json"
        write_json(baseline, {"files": {"tiny.py": file_hash(path)}})
        document, fingerprint, sha = _baseline(self.source, baseline)
        self.assertEqual(fingerprint, object_hash(document["files"]))
        path.write_text("tiny = False", encoding="utf8")
        with self.assertRaises(DeploymentError):
            _baseline(self.source, baseline)

    def test_explicit_baseline_rejects_unsafe_path(self):
        path = self.root / "escape.py"
        path.write_bytes(b"data")
        baseline = self.root / "unsafe.json"
        write_json(baseline, {"files": {"../escape.py": file_hash(path)}})
        with self.assertRaisesRegex(DeploymentError, "相对路径"):
            _baseline(self.source, baseline)

    def test_original_resource_fingerprint_is_frozen(self):
        records = registry.legacy_baselines()
        self.assertEqual({value[2] for value in records}, {
            registry.LEGACY_ORIGINAL_FINGERPRINT, registry.LEGACY_ARCHIVE_FINGERPRINT})
        self.assertTrue(all(len(value[1]["files"]) == 187 for value in records))

    def test_bundle_snapshot_routes_original_manifest_not_new_default(self):
        document = registry.legacy_baselines()[1][1]
        write_json(self.source.parent / "component_manifest.json", {
            "component": "gsv", "source_fingerprint": object_hash(document["files"])})
        bundle = resolve_bundle("v4", self.source)
        self.assertEqual(bundle.baseline_path.name, registry.LEGACY_BASELINE_NAMES[1])
        self.assertEqual(snapshot_identity(bundle)["source_fingerprint"], registry.LEGACY_ORIGINAL_FINGERPRINT)

    def test_old_historical_alias_and_relocation_proof_survive(self):
        target = "Z:/OriginalApp/tool/gsv"
        source = "Z:/External/GSV"
        media = self.source / "data.pth"
        media.write_bytes(b"fixture only")
        write_json(self.source.parent / "component_manifest.json", {
            "schema_version": 1, "component": "gsv", "source_root": source,
            "target_root": target, "source_fingerprint": registry.LEGACY_ORIGINAL_FINGERPRINT,
            "files": {"data.pth": {"size": media.stat().st_size, "sha256": file_hash(media)}}})
        self.assertEqual(managed_relative(target + "/data.pth", ToolPaths(self.root)), "data.pth")
        proof = ComponentProof(self.source)
        self.assertEqual(Path(proof.map_path(source + "/data.pth", verify=True)), media)

    def test_v5_commit_identity_is_not_changed(self):
        bundle = resolve_bundle("v5turbo", self.source)
        self.assertEqual(snapshot_identity(bundle)["source_commit"], V5_COMMIT)
        self.assertEqual(bundle.baseline_path.name, "source_baseline_v5.json")

    def test_both_g2pw_profiles_are_exact_and_compile(self):
        relative = "GPT_SoVITS/text/g2pw/onnx_api.py"
        for fingerprint, assignment in ((registry.LEGACY_ORIGINAL_FINGERPRINT, "uncompress_path"),
                                         (registry.LEGACY_ARCHIVE_FINGERPRINT, "self.model_dir")):
            text = "class Converter:\n    def __init__(self, model_dir):\n        " + assignment + " = download_and_decompress(model_dir)\n"
            result = patched_source(relative, text, self.source, source_fingerprint=fingerprint)
            ast.parse(result)
            self.assertNotIn(" = download_and_decompress(", result)
            self.assertIn("FileNotFoundError", result)
        with self.assertRaisesRegex(ValueError, "适配位置"):
            patched_source(relative, text, self.source,
                source_fingerprint=registry.LEGACY_ORIGINAL_FINGERPRINT)
        with self.assertRaisesRegex(ValueError, "未知G2PW源码身份"):
            patched_source(relative, text, self.source, source_fingerprint="unknown")


if __name__ == "__main__":
    unittest.main()
