"""B 站视频下载的一次性 worker：调用 yt-dlp，按行向 stdout 打 JSON。

输出行类型：
    {"type":"progress","ratio":0..1,"stage":"video|audio|downloading|merging", ...}
    {"type":"log","level":"info|warning|error","message":"..."}
    {"type":"done","files":[...],"filename":"..."}
    {"type":"failed","code":"...","detail":"..."}
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

QUALITY_SORT = {
    "480p": ["res:480"],
    "720p": ["res:720"],
    "1080p": ["res:1080"],
    "best": [],
}
DEFAULT_QUALITY = "480p"
OUTPUT_TEMPLATE = "%(title).150B [%(id)s] [%(format_id)s].%(ext)s"
HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/150.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.bilibili.com/",
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,image/apng,*/*;q=0.8"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Sec-Fetch-Mode": "navigate",
}


def _emit(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def _log(level: str, message: str) -> None:
    if message:
        _emit({"type": "log", "level": level, "message": str(message)})


def detect_media_kind(info: dict) -> str:
    vcodec = info.get("vcodec")
    acodec = info.get("acodec")
    if vcodec and vcodec != "none" and (not acodec or acodec == "none"):
        return "video"
    if acodec and acodec != "none" and (not vcodec or vcodec == "none"):
        return "audio"
    return "downloading"


class _Logger:
    def debug(self, message: str) -> None:
        return

    def info(self, message: str) -> None:
        _log("info", message)

    def warning(self, message: str) -> None:
        _log("warning", message)

    def error(self, message: str) -> None:
        _log("error", message)


class _DownloadState:
    def __init__(self, merge: bool) -> None:
        self.merge = bool(merge)
        self.completed_streams = 0
        self.downloaded_files: list[str] = []
        self.finished_files: list[str] = []
        self.final_files: list[str] = []

    def post_hook(self, filename: str) -> None:
        if filename and str(filename) not in self.final_files:
            self.final_files.append(str(filename))

    def progress_hook(self, data: dict) -> None:
        status = data.get("status")
        info = data.get("info_dict") or {}
        if not isinstance(info, dict):
            info = {}
        kind = detect_media_kind(info)
        if status == "downloading":
            downloaded = int(data.get("downloaded_bytes") or 0)
            total_raw = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            try:
                total = int(total_raw)
            except (TypeError, ValueError):
                total = 0
            stream_ratio = min(1.0, downloaded / total) if total > 0 else 0.0
            overall = (self.completed_streams + stream_ratio) / 2.0
            payload = {
                "type": "progress",
                "ratio": round(max(0.0, min(1.0, overall)), 4),
                "stage": kind,
                "downloaded_bytes": downloaded,
                "total_bytes": total,
            }
            speed = data.get("speed")
            if speed is not None:
                payload["speed"] = float(speed)
            eta = data.get("eta")
            if eta is not None:
                payload["eta"] = int(eta)
            _emit(payload)
        elif status == "finished":
            self.completed_streams = min(2, self.completed_streams + 1)
            filename = data.get("filename")
            if filename:
                self.downloaded_files.append(str(filename))
            _emit({
                "type": "progress",
                "ratio": round(self.completed_streams / 2.0, 4),
                "stage": kind,
            })
        elif status == "error":
            _log("warning", "download stream error")

    def postprocessor_hook(self, data: dict) -> None:
        status = data.get("status")
        if status == "started" and self.merge:
            _emit({"type": "progress", "ratio": 0.99, "stage": "merging"})
        if status == "finished":
            info = data.get("info_dict") or {}
            if not isinstance(info, dict):
                info = {}
            filename = info.get("filepath") or info.get("filename") or data.get("filepath")
            if filename and str(filename) not in self.finished_files:
                self.finished_files.append(str(filename))

    def files(self) -> list[str]:
        return list(self.finished_files or self.downloaded_files)


def build_options(args, state: _DownloadState) -> dict:
    quality = args.quality if args.quality in QUALITY_SORT else DEFAULT_QUALITY
    paths = {"home": str(Path(args.output_dir).resolve())}
    temp_dir = os.environ.get("VOICEPACK_VIDEO_DOWNLOAD_TEMP_DIR", "").strip()
    if temp_dir:
        paths["temp"] = str(Path(temp_dir).resolve())
    options = {
        "format": "bv*+ba/b" if args.merge else "bv,ba",
        "format_sort": list(QUALITY_SORT[quality]),
        "paths": paths,
        "outtmpl": OUTPUT_TEMPLATE,
        "noplaylist": True,
        "ignoreerrors": False,
        "abort_on_error": True,
        "overwrites": False,
        "continuedl": True,
        "retries": 8,
        "fragment_retries": 8,
        "extractor_retries": 3,
        "file_access_retries": 3,
        "concurrent_fragment_downloads": 2,
        "sleep_interval_requests": 0.75,
        "socket_timeout": 30,
        "windowsfilenames": True,
        "quiet": True,
        "no_warnings": False,
        "noprogress": True,
        "http_headers": dict(HTTP_HEADERS),
        "progress_hooks": [state.progress_hook],
        "post_hooks": [state.post_hook],
        "logger": _Logger(),
    }
    if args.merge:
        options["merge_output_format"] = "mp4"
        options["postprocessor_hooks"] = [state.postprocessor_hook]
    if args.cookie_file:
        options["cookiefile"] = args.cookie_file
    if args.ffmpeg_location:
        options["ffmpeg_location"] = args.ffmpeg_location
    return options


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--quality", default=DEFAULT_QUALITY)
    parser.add_argument("--merge", action="store_true")
    parser.add_argument("--cookie-file", default="")
    parser.add_argument("--ffmpeg-location", default="")
    args = parser.parse_args()
    if os.environ.get("VOICEPACK_VIDEO_DOWNLOAD_TEMP_DIR") and sys.stdin.readline().strip() != "start":
        return 1
    try:
        import yt_dlp
        from yt_dlp.utils import DownloadError
    except Exception as exc:  # noqa: BLE001
        _emit({"type": "failed", "code": "video_download_ytdlp_missing",
               "detail": str(exc)[:500]})
        return 1
    state = _DownloadState(args.merge)
    try:
        options = build_options(args, state)
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(args.url, download=True)
        files = list(state.final_files)
        if not files and isinstance(info, dict) and info.get("filepath"):
            files = [str(info["filepath"])]
        if not files:
            files = state.files()
        if not files:
            _emit({"type": "failed", "code": "video_download_output_missing",
                   "detail": "no downloaded files"})
            return 1
        _emit({
            "type": "done",
            "files": files,
            "filename": Path(files[0]).name,
        })
        return 0
    except DownloadError as exc:
        _emit({"type": "failed", "code": "video_download_failed",
               "detail": str(exc)[:1000]})
        return 1
    except Exception as exc:  # noqa: BLE001
        _emit({"type": "failed", "code": "video_download_failed",
               "detail": str(exc)[:1000]})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
