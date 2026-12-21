"""Workspace method integration with real Qt timers and no model/task startup."""
from __future__ import annotations

import copy
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTableWidget, QTableWidgetItem, QWidget

from voicepack_backend.audio_export import item_export_key
from voicepack_backend.audio_processing import settings_hash
from voicepack_backend.export_settings import export_defaults
from voicepack_backend.manual_audio_processing import manual_identity
from voicepack_ui import air_workspace, audio_workspace
from tests.audio_track_fixtures import track_record_fixture


class _Player:
    def __init__(self):
        self.audio_path = None
        self._expected_sha256 = ""
        self._private_copy = False
        self.calls = []

    def set_audio(self, path, *, expected_sha256="", private_copy=False):
        self.audio_path = Path(path).resolve() if path else None
        self._expected_sha256 = expected_sha256
        self._private_copy = private_copy
        self.calls.append((path, expected_sha256))

    def set_time_precision_ms(self, enabled):
        self._time_precision_ms = bool(enabled)


class _PlaybackControls:
    def __init__(self, parent):
        self.retry_button = QPushButton(parent)
        self.source = ""
        self.text = ""

    def set_source(self, source):
        self.source = source

    def message(self, text):
        self.text = text

    def set_retry_state(self, record, *, enabled=True):
        self.retry_button.setVisible(bool(record and record.get('state') in ('pending', 'error')))
        self.retry_button.setEnabled(enabled)

    def show(self):
        pass


class ManualExportIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="manual integration 中文 space ")
        self.project = Path(self.temporary.name)
        self.settings = export_defaults()
        self.host = QWidget()

    def tearDown(self):
        self.pump_timers()
        self.host.close()
        self.host.deleteLater()
        self.app.processEvents()
        self.temporary.cleanup()

    @staticmethod
    def pump_timers():
        # Workspace recovery is dispatched via QTimer after a batch completes.
        loop = QEventLoop()
        QTimer.singleShot(1, loop.quit)
        loop.exec()

    def page(self, kind, *, preview=False):
        item = {"item_id": "trigger1" if kind == "air" else "line1", "status": "succeeded",
            "audio_path": str(self.project / "speakers/speaker1/audio/generated/task1/source.wav"),
            "filename": "event.wav", "text": "测试台词", "sha256": "a" * 64,
            "speaker_id": "speaker1", "task_id": "task1", "audio_id": "audio1", "text_revision": 1}
        row = {"trigger_id": "trigger1", "filename": "event.wav", "text": "测试台词",
            "status": "completed", "current_audio": copy.deepcopy(item)}
        page = SimpleNamespace(project=self.project, project_id="project1", speaker_id="speaker1",
            config={"category": "air" if kind == "air" else "land", "language": "zh"},
            _closed=False, _export_id="export1", _export_submitting=False,
            _active_language="zh", _view_generation=0,
            _task_id="task1", _playback_modes={}, _effect_previews={}, _result_items=[item],
            _gate=Mock(), _refresh_task=Mock(), _select_output=Mock(), _bind_playback=Mock(),
            _load_visible_waves=Mock(), _ensure_prepared=Mock(), _load_track=Mock(), _prepare_preview=Mock(),
            _prepared_record=Mock(return_value=None),
            _preparations_settled=Mock(),
            model=Mock(),
            open_manual_export=Mock(), _rows=lambda: [row], _current_playback_row=lambda: row,
            _current_output_item=lambda: item, language=SimpleNamespace(currentData=lambda: "zh"),
            result_combo=SimpleNamespace(currentData=lambda: item["audio_path"]),
            summary=QLabel(self.host), export_status=QLabel(self.host), output_path=QLabel(self.host),
            save_audio_button=QPushButton(self.host), playback_controls=_PlaybackControls(self.host),
            export_settings_panel=SimpleNamespace(values=lambda: copy.deepcopy(self.settings)), player=_Player())
        page.items_table = QTableWidget(1, 4, self.host)
        page.items_table.setItem(0, 0, QTableWidgetItem('生成成功'))
        page.exporter = page.export_coordinator = SimpleNamespace()
        page._audio_item = lambda selected: air_workspace.AirVoicepackWorkspace._audio_item(page, selected)
        page._playback_descriptor = (lambda selected: air_workspace.AirVoicepackWorkspace._playback_descriptor(page, selected)) if kind == 'air' else (lambda selected, **kwargs: audio_workspace.AudioWorkspace._playback_descriptor(page, selected, **kwargs))
        page._refresh_output_statuses = lambda items=None: audio_workspace.AudioWorkspace._refresh_output_statuses(page, items)
        export_item = page._audio_item(row) if kind == "air" else copy.deepcopy(item)
        page._export_jobs = {"export1": {"project": self.project, "speaker_id": "speaker1", "task_id": "task1",
            "preview": preview, "items": [export_item], "settings": copy.deepcopy(self.settings)}}
        return page, row, export_item

    def failure(self, number=1, *, remediable=True, persisted=True):
        return {"failure_id": "failure%d" % number if persisted else "", "status": "pending",
            "project_id": "project1", "item_id": "line%d" % number,
            "category": "valid_unmeasurable_loudness" if remediable else "source_error",
            "remediable": remediable, "error": "综合响度不可测" if remediable else "源路径不存在"}

    @staticmethod
    def finish(kind, page, result, error=""):
        workspace = air_workspace.AirVoicepackWorkspace if kind == "air" else audio_workspace.AudioWorkspace
        workspace._export_finished(page, "export1", result, error)

    def manual_record(self, item):
        audio = self.project / "exports/event.wav"
        audio.parent.mkdir(parents=True, exist_ok=True)
        audio.write_bytes(b"explicit player-routing fixture, not a media acceptance")
        return {**copy.deepcopy(item), **track_record_fixture(item, audio, 'b' * 64, preparation_id='prepared-test'),
            "project_id": "project1", "source_sha256": item["sha256"],
            "audio_path": str(self.project / "exports/event.wav"), "export_sha256": "b" * 64,
            "state": "ready", "preparation_id": "prepared-test",
            "manual_adjustment": True, "export_label": "手动调整 · 综合响度不可测",
            "processing_identity": manual_identity(), "settings_hash": settings_hash(self.settings)}

    def test_single_and_batch_open_one_window_with_only_eligible_failures(self):
        for kind in ("air", "audio"):
            for count in (1, 3):
                with self.subTest(page=kind, failed=count):
                    page, _, _ = self.page(kind)
                    eligible = [self.failure(index) for index in range(1, count + 1)]
                    failures = eligible + [self.failure(90, remediable=False), self.failure(91, persisted=False)]
                    self.finish(kind, page, {"items": [], "failures": failures})
                    page.open_manual_export.assert_not_called()
                    self.pump_timers()
                    page.open_manual_export.assert_called_once_with(eligible)

    def test_cancelled_or_path_failure_never_auto_opens(self):
        cases = ((False, True, [self.failure()], ""),
                 (False, False, [self.failure(remediable=False)], ""),
                 (False, False, [self.failure(persisted=False)], ""),
                 (False, False, [self.failure()], "导出目录不可写"))
        for kind in ("air", "audio"):
            for preview, cancelled, failures, error in cases:
                with self.subTest(page=kind, preview=preview, cancelled=cancelled, error=error):
                    page, _, _ = self.page(kind, preview=preview)
                    self.finish(kind, page, {"items": [], "failures": failures, "cancelled": cancelled}, error)
                    self.pump_timers()
                    page.open_manual_export.assert_not_called()

    def test_context_change_before_timer_prevents_old_project_popup(self):
        for kind in ("air", "audio"):
            with self.subTest(page=kind):
                page, _, _ = self.page(kind)
                self.finish(kind, page, {"items": [], "failures": [self.failure()]})
                page.project = self.project / "other_project"
                page.speaker_id = "speaker2"
                self.pump_timers()
                page.open_manual_export.assert_not_called()

    def test_manual_callback_requires_current_owner_and_source(self):
        for kind in ("air", "audio"):
            with self.subTest(page=kind):
                page, row, item = self.page(kind)
                workspace = air_workspace.AirVoicepackWorkspace if kind == "air" else audio_workspace.AudioWorkspace
                record = self.manual_record(item)
                for field, value in (("project_id", "other_project"), ("speaker_id", "speaker2"), ("task_id", "task2")):
                    with self.subTest(owner_field=field):
                        workspace._manual_exported(page, dict(record, **{field: value}))
                        self.assertEqual(page._playback_modes, {})
                        page._bind_playback.assert_not_called()
                        page._select_output.assert_not_called()
                source = row["current_audio"] if kind == "air" else page._result_items[0]
                source["sha256"] = "c" * 64
                workspace._manual_exported(page, record)
                self.assertEqual(page._playback_modes, {})
                page._bind_playback.assert_not_called()
                page._select_output.assert_not_called()
                status = page.summary if kind == "air" else page.export_status
                self.assertIn("待更新", status.text())
                source["sha256"] = record["source_sha256"]
                workspace._manual_exported(page, record)
                key = item_export_key(item, page.speaker_id, page._task_id)
                self.assertEqual(page._playback_modes[key], "prepared")
                (page._bind_playback if kind == "air" else page._select_output).assert_called_once()

    def test_manual_record_keeps_confirmed_sound_after_future_settings_change_in_both_players(self):
        for kind in ("air", "audio"):
            with self.subTest(page=kind):
                self.settings = export_defaults()
                page, row, item = self.page(kind)
                record = self.manual_record(item)
                page._prepared_record.return_value = record
                page._playback_modes[item_export_key(item, page.speaker_id, page._task_id)] = 'export'
                module = air_workspace if kind == "air" else audio_workspace
                with patch.object(module, "get_export_record", return_value=record):
                    if kind == "air":
                        air_workspace.AirVoicepackWorkspace._bind_playback(page, row)
                    else:
                        audio_workspace.AudioWorkspace._select_output(page)
                    self.assertIn("已正式导出", page.playback_controls.text)
                    self.assertNotIn("待更新", page.playback_controls.text)
                    self.assertEqual(page.player._expected_sha256, record["export_sha256"])
                    self.assertTrue(page.player._private_copy, "导出模式使用内容一致的私有试听副本，释放正式文件")
                    self.assertTrue(page.player._time_precision_ms, "手动导出后的超短试听显示毫秒")
                    self.settings["target_lufs"] = -15.
                    if kind == "air":
                        air_workspace.AirVoicepackWorkspace._bind_playback(page, row)
                    else:
                        audio_workspace.AudioWorkspace._select_output(page)
                    self.assertNotIn("待更新", page.playback_controls.text)
                    self.assertEqual(page.player.audio_path, Path(record['audio_path']).resolve())
                    page._ensure_prepared.assert_not_called()


if __name__ == "__main__":
    unittest.main()
