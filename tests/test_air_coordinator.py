"""Background adoption survives page closure; PCM fixtures are not GSV evidence."""
from __future__ import annotations

import copy
import os
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from tests.test_air_voicepack import workbook
from voicepack_backend.air_voicepack import (apply_air_task_result, freeze_air_items,
    import_air_mapping, load_air_store, read_air_mapping, apply_air_edit)
from voicepack_backend.audio_edits import new_edit_state, keep_selection, undo_edit, write_edit_wave
from voicepack_backend.storage import file_hash, write_json
from voicepack_ui.air_coordinator import get_air_coordinator
from voicepack_ui.gsv_task_contract import TaskKind, TaskRequest, TaskStatus
from voicepack_ui.gsv_task_manager import TaskRecord


class _ExistingManager(QObject):
    record_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.tasks = {}

    def get(self, task_id):
        return self.tasks.get(task_id)

    def records(self, project, **kwargs):
        return [row for row in self.tasks.values() if row.request.project_path.resolve() == Path(project).resolve()]


class AirCoordinatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="air coordinator 中文 space ")
        self.root = Path(self.temporary.name)
        self.manager = _ExistingManager()
        self.coordinators = []
        self.xlsx = self.root / "台词.xlsx"
        workbook(self.xlsx)
        self.mapping = read_air_mapping(self.xlsx)
        self.project = self.prepare("原项目", "project1")

    def prepare(self, name, project_id):
        project = self.root / name
        project.mkdir()
        write_json(project / "training_workspace.json", {"project_id": project_id})
        import_air_mapping(project, self.mapping)
        return project

    def tearDown(self):
        for coordinator in self.coordinators:
            coordinator.dispose()
            self.assertTrue(coordinator.pool.waitForDone(5000))
            coordinator.deleteLater()
        self.app.processEvents()
        self.temporary.cleanup()

    def wait(self, predicate):
        deadline = time.monotonic() + 5
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            QTest.qWait(5)
        self.assertTrue(predicate(), "后台空战成果登记未完成")

    def coordinator(self):
        coordinator = get_air_coordinator(self.manager)
        if coordinator not in self.coordinators:
            self.coordinators.append(coordinator)
        return coordinator

    def result(self, task_id="fixture1", context_key="air_voicepack"):
        snapshot = freeze_air_items(load_air_store(self.project), ["trigger_2", "trigger_3"], overwrite=True)
        request = TaskRequest(TaskKind.INFERENCE, "project1", self.project, "speaker1", "v5turbo", {},
                              {"items": copy.deepcopy(snapshot), context_key: {"items": snapshot, "language": "zh"}})
        path = self.project / "speakers/speaker1/audio/generated" / task_id / "audio.wav"
        path.parent.mkdir(parents=True)
        with wave.open(str(path), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(48000)
            audio.writeframes(b"\x10\x10\xf0\xef" * 4800)
        rows = [dict(snapshot[0], status="succeeded", audio_path=str(path), sha256=file_hash(path), validated=True),
                dict(snapshot[1], status="pending")]
        result = {"project_id": "project1", "speaker_id": "speaker1", "task_id": task_id,
                  "gsv_version": "v5turbo", "items": rows, "outcome": "cancelled", "checkpoint_protocol": 1}
        record = TaskRecord(task_id, request, self.project / "speakers/speaker1/tasks" / task_id,
                            status=TaskStatus.RUNNING, result_data=result)
        self.manager.tasks[task_id] = record
        return record, path

    def test_application_ownership_records_original_project_after_view_closes(self):
        coordinator = self.coordinator()
        self.assertIs(coordinator, get_air_coordinator(self.manager))
        self.assertIs(coordinator.parent(), self.app)
        updates = []
        coordinator.updated.connect(lambda *args: updates.append(args))
        record, path = self.result()
        page = QWidget()
        page.setProperty("currentProject", str(self.project))
        self.manager.record_changed.emit(record.task_id)
        self.assertEqual(coordinator.pending_count, 0)
        other_project = self.prepare("切换后的项目", "project2")
        page.setProperty("currentProject", str(other_project))
        page.close()
        page.deleteLater()
        record.status = TaskStatus.CANCELLED
        self.manager.record_changed.emit(record.task_id)
        self.wait(lambda: len(updates) == 1)
        self.assertEqual(updates[0][0], self.project.resolve())
        self.assertEqual(updates[0][2:], (record.task_id, ""))
        original = load_air_store(self.project)["languages"]["zh"]["items"]["trigger_2"]["current_audio"]
        self.assertEqual(original["audio_path"], str(path))
        self.assertEqual(original["speaker_id"], "speaker1")
        self.assertIsNone(load_air_store(other_project)["languages"]["zh"]["items"]["trigger_2"]["current_audio"])

    def test_repeated_terminal_notifications_and_restart_reconcile_are_idempotent(self):
        coordinator = self.coordinator()
        updates = []
        coordinator.updated.connect(lambda *args: updates.append(args))
        record, _ = self.result(context_key="air_context")
        record.status = TaskStatus.PAUSED
        worker_threads = []
        def apply_in_background(*args, **kwargs):
            worker_threads.append(threading.get_ident())
            return apply_air_task_result(*args, **kwargs)
        with patch("voicepack_ui.air_coordinator.apply_air_task_result", side_effect=apply_in_background) as apply:
            for _ in range(100):
                self.manager.record_changed.emit(record.task_id)
            self.wait(lambda: len(updates) == 1)
            self.assertEqual(apply.call_count, 1)
            self.assertNotEqual(worker_threads[0], threading.get_ident())
            for _ in range(5):
                self.manager.record_changed.emit(record.task_id)
            coordinator.reconcile(self.project)
            self.assertEqual(coordinator.pending_count, 0)
            self.assertEqual(apply.call_count, 1)
        coordinator.dispose()
        restarted = self.coordinator()
        recovered = []
        restarted.updated.connect(lambda *args: recovered.append(args))
        restarted.reconcile(self.project)
        self.wait(lambda: len(recovered) == 1)
        item = load_air_store(self.project)["languages"]["zh"]["items"]["trigger_2"]
        self.assertEqual(len(item["history"]), 1)
        self.assertEqual(recovered[0][1]["apply_summary"]["adopted"], [])

    def test_failed_adoption_retries_only_when_explicitly_reconciled(self):
        coordinator = self.coordinator()
        updates = []
        coordinator.updated.connect(lambda *args: updates.append(args))
        record, path = self.result()
        record.status = TaskStatus.INTERRUPTED
        content = path.read_bytes()
        path.write_bytes(b"temporarily changed fixture")
        self.manager.record_changed.emit(record.task_id)
        self.wait(lambda: len(updates) == 1)
        self.assertTrue(updates[0][3])
        self.assertIsNone(updates[0][1])
        path.write_bytes(content)
        self.manager.record_changed.emit(record.task_id)
        self.app.processEvents()
        self.assertEqual(coordinator.pending_count, 0)
        coordinator.reconcile(self.project)
        self.wait(lambda: len(updates) == 2)
        self.assertEqual(updates[-1][3], "")
        self.assertIsNotNone(load_air_store(self.project)["languages"]["zh"]["items"]["trigger_2"]["current_audio"])

    def test_frozen_request_and_result_are_not_changed_by_live_record_mutation(self):
        coordinator = self.coordinator()
        updates = []
        coordinator.updated.connect(lambda *args: updates.append(args))
        record, path = self.result()
        record.status = TaskStatus.SUCCEEDED
        self.manager.record_changed.emit(record.task_id)
        record.request.parameters["air_voicepack"]["items"][0]["text"] = "后来编辑"
        record.result_data["items"][0]["audio_path"] = str(self.root / "foreign.wav")
        self.wait(lambda: len(updates) == 1)
        self.assertEqual(updates[0][3], "")
        audio = load_air_store(self.project)["languages"]["zh"]["items"]["trigger_2"]["current_audio"]
        self.assertEqual(audio["audio_path"], str(path))
        self.assertNotEqual(audio["text"], "后来编辑")

    def edit(self, current, state, name):
        owner = {"project_id": "project1", "project_path": str(self.project), "speaker_id": current["speaker_id"],
                 "task_id": current["task_id"], "item_id": "trigger_2"}
        path = self.project / "speakers/speaker1/audio/generated/air/zh/edits" / name / "trigger_2.wav"
        edited = write_edit_wave(current["original_path"], state, path, owner)
        return apply_air_edit(self.project, "trigger_2", edited, state, expected_audio_id=current["audio_id"])

    def test_reopen_reconcile_keeps_user_edit_and_committed_undo(self):
        coordinator = self.coordinator()
        updates = []
        coordinator.updated.connect(lambda *args: updates.append(args))
        record, _ = self.result()
        record.status = TaskStatus.PARTIAL
        self.manager.record_changed.emit(record.task_id)
        self.wait(lambda: len(updates) == 1)
        original = updates[-1][1]["languages"]["zh"]["items"]["trigger_2"]["current_audio"]
        state = keep_selection(new_edit_state(original["original_path"]), 100, 8000)
        edited = self.edit(original, state, "kept")["languages"]["zh"]["items"]["trigger_2"]["current_audio"]
        undone_store = self.edit(edited, undo_edit(state), "undone")
        undone = copy.deepcopy(undone_store["languages"]["zh"]["items"]["trigger_2"]["current_audio"])
        self.assertEqual(undone["sha256"], original["sha256"])
        self.assertNotEqual(undone["audio_id"], original["audio_id"])
        coordinator.dispose()
        reopened = self.coordinator()
        results = []
        reopened.updated.connect(lambda *args: results.append(args))
        reopened.reconcile(self.project)
        self.wait(lambda: len(results) == 1)
        item = load_air_store(self.project)["languages"]["zh"]["items"]["trigger_2"]
        self.assertEqual(item["current_audio"], undone)
        self.assertEqual(len(item["history"]), 3)
        self.assertEqual(results[0][1]["apply_summary"]["adopted"], [])

    def test_running_regeneration_conflict_retains_edit_and_reports_trigger(self):
        coordinator = self.coordinator()
        updates = []
        coordinator.updated.connect(lambda *args: updates.append(args))
        first, _ = self.result()
        first.status = TaskStatus.PARTIAL
        self.manager.record_changed.emit(first.task_id)
        self.wait(lambda: len(updates) == 1)
        original = updates[-1][1]["languages"]["zh"]["items"]["trigger_2"]["current_audio"]
        second, _ = self.result("fixture2")
        state = keep_selection(new_edit_state(original["original_path"]), 100, 8000)
        edited = self.edit(original, state, "during_run")["languages"]["zh"]["items"]["trigger_2"]["current_audio"]
        second.status = TaskStatus.PARTIAL
        self.manager.record_changed.emit(second.task_id)
        self.wait(lambda: len(updates) == 2)
        item = updates[-1][1]["languages"]["zh"]["items"]["trigger_2"]
        self.assertEqual(item["current_audio"], edited)
        self.assertEqual(updates[-1][1]["apply_summary"]["conflicts"], ["trigger_2"])
        self.assertEqual(len(item["history"]), 3)

    def test_reopening_old_failure_does_not_restore_error_after_new_success(self):
        coordinator = self.coordinator()
        updates = []
        coordinator.updated.connect(lambda *args: updates.append(args))
        failure, _ = self.result("old_failure")
        failure.status = TaskStatus.FAILED
        failure.result_data["items"][0].update(status="failed", error="old failure")
        self.manager.record_changed.emit(failure.task_id)
        self.wait(lambda: len(updates) == 1)
        success, _ = self.result("new_success")
        success.status = TaskStatus.PARTIAL
        self.manager.record_changed.emit(success.task_id)
        self.wait(lambda: len(updates) == 2)
        current = copy.deepcopy(updates[-1][1]["languages"]["zh"]["items"]["trigger_2"]["current_audio"])
        self.assertEqual(updates[-1][1]["languages"]["zh"]["items"]["trigger_2"]["last_error"], "")
        coordinator.dispose()
        reopened = self.coordinator()
        results = []
        reopened.updated.connect(lambda *args: results.append(args))
        reopened.reconcile(self.project)
        self.wait(lambda: len(results) == 2)
        item = load_air_store(self.project)["languages"]["zh"]["items"]["trigger_2"]
        self.assertEqual(item["last_error"], "")
        self.assertEqual(item["current_audio"], current)

    def test_failed_and_cancelled_without_result_do_not_schedule_adoption(self):
        coordinator = self.coordinator()
        updates = []
        coordinator.updated.connect(lambda *args: updates.append(args))
        record, _ = self.result()
        for status, result in ((TaskStatus.FAILED, None), (TaskStatus.CANCELLED, {})):
            record.status, record.result_data = status, result
            self.manager.record_changed.emit(record.task_id)
            coordinator.reconcile(self.project)
            self.app.processEvents()
            self.assertEqual(coordinator.pending_count, 0)
        self.assertEqual(updates, [])


if __name__ == "__main__":
    unittest.main()
