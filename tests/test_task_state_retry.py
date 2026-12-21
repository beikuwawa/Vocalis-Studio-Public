"""Bounded state-replace retries: injected failures and real Windows handles.

Workers are the existing lightweight protocol fixture, never GSV or GPU.
"""
from __future__ import annotations

import ctypes
import errno
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from voicepack_ui.gsv_task_contract import ACTIVE_STATUSES, TaskKind, TaskRequest, TaskStatus
from voicepack_ui.gsv_task_manager import TaskManager, TaskRecord
from voicepack_ui.project_store import _atomic_json_write
from tests import test_gsv_task_manager as worker_fixtures


def replacement_error(path, code=5, *, destination=None):
    error = PermissionError(errno.EACCES, 'explicit replacement-denied test fixture',
        str(Path(path).with_suffix('.tmp')))
    error.winerror = code
    error.filename2 = str(destination if destination is not None else path)
    return error


class TaskStateRetryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='state retry 中文 space ')
        self.root = Path(self.temporary.name)
        self.manager = TaskManager(catalog_dir=self.root / 'catalog',
            runtime_python=Path(sys.executable), worker_path=self.root / 'unused-worker.py')
        request = TaskRequest(TaskKind.DATASET_ALL, 'retry-project', self.root / 'project',
            'speaker', 'v4', {}, {})
        self.record = TaskRecord('state-test', request, self.root / 'project/speakers/speaker/tasks/state-test',
            status=TaskStatus.RUNNING)
        self.manager._records[self.record.task_id] = self.record
        _atomic_json_write(self.record.state_path, self.record.to_dict())
        self.addCleanup(self.temporary.cleanup)
        self.addCleanup(self.manager.dispose)

    def wait(self, predicate, timeout=6):
        until = time.monotonic() + timeout
        while not predicate() and time.monotonic() < until:
            self.app.processEvents()
            QTest.qWait(5)
        self.assertTrue(predicate(), '有界状态重试没有完成')

    def test_first_transient_replace_denial_recovers_without_false_failure(self):
        for code in (5, 32, 33):
            with self.subTest(winerror=code):
                attempts, heartbeats = [], []
                self.record.error = ''

                def write(path, payload):
                    attempts.append(time.monotonic())
                    if len(attempts) == 1:
                        raise replacement_error(path, code)
                    return _atomic_json_write(path, payload)

                with patch('voicepack_ui.gsv_task_manager._atomic_json_write', side_effect=write):
                    QTimer.singleShot(20, lambda: heartbeats.append(time.monotonic()))
                    self.assertIs(self.manager._persist_safe(self.record), False)
                    self.assertEqual(len(attempts), 1, '首次失败不能同步 sleep／重试')
                    self.assertEqual(self.record.status, TaskStatus.RUNNING)
                    self.assertEqual(self.record.error, '')
                    self.wait(lambda: self.record.task_id not in self.manager._needs_save)
                self.assertEqual(len(attempts), 2)
                self.assertGreaterEqual(attempts[1] - attempts[0], .08)
                self.assertTrue(heartbeats, '重试等待必须保持 Qt 事件循环响应')
                self.assertEqual(self.record.status, TaskStatus.RUNNING)
                self.assertEqual(self.record.error, '')

    def test_repeated_denial_stops_at_five_attempts_and_fails_closed(self):
        self.record.status = TaskStatus.SUCCEEDED
        attempts = []

        def denied(path, payload):
            attempts.append(time.monotonic())
            raise replacement_error(path)

        with patch('voicepack_ui.gsv_task_manager._atomic_json_write', side_effect=denied):
            self.assertIs(self.manager._persist_safe(self.record), False)
            self.wait(lambda: self.record.status == TaskStatus.FAILED)
            QTest.qWait(250)
            self.app.processEvents()
        self.assertEqual(len(attempts), 5, '最多五次写入尝试，不能无界重试')
        self.assertIn('保存任务状态失败', self.record.error)
        self.assertNotIn(self.record.task_id, self.manager._needs_save)

    def test_unrelated_replace_target_or_nonsharing_error_is_immediate_failure(self):
        failures = (
            replacement_error(self.record.state_path, destination=self.root / 'other.json'),
            replacement_error(self.record.state_path, code=112),
            OSError(errno.ENOSPC, 'disk full fixture', str(self.record.state_path)),
            PermissionError(errno.EACCES, 'opening file denied, not replace', str(self.record.state_path)),
        )
        for error in failures:
            with self.subTest(error=str(error)):
                self.record.status, self.record.error = TaskStatus.SUCCEEDED, ''
                with patch('voicepack_ui.gsv_task_manager._atomic_json_write', side_effect=error) as write:
                    self.assertIs(self.manager._persist_safe(self.record), False)
                    self.assertEqual(self.record.status, TaskStatus.FAILED)
                    self.assertIn('保存任务状态失败', self.record.error)
                    QTest.qWait(130)
                    self.app.processEvents()
                    self.assertEqual(write.call_count, 1)
                self.assertNotIn(self.record.task_id, self.manager._needs_save)

    @unittest.skipUnless(os.name == 'nt', '真实 Windows state.json 读句柄阻止原子替换')
    def test_real_windows_read_handle_release_allows_qt_timer_retry(self):
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes, kernel.CloseHandle.restype = (wintypes.HANDLE,), wintypes.BOOL
        # Ordinary read sharing, deliberately no FILE_SHARE_DELETE. The holder
        # is this isolated test, not evidence of the historical production owner.
        handle = kernel.CreateFileW(str(self.record.state_path), 0x80000000, 1, None, 3, 0x80, None)
        self.assertNotEqual(handle, ctypes.c_void_p(-1).value)
        owned, outcomes, heartbeats = [handle], [], []

        def close_reader():
            if owned:
                self.assertTrue(kernel.CloseHandle(owned.pop()))

        self.addCleanup(close_reader)

        def real_write(path, payload):
            try:
                _atomic_json_write(path, payload)
            except OSError as error:
                outcomes.append(dict(winerror=getattr(error, 'winerror', None),
                    filename=getattr(error, 'filename', None), filename2=getattr(error, 'filename2', None)))
                raise
            else:
                outcomes.append(dict(saved=True))

        with patch('voicepack_ui.gsv_task_manager._atomic_json_write', side_effect=real_write):
            started = time.monotonic()
            QTimer.singleShot(150, close_reader)
            QTimer.singleShot(20, lambda: heartbeats.append(True))
            self.record.message = '读句柄已释放后保存'
            self.assertIs(self.manager._persist_safe(self.record), False)
            self.assertEqual(self.record.status, TaskStatus.RUNNING)
            self.wait(lambda: self.record.task_id not in self.manager._needs_save)
        self.assertTrue(heartbeats)
        self.assertIn(outcomes[0]['winerror'], (5, 32, 33))
        self.assertEqual(Path(outcomes[0]['filename2']).resolve(), self.record.state_path.resolve())
        self.assertEqual(outcomes[-1], dict(saved=True))
        self.assertLessEqual(len(outcomes), 5)
        saved = json.loads(self.record.state_path.read_text(encoding='utf-8'))
        self.assertEqual(saved['message'], '读句柄已释放后保存')
        self.assertEqual(self.record.status, TaskStatus.RUNNING)
        self.assertFalse(list(self.record.task_dir.glob('.state.json-*.tmp')))
        print('REAL_WINDOWS_STATE_RETRY ' + json.dumps(dict(
            holder='isolated test read handle, no FILE_SHARE_DELETE', outcomes=outcomes,
            elapsed_seconds=time.monotonic() - started, qt_heartbeat=bool(heartbeats)),
            ensure_ascii=False))


@unittest.skipUnless(os.name == 'nt', '真实轻量 Windows worker／队列，不加载 GSV')
class TerminalStateRetryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    setUp = worker_fixtures.TaskManagerTests.setUp
    tearDown = worker_fixtures.TaskManagerTests.tearDown
    make_manager = worker_fixtures.TaskManagerTests.make_manager
    wait_for = worker_fixtures.TaskManagerTests.wait_for
    request = worker_fixtures.TaskManagerTests.request
    finish = worker_fixtures.TaskManagerTests.finish

    def test_terminal_status_and_queue_wait_for_successful_state_replace(self):
        first = self.manager.submit(self.request())
        second_request = self.request(speaker_index=1)
        second = self.manager.submit(second_request)
        first_record = self.manager.get(first)
        attempts, terminal_notifications, waiting_observations = [], [], []
        second_started = Path(second_request.parameters['started'])

        def changed(task_id):
            if task_id == first and self.manager.get(first).status not in ACTIVE_STATUSES:
                saved = json.loads(first_record.state_path.read_text(encoding='utf-8'))
                terminal_notifications.append((self.manager.get(first).status.value, saved['status']))

        def observe_waiting():
            waiting_observations.append((self.manager._active_id, first_record.status,
                self.manager.get(second).status, second_started.exists()))

        def write(path, payload):
            if Path(path) == first_record.state_path and payload.get('status') == 'succeeded':
                attempts.append(time.monotonic())
                self.assertEqual(self.manager._active_id, first)
                self.assertFalse(second_started.exists(), '前项终态写入前不能启动下一任务')
                if len(attempts) <= 2:
                    if len(attempts) == 1:
                        QTimer.singleShot(25, observe_waiting)
                    raise replacement_error(path)
            return _atomic_json_write(path, payload)

        self.manager.record_changed.connect(changed)
        with patch('voicepack_ui.gsv_task_manager._atomic_json_write', side_effect=write):
            self.finish(first)
            self.finish(second)
        self.assertEqual(len(attempts), 3)
        self.assertTrue(waiting_observations)
        for active_id, status, queued_status, started in waiting_observations:
            self.assertEqual(active_id, first)
            self.assertIn(status, ACTIVE_STATUSES)
            self.assertEqual(queued_status, TaskStatus.QUEUED)
            self.assertFalse(started)
        self.assertTrue(terminal_notifications)
        self.assertTrue(all(pair == ('succeeded', 'succeeded') for pair in terminal_notifications))
        self.assertEqual(first_record.status, TaskStatus.SUCCEEDED, first_record.error)
        self.assertEqual(self.manager.get(second).status, TaskStatus.SUCCEEDED)
        self.assertEqual(first_record.error, '')

    def test_terminal_denial_budget_is_not_reset_by_background_running_state_flush(self):
        first = self.manager.submit(self.request())
        second_request = self.request(speaker_index=1)
        second = self.manager.submit(second_request)
        first_record = self.manager.get(first)
        attempts = []
        terminal_started = False

        def write(path, payload):
            nonlocal terminal_started
            if Path(path) == first_record.state_path and payload.get('status') == 'succeeded':
                terminal_started = True
                attempts.append(time.monotonic())
                self.assertEqual(self.manager._active_id, first)
                self.assertFalse(Path(second_request.parameters['started']).exists())
                raise replacement_error(path)
            if Path(path) == first_record.state_path and terminal_started and payload.get('status') in {
                    'queued', 'preflighting', 'running'}:
                self.fail('终态待保存时被后台非终态写入抢占并清空重试预算')
            return _atomic_json_write(path, payload)

        with patch('voicepack_ui.gsv_task_manager._atomic_json_write', side_effect=write):
            self.finish(first)
            self.finish(second)
        self.assertEqual(len(attempts), 5)
        self.assertEqual(first_record.status, TaskStatus.FAILED)
        self.assertIn('保存任务状态失败', first_record.error)
        self.assertEqual(self.manager.get(second).status, TaskStatus.SUCCEEDED)


if __name__ == '__main__':
    unittest.main()
