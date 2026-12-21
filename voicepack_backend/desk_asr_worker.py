"""Transcription under the ASR interpreter selected by Vocalis."""
import contextlib
import json
import os
import queue
import sys
import threading
from pathlib import Path
from types import SimpleNamespace


def recognize_selection(resolved, private, acquire, check_cancel):
    from voicepack_backend import asr
    from voicepack_backend.portable_runtime import isolate_source_imports

    isolate_source_imports(resolved.get("local_gsv_source") or {"root": resolved["gsv_root"]})
    worker = SimpleNamespace(task_dir=private, child_processes=[], check_cancel=check_cancel)
    with contextlib.redirect_stdout(sys.stderr), asr.offline_guard():
        item = asr.freeze_items([private / "selection.wav"])["items"][0]
        audio = asr.decode_audio(worker, item, resolved, os.environ.copy())
        model = acquire(resolved)
        text, language = asr.recognize(model, audio, item, resolved, worker)
    if not text.strip():
        raise ValueError("选区没有识别出文字。")
    return {"text": text.strip(), "language": language}


class ModelInstance:
    """The parent pins the engine, interpreter, all model paths and device."""
    def __init__(self, notify):
        self.model = self.key = self.runtime = None
        self.reused = False
        self.notify = notify

    def acquire(self, resolved):
        from voicepack_backend import asr
        from voicepack_backend.asr_models import WHISPER_FILES

        engine = resolved["engine"]
        root = Path(resolved["model_path"])
        if not root.is_absolute() or not root.is_dir():
            raise ValueError("本地 ASR 模型目录不可用，请回设置重新定位：" + str(root))
        if engine == "faster_whisper":
            files = [root / name for name in WHISPER_FILES]
            if not (root / "vocabulary.json").exists():
                files[files.index(root / "vocabulary.json")] = root / "vocabulary.txt"
            if not (root / "preprocessor_config.json").exists():
                files.remove(root / "preprocessor_config.json")  # Optional for custom Whisper models.
        elif engine == "funasr":
            files = [Path(resolved[key]) / name for key in ("model_path", "vad_path", "punc_path")
                     for name in ("config.yaml", "configuration.json", "model.pt")]
        elif engine == "qwen_asr":
            from voicepack_backend.qwen_asr_adapter import local_weights
            files = local_weights(root)
        else:
            raise ValueError("未支持的本地 ASR 引擎：" + str(engine))
        assets = []
        for path in files:
            try:
                stamp = path.stat()
            except FileNotFoundError:
                raise ValueError("本地 ASR 模型缺少文件，请回设置重新定位：" + str(path))
            assets.append((path, stamp.st_size, stamp.st_mtime_ns, stamp.st_ino))
        key = (engine, tuple(assets), resolved["device"], resolved["gpu_index"], resolved["compute_type"])
        self.reused = self.model is not None and self.key == key
        if self.reused:
            if engine == "faster_whisper":
                asr.check_whisper_language(self.model, resolved)
            resolved.update(self.runtime)
        else:
            self.model = self.key = self.runtime = None
            self.notify("loading")
            self.model = asr.load_engine(resolved)
            self.key = key
            self.runtime = {field: resolved[field] for field in
                            ("actual_device", "actual_compute_type", "capabilities", "_dll_handles")}
        self.notify("ready")
        if resolved.get("_log"):
            label = {"faster_whisper": "Faster Whisper", "funasr": "FunASR", "qwen_asr": "Qwen ASR"}[engine]
            facts = resolved["capabilities"]
            message = (f"{label} PID={os.getpid()} model_reused={self.reused} | {root} | Python={sys.executable}"
                       f" | device={resolved['actual_device']} | compute_type={resolved['actual_compute_type']}")
            if facts.get("model_parameter_device"):
                message += (f" | 模型参数设备={facts['model_parameter_device']} | dtype={facts['model_dtype']}"
                            f" | torch={facts['torch_version']} | CUDA={facts['torch_cuda']}")
            resolved["_log"](message)
        return self.model


def run_resident():
    from voicepack_backend.application_paths import PROCESS_KEYS
    from voicepack_backend.worker import Worker, Cancelled

    output, commands = sys.stdout, queue.Queue()
    pending = {}
    cache_environment = {key: os.environ.get(key) for key in PROCESS_KEYS}

    def send(data):
        print(json.dumps(data, ensure_ascii=True), file=output, flush=True)

    def acquire(resolved):
        try:
            return instance.acquire(resolved)
        except Exception as exc:
            send({"asr_model_state": "failed", "detail": str(exc)})
            raise

    instance = ModelInstance(lambda phase: send({"asr_model_state": phase}))

    def receive(payload):
        kind = payload.get("command")
        if kind == "eof":
            for cancelled in list(pending.values()):
                cancelled.set()
            commands.put(None)
        elif kind == "cancel":
            cancelled = pending.get(payload["id"])
            if cancelled is not None:
                cancelled.set()
        elif kind in ("task", "selection"):
            cancelled = pending[payload["id"]] = threading.Event()
            commands.put((payload, cancelled))

    # Reuse the existing nonblocking Windows pipe reader during native DLL initialization.
    reader = SimpleNamespace(receive_command=receive)
    threading.Thread(target=Worker.command_reader, args=(reader,), daemon=True).start()
    while True:
        current = commands.get()
        if current is None:
            return
        command, cancelled = current
        worker = None
        reply = {"asr_session_done": command["id"], "code": 0}

        def active():
            if cancelled.is_set():
                raise Cancelled("已取消。")

        try:
            if command["command"] == "task":
                worker = Worker(command["request_path"])
                if worker.request["kind"] != "asr" or worker.request["parameters"]["engine"] not in (
                        "faster_whisper", "funasr", "qwen_asr"):
                    raise ValueError("ASR 会话拒绝运行无关任务。")
                worker.protocol_stream = output
                worker.cancelled = cancelled
                worker.wait_start = active
                worker.acquire_asr = acquire
                worker.execute()
            else:
                active()
                resolved = command["resolved"]
                resolved["_log"] = lambda msg: send({"asr_progress": msg})
                data = recognize_selection(resolved, Path(command["directory"]), acquire, active)
                active()
                reply["result"] = {**data, "pid": os.getpid(), "model_reused": instance.reused,
                                   "device": resolved["actual_device"], "compute_type": resolved["actual_compute_type"],
                                   "gpu_index": resolved["gpu_index"], "model_id": resolved["model_id"],
                                   "runtime_python": sys.executable}
                reply["result"].update({key: resolved["capabilities"][key] for key in
                                        ("model_parameter_device", "model_dtype", "torch_version", "torch_cuda")
                                        if key in resolved["capabilities"]})
        except Exception as exc:
            reply["code"] = 2 if isinstance(exc, Cancelled) or cancelled.is_set() else 1
            if worker:
                worker.failure(exc)
            else:
                reply["error"] = str(exc)
        finally:
            if worker and worker.log_handle:
                worker.log_handle.close()
            if worker:
                # Task processing uses its project's scratch directories. A later desk
                # selection must use the service-owned cache, even if that project closed.
                for key, original in cache_environment.items():
                    if original is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = original
            pending.pop(command["id"], None)
        send(reply)


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    if "--resident" in sys.argv:
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            stream.reconfigure(encoding="utf-8")
        run_resident()
        return
    from voicepack_backend import asr
    result = recognize_selection(json.load(sys.stdin), Path.cwd(), asr.load_engine, lambda: None)
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
