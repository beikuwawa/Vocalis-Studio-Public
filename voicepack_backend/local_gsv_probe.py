"""Run only on explicit detection, under the interpreter selected by the user."""

import contextlib
import importlib
import importlib.metadata
import importlib.util
import json
import os
import struct
import sys
from pathlib import Path


def _result(errors, evidence):
    return {"available": not errors, "detail": "；".join(errors) if errors else evidence}


def _exists(path):
    path = Path(path)
    return path.is_file() and path.stat().st_size > 0


def _required(paths):
    return [f"缺少本地文件 {path}" for path in paths if not _exists(path)]


def _imports(names, failures, versions):
    for name in names:
        try:
            module = importlib.import_module(name)
            versions[name] = str(getattr(module, "__version__", ""))
        except Exception as exc:
            failures[name] = f"{name}：{type(exc).__name__}: {exc}"


def _torch_report(torch):
    result = {"torch_cuda": torch.version.cuda, "arch_list": [], "devices": [], "cpu_compute": False}
    try:
        result["cpu_compute"] = (torch.ones(2).sum().item() == 2)
        result["arch_list"] = torch.cuda.get_arch_list()
        count = torch.cuda.device_count()
    except Exception as exc:
        result["cuda_error"] = str(exc)
        return result
    for index in range(count):
        row = {"index": index, "usable": False}
        try:
            major, minor = torch.cuda.get_device_capability(index)
            row.update(name=torch.cuda.get_device_name(index), architecture=f"sm_{major}{minor}",
                       total_bytes=torch.cuda.get_device_properties(index).total_memory)
            tensor = torch.ones((16, 16), device=f"cuda:{index}")
            if (tensor @ tensor).sum().item() != 4096:
                raise RuntimeError("CUDA 矩阵乘结果不正确")
            torch.cuda.synchronize(index)
            row["usable"] = True
        except Exception as exc:
            row["detail"] = str(exc)
        result["devices"].append(row)
    return result


def _asr(profile, failures, versions, runtime):
    from voicepack_backend.asr import MODEL_NAMES, _funasr_assets

    resources = Path(profile["resources"])
    funasr_errors = []
    whisper_errors = []
    whisper = resources / "faster-whisper-large-v3"
    for key, name in MODEL_NAMES.items():
        _funasr_assets(resources / name, key, funasr_errors)
    whisper_errors.extend(_required(whisper / name for name in
                                    ("model.bin", "config.json", "tokenizer.json", "preprocessor_config.json")))
    if not any(whisper.glob("vocabulary.*")):
        whisper_errors.append(f"缺少 Faster-Whisper 词表 {whisper}")
    # The two engines have independent assets and dependency results.
    if not funasr_errors:
        _imports(("torch", "torchaudio", "funasr"), failures, versions)
        funasr_errors.extend(failures[name] for name in ("torch", "torchaudio", "funasr") if name in failures)
        if "funasr" not in failures and importlib.metadata.version("funasr") != "1.0.27":
            funasr_errors.append("当前 FunASR 适配器需要 1.0.27。")
    if not whisper_errors:
        _imports(("faster_whisper", "ctranslate2"), failures, versions)
        whisper_errors.extend(failures[name] for name in ("faster_whisper", "ctranslate2") if name in failures)
        if "faster_whisper" not in failures:
            model = getattr(sys.modules["faster_whisper"], "WhisperModel", None)
            if not callable(model) or not callable(getattr(model, "transcribe", None)):
                whisper_errors.append("Faster-Whisper 缺少 WhisperModel.transcribe 接口。")
        if "ctranslate2" not in failures:
            import ctranslate2
            runtime.update(ctranslate2_cpu=[], ctranslate2_cuda=[])
            try:
                runtime["ctranslate2_cpu"] = sorted(ctranslate2.get_supported_compute_types("cpu"))
            except Exception as exc:
                runtime["ctranslate2_cpu_error"] = str(exc)
            try:
                count = ctranslate2.get_cuda_device_count()
            except Exception as exc:
                count = 0
                runtime["ctranslate2_cuda_error"] = str(exc)
            for index in range(count):
                try:
                    modes = sorted(ctranslate2.get_supported_compute_types("cuda", index))
                except Exception as exc:
                    modes = []
                    runtime.setdefault("ctranslate2_cuda_errors", {})[index] = str(exc)
                runtime["ctranslate2_cuda"].append(modes)
            if not runtime["ctranslate2_cpu"] and not any(runtime["ctranslate2_cuda"]):
                whisper_errors.append("CTranslate2 的 CPU 和 CUDA 均未发现可用计算模式。")
    if "torch" in sys.modules and "torch" not in failures:
        runtime.update(_torch_report(sys.modules["torch"]))
    return {"funasr": _result(funasr_errors, "中文 Float32；本地 Paraformer、VAD、标点与运行库已检查。"),
            "faster_whisper": _result(whisper_errors, "本地 large-v3 和 CTranslate2 入口已检查。")}


def _asr_selection(profile, selection):
    from voicepack_backend.asr import asr_capabilities, import_gsv_whisper
    from voicepack_backend.portable_runtime import install_dll_directories

    engine, device = selection["engine"], selection["device"]
    precision, index = selection["compute_type"], selection["gpu_index"]
    standalone = selection["standalone"]
    local_source = None if standalone else profile
    install_dll_directories(profile["root"], local_source=local_source, standalone=standalone)
    if engine == "funasr":
        import torch
        if not selection.get("verified_funasr_interface"):
            import torchaudio
            from funasr import AutoModel
            from funasr.register import tables

            version = importlib.metadata.version("funasr")
            if version != "1.0.27" or not callable(getattr(AutoModel, "generate", None)):
                raise ValueError(f"FunASR {version} 缺少已适配的 1.0.27 AutoModel.generate 接口。")
            models = {"Paraformer", "FsmnVADStreaming", "CTTransformer"}
            missing = models - tables.model_classes.keys()
            if missing:
                raise ValueError("FunASR 未注册所需的模型实现：" + "、".join(sorted(missing)))
    elif engine == "qwen_asr":
        import torch
        if standalone and profile.get("package_engine") == engine and device == "capabilities":
            # The complete release binds a known adapter. The device query only needs Torch;
            # importing Transformers here would repeat the worker's cold import in each probe.
            missing = [name for name in ("qwen_asr", "transformers", "safetensors", "accelerate")
                       if importlib.util.find_spec(name) is None]
            if missing:
                raise ValueError("Qwen ASR 组件缺少运行依赖：" + "、".join(missing))
        else:
            from qwen_asr import Qwen3ASRModel
            if not all(callable(getattr(Qwen3ASRModel, attr, None)) for attr in ("from_pretrained", "transcribe")):
                raise ValueError("本地 qwen_asr 缺少 Qwen3ASRModel 语音识别接口。")
    else:
        if local_source is not None:
            import_gsv_whisper(local_source)
        import onnxruntime
        from faster_whisper import WhisperModel

        if not callable(getattr(WhisperModel, "transcribe", None)):
            raise ValueError("Faster Whisper 缺少 WhisperModel.transcribe 接口。")

    query = device == "capabilities"
    targets = ("cuda", "cpu") if query or device == "auto" else (device,)
    available, errors = {}, {}
    for target in targets:
        label = f"CUDA:{index}" if target == "cuda" else "CPU"
        try:
            if target == "cuda" and standalone and profile.get("variant", "cpu") == "cpu":
                raise ValueError("当前安装的是 CPU 运行组件。")
            capabilities = asr_capabilities(profile["root"], engine, local_source=local_source,
                                            standalone=standalone, device=target, gpu_index=index)
            if target == "cuda" and index >= capabilities["cuda_device_count"]:
                raise ValueError("运行时未发现该 CUDA 设备。")
            supported = capabilities["compute_types_" + target]
            modes = [p for p in ("float16", "float32", "int8") if p in supported]
            if engine in ("funasr", "qwen_asr"):
                verified = []
                for mode in modes:
                    try:
                        sample = torch.ones((2, 2), dtype=getattr(torch, mode),
                                            device=f"cuda:{index}" if target == "cuda" else "cpu")
                        if (sample @ sample).sum().item() != 8:
                            raise ValueError("短计算结果不正确。")
                        verified.append(mode)
                    except (ValueError, RuntimeError) as exc:
                        errors[target] = f"{label} · {mode}：{exc}"
                modes = verified
            available[target] = modes
            if not query and precision in modes:
                return {"device": target, "detail": f"{engine} · {label} · {precision}"}
            if not modes or (not query and precision not in modes):
                errors.setdefault(target, f"{label} 不支持 {precision}，可用精度：{'、'.join(modes) or '无'}。")
        except Exception as exc:
            errors[target] = f"{label}：{exc}"
    if query:
        return {"compute_types": available, "reasons": errors}
    raise ValueError("；".join(errors.values()))


def _hf_model(path, tokenizer=False):
    path = Path(path)
    errors = _required([path / "config.json"])
    if not any(_exists(path / name) for name in ("pytorch_model.bin", "model.safetensors")):
        errors.append(f"缺少本地模型参数 {path}")
    if tokenizer and not any(_exists(path / name) for name in ("tokenizer.json", "vocab.txt")):
        errors.append(f"缺少本地文本模型词表 {path}")
    return errors


def _gsv(profile, failures, versions, runtime):
    from voicepack_backend.configuration import config_template, training_entry
    from voicepack_backend.local_gsv import VERSIONS, model_paths

    families = {"inference": ("torch", "torchaudio", "transformers", "pytorch_lightning", "librosa", "peft", "ffmpeg"),
                "dataset_1a": ("torch", "transformers"),
                "dataset_1b": ("torch", "torchaudio", "transformers", "librosa", "scipy", "numba", "ffmpeg"),
                "dataset_1c": ("torch",),
                "gpt_train": ("torch", "pytorch_lightning", "tensorboard"),
                "sovits_train": ("torch", "torchaudio", "tensorboard")}
    fast = profile["family"] == "cpufast"
    needed = families["inference"] if fast else tuple(dict.fromkeys(name for group in families.values() for name in group))
    _imports(needed, failures, versions)
    if "torch" not in failures:
        runtime.update(_torch_report(sys.modules["torch"]))
    usable_cuda = any(row["usable"] for row in runtime.get("devices", []))
    usable_cpu = runtime.get("cpu_compute", False)
    root = Path(profile["root"])
    found = {}
    entries_root = root / "GPT_SoVITS/prepare_datasets"
    for version in VERSIONS[profile["family"]]:
        paths = model_paths(profile, version)
        bert = _hf_model(paths["bert_path"], tokenizer=True)
        ssl = _hf_model(paths["ssl_path"])
        base = _required([paths["pretrained_g"]])
        gpt = _required([paths["pretrained_gpt"]])
        sv = _required([paths["sv_path"]]) if "sv_path" in paths else []
        vocoder = _required([paths["vocoder_path"]]) if "vocoder_path" in paths else []
        entries = {"inference": bert + ssl + sv + vocoder,
                   "dataset_1a": _required([entries_root / "1-get-text.py"]) + bert,
                   "dataset_1b": _required([entries_root / "2-get-hubert-wav32k.py"]) + ssl + sv,
                   "dataset_1c": _required([entries_root / "3-get-semantic.py"]) + base,
                   "gpt_train": _required(root / filename for filename in
                                          (training_entry(version, "gpt_train"), config_template(version, "gpt_train"))) + gpt,
                   "sovits_train": _required(root / filename for filename in
                                             (training_entry(version, "sovits_train"), config_template(version, "sovits_train"))) + base}
        if version == "v2ProPlus":
            entries["sovits_train"] += _required([paths["pretrained_d"]])
            if not fast:
                entries["dataset_1b"] += _required([entries_root / "2-get-sv.py"])
        elif "peft" in failures:
            entries["sovits_train"].append(failures["peft"])
        for task, packages in families.items():
            if not fast:
                # Shared dataset/GPT tools alone cannot activate a model version.
                entries[task].extend(error for error in base + gpt if error not in entries[task])
                if version not in profile["entry_versions"]:
                    entries[task].insert(0, f"推理入口 GPT_SoVITS/TTS_infer_pack/TTS.py 的 TTS_Config 不支持 {version}。")
            entries[task].extend(failures[name] for name in packages if name in failures)
            if fast and task != "inference":
                entries[task] = ["CPUFast 只适配 Pro Plus 推理。"]
            elif task == "sovits_train" and not usable_cuda:
                entries[task].append("没有通过短计算的 CUDA 设备。")
            elif not (usable_cpu or usable_cuda):
                entries[task].append("所选 Torch 未通过短计算。")
        entries["dataset"] = list(dict.fromkeys(error for stage in ("dataset_1a", "dataset_1b", "dataset_1c")
                                                for error in entries[stage]))
        evidence = "已检查适配入口、依赖与本地模型文件；实际任务仍需通过加载和产物核验。"
        found[version] = {task: _result(errors, evidence) for task, errors in entries.items()}
        if fast and found[version]["inference"]["available"] and (base or gpt):
            found[version]["inference"]["detail"] += " 默认预训练权重缺失，仍可选择兼容的项目权重。"
    return found


def main():
    # Embedded distributions can ignore PYTHONPATH. Import only Vocalis from the known script location.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from voicepack_backend.asr import offline_guard
    from voicepack_backend.local_gsv import local_runtime_directories
    from voicepack_backend.portable_runtime import isolate_source_imports

    profile = json.load(sys.stdin)
    if os.name != "nt" or struct.calcsize("P") != 8 or sys.version_info[:2] < (3, 9):
        raise ValueError("需要 Windows x64 Python 3.9 或更新的兼容解释器。")
    if Path(sys.executable).resolve() != Path(profile["python"]).resolve():
        raise ValueError("实际运行的解释器与配置不同。")
    isolate_source_imports(profile)
    if "asr_selection" in profile:
        with contextlib.redirect_stdout(sys.stderr), offline_guard():
            try:
                result = _asr_selection(profile, profile["asr_selection"])
            except Exception as exc:
                result = {"error": str(exc)}
        print(json.dumps(result), flush=True)
        return
    dlls = [os.add_dll_directory(str(path)) for path in dict.fromkeys(local_runtime_directories(profile))]
    failures, versions = {}, {}
    runtime = {"python": sys.version.split()[0], "executable": sys.executable, "packages": versions}
    try:
        with contextlib.redirect_stdout(sys.stderr), offline_guard():
            check = _asr if profile["family"] == "asr" else _gsv
            capabilities = check(profile, failures, versions, runtime)
    finally:
        for handle in dlls:
            handle.close()
    print(json.dumps({"runtime": runtime, "capabilities": capabilities}), flush=True)


if __name__ == "__main__":
    main()
