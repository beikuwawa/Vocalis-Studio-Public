"""Prepared-track UI routing checks; no GSV or claimed listening results."""
import array
import copy
import os
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication

from voicepack_backend.audio_export import item_export_key
from voicepack_backend.storage import file_hash
from voicepack_ui import air_workspace, audio_workspace
from voicepack_ui.gsv_task_contract import TaskRequest, TaskKind, TaskStatus
import tests.test_manual_export_integration as integration
import tests.test_air_workspace as air_fixtures


class PreparedPlayerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.fixture = integration.ManualExportIntegrationTests('runTest')
        self.fixture.app = self.app
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)

    def bind(self, kind, page, row):
        if kind == 'air':
            air_workspace.AirVoicepackWorkspace._bind_playback(page, row)
        else:
            audio_workspace.AudioWorkspace._select_output(page)

    def test_default_pending_and_legacy_source_mode_never_play_raw_source(self):
        for kind in ('air', 'audio'):
            with self.subTest(page=kind):
                page, row, item = self.fixture.page(kind)
                page._prepared_record.return_value = {'state': 'preparing'}
                module = air_workspace if kind == 'air' else audio_workspace
                with patch.object(module, 'get_export_record', return_value=None):
                    self.bind(kind, page, row)
                    self.assertEqual(page.playback_controls.source, 'prepared')
                    self.assertIsNone(page.player.audio_path)
                    self.assertIn('正在处理音轨', page.playback_controls.text)
                    page._playback_modes[item_export_key(item, page.speaker_id, page._task_id)] = 'editing'
                    self.bind(kind, page, row)
                    self.assertIsNone(page.player.audio_path)
                    self.assertEqual(page.playback_controls.source, 'prepared')

    def test_ready_track_binds_processed_audio_hash_without_formal_export(self):
        for kind in ('air', 'audio'):
            with self.subTest(page=kind):
                page, row, item = self.fixture.page(kind)
                track = dict(self.fixture.manual_record(item), state='ready', preparation_id='ready1')
                page._prepared_record.return_value = track
                module = air_workspace if kind == 'air' else audio_workspace
                with patch.object(module, 'get_export_record', return_value=None):
                    self.bind(kind, page, row)
                self.assertEqual(page.player.audio_path, Path(track['audio_path']).resolve())
                self.assertEqual(page.player._expected_sha256, track['export_sha256'])
                self.assertIn('尚未导出', page.playback_controls.text)
                self.assertFalse(page.player._private_copy)
                self.assertTrue(page.player._time_precision_ms)

    def test_manual_confirmation_routes_to_prepared_not_export(self):
        for kind in ('air', 'audio'):
            with self.subTest(page=kind):
                page, row, item = self.fixture.page(kind)
                record = dict(self.fixture.manual_record(item), preparation_id='ready1', ready_status='ready')
                workspace = air_workspace.AirVoicepackWorkspace if kind == 'air' else audio_workspace.AudioWorkspace
                workspace._manual_exported(page, record)
                self.assertEqual(page._playback_modes[item_export_key(item, page.speaker_id, page._task_id)], 'prepared')
                self.assertIn('尚未导出', (page.summary if kind == 'air' else page.export_status).text())

    def test_new_ready_event_normalizes_legacy_sources_without_restoring_raw_audio(self):
        for kind in ('air', 'audio'):
            for old_mode in ('export', 'editing'):
                with self.subTest(page=kind, mode=old_mode):
                    page, row, item = self.fixture.page(kind)
                    key = item_export_key(item, page.speaker_id, page._task_id)
                    page._playback_modes[key] = old_mode
                    page._preparation_failures = {}
                    page.model = Mock()
                    page.table = Mock()
                    page.items_table = Mock()
                    page.items_table.rowCount.return_value = 0
                    record = dict(self.fixture.manual_record(item), state='ready', preparation_id='ready2')
                    page._prepared_record.return_value = record
                    page._bind_playback = lambda entry: self.bind('air', page, entry)
                    page._select_output = lambda: self.bind('audio', page, row)
                    workspace = air_workspace.AirVoicepackWorkspace if kind == 'air' else audio_workspace.AudioWorkspace
                    module = air_workspace if kind == 'air' else audio_workspace
                    with patch.object(module, 'get_export_record', return_value=None):
                        workspace._preparation_changed(page, str(page.project), key, record)
                    expected_mode = 'prepared'
                    self.assertEqual(page._playback_modes[key], expected_mode)
                    self.assertEqual(page.player.audio_path, Path(record['audio_path']).resolve())

    def test_publish_submits_only_ready_items_and_does_not_confirm_unready_targets(self):
        for kind in ('air', 'audio'):
            with self.subTest(page=kind):
                page, row, item = self.fixture.page(kind)
                page._export_id = ''
                page.export_settings_panel.snapshot = lambda: copy.deepcopy(self.fixture.settings)
                second = dict(item, item_id='other', filename='other.wav', trigger_id='other')
                second_row = dict(row, trigger_id='other', filename='other.wav', current_audio=second)
                captured = []
                coordinator = SimpleNamespace(start=lambda arguments: captured.append(copy.deepcopy(arguments)) or 'publish-ready')
                page.exporter = page.export_coordinator = coordinator
                request = SimpleNamespace(inputs={}, parameters={'text_lang': 'zh'})
                page.manager = SimpleNamespace(get=lambda _: SimpleNamespace(request=request, task_id='task1'))
                page.settings_panel = SimpleNamespace(settings=lambda: {})
                page.settings = lambda: {}
                page._playable_record = lambda _: True
                page._prepared_record = lambda value: {'state': 'ready' if value['item_id'] == item['item_id'] else 'needs_manual'}
                module = air_workspace if kind == 'air' else audio_workspace
                with patch.object(module, 'confirm_export_targets', return_value=({}, False)) as targets:
                    if kind == 'air':
                        air_workspace.AirVoicepackWorkspace._start_export(page, [row, second_row])
                    else:
                        audio_workspace.AudioWorkspace._start_export(page, [item, second])
                self.assertEqual(captured[0]['operation'], 'publish')
                self.assertEqual([value['item_id'] for value in captured[0]['items']], [item['item_id']])
                self.assertEqual([value['item_id'] for value in targets.call_args.args[2]], [item['item_id']])
                page._ensure_prepared.assert_not_called()
                self.assertIn('未就绪 1', (page.summary if kind == 'air' else page.export_status).text())

    def test_finished_preparations_open_one_group_and_cancelled_or_foreign_do_not(self):
        for kind in ('air', 'audio'):
            for cancelled in (False, True):
                with self.subTest(page=kind, cancelled=cancelled):
                    page, row, item = self.fixture.page(kind)
                    page._export_id = ''
                    page._remedy_notified = set()
                    good = dict(self.fixture.failure(), task_id=page._task_id, speaker_id=page.speaker_id)
                    foreign = dict(good, failure_id='foreign', project_id='other')
                    page._preparation_failures = {good['failure_id']: good, foreign['failure_id']: foreign}
                    coordinator = SimpleNamespace(has_pending_preparations=lambda *args: False)
                    page.exporter = page.export_coordinator = coordinator
                    task = SimpleNamespace(status=TaskStatus.CANCELLED if cancelled else TaskStatus.SUCCEEDED,
                        request=SimpleNamespace(project_path=page.project,
                            parameters={'air_voicepack': {'language': 'zh'}}))
                    if kind == 'air':
                        page._request_language = air_workspace.AirVoicepackWorkspace._request_language
                    page.manager = SimpleNamespace(get=lambda _: task)
                    workspace = air_workspace.AirVoicepackWorkspace if kind == 'air' else audio_workspace.AudioWorkspace
                    workspace._preparations_settled(page, str(page.project))
                    workspace._preparations_settled(page, str(page.project))
                    self.fixture.pump_timers()
                    if cancelled:
                        page.open_manual_export.assert_not_called()
                    else:
                        page.open_manual_export.assert_called_once_with([good])


class PreparedWaveformTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.fixture = air_fixtures.AirWorkspaceTests('runTest')
        self.fixture.app = self.app
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_processed_amplitude_and_crop_frames_use_native_confirmed_base(self):
        fixture = self.fixture
        page = fixture.imported(fixture.workspace())
        original = fixture.audio_fixture(page)
        row = page._rows()[0]
        item = page._audio_item(row)
        processed = fixture.project / 'prepared 24k.wav'
        with wave.open(str(processed), 'wb') as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(24000)
            wav.writeframes(array.array('h', [12000 if index % 20 < 10 else -12000 for index in range(2400)]).tobytes())
        from tests.audio_track_fixtures import track_record_fixture
        ready = track_record_fixture(item, processed, file_hash(processed), rate=24000,
            frames=2400, preparation_id='prepared24k')
        with patch.object(page, '_prepared_record', return_value=ready):
            page._playback_modes[item_export_key(item)] = 'prepared'
            page._load_visible_waves()
            fixture.wait(lambda: page.model.waves.get(row['trigger_id'], {}).get('signature', ('', ''))[1] == 'prepared24k')
            data = page.model.waves[row['trigger_id']]
            self.assertEqual(data['frames'], 2400)
            self.assertEqual(data['sample_rate'], 24000)
            self.assertGreater(max(abs(value) for pair in data['peaks'] for value in pair), .3)
            self.assertEqual(file_hash(original), item['sha256'])

    def test_air_generation_freezes_full_postprocess_settings(self):
        fixture = self.fixture
        page = fixture.imported(fixture.workspace())
        frozen = page.export_settings_panel.snapshot()
        request = TaskRequest(TaskKind.INFERENCE, fixture.project_id, fixture.project, fixture.speakers[0],
            'v5turbo', {}, {})
        with patch.object(page.settings_panel, 'gate_reason', return_value=''), \
                patch.object(page.settings_panel, 'request_for_items', return_value=request), \
                patch.object(page.manager, 'submit', return_value='test_frozen') as submit:
            page.generate_one('vws_ahead')
        submitted = submit.call_args.args[0]
        self.assertEqual(submitted.postprocess_settings, frozen)
        page.export_settings_panel.target.setValue(-15)
        self.assertEqual(submitted.postprocess_settings['target_lufs'], -10)
        self.assertEqual(submitted.parameters['items'][0]['text'], '十二点方向')
