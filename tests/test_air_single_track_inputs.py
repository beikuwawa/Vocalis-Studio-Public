"""Only row selection and explicit single-audio input wiring; no model or DSP."""
import copy
import os
from pathlib import Path
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QAbstractItemView

from voicepack_ui.air_workspace import AirDelegate, AirTableModel, AirTableView, AirVoicepackWorkspace


class AirSingleTrackInputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def table(self):
        model, table = AirTableModel(), AirTableView()
        table.setModel(model)
        delegate = AirDelegate(model, table)
        table.setItemDelegate(delegate)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        model.replace_rows([{'trigger_id': 'trigger' + str(i), 'filename': f'trigger{i}.wav',
            'text': 'unchanged', 'status': 'completed', 'ready': True, 'current_audio': None} for i in range(4)])
        table.resize(920, 500)
        for number in range(4):
            table.setColumnWidth(number, 200)
        table.show()
        self.app.processEvents()
        self.addCleanup(table.close)
        return model, table, delegate

    def test_windows_row_selection_has_no_checks_and_export_ignores_legacy_checks(self):
        model, table, delegate = self.table()
        actions = []
        delegate.action.connect(lambda *args: actions.append(args))

        def click(row, modifier=Qt.KeyboardModifier.NoModifier, column=0):
            QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, modifier,
                table.visualRect(model.index(row, column)).center())
            self.app.processEvents()

        def selected():
            return sorted(index.row() for index in table.selectionModel().selectedRows())

        self.assertIsNone(model.index(0, 0).data(Qt.ItemDataRole.CheckStateRole))
        self.assertFalse(model.index(0, 0).flags() & Qt.ItemFlag.ItemIsUserCheckable)
        click(0)
        click(2, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(selected(), [0, 2])
        click(2, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(selected(), [0])
        click(1)
        click(3, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(selected(), [1, 2, 3])
        click(0, Qt.KeyboardModifier.ControlModifier, column=3)
        self.assertEqual(selected(), [0, 1, 2, 3])
        click(0, Qt.KeyboardModifier.ControlModifier, column=2)
        self.assertEqual(selected(), [1, 2, 3])
        self.assertEqual(actions, [], 'selection must not start generate, play, or expand')
        model.checked = {'trigger0'}  # Old in-memory state is ignored.
        page = SimpleNamespace(model=model, table=table, _rows=lambda: model.rows,
                               _start_export=Mock(), summary=Mock())
        AirVoicepackWorkspace.export_rows(page, selected=True)
        self.assertEqual([row['trigger_id'] for row in page._start_export.call_args.args[0]],
                         ['trigger1', 'trigger2', 'trigger3'])
        model.setData(model.index(1, 1), 'new text')
        self.assertEqual(model.rows[1]['text'], 'new text')

    def test_single_local_audio_drop_targets_the_explicit_wave_row_only(self):
        model, table, _delegate = self.table()
        table.allow_import = True
        imports = []
        table.audioDropped.connect(lambda *args: imports.append(args))
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile('D:/isolated/source.wav')])

        def drop(column):
            event = QDropEvent(QPointF(table.visualRect(model.index(2, column)).center()),
                Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            table.dropEvent(event)
            return event.isAccepted()

        self.assertFalse(drop(1))
        self.assertTrue(drop(2))
        self.assertEqual(imports, [('trigger2', 'D:/isolated/source.wav')])
        table.allow_import = False
        self.assertFalse(drop(2))
        self.assertEqual(len(imports), 1)

    def test_only_explicit_preview_clicks_request_expansion_not_selection_or_actions(self):
        model, table, delegate = self.table()
        model.rows[0]['current_audio'] = {'audio_id': 'audio0'}
        page = SimpleNamespace(model=model, table=table, delegate=delegate,
            _expanded='', _playback_trigger='', _edit_busy=False,
            wave=SimpleNamespace(selection=None), summary=Mock(), player=Mock(),
            _rows=lambda: model.rows, _adopt_completed_row=Mock(return_value=False),
            _clear_playback=Mock(), _bind_playback=Mock(), generate_one=Mock(), export_rows=Mock())
        page._selected_track = MethodType(AirVoicepackWorkspace._selected_track, page)
        page.row_action = MethodType(AirVoicepackWorkspace.row_action, page)
        revealed = []
        def reveal(identity):
            revealed.append(identity)
            page._expanded = delegate.expanded = identity
        page.expand_row = reveal
        table.selectionModel().currentRowChanged.connect(lambda current, previous: page._selected_track(current, previous))
        delegate.action.connect(lambda identity, action: page.row_action(identity, action))
        delegate.can_generate = True

        def click(row, column=0, fraction=.5, modifier=Qt.KeyboardModifier.NoModifier):
            rect = table.visualRect(model.index(row, column))
            point = rect.center()
            point.setX(rect.left() + round(rect.width() * fraction))
            QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, modifier, point)
            self.app.processEvents()

        click(0)
        click(1, 1)
        click(0, 3, 1 / 6)  # explicit Play
        page.player.replay.assert_called_once()
        click(1, 3)  # explicit Generate, no existing audio/confirmation
        page.generate_one.assert_called_once_with('trigger1', overwrite=True)
        click(0, 3, 5 / 6)  # explicit Export
        page.export_rows.assert_called_once_with(ids=['trigger0'])
        self.assertEqual(revealed, [])
        click(0, 2)
        self.assertEqual(revealed, ['trigger0'])
        binds = page._bind_playback.call_count
        page.wave.selection = (2, 8)
        click(2)  # selection is independent of the open/current edit
        click(3, 1)
        click(1, 2, modifier=Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(page._expanded, 'trigger0')
        self.assertEqual(page.wave.selection, (2, 8))
        self.assertEqual(page._bind_playback.call_count, binds)
        self.assertEqual(revealed, ['trigger0'])
        page.wave.selection = None
        click(0, 2)
        self.assertEqual(revealed, ['trigger0', ''])

    def test_external_import_freezes_identity_and_prepares_once_without_fake_gsv_task(self):
        row = {'trigger_id': 'vws_ahead', 'text': 'current text', 'text_revision': 8, 'current_audio': None}
        settings = {'target_lufs': -10, 'max_true_peak': -1}
        page = SimpleNamespace(project=Path('isolated project'), project_id='project1', speaker_id='speaker1',
            _active_language='jp', _view_generation=4, _closed=False, _writes=0, _edit_busy=False,
            _export_id='', _export_jobs={}, _audio_import_cancel=None, _audio_import_job='',
            _completed_problems={}, _completed_attempts=set(), _cancelled_import_sources=set(),
            _completed_snapshot={'completed': {'vws_ahead': {'path': 'old/all/vws_ahead.wav', 'fingerprint': [1, 2, 3, 4, 5]}}},
            wave=SimpleNamespace(selection=None), manager=Mock(), player=Mock(), summary=Mock(),
            exporter=Mock(), export_settings_panel=Mock(), _flush_text_writes=lambda: True,
            _rows=lambda: [row], _job=Mock(return_value='io1'), _set_store=Mock(),
            expand_row=Mock(), _refresh_task=Mock())
        page.manager.has_active.return_value = False
        page.export_settings_panel.snapshot.return_value = settings
        page.exporter.ensure_prepared.return_value = 'prepare1'
        original = copy.deepcopy(row)
        item = {'task_id': 'source1', 'audio_id': 'source1', 'scope': 'air', 'source_kind': 'external'}
        registered = {'external_summary': {'item': item}}
        with patch('voicepack_backend.air_voicepack.register_air_external_source', return_value=registered) as register, \
                patch('voicepack_ui.air_workspace.get_tool_paths', return_value=SimpleNamespace(export_ffmpeg='ffmpeg.exe')):
            AirVoicepackWorkspace.import_audio(page, 'vws_ahead', 'source.wav')
            self.assertEqual(page._job.call_count, 1)
            work, done = page._job.call_args.args
            result = work()
            self.assertEqual(register.call_args.kwargs['language'], 'jp')
            self.assertEqual(register.call_args.kwargs['expected_text_revision'], 8)
            self.assertEqual(register.call_args.kwargs['expected_audio_id'], '')
            self.assertEqual(register.call_args.kwargs['metadata']['postprocess_settings'], settings)
            self.assertEqual(register.call_args.kwargs['metadata']['completion_observed'],
                page._completed_snapshot['completed']['vws_ahead'])
            done(result)
        self.assertEqual(page.exporter.ensure_prepared.call_count, 1)
        self.assertEqual(page._export_id, 'prepare1')
        self.assertEqual(page._export_jobs['prepare1']['operation'], 'import_audio')
        self.assertEqual(page._completed_attempts, {('isolated project', 'speaker1', 'jp', 4,
            'vws_ahead', ('old/all/vws_ahead.wav', (1, 2, 3, 4, 5)))})
        page.manager.submit.assert_not_called()
        page.player.replay.assert_not_called()
        self.assertEqual(row, original)
        page._set_store.assert_called_once_with(registered)
        page.expand_row.assert_not_called()  # Import updates the track, not expansion intent.

    def test_external_failure_uses_existing_remedy_but_cancelled_source_does_not_popup(self):
        project = Path('isolated project')
        item = {'scope': 'air', 'source_kind': 'external', 'task_id': 'source1',
            'audio_id': 'source1', 'sha256': 'content', 'trigger_id': 'vws_ahead', 'language': 'jp'}
        failure = {'failure_id': 'failure1', 'project_id': 'project1', 'speaker_id': 'speaker1',
                   'task_id': 'source1', 'item': item, 'remediable': True}
        page = SimpleNamespace(_closed=False, project=project.resolve(), project_id='project1',
            speaker_id='speaker1', _active_language='jp', _view_generation=1, _export_id='',
            _preparation_failures={'failure1': failure}, _remedy_notified=set(),
            _cancelled_import_sources=set(), exporter=Mock(), manager=Mock(),
            _rows=lambda: [{'trigger_id': 'vws_ahead', 'current_audio': item}], open_manual_export=Mock())
        page.exporter.has_pending_preparations.return_value = False
        page.manager.get.return_value = None
        with patch('voicepack_ui.air_workspace.QTimer.singleShot') as schedule:
            AirVoicepackWorkspace._preparations_settled(page, str(project.resolve()))
            self.assertEqual(schedule.call_count, 1)
            schedule.call_args.args[1]()
            page.open_manual_export.assert_called_once_with([failure])
            AirVoicepackWorkspace._preparations_settled(page, str(project.resolve()))
            self.assertEqual(schedule.call_count, 1)
        page._remedy_notified.clear()
        page._cancelled_import_sources.add('source1')
        with patch('voicepack_ui.air_workspace.QTimer.singleShot') as schedule:
            AirVoicepackWorkspace._preparations_settled(page, str(project.resolve()))
            schedule.assert_not_called()


if __name__ == '__main__':
    unittest.main()
