"""Independent core-profile safety fixtures; no network, GPU or production assets."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from voicepack_backend import gsv_profile, source_baselines
from voicepack_backend.storage import file_hash, object_hash, read_json, write_json


class CoreProfileSafetyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="core profile 中文 空格 ")
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.source = self.temp / "owned-stage" / "tool" / "gsv"
        self.source.mkdir(parents=True)
        self.baselines = self.temp / "trusted-baselines"
        self.baselines.mkdir()
        names = ["webui.py"] + ["core/module_%03d.py" % i for i in range(186)]
        files = {}
        for name in names:
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# complete parent fixture " + name, encoding="utf-8")
            files[name] = file_hash(path)
        self.parent_name = "source_baseline.json"
        self.parent = {"schema_version": 1, "bundle": "test-parent", "files": files}
        write_json(self.baselines / self.parent_name, self.parent)
        kept = {name: sha for name, sha in files.items() if not gsv_profile.removed_source(name)}
        self.child = dict(self.parent, profile_id=gsv_profile.PROFILE_ID,
                          upstream_baseline=self.parent_name,
                          upstream_fingerprint=object_hash(files), files=kept,
                          removed_source_files=sorted(set(files) - set(kept)))
        self.child_path = self.baselines / gsv_profile.BASELINES[self.parent_name]
        write_json(self.child_path, self.child)
        removed = self.source / "webui.py"
        self.policy = {"schema_version": 1, "profile_id": gsv_profile.PROFILE_ID,
                       "files": {"legacy": {"webui.py": {
                           "size": removed.stat().st_size, "sha256": file_hash(removed),
                           "reason": "known removed test source"}}, "v5": {}}}
        self.policy_path = self.baselines / "gsv_core_removed_assets.json"
        write_json(self.policy_path, self.policy)

    def project(self):
        return gsv_profile.project_tree(self.source, owned_staging=True,
                                        baseline_dir=self.baselines)

    def verify(self):
        return gsv_profile.verify_profile(self.source, baseline_dir=self.baselines)

    def manifest(self, **changes):
        receipt = read_json(self.source / gsv_profile.RECEIPT_NAME)
        document = {"component": "gsv", "component_profile": gsv_profile.PROFILE_ID,
                    "source_fingerprint": receipt["source_fingerprint"],
                    "upstream_source_fingerprint": receipt["upstream_fingerprint"]}
        document.update(changes)
        write_json(self.source.parent / "component_manifest.json", document)

    def test_projection_requires_explicit_owned_stage(self):
        with self.assertRaisesRegex(ValueError, "暂存"):
            gsv_profile.project_tree(self.source, baseline_dir=self.baselines)
        self.assertTrue((self.source / "webui.py").is_file())

    def test_projected_identity_is_distinct_and_retained_bytes_unchanged(self):
        before = (self.source / "core/module_000.py").read_bytes()
        result = self.project()
        self.assertNotEqual(result["source_fingerprint"], result["upstream_fingerprint"])
        self.assertEqual(result["upstream_fingerprint"], object_hash(self.parent["files"]))
        self.assertEqual((self.source / "core/module_000.py").read_bytes(), before)
        self.verify()

    def test_modified_retained_file_is_rejected(self):
        self.project()
        (self.source / "core/module_000.py").write_bytes(b"unknown modified retained source")
        with self.assertRaisesRegex(ValueError, "校验"):
            self.verify()

    def test_unknown_removed_tool_user_asset_blocks_before_deletion(self):
        custom = self.source / "tools/uvr5/user-own-model.pth"
        custom.parent.mkdir(parents=True)
        custom.write_bytes(b"user-owned model, preserve")
        with self.assertRaisesRegex(ValueError, "未知|改写"):
            self.project()
        self.assertEqual(custom.read_bytes(), b"user-owned model, preserve")
        self.assertTrue((self.source / "webui.py").is_file())

    def test_known_retired_model_with_unknown_bytes_blocks_before_deletion(self):
        relative = "GPT_SoVITS/pretrained_models/s2G488k.pth"
        path = self.source / relative
        path.parent.mkdir(parents=True)
        path.write_bytes(b"private model occupying a retired filename")
        self.policy["files"]["legacy"][relative] = {
            "size": 99, "sha256": "a" * 64, "reason": "fixed retired test model"}
        write_json(self.policy_path, self.policy)
        with self.assertRaisesRegex(ValueError, "未知|改写"):
            self.project()
        self.assertTrue((self.source / "webui.py").is_file())
        self.assertEqual(path.read_bytes(), b"private model occupying a retired filename")

    def test_removed_resource_reintroduced_with_any_bytes_is_rejected(self):
        self.project()
        path = self.source / "tools/uvr5/foreign-resource.txt"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"unexpected repair")
        with self.assertRaisesRegex(ValueError, "混入"):
            self.verify()

    def test_third_party_license_is_preserved_even_under_removed_prefix(self):
        license_path = self.source / "tools/uvr5/LICENSE"
        license_path.parent.mkdir(parents=True)
        license_path.write_bytes(b"third-party source license fixture")
        self.project()
        self.assertEqual(license_path.read_bytes(), b"third-party source license fixture")
        self.verify()

    def test_user_unknown_file_outside_removed_components_is_preserved(self):
        path = self.source / "user_exports/personal_model.pth"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"keep unknown user asset")
        self.project()
        self.assertEqual(path.read_bytes(), b"keep unknown user asset")

    def test_complete_alternate_parent_does_not_use_other_parents_removal_source_hash(self):
        # Source parent is independently verified. The local-original removal
        # policy must not reject an archive's different, also approved webui.
        self.policy["files"]["legacy"]["webui.py"]["sha256"] = "b" * 64
        self.policy["files"]["legacy"]["webui.py"]["size"] = 10000
        write_json(self.policy_path, self.policy)
        self.project()
        self.verify()

    def test_core_marker_cannot_override_conflicting_parent_component_manifest(self):
        self.project()
        self.manifest(source_fingerprint="c" * 64)
        with self.assertRaisesRegex(ValueError, "清单|身份|指纹|不匹配"):
            source_baselines.select_baseline_path(self.source, baseline_dir=self.baselines)

    def test_core_marker_cannot_override_manifest_with_wrong_component(self):
        self.project()
        self.manifest(component="unknown-third-party-component")
        with self.assertRaisesRegex(ValueError, "清单|身份|组件|不匹配"):
            self.verify()

    def test_matching_parent_component_manifest_is_accepted(self):
        self.project()
        self.manifest()
        self.verify()

    def test_receipt_cannot_claim_another_upstream_fingerprint(self):
        self.project()
        receipt = read_json(self.source / gsv_profile.RECEIPT_NAME)
        receipt["upstream_fingerprint"] = "d" * 64
        write_json(self.source / gsv_profile.RECEIPT_NAME, receipt)
        with self.assertRaisesRegex(ValueError, "不匹配"):
            self.verify()

    def test_parent_child_compatibility_is_only_the_exact_audited_relation(self):
        directory = Path(gsv_profile.__file__).parent
        pairs = []
        for name in gsv_profile.BASELINES.values():
            document = read_json(directory / name)
            child, parent = object_hash(document["files"]), document["upstream_fingerprint"]
            pairs.append((child, parent))
            self.assertTrue(gsv_profile.source_identities_compatible(child, parent))
            self.assertTrue(gsv_profile.source_identities_compatible(parent, child))
            self.assertFalse(gsv_profile.source_identities_compatible(child, "f" * 64))
        self.assertFalse(gsv_profile.source_identities_compatible(pairs[0][0], pairs[1][1]))
        self.assertFalse(gsv_profile.source_identities_compatible(pairs[1][0], pairs[2][1]))

    def test_resolution_does_not_erase_a_root_symlink_before_ownership_check(self):
        # Deterministic link-identity fixture, no OS privilege needed. The input
        # path reports a link, while the resolved directory itself does not.
        alias = self.source.parent / "stage-link"
        alias.mkdir()
        real_resolve = Path.resolve
        real_is_symlink = Path.is_symlink
        def resolve(path, *args, **kwargs):
            if path == alias:
                return self.source
            return real_resolve(path, *args, **kwargs)
        def is_symlink(path):
            return path == alias or real_is_symlink(path)
        with patch.object(Path, "resolve", resolve), patch.object(Path, "is_symlink", is_symlink):
            with self.assertRaisesRegex(ValueError, "链接|暂存|无效"):
                gsv_profile.project_tree(alias, owned_staging=True, baseline_dir=self.baselines)
        self.assertTrue((self.source / "webui.py").is_file())

    def test_v5_marker_cannot_override_conflicting_bundle_manifest(self):
        from voicepack_backend.bundles import V5_BUNDLE, V5_COMMIT
        original_name = "source_baseline_v5.json"
        parent = dict(self.parent, bundle=V5_BUNDLE, commit=V5_COMMIT)
        write_json(self.baselines / original_name, parent)
        child = dict(self.child, bundle=V5_BUNDLE, commit=V5_COMMIT,
                     upstream_baseline=original_name)
        write_json(self.baselines / gsv_profile.BASELINES[original_name], child)
        write_json(self.source / "component_manifest.json", {
            "bundle_id": V5_BUNDLE, "commit": V5_COMMIT,
            "source_fingerprint": object_hash(parent["files"])})
        self.policy["files"]["v5"] = dict(self.policy["files"]["legacy"])
        write_json(self.policy_path, self.policy)
        gsv_profile.project_tree(self.source, "v5", owned_staging=True,
                                 baseline_dir=self.baselines)
        component = read_json(self.source / "component_manifest.json")
        component["source_fingerprint"] = "e" * 64
        write_json(self.source / "component_manifest.json", component)
        with self.assertRaisesRegex(ValueError, "清单|身份|指纹|不匹配"):
            gsv_profile.verify_profile(self.source, "v5", self.baselines)

    def test_runtime_directory_link_is_rejected_before_projection_deletes(self):
        linked = self.source / gsv_profile.RUNTIME_UI_DIRS[0]
        linked.mkdir(parents=True)
        original = Path.is_symlink
        with patch.object(Path, "is_symlink", lambda p: p == linked or original(p)):
            with self.assertRaisesRegex(ValueError, "链接|重解析"):
                self.project()
        self.assertTrue((self.source / "webui.py").is_file())

    def test_empty_runtime_link_is_rejected_before_directory_cleanup(self):
        linked = self.source / gsv_profile.RUNTIME_UI_DIRS[0]
        linked.mkdir(parents=True)
        original = Path.is_symlink
        with patch.object(Path, "is_symlink", lambda p: p == linked or original(p)):
            with self.assertRaisesRegex(ValueError, "链接|重解析"):
                gsv_profile._empty_ui_directories(self.source)
        self.assertTrue(linked.is_dir())

    def test_installed_profile_rejects_empty_runtime_link(self):
        self.project()
        linked = self.source / gsv_profile.RUNTIME_UI_DIRS[0]
        linked.mkdir(parents=True)
        original = Path.is_symlink
        with patch.object(Path, "is_symlink", lambda p: p == linked or original(p)):
            with self.assertRaisesRegex(ValueError, "链接|重解析"):
                self.verify()

    def test_dangling_runtime_junction_is_rejected_even_when_exists_and_symlink_are_false(self):
        linked = self.source / gsv_profile.RUNTIME_UI_DIRS[0]
        real_lstat = Path.lstat
        real_exists = Path.exists
        real_symlink = Path.is_symlink
        def lstat(path, *args, **kwargs):
            return SimpleNamespace(st_file_attributes=0x400) if path == linked else real_lstat(path, *args, **kwargs)
        with patch.object(Path, "lstat", lstat), \
                patch.object(Path, "exists", lambda path: False if path == linked else real_exists(path)), \
                patch.object(Path, "is_symlink", lambda path: False if path == linked else real_symlink(path)):
            with self.assertRaisesRegex(ValueError, "重解析"):
                gsv_profile.reject_reparse_path(linked)
            with self.assertRaisesRegex(ValueError, "重解析"):
                gsv_profile._empty_ui_directories(self.source)
        self.assertTrue((self.source / "webui.py").is_file())

    def test_unreadable_lstat_is_not_silently_treated_as_missing(self):
        real_lstat = Path.lstat
        def lstat(path, *args, **kwargs):
            if path == self.source:
                raise PermissionError("test-only inaccessible path")
            return real_lstat(path, *args, **kwargs)
        with patch.object(Path, "lstat", lstat):
            with self.assertRaises(PermissionError):
                gsv_profile.reject_reparse_path(self.source)
        self.assertTrue((self.source / "webui.py").is_file())


if __name__ == "__main__":
    unittest.main()
