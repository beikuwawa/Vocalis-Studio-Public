"""Real file integrity gates; Qt offscreen tests are not audible acceptance."""
import array
import os
import tempfile
import time
import shutil
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QCoreApplication, QEvent
from voicepack_backend.storage import file_hash
from voicepack_ui.media_player import AudioPlayer


class ExportPlaybackIntegrityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="导出 试听 ")
        self.addCleanup(self._cleanup_temp)
        self.path = Path(self.temp.name) / "试听.wav"
        with wave.open(str(self.path), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(16000)
            audio.writeframes(array.array("h", [1000, -1000] * 8000).tobytes())
        self.sha = file_hash(self.path)
        self.player = AudioPlayer()
        self.addCleanup(self._cleanup_player)

    def _cleanup_player(self):
        self.player.shutdown()
        # Qt tears its native decoder down through DeferredDelete. Execute
        # that real teardown before removing fixture files, rather than racing
        # an arbitrary Windows media-handle release in unittest's cleanups.
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def _cleanup_temp(self):
        deadline = time.monotonic() + 2
        while True:
            try:
                self.temp.cleanup()
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                self.app.processEvents()
                time.sleep(.01)

    def pump(self, predicate):
        until = time.monotonic() + 5
        while not predicate() and time.monotonic() < until:
            self.app.processEvents()
            time.sleep(.005)
        self.assertTrue(predicate())

    def test_verifies_before_play_without_auto_start_on_select(self):
        self.player.set_audio(self.path, expected_sha256=self.sha)
        self.assertFalse(self.player._want_play)
        with patch.object(self.player, "_schedule_play_when_ready") as scheduled:
            self.player.toggle_playback()
            self.pump(lambda: not self.player._integrity_pending)
            self.assertTrue(self.player._want_play)
            self.assertTrue(scheduled.called)

    def test_changed_export_does_not_play_or_fallback(self):
        self.player.set_audio(self.path, expected_sha256=self.sha)
        with self.path.open("ab") as handle:
            handle.write(b"changed")
        with patch.object(self.player, "_schedule_play_when_ready") as scheduled:
            self.player.replay()
            self.pump(lambda: not self.player._integrity_pending)
            self.assertFalse(self.player._want_play)
            self.assertFalse(scheduled.called)
            self.assertIn("已改变", self.player.status_label.text())
            self.assertFalse(self.player.play_button.isEnabled())

    def test_deleted_export_detected_before_play(self):
        self.player.set_audio(self.path, expected_sha256=self.sha)
        self.player.player.setSource(__import__('PySide6.QtCore', fromlist=['QUrl']).QUrl())
        self.path.unlink()
        self.player.toggle_playback()
        self.assertFalse(self.player._want_play)
        self.assertIn("不存在", self.player.status_label.text())

    def test_late_integrity_result_cannot_start_different_audio(self):
        self.player.set_audio(self.path, expected_sha256=self.sha)
        generation, request = self.player._generation, self.player._integrity_request
        self.player.set_audio(None)
        self.player._integrity_finished(generation, request, str(self.path), "", (1, 1))
        self.assertFalse(self.player._want_play)
        self.assertIsNone(self.player.audio_path)

    def test_manual_reference_play_checks_existence_too(self):
        self.player.set_audio(self.path)
        self.player.player.setSource(__import__('PySide6.QtCore', fromlist=['QUrl']).QUrl())
        self.path.unlink()
        self.player.replay()
        self.assertFalse(self.player._want_play)
        self.assertIn("不存在", self.player.status_label.text())

    def test_export_private_copy_is_byte_exact_and_does_not_lock_formal_file(self):
        self.player.set_audio(self.path, expected_sha256=self.sha, private_copy=True)
        self.assertTrue(self.player._integrity_pending)
        self.assertFalse(self.player.play_button.isEnabled())
        self.assertFalse(self.player._want_play)
        self.pump(lambda: not self.player._integrity_pending and self.player.player.duration() > 0)
        self.assertEqual(self.player.audio_path, self.path.resolve())
        snapshot = self.player._private_snapshot_path
        self.assertIsNotNone(snapshot)
        self.assertNotEqual(snapshot, self.path)
        self.assertEqual(file_hash(snapshot), self.sha)
        self.assertEqual(snapshot.read_bytes(), self.path.read_bytes())
        self.assertEqual(Path(self.player.player.source().toLocalFile()).resolve(), snapshot.resolve())
        self.assertFalse(self.player._want_play)
        source_url = self.player.player.source()
        replacement = self.path.with_name("新导出 文件.wav")
        shutil.copyfile(self.path, replacement)
        old = self.path.with_name("原导出 备份.wav")
        # The decoder remains loaded throughout both rename and replacement.
        # This specifically checks the Windows lock observed in real exports.
        os.replace(self.path, old)
        os.replace(replacement, self.path)
        self.assertEqual(self.player.player.source(), source_url)
        self.assertEqual(file_hash(self.path), self.sha)
        self.assertEqual(file_hash(old), self.sha)
        with patch.object(self.player, "_schedule_play_when_ready") as scheduled:
            self.player.replay()
            self.pump(lambda: not self.player._integrity_pending)
            self.assertTrue(scheduled.called)
            self.assertTrue(self.player._want_play)

    def test_deleted_formal_export_never_plays_surviving_private_copy(self):
        self.player.set_audio(self.path, expected_sha256=self.sha, private_copy=True)
        self.pump(lambda: not self.player._integrity_pending and self.player.player.duration() > 0)
        snapshot = self.player._private_snapshot_path
        self.path.unlink()
        self.assertTrue(snapshot.is_file())
        self.player.replay()
        self.assertFalse(self.player._want_play)
        self.assertFalse(self.player.play_button.isEnabled())
        self.assertIn("不存在", self.player.status_label.text())

    def test_changed_formal_export_never_plays_old_private_copy(self):
        self.player.set_audio(self.path, expected_sha256=self.sha, private_copy=True)
        self.pump(lambda: not self.player._integrity_pending and self.player.player.duration() > 0)
        snapshot = self.player._private_snapshot_path
        with self.path.open("ab") as handle:
            handle.write(b"changed formal export")
        self.assertEqual(file_hash(snapshot), self.sha)
        self.player.replay()
        self.pump(lambda: not self.player._integrity_pending)
        self.assertFalse(self.player._want_play)
        self.assertIn("已改变", self.player.status_label.text())
        self.assertFalse(self.player._fallback_attempted)

    def test_private_copy_late_result_releases_copy_without_rebinding_source(self):
        temporary = tempfile.TemporaryDirectory(prefix="迟到 试听 副本 ")
        snapshot = Path(temporary.name) / "副本.wav"
        shutil.copyfile(self.path, snapshot)
        self.player.set_audio(None)
        self.player._integrity_finished(-1, -1, str(self.path), "", {"identity": (1, 1),
            "snapshot": {"temporary": temporary, "path": str(snapshot), "sha256": self.sha}})
        self.assertFalse(snapshot.exists())
        self.assertIsNone(self.player.audio_path)
        self.assertFalse(self.player._want_play)

    def test_private_copy_requires_known_formal_file_identity(self):
        self.player.set_audio(self.path, private_copy=True)
        self.assertFalse(self.player._integrity_pending)
        self.assertFalse(self.player.play_button.isEnabled())
        self.assertIn("缺少文件校验值", self.player.status_label.text())

    def test_millisecond_presentation_toggle_does_not_reload_or_play_source(self):
        self.player.set_audio(self.path, expected_sha256=self.sha, private_copy=True)
        self.pump(lambda: not self.player._integrity_pending and self.player.player.duration() > 0)
        source = self.player.player.source()
        generation = self.player._generation
        state = self.player.player.playbackState()
        expected_sha = self.player._expected_sha256
        self.player.set_time_precision_ms(True)
        self.assertEqual(self.player.time_label.text(), "00:00.000 / 00:01.000")
        self.assertEqual(self.player.player.source(), source)
        self.assertEqual(self.player.player.playbackState(), state)
        self.assertEqual(self.player._generation, generation)
        self.assertEqual(self.player._expected_sha256, expected_sha)
        self.assertFalse(self.player._want_play)
        self.player.set_time_precision_ms(False)
        self.assertEqual(self.player.time_label.text(), "00:00 / 00:01")
        self.assertEqual(self.player.player.source(), source)
        self.assertEqual(self.player.player.playbackState(), state)
        self.assertEqual(self.player._generation, generation)


if __name__ == "__main__":
    unittest.main()
