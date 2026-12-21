"""Small real filesystem migration through the existing service worker; no models."""
import copy
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QThreadPool

from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.project_access import assert_project_writable
from voicepack_backend.project_migration import mark_migration_indexed, MARKER
from voicepack_backend.project_paths import project_descriptor_path
from voicepack_backend.project_store import ProjectDraft, ProjectStore
from voicepack_backend.storage import read_json, write_json
from voicepack_service.project_ops import ProjectOps, ProjectOpsError
from voicepack_service.tools_ops import ToolsOps


APP = QCoreApplication.instance() or QCoreApplication([])


class ServiceMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="service migration 中文 ")
        self.root = Path(self.temp.name)
        self.store = ProjectStore(self.root / "recent.json",
                                  settings_store=AppSettingsStore(self.root / "settings"))
        self.source = self.store.create_project(ProjectDraft(category="air", name="原项目",
            parent_dir=self.root, language="zh", speakers=["甲"]), layout_version=1)
        (self.source / "用户素材.txt").write_text("保留原件", encoding="utf-8")
        self.project = ProjectOps(self.store)
        self.events = []
        self.guard_calls = []
        self.commits = []
        self.main_thread = threading.get_ident()
        self.ops = ToolsOps(self.project, migration_guard=self.guard_calls.append,
                            migration_commit=self.commit)
        self.ops.bind_events(lambda op, value: self.events.append((op, copy.deepcopy(value))))
        self.stack = ExitStack()
        for target in ("voicepack_backend.audio_processing.process_audio",
                       "voicepack_backend.manual_audio_processing.process_manual_audio",
                       "voicepack_backend.gsv_task_manager.TaskManager.submit"):
            self.stack.enter_context(patch(target, side_effect=AssertionError("unexpected DSP/GSV")))

    def tearDown(self):
        self.ops.cancel_all()
        QThreadPool.globalInstance().waitForDone(10000)
        APP.processEvents()
        self.stack.close()
        self.temp.cleanup()

    def commit(self, result):
        self.assertEqual(threading.get_ident(), self.main_thread)
        self.commits.append(copy.deepcopy(result))
        config = self.store.relocated(Path(result["source"]), Path(result["destination"]), result["project_id"])
        if not result.get("rollback"):
            mark_migration_indexed(result)
        return {"path": result["destination"], "config": config}

    def wait(self, phase=None):
        deadline = time.monotonic() + 10
        while self.ops._job is not None and time.monotonic() < deadline:
            APP.processEvents()
            time.sleep(.002)
        APP.processEvents()
        self.assertIsNone(self.ops._job, self.ops.migration_state())
        state = self.ops.migration_state()
        if phase:
            self.assertEqual(state.get("phase"), phase, state)
        return state

    def plan(self, source=None, **extra):
        self.ops.migration_plan({"source": str(source or self.source), **extra})
        return self.wait("planned")

    def execute(self):
        self.ops.migration_execute({"confirmed": True,
            "expected_plan_sha256": self.ops.migration_state()["plan_sha256"]})
        return self.wait()

    def test_copy_custom_destination_full_result_and_main_thread_commit(self):
        target = self.root / "自选目标 空格"
        before = (self.source / "用户素材.txt").read_bytes()
        planned = self.plan(destination=str(target))
        state = self.execute()
        self.assertEqual(state["phase"], "done", state)
        self.assertTrue(state["indexed"])
        self.assertEqual(state["project"]["path"], str(target))
        self.assertEqual(state["result"]["migration_id"], planned["migration_id"])
        self.assertEqual(read_json(state["journal"])["status"], "completed")
        self.assertEqual(before, (self.source / "用户素材.txt").read_bytes())
        self.assertTrue(project_descriptor_path(target).is_file())
        self.assertEqual(self.guard_calls, [self.source, self.source])
        self.assertEqual(len(self.commits), 1)

    def test_execute_requires_confirmation_and_exact_displayed_plan(self):
        self.plan()
        self.assertEqual(self.ops.migration_execute({})["status"], "confirmation_required")
        self.assertEqual(self.ops.migration_execute({"confirmed": False})["started"], False)
        with self.assertRaises(ProjectOpsError) as caught:
            self.ops.migration_execute({"confirmed": True, "expected_plan_sha256": "old"})
        self.assertEqual(caught.exception.code, "migration_plan_changed")
        self.assertIsNone(self.ops._job)
        self.assertFalse(Path(self.ops.migration_state()["destination"]).exists())

    def test_guard_overrides_open_refusal_but_default_stays_safe(self):
        self.project.open(str(self.source))
        closed_only = ToolsOps(self.project)
        with self.assertRaises(ProjectOpsError) as caught:
            closed_only.migration_plan({"source": str(self.source)})
        self.assertEqual(caught.exception.code, "migration_project_open")
        self.plan()
        self.ops._migration_guard = lambda _source: False
        with self.assertRaises(ProjectOpsError):
            self.ops.migration_execute({"confirmed": True,
                "expected_plan_sha256": self.ops.migration_state()["plan_sha256"]})
        self.assertEqual(self.ops.migration_state()["phase"], "planned")

    def test_cached_details_include_all_rows_and_complete_diagnostic_fields(self):
        for index in range(26):
            (self.source / ("素材 %02d.txt" % index)).write_text(str(index), encoding="utf-8")
        self.plan()
        expected = copy.deepcopy(self.ops._plan["files"])
        rows = []
        for offset in range(0, len(expected), 7):
            value = self.ops.migration_details({"kind": "files", "offset": offset, "limit": 7})
            rows.extend(value["items"])
        self.assertEqual(rows, expected)
        self.assertTrue(all({"source", "destination", "role"} <= set(row) for row in rows))
        # Projection-only snapshot: more than the old 20-row summary, no rescan.
        self.ops._plan["diagnostics"] = [
            {"path": str(i), "reason": "外部引用", "blocking": False, "original_field": "reference"}
            for i in range(29)]
        with patch("voicepack_service.tools_ops.migration_capability", side_effect=AssertionError("rescan")):
            value = self.ops.migration_details({"kind": "diagnostics", "offset": 20, "limit": 20})
        self.assertEqual(value["total"], 29)
        self.assertEqual(value["returned"], 9)
        self.assertEqual(value["items"][0]["original_field"], "reference")

    def test_commit_failure_keeps_published_receipt_recover_does_not_recopy(self):
        self.plan()
        self.ops._migration_commit = lambda _result: (_ for _ in ()).throw(OSError("injected index write failure"))
        state = self.execute()
        self.assertEqual(state["phase"], "published_index_pending")
        self.assertFalse(state["indexed"])
        self.assertEqual(state["result"]["project_id"], self.store.load_project(self.source)["project_id"])
        self.assertTrue(Path(state["destination"]).is_dir())
        self.ops._migration_commit = self.commit
        with patch("voicepack_backend.project_migration.execute_migration", side_effect=AssertionError("recopy")):
            self.ops.migration_recover({"source": str(self.source), "record_path": state["journal"]})
            recovered = self.wait("done")
        self.assertEqual(recovered["result"]["migration_id"], state["migration_id"])
        self.assertEqual(len(self.commits), 1)

    def test_late_cancel_preserves_and_indexes_published_result(self):
        self.plan()
        self.ops.migration_execute({"confirmed": True,
            "expected_plan_sha256": self.ops.migration_state()["plan_sha256"]})
        # Wait for the real worker, without dispatching its queued publication.
        self.assertTrue(QThreadPool.globalInstance().waitForDone(10000))
        self.assertTrue(self.ops.migration_cancel()["cancelled"])
        state = self.wait("done")
        self.assertTrue(Path(state["destination"]).is_dir())
        self.assertEqual(read_json(state["journal"])["status"], "completed")

    def test_no_commit_callback_retains_pending_publication(self):
        self.plan()
        self.ops._migration_commit = None
        state = self.execute()
        self.assertEqual(state["phase"], "published_index_pending")
        self.assertEqual(state["error_code"], "migration_index_pending")
        self.assertFalse(state["indexed"])
        self.assertTrue(Path(state["journal"]).is_file())
        self.assertTrue(Path(state["result"]["destination"]).is_dir())

    def test_guard_blocks_recovery_before_starting_worker(self):
        self.plan()
        path = self.root / "保留清单.json"
        write_json(path, self.ops._plan)
        self.ops._migration_guard = lambda _source: False
        for method in (self.ops.migration_resume, self.ops.migration_recover, self.ops.migration_rollback_review):
            with self.assertRaises(ProjectOpsError):
                method({"source": str(self.source), "record_path": str(path)})
            self.assertIsNone(self.ops._job)

    def test_cancel_during_real_copy_keeps_journal_and_source(self):
        from voicepack_service.tools_ops import _MigrationJob
        self.plan()
        before = (self.source / "用户素材.txt").read_bytes()
        progress = _MigrationJob._execute_progress
        def cancel_at_progress(job, info):
            progress(job, info)
            job.cancelled.set()
        with patch.object(_MigrationJob, "_execute_progress", cancel_at_progress):
            state = self.execute()
        self.assertEqual(state["phase"], "cancelled", state)
        self.assertEqual(state["source"], str(self.source))
        self.assertTrue(Path(state["journal"]).is_file())
        self.assertEqual((self.source / "用户素材.txt").read_bytes(), before)
        self.assertFalse(Path(state["destination"]).exists())

    def test_cancelled_plan_can_resume_saved_plan_with_explicit_execution(self):
        self.plan()
        plan_path = self.root / "保留清单.json"
        original = copy.deepcopy(self.ops._plan)
        write_json(plan_path, original)
        self.ops.migration_resume({"source": str(self.source), "record_path": str(plan_path)})
        state = self.wait("planned")
        self.assertEqual(state["plan_sha256"], original["plan_sha256"])
        self.assertEqual(len(self.commits), 0)
        self.assertEqual(self.execute()["phase"], "done")

    def test_resume_cancelled_backend_marker_reuses_plan_and_original_backend(self):
        from voicepack_backend.project_migration import execute_migration, MigrationCancelled
        self.plan()
        plan = copy.deepcopy(self.ops._plan)
        stop = []
        with self.assertRaises(MigrationCancelled):
            execute_migration(plan, cancelled=lambda: bool(stop), progress=lambda _value: stop.append(True))
        marker = self.root / (".vocalis-migrating-" + plan["migration_id"]) / MARKER
        self.ops.migration_resume({"source": str(self.source), "record_path": str(marker)})
        self.wait("planned")
        self.assertEqual(self.execute()["phase"], "done")

    def test_record_wrong_source_is_rejected_without_commit(self):
        self.plan()
        plan_path = self.root / "清单.json"
        write_json(plan_path, self.ops._plan)
        self.ops.migration_resume({"source": str(self.root / "另一个位置"), "record_path": str(plan_path)})
        state = self.wait("failed")
        self.assertIn("不属于", state["detail"])
        self.assertEqual(self.commits, [])

    def test_malformed_saved_plan_reports_error_and_does_not_start_copy(self):
        path = self.root / "不完整清单.json"
        write_json(path, {"source": str(self.source), "plan_sha256": "untrusted"})
        self.ops.migration_resume({"source": str(self.source), "record_path": str(path)})
        state = self.wait("failed")
        self.assertIn("destination", state["detail"])
        self.assertEqual(self.commits, [])

    def test_landing_selected_record_derives_source_for_resume_and_recover(self):
        self.plan()
        path = self.root / "恢复清单.json"
        write_json(path, self.ops._plan)
        self.assertIsNone(self.project.opened)
        self.ops.migration_resume({"record_path": str(path)})
        self.wait("planned")
        self.assertEqual(self.guard_calls[-1], self.source)
        self.ops._migration_commit = None
        state = self.execute()
        self.assertEqual(state["phase"], "published_index_pending")
        self.ops._migration_commit = self.commit
        self.ops.migration_recover({"record_path": state["journal"]})
        self.wait("done")
        self.assertEqual(self.guard_calls[-1], self.source)

    def test_landing_invalid_record_does_not_guard_or_guess_source(self):
        path = self.root / "缺位置.json"
        write_json(path, {"destination": str(self.root / "other")})
        with self.assertRaises(ProjectOpsError) as caught:
            self.ops.migration_resume({"record_path": str(path)})
        self.assertEqual(caught.exception.code, "migration_failed")
        self.assertEqual(self.guard_calls, [])
        self.assertIsNone(self.ops._job)

    def test_rollback_default_no_review_binding_and_preserves_new_files(self):
        self.plan()
        state = self.execute()
        target = Path(state["destination"])
        added = target / "迁移后新增.txt"
        added.write_text("新成果", encoding="utf-8")
        self.ops.migration_rollback_review({"source": str(target), "record_path": state["journal"]})
        review = self.wait("rollback_review")
        self.assertGreater(review["difference_counts"]["added"], 0)
        details = self.ops.migration_details({"kind": "differences"})
        self.assertIn({"kind": "added", "path": "迁移后新增.txt"}, details["items"])
        self.assertEqual(self.ops.migration_rollback_apply({})["status"], "confirmation_required")
        with self.assertRaises(ProjectOpsError):
            self.ops.migration_rollback_apply({"confirmed": True, "expected_migration_id": "other"})
        self.ops.migration_rollback_apply({"confirmed": True, "expected_migration_id": review["migration_id"]})
        restored = self.wait("done")
        self.assertTrue(restored["rollback"])
        self.assertEqual(restored["source"], str(target))
        self.assertEqual(restored["destination"], str(self.source))
        self.assertEqual(added.read_text(encoding="utf-8"), "新成果")
        assert_project_writable(self.source)

    def test_compact_real_backup_and_callback_result(self):
        source = self.store.create_project(ProjectDraft(category="air", name="规范项目",
            parent_dir=self.root, language="zh", speakers=["甲"]), storage_profile=None)
        (source / "原素材.txt").write_bytes(b"private small fixture")
        planned = self.plan(source)
        self.assertEqual(planned["mode"], "compact")
        state = self.execute()
        self.assertEqual(state["phase"], "done", state)
        self.assertEqual(state["source"], state["destination"])
        self.assertEqual((Path(state["backup"]) / "原素材.txt").read_bytes(), b"private small fixture")
        self.assertEqual(project_descriptor_path(source), source / "info/project.json")


if __name__ == "__main__":
    unittest.main()
