"""Read-only collapsed summaries from existing completion snapshots only."""
import copy
import os
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import Qt
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication

from voicepack_ui.land_workspace import LandTreeModel
from voicepack_ui.tools_workbench import _ToolTriggerModel


class FoldedExportSummaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def check_model(self, factory):
        model = factory()
        row = {'item_id': 'slot', 'section': 'crew', 'group_id': 'artillery',
               'family_id': 'family', 'stem': 'fixture', 'filename': 'fixture.wav',
               'text': '用户未保存文字', 'status': 'incomplete', 'current_audio': None}
        model.set_store({'order': ['slot'], 'items': {'slot': row}})
        before = copy.deepcopy(model.items)
        resets, changes = QSignalSpy(model.modelReset), QSignalSpy(model.dataChanged)
        completed = {'path': 'D:/isolated/all/fixture.wav', 'fingerprint': [1, 2, 3, 4, 5]}
        model.set_export_completion({'completed': {'slot': completed}})
        self.assertEqual(model.completion_summary(model.items['slot']), '已有成品')
        self.assertEqual(model.state(model.items['slot']), 'incomplete')
        self.assertFalse(model.ready(model.items['slot']))
        self.assertEqual(model.items, before)
        self.assertEqual(model.waves, {})
        self.assertEqual(resets.count(), 0)
        self.assertEqual(changes.count(), 2)
        self.assertEqual([changes.at(i)[0].column() for i in range(2)], [0, 2])
        self.assertEqual(model.index_for_slot('slot').data(), 'fixture.wav')
        self.assertEqual(model.index_for_slot('slot').data(Qt.ItemDataRole.UserRole + 3), '已有成品')

        # Membership alone is unchanged; new file identity still refreshes the
        # summary/tooltip, without reading it or resetting an active editor.
        replacement = dict(completed, fingerprint=[1, 2, 3, 4, 6])
        model.set_export_completion({'completed': {'slot': replacement}})
        self.assertEqual(changes.count(), 4)
        self.assertEqual(model.items, before)
        model.set_export_completion({'incomplete': {'slot': 'missing'}})
        self.assertEqual(model.completion_summary(model.items['slot']), '成品未就绪')
        model.set_export_completion({'unknown': {'slot': 'access denied'}})
        self.assertEqual(model.completion_summary(model.items['slot']), '成品待核验')
        self.assertIn('access denied', model.index_for_slot('slot').data(Qt.ItemDataRole.ToolTipRole))

        # A private/internal track that has not been exported is not broken.
        model.items['slot']['current_audio'] = {'metadata': {}}
        model.states['slot'] = {'state': 'ready'}
        wave = {'peaks': [[-.2, .3]], 'frames': 100, 'sample_rate': 1000}
        model.waves['slot'] = copy.deepcopy(wave)
        model.set_export_completion({'incomplete': {'slot': 'missing'}})
        self.assertEqual(model.completion_summary(model.items['slot']), '')
        self.assertTrue(model.ready(model.items['slot']))
        self.assertEqual(model.folded_wave(model.items['slot']), wave)

        # Only a previously adopted completed-export waveform is concealed by
        # changed/missing directory evidence; its actual cache is untouched.
        model.items['slot']['current_audio']['metadata']['completed_export'] = completed
        self.assertEqual(model.folded_wave(model.items['slot']), {})
        self.assertEqual(model.waves['slot'], wave)
        model.set_export_completion({'completed': {'slot': replacement}})
        self.assertEqual(model.folded_wave(model.items['slot']), {})
        model.set_export_completion({'completed': {'slot': completed}})
        self.assertEqual(model.folded_wave(model.items['slot']), wave)
        model.set_export_completion({})
        self.assertEqual(model.completion_summary(model.items['slot']), '')
        self.assertEqual(resets.count(), 0)
        model.deleteLater()

    def test_land_collapsed_observations_do_not_adopt_or_change_track_state(self):
        self.check_model(LandTreeModel)

    def test_tools_collapsed_observations_preserve_filename_and_track_state(self):
        self.check_model(_ToolTriggerModel)


if __name__ == '__main__':
    unittest.main()
