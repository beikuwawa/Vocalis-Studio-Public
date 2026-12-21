"""Read-only reference checks shared by card saves and GSV tasks (Python 3.9).

The pinned legacy and V5 TTS._set_prompt_semantic implementations decode mono
16 kHz audio and require 48,000..160,000 frames. No audio is trimmed or changed.
PCM WAVs are read completely here; other formats are fully decoded by the
already bundled FFmpeg, without importing Torch or an ASR model.
"""

import array
import math
import os
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

from .application_paths import get_app_paths
from .storage import file_hash

REFERENCE_SAMPLE_RATE = 16000
MIN_REFERENCE_FRAMES = 48000
MAX_REFERENCE_FRAMES = 160000
MAX_REFERENCE_BYTES = 64 * 1024 * 1024


class ReferenceAudioError(ValueError):
    pass


class ReferenceAudioCancelled(ReferenceAudioError):
    pass


def _check_cancel(cancelled):
    if cancelled and cancelled():
        raise ReferenceAudioCancelled("参考音频检查已取消，原音频保持不变。")


def _bounds(frames):
    if not MIN_REFERENCE_FRAMES <= frames <= MAX_REFERENCE_FRAMES:
        raise ReferenceAudioError("参考音频须为3～10秒，当前 %.3f 秒" % (frames / REFERENCE_SAMPLE_RATE))


def _pcm_frames(path, cancelled):
    """Read every PCM frame, including truncated WAV data ignored by headers."""
    try:
        audio = wave.open(str(path), "rb")
    except (wave.Error, EOFError):
        return None
    with audio:
        if audio.getcomptype() != "NONE" or audio.getsampwidth() not in (1, 2, 3, 4):
            return None
        rate, channels, count = audio.getframerate(), audio.getnchannels(), audio.getnframes()
        if rate < 1 or channels < 1 or count < 1:
            raise ReferenceAudioError("参考音频为空或采样信息无效。")
        size = channels * audio.getsampwidth()
        read = 0
        while True:
            _check_cancel(cancelled)
            data = audio.readframes(65536)
            if not data:
                break
            if len(data) % size:
                raise ReferenceAudioError("参考 WAV 的采样帧被截断。")
            read += len(data) // size
        if read != count:
            raise ReferenceAudioError("参考 WAV 数据被截断：应有 %s 帧，实际 %s 帧。" % (count, read))
        return int(round(read * REFERENCE_SAMPLE_RATE / rate)), {"source_rate": rate, "source_channels": channels}


def _ffmpeg_frames(path, ffmpeg_path, timeout, cancelled, work_dir):
    if ffmpeg_path is None:
        from .tool_paths import get_tool_paths
        ffmpeg_path = get_tool_paths().ffmpeg
    ffmpeg = Path(ffmpeg_path).resolve()
    if not ffmpeg.is_file():
        raise ReferenceAudioError("参考音频解码缺少内置 FFmpeg：" + str(ffmpeg))
    temporary_root = (Path(work_dir) if work_dir else
                      get_app_paths().ensure_directory(get_app_paths().temp_dir))
    with tempfile.TemporaryDirectory(prefix=".reference-decode-", dir=str(temporary_root)) as directory:
        raw, errors = Path(directory) / "decoded.f32", Path(directory) / "decode.log"
        command = [str(ffmpeg), "-nostdin", "-hide_banner", "-v", "error", "-xerror", "-i", str(path),
                   "-map", "0:a:0", "-vn", "-sn", "-dn", "-ac", "1", "-ar", str(REFERENCE_SAMPLE_RATE),
                   "-f", "f32le", "-y", str(raw)]
        started = time.monotonic()
        with errors.open("wb") as error_stream:
            try:
                process = subprocess.Popen(command, cwd=directory, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=error_stream,
                    env=get_app_paths().child_environment(),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError as exc:
                raise ReferenceAudioError("无法启动内置 FFmpeg：" + str(exc)) from exc
            try:
                while process.poll() is None:
                    _check_cancel(cancelled)
                    if time.monotonic() - started > timeout:
                        raise ReferenceAudioError("参考音频解码超过 %.0f 秒，已停止检查。" % timeout)
                    # An invalid long input cannot fill the disk while being
                    # decoded. Valid references still consume the whole file.
                    if raw.exists() and raw.stat().st_size > MAX_REFERENCE_FRAMES * 4:
                        raise ReferenceAudioError("参考音频超过当前 GSV 的10秒限制，请自行选择合适音频。")
                    time.sleep(.02)
                _check_cancel(cancelled)
                error_stream.flush()
                if process.returncode:
                    reason = errors.read_text(encoding="utf-8", errors="replace")[-3000:].strip()
                    raise ReferenceAudioError("参考音频解码失败：" + (reason or "FFmpeg 退出码 %s" % process.returncode))
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait()
        if not raw.is_file() or raw.stat().st_size == 0 or raw.stat().st_size % 4:
            raise ReferenceAudioError("参考音频没有完整可读取的音频采样。")
        frames = raw.stat().st_size // 4
        _bounds(frames)
        values = array.array("f")
        with raw.open("rb") as handle:
            values.frombytes(handle.read())
        if sys.byteorder != "little":
            values.byteswap()
        if not all(math.isfinite(value) for value in values):
            raise ReferenceAudioError("参考音频包含非有限音频采样。")
        return frames, {"decoder": str(ffmpeg)}


def validate_reference_audio(path, *, ffmpeg_path=None, gsv_version=None, timeout=30,
                             cancelled=None, expected_sha256=None, work_dir=None, decode=True):
    """Return actual full-decode metadata; call outside the GUI event thread."""
    _check_cancel(cancelled)
    path = Path(path).resolve()
    if not path.is_file():
        raise ReferenceAudioError("参考音频不存在：" + str(path))
    before = path.stat()
    if before.st_size < 1:
        raise ReferenceAudioError("参考音频为空：" + str(path))
    if before.st_size > MAX_REFERENCE_BYTES:
        raise ReferenceAudioError("参考音频超过64MB，请选择3～10秒短音频。")
    if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise ReferenceAudioError("参考音频检查超时设置无效。")
    if work_dir:
        work_dir = Path(work_dir).resolve()
        if not work_dir.is_dir():
            raise ReferenceAudioError("参考音频检查临时目录不存在。")
    if not decode:
        # UI metadata gates stay cheap. Actual card saves and worker execution
        # always call the full decoder; an undecodable header is not success.
        metadata = {"path": str(path), "size": before.st_size, "full_decode": False,
                    "gsv_version": gsv_version or ""}
        if path.suffix.lower() == ".wav":
            try:
                with wave.open(str(path), "rb") as audio:
                    rate, frames = audio.getframerate(), audio.getnframes()
                    if rate < 1 or frames < 1:
                        raise ReferenceAudioError("参考音频为空或采样信息无效。")
                    duration = frames / rate
                    _bounds(int(round(duration * REFERENCE_SAMPLE_RATE)))
                    metadata["duration_seconds"] = duration
            except (wave.Error, EOFError):
                pass  # Float WAV and compressed formats need the real decoder.
        return metadata
    decoded = _pcm_frames(path, cancelled) if path.suffix.lower() == ".wav" else None
    if decoded is None:
        decoded = _ffmpeg_frames(path, ffmpeg_path, timeout, cancelled, work_dir)
    frames, extra = decoded
    _bounds(frames)
    _check_cancel(cancelled)
    digest = file_hash(path)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ReferenceAudioError("检查期间参考音频发生改变，请重新选择。")
    if expected_sha256 and digest != expected_sha256:
        raise ReferenceAudioError("参考音频 SHA-256 与已保存记录不一致。")
    return {"path": str(path), "sha256": digest, "size": after.st_size,
            "duration_seconds": frames / REFERENCE_SAMPLE_RATE, "decoded_frames_16k": frames,
            "decoded_sample_rate": REFERENCE_SAMPLE_RATE, "finite": True, "full_decode": True,
            "gsv_version": gsv_version or "", **extra}
