"""Two dispatch checks only; actual WAV adoption is tested at its backend boundary."""
import copy
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from voicepack_ui.air_workspace import AirVoicepackWorkspace


class AirCompletedCurrentTrackTests(unittest.TestCase):
    def page(self):
        page = SimpleNamespace(_closed=False, project=Path('isolated project'),
            project_id='project', speaker_id='speaker', _active_language='zh', _view_generation=1,
            _completed_snapshot={'checking': False, 'completed': {'vws_ahead': {
                'state': 'completed', 'path': 'isolated project/exports/vws_ahead.wav',
                'fingerprint': [1, 2, 3, 4, 5]}}}, _completed_problems={},
            _completed_attempts=set(), _completed_jobs={}, _writes=0, _edit_busy=False,
            _export_id='', _text_pending={}, delegate=SimpleNamespace(_active_editor=None),
            wave=SimpleNamespace(selection=None, setEnabled=Mock()), summary=Mock(), config={'category': 'air'},
            manager=Mock(), export_settings_panel=Mock(), player=Mock(), playback_controls=Mock(),
            exporter=Mock(), _set_store=Mock(), expand_row=Mock(), _playback_trigger='vws_ahead')
        page.manager.has_active.return_value = False
        page.export_settings_panel.values.return_value = {}
        page._job = Mock()
        return page

    def test_completed_empty_slot_dispatches_once_and_returns_to_current_track(self):
        page = self.page()
        row = {'trigger_id': 'vws_ahead', 'filename': 'vws_ahead.wav', 'current_audio': None}
        result = {'store': {'project_id': 'project'}, 'item': {'item_id': 'vws_ahead'},
                  'track': {'base_id': 'private-base', 'state': 'ready'}}
        with patch('voicepack_backend.land_audio.adopt_completed_export', return_value=result) as adopt:
            self.assertTrue(AirVoicepackWorkspace._adopt_completed_row(page, row))
            self.assertTrue(AirVoicepackWorkspace._adopt_completed_row(page, row))
            self.assertEqual(page._job.call_count, 1)
            work, done = page._job.call_args.args
            done(work())
        self.assertEqual(adopt.call_count, 1)
        page.exporter.refresh_track.assert_called_once_with(page.project, result['item'], result['track'])
        page.expand_row.assert_not_called()  # Completion refresh does not open the editor.
        page.player.replay.assert_not_called()

    def test_pending_selection_keeps_current_audio_without_dispatch(self):
        page = self.page()
        page.wave.selection = (10, 50)
        row = {'trigger_id': 'vws_ahead', 'filename': 'vws_ahead.wav',
               'current_audio': {'audio_id': 'old', 'sha256': 'original'}}
        original = copy.deepcopy(row)
        self.assertFalse(AirVoicepackWorkspace._adopt_completed_row(page, row))
        self.assertEqual(row, original)
        page._job.assert_not_called()
        page.exporter.ensure_prepared.assert_not_called()


if __name__ == '__main__':
    unittest.main()
