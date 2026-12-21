"""Event/pool tests use explicit substitutes; they do not claim GSV execution."""
import copy
import os
import threading
import time
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QObject, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from voicepack_ui.audio_processing_coordinator import AudioExportCoordinator
from voicepack_ui.gsv_task_contract import TaskKind, TaskRequest, TaskStatus
from voicepack_ui.gsv_task_manager import TaskRecord
from voicepack_backend.export_settings import export_defaults, processing_hash
from voicepack_backend.audio_processing import processing_identity
from voicepack_backend.audio_export import _manual_item_scope, item_export_key
from voicepack_backend.storage import object_hash, write_json, read_json


class _Manager(QObject):
    record_changed = Signal(str)
    task_event = Signal(object)
    def __init__(self):
        super().__init__()
        self.tasks = {}
    def get(self, task_id):
        return self.tasks.get(task_id)


class PreparationCoordinatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.coordinator = AudioExportCoordinator(self.app)
        self.settings = export_defaults()
        self.item = dict(item_id="one", index=1, status="succeeded", validated=True,
            audio_path="audio.wav", sha256="a" * 64, speaker_id="speaker1", task_id="task1")
        self.temporary = tempfile.TemporaryDirectory(prefix="event 中文 fixtures ")
        self.addCleanup(self.temporary.cleanup)
        self.project = Path(self.temporary.name)

    def tearDown(self):
        self.coordinator.cancel_all()
        self.wait(lambda: not self.coordinator.pending)
        self.coordinator.deleteLater()
        self.app.processEvents()

    def wait(self, predicate):
        deadline = time.monotonic() + 5
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
            QTest.qWait(10)
        self.assertTrue(predicate())

    def ready(self, items, **kwargs):
        prepared = self.project / (items[0]["item_id"] + "-prepared.wav")
        if not prepared.exists():
            prepared.write_bytes(b"explicit worker substitute; not real audio")
        return {"items": [dict(items[0], audio_path=str(prepared), ready_status="ready",
            source_sha256=items[0]["sha256"], settings_hash=processing_hash(kwargs["settings"]),
            processing_identity=processing_identity())], "failures": []}

    def test_two_preparation_limit_snapshot_and_dedup(self):
        lock, counts = threading.Lock(), {"active": 0, "maximum": 0}
        snapshots = []
        def prepare(items, **kwargs):
            with lock:
                counts["active"] += 1
                counts["maximum"] = max(counts["maximum"], counts["active"])
                snapshots.append(copy.deepcopy(kwargs["settings"]))
            time.sleep(.04)
            result = self.ready(items, **kwargs)
            with lock:
                counts["active"] -= 1
            return result
        with patch("voicepack_backend.audio_preparation.prepare_audio_items", side_effect=prepare) as mocked:
            first = self.coordinator.ensure_prepared(self.project, "p1", self.item, self.settings)
            same = self.coordinator.ensure_prepared(self.project, "p1", self.item, self.settings)
            self.assertEqual(first, same)
            for number in range(5):
                self.coordinator.ensure_prepared(self.project, "p1", dict(self.item, item_id=str(number)), self.settings)
            self.settings["target_lufs"] = -18
            self.wait(lambda: not self.coordinator.pending)
            self.assertEqual(mocked.call_count, 6)
            self.assertLessEqual(counts["maximum"], 2)
            self.assertTrue(all(value["target_lufs"] == -10 for value in snapshots))

    def test_saving_sound_settings_does_not_replace_inflight_frozen_settings(self):
        def prepare(items, **kwargs):
            if kwargs["settings"]["target_lufs"] == -10:
                time.sleep(.1)
            return self.ready(items, **kwargs)
        with patch("voicepack_backend.audio_preparation.prepare_audio_items", side_effect=prepare):
            self.coordinator.ensure_prepared(self.project, "p1", self.item, self.settings)
            latest = {**self.settings, "target_lufs": -12}
            self.coordinator.ensure_prepared(self.project, "p1", self.item, latest)
            self.wait(lambda: not self.coordinator.pending)
        row = self.coordinator.preparation_record(self.project, self.item, latest)
        self.assertEqual(row["state"], "ready")
        self.assertEqual(row["settings_hash"], processing_hash(self.settings))
        self.assertEqual(self.coordinator.preparation_record(self.project, self.item, self.settings)["state"], "ready")

    def test_explicit_retry_deduplicates_busy_attempt_then_can_recover_error(self):
        count, lock = [0], threading.Lock()
        def prepare(items, **kwargs):
            with lock:
                count[0] += 1
                position = count[0]
            if position == 1:
                time.sleep(.12)
                return {"items": [], "failures": [{"item_id": "one", "error": "old superseded request", "remediable": False}]}
            return self.ready(items, **kwargs)
        with patch("voicepack_backend.audio_preparation.prepare_audio_items", side_effect=prepare) as mocked:
            self.coordinator.ensure_prepared(self.project, "p1", self.item, self.settings)
            self.wait(lambda: count[0] == 1)
            first = self.coordinator.preparation_record(self.project, self.item, self.settings)["job_id"]
            self.assertEqual(first, self.coordinator.retry_preparation(self.project, "p1", self.item, self.settings))
            self.assertEqual(first, self.coordinator.retry_preparation(self.project, "p1", self.item, self.settings))
            self.wait(lambda: not self.coordinator.pending)
            self.assertEqual(self.coordinator.preparation_record(self.project, self.item, self.settings)["state"], "error")
            self.assertEqual(mocked.call_count, 1)
            latest = self.coordinator.retry_preparation(self.project, "p1", self.item, self.settings)
            self.assertNotEqual(first, latest)
            self.wait(lambda: not self.coordinator.pending)
            self.assertEqual(mocked.call_count, 2)
        record = self.coordinator.preparation_record(self.project, self.item, self.settings)
        self.assertEqual(record["state"], "ready")
        self.assertEqual(record["job_id"], latest)

    def saved_request(self, state="error", item=None):
        item = item or self.item
        request = {"state": state, "scope_hash": object_hash(_manual_item_scope(item)),
            "settings_hash": processing_hash(self.settings), "source_item": copy.deepcopy(item),
            "failure": {"error": "historical failure", "remediable": False}, "submission_id": "old_attempt"}
        write_json(self.project / "audio_preparations.json", {"schema_version": 1, "revision": 1,
            "records": {}, "requests": {item_export_key(item): request}, "candidates": {}})
        return request

    def test_persistent_error_restores_without_processing_and_one_click_recovers(self):
        original = self.saved_request()
        with patch("voicepack_backend.audio_preparation.prepare_audio_items", side_effect=self.ready) as prepare:
            self.coordinator.load_track(self.project, "p1", self.item, self.settings)
            self.wait(lambda: not self.coordinator.pending)
            record = self.coordinator.preparation_record(self.project, self.item, self.settings)
            self.assertEqual(record["state"], "error")
            self.assertEqual(record["error"], "historical failure")
            for _ in range(5):
                self.coordinator.load_track(self.project, "p1", self.item, self.settings)
            self.app.processEvents()
            self.assertEqual(prepare.call_count, 0)
            self.assertEqual(read_json(self.project / "audio_preparations.json")["requests"][item_export_key(self.item)], original)
            identifier = self.coordinator.retry_preparation(self.project, "p1", self.item, self.settings)
            self.assertEqual(identifier, self.coordinator.retry_preparation(self.project, "p1", self.item, self.settings))
            self.wait(lambda: not self.coordinator.pending)
            self.assertEqual(prepare.call_count, 1)
            self.assertEqual(self.coordinator.preparation_record(self.project, self.item, self.settings)["state"], "ready")

    def test_persistent_error_after_reopen_and_failed_retry_never_loops(self):
        self.saved_request()
        failure = {"items": [], "failures": [{"item_id": "one", "error": "still broken", "remediable": False}]}
        with patch("voicepack_backend.audio_preparation.prepare_audio_items", return_value=failure) as prepare:
            for attempt in range(2):
                if attempt:
                    self.coordinator.deleteLater()
                    self.app.processEvents()
                    self.coordinator = AudioExportCoordinator(self.app)
                self.coordinator.load_track(self.project, "p1", self.item, self.settings)
                self.wait(lambda: not self.coordinator.pending)
                self.assertEqual(self.coordinator.preparation_record(self.project, self.item, self.settings)["state"], "error")
                self.assertEqual(prepare.call_count, attempt)
                self.coordinator.retry_preparation(self.project, "p1", self.item, self.settings)
                self.wait(lambda: not self.coordinator.pending)
                self.assertEqual(prepare.call_count, attempt + 1)
                for _ in range(5):
                    self.coordinator.load_track(self.project, "p1", self.item, self.settings)
                QTest.qWait(30)
                self.assertEqual(prepare.call_count, attempt + 1)

    def test_interrupted_request_pending_and_manual_request_do_not_auto_retry(self):
        for stored_state, visible_state in (("preparing", "pending"), ("needs_manual", "needs_manual")):
            with self.subTest(state=stored_state):
                self.saved_request(stored_state)
                self.coordinator._preparations.clear()
                with patch("voicepack_backend.audio_preparation.prepare_audio_items", side_effect=self.ready) as prepare:
                    self.coordinator.load_track(self.project, "p1", self.item, self.settings)
                    self.wait(lambda: not self.coordinator.pending)
                    self.assertEqual(self.coordinator.preparation_record(self.project, self.item, self.settings)["state"], visible_state)
                    self.coordinator.load_track(self.project, "p1", self.item, self.settings)
                    QTest.qWait(30)
                    self.assertEqual(prepare.call_count, 0)

    def test_old_revision_error_not_restored_and_load_never_runs_dsp(self):
        self.saved_request()
        new_item = dict(self.item, sha256="b" * 64)
        component = "explicit injected FFmpeg"
        with patch("voicepack_backend.audio_preparation.prepare_audio_items", side_effect=self.ready) as prepare:
            self.coordinator.load_track(self.project, "p1", new_item, self.settings,
                ffmpeg_path=component, protected_paths=["protected fixture"])
            self.wait(lambda: not self.coordinator.pending)
            self.assertEqual(prepare.call_count, 0)
            row = self.coordinator.preparation_record(self.project, new_item, self.settings)
            self.assertEqual(row["state"], "pending")
            self.assertTrue(row["no_saved_outcome"])
            self.assertIn("explicit injected FFmpeg", read_json(next(
                (self.project / "audio_processing/coordination").glob("*.json")))["component_path"])

    def test_cancelled_generation_does_not_enqueue_late_results(self):
        manager = _Manager()
        request = TaskRequest(TaskKind.INFERENCE, "p1", self.project, "speaker1", "v5turbo", {},
            {"text_lang": "all_zh"}, postprocess_settings=self.settings)
        record = TaskRecord("task1", request, self.project / "tasks/task1", TaskStatus.CANCELLED,
            result_data={"items": [self.item]})
        manager.tasks["task1"] = record
        self.coordinator.attach_manager(manager)
        with patch("voicepack_backend.audio_preparation.prepare_audio_items") as prepare:
            manager.record_changed.emit("task1")
            self.app.processEvents()
            self.assertFalse(self.coordinator.pending)
            self.assertEqual(prepare.call_count, 0)

    def test_cancelled_preparation_remains_pending_until_explicit_retry(self):
        from types import SimpleNamespace
        manager = _Manager()
        request = TaskRequest(TaskKind.INFERENCE, "p1", self.project, "speaker1", "v5turbo", {},
            {"text_lang": "all_zh"}, postprocess_settings=self.settings)
        record = TaskRecord("task1", request, self.project / "tasks/task1", TaskStatus.RUNNING,
            result_data={"items": [self.item]})
        manager.tasks["task1"] = record
        self.coordinator.attach_manager(manager)
        entered = threading.Event()
        def prepare(items, cancelled, **kwargs):
            entered.set()
            while not cancelled():
                time.sleep(.005)
            raise InterruptedError("cancelled substitute")
        with patch("voicepack_backend.audio_preparation.prepare_audio_items", side_effect=prepare) as mocked:
            manager.record_changed.emit("task1")
            self.wait(entered.is_set)
            record.status = TaskStatus.CANCELLING
            manager.task_event.emit(SimpleNamespace(task_id="task1"))
            self.wait(lambda: not self.coordinator.pending)
            self.assertEqual(self.coordinator.preparation_record(self.project, self.item, self.settings)["state"], "pending")
            manager.record_changed.emit("task1")
            self.coordinator.load_track(self.project, "p1", self.item, self.settings)
            QTest.qWait(30)
            self.assertEqual(mocked.call_count, 1)

    def test_late_restore_error_does_not_overwrite_new_revision_or_submit_old_dsp(self):
        self.saved_request()
        from voicepack_backend.audio_preparation import get_preparation_request
        entered = threading.Event()
        def restore(*args, **kwargs):
            entered.set()
            time.sleep(.12)
            return get_preparation_request(*args, **kwargs)
        with (patch("voicepack_backend.audio_preparation.get_preparation_request", side_effect=restore),
              patch("voicepack_backend.audio_preparation.prepare_audio_items", side_effect=self.ready) as prepare):
            self.coordinator.load_track(self.project, "p1", self.item, self.settings)
            self.wait(entered.is_set)
            new_item = dict(self.item, sha256="b" * 64)
            self.coordinator.ensure_prepared(self.project, "p1", new_item, self.settings)
            self.wait(lambda: not self.coordinator.pending)
            self.assertEqual(prepare.call_count, 1)
            self.assertEqual(prepare.call_args.kwargs["items"][0]["sha256"], "b" * 64)
            self.assertEqual(self.coordinator.preparation_record(self.project, new_item, self.settings)["state"], "ready")

    def test_missing_audio_reports_error_without_loading_dsp(self):
        with patch("voicepack_backend.audio_preparation.prepare_audio_items", side_effect=self.ready) as prepare:
            self.coordinator.ensure_prepared(self.project, "p1", self.item, self.settings)
            self.wait(lambda: not self.coordinator.pending)
            record = self.coordinator.preparation_record(self.project, self.item, self.settings)
            Path(record["audio_path"]).unlink()
            self.assertEqual(self.coordinator.preparation_record(self.project, self.item, self.settings)["state"], "error")
            self.coordinator.load_track(self.project, "p1", self.item, self.settings)
            self.wait(lambda: not self.coordinator.pending)
            self.assertEqual(prepare.call_count, 1)

    def test_damaged_locked_edl_restore_is_error_not_legacy_migration_or_dsp(self):
        with (patch("voicepack_backend.audio_tracks.get_locked_track_record", return_value={"kind": "audio_track"}),
              patch("voicepack_backend.audio_tracks.seal_prepared_track", side_effect=AssertionError("must not reseal")) as seal,
              patch("voicepack_backend.audio_preparation.prepare_audio_items", side_effect=AssertionError("must not run DSP")) as prepare):
            self.coordinator.load_track(self.project, "p1", self.item, self.settings)
            self.wait(lambda: not self.coordinator.pending)
            row = self.coordinator.preparation_record(self.project, self.item, self.settings)
            self.assertEqual(row["state"], "error")
            self.assertTrue(row["locked_track"])
            self.assertEqual(self.coordinator.retry_preparation(self.project, "p1", self.item, self.settings), "")
            self.coordinator.load_track(self.project, "p1", self.item, self.settings)
            self.assertFalse(self.coordinator.pending)
            self.assertEqual(seal.call_count, 0)
            self.assertEqual(prepare.call_count, 0)

    def test_generation_event_cannot_reprocess_corrupted_existing_lock(self):
        with (patch("voicepack_backend.audio_tracks.get_locked_track_record", return_value={"kind": "audio_track"}),
              patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("must not run DSP")) as automatic,
              patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("must not run DSP")) as manual):
            self.coordinator.ensure_prepared(self.project, "p1", self.item, self.settings)
            self.wait(lambda: not self.coordinator.pending)
            row = self.coordinator.preparation_record(self.project, self.item, self.settings)
            self.assertEqual(row["state"], "error")
            self.assertTrue(row["locked_track"])
            self.assertEqual(automatic.call_count, 0)
            self.assertEqual(manual.call_count, 0)

    def test_delivery_cache_tracks_clip_specs_and_component_not_future_sound_preferences(self):
        component = self.project / "explicit conversion component fixture.exe"
        component.write_bytes(b"fixture-not-an-executable")
        track = dict(base_id="base1", track_id="base1", base_sha256="a" * 64,
            export_sha256="b" * 64, edit_revision=0, sample_rate=48000, settings=self.settings)
        identity = self.coordinator._delivery_signature(track, self.settings, component)
        changed_sound = dict(self.settings, target_lufs=-18, max_true_peak_dbtp=-6)
        self.assertEqual(identity, self.coordinator._delivery_signature(track, changed_sound, component))
        self.assertNotEqual(identity, self.coordinator._delivery_signature(track, dict(self.settings, sample_rate=16000), component))
        self.assertNotEqual(identity, self.coordinator._delivery_signature(dict(track, edit_revision=1), self.settings, component))
        component.write_bytes(b"changed-conversion-component-fixture")
        self.assertNotEqual(identity, self.coordinator._delivery_signature(track, self.settings, component))

    def test_damaged_legacy_ready_does_not_offer_dsp_retry(self):
        legacy = {"ready_status": "ready", "source_item": copy.deepcopy(self.item)}
        with (patch("voicepack_backend.audio_tracks.get_locked_track_record", return_value=None),
              patch("voicepack_backend.audio_preparation.get_prepared_record", return_value=legacy),
              patch("voicepack_backend.audio_tracks.seal_prepared_track", side_effect=ValueError("缓存缺失")),
              patch("voicepack_backend.audio_preparation.prepare_audio_items", side_effect=AssertionError("must not run DSP")) as prepare):
            self.coordinator.load_track(self.project, "p1", self.item, self.settings)
            self.wait(lambda: not self.coordinator.pending)
            row = self.coordinator.preparation_record(self.project, self.item, self.settings)
            self.assertEqual(row["state"], "error")
            self.assertTrue(row["locked_track"])
            self.assertEqual(self.coordinator.retry_preparation(self.project, "p1", self.item, self.settings), "")
            self.assertEqual(prepare.call_count, 0)

    def test_preference_save_does_not_emit_fake_track_change(self):
        self.coordinator._preparations[self.coordinator._key(self.project, self.item)] = {"state": "ready"}
        changes = []
        self.coordinator.preparation_changed.connect(lambda *args: changes.append(args))
        self.coordinator._settings_saved(self.project)
        self.assertEqual(changes, [])

    def test_failed_same_scope_refresh_keeps_previous_ready_track(self):
        with patch("voicepack_backend.audio_preparation.prepare_audio_items", side_effect=self.ready):
            self.coordinator.ensure_prepared(self.project, "p1", self.item, self.settings)
            self.wait(lambda: not self.coordinator.pending)
        original = self.coordinator.preparation_record(self.project, self.item, self.settings)
        with patch("voicepack_backend.audio_preparation.prepare_audio_items", return_value={"cancelled": True, "items": [], "failures": []}):
            self.coordinator.ensure_prepared(self.project, "p1", self.item, self.settings, force=True)
            self.wait(lambda: not self.coordinator.pending)
        retained = self.coordinator.preparation_record(self.project, self.item, self.settings)
        self.assertEqual(retained["state"], "ready")
        self.assertEqual(retained["audio_path"], original["audio_path"])
        self.assertIn("取消", retained["preparation_warning"])

    def test_live_free_checkpoint_prepares_before_batch_terminal(self):
        manager = _Manager()
        request = TaskRequest(TaskKind.INFERENCE, "p1", self.project, "speaker1", "v5turbo", {},
            {"text_lang": "all_zh"}, postprocess_settings=self.settings)
        record = TaskRecord("task1", request, self.project / "tasks/task1", TaskStatus.RUNNING,
            result_data={"items": [self.item, dict(self.item, item_id="two", status="pending")]})
        manager.tasks["task1"] = record
        self.coordinator.attach_manager(manager)
        with patch("voicepack_backend.audio_preparation.prepare_audio_items", side_effect=self.ready) as prepare:
            manager.record_changed.emit("task1")
            self.wait(lambda: not self.coordinator.pending)
            self.assertEqual(prepare.call_count, 1)
            self.assertEqual(record.status, TaskStatus.RUNNING)
            manager.record_changed.emit("task1")
            self.assertFalse(self.coordinator.pending)
        self.assertEqual(self.coordinator.preparation_record(self.project, self.item, self.settings)["state"], "ready")

    def test_legacy_task_no_automatic_whole_batch_and_contract_roundtrip(self):
        manager = _Manager()
        request = TaskRequest(TaskKind.INFERENCE, "p1", self.project, "speaker1", "v4", {}, {})
        manager.tasks["task1"] = TaskRecord("task1", request, self.project / "tasks/task1",
            TaskStatus.SUCCEEDED, result_data={"items": [self.item]})
        self.coordinator.attach_manager(manager)
        manager.record_changed.emit("task1")
        self.assertFalse(self.coordinator.pending)
        self.assertEqual(TaskRequest.from_dict(request.to_dict()).postprocess_settings, {})
        frozen = TaskRequest.from_dict({**request.to_dict(), "postprocess_settings": self.settings})
        self.assertEqual(frozen.to_dict()["postprocess_settings"], self.settings)

    def test_remedy_cancel_and_directory_only_change(self):
        with patch("voicepack_backend.audio_preparation.prepare_audio_items", return_value={"items": [],
            "failures": [{"item_id": "one", "remediable": True, "failure_id": "failed1", "error": "不可测"}]}):
            self.coordinator.ensure_prepared(self.project, "p1", self.item, self.settings)
            self.wait(lambda: not self.coordinator.pending)
        row = self.coordinator.preparation_record(self.project, self.item, {**self.settings, "export_root": "new root"})
        self.assertEqual(row["state"], "needs_manual")
        self.assertEqual(row["failure"]["failure_id"], "failed1")

    def test_confirmed_audio_publish_freezes_exact_preparation(self):
        pool = unittest.mock.Mock()
        with patch("voicepack_backend.audio_preparation.prepare_audio_items", side_effect=self.ready):
            self.coordinator.ensure_prepared(self.project, "p1", self.item, self.settings)
            self.wait(lambda: not self.coordinator.pending)
        key = self.coordinator._key(self.project, self.item)
        self.coordinator._preparations[key]["preparation_id"] = "submitted_ready"
        with patch("voicepack_ui.audio_processing_coordinator.QThreadPool.globalInstance", return_value=pool):
            identifier = self.coordinator.start(dict(operation="publish", items=[self.item],
                project_path=self.project, project_id="p1", speaker_id="speaker1", task_id="task1",
                settings=self.settings, destination=self.project / "exports"))
        worker = pool.start.call_args.args[0]
        self.coordinator._preparations[key]["preparation_id"] = "later_ready"
        self.assertEqual(worker.arguments["prepared_records"]["one"]["preparation_id"], "submitted_ready")
        self.coordinator._finished(identifier)

    def test_active_air_persisted_checkpoint_adopts_and_prepares_one_item(self):
        from dataclasses import replace
        # Real TaskManager imports this while validating submission. Match that
        # setup rather than deferring a first module import to a Qt test worker.
        from voicepack_backend.inference import validate_inference_items
        from tests.test_air_coordinator import AirCoordinatorTests
        from voicepack_backend.air_voicepack import load_air_store
        from voicepack_backend.storage import write_json
        case = AirCoordinatorTests("runTest")
        case.app = self.app
        case.setUp()
        self.addCleanup(case.tearDown)
        record, _ = case.result()
        record.request = replace(record.request, postprocess_settings=self.settings)
        write_json(record.task_dir / "inference_checkpoint.json", record.result_data)
        self.coordinator.attach_manager(case.manager)
        adoption = case.coordinator()
        updates = []
        adoption.updated.connect(lambda *args: updates.append(args))
        with patch("voicepack_backend.audio_preparation.prepare_audio_items", side_effect=self.ready) as prepare:
            case.manager.record_changed.emit(record.task_id)
            self.wait(lambda: len(updates) == 1 and not self.coordinator.pending)
            self.assertEqual(updates[0][3], "")
            self.assertEqual(record.status, TaskStatus.RUNNING)
            current = load_air_store(case.project)["languages"]["zh"]["items"]["trigger_2"]["current_audio"]
            self.assertIsNotNone(current)
            self.assertEqual(prepare.call_count, 1)
            self.assertEqual(self.coordinator.preparation_record(case.project, current, self.settings)["state"], "ready")


if __name__ == "__main__":
    unittest.main()
