"""Device UI/preferences checks with injected inventories, never GPU probing."""

import copy
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, QPointF, Qt, QThreadPool, Signal
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QScrollArea, QVBoxLayout, QWidget

from voicepack_ui.controls import ScrollSafeComboBox
from voicepack_ui.device_controls import DeviceControls, TaskDeviceSummaryLabel, format_device_summary
from voicepack_ui.device_preferences import DevicePreferencesStore, migration_state
from voicepack_ui.synthesis_settings import SynthesisParameterEditor
from voicepack_ui.audio_workspace import request_parameters


def report(*cards):
    return {"interpreter": "fixture/python.exe", "torch_version": "fixture", "cuda_build": "fixture",
            "fingerprint": "fixture_inventory", "cpu_verified": True, "devices": list(cards)}


def card(index, identity, verified=True):
    return {"index": index, "device_id": identity, "name": "NVIDIA 模拟显卡 " + str(index),
            "total_bytes": 24 * 1024 ** 3, "free_bytes": 12 * 1024 ** 3,
            "capability": [12, 0], "verified": verified,
            "supported_precisions": ["float32", "float16", "bfloat16"] if verified else [],
            "error": "" if verified else "fixture CUDA failure"}


class FakeCoordinator(QObject):
    completed = Signal(str, object, str)
    progress = Signal(str, str)

    def __init__(self):
        super().__init__()
        self.requests = []

    @staticmethod
    def key_for(version):
        return "fixture|" + version

    def request(self, version, manager=None, force=False):
        self.requests.append((version, manager, force))
        return self.key_for(version)


class DevicePreferenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="device_preferences_")
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name)
        self.store = DevicePreferencesStore(self.project, "project_fixture", "speaker_a")

    def test_default_load_does_not_write_project(self):
        state = self.store.load(candidates=[])
        self.assertEqual(state["selection"]["mode"], "auto")
        self.assertEqual(state["revision"], 0)
        self.assertFalse(state["requires_confirmation"])
        self.assertFalse(self.store.path.exists())

    def test_consistent_legacy_card_requires_identity_before_save(self):
        state = self.store.load(candidates=[{"source": "old/gpu_1a", "value": "2"},
                                            {"source": "audio/device", "value": "cuda:2"}])
        self.assertEqual(state["selection"]["cuda_index"], 2)
        self.assertIsNone(state["selection"]["device_id"])
        self.assertFalse(state["requires_confirmation"])
        with self.assertRaisesRegex(ValueError, "身份检测"):
            self.store.save(state["selection"], 0)
        self.assertFalse(self.store.path.exists())

    def test_conflict_or_multicard_requires_explicit_confirmation(self):
        for candidates in ([{"source": "old", "value": "0-1"}],
                           [{"source": "train", "value": "0"}, {"source": "audio", "value": "cuda:1"}],
                           [{"source": "train", "value": "0"}, {"source": "audio", "value": "cpu"}]):
            selection, confirmation, note = migration_state(candidates)
            self.assertTrue(confirmation)
            self.assertEqual(selection["mode"], "auto")
            self.assertIn("旧", note)

    def test_saved_selection_is_separate_from_old_drafts(self):
        legacy = self.project / "training_workspace.json"
        raw = b'{"speakers":{"speaker_a":{"profiles":{"v4":{"gpu_1a":"0-1"}}}}}'
        legacy.write_bytes(raw)
        self.assertTrue(self.store.load()["requires_confirmation"])
        self.store.save({"mode": "cpu"}, 0)
        self.assertEqual(legacy.read_bytes(), raw)
        self.assertEqual(self.store.load()["selection"]["mode"], "cpu")

    def test_revision_conflict_preserves_latest_selection(self):
        other = DevicePreferencesStore(self.project, "project_fixture", "speaker_a")
        self.store.save({"mode": "cpu"}, 0)
        before = self.store.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "另一页面"):
            other.save({"mode": "auto"}, 0)
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_speaker_preferences_are_isolated(self):
        second = DevicePreferencesStore(self.project, "project_fixture", "speaker_b")
        self.store.save({"mode": "cuda", "device_id": "GPU-a", "cuda_index": 2,
                         "inventory_fingerprint": "fixed"}, 0)
        second.save({"mode": "cpu"}, 0)
        self.assertEqual(self.store.load()["selection"]["device_id"], "GPU-a")
        self.assertEqual(second.load()["selection"]["mode"], "cpu")

    def test_wrong_owner_preserves_existing_file(self):
        self.store.save({"mode": "cpu"}, 0)
        before = self.store.path.read_bytes()
        other = DevicePreferencesStore(self.project, "wrong_project", "speaker_a")
        with self.assertRaisesRegex(ValueError, "归属"):
            other.load()
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_uuid_fingerprint_round_trip(self):
        selection = {"mode": "cuda", "device_id": "GPU-a", "cuda_index": 2,
                     "inventory_fingerprint": "old-list"}
        self.store.save(selection, 0)
        self.assertEqual(self.store.load()["selection"], selection)


class DeviceControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="device_controls_")
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name)
        self.coordinator = FakeCoordinator()
        patched = patch("voicepack_ui.device_controls.inventory_coordinator", return_value=self.coordinator)
        patched.start()
        self.addCleanup(patched.stop)
        self.widgets = []
        self.addCleanup(self.close_widgets)
        self.ui = self.make_ui()
        self.ui.set_context(self.project, "project_fixture", "speaker_a", "v5turbo", legacy_candidates=[])

    def make_ui(self):
        ui = DeviceControls()
        self.widgets.append(ui)
        return ui

    def close_widgets(self):
        for widget in self.widgets:
            widget.close()
            widget.deleteLater()
        self.app.processEvents()

    @staticmethod
    def choose(ui, mode):
        ui.mode_combo.setCurrentIndex(ui.mode_combo.findData(mode))

    def test_auto_waits_for_report_then_displays_runtime(self):
        self.assertTrue(self.ui.gate_reason())
        self.ui.apply_inventory(report(card(0, "GPU-a")))
        self.assertFalse(self.ui.gate_reason())
        self.assertIn("fixture/python.exe", self.ui.status_label.text())
        self.assertIn("float16", self.ui.status_label.text())
        self.assertEqual(self.coordinator.requests, [("v5turbo", None, True)])

    def test_display_adapter_is_never_cuda_combo_option(self):
        data = report(card(1, "GPU-a"))
        data["display_adapters"] = [{"name": "Intel Graphics", "device_id": "DISPLAY-intel"}]
        self.ui.apply_inventory(data)
        self.assertEqual(self.ui.cuda_combo.count(), 2)
        self.assertNotIn("Intel", " ".join(self.ui.cuda_combo.itemText(i) for i in range(2)))

    def test_legacy_single_card_binds_detected_identity_without_rewriting_draft(self):
        self.ui.set_context(self.project, "project_fixture", "speaker_b", "v5turbo",
                            legacy_candidates=[{"source": "old/gpu_gpt", "value": "2"}])
        self.ui.apply_inventory(report(card(2, "GPU-b")))
        self.assertEqual(self.ui.selection()["device_id"], "GPU-b")
        self.ui.save_preferences()
        self.assertEqual(self.ui.store.load()["selection"]["device_id"], "GPU-b")

    def test_legacy_conflict_blocks_until_explicit_choice(self):
        self.ui.set_context(self.project, "project_fixture", "speaker_b", "v5turbo",
                            legacy_candidates=[{"source": "old", "value": "0-1"}])
        self.ui.apply_inventory(report(card(0, "GPU-a")))
        self.assertIn("冲突", self.ui.gate_reason())
        with self.assertRaises(ValueError):
            self.ui.save_preferences()
        self.choose(self.ui, "cpu")
        self.assertEqual(self.ui.selection()["mode"], "cpu")
        self.assertFalse(self.ui.gate_reason())

    def test_selected_gpu_disappearance_keeps_preference_and_blocks(self):
        self.ui.apply_inventory(report(card(0, "GPU-a")))
        self.choose(self.ui, "cuda")
        self.ui.cuda_combo.setCurrentIndex(1)
        before = self.ui.store.path.read_bytes()
        self.ui.apply_inventory(report(card(0, "GPU-replacement")))
        self.assertEqual(self.ui.selection()["device_id"], "GPU-a")
        self.assertIn("缺失", self.ui.gate_reason())
        self.assertIn("当前不可用", self.ui.cuda_combo.currentText())
        self.assertEqual(self.ui.store.path.read_bytes(), before)

    def test_card_without_uuid_requires_confirmation_when_inventory_changes(self):
        self.ui.apply_inventory(report(card(0, "index:0:fixture")))
        self.choose(self.ui, "cuda")
        self.ui.cuda_combo.setCurrentIndex(1)
        before = self.ui.store.path.read_bytes()
        changed = report(card(0, "index:0:fixture"))
        changed["fingerprint"] = "changed_inventory"
        self.ui.apply_inventory(changed)
        self.assertTrue(self.ui.gate_reason())
        self.assertEqual(self.ui.selection()["inventory_fingerprint"], "fixture_inventory")
        self.assertEqual(self.ui.store.path.read_bytes(), before)

    def test_selection_synchronizes_training_and_synthesis_views(self):
        other = self.make_ui()
        other.set_context(self.project, "project_fixture", "speaker_a", "v5dev", legacy_candidates=[])
        self.ui.apply_inventory(report(card(0, "GPU-a")))
        other.apply_inventory(report(card(0, "GPU-a")))
        changed = QSignalSpy(other.selection_changed)
        self.choose(self.ui, "cpu")
        self.assertEqual(other.selection()["mode"], "cpu")
        self.assertEqual(other.revision, self.ui.revision)
        self.assertGreaterEqual(changed.count(), 1)
        self.choose(other, "auto")
        self.assertEqual(self.ui.selection()["mode"], "auto")

    def test_preferences_restore_per_speaker_and_reopen(self):
        self.ui.apply_inventory(report(card(0, "GPU-a")))
        self.choose(self.ui, "cpu")
        self.ui.set_context(self.project, "project_fixture", "speaker_b", "v5turbo", legacy_candidates=[])
        self.ui.apply_inventory(report(card(1, "GPU-b")))
        self.choose(self.ui, "cuda")
        self.ui.cuda_combo.setCurrentIndex(1)
        self.ui.set_context(self.project, "project_fixture", "speaker_a", "v5dev", legacy_candidates=[])
        self.assertEqual(self.ui.selection()["mode"], "cpu")
        reopened = self.make_ui()
        reopened.set_context(self.project, "project_fixture", "speaker_b", "v5dev", legacy_candidates=[])
        self.assertEqual(reopened.selection()["device_id"], "GPU-b")

    def test_stale_report_from_previous_version_is_ignored(self):
        previous = self.coordinator.key_for("v5turbo")
        self.ui.set_context(self.project, "project_fixture", "speaker_a", "v4", legacy_candidates=[])
        self.coordinator.completed.emit(previous, report(card(0, "GPU-stale")), "")
        self.assertEqual(self.ui.inventory, {})
        self.coordinator.completed.emit(self.coordinator.key_for("v4"), report(card(0, "GPU-current")), "")
        self.assertEqual(self.ui.inventory["devices"][0]["device_id"], "GPU-current")

    def test_cpu_and_auto_fallback_request_values_are_explicit(self):
        self.ui.apply_inventory(report())
        self.assertTrue(self.ui.effective_cpu())
        self.assertEqual(self.ui.request_values()["device"], "cpu")
        self.assertIn("明确使用CPU", self.ui.status_label.text())
        self.choose(self.ui, "cpu")
        self.assertEqual(self.ui.request_values()["device_selection"]["mode"], "cpu")

    def test_cuda_request_freezes_uuid_and_fingerprint(self):
        self.ui.apply_inventory(report(card(2, "GPU-selected")))
        self.choose(self.ui, "cuda")
        self.ui.cuda_combo.setCurrentIndex(1)
        values = self.ui.request_values()
        self.assertEqual(values["device"], "cuda:2")
        self.assertEqual(values["device_selection"]["device_id"], "GPU-selected")
        self.assertEqual(values["device_selection"]["inventory_fingerprint"], "fixture_inventory")
        values["device_selection"]["mode"] = "cpu"
        self.assertEqual(self.ui.selection()["mode"], "cuda")

    def test_cpu_task_uses_fp32_without_erasing_cuda_half_preference(self):
        editor = SynthesisParameterEditor()
        self.widgets.append(editor)
        editor.set_device_context(self.project, "project_fixture", "speaker_a", "v5turbo")
        editor.device_controls.apply_inventory(report(card(0, "GPU-a")))
        editor.controls["is_half"].setChecked(True)
        self.choose(editor.device_controls, "cpu")
        self.assertTrue(editor.controls["is_half"].isChecked())
        self.assertFalse(editor.controls["is_half"].isEnabled())
        self.assertTrue(editor.values()["is_half"])
        context = {"text_lang": "all_zh", "prompt_text": "仅用于参数测试", "prompt_lang": "all_zh",
                   "sample_steps": 4, "seed": 42, "model_source": "pretrained", "cfg_rate": 0,
                   "use_cuda_graph": True, "use_flash_attention": True}
        parameters = request_parameters({**context, **editor.values()}, "v5turbo")
        self.assertEqual(parameters["device"], "cpu")
        self.assertFalse(parameters["is_half"])
        self.assertFalse(parameters["use_cuda_graph"])
        self.assertFalse(parameters["use_flash_attention"])
        self.choose(editor.device_controls, "cuda")
        editor.device_controls.cuda_combo.setCurrentIndex(1)
        self.assertTrue(editor.controls["is_half"].isChecked())
        self.assertTrue(editor.controls["is_half"].isEnabled())
        self.assertTrue(request_parameters({**context, **editor.values()}, "v5turbo")["is_half"])

    def test_device_dropdowns_ignore_wheel_when_focused_or_unfocused(self):
        self.ui.apply_inventory(report(card(0, "GPU-a"), card(1, "GPU-b")))
        self.choose(self.ui, "cuda")
        host = QWidget()
        self.widgets.append(host)
        layout = QVBoxLayout(host)
        layout.addWidget(self.ui)
        host.show()
        self.app.processEvents()
        for combo in (self.ui.mode_combo, self.ui.cuda_combo):
            self.assertIsInstance(combo, ScrollSafeComboBox)
            for focused in (False, True):
                combo.setFocus() if focused else combo.clearFocus()
                before = combo.currentIndex()
                event = QWheelEvent(QPointF(10, 10), QPointF(combo.mapToGlobal(QPoint(10, 10))),
                    QPoint(0, 0), QPoint(0, -120), Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
                QApplication.sendEvent(combo, event)
                self.assertEqual(combo.currentIndex(), before)
                self.assertFalse(event.isAccepted())

    def test_device_dropdown_wheel_scrolls_surrounding_page(self):
        self.ui.apply_inventory(report(card(0, "GPU-a"), card(1, "GPU-b")))
        self.choose(self.ui, "cuda")
        scroll = QScrollArea()
        self.widgets.append(scroll)
        body = QWidget()
        body.setMinimumHeight(1000)
        layout = QVBoxLayout(body)
        layout.addWidget(self.ui)
        layout.addStretch()
        scroll.setWidget(body)
        scroll.setWidgetResizable(True)
        scroll.resize(640, 400)
        scroll.show()
        self.app.processEvents()
        bar = scroll.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        for combo in (self.ui.mode_combo, self.ui.cuda_combo):
            for focused in (False, True):
                combo.setFocus() if focused else combo.clearFocus()
                bar.setValue(0)
                before = combo.currentIndex()
                event = QWheelEvent(QPointF(10, 10), QPointF(combo.mapToGlobal(QPoint(10, 10))),
                    QPoint(0, 0), QPoint(0, -120), Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
                QApplication.sendEvent(combo, event)
                self.assertGreater(bar.value(), 0)
                self.assertEqual(combo.currentIndex(), before)


class DevicePageIntegrationTests(unittest.TestCase):
    """The product's training, air and free pages share one speaker preference."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from tests.test_audio_workspace import AudioWorkspaceTests
        AudioWorkspaceTests.setUp(self)
        self.coordinator = FakeCoordinator()
        patched = patch("voicepack_ui.device_controls.inventory_coordinator", return_value=self.coordinator)
        patched.start()
        self.addCleanup(patched.stop)
        warning = patch("PySide6.QtWidgets.QMessageBox.warning", return_value=QMessageBox.StandardButton.Ok)
        self.warning = warning.start()
        self.addCleanup(warning.stop)

    def finish(self):
        from tests.test_audio_workspace import AudioWorkspaceTests
        AudioWorkspaceTests.finish(self)

    def test_training_air_and_free_pages_share_device_and_restore(self):
        from tests.test_audio_workspace import AudioWorkspaceTests
        window = AudioWorkspaceTests.window(self)
        training = window.training
        router = training.audio_workspace
        router.show_air()
        router.show_free()
        controls = [training.device_controls, router.air.settings_panel.parameters_editor.device_controls,
                    router.free.parameters_editor.device_controls]
        for control in controls:
            control.apply_inventory(report(card(0, "GPU-a"), card(1, "GPU-b")))
        self.assertTrue(all(control.speaker_id == self.speakers[0] for control in controls))
        DeviceControlTests.choose(controls[0], "cpu")
        self.assertEqual([control.selection()["mode"] for control in controls], ["cpu"] * 3)
        DeviceControlTests.choose(controls[1], "cuda")
        controls[1].cuda_combo.setCurrentIndex(2)
        self.assertEqual([control.selection()["device_id"] for control in controls], ["GPU-b"] * 3)
        self.assertEqual(len({control.revision for control in controls}), 1)
        self.assertFalse(router.air.settings_panel.dirty)
        self.assertFalse(router.free.dirty)
        self.assertTrue(training.save_current(), str(self.warning.call_args))
        reopened = AudioWorkspaceTests.window(self)
        reopened.training.audio_workspace.show_air()
        reopened.training.audio_workspace.show_free()
        restored = [reopened.training.device_controls,
                    reopened.training.audio_workspace.air.settings_panel.parameters_editor.device_controls,
                    reopened.training.audio_workspace.free.parameters_editor.device_controls]
        self.assertEqual([control.selection()["device_id"] for control in restored], ["GPU-b"] * 3)


class DeviceSummaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="device_summary_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.resolved = {"mode": "cuda", "name": "NVIDIA 模拟显卡", "device_id": "GPU-fixture",
                         "physical_index": 2, "logical_device": "cuda:0", "actual_uuid": "GPU-fixture",
                         "actual_visible_count": 1, "effective_precision": "float16"}
        self.record = SimpleNamespace(task_id="fixture_task", task_dir=self.root, status="succeeded",
            request=SimpleNamespace(kind="gpt_train", parameters={"gpt_precision": "32"},
                device_selection={"mode": "cuda", "device_id": "GPU-fixture", "cuda_index": 2}),
            result_data={"resolved_device": self.resolved})
        self.evidence = {"task_id": "fixture_task", "validated": True, "resolved_device": self.resolved,
                         "model_devices": ["cuda:0"], "input_devices": ["cuda:0"],
                         "model_dtypes": ["torch.float32"]}

    def test_resolved_metadata_does_not_claim_measured_model(self):
        summary = format_device_summary(self.record)
        self.assertIn("已解析，等待模型核验", summary)
        self.assertNotIn("模型张量已实测", summary)
        self.assertIn("物理卡 2", summary)
        self.assertIn("GPU-fixture", summary)

    def test_model_evidence_overrides_generic_target_precision(self):
        summary = format_device_summary(self.record, [self.evidence])
        self.assertIn("模型张量已实测", summary)
        self.assertIn("模型张量 FP32", summary)
        self.assertNotIn("目标精度 FP16", summary)

    def test_invalid_mismatched_and_foreign_evidence_remains_unverified(self):
        cases = [{"validated": False}, {"model_devices": ["cuda:1"]}, {"input_devices": ["cpu"]},
                 {"task_id": "foreign_task"}]
        for changes in cases:
            value = {**copy.deepcopy(self.evidence), **changes}
            with self.subTest(changes=changes):
                self.assertNotIn("模型张量已实测", format_device_summary(self.record, [value]))
                self.record.result_data["device_evidence"] = [value]
                self.assertNotIn("模型张量已实测", format_device_summary(self.record))
        self.record.result_data.pop("device_evidence", None)

    def test_asr_keeps_its_separate_device_summary(self):
        self.record.request.kind = "asr"
        self.assertEqual(format_device_summary(self.record, [self.evidence]), "")

    def close_label(self, label):
        # A local QLabel is otherwise collected after later tests have started
        # unrelated Qt jobs. Drain this test's worker and deferred C++ deletion
        # while the Python wrapper is still owned here; do not disable GC.
        label.shutdown()
        self.assertTrue(QThreadPool.globalInstance().waitForDone(5000))
        label.close()
        label.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def test_compact_summary_keeps_four_lines_and_full_tooltip_at_260_pixels(self):
        identity = "GPU-4b40d993-0bf2-d9f9-ffa8-7fd8b4ca7915"
        self.record.request.device_selection["device_id"] = identity
        self.resolved.update(device_id=identity, actual_uuid=identity)
        label = TaskDeviceSummaryLabel(compact=True)
        self.addCleanup(self.close_label, label)
        with patch.object(label, "_read_evidence"):
            label.set_record(self.record)
            label._evidence_ready(label._generation, [self.evidence])
        label.resize(260, label.sizeHint().height())
        label.show()
        self.app.processEvents()
        displayed = QLabel.text(label).splitlines()
        self.assertFalse(label.wordWrap())
        self.assertEqual(len(displayed), 4)
        self.assertNotIn("GPU-", displayed[0])
        self.assertIn("FP32", displayed[0])
        self.assertIn("已实测", displayed[2])
        self.assertIn("FP32", displayed[2])
        self.assertTrue(displayed[3].endswith("…"))
        self.assertGreaterEqual(label.minimumHeight(), 4 * label.fontMetrics().lineSpacing())
        self.assertEqual(label.toolTip(), label.text())
        self.assertIn(identity, label.toolTip())
        self.assertIn("任务可见CUDA卡数：1", label.toolTip())

    def test_async_label_reads_only_matching_valid_receipts(self):
        directory = self.root / "device_evidence"
        directory.mkdir()
        wrong = {**self.evidence, "task_id": "foreign_task", "model_dtypes": ["torch.float16"]}
        mismatch = {**self.evidence, "input_devices": ["cuda:1"]}
        path = directory / "process-fixture.jsonl"
        path.write_text("incomplete JSON\n" + "\n".join(json.dumps(row) for row in
                        (wrong, mismatch, self.evidence)) + "\n", encoding="utf-8")
        label = TaskDeviceSummaryLabel()
        self.addCleanup(self.close_label, label)
        label.set_record(self.record)
        self.assertIn("等待模型核验", label.text())
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and "模型张量已实测" not in label.text():
            QTest.qWait(10)
        self.assertIn("模型张量已实测", label.text())
        self.assertIn("模型张量 FP32", label.text())
        self.assertNotIn("模型张量 FP16", label.text())
        self.assertFalse(label._timer.isActive())


if __name__ == "__main__":
    unittest.main()
