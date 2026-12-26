"""Preparation/publication separation, with isolated synthetic audio fixtures."""
import array
import copy
import os
import subprocess
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from tests import test_manual_export as manual_fixtures
from voicepack_backend import audio_preparation as preparation
from voicepack_backend.audio_edits import keep_selection, new_edit_state, write_edit_wave
from voicepack_backend.audio_export import build_manual_confirmation, get_export_record, read_manual_failures
from voicepack_backend.audio_processing import DEFAULT_PROCESSING, _measurement
from voicepack_backend.export_settings import ExportSettingsStore
from voicepack_backend.storage import file_hash, read_json, write_json


def measured_peak(ffmpeg, path):
    """Independent test-only measurement after publication."""
    scan = subprocess.run([str(ffmpeg), "-nostdin", "-hide_banner", "-i", str(path),
        "-af", "loudnorm=print_format=json", "-f", "null", os.devnull],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return _measurement(scan.stderr.decode("utf-8", errors="replace"))["input_tp"]


class AudioPreparationTests(unittest.TestCase):
    def setUp(self):
        self.case = manual_fixtures.ManualExportTests(methodName="runTest")
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.project, self.ffmpeg = self.case.project, self.case.ffmpeg
        self.settings = dict(DEFAULT_PROCESSING)

    def prepare(self, items, **kwargs):
        return preparation.prepare_audio_items(items, project_path=self.project,
            project_id="p1", speaker_id="s1", task_id="t1", settings=self.settings,
            ffmpeg_path=self.ffmpeg, **kwargs)

    def publish(self, items, **kwargs):
        return preparation.publish_prepared_items(items, self.case.destination,
            project_path=self.project, project_id="p1", speaker_id="s1", task_id="t1",
            settings=self.settings, ffmpeg_path=self.ffmpeg, **kwargs)

    def register_fixture(self, item):
        item["sha256"] = file_hash(item["audio_path"])
        self.case.original_hashes[item["audio_path"]] = item["sha256"]
        state = read_json(self.case.state_path)
        state["result_data"]["items"] = self.case.originals
        write_json(self.case.state_path, state)
        self.case.generation_bytes = self.case.state_path.read_bytes()

    def manual_failure(self, *others):
        # Short tones now get a gate estimate. This one-second edit has a
        # measurable peak but too little total energy for integrated LUFS.
        original = self.case.originals[0]
        pcm = array.array("h", [0]) * 96000
        pcm[5300] = 200  # Inside both the source edit and the later 100:1000 crop.
        with wave.open(original["audio_path"], "wb") as handle:
            handle.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            handle.writeframes(pcm.tobytes())
        self.register_fixture(original)
        edit = keep_selection(new_edit_state(original["audio_path"]), 4800, 52800)
        owner = dict(project_id="p1", speaker_id="s1", task_id="t1", item_id=original["item_id"])
        edited = write_edit_wave(original["audio_path"], edit,
            self.case.speaker / "audio/generated/edited/pulse.wav", owner)
        item = dict(original, audio_path=edited["path"], sha256=edited["sha256"],
            edit_manifest=edited["manifest_path"], edit_state=edit,
            original_path=original["audio_path"], original_sha256=original["sha256"])
        result = self.prepare([item, *others])
        self.assertEqual(result["stats"]["failed"], 1, result["failures"])
        self.assertEqual(result["stats"]["ready"], len(others))
        self.assertEqual(result["failures"][0]["category"], "valid_unmeasurable_loudness")
        failure, = read_manual_failures(self.project)
        self.assertEqual(failure["failure_id"], result["failures"][0]["failure_id"])
        return item, failure

    def test_auto_prepare_is_ready_and_publish_copies_exact_bytes_without_dsp(self):
        item = self.case.originals[0]
        ready = self.prepare([item])["items"][0]
        self.assertEqual(ready["ready_status"], "ready")
        self.assertFalse(self.case.destination.exists())
        self.assertIsNone(get_export_record(self.project, item))
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("unexpected DSP")), \
                patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("unexpected DSP")):
            reused = self.prepare([item])["items"][0]
            self.assertTrue(reused["preparation_cache_hit"])
            exported = self.publish([item])
        self.assertEqual(exported["stats"]["exported"], 1, exported["failures"])
        record = exported["items"][0]
        self.assertTrue(record["reused_prepared_audio"])
        self.assertEqual(record["export_sha256"], ready["export_sha256"])
        self.assertEqual(file_hash(record["audio_path"]), ready["export_sha256"])
        self.assertTrue((self.project / "audio_preparations.json").is_file())
        self.case.assert_generation_unchanged()

    def test_short_tone_is_estimated_without_creating_a_manual_failure(self):
        item = self.case.items[0]
        result = self.prepare([item])
        self.assertEqual(result["stats"]["ready"], 1, result["failures"])
        ready = result["items"][0]
        self.assertEqual(ready["measurement"]["loudness_method"], "estimated")
        self.assertEqual(ready["clip_specification"]["frames"], 14400)
        self.assertEqual(read_manual_failures(self.project), [])
        self.case.assert_generation_unchanged()

    def test_manual_intake_is_confirmed_once_before_publish_and_survives_reopen(self):
        item, failure = self.manual_failure()
        self.assertEqual(failure["purpose"], "prepare")
        pending = preparation.read_prepared_records(self.project)["requests"]["free:s1:t1:item1"]
        self.assertEqual(pending["state"], "needs_manual")
        self.assertFalse(self.case.destination.exists())
        manual = self.prepare([item], manual_parameters={"gain_db": 3., "limiter_enabled": False},
            manual_failure_id=failure["failure_id"])["items"][0]
        self.assertEqual(manual["ready_status"], "confirmation_required")
        # Direct manual export still requires the exception. Adopting a
        # preview into a track requires just the explicit per-item decision.
        with self.assertRaisesRegex(ValueError, "确认"):
            build_manual_confirmation(manual, item)
        self.assertEqual(self.publish([item])["stats"]["exported"], 0)
        confirmed = preparation.confirm_prepared_item(self.project, item, prepared_id=manual["preparation_id"])
        self.assertFalse(confirmed["manual_confirmation"]["scope"]["exception_confirmed"])
        self.assertEqual(confirmed["ready_status"], "ready")
        reopened = preparation.get_prepared_record(self.project, item)
        self.assertEqual(reopened["manual_confirmation"], confirmed["manual_confirmation"])
        self.assertEqual(read_manual_failures(self.project, include_resolved=True)[0]["status"], "prepared")
        self.assertEqual(preparation.read_prepared_records(self.project)["requests"]["free:s1:t1:item1"]["state"], "ready")
        # Reopening/automatic ensure respects this already-confirmed manual
        # choice instead of rerunning automatic loudness and asking again.
        from voicepack_backend.audio_processing import processing_identity
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("unexpected DSP")), \
                patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("unexpected DSP")):
            ensured = self.prepare([item], processing_policy=processing_identity())["items"][0]
        self.assertTrue(ensured["preparation_cache_hit"])
        self.assertEqual(ensured["preparation_id"], confirmed["preparation_id"])
        with patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("unexpected DSP")):
            exported = self.publish([item])
        self.assertEqual(exported["stats"]["exported"], 1, exported["failures"])
        self.assertEqual(exported["items"][0]["export_sha256"], manual["export_sha256"])
        self.assertEqual(exported["items"][0]["export_label"], "手动调整 · 综合响度不可测")
        self.case.assert_generation_unchanged()

    def test_missing_ready_cache_never_silently_reprocesses(self):
        item = self.case.originals[0]
        ready = self.prepare([item])["items"][0]
        from pathlib import Path
        Path(ready["audio_path"]).unlink()
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("unexpected DSP")):
            result = self.publish([item])
        self.assertEqual(result["stats"]["exported"], 0)
        self.assertEqual(result["stats"]["failed"], 1)
        self.assertFalse((self.case.destination / item["filename"]).exists())

    def test_source_changes_invalidate_track_while_sound_preferences_preserve_it(self):
        item = self.case.originals[0]
        ready = self.prepare([item])["items"][0]
        changed = dict(item, text_revision="new-revision")
        from voicepack_backend.audio_tracks import track_record_is_current
        self.assertFalse(track_record_is_current(ready, changed))
        self.assertEqual(self.publish([changed])["stats"]["exported"], 0)
        write_json(self.project / "export_settings.json", {"settings": dict(self.settings, sample_rate=16000)})
        self.assertEqual(self.publish([item])["stats"]["exported"], 1)
        self.assertTrue(preparation.prepared_record_is_current(ready, item,
            dict(self.settings, target_lufs=-20.)))
        self.assertEqual(preparation.get_prepared_record(self.project, item)["preparation_id"], ready["preparation_id"])

    def test_cancel_and_failed_new_preparation_preserve_old_ready(self):
        item = self.case.originals[0]
        ready = self.prepare([item])["items"][0]
        cancelled = self.prepare([item], cancelled=lambda: True)
        self.assertTrue(cancelled["cancelled"])
        self.assertEqual(preparation.read_prepared_records(self.project)["requests"]["free:s1:t1:item1"]["state"], "pending")
        self.assertEqual(preparation.get_prepared_record(self.project, item)["preparation_id"], ready["preparation_id"])
        # A new request which fails before producing a valid record must not
        # erase the prior ready bytes or ready pointer.
        with patch("voicepack_backend.audio_preparation.export_audio_items", side_effect=ValueError("synthetic failure")):
            failure = self.prepare([dict(item, text_revision="changed")])
        self.assertEqual(failure["stats"]["failed"], 1)
        self.assertEqual(preparation.read_prepared_records(self.project)["requests"]["free:s1:t1:item1"]["state"], "error")
        self.assertEqual(preparation.get_prepared_record(self.project, item)["preparation_id"], ready["preparation_id"])

    def test_superseded_registration_does_not_overwrite_new_request(self):
        item = self.case.originals[0]
        ready = self.prepare([item])["items"][0]
        preparation._reserve(self.project, [item], self.settings, "s1", "t1", "newer")
        with self.assertRaisesRegex(ValueError, "较新的"):
            preparation._register(self.project, copy.deepcopy(ready), item, "older", self.settings)
        self.assertEqual(preparation.get_prepared_record(self.project, item)["preparation_id"], ready["preparation_id"])

    def test_matching_validated_checkpoint_bridges_delayed_task_state(self):
        item = self.case.originals[0]
        state = read_json(self.case.state_path)
        state["status"] = "running"
        state["request"].update(kind="inference", task_id="t1", gsv_version="v5turbo",
            parameters={"items": [dict(item_id=row["item_id"], index=index, text=row["text"])
                for index, row in enumerate(self.case.originals, 1)]})
        state["result_data"] = {"items": []}
        write_json(self.case.state_path, state)
        write_json(self.case.state_path.with_name("inference_checkpoint.json"), {
            "checkpoint": True, "checkpoint_protocol": 1, "project_id": "p1",
            "speaker_id": "s1", "task_id": "t1", "gsv_version": "v5turbo",
            "items": [dict(row, validated=True, index=index)
                for index, row in enumerate(self.case.originals, 1)]})
        result = self.prepare([item])
        self.assertEqual(result["stats"]["ready"], 1, result["failures"])

    def test_mixed_auto_manual_ready_batch_publishes_without_dsp_or_repeat_exception(self):
        normal = self.case.originals[1]
        item, failure = self.manual_failure(normal)
        manual = self.prepare([item], manual_parameters={"gain_db": 0., "limiter_enabled": False},
            manual_failure_id=failure["failure_id"])["items"][0]
        preparation.confirm_prepared_item(self.project, item,
            prepared_id=manual["preparation_id"])
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("unexpected DSP")), \
                patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("unexpected DSP")):
            result = self.publish([item, normal])
            self.assertEqual(result["stats"]["exported"], 2, result["failures"])
            target_hashes = {row["audio_path"]: row["export_sha256"] for row in result["items"]}
            repeated = self.publish([item, normal], replace_existing=True, expected_targets=target_hashes)
        self.assertEqual(repeated["stats"]["exported"], 2, repeated["failures"])
        self.assertTrue(all(row.get("backup_path") for row in repeated["items"]))
        self.assertEqual([row["export_sha256"] for row in result["items"]],
                         [row["export_sha256"] for row in repeated["items"]])

    def test_stale_frozen_policy_is_rejected_when_new_sound_processing_is_required(self):
        from voicepack_backend.audio_processing import processing_identity
        item = self.case.originals[0]
        stale = processing_identity()
        stale["algorithm_id"] = "obsolete-synthetic-test-policy"
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("unexpected DSP")):
            result = self.prepare([item], processing_policy=stale)
        self.assertEqual(result["stats"]["failed"], 1)
        self.assertIn("算法", result["failures"][0]["error"])

    def test_loudness_disabled_delivery_preserves_audio_above_inactive_peak_setting(self):
        self.settings.update(loudness_enabled=False, max_true_peak_dbtp=-9.)
        item = self.case.originals[0]
        from tests.test_manual_audio_processing import synthetic_wave
        synthetic_wave(item["audio_path"], amplitude=28600)
        self.register_fixture(item)
        ready = self.prepare([item])["items"][0]
        self.assertEqual(ready["ready_status"], "ready")
        self.assertGreater(ready["measurement"]["true_peak_dbtp"], -9.)
        self.assertEqual(ready["measurement"]["processing_mode"], "disabled")
        self.assertEqual(ready["measurement"]["applied_gain_db"], 0.)
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected processing or scan")):
            result = self.publish([item])
        self.assertEqual(result["stats"]["exported"], 1, result["failures"])
        output = result["items"][0]
        self.assertEqual(output["measurement"], {})
        self.assertEqual(file_hash(output["audio_path"]), file_hash(ready["delivery_path"]))
        self.assertEqual(measured_peak(self.ffmpeg, output["audio_path"]), ready["measurement"]["true_peak_dbtp"])
        self.case.assert_generation_unchanged()

    def test_reopen_marks_interrupted_preparing_as_pending_without_restarting(self):
        item = self.case.originals[0]
        preparation._reserve(self.project, [item], self.settings, "s1", "t1", "interrupted")
        reopened = preparation.read_prepared_records(self.project, recover_interrupted=True)
        self.assertEqual(reopened["requests"]["free:s1:t1:item1"]["state"], "pending")
        self.assertEqual(preparation.read_prepared_records(self.project)["requests"]["free:s1:t1:item1"]["state"], "preparing")
        self.assertFalse(self.case.destination.exists())

    def test_confirmed_manual_track_rejects_further_sound_changes_and_keeps_ready_bytes(self):
        item, failure = self.manual_failure()
        first = self.prepare([item], manual_parameters={"gain_db": 0., "limiter_enabled": False},
            manual_failure_id=failure["failure_id"])["items"][0]
        old_ready = preparation.confirm_prepared_item(self.project, item,
            prepared_id=first["preparation_id"], exception_confirmed=True)
        attempted = self.prepare([item], manual_parameters={"gain_db": -3., "limiter_enabled": False},
            manual_failure_id=failure["failure_id"])
        self.assertEqual(attempted["stats"]["failed"], 1)
        self.assertIn("重新生成", attempted["failures"][0]["error"])
        stored = preparation.get_prepared_record(self.project, item)
        self.assertEqual(stored["preparation_id"], old_ready["preparation_id"])
        self.assertEqual(stored["ready_status"], "ready")
        self.assertEqual(self.publish([item])["items"][0]["export_sha256"], old_ready["export_sha256"])

    def test_queued_publish_cannot_silently_pick_a_new_crop_revision(self):
        item, failure = self.manual_failure()
        initial = self.prepare([item], manual_parameters={"gain_db": 0., "limiter_enabled": False},
            manual_failure_id=failure["failure_id"])["items"][0]
        frozen = preparation.confirm_prepared_item(self.project, item,
            prepared_id=initial["preparation_id"], exception_confirmed=True)
        from voicepack_backend.audio_tracks import commit_track_edit
        commit_track_edit(self.project, item, frozen, "keep", (100, 1000))
        result = self.publish([item], prepared_records={item["item_id"]: frozen})
        self.assertEqual(result["stats"]["exported"], 0)
        self.assertEqual(result["stats"]["failed"], 1)
        self.assertFalse((self.case.destination / item["filename"]).exists())

    def test_auxiliary_remedy_save_failure_reports_warning_but_keeps_confirmed_ready(self):
        # Explicit I/O fault substitute: the actual primary index still writes
        # atomically, while only auxiliary remedy persistence is denied.
        item, failure = self.manual_failure()
        candidate = self.prepare([item], manual_parameters={"gain_db": 0., "limiter_enabled": False},
            manual_failure_id=failure["failure_id"])["items"][0]
        real_write = preparation.write_json
        def deny_auxiliary(path, value):
            if str(path).endswith("audio_export_remedies.json"):
                raise PermissionError("explicit synthetic auxiliary I/O failure")
            return real_write(path, value)
        with patch.object(preparation, "write_json", side_effect=deny_auxiliary):
            confirmed = preparation.confirm_prepared_item(self.project, item,
                prepared_id=candidate["preparation_id"], exception_confirmed=True)
        self.assertTrue(confirmed["warnings"])
        self.assertEqual(preparation.get_prepared_record(self.project, item)["ready_status"], "ready")
        raw = read_json(self.project / "audio_export_remedies.json")
        self.assertEqual(raw["entries"][failure["failure_id"]]["status"], "pending")
        self.assertEqual(read_manual_failures(self.project), [])
        # A different source/settings record must not be hidden as confirmed.
        raw["entries"][failure["failure_id"]]["settings"]["target_lufs"] = -12.
        write_json(self.project / "audio_export_remedies.json", raw)
        self.assertEqual(len(read_manual_failures(self.project)), 1)

    def test_cancel_during_confirmation_keeps_unconfirmed_manual_candidate(self):
        item, failure = self.manual_failure()
        candidate = self.prepare([item], manual_parameters={"gain_db": 0., "limiter_enabled": False},
            manual_failure_id=failure["failure_id"])["items"][0]
        checking = {"cancelled": False}
        validate = preparation.validate_prepared_record
        def cancelled_after_validation(*args, **kwargs):
            result = validate(*args, **kwargs)
            checking["cancelled"] = True
            return result
        with patch.object(preparation, "validate_prepared_record", side_effect=cancelled_after_validation), \
                self.assertRaises(preparation.AudioExportCancelled):
            preparation.confirm_prepared_item(self.project, item,
                prepared_id=candidate["preparation_id"], exception_confirmed=True,
                cancelled=lambda: checking["cancelled"])
        saved = preparation.read_prepared_records(self.project)
        self.assertEqual(saved["records"]["free:s1:t1:item1"]["preparation_id"], candidate["preparation_id"])
        self.assertEqual(saved["records"]["free:s1:t1:item1"]["ready_status"], "confirmation_required")
        self.assertEqual(saved["candidates"][candidate["preparation_id"]]["ready_status"], "confirmation_required")
        self.case.assert_generation_unchanged()

    def test_batch_missing_filenames_is_explicit_while_single_default_stays_compatible(self):
        rows = copy.deepcopy(self.case.originals)
        for row in rows:
            row.pop("filename", None)
        result = self.prepare(rows)
        self.assertEqual(result["stats"]["prepared"], 0)
        self.assertEqual(result["stats"]["failed"], len(rows))
        self.assertTrue(all("文件名" in failure["error"] for failure in result["failures"]))
        single = self.prepare([rows[0]])
        self.assertEqual(single["stats"]["ready"], 1, single["failures"])
        self.assertEqual(self.publish(rows)["stats"]["exported"], 0)
        exported = self.publish([rows[0]])
        self.assertEqual(exported["stats"]["exported"], 1, exported["failures"])
        self.assertEqual(exported["items"][0]["filename"], "0001.wav")
        self.case.assert_generation_unchanged()

    def test_pending_manual_generation_keeps_submitted_settings_when_preferences_change(self):
        item, failure = self.manual_failure()
        ExportSettingsStore(self.project).save(dict(self.settings,
            target_lufs=-20., sample_rate=16000, channels=2), 0)
        candidate = self.prepare([item], manual_parameters={"gain_db": 0., "limiter_enabled": False},
            manual_failure_id=failure["failure_id"])
        self.assertEqual(candidate["stats"]["prepared"], 1, candidate["failures"])
        confirmed = preparation.confirm_prepared_item(self.project, item,
            prepared_id=candidate["items"][0]["preparation_id"], exception_confirmed=True)
        self.assertEqual(confirmed["settings"], self.settings)
        self.assertEqual(confirmed["ready_status"], "ready")
        self.assertEqual(confirmed["channels"], 1)
        self.case.assert_generation_unchanged()

    def test_legacy_ready_missing_cache_fails_as_locked_without_running_either_processor(self):
        item = self.case.originals[0]
        sealed = self.prepare([item])["items"][0]
        previous = preparation.get_prepared_record(self.project, item)
        index_before = preparation.read_prepared_records(self.project)
        old_base = Path(sealed["base_audio_path"])
        old_base_bytes = old_base.read_bytes()
        # Only this isolated project is changed to simulate a pre-track project
        # whose disposable preparation cache has subsequently been removed.
        (self.project / "audio_tracks.json").unlink()
        Path(previous["audio_path"]).unlink()
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("unexpected DSP")) as automatic, \
                patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("unexpected manual DSP")) as manual:
            result = self.prepare([item])
        self.assertEqual(result["stats"]["prepared"], 0)
        self.assertEqual(result["stats"]["failed"], 1)
        self.assertTrue(result["failures"][0]["locked_track"])
        automatic.assert_not_called()
        manual.assert_not_called()
        after = preparation.read_prepared_records(self.project)
        self.assertEqual(after["records"], index_before["records"])
        self.assertEqual(after["candidates"], index_before["candidates"])
        self.assertEqual(preparation.get_prepared_record(self.project, item), previous)
        self.assertEqual(old_base.read_bytes(), old_base_bytes)
        self.assertFalse((self.project / "audio_tracks.json").exists())
        self.case.assert_generation_unchanged()

    def test_valid_legacy_ready_seals_original_bytes_after_future_preferences_change(self):
        item = self.case.originals[0]
        sealed = self.prepare([item])["items"][0]
        previous = preparation.get_prepared_record(self.project, item)
        ready_bytes = Path(previous["audio_path"]).read_bytes()
        old_base_bytes = Path(sealed["base_audio_path"]).read_bytes()
        (self.project / "audio_tracks.json").unlink()
        self.settings = dict(self.settings, target_lufs=-20., sample_rate=16000, channels=2)
        ExportSettingsStore(self.project).save(self.settings, 0)
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("unexpected DSP")) as automatic, \
                patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("unexpected manual DSP")) as manual:
            result = self.prepare([item])
        self.assertEqual(result["stats"]["ready"], 1, result["failures"])
        track = result["items"][0]
        automatic.assert_not_called()
        manual.assert_not_called()
        self.assertEqual(Path(track["base_audio_path"]).read_bytes(), ready_bytes)
        self.assertEqual(track["base_sha256"], previous["export_sha256"])
        self.assertEqual(track["settings"], previous["settings"])
        self.assertEqual(track["preparation_id"], previous["preparation_id"])
        self.assertEqual(track["edit_revision"], 0)
        self.assertEqual(track["channels"], previous["channels"])
        self.assertEqual(track["sample_rate"], previous["sample_rate"])
        self.assertNotEqual(track["base_id"], sealed["base_id"])
        self.assertEqual(Path(sealed["base_audio_path"]).read_bytes(), old_base_bytes)
        self.assertEqual(preparation.get_prepared_record(self.project, item), previous)
        self.case.assert_generation_unchanged()


if __name__ == "__main__":
    unittest.main()
