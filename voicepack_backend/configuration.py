"""The bundle's WebUI overrides expressed as pure configuration builders."""

import copy
import math
from pathlib import Path

from .version_policy import KNOWN_VERSIONS, SUPPORTED_VERSIONS, require_supported_version

VERSIONS = SUPPORTED_VERSIONS
KINDS = ("dataset_1a", "dataset_1b", "dataset_1c", "dataset_all", "sovits_train", "gpt_train")
LANGUAGES = {"ZH": "zh", "zh": "zh", "JP": "ja", "jp": "ja", "JA": "ja", "ja": "ja",
             "EN": "en", "en": "en", "En": "en", "KO": "ko", "Ko": "ko", "ko": "ko",
             "YUE": "yue", "Yue": "yue", "yue": "yue"}


def is_lora_version(version):
    return version in ("v3", "v4", "v5dev", "v5turbo")


def normalize_project_language(value):
    # Match ProjectStore's legacy display aliases without rewriting its JSON.
    aliases = {"简体中文": "zh", "繁體中文": "zh", "中文": "zh", "zh": "zh",
               "English": "en", "英语": "en", "en": "en",
               "日本語": "ja", "日语": "ja", "jp": "ja"}
    return aliases.get(value, LANGUAGES.get(value, value))


def validate_device_request(request):
    """Pure validation; physical availability is checked by a fresh runtime probe."""
    from .devices import selection_from_request
    selection = selection_from_request(request)
    if selection.get("mode", "auto") not in ("auto", "cuda", "cpu"):
        raise ValueError("无效计算设备选择")
    if selection.get("mode") == "cuda" and not selection.get("device_id"):
        index = selection.get("cuda_index")
        if type(index) is not int or index < 0:
            raise ValueError("CUDA设备必须明确选择真实设备ID或非负CUDA序号")
    return selection


def training_entry(version, kind):
    if version not in KNOWN_VERSIONS:
        raise ValueError(f"未适配 {version} 训练入口。")
    if kind == "sovits_train":
        return "GPT_SoVITS/s2_train_v3_lora.py" if is_lora_version(version) else "GPT_SoVITS/s2_train.py"
    if kind == "gpt_train":
        return "GPT_SoVITS/s1_train.py"
    raise ValueError("不是训练任务：%s" % kind)


def config_template(version, kind):
    if version not in KNOWN_VERSIONS:
        raise ValueError(f"未适配 {version} 训练配置。")
    if kind == "gpt_train":
        return "GPT_SoVITS/configs/s1longer.yaml" if version == "v1" else "GPT_SoVITS/configs/s1longer-v2.yaml"
    return f"GPT_SoVITS/configs/s2{version}.json" if version in ("v2Pro", "v2ProPlus") else "GPT_SoVITS/configs/s2.json"


BATCH_CAPACITY_TOLERANCE_BYTES = 256 * 1024 ** 2


def training_capacity_bytes(total_bytes):
    """Batch preset capacity only; never replace the measured device total.

    Drivers may reserve a small part of nominal VRAM. Only a deficit of at
    most 256 MiB to the next 8 GiB tier qualifies; 12 GiB stays 12 GiB.
    """
    if type(total_bytes) not in (int, float) or not math.isfinite(total_bytes) or total_bytes <= 0:
        return 0
    total = int(total_bytes)
    step = 8 * 1024 ** 3
    tier = ((total + step - 1) // step) * step
    return tier if tier - total <= BATCH_CAPACITY_TOLERANCE_BYTES else total


def effective_batch(parameters, key, runtime, version):
    """Use a manual batch unchanged, or floor the selected card's total VRAM.

    The policy is shared across versions and training precisions. The legacy
    list contains only CUDA-visible cards; it is a fallback for older callers.
    """
    value = parameters.get(key)
    if value is not None:
        return max(1, int(value))
    device = runtime.get("resolved_device") or {}
    if device.get("mode") == "cpu":
        return 1
    gib_per_item = 8 if key == "batch_sovits" else 4
    total = device.get("total_bytes")
    if type(total) in (int, float) and total > 0:
        return max(1, training_capacity_bytes(total) // (gib_per_item * 1024 ** 3))
    memories = runtime.get("gpu_memory_gib", [])
    return max(1, training_capacity_bytes(min(memories) * 1024 ** 3) //
               (gib_per_item * 1024 ** 3)) if memories else 1


def task_precision(request, device, template=None):
    """Describe the actual script configuration, separate from model dtype."""
    params, kind = request.get("parameters", {}), request.get("kind")
    train = (template or {}).get("train", {})
    half = device["mode"] == "cuda" and bool(params.get("is_half", True))
    result = {"preprocessing_precision": "float16" if half else "float32",
              "effective_precision": "float16" if half else "float32",
              "precision_scope": "inference_models" if kind == "inference" else "preprocessing_models"}
    if kind == "gpt_train":
        original = str(params.get("gpt_precision") if params.get("gpt_precision") is not None
                       else train.get("precision", "16-mixed"))
        if original not in ("32", "32-true", "16-mixed", "bf16-mixed"):
            raise ValueError("GPT精度不支持：%s" % original)
        effective = original if device["mode"] == "cuda" and (half or params.get("gpt_precision") is not None) else "32"
        result.update(training_precision=original, effective_training_precision=effective,
                      effective_precision={"32": "float32", "32-true": "float32", "16-mixed": "float16",
                                           "bf16-mixed": "bfloat16"}[effective],
                      amp_enabled=effective in ("16-mixed", "bf16-mixed"), precision_scope="training_compute")
    elif kind == "sovits_train":
        original_amp = bool(train.get("fp16_run", True))
        enabled = original_amp and half
        result.update(training_precision={"fp16_run": original_amp},
                      effective_training_precision={"fp16_run": enabled},
                      effective_precision="float16" if enabled else "float32",
                      amp_enabled=enabled, precision_scope="training_compute")
    return result


def build_training_config(request, resolved, runtime_info, template):
    """Return a private config; never changes the supplied template or paths."""
    version, kind, params = request["gsv_version"], request["kind"], request["parameters"]
    require_supported_version(version, local_source=resolved.get("local_gsv_source"))
    config = copy.deepcopy(template)
    data_dir, output = Path(resolved["dataset_dir"]), Path(resolved["model_dir"])
    from .project_paths import trained_export_directory, project_layout
    export_dir = (trained_export_directory(request) if request.get("project_path") and
                  project_layout(request["project_path"]) == 2 else output / "exports")
    name = params.get("experiment_name") or "speaker_" + request["speaker_id"][:12]
    if kind == "sovits_train":
        train = config["train"]
        train.update(batch_size=effective_batch(params, "batch_sovits", runtime_info, version),
                     epochs=int(params["sovits_epochs"]), text_low_lr_rate=float(params.get("text_low_lr_rate", .4)),
                     pretrained_s2G=resolved["pretrained_g"], pretrained_s2D=resolved.get("pretrained_d", ""),
                     if_save_latest=bool(params.get("sovits_save_latest", True)),
                     if_save_every_weights=bool(params.get("sovits_save_weights", True)),
                     save_every_epoch=int(params["sovits_save_every"]),
                     gpu_numbers=resolved["gpu_sovits"])
        if is_lora_version(version):
            train.update(grad_ckpt=bool(params.get("grad_ckpt", False)), lora_rank=int(params.get("lora_rank", 32)))
        if not runtime_info.get("is_half", True):
            train["fp16_run"] = False
        effective = resolved.get("resolved_device", {}).get("effective_training_precision")
        if isinstance(effective, dict):
            train["fp16_run"] = bool(effective["fp16_run"])
        config["model"]["version"] = version
        config["data"]["exp_dir"] = str(data_dir)
        config["s2_ckpt_dir"] = str(output / "checkpoints")
        config["save_weight_dir"] = str(export_dir)
        config["name"], config["version"] = name, version
    elif kind == "gpt_train":
        train = config["train"]
        train.update(batch_size=effective_batch(params, "batch_gpt", runtime_info, version),
                     epochs=int(params["gpt_epochs"]), save_every_n_epoch=int(params["gpt_save_every"]),
                     if_save_latest=bool(params.get("gpt_save_latest", True)),
                     if_save_every_weights=bool(params.get("gpt_save_weights", True)),
                     if_dpo=bool(params.get("gpt_dpo", False)),
                     half_weights_save_dir=str(export_dir), exp_name=name)
        if not runtime_info.get("is_half", True):
            train["precision"] = "32"
        # An explicit precision belongs to the immutable request. It does not
        # change the GPU/VRAM-based batch size or preprocessing precision.
        if params.get("gpt_precision") is not None:
            precision = str(params["gpt_precision"])
            if precision not in ("32", "32-true", "16-mixed", "bf16-mixed"):
                raise ValueError("GPT精度不支持：%s" % precision)
            train["precision"] = precision
        if resolved.get("resolved_device", {}).get("mode") == "cpu":
            train["precision"] = "32"
        effective = resolved.get("resolved_device", {}).get("effective_training_precision")
        if isinstance(effective, str):
            train["precision"] = effective
        config.update(pretrained_s1=resolved["pretrained_gpt"],
                      train_semantic_path=str(data_dir / "6-name2semantic.tsv"),
                      train_phoneme_path=str(data_dir / "2-name2text.txt"),
                      output_dir=str(output / "checkpoints"))
    else:
        raise ValueError("不是训练任务")
    return config
