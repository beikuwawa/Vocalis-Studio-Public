"""Realistic scrub probe: pause, drag 10%->90% over 2s at 60Hz, release, play."""

from __future__ import annotations

import math
import os
import sys
import tempfile
import time
from pathlib import Path

WARMUP_MS = 1500
DRAG_MS = 2000
POST_MS = 2000
STEP_MS = 16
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
    previous = None
    for index in range(800):
        height = 24 + 60 * abs(math.sin(index * 0.05))
        y = 140 - height / 2
        if previous is not None:
            painter.drawLine(index - 1, int(previous), index, int(y))
        previous = y
    painter.end()
    path = Path(tempfile.mkdtemp(prefix="drag_timeline_")) / "timeline.png"
    image.save(str(path))
    return path


def run_qml():
    os.environ.setdefault("QSG_RHI_BACKEND", "d3d11")
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView

    app = QGuiApplication(sys.argv[:1])
    qml = f"""
import QtQuick
import QtMultimedia

Item {{
    id: root
    width: 1600
    height: 1000
    property int videoFrames: 0
    property real dragProgress: 0.1
    property int dragElapsed: 0
    property bool dragging: false

    MediaPlayer {{
        id: player
        objectName: "player"
        source: "{VIDEO}"
        loops: MediaPlayer.Infinite
        videoOutput: video
        audioOutput: AudioOutput {{ volume: 0 }}
        Component.onCompleted: play()
    }}
    VideoOutput {{
        id: video
        width: 900; height: 520
        fillMode: VideoOutput.PreserveAspectFit
        Connections {{
            target: video.videoSink
            function onVideoFrameChanged(frame) {{ root.videoFrames++ }}
        }}
    }}
    Image {{
        y: 530; width: 800; height: 160
        source: "{timeline_image().as_uri()}"
        fillMode: Image.Stretch
        asynchronous: false
    }}
    Rectangle {{
        x: 800 * root.dragProgress; y: 530; width: 2; height: 160
        color: "#B4514A"
    }}

    ListView {{
        x: 920; width: 600; height: 1000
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
                Text {{ text: "clip " + index; font.pixelSize: 13; color: "#333" }}
                Rectangle {{
                    width: 56; height: 18; radius: 9; color: "#F8E1CD"
                    Text {{ anchors.centerIn: parent; text: "ready"; font.pixelSize: 10; color: "#A04A16" }}
                }}
            }}
        }}
        NumberAnimation on contentY {{
            from: 0; to: 500 * 48 - 1000; duration: 6000; loops: Animation.Infinite
        }}
    }}

    Timer {{
        interval: {WARMUP_MS}
        running: true
        onTriggered: {{
            player.pause()
            root.dragging = true
            dragTimer.start()
        }}
    }}
    Timer {{
        id: dragTimer
        interval: {STEP_MS}
        repeat: true
        onTriggered: {{
            root.dragElapsed += {STEP_MS}
            var ratio = Math.min(1.0, root.dragElapsed / {DRAG_MS})
            root.dragProgress = 0.1 + 0.8 * ratio
            player.position = player.duration * root.dragProgress
            if (root.dragElapsed >= {DRAG_MS}) {{
                dragTimer.stop()
                root.dragging = false
                player.position = player.duration * 0.9
                player.play()
            }}
        }}
    }}
}}
"""
    qml_path = Path(tempfile.mkdtemp(prefix="drag_qml_")) / "probe.qml"
    qml_path.write_text(qml, encoding="utf-8")
    view = QQuickView()
    view.setResizeMode(QQuickView.SizeRootObjectToView)
    view.resize(1600, 1000)
    view.setSource(QUrl.fromLocalFile(str(qml_path)))
    if view.status() != QQuickView.Ready:
        print("QML load failed:", [e.toString() for e in view.errors()])
        return 2
    view.show()

    frames = []
    started = [0]
    marks = {}

    def swapped():
        now = time.perf_counter_ns()
        if started[0] == 0:
            started[0] = now
            return
        frames.append((now, (now - started[0]) / 1_000_000))

    def mark(name):
        marks[name] = (time.perf_counter_ns(), int(view.rootObject().property("videoFrames")))

    view.frameSwapped.connect(swapped)
    QTimer.singleShot(WARMUP_MS, lambda: mark("drag_start"))
    QTimer.singleShot(WARMUP_MS + DRAG_MS, lambda: mark("drag_end"))
    QTimer.singleShot(WARMUP_MS + DRAG_MS + POST_MS, lambda: mark("post_end"))

    def finish():
        values = [frames[i][0] - frames[i - 1][0] for i in range(1, len(frames))]
        drag = [frames[i][0] - frames[i - 1][0]
                for i in range(1, len(frames))
                if WARMUP_MS <= frames[i][1] <= WARMUP_MS + DRAG_MS]
        post = [frames[i][0] - frames[i - 1][0]
                for i in range(1, len(frames))
                if WARMUP_MS + DRAG_MS < frames[i][1] <= WARMUP_MS + DRAG_MS + POST_MS]
        drag_frames = (marks["drag_end"][1] - marks["drag_start"][1]) if "drag_end" in marks else -1
        post_frames = (marks["post_end"][1] - marks["drag_end"][1]) if "post_end" in marks else -1
        print("mode=qml-drag backend=%s screen=%sHz" % (
            os.environ.get("QSG_RHI_BACKEND"), view.screen().refreshRate()))
        print("ui-all:", summary(values))
        print("ui-drag:", summary(drag))
        print("ui-post:", summary(post))
        print("preview-frames: drag=%d post=%d" % (drag_frames, post_frames))
        app.quit()

    QTimer.singleShot(WARMUP_MS + DRAG_MS + POST_MS + 150, finish)
    return app.exec()


def run_widgets():
    from PySide6.QtCore import QElapsedTimer, QRectF, Qt, QTimer, QUrl
    from PySide6.QtGui import QColor, QPainter, QPixmap
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PySide6.QtMultimediaWidgets import QVideoWidget
    from PySide6.QtWidgets import QApplication, QLabel, QListWidget, QListWidgetItem, QWidget

    app = QApplication(sys.argv[:1])

    class Timeline(QWidget):
        def __init__(self):
            super().__init__()
            self.progress = 0.1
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

    class Probe(QWidget):
        def __init__(self):
            super().__init__()
            self.resize(1600, 1000)
            self.video = QVideoWidget(self)
            self.video.setGeometry(0, 0, 900, 520)
            self.timeline = Timeline()
            self.timeline.setParent(self)
            self.timeline.setGeometry(0, 530, 800, 160)
            self.list = QListWidget()
            self.list.setParent(self)
            self.list.setGeometry(920, 0, 600, 1000)
            for index in range(500):
                item = QListWidgetItem("clip %d  trigger / take %d  ready" % (index, index))
                item.setSizeHint(__import__("PySide6").QtCore.QSize(600, 48))
                self.list.addItem(item)
            self.player = QMediaPlayer()
            self.audio = QAudioOutput()
            self.audio.setVolume(0)
            self.player.setAudioOutput(self.audio)
            self.player.setVideoOutput(self.video)
            self.player.setLoops(QMediaPlayer.Loops.Infinite)
            self.player.setSource(QUrl(VIDEO))
            self.player.play()
            self.video_frames = []
            self.player.videoSink().videoFrameChanged.connect(
                lambda frame: self.video_frames.append(time.perf_counter_ns()))
            self.ticks = []
            self.clock = QElapsedTimer()
            self.clock.start()
            self.started = 0
            self.last = 0
            self.timer = QTimer(self)
            self.timer.setInterval(8)
            self.timer.timeout.connect(self.tick)
            self.timer.start()
            self.drag_elapsed = 0
            self.drag_timer = QTimer(self)
            self.drag_timer.setInterval(STEP_MS)
            self.drag_timer.timeout.connect(self.drag_step)
            QTimer.singleShot(WARMUP_MS, self.drag_start)
            self.marks = {}

        def mark(self, name):
            self.marks[name] = (time.perf_counter(), len(self.video_frames))

        def drag_start(self):
            self.player.pause()
            self.mark("drag_start")
            self.drag_timer.start()

        def drag_step(self):
            self.drag_elapsed += STEP_MS
            ratio = min(1.0, self.drag_elapsed / DRAG_MS)
            self.timeline.progress = 0.1 + 0.8 * ratio
            self.timeline.update()
            self.player.setPosition(int(self.player.duration() * self.timeline.progress))
            if self.drag_elapsed >= DRAG_MS:
                self.drag_timer.stop()
                self.player.setPosition(int(self.player.duration() * 0.9))
                self.player.play()
                self.mark("drag_end")
                QTimer.singleShot(POST_MS, lambda: self.mark("post_end"))

        def tick(self):
            now = self.clock.nsecsElapsed()
            if self.started == 0:
                self.started = now
                self.last = now
                return
            if (now - self.started) / 1_000_000 >= WARMUP_MS:
                self.ticks.append(now - self.last)
            self.last = now
            self.list.verticalScrollBar().setValue(
                (self.list.verticalScrollBar().value() + 2) % 2000)

    window = Probe()
    window.show()

    def finish():
        drag_frames = window.marks["drag_end"][1] - window.marks["drag_start"][1]
        post_frames = window.marks["post_end"][1] - window.marks["drag_end"][1]
        print("mode=widgets-drag backend=raster screen=%sHz" % window.screen().refreshRate())
        print("ui-all:", summary(window.ticks))
        print("preview-frames: drag=%d post=%d" % (drag_frames, post_frames))
        app.quit()

    QTimer.singleShot(WARMUP_MS + DRAG_MS + POST_MS + 150, finish)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(run_qml() if sys.argv[1] == "qml" else run_widgets())
