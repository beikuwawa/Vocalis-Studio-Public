"""Scheduler tests use explicit job completions, not simulated GSV claims."""
import copy
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from voicepack_backend.export_settings import export_defaults
from voicepack_ui.audio_processing_coordinator import AudioExportCoordinator, free_audio_item, air_audio_item
from voicepack_ui.gsv_task_contract import TaskKind, TaskRequest, TaskStatus
from voicepack_ui.gsv_task_manager import TaskRecord


class _Manager(QObject):
    record_changed = Signal(str)
    task_event = Signal(object)

    def __init__(self, record):
        super().__init__()
        self.record = record

    def get(self, identifier):
        return self.record if identifier == self.record.task_id else None


class PreparationOwnershipTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="准备竞争 中文 ")
        self.project = Path(self.temporary.name)
        self.addCleanup(self.temporary.cleanup)
        self.settings = export_defaults()
        self.item = dict(item_id="one", index=1, sha256="a" * 64,
            audio_path="source.wav", status="succeeded", validated=True,
            speaker_id="speaker1", task_id="task1")
        self.coordinator = AudioExportCoordinator(self.app)
        self.launch = patch.object(self.coordinator, "_launch")
        self.launch.start()
        self.drain = patch.object(self.coordinator, "_drain")
        self.drain.start()

    def tearDown(self):
        self.coordinator.cancel_all()
        for identifier in list(self.coordinator.pending):
            self.coordinator._finished(identifier, {"cancelled": True, "items": [], "failures": []})
        self.app.processEvents()
        self.launch.stop()
        self.drain.stop()
        self.coordinator.deleteLater()
        self.app.processEvents()

    def _ready(self, item=None):
        item = item or self.item
        audio = self.project / (item["sha256"][:8] + ".wav")
        audio.write_bytes(b"explicit scheduler fixture; not decoded audio")
        return {"items": [dict(item, audio_path=str(audio), ready_status="ready")], "failures": []}

    def test_placeholder_waits_for_source_registration(self):
        placeholder = dict(self.item, sha256=None)
        self.assertEqual(self.coordinator.load_track(self.project, "p1", placeholder, self.settings), "")
        self.assertEqual(self.coordinator.ensure_prepared(self.project, "p1", placeholder, self.settings), "")
        self.assertFalse(self.coordinator.pending)
        traces = self.coordinator.coordination_diagnostics()
        self.assertEqual({row["reason"] for row in traces}, {"wait_for_registered_source_sha"})
        self.assertTrue(all(row["stack"] for row in traces))
        registered = self.coordinator.ensure_prepared(self.project, "p1", self.item, self.settings)
        self.assertIn(registered, self.coordinator.pending)

    def test_passive_restore_cannot_replace_authority_even_if_paint_record_is_missing(self):
        active = self.coordinator.ensure_prepared(self.project, "p1", self.item, self.settings)
        key = self.coordinator._key(self.project, self.item)
        self.coordinator._preparations.pop(key)
        restored = self.coordinator.load_track(self.project, "p1", self.item, self.settings)
        self.assertEqual(restored, active)
        self.assertEqual(list(self.coordinator.pending), [active])
        self.coordinator._finished(active, self._ready())
        self.assertEqual(self.coordinator.preparation_record(self.project, self.item, self.settings)["state"], "ready")
        self.assertEqual(self.coordinator.coordination_diagnostics()[-1]["reason"], "committed_authoritative_record")

    def test_restore_then_prepare_is_safe_in_both_completion_orders(self):
        for restore_first in (True, False):
            with self.subTest(restore_first=restore_first):
                item = dict(self.item, item_id="order_%s" % restore_first)
                restore = self.coordinator.load_track(self.project, "p1", item, self.settings)
                prepare = self.coordinator.ensure_prepared(self.project, "p1", item, self.settings)
                self.assertNotEqual(restore, prepare)
                self.assertTrue(self.coordinator.pending[restore].is_set())
                callbacks = [(restore, {"request": {"state": "preparing"}}), (prepare, self._ready(item))]
                for identifier, result in callbacks if restore_first else reversed(callbacks):
                    self.coordinator._finished(identifier, result)
                current = self.coordinator.preparation_record(self.project, item, self.settings)
                self.assertEqual(current["state"], "ready")
                self.assertEqual(current["job_id"], prepare)

    def test_direct_restore_start_joins_prepare_or_confirmation(self):
        for operation in ("prepare", "confirm_prepare"):
            with self.subTest(operation=operation):
                item = dict(self.item, item_id=operation)
                arguments = dict(project_path=self.project, project_id="p1", settings=self.settings,
                    items=[item], speaker_id="speaker1", task_id="task1", operation=operation)
                active = self.coordinator.start(arguments)
                restore = self.coordinator.start(dict(arguments, operation="restore_preparation"))
                self.assertEqual(active, restore)
                self.coordinator._finished(active, self._ready(item))
                self.assertEqual(self.coordinator.preparation_record(self.project, item, self.settings)["state"], "ready")

    def test_passive_different_revision_cannot_advance_active_source(self):
        active = self.coordinator.ensure_prepared(self.project, "p1", self.item, self.settings)
        old_scope = dict(self.item, sha256="b" * 64)
        self.assertEqual(self.coordinator.load_track(self.project, "p1", old_scope, self.settings), "")
        self.assertEqual(list(self.coordinator.pending), [active])
        self.coordinator._finished(active, self._ready())
        self.assertEqual(self.coordinator.preparation_record(self.project, self.item, self.settings)["state"], "ready")

    def test_new_authoritative_revision_rejects_late_old_prepare(self):
        old_job = self.coordinator.ensure_prepared(self.project, "p1", self.item, self.settings)
        new = dict(self.item, sha256="b" * 64)
        new_job = self.coordinator.ensure_prepared(self.project, "p1", new, self.settings)
        self.coordinator._finished(new_job, self._ready(new))
        self.coordinator._finished(old_job, self._ready())
        row = self.coordinator.preparation_record(self.project, new, self.settings)
        self.assertEqual(row["state"], "ready")
        self.assertEqual(row["item"]["sha256"], "b" * 64)
        self.assertEqual(row["job_id"], new_job)

    def _legacy_candidate(self, item=None):
        return {"ready_status": "ready", "preparation_id": "legacy-ready",
            "source_item": copy.deepcopy(item or self.item)}

    def test_current_restore_schedules_one_explicit_adoption_owner(self):
        restore = self.coordinator.load_track(self.project, "p1", self.item, self.settings)
        self.coordinator._finished(restore, {"legacy_prepared": self._legacy_candidate()})
        adoption = next(iter(self.coordinator.pending))
        self.assertNotEqual(restore, adoption)
        arguments = self.coordinator._arguments[adoption]
        self.assertEqual(arguments["operation"], "adopt_preparation")
        self.assertTrue(self.coordinator._authoritative_preparation(arguments))
        self.assertEqual(self.coordinator.load_track(self.project, "p1", self.item, self.settings), adoption)
        self.assertEqual(self.coordinator.ensure_prepared(self.project, "p1", self.item, self.settings), adoption)
        self.assertEqual(self.coordinator.start(copy.deepcopy(arguments)), adoption)
        self.assertEqual(list(self.coordinator.pending), [adoption])
        self.coordinator._finished(adoption, self._ready())
        self.assertEqual(self.coordinator.preparation_record(self.project, self.item, self.settings)["state"], "ready")

    def test_late_legacy_candidate_cannot_schedule_adoption_after_new_source(self):
        restore = self.coordinator.load_track(self.project, "p1", self.item, self.settings)
        newer = dict(self.item, sha256="b" * 64)
        prepare = self.coordinator.ensure_prepared(self.project, "p1", newer, self.settings)
        self.assertTrue(self.coordinator.pending[restore].is_set())
        self.coordinator._finished(restore, {"legacy_prepared": self._legacy_candidate()})
        self.assertEqual(list(self.coordinator.pending), [prepare])
        self.assertFalse(any(row["operation"] == "adopt_preparation" for row in self.coordinator._arguments.values()))
        self.coordinator._finished(prepare, self._ready(newer))
        self.assertEqual(self.coordinator.preparation_record(self.project, newer, self.settings)["job_id"], prepare)

    def test_new_preparation_supersedes_adoption_in_same_or_new_source_scope(self):
        for new_scope in (False, True):
            with self.subTest(new_scope=new_scope):
                item = dict(self.item, item_id="adopt_%s" % new_scope)
                restore = self.coordinator.load_track(self.project, "p1", item, self.settings)
                self.coordinator._finished(restore, {"legacy_prepared": self._legacy_candidate(item)})
                adoption = next(identifier for identifier in self.coordinator.pending
                    if self.coordinator._arguments[identifier]["items"][0]["item_id"] == item["item_id"])
                current = dict(item, sha256="b" * 64) if new_scope else item
                prepare = self.coordinator.start(dict(project_path=self.project, project_id="p1",
                    settings=self.settings, items=[current], speaker_id="speaker1", task_id="task1", operation="prepare"))
                self.assertNotEqual(adoption, prepare)
                self.assertTrue(self.coordinator.pending[adoption].is_set())
                self.coordinator._finished(prepare, self._ready(current))
                self.coordinator._finished(adoption, self._ready(item))
                self.assertEqual(self.coordinator.preparation_record(self.project, current, self.settings)["job_id"], prepare)

    def test_cancelled_restore_never_schedules_candidate_adoption(self):
        restore = self.coordinator.load_track(self.project, "p1", self.item, self.settings)
        self.coordinator.pending[restore].set()
        # The worker may have queued completion before the user cancelled.
        self.coordinator._finished(restore, {"legacy_prepared": self._legacy_candidate()})
        self.assertFalse(self.coordinator.pending)
        self.assertEqual(self.coordinator.preparation_record(self.project, self.item, self.settings)["state"], "pending")

    def test_cancel_after_adoption_worker_completion_rejects_late_ready(self):
        restore = self.coordinator.load_track(self.project, "p1", self.item, self.settings)
        self.coordinator._finished(restore, {"legacy_prepared": self._legacy_candidate()})
        adoption = next(iter(self.coordinator.pending))
        self.coordinator.pending[adoption].set()
        self.coordinator._finished(adoption, self._ready())
        self.assertEqual(self.coordinator.preparation_record(self.project, self.item, self.settings)["state"], "pending")
        self.assertFalse(self.coordinator.pending)

    def test_mismatched_candidate_is_rejected_without_adoption(self):
        restore = self.coordinator.load_track(self.project, "p1", self.item, self.settings)
        self.coordinator._finished(restore, {"legacy_prepared": self._legacy_candidate(dict(self.item, sha256="b" * 64))})
        self.assertFalse(self.coordinator.pending)
        self.assertEqual(self.coordinator.coordination_diagnostics()[-1]["reason"], "rejected_legacy_candidate_source")

    def test_manual_effect_preview_does_not_steal_track_preparation(self):
        active = self.coordinator.ensure_prepared(self.project, "p1", self.item, self.settings)
        preview = self.coordinator.start(dict(project_path=self.project, project_id="p1", settings=self.settings,
            items=[self.item], operation="prepare", manual_parameters={"gain_db": 0}))
        self.assertNotEqual(preview, active)
        self.coordinator._finished(preview, self._ready())
        self.coordinator._finished(active, self._ready())
        self.assertEqual(self.coordinator.preparation_record(self.project, self.item, self.settings)["job_id"], active)

    def test_free_live_result_selection_is_merged_without_repeat_dsp(self):
        request = TaskRequest(TaskKind.INFERENCE, "p1", self.project, "speaker1", "v5turbo", {},
            {"text_lang": "all_zh"}, postprocess_settings=self.settings)
        task = TaskRecord("task1", request, self.project / "tasks/task1", TaskStatus.RUNNING,
            result_data={"items": [copy.deepcopy(self.item)]})
        manager = _Manager(task)
        self.coordinator.attach_manager(manager)
        selected = free_audio_item(self.item, "speaker1", "task1", "all_zh")
        restores = []

        def reentrant_selection(project, key, record):
            if record.get("state") == "preparing":
                restores.append(self.coordinator.load_track(self.project, "p1", selected, self.settings))

        self.coordinator.preparation_changed.connect(reentrant_selection)
        manager.record_changed.emit("task1")
        active = next(iter(self.coordinator.pending))
        self.assertEqual(restores, [active])
        for _ in range(3):
            manager.record_changed.emit("task1")
            self.coordinator.load_track(self.project, "p1", selected, self.settings)
        self.assertEqual(list(self.coordinator.pending), [active])
        self.coordinator._finished(active, self._ready(selected))
        self.assertEqual(self.coordinator.preparation_record(self.project, selected, self.settings)["state"], "ready")

    def test_free_audio_item_normalizes_target_language_without_mutating_input(self):
        for requested, expected in (("all_zh", "zh"), ("all_ja", "jp"), ("en", "en"), ("ja", "jp")):
            with self.subTest(requested=requested):
                row = dict(self.item, language="saved original field",
                           details={"reference": ["original reference"]})
                original = copy.deepcopy(row)
                item = free_audio_item(row, "selected_speaker", "selected_task", requested)
                self.assertEqual(item["language"], expected)
                self.assertEqual(item["speaker_id"], "selected_speaker")
                self.assertEqual(item["task_id"], "selected_task")
                self.assertEqual(item["filename"], "0001.wav")
                self.assertEqual(row, original)
                item["details"]["reference"].append("only the copied item changes")
                self.assertEqual(row, original)

    def test_free_generation_schedules_project_language_and_preserves_reference_language(self):
        for requested, expected in (("all_zh", "zh"), ("all_ja", "jp"), ("en", "en"), ("ja", "jp")):
            with self.subTest(requested=requested):
                identifier = "task_" + requested
                row = dict(self.item, item_id="item_" + requested, task_id=identifier)
                request = TaskRequest(TaskKind.INFERENCE, "p1", self.project, "speaker1", "v5turbo", {},
                    {"text_lang": requested, "prompt_lang": "all_zh", "prompt_text": "冻结的中文参考"},
                    postprocess_settings=self.settings)
                request_before = copy.deepcopy(request.to_dict())
                row_before = copy.deepcopy(row)
                task = TaskRecord(identifier, request, self.project / "tasks" / identifier,
                    TaskStatus.RUNNING, result_data={"items": [row]})
                manager = _Manager(task)
                before = len(self.coordinator.pending)
                self.coordinator._generated_changed(manager, identifier)
                self.assertEqual(len(self.coordinator.pending), before + 1)
                scheduled = [value for value in self.coordinator._arguments.values()
                             if value.get("task_id") == identifier]
                self.assertEqual(len(scheduled), 1)
                self.assertEqual(scheduled[0]["operation"], "prepare")
                self.assertEqual(scheduled[0]["items"][0]["language"], expected)
                self.assertEqual(request.to_dict(), request_before)
                self.assertEqual(request.parameters["prompt_lang"], "all_zh")
                self.assertEqual(request.parameters["text_lang"], requested)
                self.assertEqual(row, row_before)
                # Repeated completion/selection events join this revision;
                # language normalization must not create a second DSP job.
                self.coordinator._generated_changed(manager, identifier)
                self.assertEqual(len(self.coordinator.pending), before + 1)

    def test_air_adoption_and_selection_share_one_owner(self):
        request = TaskRequest(TaskKind.INFERENCE, "p1", self.project, "speaker1", "v5turbo", {},
            {"air_context": {"language": "zh"}}, postprocess_settings=self.settings)
        task = TaskRecord("task1", request, self.project / "tasks/task1", TaskStatus.RUNNING)
        manager = _Manager(task)
        row = dict(trigger_id="vws_1", filename="vws_1.wav", text="可靠测试文本", current_audio=self.item)
        store = {"apply_summary": {"adopted": ["vws_1"]}, "languages": {"zh": {"items": {"vws_1": row}}}}
        self.coordinator._air_adopted(manager, str(self.project), store, "task1", "")
        active = next(iter(self.coordinator.pending))
        selected = air_audio_item(row, "zh")
        self.assertEqual(self.coordinator.load_track(self.project, "p1", selected, self.settings), active)
        self.coordinator._finished(active, self._ready(selected))
        self.assertEqual(self.coordinator.preparation_record(self.project, selected, self.settings)["state"], "ready")


if __name__ == "__main__":
    unittest.main()
