"""Read the saved speaker in its own project without changing the current project."""

from functools import lru_cache
from pathlib import Path

from .external_weights import file_identity, inspect_external_sovits
from .inference import (
    _export, external_model_configuration, inspect_external_binding, list_pairs,
    trained_pair_from_exports, validate_external_model_paths,
)
from .project_paths import project_identity, project_record, read_project_descriptor, speaker_path
from .project_relocation import resolve_project_path
from .reference_cards import ReferenceCardStore
from .storage import file_hash, read_json
from .synthesis_draft import AudioDraftStore, V5AudioDraftStore, V5_VERSIONS


def _version(root, project_id, speaker):
    if speaker.get("model_training_version"):
        return speaker["model_training_version"]
    for name in ("training_workspace_v5.json", "training_workspace.json"):
        path = project_record(root, name)
        if path.is_file():
            document = read_json(path)
            if document.get("project_id") != project_id:
                raise ValueError("训练设置不属于来源项目。")
            version = document.get("speakers", {}).get(speaker["id"], {}).get("selected_version")
            if not version and name == "training_workspace.json":
                version = document.get("selected_version")
            if version:
                return version
    return ""


@lru_cache(maxsize=32)
def _published_digest(path, identity):
    # Old publication receipts identify the destination but do not pin its file identity.
    digest = file_hash(path)
    if file_identity(path) != identity:
        raise ValueError("GSV 另存权重在核对期间发生了变化。")
    return digest


def _published_path(root, speaker_id, export, version, role):
    source = Path(export["path"])
    state_file = speaker_path(root, speaker_id, "tasks") / export["record"]["task_id"] / "state.json"
    if not state_file.is_file():
        return source
    state = read_json(state_file)
    profile = state.get("request", {}).get("inputs", {}).get("local_gsv_source", {})
    directory = profile.get("weight_directories", {}).get(version, {}).get(role)
    if not directory or not profile.get("root"):
        return source
    directory = Path(directory).resolve()
    if Path(profile["root"]).resolve() not in directory.parents:
        return source
    for origin, receipt in state.get("result_data", {}).get("gsv_weight_copies", {}).items():
        if not receipt.get("path") or resolve_project_path(root, origin) != source:
            continue
        try:
            target = Path(receipt["path"]).resolve()
            if target.parent == directory and target.suffix.lower() == source.suffix.lower() and target.is_file():
                if _published_digest(target, file_identity(target)) == export["sha256"]:
                    return target
        except (ValueError, OSError):
            pass  # The validated project export remains authoritative.
    return source


def _check_catalogue_binding(version, paths, saved, training_base=None):
    """Check only saved evidence and current file identity while listing many speakers."""
    current = validate_external_model_paths(paths["gpt_path"], paths["sovits_path"])
    if saved.get("file_identities") and saved["file_identities"] != current["file_identities"]:
        raise ValueError("已保存的模型文件发生了变化。")
    detection = saved.get("external_sovits") or inspect_external_sovits(current["sovits_path"], version=version)
    if detection.get("detected_version") != version or detection.get("weight_type") not in ("lora", "full"):
        raise ValueError("已保存的 SoVITS 权重与版本不匹配。")
    if detection.get("weight_type") == "lora":
        if training_base:
            base = Path(training_base["path"]).stat()
            if (base.st_size, base.st_mtime_ns) != (training_base["size"], training_base["mtime_ns"]):
                raise ValueError("来源 LoRA 的训练底模已变更。")
        else:
            base = detection.get("base") or {}
            if not base.get("path") or list(file_identity(base["path"])) != base.get("file_identity"):
                raise ValueError("已保存的 LoRA 底模缺失或已变更。")


def _saved_pair(root, project_id, speaker, version, settings, use_copies, catalogue):
    saved = settings.get("external_models", {}).get(version)
    if catalogue and saved is not None:
        _check_catalogue_binding(version, saved, saved)
        return None  # Catalogue rows never expose, persist, or run a binding.
    external = external_model_configuration(settings, version, speaker["name"])
    if external["configured"]:
        if not external.get("ready"):
            raise ValueError(external["error_detail"] or "来源模型配置不可用。")
        return {key: external[key] for key in ("gpt_path", "sovits_path", "file_identities", "external_sovits")}

    speaker_id = speaker["id"]
    selected = settings.get("model_selection", {}).get(version, {})
    verified = {}
    if not all(selected.get(role) for role in ("gpt", "sovits")):
        # A finished training job alone does not select its newly exported weights.
        pairs = [pair for pair in list_pairs(root, speaker_id)
                 if pair.get("status") == "usable" and pair.get("verified_synthesis") is True
                 and pair.get("model_source") != "external"
                 and pair.get("gsv_version") == version and pair.get("project_id") == project_id
                 and pair.get("speaker_id") == speaker_id]
        if pairs:
            verified = max(pairs, key=lambda pair: pair.get("verified_at") or pair.get("created_at") or "")
    exports = {}
    for role in ("gpt", "sovits"):
        selection = selected.get(role) or {}
        path = selection.get("path") or verified.get(role + "_export")
        if not path:
            raise ValueError("来源说话人尚未保存可复用的 GPT 和 SoVITS 模型组合。")
        request = {"project_path": str(root), "project_id": project_id, "speaker_id": speaker_id,
                   "gsv_version": version, "inputs": {role + "_export": path}}
        export = _export(request, role, False)
        relative = Path(export["path"]).relative_to(root).as_posix()
        if selection and selection.get("id") != export["record"]["task_id"] + ":" + relative:
            raise ValueError("来源保存的模型选择和训练记录不一致。")
        exports[role] = export
    trained_pair_from_exports(exports, version, speaker_id)
    base = exports["sovits"]["run"]["base_model_hashes"]["pretrained_g"][0]
    if catalogue:
        _check_catalogue_binding(version, {role + "_path": row["path"] for role, row in exports.items()},
                                 {}, training_base=base)
        return None
    paths = {role: _published_path(root, speaker_id, export, version, role) if use_copies else export["path"]
             for role, export in exports.items()}
    pair = validate_external_model_paths(str(paths["gpt"]), str(paths["sovits"]))
    inspected = inspect_external_binding(pair["sovits_path"], version, speaker_name=speaker["name"],
                                         base_path=base.get("path", ""), for_save=True)
    if not inspected["ready"]:
        raise ValueError(inspected["error_detail"])
    pair["external_sovits"] = inspected["external_sovits"]
    if (pair["external_sovits"].get("weight_type") == "lora"
            and pair["external_sovits"]["base"]["sha256"] != base["sha256"]):
        raise ValueError("来源 LoRA 的底模与训练记录不一致。")
    return pair


def read_source(project_path, project_id, speaker_id, *, include_cards=True, config=None,
                use_copies=True, catalogue=False):
    root = Path(project_path).resolve()
    config = config if config is not None else read_project_descriptor(root)
    if not project_id or (config.get("project_id") or project_identity(root, config)) != project_id:
        raise ValueError("来源项目身份已改变。")
    speaker = next((row for row in config.get("speakers", []) if row.get("id") == speaker_id), None)
    if not speaker or config.get("workflow") == "tools":
        raise ValueError("来源项目中找不到所选说话人。")
    result = {"project_id": project_id, "path": str(root), "speaker_id": speaker_id,
              "name": speaker["name"], "version": "", "model_configured": False,
              "pair": None, "model_error": "", "cards": [], "card_count": 0,
              "selected_card_id": "", "card_error": ""}
    settings = {}
    try:
        result["version"] = version = _version(root, project_id, speaker)
        settings, _ = AudioDraftStore(root, project_id, speaker_id).load()
        if not version:
            raise ValueError("来源说话人尚未设置 GSV 版本。")
        result["pair"] = _saved_pair(root, project_id, speaker, version, settings, use_copies, catalogue)
        result["model_configured"] = True
    except (OSError, ValueError, KeyError, TypeError) as exc:
        result["model_error"] = str(exc)
    if include_cards:
        try:
            store = ReferenceCardStore(root, project_id, speaker_id)
            version = result["version"]
            if version in V5_VERSIONS:
                profiles, _ = V5AudioDraftStore(root, project_id, speaker_id).load()
                settings = profiles["profiles"][version]
            selected = (settings.get("reference_card_selection") or {}).get("card_id", "")
            for card in store.load()["cards"]:
                try:
                    store.resolve_audio(card, verify_hash=False)
                except (OSError, ValueError):
                    continue
                result["cards"].append({"id": card["id"], "name": card["name"]})
                if card["id"] == selected:
                    result["selected_card_id"] = selected
            result["card_count"] = len(result["cards"])
            if selected and not result["selected_card_id"]:
                result["card_error"] = "来源当前参考卡或音频缺失，可另选一张或不带入。"
        except (OSError, ValueError, TypeError, KeyError) as exc:
            result["card_error"] = str(exc)
    return result
