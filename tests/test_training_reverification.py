"""The native training final gate is resumable, never implicit retraining."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event
import unittest
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication

from voicepack_backend.gsv_task_contract import TaskKind, TaskRequest, TaskStatus
from voicepack_backend.gsv_task_manager import TaskManager, TaskManagerError, TaskRecord
from voicepack_backend.project_access import file_lease, project_write_scope
from voicepack_backend.project_paths import speaker_path, trained_export_directory
from voicepack_backend.project_store import ProjectDraft, ProjectStore
from voicepack_backend.storage import dataset_root, exclusive_store_lease, model_root, read_json, write_json
from voicepack_backend.training_weights import original_training_check, training_file_stamps


class NativeLocaleTests(unittest.TestCase):
    def test_child_bootstrap_is_repeatable_scoped_and_does_not_patch_training(self):
        with tempfile.TemporaryDirectory(prefix="GSV 中文 ' ") as tmp:
            root = Path(tmp)
            for name in ("one", "two"):
                module = root / name / "tools" / "i18n"
                (module / "locale").mkdir(parents=True)
                (module.parent / "__init__.py").touch()
                (module / "__init__.py").touch()
                (module / "i18n.py").write_text(
                    "import os\nI18N_JSON_DIR = os.path.join(os.path.dirname(os.path.relpath(__file__)), 'locale')\n",
                    encoding="utf-8")
            subprocess.run([sys.executable, "-I", "-B", "-c", """
import os, sys
from multiprocessing import spawn
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from voicepack_backend.native_gsv_io import initialize_gsv_i18n, native_import_directory
work = Path.cwd()
path, spawn_command = sys.path[:], spawn.get_command_line
first = Path(sys.argv[2])
initialize_gsv_i18n(first)
from tools.i18n import i18n
assert Path(i18n.I18N_JSON_DIR) == first / 'tools/i18n/locale'
initialize_gsv_i18n(first)
try:
    initialize_gsv_i18n(first.parent / 'two')
except ValueError:
    pass
else:
    raise AssertionError('accepted a second source')
try:
    with native_import_directory(first):
        raise RuntimeError('failed import')
except RuntimeError:
    pass
assert sys.path == path and Path.cwd() == work
assert spawn.get_command_line is spawn_command and 'torch' not in sys.modules
""", str(Path(__file__).resolve().parents[1]), str((root / "one").resolve())],
                           check=True, cwd=Path.home().anchor if os.name == "nt" else root)


class TrainingReverificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="复核 QA's ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        store = ProjectStore(self.root / "recent.json")
        project = store.create_project(ProjectDraft(
            category="air", name="验证", parent_dir=self.root / "projects",
            language="jp", speakers=["甲", "乙"]), layout_version=1)
        doc = store.load_project(project)
        sid = doc["speakers"][0]["id"]
        local = {"root": str(self.root), "source_fingerprint": "origin"}
        self.bundle = SimpleNamespace(local_source=local, source_root=self.root, bundle_id="native")
        req = TaskRequest(kind=TaskKind.SOVITS_TRAIN, project_path=project, project_id=doc["project_id"],
                          speaker_id=sid, gsv_version="v2ProPlus", inputs={"local_gsv_source": local},
                          parameters={"sovits_epochs": 2}, dataset_id="dataset-a")
        self.task = "a" * 32
        self.manager = TaskManager(catalog_dir=self.root / "catalog")
        self.addCleanup(self.manager.dispose)
        folder = speaker_path(project, sid, "tasks") / self.task
        folder.mkdir(parents=True)
        rec = TaskRecord(self.task, req, folder, status=TaskStatus.FAILED, stage="verify_weights")
        self.manager._records[self.task] = self.record = rec
        self.request = dict(req.to_dict(self.task), retry_of="")
        write_json(rec.state_path, rec.to_dict())
        write_json(rec.request_path, self.request)
        self.model = model_root(self.request)
        self.index = speaker_path(project, sid, "models") / "index.json"
        self.dataset = dataset_root(self.request, req.dataset_id)
        self.dataset.mkdir(parents=True)
        write_json(self.dataset / "manifest.json", dict(
            dataset_id=req.dataset_id, project_id=req.project_id, speaker_id=sid, gsv_version=req.gsv_version,
            input_signature="original", stages={x: {"validated": True} for x in ("1a", "1b", "1c")}))
        self.export = trained_export_directory(self.request) / "v_e2_s6.pth"
        self.export.parent.mkdir(parents=True)
        self.checkpoints = [self.model / "checkpoints" / (name + "_6.pth") for name in ("G", "D")]
        self.checkpoints[0].parent.mkdir(parents=True)
        for p in [self.export] + self.checkpoints:
            p.write_bytes(b"inventory only")
        g, d = str(self.root / "base-g.pth"), str(self.root / "base-d.pth")
        self.run = dict(task_id=self.task, state="failed", cancelled=False, request=self.request,
                        base_model_hashes={"pretrained_g": [{"path": g}], "pretrained_d": [{"path": d}]},
                        kind="sovits_train", dataset_id=req.dataset_id, dataset_dir=str(self.dataset),
                        input_signature="original", backend_bundle_id="native", source_fingerprint="origin")
        write_json(self.model / "run.json", self.run)
        self.spec = dict(mode="final", native=True, request=self.request,
                         config={"train": {"epochs": 2, "pretrained_s2G": g, "pretrained_s2D": d}},
                         exports=[str(self.export)], checkpoints=list(map(str, self.checkpoints)),
                         overlay=str(self.root), output=str(folder / "training_validation.json"))
        write_json(folder / "s2.json", self.spec["config"])
        write_json(folder / "weight_validation.json", self.spec)
        self.foreign = {"task_id": "other"}
        write_json(self.index, {"schema_version": 1, "records": [self.foreign]})

    def check_input(self):
        return original_training_check(self.request, self.record.task_dir, self.bundle)

    def test_only_failed_final_gate_is_eligible(self):
        self.assertTrue(self.manager.can_reverify(self.task))
        for status in (TaskStatus.SUCCEEDED, TaskStatus.CANCELLED, TaskStatus.INTERRUPTED, TaskStatus.RUNNING):
            self.record.status = status
            self.assertFalse(self.manager.can_reverify(self.task))
        self.record.status = TaskStatus.FAILED
        self.record.stage = "sovits_train"
        self.assertFalse(self.manager.can_reverify(self.task))
        self.record.stage = "verify_weights"
        self.record.pid = os.getpid()
        self.assertFalse(self.manager.can_reverify(self.task))
        self.record.pid = None
        self.manager._copying_weights[self.task] = {str(self.export)}
        self.assertFalse(self.manager.can_reverify(self.task))

    def test_queue_reuses_request_and_fences_live_owner_and_double_click(self):
        with file_lease(self.record.task_dir, lock_name=".weight-selection.lock"):
            with self.assertRaises(ValueError):
                self.manager.reverify(self.task)
        self.assertEqual(self.manager.reverify(self.task), self.task)
        with self.assertRaises(TaskManagerError):
            self.manager.reverify(self.task)
        self.assertEqual(list(self.manager._queue), [self.task])
        self.assertEqual(read_json(self.record.request_path), self.request)
        other = TaskManager(catalog_dir=self.root / "other-catalog")
        self.addCleanup(other.dispose)
        with self.assertRaises(ValueError):
            other._load_record(self.record.state_path)
        self.assertEqual(read_json(self.record.state_path)["status"], "queued")
        self.assertTrue(self.manager.cancel(self.task))
        self.assertTrue(self.manager.can_reverify(self.task))
        self.assertEqual(read_json(self.index)["records"], [self.foreign])

    def test_frozen_request_and_source_must_match(self):
        self.assertEqual(self.check_input()[0], self.model)
        write_json(self.record.request_path, dict(self.request, dataset_id="different"))
        with self.assertRaises(TaskManagerError):
            self.manager.reverify(self.task)
        self.assertFalse(self.manager._training_leases)
        for bad in (dict(self.run, cancelled=True), dict(self.run, state="running"),
                    dict(self.run, source_fingerprint="other"), dict(self.run, dataset_id="other")):
            write_json(self.model / "run.json", bad)
            with self.assertRaises(ValueError):
                self.check_input()

    def test_reject_changed_config_dataset_and_missing_discriminator(self):
        folder = self.record.task_dir
        write_json(folder / "s2.json", {"train": {"epochs": 1}})
        with self.assertRaisesRegex(ValueError, "配置"):
            self.check_input()
        write_json(folder / "s2.json", self.spec["config"])
        write_json(folder / "weight_validation.json", dict(self.spec, checkpoints=self.spec["checkpoints"][:1]))
        with self.assertRaisesRegex(ValueError, "检查点"):
            self.check_input()
        write_json(folder / "weight_validation.json", self.spec)
        manifest = self.dataset / "manifest.json"
        write_json(manifest, dict(read_json(manifest), speaker_id="other"))
        with self.assertRaisesRegex(ValueError, "数据集"):
            self.check_input()

    def test_registry_cannot_reference_a_different_base(self):
        self.run["base_model_hashes"]["pretrained_g"][0]["path"] = str(self.root / "other.pth")
        write_json(self.model / "run.json", self.run)
        with self.assertRaisesRegex(ValueError, "底模"):
            self.check_input()

    def test_index_lease_excludes_a_second_writer_and_rollback(self):
        held, release = Event(), Event()

        def other_writer():
            with project_write_scope(self.record.request.project_path), exclusive_store_lease(self.index):
                held.set()
                self.assertTrue(release.wait(10))

        with ThreadPoolExecutor(max_workers=1) as pool:
            writer = pool.submit(other_writer)
            try:
                self.assertTrue(held.wait(5))
                with self.assertRaises(ValueError):
                    with self.manager._model_documents(self.record):
                        self.fail("concurrent index writer admitted")
                self.manager._reconcile_model_records(self.record)
                self.assertTrue(self.record.result_data["reconcile_pending"])
                self.assertEqual(read_json(self.model / "run.json"), self.run)
            finally:
                release.set()
                writer.result()
        self.manager._reconcile_model_records(self.record)
        self.assertFalse(self.record.result_data.get("reconcile_pending"))
        self.assertEqual(read_json(self.index)["records"], [self.foreign])

    def test_changed_weight_between_loader_and_commit_is_rejected(self):
        rec = self.record
        rec.outputs = self.spec["exports"] + self.spec["checkpoints"]
        rec.result_data.update(
            training_files=training_file_stamps(rec.outputs), dataset_id=rec.request.dataset_id,
            model_dir=str(self.model), exports=self.spec["exports"], checkpoints=self.spec["checkpoints"],
            model_records=[dict(task_id=self.task, verified_loadable=True, path=str(self.export))],
            training_validation=dict(validated=True, finite_weights=True, completed_epochs=2, checkpoint_export_match=True))
        self.export.write_bytes(b"changed after validation")
        self.assertFalse(self.manager._register_training(rec))
        self.assertIn("已变化", rec.error)
        self.assertEqual(read_json(self.index)["records"], [self.foreign])
        self.assertEqual(read_json(self.model / "run.json"), self.run)
