# Copyright (C) 2026 Diderde
# SPDX-License-Identifier: GPL-3.0-only
"""视频裁剪后端：剪辑模型纯逻辑 + ffmpeg 流复制落盘 + 说话人文件夹。

移植自 WT-NameRelay `app/services/video_clip_service.py`（2026-10-22，作者归属
核实为本仓库用户本人，照抄移植 + 环境适配，见 verification/t6_port_plan）。
适配差异只有三处，算法与语义零改动：

1. ffmpeg/ffprobe 定位换本工作区隔离实例 ``get_tool_paths().export_ffmpeg``
   （应用自带 tool/ffmpeg；不再用 GSV 运行时的副本）。已实测该构建具备
   本模块全部 LGPL 基线能力（png / pcm_s16le / fps/scale/tile/atrim）；
   仍不触碰任何 GPL 编解码器（``-c copy`` 流复制、png、pcm）。
2. 后台子进程标志就地复制（CREATE_NO_WINDOW + BELOW_NORMAL_PRIORITY），
   语义与上游 BACKGROUND_FLAGS 一致，避免为两个位跨仓库引依赖。
3. 素材库/清单根目录换程序旁 ``user_data/video_clip``（不写 AppData/注册表），
   ``VOICEWT_CLIP_LIBRARY`` 环境变量可整体重定向（隔离测试用）。

许可边界：落盘仅使用 LGPL 基线能力（解封装 / ``-c copy`` 流复制 / 封装），
不触碰任何 GPL 编解码器；裁切按关键帧对齐（流复制不做重编码），GUI 时间轴
上的裁剪点仍为精确值，落盘时刻对齐到不晚于起点的最近关键帧。
"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from voicepack_backend.tool_paths import get_tool_paths

SPEAKER_FOLDER_NAMES = ("说话人A", "说话人B", "说话人C")
#: 说话人下的两种用途：训练素材（微调训练后再 TTS 生成成员组语音）与
#: 使用素材（直接导入作为成员组语音）。
PURPOSE_FOLDERS = ("训练素材", "使用素材")

#: 最短保留段（毫秒）：低于该长度的框选/修边一律拒绝，避免零宽片段
MIN_SEGMENT_MS = 50

# ---------------------------------------------------------------- 常量下沉（M5）
# 以下常量与纯函数是服务侧（voicepack_service/clip_ops.py）与旧页面
# （voicepack_ui/clip_tool_page.py、clip_audio_workers.py）的唯一来源：
# 默认值、正则、命名规则、后缀、缓存目录都只在这里写一遍。

#: 静音检出默认值：与旧页面 clip_tool_page.py:159-162 同源（−35 dB / 250 ms）。
SILENCE_DEFAULT_NOISE_DB = -35.0
SILENCE_DEFAULT_MIN_MS = 250
_SILENCE_START = re.compile(r"silence_start:\s*([0-9.]+)")
_SILENCE_END = re.compile(r"silence_end:\s*([0-9.]+)")

#: 导出模式；wav 固定 `.wav`，stream copy 沿用源容器后缀（旧页面口径），
#: 源没有后缀时才退到 `.mp4`。wav_separated = 抽 WAV 后跑 BS-RoFormer 人声分离，
#: 只写人声（16bit PCM），中间文件清理；环境/权重由用户配置（见 clip_separation）。
EXPORT_MODES = ("wav", "stream", "wav_separated")
EXPORT_FALLBACK_SUFFIX = ".mp4"
SEPARATED_EXPORT_MODES = ("wav_separated",)


def is_separated_mode(fmt: str) -> bool:
    return str(fmt) in SEPARATED_EXPORT_MODES

#: 缓存目录（相对素材库根）：缩略图与胶片带，只写文件不进 IPC。
THUMBNAIL_DIR_NAME = ".thumbs"
FILMSTRIP_DIR_NAME = ".strips"

#: 素材库根下的内部目录（不是说话人）。扫描说话人/素材时必须排除：否则
#: `.thumbs` / `.strips` 会被当成两个说话人显示在界面上，还会被
#: list_speaker_folders() 建出「训练素材」「使用素材」子目录（测得）。
INTERNAL_DIR_NAMES = frozenset({THUMBNAIL_DIR_NAME, FILMSTRIP_DIR_NAME})


def is_speaker_dir(path: Path) -> bool:
    """目录是否算说话人目录：排除产品内部缓存目录。

    只按名字精确排除已知内部目录，不用「点开头」通配——Windows 下点开头
    目录不隐藏，用户确实可能用这类名字命名说话人，通配会误吞用户目录。
    """
    return path.is_dir() and path.name not in INTERNAL_DIR_NAMES


class ClipNameExhausted(RuntimeError):
    """撞名顺延到上限仍无空位。

    继承 ``RuntimeError``：旧页面 `except RuntimeError` 的兜底分支保持不变。
    """

    def __init__(self, name: str) -> None:
        self.name = name
        super().__init__("无法为导出文件找到不撞名的名字：%s" % name)


def silence_command(ffmpeg: str, source: Path, start_ms: int, end_ms: int,
                    noise_db: float = SILENCE_DEFAULT_NOISE_DB,
                    min_ms: int = SILENCE_DEFAULT_MIN_MS, *, trim: str = "seek") -> list[str]:
    """silencedetect 的 argv。

    ``trim="seek"``：输入侧 `-ss/-t`（服务侧作业的既有形状，长片不用从前解）；
    ``trim="filter"``：`atrim + asetpts`（旧页面 workers 的既有形状）。
    两种写法的检出结果一致，`noise=-35dB` 与线性 0.0177828 等价。
    """
    filter_expr = "silencedetect=noise=%.1fdB:d=%.3f" % (float(noise_db), int(min_ms) / 1000.0)
    if trim == "filter":
        return [
            ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "info",
            "-i", str(source), "-vn",
            "-af", ("atrim=start=%.3f:end=%.3f,asetpts=PTS-STARTPTS,%s"
                    % (int(start_ms) / 1000.0, int(end_ms) / 1000.0, filter_expr)),
            "-f", "null", os.devnull,
        ]
    return [
        ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-loglevel", "info",
        "-ss", "%.3f" % (int(start_ms) / 1000.0),
        "-t", "%.3f" % ((int(end_ms) - int(start_ms)) / 1000.0),
        "-i", str(source), "-vn", "-af", filter_expr, "-f", "null", "-",
    ]


def parse_silence(stderr: str, offset_ms: int = 0) -> list[list[int]]:
    """从 silencedetect 的 stderr 里取静音区间（毫秒，已加区间偏移）。"""
    starts = [float(value) for value in _SILENCE_START.findall(stderr)]
    ends = [float(value) for value in _SILENCE_END.findall(stderr)]
    intervals: list[list[int]] = []
    for index, begin in enumerate(starts):
        if index >= len(ends):
            continue
        start = int(offset_ms) + int(round(begin * 1000))
        finish = int(offset_ms) + int(round(ends[index] * 1000))
        if finish > start:
            intervals.append([start, finish])
    return intervals


def export_suffix(fmt: str, source: Path | None = None) -> str:
    """导出后缀：wav 与 wav_separated 固定 `.wav`；stream copy 沿用源容器。"""
    if fmt in ("wav", "wav_separated"):
        return ".wav"
    suffix = Path(source).suffix.lower() if source is not None else ""
    return suffix or EXPORT_FALLBACK_SUFFIX


def source_stamped_names(stem: str, count: int, suffix: str, *,
                         stamp: str | None = None) -> list[str]:
    """「沿用源文件名」：`<源名>_<HHMMSSmmm>[_序号]<后缀>`（旧页面同口径）。"""
    moment = stamp or (time.strftime("%H%M%S")
                       + "%03d" % (int(time.time() * 1000) % 1000))
    return ["%s_%s%s%s" % (stem, moment,
                           ("_%02d" % (index + 1)) if count > 1 else "", suffix)
            for index in range(count)]


def unique_clip_target(target: Path, limit: int = 1000) -> Path:
    """落盘不覆盖既有文件：撞名按 ``-2``/``-3`` 顺延（确定性）。"""
    if not target.exists():
        return target
    for index in range(2, limit + 1):
        candidate = target.with_name("%s-%d%s" % (target.stem, index, target.suffix))
        if not candidate.exists():
            return candidate
    raise ClipNameExhausted(target.name)


def thumbnail_dir(root: Path) -> Path:
    return Path(root) / THUMBNAIL_DIR_NAME


def filmstrip_dir(root: Path) -> Path:
    return Path(root) / FILMSTRIP_DIR_NAME


class ExportCancelled(Exception):
    """导出被用户取消：已写完的文件保留，当前半成品由服务层删除。"""

#: 后台 ffmpeg/ffprobe 的进程创建参数：无控制台 + 低于正常优先级，
#: 免得导入抽帧跟界面渲染抢 CPU。非 Windows 上取不到有效位，等价于不传。
_BACKGROUND_FLAGS = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                     | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))


def _background_flags() -> dict:
    return {"creationflags": _BACKGROUND_FLAGS}


def _ffmpeg_exe() -> str:
    return str(get_tool_paths().export_ffmpeg)


def _ffprobe_exe() -> str:
    return str(get_tool_paths().export_ffprobe)


#: 素材库根的自定义位置（user_data/vocalis-settings.ini 键，不用注册表）
CLIP_LIBRARY_SETTING = "clip_tool/library_root"


def _custom_library_root() -> Path | None:
    """界面选择的素材库位置（已是说话人目录的父目录）；未设置为 None。"""
    from .portable_settings import make_qsettings  # 调用期惰性导入：保持本模块可被无 Qt 环境审计

    try:
        custom = str(make_qsettings().value(CLIP_LIBRARY_SETTING, "") or "").strip()
    except Exception:  # noqa: BLE001  偏好读失败不该让导入/导出不可用
        return None
    return Path(custom) if custom else None


def config_dir() -> Path:
    """素材库/时长清单的应用数据根。

    优先级：``VOICEWT_CLIP_LIBRARY`` 环境变量（隔离测试/临时重定向，保持
    旧语义：素材在 ``<env>/clips``）→ 程序旁 INI ``clip_tool/library_root``
    （界面「更改素材库位置」写入，本身就是说话人父目录）→ 程序旁
    ``user_data/video_clip``。默认不写 AppData/注册表；不迁移、不删除旧库。
    """
    override = os.environ.get("VOICEWT_CLIP_LIBRARY")
    if override:
        return Path(override)
    custom = _custom_library_root()
    if custom is not None:
        return custom
    from .application_paths import get_app_paths

    return get_app_paths().data_dir / "video_clip"


@dataclass(frozen=True, slots=True)
class VideoAsset:
    """已导入的视频素材（探测结果）。

    fps/分辨率/音轨是 T4 新增的可选探测结果：默认 None，保证旧调用与旧时长
    清单（只有 duration/size）仍能构造；未知项按"未探测到"处理，不猜默认值。
    """

    path: Path
    duration_ms: int
    size_bytes: int
    fps: float | None = None
    width: int | None = None
    height: int | None = None
    has_audio: bool | None = None


@dataclass(slots=True)
class ClipSegment:
    """时间轴上的一个保留片段（毫秒，闭开区间）。

    `text`/`export` 是台词表（会话内视图）的附属状态：默认空文本、默认勾选
    导出，保证旧构造与旧测试不传这两个参数也能工作。由裁剪服务按素材指纹保存和恢复。
    """

    start_ms: int
    end_ms: int
    text: str = ""
    export: bool = True


class ClipTimelineModel:
    """纯逻辑剪辑模型：排序不重叠的保留片段 + 播放头 + 选中态。

    语义（与剪映对齐的阉割版）：
    - 向左裁剪 = 选中段起点推进到播放头（砍掉段内播放头左侧部分）；
    - 向右裁剪 = 选中段终点回缩到播放头；
    - 从中裁剪 = 选中段在播放头处一分为二；
    - 删除 = 移除选中段（该区间不再保留）。

    撤销/重做：每次"会真正改动"的操作前压一份 (segments, selected) 快照。
    拖拽修边 / 整段平移每帧 mousemove 都会改动模型，由界面在按下时
    `begin_gesture(kind)` 压一步、抬起时 `end_gesture()`，手势内的改动不再
    重复入栈——否则一次拖拽要按几十下 Ctrl+Z 才回到拖拽前。
    """

    #: 撤销栈上限：段列表很小，64 步足够覆盖一次剪辑会话的手误
    HISTORY_LIMIT = 64

    def __init__(self, duration_ms: int) -> None:
        if duration_ms <= 0:
            raise ValueError("duration must be positive")
        self.duration_ms = duration_ms
        self.segments: list[ClipSegment] = [ClipSegment(0, duration_ms)]
        self.selected: int | None = None
        self.playhead_ms = 0
        self._undo: list[tuple[list[ClipSegment], int | None]] = []
        self._redo: list[tuple[list[ClipSegment], int | None]] = []
        self._gesture = ""

    # ---------------------------------------------------------------- history

    def _snapshot(self) -> tuple[list[ClipSegment], int | None]:
        return ([ClipSegment(s.start_ms, s.end_ms, s.text, s.export)
                 for s in self.segments],
                self.selected)

    def begin_gesture(self, kind: str) -> None:
        """按下拖拽前调用：整次手势只占一个撤销步。"""
        self._push(kind)
        self._gesture = kind

    def end_gesture(self) -> None:
        self._gesture = ""

    def abort_gesture(self) -> None:
        """取消进行中的手势：连同 begin_gesture 压入的快照一起丢弃。

        界面已按手势快照回滚段表，保留这一步只会让第一次 Ctrl+Z 变成一次
        "什么都没变"的空撤销；取消语义上等同于这次手势从未发生。
        """
        if not self._gesture:
            return
        if self._undo:
            self._undo.pop()
        self._gesture = ""

    def _push(self, kind: str) -> None:
        if self._gesture == kind:
            return  # 手势内只记一步
        self._undo.append(self._snapshot())
        if len(self._undo) > self.HISTORY_LIMIT:
            self._undo.pop(0)
        self._redo.clear()

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    def undo(self) -> bool:
        if not self._undo:
            return False
        self._redo.append(self._snapshot())
        self.segments, self.selected = self._undo.pop()
        self._gesture = ""
        self.playhead_ms = max(0, min(self.playhead_ms, self.duration_ms))
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        self._undo.append(self._snapshot())
        self.segments, self.selected = self._redo.pop()
        self._gesture = ""
        self.playhead_ms = max(0, min(self.playhead_ms, self.duration_ms))
        return True

    # ---------------------------------------------------------------- selection

    def select_at(self, position_ms: int) -> bool:
        """选中包含该时刻的片段；无命中则维持现选中。返回是否命中。"""
        for index, segment in enumerate(self.segments):
            if segment.start_ms <= position_ms < segment.end_ms:
                self.selected = index
                return True
        return False

    def seek(self, position_ms: int) -> None:
        self.playhead_ms = max(0, min(self.duration_ms, position_ms))

    @property
    def selected_segment(self) -> ClipSegment | None:
        if self.selected is None or not (0 <= self.selected < len(self.segments)):
            return None
        return self.segments[self.selected]

    # ---------------------------------------------------------------- operations

    def trim_left(self) -> bool:
        segment = self.selected_segment
        if segment is None or not (
            segment.start_ms < self.playhead_ms < segment.end_ms
        ):
            return False
        self._push("trim")
        segment.start_ms = self.playhead_ms
        return True

    def trim_right(self) -> bool:
        segment = self.selected_segment
        if segment is None or not (
            segment.start_ms < self.playhead_ms < segment.end_ms
        ):
            return False
        self._push("trim")
        segment.end_ms = self.playhead_ms
        return True

    def split_at(self) -> bool:
        segment = self.selected_segment
        if segment is None or not (
            segment.start_ms < self.playhead_ms < segment.end_ms
        ):
            return False
        self._push("split")
        index = self.selected
        # 左段沿用原台词/勾选；右段是新内容，台词从空开始，勾选状态继承
        right = ClipSegment(self.playhead_ms, segment.end_ms, "", segment.export)
        segment.end_ms = self.playhead_ms
        self.segments.insert(index + 1, right)
        return True

    def delete_selected(self) -> bool:
        if self.selected is None or not self.segments:
            return False
        self._push("delete")
        index = min(self.selected, len(self.segments) - 1)
        self.segments.pop(index)
        if not self.segments:
            self.selected = None
        else:
            self.selected = min(index, len(self.segments) - 1)
        return True

    def add_segment(self, start_ms: int, end_ms: int) -> int | None:
        """在空洞区框选新增保留段：与既有段重叠的部分并入，返回新段下标。

        合并段的台词取重叠段里第一个非空文本（用户已经输入的那句不会因为
        拖拽扩段而消失），勾选状态回到默认 True——新范围默认要导出。
        """
        start = max(0, min(self.duration_ms, int(start_ms)))
        end = max(0, min(self.duration_ms, int(end_ms)))
        if end - start < MIN_SEGMENT_MS:
            return None
        self._push("add")
        merged = ClipSegment(start, end)
        kept: list[ClipSegment] = []
        for segment in self.segments:
            if (segment.end_ms <= merged.start_ms
                    or segment.start_ms >= merged.end_ms):
                kept.append(segment)
                continue
            merged.start_ms = min(merged.start_ms, segment.start_ms)
            merged.end_ms = max(merged.end_ms, segment.end_ms)
            if not merged.text and segment.text:
                merged.text = segment.text
        kept.append(merged)
        kept.sort(key=lambda item: item.start_ms)
        self.segments = kept
        self.selected = kept.index(merged)
        return self.selected

    def move_selected(self, start_ms: int, *, record: bool = True) -> bool:
        """把选中段整体平移到 `start_ms`（越界与压到邻段时自动夹紧）。

        `record=False` 供拖拽使用：手势开始时已由 `begin_gesture` 压过一步。
        """
        segment = self.selected_segment
        if segment is None or self.selected is None:
            return False
        index = self.selected
        width = segment.end_ms - segment.start_ms
        lowest = self.segments[index - 1].end_ms if index > 0 else 0
        next_index = index + 1
        highest = (self.segments[next_index].start_ms - width
                   if next_index < len(self.segments)
                   else self.duration_ms - width)
        start = max(lowest, min(max(lowest, highest), int(start_ms)))
        if start == segment.start_ms:
            return False
        if record:
            self._push("move")
        segment.start_ms = start
        segment.end_ms = start + width
        return True

    def segment_at(self, position_ms: int) -> int | None:
        for index, segment in enumerate(self.segments):
            if segment.start_ms <= position_ms < segment.end_ms:
                return index
        return None

    def replace_segments(self, ranges: list[tuple[int, int]]) -> bool:
        """整表替换保留段（静音切句"应用"走这里）：排序合并、掐掉过短段，
        一次调用只占一个撤销步。

        新段表按新切点重建，台词随之清空、勾选回到默认 True——旧台词绑在
        旧段边界上，重排后继续挂着只会错位。页面在调用前负责确认。
        """
        cleaned: list[list[int]] = []
        for start, end in sorted(ranges):
            start = max(0, min(self.duration_ms, int(start)))
            end = max(0, min(self.duration_ms, int(end)))
            if end - start < MIN_SEGMENT_MS:
                continue
            if cleaned and start <= cleaned[-1][1]:
                cleaned[-1][1] = max(cleaned[-1][1], end)
            else:
                cleaned.append([start, end])
        current = [(s.start_ms, s.end_ms) for s in self.segments]
        ranges_unchanged = ([tuple(item) for item in cleaned] == current)
        clean_plain = (ranges_unchanged
                       and all(not s.text and s.export for s in self.segments))
        if not cleaned or clean_plain:
            return False
        self._push("replace")
        self.segments = [ClipSegment(start, end) for start, end in cleaned]
        self.selected = 0
        return True

    # ---------------------------------------------------------------- 台词表

    def set_text(self, index: int, text: str) -> bool:
        """写入某段台词（去首尾空白后比较）；一次编辑只压一个撤销步。"""
        if not 0 <= index < len(self.segments):
            return False
        cleaned = str(text).strip()
        segment = self.segments[index]
        if segment.text == cleaned:
            return False
        self._push("text")
        segment.text = cleaned
        return True

    def set_export(self, index: int, enabled: bool) -> bool:
        """切换某段是否参与勾选导出；值没变时不压撤销步。"""
        if not 0 <= index < len(self.segments):
            return False
        segment = self.segments[index]
        enabled = bool(enabled)
        if segment.export == enabled:
            return False
        self._push("export")
        segment.export = enabled
        return True

    def export_segments(self) -> list[ClipSegment]:
        """勾选了导出的段（保持时间顺序）。"""
        return [segment for segment in self.segments if segment.export]

    def has_text(self) -> bool:
        """是否存在已输入的台词（静音切句应用前确认用）。"""
        return any(segment.text for segment in self.segments)


#: 时长清单文件名与容量上限：超容量按写入时间淘汰最旧条目
DURATION_MANIFEST_NAME = "video_duration_manifest.json"
_DURATION_MANIFEST_LIMIT = 512


def _manifest_key(source: Path) -> str:
    """清单键的路径形状：解析真实路径后按平台大小写规则归一。"""
    return os.path.normcase(str(Path(source).resolve()))


class AyaMaruyama:
    """素材时长清单：以 `路径 + mtime_ns + 大小` 为键缓存 ffprobe 的时长。

    命中即不再派 ffprobe，同批素材二次导入只剩列表与抽帧。探测在并发工作
    线程里回写，读写都在实例锁内；落盘沿用"tmp + os.replace"原子写。清单
    只是加速手段：读不到/坏掉一律当空表，写失败保留内存态继续跑，不拦导入。
    """

    def __init__(self, path: Path | None = None) -> None:
        self.path = (Path(path) if path is not None
                     else config_dir() / DURATION_MANIFEST_NAME)
        self._lock = threading.Lock()
        self._entries: dict[str, dict] | None = None

    def _read(self) -> dict[str, dict]:
        """首次访问时读盘，之后走内存态（调用方须持锁）。"""
        if self._entries is not None:
            return self._entries
        entries: dict[str, dict] = {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        if isinstance(raw, dict):
            entries = {str(key): value for key, value in raw.items()
                       if isinstance(value, dict)}
        self._entries = entries
        return entries

    def _write(self, entries: dict[str, dict]) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(entries, ensure_ascii=False),
                           encoding="utf-8")
            # say no to perv. — Windows 上旧目标句柄延迟释放会让 os.replace 瞬时
            # 拒绝访问（高频循环实测）；短退避重试，最终失败只丢这次落盘
            for attempt in range(6):
                try:
                    os.replace(tmp, self.path)
                    return
                except OSError:
                    if attempt == 5:
                        tmp.unlink(missing_ok=True)
                time.sleep(0.02 * (attempt + 1))
        except OSError:
            return  # 清单只是加速手段：落盘失败留着内存态，不拦导入

    def _valid_entry(self, source: Path) -> dict | None:
        """命中且路径/mtime/大小一致时返回清单条目；否则 None。"""
        target = Path(source)
        with self._lock:
            entry = self._read().get(_manifest_key(target))
        if not isinstance(entry, dict):
            return None
        stamp = _stat_of(target)
        if stamp is None:
            return None
        try:
            if (int(entry.get("mtime_ns", -1)) != stamp.st_mtime_ns
                    or int(entry.get("size", -1)) != stamp.st_size):
                return None
            duration_ms = int(entry.get("duration_ms", 0))
        except (TypeError, ValueError):
            return None
        return entry if duration_ms > 0 else None

    def duration_ms(self, source: Path) -> int | None:
        """命中返回时长；键不存在、素材已改动或值不可用都返回 None。"""
        entry = self._valid_entry(source)
        return int(entry["duration_ms"]) if entry is not None else None

    def metadata(self, source: Path) -> dict | None:
        """命中返回清单条目副本（含 fps/宽高/音轨，若写入过）。

        旧版本清单只有 duration/size：缺 fps 等键时调用方按未知处理，
        不因缺字段判为未命中。
        """
        entry = self._valid_entry(source)
        return dict(entry) if entry is not None else None

    def store(self, source: Path, duration_ms: int, *,
              fps: float | None = None, width: int | None = None,
              height: int | None = None,
              has_audio: bool | None = None) -> None:
        target = Path(source)
        stamp = _stat_of(target)
        if stamp is None or duration_ms <= 0:
            return
        entry: dict = {
            "mtime_ns": stamp.st_mtime_ns,
            "size": stamp.st_size,
            "duration_ms": int(duration_ms),
            "stored_at": time.time_ns(),
        }
        if fps is not None:
            entry["fps"] = float(fps)
        if width is not None:
            entry["width"] = int(width)
        if height is not None:
            entry["height"] = int(height)
        if has_audio is not None:
            entry["has_audio"] = bool(has_audio)
        with self._lock:
            entries = self._read()
            entries[_manifest_key(target)] = entry
            if len(entries) > _DURATION_MANIFEST_LIMIT:
                ordered = sorted(entries.items(),
                                 key=lambda item: _entry_rank(item[1]))
                entries = dict(ordered[-_DURATION_MANIFEST_LIMIT:])
                self._entries = entries
            self._write(entries)


def _entry_rank(entry: dict) -> int:
    """淘汰排序用的写入时刻：外来条目字段不可用时当最旧处理。"""
    try:
        return int(entry.get("stored_at", 0))
    except (TypeError, ValueError):
        return 0


def _stat_of(target: Path) -> os.stat_result | None:
    try:
        return target.stat()
    except OSError:
        return None


_duration_manifest: AyaMaruyama | None = None
_duration_manifest_lock = threading.Lock()


def duration_manifest() -> AyaMaruyama:
    """进程内共享的时长清单（懒建）。"""
    global _duration_manifest
    with _duration_manifest_lock:
        if _duration_manifest is None:
            _duration_manifest = AyaMaruyama()
    return _duration_manifest


def _rate_value(value: object) -> float | None:
    """把 ffprobe 的 ``r_frame_rate``（如 ``"25/1"``）解析成正浮点帧率。"""
    try:
        text = str(value or "").strip()
        if "/" in text:
            numerator, denominator = text.split("/", 1)
            rate = float(numerator) / float(denominator)
        else:
            rate = float(text)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return rate if rate > 0 else None


def _optional_float(value: object) -> float | None:
    try:
        rate = float(value)
    except (TypeError, ValueError):
        return None
    return rate if rate > 0 else None


def _optional_int(value: object) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _asset_from_manifest(source: Path, entry: dict) -> VideoAsset:
    """把清单条目还原成 VideoAsset；旧条目缺的字段保持 None（未知）。"""
    raw_audio = entry.get("has_audio")
    return VideoAsset(
        path=source,
        duration_ms=int(entry["duration_ms"]),
        size_bytes=source.stat().st_size,
        fps=_optional_float(entry.get("fps")),
        width=_optional_int(entry.get("width")),
        height=_optional_int(entry.get("height")),
        has_audio=raw_audio if isinstance(raw_audio, bool) else None,
    )


def probe_video(path: Path,
                *, manifest: AyaMaruyama | None = None) -> VideoAsset:
    """一次 ffprobe 探测时长、帧率、分辨率与音轨（失败抛异常，不静默降级）。

    先查时长清单：路径 + mtime_ns + 大小三项全等才认，命中则一个进程都不派。
    清单命中时按条目里已写入的 fps/宽高/音轨还原；旧条目没有这些键就是未知。
    """
    source = Path(path)
    if not source.is_file():
        raise FileNotFoundError(f"video not found: {source}")
    cache = manifest if manifest is not None else duration_manifest()
    cached = cache.metadata(source)
    if cached is not None:
        return _asset_from_manifest(source, cached)
    result = subprocess.run(
        [
            _ffprobe_exe(),
            "-v", "error",
            "-show_entries",
            "format=duration:"
            "stream=codec_type,r_frame_rate,avg_frame_rate,width,height",
            "-of", "json",
            str(source),
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=60, check=False, **_background_flags())
    if result.returncode != 0:
        raise ValueError(f"ffprobe failed for {source}: {result.stderr.strip()[-300:]}")
    info = json.loads(result.stdout or "{}")
    duration_s = float(info.get("format", {}).get("duration") or 0.0)
    if duration_s <= 0.0:
        raise ValueError(f"no duration probed for {source}")
    streams = [stream for stream in info.get("streams", [])
               if isinstance(stream, dict)]
    video = next((stream for stream in streams
                  if stream.get("codec_type") == "video"), {})
    fps = (_rate_value(video.get("r_frame_rate"))
           or _rate_value(video.get("avg_frame_rate")))
    width = _optional_int(video.get("width"))
    height = _optional_int(video.get("height"))
    has_audio = (any(stream.get("codec_type") == "audio"
                     for stream in streams) if streams else None)
    asset = VideoAsset(
        path=source,
        duration_ms=round(duration_s * 1000),
        size_bytes=source.stat().st_size,
        fps=fps,
        width=width,
        height=height,
        has_audio=has_audio,
    )
    cache.store(source, asset.duration_ms, fps=asset.fps,
                width=asset.width, height=asset.height,
                has_audio=asset.has_audio)
    return asset


def default_clips_root() -> Path:
    """说话人目录的父目录。

    环境变量重定向时保持旧语义 ``<env>/clips``；界面自定义位置直接作为
    素材库根（用户选的就是"说话人目录放在哪"）；默认仍是配置区 ``clips/``。
    """
    if not os.environ.get("VOICEWT_CLIP_LIBRARY"):
        custom = _custom_library_root()
        if custom is not None:
            return custom
    return config_dir() / "clips"


#: 路径展示用的根标签：绝对路径一长就被省略号吃掉中段，用户看不出素材落在
#: 谁名下——界面统一按「素材库 › 说话人 › 用途」的面包屑显示，完整路径留给
#: 悬浮提示与「打开位置」按钮兜底。
CLIPS_ROOT_LABEL = "素材库"
#: 面包屑分隔符：`/` 会被当成路径分隔符读，`›` 只表示层级，不带文件系统语义
_PATH_SEP = " › "


def describe_clip_path(target: Path, root: Path | None = None) -> str:
    """把素材库内的路径压成可读面包屑「素材库 › 说话人A › 训练素材」。

    素材库之外的路径（外部输出目录等）原样退回绝对路径，由调用方自行省略。
    """
    base = Path(root) if root is not None else default_clips_root()
    candidate = Path(target)
    try:
        relative = candidate.resolve().relative_to(base.resolve())
    except (OSError, ValueError):
        return str(candidate)
    names = [part for part in relative.parts if part not in ("", ".")]
    return _PATH_SEP.join([CLIPS_ROOT_LABEL, *names])


# ---------------------------------------------------------------- 自动命名

#: 剪出来的素材统一叫 `<前缀>-<序号>`（raw-footage-1 / raw-footage-2 …）：
#: 源文件名是用户的原始长名，夹在说话人目录下既长又带不出顺序信息
DEFAULT_CLIP_PREFIX = "raw-footage"
#: 前缀长度上限：与说话人名同量级，够写但不至于撞文件系统限制
CLIP_PREFIX_MAX = 64
#: 文件名禁用的字符（Windows 的严集合；POSIX 只禁 `/`，一并从严）
_FORBIDDEN_IN_NAME = '<>:"/\\|?*'


def sanitize_clip_prefix(value: str) -> str:
    """把前缀修成文件系统吃得下的形态；空或全非法回退默认前缀。

    值来自界面文本框，随手打出斜杠/冒号很常见：静默净化比弹错顺手，净化结果
    由界面回写进输入框，用户看得见发生了什么。非法字符转成连字符而不是直接
    删掉——`raw/footage` 变成 `raw-footage`，比 `rawfootage` 更像人写的名字。
    """
    cleaned = "".join("-" if ch in _FORBIDDEN_IN_NAME or ord(ch) < 32 else ch
                      for ch in (value or ""))
    while "--" in cleaned:  # `a//b` 不必变成 `a--b`
        cleaned = cleaned.replace("--", "-")
    cleaned = cleaned.strip(" -").rstrip(".")
    # 截断可能重新切出尾部点/空格：再收一次（Windows 会静默吞掉它们）
    cleaned = cleaned[:CLIP_PREFIX_MAX].rstrip(" .")
    return cleaned or DEFAULT_CLIP_PREFIX


def next_clip_index(folder: Path, prefix: str) -> int:
    """目标目录里下一份素材的序号：已有 raw-footage-1..7 → 8。

    目录读不出来（不存在/没权限）就当空目录从 1 起——命名不该把导出卡住。
    """
    token = f"{prefix}-"
    highest = 0
    try:
        stems = [p.stem for p in Path(folder).iterdir() if p.is_file()]
    except OSError:
        return 1
    for stem in stems:
        if not stem.startswith(token):
            continue
        tail = stem[len(token):]
        # 只认 ASCII 数字：全角数字 isdigit 也为真、int() 也能解析，编号会跳
        if tail.isascii() and tail.isdigit():
            highest = max(highest, int(tail))
    return highest + 1


def next_clip_paths(folder: Path, prefix: str, suffix: str,
                    count: int = 1, *, start_index: int | None = None) -> list[Path]:
    """连续 `count` 个不与既有文件撞名的目标路径（`<前缀>-<序号><后缀>`）。

    序号只增不回头：目录里被别的工具塞进同号文件时，往前找空号而不是覆盖它。
    `start_index` 只给显示预览用（见 :func:`preview_clip_paths`）；落盘路径必须
    让它为 None，自己扫一遍目录，不借用任何缓存。
    """
    base = Path(folder)
    index = next_clip_index(base, prefix) if start_index is None else start_index
    limit = index + max(count, 1) * 100 + 1000  # 安全阀：目录异常时不至于空转
    paths: list[Path] = []
    while len(paths) < count and index <= limit:
        candidate = base / f"{prefix}-{index}{suffix}"
        if not candidate.exists():
            paths.append(candidate)
        index += 1
    return paths


# 序号预览的目录扫描记忆：{(normcase(目录), 前缀): (目录 mtime_ns, 下一个序号)}。
# NTFS 在目录里增删条目会刷新该目录的 Last Write Time，所以 mtime_ns 就是失效信号。
_PREVIEW_INDEX_CACHE: dict = {}


def preview_clip_index(folder: Path, prefix: str) -> int:
    """显示专用的下一个序号：同一目录同一前缀不重复 `iterdir`。

    切素材会重算命名预览（后缀跟着源容器变），A→B→A 来回切付的是同一份目录扫描。
    **只给预览用**：导出落盘仍走不带缓存的 `next_clip_index`／`next_clip_paths`，
    撞名判定不经过这里（项目规则：缓存只喂显示场景）。目录 stat 不到就直接实扫。
    """
    import os

    base = Path(folder)
    try:
        stamp = base.stat().st_mtime_ns
    except OSError:
        return next_clip_index(base, prefix)
    key = (os.path.normcase(str(base)), prefix)
    cached = _PREVIEW_INDEX_CACHE.get(key)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    value = next_clip_index(base, prefix)
    _PREVIEW_INDEX_CACHE[key] = (stamp, value)
    return value


def preview_clip_paths(folder: Path, prefix: str, suffix: str, count: int = 1) -> list[Path]:
    """`next_clip_paths` 的显示版：起点序号走缓存，其余判定与实扫路径完全一致。"""
    return next_clip_paths(folder, prefix, suffix, count,
                           start_index=preview_clip_index(folder, prefix))


def list_speaker_folders(root: Path | None = None) -> list[Path]:
    """扫描既有说话人目录并补齐用途子文件夹（不创建默认三件套）。

    排除 `.thumbs` / `.strips` 等产品内部缓存目录（见 is_speaker_dir）：
    它们由缩略图/胶片带作业直接建在素材库根下，不是说话人。
    返回按名称排序的说话人根目录列表；根下为空时返回空列表。"""
    base = Path(root) if root is not None else default_clips_root()
    base.mkdir(parents=True, exist_ok=True)
    speakers = [p for p in base.iterdir() if is_speaker_dir(p)]
    for speaker in speakers:
        for purpose in PURPOSE_FOLDERS:
            (speaker / purpose).mkdir(parents=True, exist_ok=True)
    return sorted(speakers, key=lambda p: p.name.casefold())


def ensure_speaker_folders(root: Path | None = None) -> list[Path]:
    """首次使用落默认三件套，之后只扫描补齐（幂等）。

    2026-10-03 语义修正：说话人支持自定义命名与增删后，固定重建
    说话人A/B/C 会与用户的改名/删除对着干——仅当根下无任何说话人
    目录时才创建默认三件套；随后交 `list_speaker_folders` 扫描。
    """
    base = Path(root) if root is not None else default_clips_root()
    base.mkdir(parents=True, exist_ok=True)
    # 只有缓存目录不算「已有说话人」：否则预热过缩略图/胶片带的库会被判成
    # 非空，用户首次打开时不再创建默认三件套。
    if not any(is_speaker_dir(p) for p in base.iterdir()):
        for name in SPEAKER_FOLDER_NAMES:
            (base / name).mkdir(parents=True, exist_ok=True)
    return list_speaker_folders(base)


#: Windows 文件名的保留设备名（大小写不敏感；含带扩展名的形态）
_RESERVED_DEVICE_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
#: 说话人名的长度上限（文件系统安全的保守值）
SPEAKER_NAME_MAX = 64


def validate_speaker_name(name: str) -> str:
    """校验并归一说话人名（即文件夹名）；非法抛 ValueError。

    允许中文/空格/常见符号，拦 Windows 非法字符、保留设备名、
    结尾点/空格（Windows 会静默吞掉，造成改名前后对不上）。"""
    normalized = (name or "").strip()
    if not normalized:
        raise ValueError("名称不能为空")
    if len(normalized) > SPEAKER_NAME_MAX:
        raise ValueError(f"名称过长（上限 {SPEAKER_NAME_MAX} 字符）")
    forbidden = set('<>:"/\\|?*')
    bad = sorted({ch for ch in normalized if ch in forbidden or ord(ch) < 32})
    if bad:
        raise ValueError(f"含有无法用于文件夹名的字符：{''.join(bad)!r}")
    if normalized != normalized.rstrip(" ."):
        raise ValueError("名称不能以点或空格结尾")
    if normalized.upper() in _RESERVED_DEVICE_NAMES:
        raise ValueError(f"{normalized} 是 Windows 保留设备名")
    return normalized


def _speaker_collision(root: Path, name: str, *, exclude: Path | None = None) -> bool:
    lowered = name.casefold()
    return any(
        p.name.casefold() == lowered and p != exclude
        for p in root.iterdir() if p.is_dir()
    )


def add_speaker_folder(name: str, root: Path | None = None) -> Path:
    """新增说话人（校验命名 + 同名冲突），建全用途子文件夹后返回路径。"""
    base = Path(root) if root is not None else default_clips_root()
    normalized = validate_speaker_name(name)
    base.mkdir(parents=True, exist_ok=True)
    if _speaker_collision(base, normalized):
        raise ValueError(f"已存在同名说话人：{normalized}")
    speaker = base / normalized
    for purpose in PURPOSE_FOLDERS:
        (speaker / purpose).mkdir(parents=True, exist_ok=True)
    return speaker


def rename_speaker_folder(old: Path, new_name: str,
                          root: Path | None = None) -> Path:
    """重命名说话人（素材随目录整体迁移），返回新路径。"""
    base = Path(root) if root is not None else old.parent
    normalized = validate_speaker_name(new_name)
    if not old.is_dir():
        raise ValueError(f"说话人目录不存在：{old}")
    if _speaker_collision(base, normalized, exclude=old):
        raise ValueError(f"已存在同名说话人：{normalized}")
    target = base / normalized
    old.rename(target)
    return target


def remove_speaker_folder(path: Path) -> None:
    """删除说话人及其全部素材（不可恢复；UI 侧负责确认与忙时守卫）。"""
    shutil.rmtree(path)


def next_speaker_name(root: Path | None = None) -> str:
    """「新增」对话框的建议名：顺位取第一个未占用的 说话人A..Z，超出用数字。"""
    base = Path(root) if root is not None else default_clips_root()
    existing = {p.name.casefold() for p in base.iterdir()} if base.is_dir() else set()
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        candidate = f"说话人{letter}"
        if candidate.casefold() not in existing:
            return candidate
    index = 1
    while True:
        candidate = f"说话人{index}"
        if candidate.casefold() not in existing:
            return candidate
        index += 1


def make_thumbnail(source: Path, out_dir: Path, *, width: int = 160) -> Path:
    """抽取一帧缩略图（解码 + scale + png，均为 LGPL 基线能力），带缓存。"""
    src = Path(source)
    if not src.is_file():
        raise FileNotFoundError(f"source not found: {src}")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(str(src).encode("utf-8")).hexdigest()[:16]
    target = out_dir / f"{key}.png"
    if target.is_file() and target.stat().st_size > 0:
        return target
    result = subprocess.run(
        [
            _ffmpeg_exe(),
            "-hide_banner", "-loglevel", "error",
            # say no to perv. 只出一帧就别让 ffmpeg 再去解音频/字幕轨
            "-ss", "0.5", "-i", str(src),
            "-frames:v", "1", "-an", "-sn", "-dn",
            "-vf", f"scale={width}:-1",
            "-y", str(target),
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=120, check=False, **_background_flags(),
    )
    if result.returncode != 0 or not target.is_file():
        raise RuntimeError(f"thumbnail failed: {result.stderr.strip()[-300:]}")
    return target


#: 胶片带单帧宽（像素）与帧数上下限：一帧约覆盖 0.5s，长片自动放宽
_FILMSTRIP_FRAME_W = 96
_FILMSTRIP_MIN_FRAMES = 16
_FILMSTRIP_MAX_FRAMES = 128


def filmstrip_frames(duration_ms: int) -> int:
    """按素材时长取胶片带帧数（时长越短帧越密，长片放宽避免超大图）。"""
    rough = int(max(1, duration_ms) / 500)
    return max(_FILMSTRIP_MIN_FRAMES, min(_FILMSTRIP_MAX_FRAMES, rough))


def _filmstrip_filter(count: int, duration_ms: int, width: int) -> str:
    """`fps → scale → tile` 的公共段：逐个与批量共用，出图才逐字节一致。"""
    seconds = max(0.04, duration_ms / 1000.0)
    return f"fps={count / seconds:.9f},scale={width}:-2,tile={count}x1"


def _filmstrip_target(src: Path, out_dir: Path, duration_ms: int, count: int,
                      width: int) -> Path:
    """胶片带缓存名：批量与逐个同键，谁先出图另一边都能复用。"""
    key = hashlib.sha256(
        f"{src}|{duration_ms}|{count}|{width}".encode()).hexdigest()[:16]
    return out_dir / f"strip_{key}.png"


def make_filmstrip(source: Path, out_dir: Path, *, duration_ms: int,
                   frames: int | None = None,
                   width: int = _FILMSTRIP_FRAME_W) -> Path:
    """生成横向拼接胶片带（解码 + scale + tile + png，LGPL 基线能力），带缓存。

    输出为单张 `frames × width` 宽的横条：时间轴视频轨按 `时间→帧序号`
    线性切片绘制，缩放时无需重跑 ffmpeg。帧数按时长自适应，长片下
    深度放大会有拉伸模糊，这是"一次抽帧"换零交互延迟的取舍。
    """
    src = Path(source)
    if not src.is_file():
        raise FileNotFoundError(f"source not found: {src}")
    count = frames or filmstrip_frames(duration_ms)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = _filmstrip_target(src, out_dir, duration_ms, count, width)
    if target.is_file() and target.stat().st_size > 0:
        return target
    result = subprocess.run(
        [
            _ffmpeg_exe(),
            "-hide_banner", "-loglevel", "error",
            "-i", str(src),
            "-vf", _filmstrip_filter(count, duration_ms, width),
            # say no to perv. 胶片带也只用视频轨：字幕/数据轨会参与滤镜图判定，
            # 见到软字幕容器可能白解一遍甚至报错
            "-frames:v", "1", "-an", "-sn", "-dn",
            "-y", str(target),
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=180, check=False, **_background_flags(),
    )
    if result.returncode != 0 or not target.is_file():
        raise RuntimeError(f"filmstrip failed: {result.stderr.strip()[-300:]}")
    return target


#: 批量胶片带的单条命令超时预算：按"每个输入都跑满单素材超时"折算
_STRIP_BATCH_TIMEOUT = 180


def make_filmstrips_batch(assets: list[tuple[Path, int]],
                          out_dir: Path,
                          *, width: int = _FILMSTRIP_FRAME_W
                          ) -> tuple[dict[Path, Path], dict[Path, str]]:
    """一条 ffmpeg 给 N 个素材各出一张胶片带，返回 (成功映射, 逐素材错误)。

    多输入各挂一条 `fps→scale→tile` 滤镜链，用 `-map` 分路出图：N 次进程启动
    与容器解析压成 1 次。缓存命中的素材不占命令行位置，暖导入直接零派生。
    只用 png 编码与 fps/scale/tile 滤镜，全部在 LGPL 基线内。

    一条命令坏一个输入会连坐整批，因此批量失败（返回码非零或个别图缺失）后
    逐素材回退到 `make_filmstrip`，失败原因按素材回报，调用方决定怎么记。
    """
    base = Path(out_dir)
    base.mkdir(parents=True, exist_ok=True)
    done: dict[Path, Path] = {}
    failed: dict[Path, str] = {}
    todo: list[tuple[Path, int, int, Path]] = []
    for source, duration_ms in assets:
        src = Path(source)
        count = filmstrip_frames(duration_ms)
        target = _filmstrip_target(src, base, duration_ms, count, width)
        if target.is_file() and target.stat().st_size > 0:
            done[src] = target
            continue
        if not src.is_file():
            failed[src] = f"source not found: {src}"
            continue
        todo.append((src, duration_ms, count, target))
    if len(todo) == 1:
        # 只有一个待出图时合并无收益，直接走单素材路径
        src, duration_ms, count, _target = todo[0]
        try:
            done[src] = make_filmstrip(src, base, duration_ms=duration_ms,
                                       frames=count, width=width)
        except (OSError, RuntimeError, ValueError) as exc:
            failed[src] = str(exc)
        return done, failed
    if not todo:
        return done, failed
    args = [_ffmpeg_exe(), "-hide_banner", "-loglevel", "error"]
    inputs, chains, outputs = [], [], []
    for index, (src, duration_ms, count, target) in enumerate(todo):
        inputs += ["-i", str(src)]
        chains.append(f"[{index}:v]{_filmstrip_filter(count, duration_ms, width)}"
                      f"[s{index}]")
        outputs += ["-map", f"[s{index}]", "-frames:v", "1",
                    "-an", "-sn", "-dn", "-y", str(target)]
    result = subprocess.run(
        args + inputs + ["-filter_complex", ";".join(chains)] + outputs,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=_STRIP_BATCH_TIMEOUT * len(todo), check=False,
        **_background_flags())
    if result.returncode != 0:
        # 连坐的批里可能有半张写坏的图：清掉再逐个补，免得回退把它当缓存
        for _src, _duration, _count, target in todo:
            target.unlink(missing_ok=True)
    for src, duration_ms, count, target in todo:
        if result.returncode == 0 and target.is_file() \
                and target.stat().st_size > 0:
            done[src] = target
            continue
        try:
            done[src] = make_filmstrip(src, base, duration_ms=duration_ms,
                                       frames=count, width=width)
        except (OSError, RuntimeError, ValueError) as exc:
            failed[src] = str(exc)
    return done, failed


def _kill_and_clean(process: subprocess.Popen, dst: Path) -> None:
    """取消/超时统一收尾：先 terminate 再 kill，半成品立刻删掉。"""
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    for stream in (process.stdout, process.stderr):
        if stream is not None:
            stream.close()
    Path(dst).unlink(missing_ok=True)


def cut_segment(
    source: Path,
    start_ms: int,
    end_ms: int,
    destination: Path,
    on_progress: Callable[[float], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> Path:
    """`-c copy` 流复制落盘一个片段（关键帧对齐），进度经 on_progress(0..1)。

    ``cancel_event`` 被置位时立即杀子进程并删除半成品，抛 ``ExportCancelled``；
    已写完的其它文件不受影响（调用方逐文件检查取消）。
    """
    src = Path(source)
    dst = Path(destination)
    if not src.is_file():
        raise FileNotFoundError(f"source not found: {src}")
    if not 0 <= start_ms < end_ms:
        raise ValueError(f"invalid segment: {start_ms}..{end_ms}")
    duration_s = (end_ms - start_ms) / 1000.0
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    process = subprocess.Popen(
        [
            _ffmpeg_exe(),
            "-hide_banner", "-loglevel", "error", "-nostats",
            "-ss", f"{start_ms / 1000.0:.3f}",
            "-i", str(src),
            "-t", f"{duration_s:.3f}",
            "-c", "copy", "-map", "0",
            "-progress", "pipe:1",
            "-y", str(dst),
        ],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        creationflags=_BACKGROUND_FLAGS,
    )
    # stdout 由读线程排空，主线程每 100ms 轮询取消：ffmpeg 的 -progress
    # 行间隔可能长于 0.5s，直接在 stdout 上阻塞会把"取消"拖到下一行才生效
    lines: queue.Queue[str | None] = queue.Queue()

    def pump() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            lines.put(line)
        lines.put(None)

    reader = threading.Thread(target=pump, name='clip-cut-progress', daemon=True)
    reader.start()
    try:
        while True:
            try:
                line = lines.get(timeout=0.1)
            except queue.Empty:
                if cancel_event is not None and cancel_event.is_set():
                    _kill_and_clean(process, dst)
                    raise ExportCancelled("导出已取消")
                continue
            if line is None:
                break
            if on_progress is not None and line.startswith("out_time_us="):
                try:
                    done_us = int(line.split("=", 1)[1].strip())
                except ValueError:
                    continue
                on_progress(max(0.0, min(1.0, done_us / 1_000_000.0 / duration_s)))
        try:
            _, stderr = process.communicate(timeout=600)
        except subprocess.TimeoutExpired as exc:
            _kill_and_clean(process, dst)
            raise RuntimeError(f"cut timed out: {src}") from exc
    except ExportCancelled:
        raise
    except BaseException:
        _kill_and_clean(process, dst)
        raise
    if process.returncode != 0:
        dst.unlink(missing_ok=True)
        raise RuntimeError(
            f"cut failed (exit {process.returncode}): {stderr.strip()[-400:]}")
    if not dst.is_file() or dst.stat().st_size == 0:
        raise RuntimeError(f"cut produced no output: {dst}")
    if on_progress is not None:
        on_progress(1.0)
    return dst


def cut_audio_segment(
    source: Path,
    start_ms: int,
    end_ms: int,
    destination: Path,
    cancel_event: threading.Event | None = None,
) -> Path:
    """把片段的音轨抽成 WAV（16-bit PCM）。

    台词最终要喂 TTS/语音处理链路，容器流复制给不了音频文件。解码 +
    `pcm_s16le` 封装与工作区 audioprep 的 DECODE 节点同款，仍在 LGPL
    基线内；`atrim` 按采样精确切，不受视频关键帧对齐影响。

    ``cancel_event`` 每 100ms 轮询：命中即杀子进程、删半成品并抛
    ``ExportCancelled``；超时同样清理，不再把 TimeoutExpired 漏给调用方。
    """
    src = Path(source)
    dst = Path(destination)
    if not src.is_file():
        raise FileNotFoundError(f"source not found: {src}")
    if not 0 <= start_ms < end_ms:
        raise ValueError(f"invalid segment: {start_ms}..{end_ms}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    process = subprocess.Popen(
        [
            _ffmpeg_exe(),
            "-hide_banner", "-loglevel", "error", "-nostdin",
            "-i", str(src),
            "-vn",
            "-af", (f"atrim=start={start_ms / 1000.0:.3f}:"
                    f"end={end_ms / 1000.0:.3f},asetpts=PTS-STARTPTS"),
            "-c:a", "pcm_s16le", "-f", "wav",
            "-y", str(dst),
        ],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        creationflags=_BACKGROUND_FLAGS,
    )
    started = time.monotonic()
    stderr = ""
    while True:
        if cancel_event is not None and cancel_event.is_set():
            _kill_and_clean(process, dst)
            raise ExportCancelled("导出已取消")
        if time.monotonic() - started > 300:
            _kill_and_clean(process, dst)
            raise RuntimeError(f"audio cut timed out: {src}")
        try:
            _, stderr = process.communicate(timeout=0.1)
            break
        except subprocess.TimeoutExpired:
            continue
    if process.returncode != 0 or not dst.is_file() or dst.stat().st_size == 0:
        dst.unlink(missing_ok=True)
        raise RuntimeError(
            f"audio cut failed (exit {process.returncode}): "
            f"{stderr.strip()[-300:]}")
    return dst
