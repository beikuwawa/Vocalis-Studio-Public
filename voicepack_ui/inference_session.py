"""QProcess session lifecycle owned by the existing serial TaskManager."""
from __future__ import annotations


import codecs
import copy
import json
import os
import time
import uuid
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

from voicepack_backend.gsv_task_contract import TaskStatus
from voicepack_backend.win_job import WindowsJob
from voicepack_backend.project_store import _atomic_json_write


def one_shot_only(request):
    """该请求是否只允许一次性 QProcess（不进常驻推理会话）。

    CPUFast 一期只有 one-shot 路径：没有常驻会话身份/复用证明，也不该为一次
    推理任务留一个常驻 venv 进程占内存。
    """
    from voicepack_backend.bundles import CPUFAST_BUNDLE
    return (request.get("backend_bundle_id") == CPUFAST_BUNDLE
            and not request.get("inputs", {}).get("local_gsv_source"))


def session_route(request, runtime_python=None, resident_device=None):
    """Cheap route identity; worker confirms actual physical device and models."""
    from voicepack_backend.bundles import request_bundle, request_runtime_identity, snapshot_identity
    from voicepack_backend.devices import resident_device_matches, selection_from_request
    from voicepack_backend.resident_inference import adapter_fingerprint, local_adapter_fingerprint
    from voicepack_backend.storage import object_hash
    bundle = request_bundle(request)
    python = Path(runtime_python or bundle.runtime_python).resolve()
    stat = python.stat()
    parameters = request.get("parameters", {})
    selection = selection_from_request(request)
    if resident_device_matches(selection, resident_device):
        selection = resident_device["requested"]
    data = dict(project_id=request["project_id"], speaker_id=request["speaker_id"],
                bundle=snapshot_identity(bundle), python=str(python),
                python_stat=[stat.st_size, stat.st_mtime_ns],
                adapters=(local_adapter_fingerprint() if bundle.local_source is not None else adapter_fingerprint()),
                version=request["gsv_version"], device=selection,
                precision=parameters.get("is_half", True),
                graph=parameters.get("use_cuda_graph", False),
                flash=parameters.get("use_flash_attention", False))
    data["runtime_profile"] = request_runtime_identity(request, bundle)
    if bundle.local_source is not None:
        data.pop("speaker_id")
        # 同一个本地根可提供不同架构，版本属于会话身份。
        data["source_root"] = str(bundle.source_root.resolve())
    return object_hash(data), bundle, python


class InferenceSession(QObject):
    """One engine, one Job, and one in-flight command; not another task queue."""
    changed = Signal(dict)

    def __init__(self, manager):
        super().__init__(manager)
        self.manager = manager
        self.process = None
        self.job = None
        self.session_id = ""
        self.generation = 0
        self.route = ""
        self.directory = None
        self.request_id = ""
        self.command = None
        self.release_after_task = None
        self._request_context = {}
        self.pending_warm = None
        self.visible_owners = set()
        self.suppressed = False
        self.state = {"state": "stopped", "message": '未预热'}
        self._buffer = ""
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._stderr_decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._started = 0.0
        self._exit = None
        self._after_exit = None
        self._diag = None
        self._idle_release = QTimer(self)
        self._idle_release.setSingleShot(True)
        self._idle_release.setInterval(300_000)
        self._idle_release.timeout.connect(lambda: self.stop('离开制作页后空闲5分钟'))
        self._exit_poll = QTimer(self)
        self._exit_poll.setInterval(75)
        self._exit_poll.timeout.connect(self._check_exit)
        self._shutdown_deadline = QTimer(self)
        self._shutdown_deadline.setSingleShot(True)
        self._shutdown_deadline.timeout.connect(self.terminate)

    @property
    def live(self):
        return self.process is not None

    @property
    def busy(self):
        return bool(self.command) or self.state.get("state") == "closing"

    def _state(self, state, message="", **extra):
        self.state = dict(self.state, **extra)
        self.state.update(state=state, message=message,
            live=self.live, busy=bool(self.command) or state == "closing",
            request_context=copy.deepcopy(self._request_context) if self.command else {},
            session_id=self.session_id, session_generation=self.generation,
            task_id=(self.command or {}).get("task_id", ""),
            warmup=(self.command or {}).get("command") == "warmup",
            pid=int(self.process.processId()) if self.process else None,
            elapsed_seconds=time.monotonic() - self._started if self._started else 0.0)
        self.changed.emit(copy.deepcopy(self.state))
        self._retention()

    def _retention(self):
        if self.live and not self.busy and not self.visible_owners:
            if not self._idle_release.isActive():
                self._idle_release.start()
        else:
            self._idle_release.stop()

    def visible(self, owner, value):
        if value:
            was_visible = owner in self.visible_owners
            self.visible_owners.add(owner)
            if not was_visible:
                self.suppressed = False
        else:
            self.visible_owners.discard(owner)
            if self.pending_warm and self.pending_warm.get("owner") == owner:
                # A warm request waiting behind a real job belongs to its page.
                # Leaving that page must not start a new GPU session later.
                self.pending_warm = None
        self._retention()

    def invalidate_speaker(self, project_id, speaker_id, version):
        def matches(data):
            return (data.get("project_id"), data.get("speaker_id"), data.get("gsv_version")) == (
                project_id, speaker_id, version)
        if self.pending_warm and matches(self.pending_warm["data"]):
            self.pending_warm = None
        if self.live and matches(self._request_context):
            if self.manager._resident_active:
                self.release_after_task = self.manager._active_id
            else:
                self.stop("说话人的模型版本已更改")

    def enqueue_warm(self, request, owner):
        if self.suppressed or self.manager._shutting_down or one_shot_only(request.to_dict()):
            return False
        # Warm requests are diagnostics, never TaskRecords or generated audio.
        data = copy.deepcopy(request.to_dict())
        from voicepack_backend.relocation import normalize_request
        from voicepack_backend.tool_paths import get_tool_paths
        data = normalize_request(data, self.manager.gsv_root or get_tool_paths().gsv_root)
        route, _, _ = session_route(data, self.manager.runtime_python, self.state.get("resolved_device"))
        from voicepack_backend.storage import object_hash
        identity = object_hash(dict(route=route, inputs=data["inputs"],
            prompt=data["parameters"].get("prompt_text"),
            prompt_lang=data["parameters"].get("prompt_lang"),
            text_lang=data["parameters"].get("text_lang"),
            auxiliary=data["parameters"].get("aux_ref_audio_paths", [])))
        # This UI identity contains paths, not content hashes. A new visible
        # page request must let the worker freeze/check current bytes even
        # when a previous prewarm used the same paths. The engine itself can
        # reuse verified models and reference features by content identity.
        if self.command and self.command.get("warm_identity") == identity:
            return True
        self.pending_warm = dict(data=data, route=route, owner=owner, warm_identity=identity)
        self.manager._pump_timer.start(0)
        return True

    def warm_if_idle(self):
        if not self.pending_warm or self.busy or self.suppressed:
            return
        warm = self.pending_warm
        route, bundle, python = session_route(warm["data"], self.manager.runtime_python,
                                             self.state.get("resolved_device") if self.live else None)
        if self.live and self.route != route:
            self.stop('预热配置变化，重建会话')
            return
        if not self.live:
            self._create(route, bundle, python, warm["data"])
        self.pending_warm = None
        request_id = uuid.uuid4().hex
        directory = self.directory / "warmups" / request_id
        directory.mkdir(parents=True)
        data = warm["data"]
        self._request_context = copy.deepcopy(data)
        data.update(task_id="", purpose="warmup")
        # The manager's thread-pool preparation shares this immutable input
        # with generated tasks; no second warmup copy is needed.
        path = directory / "request.json"
        _atomic_json_write(path, data)
        self.command = dict(command="warmup", request_id=request_id, request_path=str(path),
                            warm_identity=warm["warm_identity"], owner=warm["owner"])
        self.request_id = request_id
        self._state("warming", '正在预热模型、语言前端和参考', phase="initialization")
        if self.process.state() == QProcess.ProcessState.Running:
            self._send(self.command)

    def can_execute(self, request):
        if one_shot_only(request):
            # 不可达：TaskManager._launch 已把 CPUFast 请求排除在常驻会话之外。
            # 真走到这里说明路由被改坏，必须硬失败而不是悄悄建会话。
            raise RuntimeError("CPUFast只允许一次性推理进程，不能建立常驻会话")
        if self.busy:
            return False
        route, bundle, python = session_route(request, self.manager.runtime_python,
                                             self.state.get("resolved_device") if self.live else None)
        if self.live and route != self.route:
            self.stop('后端、设备或架构变化，重建会话')
            return False
        if not self.live:
            self._create(route, bundle, python, request)
        return True

    def execute(self, record):
        self.suppressed = False
        self._request_context = copy.deepcopy(record.request.to_dict(record.task_id))
        self.request_id = uuid.uuid4().hex
        self.command = dict(command="execute", request_id=self.request_id,
                            request_path=str(record.request_path), task_id=record.task_id)
        record.pid = int(self.process.processId()) or None
        self._state("running", '正在执行单条生成', phase="request")
        if self.process.state() == QProcess.ProcessState.Running:
            self._send(self.command)

    def _create(self, route, bundle, python, request):
        self.generation += 1
        self.session_id = uuid.uuid4().hex
        self.route = route
        self.directory = self.manager.catalog_dir / "resident_sessions" / self.session_id
        self.directory.mkdir(parents=True)
        self._diag = (self.directory / "events.jsonl").open("a", encoding="utf-8")
        config = self.directory / "session.json"
        provider = self.manager.device_inventory_provider
        from voicepack_backend.devices import selection_from_request
        inventory = provider(bundle, selection_from_request(request)) if provider else None
        _atomic_json_write(config, dict(session_id=self.session_id,
            session_generation=self.generation, session_dir=str(self.directory), route_identity=route,
            managed_device_inventory=inventory))
        self._started = time.monotonic()
        # Old engine evidence and warm identity belong to the departed Job.
        self.state = {}
        self._exit = None
        self._buffer = ""
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._stderr_decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.job = WindowsJob()
        process = QProcess(self)
        self.process = process
        process.setProgram(str(python))
        mode = "utf8=0" if bundle.local_source is not None else "utf8"
        arguments = ["-I", "-B", "-X", mode, "-u"]
        # -I ignores PYTHONPROFILEIMPORTTIME; the existing startup timing switch
        # needs an explicit interpreter flag for this worker's import evidence.
        if os.environ.get("VOCALIS_START_TIMING") == "1":
            arguments += ["-X", "importtime"]
        process.setArguments(arguments + [str(self.manager.worker_path.resolve()), "--session", str(config)])
        process.setWorkingDirectory(str(self.directory))
        from voicepack_backend.application_paths import get_app_paths
        env = QProcessEnvironment()
        for name, value in get_app_paths().child_environment().items():
            env.insert(name, value)
        env.insert("VOICEWT_INHERITED_CUDA_MASK", env.value("CUDA_VISIBLE_DEVICES"))
        env.remove("CUDA_VISIBLE_DEVICES")
        env.remove("_CUDA_VISIBLE_DEVICES")
        from voicepack_backend.portable_runtime import runtime_path
        env.insert("PATH", runtime_path(bundle.source_root, env.value("PATH"), local_source=bundle.local_source))
        env.insert("PYTHONIOENCODING", "utf-8")
        env.insert("TEMP", str(self.directory))
        env.insert("TMP", str(self.directory))
        process.setProcessEnvironment(env)
        process.started.connect(self._on_started)
        process.readyReadStandardOutput.connect(self._stdout)
        process.readyReadStandardError.connect(self._stderr)
        process.finished.connect(self._on_finished)
        process.errorOccurred.connect(self._process_error)
        process.start()

    def _send(self, command):
        payload = dict(command, session_id=self.session_id, session_generation=self.generation)
        self.process.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))

    def _on_started(self):
        try:
            self.job.assign(int(self.process.processId()))
            if self.state.get("state") == "closing":
                self.terminate()
                return
            self._send({"command": "start"})
            if self.command:
                self._send(self.command)
            if self.manager._active_id:
                record = self.manager.get(self.manager._active_id)
                record.pid = int(self.process.processId())
                self.manager._persist_safe(record)
                if record.status == TaskStatus.CANCELLING:
                    self.cancel()
        except OSError as exc:
            self._state("failed", str(exc))
            self.terminate()

    def _diagnostic(self, payload):
        if self._diag:
            self._diag.write(json.dumps(dict(time=time.time(), payload=payload), ensure_ascii=False) + "\n")
            self._diag.flush()

    def _stdout(self):
        raw = bytes(self.process.readAllStandardOutput())
        self._buffer += self._decoder.decode(raw)
        self._drain()

    def _drain(self):
        for _ in range(128):
            if "\n" not in self._buffer:
                break
            line, self._buffer = self._buffer.split("\n", 1)
            self._line(line.rstrip("\r"))
        if "\n" in self._buffer:
            QTimer.singleShot(0, self._drain)

    def _line(self, line):
        if not line:
            return
        try:
            payload = json.loads(line)
        except ValueError:
            payload = {"native_log": line}
        self._diagnostic(payload)
        if "native_log" in payload:
            # A native library's unframed output cannot prove task ownership.
            # Keep it in session diagnostics rather than attributing it by time.
            return
        if (payload.get("session_id") != self.session_id or
                payload.get("session_generation") != self.generation):
            return
        if payload.get("request_id") and payload["request_id"] != self.request_id:
            return
        if payload.get("kind") == "session_state":
            data = dict(payload.get("data") or {})
            state = data.pop("state", payload.get("state", "warming"))
            if self.state.get("state") == "closing" and state != "closing":
                # A late warm/ready event cannot revive a Job being released.
                return
            self._state(state, payload.get("message", data.pop("message", "")),
                        progress=payload.get("progress"), **data)
            if state in ("failed", "error", "unhealthy"):
                if self.manager._active_id and self.manager._resident_active:
                    self.manager.get(self.manager._active_id).error = payload.get("message", '会话初始化失败')
                    self.manager._error_seen = True
                self.stop(payload.get("message", '会话初始化失败'))
            return
        if payload.get("kind") == "request_done":
            if not self.command:
                return
            data = payload.get("data") or {}
            if not data.get("cleanup_complete"):
                self.stop('请求未确认清理完成')
                return
            if self.command["command"] == "warmup":
                # Prewarm has no TaskRecord. Its ready phase is informative;
                # only this explicit cleanup acknowledgement releases the queue.
                if not data.get("warmup"):
                    return
                identity = self.command["warm_identity"]
                self.command = None
                if self.state.get("state") != "closing":
                    if data.get("healthy") and data.get("outcome") == "ready":
                        self._state("ready", '预热完成', phase="ready", warm_identity=identity,
                                    verified_context=copy.deepcopy(self._request_context))
                        self.manager._pump_timer.start(0)
                    else:
                        self.stop(data.get("error") or '预热失败，释放会话')
                return
            if self.command.get("task_id") != self.manager._active_id:
                return
            task_id = self.command["task_id"]
            self.command = None
            if data.get("healthy") is True:
                # A request may have switched the complete model pair or
                # reference. Publish its actual engine evidence, not the old
                # prewarm snapshot. The request's private paths cannot prove
                # a later page's source-path warm identity is still current.
                evidence = {key: copy.deepcopy(data[key]) for key in (
                    "engine_id", "engine_generation", "model_generation", "inference_pid",
                    "reference_cache_hit", "reference_cache_key", "model_pair_key", "model_reused", "resolved_device", "device_aliases",
                    "initialization_counts", "timings", "memory", "session_identity",
                    "adapter_version", "hook_count", "healthy") if key in data}
                verified = self._request_context
                if data.get("outcome") in ("cancelled", "failed"):
                    # The request may have ended before its reference was prepared.
                    same_cache = (data.get("reference_cache_key") and
                                  data["reference_cache_key"] == self.state.get("reference_cache_key"))
                    verified = self.state.get("verified_context", {}) if same_cache else {}
                self._state("ready", '推理会话就绪', phase="ready", warm_identity=None,
                            verified_context=copy.deepcopy(verified), **evidence)
                self.manager._resident_done(task_id, 0)
            else:
                self._after_exit = (task_id, 1)
                self.stop('推理对象不健康，清理后重建')
            return
        if payload.get("task_id") == self.manager._active_id and self.manager._active_id:
            if self.manager._streams:
                try:
                    self.manager._streams["stdout"].write((line + "\n").encode("utf-8"))
                    if (payload.get("kind") == "log" and
                            (payload.get("data") or {}).get("stream") == "stderr"):
                        self.manager._streams["stderr"].write((payload.get("message", "") + "\n").encode("utf-8"))
                except OSError as exc:
                    self.manager._storage_failure(exc)
            self.manager._handle_line(line)

    def _stderr(self):
        raw = bytes(self.process.readAllStandardError())
        text = self._stderr_decoder.decode(raw)
        self._diagnostic({"stderr": text})

    def _process_error(self, error):
        self._diagnostic({"process_error": self.process.errorString()})
        if error == QProcess.ProcessError.FailedToStart:
            self._exit = (1, QProcess.ExitStatus.CrashExit)
            self._exit_poll.start()

    def _on_finished(self, code, status):
        self._stdout()
        self._stderr()
        self._exit = (code, status)
        self._buffer += self._decoder.decode(b"", final=True)
        if self._buffer and "\n" not in self._buffer:
            line, self._buffer = self._buffer, ""
            self._line(line)
        self._exit_poll.start()

    def _check_exit(self):
        if self._exit is None or "\n" in self._buffer:
            return
        try:
            if self.job and self.job.active_processes():
                self.terminate()
                return
        except OSError as exc:
            self._diagnostic({"job_error": str(exc)})
            self.terminate()
            return
        self._exit_poll.stop()
        self._shutdown_deadline.stop()
        completion = self._after_exit
        self._after_exit = None
        self.release_after_task = None
        if completion is None and self.manager._active_id and self.manager._resident_active:
            completion = (self.manager._active_id, self._exit[0] or 1)
        self.command = None
        if self.job:
            self.job.close()
        self.job = None
        process, self.process = self.process, None
        process.deleteLater()
        if self._diag:
            self._diag.close()
        self._diag = None
        self._state("stopped", '会话已释放', phase="released", verified_context={},
                    released_context=copy.deepcopy(self._request_context))
        if completion:
            self.manager._resident_done(*completion)
        self.manager._pump_timer.start(0)
        self.manager._emit_idle_if_needed()

    def stop(self, reason='释放推理会话', *, explicit=False):
        if explicit:
            self.suppressed = True
            self.pending_warm = None
        if not self.live:
            self._state("stopped", reason)
            return True
        if self.state.get("state") == "closing":
            return True
        self._state("closing", reason, phase="cleanup")
        self._send({"command": "shutdown"})
        self._shutdown_deadline.start(self.manager.cancel_grace_ms)
        return True

    def cancel(self):
        if self.live and self.process.state() == QProcess.ProcessState.Running:
            self._send({"command": "cancel", "request_id": self.request_id})

    def terminate(self):
        if self.job:
            self.job.terminate()
        if self.process and self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.kill()

    def dispose(self):
        self._idle_release.stop()
        self._shutdown_deadline.stop()
        self._exit_poll.stop()
        if self.job:
            self.job.close()
            self.job = None
        process = self.process
        self.process = None
        if process is not None:
            for channel in (process.started, process.readyReadStandardOutput,
                            process.readyReadStandardError, process.finished,
                            process.errorOccurred):
                channel.disconnect()
            if process.state() != QProcess.ProcessState.NotRunning:
                process.kill()
            process.deleteLater()
        if self._diag:
            self._diag.close()
            self._diag = None
