"""Legacy recovery is read-only; explicit adoption pins verified cache bytes.

Synthetic WAV and real isolated FFmpeg layout/scan checks, not GSV execution.
"""
import copy
import os
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
from tests import test_audio_export_processing as fixtures
from voicepack_backend.audio_preparation import get_prepared_record, prepare_audio_items
from voicepack_backend.audio_tracks import commit_track_edit, get_track, seal_prepared_track
from voicepack_backend.storage import file_hash, read_json, write_json
from voicepack_ui.audio_processing_coordinator import AudioExportCoordinator, _ExportSignals, _ExportWorker


class LegacyPreparationAdoptionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.case = fixtures.AudioConfiguredExportTests(methodName="runTest")
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.item = copy.deepcopy(self.case.items[0])
        result = prepare_audio_items([self.item], project_path=self.case.project, project_id="p1",
            speaker_id="speaker1", task_id="task1", settings=self.case.settings, ffmpeg_path=self.case.ffmpeg)
        self.assertEqual(result["stats"]["ready"], 1, result["failures"])
        self.index = self.case.project / "audio_tracks.json"
        self.index.unlink()
        self.prepared = get_prepared_record(self.case.project, self.item)
        self.prepared_hash = file_hash(self.case.project / "audio_preparations.json")

    def run_worker(self, operation="restore_preparation", cancellation=None, **extra):
        records = []
        signals = _ExportSignals()
        signals.finished.connect(lambda identifier, result, error: records.append((result, error)))
        _ExportWorker("legacy_review_" + operation, dict(operation=operation, project_path=str(self.case.project),
            project_id="p1", items=[self.item], speaker_id="speaker1", task_id="task1",
            settings=self.case.settings, ffmpeg_path=str(self.case.ffmpeg), **extra),
            signals, cancellation or threading.Event()).run()
        self.assertEqual(len(records), 1)
        return records[0]

    def test_passive_worker_returns_candidate_without_writing_track_or_preparation(self):
        with patch("voicepack_backend.audio_tracks.seal_prepared_track", side_effect=AssertionError("passive write")) as seal:
            result, error = self.run_worker()
        self.assertFalse(error)
        self.assertIsNone(result["record"])
        self.assertEqual(result["legacy_prepared"], self.prepared)
        self.assertFalse(self.index.exists())
        self.assertEqual(file_hash(self.case.project / "audio_preparations.json"), self.prepared_hash)
        self.assertEqual(seal.call_count, 0)

    def test_gui_schedules_async_adoption_without_dsp_and_preserves_exact_bytes(self):
        coordinator = AudioExportCoordinator(self.app)
        changes = []
        coordinator.preparation_changed.connect(lambda project, key, row: changes.append(copy.deepcopy(row)))
        try:
            with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("DSP")) as auto, \
                    patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("manual DSP")) as manual, \
                    patch("voicepack_backend.audio_tracks.seal_prepared_track", wraps=seal_prepared_track) as seal:
                restore = coordinator.load_track(self.case.project, "p1", self.item, self.case.settings,
                    ffmpeg_path=self.case.ffmpeg)
                self.assertEqual(coordinator.load_track(self.case.project, "p1", self.item, self.case.settings), restore)
                deadline = time.monotonic() + 5
                while coordinator.pending and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(.005)
                self.assertFalse(coordinator.pending)
                self.assertEqual(seal.call_count, 1)
                self.assertEqual((auto.call_count, manual.call_count), (0, 0))
            self.assertTrue(any(row.get("preparation_purpose") == "adopt_preparation" for row in changes))
            track = get_track(self.case.project, self.item, verify_file=True)
            self.assertIsNotNone(track)
            self.assertEqual(track["base_sha256"], self.prepared["export_sha256"])
            self.assertEqual(coordinator.preparation_record(self.case.project, self.item, self.case.settings)["state"], "ready")
            self.assertEqual(file_hash(self.case.project / "audio_preparations.json"), self.prepared_hash)
        finally:
            coordinator.cancel_all()
            coordinator.deleteLater()
            self.app.processEvents()

    def test_existing_locked_edit_is_read_directly_without_migration(self):
        track = seal_prepared_track(self.case.project, self.item, self.prepared)
        edited = commit_track_edit(self.case.project, self.item, track, "keep", (100, 2100))
        before = file_hash(self.index)
        with patch("voicepack_backend.audio_tracks.seal_prepared_track", side_effect=AssertionError("reseal")) as seal:
            result, error = self.run_worker()
        self.assertFalse(error)
        self.assertEqual(result["record"]["edit_revision"], edited["edit_revision"])
        self.assertIsNone(result["legacy_prepared"])
        self.assertEqual(file_hash(self.index), before)
        self.assertEqual(seal.call_count, 0)

    def test_cancelled_adoption_never_commits_a_base(self):
        cancellation = threading.Event()
        cancellation.set()
        result, error = self.run_worker("adopt_preparation", cancellation, legacy_prepared=self.prepared)
        self.assertTrue(result["cancelled"])
        self.assertFalse(self.index.exists())
        self.assertEqual(file_hash(self.case.project / "audio_preparations.json"), self.prepared_hash)

    def test_changed_ready_pointer_rejects_stale_adoption(self):
        path = self.case.project / "audio_preparations.json"
        store = read_json(path)
        key = next(iter(store["records"]))
        store["records"][key]["preparation_id"] = "newer-authoritative-preparation"
        store["revision"] += 1
        write_json(path, store)
        result, error = self.run_worker("adopt_preparation", legacy_prepared=self.prepared)
        self.assertIsNone(result)
        self.assertIn("准备记录发生改变", error)
        self.assertFalse(self.index.exists())


if __name__ == "__main__":
    unittest.main()
