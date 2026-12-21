"""Heavy UI probe: 500 rich rows + 800 timeline bars refreshed every 8ms."""

from __future__ import annotations

import math
import os
import sys
import tempfile
import time
from pathlib import Path

WARMUP_MS = 1000
SAMPLE_MS = 5000
TIMER_MS = 8


def summary(values, divisor=1_000_000.0):
    if not values:
        return "n=0"
    ordered = sorted(values)
    p50 = ordered[len(ordered) // 2]
    p95 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]
    return "n=%d p50=%.2fms p95=%.2fms max=%.2fms" % (
        len(values), p50 / divisor, p95 / divisor, ordered[-1] / divisor)


def cpu_percent(start_cpu, start_wall):
    elapsed = time.perf_counter() - start_wall
    return 100.0 * (time.process_time() - start_cpu) / elapsed if elapsed else 0.0


QML = r"""
import QtQuick

Item {
    width: 1400
    height: 900
    property real phase: 0

    Timer {
        interval: 8
        running: true
        repeat: true
        onTriggered: parent.phase += 0.06
    }

    ListView {
        id: list
        width: 900
        height: 900
        model: 500
        clip: true
        cacheBuffer: 640
        delegate: Rectangle {
            required property int index
            width: list.width
            height: 64
            color: index % 2 ? "#f4f1ec" : "#ffffff"
            Rectangle {
                anchors.fill: parent
                anchors.margins: -2
                z: -1
                color: "#1c2432"
                opacity: 0.06
            }
            Row {
                anchors.fill: parent
                anchors.margins: 10
                spacing: 8
                Rectangle {
                    width: 32; height: 32; radius: 16; color: "#E77926"
                    Text { anchors.centerIn: parent; text: index; color: "white"; font.pixelSize: 12 }
                }
                Column {
                    width: 260
                    spacing: 2
                    Text { text: "speaker " + index; font.pixelSize: 14; color: "#333" }
                    Text { text: "trigger line / subtitle " + index; font.pixelSize: 12; color: "#777" }
                    Text { text: "second line / take " + index; font.pixelSize: 11; color: "#999" }
                }
                Rectangle {
                    width: 62; height: 20; radius: 10; color: "#F8E1CD"
                    Text { anchors.centerIn: parent; text: "ready"; font.pixelSize: 11; color: "#A04A16" }
                }
                Rectangle {
                    width: 54; height: 20; radius: 10; color: "#E3F5F2"
                    Text { anchors.centerIn: parent; text: "v2"; font.pixelSize: 11; color: "#177A70" }
                }
                Rectangle {
                    width: 150; height: 6; radius: 3; color: "#dddddd"
                    Rectangle {
                        width: parent.width * (0.3 + (index % 7) * 0.1)
                        height: 6; radius: 3; color: "#E77926"
                    }
                }
            }
        }
        NumberAnimation on contentY {
            from: 0
            to: 500 * 64 - 900
            duration: 8000
            loops: Animation.Infinite
        }
    }

    Row {
        x: 920
        y: 20
        spacing: 1
        Repeater {
            model: 800
            Rectangle {
                required property int index
                width: 0.5
                height: 30 + 200 * Math.abs(Math.sin(parent.parent.phase + index * 0.05))
                color: "#E77926"
            }
        }
    }
}
"""


def run_qml():
    os.environ.setdefault("QSG_RHI_BACKEND", "d3d11")
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView

    app = QGuiApplication(sys.argv[:1])
    tmp = Path(tempfile.mkdtemp(prefix="qml_heavy_"))
    source = tmp / "probe.qml"
    source.write_text(QML, encoding="utf-8")
    view = QQuickView()
    view.setResizeMode(QQuickView.SizeRootObjectToView)
    view.resize(1400, 900)
    view.setSource(QUrl.fromLocalFile(str(source)))
    if view.status() != QQuickView.Ready:
        print("QML load failed:", [e.toString() for e in view.errors()])
        return 2
    view.show()

    frames, render_ms = [], []
    started = [0]
    render_start = [0]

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
    cpu0, wall0 = time.process_time(), time.perf_counter()

    def finish():
        values = [frames[i] - frames[i - 1] for i in range(1, len(frames))]
        print("mode=qml-heavy backend=%s screen=%sHz" % (
            os.environ.get("QSG_RHI_BACKEND"), view.screen().refreshRate()))
        print("frames:", summary(values))
        print("render:", summary(render_ms, 1000.0))
        print("cpu: %.1f%%" % cpu_percent(cpu0, wall0))
        app.quit()

    QTimer.singleShot(WARMUP_MS + SAMPLE_MS, finish)
    return app.exec()


def run_widgets():
    from PySide6.QtCore import QElapsedTimer, QPoint, Qt, QTimer
    from PySide6.QtGui import QColor, QPainter, QPen, QPolygon
    from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QProgressBar, QVBoxLayout, QWidget)

    app = QApplication(sys.argv[:1])

    class Timeline(QWidget):
        def __init__(self):
            super().__init__()
            self.phase = 0.0
            self.paints = []
            self.setMinimumHeight(340)

        def paintEvent(self, event):
            started = time.perf_counter_ns()
            painter = QPainter(self)
            painter.fillRect(self.rect(), QColor("#faf9f6"))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#E77926"))
            for index in range(800):
                height = 30 + 200 * abs(math.sin(self.phase + index * 0.05))
                painter.drawRect(index, int(280 - height), 1, int(height))
            painter.end()
            self.paints.append((time.perf_counter_ns() - started) / 1000.0)

    class RowWidget(QWidget):
        def __init__(self, index):
            super().__init__()
            layout = QHBoxLayout(self)
            layout.setContentsMargins(10, 10, 10, 10)
            avatar = QLabel(str(index))
            avatar.setFixedSize(32, 32)
            avatar.setStyleSheet("background:#E77926;color:white;border-radius:16px;")
            avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(avatar)
            column = QVBoxLayout()
            for text, size, color in ((f"speaker {index}", 14, "#333"),
                                      (f"trigger line / subtitle {index}", 12, "#777"),
                                      (f"second line / take {index}", 11, "#999")):
                label = QLabel(text)
                label.setStyleSheet("font-size:%dpx;color:%s;" % (size, color))
                column.addWidget(label)
            layout.addLayout(column, 1)
            ready = QLabel("ready")
            ready.setFixedSize(62, 20)
            ready.setAlignment(Qt.AlignmentFlag.AlignCenter)
            ready.setStyleSheet("background:#F8E1CD;color:#A04A16;border-radius:10px;font-size:11px;")
            layout.addWidget(ready)
            version = QLabel("v2")
            version.setFixedSize(54, 20)
            version.setAlignment(Qt.AlignmentFlag.AlignCenter)
            version.setStyleSheet("background:#E3F5F2;color:#177A70;border-radius:10px;font-size:11px;")
            layout.addWidget(version)
            progress = QProgressBar()
            progress.setFixedSize(150, 6)
            progress.setRange(0, 100)
            progress.setValue(30 + (index % 7) * 10)
            progress.setTextVisible(False)
            layout.addWidget(progress)

    class ProbeList(QListWidget):
        def __init__(self):
            super().__init__()
            self.paints = []
            for index in range(500):
                item = QListWidgetItem(self)
                item.setSizeHint(__import__("PySide6").QtCore.QSize(900, 64))
                self.setItemWidget(item, RowWidget(index))

    class Probe(QWidget):
        def __init__(self):
            super().__init__()
            self.resize(1400, 900)
            self.list = ProbeList()
            self.list.setGeometry(0, 0, 900, 900)
            self.timeline = Timeline()
            self.timeline.setParent(self)
            self.timeline.setGeometry(920, 20, 460, 360)
            self.ticks = []
            self.timer = QTimer(self)
            self.timer.setInterval(TIMER_MS)
            self.timer.timeout.connect(self.tick)
            self.phase = 0.0
            self.scroll = 0
            self.clock = QElapsedTimer()
            self.clock.start()
            self.started = 0
            self.last = 0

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
            self.scroll = (self.scroll + 3) % 2000
            self.list.verticalScrollBar().setValue(self.scroll)
            self.timeline.phase = self.phase
            self.timeline.update()

    window = Probe()
    window.show()
    window.timer.start()
    cpu0, wall0 = time.process_time(), time.perf_counter()

    def finish():
        print("mode=widgets-heavy backend=raster screen=%sHz" % window.screen().refreshRate())
        print("timer:", summary(window.ticks))
        print("list-paint:", summary(window.list.paints, 1000.0))
        print("timeline-paint:", summary(window.timeline.paints, 1000.0))
        print("cpu: %.1f%%" % cpu_percent(cpu0, wall0))
        app.quit()

    QTimer.singleShot(WARMUP_MS + SAMPLE_MS, finish)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(run_qml() if sys.argv[1] == "qml" else run_widgets())
