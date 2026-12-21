"""Portable tool references use copied-byte proofs, never filename guesses."""

import copy
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from voicepack_backend import portable_runtime
from voicepack_backend.relocation import (
    ComponentProof, expected_source_fingerprint, model_identities_match,
    normalize_request, relocate_parameters, validate_request_relocation,
)
from voicepack_backend.storage import file_hash, read_json, write_json
from voicepack_backend.worker import Worker
from voicepack_backend.tool_paths import ToolPaths, override_tool_paths
from voicepack_ui.gsv_task_contract import TaskKind, TaskRequest
from voicepack_ui.gsv_task_manager import TaskManager


class RelocationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="voicewt_relocation_")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.original = self.root / "外部 GSV with spaces"
        self.paths = ToolPaths(self.root / "application A")
        self.current = self.paths.gsv_root
        self.files = {}
        for name in ("GPT_SoVITS/pretrained_models/base.pth", "bert/config.json", "bert/tokenizer.json",
                     "runtime/python.exe", "runtime/Lib/site-packages/torch/lib/test.dll",
                     "runtime/Lib/site-packages/ctranslate2/test.dll"):
            source, target = self.original / name, self.current / name
            source.parent.mkdir(parents=True, exist_ok=True)
            target.parent.mkdir(parents=True, exist_ok=True)
            source.write_bytes(("fixture: " + name).encode())
            shutil.copy2(source, target)
            self.files[name] = {"size": target.stat().st_size, "sha256": file_hash(target), "source_relative": name}
        self.manifest = {"schema_version": 1, "component": "gsv", "source_root": str(self.original),
                         "target_root": str(self.current), "source_fingerprint": expected_source_fingerprint(),
                         "files": self.files}
        self.save_manifest()
        self.relative = "GPT_SoVITS/pretrained_models/base.pth"
        self.old_model, self.new_model = self.original / self.relative, self.current / self.relative
        self.request = {"protocol_version": 1, "project_id": "project", "project_path": str(self.root / "project"),
                        "speaker_id": "speaker", "task_id": "task", "gsv_version": "v4", "kind": "dataset_all",
                        "inputs": {"gsv_root": str(self.original), "audio_dir": "untouched user audio"},
                        "parameters": {"pretrained_g": str(self.old_model), "bert_path": str(self.original / "bert"),
                                       "experiment_name": "中文名称"}}

    def save_manifest(self):
        write_json(self.paths.tool_dir / "component_manifest.json", self.manifest)

    def identities(self, path, sha=False):
        value = {"path": str(path), "size": path.stat().st_size, "mtime_ns": path.stat().st_mtime_ns}
        if sha:
            value["sha256"] = file_hash(path)
        return {"pretrained_g": [value]}

    def test_normalize_maps_only_confirmed_managed_references_without_mutation(self):
        original = copy.deepcopy(self.request)
        outside = self.root / "用户自选底模.pth"
        self.request["parameters"]["pretrained_d"] = str(outside)
        result = normalize_request(self.request, self.current)
        self.assertEqual(result["inputs"]["gsv_root"], str(self.current))
        self.assertEqual(result["parameters"]["pretrained_g"], str(self.new_model))
        self.assertEqual(result["parameters"]["bert_path"], str(self.current / "bert"))
        self.assertEqual(result["parameters"]["pretrained_d"], str(outside))
        self.assertEqual(self.request["inputs"], original["inputs"])
        self.assertEqual(self.request["parameters"]["pretrained_g"], original["parameters"]["pretrained_g"])
        self.assertFalse(result["relocation"]["historical_records_modified"])
        self.assertEqual(result["relocation"]["manifest_sha256"], file_hash(self.paths.tool_dir / "component_manifest.json"))

    def test_current_builtin_and_relative_defaults_skip_inventory_parsing(self):
        parameters = {"model_path": str(self.new_model), "bert_path": "bert"}
        with patch("voicepack_backend.relocation.ComponentProof", side_effect=AssertionError("unnecessary parse")):
            result, changes = relocate_parameters(parameters, self.current)
        self.assertEqual(result, parameters)
        self.assertEqual(changes, {})

    def test_missing_manifest_refuses_managed_old_model_without_fallback(self):
        manifest = self.paths.tool_dir / "component_manifest.json"
        manifest.unlink()
        # A previous application's custom source is not a known alias without
        # its manifest. The fixed legacy root is the supported settings alias.
        from voicepack_backend.tool_paths import LEGACY_GSV_ROOT
        request = copy.deepcopy(self.request)
        request["parameters"]["pretrained_g"] = str(LEGACY_GSV_ROOT / self.relative)
        with self.assertRaisesRegex(ValueError, "清单"):
            normalize_request(request, self.current)

    def test_moved_identity_needs_saved_hash_and_source_fingerprint(self):
        old, new = self.identities(self.old_model), self.identities(self.new_model)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            model_identities_match(old, new, self.current, source_fingerprint=expected_source_fingerprint())
        with self.assertRaisesRegex(ValueError, "源码指纹"):
            model_identities_match(old, new, self.current, self.identities(self.old_model, True), "wrong")
        self.assertTrue(model_identities_match(old, new, self.current,
            self.identities(self.old_model, True), expected_source_fingerprint()))

    def test_changed_target_bytes_and_incorrect_historical_hash_are_rejected(self):
        proof = ComponentProof(self.current)
        with self.assertRaisesRegex(ValueError, "来源不一致"):
            proof.map_path(self.old_model, historical_sha256="0" * 64)
        self.new_model.write_bytes(b"X" * self.new_model.stat().st_size)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            proof.map_path(self.old_model, verify=True)

    def test_worker_rechecks_relocated_files_and_immutable_parameter_binding(self):
        request = normalize_request(self.request, self.current)
        validate_request_relocation(request)
        changed = copy.deepcopy(request)
        changed["parameters"]["pretrained_g"] = str(self.old_model)
        with self.assertRaisesRegex(ValueError, "冻结模型"):
            validate_request_relocation(changed)
        self.new_model.write_bytes(b"X" * self.new_model.stat().st_size)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            validate_request_relocation(request)

    def test_source_baseline_mismatch_and_path_escape_are_rejected(self):
        self.manifest["source_fingerprint"] = "0" * 64
        self.save_manifest()
        with self.assertRaises(ValueError):
            ComponentProof(self.current)
        self.manifest["source_fingerprint"] = expected_source_fingerprint()
        self.manifest["files"]["../escape.pth"] = self.files[self.relative]
        self.save_manifest()
        with self.assertRaisesRegex(ValueError, "相对路径"):
            ComponentProof(self.current)

    def test_whole_application_move_maps_previous_builtin_root_with_unchanged_manifest(self):
        newer = ToolPaths(self.root / "application B")
        shutil.copytree(self.paths.tool_dir, newer.tool_dir)
        before = (newer.tool_dir / "component_manifest.json").read_bytes()
        request = copy.deepcopy(self.request)
        request["inputs"]["gsv_root"] = str(self.current)
        request["parameters"]["pretrained_g"] = str(self.new_model)
        request["parameters"]["bert_path"] = str(self.current / "bert")
        result = normalize_request(request, newer.gsv_root)
        self.assertEqual(result["parameters"]["pretrained_g"], str(newer.gsv_root / self.relative))
        self.assertTrue(model_identities_match(self.identities(self.new_model, True),
            self.identities(newer.gsv_root / self.relative, True), newer.gsv_root,
            source_fingerprint=expected_source_fingerprint()))
        self.assertEqual((newer.tool_dir / "component_manifest.json").read_bytes(), before)

    def test_relocation_never_resolves_or_reads_inaccessible_original_model(self):
        original_resolve = Path.resolve
        def resolve(path, *args, **kwargs):
            if str(path).startswith(str(self.original)):
                raise PermissionError("original bundle is inaccessible")
            return original_resolve(path, *args, **kwargs)
        with patch.object(Path, "resolve", resolve):
            result = normalize_request(self.request, self.current)
            validate_request_relocation(result)
        self.assertEqual(result["parameters"]["pretrained_g"], str(self.new_model))

    @unittest.skipUnless(os.name == "nt", "Windows paths are case insensitive")
    def test_windows_managed_model_aliases_match_ignoring_case(self):
        mapped = ComponentProof(self.current).map_path(str(self.old_model).swapcase(), verify=True)
        self.assertEqual(mapped, str(self.new_model))

    def optional_whisper_fixture(self):
        from voicepack_backend.deployment import HF_REPO, HF_REVISION
        from voicepack_backend.storage import object_hash
        relative = "tools/asr/models/faster-whisper-large-v3"
        folder = self.current / relative
        folder.mkdir(parents=True)
        expected, files = {}, {}
        for name in ("model.bin", "config.json", "tokenizer.json", "preprocessor_config.json", "vocabulary.json"):
            path = folder / name
            path.write_bytes(("synthetic orchestration fixture: " + name).encode())
            expected[name] = {"size": path.stat().st_size, "sha256": file_hash(path)}
            files[name] = dict(expected[name])
        document = {"schema_version": 1, "component": "faster-whisper-large-v3", "repo": HF_REPO,
                    "revision": HF_REVISION, "status": "published", "target_root": str(folder),
                    "source_fingerprint": object_hash(expected), "files": files}
        write_json(self.paths.tool_dir / "faster_whisper_manifest.json", document)
        self.manifest["optional_components"] = {"faster-whisper-large-v3": {
            "manifest": "faster_whisper_manifest.json", "revision": HF_REVISION, "target_relative": relative}}
        self.save_manifest()
        newer = ToolPaths(self.root / "moved app 中文 B")
        shutil.copytree(self.paths.tool_dir, newer.tool_dir)
        return expected, relative, newer

    def test_moved_optional_whisper_uses_its_separate_byte_proof(self):
        expected, relative, newer = self.optional_whisper_fixture()
        with patch("voicepack_backend.deployment.WHISPER_FILES", expected):
            parameters, changes = relocate_parameters({"model_path": str(self.current / relative)}, newer.gsv_root, verify=True)
            self.assertEqual(parameters["model_path"], str(newer.gsv_root / relative))
            self.assertIn("model_path", changes)
            proof = ComponentProof(newer.gsv_root)
            target = newer.gsv_root / relative / "model.bin"
            target.write_bytes(b"x" * target.stat().st_size)
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                proof.map_path(self.current / relative, verify=True)

    def test_optional_whisper_cannot_claim_copy_from_original_external_bundle(self):
        expected, relative, newer = self.optional_whisper_fixture()
        with patch("voicepack_backend.deployment.WHISPER_FILES", expected), self.assertRaisesRegex(ValueError, "未记录"):
            ComponentProof(newer.gsv_root).map_path(self.original / relative, verify=True)

    def test_runtime_path_removes_old_tool_search_paths_and_keeps_both_native_components(self):
        inherited = os.pathsep.join([str(self.original / "runtime"), str(self.root / "ordinary"), str(self.original / "runtime/Lib")])
        parts = portable_runtime.runtime_path(self.current, inherited).split(os.pathsep)
        self.assertEqual(parts[:3], [str(path) for path in portable_runtime.runtime_directories(self.current)])
        self.assertIn(str(self.root / "ordinary"), parts)
        self.assertNotIn(str(self.original / "runtime"), parts)

    def test_runtime_path_does_not_resolve_protected_unrelated_path_entries(self):
        protected = self.root / "WindowsApps"
        original_resolve = Path.resolve
        def resolve(path, *args, **kwargs):
            if str(path) == str(protected):
                raise PermissionError("protected WindowsApps")
            return original_resolve(path, *args, **kwargs)
        with patch.object(Path, "resolve", resolve):
            parts = portable_runtime.runtime_path(self.current, str(protected)).split(os.pathsep)
        self.assertIn(str(protected), parts)

    def test_runtime_locations_rejects_old_sdk_module_and_is_json_compatible(self):
        with patch.object(portable_runtime, "native_library_paths", return_value=[]):
            report = portable_runtime.runtime_locations(self.current)
            self.assertEqual(report["executable"], report["sys_executable"])
            self.assertEqual(report["loaded_dlls"], [])
            module = type("Module", (), {"__file__": str(self.original / "runtime/ctranslate2/__init__.py")})()
            with patch.dict("sys.modules", {"ctranslate2": module}), self.assertRaisesRegex(ValueError, "原GSV"):
                portable_runtime.runtime_locations(self.current)

    def test_contract_roundtrip_preserves_relocation_and_old_requests_default_empty(self):
        request = TaskRequest.from_dict(self.request)
        self.assertEqual(request.relocation, {})
        payload = normalize_request(request.to_dict(), self.current)
        self.assertEqual(TaskRequest.from_dict(payload).to_dict()["relocation"], payload["relocation"])

    def test_production_manager_uses_builtin_root_despite_environment_and_external_payload(self):
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        project = Path(self.request["project_path"])
        project.mkdir()
        for name in ("dataset", "models"):
            (project / "speakers/speaker" / name).mkdir(parents=True)
        write_json(project / "project.json", {"speakers": [{"id": "speaker", "dataset_path": "speakers/speaker/dataset",
                                                            "models_path": "speakers/speaker/models"}]})
        request = TaskRequest.from_dict(self.request)
        with override_tool_paths(self.paths), patch.dict(os.environ, {"VOICEWT_GSV_ROOT": str(self.original)}):
            manager = TaskManager(catalog_dir=self.root / "catalog")
            task = manager.submit(request)
            record = manager.get(task)
            self.assertEqual(record.request.inputs["gsv_root"], str(self.current))
            self.assertEqual(record.request.parameters["pretrained_g"], str(self.new_model))
            self.assertEqual(request.inputs["gsv_root"], str(self.original))
            manager.cancel(task)
            manager.shutdown()
        del app

    def test_relocated_formatting_forks_and_preserves_historical_manifest(self):
        request = dict(self.request, task_id="new_task")
        project = Path(request["project_path"])
        original = project / "speakers/speaker/dataset/gsv/v4/old_dataset"
        original.mkdir(parents=True)
        text = original / "2-name2text.txt"
        text.write_text("fixture: checked by orchestration stub", encoding="utf-8")
        manifest = {"schema_version": 1, "dataset_id": "old_dataset", "model_identity": {},
                    "stages": {"1a": {"validated": True, "artifacts": [str(text)],
                                      "artifact_sha256": {str(text): file_hash(text)}}}}
        write_json(original / "manifest.json", manifest)
        before = (original / "manifest.json").read_bytes()
        worker = Worker.__new__(Worker)
        worker.request, worker.task_id = request, "new_task"
        worker.check_cancel = lambda: None
        worker.emit = lambda *args, **kwargs: None
        resolved = {"dataset_dir": str(original), "model_identity": self.identities(self.new_model)}
        with patch("voicepack_backend.worker.validate_dataset", return_value=[str(text)]):
            result = worker.fork_relocated_dataset(resolved, manifest, [], self.identities(self.new_model, True))
        target = project / "speakers/speaker/dataset/gsv/v4/new_task"
        self.assertEqual(resolved["dataset_id"], "new_task")
        self.assertEqual(result["inherited_from"]["dataset_id"], "old_dataset")
        self.assertEqual((target / text.name).read_bytes(), text.read_bytes())
        self.assertEqual((original / "manifest.json").read_bytes(), before)
        self.assertEqual(read_json(target / "manifest.json")["model_identity"], resolved["model_identity"])


if __name__ == "__main__":
    unittest.main()
