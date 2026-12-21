"""Small filesystem checks for the explicit compact descriptor and model roots."""
import copy
import json
import hashlib
import tempfile
import unittest
from pathlib import Path

from voicepack_backend.project_access import (ProjectBusyError, migration_barrier,
    project_root_for, project_write_scope)
from voicepack_backend.project_paths import (COMPACT_PROFILE, ProjectPathError, ProjectPaths,
    compact_storage, project_descriptor_path, project_root_from_descriptor, project_record,
    speaker_path, speaker_resource_name, processing_path)
from voicepack_backend.project_relocation import _ProjectPathContext, resolve_project_path
from voicepack_backend.storage import write_json, object_hash
from voicepack_ui.project_store import ProjectDraft, ProjectStore


class CompactIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.parent = Path(self.temp.name)
        self.root = self.parent / "项目 中文 空格"
        self.root.mkdir()
        self.descriptor = {"schema_version": 2, "layout_version": 2,
            "storage_profile": COMPACT_PROFILE, "project_id": "project-1",
            "category": "air", "name": "项目", "language": "zh",
            "speakers": [{"id": "speaker-1", "name": "银狼", "resource_dir": "银狼"}]}
        self.write_descriptor()

    def write_descriptor(self):
        path = self.root / "info/project.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(self.descriptor, ensure_ascii=False), encoding="utf8")

    def test_single_entry_paths_and_identity(self):
        self.assertEqual(project_descriptor_path(self.root), self.root / "info/project.json")
        self.assertEqual(project_root_from_descriptor(self.root / "info/project.json"), self.root)
        self.assertEqual(project_root_for(self.root / "info/project.json"), self.root)
        self.assertEqual(project_root_for(self.root / "项目内部/编辑记录/track.json"), self.root)
        self.assertTrue(compact_storage(self.root))
        self.assertEqual(speaker_path(self.root, "speaker-1", "models"), self.root / "模型/银狼/项目模型")
        self.assertEqual(speaker_path(self.root, "speaker-1", "tasks"), self.root / "项目内部/任务与处理记录/speaker-1/tasks")
        self.assertEqual(project_record(self.root, "audio_tracks.json"), self.root / "项目内部/编辑记录/audio_tracks.json")

    def test_compact_lease_and_barrier_apply_to_info_records(self):
        with project_write_scope(self.root):
            write_json(project_record(self.root, "audio_tracks.json"), {"records": {}})
        with migration_barrier(self.root, "compact-test"):
            with self.assertRaises(ProjectBusyError):
                write_json(self.root / "info/other.json", {})
        self.assertFalse((self.root / "info/other.json").exists())

    def test_double_entry_and_bad_profile_rejected(self):
        (self.root / "project.json").write_text("{}", encoding="utf8")
        with self.assertRaisesRegex(ProjectPathError, "同时存在"):
            project_descriptor_path(self.root)
        (self.root / "project.json").unlink()
        self.descriptor["storage_profile"] = "unknown"
        self.write_descriptor()
        with self.assertRaisesRegex(ProjectPathError, "不支持"):
            ProjectPaths(self.root)

    def test_legacy_root_still_resolves_without_write(self):
        (self.root / "info/project.json").unlink()
        self.descriptor.pop("storage_profile")
        self.descriptor["speakers"][0].pop("resource_dir")
        raw = json.dumps(self.descriptor).encode()
        (self.root / "project.json").write_bytes(raw)
        self.assertFalse(compact_storage(self.root))
        self.assertEqual(speaker_path(self.root, "speaker-1", "models"), self.root / "模型/speaker-1/项目模型")
        self.assertEqual((self.root / "project.json").read_bytes(), raw)

    def test_legacy_project_named_info_is_not_misidentified_by_folder_name(self):
        legacy = self.parent / "info"
        legacy.mkdir()
        descriptor = dict(self.descriptor)
        descriptor.pop("storage_profile")
        (legacy / "project.json").write_text(json.dumps(descriptor), encoding="utf8")
        self.assertEqual(project_root_from_descriptor(legacy / "project.json"), legacy)
        self.assertEqual(project_root_for(legacy / "project.json"), legacy)

    def test_resource_names_are_safe_and_do_not_change_ids(self):
        self.assertEqual(speaker_resource_name(""), "说话人1")
        self.assertEqual(speaker_resource_name("CON"), "_CON")
        self.assertEqual(speaker_resource_name("银狼. "), "银狼")
        self.assertEqual(speaker_resource_name("a/b:*"), "a_b__")
        self.assertEqual(speaker_resource_name("Wolf", ["wolf"]), "Wolf_2")
        other = copy.deepcopy(self.descriptor)
        other["speakers"].append({"id": "speaker-2", "name": "另一人", "resource_dir": "银狼"})
        with self.assertRaisesRegex(ProjectPathError, "重复"):
            ProjectPaths(self.root, other)
        other["speakers"][1]["resource_dir"] = "../越界"
        with self.assertRaises(ProjectPathError):
            ProjectPaths(self.root, other)

    def test_relocation_context_uses_info_and_rejects_entry_changes(self):
        context = _ProjectPathContext(self.root)
        context.verify_unchanged()
        (self.root / "project.json").write_text("{}", encoding="utf8")
        with self.assertRaises(ValueError):
            context.verify_unchanged()

    def test_inplace_alias_current_target_and_new_asset_are_distinct(self):
        target = self.root / "模型/银狼/参考音频/card.wav"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"reference bytes")
        sha = hashlib.sha256(target.read_bytes()).hexdigest()
        proof = {"schema_version": 1, "kind": "compact-v1", "in_place": True,
            "project_id": "project-1", "source_root": str(self.root), "destination_root": str(self.root),
            "files": {"模型/speaker-1/card.wav": {"destination": "模型/银狼/参考音频/card.wav", "sha256": sha}},
            "directories": {".": ".", "模型/speaker-1": "模型/银狼"}}
        raw = json.dumps(proof).encode()
        (self.root / "proof.json").write_bytes(raw)
        self.descriptor.update(relocation_proof="proof.json", relocation_proof_sha256=hashlib.sha256(raw).hexdigest())
        self.write_descriptor()
        self.assertEqual(resolve_project_path(self.root, self.root / "模型/speaker-1/card.wav", expected_sha256=sha), target)
        self.assertEqual(resolve_project_path(self.root, target, expected_sha256=sha), target)
        new = self.root / "语音/新资产.wav"
        new.parent.mkdir()
        new.write_bytes(b"new audio")
        self.assertEqual(resolve_project_path(self.root, new), new)
        unknown = self.root / "模型/speaker-1/unregistered.wav"
        unknown.parent.mkdir(parents=True)
        unknown.write_bytes(b"unregistered old alias")
        with self.assertRaisesRegex(ValueError, "没有已验证"):
            resolve_project_path(self.root, unknown)
        with self.assertRaisesRegex(ValueError, "没有已验证"):
            resolve_project_path(self.root, self.root / "missing.wav")

    def inplace_proof(self):
        proof = {"schema_version": 1, "kind": "compact-v1", "in_place": True,
            "project_id": "project-1", "source_root": str(self.root), "destination_root": str(self.root),
            "files": {}, "directories": {".": "."}}
        raw = json.dumps(proof).encode()
        (self.root / "proof.json").write_bytes(raw)
        self.descriptor.update(relocation_proof="proof.json", relocation_proof_sha256=hashlib.sha256(raw).hexdigest())
        self.write_descriptor()

    def test_missing_new_generation_address_requires_owned_frozen_request(self):
        self.inplace_proof()
        raw = processing_path(self.root, "cache") / "raw/speaker-1__new-task__item_0001.wav"
        with self.assertRaises(ValueError):
            resolve_project_path(self.root, raw)
        request = {"project_id": "project-1", "speaker_id": "speaker-1", "task_id": "new-task",
            "kind": "inference", "project_path": str(self.root), "gsv_version": "v5turbo",
            "parameters": {"text": "metadata fixture"}}
        request_path = speaker_path(self.root, "speaker-1", "tasks") / "new-task/request.json"
        write_json(request_path, request)
        self.assertFalse(raw.exists())
        self.assertEqual(resolve_project_path(self.root, raw), raw)
        # Address recognition is not content validation or synthetic success.
        with self.assertRaisesRegex(ValueError, "缺失"):
            resolve_project_path(self.root, raw, expected_sha256="a" * 64)
        for name in ("speaker-1__new-task__item_0002.wav", "other__new-task__item_0001.wav", "speaker-1__absent__item_0001.wav"):
            with self.assertRaises(ValueError):
                resolve_project_path(self.root, raw.with_name(name))
        request["project_id"] = "another-project"
        write_json(request_path, request)
        with self.assertRaises(ValueError):
            resolve_project_path(self.root, raw)

    def test_missing_new_land_import_address_requires_registry_and_adoption(self):
        self.descriptor["category"] = "land"
        self.inplace_proof()
        raw = processing_path(self.root, "cache") / "raw/speaker-1__source-one__source.wav"
        registered = {"project_id": "project-1", "speaker_id": "speaker-1", "task_id": "source-one",
            "source_id": "source-one", "source_kind": "external", "source_storage": "flat-land-source-cache-v1",
            "sha256": "a" * 64, "audio_path": raw.relative_to(self.root).as_posix()}
        write_json(project_record(self.root, "land_voicepack.json"), {"project_id": "project-1", "sources": {"source-one": registered}})
        with self.assertRaises(ValueError):
            resolve_project_path(self.root, raw)
        asset = self.root / "语音/音频资产" / (("b" * 64) + ".wav")
        base = {"project_id": "project-1", "speaker_id": "speaker-1", "task_id": "source-one",
            "audio_storage": "content-addressed-audio-v1", "base_sha256": "b" * 64,
            "base_audio_path": asset.relative_to(self.root).as_posix(), "source_adoption": {
                "schema_version": 1, "raw_storage": "flat-land-source-cache-v1", "source_id": "source-one",
                "registered_source_identity": object_hash(registered), "source_path": str(raw),
                "source_sha256": "a" * 64, "adopted_asset_sha256": "b" * 64, "adopted_asset_path": str(asset)}}
        write_json(project_record(self.root, "audio_tracks.json"), {"bases": {"base-one": base}})
        self.assertEqual(resolve_project_path(self.root, raw), raw)
        base["source_adoption"]["registered_source_identity"] = "changed"
        write_json(project_record(self.root, "audio_tracks.json"), {"bases": {"base-one": base}})
        with self.assertRaises(ValueError):
            resolve_project_path(self.root, raw)

    def test_new_project_uses_compact_and_legacy_creation_remains_available(self):
        store = ProjectStore(self.parent / "recents.json")
        draft = ProjectDraft(category="air", name="新空战", parent_dir=self.parent,
                             language="zh", speakers=["银狼"], lyrics_mode="later")
        root = store.create_project(draft)
        config = store.load_project(root)
        self.assertTrue((root / "info/project.json").is_file())
        self.assertFalse((root / "project.json").exists())
        self.assertEqual(config["speakers"][0]["resource_dir"], "银狼")
        self.assertTrue((root / "模型/银狼/项目模型").is_dir())
        draft.name = "旧结构"
        old = store.create_project(draft, storage_profile=None)
        self.assertTrue((old / "project.json").is_file())
        self.assertNotIn("storage_profile", store.load_project(old))


if __name__ == "__main__":
    unittest.main()
