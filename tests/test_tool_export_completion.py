"""Filesystem/Qt completion evidence, not generation or audio quality tests."""
import copy
import os
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from voicepack_backend.export_settings import export_defaults, land_export_directories
from voicepack_backend.land_voicepack import ensure_land_store
from voicepack_backend.storage import write_json
from voicepack_ui.tool_export_completion import ToolExportCompletionMonitor, _scan, _wav_header


def pcm(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), 'wb') as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(8000)
        target.writeframes(b'\xb0\x04' * 800)
    return path


class ToolExportCompletionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='成品监控 中文 ')
        self.root = Path(self.temp.name) / '工具 陆战'
        self.config = {'schema_version': 2, 'layout_version': 2, 'storage_profile': 'compact-v1',
            'project_id': 'p1', 'name': '隔离监控', 'category': 'land', 'workflow': 'tools',
            'language': 'zh', 'speakers': []}
        write_json(self.root / 'info/project.json', self.config)
        store = ensure_land_store(self.root, 'p1')
        self.rows = [copy.deepcopy(store['items'][identity]) for identity in store['order'][:2]]
        self.settings = dict(export_defaults(), export_root='导出成品')
        routes = land_export_directories(self.root, self.settings, self.rows)
        self.paths = {row['item_id']: routes[row['item_id']] / row['filename'] for row in self.rows}
        self.monitor = ToolExportCompletionMonitor(debounce_ms=25, stable_ms=30)
        self.events = []
        self.monitor.changed.connect(self.events.append)

    def tearDown(self):
        self.monitor.stop()
        deadline = time.monotonic() + 8
        while self.monitor._jobs and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.01)
        self.monitor.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def wait_for(self, predicate, timeout=6):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if self.events and predicate(self.events[-1]):
                return self.events[-1]
            time.sleep(.01)
        self.fail('等待监控状态超时：' + repr(self.events[-1] if self.events else None))

    def start(self, rows=None):
        self.monitor.set_context(self.root, self.settings, rows or self.rows, self.config)
        return self.wait_for(lambda value: not value['checking'])

    def test_refresh_preserves_debounce_and_directory_burst_reports_checking_once(self):
        for path in self.paths.values():
            path.parent.mkdir(parents=True, exist_ok=True)
        self.start()
        folder = next(iter(self.paths.values())).parent
        self.monitor.directory_watcher.directoryChanged.emit(str(folder))
        with self.subTest(step='first directory change'):
            self.assertEqual(self.monitor.timer.interval(), 25)
        self.wait_for(lambda value: not value['checking'])
        self.monitor.refresh()
        self.wait_for(lambda value: not value['checking'])

        self.events.clear()
        for path in self.paths.values():
            pcm(path)
            # Deliver a reproducible burst before yielding to Qt's timer and native watcher.
            for _ in range(10):
                self.monitor.directory_watcher.directoryChanged.emit(str(path.parent))
        with self.subTest(step='directory change after refresh'):
            self.assertEqual(self.monitor.timer.interval(), 25)
        with self.subTest(step='burst'):
            self.assertEqual([value['checking'] for value in self.events], [True])
        self.assertTrue(self.monitor.timer.isActive())
        self.wait_for(lambda value: not value['checking'] and set(value['completed']) == set(self.paths))
        identity, path = next(iter(self.paths.items()))
        path.unlink()
        self.wait_for(lambda value: not value['checking'] and identity in value['incomplete']
                      and set(value['completed']) == set(self.paths) - {identity})

    def test_external_file_counts_delete_rename_and_same_path_corruption_retreat(self):
        identity, path = next(iter(self.paths.items()))
        pcm(path)
        initial = self.start()
        self.assertEqual(initial['total'], 2)
        self.assertEqual(set(initial['completed']), {identity})
        self.assertFalse(initial['unknown'])
        moved = path.with_suffix('.not-wav')
        path.rename(moved)
        self.wait_for(lambda value: not value['checking'] and identity in value['incomplete'])
        moved.rename(path)
        self.wait_for(lambda value: not value['checking'] and identity in value['completed'])
        path.write_bytes(b'not a WAV container')
        state = self.wait_for(lambda value: not value['checking'] and identity in value['incomplete'])
        self.assertIn('WAV', state['incomplete'][identity])

    def test_missing_directories_are_found_via_existing_ancestor_without_timer_poll(self):
        identity, path = next(iter(self.paths.items()))
        state = self.start()
        self.assertFalse(state['completed'])
        self.assertFalse(self.monitor.timer.isActive())
        self.assertTrue(self.monitor.directory_watcher.directories())
        pcm(path)
        state = self.wait_for(lambda value: not value['checking'] and identity in value['completed'])
        self.assertEqual(state['completed'][identity]['path'], str(path))
        self.assertFalse(self.monitor.timer.isActive())
        count = len(self.events)
        QTest.qWait(160)
        self.assertEqual(len(self.events), count, '空闲时不得周期全扫')

    def test_authority_mismatch_is_unknown_and_does_not_guess_path(self):
        forged = copy.deepcopy(self.rows)
        forged[0]['filename'] = 'another.wav'
        state = self.start(forged)
        self.assertFalse(state['completed'])
        self.assertEqual(len(state['unknown']), 2)
        self.assertIn('不一致', state['errors']['context'])

    def test_permission_failure_unknown_not_incomplete(self):
        from voicepack_backend import product_context

        identity, path = next(iter(self.paths.items()))
        pcm(path)
        original = product_context.wav_header
        def denied(value, **options):
            if Path(value) == path:
                raise PermissionError('fixture access denied')
            return original(value, **options)
        with patch.object(product_context, 'wav_header', side_effect=denied):
            state = self.start()
        self.assertIn(identity, state['unknown'])
        self.assertNotIn(identity, state['incomplete'])
        self.assertIn('无法读取', state['unknown'][identity])

    def test_stability_cancel_and_context_generation_refuse_old_callbacks(self):
        self.monitor.stable_seconds = .25
        identity, path = next(iter(self.paths.items()))
        pcm(path)
        self.monitor.set_context(self.root, self.settings, self.rows, self.config)
        self.wait_for(lambda value: bool(self.monitor._active))
        old_generation = self.monitor.generation
        second = [self.rows[1]]
        self.monitor.set_context(self.root, self.settings, second, self.config)
        state = self.wait_for(lambda value: value['generation'] != old_generation and not value['checking'])
        self.assertEqual(state['total'], 1)
        self.assertNotIn(identity, state['completed'])
        count = len(self.events)
        self.monitor.stop()
        QTest.qWait(300)
        self.assertEqual(len(self.events), count)
        self.assertFalse(self.monitor.file_watcher.files())
        self.assertFalse(self.monitor.directory_watcher.directories())

    def test_stop_retires_watchers_before_rebinding_same_paths(self):
        identity, path = next(iter(self.paths.items()))
        pcm(path)
        self.start()
        files, dirs = self.monitor.file_watcher, self.monitor.directory_watcher
        self.assertIn(str(path), files.files())
        self.assertIn(str(path.parent), dirs.directories())
        self.assertFalse(files.directories() or dirs.files())
        path.write_bytes(b'in flight')
        self.monitor.stop()
        self.assertTrue(files.signalsBlocked() and dirs.signalsBlocked())
        self.assertFalse(self.monitor.file_watcher.files())
        self.assertFalse(self.monitor.directory_watcher.directories())
        pcm(path)
        state = self.start()
        self.assertIn(identity, state['completed'])
        path.write_bytes(b'not a WAV')
        self.wait_for(lambda v: not v['checking'] and identity in v['incomplete'])

    def test_incremental_watches_preserve_other_slots_and_full_refresh_retires(self):
        first, second = (str(pcm(path)) for path in self.paths.values())
        update = self.monitor._update_watches
        directory = {str(Path(first).parent)}
        self.assertEqual(update(directory, {first}, False), ([], True))
        old = self.monitor.file_watcher
        self.assertEqual(update(directory, {second}, True), ([], True))
        self.assertIs(old, self.monitor.file_watcher)
        self.assertEqual(set(old.files()), {first, second})
        self.assertEqual(update(directory, {second}, False), ([], True))
        self.assertIsNot(old, self.monitor.file_watcher)
        self.assertTrue(old.signalsBlocked())
        self.assertEqual(self.monitor.file_watcher.files(), [second])
        self.assertEqual(update(directory, {second}, False), ([], False))

    def test_same_filename_other_group_is_not_a_completed_slot(self):
        identity, path = next(iter(self.paths.items()))
        wrong = self.root / '导出成品' / 'crew' / 'not_the_group' / path.name
        pcm(wrong)
        state = self.start()
        self.assertNotIn(identity, state['completed'])
        self.assertIn(identity, state['incomplete'])

    def test_scan_only_reads_bounded_header_and_no_hash_decode_or_task(self):
        identity, path = next(iter(self.paths.items()))
        pcm(path)
        with patch('voicepack_backend.storage.file_hash', side_effect=AssertionError('hash')):
            state = self.start()
            self.assertIn(identity, state['completed'])
            before = len(self.events)
            self.monitor._application_state(Qt.ApplicationState.ApplicationActive)
            state = self.wait_for(lambda value: len(self.events) > before and not value['checking'])
            self.assertIn(identity, state['completed'])
        with path.open('rb') as source:
            self.assertEqual(source.read(4), b'RIFF')

    def test_non_tool_land_context_never_starts_scan(self):
        for config in (dict(self.config, workflow='gsv'), dict(self.config, category='air')):
            self.monitor.set_context(self.root, self.settings, self.rows, config)
            QTest.qWait(30)
            self.assertFalse(self.monitor._jobs)
            self.assertIsNone(self.monitor._context)

    def test_unstable_scan_not_counted_as_complete(self):
        identity, path = next(iter(self.paths.items()))
        pcm(path)
        with patch('voicepack_ui.tool_export_completion._wav_header', side_effect=[(1,), (2,)]):
            state = _scan({identity: path}, {identity}, {}, threading.Event(), 0)
        self.assertEqual(state[identity]['state'], 'unstable')

    def test_header_probe_does_not_read_pcm_payload(self):
        _, path = next(iter(self.paths.items()))
        pcm(path)
        original = Path.open
        reads = []
        class Reader:
            def __init__(self, handle):
                self.handle = handle
            def __enter__(self):
                return self
            def __exit__(self, *args):
                self.handle.close()
            def read(self, count):
                value = self.handle.read(count)
                reads.append(len(value))
                return value
            def seek(self, *args):
                return self.handle.seek(*args)
            def tell(self):
                return self.handle.tell()
            def fileno(self):
                return self.handle.fileno()
        with patch.object(Path, 'open', lambda value, *args, **kwargs: Reader(original(value, *args, **kwargs))):
            fingerprint = _wav_header(path)
        self.assertEqual(sum(reads), 44)
        self.assertEqual(fingerprint[2], path.stat().st_size)
        self.assertGreater(path.stat().st_size, sum(reads))


if __name__ == '__main__':
    unittest.main()
