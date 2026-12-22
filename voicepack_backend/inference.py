"""Private, offline GSV inference and persistent verified model combinations.

The UI can import the validation helpers without importing torch, numpy or GSV.
Only ``execute_inference`` (inside the bundled runtime) imports those modules.
"""

import argparse
import copy
import hashlib
import io
import json
import math
import os
import sys
import wave
import struct
import time
from pathlib import Path
from functools import lru_cache

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "voicepack_backend"

from voicepack_backend.project_paths import speaker_path, generated_root, project_record, read_project_descriptor

from .configuration import VERSIONS, normalize_project_language, validate_device_request
from .external_weights import external_v4_base, file_identity, inspect_external_sovits
from .bundles import CPUFAST_BUNDLE, V5_VERSIONS, V5_MODEL_REVISION, request_bundle, request_runtime_identity
from .preflight import resolve_model
from .storage import (MANIFEST_JSON_BYTES, contained_path, file_hash, object_hash, training_directory,
                      read_json, safe_id, utc_now, write_json, retry_on_transient_handle)
from .reference_audio import validate_reference_audio
from .project_relocation import resolve_project_path
from .runtime_diagnostics import timed, span, count
from .version_policy import KNOWN_VERSIONS, require_supported_version
from . import compact_audio_storage as compact_audio


# Publication evidence is pinned independently of the locally editable manifest.
V5_PUBLICATION = {
    "s2Gv5turbo.pth": (766406144, "287b32a06b7d486f5303ec520468b0728fb01aac8b0f5d86fd5455c9a1d3e022"),
    "s2Gv5dev.pth": (766385517, "16c11fc588a9229a479316a11fc0f518087e79773f5271666a90b39d50460407"),
    "vocoder.pth": (57761163, "b7543c83222aa2105bb4efb56845086bc5f2eeba61243d723ffa062052b3221f"),
}


class InferenceInputError(ValueError):
    """A frozen request needs correction; restarting the model cannot fix it."""


def inference_input_failure(request, result, reason):
    """Fail unprocessed input rows while retaining verified completed audio."""
    checked = validate_inference_items(request, result)
    for row in checked["items"]:
        if row.get("status") == "pending":
            row.update(status="failed", error=str(reason))
    checked.pop("pause_reason", None)
    checked.pop("fatal_error_type", None)
    checked.update(error_category="input", error=str(reason))
    return inference_checkpoint(request, checked["items"], outcome="failed", metadata=checked)


def model_records(project_path, speaker_id, *, include_missing=False):
    """Return actual load-verified exports, never checkpoints or demo records."""
    path = speaker_path(project_path, speaker_id, "models") / "index.json"
    index = read_json(path) if path.is_file() else {"records": []}
    records = []
    for original in index.get("records", []):
        if not original.get("verified_loadable") or not original.get("path"):
            continue
        record = copy.deepcopy(original)
        record["path"] = str(resolve_project_path(project_path, record["path"]))
        if include_missing or Path(record["path"]).is_file():
            records.append(record)
    return records


def list_pairs(project_path, speaker_id):
    path = speaker_path(project_path, speaker_id, "models") / "pairs.json"
    records = read_json(path).get("records", []) if path.is_file() else []
    result = copy.deepcopy(records)
    for row in result:
        for field in ("gpt_export", "sovits_export", "gpt_run", "sovits_run",
                "evidence_path", "verification_path", "inference_result_path"):
            if row.get(field):
                row[field] = str(resolve_project_path(project_path, row[field]))
    return result


@timed("inference.models.project_export")
def _export(request, role, verify_hashes, *, indexed_paths=None):
    inputs, version = request["inputs"], request["gsv_version"]
    kind = "sovits_train" if role == "sovits" else "gpt_train"
    project = request["project_path"]
    path = contained_path(speaker_path(project, request["speaker_id"], "models"), resolve_project_path(project, inputs[role + "_export"]))
    if not path.is_file() or not path.stat().st_size:
        raise ValueError("%s导出不存在或为空：%s" % (role, path))
    if indexed_paths is None:
        records = model_records(request["project_path"], request["speaker_id"])
        matches = [record for record in records if Path(record["path"]).resolve() == path]
    else:
        matches = indexed_paths.get(path, ())
    if len(matches) != 1:
        raise ValueError("%s权重未登记为真实加载验证通过的本项目导出：%s" % (role, path))
    record = matches[0]
    if (record.get("kind") != kind or record.get("gsv_version") != version
            or record.get("project_id") != request["project_id"]
            or record.get("speaker_id") != request["speaker_id"]):
        raise ValueError("%s权重版本或项目／说话人归属不匹配" % role)
    expected = record.get("sha256")
    if not expected or (verify_hashes and file_hash(path) != expected):
        raise ValueError("%s导出SHA-256与训练登记不一致" % role)
    run_root = speaker_path(request["project_path"], request["speaker_id"], "training")
    selected_run = inputs.get(role + "_run")
    run_dir = contained_path(run_root, resolve_project_path(project, selected_run) if selected_run
                             else training_directory(run_root / safe_id(version), safe_id(record["task_id"])))
    run = read_json(run_dir / "run.json")
    if (run.get("state") != "succeeded" or not run.get("validated")
            or run.get("task_id") != record.get("task_id") or run.get("kind") != kind
            or path not in [resolve_project_path(project, name) for name in run.get("exports", [])]):
        raise ValueError("%s权重缺少对应成功训练运行记录" % role)
    frozen = run.get("request", {})
    if (frozen.get("project_id") != request["project_id"] or frozen.get("speaker_id") != request["speaker_id"]
            or frozen.get("gsv_version") != version
            or resolve_project_path(project, frozen.get("project_path", "")) != Path(project).resolve()):
        raise ValueError("%s运行快照归属不一致" % role)
    state_path = speaker_path(request["project_path"], request["speaker_id"], "tasks") / record["task_id"] / "state.json"
    if state_path.is_file():
        state = read_json(state_path)
        task_owner = state.get("request", {})
        if (state.get("status") != "succeeded" or state.get("task_id") != record["task_id"]
                or task_owner.get("project_id") != request["project_id"]
                or task_owner.get("speaker_id") != request["speaker_id"]
                or task_owner.get("gsv_version") != version or task_owner.get("kind") != kind):
            raise ValueError("%s训练任务未真实成功或归属不一致" % role)
    else:
        # Migrated histories may predate state.json. Accept only when the run
        # record itself proves success and every export it lists exists; a
        # deleted state record must not turn an unfinished run into a pass.
        exports = run.get("exports")
        if not isinstance(exports, list) or not exports:
            raise ValueError("%s训练任务状态记录缺失，且运行记录没有导出清单" % role)
        missing = []
        for name in exports:
            try:
                candidate = contained_path(request["project_path"],
                                           resolve_project_path(request["project_path"], name))
                if not candidate.is_file() or not candidate.stat().st_size:
                    missing.append(str(name))
            except (OSError, ValueError, TypeError):
                missing.append(str(name))
        if missing:
            raise ValueError("%s训练任务状态记录缺失，且运行记录列出的导出不完整：%s"
                             % (role, "、".join(missing)))
    return {"path": str(path), "sha256": expected, "run_dir": str(run_dir), "run": run, "record": record}


def has_trained_pair(project, project_id, speaker_id, version):
    """Check published training evidence without opening weights or requiring an audition."""
    if version not in KNOWN_VERSIONS:
        return False
    records = model_records(project, speaker_id, include_missing=True)
    try:
        final = _latest_trained_pair(project, project_id, speaker_id, version, records)
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        return False
    if final:
        return True
    # A legacy registry has no final flag. Preserve its metadata-only
    # navigation check; synthesis still requires an auditioned legacy pair.
    indexed_paths = {}
    for row in records:
        indexed_paths.setdefault(Path(row["path"]).resolve(), []).append(row)
    roles = {"gpt_train": "gpt", "sovits_train": "sovits"}
    revisions = {"gpt": set(), "sovits": set()}
    for path, matches in indexed_paths.items():
        row = matches[0]
        role = roles.get(row.get("kind"))
        if (not role or len(matches) != 1 or row.get("project_id") != project_id
                or row.get("speaker_id") != speaker_id or row.get("gsv_version") != version):
            continue
        request = {"project_path": project, "project_id": project_id, "speaker_id": speaker_id,
                   "gsv_version": version, "inputs": {role + "_export": str(path)}}
        try:
            export = _export(request, role, False, indexed_paths=indexed_paths)
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            continue
        dataset = export["run"].get("dataset_id")
        if isinstance(dataset, str) and dataset and row.get("dataset_id", dataset) == dataset:
            revision = (dataset, export["run"].get("source_fingerprint"))
            revisions[role].add(revision)
            if revision in revisions["sovits" if role == "gpt" else "gpt"]:
                return True
    return False


def latest_trained_pair(project, project_id, speaker_id, version):
    """Resolve final training exports for a first audition without registering synthesis."""
    if version not in KNOWN_VERSIONS:
        return None
    return _latest_trained_pair(project, project_id, speaker_id, version,
                                model_records(project, speaker_id, include_missing=True))


def trained_model_inventory(project, project_id, speaker_id, version):
    """Read inference exports through the existing training evidence checks."""
    records = model_records(project, speaker_id)
    indexed = {}
    for row in records:
        indexed.setdefault(Path(row["path"]).resolve(), []).append(row)
    result = {"gpt": [], "sovits": []}
    roles = {"gpt_train": "gpt", "sovits_train": "sovits"}
    for row in records:
        role = roles.get(row.get("kind"))
        if (not role or row.get("project_id") != project_id or row.get("speaker_id") != speaker_id
                or row.get("gsv_version") != version):
            continue
        request = {"project_path": project, "project_id": project_id, "speaker_id": speaker_id,
                   "gsv_version": version, "inputs": {role + "_export": row["path"]}}
        try:
            export = _export(request, role, False, indexed_paths=indexed)
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            continue
        relative = Path(export["path"]).relative_to(Path(project).resolve()).as_posix()
        result[role].append({
            "id": str(row["task_id"]) + ":" + relative,
            "version": version, "gsv_version": version,
            "epoch": row.get("epoch"), "task_id": row["task_id"],
            "path": export["path"], "created_at": row.get("created_at", ""),
            "_export": export,
        })
    return result


def _latest_trained_pair(project, project_id, speaker_id, version, records):
    # The index is append-only per successful training run. Select the latest
    # final for each role before checking the files: a missing new weight must
    # not silently fall back to an older model.
    indexed = {}
    latest = {}
    has_final_markers = False
    roles = {"gpt_train": "gpt", "sovits_train": "sovits"}
    for row in records:
        path = Path(row["path"]).resolve()
        indexed.setdefault(path, []).append(row)
        role = roles.get(row.get("kind"))
        if (role and "final" in row and row.get("gsv_version") == version
                and row.get("project_id") == project_id and row.get("speaker_id") == speaker_id):
            has_final_markers = True
            if row["final"] is True:
                latest[role] = path
    if not has_final_markers:
        return None  # Older indices may only contain already auditioned pairs.
    if len(latest) != 2:
        raise ValueError("当前版本尚未同时完成 GPT 和 SoVITS 训练")
    inputs = {role + "_export": str(path) for role, path in latest.items()}
    request = {"project_path": project, "project_id": project_id, "speaker_id": speaker_id,
               "gsv_version": version, "inputs": inputs}
    exports = {role: _export(request, role, False, indexed_paths=indexed) for role in latest}
    for export in exports.values():
        receipt_path = export["run"].get("training_validation", {}).get("final_export")
        if receipt_path and resolve_project_path(project, receipt_path) != Path(export["path"]):
            raise ValueError("训练末轮导出与权重登记不一致")
    return trained_pair_from_exports(exports, version, speaker_id)


def trained_pair_from_exports(exports, version, speaker_id):
    """Pair two independently selected, validated inference exports."""
    sovits, gpt = exports["sovits"], exports["gpt"]
    bundles = {export["record"].get("backend_bundle_id") for export in exports.values()
               if export["record"].get("backend_bundle_id")}
    if len(bundles) > 1:
        raise ValueError("所选 GPT 和 SoVITS 权重不属于同一后端组件")
    dataset = sovits["run"].get("dataset_id")
    source = sovits["run"].get("source_fingerprint")
    if (not dataset or not source or dataset != gpt["run"].get("dataset_id")
            or source != gpt["run"].get("source_fingerprint")
            or any(value["record"].get("dataset_id") != dataset for value in exports.values())):
        raise ValueError("所选 GPT 和 SoVITS 权重与数据修订或源码指纹不匹配")
    base = sovits["run"].get("base_model_hashes", {}).get("pretrained_g", [])
    if len(base) != 1 or not base[0].get("sha256"):
        raise ValueError("SoVITS 缺少训练底模 SHA 记录")
    return {"sovits_export": sovits["path"], "gpt_export": gpt["path"],
            "sovits_run": sovits["run_dir"], "gpt_run": gpt["run_dir"],
            "pair_id": _model_pair_id(sovits, gpt, base[0], version, speaker_id),
            "dataset_id": dataset, "model_source": "finetuned", "verified_synthesis": False,
            "backend_bundle_id": sovits["record"].get("backend_bundle_id", "")}


def _model_pair_id(sovits, gpt, base, version, speaker):
    return object_hash({"sovits": sovits["sha256"], "gpt": gpt["sha256"], "base": base["sha256"] if base else None,
                        "version": version, "speaker": speaker})[:24]


def _require_file(path, label):
    path = Path(path)
    if not path.is_file() or not path.stat().st_size:
        raise ValueError("%s缺少本地文件：%s" % (label, path))
    return str(path.resolve())


@timed("inference.models.feature_directory")
def _require_feature_directory(root, value, label, tokenizer=False):
    directory = Path(resolve_model(root, value))
    if not directory.is_dir():
        raise ValueError("%s目录不存在：%s" % (label, directory))
    _require_file(directory / "config.json", label)
    weights = [directory / name for name in ("pytorch_model.bin", "model.safetensors")]
    if not any(path.is_file() and path.stat().st_size for path in weights):
        raise ValueError("%s缺少本地模型权重：%s" % (label, directory))
    if tokenizer and not any((directory / name).is_file() for name in ("tokenizer.json", "vocab.txt")):
        raise ValueError("%s缺少本地分词器：%s" % (label, directory))
    return str(directory.resolve())


@timed("inference.models.official_release")
def _release_file(root, relative, verify_hashes=False, *, local_source=None, declared_path=None):
    """Authenticate an official model against the pinned publication manifest."""
    root = Path(root).resolve()
    path = Path(_require_file(declared_path or root / relative, "官方预训练模型"))
    if local_source is not None:
        size, digest = V5_PUBLICATION[Path(relative).name]
        if path.stat().st_size != size or verify_hashes and file_hash(path) != digest:
            raise ValueError("本地 V5 模型与已审核发布不匹配：%s" % path)
        return {"path": str(path), "sha256": digest, "publication_revision": V5_MODEL_REVISION}
    manifest_path = root.parent / "v5_models_manifest.json"
    manifest = read_json(manifest_path, limit=MANIFEST_JSON_BYTES)
    revision = manifest.get("revision", manifest.get("model_revision", manifest.get("hf_revision")))
    if revision != V5_MODEL_REVISION:
        raise ValueError("V5模型清单不是已固定的官方发布修订")
    records = manifest.get("files", [])
    if isinstance(records, dict):
        records = [dict(value, relative=key) if isinstance(value, dict) else {"relative": key, "sha256": value}
                   for key, value in records.items()]
    candidates = []
    for record in records:
        raw = record.get("relative", record.get("path", record.get("name", "")))
        if not raw:
            continue
        normalized = str(raw).replace("\\", "/")
        if (normalized == relative.replace("\\", "/") or normalized.endswith("/" + relative.replace("\\", "/"))
                or normalized == "gsv-v5-pretrained/" + path.name
                or normalized == path.name and "gsv-v5-pretrained" in relative):
            candidates.append(record)
    if len(candidates) != 1:
        raise ValueError("发布清单未唯一登记模型：%s" % path)
    record = candidates[0]
    sha = record.get("sha256", record.get("lfs_sha256"))
    size = record.get("size", record.get("bytes"))
    if path.name not in V5_PUBLICATION or (int(size or -1), sha) != V5_PUBLICATION[path.name]:
        raise ValueError("V5模型清单大小或SHA不属于固定官方发布：%s" % path)
    if not sha or len(sha) != 64 or (size is not None and path.stat().st_size != int(size)):
        raise ValueError("官方模型缺少正确SHA或大小校验记录：%s" % path)
    if verify_hashes and file_hash(path) != sha:
        raise ValueError("官方预训练模型SHA与固定发布修订不一致：%s" % path)
    return {"path": str(path), "sha256": sha, "publication_revision": revision,
            "manifest_path": str(manifest_path)}


@timed("inference.models.shared_component")
def _shared_component_file(root, relative, verify_hashes=False):
    root = Path(root).resolve()
    path = Path(_require_file(root / relative, "共享GPT底模"))
    manifest_path = root.parent / "component_manifest.json"
    manifest = read_json(manifest_path, limit=MANIFEST_JSON_BYTES)
    records = manifest.get("files", {})
    record = records.get(relative) if isinstance(records, dict) else next(
        (item for item in records if item.get("relative", item.get("path")) == relative), None)
    if not isinstance(record, dict) or not record.get("sha256"):
        raise ValueError("共享GPT底模未登记迁入校验SHA")
    if path.stat().st_size != int(record.get("size", -1)) or verify_hashes and file_hash(path) != record["sha256"]:
        raise ValueError("共享GPT底模大小或SHA与迁入清单不一致")
    return {"path": str(path), "sha256": record["sha256"], "manifest_path": str(manifest_path)}


def _active_model_resource(value, previous_root, current_root):
    path = Path(value) if value else None
    if not previous_root or path is None or not path.is_absolute():
        return value
    try:
        relative = path.relative_to(Path(previous_root))
    except ValueError:
        return value  # Explicit model resources outside any previous GSV root.
    return str(contained_path(current_root, current_root / relative))


@timed("inference.models.pretrained_pair")
def _pretrained_models(request, root, verify_hashes, *, local_source=None):
    version = request["gsv_version"]
    if version not in V5_VERSIONS:
        raise ValueError("当前预训练推理模式仅适用于V5；旧模型保持训练导出验证流程")
    from .local_gsv import model_paths
    declared = model_paths(local_source, version) if local_source is not None else {}
    sovits = _release_file(root, "GPT_SoVITS/pretrained_models/gsv-v5-pretrained/s2G%s.pth" % version,
                           verify_hashes, local_source=local_source, declared_path=declared.get("pretrained_g"))
    if local_source is not None:
        path = _require_file(declared["pretrained_gpt"], "本地共享 GPT 底模")
        identities = validate_external_model_paths(path, sovits["path"])["file_identities"]
        frozen = request["inputs"].get("local_pretrained_files")
        if frozen is not None and frozen != identities:
            raise ValueError("预训练权重在提交后已变化。")
        gpt = {"path": path, "sha256": _external_weight_sha(path, tuple(identities["gpt"]))}
    else:
        gpt = _shared_component_file(root, "GPT_SoVITS/pretrained_models/s1v3.ckpt", verify_hashes)
    for role, verified in (("sovits", sovits), ("gpt", gpt)):
        supplied = request["inputs"].get(role + "_export")
        if supplied and Path(supplied).resolve() != Path(verified["path"]):
            raise ValueError("预训练%s模型与当前版本的固定官方模型不一致" % role)
        verified["run"] = {"dataset_id": None, "request": {"parameters": {
            "bert_path": declared.get("bert_path", "GPT_SoVITS/pretrained_models/chinese-roberta-wwm-ext-large"),
            "ssl_path": declared.get("ssl_path", "GPT_SoVITS/pretrained_models/chinese-hubert-base")}}}
    return sovits, gpt


_EXTERNAL_WEIGHT_ROLES = (("gpt", "GPT", ".ckpt"), ("sovits", "SoVITS", ".pth"))


def validate_external_model_paths(gpt_path, sovits_path):
    """Validate paths and capture file identity without loading checkpoint bytes."""
    result = {"file_identities": {}}
    for raw, (role, label, extension) in zip((gpt_path, sovits_path), _EXTERNAL_WEIGHT_ROLES):
        if not isinstance(raw, str) or not raw.strip():
            raise InferenceInputError(f"请选择 {label} 推理权重（{extension}）。")
        path = Path(raw)
        if not path.is_absolute() or path.suffix.lower() != extension:
            raise InferenceInputError(f"{label} 权重必须是本地 {extension} 文件：{raw}")
        try:
            path = path.resolve(strict=True)
            identity = file_identity(path)
        except OSError as exc:
            raise InferenceInputError(f"{label} 权重文件不存在或无法访问：{raw}") from exc
        except ValueError as exc:
            raise InferenceInputError(str(exc)) from exc
        result[role + "_path"] = str(path)
        result["file_identities"][role] = list(identity)
    return result


def inspect_external_binding(sovits_path, version, *, speaker_name="", base_path="", saved=None,
                             identity=None, for_save=False):
    result = {"ready": False, "mismatch": False, "detected_version": "", "weight_type": "unknown",
              "base_path": str(base_path or ""), "error_detail": "", "external_sovits": {}}
    try:
        if (saved and identity and identity == saved.get("sovits_identity")
                and saved.get("weight_type") in ("full", "lora")):
            detection = {k: copy.deepcopy(saved[k]) for k in
                         ("detected_version", "weight_type", "sovits_identity", "training_base") if k in saved}
        else:
            detection = inspect_external_sovits(sovits_path, version=version)
        detected = detection.get("detected_version") or ""
        kind = detection.get("weight_type") or "unknown"
        result.update(detected_version=detected, weight_type=kind, external_sovits=detection)
        if not detected or kind == "unknown":
            raise InferenceInputError("不能从选定的 SoVITS 权重确认版本和类型，请更换可识别的推理权重。")
        if detected != version:
            result["mismatch"] = True
            raise InferenceInputError(f"说话人「{speaker_name}」：检测到 {detected}，当前选择 {version}。")
        if kind == "lora":
            if detected != "v4":
                raise InferenceInputError(f"当前不支持 {detected} 外部 LoRA。")
            old_base = (saved or {}).get("base") or {}
            if not (for_save or old_base):
                raise InferenceInputError("该外部 v4 LoRA 尚未绑定已核实的底模，请打开配置模型并保存。")
            base = external_v4_base(base_path or old_base.get("path"), saved=old_base, detection=detection)
            if not for_save and old_base != base:
                raise InferenceInputError("v4 底模或本地来源已变更，请重新核对并保存模型配置。")
            result["base_path"] = base["path"]
            result["external_sovits"] = dict(detection, base=base)
        result["ready"] = True
    except (OSError, ValueError) as exc:
        result["error_detail"] = str(exc)
    return result


def external_model_configuration(settings, version, speaker_name=""):
    configured = settings.get("external_models", {})
    snapshot = {"configured": False, "gpt_path": "", "sovits_path": "", "error_detail": ""}
    if not isinstance(configured, dict):
        return dict(snapshot, configured=True, error_detail="外部模型配置格式无效，请重新配置模型。")
    if version not in configured:
        return snapshot
    record = configured[version]
    snapshot["configured"] = True
    if not isinstance(record, dict):
        return dict(snapshot, error_detail="外部模型配置格式无效，请重新配置模型。")
    for role, _, _ in _EXTERNAL_WEIGHT_ROLES:
        field = role + "_path"
        if isinstance(record.get(field), str):
            snapshot[field] = record[field]
    try:
        snapshot.update(validate_external_model_paths(snapshot["gpt_path"], snapshot["sovits_path"]))
        saved = record.get("external_sovits")
        if saved is not None and not isinstance(saved, dict):
            raise InferenceInputError("外部模型识别记录无效，请重新配置模型。")
        snapshot.update(inspect_external_binding(snapshot["sovits_path"], version, speaker_name=speaker_name,
                        saved=saved, identity=snapshot["file_identities"]["sovits"]))
        if record.get("file_identities") and record["file_identities"] != snapshot["file_identities"]:
            snapshot.update(ready=False, error_detail="已配置的外部权重文件已变更，请重新核对并保存模型配置。")
    except InferenceInputError as exc:
        snapshot["error_detail"] = str(exc)
    return snapshot


@lru_cache(maxsize=8)
def _external_weight_sha(path, identity):
    return file_hash(path)


def _external_inference_models(request):
    inputs = request["inputs"]
    supplied = (inputs.get("gpt_export"), inputs.get("sovits_export"))
    observed = validate_external_model_paths(*supplied)
    frozen = request["parameters"].get("external_model_files", {})
    exports = {}
    for role, label, _ in _EXTERNAL_WEIGHT_ROLES:
        identity = observed["file_identities"][role]
        if not isinstance(frozen, dict) or frozen.get(role) != identity:
            raise InferenceInputError(f"{label} 外部权重在提交后已变更，请重新提交。")
        path = observed[role + "_path"]
        exports[role] = {"path": path, "sha256": _external_weight_sha(path, tuple(identity))}
    if validate_external_model_paths(*supplied)["file_identities"] != observed["file_identities"]:
        raise InferenceInputError("外部权重在读取期间变更，请重新提交。")
    return exports["sovits"], exports["gpt"]


def inference_jobs(request):
    """Stable item identities survive retries; no result is a synthetic success."""
    parameters = request.get("parameters", {})
    raw_items = parameters.get("items")
    if raw_items is None:
        texts = parameters.get("texts")
        if texts is None:
            texts = [parameters.get("text", "")]
        if not isinstance(texts, list) or not texts:
            raise ValueError("合成文本列表不能为空")
        raw_items = [{"text": text, "index": index} for index, text in enumerate(texts, 1)]
    if not isinstance(raw_items, list) or not raw_items:
        raise ValueError("合成条目不能为空")
    jobs, seen = [], set()
    for index, raw in enumerate(raw_items, 1):
        raw = {"text": raw} if isinstance(raw, str) else raw
        if not isinstance(raw, dict) or not isinstance(raw.get("text"), str):
            raise ValueError("合成条目必须包含文本")
        original_index = int(raw.get("index", index))
        item_id = raw.get("item_id") or object_hash({"index": original_index, "text": raw["text"]})[:24]
        if not isinstance(item_id, str) or not item_id or item_id in seen:
            raise ValueError("合成条目标识无效或重复")
        seen.add(item_id)
        jobs.append({"item_id": item_id, "index": original_index, "text": raw["text"]})
    return jobs


def inference_items(parameters):
    """Public immutable-item projection also used by the task manager."""
    return inference_jobs({"parameters": parameters})


def reference_card_snapshot(request):
    """Validate frozen preset provenance without consulting mutable live cards."""
    card = request.get("inputs", {}).get("reference_card")
    if not card:
        return {}
    if not isinstance(card, dict):
        raise InferenceInputError("参考卡片任务来源须为对象。")
    from .storage import safe_id
    from .reference_cards import PROMPT_LANGUAGES
    import re
    safe_id(card.get("id"), "参考卡片 ID")
    if card.get("project_id") != request["project_id"] or card.get("speaker_id") != request["speaker_id"]:
        raise InferenceInputError("参考卡片任务来源不属于本次项目与说话人。")
    if type(card.get("card_revision")) is not int or card["card_revision"] < 1:
        raise InferenceInputError("参考卡片任务来源修订无效。")
    for key in ("name", "prompt_text", "audio_path"):
        if not isinstance(card.get(key), str) or not card[key].strip() or "\x00" in card[key]:
            raise InferenceInputError("参考卡片任务来源字段无效：" + key)
    if card.get("prompt_lang") not in PROMPT_LANGUAGES:
        raise InferenceInputError("参考卡片任务来源语言无效。")
    if not isinstance(card.get("audio_sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", card["audio_sha256"]):
        raise InferenceInputError("参考卡片任务来源 SHA-256 无效。")
    if type(card.get("deviated", False)) is not bool:
        raise InferenceInputError("参考卡片任务来源偏离标记无效。")
    value = Path(card["audio_path"])
    if value.is_absolute():
        raise InferenceInputError("参考卡片任务来源须为项目内相对路径。")
    managed = speaker_path(request["project_path"], request["speaker_id"], "reference") / "assets" / card["id"]
    from .project_relocation import resolve_project_path
    contained_path(managed, resolve_project_path(request["project_path"], value))
    json.dumps(card, ensure_ascii=False, allow_nan=False)
    return copy.deepcopy(card)


def inference_checkpoint(request, items=None, outcome="pending", reason="", metadata=None):
    """A durable full inventory exists before model loading and after every item."""
    context = copy.deepcopy(request.get("parameters", {}).get("air_context", {}))
    if not isinstance(context, dict):
        raise ValueError("空战任务上下文须为对象")
    json.dumps(context, ensure_ascii=False, allow_nan=False)
    rows = copy.deepcopy(items) if items is not None else [dict(item, status="pending") for item in inference_jobs(request)]
    counts = {status: sum(row.get("status") == status for row in rows) for status in ("succeeded", "failed", "pending")}
    result = dict(metadata or {})
    card = reference_card_snapshot(request)
    if card:
        result["reference_card"] = card
    result.update(schema_version=1, checkpoint=True, checkpoint_protocol=1, project_id=request["project_id"],
                  speaker_id=request["speaker_id"], task_id=request["task_id"], gsv_version=request["gsv_version"],
                  air_context=context, items=rows, outcome=outcome,
                  stats=dict(total=len(rows), processed=counts["succeeded"] + counts["failed"], **counts),
                  validated=bool(counts["succeeded"]), verified_synthesis=False, inference_verified=False,
                  updated_at=utc_now())
    if "land_context" in request.get("parameters", {}):
        land_context = request["parameters"]["land_context"]
        if not isinstance(land_context, dict) or not land_context:
            raise ValueError("陆战任务上下文须为非空对象")
        json.dumps(land_context, ensure_ascii=False, allow_nan=False)
        result["land_context"] = copy.deepcopy(land_context)
    if reason:
        result["pause_reason"] = reason
    result["audios"] = [copy.deepcopy(row.get("audio", {})) for row in rows if row.get("status") == "succeeded"]
    result["outputs"] = [row["audio_path"] for row in rows if row.get("status") == "succeeded"]
    return result


def validate_inference_items(request, result, allow_pending=True, project_root=None):
    """Validate ownership/inventory once and each completed WAV independently.

    Uses stdlib only so cancelled task recovery never loads GSV or torch. A bad
    item cannot make another verified item disappear or become playable itself.
    """
    if project_root is not None:
        from .project_relocation import resolve_project_path
        if resolve_project_path(project_root, request["project_path"]) != Path(project_root).resolve():
            raise ValueError("历史推理请求不属于当前项目")
        request = copy.deepcopy(request)
        request["project_path"] = str(Path(project_root).resolve())
    for key in ("project_id", "speaker_id", "task_id", "gsv_version"):
        if result.get(key) != request.get(key):
            raise ValueError("推理结果%s与冻结请求归属不一致" % key)
    if result.get("air_context", {}) != request.get("parameters", {}).get("air_context", {}):
        raise ValueError("推理结果空战上下文与冻结请求不一致")
    if ("land_context" in request.get("parameters", {}) and
            result.get("land_context") != request["parameters"]["land_context"]):
        raise ValueError("推理结果陆战上下文与冻结请求不一致")
    frozen = {item["item_id"]: item for item in inference_jobs(request)}
    rows = result.get("items")
    if not isinstance(rows, list) or len(rows) != len(frozen):
        raise ValueError("推理结果缺少冻结条目")
    seen, validated = set(), copy.deepcopy(rows)
    allow_pending = allow_pending and result.get("outcome") not in ("succeeded", "partial")
    inputs = request.get("inputs", {})
    references = {Path(request["project_path"]) / value for value in (
        inputs.get("ref_audio_path"), inputs.get("source_ref_audio_path"),
        *request.get("parameters", {}).get("aux_ref_audio_paths", []),
        *inputs.get("source_aux_ref_audio_paths", [])) if value}
    compact = compact_audio.enabled(request["project_path"])
    roots = (generated_root(request) / request["task_id"], speaker_path(request["project_path"], request["speaker_id"], "tasks") / request["task_id"])
    for row in validated:
        if not isinstance(row, dict):
            raise ValueError("推理条目格式无效")
        item = frozen.get(row.get("item_id"))
        if not item or row.get("text") != item["text"] or row.get("index") != item["index"] or row["item_id"] in seen:
            raise ValueError("推理逐项结果与冻结文本或行号不一致")
        seen.add(row["item_id"])
        status = row.get("status")
        if status not in (("succeeded", "failed", "pending") if allow_pending else ("succeeded", "failed")):
            raise ValueError("推理逐项状态无效")
        row.update(project_id=request["project_id"], speaker_id=request["speaker_id"], task_id=request["task_id"],
                   gsv_version=request["gsv_version"], validated=False, verified_synthesis=False)
        if status == "failed" and not row.get("error"):
            raise ValueError("失败条目缺少错误诊断")
        if status != "succeeded":
            continue
        try:
            from .project_relocation import resolve_project_path
            path = contained_path(request["project_path"], resolve_project_path(request["project_path"], row["audio_path"]))
            if path in references:
                raise ValueError("参考音频不能作为本次推理输出")
            flat = compact and path == (generated_root(request) / compact_audio.generated_filename(request, item["index"])).resolve()
            migrated = compact and compact_audio.migrated_generated_path(request["project_path"], request, path, row.get("sha256"))
            if not flat and not migrated and not any(contained_path(request["project_path"], root) in path.parents for root in roots):
                raise ValueError("音频不属于本任务生成目录")
            if flat and not path.exists():
                from .audio_tracks import validate_adopted_generation
                validate_adopted_generation(request["project_path"], request, row)
                row.update(validated=True, verified_synthesis=True, adopted_source=True, audio_path=str(path))
                continue
            from .audio_io import file_hash as audio_file_hash, read_bytes as audio_bytes
            if path.suffix.lower() != ".wav" or not row.get("sha256") or audio_file_hash(path) != row["sha256"]:
                raise ValueError("成功音频缺失或SHA-256不匹配")
            with wave.open(io.BytesIO(audio_bytes(path)), "rb") as audio:
                rate, count = audio.getframerate(), audio.getnframes()
                if audio.getnchannels() != 1 or audio.getsampwidth() != 2 or audio.getcomptype() != "NONE" or not 8000 <= rate <= 192000 or count / rate < .15:
                    raise ValueError("音频不是完整的单声道PCM16有效WAV")
                decoded = audio.readframes(count)
            if len(decoded) != count * 2:
                raise ValueError("音频未完整解码")
            try:
                import audioop
                peak, rms = audioop.max(decoded, 2), audioop.rms(decoded, 2)
            except ImportError:
                peak, squares = 0, 0
                for value, in struct.iter_unpack("<h", decoded):
                    peak = max(peak, abs(value))
                    squares += value * value
                rms = math.sqrt(squares / count)
            if peak / 32768 < .0003 or rms / 32768 < .00001:
                raise ValueError("音频无有效声音")
            row.update(validated=True, verified_synthesis=True, audio_path=str(path))
        except (OSError, ValueError, KeyError, TypeError, wave.Error) as exc:
            row.update(status="failed", error="已生成条目验证失败：%s" % exc, error_type=type(exc).__name__, validation_error=True)
    checked = inference_checkpoint(request, validated, result.get("outcome", "pending"), result.get("pause_reason", ""), copy.deepcopy(result))
    if (result.get("outcome") == "succeeded" and result.get("verified_synthesis") is True
            and all(row["status"] == "succeeded" for row in validated)):
        checked.update(verified_synthesis=True, inference_verified=result.get("inference_verified", True))
    return checked


def is_system_inference_error(exc):
    """Stop a batch before acceleration fallback for broken shared resources."""
    if isinstance(exc, (MemoryError, ImportError, OSError)) or type(exc).__name__ in ("OutOfMemoryError", "CUDAError"):
        return True
    message = str(exc).lower()
    return any(token in message for token in ("out of memory", "cuda error", "cuda driver", "cuda initialization", "device-side assert", "illegal memory access", "cublas_status_alloc_failed", "cudnn_status_alloc_failed", "dll load failed", "model initialization", "模型初始化", "显存不足"))


def trained_source_compatible(bundle, current_fingerprint, trained_fingerprint):
    """本次推理源码身份是否可加载由该源码训练出的权重。

    常规规则：同一已审计源码，或其已登记的裁剪投影（`source_identities_compatible`）。
    CPUFast 是纯推理后端（无训练栈、不改写训练相关源码），所以「用 CPUFast 加载
    由**已审计** legacy 源码训练出的 v2ProPlus 权重」是显式登记的能力边界，
    见 docs/cpufast_inference.md。这里并未放宽到任意来源：训练指纹必须仍是
    `known_legacy_fingerprints()` 里的已审计身份，且当前源码必须正是 CPUFast 钉住的
    基线指纹；未知训练来源照样拒绝。
    """
    from .gsv_profile import source_identities_compatible
    if source_identities_compatible(current_fingerprint, trained_fingerprint):
        return True
    if bundle.bundle_id != CPUFAST_BUNDLE:
        return False
    from .source_baselines import known_legacy_fingerprints
    if trained_fingerprint not in known_legacy_fingerprints():
        return False
    return current_fingerprint == object_hash(read_json(bundle.baseline_path)["files"])


def disable_language_model_downloads(infer_module, forbidden=None):
    """Guard the downloader present in the installed SDK, without inventing one.

    The legacy runtime exposes ModelDownloader.download; fast-langdetect 0.3.x
    uses _download_model. Fail closed if neither known entry exists so an SDK
    change cannot silently re-enable runtime model acquisition.
    """
    if forbidden is None:
        def forbidden(*args, **kwargs):
            raise RuntimeError("缺少本地语种检测资源，禁止推理期间下载")
    guarded = []
    downloader = getattr(infer_module, "ModelDownloader", None)
    if downloader is not None and callable(getattr(downloader, "download", None)):
        downloader.download = staticmethod(forbidden)
        guarded.append("ModelDownloader.download")
    if callable(getattr(infer_module, "_download_model", None)):
        infer_module._download_model = forbidden
        guarded.append("_download_model")
    if not guarded:
        raise RuntimeError("fast-langdetect下载接口已改变，未验证离线安全，已阻止执行")
    return guarded


def guard_japanese_dictionary(package, directory, forbidden=None):
    """Use one bundled read-only dictionary; SDK extraction is forbidden.

    GSV's Japanese module may redirect the dictionary to a private TEMP copy
    for a Unicode Windows path. Validate the package's current path at every
    lazy initialization, rather than undoing that legitimate private redirect.
    """
    if forbidden is None:
        def forbidden(*args, **kwargs):
            raise RuntimeError("缺少本地OpenJTalk词典，禁止推理期间下载或写入tool")
    names = ("sys.dic", "unk.dic", "char.bin", "matrix.bin")
    from .language_resources import disable_open_jtalk_download
    if directory is not None:
        directory = Path(directory).resolve()
        for name in names:
            _require_file(directory / name, "OpenJTalk词典")
    lazy = getattr(package, "_lazy_init", None)
    if not callable(lazy):
        raise RuntimeError("pyopenjtalk懒加载接口已改变，未验证离线安全，已阻止执行")
    if directory is not None:
        package.OPEN_JTALK_DICT_DIR = str(directory).encode("utf-8")
    disable_open_jtalk_download(package)
    if callable(getattr(package, "urlopen", None)):
        package.urlopen = forbidden
    def checked_lazy_init(*args, **kwargs):
        current = package.OPEN_JTALK_DICT_DIR
        current = current.decode("utf-8") if isinstance(current, bytes) else str(current)
        for name in names:
            _require_file(Path(current) / name, "OpenJTalk当前词典")
        return lazy(*args, **kwargs)
    package._lazy_init = checked_lazy_init
    selected = package.OPEN_JTALK_DICT_DIR
    return {"dictionary": os.fsdecode(selected), "required_files": list(names), "downloads": "disabled"}


def retry_failed_inference(request, result, include_pending=True):
    """Return a new immutable snapshot for failed and optionally pending items."""
    for key in ("project_id", "speaker_id", "gsv_version"):
        if result.get(key) != request.get(key):
            raise ValueError("不能重试归属不符的推理结果")
    if request.get("task_id") and result.get("task_id") != request["task_id"]:
        raise ValueError("不能重试其他任务的推理结果")
    originals = {item["item_id"]: item for item in inference_jobs(request)}
    submitted = {}
    raw_items = request.get("parameters", {}).get("items")
    if isinstance(raw_items, list):
        for raw, item in zip(raw_items, originals.values()):
            # Keep filename/revision/prior-result metadata in the new frozen
            # request as well as in air_context; TTS still uses its projection.
            submitted[item["item_id"]] = dict(copy.deepcopy(raw) if isinstance(raw, dict) else {}, **item)
    rows = result.get("items", [])
    failed = []
    seen = set()
    for row in rows:
        item = originals.get(row.get("item_id"))
        if not item or row.get("text") != item["text"] or row.get("index") != item["index"]:
            raise ValueError("推理逐条结果不属于原冻结文本集合")
        if row["item_id"] in seen:
            raise ValueError("推理逐条结果包含重复条目")
        seen.add(row["item_id"])
        if row.get("status", row.get("state")) == "failed" or include_pending and row.get("status") == "pending":
            failed.append(copy.deepcopy(submitted.get(item["item_id"], item)))
        elif row.get("status", row.get("state")) not in ("succeeded", "pending"):
            raise ValueError("推理结果仍有未完成条目，不能作为失败重试快照")
    if seen != set(originals):
        raise ValueError("推理逐条结果缺少原冻结文本集合中的条目")
    if not failed:
        raise ValueError("没有失败或待处理的推理条目")
    frozen = copy.deepcopy(request)
    frozen["parameters"]["items"] = failed
    if isinstance(frozen["parameters"].get("land_context"), dict):
        frozen["parameters"]["land_context"]["items"] = copy.deepcopy(failed)
    frozen["parameters"].pop("texts", None)
    frozen["parameters"].pop("text", None)
    frozen["parameters"]["retry_of"] = result["task_id"]
    frozen.pop("task_id", None)  # Manager allocates a fresh task ID.
    return frozen


def inference_inputs(parameters, reference, version=None, warmup=False):
    """Map UI shorthand to the exact local TTS.run fields."""
    text = parameters.get("text", "")
    language = normalize_project_language(parameters.get("text_lang", parameters.get("language", "zh")))
    prompt_language = normalize_project_language(parameters.get("prompt_lang", parameters.get("prompt_language", language)))
    prompt = parameters.get("prompt_text", "")
    text_free = parameters.get("ref_text_free", False)
    if type(text_free) is not bool:
        raise ValueError("无参考文本模式须为布尔值")
    if not isinstance(prompt, str) or not prompt.strip() and not text_free:
        raise ValueError("参考音频文本不能为空")
    if text_free and version in ("v3", "v4", "v5turbo", "v5dev"):
        raise ValueError("当前声码器模型不支持无参考文本模式")
    allowed = {"zh", "ja", "en", "ko", "yue", "all_zh", "all_ja", "all_ko", "all_yue", "auto", "auto_yue"}
    if language not in allowed or prompt_language not in allowed:
        raise ValueError("推理语种不受当前GSV支持")
    if not isinstance(text, str) or not text.strip() and not warmup:
        raise ValueError("合成文本不能为空")
    result = {"text": text.strip(), "text_lang": language, "ref_audio_path": str(reference),
              "prompt_text": "" if text_free else prompt.strip(), "prompt_lang": prompt_language,
              "top_k": int(parameters.get("top_k", 5)), "top_p": float(parameters.get("top_p", 1.0)),
              "temperature": float(parameters.get("temperature", 1.0)), "text_split_method": parameters.get("text_split_method", "cut0"),
              "batch_size": int(parameters.get("batch_size", 1)), "batch_threshold": float(parameters.get("batch_threshold", .75)), "split_bucket": parameters.get("split_bucket", True),
              "return_fragment": False, "speed_factor": float(parameters.get("speed_factor", 1.0)),
              "fragment_interval": float(parameters.get("fragment_interval", .3)), "seed": int(parameters.get("seed", 42)),
              "parallel_infer": parameters.get("parallel_infer", True), "repetition_penalty": float(parameters.get("repetition_penalty", 1.35)),
              "sample_steps": int(parameters.get("sample_steps", parameters.get("sampling_steps", 4 if version == "v5turbo" else 32))),
              "super_sampling": parameters.get("super_sampling", False),
              "aux_ref_audio_paths": copy.deepcopy(parameters.get("aux_ref_audio_paths", []))}
    result["cfg_rate"] = float(parameters.get("cfg_rate", 1.30 if version == "v5dev" else 0.0))
    result["use_cuda_graph"] = bool(parameters.get("use_cuda_graph", False))
    result["use_flash_attention"] = bool(parameters.get("use_flash_attention", False))
    for key in ("split_bucket", "parallel_infer", "super_sampling", "use_cuda_graph", "use_flash_attention"):
        if key in parameters and type(parameters[key]) is not bool:
            raise ValueError("%s须为布尔值" % key)
    for key in ("top_k", "batch_size", "seed", "sample_steps", "sampling_steps"):
        if key in parameters and (isinstance(parameters[key], bool) or int(parameters[key]) != parameters[key]):
            raise ValueError("%s须为整数" % key)
    if result["text_split_method"] not in {"cut0", "cut1", "cut2", "cut3", "cut4", "cut5"}:
        raise ValueError("不支持的文本切分方法")
    if not isinstance(result["aux_ref_audio_paths"], list) or any(not isinstance(path, str) or not path for path in result["aux_ref_audio_paths"]):
        raise ValueError("辅助参考音频须为路径列表")
    if len(set(result["aux_ref_audio_paths"])) != len(result["aux_ref_audio_paths"]):
        raise ValueError("辅助参考音频重复")
    if not 1 <= result["batch_size"] <= 200 or not math.isfinite(result["batch_threshold"]) or not 0 <= result["batch_threshold"] <= 1:
        raise ValueError("推理批大小须为1～200，分桶阈值须为0～1")
    if not math.isfinite(result["fragment_interval"]) or not 0 <= result["fragment_interval"] <= 1:
        raise ValueError("分段间隔须为0～1秒")
    if not math.isfinite(result["repetition_penalty"]) or not 0 <= result["repetition_penalty"] <= 2:
        raise ValueError("重复惩罚须为0～2")
    if not -1 <= result["seed"] <= 2 ** 32 - 1:
        raise ValueError("种子须为-1或32位非负整数")
    if version is not None and version not in ("v3", "v4", "v5turbo", "v5dev") and result["sample_steps"] != 32:
        raise ValueError("当前模型不支持调整Euler采样步数")
    if version is not None and version not in V5_VERSIONS and (result["cfg_rate"] != 0 or result["use_cuda_graph"] or result["use_flash_attention"]):
        raise ValueError("CFG与可选加速仅适用于V5")
    if result["super_sampling"] and version != "v3":
        raise ValueError("超采样仅适用于V3")
    if result["sample_steps"] not in (4, 8, 16, 32):
        raise ValueError("采样步数须为4、8、16或32")
    if not 0 < result["top_p"] <= 1 or result["top_k"] < 1 or not .1 <= result["temperature"] <= 2:
        raise ValueError("采样参数超出支持范围")
    if not .5 <= result["speed_factor"] <= 3 or not math.isfinite(result["speed_factor"]):
        raise ValueError("语速须为0.5～3.0")
    if not math.isfinite(result["cfg_rate"]) or not 0 <= result["cfg_rate"] <= 10:
        raise ValueError("CFG须为0～10的有限数值")
    return result


@timed("inference.preflight")
def preflight_inference(request, verify_hashes=False, warmup=False, verify_model_hashes=None,
                        reference_cache=None):
    """Keep request/source/reference checks separate from engine load checks.

    The default public/one-shot check preserves full model SHA verification.
    Only the existing runtime caller defers those bytes to acquire's actual
    model lifecycle; this flag is never read from a user request.
    """
    if verify_model_hashes is None:
        verify_model_hashes = verify_hashes
    if type(verify_model_hashes) is not bool:
        raise ValueError("模型内容校验选项必须为内部布尔值")
    count("inference.preflight.full_calls" if verify_hashes else "inference.preflight.metadata_calls", 1)
    errors, resolved = [], {}
    error_category = "environment"
    try:
        project = Path(request["project_path"]).resolve()
        config = read_project_descriptor(project)
        if request["speaker_id"] not in {item.get("id") for item in config.get("speakers", [])}:
            raise InferenceInputError("请求说话人不属于该项目")
        from .project_paths import project_identity
        # A new pretrained-synthesis project need not have a saved training
        # draft. The descriptor is authoritative; existing record conflicts
        # are still rejected by the shared identity resolver.
        if project_identity(project, config) != request["project_id"]:
            raise InferenceInputError("请求项目ID与已保存工作区不一致")
        version = request["gsv_version"]
        bundle = request_bundle(request)
        local_source = bundle.local_source
        require_supported_version(version, local_source=local_source)
        root, source_root = bundle.shared_root, bundle.source_root
        runtime = _require_file(bundle.runtime_python, "内置GSV解释器")
        _require_file(source_root / ("api_v2.py" if local_source is not None else "GPT_SoVITS/TTS_infer_pack/TTS.py"), "推理入口")
        model_source = request.get("parameters", {}).get("model_source", "pretrained" if version in V5_VERSIONS else "finetuned")
        if model_source not in ("pretrained", "finetuned", "external"):
            raise InferenceInputError("模型来源无效")
        if model_source == "pretrained":
            sovits, gpt = _pretrained_models(request, root, verify_model_hashes, local_source=local_source)
        elif model_source == "external":
            sovits, gpt = _external_inference_models(request)
        else:
            sovits = _export(request, "sovits", verify_model_hashes)
            gpt = _export(request, "gpt", verify_model_hashes)
            if sovits["run"].get("dataset_id") != gpt["run"].get("dataset_id"):
                raise ValueError("模型组合须来自同一已验证的数据修订")
            if sovits["run"].get("source_fingerprint") != gpt["run"].get("source_fingerprint"):
                raise ValueError("模型训练所用GSV源码指纹不一致")
        verified_source = None
        if verify_hashes and local_source is None:
            from .overlay import verify_source
            with span("inference.preflight.source_verification"):
                verified_source = verify_source(source_root)
                _, fingerprint = verified_source
            trained = sovits.get("run", {}).get("source_fingerprint")
            if model_source == "finetuned" and not trained_source_compatible(bundle, fingerprint, trained):
                raise ValueError("当前 GSV 来源无法证明和训练来源兼容。")
        run = sovits.get("run", {})
        previous_root = run.get("request", {}).get("inputs", {}).get("gsv_root") if local_source else None
        from .local_gsv import model_paths
        declared = model_paths(local_source, version) if local_source is not None else {}
        if model_source == "external":
            bert = _require_feature_directory(root, declared.get("bert_path", "GPT_SoVITS/pretrained_models/chinese-roberta-wwm-ext-large"), "BERT", True)
            ssl = _require_feature_directory(root, declared.get("ssl_path", "GPT_SoVITS/pretrained_models/chinese-hubert-base"), "HuBERT")
            base, base_path = None, ""
            dependencies = []
            detected = request["parameters"].get("external_sovits") or {}
            if detected:
                if (detected.get("sovits_identity") != request["parameters"]["external_model_files"]["sovits"]
                        or detected.get("detected_version") != version
                        or detected.get("weight_type") not in ("full", "lora")):
                    raise InferenceInputError("已配置 SoVITS 格式与本次权重或版本不一致，请重新配置。")
                if detected["weight_type"] == "lora":
                    frozen = detected.get("base")
                    if version != "v4" or not local_source or not isinstance(frozen, dict):
                        raise InferenceInputError("外部 LoRA 缺少已核实且与本次 GSV 匹配的 v4 底模。")
                    base = external_v4_base(frozen.get("path"), saved=frozen, detection=detected, profile=local_source)
                    if base != frozen:
                        raise InferenceInputError("外部 LoRA 底模或来源在提交后已变更，请重新配置。")
                    base_path = base["path"]
                    dependencies.append({"role": "sovits_base", "path": base_path, "sha256": base["sha256"]})
        else:
            trained = run["request"]["parameters"]
            bert = _require_feature_directory(root, _active_model_resource(trained.get("bert_path", ""),
                                                                           previous_root, root), "BERT", True)
            ssl = _require_feature_directory(root, _active_model_resource(trained.get("ssl_path", ""),
                                                                          previous_root, root), "HuBERT")
            if model_source == "pretrained":
                base = sovits
            else:
                base_hashes = run.get("base_model_hashes", {}).get("pretrained_g", [])
                if len(base_hashes) != 1:
                    raise ValueError("SoVITS缺少训练底模SHA记录")
                base = base_hashes[0]
            base_path = _require_file(_active_model_resource(base["path"], previous_root, root), "训练底模")
            if not base.get("sha256") or (verify_model_hashes and file_hash(base_path) != base["sha256"]):
                raise ValueError("SoVITS训练底模SHA不一致，不能加载本次LoRA")
            dependencies = [{"role": "sovits_base", "path": base_path, "sha256": base["sha256"]}]
        if version in V5_VERSIONS and model_source == "finetuned":
            official_base = _release_file(root, "GPT_SoVITS/pretrained_models/gsv-v5-pretrained/s2G%s.pth" % version,
                                          verify_model_hashes, local_source=local_source, declared_path=declared.get("pretrained_g"))
            if base["sha256"] != official_base["sha256"]:
                raise ValueError("V5微调底模SHA与当前版本官方底模不匹配")
        dependencies.extend(({"role": "bert", "path": bert}, {"role": "hubert", "path": ssl}))
        dataset_dir = run.get("dataset_dir")
        if dataset_dir:
            manifest_path = contained_path(request["project_path"], Path(dataset_dir) / "manifest.json")
            manifest = read_json(manifest_path, limit=MANIFEST_JSON_BYTES)
            if manifest.get("dataset_id") != run.get("dataset_id"):
                raise ValueError("训练数据修订与清单不匹配")
            for role, field, directory in (("bert", "bert_path", bert), ("hubert", "ssl_path", ssl)):
                frozen_files = manifest.get("model_hashes", {}).get(field, [])
                if not frozen_files:
                    raise ValueError("数据修订缺少%s模型SHA记录" % role)
                frozen_files = [dict(entry, path=_active_model_resource(entry["path"], previous_root, root))
                                for entry in frozen_files]
                for entry in frozen_files:
                    path = Path(entry["path"])
                    try:
                        path.resolve().relative_to(Path(directory))
                    except ValueError:
                        raise ValueError("%s模型路径与训练时不一致" % role)
                    if not path.is_file() or not entry.get("sha256") or (verify_model_hashes and file_hash(path) != entry["sha256"]):
                        raise ValueError("%s模型文件与训练时的SHA不一致：%s" % (role, path))
                next(item for item in dependencies if item["role"] == role)["files"] = copy.deepcopy(frozen_files)
        language_model = _require_file(root / "GPT_SoVITS/pretrained_models/fast_langdetect/lid.176.bin", "语种分段模型")
        dependencies.append({"role": "language_detector", "path": language_model,
                             "sha256": file_hash(language_model) if verify_model_hashes else None})
        if version in V5_VERSIONS:
            vocoder = _release_file(root, "GPT_SoVITS/pretrained_models/gsv-v5-pretrained/vocoder.pth",
                                    verify_model_hashes, local_source=local_source, declared_path=declared.get("vocoder_path"))
            dependencies.append(dict(vocoder, role="vocoder"))
        elif version == "v4":
            vocoder = _require_file(root / "GPT_SoVITS/pretrained_models/gsv-v4-pretrained/vocoder.pth", "v4声码器")
            dependencies.append({"role": "vocoder", "path": vocoder,
                                 "sha256": file_hash(vocoder) if verify_model_hashes else None})
        elif version == "v3" and local_source:
            directory = Path(declared["bigvgan"])
            for name in ("config.json", "bigvgan_generator.pt"):
                path = _require_file(directory / name, "v3 BigVGAN")
                dependencies.append({"role": "vocoder." + name, "path": path})
        if "Pro" in version:
            sv = _require_file(root / "GPT_SoVITS/pretrained_models/sv/pretrained_eres2netv2w24s4ep4.ckpt", "Pro说话人模型")
            dependencies.append({"role": "sv", "path": sv, "sha256": file_hash(sv) if verify_model_hashes else None})
        # Reference files, text and synthesis options are request inputs. A
        # retry containing only an invalid sentence fails here, never pauses
        # as if GPU/model initialization had failed.
        error_category = "input"
        reference = _require_file(request["inputs"]["ref_audio_path"], "参考音频")
        reference_sha = request["inputs"].get("ref_audio_sha256")
        auxiliary = request.get("parameters", {}).get("aux_ref_audio_paths", [])
        frozen_auxiliary = request["inputs"].get("aux_ref_audio_hashes", [])
        verified_auxiliary_sha256 = {}
        for value in auxiliary:
            _require_file(value, "辅助参考音频")
            if verify_hashes and frozen_auxiliary:
                matches = [item for item in frozen_auxiliary if Path(item["path"]).resolve() == Path(value).resolve()]
                digest = None
                if len(matches) == 1:
                    digest = (reference_cache.read(value, matches[0].get("sha256"),
                              lambda: {"sha256": file_hash(value)}, kind="hash")["sha256"]
                              if reference_cache is not None else file_hash(value))
                if digest is None or digest != matches[0].get("sha256"):
                    raise ValueError("辅助参考音频SHA与任务快照不一致")
                verified_auxiliary_sha256[str(value)] = digest
        with span("inference.preflight.reference_decode_and_validation"):
            def read_reference():
                return validate_reference_audio(reference, ffmpeg_path=bundle.ffmpeg,
                    gsv_version=version, expected_sha256=reference_sha if verify_hashes else None,
                    decode=verify_hashes)
            reference_audio = (reference_cache.read(reference, reference_sha, read_reference)
                               if verify_hashes and reference_cache is not None else read_reference())
        reference_card = reference_card_snapshot(request)
        if reference_card and not reference_card.get("deviated", False):
            from .project_relocation import equivalent_project_path
            actual_source = request["inputs"].get("source_ref_audio_path", reference)
            actual_parameters = request.get("parameters", {})
            # A migrated card deliberately retains its historical relative
            # address. Compare through the same verified resolver used by its
            # ownership check; do not rewrite the frozen provenance.
            if (not equivalent_project_path(request["project_path"], actual_source, reference_card["audio_path"])
                    or actual_parameters.get("prompt_text", "") != reference_card["prompt_text"]
                    or normalize_project_language(actual_parameters.get("prompt_lang", "")) != normalize_project_language(reference_card["prompt_lang"])):
                raise InferenceInputError("当前参考设置已偏离卡片，任务来源标记未同步，请重新提交。")
            if verify_hashes and reference_audio["sha256"] != reference_card["audio_sha256"]:
                raise InferenceInputError("参考卡片音频 SHA-256 与冻结任务不一致。")
        parameters = dict(request.get("parameters", {}))
        jobs = inference_jobs(request)
        if not warmup and not any(job["text"].strip() for job in jobs):
            raise ValueError("合成文本不能为空")
        inference_inputs(dict(parameters, text="" if warmup else "预检文本"), reference, version, warmup=warmup)
        items = []
        for job in jobs:
            try:
                job["input"] = inference_inputs(dict(parameters, text=job["text"]), reference, version, warmup=warmup)
                items.append(job["input"])
            except ValueError as exc:
                job["error"] = str(exc)
        if version == "v1" and any(item["text_lang"] not in {"zh", "ja", "en", "all_zh", "all_ja", "auto"}
                                   or item["prompt_lang"] not in {"zh", "ja", "en", "all_zh", "all_ja", "auto"} for item in items):
            raise ValueError("v1不支持该推理语种")
        selection = validate_device_request(request)
        device = "cpu" if selection["mode"] == "cpu" else "cuda:0"
        new_selection = bool(request.get("device_selection") or parameters.get("device_selection"))
        if device == "cpu" and parameters.get("is_half", True) and not new_selection:
            raise ValueError("CPU推理不能使用半精度，请明确选择全精度")
        pair_id = _model_pair_id(sovits, gpt, base, version, request["speaker_id"])
        resolved = {"gsv_root": str(source_root), "shared_root": str(root), "runtime_python": runtime,
                    "backend_bundle_id": bundle.bundle_id, "model_source": model_source,
                    "bert_path": bert, "ssl_path": ssl,
                    "pretrained_g": base_path, "sovits": sovits, "gpt": gpt, "dependencies": dependencies,
                    "reference": reference, "reference_audio": reference_audio, "reference_card": reference_card,
                    "items": items, "jobs": jobs, "pair_id": pair_id,
                    "verified_auxiliary_sha256": verified_auxiliary_sha256,
                    "device": device, "is_half": device != "cpu" and bool(parameters.get("is_half", True)),
                    "device_selection": selection, "verified_source": verified_source}
        resolved.update(ffmpeg=str(bundle.ffmpeg), ffprobe=str(bundle.ffprobe),
                        runtime_profile=request_runtime_identity(request, bundle), local_gsv_source=local_source)
    except (ValueError, OSError, KeyError, TypeError, wave.Error) as exc:
        errors.append(str(exc))
        if isinstance(exc, InferenceInputError):
            error_category = "input"
    return {"ok": not errors, "valid": not errors, "errors": errors, "resolved": resolved,
            "runtime_python": resolved.get("runtime_python", ""), "samples": [],
            "error_category": error_category if errors else ""}


def consume_audio(generator):
    """Consume through StopIteration, including GSV's error-after-zero-yield."""
    import numpy as np
    rate, chunks = None, []
    for current_rate, values in generator:
        array = np.asarray(values)
        if array.ndim != 1 or not array.size or not np.isfinite(array).all():
            raise ValueError("GSV返回空音频、非单声道或非有限数值")
        if rate is not None and int(current_rate) != rate:
            raise ValueError("GSV返回不一致的采样率")
        rate = int(current_rate)
        if not 8000 <= rate <= 192000:
            raise ValueError("GSV返回无效采样率")
        chunks.append(array.copy())
    if not chunks:
        raise ValueError("GSV未返回音频")
    values = np.concatenate(chunks)
    if np.issubdtype(values.dtype, np.floating):
        if float(np.max(np.abs(values))) > 1.01:
            raise ValueError("GSV浮点音频幅度越界")
        values = np.rint(np.clip(values, -1, 1) * 32767).astype(np.int16)
    elif values.dtype != np.int16:
        if np.min(values) < -32768 or np.max(values) > 32767:
            raise ValueError("GSV整数音频幅度越界")
        values = values.astype(np.int16)
    normalized = values.astype(np.float64) / 32768
    peak = float(np.max(np.abs(normalized)))
    rms = float(np.sqrt(np.mean(normalized ** 2)))
    if values.size / rate < .15 or peak < .0003 or rms < .00001:
        raise ValueError("GSV返回全静音或无有效声音（不能登记推理成功）")
    return rate, values, {"frames": int(values.size), "duration_seconds": values.size / rate,
                          "peak": peak, "rms": rms, "finite": True, "non_silent": True}


@timed("inference.synthesize_jobs")
def synthesize_jobs(engine, jobs, output, progress, checkpoint=None, cancelled=None, engine_failed=None,
                    output_name=None):
    """Execute every frozen item, retaining per-item errors and real counts."""
    results = []
    item_results = [dict((key, job[key]) for key in ("item_id", "index", "text")) for job in jobs]
    for row in item_results:
        row["status"] = "pending"
    stats_counts = {"total": len(jobs), "processed": 0, "succeeded": 0, "failed": 0}
    if checkpoint:
        checkpoint(item_results, stats_counts)
    for current_index, job in enumerate(jobs, 1):
        if cancelled and cancelled():
            stats_counts.update(pending=len(jobs) - stats_counts["processed"], cancelled=True)
            if checkpoint:
                checkpoint(item_results, stats_counts)
            break
        item_result = item_results[current_index - 1]
        item = job.get("input")
        progress("synthesis", "生成第 %s／%s 条音频" % (current_index, len(jobs)),
                 **dict(stats_counts, current_item_id=job["item_id"], text=job["text"]))
        try:
            executing_engine = False
            if job.get("error"):
                raise ValueError(job["error"])
            try:
                executing_engine = True
                with span("inference.synthesis.model_run"):
                    rate, values, audio_stats = consume_audio(engine.run(item))
            except Exception as exc:
                if cancelled and cancelled():
                    # An engine failure racing cancellation is still a failure.
                    # Do not start the optional acceleration fallback.
                    raise
                if is_system_inference_error(exc):
                    raise
                if getattr(engine, "native_api", False) or not (item.get("use_cuda_graph") or item.get("use_flash_attention")):
                    raise
                progress("acceleration", "加速推理失败，使用相同模型、设备与文本重试普通推理：%s" % exc,
                         item_id=job["item_id"], fallback="ordinary", reason=str(exc))
                accelerator = getattr(engine, "t2s_accel", None)
                if accelerator is not None:
                    try:
                        accelerator.close()
                    except Exception:
                        pass
                    engine.t2s_accel = None
                item = dict(item, use_cuda_graph=False, use_flash_attention=False)
                with span("inference.synthesis.model_run"):
                    rate, values, audio_stats = consume_audio(engine.run(item))
            executing_engine = False
            if cancelled and cancelled():
                # consume_audio has drained the generator and its finalizer.
                # No bytes for this uncommitted item may reach the audio store.
                stats_counts.update(pending=len(jobs) - stats_counts["processed"], cancelled=True)
                if checkpoint:
                    checkpoint(item_results, stats_counts)
                break
            path = output / (output_name(job) if output_name is not None else
                "item_%03d_%s.wav" % (job["index"], object_hash(job["item_id"])[:10]))
            if path.exists():
                raise ValueError("本条新生成音频已存在，拒绝覆盖：%s" % path)
            temporary = path.with_suffix(".wav.pending")
            progress("saving", "正在保存本条生成音频", current_item_id=job["item_id"])
            try:
                with span("inference.synthesis.wav_write"), io.BytesIO() as buffer:
                    with wave.open(buffer, "wb") as audio:
                        audio.setnchannels(1)
                        audio.setsampwidth(2)
                        audio.setframerate(rate)
                        audio.writeframes(values.astype("<i2", copy=False).tobytes())
                    with buffer.getbuffer() as content, temporary.open("xb") as handle:
                        digest = hashlib.sha256(content).hexdigest()
                        handle.write(content)
                        handle.flush()
                        os.fsync(handle.fileno())
                # 刚落盘的 .wav.pending 正是杀软/索引器最爱短暂握住的形态（WinError 5/32）：
                # 一次瞬时拒绝就会毁掉一条已经生成完成的音频。短暂退避重试，其他错误立即抛出；
                # rename 的语义不变——目标已存在仍然拒绝（上面刚检查过），重试只吞「没发生」。
                retry_on_transient_handle(lambda: os.rename(str(temporary), str(path)))
                from .audio_io import remember_written
                remember_written(path, digest)
            finally:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    # 清理失败不得盖掉上面换入的真实失败：留着半写的 pending 文件即可。
                    pass
            audio_stats.update(path=str(path), sha256=digest, sample_rate=rate,
                         text=item["text"], parameters=item, item_id=job["item_id"], index=job["index"])
            results.append(audio_stats)
            item_result.update(status="succeeded", audio_path=str(path), sha256=audio_stats["sha256"],
                               audio=audio_stats)
            stats_counts["succeeded"] += 1
        except Exception as exc:
            item_result.update(status="failed", error=str(exc), error_type=type(exc).__name__)
            stats_counts["failed"] += 1
            progress("item_error", "第%s条失败：%s" % (job["index"], exc), item=item_result)
            if is_system_inference_error(exc):
                stats_counts.update(pause_reason=str(exc), fatal_error_type=type(exc).__name__)
            if engine_failed and executing_engine:
                engine_failed(exc)
                stats_counts.update(pause_reason=str(exc), fatal_error_type=type(exc).__name__)
        stats_counts["processed"] += 1
        if stats_counts.get("pause_reason"):
            stats_counts["pending"] = len(jobs) - stats_counts["processed"]
        if checkpoint:
            checkpoint(item_results, stats_counts)
        progress("item_completed", "第%s条%s" % (job["index"], "完成" if item_result["status"] == "succeeded" else "失败"),
                 current_index / len(jobs), item=copy.deepcopy(item_result), **stats_counts)
        progress("saving", "已处理%s／%s条，成功%s、失败%s" % (stats_counts["processed"], len(jobs),
                 stats_counts["succeeded"], stats_counts["failed"]), current_index / len(jobs), **stats_counts)
        if stats_counts.get("pause_reason"):
            progress("paused", "批量生成已暂停：%s" % stats_counts["pause_reason"], current_index / len(jobs), **stats_counts)
            break
    return results, item_results, stats_counts


def install_speaker_verification_device_guard(engine, record):
    """Measure Pro's real embedding network and both waveform/feature inputs.

    SV is a wrapper rather than an nn.Module, and forward3 bypasses ordinary
    forward hooks. Guard its existing calls without changing their routing.
    """
    verifier = getattr(engine, "sv_model", None)
    if verifier is None:
        return
    model = getattr(verifier, "embedding_model", None)
    if model is None:
        raise ValueError("说话人特征模型缺少可核对的embedding_model")
    record("inference.sv_model.loaded", model)
    for owner, method_name, label in (
            (verifier, "compute_embedding3", "inference.sv_model.waveform_input"),
            (model, "forward3", "inference.sv_model.feature_input")):
        original = getattr(owner, method_name, None)
        if not callable(original):
            raise ValueError("说话人特征模型缺少已核对方法：" + method_name)
        def measured_call(*args, _method=original, _label=label, **kwargs):
            record(_label, model, (args, kwargs))
            return _method(*args, **kwargs)
        setattr(owner, method_name, measured_call)


@timed("inference.execute")
def execute_inference(spec, engine_session=None, progress_callback=None, cancelled=None, *, validated_inputs=None):
    """Runtime-only synthesis. Publishing model status is the parent's job."""
    request = spec["request"]
    task_root = speaker_path(request["project_path"], request["speaker_id"], "tasks") / request["task_id"]
    result_path = contained_path(task_root, spec["result_path"])
    checkpoint_path = contained_path(task_root, spec.get("checkpoint_path") or result_path.with_name("inference_checkpoint.json"))
    with span("inference.execute.initial_checkpoint"):
        write_json(checkpoint_path, inference_checkpoint(request))
    # Only the resident caller supplies its same-operation preflight result;
    # serialized request/spec fields never authorize skipping this boundary.
    if validated_inputs is None:
        with span("inference.execute.full_preflight"):
            check = preflight_inference(request, verify_hashes=True,
                                        verify_model_hashes=engine_session is None)
        if not check["ok"]:
            message = "\n".join(check["errors"])
            if check.get("error_category") == "input":
                write_json(checkpoint_path, inference_input_failure(request, read_json(checkpoint_path), message))
                raise InferenceInputError(message)
            raise ValueError(message)
        resolved = check["resolved"]
    else:
        resolved = validated_inputs
    device_info = spec.get("resolved_device")
    if device_info is None and os.environ.get("VOICEWT_DEVICE_INFO"):
        device_info = json.loads(os.environ["VOICEWT_DEVICE_INFO"])
    if not device_info:
        raise RuntimeError("推理缺少经过独立运行探测的设备记录；请通过程序任务队列启动")
    if device_info.get("requested") != resolved["device_selection"]:
        raise RuntimeError("推理设备探测记录与冻结请求选择不一致")
    from .devices import execution_environment
    os.environ.pop("_CUDA_VISIBLE_DEVICES", None)
    os.environ.update(execution_environment(device_info))
    resolved["resolved_device"] = device_info
    resolved["device"] = device_info["logical_device"]
    resolved["is_half"] = device_info["mode"] == "cuda" and device_info.get("effective_precision", "float16") == "float16"
    if device_info["mode"] == "cpu":
        for job in resolved["jobs"]:
            if job.get("input"):
                job["input"].update(use_cuda_graph=False, use_flash_attention=False)
    if Path(sys.executable).resolve() != Path(resolved["runtime_python"]).resolve():
        raise RuntimeError("推理实际解释器与冻结GSV后端不一致，拒绝加载模型")
    source_root = Path(resolved["gsv_root"])
    root = Path(resolved.get("shared_root", resolved["gsv_root"]))
    native = resolved.get("local_gsv_source") is not None
    if native and not getattr(engine_session, "native_api", False):
        raise RuntimeError("本地 GSV 推理须由选中环境的 API v2 会话执行。")
    compact = compact_audio.enabled(request["project_path"])
    candidate = bool(request.get("parameters", {}).get("production_candidate_batch"))
    from .project_paths import inference_output_directory
    expected_output = inference_output_directory(request)
    output = contained_path(expected_output, spec["output_dir"])
    if (compact or candidate) and output != expected_output.resolve():
        raise ValueError("紧凑项目生成输出必须使用固定私有缓存目录")
    output.mkdir(parents=True, exist_ok=compact)
    evidence = task_root if compact or candidate else output
    private_work = evidence / "scratch"
    private_work.mkdir(exist_ok=compact or candidate)
    version = request["gsv_version"]
    def progress(stage, message, fraction=None, **data):
        if progress_callback:
            progress_callback(stage, message, fraction, **data)
        else:
            print("VOICEWT_INFER_EVENT " + json.dumps({"stage": stage, "message": message, "progress": fraction,
                  "data": data}, ensure_ascii=False), flush=True)
    progress("model_loading", "加载已验证的GPT与SoVITS模型组合", model_source=resolved["model_source"],
             backend_bundle_id=resolved["backend_bundle_id"])
    progress("reference_snapshot", "本次任务使用已冻结的参考音频、文本与语言；后续编辑不改变此任务",
             source_path=request["inputs"].get("source_ref_audio_path", resolved["reference"]),
             path=resolved["reference"], sha256=resolved["reference_audio"]["sha256"],
             prompt_text=resolved["items"][0]["prompt_text"], prompt_lang=resolved["items"][0]["prompt_lang"],
             reference_card=copy.deepcopy(resolved["reference_card"]))
    metadata = {"pair_id": resolved["pair_id"], "model_source": resolved["model_source"],
                "resolved_device": device_info,
                "backend_bundle_id": resolved["backend_bundle_id"],
                "sovits_export": resolved["sovits"]["path"], "gpt_export": resolved["gpt"]["path"],
                "sovits_sha256": resolved["sovits"]["sha256"], "gpt_sha256": resolved["gpt"]["sha256"],
                "dataset_id": resolved["sovits"].get("run", {}).get("dataset_id"), "dependencies": resolved["dependencies"],
                "reference": {"path": resolved["reference"], "sha256": resolved["reference_audio"]["sha256"],
                              "source_path": request["inputs"].get("source_ref_audio_path", resolved["reference"]),
                              "prompt_text": resolved["items"][0]["prompt_text"],
                              "prompt_lang": resolved["items"][0]["prompt_lang"],
                              "card": copy.deepcopy(resolved["reference_card"])},
                "manifest_path": str(evidence / "generated_manifest.json" if compact else output / "manifest.json")}
    def save_checkpoint(rows, counts):
        for row in rows:
            row.update(project_id=request["project_id"], speaker_id=request["speaker_id"], task_id=request["task_id"],
                       gsv_version=request["gsv_version"], validated=row["status"] == "succeeded",
                       verified_synthesis=row["status"] == "succeeded")
        state = "paused" if counts.get("pause_reason") else "cancelled" if counts.get("cancelled") else "running"
        saved = inference_checkpoint(request, rows, state, counts.get("pause_reason", ""), metadata)
        if counts.get("fatal_error_type"):
            saved["fatal_error_type"] = counts["fatal_error_type"]
        write_json(checkpoint_path, saved)
        write_json(metadata["manifest_path"], saved)
        progress("checkpoint", "已保存逐项生成结果", counts["processed"] / counts["total"], **saved)
    save_checkpoint([dict(job, status="pending") for job in inference_jobs(request)], {"processed": 0, "total": len(resolved["jobs"])})
    from .resident_inference import InferenceEngine
    owns_engine = engine_session is None
    runtime = engine_session or InferenceEngine(spec, private_work)
    try:
        with span("inference.execute.engine_acquire"):
            engine = runtime.acquire(resolved, request, progress)
        module = runtime.module
        device_info["actual_torch_device"] = ("cuda:%s" % runtime.torch.cuda.current_device() if device_info["mode"] == "cuda" else "cpu")
        config_file = Path(engine.configs.configs_path)
        if config_file.is_file():
            (evidence / "tts_infer.yaml").write_bytes(config_file.read_bytes())
        progress("device_verified", "模型已加载到实际选择的计算设备", resolved_device=device_info,
                 requested_is_half=request["parameters"].get("is_half", True), effective_is_half=resolved["is_half"],
                 session_execution=runtime.info())
        def engine_failed(exc):
            runtime.healthy = False
        started = time.monotonic()
        with span("inference.execute.synthesis_and_audio_registration"):
            results, item_results, stats_counts = synthesize_jobs(engine, resolved["jobs"], output, progress,
                checkpoint=save_checkpoint, cancelled=cancelled, engine_failed=engine_failed if not owns_engine else None,
                output_name=(lambda job: compact_audio.generated_filename(request, job["index"])) if compact else None)
        runtime.timings["synthesis_seconds"] = time.monotonic() - started
        session_execution = runtime.info()
    finally:
        runtime.end_request()
    jobs = resolved["jobs"]
    if stats_counts.get("pause_reason"):
        outcome = "paused"
    elif stats_counts.get("cancelled"):
        outcome = "cancelled"
    else:
        outcome = "failed" if not results else "partial" if stats_counts["failed"] else "succeeded"
    all_passed = outcome == "succeeded"
    result = {"schema_version": 1, "checkpoint_protocol": 1, "validated": bool(results), "inference_verified": all_passed,
              "verified_synthesis": all_passed, "audio_path": results[0]["path"] if results else "",
              "outcome": outcome, "items": item_results, "stats": stats_counts,
              "air_context": copy.deepcopy(request.get("parameters", {}).get("air_context", {})),
              "model_source": resolved["model_source"], "backend_bundle_id": resolved["backend_bundle_id"],
              "project_id": request["project_id"], "speaker_id": request["speaker_id"], "task_id": request["task_id"],
              "gsv_version": version, "pair_id": resolved["pair_id"], "outputs": [entry["path"] for entry in results],
              "audios": results, "sovits_export": resolved["sovits"]["path"], "gpt_export": resolved["gpt"]["path"],
              "sovits_sha256": resolved["sovits"]["sha256"], "gpt_sha256": resolved["gpt"]["sha256"],
              "dataset_id": resolved["sovits"].get("run", {}).get("dataset_id"), "dependencies": resolved["dependencies"],
              "reference": {"path": resolved["reference"], "sha256": resolved["reference_audio"]["sha256"],
                            "source_path": request["inputs"].get("source_ref_audio_path", resolved["reference"]),
                            "prompt_text": resolved["items"][0]["prompt_text"],
                            "prompt_lang": resolved["items"][0]["prompt_lang"],
                            "card": copy.deepcopy(resolved["reference_card"])},
              "reference_card": copy.deepcopy(resolved["reference_card"]),
              "device": resolved["device"], "is_half": resolved["is_half"], "resolved_device": device_info,
              "device_evidence_dir": os.environ.get("VOICEWT_DEVICE_EVIDENCE_DIR", ""), "created_at": utc_now(),
              "runtime": {"sys_executable": sys.executable, "sys_prefix": sys.prefix,
                          "source_root": str(source_root), "shared_root": str(root),
                          "tts_module": module.__file__, "backend_bundle_id": resolved["backend_bundle_id"],
                          "source_fingerprint": (resolved["local_gsv_source"]["source_fingerprint"] if native else
                                                 read_json(Path(spec["overlay"]) / "source_manifest.json")["source_fingerprint"])},
              "session_execution": session_execution, "config_path": str(evidence / "tts_infer.yaml"), "quality_review": "仅完成文件和推理检查，未宣称音质良好"}
    if "land_context" in request.get("parameters", {}):
        result["land_context"] = copy.deepcopy(request["parameters"]["land_context"])
    if stats_counts.get("pause_reason"):
        result.update(pause_reason=stats_counts["pause_reason"], fatal_error_type=stats_counts.get("fatal_error_type", ""))
    result["manifest_path"] = metadata["manifest_path"]
    result["outputs"].append(result["manifest_path"])
    with span("inference.execute.final_result_writes"):
        write_json(result["manifest_path"], result)
        write_json(checkpoint_path, result)
        write_json(result_path, result)
    if not results and outcome not in ("paused", "cancelled"):
        raise RuntimeError("全部%s条推理失败，逐条错误已保存到%s" % (len(jobs), result["manifest_path"]))
    print("GSV_INFERENCE_VALIDATED", flush=True)
    return result


@timed("inference.publish_pair")
def publish_pair(request, result):
    """Parent invokes only after cancellation check and real process success."""
    if request.get("parameters", {}).get("production_candidate_batch"):
        return None  # Discardable candidate files cannot serve as model-registration evidence.
    if (not result.get("validated") or not result.get("inference_verified") or not result.get("verified_synthesis", True)
            or result.get("outcome", "succeeded") != "succeeded"
            or result.get("project_id") != request["project_id"] or result.get("speaker_id") != request["speaker_id"]
            or result.get("task_id") != request["task_id"]):
        raise ValueError("不能发布未验证或归属不符的模型组合")
    from .audio_io import file_hash as audio_file_hash
    for audio in result.get("audios", []):
        path = contained_path(request["project_path"], audio["path"])
        if not audio.get("non_silent") or not audio.get("finite") or audio_file_hash(path) != audio["sha256"]:
            raise ValueError("推理产物校验失败，模型不能登记为可使用")
    if not result.get("audios"):
        raise ValueError("没有真实推理音频，不能发布模型组合")
    if request.get("parameters", {}).get("model_source") == "external":
        return None
    index_path = speaker_path(request["project_path"], request["speaker_id"], "models") / "pairs.json"
    index = read_json(index_path) if index_path.is_file() else {"schema_version": 1, "records": []}
    record = {key: result[key] for key in ("pair_id", "project_id", "speaker_id", "gsv_version", "sovits_export",
        "gpt_export", "sovits_sha256", "gpt_sha256", "dataset_id", "dependencies", "reference")}
    record.update(state="usable", status="usable", inference_verified=True, verified_synthesis=True,
                  task_id=request["task_id"], validation_task_id=request["task_id"],
                  audio_path=result.get("audio_path", result["audios"][0]["path"]),
                  validation_outputs=result["outputs"], verified_at=utc_now())
    record.update(model_source=result.get("model_source", "finetuned"),
                  backend_bundle_id=result.get("backend_bundle_id", request.get("backend_bundle_id", "legacy-20250604")))
    # A new validation never erases an earlier successful use of this pair;
    # cancelling/revoking the latest task must leave prior evidence intact.
    index["records"] = [item for item in index.get("records", [])
                        if item.get("task_id", item.get("validation_task_id")) != request["task_id"]]
    index["records"].append(record)
    write_json(index_path, index)
    return record


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--spec", required=True)
    args = parser.parse_args()
    spec = read_json(args.spec)
    from .portable_runtime import isolate_source_imports
    isolate_source_imports(spec["request"]["inputs"].get("local_gsv_source"))
    execute_inference(spec)


if __name__ == "__main__":
    main()
