"""Tools playback uses the editable clip. Publication has a separate status.

Use real project state, Qt worker events, PCM, peaks and a short 16 kHz export.
Explicit alternate WAVs exercise identity, mutation and format validation.
"""
import hashlib
import os
import tempfile
import unittest
import wave
from pathlib import Path
from threading import Event
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from voicepack_backend import land_voicepack as land
from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.audio_edits import read_pcm_wave, waveform_peaks
from voicepack_backend.audio_export import (_register_export, export_record_is_current,
    get_export_record, item_export_key)
from voicepack_backend.audio_tracks import delivery_specification, get_track, publish_track_items
from voicepack_backend.export_settings import ExportSettingsStore
from voicepack_backend.land_audio import adopt_locked_land_source
from voicepack_backend.product_context import export_paths
from voicepack_backend.project_store import ProjectStore
from voicepack_backend.storage import file_hash
from voicepack_service.audio_ops import PEAKS_COLUMNS, encode_peaks
from voicepack_service.land_ops import LandOps, _audio_waveform_work, _edit_frames
from voicepack_service.production_audio_status import production_audio_states
from voicepack_service.project_ops import ProjectOps


def pcm(path, *, value=0, rate=48000, seconds=.1):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        stream.writeframes(int(value).to_bytes(2, "little", signed=True) * round(seconds * rate))
    return path


class ExportPlaybackProjectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="wav-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        settings = AppSettingsStore(self.root / "settings", legacy_directory=self.root / "legacy")
        projects = ProjectOps(ProjectStore(self.root / "recent.json", settings_store=settings))
        created = projects.create({"workflow": "tools", "category": "land", "name": "正式试听",
            "parent_dir": str(self.root / "projects"), "language": "en", "speakers": []})
        self.project = Path(created["path"])
        self.ops = LandOps(project_ops=projects)
        self.ops.store_ensure({})
        store = land.load_land_store(self.project)
        self.key = store["order"][0]
        source = pcm(self.root / "intentional-silence.wav")
        store = land.register_land_source(self.project, self.key, source, "silence",
            created["config"]["speakers"][0]["id"], store["revision"])
        self.item = land.land_audio_item(store["items"][self.key])
        self.settings, _revision = ExportSettingsStore(self.project).load()
        component = self.root / "identity-only.exe"
        component.write_bytes(b"identity only, never executed")
        self.track = adopt_locked_land_source(self.project, self.item, self.settings, component)
        environment = patch.dict(os.environ, {"VOCALIS_PEAKS_CACHE": str(self.root / "peaks")})
        environment.start()
        self.addCleanup(environment.stop)
        self.config = created["config"]
        row = dict(store["items"][self.key], item_id=self.key)
        self.formal = export_paths(self.project, self.settings, [row], self.config)[self.key]

    def ledger(self, **changes):
        # Use a distinct amplitude so substituting the published WAV for the
        # editor clip would be detectable in both its hash and its peaks.
        pcm(self.formal, value=1200)
        record = dict(self.track, kind="audio_track_export", status="succeeded", preview=False,
            export_key=item_export_key(self.item), audio_path=str(self.formal),
            export_sha256=file_hash(self.formal), current_clip_sha256=self.track["export_sha256"],
            delivery_specification=delivery_specification(self.settings, self.track))
        record.update(changes)
        _register_export(self.project, [record])
        return get_export_record(self.project, self.item)

    def assert_status(self, expected):
        observed = {}
        if self.formal.exists():
            path, fingerprint = land._regular_file(self.formal)
            observed[self.key] = {"path": str(path), "fingerprint": fingerprint}
        context = {"category": "land", "config": self.config, "project_id": self.config["project_id"]}
        state = production_audio_states(self.project, context, [self.key], observed, Event())[self.key]
        self.assertEqual(state["audio_status"], expected)
        self.assertEqual(state["wave_source"]["path"], self.track["audio_path"])

    def read(self):
        # The first audio.get schedules work. Consume only its matching Qt
        # event, exactly as the native controller does. A warm hit is direct.
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        received = {}

        def on_event(op, payload):
            if (op == "land.audio.changed" and payload.get("state") == "waveform_ready"
                    and payload["item_id"] == self.key and payload["wave_key"] == initial["wave_key"]):
                received.update(payload["audio"])
                loop.quit()

        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("DSP")), \
             patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("gain")):
            self.ops.bind_events(on_event)
            try:
                initial = self.ops.audio_get({"item_id": self.key})
                if initial["state"] != "pending":
                    return initial
                self.assertTrue(initial["wave_key"])
                self.assertEqual(initial["audio_path"], "")
                timer.start(5000)
                loop.exec()
                self.assertTrue(received, "No matching waveform_ready event")
                self.assertEqual(received["item_id"], self.key)
                return received
            finally:
                timer.stop()
                self.ops.bind_events(None)

    def assert_native(self):
        result = self.read()
        self.assertEqual(result["state"], "ready", result["detail"])
        self.assertEqual(Path(result["audio_path"]), Path(self.track["audio_path"]))
        self.assertEqual(result["audio_source"], "track")
        self.assertEqual(result["playback_sha256"], self.track["export_sha256"])
        self.assertEqual(result["track"]["audio_sha256"], self.track["export_sha256"])
        expected = encode_peaks(waveform_peaks(read_pcm_wave(self.track["audio_path"]), bins=PEAKS_COLUMNS))
        self.assertEqual(result["peaks"]["sha256"], hashlib.sha256(expected).hexdigest())
        self.assertEqual(Path(result["peaks"]["path"]).read_bytes(), expected)
        return result

    def test_formal_status_keeps_native_playback_hash_and_peaks(self):
        record = self.ledger()
        self.assertTrue(export_record_is_current(record, self.item, self.settings, verify_file=True))
        self.assert_status("exported")
        result = self.assert_native()
        self.assertNotEqual(result["playback_sha256"], record["export_sha256"])
        formal_peaks = encode_peaks(waveform_peaks(read_pcm_wave(self.formal), bins=PEAKS_COLUMNS))
        self.assertNotEqual(result["peaks"]["sha256"], hashlib.sha256(formal_peaks).hexdigest())

    def test_resampled_delivery_keeps_native_crop_coordinates_and_duration(self):
        settings = dict(self.settings, sample_rate=16000)
        _settings, revision = ExportSettingsStore(self.project).load()
        ExportSettingsStore(self.project).save(settings, revision)
        result = self.assert_native()
        self.assertEqual(result["sample_rate"], 48000)
        self.assertEqual(result["duration_ms"], 100)
        self.assertEqual(_edit_frames(self.track, [0, .5]), [0, 2400])
        self.assertEqual(self.track["base_specification"]["sample_rate"], 48000)
        track = get_track(self.project, self.item, verify_file=True)
        publication = publish_track_items([self.item], self.formal.parent, project_path=self.project,
            project_id=self.config["project_id"], speaker_id=self.item["speaker_id"], task_id=self.item["task_id"],
            settings=settings, track_records=[track], direct_track_export=True)
        self.assertEqual(publication["stats"]["exported"], 1, publication["failures"])
        output = read_pcm_wave(self.formal)
        self.assertEqual((output["rate"], output["frames"]), (16000, 1600))
        self.assert_status("exported")
        self.assertEqual(self.assert_native()["sample_rate"], 48000)

    def test_stale_track_edit_or_delivery_spec_uses_current_native_clip(self):
        for change in ({"track_id": "previous-track"}, {"edit_revision": 99},
                {"delivery_specification": dict(delivery_specification(self.settings, self.track), sample_rate=16000)}):
            with self.subTest(change=change):
                record = self.ledger(**change)
                self.assertFalse(export_record_is_current(record, self.item, self.settings))
                self.assert_native()

    def test_invalid_formal_bytes_clear_publication_without_replacing_track(self):
        self.ledger()
        self.assert_status("exported")
        for content in ("missing", "changed", "undecodable"):
            with self.subTest(content=content):
                if content == "missing":
                    self.formal.unlink()
                elif content == "changed":
                    pcm(self.formal, value=1600)
                else:
                    self.formal.write_bytes(b"not a WAV")
                self.assert_status("not_exported")
                self.assert_native()
                self.assertTrue(Path(self.track["audio_path"]).is_file())

    def test_record_matched_file_with_different_duration_or_pcm_spec_is_rejected(self):
        record = self.ledger()
        for changes, reason in (({"seconds": .05}, "基底时长不一致"),
                                ({"rate": 16000}, "PCM 规格与记录不一致")):
            with self.subTest(reason=reason):
                pcm(self.formal, value=1200, **changes)
                self.assert_status("not_exported")
                self.assert_native()
                # Exercise validation on a selected file whose hash really
                # matches, independently of the editor's source selection.
                request = {"key": reason, "path": str(self.formal), "sha256": file_hash(self.formal),
                    "item": self.item, "track": self.track, "specification": record["delivery_specification"]}
                error = _audio_waveform_work(self.project, request, None)
                self.assertEqual(error["state"], "error")
                self.assertIn(reason, error["detail"])
                self.assertEqual(error["audio_path"], "")
                self.assertEqual(error["playback_sha256"], "")

    def test_canvas_and_status_share_publication_identity_for_tools_and_regular_projects(self):
        from voicepack_backend.workspace_canvas import canvas_overview
        from voicepack_backend.product_context import file_identity
        from voicepack_backend.project_paths import project_descriptor_path
        from voicepack_backend.storage import read_json, write_json

        receipt = self.ledger()
        descriptor = project_descriptor_path(self.project)
        # Replace the bytes at exactly the authorized destination, leaving the receipt unchanged.
        original = self.formal.read_bytes()
        for workflow in ("tools", "gsv"):
            with self.subTest(workflow=workflow):
                config = dict(read_json(descriptor), workflow=workflow)
                write_json(descriptor, config)
                context = {"category": "land", "config": config, "project_id": config["project_id"]}
                for same in (True, False):
                    if same:
                        self.formal.write_bytes(original)
                    else:
                        pcm(self.formal, value=2184)
                    obs = {self.key: {"path": str(self.formal), "fingerprint": file_identity(self.formal.stat())}}
                    observed = production_audio_states(self.project, context, [self.key], obs, Event())[self.key]
                    self.assertEqual(observed["audio_status"], "exported" if same else "not_exported")
                    view = canvas_overview(self.project, records=())["production"]
                    self.assertEqual((view["exported"], view["not_exported"]), (int(same), int(not same)))
                self.assertEqual(get_export_record(self.project, self.item), receipt)

    def test_publication_rechecks_changed_restored_and_deleted_formal_file(self):
        record = self.ledger()
        self.assert_status("exported")
        selected = self.assert_native()
        original = self.formal.read_bytes()
        pcm(self.formal, value=1800)
        self.assert_status("not_exported")
        self.assertFalse(export_record_is_current(record, self.item, self.settings, verify_file=True))
        self.assertEqual(self.assert_native()["playback_sha256"], selected["playback_sha256"])
        self.formal.write_bytes(original)
        self.assert_status("exported")
        self.assertTrue(export_record_is_current(record, self.item, self.settings, verify_file=True))
        self.formal.unlink()
        self.assert_status("not_exported")
        self.assertFalse(export_record_is_current(record, self.item, self.settings, verify_file=True))
        self.assert_native()

    def test_action_time_refresh_rejects_native_clip_changed_or_deleted_after_projection(self):
        selected = self.read()
        self.assertEqual(selected["state"], "ready")
        self.assertEqual(selected["audio_source"], "track")
        native = Path(selected["audio_path"])
        original = native.read_bytes()
        pcm(native, value=1700)
        changed = self.read()
        self.assertEqual(changed["state"], "error")
        self.assertEqual(changed["audio_path"], "")
        self.assertEqual(changed["peaks"], {})
        self.assertTrue(Path(selected["source_path"]).is_file(), "external original remains separate")
        native.write_bytes(original)
        self.assertEqual(self.read()["playback_sha256"], selected["playback_sha256"])
        native.unlink()
        deleted = self.read()
        self.assertEqual(deleted["state"], "error")
        self.assertEqual(deleted["audio_path"], "")
        self.assertEqual(deleted["peaks"], {})


if __name__ == "__main__":
    unittest.main()
