"""One editing track, including restoration of historical source preferences."""
import array
import copy
import os
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication

from voicepack_backend.audio_export import _register_export, item_export_key
from voicepack_backend.export_settings import export_defaults
from voicepack_backend.storage import file_hash
from voicepack_ui.audio_playback_source import resolve_playback_source
from voicepack_ui.export_controls import ExportPlaybackControls
from voicepack_ui.air_workspace import AirDelegate
from tests.audio_track_fixtures import track_record_fixture
import tests.test_air_workspace as air_fixtures


class TwoSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='两种试听 中文 space ')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.settings = export_defaults()
        source = self.root / '原源.wav'
        ready_path = self.root / '音轨.wav'
        for path, amplitude in ((source, 1000), (ready_path, 4000)):
            with wave.open(str(path), 'wb') as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(48000)
                wav.writeframes(array.array('h', [amplitude, -amplitude] * 2400).tobytes())
        self.item = dict(item_id='trigger', trigger_id='trigger', language='zh',
            audio_id='audio-v1', text_revision=1, audio_path=str(source), sha256=file_hash(source))
        self.ready = track_record_fixture(self.item, ready_path, file_hash(ready_path), preparation_id='prepare-v1')

    def resolve(self, mode='prepared', **kwargs):
        return resolve_playback_source(mode, self.item, self.settings, self.ready, **kwargs)

    def published(self):
        path = self.root / '正式输出.wav'
        path.write_bytes(Path(self.ready['audio_path']).read_bytes())
        return dict(self.ready, audio_path=str(path))

    def delivery(self):
        return dict(self.ready, source_track_sha256=self.ready['export_sha256'],
            delivery_specification={'sample_rate': 48000, 'channels': 1})

    def test_only_current_track_visible_and_no_regular_update_action(self):
        controls = ExportPlaybackControls()
        self.addCleanup(controls.deleteLater)
        self.assertEqual(controls.heading.text(), '当前音轨')
        self.assertFalse(hasattr(controls, 'source'))
        self.assertFalse(hasattr(controls, 'preview_button'))
        self.assertTrue(controls.retry_button.isHidden())

    def test_generated_but_unprepared_wave_never_says_waiting_for_generation(self):
        row = dict(current_audio=self.item)
        self.assertEqual(AirDelegate.empty_wave_label({}), '等待生成')
        self.assertEqual(AirDelegate.empty_wave_label(row), '音轨尚未载入')
        self.assertEqual(AirDelegate.empty_wave_label(row, 'checking'), '正在核对音轨')
        self.assertEqual(AirDelegate.empty_wave_label(row, 'preparing'), '响度处理中')
        self.assertEqual(AirDelegate.empty_wave_label(row, 'needs_manual'), '待手动处理')
        self.assertEqual(AirDelegate.empty_wave_label(row, 'error'), '处理失败')

    def test_legacy_and_unknown_modes_never_leave_blank_selection(self):
        controls = ExportPlaybackControls()
        self.addCleanup(controls.deleteLater)
        for mode in ('editing', 'export', 'preview', '', None, 'unknown'):
            with self.subTest(mode=mode):
                self.assertEqual(controls.set_source(mode), 'prepared')
                self.assertEqual(controls.heading.text(), '当前音轨')
                self.assertEqual(self.resolve(mode), self.resolve())

    def test_retry_is_only_explicit_error_or_cancelled_pending(self):
        controls = ExportPlaybackControls()
        self.addCleanup(controls.deleteLater)
        for state in ('checking', 'preparing', 'ready', 'needs_manual', 'confirmation_required'):
            controls.set_retry_state({'state': state})
            self.assertTrue(controls.retry_button.isHidden(), state)
        for state in ('error', 'pending'):
            controls.set_retry_state({'state': state}, enabled=True)
            self.assertFalse(controls.retry_button.isHidden(), state)
        controls.set_retry_state(None)
        self.assertTrue(controls.retry_button.isHidden())

    def test_pending_and_manual_unconfirmed_never_choose_original_or_old_export(self):
        formal = self.published()
        for state in ('checking', 'preparing', 'pending', 'error', 'needs_manual', 'confirmation_required'):
            value = resolve_playback_source('prepared', self.item, self.settings, dict(self.ready, state=state), formal)
            self.assertIsNone(value['path'], state)
        self.assertEqual(Path(self.item['audio_path']).read_bytes(), (self.root / '原源.wav').read_bytes())

    def test_current_preview_reuses_ready_without_a_second_processing_path(self):
        with patch('voicepack_backend.audio_processing.process_audio', side_effect=AssertionError('DSP must not run')):
            track, preview = self.resolve(), self.resolve('preview', preview_record=self.delivery())
        self.assertEqual(track['path'], preview['path'])
        self.assertEqual(track['sha256'], preview['sha256'])
        self.assertEqual(preview['role'], 'prepared')
        self.assertEqual(preview['mode'], 'prepared')
        self.assertEqual(preview['path'], self.ready['audio_path'])
        self.assertEqual(preview['sha256'], self.ready['export_sha256'])

    def test_matching_formal_file_is_a_track_result_without_a_third_mode(self):
        formal = self.published()
        result = self.resolve(export_record=formal)
        self.assertEqual(result['path'], formal['audio_path'])
        self.assertEqual(result['role'], 'export')
        self.assertEqual(result['mode'], 'prepared')
        self.assertIn('已正式导出', result['message'])
        preview = self.resolve('preview', export_record=formal, preview_record=self.delivery())
        self.assertEqual(preview, result)

    def test_old_manual_result_with_same_source_cannot_replace_new_preparation(self):
        formal = dict(self.published(), track_id='previous-track')
        result = self.resolve(export_record=formal)
        self.assertEqual(result['path'], self.ready['audio_path'])
        self.assertEqual(result['role'], 'prepared')
        self.assertIn('旧导出版本待更新', result['message'])

    def test_formal_audio_hash_must_match_exact_preparation(self):
        formal = dict(self.published(), export_sha256='f' * 64)
        result = self.resolve(export_record=formal)
        self.assertEqual(result['path'], self.ready['audio_path'])
        self.assertEqual(result['role'], 'prepared')

    def test_missing_formal_file_cannot_be_bypassed_by_legacy_preview(self):
        formal = self.published()
        Path(formal['audio_path']).unlink()
        result = self.resolve(export_record=formal)
        self.assertIsNone(result['path'])
        self.assertEqual(result['state'], 'missing')
        self.assertIn('已导出文件不存在', result['message'])
        self.assertEqual(self.resolve('preview', export_record=formal, preview_record=self.delivery()), result)

    def test_future_sound_settings_keep_track_but_new_audio_revision_never_plays_old_file(self):
        formal = self.published()
        changed = dict(self.settings, target_lufs=-18)
        result = resolve_playback_source('prepared', self.item, changed, self.ready, formal)
        self.assertEqual(result['path'], formal['audio_path'])
        self.assertEqual(result['state'], 'ready')
        result = resolve_playback_source('preview', dict(self.item, audio_id='new-audio'), self.settings, self.ready)
        self.assertIsNone(result['path'])

    def test_changed_delivery_specification_marks_formal_old_and_plays_native_clip(self):
        formal = self.published()
        result = resolve_playback_source('prepared', self.item, dict(self.settings, sample_rate=16000),
            self.ready, formal)
        self.assertEqual(result['path'], self.ready['audio_path'])
        self.assertEqual(result['role'], 'prepared')
        self.assertIn('旧导出版本待更新', result['message'])
        result = resolve_playback_source('prepared', self.item, dict(self.settings, channels=2),
            self.ready, formal)
        self.assertEqual(result['path'], self.ready['audio_path'])

    def test_stale_preview_error_is_ignored_but_current_track_error_blocks_playback(self):
        preview = dict(self.delivery(), state='error', audio_path=None,
            error='格式转换后的真峰值超过冻结上限', category='track_peak_exceeded')
        result = self.resolve('preview', preview_record=preview)
        self.assertEqual(result, self.resolve())
        self.assertEqual(result['path'], self.ready['audio_path'])
        result = resolve_playback_source('preview', self.item, self.settings, preview,
            export_record=self.published(), preview_record=self.delivery())
        self.assertIsNone(result['path'])
        self.assertEqual(result['state'], 'error')
        self.assertIn('处理失败', result['message'])
        self.assertIn('真峰值', result['message'])


class TwoSourceWaveformTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_player_and_wave_share_delivery_identity_and_native_processed_timeline(self):
        fixture = air_fixtures.AirWorkspaceTests('runTest')
        fixture.app = self.app
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        page = fixture.imported(fixture.workspace())
        original = fixture.audio_fixture(page)
        row = page._rows()[0]
        item = page._audio_item(row)
        processed = fixture.project / '已处理 16k.wav'
        with wave.open(str(processed), 'wb') as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(array.array('h', [15000, -15000] * 800).tobytes())
        ready = track_record_fixture(item, processed, file_hash(processed), rate=16000,
            frames=1600, preparation_id='rendered16k')
        formal = fixture.project / 'exports/air/zh' / row['filename']
        formal.parent.mkdir(parents=True, exist_ok=True)
        formal.write_bytes(processed.read_bytes())
        panel = page.export_settings_panel
        self.assertTrue(panel.flush())
        panel.rate.setCurrentIndex(panel.rate.findData(16000))
        self.assertTrue(panel.flush())
        record = dict(ready, audio_path=str(formal), export_key=item_export_key(item))
        _register_export(fixture.project, [record])
        page._prepared_record = lambda _: copy.deepcopy(ready)
        page._playback_trigger = row['trigger_id']
        page._bind_playback(row)
        page._load_visible_waves()
        fixture.wait(lambda: page.model.waves.get(row['trigger_id'], {}).get('signature', ('', ''))[1] == 'rendered16k')
        self.assertEqual(page.player.audio_path, formal)
        self.assertTrue(page.player._private_copy)
        self.assertEqual(page.model.waves[row['trigger_id']]['signature'][3], str(formal))
        self.assertEqual(page.model.waves[row['trigger_id']]['frames'], 1600)
        self.assertEqual(page.model.waves[row['trigger_id']]['sample_rate'], 16000)
        self.assertGreater(max(abs(v) for pair in page.model.waves[row['trigger_id']]['peaks'] for v in pair), .4)
        preview = dict(ready, source_track_sha256=ready['export_sha256'],
            delivery_specification={'sample_rate': 16000, 'channels': 1})
        with patch.object(page.exporter, 'delivery_record', return_value=preview), \
                patch.object(page.exporter, 'prepare_delivery') as prepare:
            page._set_playback_source('preview')
            self.assertEqual(page.player.audio_path, formal)
            self.assertEqual(page.model.waves[row['trigger_id']]['signature'][3], str(formal))
            # A format change invalidates the formal file, not the original clip.
            panel.rate.setCurrentIndex(panel.rate.findData(48000))
            self.assertTrue(panel.flush())
            fixture.wait(lambda: page.model.waves.get(row['trigger_id'], {}).get('signature', ('', '', '', ''))[3] == str(processed))
            prepare.assert_not_called()
        self.assertEqual(page.player.audio_path, processed)
        self.assertFalse(page.player._private_copy)
        self.assertEqual(page.model.waves[row['trigger_id']]['signature'][3], str(page.player.audio_path))
        self.assertEqual(file_hash(original), item['sha256'])


if __name__ == '__main__':
    unittest.main()
