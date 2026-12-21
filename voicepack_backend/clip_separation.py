"""素材处理：去背景音乐（BS-RoFormer 人声分离）的后端支撑。

边界：
- 权重与环境都由用户提供，本模块不下载、不打包、不写 runtime_selection.json；
- 分离在**一次性子进程**里跑（用户给的 Python 环境），不进常驻 GSV/ASR 会话；
- 只调用应用隔离 `tool/ffmpeg` 的 WAV 抽取/16bit PCM 转换能力；
- 输出校验：16bit PCM、时长与输入相差 ≤50ms、不是静音；不覆盖已有文件由
  调用方（clip_ops 的 unique_target）保证。

设置键（与裁剪工具偏好同存 user_data/vocalis-settings.ini，不写注册表）：
    clip_tool/separation_backend 分离后端：mini_onnx（默认）/ bs_roformer / mel_band
    clip_tool/separation_python  分离环境的 python.exe（三种后端共用）
    clip_tool/separation_model   权重：Mini 用 freq_weights.onnx；Revive2 用
                                 bs_roformer_revive2.ckpt；Mel-Band 用任意
                                 Mel-Band RoFormer .ckpt（同目录需有 config.yaml）
测试/部署覆盖：VOCALIS_SEPARATION_BACKEND / VOCALIS_SEPARATION_PYTHON /
VOCALIS_SEPARATION_MODEL / VOCALIS_SEPARATION_WORKER_SCRIPT（torch worker 替身）/
VOCALIS_SEPARATION_ONNX_WORKER_SCRIPT（ONNX worker 替身）/
VOCALIS_SEPARATION_MELBAND_WORKER_SCRIPT（Mel-Band worker 替身）环境变量优先。
边界：去除背景音乐、音效和大部分底噪，保留说话人声音；不去除其他人声；
唱歌的片段会被当作人声保留。Mini 权重 CC-BY-NC-4.0（禁止商用）；
Revive2 无许可证声明；Mel-Band 由用户自备权重与环境，程序不下载、不打包。
"""
from __future__ import annotations

import array
import json
import os
import queue
import subprocess
import threading
import time
import wave
from pathlib import Path

from .tool_paths import get_tool_paths
from PySide6.QtCore import QRunnable  # noqa: B7 后台探测作业基类（QThreadPool 既有全局池）

SETTING_PYTHON = "clip_tool/separation_python"
SETTING_MODEL = "clip_tool/separation_model"
SETTING_BACKEND = "clip_tool/separation_backend"
ENV_PYTHON = "VOCALIS_SEPARATION_PYTHON"
ENV_MODEL = "VOCALIS_SEPARATION_MODEL"
ENV_BACKEND = "VOCALIS_SEPARATION_BACKEND"
#: 测试替身：指向独立 worker 脚本（省略时用包内 -m 模块）。
ENV_WORKER_SCRIPT = "VOCALIS_SEPARATION_WORKER_SCRIPT"
#: 测试替身：ONNX worker 脚本（省略时用包内 -m 模块）。
ENV_ONNX_WORKER_SCRIPT = "VOCALIS_SEPARATION_ONNX_WORKER_SCRIPT"
#: 测试替身：Mel-Band worker 脚本（省略时用包内 -m 模块）。
ENV_MELBAND_WORKER_SCRIPT = "VOCALIS_SEPARATION_MELBAND_WORKER_SCRIPT"

#: 后端枚举：mini_onnx（默认，ONNX 路线）、bs_roformer（BS 家族 torch 路线）
#: 与 mel_band（Mel-Band 家族 torch 路线，权重由用户自备）。
BACKEND_MINI = "mini_onnx"
BACKEND_REVIVE = "bs_roformer"
BACKEND_MELBAND = "mel_band"
BACKENDS = (BACKEND_MINI, BACKEND_REVIVE, BACKEND_MELBAND)
DEFAULT_BACKEND = BACKEND_MINI

#: CPU 测得：Revive2 ~17–28x 实时 + 每次约 22s 加载（估 22x/22s）；
#: Mini ≈1.2x 实时 + 约 1s 加载（同批只加载一次的预估见批量入口）；
#: Mel-Band（Kim 权重，CPU，10s/44.1k/立体声）：加载 21.6s、推理 131.6s
#: = 13.2x 实时（torch 2.15.0+cpu，melband-roformer-infer 0.1.5）。
ESTIMATE_LOAD_SECONDS = 22.0
ESTIMATE_FACTOR = 22.0
MINI_ESTIMATE_LOAD_SECONDS = 1.0
MINI_ESTIMATE_FACTOR = 1.2
MELBAND_ESTIMATE_LOAD_SECONDS = 21.6
MELBAND_ESTIMATE_FACTOR = 13.2
#: 输出时长容差（毫秒）
DURATION_TOLERANCE_MS = 50
#: 非静音门：整段 RMS（16bit 归一化）低于该值判静音。
SILENCE_RMS = 1e-4

SAFETY_LIMIT_SECONDS = 6 * 60 * 60  # 只防死挂；正常取消由用户驱动

_CREATE_NO_WINDOW = 0x08000000
_CREATE_NEW_PROCESS_GROUP = 0x00000200


def _qsettings_value(key: str) -> str:
    from .portable_settings import make_qsettings

    try:
        return str(make_qsettings().value(key, "") or "").strip()
    except Exception:  # noqa: BLE001 - 偏好读失败按未配置处理
        return ""


def read_settings() -> dict:
    """返回 {python, model, backend}（环境变量优先，其次 INI 偏好）。

    backend 取环境变量/偏好；缺省或值不认识时回落默认 mini_onnx。
    """
    python = os.environ.get(ENV_PYTHON, "").strip() or _qsettings_value(SETTING_PYTHON)
    model = os.environ.get(ENV_MODEL, "").strip() or _qsettings_value(SETTING_MODEL)
    backend = os.environ.get(ENV_BACKEND, "").strip() or _qsettings_value(SETTING_BACKEND)
    return {"python": python, "model": model, "backend": normalize_backend(backend)}


def normalize_backend(value) -> str:
    """归一化后端值；空/未知回落 DEFAULT_BACKEND（校验仍回退默认，不报错）。"""
    text = str(value or "").strip()
    return text if text in BACKENDS else DEFAULT_BACKEND


#: 探测状态缓存 {(python, backend): {"state": "ok"/"failed", "detail", "ts"}}。
#: op 串行面上只查缓存：无有效缓存返回 checking 并派后台真探测回填；
#: 失败结果 60 秒过期重探，成功结果不过期（不再阻塞 op 线程最长 30 秒）。
_DEPENDENCY_CACHE: dict = {}
_PROBE_LOCK = threading.Lock()
_PROBING: set = set()
_PROBE_TTL_SECONDS = 60.0

#: 各后端必须能一次 import 的第三方依赖（B4：探测覆盖全部，不只 onnxruntime）。
#: torch 侧覆盖 torch + 具体推理包（此前不对称：revive 校验弱一档）。
_MINI_PROBE = "import onnxruntime, numpy, soundfile, scipy"
_TORCH_PROBE = "import torch, bs_roformer"
_MELBAND_PROBE = "import torch, mel_band_roformer"


def probe_snippet(backend: str) -> str:
    backend = normalize_backend(backend)
    if backend == BACKEND_MINI:
        return _MINI_PROBE
    if backend == BACKEND_MELBAND:
        return _MELBAND_PROBE
    return _TORCH_PROBE


def _probe_subprocess(python: str, snippet: str) -> "tuple":
    """真探测（只在后台线程里跑）：返回 (ok, detail=失败模块名/原因)。"""
    try:
        probe = subprocess.run(
            [python, "-c", snippet], capture_output=True, text=True,
            timeout=30, stdin=subprocess.DEVNULL, creationflags=_CREATE_NO_WINDOW)
        ok = probe.returncode == 0
        if ok:
            return True, ""
        lines = [line.strip() for line in (probe.stderr or "").splitlines()
                 if line.strip()]
        return False, (lines[-1] if lines else "import failed")
    except (OSError, subprocess.TimeoutExpired):
        return False, "probe_failed"


class _DependencyProbeJob(QRunnable):
    """后台探测作业：完成回填缓存并清排队标记（B7）。"""

    def __init__(self, python: str, backend: str, snippet: str):
        super().__init__()
        self._python = python
        self._backend = backend
        self._snippet = snippet

    def run(self):
        ok, detail = _probe_subprocess(self._python, self._snippet)
        with _PROBE_LOCK:
            _DEPENDENCY_CACHE[(self._python, self._backend)] = {
                "state": "ok" if ok else "failed",
                "detail": detail,
                "ts": time.monotonic()}
            _PROBING.discard((self._python, self._backend))


def _probe_state(python: str, backend: str) -> "tuple":
    """快路径（op 线程安全）：返回 ("ok"/"failed"/"checking", detail)。

    无有效缓存 → ("checking", "") 并派 QThreadPool（服务既有全局池）
    后台真探测；失败结果 60 秒过期重探，成功结果不过期。
    """
    from PySide6.QtCore import QThreadPool

    backend = normalize_backend(backend)
    python = str(python or "").strip()
    if not python:
        return "failed", ""
    # 测试/替身钩子（与 VOCALIS_SEPARATION_*_WORKER_SCRIPT 同族）：假 worker
    # 冒烟与隔离测试没有真依赖栈，探测恒过，不排后台作业。
    if os.environ.get("VOCALIS_SEPARATION_SKIP_PROBE", "").strip() == "1":
        return "ok", ""
    key = (python, backend)
    now = time.monotonic()
    with _PROBE_LOCK:
        entry = _DEPENDENCY_CACHE.get(key)
        if entry is not None:
            if entry["state"] == "ok" or (now - entry["ts"]) < _PROBE_TTL_SECONDS:
                return entry["state"], entry["detail"]
            _DEPENDENCY_CACHE.pop(key, None)
        if key not in _PROBING:
            _PROBING.add(key)
            QThreadPool.globalInstance().start(
                _DependencyProbeJob(python, backend, probe_snippet(backend)))
        return "checking", ""


def config_for(model: str) -> Path:
    """权重同目录的 config.yaml（Revive 发布包的固定布局）。"""
    return Path(model).expanduser().parent / "config.yaml"


def validate_settings(python: str, model: str,
                      backend: str = DEFAULT_BACKEND) -> dict:
    """校验所选后端的两项路径，返回 {configured, code, detail}；不抛异常。"""
    backend = normalize_backend(backend)
    python_path = Path(python).expanduser() if python else None
    model_path = Path(model).expanduser() if model else None
    if not python or not python_path.is_file():
        return {"configured": False, "code": "separation_python_missing",
                "detail": str(python_path or "")}
    if backend == BACKEND_MINI:
        if not model or not model_path.is_file():
            return {"configured": False, "code": "separation_model_missing",
                    "detail": str(model_path or "")}
        if model_path.suffix.lower() != ".onnx":
            return {"configured": False, "code": "separation_model_not_onnx",
                    "detail": str(model_path)}
        state, detail = _probe_state(str(python_path), backend)
        if state == "checking":
            # B7：探测进行中——显式 checking 态（configured=null），
            # 前端显示「检测中」而不是「未配置」。
            return {"configured": None, "code": "separation_checking",
                    "detail": ""}
        if state == "failed":
            return {"configured": False, "code": "separation_onnxruntime_missing",
                    "detail": detail or str(python_path)}
        return {"configured": True, "code": "", "detail": ""}
    if not model or not model_path.is_file():
        return {"configured": False, "code": "separation_model_missing",
                "detail": str(model_path or "")}
    config = config_for(model)
    if not config.is_file():
        return {"configured": False, "code": "separation_config_missing",
                "detail": str(config)}
    state, detail = _probe_state(str(python_path), backend)
    if state == "checking":
        return {"configured": None, "code": "separation_checking", "detail": ""}
    if state == "failed":
        # Mel-Band 缺的是 melband-roformer-infer（+torch），与 BS 家族的 bs_roformer
        # 是两套包，单独给稳定码，界面提示才能指对安装命令。
        return {"configured": False,
                "code": "separation_melband_deps_missing"
                        if backend == BACKEND_MELBAND else "separation_deps_missing",
                "detail": detail or str(python_path)}
    return {"configured": True, "code": "", "detail": ""}


def separation_status() -> dict:
    settings = read_settings()
    backend = settings["backend"]
    state = validate_settings(settings["python"], settings["model"], backend)
    result = {"python": settings["python"], "model": settings["model"],
              "backend": backend, **state}
    if backend == BACKEND_MINI:
        result["config"] = ""
    else:
        result["config"] = str(config_for(settings["model"])) if settings["model"] else ""
    return result


def write_settings(python: str, model: str,
                   backend: str = DEFAULT_BACKEND) -> dict:
    """保存两项路径与后端；写前校验，失败抛 ValueError（含稳定码）。"""
    backend = normalize_backend(backend)
    state = validate_settings(python, model, backend)
    if not state["configured"]:
        raise ValueError(state["code"])
    from .portable_settings import make_qsettings

    settings = make_qsettings()
    settings.setValue(SETTING_BACKEND, backend)
    settings.setValue(SETTING_PYTHON, str(Path(python).expanduser()))
    settings.setValue(SETTING_MODEL, str(Path(model).expanduser()))
    settings.sync()
    return separation_status()


def estimate_params(backend: str = DEFAULT_BACKEND) -> "tuple":
    """所选后端的 (加载秒数, 时长系数)；未测得的后端返回 (0.0, 0.0)。"""
    backend = normalize_backend(backend)
    if backend == BACKEND_MINI:
        return MINI_ESTIMATE_LOAD_SECONDS, MINI_ESTIMATE_FACTOR
    if backend == BACKEND_MELBAND:
        return MELBAND_ESTIMATE_LOAD_SECONDS, MELBAND_ESTIMATE_FACTOR
    return ESTIMATE_LOAD_SECONDS, ESTIMATE_FACTOR


def estimate_known(backend: str = DEFAULT_BACKEND) -> bool:
    """该后端有没有测得过的耗时系数（没有就让界面显示「未测得」，不编数字）。"""
    if normalize_backend(backend) != BACKEND_MELBAND:
        return True
    return MELBAND_ESTIMATE_FACTOR > 0.0


def estimate_seconds(duration_ms: int, backend: str = DEFAULT_BACKEND) -> int:
    load_seconds, factor = estimate_params(backend)
    return int(round(load_seconds + factor * max(0, duration_ms) / 1000.0))


def wav_duration_ms(path: Path) -> int:
    with wave.open(str(path), "rb") as handle:
        rate = handle.getframerate()
        if rate <= 0:
            raise ValueError("bad sample rate")
        return int(round(handle.getnframes() * 1000.0 / rate))


def validate_output(path: Path, expected_ms: int) -> dict:
    """校验分离出的 WAV：16bit PCM、时长 ±50ms、非静音。返回 {ok, code, detail}。"""
    try:
        with wave.open(str(path), "rb") as handle:
            channels = handle.getnchannels()
            width = handle.getsampwidth()
            rate = handle.getframerate()
            frames = handle.getnframes()
            raw = handle.readframes(frames)
    except (OSError, wave.Error) as exc:
        return {"ok": False, "code": "separation_output_unreadable", "detail": str(exc)}
    if width != 2:
        return {"ok": False, "code": "separation_output_not_pcm16",
                "detail": "sampwidth=%d" % width}
    if channels not in (1, 2) or rate <= 0 or frames <= 0:
        return {"ok": False, "code": "separation_output_invalid",
                "detail": "channels=%d rate=%d frames=%d" % (channels, rate, frames)}
    actual_ms = int(round(frames * 1000.0 / rate))
    if abs(actual_ms - int(expected_ms)) > DURATION_TOLERANCE_MS:
        return {"ok": False, "code": "separation_output_duration",
                "detail": "expected=%dms actual=%dms" % (expected_ms, actual_ms)}
    samples = array.array("h")
    samples.frombytes(raw[: len(raw) - (len(raw) % 2)])
    if not samples:
        return {"ok": False, "code": "separation_output_invalid", "detail": "no samples"}
    total = 0
    for value in samples:
        total += value * value
    rms = (total / len(samples)) ** 0.5 / 32768.0
    if rms < SILENCE_RMS:
        return {"ok": False, "code": "separation_output_silent",
                "detail": "rms=%.6f" % rms}
    return {"ok": True, "code": "", "detail": ""}


def convert_to_pcm16(source: Path, target: Path) -> None:
    """用应用隔离 ffmpeg 把分离输出转成 16bit PCM WAV（保留源采样率/声道）。"""
    proc = subprocess.run(
        [str(get_tool_paths().export_ffmpeg), "-y", "-v", "error", "-i", str(source),
         "-c:a", "pcm_s16le", str(target)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        stdin=subprocess.DEVNULL, creationflags=_CREATE_NO_WINDOW)
    if proc.returncode != 0 or not target.is_file():
        raise RuntimeError((proc.stderr or "ffmpeg failed").strip())


def _worker_command(python: str, input_wav: Path, out_dir: Path,
                    model: str, config: Path,
                    backend: str = DEFAULT_BACKEND) -> list:
    """按后端分派 worker 命令行（Revive2 torch / Mini ONNX / Mel-Band torch）。"""
    backend = normalize_backend(backend)
    if backend == BACKEND_MINI:
        script = os.environ.get(ENV_ONNX_WORKER_SCRIPT, "").strip()
        head = [python, script] if script else [
            python, "-m", "voicepack_backend.clip_separation_onnx_worker"]
        return head + ["--input", str(input_wav), "--output-dir", str(out_dir),
                       "--model", model]
    script_env = ENV_MELBAND_WORKER_SCRIPT if backend == BACKEND_MELBAND else ENV_WORKER_SCRIPT
    module = ("voicepack_backend.clip_separation_melband_worker"
              if backend == BACKEND_MELBAND else "voicepack_backend.clip_separation_worker")
    script = os.environ.get(script_env, "").strip()
    head = [python, script] if script else [python, "-m", module]
    return head + ["--input", str(input_wav), "--output-dir", str(out_dir),
                   "--model", model, "--config", str(config)]


def _kill_tree(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    try:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)],
                       capture_output=True, creationflags=_CREATE_NO_WINDOW)
    except OSError:
        try:
            process.kill()
        except OSError:
            pass
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _batch_worker_command(python: str, manifest_path: Path, model: str,
                          config: Path, backend: str) -> list:
    """批量 worker 命令行（清单协议见各 worker 模块 docstring）。"""
    backend = normalize_backend(backend)
    if backend == BACKEND_MINI:
        script = os.environ.get(ENV_ONNX_WORKER_SCRIPT, "").strip()
        head = [python, script] if script else [
            python, "-m", "voicepack_backend.clip_separation_onnx_worker"]
        return head + ["--manifest", str(manifest_path), "--model", model]
    script_env = ENV_MELBAND_WORKER_SCRIPT if backend == BACKEND_MELBAND else ENV_WORKER_SCRIPT
    module = ("voicepack_backend.clip_separation_melband_worker"
              if backend == BACKEND_MELBAND else "voicepack_backend.clip_separation_worker")
    script = os.environ.get(script_env, "").strip()
    head = [python, script] if script else [python, "-m", module]
    return head + ["--manifest", str(manifest_path), "--model", model,
                   "--config", str(config)]


def _spawn_worker(command: list) -> subprocess.Popen:
    """分离 worker 的统一启动（隐藏窗、新进程组、stdin DEVNULL）。"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(_repo_root()) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONUNBUFFERED"] = "1"
    return subprocess.Popen(
        command, cwd=str(_repo_root()), env=env, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace",
        creationflags=_CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP)


def run_separation_batch(manifest_path: Path, cancel_event=None, log=None,
                         on_item=None) -> dict:
    """批量分离：一个 worker（模型只加载一次）逐项处理清单。

    manifest_path: JSON {"items": [{index, input, output}…]}（切出阶段已写好）。
    on_item(index, payload)：逐项结果回调（父线程逐项转换/校验/换入）。
    取消：杀整棵进程树并抛 RuntimeError("separation_cancelled")；已完成段的
    成品已由 on_item 换入目标，保留。stdout/stderr 在 finally 显式关闭。
    """
    settings = read_settings()
    backend = settings["backend"]
    state = validate_settings(settings["python"], settings["model"], backend)
    if not state["configured"]:
        raise RuntimeError(state["code"] + ":" + state["detail"])
    model = str(Path(settings["model"]).expanduser())
    command = _batch_worker_command(settings["python"], Path(manifest_path),
                                    model, config_for(model), backend)
    process = _spawn_worker(command)
    lines: "queue.Queue[str]" = queue.Queue()

    def _pump() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            lines.put(line.rstrip("\n"))

    reader = threading.Thread(target=_pump, daemon=True)
    reader.start()
    started = time.time()
    last_payload = ""
    cancelled = False
    handled: set = set()
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                _kill_tree(process)
                break
            if time.time() - started > SAFETY_LIMIT_SECONDS:
                _kill_tree(process)
                raise RuntimeError("separation_timeout")
            try:
                line = lines.get(timeout=0.5)
            except queue.Empty:
                if process.poll() is not None:
                    break
                continue
            if log is not None and line.strip():
                log(line.strip())
            if line.lstrip().startswith("{"):
                try:
                    payload = json.loads(line.strip())
                except ValueError:
                    payload = None
                if isinstance(payload, dict) and "index" in payload and on_item:
                    handled.add(payload.get("index"))
                    on_item(payload.get("index"), payload)
                elif isinstance(payload, dict):
                    last_payload = line.strip()
    finally:
        if process.poll() is None:
            _kill_tree(process)
        reader.join(timeout=2)
        if process.stdout is not None:
            process.stdout.close()
    if cancelled:
        raise RuntimeError("separation_cancelled")
    if not last_payload:
        raise RuntimeError("separation_worker_no_result")
    try:
        summary = json.loads(last_payload)
    except ValueError as exc:
        raise RuntimeError("separation_worker_bad_result: %s" % exc)
    if not summary.get("ok"):
        raise RuntimeError(str(summary.get("error") or "separation_worker_failed"))
    return {"handled": handled, "done": int(summary.get("done") or 0)}


def run_separation(input_wav: Path, work_dir: Path, cancel_event=None, log=None,
                   backend: str = "") -> dict:
    """跑一次分离；返回 {vocals, instrumental, seconds}。

    backend 空 = 用所选后端（read_settings）；传值时覆盖（测试/显式后端）。
    cancel_event: threading.Event 形状（is_set()）；置位时杀整棵进程树并抛
    RuntimeError("separation_cancelled")。调用方负责删除 work_dir 里的半成品。
    log: 可调用，接收一行文本（进作业日志）。
    """
    settings = read_settings()
    backend = normalize_backend(backend or settings["backend"])
    state = validate_settings(settings["python"], settings["model"], backend)
    if not state["configured"]:
        raise RuntimeError(state["code"] + ":" + state["detail"])
    model = str(Path(settings["model"]).expanduser())
    out_dir = Path(work_dir) / "separation"
    out_dir.mkdir(parents=True, exist_ok=True)
    command = _worker_command(settings["python"], Path(input_wav), out_dir, model,
                              config_for(model), backend)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(_repo_root()) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONUNBUFFERED"] = "1"
    process = subprocess.Popen(
        command, cwd=str(_repo_root()), env=env, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace",
        creationflags=_CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP)
    lines: "queue.Queue[str]" = queue.Queue()

    def _pump() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            lines.put(line.rstrip("\n"))

    reader = threading.Thread(target=_pump, daemon=True)
    reader.start()
    started = time.time()
    last_payload = ""
    cancelled = False
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                _kill_tree(process)
                break
            if time.time() - started > SAFETY_LIMIT_SECONDS:
                _kill_tree(process)
                raise RuntimeError("separation_timeout")
            try:
                line = lines.get(timeout=0.5)
            except queue.Empty:
                if process.poll() is not None:
                    break
                continue
            if log is not None and line.strip():
                log(line.strip())
            if line.lstrip().startswith("{"):
                last_payload = line.strip()
    finally:
        if process.poll() is None:
            _kill_tree(process)
        reader.join(timeout=2)
        if process.stdout is not None:
            process.stdout.close()
    if cancelled:
        raise RuntimeError("separation_cancelled")
    if not last_payload:
        raise RuntimeError("separation_worker_no_result")
    try:
        payload = json.loads(last_payload)
    except ValueError as exc:
        raise RuntimeError("separation_worker_bad_result: %s" % exc)
    if not payload.get("ok"):
        raise RuntimeError(str(payload.get("error") or "separation_worker_failed"))
    vocals = Path(str(payload.get("vocals") or ""))
    if not vocals.is_file():
        raise RuntimeError("separation_worker_missing_vocals")
    return {"vocals": vocals,
            "instrumental": str(payload.get("instrumental") or ""),
            "seconds": round(time.time() - started, 1)}

