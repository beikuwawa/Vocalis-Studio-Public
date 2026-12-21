"""Real Qt dialog lifecycle with simulated export jobs and read-only playback."""
from __future__ import annotations

import copy
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from voicepack_backend.audio_processing import settings_hash
from voicepack_backend.export_settings import export_defaults
from voicepack_backend.manual_audio_processing import manual_identity
from voicepack_backend.storage import object_hash
from voicepack_ui import manual_export_dialog


class _Player(QWidget):
    def __init__(self, parent=None, **_):
        super().__init__(parent)
        self.audio_path = None
        self.expected_sha256 = ""
        self.play_requests = 0
        self.shutdown_calls = 0
        self.time_precision_ms = _.get("time_precision_ms", False)

    def set_audio(self, path, *, expected_sha256=""):
        self.audio_path = Path(path) if path else None
        self.expected_sha256 = expected_sha256

    def replay(self):
        self.play_requests += 1

    def shutdown(self):
        self.shutdown_calls += 1


class _ExportSignals(QObject):
    progress = Signal(str, int, int)
    finished = Signal(str, object, str)


class _Coordinator:
    def __init__(self):
        self.signals = _ExportSignals()
        self.pending = {}
        self.requests = []

    def start(self, arguments):
        identifier = "job_%d" % (len(self.requests) + 1)
        self.requests.append(copy.deepcopy(arguments))
        self.pending[identifier] = threading.Event()
        return identifier

    def finish(self, identifier, result, error=""):
        self.pending.pop(identifier, None)
        self.signals.finished.emit(identifier, result, error)


class ManualExportDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="manual dialog 中文 space ")
        self.project = Path(self.temporary.name)
        self.settings = export_defaults()
        self.coordinator = _Coordinator()
        self.dialogs = []
        self.player_patch = patch.object(manual_export_dialog, "AudioPlayer", _Player)
        self.player_patch.start()
        self.targets_patch = patch.object(manual_export_dialog, "confirm_export_targets", side_effect=self._targets)
        self.targets = self.targets_patch.start()

    def tearDown(self):
        for dialog in self.dialogs:
            dialog.shutdown()
            dialog.close()
            dialog.deleteLater()
        self.app.processEvents()
        self.targets_patch.stop()
        self.player_patch.stop()
        self.temporary.cleanup()

    @staticmethod
    def _targets(parent, destination, items):
        return {str(Path(destination) / item["filename"]): None for item in items}, False

    def failure(self, number=1):
        source = self.project / "speakers/speaker1/audio/generated/task1" / ("source%d.wav" % number)
        item = {"item_id": "line%d" % number, "status": "succeeded", "audio_path": str(source),
            "filename": "event%d.wav" % number, "sha256": str(number) * 64, "text": "测试台词%d" % number,
            "audio_id": "audio%d" % number, "text_revision": number}
        return {"failure_id": "failure%d" % number, "item": item, "settings": copy.deepcopy(self.settings),
            "destination": str(self.project / "exports/air/zh"), "speaker_id": "speaker1", "task_id": "task1",
            "source_sha256": item["sha256"], "source_duration": .16, "error": "无法验证综合响度",
            "category": "valid_unmeasurable_loudness", "remediable": True,
            "protected_paths": [str(self.project / "reference.wav")]}

    def dialog(self, failures=None, *, purpose='export'):
        dialog = manual_export_dialog.ManualExportDialog(project_path=self.project, project_id="project1",
            failures=failures or [self.failure()], coordinator=self.coordinator,
            settings_provider=lambda: copy.deepcopy(self.settings), purpose=purpose)
        self.dialogs.append(dialog)
        return dialog

    def test_prepare_confirmation_enters_track_without_export_or_target_confirmation(self):
        dialog = self.dialog(purpose='prepare')
        self.assertEqual(dialog.export_button.text(), '确认并进入音轨')
        dialog._start_preview()
        self.assertEqual(self.coordinator.requests[-1]['operation'], 'prepare')
        record = dict(self.record(), preparation_id='prepared1', ready_status='confirmation_required')
        self.coordinator.finish('job_1', {'items': [record], 'failures': []})
        plays = dialog.player.play_requests
        with patch.object(dialog, '_confirm_exception', return_value=True):
            dialog._export_clicked()
        arguments = self.coordinator.requests[-1]
        self.assertEqual(arguments['operation'], 'confirm_prepare')
        self.assertEqual(arguments['prepared_id'], 'prepared1')
        self.assertTrue(arguments['exception_confirmed'])
        self.assertNotIn('destination', arguments)
        self.targets.assert_not_called()
        completed = []
        dialog.exported.connect(completed.append)
        self.coordinator.finish('job_2', {'items': [dict(record, ready_status='ready')], 'failures': []})
        self.assertEqual(completed[0]['ready_status'], 'ready')
        self.assertIn('音轨已就绪', dialog.status.text())
        self.assertEqual(dialog.player.play_requests, plays, '确认不自动播放，也不发布文件')

    def test_prepare_exception_decline_preserves_preview_and_never_confirms_ready(self):
        dialog = self.dialog(purpose='prepare')
        dialog._start_preview()
        record = dict(self.record(), preparation_id='prepared1', ready_status='confirmation_required')
        self.coordinator.finish('job_1', {'items': [record], 'failures': []})
        before = dialog.player.audio_path
        with patch.object(dialog, '_confirm_exception', return_value=None):
            dialog._export_clicked()
        self.assertEqual(len(self.coordinator.requests), 1)
        self.assertEqual(dialog.player.audio_path, before)
        self.targets.assert_not_called()

    def test_prepare_wording_and_failure_row_remain_visible_after_confirmation(self):
        dialog = self.dialog(purpose='prepare')
        dialog.resize(700, 500)
        dialog.show()
        self.app.processEvents()
        self.assertIn('确认进入音轨', dialog.failures_table.item(0, 3).text())
        self.assertNotIn('确认导出', dialog.failures_table.item(0, 3).text())
        self.assertEqual(dialog.player.play_requests, 0)
        dialog._start_preview()
        record = dict(self.record(), preparation_id='prepared1', ready_status='confirmation_required')
        self.coordinator.finish('job_1', {'items': [record], 'failures': []})
        self.app.processEvents()
        self.assertIn('确认进入音轨', dialog.measurement_label.text())
        self.assertGreaterEqual(dialog.failures_table.viewport().height(), dialog.failures_table.rowHeight(0))
        self.assertEqual(dialog.player.play_requests, 1, '主动试听处理完成后播放，切页及布局调整不额外播放')

    def record(self, failure=None, *, requested=0., limiter=False, status="unmeasurable"):
        failure = failure or self.failure()
        item = failure["item"]
        return {"item_id": item["item_id"], "status": "succeeded", "audio_id": item["audio_id"],
            "text_revision": item["text_revision"], "project_id": "project1", "speaker_id": failure["speaker_id"],
            "task_id": failure["task_id"], "audio_path": str(self.project / "audio_processing/cache/preview.wav"),
            "export_id": "preview1", "preview": True, "manual_adjustment": True,
            "export_sha256": "a" * 64, "source_sha256": item["sha256"],
            "settings_hash": settings_hash(failure["settings"]), "processing_identity": manual_identity(),
            "component": {"sha256": "b" * 64, "path": str(self.project / "simulated_ffmpeg.exe")},
            "manual_parameters": {"gain_db": requested, "limiter_enabled": limiter},
            "measurement": {"accepted": True, "target_met": status == "met", "integrated_loudness_status": status,
                "integrated_lufs": None if status == "unmeasurable" else -10., "true_peak_dbtp": -1.,
                "requested_gain_db": requested, "input_gain_db": requested,
                "limiter_enabled": limiter, "peak_limiting_active": limiter,
                "limiter_parameters": {"level": False, "latency": True, "attack_ms": 1., "release_ms": 3.} if limiter else None}}

    def complete_preview(self, dialog, record=None):
        dialog.preview_button.click()
        identifier = "job_%d" % len(self.coordinator.requests)
        record = record or self.record()
        self.coordinator.finish(identifier, {"items": [record]})
        return record

    def choose_exception(self, *, accept):
        """Exercise the real QMessageBox's clickedButton decision in its Qt loop."""
        observed = []

        def choose():
            box = self.app.activeModalWidget()
            if not isinstance(box, QMessageBox):
                return
            observed.append({"text": box.text(), "details": box.informativeText(),
                "buttons": [button.text() for button in box.buttons()]})
            label = "按当前试听效果导出" if accept else "取消"
            button = next((entry for entry in box.buttons() if entry.text() == label), None)
            if button is None:
                box.reject()
            else:
                button.click()

        QTimer.singleShot(0, choose)
        return observed

    def choose_limiter(self, *, accept):
        observed = []

        def choose():
            box = self.app.activeModalWidget()
            if not isinstance(box, QMessageBox):
                return
            observed.append({"text": box.text(), "details": box.informativeText()})
            text = "启用限制" if accept else "暂不开启"
            next(button for button in box.buttons() if button.text() == text).click()

        QTimer.singleShot(0, choose)
        return observed

    def test_selecting_failure_does_not_play_and_preserves_frozen_input(self):
        first, second = self.failure(), self.failure(2)
        dialog = self.dialog([first, second])
        self.assertEqual(dialog.gain_slider.value(), 0)
        self.assertEqual(dialog.player.play_requests, 0)
        self.assertTrue(dialog.player.time_precision_ms)
        self.assertIn("0.160", dialog.failures_table.item(0, 2).text())
        self.assertIn("音频过短", dialog.failures_table.item(0, 3).text())
        self.assertNotIn("input_i", dialog.failures_table.item(0, 3).text())
        self.assertEqual(dialog.player.expected_sha256, first["source_sha256"])
        dialog.failures_table.selectRow(1)
        self.assertEqual(dialog.player.play_requests, 0)
        self.assertEqual(dialog.player.audio_path, Path(second["item"]["audio_path"]))
        self.assertEqual(dialog.player.expected_sha256, second["source_sha256"])
        second["settings"]["target_lufs"] = -20.
        second["item"]["text"] = "修改外部输入"
        dialog.preview_button.click()
        frozen = self.coordinator.requests[-1]
        self.assertEqual(frozen["items"][0]["text"], "测试台词2")
        self.assertEqual(frozen["settings"]["target_lufs"], -10.)

    def test_changed_settings_make_late_preview_leave_current_source(self):
        dialog = self.dialog()
        dialog.preview_button.click()
        original = dialog.player.audio_path
        self.settings["target_lufs"] = -15.
        self.coordinator.finish("job_1", {"items": [self.record(failure=dialog.failures[0])]})
        self.assertEqual(dialog.source_combo.currentData(), "editing")
        self.assertEqual(dialog.player.audio_path, original)
        self.assertEqual(dialog.player.play_requests, 0)
        self.assertIn("导出设置已改变", dialog.status.text())

    def test_changed_gain_discards_old_preview_and_requests_new_processing(self):
        dialog = self.dialog()
        dialog.gain_slider.setValue(120)
        old = self.complete_preview(dialog, self.record(requested=12.))
        dialog.gain_slider.setValue(40)
        self.assertEqual(dialog.source_combo.currentData(), "editing")
        self.assertEqual(dialog.player.expected_sha256, dialog.failures[0]["source_sha256"])
        dialog.source_combo.setCurrentIndex(dialog.source_combo.findData("preview"))
        self.assertEqual(dialog.source_combo.currentData(), "editing")
        dialog.preview_button.click()
        self.assertEqual(self.coordinator.requests[-1]["manual_parameters"], {"gain_db": 4., "limiter_enabled": False})
        current_source = dialog.player.audio_path
        self.coordinator.signals.finished.emit("job_1", {"items": [old]}, "")
        self.assertEqual(dialog.player.audio_path, current_source)
        self.assertEqual(dialog.player.play_requests, 1)

    def test_limited_preview_keeps_selected_gain_in_slider_request_and_export(self):
        dialog = self.dialog()
        dialog.gain_slider.setValue(34)
        consent = self.choose_limiter(accept=True)
        dialog.limiter_checkbox.setChecked(True)
        self.assertEqual(len(consent), 1)
        preview = self.record(requested=3.4, limiter=True)
        self.complete_preview(dialog, preview)
        self.assertEqual(dialog.gain_slider.value(), 34)
        self.assertIn("+3.40", dialog.gain_label.text())
        self.assertIn("所选增益 +3.40", dialog.measurement_label.text())
        self.assertIn("峰值限制开启", dialog.measurement_label.text())
        self.assertNotIn("实际增益", dialog.measurement_label.text())
        self.assertEqual(dialog.player.expected_sha256, preview["export_sha256"])
        self.assertEqual(dialog.player.play_requests, 1)
        self.complete_preview(dialog, preview)
        self.assertEqual(self.coordinator.requests[-1]["manual_parameters"], {"gain_db": 3.4, "limiter_enabled": True})
        observed = self.choose_exception(accept=True)
        dialog.export_button.click()
        self.assertEqual(len(observed), 1)
        arguments = self.coordinator.requests[-1]
        self.assertFalse(arguments["preview"])
        self.assertEqual(arguments["manual_parameters"], {"gain_db": 3.4, "limiter_enabled": True})
        self.assertEqual(arguments["manual_failure_id"], "failure1")
        confirmation = arguments["manual_confirmation"]["line1"]
        scope = confirmation["scope"]
        self.assertTrue(scope["exception_confirmed"])
        self.assertEqual(scope["manual_parameters"], {"gain_db": 3.4, "limiter_enabled": True})
        self.assertEqual(scope["preview_sha256"], preview["export_sha256"])
        self.assertEqual(scope["source_sha256"], preview["source_sha256"])
        self.assertEqual(scope["component_sha256"], preview["component"]["sha256"])
        self.assertEqual(confirmation["scope_hash"], object_hash(scope))
        self.targets.assert_called_once()

    def test_cancelling_each_exception_never_submits_publication(self):
        for status, text in (("unmeasurable", "此音频无法验证综合响度"),
                             ("target_unmet", "此音频未达到目标响度")):
            with self.subTest(status=status):
                dialog = self.dialog()
                self.complete_preview(dialog, self.record(status=status))
                request_count = len(self.coordinator.requests)
                previous_source = dialog.player.audio_path
                observed = self.choose_exception(accept=False)
                dialog.export_button.click()
                self.assertEqual(len(observed), 1)
                self.assertEqual(observed[0]["text"], text)
                self.assertIn("目标：", observed[0]["details"])
                self.assertIn("实际真峰值：", observed[0]["details"])
                self.assertIn("所选增益：", observed[0]["details"])
                self.assertNotIn("实际增益：", observed[0]["details"])
                self.assertEqual(len(self.coordinator.requests), request_count)
                self.assertEqual(dialog.player.audio_path, previous_source)
                self.assertTrue(dialog.export_button.isEnabled())
                dialog.shutdown()
        self.targets.assert_not_called()

    def test_limiter_required_decline_never_changes_gain_or_publishes(self):
        dialog = self.dialog()
        dialog.gain_slider.setValue(34)
        dialog.export_button.click()
        self.assertTrue(dialog._job["export_after"])
        observed = self.choose_limiter(accept=False)
        self.coordinator.finish("job_1", {"items": [], "failures": [{
            "item_id": "line1", "category": "limiter_required", "error": "所选增益超峰值",
            "details": {"requested_gain_db": 3.4, "predicted_true_peak_dbtp": 2.22,
                "source_true_peak_dbtp": -1.18, "max_true_peak_dbtp": -1.}}]})
        self.assertEqual(len(observed), 1)
        self.assertEqual(dialog.gain_slider.value(), 34)
        self.assertEqual(dialog._requested_gain, 3.4)
        self.assertFalse(dialog.limiter_checkbox.isChecked())
        self.assertEqual(len(self.coordinator.requests), 1)
        self.assertIn("未改变所选增益", dialog.status.text())
        self.assertIn('"predicted_true_peak_dbtp": 2.22', dialog.details.toPlainText())
        self.targets.assert_not_called()

    def test_limiter_required_consent_retries_preview_without_auto_publication(self):
        dialog = self.dialog()
        dialog.gain_slider.setValue(34)
        dialog.export_button.click()
        observed = self.choose_limiter(accept=True)
        self.coordinator.finish("job_1", {"items": [], "failures": [{
            "category": "limiter_required", "error": "需要确认限幅", "details": {}}]})
        self.assertEqual(len(observed), 1)
        self.assertTrue(dialog.limiter_checkbox.isChecked())
        self.assertEqual(self.coordinator.requests[-1]["manual_parameters"],
            {"gain_db": 3.4, "limiter_enabled": True})
        self.assertTrue(self.coordinator.requests[-1]["preview"])
        self.assertFalse(dialog._job["export_after"])
        self.coordinator.finish("job_2", {"items": [self.record(requested=3.4, limiter=True)]})
        self.assertEqual(dialog.gain_slider.value(), 34)
        self.assertEqual(len(self.coordinator.requests), 2)
        self.assertEqual(dialog.player.play_requests, 1)
        self.assertIn("峰值限制开启", dialog.measurement_label.text())
        self.targets.assert_not_called()

    def test_limiter_checkbox_requires_consent_and_changes_cache_request(self):
        dialog = self.dialog()
        self.complete_preview(dialog, self.record())
        observed = self.choose_limiter(accept=False)
        dialog.limiter_checkbox.setChecked(True)
        self.assertEqual(len(observed), 1)
        self.assertFalse(dialog.limiter_checkbox.isChecked())
        self.assertTrue(dialog._preview_matches())
        self.choose_limiter(accept=True)
        dialog.limiter_checkbox.setChecked(True)
        self.assertFalse(dialog._preview_matches())
        self.assertEqual(dialog.source_combo.currentData(), "editing")
        dialog.preview_button.click()
        self.assertEqual(self.coordinator.requests[-1]["manual_parameters"],
            {"gain_db": 0., "limiter_enabled": True})
        self.coordinator.finish("job_2", {"items": [self.record(limiter=True)]})
        self.assertTrue(dialog._preview_matches())
        dialog.limiter_checkbox.setChecked(False)
        self.assertFalse(dialog._preview_matches())
        self.assertEqual(dialog.gain_slider.value(), 0)

    def test_limiter_and_gain_remember_each_failure_and_reset_restores_unprocessed_zero(self):
        dialog = self.dialog([self.failure(), self.failure(2)])
        dialog.gain_slider.setValue(34)
        self.choose_limiter(accept=True)
        dialog.limiter_checkbox.setChecked(True)
        dialog.failures_table.selectRow(1)
        self.assertEqual(dialog.gain_slider.value(), 0)
        self.assertFalse(dialog.limiter_checkbox.isChecked())
        dialog.gain_slider.setValue(-20)
        dialog.failures_table.selectRow(0)
        self.assertEqual(dialog.gain_slider.value(), 34)
        self.assertTrue(dialog.limiter_checkbox.isChecked())
        dialog.reset_button.click()
        self.assertEqual(dialog.gain_slider.value(), 0)
        self.assertEqual(dialog._requested_gain, 0.)
        self.assertFalse(dialog.limiter_checkbox.isChecked())
        self.assertEqual(len(self.coordinator.requests), 0)
        self.assertEqual(dialog.source_combo.currentData(), "editing")
        self.assertIn("未增加额外增益或限制处理", dialog.status.text())
        dialog.preview_button.click()
        self.assertEqual(self.coordinator.requests[-1]["manual_parameters"],
            {"gain_db": 0., "limiter_enabled": False})
        self.assertTrue(self.coordinator.requests[-1]["preview"])

    def test_old_gain_cap_result_is_not_displayed_as_current_effect(self):
        dialog = self.dialog()
        dialog.gain_slider.setValue(34)
        dialog.preview_button.click()
        old = self.record(requested=3.4)
        old["processing_identity"] = {"algorithm_id": "manual-true-peak-gain-cap-v1"}
        old["measurement"]["applied_gain_db"] = -.12
        self.coordinator.finish("job_1", {"items": [old]})
        self.assertEqual(dialog.gain_slider.value(), 34)
        self.assertEqual(dialog.source_combo.currentData(), "editing")
        self.assertEqual(dialog.player.play_requests, 0)

    def test_nonfinite_measurement_does_not_label_long_audio_as_too_short(self):
        failure = self.failure()
        failure["source_duration"] = 4.263
        dialog = self.dialog([failure])
        self.assertIn("音频有有效信号", dialog.failures_table.item(0, 3).text())
        self.assertNotIn("过短", dialog.failures_table.item(0, 3).text())

    def test_millisecond_display_is_opt_in_for_manual_player(self):
        from voicepack_ui.media_player import AudioPlayer
        with patch.object(manual_export_dialog, "AudioPlayer", AudioPlayer):
            dialog = self.dialog()
            self.assertEqual(dialog.player._display_clock(342), "00:00.342")
            dialog.player.set_audio(None)
            self.assertEqual(dialog.player.time_label.text(), "00:00.000 / 00:00.000")
        player = AudioPlayer()
        try:
            self.assertEqual(player._display_clock(342), "00:00")
        finally:
            player.shutdown()

    def test_only_success_for_the_matching_owner_emits_exported(self):
        dialog = self.dialog()
        preview = self.complete_preview(dialog, self.record(status="met"))
        received = []
        dialog.exported.connect(received.append)
        dialog.export_button.click()
        wrong_owner = dict(preview, preview=False, speaker_id="speaker2")
        self.coordinator.finish("job_2", {"items": [wrong_owner]})
        self.assertEqual(received, [])
        self.assertIn("归属", dialog.status.text())
        dialog.export_button.click()
        expected = dict(preview, preview=False, audio_path=str(self.project / "exports/event1.wav"))
        self.coordinator.signals.finished.emit("another_job", {"items": [expected]}, "")
        self.assertEqual(received, [])
        confirmation = self.coordinator.requests[-1]["manual_confirmation"]["line1"]
        self.assertFalse(confirmation["scope"]["exception_confirmed"])
        self.coordinator.finish("job_3", {"items": [expected]})
        self.assertEqual(received, [expected])
        self.assertFalse(dialog.export_button.isEnabled())

    def test_old_selection_and_cancelled_preview_do_not_replace_audio(self):
        first, second = self.failure(), self.failure(2)
        dialog = self.dialog([first, second])
        dialog.preview_button.click()
        dialog.failures_table.selectRow(1)
        current_source = dialog.player.audio_path
        self.coordinator.finish("job_1", {"items": [self.record(first)]})
        self.assertEqual(dialog.player.audio_path, current_source)
        self.assertEqual(dialog.player.play_requests, 0)
        dialog.preview_button.click()
        self.coordinator.finish("job_2", {"cancelled": True, "items": []})
        self.assertEqual(dialog.player.audio_path, current_source)
        self.assertEqual(dialog.player.play_requests, 0)

    def test_close_cancels_pending_job_and_ignores_late_callbacks(self):
        dialog = self.dialog()
        dialog.show()
        self.app.processEvents()
        dialog.preview_button.click()
        cancellation = self.coordinator.pending["job_1"]
        late_callback = dialog._finished
        dialog.close()
        self.assertTrue(cancellation.is_set())
        self.assertEqual(dialog.player.shutdown_calls, 1)
        status = dialog.status.text()
        original_source = dialog.player.audio_path
        self.coordinator.finish("job_1", {"items": [self.record()]})
        late_callback("job_1", {"items": [self.record()]}, "")
        self.assertEqual(dialog.status.text(), status)
        self.assertEqual(dialog.player.audio_path, original_source)
        self.assertEqual(dialog.player.play_requests, 0)


if __name__ == "__main__":
    unittest.main()
