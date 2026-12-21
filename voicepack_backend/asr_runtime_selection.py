"""Select the ASR interpreter at task submission, independently from the model source."""

import os
import threading
import time
from concurrent.futures import Future, TimeoutError
from pathlib import Path

from .local_gsv import LocalGsvStore, _file_stamp, _probe, require_local_output_outside


_PROBE_CACHE = {}
_PROBE_CACHE_LOCK = threading.Lock()
_PENDING_PROBES = {}
_PROBE_TTL_SECONDS = 300


def cached_whisper_load_error(data_dir, profile):
    """Project an already observed import error for this GSV interpreter into settings."""
    with _PROBE_CACHE_LOCK:
        now = time.monotonic()
        key_values = (profile["identity"], "faster_whisper")
        latest = max((entry for key, entry in _PROBE_CACHE.items()
                      if key[0] == data_dir and key[1] == profile["python"] and key[3:5] == key_values
                      and key[6] == os.getenv("CUDA_VISIBLE_DEVICES") and entry[0] > now),
                     key=lambda entry: entry[0], default=None)
    return latest[1].get("error", "") if latest else ""


def inspect_local_engines(scope, data_dir, previous, cancelled):
    """Locate dependency files. Library initialization belongs to the device probe."""
    from .asr_models import _file_stamp as stamp

    python = Path(scope["python"])
    site = (python.parent.parent if python.parent.name.casefold() == "scripts" else python.parent) / "Lib/site-packages"
    dependencies = {"funasr": ("funasr", "torch", "torchaudio"),
                    "faster_whisper": ("faster_whisper", "ctranslate2", "onnxruntime"),
                    "qwen_asr": ("qwen_asr", "torch", "transformers")}
    profile = LocalGsvStore(data_dir).snapshot()["families"]["legacy"].get("active") or {}
    active = profile.get("root") == scope["root"] and profile.get("python") == str(python)
    checks, entries = {}, []
    for engine, modules in dependencies.items():
        if cancelled and cancelled():
            raise InterruptedError("已取消 ASR 模型定位。")
        script = {"funasr": "funasr_asr.py", "faster_whisper": "fasterwhisper_asr.py"}.get(engine)
        paths = [python, *(site / module / "__init__.py" for module in modules)]
        if script:
            paths.append(Path(scope["root"]) / "tools/asr" / script)
        entries.extend(paths)
        identity = {str(path): stamp(path) for path in paths}
        saved = previous.get(engine, {})
        if (script and saved.get("files") == identity and saved.get("source_id") == profile.get("identity")
                and (engine != "faster_whisper" or saved.get("deferred"))):
            checks[engine] = saved
            continue
        missing = [path for path in paths if identity[str(path)] is None]
        if not script:
            ok, detail = False, "所选 GSV 没有已接入的 Qwen ASR 原生入口，可明确选择独立组件。"
        elif not active:
            ok, detail = False, "尚未启用此 GPT-SoVITS 运行来源。"
        elif missing:
            ok, detail = False, "缺少运行依赖：" + "、".join(map(str, missing))
        else:
            ok, detail = True, "已定位运行文件；设备和依赖将在识别时检查。"
        checks[engine] = {"available": ok, "detail": detail, "files": identity,
                          "source_id": profile.get("identity"), "deferred": True}
    return checks, entries


def _runtime_modes(application, profile, engine, index, cancelled, *, standalone):
    key = (application.data_dir, profile["python"], tuple(_file_stamp(profile["python"])),
           profile["archive_sha256" if standalone else "identity"], engine, index, os.getenv("CUDA_VISIBLE_DEVICES"))
    with _PROBE_CACHE_LOCK:
        now = time.monotonic()
        for expired in [k for k, (expiry, _) in _PROBE_CACHE.items() if expiry <= now]:
            del _PROBE_CACHE[expired]
        if key in _PROBE_CACHE:
            return _PROBE_CACHE[key][1]
        running = _PENDING_PROBES.get(key)
        if running is None:
            _PENDING_PROBES[key] = Future()
    if running is not None:
        while not cancelled or not cancelled():
            try:
                return running.result(timeout=.2)
            except TimeoutError:
                continue
        raise InterruptedError("已取消 ASR 运行环境检测。")
    try:
        selection = {"engine": engine, "device": "capabilities", "compute_type": "float32",
                     "gpu_index": index, "standalone": standalone}
        if engine == "funasr" and not standalone:
            from .asr_models import AsrModelStore, _file_stamp as stamp

            check = AsrModelStore(application.data_dir).state().get("runtime_checks", {}).get(engine, {})
            files = check.get("files", {})
            selection["verified_funasr_interface"] = bool(
                check.get("available") and not check.get("deferred") and check.get("source_id") == profile["identity"] and files
                and all(stamp(Path(path)) == previous for path, previous in files.items()))
        result = _probe(application, profile, cancelled, asr_selection=selection)
        if cancelled and cancelled():
            raise InterruptedError("已取消 ASR 运行环境检测。")
        with _PROBE_CACHE_LOCK:
            _PROBE_CACHE[key] = (time.monotonic() + _PROBE_TTL_SECONDS, result)
            _PENDING_PROBES.pop(key).set_result(result)
        return result
    except BaseException as exc:
        with _PROBE_CACHE_LOCK:
            _PENDING_PROBES.pop(key).set_exception(exc)
        raise


def _runtime_candidates(store, engine, model, model_id, reasons):
    from .asr_runtime_component import complete_package_binding, package_variants

    source = store.snapshot()["families"]["legacy"].get("active")
    if model and model.get("origin") == "native" and (not source or model["source_path"] != source["root"]):
        model = None
    explicit_package = model_id == f"package:{engine}"
    if source and not explicit_package and engine in ("funasr", "faster_whisper") and model and model.get("ready"):
        try:
            script = "funasr_asr.py" if engine == "funasr" else "fasterwhisper_asr.py"
            entry = Path(source["root"]) / "tools/asr" / script
            if not entry.is_file():
                raise FileNotFoundError(f"缺少识别入口：{entry}")
            require_local_output_outside(source, store.application.data_dir)
        except (OSError, ValueError) as exc:
            reasons.append(f"本地 GPT-SoVITS：{exc}")
        else:
            yield "本地 GPT-SoVITS", "local_gsv", source, model
    elif not explicit_package:
        if not source:
            detail = "尚未启用。"
        elif engine not in ("funasr", "faster_whisper"):
            detail = f"所选 GSV 未提供 Vocalis 可调用的 {engine} 原生识别入口。"
        else:
            detail = "当前来源没有所选权重。"
        reasons.append("本地 GPT-SoVITS：" + detail)
    if source and not explicit_package:
        # A native selection binds both the interpreter and the model source.
        return
    for variant in package_variants(engine):
        label = "独立组件 " + variant.upper()
        try:
            package = complete_package_binding(engine, data_dir=store.application.data_dir, variant=variant)
        except (OSError, ValueError) as exc:
            reasons.append(f"{label}：{exc}")
            continue
        selected = model if model and model.get("ready") else None
        if explicit_package or (engine == "faster_whisper" and model_id in (None, "", "native:faster_whisper")):
            selected = package["model"]
        if not selected:
            if model_id and not model_id.startswith("native:"):
                raise ValueError("所选权重当前不可用，请重新定位该模型。")
            selected = package["model"]
        yield label, "standalone", package["runtime"], selected


def _device_routes(engine, index, model, model_id, data_dir, cancelled):
    if type(index) is not int or index < 0:
        raise ValueError("GPU 索引须为非负整数。")
    routes = {"cpu": {}, "cuda": {}}
    problems = {"cpu": [], "cuda": []}
    missing = []
    store = LocalGsvStore(data_dir)
    for label, origin, profile, weights in _runtime_candidates(store, engine, model, model_id, missing):
        if cancelled and cancelled():
            raise InterruptedError("已取消 ASR 运行环境检测。")
        if (origin == "standalone" and profile.get("variant", "cpu") == "cpu"
                and engine in ("funasr", "qwen_asr") and "float32" in routes["cpu"]):
            # This CPU-only release adds no mode beyond the verified higher-priority route.
            continue
        try:
            report = _runtime_modes(store.application, profile, engine, index, cancelled, standalone=origin == "standalone")
        except InterruptedError:
            raise
        except (OSError, ValueError) as exc:
            report = {"error": str(exc)}
        for device in routes:
            for precision in report.get("compute_types", {}).get(device, []):
                routes[device].setdefault(precision, (origin, profile, weights, label))
            detail = report.get("error") or report.get("reasons", {}).get(device)
            if detail:
                problems[device].append(f"{label}：{detail}")
    reasons = {device: "\n".join(problems[device] + missing) for device in routes if not routes[device]}
    return routes, reasons


def model_device_options(model_id, index, *, data_dir=None):
    from .asr_models import AsrModelStore

    store = AsrModelStore(data_dir)
    selected = store.selected(model_id=model_id)
    engine = selected["engine"]
    model_id = selected["model_id"]
    rows = store.task_models(engine, model_id)
    model = next((row for row in rows if row["id"] == model_id and row["engine"] == engine), None)
    routes, reasons = _device_routes(engine, index, model, model_id, data_dir, None)
    devices = [d for d in ("cuda", "cpu") if routes[d]]
    info = {}
    for device in devices:
        details = {}
        for mode, (origin, profile, weights, label) in routes[device].items():
            details[mode] = {"source": label, "origin": origin, "python": profile["python"],
                             "model_path": weights["model_path"], "compute_type": mode}
        info[device] = {**next(iter(details.values())), "precisions": details}
    return {"model_id": model_id, "devices": devices, "auto_device": next(iter(devices), ""),
            "compute_types": {d: list(modes) for d, modes in routes.items()}, "routes": info,
            "preferred_compute": {d: next(iter(routes[d])) for d in devices},
            "languages": ["zh"] if engine == "funasr" else ["auto", "zh", "en", "ja", "ko", "yue"],
            "reasons": reasons, "detail": "" if devices else "\n".join(dict.fromkeys(reasons.values()))}


def select_asr_runtime(engine, device, compute_type, gpu_index=0, *, model=None, model_id=None,
                       cancelled=None, data_dir=None):
    from .asr_models import ASR_MODELS

    if engine not in ASR_MODELS or device not in ("auto", "cpu", "cuda"):
        raise ValueError(f"不支持的 ASR 引擎或设备：{engine} · {device}")
    routes, reasons = _device_routes(engine, gpu_index, model, model_id, data_dir, cancelled)
    target = device
    if target == "auto":
        target = "cuda" if routes["cuda"] else "cpu"
    if not routes[target]:
        raise ValueError(reasons[target])
    if compute_type == "auto":
        compute_type = next(iter(routes[target]))
    if compute_type not in routes[target]:
        raise ValueError(f"{ASR_MODELS[engine]} · {target} 不支持 {compute_type}。可用精度：{'、'.join(routes[target])}。")
    origin, profile, weights, label = routes[target][compute_type]
    detail = f"{label} · {target} · {compute_type}"
    if origin == "local_gsv":
        inputs = {"local_gsv_source": {**profile, "family": "asr", "adapter": "asr-local",
                  "capabilities": {engine: {"available": True, "detail": detail}}}}
    else:
        inputs = {"asr_runtime": profile}
    return {"origin": origin, "model": weights, "inputs": inputs, "device": target,
            "compute_type": compute_type, "python": profile["python"], "detail": detail}
