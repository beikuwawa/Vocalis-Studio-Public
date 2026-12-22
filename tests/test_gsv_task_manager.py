"""Real lightweight workers exercise Qt, durable records and Windows Job trees."""

from __future__ import annotations

import ctypes
import json
import os
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from voicepack_ui.gsv_task_contract import TaskKind, TaskRequest, TaskStatus  # noqa: E402
from voicepack_ui.gsv_task_manager import TaskManager, TaskManagerError  # noqa: E402
from voicepack_ui.project_store import ProjectDraft, ProjectStore  # noqa: E402


WORKER_SOURCE = r'''
import json, pathlib, subprocess, sys, time
request_path = pathlib.Path(sys.argv[sys.argv.index("--request") + 1])
request = json.loads(request_path.read_text(encoding="utf-8"))
assert json.loads(sys.stdin.readline())["command"] == "start"
params = request["parameters"]
pathlib.Path(params["started"]).write_text("started", encoding="utf-8")
def event(kind, message="", **data):
    print(json.dumps({"protocol_version": 2 if params.get("mode") == "protocol_other" else 1,
                      "kind": kind, "task_id": request["task_id"], "message": message,
                      "data": data}, ensure_ascii=False), flush=True)
event("started", "开始轻量任务", stage="test")
mode = params.get("mode", "success")
if request["kind"] == "asr":
    items = json.loads(pathlib.Path(request["inputs"]["items_path"]).read_text(encoding="utf-8"))["items"]
    records = []
    for index, item in enumerate(items):
        status = "skipped" if item.get("skip_reason") else "failed" if mode == "asr_partial" and index == 1 else "succeeded"
        records.append(dict(item, status=status, text="日本語" if status == "succeeded" else "", language="ja", error="failure" if status == "failed" else ""))
    stats = {"total": len(records), "succeeded": sum(r["status"] == "succeeded" for r in records), "failed": sum(r["status"] == "failed" for r in records), "skipped": sum(r["status"] == "skipped" for r in records), "pending": 0, "processed": len(records)}
    directory = pathlib.Path(request["project_path"]) / "speakers" / request["speaker_id"] / "dataset" / "annotations" / request["task_id"]
    directory.mkdir(parents=True)
    list_path = directory / "annotations.list"
    list_path.write_text("".join("%s|%s|JA|%s\n" % (r["path"],request["speaker_id"],r["text"]) for r in records if r["status"] == "succeeded"), encoding="utf-8")
    metadata_path = directory / "metadata.json"
    outcome = "partial" if stats["failed"] else "succeeded"
    metadata = {"schema_version":1,"project_id":request["project_id"],"speaker_id":request["speaker_id"],"task_id":request["task_id"],"revision":request["task_id"],"items":records,"stats":stats,"validated":True,"outcome":outcome,"list_path":str(list_path)}
    metadata_path.write_text(json.dumps(metadata,ensure_ascii=False),encoding="utf-8")
    event("progress", "当前文件", stats=stats,current_file=records[-1]["path"],metadata_path=str(metadata_path))
    event("result", "ASR fixture result", validated=True,outcome=outcome,stats=stats,outputs=[str(metadata_path),str(list_path)],metadata_path=str(metadata_path),list_path=str(list_path),annotation_revision=request["task_id"])
    if mode == "asr_hold":
        while True:
            time.sleep(.1)
    sys.exit(0)
if mode in ("committed_hold", "committed_fail", "committed_success"):
    model_dir = pathlib.Path(request["project_path"]) / "speakers" / request["speaker_id"] / "models" / request["gsv_version"] / request["task_id"]
    (model_dir / "exports").mkdir(parents=True)
    export = model_dir / "exports" / "new.pth"
    export.write_bytes(b"new export test fixture")
    (model_dir / "run.json").write_text(json.dumps({"task_id": request["task_id"], "state": "succeeded", "validated": True}), encoding="utf-8")
    index = model_dir.parent.parent / "index.json"
    index.write_text(json.dumps({"schema_version": 1, "records": [{"task_id": "other-task", "path": "other.pth"}, {"task_id": request["task_id"], "path": str(export)}]}), encoding="utf-8")
    event("result", "已提交模型登记", validated=True, outputs=[str(export)])
    if mode == "committed_hold":
        while True:
            time.sleep(.1)
    sys.exit(0 if mode == "committed_success" else 1)
if mode in ("child_hold", "child_wait"):
    child_code = "import pathlib,time; time.sleep(%s); pathlib.Path(%r).write_text('done')" % (
        60 if mode == "child_hold" else 1.0, params["child_done"])
    child = subprocess.Popen([sys.executable, "-c", child_code])
    pathlib.Path(params["child_pid"]).write_text(str(child.pid), encoding="utf-8")
    event("log", "已创建子进程", child_pid=child.pid)
    if mode == "child_hold":
        while True:
            time.sleep(.1)
if mode == "exit0":
    sys.exit(0)
if mode == "error":
    event("error", "明确失败")
    sys.exit(1)
output = pathlib.Path(params["output"])
output.write_text("verified artifact", encoding="utf-8")
event("log", "完整中文日志保留")
print("stderr diagnostic", file=sys.stderr, flush=True)
event("result", "结束", validated=mode != "unvalidated", outputs=[str(output)],
      dataset_id="test-dataset", artifacts={"file": str(output)})
'''


INFERENCE_CHECKPOINT_WORKER = r'''
# These PCM fixture waves test job/recovery contracts, not GSV synthesis.
import hashlib,json,pathlib,struct,sys,time,wave
request_path=pathlib.Path(sys.argv[sys.argv.index('--request')+1])
request=json.loads(request_path.read_text(encoding='utf-8'))
assert json.loads(sys.stdin.readline())['command']=='start'
params=request['parameters'];mode=params.get('mode')
sys.path.insert(0,params['package_root'])
from voicepack_backend.storage import write_json
if mode=='checkpoint_input_failure':
    from voicepack_backend.worker import Worker
    from voicepack_backend.inference import InferenceInputError
    Worker(request_path).failure(InferenceInputError('合成文本不能为空'))
    sys.exit(1)
if mode in ('device_pause', 'device_pause_no_event'):
    import io
    from voicepack_backend.worker import Worker
    worker = Worker(request_path)
    worker.stage = 'device_probe'
    if mode == 'device_pause_no_event':
        worker.protocol_stream = io.StringIO()  # Exit after the checkpoint, before IPC delivery.
    worker.failure(RuntimeError('常驻 CUDA 运行时实际 UUID 与所选显卡不一致'))
    if mode == 'device_pause':
        worker.stage = 'cleanup'
        worker.emit('error', '推理逐项状态无效')
    sys.exit(1)
rows=[dict(row,status='pending') for row in params['items']]
folder=pathlib.Path(request['project_path'])/'speakers'/request['speaker_id']/'audio/generated'/request['task_id']
folder.mkdir(parents=True)
checkpoint=request_path.parent/'inference_checkpoint.json'
def event(kind,data):
    print(json.dumps(dict(protocol_version=1,kind=kind,task_id=request['task_id'],message='fixture',data=data),ensure_ascii=False),flush=True)
def save(outcome):
    counts={s:sum(row['status']==s for row in rows) for s in ('succeeded','failed','pending')}
    data=dict(schema_version=1,checkpoint=True,checkpoint_protocol=1,outcome=outcome,items=rows,air_context=params.get('air_context',{}),
              project_id=request['project_id'],speaker_id=request['speaker_id'],task_id=request['task_id'],gsv_version=request['gsv_version'],
              pair_id='fixture-pair',validated=bool(counts['succeeded']),verified_synthesis=outcome=='succeeded',inference_verified=False,
              stats=dict(total=len(rows),processed=counts['succeeded']+counts['failed'],**counts),
              audios=[],outputs=[row['audio_path'] for row in rows if row['status']=='succeeded'])
    if outcome=='paused':data['pause_reason']='CUDA out of memory fixture'
    write_json(checkpoint,data)
    event('progress',data)
    return data
event('started',{})
for index,row in enumerate(rows):
    path=folder/(row['item_id']+'.wav')
    with wave.open(str(path),'wb') as audio:
        audio.setnchannels(1);audio.setsampwidth(2);audio.setframerate(16000)
        audio.writeframes(struct.pack('<hh',-2000,2000)*1600)
    row.update(status='succeeded',audio_path=str(path),sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    save('running')
    if mode=='checkpoint_hold':
        while True:time.sleep(.1)
    if mode=='checkpoint_incomplete':
        event('result',save('succeeded'))
        sys.exit(0)
    if mode=='checkpoint_pause' and not request.get('retry_of'):
        if len(rows)>1:rows[1].update(status='failed',error='CUDA out of memory fixture')
        data=save('paused');event('error',data);sys.exit(1)
data=save('succeeded');event('result',data)
'''


def process_alive(pid: int) -> bool:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
    finally:
        kernel.CloseHandle(handle)


@unittest.skipUnless(os.name == "nt", "Windows Job Object integration")
class TaskManagerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="voicewt task test ")
        self.root = Path(self.temp.name)
        self.store = ProjectStore(self.root / "recent.json")
        self.project = self.store.create_project(ProjectDraft(
            category="air", name="任务测试", parent_dir=self.root / "projects",
            language="jp", speakers=["甲", "乙"],
        ), layout_version=1)
        self.config = self.store.load_project(self.project)
        self.worker = self.root / "light worker.py"
        self.worker.write_text(WORKER_SOURCE, encoding="utf-8")
        self.manager = self.make_manager()

    def make_manager(self) -> TaskManager:
        return TaskManager(catalog_dir=self.root / "catalog", runtime_python=Path(sys.executable),
                           worker_path=self.worker, cancel_grace_ms=100)

    def tearDown(self) -> None:
        self.manager.shutdown()
        self.wait_for(lambda: not self.manager.has_active(), timeout=6)
        self.manager.dispose()
        self.temp.cleanup()

    def wait_for(self, predicate, timeout: float = 8) -> None:
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            QTest.qWait(10)
        self.assertTrue(predicate(), "Timed out waiting for a real worker")

    def request(self, mode: str = "success", speaker_index: int = 0,
                kind: TaskKind = TaskKind.DATASET_ALL) -> TaskRequest:
        speaker = self.config["speakers"][speaker_index]
        return TaskRequest(
            kind=kind, project_id="stable-project-id", project_path=self.project,
            speaker_id=speaker["id"], gsv_version="v2ProPlus", inputs={"gsv_root": str(self.root)},
            parameters={
                "mode": mode, "started": str(self.root / f"started-{mode}-{speaker_index}"),
                "output": str(self.project / speaker["dataset_path"] / f"output-{mode}.txt"),
                "child_pid": str(self.root / f"child-{mode}.pid"),
                "child_done": str(self.root / f"child-{mode}.done"),
            }, dataset_id="selection-dataset",
        )

    def finish(self, task_id: str) -> None:
        self.wait_for(lambda: self.manager.get(task_id).status not in {
            TaskStatus.QUEUED, TaskStatus.PREFLIGHTING, TaskStatus.RUNNING, TaskStatus.CANCELLING,
        })

    def test_success_persists_events_logs_and_result_without_gsv(self) -> None:
        task_id = self.manager.submit(self.request())
        self.finish(task_id)
        record = self.manager.get(task_id)
        self.assertEqual(record.status, TaskStatus.SUCCEEDED, record.error)
        self.assertEqual(record.result_data["dataset_id"], "test-dataset")
        self.assertEqual(record.request.dataset_id, "selection-dataset")
        self.assertIn("完整中文日志保留", self.manager.read_log(task_id))
        self.assertIn("stderr diagnostic", self.manager.read_log(task_id))
        self.assertIn('"result"', record.event_log_path.read_text(encoding="utf-8"))
        restarted = self.make_manager()
        self.assertEqual(restarted.get(task_id).status, TaskStatus.SUCCEEDED)
        self.assertIn("完整中文日志保留", restarted.read_log(task_id))
        restarted.dispose()

    def test_retired_model_architectures_cannot_submit_new_executable_requests(self):
        before = list(self.manager.records())
        for version in ("v1", "v2", "v2Pro", "v3"):
            for kind in (TaskKind.DATASET_ALL, TaskKind.SOVITS_TRAIN, TaskKind.GPT_TRAIN, TaskKind.INFERENCE):
                with self.subTest(version=version, kind=kind):
                    request = replace(self.request(kind=kind), gsv_version=version)
                    with self.assertRaisesRegex(ValueError, "历史"):
                        self.manager.submit(request)
        self.assertEqual(self.manager.records(), before)

    def test_exit_zero_and_unvalidated_result_are_failures(self) -> None:
        for mode in ("exit0", "unvalidated", "protocol_other"):
            task_id = self.manager.submit(self.request(mode))
            self.finish(task_id)
            self.assertEqual(self.manager.get(task_id).status, TaskStatus.FAILED)
            self.assertIn("验证", self.manager.get(task_id).error)

    def test_dedup_freezes_request_and_queued_cancel_never_starts(self) -> None:
        request = self.request()
        first = self.manager.submit(request)
        self.assertEqual(self.manager.submit(request), first)
        request.parameters["mode"] = "mutated"
        self.assertEqual(self.manager.get(first).request.parameters["mode"], "success")
        self.assertTrue(self.manager.cancel(first))
        self.app.processEvents()
        self.assertEqual(self.manager.get(first).status, TaskStatus.CANCELLED)
        self.assertFalse(Path(request.parameters["started"]).exists())
        self.assertEqual(len(self.manager.records(self.project)), 1)

    def test_serial_queue_and_speaker_ownership_survive_callbacks(self) -> None:
        first_request = self.request("child_hold")
        first = self.manager.submit(first_request)
        second_request = self.request("success", speaker_index=1)
        second = self.manager.submit(second_request)
        self.wait_for(lambda: Path(first_request.parameters["child_pid"]).exists())
        self.assertEqual(self.manager.get(second).status, TaskStatus.QUEUED)
        self.assertFalse(Path(second_request.parameters["started"]).exists())
        self.manager.cancel(first)
        self.finish(first)
        self.finish(second)
        self.assertEqual(self.manager.get(first).status, TaskStatus.CANCELLED)
        self.assertEqual(self.manager.get(second).status, TaskStatus.SUCCEEDED)
        self.assertEqual(self.manager.records(self.project, second_request.speaker_id)[0].task_id, second)

    def test_cancel_kills_worker_and_descendant_before_terminal_state(self) -> None:
        request = self.request("child_hold")
        task_id = self.manager.submit(request)
        self.wait_for(lambda: Path(request.parameters["child_pid"]).exists())
        child = int(Path(request.parameters["child_pid"]).read_text(encoding="utf-8"))
        worker_pid = self.manager.get(task_id).pid
        self.assertTrue(process_alive(child))
        self.manager.cancel(task_id)
        self.finish(task_id)
        self.assertEqual(self.manager.get(task_id).status, TaskStatus.CANCELLED)
        self.assertFalse(process_alive(worker_pid))
        self.assertFalse(process_alive(child))

    def test_dispose_with_a_live_worker_kills_worker_and_descendant(self) -> None:
        request = self.request("child_hold")
        task_id = self.manager.submit(request)
        self.wait_for(lambda: Path(request.parameters["child_pid"]).exists())
        child = int(Path(request.parameters["child_pid"]).read_text(encoding="utf-8"))
        worker_pid = self.manager.get(task_id).pid
        self.assertTrue(process_alive(child))
        self.manager.dispose()
        self.wait_for(lambda: not process_alive(worker_pid) and not process_alive(child), timeout=6)
        self.assertFalse(process_alive(worker_pid))
        self.assertFalse(process_alive(child))
        # dispose() releases the QProcess with deleteLater(), and the killed worker keeps its
        # scratch directory locked until DeferredDelete actually runs. wait_for() above may
        # return without pumping any event when the tree is already dead, so pump explicitly.
        QTest.qWait(50)
        self.manager = self.make_manager()

    def test_success_waits_until_descendant_has_exited(self) -> None:
        request = self.request("child_wait")
        task_id = self.manager.submit(request)
        self.finish(task_id)
        record = self.manager.get(task_id)
        self.assertEqual(record.status, TaskStatus.SUCCEEDED, record.error)
        self.assertTrue(Path(request.parameters["child_done"]).exists())

    def test_restart_marks_abandoned_state_interrupted_and_never_restarts(self) -> None:
        task_id = self.manager.submit(self.request(kind=TaskKind.SOVITS_TRAIN))
        self.manager.cancel(task_id)
        record = self.manager.get(task_id)
        speaker = self.config["speakers"][0]
        models = self.project / speaker["models_path"]
        model_dir = models / "v2ProPlus" / task_id
        (model_dir / "exports").mkdir(parents=True)
        export = model_dir / "exports" / "new.pth"
        export.write_bytes(b"export retained after interrupted registration")
        (model_dir / "run.json").write_text(json.dumps({"task_id": task_id, "state": "succeeded", "validated": True}), encoding="utf-8")
        (models / "index.json").write_text(json.dumps({"schema_version": 1, "records": [
            {"task_id": "other-task"}, {"task_id": task_id, "path": str(export)},
        ]}), encoding="utf-8")
        data = json.loads(record.state_path.read_text(encoding="utf-8"))
        data["status"] = "running"
        data["pid"] = 12345
        record.state_path.write_text(json.dumps(data), encoding="utf-8")
        restarted = self.make_manager()
        self.assertEqual(restarted.get(task_id).status, TaskStatus.INTERRUPTED)
        self.assertIsNone(restarted.get(task_id).pid)
        self.assertFalse(restarted.has_active())
        self.assertFalse(Path(record.request.parameters["started"]).exists())
        self.assertEqual(json.loads((models / "index.json").read_text(encoding="utf-8"))["records"], [{"task_id": "other-task"}])
        recovered_run = json.loads((model_dir / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(recovered_run["state"], "interrupted")
        self.assertFalse(recovered_run["validated"])
        self.assertTrue(export.is_file())
        restarted.dispose()

    def test_retry_and_resume_have_new_identity_and_preserve_source(self) -> None:
        task_id = self.manager.submit(self.request(kind=TaskKind.SOVITS_TRAIN))
        self.manager.cancel(task_id)
        source = self.manager.get(task_id)
        retry = self.manager.retry(task_id)
        self.assertNotEqual(retry, task_id)
        self.assertEqual(self.manager.get(retry).retry_of, task_id)
        self.assertIsNone(self.manager.get(retry).request.resume_from)
        self.manager.cancel(retry)
        resume = self.manager.resume(task_id)
        self.assertEqual(self.manager.get(resume).request.resume_from, source.task_dir)
        self.manager.cancel(resume)
        self.assertEqual(source.status, TaskStatus.CANCELLED)
        dataset = self.manager.submit(self.request())
        self.manager.cancel(dataset)
        with self.assertRaises(TaskManagerError):
            self.manager.resume(dataset)

    def test_shutdown_cancels_queue_and_emits_idle_after_tree_stops(self) -> None:
        request = self.request("child_hold")
        active = self.manager.submit(request)
        queued = self.manager.submit(self.request("success", 1))
        self.wait_for(lambda: Path(request.parameters["child_pid"]).exists())
        idle = []
        self.manager.idle.connect(lambda: idle.append(True))
        self.manager.shutdown()
        self.wait_for(lambda: idle and not self.manager.has_active())
        self.assertEqual(self.manager.get(active).status, TaskStatus.CANCELLED)
        self.assertEqual(self.manager.get(queued).status, TaskStatus.CANCELLED)
        with self.assertRaises(TaskManagerError):
            self.manager.submit(self.request())

    def test_resume_candidate_requires_full_checkpoints_not_export_weights(self) -> None:
        task_id = self.manager.submit(self.request(kind=TaskKind.SOVITS_TRAIN))
        self.manager.cancel(task_id)
        speaker = self.config["speakers"][0]
        model_dir = self.project / speaker["models_path"] / "v2ProPlus" / task_id
        (model_dir / "exports").mkdir(parents=True)
        (model_dir / "exports" / "small.pth").write_bytes(b"export weight")
        checkpoints = model_dir / "checkpoints"
        checkpoints.mkdir()
        (checkpoints / "G_1.pth").write_bytes(b"checkpoint candidate")
        # A regular SoVITS run needs both full G and D checkpoints.
        self.assertFalse(self.manager.can_resume(task_id))
        (checkpoints / "D_1.pth").write_bytes(b"checkpoint candidate")
        source = self.manager.get(task_id)
        source.updated_at = "checkpoint-change"
        self.assertTrue(self.manager.can_resume(task_id))
        self.assertEqual(source.result_data["model_dir"], str(model_dir))

    def test_record_discovery_is_cached_during_streamed_refresh(self) -> None:
        from unittest.mock import patch
        with patch.object(self.manager, "_discover_project", wraps=self.manager._discover_project) as discover:
            self.manager.records(self.project)
            self.manager.records(self.project)
            self.manager.records(self.project, self.config["speakers"][0]["id"])
            self.assertEqual(discover.call_count, 1)
            self.manager.records(self.project, refresh=True)
            self.assertEqual(discover.call_count, 2)

    def test_open_discovery_coalesces_page_reconcile_but_explicit_refresh_still_forces(self):
        from unittest.mock import patch
        from voicepack_ui.air_coordinator import AirResultCoordinator
        coordinator = AirResultCoordinator(self.manager)
        self.addCleanup(coordinator.dispose)
        with patch.object(coordinator, "_consider"), patch.object(
                self.manager, "_discover_project", wraps=self.manager._discover_project) as discover:
            with self.manager.open_project_discovery(self.project):
                self.assertFalse(self.manager.has_open_project_discovery(self.project))
                self.manager.records(self.project)  # Reference-card lock check.
                self.assertTrue(self.manager.has_open_project_discovery(self.project))
                coordinator.reconcile(self.project, reuse_open_discovery=True)
                self.assertEqual(discover.call_count, 1)
                coordinator.reconcile(self.project)  # Explicit recovery remains forced.
                self.assertEqual(discover.call_count, 2)
            self.assertFalse(self.manager.has_open_project_discovery(self.project))

    def test_new_open_discovery_scope_finds_new_state_after_previous_discovery(self):
        from unittest.mock import patch
        from voicepack_ui.air_coordinator import AirResultCoordinator
        from voicepack_ui.gsv_task_manager import TaskRecord
        from voicepack_backend.project_paths import speaker_path
        self.assertEqual(self.manager.records(self.project), [])
        request = replace(self.request(), project_id=self.config["project_id"])
        directory = speaker_path(self.project, request.speaker_id, "tasks") / "late-history"
        directory.mkdir(parents=True)
        historical = TaskRecord("late-history", request, directory, status=TaskStatus.SUCCEEDED)
        historical.state_path.write_text(json.dumps(historical.to_dict()), encoding="utf-8")
        coordinator = AirResultCoordinator(self.manager)
        self.addCleanup(coordinator.dispose)
        with patch.object(coordinator, "_consider") as consider, patch.object(
                self.manager, "_discover_project", wraps=self.manager._discover_project) as discover:
            with self.manager.open_project_discovery(self.project):
                self.manager.records(self.project)  # Already cached outside this open.
                self.assertFalse(self.manager.has_open_project_discovery(self.project))
                coordinator.reconcile(self.project, reuse_open_discovery=True)
                self.assertEqual(discover.call_count, 1)
                self.assertTrue(self.manager.has_open_project_discovery(self.project))
                self.assertIsNotNone(self.manager.get("late-history"))
                self.assertEqual(consider.call_args.args[0].task_id, "late-history")
                coordinator.reconcile(self.project, reuse_open_discovery=True)
                self.assertEqual(discover.call_count, 1)

    def test_open_discovery_never_marks_a_different_project_fresh(self):
        other = self.store.create_project(ProjectDraft(category="air", name="另一个项目",
            parent_dir=self.root / "projects", language="jp", speakers=["丙"]), layout_version=1)
        other_config = self.store.load_project(other)
        other_config["project_id"] = self.config["project_id"]  # Same identity, distinct location.
        (other / "project.json").write_text(json.dumps(other_config), encoding="utf-8")
        with self.manager.open_project_discovery(self.project):
            self.manager.records(other, refresh=True)
            self.assertFalse(self.manager.has_open_project_discovery(self.project))
            self.assertFalse(self.manager.has_open_project_discovery(other))
            self.manager.records(self.project)
            self.assertTrue(self.manager.has_open_project_discovery(self.project))
        self.assertFalse(self.manager.has_open_project_discovery(self.project))

    def test_nested_open_discovery_exception_restores_outer_scope(self):
        other = self.store.create_project(ProjectDraft(category="air", name="嵌套项目",
            parent_dir=self.root / "projects", language="jp", speakers=["丙"]), layout_version=1)
        with self.manager.open_project_discovery(self.project):
            self.manager.records(self.project)
            self.assertTrue(self.manager.has_open_project_discovery(self.project))
            with self.assertRaisesRegex(RuntimeError, "open aborted"):
                with self.manager.open_project_discovery(other):
                    self.manager.records(other)
                    self.assertTrue(self.manager.has_open_project_discovery(other))
                    raise RuntimeError("open aborted")
            self.assertFalse(self.manager.has_open_project_discovery(other))
            self.assertTrue(self.manager.has_open_project_discovery(self.project))
        self.assertFalse(self.manager.has_open_project_discovery(self.project))
        self.assertFalse(self.manager.has_open_project_discovery(other))

    def test_failed_open_discovery_does_not_suppress_a_later_attempt(self):
        from unittest.mock import patch
        with self.manager.open_project_discovery(self.project):
            with patch.object(self.manager, "_discover_project", side_effect=OSError("read blocked")):
                with self.assertRaisesRegex(OSError, "read blocked"):
                    self.manager.records(self.project, refresh=True)
            self.assertFalse(self.manager.has_open_project_discovery(self.project))
            self.manager.records(self.project, refresh=True)
            self.assertTrue(self.manager.has_open_project_discovery(self.project))
        self.assertFalse(self.manager.has_open_project_discovery(self.project))

    def test_log_write_failure_stops_worker_and_cannot_report_success(self) -> None:
        from unittest.mock import patch

        class FailingWriter:
            def __init__(self, source):
                self.source = source

            def write(self, value):
                raise OSError("disk full")

            def flush(self):
                self.source.flush()

            def close(self):
                self.source.close()

        launch = self.manager._launch

        def launch_with_failing_log(record):
            launch(record)
            self.manager._streams["task"] = FailingWriter(self.manager._streams["task"])

        with patch.object(self.manager, "_launch", side_effect=launch_with_failing_log):
            task_id = self.manager.submit(self.request())
            self.finish(task_id)
        record = self.manager.get(task_id)
        self.assertEqual(record.status, TaskStatus.FAILED)
        self.assertIn("保存任务日志失败", record.error)
        self.assertEqual(json.loads(record.state_path.read_text(encoding="utf-8"))["status"], "failed")

    def test_resume_epoch_override_keeps_original_identity_and_other_parameters(self) -> None:
        request = self.request(kind=TaskKind.SOVITS_TRAIN)
        request.parameters["sovits_epochs"] = 8
        task_id = self.manager.submit(request)
        self.manager.cancel(task_id)
        source = self.manager.get(task_id)
        resumed_id = self.manager.resume(task_id, {"sovits_epochs": 12})
        resumed = self.manager.get(resumed_id)
        self.assertEqual(resumed.request.parameters["sovits_epochs"], 12)
        self.assertEqual(source.request.parameters["sovits_epochs"], 8)
        self.assertEqual(resumed.request.speaker_id, source.request.speaker_id)
        self.assertEqual(resumed.request.inputs, source.request.inputs)
        self.assertEqual(resumed.request.dataset_id, source.request.dataset_id)
        self.manager.cancel(resumed_id)
        for invalid in ({"gpt_epochs": 12}, {"batch_sovits": 2}, {"sovits_epochs": True}):
            with self.assertRaises(TaskManagerError):
                self.manager.resume(task_id, invalid)

    def test_late_cancel_or_failed_exit_revokes_only_this_task_model_registration(self) -> None:
        for mode in ("committed_hold", "committed_fail"):
            task_id = self.manager.submit(self.request(mode, kind=TaskKind.SOVITS_TRAIN))
            if mode == "committed_hold":
                self.wait_for(lambda: self.manager.get(task_id).result_data.get("validated"))
                self.manager.cancel(task_id)
            self.finish(task_id)
            record = self.manager.get(task_id)
            self.assertEqual(record.status, TaskStatus.CANCELLED if mode == "committed_hold" else TaskStatus.FAILED)
            speaker = self.config["speakers"][0]
            models = self.project / speaker["models_path"]
            index = json.loads((models / "index.json").read_text(encoding="utf-8"))
            self.assertEqual(index["records"], [{"task_id": "other-task", "path": "other.pth"}])
            model_dir = models / "v2ProPlus" / task_id
            run = json.loads((model_dir / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(run["state"], str(record.status))
            self.assertFalse(run["validated"])
            self.assertTrue((model_dir / "exports" / "new.pth").is_file())

    def test_final_state_write_failure_revokes_committed_model_registration(self) -> None:
        from unittest.mock import patch
        from voicepack_ui import gsv_task_manager

        write = gsv_task_manager._atomic_json_write

        def fail_success_state(path, data):
            if Path(path).name == "state.json" and data.get("status") == "succeeded":
                raise OSError("disk full at terminal state")
            return write(path, data)

        with patch.object(gsv_task_manager, "_atomic_json_write", side_effect=fail_success_state):
            task_id = self.manager.submit(self.request("committed_success", kind=TaskKind.SOVITS_TRAIN))
            self.finish(task_id)
        record = self.manager.get(task_id)
        self.assertEqual(record.status, TaskStatus.FAILED)
        self.assertIn("保存任务状态失败", record.error)
        self.assertEqual(json.loads(record.state_path.read_text(encoding="utf-8"))["status"], "failed")
        models = self.project / self.config["speakers"][0]["models_path"]
        index = json.loads((models / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(index["records"], [{"task_id": "other-task", "path": "other.pth"}])
        model_dir = models / "v2ProPlus" / task_id
        self.assertEqual(json.loads((model_dir / "run.json").read_text(encoding="utf-8"))["state"], "failed")
        self.assertTrue((model_dir / "exports" / "new.pth").is_file())

    def asr_request(self, mode="asr_partial"):
        from voicepack_backend.annotations import prepare_asr_inventory
        from voicepack_ui.training_drafts import TrainingDraftStore
        drafts = TrainingDraftStore(self.project, self.config)
        document = drafts.load()
        document["project_id"] = "stable-project-id"
        drafts.save(document)
        audio = self.root / "asr audio"
        audio.mkdir(exist_ok=True)
        (audio / "1.wav").write_bytes(b"audio one")
        (audio / "2.wav").write_bytes(b"audio two")
        (audio / "notes.txt").write_text("skip", encoding="utf-8")
        return self.request(mode, kind=TaskKind.ASR), prepare_asr_inventory(audio)

    def test_asr_partial_counts_and_failed_retry_freeze_only_remaining_audio(self):
        request, inventory = self.asr_request()
        task_id = self.manager.submit(request, inventory=inventory)
        self.assertEqual(self.manager.submit(request, inventory=inventory), task_id)
        inventory["items"].clear()
        self.finish(task_id)
        record = self.manager.get(task_id)
        self.assertEqual(record.status, TaskStatus.PARTIAL, record.error)
        self.assertEqual(record.result_data["stats"], {"total": 3, "processed": 3, "succeeded": 1, "failed": 1, "skipped": 1, "pending": 0})
        self.assertTrue(record.result_data["current_file"])
        retried = self.manager.retry_failed(task_id)
        retry = self.manager.get(retried)
        self.assertEqual(retry.retry_of, task_id)
        self.assertEqual(retry.request.parameters["parent_revision"], task_id)
        items = json.loads(Path(retry.request.inputs["items_path"]).read_text(encoding="utf-8"))["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(Path(items[0]["path"]).name, "2.wav")
        self.manager.cancel(retried)
        override = self.manager.retry_failed(task_id, {"language": "ja", "compute_type": "float32", "device": "cpu"})
        self.assertEqual(self.manager.get(override).request.parameters["compute_type"], "float32")
        self.assertEqual(self.manager.get(override).request.speaker_id, record.request.speaker_id)
        self.assertNotIn("compute_type", record.request.parameters)
        self.manager.cancel(override)
        with self.assertRaises(TaskManagerError):
            self.manager.retry_failed(task_id, {"speaker_id": "other"})

    def test_asr_remains_executable_when_historical_selected_version_is_retired(self):
        request, inventory = self.asr_request("success")
        request = replace(request, gsv_version="v2Pro")
        task_id = self.manager.submit(request, inventory=inventory)
        self.finish(task_id)
        record = self.manager.get(task_id)
        self.assertEqual(record.status, TaskStatus.SUCCEEDED, record.error)
        self.assertEqual(record.request.gsv_version, "v2Pro")
        self.assertEqual(record.request.kind, TaskKind.ASR)
        self.assertEqual(record.result_data["stats"]["succeeded"], 2)

    def test_asr_late_cancel_invalidates_manifest_after_job_stops(self):
        request, inventory = self.asr_request("asr_hold")
        task_id = self.manager.submit(request, inventory=inventory)
        self.wait_for(lambda: self.manager.get(task_id).result_data.get("validated"))
        self.manager.cancel(task_id)
        self.finish(task_id)
        record = self.manager.get(task_id)
        metadata = json.loads(Path(record.result_data["metadata_path"]).read_text(encoding="utf-8"))
        self.assertEqual(record.status, TaskStatus.CANCELLED)
        self.assertFalse(metadata["validated"])
        self.assertEqual(metadata["outcome"], "cancelled")
        self.assertEqual(metadata["stats"]["succeeded"], 2)
        self.assertTrue(Path(record.result_data["list_path"]).exists())

    def test_formatting_snapshots_list_without_mutating_original(self):
        source = self.root / "original.list"
        source.write_text("frozen annotation", encoding="utf-8")
        request = self.request()
        request.inputs["list_path"] = str(source)
        task_id = self.manager.submit(request)
        record = self.manager.get(task_id)
        source.write_text("later user edit", encoding="utf-8")
        self.assertEqual(Path(record.request.inputs["list_path"]).read_text(encoding="utf-8"), "frozen annotation")
        self.assertEqual(source.read_text(encoding="utf-8"), "later user edit")
        self.assertEqual(record.request.inputs["source_list_path"], str(source))
        self.manager.cancel(task_id)

    def checkpoint_request(self, mode="checkpoint_hold"):
        self.worker.write_text(INFERENCE_CHECKPOINT_WORKER, encoding="utf-8")
        request = self.request(mode, kind=TaskKind.INFERENCE)
        reference = self.root / "ref.wav"
        reference.write_bytes(b"reference snapshot fixture")
        request.inputs["ref_audio_path"] = str(reference)
        request.parameters.update(items=[{"item_id": str(i), "index": i, "text": "冻结文本" + str(i)} for i in range(1, 4)],
                                  package_root=str(Path(__file__).resolve().parents[1]),
                                  air_context={"project_id": request.project_id, "language": "zh", "rows": {"1": {"trigger": "radar_lock", "revision": 4}}})
        for item in request.parameters["items"]:
            item.update(filename=item["item_id"] + ".wav", text_revision=4, prior_audio_id="old_" + item["item_id"], language="zh")
        request.parameters["air_voicepack"] = {"language": "zh", "items": json.loads(json.dumps(request.parameters["items"]))}
        return request

    def test_inference_cancel_retains_success_and_pending_retry_freezes_context(self):
        request = self.checkpoint_request()
        task_id = self.manager.submit(request)
        self.wait_for(lambda: self.manager.get(task_id).result_data.get("stats", {}).get("succeeded") == 1)
        request.parameters["air_context"]["language"] = "ja"
        self.manager.cancel(task_id)
        self.finish(task_id)
        record = self.manager.get(task_id)
        self.assertEqual(record.status, TaskStatus.CANCELLED, record.error)
        self.assertEqual(record.result_data["stats"]["pending"], 2)
        self.assertEqual([row["item_id"] for row in self.manager.inference_success_items(task_id)], ["1"])
        self.assertFalse(record.result_data["verified_synthesis"])
        checkpoint = json.loads((record.task_dir / "inference_checkpoint.json").read_text(encoding="utf-8"))
        persisted = json.loads(record.state_path.read_text(encoding="utf-8"))["result_data"]
        for saved in (checkpoint, persisted):
            self.assertEqual(saved["checkpoint_protocol"], 1)
            self.assertEqual(saved["outcome"], "cancelled")
            self.assertTrue(saved["items"][0]["validated"])
            self.assertEqual(saved["items"][0]["task_id"], task_id)
            self.assertEqual(saved["stats"]["pending"], 2)
        retry_id = self.manager.retry_failed_inference(task_id)
        retried = self.manager.get(retry_id)
        self.assertNotEqual(retry_id, task_id)
        self.assertEqual([row["item_id"] for row in retried.request.parameters["items"]], ["2", "3"])
        self.assertEqual(retried.request.parameters["air_context"]["language"], "zh")
        self.assertEqual(retried.request.parameters["air_voicepack"], record.request.parameters["air_voicepack"])
        self.assertEqual(retried.request.parameters["air_context"], record.request.parameters["air_context"])
        for item in retried.request.parameters["items"]:
            self.assertEqual(item["text_revision"], 4)
            self.assertEqual(item["prior_audio_id"], "old_" + item["item_id"])
            self.assertEqual(item["filename"], item["item_id"] + ".wav")
        self.manager.cancel(retry_id)
        state = json.loads(record.state_path.read_text(encoding="utf-8"))
        state["status"] = "running"
        record.state_path.write_text(json.dumps(state), encoding="utf-8")
        restarted = self.make_manager()
        self.assertEqual(restarted.get(task_id).status, TaskStatus.INTERRUPTED)
        self.assertEqual(len(restarted.inference_success_items(task_id)), 1)
        self.assertFalse(restarted.has_active())
        restarted.dispose()

    def test_inference_system_pause_keeps_success_and_retries_failed_plus_pending(self):
        task_id = self.manager.submit(self.checkpoint_request("checkpoint_pause"))
        self.finish(task_id)
        record = self.manager.get(task_id)
        self.assertEqual(record.status, TaskStatus.PAUSED, record.error)
        self.assertIn("out of memory", record.result_data["pause_reason"])
        self.assertEqual([row["status"] for row in record.result_data["items"]], ["succeeded", "failed", "pending"])
        self.assertEqual(len(self.manager.inference_success_items(task_id)), 1)
        retry_id = self.manager.retry_failed_inference(task_id, include_pending=False)
        self.assertEqual([row["item_id"] for row in self.manager.get(retry_id).request.parameters["items"]], ["2"])
        self.manager.cancel(retry_id)
        retry_id = self.manager.retry_failed_inference(task_id)
        self.assertEqual([row["item_id"] for row in self.manager.get(retry_id).request.parameters["items"]], ["2", "3"])
        self.finish(retry_id)
        retried = self.manager.get(retry_id)
        self.assertEqual(retried.status, TaskStatus.SUCCEEDED, retried.error)
        self.assertEqual([item["item_id"] for item in self.manager.inference_success_items(retry_id)], ["2", "3"])
        self.assertEqual([item["item_id"] for item in self.manager.inference_success_items(task_id)], ["1"])

    def test_inference_normal_exit_does_not_validate_pending_as_complete(self):
        task_id = self.manager.submit(self.checkpoint_request("checkpoint_incomplete"))
        self.finish(task_id)
        record = self.manager.get(task_id)
        self.assertEqual(record.status, TaskStatus.FAILED)
        self.assertIn("推理逐项状态无效", record.error)
        self.assertFalse(record.result_data["validated"])
        self.assertFalse(record.result_data["verified_synthesis"])
        self.assertEqual(record.outputs, [])
        self.assertEqual(self.manager.inference_success_items(task_id), [])

    def test_inference_device_pause_preserves_first_error_and_frozen_retry(self):
        for mode in ("device_pause", "device_pause_no_event"):
            with self.subTest(mode=mode):
                request = self.checkpoint_request(mode)
                task_id = self.manager.submit(request)
                self.finish(task_id)
                record = self.manager.get(task_id)
                self.assertEqual(record.status, TaskStatus.PAUSED)
                self.assertEqual(record.error, "常驻 CUDA 运行时实际 UUID 与所选显卡不一致")
                self.assertEqual(record.stage, "device_probe")
                self.assertFalse(record.result_data["verified_synthesis"])
                self.assertEqual(record.result_data["stats"]["pending"], 3)
                self.assertEqual(record.result_data["stats"]["succeeded"], 0)
                self.assertEqual(self.manager.inference_success_items(task_id), [])
                self.assertEqual(record.outputs, [])
                request.parameters["items"][0]["text"] = "编辑后的文字"
                Path(request.inputs["ref_audio_path"]).write_bytes(b"edited after the failed request")
                retry_id = self.manager.retry_failed_inference(task_id)
                self.assertNotEqual(retry_id, task_id)
                self.finish(retry_id)
                retry = self.manager.get(retry_id)
                self.assertEqual(retry.retry_of, task_id)
                self.assertEqual(retry.request.parameters["items"], record.request.parameters["items"])
                self.assertEqual(retry.request.inputs["ref_audio_sha256"], record.request.inputs["ref_audio_sha256"])
                reopened = self.make_manager()
                try:
                    for identifier in (task_id, retry_id):
                        saved = reopened.get(identifier)
                        self.assertEqual(saved.status, TaskStatus.PAUSED)
                        self.assertEqual((saved.error, saved.stage), (record.error, "device_probe"))
                        self.assertEqual(saved.result_data["stats"]["pending"], 3)
                finally:
                    reopened.dispose()

    def test_inference_blank_only_retry_is_failed_and_not_device_pause(self):
        request = self.checkpoint_request("checkpoint_input_failure")
        request.parameters["items"] = [{"item_id": "blank", "index": 2, "text": "", "filename": "blank.wav"}]
        task_id = self.manager.submit(request)
        self.finish(task_id)
        record = self.manager.get(task_id)
        self.assertEqual(record.status, TaskStatus.FAILED, record.error)
        self.assertEqual(record.result_data["outcome"], "failed")
        self.assertEqual(record.result_data["error_category"], "input")
        self.assertEqual(record.result_data["stats"]["failed"], 1)
        self.assertEqual(record.result_data["stats"]["pending"], 0)
        self.assertNotIn("pause_reason", record.result_data)
        self.assertIn("合成文本不能为空", record.error)
        self.assertEqual(self.manager.inference_success_items(task_id), [])
        retry_id = self.manager.retry_failed_inference(task_id)
        self.assertEqual(self.manager.get(retry_id).request.parameters["items"], request.parameters["items"])
        self.manager.cancel(retry_id)

    def test_inference_auxiliary_references_and_random_seed_are_frozen(self):
        request = self.checkpoint_request()
        reference = self.root / "中文 空格参考.wav"
        reference.write_bytes(b"primary audio fixture")
        auxiliary = self.root / "辅助 音频.wav"
        auxiliary.write_bytes(b"auxiliary audio fixture")
        request.inputs["ref_audio_path"] = str(reference)
        request.parameters.update(aux_ref_audio_paths=[str(auxiliary)], seed=-1)
        task_id = self.manager.submit(request)
        self.assertEqual(self.manager.submit(request), task_id)
        self.wait_for(lambda: self.manager.get(task_id).request.inputs.get("ref_audio_sha256"))
        frozen = self.manager.get(task_id).request
        self.assertNotEqual(frozen.parameters["seed"], -1)
        reference.write_bytes(b"changed primary")
        auxiliary.write_bytes(b"changed auxiliary")
        self.assertEqual(Path(frozen.inputs["ref_audio_path"]).read_bytes(), b"primary audio fixture")
        self.assertEqual(Path(frozen.parameters["aux_ref_audio_paths"][0]).read_bytes(), b"auxiliary audio fixture")
        self.assertTrue(frozen.inputs["aux_ref_audio_hashes"][0]["sha256"])
        self.manager.cancel(task_id)


if __name__ == "__main__":
    unittest.main()
