"""Per-project training UI drafts. No GSV code is imported or executed here."""

from __future__ import annotations

from voicepack_backend.project_paths import project_record
import json
import uuid
import copy
from pathlib import Path

from voicepack_ui.project_store import _atomic_json_write
from voicepack_backend.tool_paths import portable_model_paths
from voicepack_backend.version_policy import KNOWN_VERSIONS
from voicepack_backend.training_presets import PRESET_VERSIONS, program_training_defaults


DRAFT_SCHEMA = 1
DRAFT_FILE = "training_workspace.json"
VERSIONS = ("v2ProPlus", "v4")
HISTORICAL_VERSIONS = tuple(version for version in KNOWN_VERSIONS if not version.startswith("v5"))
DEFAULT_VERSION = "v2ProPlus"
V5_VERSIONS = ("v5dev", "v5turbo")
V5_DRAFT_FILE = "training_workspace_v5.json"
GPT_PRECISIONS = ("16-mixed", "bf16-mixed", "32", "32-true")

# Values below mirror this bundle's webui.py defaults, not the lower-level
# s1/s2 config templates which the WebUI overrides before launching training.
GSV_PATHS = {
    "v1": ("GPT_SoVITS/pretrained_models/s2G488k.pth",
           "GPT_SoVITS/pretrained_models/s2D488k.pth",
           "GPT_SoVITS/pretrained_models/s1bert25hz-2kh-longer-epoch=68e-step=50232.ckpt"),
    "v2": ("GPT_SoVITS/pretrained_models/gsv-v2final-pretrained/s2G2333k.pth",
           "GPT_SoVITS/pretrained_models/gsv-v2final-pretrained/s2D2333k.pth",
           "GPT_SoVITS/pretrained_models/gsv-v2final-pretrained/s1bert25hz-5kh-longer-epoch=12-step=369668.ckpt"),
    "v4": ("GPT_SoVITS/pretrained_models/gsv-v4-pretrained/s2Gv4.pth", "",
           "GPT_SoVITS/pretrained_models/s1v3.ckpt"),
    # Historical defaults remain readable; version_policy prevents execution.
    "v3": ("GPT_SoVITS/pretrained_models/s2Gv3.pth", "",
           "GPT_SoVITS/pretrained_models/s1v3.ckpt"),
    "v2Pro": ("GPT_SoVITS/pretrained_models/v2Pro/s2Gv2Pro.pth",
              "GPT_SoVITS/pretrained_models/v2Pro/s2Dv2Pro.pth",
              "GPT_SoVITS/pretrained_models/s1v3.ckpt"),
    "v2ProPlus": ("GPT_SoVITS/pretrained_models/v2Pro/s2Gv2ProPlus.pth",
                  "GPT_SoVITS/pretrained_models/v2Pro/s2Dv2ProPlus.pth",
                  "GPT_SoVITS/pretrained_models/s1v3.ckpt"),
}
BERT_PATH = "GPT_SoVITS/pretrained_models/chinese-roberta-wwm-ext-large"
SSL_PATH = "GPT_SoVITS/pretrained_models/chinese-hubert-base"


class DraftError(ValueError):
    """Draft data could not be loaded or saved without risking its contents."""


class DraftConflict(DraftError):
    """A newer per-speaker input revision must not be overwritten."""


def _validate_gpt_precision(profile: dict) -> None:
    # Missing preserves the historical is_half/template policy, never BF16.
    if "gpt_precision" in profile and profile["gpt_precision"] not in GPT_PRECISIONS:
        raise DraftError("GPT训练精度无效；请选择FP16混合精度、BF16混合精度或FP32。原文件未修改。")


def default_asr(language: str = "ja") -> dict:
    from voicepack_backend.configuration import normalize_project_language
    return {"engine": "faster_whisper", "model_size": "large-v3",
            "language": normalize_project_language(language), "device": "auto",
            "compute_type": "float16", "gpu_index": 0, "profiles": {}}


def portable_asr_settings(settings: dict) -> dict:
    result = portable_model_paths(settings)
    if isinstance(result.get("profiles"), dict):
        result["profiles"] = {engine: portable_model_paths(profile) if isinstance(profile, dict) else copy.deepcopy(profile)
                              for engine, profile in result["profiles"].items()}
    return result


def default_profile(version: str) -> dict:
    if version not in HISTORICAL_VERSIONS:
        raise DraftError(f"不支持的 GSV 版本：{version}")
    g, d, gpt = GSV_PATHS[version]
    lora = version in ("v3", "v4")
    profile = {
        "pretrained_g": g, "pretrained_d": d, "pretrained_gpt": gpt,
        "bert_path": BERT_PATH, "ssl_path": SSL_PATH,
        # Empty means that the future adapter must apply the bundle's
        # GPU/RAM-based batch and device policy; it is not a fake fixed default.
        "gpu_1a": "", "gpu_1b": "", "gpu_1c": "",
        "gpu_sovits": "", "gpu_gpt": "",
        "batch_sovits": None, "batch_gpt": None,
        "sovits_epochs": 2 if lora else 8,
        "sovits_save_every": 1 if lora else 4,
        "sovits_save_latest": True, "sovits_save_weights": True,
        "text_low_lr_rate": 0.4, "lora_rank": 32,
        "gpt_epochs": 15, "gpt_save_every": 5,
        "gpt_save_latest": True, "gpt_save_weights": True,
        "gpt_dpo": False,
    }
    if version in PRESET_VERSIONS:
        profile.update(program_training_defaults(version))
    return profile


def default_v5_profile(version):
    if version not in V5_VERSIONS:
        raise DraftError("不支持的V5版本：" + str(version))
    profile = default_profile("v4")
    profile.update(pretrained_g="GPT_SoVITS/pretrained_models/gsv-v5-pretrained/s2G%s.pth" % version,
                   pretrained_d="", pretrained_gpt="GPT_SoVITS/pretrained_models/s1v3.ckpt")
    profile.update(program_training_defaults(version))
    return profile


def new_training_profile(version, *, settings_store=None, settings_document=None):
    """Freeze current global defaults only when a version profile is created.

    The default_profile functions intentionally remain pure program defaults:
    loaders use them to validate and complete historical records without
    applying a newly changed global preference to existing configurations.
    """
    from voicepack_backend.app_settings import AppSettingsStore, AppSettingsError
    profile = default_v5_profile(version) if version in V5_VERSIONS else default_profile(version)
    if version not in PRESET_VERSIONS:
        return profile  # Retired profiles remain readable, never newly executable.
    settings_store = settings_store or AppSettingsStore()
    try:
        profile.update(settings_store.training_preset(version, settings_document))
    except AppSettingsError as exc:
        raise DraftError(str(exc)) from exc
    return profile


class V5TrainingDraftStore:
    """Side document: legacy selected_version/profiles never receive V5 keys."""
    def __init__(self, project_dir, config, project_id):
        self.project_dir = Path(project_dir)
        self.path = project_record(project_dir, V5_DRAFT_FILE)
        self.config, self.project_id = config, project_id

    def load(self):
        defaults = {"schema_version": 1, "project_id": self.project_id,
            "speakers": {row["id"]: {"selected_version": "", "profiles": {}} for row in self.config["speakers"]}}
        if not self.path.exists():
            return defaults
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if (not isinstance(data, dict) or data.get("schema_version") != 1
                    or data.get("project_id") != self.project_id or not isinstance(data.get("speakers"), dict)):
                raise ValueError("V5草稿格式或项目身份不一致")
            for identifier, initial in defaults["speakers"].items():
                saved = data["speakers"].setdefault(identifier, initial)
                if (not isinstance(saved, dict) or saved.get("selected_version", "") not in ("",) + V5_VERSIONS
                        or not isinstance(saved.get("profiles", {}), dict)):
                    raise ValueError("V5说话人草稿格式无效")
                for version, profile in saved.get("profiles", {}).items():
                    if version not in V5_VERSIONS or not isinstance(profile, dict):
                        raise ValueError("V5版本草稿格式无效")
                    _validate_gpt_precision(profile)
                    for key, initial in default_v5_profile(version).items():
                        value = profile.get(key, initial)
                        valid = (isinstance(value, str) if isinstance(initial, str) else
                                 type(value) is bool if type(initial) is bool else
                                 value is None or type(value) is int if initial is None else
                                 type(value) in (int, float) if isinstance(initial, float) else type(value) is int)
                        if not valid:
                            raise ValueError("V5草稿字段格式无效：" + key)
                    saved["profiles"][version] = portable_model_paths(profile)
            from voicepack_backend.project_relocation import training_draft_view
            return training_draft_view(self.project_dir, data)
        except (OSError, ValueError, TypeError) as exc:
            raise DraftError("V5草稿无法读取，原文件未修改：" + str(exc)) from exc

    def merge_save(self, edited, baseline):
        from voicepack_backend.annotations import _lock
        with _lock(self.path):
            latest = self.load()
            for identifier, speaker in edited["speakers"].items():
                for key, value in speaker.items():
                    previous = baseline["speakers"][identifier].get(key)
                    if value == previous:
                        continue
                    current = latest["speakers"][identifier].get(key)
                    if current != previous:
                        raise DraftConflict("V5草稿已在另一窗口更新，未覆盖新状态")
                    latest["speakers"][identifier][key] = copy.deepcopy(value)
            for speaker in latest["speakers"].values():
                for profile in speaker["profiles"].values():
                    _validate_gpt_precision(profile)
                speaker["profiles"] = {version: portable_model_paths(profile) for version, profile in speaker["profiles"].items()}
            _atomic_json_write(self.path, latest)
            return latest


def new_document(config: dict) -> dict:
    return {
        "schema_version": DRAFT_SCHEMA,
        "project_id": config.get("project_id") or uuid.uuid5(uuid.NAMESPACE_URL,
            "VocalisStudio/draft/" + json.dumps({key: config.get(key) for key in
                ("created_at", "category", "name", "speakers")}, sort_keys=True)).hex,
        "speakers": {
            speaker["id"]: {
                "audio_dir": "", "list_path": "", "annotation_ready": False,
                "experiment_name": speaker["name"],
                "selected_version": config.get("model_training_version") or config.get("gsv_version") or DEFAULT_VERSION,
                "profiles": {},
                "input_revision": 0, "annotation_revision": "", "annotation_state": "none",
                "asr": default_asr(config.get("language", "ja")),
                "asr_task_id": "", "asr_candidate_revision": "", "asr_stats": {},
                "asr_metadata_path": "",
            }
            for speaker in config["speakers"]
        },
    }


class TrainingDraftStore:
    def __init__(self, project_dir: Path, config: dict) -> None:
        self.project_dir = Path(project_dir)
        self.config = config
        self.path = project_record(self.project_dir, DRAFT_FILE)

    def load(self) -> dict:
        if not self.path.exists():
            return new_document(self.config)
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                document = json.load(handle)
        except (OSError, ValueError) as exc:
            raise DraftError(f"无法读取训练草稿：{exc}") from exc
        if (not isinstance(document, dict) or document.get("schema_version") != DRAFT_SCHEMA
                or not isinstance(document.get("project_id"), str)
                or not document["project_id"]
                or not isinstance(document.get("speakers"), dict)):
            raise DraftError("训练草稿格式不受支持；原文件未被修改。")
        if self.config.get("project_id") and document["project_id"] != self.config["project_id"]:
            raise DraftError("训练草稿与项目描述 ID 不一致；未覆盖任何记录。")
        for speaker in self.config["speakers"]:
            speaker_id = speaker["id"]
            defaults = new_document(dict(self.config, speakers=[speaker]))["speakers"][speaker_id]
            saved = document["speakers"].setdefault(speaker_id, {})
            if not isinstance(saved, dict) or not isinstance(saved.get("profiles", {}), dict):
                raise DraftError("说话人训练草稿无效；原文件未被修改。")
            saved.setdefault("profiles", {})
            saved.setdefault("selected_version", document.get("selected_version") or defaults["selected_version"])
            saved.setdefault("audio_dir", "")
            saved.setdefault("list_path", "")
            saved.setdefault("annotation_ready", False)
            saved.setdefault("experiment_name", speaker["name"])
            for key, value in defaults.items():
                saved.setdefault(key, copy.deepcopy(value))
            if type(saved["input_revision"]) is not int or saved["input_revision"] < 0 or not isinstance(saved["asr"], dict):
                raise DraftError("说话人标注修订或ASR草稿无效；原文件未被修改。")
            saved["asr"] = portable_asr_settings(saved["asr"])
            if saved["selected_version"] not in HISTORICAL_VERSIONS:
                raise DraftError("草稿包含不支持的 GSV 版本；原文件未被修改。")
            if (any(not isinstance(saved[key], str) for key in ("audio_dir", "list_path", "experiment_name"))
                    or not isinstance(saved["annotation_ready"], bool)):
                raise DraftError("说话人输入草稿无效；原文件未被修改。")
            for version, profile in saved["profiles"].items():
                if version not in HISTORICAL_VERSIONS or not isinstance(profile, dict):
                    raise DraftError("版本参数草稿无效；原文件未被修改。")
                _validate_gpt_precision(profile)
                defaults = default_profile(version)
                # Profiles keep portable model refs; audio/annotation inputs
                # and custom models outside known tool roots stay untouched.
                saved["profiles"][version] = profile = portable_model_paths(profile)
                for key, value in profile.items():
                    if key not in defaults:
                        continue  # Preserve fields added by a compatible newer UI.
                    initial = defaults[key]
                    if isinstance(initial, str):
                        valid = isinstance(value, str)
                    elif isinstance(initial, bool):
                        valid = isinstance(value, bool)
                    elif initial is None:
                        valid = value is None or type(value) is int
                    elif isinstance(initial, float):
                        valid = type(value) in (int, float)
                    else:
                        valid = type(value) is int
                    if not valid:
                        raise DraftError(f"版本参数 {key} 无效；原文件未被修改。")
        from voicepack_backend.project_relocation import training_draft_view
        return training_draft_view(self.project_dir, document)

    def save(self, document: dict) -> None:
        try:
            portable = copy.deepcopy(document)
            for speaker in portable.get("speakers", {}).values():
                for profile in speaker.get("profiles", {}).values():
                    _validate_gpt_precision(profile)
                speaker["profiles"] = {version: portable_model_paths(profile)
                                       for version, profile in speaker.get("profiles", {}).items()}
                if isinstance(speaker.get("asr"), dict):
                    speaker["asr"] = portable_asr_settings(speaker["asr"])
            _atomic_json_write(self.path, portable)
        except OSError as exc:
            raise DraftError(f"保存训练草稿失败：{exc}") from exc

    def patch_speaker(self, speaker_id: str, patch: dict, expected_input_revision: int | None = None) -> dict:
        from voicepack_backend.annotations import _lock
        with _lock(self.path):
            document = self.load()
            if speaker_id not in document["speakers"]:
                raise DraftError("目标说话人不属于当前项目")
            saved = document["speakers"][speaker_id]
            if expected_input_revision is not None and saved["input_revision"] != expected_input_revision:
                raise DraftConflict("说话人输入已更新，未覆盖新草稿")
            updated = copy.deepcopy(saved)
            updated.update(copy.deepcopy(patch))
            if any(saved.get(key) != updated.get(key) for key in ("audio_dir", "list_path", "annotation_revision")):
                updated["input_revision"] = saved["input_revision"] + 1
            else:
                updated["input_revision"] = saved["input_revision"]
            document["speakers"][speaker_id] = updated
            self.save(document)
            return document

    def merge_save(self, document: dict, baseline: dict) -> dict:
        """Apply only UI edits since baseline to the latest persisted document."""
        from voicepack_backend.annotations import _lock

        def changes(previous, edited):
            result = {}
            for key, value in edited.items():
                if key == "input_revision":
                    continue
                old = previous.get(key)
                if isinstance(old, dict) and isinstance(value, dict):
                    nested = changes(old, value)
                    if nested:
                        result[key] = nested
                elif old != value:
                    result[key] = copy.deepcopy(value)
            return result

        def merge(target, patch):
            for key, value in patch.items():
                if isinstance(value, dict) and isinstance(target.get(key), dict):
                    merge(target[key], value)
                else:
                    target[key] = copy.deepcopy(value)

        with _lock(self.path):
            latest = self.load() if self.path.exists() else copy.deepcopy(document)
            if latest["project_id"] != document["project_id"] or baseline["project_id"] != document["project_id"]:
                raise DraftConflict("项目草稿身份已改变；未覆盖原文件")
            for speaker_id, edited in document["speakers"].items():
                old = baseline["speakers"].get(speaker_id, {})
                patch = changes(old, edited)
                if not patch:
                    continue
                target = latest["speakers"][speaker_id]
                input_keys = {"audio_dir", "list_path", "annotation_revision"}
                if input_keys.intersection(patch) and target["input_revision"] != old.get("input_revision", 0):
                    raise DraftConflict("当前说话人的标注输入已在另一处更新；请重新加载后保存")
                before = {key: target.get(key) for key in input_keys}
                merge(target, patch)
                if any(target.get(key) != value for key, value in before.items()):
                    target["input_revision"] += 1
            self.save(latest)
            return latest


def inspect_list(list_path: str, audio_dir: str) -> tuple[bool, str]:
    """Cheap, read-only structural check; never claims GSV training validity."""
    if not list_path:
        return False, "请选择 .list 标注文件。"
    source, directory = Path(list_path), Path(audio_dir) if audio_dir else None
    if (source.suffix.lower() != ".list" or not source.is_file()
            or directory is not None and not directory.is_dir()):
        return False, "标注文件或音频目录不存在，或标注文件不是 .list。"
    count = 0
    try:
        with source.open("r", encoding="utf-8-sig") as handle:
            for line_number, raw in enumerate(handle, start=1):
                line = raw.rstrip("\r\n")
                if not line:
                    continue
                fields = line.split("|")
                if len(fields) != 4 or not all(fields):
                    return False, f"第 {line_number} 行不是音频|说话人|语种|文本四列。"
                if fields[2] not in {"ZH", "zh", "JP", "jp", "JA", "ja", "EN", "en", "En", "KO", "ko", "Ko", "yue", "YUE", "Yue"}:
                    return False, f"第 {line_number} 行语种不在本地 1A 脚本支持列表中。"
                target = directory / Path(fields[0]).name if directory is not None else Path(fields[0])
                if not target.is_file():
                    return False, f"第 {line_number} 行所指音频不存在；未选音频目录时 .list 须使用绝对路径。"
                count += 1
    except (OSError, UnicodeError) as exc:
        return False, f"无法读取 .list：{exc}"
    if not count:
        return False, ".list 中没有标注行。"
    return True, f"初检通过：{count} 条标注与音频路径存在；尚未经过 GSV 验证。"
