"""B 站视频下载域（tools.video_download.*）的服务侧投影与一次性作业。"""
from __future__ import annotations

from pathlib import Path

from voicepack_backend import video_download as backend
from voicepack_service.project_ops import ProjectOpsError
from voicepack_service.tools_job import JobRunner


class _Event:
    """把 cancelled 回调适配成 threading.Event 形状。"""

    def __init__(self, is_cancelled) -> None:
        self._is_cancelled = is_cancelled

    def is_set(self) -> bool:
        return bool(self._is_cancelled())


class VideoDownloadOps:
    def __init__(self) -> None:
        self._emit = None
        self._runner = JobRunner(self._forward, "tools.video_download")
        self._last: dict = {}

    def bind_events(self, emit) -> None:
        self._emit = emit

    def _forward(self, op, payload) -> None:
        self._last = dict(payload)
        if self._emit is not None:
            self._emit(op, payload)

    def _event(self, payload) -> None:
        self._last = dict(payload)
        if self._emit is not None:
            self._emit("tools.video_download.state", payload)

    def settings_get(self) -> dict:
        return backend.settings_status()

    def settings_set(self, payload: dict) -> dict:
        python = payload.get("python") if "python" in payload else None
        directory = payload.get("directory") if "directory" in payload else None
        if directory is not None:
            value = str(directory or "").strip()
            if value and not Path(value).expanduser().is_dir():
                raise ProjectOpsError("video_download_dir_invalid", {"detail": value})
        return backend.write_settings(python=python, directory=directory)

    def probe(self, payload: dict) -> dict:
        python = str(payload.get("python") or "").strip() or backend.read_settings()["python"]
        return backend.probe_environment(python)

    def start(self, payload: dict) -> dict:
        raw_url = str(payload.get("url") or "").strip()
        try:
            url = backend.validate_url(raw_url)
        except ValueError as exc:
            raise ProjectOpsError(str(exc), {}) from exc
        quality = str(payload.get("quality") or backend.DEFAULT_QUALITY)
        if quality not in backend.QUALITIES:
            raise ProjectOpsError("bad_params", {"field": "quality"})
        merge = bool(payload.get("merge", True))
        cookie = str(payload.get("cookie_file") or "").strip()
        if cookie and not Path(cookie).expanduser().is_file():
            raise ProjectOpsError("video_download_cookie_missing", {"detail": cookie})
        settings = backend.read_settings()
        python = str(settings.get("python") or "").strip()
        if not python or not Path(python).expanduser().is_file():
            raise ProjectOpsError("video_download_python_missing", {"detail": python})
        directory = Path(str(backend.effective_directory(settings.get("directory")))).expanduser()
        if directory.exists() and not directory.is_dir():
            raise ProjectOpsError("video_download_dir_invalid", {"detail": str(directory)})
        if not directory.exists():
            try:
                directory.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ProjectOpsError("video_download_dir_invalid",
                                      {"detail": str(exc)}) from exc

        progress_state = {"ratio": 0.0}

        def work(progress, cancelled):
            progress(0.0, "starting")

            def on_progress(ratio, stage, **details):
                progress_state["ratio"] = ratio
                progress(ratio, stage, **details)

            def on_log(message):
                progress(progress_state["ratio"], "log", log=str(message))

            try:
                return backend.run_download(
                    url, directory, quality=quality, merge=merge,
                    cookie_file=cookie, python=python,
                    cancel_event=_Event(cancelled),
                    on_progress=on_progress, on_log=on_log)
            except ValueError as exc:
                raise ProjectOpsError(str(exc), {}) from exc
            except RuntimeError as exc:
                if cancelled():
                    raise ProjectOpsError("video_download_cancelled", {}) from exc
                code, _, detail = str(exc).partition(":")
                raise ProjectOpsError(code or "video_download_failed",
                                      {"detail": detail} if detail else {}) from exc

        return self._runner.start("download", work)

    def cancel(self) -> dict:
        return self._runner.cancel()

    def state(self) -> dict:
        return dict(self._last)

    def handle(self, op: str, payload: dict):
        handlers = {
            "tools.video_download.settings.get": lambda: self.settings_get(),
            "tools.video_download.settings.set": lambda: self.settings_set(payload),
            "tools.video_download.probe": lambda: self.probe(payload),
            "tools.video_download.start": lambda: self.start(payload),
            "tools.video_download.cancel": lambda: self.cancel(),
            "tools.video_download.state": lambda: self.state(),
        }
        handler = handlers.get(op)
        return handler() if handler is not None else None
