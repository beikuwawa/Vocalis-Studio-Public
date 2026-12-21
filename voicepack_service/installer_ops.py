"""工具枢纽 · 组件安装器（原 `installer_gui.py` 的服务侧）。

对齐旧安装器的流程：环境检查（marker + `Installer.plan()`）→ 组件选择与依赖闭包 →
源探测与排序 → 下载/修复（逐行 JSON 事件）→ 按清单全量校验。

与旧版的两处必要差异（任务书 D.0.1 / D.5）：
- 「启动主程序」不再起进程，对应同窗「回到主界面」；
- 所有子进程都是**无窗口 CLI**（`CREATE_NO_WINDOW`），输出逐行写进日志文件，
  过 IPC 的只有 `{log_path, log_size, line_count}` 与进度，日志正文不进 payload。

作业：环境检查 / 探测 / 安装 / 校验都跑在独立线程里，服务主线程只转发事件。
取消 = 杀子进程树（Windows `taskkill /T /F`，与旧安装器同一手法）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from voicepack_backend import installer_contracts
from voicepack_service.project_ops import ProjectOpsError

VERIFY_TARGETS = (
    ("7zip", "tool/7zip", "tool/7zip/component_manifest.json"),
    ("ffmpeg", "tool/ffmpeg", "tool/ffmpeg/component_manifest.json"),
)
#: 日志保留上限（安装输出可能很长，只留尾部）。
LOG_TAIL_BYTES = 64 * 1024


class _Signals(QObject):
    state = Signal(object)


class _ProcJob(threading.Thread):
    """跑一个无窗口 CLI，逐行写日志，按需把 JSON 事件翻译成进度。"""

    def __init__(self, operation, argv, log_path, signals, cancelled, parse=None, cwd=None):
        super().__init__(daemon=True, name="installer-%s" % operation)
        self.operation = operation
        self.argv = argv
        self.cwd = str(cwd) if cwd is not None else None
        self.log_path = log_path
        self.signals = signals
        self.cancelled = cancelled
        self.parse = parse
        self.process = None
        #: 进程组：句柄一关就杀掉仍未退出的子进程（KILL_ON_JOB_CLOSE）。
        #: 没有它，服务被杀 / 面板未收尾时 `setup_install` 会继续写 `tool/` 树。
        self.job = None
        self._last_emit = 0.0
        self._last_extra = {}

    def run(self):
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1",
                   PYTHONDONTWRITEBYTECODE="1")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        standalone = self.operation in ("speaker_similarity", "asr_runtime")
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "w", encoding="utf-8") as log:
                code = 1
                if not (standalone and self.cancelled.is_set()):
                    self.process = subprocess.Popen(
                        self.argv, cwd=self.cwd, stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                        encoding="utf-8", errors="replace", env=env, bufsize=1,
                        creationflags=flags)
                    assert self.process.stdout is not None
                    self._open_job()
                    if standalone and self.cancelled.is_set():
                        self._kill()
                    lines = 0
                    for raw in self.process.stdout:
                        line = raw.rstrip("\n")
                        if line:
                            log.write(line + "\n")
                            log.flush()
                            lines += 1
                        if self.cancelled.is_set():
                            self._kill()
                            break
                        self._maybe_emit(line, lines)
                    code = self.process.wait()
                    try:
                        self.process.stdout.close()
                    except OSError:
                        pass
        except Exception as exc:  # noqa: BLE001 - 作业失败落事件，服务不倒
            self.signals.state.emit({"phase": "failed", "operation": self.operation,
                                     "error_code": "installer_job_failed",
                                     "detail": str(exc)})
            return
        finally:
            # 作业一结束就关组句柄：KILL_ON_JOB_CLOSE 会把仍活着的孙进程一起带走，
            # 不再依赖「有人记得去 taskkill」。
            self._close_job()
        cancelled = self.cancelled.is_set() and not (standalone and code == 0)
        terminal = {
            "phase": "cancelled" if cancelled else ("done" if code == 0 else "failed"),
            "operation": self.operation,
            "returncode": int(code),
            "log_path": str(self.log_path),
            "log_size": _size(self.log_path),
            "error_code": "" if code == 0 else "installer_cli_failed",
            "detail": "" if code == 0 else (self._tail(self.log_path) or ""),
        }
        # 一次性输出（环境检查的整张 plan）只出现在中途的 running 里，收尾事件要带上，
        # 否则面板只看到 done、拿不到结果。
        terminal.update(self._last_extra)
        self.signals.state.emit(terminal)

    def _maybe_emit(self, line: str, lines: int) -> None:
        now = time.monotonic()
        if now - self._last_emit < 0.15 and self.parse is None:
            return
        if not line.startswith("{") and not line.startswith("["):
            if now - self._last_emit < 0.5:
                return
            self._last_emit = now
            self.signals.state.emit({"phase": "running", "operation": self.operation,
                                     "lines": lines, "log_path": str(self.log_path),
                                     "log_size": _size(self.log_path)})
            return
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return
        payload = {"phase": "running", "operation": self.operation,
                   "log_path": str(self.log_path), "log_size": _size(self.log_path),
                   "lines": lines}
        if self.parse is not None:
            extra = self.parse(event) or {}
            payload.update(extra)
            self._last_extra.update(extra)
        self._last_emit = now
        self.signals.state.emit(payload)

    def _open_job(self) -> None:
        """把子进程挂进 Windows 作业对象（与 GSV/pack 同一机制，win_job.py）。"""
        if os.name != "nt":
            return
        try:
            from voicepack_backend.win_job import WindowsJob

            job = WindowsJob()
            job.assign(self.process.pid)
            self.job = job
        except Exception:  # noqa: BLE001 - 挂不上仍由 taskkill 与取消令牌兜底
            self.job = None

    def _close_job(self) -> None:
        job, self.job = self.job, None
        if job is not None:
            try:
                job.close()
            except Exception:  # noqa: BLE001 - 收尾不因句柄失败而丢失终态事件
                pass

    def kill_now(self) -> None:
        """供 cancel() 跨线程调用：立刻杀进程树，不等下一条输出行。"""
        if self.process is not None and self.process.poll() is None:
            self._kill()

    def _kill(self) -> None:
        if self.process is None or self.process.poll() is not None:
            return
        if self.operation in ("speaker_similarity", "asr_runtime"):
            # These install in one child. Starting taskkill can outlast publication.
            try:
                self.process.kill()
            except OSError:
                self._close_job()
            return
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.process.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        except (OSError, subprocess.SubprocessError):
            try:
                self.process.kill()
            except OSError:
                pass

    @staticmethod
    def _tail(path: Path) -> str:
        try:
            with open(path, "rb") as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                handle.seek(max(0, size - LOG_TAIL_BYTES))
                return handle.read().decode("utf-8", "replace").strip()[-2000:]
        except OSError:
            return ""


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


class InstallerOps:
    def __init__(self, app_root: Path | None = None, *, log_dir: Path | None = None) -> None:
        from voicepack_backend.application_paths import get_app_paths
        from voicepack_backend.tool_paths import ToolPaths, get_tool_paths

        self._paths = get_tool_paths() if app_root is None else ToolPaths(app_root)
        self.root = self._paths.app_root
        self._installer_data_root = self._paths.tool_dir.parent
        data_dir = get_app_paths().data_dir if app_root is None else self.root / "user_data"
        self._log_dir = Path(log_dir) if log_dir is not None else data_dir / "installer_logs"
        self._emit_cb = None
        self._signals = _Signals()
        self._signals.state.connect(self._forward)
        self._job = None
        self._cancelled = None
        self._gate = None
        self._last = {}
        self._asr_install_target = ""
        #: 因缺清单而被剔除的校验目标（面板要如实标出来，不能显示「全部通过」）。
        self._skipped_targets = []
        #: 源集合表：报告原文只留服务侧，rank/write 的结果才过 IPC。
        self._report_cache = None
        self._source_sets = []

    # ---- 事件 ----
    def bind_events(self, emit):
        self._emit_cb = emit

    def _forward(self, payload: dict) -> None:
        if payload.get("operation") == "asr_runtime":
            payload = {**payload, "install_target": self._asr_install_target}
        if payload.get("phase") in ("done", "failed", "cancelled"):
            self._job = None
            self._release_gate()
        self._last = dict(payload)
        if self._emit_cb is not None:
            self._emit_cb("tools.installer.state", payload)

    # ---- 单实例：同一台机器只允许一个安装/修复在跑（旧安装器同口径） ----
    def _acquire_gate(self) -> None:
        from voicepack_backend.single_instance import INSTALLER_SERVER_NAME, acquire

        if self._gate is None:
            self._gate = acquire(INSTALLER_SERVER_NAME, timeout_ms=0)
        if self._gate is None:
            raise ProjectOpsError("tools_installer_busy", {})

    def _release_gate(self) -> None:
        gate = self._gate
        self._gate = None
        if gate is not None:
            try:
                gate.close()
            except Exception:  # noqa: BLE001 - 释放失败不影响结果
                pass

    # ---- 只读投影 ----
    def components(self) -> dict:
        from voicepack_backend import component_plan

        pinned = {}
        try:
            pinned = component_plan.pinned_bytes()
        except Exception:  # noqa: BLE001 - 字节数取不到就不显示，不猜
            pinned = {}
        return {
            "order": ["ffmpeg"],
            "presets": {},
            "bytes": {"ffmpeg": int(pinned.get("ffmpeg") or 0)},
            "no_receipt": [],
            # 渠道集合的权威是 source_probe.CHANNELS；pac 只有在系统真的配了
            # AutoConfigURL 时才有意义（proxy_channels 读注册表）。前端不许再自造默认值。
            "channels": self.channel_set(),
            # 任务 D · M3：环境声明 radio 后端化。可选值、文案、声明→通道映射
            # 全部由 installer_contracts 给，C++ 不再硬编码 declared:"both"。
            "declarations": list(installer_contracts.DECLARATIONS),
            "declaration_labels": dict(installer_contracts.DECLARATION_LABEL),
            "declaration_labels_en": dict(installer_contracts.DECLARATION_LABEL_EN),
            "declaration_channels": {
                key: list(value) for key, value in installer_contracts.DECLARATION_CHANNELS.items()
            },
        }

    def channel_set(self) -> list:
        """薄包装：唯一实现在 ``installer_contracts.channel_set``（GUI 同口径）。"""
        return installer_contracts.channel_set()

    def resolve(self, payload: dict) -> dict:
        from voicepack_backend import component_plan

        requested = payload.get("requested")
        if not isinstance(requested, list):
            raise ProjectOpsError("bad_params", {"field": "requested"})
        if any(name != "ffmpeg" for name in requested):
            raise ProjectOpsError("local_gsv_required", {})
        try:
            selected, added = component_plan.resolve([str(row) for row in requested])
        except Exception as exc:  # noqa: BLE001 - 未知组件名必须报错，不装别的集合
            raise ProjectOpsError("tools_installer_bad_selection", {"detail": str(exc)}) from exc
        pinned = {}
        try:
            pinned = component_plan.pinned_bytes()
        except Exception:  # noqa: BLE001
            pinned = {}
        total = sum(int(pinned.get(name) or 0) for name in selected)
        return {"selected": list(selected), "added": added, "total_bytes": total}

    def pac_configured(self) -> dict:
        from voicepack_backend import proxy_channels

        try:
            return {"pac": bool(proxy_channels.pac_configured())}
        except Exception:  # noqa: BLE001
            return {"pac": False}

    # ---- 作业 ----
    def _python(self) -> str:
        if self._paths.resource_root != self.root:
            return str(self._paths.resource_root / "python" / "python.exe")
        portable = self.root / "runtime" / "python" / "python.exe"
        if portable.is_file():
            return str(portable)
        return str(self.root / ".venv" / "Scripts" / "python.exe")

    def _start(self, operation, argv, *, parse=None) -> dict:
        if self._job is not None:
            raise ProjectOpsError("tools_installer_busy", {})
        python = Path(argv[0])
        if not python.is_file():
            raise ProjectOpsError("tools_installer_python_missing", {"path": str(python)})
        log_path = self._log_dir / ("%s-%s.log" % (operation, time.strftime("%Y%m%d-%H%M%S")))
        self._cancelled = threading.Event()
        job = _ProcJob(operation, argv, log_path, self._signals, self._cancelled, parse,
                       cwd=self.root)
        self._job = job
        self._signals.state.emit({"phase": "starting", "operation": operation})
        job.start()
        return {"status": "started", "operation": operation,
                "log_path": str(log_path)}

    # ---- 毫秒级快速通道 / 源集合表（任务 D · M3） ----
    def discover(self) -> dict:
        """旧版 CheckWorker 的 quick 信号：只查标记文件在不在，不起 plan() 子进程。"""
        markers = tuple(entry for entry in installer_contracts.MARKERS if entry[1].startswith("tool/ffmpeg/"))
        return installer_contracts.marker_state(self._paths.export_ffmpeg_dir.parents[1], markers=markers)

    def _resolve_report_path(self, payload):
        raw = str(payload.get("path") or "").strip()
        return Path(raw) if raw else installer_contracts.latest_probe_report(self._installer_data_root)

    def report_latest(self) -> dict:
        path = installer_contracts.latest_probe_report(self._installer_data_root)
        if path is None:
            return {"found": False, "path": "", "reason": "no_report"}
        return {"found": True, "path": str(path), "mtime_ns": path.stat().st_mtime_ns}

    def report_load(self, payload: dict) -> dict:
        """读探测报告并投影元信息；完整 sets 留在服务侧，不整份塞 IPC。"""
        path = self._resolve_report_path(payload)
        if path is None or not path.is_file():
            return {"found": False, "path": str(path or ""), "reason": "no_report"}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ProjectOpsError("tools_installer_report_invalid",
                                  {"detail": str(exc)[:200]}) from exc
        if (not isinstance(data, dict) or not isinstance(data.get("sets"), list)
                or not all(isinstance(entry, dict) for entry in data["sets"])):
            raise ProjectOpsError("tools_installer_report_invalid", {"detail": "missing sets"})
        data = dict(data, sets=[entry for entry in data["sets"] if entry.get("set") == "ffmpeg"])
        if not data["sets"]:
            return {"found": False, "path": str(path), "reason": "no_ffmpeg_report"}
        declared = str(data.get("declared_environment") or "both")
        if declared not in installer_contracts.DECLARATIONS:
            declared = "both"   # 排序沿用报告里记的声明，声明本身非法时退回 both
        generated_at = str(data.get("generated_at") or "")
        self._report_cache = {"path": str(path), "data": data, "declared": declared}
        stale = installer_contracts.report_age_days(generated_at)
        return {"found": True, "path": str(path), "generated_at": generated_at,
                "declared": declared, "sets": len(data["sets"]),
                "age_days": round(stale, 3) if stale is not None else None,
                "stale": bool(stale is not None and stale > 7)}

    def report_rank(self, payload: dict) -> dict:
        """按声明排序；没先 load 就自动用最近一份报告（旧版 reload 按钮同口径）。"""
        from voicepack_backend import source_ranking

        cache = self._report_cache
        if cache is None:
            loaded = self.report_load(payload)
            if not loaded.get("found"):
                return {"found": False, "reason": loaded.get("reason", "no_report")}
            cache = self._report_cache
        declared = str(payload.get("declared") or cache["declared"])
        if declared not in installer_contracts.DECLARATIONS:
            raise ProjectOpsError("bad_params", {"field": "declared"})
        ranked, warnings = source_ranking.rank(cache["data"], declared)
        self._source_sets = ranked
        return {"found": True, "path": cache["path"], "declared": declared,
                "sets": ranked, "warnings": [str(row) for row in warnings]}

    def report_write(self, payload: dict) -> dict:
        """写 source_selection.json 必须二次确认：先回 needs_confirm，confirmed 才落盘。

        探测本身永不走这条路（设计文档 v3 §6.1）。写盘目标、条数与警告都如实回报。
        """
        from voicepack_backend import source_ranking
        from voicepack_backend.storage import write_json

        sets = payload.get("sets")
        if (not isinstance(sets, list) or len(sets) != 1 or not isinstance(sets[0], dict)
                or sets[0].get("set") != "ffmpeg"):
            raise ProjectOpsError("bad_params", {"field": "sets"})
        document, warned = source_ranking.selection_document(sets)
        path = self._installer_data_root / installer_contracts.SELECTION_RELATIVE
        selections = len(document.get("selections") or {})
        warnings = [str(row) for row in warned]
        if payload.get("confirmed") is not True:
            return {"ok": False, "needs_confirm": True, "path": str(path),
                    "sets_count": selections, "warnings": warnings}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_json(path, document)
        except OSError as exc:
            raise ProjectOpsError("tools_installer_report_write_failed",
                                  {"detail": str(exc)[:200]}) from exc
        return {"ok": True, "needs_confirm": False, "path": str(path),
                "sets_count": selections, "warnings": warnings}

    def env_plan(self) -> dict:
        code = ("import json,sys;"
                "from voicepack_backend.setup_install import Installer;"
                "print(json.dumps(Installer(sys.argv[1], components=('ffmpeg',)).plan(), ensure_ascii=False))")
        return self._start("env", [self._python(), "-B", "-c", code, str(self.root)],
                           parse=_parse_plan)

    def probe(self, payload: dict) -> dict:
        declared = str(payload.get("declared") or "both")
        if declared not in installer_contracts.DECLARATIONS:
            raise ProjectOpsError("bad_params", {"field": "declared"})
        channels = payload.get("channels")
        if channels is None:
            # 后端化通道映射：声明决定探测通道；pac 是发现式通道，没配
            # AutoConfigURL 时 channel_set() 里没有它，安静缺席（旧版同口径）。
            channels = installer_contracts.declared_channels(declared)
        if not isinstance(channels, list) or not channels:
            raise ProjectOpsError("bad_params", {"field": "channels"})
        argv = [self._python(), "-u", "-B", "-m", "voicepack_backend.source_probe",
                "--app-root", str(self.root), "--only-ffmpeg",
                "--report-dir", str(self._installer_data_root / installer_contracts.PROBE_REPORT_DIR)]
        for channel in channels:
            argv += ["--channels", str(channel)]
        argv += ["--declared-environment", declared]
        return self._start("probe", argv, parse=_parse_probe)

    def start(self, payload: dict) -> dict:
        requested = payload.get("components")
        if not isinstance(requested, list) or not requested:
            raise ProjectOpsError("bad_params", {"field": "components"})
        if requested != ["ffmpeg"]:
            raise ProjectOpsError("local_gsv_required", {})
        self._acquire_gate()
        argv = [self._python(), "-u", "-B", "-m", "voicepack_backend.setup_install",
                "--app-root", str(self.root), "--yes", "--only", "ffmpeg"]
        if payload.get("use_probe"):
            argv.append("--use-probe")
        try:
            return self._start("install", argv, parse=_parse_install)
        except ProjectOpsError:
            self._release_gate()
            raise

    def speaker_similarity(self) -> dict:
        from voicepack_backend.speaker_similarity import DOWNLOAD_BYTES, component_receipt

        receipt = component_receipt()
        return {"installed": receipt is not None, "download_bytes": DOWNLOAD_BYTES,
                "installed_bytes": int(receipt["installed_bytes"]) if receipt is not None else 0}

    def install_speaker_similarity(self, payload: dict) -> dict:
        if self._job is not None:
            raise ProjectOpsError("tools_installer_busy", {})
        argv = [sys.executable, "-u", "-B", "-m", "voicepack_backend.speaker_similarity", "install"]
        if "archive_path" in payload:
            raw = payload["archive_path"]
            if not isinstance(raw, str) or "\x00" in raw:
                raise ProjectOpsError("bad_params", {"field": "archive_path"})
            archive = Path(raw)
            if not archive.is_absolute() or archive.suffix.lower() != ".zip" or not archive.is_file():
                raise ProjectOpsError("bad_params", {"field": "archive_path"})
            argv += ["--archive", str(archive)]
        self._acquire_gate()
        try:
            return self._start("speaker_similarity", argv, parse=_parse_install)
        except ProjectOpsError:
            self._release_gate()
            raise

    def asr_runtime(self) -> dict:
        from voicepack_backend.asr_runtime_component import PACKAGE_ENGINES, component_receipt, package_status

        receipt = component_receipt() or {}
        return {"installed": bool(receipt), "version": receipt.get("version", ""),
                "engines": receipt.get("engines", []), "installed_bytes": receipt.get("installed_bytes", 0),
                "packages": {engine: package_status(engine) for engine in PACKAGE_ENGINES}}

    def install_asr_runtime(self, payload: dict) -> dict:
        from voicepack_backend.asr_runtime_component import PACKAGE_ENGINES, package_variants

        if self._job is not None:
            raise ProjectOpsError("tools_installer_busy", {})
        path = payload.get("archive_path")
        if not isinstance(path, str) or "\x00" in path:
            raise ProjectOpsError("bad_params", {"field": "archive_path"})
        archive = Path(path)
        if not archive.is_absolute() or archive.suffix.lower() != ".zip" or not archive.is_file():
            raise ProjectOpsError("bad_params", {"field": "archive_path"})
        engine = payload.get("engine")
        if engine is not None and engine not in PACKAGE_ENGINES:
            raise ProjectOpsError("bad_params", {"field": "engine"})
        variant = payload.get("variant")
        if variant is not None and (not engine or variant not in package_variants(engine)):
            raise ProjectOpsError("bad_params", {"field": "variant"})
        self._acquire_gate()
        self._asr_install_target = engine or "runtime"
        try:
            return self._start("asr_runtime", [sys.executable, "-u", "-B", "-m",
                               "voicepack_backend.asr_runtime_component", str(archive),
                               *(["--engine", engine] if engine else []),
                               *(["--variant", variant] if variant else [])], parse=_parse_install)
        except ProjectOpsError:
            self._release_gate()
            raise

    def verify(self) -> dict:
        targets = []
        skipped = []
        for name, root, manifest in VERIFY_TARGETS:
            base = self._paths.export_ffmpeg_dir.parents[1] if name == "ffmpeg" else self._installer_data_root
            if (base / manifest).is_file() and (base / root).is_dir():
                targets.append((name, str(base / root), str(base / manifest)))
            else:
                # 静默剔除会让面板显示「全部通过」，实际少校验了组件：如实记下并回报。
                skipped.append(name)
        if not targets:
            raise ProjectOpsError("tools_installer_nothing_to_verify", {})
        self._skipped_targets = skipped
        code = _VERIFY_CODE
        return self._start("verify", [self._python(), "-u", "-B", "-c", code, str(self.root),
                                      json.dumps(targets, ensure_ascii=False)],
                           parse=_parse_verify)

    def cancel(self) -> dict:
        if self._cancelled is None or self._job is None:
            return {"cancelled": False}
        self._cancelled.set()
        # 只在读循环里查令牌的取消是没有上界的：子进程进入长静默段
        # （deployment verify 哈希 GB 级清单期间不输出）就永远到不了检查点。
        # 旧安装器是直接异步 taskkill（installer_gui.py:2218-2228,2820-2832），这里同口径。
        try:
            self._job.kill_now()
        except Exception:  # noqa: BLE001 - 杀不掉仍由令牌与作业收尾兜底
            pass
        return {"cancelled": True}

    def state(self) -> dict:
        state = dict(self._last)
        state["skipped_targets"] = list(self._skipped_targets)
        return state

    def handle(self, op: str, payload: dict):
        handlers = {
            "tools.installer.components": lambda: self.components(),
            "tools.installer.resolve": lambda: self.resolve(payload),
            "tools.installer.pac": lambda: self.pac_configured(),
            "tools.installer.discover": lambda: self.discover(),
            "tools.installer.report.latest": lambda: self.report_latest(),
            "tools.installer.report.load": lambda: self.report_load(payload),
            "tools.installer.report.rank": lambda: self.report_rank(payload),
            "tools.installer.report.write": lambda: self.report_write(payload),
            "tools.installer.env": lambda: self.env_plan(),
            "tools.installer.probe": lambda: self.probe(payload),
            "tools.installer.start": lambda: self.start(payload),
            "tools.installer.speaker_similarity": self.speaker_similarity,
            "tools.installer.speaker_similarity.install": lambda: self.install_speaker_similarity(payload),
            "tools.installer.asr_runtime": self.asr_runtime,
            "tools.installer.asr_runtime.install": lambda: self.install_asr_runtime(payload),
            "tools.installer.verify": lambda: self.verify(),
            "tools.installer.cancel": lambda: self.cancel(),
            "tools.installer.state": lambda: self.state(),
        }
        handler = handlers.get(op)
        return handler() if handler is not None else None


# ---- 事件解析（子进程输出的 JSON → 面板进度） ----
def _parse_plan(event) -> dict:
    # plan 是一次性 JSON 数组（可带若干行文本）：整行就是一个 list。
    rows = event if isinstance(event, list) else [event]
    return {"plan_rows": rows}


def _parse_install(event: dict) -> dict:
    phase = str(event.get("phase") or "")
    payload = {"installer_phase": phase}
    for key in ("component", "stage", "done", "total", "percent", "message"):
        if key in event:
            payload[key] = event[key]
    return payload


def _parse_probe(event: dict) -> dict:
    phase = str(event.get("phase") or "")
    payload = {"installer_phase": phase}
    if phase == "probe_report":
        payload["report_path"] = str(event.get("path") or "")
    if phase == "probe_item":
        payload["component"] = str(event.get("set") or "")
    for key in ("completed", "total"):
        if key in event:
            payload[key] = event[key]
    return payload


def _parse_verify(event: dict) -> dict:
    phase = str(event.get("phase") or "")
    payload = {"installer_phase": phase}
    for key in ("component", "files", "total", "done", "message"):
        if key in event:
            payload[key] = event[key]
    return payload


#: 校验子进程：逐组件归一化清单 → `deployment verify`，逐行 JSON 回推。
_VERIFY_CODE = r'''
import json, subprocess, sys, tempfile
from pathlib import Path

# 清单归一化唯一实现在 component_plan（旧 GUI 与这里共用一份）。
from voicepack_backend.component_plan import normalized_manifest

root = Path(sys.argv[1])
targets = json.loads(sys.argv[2])

for name, rel, manifest in targets:
    path = root / manifest
    if not path.is_file():
        print(json.dumps({"phase": "skipped", "component": name, "message": "清单缺失"}), flush=True)
        continue
    scratch = Path(tempfile.mkdtemp(prefix="vocalis_verify_")) / "manifest.json"
    try:
        entries = normalized_manifest(name, path, scratch)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"phase": "skipped", "component": name, "message": str(exc)}), flush=True)
        continue
    print(json.dumps({"phase": "start", "component": name, "files": len(entries),
                      "total": len(entries)}), flush=True)
    code = subprocess.call([sys.executable, "-u", "-B", "-m", "voicepack_backend.deployment",
                            "verify", "--root", str(root / rel), "--manifest", str(scratch)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(json.dumps({"phase": "done" if code == 0 else "failed", "component": name,
                      "returncode": int(code)}), flush=True)
print(json.dumps({"phase": "finished"}), flush=True)
'''
