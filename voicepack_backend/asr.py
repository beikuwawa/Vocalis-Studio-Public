"""Offline ASR adapters and immutable per-file journals (Python 3.9).

UI imports use only the standard library. Model libraries are imported lazily,
inside the external worker after its Windows Job has been assigned.
"""

from voicepack_backend.project_paths import project_descriptor_path

from voicepack_backend.project_paths import speaker_path
import contextlib
import faulthandler
import gc
import hashlib
import importlib.metadata
import json
import math
import os
import re
import socket
import subprocess
import sys
from pathlib import Path

from .configuration import LANGUAGES, normalize_project_language
from .storage import contained_path, file_hash, read_json, safe_id, utc_now, write_json, write_text_atomic
from .portable_runtime import install_dll_directories, runtime_locations as _runtime_locations
from .runtime_file_identity import file_change_token, reliable_file_token


MODEL_NAMES = {
    "funasr_path": "speech_paraformer-large_asr_nat-zh-cn-16k-common-vocab8404-pytorch",
    "vad_path": "speech_fsmn_vad_zh-cn-16k-common-pytorch",
    "punc_path": "punc_ct-transformer_zh-cn-common-vocab272727-pytorch",
}
AUDIO_SUFFIXES = frozenset((".wav", ".flac", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wma", ".aiff", ".aif"))
LANGUAGE_CODES = frozenset(("auto", "zh", "en", "ja", "ko", "yue"))
DATASET_ANNOTATION = "dataset_annotation"
REFERENCE_TEXT = "reference_text"


def asr_purpose(request):
    """Old requests remain dataset jobs; a new purpose never changes silently."""
    value = request.get("parameters", {}).get("purpose", DATASET_ANNOTATION)
    if value not in (DATASET_ANNOTATION, REFERENCE_TEXT):
        raise ValueError("不支持的ASR任务用途：%r" % value)
    return value


def reference_asr_dir(request):
    return contained_path(request["project_path"], speaker_path(request["project_path"], request["speaker_id"], "tasks") /
                          safe_id(request.get("task_id") or "preview", "任务ID") / "reference_asr")


def reference_asr_language(value):
    """Reference prompt language is independent of the project's target language."""
    aliases = {"all_zh": "zh", "all_ja": "ja", "all_ko": "ko", "all_yue": "yue",
               "auto_yue": "auto"}
    value = aliases.get(value, LANGUAGES.get(value, value))
    if value not in LANGUAGE_CODES:
        raise ValueError("参考音频识别语种不支持：%s" % value)
    return value


def _reference_source(request, item):
    inputs = request["inputs"]
    source = inputs.get("source_audio_path", "")
    digest = inputs.get("source_audio_sha256", "")
    if not isinstance(source, str) or not source or not Path(source).is_absolute() or "\x00" in source:
        raise ValueError("参考文本ASR缺少冻结的原音频来源。")
    if not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
        raise ValueError("参考文本ASR缺少有效的来源SHA-256。")
    if digest.lower() != item["sha256"].lower():
        raise ValueError("参考文本ASR来源与任务私有音频SHA-256不一致。")
    return str(Path(source).resolve()), digest.lower()


def validate_reference_asr_result(request, result, verify_audio_hash=True):
    """Validate a private single-file result without touching AnnotationStore."""
    if asr_purpose(request) != REFERENCE_TEXT or not isinstance(result, dict):
        raise ValueError("不是参考文本ASR结果。")
    directory = reference_asr_dir(request)
    metadata_path, transcript_path = directory / "metadata.json", directory / "transcript.json"
    if (Path(result.get("metadata_path", "")).resolve() != metadata_path
            or Path(result.get("transcript_path", "")).resolve() != transcript_path):
        raise ValueError("参考文本ASR结果不属于本任务私有目录。")
    frozen = read_frozen_items(request["inputs"]["items_path"], request["inputs"]["items_sha256"],
                               verify_hash=verify_audio_hash)
    if len(frozen) != 1 or frozen[0].get("input_error") or frozen[0].get("skip_reason"):
        raise ValueError("参考文本ASR冻结输入必须是一个未改变的有效音频。")
    item = frozen[0]
    contained_path(directory.parent, request["inputs"]["items_path"])
    contained_path(directory.parent, item["path"])
    source, source_sha = _reference_source(request, item)
    metadata, transcript = read_json(metadata_path), read_json(transcript_path)
    identity = {"task_id": request["task_id"], "project_id": request["project_id"],
                "speaker_id": request["speaker_id"], "purpose": REFERENCE_TEXT}
    for value in (result, metadata, transcript):
        if not isinstance(value, dict) or any(value.get(key) != expected for key, expected in identity.items()):
            raise ValueError("参考文本ASR结果用途或项目、说话人、任务归属不一致。")
        if value.get("source_audio_path") != source or value.get("source_audio_sha256") != source_sha:
            raise ValueError("参考文本ASR来源快照不一致。")
    if (metadata.get("schema_version") != 1 or transcript.get("schema_version") != 1
            or metadata.get("validated") is not True or result.get("validated") is not True
            or metadata.get("outcome") != "succeeded" or result.get("outcome") != "succeeded"
            or metadata.get("human_reviewed") is not False):
        raise ValueError("参考文本ASR没有完整成功的验证结果。")
    records = metadata.get("items")
    if not isinstance(records, list) or len(records) != 1:
        raise ValueError("参考文本ASR必须只有一个逐文件结果。")
    record = records[0]
    if (not isinstance(record, dict) or record.get("status") != "succeeded"
            or any(record.get(key) != item.get(key) for key in ("item_id", "path", "sha256", "size", "mtime_ns"))):
        raise ValueError("参考文本ASR逐文件结果与冻结音频不一致。")
    stats = stats_for(records)
    for value in (metadata.get("stats"), result.get("stats")):
        if value != stats or not isinstance(value, dict) or any(type(count) is not int for count in value.values()):
            raise ValueError("参考文本ASR完成计数与逐项结果不一致。")
    text, language = record.get("text"), record.get("language")
    if not isinstance(text, str) or not text.strip() or "\x00" in text or language not in LANGUAGE_CODES - {"auto"}:
        raise ValueError("参考文本ASR文本为空或实际语种无效。")
    duration = record.get("duration_seconds")
    if type(duration) not in (int, float) or not math.isfinite(duration) or not 3 <= duration <= 10:
        raise ValueError("参考文本ASR音频时长不满足实际GSV参考要求。")
    expected_language = reference_asr_language(request["parameters"].get("language", "auto"))
    if expected_language != "auto" and language != expected_language:
        raise ValueError("参考文本ASR实际语种与请求语种不一致。")
    for value in (result, transcript):
        if value.get("text") != text or value.get("language") != language or value.get("human_reviewed") is not False:
            raise ValueError("参考文本ASR候选文本或校对状态不一致。")
    if (transcript.get("audio_path") != item["path"] or transcript.get("audio_sha256") != item["sha256"]
            or metadata.get("items_path") != request["inputs"]["items_path"]
            or metadata.get("items_sha256") != request["inputs"]["items_sha256"]):
        raise ValueError("参考文本ASR候选没有绑定本次音频快照。")
    digest = file_hash(transcript_path)
    if metadata.get("transcript_sha256") != digest or result.get("transcript_sha256") != digest:
        raise ValueError("参考文本ASR候选文件校验值不一致。")
    outputs = result.get("outputs")
    if (not isinstance(outputs, list) or len(outputs) != 2
            or any(not isinstance(path, str) for path in outputs)
            or set(outputs) != {str(metadata_path), str(transcript_path)}
            or any(not Path(path).is_file() or not Path(path).stat().st_size for path in outputs)):
        raise ValueError("参考文本ASR产物清单不完整或含无关文件。")
    return dict(metadata, transcript=transcript, metadata_path=str(metadata_path), transcript_path=str(transcript_path))


def default_models(root, model_size="large-v3", *, resources=None):
    directory = Path(resources).resolve() if resources else Path(root).resolve() / "tools/asr/models"
    values = {key: str(directory / name) for key, name in MODEL_NAMES.items()}
    values["model_path"] = str(directory / ("faster-whisper-" + model_size))
    return values


def model_sizes(gsv_root=None):
    """Audited local WebUI choices, without importing its discovery function."""
    return ["tiny", "tiny.en", "base", "base.en", "small", "small.en", "medium", "medium.en",
            "large", "large-v1", "large-v2", "large-v3"]


def freeze_items(paths):
    """Build a content-bound input snapshot; callers persist it atomically."""
    items, seen = [], set()
    for raw in paths:
        path = Path(raw).resolve()
        key = str(path).casefold()
        if key in seen:
            continue
        seen.add(key)
        if not path.is_file():
            raise ValueError("输入不是文件：%s" % path)
        stat = path.stat()
        token = file_change_token(path)
        digest = file_hash(path)
        after = path.stat()
        if (stat.st_size != after.st_size or stat.st_mtime_ns != after.st_mtime_ns
                or stat.st_ino != after.st_ino or stat.st_ctime_ns != after.st_ctime_ns
                or (token is not None and file_change_token(path) != token)):
            raise ValueError("冻结输入时文件发生变化：%s" % path)
        item = {"item_id": hashlib.sha256(os.path.normcase(str(path)).encode("utf-8")).hexdigest()[:24],
                      "path": str(path), "name": path.name, "size": stat.st_size,
                      "mtime_ns": stat.st_mtime_ns, "ino": stat.st_ino,
                      "ctime_ns": stat.st_ctime_ns, "sha256": digest,
                      "file_change_token": token}
        if path.suffix.lower() not in AUDIO_SUFFIXES:
            item["skip_reason"] = "不支持的文件类型"
        items.append(item)
    if not items:
        raise ValueError("没有可识别的音频文件")
    return {"schema_version": 1, "created_at": utc_now(), "items": items}


def read_frozen_items(path, expected_hash=None, verify_hash=False):
    source = Path(path)
    if not source.is_file():
        raise ValueError("ASR冻结输入清单不存在：%s" % source)
    if expected_hash and file_hash(source) != expected_hash:
        raise ValueError("ASR输入清单已改变，须重新提交")
    snapshot = read_json(source)
    if snapshot.get("schema_version", 1) != 1 or not isinstance(snapshot.get("items"), list) or not snapshot["items"]:
        raise ValueError("ASR输入清单格式不正确或为空")
    seen, paths, items = set(), set(), []
    for raw in snapshot["items"]:
        item = dict(raw)
        safe_id(item["item_id"], "音频条目ID")
        audio = Path(item["path"])
        if not audio.is_absolute() or "|" in str(audio):
            raise ValueError("音频路径不适用于GSV标注：%s" % audio)
        if audio.suffix.lower() not in AUDIO_SUFFIXES:
            item.setdefault("skip_reason", "不支持的文件类型")
        elif item.get("skip_reason"):
            raise ValueError("支持的音频格式不能未经识别被标记为跳过：%s" % audio)
        if item["item_id"] in seen or str(audio.resolve()).casefold() in paths:
            raise ValueError("ASR输入清单含重复条目")
        seen.add(item["item_id"])
        paths.add(str(audio.resolve()).casefold())
        if type(item.get("size")) is not int or item["size"] < 0 or type(item.get("mtime_ns")) is not int:
            raise ValueError("ASR输入清单缺少有效文件属性")
        if not re.fullmatch(r"[a-fA-F0-9]{64}", item.get("sha256", "")):
            raise ValueError("ASR输入清单缺少SHA-256")
        if item.get("skip_reason"):
            pass
        elif not audio.is_file():
            # Missing/changed individual inputs are item failures, not a reason
            # to discard the other frozen files in an ASR batch.
            item["input_error"] = "音频文件不存在：%s" % audio
        else:
            stat = audio.stat()
            if not stat.st_size:
                item["input_error"] = "音频文件为空：%s" % audio
            elif (stat.st_size != item["size"] or stat.st_mtime_ns != item["mtime_ns"]
                    or ("ino" in item and stat.st_ino != item["ino"])
                    or ("ctime_ns" in item and stat.st_ctime_ns != item["ctime_ns"])):
                item["input_error"] = "音频文件与提交快照不一致：%s" % audio
            elif verify_hash and file_hash(audio) != item["sha256"]:
                item["input_error"] = "音频内容与提交快照不一致：%s" % audio
        items.append(item)
    return items


def _resolve(root, raw):
    path = Path(raw)
    return str((path if path.is_absolute() else root / path).resolve())


def _require(path, label, errors):
    if not Path(path).is_file() or not Path(path).stat().st_size:
        errors.append("%s缺少文件或文件为空：%s" % (label, path))


def _funasr_assets(directory, label, errors):
    path = Path(directory)
    for name in ("configuration.json", "config.yaml", "model.pt"):
        _require(path / name, label, errors)
    if (path / "requirements.txt").exists():
        errors.append("离线ASR禁止自动安装模型requirements，请先审计：%s" % (path / "requirements.txt"))
    if (path / "configuration.json").is_file():
        try:
            configuration = read_json(path / "configuration.json")
            def check(value):
                for child in value.values():
                    if isinstance(child, dict):
                        check(child)
                    elif isinstance(child, str):
                        resource = contained_path(path, path / child)
                        _require(resource, label, errors)
            check(configuration.get("file_path_metas", {}))
        except (OSError, ValueError, TypeError) as exc:
            errors.append("%s本地配置不正确：%s" % (label, exc))


def declared_asr_engines():
    from .local_gsv import resolve_local_gsv
    try:
        profile = resolve_local_gsv(kind="asr")
    except (OSError, ValueError):
        return ()
    return tuple(engine for engine, result in profile["capabilities"].items() if result["available"])


def inspect_asr_request(request):
    """Pure stdlib preflight; no imports, downloads, models or writes."""
    errors, warnings, resolved, items = [], [], {}, []
    result = {"ok": False, "errors": errors, "warnings": warnings,
              "resolved": resolved, "samples": items, "runtime_python": ""}
    try:
        inputs, parameters = request["inputs"], request["parameters"]
        purpose = asr_purpose(request)
        resolved["purpose"] = purpose
        from .bundles import request_bundle, request_runtime_identity
        bundle = request_bundle(request)
        root = bundle.shared_root
        local_source = bundle.local_source
        standalone = bundle.asr_runtime is not None
        if not standalone and local_source is None:
            marker = (root / "gsv_profile.json").is_file()
            if not inputs.get("gsv_root") or not (root / ("config.py" if marker else "webui.py")).is_file():
                raise ValueError("GSV目录不正确：%s" % root)
            if marker:
                from .gsv_profile import verify_profile
                verify_profile(root, "legacy")
        resolved["gsv_root"] = str(root)
        resolved["shared_root"] = str(root)
        resolved["backend_bundle_id"] = bundle.bundle_id
        resolved["runtime_profile"] = request_runtime_identity(request, bundle)
        resolved["local_gsv_source"] = local_source
        resolved["standalone_asr"] = standalone
        resolved["runtime_origin"] = "standalone" if standalone else "local_gsv" if local_source else "managed"
        resolved["registered_models"] = standalone or bool(local_source and parameters.get("model_id"))
        result["runtime_python"] = str(bundle.runtime_python)
        _require(result["runtime_python"], "ASR Python", errors)
        resolved["ffmpeg"] = str(bundle.ffmpeg)
        resolved["ffprobe"] = str(bundle.ffprobe)
        _require(resolved["ffmpeg"], "FFmpeg", errors)
        audio_dir = Path(inputs.get("audio_dir", "")).resolve()
        if not inputs.get("audio_dir") or not audio_dir.is_dir():
            raise ValueError("音频目录不存在或未选择：%s" % audio_dir)
        resolved["audio_dir"] = str(audio_dir)
        if request.get("preview") and purpose == REFERENCE_TEXT:
            reference = Path(inputs.get("ref_audio_path") or inputs.get("source_audio_path") or "")
            if not reference.is_file() or not reference.stat().st_size or reference.suffix.lower() not in AUDIO_SUFFIXES:
                errors.append("请选择存在、非空且格式受支持的参考音频。")
            else:
                from .reference_audio import MAX_REFERENCE_BYTES
                if reference.stat().st_size > MAX_REFERENCE_BYTES:
                    errors.append("参考音频超过64MB，请选择3～10秒短音频。")
        elif request.get("preview"):
            # Preview checks only the selected folder's current level. The
            # formal request uses its immutable items.json, never a re-scan.
            if not any(path.is_file() and path.suffix.lower() in AUDIO_SUFFIXES for path in audio_dir.iterdir()):
                errors.append("音频目录当前层没有支持的音频文件：%s" % audio_dir)
        else:
            with os.scandir(str(audio_dir)):
                pass  # prove directory readability without changing inputs
        safe_id(request["speaker_id"], "说话人ID")
        safe_id(request.get("task_id") or "preview", "任务ID")
        config = read_json(project_descriptor_path(request["project_path"]))
        resolved["project_language"] = normalize_project_language(config.get("language"))
        if request["speaker_id"] not in [speaker["id"] for speaker in config["speakers"]]:
            raise ValueError("项目中不存在请求的说话人")
        if not request.get("project_id"):
            raise ValueError("项目ID未保存")
        engine = parameters.get("engine", "faster_whisper")
        if engine not in ("faster_whisper", "funasr", "qwen_asr"):
            raise ValueError("ASR引擎不支持：%s" % engine)
        if standalone and engine not in bundle.asr_runtime["engines"]:
            raise ValueError("该独立 ASR 运行组件未提供 %s。" % engine)
        if local_source and not local_source["capabilities"].get(engine, {}).get("available"):
            raise ValueError("当前冻结的本地 ASR 配置未启用 %s。" % engine)
        language = parameters.get("language", normalize_project_language(config.get("language")))
        language = reference_asr_language(language) if purpose == REFERENCE_TEXT else LANGUAGES.get(language, language)
        if language not in LANGUAGE_CODES:
            errors.append("ASR语种不支持：%s（项目jp映射为ja）" % language)
        if engine == "funasr" and language != "zh":
            errors.append("本地FunASR仅验证中文路线；粤语UniASR模型缺失且旧配置兼容性尚未验证。")
        device, precision = parameters.get("device", "auto"), parameters.get("compute_type", "float16")
        if device not in ("auto", "cpu", "cuda"):
            errors.append("ASR设备须为auto、cpu或cuda")
        if precision not in ("float16", "float32", "int8"):
            errors.append("ASR精度须为float16、float32或int8")
        if device == "cpu" and precision == "float16":
            errors.append("CPU不支持float16，请明确选择float32或int8")
        if engine == "funasr" and precision != "float32":
            errors.append("本地FunASR路线仅接入float32；不得把未接通的精度当作可用。")
        if engine == "qwen_asr" and precision not in ("float32", "float16"):
            errors.append("本地 Qwen ASR 支持 float32，以及 CUDA 下的 float16。")
        index = parameters.get("gpu_index", 0)
        if type(index) is not int or index < 0:
            errors.append("GPU索引须为非负整数")
        resolved.update(engine=engine, language=language, device=device, compute_type=precision, gpu_index=index)
        resolved["expected_language"] = language
        if resolved["registered_models"]:
            from .asr_models import model_issues

            keys = ("model_path", "vad_path", "punc_path") if engine == "funasr" else ("model_path",)
            for key in keys:
                raw = parameters.get(key)
                if not isinstance(raw, str) or not Path(raw).is_absolute():
                    raise ValueError("此任务未登记 %s 的绝对路径，请回到设置重新定位 ASR 模型。" % key)
                resolved[key] = raw
            if request.get("preview"):
                issues = ["模型目录不存在：%s" % resolved[key] for key in keys if not Path(resolved[key]).is_dir()]
            else:
                resolved["model_assets"] = {}
                issues = model_issues(engine, resolved, custom=parameters.get("model_id", "").startswith("custom:"),
                                      assets=resolved["model_assets"])
            if issues:
                errors.extend(["ASR 模型不可用，请回到设置重新定位。", *issues])
        elif engine == "qwen_asr":
            raise ValueError("Qwen ASR 需要已确认的本地模型绝对路径。")
        else:
            size = parameters.get("model_size", "large-v3")
            if size not in model_sizes():
                errors.append("Faster-Whisper模型尺寸不在本地WebUI选项中：%s" % size)
                size = "large-v3"
            defaults = default_models(root, size, resources=local_source["resources"] if local_source else None)
            model_path = parameters.get("model_path") or defaults["model_path" if engine == "faster_whisper" else "funasr_path"]
            resolved.update(model_path=_resolve(root, model_path),
                            vad_path=_resolve(root, parameters.get("vad_path") or defaults["vad_path"]),
                            punc_path=_resolve(root, parameters.get("punc_path") or defaults["punc_path"]))
            if engine == "faster_whisper":
                for name in ("model.bin", "config.json", "tokenizer.json", "preprocessor_config.json"):
                    _require(Path(resolved["model_path"]) / name, "Faster-Whisper本地模型", errors)
                if not any(Path(resolved["model_path"]).glob("vocabulary.*")):
                    errors.append("Faster-Whisper缺少本地词表：%s" % resolved["model_path"])
            else:
                for key, label in (("model_path", "FunASR"), ("vad_path", "VAD"), ("punc_path", "标点")):
                    _funasr_assets(resolved[key], label, errors)
        items_path = inputs.get("items_path")
        if items_path:
            contained_path(request["project_path"], items_path)
            if not re.fullmatch(r"[a-fA-F0-9]{64}", inputs.get("items_sha256", "")):
                errors.append("ASR冻结清单须保存SHA-256，不能在执行时扫描目录")
            items.extend(read_frozen_items(items_path, inputs.get("items_sha256")))
            if all(item.get("skip_reason") for item in items):
                errors.append("输入清单中没有支持的音频文件；所有条目均已标为跳过。")
            if any(item.get("input_error") for item in items):
                warnings.append("部分音频已缺失或改变，将逐项报告失败，不影响其他冻结条目。")
            resolved["items_path"] = str(Path(items_path).resolve())
            if purpose == REFERENCE_TEXT:
                if len(items) != 1 or items[0].get("skip_reason"):
                    raise ValueError("参考文本ASR只能识别一个明确选中的音频。")
                if items[0].get("input_error"):
                    raise ValueError(items[0]["input_error"])
                from .reference_audio import MAX_REFERENCE_BYTES
                if items[0]["size"] > MAX_REFERENCE_BYTES:
                    raise ValueError("参考音频超过64MB，请选择3～10秒短音频。")
                task_root = reference_asr_dir(request).parent
                contained_path(task_root, items_path)
                contained_path(task_root, items[0]["path"])
                source, source_sha = _reference_source(request, items[0])
                resolved.update(source_audio_path=source, source_audio_sha256=source_sha)
        elif not request.get("preview"):
            errors.append("请先冻结音频输入清单，再提交ASR任务")
        if request.get("resume_from"):
            errors.append("ASR不支持训练续训；请用失败条目重试创建新任务")
        if purpose == REFERENCE_TEXT and (parameters.get("parent_revision") or parameters.get("retry_source_manifest")):
            errors.append("参考文本ASR不能关联训练标注修订。")
        elif parameters.get("retry_source_manifest"):
            source = contained_path(request["project_path"], parameters["retry_source_manifest"])
            parent = read_json(source)
            if parent.get("project_id") != request["project_id"] or parent.get("speaker_id") != request["speaker_id"]:
                errors.append("ASR重试父记录不属于当前项目或说话人")
        resolved["annotation_dir"] = str(reference_asr_dir(request) if purpose == REFERENCE_TEXT else
            contained_path(request["project_path"], speaker_path(request["project_path"], request["speaker_id"], "dataset") / "annotations" /
                           (request.get("task_id") or "preview")))
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        errors.append(str(exc))
    result["ok"] = not errors
    return result


@contextlib.contextmanager
def offline_guard():
    """Reject network and child installers during third-party ASR loading."""
    def blocked(*args, **kwargs):
        raise RuntimeError("离线ASR已阻止网络访问或自动安装；请手动准备完整本地模型。")
    originals = [(socket, "create_connection", socket.create_connection),
                 (socket.socket, "connect", socket.socket.connect),
                 (socket.socket, "connect_ex", socket.socket.connect_ex)]
    try:
        for module, name, _ in originals:
            setattr(module, name, blocked)
        # FunASR's downloader is deliberately bypassed by supplying model_conf;
        # deny its installer as an additional guard against future library drift.
        yield
    finally:
        for module, name, original in originals:
            setattr(module, name, original)


def runtime_locations(root=None, *, local_source=None, standalone=False):
    """Owned-process SDK and native DLL origins, without importing models."""
    if root is None:
        from .tool_paths import get_tool_paths
        root = get_tool_paths().gsv_root
    return _runtime_locations(root, local_source=local_source, standalone=standalone)


def import_gsv_whisper(source):
    """Match the GSV Windows ASR entry's native-library initialization order."""
    try:
        install_dll_directories(source["root"], local_source=source)
        # The release imports Torch first. Its Windows initializer loads the
        # runtime's torch/lib DLLs before faster_whisper imports CTranslate2.
        import torch
        import faster_whisper
    except Exception as exc:
        raise RuntimeError(
            f"本地 GSV 的 Faster Whisper 运行依赖加载失败。Python：{sys.executable}；"
            f"GSV：{source['root']}。{type(exc).__name__}: {exc}"
        ) from exc
    return faster_whisper


def asr_capabilities(root, engine=None, *, local_source=None, standalone=False, device=None, gpu_index=0):
    """Device/precision probe only; does not construct a recognition model."""
    # One process-local search policy is shared with preprocessing and training.
    # The retained handles belong to portable_runtime for the process lifetime.
    install_dll_directories(root, local_source=local_source, standalone=standalone)
    if engine in ("funasr", "qwen_asr") and (local_source is not None or standalone):
        count = 0
        if device != "cpu":
            import torch
            count = torch.cuda.device_count() if torch.cuda.is_available() else 0
        supported_cuda = ["float32"] if engine == "funasr" else ["float16", "float32"]
        return {"asr_models_loaded": False, "ctranslate2": None, "cuda_device_count": count,
                "compute_types_cpu": ["float32"], "compute_types_cuda": supported_cuda if count else [],
                "faster_whisper": None, engine: importlib.metadata.version(engine.replace("_", "-")), "_dll_handles": [],
                "runtime_locations": runtime_locations(root, local_source=local_source, standalone=standalone)}
    if local_source is not None and engine == "faster_whisper":
        faster_whisper = import_gsv_whisper(local_source)
        versions = {"faster_whisper": getattr(faster_whisper, "__version__", None), "funasr": None}
    else:
        declared = (engine,) if engine is not None else declared_asr_engines()
        versions = {name: importlib.metadata.version(package) if name in declared else None
                    for name, package in (("faster_whisper", "faster-whisper"), ("funasr", "funasr"))}
    import ctranslate2
    count = ctranslate2.get_cuda_device_count() if device != "cpu" else 0
    return {"asr_models_loaded": False, "ctranslate2": ctranslate2.__version__,
            "cuda_device_count": count,
            "compute_types_cpu": sorted(ctranslate2.get_supported_compute_types("cpu")) if device in (None, "cpu", "auto") else [],
            "compute_types_cuda": sorted(ctranslate2.get_supported_compute_types("cuda", gpu_index))
                                 if gpu_index < count else [],
            **versions, "_dll_handles": [],
            "runtime_locations": runtime_locations(root, local_source=local_source, standalone=standalone)}


class _LogStream:
    encoding = "utf-8"
    errors = "replace"
    def __init__(self, worker, name):
        self.worker, self.name, self.pending = worker, name, ""
    def write(self, value):
        if self.worker is None:
            # A retained third-party logger can outlive the task that imported it.
            # sys.stderr now belongs to the active task (or the resident worker).
            return sys.stderr.write(value)
        self.pending += value.replace("\r", "\n")
        while "\n" in self.pending:
            line, self.pending = self.pending.split("\n", 1)
            if line.strip():
                self.worker.log(line, self.name)
        return len(value)
    def flush(self):
        if self.pending.strip():
            self.worker.log(self.pending, self.name)
        self.pending = ""
    def isatty(self):
        return False
    def writable(self):
        return True


def _funasr_config(directory, device):
    from omegaconf import OmegaConf
    root = Path(directory)
    config = OmegaConf.to_container(OmegaConf.load(str(root / "config.yaml")), resolve=True)
    meta = read_json(root / "configuration.json")["file_path_metas"]
    def expand(value):
        return {key: expand(child) if isinstance(child, dict) else str(contained_path(root, root / child))
                for key, child in value.items()}
    def merge(destination, values):
        for key, value in values.items():
            if isinstance(value, dict):
                merge(destination.setdefault(key, {}), value)
            else:
                destination[key] = value
    merge(config, expand(meta))
    checkpoint = config.pop("init_param")
    config.update(model_path=str(root), device=device, ncpu=2, model_conf=config.get("model_conf", {}),
                  disable_pbar=True, disable_log=True, check_latest=False, disable_update=True, fp16=False)
    return config, checkpoint


def _strict_funasr_load(model, checkpoint):
    import torch
    state = torch.load(checkpoint, map_location="cpu", weights_only=True)
    for key in ("state_dict", "model_state_dict", "model"):
        if key in state and isinstance(state[key], dict):
            state = state[key]
    expected = model.state_dict()
    # The bundled loader accepts the module. prefix. Preserve that mapping,
    # but never merge random initialized destination keys over missing weights.
    mapped = {key: state[key] if key in state else state["module." + key]
              for key in expected if key in state or "module." + key in state}
    extra = set(state) - set(expected) - {"module." + key for key in expected}
    if extra or len(mapped) != len(expected):
        raise ValueError("FunASR底模键不匹配：missing=%s unexpected=%s" % (sorted(set(expected)-set(mapped))[:8], sorted(extra)[:8]))
    model.load_state_dict(mapped, strict=True)


def check_whisper_language(model, resolved):
    expected = resolved.get("expected_language", resolved["project_language"])
    if expected != "auto" and expected not in model.supported_languages:
        label = "请求参考语种" if resolved.get("purpose") == REFERENCE_TEXT else "请求打标语种"
        raise ValueError("所选Whisper模型不支持%s：%s" % (label, expected))


def load_engine(resolved):
    """Return the requested real engine; never implicitly switch on zh."""
    log = resolved.get("_log", lambda message: None)
    log("ASR：检查%s设备与精度能力" % ("CTranslate2" if resolved["engine"] == "faster_whisper" else "PyTorch"))
    device = resolved["device"]
    local_source = resolved.get("local_gsv_source")
    standalone = resolved.get("standalone_asr", False)
    if local_source is not None:
        from .native_gsv_io import protect_gsv_root
        protect_gsv_root(local_source["root"])
    selection = {"device": device, "gpu_index": resolved["gpu_index"]} if local_source is not None or standalone else {}
    capabilities = asr_capabilities(resolved["gsv_root"], resolved["engine"], local_source=local_source,
                                    standalone=standalone, **selection)
    if device == "auto":
        device = "cuda" if capabilities["cuda_device_count"] else "cpu"
    if device == "cuda" and resolved["gpu_index"] >= capabilities["cuda_device_count"]:
        raise ValueError("请求的CUDA设备不存在：%s" % resolved["gpu_index"])
    if resolved["compute_type"] not in capabilities["compute_types_" + device]:
        raise ValueError("设备%s不支持精度%s；请明确调整设置" % (device, resolved["compute_type"]))
    resolved["actual_device"] = device
    # Retain handles throughout inference. Losing add_dll_directory handles
    # could remove the torch/cuDNN directory before CTranslate2 loads its DLL.
    resolved["_dll_handles"] = capabilities.pop("_dll_handles")
    resolved["capabilities"] = capabilities
    if local_source is not None:
        from .native_gsv_asr import load_entry
        entry = load_entry(resolved)
        capabilities["native_entry"] = entry.__file__
        log(f"原生 ASR 入口：{entry.__file__} | Python={sys.executable} | 模型={resolved['model_path']}")
    if resolved["engine"] == "faster_whisper":
        if local_source is None and capabilities["faster_whisper"] != "1.1.1":
            raise ValueError("Faster-Whisper版本与已审计的1.1.1不同，请先重新核对适配器")
        from faster_whisper import WhisperModel
        log("ASR：从本地目录构造Faster-Whisper模型")
        model = WhisperModel(resolved["model_path"], device=device, device_index=resolved["gpu_index"],
                             compute_type=resolved["compute_type"], local_files_only=True, cpu_threads=2)
        check_whisper_language(model, resolved)
        resolved["actual_compute_type"] = getattr(model.model, "compute_type", resolved["compute_type"])
        if local_source is not None or (standalone and device == "cuda"):
            actual_device = model.model.device
            actual_type = model.model.compute_type
            resolved["actual_device"] = actual_device
            log(f"ASR：CTranslate2 {capabilities['ctranslate2']} model.device={actual_device} "
                f"device_index={model.model.device_index} compute_type={actual_type}")
            if actual_device != device:
                raise ValueError(f"Faster Whisper 模型实际使用 {actual_device}，与请求的 {device} 不符。")
        return model
    if resolved["engine"] == "qwen_asr":
        from .qwen_asr_adapter import load
        return load(resolved, device)
    version = capabilities["funasr"]
    log(f"ASR：导入本地 FunASR {version} 及模型注册表")
    from funasr import AutoModel
    if not callable(getattr(AutoModel, "generate", None)):
        raise ValueError(f"FunASR {version} 缺少 AutoModel.generate，不能识别音频。")
    log("ASR：FunASR导入完成，准备本地模型配置")
    import torch
    if device == "cuda" and (not torch.cuda.is_available() or resolved["gpu_index"] >= torch.cuda.device_count()):
        raise ValueError("FunASR的PyTorch CUDA设备不可用，不能自动改为CPU")
    import funasr.auto.auto_model as auto_module
    import funasr.utils.install_model_requirements as install_module
    def blocked(*args, **kwargs):
        raise RuntimeError("FunASR下载及自动依赖安装已禁用")
    auto_module.download_model = blocked
    install_module.install_requirements = blocked
    actual_device = "cuda:%s" % resolved["gpu_index"] if device == "cuda" else "cpu"
    if device == "cuda" and resolved.get("local_gsv_source"):
        sample = torch.ones((2, 2), dtype=torch.float32, device=actual_device)
        if (sample @ sample).sum().item() != 8:
            raise RuntimeError("所选 GPU 未通过 FunASR 所用的 Torch float32 运算检查。")
    config, checkpoint = _funasr_config(resolved["model_path"], actual_device)
    vad, vad_checkpoint = _funasr_config(resolved["vad_path"], actual_device)
    punc, punc_checkpoint = _funasr_config(resolved["punc_path"], actual_device)
    config.update(vad_model=vad["model"], vad_kwargs=vad,
                  punc_model=punc["model"], punc_kwargs=punc)
    log("ASR：构造Paraformer、VAD及标点模型（尚未识别）")
    model = AutoModel(**config)
    if model.kwargs.get("device") != actual_device:
        raise ValueError("FunASR设备与冻结设置不一致：%s" % model.kwargs.get("device"))
    for attr, path in (("model", checkpoint), ("vad_model", vad_checkpoint), ("punc_model", punc_checkpoint)):
        component = getattr(model, attr, None)
        if component is None:
            raise ValueError(f"FunASR {version} 未构造本地 {attr}：{path}")
        log("ASR：严格加载本地权重：%s" % path)
        _strict_funasr_load(component, path)
    log("ASR：三项本地模型权重加载完成")
    resolved["actual_compute_type"] = "float32"
    return model


def decode_audio(worker, item, resolved, env):
    import numpy as np
    if item.get("input_error"):
        raise ValueError(item["input_error"])
    source = Path(item["path"])
    before = source.stat()
    if (before.st_size != item["size"] or before.st_mtime_ns != item["mtime_ns"]
            or ("ino" in item and before.st_ino != item["ino"])
            or ("ctime_ns" in item and before.st_ctime_ns != item["ctime_ns"])):
        raise ValueError("音频已改变，不能使用旧任务快照")
    token = file_change_token(source)
    frozen_token = tuple(item.get("file_change_token") or ())
    if reliable_file_token(frozen_token) and token is not None:
        changed = token != frozen_token
    else:
        # Old snapshots and filesystems without reliable change tokens still hash.
        changed = file_hash(source) != item["sha256"]
    if changed:
        raise ValueError("音频已改变，不能使用旧任务快照")
    from .bundles import source_bundle
    decoder = resolved.get("ffmpeg") or str(source_bundle(resolved["gsv_root"]).ffmpeg)
    command = [str(decoder), "-nostdin", "-v", "error",
               "-i", str(source), "-f", "f32le", "-ac", "1", "-ar", "16000", "-"]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               cwd=str(worker.task_dir / "scratch"), env=env)
    worker.child_processes.append(process)
    try:
        while True:
            worker.check_cancel()
            try:
                data, error = process.communicate(timeout=.1)
                break
            except subprocess.TimeoutExpired:
                pass
        if process.returncode:
            raise ValueError("音频解码失败：%s" % error.decode("utf-8", "replace")[-2000:])
        audio = np.frombuffer(data, dtype=np.float32).copy()
        if not audio.size or not np.isfinite(audio).all() or float(np.abs(audio).max()) <= 1e-8:
            raise ValueError("音频为空、静音或包含非有限值")
        after = source.stat()
        if (after.st_size != before.st_size or after.st_mtime_ns != before.st_mtime_ns
                or after.st_ino != before.st_ino or after.st_ctime_ns != before.st_ctime_ns
                or (token is not None and file_change_token(source) != token)):
            raise ValueError("解码过程中音频内容发生变化")
        return audio
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=3)
        worker.child_processes.remove(process)


def recognize(model, audio, item, resolved, worker):
    if resolved.get("local_gsv_source"):
        from .native_gsv_asr import transcribe
        return transcribe(model, audio, resolved, worker)
    if resolved["engine"] == "qwen_asr":
        from .qwen_asr_adapter import recognize as recognize_qwen
        return recognize_qwen(model, audio, resolved, worker)
    if resolved["engine"] == "faster_whisper":
        segments, info = model.transcribe(audio, beam_size=5, vad_filter=True,
                                         vad_parameters={"min_silence_duration_ms": 700},
                                         language=None if resolved["language"] == "auto" else resolved["language"])
        texts = []
        for segment in segments:
            worker.check_cancel()
            texts.append(segment.text)
        return "".join(texts), info.language
    # AutoModel 1.0.27 creates its own key_list and passes key again to its
    # VAD inference. Supplying key through cfg duplicates that keyword.
    # Our stable item ID remains in the journal; it is not the SDK's key.
    result = model.generate(input=audio, fs=16000, disable_pbar=True,
                            batch_size=1)
    worker.check_cancel()
    if not isinstance(result, list) or not result or not isinstance(result[0], dict):
        raise ValueError("FunASR没有返回有效识别记录")
    return result[0].get("text", ""), "zh"


def stats_for(items):
    succeeded = sum(item.get("status") == "succeeded" for item in items)
    failed = sum(item.get("status") == "failed" for item in items)
    skipped = sum(item.get("status") == "skipped" for item in items)
    return {"total": len(items), "processed": succeeded + failed + skipped, "succeeded": succeeded,
            "failed": failed, "skipped": skipped, "pending": len(items) - succeeded - failed - skipped}


def _checked_hash(worker, path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            worker.check_cancel()
            digest.update(chunk)
    return digest.hexdigest()


def _model_asset_matches(asset, stat):
    """Cheap post-load fingerprint: size, mtime, file identity and creation stamp.

    Windows reports creation time as ``st_ctime``; replacing a file changes the
    file index/creation stamp even when the replacement is pre-stamped with the
    old mtime. This is tamper-evident, not tamper-proof: a same-length in-place
    rewrite that also preserves inode and creation time is not detected here.
    Any mismatch triggers the full SHA-256 check as the final arbiter.
    """
    return (stat.st_size == asset["size"] and stat.st_mtime_ns == asset["mtime_ns"]
            and stat.st_ino == asset.get("ino") and stat.st_ctime_ns == asset.get("ctime_ns"))


def _verify_model_assets(worker, identity):
    for assets in identity.values():
        for asset in assets:
            stat = Path(asset["path"]).stat()
            if not _model_asset_matches(asset, stat) and (
                    "sha256" not in asset or _checked_hash(worker, asset["path"]) != asset["sha256"]):
                raise ValueError("加载过程中本地ASR模型内容发生改变：%s" % asset["path"])


def annotation_line(item, speaker_id):
    text = " ".join(str(item.get("text", "")).split())
    language = LANGUAGES.get(item.get("language"), item.get("language"))
    if not text or "|" in text or language not in LANGUAGE_CODES - {"auto"}:
        raise ValueError("识别文本为空、含不可表示的分隔符，或检测语种不适用于GSV：%s" % language)
    return "%s|%s|%s|%s" % (item["path"], safe_id(speaker_id), language.upper(), text)


def _publish_reference_transcript(worker, resolved, metadata, metadata_path):
    """Publish an unreviewed candidate, never a training annotation revision."""
    worker.check_cancel()
    record = metadata["items"][0]
    transcript_path = metadata_path.parent / "transcript.json"
    transcript = {"schema_version": 1, "purpose": REFERENCE_TEXT,
                  "project_id": worker.request["project_id"], "speaker_id": worker.request["speaker_id"],
                  "task_id": worker.task_id, "source_audio_path": resolved["source_audio_path"],
                  "source_audio_sha256": resolved["source_audio_sha256"],
                  "audio_path": record["path"], "audio_sha256": record["sha256"],
                  "text": record["text"], "language": record["language"],
                  "recognized_text": record.get("recognized_text", record["text"]),
                  "human_reviewed": False, "created_at": utc_now()}
    write_json(transcript_path, transcript)
    worker.check_cancel()
    digest = file_hash(transcript_path)
    metadata.update(validated=True, outcome="succeeded", completed_at=utc_now(),
                    transcript_path=str(transcript_path), transcript_sha256=digest)
    write_json(metadata_path, metadata)
    result = {"validated": True, "outcome": "succeeded", "purpose": REFERENCE_TEXT,
              "project_id": worker.request["project_id"], "speaker_id": worker.request["speaker_id"],
              "task_id": worker.task_id, "stats": metadata["stats"],
              "outputs": [str(transcript_path), str(metadata_path)], "metadata_path": str(metadata_path),
              "manifest_path": str(metadata_path), "transcript_path": str(transcript_path),
              "transcript_sha256": digest, "text": transcript["text"], "language": transcript["language"],
              "human_reviewed": False, "source_audio_path": transcript["source_audio_path"],
              "source_audio_sha256": transcript["source_audio_sha256"],
              "engine": resolved["engine"], "device": resolved["actual_device"],
              "compute_type": resolved["compute_type"],
              "actual_compute_type": resolved.get("actual_compute_type", resolved["compute_type"])}
    validate_reference_asr_result(worker.request, result)
    return result


def execute_asr(worker, resolved, env):
    """Write truthful successes/failures after each file; never fake full success."""
    if worker.request.get("preview"):
        raise ValueError("预览请求不能执行ASR")
    purpose = asr_purpose(worker.request)
    directory = contained_path(worker.request["project_path"], resolved["annotation_dir"])
    if purpose == REFERENCE_TEXT and directory != reference_asr_dir(worker.request):
        raise ValueError("参考文本ASR产物目录不属于本任务。")
    if directory.exists():
        raise ValueError("本任务标注目录已存在，拒绝覆盖：%s" % directory)
    directory.mkdir(parents=True, exist_ok=False)
    items = resolved["frozen_items"] if "frozen_items" in resolved else read_frozen_items(
        resolved["items_path"], worker.request["inputs"]["items_sha256"], verify_hash=False)
    records = [dict(item, status="skipped" if item.get("skip_reason") else "pending",
                    text="", language="", error="") for item in items]
    metadata_path, list_path = directory / "metadata.json", directory / "annotations.list"
    metadata = {"schema_version": 1, "revision": worker.task_id, "annotation_revision": worker.task_id,
                "task_id": worker.task_id, "project_id": worker.request["project_id"],
                "speaker_id": worker.request["speaker_id"], "created_at": utc_now(),
                "engine": resolved["engine"], "device": resolved["device"],
                "compute_type": resolved["compute_type"], "language": resolved["language"],
                "parent_revision": worker.request["parameters"].get("parent_revision"),
                "retry_source_manifest": worker.request["parameters"].get("retry_source_manifest"),
                # Keep the source directory bound to this immutable task, not
                # to the user's possibly edited current workspace input.
                "audio_dir": str(Path(worker.request["inputs"]["audio_dir"]).resolve()),
                "items_path": resolved["items_path"], "items_sha256": worker.request["inputs"]["items_sha256"],
                "model_path": resolved["model_path"], "list_path": str(list_path),
                "items": records, "stats": stats_for(records), "validated": False, "outcome": "running"}
    if resolved.get("runtime_profile"):
        metadata["runtime_profile"] = dict(resolved["runtime_profile"])
    runtime_origin = resolved.get("runtime_origin", "managed")
    metadata["runtime_origin"] = runtime_origin
    if worker.request["parameters"].get("model_id"):
        metadata["model_id"] = worker.request["parameters"]["model_id"]
    if purpose == REFERENCE_TEXT:
        for key in ("revision", "annotation_revision", "parent_revision", "retry_source_manifest", "list_path"):
            metadata.pop(key, None)
        metadata.update(purpose=purpose, source_audio_path=resolved["source_audio_path"],
                        source_audio_sha256=resolved["source_audio_sha256"], human_reviewed=False)
    write_json(metadata_path, metadata)
    journal = directory / "journal.jsonl"
    model = None
    streams = [_LogStream(worker, "stdout"), _LogStream(worker, "stderr")]
    try:
        worker.stage = "asr_model_load"
        runtime_label = {"local_gsv": "本地 GPT-SoVITS", "standalone": "Vocalis 独立组件",
                         "managed": "旧版托管环境"}[runtime_origin]
        device = resolved["device"]
        if device == "cuda":
            device = f"cuda:{resolved['gpu_index']}"
        worker.log(f"ASR 运行环境：{runtime_label} | Python {sys.executable} | "
                   f"{resolved['engine']} {device}/{resolved['compute_type']}")
        model_keys = ("model_path", "vad_path", "punc_path") if resolved["engine"] == "funasr" else ("model_path",)
        worker.log("ASR 模型路径：" + " | ".join(resolved[key] for key in model_keys))
        acquire = getattr(worker, "acquire_asr", None)
        worker.emit("progress", "准备本地 ASR 会话" if acquire else "加载已确认的本地ASR模型，不下载或回退引擎",
                    data={"stats": metadata["stats"], "metadata_path": str(metadata_path)})
        # A real stack after a stalled import/load provides actionable evidence;
        # it neither fabricates progress nor treats a slow load as success.
        faulthandler.dump_traceback_later(30, repeat=True, file=sys.__stderr__)
        with offline_guard(), contextlib.redirect_stdout(streams[0]), contextlib.redirect_stderr(streams[1]):
            identity = {}
            standalone = resolved.get("standalone_asr", False)
            registered = resolved.get("registered_models", standalone)
            worker.log("ASR：记录本地模型文件身份")
            for key in model_keys:
                identity[key] = []
                paths = (resolved["model_assets"][key] if registered else
                         [path for path in sorted(Path(resolved[key]).iterdir())
                          if path.is_file() and path.name not in ("README.md", ".mdl", ".mv")])
                for path in paths:
                    worker.check_cancel()
                    digest = {} if registered else {"sha256": _checked_hash(worker, path)}
                    stat = path.stat()
                    identity[key].append({"path": str(path), **digest, "size": stat.st_size,
                                          "mtime_ns": stat.st_mtime_ns, "ino": stat.st_ino,
                                          "ctime_ns": stat.st_ctime_ns})
            resolved["_log"] = worker.log
            if acquire:
                model = acquire(resolved)
            else:
                model = load_engine(resolved)
                worker.log("ASR：模型加载完成，复核载入期间文件未改变")
            _verify_model_assets(worker, identity)
            locations = runtime_locations(resolved["gsv_root"], local_source=resolved.get("local_gsv_source"),
                                          standalone=standalone)
            resolved["capabilities"]["runtime_locations"] = locations
            metadata.update(device=resolved["actual_device"], actual_compute_type=resolved.get("actual_compute_type", resolved["compute_type"]),
                            capabilities=resolved["capabilities"], model_identity=identity,
                            relocation=worker.request.get("relocation", {}), runtime_locations=locations)
            faulthandler.cancel_dump_traceback_later()
            write_json(metadata_path, metadata)
            worker.emit("log", "ASR运行环境与已载入SDK/DLL来源已核对", data={"runtime_locations": locations})
            worker.stage = "asr_transcribe"
            with journal.open("a", encoding="utf-8") as handle:
                for index, record in enumerate(records):
                    worker.check_cancel()
                    worker.emit("progress", "处理文件：%s" % record["path"],
                                metadata["stats"]["processed"]/len(records),
                                {"stats": metadata["stats"], "item_id": record["item_id"],
                                 "current_file": record["path"], "metadata_path": str(metadata_path)})
                    if record["status"] != "skipped":
                        audio = None
                        try:
                            audio = decode_audio(worker, record, resolved, env)
                            if purpose == REFERENCE_TEXT:
                                from .reference_audio import MIN_REFERENCE_FRAMES, MAX_REFERENCE_FRAMES
                                if not MIN_REFERENCE_FRAMES <= len(audio) <= MAX_REFERENCE_FRAMES:
                                    raise ValueError("参考音频须满足当前GSV的3～10秒要求；未自动裁剪。")
                            text, language = recognize(model, audio, record, resolved, worker)
                            language = LANGUAGES.get(language, language)
                            record.update(text=" ".join(text.split()), language=language,
                                          recognized_text=text, duration_seconds=len(audio) / 16000.)
                            expected_language = resolved.get("expected_language", resolved["project_language"])
                            if purpose == REFERENCE_TEXT:
                                if not record["text"] or "\x00" in record["text"] or language not in LANGUAGE_CODES - {"auto"}:
                                    raise ValueError("参考识别文本为空或检测语种不受支持。")
                                if expected_language != "auto" and language != expected_language:
                                    raise ValueError("识别语种%s与请求参考语种%s不一致" % (language, expected_language))
                            else:
                                if expected_language != "auto" and language != expected_language:
                                    raise ValueError("识别语种%s与请求打标语种%s不一致" % (language, expected_language))
                                annotation_line(record, worker.request["speaker_id"])
                            record.update(status="succeeded", completed_at=utc_now())
                        except Exception as exc:
                            worker.check_cancel()  # cancellation never becomes a per-file failure
                            if purpose == DATASET_ANNOTATION and "|" in record["text"]:
                                # Keep the literal recognition in diagnostics;
                                # an invalid GSV delimiter cannot become a row.
                                record["text"] = ""
                            record.update(status="failed", error=str(exc), completed_at=utc_now())
                            worker.log("音频条目 %s 失败：%s" % (record["path"], exc), "stderr")
                        finally:
                            del audio
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                    metadata["stats"] = stats_for(records)
                    write_json(metadata_path, metadata)
                    worker.emit("progress", "已处理 %s/%s：成功%s，失败%s" % (
                        metadata["stats"]["processed"], len(records), metadata["stats"]["succeeded"], metadata["stats"]["failed"]),
                        metadata["stats"]["processed"]/len(records), {"stats": metadata["stats"], "item_id": record["item_id"],
                        "item_status": record["status"], "current_file": record["path"], "error": record["error"], "metadata_path": str(metadata_path)})
        worker.check_cancel()
        if not metadata["stats"]["succeeded"]:
            message = "参考音频识别失败，没有可用文本" if purpose == REFERENCE_TEXT else "全部音频识别失败，没有可用标注"
            raise ValueError("%s；失败记录已保存：%s" % (message, metadata_path))
        if purpose == REFERENCE_TEXT:
            return _publish_reference_transcript(worker, resolved, metadata, metadata_path)
        # Only validated successes are ever emitted as .list. The copy belongs
        # to this project/speaker and does not overwrite a user-owned .list.
        # 原实现手写 newline="\n" 的临时文件 + fsync；门面保持同一换行语义（.list 是
        # 交给外部 GSV 的契约文本，不能跟随 Windows 默认 CRLF），并接瞬时句柄重试。
        write_text_atomic(list_path,
                          "\n".join(annotation_line(record, worker.request["speaker_id"])
                                    for record in records if record["status"] == "succeeded") + "\n",
                          encoding="utf-8", newline="\n")
        outcome = "partial" if metadata["stats"]["failed"] else "succeeded"
        metadata.update(validated=True, outcome=outcome, completed_at=utc_now(), list_sha256=file_hash(list_path))
        write_json(metadata_path, metadata)
        return {"validated": True, "outcome": outcome, "stats": metadata["stats"],
                "outputs": [str(list_path), str(metadata_path)], "manifest_path": str(metadata_path),
                "metadata_path": str(metadata_path), "list_path": str(list_path),
                "annotation_revision": worker.task_id, "items_path": resolved["items_path"],
                "engine": resolved["engine"], "device": resolved["actual_device"],
                "compute_type": resolved["compute_type"],
                "actual_compute_type": resolved.get("actual_compute_type", resolved["compute_type"])}
    except BaseException as exc:
        metadata.update(validated=False, outcome="cancelled" if worker.cancelled.is_set() else "failed",
                        error=str(exc), ended_at=utc_now(), stats=stats_for(records))
        write_json(metadata_path, metadata)
        raise
    finally:
        faulthandler.cancel_dump_traceback_later()
        for stream in streams:
            stream.flush()
            stream.worker = None
        del model
        gc.collect()
