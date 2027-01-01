"""No-GSV checks for project training drafts and workspace controls."""

from __future__ import annotations

import json
import copy
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtTest import QSignalSpy, QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from voicepack_ui.project_store import ProjectDraft, ProjectStore  # noqa: E402
from voicepack_ui.project_workspace import ProjectWorkspaceWindow  # noqa: E402
from voicepack_ui.training_drafts import (DRAFT_FILE, DraftError, TrainingDraftStore, V5TrainingDraftStore,
                                        default_profile, inspect_list)  # noqa: E402
from voicepack_backend.tool_paths import LEGACY_GSV_ROOT, get_tool_paths, override_tool_paths  # noqa: E402
from voicepack_ui.gsv_task_contract import TaskKind, TaskRequest, TaskStatus  # noqa: E402


class TrainingWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        from tests.device_fixtures import install_fake_device_inventory
        install_fake_device_inventory(self)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        paths = override_tool_paths(self.root / "app")
        paths.__enter__()
        self.addCleanup(paths.__exit__, None, None, None)
        settings = patch("voicepack_ui.asr_controls.shared_settings_path", return_value=self.root / "shared_models.json")
        settings.start()
        self.addCleanup(settings.stop)
        self.store = ProjectStore(self.root / "appdata" / "recent.json")

    def project(self, speakers: list[str]) -> Path:
        return self.store.create_project(ProjectDraft(
            category="air", name="训练测试", parent_dir=self.root / "projects",
            language="jp", speakers=speakers,
        ), layout_version=1)

    def window(self, project: Path) -> ProjectWorkspaceWindow:
        window = ProjectWorkspaceWindow(self.store, animate=False)
        window.show()
        self.app.processEvents()
        self.assertTrue(window.open_project(project))
        self.assertIs(window.pages.currentWidget(), window.training)
        self.addCleanup(window.close)
        self.app.processEvents()  # Run the deferred inventory request for this project.
        self.assertTrue(self.device_coordinator.requests)
        return window

    def test_audio_page_cleanup_failure_keeps_window_open_and_can_retry(self) -> None:
        window = self.window(self.project(["甲"]))
        ui = window.training
        with patch.object(ui.audio_workspace, "shutdown", return_value=False):
            self.assertFalse(window.close())
            self.assertTrue(window.isVisible())
            self.assertFalse(ui._closed, "尚未排空页面作业时不能进入已关闭状态")
        self.assertTrue(window.close())
        self.assertFalse(window.isVisible())

    def test_training_partial_checks_unlock_each_button_without_waiting_for_other_checks(self) -> None:
        ui = self.window(self.project(["甲"])).training
        ui._check_timer.stop()
        ready = {"ok": True, "errors": []}
        with patch("voicepack_ui.training_workspace.QThreadPool.globalInstance") as pools, \
                patch.object(ui.task_manager, "records", return_value=[]):
            ui._check_inputs()
            generation = pools.return_value.start.call_args.args[0].generation
            self.assertFalse(ui.sovits_action.isEnabled())
            self.assertFalse(ui.gpt_action.isEnabled())
            ui._checks.checked.emit(generation, "sovits_train", ready)
            self.assertTrue(ui.sovits_action.isEnabled())
            self.assertFalse(ui.gpt_action.isEnabled())
            self.assertIn("GPT：正在检查", ui.training_readiness.text())
            ui._checks.checked.emit(generation, "gpt_train", ready)
            self.assertTrue(ui.sovits_action.isEnabled())
            self.assertTrue(ui.gpt_action.isEnabled())
            self.assertFalse(ui.format_all_action.isEnabled())
            self.assertNotIn("_asr", ui._check_results)

    def test_changed_input_rejects_previous_partial_and_completed_readiness(self) -> None:
        ui = self.window(self.project(["甲"])).training
        ui._check_timer.stop()
        ready = {"ok": True, "errors": []}
        with patch("voicepack_ui.training_workspace.QThreadPool.globalInstance") as pools:
            ui._check_inputs()
            generation = pools.return_value.start.call_args.args[0].generation
            ui._checks.checked.emit(generation, "sovits_train", ready)
            self.assertTrue(ui.sovits_action.isEnabled())
            ui.experiment_edit.setText("new_input_revision")
            ui._check_timer.stop()
            self.assertEqual(ui._check_results, {})
            ui._checks.checked.emit(generation, "gpt_train", ready)
            ui._checks.completed.emit(generation, {"sovits_train": ready, "gpt_train": ready})
            self.assertEqual(ui._check_results, {})
            self.assertFalse(ui.sovits_action.isEnabled())
            self.assertFalse(ui.gpt_action.isEnabled())

    def test_project_switch_rejects_previous_project_check_results(self) -> None:
        ui = self.window(self.project(["甲"])).training
        other = self.store.create_project(ProjectDraft(category="air", name="第二项目",
            parent_dir=self.root / "projects", language="jp", speakers=["乙"]), layout_version=1)
        ui._check_timer.stop()
        with patch("voicepack_ui.training_workspace.QThreadPool.globalInstance") as pools:
            ui._check_inputs()
            generation = pools.return_value.start.call_args.args[0].generation
            ui.set_project(other, self.store.load_project(other))
            ui._check_timer.stop()
            ready = {"ok": True, "errors": []}
            ui._checks.checked.emit(generation, "sovits_train", ready)
            ui._checks.completed.emit(generation, {"sovits_train": ready, "gpt_train": ready,
                                                 "_annotation": (True, "previous project annotation")})
            self.assertEqual(ui.project_dir, other)
            self.assertEqual(ui._check_results, {})
            self.assertFalse(ui.sovits_action.isEnabled())
            self.assertFalse(ui.gpt_action.isEnabled())
            self.assertNotEqual(ui.annotation_status.text(), "previous project annotation")

    def test_same_input_check_is_shared_with_new_generation_without_starting_another_job(self) -> None:
        ui = self.window(self.project(["甲"])).training
        ui._check_timer.stop()
        ready = {"ok": True, "errors": []}
        with patch("voicepack_ui.training_workspace.QThreadPool.globalInstance") as pools:
            ui._check_inputs()
            owner = pools.return_value.start.call_args.args[0].generation
            ui._checks.checked.emit(owner, "sovits_train", ready)
            ui._schedule_check()
            ui._check_timer.stop()
            self.assertFalse(ui.sovits_action.isEnabled())
            ui._check_inputs()
            self.assertEqual(pools.return_value.start.call_count, 1)
            self.assertTrue(ui.sovits_action.isEnabled())
            ui._checks.completed.emit(owner, {"sovits_train": ready, "gpt_train": ready})
            self.assertTrue(ui.sovits_action.isEnabled())
            self.assertTrue(ui.gpt_action.isEnabled())
            self.assertIsNone(ui._check_job)

    def test_changed_inputs_cancel_old_check_and_start_only_latest_pending_payload(self) -> None:
        ui = self.window(self.project(["甲"])).training
        ui._check_timer.stop()
        with patch("voicepack_ui.training_workspace.QThreadPool.globalInstance") as pools:
            ui._check_inputs()
            original = pools.return_value.start.call_args.args[0]
            for name in ("intermediate_revision", "latest_revision"):
                ui.experiment_edit.setText(name)
                ui._check_timer.stop()
                ui._check_inputs()
            self.assertTrue(original.cancelled.is_set())
            self.assertEqual(pools.return_value.start.call_count, 1)
            ui._checks.completed.emit(original.generation - 1, {})
            self.assertEqual(pools.return_value.start.call_count, 1)
            ui._checks.completed.emit(original.generation, {})
            self.assertEqual(pools.return_value.start.call_count, 2)
            latest = pools.return_value.start.call_args.args[0]
            self.assertEqual(latest.generation, ui._check_generation)
            self.assertTrue(all(payload["parameters"]["experiment_name"] == "latest_revision"
                                for kind, payload in latest.payloads.items() if kind != "_asr"))
            ready = {"ok": True, "errors": []}
            ui._checks.checked.emit(original.generation, "gpt_train", ready)
            ui._checks.completed.emit(original.generation, {"gpt_train": ready})
            self.assertIsNotNone(ui._check_job)
            self.assertFalse(ui.gpt_action.isEnabled())
            ui._checks.completed.emit(latest.generation, {"gpt_train": ready})
            self.assertTrue(ui.gpt_action.isEnabled())

    def test_repeated_terminal_formatting_event_schedules_readiness_once(self) -> None:
        project = self.project(["甲"])
        ui = self.window(project).training
        request = TaskRequest(TaskKind.DATASET_ALL, ui.document["project_id"], project,
            ui._speaker_id, ui._active_version, {}, {})
        record = SimpleNamespace(request=request, status=TaskStatus.SUCCEEDED,
                                 result_data={"dataset_id": "fixture_dataset"})
        with patch.object(ui.task_manager, "get", return_value=record), \
                patch.object(ui, "_refresh_tasks"), patch.object(ui, "_refresh_datasets") as datasets, \
                patch.object(ui, "_schedule_check") as schedule:
            ui._task_changed("finished_formatting_fixture")
            ui._task_changed("finished_formatting_fixture")
            schedule.assert_called_once_with()
            datasets.assert_called_once_with("fixture_dataset")

    def test_unchanged_device_inventory_does_not_restart_dataset_checks(self) -> None:
        ui = self.window(self.project(["甲"])).training
        ui._check_timer.stop()
        ui._last_device_check = None
        with patch.object(ui, "_schedule_check") as schedule:
            ui._device_changed()
            schedule.assert_called_once_with()
            inventory = copy.deepcopy(ui.device_controls.inventory)
            inventory["devices"][0]["free_bytes"] = 1024
            ui.device_controls.apply_inventory(inventory)
            self.assertEqual(schedule.call_count, 1)
            ui.device_controls.apply_inventory(inventory)
            self.assertEqual(schedule.call_count, 1)
            self.assertIn("SoVITS 4／GPT 8", ui.batch_hint.text())

    def test_auto_batch_hint_tracks_selected_total_vram_and_preserves_auto_and_manual_inputs(self) -> None:
        ui = self.window(self.project(["甲"])).training
        self.assertIn("SoVITS 4／GPT 8", ui.batch_hint.text())
        self.assertEqual((ui.sovits_batch.value(), ui.gpt_batch.value()), (0, 0))
        self.assertIsNone(ui._payload("sovits_train")["parameters"]["batch_sovits"])
        self.assertIsNone(ui._payload("gpt_train")["parameters"]["batch_gpt"])
        inventory = copy.deepcopy(ui.device_controls.inventory)
        second = copy.deepcopy(inventory["devices"][0])
        second.update(index=2, device_id="GPU-fixture-16", total_bytes=16 * 1024 ** 3,
                      free_bytes=15 * 1024 ** 3)
        inventory["devices"].append(second)
        inventory.update(device_count=2, fingerprint="two-fixture-cards")
        ui.device_controls.apply_inventory(inventory)
        ui.device_controls.cuda_combo.setCurrentIndex(1)
        ui.sovits_batch.setValue(7)
        ui.gpt_batch.setValue(9)
        for free in (0, 31 * 1024 ** 3):
            inventory["devices"][0]["free_bytes"] = free
            ui.device_controls.apply_inventory(inventory)
            self.assertIn("SoVITS 4／GPT 8", ui.batch_hint.text())
            self.assertEqual((ui.sovits_batch.value(), ui.gpt_batch.value()), (7, 9))
        ui.device_controls.cuda_combo.setCurrentIndex(2)
        self.assertIn("SoVITS 2／GPT 4", ui.batch_hint.text())
        self.assertEqual(ui._payload("sovits_train")["parameters"]["batch_sovits"], 7)
        self.assertEqual(ui._payload("gpt_train")["parameters"]["batch_gpt"], 9)
        ui.sovits_batch.setValue(0)
        ui.gpt_batch.setValue(0)
        ui.device_controls.cuda_combo.setCurrentIndex(1)
        self.assertIn("SoVITS 4／GPT 8", ui.batch_hint.text())
        self.assertIsNone(ui._payload("sovits_train")["parameters"]["batch_sovits"])
        self.assertIsNone(ui._payload("gpt_train")["parameters"]["batch_gpt"])
        ui._check_timer.stop()

    def test_auto_batch_real_5090_capacity_hint_preserves_measured_total_and_manual_values(self) -> None:
        ui = self.window(self.project(["甲"])).training
        ui.sovits_batch.setValue(6)
        ui.gpt_batch.setValue(6)
        inventory = copy.deepcopy(ui.device_controls.inventory)
        inventory["devices"][0]["total_bytes"] = 34162016256
        ui.device_controls.apply_inventory(inventory)
        self.assertIn("SoVITS 4／GPT 8", ui.batch_hint.text())
        self.assertIn("31.82 GiB", ui.batch_hint.text())
        self.assertIn("按32 GiB档", ui.batch_hint.text())
        self.assertEqual(ui.device_controls.inventory["devices"][0]["total_bytes"], 34162016256)
        self.assertEqual((ui.sovits_batch.value(), ui.gpt_batch.value()), (6, 6))
        self.assertIn("256 MiB", ui.batch_hint.toolTip())
        ui._check_timer.stop()

    def test_history_synthesis_retry_cannot_restart_multiple_items(self) -> None:
        project = self.project(["甲"])
        window = self.window(project)
        ui = window.training
        request = TaskRequest(TaskKind.INFERENCE, ui.document['project_id'], project,
            ui._speaker_id, 'v5turbo', {}, {'items': [
                {'item_id': 'a', 'text': '第一条'}, {'item_id': 'b', 'text': '第二条'}]})
        record = SimpleNamespace(task_id='history', request=request, status=TaskStatus.FAILED,
            result_data={}, outputs=[], error='', stage='', progress=None,
            task_dir=project / 'history', log_path=project / 'missing.log')
        ui.task_selector.blockSignals(True)
        ui.task_selector.clear()
        ui.task_selector.addItem('历史合成', 'history')
        ui.task_selector.setCurrentIndex(0)
        ui.task_selector.blockSignals(False)
        with patch.object(ui.task_manager, 'get', return_value=record), \
                patch.object(ui.task_manager, 'can_resume', return_value=False), \
                patch.object(ui.task_manager, 'retry', return_value='single_retry') as retry, \
                patch.object(ui, '_refresh_tasks'), patch.object(QMessageBox, 'warning') as warning:
            ui._select_task()
            self.assertFalse(ui.retry_action.isEnabled())
            self.assertEqual(ui._task_id, 'history')
            ui._restart_task(False)
            retry.assert_not_called()
            self.assertIn('逐条', warning.call_args.args[2])
            record.request = TaskRequest(TaskKind.INFERENCE, request.project_id, project,
                ui._speaker_id, 'v5turbo', {}, {'items': [{'item_id': 'a', 'text': '第一条'}]})
            ui._select_task()
            self.assertTrue(ui.retry_action.isEnabled())
            ui._restart_task(False)
            retry.assert_called_once_with('history')

    def test_gpt_precision_is_explicit_per_version_speaker_and_frozen_request(self) -> None:
        project = self.project(["甲", "乙"])
        window = self.window(project)
        ui = window.training
        ui.version_combo.setCurrentText("v4")
        self.assertEqual(ui.gpt_precision.currentData(), "16-mixed")
        ui.gpt_precision.setCurrentIndex(ui.gpt_precision.findData("bf16-mixed"))
        frozen = copy.deepcopy(ui._payload("gpt_train"))
        self.assertEqual(frozen["parameters"]["gpt_precision"], "bf16-mixed")
        self.assertIsNone(frozen["parameters"]["batch_gpt"])
        self.assertEqual(frozen["parameters"]["gpt_epochs"], 15)
        self.assertTrue(ui.dirty)
        ui.version_combo.setCurrentText("v5turbo")
        self.assertEqual(ui.gpt_precision.currentData(), "16-mixed")
        ui.gpt_precision.setCurrentIndex(ui.gpt_precision.findData("32"))
        self.assertEqual(ui._payload("gpt_train")["parameters"]["gpt_precision"], "32")
        ui.speaker_tabs.setCurrentIndex(1)
        ui.version_combo.setCurrentText("v4")
        self.assertEqual(ui.gpt_precision.currentData(), "16-mixed")
        ui.gpt_precision.setCurrentIndex(ui.gpt_precision.findData("32-true"))
        ui.speaker_tabs.setCurrentIndex(0)
        self.assertEqual(ui.version_combo.currentText(), "v5turbo")
        self.assertEqual(ui.gpt_precision.currentData(), "32")
        ui.version_combo.setCurrentText("v4")
        self.assertEqual(ui.gpt_precision.currentData(), "bf16-mixed")
        self.assertTrue(ui.save_current())
        self.assertEqual(frozen["parameters"]["gpt_precision"], "bf16-mixed")
        window.close()
        again = self.window(project).training
        self.assertEqual(again.gpt_precision.currentData(), "bf16-mixed")
        again.version_combo.setCurrentText("v5turbo")
        self.assertEqual(again.gpt_precision.currentData(), "32")
        again.speaker_tabs.setCurrentIndex(1)
        self.assertEqual(again.gpt_precision.currentData(), "32-true")

    def test_missing_legacy_gpt_precision_remains_fp16_and_bad_value_does_not_save(self) -> None:
        project = self.project(["甲"])
        config = self.store.load_project(project)
        drafts = TrainingDraftStore(project, config)
        document = drafts.load()
        identifier = config["speakers"][0]["id"]
        profile = default_profile("v4")
        profile.pop("gpt_precision", None)
        document["speakers"][identifier].update(selected_version="v4", profiles={"v4": profile})
        drafts.save(document)
        before = drafts.path.read_bytes()
        self.assertNotIn("gpt_precision", drafts.load()["speakers"][identifier]["profiles"]["v4"])
        self.assertEqual(self.window(project).training.gpt_precision.currentData(), "16-mixed")
        document["speakers"][identifier]["profiles"]["v4"]["gpt_precision"] = "auto-bf16"
        with self.assertRaisesRegex(DraftError, "GPT训练精度无效"):
            drafts.save(document)
        self.assertEqual(drafts.path.read_bytes(), before)
        # V5 uses its existing side document and the same validation rule.
        v5 = V5TrainingDraftStore(project, config, document["project_id"])
        baseline = v5.load()
        edited = copy.deepcopy(baseline)
        edited["speakers"][identifier]["profiles"] = {"v5turbo": {"gpt_precision": "auto-bf16"}}
        with self.assertRaisesRegex(DraftError, "GPT训练精度无效"):
            v5.merge_save(edited, baseline)
        self.assertFalse(v5.path.exists())

    def test_missing_legacy_precision_with_is_half_false_stays_fp32_after_save_and_submit(self) -> None:
        from voicepack_backend.configuration import build_training_config, task_precision
        project = self.project(["甲"])
        config = self.store.load_project(project)
        drafts = TrainingDraftStore(project, config)
        document = drafts.load()
        identifier = config["speakers"][0]["id"]
        profile = default_profile("v4")
        profile.update(is_half=False)
        document["speakers"][identifier].update(selected_version="v4", profiles={"v4": profile})
        drafts.save(document)
        ui = self.window(project).training
        self.assertEqual(ui.gpt_precision.currentData(), "32")
        self.assertTrue(ui.save_current())
        payload = ui._payload("gpt_train")
        self.assertIs(payload["parameters"]["is_half"], False)
        self.assertEqual(payload["parameters"]["gpt_precision"], "32")
        precision = task_precision(payload, {"mode": "cuda"}, {"train": {"precision": "16-mixed"}})
        self.assertEqual(precision["effective_training_precision"], "32")
        effective = build_training_config(payload,
            {"dataset_dir": str(self.root / "formatted"), "model_dir": str(self.root / "models"),
             "pretrained_gpt": "gpt-base", "resolved_device": {"mode": "cuda", **precision}},
            {"is_half": False}, {"train": {"precision": "16-mixed"}})
        self.assertEqual(effective["train"]["precision"], "32")
        saved = drafts.load()["speakers"][identifier]["profiles"]["v4"]
        self.assertEqual(saved["gpt_precision"], "32")
        self.assertIs(saved["is_half"], False)

    def test_v4_fp16_new_training_defaults_to_return_without_saving_or_submitting(self) -> None:
        ui = self.window(self.project(["甲"])).training
        ui.version_combo.setCurrentText("v4")
        ui.gpt_action.setEnabled(True)
        before = copy.deepcopy(ui.document)
        seen = []

        def back(dialog):
            seen.append(dialog.text())
            self.assertEqual(dialog.defaultButton().text(), "返回改精度")
            self.assertEqual(dialog.escapeButton().text(), "返回改精度")
            dialog.defaultButton().click()
            return 0

        with patch.object(ui.device_controls, "effective_cpu", return_value=False), \
                patch.object(ui, "save_current") as save, \
                patch.object(ui.task_manager, "submit") as submit, \
                patch.object(QMessageBox, "exec", new=back):
            ui._submit_task("gpt_train")
        self.assertEqual(len(seen), 1)
        save.assert_not_called()
        submit.assert_not_called()
        self.assertEqual(ui.document, before)
        self.assertEqual(ui.gpt_precision.currentData(), "16-mixed")
        self.assertIn("V4 FP16", ui.gpt_precision_hint.text())

    def test_v4_explicit_fp16_and_other_precision_cpu_routes_keep_frozen_choice(self) -> None:
        ui = self.window(self.project(["甲"])).training
        for version, precision, cpu, prompt in (
                ("v4", "16-mixed", False, True), ("v4", "bf16-mixed", False, False),
                ("v4", "32", False, False), ("v4", "32-true", False, False),
                ("v4", "16-mixed", True, False), ("v5turbo", "16-mixed", False, False)):
            with self.subTest(version=version, precision=precision, cpu=cpu):
                ui.version_combo.setCurrentText(version)
                ui.gpt_precision.setCurrentIndex(ui.gpt_precision.findData(precision))
                ui.gpt_action.setEnabled(True)
                seen = []

                def proceed(dialog):
                    seen.append(dialog.text())
                    self.assertEqual(dialog.defaultButton().text(), "返回改精度")
                    next(button for button in dialog.buttons() if button.text() == "仍用FP16").click()
                    return 0

                with patch.object(ui.device_controls, "effective_cpu", return_value=cpu), \
                        patch.object(ui.device_controls, "gate_reason", return_value=""), \
                        patch.object(ui, "save_current", return_value=True), \
                        patch.object(ui, "_refresh_tasks"), patch.object(ui, "_schedule_check"), \
                        patch.object(ui.task_manager, "submit", return_value="fixture-only") as submit, \
                        patch.object(QMessageBox, "exec", new=proceed):
                    ui._submit_task("gpt_train")
                self.assertEqual(len(seen), int(prompt))
                submit.assert_called_once()
                frozen = submit.call_args.args[0]
                self.assertEqual(frozen.parameters["gpt_precision"], precision)
                self.assertEqual(ui.gpt_precision.currentData(), precision)
                if cpu:
                    from voicepack_backend.configuration import task_precision
                    self.assertEqual(task_precision(frozen.to_dict(), {"mode": "cpu"})["effective_training_precision"], "32")

    def test_v4_fp16_history_retry_warns_about_original_snapshot_not_current_form(self) -> None:
        project = self.project(["甲"])
        ui = self.window(project).training
        ui.version_combo.setCurrentText("v4")
        ui.gpt_precision.setCurrentIndex(ui.gpt_precision.findData("bf16-mixed"))
        request = TaskRequest(TaskKind.GPT_TRAIN, ui.document["project_id"], project,
            ui._speaker_id, "v4", {}, {"gpt_precision": "16-mixed", "device": "cuda:0"},
            device_selection={"mode": "auto"})
        record = SimpleNamespace(task_id="history-fp16", request=request, status=TaskStatus.FAILED,
            result_data={}, outputs=[], error="zero updates", stage="gpt_train", progress=None,
            task_dir=project / "history", log_path=project / "missing.log")
        ui.task_selector.blockSignals(True)
        ui.task_selector.addItem("原FP16失败", record.task_id)
        ui.task_selector.setCurrentIndex(ui.task_selector.findData(record.task_id))
        ui.task_selector.blockSignals(False)
        choices = ["返回改精度", "仍用FP16"]

        def choose(dialog):
            self.assertIn("原FP16参数快照", dialog.informativeText())
            self.assertEqual(dialog.defaultButton().text(), "返回改精度")
            text = choices.pop(0)
            next(button for button in dialog.buttons() if button.text() == text).click()
            return 0

        with patch.object(ui.task_manager, "get", return_value=record), \
                patch.object(ui.task_manager, "can_resume", return_value=False), \
                patch.object(ui.task_manager, "retry", return_value="new-retry") as retry, \
                patch.object(ui, "_refresh_tasks"), \
                patch.object(ui.device_controls, "effective_cpu", return_value=True), \
                patch.object(QMessageBox, "exec", new=choose):
            ui._select_task()
            self.assertIn("16-mixed", ui.retry_action.toolTip())
            ui._restart_task(False)
            retry.assert_not_called()
            ui._restart_task(False)
            retry.assert_called_once_with(record.task_id)
        self.assertEqual(request.parameters["gpt_precision"], "16-mixed")
        self.assertEqual(ui.gpt_precision.currentData(), "bf16-mixed")

    def test_single_speaker_existing_list_and_restart(self) -> None:
        project = self.project(["甲"])
        config_before = (project / "project.json").read_bytes()
        audio = self.root / "audio"
        audio.mkdir()
        (audio / "a.wav").write_bytes(b"not decoded in this phase")
        annotation = self.root / "ready.list"
        annotation.write_text("a.wav|甲|JP|测试\n", encoding="utf-8")
        self.assertTrue(inspect_list(str(annotation), str(audio))[0])
        annotation.write_text(f"{audio / 'a.wav'}|甲|JP|测试\n", encoding="utf-8")
        self.assertTrue(inspect_list(str(annotation), "")[0])
        annotation.write_text("a.wav|甲|JP|测试\n", encoding="utf-8")
        window = self.window(project)
        ui = window.training
        ui.audio_edit.setText(str(audio))
        ui.list_edit.setText(str(annotation))
        ui.inspect_button.click()
        for _ in range(100):
            if ui.annotation_ready.isEnabled():
                break
            time.sleep(.02)
            self.app.processEvents()
        self.assertTrue(ui.annotation_ready.isEnabled())
        ui.annotation_ready.setChecked(True)
        ui.version_combo.setCurrentText("v4")
        self.assertTrue(ui.sovits_lora.isVisible())
        self.assertFalse(ui.sovits_lr.isVisible())
        ui.sovits_lora.setCurrentText("64")
        ui.sovits_epochs.setValue(3)
        ui.gpt_epochs.setValue(17)
        ui.version_combo.setCurrentText("v2ProPlus")
        self.assertFalse(ui.sovits_lora.isVisible())
        ui.version_combo.setCurrentText("v4")
        self.assertEqual(ui.sovits_lora.currentText(), "64")
        self.assertTrue(ui.save_current())
        self.assertTrue((project / DRAFT_FILE).is_file())
        self.assertEqual((project / "project.json").read_bytes(), config_before)
        window.close()

        again = self.window(project)
        other = again.training
        for _ in range(20):
            time.sleep(.02)
            self.app.processEvents()
        self.assertEqual(other.audio_edit.text(), str(audio))
        self.assertTrue(other.annotation_ready.isChecked())
        self.assertEqual(other.version_combo.currentText(), "v4")
        self.assertEqual(other.sovits_lora.currentText(), "64")
        self.assertEqual(other.gpt_epochs.value(), 17)
        self.assertEqual(other.task_status.text(), "尚无任务")
        self.assertEqual(other.task_log.toPlainText(), "")
        self.assertFalse(other.cancel_action.isEnabled())
        self.assertFalse(other.sovits_action.isEnabled())
        # No completed dataset exists, so training and semantic extraction are
        # blocked even if an individual stage passes its structural precheck.
        self.assertFalse(other.format_actions[2].isEnabled())

    def test_multi_speaker_isolation_and_navigation(self) -> None:
        project = self.project(["甲", "乙"])
        window = self.window(project)
        ui = window.training
        self.assertEqual(ui.speaker_tabs.count(), 2)
        ui.experiment_edit.setText("speaker_a")
        ui.sovits_epochs.setValue(9)
        ui.speaker_tabs.setCurrentIndex(1)
        self.assertTrue((project / DRAFT_FILE).exists())
        self.assertNotEqual(ui.experiment_edit.text(), "speaker_a")
        ui.experiment_edit.setText("speaker_b")
        ui.version_combo.setCurrentText("v4")
        ui.speaker_tabs.setCurrentIndex(0)
        self.assertEqual(ui.experiment_edit.text(), "speaker_a")
        self.assertEqual(ui.version_combo.currentText(), "v2ProPlus")
        self.assertEqual(ui.sovits_epochs.value(), 9)
        window.show_overview()
        self.assertIs(window.pages.currentWidget(), window.overview)
        window.show_training()
        self.assertIs(window.pages.currentWidget(), ui)
        document = json.loads((project / DRAFT_FILE).read_text(encoding="utf-8"))
        ids = [speaker["id"] for speaker in self.store.load_project(project)["speakers"]]
        self.assertNotEqual(document["speakers"][ids[0]]["experiment_name"],
                            document["speakers"][ids[1]]["experiment_name"])

    def test_failed_save_preserves_input_and_scroll_panel(self) -> None:
        project = self.project(["甲"])
        window = self.window(project)
        ui = window.training
        ui.experiment_edit.setText("edited")
        with patch.object(TrainingDraftStore, "save", side_effect=OSError("disk")):
            with patch.object(QMessageBox, "warning"):
                self.assertFalse(ui.save_current())
        self.assertEqual(ui.experiment_edit.text(), "edited")
        self.assertTrue(ui.dirty)
        with patch.object(QMessageBox, "warning"):
            ui.experiment_edit.setText("bad/name")
            self.assertFalse(ui.save_current())
        ui.experiment_edit.setText("good_name")
        self.assertTrue(ui.save_current())
        window.resize(900, 600)
        self.app.processEvents()
        panel_y = ui.task_panel.mapToGlobal(ui.task_panel.rect().topLeft()).y()
        ui.workflow_scroll.verticalScrollBar().setValue(ui.workflow_scroll.verticalScrollBar().maximum())
        self.app.processEvents()
        self.assertEqual(panel_y, ui.task_panel.mapToGlobal(ui.task_panel.rect().topLeft()).y())

    def test_old_project_without_draft_loads_and_corrupt_draft_not_overwritten(self) -> None:
        project = self.project(["甲"])
        window = self.window(project)
        self.assertFalse((project / DRAFT_FILE).exists())
        window.close()
        draft_file = project / DRAFT_FILE
        draft_file.write_text("invalid", encoding="utf-8")
        with patch.object(QMessageBox, "warning"):
            self.assertFalse(window.open_project(project))
        self.assertEqual(draft_file.read_text(encoding="utf-8"), "invalid")

    def test_all_version_profiles_migrate_known_managed_models_and_preserve_user_inputs(self) -> None:
        project = self.project(["甲"])
        config = self.store.load_project(project)
        drafts = TrainingDraftStore(project, config)
        document = drafts.load()
        speaker = document["speakers"][config["speakers"][0]["id"]]
        speaker["audio_dir"] = str(LEGACY_GSV_ROOT / "output" / "用户音频")
        speaker["list_path"] = str(LEGACY_GSV_ROOT / "output" / "原始标注.list")
        speaker["annotation_revision"] = "kept-revision"
        speaker["annotation_state"] = "ready"
        speaker["asr"] = {"engine": "funasr", "model_size": "large", "language": "ja",
                          "device": "cpu", "compute_type": "float32", "gpu_index": 2,
                          "profiles": {"faster_whisper": {"model_size": "medium", "compute_type": "int8"}}}
        for version in ("v1", "v2", "v4", "v2Pro", "v2ProPlus"):
            profile = default_profile(version)
            for key in ("pretrained_g", "pretrained_d", "pretrained_gpt", "bert_path", "ssl_path"):
                if profile[key]:
                    profile[key] = str(LEGACY_GSV_ROOT / profile[key])
            profile["gpt_epochs"] = 19
            speaker["profiles"][version] = profile
        custom = str(self.root / "用户自选模型" / "gpt.ckpt")
        speaker["profiles"]["v4"]["pretrained_gpt"] = custom
        path = project / DRAFT_FILE
        path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
        original_bytes = path.read_bytes()
        original_asr = copy.deepcopy(speaker["asr"])

        migrated = drafts.load()
        self.assertEqual(path.read_bytes(), original_bytes)
        saved = migrated["speakers"][config["speakers"][0]["id"]]
        for version, profile in saved["profiles"].items():
            self.assertEqual(profile["pretrained_g"], default_profile(version)["pretrained_g"])
            self.assertEqual(profile["bert_path"], default_profile(version)["bert_path"])
            self.assertEqual(profile["ssl_path"], default_profile(version)["ssl_path"])
            self.assertEqual(profile["gpt_epochs"], 19)
        self.assertEqual(saved["profiles"]["v4"]["pretrained_gpt"], custom)
        for key in ("audio_dir", "list_path", "annotation_revision", "annotation_state"):
            self.assertEqual(saved[key], speaker[key])
        self.assertEqual(saved["asr"], original_asr)
        drafts.save(document)
        persisted = json.loads(path.read_text(encoding="utf-8"))["speakers"][config["speakers"][0]["id"]]
        self.assertEqual(persisted, saved)

    def test_asr_model_refs_migrate_in_each_engine_profile_without_changing_selections(self) -> None:
        project = self.project(["甲"])
        drafts = TrainingDraftStore(project, self.store.load_project(project))
        document = drafts.load()
        speaker_id = next(iter(document["speakers"]))
        saved = document["speakers"][speaker_id]
        legacy_model = str(LEGACY_GSV_ROOT / "tools/asr/models/faster-whisper-medium")
        custom = str(self.root / "自定义标点模型")
        saved["asr"].update(engine="funasr", model_size="large", language="ja", device="cpu",
                            compute_type="float32", model_path=legacy_model, punc_path=custom,
                            profiles={"faster_whisper": {"model_size": "medium", "language": "ja",
                                "device": "cpu", "compute_type": "int8", "model_path": legacy_model}})
        drafts.save(document)
        loaded = drafts.load()["speakers"][speaker_id]["asr"]
        self.assertEqual(loaded["model_path"], "tools/asr/models/faster-whisper-medium")
        self.assertEqual(loaded["profiles"]["faster_whisper"]["model_path"], loaded["model_path"])
        self.assertEqual(loaded["punc_path"], custom)
        self.assertEqual((loaded["engine"], loaded["model_size"], loaded["language"], loaded["device"], loaded["compute_type"]),
                         ("funasr", "large", "ja", "cpu", "float32"))

    def _assert_wheels_do_not_edit(self, window: ProjectWorkspaceWindow) -> None:
        ui = window.training
        draft_path = ui.project_dir / DRAFT_FILE
        before_file = draft_path.read_bytes()
        for combo in (ui.version_combo, ui.sovits_lora, ui.dataset_combo, ui.gpt_precision):
            self.assertTrue(combo.isVisible())
            for focused in (False, True):
                if focused:
                    combo.setFocus()
                else:
                    ui.save_button.setFocus()
                self.app.processEvents()
                self.assertEqual(combo.hasFocus(), focused)
                for pixel_only in (False, True):
                    ui.workflow_scroll.ensureWidgetVisible(combo)
                    self.app.processEvents()
                    bar = ui.workflow_scroll.verticalScrollBar()
                    before_scroll = bar.value()
                    direction = -1 if before_scroll < bar.maximum() else 1
                    before_value = combo.currentText()
                    before_dirty, before_status = ui.dirty, ui.save_status.text()
                    index_spy = QSignalSpy(combo.currentIndexChanged)
                    text_spy = QSignalSpy(combo.currentTextChanged)
                    activated_spy = QSignalSpy(combo.activated)
                    point = combo.rect().center()
                    wheel = QWheelEvent(
                        QPointF(point), QPointF(combo.mapToGlobal(point)),
                        QPoint(0, direction * 40) if pixel_only else QPoint(),
                        QPoint() if pixel_only else QPoint(0, direction * 120),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                        Qt.ScrollPhase.ScrollUpdate if pixel_only else Qt.ScrollPhase.NoScrollPhase,
                        False,
                    )
                    with patch.object(ui.draft_store, "save", wraps=ui.draft_store.save) as save:
                        QApplication.sendEvent(combo, wheel)
                        self.app.processEvents()
                        save.assert_not_called()
                    self.assertNotEqual(bar.value(), before_scroll)
                    self.assertEqual(combo.currentText(), before_value)
                    self.assertEqual((ui.dirty, ui.save_status.text()), (before_dirty, before_status))
                    self.assertEqual((index_spy.count(), text_spy.count(), activated_spy.count()), (0, 0, 0))
                    self.assertEqual(draft_path.read_bytes(), before_file)
            combo.showPopup()
            self.app.processEvents()
            viewport = combo.view().viewport()
            point = viewport.rect().center()
            before_scroll = ui.workflow_scroll.verticalScrollBar().value()
            before_value, before_dirty, before_status = combo.currentText(), ui.dirty, ui.save_status.text()
            index_spy = QSignalSpy(combo.currentIndexChanged)
            activated_spy = QSignalSpy(combo.activated)
            with patch.object(ui.draft_store, "save", wraps=ui.draft_store.save) as save:
                for pixel_only in (False, True):
                    wheel = QWheelEvent(
                        QPointF(point), QPointF(viewport.mapToGlobal(point)),
                        QPoint(0, -40) if pixel_only else QPoint(),
                        QPoint() if pixel_only else QPoint(0, -120),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                        Qt.ScrollPhase.ScrollUpdate if pixel_only else Qt.ScrollPhase.NoScrollPhase,
                        False,
                    )
                    QApplication.sendEvent(viewport, wheel)
                    self.app.processEvents()
                combo.hidePopup()
                save.assert_not_called()
            self.assertEqual(ui.workflow_scroll.verticalScrollBar().value(), before_scroll)
            self.assertEqual(combo.currentText(), before_value)
            self.assertEqual((ui.dirty, ui.save_status.text()), (before_dirty, before_status))
            self.assertEqual((index_spy.count(), activated_spy.count()), (0, 0))
            self.assertEqual(draft_path.read_bytes(), before_file)

    def test_combo_wheels_after_speaker_switch_and_restart_do_not_save(self) -> None:
        project = self.project(["甲", "乙"])
        window = self.window(project)
        ui = window.training
        ui.version_combo.setCurrentText("v4")
        ui.sovits_lora.setCurrentText("64")
        self.assertTrue(ui.save_current())
        self._assert_wheels_do_not_edit(window)

        ui.speaker_tabs.setCurrentIndex(1)
        ui.version_combo.setCurrentText("v4")
        self.assertTrue(ui.save_current())
        self._assert_wheels_do_not_edit(window)
        ui.speaker_tabs.setCurrentIndex(0)
        self.assertEqual(ui.sovits_lora.currentText(), "64")
        self._assert_wheels_do_not_edit(window)
        window.close()

        again = self.window(project)
        self.assertEqual(again.training.version_combo.currentText(), "v4")
        self.assertEqual(again.training.sovits_lora.currentText(), "64")
        self._assert_wheels_do_not_edit(again)

    def test_popup_click_updates_parameters_using_existing_save_flow(self) -> None:
        project = self.project(["甲"])
        window = self.window(project)
        ui = window.training
        self.assertTrue(ui.save_current())
        for combo, value in ((ui.version_combo, "v4"), (ui.sovits_lora, "64"),
                             (ui.gpt_precision, "BF16（混合精度）")):
            before_file = (project / DRAFT_FILE).read_bytes()
            ui.workflow_scroll.ensureWidgetVisible(combo)
            combo.showPopup()
            self.app.processEvents()
            index = combo.model().index(combo.findText(value), 0)
            rect = combo.view().visualRect(index)
            with patch.object(ui.draft_store, "save", wraps=ui.draft_store.save) as save:
                QTest.mouseClick(combo.view().viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
                self.app.processEvents()
                self.assertEqual(combo.currentText(), value)
                self.assertTrue(ui.dirty)
                self.assertEqual((project / DRAFT_FILE).read_bytes(), before_file)
                save.assert_not_called()
                ui.save_button.click()
                self.assertEqual(save.call_count, 1)
            self.assertFalse(ui.dirty)


if __name__ == "__main__":
    unittest.main()
