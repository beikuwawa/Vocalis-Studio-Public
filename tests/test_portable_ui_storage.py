"""Portable UI records, bounded legacy reads; no model or user profile access."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from voicepack_backend.application_paths import ApplicationDataError, get_app_paths
from voicepack_backend.tool_paths import override_tool_paths
from voicepack_ui.asr_controls import ModelPathsDialog, load_models, shared_settings_path
from voicepack_ui.gsv_task_contract import TaskKind, TaskRequest, TaskStatus
from voicepack_ui.gsv_task_manager import TaskManager, TaskManagerError, TaskRecord
from voicepack_ui.project_store import ProjectError, ProjectStore, default_project_parent


class PortableUiStorageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="portable records 中文 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.program = self.root / "program 空格"
        self.legacy = self.root / "old_appdata"
        self.legacy.mkdir()
        override = override_tool_paths(self.program)
        override.__enter__()
        self.addCleanup(override.__exit__, None, None, None)
        standard = patch("voicepack_ui.project_store.QStandardPaths.writableLocation", return_value=str(self.legacy))
        standard.start()
        self.addCleanup(standard.stop)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("VOICEWT_ASR_SETTINGS", None)

    def write_json(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return path.read_bytes()

    def manager(self):
        manager = TaskManager()
        self.addCleanup(manager.deleteLater)
        self.addCleanup(manager.dispose)
        return manager

    def record(self, task_dir, status=TaskStatus.SUCCEEDED):
        request = TaskRequest(kind=TaskKind.DATASET_ALL, project_id="project-id",
            project_path=self.root / "existing user project", speaker_id="speaker-id",
            gsv_version="v4", inputs={}, parameters={})
        return TaskRecord("task-id", request, task_dir, status=status)

    def test_defaults_follow_application_not_cwd_and_do_not_move_projects(self):
        store = ProjectStore()
        self.assertEqual(default_project_parent(), self.program.resolve() / "user_data/projects")
        self.assertEqual(store.recent_index, self.program.resolve() / "user_data/recent_projects.json")
        self.assertEqual(shared_settings_path(), self.program.resolve() / "user_data/asr_models.json")
        self.assertFalse(self.program.exists())  # Merely asking for paths is read-only.

    def test_recent_legacy_read_is_bounded_and_next_write_only_new(self):
        old = self.legacy / "recent_projects.json"
        first, second = self.root / "unavailable original", self.root / "unavailable second"
        original = self.write_json(old, {"version": 1, "paths": [str(first), str(second)]})
        store = ProjectStore()
        self.assertEqual([row[0] for row in store._read_recent_entries()], [first, second])
        self.assertFalse(store.recent_index.exists())
        self.assertTrue(store.remove_recent(first))
        self.assertEqual(json.loads(store.recent_index.read_text("utf-8"))["paths"], [str(second)])
        self.assertEqual(old.read_bytes(), original)
        self.assertEqual([row[0] for row in ProjectStore()._read_recent_entries()], [second])

    def test_new_recent_has_priority_even_when_invalid(self):
        self.write_json(self.legacy / "recent_projects.json", {"paths": [str(self.root / "old")]})
        store = ProjectStore()
        store.recent_index.parent.mkdir(parents=True)
        store.recent_index.write_bytes(b"bad JSON")
        self.assertEqual(store._read_recent_entries(), [])
        with self.assertRaises(ProjectError):
            store.remove_recent(self.root / "old")
        self.assertEqual(store.recent_index.read_bytes(), b"bad JSON")

    def test_recent_write_failure_keeps_legacy_and_never_falls_back(self):
        old = self.legacy / "recent_projects.json"
        project = self.root / "missing project"
        original = self.write_json(old, {"paths": [str(project)]})
        store = ProjectStore()
        with patch("voicepack_backend.application_paths.ApplicationPaths.ensure_directory",
                   side_effect=ApplicationDataError("portable directory denied")):
            with self.assertRaisesRegex(ProjectError, "portable directory denied"):
                store.remove_recent(project)
        self.assertFalse(store.recent_index.exists())
        self.assertEqual(old.read_bytes(), original)

    def test_asr_legacy_read_then_edit_writes_portable_config(self):
        old = self.legacy / "asr_models.json"
        config = {"schema_version": 1, "models_root": str(self.root / "external_models"),
                  "whisper_overrides": {}, "funasr_path": "", "vad_path": "", "punc_path": ""}
        original = self.write_json(old, config)
        self.assertEqual(load_models()["models_root"], config["models_root"])
        self.assertFalse(shared_settings_path().exists())
        dialog = ModelPathsDialog("large-v3")
        self.addCleanup(dialog.deleteLater)
        dialog.edits["whisper"].setText(str(self.root / "external model updated"))
        dialog._save()
        self.assertEqual(load_models()["whisper_overrides"]["large-v3"], str(self.root / "external model updated"))
        self.assertEqual(old.read_bytes(), original)
        self.assertFalse((self.root / "external model updated").exists())

    def test_asr_explicit_override_and_invalid_new_do_not_read_legacy(self):
        self.write_json(self.legacy / "asr_models.json", {"schema_version": 1, "models_root": "old"})
        explicit = self.root / "override/asr.json"
        with patch.dict(os.environ, {"VOICEWT_ASR_SETTINGS": str(explicit)}):
            self.assertEqual(shared_settings_path(), explicit)
            self.assertEqual(load_models()["models_root"], "tools/asr/models")
        current = shared_settings_path()
        current.parent.mkdir(parents=True)
        current.write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            load_models()
        self.assertEqual(current.read_bytes(), b"corrupt")

    def test_old_task_catalog_reuses_project_state_and_writes_only_new_catalog(self):
        record = self.record(self.root / "existing user project/task")
        original_state = self.write_json(record.state_path, record.to_dict())
        old = self.legacy / "tasks/catalog.json"
        original_catalog = self.write_json(old, {"schema_version": 1,
            "tasks": [{"task_id": record.task_id, "state_path": str(record.state_path)}]})
        manager = self.manager()
        self.assertEqual(manager.get(record.task_id).state_path, record.state_path)
        self.assertFalse(manager.catalog_path.exists())
        manager._save_catalog()
        self.assertEqual(manager.catalog_dir, get_app_paths().data_dir / "tasks")
        self.assertEqual(old.read_bytes(), original_catalog)
        self.assertEqual(record.state_path.read_bytes(), original_state)
        reopened = self.manager()
        self.assertEqual(reopened.get(record.task_id).status, TaskStatus.SUCCEEDED)

    def test_old_global_active_state_is_read_only_and_not_reconciled(self):
        record = self.record(self.legacy / "tasks/task-id", TaskStatus.RUNNING)
        original = self.write_json(record.state_path, record.to_dict())
        self.write_json(self.legacy / "tasks/catalog.json", {"schema_version": 1,
            "tasks": [{"task_id": record.task_id, "state_path": str(record.state_path)}]})
        with patch.object(TaskManager, "_recover_inference_checkpoint", side_effect=AssertionError("must be read-only")):
            manager = self.manager()
        loaded = manager.get(record.task_id)
        self.assertEqual(loaded.status, TaskStatus.INTERRUPTED)
        self.assertFalse(manager.has_active())
        self.assertTrue(any("只读" in error for error in manager.catalog_errors))
        self.assertFalse(manager._persist_safe(loaded))
        self.assertEqual(record.state_path.read_bytes(), original)
        manager._save_catalog()
        reopened = self.manager()
        self.assertFalse(reopened._persist_safe(reopened.get(record.task_id)))
        self.assertEqual(record.state_path.read_bytes(), original)

    def test_new_catalog_wins_and_corruption_is_not_silently_replaced(self):
        self.write_json(self.legacy / "tasks/catalog.json", {"schema_version": 1, "tasks": []})
        manager = self.manager()
        manager._save_catalog()
        manager.catalog_path.write_bytes(b"invalid")
        with self.assertRaisesRegex(TaskManagerError, "原文件未修改"):
            manager._load_catalog()
        self.assertEqual(manager.catalog_path.read_bytes(), b"invalid")


if __name__ == "__main__":
    unittest.main()
