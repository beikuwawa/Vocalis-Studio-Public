"""Source-semantic restoration, not an on-screen fault reproduction.

Real isolated registry/base/WAV/record/peaks IO. Formal-export records are
explicit fixtures; no FFmpeg, DSP, actual publication, GUI or models run.
"""
import copy
import hashlib
import os
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import land_voicepack as land
from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.audio_edits import read_pcm_wave, waveform_peaks
from voicepack_backend.audio_export import item_export_key
from voicepack_backend.export_settings import ExportSettingsStore
from voicepack_backend.land_audio import adopt_locked_land_source
from voicepack_backend.project_paths import project_record
from voicepack_backend.project_store import ProjectStore
from voicepack_backend.storage import file_hash, write_json
from voicepack_service.audio_ops import PEAKS_COLUMNS, encode_peaks
from voicepack_service.land_ops import LandOps, _edit_frames
from voicepack_service.project_ops import ProjectOps


def pcm(path, *, value=0, rate=48000, seconds=.1):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        stream.writeframes(int(value).to_bytes(2, "little", signed=True) * round(seconds * rate))
    return path


class ExportPlaybackProjectionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="formal-playback-projection-")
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
        self.formal = pcm(self.project / "导出成品" / "fixture.wav", value=1200)

    def ledger(self, **changes):
        record = dict(copy.deepcopy(self.track), kind="audio_track_export", audio_path=str(self.formal),
            export_sha256=file_hash(self.formal), current_clip_sha256=self.track["export_sha256"],
            delivery_specification={"sample_rate": 48000, "channels": 1, "sample_width": 2},
            delivery_label="生成后已处理，导出为裁剪结果")
        record.update(changes)
        write_json(project_record(self.project, "audio_exports.json"),
            {"schema_version": 1, "revision": 1, "records": {item_export_key(self.item): record}})
        return record

    def read(self):
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("DSP")), \
             patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("gain")):
            return self.ops.audio_get({"item_id": self.key})

    def test_matching_formal_file_drives_path_sha_and_waveform_but_preserves_clip_identity(self):
        record = self.ledger()
        result = self.read()
        self.assertEqual(result["state"], "ready")
        self.assertEqual(Path(result["audio_path"]), self.formal)
        self.assertEqual(result["audio_source"], "export")
        self.assertEqual(result["playback_sha256"], record["export_sha256"])
        self.assertEqual(result["track"]["audio_sha256"], self.track["export_sha256"])
        self.assertNotEqual(result["playback_sha256"], result["track"]["audio_sha256"])
        expected = encode_peaks(waveform_peaks(read_pcm_wave(self.formal), bins=PEAKS_COLUMNS))
        self.assertEqual(result["peaks"]["sha256"], hashlib.sha256(expected).hexdigest())
        self.assertEqual(Path(result["peaks"]["path"]).read_bytes(), expected)
        self.assertIn("已正式导出", result["detail"])

    def test_resampled_delivery_keeps_native_crop_coordinates_and_duration(self):
        self.formal = pcm(self.formal, value=1400, rate=16000)
        settings = dict(self.settings, sample_rate=16000)
        _settings, revision = ExportSettingsStore(self.project).load()
        ExportSettingsStore(self.project).save(settings, revision)
        self.ledger(delivery_specification={"sample_rate": 16000, "channels": 1, "sample_width": 2})
        result = self.read()
        self.assertEqual(result["state"], "ready")
        self.assertEqual(result["sample_rate"], 16000)
        self.assertEqual(result["duration_ms"], 100)
        self.assertEqual(_edit_frames(self.track, [0, .5]), [0, 2400])
        self.assertEqual(self.track["base_specification"]["sample_rate"], 48000)

    def test_stale_track_edit_or_delivery_spec_uses_current_native_clip(self):
        for change in ({"track_id": "previous-track"}, {"edit_revision": 99},
                {"delivery_specification": {"sample_rate": 16000, "channels": 1}}):
            with self.subTest(change=change):
                self.ledger(**change)
                result = self.read()
                self.assertEqual(result["state"], "ready")
                self.assertEqual(Path(result["audio_path"]), Path(self.track["audio_path"]))
                self.assertEqual(result["audio_source"], "track")
                self.assertEqual(result["playback_sha256"], self.track["export_sha256"])
                self.assertIn("旧导出版本待更新", result["detail"])

    def test_matching_formal_missing_changed_or_undecodable_does_not_fall_back(self):
        self.ledger()
        self.formal.unlink()
        missing = self.read()
        self.assertEqual(missing["state"], "error")
        self.assertEqual(missing["audio_path"], "")
        self.assertEqual(missing["peaks"], {})
        self.assertIn("已导出文件不存在", missing["detail"])
        pcm(self.formal, value=1200)
        self.ledger()
        pcm(self.formal, value=1600)
        changed = self.read()
        self.assertEqual(changed["state"], "error")
        self.assertEqual(changed["audio_path"], "")
        self.assertEqual(changed["playback_sha256"], "")
        self.assertIn("试听文件已改变", changed["detail"])
        self.formal.write_bytes(b"not a WAV; explicit invalid record fixture")
        self.ledger()
        invalid = self.read()
        self.assertEqual(invalid["state"], "error")
        self.assertEqual(invalid["audio_path"], "")
        self.assertEqual(invalid["peaks"], {})
        self.assertTrue(Path(self.track["audio_path"]).is_file())

    def test_record_matched_file_with_different_duration_or_pcm_spec_is_rejected(self):
        pcm(self.formal, value=1200, seconds=.05)
        self.ledger()
        result = self.read()
        self.assertEqual(result["state"], "error")
        self.assertIn("基底时长不一致", result["detail"])
        pcm(self.formal, value=1200, rate=16000)
        self.ledger()  # Metadata still claims 48 kHz.
        result = self.read()
        self.assertEqual(result["state"], "error")
        self.assertIn("PCM 规格与记录不一致", result["detail"])
        self.assertEqual(result["audio_path"], "")

    def test_action_time_refresh_rejects_formal_changed_or_deleted_after_initial_projection(self):
        self.ledger()
        selected = self.read()
        self.assertEqual(selected["state"], "ready")
        self.assertEqual(selected["audio_source"], "export")
        original = self.formal.read_bytes()
        pcm(self.formal, value=1800)
        changed = self.read()  # Same audio.get RPC used immediately before play/seek.
        self.assertEqual(changed["state"], "error")
        self.assertEqual(changed["audio_path"], "")
        self.assertEqual(changed["peaks"], {})
        self.assertIn("试听文件已改变", changed["detail"])
        self.formal.write_bytes(original)
        self.assertEqual(self.read()["playback_sha256"], selected["playback_sha256"])
        self.formal.unlink()
        deleted = self.read()
        self.assertEqual(deleted["state"], "error")
        self.assertEqual(deleted["audio_path"], "")
        self.assertEqual(deleted["peaks"], {})
        self.assertIn("已导出文件不存在", deleted["detail"])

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
