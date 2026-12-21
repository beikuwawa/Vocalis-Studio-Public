"""B 站视频下载后端：设置、网址校验、环境探测与一次性 worker 子进程。

边界：
- yt-dlp 只在一次性子进程里使用，不进常驻会话、不进 runtime_selection.json，
  不往 .venv 安装、程序不下载也不打包它；
- 环境和 Python 路径由用户提供（QSettings `clip_tool/download_python`）；
- 保存目录默认素材库根目录，落点必须位于保存目录之内；
- cookies 仅支持用户自选的 Netscape cookies.txt，不读取浏览器 Cookie。
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import stat
import subprocess
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from .tool_paths import get_tool_paths
from .win_job import WindowsJob

SETTING_PYTHON = "clip_tool/download_python"
SETTING_DIR = "clip_tool/download_dir"
ENV_PYTHON = "VOCALIS_VIDEO_DOWNLOAD_PYTHON"
ENV_DIR = "VOCALIS_VIDEO_DOWNLOAD_DIR"
ENV_WORKER_SCRIPT = "VOCALIS_VIDEO_DOWNLOAD_WORKER_SCRIPT"
ENV_SKIP_PROBE = "VOCALIS_VIDEO_DOWNLOAD_SKIP_PROBE"

ALLOWED_HOSTS = frozenset({
    "bilibili.com", "www.bilibili.com", "m.bilibili.com", "b23.tv",
})
QUALITIES = {
    "480p": ["res:480"],
    "720p": ["res:720"],
    "1080p": ["res:1080"],
    "best": [],
}
DEFAULT_QUALITY = "480p"

SAFETY_LIMIT_SECONDS = 6 * 60 * 60  # 只防死挂；正常取消由用户驱动
PROBE_TIMEOUT_SECONDS = 30
PROBE_FAILURE_TTL_SECONDS = 60.0

_CREATE_NO_WINDOW = 0x08000000
_CREATE_NEW_PROCESS_GROUP = 0x00000200

_PROBE_CACHE: dict = {}
_PROBE_LOCK = threading.Lock()

_PROBE_SNIPPET = (
    "import json\n"
    "try:\n"
    "    import yt_dlp\n"
    "    version = getattr(getattr(yt_dlp, 'version', None), '__version__', None) "
    "or getattr(yt_dlp, '__version__', 'unknown')\n"
    "    try:\n"
    "        import curl_cffi\n"
    "        curl = True\n"
    "    except Exception:\n"
    "        curl = False\n"
    "    print(json.dumps({'ok': True, 'version': str(version), 'curl_cffi': curl}))\n"
    "except Exception as exc:\n"
    "    print(json.dumps({'ok': False, 'detail': str(exc)}))\n"
)


def _qsettings_value(key: str) -> str:
    from .portable_settings import make_qsettings

    try:
        return str(make_qsettings().value(key, "") or "").strip()
    except Exception:  # noqa: BLE001 - 偏好读失败按未配置处理
        return ""


def read_settings() -> dict:
    """返回 {python, directory}（环境变量优先，其次 INI 偏好）。"""
    python = os.environ.get(ENV_PYTHON, "").strip() or _qsettings_value(SETTING_PYTHON)
    directory = os.environ.get(ENV_DIR, "").strip() or _qsettings_value(SETTING_DIR)
    return {"python": python, "directory": directory}


def default_download_dir() -> Path:
    """默认保存目录：素材库根目录。"""
    from .video_clip_service import default_clips_root

    return default_clips_root()


def effective_directory(directory: str = "") -> Path:
    raw = str(directory or "").strip()
    return Path(raw).expanduser() if raw else default_download_dir()


def settings_status() -> dict:
    settings = read_settings()
    return {
        "python": settings["python"],
        "directory": settings["directory"],
        "effective_directory": str(effective_directory(settings["directory"])),
        "library_root": str(default_download_dir()),
        "configured": bool(settings["python"]),
    }


def write_settings(*, python=None, directory=None) -> dict:
    """保存设置；只写入传入的字段（None 保留原值）。"""
    from .portable_settings import make_qsettings

    settings = make_qsettings()
    if python is not None:
        settings.setValue(SETTING_PYTHON, str(python).strip())
    if directory is not None:
        settings.setValue(SETTING_DIR, str(directory).strip())
    settings.sync()
    return settings_status()


def validate_url(url: str) -> str:
    """只接受 http/https 与指定 B 站主机名；非法时 ValueError(稳定码)。"""
    value = str(url or "").strip()
    if not value:
        raise ValueError("video_download_url_invalid")
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise ValueError("video_download_url_invalid") from exc
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError("video_download_url_scheme" if scheme else "video_download_url_invalid")
    host = (parts.hostname or "").lower()
    if not host:
        raise ValueError("video_download_url_invalid")
    if host not in ALLOWED_HOSTS:
        raise ValueError("video_download_url_host")
    return value


def _probe_subprocess(python: str) -> dict:
    """30 秒超时探测：import yt_dlp 与版本号；curl_cffi 只作提示。"""
    try:
        proc = subprocess.run(
            [python, "-c", _PROBE_SNIPPET], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=PROBE_TIMEOUT_SECONDS,
            stdin=subprocess.DEVNULL, creationflags=_CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "code": "video_download_probe_failed",
                "detail": str(exc)[:200], "version": "", "curl_cffi": False}
    payload = None
    for line in reversed((proc.stdout or "").splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            payload = parsed
            break
    if not isinstance(payload, dict):
        detail = ((proc.stderr or "").strip().splitlines() or ["probe failed"])[-1]
        return {"ok": False, "code": "video_download_probe_failed",
                "detail": detail[:200], "version": "", "curl_cffi": False}
    if not payload.get("ok"):
        return {"ok": False, "code": "video_download_ytdlp_missing",
                "detail": str(payload.get("detail") or "")[:200],
                "version": "", "curl_cffi": False}
    return {"ok": True, "code": "", "detail": "",
            "version": str(payload.get("version") or ""),
            "curl_cffi": bool(payload.get("curl_cffi"))}


def clear_probe_cache() -> None:
    with _PROBE_LOCK:
        _PROBE_CACHE.clear()


def probe_environment(python: str, *, use_cache: bool = True) -> dict:
    """探测指定 Python 是否可导入 yt_dlp；成功缓存不过期，失败 60 秒过期。"""
    python = str(python or "").strip()
    if not python:
        return {"ok": False, "code": "video_download_python_missing",
                "detail": "", "version": "", "curl_cffi": False}
    path = Path(python).expanduser()
    if not path.is_file():
        return {"ok": False, "code": "video_download_python_missing",
                "detail": python, "version": "", "curl_cffi": False}
    if os.environ.get(ENV_SKIP_PROBE, "").strip() == "1":
        return {"ok": True, "code": "", "detail": "",
                "version": "skipped", "curl_cffi": False}
    key = str(path)
    now = time.monotonic()
    with _PROBE_LOCK:
        entry = _PROBE_CACHE.get(key)
        if use_cache and entry is not None:
            if entry["ok"] or (now - entry["ts"]) < PROBE_FAILURE_TTL_SECONDS:
                result = dict(entry)
                result.pop("ts", None)
                return result
            _PROBE_CACHE.pop(key, None)
    result = _probe_subprocess(key)
    with _PROBE_LOCK:
        _PROBE_CACHE[key] = {**result, "ts": time.monotonic()}
    return result


def _ffmpeg_location() -> str:
    return str(get_tool_paths().export_ffmpeg.parent)


def worker_command(python: str, url: str, output_dir: Path, *, quality: str = DEFAULT_QUALITY,
                   merge: bool = True, cookie_file: str = "",
                   ffmpeg_location: str = "") -> list:
    script = os.environ.get(ENV_WORKER_SCRIPT, "").strip()
    head = [python, script] if script else [
        python, "-B", "-m", "voicepack_backend.video_download_worker"]
    command = head + [
        "--url", url, "--output-dir", str(output_dir), "--quality", quality,
    ]
    if merge:
        command.append("--merge")
    if cookie_file:
        command += ["--cookie-file", cookie_file]
    if ffmpeg_location:
        command += ["--ffmpeg-location", ffmpeg_location]
    return command


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _spawn_worker(command: list, extra_env: dict | None = None) -> subprocess.Popen:
    """隐藏窗、新进程组、stdin 启动门、cwd/PYTHONPATH 指向仓库根。"""
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    env["PYTHONPATH"] = str(_repo_root()) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.Popen(
        command, cwd=str(_repo_root()), env=env, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, stdin=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        creationflags=_CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP)


def _is_reparse_point(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _inside(directory: Path, target: Path) -> bool:
    try:
        return os.path.commonpath([
            os.path.normcase(str(directory)),
            os.path.normcase(str(target)),
        ]) == os.path.normcase(str(directory))
    except ValueError:
        return False


def run_download(url: str, directory, *, quality: str = DEFAULT_QUALITY, merge: bool = True,
                 cookie_file: str = "", python: str = "", ffmpeg_location: str = "",
                 cancel_event=None, on_progress=None, on_log=None) -> dict:
    """跑一次下载；返回 {file, files, filename, directory, seconds}。

    cancel_event: threading.Event 形状（is_set()）；置位时杀整棵进程树、清掉本次
    半成品并抛 RuntimeError("video_download_cancelled")。
    """
    url = validate_url(url)
    quality = str(quality or DEFAULT_QUALITY)
    if quality not in QUALITIES:
        raise ValueError("video_download_quality_invalid")
    target_dir = Path(directory).expanduser()
    if not python:
        python = read_settings()["python"]
    python = str(python or "").strip()
    if not python or not Path(python).expanduser().is_file():
        raise RuntimeError("video_download_python_missing:" + python)
    cookie = str(cookie_file or "").strip()
    if cookie and not Path(cookie).expanduser().is_file():
        raise RuntimeError("video_download_cookie_missing:" + cookie)
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        target_dir = target_dir.resolve()
    except OSError as exc:
        raise RuntimeError("video_download_dir_invalid:" + str(exc)) from exc
    if not target_dir.is_dir():
        raise RuntimeError("video_download_dir_invalid:" + str(target_dir))
    location = ffmpeg_location or _ffmpeg_location()
    temp_dir = target_dir / (".vocalis-dl-" + uuid.uuid4().hex)
    command = worker_command(
        str(Path(python).expanduser()), url, target_dir, quality=quality, merge=bool(merge),
        cookie_file=str(Path(cookie).expanduser()) if cookie else "",
        ffmpeg_location=location)
    # 仅清理本次任务的独占目录。保存目录内的新 .part 可能属于其他下载。
    job = WindowsJob()
    temp_dir.mkdir()
    process = None
    try:
        process = _spawn_worker(
            command, extra_env={"VOICEPACK_VIDEO_DOWNLOAD_TEMP_DIR": str(temp_dir)})
        job.assign(process.pid)
        with process.stdin as gate:
            gate.write("start\n")
    except (OSError, ValueError):
        job.close()
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.communicate()
        temp_dir.rmdir()
        raise
    lines: "queue.Queue[str]" = queue.Queue()

    def _pump() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            lines.put(line.rstrip("\n"))

    reader = threading.Thread(target=_pump, daemon=True)
    reader.start()
    started = time.time()
    ratio = 0.0
    stage = "starting"
    done_payload = None
    failed_payload = None
    cancelled = False
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            if time.time() - started > SAFETY_LIMIT_SECONDS:
                raise RuntimeError("video_download_timeout:%d" % SAFETY_LIMIT_SECONDS)
            try:
                line = lines.get(timeout=0.5)
            except queue.Empty:
                if process.poll() is not None:
                    break
                continue
            stripped = line.strip()
            if not stripped:
                continue
            payload = None
            if stripped.startswith("{"):
                try:
                    parsed = json.loads(stripped)
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict):
                    payload = parsed
            if payload is None:
                if on_log is not None:
                    on_log(stripped)
                continue
            kind = payload.get("type")
            if kind == "progress":
                if payload.get("ratio") is not None:
                    ratio = max(0.0, min(1.0, float(payload.get("ratio"))))
                if payload.get("stage"):
                    stage = str(payload.get("stage"))
                if on_progress is not None:
                    details = {key: value for key, value in payload.items()
                               if key not in ("type", "ratio", "stage")}
                    on_progress(ratio, stage, **details)
            elif kind == "log":
                if on_log is not None:
                    on_log(str(payload.get("message") or ""))
            elif kind == "done":
                done_payload = payload
            elif kind == "failed":
                failed_payload = payload
            elif on_log is not None:
                on_log(stripped)
    finally:
        job.close()
        process.wait(timeout=10)
        reader.join(timeout=2)
        if process.stdout is not None:
            process.stdout.close()
        if not _is_reparse_point(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)
    if cancelled:
        raise RuntimeError("video_download_cancelled")
    if failed_payload is not None:
        code = str(failed_payload.get("code") or "video_download_failed")
        detail = str(failed_payload.get("detail") or "")
        raise RuntimeError(code + ((":" + detail) if detail else ""))
    if done_payload is None:
        raise RuntimeError("video_download_worker_no_result")
    raw_files = done_payload.get("files")
    if not isinstance(raw_files, list):
        raw_files = [raw_files] if raw_files else []
    files = [str(item) for item in raw_files if str(item or "").strip()]
    if not files:
        raise RuntimeError("video_download_output_missing")
    resolved_files = []
    for raw in files:
        candidate = Path(raw)
        try:
            resolved = candidate.resolve()
        except OSError:
            resolved = candidate.absolute()
        if not _inside(target_dir, resolved):
            raise RuntimeError("video_download_output_outside:" + raw)
        if not resolved.is_file():
            raise RuntimeError("video_download_output_missing:" + raw)
        resolved_files.append(resolved)
    return {
        "file": str(resolved_files[0]),
        "files": [str(path) for path in resolved_files],
        "filename": resolved_files[0].name,
        "directory": str(target_dir),
        "seconds": round(time.time() - started, 2),
    }
