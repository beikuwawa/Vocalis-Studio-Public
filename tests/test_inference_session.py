"""Lightweight real Windows processes test IPC and Job ownership, not GSV."""
import copy
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from voicepack_ui.gsv_task_manager import TaskManager
from voicepack_ui.gsv_task_contract import TaskKind, TaskRequest, TaskStatus, ACTIVE_STATUSES
from voicepack_ui.project_store import ProjectStore, ProjectDraft
from voicepack_ui.inference_session import session_route
from voicepack_backend.tool_paths import get_tool_paths
from tests.test_gsv_task_manager import process_alive

FIXTURE = r'''
import json,sys,pathlib,os,wave,time
if '--request' in sys.argv:
 r=json.loads(pathlib.Path(sys.argv[sys.argv.index('--request')+1]).read_text(encoding='utf-8'))
 assert json.loads(sys.stdin.readline())['command']=='start'
 import ctypes
 kernel=ctypes.WinDLL('kernel32',use_last_error=True)
 kernel.OpenProcess.restype=ctypes.c_void_p
 handle=kernel.OpenProcess(0x1000,False,r['parameters']['old_pid'])
 alive=False
 if handle:
  code=ctypes.c_ulong()
  kernel.GetExitCodeProcess.argtypes=[ctypes.c_void_p,ctypes.POINTER(ctypes.c_ulong)]
  kernel.CloseHandle.argtypes=[ctypes.c_void_p]
  alive=bool(kernel.GetExitCodeProcess(handle,ctypes.byref(code))) and code.value==259
  kernel.CloseHandle(handle)
 output=pathlib.Path(r['parameters']['output'])
 output.write_text(json.dumps({'old_session_alive':alive}),encoding='utf-8')
 print(json.dumps(dict(protocol_version=1,kind='result',task_id=r['task_id'],data=dict(
  validated=True,outputs=[str(output)],dataset_id='protocol-fixture',artifacts={'file':str(output)}))),flush=True)
 sys.exit(0)
c=json.loads(pathlib.Path(sys.argv[sys.argv.index('--session')+1]).read_text(encoding='utf-8'))
def event(kind,rid='',tid='',**data):
 print(json.dumps(dict(protocol_version=1,session_id=c['session_id'],session_generation=c['session_generation'],
 request_id=rid,task_id=tid,kind=kind,data=data)),flush=True)
for line in sys.stdin:
 p=json.loads(line);op=p['command'];rid=p.get('request_id','')
 if op=='start':event('session_state',state='idle')
 elif op=='shutdown':break
 elif op=='warmup':
  event('session_state',rid,state='ready',engine_id='fixture')
  event('request_done',rid,cleanup_complete=True,healthy=True,warmup=True,outcome='ready')
 elif op=='execute':
  r=json.loads(pathlib.Path(p['request_path']).read_text(encoding='utf-8'));tid=r['task_id']
  if r['parameters'].get('hold'):time.sleep(60)
  out=pathlib.Path(r['project_path'])/'speakers'/r['speaker_id']/'audio/generated'/tid
  out.mkdir(parents=True);audio=out/'fixture.wav'
  with wave.open(str(audio),'wb') as w:
   w.setnchannels(1);w.setsampwidth(2);w.setframerate(24000);w.writeframes(b'\x01\x10'*24000)
  event('result',rid,tid,validated=True,verified_synthesis=True,task_id=tid,speaker_id=r['speaker_id'],
  project_id=r['project_id'],pair_id='protocol-fixture',outputs=[str(audio)],audio_path=str(audio),session_execution={'pid':os.getpid(),'engine_id':'fixture'})
  event('request_done',rid,tid,cleanup_complete=True,healthy=True)
'''


@unittest.skipUnless(os.name == "nt", "Windows Job lifecycle")
class ResidentLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="resident 中文 path ")
        self.root = Path(self.tmp.name)
        store = ProjectStore(self.root / "recent.json")
        self.project = store.create_project(ProjectDraft(category="air", name="test",
            parent_dir=self.root, language="zh", speakers=["one"]), layout_version=1)
        config = store.load_project(self.project)
        self.project_id, self.sid = "project-test", config["speakers"][0]["id"]
        self.audio = self.root / "reference.wav"
        self.audio.write_bytes(b"explicit protocol fixture, not model audio")
        worker = self.root / "worker.py"
        worker.write_text(FIXTURE, encoding="utf-8")
        self.manager = TaskManager(self.app, catalog_dir=self.root / "catalog",
            runtime_python=Path(sys.executable), worker_path=worker)
        self.manager._resident_enabled = lambda: True

    def tearDown(self):
        self.manager.shutdown()
        self.wait(lambda: not self.manager.has_active() and not self.manager.has_live_session())
        self.manager.dispose()
        self.app.processEvents()
        self.tmp.cleanup()

    def wait(self, condition, timeout=10):
        start = time.monotonic()
        while time.monotonic() - start < timeout:
            self.app.processEvents()
            if condition():
                return
            time.sleep(.005)
        self.fail("Timed out")

    def request(self, text="test", **parameters):
        return TaskRequest(TaskKind.INFERENCE, self.project_id, self.project, self.sid, "v4",
            {"gsv_root": str(get_tool_paths().gsv_root), "ref_audio_path": str(self.audio)},
            dict(text=text, prompt_text="真实协议夹具", **parameters))

    def test_prewarm_no_record_and_two_requests_keep_pid(self):
        self.manager.set_inference_page_visible("page", True)
        self.assertTrue(self.manager.request_prewarm(self.request(), "page"))
        self.wait(lambda: self.manager.session_snapshot()["state"] == "ready")
        self.assertFalse(self.manager.records())
        pid = int(self.manager._resident.process.processId())
        engine_pid = None
        for text in ("one", "two"):
            tid = self.manager.submit(self.request(text))
            self.wait(lambda: self.manager.get(tid).status not in ACTIVE_STATUSES)
            self.assertEqual(self.manager.get(tid).status, TaskStatus.SUCCEEDED, self.manager.get(tid).error)
            actual = self.manager.get(tid).result_data["session_execution"]["pid"]
            if engine_pid is None:
                engine_pid = actual  # A Windows venv redirector may own a child Python.
            self.assertEqual(actual, engine_pid)
            self.assertEqual(int(self.manager._resident.process.processId()), pid)

    def test_old_generation_and_request_done_cannot_finish_current(self):
        tid = self.manager.submit(self.request(hold=True))
        self.wait(lambda: self.manager._resident.process and self.manager._resident.process.processId())
        session = self.manager._resident
        for changed in ({"session_generation": session.generation - 1}, {"request_id": "stale"}):
            payload = dict(kind="request_done", session_id=session.session_id,
                session_generation=session.generation, request_id=session.request_id,
                task_id=tid, data={"healthy": True, "cleanup_complete": True})
            payload.update(changed)
            session._line(json.dumps(payload))
            self.assertIn(self.manager.get(tid).status, ACTIVE_STATUSES)
        self.manager.cancel(tid)
        self.wait(lambda: self.manager.get(tid).status == TaskStatus.CANCELLED)
        self.assertFalse(self.manager.has_live_session())

    def test_explicit_release_is_suppressed_until_reentry(self):
        self.manager.set_inference_page_visible("page", True)
        self.manager.request_prewarm(self.request(), "page")
        self.wait(lambda: self.manager.session_snapshot()["state"] == "ready")
        self.manager.release_inference_session()
        self.wait(lambda: not self.manager.has_live_session())
        self.assertFalse(self.manager.request_prewarm(self.request(), "page"))
        self.manager.set_inference_page_visible("page", False)
        self.manager.set_inference_page_visible("page", True)
        self.assertTrue(self.manager.request_prewarm(self.request(), "page"))
        self.wait(lambda: self.manager.session_snapshot()["state"] == "ready")

    def test_heavy_job_waits_for_session_tree_exit(self):
        self.manager.set_inference_page_visible("page", True)
        self.manager.request_prewarm(self.request(), "page")
        self.wait(lambda: self.manager.session_snapshot()["state"] == "ready")
        old_pid = int(self.manager._resident.process.processId())
        output = self.project / "speakers" / self.sid / "dataset" / "heavy-result.json"
        request = TaskRequest(TaskKind.DATASET_ALL, self.project_id, self.project, self.sid, "v4",
            {"gsv_root": str(get_tool_paths().gsv_root)},
            {"old_pid": old_pid, "output": str(output)})
        tid = self.manager.submit(request)
        self.wait(lambda: self.manager.get(tid).status not in ACTIVE_STATUSES)
        self.assertEqual(self.manager.get(tid).status, TaskStatus.SUCCEEDED,
                         self.manager.get(tid).error)
        self.assertFalse(json.loads(output.read_text())["old_session_alive"])
        self.assertFalse(self.manager.has_live_session())
        next_tid = self.manager.submit(self.request("after-heavy"))
        self.wait(lambda: self.manager.get(next_tid).status not in ACTIVE_STATUSES)
        self.assertEqual(self.manager.get(next_tid).status, TaskStatus.SUCCEEDED)
        self.assertNotEqual(int(self.manager._resident.process.processId()), old_pid)

    def test_dispose_with_a_live_session_kills_the_session_tree(self):
        self.manager.set_inference_page_visible("page", True)
        self.assertTrue(self.manager.request_prewarm(self.request(), "page"))
        self.wait(lambda: self.manager._resident.process and self.manager._resident.process.processId())
        pid = int(self.manager._resident.process.processId())
        self.assertTrue(process_alive(pid))
        self.manager.dispose()
        self.wait(lambda: not process_alive(pid), timeout=6)
        self.assertFalse(process_alive(pid))
        self.assertIsNone(self.manager._resident.process)
        # dispose() releases the QProcess with deleteLater(); app.processEvents() does not
        # process DeferredDelete, so the killed worker keeps its cwd locked until qWait runs it.
        QTest.qWait(50)

    def test_idle_shutdown_emits_idle_only_after_job_exit(self):
        self.manager.request_prewarm(self.request(), "page")
        self.wait(lambda: self.manager.session_snapshot()["state"] == "ready")
        observations = []
        self.manager.idle.connect(lambda: observations.append(self.manager.has_live_session()))
        self.manager.shutdown()
        self.wait(lambda: bool(observations))
        self.assertEqual(observations, [False])

    def test_unframed_and_stale_logs_do_not_enter_task(self):
        tid = self.manager.submit(self.request(hold=True))
        self.wait(lambda: self.manager._resident.process and self.manager._resident.process.processId())
        session = self.manager._resident
        session._line("native output without provable request ownership")
        session._line(json.dumps(dict(kind="log", task_id=tid, message="stale generation output",
            session_id=session.session_id, session_generation=session.generation - 1,
            request_id=session.request_id)))
        self.assertNotIn("native output", self.manager.read_log(tid))
        self.assertNotIn("stale generation", self.manager.read_log(tid))
        session._line(json.dumps(dict(protocol_version=1, kind="log", task_id=tid,
            message="correctly owned output", session_id=session.session_id,
            session_generation=session.generation, request_id=session.request_id)))
        self.assertIn("correctly owned output", self.manager.read_log(tid))
        self.manager.cancel(tid)
        self.wait(lambda: self.manager.get(tid).status == TaskStatus.CANCELLED)

    def test_warm_phase_ready_waits_for_cleanup_and_cannot_revive_closing(self):
        session = self.manager._resident
        session.session_id, session.generation, session.request_id = "warm-session", 1, "warm-request"
        session.command = dict(command="warmup", request_id=session.request_id, warm_identity="identity")
        payload = dict(session_id=session.session_id, session_generation=1,
                       request_id=session.request_id, kind="session_state", data={"state": "ready"})
        session._line(json.dumps(payload))
        self.assertTrue(session.busy)
        payload.update(kind="request_done", data=dict(cleanup_complete=True, warmup=True,
                                                      healthy=True, outcome="ready"))
        session._line(json.dumps(payload))
        self.assertFalse(session.busy)
        self.assertEqual(session.state["warm_identity"], "identity")
        session.state["state"] = "closing"
        payload.update(kind="session_state", data={"state": "ready"})
        session._line(json.dumps(payload))
        self.assertEqual(session.state["state"], "closing")

    def test_hidden_page_drops_only_its_pending_warm(self):
        self.manager.set_inference_page_visible("page", True)
        self.manager.request_prewarm(self.request(), "page")
        self.assertIsNotNone(self.manager._resident.pending_warm)
        self.manager.set_inference_page_visible("another-page", False)
        self.assertIsNotNone(self.manager._resident.pending_warm)
        self.manager.set_inference_page_visible("page", False)
        self.assertIsNone(self.manager._resident.pending_warm)
        self.app.processEvents()
        self.assertFalse(self.manager.has_live_session())

    def test_request_done_updates_actual_engine_and_invalidates_old_warm_identity(self):
        session = self.manager._resident
        session.session_id, session.generation, session.request_id = "session", 1, "request"
        session.command = dict(command="execute", task_id="task", request_id="request")
        session.state.update(warm_identity="old-reference-and-pair", model_generation=1,
                             model_pair_key="old-pair", initialization_counts={"gpt_load": 1})
        self.manager._active_id = "task"
        payload = dict(kind="request_done", session_id="session", session_generation=1,
            request_id="request", task_id="task", data=dict(cleanup_complete=True, healthy=True,
            engine_id="engine", model_generation=2, model_pair_key="new-pair",
            reference_cache_key="new-reference", initialization_counts={"gpt_load": 2}))
        try:
            with patch.object(self.manager, "_resident_done") as completed:
                session._line(json.dumps(payload))
            completed.assert_called_once_with("task", 0)
            self.assertIsNone(session.state["warm_identity"])
            self.assertEqual(session.state["model_generation"], 2)
            self.assertEqual(session.state["model_pair_key"], "new-pair")
            self.assertEqual(session.state["reference_cache_key"], "new-reference")
            self.assertEqual(session.state["initialization_counts"], {"gpt_load": 2})
        finally:
            self.manager._active_id = None

    def test_new_page_warm_does_not_skip_current_content_check_for_same_paths(self):
        self.manager.set_inference_page_visible("page", True)
        self.manager.request_prewarm(self.request(), "page")
        self.wait(lambda: self.manager.session_snapshot()["state"] == "ready")
        session, pid = self.manager._resident, int(self.manager._resident.process.processId())
        self.assertEqual(len(list((session.directory / "warmups").iterdir())), 1)
        self.manager.request_prewarm(self.request(), "page")
        self.assertIsNotNone(session.pending_warm)
        self.wait(lambda: len(list((session.directory / "warmups").iterdir())) == 2
                  and self.manager.session_snapshot()["state"] == "ready" and not session.busy)
        self.assertEqual(int(session.process.processId()), pid)
        self.assertEqual(self.manager.records(), [])  # Prewarm remains task-free.

    def test_route_separates_versions_device_and_precision(self):
        original = self.request().to_dict()
        route = session_route(original, Path(sys.executable))[0]
        for field, value in (("gsv_version", "v2ProPlus"),):
            changed = copy.deepcopy(original)
            changed[field] = value
            self.assertNotEqual(session_route(changed, Path(sys.executable))[0], route)
        for values in ({"is_half": False}, {"device_selection": {"mode": "cpu"}}):
            changed = copy.deepcopy(original)
            changed["parameters"].update(values)
            self.assertNotEqual(session_route(changed, Path(sys.executable))[0], route)


if __name__ == "__main__":
    unittest.main()


