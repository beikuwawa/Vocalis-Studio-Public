"""Qt adoption plus real WAV/manifest validation, with no GSV/GPU execution.

The manager is a signal fixture containing actual TaskRecord objects. Its PCM
outputs are synthetic test files, never represented as real model inference.
Preparation is observed at the scheduling boundary, not faked into ready state.
"""
import copy
import os
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Signal
from PySide6.QtWidgets import QApplication

from voicepack_backend import land_voicepack as land
from voicepack_backend.audio_export import _check_current_source, _manual_item_scope, _validate_item_owner, item_export_key
from voicepack_backend.export_settings import export_defaults
from voicepack_backend.inference import inference_checkpoint
from voicepack_backend.land_lyrics import load_default_land_template
from voicepack_backend.project_paths import audio_path, project_record, speaker_path
from voicepack_backend.storage import file_hash, object_hash, read_json, write_json
from voicepack_ui.air_coordinator import get_air_coordinator
from voicepack_ui.audio_processing_coordinator import AudioExportCoordinator
from voicepack_ui.gsv_task_contract import TaskKind, TaskRequest, TaskStatus
from voicepack_ui.gsv_task_manager import TaskRecord
from voicepack_ui.land_coordinator import get_land_coordinator
from voicepack_ui.synthesis_settings import SynthesisSettingsPanel


def pcm(path, value=1600, frames=1600, rate=8000):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(int(value).to_bytes(2, "little", signed=True) * frames)
    return path


class SignalManager(QObject):
    record_changed = Signal(str)
    task_event = Signal(object)

    def __init__(self):
        super().__init__()
        self.tasks = {}

    def get(self, task_id):
        return self.tasks.get(task_id)

    def records(self, project, **_):
        return [record for record in self.tasks.values()
            if record.request.project_path.resolve() == Path(project).resolve()]


class LandIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.template = load_default_land_template()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="land 集成 空格 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.new_project("原项目", "project1")
        self.pid, self.speaker = "project1", "speaker1"
        self.manager = SignalManager()
        self.coordinators, self.exporters = [], []
        self.observed_updates = []
        self.raw_updates = []
        store = land.load_land_store(self.project)
        self.key, self.second = store["order"][:2]
        self.store = land.update_land_text(self.project, self.key, "测试单条正文", store["revision"])

    def new_project(self, name, project_id):
        project = self.root / name
        project.mkdir()
        write_json(project / "project.json", {"schema_version": 1, "layout_version": 1,
            "category": "land", "project_id": project_id, "name": name,
            "speakers": [{"id": "speaker1", "name": "测试声音"}]})
        land.ensure_land_store(project, project_id, self.template)
        return project

    def tearDown(self):
        for coordinator in self.coordinators:
            coordinator.dispose()
            self.assertTrue(coordinator.pool.waitForDone(5000))
        self.app.processEvents()
        if self.exporters:
            try:
                self.manager.record_changed.disconnect()
            except RuntimeError:
                pass
        for coordinator in self.coordinators:
            coordinator.deleteLater()
        for exporter in self.exporters:
            exporter.cancel_all()
            exporter.deleteLater()
        self.app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def wait(self, predicate):
        deadline = time.monotonic() + 8
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)  # Explicitly yield Python's GIL to the QRunnable.
        self.assertTrue(predicate(), "陆战后台登记未在有界等待内完成: " + repr({
            "updated": self.observed_updates, "raw": self.raw_updates,
            "pending": [(type(coordinator).__name__, coordinator.pending_count, coordinator.pool.activeThreadCount())
                for coordinator in self.coordinators]}))

    def coordinator(self):
        coordinator = get_land_coordinator(self.manager)
        if coordinator not in self.coordinators:
            self.coordinators.append(coordinator)
        if not getattr(coordinator, "_integration_observed", False):
            coordinator._integration_observed = True
            coordinator.updated.connect(lambda project, store, task, error: self.observed_updates.append(
                {"task": task, "error": error, "summary": (store or {}).get("apply_summary")}))
            coordinator._signals.finished.connect(lambda task, fingerprint, project, store, error: self.raw_updates.append(
                {"task": task, "error": error, "store": bool(store)}))
        return coordinator

    def observe_preparations(self):
        exporter = AudioExportCoordinator(self.app)
        self.exporters.append(exporter)
        calls = []
        def observe(project, project_id, item, settings, **_):
            # Read actual durable state at the exact scheduling boundary.
            current = land.load_land_store(project)["items"][item["land_slot_id"]]["current_audio"]
            self.assertEqual(current["task_id"], item["task_id"])
            self.assertEqual(current["sha256"], item["sha256"])
            calls.append((Path(project).resolve(), project_id, copy.deepcopy(item), copy.deepcopy(settings)))
            return "observed-no-dsp"
        exporter.ensure_prepared = observe
        exporter.attach_manager(self.manager)
        for coordinator in (get_air_coordinator(self.manager), get_land_coordinator(self.manager)):
            if coordinator not in self.coordinators:
                self.coordinators.append(coordinator)
        return exporter, calls

    def result(self, task_id="fixture1", *, status=TaskStatus.RUNNING, checkpoint=True):
        store = land.load_land_store(self.project)
        frozen = land.freeze_land_item(store, self.key, overwrite=True)
        parameters = {"items": [copy.deepcopy(frozen)], "land_context": {"items": [copy.deepcopy(frozen)]},
            "text": frozen["text"], "text_lang": "all_zh", "prompt_lang": "all_zh"}
        request = TaskRequest(TaskKind.INFERENCE, self.pid, self.project, self.speaker, "v5turbo", {},
            parameters, postprocess_settings=export_defaults())
        task_dir = speaker_path(self.project, self.speaker, "tasks") / task_id
        task_dir.mkdir(parents=True)
        path = pcm(audio_path(self.project, self.speaker, "zh", "generated") / task_id / "fixture.wav")
        rows = [{"item_id": self.key, "index": frozen["index"], "text": frozen["text"],
            "status": "succeeded", "audio_path": str(path), "sha256": file_hash(path)}]
        inventory = inference_checkpoint(request.to_dict(task_id), rows, "success")
        record = TaskRecord(task_id, request, task_dir, status=status, result_data=inventory)
        self.manager.tasks[task_id] = record
        write_json(record.state_path, record.to_dict())
        write_json(record.request_path, request.to_dict(task_id))
        if checkpoint:
            write_json(task_dir / "inference_checkpoint.json", inventory)
        return record, path

    def adopt(self, record):
        return land.adopt_generated_result(self.project, record.request.to_dict(record.task_id), record.result_data)

    def test_active_checkpoint_adopts_before_one_preparation_and_ignores_air(self):
        _, preparations = self.observe_preparations()
        coordinator = self.coordinator()
        updates, threads = [], []
        coordinator.updated.connect(lambda *args: updates.append(args))
        record, _ = self.result()
        original = land.adopt_generated_result
        def observed(*args, **kwargs):
            threads.append(threading.get_ident())
            return original(*args, **kwargs)
        with patch("voicepack_backend.land_voicepack.adopt_generated_result", side_effect=observed) as adopt:
            for _ in range(40):
                self.manager.record_changed.emit(record.task_id)
            self.wait(lambda: len(updates) == 1 and len(preparations) == 1)
            self.assertEqual(adopt.call_count, 1)
        self.assertNotEqual(threads[0], threading.get_ident())
        self.assertEqual(updates[0][3], "")
        self.assertEqual(preparations[0][2]["scope"], "land")
        self.assertEqual(get_air_coordinator(self.manager).pending_count, 0)
        self.assertFalse(project_record(self.project, "air_voicepack.json").exists())
        record.status = TaskStatus.SUCCEEDED
        for _ in range(5):
            self.manager.record_changed.emit(record.task_id)
        self.app.processEvents()
        self.assertEqual(coordinator.pending_count, 0)
        self.assertEqual(len(preparations), 1)

    def test_active_result_without_durable_checkpoint_waits_instead_of_guessing(self):
        coordinator = self.coordinator()
        updates = []
        coordinator.updated.connect(lambda *args: updates.append(args))
        record, _ = self.result(checkpoint=False)
        self.manager.record_changed.emit(record.task_id)
        self.app.processEvents()
        self.assertEqual(coordinator.pending_count, 0)
        self.assertEqual(updates, [])
        self.assertIsNone(land.load_land_store(self.project)["items"][self.key]["current_audio"])
        write_json(record.task_dir / "inference_checkpoint.json", record.result_data)
        self.manager.record_changed.emit(record.task_id)
        self.wait(lambda: len(updates) == 1)
        self.assertEqual(updates[0][3], "")

    def test_edited_text_while_request_runs_keeps_result_history_not_preparation(self):
        _, preparations = self.observe_preparations()
        coordinator = self.coordinator()
        updates = []
        coordinator.updated.connect(lambda *args: updates.append(args))
        record, _ = self.result()
        land.update_land_text(self.project, self.key, "运行中已改", self.store["revision"])
        self.manager.record_changed.emit(record.task_id)
        self.wait(lambda: len(updates) == 1)
        self.assertEqual(updates[0][1]["apply_summary"]["conflicts"], [self.key])
        self.assertEqual(preparations, [])
        row = land.load_land_store(self.project)["items"][self.key]
        self.assertIsNone(row["current_audio"])
        self.assertEqual(row["text"], "运行中已改")
        self.assertEqual(len(row["history"]), 1)

    def test_wrong_project_checkpoint_fails_and_does_not_initialize_air_or_prepare(self):
        _, preparations = self.observe_preparations()
        coordinator = self.coordinator()
        updates = []
        coordinator.updated.connect(lambda *args: updates.append(args))
        record, _ = self.result()
        bad = copy.deepcopy(record.result_data)
        bad["project_id"] = "other-project"
        write_json(record.task_dir / "inference_checkpoint.json", bad)
        self.manager.record_changed.emit(record.task_id)
        self.wait(lambda: len(updates) == 1)
        self.assertTrue(updates[0][3])
        self.assertEqual(preparations, [])
        self.assertIsNone(land.load_land_store(self.project)["items"][self.key]["current_audio"])
        self.assertFalse(project_record(self.project, "air_voicepack.json").exists())

    def test_mismatched_land_checkpoint_context_is_not_accepted(self):
        coordinator = self.coordinator()
        updates = []
        coordinator.updated.connect(lambda *args: updates.append(args))
        record, _ = self.result()
        corrupted = copy.deepcopy(record.result_data)
        corrupted["land_context"]["items"][0]["prior_audio_id"] = "different-revision"
        write_json(record.task_dir / "inference_checkpoint.json", corrupted)
        self.manager.record_changed.emit(record.task_id)
        self.wait(lambda: len(updates) == 1)
        self.assertTrue(updates[0][3])
        self.assertIsNone(land.load_land_store(self.project)["items"][self.key]["current_audio"])

    def test_reconcile_after_reopen_is_idempotent_and_does_not_prepare_twice(self):
        _, preparations = self.observe_preparations()
        first = self.coordinator()
        updates = []
        first.updated.connect(lambda *args: updates.append(args))
        record, _ = self.result(status=TaskStatus.SUCCEEDED)
        self.manager.record_changed.emit(record.task_id)
        self.wait(lambda: len(updates) == 1)
        before = land.load_land_store(self.project)
        first.dispose()
        recovered = self.coordinator()
        reopened = []
        recovered.updated.connect(lambda *args: reopened.append(args))
        recovered.reconcile(self.project)
        self.wait(lambda: len(reopened) == 1)
        after = land.load_land_store(self.project)
        self.assertEqual(before["revision"], after["revision"])
        self.assertEqual(before["items"][self.key]["current_audio"], after["items"][self.key]["current_audio"])
        self.assertEqual(len(preparations), 1)

    def test_cancelled_request_does_not_automatically_prepare_verified_partial_audio(self):
        _, preparations = self.observe_preparations()
        coordinator = self.coordinator()
        updates = []
        coordinator.updated.connect(lambda *args: updates.append(args))
        record, path = self.result(status=TaskStatus.CANCELLED)
        self.manager.record_changed.emit(record.task_id)
        self.wait(lambda: len(updates) == 1)
        self.assertEqual(preparations, [])
        self.assertTrue(path.exists())

    def test_generated_owner_really_validates_taskrecord_and_pcm_not_source_registry(self):
        record, path = self.result(status=TaskStatus.SUCCEEDED)
        adopted = self.adopt(record)
        item = land.land_audio_item(adopted["items"][self.key])
        with patch("voicepack_backend.land_voicepack.validate_land_source", side_effect=AssertionError("must keep strict generated owner")):
            request = _validate_item_owner(self.project, path, item, self.speaker, record.task_id, self.pid)
            self.assertEqual(request["task_id"], record.task_id)
            pcm(path, value=1900)
            with self.assertRaisesRegex(ValueError, "验证|匹配"):
                _validate_item_owner(self.project, path, item, self.speaker, record.task_id, self.pid)
        self.assertFalse(project_record(self.project, "air_voicepack.json").exists())

    def test_generated_owner_without_taskrecord_is_rejected_not_backfilled(self):
        record, path = self.result(status=TaskStatus.SUCCEEDED)
        adopted = self.adopt(record)
        item = land.land_audio_item(adopted["items"][self.key])
        record.state_path.unlink()
        with self.assertRaisesRegex(ValueError, "任务记录缺失"):
            _validate_item_owner(self.project, path, item, self.speaker, record.task_id, self.pid)
        self.assertFalse(record.state_path.exists())

    def test_external_owner_uses_real_manifest_without_task_and_rejects_forged_generated_kind(self):
        path = pcm(self.root / "外部音频.wav")
        store = land.register_land_source(self.project, self.key, path, "external", self.speaker, self.store["revision"])
        item = land.land_audio_item(store["items"][self.key])
        source = Path(item["audio_path"])
        origin = _validate_item_owner(self.project, source, item, self.speaker, item["task_id"], self.pid)
        self.assertEqual(origin["source_kind"], "external")
        self.assertFalse((speaker_path(self.project, self.speaker, "tasks") / item["task_id"] / "state.json").exists())
        with self.assertRaisesRegex(ValueError, "任务记录缺失"):
            _validate_item_owner(self.project, source, dict(item, source_kind="generated"), self.speaker, item["task_id"], self.pid)
        self.assertTrue(_check_current_source(self.project, item, source, item["sha256"], None) is None)
        self.assertFalse(project_record(self.project, "air_voicepack.json").exists())

    def test_land_key_and_manual_scope_do_not_change_historical_air_free_hashes(self):
        ordinary = {"item_id": "trigger", "trigger_id": "trigger", "language": "zh", "filename": "trigger.wav",
            "sha256": "a" * 64, "audio_id": "audio", "text_revision": 2, "speaker_id": "speaker",
            "task_id": "task", "original_sha256": "b" * 64, "edit_state": None, "text": "原文"}
        legacy = {key: ordinary.get(key) for key in ("item_id", "trigger_id", "language", "filename", "sha256",
            "audio_id", "text_revision", "speaker_id", "task_id", "original_sha256", "edit_state", "text")}
        self.assertEqual(object_hash(_manual_item_scope(ordinary)), object_hash(legacy))
        self.assertEqual(item_export_key(ordinary), "air:zh:trigger")
        free = dict(ordinary)
        free.pop("trigger_id")
        self.assertEqual(item_export_key(free), "free:speaker:task:trigger")
        scoped = dict(ordinary, scope="land", land_slot_id=self.key, source_kind="external", source_id="source")
        self.assertEqual(item_export_key(scoped), "land:" + self.key)
        self.assertEqual(_manual_item_scope(scoped)["source_kind"], "external")
        self.assertNotEqual(object_hash(_manual_item_scope(scoped)), object_hash(legacy))

    def test_land_request_builder_uses_explicit_context_key_and_keeps_reference_language(self):
        frozen = land.freeze_land_item(self.store, self.key)
        base = TaskRequest(TaskKind.INFERENCE, self.pid, self.project, self.speaker, "v5turbo", {},
            {"prompt_text": "实际参考原文", "prompt_lang": "all_ja", "text_lang": "en", "sample_steps": 4})
        panel = SimpleNamespace(_reference_locked=lambda: False, gate_reason=lambda: "", reference_request=lambda: base)
        request = SynthesisSettingsPanel.request_for_items(panel, [frozen], {"items": [frozen]}, context_key="land_context")
        self.assertNotIn("air_context", request.parameters)
        self.assertNotIn("air_voicepack", request.parameters)
        self.assertEqual(request.parameters["prompt_lang"], "all_ja")
        self.assertEqual(request.parameters["text_lang"], "en")
        self.assertEqual(request.parameters["land_context"]["items"][0]["item_id"], self.key)


class ExplicitCopySilenceTests(unittest.TestCase):
    """File/registry checks are real; original-ready-track validation is mocked."""
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="copy 静音 proof ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        write_json(self.root / "project.json", {"schema_version": 1, "category": "land", "project_id": "copyproof",
            "speakers": [{"id": "speaker", "name": "测试"}]})
        self.store = land.ensure_land_store(self.root, "copyproof")
        self.key, self.second = self.store["order"][:2]
        self.silence = pcm(self.root / "original.wav", value=0, frames=800)

    def metadata(self, intentional=True, locked=True):
        item = {"scope": "land", "source_kind": "silence", "item_id": self.key}
        track = {"audio_path": str(self.silence), "export_sha256": file_hash(self.silence), "project_id": "copyproof",
            "speaker_id": "speaker", "track_id": "originaltrack", "base_id": "originalbase", "edit_revision": 0,
            "settings": export_defaults(), "intentional_silence": intentional,
            "land_locked_source": {"source_kind": "silence"} if locked else None}
        return {"source_item": item, "source_track": track}

    def test_verified_explicit_silence_copy_keeps_proof_and_frozen_target(self):
        metadata = self.metadata()
        with patch("voicepack_backend.audio_tracks.validate_track_record", return_value=metadata["source_track"]) as validate:
            saved = land.register_land_source(self.root, self.second, self.silence, "copy", "speaker",
                self.store["revision"], metadata=metadata)
        validate.assert_called_once()
        item = land.land_audio_item(saved["items"][self.second])
        self.assertTrue(item["copy_origin"]["intentional_silence"])
        self.assertTrue(item["copy_origin"]["land_locked_source"])
        # Subsequent validation relies on frozen target/manifest, not old slot's pointer.
        with patch("voicepack_backend.audio_tracks.validate_track_record", side_effect=AssertionError("old track must not be rechecked")):
            accepted = land.validate_land_source(self.root, item, item["audio_path"], "copyproof", "speaker", item["source_id"])
        self.assertEqual(accepted["specification"]["signal_status"], "intentional_silence")
        manifest = self.root / accepted["manifest_path"]
        tampered = read_json(manifest)
        tampered["copy_origin"]["intentional_silence"] = False
        write_json(manifest, tampered)
        with self.assertRaisesRegex(ValueError, "已改变"):
            land.validate_land_source(self.root, item, item["audio_path"], "copyproof", "speaker", item["source_id"])

    def test_unproved_copy_zero_and_ordinary_external_zero_remain_rejected(self):
        for intentional, locked in ((False, True), (True, False)):
            metadata = self.metadata(intentional, locked)
            with patch("voicepack_backend.audio_tracks.validate_track_record", return_value=metadata["source_track"]):
                with self.assertRaisesRegex(ValueError, "静音|证明"):
                    land.register_land_source(self.root, self.second, self.silence, "copy", "speaker",
                        self.store["revision"], metadata=metadata)
        with self.assertRaisesRegex(ValueError, "静音"):
            land.register_land_source(self.root, self.key, self.silence, "external", "speaker", self.store["revision"])
        with self.assertRaisesRegex(ValueError, "来源类型"):
            land.register_land_source(self.root, self.key, self.silence, "unknown", "speaker", self.store["revision"])
        self.assertEqual(land.load_land_store(self.root)["sources"], {})


if __name__ == "__main__":
    unittest.main()
