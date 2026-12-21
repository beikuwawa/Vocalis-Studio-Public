"""Real Qt selection events and existing UI guards, without files or models."""
import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from voicepack_ui.air_waveform import WaveformEditor
from voicepack_ui.air_workspace import AirVoicepackWorkspace
from voicepack_ui.land_workspace import LandVoicepackWorkspace
from voicepack_ui.tools_workbench import _ToolWaveform


class WaveformSelectionClearTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_click_clear_synchronizes_state_signal_and_existing_guards(self):
        for name, factory in (('WaveformEditor', WaveformEditor),
                              ('_ToolWaveform', lambda: _ToolWaveform('Empty test track'))):
            with self.subTest(component=name):
                wave = factory()
                self.addCleanup(wave.close)
                wave.resize(400, 100)
                wave.set_wave({'frames': 48000, 'sample_rate': 48000,
                               'peaks': [(-.3, .4)] * 40})
                wave.show()
                self.app.processEvents()
                changes = []
                wave.selectionChanged.connect(changes.append)
                QTest.mousePress(wave, Qt.MouseButton.LeftButton, pos=QPoint(40, 40))
                QTest.mouseMove(wave, QPoint(220, 40))
                QTest.mouseRelease(wave, Qt.MouseButton.LeftButton, pos=QPoint(220, 40))
                selection = wave.selection
                self.assertIsNotNone(selection)
                self.assertGreater(selection[1], selection[0])
                QTest.mouseMove(wave, QPoint(260, 40))  # Hover must not discard a real selection.
                self.assertEqual(wave.selection, selection)

                air = SimpleNamespace(_expanded='old', _edit_busy=False, wave=wave,
                    summary=Mock(), animation=Mock(), model=SimpleNamespace(rows=[]))
                AirVoicepackWorkspace.expand_row(air, '')
                air.animation.stop.assert_not_called()  # A real selection stays protected.

                land = SimpleNamespace(_active_slot='old', _busy=False, wave=wave,
                    model=SimpleNamespace(items={'old': {}, 'next': {'stem': 'next'}}),
                    set_error=Mock(), select_slot=Mock(), player=Mock(), _apply_playback=Mock(),
                    editor=Mock(), delegate=SimpleNamespace(expanded_slot=''), edit_title=Mock(),
                    slot_selected=Mock(), _refresh_actions=Mock(), tree=Mock())
                self.assertFalse(LandVoicepackWorkspace._activate_slot(land, 'next'))
                self.assertEqual(land._active_slot, 'old')

                # A plain click after dragging used to leave a hidden (n, n)
                # tuple. Assert both the press and release states, not just paint.
                changes.clear()
                QTest.mousePress(wave, Qt.MouseButton.LeftButton, pos=QPoint(300, 45))
                self.assertIsNone(wave.selection)
                cleared_on_press = changes[-1:] == [None]
                QTest.mouseRelease(wave, Qt.MouseButton.LeftButton, pos=QPoint(300, 45))
                self.assertIsNone(wave.selection)
                self.assertTrue(cleared_on_press, 'press must notify the cleared selection immediately')
                self.assertIsNone(wave._anchor)
                self.assertIsNone(changes[-1])
                self.assertEqual((wave.frames, wave.rate), (48000, 48000))

                # The existing guards are kept; once selection is really clear
                # they permit close/switch without pressing Reset again.
                # Missing row makes expand_row return before layout mutation.
                air._expanded = ''
                AirVoicepackWorkspace.expand_row(air, 'not-present')
                air.animation.stop.assert_called_once()
                land.editor.isVisible.return_value = False
                self.assertTrue(LandVoicepackWorkspace._activate_slot(land, 'next'))
                self.assertEqual(land._active_slot, 'next')
                land.editor.show.assert_not_called()

                air.animation.stop.reset_mock()
                air._edit_busy = True
                AirVoicepackWorkspace.expand_row(air, 'next')
                air.animation.stop.assert_not_called()  # In-flight edits still block switching.
                land._active_slot, land._busy = 'old', True
                self.assertFalse(LandVoicepackWorkspace._activate_slot(land, 'next'))
                self.assertEqual(land._active_slot, 'old')


if __name__ == '__main__':
    unittest.main()
