"""Reference validation uses synthetic test audio, never model evidence."""

import math
import struct
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from voicepack_backend.reference_audio import (MAX_REFERENCE_BYTES, ReferenceAudioCancelled,
    ReferenceAudioError, validate_reference_audio)
from voicepack_backend.storage import file_hash
from voicepack_backend.tool_paths import get_tool_paths


def pcm_wav(path, seconds=4, rate=16000):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(b"".join(struct.pack("<h", int(1000 * math.sin(index / 7)))
                                   for index in range(int(rate * seconds))))
    return path


def float_wav(path, seconds=4, value=.2):
    raw = struct.pack("<f", value) * int(16000 * seconds)
    header = b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 3, 1, 16000, 64000, 4, 32)
    path.write_bytes(b"RIFF" + struct.pack("<I", len(raw) + len(header) + 12) + header
                     + b"data" + struct.pack("<I", len(raw)) + raw)
    return path


class ReferenceAudioTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="reference 音频 空格 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.audio = pcm_wav(self.root / "参考.wav")
        self.ffmpeg = get_tool_paths().ffmpeg

    def test_pcm_fully_read_hash_and_exact_bounds(self):
        for seconds in (3, 4, 10):
            source = pcm_wav(self.root / (str(seconds) + ".wav"), seconds)
            before = file_hash(source)
            result = validate_reference_audio(source)
            self.assertTrue(result["full_decode"])
            self.assertEqual(result["decoded_frames_16k"], seconds * 16000)
            self.assertEqual(result["sha256"], before)
            self.assertEqual(file_hash(source), before)

    def test_short_and_long_rejected_without_cropping(self):
        for seconds in (2.9, 10.1):
            source = pcm_wav(self.root / (str(seconds) + ".wav"), seconds)
            before = file_hash(source)
            with self.assertRaisesRegex(ReferenceAudioError, "3～10"):
                validate_reference_audio(source)
            self.assertEqual(file_hash(source), before)

    def test_truncated_pcm_header_not_enough(self):
        data = self.audio.read_bytes()
        self.audio.write_bytes(data[:-10])
        with self.assertRaisesRegex(ReferenceAudioError, "截断"):
            validate_reference_audio(self.audio)

    def test_missing_empty_and_oversize(self):
        with self.assertRaisesRegex(ReferenceAudioError, "不存在"):
            validate_reference_audio(self.root / "absent.wav")
        empty = self.root / "empty.wav"
        empty.touch()
        with self.assertRaisesRegex(ReferenceAudioError, "为空"):
            validate_reference_audio(empty)
        large = self.root / "large.wav"
        with large.open("wb") as handle:
            handle.seek(MAX_REFERENCE_BYTES)
            handle.write(b"x")
        with self.assertRaisesRegex(ReferenceAudioError, "64MB"):
            validate_reference_audio(large)

    def test_cancellation_and_hash_mismatch(self):
        with self.assertRaises(ReferenceAudioCancelled):
            validate_reference_audio(self.audio, cancelled=lambda: True)
        with self.assertRaisesRegex(ReferenceAudioError, "SHA"):
            validate_reference_audio(self.audio, expected_sha256="0" * 64)

    def test_light_gate_does_not_decode_or_hash(self):
        with patch("voicepack_backend.reference_audio.file_hash", side_effect=AssertionError("UI hash")), \
                patch("voicepack_backend.reference_audio.subprocess.Popen", side_effect=AssertionError("UI decode")):
            result = validate_reference_audio(self.audio, decode=False)
        self.assertFalse(result["full_decode"])
        self.assertEqual(result["duration_seconds"], 4)
        self.assertNotIn("finite", result)

    def test_missing_ffmpeg_and_decode_error_explained(self):
        bad = self.root / "bad.mp3"
        bad.write_bytes(b"not audio")
        with self.assertRaisesRegex(ReferenceAudioError, "FFmpeg"):
            validate_reference_audio(bad, ffmpeg_path=self.root / "absent.exe")
        if not self.ffmpeg.is_file():
            self.skipTest("bundled FFmpeg unavailable")
        with self.assertRaisesRegex(ReferenceAudioError, "解码失败"):
            validate_reference_audio(bad, ffmpeg_path=self.ffmpeg)

    def test_compressed_format_full_decode_and_float_wav(self):
        if not self.ffmpeg.is_file():
            self.skipTest("bundled FFmpeg unavailable")
        compressed = self.root / "参考 中文.flac"
        subprocess.run([str(self.ffmpeg), "-nostdin", "-v", "error", "-i", str(self.audio), str(compressed)],
            check=True, timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        result = validate_reference_audio(compressed, ffmpeg_path=self.ffmpeg, work_dir=self.root)
        self.assertEqual(result["decoded_frames_16k"], 64000)
        self.assertTrue(result["finite"])
        floated = float_wav(self.root / "float.wav")
        self.assertEqual(validate_reference_audio(floated, ffmpeg_path=self.ffmpeg)["decoded_frames_16k"], 64000)
        self.assertFalse(list(self.root.glob(".reference-decode-*")))

    def test_nonfinite_float_audio_rejected(self):
        if not self.ffmpeg.is_file():
            self.skipTest("bundled FFmpeg unavailable")
        floated = float_wav(self.root / "nan.wav", value=float("nan"))
        with self.assertRaisesRegex(ReferenceAudioError, "非有限"):
            validate_reference_audio(floated, ffmpeg_path=self.ffmpeg)

    def test_timeout_kills_only_decoder_and_removes_private_output(self):
        fake = self.root / "ffmpeg.exe"
        fake.write_bytes(b"synthetic process injection, not executable")
        class Process:
            returncode = None
            killed = False
            waited = False
            def poll(self):
                return None
            def kill(self):
                self.killed = True
            def wait(self):
                self.waited = True
                return 1
        process = Process()
        bad = self.root / "bad.mp3"
        bad.write_bytes(b"synthetic")
        with patch("voicepack_backend.reference_audio.subprocess.Popen", return_value=process):
            with self.assertRaisesRegex(ReferenceAudioError, "超过"):
                validate_reference_audio(bad, ffmpeg_path=fake, timeout=.01, work_dir=self.root)
        self.assertTrue(process.killed and process.waited)
        self.assertFalse(list(self.root.glob(".reference-decode-*")))

    def test_cancellation_during_decoder_waits_for_exit(self):
        fake = self.root / "ffmpeg.exe"
        fake.write_bytes(b"synthetic process injection")
        class Process:
            killed = False
            waited = False
            def poll(self):
                return None
            def kill(self):
                self.killed = True
            def wait(self):
                self.waited = True
        process = Process()
        bad = self.root / "bad.mp3"
        bad.write_bytes(b"synthetic")
        calls = [0]
        def cancelled():
            calls[0] += 1
            return calls[0] > 1
        with patch("voicepack_backend.reference_audio.subprocess.Popen", return_value=process):
            with self.assertRaises(ReferenceAudioCancelled):
                validate_reference_audio(bad, ffmpeg_path=fake, cancelled=cancelled, work_dir=self.root)
        self.assertTrue(process.killed and process.waited)


if __name__ == "__main__":
    unittest.main()
