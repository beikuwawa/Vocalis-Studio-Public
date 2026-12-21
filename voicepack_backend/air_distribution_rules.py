"""Reviewed air export allocation rules; no audio processing or filesystem writes.

The source collection is the complete, confirmed 65-trigger inventory.  Exact
stems distinguish ``missile_launch`` from ``vws_missile_launch``.  Allocations
always copy; neither the source collection nor caller records are modified.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping


RULE_ID = "VocalisStudio.AirDistribution"
RULE_VERSION = 1

# Stable keys in the reviewed, program-bundled EN/JP v1 templates.  Keeping the
# key contract here makes allocation independent of a user's source Excel path
# and of changes to editable lyric text.  Tests verify both bundled templates.
STANDARD_TRIGGER_IDS = (
    "vws_ahead", "vws_airbrake", "vws_altitude", "vws_attack_air",
    "vws_attack_gepard", "vws_attack_sam", "vws_attack_stinger", "vws_behind",
    "vws_bingo", "vws_caution", "vws_chaff_flare", "vws_chaff_flare_low",
    "vws_check_fuel", "vws_check_gear", "vws_check_mech", "vws_counter",
    "vws_critical_altitude", "vws_critical_angle", "vws_critical_engine_vibration",
    "vws_critical_left_engine_vibration", "vws_critical_right_engine_vibration",
    "vws_critical_speed", "vws_dangerous_close", "vws_dangerous_vibration",
    "vws_decrease_engine_rpm", "vws_decrease_left_engine_rpm",
    "vws_decrease_right_engine_rpm", "vws_eject", "vws_engine_failure",
    "vws_engine_fire", "vws_engine_fire_left", "vws_engine_fire_right",
    "vws_engine_overheat", "vws_fire", "vws_fuel_low", "vws_gear_down",
    "vws_generator_failure", "vws_high", "vws_hydrosystem_failure",
    "vws_increase_engine_rpm", "vws_jammer", "vws_left",
    "vws_left_engine_failure", "vws_left_engine_overheat",
    "vws_left_generator_failure", "vws_lock", "vws_lock_cockpit", "vws_low",
    "vws_main_gearbox_failure", "vws_missile", "vws_missile_launch", "vws_out",
    "vws_over_g", "vws_pull_up", "vws_right", "vws_right_engine_failure",
    "vws_right_engine_overheat", "vws_right_generator_failure", "vws_roll_left",
    "vws_roll_right", "vws_tailrotor_gearbox_failure", "vws_warning",
    "radar_lock", "missile_launch", "vws_low_consumables",
)

COMMON_EXCLUSIONS = ("radar_lock", "missile_launch")
BETTY_EXCLUSIONS = COMMON_EXCLUSIONS + ("vws_low_consumables",)
RITA_EXCLUSIONS = BETTY_EXCLUSIONS + (
    "vws_warning", "vws_out", "vws_caution", "vws_chaff_flare_low",
    "vws_dangerous_vibration",
)
RITA_COPIES = (
    ("vws_critical_engine_vibration", "vws_critical_engine_vibration (2)"),
    ("vws_jammer", "vws_jammer_v2"),
)
XIAO906_EXCLUSIONS = COMMON_EXCLUSIONS + (
    "vws_tailrotor_gearbox_failure", "vws_roll_right", "vws_roll_left",
    "vws_right_generator_failure", "vws_main_gearbox_failure", "vws_out",
    "vws_missile", "vws_left_generator_failure", "vws_increase_engine_rpm",
    "vws_hydrosystem_failure", "vws_decrease_right_engine_rpm",
    "vws_decrease_left_engine_rpm", "vws_decrease_engine_rpm",
    "vws_critical_right_engine_vibration", "vws_critical_left_engine_vibration",
    "vws_critical_engine_vibration", "vws_counter", "vws_check_mech",
    "vws_chaff_flare_low", "vws_chaff_flare", "vws_caution",
)
XIAO906_COPIES = (("vws_critical_angle", "vws_critical_angle_2"),)
EXPECTED_COUNTS = {"all": 65, "betty": 62, "rita": 59, "xiao906": 43}


class DistributionRulesError(ValueError):
    """Invalid source inventory; ``issues`` contains every detected problem."""

    def __init__(self, issues):
        self.issues = tuple(issues)
        super().__init__("空战分配清单无效：\n" + "\n".join(self.issues))


def confirmed_air_scope(targets):
    """Restrict an update to confirmed role paths. Ordinary projects keep the full template."""
    if targets is None:
        return None
    scope = {}
    for row in targets:
        if row["category"] == "kill":
            continue
        key = row["id"]
        if key not in STANDARD_TRIGGER_IDS or key in scope:
            raise DistributionRulesError(["未知或重复的工程目标：" + key])
        paths = sorted(row["engine_assets"])
        if key in COMMON_EXCLUSIONS:
            if row["category"] != "rwr" or paths:
                raise DistributionRulesError(["RWR 人声不能分配到 VWS：" + key])
        elif row["category"] != "vws" or not paths:
            raise DistributionRulesError(["没有确认的 VWS 路径：" + key])
        scope[key] = paths
    if not set(COMMON_EXCLUSIONS) < scope.keys():
        raise DistributionRulesError(["工程缺少已确认的 RWR 人声或 VWS 目标"])
    return scope


def distribution_rules_identity(scope=None):
    """Return a fresh, complete versioned rule description and its digest."""
    identity = {
        "rule_id": RULE_ID,
        "version": RULE_VERSION,
        "standard_trigger_ids": list(STANDARD_TRIGGER_IDS),
        "targets": {
            "all": {"exclude": [], "copies": [], "expected_count": 65},
            "betty": {"exclude": list(BETTY_EXCLUSIONS), "copies": [],
                      "expected_count": 62},
            "rita": {"exclude": list(RITA_EXCLUSIONS),
                     "copies": [{"source": a, "destination": b} for a, b in RITA_COPIES],
                     "expected_count": 59},
            "xiao906": {"exclude": list(XIAO906_EXCLUSIONS),
                        "copies": [{"source": a, "destination": b} for a, b in XIAO906_COPIES],
                        "expected_count": 43},
        },
        "matching": "exact_case_sensitive_stem",
        "filename_conflicts": "windows_casefold",
        "extension": "preserve_source_extension",
        "operation": "copy_keep_source",
    }
    if scope is not None:
        identity["standard_trigger_ids"] = [key for key in STANDARD_TRIGGER_IDS if key in scope]
        identity["targets"] = {"confirmed_engine_assets": scope}
    encoded = json.dumps(identity, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    identity["sha256"] = hashlib.sha256(encoded).hexdigest()
    return identity


def _filename_problem(filename, trigger_id):
    if not isinstance(filename, str) or not filename:
        return "缺少文件名"
    if re.search(r'[<>:"/\\|?*\x00-\x1f]', filename) or filename.endswith((" ", ".")):
        return "不是有效的 Windows 单文件名"
    stem, separator, extension = filename.rpartition(".")
    if not separator or not re.fullmatch(r"[A-Za-z0-9]+", extension):
        return "缺少有效音频扩展名"
    if stem != trigger_id:
        return "文件名 stem 必须精确对应稳定触发键 %s" % trigger_id
    return None


def build_distribution_sets(entries, *, scope=None):
    """Validate the complete active inventory and build deterministic copy sets.

    Each source entry must have ``trigger_id`` and a basename ``filename``.
    Results have ``trigger_id`` (original stable key), ``source_filename``,
    ``filename`` (destination basename), and boolean ``alias``.  Actual byte,
    model revision and audio-format validation belong to the publishing layer.
    """
    required = [key for key in STANDARD_TRIGGER_IDS if scope is None or key in scope]
    issues = []
    by_key = {}
    folded_keys = set()
    folded_names = set()
    try:
        source_entries = list(entries)
    except TypeError:
        raise DistributionRulesError(["条目清单必须可迭代"])
    for number, entry in enumerate(source_entries, 1):
        if not isinstance(entry, Mapping):
            issues.append("第 %d 项不是条目记录" % number)
            continue
        key = entry.get("trigger_id")
        filename = entry.get("filename")
        if not isinstance(key, str) or not key:
            issues.append("第 %d 项缺少稳定触发键" % number)
            continue
        if key.casefold() in folded_keys:
            issues.append("重复触发键（大小写无关）：%s" % key)
        folded_keys.add(key.casefold())
        if key not in required:
            issues.append("未知触发键：%s" % key)
        problem = _filename_problem(filename, key)
        if problem:
            issues.append("%s：%s" % (key, problem))
        elif filename.casefold() in folded_names:
            issues.append("重复文件名（大小写无关）：%s" % filename)
        if isinstance(filename, str):
            folded_names.add(filename.casefold())
        if key not in by_key:
            by_key[key] = entry
    missing = [key for key in required if key not in by_key]
    if missing:
        issues.append("缺失 %d 项：%s" % (len(missing), "、".join(missing)))
    if len(source_entries) != len(required):
        issues.append("必须提供完整 %d 项，当前 %d 项" % (len(required), len(source_entries)))
    if issues:
        raise DistributionRulesError(issues)

    def allocate(exclusions, copies):
        excluded = set(exclusions)
        rows = [{"trigger_id": key, "source_filename": by_key[key]["filename"],
                 "filename": by_key[key]["filename"], "alias": False}
                for key in required if key not in excluded]
        for source, destination in copies:
            if source not in by_key:
                continue
            filename = by_key[source]["filename"]
            extension = filename.rpartition(".")[2]
            rows.append({"trigger_id": source, "source_filename": filename,
                         "filename": destination + "." + extension, "alias": True})
        names = [row["filename"].casefold() for row in rows]
        if len(names) != len(set(names)):
            raise DistributionRulesError(["规则产生目标文件名冲突"])
        return rows

    result = {
        "all": allocate((), ()),
        "betty": allocate(BETTY_EXCLUSIONS, ()),
        "rita": allocate(RITA_EXCLUSIONS, RITA_COPIES),
        "xiao906": allocate(XIAO906_EXCLUSIONS, XIAO906_COPIES),
    }
    if scope is not None:
        # A confirmed route may narrow the reviewed role/alias rules, never
        # manufacture a new destination from an untrusted manifest filename.
        requested = [(key, path.casefold()) for key, paths in scope.items() for path in paths]
        remaining = set(requested)
        if len(remaining) != len(requested):
            raise DistributionRulesError(["工程 VWS 目标重复"])
        for role in ("betty", "rita", "xiao906"):
            active = []
            for row in result[role]:
                route = (row["trigger_id"], f"vws/{role}/{row['filename']}".casefold())
                if route in remaining:
                    remaining.remove(route)
                    active.append(row)
            result[role] = active
        if remaining:
            raise DistributionRulesError(["未确认的工程分配路径：" + path for _, path in sorted(remaining)])
    elif {name: len(rows) for name, rows in result.items()} != EXPECTED_COUNTS:
        raise DistributionRulesError(["分配规则数量校验失败"])
    return result
