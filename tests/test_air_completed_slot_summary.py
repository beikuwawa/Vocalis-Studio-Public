"""Collapsed status uses the monitor snapshot; no files, adoption or waves."""
import copy
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from PySide6.QtCore import Qt

from voicepack_backend.ui_i18n import tr
from voicepack_ui.air_workspace import AirTableModel, AirDelegate, AirVoicepackWorkspace


class AirCompletedSlotSummaryTests(unittest.TestCase):
    def setUp(self):
        self.model = AirTableModel()
        self.row = {'trigger_id': 'vws_ahead', 'filename': 'vws_ahead.wav',
                    'text': 'unchanged text', 'status': 'incomplete', 'current_audio': None}
        self.model.replace_rows([self.row])
        self.changes, self.resets, self.edits = [], [], []
        self.model.dataChanged.connect(lambda *args: self.changes.append(args))
        self.model.modelReset.connect(lambda: self.resets.append(True))
        self.model.textEdited.connect(lambda *args: self.edits.append(args))

    @staticmethod
    def completed(stamp=5):
        return {'completed': {'vws_ahead': {'path': 'mapped/all/vws_ahead.wav',
                    'fingerprint': [1, 2, 3, 4, stamp]}},
                'unknown': {}, 'incomplete': {}, 'checking': False}

    def label(self):
        return AirDelegate.empty_wave_label(self.model.rows[0],
            self.model.wave_states.get('vws_ahead'), self.model.completion_state('vws_ahead'))

    def test_completion_event_updates_unselected_collapsed_row_without_wave_or_adoption(self):
        page = SimpleNamespace(_closed=False, project=Path('not-opened'), model=self.model,
            _current_playback_row=lambda: None, _adopt_completed_row=Mock(),
            _load_visible_waves=Mock())
        snapshot = self.completed()
        AirVoicepackWorkspace._completed_changed(page, snapshot)
        self.assertEqual(self.label(), tr('已有成品'))
        self.assertIn(tr('已有成品'), self.model.index(0, 0).data())
        self.assertIn('mapped/all/vws_ahead.wav', self.model.index(0, 0).data(Qt.ToolTipRole))
        self.assertEqual(self.model.rows, [self.row])
        self.assertEqual((self.model.waves, self.model.wave_states), ({}, {}))
        self.assertEqual((self.resets, self.edits), ([], []))
        page._adopt_completed_row.assert_not_called()
        page._load_visible_waves.assert_not_called()
        count = len(self.changes)
        AirVoicepackWorkspace._completed_changed(page, copy.deepcopy(snapshot))
        self.assertEqual(len(self.changes), count)

    def test_replacement_and_missing_snapshots_refresh_summary_without_mutating_row(self):
        self.model.set_export_completion(self.completed())
        count = len(self.changes)
        self.model.set_export_completion(self.completed(6))
        self.assertGreater(len(self.changes), count, 'same membership replacement must repaint')
        self.model.set_export_completion({'completed': {}, 'unknown': {'vws_ahead': 'read denied'}})
        self.assertEqual(self.label(), tr('成品待核验'))
        self.assertIn('read denied', self.model.index(0, 0).data(Qt.ToolTipRole))
        self.model.set_export_completion({'completed': {}, 'incomplete': {'vws_ahead': 'removed'}})
        self.assertEqual(self.label(), tr('成品未就绪'))
        self.assertNotIn(tr('已有成品'), self.model.index(0, 0).data())
        self.assertEqual(self.model.rows, [self.row])
        self.assertEqual(self.model.waves, {})
        self.assertEqual((self.resets, self.edits), ([], []))


if __name__ == '__main__':
    unittest.main()
