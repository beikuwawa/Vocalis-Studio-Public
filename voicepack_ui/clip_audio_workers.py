# Copyright (C) 2026 Diderde
# SPDX-License-Identifier: GPL-3.0-only
"""裁剪工具的音频后台工作器：波形包络解码 + 静音区间检测（QObject worker）。

移植自 WT-NameRelay ``app/audio/{models波形部分,waveform_service,silence_service}``
（2026-10-22，作者归属核实为本仓库用户本人；三者合并为一个模块，剪掉未用类）。
适配差异与 ``voicepack_backend/video_clip_service`` 一致：ffmpeg/ffprobe 走
``get_tool_paths().export_*`` 隔离实例，后台进程标志就地复制，其余逐字照抄。
"""

from __future__ import annotations

import array
import json
import subprocess
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from PySide6.QtCore import QObject, Signal, Slot

from voicepack_backend.tool_paths import get_tool_paths
from voicepack_backend.video_clip_service import parse_silence, silence_command

#: 后台子进程创建参数：无控制台 + 低于正常优先级（与 video_clip_service 同义）。
_BACKGROUND_FLAGS = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                     | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))


def _ffmpeg_exe() -> str:
    return str(get_tool_paths().export_ffmpeg)


def _ffprobe_exe() -> str:
    return str(get_tool_paths().export_ffprobe)


@dataclass(frozen=True, slots=True)
class WaveformEnvelope:
    """Immutable multi-resolution min/max envelope."""

    levels: tuple[tuple[tuple[float, float], ...], ...]
    sample_rate: int
    sample_count: int

    def level_for_width(self, pixel_width: int) -> tuple[tuple[float, float], ...]:
        if not self.levels:
            return ()
        target = max(1, pixel_width * 2)
        for level in self.levels:
            if len(level) <= target:
                return level
        return self.levels[-1]


class WaveformCache:
    """Process-local LRU cache keyed by path metadata; zoom never invokes FFmpeg.

    每条记录都是整条素材的多层包络（16K 档最细层，约 2MB 级），不能无界
    累积——``MAX_ENTRIES`` 封顶、按最近使用淘汰（OrderedDict 语义，普通
    dict 的相等比较照旧成立）。`prune()` 供测试/显式收缩，`clear()` 清空。

    任务 D · M5：这是旧 Widgets 页面专用的进程内缓存；产品路径
    （`tools.clip.waveform` / `audio.waveform`）的唯一 peaks 管线与内容寻址
    缓存是 `voicepack_service.audio_ops.peaks_from_file`。这里不改行为，
    也不删除——旧工具窗仍可用；新代码不要再往这里加第二套。
    """

    _lock: ClassVar[threading.Lock] = threading.Lock()
    _values: ClassVar[
        dict[tuple[str, int, int], tuple[int, WaveformEnvelope]]] = OrderedDict()
    #: 单进程最多留几份包络（8 份 ≈ 十几 MB 上限，够切素材来回用）
    MAX_ENTRIES: ClassVar[int] = 8
    hits: ClassVar[int] = 0
    misses: ClassVar[int] = 0

    @classmethod
    def key(cls, path: Path) -> tuple[str, int, int]:
        stat = path.stat()
        return (str(path.resolve()).casefold(), stat.st_size, stat.st_mtime_ns)

    @classmethod
    def get(cls, path: Path) -> tuple[int, WaveformEnvelope] | None:
        key = cls.key(path)
        with cls._lock:
            value = cls._values.get(key)
            if value is not None:
                cls.hits += 1
                # 命中即提升：淘汰永远从最久未用的那条开始
                cls._values.move_to_end(key)
            else:
                cls.misses += 1
            return value

    @classmethod
    def put(cls, path: Path, duration_ms: int, envelope: WaveformEnvelope) -> None:
        key = cls.key(path)
        with cls._lock:
            # Remove stale metadata variants for the same normalized path.
            for stale in [candidate for candidate in cls._values
                          if candidate[0] == key[0] and candidate != key]:
                cls._values.pop(stale, None)
            cls._values[key] = (duration_ms, envelope)
            cls._values.move_to_end(key)
            cls._trim_locked(None)

    @classmethod
    def _trim_locked(cls, limit: int | None) -> int:
        target = cls.MAX_ENTRIES if limit is None else max(0, int(limit))
        removed = 0
        while len(cls._values) > target:
            cls._values.popitem(last=False)
            removed += 1
        return removed

    @classmethod
    def prune(cls, limit: int | None = None) -> int:
        """把缓存收缩到 ``limit``（默认 MAX_ENTRIES）条，返回删掉的条数。"""
        with cls._lock:
            return cls._trim_locked(limit)

    @classmethod
    def clear(cls) -> None:
        with cls._lock:
            cls._values.clear()

    @classmethod
    def count(cls) -> int:
        with cls._lock:
            return len(cls._values)


def _aggregate(
    source: tuple[tuple[float, float], ...],
    factor: int = 4,
) -> tuple[tuple[float, float], ...]:
    return tuple(
        (
            min(value[0] for value in source[index : index + factor]),
            max(value[1] for value in source[index : index + factor]),
        )
        for index in range(0, len(source), factor)
    )


def probe_duration_ms(path: Path) -> int:
    """ffprobe 探时长（秒→毫秒）；损坏媒体的超时转成可见失败。"""
    try:
        result = subprocess.run(
            [
                _ffprobe_exe(),
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "json",
                str(path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_BACKGROUND_FLAGS,
            check=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"音频探测超时：{path}") from error
    return max(1, round(float(json.loads(result.stdout)["format"]["duration"]) * 1000))


class WaveformWorker(QObject):
    """Probe duration and decode a reusable multi-level waveform off the UI thread."""

    finished = Signal(str, int, object, str)

    def __init__(self, clip_id: str, path: Path,
                 duration_ms: int | None = None) -> None:
        """`duration_ms` 由调用方带来时可省掉内部那次 ffprobe。

        视频页在导入时已经探过时长，再探一次就是白跑一个进程；音频页不传，
        行为与原先完全一致。
        """
        super().__init__()
        self.clip_id = clip_id
        self.path = path
        self.duration_ms = duration_ms

    @Slot()
    def run(self) -> None:
        try:
            cached = WaveformCache.get(self.path)
            if cached is not None:
                duration_ms, envelope = cached
                self.finished.emit(self.clip_id, duration_ms, envelope, "")
                return
            # say no to perv. 调用方已知时长时不再拉起一次 ffprobe：每个素材
            # 少一个进程启动，导入批量素材时这段是纯省下来的
            known = self.duration_ms or 0
            duration_ms = (known if known > 0 else probe_duration_ms(self.path))
            sample_rate = 8_000
            result = subprocess.run(
                [
                    _ffmpeg_exe(),
                    "-v",
                    "error",
                    "-i",
                    str(self.path),
                    "-f",
                    "s16le",
                    "-ac",
                    "1",
                    "-ar",
                    str(sample_rate),
                    "-",
                ],
                capture_output=True,
                creationflags=_BACKGROUND_FLAGS,
                check=True,
                timeout=300,
            )
            values = array.array("h")
            values.frombytes(result.stdout)
            # say no to perv. PCM bytes 与 array 双份常驻放大内存峰值，
            # 转换完成即释放原始字节
            del result
            if not values:
                raise ValueError("音频未解码出 PCM 数据")
            # Level zero is bounded but preserves enough detail for 1 px/ms.
            buckets = min(16_384, max(256, len(values) // 4))
            step = max(1, len(values) // buckets)
            base = tuple(
                (
                    min(values[index : index + step]) / 32768,
                    max(values[index : index + step]) / 32768,
                )
                for index in range(0, len(values), step)
            )
            levels = [base]
            while len(levels[-1]) > 64:
                levels.append(_aggregate(levels[-1]))
            envelope = WaveformEnvelope(tuple(levels), sample_rate, len(values))
            WaveformCache.put(self.path, duration_ms, envelope)
            self.finished.emit(self.clip_id, duration_ms, envelope, "")
        except Exception as error:  # noqa: BLE001  # 工作线程边界：统一转为失败信号
            self.finished.emit(self.clip_id, 0, None, str(error))


@dataclass(frozen=True, slots=True)
class SilenceInterval:
    """一段静音，时间为所属片段裁切范围内的相对毫秒。"""

    start_ms: int
    end_ms: int


def parse_silence_log(stderr: str) -> list[SilenceInterval]:
    """薄包装：正则与区间解析的唯一实现在 ``video_clip_service.parse_silence``。"""
    return [SilenceInterval(start, end) for start, end in parse_silence(stderr)]


class _SilenceCancelled(Exception):
    """内部取消信号：与解码失败区分，界面据此显示「已取消」而非失败。"""


class SilenceDetectWorker(QObject):
    """对若干片段裁切范围逐一执行 silencedetect，全部在后台线程完成。

    取消每 100ms 轮询一次：命中即 terminate→kill 当前 ffmpeg，不再等
    单条命令跑完或 120s 超时；`cancelled` 标记供界面区分主动取消与失败。
    """

    finished = Signal(object, str)  # list[dict]（含 clip_id 与区间），error

    #: 单条素材的检测超时（秒）：超时文案说人话，不把整条 ffmpeg 命令塞进状态行
    TIMEOUT_S = 120
    #: 取消轮询间隔：既不让取消迟滞太久，也不空转吃 CPU
    POLL_S = 0.1

    def __init__(
        self,
        items: tuple[tuple[str, int, Path, int, int], ...],
        threshold_db: int,
        min_duration_ms: int,
        cancel_event: threading.Event,
    ) -> None:
        super().__init__()
        # (clip_id, 时间轴起点 ms, source_path, trim_start_ms, trim_end_ms)
        self._items = items
        # 共享命令构造器要原始 dB 与毫秒（保留旧页面的 50ms 下限）。
        self._noise_db = threshold_db
        self._min_ms = max(50, int(min_duration_ms))
        self._cancel_event = cancel_event
        self.cancelled = False

    def _run_item(self, source: Path, trim_start_ms: int,
                  trim_end_ms: int) -> str:
        """跑一条 silencedetect，返回 stderr 文本；取消/失败抛异常。"""
        # 唯一实现在 video_clip_service.silence_command；这里保留旧页面的
        # atrim/asetpts 形状（trim="filter"），命令行本身不再两处各写一遍。
        command = silence_command(
            _ffmpeg_exe(), source, trim_start_ms, trim_end_ms,
            self._noise_db, self._min_ms, trim="filter")
        process = subprocess.Popen(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_BACKGROUND_FLAGS,
        )
        started = time.monotonic()
        stderr = ""
        while True:
            if self._cancel_event.is_set():
                self._kill(process)
                raise _SilenceCancelled()
            if time.monotonic() - started > self.TIMEOUT_S:
                self._kill(process)
                raise RuntimeError("检测超时：素材过长或磁盘过慢")
            try:
                _, stderr = process.communicate(timeout=self.POLL_S)
                break
            except subprocess.TimeoutExpired:
                continue
        if process.returncode != 0:
            raise RuntimeError("无法解码该素材的音轨（可能损坏或编码不受支持）")
        return stderr

    @staticmethod
    def _kill(process: subprocess.Popen) -> None:
        if process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)

    @Slot()
    def run(self) -> None:
        results: list[dict] = []
        try:
            for clip_id, timeline_start_ms, source, trim_start_ms, trim_end_ms in self._items:
                stderr = self._run_item(source, trim_start_ms, trim_end_ms)
                # silencedetect 报告的是 trim 段内相对时间；换算回时间轴绝对
                # 坐标（timeline_start + rel），供切分定位与界面显示直接使用。
                for interval in parse_silence_log(stderr):
                    results.append(
                        {
                            "clip_id": clip_id,
                            "start_ms": timeline_start_ms + interval.start_ms,
                            "end_ms": timeline_start_ms + interval.end_ms,
                        }
                    )
        except _SilenceCancelled:
            self.cancelled = True
            self.finished.emit(None, "")
            return
        except (RuntimeError, OSError) as error:
            self.finished.emit(None, str(error))
            return
        self.finished.emit(results, "")
