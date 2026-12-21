"""Minimal UI stack probe: QML (D3D11) vs Widgets (raster).

Synthetic workload: 500-row scrolling list + 60-bar timeline redrawn at ~120Hz.
Run each mode in its own process:
    python ui_perf_probe.py qml
    python ui_perf_probe.py widgets
"""

from __future__ import annotations

import argparse
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

WARMUP_MS = 1000
SAMPLE_MS = 5000
TIMER_MS = 8


def _summary(values: list[float], divisor: float = 1_000_000.0) -> str:
    if not values:
        return "n=0"
    ordered = sorted(values)
    p50 = ordered[len(ordered) // 2]
    p95 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]
    return "n=%d p50=%.2fms p95=%.2fms max=%.2fms" % (
        len(values), p50 / divisor, p95 / divisor, ordered[-1] / divisor)


def run_qml() -> int:
    os.environ.setdefault("QSG_RHI_BACKEND", "d3d11")
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView

    app = QGuiApplication(sys.argv[:1])
    qml = """
import QtQuick

Item {
    width: 1200
    height: 800
    property real phase: 0

    Timer {
        interval: 8
        running: true
        repeat: true
        onTriggered: parent.phase += 0.06
    }

    ListView {
        id: list
        width: 620
        height: 800
        model: 500
        clip: true
        delegate: Rectangle {
            required property int index
            width: list.width
            height: 28
            color: index % 2 ? "#f4f1ec" : "#ffffff"
            Text {
                anchors.verticalCenter: parent.verticalCenter
                x: 8
                text: "row " + index
                font.pixelSize: 13
                color: "#333333"
            }
        }
        NumberAnimation on contentY {
            from: 0
            to: 500 * 28 - 800
            duration: 5000
            loops: Animation.Infinite
        }
    }

    Row {
        x: 640
        y: 20
        spacing: 3
        Repeater {
            model: 60
            Rectangle {
                required property int index
                width: 8
                height: 20 + 180 * Math.abs(Math.sin(parent.parent.phase + index * 0.3))
                color: "#E77926"
            }
        }
    }
}
"""
    tmp = Path(tempfile.mkdtemp(prefix="qml_perf_"))
    source = tmp / "probe.qml"
    source.write_text(qml, encoding="utf-8")
    view = QQuickView()
    view.setResizeMode(QQuickView.SizeRootObjectToView)
    view.resize(1200, 800)
    view.setSource(QUrl.fromLocalFile(str(source)))
    if view.status() != QQuickView.Ready:
        print("QML load failed:", [e.toString() for e in view.errors()])
        return 2
    view.show()

    frames: list[int] = []
    render_start = [0]
    render_ms: list[float] = []
    started = [0]

    def before():
        render_start[0] = time.perf_counter_ns()

    def after():
        if render_start[0]:
            render_ms.append((time.perf_counter_ns() - render_start[0]) / 1000.0)

    def swapped():
        now = time.perf_counter_ns()
        if started[0] == 0:
            started[0] = now
            return
        if (now - started[0]) / 1_000_000 >= WARMUP_MS:
            frames.append(now)

    view.beforeRendering.connect(before)
    view.afterRendering.connect(after)
    view.frameSwapped.connect(swapped)

    def finish():
        values = [frames[i] - frames[i - 1] for i in range(1, len(frames))]
        print("mode=qml backend=%s screen=%sHz" % (
            os.environ.get("QSG_RHI_BACKEND"), view.screen().refreshRate()))
        print("frames:", _summary(values))
        print("render:", _summary(render_ms, 1000.0))
        app.quit()

    QTimer.singleShot(WARMUP_MS + SAMPLE_MS, finish)
    return app.exec()


def run_widgets() -> int:
    from PySide6.QtCore import QElapsedTimer, Qt, QTimer
    from PySide6.QtGui import QColor, QPainter
    from PySide6.QtWidgets import QApplication, QListWidget, QListWidgetItem, QWidget

    app = QApplication(sys.argv[:1])

    class Timeline(QWidget):
        def __init__(self):
            super().__init__()
            self.phase = 0.0
            self.paints: list[float] = []
            self.setMinimumHeight(240)

        def paintEvent(self, event):
            started = time.perf_counter_ns()
            painter = QPainter(self)
            painter.fillRect(self.rect(), QColor("#faf9f6"))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#E77926"))
            for index in range(60):
                import math
                height = 20 + 180 * abs(math.sin(self.phase + index * 0.3))
                painter.drawRect(index * 11, int(220 - height), 8, int(height))
            painter.end()
            self.paints.append((time.perf_counter_ns() - started) / 1000.0)

    class ProbeList(QListWidget):
        def __init__(self):
            super().__init__()
            self.paints: list[float] = []
            for index in range(500):
                QListWidgetItem("row %d" % index, self)

        def paintEvent(self, event):
            started = time.perf_counter_ns()
            super().paintEvent(event)
            self.paints.append((time.perf_counter_ns() - started) / 1000.0)

    class Probe(QWidget):
        def __init__(self):
            super().__init__()
            self.resize(1200, 800)
            self.list = ProbeList()
            self.list.setGeometry(0, 0, 620, 800)
            self.timeline = Timeline()
            self.timeline.setParent(self)
            self.timeline.setGeometry(640, 20, 540, 260)
            self.ticks: list[int] = []
            self.timer = QTimer(self)
            self.timer.setInterval(TIMER_MS)
            self.timer.timeout.connect(self.tick)
            self.phase = 0.0
            self.scroll = 0
            self.clock = QElapsedTimer()
            self.clock.start()
            self.last = 0
            self.started = 0

        def tick(self):
            now = self.clock.nsecsElapsed()
            if self.started == 0:
                self.started = now
                self.last = now
                return
            if (now - self.started) / 1_000_000 >= WARMUP_MS:
                self.ticks.append(now - self.last)
            self.last = now
            self.phase += 0.06
            self.scroll = (self.scroll + 2) % 600
            self.list.verticalScrollBar().setValue(self.scroll)
            self.timeline.phase = self.phase
            self.timeline.update()

    window = Probe()
    window.show()
    window.timer.start()

    def finish():
        values = window.ticks
        print("mode=widgets backend=raster screen=%sHz" % window.screen().refreshRate())
        print("timer:", _summary(values))
        print("list-paint:", _summary(window.list.paints, 1000.0))
        print("timeline-paint:", _summary(window.timeline.paints, 1000.0))
        app.quit()

    QTimer.singleShot(WARMUP_MS + SAMPLE_MS, finish)
    return app.exec()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("qml", "widgets"))
    args = parser.parse_args()
    return run_qml() if args.mode == "qml" else run_widgets()


if __name__ == "__main__":
    raise SystemExit(main())
