"""Existing Worker protocol extended to a single non-HTTP inference session.

The QProcess assigned to WindowsJob itself holds TTS. No inference.py child is
started. Non-inference tasks and the diagnostic one-shot path are unchanged.
"""
from voicepack_backend.project_paths import speaker_path, generated_root, processing_path, audio_path, lyrics_directory
import copy
import io
import json
import os
import queue
import sys
import threading
import time
import traceback
from pathlib import Path

from .storage import contained_path, read_json, write_json, utc_now
from .worker import Worker, Cancelled
from .inference import InferenceInputError, execute_inference, preflight_inference, publish_pair
from .resident_inference import InferenceEngine, SessionRebuildRequired
from .resident_environment import ResidentEnvironment
from .overlay import make_overlay
from .devices import execution_environment, resident_device_aliases, resident_device_matches, selection_from_request
from .configuration import task_precision
from .portable_runtime import install_dll_directories, isolate_source_imports, runtime_locations
from .relocation import validate_request_relocation
from .runtime_diagnostics import recording, enabled, timed, span, current


class NativeLog(io.TextIOBase):
    """Native prints remain JSON logs; the protocol uses the original stdout."""
    def __init__(self, host, stream):
        self.host, self.stream, self.pending = host, stream, ""

    @property
    def encoding(self):
        return "utf-8"

    def writable(self):
        return True

    def isatty(self):
        return False

    def write(self, text):
        if not text:
            return 0
        self.pending += str(text).replace("\r", "\n")
        while "\n" in self.pending:
            line, self.pending = self.pending.split("\n", 1)
            if line.strip():
                self.host.native_log(line, self.stream)
        if len(self.pending) > 16384:
            self.host.native_log(self.pending, self.stream)
            self.pending = ""
        return len(text)

    def flush(self):
        if self.pending.strip():
            self.host.native_log(self.pending, self.stream)
        self.pending = ""


class SessionHost:
    def __init__(self, config_path):
        self.config_path = Path(config_path).resolve()
        self.config = read_json(self.config_path)
        self.directory = Path(self.config.get("session_dir", self.config_path.parent)).resolve()
        contained_path(self.directory, self.config_path)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.session_id = self.config["session_id"]
        self.generation = self.config["session_generation"]
        self.commands = queue.Queue()
        self.cancelled = threading.Event()
        self.request_cancellations = {}
        self.shutdown_requested = threading.Event()
        self.protocol_stream = sys.stdout
        self.print_lock = threading.RLock()
        self.context = None
        self.request_id = ""
        self.warmup = False
        self.engine = None
        self.device = None
        self.runtime = None
        self.overlay = None
        self.environment_identity = None
        from .inference_references import VerifiedReferences
        self.reference_cache = VerifiedReferences()
        self.started = time.monotonic()
        self.operation_started = self.started
        self.last_state = "starting"
        self.log_handle = (self.directory / "session.log").open("a", encoding="utf-8")
        self.events_handle = (self.directory / "session_events.jsonl").open("a", encoding="utf-8")

    def emit(self, kind, message="", fraction=None, data=None, task_id=None, stage="session"):
        detail = dict(data or {})
        detail.update(session_id=self.session_id, session_generation=self.generation, request_id=self.request_id,
                      pid=os.getpid(), elapsed_seconds=time.monotonic() - self.operation_started)
        event = {"protocol_version": 1, "session_protocol": 1, "kind": kind, "task_id": task_id or "",
                 "session_id": self.session_id, "session_generation": self.generation,
                 "request_id": self.request_id, "stage": stage, "message": message,
                 "progress": fraction, "data": detail}
        with self.print_lock:
            encoded = json.dumps(event, ensure_ascii=False, allow_nan=False)
            self.events_handle.write(encoded + "\n")
            self.events_handle.flush()
            print(encoded, file=self.protocol_stream, flush=True)

    def state(self, state, message, phase="session", **data):
        self.last_state = state
        self.emit("session_state", message, data=dict(data, state=state, phase=phase), stage=phase)

    def receive_command(self, payload):
        command = payload.get("command")
        if command == "eof":
            self.shutdown_requested.set()
            self.cancelled.set()
        elif command not in ("start", "status") and (payload.get("session_id") != self.session_id or payload.get("session_generation") != self.generation):
            self.emit("session_protocol_error", "拒绝不同会话代次的命令", data={"command": command})
            return
        elif command in ("shutdown", "close"):
            self.shutdown_requested.set()
            self.cancelled.set()
        elif command == "cancel":
            rid = payload.get("request_id")
            token = self.request_cancellations.get(rid)
            active_token = self.cancelled
            if token is None and self.context is not None and rid and rid == self.request_id:
                token = active_token
            if token is not None:
                token.set()
            else:
                self.emit("session_protocol_error", "忽略不属于当前请求的取消命令")
            return
        elif command in ("execute", "request", "warmup", "prewarm"):
            rid = payload.get("request_id")
            if not rid or rid in self.request_cancellations:
                self.emit("session_protocol_error", "推理请求缺少独立标识或已在队列中")
                return
            # The reader can receive cancel before the worker dequeues execute.
            self.request_cancellations[rid] = threading.Event()
        self.commands.put(payload)

    def native_log(self, text, stream="stdout"):
        with self.print_lock:
            self.log_handle.write("[%s] %s\n" % (stream, text))
            self.log_handle.flush()
        if self.context is not None and not self.warmup:
            self.context.log(text, stream)
        else:
            self.emit("session_log", text, data={"stream": stream})

    def progress(self, stage, message, fraction=None, **data):
        # Progress can run inside model loading, cache mutation or an error
        # handler. The execution loop checks cancellation at safe boundaries.
        if self.warmup:
            self.state("warming", message, stage, **data)
        else:
            self.context.stage = "inference_" + stage
            self.context.emit("progress", message, fraction, data)

    def _context(self, path, warmup):
        if warmup:
            contained_path(self.directory, path)
        context = Worker(path, warmup=warmup)
        (context.task_dir / "scratch").mkdir(parents=True, exist_ok=True)
        if context.request.get("kind") != "inference":
            raise ValueError("常驻会话只接受现有推理请求；其他任务沿用一次性Worker")
        context.cancelled = self.cancelled
        context.protocol_stream = self.protocol_stream
        context.log_handle = context.log_path.open("a", encoding="utf-8")
        def emit(kind, message="", progress=None, data=None):
            if warmup:
                if kind == "log":
                    self.emit("session_log", message, progress, data, stage=context.stage)
                else:
                    self.state("warming", message, context.stage, **dict(data or {}))
            else:
                self.emit(kind, message, progress, data, context.task_id, context.stage)
        context.emit = emit
        return context

    @timed("host.initialize")
    def _initialize(self, resolved):
        context = self.context
        local_source = resolved.get("local_gsv_source")
        if Path(sys.executable).resolve() != Path(resolved["runtime_python"]).resolve():
            raise ValueError("常驻解释器与请求冻结的运行环境不一致。")
        if self.device is None:
            if local_source:
                from .native_gsv_io import protect_gsv_root
                protect_gsv_root(resolved["gsv_root"])
            isolate_source_imports(local_source)
            self.initialized_this_operation = True
            self.state("warming", "检测会话计算设备", "device_probe")
            self.device = context.prepare_device(resolved, managed_inventory=self.config.get("managed_device_inventory"), resident=True)
            environment_started = time.monotonic()
            if local_source is None:
                self.overlay, _ = make_overlay(resolved["gsv_root"], self.directory,
                                              verified_source=resolved["verified_source"], request=context.request)
            inherited_numba_cache = os.environ.get("NUMBA_CACHE_DIR")
            env = context.environment(self.overlay or resolved["gsv_root"], resolved)
            # Keep compiler caches across sessions; other writable runtime state
            # stays private to the session, not its first task.
            scratch = self.directory / "scratch"
            scratch.mkdir(exist_ok=True)
            env.update(TEMP=str(scratch), TMP=str(scratch))
            for variable, name in (("HF_HOME", "huggingface"), ("TORCH_HOME", "torch"),
                                   ("MPLCONFIGDIR", "matplotlib"), ("TORCH_EXTENSIONS_DIR", "torch_extensions")):
                directory = self.directory / "cache" / name
                directory.mkdir(parents=True, exist_ok=True)
                env[variable] = str(directory)
            numba_cache = (Path(inherited_numba_cache) if inherited_numba_cache
                           else self.directory / "cache" / "numba")
            numba_cache.mkdir(parents=True, exist_ok=True)
            env["NUMBA_CACHE_DIR"] = str(numba_cache)
            os.environ.update(env)
            install_dll_directories(resolved["gsv_root"], local_source=local_source)
            environment_seconds = time.monotonic() - environment_started
            self.state("warming", "首次导入运行时并验证设备", "runtime_import")
            stamp = time.monotonic()
            self.runtime = context.runtime_probe(verify_precision=True)
            self.runtime["runtime_import_seconds"] = time.monotonic() - stamp
            self.runtime["resident_device_initialization"] = getattr(context, "_resident_device_timings", {})
            self.runtime["overlay_environment_seconds"] = environment_seconds
            write_json(self.directory / "runtime.json", self.runtime)
            self.device = context.resolved_device
            if local_source is not None:
                from .native_gsv_api import NativeApiSession
                self.engine = NativeApiSession({"native_api": True}, scratch)
            else:
                self.engine = InferenceEngine({"overlay": str(self.overlay)}, scratch)
        else:
            if not resident_device_matches(selection_from_request(context.request), self.device):
                raise SessionRebuildRequired("用户设备选择已变化，需要重新探测与建立会话")
            if task_precision(context.request, self.device)["effective_precision"] != self.device.get("effective_precision"):
                raise SessionRebuildRequired("用户请求精度已变化，需要重新建立会话")
            context.resolved_device = copy.deepcopy(self.device)
            selection = selection_from_request(context.request)
            if selection != self.device["requested"]:
                context.resolved_device["session_requested"] = self.device["requested"]
                context.resolved_device["requested"] = selection
        resolved["resolved_device"] = context.resolved_device
        resolved["device"] = self.device["logical_device"]
        resolved["is_half"] = self.device["mode"] == "cuda" and self.device.get("effective_precision") == "float16"
        os.environ.update(execution_environment(context.resolved_device))
        os.environ.update(VOICEWT_DEVICE_EVIDENCE_DIR=str(context.task_dir / "device_evidence"),
                          VOICEWT_TRAINING_TASK_ID=context.task_id)
        write_json(context.task_dir / "resolved_device.json", context.resolved_device)
        write_json(context.task_dir / "runtime.json", self.runtime)

    @timed("host.capture_environment")
    def _capture_environment(self, resolved):
        if resolved.get("local_gsv_source") is not None:
            write_json(self.directory / "native_api.json", self.engine.receipt)
            return
        first_capture = self.environment_identity is None
        if first_capture:
            self.environment_identity = ResidentEnvironment(Path(sys.executable).resolve().parent,
                resolved["gsv_root"], resolved["shared_root"], self.overlay,
                local_source=resolved.get("local_gsv_source"))
        stamp = time.monotonic()
        identity = (self.environment_identity.capture() if first_capture else
                    self.environment_identity.capture_new_loaded())
        self.engine.timings["environment_identity_seconds"] = time.monotonic() - stamp
        if first_capture:
            stamp = time.monotonic()
            self.runtime["runtime_locations"] = runtime_locations(resolved["gsv_root"],
                loaded_native_libraries=self.environment_identity.loaded_native_libraries,
                local_source=resolved.get("local_gsv_source"))
            self.runtime["runtime_locations_seconds"] = time.monotonic() - stamp
            self.engine.timings["runtime_locations_seconds"] = self.runtime["runtime_locations_seconds"]
            write_json(self.directory / "runtime.json", self.runtime)
            write_json(self.context.task_dir / "runtime.json", self.runtime)
        if identity is None:
            return
        self.engine.identity["environment"] = {key: identity[key] for key in
            ("fingerprint", "file_count", "language_resource_count", "verification")}
        write_json(self.directory / "environment_identity.json", identity)

    def operation(self, command):
        if not enabled():
            return self._operation(command)
        self._diagnostic_task_dir = None
        identity = {"session_id": self.session_id, "session_generation": self.generation,
                    "request_id": command.get("request_id", ""), "command": command.get("command"),
                    "pid": os.getpid()}
        with recording(identity) as measurement:
            try:
                with span("host.operation"):
                    return self._operation(command)
            finally:
                # Observations must never change request success/failure or queue cleanup.
                try:
                    if self._diagnostic_task_dir is not None:
                        destination = self._diagnostic_task_dir / "runtime_diagnostics.json"
                    else:
                        # Never create files next to an unvalidated command path.
                        destination = self.directory / "diagnostics" / (str(time.monotonic_ns()) + ".json")
                    write_json(destination, measurement.report())
                except Exception:
                    try:
                        self.native_log("runtime diagnostics write failed: " + traceback.format_exc(), "stderr")
                    except Exception:
                        pass

    @staticmethod
    def _verify_cold_model_files(resolved, check_cancel, diagnostics):
        if not diagnostics:
            return InferenceEngine.verify_cold_model_files(resolved, check_cancel), None
        # The measurement span stack is thread-local, not shared with CUDA init.
        with recording({"operation": "cold_model_verification"}) as sample:
            candidate = InferenceEngine.verify_cold_model_files(resolved, check_cancel)
        return candidate, sample.report()

    def _operation(self, command):
        self.request_id = command.get("request_id", "")
        self.operation_started = time.monotonic()
        self.cancelled = self.request_cancellations.get(self.request_id) or threading.Event()
        if self.shutdown_requested.is_set():
            self.cancelled.set()
        self.initialized_this_operation = False
        self.warmup = command["command"] in ("warmup", "prewarm")
        outcome = "failed"
        healthy = True
        error = ""
        context = None
        from contextlib import ExitStack
        from .project_access import project_write_scope
        lease = ExitStack()
        try:
            frozen = read_json(Path(command["request_path"]).resolve())
            measurement = current()
            if measurement is not None:
                measurement.identity.update(task_id=frozen.get("task_id"),
                    version=frozen.get("gsv_version"), interpreter=sys.executable)
            lease.enter_context(project_write_scope(frozen["project_path"]))
            self.context = context = self._context(Path(command["request_path"]).resolve(), self.warmup)
            context.check_cancel()
            if measurement is not None:
                self._diagnostic_task_dir = context.task_dir
            if self.environment_identity is not None:
                # Gate before preflight/acquire: already imported Python/ONNX
                # objects must not mask files removed or replaced on disk.
                self.environment_identity.verify()
            validate_request_relocation(context.request)
            check = preflight_inference(context.request, verify_hashes=True, warmup=self.warmup,
                                        verify_model_hashes=False, reference_cache=self.reference_cache)
            if not check["ok"]:
                if check.get("error_category") == "input":
                    raise InferenceInputError("\n".join(check["errors"]))
                raise ValueError("\n".join(check["errors"]))
            resolved = check["resolved"]
            cold_verified = None
            if self.warmup and self.device is None:
                from concurrent.futures import ThreadPoolExecutor
                # Verify the frozen model set while CUDA initializes; loading waits for both.
                with ThreadPoolExecutor(max_workers=1) as pool:
                    verification = pool.submit(self._verify_cold_model_files, copy.deepcopy(resolved),
                                               context.check_cancel, measurement is not None)
                    self._initialize(resolved)
                    cold_verified, cold_diagnostics = verification.result()
                if measurement is not None:
                    measurement.identity["cold_model_verification"] = cold_diagnostics
            else:
                self._initialize(resolved)
            context.check_cancel()
            if self.warmup:
                self.engine.acquire(resolved, context.request, self.progress, prepare_reference=True,
                                    cold_verified=cold_verified)
                context.check_cancel()
                self._capture_environment(resolved)
                outcome = "ready"
            else:
                context.emit("started", "常驻GSV会话已开始本次独立请求", data={"log_path": str(context.log_path), "resolved_device": context.resolved_device})
                from .project_paths import inference_output_directory
                output = inference_output_directory(context.request)
                spec = {"request": context.request, "output_dir": str(output),
                        "result_path": str(context.task_dir / "inference_result.json"),
                        "checkpoint_path": str(context.task_dir / "inference_checkpoint.json"), "resolved_device": context.resolved_device}
                if self.overlay is not None:
                    spec["overlay"] = str(self.overlay)
                else:
                    spec["native_api"] = str(Path(resolved["gsv_root"]) / "api_v2.py")
                write_json(context.task_dir / "inference_spec.json", spec)
                result = execute_inference(spec, engine_session=self.engine, progress_callback=self.progress,
                                           cancelled=self.cancelled.is_set, validated_inputs=resolved)
                self._capture_environment(resolved)
                if self.engine.healthy:
                    context.check_cancel()
                outcome = result.get("outcome", "succeeded")
                result["session_execution"] = self.engine.info()
                result["session_execution"].update(session_id=self.session_id, session_generation=self.generation,
                    request_id=self.request_id, request_elapsed_seconds=time.monotonic() - self.operation_started)
                result["session_execution"]["timings"]["runtime_import_seconds"] = self.runtime.get("runtime_import_seconds", 0.) if self.initialized_this_operation else 0.
                write_json(context.task_dir / "session_execution.json", result["session_execution"])
                if outcome == "succeeded" and result.get("verified_synthesis"):
                    publish_pair(context.request, result)
                write_json(context.task_dir / "inference_result.json", result)
                write_json(context.task_dir / "inference_checkpoint.json", result)
                write_json(result.get("manifest_path") or output / "manifest.json", result)
                write_json(context.task_dir / "result.json", result)
                context.emit("result", "本次真实推理结果已独立验证", 1., result)
                healthy = self.engine.healthy
        except BaseException as exc:
            error = str(exc)
            was_cancelled = isinstance(exc, Cancelled)
            outcome = "cancelled" if was_cancelled else "failed"
            healthy = ((was_cancelled and self.engine is None and self.device is None)
                       or (isinstance(exc, (Cancelled, InferenceInputError))
                           and self.engine is not None and self.engine.healthy))
            if not healthy and self.engine is not None:
                self.engine.healthy = False
                self.engine.reference_key = None
            if context is not None and not self.warmup:
                context.failure(exc, cancelled=was_cancelled)
            else:
                self.state("error", str(exc), "warmup_failure", error_type=type(exc).__name__)
            self.native_log(traceback.format_exc(), "stderr")
        finally:
            if self.engine is not None:
                self.engine.end_request()
            if context is not None and context.log_handle is not None:
                context.log_handle.flush()
                context.log_handle.close()
                context.log_handle = None
            information = self.engine.info() if self.engine is not None else {}
            if self.device:
                information["resolved_device"] = self.device
                information["device_aliases"] = resident_device_aliases(self.device)
            if information and self.runtime:
                information["timings"]["runtime_import_seconds"] = self.runtime.get("runtime_import_seconds", 0.) if self.initialized_this_operation else 0.
            self.context = None
            self.request_cancellations.pop(self.request_id, None)
            os.environ.pop("VOICEWT_TRAINING_TASK_ID", None)
            os.environ.pop("VOICEWT_DEVICE_EVIDENCE_DIR", None)
            if self.warmup:
                self.state("ready" if outcome == "ready" and healthy else "error", "推理会话已就绪" if outcome == "ready" else error,
                           "ready" if outcome == "ready" else "warmup_failure", **information)
            elif healthy:
                self.last_state = "ready"
            lease.close()
            self.emit("request_done", "请求清理完成", data=dict(information, outcome=outcome, healthy=healthy,
                cleanup_complete=True, warmup=self.warmup, error=error), task_id=context.task_id if context and not self.warmup else "")
            self.warmup = False
            self.request_id = ""
        return healthy

    def run(self):
        threading.Thread(target=Worker.command_reader, args=(self,), daemon=True).start()
        # No Torch import/model load happens before the parent assigns the Job.
        while True:
            command = self.commands.get()
            if command.get("command") == "start":
                break
            if command.get("command") in ("eof", "shutdown", "cancel"):
                return 2
        self.state("idle", "推理会话已加入任务进程树，等待真实预热或生成")
        previous_stdout, previous_stderr = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = NativeLog(self, "stdout"), NativeLog(self, "stderr")
        try:
            while not self.shutdown_requested.is_set():
                command = self.commands.get()
                operation = command.get("command")
                if operation in ("warmup", "prewarm", "execute", "request"):
                    if not self.operation(command):
                        self.state("unhealthy", "推理会话已停止复用，等待进程树退出")
                        return 1
                elif operation == "status":
                    self.state(self.last_state, "推理会话状态", **(self.engine.info() if self.engine else {}))
                elif operation in ("shutdown", "close", "eof"):
                    break
            self.state("closing", "正在释放推理会话")
            return 0
        finally:
            if self.engine is not None and self.overlay is None:
                self.engine.close()
            sys.stdout.flush(); sys.stderr.flush()
            sys.stdout, sys.stderr = previous_stdout, previous_stderr
            self.log_handle.close()
            self.events_handle.close()


def run_session(config_path):
    return SessionHost(config_path).run()
