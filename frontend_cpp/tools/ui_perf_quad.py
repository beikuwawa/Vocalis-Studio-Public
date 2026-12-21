"""Extreme probe: four 1080p videos + 500 rows + timeline, 120Hz, wide seeks."""

from __future__ import annotations

import math
import os
import sys
import tempfile
import time
from pathlib import Path

WARMUP_MS = 1500
SAMPLE_MS = 5000
TIMER_MS = 8
SCRUB = os.environ.get("VOCALIS_PERF_SCRUB") == "1"
SEEK_INTERVAL_MS = 100 if SCRUB else 0
VIDEO = Path(os.environ.get(
    "VOCALIS_PERF_VIDEO",
    Path(__file__).resolve().parents[2] / "verification/test_tmp/perf_probe.mp4")).as_uri()


def summary(values, divisor=1_000_000.0):
    if not values:
        return "n=0"
    ordered = sorted(values)
    p50 = ordered[len(ordered) // 2]
    p95 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]
    return "n=%d p50=%.2fms p95=%.2fms max=%.2fms" % (
        len(values), p50 / divisor, p95 / divisor, ordered[-1] / divisor)


def timeline_image() -> Path:
    from PySide6.QtGui import QColor, QImage, QPainter, QPen

    image = QImage(800, 160, QImage.Format_ARGB32)
    image.fill(QColor("#faf9f6"))
    painter = QPainter(image)
    for index in range(260):
        painter.fillRect(index * 3, 10, 2, 90,
                         QColor("#F8E1CD" if index % 3 else "#E3F5F2"))
    painter.setPen(QPen(QColor("#E77926"), 1))
    for index in range(800):
        height = 24 + 60 * abs(math.sin(index * 0.05))
        y = 140 - height / 2
        previous = 140 - (24 + 60 * abs(math.sin((index - 1) * 0.05))) / 2
        painter.drawLine(index - 1, int(previous), index, int(y))
    painter.end()
    path = Path(tempfile.mkdtemp(prefix="quad_timeline_")) / "timeline.png"
    image.save(str(path))
    return path


def run_qml():
    os.environ.setdefault("QSG_RHI_BACKEND", "d3d11")
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView

    app = QGuiApplication(sys.argv[:1])
    blocks = []
    for index in range(4):
        x, y = (index % 2) * 400, (index // 2) * 225
        blocks.append(f'''
    MediaPlayer {{
        id: p{index}
        objectName: "p{index}"
        source: "{VIDEO}"
        loops: MediaPlayer.Infinite
        videoOutput: v{index}
        audioOutput: AudioOutput {{ volume: 0 }}
        Component.onCompleted: play()
    }}
    VideoOutput {{
        id: v{index}
        x: {x}; y: {y}; width: 400; height: 225
        fillMode: VideoOutput.PreserveAspectFit
        Connections {{
            target: v{index}.videoSink
            function onVideoFrameChanged(frame) {{ root.videoFrames++ }}
        }}
    }}''')
    targets = " ".join(
        f"p{index}.position = p{index}.duration * target;" for index in range(4))
    scrub = f'''
    Timer {{
        interval: {SEEK_INTERVAL_MS}
        running: true
        repeat: true
        onTriggered: {{
            root.scrubIndex = !root.scrubIndex
            var target = root.scrubIndex ? 0.90 : 0.05
            {targets}
        }}
    }}''' if SCRUB else ""
    qml = f'''
import QtQuick
import QtMultimedia

Item {{
    id: root
    width: 1600
    height: 1000
    property int videoFrames: 0
    property bool scrubIndex: false
    property real progress: p0.duration > 0 ? p0.position / p0.duration : 0

    {''.join(blocks)}
    {scrub}

    Image {{
        y: 460; width: 800; height: 160
        source: "{timeline_image().as_uri()}"
        fillMode: Image.Stretch
        asynchronous: false
    }}
    Rectangle {{
        x: 800 * progress; y: 460; width: 2; height: 160; color: "#B4514A"
    }}

    ListView {{
        x: 820; width: 600; height: 1000
        model: 500
        clip: true
        reuseItems: true
        cacheBuffer: 480
        delegate: Rectangle {{
            required property int index
            width: 600; height: 48
            color: index % 2 ? "#f4f1ec" : "#ffffff"
            Row {{
                anchors.fill: parent; anchors.margins: 8; spacing: 8
                Rectangle {{
                    width: 28; height: 28; radius: 14; color: "#E77926"
                    Text {{ anchors.centerIn: parent; text: index; color: "white"; font.pixelSize: 11 }}
                }}
                Column {{
                    width: 380
                    Text {{ text: "clip " + index; font.pixelSize: 13; color: "#333" }}
                    Text {{ text: "trigger / take " + index; font.pixelSize: 11; color: "#888" }}
                }}
                Rectangle {{
                    width: 56; height: 18; radius: 9; color: "#F8E1CD"
                    Text {{ anchors.centerIn: parent; text: "ready"; font.pixelSize: 10; color: "#A04A16" }}
                }}
            }}
        }}
        NumberAnimation on contentY {{
            from: 0; to: 500 * 48 - 1000
            duration: 6000; loops: Animation.Infinite
        }}
    }}
}}
'''
    qml_path = Path(tempfile.mkdtemp(prefix="quad_qml_")) / "probe.qml"
    qml_path.write_text(qml, encoding="utf-8")
    view = QQuickView()
    view.setResizeMode(QQuickView.SizeRootObjectToView)
    view.resize(1600, 1000)
    view.setSource(QUrl.fromLocalFile(str(qml_path)))
    if view.status() != QQuickView.Ready:
        print("QML load failed:", [e.toString() for e in view.errors()])
        return 2
    view.show()

    frames, render_ms = [], []
    started = [0]
    render_start = [0]
    video_mark = [0, 0.0]

    def mark_video():
        video_mark[0] = view.rootObject().property("videoFrames")
        video_mark[1] = time.perf_counter()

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
    QTimer.singleShot(WARMUP_MS, mark_video)

    def finish():
        values = [frames[i] - frames[i - 1] for i in range(1, len(frames))]
        total = int(view.rootObject().property("videoFrames") or 0)
        counted = total - video_mark[0]
        span = time.perf_counter() - video_mark[1] if video_mark[1] else 0
        print("mode=qml-quad backend=%s screen=%sHz scrub=%s videos=4" % (
            os.environ.get("QSG_RHI_BACKEND"), view.screen().refreshRate(), SCRUB))
        print("frames:", summary(values))
        print("render:", summary(render_ms, 1000.0))
        print("video-frames: total=%d sample=%d fps=%.1f" % (
            total, counted, counted / span if span else 0))
        app.quit()

    QTimer.singleShot(WARMUP_MS + SAMPLE_MS, finish)
    return app.exec()


def run_widgets():
    from PySide6.QtCore import QElapsedTimer, QRectF, Qt, QTimer, QUrl
    from PySide6.QtGui import QColor, QPainter, QPixmap
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PySide6.QtMultimediaWidgets import QVideoWidget
    from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QListWidget,
        QListWidgetItem, QVBoxLayout, QWidget)

    app = QApplication(sys.argv[:1])

    class Timeline(QWidget):
        def __init__(self):
            super().__init__()
            self.progress = 0.0
            self.cache = QPixmap()

        def resizeEvent(self, event):
            self.cache = QPixmap(self.size())
            self.cache.fill(QColor("#faf9f6"))
            painter = QPainter(self.cache)
            for index in range(260):
                painter.fillRect(index * 3, 10, 2, 90,
                                 QColor("#F8E1CD" if index % 3 else "#E3F5F2"))
            painter.setPen(QColor("#E77926"))
            previous = None
            for index in range(800):
                height = 24 + 60 * abs(math.sin(index * 0.05))
                y = 140 - height / 2
                if previous is not None:
                    painter.drawLine(index - 1, int(previous), index, int(y))
                previous = y
            painter.end()
            super().resizeEvent(event)

        def paintEvent(self, event):
            painter = QPainter(self)
            painter.drawPixmap(0, 0, self.cache)
            painter.fillRect(QRectF(self.width() * self.progress, 0, 2, self.height()),
                             QColor("#B4514A"))
            painter.end()

    class RowWidget(QWidget):
        def __init__(self, index):
            super().__init__()
            layout = QHBoxLayout(self)
            layout.setContentsMargins(8, 8, 8, 8)
            avatar = QLabel(str(index))
            avatar.setFixedSize(28, 28)
            avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
            avatar.setStyleSheet("background:#E77926;color:white;border-radius:14px;")
            layout.addWidget(avatar)
            column = QVBoxLayout()
            for text, size, color in ((f"clip {index}", 13, "#333"),
                                      (f"trigger / take {index}", 11, "#888")):
                label = QLabel(text)
                label.setStyleSheet("font-size:%dpx;color:%s;" % (size, color))
                column.addWidget(label)
            layout.addLayout(column, 1)
            ready = QLabel("ready")
            ready.setFixedSize(56, 18)
            ready.setAlignment(Qt.AlignmentFlag.AlignCenter)
            ready.setStyleSheet("background:#F8E1CD;color:#A04A16;border-radius:9px;font-size:10px;")
            layout.addWidget(ready)

    class Probe(QWidget):
        def __init__(self):
            super().__init__()
            self.resize(1600, 1000)
            self.videos, self.players, self.audios = [], [], []
            self.video_frames = []
            for index in range(4):
                video = QVideoWidget(self)
                video.setGeometry((index % 2) * 400, (index // 2) * 225, 400, 225)
                player = QMediaPlayer()
                audio = QAudioOutput()
                audio.setVolume(0)
                player.setAudioOutput(audio)
                player.setVideoOutput(video)
                player.setLoops(QMediaPlayer.Loops.Infinite)
                player.setSource(QUrl(VIDEO))
                player.play()
                player.videoSink().videoFrameChanged.connect(
                    lambda frame, bucket=self.video_frames: bucket.append(time.perf_counter_ns()))
                self.videos.append(video)
                self.players.append(player)
                self.audios.append(audio)
            self.timeline = Timeline()
            self.timeline.setParent(self)
            self.timeline.setGeometry(0, 460, 800, 160)
            self.list = QListWidget()
            self.list.setParent(self)
            self.list.setGeometry(820, 0, 600, 1000)
            for index in range(500):
                item = QListWidgetItem(self.list)
                item.setSizeHint(__import__("PySide6").QtCore.QSize(600, 48))
                self.list.setItemWidget(item, RowWidget(index))
            self.scrub_index = False
            self.seek_timer = None
            if SCRUB:
                self.seek_timer = QTimer(self)
                self.seek_timer.setInterval(SEEK_INTERVAL_MS)
                self.seek_timer.timeout.connect(self.seek)
                self.seek_timer.start()
            self.ticks = []
            self.timer = QTimer(self)
            self.timer.setInterval(TIMER_MS)
            self.timer.timeout.connect(self.tick)
            self.timer.start()
            self.scroll = 0
            self.clock = QElapsedTimer()
            self.clock.start()
            self.started = 0
            self.last = 0

        def seek(self):
            self.scrub_index = not self.scrub_index
            target = 0.90 if self.scrub_index else 0.05
            for player in self.players:
                duration = max(1, player.duration())
                player.setPosition(max(0, min(duration - 500, int(duration * target))))

        def tick(self):
            now = self.clock.nsecsElapsed()
            if self.started == 0:
                self.started = now
                self.last = now
                return
            if (now - self.started) / 1_000_000 >= WARMUP_MS:
                self.ticks.append(now - self.last)
            self.last = now
            duration = max(1, self.players[0].duration())
            self.timeline.progress = max(0.0, min(1.0, self.players[0].position() / duration))
            self.timeline.update()
            self.scroll = (self.scroll + 2) % 2000
            self.list.verticalScrollBar().setValue(self.scroll)

    window = Probe()
    window.show()
    video_mark = [0, 0.0]

    def mark_video():
        video_mark[0] = len(window.video_frames)
        video_mark[1] = time.perf_counter()

    QTimer.singleShot(WARMUP_MS, mark_video)

    def finish():
        total = len(window.video_frames)
        counted = total - video_mark[0]
        span = time.perf_counter() - video_mark[1] if video_mark[1] else 0
        print("mode=widgets-quad backend=raster screen=%sHz scrub=%s videos=4" % (
            window.screen().refreshRate(), SCRUB))
        print("timer:", summary(window.ticks))
        print("video-frames: total=%d sample=%d fps=%.1f" % (
            total, counted, counted / span if span else 0))
        app.quit()

    QTimer.singleShot(WARMUP_MS + SAMPLE_MS, finish)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(run_qml() if sys.argv[1] == "qml" else run_widgets())
