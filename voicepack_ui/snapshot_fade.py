"""快照淡化叠层：换肤（P1）与页面切换（P2）共用的「预渲染快照 blit」载体。

设计文档 §8.3 把 `QGraphicsOpacityEffect` 逐帧驱动列为禁用形态——它强制控件走
离屏渲染，每帧成本数倍超支。这里换成**预渲染快照 + 每帧一次 `drawPixmap`**：
构造时旧外观已经 grab 成 pixmap，动画只驱动一个 0..1 浮点数。

两种用法共用同一种形态——**只把旧外观淡出，底下就是活的真实内容**：

* **换肤**：底下窗口已经是新貌，旧貌快照盖在上面淡掉。
* **页面切换**：新页已经显示并可交互，旧页快照盖在栈上淡掉。

> 为什么不做"新旧双图交叉淡化"：那必须在淡化期间 `setUpdatesEnabled(False)`
> 冻住宿主，否则底下重绘会和叠层里的新貌图打架。而**祖先被冻结时，后代的
> `grab()` 只画自己、丢掉子控件**（实测色簇 12→5），换肤后那 190ms 内任何对窗内
> 控件的截图都会拿到残缺图。冻结换来的收益又实测为零（1582 vs 1610ms，噪声级）。
> 两头一权衡：不冻、不双图，少一次整窗 grab 反而更快。

宿主改尺寸时叠层怎么办，分两类：

* **顶层窗口**（换肤）：解散。窗口被用户拖动改了形状，那张按旧形状抓的快照再
  盖上去就是撕裂，立刻让位给真实内容。
* **窗内容器**（栈切页，如 `QStackedWidget`）：跟随。它的 resize 多半来自我们自己
  的布局变化（面包屑 chrome 显隐就会压缩栈高），解散等于没有动画；跟随则只是把
  旧页快照按新矩形裁剪，不会溢出到别处。
"""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QEvent, QVariantAnimation, Qt, Signal
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import QWidget

HOST_ATTRIBUTE = "_snapshot_fade_overlay"


class SnapshotFadeOverlay(QWidget):
    """把一张旧外观快照在 `duration` 毫秒内淡出的叠层（每帧只做一次 blit）。"""

    defeated = Signal()  # 自然播完、被新淡化顶掉、或宿主 resize 打断，都只发一次

    def __init__(self, host: QWidget, old_pixmap: QPixmap, duration: int) -> None:
        super().__init__(host)
        self._old = old_pixmap
        self._progress = 0.0
        self._settled = False
        self._follow_resize = not host.isWindow()   # 见模块文档：顶层窗解散、容器跟随
        self.setObjectName("snapshotFade")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setAutoFillBackground(False)
        self.setGeometry(host.rect())
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(duration)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._on_progress)
        self._animation.finished.connect(self.settle)
        host.installEventFilter(self)

    # --- 对外入口 ---------------------------------------------------------------
    @classmethod
    def fade(cls, widget: QWidget | None, old_pixmap: QPixmap | None,
             duration: int) -> "SnapshotFadeOverlay | None":
        """在 `widget` 上把 `old_pixmap` 淡出；做不成（无快照/时长≤0/窗口正销毁）返回 None。

        同一宿主上重复调用会先把上一张叠层立即顶掉（连点代际丢弃）。
        """
        if widget is None or old_pixmap is None or old_pixmap.isNull() or duration <= 0:
            return None
        try:
            previous = getattr(widget, HOST_ATTRIBUTE, None)
            if previous is not None:
                previous.settle()
            overlay = cls(widget, old_pixmap, duration)
            setattr(widget, HOST_ATTRIBUTE, overlay)
            overlay.show()
            overlay._animation.start()
            return overlay
        except RuntimeError:  # 宿主窗口正在销毁：装饰让位，不影响功能
            return None

    @property
    def progress(self) -> float:
        return self._progress

    def settle(self) -> None:
        """结束淡化：停表、摘掉宿主引用、发一次 `defeated`、交还对象。"""
        if self._settled:
            return
        self._settled = True
        self._animation.stop()
        try:
            host = self.parentWidget()
            if host is not None:
                if getattr(host, HOST_ATTRIBUTE, None) is self:
                    setattr(host, HOST_ATTRIBUTE, None)
                host.removeEventFilter(self)
            # 先摘出宿主子链再排删除：deleteLater 要等事件循环回到顶层才生效，
            # 而「窗口不再有残留叠层」必须在这一刻就成立（重绘与子控件枚举都不该再撞上它）。
            self.hide()
            self.setParent(None)
            self.deleteLater()
        except RuntimeError:  # 宿主已先走：没什么可清理的
            pass
        self.defeated.emit()

    # --- 宿主几何跟踪 -----------------------------------------------------------
    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt override
        if event.type() == QEvent.Type.Resize and watched is self.parentWidget():
            if self._follow_resize:
                self.setGeometry(watched.rect())
            else:
                self.settle()
        return False

    def _on_progress(self, value) -> None:
        self._progress = float(value)
        self.update()

    # --- 绘制：每帧一次 blit，无效果、无布局、无 QSS -----------------------------
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt override
        if self._progress >= 1.0:
            return
        painter = QPainter(self)
        painter.setOpacity(1.0 - self._progress)
        painter.drawPixmap(0, 0, self._old)
        painter.end()
