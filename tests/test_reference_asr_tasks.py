"""Reference purpose routing on the real manager, without executing models."""
import copy
import json
import os
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from voicepack_backend.asr import freeze_items, read_frozen_items, reference_asr_dir
from voicepack_backend.tool_paths import get_tool_paths
from voicepack_ui.annotation_coordinator import AnnotationCoordinator
from voicepack_ui.gsv_task_contract import TaskKind, TaskRequest, TaskStatus
from voicepack_ui.gsv_task_manager import TaskManager, TaskManagerError
from voicepack_ui.project_store import ProjectDraft, ProjectStore
from voicepack_ui.training_drafts import TrainingDraftStore


class ReferenceAsrTaskTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="参考任务 中文 ")
        self.root = Path(self.temp.name)
        store = ProjectStore(self.root / "recent.json")
        self.project = store.create_project(ProjectDraft("air", "项目", self.root, "en", ["甲"]), layout_version=1)
        self.config = store.load_project(self.project)
        drafts = TrainingDraftStore(self.project, self.config)
        self.document = drafts.load()
        drafts.save(self.document)
        self.speaker = self.config["speakers"][0]["id"]
        self.audio = self.root / "原始 参考.wav"
        with wave.open(str(self.audio), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(b"\x01\x00" * 64000)
        self.inventory = freeze_items([self.audio])
        self.request = TaskRequest(TaskKind.ASR, self.document["project_id"], self.project,
            self.speaker, "v5turbo", {"audio_dir": str(self.audio.parent), "ref_audio_path": str(self.audio)},
            {"purpose": "reference_text", "engine": "faster_whisper", "language": "zh",
             "reference_context": {"intent_id": "editor"}})
        self.manager = TaskManager(catalog_dir=self.root / "catalog")
        self.coordinator = AnnotationCoordinator(self.manager)

    def tearDown(self):
        self.manager._pump_timer.stop()
        for record in list(self.manager.records()):
            if record.status in {TaskStatus.QUEUED, TaskStatus.PREFLIGHTING}:
                self.manager.cancel(record.task_id)
        self.coordinator._startup.stop()
        self.manager.deleteLater()
        self.coordinator.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def submit(self, request=None, inventory=None, content=None):
        identifier = self.manager.submit(request or self.request, inventory=inventory or self.inventory,
                                         reference_audio=content if content is not None else self.audio.read_bytes())
        self.manager._pump_timer.stop()
        return self.manager.get(identifier)

    def test_reference_freezes_private_audio_without_training_fields(self):
        record = self.submit()
        inputs = record.request.inputs
        private = Path(inputs["ref_audio_path"])
        self.assertTrue(private.is_relative_to(record.task_dir))
        self.assertEqual(private.read_bytes(), self.audio.read_bytes())
        self.assertEqual(inputs["source_audio_path"], str(self.audio.resolve()))
        self.assertNotIn("annotation_revision", record.request.parameters)
        self.assertNotIn("input_revision", record.request.parameters)
        frozen = json.loads(Path(inputs["items_path"]).read_text(encoding="utf-8"))["items"]
        self.assertEqual(frozen[0]["path"], str(private))
        self.audio.rename(self.root / "移动后的源.wav")
        self.assertTrue(private.is_file())
        self.assertFalse((self.project / "speakers" / self.speaker / "dataset/annotations").exists())

    def test_reference_input_mismatch_or_multiple_files_rejected(self):
        with self.assertRaisesRegex(TaskManagerError, "指纹"):
            self.submit(content=b"broken")
        multiple = copy.deepcopy(self.inventory)
        multiple["items"] *= 2
        with self.assertRaisesRegex(TaskManagerError, "一条"):
            self.submit(inventory=multiple)

    def test_private_snapshot_reaches_decode_and_recognition_boundary_then_rejects_replacement(self):
        tools = get_tool_paths()
        decoder, runtime = tools.export_ffmpeg, tools.runtime_python
        if not decoder.is_file() or not runtime.is_file():
            self.skipTest("Installed FFmpeg and GSV runtime are required for the real decode boundary")
        record = self.submit()
        inputs = record.request.inputs
        private = Path(inputs["ref_audio_path"])
        item = read_frozen_items(inputs["items_path"], inputs["items_sha256"])[0]
        self.assertNotIn("input_error", item)
        self.assertEqual(item["ino"], private.stat().st_ino)
        self.assertEqual(item["ctime_ns"], private.stat().st_ctime_ns)
        (record.task_dir / "scratch").mkdir(exist_ok=True)
        # numpy belongs to the worker runtime, not the Qt service environment.
        worker_code = r'''
import json, os, sys
from pathlib import Path
from types import SimpleNamespace
data = json.loads(sys.stdin.read())
sys.path.insert(0, data["source_root"])
from voicepack_backend.asr import read_frozen_items, decode_audio, recognize
inputs = data["inputs"]
item = read_frozen_items(inputs["items_path"], inputs["items_sha256"])[0]
worker = SimpleNamespace(task_dir=Path(data["task_dir"]), child_processes=[], check_cancel=lambda: None)
resolved = {"ffmpeg": data["decoder"], "engine": "faster_whisper", "language": "zh"}
audio = decode_audio(worker, item, resolved, dict(os.environ))
calls = []
def transcribe(samples, **parameters):
    calls.append([len(samples), parameters["language"]])
    return [SimpleNamespace(text="SDK boundary fixture")], SimpleNamespace(language="zh")
text, language = recognize(SimpleNamespace(transcribe=transcribe), audio, item, resolved, worker)
private = Path(item["path"])
replacement = private.with_suffix(".replacement.wav")
replacement.write_bytes(private.read_bytes())
os.utime(replacement, ns=(item["mtime_ns"], item["mtime_ns"]))
os.replace(replacement, private)
changed = read_frozen_items(inputs["items_path"], inputs["items_sha256"])[0]
error = ""
try:
    decode_audio(worker, changed, resolved, dict(os.environ))
except ValueError as exc:
    error = str(exc)
print(json.dumps({"frames": len(audio), "peak": float(abs(audio).max()), "text": text,
    "language": language, "calls": calls, "error": error}, ensure_ascii=True))
'''
        result = subprocess.run([str(runtime), "-B", "-c", worker_code], input=json.dumps({
            "source_root": str(Path(__file__).resolve().parents[1]), "inputs": inputs,
            "task_dir": str(record.task_dir), "decoder": str(decoder)}),
            capture_output=True, text=True, timeout=30, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["frames"], 64000)
        self.assertGreater(report["peak"], 0)
        self.assertEqual((report["text"], report["language"]), ("SDK boundary fixture", "zh"))
        self.assertEqual(report["calls"], [[64000, "zh"]])
        self.assertIn("提交快照不一致", report["error"])

    def test_unknown_purpose_cannot_be_submitted(self):
        request = TaskRequest.from_dict(self.request.to_dict())
        request.parameters["purpose"] = "unknown"
        with self.assertRaisesRegex(TaskManagerError, "用途"):
            self.submit(request=request)

    def test_success_and_startup_never_register_training_annotations(self):
        record = self.submit()
        before = (self.project / "training_workspace.json").read_bytes()
        record.status = TaskStatus.SUCCEEDED
        record.result_data = {"validated": True, "purpose": "reference_text"}
        with patch("voicepack_ui.annotation_coordinator.AnnotationStore") as store:
            self.coordinator._task_changed(record.task_id)
            self.coordinator._recover()
            store.assert_not_called()
        with self.assertRaisesRegex(ValueError, "参考文本"):
            self.coordinator.apply_candidate(record.task_id)
        self.assertEqual((self.project / "training_workspace.json").read_bytes(), before)

    def test_cancel_reconcile_is_task_private(self):
        record = self.submit()
        directory = reference_asr_dir(record.request.to_dict(record.task_id))
        directory.mkdir()
        metadata = {"task_id": record.task_id, "project_id": record.request.project_id,
                    "speaker_id": self.speaker, "purpose": "reference_text", "stats": {"total": 1}}
        (directory / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
        record.status = TaskStatus.CANCELLED
        self.manager._reconcile_asr_record(record)
        self.assertEqual(json.loads((directory / "metadata.json").read_text(encoding="utf-8"))["outcome"], "cancelled")
        self.assertFalse((self.project / "speakers" / self.speaker / "dataset/annotations").exists())

    def test_retry_uses_frozen_audio_and_keeps_reference_purpose(self):
        record = self.submit()
        record.status = TaskStatus.FAILED
        self.audio.unlink()
        with patch("voicepack_backend.annotations.AnnotationStore") as store:
            identifier = self.manager.retry_failed(record.task_id)
            self.manager._pump_timer.stop()
            store.assert_not_called()
        retry = self.manager.get(identifier)
        self.assertEqual(retry.request.parameters["purpose"], "reference_text")
        self.assertNotIn("parent_revision", retry.request.parameters)
        self.assertNotEqual(retry.task_dir, record.task_dir)
        self.assertEqual(Path(retry.request.inputs["ref_audio_path"]).read_bytes(),
                         Path(record.request.inputs["ref_audio_path"]).read_bytes())
