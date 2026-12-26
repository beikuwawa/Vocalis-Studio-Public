"""Native track UI routing without model execution or media acceptance claims."""
import copy
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication

from tests.audio_track_fixtures import track_record_fixture
from tests import test_manual_export_integration as integration
from voicepack_ui import air_workspace, audio_workspace
from voicepack_ui.air_waveform import native_track_timeline, WaveformEditor
from voicepack_ui.audio_playback_source import delivery_record_is_current, resolve_playback_source
from voicepack_ui.export_controls import ExportPlaybackControls


class ImmutableTrackUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.fixture = integration.ManualExportIntegrationTests('runTest')
        self.fixture.app = self.app
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)

    def test_page_read_and_source_selection_call_restore_only(self):
        for kind in ('air', 'audio'):
            with self.subTest(page=kind):
                page, row, item = self.fixture.page(kind)
                page.export_settings_panel.dirty = False
                coordinator = SimpleNamespace(load_track=Mock(return_value='restore'),
                    ensure_prepared=Mock(side_effect=AssertionError('page entry must not prepare')),
                    prepare_delivery=Mock(return_value='format'))
                page.exporter = page.export_coordinator = coordinator
                workspace = air_workspace.AirVoicepackWorkspace if kind == 'air' else audio_workspace.AudioWorkspace
                self.assertEqual(workspace._load_track(page, item), 'restore')
                coordinator.load_track.assert_called_once()
                coordinator.ensure_prepared.assert_not_called()
                page._prepared_record.return_value = self.fixture.manual_record(item)
                if kind == 'air':
                    workspace._set_playback_source(page, 'preview')
                    self.assertEqual(list(page._playback_modes.values()), ['prepared'])
                    page._bind_playback.assert_called_once_with(row)
                    page._load_visible_waves.assert_called_once_with()
                    page._prepare_preview.assert_not_called()
                    coordinator.prepare_delivery.assert_not_called()
                else:
                    self.assertEqual(workspace._prepare_preview(page, item), 'format')
                    coordinator.prepare_delivery.assert_called_once()
                coordinator.ensure_prepared.assert_not_called()

    def test_future_sound_settings_do_not_schedule_preparation(self):
        for kind in ('air', 'audio'):
            with self.subTest(page=kind):
                page, row, item = self.fixture.page(kind)
                page._loading = False
                page.export_settings_panel.dirty = False
                workspace = air_workspace.AirVoicepackWorkspace if kind == 'air' else audio_workspace.AudioWorkspace
                workspace._export_settings_changed(page)
                page._ensure_prepared.assert_not_called()
                (page._bind_playback if kind == 'air' else page._select_output).assert_called_once()

    def test_crop_submits_current_native_frames_and_leaves_raw_record_unchanged(self):
        page, row, item = self.fixture.page('air')
        track = track_record_fixture(item, self.fixture.project / 'base.wav', 'b' * 64,
            rate=24000, frames=2400)
        page._prepared_record.return_value = track
        page._expanded = row['trigger_id']
        page._edit_busy = False
        page._selection_changed = Mock()
        page.wave = SimpleNamespace(selection=(240, 480), clear_selection=Mock())
        page.player.stop = Mock()
        coordinator = SimpleNamespace(refresh_track=Mock(), ensure_prepared=Mock())
        page.exporter = coordinator
        jobs = []
        page._job = lambda worker, completed, **flags: jobs.append((worker, completed, flags))
        raw = copy.deepcopy(row['current_audio'])
        updated = copy.deepcopy(track)
        updated.update(edit_revision=1, export_sha256='c' * 64)
        updated['edit_state']['segments'] = [[240, 480]]
        updated['clip_specification']['frames'] = 240
        updated['frame_count'] = 240
        with patch.object(air_workspace, 'commit_track_edit', return_value=updated) as commit:
            air_workspace.AirVoicepackWorkspace.trim(page, 'keep')
            commit.assert_not_called()
            self.assertTrue(jobs[0][2]['writing'])
            result = jobs[0][0]()
            commit.assert_called_once_with(page.project, item, track, 'keep', selection=(240, 480))
            jobs[0][1](result)
        self.assertEqual(row['current_audio'], raw)
        self.assertEqual(native_track_timeline(updated), (240, 24000))
        coordinator.refresh_track.assert_called_once_with(page.project, item, updated)
        coordinator.ensure_prepared.assert_not_called()
        page._ensure_prepared.assert_not_called()

    def test_processed_base_defines_wave_coordinates_after_delivery_conversion(self):
        _, _, item = self.fixture.page('air')
        track = track_record_fixture(item, 'processed24k.wav', 'b' * 64, rate=24000, frames=2400)
        track['edit_state']['segments'] = [[100, 400], [900, 1200]]
        track['clip_specification']['frames'] = 600
        track['frame_count'] = 600
        self.assertEqual(native_track_timeline(track), (600, 24000))
        editor = WaveformEditor()
        self.addCleanup(editor.deleteLater)
        editor.resize(416, 90)
        frames, rate = native_track_timeline(track)
        editor.set_wave({'frames': frames, 'sample_rate': rate, 'peaks': []})
        self.assertEqual(editor.frame_at(208), 300)

    def test_existing_track_error_has_no_sound_retry(self):
        controls = ExportPlaybackControls()
        self.addCleanup(controls.deleteLater)
        controls.set_retry_state({'state': 'error', 'track_id': 'saved-base'})
        self.assertTrue(controls.retry_button.isHidden())
        controls.set_retry_state({'state': 'error', 'locked_track': True})
        self.assertTrue(controls.retry_button.isHidden())

    def test_structured_peak_worker_error_opens_delivery_choice_once(self):
        for kind in ('air', 'audio'):
            with self.subTest(page=kind):
                page, row, item = self.fixture.page(kind)
                page._handle_track_peak_failure = Mock()
                failure = dict(item_id=item['item_id'], category='track_peak_exceeded',
                    native_specification={'sample_rate': 24000, 'channels': 1})
                self.fixture.finish(kind, page, {'items': [], 'failures': [failure]}, '真峰值超限')
                self.fixture.pump_timers()
                page._handle_track_peak_failure.assert_called_once()
                page.open_manual_export.assert_not_called()
                page._ensure_prepared.assert_not_called()

    def test_delivery_identity_rejects_stale_format_or_edit_but_keeps_native_clip(self):
        _, _, item = self.fixture.page('air')
        track = self.fixture.manual_record(item)
        preview = dict(track, source_track_sha256=track['export_sha256'],
            delivery_specification={'sample_rate': 48000, 'channels': 1})
        changed_sound = dict(self.fixture.settings, target_lufs=-18, max_true_peak_dbtp=-8)
        self.assertTrue(delivery_record_is_current(preview, track, changed_sound))
        for settings, current in ((dict(changed_sound, sample_rate=16000), track),
                                  (self.fixture.settings, dict(track, edit_revision=1))):
            with self.subTest(rate=settings['sample_rate'], revision=current['edit_revision']):
                self.assertFalse(delivery_record_is_current(preview, current, settings))
                result = resolve_playback_source('preview', item, settings, current,
                    export_record=preview, preview_record=preview)
                self.assertEqual(result['role'], 'prepared')
                self.assertEqual(result['path'], current['audio_path'])
                self.assertEqual(result['edit_revision'], current['edit_revision'])
                self.assertIn('旧导出版本待更新', result['message'])

    def test_native_peak_choice_retries_delivery_without_saving_sound_settings(self):
        for kind in ('air', 'audio'):
            with self.subTest(page=kind):
                page, row, item = self.fixture.page(kind)
                page._start_export = Mock()
                module = air_workspace if kind == 'air' else audio_workspace
                workspace = module.AirVoicepackWorkspace if kind == 'air' else module.AudioWorkspace
                failure = dict(category='track_peak_exceeded', item_id=item['item_id'],
                    native_specification={'sample_rate': 24000, 'channels': 2})
                with patch.object(module, 'choose_track_peak_action', return_value='native'):
                    workspace._handle_track_peak_failure(page, failure, {'destination': 'delivery'})
                arguments = page._start_export.call_args
                self.assertEqual(arguments.kwargs['delivery_settings_override'],
                    dict(sample_rate=None, channels=2, format='wav', encoding='pcm_s16le'))
                from voicepack_backend.export_settings import validate_export_settings
                self.assertIsNone(validate_export_settings({**self.fixture.settings,
                    **arguments.kwargs['delivery_settings_override']})['sample_rate'])
                page._ensure_prepared.assert_not_called()


if __name__ == '__main__':
    unittest.main()
