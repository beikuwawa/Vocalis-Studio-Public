"""Inference lifecycle checks use lightweight processes, never product models."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from voicepack_ui.gsv_task_contract import TaskKind, TaskRequest, TaskStatus, ACTIVE_STATUSES
from voicepack_ui.gsv_task_manager import TaskManager
from voicepack_ui.project_store import ProjectDraft, ProjectStore
from voicepack_backend.tool_paths import get_tool_paths


FIXTURE = r'''
import json,sys,time,wave,pathlib
request_path=pathlib.Path(sys.argv[sys.argv.index('--request')+1])
r=json.loads(request_path.read_text(encoding='utf-8'))
assert json.loads(sys.stdin.readline())['command']=='start'
root=pathlib.Path(r['project_path'])/'speakers'/r['speaker_id']
directory=root/'audio/generated'/r['task_id'];directory.mkdir(parents=True)
path=directory/'test.wav'
with wave.open(str(path),'wb') as w:
 w.setnchannels(1);w.setsampwidth(2);w.setframerate(24000);w.writeframes(b'\x01\x10'*24000)
def event(kind,**data):
 print(json.dumps(dict(protocol_version=1,task_id=r['task_id'],kind=kind,data=data)),flush=True)
pair=root/'models/pairs.json'
pair.write_text(json.dumps(dict(schema_version=1,records=[dict(task_id='other-task'),dict(task_id=r['task_id'],status='usable')])),encoding='utf-8')
event('result',validated=True,verified_synthesis=r['parameters'].get('valid',True),
 task_id=r['task_id'],speaker_id=r['speaker_id'],project_id=r['project_id'],pair_id='fixture-pair',outputs=[str(path)],audio_path=str(path))
if r['parameters'].get('hold'):
 while True:time.sleep(.05)
'''


@unittest.skipUnless(os.name == "nt", "Windows Job lifecycle")
class InferenceLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="inference 中文 path ")
        self.root = Path(self.temp.name)
        self.project = ProjectStore(self.root / "recent.json").create_project(
            ProjectDraft(category="air", name="test", parent_dir=self.root, language="zh", speakers=["one"]), layout_version=1)
        self.config = ProjectStore(self.root / "recent.json").load_project(self.project)
        self.sid = self.config["speakers"][0]["id"]
        self.reference = self.root / "reference.wav"
        self.reference.write_bytes(b"immutable reference")
        worker = self.root / "worker.py"
        worker.write_text(FIXTURE, encoding="utf-8")
        self.manager = TaskManager(catalog_dir=self.root / "catalog", worker_path=worker,
                                   runtime_python=Path(sys.executable), cancel_grace_ms=100)

    def tearDown(self):
        self.manager.shutdown()
        self.wait(lambda: not self.manager.has_active())
        self.manager.dispose()
        self.temp.cleanup()

    def wait(self, predicate):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(.01)
        self.fail("task did not terminate")

    def submit(self, **params):
        request = TaskRequest(TaskKind.INFERENCE, "project-test", self.project, self.sid, "v4",
            {"gsv_root": str(get_tool_paths().gsv_root), "ref_audio_path": str(self.reference)}, params)
        return self.manager.submit(request)

    def test_reference_frozen_and_valid_result_accepted(self):
        identifier = self.submit()
        record = self.manager.get(identifier)
        self.reference.write_bytes(b"changed later")
        self.assertEqual(Path(record.request.inputs["ref_audio_path"]).read_bytes(), b"immutable reference")
        self.assertEqual(record.request.inputs["source_ref_audio_path"], str(self.reference))
        self.wait(lambda: record.status not in ACTIVE_STATUSES)
        self.assertEqual(record.status, TaskStatus.SUCCEEDED, record.error)

    def test_duplicate_input_reuses_task_after_reference_freezing(self):
        identifier = self.submit(hold=True)
        duplicate = self.submit(hold=True)
        self.assertEqual(identifier, duplicate)
        self.manager.cancel(identifier)
        self.wait(lambda: self.manager.get(identifier).status not in ACTIVE_STATUSES)

    def test_unverified_synthesis_not_accepted(self):
        identifier = self.submit(valid=False)
        record = self.manager.get(identifier)
        self.wait(lambda: record.status not in ACTIVE_STATUSES)
        self.assertEqual(record.status, TaskStatus.FAILED)
        self.assertIn("推理结果", record.error)
        pairs = json.loads((self.project / "speakers" / self.sid / "models/pairs.json").read_text())
        self.assertEqual([r["task_id"] for r in pairs["records"]], ["other-task"])

    def test_cancel_revokes_only_current_pair_and_drains_job(self):
        identifier = self.submit(hold=True)
        record = self.manager.get(identifier)
        # result_data is already the pending inventory at submit time, so truthiness waits
        # for nothing; validated only becomes true when the worker's result event lands,
        # which is also when pairs.json exists.
        self.wait(lambda: bool(record.result_data.get("validated")))
        self.manager.cancel(identifier)
        self.wait(lambda: record.status not in ACTIVE_STATUSES)
        self.assertEqual(record.status, TaskStatus.CANCELLED)
        self.assertIsNone(self.manager._job)
        self.assertIsNone(self.manager._process)
        pairs = json.loads((self.project / "speakers" / self.sid / "models/pairs.json").read_text())
        self.assertEqual([r["task_id"] for r in pairs["records"]], ["other-task"])


if __name__ == "__main__":
    unittest.main()
