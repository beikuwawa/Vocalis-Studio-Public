"""Service projections over real task records, epoch logs and temporary artifacts."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from voicepack_backend.gsv_task_contract import TaskKind, TaskRequest, TaskStatus
from voicepack_backend.gsv_task_manager import TaskRecord
from voicepack_backend.project_paths import speaker_path, trained_export_directory
from voicepack_backend.storage import write_json
from voicepack_backend.synthesis_draft import AudioDraftStore
from voicepack_backend.training_weights import freeze_weight_policy
from voicepack_service.project_ops import ProjectOpsError
from voicepack_service.training_ops import TrainingOps


class TrainingWeightsServiceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="training weights service ")
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name).resolve()
        write_json(self.project / "project.json", {
            "project_id": "project1", "speakers": [{"id": "speaker1", "name": "Test"}]})
        self.records = {}
        manager = SimpleNamespace(get=self.records.get,
                                  record_changed=SimpleNamespace(connect=lambda receiver: None),
                                  records=lambda project: list(self.records.values()))
        self.ops = TrainingOps(task_manager=manager)
        self.ops.session = {"path": self.project, "speaker_id": "speaker1",
                            "config": {"speakers": [{"id": "speaker1", "model_training_version": "v4"}]},
                            "document": {"project_id": "project1", "speakers": {"speaker1": {}}},
                            "v5_document": {"speakers": {}}}

    def task(self, task_id, kind=TaskKind.SOVITS_TRAIN, status=TaskStatus.SUCCEEDED,
             validated=True, mode="manual", save_every=4):
        task_dir = self.project / "tasks" / task_id
        task_dir.mkdir(parents=True)
        request = TaskRequest(kind=kind, project_id="project1", project_path=self.project,
                              speaker_id="speaker1", gsv_version="v4", inputs={},
                              parameters={"sovits_epochs": 4, "gpt_epochs": 4,
                                          "weight_save_policy": freeze_weight_policy({"mode": mode}, 4, save_every)},
                              dataset_id="dataset1")
        record = TaskRecord(task_id, request, task_dir, status=status,
                            result_data={"validated": validated})
        self.records[task_id] = record
        return record

    def training_artifacts(self, record):
        evidence = record.task_dir / "training_evidence" / "rank-0.jsonl"
        evidence.parent.mkdir()
        with evidence.open("w", encoding="utf-8") as handle:
            for epoch, loss in enumerate((0.4, 0.3, 0.2, 0.25), 1):
                handle.write(json.dumps({"event": "epoch_completed", "kind": "sovits_train", "rank": 0,
                                         "epoch": epoch, "global_step": epoch * 38,
                                         "losses": {"g": {"count": 38, "mean": loss}}}) + "\n")
        root = trained_export_directory(record.request.to_dict(record.task_id))
        root.mkdir(parents=True)
        models = []
        for epoch in (2, 4):
            weight = root / ("registered-e%d.pth" % epoch)
            weight.write_bytes(b"dummy inference weight " + bytes([epoch]))
            models.append({"task_id": record.task_id, "kind": "sovits_train", "epoch": epoch,
                           "path": str(weight), "final": epoch == 4})
        checkpoint = record.task_dir / "checkpoint.pth"
        checkpoint.write_bytes(b"resume checkpoint - untouched")
        record.result_data.update(model_records=models, final_export=models[-1]["path"],
                                  checkpoints=[str(checkpoint)])
        return evidence, checkpoint

    def test_ranked_rows_do_not_invent_files_and_retention_keeps_loss_and_resume(self):
        record = self.task("manual-success")
        log, checkpoint = self.training_artifacts(record)
        before_log, before_checkpoint = log.read_bytes(), checkpoint.read_bytes()
        result = self.ops.weights_get(record.task_id)
        self.assertTrue(result["can_filter"])
        self.assertEqual(result["rows"][0]["epoch"], 4)
        by_epoch = {row["epoch"]: row for row in result["rows"]}
        self.assertEqual(by_epoch[4]["rank"], 1)
        self.assertEqual(by_epoch[3]["rank"], 2)
        for epoch in (1, 3):
            self.assertFalse(by_epoch[epoch]["exists"])
            self.assertEqual(by_epoch[epoch]["id"], "")
            self.assertEqual(by_epoch[epoch]["path"], "")
        before_curve = self.ops.loss_get(record.task_id)["records"]
        with self.assertRaises(ProjectOpsError):
            self.ops.weights_retain(record.task_id, [by_epoch[4]["id"]])
        self.assertTrue(Path(by_epoch[2]["path"]).is_file())
        retained = self.ops.weights_retain(record.task_id, [by_epoch[4]["id"]], confirm_permanent_delete=True)
        self.assertEqual(len(retained["retention"]["deleted"]), 1)
        deleted = retained["retention"]["deleted"][0]
        self.assertFalse(Path(deleted["path"]).exists())
        self.assertFalse((record.task_dir / "weight_recovery").exists())
        self.assertEqual(log.read_bytes(), before_log)
        self.assertEqual(checkpoint.read_bytes(), before_checkpoint)
        self.assertEqual(self.ops.loss_get(record.task_id)["records"], before_curve)
        progress = self.ops._progress_info(record)
        self.assertEqual(progress["completed_epoch_ids"], [1, 2, 3, 4])
        self.assertEqual((progress["completed_epochs"], progress["total_epochs"]), (4, 4))
        self.assertEqual(progress["fraction"], 1.0)

    def test_filter_requires_manual_succeeded_and_validated(self):
        cases = [(TaskStatus.FAILED, True, "manual"), (TaskStatus.CANCELLED, True, "manual"),
                 (TaskStatus.SUCCEEDED, False, "manual"), (TaskStatus.RUNNING, True, "manual"),
                 (TaskStatus.SUCCEEDED, True, "auto")]
        for index, (status, validated, mode) in enumerate(cases):
            with self.subTest(status=status, validated=validated, mode=mode):
                record = self.task("readonly%d" % index, status=status, validated=validated, mode=mode)
                log, checkpoint = self.training_artifacts(record)
                result = self.ops.weights_get(record.task_id)
                self.assertFalse(result["can_filter"])
                self.assertTrue(any(row["exists"] for row in result["rows"]))
                if status == TaskStatus.RUNNING:
                    self.assertEqual([row["epoch"] for row in result["rows"]], [1, 2, 3, 4])
                with self.assertRaises(ProjectOpsError):
                    self.ops.weights_retain(record.task_id, [record.task_id + ":4"])
                self.assertTrue(Path(record.result_data["model_records"][0]["path"]).is_file())
                self.assertFalse((record.task_dir / "weight_recovery").exists())

    def test_shared_selection_and_frozen_inference_reference_block_deletion(self):
        record = self.task("selected")
        self.training_artifacts(record)
        candidate = record.result_data["model_records"][0]
        draft = AudioDraftStore(self.project, "project1", "speaker1")
        settings, revision = draft.load()
        settings["model_selection"] = {"v4": {"sovits": {
            "id": record.task_id + ":2", "task_id": record.task_id, "epoch": 2,
            "path": Path(candidate["path"]).relative_to(self.project).as_posix()}}}
        revision = draft.save(settings, revision)
        rows = self.ops.weights_get(record.task_id)["rows"]
        self.assertTrue(next(row for row in rows if row["epoch"] == 2)["protected"])
        with self.assertRaises(ProjectOpsError):
            self.ops.weights_retain(record.task_id, [record.task_id + ":4"], confirm_permanent_delete=True)
        self.assertTrue(Path(candidate["path"]).is_file())

        settings["model_selection"] = {}
        draft.save(settings, revision)
        inference = self.task("history-reference", kind=TaskKind.INFERENCE)
        inference.request.inputs["sovits_export"] = candidate["path"]
        with self.assertRaises(ProjectOpsError):
            self.ops.weights_retain(record.task_id, [record.task_id + ":4"], confirm_permanent_delete=True)
        self.assertTrue(Path(candidate["path"]).is_file())
        self.assertFalse((record.task_dir / "weight_selection.json").exists())

    def test_completed_evidence_reports_progress_without_inventing_loss(self):
        record = self.task("without-loss")
        log, _ = self.training_artifacts(record)
        log.unlink()
        record.result_data["completed_epochs"] = 4
        record.result_data["model_records"][-1]["global_step"] = 152
        progress = self.ops._progress_info(record)
        self.assertEqual(progress["completed_epoch_ids"], [1, 2, 3, 4])
        self.assertEqual(progress["completed_epochs"], 4)
        self.assertEqual(self.ops.loss_get(record.task_id)["records"], [])
        rows = self.ops.weights_get(record.task_id)["rows"]
        self.assertEqual(next(row for row in rows if row["epoch"] == 4)["global_step"], 152)
        self.assertTrue(all(row["loss"] is None and row["rank"] is None for row in rows))

    def test_preselected_interval_candidates_cannot_be_removed(self):
        record = self.task("preselected", save_every=2)
        self.training_artifacts(record)
        rows = self.ops.weights_get(record.task_id)["rows"]
        self.assertTrue(all(row["protected"] for row in rows if row["exists"]))
        with self.assertRaises(ProjectOpsError):
            self.ops.weights_retain(record.task_id, [record.task_id + ":4"])
        self.assertTrue(all(Path(row["path"]).is_file() for row in rows if row["exists"]))

    def test_dataset_progress_uses_confirmed_stages_not_percent_or_loss(self):
        record = self.task("format", kind=TaskKind.DATASET_ALL, status=TaskStatus.RUNNING)
        record.stage = "1b"
        manifest = speaker_path(self.project, "speaker1", "formatted") / "v4/dataset1/manifest.json"
        write_json(manifest, {"stages": {"1a": {"validated": True}, "1b": {"validated": False}}})
        running = self.ops._progress_info(record)
        self.assertEqual(running["stages"], [{"key": "1a", "state": "done"},
                                            {"key": "1b", "state": "running"},
                                            {"key": "1c", "state": "pending"}])
        self.assertNotIn("fraction", running)
        self.assertNotIn("completed_epochs", running)
        self.assertFalse(self.ops.weights_get(record.task_id)["can_filter"])
        self.assertFalse(self.ops._chart_readers)
        for status in (TaskStatus.FAILED, TaskStatus.CANCELLED):
            record.status = status
            self.assertEqual(self.ops._progress_info(record)["stages"][1]["state"], str(status))
        write_json(manifest, {"stages": {key: {"validated": True} for key in ("1a", "1b", "1c")}})
        record.status = TaskStatus.SUCCEEDED
        self.assertTrue(all(stage["state"] == "done" for stage in self.ops._progress_info(record)["stages"]))


if __name__ == "__main__":
    unittest.main()
