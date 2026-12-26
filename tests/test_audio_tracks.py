"""Immutable sound tracks, exact PCM edits, and guarded format delivery.

These are synthetic WAV fixtures and real isolated FFmpeg format/scan checks;
they do not claim recorded-speech or hardware acceptance.
"""
import copy
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from tests import test_audio_export_processing as fixtures
from tests.test_audio_preparation import measured_peak
from voicepack_backend import audio_tracks as tracks
from voicepack_backend.audio_export import export_record_is_current, get_export_record
from voicepack_backend.audio_preparation import prepare_audio_items, get_prepared_record
from voicepack_backend.audio_processing import pcm16_info
from voicepack_backend.export_settings import ExportSettingsStore
from voicepack_backend.storage import file_hash, read_json, write_json


def pcm(path):
    with wave.open(str(path), "rb") as handle:
        return handle.readframes(handle.getnframes())


class ImmutableAudioTrackTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.AudioConfiguredExportTests(methodName="runTest")
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.project, self.ffmpeg = self.case.project, self.case.ffmpeg
        self.settings = copy.deepcopy(self.case.settings)
        # The fixture requests source rate. A project without saved settings
        # would prepare a 48 kHz delivery for this 32 kHz clip instead.
        self.preferences = ExportSettingsStore(self.project)
        self.revision = self.preferences.save(self.settings, 0)
        self.item = copy.deepcopy(self.case.items[0])
        result = prepare_audio_items([self.item], project_path=self.project, project_id="p1",
            speaker_id="speaker1", task_id="task1", settings=self.settings, ffmpeg_path=self.ffmpeg)
        self.assertEqual(result["stats"]["ready"], 1, result["failures"])
        self.track = tracks.get_track(self.project, self.item, verify_file=True)
        if self.track is None:
            self.track = tracks.seal_prepared_track(self.project, self.item, get_prepared_record(self.project, self.item))
        self.base_sha = file_hash(self.track["base_audio_path"])
        self.raw_sha = file_hash(self.item["audio_path"])

    def publish(self, track=None, settings=None, **kwargs):
        return tracks.publish_track_items([self.item], self.case.destination,
            project_path=self.project, project_id="p1", speaker_id="speaker1", task_id="task1",
            settings=settings or self.settings, ffmpeg_path=self.ffmpeg,
            track_records=[track or tracks.get_track(self.project, self.item)], **kwargs)

    def test_base_is_exact_and_live_settings_algorithm_or_cache_changes_do_not_invalidate(self):
        prepared = get_prepared_record(self.project, self.item)
        self.assertEqual(self.base_sha, prepared["export_sha256"])
        self.assertEqual(Path(self.track["base_audio_path"]).read_bytes(), Path(prepared["audio_path"]).read_bytes())
        self.preferences.save(dict(self.settings,
            target_lufs=-20., sample_rate=16000, channels=2), self.revision)
        Path(prepared["audio_path"]).write_bytes(b"corrupted expendable cache")
        with patch("voicepack_backend.audio_processing.processing_identity", return_value={"algorithm_id": "future"}), \
                patch("voicepack_backend.audio_processing.component_identity", side_effect=AssertionError("component comparison")):
            reopened = tracks.get_track(self.project, self.item, verify_file=True)
            self.assertEqual(reopened, self.track)
            self.assertEqual(tracks.validate_track_record(self.project, reopened, self.item), reopened)
        self.assertEqual(file_hash(self.item["audio_path"]), self.raw_sha)

    def test_crop_remove_undo_restore_are_sample_exact_and_never_process_sound(self):
        base = pcm(self.track["base_audio_path"])
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("DSP")), \
                patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("manual DSP")):
            kept = tracks.commit_track_edit(self.project, self.item, self.track, "keep", (100, 2100))
            self.assertEqual(pcm(kept["audio_path"]), base[200:4200])
            removed = tracks.commit_track_edit(self.project, self.item, kept, "remove", (200, 400))
            self.assertEqual(pcm(removed["audio_path"]), base[200:600] + base[1000:4200])
            undone = tracks.commit_track_edit(self.project, self.item, removed, "undo")
            self.assertEqual(pcm(undone["audio_path"]), pcm(kept["audio_path"]))
            restored = tracks.commit_track_edit(self.project, self.item, undone, "restore")
            self.assertEqual(file_hash(restored["audio_path"]), self.base_sha)
            self.assertEqual(restored["audio_path"], self.track["base_audio_path"])
            back = tracks.commit_track_edit(self.project, self.item, restored, "undo")
            self.assertEqual(pcm(back["audio_path"]), pcm(kept["audio_path"]))
        self.assertEqual(file_hash(self.track["base_audio_path"]), self.base_sha)
        self.assertEqual(file_hash(self.item["audio_path"]), self.raw_sha)
        self.assertEqual(len(tracks.read_track_records(self.project)["bases"]), 1)

    def test_old_edit_snapshot_and_changed_generation_are_rejected(self):
        current = tracks.commit_track_edit(self.project, self.item, self.track, "keep", (100, 2100))
        with self.assertRaisesRegex(ValueError, "新的底稿或裁剪"):
            tracks.commit_track_edit(self.project, self.item, self.track, "remove", (100, 200))
        self.assertEqual(tracks.get_track(self.project, self.item), current)
        changed = dict(self.item, audio_id="new-generation", text_revision=4)
        self.assertIsNone(tracks.get_track(self.project, changed))
        self.assertFalse(tracks.track_record_is_current(current, changed))
        self.assertEqual(self.publish(track=self.track)["stats"]["exported"], 0)

    def test_same_spec_delivery_copies_short_crop_without_remeasurement(self):
        current = tracks.commit_track_edit(self.project, self.item, self.track, "keep", (100, 2100))
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("DSP")), \
                patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("manual DSP")), \
                patch("subprocess.Popen", side_effect=AssertionError("unexpected scan")):
            result = self.publish(current)
        self.assertEqual(result["stats"]["exported"], 1, result["failures"])
        output = result["items"][0]
        self.assertEqual(file_hash(output["audio_path"]), current["export_sha256"])
        self.assertTrue(output["reused_clip_bytes"])
        self.assertEqual(output["measurement"], {})
        self.assertEqual(output["clip_specification"]["frames"], 2000)
        changed_sound = dict(self.settings, target_lufs=-25., max_true_peak_dbtp=-9., loudness_enabled=True)
        self.assertTrue(export_record_is_current(output, self.item, changed_sound, verify_file=True))
        self.assertFalse(export_record_is_current(output, self.item, dict(changed_sound, channels=2)))
        tracks.commit_track_edit(self.project, self.item, current, "restore")
        self.assertFalse(export_record_is_current(output, self.item, self.settings))

    def test_real_format_conversion_changes_layout_only_and_backup_reuses_transaction(self):
        delivery = dict(self.settings, sample_rate=22050, channels=2, target_lufs=-25.)
        self.preferences.save(delivery, self.revision)
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("DSP")), \
                patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("manual DSP")):
            stale = self.publish(settings=delivery)
            self.assertEqual(stale["stats"]["exported"], 0)
            self.assertIn("最新在轨 WAV 尚未就绪", stale["failures"][0]["error"])
            self.assertIsNone(get_export_record(self.project, self.item))
            prepared = tracks.ensure_track_delivery(self.project, self.item, self.track, delivery, self.ffmpeg)
            self.assertTrue(tracks.delivery_ready(prepared, delivery))
            result = self.publish(settings=delivery)
            self.assertEqual(result["stats"]["exported"], 1, result["failures"])
            first = result["items"][0]
            self.assertEqual(file_hash(first["audio_path"]), file_hash(prepared["delivery_path"]))
            info = pcm16_info(first["audio_path"])
            self.assertEqual((info["sample_rate"], info["channels"], info["sample_width"]), (22050, 2, 2))
            repeated = self.publish(settings=delivery, replace_existing=True,
                expected_targets={first["audio_path"]: first["export_sha256"]})
        self.assertEqual(repeated["stats"]["exported"], 1, repeated["failures"])
        self.assertEqual(file_hash(repeated["items"][0]["backup_path"]), first["export_sha256"])
        self.assertEqual(file_hash(self.track["base_audio_path"]), self.base_sha)
        self.assertEqual(file_hash(self.item["audio_path"]), self.raw_sha)

    def test_intake_peak_ceiling_does_not_limit_explicit_track_gain_at_delivery(self):
        self.item = self.case.items[1]
        self.settings.update(loudness_enabled=True, max_true_peak_dbtp=-9.)
        self.preferences.save(self.settings, self.revision)
        prepared = prepare_audio_items([self.item], project_path=self.project, project_id="p1",
            speaker_id="speaker1", task_id="task1", settings=self.settings, ffmpeg_path=self.ffmpeg)
        self.assertEqual(prepared["stats"]["ready"], 1, prepared["failures"])
        ready = prepared["items"][0]
        peak = measured_peak(self.ffmpeg, ready["audio_path"])
        self.assertEqual(peak, ready["measurement"]["true_peak_dbtp"])
        self.assertLessEqual(peak, -9.)
        gained = tracks.set_track_gain(self.project, self.item, ready["base_id"], 6.,
            expected_edit_revision=ready["edit_revision"], return_record=True)
        self.assertEqual(gained["delivery_specification"]["gain_db"], 6.)
        cached = Path(gained["delivery_path"]).read_bytes()
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected processing or scan")):
            result = self.publish(gained)
        self.assertEqual(result["stats"]["exported"], 1, result["failures"])
        output = result["items"][0]
        self.assertEqual(Path(output["audio_path"]).read_bytes(), cached)
        self.assertEqual(output["measurement"], {})
        self.assertEqual(output["settings"]["max_true_peak_dbtp"], -9.)
        final_peak = measured_peak(self.ffmpeg, output["audio_path"])
        self.assertGreater(final_peak, -9.)
        self.assertAlmostEqual(final_peak - peak, 6., delta=.03)
        self.assertEqual(file_hash(ready["base_audio_path"]), ready["base_sha256"])
        self.assertEqual(get_export_record(self.project, self.item), output)

    def test_registration_failure_rolls_back_the_previous_public_file(self):
        first = self.publish()["items"][0]
        prior = Path(first["audio_path"]).read_bytes()
        current = tracks.commit_track_edit(self.project, self.item, self.track, "keep", (100, 2100))
        with patch("voicepack_backend.audio_export._register_export", side_effect=OSError("registry failure")):
            result = self.publish(current, replace_existing=True,
                expected_targets={first["audio_path"]: first["export_sha256"]})
        self.assertEqual(result["stats"]["exported"], 0)
        self.assertIn("registry failure", result["failures"][0]["error"])
        self.assertEqual(Path(first["audio_path"]).read_bytes(), prior)
        self.assertEqual(get_export_record(self.project, self.item), first)

    def test_tracks_cannot_be_used_as_generated_owner_or_export_destination(self):
        spoofed = dict(self.item, audio_path=self.track["audio_path"], sha256=self.track["export_sha256"])
        with self.assertRaises(ValueError):
            tracks.validate_track_record(self.project, self.track, spoofed)
        from voicepack_backend.audio_export import export_audio_items
        with self.assertRaisesRegex(ValueError, "不能导出"):
            export_audio_items([self.item], Path(self.track["base_audio_path"]).parent,
                project_path=self.project, project_id="p1", speaker_id="speaker1", task_id="task1",
                settings=self.settings, ffmpeg_path=self.ffmpeg, track_records={self.item["item_id"]: self.track})

    def test_new_generation_with_identical_raw_bytes_runs_new_preparation_and_preserves_old_base(self):
        new_path = self.project / "speakers/speaker1/audio/generated/task2/item1.wav"
        new_path.parent.mkdir(parents=True)
        new_path.write_bytes(Path(self.item["audio_path"]).read_bytes())
        new_item = dict(self.item, task_id="task2", audio_path=str(new_path))
        write_json(self.project / "speakers/speaker1/tasks/task2/state.json", {
            "task_id": "task2", "status": "succeeded", "request": {"project_id": "p1",
                "project_path": str(self.project), "speaker_id": "speaker1", "task_id": "task2"},
            "result_data": {"items": [new_item]}})
        from voicepack_backend.audio_processing import process_audio
        with patch("voicepack_backend.audio_processing.process_audio", wraps=process_audio) as processor:
            result = prepare_audio_items([new_item], project_path=self.project, project_id="p1",
                speaker_id="speaker1", task_id="task2", settings=self.settings, ffmpeg_path=self.ffmpeg)
        self.assertEqual(result["stats"]["ready"], 1, result["failures"])
        self.assertEqual(processor.call_count, 1)
        fresh = result["items"][0]
        self.assertEqual(fresh["source_sha256"], self.track["source_sha256"])
        self.assertNotEqual(fresh["base_id"], self.track["base_id"])
        self.assertEqual(fresh["edit_revision"], 0)
        self.assertEqual(file_hash(self.track["base_audio_path"]), self.base_sha)
        self.assertEqual(len(tracks.read_track_records(self.project)["bases"]), 2)

    def test_malformed_locked_edit_state_cannot_trigger_legacy_resealing(self):
        store = tracks.read_track_records(self.project)
        key = self.track["export_key"]
        store["records"][key]["edit_state"]["segments"] = []
        write_json(self.project / "audio_tracks.json", store)
        self.assertIsNone(tracks.get_track(self.project, self.item))
        self.assertIsNotNone(tracks.get_locked_track_record(self.project, self.item))
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("DSP")), \
                self.assertRaises(ValueError):
            tracks.seal_prepared_track(self.project, self.item, get_prepared_record(self.project, self.item))
        self.assertEqual(len(tracks.read_track_records(self.project)["bases"]), 1)
        self.assertEqual(file_hash(self.track["base_audio_path"]), self.base_sha)


if __name__ == "__main__":
    unittest.main()
