"""Reference ASR IPC orchestration: real PCM/JSON; fake precheck/task engine.

No ASR model, Torch, QProcess, playback or recognition is run by this module.
"""
import copy
import hashlib
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QFileInfo, QObject, QThread, Signal

from tests.test_reference_audio import pcm_wav
from voicepack_backend.gsv_task_contract import TaskKind, TaskStatus
from voicepack_backend.reference_audio import validate_reference_audio
from voicepack_backend.storage import file_hash, write_json
from voicepack_service.flow_ops import FlowOps
from voicepack_service.project_ops import ProjectOpsError
from voicepack_service.reference_asr_ops import ReferenceAsrOps


APP = QCoreApplication.instance() or QCoreApplication([])


class FakeManager(QObject):
    record_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.rows = {}
        self.calls = []
        self.cancels = []

    def records(self, *_):
        return list(self.rows.values())

    def submit(self, request, **kwargs):
        task_id = "fake_reference_" + str(len(self.calls) + 1)
        self.calls.append((request, kwargs, QThread.currentThread()))
        self.rows[task_id] = SimpleNamespace(task_id=task_id, request=request,
            status=TaskStatus.QUEUED, stage="", updated_at="", progress=0, message="", error="", result_data={})
        return task_id

    def get(self, task_id):
        return self.rows.get(task_id)

    def cancel(self, task_id):
        self.cancels.append(task_id)
        self.rows[task_id].status = TaskStatus.CANCELLED
        self.record_changed.emit(task_id)
        return True


class FakeTraining:
    def __init__(self, session, manager, events):
        self.session, self.manager, self.events = session, manager, events
        self.manager_reads = 0
        self.saved = {"asr": {"engine": "faster_whisper", "model_size": "large-v3",
            "compute_type": "float32", "device": "cpu", "gpu_index": 0}}

    def _require_session(self):
        return self.session

    def _speaker_row(self):
        return self.saved

    def _active_version(self):
        return "v5turbo"

    def _emit(self, op, value):
        self.events.append((op, value))

    @property
    def task_manager(self):
        self.manager_reads += 1
        return self.manager


class ReferenceAsrServiceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="reference ASR 中文 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "项目 空格"
        self.project.mkdir()
        config = {"category": "air", "language": "zh", "speakers": [{"id": "speaker1", "name": "One"}]}
        write_json(self.project / "project.json", config)
        self.training_file = self.project / "training_workspace.json"
        write_json(self.training_file, {"project_id": "project1", "unchanged": "training annotation"})
        self.original = self.training_file.read_bytes()
        self.source = pcm_wav(self.root / "外部 素材" / "reference.wav")
        self.session = {"path": self.project, "document": {"project_id": "project1"},
                        "speaker_id": "speaker1", "config": config}
        self.manager = FakeManager()
        self.events = []
        self.train = FakeTraining(self.session, self.manager, self.events)
        self.flow = FlowOps(self.train)
        self.ops = ReferenceAsrOps(self.flow)
        self.paths = patch("voicepack_backend.tool_paths.get_tool_paths", return_value=SimpleNamespace(
            app_root=self.root, ffmpeg=None, export_ffmpeg=None, gsv_root=self.root / "unused-models"))
        self.paths.start()
        self.addCleanup(self.paths.stop)
        self.ops_paths = patch("voicepack_service.reference_asr_ops.get_tool_paths", return_value=SimpleNamespace(
            app_root=self.root, ffmpeg=None, export_ffmpeg=None, gsv_root=self.root / "unused-models"))
        self.ops_paths.start()
        self.addCleanup(self.ops_paths.stop)
        self.parameters = patch.object(self.flow, "_local_asr_binding",
            side_effect=lambda parameters, cancelled: ({"gsv_root": str(self.root / "unused-models")}, parameters))
        self.parameters.start()
        self.addCleanup(self.parameters.stop)
        self.inspect = patch("voicepack_service.reference_asr_ops.inspect_asr_request",
            return_value={"ok": True, "warnings": []})
        self.inspector = self.inspect.start()
        self.addCleanup(self.inspect.stop)
        self.models = patch("voicepack_backend.asr_models.AsrModelStore.state",
                            return_value={"models": [], "selected_model_id": "native:faster_whisper"})
        self.models.start()
        self.addCleanup(self.models.stop)

    def tearDown(self):
        self.ops.cancel_all()
        self.wait(lambda: not self.ops.runner.running())
        self.assertEqual(self.training_file.read_bytes(), self.original)
        self.assertFalse(list(self.project.rglob("*.list")))

    def wait(self, condition, timeout=3):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not condition():
            APP.processEvents()
            time.sleep(.005)
        APP.processEvents()
        self.assertTrue(condition(), self.events)

    def payload(self, **overrides):
        context = {"intent_id": "editor1", "generation": 1, "card_id": "", "card_revision": 0,
            "project_id": "project1", "speaker_id": "speaker1", "audio_path": str(self.source.resolve()),
            "prompt_lang": "all_ja", "text_sha256": hashlib.sha256(b"Existing text").hexdigest()}
        result = {"project_id": "project1", "project_path": str(self.project), "speaker_id": "speaker1",
                  "source_audio": str(self.source), "prompt_lang": "all_ja", "reference_context": context}
        result.update(overrides)
        return result

    def last(self, phase):
        return next((value for op, value in reversed(self.events)
            if op == "flow.reference_asr.state" and value.get("phase") == phase), None)

    def start(self):
        previous_calls = len(self.manager.calls)
        self.ops.start(self.payload())
        self.wait(lambda: len(self.manager.calls) > previous_calls)
        return self.ops.task_id

    def test_options_and_precheck_do_not_open_task_catalog_or_save_training(self):
        saved = copy.deepcopy(self.train.saved)
        options = self.ops.options()
        # 参考卡的设备选择独立于数据集上次保存的 CPU 选项。
        self.assertEqual(options["settings"]["device"], "auto")
        self.ops.precheck(self.payload(settings={"device": "cpu", "compute_type": "int8"}))
        self.wait(lambda: self.last("available") is not None)
        self.assertEqual(self.train.manager_reads, 0)
        self.assertEqual(self.train.saved, saved)
        self.assertEqual(self.manager.calls, [])
        request = self.inspector.call_args.args[0]
        self.assertEqual(request["parameters"]["purpose"], "reference_text")
        self.assertEqual(request["parameters"]["language"], "ja")
        self.assertEqual(request["parameters"]["device"], "cpu")
        self.assertEqual(request["parameters"]["compute_type"], "int8")

    def test_precheck_unavailable_reason_does_not_submit_or_clear_text_context(self):
        self.inspector.return_value = {"ok": False, "errors": ["fixture missing model"]}
        payload = self.payload()
        self.ops.precheck(payload)
        self.wait(lambda: self.last("unavailable") is not None)
        self.assertIn("fixture missing model", self.last("unavailable")["params"]["detail"])
        self.assertEqual(self.last("unavailable")["reference_context"], payload["reference_context"])
        self.assertEqual(self.manager.calls, [])

    def test_public_precheck_accepts_real_qt_windows_paths_and_preserves_context(self):
        payload = self.payload()
        qt_path = QFileInfo(str(self.source)).absoluteFilePath()
        self.assertIn("/", qt_path, "fixture must use actual Qt forward-slash representation")
        payload["source_audio"] = qt_path
        payload["reference_context"]["audio_path"] = qt_path
        context = copy.deepcopy(payload["reference_context"])
        self.ops.precheck(payload)
        self.wait(lambda: self.last("available") is not None)
        self.assertEqual(self.last("available")["reference_context"], context)
        request = self.inspector.call_args.args[0]
        self.assertEqual(request["parameters"]["reference_context"], context)
        self.assertEqual(Path(request["inputs"]["ref_audio_path"]), self.source)
        self.assertEqual(self.train.manager_reads, 0)
        for bad_field in ("path", "owner", "language", "relative"):
            changed = copy.deepcopy(payload)
            if bad_field == "path":
                changed["reference_context"]["audio_path"] = qt_path + ".different"
            elif bad_field == "owner":
                changed["reference_context"]["speaker_id"] = "another owner"
            elif bad_field == "language":
                changed["prompt_lang"] = "en"
            else:
                changed["source_audio"] = "relative.wav"
                changed["reference_context"]["audio_path"] = "relative.wav"
            with self.subTest(bad_field=bad_field), self.assertRaises(ProjectOpsError):
                self.ops.precheck(changed)

    def test_explicit_start_freezes_real_pcm_once_and_submits_on_qt_thread(self):
        identifier = self.start()
        request, frozen, thread = self.manager.calls[0]
        self.assertEqual(request.kind, TaskKind.ASR)
        self.assertEqual(request.parameters["purpose"], "reference_text")
        self.assertEqual(request.parameters["language"], "ja")
        self.assertEqual(request.inputs["source_audio_sha256"], file_hash(self.source))
        self.assertEqual(frozen["reference_audio"], self.source.read_bytes())
        self.assertEqual(frozen["inventory"]["items"][0]["sha256"], file_hash(self.source))
        self.assertIs(thread, APP.thread())
        self.assertEqual(identifier, self.last("queued")["task_id"])
        self.assertNotIn("annotation_revision", request.parameters)
        self.assertNotIn("input_revision", request.parameters)
        with self.assertRaises(ProjectOpsError):
            self.ops.start(self.payload())
        self.assertEqual(len(self.manager.calls), 1)

    def test_cancel_preparing_invalidates_before_late_queued_completion(self):
        entered, release = threading.Event(), threading.Event()
        def validate(*args, **kwargs):
            entered.set()
            release.wait(2)
            return validate_reference_audio(*args, **kwargs)
        with patch("voicepack_service.reference_asr_ops.validate_reference_audio", side_effect=validate):
            self.ops.start(self.payload())
            self.assertTrue(entered.wait(1))
            self.assertTrue(self.ops.cancel(self.payload())["cancelled"])
            release.set()
            self.wait(lambda: not self.ops.runner.running())
        self.assertEqual(self.manager.calls, [])
        self.assertIsNone(self.last("queued"))

    def test_retry_prepare_cancel_accepts_ui_retained_previous_task_id(self):
        previous = self.start()
        self.manager.rows[previous].status = TaskStatus.FAILED
        self.manager.rows[previous].error = "fake recognition failure"
        self.manager.record_changed.emit(previous)
        self.assertEqual(self.ops.task_id, "")
        source_sha = file_hash(self.source)
        entered, release = threading.Event(), threading.Event()
        def validate(*args, **kwargs):
            entered.set()
            release.wait(2)
            return validate_reference_audio(*args, **kwargs)
        with patch("voicepack_service.reference_asr_ops.validate_reference_audio", side_effect=validate):
            self.ops.start(self.payload())
            self.assertTrue(entered.wait(1))
            self.assertTrue(self.ops.cancel(self.payload(task_id=previous))["cancelled"])
            release.set()
            self.wait(lambda: not self.ops.runner.running())
        self.assertEqual(len(self.manager.calls), 1, "cancelled retry must not submit a second fake task")
        self.assertIsNone(self.ops.pending)
        self.assertEqual(file_hash(self.source), source_sha)

    def candidate(self):
        identifier = self.start()
        record = self.manager.rows[identifier]
        record.status = TaskStatus.SUCCEEDED
        record.result_data = {"text": "A test candidate, not real ASR."}
        self.manager.record_changed.emit(identifier)
        self.wait(lambda: self.last("candidate") is not None)
        return identifier

    def test_existing_text_is_candidate_until_explicit_accept_with_same_edit_context(self):
        identifier = self.candidate()
        self.assertIsNone(self.last("accepted"))
        changed = self.payload(task_id=identifier)
        changed["reference_context"]["generation"] += 1
        with self.assertRaises(ProjectOpsError):
            self.ops.accept(changed)
        self.ops.accept(self.payload(task_id=identifier))
        self.wait(lambda: self.last("accepted") is not None)
        self.assertEqual(self.last("accepted")["text"], "A test candidate, not real ASR.")
        self.assertEqual(len(self.manager.calls), 1)

    def test_same_path_replacement_does_not_accept_old_candidate(self):
        identifier = self.candidate()
        self.source.write_bytes(b"external replacement")
        self.ops.accept(self.payload(task_id=identifier))
        self.wait(lambda: self.last("failed") is not None)
        self.assertIsNone(self.last("accepted"))
        self.assertIn("SHA-256", self.last("failed")["detail"])

    def test_candidate_cancel_accepts_ui_retained_completed_task_id(self):
        identifier = self.candidate()
        source_sha = file_hash(self.source)
        self.ops.cancel(self.payload(task_id=identifier))
        self.assertIsNone(self.ops.candidate)
        self.assertIsNone(self.ops.current)
        with self.assertRaises(ProjectOpsError):
            self.ops.accept(self.payload(task_id=identifier))
        self.assertIsNone(self.last("accepted"))
        self.assertEqual(file_hash(self.source), source_sha)

    def test_accept_cancel_accepts_ui_retained_task_id_and_blocks_late_text(self):
        identifier = self.candidate()
        source_sha = file_hash(self.source)
        entered, release = threading.Event(), threading.Event()
        verify_source = self.ops._verify_source
        def verify(scope, expected):
            entered.set()
            release.wait(2)
            return verify_source(scope, expected)
        with patch.object(self.ops, "_verify_source", side_effect=verify):
            self.ops.accept(self.payload(task_id=identifier))
            self.assertTrue(entered.wait(1))
            self.assertTrue(self.ops.cancel(self.payload(task_id=identifier))["cancelled"])
            release.set()
            self.wait(lambda: not self.ops.runner.running())
        self.assertIsNone(self.last("accepted"))
        self.assertIsNone(self.ops.candidate)
        self.assertEqual(len(self.manager.calls), 1)
        self.assertEqual(file_hash(self.source), source_sha)

    def test_navigation_can_cancel_exact_old_task_but_other_context_cannot(self):
        identifier = self.start()
        payload = self.payload()
        other = copy.deepcopy(payload)
        other["reference_context"]["intent_id"] = "other editor"
        self.assertFalse(self.ops.cancel(other)["cancelled"])
        self.session = dict(self.session, speaker_id="different")
        self.train.session = self.session
        self.assertTrue(self.ops.cancel(payload)["cancelled"])
        self.assertEqual(self.manager.cancels, [identifier])
        self.assertIsNone(self.last("accepted"))

    def test_dataset_latest_and_cancel_skip_reference_task_and_keep_legacy_purpose(self):
        reference = SimpleNamespace(task_id="reference", request=SimpleNamespace(
            parameters={"purpose": "reference_text"}), status=TaskStatus.RUNNING)
        legacy = SimpleNamespace(task_id="dataset", request=SimpleNamespace(parameters={}),
            status=TaskStatus.RUNNING)
        with patch.object(self.flow, "_records", return_value=[reference, legacy]):
            self.assertIs(self.flow._latest_asr(), legacy)
            self.manager.rows["dataset"] = legacy
            self.assertTrue(self.flow.asr_cancel()["cancelled"])
        self.assertEqual(self.manager.cancels, ["dataset"])

    def test_direct_start_uses_existing_prepare_without_repeating_ui_precheck(self):
        self.inspector.side_effect = AssertionError("direct start must not repeat UI precheck")
        identifier = self.start()
        self.inspector.assert_not_called()
        request, frozen, _thread = self.manager.calls[0]
        self.assertEqual(identifier, self.ops.task_id)
        self.assertEqual(request.parameters["purpose"], "reference_text")
        self.assertEqual(request.inputs["source_audio_sha256"], file_hash(self.source))
        self.assertEqual(frozen["reference_audio"], self.source.read_bytes())

    def test_succeeded_record_without_valid_text_is_not_a_candidate(self):
        for text in (None, "", "  \n", 17):
            with self.subTest(text=text):
                identifier = self.start()
                record = self.manager.rows[identifier]
                record.status = TaskStatus.SUCCEEDED
                record.result_data = {"text": text}
                self.manager.record_changed.emit(identifier)
                self.assertEqual(self.ops.task_id, "")
                self.assertIsNone(self.ops.pending)
                self.assertIsNone(self.ops.candidate)
                self.assertIn("没有有效文本", self.last("failed")["detail"])
                self.assertIsNone(self.last("candidate"))


if __name__ == "__main__":
    unittest.main()
