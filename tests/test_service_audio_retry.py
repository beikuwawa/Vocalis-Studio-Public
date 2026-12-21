"""Real durable error/source/lock IO; retry DSP scheduling is a boundary spy."""
import copy
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tests import test_service_completed_current_track as fixtures
from voicepack_backend import air_voicepack as air, land_voicepack as land
from voicepack_backend.audio_preparation import _reserve, _request_state
from voicepack_backend.export_settings import ExportSettingsStore
from voicepack_backend.land_audio import adopt_locked_land_source
from voicepack_backend.tool_paths import get_tool_paths
from voicepack_service.project_ops import ProjectOpsError


class Signal:
    def connect(self, _callback):
        pass


class RetryBoundary:
    def __init__(self):
        self.record, self.pending, self.attempts = None, {}, []
        self.preparation_changed = Signal()
        self.signals = SimpleNamespace(progress=Signal(), finished=Signal())
    def preparation_record(self, *_args):
        return copy.deepcopy(self.record)
    def retry_preparation(self, *args, **kwargs):
        self.attempts.append((copy.deepcopy(args), copy.deepcopy(kwargs)))
        job = "retry-boundary-" + str(len(self.attempts))
        self.pending[job] = threading.Event()
        self.record = {"state": "preparing", "item": copy.deepcopy(args[2]), "job_id": job}
        return job


class AudioRetryServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.CompletedCurrentTrackServiceTests.setUpClass()

    def setUp(self):
        self.fixture = fixtures.CompletedCurrentTrackServiceTests("runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)

    def error_source(self, category):
        ops, owner, project, config, key, _target, payload = self.fixture.context(category)
        source = fixtures.pcm(self.fixture.root / (category + "-source.wav"))
        with patch.object(ops, "_start_prepare", return_value="not-executed"):
            imported = ops.audio_import({**payload, "path": str(source)})
        row = air.load_air_store(project)["languages"]["zh"]["items"][key] if category == "air" else land.load_land_store(project)["items"][key]
        item = air.air_audio_item(row) if category == "air" else land.land_audio_item(row)
        settings, _revision = ExportSettingsStore(project).load()
        _reserve(project, [item], settings, item["speaker_id"], item["task_id"], "historical-error")
        _request_state(project, item, "historical-error", "error", reason="fixture hard failure")
        payload["expected_revision"] = imported["revision"]
        boundary = RetryBoundary()
        owner._coordinator = boundary
        return ops, owner, project, key, item, settings, payload, boundary

    def test_history_error_single_click_and_active_duplicate_use_existing_retry_once(self):
        for category in ("land", "air"):
            with self.subTest(category=category):
                ops, _owner, project, _key, item, _settings, payload, boundary = self.error_source(category)
                status = ops.audio_get(payload)
                self.assertEqual(status["state"], "error")
                self.assertEqual(status["source_sha256"], item["sha256"])
                first = ops.audio_retry(payload)
                second = ops.audio_retry(payload)
                self.assertFalse(first["joined"])
                self.assertTrue(second["joined"])
                self.assertEqual(first["job_id"], second["job_id"])
                self.assertEqual(len(boundary.attempts), 1)
                args, kwargs = boundary.attempts[0]
                self.assertEqual(args[:2], (str(project), item["project_id"]))
                self.assertEqual(args[2]["sha256"], item["sha256"])
                self.assertEqual(kwargs["speaker_id"], item["speaker_id"])
                self.assertEqual(kwargs["task_id"], item["task_id"])
                self.assertEqual(kwargs["ffmpeg_path"], str(get_tool_paths().export_ffmpeg))
                self.assertNotIn("force", kwargs)
                boundary.pending.clear()
                boundary.record = {"state": "error", "item": copy.deepcopy(item)}
                ops.audio_get(payload)  # A read cannot submit the next attempt.
                self.assertEqual(len(boundary.attempts), 1)
                ops.audio_retry(payload)
                self.assertEqual(len(boundary.attempts), 2)

    def test_manual_or_mismatched_error_and_stale_revision_do_not_retry(self):
        for category in ("land", "air"):
            ops, _owner, project, _key, item, settings, payload, boundary = self.error_source(category)
            _request_state(project, item, "historical-error", "needs_manual", reason="manual fixture")
            self.assertEqual(ops.audio_get(payload)["state"], "needs_manual")
            with self.assertRaises(ProjectOpsError):
                ops.audio_retry(payload)
            stale = dict(item, sha256="a" * 64)
            _reserve(project, [stale], settings, item["speaker_id"], item["task_id"], "stale-error")
            _request_state(project, stale, "stale-error", "error", reason="belongs to older source")
            self.assertEqual(ops.audio_get(payload)["state"], "outdated")
            with self.assertRaises(ProjectOpsError):
                ops.audio_retry(payload)
            boundary.record = {"state": "error", "item": stale}
            with self.assertRaises(ProjectOpsError):
                ops.audio_retry(payload)
            wrong_revision = "0" * 64 if category == "air" else -1
            with self.assertRaises(ProjectOpsError):
                ops.audio_retry(dict(payload, expected_revision=wrong_revision))
            self.assertEqual(boundary.attempts, [])

    def test_damaged_locked_base_is_not_repaired_by_retry(self):
        ops, _owner, project, key, item, settings, payload, boundary = self.error_source("land")
        silence = fixtures.pcm(self.fixture.root / "placeholder-silence.wav", value=0)
        # Intentional silence uses the existing exact .1s contract.
        import wave
        with wave.open(str(silence), "wb") as stream:
            stream.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            stream.writeframes(b"\0\0" * 4800)
        store = land.load_land_store(project)
        store = land.register_land_source(project, key, silence, "silence", item["speaker_id"], store["revision"])
        locked_item = land.land_audio_item(store["items"][key])
        track = adopt_locked_land_source(project, locked_item, settings, get_tool_paths().export_ffmpeg)
        from pathlib import Path
        Path(track["base_audio_path"]).write_bytes(b"corrupted fixture")
        payload["expected_revision"] = store["revision"]
        result = ops.audio_get(payload)
        if result["state"] == "pending":
            # Locked file integrity is checked by the waveform worker.
            def completed():
                return next((event["audio"] for op, event in self.fixture.events
                             if op == "land.audio.changed" and event.get("state") == "waveform_ready"
                             and event["wave_key"] == result["wave_key"]), None)
            self.fixture.wait(completed)
            result = completed()
        self.assertEqual(result["state"], "error")
        with self.assertRaises(ProjectOpsError) as raised:
            ops.audio_retry(payload)
        self.assertEqual(raised.exception.code, "land_audio_retry_not_allowed")
        self.assertEqual(boundary.attempts, [])


if __name__ == "__main__":
    unittest.main()
