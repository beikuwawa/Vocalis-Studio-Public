# Copyright (C) 2026 Diderde
# SPDX-License-Identifier: GPL-3.0-only
"""剪辑时间轴：视频胶片带轨 + 音频波形轨的自绘控件。

移植自 WT-NameRelay `app/widgets/clip_timeline.py`（2026-10-23，作者归属
为本仓库用户本人，照抄移植 + 主题适配，见 verification/t6_port_plan）。
交互、分层缓存与 T5 五项修复（手势期静态层冻结叠层 / 宽视口平移 /
波形槽位直映射 / 胶片带可见帧范围 / 修剪释放才提交寻址）逐字保留；
适配差异只有三处：

1. 取色不走上游 ``PALETTES`` 令牌，改内置浅色 hex 表 + ``theme.qcolor``
   按模式缓存——浅色即本工作区白橙体系，深色由角色映射层接管，且每个
   hex 都钉在 ``theme.HEX_ROLES``（``test_theme`` 门）。
2. i18n 改静态中文字面量（本工作区无语言切换）。
3. 外形尺寸（sizeHint 900×260 / minHeight 210 / 修边握把与吸附容差）
   接 ``theme.scale_for`` 占比令牌：页面把窗口 ScaleWatcher 的系数经
   ``set_scale`` 传进来，缩放跟随工具窗而非写死。

语义与"源时间轴 + 保留段"对齐：轨道上只有 `ClipTimelineModel.segments`
覆盖的区间是保留内容，其余为空洞。交互含标尺擦洗、边缘修边、整段平移、
空洞框选新增段、边沿吸附、Ctrl+滚轮缩放。取色在绘制期解析（不在主题
广播回调里碰 QPainter），昼夜切换不留深色残影。
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QMenu, QWidget

from voicepack_backend.video_clip_service import ClipSegment, ClipTimelineModel
from voicepack_ui import theme

HEADER_W = 58
RULER_H = 28
LANE_GAP = 8
EDGE_GRAB_PX = 8
SNAP_PX = 5
#: 吸附容差的绝对上限：5px 折算在 400ms/px 时高达 2s，长素材会"贴不上边"；
#: 120ms 约 3~4 帧，既能贴切点又不会把单击拉走。
SNAP_ABS_MS = 120
DRAG_THRESHOLD_PX = 3
MIN_CLIP_MS = 50
ZOOM_STEP = 1.25
MS_PER_PX_MIN = 2.0
MS_PER_PX_MAX = 400.0
RADIUS = 7
CELL_PX = 96  # 胶片带单帧宽，与 `make_filmstrip` 对齐

#: 静态层缓存键里的缩放档位：scale 变化也要重建离屏图（尺寸变了）
RULER_STEPS = (100, 250, 500, 1000, 2000, 5000, 10000, 15000, 30000,
               60000, 120000, 300000)

#: 浅色取值表：白底橙体系的冷奶油阶 + 品牌橙强调。每个 hex 都钉在
#: theme.HEX_ROLES（深色由角色映射接管，test_theme 门逐个审过落点）。
_CLIP_COLOURS: dict[str, str] = {
    "clip_canvas": "#FAF9F6",
    "clip_empty": "#F2F0EC",
    "clip_ruler": "#F5F3F0",
    "clip_ruler_text": "#554B43",
    "clip_ruler_major": "#B9A896",
    "clip_ruler_minor": "#DFD8D2",
    "clip_header": "#F5F3F0",
    "clip_header_text": "#39342E",
    "clip_grid": "#E0E0E0",
    "clip_video": "#FFE4CC",
    "clip_video_top": "#FFF3E8",
    "clip_video_bottom": "#F6D5BC",
    "clip_video_text": "#FFFFFF",
    "clip_audio": "#E5DED6",
    "clip_audio_top": "#F0EBE7",
    "clip_audio_bottom": "#D9CFC5",
    "clip_wave": "#B85F1C",
    "clip_selected": "#E77926",
    "clip_selected_glow": "#FFB37F",
    "clip_hover": "#FFE4CC",
    "clip_playhead": "#302C28",
    "clip_playhead_text": "#FFFFFF",
    "clip_scrim": "#39342E",
    "clip_badge": "#E77926",
    "clip_handle": "#B85F1C",
    "clip_muted": "#817970",
}
_PALETTE_CACHE: dict[str, dict[str, QColor]] = {}

_STRIP_TRACK_VIDEO = "视频"
_STRIP_TRACK_AUDIO = "音频"
_MENU_SPLIT = "在此分割"
_MENU_DELETE = "删除该段"
_MENU_KEEP_REGION = "仅保留选区"
_MENU_UNDO = "撤销"
_MENU_REDO = "重做"
_TIMELINE_TOOLTIP = "拖动两端修剪 · 空档拖拽新建 · 拖动中间平移 · Ctrl 临时脱吸 · Ctrl+滚轮缩放"
_EMPTY_TITLE = "导入素材开始剪辑"
_EMPTY_HINT = "把视频拖到这里，或点「导入」"


def palette() -> dict[str, QColor]:
    """按当前昼夜模式取色（绘制期调用；调色板静态，按模式缓存一次）。"""
    mode = theme.current()
    cached = _PALETTE_CACHE.get(mode)
    if cached is None:
        cached = {key: theme.qcolor(value)
                  for key, value in _CLIP_COLOURS.items()}
        _PALETTE_CACHE[mode] = cached
    return cached


def _tint(color: QColor, alpha: int) -> QColor:
    out = QColor(color)
    out.setAlpha(alpha)
    return out


def format_tc(ms: int, fps: float | None = None) -> str:
    """详细时码：有 fps 用 HH:MM:SS:FF（真帧号），无 fps 用 HH:MM:SS.CC。

    规则：
    - fps 已知：秒从毫秒整取，帧只算子秒余量：
      ``frame = round((ms - 秒×1000) × fps / 1000)``，帧满一帧率即进位。
      NTSC 帧率（23.976/29.97/59.94）不再把总帧数折算成秒，避免长时间
      素材上秒位每 10 分钟少 1 秒的漂移；仍按四舍五入整数帧率显示，不做
      drop-frame。
    - fps 未知：末段用点分隔的百分秒 ``.CC``，避免把冒号后的数字误读成帧号。
    """
    total = max(0, int(ms))
    if fps is not None and fps > 0:
        fps_int = max(1, round(float(fps)))
        seconds = total // 1000
        remainder = total - seconds * 1000
        frame = round(remainder * float(fps) / 1000.0)
        if frame >= fps_int:
            seconds += 1
            frame = 0
        return (f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:"
                f"{seconds % 60:02d}:{frame:02d}")
    total_cs = total // 10
    cs = total_cs % 100
    total_s = total_cs // 100
    return (f"{total_s // 3600:02d}:{total_s // 60 % 60:02d}:"
            f"{total_s % 60:02d}.{cs:02d}")


def format_clock(ms: int) -> str:
    """紧凑时码 MM:SS.CC，用于播放头胶囊与悬停提示。"""
    total = max(0, ms)
    return (f"{total // 60000:02d}:{total // 1000 % 60:02d}"
            f".{total % 1000 // 10:02d}")


def choose_ruler_step(ms_per_px: float) -> int:
    """按当前缩放选择标尺主刻度步长（目标主刻度间距 ≥ 70px）。"""
    for step in RULER_STEPS:
        if step / ms_per_px >= 70.0:
            return step
    return RULER_STEPS[-1]


def ruler_label(ms: int, step: int) -> str:
    """标尺统一 MM:SS.CC；step 只决定刻度密度，不再切换时码格式。"""
    _ = step
    return format_clock(ms)


class ClipTimeline(QWidget):
    """全宽双轨时间轴：标尺 + 视频胶片带 + 音频波形 + 轨道头 + 播放头。"""

    #: 用户定位播放头（擦洗/点击/键盘）→ 页面驱动播放器
    seek_requested = Signal(int)
    #: 选中段或段边界变化 → 页面刷新时码与按钮态
    selection_changed = Signal()
    #: 缩放变化 → 页面同步缩放滑条与倍率文字
    zoom_changed = Signal()
    #: 右键菜单动作（动作名, 触发位置 ms）→ 页面统一执行，按钮态与撤销栈一致
    edit_action = Signal(str, int)
    #: 拖拽手势开始/结束：页面据此暂停播放并忽略位置回写，结束后恢复原播放态
    gesture_started = Signal()
    gesture_finished = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._scale = 1.0
        self.setMinimumHeight(theme.scaled(210, self._scale))
        self.setMouseTracking(True)
        # 键盘快捷键由页面 keyPressEvent 统一处理：时间轴需要能吃焦点并
        # 在不处理时把事件冒泡给父级，工具条按钮则设 NoFocus 防止抢空格
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._model: ClipTimelineModel | None = None
        self._peaks: tuple[tuple[float, float], ...] = ()
        self._peak_scale = 1.0
        self._fit_mode = False
        self._strip: QPixmap | None = None
        self._strip_frames = 0
        self._ms_per_px = 40.0
        self._offset_ms = 0.0
        #: 素材帧率（页面探测后经 set_fps 传入）：只影响拖动胶囊的真帧号时码
        self._fps: float | None = None
        self._drag_mode = ""  # '' | scrub | trim_l | trim_r | pending_move | move | marquee
        self._press_x = 0
        self._press_ms = 0
        self._move_delta = 0
        self._hover_ms: int | None = None
        self._marquee: tuple[int, int] | None = None
        # 分层重绘：轨道/胶片带/波形/标尺是"静态层"，缓存成离屏图，
        # 播放头/悬停/框选做叠层。播放时 positionChanged 每 tick 都 update()，
        # 全量重绘实测 27~47ms，会把 GUI 线程打满；缓存后每 tick 只剩 blit+画线
        self._layer: QPixmap | None = None
        self._layer_key: tuple = ()
        self._proposals: tuple[tuple[int, int], ...] = ()
        self._proposal_on: set[int] = set()
        self._proposal_mode = False
        self._gesture_open = False
        #: 鼠标手势是否进行中（含单击寻址/选段）：页面在期间不把播放器
        #: positionChanged 写回模型，否则播放中擦洗会被每 tick 抢回去
        self._gesture_active = False
        #: 手势期冻结的段边界快照：静态层缓存键用它替代模型实时边界，
        #: 修剪/平移的每帧 move 只画叠层，鼠标释放提交后才整体重建一次。
        #: 历史实测全量重绘 27~47ms，60~125Hz mousemove 逐帧失效即掉帧根因。
        self._gesture_bounds: tuple[tuple[int, int], ...] | None = None
        self._pending_seek_ms: int | None = None
        #: 吸附命中的目标边（叠层画高亮参考线；不进静态层缓存键）
        self._snap_guide_ms: int | None = None
        #: 当前拖动点（局部坐标）：修边/平移时在指针旁画时码胶囊
        self._drag_pos: QPointF | None = None
        self.setToolTip(_TIMELINE_TOOLTIP)
        # 宽视口静态层：渲染一次覆盖「锚点前一屏 + 视口 + 后一屏」，播放跟随
        # 只按 offset 平移 blit，真越界才重锚重建（修复跟随每越界一次全量重画的
        # 「播放咯噔」）。_width_override 仅在渲染期生效，live 叠层仍用视口宽。
        self._width_override: int | None = None
        self._layer_anchor_ms: float | None = None
        self._layer_left_ms: float | None = None
        #: I/O 选区（入点/出点，对齐剪映）：只影响渲染与「仅保留选区」，不进模型
        self._region: tuple[int, int] | None = None

    # ---------------------------------------------------------------- scale

    def set_scale(self, scale: float) -> None:
        """占比系数（theme.scale_for 的输出）：外形尺寸与命中容差跟着伸缩。"""
        scale = max(theme.SCALE_MIN, min(theme.SCALE_MAX, float(scale)))
        if abs(scale - self._scale) < 1e-6:
            return
        self._scale = scale
        self.setMinimumHeight(theme.scaled(210, scale))
        self.updateGeometry()
        self.update()

    def _edge_grab_px(self) -> int:
        return theme.scaled(EDGE_GRAB_PX, self._scale)

    def _snap_px(self) -> int:
        return theme.scaled(SNAP_PX, self._scale)

    # ---------------------------------------------------------------- data

    def set_model(self, model: ClipTimelineModel | None) -> None:
        self._model = model
        self._offset_ms = 0.0
        self._fps = None  # 换素材即清帧率；页面 probe 完成后经 set_fps 重新挂上
        self._set_gesture_active(False)
        self._drag_mode = ""
        self._marquee = None
        self._region = None  # 换素材即换时间轴：选区不跨素材残留
        self._gesture_bounds = None  # 换素材时手势快照一并作废
        self._pending_seek_ms = None
        self._layer = None  # 宽视口层按新素材重建，锚点一并作废
        self._layer_anchor_ms = None
        self._layer_left_ms = None
        self._fit_mode = model is not None
        if model is not None:
            self.fit()  # 新素材默认整段铺满；宽度未定时由 resizeEvent 再补一次
        self.update()

    def model(self) -> ClipTimelineModel | None:
        return self._model

    def set_fps(self, fps: float | None) -> None:
        """素材帧率：已知时拖动胶囊用真帧号时码，未知回退百分秒。"""
        self._fps = fps if fps is not None and fps > 0 else None
        self.update()

    def set_peaks(self, peaks: tuple[tuple[float, float], ...]) -> None:
        """收下全时长峰值层，并按本素材最大峰归一化。

        不归一化时轻素材（如 -20dB 配音）的波形只有几像素高，整条音轨
        看着像空的；拉到满幅后剪辑可读性一致，代价只是丢掉绝对响度信息。
        """
        self._peaks = peaks
        loudest = max((max(high, -low) for low, high in peaks), default=0.0)
        self._peak_scale = 1.0 / loudest if loudest > 1e-6 else 1.0
        self.update()

    def set_filmstrip(self, strip: QPixmap | None, frames: int) -> None:
        """挂载整条胶片带；帧数决定时间→列的线性映射，缩放时零重抽。"""
        self._strip = strip
        self._strip_frames = max(0, frames)
        self.update()

    # ---------------------------------------------------------- 静音切句提案

    def set_proposals(self, proposals: list[tuple[int, int]], *,
                      on: set[int] | None = None, mode: bool = True) -> None:
        """候选语音段：确认模式下画成可勾选色带，点一下勾/取消一段。"""
        self._proposals = tuple((int(a), int(b)) for a, b in proposals)
        self._proposal_on = (set(range(len(self._proposals))) if on is None
                             else set(on))
        self._proposal_mode = mode
        self.update()

    def clear_proposals(self) -> None:
        self._proposals = ()
        self._proposal_on = set()
        self._proposal_mode = False
        self.update()

    def proposal_selection(self) -> list[tuple[int, int]]:
        return [self._proposals[index]
                for index in sorted(self._proposal_on)
                if index < len(self._proposals)]

    def proposal_state(self) -> tuple[int, int]:
        """(候选总数, 已勾选数)：确认条文案用。"""
        return len(self._proposals), len(self._proposal_on)

    def _proposal_at(self, ms: int) -> int | None:
        for index, (start, end) in enumerate(self._proposals):
            if start <= ms < end:
                return index
        return None

    # ---------------------------------------------------------- 选区（入点/出点）

    def set_region(self, start_ms: int, end_ms: int) -> None:
        """设置 I/O 选区（对齐剪映）：仅作显示与「仅保留选区」依据，不改模型。"""
        if self._model is None:
            return
        start = max(0, min(self._model.duration_ms, int(start_ms)))
        end = max(0, min(self._model.duration_ms, int(end_ms)))
        if end - start < MIN_CLIP_MS:
            return
        self._region = (start, end)
        self.update()

    def clear_region(self) -> None:
        if self._region is not None:
            self._region = None
            self.update()

    def region(self) -> tuple[int, int] | None:
        return self._region

    def jump_cut_point(self, direction: int) -> None:
        """跳到上一/下一个分割点（段边界与素材首尾；对齐剪映 ↑/↓ 走切点）。"""
        if self._model is None:
            return
        points = {0, self._model.duration_ms}
        for segment in self._model.segments:
            points.add(segment.start_ms)
            points.add(segment.end_ms)
        playhead = self._model.playhead_ms
        if direction < 0:
            before = [point for point in points if point < playhead]
            target = max(before) if before else 0
        else:
            after = [point for point in points if point > playhead]
            target = min(after) if after else self._model.duration_ms
        self.seek(target)

    # ---------------------------------------------------------------- view

    def ms_per_px(self) -> float:
        return self._ms_per_px

    def _lane_w(self) -> int:
        return max(1, self._paint_width() - HEADER_W - 2)

    def _paint_width(self) -> int:
        """静态层渲染期的画布宽（宽视口=3×视口）；live 叠层=视口宽。"""
        return self._width_override if self._width_override is not None else self.width()

    def _visible_ms(self) -> float:
        return max(1.0, self._ms_per_px * self._lane_w())

    def _x_to_ms(self, x: int) -> int:
        return int(self._offset_ms + max(0, x - HEADER_W) * self._ms_per_px)

    def _ms_to_x(self, position_ms: float) -> int:
        return HEADER_W + int((position_ms - self._offset_ms) / self._ms_per_px)

    def _ms_to_fx(self, position_ms: float) -> float:
        return HEADER_W + (position_ms - self._offset_ms) / self._ms_per_px

    def _clamp_offset(self) -> None:
        if self._model is None:
            self._offset_ms = 0.0
            return
        limit = max(0.0, self._model.duration_ms - self._visible_ms())
        self._offset_ms = max(0.0, min(limit, self._offset_ms))

    def fit(self) -> None:
        """整段素材铺满轨道，并留在适应态：随后拉伸窗口继续跟着铺满。"""
        if self._model is None:
            return
        self._fit_mode = True
        self._apply_fit()
        self.zoom_changed.emit()
        self.update()

    def _apply_fit(self) -> None:
        # 与 set_ms_per_px 同一上限：长素材 fit 时夹在 400ms/px，换取滑条/倍率
        # 口径一致、按「-」不再从 3.8s/px 断崖跳到 400ms/px。代价是 1 小时素材
        # 不能一屏看全片（可见约 400s），全片概览改为拖动/滚轮平移浏览；动态
        # 上限会与页面固定的 [2,400] 滑条映射脱节，本批不动页面，故取夹紧方案。
        self._ms_per_px = max(
            MS_PER_PX_MIN,
            min(MS_PER_PX_MAX, self._model.duration_ms / self._lane_w()))
        self._offset_ms = 0.0

    def set_ms_per_px(self, value: float, anchor_ms: int | None = None) -> None:
        """改缩放：默认把播放头钉在屏幕原位，Ctrl+滚轮时以光标为锚。"""
        if self._model is None:
            return
        anchor = self._model.playhead_ms if anchor_ms is None else anchor_ms
        anchor_x = self._ms_to_fx(anchor)
        self._ms_per_px = max(MS_PER_PX_MIN, min(MS_PER_PX_MAX, value))
        self._fit_mode = False
        self._offset_ms = anchor - (anchor_x - HEADER_W) * self._ms_per_px
        self._clamp_offset()
        self.zoom_changed.emit()
        self.update()

    def zoom_in(self) -> None:
        self.set_ms_per_px(self._ms_per_px / ZOOM_STEP)

    def zoom_out(self) -> None:
        self.set_ms_per_px(self._ms_per_px * ZOOM_STEP)

    def zoom_ratio(self) -> float:
        """0..1 的缩放档位，供页面滑条回显（对数刻度）。"""
        span = MS_PER_PX_MAX / MS_PER_PX_MIN
        ratio = (MS_PER_PX_MAX / max(self._ms_per_px, MS_PER_PX_MIN) - 1.0) / (span - 1.0)
        return max(0.0, min(1.0, ratio))

    def reveal_playhead(self) -> None:
        """播放头被挤出视口时把它滚回来（键盘步进/修边后）。"""
        if self._model is None:
            return
        playhead = self._model.playhead_ms
        right = self._offset_ms + self._visible_ms()
        if playhead < self._offset_ms:
            self._offset_ms = max(0.0, playhead - self._visible_ms() * 0.1)
        elif playhead > right - self._ms_per_px * 16:
            self._offset_ms = playhead - self._visible_ms() * 0.85
        self._clamp_offset()

    def seek(self, ms: int, *, emit: bool = True) -> None:
        if self._model is None:
            return
        self._model.seek(ms)
        self.reveal_playhead()
        if emit:
            self.seek_requested.emit(self._model.playhead_ms)
        self.update()

    def nudge(self, delta_ms: int) -> None:
        if self._model is None:
            return
        self.seek(self._model.playhead_ms + delta_ms)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._model is None:
            return
        if self._fit_mode:
            # 适应态：宽度一变就重新铺满，"0 ms/px / 半屏空白"就是这么来的
            self._apply_fit()
            self.zoom_changed.emit()
        else:
            self._clamp_offset()
        self.update()

    # ---------------------------------------------------------------- hit

    def is_gesture_active(self) -> bool:
        """鼠标手势进行中（页面据此忽略播放器位置回写并暂停播放）。"""
        return self._gesture_active

    def _set_gesture_active(self, active: bool) -> None:
        if self._gesture_active == active:
            return
        self._gesture_active = active
        if active:
            self.gesture_started.emit()
        else:
            self.gesture_finished.emit()

    def _edge_hit_at(self, x: int) -> tuple[str, int, int] | None:
        """任意段（含未选中）的边缘命中：(模式, 段下标, 边界 ms)。

        按下时据此先选中命中段再进入修边，光标语义（SizeHor）与实际行为
        一致；相邻段共享边界时优先选中段。
        """
        if self._model is None:
            return None
        grab = self._edge_grab_px()
        fallback: tuple[str, int, int] | None = None
        for index, segment in enumerate(self._model.segments):
            for mode, edge in (("trim_l", segment.start_ms),
                               ("trim_r", segment.end_ms)):
                if abs(x - self._ms_to_x(edge)) > grab:
                    continue
                hit = (mode, index, edge)
                if index == self._model.selected:
                    return hit
                if fallback is None:
                    fallback = hit
        return fallback

    def _snap(self, ms: int, moving: ClipSegment | None = None) -> int:
        """吸附到段边界与素材首尾；容差 = min(5px 折算, SNAP_ABS_MS)。

        像素折算让各缩放档手感一致，但 400ms/px 时 5px 等于 2s，会把单击/
        修边拉离目标；绝对上限保证贴边精度，命中目标记录到
        `_snap_guide_ms`，由叠层画参考线（不进静态层缓存键）。
        """
        self._snap_guide_ms = None
        if self._model is None:
            return ms
        tolerance = min(self._snap_px() * self._ms_per_px, float(SNAP_ABS_MS))
        best, dist = ms, tolerance
        matched = False
        edges: list[int] = [0, self._model.duration_ms]
        for segment in self._model.segments:
            if segment is moving:
                continue
            edges.extend((segment.start_ms, segment.end_ms))
        for edge in edges:
            gap = abs(edge - ms)
            if gap <= dist:
                best, dist = edge, gap
                matched = True
        if matched:
            self._snap_guide_ms = best
            return best
        return ms

    # ---------------------------------------------------------------- events

    def wheelEvent(self, event) -> None:
        if self._model is None:
            return
        delta = event.angleDelta().y() or event.angleDelta().x()
        if not delta:
            return
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            # 滚轮向上 = 放大（ms/px 变小）并与缩放按钮方向一致；
            # 此前取反，手感是"向上越看越远"
            self.set_ms_per_px(self._ms_per_px * (1.0 / ZOOM_STEP if delta > 0
                                                  else ZOOM_STEP),
                               anchor_ms=self._x_to_ms(int(event.position().x())))
            return
        self._fit_mode = False
        self._offset_ms += self._visible_ms() * (0.15 if delta < 0 else -0.15)
        self._clamp_offset()
        self.update()

    def mousePressEvent(self, event) -> None:
        if self._model is None or event.button() != Qt.MouseButton.LeftButton:
            return
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        x = int(event.position().x())
        if x < HEADER_W:
            return
        self._press_x = x
        self._press_ms = self._x_to_ms(x)
        self._drag_pos = QPointF(event.position())
        self._snap_guide_ms = None
        if event.position().y() <= RULER_H:
            # 单击标尺只落精确位置；只有拖动擦洗才吸附（Ctrl 可临时脱吸）
            self._drag_mode = "scrub"
            self.setCursor(Qt.CursorShape.IBeamCursor)
            self._apply_scrub(self._press_ms, snap=False)
            self.update()
            return
        if self._proposal_mode:
            # 确认模式：点击只负责勾/取消候选段，编辑手势一律让位
            hit = self._proposal_at(self._press_ms)
            if hit is not None:
                if hit in self._proposal_on:
                    self._proposal_on.discard(hit)
                else:
                    self._proposal_on.add(hit)
                self.selection_changed.emit()
                self.update()
                return
        self._gesture_open = False
        self._pending_seek_ms = None  # 新手势开始：上一把的待提交寻址作废
        # 手势活动态不在这里置位：纯点选/单击空洞不应暂停播放，
        # 等 mouseMove 真正越过拖动阈值再置位（B1 收窄）
        # 光标已承诺"边缘可拖"：命中任意段边缘时先选中该段再进修边，
        # 不再把第一次拖边解释成整段平移。
        edge = self._edge_hit_at(x)
        if edge is not None:
            self._drag_mode, edge_index, _edge_ms = edge
            if self._model.selected != edge_index:
                self._model.selected = edge_index
                self.selection_changed.emit()
            self.update()
            return
        self._drag_mode = ""
        hit = self._model.segment_at(self._press_ms)
        if hit is None:
            self._drag_mode = "marquee"
            self._marquee = (self._press_ms, self._press_ms)
            self._apply_scrub(self._press_ms, snap=False)
        else:
            if hit != self._model.selected:
                self._model.selected = hit
                self.selection_changed.emit()
            self._drag_mode = "pending_move"
            self._apply_scrub(self._press_ms)
        self.update()

    def _mark_drag_started(self, x: int) -> None:
        """越过拖动阈值才算“开始拖动”：纯点选不暂停播放（B1 收窄）。"""
        if abs(x - self._press_x) > DRAG_THRESHOLD_PX:
            self._set_gesture_active(True)

    def mouseMoveEvent(self, event) -> None:
        if self._model is None:
            return
        x = int(event.position().x())
        self._drag_pos = QPointF(event.position())
        self._hover_ms = self._x_to_ms(x) if (x >= HEADER_W
                                              and event.position().y() > RULER_H) else None
        ms = self._x_to_ms(x)
        # 对齐剪映「按住 Ctrl 临时取消吸附」：修边/擦洗需要脱吸精修时不必进设置
        bypass = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        if self._drag_mode == "scrub":
            self._mark_drag_started(x)
            self._apply_scrub(ms, snap=not bypass)
        elif self._drag_mode in ("trim_l", "trim_r"):
            self._mark_drag_started(x)
            self.setCursor(Qt.CursorShape.SizeHorCursor)
            self._apply_trim(ms, snap=not bypass)
        elif self._drag_mode == "pending_move":
            if abs(x - self._press_x) > DRAG_THRESHOLD_PX:
                self._drag_mode = "move"
                self._set_gesture_active(True)
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                segment = self._model.selected_segment
                self._move_delta = (self._press_ms - segment.start_ms
                                    if segment else 0)
            self.update()
            return
        elif self._drag_mode == "move":
            self._set_gesture_active(True)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self._apply_move(ms)
        elif self._drag_mode == "marquee" and self._marquee is not None:
            self._mark_drag_started(x)
            self._marquee = (self._marquee[0], ms)
            self._apply_scrub(ms, snap=False)
        elif not self._drag_mode:
            self._update_cursor(x, event.position().y())
        self.update()

    def _update_cursor(self, x: int, y: float) -> None:
        """光标即 affordance：标尺擦洗、任意段边缘修边、段上拖动、空洞框选。"""
        if y <= RULER_H:
            self.setCursor(Qt.CursorShape.IBeamCursor)
        elif self._edge_hit_at(x) is not None:
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif self._model is not None and self._model.segment_at(self._x_to_ms(x)) is not None:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event) -> None:
        if self._model is None:
            return
        self._model.end_gesture()
        self._gesture_open = False
        self._gesture_bounds = None  # 解冻静态层：下一次 paint 按提交后边界重建
        if self._pending_seek_ms is not None:
            # 修剪手势只在此刻解码寻址一次；预览落点 = 松手时的边界
            self.seek_requested.emit(self._pending_seek_ms)
            self._pending_seek_ms = None
        if self._drag_mode == "marquee" and self._marquee is not None:
            start, end = sorted(self._marquee)
            self._marquee = None
            if (end - start > self._ms_per_px * DRAG_THRESHOLD_PX
                    and self._model.add_segment(start, end) is not None):
                self.selection_changed.emit()
        self._drag_mode = ""
        self._snap_guide_ms = None
        if self._drag_pos is not None:
            self._update_cursor(int(self._drag_pos.x()), self._drag_pos.y())
        else:
            self._restore_cursor()
        self._drag_pos = None
        self._set_gesture_active(False)
        self.update()

    def _restore_cursor(self) -> None:
        """手势结束后按指针位置恢复光标（无悬停信息时退回指针态）。"""
        if self._model is not None and self._hover_ms is not None:
            self._update_cursor(int(self._ms_to_fx(self._hover_ms)),
                                self.height() - 2)
        else:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

    def keyPressEvent(self, event) -> None:
        """Esc 取消进行中的拖拽：按手势快照回滚段边界，不追加撤销步。"""
        if event.key() == Qt.Key.Key_Escape and self._gesture_open:
            self._cancel_gesture()
            event.accept()
            return
        super().keyPressEvent(event)

    def _cancel_gesture(self) -> None:
        """用 `_gesture_bounds` 回滚到按下前，并摘掉本次手势压入的空撤销步。

        回滚后段表与按下前一致，若保留 begin_gesture 的快照，第一次 Ctrl+Z
        会是一次"什么都没变"的空撤销；取消即视为这次手势从未发生。
        """
        if self._model is None or self._gesture_bounds is None:
            return
        self._model.abort_gesture()
        for segment, (start, end) in zip(self._model.segments,
                                         self._gesture_bounds):
            segment.start_ms, segment.end_ms = start, end
        self._gesture_open = False
        self._gesture_bounds = None
        self._drag_mode = ""
        self._drag_pos = None
        self._snap_guide_ms = None
        self._pending_seek_ms = None
        self._marquee = None
        self.selection_changed.emit()
        self._restore_cursor()
        self._set_gesture_active(False)
        self.update()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self._hover_ms = None
        self.update()

    def contextMenuEvent(self, event) -> None:
        """轨道右键菜单（对齐剪映）：编辑动作统一发信号给页面，不走旁路。

        动作可用性在此裁定（段上才能分割/删除、有选区才能仅保留、有历史
        才能撤销重做），执行全部交页面——撤销栈、按钮态、播放器寻址才能
        与工具条/快捷键路径保持同一份语义。
        """
        if self._model is None:
            return
        ms = self._x_to_ms(int(event.pos().x()))
        on_segment = self._model.segment_at(ms) is not None
        menu = QMenu(self)
        split = menu.addAction(_MENU_SPLIT)
        split.setEnabled(on_segment)
        delete = menu.addAction(_MENU_DELETE)
        delete.setEnabled(on_segment)
        keep = menu.addAction(_MENU_KEEP_REGION)
        keep.setEnabled(self._region is not None)
        menu.addSeparator()
        undo = menu.addAction(_MENU_UNDO)
        undo.setEnabled(self._model.can_undo)
        redo = menu.addAction(_MENU_REDO)
        redo.setEnabled(self._model.can_redo)
        chosen = menu.exec(event.globalPos())
        if chosen is None:
            return
        action_by_item = {
            split: "split", delete: "delete", keep: "keep_region",
            undo: "undo", redo: "redo",
        }
        action = action_by_item.get(chosen)
        if action is not None:
            self.edit_action.emit(action, ms)

    # ---------------------------------------------------------------- drags

    def _apply_scrub(self, ms: int, *, snap: bool = True) -> None:
        if self._model is None:
            return
        if not snap:
            self._snap_guide_ms = None
        self._model.seek(self._snap(ms) if snap else ms)
        self.reveal_playhead()
        self.seek_requested.emit(self._model.playhead_ms)

    def _apply_trim(self, ms: int, *, snap: bool = True) -> None:
        segment = self._model.selected_segment if self._model else None
        if segment is None or self._model is None or self._model.selected is None:
            return
        if not self._gesture_open:
            self._model.begin_gesture("trim")
            self._freeze_gesture_bounds()
            self._gesture_open = True
        if not snap:
            self._snap_guide_ms = None
        snapped = self._snap(ms, moving=segment) if snap else ms
        index = self._model.selected
        # 邻段边界是硬约束：修边不得越过前一段 end / 后一段 start，
        # 否则模型"排序不重叠"被破坏，「导出全部保留段」会重复导出同一段画面。
        if self._drag_mode == "trim_l":
            lower = (self._model.segments[index - 1].end_ms
                     if index > 0 else 0)
            segment.start_ms = max(
                lower, min(snapped, segment.end_ms - MIN_CLIP_MS))
        else:
            upper = (self._model.segments[index + 1].start_ms
                     if index + 1 < len(self._model.segments)
                     else self._model.duration_ms)
            segment.end_ms = min(
                upper, max(snapped, segment.start_ms + MIN_CLIP_MS))
        edge = (segment.start_ms if self._drag_mode == "trim_l"
                else segment.end_ms)
        self._model.seek(edge)
        # 修剪拖拽不逐帧外发 seek：QMediaPlayer.setPosition 是异步重解码，被
        # move 频率连发会排队、预览滞后。播放头显示照走模型，真正的解码寻址
        # 压到 mouseReleaseEvent 一次性提交（对齐 _on_scrub_moved 的 emit=False 模式）。
        self._pending_seek_ms = edge
        self.selection_changed.emit()

    def _apply_move(self, ms: int) -> None:
        if self._model is None:
            return
        if not self._gesture_open:
            self._model.begin_gesture("move")
            self._freeze_gesture_bounds()
            self._gesture_open = True
        if self._model.move_selected(ms - self._move_delta, record=False):
            self.selection_changed.emit()

    def _freeze_gesture_bounds(self) -> None:
        """手势开始时拍下段边界快照：静态层在手势期内保持手势前状态。"""
        if self._model is not None:
            self._gesture_bounds = tuple((s.start_ms, s.end_ms)
                                         for s in self._model.segments)

    # ---------------------------------------------------------------- paint

    def paintEvent(self, event) -> None:
        colors = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        if self._model is None:
            painter.fillRect(self.rect(), colors["clip_canvas"])
            self._paint_empty(painter, colors)
            return
        # 静态层（轨道/胶片带/波形/切线/标尺/轨道头/提案带）缓存成离屏图：
        # 播放与擦洗每 tick 只改播放头，全量重绘实测 27~47ms，缓存后每 tick
        # 只剩一次 blit + 叠层画线
        key = self._static_key()
        if (self._layer is None or self._layer_key != key
                or not self._layer_covers_offset()):
            self._render_layer(colors, key)
        # 宽视口层按 offset 平移 blit：层左缘 = 锚点前一屏
        if self._layer_anchor_ms is not None and self._layer_left_ms is not None:
            shift = (self._layer_left_ms - self._offset_ms) / self._ms_per_px
            painter.drawPixmap(QPointF(shift, 0.0), self._layer)
        else:
            painter.drawPixmap(0, 0, self._layer)
        self._paint_headers(painter, colors)  # 轨道头是 chrome：不随平移，每帧重绘
        self._paint_marquee(painter, colors)
        self._paint_hover(painter, colors)
        if self._gesture_bounds is not None:
            # 手势期静态层冻结在手势前状态，修剪/平移的实时边界画成叠层
            self._paint_gesture_overlay(painter, colors)
        self._paint_playhead(painter, colors)
        # 吸附线与胶囊画在播放头之后：命中的边通常就是播放头落点，
        # 画在下面会被播放头整条盖掉，用户看不出"吸上了"。
        self._paint_snap_guide(painter, colors)
        self._paint_drag_readout(painter, colors)
        painter.setPen(QPen(_tint(colors["clip_grid"], 200), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))

    def _paint_gesture_overlay(self, painter: QPainter, colors: dict[str, QColor]) -> None:
        """手势期叠层：选中段实时边界。半透明画布色盖掉静态层里的旧段残影，
        描边给出可读的活动边界；释放提交后由常规缓存键失效整体重建一次。"""
        segment = self._model.selected_segment if self._model else None
        if segment is None:
            return
        mask = QColor(colors["clip_canvas"])
        mask.setAlpha(170)
        line = QPen(colors["clip_selected"], 2)
        for lane in (self._video_lane(), self._audio_lane()):
            left = max(float(lane.left()), self._ms_to_fx(segment.start_ms))
            right = min(float(lane.right()), self._ms_to_fx(segment.end_ms))
            if right <= left:
                continue
            rect = QRectF(left, lane.y() + 1, max(1.0, right - left), lane.height() - 2)
            path = QPainterPath()
            path.addRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), RADIUS, RADIUS)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(mask)
            painter.drawPath(path)
            painter.setPen(line)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)

    def _paint_segment_outline(self, painter: QPainter, index: int,
                               color: QColor, width: float) -> None:
        """整段描边（两轨）：悬停反馈用，不参与静态层缓存。"""
        if self._model is None or not (0 <= index < len(self._model.segments)):
            return
        segment = self._model.segments[index]
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(color, width))
        for lane in (self._video_lane(), self._audio_lane()):
            left = max(float(lane.left()), self._ms_to_fx(segment.start_ms))
            right = min(float(lane.right()), self._ms_to_fx(segment.end_ms))
            if right <= left:
                continue
            rect = QRectF(left, lane.y() + 1, right - left, lane.height() - 2)
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1),
                                    RADIUS - 1, RADIUS - 1)

    def _paint_snap_guide(self, painter: QPainter,
                          colors: dict[str, QColor]) -> None:
        """吸附命中的目标边参考线：叠层表达，不击穿静态层缓存。"""
        if self._snap_guide_ms is None:
            return
        x = self._ms_to_x(self._snap_guide_ms)
        if x < HEADER_W or x > self.width() - 1:
            return
        top = float(RULER_H)
        bottom = float(self.height() - 2)
        painter.setPen(QPen(_tint(colors["clip_selected_glow"], 150), 5))
        painter.drawLine(QPointF(x, top), QPointF(x, bottom))
        painter.setPen(QPen(colors["clip_selected"], 2))
        painter.drawLine(QPointF(x, top), QPointF(x, bottom))

    def _paint_drag_readout(self, painter: QPainter,
                            colors: dict[str, QColor]) -> None:
        """拖动点旁的小胶囊：修边显示边界时码，平移显示相对位移。"""
        if not self._gesture_open or self._drag_mode not in (
                "trim_l", "trim_r", "move"):
            return
        segment = self._model.selected_segment if self._model else None
        if segment is None:
            return
        if self._drag_mode == "trim_l":
            text = format_tc(segment.start_ms, self._fps)
            x = self._ms_to_fx(segment.start_ms)
        elif self._drag_mode == "trim_r":
            text = format_tc(segment.end_ms, self._fps)
            x = self._ms_to_fx(segment.end_ms)
        else:
            base = segment.start_ms
            if (self._gesture_bounds is not None
                    and self._model.selected is not None
                    and 0 <= self._model.selected < len(self._gesture_bounds)):
                base = self._gesture_bounds[self._model.selected][0]
            delta = segment.start_ms - base
            text = ("+" if delta >= 0 else "-") + format_tc(abs(delta), self._fps)
            x = (self._drag_pos.x() if self._drag_pos is not None
                 else self._ms_to_fx(segment.start_ms))
        y = (self._drag_pos.y() if self._drag_pos is not None
             else self._video_lane().center().y())
        font = QFont(self.font())
        font.setPointSizeF(max(6.5, font.pointSizeF() - 2.5))
        font.setBold(True)
        painter.setFont(font)
        width = QFontMetrics(font).horizontalAdvance(text) + 14
        left = min(max(x - width / 2.0, HEADER_W + 2.0),
                   self.width() - width - 2.0)
        top = min(max(y - 28.0, RULER_H + 2.0), self.height() - 22.0)
        pill = QRectF(left, top, width, 18)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colors["clip_playhead"])
        painter.drawRoundedRect(pill, 9, 9)
        painter.setPen(colors["clip_playhead_text"])
        painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, text)

    def _layer_covers_offset(self) -> bool:
        """当前 offset 是否仍在层的平移余量内（锚点 ± 一屏）。"""
        if self._layer_anchor_ms is None:
            return False
        viewport = self._visible_ms()
        return (self._offset_ms >= self._layer_anchor_ms - viewport
                and self._offset_ms <= self._layer_anchor_ms + viewport)

    def _static_key(self) -> tuple:
        """静态层失效键：任何影响轨道内容的状态都在里面。

        offset 故意不在：宽视口层靠 `_layer_covers_offset` 判平移余量，
        真越界才重锚重建；手势期段边界被 `_gesture_bounds` 快照顶替：
        边界每帧变化不再击穿缓存，实时状态由 `_paint_gesture_overlay` 叠层表达。
        """
        model = self._model
        bounds = (self._gesture_bounds if self._gesture_bounds is not None else
                  tuple((s.start_ms, s.end_ms) for s in model.segments))
        return (self.width(), self.height(), round(self._ms_per_px, 4),
                theme.current(),
                round(self._scale, 4), id(self._strip), self._strip_frames,
                id(self._peaks), model.selected,
                bounds,
                self._proposals, frozenset(self._proposal_on),
                self._proposal_mode, self._region)

    def _render_layer(self, colors: dict[str, QColor], key: tuple) -> None:
        dpr = max(1.0, self.devicePixelRatioF())
        viewport_w = max(1, self.width())
        canvas_w = viewport_w * 3  # 视口 ± 各一屏：播放跟随先平移，越界才重锚
        anchor = self._offset_ms
        viewport_ms = self._visible_ms()  # 先按视口宽取，别吃到下面的覆盖值
        layer = QPixmap(int(canvas_w * dpr), int(max(1, self.height()) * dpr))
        layer.setDevicePixelRatio(dpr)
        layer.fill(Qt.GlobalColor.transparent)
        painter = QPainter(layer)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        painter.fillRect(QRect(0, 0, canvas_w, self.height()), colors["clip_canvas"])
        self._width_override = canvas_w
        self._offset_ms = anchor - viewport_ms  # 渲染原点 = 锚点前一屏
        try:
            self._paint_lanes(painter, colors)
            self._paint_track(painter, colors, self._video_lane(), "video")
            self._paint_track(painter, colors, self._audio_lane(), "audio")
            self._paint_cut_lines(painter, colors)
            self._paint_proposals(painter, colors)
            self._paint_region(painter, colors)
            self._paint_ruler(painter, colors)
            # 轨道头（chrome）不在层里：它钉在屏幕左侧，不能随平移走
        finally:
            self._width_override = None
            self._offset_ms = anchor
        painter.end()
        self._layer = layer
        self._layer_key = key
        self._layer_anchor_ms = anchor
        self._layer_left_ms = anchor - viewport_ms

    def sizeHint(self) -> QSize:
        return QSize(theme.scaled(900, self._scale), theme.scaled(260, self._scale))

    def _paint_empty(self, painter: QPainter, colors: dict[str, QColor]) -> None:
        box = QRectF(self.rect().adjusted(16, 16, -17, -17))
        painter.setPen(QPen(colors["clip_grid"], 1, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(box, 10, 10)
        middle = box.center().y()
        title_font = QFont(self.font())
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.setPen(colors["clip_header_text"])
        painter.drawText(QRectF(box.left(), middle - 30, box.width(), 22),
                         Qt.AlignmentFlag.AlignCenter,
                         _EMPTY_TITLE)
        hint_font = QFont(title_font)
        hint_font.setBold(False)
        hint_font.setPointSizeF(max(7.5, hint_font.pointSizeF() - 2))
        painter.setFont(hint_font)
        painter.setPen(colors["clip_muted"])
        painter.drawText(QRectF(box.left(), middle + 2, box.width(), 20),
                         Qt.AlignmentFlag.AlignCenter,
                         _EMPTY_HINT)

    def _paint_lanes(self, painter: QPainter, colors: dict[str, QColor]) -> None:
        """轨道底 = 空洞色：保留段随后覆盖，未覆盖处天然读作"已裁掉"。

        有意保留 1px 描边（drawRoundedRect 顺带描笔）：无边轨在浅色主题下
        会和卡片底糊成一片，看不出这里有两条轨。
        """
        painter.setPen(QPen(_tint(colors["clip_grid"], 170), 1))
        painter.setBrush(colors["clip_empty"])
        for lane in (self._video_lane(), self._audio_lane()):
            painter.drawRoundedRect(QRectF(lane).adjusted(0.5, 0.5, -1.5, -1.5),
                                    RADIUS, RADIUS)

    def _lane_geometry(self) -> tuple[int, int, int, int]:
        """轨道区高度自适应：吃掉面板剩余空间，不留黑底空白。

        返回 (top, gap, video_h, audio_h)。两轨间距只在这一处决定，
        此前 `_audio_lane` 用 `video_h > 58` 反推 gap，与 `_lane_geometry`
        的 `body > 130` 判据不一致，窗口拉伸时轨间距会跳变。
        """
        top = RULER_H + 4
        body = max(76, self.height() - top - 6)
        gap = LANE_GAP if body > 130 else 5
        video_h = max(58, int((body - gap) * 0.58)) if body > 130 else (body - gap) // 2
        return top, gap, video_h, body - gap - video_h

    def _video_lane(self) -> QRect:
        top, _gap, video_h, _audio_h = self._lane_geometry()
        return QRect(HEADER_W, top, self._paint_width() - HEADER_W - 2, video_h)

    def _audio_lane(self) -> QRect:
        top, gap, video_h, audio_h = self._lane_geometry()
        return QRect(HEADER_W, top + video_h + gap,
                     self._paint_width() - HEADER_W - 2, audio_h)

    def _segment_rects(self, lane: QRect) -> list[tuple[int, QRectF]]:
        out: list[tuple[int, QRectF]] = []
        for index, segment in enumerate(self._model.segments):
            left = max(float(lane.left()), self._ms_to_fx(segment.start_ms))
            right = min(float(lane.right()), self._ms_to_fx(segment.end_ms))
            if right <= left:
                continue
            out.append((index, QRectF(left, lane.y() + 1,
                                      max(1.0, right - left), lane.height() - 2)))
        return out

    def _paint_track(self, painter: QPainter, colors: dict[str, QColor],
                     lane: QRect, kind: str) -> None:
        selected = self._model.selected
        for index, rect in self._segment_rects(lane):
            path = QPainterPath()
            path.addRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5),
                                RADIUS, RADIUS)
            painter.save()
            painter.setClipPath(path)
            painter.fillPath(path, self._clip_brush(colors, kind, rect))
            if kind == "video":
                self._paint_filmstrip(painter, colors, rect, index,
                                      index == selected)
            else:
                self._paint_wave(painter, colors, rect, index, index == selected)
            painter.restore()
            self._paint_chrome(painter, colors, rect, index, kind,
                               index == selected)

    def _clip_brush(self, colors: dict[str, QColor], kind: str,
                    rect: QRectF) -> QLinearGradient:
        """片段底永远是本轨渐变色：选中态交给描边与轻纱，不靠整块换色。

        曾经选中即整块铺 `clip_selected` 实色，结果音频轨糊成一条纯色带、
        视频轨胶片带被盖掉——"选中"反而最难读。
        """
        if kind == "video":
            top, mid, bottom = (colors["clip_video_top"], colors["clip_video"],
                                colors["clip_video_bottom"])
        else:
            top, mid, bottom = (colors["clip_audio_top"], colors["clip_audio"],
                                colors["clip_audio_bottom"])
        grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        grad.setColorAt(0.0, top)
        grad.setColorAt(0.5, mid)
        grad.setColorAt(1.0, bottom)
        return grad

    def _visible_frame_range(self, rect: QRectF, segment: ClipSegment) -> tuple[int, int]:
        """胶片带只遍历「段 ∩ 视口」覆盖的帧号（P2-6）：长素材上全量迭代是纯浪费。"""
        duration = max(1, self._model.duration_ms)
        per_ms = duration / self._strip_frames
        ms_left = self._offset_ms + (rect.left() - HEADER_W) * self._ms_per_px
        ms_right = self._offset_ms + (rect.right() - HEADER_W) * self._ms_per_px
        lo = max(float(segment.start_ms), ms_left, 0.0)
        hi = min(float(segment.end_ms), ms_right, float(duration))
        first = max(0, int(lo / per_ms))
        last = min(self._strip_frames - 1, int(hi / per_ms))
        return first, last

    def _paint_filmstrip(self, painter: QPainter, colors: dict[str, QColor],
                         rect: QRectF, index: int, selected: bool) -> None:
        """时间→帧列线性切片；单帧窄于一像素时退回纯色，避免摩尔纹。"""
        strip = self._strip
        if (strip is None or self._strip_frames <= 0 or strip.isNull()
                or rect.width() < 2):
            return
        duration = max(1, self._model.duration_ms)
        per_ms = duration / self._strip_frames
        if self._ms_per_px > per_ms * 0.9:
            return
        segment = self._model.segments[index]
        column_w = strip.width() / self._strip_frames
        first_frame, last_frame = self._visible_frame_range(rect, segment)
        for frame in range(first_frame, last_frame + 1):
            first, last = frame * per_ms, (frame + 1) * per_ms
            start = max(first, segment.start_ms)
            end = min(last, segment.end_ms)
            if end <= start:
                continue
            left, right = self._ms_to_fx(start), self._ms_to_fx(end)
            if right < rect.left() or left > rect.right():
                continue
            source = QRectF(frame * column_w + (start - first) / per_ms * column_w,
                            0.0, (end - start) / per_ms * column_w,
                            float(strip.height()))
            painter.drawPixmap(QRectF(left, rect.y(), right - left, rect.height()),
                               strip, source)
        # 胶片带之上只压一层轻纱：选中给强调色、未选中给一点点暗纱统一色调，
        # 压重了会把画面盖成色块，胶片带就白画了
        wash = _tint(colors["clip_selected"], 54) if selected else _tint(
            colors["clip_scrim"], 18)
        painter.fillRect(rect, wash)

    def _paint_wave(self, painter: QPainter, colors: dict[str, QColor],
                    rect: QRectF, index: int, selected: bool) -> None:
        segment = self._model.segments[index]
        mid = rect.center().y()
        if not self._peaks:
            painter.setPen(QPen(_tint(colors["clip_wave"], 110), 1,
                                Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(rect.left(), mid), QPointF(rect.right(), mid))
            return
        total = len(self._peaks)
        duration = max(1, self._model.duration_ms)
        amp = max(2.0, rect.height() * 0.44)
        scale = self._peak_scale * amp
        step = 1 if rect.width() < 1600 else 2
        # 峰值槽位直接映射（P2-5）：列范围先夹到「段 ∩ 视口」，每列（≈step px）
        # 覆盖的槽位取幅值极值——缩小时不丢峰（旧逐像素抽样会漏峰），x→ms
        # 内联直算省每像素一次函数调用
        column_left = self._ms_to_fx(max(segment.start_ms, self._x_to_ms(int(rect.left()))))
        column_right = self._ms_to_fx(min(segment.end_ms, self._x_to_ms(int(rect.right()))))
        if column_right < column_left:
            return
        first_column = max(0, int((column_left - rect.left()) // step))
        last_column = int((column_right - rect.left()) // step) + 1
        upper: list[QPointF] = []
        lower: list[QPointF] = []
        for column in range(first_column, last_column + 1):
            x = rect.left() + column * step
            ms_a = self._offset_ms + (x - HEADER_W) * self._ms_per_px
            ms_b = ms_a + step * self._ms_per_px
            s0 = min(total - 1, max(0, int(max(ms_a, segment.start_ms) / duration * total)))
            s1 = min(total - 1, max(0, int(min(ms_b, segment.end_ms) / duration * total)))
            low, high = self._peaks[s0]
            for slot in range(s0 + 1, s1 + 1):
                low2, high2 = self._peaks[slot]
                if low2 < low:
                    low = low2
                if high2 > high:
                    high = high2
            upper.append(QPointF(x, mid - max(0.7, high * scale)))
            lower.append(QPointF(x, mid + max(0.7, -low * scale)))
        if not upper:
            return
        path = QPainterPath()
        path.moveTo(upper[0])
        for point in upper[1:]:
            path.lineTo(point)
        for point in reversed(lower):
            path.lineTo(point)
        path.closeSubpath()
        # 选中用 clip_selected，未选中用波形墨色；两条都来自本轨取值表
        color = colors["clip_selected"] if selected else colors["clip_wave"]
        painter.setPen(Qt.PenStyle.NoPen)
        painter.fillPath(path, _tint(color, 240 if selected else 205))
        painter.setPen(QPen(_tint(color, 90), 1))
        painter.drawLine(QPointF(rect.left(), mid), QPointF(rect.right(), mid))

    def _paint_chrome(self, painter: QPainter, colors: dict[str, QColor],
                      rect: QRectF, index: int, kind: str,
                      selected: bool) -> None:
        """描边 + 边缘握把 + 四角手柄 + 序号/时长角标。"""
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if selected:
            # 外层柔光 + 内层实描：选中态在两轨上都一眼可辨
            painter.setPen(QPen(_tint(colors["clip_selected_glow"], 90), 4))
            painter.drawRoundedRect(rect.adjusted(2, 2, -2, -2), RADIUS, RADIUS)
            painter.setPen(QPen(colors["clip_selected"], 2))
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1),
                                    RADIUS - 1, RADIUS - 1)
        else:
            painter.setPen(QPen(_tint(colors["clip_grid"], 220), 1))
            painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5),
                                    RADIUS, RADIUS)
        if rect.width() < 24:
            return
        if selected:
            self._paint_handles(painter, colors, rect)
        if kind == "video":
            self._paint_labels(painter, colors, rect, index,
                               self._model.segments[index])

    def _paint_handles(self, painter: QPainter, colors: dict[str, QColor],
                       rect: QRectF) -> None:
        grip_h = min(26.0, max(14.0, rect.height() * 0.44))
        for edge_x in (rect.left(), rect.right()):
            bar = QRectF(edge_x - 2.0, rect.center().y() - grip_h / 2.0, 4.0,
                         grip_h)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(colors["clip_handle"])
            painter.drawRoundedRect(bar, 2, 2)
            painter.setPen(QPen(colors["clip_selected"], 1))
            painter.drawLine(QPointF(bar.center().x(), bar.top() + 3.0),
                             QPointF(bar.center().x(), bar.bottom() - 3.0))
        if rect.width() < 46:
            return
        size = 6.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colors["clip_handle"])
        for corner in (rect.topLeft(), rect.topRight(), rect.bottomLeft(),
                       rect.bottomRight()):
            painter.drawRoundedRect(QRectF(corner.x() - size / 2.0,
                                           corner.y() - size / 2.0, size, size),
                                    2, 2)

    def _paint_labels(self, painter: QPainter, colors: dict[str, QColor],
                      rect: QRectF, index: int,
                      segment: ClipSegment) -> None:
        font = QFont(self.font())
        font.setPointSizeF(max(6.5, font.pointSizeF() - 2.5))
        font.setBold(True)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        badge = _tint(colors["clip_badge"], 196)
        number = str(index + 1)
        width = metrics.horizontalAdvance(number) + 12
        if rect.width() > width + 12:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(badge)
            painter.drawRoundedRect(QRectF(rect.left() + 4, rect.top() + 4,
                                           width, 15), 7.5, 7.5)
            painter.setPen(colors["clip_video_text"])
            painter.drawText(QRectF(rect.left() + 4, rect.top() + 4, width, 15),
                             Qt.AlignmentFlag.AlignCenter, number)
        # 角标用紧凑时码：HH:MM:SS:CC 在小片段上会顶满角标、读起来也累
        duration = format_clock(segment.end_ms - segment.start_ms)
        text_w = metrics.horizontalAdvance(duration) + 10
        if rect.width() > text_w + 14 and rect.height() > 32:
            box = QRectF(rect.right() - text_w - 5, rect.bottom() - 19,
                         text_w, 15)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(badge)
            painter.drawRoundedRect(box, 7.5, 7.5)
            painter.setPen(colors["clip_video_text"])
            painter.drawText(box.adjusted(5, 0, -5, 0),
                             Qt.AlignmentFlag.AlignCenter, duration)

    def _paint_cut_lines(self, painter: QPainter,
                         colors: dict[str, QColor]) -> None:
        """段边界贯穿两轨的切线：一眼看清哪里下过刀。"""
        if len(self._model.segments) < 2:
            return
        painter.setPen(QPen(_tint(colors["clip_grid"], 210), 1,
                            Qt.PenStyle.DashLine))
        top = self._video_lane().top() - 3
        bottom = self._audio_lane().bottom() + 3
        for segment in self._model.segments[1:]:
            x = self._ms_to_x(segment.start_ms)
            if HEADER_W < x < self._paint_width() - 1:
                painter.drawLine(x, top, x, bottom)

    def _paint_region(self, painter: QPainter, colors: dict[str, QColor]) -> None:
        """I/O 选区：标尺下沿到轨道底的轻纱 + 边界竖线（对齐剪映选区带）。"""
        if self._region is None:
            return
        start, end = self._region
        left = self._ms_to_fx(start)
        right = self._ms_to_fx(end)
        top = float(RULER_H + 2)
        bottom = float(self.height() - 6)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(_tint(colors["clip_selected"], 52))
        painter.drawRect(QRectF(left, top, max(1.0, right - left), bottom - top))
        painter.setPen(QPen(colors["clip_selected"], 2))
        painter.drawLine(QPointF(left, top), QPointF(left, bottom))
        painter.drawLine(QPointF(right, top), QPointF(right, bottom))

    def _paint_proposals(self, painter: QPainter,
                         colors: dict[str, QColor]) -> None:
        """静音切句候选带：勾选=强调色实边，未勾=灰虚边，跨两轨一眼可读。"""
        if not self._proposal_mode or not self._proposals:
            return
        top = self._video_lane().top()
        bottom = self._audio_lane().bottom()
        for index, (start, end) in enumerate(self._proposals):
            left = max(float(HEADER_W), self._ms_to_fx(start))
            right = min(float(self._paint_width() - 1), self._ms_to_fx(end))
            if right <= left:
                continue
            on = index in self._proposal_on
            color = colors["clip_selected"] if on else colors["clip_muted"]
            rect = QRectF(left, top, right - left, bottom - top)
            # 胶片带本身很花，候选带不压重一点在视频轨上根本看不见
            painter.fillRect(rect, _tint(color, 74 if on else 30))
            painter.setPen(QPen(_tint(color, 235 if on else 140),
                                1.6 if on else 1.0,
                                Qt.PenStyle.SolidLine if on
                                else Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(rect)

    def _paint_marquee(self, painter: QPainter, colors: dict[str, QColor]) -> None:
        if self._marquee is None:
            return
        start, end = sorted(self._marquee)
        left = max(float(HEADER_W), self._ms_to_fx(start))
        right = min(float(self.width() - 2), self._ms_to_fx(end))
        if right <= left:
            return
        box = QRectF(left, self._video_lane().top(), right - left,
                     self._audio_lane().bottom() - self._video_lane().top())
        painter.setPen(QPen(colors["clip_selected"], 1, Qt.PenStyle.DashLine))
        painter.setBrush(_tint(colors["clip_selected"], 60))
        painter.drawRoundedRect(box, RADIUS, RADIUS)

    def _paint_ruler(self, painter: QPainter, colors: dict[str, QColor]) -> None:
        model = self._model
        area = QRect(HEADER_W, 0, self._paint_width() - HEADER_W, RULER_H)
        painter.fillRect(area, colors["clip_ruler"])
        painter.fillRect(QRect(area.left(), RULER_H - 1, area.width(), 1),
                         colors["clip_grid"])
        segment = model.selected_segment
        if segment is not None:
            left = max(area.left(), self._ms_to_x(segment.start_ms))
            right = min(area.right(), self._ms_to_x(segment.end_ms))
            if right > left:
                painter.fillRect(QRect(left, 0, right - left, RULER_H - 1),
                                 _tint(colors["clip_selected"], 74))
        step = choose_ruler_step(self._ms_per_px)
        minor = max(1, step // 5)
        last_ms = min(model.duration_ms, self._offset_ms + self._visible_ms())
        font = QFont(self.font())
        font.setPointSizeF(max(6.5, font.pointSizeF() - 2.5))
        painter.setFont(font)
        metrics = QFontMetrics(font)
        label_right = -10 ** 9
        position = int(self._offset_ms // minor) * minor
        while position <= last_ms + minor:
            x = self._ms_to_x(position)
            if x >= area.left():
                major = position % step == 0
                painter.setPen(colors["clip_ruler_major"] if major
                               else colors["clip_ruler_minor"])
                painter.drawLine(x, RULER_H - 5, x,
                                 RULER_H - (12 if major else 7))
                if major and x + 4 > label_right + 1:
                    painter.setPen(colors["clip_ruler_text"])
                    text = ruler_label(position, step)
                    painter.drawText(QPoint(x + 4, RULER_H - 13), text)
                    label_right = x + 4 + metrics.horizontalAdvance(text)
            position += minor

    def _paint_hover(self, painter: QPainter, colors: dict[str, QColor]) -> None:
        if self._hover_ms is None or self._drag_mode:
            return
        x = self._ms_to_x(self._hover_ms)
        if x < HEADER_W or x > self.width() - 1:
            return
        hit = self._edge_hit_at(x)
        if hit is not None:
            _mode, index, edge = hit
            edge_x = self._ms_to_x(edge)
            painter.setPen(QPen(colors["clip_selected"], 2))
            painter.drawLine(edge_x, RULER_H, edge_x, self.height() - 2)
            self._paint_segment_outline(painter, index,
                                        _tint(colors["clip_selected"], 190), 1.5)
            return
        painter.setPen(QPen(_tint(colors["clip_hover"], 130), 1,
                            Qt.PenStyle.DashLine))
        painter.drawLine(x, RULER_H, x, self.height() - 2)
        if self._model is not None:
            index = self._model.segment_at(self._hover_ms)
            if index is not None and index != self._model.selected:
                self._paint_segment_outline(
                    painter, index, _tint(colors["clip_selected"], 160), 1.5)

    def _paint_playhead(self, painter: QPainter, colors: dict[str, QColor]) -> None:
        x = self._ms_to_x(self._model.playhead_ms)
        if x < HEADER_W - 1 or x > self.width() + 1:
            return
        painter.setPen(QPen(colors["clip_playhead"], 2))
        painter.drawLine(x, RULER_H - 1, x, self.height() - 2)
        font = QFont(self.font())
        font.setPointSizeF(max(6.5, font.pointSizeF() - 2.5))
        font.setBold(True)
        painter.setFont(font)
        text = format_clock(self._model.playhead_ms)
        width = QFontMetrics(font).horizontalAdvance(text) + 14
        pill = QRectF(min(max(x - width / 2, HEADER_W),
                          self.width() - width - 1), 3, width, 18)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colors["clip_playhead"])
        painter.drawRoundedRect(pill, 9, 9)
        painter.setPen(colors["clip_playhead_text"])
        painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, text)

    def _paint_headers(self, painter: QPainter, colors: dict[str, QColor]) -> None:
        """左侧轨道头列：色点在上、轨名在下，随主题走。"""
        painter.fillRect(0, 0, HEADER_W - 1, self.height(), colors["clip_header"])
        painter.fillRect(HEADER_W - 1, 0, 1, self.height(), colors["clip_grid"])
        painter.fillRect(0, 0, HEADER_W - 1, RULER_H, colors["clip_ruler"])
        font = QFont(self.font())
        font.setPointSizeF(max(7.0, font.pointSizeF() - 1.5))
        font.setBold(True)
        painter.setFont(font)
        # 圆点取"两套色板都够深"的键：clip_video_* 在浅色主题里是淡彩，
        # 当轨道标记用几乎看不见
        rows = ((self._video_lane(), _STRIP_TRACK_VIDEO,
                 colors["clip_selected"]),
                (self._audio_lane(), _STRIP_TRACK_AUDIO,
                 colors["clip_wave"]))
        for lane, key, dot in rows:
            center = (HEADER_W - 1) // 2
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_tint(dot, 235))
            painter.drawEllipse(QPointF(center, lane.top() + 10.0), 3.6, 3.6)
            painter.setPen(colors["clip_header_text"])
            painter.drawText(QRect(0, lane.top() + 15, HEADER_W - 6,
                                   max(14, lane.height() - 19)),
                             Qt.AlignmentFlag.AlignCenter, key)
