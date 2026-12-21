"""测试用视频下载 worker：复刻一次性 worker 的命令行与 JSON 行协议。

FAKE_VIDEO_DOWNLOAD_MODE:
    default  输出假进度并写出一个很小的文件
    hang     写出 .part/.ytdl/.temp 半成品后长时间阻塞（取消/清理测试）
    fail     输出 failed 行（稳定错误码）
    escape   把文件写到 --output-dir 之外并在 done 里上报（越界拒绝测试）
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path


def _emit(payload):
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--quality", default="480p")
    parser.add_argument("--merge", action="store_true")
    parser.add_argument("--cookie-file", default="")
    parser.add_argument("--ffmpeg-location", default="")
    args = parser.parse_args()
    if os.environ.get("VOICEPACK_VIDEO_DOWNLOAD_TEMP_DIR") and sys.stdin.readline().strip() != "start":
        return 1
    mode = os.environ.get("FAKE_VIDEO_DOWNLOAD_MODE", "default")
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    delay = float(os.environ.get("FAKE_VIDEO_DOWNLOAD_DELAY", "0.02") or 0)
    if mode == "hang":
        out = Path(os.environ["VOICEPACK_VIDEO_DOWNLOAD_TEMP_DIR"])
        (out / "fake-video.mp4.part").write_bytes(b"partial")
        (out / "fake-video.ytdl").write_text("{}", encoding="utf-8")
        (out / "fake-video.temp").write_bytes(b"temp")
        _emit({"type": "progress", "ratio": 0.1, "stage": "video",
               "downloaded_bytes": 10, "total_bytes": 100})
        time.sleep(30)
        _emit({"type": "done", "files": [], "filename": ""})
        return 0
    if mode == "fail":
        _emit({"type": "log", "level": "error", "message": "fake failure log"})
        _emit({"type": "progress", "ratio": 0.2, "stage": "video"})
        _emit({"type": "failed", "code": "video_download_failed",
               "detail": "fake failure"})
        return 1
    if mode == "escape":
        target = Path(os.environ["FAKE_VIDEO_DOWNLOAD_ESCAPE"])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"escaped")
        _emit({"type": "done", "files": [str(target)], "filename": target.name})
        return 0
    _emit({"type": "log", "level": "info", "message": "fake worker start"})
    if delay:
        time.sleep(delay)
    _emit({"type": "progress", "ratio": 0.25, "stage": "video",
           "downloaded_bytes": 25, "total_bytes": 100, "speed": 1024, "eta": 2})
    if delay:
        time.sleep(delay)
    _emit({"type": "progress", "ratio": 0.75, "stage": "audio",
           "downloaded_bytes": 75, "total_bytes": 100, "speed": 2048})
    if args.merge:
        _emit({"type": "progress", "ratio": 0.99, "stage": "merging"})
    name = os.environ.get("FAKE_VIDEO_DOWNLOAD_NAME", "fake-video.mp4")
    target = out / name
    target.write_bytes(b"fake-video-data")
    _emit({"type": "log", "level": "info", "message": "fake worker done"})
    _emit({"type": "done", "files": [str(target)], "filename": target.name})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
