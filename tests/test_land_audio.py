"""Real isolated WAV/registry/track IO; no real FFmpeg, synthesis or DSP claims."""
import copy
import tempfile
import unittest
import uuid
import wave
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import land_audio, land_voicepack as land
from voicepack_backend import audio_preparation as preparation, audio_tracks as tracks
from voicepack_backend.audio_export import AudioExportCancelled, item_export_key
from voicepack_backend.audio_processing import component_identity, pcm16_info, processing_identity, processing_settings, settings_hash
from voicepack_backend.export_settings import ExportSettingsStore
from voicepack_backend.project_paths import processing_path
from voicepack_backend.storage import file_hash, utc_now, write_json


def wav(path, *, seconds=.1, value=0, rate=8000):
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes(int(value).to_bytes(2, "little", signed=True) * round(seconds * rate))
    return path


class LandLockedAudioTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="land-locked-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "项目 空格"
        self.project.mkdir()
        self.speaker, self.project_id = "speaker1", "project1"
        write_json(self.project / "project.json", {"schema_version": 1, "layout_version": 1,
            "project_id": self.project_id, "category": "land", "name": "纯文件测试", "language": "zh",
            "speakers": [{"id": self.speaker, "name": "fixture"}]})
        self.store = land.ensure_land_store(self.project, self.project_id)
        self.first, self.second = self.store["order"][:2]
        self.silent = wav(self.root / "explicit .1s.wav")
        self.audible = wav(self.root / "nonzero.wav", seconds=.2, value=1000)
        self.ffmpeg = self.root / "fixture-component.exe"
        self.ffmpeg.write_bytes(b"identity-only fixture; never executed")
        self.settings = processing_settings({})

    def register(self, kind, source=None, key=None, metadata=None):
        self.store = land.register_land_source(self.project, key or self.first, source or self.silent,
            kind, self.speaker, self.store["revision"], metadata=metadata)
        return land.land_audio_item(self.store["items"][key or self.first])

    def test_export_cannot_replace_the_external_original_even_after_conflict_confirmation(self):
        from voicepack_backend.audio_export import export_audio_items
        destination = self.root / "外部音频也是导出目录"
        destination.mkdir()
        original = wav(destination / self.store["items"][self.first]["filename"], seconds=.2, value=1000)
        original_sha = file_hash(original)
        self.settings.update(loudness_enabled=False)
        ExportSettingsStore(self.project).save(self.settings, 0)
        item, track = self.donor(original)
        for direct in (False, True):
            with self.subTest(direct=direct), self.no_dsp():
                result = export_audio_items([item], destination, project_path=self.project,
                    project_id=self.project_id, speaker_id=self.speaker, task_id=item["task_id"],
                    settings=self.settings, ffmpeg_path=self.ffmpeg, track_records={item["item_id"]: track},
                    direct_track_export=direct, replace_existing=True, expected_targets={str(original): original_sha})
                self.assertEqual(result["stats"]["exported"], 0)
                self.assertIn("原始参考音频", result["failures"][0]["error"])
                self.assertEqual(file_hash(original), original_sha)

    def no_dsp(self):
        stack = ExitStack()
        for name in ("voicepack_backend.audio_processing.process_audio",
                     "voicepack_backend.manual_audio_processing.process_manual_audio",
                     "voicepack_backend.manual_audio_processing._scan"):
            stack.enter_context(patch(name, side_effect=AssertionError("unexpected DSP or measurement")))
        return stack

    def donor(self, source=None):
        """Fixture for the existing loudness-disabled ready-record contract.

        Real files, source registry, reserve/register/seal are used; no fabricated
        finite loudness or FFmpeg result. This only supplies a prior locked sound.
        """
        item = self.register("external", source or self.audible)
        info = pcm16_info(item["audio_path"])
        settings = processing_settings(dict(self.settings, loudness_enabled=False))
        token = uuid.uuid4().hex
        cache = processing_path(self.project, "cache") / token / "audio.wav"
        cache.parent.mkdir(parents=True)
        cache.write_bytes(Path(item["audio_path"]).read_bytes())
        now = utc_now()
        record = dict(copy.deepcopy(item), project_path=str(self.project), preview=True,
            source_path=item["audio_path"], source_sha256=item["sha256"], source_item=copy.deepcopy(item),
            audio_path=str(cache), export_sha256=item["sha256"], export_id=token, export_key=item_export_key(item),
            settings=settings, settings_hash=settings_hash(settings), settings_sha256=settings_hash(settings),
            processing_identity=processing_identity(), component=component_identity(self.ffmpeg),
            measurement={"accepted": True, "specification": tracks._spec(info), "integrated_lufs": None,
                "integrated_loudness_status": "disabled", "target_met": None, "true_peak_dbtp": None},
            ready_status="ready", preparation_id=uuid.uuid4().hex, preparation_submission_id=token,
            created_at=now, prepared_at=now, sample_rate=info["sample_rate"], channels=info["channels"], sample_width=2)
        preparation._reserve(self.project, [item], settings, self.speaker, item["task_id"], token)
        preparation._register(self.project, record, item, token, settings)
        return item, tracks.seal_prepared_track(self.project, item, record)

    def test_explicit_registered_silence_becomes_exact_locked_track_without_dsp(self):
        item = self.register("silence")
        source_bytes = Path(item["audio_path"]).read_bytes()
        with self.no_dsp():
            track = land_audio.adopt_locked_land_source(self.project, item, self.settings, self.ffmpeg)
            self.assertEqual(tracks.validate_track_record(self.project, track, item), track)
        self.assertTrue(track["intentional_silence"])
        self.assertEqual(track["base_specification"]["frames"], 800)
        self.assertEqual(track["duration"], .1)
        self.assertEqual(Path(track["base_audio_path"]).read_bytes(), source_bytes)
        self.assertEqual(track["base_sha256"], item["sha256"])
        self.assertIsNone(track["measurement"]["integrated_lufs"])
        self.assertIsNone(track["measurement"]["true_peak_dbtp"])
        self.assertFalse(track["measurement"]["sound_processing_applied"])
        self.assertFalse(track["manual_adjustment"])

    def test_confirmed_copy_preserves_origin_and_uses_its_frozen_settings(self):
        donor_item, donor_track = self.donor()
        item = self.register("copy", Path(donor_track["audio_path"]), self.second,
            {"source_item": donor_item, "source_track": donor_track})
        with self.no_dsp():
            track = land_audio.adopt_locked_land_source(self.project, item, self.settings, self.ffmpeg)
        origin = track["land_locked_source"]["copy_origin"]
        self.assertEqual(origin["track_id"], donor_track["track_id"])
        self.assertEqual(origin["processing_settings"], donor_track["settings"])
        self.assertEqual(origin["measurement"], donor_track["measurement"])
        self.assertEqual(origin["component"], donor_track["component"])
        self.assertEqual(origin["manual_confirmation"], donor_track.get("manual_confirmation"))
        self.assertIsNone(track["manual_confirmation"])
        self.assertEqual(track["settings"], donor_track["settings"])
        self.assertFalse(track["settings"]["loudness_enabled"])
        self.assertEqual(Path(track["base_audio_path"]).read_bytes(), Path(donor_track["audio_path"]).read_bytes())
        self.assertEqual(track["measurement"]["integrated_loudness_status"], "not_remeasured_copy")

    def test_copy_of_confirmed_intentional_silence_retains_explicit_proof(self):
        donor_item = self.register("silence")
        donor_track = land_audio.adopt_locked_land_source(self.project, donor_item, self.settings, self.ffmpeg)
        item = self.register("copy", Path(donor_track["audio_path"]), self.second,
            {"source_item": donor_item, "source_track": donor_track})
        with self.no_dsp():
            copied = land_audio.adopt_locked_land_source(self.project, item, self.settings, self.ffmpeg)
        self.assertTrue(copied["intentional_silence"])
        self.assertTrue(copied["land_locked_source"]["copy_origin"]["intentional_silence"])
        self.assertEqual(file_hash(copied["base_audio_path"]), donor_track["base_sha256"])

    def test_repeat_uses_same_base_and_settings_changes_do_not_reprocess(self):
        item = self.register("silence")
        first = land_audio.adopt_locked_land_source(self.project, item, self.settings, self.ffmpeg)
        with self.no_dsp(), patch("voicepack_backend.audio_preparation._reserve", side_effect=AssertionError("duplicate preparation")):
            again = land_audio.adopt_locked_land_source(self.project, item, dict(self.settings, target_lufs=-20.), self.ffmpeg)
        self.assertEqual(again["base_id"], first["base_id"])
        self.assertEqual(len(tracks.read_track_records(self.project)["bases"]), 1)

    def test_external_audio_cannot_use_bypass_and_silence_requires_registration(self):
        item = self.register("external", self.audible)
        with self.no_dsp(), self.assertRaisesRegex(ValueError, "外部音频"):
            land_audio.adopt_locked_land_source(self.project, item, self.settings, self.ffmpeg)
        forged = dict(item, source_kind="silence", intentional_silence=True)
        with self.assertRaisesRegex(ValueError, "来源清单.*归属不一致"):
            land_audio.adopt_locked_land_source(self.project, forged, self.settings, self.ffmpeg)
        self.assertEqual(preparation.read_prepared_records(self.project)["records"], {})
        self.assertEqual(tracks.read_track_records(self.project)["records"], {})

    def test_pre_cancel_writes_no_preparation_and_preserves_source(self):
        item = self.register("silence")
        before = Path(item["audio_path"]).read_bytes()
        with self.assertRaises(AudioExportCancelled):
            land_audio.adopt_locked_land_source(self.project, item, self.settings, self.ffmpeg, lambda: True)
        self.assertEqual(preparation.read_prepared_records(self.project)["requests"], {})
        self.assertEqual(Path(item["audio_path"]).read_bytes(), before)

    def test_stale_source_and_tampered_prepared_identity_are_rejected(self):
        item = self.register("silence")
        track = land_audio.adopt_locked_land_source(self.project, item, self.settings, self.ffmpeg)
        prepared = preparation.get_prepared_record(self.project, item)
        forged = copy.deepcopy(prepared)
        forged["intentional_silence"] = False
        with self.assertRaisesRegex(ValueError, "身份不一致"):
            land_audio.validate_locked_prepared(self.project, forged, item, self.settings, self.ffmpeg)
        self.register("silence")
        with self.assertRaisesRegex(ValueError, "当前音频|来源清单"):
            land_audio.validate_locked_prepared(self.project, prepared, item, self.settings, self.ffmpeg)
        self.assertTrue(Path(track["base_audio_path"]).is_file())

    def test_cache_or_component_changes_fail_without_reprocessing(self):
        item = self.register("silence")
        track = land_audio.adopt_locked_land_source(self.project, item, self.settings, self.ffmpeg)
        prepared = preparation.get_prepared_record(self.project, item)
        self.ffmpeg.write_bytes(b"different fixture component")
        with self.no_dsp(), self.assertRaisesRegex(ValueError, "组件身份"):
            land_audio.validate_locked_prepared(self.project, prepared, item, self.settings, self.ffmpeg)
        self.ffmpeg.write_bytes(b"identity-only fixture; never executed")
        Path(prepared["audio_path"]).write_bytes(b"corrupt disposable cache")
        with self.no_dsp(), self.assertRaisesRegex(ValueError, "准备文件"):
            land_audio.validate_locked_prepared(self.project, prepared, item, self.settings, self.ffmpeg)
        self.assertEqual(file_hash(track["base_audio_path"]), track["base_sha256"])

    def test_silence_copy_undo_and_crop_remain_sample_exact_without_dsp(self):
        item = self.register("silence")
        with self.no_dsp():
            track = land_audio.adopt_locked_land_source(self.project, item, self.settings, self.ffmpeg)
            clipped = tracks.commit_track_edit(self.project, item, track, "keep", (100, 300))
            self.assertEqual(clipped["clip_specification"]["frames"], 200)
            restored = tracks.commit_track_edit(self.project, item, clipped, "restore")
        self.assertEqual(restored["base_sha256"], track["base_sha256"])
        self.assertEqual(restored["audio_path"], track["base_audio_path"])


if __name__ == "__main__":
    unittest.main()
