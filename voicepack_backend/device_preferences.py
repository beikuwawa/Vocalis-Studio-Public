"""Project-speaker device preference storage: pure logic, no PySide imports.

拆分自 voicepack_ui/device_preferences.py（M2 第二步：服务进程禁 QtWidgets，
见 docs/frontend_m2_training.md §2）。UI 侧模块改为从这里重导出并只保留
QApplication 信号中枢；本仓纪律「第三方/自研、Qt 与非 Qt 分层」同款。
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

from voicepack_backend.project_access import ProjectBusyError, project_writer
from voicepack_backend.project_paths import project_record, speaker_path
from voicepack_backend.storage import contained_path, exclusive_store_lease, read_json, safe_id
# voicepack_backend.project_store 只有 QtCore 依赖（QStandardPaths），服务可导入；
# _atomic_json_write 与 UI 模块共用同一原子写实现，不另造一份。
from voicepack_backend.project_store import _atomic_json_write


DEFAULT_SELECTION = {"mode": "auto", "device_id": None, "cuda_index": None, "inventory_fingerprint": None}
GPU_FIELDS = ("gpu_1a", "gpu_1b", "gpu_1c", "gpu_sovits", "gpu_gpt")


class DevicePreferenceError(ValueError):
    """设备偏好写入失败；继承 ValueError 以兼容既有 UI 调用方的捕获口径。"""


class DevicePreferenceConflict(DevicePreferenceError):
    """CAS 冲突：公共设备偏好已在别处更新。"""


class DevicePreferenceInvalid(DevicePreferenceError):
    """选择内容或存储身份不符合约束。"""


def normalize_selection(value):
    if not isinstance(value, dict) or value.get("mode") not in {"auto", "cuda", "cpu"}:
        raise ValueError('设备选择格式无效。')
    mode = value["mode"]
    identifier, index = value.get("device_id"), value.get("cuda_index")
    fingerprint = value.get("inventory_fingerprint")
    if fingerprint is not None and not isinstance(fingerprint, str):
        raise ValueError('设备检测身份无效。')
    if mode != "cuda":
        return {"mode": mode, "device_id": None, "cuda_index": None,
                "inventory_fingerprint": value.get("inventory_fingerprint")}
    if identifier is not None and (not isinstance(identifier, str) or not identifier.strip()):
        raise ValueError('CUDA设备身份无效。')
    if index is not None and (type(index) is not int or index < 0):
        raise ValueError('CUDA设备编号无效。')
    return {"mode": mode, "device_id": identifier, "cuda_index": index, "inventory_fingerprint": fingerprint}


def legacy_device_candidates(project, speaker_id):
    """Read only saved manual choices, retaining each original field for diagnosis."""
    root = Path(project).resolve()
    speaker = safe_id(speaker_id)
    rows = []
    paths = (project_record(root, "training_workspace.json"), project_record(root, "training_workspace_v5.json"),
             speaker_path(root, speaker, "settings") / "audio_workspace.json",
             speaker_path(root, speaker, "settings") / "audio_workspace_v5.json")
    for path in paths:
        if not path.is_file():
            continue
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            if path.name.startswith("training_workspace"):
                settings = document.get("speakers", {}).get(speaker, {})
                profiles = settings.get("profiles", {})
                for version, profile in profiles.items():
                    for field in GPU_FIELDS:
                        value = profile.get(field, "")
                        if isinstance(value, str) and value.strip():
                            rows.append({"source": path.name + "/" + version + "/" + field, "value": value.strip()})
            else:
                settings = document.get("settings", {})
                profiles = settings.get("profiles", {"saved": settings})
                for version, profile in profiles.items():
                    if isinstance(profile, dict) and isinstance(profile.get("device"), str):
                        if (profile.get("device_selection") or {}).get("mode") == "auto":
                            continue
                        rows.append({"source": path.name + "/" + version + "/device", "value": profile["device"]})
        except (OSError, ValueError, AttributeError, TypeError) as exc:
            rows.append({"source": path.name, "value": '无法读取：{value0}' .format(value0=(str(exc)))})
    return rows


def migration_state(candidates):
    choices = set()
    invalid = False
    for row in candidates:
        value = str(row.get("value", "")).strip().lower()
        if not value or value == "auto":
            continue
        if value == "cpu":
            choices.add(("cpu", None))
        elif value == "cuda":
            choices.add(("cuda", 0))
        elif re.fullmatch(r"(?:cuda:)?\d+", value):
            choices.add(("cuda", int(value.removeprefix("cuda:"))))
        else:
            invalid = True
    note = "；".join(str(row["source"]) + "=" + str(row["value"]) for row in candidates)
    if invalid or len(choices) > 1:
        return copy.deepcopy(DEFAULT_SELECTION), True, '旧设备设置存在冲突或多卡配置，请明确选择设备。\n{value0}' .format(value0=(note))
    if choices:
        mode, index = next(iter(choices))
        return {"mode": mode, "device_id": None, "cuda_index": index, "inventory_fingerprint": None}, False, '旧单设备设置待映射并保存；原字段保持原值。\n{value0}' .format(value0=(note))
    return copy.deepcopy(DEFAULT_SELECTION), False, '默认Auto；检测可用CUDA后使用GPU，无可用CUDA时明确使用CPU FP32。'


class DevicePreferencesStore:
    def __init__(self, project, project_id, speaker_id):
        self.project = Path(project).resolve()
        self.project_id, self.speaker_id = project_id, safe_id(speaker_id)
        self.path = contained_path(self.project, speaker_path(self.project, self.speaker_id, "settings") / "device_preferences.json")

    def load(self, candidates=None):
        if not self.path.exists():
            selection, confirmation, note = migration_state(
                legacy_device_candidates(self.project, self.speaker_id) if candidates is None else candidates)
            return {"selection": selection, "revision": 0, "requires_confirmation": confirmation,
                    "migration_note": note}
        # 走 storage.read_json：另一个程序实例正在原子换入这份文件时，裸 read_text 会
        # 瞬时撞上 WinError 5/32（E2 起这份记录真的会被两个进程同时读写）。
        data = read_json(self.path)
        if (not isinstance(data, dict) or data.get("schema_version") != 1
                or data.get("project_id") != self.project_id or data.get("speaker_id") != self.speaker_id
                or type(data.get("revision")) is not int or data["revision"] < 1):
            raise ValueError('公共设备偏好的格式或归属无效，未修改原文件。')
        return {"selection": normalize_selection(data["selection"]), "revision": data["revision"],
                "requires_confirmation": False, "migration_note": '已读取当前说话人的公共设备偏好。'}

    @project_writer('self', 'project')
    def save(self, selection, revision):
        from voicepack_backend.annotations import _lock
        try:
            selection = normalize_selection(selection)
        except ValueError as exc:
            raise DevicePreferenceInvalid(str(exc)) from exc
        if selection["mode"] == "cuda" and not selection["device_id"]:
            raise DevicePreferenceInvalid('CUDA设备尚未完成身份检测，请重新检测并选择真实显卡。')
        with _lock(self.path):
            try:
                # 跨进程独占租约盖住「读修订→比较→写回 +1」（E2）：只靠进程内 RLock 时
                # 两进程都能通过 CAS 并写出同一个修订号，后写者静默覆盖前者。项目租约由
                # 装饰器先取（与迁移同序），这里才取文件租约；拿不到立即报冲突不自旋。
                with exclusive_store_lease(self.path):
                    current = self.load() if self.path.exists() else {"revision": 0}
                    if current["revision"] != revision:
                        raise DevicePreferenceConflict('公共设备偏好已在另一页面更新，请同步后重新选择。')
                    next_revision = revision + 1
                    _atomic_json_write(self.path, {"schema_version": 1, "project_id": self.project_id,
                        "speaker_id": self.speaker_id, "revision": next_revision, "selection": selection})
                    return next_revision
            except ProjectBusyError as exc:
                raise DevicePreferenceConflict(
                    '公共设备偏好正由另一个程序改写；本次未保存，请稍后重试。') from exc
