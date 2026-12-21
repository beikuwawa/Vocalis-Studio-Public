"""共享 ASR 模型设置（路径与档位）的纯逻辑实现。

拆分自 `voicepack_ui/asr_controls.py`（同 `device_preferences` 的分层先例）：
服务进程不得导入 QtWidgets，但 01 页需要读写与 Widgets 完全相同的
`user_data/asr_models.json`。UI 侧从这里重导出，既有 import 路径保持不变；
文件格式、原子写与路径迁移规则与 Widgets 一致。
"""

from __future__ import annotations

import ast
import copy
import json
import os
from pathlib import Path

from voicepack_backend.tool_paths import get_tool_paths, managed_relative, resolve_tool_reference
from voicepack_backend.project_store import _atomic_json_write


def gsv_root() -> Path:
    return get_tool_paths().gsv_root


def shared_settings_path() -> Path:
    override = os.environ.get("VOICEWT_ASR_SETTINGS")
    if override:
        return Path(override)
    from voicepack_backend.application_paths import get_app_paths
    return get_app_paths().data_dir / "asr_models.json"


def _models_read_path() -> Path:
    path = shared_settings_path()
    if not path.exists() and not os.environ.get("VOICEWT_ASR_SETTINGS"):
        from PySide6.QtCore import QStandardPaths
        from voicepack_backend.application_paths import get_app_paths
        if path.resolve() != (get_app_paths().data_dir / "asr_models.json").resolve():
            return path  # Explicit/injected storage never reads real-user AppData.
        old_directory = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.AppConfigLocation)
        if old_directory:
            legacy = Path(old_directory) / "asr_models.json"
            if legacy.resolve() != path.resolve() and legacy.is_file():
                return legacy
    return path


def migrate_model_settings(data: dict) -> dict:
    """Convert confirmed managed roots, retaining custom paths and other fields."""
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ValueError('共享ASR模型配置格式不受支持，原文件未修改。')
    if not isinstance(data.get("whisper_overrides", {}), dict):
        raise ValueError('共享Whisper路径配置无效。')
    result = copy.deepcopy(data)
    for key in ("models_root", "funasr_path", "vad_path", "punc_path"):
        if key in result:
            if not isinstance(result[key], str):
                raise ValueError('共享ASR模型路径必须为字符串：{value0}'.format(value0=key))
            result[key] = managed_relative(result[key])
    overrides = result.setdefault("whisper_overrides", {})
    for size, value in overrides.items():
        if not isinstance(value, str):
            raise ValueError('共享Whisper路径必须为字符串：{value0}'.format(value0=str(size)))
        overrides[size] = managed_relative(value)
    return result


def load_models(path: Path | None = None) -> dict:
    path = path or _models_read_path()
    if not path.exists():
        return {"schema_version": 1, "models_root": "tools/asr/models",
                "whisper_overrides": {}, "funasr_path": "", "vad_path": "", "punc_path": ""}
    data = json.loads(path.read_text(encoding="utf-8"))
    return migrate_model_settings(data)


def save_models(data: dict, path: Path | None = None) -> dict:
    migrated = migrate_model_settings(data)
    _atomic_json_write(path or shared_settings_path(), migrated)
    return migrated


_sizes_cache: list | None = None


def local_sizes() -> list[str]:
    """Read the bundle's constant list, without importing its config module."""
    global _sizes_cache
    if _sizes_cache is not None:
        return list(_sizes_cache)
    source = gsv_root() / "tools/asr/config.py"
    sizes: list | None = None
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name)
                    and target.id == "model_size_list" for target in node.targets):
                values = ast.literal_eval(node.value)
                if isinstance(values, list) and all(isinstance(item, str) for item in values):
                    sizes = values
                    break
    except (OSError, SyntaxError, ValueError):
        sizes = None
    _sizes_cache = list(sizes) if sizes else ["large-v3"]
    return list(_sizes_cache)


def model_parameters(engine: str, size: str, path: Path | None = None) -> dict:
    config = load_models(path)
    root = Path(resolve_tool_reference(config.get("models_root") or "tools/asr/models"))
    return {
        "model_path": resolve_tool_reference((config.get("whisper_overrides", {}).get(size) or
                       str(root / ("faster-whisper-" + size))) if engine == "faster_whisper"
                      else config.get("funasr_path") or str(root /
                          "speech_paraformer-large_asr_nat-zh-cn-16k-common-vocab8404-pytorch")),
        "vad_path": resolve_tool_reference(config.get("vad_path") or str(root / "speech_fsmn_vad_zh-cn-16k-common-pytorch")),
        "punc_path": resolve_tool_reference(config.get("punc_path") or str(root /
            "punc_ct-transformer_zh-cn-common-vocab272727-pytorch")),
    }
