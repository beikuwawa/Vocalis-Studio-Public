"""合成草稿的默认值、校验与项目内持久化（纯逻辑，无 QWidget 依赖）。

拆分自 `voicepack_ui/audio_workspace.py`（同 `device_preferences` 的分层先例）：
服务进程不得导入 QtWidgets，但 04 推理页需要读写与 Widgets 相同的
`settings/audio_workspace*.json` 权威记录。UI 侧改为从这里重导出，保持既有
import 路径与测试不变；文件格式、CAS 修订与原子写实现与 Widgets 完全一致。
"""

from __future__ import annotations

import copy
import math
import re
from pathlib import Path

from voicepack_backend.annotations import _lock
from voicepack_backend.bundles import V5_VERSIONS
from voicepack_backend.device_preferences import normalize_selection
from voicepack_backend.project_access import ProjectBusyError, project_writer
from voicepack_backend.project_paths import speaker_path
from voicepack_backend.project_relocation import resolve_project_path
from voicepack_backend.storage import contained_path, exclusive_store_lease, read_json, safe_id
from voicepack_backend.ui_i18n import localize_message, tr
from voicepack_backend.project_store import _atomic_json_write
from voicepack_backend.training_drafts import DraftError


_DRAFT_BUSY = "音频制作草稿正由另一个程序改写；本次未保存，请稍后重试。"


class AudioDraftError(DraftError):
    pass


class AudioDraftConflict(AudioDraftError):
    """独占租约不可用：另一个进程正在改写同一份草稿（E2 跨进程写-写）。"""


def synthesis_defaults():
    """Shared ordinary-WAV settings, also used by the project batch workspace."""
    # cpufast 是后端开关而不是合成参数：它随普通 WAV 参数表一起持久化（旧草稿
    # 靠这里的默认值补 False，不需要迁移），但 request_parameters() 会把它剔除，
    # 因此冻结请求里不会出现这个键。
    return {"top_k": 5, "top_p": 1.0, "temperature": 1.0, "repetition_penalty": 1.35,
            "speed_factor": 1.0, "text_split_method": "cut0", "batch_size": 1,
            "batch_threshold": .75, "split_bucket": True, "fragment_interval": .3,
            "parallel_infer": True, "aux_ref_audio_paths": [], "ref_text_free": False,
            "device": "cuda:0", "is_half": True, "cpufast": False}


def validate_synthesis_settings(settings):
    ranges = {"top_p": (0, 1), "temperature": (.1, 2), "repetition_penalty": (0, 2),
              "speed_factor": (.5, 3), "batch_threshold": (0, 1), "fragment_interval": (0, 1)}
    for key, (minimum, maximum) in ranges.items():
        value = settings[key]
        if type(value) not in (int, float) or not math.isfinite(value) or not minimum <= value <= maximum or key == "top_p" and not value:
            raise AudioDraftError(tr('合成草稿参数无效：{value_1}', value_1=key))
    if type(settings["top_k"]) is not int or not 1 <= settings["top_k"] <= 100:
        raise AudioDraftError(tr('Top K须为1～100。'))
    if type(settings["batch_size"]) is not int or not 1 <= settings["batch_size"] <= 200:
        raise AudioDraftError(tr('内部批大小须为1～200。'))
    if settings["text_split_method"] not in {"cut0", "cut1", "cut2", "cut3", "cut4", "cut5"}:
        raise AudioDraftError(tr('文本切分方式无效。'))
    if any(type(settings[key]) is not bool for key in ("split_bucket", "parallel_infer", "ref_text_free", "is_half", "cpufast")):
        raise AudioDraftError(tr('合成草稿开关格式无效。'))
    if not isinstance(settings["aux_ref_audio_paths"], list) or not all(isinstance(value, str) for value in settings["aux_ref_audio_paths"]):
        raise AudioDraftError(tr('辅助参考音频列表格式无效。'))
    if not isinstance(settings["device"], str) or not re.fullmatch(r"(?:cpu|cuda(?::\d+)?)", settings["device"]):
        raise AudioDraftError(tr('请选择有效CUDA显卡或CPU设备。'))
    if "device_selection" in settings:
        normalize_selection(settings["device_selection"])
    selection = settings.get("reference_card_selection", {})
    if not isinstance(selection, dict):
        raise AudioDraftError(tr('参考卡片选择格式无效。'))
    if selection:
        safe_id(selection.get("card_id"), tr('参考卡片 ID'))
        if type(selection.get("card_revision")) is not int or selection["card_revision"] < 1:
            raise AudioDraftError(tr('参考卡片修订无效。'))
    models = settings.get("model_selection", {})
    if not isinstance(models, dict):
        raise AudioDraftError("model_selection must be a version map")
    for version, roles in models.items():
        if not isinstance(version, str) or not isinstance(roles, dict):
            raise AudioDraftError("model_selection version entry is invalid")
        for role, model in roles.items():
            if role not in ("gpt", "sovits") or not isinstance(model, dict):
                raise AudioDraftError("model_selection role entry is invalid")
            if any(not isinstance(model.get(key), str) or not model[key] for key in ("id", "task_id", "path")):
                raise AudioDraftError("model_selection identity is invalid")


def _read_json(path):
    # storage.read_json：有界读取 + 瞬时句柄重试（另一个进程正在原子换入草稿时，
    # 裸 read_text 会瞬时撞上 WinError 5/32；E2 起两个进程会同时读写这份草稿）。
    return read_json(path)


def _portable_reference(project, value):
    try:
        return Path(value).resolve().relative_to(project).as_posix()
    except ValueError:
        return value


class AudioDraftStore:
    def __init__(self, project, project_id, speaker_id):
        self.project, self.project_id, self.speaker_id = Path(project).resolve(), project_id, safe_id(speaker_id)
        self.path = contained_path(self.project, speaker_path(self.project, self.speaker_id, "settings") / "audio_workspace.json")

    def load(self, language="zh"):
        defaults = {**synthesis_defaults(), "sovits_model": "", "gpt_model": "", "ref_audio_path": "", "prompt_text": "",
                    "text": "", "text_lang": language, "prompt_lang": language,
                    "sample_steps": 32, "seed": 42, "speed_factor": 1.0,
                    "device": "cuda:0", "is_half": True}
        if not self.path.exists():
            # The legacy device string is a display default, not a user's GPU choice.
            defaults["device_selection"] = {"mode": "auto"}
            return defaults, 0
        try:
            data = _read_json(self.path)
        except (OSError, ValueError) as exc:
            raise AudioDraftError(tr('音频制作草稿无法读取，原文件未修改：{value_1}', value_1=localize_message(str(exc)))) from exc
        if (not isinstance(data, dict) or data.get("schema_version") != 1 or data.get("project_id") != self.project_id
                or data.get("speaker_id") != self.speaker_id or not isinstance(data.get("settings"), dict)
                or type(data.get("revision")) is not int or data["revision"] < 1):
            raise AudioDraftError(tr('音频制作草稿格式或归属不一致，原文件未修改。'))
        settings = {**defaults, **data["settings"]}
        for key in ("sovits_model", "gpt_model", "ref_audio_path", "prompt_text", "text", "text_lang", "prompt_lang", "device"):
            if not isinstance(settings[key], str):
                raise AudioDraftError(tr('音频制作草稿字段格式无效：{value_1}', value_1=key))
        if (type(settings["sample_steps"]) is not int or settings["sample_steps"] not in (4, 8, 16, 32)
                or type(settings["seed"]) is not int or not -1 <= settings["seed"] <= 4294967295
                or type(settings["is_half"]) is not bool):
            raise AudioDraftError(tr('音频制作草稿的步数或随机种子格式无效。'))
        reference = settings["ref_audio_path"]
        if reference:
            try:
                settings["ref_audio_path"] = str(resolve_project_path(self.project, reference))
            except ValueError as exc:
                raise AudioDraftError(tr('音频制作草稿参考音频路径越界。')) from exc
        validate_synthesis_settings(settings)
        settings["aux_ref_audio_paths"] = [str(resolve_project_path(self.project, value)) for value in settings["aux_ref_audio_paths"]]
        return settings, data["revision"]

    @project_writer('self', 'project')
    def save(self, settings, revision):
        with _lock(self.path):
            try:
                # 草稿是整份「读修订→比较→写回 +1」：只靠进程内 RLock 时另一个进程
                # 会读到同一修订号并写出同样的 +1，静默丢一次更新（E2）。项目租约由
                # 上面的装饰器先拿（与迁移同序），独占文件租约在此覆盖到写完成。
                with exclusive_store_lease(self.path):
                    if self.path.exists():
                        _, current = self.load()
                        if current != revision:
                            raise AudioDraftError(tr('音频制作草稿已在另一窗口更新；请重新打开后保存。'))
                    elif revision:
                        raise AudioDraftError(tr('音频制作草稿已被删除，未覆盖新状态。'))
                    portable = copy.deepcopy(settings)
                    reference = portable.get("ref_audio_path", "")
                    if reference:
                        try:
                            portable["ref_audio_path"] = Path(reference).resolve().relative_to(self.project).as_posix()
                        except ValueError:
                            pass
                    if "aux_ref_audio_paths" in portable:
                        portable["aux_ref_audio_paths"] = [_portable_reference(self.project, value) for value in portable["aux_ref_audio_paths"]]
                    next_revision = revision + 1
                    _atomic_json_write(self.path, {"schema_version": 1, "project_id": self.project_id,
                        "speaker_id": self.speaker_id, "revision": next_revision, "settings": portable})
                    return next_revision
            except ProjectBusyError as exc:
                raise AudioDraftConflict(_DRAFT_BUSY) from exc


def selected_model_paths(project, project_id, speaker_id):
    settings, _revision = AudioDraftStore(project, project_id, speaker_id).load()
    return [str(resolve_project_path(project, model["path"]))
            for roles in settings.get("model_selection", {}).values()
            for model in roles.values()]


class V5AudioDraftStore(AudioDraftStore):
    """Version profiles isolated from the legacy, flat audio draft."""
    def __init__(self, project, project_id, speaker_id):
        super().__init__(project, project_id, speaker_id)
        self.path = self.path.with_name("audio_workspace_v5.json")

    @staticmethod
    def defaults(version, language="all_zh"):
        return {**synthesis_defaults(), "sovits_model": "", "gpt_model": "", "ref_audio_path": "", "prompt_text": "",
            "text": "", "batch_text": "", "batch_enabled": False,
            "text_lang": language, "prompt_lang": language, "sample_steps": 4 if version == "v5turbo" else 32,
            "cfg_rate": 0.0 if version == "v5turbo" else 1.3, "seed": 42,
            "speed_factor": 1.0, "device": "cuda:0", "is_half": True,
            "use_cuda_graph": False, "use_flash_attention": False, "model_source": "pretrained"}

    def load(self, language="all_zh"):
        defaults = {"selected_version": "v5turbo", "profiles": {v: self.defaults(v, language) for v in V5_VERSIONS}}
        if not self.path.exists():
            for profile in defaults["profiles"].values():
                profile["device_selection"] = {"mode": "auto"}
            return defaults, 0
        data = _read_json(self.path)
        if (not isinstance(data, dict) or data.get("schema_version") != 1 or data.get("project_id") != self.project_id
                or data.get("speaker_id") != self.speaker_id or type(data.get("revision")) is not int
                or data["revision"] < 1 or not isinstance(data.get("settings"), dict)):
            raise AudioDraftError(tr('V5 音频草稿格式或归属无效，原文件未修改。'))
        settings = copy.deepcopy(data["settings"])
        if settings.get("selected_version") not in (*V5_VERSIONS, "") or not isinstance(settings.get("profiles"), dict):
            raise AudioDraftError(tr('V5 音频草稿版本无效。'))
        for version in V5_VERSIONS:
            profile = {**self.defaults(version, language), **settings["profiles"].get(version, {})}
            for key in ("sovits_model", "gpt_model", "ref_audio_path", "prompt_text", "text", "batch_text", "text_lang", "prompt_lang", "device"):
                if not isinstance(profile[key], str):
                    raise AudioDraftError(tr('V5 音频草稿字段无效：{value_1}', value_1=key))
            if (profile["model_source"] not in ("pretrained", "finetuned")
                    or type(profile["sample_steps"]) is not int or profile["sample_steps"] not in (4, 8, 16, 32)
                    or type(profile["seed"]) is not int or not -1 <= profile["seed"] <= 4294967295
                    or type(profile["cfg_rate"]) not in (int, float) or not 0 <= profile["cfg_rate"] <= 10
                    or any(type(profile[key]) is not bool for key in ("batch_enabled", "is_half", "use_cuda_graph", "use_flash_attention"))):
                raise AudioDraftError(tr('V5 音频草稿参数无效。'))
            if profile["ref_audio_path"]:
                profile["ref_audio_path"] = str(resolve_project_path(self.project, profile["ref_audio_path"]))
            validate_synthesis_settings(profile)
            profile["aux_ref_audio_paths"] = [str(resolve_project_path(self.project, value)) for value in profile["aux_ref_audio_paths"]]
            settings["profiles"][version] = profile
        return settings, data["revision"]

    def save(self, settings, revision):
        portable = copy.deepcopy(settings)
        for profile in portable["profiles"].values():
            profile["aux_ref_audio_paths"] = [_portable_reference(self.project, value) for value in profile.get("aux_ref_audio_paths", [])]
            if profile.get("ref_audio_path"):
                try:
                    profile["ref_audio_path"] = Path(profile["ref_audio_path"]).resolve().relative_to(self.project).as_posix()
                except ValueError:
                    pass
        return super().save(portable, revision)
