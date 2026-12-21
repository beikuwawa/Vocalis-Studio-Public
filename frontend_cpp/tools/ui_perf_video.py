"""Fair video probe: real 720p playback + static timeline + 500 rich rows."""

from __future__ import annotations

import math
import os
import sys
import tempfile
import time
from pathlib import Path

SCRUB = os.environ.get("VOCALIS_PERF_SCRUB") == "1"
WARMUP_MS = 1500
SAMPLE_MS = 5000
def _repo_root():
    for parent in Path(__file__).resolve().parents:
        if (parent / "main.py").is_file():
            return parent
    return Path.cwd()


VIDEO_PATH = Path(os.environ.get(
    "VOCALIS_PERF_VIDEO",
    _repo_root() / "verification" / "test_tmp" / "perf_probe.mp4"))
VIDEO = VIDEO_PATH.as_uri()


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


QML_TEMPLATE = """
import QtQuick
import QtMultimedia

Item {
    id: root
    width: 1400
    height: 900
    property real progress: player.duration > 0 ? player.position / player.duration : 0
    property int videoFrames: 0
    property int playerState: player.playbackState
    property int playerStatus: player.mediaStatus
    property bool playerHasVideo: player.hasVideo
    property real playerPosition: player.position
    property string playerError: player.errorString
    property bool scrubForward: true

    Timer {
        interval: 300
        running: %s
        repeat: true
        onTriggered: {
            var step = root.scrubForward ? 6000 : -6000
            root.scrubForward = !root.scrubForward
            player.position = Math.max(0, Math.min(player.duration - 500,
                                                    player.position + step))
        }
    }

    MediaPlayer {
        id: player
        objectName: "player"
        source: "%s"
        loops: MediaPlayer.Infinite
        videoOutput: video
        audioOutput: AudioOutput { volume: 0 }
        Component.onCompleted: play()
    }

    VideoOutput {
        id: video
        objectName: "videoOut"
        width: 900
        height: 520
        fillMode: VideoOutput.PreserveAspectFit
        Connections {
            target: video.videoSink
            function onVideoFrameChanged(frame) { root.videoFrames++ }
        }
    }

    Image {
        id: timeline
        y: 530
        width: 900
        height: 200
        source: "%s"
        fillMode: Image.Stretch
        asynchronous: false
    }

    Rectangle {
        x: timeline.width * progress
        y: 530
        width: 2
        height: 200
        color: "#B4514A"
    }

    ListView {
        x: 920
        width: 460
        height: 900
        model: 500
        clip: true
        reuseItems: true
        cacheBuffer: 480
        delegate: Rectangle {
            required property int index
            width: 460
            height: 48
            color: index %% 2 ? "#f4f1ec" : "#ffffff"
            Row {
                anchors.fill: parent
                anchors.margins: 8
                spacing: 8
                Rectangle {
                    width: 28; height: 28; radius: 14; color: "#E77926"
                    Text { anchors.centerIn: parent; text: index; color: "white"; font.pixelSize: 11 }
                }
                Column {
                    width: 300
                    Text { text: "clip " + index; font.pixelSize: 13; color: "#333" }
                    Text { text: "trigger / take " + index; font.pixelSize: 11; color: "#888" }
                }
                Rectangle {
                    width: 56; height: 18; radius: 9; color: "#F8E1CD"
                    Text { anchors.centerIn: parent; text: "ready"; font.pixelSize: 10; color: "#A04A16" }
                }
            }
        }
        NumberAnimation on contentY {
            from: 0
            to: 500 * 48 - 900
            duration: 6000
            loops: Animation.Infinite
        }
    }
}


"""


def _timeline_image() -> Path:
    from PySide6.QtGui import QColor, QImage, QPainter, QPen

    image = QImage(900, 200, QImage.Format_ARGB32)
    image.fill(QColor("#faf9f6"))
    painter = QPainter(image)
    for index in range(300):
        painter.fillRect(index * 3, 20, 2, 120,
                         QColor("#F8E1CD" if index % 3 else "#E3F5F2"))
    painter.setPen(QPen(QColor("#E77926"), 1))
    for index in range(900):
        height = 30 + 80 * abs(math.sin(index * 0.05))
        y = 170 - height / 2
        if index == 0:
            painter.drawPoint(index, int(y))
        else:
            previous = 170 - (30 + 80 * abs(math.sin((index - 1) * 0.05))) / 2
            painter.drawLine(index - 1, int(previous), index, int(y))
    painter.end()
    path = Path(tempfile.mkdtemp(prefix="qml_timeline_")) / "timeline.png"
    image.save(str(path))
    return path


def run_qml():
    os.environ.setdefault("QSG_RHI_BACKEND", "d3d11")
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView

    app = QGuiApplication(sys.argv[:1])
    qml_text = QML_TEMPLATE % ("true" if SCRUB else "false",
                               VIDEO.replace("\\", "\\\\"),
                               _timeline_image().as_uri())
    view = QQuickView()
    view.setResizeMode(QQuickView.SizeRootObjectToView)
    view.resize(1400, 900)
    import tempfile
    qml_path = Path(tempfile.mkdtemp(prefix="qml_video_")) / "probe.qml"
    qml_path.write_text(qml_text, encoding="utf-8")
    view.setSource(QUrl.fromLocalFile(str(qml_path)))
    if view.status() != QQuickView.Ready:
        print("QML load failed:", [e.toString() for e in view.errors()])
        return 2
    view.show()

    from PySide6.QtCore import QObject
    player_obj = view.rootObject().findChild(QObject, "player")
    video_mark = [0, 0.0]

    def mark_video():
        video_mark[0] = view.rootObject().property("videoFrames")
        video_mark[1] = time.perf_counter()

    QTimer.singleShot(WARMUP_MS, mark_video)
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
        print("mode=qml-video backend=%s screen=%sHz scrub=%s" % (
            os.environ.get("QSG_RHI_BACKEND"), view.screen().refreshRate(), SCRUB))
        print("frames:", summary(values))
        print("render:", summary(render_ms, 1000.0))
        if player_obj is not None:
            root = view.rootObject()
            print("player: state=%s status=%s pos=%sms hasVideo=%s error=%s" % (
                root.property("playerState"), root.property("playerStatus"),
                root.property("playerPosition"), root.property("playerHasVideo"),
                root.property("playerError")))
        total_frames = int(view.rootObject().property("videoFrames") or 0)
        counted = total_frames - video_mark[0]
        span = time.perf_counter() - video_mark[1] if video_mark[1] else 0
        print("video-frames: total=%d sample=%d fps=%.1f" % (
            total_frames, counted, counted / span if span else 0))
        if total_frames == 0:
            print("VIDEO NOT RENDERING")
        try:
            shot_path = Path(tempfile.mkdtemp(prefix="qml_video_shot_")) / "frame.png"
            view.grabWindow().save(str(shot_path))
            print("frame-shot:", shot_path)
        except Exception as exc:  # noqa: BLE001
            print("screenshot failed:", exc)
        app.quit()

    QTimer.singleShot(WARMUP_MS + SAMPLE_MS, finish)
    return app.exec()


def run_widgets():
    from PySide6.QtCore import QElapsedTimer, QRectF, Qt, QTimer, QUrl
    from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PySide6.QtMultimediaWidgets import QVideoWidget
    from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QListWidget,
        QListWidgetItem, QVBoxLayout, QWidget)
    import tempfile

    app = QApplication(sys.argv[:1])

    class Timeline(QWidget):
        def __init__(self):
            super().__init__()
            self.progress = 0.0
            self.paints = []
            self.cache = QPixmap()

        def resizeEvent(self, event):
            self.cache = QPixmap(self.size())
            self.cache.fill(QColor("#faf9f6"))
            painter = QPainter(self.cache)
            for index in range(300):
                painter.fillRect(index * 3, 20, 2, 120,
                                 QColor("#F8E1CD" if index % 3 else "#E3F5F2"))
            painter.setPen(QPen(QColor("#E77926"), 1))
            for index in range(900):
                height = 30 + 80 * abs(math.sin(index * 0.05))
                y = 170 - height / 2
                if index == 0:
                    painter.drawPoint(index, int(y))
                else:
                    painter.drawLine(index - 1, int(170 - (30 + 80 * abs(math.sin((index - 1) * 0.05))) / 2),
                                     index, int(y))
            painter.end()
            super().resizeEvent(event)

        def paintEvent(self, event):
            started = time.perf_counter_ns()
            painter = QPainter(self)
            painter.drawPixmap(0, 0, self.cache)
            painter.fillRect(QRectF(self.width() * self.progress, 0, 2, self.height()),
                             QColor("#B4514A"))
            painter.end()
            self.paints.append((time.perf_counter_ns() - started) / 1000.0)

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
            self.resize(1400, 900)
            self.video = QVideoWidget()
            self.video.setGeometry(0, 0, 900, 520)
            self.timeline = Timeline()
            self.timeline.setParent(self)
            self.timeline.setGeometry(0, 530, 900, 200)
            self.list = QListWidget()
            self.list.setParent(self)
            self.list.setGeometry(920, 0, 460, 900)
            for index in range(500):
                item = QListWidgetItem(self.list)
                item.setSizeHint(__import__("PySide6").QtCore.QSize(460, 48))
                self.list.setItemWidget(item, RowWidget(index))
            self.player = QMediaPlayer()
            self.audio = QAudioOutput()
            self.audio.setVolume(0)
            self.player.setAudioOutput(self.audio)
            self.player.setVideoOutput(self.video)
            self.player.setLoops(QMediaPlayer.Loops.Infinite)
            self.player.setSource(QUrl(VIDEO))
            self.player.play()
            self.seek_forward = True
            self.seeks = 0
            self.seek_timer = None
            if SCRUB:
                self.seek_timer = QTimer(self)
                self.seek_timer.setInterval(300)
                self.seek_timer.timeout.connect(self.seek)
                self.seek_timer.start()
            self.video_frames = []
            self.last_frame = None

            def on_video_frame(frame):
                self.video_frames.append(time.perf_counter_ns())
                self.last_frame = frame

            sink = self.player.videoSink()
            if sink is not None:
                sink.videoFrameChanged.connect(on_video_frame)
            self.ticks = []
            self.timer = QTimer(self)
            self.timer.setInterval(8)
            self.timer.timeout.connect(self.tick)
            self.timer.start()
            self.scroll = 0
            self.clock = QElapsedTimer()
            self.clock.start()
            self.started = 0
            self.last = 0

        def seek(self):
            step = 6000 if self.seek_forward else -6000
            self.seek_forward = not self.seek_forward
            position = self.player.position() + step
            self.player.setPosition(max(0, min(self.player.duration() - 500, position)))
            self.seeks += 1

        def tick(self):
            now = self.clock.nsecsElapsed()
            if self.started == 0:
                self.started = now
                self.last = now
                return
            if (now - self.started) / 1_000_000 >= WARMUP_MS:
                self.ticks.append(now - self.last)
            self.last = now
            duration = max(1, self.player.duration())
            self.timeline.progress = max(0.0, min(1.0, self.player.position() / duration))
            self.timeline.update()
            self.scroll = (self.scroll + 2) % 2000
            self.list.verticalScrollBar().setValue(self.scroll)

    window = Probe()
    window.show()
    cpu0, wall0 = time.process_time(), time.perf_counter()

    def finish():
        print("mode=widgets-video backend=raster screen=%sHz scrub=%s" % (
            window.screen().refreshRate(), SCRUB))
        print("timer:", summary(window.ticks))
        print("timeline-paint:", summary(window.timeline.paints, 1000.0))
        print("player: state=%s status=%s pos=%sms hasVideo=%s error=%s" % (
            window.player.playbackState(), window.player.mediaStatus(),
            window.player.position(), window.player.hasVideo(), window.player.errorString()))
        if len(window.video_frames) >= 2:
            span = (window.video_frames[-1] - window.video_frames[0]) / 1e9
            print("video-frames: n=%d fps=%.1f" % (
                len(window.video_frames),
                (len(window.video_frames) - 1) / span if span else 0))
        else:
            print("video-frames: n=%d (NO VIDEO FRAMES)" % len(window.video_frames))
        try:
            image = window.last_frame.toImage() if window.last_frame is not None else None
            if image is not None and not image.isNull():
                shot = Path(tempfile.mkdtemp(prefix="widgets_video_shot_")) / "frame.png"
                image.save(str(shot))
                print("frame-shot:", shot)
        except Exception as exc:  # noqa: BLE001
            print("frame-shot failed:", exc)
        app.quit()

    QTimer.singleShot(WARMUP_MS + SAMPLE_MS, finish)
    return app.exec()


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "qml":
        raise SystemExit(run_qml())
    raise SystemExit(run_widgets())
