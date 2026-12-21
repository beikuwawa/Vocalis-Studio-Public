"""启动器的调度界面：环境检查 / 缺失项 / 下载进度 / 启动应用。

它只做三件事：
  1. 环境检查 —— 先用毫秒级的标记存在性给出结论，再在后台用 setup_install.Installer.plan()
     拿更细的组件状态（这一步会核对大文件哈希，约十秒，所以放线程里，界面不卡）。
  2. 下载/修复 —— 起一个子进程跑 setup_install，逐行读它 flush 出来的 JSON 事件来画进度。
     直接 import 那个模块是拿不到实时进度的：它的 _event() 只往 self.events 和 stdout 写。
  3. 启动应用 —— 起 pythonw main.py，不由本进程加载主界面。

本文件必须在 .venv 里跑（PySide6 与后端都来自它）。start.bat 负责在必要时先把它装好。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from string import Template

_SOURCE_ROOT = Path(__file__).resolve().parent.parent
if str(_SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SOURCE_ROOT))

from voicepack_backend.application_paths import get_app_paths  # noqa: E402

ROOT = get_app_paths().app_root

from PySide6.QtCore import Qt, QThread, QTimer, QSize, Signal, Slot, qInstallMessageHandler  # noqa: E402
from PySide6.QtGui import QFont, QFontDatabase, QKeySequence, QPainter, QShortcut  # noqa: E402
from PySide6.QtWidgets import (QApplication, QCheckBox, QFrame, QHBoxLayout, QHeaderView,  # noqa: E402
                               QLabel, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
                               QRadioButton, QScrollArea, QTabWidget, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

# 三个纯叶子模块：只算不下载（source_ranking 读报告、component_plan 只描述依赖图、bundles
# 只有固定 id 常量），所以在界面进程里直接 import 不会拖住主线程，
# 也不需要像 setup_install 那样绕子进程。
# bundles 模块级只 import dataclasses 与 pathlib（torch／GSV 运行时一概不碰；resolve_bundle 需要的
# tool_paths 是函数内惰性引入），所以界面能安全地把它的 V5 包 id 当唯一来源。
from voicepack_ui import theme
from voicepack_backend import bundles, component_plan, proxy_channels, source_ranking  # noqa: E402
# 任务 D · M5：安装器常量下沉到后端共享契约，GUI 与 IPC 服务取同一份，消除双写。
# 取值与旧实现逐字相同；tests/test_installer_marker_parity.py 仍锚住拼写。
from voicepack_backend import installer_contracts  # noqa: E402
from voicepack_backend.installer_contracts import (  # noqa: E402
    COMPONENT_ORDER, COMPONENT_STAGES, DECLARATIONS, DECLARATION_CHANNELS,
    DECLARATION_LABEL, DECLARATION_LABEL_EN, MARKERS, MARKER_LABEL, NO_RECEIPT,
    PHASE_TO_STAGE, PROBE_GLOB, PROBE_SET_LABEL, PROBE_SET_LABEL_EN,
    SELECTION_RELATIVE, V5_BUNDLE_DIR, V5_LANGUAGE_MANIFEST,
)
# proxy_channels 只做只读的 PAC 发现：读注册表毫秒级，联网取 PAC 只发生在探测/下载线程里
# 首次 discover() 时；界面进程只调它的 pac_configured() 做提示。
from voicepack_backend.storage import write_json  # noqa: E402

# 这里的标记【只在 GUI 一处】定义：install.ps1 已不再自带一份组件状态表（它把判断交给后端 plan()），
# 所以不再有"两处互相打脸"的同步问题 —— 守护改由 tests/test_installer_marker_parity.py 负责。
# CREATE_NO_WINDOW：本界面跑在 pythonw.exe（GUI 程序，没有控制台）里，若直接启动
# python.exe 这类控制台程序，Windows 会为它新建一个控制台窗口 —— 表现就是"每点一下按钮
# 弹出一个黑窗"。给子进程一个隐藏控制台之后，它的后代（7za、curl、pip）会挂到那个隐藏
# 控制台上，不再各自弹窗。
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# COMPONENT_ORDER / COMPONENT_STAGES / PHASE_TO_STAGE 见 installer_contracts（任务 D · M5）。
BAR_WIDTH = 30

# PROBE_GLOB / SELECTION_RELATIVE 同样由 installer_contracts 提供。

# --- 界面侧事件日志 ---------------------------------------------------------------
# 为什么需要：界面收到的事件只上屏，窗口一没就什么都查不到。2026-10-16 实测三次安装的
# report-*.json 全部停在 status=running —— launcher 关窗时先 kill_tree 掉安装子进程
# （见 closeEvent），子进程来不及写收尾状态；而界面这一侧当时一条记录都没有，于是
# 「用户关的 / 进程被杀的 / 界面自己崩的」三种情况在事后完全无法区分。
# 落点与命名沿用后端 report-<stamp>-<pid>.jsonl 的习惯，同一目录，便于两份时间线对照。
# 纪律：诊断永不反过来影响界面 —— 任何写入失败都吞掉（同 deployment/install.ps1 的原则）；
# 每行写完立刻 flush，因为这份日志恰恰要在「进程被硬杀」之后还能读到最后一行的原因，
# 带缓冲等于白写。
GUI_LOG_ENV = "VOICEWT_GUI_EVENT_LOG"
GUI_LOG_DIR = Path("verification/install")
GUI_LOG_GLOB = "gui-*.jsonl"
# 进度类事件可能很密；超过这个体积之后只写结构性事件（start/close/exit/异常）。
GUI_LOG_MAX_BYTES = 64 * 1024 * 1024
_GUI_LOG_LOCK = threading.Lock()
_GUI_LOG_HANDLE = None


def gui_log_enabled() -> bool:
    """默认开；unittest 进程默认关，否则每次构造窗口都在仓库里留一份日志。

    环境变量 VOICEWT_GUI_EVENT_LOG=1/0 可显式覆盖，测试要验证这份日志时用它。
    """
    value = os.environ.get(GUI_LOG_ENV, "").strip().lower()
    if value in ("1", "true", "on", "yes"):
        return True
    if value in ("0", "false", "off", "no"):
        return False
    return "unittest" not in sys.modules


def gui_log(kind: str, **fields) -> None:
    """追加一行界面事件；永不抛异常，永不阻塞等待（调用点含 worker 线程）。"""
    global _GUI_LOG_HANDLE
    if not gui_log_enabled():
        return
    try:
        with _GUI_LOG_LOCK:
            if _GUI_LOG_HANDLE is None:
                directory = ROOT / GUI_LOG_DIR
                directory.mkdir(parents=True, exist_ok=True)
                path = directory / ("gui-%s-%s.jsonl"
                                    % (time.strftime("%Y%m%d-%H%M%S"), os.getpid()))
                _GUI_LOG_HANDLE = path.open("a", encoding="utf-8", newline="\n")
            handle = _GUI_LOG_HANDLE
            if kind == "worker_event" and handle.tell() > GUI_LOG_MAX_BYTES:
                return
            payload = {"time": datetime.now(timezone.utc).isoformat(), "kind": kind}
            payload.update(fields)
            handle.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
            handle.flush()
    except (OSError, ValueError, TypeError):
        pass


def _log_unhandled_exception(exc_type, exc_value, exc_tb) -> None:
    """未捕获异常先落盘再走默认钩子：pythonw 没有控制台，否则这条线索直接消失。"""
    gui_log("unhandled_exception", exception=getattr(exc_type, "__name__", str(exc_type)),
            message=str(exc_value),
            traceback="".join(traceback.format_exception(exc_type, exc_value, exc_tb)))
    sys.__excepthook__(exc_type, exc_value, exc_tb)


def _log_qt_message(mode, context, message) -> None:
    """Qt 自己的消息也留一行：致命消息默认只写 stderr，而界面跑在 pythonw 里没有 stderr。"""
    gui_log("qt_message", level=str(mode), message=str(message))


def _gui_log_channel(source: str, channel: str):
    """给 worker 的信号接一条日志，接在真正的槽【之前】。

    Qt 直连按连接顺序调用槽，所以落盘发生在带 _closing 守卫的槽之前：关窗瞬间派发过来的
    那批事件也能留下。日志不能写进槽里——那些槽的第一条语句必须是守卫（AST 契约见
    tests/test_installer_components_ui.py::test_every_widget_touching_slot_opens_with_the_guard）。
    """
    def record(*args) -> None:
        gui_log("worker_event" if channel == "event" else "worker_done",
                source=source, signal=channel,
                args=[arg if isinstance(arg, (dict, list, int, float, bool, type(None))) else str(arg)
                      for arg in args])
    return record

# 表头 = 一组词条键；一行一个（候选源 × 通道），与 z 设计的字段一致。
SOURCE_COLUMNS = ("src_col_set", "src_col_source", "src_col_channel", "src_col_rate",
                  "src_col_state", "src_col_pick", "src_col_rank")
# 组件选择面板的列：勾选、名称、固定下载量、当前状态、说明与连带原因。
COMPONENT_COLUMNS = ("cmp_col_pick", "cmp_col_component", "cmp_col_size", "cmp_col_state",
                     "cmp_col_note")
# 安装器 plan() 的状态 → 面板词条键。组件名两边完全一致，这是 3B 定名时守住的契约。
PLAN_STATE_KEY = {"installed": "cmp_state_installed", "missing": "cmp_state_missing",
                  "conflict": "cmp_state_conflict"}

# 全量核对要跑的全部部署清单：(GUI 里的组件块, --root, --manifest)。
# 每个组件都有自己的清单，文件名并不统一；roots 是实测推导出来的（清单里存的是相对路径，
# 猜错 verify 会立刻失败）。deployment verify 只认条目里的 size + sha256，所以清单字段名
# 不一致的（ffmpeg 用 size_bytes）先归一化再喂给它。
VERIFY_TARGETS = (
    ("legacy", "tool/gsv", "tool/component_manifest.json"),
    ("7zip", "tool/7zip", "tool/7zip/component_manifest.json"),
    ("whisper", "tool/gsv/tools/asr/models/faster-whisper-large-v3",
     "tool/faster_whisper_manifest.json"),
    ("v5_language", V5_BUNDLE_DIR, V5_LANGUAGE_MANIFEST),
    ("v5_models", "tool/gsv/GPT_SoVITS/pretrained_models/gsv-v5-pretrained",
     "tool/v5_models_manifest.json"),
    ("ffmpeg", "tool/ffmpeg", "tool/ffmpeg/component_manifest.json"),
)

# 这三个组件【没有可用的逐文件清单】，全量核对覆盖不到它们。界面必须如实标明，
# 不能让它们一直显示「等待中」假装还没轮到：
#   v5_source    —— 278 个源码文件只有 source_baseline_v5.json（{路径: 摘要} 另一种格式，
#                  没有 size 字段），由安装器自己按基线核对，不在本按钮范围
#   shared       —— 共享资产 18 个文件（其中共享模型 7，另 6 个 g2pw、5 个 open_jtalk），
#                  部署时没写清单，靠 check_shared_assets 直接查文件
#   v5_runtime   —— 约四万五千个文件，bundle 清单只记元数据，靠运行时探针验证
# NO_RECEIPT / DECLARATIONS / DECLARATION_* / PROBE_SET_LABEL* 由 installer_contracts
# 提供（任务 D · M5）；声明只决定排序优先级，不删除未探测通道。


def system_proxy_configured() -> bool:
    """Whether Windows/IE reports a proxy — read only, nothing here writes that configuration.

    Used only to preselect the declaration and to warn when the declaration disagrees with it.
    A configured system proxy and a running proxy tool are not the same thing (Watt Toolkit can
    serve without setting the system flag), which is exactly why this is a hint and not a decision.
    getproxies() reads ProxyEnable/ProxyServer only and cannot see a PAC auto-config
    (AutoConfigURL) — exactly Watt's PAC mode — so proxy_channels.pac_configured() covers that
    gap; without it a PAC-mode user got no hint at all while every source read as unreachable.
    """
    try:
        if urllib.request.getproxies():
            return True
    except OSError:
        pass
    return proxy_channels.pac_configured()


def normalized_manifest(source: Path, destination: Path) -> dict:
    """薄包装：唯一实现在 ``component_plan.normalized_manifest``。

    各组件清单字段名不一致（ffmpeg 是 size_bytes，gsv 还带 source_* 冗余字段），
    而 deployment._verify_files 只读 size 与 sha256；IPC 服务的 verify 子进程
    也调同一个函数，两边不再各写一份。
    """
    return component_plan.normalized_manifest(source.name, source, destination)


def bar_text(done: int, total: int) -> str:
    """字符进度条。

    黑框是文本控件，放不进 QProgressBar，所以用块字符画一条 —— 它能原地变长，
    而追加式日志做不到这件事。
    """
    if not total:
        return "[" + "·" * BAR_WIDTH + "]"
    ratio = max(0.0, min(1.0, float(done) / float(total)))
    filled = int(round(BAR_WIDTH * ratio))
    return "[" + "█" * filled + "·" * (BAR_WIDTH - filled) + "]"


def tail_text(raw: str, limit: int = 300) -> str:
    """把子进程日志的尾巴压成一行，但【保留末尾】。

    输出窗设了不换行，所以多行文本必须压平；压平之后不能再从头截 —— 7za 的失败原因
    （``ERROR: 系统资源不足。…``）恰恰是最后几行，从头截 300 个字符正好把它切掉，
    诊断信息就只剩下没用的进度噪音。这里从末行往前装：装得下的行全部保留，
    整段一条都装不下时（末行本身就超长）截末行的尾部。
    """
    lines = [line.strip() for line in str(raw).splitlines() if line.strip()]
    if not lines:
        return ""
    kept = []
    used = 0
    for line in reversed(lines):
        cost = len(line) + (3 if kept else 0)  # " | " 连接符也占预算
        if used + cost > limit:
            break
        kept.append(line)
        used += cost
    if kept:
        kept.reverse()
        return " | ".join(kept)
    return lines[-1][-limit:]

# MARKERS / MARKER_LABEL 由 voicepack_backend.installer_contracts 提供（任务 D · M5）。
# tests/test_installer_marker_parity.py 仍锚住标签一一对应与路径拼写。

ZH = {
    "title": "Vocalis Studio 启动器",
    "checking": "环境检查：正在检查…",
    "idle": "环境检查：未检查（点下方「重新检查」开始）",
    "idle_hint": "未做任何检查。点「重新检查」确认组件状态，或直接点「下载 / 修复」。",
    # 徽章只放一个短状态词（左边状态行给细节），四种状态各有颜色：
    # 未检查=灰 / 检查中与部署中=橙 / 就绪=绿 / 未就绪=红
    "state_idle": "未检查",
    "state_checking": "检查中…",
    "state_installing": "部署中…",
    "state_ready": "组件就绪",
    "state_missing": "未就绪（缺 {n} 项）",
    # 说"就绪"而不是"正常"：这一步只确认组件在位 + 关键大文件哈希对得上，
    # legacy 那 51,647 个文件是故意不查的（quick=True），全量核对在部署时做。
    "ready": "环境检查：组件就绪",
    "missing": "环境检查：缺失 {n} 项",
    "detail_running": "正在核对组件（约十秒）…",
    "detail_done": "组件核对完成",
    "list_missing": "缺失项：",
    "console_title": "输出：",
    "quick_ok": "快速检查：{n} 项标记全部就绪。",
    "quick_bad": "快速检查发现缺失：",
    "item_pending": "等待中",
    "item_running": "进行中…",
    "item_done": "完成",
    "item_missing": "缺失（安装器可补）",
    "item_noreceipt": "无逐文件回执（靠运行时探针 / 直接查文件验证）",
    "item_seconds": "（{s} 秒）",
    "low_space": "可用空间 {free}，低于建议值 {suggested} —— 只是提示，安装继续；"
                 "磁盘真满会在下载或解压阶段以明确错误报出来。",
    # 安全软件会拦「在程序目录新建系统运行时同名 DLL」：装 VC++ 可再发行的机器上这些副本
    # 本来就用不到，所以解压前直接不落盘；被拒写的执行映像也按同样口径跳过并登记。
    "av_skipped_system": "已跳过 {count} 个系统已有的运行时 DLL（不落盘）：{sample}",
    "av_skipped_denied": "安全软件拒写 {count} 个文件，已跳过并在 av-skipped.json 登记：{sample}",
    "av_import_degraded": "因安全软件拦截，{names} 不可用（已降级登记，安装继续）：{detail}",
    "check_block": "检查",
    "check_running": "正在核对组件（约十秒）…",
    "stage_download": "下载",
    "stage_extract": "解压",
    "stage_check": "核对",
    "stage_verify": "校验",
    "stage_install": "安装",
    "list_none": "全部就绪，可以启动。",
    "list_conflict": "冲突：",
    "recheck": "重新检查",
    "install": "下载 / 修复",
    "verify": "全量核对",
    "install_tip_idle": "先点「重新检查」。检查发现缺失、或全量核对失败时这个按钮才会可用。",
    "install_tip_ready": "会把缺失的组件补齐；已就绪的组件只做核对，不会被覆盖。",
    # 三级按钮大多时候是禁用的，禁用原因必须写在 tooltip 里，而不是让人猜。
    "install_tip_checking": "环境检查进行中：检查结果（缺失或核对失败）出来后这个按钮才会开放。",
    "install_tip_busy": "已有任务在执行（下载 / 修复或全量核对），等它跑完再点。",
    "verify_running": "正在逐个文件核对…",
    "verify_done": "全量核对通过：{files} 个文件，{seconds} 秒。",
    "verify_failed": "全量核对失败，退出码 {rc}；看输出窗里的具体文件。",
    "start": "启动应用",
    # 一级按钮：有后台任务时禁用，tooltip 里写清楚是哪一步占着它。
    "start_tip": "直接启动主程序，不必先跑检查。",
    "start_busy_checking": "环境检查进行中，跑完才能启动。",
    "start_busy_probing": "网络检测进行中（{done}/{total} 项），跑完或取消后才能启动。",
    "start_busy_task": "任务进行中：{phase}。完成后可启动。",
    "start_busy_task_generic": "有任务正在执行（下载 / 修复或全量核对），跑完才能启动。",
    "installing": "正在部署：{phase}",
    "step_done": "完成",
    "install_done": "部署完成，退出码 {rc}",
    "install_failed": "部署失败，退出码 {rc}；看 verification\\install 下的日志",
    "app_started": "已启动应用。",
    "app_missing": "还不能启动：应用文件或运行环境缺失。",
    "lang": "English",
    "log": "进度：",
    # 环境声明与网络检测（设计文档 v3 §5.1、§7 模块一）
    "declare_title": "环境声明：",
    "state_probing": "检测中…",
    "declare_direct_hint": "只测直连通道；代理通道的候选仍保留在末尾兜底。",
    "declare_proxy_hint": "只测代理通道；直连通道的候选仍保留在末尾兜底。",
    "declare_both_hint": "两条通道都实测并按测速排序（默认，最慢但信息最全）。",
    "declare_mismatch_direct": "注意：系统里已配置代理（{names}），但你声明走直连。",
    "declare_mismatch_proxy": "注意：系统里没有配置代理，但你声明走代理；"
                              "Watt Toolkit 这类工具可能不写系统代理设置，照声明测仍然有效。",
    "declare_pac_found": "检测到 PAC 自动配置（如 Watt Toolkit 的 PAC 模式）；探测会自动附带 pac 通道。",
    "probe": "网络检测",
    "probe_cancel": "取消检测",
    "probe_running": "网络检测：{done}/{total} 项",
    "probe_done": "网络检测完成：{reachable}/{total} 项可达，读了 {size}，用时 {s} 秒。"
                  "这只说明快慢与可达，不改变下载内容（SHA-256 仍是裁判）。",
    "probe_cancelled": "网络检测已取消（完成 {done} 项）；本次没有写出报告。",
    "probe_failed": "网络检测失败，退出码 {rc}；看输出窗里的具体条目。",
    "probe_report": "报告：{path}",
    "probe_blocked": "网络检测正在进行，先等它跑完或点「取消检测」。",
    "operation_no_result": "操作线程已退出，但未收到完整结果；请查看日志后重试。",
    # 源选择面板（§7 模块二）
    "tab_sources": "源选择",
    "src_hint": "这里选的是【快慢与可达】，不是内容：同一份固定字节可能由任一条源交付，"
                "SHA-256 / size / git-blob 仍是最终裁判，对不上的候选会被丢弃换下一个。",
    "src_col_set": "组件",
    "src_col_source": "候选源",
    "src_col_channel": "通道",
    "src_col_rate": "实测吞吐",
    "src_col_state": "可达性",
    "src_col_pick": "本次选用",
    "src_col_rank": "尝试位次",
    "channel_direct": "直连",
    "channel_proxy": "代理",
    "channel_pac": "PAC 代理",
    "src_reachable": "可达 {status}",
    "src_unreachable": "不可达",
    "src_unprobed": "未探测",
    "src_move_up": "上移",
    "src_move_down": "下移",
    "src_use_channel": "用此通道",
    "src_reset": "恢复探测排序",
    "src_write": "写入选择文件",
    "src_reload": "载入最近报告",
    "src_no_report": "还没有探测结果。点上方「网络检测」跑一次，再回来调整顺序。",
    "src_ranked": "已按探测排序：{sets} 个候选集合，报告时间 {at}（声明：{decl}）。",
    "src_selected_only": "先在右侧选中一个候选行，再按这个按钮。",
    "src_written": "已写入 {path}：{sets} 个集合，其中 {reordered} 个改了尝试顺序，"
                   "其余只固定传输通道。",
    "src_written_tip": "下载时要带上 --use-probe（或勾选下面「安装时应用」）才会读它。",
    "src_write_cancelled": "未写入选择文件，界面里的调整也没生效。",
    "src_confirm_title": "写入下载源选择文件？",
    "src_confirm_body": "将覆盖 {path}\n被改动的集合：{sets} 个\n"
                        "只影响尝试顺序与传输通道，不改变任何已发布字节。\n确认写入？",
    "src_apply": "安装时应用（等价于 setup_install --use-probe；默认不勾）",
    "src_single_row": "单源，没有可排序的候选，只能固定传输通道",
    "src_unprobed_channel": "该通道本次未探测，仍按你的选择写入（只是传输方式，不改字节）。",
    "src_stale": "报告已生成 {days} 天；超过 7 天下载方会整个忽略它，请重新探测。",
    "src_reset_done": "已恢复为探测结果的默认排序。",
    "src_reader_warnings": "读取方提出 {n} 条警告：{first}",
    # 组件选择面板（§7 模块三，依赖图来自 3B 的 component_plan）
    "tab_components": "组件选择",
    "cmp_hint": "V2 Pro Plus、V4、V5 Dev、V5 Turbo 及必要依赖一起安装。"
                "诊断时可选择组件范围；保留模型相关组件会带回完整四款，原因列在最后一列。",
    "cmp_col_pick": "装",
    "cmp_col_component": "组件",
    "cmp_col_size": "固定资源候选量",
    "cmp_col_state": "当前状态",
    "cmp_col_note": "说明 / 连带",
    "cmp_state_installed": "已装",
    "cmp_state_missing": "待装",
    "cmp_state_conflict": "冲突",
    "cmp_state_unknown": "未检查",
    "cmp_preset": "预设：",
    "cmp_total_selected": "已选 {n} 项，固定候选合计约 {size}；实际下载取决于缺项及缓存",
    "cmp_total_unknown": "另有 {names} 的体积未固定",
    "cmp_needs": "自动带上：{sources} 需要它",
    "cmp_kept": "你要取消的组件被保留了：{sources} 离不开它",
    "cmp_last": "至少保留一个组件，安装才有可装的东西。",
    "preset_full": "四款完整安装",
    "preset_v5": "V5 兼容预设（四款）",
    "preset_legacy": "旧版兼容预设（四款）",
    "preset_note_same": "预设「{name}」：与现在的默认安装完全一致，四款模型一起安装。",
    "preset_note_saves": "预设「{name}」：不装 {names}，省约 {size}。",
    "size_unknown": "体积未固定",
    "cmp_size_partial": "（不含 pip 依赖）",
}

EN = {
    "title": "Vocalis Studio Launcher",
    "checking": "Environment: checking ...",
    "idle": "Environment: not checked yet (press Re-check below)",
    "idle_hint": "Nothing checked yet. Press Re-check, or go straight to Download / repair.",
    "state_idle": "Not checked",
    "state_checking": "Checking ...",
    "state_installing": "Deploying ...",
    "state_ready": "Components ready",
    "state_missing": "Not ready ({n} missing)",
    # "ready" not "healthy": this step only proves the components are present and the key
    # large files hash correctly; the 51,647 legacy files are deliberately skipped here.
    "ready": "Environment: components ready",
    "missing": "Environment: {n} item(s) missing",
    "detail_running": "Verifying components (about ten seconds) ...",
    "detail_done": "Component check finished",
    "list_missing": "Missing:",
    "console_title": "Output:",
    "quick_ok": "Quick check: all {n} markers present.",
    "quick_bad": "Quick check found missing markers:",
    "item_pending": "waiting",
    "item_running": "running ...",
    "item_done": "done",
    "item_missing": "missing (installer can fetch)",
    "item_noreceipt": "no per-file receipt (verified by runtime probe / direct file check)",
    "item_seconds": "  ({s}s)",
    "low_space": "Free space {free} is below the suggested {suggested} - a hint only, the install "
                 "continues; a genuinely full disk fails later with an explicit download or "
                 "extract error.",
    "av_skipped_system": "skipped {count} runtime DLL(s) the system already provides: {sample}",
    "av_skipped_denied": "security software refused {count} file(s); skipped and recorded in "
                         "av-skipped.json: {sample}",
    "av_import_degraded": "{names} is unavailable because security software blocked it "
                          "(recorded as degraded, the install continues): {detail}",
    "check_block": "check",
    "check_running": "verifying components (about ten seconds) ...",
    "stage_download": "get",
    "stage_extract": "unpack",
    "stage_check": "check",
    "stage_verify": "verify",
    "stage_install": "install",
    "list_none": "Everything is in place.",
    "list_conflict": "Conflict:",
    "recheck": "Re-check",
    "install": "Download / repair",
    "verify": "Full verify",
    "install_tip_idle": "Press Re-check first. This button unlocks only when a check finds something missing, or a full verify fails.",
    "install_tip_ready": "Fills in what is missing; components that are already in place are only verified, never overwritten.",
    # A tertiary button is disabled most of the time, so the tooltip has to say why.
    "install_tip_checking": "Environment check is running: this unlocks once the result (missing items or a failed verify) is in.",
    "install_tip_busy": "A task is already running (download / repair or full verify); wait for it.",
    "verify_running": "Verifying file by file ...",
    "verify_done": "Full verify passed: {files} files in {seconds}s.",
    "verify_failed": "Full verify failed, exit code {rc}; see the output window.",
    "start": "Start application",
    # The primary button: disabled while a background task owns the machine, with the reason in the tooltip.
    "start_tip": "Launches the main program straight away - no check required first.",
    "start_busy_checking": "Environment check is running; start becomes available when it finishes.",
    "start_busy_probing": "Network probe is running ({done}/{total} items); finish or cancel it first.",
    "start_busy_task": "Task in progress: {phase}. Start becomes available when it finishes.",
    "start_busy_task_generic": "A task is running (download / repair or full verify); start becomes available when it finishes.",
    "installing": "Deploying: {phase}",
    "step_done": "done",
    "install_done": "Deployment finished, exit code {rc}",
    "install_failed": "Deployment failed, exit code {rc}; see the logs under verification\\install",
    "app_started": "Application started.",
    "app_missing": "Not ready to start: application files or the runtime are missing.",
    "lang": "中文",
    "log": "Progress:",
    "declare_title": "Environment:",
    "state_probing": "Probing ...",
    "declare_direct_hint": "Probe the direct channel only; proxy candidates stay at the end as a fallback.",
    "declare_proxy_hint": "Probe the proxy channel only; direct candidates stay at the end as a fallback.",
    "declare_both_hint": "Measure both channels and rank by throughput (default, slowest, most informed).",
    "declare_mismatch_direct": "Note: a system proxy is configured ({names}) but you declared direct.",
    "declare_mismatch_proxy": "Note: no system proxy is configured, yet you declared proxy; tools like "
                              "Watt Toolkit may not set the system flag, so the declaration still holds.",
    "declare_pac_found": "A PAC auto-config is present (e.g. Watt Toolkit's PAC mode); "
                         "the probe automatically includes the pac channel.",
    "probe": "Network probe",
    "probe_cancel": "Cancel probe",
    "probe_running": "Network probe: {done}/{total} items",
    "probe_done": "Probe finished: {reachable}/{total} reachable, {size} read in {s}s. "
                  "This only says speed and reachability, never content - SHA-256 still decides.",
    "probe_cancelled": "Probe cancelled ({done} items done); no report was written.",
    "probe_failed": "Probe failed, exit code {rc}; see the output window.",
    "probe_report": "Report: {path}",
    "probe_blocked": "A probe is already running; wait for it or press Cancel probe.",
    "operation_no_result": "The operation exited without a complete result. Check the log before retrying.",
    "tab_sources": "Source order",
    "src_hint": "What you pick here is speed and reachability, never content: the same pinned bytes "
                "may arrive through any candidate, and SHA-256 / size / git-blob stay the judge - a "
                "candidate that does not match is discarded and the next one tried.",
    "src_col_set": "Component",
    "src_col_source": "Candidate",
    "src_col_channel": "Channel",
    "src_col_rate": "Measured",
    "src_col_state": "Reachable",
    "src_col_pick": "Chosen",
    "src_col_rank": "Try order",
    "channel_direct": "direct",
    "channel_proxy": "proxy",
    "channel_pac": "pac",
    "src_reachable": "reachable {status}",
    "src_unreachable": "unreachable",
    "src_unprobed": "not probed",
    "src_move_up": "Move up",
    "src_move_down": "Move down",
    "src_use_channel": "Use this channel",
    "src_reset": "Reset to probe",
    "src_write": "Write selection file",
    "src_reload": "Load latest report",
    "src_no_report": "No probe result yet. Run Network probe above, then adjust the order here.",
    "src_ranked": "Ranked from the probe: {sets} candidate sets, report at {at} (declared: {decl}).",
    "src_selected_only": "Select a candidate row first.",
    "src_written": "Wrote {path}: {sets} set(s), {reordered} of them in a new try order, "
                   "the rest only pin the transport.",
    "src_written_tip": "It is read only when the download runs with --use-probe (or Apply on install).",
    "src_write_cancelled": "Selection file not written; the edits here have no effect.",
    "src_confirm_title": "Write the source selection file?",
    "src_confirm_body": "This overwrites {path}\nSets changed: {sets}\n"
                        "Only the try order and the transport change, never the published bytes.\nWrite it?",
    "src_apply": "Apply on install (same as setup_install --use-probe; off by default)",
    "src_single_row": "Single source: nothing to reorder, only the transport can be pinned",
    "src_unprobed_channel": "This channel was not probed; your choice is written anyway (transport only).",
    "src_stale": "The report is {days} days old; past 7 days the downloaders ignore it entirely - probe again.",
    "src_reset_done": "Restored the order the probe produced.",
    "src_reader_warnings": "The reader raised {n} warning(s): {first}",
    "tab_components": "Components",
    "cmp_hint": "V2 Pro Plus, V4, V5 Dev and V5 Turbo install together with required dependencies. "
                "Diagnostic component selections retain this full model family; the last column explains why.",
    "cmp_col_pick": "Get",
    "cmp_col_component": "Component",
    "cmp_col_size": "Pinned size",
    "cmp_col_state": "Now",
    "cmp_col_note": "Notes / pulled in by",
    "cmp_state_installed": "installed",
    "cmp_state_missing": "to install",
    "cmp_state_conflict": "conflict",
    "cmp_state_unknown": "not checked",
    "cmp_preset": "Preset:",
    "cmp_total_selected": "{n} selected, about {size} of pinned candidates; actual transfer depends on missing files and cache",
    "cmp_total_unknown": "{names} have no pinned size",
    "cmp_needs": "Added automatically: needed by {sources}",
    "cmp_kept": "The component you unticked stayed: {sources} cannot do without it",
    "cmp_last": "Keep at least one component, or there is nothing to install.",
    "preset_full": "All four models",
    "preset_v5": "V5 preset (all four)",
    "preset_legacy": "Legacy preset (all four)",
    "preset_note_same": "Preset “{name}”: exactly the default install; all four models stay together.",
    "preset_note_saves": "Preset “{name}”: skips {names} (about {size} of pinned downloads).",
    "size_unknown": "size not pinned",
    "cmp_size_partial": "(pip dependencies extra)",
}

# 组件名与阶段的显示名（两种语言共用一套键，值写在同一张表里）
COMPONENT_LABEL = {
    "legacy": "旧 GSV 运行时",
    "shared": "共享模型",
    "v5_source": "V5 源码",
    "v5_runtime": "V5 运行时",
    "v5_models": "V5 权重",
    "v5_language": "V5 语言资源",
    "whisper": "Whisper 模型",
    "ffmpeg": "导出 FFmpeg",
    "7zip": "7-Zip 提取器",
}

COMPONENT_LABEL_EN = {
    "legacy": "Pro Plus / V4 core runtime",
    "shared": "shared models",
    "v5_source": "V5 source",
    "v5_runtime": "V5 runtime",
    "v5_models": "V5 weights",
    "v5_language": "V5 language resources",
    "whisper": "Whisper model",
    "ffmpeg": "export FFmpeg",
    "7zip": "7-Zip extractor",
}

# --- 令牌 → 样式表 -------------------------------------------------------------
# 这一份样式表里的**每个**间距 / 圆角 / 字号数字都取自 theme 的令牌表（docs 界面主题文档
# 的「设计令牌」节），不再手写新字面量：改令牌就等于改界面，各页面也不会再各自漂出 12/14/16。
# QSS 满是 {}，所以用 string.Template 的 $name 占位而不是 f-string。
#
# 按钮分三级，一屏之内只允许一个一级（调度中心里就是「启动应用」）：
#   一级 默认 QPushButton（「启动应用」）—— accent 实心，一屏之内唯一主操作。
#   二级 #secondary                  —— 描边控件，最多两个：「重新检查」「全量核对」。
#   三级 #ghost                      —— 无边框文字按钮：表格工具、预设、网络检测、语言切换，
#                                        以及绝大多数时候都禁用的「下载 / 修复」。
# 三级的盒子模型一致（min-height + 上下 padding + 1px 边框），所以同一排里高度完全对齐。
CONTROL_HEIGHT = round(theme.font_size("body") * theme.LINE_HEIGHT["body"])  # 20：正文行盒
# 表格至少露出四行：行高 = 正文行盒 + 上下 4px 内边距。窗口再小也看得懂表格里有没有东西。
TABLE_MIN_HEIGHT = 4 * (CONTROL_HEIGHT + theme.space("xs") * 2)             # 112

# --- 快捷键与焦点环（P1-5） ----------------------------------------------------
# 只绑两个**真实存在**的标签页：源选择 / 组件选择。它们是同级页面，不是层级，所以
# Ctrl+1/2 是"切页"而不是"进入下一级"，语义站得住。
# **Esc 故意不绑**：安装器是独立顶层窗口，没有任何"上一级"可回，绑 Esc 就等于"误按一下
# 直接关窗"；而关窗会 kill_tree 掉正在跑的子进程（见 closeEvent），一次误按就可能把装到一半
# 的组件打断。这里宁可让 Esc 完全无事发生。
# **Enter 也不绑**：底部同时有「重新检查」「全量核对」「启动应用」三个候选主操作，
# 不满足"当前页只有一个主操作"的条件；Enter 已经是焦点按钮自己的激活键。
TAB_KEYS = ("Ctrl+1", "Ctrl+2")
# 焦点环收敛到 theme.focus_ring()（A3）：三份字面量副本里安装器这份已删，深色由角色映射接管。
_RING_BORDER, _RING_PAD = theme.focus_ring()
_RING_DEEP_BORDER, _ = theme.focus_ring(theme.TIER_PRIMARY)

STYLE = Template("""
QWidget { color: #232323; font-size: ${body}px; }
QWidget#launcherRoot { background: transparent; }
QScrollArea#bodyScroll { background: transparent; border: 0; }
QScrollArea#bodyScroll > QWidget { background: transparent; }
QLabel#title { font-size: ${page}px; font-weight: ${page_weight}; }
QLabel#hint { font-size: ${caption}px; }
QLabel#badge { color: #2E7D32; font-weight: 600; padding: ${xs}px ${s}px; border: 1px solid #C8E6C9;
               border-radius: ${chip}px; background: #F1F8E9; }
QLabel#badge[state="bad"] { color: #C62828; border-color: #FFCDD2; background: #FFEBEE; }
QLabel#badge[state="idle"] { color: #616161; border-color: #E0E0E0; background: #F5F5F5; }
QLabel#badge[state="busy"] { color: #E65100; border-color: #FFE0B2; background: #FFF3E0; }
/* 进度条统一走 theme.progress_qss()（A 波公共件）：页面不再各自声明圆角与 chunk 色。 */
${progress}QListWidget { border: 1px solid @glass-border; border-radius: ${control}px; background: #EAF4FE;
              padding: ${s}px; }
QPlainTextEdit#console { background: #0C0C0C; color: #D0D0D0; border: 1px solid #3A3A3A;
                        border-radius: ${control}px; padding: ${s}px; font-size: ${caption}px; }
QPushButton { background: #FF7A1A; color: #FFFFFF; border: 1px solid #FF7A1A;
              border-radius: ${control}px; padding: ${s}px ${xl}px; min-height: ${ctl}px;
              font-size: ${body}px; font-weight: 600; }
QPushButton:disabled { background: #E6E6E6; color: #9E9E9E; border-color: #E6E6E6; }
QPushButton:pressed { background: #D66C20; border-color: #D66C20; }
/* 焦点环统一 2px。一级按钮是 accent 实心，环与填充同色就看不见，取同色族深一档；
   padding 各减 1px 抵掉多出来的描边，所以 :focus 不改 sizeHint，一排按钮不会互相推。 */
QPushButton:focus { ${ring_deep_border}; padding: ${s1}px ${xl1}px; }
QPushButton#secondary { background: @glass(control); color: #333333;
                        border: 1px solid @glass-border-strong; }
QPushButton#secondary:hover { border-color: #E77926; color: #B85F1C; }
QPushButton#secondary:pressed { background: #FFF3E8; border-color: #E77926; }
QPushButton#secondary:disabled { background: transparent; border-color: #E6E6E6; color: #9E9E9E; }
QPushButton#secondary:focus { ${ring_border}; padding: ${s1}px ${xl1}px; }
QPushButton#ghost { background: transparent; color: #333333; border: 1px solid transparent;
                    padding: ${s}px ${m}px; font-weight: 400; }
QPushButton#ghost:hover { background: #FFF3E8; border-color: #FFF3E8; color: #B85F1C; }
QPushButton#ghost:pressed { background: #F6E3CE; border-color: #F6E3CE; }
QPushButton#ghost:disabled { background: transparent; border-color: transparent; color: #9E9E9E; }
QPushButton#ghost:focus { ${ring_border}; padding: ${s1}px ${m1}px; }
QTreeWidget { background: #FFFFFF; border: 1px solid @glass-border; border-radius: ${control}px;
              gridline-color: transparent; alternate-background-color: #FAF9F6; }
QTreeWidget::item { border: 0; padding: ${xs}px; }
QTreeWidget::item:selected { background: #FFF3E8; color: #B85F1C; border-radius: ${chip}px; }
QHeaderView { background: transparent; border: 0; }
QHeaderView::section { background: #FAF9F6; color: #62564B; border: 0;
                       border-bottom: 1px solid #E9E5DF; padding: ${s}px;
                       font-size: ${caption}px; font-weight: ${section_weight}; }
QHeaderView::section:first { border-top-left-radius: ${control}px; }
QHeaderView::section:last { border-top-right-radius: ${control}px; }
QTreeWidget QScrollBar:vertical { background: transparent; width: 0; }
QTabWidget::pane { border: 0; background: transparent; top: ${m}px; }
QTabBar::tab { background: #FDFBF8; color: #62564B; border: 1px solid @glass-border;
               border-radius: ${row}px; padding: ${s}px ${l}px; margin: 0 ${s}px ${s}px 0;
               font-size: ${body}px; }
QTabBar::tab:selected { background: #FFF3E8; color: #B85F1C; border-color: #E77926; font-weight: 600; }
QTabBar::tab:hover:!selected { border-color: #B9A896; }
/* 标签页也是可聚焦控件：环同样是 2px 强调色，padding 抵掉 1px，切换焦点不跳动。 */
QTabBar::tab:focus { ${ring_border}; padding: ${s1}px ${l1}px; }
""").substitute(xs=theme.space("xs"), s=theme.space("s"), m=theme.space("m"),
                l=theme.space("l"), xl=theme.space("xl"),
                s1=theme.space("s") - _RING_PAD, m1=theme.space("m") - _RING_PAD,
                l1=theme.space("l") - _RING_PAD, xl1=theme.space("xl") - _RING_PAD,
                ring_border=_RING_BORDER, ring_deep_border=_RING_DEEP_BORDER,
                chip=theme.radius("chip"), control=theme.radius("control"),
                row=theme.radius("row"), body=theme.font_size("body"),
                caption=theme.font_size("caption"), page=theme.font_size("page"),
                page_weight=theme.font_weight("page"),
                section_weight=theme.font_weight("section"), ctl=CONTROL_HEIGHT,
                progress=theme.progress_qss(CONTROL_HEIGHT))

# 关窗截止时间已过、线程仍未结束时，从这里保留强引用到线程真正结束；否则窗口析构会
# 连带析构运行中的 QThread（Qt 会直接中止进程）。
_CLOSING_WORKERS: list[QThread] = []


class CheckWorker(QThread):
    """先毫秒级报结果，再在后台跑一次完整 plan()。

    plan() 会核对大文件哈希（十秒量级）而且是阻塞调用，跑在 QThread 里没法中断 —— 关窗时
    只能干等。所以它放在【子进程】里跑：拿得到结果，也随时能 kill 掉。
    """

    quick = Signal(int, list)
    detailed = Signal(list)
    failed = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.process: subprocess.Popen | None = None

    def run(self) -> None:  # noqa: D102
        rows = []
        missing = 0
        for label, relative in MARKERS:
            ok = (ROOT / relative).exists()
            if not ok:
                missing += 1
            rows.append((label, ok))
        self.quick.emit(missing, rows)

        python = ROOT / ".venv" / "Scripts" / "python.exe"
        if not python.is_file():
            self.failed.emit("venv python is missing; skipped the detailed component check")
            return
        # 路径走 argv 而不是拼进 -c 的源码里：路径含单引号时拼接直接变成 SyntaxError。
        code = ("import json,sys;"
                "from voicepack_backend.setup_install import Installer;"
                "print(json.dumps(Installer(sys.argv[1]).plan(), ensure_ascii=False))")
        environment = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1",
                           PYTHONDONTWRITEBYTECODE="1")
        try:
            gui_log("worker_start", worker="CheckWorker", interpreter=str(python), cwd=str(ROOT))
            self.process = subprocess.Popen([str(python), "-B", "-c", code, str(ROOT)], cwd=str(ROOT),
                                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                            text=True, encoding="utf-8", errors="replace",
                                            env=environment, creationflags=CREATE_NO_WINDOW)
            out, err = self.process.communicate()
        except OSError as exc:
            self.failed.emit(str(exc))
            return
        gui_log("worker_exit", worker="CheckWorker", returncode=self.process.returncode)
        if self.process.returncode != 0:
            self.failed.emit((err or "").strip()[:200] or "component check failed")
            return
        try:
            entries = json.loads((out or "").strip().splitlines()[-1])
        except (json.JSONDecodeError, IndexError) as exc:
            self.failed.emit("component check output was not JSON: %s" % exc)
            return
        self.detailed.emit(entries)


class InstallWorker(QThread):
    """跑 setup_install 子进程，把它的 JSON 事件逐行转出来。"""

    event = Signal(dict)
    finished_with = Signal(int)

    def __init__(self, extra=()) -> None:
        super().__init__()
        # 界面这一侧的决定（是否应用选好的源、装哪些组件）都翻译成安装器已有的命令行参数，
        # 不开第二条内部调用路径：子进程是唯一入口，取消与日志的形状跟 CLI 完全一致。
        self.extra = [str(value) for value in extra]
        self.process: subprocess.Popen | None = None

    def run(self) -> None:  # noqa: D102
        python = ROOT / ".venv" / "Scripts" / "python.exe"
        environment = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1",
                           PYTHONDONTWRITEBYTECODE="1")
        command = [str(python), "-u", "-B", "-m", "voicepack_backend.setup_install",
                   "--app-root", str(ROOT), "--yes"] + self.extra
        try:
            gui_log("worker_start", worker="InstallWorker", command=command, cwd=str(ROOT))
            process = subprocess.Popen(command, cwd=str(ROOT), stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                       errors="replace", env=environment, bufsize=1,
                                       creationflags=CREATE_NO_WINDOW)
        except OSError as exc:
            self.event.emit({"phase": "error", "message": str(exc)})
            self.finished_with.emit(1)
            return
        self.process = process
        assert process.stdout is not None
        for raw in process.stdout:
            line = raw.strip()
            if not line.startswith("{"):
                if line:
                    self.event.emit({"phase": "text", "message": line})
                continue
            try:
                self.event.emit(json.loads(line))
            except json.JSONDecodeError:
                self.event.emit({"phase": "text", "message": line})
        code = process.wait()
        gui_log("worker_exit", worker="InstallWorker", returncode=code)
        self.finished_with.emit(code)


class VerifyWorker(QThread):
    """逐个组件的清单做全量核对。

    deployment verify 是【按清单】的公开子命令，只认条目里的 size + sha256。各组件清单的
    文件名与字段名都不统一（ffmpeg 用 size_bytes，清单还散在不同目录），所以这里先把每个
    清单归一化写进临时文件，再逐个起子进程 —— 每步都有它自己的真进度，也不用碰私有 API。

    有些组件【根本没有逐文件回执】（V5 运行时的四万多个文件、共享资产的 18 个文件 —— 其中共享
    模型只占 7 个），
    它们只能靠运行时探针与直接查文件验证。界面如实说明，不假装核对过。
    """

    event = Signal(dict)
    finished_with = Signal(int)

    def __init__(self, targets) -> None:
        super().__init__()
        self.targets = tuple(targets)
        self.process: subprocess.Popen | None = None

    def run(self) -> None:  # noqa: D102
        python = ROOT / ".venv" / "Scripts" / "python.exe"
        scratch = ROOT / "verification" / "install" / "verify-normalized"
        environment = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1",
                           PYTHONDONTWRITEBYTECODE="1")
        overall = 0
        for component, root_relative, manifest_relative in self.targets:
            # closeEvent 用 requestInterruption() 通知收摊。本类是四个 worker 里唯一的循环体：
            # 杀掉「当前」子进程只会结束这一轮，循环会走进下一个组件再起一个新进程——
            # 那正是关窗后没人管的孤儿。循环顶是常规出口。
            if self.isInterruptionRequested():
                break
            source = ROOT / manifest_relative
            root = ROOT / root_relative
            if not source.is_file() or not root.is_dir():
                self.event.emit({"phase": "skipped", "component": component,
                                 "message": "manifest or root missing"})
                continue
            try:
                # 临时清单按【组件名】命名：legacy/7zip/ffmpeg 的清单都叫 component_manifest.json，
                # 只用文件名会互相覆盖，顺序执行虽然侥幸能跑，但没人该依赖这个巧合。
                scratch_manifest = scratch / ("%s-%s" % (component, Path(manifest_relative).name))
                entries = normalized_manifest(source, scratch_manifest)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                self.event.emit({"phase": "skipped", "component": component, "message": str(exc)})
                continue
            self.event.emit({"phase": "start", "component": component,
                             "files": len(entries), "total": len(entries)})
            command = [str(python), "-u", "-B", "-m", "voicepack_backend.deployment", "verify",
                       "--root", str(root), "--manifest", str(scratch_manifest)]
            try:
                gui_log("worker_start", worker="VerifyWorker", component=component,
                        command=command, files=len(entries))
                process = subprocess.Popen(command, cwd=str(ROOT), stdout=subprocess.PIPE,
                                           stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                           errors="replace", env=environment, bufsize=1,
                                           creationflags=CREATE_NO_WINDOW)
            except OSError as exc:
                self.event.emit({"phase": "failed", "component": component, "message": str(exc)})
                overall = 1
                continue
            # 二次检查堵住竞态：中断请求可能落在顶部检查之后、Popen 返回之前——孩子已经
            # 起来了，必须就地杀掉再退出，不能留给已经没人在看的循环。
            if self.isInterruptionRequested():
                process.kill()
                process.wait()
                break
            self.process = process
            assert process.stdout is not None
            for raw in process.stdout:
                line = raw.strip()
                if not line.startswith("{"):
                    if line:
                        self.event.emit({"phase": "text", "component": component, "message": line})
                    continue
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    self.event.emit({"phase": "text", "component": component, "message": line})
                    continue
                payload["component"] = component
                self.event.emit(payload)
            code = process.wait()
            gui_log("worker_exit", worker="VerifyWorker", component=component, returncode=code)
            if code != 0:
                overall = code
            self.event.emit({"phase": "component_done", "component": component, "returncode": code})
        self.finished_with.emit(overall)


class ProbeWorker(QThread):
    """起子进程跑 voicepack_backend.source_probe，逐行转它的 JSON 事件。

    后端没有按可中断的库调用设计（串行探测里塞着 socket 超时与 deadline），所以走子进程：
    要停就杀进程树，界面不碰它的内部循环，也不在 QThread 里直接 import 后端。
    """

    event = Signal(dict)
    finished_with = Signal(int, str)

    def __init__(self, channels, declared) -> None:
        super().__init__()
        self.channels = tuple(channels)
        self.declared = declared
        self.process: subprocess.Popen | None = None

    def run(self) -> None:  # noqa: D102
        python = ROOT / ".venv" / "Scripts" / "python.exe"
        if not python.is_file():
            # 无自带 .venv 的 worktree（合并演练/CI 检出）回退到当前解释器；但当前
            # 解释器也不可用时仍按「解释器缺失」上报——绝不静默换用一个不存在的路径。
            python = Path(sys.executable)
            if not python.is_file():
                self.event.emit({"phase": "error", "message": "venv python is missing"})
                self.finished_with.emit(1, "")
                return
        command = [str(python), "-u", "-B", "-m", "voicepack_backend.source_probe",
                   "--app-root", str(ROOT)]
        for channel in self.channels:
            command += ["--channels", channel]
        command += ["--declared-environment", self.declared]
        environment = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1",
                           PYTHONDONTWRITEBYTECODE="1")
        try:
            gui_log("worker_start", worker="ProbeWorker", command=command, cwd=str(ROOT),
                    channels=list(self.channels), declared=self.declared)
            process = subprocess.Popen(command, cwd=str(ROOT), stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                       errors="replace", env=environment, bufsize=1,
                                       creationflags=CREATE_NO_WINDOW)
        except OSError as exc:
            self.event.emit({"phase": "error", "message": str(exc)})
            self.finished_with.emit(1, "")
            return
        self.process = process
        assert process.stdout is not None
        report = ""
        for raw in process.stdout:
            line = raw.strip()
            if not line.startswith("{"):
                if line.startswith("报告："):
                    report = line.partition("：")[2].strip()
                elif line:
                    self.event.emit({"phase": "text", "message": line})
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                self.event.emit({"phase": "text", "message": line})
                continue
            if payload.get("phase") == "probe_report":
                report = str(payload.get("path") or "")
            self.event.emit(payload)
        code = process.wait()
        gui_log("worker_exit", worker="ProbeWorker", returncode=code, report=report)
        self.finished_with.emit(code, report)

    def cancel(self) -> None:
        """杀掉整棵树；读循环随 stdout 关闭自然结束，finish 信号照常发。"""
        process = self.process
        if process is not None and process.poll() is None:
            LauncherWindow.kill_tree(process)


class BodyScroll(QScrollArea):
    """滚动区：把内容的偏好高度报成自己的 sizeHint。

    只有这一处需要覆写：实测把 `QTabWidget` / `QPlainTextEdit` 的 sizeHint 也压到
    minimumSizeHint，三档窗口尺寸下正文高度、输出窗高度与滚动条可见性完全不变（外层布局按
    stretch 分配，不吃这两者的 sizeHint），所以不要照抄过来再加两个同名子类。

    QAbstractScrollArea 的默认 sizeHint 只按视口的客套尺寸算，完全不看被滚动的内容 —— 外层布局
    于是以为给它三百多就够，而内容实际要更多，结果窗口装得下也在滚动。报上内容的偏好高度之后，
    布局先按它排，多出来的空间再照 stretch 分；窗口真的小到装不下时仍然滚动（它的最小尺寸没变）。
    """

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        inner = self.widget()
        if inner is None:
            return super().sizeHint()
        frame = 2 * self.frameWidth()
        hint = inner.sizeHint()
        # 内容里有自动换行的说明文字，偏好高度取决于实际宽度：按布局自己那个偏窄的 sizeHint 宽度
        # 去问高度会凭空多要几十像素，于是窗口明明装得下也报"装不下"。这里按当前宽度问一次。
        width = max(self.width() - frame, hint.width())
        height = inner.heightForWidth(width) if inner.hasHeightForWidth() else hint.height()
        return QSize(hint.width() + self.verticalScrollBar().sizeHint().width() + frame,
                     height + frame)


class LauncherWindow(QWidget):
    """调度中心。"""

    def __init__(self) -> None:
        super().__init__()
        self.lang = "zh"
        self.current_component = ""
        # 记住"当前该显示什么状态"，切语言时据此重绘文案，而不是重跑一遍检查。
        # 检查要十一秒，还会起一个子进程，更会把用户正在看的输出清空。
        self.state = {"kind": "checking", "n": 0, "component": "", "stage": ""}
        # 每个组件一块：{"legacy": {"state": "running", "stages": {"download": (done, total, note)}}}
        # 输出窗每次整体重建，所以进度条能原地变长，而不是一行行往下刷。
        self.items: dict[str, dict] = {}
        self.history: list[str] = []
        # 「下载 / 修复」只在确实有活要干时才可点：一切就绪时点它，setup_install 会把
        # 51,647 个文件重新哈希一遍（外加各组件自检与真实探针），白花四到六分钟且什么都没改。
        self.missing_components: list[str] = []
        self.verify_failed = False
        self.verify_files = 0
        self.verify_seconds_total = 0.0
        # 检查阶段的走动条：plan() 是一次性返回的，后端不给每项信号，所以这里用滑动块
        # 表示"正在跑"，而不是编一个假的百分比。
        self.check_tick = 0
        self.checking = False
        self.check_timer = QTimer(self)
        self.check_timer.setInterval(120)
        self.check_timer.timeout.connect(self.tick_check)
        self.workers: list[QThread] = []
        # 所有组件操作共用一名 owner；按钮文案重绘不能改变其生命周期。
        # 核对/探测也会写报告或共用输出，故初版串行，直到 QThread 真正 finished 才放行。
        self._operation: dict | None = None
        # 环境声明：默认「两种都测」，但用系统代理配置预选（见 apply_declaration）。
        # 探测状态只用于画进度块；结论与报告路径都来自子进程的事件。
        self.proxy_present = system_proxy_configured()
        self.pac_present = proxy_channels.pac_configured()
        self.declared = "both"
        self.probe = {"running": False, "sets": {}, "order": [], "done": 0, "total": 0,
                      "reachable": 0, "report": "", "cancelled": False,
                      "bytes_read": 0, "seconds": 0.0}
        self.probe_worker: ProbeWorker | None = None
        # 源选择面板的数据：rank() 的结果加上来源报告的元信息，手调只改这份内存副本，
        # 落到磁盘必须经过「写入选择文件」的确认。
        self.source_sets: list[dict] = []
        self.source_report: dict | None = None
        # 组件选择：requested 是用户要的，selected 是补上依赖之后的（3B 的 component_plan 说了算）。
        self.component_requested = set(component_plan.COMPONENTS)
        self.component_selected = tuple(component_plan.COMPONENTS)
        self.component_added: dict[str, list] = {}
        self.component_states: dict[str, str] = {}
        self.component_note = ""
        self._components_applying = False
        # 关窗竞态的闸门（#12②）：closeEvent 先杀子进程再 wait 线程，但【已经投递到事件队列】的信号
        # 在 wait 返回之后仍会派发一次 —— 那时控件正在销毁。所有写控件的槽第一件事就是看这个标志。
        self._closing = False
        self._close_deadline = 0.0
        self.build()
        self.preselect_declaration()
        self.apply_language()
        # 打开界面不自动检查：检查约十一秒还要起子进程，交给用户点按钮。
        self.idle()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt override
        # 窗口底材质（柔光 + 颗粒）；面板是它上面的半透明浮层。
        painter = QPainter(self)
        theme.paint_backdrop(self, painter)
        painter.end()

    # --- 界面 -----------------------------------------------------------------
    def build(self) -> None:
        self.setObjectName("launcherRoot")
        self.setWindowTitle("Vocalis Studio")
        # 窗口要够大，7 个组件的块才不用翻就能看全；再小也留出可读的底线。
        self.resize(1040, 820)
        # 最小尺寸只保证「标题 + 检查结论 + 环境声明 + 底部动作条」可读，正文（标签页与输出）
        # 装不下就出滚动条。以前这里只写了一个 760x520，而正文的最小高度超过 700：窗口一缩小，
        # Qt 先把每一格按比例压到控件自己的最小值以下，控件又弹回最小值 —— 结果就是表格压在
        # 按钮行上（900x700 实测重叠）。正文可滚动之后，两边不再互相挤。
        self.setMinimumSize(760, 520)
        theme.apply_style(self, STYLE)

        outer = QVBoxLayout(self)
        # 分区靠留白，不靠边框容器：区块之间 xl（24），组内 s（8）。
        outer.setContentsMargins(theme.space("xl"), theme.space("l"),
                                 theme.space("xl"), theme.space("l"))
        outer.setSpacing(theme.space("xl"))

        # ① 标题 + 环境检查结论：开窗就要看见，所以留在滚动区外面。
        header = QVBoxLayout()
        header.setSpacing(theme.space("s"))
        self.title = QLabel()
        self.title.setObjectName("title")
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.addWidget(self.title)
        title_row.addStretch(1)
        header.addLayout(title_row)

        head = QHBoxLayout()
        head.setSpacing(theme.space("s"))
        self.status = QLabel()
        head.addWidget(self.status)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.setTextVisible(False)
        head.addWidget(self.bar, 1)
        self.badge = QLabel("")
        self.badge.setObjectName("badge")
        head.addWidget(self.badge)
        header.addLayout(head)
        outer.addLayout(header)

        # ② 环境声明 + 网络检测：声明就是这次探测的前提，两者不分在两个地方点。
        declare_block = QVBoxLayout()
        declare_block.setSpacing(theme.space("s"))
        declare = QHBoxLayout()
        declare.setSpacing(theme.space("s"))
        self.declare_title = QLabel()
        declare.addWidget(self.declare_title)
        # clicked 而不是 toggled：程序里 setChecked() 也会发 toggled，用 clicked 才不会自己拐回去。
        self.declare_buttons: dict[str, QRadioButton] = {}
        for kind in DECLARATIONS:
            radio = QRadioButton()
            radio.clicked.connect(lambda _=False, value=kind: self.set_declaration(value))
            declare.addWidget(radio)
            self.declare_buttons[kind] = radio
        declare.addStretch(1)

        self.probe_button = QPushButton()
        self.probe_button.setObjectName("ghost")
        self.probe_button.clicked.connect(self.run_probe)
        declare.addWidget(self.probe_button)

        self.probe_cancel_button = QPushButton()
        self.probe_cancel_button.setObjectName("ghost")
        self.probe_cancel_button.setEnabled(False)
        self.probe_cancel_button.clicked.connect(self.cancel_probe)
        declare.addWidget(self.probe_cancel_button)
        declare_block.addLayout(declare)

        self.declare_hint = QLabel("")
        self.declare_hint.setObjectName("hint")
        self.declare_hint.setWordWrap(True)
        declare_block.addWidget(self.declare_hint)
        outer.addLayout(declare_block)

        # ③ 源与组件（标签页 + 表格 + 工具按钮）：正文里唯一可能装不下的一块，所以给它滚动。
        #    装得下就铺满，装不下整块滚动 —— 这是小窗口下不再互相压住的关键。
        body = QVBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        # 三个新面板（源选择 / 组件选择）走标签页，控制台保持原样常驻：
        # 安装时的实时输出是既有契约，不能被折进标签里看不见。
        self.tabs = QTabWidget()
        self.source_tab = self._build_source_tab()
        self.tabs.addTab(self.source_tab, self.text("tab_sources"))
        self.component_tab = self._build_component_tab()
        self.tabs.addTab(self.component_tab, self.text("tab_components"))
        body.addWidget(self.tabs, 1)

        self.body = QWidget()
        self.body.setLayout(body)
        self.body_scroll = BodyScroll()
        self.body_scroll.setObjectName("bodyScroll")
        self.body_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.body_scroll.setWidget(self.body)
        self.body_scroll.setWidgetResizable(True)
        # 横向永远不滚：正文宽度跟着视口，出现横向滚动条只会让表格被切掉。
        self.body_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # setWidget 会把内容标记成 autoFillBackground + Window 角色，于是整块正文被刷成系统灰，
        # 窗口底那层柔光材质就没了。这里显式退回透明，让正文继续浮在材质上。
        self.body.setAutoFillBackground(False)
        # 3:1 —— 多出来的高度先给正文（表格要看得见），输出窗按它自己的最小尺寸起步。
        outer.addWidget(self.body_scroll, 3)

        # ④ 输出：常驻在滚动区外面。安装时每 120 毫秒刷一次进度，正是要盯着看的东西，
        #    不能藏到需要滚动才看见的地方。
        output = QVBoxLayout()
        output.setSpacing(theme.space("s"))
        self.list_title = QLabel()
        output.addWidget(self.list_title)
        # 终端窗：模仿 cmd 的观感，安装器子进程的每一行输出都追加到这里
        self.console = QPlainTextEdit()
        self.console.setObjectName("console")
        self.console.setReadOnly(True)
        self.console.setMaximumBlockCount(4000)
        # 终端窗等宽族走 theme 的解析链（Cascadia Mono → Consolas → Courier New），
        # 与主程序 QSS 的等宽段同源；不在本文件再硬编码单族。
        self.console.setFont(QFont(theme.qss_mono_family(), 10))
        self.console.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        output.addWidget(self.console, 1)

        self.log = QLabel("")
        self.log.setWordWrap(True)
        output.addWidget(self.log)
        outer.addLayout(output, 1)

        # ⑤ 动作条：常驻在窗口底部。
        footer = QVBoxLayout()
        footer.setSpacing(theme.space("s"))
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        theme.apply_style(line, "color:#EEEEEE;")
        footer.addWidget(line)

        buttons = QHBoxLayout()
        buttons.setSpacing(theme.space("s"))
        # 二级：状态类动作，最多这两个戴着控件边框。
        self.recheck_button = QPushButton()
        self.recheck_button.setObjectName("secondary")
        self.recheck_button.clicked.connect(self.recheck)
        buttons.addWidget(self.recheck_button)

        # 三级：绝大多数时候都是禁用的（只有检查发现缺失或核对失败才开放），所以无边框。
        self.install_button = QPushButton()
        self.install_button.setObjectName("ghost")
        self.install_button.clicked.connect(self.install)
        buttons.addWidget(self.install_button)

        # 检查只做快速确认；这个按钮才逐个文件核对每个组件的部署清单。
        self.verify_button = QPushButton()
        self.verify_button.setObjectName("secondary")
        self.verify_button.clicked.connect(self.run_verify)
        buttons.addWidget(self.verify_button)
        self.package_button = QPushButton("导入组件包…")
        self.package_button.setObjectName("ghost")
        self.package_button.clicked.connect(self.open_tool_packages)
        buttons.addWidget(self.package_button)
        buttons.addStretch(1)

        self.lang_button = QPushButton()
        self.lang_button.setObjectName("ghost")
        self.lang_button.clicked.connect(self.toggle_language)
        buttons.addWidget(self.lang_button)

        # 一级：整屏唯一的主按钮（accent 实心），永远在最右下。
        self.start_button = QPushButton()
        self.start_button.setObjectName("primary")
        self.start_button.clicked.connect(self.launch_app)
        buttons.addWidget(self.start_button)
        footer.addLayout(buttons)
        outer.addLayout(footer)

        theme.apply_style(self, STYLE)
        self._attach_shortcuts()
        self._apply_tab_order()
        # 初始焦点给「重新检查」而不是主题按钮：标题行那个小按钮是工具，不是主操作，
        # 一打开界面就戴着焦点环会让人以为它被选中了。
        self.recheck_button.setFocus()

    # --- 键盘（P1-5） ------------------------------------------------------------

    def _attach_shortcuts(self) -> None:
        """Ctrl+1 / Ctrl+2 切两个标签页；Esc 与 Enter 都不绑（理由见 TAB_KEYS 上方注释）。

        用 WindowShortcut：只在本窗口活动时生效，不会抢消息框／文件对话框的按键。
        """
        self._shortcuts: list[QShortcut] = []
        for index, text in enumerate(TAB_KEYS):
            shortcut = QShortcut(QKeySequence(text), self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(lambda index=index: self.tabs.setCurrentIndex(index))
            self._shortcuts.append(shortcut)

    def _apply_tab_order(self) -> None:
        """把底部动作条钉成屏幕顺序：重新检查 → 下载/修复 → 全量核对 → 语言 → 启动应用。

        中间那格 `addStretch` 不是控件，Qt 的默认链已经按创建顺序走；显式写出来是为了
        以后有人往这一排里加按钮时不会悄悄跳回起点。
        """
        chain = [self.recheck_button, self.install_button, self.verify_button,
                 self.lang_button, self.start_button]
        for first, second in zip(chain, chain[1:]):
            QWidget.setTabOrder(first, second)

    def _tab_tooltips(self) -> None:
        """标签页的 tooltip = 当前语言的页名 + 快捷键（换语言后要重算）。"""
        for index, text in enumerate(TAB_KEYS):
            if index < self.tabs.count():
                self.tabs.setTabToolTip(index, self._with_key(self.tabs.tabText(index), text))

    def _with_key(self, label: str, keys: str) -> str:
        return ("%s（%s）" if self.lang == "zh" else "%s (%s)") % (label, keys)

    def _build_source_tab(self) -> QWidget:
        """源选择面板：一棵按候选集合分组的表，加四个改顺序/通道的动作。"""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, theme.space("s"), 0, 0)
        layout.setSpacing(theme.space("s"))

        self.src_hint_label = QLabel()
        self.src_hint_label.setObjectName("hint")
        self.src_hint_label.setWordWrap(True)
        layout.addWidget(self.src_hint_label)
        self.src_status = QLabel()
        self.src_status.setWordWrap(True)
        layout.addWidget(self.src_status)

        self.src_tree = QTreeWidget()
        self.src_tree.setColumnCount(len(SOURCE_COLUMNS))
        self.src_tree.setRootIsDecorated(True)
        self.src_tree.setMinimumHeight(TABLE_MIN_HEIGHT)
        self.src_tree.header().setSectionResizeMode(1, QHeaderView.Stretch)
        self.src_tree.currentItemChanged.connect(lambda *_args: self._update_source_buttons())
        layout.addWidget(self.src_tree, 1)

        # 表格与它的工具按钮是一组：组内间距比组间小，才读得出这排按钮管的是上面那张表。
        actions = QHBoxLayout()
        actions.setSpacing(theme.space("s"))
        self.src_buttons = {}
        for key, handler in (("src_move_up", self.move_source_up),
                             ("src_move_down", self.move_source_down),
                             ("src_use_channel", self.use_row_channel),
                             ("src_reset", self.reset_source_order),
                             ("src_write", self.write_selection_file),
                             ("src_reload", self.reload_latest_report)):
            button = QPushButton()
            button.setObjectName("ghost")
            button.clicked.connect(handler)
            actions.addWidget(button)
            self.src_buttons[key] = button
        actions.addStretch(1)
        layout.addLayout(actions)

        self.src_apply_check = QCheckBox()
        self.src_apply_check.setToolTip(self.text("src_written_tip"))
        layout.addWidget(self.src_apply_check)
        # 没有数据时写入/调整就该是灰的，而不是等用户点了才发现面板是空的。
        self._update_source_buttons()
        return page

    def _build_component_tab(self) -> QWidget:
        """组件选择面板：一行一个组件，取消后被依赖项自动带回并写明原因。"""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, theme.space("s"), 0, 0)
        layout.setSpacing(theme.space("s"))

        self.cmp_hint_label = QLabel()
        self.cmp_hint_label.setObjectName("hint")
        self.cmp_hint_label.setWordWrap(True)
        layout.addWidget(self.cmp_hint_label)

        presets = QHBoxLayout()
        presets.setSpacing(theme.space("s"))
        self.cmp_preset_label = QLabel()
        presets.addWidget(self.cmp_preset_label)
        self.cmp_preset_buttons = {}
        # 用 clicked 不用 toggled/pressed：只读状态，按下即套用，不保持按下视觉。
        for key in component_plan.PRESETS:
            button = QPushButton()
            button.setObjectName("ghost")
            button.clicked.connect(lambda _=False, value=key: self.apply_component_preset(value))
            presets.addWidget(button)
            # Old preset keys remain callable for saved launcher state, but the
            # interface no longer advertises unsupported per-model installs.
            if key != "full":
                button.hide()
            self.cmp_preset_buttons[key] = button
        presets.addStretch(1)
        layout.addLayout(presets)

        self.cmp_tree = QTreeWidget()
        self.cmp_tree.setColumnCount(len(COMPONENT_COLUMNS))
        self.cmp_tree.setRootIsDecorated(False)
        self.cmp_tree.setMinimumHeight(TABLE_MIN_HEIGHT)
        self.cmp_tree.header().setSectionResizeMode(1, QHeaderView.Stretch)
        self.cmp_tree.header().setSectionResizeMode(4, QHeaderView.Stretch)
        self.cmp_tree.itemChanged.connect(self.on_component_toggle)
        layout.addWidget(self.cmp_tree, 1)

        self.cmp_status = QLabel()
        self.cmp_status.setWordWrap(True)
        layout.addWidget(self.cmp_status)
        self.refresh_components()
        return page

    def text(self, key: str, **fields) -> str:
        table = ZH if self.lang == "zh" else EN
        value = table.get(key, key)
        return value.format(**fields) if fields else value

    def component_label(self, name: str) -> str:
        table = COMPONENT_LABEL if self.lang == "zh" else COMPONENT_LABEL_EN
        return table.get(name, name)

    def apply_language(self) -> None:
        self.setWindowTitle(self.text("title"))
        self.title.setText(self.text("title"))
        self.recheck_button.setText(self.text("recheck"))
        self.install_button.setText(self.text("install"))
        self.verify_button.setText(self.text("verify"))
        self.start_button.setText(self.text("start"))
        self.lang_button.setText(self.text("lang"))
        self.list_title.setText(self.text("console_title"))
        self.declare_title.setText(self.text("declare_title"))
        table = DECLARATION_LABEL if self.lang == "zh" else DECLARATION_LABEL_EN
        for kind, radio in self.declare_buttons.items():
            radio.setText(table[kind])
        self.probe_button.setText(self.text("probe"))
        self.probe_cancel_button.setText(self.text("probe_cancel"))
        self.tabs.setTabText(0, self.text("tab_sources"))
        self.src_hint_label.setText(self.text("src_hint"))
        self.src_tree.setHeaderLabels([self.text(key) for key in SOURCE_COLUMNS])
        for key, button in self.src_buttons.items():
            button.setText(self.text(key))
        self.src_apply_check.setText(self.text("src_apply"))
        self.tabs.setTabText(1, self.text("tab_components"))
        self.cmp_hint_label.setText(self.text("cmp_hint"))
        self.cmp_preset_label.setText(self.text("cmp_preset"))
        for key, button in self.cmp_preset_buttons.items():
            button.setText(self.text("preset_" + key))
        self.cmp_tree.setHeaderLabels([self.text(column) for column in COMPONENT_COLUMNS])
        # 标签页 tooltip 里写着页名 + Ctrl+1/2，页名换了要一起换。
        self._tab_tooltips()
        # 组件行整行重画：文案（组件名、说明、状态）都随语言变，而选择状态存在成员里不受影响。
        self.refresh_components()
        self.update_declaration_hint()
        self.render_state()
        self.update_buttons()

    def set_badge(self, text: str, state: str) -> None:
        """徽章 = 一个短状态词 + 颜色。状态行负责细节，徽章只表明状态。"""
        self.badge.setText(text)
        self.badge.setProperty("state", state)
        self.badge.style().unpolish(self.badge)
        self.badge.style().polish(self.badge)

    def render_state(self) -> None:
        """按记住的状态重绘状态行与徽章（切语言时用，不重跑检查）。"""
        # 主按钮的可用性与 tooltip 读的是同一份状态，所以跟着状态一起刷新。
        self.update_start_button()
        kind = self.state["kind"]
        if kind == "idle":
            self.status.setText(self.text("idle"))
            self.set_badge(self.text("state_idle"), "idle")
            return
        if kind == "checking":
            self.status.setText(self.text("checking"))
            self.set_badge(self.text("state_checking"), "busy")
            return
        if kind == "probing":
            # 数字来自 self.probe（事件里带的），状态行只按当前语言现渲染，切语言不会停在旧文案上。
            self.status.setText(self.text("probe_running", done=self.probe["done"],
                                          total=self.probe["total"]))
            self.set_badge(self.text("state_probing"), "busy")
            return
        if kind == "installing":
            # 组件名与阶段都按当前语言【现渲染】：状态里存的是原始键而不是成品字符串，
            # 所以在部署过程中切语言，这半句也会跟着变。
            phase = self.component_label(self.state.get("component", ""))
            if self.state.get("stage"):
                phase = (phase + " / " + self.state["stage"]) if phase else self.state["stage"]
            self.status.setText(self.text("installing", phase=phase))
            self.set_badge(self.text("state_installing"), "busy")
            return
        if kind == "missing":
            self.status.setText(self.text("missing", n=self.state["n"]))
            self.set_badge(self.text("state_missing", n=self.state["n"]), "bad")
        else:
            self.status.setText(self.text("ready"))
            self.set_badge(self.text("state_ready"), "ok")

    def toggle_language(self) -> None:
        self.lang = "en" if self.lang == "zh" else "zh"
        # 只换文案：不重跑检查、不清输出窗。已打印的历史行保持原样（它本来就是日志）。
        self.apply_language()

    # --- 检查 -----------------------------------------------------------------
    # --- 终端窗渲染 -----------------------------------------------------------
    def refresh_console(self) -> None:
        """把所有条目与历史行【整体重建】。

        追加式日志刷不了进度条（一条要原地变长），所以这里按状态重建整段文本：
        历史行是子进程的原始输出，条目区是每个组件一块，块里每个阶段一条进度条。
        """
        if self._closing:
            return
        lines = list(self.history)
        blocks = []
        if self.checking:
            # 走动条：一个固定宽度的实心块在轨道里从左滑到右，再回绕。
            width = BAR_WIDTH
            span = 8
            start = (self.check_tick % (width + span * 2)) - span
            head = max(0, min(width - span, start))
            bar = "[" + "·" * head + "█" * span + "·" * (width - head - span) + "]"
            blocks.append("== %s ==\n   %s %s" % (self.text("check_block"), bar,
                                                  self.text("check_running")))
        if self.probe["order"]:
            # 探测块在组件块之前：跑完之后它仍是可读的结果摘要，不必翻历史。
            blocks.append(self.probe_block_text())
        for component in COMPONENT_ORDER:
            info = self.items.get(component)
            if info is None:
                continue
            block = ["== %s ==" % self.component_label(component)]
            state = info.get("state", "pending")
            if state == "pending":
                block.append("   %s" % self.text("item_pending"))
            elif state == "noreceipt":
                # 没有逐文件回执：如实说明靠什么验证，不假装核对过
                block.append("   %s" % self.text("item_noreceipt"))
            elif state == "missing":
                # touch(state="missing") 的三个来源：快速检查发现标记不在、plan() 判定组件未装、
                # 全量核对某个组件失败。三者都意味着「点下载 / 修复会补上」，不是错误终态。
                block.append("   [ !! ] %s" % self.text("item_missing"))
            elif state == "running" and not info.get("stages"):
                block.append("   %s" % self.text("item_running"))
            elif state == "done":
                seconds = info.get("seconds")
                extra = self.text("item_seconds", s="%.1f" % seconds) if isinstance(seconds, (int, float)) else ""
                block.append("   [ ok ] %s%s" % (self.text("item_done"), extra))
            for stage in COMPONENT_STAGES:
                if stage not in info.get("stages", {}):
                    continue
                done, total, detail = info["stages"][stage]
                percent = (done * 100.0 / total) if total else 0.0
                label = self.text("stage_" + stage)
                line = "   %-4s %s %5.1f%%" % (label, bar_text(done, total), percent)
                if detail:
                    line += "   %s" % detail
                block.append(line)
            blocks.append("\n".join(block))
        if lines and blocks:
            lines.append("")
        for index, block in enumerate(blocks):
            if index:
                lines.append("")
            lines.append(block)
        # 滚动位置：只有本来就在底部时才跟着走，否则保持用户翻到的位置。
        # 检查期间每 120 毫秒刷新一次，早先无条件的 setValue(maximum) 会把想往上翻的人
        # 一次次拽回底部 —— 表现就是"没法上下滑动"。
        scrollbar = self.console.verticalScrollBar()
        was_at_bottom = scrollbar.value() >= scrollbar.maximum() - 4
        previous = scrollbar.value()
        self.console.setPlainText("\n".join(lines))
        if was_at_bottom:
            scrollbar.setValue(scrollbar.maximum())
        else:
            scrollbar.setValue(min(previous, scrollbar.maximum()))

    def tick_check(self) -> None:
        """检查时每 120 毫秒推一格走动条。"""
        if self._closing:
            return
        if not self.checking:
            return
        self.check_tick += 1
        self.refresh_console()

    def log_line(self, line: str) -> None:
        """子进程的原始输出：进历史区，随后整体重建。"""
        if self._closing:
            return
        self.history.append(line)
        if len(self.history) > 400:
            del self.history[:-400]
        self.refresh_console()

    def touch(self, component: str, *, state: str | None = None, seconds: float | None = None,
              stage: str | None = None, done: int | None = None, total: int | None = None,
              detail: str = "") -> None:
        """更新某个组件的状态/阶段进度，然后重画。"""
        if not component:
            return
        info = self.items.setdefault(component, {"state": "pending", "stages": {}})
        if state:
            info["state"] = state
        if seconds is not None:
            info["seconds"] = seconds
        if stage:
            previous = info["stages"].get(stage, (0, 0, ""))
            info["stages"][stage] = (
                done if done is not None else previous[0],
                total if total else previous[1],
                detail or previous[2],
            )
        self.refresh_console()

    def busy_note(self) -> str:
        """后台有没有任务在跑，以及该对用户说的那句话（空串 = 没有）。

        只读现有状态字段：checking、probe["running"]、state，以及部署/核对期间被锁住的
        「重新检查」按钮本身 —— 不为按钮状态再立一个标志位，也不为此开定时器。
        """
        if self.checking:
            return self.text("start_busy_checking")
        if self.probe["running"]:
            return self.text("start_busy_probing", done=self.probe["done"], total=self.probe["total"])
        if not self.recheck_button.isEnabled():
            # 安装与全量核对都会锁住「重新检查」，状态里记着当前组件与阶段，直接拿来当上下文。
            phase = self.component_label(self.state.get("component", ""))
            if self.state.get("stage"):
                phase = (phase + " / " + self.state["stage"]) if phase else self.state["stage"]
            return self.text("start_busy_task", phase=phase) if phase \
                else self.text("start_busy_task_generic")
        return ""

    def update_start_button(self) -> None:
        """一级按钮：没有后台任务才可点；禁用时把「谁占着它」写进 tooltip。

        「下载 / 修复」的禁用原因也在这里刷新 —— 它由 install()/run_verify()/run_probe() 直接
        锁掉，不走 update_buttons() 的那条 needs_work 判断。
        """
        if self._closing:
            return
        note = self.busy_note()
        self.start_button.setEnabled(not note)
        self.start_button.setToolTip(note or self.text("start_tip"))
        if note:
            self.install_button.setToolTip(self.text(
                "install_tip_checking" if self.checking else "install_tip_busy"))

    def update_buttons(self) -> None:
        """按当前状态决定「下载 / 修复」能不能点。

        只有 ① 检查发现缺失/冲突，或 ② 全量核对失败 时才让它可点。
        这两条之外点它只会白核对几分钟 —— 所以未检查、检查中、一切就绪时都禁用。
        """
        if self._closing:
            return
        busy = self._operation is not None
        needs_work = bool(self.missing_components) or self.verify_failed
        self.install_button.setEnabled(needs_work and not busy)
        self.recheck_button.setEnabled(not busy)
        self.verify_button.setEnabled(not busy)
        self.probe_button.setEnabled(not busy)
        self.probe_cancel_button.setEnabled(
            busy and self._operation["kind"] == "probe" and self.probe["running"]
            and not self.probe["cancelled"])
        if self.busy_note():
            self.install_button.setToolTip(self.text(
                "install_tip_checking" if self.checking else "install_tip_busy"))
        else:
            self.install_button.setToolTip(
                self.text("install_tip_ready") if needs_work else self.text("install_tip_idle"))
        self.package_button.setEnabled(not busy)
        self.update_start_button()

    def _claim_operation(self, kind: str):
        """按钮禁用之外的 slot 守卫：直接调用、双击和迟到事件均不能重入。"""
        if self._closing or self._operation is not None:
            return None
        owner = object()
        self._operation = {"owner": owner, "kind": kind, "recheck": False, "reported": False}
        self.update_buttons()
        return owner

    def _accept_operation_event(self, terminal=False) -> bool:
        """保持 QObject bound-slot 连接，依据真实 sender 拒绝前一名 owner 的迟到信号。"""
        worker = self.sender()
        if worker is None:  # 直接调用用于只读状态刷新与既有界面测试
            return True
        if self._operation is None or self._operation.get("worker") is not worker:
            return False
        if terminal:
            self._operation["reported"] = True
        return True

    def _start_owned_worker(self, owner, factory, channels) -> None:
        """所有启动失败也释放 owner；结果信号不是线程已退出的证明。"""
        worker = None
        try:
            worker = factory()
            # QThread 对象由 GUI 线程创建并归窗口所有；不能仅靠临时 Python 引用的
            # 回收顺序决定原生对象何时销毁（finished 投递和 TestCase/窗口析构可交错）。
            worker.setParent(self)
            worker._launcher_owner = owner
            self._operation["worker"] = worker
            for name, callback in channels:
                if name in ("event", "finished_with"):
                    getattr(worker, name).connect(
                        _gui_log_channel(self._operation["kind"], name))
                getattr(worker, name).connect(callback)
            worker.finished.connect(self._worker_finished)
            worker.finished.connect(worker.deleteLater)
            self.workers.append(worker)
            if self._operation["kind"] == "probe":
                self.probe_worker = worker
            worker.start()
        except Exception as exc:
            self.log_line("  [FAIL] %s" % str(exc)[:200])
            self._operation["reported"] = True
            self.stop_check()
            self.probe["running"] = False
            # 启动失败不会有任何结果槽来复位走动条；留着就是永久动画。
            self.bar.setRange(0, 100)
            self.bar.setValue(0)
            self._operation_finished(owner, worker)

    @Slot()
    def _worker_finished(self) -> None:
        worker = self.sender()
        self._operation_finished(getattr(worker, "_launcher_owner", None), worker)

    def _operation_finished(self, owner, worker) -> None:
        # 刚结束的这一次子进程操作**可能**改写了 tool/gsv 布局（gsv_profile.json、
        # 组件清单、runtime_selection.json）。本进程之前缓存的 Bundle 是按旧磁盘实况算的，
        # 从这里起的任何一次解析都必须重算——缓存键已覆盖这些入口，但正确性不押时间粒度。
        # 放在最前面而不是 owner 判定之后：owner 已被替换的迟到 finished 同样真的写过盘。
        bundles.invalidate_cache()
        if worker in self.workers:
            self.workers.remove(worker)
        # 旧线程的 finished 永远不能解锁后来的任务。
        if self._operation is None or self._operation["owner"] is not owner:
            return
        recheck = self._operation["recheck"]
        reported = self._operation["reported"]
        kind = self._operation["kind"]
        self._operation = None
        if self._closing:
            return
        if kind == "check":
            self.stop_check()
        elif kind == "probe":
            self.probe["running"] = False
            self.probe_worker = None
        if not reported:
            self.log_line("  [FAIL] %s" % self.text("operation_no_result"))
            self.state = {"kind": "idle", "n": 0, "component": "", "stage": ""}
            self.render_state()
            # 没有任何结果槽跑过：走动条还停在安装开始时的 0,0 不定档。
            self.bar.setRange(0, 100)
            self.bar.setValue(0)
        self.update_buttons()
        if recheck:
            self.recheck()

    def idle(self) -> None:
        """打开界面时【什么都不查】：不跑 plan()、不起子进程、不走动条。

        检查要十一秒，一开窗就自己跑起来很烦 —— 等用户点「重新检查」再开始。
        """
        self.checking = False
        self.check_timer.stop()
        self.state = {"kind": "idle", "n": 0, "component": "", "stage": ""}
        self.render_state()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.history = []
        for component in COMPONENT_ORDER:
            self.items[component] = {"state": "pending", "stages": {}}
        self.missing_components = []
        self.verify_failed = False
        self.update_buttons()
        self.log_line("  %s" % self.text("idle_hint"))

    def recheck(self) -> None:
        if self._closing:
            return
        owner = self._claim_operation("check")
        if owner is None:
            return
        self.state = {"kind": "checking", "n": 0, "component": "", "stage": ""}
        self.render_state()
        self.bar.setRange(0, 0)
        self.history = []
        self.checking = True
        self.check_tick = 0
        self.check_timer.start()
        # 检查期间与检查结论出来之前，「下载 / 修复」都不可点
        self.missing_components = []
        self.update_buttons()
        for component in COMPONENT_ORDER:
            self.items[component] = {"state": "pending", "stages": {}}
        # 重新检查意味着组件状态要重新填；留着上一轮的结论会让面板显示过期结果。
        self.component_states = {}
        self.refresh_components()
        self.log_line("== %s ==" % self.text("recheck"))
        self._start_owned_worker(owner, CheckWorker,
                                 (("quick", self.on_quick), ("detailed", self.on_detailed),
                                  ("failed", self.on_check_failed)))

    @Slot(int, list)
    def on_quick(self, missing: int, rows: list) -> None:
        if self._closing:
            return
        if not self._accept_operation_event(terminal=False):
            return
        self.bar.setRange(0, 100)
        self.bar.setValue(100 if not missing else 0)
        self.state = {"kind": "missing" if missing else "ready", "n": missing,
                      "component": "", "stage": ""}
        self.render_state()
        for label, ok in rows:
            if not ok:
                name = MARKER_LABEL.get(label, label) if self.lang == "zh" else label
                self.log_line("  [MISS] %s" % name)
        # 7-Zip 不在 plan() 的组件表里，但它确实是一个已部署组件（有自己的部署清单），
        # 所以用它的标记来定这一块的状态，否则那一块会永远停在「等待中」。
        seven = dict(rows).get("7-Zip extractor")
        if seven is not None:
            self.touch("7zip", state="done" if seven else "missing")
        # V5 语言资源同样用标记立刻定状态：它的清单文件在不在，一眼就能看出来，
        # 不用等 plan()（那 278 个源码文件要十几秒）。
        language = dict(rows).get("language resources")
        if language is not None:
            self.touch("v5_language", state="done" if language else "missing")
        if not missing:
            self.log_line("  %s" % self.text("quick_ok", n=len(rows)))
        else:
            self.log_line("  %s" % self.text("quick_bad"))
        self.log.setText(self.text("detail_running"))

    def stop_check(self) -> None:
        self.checking = False
        self.check_timer.stop()
        # 检查一结束（成功、失败、还是被关掉）就要把一级按钮从「检查中」的禁用里放出来。
        # 放在这里而不是各调用点补：on_check_failed 走不到 update_buttons，缺 venv 的机器上
        # 检查会一直失败，那时用户最需要「启动应用」，却被永久禁着。
        self.update_buttons()
        self.refresh_console()

    @Slot(list)
    def on_detailed(self, entries: list) -> None:
        if self._closing:
            return
        if not self._accept_operation_event(terminal=True):
            return
        self.stop_check()
        missing = []
        for entry in entries:
            component = str(entry.get("component"))
            status = str(entry.get("status"))
            self.component_states[component] = status
            if status == "installed":
                self.touch(component, state="done")
            else:
                missing.append(component)
                self.touch(component, state="missing")
                if entry.get("reason"):
                    self.log_line("  [%s] %s（%s）" % (status.upper(), self.component_label(component),
                                                      entry.get("reason")))
        self.refresh_components()
        self.log.setText(self.text("detail_done"))
        self.missing_components = missing
        self.update_buttons()

    @Slot(str)
    def on_check_failed(self, message: str) -> None:
        if self._closing:
            return
        if not self._accept_operation_event(terminal=True):
            return
        self.stop_check()
        self.log_line("  [warn] %s" % message[:200])
        self.log.setText(message[:200])

    # --- 部署 -----------------------------------------------------------------
    def install_arguments(self) -> list:
        """把界面上的两个决定翻译成安装器的参数：用不用选好的源、装哪些组件。

        默认什么都不加 —— 与今天的 setup_install 行为完全一致。
        """
        arguments = []
        if self.src_apply_check.isChecked():
            arguments.append("--use-probe")
        arguments += self.component_arguments()
        return arguments

    def install(self) -> None:
        owner = self._claim_operation("install")
        if owner is None:
            return
        self.install_button.setEnabled(False)
        self.recheck_button.setEnabled(False)
        # 第一个事件到达前的这一小段也要锁住主按钮：busy_note 看的正是「重新检查」是否被锁。
        self.update_start_button()
        self.bar.setRange(0, 0)
        self.history = []
        for component in COMPONENT_ORDER:
            info = self.items.setdefault(component, {"state": "pending", "stages": {}})
            info["state"] = "pending"
            info["stages"] = {}
            info.pop("seconds", None)
        self.refresh_console()
        self._start_owned_worker(owner, lambda: InstallWorker(self.install_arguments()),
                                 (("event", self.on_event),
                                  ("finished_with", self.on_install_done)))

    def set_installing(self, component: str, stage: str = "") -> None:
        """部署中的状态行：只记原始键（组件名 + 阶段），显示时才按语言渲染。"""
        self.state = {"kind": "installing", "n": 0, "component": component, "stage": stage}
        self.render_state()

    @Slot(dict)
    def on_event(self, event: dict) -> None:
        if self._closing:
            return
        if not self._accept_operation_event(terminal=False):
            return
        phase = str(event.get("phase", ""))
        component = str(event.get("component", ""))
        detail = event.get("detail") if isinstance(event.get("detail"), dict) else {}
        inner = str(detail.get("phase", ""))
        # component_progress 不带 component：组件名只在 step_started 里给一次，所以记住它，
        # 直到 step_done 为止。否则进度事件会显示成一个没有归属的状态行。
        if phase == "step_started" and component:
            self.current_component = component
        if phase in {"step_done", "failed"}:
            self.current_component = ""
        if not component:
            component = self.current_component
        # 进度数字有四种来源，真实事件里都出现过：
        #   detail.bytes (whisper 的按文件下载) / detail.completed_bytes (ffmpeg)
        #   detail.completed + detail.total (extract_group 的按段) / 顶层 completed + total (核对)
        total = (detail.get("total_bytes") or detail.get("total") or event.get("total") or 0)
        done = (detail.get("completed_bytes") or detail.get("bytes") or detail.get("completed")
                or event.get("bytes") or event.get("completed") or 0)
        if total:
            self.bar.setRange(0, 100)
            self.bar.setValue(int(done * 100 / total))
        label = self.component_label(component)
        if phase == "step_started":
            self.set_installing(component or label)
            self.touch(component, state="running")
        elif phase == "step_done":
            self.touch(component, state="done", seconds=event.get("seconds"))
            self.set_installing("")
        elif phase == "low_space":
            # 后端的语义是【只提示、不阻断】（真满会在下载/解压时以明确错误暴露）。它的 message
            # 是硬编码中文，界面按当前语言自己渲染，两个数字统一走 size_text 的 GiB。
            self.log_line("  [warn] %s" % self.text(
                "low_space", free=self.size_text(event.get("free") or 0),
                suggested=self.size_text(event.get("suggested") or 0)))
        elif inner:
            self.set_installing(component, inner)
            stage = PHASE_TO_STAGE.get(inner)
            if stage:
                note = ""
                if inner == "download":
                    relative = detail.get("relative")
                    note = str(relative) if relative else ""
                    if total:
                        note = ("%s  %.2f / %.2f GiB" % (note, done / 1024 ** 3, total / 1024 ** 3)).strip()
                elif inner == "extract_group":
                    group = detail.get("group")
                    note = "segment %s (%s/%s)" % (group, detail.get("completed"), detail.get("total"))
                    if detail.get("returncode"):
                        note = "%s  rc=%s" % (note, detail.get("returncode"))
                elif inner == "extract_parallel_done":
                    note = "parallel %ss / total %ss" % (detail.get("parallel_seconds"),
                                                         detail.get("total_seconds"))
                elif inner == "extract_parallel_failed":
                    failures = detail.get("failures") or []
                    note = "parallel failed: %s" % (
                        detail.get("error") or "%d group(s) reported" % len(failures))
                self.touch(component, state="running", stage=stage, done=done, total=total, detail=note)
            # 并发解压的失败只出现在【嵌套】事件里：detail.phase 非空，末尾的兜底分支抓不到，
            # 不在这里打就等于把 error / failures / tail 全部咽掉。
            if inner == "extract_parallel_failed":
                error = str(detail.get("error") or "")
                if error:
                    self.log_line("  [warn] parallel extract stopped: %s" % error[:300])
                for entry in detail.get("failures") or []:
                    # (group, returncode) 是后端的形状；这里不按形状赌，界面不能因为一条异常
                    # 记录在事件循环里抛出来。
                    parts = list(entry) if isinstance(entry, (list, tuple)) else [entry]
                    self.log_line("  [warn] group %s rc=%s"
                                  % (parts[0], parts[1] if len(parts) > 1 else "?"))
            elif inner == "extract_group" and detail.get("returncode"):
                self.log_line("  [FAIL] group %s rc=%s"
                              % (detail.get("group"), detail.get("returncode")))
                # 子进程日志的尾巴是多行文本，而输出窗设了不换行 —— 压成一行，并且保住末尾
                # （tail_text：失败原因在最后几行，从头截正好把它切掉）。
                tail = tail_text(detail.get("tail") or "")
                if tail:
                    self.log_line("         %s" % tail)
            elif inner in {"extract_redundant_skipped", "extract_denied_skipped"}:
                # 系统已有的运行时 DLL 不落盘 / 被安全软件拒写的执行映像跳过——都必须让用户
                # 看见；完整清单在后端 report 与 av-skipped.json 里，这里报数量与前几个名字。
                names = [str(name).replace("\\", "/").rsplit("/", 1)[-1]
                         for name in (detail.get("files") or [])]
                self.log_line("  [skip] %s" % self.text(
                    "av_skipped_system" if inner == "extract_redundant_skipped" else "av_skipped_denied",
                    count=detail.get("count") or len(names),
                    sample="、".join(names[:3]) + ("…" if len(names) > 3 else "")))
            elif inner == "runtime_import_degraded":
                # 被外部拒写、且 import 验收证明该包真的不可用：明确说出降级，不假装装全了。
                self.log_line("  [warn] %s" % self.text(
                    "av_import_degraded",
                    names="、".join(str(name) for name in (detail.get("names") or [])),
                    detail=tail_text(" / ".join(str(value) for value in
                                                (detail.get("results") or {}).values()), limit=200)))
        elif phase in {"legacy_file_check", "verify"}:
            self.set_installing(component, phase)
            self.touch(component, state="running", stage=PHASE_TO_STAGE[phase],
                       done=done, total=total, detail="%d / %d" % (done, total))
        elif phase == "text" and event.get("message"):
            message = str(event["message"])[:200]
            self.log.setText(message)
            self.log_line("  %s" % message)
        elif phase == "failed":
            reason = str(event.get("reason", ""))[:300]
            self.log.setText(reason)
            self.log_line("  [FAIL] %s" % reason)
        else:
            # 兜底：没被上面任何分支认领的事件（installed / copy_source / legacy_hash_reused /
            # v5_python_reused / cancelled / error，还有 InstallWorker 自己发的 "error"）原样
            # 留一行，不再静默丢弃。实测一次安装只有个位数行会落到这里，不会刷屏。
            self.log_line("  [%s] %s" % (phase, json.dumps(event, ensure_ascii=False)[:200]))

    @Slot(int)
    def on_install_done(self, code: int) -> None:
        if self._closing:
            return
        if not self._accept_operation_event(terminal=True):
            return
        self.bar.setRange(0, 100)
        self.bar.setValue(100 if code == 0 else 0)
        self.log.setText(self.text("install_done" if code == 0 else "install_failed", rc=code))
        if self._operation is not None:
            self._operation["recheck"] = True
        else:
            self.recheck()

    # --- 环境声明与网络检测 ----------------------------------------------------
    def probe_set_label(self, name: str) -> str:
        table = PROBE_SET_LABEL if self.lang == "zh" else PROBE_SET_LABEL_EN
        return table.get(name, name)

    def set_declaration(self, value: str) -> None:
        """记住声明，刷新提示语。声明只影响探测通道与之后的排序优先级。"""
        self.declared = value
        for kind, radio in self.declare_buttons.items():
            radio.setChecked(kind == value)
        self.update_declaration_hint()

    def preselect_declaration(self) -> None:
        """系统里配了代理（含 PAC 自动配置）就预选「代理」，否则保持默认的「两种都测」。

        预选不是判定：Watt Toolkit 可以不写系统代理设置，反向漏判也真实存在，所以界面只把
        getproxies()/pac_configured() 当作一个可推翻的初值，并在不一致时提示一句。PAC 模式
        修正前 getproxies() 读不到 AutoConfigURL → 落到 both，且两条不一致提示都不命中，
        用户看不见任何提示。
        """
        self.set_declaration("proxy" if self.proxy_present else "both")

    def proxy_names(self) -> str:
        try:
            keys = sorted(urllib.request.getproxies())
        except OSError:
            return ""
        return ", ".join(keys[:3])

    def update_declaration_hint(self) -> None:
        parts = [self.text("declare_%s_hint" % self.declared)]
        if self.declared == "direct" and self.proxy_present:
            parts.append(self.text("declare_mismatch_direct", names=self.proxy_names()))
        elif self.declared == "proxy" and not self.proxy_present:
            parts.append(self.text("declare_mismatch_proxy"))
        if self.pac_present:
            # 发现式通道的一句话：不管声明成什么，pac 都会被探测并参与排序，值得一句点名。
            parts.append(self.text("declare_pac_found"))
        self.declare_hint.setText(" ".join(parts))

    def rate_text(self, event: dict) -> str:
        """从一次探测读出的字节与秒数算吞吐；探针读的是 ≤64 KB 的短流，只够比较快慢。"""
        seconds = event.get("seconds")
        size = int(event.get("bytes") or 0)
        if not isinstance(seconds, (int, float)) or seconds <= 0 or size <= 0:
            return ""
        rate = size / float(seconds)
        if rate >= 1024 ** 2:
            return "%.1f MB/s" % (rate / 1024 ** 2)
        return "%.0f KB/s" % (rate / 1024)

    def probe_item_line(self, event: dict) -> str:
        flag = "ok " if event.get("reachable") else ("ans" if event.get("answered") else "---")
        rate = self.rate_text(event)
        tail = event.get("error") or ""
        host = str(event.get("url", "")).split("://", 1)[-1]
        parts = ["[%s]" % flag, "%-5s" % str(event.get("channel", "")),
                 "%5ss" % ("%.2f" % event["seconds"] if isinstance(event.get("seconds"), (int, float)) else "-")]
        if rate:
            parts.append("%9s" % rate)
        parts.append(host)
        if tail:
            parts.append("(%s)" % str(tail)[:60])
        return "   " + "  ".join(str(item) for item in parts)

    def probe_row_label(self, row: dict) -> str:
        base = self.probe_set_label(row["set"])
        # 六个单源共用一个集合名，靠文件名区分；其它集合名本身就唯一。
        if row["set"] == "single" and row.get("file"):
            return "%s·%s" % (base, row["file"])
        return base

    def probe_block_text(self) -> str:
        """每个候选集合一行：条进度、可达数、累计耗时。"""
        lines = ["== %s ==" % self.text("probe")]
        for key in self.probe["order"]:
            row = self.probe["sets"][key]
            percent = (row["done"] * 100.0 / row["total"]) if row["total"] else 0.0
            lines.append("   %-18s %s %5.1f%%  ok=%d/%d  %.1fs"
                         % (self.probe_row_label(row), bar_text(row["done"], row["total"]),
                            percent, row["ok"], row["total"], row["seconds"]))
        if not self.probe["running"] and self.probe["report"]:
            lines.append("   %s" % self.text("probe_report", path=self.probe["report"]))
        return "\n".join(lines)

    def run_probe(self) -> None:
        if self._closing:
            return
        if self.probe["running"]:
            self.log.setText(self.text("probe_blocked"))
            return
        owner = self._claim_operation("probe")
        if owner is None:
            return
        self.probe = {"running": True, "sets": {}, "order": [], "done": 0, "total": 0,
                      "reachable": 0, "report": "", "cancelled": False,
                      "bytes_read": 0, "seconds": 0.0}
        self.state = {"kind": "probing", "n": 0, "component": "", "stage": ""}
        self.render_state()
        self.history = []
        self.log_line("== %s ==" % self.text("probe"))
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        # 探测自己会占满带宽，期间不让再点其它子进程按钮，否则进度与输出会互相穿插。
        self.probe_button.setEnabled(False)
        self.probe_cancel_button.setEnabled(True)
        self.recheck_button.setEnabled(False)
        self.verify_button.setEnabled(False)
        self.install_button.setEnabled(False)
        self._start_owned_worker(
            owner,
            # 通道集合走共享判定：pac 未配 AutoConfigURL 时安静缺席，与 IPC 服务同口径。
            lambda: ProbeWorker(installer_contracts.declared_channels(self.declared),
                                self.declared),
            (("event", self.on_probe_event), ("finished_with", self.on_probe_done)))

    def cancel_probe(self) -> None:
        """杀进程树就返回：读循环会随 stdout 关闭自然结束，终态由 on_probe_done 收。"""
        if self._closing:
            return
        worker = getattr(self, "probe_worker", None)
        if not self.probe["running"]:
            return
        self.probe["cancelled"] = True
        self.probe_cancel_button.setEnabled(False)
        if worker is not None:
            worker.cancel()

    def probe_row(self, name: str):
        """The row a probe_item belongs to. Six single sources share one set name, so the row still
        collecting items wins — probe_all runs its records strictly one after another."""
        candidates = [self.probe["sets"][key] for key in self.probe["order"]
                      if self.probe["sets"][key]["set"] == name]
        for row in candidates:
            if row["done"] < row["total"]:
                return row
        return candidates[-1] if candidates else None

    @Slot(dict)
    def on_probe_event(self, event: dict) -> None:
        if self._closing:
            return
        if not self._accept_operation_event(terminal=False):
            return
        phase = str(event.get("phase", ""))
        if phase == "probe_start":
            name = str(event.get("set", ""))
            key = "%s#%d" % (name, len(self.probe["order"]))
            self.probe["order"].append(key)
            self.probe["sets"][key] = {"set": name, "file": str(event.get("file") or ""),
                                       "done": 0, "total": int(event.get("items") or 0),
                                       "ok": 0, "seconds": 0.0}
            self.probe["total"] = sum(row["total"] for row in self.probe["sets"].values())
            self.bar.setRange(0, max(1, self.probe["total"]))
            self.bar.setValue(self.probe["done"])
            self.refresh_console()
        elif phase == "probe_item":
            row = self.probe_row(str(event.get("set", "")))
            if row is not None:
                row["done"] = int(event.get("completed") or 0)
                row["total"] = int(event.get("total") or row["total"])
                if event.get("reachable"):
                    row["ok"] += 1
                if isinstance(event.get("seconds"), (int, float)):
                    row["seconds"] += float(event["seconds"])
            self.probe["done"] += 1
            self.probe["reachable"] += 1 if event.get("reachable") else 0
            self.probe["bytes_read"] += int(event.get("bytes") or 0)
            self.bar.setValue(min(self.probe["done"], max(1, self.probe["total"])))
            # 每一行原文进历史，进度块按集合汇总 —— 两者都要，否则看不出是哪一条源慢。
            self.log_line(self.probe_item_line(event))
            self.render_state()
        elif phase == "probe_report":
            self.probe["report"] = str(event.get("path") or "")
            self.probe["seconds"] = float(event.get("seconds") or 0.0)
            if self.probe["report"]:
                self.log_line("  %s" % self.text("probe_report", path=self.probe["report"]))
        elif phase == "error":
            self.log_line("  [FAIL] %s" % str(event.get("message", ""))[:200])
        elif event.get("message"):
            self.log_line("  %s" % str(event["message"])[:200])

    def size_text(self, value: float) -> str:
        """Bytes to a readable unit. Binary units throughout: one component alone is 8 GiB of
        pinned downloads, and the install-time progress line already says GiB — mixing the two
        spellings in one window reads like two different quantities."""
        if value >= 1024 ** 3:
            return "%.2f GiB" % (value / 1024 ** 3)
        if value >= 1024 ** 2:
            return "%.1f MB" % (value / 1024 ** 2)
        return "%.0f KB" % (value / 1024)

    @Slot(int, str)
    def on_probe_done(self, code: int, report: str) -> None:
        if self._closing:
            return
        if not self._accept_operation_event(terminal=True):
            return
        self.probe["running"] = False
        self.probe_worker = None
        if report and not self.probe["report"]:
            self.probe["report"] = report
        self.bar.setRange(0, 100)
        self.bar.setValue(100 if code == 0 else 0)
        if self.probe["cancelled"]:
            self.log.setText(self.text("probe_cancelled", done=self.probe["done"]))
            self.state = {"kind": "idle", "n": 0, "component": "", "stage": ""}
        elif code == 0:
            self.log.setText(self.text("probe_done", reachable=self.probe["reachable"],
                                       total=self.probe["total"],
                                       size=self.size_text(self.probe["bytes_read"]),
                                       s="%.1f" % self.probe["seconds"]))
            self.state = {"kind": "idle", "n": 0, "component": "", "stage": ""}
            # 探测只产出报告；把报告变成顺序是面板上的事，这里只把默认排序填进去，一个字也不写盘。
            if self.probe["report"]:
                self.load_probe_report(self.probe["report"])
                self.tabs.setCurrentIndex(0)
        else:
            self.log.setText(self.text("probe_failed", rc=code))
            self.state = {"kind": "idle", "n": 0, "component": "", "stage": ""}
        self.render_state()
        self.update_buttons()
        self.refresh_console()

    # --- 源选择面板 -----------------------------------------------------------
    def channel_label(self, channel: str) -> str:
        return self.text("channel_" + channel) if channel in ("direct", "proxy", "pac") else channel

    def load_probe_report(self, path) -> bool:
        """读一份探测报告并把默认排序灌进面板。只读，不写任何文件。

        排序沿用【报告里记的声明】而不是界面上当前的选择：数字是在那条通道下测的，换一条声明
        只是改变优先级，不能假装它测过。
        """
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self.src_status.setText("[warn] %s" % str(exc)[:180])
            return False
        if not isinstance(data, dict) or "sets" not in data:
            self.src_status.setText("[warn] %s" % self.text("src_no_report"))
            return False
        declared = data.get("declared_environment") or "both"
        if declared not in source_ranking.DECLARATIONS:
            declared = "both"
        ranked, warnings = source_ranking.rank(data, declared)
        self.source_sets = ranked
        self.source_report = {"path": str(path), "generated_at": data.get("generated_at") or "",
                              "declared": declared, "warnings": warnings}
        status = self.text("src_ranked", sets=len(ranked),
                           at=self.source_report["generated_at"][:19],
                           decl=DECLARATION_LABEL.get(declared, declared) if self.lang == "zh"
                           else DECLARATION_LABEL_EN.get(declared, declared))
        stale = self.report_age_days(self.source_report["generated_at"])
        if stale is not None and stale > 7:
            # 与读取方的规则保持一致：超过 7 天整个文件被忽略，所以在这里调什么都不会生效。
            status += " " + self.text("src_stale", days="%.1f" % stale)
        if warnings:
            status += " [warn] " + warnings[0]
        self.src_status.setText(status)
        self.refresh_source_panel()
        return True

    def report_age_days(self, value):
        """薄包装：唯一实现在 ``installer_contracts.report_age_days``。"""
        from voicepack_backend import installer_contracts

        return installer_contracts.report_age_days(value)

    def refresh_source_panel(self) -> None:
        """按 self.source_sets 重建整棵树（顺序与通道都存在这里，改完就重画）。"""
        self.src_tree.clear()
        for set_index, record in enumerate(self.source_sets):
            label = self.probe_set_label(record["set"])
            if record.get("file"):
                label = "%s · %s" % (label, record["file"])
            parent = QTreeWidgetItem([label, record.get("sites", "")])
            parent.setData(0, Qt.UserRole, {"set_index": set_index})
            self.src_tree.addTopLevelItem(parent)
            single = len(record["identity"]) < 2
            for row in record["rows"]:
                item = QTreeWidgetItem(self._source_row_text(record, row, single))
                item.setData(0, Qt.UserRole, {"set_index": set_index, "identity": row["identity"],
                                              "channel": row["channel"], "label": label})
                if not row["probed"]:
                    item.setForeground(4, theme.qcolor("#9E9E9E"))
                elif not row["reachable"]:
                    item.setForeground(4, theme.qcolor("#C62828"))
                parent.addChild(item)
            parent.setExpanded(True)
        self._update_source_buttons()

    def _source_row_text(self, record: dict, row: dict, single: bool) -> list:
        if not row["probed"]:
            state = self.text("src_unprobed")
        elif row["reachable"]:
            state = self.text("src_reachable", status=row.get("status") or "")
        else:
            state = "%s（%s）" % (self.text("src_unreachable"), str(row.get("error") or "")[:48])
        return [record["set"], row["identity"], self.channel_label(row["channel"]),
                source_ranking.rate_note(row["rate"]) if row["probed"] else "—", state,
                "●" if row["preferred"] else "", "" if single else str(row["rank"] + 1)]

    def _row_of(self, item):
        data = item.data(0, Qt.UserRole) if item is not None else None
        if not isinstance(data, dict) or "identity" not in data:
            return None
        record = self._set_of(data["set_index"])
        return None if record is None else (record, data)

    def _set_of(self, index):
        if isinstance(index, int) and 0 <= index < len(self.source_sets):
            return self.source_sets[index]
        return None

    def _update_source_buttons(self) -> None:
        """按钮可用性跟着「选中了候选行没有」走；状态行只在确实没报告时才占位。

        没抢到状态行很重要：载入失败或全部集合被拒时，调用方刚写的警告不能被这里盖掉，
        否则界面只剩一句「还没有探测结果」，把真正的原因藏了起来。
        """
        selected = self.src_tree.currentItem()
        have_row = self._row_of(selected) is not None
        have_data = bool(self.source_sets)
        self.src_buttons["src_reload"].setEnabled(True)
        self.src_buttons["src_write"].setEnabled(have_data)
        for key in ("src_move_up", "src_move_down", "src_use_channel", "src_reset"):
            self.src_buttons[key].setEnabled(have_row if key != "src_reset" else have_data)
        if not have_data and self.source_report is None:
            self.src_status.setText(self.text("src_no_report"))

    def move_source(self, delta: int) -> None:
        found = self._row_of(self.src_tree.currentItem())
        if found is None:
            self.src_status.setText(self.text("src_selected_only"))
            return
        record, data = found
        order = record["order"]
        index = order.index(data["identity"])
        target = index + delta
        if not 0 <= target < len(order):
            return
        order[index], order[target] = order[target], order[index]
        for position, entry in enumerate(order):
            for row in record["rows"]:
                if row["identity"] == entry:
                    row["rank"] = position
        self.refresh_source_panel()
        self.src_status.setText("%s → %s %d" % (data["label"], data["identity"], target + 1))

    def move_source_up(self) -> None:
        self.move_source(-1)

    def move_source_down(self) -> None:
        self.move_source(1)

    def use_row_channel(self) -> None:
        found = self._row_of(self.src_tree.currentItem())
        if found is None:
            self.src_status.setText(self.text("src_selected_only"))
            return
        record, data = found
        entry, channel = data["identity"], data["channel"]
        record["channels"][entry] = channel
        for row in record["rows"]:
            if row["identity"] == entry:
                row["preferred"] = row["channel"] == channel
        self.refresh_source_panel()
        measured = any(row["identity"] == entry and row["channel"] == channel and row["probed"]
                       for row in record["rows"])
        note = "" if measured else " " + self.text("src_unprobed_channel")
        self.src_status.setText("%s → %s%s" % (entry, self.channel_label(channel), note))

    def reset_source_order(self) -> None:
        if self.source_report is None:
            return
        self.load_probe_report(self.source_report["path"])
        self.src_status.setText(self.text("src_reset_done"))

    def latest_report(self):
        directory = ROOT / "verification/install"
        if not directory.is_dir():
            return None
        files = sorted(directory.glob(PROBE_GLOB), key=lambda path: path.stat().st_mtime_ns)
        return files[-1] if files else None

    def reload_latest_report(self) -> None:
        path = self.latest_report()
        if path is None:
            self.src_status.setText(self.text("src_no_report"))
            return
        self.load_probe_report(path)

    def write_selection_file(self) -> None:
        """把人确认过的顺序写进 §6.1 的固定路径。探测本身永不走这条路。"""
        if not self.source_sets:
            self.src_status.setText(self.text("src_no_report"))
            return
        document, warned = source_ranking.selection_document(self.source_sets)
        path = ROOT / SELECTION_RELATIVE
        body = self.text("src_confirm_body", path=str(path), sets=len(document["selections"]))
        answer = QMessageBox.question(self, self.text("src_confirm_title"), body,
                                      QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            self.log.setText(self.text("src_write_cancelled"))
            return
        try:
            write_json(path, document)
        except OSError as exc:
            self.src_status.setText("[warn] %s" % str(exc)[:180])
            return
        # 改了顺序和只固定通道是两件事，写成一句话会让人以为候选集被大改了。
        reordered = sum(1 for record in self.source_sets
                        if list(record["order"]) != list(record["identity"]))
        message = self.text("src_written", path=str(path), sets=len(document["selections"]),
                            reordered=reordered)
        if warned:
            message += " " + self.text("src_reader_warnings", n=len(warned), first=warned[0])
        self.src_status.setText(message + " " + self.text("src_written_tip"))
        self.log.setText(message)

    # --- 组件选择面板 ---------------------------------------------------------
    def joined_labels(self, names) -> str:
        return "、".join(self.component_label(name) for name in names) if self.lang == "zh" \
            else ", ".join(self.component_label(name) for name in names)

    def component_row_text(self, name: str, added: dict) -> list:
        sizes = component_plan.pinned_bytes()
        size = self.size_text(sizes[name]) if name in sizes else self.text("size_unknown")
        if name in component_plan.SIZE_NOTES and name in sizes:
            # 数字是真的，但只是它的一部分：V5 运行时的 pip 依赖没有固定总量。
            size += " " + self.text("cmp_size_partial")
        note = component_plan.DESCRIPTIONS.get(name, "")
        if name in added:
            note = "%s ｜ %s" % (note, self.text("cmp_needs", sources=self.joined_labels(added[name])))
        state = self.text(PLAN_STATE_KEY.get(self.component_states.get(name, ""), "cmp_state_unknown"))
        return ["", self.component_label(name), size, state, note]

    def refresh_components(self, note: str = "") -> None:
        """按当前请求重算闭合并更新每一行。写盘要等「下载 / 修复」，这里只改界面上的选择。

        行是建一次、之后原地改：整树 clear 会把选中与滚动位置一起丢掉，而用户正是在连点几个
        勾选框 —— 也容易造成正在信号里的那个 item 已被销毁的悬空引用。
        """
        if self._closing:
            return
        if note:
            self.component_note = note
        requested = sorted(self.component_requested, key=component_plan.COMPONENTS.index)
        selected, added = component_plan.resolve(requested)
        self.component_selected, self.component_added = selected, added
        self._components_applying = True
        try:
            for index, name in enumerate(component_plan.COMPONENTS):
                item = self.cmp_tree.topLevelItem(index)
                if item is None:
                    item = QTreeWidgetItem()
                    item.setData(0, Qt.UserRole, name)
                    item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                    self.cmp_tree.addTopLevelItem(item)
                for column, value in enumerate(self.component_row_text(name, added)):
                    item.setText(column, value)
                item.setCheckState(0, Qt.Checked if name in selected else Qt.Unchecked)
        finally:
            self._components_applying = False
        sizes = component_plan.pinned_bytes()
        total = sum(sizes[name] for name in selected if name in sizes)
        text = self.text("cmp_total_selected", n=len(selected), size=self.size_text(total))
        unknown = [name for name in selected if name not in sizes]
        if unknown:
            text += " · " + self.text("cmp_total_unknown", names=self.joined_labels(unknown))
        if self.component_note:
            text = "%s\n%s" % (self.component_note, text)
        self.cmp_status.setText(text)

    def apply_component_preset(self, key: str) -> None:
        components = tuple(component_plan.PRESETS[key])
        self.component_requested = set(components)
        dropped = [name for name in component_plan.COMPONENTS if name not in set(components)]
        name = self.text("preset_" + key)
        if not dropped:
            note = self.text("preset_note_same", name=name)
        else:
            sizes = component_plan.pinned_bytes()
            note = self.text("preset_note_saves", name=name, names=self.joined_labels(dropped),
                             size=self.size_text(sum(sizes[item] for item in dropped if item in sizes)))
        self.refresh_components(note)

    def on_component_toggle(self, item, column: int) -> None:
        if self._components_applying or column != 0 or item is None:
            return
        name = item.data(0, Qt.UserRole)
        checked = item.checkState(0) == Qt.Checked
        if checked:
            self.component_requested.add(name)
            self.refresh_components()
            return
        self.component_requested.discard(name)
        selected, added = component_plan.resolve(
            sorted(self.component_requested, key=component_plan.COMPONENTS.index))
        if not selected:
            # 全清空的「安装」什么也不装，但那是个没人想要的状态；把它顶回去并说清楚。
            self.component_requested.add(name)
            item.setCheckState(0, Qt.Checked)
            self.refresh_components(self.text("cmp_last"))
            return
        note = ""
        if name in added:
            note = self.text("cmp_kept", sources=self.joined_labels(added[name]))
        self.refresh_components(note)

    def component_arguments(self) -> list:
        """把面板的选择翻译成安装器参数；全选时什么都不加，与现状逐字节一致。"""
        selected, _added = component_plan.resolve(
            sorted(self.component_requested, key=component_plan.COMPONENTS.index))
        if selected == component_plan.COMPONENTS:
            return []
        return ["--only", ",".join(selected)]

    # --- 全量核对（逐个组件的清单，逐个文件哈希）--------------------------------
    def run_verify(self) -> None:
        if self._closing or self._operation is not None:
            return
        available = [(c, r, m) for c, r, m in VERIFY_TARGETS
                     if (ROOT / m).is_file() and (ROOT / r).is_dir()]
        if not available:
            self.log.setText(self.text("app_missing"))
            return
        owner = self._claim_operation("verify")
        self.checking = False
        self.check_timer.stop()
        self.history = []
        self.verify_files = 0
        self.verify_seconds_total = 0.0
        self.verify_failed = False
        for component, _, _ in available:
            self.touch(component, state="running", stage="check", done=0, total=0,
                       detail=self.text("verify_running"))
        # 没有逐文件回执的两个组件：全量核对覆盖不到它们，明确标出来
        for component in NO_RECEIPT:
            if component in self.items:
                self.touch(component, state="noreceipt")
        self.set_installing(available[0][0], "check")
        self._start_owned_worker(owner, lambda: VerifyWorker(available),
                                 (("event", self.on_verify_event),
                                  ("finished_with", self.on_verify_done)))

    @Slot(dict)
    def on_verify_event(self, event: dict) -> None:
        if self._closing:
            return
        if not self._accept_operation_event(terminal=False):
            return
        phase = str(event.get("phase", ""))
        component = str(event.get("component", ""))
        if phase == "start":
            total = int(event.get("total") or 0)
            self.log_line("== %s：%d 个文件 ==" % (self.component_label(component), total))
            self.set_installing(component, "check")
            self.touch(component, state="running", stage="check", done=0, total=total,
                       detail="0 / %d" % total)
        elif phase == "verify":
            done = int(event.get("completed") or 0)
            total = int(event.get("total") or 0)
            self.touch(component, state="running", stage="check", done=done, total=total,
                       detail="%d / %d" % (done, total))
        elif phase == "verify_done":
            files = int(event.get("files") or 0)
            seconds = event.get("seconds")
            self.verify_files += files
            if isinstance(seconds, (int, float)):
                self.verify_seconds_total += float(seconds)
            self.log_line("   %s 通过：%d 个文件，%ss"
                          % (self.component_label(component), files, seconds))
            self.touch(component, state="done", stage="check", done=files, total=files,
                       detail="%d / %d" % (files, files), seconds=seconds)
        elif phase == "component_done":
            code = int(event.get("returncode") or 0)
            if code != 0:
                self.verify_failed = True
                self.touch(component, state="missing")
                self.log_line("  [FAIL] %s 核对失败，退出码 %d"
                              % (self.component_label(component), code))
        elif phase == "skipped":
            self.log_line("  [skip] %s：%s" % (self.component_label(component),
                                               event.get("message", "")))
        elif phase in {"error", "failed"}:
            self.verify_failed = True
            self.log_line("  [FAIL] %s" % str(event.get("message") or event.get("reason") or "")[:200])
        elif phase == "text" and event.get("message"):
            self.log_line("  %s" % str(event["message"])[:200])

    @Slot(int)
    def on_verify_done(self, code: int) -> None:
        if self._closing:
            return
        if not self._accept_operation_event(terminal=True):
            return
        self.bar.setRange(0, 100)
        self.bar.setValue(100 if code == 0 else 0)
        self.verify_failed = code != 0 or self.verify_failed
        self.update_buttons()
        if code == 0:
            self.log.setText(self.text("verify_done", files=self.verify_files,
                                       seconds="%.1f" % self.verify_seconds_total))
        else:
            self.log.setText(self.text("verify_failed", rc=code))
        self.set_installing("")

    # --- 启动应用 -------------------------------------------------------------
    def open_tool_packages(self):
        if self._closing or self._operation is not None:
            return
        from voicepack_ui.tool_packages_dialog import ToolPackagesDialog
        dialog = ToolPackagesDialog(self)
        dialog.exec()

    def launch_app(self) -> None:
        if self._closing or self._operation is not None:
            return
        pythonw = ROOT / ".venv" / "Scripts" / "pythonw.exe"
        entry = ROOT / "main.py"
        if not pythonw.is_file() or not entry.is_file():
            self.log.setText(self.text("app_missing"))
            return
        subprocess.Popen([str(pythonw), str(entry)], cwd=str(ROOT), creationflags=CREATE_NO_WINDOW)
        self.log.setText(self.text("app_started"))

    # 各 worker 接了界面槽的信号名（InstallWorker/VerifyWorker/ProbeWorker 用前两个，
    # CheckWorker 用后三个）；关窗时按【单个信号】断开，见 closeEvent 里的说明。
    WORKER_CHANNELS = ("event", "finished_with", "quick", "detailed", "failed")

    def closeEvent(self, event) -> None:
        """关窗时收尾：杀掉在跑的子进程【整棵树】。

        安装器会拉起十几个 7za 并行解压。只 kill 父进程会留下孤儿进程继续写暂存树，
        重开界面再点「下载 / 修复」就会和它们抢同一批文件。所以走 taskkill /T 杀整棵树
        （安装器自己没有 Job Object 可依赖）。部署本身可中断也可续跑（.part 留着）。
        """
        if not self._closing:
            # 竞态闸门：从这一刻起，任何槽都不再碰控件（见 __init__ 里的 _closing 注释）。
            self._closing = True
            self._close_deadline = time.monotonic() + 8
            self._operation = None
            # 这一行是关键诊断：它落盘就说明是"关窗"路径（用户点的 X / 系统关的），
            # 而它后面紧跟的 kill_tree 就是安装子进程 report 停在 running 的原因。
            gui_log("launcher_close", reason="window_close",
                    workers=[type(worker).__name__ for worker in self.workers],
                    children={type(worker).__name__: getattr(getattr(worker, "process", None), "pid", None)
                              for worker in self.workers})
            self.check_timer.stop()
            for worker in list(self.workers):
                # 先请求中断再杀树：单进程包装器（Check/Install/Probe）杀掉即收尾；VerifyWorker
                # 的循环会接着起下一个组件的子进程，靠 isInterruptionRequested() 在循环顶和
                # Popen 之后两处退出（见 VerifyWorker.run）。
                worker.requestInterruption()
                process = getattr(worker, "process", None)
                if process is not None and process.poll() is None:
                    self.kill_tree(process)
                # taskkill 是异步派发的；给线程一个短窗口自行收尾，绝不在 GUI 线程长等。
                if worker.isRunning():
                    worker.wait(2000)
            # taskkill 没来得及枚举到子进程时，退化为单进程 kill，再等一小段。
            for worker in list(self.workers):
                if not worker.isRunning():
                    continue
                process = getattr(worker, "process", None)
                if process is not None and process.poll() is None:
                    try:
                        process.kill()
                    except OSError:
                        pass
                worker.wait(1000)
        else:
            for worker in list(self.workers):
                if worker.isRunning():
                    worker.wait(1000)
        running = [worker for worker in self.workers if worker.isRunning()]
        if running and time.monotonic() < getattr(self, "_close_deadline", 0.0):
            # 线程还没收尾：先不接受关闭，100ms 后重试；窗口本身保持存活，避免
            # “带着运行中的 QThread 一起析构”的致命中止。
            event.ignore()
            QTimer.singleShot(100, self.close)
            return
        if running:
            # 兜底：线程已超过截止时间仍未结束。把它从窗口的父子链上摘下来并保留
            # 强引用到线程真正结束，窗口析构就不会连带析构运行中的 QThread。
            for worker in running:
                worker.setParent(None)
                _CLOSING_WORKERS.append(worker)
                worker.finished.connect(
                    lambda w=worker: _CLOSING_WORKERS.remove(w) if w in _CLOSING_WORKERS else None)
            self.workers = [worker for worker in self.workers if worker not in running]
        # wait() 只说明【线程】结束了，不说明已经投递到事件队列的信号不再派发 —— queued 连接
        # 会在 closeEvent 返回后的事件循环里再跑一次槽，那时控件正在销毁。所以按信号逐个断开
        # （信号对象的 channel.disconnect() 是单信号写法；无参的 QObject.disconnect() 在
        # PySide6 6.7.3 一律抛 TypeError，不能用）。
        for worker in list(self.workers):
            for name in self.WORKER_CHANNELS:
                channel = getattr(worker, name, None)
                # QObject 自己有个虚函数叫 event()，所以"有这个属性"不等于"这是个信号"。
                if not isinstance(channel, Signal):
                    continue
                try:
                    channel.disconnect()
                except (RuntimeError, TypeError):
                    pass
            # 断开即收尾：把它从跟踪表里摘掉，重复触发 closeEvent（先点关闭、再析构清理）时
            # 不会对同一批信号再断一次。
            self.workers.remove(worker)
        gui_log("launcher_close_done", remaining=[type(worker).__name__ for worker in self.workers])
        super().closeEvent(event)

    @staticmethod
    def kill_tree(process: subprocess.Popen) -> None:
        """异步派发 taskkill /T /F，失败再退回单进程 kill。

        不能在 GUI 线程 `subprocess.run(..., timeout=20)`：安装器关窗会冻住 20 秒。
        这里只负责把 taskkill 发出去；调用方用短 wait + 截止时间保证不带着运行中的
        QThread 析构窗口。
        """
        try:
            subprocess.Popen(["taskkill", "/T", "/F", "/PID", str(process.pid)],
                             creationflags=CREATE_NO_WINDOW,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            if process.poll() is None:
                process.kill()


def main() -> int:
    application = QApplication(sys.argv)
    application.setApplicationName("Vocalis Studio Launcher")
    application.setStyle("Fusion")
    # 单实例门（B3-1）：两个安装器同开会并发改写 registry / runtime_selection.json，
    # 认领与断点续传的判定基线就不是同一份了。名字与主程序分开——安装器与主程序可以同开。
    from voicepack_backend.single_instance import (INSTALLER_SERVER_NAME,
                                                   activate_window, acquire)

    gate = acquire(INSTALLER_SERVER_NAME)
    if gate is None:
        gui_log("launcher_already_running", name=INSTALLER_SERVER_NAME)
        return 0
    application.aboutToQuit.connect(gate.close)
    try:
        get_app_paths().configure_current_process()
    except OSError as exc:
        from voicepack_ui.controls import error_box
        error_box(None, "程序数据目录不可写", str(exc),
                  "确认磁盘可写与用户目录权限后重新启动安装器。")
        return 1
    # 装在 exec() 之前：界面跑在 pythonw 里没有控制台，未捕获异常与 Qt 致命消息默认
    # 谁都不写，只表现为"窗口突然没了"。这两行把那条线索留在 gui-*.jsonl 里。
    sys.excepthook = _log_unhandled_exception
    qInstallMessageHandler(_log_qt_message)
    gui_log("launcher_start", pid=os.getpid(), python=sys.executable,
            python_version=sys.version.split()[0], root=str(ROOT), cwd=os.getcwd(),
            argv=list(sys.argv))
    font_path = Path("C:/Windows/Fonts/msyh.ttc")
    if font_path.exists():
        QFontDatabase.addApplicationFont(str(font_path))
    application.setFont(QFont("Microsoft YaHei UI", 10))
    theme.install(application)
    gui_log("theme_ready", mode=theme.current())
    window = LauncherWindow()
    window.show()
    gate.second_launch.connect(lambda: activate_window(window))
    code = application.exec()
    # 走到这里 = 正常退出（关窗或菜单退出）。若日志里没有这一行，那就是被硬杀了。
    gui_log("launcher_exit", returncode=code)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
