"""Real TensorBoard files and service projection; no training process or GPU."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tensorboard.compat.proto.event_pb2 import Event
from tensorboard.compat.proto.summary_pb2 import Summary
from tensorboard.summary.writer.event_file_writer import EventFileWriter
from voicepack_backend.gsv_task_contract import TaskKind, TaskRequest, TaskStatus
from voicepack_backend.gsv_task_manager import TaskRecord
from voicepack_backend.training_loss import rank_epoch_stability
from voicepack_service.training_ops import TrainingOps


def epoch_line(epoch, losses, step=None, kind="sovits_train", prefix=True):
    record = {"event": "epoch_completed", "kind": kind, "rank": 0,
              "epoch": epoch, "global_step": step,
              "losses": {name: {"count": 38, "mean": value} for name, value in losses.items()}}
    return ("VOICEWT_TRAIN_EPOCH " if prefix else "") + json.dumps(record) + "\n"


class TrainingLossServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="training TensorBoard 中文 ")
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name).resolve()
        self.records = {}
        self.ops = TrainingOps(task_manager=SimpleNamespace(get=self.records.get))
        self.ops.session = {"path": self.project, "speaker_id": "speaker1"}

    def record(self, task_id, kind=TaskKind.SOVITS_TRAIN, version="v4", status=TaskStatus.RUNNING):
        task_dir = self.project / "tasks" / task_id
        task_dir.mkdir(parents=True)
        model_dir = self.project / "models" / task_id
        model_dir.mkdir(parents=True)
        request = TaskRequest(kind=kind, project_id="project1", project_path=self.project,
                              speaker_id="speaker1", gsv_version=version, inputs={}, parameters={})
        record = TaskRecord(task_id, request, task_dir, status=status,
                            result_data={"model_dir": str(model_dir)})
        self.records[task_id] = record
        return record, model_dir

    def writer(self, record):
        folder = Path(record.result_data["model_dir"]) / "checkpoints"
        if record.request.kind == TaskKind.GPT_TRAIN:
            folder = folder / "checkpoints" / "version_0"
        writer = EventFileWriter(str(folder))
        self.addCleanup(writer.close)
        return writer

    def emit(self, writer, step, values):
        writer.add_event(Event(step=step, summary=Summary(value=[
            Summary.Value(tag=tag, simple_value=value) for tag, value in values.items()])))
        writer.flush()

    def evidence(self, record, text):
        path = record.task_dir / "training_evidence" / "rank-0.jsonl"
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_v2_metrics_keep_own_raw_coordinates_and_values(self):
        record, _ = self.record("gan", version="v2ProPlus")
        writer = self.writer(record)
        self.emit(writer, 0, {"loss/g/total": 5.25, "loss/d/total": 2.5})
        self.emit(writer, 100, {"loss/g/total": 4.25, "loss/d/total": 1.5, "loss/g/mel": 0.5})
        self.evidence(record, epoch_line(1, {"g": 99, "d": 98}, 101))
        result = self.ops.loss_get("gan")
        self.assertEqual(result["series"]["loss/g/total"], [5.25, 4.25])
        self.assertEqual(result["series"]["loss/d/total"], [2.5, 1.5])
        self.assertEqual(result["series_steps"]["loss/g/mel"], [100])
        self.assertEqual(result["series_epochs"]["loss/g/total"], [1, 1])
        self.assertEqual(result["records"][0]["losses"], {"g": 99., "d": 98.})
        self.assertEqual(result["source"], "TensorBoard")

    def test_v4_sparse_events_are_not_replaced_by_ten_epoch_means(self):
        record, _ = self.record("cfm")
        writer = self.writer(record)
        self.evidence(record, "".join(epoch_line(epoch, {"g": 0.5}, epoch * 38)
                                      for epoch in range(1, 11)))
        for step, value in ((0, .125), (100, .25), (200, .375), (300, .5)):
            self.emit(writer, step, {"loss/g/total": value})
        result = self.ops.loss_get(record.task_id)
        self.assertEqual(result["series"]["loss/g/total"], [.125, .25, .375, .5])
        self.assertEqual(result["series_steps"]["loss/g/total"], [0, 100, 200, 300])
        self.assertEqual(result["series_epochs"]["loss/g/total"], [1, 3, 6, 8])
        self.assertEqual(result["latest_step"], 300)
        self.assertEqual(len(result["records"]), 10)

    def test_gpt_step_and_epoch_metrics_are_separate_and_use_event_epoch(self):
        record, _ = self.record("gpt", kind=TaskKind.GPT_TRAIN)
        writer = self.writer(record)
        self.emit(writer, 18, {"total_loss_epoch": 1.75, "epoch": 0})
        self.emit(writer, 37, {"total_loss_epoch": 1.5, "epoch": 1})
        self.emit(writer, 49, {"total_loss_step": 1.125, "epoch": 2})
        result = self.ops.loss_get(record.task_id)
        self.assertEqual(result["series"], {"total_loss_step": [1.125], "total_loss_epoch": [1.75, 1.5]})
        self.assertEqual(result["series_steps"]["total_loss_epoch"], [18, 37])
        self.assertEqual(result["series_epochs"]["total_loss_epoch"], [1, 2])
        self.assertEqual(result["series_epochs"]["total_loss_step"], [3])
        self.assertEqual((result["latest_step"], result["latest_epoch"]), (49, 3))
        evidence = self.ops._epoch_records(record, "gpt_train")
        self.assertEqual([(r["epoch"], r["losses"]["total_loss"]) for r in evidence],
                         [(1, 1.75), (2, 1.5)])
        self.emit(writer, 55, {"total_loss_epoch": 1.25})
        self.assertEqual(self.ops._epoch_records(record, "gpt_train"), evidence)

    def test_incremental_poll_does_not_duplicate_or_replace_loader(self):
        record, _ = self.record("incremental")
        self.assertEqual(self.ops.loss_get(record.task_id)["placeholder_code"], "waiting_for_loss")
        writer = self.writer(record)
        self.emit(writer, 0, {"loss/g/total": .5})
        self.assertEqual(self.ops.loss_get(record.task_id)["series"]["loss/g/total"], [.5])
        reader = self.ops._chart_readers["sovits_train"][1]
        loader = next(iter(reader._loaders.values()))
        self.emit(writer, 100, {"loss/g/total": .25})
        self.evidence(record, epoch_line(1, {"g": 99}, 120))
        result = self.ops.loss_get(record.task_id)
        self.assertIs(next(iter(reader._loaders.values())), loader)
        self.assertEqual(result["series"]["loss/g/total"], [.5, .25])
        self.assertEqual(self.ops.loss_get(record.task_id)["series"], result["series"])
        record.status = TaskStatus.SUCCEEDED
        self.assertFalse(self.ops.loss_get(record.task_id)["polling"])

    def test_epoch_log_without_tensorboard_is_not_substituted_for_curve(self):
        record, model = self.record("history", status=TaskStatus.SUCCEEDED)
        (model / "train.log").write_text(epoch_line(1, {"g": 8}, 38), encoding="utf-8")
        result = self.ops.loss_get(record.task_id)
        self.assertEqual(result["placeholder_code"], "no_history_loss")
        self.assertEqual(result["series"], {})
        self.assertEqual(result["records"][0]["losses"], {"g": 8.})
        self.assertFalse(result["polling"])

    def test_visible_chart_cursor_sends_only_appended_or_relabelled_tail(self):
        record, _ = self.record("incremental", kind=TaskKind.GPT_TRAIN)
        writer = self.writer(record)
        self.emit(writer, 49, {"total_loss_step": 2., "epoch": 0})
        initial = self.ops.loss_get(record.task_id, "")
        self.assertEqual(initial["splice_from"], {"total_loss_step": 0})
        idle = self.ops.loss_get(record.task_id, initial["cursor"])
        self.assertTrue(idle["ready"])
        self.assertEqual(idle["series"], {})
        self.assertEqual(idle["cursor"], initial["cursor"])
        self.emit(writer, 99, {"total_loss_step": 1.5})
        change = self.ops.loss_get(record.task_id, idle["cursor"])
        self.assertEqual(change["series"], {"total_loss_step": [1.5]})
        self.assertEqual(change["series_epochs"], {"total_loss_step": [None]})
        self.assertEqual(change["splice_from"], {"total_loss_step": 1})
        self.emit(writer, 99, {"epoch": 1, "total_loss_epoch": 1.625})
        labelled = self.ops.loss_get(record.task_id, change["cursor"])
        self.assertEqual(labelled["splice_from"], {"total_loss_step": 1, "total_loss_epoch": 0})
        self.assertEqual(labelled["series_epochs"]["total_loss_step"], [2])
        reopened = self.ops.loss_get(record.task_id, initial["cursor"])
        self.assertEqual(reopened["series"]["total_loss_step"], [2., 1.5])
        self.assertEqual(reopened["series_steps"]["total_loss_step"], [49, 99])

    def test_progress_reader_is_reused_on_first_chart_request(self):
        record, _ = self.record("handoff")
        self.evidence(record, epoch_line(1, {"g": 0.5}, 100))
        reader = self.ops._epoch_monitor(record, "sovits_train")
        old_offset = reader.offset
        self.ops.loss_get(record.task_id, "")
        monitor = self.ops._chart_readers["sovits_train"][1]
        self.assertIs(monitor._evidence, reader)
        self.assertEqual(monitor._evidence.offset, old_offset)

    def test_native_gpt_tqdm_refresh_and_tensorboard_overlap(self):
        record, _ = self.record("lightning", kind=TaskKind.GPT_TRAIN)
        writer = self.writer(record)
        log = record.task_dir / "worker.log"
        log.write_text("[stderr] Epoch 0: 50%|x | 1/2 [v_num=0, total_loss_step=2e+3]\n"
                       "[stderr] Epoch 0: 100%|xx| 2/2 [v_num=0, total_loss_step=2e+3]\n",
                       encoding="utf-8")
        first = self.ops.loss_get(record.task_id, "")
        self.assertEqual(first["series"], {"total_loss_step": [2000.]})
        with log.open("a", encoding="utf-8") as f:
            f.write("Epoch 0: 100%|xx| 2/2 [v_num=0, total_loss_step=1.51]\n"
                    "Epoch 1: 0%| | 0/2 [v_num=0, total_loss_step=1.51]\n"
                    "Epoch 1: 50%|x | 1/2 [v_num=0, total_loss_step=1.51]\n"
                    "Epoch 1: 50%|x | 1/2 [v_num=0, total_loss_step=1.51]\n")
        second = self.ops.loss_get(record.task_id, first["cursor"])
        self.assertEqual(second["series_steps"]["total_loss_step"], [1, 2])
        self.assertEqual(second["series_epochs"]["total_loss_step"], [1, 2])
        self.assertEqual(self.ops._epoch_records(record, "gpt_train"), [])
        self.emit(writer, 1, {"total_loss_step": 1.51171875, "total_loss_epoch": 1.75, "epoch": 0})
        precise = self.ops.loss_get(record.task_id, second["cursor"])
        self.assertEqual(precise["splice_from"]["total_loss_step"], 1)
        self.assertEqual(precise["series"]["total_loss_step"], [1.51171875, 1.51])
        self.assertEqual(precise["series"]["total_loss_epoch"], [1.75])
        self.assertEqual(len(self.ops._epoch_records(record, "gpt_train")), 1)

    def test_switching_tasks_clears_curve_and_metadata(self):
        first, _ = self.record("first")
        self.emit(self.writer(first), 100, {"loss/g/total": 8})
        self.assertEqual(self.ops.loss_get(first.task_id)["latest"], 8)
        second, _ = self.record("second", kind=TaskKind.GPT_TRAIN)
        waiting = self.ops.loss_get(second.task_id)
        self.assertEqual(waiting["series"], {})
        self.assertIsNone(waiting["latest_step"])
        self.assertIsNone(waiting["latest_epoch"])
        self.assertEqual(self.ops.loss_get(first.task_id)["series"], {"loss/g/total": [8.]})

    def test_non_training_tasks_do_not_open_events(self):
        for kind in ("device_probe", TaskKind.DATASET_ALL, TaskKind.ASR):
            record, _ = self.record(str(kind), kind=kind, version="not-a-model")
            result = self.ops.loss_get(record.task_id)
            self.assertEqual(result["placeholder_code"], "not_a_training_task")
            self.assertFalse(result["polling"])
            self.assertFalse(self.ops._chart_readers)

    def test_current_epoch_is_selectable_before_completion_and_terminal_read_keeps_last_point(self):
        record, _ = self.record("active")
        writer = self.writer(record)
        self.emit(writer, 38, {"loss/g/total": .5, "vocalis/epoch": 2})
        first = self.ops.loss_get(record.task_id)
        self.assertEqual(first["available_epochs"], [2])
        self.assertEqual(first["epochs"], [])
        self.assertEqual(first["series_epochs"]["loss/g/total"], [2])
        reader = self.ops._chart_readers["sovits_train"][1]
        other, _ = self.record("gpt", kind=TaskKind.GPT_TRAIN)
        self.ops.loss_get(other.task_id)
        self.emit(writer, 40, {"loss/g/total": .25, "vocalis/epoch": 2})
        record.status = TaskStatus.CANCELLED
        final = self.ops.loss_get(record.task_id)
        self.assertIs(self.ops._chart_readers["sovits_train"][1], reader)
        self.assertFalse(final["polling"])
        self.assertEqual(final["series"]["loss/g/total"], [.5, .25])

    def test_stability_keeps_existing_complete_epoch_evidence(self):
        record, _ = self.record("stability", version="v2ProPlus")
        self.evidence(record, ''.join(epoch_line(epoch, {"g": value}, epoch * 38)
                                    for epoch, value in ((1, 1.), (2, 2.), (3, 1.5))))
        result = self.ops.loss_get(record.task_id)
        ranked = rank_epoch_stability(result["records"], "g")
        self.assertEqual(ranked[0], {"epoch": 3, "loss": 1.5, "range": 1., "rank": 1})
        self.assertEqual(result["series"], {})

    def test_native_sovits_completion_is_not_a_loss_sample(self):
        record, model = self.record("native-s2")
        record.request.parameters.update(sovits_epochs=3)
        writer = self.writer(record)
        path = model / "checkpoints" / "train.log"
        path.write_text("INFO\tTrain Epoch: 1 [0%]\nINFO\t[0.75, 0, 0.0001]\n"
                        "INFO\t====> Epoch: 1\n", encoding="utf-8")
        self.emit(writer, 0, {"loss/g/total": 0.75})
        self.assertEqual(self.ops.loss_get(record.task_id)["progress_info"]["completed_epochs"], 1)
        with path.open("a", encoding="utf-8") as stream:
            stream.write("INFO\t====> Epoch: 2\nINFO\t====> Epoch: 3\n")
        record.stage = "verify_weights"
        result = self.ops.loss_get(record.task_id)
        self.assertTrue(result["polling"])
        self.assertEqual(result["progress_info"]["completed_epoch_ids"], [1, 2, 3])
        self.assertEqual(result["series_epochs"], {"loss/g/total": [1]})
        self.assertEqual(result["records"], [])
        listing = self.ops._task_summaries([record])
        self.assertFalse(listing["loss_tasks"]["v4"]["sovits_train"]["validated"])
        self.assertFalse(listing["weight_tasks"])

    def test_native_gpt_epoch_progress_and_no_samples(self):
        record, _ = self.record("native-s1", kind=TaskKind.GPT_TRAIN)
        record.request.parameters.update(gpt_epochs=2)
        path = record.task_dir / "worker.log"
        path.write_text("[stdout] Epoch 0: 100%|xx| 3/3 [total_loss_step=42]\n"
                        "[stdout] Epoch 1: 100%|xx| 3/4 [total_loss_step=12]\n", encoding="utf-8")
        result = self.ops.loss_get(record.task_id)
        self.assertEqual(result["progress_info"]["completed_epochs"], 1)
        self.assertEqual(result["series"], {})
        self.assertEqual(result["records"], [])
        record.status = TaskStatus.SUCCEEDED
        record.result_data.update(validated=True, completed_epochs=2)
        final = self.ops.loss_get(record.task_id)
        self.assertEqual(final["progress_info"]["completed_epochs"], 2)
        self.assertEqual(final["placeholder_code"], "no_history_loss")
        self.assertFalse(final["polling"])


if __name__ == "__main__":
    unittest.main()
