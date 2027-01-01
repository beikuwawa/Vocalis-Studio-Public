"""Real, non-HTTP GPT-SoVITS execution in the external Python 3.9 runtime.

The application assigns this process to a Windows Job before sending start.
Only JSON events are written to stdout; GSV stdout/stderr are captured as logs.
"""

# 训练检查点为本项目训练管线在项目路径内产出（worker 校验任务归属后才读写），不是
# 不可信输入；续训需完整还原 optimizer 等状态，weights_only 模式装不下。反序列化
# 扫描项按此信任边界接受。
_CHECKPOINT_LOAD = {"map_location": "cpu", "weights_only": False}
import argparse
import codecs
import copy
import ctypes
import json
import locale
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "voicepack_backend"

from voicepack_backend.project_paths import speaker_path, generated_root
from voicepack_backend.project_access import project_writer

from .configuration import build_training_config, training_entry, is_lora_version, task_precision
from .overlay import make_overlay
from .worker_entries import worker_script
from .preflight import inspect_request, sample_signature
from .storage import (contained_path, dataset_root, file_hash, model_root, new_run_directory, object_hash, read_json,
                      retry_on_transient_handle, utc_now, write_json, write_text_atomic)
from .validation import validate_dataset, validate_fresh_exports
from .portable_runtime import install_dll_directories, isolate_source_imports, runtime_locations, runtime_path
from .relocation import model_identities_match, relocate_parameters, validate_request_relocation
from .language_resources import language_environment, verify_language_resources
from .devices import (selection_from_request, resolve_device, execution_environment,
                      nvml_auto_device, probe_devices, cuda_uuid, verify_cuda_uuid)


class Cancelled(RuntimeError):
    pass


def link_directory(source, target):
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(source.resolve(strict=True)), str(target))
    else:
        target.symlink_to(source.resolve(strict=True), target_is_directory=True)


def gpt_epoch_progress(line, total_epochs):
    """Lightning's displayed epoch is zero based; percent describes that epoch."""
    matches = re.findall(r"Epoch\s+(\d+):\s+(\d+(?:\.\d+)?)%", line)
    if not matches or total_epochs <= 0:
        return None
    epoch, percent = int(matches[-1][0]), float(matches[-1][1])
    if epoch >= total_epochs or not 0 <= percent <= 100:
        return None
    return epoch + 1, (epoch + percent / 100.) / total_epochs


class Worker:
    def __init__(self, request_path, warmup=False):
        self.request_path = Path(request_path).resolve()
        self.task_dir = self.request_path.parent
        self.request = read_json(self.request_path)
        self.warmup = bool(warmup)
        if not warmup:
            contained_path(self.request["project_path"], self.task_dir)
        self.task_id = self.request["task_id"]
        self.cancelled = threading.Event()
        self.commands = queue.Queue()
        self.print_lock = threading.Lock()
        self.stage = "validation"
        self.child_processes = []
        self.model_dir = None
        self.last_checkpoints = []
        self.started_at = time.time()
        self.log_path = self.task_dir / "worker.log"
        self.log_handle = None
        # Third-party ASR libraries print to stdout. Keep the protocol stream
        # separate before redirecting those prints to structured task logs.
        self.protocol_stream = sys.stdout
        self.training_start_epoch = 1
        self.resolved_device = None

    def emit(self, kind, message="", progress=None, data=None):
        detail = dict(data or {})
        detail.setdefault("stage", self.stage)
        event = {"protocol_version": 1, "kind": kind, "task_id": self.task_id,
                 "stage": self.stage, "message": message, "progress": progress, "data": detail}
        with self.print_lock:
            print(json.dumps(event, ensure_ascii=False), file=self.protocol_stream, flush=True)

    def log(self, text, stream="stdout"):
        if self.log_handle:
            self.log_handle.write("[%s] %s\n" % (stream, text))
            self.log_handle.flush()
        self.emit("log", text, data={"stream": stream})

    def command_reader(self):
        # The bundled BLAS/SciPy DLL initialization can deadlock while another
        # thread blocks on standard input. Poll this IPC pipe first: neither
        # Python stdio nor a native ReadFile call remains blocked during loads.
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        pending = ""
        try:
            if os.name == "nt":
                from ctypes import wintypes
                kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel.GetStdHandle.argtypes = [wintypes.DWORD]
                kernel.GetStdHandle.restype = wintypes.HANDLE
                kernel.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                            ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
                kernel.ReadFile.restype = wintypes.BOOL
                kernel.PeekNamedPipe.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                                 ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
                kernel.PeekNamedPipe.restype = wintypes.BOOL
                handle = kernel.GetStdHandle(-10 & 0xffffffff)
                buffer = ctypes.create_string_buffer(4096)
                def read_chunk():
                    size = wintypes.DWORD()
                    available = wintypes.DWORD()
                    while True:
                        if not kernel.PeekNamedPipe(handle, None, 0, None, ctypes.byref(available), None):
                            error = ctypes.get_last_error()
                            if error in (109, 232):
                                return b""
                            raise OSError(error, ctypes.FormatError(error))
                        if available.value:
                            break
                        time.sleep(.025)
                    if not kernel.ReadFile(handle, buffer, min(len(buffer), available.value), ctypes.byref(size), None):
                        error = ctypes.get_last_error()
                        if error in (109, 232):  # broken/disconnected pipe
                            return b""
                        raise OSError(error, ctypes.FormatError(error))
                    return buffer.raw[:size.value]
            else:
                def read_chunk():
                    return os.read(sys.stdin.fileno(), 4096)
            while True:
                chunk = read_chunk()
                if not chunk:
                    break
                pending += decoder.decode(chunk)
                while "\n" in pending:
                    line, pending = pending.split("\n", 1)
                    try:
                        payload = json.loads(line)
                        command = payload.get("command")
                    except (ValueError, AttributeError):
                        payload = {"command": line.strip()}
                        command = line.strip()
                    receiver = getattr(self, "receive_command", None)
                    if receiver is not None:
                        receiver(payload)
                        continue
                    if command == "cancel":
                        self.cancelled.set()
                    self.commands.put(command)
        finally:
            receiver = getattr(self, "receive_command", None)
            if receiver is not None:
                receiver({"command": "eof"})
            else:
                self.commands.put("eof")

    def wait_start(self):
        threading.Thread(target=self.command_reader, daemon=True).start()
        while True:
            command = self.commands.get()
            if command == "start":
                self.check_cancel()
                return
            if command in ("cancel", "eof"):
                raise Cancelled("任务启动前已取消或主程序连接断开")

    def check_cancel(self):
        if self.cancelled.is_set():
            raise Cancelled("任务已取消")

    def environment(self, overlay, resolved):
        env = dict(os.environ)
        root = Path(resolved["gsv_root"])
        shared = Path(resolved.get("shared_root", resolved["gsv_root"]))
        local_source = resolved.get("local_gsv_source")
        standalone = resolved.get("standalone_asr", False)
        private_root = self.task_dir if self.warmup else self.request["project_path"]
        cache = contained_path(private_root, self.task_dir / "cache")
        scratch = contained_path(private_root, self.task_dir / "scratch")
        caches = {name: contained_path(private_root, cache / name)
                  for name in ("huggingface", "torch", "numba", "matplotlib", "torch_extensions")}
        # Third-party loaders can attempt fallback caches when their explicit
        # directories are absent. Always create private directories first.
        for directory in list(caches.values()) + [scratch]:
            directory.mkdir(parents=True, exist_ok=True)
        env.update(PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8",
                   HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_DATASETS_OFFLINE="1",
                   HF_HOME=str(caches["huggingface"]), TORCH_HOME=str(caches["torch"]),
                   NUMBA_CACHE_DIR=str(caches["numba"]), MPLCONFIGDIR=str(caches["matplotlib"]),
                   TORCH_EXTENSIONS_DIR=str(caches["torch_extensions"]),
                   VOICEWT_TASK_GSV_ROOT=str(root),
                   VOICEWT_TASK_SHARED_ROOT=str(shared),
                   VOICEWT_FFMPEG=resolved.get("ffmpeg", str(shared / "runtime/ffmpeg.exe")),
                   TEMP=str(scratch), TMP=str(scratch),
                   version=self.request["gsv_version"], hz="25hz", USE_LIBUV="0",
                   bert_path=resolved.get("bert_path", ""),
                   PYTHONPATH=os.pathsep.join([str(Path(overlay) / "GPT_SoVITS"), str(Path(overlay)),
                                             str(Path(overlay) / "GPT_SoVITS/eres2net")]),
                   PATH=runtime_path(root, env.get("PATH", ""), local_source=local_source, standalone=standalone))
        if self.request["kind"] == "asr":
            env.update(HF_HUB_CACHE=str(caches["huggingface"] / "hub"), MODELSCOPE_CACHE=str(cache / "modelscope"),
                       XDG_CACHE_HOME=str(cache))
            for key in ("VOICEWT_TASK_GSV_ROOT", "VOICEWT_TASK_SHARED_ROOT", "VOICEWT_LOCAL_GSV_SOURCE", "PYTHONPATH"):
                env.pop(key, None)
        if local_source is not None and self.request["kind"] != "asr":
            env["VOICEWT_LOCAL_GSV_SOURCE"] = json.dumps(local_source, ensure_ascii=True)
            env.update(GRADIO_ANALYTICS_ENABLED="False", GRADIO_TEMP_DIR=str(scratch),
                       HF_HUB_DISABLE_TELEMETRY="1", XDG_CACHE_HOME=str(cache))
        if self.request["kind"] not in ("asr", "sovits_train", "gpt_train"):
            env.update(language_environment(root, shared, local_source=local_source))
            verify_language_resources(root, local_source=local_source)
        if self.resolved_device is not None:
            env.pop("_CUDA_VISIBLE_DEVICES", None)
            env.update(execution_environment(self.resolved_device))
            env.update(VOICEWT_DEVICE_EVIDENCE_DIR=str(self.task_dir / "device_evidence"),
                       VOICEWT_TRAINING_TASK_ID=self.task_id)
        return env

    def prepare_device(self, resolved, *, managed_inventory=None, resident=False):
        """Resolve before Torch; resident may reuse service-owned probe results."""
        selection = selection_from_request(self.request)
        local_source = resolved.get("local_gsv_source")
        env = dict(os.environ)
        inherited_mask = env.pop("CUDA_VISIBLE_DEVICES", None)
        if inherited_mask is None:
            # The UI clears the inherited mask before this worker starts, but
            # preserves it explicitly for the audit record.
            inherited_mask = env.get("VOICEWT_INHERITED_CUDA_MASK")
        if resident and selection.get("mode") == "cpu":
            self.stage = "device_probe"
            self.emit("progress", "按已选CPU准备会话；常驻进程将确认实际CPU")
            return self._apply_device_inventory(resolved, selection,
                {"interpreter": resolved["runtime_python"], "devices": []}, inherited_mask)
        if resident and managed_inventory and any(
                row.get("verified") and not cuda_uuid(row.get("device_id"))
                for row in managed_inventory["devices"]):
            # An old index-only inventory cannot identify a remapped CUDA device.
            managed_inventory = None
        if managed_inventory is not None:
            if Path(managed_inventory["interpreter"]).resolve() != Path(resolved["runtime_python"]).resolve():
                raise ValueError("已有设备检测结果与当前解释器不一致")
            self.stage = "device_probe"
            self.emit("progress", "复用当前运行时已有设备结果；常驻进程将确认实际CUDA")
            device = self._apply_device_inventory(resolved, selection, copy.deepcopy(managed_inventory), inherited_mask)
            if resident:
                device["routing_cuda_index"] = device.get("physical_index")
            return device
        if resident and self.request.get("kind") == "inference":
            self.stage = "device_probe"
            self.check_cancel()
            if "torch" in sys.modules:
                raise RuntimeError("常驻设备选择必须在首次导入 PyTorch 前完成")
            identity = selection.get("device_id")
            selected_index = selection.get("cuda_index")
            routing_index = None
            physical_index = selected_index
            mask = cuda_uuid(identity)
            if identity and not mask:
                raise ValueError("所选 CUDA 设备 UUID 无效，请重新检测并选择显卡")
            if not mask and selection.get("mode") == "cuda" and type(selected_index) is int and selected_index >= 0:
                mask = str(selected_index)
                routing_index = selected_index
            elif not mask and selection.get("mode", "auto") == "auto":
                self.emit("progress", "在常驻进程中按可用显存选择 CUDA 设备")
                mask, physical_count, physical_index = nvml_auto_device()
                if physical_count == 1:
                    routing_index = 0
            if not mask:
                raise ValueError("请选择有效的 CUDA UUID 或卡号；未切换显卡或 CPU")
            os.environ["USE_LIBUV"] = "0"
            os.environ["PATH"] = runtime_path(resolved["gsv_root"], os.environ.get("PATH", ""),
                                               local_source=local_source)
            precision = task_precision(self.request, {"mode": "cuda"})["effective_precision"]
            def progress(stage, message):
                self.stage = stage
                self.emit("progress", message)
            inventory = probe_devices(resolved["gsv_root"], only_cuda_uuid=mask,
                                      precision_labels={"float32", precision}, progress=progress,
                                      local_source=local_source)
            self.check_cancel()
            devices = inventory["devices"]
            if len(devices) != 1 or not devices[0].get("verified"):
                raise RuntimeError("所选 CUDA 设备未通过常驻运行验证；所选=%s，物理编号=%s，逻辑设备=cuda:0，"
                                   "PyTorch=%s，CUDA=%s，实际可见=%s；未切换显卡或 CPU" %
                                   (mask, physical_index if physical_index is not None else "未知",
                                    inventory["torch_version"], inventory["cuda_build"], devices))
            actual_uuid = devices[0].get("uuid")
            if mask.startswith("GPU-") or not actual_uuid:
                verify_cuda_uuid(mask, actual_uuid, physical_index, devices[0]["index"],
                                 inventory["torch_version"], inventory["cuda_build"])
                devices[0]["physical_index"] = physical_index
            if selection.get("mode") == "cuda" and not identity:
                devices[0]["index"] = selected_index
            inventory["probe_location"] = "resident"
            device = self._apply_device_inventory(resolved, selection, inventory, inherited_mask)
            device["routing_cuda_index"] = routing_index
            self._resident_device_timings = inventory["timings"]
            if devices[0]["tests"].get(precision, {}).get("passed") is True:
                self._resident_precision_proof = actual_uuid, precision
            return device
        env.pop("_CUDA_VISIBLE_DEVICES", None)
        env.pop("VOICEWT_DEVICE_INFO", None)
        env.pop("VOICEWT_DEVICE_MASK", None)
        env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1",
                   CUDA_DEVICE_ORDER="PCI_BUS_ID", PATH=runtime_path(resolved["gsv_root"], env.get("PATH", ""),
                                                                   local_source=local_source))
        command = [resolved["runtime_python"], "-I", "-X", "utf8=0" if local_source else "utf8", "-u", "-B",
                   str(worker_script("devices")), "--probe", "--gsv-root", resolved["gsv_root"]]
        if local_source:
            command += ["--local-source", json.dumps(local_source, ensure_ascii=True)]
        self.stage = "device_probe"
        self.emit("progress", "检测真实计算设备与可用精度")
        process = subprocess.Popen(command, cwd=str(self.task_dir / "scratch"), env=env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.child_processes.append(process)
        started = time.monotonic()
        try:
            while True:
                self.check_cancel()
                if time.monotonic() - started >= 60:
                    raise TimeoutError("设备运行探测超过60秒；未启动模型任务")
                try:
                    stdout, stderr = process.communicate(timeout=.1)
                    break
                except subprocess.TimeoutExpired:
                    continue
            if stderr:
                self.log(stderr.decode("utf-8", "replace").strip(), "stderr")
            try:
                inventory = json.loads(stdout.decode("utf-8", "strict"))
            except (ValueError, UnicodeError) as exc:
                raise RuntimeError("设备探测未返回有效JSON：%s" % stdout.decode("utf-8", "replace")[-2000:]) from exc
            if process.returncode or inventory.get("error"):
                raise RuntimeError("设备探测失败：%s" % inventory.get("error", "exit %s" % process.returncode))
            return self._apply_device_inventory(resolved, selection, inventory, inherited_mask)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            self.child_processes.remove(process)

    def _apply_device_inventory(self, resolved, selection, inventory, inherited_mask):
        inventory["parent_inherited_mask"] = inherited_mask
        write_json(self.task_dir / "device_inventory.json", inventory)
        device = resolve_device(selection, inventory, cpu_supported=True)
        if resolved.get("local_gsv_source") and device["mode"] == "cpu" and selection.get("mode") != "cpu":
            raise ValueError("本地运行时没有通过验证的 CUDA；请明确选择 CPU 或配置兼容运行时。")
        if (device["mode"] == "cpu" and self.request["kind"] == "sovits_train"
                and not inventory.get("gloo_available")):
            raise ValueError("当前运行时不支持CPU SoVITS所需Gloo进程组")
        params = self.request.get("parameters", {})
        if (resolved.get("local_gsv_source") and device["mode"] == "cpu"
                and self.request["kind"] == "gpt_train" and params.get("gpt_precision") in ("16-mixed", "bf16-mixed")):
            raise ValueError("当前 GPT 任务已选 CPU；请明确选择全精度训练。")
        device["requested_precision"] = {key: params[key] for key in
                                         ("is_half", "gpt_precision", "use_cuda_graph", "use_flash_attention") if key in params}
        template = {}
        if self.request["kind"] in ("gpt_train", "sovits_train") and resolved.get("template"):
            template_path = Path(resolved["template"])
            if template_path.suffix == ".json":
                template = read_json(template_path)
            else:
                import yaml
                template = yaml.safe_load(template_path.read_text(encoding="utf-8"))
        device.update(task_precision(self.request, device, template))
        if device["mode"] == "cuda":
            needed = device["effective_precision"]
            if needed not in device["supported_precisions"]:
                raise ValueError("已选设备不支持请求精度%s；不会切换显卡或CPU" % needed)
        self.resolved_device = device
        resolved["resolved_device"] = device
        write_json(self.task_dir / "resolved_device.json", device)
        os.environ.pop("_CUDA_VISIBLE_DEVICES", None)
        os.environ.update(execution_environment(device))
        self.log("实际计算设备：" + json.dumps(device, ensure_ascii=False))
        self.emit("progress", "已选择%s%s" % (device["name"], "（" + device["reason"] + "）" if device.get("reason") else ""), data={"resolved_device": device})
        return device

    def checkpoint_data(self):
        if self.model_dir is None:
            return {}
        suffix = ".pth" if self.request["kind"] == "sovits_train" else ".ckpt"
        paths = [str(path) for path in (self.model_dir / "checkpoints").rglob("*" + suffix)
                 if path.is_file() and path.stat().st_size]
        if self.request["kind"] == "sovits_train":
            usable = any(Path(path).name.startswith("G_") for path in paths)
            if not is_lora_version(self.request["gsv_version"]):
                usable = usable and any(Path(path).name.startswith("D_") for path in paths)
        else:
            usable = bool(paths)
        return {"resumable": usable, "model_dir": str(self.model_dir), "checkpoints": paths}

    def run_children(self, specifications, runtime_python, env, epoch_total=None):
        """Run shards as one cancellable group, logging both streams live."""
        messages = queue.Queue()
        running = []
        readers = []
        failed_at = None
        child_failure = None
        verification_error = ""
        local_source = self.request["inputs"].get("local_gsv_source")
        resume = bool(local_source and epoch_total and self.request.get("resume_from"))
        expected_checkpoints = {Path(p).resolve() for p in self.checkpoint_data()["checkpoints"]} if resume else set()
        restored_sovits = set()
        resume_ack = None
        native_encoding = locale.getpreferredencoding(False)
        def read_stream(process, stream_name):
            stream = getattr(process, stream_name)
            try:
                for line in stream:
                    if local_source:
                        # Multiprocessing children of the legacy Python may log in the
                        # Windows code page even when the launcher writes UTF-8.
                        try:
                            line.encode("utf-8")
                        except UnicodeEncodeError:
                            line = line.encode("utf-8", "surrogateescape").decode(native_encoding, "replace")
                    messages.put((stream_name, line.rstrip("\r\n")))
            finally:
                stream.close()
        self.check_cancel()
        try:
            for script_args, extra_env in specifications:
                child_env = dict(env, **extra_env)
                mode = "utf8=0" if local_source else "utf8"
                process = subprocess.Popen([runtime_python, "-I", "-X", mode, "-u", "-B"] + script_args,
                                           cwd=str(self.task_dir / "scratch"), env=child_env,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           encoding="utf-8", errors="surrogateescape" if local_source else "replace",
                                           bufsize=1)
                self.child_processes.append(process)
                running.append(process)
                for name in ("stdout", "stderr"):
                    thread = threading.Thread(target=read_stream, args=(process, name), daemon=True)
                    readers.append(thread)
                    thread.start()
            while any(process.poll() is None for process in running) or any(thread.is_alive() for thread in readers) or not messages.empty():
                self.check_cancel()
                failed_codes = [process.poll() for process in running if process.poll() not in (None, 0)]
                if failed_codes or child_failure:
                    if failed_at is None:
                        failed_at = time.monotonic()
                    elif child_failure and time.monotonic() - failed_at >= 1.:
                        raise RuntimeError(child_failure)
                    elif time.monotonic() - failed_at >= 1. and any(thread.is_alive() for thread in readers):
                        # A descendant may still hold inherited pipe handles.
                        # Failure must reach the Job manager, which kills only
                        # this task's remaining descendants and waits for Job0.
                        raise RuntimeError("GSV子进程已失败（退出码%s），日志管道仍由子孙进程占用；正在清理本任务进程。" % failed_codes)
                try:
                    stream, line = messages.get(timeout=.05)
                    if line:
                        self.log(line, stream)
                        if stream == "stderr" and self.stage in ("verify_weights", "verify_checkpoint"):
                            verification_error = line[-1024:]
                        if line.startswith("VOICEWT_INFER_EVENT "):
                            payload = json.loads(line.split(" ", 1)[1])
                            self.stage = payload.get("stage", "inference")
                            self.emit("progress", payload.get("message", ""),
                                      payload.get("progress"), payload.get("data", {}))
                        if epoch_total:
                            if local_source and stream == "stderr" and not child_failure:
                                failed = re.fullmatch(r"VOICEWT_TRAIN_CHILD_FAILED (\d+) (-?\d+)", line)
                                if failed:
                                    child_failure = (f"GSV 训练子进程 {failed[1]} 失败，退出码：{failed[2]}；"
                                                     f"请查看完整日志后重试：{self.log_path}")
                            if resume and line.startswith(("ckpt_path:", "Restored all states from the checkpoint at ")):
                                restored = line.startswith("Restored all states")
                                path = line.split(" at ", 1)[1] if restored else line.partition(":")[2].strip()
                                if Path(path).resolve() not in expected_checkpoints:
                                    raise ValueError("原生 GPT 没有选中本次已验证的续训检查点：" + path)
                                if restored:
                                    resume_ack = {"checkpoint": path, "start_epoch": self.training_start_epoch}
                            if resume and "Loaded checkpoint '" in line:
                                loaded = re.search(r"Loaded checkpoint '(.+)' \(iteration (\d+)\)", line)
                                if loaded and int(loaded.group(2)) == self.training_start_epoch - 1:
                                    path = Path(loaded.group(1)).resolve()
                                    if path in expected_checkpoints:
                                        restored_sovits.add(path)
                            if resume and line.startswith("start training from epoch "):
                                start = int(line.rsplit(" ", 1)[-1])
                                roles = {p.name.split("_", 1)[0] for p in restored_sovits}
                                required = {"G"} if is_lora_version(self.request['gsv_version']) else {"G", "D"}
                                if start != self.training_start_epoch or not required.issubset(roles):
                                    raise ValueError("原生 SoVITS 未恢复指定检查点，实际起始轮次为 %s" % start)
                                resume_ack = {"checkpoints": sorted(str(p) for p in restored_sovits), "start_epoch": start}
                            if line.startswith("VOICEWT_TRAIN_EPOCH "):
                                evidence = json.loads(line.split(" ", 1)[1])
                                epoch = int(evidence["epoch"])
                                self.emit("progress", "已完成轮次 %s / %s" % (epoch, epoch_total),
                                          min(1., epoch / epoch_total), evidence)
                            match = re.search(r"====> Epoch:\s*(\d+)", line)
                            if match:
                                epoch = int(match.group(1))
                                self.emit("progress", "已完成轮次 %s / %s" % (epoch, epoch_total),
                                          min(1., epoch / epoch_total), {"epoch": epoch, "total_epochs": epoch_total})
                            else:
                                match = re.search(r"Train Epoch:\s*(\d+)\s*\[([0-9.]+)%\]", line)
                                if match:
                                    epoch, fraction = int(match.group(1)), float(match.group(2))/100
                                    self.emit("progress", "训练轮次 %s / %s" % (epoch, epoch_total),
                                              min(1., max(0., (epoch-1+fraction)/epoch_total)),
                                              {"epoch": epoch, "total_epochs": epoch_total})
                                elif self.request["kind"] == "gpt_train":
                                    actual = gpt_epoch_progress(line, epoch_total)
                                    if actual is not None:
                                        epoch, fraction = actual
                                        self.emit("progress", "训练轮次 %s / %s" % (epoch, epoch_total),
                                                  fraction, {"epoch": epoch, "total_epochs": epoch_total})
                except queue.Empty:
                    pass
                info = self.checkpoint_data() if epoch_total else {}
                if info.get("checkpoints") != self.last_checkpoints and info.get("resumable"):
                    self.last_checkpoints = info["checkpoints"]
                    self.emit("progress", "已保存可恢复检查点", data=info)
            codes = [process.wait() for process in running]
            if child_failure:
                raise RuntimeError(child_failure)
            if any(code != 0 for code in codes):
                detail = verification_error + "；" if verification_error else ""
                raise RuntimeError("%sGSV子进程失败，退出码：%s；完整日志：%s" % (detail, codes, self.log_path))
            if resume:
                if resume_ack is None:
                    raise ValueError("本地 GSV 未返回恢复指定检查点的回执，未登记本次训练。")
                write_json(self.task_dir / "native_resume.json", resume_ack)
        finally:
            for process in running:
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                if process in self.child_processes:
                    self.child_processes.remove(process)

    def script_command(self, root, relative, arguments=()):
        native = bool(self.request["inputs"].get("local_gsv_source"))
        if native:
            self.log("原生 GSV 入口：" + json.dumps({"python": sys.executable, "entry": str(root / relative),
                "cwd": str(self.task_dir / "scratch"), "args": list(arguments)}, ensure_ascii=False))
        return [str(worker_script("launcher")), "--gsv-root" if native else "--overlay",
                str(root), "--script", relative, "--", *arguments]

    def runtime_probe(self, *, verify_precision=False):
        os.environ["USE_LIBUV"] = "0"
        timings = {}
        stamp = time.monotonic()
        import torch
        timings["torch_import_seconds"] = time.monotonic() - stamp
        from .training_evidence import assert_execution_device
        stamp = time.monotonic()
        device = assert_execution_device(torch)
        timings["device_identity_seconds"] = time.monotonic() - stamp
        info = {"python": sys.version.split()[0], "torch": torch.__version__, "cuda_version": torch.version.cuda,
                "cuda_available": torch.cuda.is_available(), "gpu_memory_gib": [], "gpu_names": [], "ram_gib": 4,
                "is_half": bool(torch.cuda.is_available()), "timings": timings}
        if device is not None:
            self.resolved_device.update(device)
            info["resolved_device"] = device
            # This legacy flag drives preprocessing/model conversion and batch
            # heuristics. Training AMP/Lightning precision has a separate field.
            info["is_half"] = device["mode"] == "cuda" and device.get("preprocessing_precision", "float16") == "float16"
            info["actual_device"] = device["logical_device"]
            info["cuda_visible_devices"] = os.environ.get("CUDA_VISIBLE_DEVICES")
        try:
            import psutil
            info["ram_gib"] = psutil.virtual_memory().total // (1024**3)
        except ImportError:
            pass
        stamp = time.monotonic()
        if verify_precision and self.resolved_device["mode"] == "cpu":
            value = torch.ones((4, 4))
            product = value @ value
            if not bool(torch.isfinite(product).all().item()) or product[0, 0].item() != 4.0:
                raise RuntimeError("实际CPU张量运算失败")
            del product, value
        if torch.cuda.is_available():
            for index in range(torch.cuda.device_count()):
                properties = torch.cuda.get_device_properties(index)
                info["gpu_names"].append(properties.name)
                info["gpu_memory_gib"].append(properties.total_memory/(1024**3))
                # Availability alone does not prove bundled torch supports the GPU.
                precision_proof = (device or {}).get("actual_uuid"), self.resolved_device["effective_precision"] if verify_precision else None
                if verify_precision and getattr(self, "_resident_precision_proof", None) == precision_proof:
                    continue
                if verify_precision:
                    dtype = getattr(torch, self.resolved_device["effective_precision"])
                    value = torch.ones((32, 32), dtype=dtype, device="cuda:%s" % index)
                    product = value @ value
                    torch.cuda.synchronize(index)
                    if not bool(torch.isfinite(product).all().item()) or product[0, 0].item() != 32.0:
                        raise RuntimeError("实际选择设备的请求精度运算失败")
                    del product
                else:
                    value = torch.zeros(1, device="cuda:%s" % index)
                    value.add_(1)
                    torch.cuda.synchronize(index)
                del value
            torch.cuda.empty_cache()
        timings["precision_validation_seconds"] = time.monotonic() - stamp
        return info

    def resolve_devices(self, resolved, runtime):
        if self.resolved_device is not None:
            for key in ("gpu_1a", "gpu_1b", "gpu_1c", "gpu_sovits", "gpu_gpt"):
                resolved[key] = "0"  # Logical index in the one-device task environment.
            return
        count = len(runtime["gpu_names"])
        for key in ("gpu_1a", "gpu_1b", "gpu_1c", "gpu_sovits", "gpu_gpt"):
            value = self.request["parameters"].get(key, "") or "-".join(str(i) for i in range(count)) or "0"
            if count and any(int(index) >= count for index in value.split("-")):
                raise ValueError("%s引用不存在的GPU：%s" % (key, value))
            resolved[key] = value

    def model_hashes(self, resolved):
        hashes = {}
        for key, files in resolved["model_identity"].items():
            hashes[key] = []
            for entry in files:
                self.check_cancel()
                hashes[key].append(dict(entry, sha256=file_hash(entry["path"])))
        return hashes

    def fork_relocated_dataset(self, resolved, manifest, samples, model_hashes):
        """Continue moved-tool formatting in a new dataset; old evidence is read-only."""
        original = contained_path(self.request["project_path"], resolved["dataset_dir"])
        destination = dataset_root(self.request, self.task_id)
        if destination.exists():
            raise ValueError("迁移继承数据集目标已存在，拒绝覆盖：%s" % destination)
        stage_paths = {"1a": ("2-name2text.txt", "3-bert"),
                       "1b": ("4-cnhubert", "5-wav32k", "7-sv_cn"),
                       "1c": ("6-name2semantic.tsv",)}
        # Verify actual source files, rather than trusting a validated flag.
        for stage, record in manifest.get("stages", {}).items():
            if stage not in stage_paths or not record.get("validated"):
                raise ValueError("迁移数据集存在未知或未完成阶段，不能继承")
            validate_dataset(stage, original, samples, self.request["gsv_version"], tensors=True)
            for name, expected in record.get("artifact_sha256", {}).items():
                path = contained_path(original, name)
                self.check_cancel()
                if not path.is_file() or file_hash(path) != expected:
                    raise ValueError("历史格式化产物已改变，不能继承：%s" % path)
        destination = new_run_directory(self.request, reserve=True)
        inherited = copy.deepcopy(manifest)
        inherited.update(dataset_id=self.task_id, created_at=utc_now(),
                         model_identity=resolved["model_identity"], model_hashes=model_hashes,
                         relocation=self.request.get("relocation", {}),
                         inherited_from={"dataset_id": manifest["dataset_id"],
                                         "manifest_path": str(original / "manifest.json"),
                                         "manifest_sha256": file_hash(original / "manifest.json")})
        for stage, record in inherited["stages"].items():
            for relative in stage_paths[stage]:
                source = contained_path(original, original / relative)
                if source.is_dir():
                    # Copy only canonical stage outputs; reject linked escapes.
                    for child in source.rglob("*"):
                        contained_path(original, child)
                    shutil.copytree(str(source), str(destination / relative))
                elif source.is_file():
                    shutil.copy2(str(source), str(destination / relative))
            paths = [str(destination / contained_path(original, path).relative_to(original))
                     for path in record["artifacts"]]
            record.update(artifacts=paths, artifact_sha256={path: file_hash(path) for path in paths})
        write_json(destination / "manifest.json", inherited)
        resolved.update(dataset_dir=str(destination), dataset_id=self.task_id, dataset_manifest=inherited)
        self.emit("log", "历史数据集保持不变，已建立迁移后继承数据集", data={
            "dataset_id": self.task_id, "source_dataset_id": manifest["dataset_id"],
            "dataset_dir": str(destination)})
        return inherited

    def dataset_stage(self, name, resolved, samples, overlay, env, runtime, manifest):
        destination = contained_path(self.request["project_path"], resolved["dataset_dir"])
        directory = contained_path(self.request["project_path"], self.task_dir / "stages" / name)
        if manifest.get("stages", {}).get(name, {}).get("validated"):
            raise ValueError("该数据集的%s阶段已完成；请新建格式化运行，避免把旧产物当成本次结果。" % name)
        self.stage = name
        self.emit("progress", {"1a": "文本与BERT特征", "1b": "HuBERT与音频特征", "1c": "语义Token提取"}[name])
        if directory.exists():
            raise ValueError("本次阶段临时目录已存在，拒绝覆盖：%s" % directory)
        directory.mkdir(parents=True, exist_ok=False)
        # A failed or cancelled attempt remains private to its task. Only a
        # completely verified stage is committed to the shared dataset run.
        stage_paths = {"1a": ["2-name2text.txt", "3-bert"], "1b": ["4-cnhubert", "5-wav32k", "7-sv_cn"],
                       "1c": ["6-name2semantic.tsv"]}[name]
        if name == "1c":
            shutil.copytree(str(destination / "4-cnhubert"), str(directory / "4-cnhubert"))
        gpu_key = {"1a": "gpu_1a", "1b": "gpu_1b", "1c": "gpu_1c"}[name]
        devices = resolved[gpu_key].split("-")
        stages = ["GPT_SoVITS/prepare_datasets/1-get-text.py"] if name == "1a" else ["GPT_SoVITS/prepare_datasets/2-get-hubert-wav32k.py"] if name == "1b" else ["GPT_SoVITS/prepare_datasets/3-get-semantic.py"]
        if name == "1b" and "Pro" in self.request["gsv_version"]:
            stages.append("GPT_SoVITS/prepare_datasets/2-get-sv.py")
        input_snapshot = self.task_dir / "input.list"
        with input_snapshot.open("w", encoding="utf-8") as handle:
            handle.write("\n".join("%s|%s|%s|%s" % (sample["path"], sample["speaker_label"], sample["language"], sample["text"])
                                   for sample in samples) + "\n")
        base_env = dict(env, inp_text=str(input_snapshot), inp_wav_dir="", exp_name=self.request["parameters"].get("experiment_name", ""),
                        opt_dir=str(directory), bert_pretrained_dir=resolved["bert_path"], cnhubert_base_dir=resolved["ssl_path"],
                        pretrained_s2G=resolved["pretrained_g"], s2config_path=resolved["template"], sv_path=resolved["sv_path"],
                        is_half=str(runtime["is_half"]))
        native = bool(resolved.get("local_gsv_source"))
        if native and self.request["gsv_version"] != "v1" and name == "1a" and any(sample["language"].lower() == "zh" for sample in samples):
            # Upstream chinese2 reads this path relative to cwd, while its tmp tensors
            # are also written to cwd. Expose only the existing G2PW model directory.
            relative = Path("GPT_SoVITS/text/G2PWModel")
            model = Path(resolved["shared_root"]) / relative
            if not model.is_dir():
                raise FileNotFoundError("原生中文前端缺少本地 G2PW 模型：" + str(model))
            model_link = self.task_dir / "scratch" / relative
            model_link.parent.mkdir(parents=True, exist_ok=True)
            link_directory(model, model_link)
        for script in stages:
            specs = [(self.script_command(overlay, script),
                      {"i_part": str(part), "all_parts": str(len(devices)),
                       "_CUDA_VISIBLE_DEVICES": env["CUDA_VISIBLE_DEVICES"] if native else device})
                     for part, device in enumerate(devices)]
            self.run_children(specs, resolved["runtime_python"], base_env)
        if name in ("1a", "1c"):
            stem, suffix, target = ("2-name2text-", ".txt", "2-name2text.txt") if name == "1a" else ("6-name2semantic-", ".tsv", "6-name2semantic.tsv")
            lines = [] if name == "1a" else ["item_name\tsemantic_audio"]
            for part in range(len(devices)):
                shard = directory / (stem + str(part) + suffix)
                if not shard.is_file():
                    raise ValueError("缺少本次GSV分片：%s" % shard)
                lines += [line for line in shard.read_text(encoding="utf-8").splitlines() if line.strip()]
            # 原实现是没有 fsync 的朴素原子写；门面补上 fsync 并接瞬时句柄重试。
            # 默认 newline=None 与 Path.write_text 的换行转换语义一致。
            write_text_atomic(directory / target, "\n".join(lines) + "\n", encoding="utf-8")
        artifacts = validate_dataset(name, directory, samples, self.request["gsv_version"], tensors=True)
        destination.mkdir(parents=True, exist_ok=True)
        commit_paths = [relative for relative in stage_paths if (directory / relative).exists()]
        if any((destination / relative).exists() for relative in commit_paths):
            raise ValueError("目标数据集已有该阶段产物，拒绝覆盖；请启动新的格式化运行")
        committed = []
        incomplete_rollback = []
        try:
            for relative in commit_paths:
                self.check_cancel()
                # 提交失败只是「这一条没提交」：committed 还没登记它，回滚不会碰它，
                # 重试的收益是省掉整阶段重跑；真正会污染数据集的是下面的回滚。
                retry_on_transient_handle(
                    lambda relative=relative: os.replace(str(directory / relative),
                                                          str(destination / relative)))
                committed.append(relative)
            final_artifacts = [str(destination / Path(path).relative_to(directory)) for path in artifacts]
            record = {"validated": True, "task_id": self.task_id, "completed_at": utc_now(),
                      "artifacts": final_artifacts, "artifact_sha256": {path: file_hash(path) for path in final_artifacts},
                      "resolved_device": self.resolved_device, "device_evidence_dir": str(self.task_dir / "device_evidence")}
            manifest.setdefault("stages", {})[name] = record
            write_json(destination / "manifest.json", manifest)
        except BaseException as original:
            manifest.get("stages", {}).pop(name, None)
            for relative in reversed(committed):
                try:
                    # 回滚失败会把已提交文件留在目标数据集，循环中断还会让后面的文件
                    # 全部滞留——这是半提交污染，比单条提交失败严重得多，所以这条
                    # replace 比提交那条更需要重试；单条失败只登记，不中断其余回滚。
                    retry_on_transient_handle(
                        lambda relative=relative: os.replace(str(destination / relative),
                                                              str(directory / relative)))
                except BaseException as rollback_error:
                    incomplete_rollback.append({"relative": relative, "error": repr(rollback_error)})
            if incomplete_rollback:
                # 回滚自身失败绝不能盖掉 original：残留清单同时挂到事件与异常上，
                # 随后仍然原样抛出原始异常，真因（例如 manifest 写入失败）不被遮蔽。
                detail = {"stage": name, "incomplete_rollback": incomplete_rollback,
                          "committed": list(committed)}
                message = "阶段 %s 回滚未完成，目标数据集可能残留已提交文件：%s" % (
                    name, "、".join(row["relative"] for row in incomplete_rollback))
                try:
                    self.emit("log", message, data=detail)
                except BaseException:
                    pass
                try:
                    original.rollback_incomplete = detail
                except BaseException:
                    pass
            raise
        self.emit("progress", name.upper() + "产物已校验", 1., {"dataset_id": manifest["dataset_id"], "outputs": final_artifacts})

    def resume_checkpoints(self, resolved):
        previous = self.request.get("resume_from")
        if not previous:
            return
        from .project_relocation import resolve_project_path
        source_dir = resolve_project_path(self.request["project_path"], previous)
        old = read_json(source_dir / "request.json")
        if resolve_project_path(self.request["project_path"], old["project_path"]) != Path(self.request["project_path"]).resolve():
            raise ValueError("续训项目路径不属于当前迁移链")
        for key in ("kind", "project_id", "speaker_id", "gsv_version"):
            if old.get(key) != self.request.get(key):
                raise ValueError("续训身份与原任务不一致：%s" % key)
        old_model = model_root(dict(old, project_path=self.request["project_path"]))
        run = read_json(old_model / "run.json")
        if run.get("backend_bundle_id", "legacy-20250604") != resolved.get("backend_bundle_id", "legacy-20250604"):
            raise ValueError("续训后端包与原任务不同，不能跨版本恢复")
        if run.get("source_fingerprint") != resolved.get("source_fingerprint"):
            raise ValueError("续训源码指纹与原任务不同，不能静默跨包恢复")
        if run.get("dataset_id") != resolved["dataset_id"] or run.get("input_signature") != resolved["input_signature"]:
            raise ValueError("续训数据集与原任务不一致")
        if self.request["kind"] == "sovits_train" and is_lora_version(self.request["gsv_version"]):
            if old["parameters"].get("lora_rank", 32) != self.request["parameters"].get("lora_rank", 32):
                raise ValueError("续训LoRA秩与原任务不一致")
        old_parameters = dict(old["parameters"])
        new_parameters = dict(self.request["parameters"])
        from .project_relocation import model_identity_view
        old_project_hashes = model_identity_view(self.request['project_path'], run.get('base_model_hashes'))
        for key, rows in (old_project_hashes or {}).items():
            if key in old_parameters and len(rows) == 1:
                # Keep bundle-relative settings relative; only resolve a saved
                # project model address when its bytes have been verified.
                if Path(str(old_parameters[key])).is_absolute():
                    old_parameters[key] = rows[0]['path']
        if Path(old["inputs"]["gsv_root"]).resolve() != Path(self.request["inputs"]["gsv_root"]).resolve():
            old_parameters, _changes = relocate_parameters(old_parameters, resolved.get("shared_root", resolved["gsv_root"]), verify=True)
            # Paths alone do not prove the base weights used by old training.
            # Older runs lacking byte identities are safely blocked.
            old_hashes = run.get("base_model_hashes")
            keys = ("pretrained_gpt",) if self.request["kind"] == "gpt_train" else ("pretrained_g",) if is_lora_version(self.request["gsv_version"]) else ("pretrained_g", "pretrained_d")
            if not old_hashes:
                raise ValueError("历史训练未保存底模字节身份，不能证明迁移后可安全续训；请新建训练任务")
            current = {key: [{"path": resolved[key], "size": Path(resolved[key]).stat().st_size,
                             "mtime_ns": Path(resolved[key]).stat().st_mtime_ns,
                             "sha256": file_hash(resolved[key])}] for key in keys}
            if not model_identities_match(old_hashes, current, resolved.get("shared_root", resolved["gsv_root"]), old_hashes,
                                          run.get("source_fingerprint")):
                raise ValueError("迁移后的续训底模内容与原任务不一致")
        # The final total epoch may increase; other training settings stay fixed.
        for key in ("sovits_epochs", "gpt_epochs"):
            old_parameters.pop(key, None)
            new_parameters.pop(key, None)
        # The frozen list of save epochs grows with the requested total. Its
        # originating mode and interval must still agree on both requests.
        for params in (old_parameters, new_parameters):
            policy = params.get("weight_save_policy")
            if policy:
                params["weight_save_policy"] = policy["mode"]
        if old_parameters != new_parameters:
            raise ValueError("续训参数须与原任务一致（可以增加总轮数）")
        checkpoint_dir = old_model / "checkpoints"
        suffix = ".pth" if self.request["kind"] == "sovits_train" else ".ckpt"
        files = [path for path in checkpoint_dir.rglob("*" + suffix) if path.is_file() and path.stat().st_size]
        if not files:
            raise ValueError("原任务没有可恢复的完整检查点")
        import torch
        if self.request["kind"] == "sovits_train":
            generators = [path for path in files if path.name.startswith("G_")]
            discriminators = [path for path in files if path.name.startswith("D_")]
            if not generators or not is_lora_version(self.request["gsv_version"]) and not discriminators:
                raise ValueError("SoVITS续训缺少对应G/D检查点")
            relevant = [max(generators, key=lambda item: int(''.join(filter(str.isdigit, item.name))))]
            if not is_lora_version(self.request["gsv_version"]):
                relevant.append(max(discriminators, key=lambda item: int(''.join(filter(str.isdigit, item.name)))))
            epochs = []
            for checkpoint in relevant:
                saved = torch.load(str(checkpoint), **_CHECKPOINT_LOAD)
                if not {"model", "optimizer", "iteration", "learning_rate"}.issubset(saved) or not saved["model"] or not saved["optimizer"]:
                    raise ValueError("SoVITS检查点缺少完整模型与优化器状态")
                epochs.append(int(saved["iteration"]))
            if len(set(epochs)) != 1 or int(self.request["parameters"]["sovits_epochs"]) <= epochs[0]:
                raise ValueError("检查点轮次不一致，或总轮数未高于已完成轮次")
            self.training_start_epoch = epochs[0] + 1
        else:
            completed = []
            for checkpoint in files:
                saved = torch.load(str(checkpoint), **_CHECKPOINT_LOAD)
                if not {"state_dict", "optimizer_states", "epoch", "global_step"}.issubset(saved) or not saved["optimizer_states"]:
                    raise ValueError("GPT检查点缺少完整训练状态")
                if int(self.request["parameters"]["gpt_epochs"]) <= int(saved["epoch"])+1:
                    raise ValueError("GPT续训总轮数必须高于检查点已完成轮次")
                completed.append(int(saved["epoch"]) + 1)
            self.training_start_epoch = max(completed) + 1
        for path in files:
            target = Path(resolved["model_dir"]) / "checkpoints" / path.relative_to(checkpoint_dir)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(path), str(target))
        self.log("原任务检查点已复制到本次私有目录；原运行目录保持不变。")

    def train(self, resolved, samples, overlay, env, runtime, fingerprint):
        from .project_paths import project_layout, trained_export_directory
        import yaml
        directory = Path(resolved["dataset_dir"])
        validate_dataset("gpt" if self.request["kind"] == "gpt_train" else "all",
                         directory, samples, self.request["gsv_version"])
        manifest = resolved["dataset_manifest"]
        if manifest.get("source_fingerprint") != fingerprint:
            from .bundles import compatible_local_source, request_bundle
            if not compatible_local_source(request_bundle(self.request), manifest.get("source_fingerprint")):
                raise ValueError("数据集由不同GSV源码生成，需重新核对或格式化")
        from .preflight import required_dataset_stages
        for stage in required_dataset_stages(self.request["kind"]):
            for path, expected in manifest["stages"][stage].get("artifact_sha256", {}).items():
                if self.request["kind"] == "gpt_train" and stage == "1a" and Path(path).name != "2-name2text.txt":
                    continue
                from .project_relocation import resolve_project_path
                path = resolve_project_path(self.request["project_path"], path)
                if not Path(path).is_file() or file_hash(path) != expected:
                    raise ValueError("已确认的数据集产物被修改：%s" % path)
        previous = model_root(self.request)
        if previous.exists():
            raise ValueError("本次模型运行目录已存在，拒绝覆盖：%s" % previous)
        self.model_dir = new_run_directory(self.request, training=True, reserve=True)
        resolved["model_dir"] = str(self.model_dir)
        (self.model_dir / "checkpoints").mkdir(parents=True, exist_ok=False)
        export_dir = (self.model_dir / "exports" if project_layout(self.request["project_path"]) == 1
                      else trained_export_directory(self.request))
        export_dir.mkdir(parents=True, exist_ok=False)
        run = {"schema_version": 1, "task_id": self.task_id, "kind": self.request["kind"],
               "request": self.request, "dataset_id": resolved["dataset_id"], "dataset_dir": str(directory),
               "input_signature": resolved["input_signature"], "source_fingerprint": fingerprint,
               "backend_bundle_id": resolved.get("backend_bundle_id", "legacy-20250604"),
               "state": "running", "created_at": utc_now(), "relocation": self.request.get("relocation", {})}
        run["resolved_device"] = self.resolved_device
        keys = ("pretrained_gpt",) if self.request["kind"] == "gpt_train" else ("pretrained_g",) if is_lora_version(self.request["gsv_version"]) else ("pretrained_g", "pretrained_d")
        run["base_model_hashes"] = {key: [{"path": resolved[key], "size": Path(resolved[key]).stat().st_size,
                                "mtime_ns": Path(resolved[key]).stat().st_mtime_ns,
                                "sha256": file_hash(resolved[key])}] for key in keys}
        write_json(self.model_dir / "run.json", run)
        self.resume_checkpoints(resolved)
        template_path = Path(resolved["template"])
        template = read_json(template_path) if template_path.suffix == ".json" else yaml.safe_load(template_path.read_text(encoding="utf-8"))
        config = build_training_config(self.request, resolved, runtime, template)
        native = bool(resolved.get("local_gsv_source"))
        if native:
            policy = self.request["parameters"].get("weight_save_policy")
            gpt = self.request["kind"] == "gpt_train"
            interval_key = "save_every_n_epoch" if gpt else "save_every_epoch"
            if policy and policy["mode"] == "manual":
                config["train"][interval_key] = 1
                config["train"]["if_save_every_weights"] = True
            total_epochs = int(config["train"]["epochs"])
            if total_epochs % int(config["train"][interval_key]) or not config["train"]["if_save_every_weights"]:
                raise ValueError("原生训练脚本仅在保存周期导出推理权重。请开启权重保存，并选择包含末轮的保存间隔。")
            if not gpt:
                # Upstream reads features AND writes logs_s2_* under data.exp_dir.
                # Project only its immutable inputs into this run's private directory.
                data_view = self.task_dir / "s2_input"
                data_view.mkdir()
                # The native logger opens exp_dir/train.log; keep the existing
                # project Loss reader's path bound to exactly that same file.
                train_log = self.model_dir / "checkpoints" / "train.log"
                train_log.touch()
                os.link(train_log, data_view / "train.log")
                shutil.copyfile(directory / "2-name2text.txt", data_view / "2-name2text.txt")
                for name in ("4-cnhubert", "5-wav32k", "7-sv_cn"):
                    if (directory / name).is_dir():
                        link_directory(directory / name, data_view / name)
                version = self.request["gsv_version"]
                logs = "logs_s2_" + version
                if is_lora_version(version):
                    logs += "_lora_" + str(config["train"]["lora_rank"])
                link_directory(self.model_dir / "checkpoints", data_view / logs)
                config["data"]["exp_dir"] = str(data_view)
                config["train"]["gpu_numbers"] = (str(self.resolved_device["physical_index"])
                                                   if self.resolved_device["mode"] == "cuda" else "")
        if self.request.get("resume_from"):
            spec = self.task_dir / "resume_validation.json"
            write_json(spec, {"mode": "resume", "request": self.request, "config": config,
                              "checkpoints": self.checkpoint_data()["checkpoints"], "overlay": str(overlay)})
            self.stage = "verify_checkpoint"
            self.emit("progress", "验证续训检查点的模型结构与训练状态")
            self.run_children([([str(worker_script("verify_weights")), "--spec", str(spec)], {})],
                              resolved["runtime_python"], env)
        if self.request["kind"] == "sovits_train":
            config_path = self.task_dir / "s2.json"
            write_text_atomic(config_path, json.dumps(config, ensure_ascii=True, indent=2), encoding="ascii")
            arguments = ["--config", str(config_path)]
            total = config["train"]["epochs"]
        else:
            config_path = self.task_dir / "s1.yaml"
            # Upstream reads both private configs with the platform code page.
            write_text_atomic(config_path, yaml.safe_dump(config, allow_unicode=False, sort_keys=False), encoding="ascii")
            arguments = ["--config_file", str(config_path)]
            total = config["train"]["epochs"]
            env = dict(env, _CUDA_VISIBLE_DEVICES=env["CUDA_VISIBLE_DEVICES"] if native else resolved["gpu_gpt"].replace("-", ","))
        self.stage = self.request["kind"]
        self.emit("progress", "开始真实%s训练" % ("SoVITS" if self.stage == "sovits_train" else "GPT"))
        train_start = time.time()
        evidence_dir = self.task_dir / "training_evidence"
        evidence_dir.mkdir(exist_ok=False)
        env = dict(env, VOICEWT_TRAINING_EVIDENCE_DIR=str(evidence_dir),
                   VOICEWT_TRAINING_TASK_ID=self.task_id,
                   VOICEWT_TRAINING_START_EPOCH=str(self.training_start_epoch),
                   VOICEWT_TRAINING_RESUME_REQUIRED="1" if self.request.get("resume_from") else "0")
        env["VOICEWT_WEIGHT_MANIFEST"] = str(self.task_dir / "inference_weights.jsonl")
        env["VOICEWT_WEIGHT_EXPORT_ROOT"] = str(export_dir)
        policy = self.request.get("parameters", {}).get("weight_save_policy")
        if policy is not None:
            env["VOICEWT_WEIGHT_SAVE_POLICY"] = json.dumps(policy)
        else:
            env.pop("VOICEWT_WEIGHT_SAVE_POLICY", None)
        script = training_entry(self.request["gsv_version"], self.request["kind"])
        self.run_children([(self.script_command(overlay, script, arguments), {})],
                          resolved["runtime_python"], env, epoch_total=total)
        self.check_cancel()
        exports, checkpoints = validate_fresh_exports(self.model_dir, self.request["kind"], train_start, export_dir=export_dir)
        spec = {"mode": "final", "request": self.request, "config": config,
                "exports": exports, "checkpoints": checkpoints, "overlay": str(overlay),
                "evidence_dir": str(evidence_dir), "start_epoch": self.training_start_epoch,
                "num_devices": len(resolved["gpu_gpt" if self.request["kind"] == "gpt_train" else "gpu_sovits"].split("-")),
                "native": native, "output": str(self.task_dir / "training_validation.json")}
        write_json(self.task_dir / "weight_validation.json", spec)
        return self._verify_training(resolved, env, spec, config_path, train_start=train_start)

    def _reverify_training(self):
        from .bundles import request_bundle, request_runtime_identity
        from .local_gsv import require_local_output_outside
        from .training_weights import original_training_check
        self.stage = "verify_weights"
        state = read_json(self.task_dir / "state.json")
        # On Windows the venv launcher stays in the job as the interpreter's parent.
        owner = state.get("pid")
        venv_child = os.name == "nt" and sys.prefix != sys.base_prefix and owner == os.getppid()
        if ((owner != os.getpid() and not venv_child) or state["result_data"].get("verification_only") is not True
                or dict(state["request"], retry_of=state.get("retry_of", "")) != self.request):
            raise ValueError("复核与当前队列任务不一致。")
        bundle = request_bundle(self.request)
        request_runtime_identity(self.request, bundle)
        if not bundle.local_source or Path(sys.executable).resolve() != bundle.runtime_python.resolve():
            raise ValueError("复核解释器与原训练的 GSV 来源不一致。")
        require_local_output_outside(bundle.local_source, self.request["project_path"])
        isolate_source_imports(bundle.local_source)
        self.model_dir, run, spec, config_path = original_training_check(self.request, self.task_dir, bundle)
        self.resolved_device = run["resolved_device"]
        resolved = dict(gsv_root=bundle.source_root, shared_root=bundle.shared_root,
                        runtime_python=str(bundle.runtime_python), local_gsv_source=bundle.local_source,
                        backend_bundle_id=bundle.bundle_id, dataset_id=run["dataset_id"], dataset_dir=run["dataset_dir"])
        key = "pretrained_gpt" if self.request["kind"] == "gpt_train" else "pretrained_g"
        resolved[key] = run["base_model_hashes"][key][0]["path"]
        return self._verify_training(resolved, self.environment(bundle.source_root, resolved), spec, config_path)

    def _verify_training(self, resolved, env, spec, config_path, *, train_start=None):
        from .training_weights import training_file_stamps
        self.stage = "verify_weights"
        self.emit("progress", "使用原任务复核末轮权重与检查点，不重新训练" if train_start is None else
                  "使用GSV运行环境验证新导出权重可加载性")
        exports, checkpoints = spec["exports"], spec["checkpoints"]
        verification_path = self.task_dir / "training_validation.json"
        previous = verification_path.stat() if verification_path.exists() else None
        files = training_file_stamps(exports + checkpoints)
        self.run_children([([str(worker_script("verify_weights")), "--spec",
                             str(self.task_dir / "weight_validation.json"), "--spec-hash", object_hash(spec)], {})],
                          resolved["runtime_python"], env)
        self.check_cancel()
        if previous is not None and os.path.samestat(previous, verification_path.stat()):
            raise ValueError("末轮复核未写入本次验证回执，未登记模型")
        receipt = read_json(verification_path)
        if (not receipt.get("validated") or receipt.get("completed_epochs") != spec["config"]["train"]["epochs"]
                or not receipt.get("finite_weights") or not receipt.get("checkpoint_export_match")
                or receipt["final_export"] not in exports or receipt["final_checkpoint"] not in checkpoints):
            raise ValueError("未取得指定末轮的完整训练证据，未登记模型")
        # Only a fresh training run names its exports. Recovery never moves a
        # user's existing weights. Preserve renamed paths for a storage retry.
        if train_start is not None:
            from .readable_model_exports import name_verified_exports
            named, receipt = name_verified_exports(self.request, exports, receipt)
            if named != exports:
                files = {**{new: files[old] for old, new in zip(exports, named)},
                         **{path: files[path] for path in checkpoints}}
                exports = named
                write_json(self.task_dir / "weight_validation.json", dict(spec, exports=exports))
            write_json(verification_path, receipt)
        records = [{"task_id": self.task_id, "kind": self.request["kind"], "gsv_version": self.request["gsv_version"],
                    "backend_bundle_id": resolved.get("backend_bundle_id", "legacy-20250604"),
                    "speaker_id": self.request["speaker_id"], "project_id": self.request["project_id"],
                    "dataset_id": resolved["dataset_id"], "path": path, "sha256": file_hash(path),
                    "verified_loadable": True, "created_at": utc_now(), "resolved_device": self.resolved_device,
                    "epoch": receipt.get("export_epochs", {}).get(path),
                    "final": path == receipt["final_export"],
                    "training_validation": str(verification_path),
                    "base_model": resolved["pretrained_g"] if self.request["kind"] == "sovits_train" else resolved["pretrained_gpt"]}
                   for path in exports]
        self.check_cancel()
        # Only the job owner may publish, after all children exit and cancel is ruled out.
        return {"validated": True, "outputs": exports + checkpoints, "exports": exports,
                "checkpoints": checkpoints, "model_records": records, "model_dir": str(self.model_dir),
                "dataset_id": resolved["dataset_id"], "dataset_dir": str(resolved["dataset_dir"]), "resumable": True,
                "training_files": files, "elapsed_seconds": time.time() - train_start if train_start else None,
                "config_path": str(config_path), "training_validation": receipt,
                "final_export": receipt["final_export"], "final_checkpoint": receipt["final_checkpoint"],
                "completed_epochs": receipt["completed_epochs"], "resolved_device": self.resolved_device,
                "device_evidence_dir": str(self.task_dir / "device_evidence")}

    def inference(self, resolved, overlay, env):
        from .inference import publish_pair
        from .project_paths import inference_output_directory, compact_storage
        output = contained_path(self.request["project_path"], inference_output_directory(self.request))
        if output.exists() and not compact_storage(self.request["project_path"]):
            raise ValueError("本次推理目录已存在，拒绝覆盖")
        result_path = self.task_dir / "inference_result.json"
        spec = self.task_dir / "inference_spec.json"
        write_json(spec, {"request": self.request, "overlay": str(overlay),
                          "output_dir": str(output), "result_path": str(result_path),
                          "checkpoint_path": str(self.task_dir / "inference_checkpoint.json"),
                          "resolved_device": self.resolved_device})
        self.stage = "inference_model_load"
        self.emit("progress", "加载已冻结的%s模型组合" % self.request["gsv_version"])
        try:
            self.run_children([([str(worker_script("inference")), "--spec", str(spec)], {})],
                              resolved["runtime_python"], env)
        except Exception:
            checkpoint = self.task_dir / "inference_checkpoint.json"
            if result_path.is_file() or checkpoint.is_file():
                self.inference_failure_result = read_json(result_path if result_path.is_file() else checkpoint)
            raise
        self.check_cancel()
        result = read_json(result_path)
        if result.get("outcome") == "paused":
            return result
        if not result.get("validated"):
            raise ValueError("本次推理音频未完整验证，未登记可用组合")
        if result.get("outcome", "succeeded") == "succeeded" and result.get("verified_synthesis"):
            publish_pair(self.request, result)
        elif result.get("outcome") != "partial":
            raise ValueError("推理结果既未全部成功也不是有效部分结果")
        self.check_cancel()
        return result

    @project_writer('self', 'request.project_path')
    def execute(self, *, reverify=False):
        self.wait_start()
        self.task_dir.mkdir(parents=True, exist_ok=True)
        (self.task_dir / "scratch").mkdir(exist_ok=True)
        self.log_handle = self.log_path.open("a", encoding="utf-8")
        message = "ASR 后台任务已开始" if self.request["kind"] == "asr" else "GSV后台任务已开始"
        if reverify:
            self.stage = "verify_weights"
            message = "开始独立复核原训练权重"
        self.emit("started", message, data={"log_path": str(self.log_path)})
        if self.request.get("relocation", {}).get("references"):
            self.stage = "tool_relocation_validation"
            self.emit("progress", "验证已迁移工具文件的实际SHA-256与冻结模型引用")
        validate_request_relocation(self.request)
        self.check_cancel()
        if reverify:
            result = self._reverify_training()
            self.check_cancel()
            write_json(self.task_dir / "result.json", result)
            self.emit("result", "原任务末轮权重与检查点复核通过", 1., result)
            return
        check = inspect_request(self.request, decode=True)
        if not check["ok"]:
            if self.request.get("kind") == "inference" and check.get("error_category") == "input":
                from .inference import InferenceInputError
                raise InferenceInputError("\n".join(check["errors"]))
            raise ValueError("\n".join(check["errors"]))
        resolved = check["resolved"]
        resolved["runtime_python"] = check["runtime_python"]
        local_source = resolved.get("local_gsv_source")
        if Path(sys.executable).resolve() != Path(resolved["runtime_python"]).resolve():
            raise ValueError("后台解释器与本次任务冻结的运行环境不一致。")
        standalone = resolved.get("standalone_asr", False)
        isolate_source_imports(self.request["inputs"]["asr_runtime"] if standalone else local_source)
        if self.request["kind"] == "asr":
            from .asr import execute_asr, asr_purpose, REFERENCE_TEXT
            resolved["frozen_items"] = check["samples"]
            env = self.environment(self.task_dir, resolved)
            for key, value in env.items():
                if key in ("HF_HOME", "HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_DATASETS_OFFLINE",
                           "TORCH_HOME", "NUMBA_CACHE_DIR", "MPLCONFIGDIR", "TORCH_EXTENSIONS_DIR", "TEMP", "TMP",
                           "HF_HUB_CACHE", "MODELSCOPE_CACHE", "XDG_CACHE_HOME"):
                    os.environ[key] = value
            result = execute_asr(self, resolved, env)
            self.check_cancel()
            write_json(self.task_dir / "result.json", result)
            message = ("参考候选文本已生成，请试听校对后采用" if asr_purpose(self.request) == REFERENCE_TEXT else
                       "ASR部分成功，请检查失败条目" if result["outcome"] == "partial" else "ASR标注已生成")
            self.emit("result", message, 1., result)
            return
        if local_source and self.request["kind"] == "inference":
            raise ValueError("本地 GSV 推理须通过 Vocalis 管理的 API v2 会话提交。")
        self.prepare_device(resolved)
        if local_source:
            overlay = Path(local_source["root"]).resolve()
            fingerprint = local_source["source_fingerprint"]
        else:
            overlay, fingerprint = make_overlay(resolved["gsv_root"], self.task_dir,
                                                verified_source=resolved.pop("source_verification", None),
                                                request=self.request)
        env = self.environment(overlay, resolved)
        for key, value in env.items():
            if key in ("NLTK_DATA", "OPEN_JTALK_DICT_DIR", "HF_HOME", "HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_DATASETS_OFFLINE",
                       "TORCH_HOME", "NUMBA_CACHE_DIR", "MPLCONFIGDIR", "TORCH_EXTENSIONS_DIR", "TEMP", "TMP",
                       "CUDA_VISIBLE_DEVICES", "CUDA_DEVICE_ORDER", "VOICEWT_DEVICE_INFO", "VOICEWT_DEVICE_MASK",
                       "VOICEWT_DEVICE_EVIDENCE_DIR", "VOICEWT_TRAINING_TASK_ID"):
                os.environ[key] = value
        install_dll_directories(resolved["gsv_root"], local_source=local_source)
        runtime = self.runtime_probe()
        env.update(execution_environment(self.resolved_device))
        write_json(self.task_dir / "resolved_device.json", self.resolved_device)
        runtime["runtime_locations"] = runtime_locations(resolved["gsv_root"], local_source=local_source)
        write_json(self.task_dir / "runtime.json", runtime)
        self.log("运行环境：" + json.dumps(runtime, ensure_ascii=False))
        if self.request["kind"] == "inference":
            result = self.inference(resolved, overlay, env)
            self.check_cancel()
            write_json(self.task_dir / "result.json", result)
            message = ("批量生成已暂停：" + result.get("pause_reason", "整体故障")) if result.get("outcome") == "paused" else "部分文本合成完成" if result.get("outcome") == "partial" else "本次模型组合已完成真实推理验证"
            self.emit("result", message, result.get("stats", {}).get("processed", 1) / max(1, result.get("stats", {}).get("total", 1)), result)
            return
        self.resolve_devices(resolved, runtime)
        if self.request["kind"] in ("sovits_train", "gpt_train"):
            result = self.train(resolved, check["samples"], overlay, env, runtime, fingerprint)
        else:
            samples = []
            for sample in check["samples"]:
                self.check_cancel()
                samples.append(dict(sample, sha256=file_hash(sample["path"])))
            model_hashes = self.model_hashes(resolved)
            manifest = resolved.get("dataset_manifest")
            if manifest:
                from .project_relocation import model_identity_view
                old_hashes = model_identity_view(self.request['project_path'], manifest.get('model_hashes'))
                if not model_identities_match(old_hashes, model_hashes,
                        resolved.get("shared_root", resolved["gsv_root"]), manifest.get("model_hashes"), manifest.get("source_fingerprint")):
                    raise ValueError("数据集使用的底模或特征模型已改变；请重新格式化")
                if manifest.get("sample_hashes") != {sample["name"]: sample["sha256"] for sample in samples}:
                    raise ValueError("原音频内容已改变；请重新格式化")
            if manifest and model_identity_view(self.request['project_path'], manifest.get('model_identity'), manifest.get('model_hashes')) != resolved["model_identity"]:
                manifest = self.fork_relocated_dataset(resolved, manifest, samples, model_hashes)
            if manifest is None:
                directory = dataset_root(self.request, resolved["dataset_id"])
                if directory.exists():
                    raise ValueError("数据集ID已被其他输入使用；请开始新的格式化运行")
                resolved["dataset_dir"] = str(new_run_directory(self.request, reserve=True))
                manifest = {"schema_version": 1, "dataset_id": resolved["dataset_id"],
                            "backend_bundle_id": resolved.get("backend_bundle_id", "legacy-20250604"),
                            "gsv_version": self.request["gsv_version"], "project_id": self.request["project_id"],
                            "speaker_id": self.request["speaker_id"], "created_at": utc_now(),
                            "input_signature": sample_signature(check["samples"]),
                            "sample_hashes": {sample["name"]: sample["sha256"] for sample in samples},
                            "samples": samples, "model_identity": resolved["model_identity"],
                            "model_hashes": model_hashes, "source_fingerprint": fingerprint, "stages": {}}
            stages = ["1a", "1b", "1c"] if self.request["kind"] == "dataset_all" else [self.request["kind"][-2:]]
            for stage in stages:
                if stage == "1c" and not manifest.get("stages", {}).get("1b", {}).get("validated"):
                    raise ValueError("1C须先完成同一数据集的1B")
                self.dataset_stage(stage, resolved, samples, overlay, env, runtime, manifest)
            result = {"validated": True, "dataset_id": resolved["dataset_id"], "dataset_dir": resolved["dataset_dir"],
                      "manifest_path": str(Path(resolved["dataset_dir"]) / "manifest.json"),
                      "outputs": [path for stage in stages for path in manifest["stages"][stage]["artifacts"]],
                      "stages": manifest["stages"]}
        # No result is emitted if cancellation arrived during final validation.
        self.check_cancel()
        result["resolved_device"] = self.resolved_device
        write_json(self.task_dir / "result.json", result)
        self.emit("result", "本次任务新产物已验证", 1., result)

    def failure(self, exc, *, cancelled=None):
        if cancelled is None:
            cancelled = isinstance(exc, Cancelled) or self.cancelled.is_set()
        data = dict(self.checkpoint_data(), cancelled=cancelled, log_path=str(self.log_path))
        if getattr(self, "inference_failure_result", None):
            data.update(self.inference_failure_result)
        if self.request.get("kind") == "inference":
            from .inference import InferenceInputError, inference_checkpoint, inference_input_failure, validate_inference_items
            path = self.task_dir / "inference_checkpoint.json"
            try:
                saved = data if data.get("items") else read_json(path) if path.is_file() else inference_checkpoint(self.request)
                if not cancelled and (isinstance(exc, InferenceInputError) or saved.get("error_category") == "input"):
                    saved = inference_input_failure(self.request, saved, str(exc))
                else:
                    saved = validate_inference_items(self.request, saved)
                state = "cancelled" if cancelled else saved.get("outcome") if saved.get("outcome") in ("failed", "paused") else "paused"
                saved.update(outcome=state, verified_synthesis=False, inference_verified=False)
                if not cancelled and state == "paused":
                    saved["pause_reason"] = saved.get("pause_reason") or str(exc)
                    saved.setdefault("stage", self.stage)
                write_json(path, saved)
                data.update(saved)
            except (OSError, ValueError, KeyError, TypeError) as recovery_error:
                data["checkpoint_error"] = str(recovery_error)
        if self.request.get("kind") == "asr":
            metadata_path = contained_path(self.request["project_path"],
                speaker_path(self.request["project_path"], self.request["speaker_id"], "dataset") / "annotations" / self.task_id / "metadata.json")
            if metadata_path.is_file():
                metadata = read_json(metadata_path)
                metadata.update(validated=False, outcome="cancelled" if cancelled else "failed",
                                error=str(exc), ended_at=utc_now())
                write_json(metadata_path, metadata)
                data.update(metadata_path=str(metadata_path), manifest_path=str(metadata_path),
                            stats=metadata.get("stats", {}))
        self.emit("error", str(exc), data=data)
        if self.log_handle:
            self.log_handle.write(traceback.format_exc())
            self.log_handle.flush()


def main():
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--request")
    mode.add_argument("--session")
    parser.add_argument("--reverify", action="store_true")
    args = parser.parse_args()
    if args.session:
        from .resident_worker import run_session
        return run_session(args.session)
    try:
        worker = Worker(args.request)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"protocol_version": 1, "kind": "error", "task_id": Path(args.request).parent.name,
                          "stage": "validation", "message": str(exc), "progress": None, "data": {}},
                         ensure_ascii=False), flush=True)
        return 1
    try:
        worker.execute(reverify=args.reverify)
    except BaseException as exc:
        worker.failure(exc)
        return 2 if isinstance(exc, Cancelled) else 1
    finally:
        if worker.log_handle:
            worker.log_handle.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
