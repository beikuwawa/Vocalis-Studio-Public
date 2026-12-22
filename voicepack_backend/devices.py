"""Device inventory and selection. Torch is imported only by the bundle probe.

Compatible with the legacy Python 3.9 runtime; the UI uses the pure functions.
CUDA ordinals are inventory ordinals, never Windows Task Manager GPU numbers.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from functools import lru_cache
from pathlib import Path


class DeviceError(ValueError):
    pass


def legacy_selection(parameters, kind=None):
    """Interpret old fields without writing them or guessing conflicting values."""
    direct = parameters.get("device_selection")
    if direct:
        return dict(direct)
    choices = []
    device = parameters.get("device")
    if device:
        if device == "cpu":
            choices.append(("cpu", None))
        elif device == "auto":
            choices.append(("auto", None))
        elif device == "cuda":
            choices.append(("cuda", 0))
        elif str(device).startswith("cuda:") and str(device)[5:].isdigit():
            choices.append(("cuda", int(str(device)[5:])))
        else:
            raise DeviceError("旧计算设备值无效：%s" % device)
    for key in ("gpu_1a", "gpu_1b", "gpu_1c", "gpu_sovits", "gpu_gpt"):
        value = str(parameters.get(key, "") or "").strip()
        if not value:
            continue
        if not value.isdigit():
            raise DeviceError("旧配置 %s=%s 包含多卡或无效卡号；请明确选择统一计算设备，原配置已保留" % (key, value))
        choices.append(("cuda", int(value)))
    unique = set(choices)
    if len(unique) > 1:
        raise DeviceError("旧训练与推理设备配置存在冲突；请明确选择统一计算设备，原配置已保留")
    mode, index = next(iter(unique)) if unique else ("auto", None)
    selection = {"mode": mode}
    if index is not None:
        selection["cuda_index"] = index
    return selection


def selection_from_request(request):
    selection = request.get("device_selection") or request.get("parameters", {}).get("device_selection")
    return dict(selection) if selection else legacy_selection(request.get("parameters", {}), request.get("kind"))


def cuda_uuid(value):
    """Canonical full GPU ID only. CUDA masks may also contain ordinals."""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        if len(raw) == 16:
            return "GPU-" + str(uuid.UUID(bytes=raw)) if any(raw) else None
        value = raw.rstrip(b"\0").decode("ascii", errors="replace")
    text = str(value).strip()
    if text[:4].lower() == "gpu-":
        text = text[4:]
    if not re.fullmatch(r"[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", text):
        return None
    identity = uuid.UUID(text)
    return "GPU-" + str(identity) if identity.int else None


def cuda_runtime_uuid(properties, index):
    identity = cuda_uuid(getattr(properties, "uuid", None))
    if identity:
        return identity
    return _driver_uuid(index, os.environ.get("CUDA_VISIBLE_DEVICES"))


@lru_cache(maxsize=8)
def _driver_uuid(index, visible_mask):
    # One binding per process and visibility mask, including child evidence.
    # Torch 2.0 through 2.4 lack this binding. Ask the initialized driver for
    # this *visible* ordinal, never NVML physical device 0 after remapping.
    import ctypes
    try:
        driver = (ctypes.WinDLL("nvcuda.dll") if sys.platform == "win32"
                  else ctypes.CDLL("libcuda.so.1"))
        device = ctypes.c_int()
        raw = (ctypes.c_ubyte * 16)()
        get_uuid = getattr(driver, "cuDeviceGetUuid_v2", None) or driver.cuDeviceGetUuid
        if not driver.cuDeviceGet(ctypes.byref(device), index) and not get_uuid(raw, device):
            return cuda_uuid(bytes(raw))
    except (AttributeError, OSError):
        pass
    return None


def verify_cuda_uuid(expected, actual, physical, logical, torch_version, cuda_version):
    if actual and actual == expected:
        return
    reason = "实际 UUID 与所选显卡不一致" if actual else "无法核实实际 UUID"
    raise RuntimeError("CUDA 运行时%s；所选 UUID=%s，物理编号=%s，实际 UUID=%s，"
                       "逻辑设备=cuda:%s，PyTorch=%s，CUDA=%s；未切换显卡或 CPU" %
                       (reason, expected, physical if physical is not None else "未知",
                        actual or "不可用", logical, torch_version, cuda_version))


def selection_key(selection):
    mode = selection.get("mode", "auto")
    identity = selection.get("device_id")
    if mode in ("auto", "cuda") and identity:
        return cuda_uuid(identity) or (identity if str(identity).startswith("GPU-") else "")
    index = selection.get("cuda_index")
    if mode == "cuda" and type(index) is int and index >= 0:
        return "cuda:%d" % index
    return mode if mode in ("cpu", "auto") else ""


def resident_device_aliases(resolved):
    if resolved.get("mode") == "cpu":
        return ["cpu"]
    identity = resolved.get("device_id") or ""
    if not identity.startswith("GPU-"):
        return []
    aliases = [identity]
    if resolved["requested"].get("mode", "auto") == "auto":
        aliases.append("auto")
    # A UUID-masked Torch sees logical index 0 on every GPU. Only an index
    # established before masking can match an explicit ordinal from the UI.
    index = resolved.get("routing_cuda_index")
    if index is not None:
        aliases.append("cuda:%d" % index)
    return aliases


def resident_device_matches(selection, resolved):
    return bool(resolved and (selection == resolved["requested"]
                              or selection_key(selection) in resident_device_aliases(resolved)))


def resolve_device(selection, inventory, cpu_supported=True):
    requested = dict(selection or {"mode": "auto"})
    mode = requested.get("mode", "auto")
    if mode not in ("auto", "cuda", "cpu"):
        raise DeviceError("无效计算设备模式：%s" % mode)
    devices = inventory.get("devices", [])
    eligible = [d for d in devices if d.get("verified") is True]
    reason = ""
    chosen = None
    if mode == "cuda":
        identity = requested.get("device_id")
        if identity:
            identity = cuda_uuid(identity) or identity
            matches = [d for d in devices if (cuda_uuid(d.get("device_id")) or d.get("device_id")) == identity]
        else:
            index = requested.get("cuda_index")
            if type(index) is not int or index < 0:
                raise DeviceError("请选择一张真实 CUDA 显卡；不能使用 Windows GPU 编号")
            matches = [d for d in devices if d.get("index") == index]
        if len(matches) != 1:
            raise DeviceError("请求的 CUDA 设备不存在或设备列表已变化；请重新检测并选择。不会回退 CPU")
        chosen = matches[0]
        if not chosen.get("verified"):
            raise DeviceError("请求 CUDA 设备运行验证失败：%s；不会回退 CPU" % chosen.get("error", "CUDA 不可执行"))
    elif mode == "auto":
        if eligible:
            chosen = sorted(eligible, key=lambda d: (-int(d.get("free_bytes") or 0), str(d.get("device_id", ""))))[0]
        else:
            failures = [str(d.get("error")) for d in devices if d.get("error")]
            reason = "自动模式没有通过运行验证的 CUDA 设备，使用 CPU" + ("：" + "; ".join(failures) if failures else "")
    if chosen is None:
        if not cpu_supported or inventory.get("cpu_verified", True) is not True:
            raise DeviceError("此入口或当前运行环境不支持 CPU：%s" % (inventory.get("cpu_error") or reason or "需要 CUDA"))
        return {"schema_version": 1, "requested": requested, "mode": "cpu", "name": "CPU", "device_id": "cpu",
                "physical_index": None, "visible_mask": "-1", "logical_device": "cpu", "total_bytes": 0,
                "free_bytes": 0, "capability": None, "supported_precisions": ["float32"], "reason": reason}
    identity = cuda_uuid(chosen.get("device_id")) or chosen.get("device_id", "")
    # UUID masks do not depend on enumeration order or inherited visibility.
    mask = identity if str(identity).startswith("GPU-") else str(chosen["index"])
    expected = requested.get("inventory_fingerprint")
    if mode == "cuda" and not str(identity).startswith("GPU-") and expected and expected != inventory.get("fingerprint"):
        raise DeviceError("设备没有稳定 UUID，且设备列表已变化；请重新确认显卡")
    return {"schema_version": 1, "requested": requested, "mode": "cuda", "name": chosen["name"],
            "device_id": identity, "physical_index": chosen.get("physical_index", chosen["index"]), "visible_mask": mask, "logical_device": "cuda:0",
            "total_bytes": chosen.get("total_bytes", 0), "free_bytes": chosen.get("free_bytes", 0),
            "capability": chosen.get("capability"), "supported_precisions": chosen.get("supported_precisions", []),
            "reason": reason}


def execution_environment(resolved):
    return {"CUDA_VISIBLE_DEVICES": resolved["visible_mask"], "CUDA_DEVICE_ORDER": "PCI_BUS_ID",
            "VOICEWT_DEVICE_MASK": resolved["visible_mask"],
            "VOICEWT_DEVICE_INFO": json.dumps(resolved, ensure_ascii=False)}


def confirmed_single_nvidia_uuid(expected):
    """A driver hint for pre-masking, never evidence of Torch capability."""
    if sys.platform != "win32" or not isinstance(expected, str):
        return False
    uuid_pattern = r"GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
    if re.fullmatch(uuid_pattern, expected) is None:
        return False
    executable = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvidia-smi.exe"
    if not executable.is_file():
        return False
    try:
        result = subprocess.run([str(executable), "-L"], capture_output=True,
            encoding="utf-8", errors="replace", timeout=2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return False
    rows = result.stdout.strip().splitlines()
    if result.returncode or len(rows) != 1:
        return False
    match = re.fullmatch(r"GPU 0: .+ \(UUID: (" + uuid_pattern + r")\)", rows[0])
    return bool(match and match[1] == expected)


def nvml_auto_device():
    """Select by driver-reported free memory before Torch initializes CUDA."""
    import ctypes

    class MemoryInfo(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in ("total", "free", "used")]

    library = ctypes.CDLL(str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/nvml.dll"))
    def call(name, *args):
        result = getattr(library, name)(*args)
        if result:
            raise DeviceError("自动选卡的 NVML 调用 %s 失败（%s）；未切换 CPU" % (name, result))
    call("nvmlInit_v2")
    try:
        count = ctypes.c_uint()
        call("nvmlDeviceGetCount_v2", ctypes.byref(count))
        rows = []
        for index in range(count.value):
            handle = ctypes.c_void_p()
            call("nvmlDeviceGetHandleByIndex_v2", ctypes.c_uint(index), ctypes.byref(handle))
            identity = ctypes.create_string_buffer(96)
            memory = MemoryInfo()
            call("nvmlDeviceGetUUID", handle, identity, ctypes.c_uint(len(identity)))
            call("nvmlDeviceGetMemoryInfo", handle, ctypes.byref(memory))
            device_id = cuda_uuid(identity.value)
            if not device_id:
                raise DeviceError("NVML 返回无效的设备 UUID，物理编号=%s" % index)
            rows.append((memory.free, device_id, index))
        if not rows:
            raise DeviceError("自动模式未找到 NVIDIA CUDA 显卡；请明确选择设备，未切换 CPU")
        _, device_id, index = min(rows, key=lambda row: (-row[0], row[1]))
        return device_id, len(rows), index
    finally:
        library.nvmlShutdown()


def probe_devices(gsv_root=None, *, only_cuda_uuid=None, precision_labels=None, progress=None, local_source=None):
    inherited = os.environ.pop("CUDA_VISIBLE_DEVICES", None)
    if only_cuda_uuid is not None:
        os.environ["CUDA_VISIBLE_DEVICES"] = only_cuda_uuid
    os.environ.pop("_CUDA_VISIBLE_DEVICES", None)
    os.environ["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
    if gsv_root:
        from voicepack_backend.portable_runtime import install_dll_directories, isolate_source_imports
        isolate_source_imports(local_source)
        install_dll_directories(gsv_root, local_source=local_source)
    timings = {}
    if progress:
        progress("runtime_torch_import", "导入当前运行时的 PyTorch")
    stamp = time.monotonic()
    import torch
    timings["torch_import_seconds"] = time.monotonic() - stamp
    if progress:
        progress("runtime_cuda_init", "初始化所选 CUDA 设备")
    stamp = time.monotonic()
    available = torch.cuda.is_available()
    if only_cuda_uuid is not None and available:
        torch.cuda.init()
    timings["cuda_initialization_seconds"] = time.monotonic() - stamp
    info = {"schema_version": 1, "interpreter": sys.executable, "python": sys.version.split()[0],
            "torch_version": str(torch.__version__), "torch_source": str(torch.__file__), "cuda_build": torch.version.cuda,
            "inherited_mask": inherited, "probe_mask": only_cuda_uuid, "cuda_available": available,
            "devices": [], "cpu_verified": False, "timings": timings,
            "gloo_available": torch.distributed.is_available() and torch.distributed.is_gloo_available()}
    try:
        x = torch.ones((4, 4)); y = x @ x
        info["cpu_verified"] = bool(torch.isfinite(y).all().item())
        del x, y
    except Exception as exc:
        info["cpu_error"] = str(exc)
    for index in range(torch.cuda.device_count()):
        entry = {"index": index, "verified": False, "supported_precisions": [], "error": ""}
        try:
            stamp = time.monotonic()
            properties = torch.cuda.get_device_properties(index)
            uuid = cuda_runtime_uuid(properties, index)
            entry.update(name=properties.name, total_bytes=properties.total_memory, capability=[properties.major, properties.minor],
                         device_id=uuid or "index:%s:%s:%s:%s" % (index, properties.name, properties.total_memory, properties.major),
                         uuid=uuid or None, tests={})
            with torch.cuda.device(index):
                free, _ = torch.cuda.mem_get_info(index)
                entry["free_bytes"] = free
                timings["device_metadata_seconds"] = timings.get("device_metadata_seconds", 0.) + time.monotonic() - stamp
                if progress:
                    progress("runtime_precision", "确认所选设备与请求精度")
                stamp = time.monotonic()
                for label, dtype in (("float32", torch.float32), ("float16", torch.float16), ("bfloat16", torch.bfloat16)):
                    if precision_labels is not None and label not in precision_labels:
                        continue
                    try:
                        x = torch.ones((32, 32), device="cuda:%s" % index, dtype=dtype)
                        y = x @ x
                        torch.cuda.synchronize(index)
                        if not bool(torch.isfinite(y).all().item()) or y[0, 0].item() != 32.0:
                            raise DeviceError("CUDA 张量运算结果异常")
                        entry["tests"][label] = {"passed": True, "tensor_device": str(y.device), "value": y[0, 0].item()}
                        entry["supported_precisions"].append(label)
                        del x, y
                    except Exception as exc:
                        entry["tests"][label] = {"passed": False, "error": str(exc)}
                entry["verified"] = "float32" in entry["supported_precisions"]
                if not entry["verified"]:
                    entry["error"] = entry["tests"]["float32"].get("error", "CUDA 运算失败")
                timings["precision_validation_seconds"] = timings.get("precision_validation_seconds", 0.) + time.monotonic() - stamp
        except Exception as exc:
            entry["error"] = str(exc)
        info["devices"].append(entry)
    identity_rows = [{k: d.get(k) for k in ("index", "device_id", "name", "total_bytes", "capability")} for d in info["devices"]]
    info["fingerprint"] = hashlib.sha256(json.dumps(identity_rows, sort_keys=True).encode("utf-8")).hexdigest()
    info["device_count"] = len(info["devices"])
    return info


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--probe", action="store_true", required=True)
    parser.add_argument("--gsv-root")
    parser.add_argument("--local-source")
    args = parser.parse_args()
    try:
        source = json.loads(args.local_source) if args.local_source else None
        print(json.dumps(probe_devices(args.gsv_root, local_source=source)), flush=True)
    except Exception as exc:
        print(json.dumps({"schema_version": 1, "error": str(exc), "interpreter": sys.executable}, ensure_ascii=False), flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    sys.exit(main())
