"""Small, pure global defaults for future GSV training configurations.

No device discovery, model import or project write happens here. Existing
profiles and task snapshots always take precedence over these defaults.
"""

import copy
import math

from .configuration import effective_batch
from .version_policy import SUPPORTED_VERSIONS


PRESET_VERSIONS = SUPPORTED_VERSIONS
PRESET_FIELDS = ("gpt_epochs", "gpt_save_every", "batch_gpt",
                 "sovits_epochs", "sovits_save_every", "batch_sovits")


class TrainingPresetError(ValueError):
    """A saved or edited training preset is invalid; never silently ignore it."""


def preset_parameter_definitions(version):
    """Mirror the supported training form's actual ranges and bundle defaults."""
    if version not in PRESET_VERSIONS:
        raise TrainingPresetError("该版本不支持全局训练预设：%s" % version)
    lora = version in ("v4", "v5dev", "v5turbo")
    return {
        "gpt_epochs": {"default": 15, "minimum": 2, "maximum": 50, "automatic": False},
        "gpt_save_every": {"default": 5, "minimum": 1, "maximum": 50, "automatic": False},
        "batch_gpt": {"default": None, "minimum": 1, "maximum": 40, "automatic": True},
        "sovits_epochs": {"default": 2 if lora else 8, "minimum": 1,
                          "maximum": 16 if lora else 25, "automatic": False},
        "sovits_save_every": {"default": 1 if lora else 4, "minimum": 1,
                              "maximum": 10 if lora else 25, "automatic": False},
        "batch_sovits": {"default": None, "minimum": 1, "maximum": 999, "automatic": True},
    }


def program_training_defaults(version):
    return {key: definition["default"] for key, definition in
            preset_parameter_definitions(version).items()}


def normalize_training_presets(presets):
    """Validate only saved overrides, preserving an empty override as default.

    ``None`` is the sole automatic-batch value. Booleans and zero are not
    accepted as integers or as a second representation of automatic mode.
    """
    if not isinstance(presets, dict):
        raise TrainingPresetError("全局训练预设格式无效。")
    result = {}
    for version, values in presets.items():
        definitions = preset_parameter_definitions(version)
        if not isinstance(values, dict):
            raise TrainingPresetError("训练预设参数格式无效：%s" % version)
        unknown = set(values) - set(definitions)
        if unknown:
            raise TrainingPresetError("训练预设含有不支持的参数：%s" % ", ".join(sorted(map(str, unknown))))
        checked = {}
        for key, value in values.items():
            definition = definitions[key]
            if value is None and definition["automatic"]:
                checked[key] = None
            elif (type(value) is not int or not
                  definition["minimum"] <= value <= definition["maximum"]):
                raise TrainingPresetError("训练预设参数超出有效范围：%s / %s" % (version, key))
            else:
                checked[key] = value
        result[version] = checked
    return result


def training_preset(version, document=None):
    """Return program defaults overlaid by one valid global version group."""
    result = program_training_defaults(version)
    overrides = normalize_training_presets((document or {}).get("training_presets", {}))
    result.update(copy.deepcopy(overrides.get(version, {})))
    return result


def recommended_batch(version, stage, runtime=None):
    """Reuse the existing selected-device policy without probing hardware.

    Unknown device capacity returns None, rather than a misleading measured
    recommendation. The recommendation is not an out-of-memory guarantee.
    """
    preset_parameter_definitions(version)
    if stage not in ("gpt", "sovits"):
        raise TrainingPresetError("训练阶段无效：%s" % stage)
    runtime = runtime or {}
    device = runtime.get("resolved_device") or {}
    known_total = device.get("total_bytes")
    memories = runtime.get("gpu_memory_gib") or []
    if (device.get("mode") != "cpu" and not
            (type(known_total) in (int, float) and math.isfinite(known_total) and known_total > 0) and not
            (memories and all(type(value) in (int, float) and math.isfinite(value)
                              and value > 0 for value in memories))):
        return None
    return effective_batch({"batch_" + stage: None}, "batch_" + stage, runtime, version)
