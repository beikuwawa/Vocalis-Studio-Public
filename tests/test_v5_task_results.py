"""Result validation at the UI boundary, independent of heavy model loading."""
import copy
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from voicepack_backend.inference import inference_items
from voicepack_backend.storage import file_hash
from voicepack_ui.gsv_task_contract import EventKind, TaskEvent, TaskKind, TaskRequest
from voicepack_ui.gsv_task_manager import TaskManager, TaskRecord
from voicepack_ui.project_store import ProjectDraft, ProjectStore


class InferenceResults(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="v5 result 中文 ")
        self.root = Path(self.temp.name)
        self.store = ProjectStore(self.root / "recent.json")
        self.project = self.store.create_project(ProjectDraft(
            category="air", name="验收", parent_dir=self.root, language="zh", speakers=["甲"]), layout_version=1)
        self.sid = self.store.load_project(self.project)["speakers"][0]["id"]
        self.manager = TaskManager(catalog_dir=self.root / "catalog")
        self.manager._result_seen = True
        request = TaskRequest(kind=TaskKind.INFERENCE, project_id="project", project_path=self.project,
            speaker_id=self.sid, gsv_version="v5turbo", inputs={}, parameters={"texts": ["一", "二"]})
        self.record = TaskRecord("run", request, self.project / "speakers" / self.sid / "tasks/run")
        audio = self.project / "speakers" / self.sid / "audio/run/1.wav"
        audio.parent.mkdir(parents=True)
        # This fixture only tests output ownership/hashes, never claims acoustic validity.
        audio.write_bytes(b"test artifact")
        items = inference_items(request.parameters)
        items[0].update(status="succeeded", audio_path=str(audio), sha256=file_hash(audio))
        items[1].update(status="failed", error="specific synthesis failure")
        self.record.outputs = [str(audio)]
        self.record.result_data = dict(validated=True, verified_synthesis=False, pair_id="pair",
            task_id="run", project_id="project", speaker_id=self.sid, outcome="partial", items=items,
            stats=dict(total=2, processed=2, succeeded=1, failed=1))

    def tearDown(self):
        self.manager.dispose()
        self.temp.cleanup()

    def test_partial_validated_audio_does_not_claim_usable_pair(self):
        self.assertEqual(self.manager._result_error(self.record), "")
        self.assertFalse(self.record.result_data["verified_synthesis"])

    def test_wrong_counts_or_claim_of_all_success_rejected(self):
        good = copy.deepcopy(self.record.result_data)
        self.record.result_data["stats"]["failed"] = 0
        self.assertIn("计数", self.manager._result_error(self.record))
        self.record.result_data = good
        self.record.result_data["outcome"] = "succeeded"
        self.assertTrue(self.manager._result_error(self.record))

    def test_missing_failure_diagnostic_and_foreign_item_rejected(self):
        good = copy.deepcopy(self.record.result_data)
        self.record.result_data["items"][1]["error"] = ""
        self.assertIn("诊断", self.manager._result_error(self.record))
        self.record.result_data = good
        self.record.result_data["items"][0]["item_id"] = "another-request"
        self.assertIn("冻结", self.manager._result_error(self.record))

    def test_hash_change_and_foreign_speaker_rejected(self):
        self.record.result_data["items"][0]["sha256"] = "1" * 64
        self.assertIn("SHA", self.manager._result_error(self.record))
        self.record.result_data["speaker_id"] = "other-speaker"
        self.assertIn("归属", self.manager._result_error(self.record))

    def test_complete_success_requires_true_synthesis_verification(self):
        data = self.record.result_data
        data["items"] = data["items"][:1]
        self.record.request.parameters["texts"] = ["一"]
        data.update(outcome="succeeded", stats=dict(total=1, processed=1, succeeded=1, failed=0))
        self.assertTrue(self.manager._result_error(self.record))
        data["verified_synthesis"] = True
        self.assertEqual(self.manager._result_error(self.record), "")

    def test_failed_event_retains_bound_owners_for_failed_only_retry(self):
        data = copy.deepcopy(self.record.result_data)
        data.update(gsv_version="v5turbo", validated=False, outcome="failed")
        for item in data["items"]:
            item.update(status="failed", error="actual item error")
        self.record.result_data = {}
        self.manager._records["run"] = self.record
        self.manager._emit_event(TaskEvent(EventKind.ERROR, "run", "batch failed", data=data))
        from voicepack_backend.inference import retry_failed_inference
        retry = retry_failed_inference(self.record.request.to_dict("run"), self.record.result_data)
        self.assertEqual(len(retry["parameters"]["items"]), 2)
        self.assertFalse(self.record.result_data["validated"])

    def test_failed_event_foreign_owner_never_becomes_retryable(self):
        data = copy.deepcopy(self.record.result_data)
        data.update(speaker_id="another", gsv_version="v5turbo", validated=True)
        self.record.result_data = {}
        self.manager._records["run"] = self.record
        self.manager._emit_event(TaskEvent(EventKind.ERROR, "run", "batch failed", data=data))
        self.assertNotIn("speaker_id", self.record.result_data)
        self.assertFalse(self.record.result_data["validated"])
        self.assertIn("归属", self.record.error)
