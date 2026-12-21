"""Executable model scope, separate from readable historical project records.

Names are upstream architecture identifiers. ``v2Pro`` is also a shared
directory name and must not be treated as a removable directory by this policy.
This module is standard-library-only for both bundled Python runtimes.
"""

SUPPORTED_VERSIONS = ("v2ProPlus", "v4", "v5dev", "v5turbo")
RETIRED_VERSIONS = ("v1", "v2", "v2Pro", "v3")
KNOWN_VERSIONS = SUPPORTED_VERSIONS + RETIRED_VERSIONS


def version_unavailable_reason(version, *, local_source=None):
    if local_source and local_source.get("adapter") == "native":
        if version in KNOWN_VERSIONS and version in local_source.get("capabilities", {}):
            return ""
        return f"所选本地 GPT-SoVITS 未声明 Vocalis 能使用的 {version} 任务接口。"
    if version in SUPPORTED_VERSIONS:
        return ""
    if version in RETIRED_VERSIONS:
        return ("%s 已从轻量组件移除；历史草稿、模型和任务保留供查看，"
                "不能再创建生成、格式化或训练任务。请明确选择保留的模型版本。" % version)
    return "不支持的 GSV 版本：%s" % version


def require_supported_version(version, *, local_source=None):
    reason = version_unavailable_reason(version, local_source=local_source)
    if reason:
        raise ValueError(reason)
    return version
