"""Two-model identity and mapped ZIP writer checks with small isolated data."""
import copy
import unittest
import zipfile
from pathlib import Path

from voicepack_backend import gsv_profile, tool_packages
from voicepack_backend.storage import file_hash, read_json, write_json
from tests import test_gsv_core_profile, test_tool_packages


class OfflineGsvPackageTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_tool_packages.ToolPackageTests("runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_mapped_compressed_component_registers_exactly_two_models(self):
        fixture = self.fixture
        inputs = fixture.root / "inputs"
        inputs.mkdir()
        paths, expected = {}, {}
        for index, (name, data) in enumerate(fixture.assets.items()):
            source = inputs / (str(index) + ".bin")
            source.write_bytes(data)
            paths[name] = source.relative_to(fixture.root).as_posix()
            expected[name] = {"size": len(data), "sha256": file_hash(source)}
        manifest = copy.deepcopy(fixture.manifest)
        del manifest["files"]
        manifest["host_binding"]["versions"] = ["v2ProPlus", "v4"]
        manifest["host_binding"]["asr_engines"] = ["faster_whisper"]
        archive = fixture.root / "projected.zip"
        report = tool_packages.build_development_package(fixture.root, archive,
            manifest=manifest, files=list(paths), source_paths=paths, expected_files=expected,
            compression=zipfile.ZIP_DEFLATED, compresslevel=1)
        trust = copy.deepcopy(fixture.index)
        trust["packages"][0].update(archive_sha256=report["archive_sha256"],
                                     manifest_sha256=report["manifest_sha256"])
        fixture.install(archive, trust)
        state = fixture.status(trust, verify_files=False)
        self.assertEqual(state["versions"], ["v2ProPlus", "v4"])
        self.assertEqual(state["asr_engines"], ["faster_whisper"])
        self.assertTrue(state["enabled"])
        with zipfile.ZipFile(archive) as handle:
            for name, data in fixture.assets.items():
                self.assertEqual(handle.read(name), data)

    def test_mapped_input_changed_from_audited_bytes_is_rejected(self):
        fixture = self.fixture
        source = fixture.root / "changed.bin"
        source.write_bytes(b"altered")
        manifest = copy.deepcopy(fixture.manifest)
        del manifest["files"]
        with self.assertRaisesRegex(ValueError, "已审计基线"):
            tool_packages.build_development_package(fixture.root, fixture.root / "bad.zip",
                manifest=manifest, files=["payload.bin"], source_paths={"payload.bin": "changed.bin"},
                expected_files={"payload.bin": {"size": 7, "sha256": "0" * 64}})
        self.assertFalse((fixture.root / "bad.zip").exists())

    def test_two_model_profile_uses_unchanged_audited_sources(self):
        core = test_gsv_core_profile.CoreProfileSafetyTests("runTest")
        core.setUp()
        self.addCleanup(core.doCleanups)
        receipt = core.project()
        root = core.source
        baseline = read_json(core.child_path)
        baseline.update(profile_id=gsv_profile.OFFLINE_PROFILE_ID,
                        retained_versions=["v2ProPlus", "v4"],
                        upstream_baseline="source_baseline_legacy_original.json")
        path = core.baselines / gsv_profile.OFFLINE_BASELINE
        write_json(path, baseline)
        receipt.update(profile_id=gsv_profile.OFFLINE_PROFILE_ID,
                       retained_versions=["v2ProPlus", "v4"],
                       upstream_baseline="source_baseline_legacy_original.json",
                       baseline_sha256=file_hash(path))
        write_json(root / "gsv_profile.json", receipt)
        document, _, _ = gsv_profile.verify_profile(root, baseline_dir=core.baselines)
        self.assertEqual(document["retained_versions"], ["v2ProPlus", "v4"])
        receipt["retained_versions"].append("v5dev")
        write_json(root / "gsv_profile.json", receipt)
        with self.assertRaisesRegex(ValueError, "身份"):
            gsv_profile.profile_baseline_path(root, baseline_dir=core.baselines)


if __name__ == "__main__":
    unittest.main()
