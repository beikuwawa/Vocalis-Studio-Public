"""工具域作业核（2026-11-04）：QThreadPool + 取消令牌 + 进度节流 + 状态事件。

写这个是因为 `service_main.py` 文件头的硬约束——**所有 op handler 在唯一 Qt 主线程
串行执行**。任何复制项目、跑 ffmpeg、装工具包的动作放同步 op 里都会把整个服务冻住。
所以四个工具域（手动调整 / 工具包 / 裁剪 / 安装器）统一走这里：

- `start()` 立刻返回 `{status:"started", operation}`，后续全走事件；
- 同一域同一时刻只跑一个作业（第二个 start 抛 `ProjectOpsError("tools_<域>_busy")`）；
- 取消 = 置 threading.Event；作业要么在自己检查点抛/返回，要么由 `_Job.run`
  兜底判令牌，终态一律 `cancelled`，不会报成 `done`；
- 进度节流：比例变化 < 2% 丢弃（与 `tools.migration.state` 同口径）；
- 失败一律 `{phase:"failed", error_code, detail}`，不抛回请求线程。

`domain` 是**完整 op 前缀**（`tools.clip` / `tools.packages`），事件名只在后面补
`.state`。2026-11-05 修：旧实现又补了一层 `tools.`，发出
`tools.tools.clip.state`，前端订阅的 `tools.clip.state` 一个都收不到。
"""

from __future__ import annotations

import threading

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from voicepack_service.project_ops import ProjectOpsError

#: 进度节流粒度（比例变化小于它就丢弃）。
PROGRESS_STEP = 0.02


def state_op(domain: str) -> str:
    """完整 op 前缀 → 状态事件名；已经是事件名就原样返回，绝不重复补前缀。"""
    return domain if domain.endswith(".state") else domain + ".state"


def busy_code(domain: str) -> str:
    """`tools.clip` → `tools_clip_busy`（与工具域其它稳定码同口径）。"""
    suffix = domain[len("tools."):] if domain.startswith("tools.") else domain
    return "tools_%s_busy" % suffix.rstrip(".").replace(".", "_")


def run_cancellable(command, cancelled, *, timeout=600.0, poll=0.05):
    """跑无窗口 CLI 并支持真取消；返回 `(kind, returncode, stderr)`。

    `kind` 是 `ok` / `cancelled` / `timeout` / `failed`。旧实现只回
    `(returncode, stderr)`，而超时是被 `kill()` 掉的、返回码照样是 1，
    调用方那句「code 不为 None 就算成功」会把超时当成正常完成，
    拿残缺的 stderr 出一份看起来合法的结果。

    stdin 一律 `DEVNULL`：服务进程的 stdin 是 IPC 管道，子进程（ffmpeg 会探测
    键盘输入）继承它之后可能阻塞在那条管道上，实测共享管道下会一直卡到超时。
    旧页面本来就带 `-nostdin`（clip_audio_workers.py:305）。

    stderr 必须**边跑边读**：Windows 匿名管道缓冲只有一页（4 KB 量级），
    23.7 分钟素材的 silencedetect 会写 34–40 KB 的 silence_start/end 行，
    只在退出后 `communicate()` 读就会让 ffmpeg 卡在写 stderr 上，作业一直等到
    600s 超时（真实素材走查实测：工具报 tools_clip_silence_timeout，直接
    跑同一条命令只要 3.9s）。
    """
    import subprocess
    import threading
    import time

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # Windows；其它平台为 0
    proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8",
                            errors="replace", creationflags=flags)
    chunks: list[str] = []

    def _drain() -> None:
        try:
            for line in proc.stderr:
                chunks.append(line)
        except (ValueError, OSError):  # 进程被杀时句柄先关：读到哪算哪
            pass

    reader = threading.Thread(target=_drain, daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout
    timed_out = False
    try:
        while proc.poll() is None:
            if cancelled():
                proc.kill()
                break
            if time.monotonic() > deadline:
                timed_out = True
                proc.kill()
                break
            time.sleep(poll)
        reader.join(timeout=5.0)
        code = proc.returncode
        stderr = "".join(chunks)
        if cancelled():
            return "cancelled", code, stderr
        if timed_out:
            return "timeout", code, stderr
        return ("ok", code, stderr) if code == 0 else ("failed", code, stderr)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()


class JobSignals(QObject):
    """作业线程 → 服务主线程（queued）。"""

    state = Signal(object)


class _Job(QRunnable):
    def __init__(self, operation, fn, signals, cancelled) -> None:
        super().__init__()
        self.operation = operation
        self.fn = fn
        self.signals = signals
        self.cancelled = cancelled
        self._last = -1.0

    def progress(self, ratio: float, stage: str = "", **details) -> None:
        ratio = max(0.0, min(1.0, float(ratio)))
        if abs(ratio - self._last) < PROGRESS_STEP and not stage:
            return
        self._last = ratio
        self.signals.state.emit({"phase": "running", "operation": self.operation,
                                 "ratio": round(ratio, 4), "stage": stage, **details})

    def run(self) -> None:
        # 作业排队期间就被取消：别再跑 fn（尤其别再起 ffmpeg）。
        if self.cancelled.is_set():
            self.signals.state.emit({"phase": "cancelled", "operation": self.operation,
                                     "error_code": "cancelled", "result": {}})
            return
        try:
            result = self.fn(self.progress, self.cancelled.is_set)
        except ProjectOpsError as exc:
            # 作业体内部发现的稳定码必须原样带出去，不能被下面的兜底压成 job_failed
            # （超时/失败这类结果只有作业体自己知道，压成 job_failed 就等于谎报原因）。
            cancelled = self.cancelled.is_set()
            self.signals.state.emit({
                "phase": "cancelled" if cancelled else "failed",
                "operation": self.operation,
                "error_code": "cancelled" if cancelled else exc.code,
                "params": dict(exc.params),
                "detail": "；".join("%s=%s" % pair for pair in sorted(exc.params.items()))[:200],
            })
            return
        except Exception as exc:  # noqa: BLE001 - 作业失败回事件，服务不倒
            cancelled = self.cancelled.is_set()
            self.signals.state.emit({
                "phase": "cancelled" if cancelled else "failed",
                "operation": self.operation,
                "error_code": "cancelled" if cancelled else "job_failed",
                "detail": str(exc),
            })
            return
        # 作业函数可能只检查了令牌就正常返回（clip.silence 就是这种）。这里兜底，
        # 否则取消后仍会发 done，面板会停在「作业已完成」而不是「已取消」。
        if self.cancelled.is_set():
            self.signals.state.emit({"phase": "cancelled", "operation": self.operation,
                                     "error_code": "cancelled",
                                     "result": result or {}})
            return
        self.signals.state.emit({"phase": "done", "operation": self.operation,
                                 "result": result or {}})


class JobRunner:
    """一个域一个 Runner：单作业门 + 最近一次投影（重开面板时回填）。"""

    def __init__(self, emit_event, domain: str) -> None:
        self.domain = domain
        self._emit = emit_event
        self._signals = JobSignals()
        self._signals.state.connect(self._forward)
        self._job = None        # {"cancelled": Event, "operation": str}
        self._last = {}         # 最近一次投影

    # ---- 事件 ----
    def _forward(self, payload: dict) -> None:
        if payload.get("phase") in ("done", "failed", "cancelled"):
            self._job = None
        self._last = dict(payload)
        if self._emit is not None:
            self._emit(state_op(self.domain), payload)

    def emit(self, payload: dict) -> None:
        """同步投影（面板打开/错误）也走同一条事件通道。"""
        self._last = dict(payload)
        if self._emit is not None:
            self._emit(state_op(self.domain), payload)

    # ---- 作业 ----
    def running(self) -> bool:
        return self._job is not None

    def start(self, operation: str, fn) -> dict:
        if self._job is not None:
            # 必须走 ProjectOpsError：service_main._dispatch_tools 只把它转成稳定错误码，
            # 普通 RuntimeError 会掉进 internal_error（前端拿不到「忙」语义）。
            raise ProjectOpsError(busy_code(self.domain), {"operation": operation})
        cancelled = threading.Event()
        self._job = {"cancelled": cancelled, "operation": operation}
        self._signals.state.emit({"phase": "starting", "operation": operation})
        QThreadPool.globalInstance().start(_Job(operation, fn, self._signals, cancelled))
        return {"status": "started", "operation": operation}

    def cancel(self) -> dict:
        job = self._job
        if job is None:
            return {"cancelled": False}
        job["cancelled"].set()
        return {"cancelled": True}

    def snapshot(self) -> dict:
        return dict(self._last)
