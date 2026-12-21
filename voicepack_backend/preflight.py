"""Read-only task validation, usable in the UI without torch or GSV imports."""

from voicepack_backend.project_paths import project_descriptor_path

from voicepack_backend.project_paths import speaker_path, generated_root, processing_path, audio_path, lyrics_directory
import hashlib
import io
import os
import re
import socket
import wave
from pathlib import Path

from .configuration import KINDS, LANGUAGES, VERSIONS, config_template, training_entry, is_lora_version, validate_device_request
from .storage import dataset_root, file_hash, iter_dataset_dirs, new_run_directory, object_hash, read_json, safe_id
from .bundles import compatible_local_source, request_bundle, request_runtime_identity, validate_local_training_weights


def resolve_model(root, value):
    if not value:
        return ""
    path = Path(value)
    return str((path if path.is_absolute() else root / path).resolve())


def read_samples(list_path, audio_dir, version, *, require_audio=True, list_bytes=None):
    """Resolve GSV's basename rule, preserving original files and annotations."""
    source = Path(list_path)
    from .project_access import project_root_for
    from .project_relocation import resolve_project_path
    project = project_root_for(source)
    if source.suffix.lower() != ".list" or not source.is_file():
        raise ValueError("训练标注 .list 不存在：%s" % source)
    directory = Path(audio_dir).resolve() if audio_dir else None
    if require_audio and directory is not None and not directory.is_dir():
        raise ValueError("音频目录不存在：%s" % directory)
    samples, seen = [], set()
    stream = (source.open("r", encoding="utf-8-sig") if list_bytes is None else
              io.TextIOWrapper(io.BytesIO(list_bytes), encoding="utf-8-sig"))
    with stream as handle:
        for number, raw in enumerate(handle, 1):
            line = raw.rstrip("\r\n")
            if not line.strip():
                continue
            fields = line.split("|")
            if len(fields) != 4 or not all(part.strip() for part in fields):
                raise ValueError(".list 第 %s 行须包含非空的音频|说话人|语种|文本四列" % number)
            audio, label, language, text = fields
            language = LANGUAGES.get(language.strip())
            if language is None or version == "v1" and language not in ("zh", "ja", "en"):
                raise ValueError(".list 第 %s 行的语种不适用于 %s：%s" % (number, version, fields[2]))
            cleaned = audio.strip(" '\"\n\u202a").replace("\\", os.sep).replace("/", os.sep)
            name = Path(cleaned).name
            if not name or name.casefold() in seen:
                raise ValueError(".list 第 %s 行音频文件名重复（GSV按文件名生成特征）：%s" % (number, name))
            seen.add(name.casefold())
            path = directory / name if directory is not None else Path(cleaned)
            if not path.is_absolute():
                raise ValueError("未选音频目录时 .list 必须使用绝对路径：第 %s 行" % number)
            if project:
                path = resolve_project_path(project, path)
            sample = {"name": name, "path": str(path.resolve()), "speaker_label": label.strip(),
                      "language": language, "text": text}
            if require_audio:
                if not path.is_file():
                    raise ValueError(".list 第 %s 行音频不存在：%s" % (number, path))
                stat = path.stat()
                if not stat.st_size:
                    raise ValueError("音频为空：%s" % path)
                sample.update(size=stat.st_size, mtime_ns=stat.st_mtime_ns)
            samples.append(sample)
    if not samples:
        raise ValueError(".list 没有有效标注行")
    if len({sample["speaker_label"] for sample in samples}) != 1:
        raise ValueError("单个说话人的训练标注不能混入多个说话人标签")
    return samples


def sample_signature(samples):
    return object_hash(samples)


def dataset_model_identity(request):
    bundle = request_bundle(request)
    root = bundle.shared_root
    identities = {}
    for key in ("bert_path", "ssl_path", "pretrained_g"):
        raw = request["parameters"].get(key, "")
        path = Path(resolve_model(root, raw)) if raw else None
        files = ([child for child in path.rglob("*") if child.is_file() and child.suffix in
                  (".json", ".bin", ".safetensors", ".txt")] if path and path.is_dir() else [path] if path else [])
        identities[key] = [{"path": str(child.resolve()), "size": child.stat().st_size,
                            "mtime_ns": child.stat().st_mtime_ns} for child in sorted(files) if child.exists()]
    if "Pro" in request["gsv_version"]:
        path = root / "GPT_SoVITS/pretrained_models/sv/pretrained_eres2netv2w24s4ep4.ckpt"
        identities["sv_path"] = [{"path": str(path), "size": path.stat().st_size, "mtime_ns": path.stat().st_mtime_ns}] if path.is_file() else []
    if request["gsv_version"] != "v1":
        directory = root / "GPT_SoVITS/text/G2PWModel"
        identities["g2pw"] = [{"path": str(path), "size": path.stat().st_size, "mtime_ns": path.stat().st_mtime_ns}
                                for path in sorted(directory.iterdir()) if path.is_file() and path.name != "record.log"] if directory.is_dir() else []
    return identities


def _model_directory(path, label, errors, feature=False):
    directory = Path(path)
    if not path or not directory.is_dir():
        errors.append("%s目录不存在：%s" % (label, path or "未填写"))
        return
    for name in ("config.json", "preprocessor_config.json") if feature else ("config.json",):
        if not (directory / name).is_file():
            errors.append("%s缺少文件：%s" % (label, directory / name))
    if not feature and not any((directory / name).is_file() and (directory / name).stat().st_size
                               for name in ("tokenizer.json", "vocab.txt")):
        errors.append("%s缺少本地Fast tokenizer.json或vocab.txt词表：%s" % (label, directory))
    if not any((directory / name).is_file() for name in ("pytorch_model.bin", "model.safetensors")):
        errors.append("%s缺少本地模型权重：%s" % (label, directory))


def _file_required(path, label, errors):
    if not path or not Path(path).is_file() or not Path(path).stat().st_size:
        errors.append("%s不存在或为空：%s" % (label, path or "未填写"))


def _validate_parameters(parameters, version, kind, errors):
    name = parameters.get("experiment_name")
    reserved = {"CON", "PRN", "AUX", "NUL"} | {prefix + str(number) for prefix in ("COM", "LPT") for number in range(1, 10)}
    if (not isinstance(name, str) or not name.strip() or name in (".", "..")
            or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
            or name.endswith((".", " ")) or name.split(".")[0].upper() in reserved):
        errors.append("实验名称须为有效的Windows文件名，不能包含路径、保留名称或末尾点/空格。")
    if kind in ("sovits_train", "gpt_train"):
        prefix = "sovits" if kind == "sovits_train" else "gpt"
        for key in (prefix + "_epochs", prefix + "_save_every"):
            value = parameters.get(key)
            maximum = 16 if prefix == "sovits" and is_lora_version(version) else 50 if prefix == "gpt" else 25
            if type(value) is not int or not 1 <= value <= maximum:
                errors.append("%s须为1至%s的整数" % (key, maximum))
        batch = parameters.get("batch_" + prefix)
        if batch is not None and (type(batch) is not int or batch < 1 or batch > 1024):
            errors.append("批大小须为正整数，或使用自动")
        if kind == "sovits_train" and is_lora_version(version) and parameters.get("lora_rank", 32) not in (16, 32, 64, 128):
            errors.append("%s LoRA秩须为16、32、64或128" % version)
        if kind == "sovits_train" and not is_lora_version(version):
            rate = parameters.get("text_low_lr_rate", .4)
            if type(rate) not in (int, float) or not .2 <= rate <= .6:
                errors.append("文本学习率权重须介于0.2与0.6")
    for key in ("gpu_1a", "gpu_1b", "gpu_1c", "gpu_sovits", "gpu_gpt"):
        value = parameters.get(key, "")
        if not isinstance(value, str) or value and not re.fullmatch(r"\d+(?:-\d+)*", value):
            errors.append("%s须为数字卡号，以短横线分隔" % key)
        if key in ("gpu_sovits", "gpu_gpt") and value and len(value.split("-")) != len(set(value.split("-"))):
            errors.append("训练GPU卡号不能重复：%s" % value)


def required_dataset_stages(kind):
    return {"dataset_1c": ("1b",), "sovits_train": ("1a", "1b", "1c"),
            "gpt_train": ("1a", "1c")}.get(kind, ())


MODEL_IDENTITY_LABELS = {"bert_path": "BERT", "ssl_path": "HuBERT", "pretrained_g": "SoVITS G底模",
                         "pretrained_d": "SoVITS D底模", "pretrained_gpt": "GPT底模",
                         "sv_path": "Pro说话人特征模型", "g2pw": "G2PW"}


def changed_model_items(recorded, current):
    """Name the models a dataset was formatted with that no longer match the request."""
    if not isinstance(recorded, dict) or not recorded:
        return []
    return ["%s（%s）" % (MODEL_IDENTITY_LABELS.get(key, key), key)
            for key in sorted(set(recorded) | set(current)) if recorded.get(key) != current.get(key)]


DATASET_INPUT_LABELS = {"name": "素材名", "path": "素材路径", "speaker_label": "说话人标签",
                        "language": "语言", "text": "标注文本", "size": "音频大小",
                        "mtime_ns": "音频修改时间"}


def changed_input_items(recorded, current):
    """Name what moved between the inputs a dataset was formatted with and this request.

    Rows are paired by position because the recorded list is the signed order; a list
    that no longer lines up is reported as such instead of blaming every row below the
    inserted file. Fields the request never froze (a training row carries no stat
    fields) are not counted as changes.
    """
    if not isinstance(recorded, list) or not recorded or not all(isinstance(row, dict) for row in recorded):
        return []
    if len(recorded) != len(current):
        return ["素材条数（清单 %d 条 → 当前 %d 条）" % (len(recorded), len(current))]
    if any(old.get("name") != new.get("name") for old, new in zip(recorded, current)):
        return ["素材条目（文件名与清单不再一一对应）"]
    counts = {}
    for old, new in zip(recorded, current):
        for key in DATASET_INPUT_LABELS:
            if key in old and key in new and old[key] != new[key]:
                label = DATASET_INPUT_LABELS.get(key, key)
                counts[label] = counts.get(label, 0) + 1
    return ["%s（%d 条）" % (label, count) for label, count in counts.items()]


def find_dataset(request, samples, required_stages=(), problems=None, model_identity=None):
    return next(matching_datasets(request, samples, required_stages, problems, model_identity), (None, None))


def matching_datasets(request, samples, required_stages=(), problems=None, model_identity=None):
    """Use the same compatibility checks for the picker and the frozen worker request."""
    parent = speaker_path(request["project_path"], request["speaker_id"], "formatted") / request["gsv_version"]
    selected = request.get("dataset_id")
    candidates = [dataset_root(request, selected)] if selected else list(iter_dataset_dirs(parent))
    candidates.sort(key=lambda path: path.stat().st_mtime_ns if path.exists() else 0, reverse=True)
    training = request["kind"] in ("sovits_train", "gpt_train")
    signature = sample_signature(samples)
    if not training and model_identity is None:
        model_identity = dataset_model_identity(request)
    bundle = request_bundle(request)
    for directory in candidates:
        try:
            manifest = read_json(directory / "manifest.json")
            dataset_id = safe_id(manifest.get("dataset_id"), "数据集 ID")
            if (selected and dataset_id != selected) or (directory.parent == parent and dataset_id != directory.name):
                continue
            if (manifest.get("schema_version") != 1 or manifest.get("gsv_version") != request["gsv_version"]
                    or manifest.get("backend_bundle_id", "legacy-20250604") != bundle.bundle_id
                    or manifest.get("project_id") != request["project_id"]
                    or manifest.get("speaker_id") != request["speaker_id"]):
                continue
            if bundle.local_source is not None and not compatible_local_source(bundle, manifest.get("source_fingerprint")):
                if selected and problems is not None:
                    problems.append("格式化产物的源码来源与本次已选 GSV 不兼容。")
                continue
            if training:
                fields = ("name", "speaker_label", "language", "text")
                submitted = [tuple(sample.get(key) for key in fields) for sample in samples]
                formatted = [tuple(sample.get(key) for key in fields) for sample in manifest.get("samples", [])]
                inputs_match = submitted == formatted
            elif manifest.get("input_signature") != signature:
                from .project_relocation import dataset_inputs_match
                inputs_match = dataset_inputs_match(request["project_path"], manifest, samples)
            else:
                inputs_match = True
            if not inputs_match:
                if selected and problems is not None:
                    changed = changed_input_items(manifest.get("samples"), samples)
                    reason = "、".join(changed) or "格式化输入与当前清单不一致"
                    problems.append("所选数据集格式化后输入已变化：%s，请重新格式化。" % reason)
                continue
            try:
                if not training:
                    from .relocation import model_identities_match
                    from .project_relocation import model_identity_view
                    old_identity = model_identity_view(request['project_path'], manifest.get('model_identity'), manifest.get('model_hashes'))
                    if not model_identities_match(old_identity, model_identity,
                            request["inputs"]["gsv_root"], manifest.get("model_hashes"),
                            manifest.get("source_fingerprint"), verify=False):
                        if selected and problems is not None:
                            changed = changed_model_items(old_identity, model_identity)
                            reason = "、".join(changed) or "模型身份未能核实"
                            problems.append("所选数据集与当前模型不匹配：%s，请核对底模或重新格式化。" % reason)
                        continue
            except (OSError, ValueError, TypeError, KeyError) as exc:
                if selected and problems is not None:
                    problems.append("历史数据集不能安全复用：%s" % exc)
                continue
            stages = manifest.get("stages", {})
            if not all(stages.get(stage, {}).get("validated") is True for stage in required_stages):
                continue
            yield str(directory.resolve()), manifest
        except (OSError, ValueError, KeyError):
            continue


def _windows_output_check(request, resolved, samples):
    """Check the native scripts' deepest outputs before a Windows task starts."""
    if os.name != "nt" or not samples:
        return
    kind = request["kind"]
    version = request["gsv_version"]
    task_id = request.get("task_id") or "preview"
    if task_id == "preview":
        task_id = "0" * 32  # Real tasks have a UUID, even when previewing.
    task = speaker_path(request["project_path"], request["speaker_id"], "tasks") / task_id
    def units(path):
        return len(str(path).encode("utf-16-le")) // 2

    name = max((row["name"] for row in samples), key=units)
    feature = Path("4-cnhubert") / (name + ".pt")
    # write_text_atomic creates .<filename><8 random characters>.tmp.
    paths = [task / ".device_inventory.json00000000.tmp"]
    if kind in ("sovits_train", "gpt_train"):
        # Native s1 TensorBoardLogger uses the output folder's own name
        # as its log group. s2 uses a separate SummaryWriter under eval.
        logs = Path(resolved["model_dir"]) / "checkpoints"
        path = logs / logs.name / "version_0" if kind == "gpt_train" else logs / "eval"
        paths.append(path / f"events.out.tfevents.0000000000.{socket.gethostname()}.000000.0")
        paths.append(task / ".training_validation.json00000000.tmp")
        if kind == "sovits_train" and resolved.get("local_gsv_source"):
            subdir = "logs_s2_" + version
            if is_lora_version(version):
                subdir += "_lora_" + str(request["parameters"].get("lora_rank", 32))
            paths.append(task / "s2_input" / subdir / "G_233333333333.pth")
            paths.append(task / "s2_input" / feature)
    else:
        data = Path(resolved["dataset_dir"])
        paths.append(data / ".manifest.json00000000.tmp")
        for stage in (("1a", "1b", "1c") if kind == "dataset_all" else (kind[-2:],)):
            work = task / "stages" / stage
            if stage != "1a":
                paths.extend((work / feature, data / feature))
            else:
                zh = max((row["name"] for row in samples if row["language"] == "zh"), key=units, default="")
                if zh:
                    paths.extend((work / "3-bert" / (zh + ".pt"), data / "3-bert" / (zh + ".pt")))
            if stage in ("1a", "1c"):
                output = "6-name2semantic.tsv" if stage == "1c" else "2-name2text.txt"
                paths.append(work / ("." + output + "00000000.tmp"))
    longest = max(paths, key=units)
    if units(longest) >= 260:
        raise ValueError(f"Windows 原生任务预计输出路径过长（{units(longest)}，最多 259）：{longest}。"
                         "请缩短项目所在路径或样本文件名后重试。")


def inspect_request(request, decode=False):
    """Return diagnostics without filesystem mutation or heavyweight imports.

    With ``decode`` the assigned training worker validates features once after
    configuring its DLL/runtime environment, rather than duplicating that work here.
    """
    if request.get("kind") == "asr":
        from .asr import inspect_asr_request
        return inspect_asr_request(request)
    if request.get("kind") == "inference":
        from .inference import preflight_inference
        return preflight_inference(request)
    errors, warnings, resolved, samples = [], [], {}, []
    result = {"ok": False, "errors": errors, "warnings": warnings, "resolved": resolved,
              "samples": samples, "runtime_python": ""}
    try:
        kind, version = request["kind"], request["gsv_version"]
        if kind not in KINDS:
            raise ValueError("不支持的任务或GSV版本")
        project = Path(request["project_path"]).resolve()
        training = kind in ("sovits_train", "gpt_train")
        config = read_json(project_descriptor_path(project))
        if request["speaker_id"] not in [speaker["id"] for speaker in config["speakers"]]:
            raise ValueError("项目中不存在请求的说话人")
        safe_id(request["speaker_id"], "说话人ID")
        safe_id(request.get("task_id", "preview"), "任务ID")
        if not isinstance(request.get("project_id"), str) or not request["project_id"]:
            raise ValueError("项目ID未保存")
        inputs, parameters = request["inputs"], request["parameters"]
        resolved["device_selection"] = validate_device_request(request)
        bundle = request_bundle(request)
        from .version_policy import require_supported_version
        require_supported_version(version, local_source=bundle.local_source)
        root = bundle.source_root
        validate_local_training_weights(request, bundle)
        shared = bundle.shared_root
        marker = (root / "gsv_profile.json").is_file()
        if bundle.local_source is None and (not inputs.get("gsv_root") or
                not (root / ("config.py" if marker else "webui.py")).is_file()):
            raise ValueError("GSV目录不正确：%s" % root)
        resolved["gsv_root"] = str(root)
        resolved["shared_root"] = str(shared)
        resolved["backend_bundle_id"] = bundle.bundle_id
        resolved["runtime_profile"] = request_runtime_identity(request, bundle)
        resolved["local_gsv_source"] = bundle.local_source
        python = bundle.runtime_python
        result["runtime_python"] = str(python)
        _file_required(str(python), "GSV Python", errors)
        if kind != "gpt_train":
            _file_required(str(bundle.ffmpeg), "FFmpeg", errors)
        resolved["ffmpeg"] = str(bundle.ffmpeg)
        resolved["ffprobe"] = str(bundle.ffprobe)
        list_bytes = Path(inputs.get("list_path", "")).read_bytes()
        list_sha = hashlib.sha256(list_bytes).hexdigest()
        if inputs.get("list_sha256") and list_sha != inputs["list_sha256"]:
            raise ValueError("冻结的训练标注文件已改变，须重新提交任务")
        # A copied task input.list must not erase the provenance of managed
        # partial ASR output. The manager freezes source_list_path separately.
        source_list = inputs.get("source_list_path") or inputs.get("list_path", "")
        managed_root = speaker_path(request["project_path"], request["speaker_id"], "dataset") / "annotations"
        if source_list and Path(source_list).resolve().is_relative_to(managed_root.resolve()):
            from .annotations import validate_managed_list
            validate_managed_list(request["project_path"], request["speaker_id"], source_list, request["project_id"])
        samples.extend(read_samples(inputs.get("list_path", ""), inputs.get("audio_dir", ""), version,
                                    require_audio=not training, list_bytes=list_bytes))
        for key in ("bert_path", "ssl_path", "pretrained_g", "pretrained_d", "pretrained_gpt"):
            resolved[key] = resolve_model(shared, parameters.get(key, ""))
        resolved["sv_path"] = str(shared / "GPT_SoVITS/pretrained_models/sv/pretrained_eres2netv2w24s4ep4.ckpt")
        validation_parameters = dict(parameters)
        if request.get("device_selection") or parameters.get("device_selection"):
            for key in ("gpu_1a", "gpu_1b", "gpu_1c", "gpu_sovits", "gpu_gpt"):
                validation_parameters.pop(key, None)
        _validate_parameters(validation_parameters, version, kind, errors)
        if kind in ("dataset_1a", "dataset_all"):
            _model_directory(resolved["bert_path"], "BERT", errors)
            if version != "v1" and any(sample["language"] == "zh" for sample in samples):
                g2pw = shared / "GPT_SoVITS/text/G2PWModel"
                for name in ("g2pW.onnx", "config.py", "POLYPHONIC_CHARS.txt", "MONOPHONIC_CHARS.txt",
                             "bopomofo_to_pinyin_wo_tune_dict.json", "char_bopomofo_dict.json"):
                    _file_required(str(g2pw / name), "G2PW", errors)
        if kind in ("dataset_1b", "dataset_all"):
            _model_directory(resolved["ssl_path"], "HuBERT", errors, feature=True)
            if "Pro" in version:
                _file_required(resolved["sv_path"], "Pro说话人特征模型", errors)
        if kind in ("dataset_1c", "dataset_all", "sovits_train"):
            _file_required(resolved["pretrained_g"], "SoVITS G底模", errors)
        if kind == "sovits_train" and not is_lora_version(version):
            _file_required(resolved["pretrained_d"], "SoVITS D底模", errors)
        if kind == "gpt_train":
            _file_required(resolved["pretrained_gpt"], "GPT底模", errors)
        required = required_dataset_stages(kind)
        # Queueing freezes the user's exact confirmed dataset. Never discover
        # a different/newer matching run later when this task is dispatched.
        if required and not request.get("dataset_id"):
            errors.append("请明确选择已验证的数据集ID，再执行1C或模型训练。")
        model_identity = {} if training else dataset_model_identity(request)
        directory, manifest = (find_dataset(request, samples, required, errors, model_identity)
                               if request.get("dataset_id") else (None, None))
        if request.get("dataset_id") and directory is None:
            errors.append("所选数据集ID与当前输入、版本、模型路径或已验证阶段不匹配；请选择兼容数据集或新建格式化运行。")
        if required and directory is None:
            errors.append("尚无与当前输入及版本一致的已验证格式化数据集（需要%s）；请先完成格式化。" % "/".join(required))
        if directory:
            resolved.update(dataset_dir=directory, dataset_id=manifest["dataset_id"], dataset_manifest=manifest)
            try:
                from .validation import validate_dataset
                stages = () if decode and kind in ("gpt_train", "sovits_train") else (("gpt",) if kind == "gpt_train" else required)
                for stage in stages:
                    validate_dataset(stage, directory, samples, version)
            except (OSError, ValueError, EOFError, wave.Error) as exc:
                errors.append("格式化产物已缺失或损坏：%s" % exc)
        else:
            dataset_id = request.get("dataset_id") or request.get("task_id") or "preview"
            resolved.update(dataset_id=dataset_id, dataset_dir=str(new_run_directory(request)))
        if training:
            resolved["model_dir"] = str(new_run_directory(request, training=True))
        if not errors:
            _windows_output_check(request, resolved, samples)
        # Training consumes the selected formatted data; retain its provenance
        # identity for resume without reopening the original audio.
        resolved["input_signature"] = manifest["input_signature"] if directory else sample_signature(samples)
        resolved["model_identity"] = model_identity
        resolved["list_sha256"] = list_sha
        if kind in ("sovits_train", "gpt_train"):
            resolved["entry"] = training_entry(version, kind)
        resolved["template"] = str(root / config_template(version, kind))
        _file_required(resolved["template"], "GSV配置模板", errors)
        if request.get("resume_from") and kind not in ("sovits_train", "gpt_train"):
            errors.append("格式化任务没有训练续训入口；可以重试该阶段。")
        if bundle.local_source is not None:
            resolved["source_fingerprint"] = bundle.local_source["source_fingerprint"]
        else:
            from .overlay import verify_source
            try:
                verified_source = verify_source(root)
                resolved["source_fingerprint"] = verified_source[1]
                if decode:
                    resolved["source_verification"] = verified_source
            except (OSError, ValueError) as exc:
                errors.append(str(exc))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        errors.append(str(exc))
    result["ok"] = not errors
    return result
