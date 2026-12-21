"""Read-only project completion bridge; no model, task or media execution."""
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

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget
from shiboken6 import delete

from voicepack_backend.air_voicepack import ensure_air_language
from voicepack_backend.export_settings import (ExportSettingsStore, export_directory,
                                               land_export_directories)
from voicepack_backend.land_voicepack import ensure_land_store
from voicepack_backend.product_context import load_product_context
from voicepack_backend.storage import write_json
from voicepack_ui.project_completion import ProjectCompletionBinding
from voicepack_ui.tool_completion_widgets import ProjectCompletionBar
from voicepack_ui.tool_export_completion import ToolExportCompletionMonitor, _Scan, _scan


def pcm(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), 'wb') as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(8000)
        target.writeframes(b'\xb0\x04' * 800)


class ProjectCompletionBindingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='完成度 只读 ')
        self.root = Path(self.temp.name)
        self.pages, self.bindings = [], []

    def tearDown(self):
        for binding in self.bindings:
            binding.stop()
        deadline = time.monotonic() + 6
        while any(binding._jobs or binding.monitor._jobs for binding in self.bindings) and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        for page in self.pages:
            page.close()
            page.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def project(self, name, category='land', *, compact=True):
        project = self.root / name
        config = {'schema_version': 2, 'layout_version': 2, 'project_id': name,
                  'name': name, 'category': category, 'language': 'zh', 'speakers': [],
                  'workflow': 'gsv'}
        if compact:
            config['storage_profile'] = 'compact-v1'
        write_json(project / ('info/project.json' if compact else 'project.json'), config)
        return project, config

    def binding(self, project, config, *, visible=True):
        page, events = QWidget(), []
        layout = QVBoxLayout(page)
        bar = ProjectCompletionBar(page, animate=False)
        layout.addWidget(bar)
        binding = ProjectCompletionBinding(page, callback=events.append, bar=bar)
        binding.monitor.stable_seconds = .015
        binding.monitor.timer.setInterval(10)
        self.pages.append(page)
        self.bindings.append(binding)
        binding.set_context(project, config)
        if visible:
            page.show()
        return page, binding, events, bar

    def wait(self, predicate):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(.005)
        self.fail('项目成品异步核验超时')

    def test_ordinary_land_show_reads_actual_mapping_and_external_file_only(self):
        project, config = self.project('land')
        store = ensure_land_store(project, config['project_id'])
        row = store['items'][store['order'][0]]
        settings, _revision = ExportSettingsStore(project).load()
        path = land_export_directories(project, settings, [row])[row['item_id']] / row['filename']
        pcm(path)
        before = {str(p.relative_to(project)): p.read_bytes() for p in project.rglob('*') if p.is_file()}
        with patch('voicepack_backend.product_context.load_product_context', wraps=load_product_context) as read:
            page, binding, events, bar = self.binding(project, config, visible=False)
            QTest.qWait(35)
            read.assert_not_called()
            page.show()
            self.wait(lambda: events and events[-1]['total'] == len(store['order']) and not events[-1]['checking'])
            self.assertEqual(set(events[-1]['completed']), {row['item_id']})
            self.assertEqual(bar.completed, 1)
            self.assertEqual(bar.total, len(store['order']))
        after = {str(p.relative_to(project)): p.read_bytes() for p in project.rglob('*') if p.is_file()}
        self.assertEqual(before, after, '完成度不能创建或改写任何项目记录')
        path.unlink()
        self.wait(lambda: row['item_id'] in events[-1]['incomplete'] and not events[-1]['checking'])

    def test_air_current_language_uses_exact_route_and_rejects_forged_filename(self):
        project, config = self.project('air', 'air', compact=False)
        zh = ensure_air_language(project, 'zh', config['project_id'])
        store = ensure_air_language(project, 'en', config['project_id'])
        trigger = zh['languages']['zh']['order'][0]
        settings, _revision = ExportSettingsStore(project).load()
        row = store['languages']['en']['items'][trigger]
        path = export_directory(project, config, settings, language='en', air=True) / row['filename']
        pcm(path)
        page, binding, events, _bar = self.binding(project, config)
        self.wait(lambda: events and events[-1]['total'] == 65 and not events[-1]['checking'])
        self.assertFalse(events[-1]['completed'], '同文件名其他制作语言目录不得串算')
        binding.set_context(project, dict(config, language='en'))
        self.wait(lambda: trigger in events[-1]['completed'] and not events[-1]['checking'])
        self.assertEqual(events[-1]['completed'][trigger]['path'], str(path))
        monitor = ToolExportCompletionMonitor(include_gsv=True, include_air=True, stable_ms=0)
        values = []
        monitor.changed.connect(values.append)
        forged = dict(row, filename='wrong.wav')
        monitor.set_context(project, settings, [forged], dict(config, language='en'))
        self.wait(lambda: values and values[-1]['errors'] and not values[-1]['checking'])
        self.assertIn('不一致', values[-1]['errors']['context'])
        self.assertIn(trigger, values[-1]['unknown'])
        monitor.stop()
        monitor.deleteLater()

    def test_missing_mapping_reports_uninitialized_without_ensure_or_writes(self):
        project, config = self.project('empty')
        before = sorted(str(p.relative_to(project)) for p in project.rglob('*'))
        with patch('voicepack_backend.land_voicepack.ensure_land_store', side_effect=AssertionError('初始化禁止')):
            _page, _binding, events, bar = self.binding(project, config)
            self.wait(lambda: events and events[-1]['errors'] and not events[-1]['checking'])
        self.assertEqual(events[-1]['total'], 0)
        self.assertIn('尚未初始化', events[-1]['errors']['context'])
        self.assertIn('待核验', bar.summary_label.text())
        self.assertEqual(before, sorted(str(p.relative_to(project)) for p in project.rglob('*')))

    def test_hide_cancels_old_load_and_new_context_refuses_late_result(self):
        first, first_config = self.project('first')
        second, second_config = self.project('second')
        ensure_land_store(first, first_config['project_id'])
        store = ensure_land_store(second, second_config['project_id'])
        started, release = threading.Event(), threading.Event()
        def slow(project, config, cancelled):
            if project == first:
                started.set()
                release.wait(3)
            return load_product_context(project, config, cancelled)
        with patch('voicepack_backend.product_context.load_product_context', side_effect=slow):
            page, binding, events, _bar = self.binding(first, first_config)
            self.wait(started.is_set)
            page.hide()
            self.assertIsNone(binding.monitor._context)
            binding.set_context(second, second_config)
            page.show()
            release.set()
            self.wait(lambda: events and events[-1]['total'] == len(store['order']) and not events[-1]['checking'])
            self.assertEqual(binding.monitor._context[0], second.resolve())
            self.assertFalse(events[-1]['errors'])
            page.hide()
            before = len(events)
            QTest.qWait(50)
            self.assertEqual(len(events), before)

    def test_refreshes_merge_and_inactive_state_does_not_poll(self):
        project, config = self.project('merge')
        ensure_land_store(project, config['project_id'])
        started, release = threading.Event(), threading.Event()
        calls = []
        def slow(*args):
            calls.append(1)
            started.set()
            release.wait(3)
            return load_product_context(*args)
        with patch('voicepack_backend.product_context.load_product_context', side_effect=slow):
            page, binding, events, _bar = self.binding(project, config)
            self.wait(started.is_set)
            for _ in range(20):
                binding.refresh()
            release.set()
            self.wait(lambda: events and events[-1]['total'] == 1103 and not events[-1]['checking'])
            self.assertEqual(len(calls), 2)
            binding.stop()
            before = len(events)
            binding._application_state(Qt.ApplicationState.ApplicationInactive)
            QTest.qWait(30)
            self.assertEqual(len(events), before)

    def test_destroyed_parent_during_background_read_disconnects_callbacks(self):
        project, config = self.project('destroy')
        ensure_land_store(project, config['project_id'])
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        def slow(*args):
            started.set()
            release.wait(3)
            try:
                return load_product_context(*args)
            finally:
                finished.set()
        with patch('voicepack_backend.product_context.load_product_context', side_effect=slow):
            page, binding, events, _bar = self.binding(project, config)
            self.wait(started.is_set)
            self.pages.remove(page)
            self.bindings.remove(binding)
            before = len(events)
            page.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            release.set()
            self.wait(finished.is_set)
            QTest.qWait(40)
            self.assertEqual(len(events), before)

    def test_scan_teardown_cancels_inflight_read_and_handles_deleted_signal_carrier(self):
        project, config = self.project('scan-destroy')
        store = ensure_land_store(project, config['project_id'])
        row = store['items'][store['order'][0]]
        settings, _revision = ExportSettingsStore(project).load()
        # Deterministically reproduce Qt's signal-carrier destruction at exit.
        # The old unconditional finally/emit raises RuntimeError right here.
        orphan = _Scan(1, project, settings, [], {}, set(), {}, threading.Event(), 0)
        delete(orphan.signals)
        orphan.run()
        self.assertTrue(orphan.finished_event.is_set())
        self.assertEqual(orphan.delivery_state, 'receiver_unavailable')

        parent = QWidget()
        monitor = ToolExportCompletionMonitor(parent, include_gsv=True, stable_ms=0)
        delivered = []
        monitor.changed.connect(delivered.append)
        started, release = threading.Event(), threading.Event()
        def slow_scan(paths, identities, previous, cancelled, stable_seconds, *, playable=False, project=None):
            started.set()
            release.wait(3)
            return _scan(paths, identities, previous, cancelled, stable_seconds,
                         playable=playable, project=project)
        with patch('voicepack_ui.tool_export_completion._scan', side_effect=slow_scan):
            monitor.set_context(project, settings, [row], config)
            self.wait(started.is_set)
            job = monitor._jobs[monitor._active]
            count = len(delivered)
            try:
                parent.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.assertTrue(job.cancelled.is_set())
                self.assertTrue(job.shutdown.is_set())
                delete(job.signals)
            finally:
                release.set()
            self.wait(job.finished_event.is_set)
            self.assertEqual(job.delivery_state, 'shutdown')
            self.assertEqual(len(delivered), count)


if __name__ == '__main__':
    unittest.main()
