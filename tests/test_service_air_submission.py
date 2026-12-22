"""Single-slot submission boundaries and real tiny-WAV adoption; no inference.

Model request construction/submission and pool scheduling are recorded at their
boundary. Inventory/ownership/SHA/WAV verification and Air JSON writes use real
isolated files. They do not constitute GSV or DSP execution.
"""
import copy
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QObject, Signal

from voicepack_backend import air_voicepack as air
from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.gsv_task_contract import TaskKind, TaskRequest, TaskStatus
from voicepack_backend.project_paths import generated_root
from voicepack_backend.project_store import ProjectStore
from voicepack_backend.storage import file_hash, write_json
from voicepack_service.flow_ops import FlowOps
from voicepack_service.land_adoption import LandAdoption, _Adopt, _Signals, adopt_air_generated_result
from voicepack_service.project_ops import ProjectOps, ProjectOpsError


class BoundaryFlow(FlowOps):
    def __init__(self, session, request, draft):
        self.submitted, self.events, self.built = [], [], []
        self.train = SimpleNamespace(_require_session=lambda: session,
                                     task_manager=SimpleNamespace(submit=self._submit),
                                     _emit=lambda *args: self.events.append(args))
        self.request, self.draft = request, draft

    def _submit(self, request):
        self.submitted.append(request)
        return "recorded_task"

    def _synthesis_store(self):
        return SimpleNamespace(load=lambda _: (copy.deepcopy(self.draft), 1)), "v4", "en", False

    def _infer_request(self, payload, *, slot_reference_error=None):
        self.built.append(payload)
        return self.request


class Manager(QObject):
    record_changed = Signal(str)
    task_event = Signal(object)

    def __init__(self, record):
        super().__init__()
        self.record = record

    def get(self, task_id):
        return self.record


class RecordingPool:
    def __init__(self):
        self.jobs = []

    def start(self, job):
        self.jobs.append(job)


class AirSubmissionContractTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="air submission 中文 空格 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "legacy project"
        self.project.mkdir()
        self.config = {"schema_version": 1, "layout_version": 1, "project_id": "air_submit_fixture",
                       "category": "air", "name": "虚构", "workflow": "gsv", "language": "zh",
                       "speakers": [{"id": "speaker_fixture", "name": "虚构"}]}
        write_json(self.project / "project.json", self.config)
        self.session = {"path": self.project, "config": self.config,
                        "document": {"project_id": self.config["project_id"]},
                        "speaker_id": "speaker_fixture"}
        self.base = TaskRequest(TaskKind.INFERENCE, self.config["project_id"], self.project,
                                "speaker_fixture", "v4", {}, {"sample_steps": 32})

    def flow(self):
        return BoundaryFlow(self.session, self.base,
                            {"ref_audio_path": "recorded_reference.wav", "prompt_text": "中文参考文本",
                             "prompt_lang": "all_zh", "text_lang": "all_en"})

    def fixture(self, project=None, config=None):
        project, config = project or self.project, config or self.config
        speaker = config["speakers"][0]["id"]
        store = air.ensure_air_language(project, "jp", expected_project_id=config["project_id"])
        key = store["languages"]["jp"]["order"][0]
        frozen = air.freeze_air_items(store, [key], "jp", overwrite=True)[0]
        request = TaskRequest(TaskKind.INFERENCE, config["project_id"], project, speaker, "v4", {},
                              {"items": [frozen], "text_lang": "all_ja",
                               "air_context": {"items": [copy.deepcopy(frozen)], "language": "jp"}})
        request = request.to_dict("test_task")
        from voicepack_backend import compact_audio_storage as compact
        if compact.enabled(project):
            path = generated_root(request) / compact.generated_filename(request, frozen["index"])
        else:
            path = generated_root(request) / "test_task" / "0001.wav"
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as handle:
            handle.setparams((1, 2, 32000, 0, "NONE", "not compressed"))
            handle.writeframes((1200).to_bytes(2, "little", signed=True) * 6400)
        inventory = {field: request[field] for field in ("task_id", "project_id", "speaker_id", "gsv_version")}
        inventory.update(air_context=copy.deepcopy(request["parameters"]["air_context"]),
                         items=[{"item_id": key, "index": frozen["index"], "text": frozen["text"],
                                 "status": "succeeded", "audio_path": str(path), "sha256": file_hash(path)}])
        return key, request, inventory, path

    def test_air_three_target_codes_reference_and_quality_are_unchanged(self):
        for language, code in (("zh", "all_zh"), ("jp", "all_ja"), ("en", "en")):
            flow = self.flow()
            frozen = [{"item_id": "test_slot", "index": 1, "text": "frozen text", "language": language}]
            settings = {"loudness_enabled": True, "target_lufs": -10, "max_true_peak_dbtp": -1}
            self.assertEqual(flow.air_submit(frozen, language, postprocess_settings=settings), "recorded_task")
            request = flow.submitted[0]
            self.assertEqual(flow.built[0]["text_lang"], code)
            self.assertEqual(flow.built[0]["prompt_lang"], "all_zh")
            self.assertEqual(flow.built[0]["prompt_text"], "中文参考文本")
            self.assertEqual(request.parameters["sample_steps"], 32)
            self.assertNotIn("cfg_rate", request.parameters)
            self.assertEqual(request.parameters["items"], frozen)
            self.assertEqual(air._frozen_items(request.to_dict("task")), frozen)
            self.assertNotIn("land_context", request.parameters)
            self.assertEqual(request.postprocess_settings, settings)
            self.assertNotIn("postprocess_settings", request.parameters)
            frozen[0]["text"], settings["target_lufs"] = "changed", -22
            self.assertEqual(request.parameters["items"][0]["text"], "frozen text")
            self.assertEqual(request.postprocess_settings["target_lufs"], -10)

    def test_land_default_context_and_errors_remain_bounded(self):
        self.config["category"] = "land"
        flow = self.flow()
        flow.land_submit([{"item_id": "land_slot", "text": "English"}])
        self.assertEqual(flow.built[0]["text_lang"], "en")
        self.assertIn("land_context", flow.submitted[0].parameters)
        self.assertNotIn("air_context", flow.submitted[0].parameters)
        self.config.update(category="air", workflow="tools")
        for items, language, field in (([{"text": "x"}], "en", "workflow"),
                                       ([{"text": "x"}] * 2, "en", "items"),
                                       ([{"text": "x"}], "ru", "language")):
            with self.assertRaises(ProjectOpsError) as error:
                flow.air_submit(items, language)
            self.assertEqual(error.exception.params["field"], field)
        self.assertEqual(len(flow.submitted), 1)

    def test_real_inventory_sha_wav_adoption_and_duplicate_history(self):
        key, request, inventory, path = self.fixture()
        before = path.read_bytes()
        adopted = adopt_air_generated_result(self.project, request, inventory)
        self.assertEqual(adopted["apply_summary"]["adopted"], [key])
        audio = adopted["languages"]["jp"]["items"][key]["current_audio"]
        self.assertEqual(audio["sha256"], file_hash(path))
        self.assertEqual(audio["language"], "jp")
        self.assertEqual(path.read_bytes(), before)
        again = adopt_air_generated_result(self.project, request, inventory)
        self.assertEqual(again["apply_summary"]["adopted"], [])
        self.assertEqual(len(again["languages"]["jp"]["items"][key]["history"]), 1)

    def test_compact_inventory_uses_existing_owned_path_contract(self):
        settings = AppSettingsStore(self.root / "settings", legacy_directory=self.root / "legacy")
        projects = ProjectOps(ProjectStore(self.root / "recent.json", settings_store=settings))
        response = projects.create({"workflow": "gsv", "category": "air", "name": "compact fixture",
                                    "parent_dir": str(self.root / "projects"), "language": "jp",
                                    "speakers": ["虚构说话人"]})
        project = Path(response["path"])
        key, request, inventory, path = self.fixture(project, response["config"])
        from voicepack_backend.gsv_task_manager import TaskManager, TaskRecord
        manager = SimpleNamespace(_result_seen=True, _speaker_dir=TaskManager._speaker_dir)
        record = TaskRecord(task_id=request["task_id"], request=TaskRequest.from_dict(request),
                            task_dir=self.root / "unused", outputs=[str(path)],
                            result_data=dict(inventory, checkpoint_protocol=1, pair_id="test_pair",
                                             validated=True, verified_synthesis=True, outcome="succeeded",
                                             stats={"total": 1, "processed": 1, "succeeded": 1, "failed": 0}))
        self.assertEqual(TaskManager._result_error(manager, record), "")
        del record.result_data["checkpoint_protocol"]
        self.assertIn("不属于", TaskManager._result_error(manager, record))
        record.result_data["checkpoint_protocol"] = 1
        other = path.with_name("different_speaker__other_task__item_0001.wav")
        other.write_bytes(path.read_bytes())
        record.outputs.append(str(other))
        self.assertIn("不属于", TaskManager._result_error(manager, record))
        adopted = adopt_air_generated_result(project, request, inventory)
        self.assertEqual(adopted["apply_summary"]["adopted"], [key])

    def test_corrupt_output_is_failed_and_text_conflict_does_not_overwrite(self):
        key, request, inventory, path = self.fixture()
        changed = air.update_air_text(self.project, key, "ユーザーの編集", "jp")
        adopted = adopt_air_generated_result(self.project, request, inventory)
        self.assertEqual(adopted["apply_summary"]["conflicts"], [key])
        self.assertIsNone(adopted["languages"]["jp"]["items"][key]["current_audio"])
        self.assertEqual(changed["languages"]["jp"]["items"][key]["text"], "ユーザーの編集")
        path.write_bytes(b"not a WAV")
        failed = adopt_air_generated_result(self.project, request, inventory)
        self.assertEqual(failed["apply_summary"]["failed"], [key])
        self.assertIsNone(failed["languages"]["jp"]["items"][key]["current_audio"])
        wrong = copy.deepcopy(inventory)
        wrong["speaker_id"] = "another_speaker"
        with self.assertRaises(ValueError):
            adopt_air_generated_result(self.project, request, wrong)

    def test_aborted_checkpoint_never_enqueues_track_adoption(self):
        _, frozen, inventory, _ = self.fixture()
        for context_key in ("air_context", "land_context"):
            request = TaskRequest.from_dict(copy.deepcopy(frozen))
            request.parameters[context_key] = request.parameters.pop("air_context")
            record = SimpleNamespace(request=request, result_data=inventory)
            manager = Manager(record)
            watcher = LandAdoption(manager, context_key=context_key)
            watcher.pool = RecordingPool()
            for status in (TaskStatus.PAUSED, TaskStatus.CANCELLED, TaskStatus.INTERRUPTED, TaskStatus.FAILED):
                with self.subTest(context=context_key, status=status):
                    record.status = status
                    inventory["items"][0]["status"] = "pending" if status == TaskStatus.PAUSED else "succeeded"
                    manager.record_changed.emit(frozen["task_id"])
                    self.assertEqual(watcher.pool.jobs, [])

    def test_manual_reference_import_preserved_after_late_or_misdirected_result(self):
        key, frozen, inventory, path = self.fixture()
        reference = self.root / "reference.wav"
        reference.write_bytes(path.read_bytes())
        frozen["inputs"]["ref_audio_path"] = str(reference)
        row = frozen["parameters"]["items"][0]
        imported = air.register_air_external_source(
            self.project, key, reference, frozen["speaker_id"], language="jp",
            expected_text_revision=row["text_revision"], expected_audio_id="")
        previous = imported["languages"]["jp"]["items"][key]["current_audio"]
        self.assertEqual(previous["source_kind"], "external")
        self.assertEqual(previous["sha256"], inventory["items"][0]["sha256"])
        # Same bytes are allowed. The old result cannot replace the later import.
        late = adopt_air_generated_result(self.project, frozen, inventory)
        self.assertEqual(late["apply_summary"]["conflicts"], [key])
        inventory["items"][0]["audio_path"] = str(reference)
        rejected = adopt_air_generated_result(self.project, frozen, inventory)
        self.assertEqual(rejected["apply_summary"]["failed"], [key])
        current = air.load_air_store(self.project)["languages"]["jp"]["items"][key]["current_audio"]
        self.assertEqual(current, previous)

    def test_candidate_batch_excludes_aborted_outputs_before_dsp(self):
        from voicepack_service.production_batch import ProductionBatchOps, _Batch
        _, frozen, inventory, _ = self.fixture()
        request = TaskRequest.from_dict(frozen)
        error = "常驻 CUDA 运行时实际 UUID 与所选显卡不一致"
        records = {"first": SimpleNamespace(task_id="first", status=TaskStatus.PAUSED,
                                            result_data=inventory, error=error),
                   "second": SimpleNamespace(task_id="second", status=TaskStatus.CANCELLED,
                                             result_data=inventory, error="取消")}
        manager = Manager(None)
        manager.get = records.get
        ops = ProductionBatchOps(manager, lambda *args: None)
        batch = _Batch("batch", None, "air", request, [1, 2], self.root, (),
                       tasks={"first": 1, "second": 2}, enqueued=True)
        with patch.object(ops, "_cleanup") as cleanup, patch.object(ops, "_work") as work:
            ops._advance(batch)
            work.assert_not_called()
            cleanup.assert_called_once_with(batch)
        self.assertEqual(batch.status, "failed")
        self.assertEqual(batch.detail, error)
        self.assertEqual(batch.failures, {1: error, 2: "取消"})

    def test_history_does_not_play_pending_or_unverified_output_paths(self):
        from voicepack_backend.gsv_task_manager import TaskRecord
        _, frozen, inventory, path = self.fixture()
        reference = self.root / "reference.wav"
        reference.write_bytes(path.read_bytes())
        error = "常驻 CUDA 运行时实际 UUID 与所选显卡不一致"
        record = TaskRecord(frozen["task_id"], TaskRequest.from_dict(frozen), self.root,
                            status=TaskStatus.PAUSED, stage="device", error=error,
                            outputs=[str(reference), str(path)], result_data=dict(inventory, checkpoint_protocol=1))
        flow = self.flow()
        flow._records = lambda kind: [record]
        with patch.object(flow, "_audio_metadata", return_value=(200, True)) as metadata:
            item = flow.infer_history()["items"][0]
            self.assertEqual(item["outputs"], [])
            self.assertEqual((item["error"], item["stage"]), (error, "device"))
            metadata.assert_not_called()
            record.status, record.error = TaskStatus.SUCCEEDED, ""
            record.result_data["items"][0]["validated"] = True
            outputs = flow.infer_history()["items"][0]["outputs"]
            self.assertEqual(outputs, [{"path": str(path), "duration_ms": 200}])
            metadata.assert_called_once_with(path)

    def test_first_retry_after_reopen_connects_only_frozen_production_slot(self):
        from voicepack_backend.gsv_task_manager import TaskRecord
        from voicepack_service import service_main
        from voicepack_service.ipc_framing import build_req
        from voicepack_service.training_ops import TrainingOps
        for scope in ("air", "land", "audition"):
            with self.subTest(scope=scope), patch.object(service_main, "_air_audio_ops") as air_ops, \
                    patch.object(service_main, "_land_ops") as land_ops:
                request = copy.deepcopy(self.base)
                if scope != "audition":
                    request.parameters[scope + "_context"] = {"items": [{"item_id": "slot"}]}
                records = {key: TaskRecord(key, request, self.root) for key in ("old", "retry")}
                records["old"].status = TaskStatus.PAUSED
                manager = Manager(None)
                manager.get = records.get
                manager.retry = lambda old: "retry"
                training = TrainingOps(project_ops=SimpleNamespace(), task_manager=manager)
                training.session = self.session
                replies = []
                service_main._dispatch_train(SimpleNamespace(send=replies.append),
                                             SimpleNamespace(training_ops=training),
                                             build_req(1, "task.retry", {"task_id": "old"}))
                self.assertTrue(replies[-1]["ok"], replies[-1])
                self.assertEqual(replies[-1]["payload"]["task_id"], "retry")
                self.assertEqual(air_ops.return_value._adoption_instance.call_count, int(scope == "air"))
                self.assertEqual(land_ops.return_value._adoption_instance.call_count, int(scope == "land"))

    def test_shared_adopter_terminal_duplicate_and_default_land_callable(self):
        key, frozen_request, inventory, _path = self.fixture()
        request = TaskRequest.from_dict(frozen_request)
        record = SimpleNamespace(request=request, result_data=inventory, status=TaskStatus.RUNNING)
        manager = Manager(record)
        watcher = LandAdoption(manager, context_key="air_context", adopter=adopt_air_generated_result)
        pool = RecordingPool()
        watcher.pool = pool
        watcher._record_changed("test_task")
        self.assertEqual(pool.jobs, [])
        record.status = TaskStatus.SUCCEEDED
        watcher._record_changed("test_task")
        watcher._record_changed("test_task")
        self.assertEqual(len(pool.jobs), 1)
        result = []
        watcher.adopted.connect(lambda task, store, error: result.append((task, store, error)))
        pool.jobs[0].run()  # Execute the same runnable synchronously, not a second worker system.
        self.assertEqual(result[0][0], "test_task")
        self.assertEqual(result[0][1]["apply_summary"]["adopted"], [key])
        self.assertEqual(result[0][2], "")
        record.result_data, record.status = None, TaskStatus.CANCELLED
        watcher._record_changed("test_task")
        self.assertEqual(len(pool.jobs), 1)
        default = LandAdoption(manager)
        self.assertEqual(default.context_key, "land_context")
        signals, captured = _Signals(), []
        signals.done.connect(lambda *values: captured.append(values))
        with patch("voicepack_backend.land_voicepack.adopt_generated_result", return_value={"land": "preserved"}) as adopter:
            _Adopt("land_task", self.project, {}, {}, signals).run()
        self.assertEqual(adopter.call_count, 1)
        self.assertEqual(captured[0][1], {"land": "preserved"})


if __name__ == "__main__":
    unittest.main()
