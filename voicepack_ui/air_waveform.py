"""One reusable, frame-based waveform editor; no audio decoding on the GUI thread."""
from voicepack_backend.ui_i18n import tr, localize_message
from PySide6.QtCore import Qt, Signal, QRectF, QLineF
from PySide6.QtGui import QPainter, QPen
from voicepack_ui import theme

from PySide6.QtWidgets import QWidget


def native_track_timeline(track):
    """Crop positions refer to the confirmed base, after its current EDL."""
    state = track.get('edit_state') or {}
    base = track.get('base_specification') or {}
    clip = track.get('clip_specification') or {}
    frames = (sum(end - start for start, end in state['segments']) if state.get('segments')
        else track.get('frame_count') or clip.get('frames') or base.get('frames'))
    rate = base.get('sample_rate') or track.get('sample_rate') or state.get('rate')
    return frames, rate


def paint_waveform(painter, rect, peaks, selection=None, frames=0, rate=48000,
                   empty_label=tr('等待生成')):
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(theme.qcolor('#faf8f6'))
    painter.drawRoundedRect(QRectF(rect), 8, 8)
    area = QRectF(rect).adjusted(8, 7, -8, -19)
    if selection and frames:
        left, right = selection
        # 选区高亮：浅色是橙色 12% 叠加；深色下用 peach 的 16% 叠加，保持"同一层薄色"的语义。
        overlay = theme.qcolor('#F18B3C')
        overlay.setAlpha(42 if not theme.is_dark() else 52)
        painter.setBrush(overlay)
        painter.drawRect(QRectF(area.left() + left / frames * area.width(), area.top(),
                               (right - left) / frames * area.width(), area.height()))
    painter.setPen(QPen(theme.qcolor('#e98b43'), 1.1))
    if peaks:
        for i, pair in enumerate(peaks):
            x = area.left() + (i + .5) / len(peaks) * area.width()
            low, high = pair
            painter.drawLine(QLineF(x, area.center().y() - high * area.height() * .46,
                                   x, area.center().y() - low * area.height() * .46))
    else:
        painter.setPen(theme.qcolor('#dfd8d2'))
        painter.drawLine(QLineF(area.left(), area.center().y(), area.right(), area.center().y()))
    painter.setPen(theme.qcolor('#9c9289'))
    duration = frames / rate if rate else 0
    label_rect = QRectF(rect).adjusted(9, 0, -9, -3)
    painter.drawText(label_rect, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft,
                     '0.00 s' if frames else empty_label)
    if frames:
        painter.drawText(label_rect, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight,
                         f'{duration:.2f} s')
    painter.restore()


class WaveformEditor(QWidget):
    selectionChanged = Signal(object)
    audioDropped = Signal(str)
    dropRejected = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.peaks, self.frames, self.rate = [], 0, 48000
        self.selection = None
        self._anchor = None
        self._import_enabled = False
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setToolTip(tr('拖动选择音频区间；横轴覆盖当前完整音频时长。'))

    def set_import_enabled(self, enabled):
        self._import_enabled = bool(enabled)
        self.setAcceptDrops(self._import_enabled)

    @staticmethod
    def local_file(mime):
        urls = mime.urls() if mime.hasUrls() else []
        return urls[0].toLocalFile() if len(urls) == 1 and urls[0].isLocalFile() else ''

    def dragEnterEvent(self, event):
        if self._import_enabled and self.isEnabled() and self.local_file(event.mimeData()):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        path = self.local_file(event.mimeData())
        if not self._import_enabled or not self.isEnabled() or not path:
            self.dropRejected.emit(tr('请选择当前槽位，并且只拖入一个本地音频文件。'))
            event.ignore()
            return
        if self.selection:
            self.dropRejected.emit(tr('当前音轨有未保存的选区或操作，已保留；请先完成或清空选区。'))
            event.ignore()
            return
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()
        self.audioDropped.emit(path)

    def set_wave(self, data):
        self.peaks = data.get('peaks', [])
        self.frames = data.get('frames', 0)
        self.rate = data.get('sample_rate', 48000)
        self.clear_selection()

    def clear_selection(self):
        self.selection, self._anchor = None, None
        self.selectionChanged.emit(None)
        self.update()

    def frame_at(self, x):
        return min(self.frames, max(0, round((x - 8) / max(1, self.width() - 16) * self.frames)))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.frames:
            # A fresh gesture clears both the visible range and UI guards.
            self.clear_selection()
            self._anchor = self.frame_at(event.position().x())

    def mouseMoveEvent(self, event):
        if self._anchor is not None:
            end = self.frame_at(event.position().x())
            left, right = sorted((self._anchor, end))
            # Zero-width clicks are not selections. Persist the same value we
            # notify, so invisible (n, n) tuples cannot block close/switch/drop.
            self.selection = (left, right) if right > left else None
            self.selectionChanged.emit(self.selection)
            self.update()

    def mouseReleaseEvent(self, event):
        self.mouseMoveEvent(event)
        self._anchor = None

    def paintEvent(self, event):
        painter = QPainter(self)
        paint_waveform(painter, self.rect(), self.peaks, self.selection, self.frames, self.rate)
