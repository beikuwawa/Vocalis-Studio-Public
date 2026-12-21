"""Real temporary WAV reads through import, PCM, waveform and edit entry points."""
import hashlib
import io
import os
import tempfile
import time
import unittest
import wave
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import audio_io
from voicepack_backend.audio_edits import new_edit_state, keep_selection, read_pcm_wave, waveform_peaks, write_edit_wave
from voicepack_backend.audio_processing import pcm16_info
from voicepack_backend.land_audio import freeze_source_audio

_APP = None


def settled_audio(read):
    """Wait for the real service pool and queued waveform completion signal."""
    from PySide6.QtCore import QCoreApplication, QThreadPool
    global _APP
    _APP = QCoreApplication.instance() or QCoreApplication([])
    result = read()
    deadline = time.monotonic() + 5
    while result["state"] == "pending" and time.monotonic() < deadline:
        QThreadPool.globalInstance().waitForDone(100)
        _APP.processEvents()
        result = read()
    return result


def wav_bytes(value=1000):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as output:
        output.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        output.writeframes(int(value).to_bytes(2, "little", signed=True) * 8000)
    return stream.getvalue()


class ReadCounter:
    def __init__(self):
        self.bytes = Counter()
        self.original = Path.open

    def open(self, path, mode="r", *args, **kwargs):
        stream = self.original(path, mode, *args, **kwargs)
        if "r" not in mode or "b" not in mode:
            return stream
        counter = self

        class Reader:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return stream.__exit__(*args)

            def __getattr__(self, name):
                return getattr(stream, name)

            def read(self, size=-1):
                value = stream.read(size)
                counter.bytes[str(path.resolve())] += len(value)
                return value

        return Reader()


class AudioReadReuseTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="audio-io-")
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.source = self.root / "中文 source.wav"
        self.data = wav_bytes()
        self.source.write_bytes(self.data)
        audio_io._CACHE.clear()
        self.assertIsNotNone(audio_io.file_token(self.source), "this read-count check needs a real change token")
        self.counter = ReadCounter()
        counter = self.counter
        self.patch = patch.object(Path, "open", lambda path, *args, **kwargs: counter.open(path, *args, **kwargs))
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_hash_pcm_peaks_and_crop_share_one_source_read_and_detect_rewrite(self):
        expected = hashlib.sha256(self.data).hexdigest()
        for _ in range(2):
            self.assertEqual(audio_io.file_hash(self.source), expected)
            self.assertEqual(pcm16_info(self.source)["frames"], 8000)
            self.assertEqual(read_pcm_wave(self.source)["frames"], 8000)
            self.assertTrue(waveform_peaks(self.source, 100))
        state = keep_selection(new_edit_state(self.source), 100, 1000)
        edited = write_edit_wave(self.source, state, self.root / "edited.wav")
        self.assertEqual(edited["frames"], 900)
        self.assertEqual(self.counter.bytes[str(self.source)], len(self.data))
        self.assertEqual(self.counter.bytes[str(self.root / "edited.wav")], 0)
        timestamp = self.source.stat().st_mtime_ns
        self.source.write_bytes(wav_bytes(2000))
        os.utime(self.source, ns=(timestamp, timestamp))
        self.assertNotEqual(audio_io.file_hash(self.source), expected)
        self.assertEqual(read_pcm_wave(self.source)["pcm"][:2], (2000).to_bytes(2, "little"))
        self.assertEqual(self.counter.bytes[str(self.source)], 2 * len(self.data))

    def test_import_stream_hash_and_one_copied_pcm_read_survive_publish(self):
        project = self.root / "项目"
        project.mkdir()
        destination = project / "source.wav"
        result = freeze_source_audio(project, self.source, destination)
        self.assertEqual(result["sha256"], hashlib.sha256(self.data).hexdigest())
        self.assertEqual(self.counter.bytes[str(self.source)], len(self.data))
        self.assertEqual(sum(self.counter.bytes.values()), 2 * len(self.data))
        self.assertEqual(audio_io.file_hash(destination), result["sha256"])
        self.assertEqual(pcm16_info(destination), result["specification"])
        self.assertEqual(read_pcm_wave(destination)["frames"], 8000)
        self.assertEqual(sum(self.counter.bytes.values()), 2 * len(self.data))

    def test_publication_stream_checks_expected_digest_without_destination_reread(self):
        destination = self.root / "delivery.wav"
        expected = hashlib.sha256(self.data).hexdigest()
        audio_io.copy_verified(self.source, destination, expected)
        self.assertEqual(audio_io.file_hash(destination), expected)
        self.assertEqual(self.counter.bytes[str(self.source)], len(self.data))
        self.assertEqual(self.counter.bytes[str(destination)], 0)
        self.source.write_bytes(wav_bytes(2000))
        with self.assertRaisesRegex(ValueError, "摘要"):
            audio_io.copy_verified(self.source, self.root / "private.wav", expected)

    def test_land_projection_reads_in_background_then_reuses_wave_and_rejects_changed_file(self):
        from PySide6.QtCore import QCoreApplication
        from tests.test_service_land_file_context import LandFileContextTests, pcm
        from voicepack_backend import land_voicepack as land
        from voicepack_backend.export_settings import ExportSettingsStore
        from voicepack_backend.land_audio import adopt_locked_land_source
        global _APP
        _APP = QCoreApplication.instance() or QCoreApplication([])
        fixture = LandFileContextTests(methodName="runTest")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        store, key = fixture.initialize()
        source = pcm(fixture.root / "silence.wav", duration=.1, value=0, rate=48000)
        store = land.register_land_source(fixture.project, key, source, "silence",
            fixture.config["speakers"][0]["id"], store["revision"])
        item = land.land_audio_item(store["items"][key])
        component = fixture.root / "identity-only.exe"
        component.write_bytes(b"fixture; never executed")
        settings, _ = ExportSettingsStore(fixture.project).load()
        track = adopt_locked_land_source(fixture.project, item, settings, component)
        audio_io._CACHE.clear()
        self.counter.bytes.clear()
        read = lambda: fixture.ops.audio_get({"item_id": key})
        self.assertEqual(read()["state"], "pending")
        ready = settled_audio(read)
        self.assertEqual(ready["state"], "ready", ready)
        self.assertTrue(Path(ready["peaks"]["path"]).is_file())
        base = Path(track["base_audio_path"])
        count = self.counter.bytes[str(base)]
        self.assertEqual(count, base.stat().st_size)
        self.assertEqual(read()["peaks"], ready["peaks"])
        self.assertEqual(self.counter.bytes[str(base)], count)
        base.write_bytes(b"changed")
        changed = settled_audio(read)
        self.assertEqual(changed["state"], "error")
        self.assertEqual(changed["audio_path"], "")
        self.assertEqual(changed["peaks"], {})
