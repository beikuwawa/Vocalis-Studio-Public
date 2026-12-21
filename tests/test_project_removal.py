"""Guarded removal tests use temporary files and an injected shell operation."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend.project_access import ProjectBusyError, access_state, project_write_scope
from voicepack_backend.project_removal import ProjectRemovalError, recycle_project, restore_recycled_project


class ProjectRemovalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.parent = Path(self.temp.name)
        self.root = self.parent / "项目 中文"
        self.root.mkdir()
        (self.root / "info").mkdir()
        self.config = {"schema_version": 2, "layout_version": 2, "storage_profile": "compact-v1",
            "project_id": "project-one", "name": "测试项目", "category": "air", "speakers": []}
        (self.root / "info/project.json").write_text(json.dumps(self.config), encoding="utf8")
        (self.root / "音频.wav").write_bytes(b"test asset")
        self.external = self.parent / "外部模型.pth"
        self.external.write_bytes(b"external model remains")

    def test_recycle_does_not_walk_or_count_project_contents(self):
        recycled = self.parent / "模拟回收站"
        descriptor = self.root / "info/project.json"
        reads = []
        read_bytes = Path.read_bytes

        def inspect(path):
            self.assertEqual(path, descriptor)
            reads.append(path)
            return read_bytes(path)

        with patch.object(Path, "iterdir", side_effect=AssertionError("no project tree walk")), \
             patch.object(Path, "read_bytes", inspect), \
             patch("voicepack_backend.project_removal._recycle_windows", side_effect=lambda root, **_: root.rename(recycled)):
            result = recycle_project(self.root, "project-one")

        self.assertEqual(reads, [descriptor])
        self.assertNotIn("files", result)
        self.assertNotIn("bytes", result)
        self.assertEqual(result["root"], str(self.root))

    def test_wrong_identity_and_application_ancestors_refused(self):
        with self.assertRaisesRegex(ProjectRemovalError, "ID"):
            recycle_project(self.root, "another")
        with self.assertRaisesRegex(ProjectRemovalError, "程序"):
            recycle_project(self.root, "project-one", application_root=self.root / "app")
        with self.assertRaises(ProjectRemovalError):
            recycle_project(Path(self.root.anchor), "project-one")

    def test_reparse_at_root_ancestor_or_descriptor_is_refused(self):
        for entry in (self.root, self.parent, self.root / "info", self.root / "info/project.json"):
            with self.subTest(entry=entry), patch("voicepack_backend.project_removal._linked",
                                                  side_effect=lambda path: path == entry), \
                 patch("voicepack_backend.project_removal._recycle_windows") as shell:
                with self.assertRaisesRegex(ProjectRemovalError, "链接"):
                    recycle_project(self.root, "project-one")
                shell.assert_not_called()

    def test_active_writer_blocks_delete_before_shell(self):
        with project_write_scope(self.root), patch("voicepack_backend.project_removal._recycle_windows") as shell:
            with self.assertRaises(ProjectBusyError):
                recycle_project(self.root, "project-one")
            shell.assert_not_called()

    def test_persisted_active_task_blocks_even_without_ui_manager(self):
        self.config["speakers"] = [{"id": "speaker-one", "name": "甲", "resource_dir": "甲"}]
        (self.root / "info/project.json").write_text(json.dumps(self.config), encoding="utf8")
        directory = self.root / "项目内部/任务与处理记录/speaker-one/tasks/task-one"
        directory.mkdir(parents=True)
        (directory / "state.json").write_text(json.dumps({"status": "running"}), encoding="utf8")
        with patch("voicepack_backend.project_removal._recycle_windows") as shell:
            with self.assertRaisesRegex(ProjectRemovalError, "活动任务"):
                recycle_project(self.root, "project-one")
            shell.assert_not_called()

    def test_shell_failure_or_cancel_restores_write_state(self):
        for reason in ("已取消", "native error"):
            with patch("voicepack_backend.project_removal._recycle_windows", side_effect=ProjectRemovalError(reason)):
                with self.assertRaisesRegex(ProjectRemovalError, reason):
                    recycle_project(self.root, "project-one")
            self.assertEqual(access_state(self.root)["state"], "writable")
            self.assertTrue((self.root / "音频.wav").exists())
            self.assertEqual(self.external.read_bytes(), b"external model remains")

    def test_success_keeps_exclusive_barrier_and_external_references(self):
        recycled = self.parent / "模拟回收站"
        def shell(root, **kwargs):
            self.assertEqual(access_state(root)["state"], "deleting")
            with self.assertRaises(ProjectBusyError):
                with project_write_scope(root):
                    self.fail("new writers cannot enter")
            # Actual filesystem rename proves Windows lease sharing permits
            # the folder move. This is not a native Recycle Bin acceptance test.
            root.rename(recycled)
        with patch("voicepack_backend.project_removal._recycle_windows", side_effect=shell):
            result = recycle_project(self.root, "project-one")
        self.assertFalse(self.root.exists())
        self.assertTrue((recycled / "音频.wav").exists())
        self.assertEqual(result["project_id"], "project-one")
        self.assertEqual(self.external.read_bytes(), b"external model remains")

    def test_explicit_restore_clears_only_matching_deleting_state(self):
        path = self.root / ".vocalis-access.json"
        path.write_text(json.dumps({"state": "deleting", "project_id": "project-one"}), encoding="utf8")
        with self.assertRaises(ProjectRemovalError):
            restore_recycled_project(self.root, "different-id")
        self.assertEqual(access_state(self.root)["state"], "deleting")
        restore_recycled_project(self.root, "project-one")
        self.assertEqual(access_state(self.root)["state"], "writable")
        with self.assertRaises(ProjectRemovalError):
            restore_recycled_project(self.root, "project-one")
        path.write_text(json.dumps({"state": "migrating", "migration_id": "other"}), encoding="utf8")
        with self.assertRaises(ProjectRemovalError):
            restore_recycled_project(self.root, "project-one")
        self.assertEqual(access_state(self.root)["state"], "migrating")


if __name__ == "__main__":
    unittest.main()
