"""Real Qt row-state callbacks with explicit delivery fixtures, no GSV/DSP."""
import copy
import unittest
from pathlib import Path
from unittest.mock import patch
from unittest.mock import Mock

from PySide6.QtWidgets import QApplication, QTableWidgetItem

from voicepack_backend.audio_export import item_export_key
from voicepack_ui.audio_workspace import AudioWorkspace
import tests.test_manual_export_integration as fixtures


class PublicationRowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.fixture = fixtures.ManualExportIntegrationTests('runTest')
        self.fixture.app = self.app
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.page, _, self.item = self.fixture.page('audio')
        self.page._preparation_failures = {}
        self.ready = self.fixture.manual_record(self.item)
        self.page._prepared_record.return_value = self.ready
        path = self.fixture.project / '正式成品.wav'
        path.write_bytes(Path(self.ready['audio_path']).read_bytes())
        self.formal = dict(self.ready, audio_path=str(path))
        self.page._select_output = lambda: AudioWorkspace._select_output(self.page)

    def message(self, row=0):
        return self.page.items_table.item(row, 0).text()

    def finish(self, *, items=None, failures=None, error='', cancelled=False):
        result = dict(items=items or [], failures=failures or [], cancelled=cancelled)
        AudioWorkspace._export_finished(self.page, 'export1', result, error)

    def test_formal_publication_refreshes_row_and_player_and_late_ready_cannot_regress(self):
        with patch('voicepack_ui.audio_workspace.get_export_record', return_value=self.formal):
            self.finish(items=[{'item_id': self.item['item_id']}])
            self.assertIn('已正式导出', self.message())
            self.assertNotIn('尚未导出', self.message())
            self.assertEqual(self.page.player.audio_path, Path(self.formal['audio_path']))
            self.assertTrue(self.page.player._private_copy)
            key = item_export_key(self.item, self.page.speaker_id, self.page._task_id)
            AudioWorkspace._preparation_changed(self.page, str(self.page.project), key, self.ready)
            self.assertIn('已正式导出', self.message())
            self.page.items_table.item(0, 0).setText('重建的旧文案')
            self.page._refresh_output_statuses()
            self.assertIn('已正式导出', self.message())

    def test_status_query_does_not_change_preview_mode_or_start_preparation_or_playback(self):
        key = item_export_key(self.item, self.page.speaker_id, self.page._task_id)
        self.page._playback_modes[key] = 'preview'
        with patch('voicepack_ui.audio_workspace.get_export_record', return_value=self.formal), \
                patch('voicepack_backend.audio_processing.process_audio', side_effect=AssertionError('DSP')), \
                patch('voicepack_backend.manual_audio_processing.process_manual_audio', side_effect=AssertionError('manual DSP')):
            self.page._refresh_output_statuses()
        self.assertIn('已正式导出', self.message())
        self.assertEqual(self.page._playback_modes[key], 'preview')
        self.assertEqual(self.page.player.calls, [])
        self.page._load_track.assert_not_called()
        self.page._prepare_preview.assert_not_called()
        self.page._ensure_prepared.assert_not_called()

    def test_error_cancel_or_success_event_without_saved_delivery_never_marks_published(self):
        for error, cancelled, items in (('目录不可写', False, []), ('', True, []),
                                         ('', False, []), ('', False, [{'item_id': self.item['item_id']}])):
            with self.subTest(error=error, cancelled=cancelled, event_items=items):
                self.page._export_id = 'export1'
                self.page._export_jobs = {'export1': dict(project=self.page.project,
                    speaker_id=self.page.speaker_id, task_id=self.page._task_id,
                    items=[self.item], settings=copy.deepcopy(self.fixture.settings))}
                with patch('voicepack_ui.audio_workspace.get_export_record', return_value=None):
                    self.finish(items=items, error=error, cancelled=cancelled)
                self.assertIn('尚未导出', self.message())
                self.assertNotIn('已正式导出', self.message())

    def test_partial_success_updates_only_saved_matching_delivery(self):
        second = dict(self.item, item_id='line2', sha256='c' * 64)
        second_ready = dict(self.ready, track_id='track2', base_id='track2', source_sha256=second['sha256'],
            source_item=copy.deepcopy(second))
        self.page._result_items.append(second)
        self.page.items_table.setRowCount(2)
        self.page.items_table.setItem(1, 0, QTableWidgetItem('生成成功'))
        self.page._export_jobs['export1']['items'].append(second)
        self.page._prepared_record.side_effect = lambda item: self.ready if item['item_id'] == self.item['item_id'] else second_ready
        with patch('voicepack_ui.audio_workspace.get_export_record',
                side_effect=lambda _project, item, *_: self.formal if item['item_id'] == self.item['item_id'] else None):
            self.finish(items=[{'item_id': self.item['item_id']}],
                failures=[{'item_id': 'line2', 'error': '发布失败', 'remediable': False}])
        self.assertIn('已正式导出', self.message(0))
        self.assertIn('尚未导出', self.message(1))

    def test_missing_stale_or_unreadable_delivery_is_not_published(self):
        for reason in ('missing', 'revision', 'specification', 'source', 'index'):
            with self.subTest(reason=reason):
                formal = copy.deepcopy(self.formal)
                item = self.page._result_items[0]
                original_sha = item['sha256']
                if reason == 'missing':
                    formal['audio_path'] = str(self.fixture.project / '不存在.wav')
                elif reason == 'revision':
                    formal['edit_revision'] = 100
                elif reason == 'specification':
                    formal['channels'] = 2
                elif reason == 'source':
                    item['sha256'] = 'd' * 64
                with patch('voicepack_ui.audio_workspace.get_export_record',
                        **({'side_effect': ValueError('索引损坏')} if reason == 'index' else {'return_value': formal})):
                    self.page._refresh_output_statuses()
                self.assertNotIn('已正式导出', self.message())
                if reason == 'missing':
                    self.assertIn('不存在', self.message())
                elif reason == 'index':
                    self.assertIn('记录无法读取', self.message())
                item['sha256'] = original_sha

    def test_late_other_task_or_context_does_not_change_current_row(self):
        for field, value in (('task_id', 'other-task'), ('speaker_id', 'other-speaker'),
                              ('project', self.fixture.project / 'other')):
            with self.subTest(field=field):
                self.page._export_id = 'export1'
                self.page._export_jobs = {'export1': dict(project=self.page.project,
                    speaker_id=self.page.speaker_id, task_id=self.page._task_id,
                    items=[self.item], settings=self.fixture.settings)}
                self.page._export_jobs['export1'][field] = value
                self.page.items_table.item(0, 0).setText('当前条目不变')
                with patch('voicepack_ui.audio_workspace.get_export_record', return_value=self.formal):
                    self.finish(items=[{'item_id': self.item['item_id']}])
                self.assertEqual(self.message(), '当前条目不变')

    def test_queued_failure_dialogs_cannot_follow_user_to_another_history_task(self):
        for error, category, remediable in (('峰值失败', 'track_peak_exceeded', False),
                                             ('', 'track_peak_exceeded', False),
                                             ('', 'valid_unmeasurable_loudness', True)):
            with self.subTest(error=error, category=category):
                self.page._task_id = 'task1'
                self.page._export_id = 'export1'
                self.page._export_jobs = {'export1': dict(project=self.page.project,
                    speaker_id=self.page.speaker_id, task_id=self.page._task_id,
                    items=[self.item], settings=self.fixture.settings)}
                self.page._handle_track_peak_failure = Mock()
                self.page.open_manual_export.reset_mock()
                failure = dict(item_id=self.item['item_id'], category=category, error='测试失败',
                    remediable=remediable, failure_id='test-failure')
                with patch('voicepack_ui.audio_workspace.get_export_record', return_value=None):
                    self.finish(failures=[failure], error=error)
                    self.page._task_id = 'another-history-task'
                    self.fixture.pump_timers()
                self.page._handle_track_peak_failure.assert_not_called()
                self.page.open_manual_export.assert_not_called()


if __name__ == '__main__':
    unittest.main()
