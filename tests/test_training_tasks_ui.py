"""UI/task ownership tests; queued fixtures never execute a GSV script."""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from voicepack_ui.gsv_task_contract import EventKind, TaskEvent, TaskKind, TaskRequest, TaskStatus
from voicepack_ui.gsv_task_manager import TaskManager
from voicepack_ui.main_window import MainWindow
from voicepack_ui.project_store import ProjectDraft, ProjectStore


class TrainingTaskUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from tests.device_fixtures import install_fake_device_inventory
        install_fake_device_inventory(self)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = ProjectStore(self.root / "recent.json")
        self.project = self.store.create_project(ProjectDraft(category="air", name="UI task fixture",
            parent_dir=self.root / "projects", language="zh", speakers=["A", "B"]), layout_version=1)
        # Select the test worker at construction, before runtime routing is frozen.
        self.worker = self.root / "UI live test worker.py"
        self.manager = TaskManager(catalog_dir=self.root / "catalog",
                                   runtime_python=Path(sys.executable), worker_path=self.worker)
        # Test only UI integration and persisted queue ownership here; real
        # QProcess/Job Object execution is covered in test_gsv_task_manager.
        # The Qt signal is already connected to the original bound method.
        self.manager._pump_timer.blockSignals(True)
        for module in ("voicepack_ui.training_workspace", "voicepack_ui.main_window"):
            factory = patch(module + ".get_task_manager", return_value=self.manager)
            factory.start()
            self.addCleanup(factory.stop)
        self.home = MainWindow(animate=False, store=self.store)
        self.home.show()
        self.home._open_workspace(self.project)
        self.window = self.home.project_window
        self.ui = self.window.training
        self.addCleanup(self.cleanup_windows)
        self.app.processEvents()  # The initial inventory request is queued by open_project.
        self.assertTrue(self.device_coordinator.requests)

    def cleanup_windows(self):
        self.manager.shutdown()
        until = time.monotonic() + 5
        while self.manager.has_active() and time.monotonic() < until:
            self.tick(10)
        if self.home.project_window is not None:
            self.home.project_window.close()
        self.home.close()
        self.app.processEvents()

    def tick(self, milliseconds=30):
        until = time.monotonic() + milliseconds / 1000
        while time.monotonic() < until:
            time.sleep(.005)
            self.app.processEvents()

    def submit_queued(self):
        # Enable a button using a precheck result fixture, not a fake worker.
        self.ui._check_timer.stop()
        self.complete_checks({kind: {"ok": True, "errors": []} for kind in self.ui._buttons()})
        self.ui._submit_task("dataset_1a")
        return self.manager.get(self.ui._task_id)

    def complete_checks(self, results):
        # Match a current owned asynchronous read, rather than bypassing the
        # production owner/revision gate with a bare completion event.
        if self.ui._check_job:
            self.ui._check_job["cancelled"].set()
        generation = self.ui._check_generation
        self.ui._check_job = {"generation": generation, "consumer": generation,
            "payloads": {}, "results": {}, "cancelled": threading.Event()}
        self.ui._checks_finished(generation, results)

    def test_submission_freezes_speaker_and_parameters(self):
        self.ui.version_combo.setCurrentText("v4")
        self.app.processEvents()
        self.assertEqual(self.device_coordinator.requests[-1][0], "v4")
        self.ui.experiment_edit.setText("speaker_a_run")
        record = self.submit_queued()
        self.assertIsNotNone(record)
        snapshot = record.request_path.read_bytes()
        original_speaker = record.request.speaker_id
        self.ui.speaker_tabs.setCurrentIndex(1)
        self.ui.experiment_edit.setText("speaker_b_run")
        self.assertNotEqual(self.ui._speaker_id, original_speaker)
        self.assertEqual(record.request.parameters["experiment_name"], "speaker_a_run")
        self.assertEqual(record.request_path.read_bytes(), snapshot)
        self.assertEqual(self.ui.task_status.text(), "尚无任务")
        self.manager.task_event.emit(TaskEvent(EventKind.LOG, record.task_id, "owned by A"))
        self.ui._flush_logs()
        self.assertNotIn("owned by A", self.ui.task_log.toPlainText())
        self.ui.speaker_tabs.setCurrentIndex(0)
        self.assertEqual(self.ui._task_id, record.task_id)
        self.assertEqual(self.ui.task_status.text(), "排队")
        self.ui.cancel_action.click()
        self.assertEqual(record.status, TaskStatus.CANCELLED)

    def test_workspace_close_keeps_application_queue_and_reopen_restores_record(self):
        record = self.submit_queued()
        self.window.close()
        self.tick()
        self.assertIsNone(self.home.project_window)
        self.assertTrue(self.home.isVisible())
        self.assertEqual(record.status, TaskStatus.QUEUED)
        self.assertTrue(self.home.task_open_button.isVisible())
        self.home.task_open_button.click()
        self.assertEqual(self.home.project_window.training._task_id, record.task_id)
        self.assertEqual(self.home.project_window.training.task_status.text(), "排队")

    def test_real_idle_gates_do_not_offer_training_without_verified_data(self):
        self.tick(350)
        self.assertFalse(self.ui.format_all_action.isEnabled())
        self.assertFalse(self.ui.sovits_action.isEnabled())
        self.assertFalse(self.ui.gpt_action.isEnabled())
        self.assertEqual(self.ui.task_status.text(), "尚无任务")
        self.assertEqual(self.ui.task_log.toPlainText(), "")
        self.assertFalse(self.ui.cancel_action.isEnabled())

    def test_fresh_formatting_ignores_old_dataset_but_later_stages_keep_it(self):
        self.ui.dataset_combo.addItem("Selected dataset fixture", "old-dataset")
        self.ui.dataset_combo.setCurrentIndex(1)
        for kind in ("dataset_1a", "dataset_all"):
            self.assertEqual(self.ui._payload(kind)["dataset_id"], "")
        for kind in ("dataset_1b", "dataset_1c", "sovits_train", "gpt_train"):
            self.assertEqual(self.ui._payload(kind)["dataset_id"], "old-dataset")

    def test_resume_uses_current_epoch_goal_and_original_dataset_snapshot(self):
        self.ui.version_combo.setCurrentText("v4")
        self.app.processEvents()
        self.assertEqual(self.device_coordinator.requests[-1][0], "v4")
        payload = self.ui._payload("sovits_train")
        request = TaskRequest(TaskKind.SOVITS_TRAIN, payload["project_id"], self.project,
            self.ui._speaker_id, "v4", payload["inputs"], payload["parameters"], dataset_id="frozen-dataset")
        original = self.manager.submit(request)
        self.manager.cancel(original)
        self.ui._refresh_tasks()
        self.ui.sovits_epochs.setValue(5)
        self.ui.experiment_edit.setText("edited_after_original_task")
        self.ui._restart_task(True)
        resumed = self.manager.get(self.ui._task_id)
        self.assertNotEqual(resumed.task_id, original)
        self.assertEqual(resumed.request.parameters["sovits_epochs"], 5)
        self.assertEqual(resumed.request.parameters["experiment_name"], request.parameters["experiment_name"])
        self.assertEqual(resumed.request.dataset_id, "frozen-dataset")
        self.assertEqual(resumed.request.resume_from, self.manager.get(original).task_dir)

    def test_text_stage_can_join_selected_hubert_only_dataset_and_completed_stage_is_gated(self):
        identifier = "hubert-first"
        directory = (self.project / "speakers" / self.ui._speaker_id / "dataset" /
                     "gsv" / self.ui._active_version / identifier)
        directory.mkdir(parents=True)
        (directory / "manifest.json").write_text(json.dumps({"stages": {"1b": {"validated": True}}}), encoding="utf-8")
        self.ui.dataset_combo.addItem("HuBERT first fixture", identifier)
        self.ui.dataset_combo.setCurrentIndex(1)
        self.assertEqual(self.ui._payload("dataset_1a")["dataset_id"], identifier)
        self.assertEqual(self.ui._payload("dataset_all")["dataset_id"], "")
        self.ui._check_timer.stop()
        self.complete_checks(
            {"dataset_1b": {"ok": True, "resolved": {"dataset_manifest": {"stages": {"1b": {"validated": True}}}}}})
        self.assertFalse(self.ui.format_actions[1].isEnabled())
        self.assertIn("已完成", self.ui.format_actions[1].toolTip())

    def test_log_view_is_bounded_and_cancelled_task_can_retry(self):
        record = self.submit_queued()
        for index in range(1200):
            self.manager.task_event.emit(TaskEvent(EventKind.LOG, record.task_id, f"test log {index}"))
        self.ui._flush_logs()
        self.assertLessEqual(self.ui.task_log.document().blockCount(), 1000)
        self.assertIn("test log 1199", self.ui.task_log.toPlainText())
        self.ui.cancel_action.click()
        self.ui.retry_action.click()
        retry = self.manager.get(self.ui._task_id)
        self.assertNotEqual(retry.task_id, record.task_id)
        self.assertEqual(retry.retry_of, record.task_id)

    def test_smaller_window_keeps_task_panel_inside_content(self):
        for width, height in ((960, 640), (1280, 800), (1600, 960)):
            self.window.resize(width, height)
            self.app.processEvents()
            self.assertEqual((self.window.width(), self.window.height()), (width, height))
            panel = self.ui.task_panel
            top = panel.mapTo(self.window, panel.rect().topLeft())
            bottom = panel.mapTo(self.window, panel.rect().bottomRight())
            self.assertGreaterEqual(top.y(), 0)
            self.assertLess(bottom.y(), self.window.height())
            y = top.y()
            self.ui.workflow_scroll.verticalScrollBar().setValue(1000)
            self.app.processEvents()
            self.assertEqual(panel.mapTo(self.window, panel.rect().topLeft()).y(), y)

    def test_live_lightweight_worker_survives_workspace_close_and_speaker_switch(self):
        # A real test-only process exercises the UI lifecycle; it cannot call GSV.
        from tests.test_gsv_task_manager import WORKER_SOURCE, process_alive
        self.worker.write_text(WORKER_SOURCE, encoding="utf-8")
        self.manager._pump_timer.blockSignals(False)
        self.manager.cancel_grace_ms = 100
        paths = {name: str(self.root / name) for name in ("started", "child_pid", "child_done", "output")}
        request = TaskRequest(TaskKind.DATASET_1A, self.ui.document["project_id"], self.project,
            self.ui._speaker_id, self.ui._active_version, {}, {**paths, "mode": "child_hold"})
        task_id = self.manager.submit(request)
        until = time.monotonic() + 5
        # The worker creates child_pid before its STARTED JSON event is parsed.
        # Wait for both observable conditions within the original deadline;
        # file presence alone races the asynchronous QProcess event loop.
        while (not Path(paths["child_pid"]).exists() or self.manager.get(task_id).status != TaskStatus.RUNNING) and time.monotonic() < until:
            self.tick(10)
        self.assertTrue(Path(paths["child_pid"]).exists())
        record = self.manager.get(task_id)
        self.assertEqual(record.status, TaskStatus.RUNNING)
        frozen = record.request_path.read_bytes()
        child_pid = int(Path(paths["child_pid"]).read_text())
        self.ui.speaker_tabs.setCurrentIndex(1)
        self.ui.experiment_edit.setText("other_speaker_edits")
        self.assertEqual(self.ui.task_status.text(), "尚无任务")
        self.window.close()
        self.tick(60)
        self.assertTrue(self.home.isVisible())
        self.assertEqual(record.status, TaskStatus.RUNNING)
        self.assertTrue(process_alive(child_pid))
        self.home.task_open_button.click()
        ui = self.home.project_window.training
        self.assertEqual(ui._task_id, task_id)
        self.assertEqual(ui.task_status.text(), "运行中")
        self.assertEqual(record.request_path.read_bytes(), frozen)
        ui.cancel_action.click()
        until = time.monotonic() + 5
        while record.status != TaskStatus.CANCELLED and time.monotonic() < until:
            self.tick(10)
        self.assertEqual(record.status, TaskStatus.CANCELLED)
        self.assertFalse(process_alive(child_pid))


if __name__ == "__main__":
    unittest.main()
