"""Small scheduler boundary checks; no FFmpeg, models or user files."""
import contextlib
import threading
import unittest
from unittest.mock import Mock, patch

from voicepack_backend.project_access import ProjectBusyError
from voicepack_ui.audio_processing_coordinator import _ExportWorker, AudioExportCoordinator


class ToolsProcessingBoundaries(unittest.TestCase):
    def test_transient_lease_wait_does_not_repeat_operation(self):
        events = Mock()
        calls = []
        @contextlib.contextmanager
        def lease(_):
            calls.append('enter')
            if len(calls) == 1:
                raise ProjectBusyError('temporary maintenance lease')
            yield
        worker = _ExportWorker('job', {'project_path': 'fixture'}, events, threading.Event())
        worker._run_with_lease = Mock()
        with patch('voicepack_backend.project_access.project_write_scope', lease), \
             patch('voicepack_backend.project_access.access_state', return_value={'state': 'writable'}):
            worker.run()
        self.assertEqual(calls, ['enter', 'enter'])
        worker._run_with_lease.assert_called_once()
        events.finished.emit.assert_not_called()

    def test_persistent_barrier_is_not_retried(self):
        events = Mock()
        worker = _ExportWorker('job', {'project_path': 'fixture'}, events, threading.Event())
        worker._run_with_lease = Mock()
        with patch('voicepack_backend.project_access.project_write_scope', side_effect=ProjectBusyError('barrier')) as enter, \
             patch('voicepack_backend.project_access.access_state', return_value={'state': 'deleting'}):
            worker.run()
        self.assertEqual(enter.call_count, 1)
        worker._run_with_lease.assert_not_called()
        events.finished.emit.assert_called_once()

    def test_cancel_does_not_retry_lease_or_dsp(self):
        events, cancel = Mock(), threading.Event()
        cancel.set()
        worker = _ExportWorker('job', {'project_path': 'fixture'}, events, cancel)
        worker._run_with_lease = Mock()
        with patch('voicepack_backend.project_access.project_write_scope', side_effect=ProjectBusyError('busy')) as enter:
            worker.run()
        self.assertEqual(enter.call_count, 1)
        worker._run_with_lease.assert_not_called()

    def test_tool_external_snapshot_has_no_generated_retirement_job(self):
        coordinator = Mock()
        coordinator._retirement_jobs = {}
        with patch('voicepack_backend.project_paths.compact_storage', return_value=True), \
             patch('voicepack_backend.project_paths.read_project_descriptor', return_value={'workflow': 'tools'}):
            AudioExportCoordinator._schedule_compact_retirement(coordinator, 'fixture', 'source')
        coordinator.start.assert_not_called()
