"""Private small filesystem location binding; no GUI/model/real migration.

Task-owner hooks are injected. One case calls the original TaskManager rebind
method on a tiny in-memory task fixture without constructing a TaskManager.
"""
import hashlib
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.project_paths import project_descriptor_path
from voicepack_backend.project_store import ProjectError, ProjectStore
from voicepack_service.project_ops import ProjectOps, ProjectOpsError


class ProjectLocationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="project location 中文 空格 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        settings = AppSettingsStore(self.root / "settings", legacy_directory=self.root / "legacy")
        self.store = ProjectStore(self.root / "recent.json", settings_store=settings)
        self.ops = ProjectOps(self.store)
        self.project, self.config = self.create("Original 项目")

    def create(self, name, workflow="gsv"):
        result = self.ops.create({"name": name, "parent_dir": str(self.root / "projects"),
            "category": "air", "workflow": workflow, "language": "zh",
            "speakers": ["Fixture Speaker"] if workflow == "gsv" else [], "layout_version": 2})
        return Path(result["path"]), result["config"]

    def copied(self):
        result = self.root / "副本 中文 空格"
        shutil.copytree(self.project, result)
        return result

    def tree(self, root):
        return {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in root.rglob("*") if path.is_file()}

    def relocate_payload(self, target, **extra):
        return {"old_path": str(self.project), "descriptor_path": str(project_descriptor_path(target)),
                "expected_project_id": self.config["project_id"], **extra}

    def test_real_directory_rename_relocates_known_id_without_modifying_project(self):
        original_tree = self.tree(self.project)
        renamed = self.root / "改名 后的位置"
        self.project.rename(renamed)
        seen = []
        self.ops.bind_location_hook(lambda root, config: seen.append((root, config["project_id"])))
        result = self.ops.relocate(self.relocate_payload(renamed))
        self.assertEqual(result["path"], str(renamed))
        self.assertEqual(result["config"]["project_id"], self.config["project_id"])
        self.assertEqual(self.tree(renamed), original_tree)
        self.assertFalse(self.project.exists())  # Only this test explicitly renamed it.
        self.assertEqual(seen, [(renamed, self.config["project_id"])])
        self.assertEqual(self.ops.opened["path"], renamed)
        self.assertEqual(self.store.list_recent_details(include_unavailable=True)[0].path, renamed)

    def test_same_id_default_rejects_then_explicit_expected_id_opens_selected_copy(self):
        target = self.copied()
        source_bytes, target_bytes = self.tree(self.project), self.tree(target)
        index = self.root / "recent.json"
        before = index.read_bytes()
        calls = []
        self.ops.bind_location_hook(lambda root, config: calls.append(root))
        with self.assertRaises(ProjectOpsError) as caught:
            self.ops.open(str(target))
        self.assertEqual(caught.exception.code, "project_same_id_copies")
        self.assertEqual(caught.exception.params["project_id"], self.config["project_id"])
        self.assertEqual(calls, [])
        self.assertEqual(index.read_bytes(), before)
        self.assertEqual(self.ops.opened["path"], self.project)
        result = self.ops.open(str(target), confirmed_project_id=self.config["project_id"])
        self.assertEqual(result["path"], str(target))
        self.assertEqual(calls, [target])
        self.assertEqual(self.ops.open(str(target / "."))["path"], str(target))
        self.assertEqual(calls, [target])
        self.assertEqual(self.tree(self.project), source_bytes)
        self.assertEqual(self.tree(target), target_bytes)

    def test_confirmed_id_changed_rejects_without_hook_or_recent_write(self):
        target = self.copied()
        before = (self.root / "recent.json").read_bytes()
        self.ops.bind_location_hook(lambda *_: self.fail("Wrong-ID selection must not reach owner hook"))
        with self.assertRaises(ProjectOpsError) as caught:
            self.ops.open(str(target), confirmed_project_id="different-project")
        self.assertEqual(caught.exception.code, "project_location_identity_changed")
        self.assertEqual((self.root / "recent.json").read_bytes(), before)
        self.assertEqual(self.ops.opened["path"], self.project)

    def test_relocation_wrong_id_and_missing_id_preserve_current_and_recent(self):
        other, _ = self.create("Other 项目")
        self.ops.open(str(self.project))
        before = (self.root / "recent.json").read_bytes()
        for payload, expected in ((self.relocate_payload(other), "project_relocation_failed"),
                (self.relocate_payload(other, expected_project_id=""), "project_relocation_identity_missing")):
            with self.subTest(expected=expected), self.assertRaises(ProjectOpsError) as caught:
                self.ops.relocate(payload)
            self.assertEqual(caught.exception.code, expected)
            self.assertEqual((self.root / "recent.json").read_bytes(), before)
            self.assertEqual(self.ops.opened["path"], self.project)

    def test_relocation_of_copy_still_requires_separate_same_id_confirmation(self):
        target = self.copied()
        before = (self.root / "recent.json").read_bytes()
        with self.assertRaises(ProjectOpsError) as caught:
            self.ops.relocate(self.relocate_payload(target))
        self.assertEqual(caught.exception.code, "project_same_id_copies")
        self.assertEqual((self.root / "recent.json").read_bytes(), before)
        accepted = self.ops.relocate(self.relocate_payload(target,
            confirmed_project_id=self.config["project_id"]))
        self.assertEqual(accepted["path"], str(target))

    def test_busy_location_owner_rejects_before_any_registration(self):
        target = self.copied()
        before = (self.root / "recent.json").read_bytes()
        def busy(root, config):
            self.assertEqual(root, target)
            self.assertEqual((self.root / "recent.json").read_bytes(), before)
            raise ProjectOpsError("project_busy", {"detail": "injected existing audio owner busy"})
        self.ops.bind_location_hook(busy)
        with self.assertRaises(ProjectOpsError) as caught:
            self.ops.open(str(target), confirmed_project_id=self.config["project_id"])
        self.assertEqual(caught.exception.code, "project_busy")
        self.assertEqual(self.ops.opened["path"], self.project)
        self.assertEqual((self.root / "recent.json").read_bytes(), before)

    def test_tools_runs_same_owner_gate_without_constructing_training_or_task_manager(self):
        project, config = self.create("Tools fixture", workflow="tools")
        target = self.root / "Tools copy"
        shutil.copytree(project, target)
        calls = []
        self.ops.bind_location_hook(lambda root, cfg: calls.append((root, cfg["workflow"])))
        with patch("voicepack_service.training_ops.TrainingOps", side_effect=AssertionError("no new TrainingOps")), \
                patch("voicepack_backend.gsv_task_manager.TaskManager", side_effect=AssertionError("no new manager")):
            result = self.ops.open(str(target), confirmed_project_id=config["project_id"])
        self.assertEqual(result["path"], str(target))
        self.assertEqual(calls, [(target, "tools")])

    def test_original_task_rebind_method_and_catalog_failure_rollback_on_private_fixture(self):
        from voicepack_backend.gsv_task_manager import TaskManager
        target = self.copied()
        saved = []
        record = SimpleNamespace(request=SimpleNamespace(project_path=self.project,
                                                         project_id=self.config["project_id"]))
        manager = SimpleNamespace(_records={"fixture_task": record}, _discovered_projects=set(),
            has_active=lambda path: False, _save_catalog=lambda: saved.append("saved"))
        self.ops.bind_location_hook(lambda root, config:
            TaskManager.rebind_project_location(manager, self.project, root, config["project_id"]))
        self.ops.open(str(target), confirmed_project_id=self.config["project_id"])
        self.assertEqual(saved, ["saved"])
        self.assertEqual(manager._records, {})
        manager._records = {"fixture_task": record}
        def fail_catalog():
            raise OSError("injected catalog write denied")
        manager._save_catalog = fail_catalog
        with self.assertRaises(OSError):
            TaskManager.rebind_project_location(manager, self.project, target, self.config["project_id"])
        self.assertEqual(manager._records, {"fixture_task": record})

    def test_relocation_record_write_failure_does_not_change_opened_or_files(self):
        target = self.copied()
        source_bytes, target_bytes = self.tree(self.project), self.tree(target)
        before = (self.root / "recent.json").read_bytes()
        with patch.object(self.store, "relocated", side_effect=ProjectError("injected index write denied")):
            with self.assertRaises(ProjectOpsError) as caught:
                self.ops.relocate(self.relocate_payload(target,
                    confirmed_project_id=self.config["project_id"]))
        self.assertEqual(caught.exception.code, "project_relocation_failed")
        self.assertEqual(self.ops.opened["path"], self.project)
        self.assertEqual((self.root / "recent.json").read_bytes(), before)
        self.assertEqual(self.tree(self.project), source_bytes)
        self.assertEqual(self.tree(target), target_bytes)


if __name__ == "__main__":
    unittest.main()
