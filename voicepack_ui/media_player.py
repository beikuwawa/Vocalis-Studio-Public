"""Read-only audio preview, with an asynchronous PCM conversion fallback."""

from __future__ import annotations
from voicepack_backend.ui_i18n import tr, localize_message

import tempfile
import hashlib
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, QTimer, Qt, QUrl, Signal, Slot, QObject, QRunnable, QThreadPool
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget

from voicepack_backend.application_paths import ApplicationDataError, get_app_paths

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
except ImportError:
    QAudioOutput = QMediaPlayer = None


_pending_cleanup = []


class _IntegritySignals(QObject):
    finished = Signal(int, int, str, str, object)


class _IntegrityWorker(QRunnable):
    """Verify published audio outside the GUI before each play request."""
    def __init__(self, signals, generation, request, path, expected, *, private_copy=False):
        super().__init__()
        self.signals, self.generation, self.request = signals, generation, request
        self.path, self.expected = path, expected
        self.private_copy = bool(private_copy)

    def run(self):
        error, identity = "", None
        temporary = output = None
        try:
            before = self.path.stat()
            digest = hashlib.sha256()
            if self.private_copy:
                paths = get_app_paths()
                temporary = tempfile.TemporaryDirectory(prefix="voicewt_export_playback_",
                    dir=str(paths.ensure_directory(paths.temp_dir)))
                snapshot = Path(temporary.name) / ("audio" + self.path.suffix.lower())
                output = snapshot.open("wb")
            else:
                snapshot = output = None
            with self.path.open("rb") as handle:
                try:
                    while chunk := handle.read(1024 * 1024):
                        digest.update(chunk)
                        if output is not None:
                            output.write(chunk)
                finally:
                    if output is not None:
                        output.close()
            after = self.path.stat()
            identity = (after.st_size, after.st_mtime_ns)
            if (before.st_size, before.st_mtime_ns) != identity or digest.hexdigest() != self.expected:
                raise ValueError(tr('试听文件已改变；请重新选择有效音频或重新导出。'))
            if temporary is not None:
                copied_digest = hashlib.sha256()
                with snapshot.open("rb") as handle:
                    while chunk := handle.read(1024 * 1024):
                        copied_digest.update(chunk)
                if snapshot.stat().st_size != after.st_size or copied_digest.hexdigest() != digest.hexdigest():
                    raise ValueError(tr('试听私有副本校验失败；正式导出文件未修改。'))
                identity = {"identity": identity, "snapshot": {"temporary": temporary,
                    "path": str(snapshot), "sha256": copied_digest.hexdigest()}}
        except (OSError, ValueError, ApplicationDataError) as exc:
            error = tr('试听文件校验失败：{value_1}', value_1=localize_message(str(exc)))
            if output is not None:
                output.close()
            if temporary is not None:
                temporary.cleanup()
                temporary = None
            identity = None
        try:
            self.signals.finished.emit(self.generation, self.request, str(self.path), error, identity)
        except RuntimeError:
            # The page may be destroyed while the read-only worker finishes.
            if temporary is not None:
                temporary.cleanup()


def _retire_temporary(temporary) -> None:
    """Qt's Windows decoder can release the WAV handle after setSource returns."""
    _pending_cleanup.append(temporary)

    def cleanup(attempt=0):
        try:
            temporary.cleanup()
        except OSError:
            # 解码器可能在 setSource 返回后几秒才释放句柄；重试 5 秒仍失败就停止
            # 定时器（不能为一次清理挂一条永久 100ms 定时链）。
            if attempt < 50:
                QTimer.singleShot(100, lambda: cleanup(attempt + 1))
        else:
            if temporary in _pending_cleanup:
                _pending_cleanup.remove(temporary)

    cleanup()


class AudioPlayer(QWidget):
    """Play original audio; FFmpeg writes only a disposable preview WAV."""

    statusChanged = Signal(str)
    failed = Signal(str)

    def __init__(self, parent=None, *, ffmpeg_path: str | Path | None = None,
                 compact: bool = False, time_precision_ms: bool = False) -> None:
        super().__init__(parent)
        self.ffmpeg_path = Path(ffmpeg_path) if ffmpeg_path else None
        self.audio_path: Path | None = None
        self._expected_sha256 = ""
        self._integrity_request = 0
        self._integrity_pending = False
        self._integrity_identity = None
        self._integrity_signals = _IntegritySignals(self)
        self._integrity_signals.finished.connect(self._integrity_finished, Qt.ConnectionType.QueuedConnection)
        self._generation = 0
        self._conversion: dict | None = None
        self._playback_temp = None
        self._private_copy = False
        self._private_snapshot_path = None
        self._fallback_attempted = False
        self._want_play = False
        self._pending_seek: int | None = None
        self._play_scheduled_generation: int | None = None
        self._closed = False
        self._compact = compact
        self._time_precision_ms = bool(time_precision_ms)
        self.player = None
        self.audio_output = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        controls = QHBoxLayout()
        self.play_button = QPushButton(tr('播放'))
        self.stop_button = QPushButton(tr('停止'))
        self.replay_button = QPushButton(tr('重播'))
        self.position_slider = QSlider(Qt.Orientation.Horizontal)
        self.position_slider.setRange(0, 0)
        self.time_label = QLabel(self._display_clock(0) + " / " + self._display_clock(0))
        controls.addWidget(self.play_button)
        controls.addWidget(self.stop_button)
        controls.addWidget(self.replay_button)
        controls.addWidget(self.position_slider, 1)
        controls.addWidget(self.time_label)
        if compact:
            # Presentation only: preserve the same decoder, retry and safe
            # stop state machine used by the full player in other pages.
            self.stop_button.hide()
            self.replay_button.hide()
            self.play_button.setFixedWidth(64)
            self.play_button.setToolTip(tr('播放／暂停；播放结束后可再次点击试听。'))
            self.time_label.setMinimumWidth(88)
        layout.addLayout(controls)
        self.status_label = QLabel(tr('请选择音频条目。'))
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        if compact:
            self.status_label.hide()
        self.play_button.clicked.connect(self.toggle_playback)
        self.stop_button.clicked.connect(self.stop)
        self.replay_button.clicked.connect(self.replay)
        self.position_slider.sliderReleased.connect(self._seek)

        if QMediaPlayer is not None:
            self.player = QMediaPlayer(self)
            self.audio_output = QAudioOutput(self)
            self.audio_output.setVolume(.85)
            self.player.setAudioOutput(self.audio_output)
            self.player.errorOccurred.connect(self._media_error)
            self.player.positionChanged.connect(self._position_changed)
            self.player.durationChanged.connect(self._duration_changed)
            self.player.playbackStateChanged.connect(self._playback_changed)
            self.player.mediaStatusChanged.connect(self._media_status_changed)
        else:
            self._status(tr('当前环境缺少 QtMultimedia，无法试听。'))
        self._enable(False)

    def _status(self, message: str, *, error: bool = False) -> None:
        if self._closed:
            return
        self.status_label.setText(localize_message(message))
        if self._compact:
            self.status_label.setVisible(error)
        self.statusChanged.emit(message)
        if error:
            self.failed.emit(message)

    def _enable(self, enabled: bool) -> None:
        enabled = enabled and self.player is not None
        self.play_button.setEnabled(enabled)
        self.stop_button.setEnabled(enabled)
        self.replay_button.setEnabled(enabled)
        self.position_slider.setEnabled(enabled)

    def _reset_media(self, *, reload: bool = False) -> None:
        if self.player is None:
            return
        source = self.player.source() if reload and not self._closed else QUrl()
        # Qt 6.7's Windows FFmpeg pipeline can deadlock in stop() immediately
        # after replay starts. Pausing and unloading releases that pipeline
        # without entering its stop/rewind path. Loading the retained URL is
        # asynchronous and leaves the preview stopped at the beginning.
        self.player.pause()
        self.player.setSource(QUrl())
        if not source.isEmpty():
            self.player.setSource(source)

    def set_audio(self, path: str | Path | None, *, expected_sha256: str = "",
                  private_copy: bool = False) -> None:
        selected = Path(path).resolve() if path else None
        if (not self._closed and selected is not None and selected == self.audio_path
                and expected_sha256 == self._expected_sha256
                and bool(private_copy) == self._private_copy
                and selected.is_file() and self.player is not None
                and (self._conversion is not None or (self._private_copy and self._integrity_pending)
                    or not self.player.source().isEmpty())
                and self.player.mediaStatus() != QMediaPlayer.MediaStatus.InvalidMedia):
            # Immutable result paths are often selected again immediately after
            # an edit callback. Reloading that same asynchronously-loading URL
            # discards WMF's pending play request and restarts decoder setup.
            return
        self._generation += 1
        self._integrity_request += 1
        self._integrity_pending = False
        self._integrity_identity = None
        self._expected_sha256 = expected_sha256
        self._private_copy = bool(private_copy)
        self._private_snapshot_path = None
        self._want_play = False
        self._pending_seek = None
        self._fallback_attempted = False
        self._reset_media()
        self._cancel_conversion()
        self._clear_playback_temp()
        self.audio_path = selected
        self.position_slider.setRange(0, 0)
        self.time_label.setText(self._display_clock(0) + " / " + self._display_clock(0))
        self._enable(False)
        if not self.audio_path:
            self._status(tr('请选择音频条目。'))
        elif not self.audio_path.is_file():
            self._status(tr('音频不存在：{value_1}', value_1=self.audio_path), error=True)
        elif self.player is None:
            self._status(tr('当前环境缺少 QtMultimedia，无法试听。'), error=True)
        elif self._private_copy:
            if not self._expected_sha256:
                self._status(tr('正式导出试听缺少文件校验值，请重新导出。'), error=True)
                return
            self._integrity_pending = True
            self._status(tr('正在准备逐字节校验的导出试听副本…'))
            QThreadPool.globalInstance().start(_IntegrityWorker(self._integrity_signals,
                self._generation, self._integrity_request, self.audio_path, self._expected_sha256,
                private_copy=True))
        else:
            self.player.setSource(QUrl.fromLocalFile(str(self.audio_path)))
            self._enable(True)
            self._status(tr('音频只读，点击播放试听。'))

    def toggle_playback(self) -> None:
        if self.player is None or not self.audio_path:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
            self._want_play = False
        else:
            self._request_play()

    def stop(self) -> None:
        self._integrity_request += 1
        self._integrity_pending = False
        self._want_play = False
        self._pending_seek = None
        self._reset_media(reload=True)

    def replay(self) -> None:
        if self.player is None or not self.audio_path:
            return
        self._pending_seek = 0
        self._request_play()

    def _request_play(self) -> None:
        if self._closed or not self.audio_path:
            return
        if not self.audio_path.is_file():
            self._invalidate_audio(tr('试听文件不存在；请重新选择有效音频或重新导出。'))
            return
        if not self._expected_sha256:
            self._want_play = True
            self._schedule_play_when_ready()
            return
        if self._integrity_pending:
            # 第二次点播放视为取消这次仍在进行的校验；否则用户只能干等或先 stop()。
            self._integrity_request += 1
            self._integrity_pending = False
            self._want_play = False
            self._status("已取消试听文件校验。")
            return
        self._integrity_request += 1
        self._integrity_pending = True
        self._want_play = False
        self._status(tr('正在校验试听文件…'))
        QThreadPool.globalInstance().start(_IntegrityWorker(self._integrity_signals,
            self._generation, self._integrity_request, self.audio_path, self._expected_sha256))

    @Slot(int, int, str, str, object)
    def _integrity_finished(self, generation, request, path, error, identity):
        snapshot = identity.get("snapshot") if isinstance(identity, dict) else None
        if (self._closed or generation != self._generation or request != self._integrity_request
                or str(self.audio_path) != path):
            if snapshot:
                _retire_temporary(snapshot["temporary"])
            return
        self._integrity_pending = False
        if error:
            self._invalidate_audio(error)
            return
        if snapshot:
            # QMediaPlayer owns only this verified byte-for-byte copy. Keeping
            # audio_path on the formal file ensures delete/change checks remain
            # mandatory on every subsequent play request.
            self._clear_playback_temp()
            self._playback_temp = snapshot["temporary"]
            self._private_snapshot_path = Path(snapshot["path"])
            self._integrity_identity = identity["identity"]
            self.player.setSource(QUrl.fromLocalFile(str(self._private_snapshot_path)))
            self._enable(True)
            self._want_play = False
            self._status(tr('导出试听副本已校验；播放前继续核验正式导出文件。'))
            return
        self._integrity_identity = identity
        self._want_play = True
        self._status(tr('试听文件校验通过。'))
        self._schedule_play_when_ready()

    def _invalidate_audio(self, message):
        self._want_play = False
        self._integrity_pending = False
        self._reset_media()
        self._enable(False)
        self._status(message, error=True)

    def _schedule_play_when_ready(self) -> None:
        if (self._closed or self.player is None or not self._want_play or self._conversion is not None
                or self.player.mediaStatus() not in (QMediaPlayer.MediaStatus.LoadedMedia,
                    QMediaPlayer.MediaStatus.BufferedMedia, QMediaPlayer.MediaStatus.EndOfMedia)):
            return
        generation = self._generation
        if self._play_scheduled_generation == generation:
            return
        self._play_scheduled_generation = generation
        # Starting from a multimedia signal handler can re-enter its native
        # decoder. Start on the next Qt event turn, using only the latest URL.
        QTimer.singleShot(0, lambda: self._play_when_ready(generation))

    def _play_when_ready(self, generation: int) -> None:
        if self._play_scheduled_generation == generation:
            self._play_scheduled_generation = None
        if (generation != self._generation or self._closed or self.player is None
                or not self._want_play or self._conversion is not None):
            return
        if self.player.mediaStatus() not in (QMediaPlayer.MediaStatus.LoadedMedia,
                QMediaPlayer.MediaStatus.BufferedMedia, QMediaPlayer.MediaStatus.EndOfMedia):
            return
        try:
            stat = self.audio_path.stat()
            if self._expected_sha256 and (stat.st_size, stat.st_mtime_ns) != self._integrity_identity:
                self._want_play = False
                self._request_play()
                return
        except (OSError, AttributeError):
            self._invalidate_audio(tr('试听文件不存在；请重新选择有效音频或重新导出。'))
            return
        if self._pending_seek is not None:
            position, self._pending_seek = self._pending_seek, None
            self.player.setPosition(position)
        self.player.play()

    def _media_status_changed(self, status) -> None:
        if self._closed or self.player is None or self.player.mediaStatus() != status:
            return
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            self._want_play = False
            self._pending_seek = None
        elif status in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia):
            self._schedule_play_when_ready()

    def _seek(self) -> None:
        if self.player is not None:
            self.player.setPosition(self.position_slider.value())

    @staticmethod
    def _clock(milliseconds: int) -> str:
        seconds = max(0, milliseconds // 1000)
        return f"{seconds // 60:02d}:{seconds % 60:02d}"

    def _display_clock(self, milliseconds: int) -> str:
        clock = self._clock(milliseconds)
        return clock + f".{max(0, int(milliseconds)) % 1000:03d}" if self._time_precision_ms else clock

    def set_time_precision_ms(self, enabled: bool) -> None:
        """Change presentation only, preserving the current source and playback."""
        if self._closed:
            return
        self._time_precision_ms = bool(enabled)
        self._position_changed(self.player.position() if self.player is not None else 0)

    def _position_changed(self, position: int) -> None:
        if self._closed:
            return
        if not self.position_slider.isSliderDown():
            self.position_slider.setValue(position)
        duration = self.player.duration() if self.player is not None else 0
        self.time_label.setText(f"{self._display_clock(position)} / {self._display_clock(duration)}")

    def _duration_changed(self, duration: int) -> None:
        if self._closed:
            return
        self.position_slider.setMaximum(duration)
        self._position_changed(self.player.position() if self.player is not None else 0)

    def _playback_changed(self, state) -> None:
        if self._closed:
            return
        playing = QMediaPlayer is not None and state == QMediaPlayer.PlaybackState.PlayingState
        self.play_button.setText(tr('暂停') if playing else tr('播放'))

    def _media_error(self, error, message: str = "") -> None:
        if self._closed or not self.audio_path or error == QMediaPlayer.Error.NoError:
            return
        if self._fallback_attempted:
            self._enable(False)
            self._status(tr('试听失败：{value_1}', value_1=message or tr('PCM 音频也无法播放')), error=True)
            return
        self._start_fallback(message)

    def _start_fallback(self, native_error: str = "") -> None:
        if self._conversion is not None or not self.audio_path or self._closed:
            return
        self._fallback_attempted = True
        if not self.ffmpeg_path or not self.ffmpeg_path.is_file():
            self._enable(False)
            self._status(tr('试听失败：{value_1}；未找到 FFmpeg。', value_1=native_error or tr('当前格式无法播放')), error=True)
            return
        conversion_source = self._private_snapshot_path if self._private_copy else self.audio_path
        self._reset_media()
        temporary = None
        try:
            paths = get_app_paths()
            temporary = tempfile.TemporaryDirectory(prefix="voicewt_audio_preview_",
                dir=str(paths.ensure_directory(paths.temp_dir)))
            environment = paths.child_environment()
        except (OSError, ApplicationDataError) as exc:
            if temporary is not None:
                temporary.cleanup()
            self._enable(False)
            self._status(tr('试听临时目录不可用：{value_1}', value_1=localize_message(str(exc))), error=True)
            return
        output = Path(temporary.name) / "preview.wav"
        # The application owns QProcess until it exits, even if the dialog closes.
        process = QProcess(QApplication.instance())
        process_environment = QProcessEnvironment()
        for name, value in environment.items():
            process_environment.insert(name, value)
        process.setProcessEnvironment(process_environment)
        entry = {"process": process, "temporary": temporary, "output": output,
                 "generation": self._generation}
        self._conversion = entry
        process.finished.connect(lambda code, status: self._conversion_finished(entry, code, status))
        process.errorOccurred.connect(lambda error: self._conversion_error(entry, error))
        self._enable(False)
        self._status(tr('正在准备 PCM 试听副本…'))
        process.start(str(self.ffmpeg_path), ["-nostdin", "-v", "error", "-y", "-i",
                                            str(conversion_source), "-vn", "-acodec", "pcm_s16le",
                                            "-ar", "44100", str(output)])

    def _conversion_error(self, entry: dict, error) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            self._conversion_finished(entry, -1, QProcess.ExitStatus.CrashExit)

    def _conversion_finished(self, entry: dict, code: int, status) -> None:
        process = entry["process"]
        current = self._conversion is entry and entry["generation"] == self._generation and not self._closed
        if self._conversion is entry:
            self._conversion = None
        error = bytes(process.readAllStandardError()).decode("utf-8", "replace").strip()
        if current and code == 0 and status == QProcess.ExitStatus.NormalExit and entry["output"].is_file():
            self._playback_temp = entry["temporary"]
            self.player.setSource(QUrl.fromLocalFile(str(entry["output"])))
            self._enable(True)
            self._status(tr('已使用临时 PCM 副本试听，原音频未修改。'))
            self._schedule_play_when_ready()
        else:
            _retire_temporary(entry["temporary"])
            if current:
                self._enable(False)
                self._status(tr('PCM 试听转换失败：{value_1}', value_1=error or process.errorString()), error=True)
        process.deleteLater()

    def _cancel_conversion(self) -> None:
        if self._conversion is not None:
            entry, self._conversion = self._conversion, None
            if entry["process"].state() != QProcess.ProcessState.NotRunning:
                entry["process"].kill()
            else:
                _retire_temporary(entry["temporary"])
                entry["process"].deleteLater()

    def _clear_playback_temp(self) -> None:
        if self._playback_temp is not None:
            _retire_temporary(self._playback_temp)
            self._playback_temp = None

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._generation += 1
        self._integrity_request += 1
        self._want_play = False
        self._pending_seek = None
        self._reset_media()
        self._cancel_conversion()
        self._clear_playback_temp()
        # Unload before disposing the native decoder, then release it through
        # Qt's GUI event queue. Letting cyclic QWidget wrappers own live media
        # children until Python GC gives Windows media teardown an arbitrary
        # order relative to queued duration/position callbacks.
        player, output = self.player, self.audio_output
        self.player = self.audio_output = None
        if player is not None:
            for signal, slot in ((player.errorOccurred, self._media_error),
                                 (player.positionChanged, self._position_changed),
                                 (player.durationChanged, self._duration_changed),
                                 (player.playbackStateChanged, self._playback_changed),
                                 (player.mediaStatusChanged, self._media_status_changed)):
                signal.disconnect(slot)
            player.setAudioOutput(None)
            player.setParent(QApplication.instance())
            player.deleteLater()
        if output is not None:
            output.setParent(QApplication.instance())
            output.deleteLater()
