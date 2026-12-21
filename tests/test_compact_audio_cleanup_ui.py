"""Scheduling tests only; deletion/PCM tests live in compact audio backend tests."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication
from voicepack_backend.storage import write_json
from voicepack_ui.audio_processing_coordinator import AudioExportCoordinator
from voicepack_ui.gsv_task_contract import TaskStatus


class CompactAudioCleanupUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = str(Path(self.temp.name).resolve())
        write_json(Path(self.project)/'info/project.json', {'schema_version': 2,
            'layout_version': 2, 'storage_profile': 'compact-v1'})
        self.coordinator = AudioExportCoordinator(self.app)
        self.addCleanup(self.coordinator.deleteLater)
        self.addCleanup(self.coordinator.cancel_all)

    def test_cleanup_is_deduplicated_and_freezes_active_tasks_and_visible_sources(self):
        coordinator = self.coordinator
        active_input = str(Path(self.project)/'source_directory')
        manager = SimpleNamespace(records=lambda _: [SimpleNamespace(task_id='active', status=TaskStatus.RUNNING,
            request=SimpleNamespace(inputs={'audio_dir': active_input}, parameters={})),
            SimpleNamespace(task_id='done', status=TaskStatus.SUCCEEDED)])
        coordinator._retirement_managers[self.project] = manager
        player = SimpleNamespace(audio_path=Path(self.project)/'raw.wav', _closed=False)
        window = SimpleNamespace(findChildren=lambda _: [player])
        with patch.object(coordinator, 'start', return_value='cleanup1') as start, patch(
                'PySide6.QtWidgets.QApplication.topLevelWidgets', return_value=[window]):
            coordinator._schedule_compact_retirement(self.project, 'done')
            coordinator._schedule_compact_retirement(self.project, 'done')
        start.assert_called_once()
        request = start.call_args.args[0]
        self.assertEqual(request['operation'], 'retire_compact_sources')
        self.assertEqual(request['active_task_ids'], ['active'])
        self.assertEqual(request['task_ids'], ['done'])
        self.assertEqual(request['protected_paths'], [str(player.audio_path), active_input])

    def test_worker_uses_existing_pool_and_passes_cancellation(self):
        from voicepack_ui.audio_processing_coordinator import _ExportWorker, _ExportSignals
        import threading
        stop = threading.Event()
        events = _ExportSignals()
        rows = []
        events.finished.connect(lambda *args: rows.append(args))
        worker = _ExportWorker('one', {'operation':'retire_compact_sources',
            'project_path':self.project, 'task_ids':['task'], 'protected_paths':['player'],
            'active_task_ids':['running']}, events, stop)
        with patch('voicepack_backend.audio_tracks.retire_compact_raw_sources', return_value={
                'released':[], 'deferred':[], 'failures':[]}) as retire:
            worker.run()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2], '')
        self.assertEqual(retire.call_args.kwargs['task_ids'], ['task'])
        self.assertEqual(retire.call_args.kwargs['protected_paths'], ['player'])
        self.assertFalse(retire.call_args.kwargs['cancelled']())


if __name__ == '__main__':
    unittest.main()
