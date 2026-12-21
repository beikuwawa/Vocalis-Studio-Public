"""安装器共享契约（任务 D · M5）：常量与毫秒级标记判定的唯一来源。

``voicepack_ui/installer_gui.py``（对照实现）与 ``voicepack_service/installer_ops.py``
（IPC 服务）以前各维护一份 V5 路径 / NO_RECEIPT / MARKERS / DECLARATION_* /
PHASE_TO_STAGE / PROBE_SET_LABEL / 报告路径。这里把常量和「标记是否存在」的判定
下沉到后端，两边都从这里取，消除双写漂移；``voicepack_ui`` 在产品路径已不被
入口调用，只作对照参考，取值保持与旧实现逐字相同、不改行为。
"""
from __future__ import annotations

import time
from pathlib import Path

from voicepack_backend import bundles

# V5 包相对位置：id 唯一来源是 bundles.V5_BUNDLE，任何一侧都不再写字面量。
V5_BUNDLE_DIR = "tool/gsv/bundles/" + bundles.V5_BUNDLE
V5_LANGUAGE_MANIFEST = V5_BUNDLE_DIR + "/resources/language_resources_manifest.json"

COMPONENT_ORDER = ("legacy", "shared", "v5_source", "v5_runtime", "v5_models", "v5_language",
                   "whisper", "ffmpeg", "7zip")
COMPONENT_STAGES = ("download", "extract", "check", "verify", "install")
#: 没有逐文件清单、不能参与全量校验的组件（必须与 component_plan.COMPONENTS 对齐）。
NO_RECEIPT = ("v5_source", "shared", "v5_runtime")

#: 毫秒级快速检查的标记表（label, app-root 相对路径）。
MARKERS = (
    ("7-Zip extractor", "tool/7zip/x64/7za.exe"),
    ("component manifest", "tool/component_manifest.json"),
    ("legacy GSV runtime", "tool/gsv/runtime/python.exe"),
    ("V5 source", V5_BUNDLE_DIR + "/component_manifest.json"),
    ("V5 runtime", V5_BUNDLE_DIR + "/runtime/python.exe"),
    ("V5 weights", "tool/gsv/GPT_SoVITS/pretrained_models/gsv-v5-pretrained/s2Gv5turbo.pth"),
    ("Whisper model", "tool/gsv/tools/asr/models/faster-whisper-large-v3/model.bin"),
    ("export FFmpeg", "tool/ffmpeg/ffmpeg.exe"),
    ("language resources", V5_LANGUAGE_MANIFEST),
)
MARKER_LABEL = {
    "7-Zip extractor": "7-Zip 提取器",
    "component manifest": "组件清单",
    "legacy GSV runtime": "旧 GSV 运行时",
    "V5 source": "V5 源码",
    "V5 runtime": "V5 运行时",
    "V5 weights": "V5 权重",
    "Whisper model": "Whisper 模型",
    "export FFmpeg": "导出 FFmpeg",
    "language resources": "V5 语言资源清单",
}

# 环境声明（设计文档 v3 §5.1）：声明只决定排序优先级，不删除未探测通道。
DECLARATIONS = ("direct", "proxy", "both")
DECLARATION_LABEL = {
    "direct": "直连",
    "proxy": "代理（Watt Toolkit 等）",
    "both": "两种都测",
}
DECLARATION_LABEL_EN = {
    "direct": "Direct",
    "proxy": "Through a proxy (Watt Toolkit etc.)",
    "both": "Measure both",
}
#: 声明 → 探测通道。pac 是发现式通道，不属于声明；机器没配 AutoConfigURL 时后端安静缺席。
DECLARATION_CHANNELS = {"direct": ("direct", "pac"), "proxy": ("proxy", "pac"),
                        "both": ("direct", "proxy", "pac")}

PROBE_SET_LABEL = {
    "legacy": "旧 GSV 归档",
    "hf-whisper": "Whisper 模型库",
    "hf-gsv-models": "共享 / V5 模型库",
    "hf-resources": "共享资源库",
    "hf-wheels": "V5 wheel 库",
    "nltk": "NLTK 语言包",
    "ffmpeg": "FFmpeg 归档",
    "single": "单源（无候选可排序）",
}
PROBE_SET_LABEL_EN = {
    "legacy": "legacy GSV archive",
    "hf-whisper": "Whisper model repository",
    "hf-gsv-models": "shared / V5 model repository",
    "hf-resources": "shared resources repository",
    "hf-wheels": "V5 wheel repository",
    "nltk": "NLTK language pack",
    "ffmpeg": "FFmpeg archive",
    "single": "single-source (nothing to rank)",
}
PHASE_TO_STAGE = {
    "download": "download",
    "extract_group": "extract",
    "extract_single": "extract",
    "extract_single_done": "extract",
    "extract_parallel_done": "extract",
    "extract_parallel_failed": "extract",
    "extract_parallel_skipped": "extract",
    "legacy_file_check": "check",
    "verify": "verify",
}

PROBE_GLOB = "probe-*.json"
PROBE_REPORT_DIR = Path("verification/install")
#: 选择文件的固定落点（设计文档 v3 §6.1）：只有 --use-probe 的下载方读它，探测永不写它。
SELECTION_RELATIVE = Path("verification/install/source_selection.json")


def marker_state(app_root, *, markers=MARKERS) -> dict:
    """毫秒级快速通道：只查标记文件在不在，不启动 Installer.plan() 子进程。

    返回 ``{missing, rows[{label,path,present}], total, elapsed_ms}``；供
    ``tools.installer.discover`` 与旧版 CheckWorker 的 quick 信号共用。
    """
    started = time.perf_counter()
    root = Path(app_root)
    rows = [{"label": label, "path": relative,
            "present": (root / relative).exists()} for label, relative in markers]
    return {
        "missing": sum(1 for row in rows if not row["present"]),
        "rows": rows,
        "total": len(rows),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
    }


def latest_probe_report(app_root) -> Path | None:
    """最近一次探测报告（按 mtime_ns），没有就返回 None。"""
    directory = Path(app_root) / PROBE_REPORT_DIR
    if not directory.is_dir():
        return None
    files = sorted(directory.glob(PROBE_GLOB), key=lambda path: path.stat().st_mtime_ns)
    return files[-1] if files else None


def channel_set() -> list:
    """可用探测通道：direct/proxy，外加配置了 PAC 时的 pac（旧版与 IPC 同口径）。

    唯一实现：``installer_ops.channel_set`` 与旧 GUI 的探测按钮都调这里，
    pac 未配 AutoConfigURL 时安静缺席，不再各算一次。
    """
    from voicepack_backend import proxy_channels, source_probe

    channels = [row for row in source_probe.CHANNELS if row != "pac"]
    try:
        if proxy_channels.pac_configured():
            channels.append("pac")
    except Exception:  # noqa: BLE001 - 读不到 PAC 就当没配，探测仍走 direct/proxy
        pass
    return channels


def declared_channels(declared: str) -> list:
    """环境声明 → 实际探测通道：声明集合 ∩ 可用通道。"""
    return [row for row in DECLARATION_CHANNELS[declared] if row in channel_set()]


def report_age_days(generated_at) -> float | None:
    """报告年龄（天）；无时间/无时区/解析失败一律返回 None，与旧版同口径。

    ``--use-probe`` 的读取方超过 7 天会忽略整份文件，所以 GUI 与 IPC 服务都
    必须用同一条判定，不能一边提示「已过期」一边还去写选择文件。
    """
    if not generated_at:
        return None
    from datetime import datetime, timezone

    try:
        moment = datetime.fromisoformat(str(generated_at).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        return None
    return (datetime.now(timezone.utc) - moment.astimezone(timezone.utc)).total_seconds() / 86400.0
