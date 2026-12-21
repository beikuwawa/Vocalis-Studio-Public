"""Read local GSV declarations as data; no GSV module is imported."""
import ast
import os
from pathlib import Path

from .configuration import config_template, training_entry
from .version_policy import KNOWN_VERSIONS


def _declarations(path, names, issues, class_name=None):
    if not path.is_file():
        return {}
    try:
        body = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path)).body
    except (OSError, SyntaxError, UnicodeError) as exc:
        issues.append(f"无法读取模型声明 {path}：{exc}")
        return {}
    if class_name:
        body = next((n.body for n in body if isinstance(n, ast.ClassDef) and n.name == class_name), ())
    result = {}
    for node in body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
            continue
        key = node.targets[0].id
        if key in names:
            try:
                result[key] = ast.literal_eval(node.value)
            except (ValueError, TypeError):
                pass
    return result


def _inside(root, value):
    if not isinstance(value, str) or not value.strip():
        return ""
    location = (root / value).resolve()
    return str(location) if location.is_relative_to(root) and location != root else ""


def model_declarations(profile):
    root, shared = Path(profile["root"]), Path(profile["shared"])
    issues = []
    entries = _declarations(root / "config.py", ("pretrained_sovits_name", "pretrained_gpt_name",
                            "SoVITS_weight_version2root", "GPT_weight_version2root", "bert_path", "cnhubert_path"), issues)
    defaults = _declarations(root / "GPT_SoVITS/TTS_infer_pack/TTS.py", {"default_configs"}, issues,
                             "TTS_Config").get("default_configs", {})
    if not isinstance(defaults, dict):
        defaults = {}
    sovits = entries.get("pretrained_sovits_name", {})
    gpt = entries.get("pretrained_gpt_name", {})
    sovits = sovits if isinstance(sovits, dict) else {}
    gpt = gpt if isinstance(gpt, dict) else {}
    directories = {role: entries.get(field, {}) for role, field in (
        ("gpt", "GPT_weight_version2root"), ("sovits", "SoVITS_weight_version2root"))}
    versions = list(dict.fromkeys(key for mapping in (defaults, sovits, gpt, *directories.values())
                                  if isinstance(mapping, dict) for key in mapping if isinstance(key, str)))
    models, weight_dirs = {}, {}
    for version in versions:
        row = defaults.get(version, {})
        row = row if isinstance(row, dict) else {}
        weight_dirs[version] = {role: _inside(root, mapping.get(version)) for role, mapping in directories.items()
                                if isinstance(mapping, dict)}
        paths = {
            "pretrained_g": _inside(shared, sovits.get(version) or row.get("vits_weights_path")),
            "pretrained_gpt": _inside(shared, gpt.get(version) or row.get("t2s_weights_path")),
            "ssl_path": _inside(shared, row.get("cnhuhbert_base_path") or entries.get("cnhubert_path")),
            "bert_path": _inside(shared, row.get("bert_base_path") or entries.get("bert_path")),
        }
        if version in ("v1", "v2", "v2Pro", "v2ProPlus"):
            g = Path(paths["pretrained_g"])
            paths["pretrained_d"] = str(g.with_name(g.name.replace("s2G", "s2D", 1))) if "s2G" in g.name else ""
            if version in ("v2Pro", "v2ProPlus"):
                paths["sv_path"] = str(shared / "GPT_SoVITS/pretrained_models/sv/pretrained_eres2netv2w24s4ep4.ckpt")
        elif version == "v3":
            paths["bigvgan"] = str(shared / "GPT_SoVITS/pretrained_models/models--nvidia--bigvgan_v2_24khz_100band_256x")
        elif version in ("v4", "v5dev", "v5turbo") and paths["pretrained_g"]:
            paths["vocoder_path"] = str(Path(paths["pretrained_g"]).with_name("vocoder.pth"))
        models[version] = paths
    return versions, models, weight_dirs, issues


def _file(value):
    return bool(value) and Path(value).is_file() and Path(value).stat().st_size > 0


def _missing(value, field):
    return [] if _file(value) else [f"缺少 {field}：{value or '本地安装未声明路径'}"]


def _feature(value, field, tokenizer=False):
    if not value:
        return [f"本地安装未声明 {field} 模型路径"]
    root = Path(value)
    missing = _missing(root / "config.json", field)
    if not any(_file(root / name) for name in ("pytorch_model.bin", "model.safetensors")):
        missing.append(f"缺少 {field} 权重：{root}")
    if tokenizer and not any(_file(root / name) for name in ("tokenizer.json", "vocab.txt")):
        missing.append(f"缺少 BERT 词表：{root}")
    return missing


def _check(issues):
    return {"available": not issues, "state": "missing" if issues else "detected",
            "detail": "；".join(dict.fromkeys(issues))}


def catalog(profile):
    root = Path(profile["root"])
    versions, models, directories, issues = model_declarations(profile)
    checks = {}
    for version in versions:
        if version not in KNOWN_VERSIONS:
            checks[version] = {key: {"available": False, "state": "unsupported",
                                     "detail": f"本地配置声明了 {version}，Vocalis 尚无该架构的{label}参数与结果校验。"}
                               for key, label in (("inference", "推理"), ("dataset_1a", "文本特征"),
                                                  ("dataset_1b", "音频特征"), ("dataset_1c", "语义 Token"),
                                                  ("gpt_train", "GPT 训练"), ("sovits_train", "SoVITS 训练"))}
            continue
        p = models[version]
        preparation = root / "GPT_SoVITS/prepare_datasets"
        bert = _feature(p["bert_path"], "BERT", tokenizer=True)
        ssl = _feature(p["ssl_path"], "HuBERT")
        sv = _missing(p["sv_path"], "说话人特征模型") if "sv_path" in p else []
        base = _missing(p["pretrained_g"], "SoVITS 底模")
        stages = {
            "inference": _missing(root / "api_v2.py", "API v2") + _missing(root / "GPT_SoVITS/TTS_infer_pack/TTS.py", "TTS")
                         + bert + ssl + sv,
            "dataset_1a": _missing(preparation / "1-get-text.py", "1A") + bert,
            "dataset_1b": _missing(preparation / "2-get-hubert-wav32k.py", "1B") + ssl + sv,
            "dataset_1c": _missing(preparation / "3-get-semantic.py", "1C") + base,
            "gpt_train": _missing(root / training_entry(version, "gpt_train"), "GPT 训练入口")
                         + _missing(p["pretrained_gpt"], "GPT 底模"),
            "sovits_train": _missing(root / training_entry(version, "sovits_train"), "SoVITS 训练入口") + base,
        }
        for kind in ("dataset_1a", "dataset_1b", "dataset_1c", "gpt_train", "sovits_train"):
            stages[kind] += _missing(root / config_template(version, kind), "任务配置模板")
        if "sv_path" in p:
            stages["dataset_1b"] += _missing(preparation / "2-get-sv.py", "1B 说话人特征入口")
        if "pretrained_d" in p:
            stages["sovits_train"] += _missing(p["pretrained_d"], "SoVITS D 底模")
        if "vocoder_path" in p:
            stages["inference"] += _missing(p["vocoder_path"], "声码器")
        if "bigvgan" in p:
            for name in ("config.json", "bigvgan_generator.pt"):
                stages["inference"] += _missing(Path(p["bigvgan"]) / name, "v3 BigVGAN")
        stages["dataset"] = [error for stage in ("dataset_1a", "dataset_1b", "dataset_1c") for error in stages[stage]]
        checks[version] = {key: _check(issues) for key, issues in stages.items()}
        if checks[version]["inference"]["available"]:
            if version == "v3":
                checks[version]["inference"]["detail"] = "完整权重与项目内训练产物可配置；外部 v3 LoRA 的训练底模尚无法核对。"
            missing = base + _missing(p["pretrained_gpt"], "GPT 默认权重")
            if missing:
                checks[version]["inference"]["detail"] = "；".join(missing) + "。推理需先配置可用的模型对。"
    return {"entry_versions": versions, "native_models": models, "weight_directories": directories,
            "capabilities": checks, "declaration_issues": issues}


def weight_candidates(profile, version):
    """Unpaired exports; a directory is provenance, never proof of architecture."""
    result = {"sovits": [], "gpt": []}
    if not profile:
        return result
    from .external_weights import inspect_external_sovits
    for role, directory in profile.get("weight_directories", {}).get(version, {}).items():
        if not directory or not Path(directory).is_dir():
            continue
        with os.scandir(directory) as entries:
            paths = sorted((Path(e.path) for e in entries if e.is_file(follow_symlinks=False)
                            and e.name.lower().endswith(".pth" if role == "sovits" else ".ckpt")),
                           key=lambda path: path.name.casefold())
        for path in paths:
            detail = "本地 GSV · 待确认配对"
            if role == "sovits":
                try:
                    found = inspect_external_sovits(path, profile=profile)
                except (OSError, ValueError, SyntaxError):
                    found = {}
                if found.get("detected_version") and found["detected_version"] != version:
                    continue
                if found.get("detected_version"):
                    detail = f"本地 GSV · {version} · {found['weight_type']}"
            result[role].append({"path": str(path), "origin": "local_gsv", "detail": detail})
    return result
