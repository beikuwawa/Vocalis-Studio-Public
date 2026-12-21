"""One lazy ASR subprocess, shared by the desk, references and dataset labels."""
import atexit
import json
import os
import queue
import subprocess
import threading
import time
import uuid
from pathlib import Path

from .application_paths import get_app_paths
from .portable_runtime import runtime_path
from .win_job import WindowsJob
from .worker_entries import worker_script


_state_lock = threading.Lock()
_state = {"engine": "", "model_path": "", "runtime_path": "", "pid": 0, "state": "unloaded", "detail": ""}
_listeners = set()


def session_state():
    with _state_lock:
        return dict(_state)


def subscribe_state(callback):
    with _state_lock:
        _listeners.add(callback)
    def unsubscribe():
        with _state_lock:
            _listeners.discard(callback)
    return unsubscribe


def _publish(state, detail="", **context):
    with _state_lock:
        value = {**_state, **context, "state": state, "detail": detail}
        if value == _state:
            return
        _state.update(value)
        listeners = tuple(_listeners)
    for listener in listeners:
        try:
            listener(dict(value))
        except RuntimeError:
            # An application closing its queued signal connection can dispose its QObject first.
            with _state_lock:
                _listeners.discard(listener)


def _path_key(value):
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("ASR 需要已确认的本地绝对路径：" + str(value))
    return os.path.normcase(str(path.resolve()))


class _Session:
    def __init__(self):
        self.lock = threading.Lock()
        self.process = self.job = self.key = self.idle_timer = None

    def _stop(self):
        process, job = self.process, self.job
        self.process = self.job = self.key = None
        if self.idle_timer:
            self.idle_timer.cancel()
            self.idle_timer = None
        if process is None:
            return
        try:
            try:
                process.stdin.close()
            except BrokenPipeError:
                pass
            if job:
                job.close()
            elif process.poll() is None:
                process.kill()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        finally:
            process.stdout.close()
            previous = session_state()
            if previous["state"] == "failed":
                _publish("failed", previous["detail"], pid=0)
            else:
                _publish("unloaded", pid=0)

    def release_idle(self, timer=None):
        if not self.lock.acquire(blocking=False):
            return
        try:
            if timer is None or self.idle_timer is timer:
                self._stop()
        finally:
            self.lock.release()

    def _start(self, source, key):
        app = get_app_paths()
        standalone = "archive_sha256" in source
        env = app.child_environment()
        for name in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "CONDA_PREFIX"):
            env.pop(name, None)
        env.update(PATH=runtime_path(source["root"], local_source=None if standalone else source,
                                     standalone=standalone),
                   HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_DATASETS_OFFLINE="1",
                   PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1", PYTHONIOENCODING="utf-8")
        command = [source["python"], "-I", "-B", "-X", "utf8=0", "-u",
                   str(worker_script("desk_asr_worker")), "--resident"]
        if not standalone:
            env.update(GRADIO_ANALYTICS_ENABLED="False", MODELSCOPE_OFFLINE="1")
        cwd = app.temp_dir if standalone else source["root"]
        self.process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if os.name == "nt":
            self.job = WindowsJob()
            self.job.assign(self.process.pid)
        self.key = key
        self.messages = queue.Queue()
        threading.Thread(target=self._read, args=(self.process.stdout, self.messages), daemon=True).start()

    @staticmethod
    def _read(stream, messages):
        try:
            for line in stream:
                messages.put(line.decode("utf-8", "replace").strip())
        finally:
            messages.put(None)

    def _send(self, command):
        self.process.stdin.write((json.dumps(command, ensure_ascii=True) + "\n").encode("ascii"))
        self.process.stdin.flush()

    def run(self, source, settings, command, *, cancelled, event, started):
        key = (settings["engine"], _path_key(source["python"]), _path_key(source["root"]),
               source.get("identity") or source.get("archive_sha256"), _path_key(settings["model_path"]),
               tuple(_path_key(settings[p]) for p in ("vad_path", "punc_path") if settings.get(p)),
               settings["device"], settings["compute_type"], settings["gpu_index"],
               os.environ.get("CUDA_VISIBLE_DEVICES"))
        if settings["engine"] not in ("faster_whisper", "funasr", "qwen_asr"):
            raise ValueError("未支持的本地 ASR 引擎：" + str(settings["engine"]))
        context = {"engine": settings["engine"], "model_id": settings.get("model_id"), "model_path": settings["model_path"],
                   "runtime_path": source["python"]}
        while not self.lock.acquire(timeout=.1):
            if cancelled():
                return {"code": 2}
        try:
            if cancelled():
                return {"code": 2}
            if self.idle_timer:
                self.idle_timer.cancel()
                self.idle_timer = None
            if self.key != key or self.process is None or self.process.poll() is not None:
                self._stop()
                _publish("unloaded", **context, pid=0)
                self._start(source, key)
            task = command.get("request_path")
            request_id = uuid.uuid4().hex
            started(self.process.pid)
            self._send({**command, "id": request_id})
            cancel_at = None
            diagnostic = ""
            while True:
                if cancelled():
                    if cancel_at is None:
                        self._send({"command": "cancel", "id": request_id})
                        cancel_at = time.monotonic()
                    elif time.monotonic() - cancel_at >= 2.5:
                        self._stop()
                        return {"code": 2}
                try:
                    line = self.messages.get(timeout=.1)
                except queue.Empty:
                    continue
                if line is None:
                    # Windows can close stdout before the process handle is signalled.
                    try:
                        code = self.process.wait(timeout=2)
                        detail = f"退出码 {code}"
                        if os.name == "nt" and (code < 0 or code >= 0x80000000):
                            detail += f" / 0x{code & 0xffffffff:08X}"
                    except subprocess.TimeoutExpired:
                        detail = "输出管道已关闭，进程尚未退出"
                    raise RuntimeError(f"ASR 后台中断（{detail}）。Python：{source['python']}"
                                       + ("\n" + diagnostic if diagnostic else ""))
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except ValueError:
                    message = None
                if isinstance(message, dict) and message.get("asr_session_done") == request_id:
                    if (settings["engine"] == "faster_whisper" and "archive_sha256" not in source
                            and message.get("code") == 1 and message.get("error")
                            and session_state().get("state") == "loading"):
                        _publish("failed", message["error"], **context, pid=self.process.pid)
                    return message
                if isinstance(message, dict) and message.get("asr_model_state") in ("loading", "ready", "failed"):
                    _publish(message["asr_model_state"], message.get("detail", ""), **context, pid=self.process.pid)
                    continue
                if isinstance(message, dict) and (message.get("task_id") or message.get("asr_progress")):
                    event(message)
                else:
                    diagnostic = line[-1500:]
                    if task:
                        event({"protocol_version": 1, "task_id": Path(task).parent.name, "kind": "log",
                               "message": line, "data": {"stream": "stderr"}})
        except Exception as exc:
            self._stop()
            _publish("failed", str(exc), **context, pid=0)
            raise
        finally:
            if self.process is not None and self.idle_timer is None:
                timer = threading.Timer(300, lambda: self.release_idle(timer))
                timer.daemon = True
                self.idle_timer = timer
                timer.start()
            self.lock.release()


_session = _Session()
release_idle = _session.release_idle
atexit.register(release_idle)


def run_task(source, params, request_path, *, cancelled, event, started):
    result = _session.run(source, params, {"command": "task", "request_path": str(request_path)},
                          cancelled=cancelled, event=event, started=started)
    if result.get("error"):
        raise ValueError(result["error"])
    return result["code"]


def run_selection(source, resolved, directory, cancelled, report):
    from .local_gsv import LocalGsvStore

    def progress(message):
        if report and message.get("asr_progress"):
            report(message["asr_progress"])

    def record(success, detail):
        if resolved.get("local_gsv_source"):
            try:
                LocalGsvStore().record_observations(source, ["asr/" + resolved["engine"]], success, detail)
            except (OSError, RuntimeError, ValueError) as exc:
                import logging
                logging.getLogger(__name__).warning("无法保存本地 ASR 能力回执：%s", exc)

    try:
        result = _session.run(source, resolved, {"command": "selection", "resolved": resolved,
                              "directory": str(directory)}, cancelled=cancelled, event=progress,
                              started=lambda _pid: None)
    except (OSError, RuntimeError, ValueError) as exc:
        if not cancelled():
            record(False, str(exc))
        raise
    if result["code"] == 2:
        raise RuntimeError("已取消。")
    if result["code"]:
        record(False, result["error"])
        raise ValueError(result["error"])
    record(True, "")
    return result["result"]
