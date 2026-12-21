# Copyright (C) 2026 Diderde
# SPDX-License-Identifier: GPL-3.0-only
"""视频裁剪工作台页面：剪映式编辑器布局（StudioWindow 栈内路由页，也兼容独立顶层窗）。

移植自 WT-NameRelay `app/pages/video_clip_page.py`（2026-10-23，作者归属
为本仓库用户本人，照抄功能与交互 + 换工作区皮肤，见 verification/t6_port_plan）。
功能与交互结构逐字保留（含 120ms 寻址节流、探测/预览/波形三池并发上限、
latest-wins、按行号留档的剪辑态缓存）；适配差异：

1. 皮全换：``page_qss()`` 的昼夜整表重建改 ``theme.apply_style`` 注册进
   换肤注册表（静态浅色 QSS，深色由角色映射接管）；色值全用工作区已钉
   角色的浅色 hex。
2. 控件惯例：下拉换 ``controls.ScrollSafeComboBox``、滑条换
   ``ScrollSafeSlider``（滚轮不误改）、进度条走 ``theme.progress_qss()``、
   独立动作按钮挂 TIER objectName（#primary/#secondary/#ghost），
   分段勾选组保留 ``clipSegmentBtn`` 自定义皮。
3. 预览改 ``QVideoWidget`` 零拷贝管线（QML 分析唯一采纳项），替代上游
   QVideoSink→toImage→QPixmap 的 QLabel 路径；QSS 里绝不出现
   QVideoWidget 选择器（上游踩过的原生崩溃坑）。
4. 偏好走 ``voicepack_backend.portable_settings`` 的程序旁 INI（clip_tool/* 键，
   不写注册表）；错误日志弃 video_clip_errorlog，
   换 logging；文案 i18n 改静态中文；尺寸接 ``theme.scale_for`` 占比令牌。
5. 人声分离页的 ``apply_external_proposals`` 通道不随迁（本工作区无该页）。
6. 拖动预览走已有胶片带缓存（``docs/frontend_m5_trainflow.md`` §10.8 的结论）：
   擦洗时在舞台上盖同一张 PNG 里裁出的单格（``QStackedLayout`` 在视频/预览图
   之间切换），不逐 move 起 ffmpeg、也不逐 move 真 seek；松手才寻址一次。
   ``QVideoWidget`` 是原生窗口，普通 QLabel 盖不上去，必须靠栈切换。

上排三面板（素材库 / 播放器 / 导出），下排全宽双轨时间轴
（``voicepack_ui.clip_timeline.ClipTimeline``）。面板一律 ``QFrame`` 挂
objectName（``#clipPanel``）：QWidget 挂同名 objectName 选不中，上游踩过。
图标全部 QPainter 自绘，不引外部资源。落盘走 ``cut_segment``
（``-c copy``，LGPL 基线）。
"""
from __future__ import annotations

import logging
import os
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from pathlib import Path
from typing import cast

from PySide6.QtCore import (
    QEvent,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFontMetrics,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStackedLayout,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from voicepack_backend.video_clip_service import (
    DEFAULT_CLIP_PREFIX,
    MIN_SEGMENT_MS,
    PURPOSE_FOLDERS,
    CLIP_LIBRARY_SETTING,
    ClipTimelineModel,
    ExportCancelled,
    VideoAsset,
    add_speaker_folder,
    cut_audio_segment,
    cut_segment,
    default_clips_root,
    describe_clip_path,
    ensure_speaker_folders,
    filmstrip_frames,
    list_speaker_folders,
    make_filmstrip,
    make_filmstrips_batch,
    make_thumbnail,
    next_clip_paths,
    next_speaker_name,
    preview_clip_paths,
    probe_video,
    remove_speaker_folder,
    rename_speaker_folder,
    sanitize_clip_prefix,
    export_suffix,
    source_stamped_names,
    unique_clip_target as _unique_clip_target,
)
from voicepack_ui import theme
from voicepack_ui.clip_audio_workers import (
    SilenceDetectWorker,
    WaveformEnvelope,
    WaveformWorker,
)
from voicepack_ui.clip_script_table import ClipScriptTable
from voicepack_ui.clip_timeline import (
    MS_PER_PX_MAX,
    MS_PER_PX_MIN,
    ClipTimeline,
    format_clock,
    format_tc,
)
from voicepack_ui.controls import (
    ElidedLabel,
    HelpBadge,
    PageScroll,
    ScrollSafeComboBox,
    ScrollSafeSlider,
    StatusChip,
    error_box,
)

_SPEEDS = (0.5, 1.0, 2.0, 4.0, 8.0)
_THUMB_DIR = Path(tempfile.gettempdir()) / "wt_clip_thumbs"
SEEK_THROTTLE_MS = 120  # 时间轴→播放器寻址的合并节流（尾随定时器保最后一跳）
#: 台词表重建的合并窗口：拖动时每帧重建会把滚动/选中一起抖掉
SCRIPT_REFRESH_MS = 120
#: fps 未探测到时的逐帧回退帧率（1/30s）：tooltip 会注明"近似 30fps"
_FALLBACK_FPS = 30.0
_THUMB_W = 100
_THUMB_H = 56
#: 缩略图下文字区固定预留高（不随 scale）：两行 12px/11px 文字 + 间距 + 边距
_CARD_TEXT_H = 60
_ICON_PX = 18
_DASH = "—"
_LOGGER = logging.getLogger("voicewt.video_clip")
_SILENCE_DB = -35  # 静音门限：台词间隙通常远低于 -35dB，环境噪底之上
_SILENCE_MIN_MS = 250  # 短于该值的静音不算切点（呼吸/顿挫不切）
_MIN_SPEECH_MS = 300  # 短于该值的语音段丢弃（咔哒声不成句）
_MERGE_GAP_MS = 150  # 间隔小于该值的相邻语音段合并成一句
_PROBE_WORKERS = 3  # 导入探测并发上限：池化，批量导入不会瞬间拉起几十个 ffprobe
_PREVIEW_WORKERS = 2  # 胶片带/封面抽帧并发上限：解码吃 CPU，两个就够
_STRIP_BATCH_MAX = 8  # 单条 ffmpeg 合并出图的素材数上限：再多输入句柄不划算
#: 按素材行号留档的内存缓存上限：波形包络与胶片带都随素材数线性长，必须封顶
_WAVE_CACHE_ROWS = 12
_PREVIEW_CACHE_ROWS = 12
#: 缩略图目录（_THUMB_DIR）的文件数上限：超出后按 mtime 淘汰不被引用的旧图
_THUMB_MAX_FILES = 128
#: 目录清扫最小间隔：每次预览落地都扫一遍目录是拿磁盘换确定性，没必要
_THUMB_SWEEP_INTERVAL_S = 60.0
#: 导出命名：自动编号（raw-footage-1）或沿用源文件名（原名 + 时间戳）
_NAMING_MODES = ("auto", "source")
#: 导出完成状态（信号第一参）：不再靠摘要前缀判断取消
EXPORT_OK = "ok"
EXPORT_CANCELLED = "cancelled"
EXPORT_FAILED = "failed"
#: 命名前缀的持久化键（user_data/vocalis-settings.ini，不用注册表）
CLIP_PREFIX_SETTING = "clip_tool/name_prefix"
#: 面板基准宽（占比令牌伸缩的底数）
_MEDIA_PANEL_W = 272
_EXPORT_PANEL_W = 268
#: 预览区基准高
_PREVIEW_MIN_H = 168


def filmstrip_cell_index(position_ms: int, duration_ms: int, frames: int) -> int:
    """时间 → 胶片带格号：与时间轴``per_ms = duration / frames``同一线性映射。

    拖动预览只用缓存里的静态帧，所以这里必须与 `_paint_filmstrip` 的
    ``int(ms / per_ms)`` 逐格对齐，否则预览图会和轨道上的那一格错位。
    越界一律 clamp（负时间/超尾/空带）——调用方不为此加分支。
    """
    if frames <= 0 or duration_ms <= 0:
        return 0
    index = int(max(0, int(position_ms)) * frames // int(duration_ms))
    return max(0, min(frames - 1, index))


def filmstrip_cell(pixmap: QPixmap, frames: int, index: int) -> QPixmap:
    """按格号裁出单格：``tile=Nx1`` 出图是等宽横条，格宽 = 总宽 / 帧数。

    宽不被帧数整除时（缩放取整）最后一格略窄，按剩余宽裁，不越界。
    """
    if pixmap.isNull() or frames <= 0:
        return QPixmap()
    cell_w = max(1, pixmap.width() // frames)
    x = max(0, min(index, frames - 1)) * cell_w
    if x >= pixmap.width():
        return QPixmap()
    return pixmap.copy(x, 0, min(cell_w, pixmap.width() - x), pixmap.height())


class _RowLru(OrderedDict):
    """按素材行号留档的有界 LRU：淘汰最久未用的行，容量外写入挤掉队首。

    继承 OrderedDict 所以与普通 dict 的相等比较/``in``/下标语义完全一致；
    ``store()`` 返回被挤掉的 ``(行号, 值)`` 列表，调用方据此清理派生文件。
    """

    def __init__(self, capacity: int, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.capacity = max(1, int(capacity))

    def touch(self, row: int):
        """读并提升；容量内更新不影响其他行。"""
        value = self.get(row)
        if value is not None:
            self.move_to_end(row)
        return value

    def store(self, row: int, value) -> list[tuple[int, object]]:
        self[row] = value
        self.move_to_end(row)
        evicted: list[tuple[int, object]] = []
        while len(self) > self.capacity:
            evicted.append(self.popitem(last=False))
        return evicted


def _cache_get(mapping, row: int):
    """行缓存读取：有 LRU 语义就提升，被外部替换成普通 dict 时照常读。"""
    if isinstance(mapping, _RowLru):
        return mapping.touch(row)
    return mapping.get(row)


def unique_clip_target(target: Path, limit: int = 1000) -> Path:
    """薄包装：撞名顺延的唯一实现在 ``video_clip_service.unique_clip_target``。

    ``cut_segment``/``cut_audio_segment`` 写前会 unlink 同名文件，所以目标名
    必须在提交前就避开既有文件——尤其「沿用源文件名」模式。
    """
    return _unique_clip_target(target, limit)



# ---------------------------------------------------------------- 自绘图标

def _poly(*points: tuple[float, float], close: bool = True) -> QPainterPath:
    path = QPainterPath()
    path.moveTo(*points[0])
    for point in points[1:]:
        path.lineTo(*point)
    if close:
        path.closeSubpath()
    return path


def _glyph(painter: QPainter, name: str) -> None:
    """在 18×18 逻辑坐标里画图标：实心件用 brush，线件用 pen（同一颜色）。"""

    def stroke(*points: tuple[float, float]) -> None:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(_poly(*points, close=False))

    if name == "play":
        painter.drawPath(_poly((5.6, 3.4), (14.6, 9.0), (5.6, 14.6)))
    elif name == "pause":
        painter.drawRect(QRectF(5.2, 3.6, 2.8, 10.8))
        painter.drawRect(QRectF(10.0, 3.6, 2.8, 10.8))
    elif name == "start":
        painter.drawRect(QRectF(3.4, 3.8, 1.8, 10.4))
        painter.drawPath(_poly((14.4, 3.8), (14.4, 14.2), (6.4, 9.0)))
    elif name == "end":
        painter.drawPath(_poly((3.6, 3.8), (3.6, 14.2), (11.6, 9.0)))
        painter.drawRect(QRectF(12.8, 3.8, 1.8, 10.4))
    elif name == "prev":
        painter.drawPath(_poly((12.6, 4.4), (12.6, 13.6), (5.6, 9.0)))
    elif name == "next":
        painter.drawPath(_poly((5.4, 4.4), (5.4, 13.6), (12.4, 9.0)))
    elif name in ("volume", "mute"):
        painter.drawPath(_poly((3.4, 7.0), (6.4, 7.0), (9.8, 4.0), (9.8, 14.0),
                               (6.4, 11.0), (3.4, 11.0)))
        if name == "volume":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawArc(QRectF(11.0, 5.4, 5.4, 7.2), -62 * 16, 124 * 16)
        else:
            stroke((12.0, 7.0), (15.8, 10.8))
            stroke((15.8, 7.0), (12.0, 10.8))
    elif name == "split":
        # 中间虚线 = 播放头，两侧箭头 = 一分为二
        stroke((6.6, 4.8), (3.0, 9.0), (6.6, 13.2))
        stroke((11.4, 4.8), (15.0, 9.0), (11.4, 13.2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(painter.pen().color(), 1.5, Qt.PenStyle.DashLine,
                            Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(9.0, 2.8), QPointF(9.0, 15.2))
    elif name in ("trim_left", "trim_right"):
        # 实心竖线 = 播放头；箭头指向被丢弃的一侧
        edge = 4.4 if name == "trim_left" else 13.6
        bar = 12.6 if name == "trim_left" else 5.4
        head = -2.8 if name == "trim_left" else 2.8
        painter.drawRect(QRectF(bar - 0.9, 3.4, 1.8, 11.2))
        stroke((edge, 4.0), (edge, 7.2))
        stroke((edge, 10.8), (edge, 14.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(QPointF(edge, 9.0), QPointF(bar, 9.0))
        stroke((bar + head, 6.4), (bar, 9.0), (bar + head, 11.6))
    elif name == "trash":
        stroke((4.6, 5.8), (13.4, 5.8), (12.5, 15.0), (5.5, 15.0), (4.6, 5.8))
        stroke((2.8, 5.8), (15.2, 5.8))
        stroke((6.8, 5.8), (6.8, 3.4), (11.2, 3.4), (11.2, 5.8))
        painter.drawLine(QPointF(7.6, 8.4), QPointF(7.9, 12.6))
        painter.drawLine(QPointF(10.4, 8.4), QPointF(10.1, 12.6))
    elif name in ("zoom_in", "zoom_out"):
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QRectF(3.4, 3.4, 9.0, 9.0))
        stroke((11.8, 11.8), (15.6, 15.6))
        painter.drawLine(QPointF(5.6, 7.9), QPointF(10.2, 7.9))
        if name == "zoom_in":
            painter.drawLine(QPointF(7.9, 5.6), QPointF(7.9, 10.2))
    elif name == "fit":
        for corner in (((3.0, 6.6), (3.0, 3.0), (6.6, 3.0)),
                       ((11.4, 3.0), (15.0, 3.0), (15.0, 6.6)),
                       ((15.0, 11.4), (15.0, 15.0), (11.4, 15.0)),
                       ((6.6, 15.0), (3.0, 15.0), (3.0, 11.4))):
            stroke(*corner)
    elif name in ("import", "export"):
        stroke((3.0, 8.0), (6.6, 8.0), (8.0, 6.0), (15.0, 6.0), (15.0, 14.4),
               (3.0, 14.4), (3.0, 8.0))
        painter.drawLine(QPointF(9.4, 8.2), QPointF(9.4, 12.6))
        if name == "export":
            stroke((7.4, 10.2), (9.4, 8.2), (11.4, 10.2))
        else:
            stroke((7.4, 10.6), (9.4, 12.6), (11.4, 10.6))
    elif name in ("undo", "redo"):
        # 回退/前进箭头：拐弯 shaft + 箭头
        if name == "undo":
            stroke((14.6, 12.6), (14.6, 9.4), (11.4, 6.2), (5.4, 6.2))
            stroke((8.0, 3.2), (5.0, 6.2), (8.0, 9.2))
        else:
            stroke((3.4, 12.6), (3.4, 9.4), (6.6, 6.2), (12.6, 6.2))
            stroke((10.0, 3.2), (13.0, 6.2), (10.0, 9.2))
    elif name == "autocut":
        # 小波形 + 两道切线：按静音切句
        stroke((2.6, 9.0), (4.6, 5.4), (6.6, 12.0), (8.6, 6.6), (10.6, 11.0),
               (12.6, 9.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(painter.pen().color(), 1.4, Qt.PenStyle.DashLine,
                            Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(5.6, 2.8), QPointF(5.6, 15.2))
        painter.drawLine(QPointF(11.6, 2.8), QPointF(11.6, 15.2))
    elif name == "more":
        # 三点菜单：与「⋯」同义，走图标管线避免被按钮 padding 裁掉
        for center in (4.2, 9.0, 13.8):
            painter.drawEllipse(QRectF(center - 1.1, 7.9, 2.2, 2.2))
    elif name == "export_all":
        stroke((3.0, 10.0), (3.0, 14.4), (15.0, 14.4), (15.0, 10.0))
        painter.drawLine(QPointF(6.6, 8.6), QPointF(6.6, 3.4))
        stroke((4.8, 5.2), (6.6, 3.4), (8.4, 5.2))
        painter.drawLine(QPointF(11.4, 8.6), QPointF(11.4, 3.4))
        stroke((9.6, 5.2), (11.4, 3.4), (13.2, 5.2))


def _clip_icon(name: str, color: str) -> QIcon:
    """2× 超采样绘制后按 DPR 交给 Qt：任何缩放都不糊，换肤只是换个色。"""
    ratio = 2
    canvas = QPixmap(_ICON_PX * ratio, _ICON_PX * ratio)
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(ratio, ratio)
    tint = QColor(color)
    painter.setPen(QPen(tint, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                        Qt.PenJoinStyle.RoundJoin))
    painter.setBrush(tint)
    _glyph(painter, name)
    painter.end()
    canvas.setDevicePixelRatio(ratio)
    return QIcon(canvas)


def _human_size(size_bytes: int) -> str:
    value = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024.0:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} TB"


# ---------------------------------------------------------------- 后台任务池

class HimariUehara:
    """固定宽度的后台任务池：任务进队列，守护线程按 FIFO 消费。

    say no to perv. 此前每个素材各起一条线程（探测一条、缩略图一条、胶片带
    一条），批量导入会瞬间拉起几十个 ffmpeg：进程启动互相抢、内存峰值失控，
    且线程对象本身是运行期 GC 的垃圾来源。池化后并发被钉死在上限内，任务
    排队等着，线程数恒为上限。
    """

    #: 空闲线程等待时限（秒）：到点仍无任务才退，避免反复建/毁线程
    IDLE_WAIT_S = 30.0

    def __init__(self, workers: int, name: str) -> None:
        self._width = max(1, int(workers))
        self._name = name
        self._queue: deque[Callable[[], None]] = deque()
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._threads: list[threading.Thread] = []
        self._running = 0

    def submit(self, task: Callable[[], None]) -> None:
        """入队一个任务；池内线程不足且未达上限时补齐。"""
        pending: list[threading.Thread] = []
        with self._cond:
            self._queue.append(task)
            self._threads = [thread for thread in self._threads
                             if thread.is_alive()]
            while len(self._threads) < self._width:
                thread = threading.Thread(target=self._drain, name=self._name,
                                          daemon=True)
                self._threads.append(thread)
                pending.append(thread)
            self._cond.notify()
        for thread in pending:
            thread.start()

    def _drain(self) -> None:
        while True:
            with self._cond:
                # say no to perv. "看到空队列就退出"会把刚入队的任务永久留在
                # 队里（提交方判定线程还活着、不再补人）；改成空队列先等一
                # 段，被唤醒后重新看队列，到点仍空才退
                if not self._queue:
                    self._cond.wait(self.IDLE_WAIT_S)
                    if not self._queue:
                        # say no to perv. 决定退出时须在同一条件锁内把自己摘出
                        # 名册：否则提交方会把这条"将死未死"的线程当活人、不再
                        # 补人、notify 落空，刚入队的任务被永久晾在队里
                        current = threading.current_thread()
                        if current in self._threads:
                            self._threads.remove(current)
                        return
                task = self._queue.popleft()
                self._running += 1
            try:
                task()
            except Exception as error:  # noqa: BLE001  工作线程边界：一个任务炸了不能带走整条队
                _LOGGER.error("video clip worker failed: %s", error)
            finally:
                with self._cond:
                    self._running -= 1

    def busy(self) -> bool:
        """队列非空或仍有任务在跑 → True（GC 安全点与忙碌判定共用）。

        只看"有没有活儿"，不看线程是否还存活：空闲等待的线程不算忙，否则
        GC 安全点会因为常驻线程永远判定为不安全。
        """
        with self._lock:
            return bool(self._queue) or self._running > 0


# ---------------------------------------------------------------- 素材卡片

class MediaCard(QFrame):
    """素材库卡片：圆角缩略图 + 文件名 + 时长/体积，选中态走 QSS 属性选择器。"""

    def __init__(self, asset: VideoAsset, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName('clipCard')
        self._asset = asset
        self._thumb_w = _THUMB_W
        self._thumb_h = _THUMB_H
        self._thumb = QLabel()
        self._thumb.setObjectName('clipThumb')
        self._thumb.setFixedSize(_THUMB_W, _THUMB_H)
        self._thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._name = QLabel(asset.path.name)
        self._name.setObjectName('clipCardName')
        self._name.setToolTip(str(asset.path))
        # 文字只留「时长 · 体积」：分辨率/帧率进 tooltip。两行文字的最小宽
        # 若参与布局，会把 128px 的卡片顶宽、网格列被撑变形。
        for label in (self._name,):
            label.setSizePolicy(QSizePolicy.Policy.Ignored,
                                QSizePolicy.Policy.Preferred)
        self._meta_duration = format_clock(asset.duration_ms)
        self._meta_size = _human_size(asset.size_bytes)
        # 单空格：1440×900 卡片（room≈112px）刚好放得下「时长 · 体积」，
        # 双空格会多出 8px 直接退化成只有时长
        self._meta_text = f"{self._meta_duration} · {self._meta_size}"
        specs = []
        if asset.width and asset.height:
            specs.append(f"{asset.width}×{asset.height}")
        if asset.fps is not None and asset.fps > 0:
            specs.append(f"{asset.fps:g}fps")
        self._meta_specs = ' · '.join(specs)
        self._meta = QLabel(self._meta_text)
        self._meta.setObjectName('clipCardMeta')
        self._meta.setSizePolicy(QSizePolicy.Policy.Ignored,
                                 QSizePolicy.Policy.Preferred)
        tip = [str(asset.path),
               '时长 %s · 体积 %s' % (self._meta_duration, self._meta_size)]
        if self._meta_specs:
            tip.append('规格：%s' % self._meta_specs)
        self._meta.setToolTip('\n'.join(tip))
        column = QVBoxLayout(self)
        # 文字区固定预留 60px（不随 scale 缩放）：1440×900（1.125）下两行
        # 文字实测 53px，旧的 thumb+44 只有 107px 总高，名称会压到缩略图。
        column.setContentsMargins(6, 6, 6, 6)
        column.setSpacing(2)
        column.addWidget(self._thumb, 0, Qt.AlignmentFlag.AlignHCenter)
        column.addWidget(self._name)
        column.addWidget(self._meta)
        column.addStretch(1)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def sizeHint(self) -> QSize:
        return QSize(self._thumb_w + 12, self._thumb_h + _CARD_TEXT_H)

    def set_scale(self, scale: float) -> None:
        self._thumb_w = theme.scaled(_THUMB_W, scale)
        self._thumb_h = theme.scaled(_THUMB_H, scale)
        self._thumb.setFixedSize(self._thumb_w, self._thumb_h)
        self.updateGeometry()

    def set_active(self, active: bool) -> None:
        wanted = 'true' if active else 'false'
        if self.property('active') == wanted:
            return
        self.setProperty('active', wanted)
        self.style().unpolish(self)
        self.style().polish(self)

    def set_thumbnail(self, source: str | QPixmap) -> None:
        """封面裁成圆角：QSS 的 border-radius 不会裁 QLabel 里的位图。

        接受路径或已解码位图——胶片带的第 0 帧就是封面，直接传位图可省掉
        一次专门的 ffmpeg 抽帧。
        """
        source = QPixmap(source) if isinstance(source, str) else source
        if source.isNull():
            return
        scaled = source.scaled(self._thumb_w, self._thumb_h,
                               Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                               Qt.TransformationMode.SmoothTransformation)
        canvas = QPixmap(self._thumb_w, self._thumb_h)
        canvas.fill(Qt.GlobalColor.transparent)
        painter = QPainter(canvas)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(0, 0, self._thumb_w, self._thumb_h), 6, 6)
        painter.setClipPath(shape)
        painter.drawPixmap(0, 0, scaled)
        painter.end()
        self._thumb.setPixmap(canvas)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        # 网格卡片只有两行文字：按卡片宽中段省略，完整文件名留在 tooltip。
        room = max(40, self.width() - 12)
        self._name.setText(QFontMetrics(self._name.font()).elidedText(
            self._asset.path.name, Qt.TextElideMode.ElideMiddle, room))
        # meta 不允许出现 “2.3 …”：整行放不下时退成只显示时长（体积在 tooltip）
        metrics = QFontMetrics(self._meta.font())
        if metrics.horizontalAdvance(self._meta_text) <= room:
            text = self._meta_text
        elif metrics.horizontalAdvance(self._meta_duration) <= room:
            text = self._meta_duration
        else:
            text = metrics.elidedText(self._meta_duration,
                                      Qt.TextElideMode.ElideRight, room)
        self._meta.setText(text)


# ---------------------------------------------------------------- 页面样式

#: 静态浅色 QSS：色值全用工作区已钉角色的 hex，深色由 theme 映射层接管。
#: 绝不能出现 QVideoWidget 选择器——与 app 级样式表重打磨并发会原生崩溃。
PAGE_QSS = """
QLabel#clipPageTitle { color: #302C28; font-size: 20px; font-weight: 700; }
QLabel#clipPageSubtitle { color: #817970; font-size: 12px; }
QFrame#clipPanel {
    background: @glass(panel); border: 1px solid @glass-border-strong;
    border-radius: 14px; }
QLabel#clipPanelTitle { color: #39342E; font-size: 14px; font-weight: 600; }
QFrame#clipCard {
    background-color: #FAFAFA;
    border: 1px solid #E9E5DF; border-radius: 10px; }
QFrame#clipCard:hover { border-color: #B9A896; }
QFrame#clipCard[active="true"] {
    background-color: #FFF3E8;
    border: 1px solid #E77926; }
QLabel#clipCardName { color: #302C28; font-size: 12px; font-weight: 600; }
QLabel#clipCardMeta {
    color: #817970; font-size: 11px;
    font-family: __MONO__; }
QLabel#clipThumb { background-color: #E6E6E6; }
QListWidget#clipList {
    background: transparent; border: none; outline: none; font-size: 12px; }
QListWidget#clipList::item {
    background: transparent; border: none; padding: 0; }
QListWidget#clipList::item:selected { background: transparent; }
QLineEdit#clipSearch {
    background-color: #FFFFFF; border: 1px solid #E0E0E0;
    border-radius: 8px; padding: 5px 8px; font-size: 12px; color: #302C28; }
QLineEdit#clipSearch:focus { border-color: #E77926; }
QListWidget#clipFolder {
    background-color: #FAFAFA; border: 1px solid #E9E5DF;
    border-radius: 9px; font-size: 12px; padding: 3px; outline: none; }
QListWidget#clipFolder::item {
    border: none; border-radius: 6px; padding: 3px 8px; color: #302C28; }
QListWidget#clipFolder::item:hover { background-color: #FFF3E8; }
QListWidget#clipFolder::item:selected {
    background-color: #FFF3E8; color: #B85F1C; font-weight: 600; }
QLabel#clipChip {
    color: #817970; background-color: #FAFAFA;
    border: 1px solid #E0E0E0; border-radius: 10px;
    padding: 2px 9px; font-size: 11px; font-weight: 600; }
QLabel#clipClock {
    color: #817970; font-size: 11px; font-weight: 600;
    font-family: __MONO__; }
QFrame#clipField {
    background-color: #FAFAFA; border: 1px solid #E0E0E0;
    border-radius: 9px; }
QLabel#clipFieldLabel { color: #817970; font-size: 11px; font-weight: 600; }
QLabel#clipFieldValue {
    color: #302C28; font-size: 12px; font-weight: 600;
    font-family: __MONO__; }
QLabel#mutedLabel { color: #817970; font-size: 11px; }
QToolButton#clipTool {
    background-color: #FFFFFF; border: 1px solid #E0E0E0;
    border-radius: 8px; padding: 0; margin: 0; }
QToolButton#clipTool:hover:enabled {
    background-color: #FFF3E8; border-color: #E77926; }
QToolButton#clipTool:pressed:enabled { background-color: #F6D5BC; }
QToolButton#clipTool:disabled {
    background-color: #E6E6E6; border-color: #E6E6E6; }
QToolButton#clipTool::menu-indicator { image: none; width: 0px; height: 0px; }
QToolButton#clipPlayBtn {
    background-color: #E77926; border: 1px solid #E77926;
    border-radius: 18px; padding: 0; margin: 0; }
QToolButton#clipPlayBtn:hover {
    background-color: #D66C20; border-color: #B85F1C; }
QFrame#clipSegment {
    background-color: #FAFAFA; border: 1px solid #E0E0E0;
    border-radius: 10px; }
QPushButton#clipSegmentBtn {
    background: transparent; border: none; border-radius: 8px;
    padding: 5px 10px; min-height: 0; font-size: 12px;
    color: #817970; font-weight: 600; }
QPushButton#clipSegmentBtn:hover { color: #302C28; }
QPushButton#clipSegmentBtn:checked {
    background-color: #FFF3E8; color: #B85F1C; }
QPushButton#clipViewBtn {
    background: transparent; border: none; border-radius: 7px;
    padding: 2px 9px; min-height: 0; font-size: 11px;
    color: #817970; font-weight: 600; }
QPushButton#clipViewBtn:hover { color: #302C28; }
QPushButton#clipViewBtn:checked {
    background-color: #FFF3E8; color: #B85F1C; }
QComboBox#clipSpeed {
    background-color: #FFFFFF; border: 1px solid #E0E0E0;
    border-radius: 8px; padding: 2px 6px; min-height: 22px; font-size: 11px;
    font-weight: 600; color: #302C28; }
QComboBox#clipSpeed:hover { border-color: #E77926; }
QSlider#clipScrub::groove:horizontal {
    height: 4px; border-radius: 2px; background: #E0E0E0; }
QSlider#clipScrub::sub-page:horizontal {
    background: #E77926; border-radius: 2px; }
QSlider#clipScrub::handle:horizontal {
    width: 12px; height: 12px; margin: -4px -6px; border: none;
    border-radius: 6px; background: #302C28; }
QSlider#clipScrub::handle:horizontal:hover { background: #E77926; }
QSlider#clipZoom::groove:horizontal {
    height: 3px; border-radius: 1px; background: #FAFAFA; }
QSlider#clipZoom::sub-page:horizontal {
    background: #C7651E; border-radius: 1px; }
QSlider#clipZoom::handle:horizontal {
    width: 10px; height: 10px; margin: -4px -5px; border: none;
    border-radius: 5px; background: #817970; }
QSlider#clipZoom::handle:horizontal:hover { background: #E77926; }
"""


class ClipToolPage(QWidget):
    """视频裁剪工作台页面（独立工具窗的内容页，不进 studio 路由）。"""

    #: 导出进度/完成回传（工作线程 → GUI 线程）：(是否成功, 摘要, 明细)
    _export_report = Signal(int)
    #: (状态 ok/cancelled/failed, 摘要, 明细)；状态显式传，避免按文案猜取消
    _export_finish = Signal(str, str, str)
    #: 探测完成回传（工作线程 → GUI 线程）：(序号, 路径, VideoAsset|None, 错误)
    _probe_ready = Signal(int, str, object, str)
    #: 胶片带/封面就绪（工作线程 → GUI 线程）：(素材路径, png 路径, 帧数)
    #: 帧数为 0 表示这条路只出了封面（胶片带失败退回单帧抽图）；按路径回查
    #: 行号，移除素材后旧任务不会把缩略图画到后一行的卡片上
    _preview_ready = Signal(str, str, int)
    #: 胶片带就绪（工作线程 → GUI 线程）：(令牌, 素材路径, png 路径, 帧数)
    #: 素材路径必须随信号带回：令牌只管「是否最新请求」，切回已缓存素材时
    #: 不新发请求、令牌不前进，只靠令牌回写的旧结果会盖到当前行上
    _strip_ready = Signal(int, str, str, int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("clipToolPage")
        theme.ensure_ui_font()
        theme.apply_ui_font(self)
        self._assets: list[VideoAsset] = []
        self._cards: dict[int, MediaCard] = {}
        self._current: VideoAsset | None = None
        self._current_row = -1
        self._model: ClipTimelineModel | None = None
        # say no to perv. 剪辑态曾只有一份模型：切走再切回，上一段的裁剪/撤销
        # 栈全丢。按素材行号各自留档，来回切换零丢失
        self._models: dict[int, ClipTimelineModel] = {}
        # 波形与胶片带按行号留档：切回看过的素材立即上屏，不再等后台任务。
        # 两者都是重内存/派生文件，按 LRU 有界（见 `_store_*`）
        self._wave_cache: dict[int, tuple[tuple[float, float], ...]] = _RowLru(
            _WAVE_CACHE_ROWS)
        self._preview_cache: dict[int, tuple[str, int]] = _RowLru(
            _PREVIEW_CACHE_ROWS)
        #: 缩略图目录上次清扫时刻（monotonic）：批量导入后不逐条扫目录
        self._thumb_sweep_at = 0.0
        # 预览任务在飞行中的行号：导入即选中，选中与预览并发时会把同一条
        # 素材的全片解码跑两遍——有在飞任务就不再补一次
        self._preview_inflight: set[int] = set()
        # 攒着等合并出图的素材（行号 → 素材）：探测边落地边攒，探测收尾
        # （或攒满一批）后一条 ffmpeg 把这批胶片带全出，进程数 N→1
        self._strip_queue: dict[int, VideoAsset] = {}
        self._export_thread: threading.Thread | None = None
        #: 导出取消令牌：GUI 置位，工作线程在每个文件之间与子进程轮询里检查
        self._export_cancel: threading.Event | None = None
        # 胶片带 latest-wins：令牌只认最后一次请求，旧结果回传即丢
        self._strip_token = 0
        self._strip_thread: threading.Thread | None = None
        self._silence_worker: SilenceDetectWorker | None = None
        self._silence_thread: threading.Thread | None = None
        self._silence_cancel: threading.Event | None = None
        #: 检测开始瞬间冻结的归属（行号/路径/时长）：切素材后旧结果必须丢弃，
        #: 不能把 A 的语音区间画到 B 的时间轴上
        self._silence_row = -1
        self._silence_path = ""
        self._silence_duration = 0
        self._silence_switched = False
        self._silence_user_cancelled = False
        self._export_format = "video"
        # 导出命名：默认自动编号（raw-footage-1），前缀记进偏好，下次还在
        self._export_naming = _NAMING_MODES[0]
        self._clip_prefix = sanitize_clip_prefix(
            str(self._read_setting(CLIP_PREFIX_SETTING, DEFAULT_CLIP_PREFIX)))
        # I/O 选区（对齐剪映入点/出点）：按素材行号留档，切换素材不丢
        self._region_in: int | None = None
        self._region_out: int | None = None
        self._regions: dict[int, tuple[int | None, int | None]] = {}
        # say no to perv. ffprobe 曾同步跑在 GUI 线程（单文件最长 60s 超时），
        # 拖拽即"未响应"——探测改后台异步化；此前是单线程串行队列，多素材
        # 导入要一个一个等，现改为有界并发 + 序号重排，既并行又保序
        self._probe_pool = HimariUehara(_PROBE_WORKERS, 'video-probe')
        self._preview_pool = HimariUehara(_PREVIEW_WORKERS, 'video-preview')
        self._probe_seq = 0
        self._probe_next = 1
        self._probe_buffer: dict[int, tuple[str, object, str]] = {}
        self._probe_seen: set[str] = set()
        self._probe_pending = 0
        self._status_text = ""
        # 导出目标目录（当前说话人 + 用途）与最近一次导出结果：给「打开位置」
        # 按钮用，避免用户拿着一条长路径自己去找
        self._target_dir: Path | None = None
        self._last_exported: Path | None = None
        #: 最近一次成功导出时各素材的段表快照：未导出保护只比对"当前段表 vs
        #: 上次导出/初始段表"，不做剪辑态持久化（关程序即丢）。
        self._exported_baselines: dict[
            int, tuple[tuple[int, int, str, bool], ...]] = {}
        self._export_row = -1
        self._export_snapshot: tuple[tuple[int, int, str, bool], ...] = ()
        self._player_error_source = ""
        #: 「打开位置」拉起的 explorer 进程句柄：保活引用避免 GC 期 ResourceWarning
        self._explorer_proc: subprocess.Popen[bytes] | None = None
        self._wave_worker: WaveformWorker | None = None
        # 波形解码串行 + latest-wins：宽度 1 的池保证同一时刻只解一条
        self._wave_pool = HimariUehara(1, 'clip-waveform')
        self._wave_target = ""
        self._wave_rows: dict[str, int] = {}  # clip_id → 行号：解码结果不浪费
        self._speakers: list[Path] = []
        self._purpose = PURPOSE_FOLDERS[0]
        self._scrubbing = False
        #: 滑条按下前是否在播放：松手后按原态恢复（与时间轴手势同一套语义）
        self._resume_after_scrub = False
        #: 拖动预览的上一格（行号, 格号, 宽, 高 → 已缩放图）：同一格连续 move
        #: 不再重缩，换格才付一次平滑缩放，拖动期间不额外起 ffmpeg
        self._scrub_preview_key: tuple[str, int, int, int] = ("", -1, 0, 0)
        self._scrub_preview_image: QPixmap | None = None
        #: 时间轴手势按下前是否在播放：松手后按原态恢复（B1）
        self._resume_after_gesture = False
        self._last_seek_at = 0.0
        self._throttled_seek_ms = 0
        self._seek_timer: QTimer | None = None
        #: 单段试听区间：越过终点即暂停并清空（换素材/手势/新寻址都清）
        self._preview_start_ms: int | None = None
        self._preview_stop_ms: int | None = None
        #: 试听是否已真正进入段内：挡掉 setPosition 之前残留的旧位置事件
        self._preview_armed = False
        #: 当前剪辑视图（timeline / script）；台词表与时间轴共用同一块矩形
        self._clip_view = 'timeline'
        self._script_refresh_pending = False
        self._scale = 1.0
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        # 时间轴先建：传输条与工具条的回调都指向它，构建顺序不能倒
        self._timeline = ClipTimeline()
        self._timeline.seek_requested.connect(self._on_timeline_seek)
        self._timeline.selection_changed.connect(self._refresh_clip_state)
        self._timeline.zoom_changed.connect(self._on_zoom_changed)
        self._timeline.edit_action.connect(self._on_edit_action)
        self._timeline.gesture_started.connect(self._on_timeline_gesture_started)
        self._timeline.gesture_finished.connect(self._on_timeline_gesture_finished)
        # 台词表重建合并：手势中的改动先挂起，松手后立即补一次
        self._script_refresh_timer = QTimer(self)
        self._script_refresh_timer.setSingleShot(True)
        self._script_refresh_timer.setInterval(SCRIPT_REFRESH_MS)
        self._script_refresh_timer.timeout.connect(self._refresh_script_table)
        # 命名预览的重排只是「按当前宽度再省略一次」，挂一个合并计时器：
        # 拖窗口边缘每帧都要重算的话，付的就是排版钱 × 帧数。
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(SCRIPT_REFRESH_MS)
        self._preview_timer.timeout.connect(self._paint_name_preview)
        # 命名预览的「算」与「画」分开：这两个字段是算出来的完整串，画的时候只按宽度省略
        self._name_preview_full, self._name_preview_tip = "", ""
        theme.apply_style(self, PAGE_QSS.replace(
            "__MONO__", "'%s'" % theme.qss_mono_family()))
        self._build_body()
        # 换肤回调延后到下一轮事件循环：全局重打磨中途同步触碰自绘控件会
        # 原生崩溃。定时器挂在自己名下（不用 QTimer.singleShot 的强引用
        # 绑定方法）——控件销毁即停摆，不会在别的测试的事件泵里诈尸。
        self._retheme_timer = QTimer(self)
        self._retheme_timer.setSingleShot(True)
        self._retheme_timer.setInterval(0)
        self._retheme_timer.timeout.connect(self._retheme)
        self._export_report.connect(self._progress.setValue)
        self._export_finish.connect(self._on_export_finished)
        self._probe_ready.connect(self._on_probe_ready)
        self._preview_ready.connect(self._on_preview_ready)
        self._strip_ready.connect(self._on_strip_ready)
        # say no to perv. 说话人目录建不出来（配置盘只读/被占用）曾让整页构造
        # 抛异常，应用起不来——降级成空列表 + 提示，导出入口再拦一道
        try:
            self._speakers = ensure_speaker_folders()
        except OSError as error:
            self._speakers = []
            self._set_status("说话人目录不可用：%s" % str(error)[-200:],
                             state='error')
        self._refresh_speakers()
        theme.on_theme_changed(self._on_theme_changed)
        self._player.errorOccurred.connect(self._on_player_error)
        self._refresh_icons()
        self._refresh_clip_state()
        self._on_zoom_changed()

    # ---------------------------------------------------------------- 偏好

    @staticmethod
    def _read_setting(key: str, default: str) -> str:
        from voicepack_backend.portable_settings import make_qsettings

        try:
            return make_qsettings().value(key, default)
        except Exception:  # noqa: BLE001 - 偏好读失败不该挡住开页
            return default

    @staticmethod
    def _write_setting(key: str, value: str) -> None:
        from voicepack_backend.portable_settings import make_qsettings

        try:
            settings = make_qsettings()
            settings.setValue(key, value)
            # 同一进程稍后新建的 QSettings 要能立刻读到（素材库位置切换后
            # 马上重扫说话人）；不 sync 时后端刷新时机不确定
            settings.sync()
        except Exception:  # noqa: BLE001 - 偏好写失败不影响本次会话
            _LOGGER.error("clip_tool preference write failed: %s", key)

    @staticmethod
    def _clear_setting(key: str) -> None:
        from voicepack_backend.portable_settings import make_qsettings

        try:
            settings = make_qsettings()
            settings.remove(key)
            settings.sync()
        except Exception:  # noqa: BLE001
            _LOGGER.error("clip_tool preference clear failed: %s", key)

    # ---------------------------------------------------------------- 主题

    def _on_theme_changed(self, _mode: str) -> None:
        # 主题通知在全局重打磨中途派发，同步触碰自绘控件会原生崩溃；
        # 延后到下一轮事件循环再重绘与重画图标（QSS 由 theme 注册表自动重刷）
        self._retheme_timer.start()

    @Slot()
    def _retheme(self) -> None:
        try:
            self._refresh_icons()
            self._timeline.update()
        except RuntimeError:  # 页面正在销毁：子控件已先行回收
            pass

    def _refresh_icons(self) -> None:
        """图标颜色烘焙在 QPixmap 里：换肤与播放/静音态切换都要重画。"""
        for button, name, role in self._tools:
            if role == 'play':
                playing = (self._player.playbackState()
                           == QMediaPlayer.PlaybackState.PlayingState)
                name = 'pause' if playing else 'play'
                color = theme.color("#FFFFFF")
            elif role == 'mute':
                name = 'mute' if self._audio_output.isMuted() else 'volume'
                color = theme.color("#302C28")
            elif role == 'accent':
                color = theme.color("#E77926")
            elif role == 'on_accent':
                color = theme.color("#FFFFFF")
            else:
                color = theme.color("#302C28")
            button.setIcon(_clip_icon(name, color))

    # ---------------------------------------------------------------- 占比

    def set_scale(self, scale: float) -> None:
        """窗口 ScaleWatcher 的系数：面板宽、缩略图、预览高与时间轴一起伸缩。"""
        scale = max(theme.SCALE_MIN, min(theme.SCALE_MAX, float(scale)))
        if abs(scale - self._scale) < 1e-6:
            return
        self._scale = scale
        self._timeline.set_scale(scale)
        self._media_panel.setMinimumWidth(theme.scaled(_MEDIA_PANEL_W, scale))
        self._export_panel.setMinimumWidth(theme.scaled(_EXPORT_PANEL_W, scale))
        self._video_widget.setMinimumHeight(theme.scaled(_PREVIEW_MIN_H, scale))
        self._asset_list.setGridSize(QSize(theme.scaled(_THUMB_W, scale) + 16,
                                           theme.scaled(_THUMB_H, scale)
                                           + _CARD_TEXT_H))
        for card in self._cards.values():
            card.set_scale(scale)
        self._refresh_target_label()

    def eventFilter(self, watched, event) -> bool:
        """前缀框 Esc：提交并退回页面，让空格/S/I/O 重新归快捷键。"""
        if (watched is getattr(self, '_prefix_edit', None)
                and event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_Escape):
            self._on_prefix_committed()
            self.setFocus(Qt.FocusReason.OtherFocusReason)
            event.accept()
            return True
        return super().eventFilter(watched, event)

    # ---------------------------------------------------------------- 拖放

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        for url in event.mimeData().urls():
            local = url.toLocalFile()
            if local:
                self.import_video(Path(local))
        event.acceptProposedAction()

    # ---------------------------------------------------------------- 布局

    def _build_body(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.space("m"), theme.space("s"),
                                  theme.space("m"), theme.space("s"))
        layout.setSpacing(10)

        # 页面标题行：壳的面包屑之外，本页自己的定位（独立回退路径也靠它）
        title_row = QHBoxLayout()
        title_row.setSpacing(theme.space("m"))
        title = QLabel("视频裁剪", self)
        title.setObjectName("clipPageTitle")
        subtitle = QLabel("把视频素材切成说话人台词片段，导出到素材库", self)
        subtitle.setObjectName("clipPageSubtitle")
        title_row.addWidget(title, 0, Qt.AlignmentFlag.AlignBottom)
        title_row.addWidget(subtitle, 0, Qt.AlignmentFlag.AlignBottom)
        title_row.addStretch(1)
        layout.addLayout(title_row)

        top = QHBoxLayout()
        top.setSpacing(10)
        self._tools: list[tuple[QWidget, str, str]] = []
        self._media_panel, _layout0, _header0, _title0 = self._build_media_panel()
        top.addWidget(self._media_panel, 0)
        player_panel = self._build_player_panel()
        top.addWidget(player_panel, 1)
        self._export_panel, _layout2, _header2, _title2 = self._build_export_panel()
        top.addWidget(self._export_panel, 0)
        layout.addLayout(top, 3)

        layout.addWidget(self._build_timeline_panel(), 2)

    def _panel(self, title: str) -> tuple[QFrame, QVBoxLayout, QHBoxLayout, QLabel]:
        """卡片面板：必须是 QFrame，页面样式按 `QFrame#clipPanel` 选择。"""
        panel = QFrame()
        panel.setObjectName('clipPanel')
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(8)
        header = QHBoxLayout()
        header.setSpacing(8)
        title_label = QLabel(title)
        title_label.setObjectName('clipPanelTitle')
        header.addWidget(title_label)
        header.addStretch(1)
        layout.addLayout(header)
        return panel, layout, header, title_label

    def _chip(self, text: str = "") -> QLabel:
        chip = QLabel(text)
        chip.setObjectName('clipChip')
        return chip

    def _tool_button(self, name: str, tip: str, handler, *,
                     role: str = 'plain', side: int = 30) -> QToolButton:
        button = QToolButton()
        button.setObjectName('clipPlayBtn' if role == 'play' else 'clipTool')
        button.setFixedSize(side, side)
        button.setIconSize(QSize(_ICON_PX, _ICON_PX))
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        # 按钮绝不能拿焦点：否则空格会被"再点一次"截走，播放快捷键失效
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setToolTip(tip)
        button.clicked.connect(handler)
        self._tools.append((button, name, role))
        return button

    def _build_media_panel(self) -> tuple[QFrame, QVBoxLayout, QHBoxLayout, QLabel]:
        panel, layout, header, title = self._panel('素材库')
        panel.setMinimumWidth(_MEDIA_PANEL_W)
        self._media_chip = self._chip('0 个素材')
        header.addWidget(self._media_chip)
        # 素材库位置：看得见、可更改（默认值不变、不迁移旧库）
        # 三点图标 + InstantPopup：QPushButton 的 ghost padding 会把窄按钮的
        # 「⋯」文字整段裁掉，走既有图标管线才不会随主题/字体丢字
        self._library_menu_btn = self._tool_button(
            'more', '素材库位置', lambda: None, side=24)
        library_menu = QMenu(self._library_menu_btn)
        library_menu.addAction('打开素材库位置', self._open_library_root)
        library_menu.addAction('更改素材库位置…', self._change_library_root)
        library_menu.addAction('恢复默认', self._reset_library_root)
        self._library_menu_btn.setMenu(library_menu)
        self._library_menu_btn.setPopupMode(
            QToolButton.ToolButtonPopupMode.InstantPopup)
        header.addWidget(self._library_menu_btn)

        self._add_button = QPushButton('导入')
        self._add_button.setObjectName('secondary')
        self._add_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._add_button.setToolTip('导入视频或音频素材（Ctrl+I）')
        self._add_button.clicked.connect(self._add_videos)
        self._tools.append((self._add_button, 'import', 'accent'))
        layout.addWidget(self._add_button)

        self._search = QLineEdit()
        self._search.setObjectName('clipSearch')
        self._search.setPlaceholderText('搜索素材')
        self._search.setClearButtonEnabled(True)
        self._search.setAccessibleName('搜索素材')
        self._search.textChanged.connect(self._apply_asset_filter)
        layout.addWidget(self._search)

        self._empty_hint = QLabel('拖入视频或点「导入」')
        self._empty_hint.setObjectName('mutedLabel')
        self._empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_hint.setWordWrap(True)
        layout.addWidget(self._empty_hint)

        self._asset_list = QListWidget()
        self._asset_list.setObjectName('clipList')
        self._asset_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._asset_list.setViewMode(QListView.ViewMode.IconMode)
        self._asset_list.setFlow(QListView.Flow.LeftToRight)
        self._asset_list.setWrapping(True)
        self._asset_list.setResizeMode(QListView.ResizeMode.Adjust)
        self._asset_list.setMovement(QListView.Movement.Static)
        self._asset_list.setUniformItemSizes(True)
        self._asset_list.setSpacing(2)
        self._asset_list.setGridSize(QSize(_THUMB_W + 16, _THUMB_H + _CARD_TEXT_H))
        self._asset_list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._asset_list.currentRowChanged.connect(self._on_asset_selected)
        self._asset_list.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu)
        self._asset_list.customContextMenuRequested.connect(
            self._on_asset_context_menu)
        layout.addWidget(self._asset_list, 1)
        return panel, layout, header, title

    def _apply_asset_filter(self, *_args) -> None:
        """搜索框过滤素材网格；没有命中时给一行空态说明。"""
        if not hasattr(self, "_search"):
            return
        needle = self._search.text().strip().casefold()
        visible = 0
        for row in range(self._asset_list.count()):
            item = self._asset_list.item(row)
            asset = self._assets[row] if 0 <= row < len(self._assets) else None
            match = asset is not None and needle in asset.path.name.casefold()
            item.setHidden(not match)
            visible += int(match)
        if not self._assets:
            self._empty_hint.setText('拖入视频或点「导入」')
            self._empty_hint.show()
        elif not visible:
            self._empty_hint.setText('没有匹配的素材')
            self._empty_hint.show()
        else:
            self._empty_hint.hide()

    def _on_asset_context_menu(self, pos) -> None:
        item = self._asset_list.itemAt(pos)
        if item is None:
            return
        row = self._asset_list.row(item)
        if not 0 <= row < len(self._assets):
            return
        menu = QMenu(self)
        remove = menu.addAction('从列表移除（不删磁盘文件）')
        remove.triggered.connect(lambda _checked=False, r=row: self._remove_asset(r))
        menu.exec(self._asset_list.viewport().mapToGlobal(pos))

    def _remove_asset(self, row: int) -> None:
        """把素材移出本次列表：不删磁盘文件，重排所有按行号留档的缓存。"""
        if not 0 <= row < len(self._assets):
            return
        if self.is_busy or self._silence_busy():
            self._set_status('导出或检测进行中，暂时不能移除素材。',
                             state='warning')
            return
        removed = self._assets.pop(row)
        self._probe_seen.discard(str(removed.path).casefold())
        removed_card = self._cards.get(row)

        def shift(mapping: dict) -> dict:
            shifted = [(key - 1 if key > row else key, value)
                       for key, value in mapping.items() if key != row]
            if isinstance(mapping, _RowLru):
                # 重排后仍是同一个有界缓存：丢掉容量/淘汰语义会让缓存重新无界
                return _RowLru(mapping.capacity, shifted)
            return dict(shifted)

        self._cards = shift(self._cards)
        self._models = shift(self._models)
        self._regions = shift(self._regions)
        self._wave_cache = shift(self._wave_cache)
        self._preview_cache = shift(self._preview_cache)
        self._exported_baselines = shift(self._exported_baselines)
        self._strip_queue = shift(self._strip_queue)
        self._preview_inflight = {
            index - 1 if index > row else index
            for index in self._preview_inflight if index != row}
        self._wave_rows = {
            clip_id: (index - 1 if index > row else index)
            for clip_id, index in self._wave_rows.items() if index != row}
        if self._export_row == row:
            self._export_row = -1
        elif self._export_row > row:
            self._export_row -= 1

        was_current = row == self._current_row
        self._asset_list.blockSignals(True)
        self._asset_list.takeItem(row)
        for index in range(self._asset_list.count()):
            self._asset_list.item(index).setData(
                Qt.ItemDataRole.UserRole, index)
        if was_current:
            self._asset_list.setCurrentRow(-1)
        self._asset_list.blockSignals(False)
        if removed_card is not None:
            removed_card.deleteLater()

        if was_current:
            self._strip_token += 1  # 作废在飞的胶片带：别画到空时间轴上
            self._clear_preview_stop()
            self._current = None
            self._current_row = -1
            self._model = None
            self._player.stop()
            self._player.setSource(QUrl())
            self._player_title.setText('播放器')
            self._scrub.setRange(0, 0)
            self._scrub.setValue(0)
            self._clock_left.setText(self._format_tc(0))
            self._clock_right.setText(self._format_tc(0))
            self._timeline.set_model(None)
            self._timeline.set_peaks(())
            self._timeline.set_filmstrip(None, 0)
            self._timeline.clear_proposals()
            self._autocut_bar.setVisible(False)
            self._region_in = self._region_out = None
            self._timeline.clear_region()
            self._update_region_row()
            self._player_error_source = ""
        elif self._current_row > row:
            self._current_row -= 1
            for index, card in self._cards.items():
                card.set_active(index == self._current_row)

        self._apply_asset_filter()
        self._refresh_import_hint()
        self._refresh_name_preview()
        self._refresh_clip_state()
        self._refresh_script_table()
        self._set_status('已从列表移除「%s」（磁盘文件未删除）' % removed.path.name)

    # —— 素材库位置（读取/更改/恢复默认；不迁移、不删除旧库） ——

    def _open_library_root(self) -> None:
        root = default_clips_root()
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            self._report_error(
                '打开素材库位置失败', '无法创建素材库目录：%s' % str(error)[-160:],
                '确认目标位置可写，或先更改素材库位置。', detail=str(root))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(root)))

    def _current_library_root(self) -> Path:
        return default_clips_root()

    def _library_env_override(self) -> bool:
        """环境变量优先于界面设置：此时改 INI 偏好不会改变实际路径。"""
        if not os.environ.get("VOICEWT_CLIP_LIBRARY"):
            return False
        self._report_error(
            '素材库位置被环境变量覆盖',
            '当前素材库由环境变量 VOICEWT_CLIP_LIBRARY 指定，'
            '界面设置不会生效。',
            '移除该环境变量（可在隔离测试/启动脚本里重新指定）后再更改。')
        return True

    def _change_library_root(self) -> None:
        """选择新的素材库位置：校验可写后写入偏好并重扫说话人。"""
        if self.is_busy or self._silence_busy():
            self._set_status('导出或检测进行中，不能更改素材库位置。',
                             state='warning')
            return
        if self._library_env_override():
            return
        chosen = QFileDialog.getExistingDirectory(
            self, '选择素材库位置', str(self._current_library_root()))
        if not chosen:
            return
        self._apply_library_root(Path(chosen))

    def _apply_library_root(self, target: Path) -> bool:
        """校验并落地新素材库根；失败走 error_box，旧库保持原样。"""
        target = Path(target)
        probe = target / ('.write-test-%d' % os.getpid())
        try:
            target.mkdir(parents=True, exist_ok=True)
            probe.write_bytes(b"")
            probe.unlink()
        except OSError as error:
            probe.unlink(missing_ok=True)
            self._report_error(
                '素材库位置不可写', '无法写入所选目录：%s' % str(error)[-160:],
                '换一个可写目录，或检查磁盘权限后重试。', detail=str(target))
            return False
        # 新位置沿用与默认库一致的说话人结构；旧库原样保留，不迁移不删除
        try:
            ensure_speaker_folders(target)
        except OSError as error:
            self._report_error(
                '素材库初始化失败', '无法创建说话人目录：%s' % str(error)[-160:],
                '确认目录可写后重试。', detail=str(target))
            return False
        self._write_setting(CLIP_LIBRARY_SETTING, str(target))
        self._reload_speakers()
        self._set_status('素材库已切换到：%s（旧库文件仍在原处）' % target)
        return True

    def _reset_library_root(self) -> None:
        if self.is_busy or self._silence_busy():
            self._set_status('导出或检测进行中，不能更改素材库位置。',
                             state='warning')
            return
        # 清偏好总是允许；环境变量若仍存在，实际路径继续由它决定
        self._clear_setting(CLIP_LIBRARY_SETTING)
        self._reload_speakers()
        if os.environ.get("VOICEWT_CLIP_LIBRARY"):
            self._set_status('已清除自定义位置；当前仍由环境变量 '
                             'VOICEWT_CLIP_LIBRARY 指定。', state='warning')
            return
        self._set_status('已恢复默认素材库位置（旧库文件仍在原处）')

    def _build_player_panel(self) -> QWidget:
        panel, layout, header, title = self._panel('播放器')
        self._player_title = title
        header.addWidget(self._chip('预览'))

        self._player = QMediaPlayer()
        self._audio_output = QAudioOutput()
        self._player.setAudioOutput(self._audio_output)
        self._player.positionChanged.connect(self._on_position_changed)
        self._player.playbackStateChanged.connect(lambda _state: self._refresh_icons())

        # 预览走 QVideoWidget 零拷贝管线（widgets 原生合成）：替代上游
        # QVideoSink→toImage→QPixmap 的软件取帧路径，GUI 线程不再逐帧转位图。
        # QSS 里绝不给 QVideoWidget 写选择器（上游踩过与全局重打磨并发的
        # 原生崩溃）；页面隐藏即 pause，主题切换也不触碰它。
        self._video_widget = QVideoWidget()
        self._video_widget.setMinimumHeight(_PREVIEW_MIN_H)
        self._player.setVideoOutput(self._video_widget)
        # 拖动预览：QVideoWidget 是原生窗口，普通 QLabel 叠不上去（会被原生
        # 表面盖住/撕裂），所以用 QStackedLayout 在「视频 / 静态预览图」之间
        # 整块切换。擦洗时显示缓存的胶片带单格，松手切回视频再寻址一次。
        self._preview_image = QLabel()
        self._preview_image.setObjectName('clipScrubPreview')
        self._preview_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview_image.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._preview_image.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._preview_image.setStyleSheet(
            "QLabel#clipScrubPreview { background: transparent; }")
        # 编辑器预览台：固定深色底（剪映同款），空素材时也是黑场而不是白块。
        # 只给外层 QFrame 上色，绝不给 QVideoWidget 写选择器。
        self._stage = QFrame()
        self._stage.setObjectName('clipStage')
        self._stage.setStyleSheet(
            "QFrame#clipStage { background: rgb(15, 17, 23); border-radius: 10px; }")
        self._stage_stack = QStackedLayout()
        self._stage_stack.setContentsMargins(0, 0, 0, 0)
        self._stage_stack.addWidget(self._video_widget)
        self._stage_stack.addWidget(self._preview_image)
        self._stage_stack.setCurrentWidget(self._video_widget)
        self._stage.setLayout(self._stage_stack)
        layout.addWidget(self._stage, 1)

        self._scrub = ScrollSafeSlider(Qt.Orientation.Horizontal)
        self._scrub.setObjectName('clipScrub')
        self._scrub.setRange(0, 0)
        self._scrub.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._scrub.sliderPressed.connect(self._on_scrub_pressed)
        self._scrub.sliderReleased.connect(self._on_scrub_released)
        self._scrub.sliderMoved.connect(self._on_scrub_moved)
        layout.addWidget(self._scrub)

        transport = QHBoxLayout()
        transport.setSpacing(5)
        self._clock_left = QLabel(self._format_tc(0))
        self._clock_left.setObjectName('clipClock')
        self._clock_right = QLabel(self._format_tc(0))
        self._clock_right.setObjectName('clipClock')
        transport.addWidget(self._clock_left)
        transport.addStretch(1)
        transport.addWidget(self._tool_button(
            'start', '回到素材起点（Home）', lambda: self._timeline.seek(0)))
        self._prev_btn = self._tool_button(
            'prev', '上一帧（←）', lambda: self._nudge_frames(-1))
        transport.addWidget(self._prev_btn)
        self._play_button = self._tool_button('play', '播放 / 暂停（空格）',
                                              self._toggle_play, role='play',
                                              side=36)
        transport.addWidget(self._play_button)
        self._next_btn = self._tool_button(
            'next', '下一帧（→）', lambda: self._nudge_frames(1))
        transport.addWidget(self._next_btn)
        transport.addWidget(self._tool_button(
            'end', '跳到素材结尾（End）', self._jump_end))
        transport.addSpacing(8)
        self._mute_button = self._tool_button('volume', '静音',
                                              self._toggle_mute, role='mute')
        transport.addWidget(self._mute_button)
        self._speed_combo = ScrollSafeComboBox()
        self._speed_combo.setObjectName('clipSpeed')
        self._speed_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        for speed in _SPEEDS:
            self._speed_combo.addItem(f"{speed:g}×", speed)
        self._speed_combo.setCurrentIndex(1)
        self._speed_combo.currentIndexChanged.connect(self._on_speed_changed)
        transport.addWidget(self._speed_combo)
        transport.addStretch(1)
        transport.addWidget(self._clock_right)
        layout.addLayout(transport)

        info = QHBoxLayout()
        info.setSpacing(6)
        self._in_value = self._info_field('片段 入点', info)
        self._out_value = self._info_field('片段 出点', info)
        self._len_value = self._info_field('片段 时长', info)
        layout.addLayout(info)
        # I/O 选区与片段边界是两套语义：片段框显示选中段，这里单独回显选区数值，
        # 并把「仅保留选区」从右键菜单提到明面。
        self._region_row = QWidget()
        region_row = QHBoxLayout(self._region_row)
        region_row.setContentsMargins(0, 0, 0, 0)
        region_row.setSpacing(6)
        self._region_label = ElidedLabel("")
        self._region_label.setObjectName('mutedLabel')
        region_row.addWidget(self._region_label, 1)
        self._keep_region_btn = QPushButton('仅保留选区')
        self._keep_region_btn.setObjectName('ghost')
        self._keep_region_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._keep_region_btn.clicked.connect(self._keep_region)
        region_row.addWidget(self._keep_region_btn, 0)
        self._clear_region_btn = QPushButton('清除选区')
        self._clear_region_btn.setObjectName('ghost')
        self._clear_region_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._clear_region_btn.clicked.connect(self._clear_region)
        region_row.addWidget(self._clear_region_btn, 0)
        self._region_row.setVisible(False)
        layout.addWidget(self._region_row)
        return panel

    def _info_field(self, label: str, parent_layout: QHBoxLayout) -> QLabel:
        field = QFrame()
        field.setObjectName('clipField')
        column = QVBoxLayout(field)
        column.setContentsMargins(10, 4, 10, 4)
        column.setSpacing(0)
        caption = QLabel(label)
        caption.setObjectName('clipFieldLabel')
        value = QLabel(_DASH)
        value.setObjectName('clipFieldValue')
        column.addWidget(caption)
        column.addWidget(value)
        parent_layout.addWidget(field, 1)
        return value

    def _build_export_panel(self) -> tuple[QFrame, QVBoxLayout, QHBoxLayout, QLabel]:
        panel, layout, header, title = self._panel('导出设置')
        panel.setMinimumWidth(_EXPORT_PANEL_W)
        # 导出面板行数最多：上下边距与行距各收 2px，把 1440×900 的
        # 滚动量压到 0（其它面板不受影响）
        layout.setContentsMargins(12, 5, 12, 2)
        layout.setSpacing(3)
        self._status_chip = StatusChip('idle', '待导出')
        header.addWidget(self._status_chip)
        # 「打开位置」移到标题行：独立一行会白占 19px（按钮高 26、文字仅 16），
        # 1440×900 的导出滚动就是被这类固定行挤出来的
        self._open_target_btn = QPushButton('打开位置')
        self._open_target_btn.setObjectName('ghost')
        self._open_target_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._open_target_btn.setToolTip(
            '在系统文件管理器里打开导出位置（已导出过则直接选中那份文件）')
        self._open_target_btn.clicked.connect(self._open_target_folder)
        self._open_target_btn.setEnabled(False)
        header.addWidget(self._open_target_btn)

        # 小窗（960×640）下导出设置天然放不下：内容套 PageScroll，控件保持自然
        # 高度、溢出走滚动，不再把「导出选中段」压成一条灰边。宽窗时内容小于
        # 视口，滚轮条隐藏，视觉与直排一致。
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        # 分组本身有边框，组间距 5px 已能分层；8px 在 1440×900 下是滚动的
        # 最后几十像素来源
        content_layout.setSpacing(3)
        self._export_content = content

        self._folder_list = QListWidget()
        self._folder_list.setObjectName('clipFolder')
        self._folder_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # 94→72：三个默认说话人仍完整可见，给设置区让出纵向空间
        self._folder_list.setMaximumHeight(72)
        self._folder_list.currentRowChanged.connect(
            lambda _row: self._on_target_scope_changed())
        content_layout.addWidget(self._folder_list)

        # 说话人管理（自定义命名 + 增删，目录即身份，素材随目录走）
        manage = QFrame()
        manage.setObjectName('clipSegment')
        manage_row = QHBoxLayout(manage)
        manage_row.setContentsMargins(3, 2, 3, 2)
        manage_row.setSpacing(3)
        self._speaker_rename_btn = QPushButton('重命名')
        self._speaker_add_btn = QPushButton('新增')
        self._speaker_remove_btn = QPushButton('删除')
        for button in (self._speaker_rename_btn, self._speaker_add_btn,
                       self._speaker_remove_btn):
            button.setObjectName('clipSegmentBtn')
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            manage_row.addWidget(button, 1)
        self._speaker_rename_btn.clicked.connect(self._rename_speaker)
        self._speaker_add_btn.clicked.connect(self._add_speaker)
        self._speaker_remove_btn.clicked.connect(self._remove_speaker)
        content_layout.addWidget(manage)

        segment = QFrame()
        segment.setObjectName('clipSegment')
        row = QHBoxLayout(segment)
        row.setContentsMargins(3, 2, 3, 2)
        row.setSpacing(3)
        self._purpose_buttons: list[QPushButton] = []
        for purpose in PURPOSE_FOLDERS:
            button = QPushButton(purpose)
            button.setObjectName('clipSegmentBtn')
            button.setCheckable(True)
            button.setChecked(purpose == self._purpose)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.clicked.connect(
                lambda _checked, name=purpose: self._select_purpose(name))
            self._purpose_buttons.append(button)
            row.addWidget(button, 1)
        content_layout.addWidget(segment)

        # 单行省略（全文自动进 tooltip）：折成两行在 1440×900 会把格式/命名
        # 推过滚动线
        self._purpose_hint = ElidedLabel(self._purpose_hint_text())
        self._purpose_hint.setObjectName('mutedLabel')
        content_layout.addWidget(self._purpose_hint)

        hint_row = QHBoxLayout()
        hint_row.setSpacing(4)
        self._speaker_hint = QLabel("")
        self._speaker_hint.setObjectName('mutedLabel')
        self._speaker_hint.setWordWrap(True)
        # 水平策略取 Ignored：省略宽度由布局给的剩余空间说了算，长路径不会
        # 反向把导出面板撑宽（撑宽会把三面板布局挤变形）
        self._speaker_hint.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        hint_row.addWidget(self._speaker_hint, 1)
        content_layout.addLayout(hint_row)

        fmt = QFrame()
        fmt.setObjectName('clipSegment')
        fmt_row = QHBoxLayout(fmt)
        fmt_row.setContentsMargins(3, 2, 3, 2)
        fmt_row.setSpacing(3)
        self._format_buttons: list[tuple[QPushButton, str]] = []
        precision_tip = ('视频 · 流复制：为不重编码，起点会对齐到关键帧，'
                         '可能比入点略早；需要精确切点请选 WAV · 音频')
        for label, value in (('视频 · 流复制', 'video'), ('WAV · 音频', 'wav')):
            button = QPushButton(label)
            button.setObjectName('clipSegmentBtn')
            button.setCheckable(True)
            button.setChecked(value == self._export_format)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setToolTip(precision_tip)
            button.clicked.connect(
                lambda _checked, name=value: self._select_format(name))
            self._format_buttons.append((button, value))
            fmt_row.addWidget(button, 1)
        content_layout.addWidget(fmt)

        # 精度说明压成单行（完整文案在两枚格式按钮的 tooltip）：两行折行
        # 在 1440×900 会把格式/命名/前缀一起挤到滚动线以下
        self._format_precision = ElidedLabel('流复制按关键帧对齐 · 精确切点选 WAV')
        self._format_precision.setObjectName('mutedLabel')
        self._format_precision.setToolTip(precision_tip)
        content_layout.addWidget(self._format_precision)

        # 命名：剪出来的素材按 `<前缀>-<序号>` 落名，预览给出下一个会被叫的名字
        naming = QFrame()
        naming.setObjectName('clipSegment')
        naming_row = QHBoxLayout(naming)
        naming_row.setContentsMargins(3, 2, 3, 2)
        naming_row.setSpacing(3)
        self._naming_buttons: list[tuple[QPushButton, str]] = []
        for label, value in (('自动编号', 'auto'), ('源文件名', 'source')):
            button = QPushButton(label)
            button.setObjectName('clipSegmentBtn')
            button.setCheckable(True)
            button.setChecked(value == self._export_naming)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.clicked.connect(
                lambda _checked, name=value: self._select_naming(name))
            self._naming_buttons.append((button, value))
            naming_row.addWidget(button, 1)
        content_layout.addWidget(naming)

        prefix_row = QHBoxLayout()
        prefix_row.setSpacing(4)
        self._prefix_label = QLabel('前缀')
        self._prefix_label.setObjectName('mutedLabel')
        prefix_row.addWidget(self._prefix_label)
        self._prefix_edit = QLineEdit(self._clip_prefix)
        self._prefix_edit.setObjectName('clipPrefix')
        # 最大宽而不是固定宽：小窗里导出面板要放得下（滚动条还要占 10px），
        # 宽窗仍按 118px 显示，观感不变。
        self._prefix_edit.setMaximumWidth(118)
        self._prefix_edit.setMinimumWidth(64)
        # 与分段按钮同高：默认 QLineEdit 高 35px，比同行按钮多出 6px
        self._prefix_edit.setMaximumHeight(29)
        # 边打字边预览，提交（失焦/回车）时才净化回写并落盘：打字过程中改写
        # 输入框内容会把光标顶走
        self._prefix_edit.setToolTip(
            '自动命名的前缀：素材按「前缀-序号」落名，序号按该目录已有文件顺延\n'
            '回车/失焦生效 · Esc 退出输入')
        self._prefix_edit.textChanged.connect(self._refresh_name_preview)
        self._prefix_edit.editingFinished.connect(self._on_prefix_committed)
        # 单键快捷键在输入框里应当照常打字，但 Esc 必须能退出输入焦点
        self._prefix_edit.installEventFilter(self)
        # 沿用源文件名时前缀没意义：禁用但不清空，切回自动编号还是原来那个
        self._prefix_edit.setEnabled(self._export_naming == 'auto')
        prefix_row.addWidget(self._prefix_edit, 1)
        # 前缀是持久化的：写脏了（手滑一大串字符、旧版残留）得有路子退回默认，
        # 不然用户只能去注册表/配置区里手改
        self._prefix_reset_btn = QPushButton('默认')
        self._prefix_reset_btn.setObjectName('ghost')
        self._prefix_reset_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._prefix_reset_btn.setToolTip('恢复默认前缀（raw-footage）')
        self._prefix_reset_btn.clicked.connect(self._reset_prefix)
        self._prefix_reset_btn.setEnabled(self._export_naming == 'auto')
        prefix_row.addWidget(self._prefix_reset_btn, 0)
        content_layout.addLayout(prefix_row)

        self._name_preview = QLabel("")
        self._name_preview.setObjectName('mutedLabel')
        self._name_preview.setWordWrap(False)
        self._name_preview.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        content_layout.addWidget(self._name_preview)

        self._export_scroll = PageScroll(content)
        # PageScroll 的 sizeHint 是 560×380（上游给页面级滚动定的）；横向若听它，
        # 导出面板会把播放器挤扁。横向改成 Ignored：宽度只认面板最小宽 268×scale，
        # 纵向保持 Expanding，溢出由滚动条承担。
        self._export_scroll.setSizePolicy(QSizePolicy.Policy.Ignored,
                                          QSizePolicy.Policy.Expanding)
        layout.addWidget(self._export_scroll, 1)

        # 状态/结果与主操作固定在滚动区外：小窗里设置项可滚动，
        # 「导出选中段」始终可见，不会再被压成一条灰边。
        # 详情行不再占版面（完整文案在 StatusChip tooltip）：它在 1440×900
        # 下把格式/命名/前缀一起推到了滚动线以下。保留对象供状态留痕与旧
        # 调用读取，但不加入任何布局、也不显示。
        self._status_detail = ElidedLabel("")
        self._status_detail.setObjectName('mutedLabel')
        self._status_detail.setVisible(False)
        # 最近一次导出的逐文件结果：可回查，直到下一次导出才替换
        self._export_summary = QLabel("")
        self._export_summary.setObjectName('mutedLabel')
        self._export_summary.setWordWrap(True)
        # 文件名列表再长也不让固定底栏吃掉主操作：超出部分进 tooltip
        self._export_summary.setMaximumHeight(54)
        self._export_summary.setVisible(False)
        layout.addWidget(self._export_summary)

        self._export_btn = QPushButton('导出选中段')
        self._export_btn.setObjectName('primary')
        self._export_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._export_btn.setToolTip('导出选中段（Ctrl+E）')
        self._export_btn.clicked.connect(self._export_selected)
        self._tools.append((self._export_btn, 'export', 'on_accent'))
        layout.addWidget(self._export_btn)
        self._export_all_btn = QPushButton('导出勾选段')
        self._export_all_btn.setObjectName('ghost')
        self._export_all_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._export_all_btn.setToolTip(
            '依次导出台词表「导出」列勾选的片段；零勾选时拒绝')
        self._export_all_btn.clicked.connect(self._export_all_segments)
        self._tools.append((self._export_all_btn, 'export_all', 'accent'))
        layout.addWidget(self._export_all_btn)
        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setVisible(False)
        theme.apply_style(self._progress, theme.progress_qss())
        # 取消与进度同一行：只占横向空间，不把固定底栏再加高
        progress_row = QHBoxLayout()
        progress_row.setSpacing(6)
        progress_row.addWidget(self._progress, 1)
        self._export_cancel_btn = QPushButton('取消')
        self._export_cancel_btn.setObjectName('ghost')
        self._export_cancel_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._export_cancel_btn.setToolTip('取消导出：保留已写完的文件，删除当前半成品')
        self._export_cancel_btn.setVisible(False)
        self._export_cancel_btn.clicked.connect(self._cancel_export)
        progress_row.addWidget(self._export_cancel_btn, 0)
        layout.addLayout(progress_row)
        return panel, layout, header, title

    def _build_timeline_panel(self) -> QWidget:
        panel, layout, header, _title = self._panel('时间轴')
        self._summary_chip = self._chip('共 0 段（0 段有台词） · 00:00.00')
        header.addWidget(self._summary_chip)
        # 「时间轴 / 台词表」分段切换与帮助角标同排：只占标题行横向空间，
        # 不加一行正文高度。两视图共享同一个模型，切换不改选中/播放。
        self._view_switch = QFrame()
        self._view_switch.setObjectName('clipSegment')
        view_row = QHBoxLayout(self._view_switch)
        view_row.setContentsMargins(1, 1, 1, 1)
        view_row.setSpacing(0)
        self._view_buttons: dict[str, QPushButton] = {}
        for key, label, tip in (
                ('timeline', '时间轴', '按切点精修：修剪、分割、平移'),
                ('script', '台词表', '一段一条台词：编辑台词、勾选导出、单段试听')):
            button = QPushButton(label)
            button.setObjectName('clipViewBtn')
            button.setCheckable(True)
            button.setChecked(key == self._clip_view)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setToolTip(tip)
            button.clicked.connect(
                lambda _checked, name=key: self._select_clip_view(name))
            self._view_buttons[key] = button
            view_row.addWidget(button)
        header.addWidget(self._view_switch)
        # 快捷键/手势全文收进标题行帮助角标：悬停看 tooltip、点开看完整说明。
        # 放在标题行不占正文高度；时间轴自身 tooltip 仍保留一份速查。
        self._timeline_help = HelpBadge("")
        header.addWidget(self._timeline_help)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(4)
        self._split_btn = self._tool_button('split', '在播放头处分割选中段（S）',
                                            self._split_center)
        self._trim_left_btn = self._tool_button('trim_left',
                                                '向左裁剪：丢弃播放头左侧',
                                                self._trim_left)
        self._trim_right_btn = self._tool_button('trim_right',
                                                 '向右裁剪：丢弃播放头右侧',
                                                 self._trim_right)
        self._delete_btn = self._tool_button('trash', '删除选中段（Del）',
                                             self._delete_selected)
        for button in (self._split_btn, self._trim_left_btn,
                       self._trim_right_btn, self._delete_btn):
            toolbar.addWidget(button)
        toolbar.addSpacing(10)
        self._undo_btn = self._tool_button('undo', '撤销（Ctrl+Z）', self._undo)
        self._redo_btn = self._tool_button('redo', '重做（Ctrl+Y）', self._redo)
        toolbar.addWidget(self._undo_btn)
        toolbar.addWidget(self._redo_btn)
        toolbar.addSpacing(10)
        self._autocut_btn = self._tool_button('autocut',
                                              '按静音检测语音段，人工勾选后应用',
                                              self._detect_silence)
        toolbar.addWidget(self._autocut_btn)
        toolbar.addSpacing(10)
        self._zoom_out_btn = self._tool_button('zoom_out', '缩小（-）',
                                               self._timeline.zoom_out)
        self._zoom_in_btn = self._tool_button('zoom_in', '放大（+）',
                                              self._timeline.zoom_in)
        self._fit_btn = self._tool_button(
            'fit', '适应窗口（长素材最大 400ms/px）（F）', self._fit_timeline)
        self._zoom_slider = ScrollSafeSlider(Qt.Orientation.Horizontal)
        self._zoom_slider.setObjectName('clipZoom')
        self._zoom_slider.setRange(0, 100)
        self._zoom_slider.setValue(50)
        self._zoom_slider.setFixedWidth(150)
        self._zoom_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._zoom_slider.valueChanged.connect(self._on_zoom_slider)
        toolbar.addWidget(self._zoom_out_btn)
        toolbar.addWidget(self._zoom_slider)
        toolbar.addWidget(self._zoom_in_btn)
        toolbar.addSpacing(6)
        toolbar.addWidget(self._fit_btn)
        toolbar.addStretch(1)
        self._zoom_label = self._chip()
        toolbar.addWidget(self._zoom_label)
        layout.addLayout(toolbar)

        # 静音切句确认条：候选段必须人工勾选后"应用"才写进模型
        self._autocut_bar = QFrame()
        self._autocut_bar.setObjectName('clipSegment')
        bar = QHBoxLayout(self._autocut_bar)
        bar.setContentsMargins(10, 5, 8, 5)
        bar.setSpacing(8)
        self._autocut_label = QLabel('检测到 0 个语音段，已勾 0 个')
        self._autocut_label.setObjectName('mutedLabel')
        bar.addWidget(self._autocut_label, 1)
        self._autocut_apply = QPushButton('应用勾选')
        self._autocut_apply.setObjectName('ghost')
        self._autocut_apply.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._autocut_apply.clicked.connect(self._apply_proposals)
        self._autocut_cancel = QPushButton('取消')
        self._autocut_cancel.setObjectName('ghost')
        self._autocut_cancel.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._autocut_cancel.clicked.connect(self._cancel_proposals)
        bar.addWidget(self._autocut_apply)
        bar.addWidget(self._autocut_cancel)
        self._autocut_bar.setVisible(False)
        layout.addWidget(self._autocut_bar)

        self._clip_stack = QStackedWidget()
        self._clip_stack.addWidget(self._timeline)
        self._script_table = ClipScriptTable(
            timecode=self._format_tc, duration=format_clock)
        self._script_table.seek_requested.connect(self._on_script_seek)
        self._script_table.play_requested.connect(self.play_segment)
        self._script_table.selection_changed.connect(
            self._on_script_selection_changed)
        self._script_table.text_committed.connect(self._refresh_clip_state)
        self._script_table.export_toggled.connect(self._refresh_clip_state)
        self._script_table.toggle_play_requested.connect(self._toggle_play)
        self._clip_stack.addWidget(self._script_table)
        layout.addWidget(self._clip_stack, 1)

        hint = QLabel('空格 播放 · S/Ctrl+B 分割 · Del 删除 · ←/→ 逐帧 · '
                      'Shift+←/→ 1 秒 · ↑/↓ 切点 · I/O 选区 · Alt+X 取消 · '
                      'Ctrl+Z/Y 撤销/重做 · Ctrl+E 导出 · +/- 缩放 · F 适应\n'
                      '拖两端修剪 · 空档拖拽新建 · 拖动中间平移 · '
                      'Ctrl 临时脱吸 · Ctrl+滚轮缩放')
        hint.setObjectName('mutedLabel')
        hint.setWordWrap(True)
        hint.setAlignment(Qt.AlignmentFlag.AlignRight)
        # 两行提示从版面收进时间轴 tooltip：它们占掉的 32px 会把上排压薄，
        # 1440×900 下正是导出设置出现滚动的直接原因。悬停时间轴仍可查到。
        hint.setVisible(False)
        self._shortcut_hint = hint
        # 帮助角标＝键盘两行 + 时间轴已有鼠标手势速查；时间轴 tooltip 仍保留
        self._timeline_help.set_help_text(
            hint.text() + '\n\n' + self._timeline.toolTip())
        self._timeline.setToolTip(self._timeline.toolTip() + '\n' + hint.text())
        layout.addWidget(hint)
        return panel

    # ---------------------------------------------------------------- 素材库

    def _add_videos(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, '导入', '',
            'Video (*.mp4 *.mov *.mkv *.avi *.webm *.wav)')
        for name in files:
            self.import_video(Path(name))

    def import_video(self, path: Path) -> None:
        """编程入口（测试/拖拽扩展用）。探测后台化：入队即返回，并发但保序。"""
        target = Path(path)
        key = str(target).casefold()
        # say no to perv. 同一个文件反复拖入/点开会重复建卡片、重复抽帧；
        # 已在列表里就直接聚焦到那一行，重复探测不做第二次
        if key in self._probe_seen:
            self._focus_asset(key)
            return
        self._probe_seen.add(key)
        self._probe_seq += 1
        self._probe_pending += 1
        self._refresh_import_hint()
        self._probe_pool.submit(
            lambda seq=self._probe_seq, item=target: self._probe_work(seq, item))

    def _focus_asset(self, key: str) -> None:
        for row, asset in enumerate(self._assets):
            if str(asset.path).casefold() == key:
                self._asset_list.setCurrentRow(row)
                return

    def _probe_work(self, seq: int, path: Path) -> None:
        """单个素材的探测：结果带序号回传，由 GUI 线程按序号重排。"""
        try:
            asset, error = probe_video(path), ""
        # say no to perv. 这里曾只接 (OSError, ValueError)：ffprobe 超时抛的是
        # TimeoutExpired，接不住就把探测线程整条带走，队列里剩下的素材永远
        # 没人处理（导入静默半途而废）。工作线程边界一律宽容接住
        except Exception as exc:  # noqa: BLE001
            asset, error = None, str(exc)
        self._probe_ready.emit(seq, str(path), asset, error)

    @Slot(int, str, object, str)
    def _on_probe_ready(self, seq: int, path: str, asset: object,
                        error: str) -> None:
        self._probe_pending = max(0, self._probe_pending - 1)
        self._probe_buffer[seq] = (path, asset, error)
        # 并发探测完成顺序不定：按序号连续段依次落列表，拖入顺序就是列表顺序
        while self._probe_next in self._probe_buffer:
            item_path, item_asset, item_error = self._probe_buffer.pop(
                self._probe_next)
            self._probe_next += 1
            self._on_probe_result(item_path, item_asset, item_error)
        self._refresh_import_hint()

    def _on_probe_result(self, path: str, asset: object, error: str) -> None:
        if error or not isinstance(asset, VideoAsset):
            self._probe_seen.discard(str(path).casefold())
            self._report_error(
                '导入失败',
                '无法导入「%s」：%s' % (Path(path).name,
                                       (error or '未知错误')[-200:]),
                '确认文件未损坏且为受支持的音视频格式，再重新导入。',
                detail=str(path))
            return
        self._assets.append(asset)
        row = len(self._assets) - 1
        card = MediaCard(asset)
        card.set_scale(self._scale)
        item = QListWidgetItem()
        item.setSizeHint(card.sizeHint())
        item.setData(Qt.ItemDataRole.UserRole, row)
        self._asset_list.addItem(item)
        self._asset_list.setItemWidget(item, card)
        self._cards[row] = card
        self._apply_asset_filter()
        self._refresh_import_hint()
        # 必须先标记"在飞"再切选中：setCurrentRow 会同步触发选中回调，晚一步
        # 标记就又补一次全片解码
        self._preview_inflight.add(row)
        self._asset_list.setCurrentRow(self._asset_list.count() - 1)
        self._strip_queue[row] = asset
        self._flush_strip_queue()

    def _flush_strip_queue(self) -> None:
        """把攒下的素材压成一条 ffmpeg 出胶片带。

        攒批时机：这批探测已全部落地（末尾那条一到就 flush，冷导入只等
        一次出图），或攒到上限先走一波，免得超大导入把最后几张封面拖太久。
        单条素材立刻出图，交互路径不因攒批而变慢。
        """
        if not self._strip_queue:
            return
        if self._probe_pending > 0 and len(self._strip_queue) < _STRIP_BATCH_MAX:
            return
        batch = self._strip_queue
        self._strip_queue = {}
        self._preview_pool.submit(
            lambda items=batch: self._preview_work(items))

    def _preview_work(self, batch: dict[int, VideoAsset]) -> None:
        """一条抽帧同时出这批素材的胶片带与封面：胶片带第 0 帧即封面。

        坏素材不连坐：批量命令失败或个别图缺失时由服务层逐素材回退，回退也
        失败的（无视频轨/纯音频）再退单帧封面，封面拿不到就留空。
        """
        paths = [(asset.path, asset.duration_ms) for asset in batch.values()]
        try:
            done, failed = make_filmstrips_batch(paths, _THUMB_DIR)
        except Exception as exc:  # noqa: BLE001  后台边界：整批都没出图
            done, failed = {}, {asset.path: str(exc) for asset in batch.values()}
        for row, asset in batch.items():
            strip = done.get(asset.path)
            if strip is not None:
                self._preview_ready.emit(str(asset.path), str(strip),
                                         filmstrip_frames(asset.duration_ms))
                continue
            if asset.path in failed:
                _LOGGER.error("clip filmstrip failed (%s): %s", asset.path,
                              failed[asset.path])
            try:
                thumb = make_thumbnail(asset.path, _THUMB_DIR)
            except Exception:  # noqa: BLE001  纯音频素材本来就没有封面
                thumb = None
            # 失败也要回一次：否则这一行永远留在"在飞"集合里
            self._preview_ready.emit(str(asset.path),
                                     str(thumb) if thumb else "", 0)

    @Slot(str, str, int)
    def _on_preview_ready(self, asset_path: str, path: str, frames: int) -> None:
        # 按路径回查当前行号：移除素材引起的行号重排不会把旧结果错位到别家
        row = next((index for index, asset in enumerate(self._assets)
                    if str(asset.path) == asset_path), -1)
        if row < 0:
            return
        self._preview_inflight.discard(row)
        if path:
            self._store_preview(row, path, frames)
            self._sweep_thumb_dir()
        card = self._cards.get(row)
        pixmap = QPixmap(path)
        if pixmap.isNull():
            return
        if frames > 0:
            if row == self._current_row:
                self._timeline.set_filmstrip(pixmap, frames)
            if card is not None:
                width = max(1, pixmap.width() // max(1, frames))
                card.set_thumbnail(pixmap.copy(0, 0, width, pixmap.height()))
        elif card is not None:
            card.set_thumbnail(pixmap)

    def _on_asset_selected(self, row: int) -> None:
        if not 0 <= row < len(self._assets):
            return
        self._clear_preview_stop()  # 换素材即结束上一段的单段试听
        # 换素材即撤下上一段素材的拖动预览格，别把 A 的画面留在 B 的舞台上
        self._hide_scrub_preview()
        # 选区与模型一样按行号留档：切走前收进字典，切回来后恢复
        if 0 <= self._current_row < len(self._assets) and self._current_row != row:
            self._regions[self._current_row] = (self._region_in, self._region_out)
        for index, card in self._cards.items():
            card.set_active(index == row)
        # 检测中切素材：先让旧任务停下，结果回来时按冻结归属丢弃并提示
        if self._silence_busy() and row != self._silence_row:
            self._silence_switched = True
            if self._silence_cancel is not None:
                self._silence_cancel.set()
        self._current = self._assets[row]
        self._current_row = row
        self._player_error_source = ""  # 换素材后允许重新报播放错误
        # 换素材可能换容器后缀（.mp4 ↔ .mkv），命名预览跟着更新
        self._refresh_name_preview()
        model = self._models.get(row)
        if model is None:
            model = ClipTimelineModel(self._current.duration_ms)
            model.selected = 0
            self._models[row] = model
        self._model = model
        self._timeline.set_model(self._model)
        self._timeline.set_fps(self._current.fps)
        self._update_frame_tooltips()
        # 看过的素材直接回放缓存：不等后台任务，切换是瞬时的
        self._timeline.set_peaks(_cache_get(self._wave_cache, row) or ())
        cached = _cache_get(self._preview_cache, row)
        if cached is None:
            self._timeline.set_filmstrip(None, 0)
        else:
            pixmap = QPixmap(cached[0])
            if not pixmap.isNull():
                self._timeline.set_filmstrip(pixmap, cached[1])
        self._timeline.clear_proposals()
        self._autocut_bar.setVisible(False)
        self._region_in, self._region_out = self._regions.get(row, (None, None))
        self._sync_region()
        self._player_title.setText('播放器 · %s' % self._current.path.name)
        self._clock_right.setText(self._format_tc(self._current.duration_ms))
        self._clock_left.setText(self._format_tc(0))
        self._scrub.setRange(0, self._current.duration_ms)
        self._scrub.setValue(0)
        self._player.setSource(QUrl.fromLocalFile(str(self._current.path)))
        self._player.pause()
        if row not in self._wave_cache:
            # say no to perv. 曾用普通闭包桥接 worker 信号——闭包无 QObject 上下文，
            # 回调在发射线程（工作线程）直连执行，等于从后台线程摸 QWidget；
            # 直连页面方法（GUI 线程 QObject）后 AutoConnection 自动 queued。
            # 时长由探测结果带进来，省掉 worker 内部再跑一次 ffprobe
            worker = WaveformWorker(str(self._current.path),
                                    self._current.path,
                                    self._current.duration_ms)
            worker.finished.connect(self._on_waveform)
            self._wave_worker = worker
            self._request_waveform(worker)
        if cached is None:
            self._request_filmstrip(self._current)
        self._refresh_clip_state()
        # 换素材立即换表：别让 120ms 合并窗口里的点击落到上一条素材的模型上
        self._refresh_script_table()

    # ---------------------------------------------------------------- 行缓存

    def _store_wave(self, row: int, peaks: tuple[tuple[float, float], ...]) -> None:
        """按行留档波形包络：有界 LRU，超出容量挤掉最久未用的行。"""
        if row < 0:
            return
        self._wave_cache.store(row, peaks)

    def _store_preview(self, row: int, path: str, frames: int) -> None:
        """按行留档胶片带/封面：有界 LRU，被挤掉的行连派生图一起删。"""
        if row < 0 or not path:
            return
        previous = self._preview_cache.get(row)
        for _evicted_row, (stale_path, _stale_frames) in \
                self._preview_cache.store(row, (path, frames)):
            self._discard_thumb(stale_path)
        if previous is not None and previous[0] and previous[0] != path:
            self._discard_thumb(previous[0])

    def _discard_thumb(self, path: str) -> None:
        """删除不再被任何行引用的缩略图/胶片带文件（失败不打断界面）。"""
        if not path:
            return
        try:
            normalized = str(Path(path).resolve()).casefold()
            still_used = any(
                cached[0] and str(Path(cached[0]).resolve()).casefold() == normalized
                for cached in self._preview_cache.values())
            if still_used:
                return
            Path(path).unlink(missing_ok=True)
        except OSError:
            pass

    def _sweep_thumb_dir(self, *, force: bool = False) -> None:
        """缩略图目录有界：只删不被任何行缓存引用的旧图。

        行缓存淘汰时已即时删文件，这里兜住历史遗留（上次运行留下的孤儿）
        与出图失败产生的多余产物；引用检查保证正在用的图不被扫走。
        """
        now = time.monotonic()
        if not force:
            if now - self._thumb_sweep_at < _THUMB_SWEEP_INTERVAL_S:
                return
        self._thumb_sweep_at = now
        try:
            files = [path for path in _THUMB_DIR.iterdir() if path.is_file()]
        except OSError:
            return
        if len(files) <= _THUMB_MAX_FILES:
            return
        referenced = {
            str(Path(cached[0]).resolve()).casefold()
            for cached in self._preview_cache.values() if cached[0]}
        try:
            files.sort(key=lambda path: path.stat().st_mtime_ns)
        except OSError:
            return
        for stale in files[:len(files) - _THUMB_MAX_FILES]:
            try:
                if str(stale.resolve()).casefold() in referenced:
                    continue
                stale.unlink()
            except OSError:
                continue

    def _request_waveform(self, worker: WaveformWorker) -> None:
        """波形解码 latest-wins：只为"最终停留"的那条素材解音频。

        批量导入会依次自动选中每一行，逐行解一遍音频等于给所有素材都跑一次
        全片解码，而屏幕上只需要最后一条。目标被更新时排队中的旧任务直接放弃。
        """
        self._wave_target = worker.clip_id
        self._wave_rows[worker.clip_id] = self._current_row
        self._wave_pool.submit(
            lambda item=worker: self._wave_work(item))

    def _wave_work(self, worker: WaveformWorker) -> None:
        if self._wave_target != worker.clip_id:
            return  # 已被更新的目标取代：不白跑一次全片解码
        try:
            worker.run()
        except Exception as error:  # noqa: BLE001  后台边界：转日志，不拖死池
            _LOGGER.error("waveform failed: %s", error)

    def _on_waveform(self, clip_id: str, duration_ms: int, waveform: object,
                     error: str) -> None:
        _ = duration_ms
        if error or waveform is None or self._current is None:
            return
        envelope = cast(WaveformEnvelope, waveform)
        # say no to perv. worker 回传的是 WaveformEnvelope（无 __iter__），
        # tuple() 必抛 TypeError、波形永不显示——0 层即全时长峰值层，直接上屏
        peaks = envelope.levels[0]
        row = self._wave_rows.get(clip_id, -1)
        if row >= 0:
            # 先留档再判时效：哪怕结果回来时用户已经切走，这份解码也不白做
            self._store_wave(row, peaks)
        # 时效校验：过期结果不上屏，防快速连点时波形串台
        if str(self._current.path) != clip_id or row != self._current_row:
            return
        self._timeline.set_peaks(peaks)

    # ---------------------------------------------------------------- 胶片带

    def _request_filmstrip(self, asset: VideoAsset) -> None:
        """后台抽整条接触表：一次 ffmpeg 出图，时间轴缩放时零重抽。"""
        # say no to perv. 导入即选中时预览任务往往还在解码全片，这里再请求一次
        # 会让同一条素材被完整解码两遍——有在飞任务就交给它，结果回到当前行
        # 会自动上屏
        if self._current_row in self._preview_inflight:
            return
        self._strip_token += 1
        self._timeline.set_filmstrip(None, 0)
        self._strip_thread = threading.Thread(
            target=self._strip_work, args=(self._strip_token, asset),
            name='video-filmstrip', daemon=True)
        self._strip_thread.start()

    def _strip_work(self, token: int, asset: VideoAsset) -> None:
        try:
            strip = make_filmstrip(asset.path, _THUMB_DIR,
                                   duration_ms=asset.duration_ms)
        except (OSError, RuntimeError, ValueError) as exc:
            # 胶片带是观感增强项：失败退回纯色轨，不打断剪辑
            _LOGGER.error("clip filmstrip failed (%s): %s", asset.path, exc)
            return
        self._strip_ready.emit(token, str(asset.path), str(strip),
                               filmstrip_frames(asset.duration_ms))

    @Slot(int, str, str, int)
    def _on_strip_ready(self, token: int, asset_path: str,
                        strip_path: str, frames: int) -> None:
        # fix D1: 令牌只证明「没有更新的请求」，不证明这条结果属于当前行。
        # 切回已缓存素材时不会新发请求、令牌不前进，只按令牌写当前行会把
        # A 的胶片带盖到 B 的缓存上——按素材路径回查行号（同 _on_preview_ready）
        row = next((index for index, asset in enumerate(self._assets)
                    if str(asset.path) == asset_path), -1)
        if row < 0:
            return  # 素材已移除：结果作废，不落到别人行上
        pixmap = QPixmap(strip_path)
        if pixmap.isNull():
            return
        # 先按归属行留档（切走再切回可复用），再判是否给当前行上屏
        self._store_preview(row, strip_path, frames)
        self._sweep_thumb_dir()
        if token == self._strip_token and row == self._current_row:
            self._timeline.set_filmstrip(pixmap, frames)

    # ---------------------------------------------------------------- 拖动预览

    def _show_scrub_preview(self, position_ms: int) -> bool:
        """擦洗时在舞台上贴缓存胶片带的当前格：不跑 ffmpeg，也不真正 seek。

        `docs/frontend_m5_trainflow.md` §10.8 实测：60Hz 连发 `setPosition`
        会被 Qt Multimedia 取消/合并，拖动期窗口基本不出新帧；正确做法是
        拖动只换静态帧、松手再寻址。帧号换算与时间轴绘制同一条线性映射
        （`filmstrip_cell_index`），所以预览格和轨道上那一格永远对得上。

        没有缓存（胶片带还在抽 / 纯音频 / PNG 读不出来）返回 False，屏幕
        继续显示原生视频的上一帧——预览是观感增强项，缺它不阻塞、不报错。
        """
        row = self._current_row
        if row < 0 or self._current is None:
            return False
        cached = _cache_get(self._preview_cache, row)
        if cached is None:
            return False
        path, frames = cached
        if frames <= 0:
            return False
        pixmap = QPixmap(path)
        if pixmap.isNull():
            return False
        index = filmstrip_cell_index(position_ms, self._current.duration_ms,
                                     frames)
        label = self._preview_image
        target = label.size()
        key = (path, index, target.width(), target.height())
        scaled = self._scrub_preview_image
        if key != self._scrub_preview_key or scaled is None:
            cell = filmstrip_cell(pixmap, frames, index)
            if cell.isNull():
                return False
            # 按舞台等比缩放：黑底 QFrame 兜住留白，不拉伸变形
            if target.width() > 0 and target.height() > 0:
                cell = cell.scaled(
                    target, Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation)
            self._scrub_preview_key = key
            self._scrub_preview_image = cell
            scaled = cell
        label.setPixmap(scaled)
        self._stage_stack.setCurrentWidget(label)
        return True

    def _hide_scrub_preview(self) -> None:
        """切回原生视频（只在真的显示过预览时动栈，省一次无谓的窗口切换）。"""
        if self._stage_stack.currentWidget() is not self._video_widget:
            self._stage_stack.setCurrentWidget(self._video_widget)
        self._scrub_preview_key = ("", -1, 0, 0)
        self._scrub_preview_image = None
        self._preview_image.clear()

    # ---------------------------------------------------------------- 播放

    def _toggle_play(self) -> None:
        self._clear_preview_stop()
        # 播放要的是原生视频帧：万一预览栈还停在上一次拖动的静态图上，先切回
        self._hide_scrub_preview()
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
        else:
            self._player.play()

    def _jump_end(self) -> None:
        if self._model is not None:
            self._timeline.seek(self._model.duration_ms)

    def _fps(self) -> float | None:
        """当前素材帧率；旧清单/探测失败时为 None。"""
        return self._current.fps if self._current is not None else None

    def _format_tc(self, ms: int) -> str:
        """页面详细时码：有 fps 用真帧号，无 fps 回退 HH:MM:SS.CC。"""
        return format_tc(ms, self._fps())

    def _frame_ms(self) -> int:
        """一帧的毫秒数：按探测帧率折算；帧率未知回退 1/30s（近似帧）。"""
        fps = self._fps()
        rate = fps if fps is not None and fps > 0 else _FALLBACK_FPS
        return max(1, round(1000.0 / rate))

    def _update_frame_tooltips(self) -> None:
        fps = self._fps()
        suffix = '' if fps is not None and fps > 0 else '，近似 30fps'
        self._prev_btn.setToolTip('上一帧（←%s）' % suffix)
        self._next_btn.setToolTip('下一帧（→%s）' % suffix)

    def _nudge_frames(self, direction: int) -> None:
        if self._model is None:
            return
        self._timeline.nudge(direction * self._frame_ms())

    def _toggle_mute(self) -> None:
        self._audio_output.setMuted(not self._audio_output.isMuted())
        self._refresh_icons()

    def _on_speed_changed(self, index: int) -> None:
        speed = self._speed_combo.itemData(index)
        if speed is not None:
            self._player.setPlaybackRate(float(speed))

    def _on_timeline_gesture_started(self) -> None:
        """时间轴按下：暂停播放，记住原播放态，手势结束后再恢复。

        播放中拖动播放头/修边时，positionChanged 每 tick 都会把播放头写回；
        只靠 `_on_position_changed` 的判空挡不住"手一松就跳回去"。按下即
        暂停最简单可靠，恢复时机见 `_on_timeline_gesture_finished`。
        """
        self._clear_preview_stop()  # 手动操作接管播放，单段试听终点作废
        self._resume_after_gesture = (
            self._player.playbackState()
            == QMediaPlayer.PlaybackState.PlayingState)
        if self._resume_after_gesture:
            self._player.pause()

    def _on_timeline_gesture_finished(self) -> None:
        # 手势结束：切回原生视频（拖动期的静态预览就此退场），再按原态恢复播放
        self._hide_scrub_preview()
        resume, self._resume_after_gesture = self._resume_after_gesture, False
        # 与滑条松手同一语义：恢复播放前先把挂起的寻址落地，别从旧位置开播
        self._flush_pending_seek()
        if resume:
            self._player.play()
        if self._script_refresh_pending:
            # 手势中挂起的台词表重建现在补上：拖动时每帧重建会把滚动抖掉
            self._refresh_script_table()

    # ---------------------------------------------------------------- 台词表视图

    def _select_clip_view(self, name: str) -> None:
        """时间轴 / 台词表切换：同一模型的双视图，不碰播放器与选中。"""
        if name not in ('timeline', 'script'):
            return
        self._clip_view = name
        for key, button in self._view_buttons.items():
            button.setChecked(key == name)
        self._clip_stack.setCurrentWidget(
            self._timeline if name == 'timeline' else self._script_table)
        if name == 'script':
            self._refresh_script_table()

    def _schedule_script_refresh(self) -> None:
        """合并刷新：手势中挂起，其余改动 120ms 一次。"""
        if not hasattr(self, '_script_table'):
            return
        if self._timeline.is_gesture_active():
            self._script_refresh_pending = True
            return
        self._script_refresh_timer.start()

    def _refresh_script_table(self) -> None:
        self._script_refresh_timer.stop()
        if self._timeline.is_gesture_active():
            # 合并窗口可能早于手势开始：拖动中照样不重建，松手后补
            self._script_refresh_pending = True
            return
        self._script_refresh_pending = False
        if not hasattr(self, '_script_table'):
            return
        self._script_table.set_model(self._model)

    def _on_script_seek(self, start_ms: int) -> None:
        """点台词表某行：播放头到该段起点，只寻址不播放。"""
        if self._model is None:
            return
        self._timeline.seek(start_ms)

    def _on_script_selection_changed(self) -> None:
        # 表格已写回 model.selected；这里只同步时间轴与摘要，不反向重建表格
        self._timeline.update()
        self._refresh_clip_state()

    def _clear_preview_stop(self) -> None:
        self._preview_start_ms = None
        self._preview_stop_ms = None
        self._preview_armed = False

    def play_segment(self, start_ms: int, end_ms: int) -> None:
        """单段试听：寻址到入点播放，到出点自动暂停（▶ 按钮走这里）。"""
        if self._model is None or self._current is None:
            return
        start = max(0, min(self._model.duration_ms, int(start_ms)))
        end = max(start, min(self._model.duration_ms, int(end_ms)))
        if end <= start:
            return
        # 单段试听要出视频帧：清掉拖动预览留在舞台上的静态图
        self._hide_scrub_preview()
        self._timeline.seek(start, emit=False)
        self._apply_player_seek(start)
        # 先定位再挂区间：旧位置事件不得把这次试听当场停下
        self._preview_start_ms = start
        self._preview_stop_ms = end
        self._preview_armed = False
        self._player.play()

    def _on_position_changed(self, position_ms: int) -> None:
        if self._preview_stop_ms is not None:
            start = (self._preview_start_ms
                     if self._preview_start_ms is not None else 0)
            if position_ms >= self._preview_stop_ms and self._preview_armed:
                self._clear_preview_stop()
                self._player.pause()
            elif start - 100 <= position_ms < self._preview_stop_ms:
                # 只有真的进入区间才武装：seek 落地前的位置事件不算
                self._preview_armed = True
        if self._model is None:
            return
        if self._timeline.is_gesture_active():
            # 手势期间播放器位置只更新时钟/滑条，绝不写回模型：
            # 播放头由当前拖动决定，不能被每 tick 的 positionChanged 抢走
            self._clock_left.setText(self._format_tc(position_ms))
            if not self._scrubbing:
                self._scrub.setValue(position_ms)
            return
        self._model.seek(position_ms)
        self._timeline.reveal_playhead()
        self._timeline.update()
        self._clock_left.setText(self._format_tc(position_ms))
        if not self._scrubbing:
            self._scrub.setValue(position_ms)

    def _on_scrub_pressed(self) -> None:
        """滑条按下：记原播放态并暂停，拖动期间只换预览图（松手才真 seek）。"""
        self._clear_preview_stop()  # 手动操作接管播放，单段试听终点作废
        self._resume_after_scrub = (
            self._player.playbackState()
            == QMediaPlayer.PlaybackState.PlayingState)
        if self._resume_after_scrub:
            self._player.pause()
        self._scrubbing = True

    def _on_scrub_moved(self, position_ms: int) -> None:
        self._clear_preview_stop()
        self._clock_left.setText(self._format_tc(position_ms))
        self._timeline.seek(position_ms, emit=False)
        self._show_scrub_preview(position_ms)

    def _on_scrub_released(self) -> None:
        self._scrubbing = False
        # 先切回原生视频再寻址：反过来的话新帧会先落到隐藏的预览栈上
        self._hide_scrub_preview()
        resume, self._resume_after_scrub = self._resume_after_scrub, False
        self._on_timeline_seek(int(self._scrub.value()))
        # fix D2: 松手那次寻址可能落进 120ms 合并窗口被挂起，而 play() 是
        # 同步的——不先 flush 就会从旧位置开播。播放前必须把寻址落地
        self._flush_pending_seek()
        if resume:
            self._player.play()

    def _flush_pending_seek(self) -> None:
        """把 120ms 合并窗口里挂着的寻址立刻落地（松手/恢复播放前）。"""
        timer = self._seek_timer
        if timer is not None and timer.isActive():
            timer.stop()
            self._apply_player_seek(self._throttled_seek_ms)

    def _on_timeline_seek(self, position_ms: int) -> None:
        """时间轴 → 播放器寻址：120ms 合并节流（尾随定时器保证最后一跳不丢）。

        正常路径一次手势只有一次寻址；这里是兜底——任何上游把寻址按 move
        频率连发（如未来新增的拖拽源），QMediaPlayer 的异步重解码也不至于
        排队造成预览滞后。键盘步进间隔通常 ≥120ms，几乎不受影响。
        """
        self._clear_preview_stop()  # 新寻址一律结束单段试听
        if self._timeline.is_gesture_active():
            # 时间轴拖动：预览图跟手换格，真正的解码寻址仍走下面的 120ms 合并
            # （不是每 move 一次 setPosition）。时钟跟着拖动走，别让画面/读数打架。
            self._show_scrub_preview(position_ms)
            self._clock_left.setText(self._format_tc(position_ms))
        now = time.monotonic()
        elapsed = now - self._last_seek_at
        self._last_seek_at = now
        if self._seek_timer is None:
            self._seek_timer = QTimer(self)
            self._seek_timer.setSingleShot(True)
            self._seek_timer.setInterval(SEEK_THROTTLE_MS)
            self._seek_timer.timeout.connect(
                lambda: self._apply_player_seek(self._throttled_seek_ms))
        if elapsed * 1000.0 >= SEEK_THROTTLE_MS:
            self._seek_timer.stop()
            self._apply_player_seek(position_ms)
            return
        self._throttled_seek_ms = position_ms
        self._seek_timer.start()

    def _apply_player_seek(self, position_ms: int) -> None:
        self._player.setPosition(position_ms)
        self._clock_left.setText(self._format_tc(position_ms))
        if not self._scrubbing:
            self._scrub.setValue(position_ms)

    # ---------------------------------------------------------------- 剪辑态

    def _refresh_clip_state(self) -> None:
        """模型 → UI：入出点、时长、摘要芯片、按钮可用性。"""
        has_model = self._model is not None
        segment = self._model.selected_segment if has_model else None
        for button in (self._zoom_in_btn, self._zoom_out_btn, self._fit_btn):
            button.setEnabled(has_model)
        # 分割/裁剪/删除都要求播放头落在选中段内部：不满足就禁用，
        # 键盘路径再补一句状态，避免按下后无声失败。
        inside = (has_model and segment is not None
                  and segment.start_ms < self._model.playhead_ms < segment.end_ms)
        for button in (self._split_btn, self._trim_left_btn,
                       self._trim_right_btn):
            button.setEnabled(inside)
        # 删除只要求有选中段：播放头在段外时仍能删（门控只对切点类动作有意义）
        self._delete_btn.setEnabled(segment is not None)
        self._zoom_slider.setEnabled(has_model)
        self._scrub.setEnabled(has_model)
        self._undo_btn.setEnabled(has_model and self._model.can_undo)
        self._redo_btn.setEnabled(has_model and self._model.can_redo)
        busy = self.is_busy
        self._autocut_btn.setEnabled(has_model and self._current is not None
                                     and not self._silence_busy() and not busy)
        self._export_btn.setEnabled(segment is not None and not busy)
        segments = self._model.segments if has_model else []
        self._export_all_btn.setEnabled(bool(segments)
                                        and self._current is not None
                                        and not busy)
        # 导出进行中锁住说话人目录与前缀：导出目标/命名在提交时已冻结，
        # 界面上再改只会让用户以为这次导出用了新目标。
        for button in (self._speaker_rename_btn, self._speaker_add_btn,
                       self._speaker_remove_btn):
            button.setEnabled(not busy)
        self._folder_list.setEnabled(not busy)
        auto_naming = self._export_naming == 'auto'
        self._prefix_edit.setEnabled(auto_naming and not busy)
        self._prefix_reset_btn.setEnabled(auto_naming and not busy)
        for value in (self._in_value, self._out_value, self._len_value):
            value.setText(_DASH)
        if segment is not None:
            self._in_value.setText(self._format_tc(segment.start_ms))
            self._out_value.setText(self._format_tc(segment.end_ms))
            self._len_value.setText(
                self._format_tc(segment.end_ms - segment.start_ms))
        kept = sum(item.end_ms - item.start_ms for item in segments)
        spoken = sum(1 for item in segments if item.text)
        self._summary_chip.setText(
            '共 %d 段（%d 段有台词） · %s'
            % (len(segments), spoken, format_clock(kept)))
        self._update_region_row()
        self._refresh_import_hint()
        if self._autocut_bar.isVisible():
            self._refresh_autocut_bar()
        self._timeline.update()
        self._schedule_script_refresh()

    def _update_region_row(self) -> None:
        """I/O 选区数值回读：片段框显示选中段，这一行只显示独立选区。"""
        region = self._timeline.region()
        if region is None:
            self._region_row.setVisible(False)
            self._keep_region_btn.setEnabled(False)
            self._clear_region_btn.setEnabled(False)
            return
        start, end = region
        self._region_label.setText('选区 %s → %s' % (
            self._format_tc(start), self._format_tc(end)))
        self._region_row.setVisible(True)
        self._keep_region_btn.setEnabled(self._model is not None)
        self._clear_region_btn.setEnabled(True)

    def _fit_timeline(self) -> None:
        self._timeline.fit()

    def _on_zoom_changed(self) -> None:
        self._zoom_slider.blockSignals(True)
        self._zoom_slider.setValue(round(self._timeline.zoom_ratio() * 100))
        self._zoom_slider.blockSignals(False)
        self._zoom_label.setText(
            '%d ms/px' % round(self._timeline.ms_per_px()))

    def _on_zoom_slider(self, value: int) -> None:
        ratio = max(0.0, min(1.0, value / 100.0))
        span = MS_PER_PX_MAX / MS_PER_PX_MIN
        self._timeline.set_ms_per_px(MS_PER_PX_MAX / (1.0 + ratio * (span - 1.0)))

    # ---------------------------------------------------------------- 剪辑操作

    def _playhead_in_selected(self) -> bool:
        segment = self._model.selected_segment if self._model else None
        return (segment is not None
                and segment.start_ms < self._model.playhead_ms < segment.end_ms)

    def _trim_left(self) -> None:
        if self._model is None:
            return
        if not self._playhead_in_selected():
            self._set_status('播放头不在选中段内：先移动播放头再裁剪。',
                             state='warning')
            return
        if self._model.trim_left():
            self._timeline.update()
            self._refresh_clip_state()

    def _trim_right(self) -> None:
        if self._model is None:
            return
        if not self._playhead_in_selected():
            self._set_status('播放头不在选中段内：先移动播放头再裁剪。',
                             state='warning')
            return
        if self._model.trim_right():
            self._timeline.update()
            self._refresh_clip_state()

    def _split_center(self) -> None:
        if self._model is None:
            return
        if not self._playhead_in_selected():
            self._set_status('播放头不在选中段内：先移动播放头再分割。',
                             state='warning')
            return
        if self._model.split_at():
            self._timeline.update()
            self._refresh_clip_state()

    def _delete_selected(self) -> None:
        if self._model is None:
            return
        if self._model.selected_segment is None:
            self._set_status('未选中片段：先在时间轴上点选要删除的段。',
                             state='warning')
            return
        # 删除只看选中段，不看播放头：Del 在段外也能删，和分割/裁剪的门控区分开
        if self._model.delete_selected():
            self._timeline.update()
            self._refresh_clip_state()

    def _undo(self) -> None:
        if self._model and self._model.undo():
            self._timeline.update()
            self._refresh_clip_state()

    def _redo(self) -> None:
        if self._model and self._model.redo():
            self._timeline.update()
            self._refresh_clip_state()

    # ---------------------------------------------------------------- 静音切句

    def _silence_busy(self) -> bool:
        return self._silence_thread is not None and self._silence_thread.is_alive()

    def _detect_silence(self) -> None:
        """后台跑 silencedetect；结果只进"候选"，写模型必须人工应用。"""
        if self._current is None or self._silence_busy():
            return
        self._autocut_label.setText('静音检测中…')
        self._autocut_apply.setEnabled(False)
        self._autocut_bar.setVisible(True)
        cancel = threading.Event()
        self._silence_cancel = cancel
        self._silence_row = self._current_row
        self._silence_path = str(self._current.path)
        self._silence_duration = self._current.duration_ms
        self._silence_switched = False
        self._silence_user_cancelled = False
        items = ((str(self._current.path), 0, self._current.path, 0,
                  self._current.duration_ms),)
        worker = SilenceDetectWorker(items, _SILENCE_DB, _SILENCE_MIN_MS, cancel)
        worker.finished.connect(self._on_silence_finished)
        self._silence_worker = worker
        self._silence_thread = threading.Thread(
            target=worker.run, name='clip-silence', daemon=True)
        self._silence_thread.start()

    @Slot(object, str)
    def _on_silence_finished(self, results: object, error: str) -> None:
        worker = self._silence_worker
        switched = self._silence_switched or (
            self._silence_row >= 0 and (
                self._silence_row != self._current_row
                or (bool(self._silence_path) and self._current is not None
                    and str(self._current.path) != self._silence_path)))
        cancelled = (self._silence_user_cancelled
                     or bool(worker is not None and worker.cancelled))
        duration = self._silence_duration
        self._silence_switched = False
        self._silence_user_cancelled = False
        self._autocut_apply.setEnabled(True)
        if switched:
            # 检测跑的是 A，界面已经在 B：丢弃结果，别把 A 的区间写进 B
            self._timeline.clear_proposals()
            self._autocut_bar.setVisible(False)
            self._set_status('已切换素材，检测结果已丢弃', state='warning')
            self._refresh_clip_state()
            return
        if cancelled:
            self._timeline.clear_proposals()
            self._autocut_bar.setVisible(False)
            self._set_status('已取消静音检测')
            self._refresh_clip_state()
            return
        if error or not results:
            self._timeline.clear_proposals()
            self._autocut_bar.setVisible(False)
            if error:
                self._report_error(
                    '静音检测失败', error[-200:],
                    '确认素材含可用音轨；仍失败时先转成 WAV 再重试。')
            else:
                self._set_status('没检测到可用静音区间（无音轨或全程有声）',
                                 state='warning')
            self._refresh_clip_state()
            return
        silences = sorted((int(item['start_ms']), int(item['end_ms']))
                          for item in results)
        speech = self._speech_ranges(silences, duration)
        if not speech:
            self._timeline.clear_proposals()
            self._autocut_bar.setVisible(False)
            self._set_status('没检测到可用静音区间（无音轨或全程有声）',
                             state='warning')
            self._refresh_clip_state()
            return
        self._timeline.set_proposals(speech)
        self._refresh_clip_state()

    def _speech_ranges(self, silences: list[tuple[int, int]],
                       duration_ms: int | None = None) -> list[tuple[int, int]]:
        """静音区间的补集即语音段：掐掉过短的，再把挨得近的合并成一句。

        时长取检测开始时的冻结值：结果属于哪条素材由调用方校验，这里不再
        读"当前素材"，避免切素材后按新时长补全旧区间。
        """
        duration = (duration_ms if duration_ms is not None and duration_ms > 0
                    else (self._current.duration_ms if self._current else 0))
        ranges: list[list[int]] = []
        cursor = 0
        for start, end in silences:
            if start - cursor >= _MIN_SPEECH_MS:
                ranges.append([cursor, start])
            cursor = max(cursor, end)
        if duration - cursor >= _MIN_SPEECH_MS:
            ranges.append([cursor, duration])
        merged: list[list[int]] = []
        for start, end in ranges:
            if merged and start - merged[-1][1] < _MERGE_GAP_MS:
                merged[-1][1] = end
            else:
                merged.append([start, end])
        return [(start, end) for start, end in merged]

    def _refresh_autocut_bar(self) -> None:
        total, picked = self._timeline.proposal_state()
        self._autocut_label.setText(
            '检测到 %d 个语音段，已勾 %d 个：点时间轴色带勾选/取消，再应用'
            % (total, picked))
        self._autocut_apply.setEnabled(picked > 0)

    def _apply_proposals(self) -> None:
        if self._model is None:
            return
        picked = self._timeline.proposal_selection()
        if picked and self._model.has_text():
            answer = QMessageBox.question(
                self, '应用静音切句',
                '应用后段表会按勾选的语音段重排，已输入的台词将被清空。\n'
                '是否继续？',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return  # 保留候选条与台词，让用户先改勾选
        self._timeline.clear_proposals()
        self._autocut_bar.setVisible(False)
        if picked and self._model.replace_segments(picked):
            self._timeline.update()
        self._refresh_clip_state()

    def _cancel_proposals(self) -> None:
        if self._silence_cancel is not None:
            self._silence_cancel.set()
            self._silence_user_cancelled = True
        self._timeline.clear_proposals()
        self._autocut_bar.setVisible(False)
        self._refresh_clip_state()

    # ---------------------------------------------------------------- I/O 选区

    def _mark_in(self) -> None:
        """I 设入点（剪映同键位）：只记标记，成对后才落成时间轴选区。"""
        if self._model is None:
            return
        self._region_in = self._model.playhead_ms
        self._set_status('入点 %s（再按 O 设出点）' % self._format_tc(self._region_in))
        self._sync_region()

    def _mark_out(self) -> None:
        """O 设出点（剪映同键位）：与入点顺序无关，成对即选区。"""
        if self._model is None:
            return
        self._region_out = self._model.playhead_ms
        if self._region_in is None:
            self._set_status('出点 %s' % self._format_tc(self._region_out))
        self._sync_region()

    def _sync_region(self) -> None:
        if self._model is None:
            return
        if self._region_in is not None and self._region_out is not None:
            start = min(self._region_in, self._region_out)
            end = max(self._region_in, self._region_out)
            if end - start >= MIN_SEGMENT_MS:
                self._timeline.set_region(start, end)
                self._update_region_row()
                return
        self._timeline.clear_region()
        self._update_region_row()

    def _clear_region(self, *, quiet: bool = False) -> None:
        self._region_in = None
        self._region_out = None
        self._timeline.clear_region()
        self._update_region_row()
        if not quiet and self._model is not None:
            self._set_status('已取消选区')

    def _keep_region(self) -> None:
        """仅保留选区：全部保留段与 I/O 选区求交，一步可撤销（剪映区域剪辑）。"""
        region = self._timeline.region()
        if self._model is None or region is None:
            return
        start, end = region
        clipped = [
            (max(segment.start_ms, start), min(segment.end_ms, end))
            for segment in self._model.segments
            if min(segment.end_ms, end) - max(segment.start_ms, start) >= MIN_SEGMENT_MS
        ]
        if not clipped or not self._model.replace_segments(clipped):
            self._set_status('选区内没有保留内容', state='warning')
            return
        self._clear_region(quiet=True)
        self._timeline.update()
        self._refresh_clip_state()

    def _on_edit_action(self, action: str, ms: int) -> None:
        """时间轴右键菜单动作：与工具条/快捷键同一条模型路径，语义只有一份。"""
        if self._model is None:
            return
        if action == "undo":
            self._undo()
            return
        if action == "redo":
            self._redo()
            return
        if action == "keep_region":
            self._keep_region()
            return
        hit = self._model.segment_at(ms)
        if hit is None:
            return
        self._model.selected = hit
        if action == "split":
            self._timeline.seek(ms)  # 寻址同步预览，再按播放头分割
            if self._model.split_at():
                self._timeline.update()
        elif action == "delete":
            if self._model.delete_selected():
                self._timeline.update()
        self._refresh_clip_state()

    def _export_default(self) -> None:
        """Ctrl+E（剪映同键位）：有选中段导选中段，否则导勾选段。"""
        if self._model is None:
            return
        if self._model.selected_segment is not None:
            self._export_selected()
        elif self._model.export_segments():
            self._export_all_segments()
        else:
            self._set_status(
                '没有可导出的片段：先选中一段，或在台词表勾选要导出的段。',
                state='warning')

    # ---------------------------------------------------------------- 快捷键

    def keyPressEvent(self, event) -> None:
        """剪辑快捷键：工具条按钮 NoFocus，空格不会被截走；Esc 不拦截。"""
        key = event.key()
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        alt = bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)
        if ctrl and key == Qt.Key.Key_Z:
            self._redo() if shift else self._undo()
        elif ctrl and key == Qt.Key.Key_Y:
            self._redo()
        elif ctrl and key == Qt.Key.Key_B:
            self._split_center()  # 剪映同款分割键位，与本页 S 并存
        elif ctrl and key == Qt.Key.Key_E:
            self._export_default()  # 剪映同款导出键位
        elif ctrl and key == Qt.Key.Key_I:
            self._add_videos()  # 剪映同款导入键位
        elif alt and key == Qt.Key.Key_X:
            self._clear_region()  # 剪映同款取消选区
        elif key == Qt.Key.Key_Space:
            self._toggle_play()
        elif key == Qt.Key.Key_S:
            self._split_center()
        elif key == Qt.Key.Key_I:
            self._mark_in()
        elif key == Qt.Key.Key_O:
            self._mark_out()
        elif key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self._delete_selected()
        elif key == Qt.Key.Key_Left:
            if shift:
                self._timeline.nudge(-1000)  # Shift = 1 秒（与逐帧分开）
            else:
                self._nudge_frames(-1)
        elif key == Qt.Key.Key_Right:
            if shift:
                self._timeline.nudge(1000)
            else:
                self._nudge_frames(1)
        elif key == Qt.Key.Key_Up:
            self._timeline.jump_cut_point(-1)  # 剪映 ↑/↓：上一/下一分割点
        elif key == Qt.Key.Key_Down:
            self._timeline.jump_cut_point(1)
        elif key == Qt.Key.Key_Home:
            self._timeline.seek(0)
        elif key == Qt.Key.Key_End:
            self._jump_end()
        elif key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self._timeline.zoom_in()
        elif key == Qt.Key.Key_Minus:
            self._timeline.zoom_out()
        elif key == Qt.Key.Key_F:
            self._fit_timeline()
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    # ---------------------------------------------------------------- 导出

    def _purpose_hint_text(self) -> str:
        if self._purpose == "训练素材":
            return '训练素材：用于微调训练，之后再经 TTS 生成成员组语音。'
        return '使用素材：直接导入，作为成员组语音使用。'

    def _select_purpose(self, name: str) -> None:
        self._purpose = name
        for button in self._purpose_buttons:
            button.setChecked(button.text() == name)
        self._purpose_hint.setText(self._purpose_hint_text())
        self._on_target_scope_changed()

    def _on_target_scope_changed(self) -> None:
        """切换说话人/用途：目标已换，上次导出那份不再代表眼前这个目标。

        不清的话，「打开位置」会把人带到上一次导出的旧文件上——目标都换了还
        停在原处，比不给按钮更让人困惑。
        """
        self._last_exported = None
        self._refresh_target_label()

    def _export_target_dir(self) -> Path:
        row = max(0, self._folder_list.currentRow())
        speaker = self._speakers[min(row, len(self._speakers) - 1)]
        return speaker / self._purpose

    def _refresh_target_label(self) -> None:
        """目标路径用面包屑显示，完整绝对路径进 tooltip。

        路径与瞬时状态彻底分开：状态走标题行 StatusChip / 详情行，这里只留
        「导出到：素材库 › 说话人A › 训练素材」，说话人名不会再被状态挤掉。
        """
        target = self._export_target_dir() if self._speakers else None
        self._target_dir = target
        self._open_target_btn.setEnabled(target is not None)
        if target is None:
            self._speaker_hint.setText("")
            self._speaker_hint.setToolTip("")
        else:
            self._speaker_hint.setText('导出到：%s' % describe_clip_path(target))
            self._speaker_hint.setToolTip(str(target))
        # 目标一变，命名预览跟着变（序号是按这个目录的既有文件算的）
        self._refresh_name_preview()

    def _open_target_folder(self) -> None:
        """在系统文件管理器里定位导出目标：单个文件时直接选中它本身。

        导出后不必让用户照着一条长路径自己找——点了就直接站在文件面前。
        """
        candidate = self._last_exported or self._target_dir
        if candidate is None:
            return
        candidate = Path(candidate)
        folder = candidate if candidate.is_dir() else candidate.parent
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            self._report_error(
                '打开位置失败', '无法创建导出目录：%s' % str(error)[-160:],
                '确认目标目录可写，或换一个说话人目录后再试。',
                detail=str(folder))
            return
        # Windows 的 explorer /select, 能把文件本身高亮出来；其余平台（以及
        # 目标是目录时）走通用的 openUrl，落在所在文件夹上。
        # 进程句柄存到实例上：裸丢弃的 Popen 在子进程存活期被 GC 会发
        # ResourceWarning（explorer 启动即代理给已有实例，窗口期虽短但真实）
        if os.name == "nt" and candidate.is_file():
            self._explorer_proc = subprocess.Popen(
                ["explorer", f"/select,{candidate}"])
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _set_status(self, text: str, *, state: str = 'idle') -> None:
        """写一条页面级状态：标题行 StatusChip 给短态，完整文案进详情行/tooltip。"""
        self._status_text = text
        label = {'success': '已导出', 'warning': '注意',
                 'error': '失败', 'idle': '提示'}.get(state, '提示')
        self._status_chip.set_state(state)
        self._status_chip.set_text(label)
        self._status_chip.setToolTip(text)
        if hasattr(self, '_status_detail'):
            # 只留痕不占版面：详情行已从布局移除（完整文案在 chip tooltip）
            self._status_detail.setText(text)
            self._status_detail.setToolTip(text)

    def _report_error(self, title: str, reason: str, next_step: str,
                      detail: str = "") -> None:
        """失败统一出口：状态位留痕 + 页面可见时弹 error_box（原因/下一步）。"""
        _LOGGER.error("%s: %s%s", title, reason,
                      ' (%s)' % detail if detail else "")
        self._set_status(reason, state='error')
        if self.isVisible():
            error_box(self, title, reason, next_step, detail)

    def _refresh_import_hint(self) -> None:
        """素材面板计数：导入进行中改显示待探测数，让用户知道界面没卡住。"""
        if self._probe_pending:
            self._media_chip.setText('正在探测 %d 个素材…' % self._probe_pending)
        else:
            self._media_chip.setText('%d 个素材' % len(self._assets))

    def _select_format(self, name: str) -> None:
        self._export_format = name
        for button, value in self._format_buttons:
            button.setChecked(value == name)
        self._refresh_name_preview()

    # —— 导出命名（自动编号 / 沿用源文件名） ——

    def _select_naming(self, mode: str) -> None:
        self._export_naming = mode
        for button, value in self._naming_buttons:
            button.setChecked(value == mode)
        self._prefix_edit.setEnabled(mode == 'auto' and not self.is_busy)
        self._prefix_reset_btn.setEnabled(mode == 'auto' and not self.is_busy)
        self._refresh_name_preview()

    def _reset_prefix(self) -> None:
        """把前缀退回默认：配置被写脏时的自愈入口。

        say no to perv. 前缀是持久化的，一旦写脏（早期测试未打桩，把一串
        "ppp…" 真写进了设置）就会跨会话生效，用户只能在界面里看到一堆 p
        却无从改起——持久化值必须配一个就地恢复默认的路子。
        """
        self._prefix_edit.setText(DEFAULT_CLIP_PREFIX)
        self._on_prefix_committed()
        self._set_status('前缀已恢复默认：%s' % DEFAULT_CLIP_PREFIX)

    def _prefix_now(self) -> str:
        """输入框当下的前缀（净化后）：还没提交也按它预览，所见即所得。"""
        return sanitize_clip_prefix(self._prefix_edit.text())

    def _on_prefix_committed(self) -> None:
        """提交前缀：净化后回写输入框并记进偏好。"""
        cleaned = self._prefix_now()
        self._clip_prefix = cleaned
        if cleaned != self._prefix_edit.text():
            # 回写净化结果：用户看得见斜杠/冒号是被去掉还是被换掉
            self._prefix_edit.blockSignals(True)
            self._prefix_edit.setText(cleaned)
            self._prefix_edit.blockSignals(False)
        self._write_setting(CLIP_PREFIX_SETTING, cleaned)
        self._refresh_name_preview()

    def _export_suffix(self) -> str:
        """导出后缀：唯一实现在 ``video_clip_service.export_suffix``。"""
        source = self._current.path if self._current else None
        return export_suffix(self._export_format, source)

    def _refresh_name_preview(self) -> None:
        """预览下一个落盘文件名：导出前就能看出这批素材会被叫什么。

        序号按目标目录已有文件顺延，所以切换说话人/用途/格式、导出完成都要
        重算——不然预览停在旧号上，反而误导。扫描走显示专用缓存
        （`preview_clip_paths`，按目录 mtime 失效），A→B→A 来回切不重复 `iterdir`；
        真正落盘的名字仍由导出口径自己实扫。
        本方法只做「算」，宽度相关的省略交给 `_paint_name_preview`。
        """
        if self._target_dir is None:
            self._name_preview_full = ""
            self._name_preview_tip = ""
            self._paint_name_preview()
            return
        suffix = self._export_suffix()
        if self._export_naming == 'source':
            self._name_preview_full = '沿用源文件名 + 时间戳'
            self._name_preview_tip = '沿用源文件名 + 时间戳'
            self._paint_name_preview()
            return
        pending = preview_clip_paths(self._target_dir, self._prefix_now(), suffix, 1)
        name = pending[0].name if pending else f"{self._prefix_now()}-1{suffix}"
        self._name_preview_full = '下一个：%s' % name
        self._name_preview_tip = name
        self._paint_name_preview()

    def _paint_name_preview(self) -> None:
        """纯排版：按当前宽度省略已算好的名字，不碰磁盘（resize 只走到这里）。"""
        if not hasattr(self, "_name_preview"):
            return      # 构造期的 resize 会先于命名预览标签到达
        self._name_preview.setToolTip(self._name_preview_tip)
        if not self._name_preview_full:
            self._name_preview.setText("")
            return
        room = max(60, self._name_preview.width())
        self._name_preview.setText(QFontMetrics(self._name_preview.font())
                                   .elidedText(self._name_preview_full,
                                               Qt.TextElideMode.ElideRight, room))

    def _export_selected(self) -> None:
        segment = self._model.selected_segment if self._model else None
        if segment is None:
            self._set_status('未选中片段：在时间轴上点选后再导出。',
                             state='warning')
            return
        self._start_export([(segment.start_ms, segment.end_ms)])

    def _export_all_segments(self) -> None:
        """导出勾选段：只导 export=True 的段；零勾选不发任务。"""
        if self._model is None or not self._model.segments:
            self._set_status('没有可导出的保留段。', state='warning')
            return
        checked = self._model.export_segments()
        if not checked:
            self._set_status(
                '没有勾选任何片段：在台词表「导出」列勾选，或先选中一段用 Ctrl+E。',
                state='warning')
            return
        self._start_export([(s.start_ms, s.end_ms) for s in checked])

    def _start_export(self, ranges: list[tuple[int, int]]) -> None:
        if self._export_thread is not None:
            self._set_status('导出进行中：等当前导出完成后再试。',
                             state='warning')
            return
        if self._current is None:
            self._set_status('未导入素材，无法导出。', state='warning')
            return
        # say no to perv. 说话人目录建不出来时 `_export_target_dir()` 会按空
        # 列表取下标炸 IndexError——先拦一道，提示降级而不是崩
        if not self._speakers:
            self._report_error(
                '导出目录未就绪', '说话人目录不可用，无法导出。',
                '确认应用配置区可写后重开裁剪工作台再试。')
            return
        folder = self._export_target_dir()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            self._report_error(
                '导出目录不可写', '无法创建导出目录：%s' % str(error)[-160:],
                '换一个可写的说话人目录，或检查磁盘权限后重试。',
                detail=str(folder))
            return
        suffix = self._export_suffix()
        if self._export_naming == 'auto':
            # 一批一段号：raw-footage-1 / -2 / -3，序号按目录已有文件顺延。
            # 取输入框当下值：编辑到一半就点导出，也按看见的那个前缀落
            prefix = self._prefix_now()
            self._clip_prefix = prefix
            targets = next_clip_paths(folder, prefix, suffix, len(ranges))
        else:
            # 时间戳用本地时间：UTC 与文件夹里按时间辨认的直觉对不上
            targets = [folder / name for name in source_stamped_names(
                self._current.path.stem, len(ranges), suffix)]
        # fix D7: 路径阀门可能少给名字（目录异常/安全阀），旧代码 zip() 会
        # 静默截断——用户以为导出了 N 段，实际只写了前面几段。数量不符直接
        # 中止，一个文件都不提交。
        if len(targets) != len(ranges):
            self._report_error(
                '导出目标生成失败',
                '请求 %d 个片段，但只得到 %d 个可用文件名，已中止导出（未写入任何文件）。'
                % (len(ranges), len(targets)),
                '确认导出目录可写、目录内没有异常文件后重试；或改用自动编号。')
            return
        try:
            # fix D7: cut_segment 写前会 unlink 同名文件；「沿用源文件名」在同一
            # 毫秒重复导出时会拿到同名目标，撞上就按 -2/-3 顺延，绝不覆盖成品
            targets = [unique_clip_target(target) for target in targets]
        except RuntimeError as error:
            self._report_error(
                '导出目标生成失败', str(error),
                '清理目标目录里同名的旧文件，或改用自动编号后重试。')
            return
        jobs = [(start_ms, end_ms, target)
                for (start_ms, end_ms), target in zip(ranges, targets)]
        self._export_row = self._current_row
        self._export_snapshot = self._segment_keys(self._model)
        self._export_cancel = threading.Event()
        self._export_thread = threading.Thread(
            target=self._export_work,
            args=(self._current.path, jobs, self._export_format),
            name='video-clip-export', daemon=True)
        self._progress.setValue(0)
        self._progress.setVisible(True)
        self._export_cancel_btn.setVisible(True)
        self._export_cancel_btn.setEnabled(True)
        self._export_thread.start()
        self._refresh_clip_state()

    def _cancel_export(self) -> None:
        """请求取消：分段粒度生效，已写完的文件保留。"""
        if self._export_cancel is None or self._export_thread is None:
            return
        self._export_cancel.set()
        self._export_cancel_btn.setEnabled(False)
        self._set_status('正在取消导出：当前文件结束后停止…', state='warning')

    def _export_work(self, source: Path, jobs: list[tuple[int, int, Path]],
                     fmt: str) -> None:
        """逐文件导出；任何收尾路径都恰好 emit 一次 `_export_finish`。

        say no to perv. 此前只接 (OSError, RuntimeError, ValueError)，WAV
        的 subprocess.TimeoutExpired 会穿透线程函数、完成信号永不发出，
        `_export_thread` 永不清空 → is_busy 永真，不能导出也不能关窗。
        现在取消/异常/成功全在 finally 汇合，异常一律转成失败摘要。
        """
        total = len(jobs)
        cancel = self._export_cancel

        def progress(ratio: float, index: int) -> None:
            self._export_report.emit(int((index + ratio) * 100 / total))

        written: list[Path] = []
        ok = False
        cancelled = False
        failure = ""
        try:
            for index, (start_ms, end_ms, target) in enumerate(jobs):
                if cancel is not None and cancel.is_set():
                    raise ExportCancelled("导出已取消")
                if fmt == 'wav':
                    cut_audio_segment(source, start_ms, end_ms, target,
                                      cancel_event=cancel)
                    progress(1.0, index)
                else:
                    cut_segment(source, start_ms, end_ms, target,
                                on_progress=lambda ratio, i=index: progress(ratio, i),
                                cancel_event=cancel)
                written.append(target)
            ok = True
        except ExportCancelled:
            cancelled = True
        except Exception as exc:  # noqa: BLE001  工作线程边界：异常也必须回一次完成信号
            _LOGGER.error("clip export failed (%s): %s", source, exc)
            failure = str(exc)[-300:] or '未知错误'
        finally:
            if cancelled:
                summary = '已取消：已导出 %d 个文件' % len(written)
                detail = ('文件名：%s' % '、'.join(p.name for p in written)
                          if written else '本次没有文件写入磁盘')
                self._export_finish.emit(EXPORT_CANCELLED, summary, detail)
            elif ok and written:
                # 记住就这一次：下次「打开位置」直接带到文件/目录上
                self._last_exported = (written[0] if total == 1
                                       else written[0].parent)
                summary = '本次导出 %d 个文件' % total
                detail = '文件名：%s' % '、'.join(path.name for path in written)
                self._export_finish.emit(EXPORT_OK, summary, detail)
            else:
                self._export_finish.emit(EXPORT_FAILED, '导出失败',
                                         failure or '没有可导出的片段')

    @Slot(str, str, str)
    def _on_export_finished(self, state: str, summary: str,
                            detail: str) -> None:
        # say no to perv. 线程引用曾在工作线程里复位，与 GUI 线程的
        # is_busy 读取构成竞态——复位收敛到信号回传的 GUI 线程侧
        self._export_thread = None
        self._export_cancel = None
        self._progress.setVisible(False)
        self._export_cancel_btn.setVisible(False)
        self._export_cancel_btn.setEnabled(True)
        if state == EXPORT_OK:
            if self._export_row >= 0:
                self._exported_baselines[self._export_row] = self._export_snapshot
            self._set_status(summary, state='success')
            self._export_summary.setText('%s\n%s' % (summary, detail))
            self._export_summary.setToolTip('%s\n%s' % (summary, detail))
            self._export_summary.setVisible(True)
        elif state == EXPORT_CANCELLED:
            # 取消是中性结果：保留"已导出 N 个"的回显，不做成错误弹窗
            self._set_status(summary, state='warning')
            self._export_summary.setText('%s\n%s' % (summary, detail))
            self._export_summary.setToolTip('%s\n%s' % (summary, detail))
            self._export_summary.setVisible(True)
        else:
            # 失败时清掉上一次成功的摘要：否则旧文件名会被当成本次结果
            self._export_summary.clear()
            self._export_summary.setToolTip("")
            self._export_summary.setVisible(False)
            self._report_error(
                '导出失败', detail,
                '检查素材是否可读、目标目录是否可写后重试；需要精确切点请选 WAV。')
        self._export_row = -1
        # 导出落盘后序号已前进：预览停在新号上，下一次导出才知道会叫什么
        self._refresh_name_preview()
        self._refresh_clip_state()

    @Slot(int, str)
    def _on_player_error(self, error: int, error_string: str) -> None:
        _LOGGER.error("clip player error %s: %s", error, error_string)
        if self._current is None:
            return
        source = str(self._current.path)
        if source == self._player_error_source:
            return  # 同一素材连续报错只提示一次，避免模态框叠罗汉
        self._player_error_source = source
        self._report_error(
            '无法播放素材',
            '无法播放「%s」：%s' % (self._current.path.name,
                                   error_string or '文件损坏或编码不受支持'),
            '换一个可播放的素材，或先用外部工具转码为 H.264/AAC MP4 再导入。',
            detail=source)

    # ---------------------------------------------------------------- 文件夹

    def _refresh_speakers(self) -> None:
        self._folder_list.clear()
        for speaker in self._speakers:
            self._folder_list.addItem(QListWidgetItem(speaker.name))
        if self._speakers:
            self._folder_list.setCurrentRow(0)
        self._refresh_target_label()

    # —— 说话人管理（自定义命名 / 增删；目录即身份，素材随目录走） ——

    def _selected_speaker(self) -> Path | None:
        row = self._folder_list.currentRow()
        if 0 <= row < len(self._speakers):
            return self._speakers[row]
        return None

    def _reload_speakers(self, *, select: Path | None = None) -> None:
        """重扫说话人目录并恢复选择（优先 select 指向的目录）。"""
        try:
            self._speakers = list_speaker_folders()
        except OSError as error:
            self._report_error(
                '说话人目录不可用', '无法读取说话人目录：%s' % str(error)[-200:],
                '确认素材库所在磁盘可访问后重试。')
            return
        self._refresh_speakers()
        if select is not None:
            for row, speaker in enumerate(self._speakers):
                if speaker == select:
                    self._folder_list.setCurrentRow(row)
                    break

    def _rename_speaker(self) -> None:
        speaker = self._selected_speaker()
        if speaker is None:
            return
        if self.is_busy:
            self._set_status('导出进行中，请等导出完成后再修改说话人。',
                             state='warning')
            return
        name, accepted = QInputDialog.getText(
            self, '重命名', '输入新的说话人名称（素材随目录一起迁移）：',
            text=speaker.name)
        if not accepted:
            return
        try:
            renamed = rename_speaker_folder(speaker, name)
        except ValueError as error:
            self._report_error(
                '无法重命名说话人', str(error),
                '换一个不含非法字符、且不与现有目录同名的名称。',
                detail=speaker.name)
            return
        except OSError as error:
            self._report_error(
                '重命名失败', '操作失败：%s' % str(error)[-160:],
                '确认目录未被其他程序占用后重试。')
            return
        self._reload_speakers(select=renamed)
        self._set_status('已重命名：%s → %s' % (speaker.name, renamed.name))

    def _add_speaker(self) -> None:
        if self.is_busy:
            self._set_status('导出进行中，请等导出完成后再修改说话人。',
                             state='warning')
            return
        suggested = next_speaker_name()
        name, accepted = QInputDialog.getText(
            self, '新增', '新增说话人的名称：', text=suggested)
        if not accepted:
            return
        try:
            added = add_speaker_folder(name)
        except ValueError as error:
            self._report_error(
                '无法新增说话人', str(error),
                '换一个不含非法字符、且不与现有目录同名的名称。')
            return
        except OSError as error:
            self._report_error(
                '新增失败', '操作失败：%s' % str(error)[-160:],
                '确认素材库目录可写后重试。')
            return
        self._reload_speakers(select=added)
        self._set_status('已新增说话人：%s' % added.name)

    def _remove_speaker(self) -> None:
        speaker = self._selected_speaker()
        if speaker is None:
            return
        if self.is_busy:
            self._set_status('导出进行中，请等导出完成后再修改说话人。',
                             state='warning')
            return
        answer = QMessageBox.question(
            self, '删除',
            '删除说话人「%s」？\n\n%s\n\n其训练素材与使用素材将一并删除，'
            '不可恢复。' % (speaker.name, speaker),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            remove_speaker_folder(speaker)
        except OSError as error:
            self._report_error(
                '删除失败', '操作失败：%s' % str(error)[-160:],
                '关闭占用该目录的程序后再试。',
                detail=str(speaker))
            return
        self._reload_speakers()
        self._set_status('已删除说话人：%s' % speaker.name)

    # ---------------------------------------------------------------- 页面态

    @property
    def is_busy(self) -> bool:
        return self._export_thread is not None

    @staticmethod
    def _segment_keys(
            model: ClipTimelineModel) -> tuple[tuple[int, int, str, bool], ...]:
        """未导出保护的比较键：切点、台词、勾选任一变化都算改过。"""
        return tuple((s.start_ms, s.end_ms, s.text, s.export)
                     for s in model.segments)

    def _pending_rows(self) -> list[int]:
        """段表与「初始单段 / 上次成功导出快照」不同的素材行号。"""
        rows: list[int] = []
        for row, model in self._models.items():
            current = self._segment_keys(model)
            baseline = self._exported_baselines.get(
                row, ((0, model.duration_ms, "", True),))
            if current != baseline:
                rows.append(row)
        return rows

    def has_pending_edits(self) -> bool:
        """是否有尚未导出成功的剪辑（离开/关窗保护用）。"""
        return bool(self._pending_rows())

    def pending_clip_stats(self) -> tuple[int, int]:
        """(未导出素材数, 段数)：给离开提示报数用。"""
        rows = self._pending_rows()
        segments = sum(len(self._models[row].segments) for row in rows)
        return len(rows), segments

    def has_active_workers(self) -> bool:
        """任意工作线程仍在飞行时返回 True（关窗安全判定用）。"""
        return (self._probe_pool.busy() or self._preview_pool.busy()
                or self._wave_pool.busy()
                or any(thread is not None and thread.is_alive()
                       for thread in (self._strip_thread,
                                      self._silence_thread, self._export_thread)))

    def request_safe_close(self) -> bool:
        """导出进行中拒绝关闭；其余情况暂停播放器并放行。"""
        if self.is_busy:
            return False
        self._clear_preview_stop()
        self._player.pause()
        return True

    def hideEvent(self, event) -> None:
        # 页面隐藏时暂停播放器：视频渲染管线不再持续绘制（工具窗最小化/
        # 被盖住时省下合成与解码），也避开与主题切换并发的窗口
        super().hideEvent(event)
        self._clear_preview_stop()
        self._player.pause()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._timeline.update()
        self._refresh_target_label()

    def resizeEvent(self, event) -> None:
        # 命名预览的省略宽度按当前控件宽度算：面板变宽变窄后不重算，名字会一直顶着
        # 刚建视图时那点宽度被砍尾巴（宽了留白、窄了溢出到看不见）。
        super().resizeEvent(event)
        # 这一条路径上只做重排，而且合并到一次——拖窗口边缘是逐帧事件。
        # 原先这里直接调 `_refresh_target_label`，等于每帧读一次素材库根（新建一个
        # INI 偏好 + 2 次 resolve）并整目录扫一遍命名预览；面包屑标签本身是
        # wordWrap 的，Qt 自己会重排，不需要我们重算。
        if hasattr(self, '_preview_timer'):
            self._preview_timer.start()
