"""Manual publication guards with real FFmpeg and synthetic non-speech WAVs."""
import array
import json
import math
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from voicepack_backend import audio_processing, manual_audio_processing
from voicepack_backend.audio_edits import keep_selection, new_edit_state, write_edit_wave
from voicepack_backend.audio_export import (
    build_manual_confirmation, export_audio_items, export_record_is_current,
    get_export_record, read_export_records, read_manual_failures,
)
from voicepack_backend.audio_processing import AudioProcessingFailure, DEFAULT_PROCESSING, pcm16_info
from voicepack_backend.manual_audio_processing import manual_identity
from voicepack_backend.storage import file_hash, object_hash, write_json
from voicepack_backend.tool_paths import get_tool_paths


TEST_TEMP = Path(__file__).resolve().parents[1] / "verification/test_tmp"


def synthetic_wave(path, *, phase=0.):
    """The synthetic sine fixture is not real recorded speech acceptance data."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    values = array.array("h", (round(8000 * math.sin(2 * math.pi * 440 * frame / 48000 + phase))
        for frame in range(96000)))
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(48000)
        audio.writeframes(values.tobytes())
    return path


class ManualExportTests(unittest.TestCase):
    def setUp(self):
        TEST_TEMP.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix="manual export 中文 ", dir=TEST_TEMP)
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name) / "project"
        self.speaker = self.project / "speakers/s1"
        self.destination = self.project / "exports/air/zh"
        self.ffmpeg = get_tool_paths().export_ffmpeg
        if not self.ffmpeg.is_file():
            self.skipTest("隔离导出 FFmpeg 尚未部署")
        self.settings = dict(DEFAULT_PROCESSING)
        self.state_path = self.speaker / "tasks/t1/state.json"
        self.originals = []
        self.items = []
        self.original_hashes = {}
        for index in (1, 2):
            original = synthetic_wave(self.speaker / ("audio/generated/t1/original%d.wav" % index), phase=index * .1)
            row = {"item_id": "item%d" % index, "speaker_id": "s1", "task_id": "t1",
                "status": "succeeded", "audio_path": str(original), "sha256": file_hash(original),
                "filename": "%04d.wav" % index, "language": "zh",
                "text": "明确标注的合成非语音手动导出测试夹具"}
            self.originals.append(row)
            self.original_hashes[str(original)] = file_hash(original)
            self.items.append(self.make_crop(row, 4800, "crop%d.wav" % index))
        write_json(self.state_path, {"task_id": "t1", "status": "succeeded",
            "request": {"project_id": "p1", "speaker_id": "s1", "project_path": str(self.project)},
            "result_data": {"items": self.originals}})
        self.generation_bytes = self.state_path.read_bytes()

    def make_crop(self, row, start, name):
        state = keep_selection(new_edit_state(row["audio_path"]), start, start + 14400)
        owner = {"project_id": "p1", "speaker_id": "s1", "task_id": "t1", "item_id": row["item_id"]}
        edited = write_edit_wave(row["audio_path"], state, self.speaker / "audio/generated/edited" / name, owner)
        return dict(row, audio_path=edited["path"], sha256=edited["sha256"],
            edit_manifest=edited["manifest_path"], edit_state=state,
            original_path=row["audio_path"], original_sha256=row["sha256"])

    def export(self, item=None, **kwargs):
        return export_audio_items([item or self.items[0]], self.destination,
            project_path=self.project, project_id="p1", speaker_id="s1", task_id="t1",
            settings=self.settings, ffmpeg_path=self.ffmpeg, **kwargs)

    def automatic_failure(self, item=None):
        item = item or self.items[0]
        result = self.export(item)
        self.assertEqual(result["stats"]["exported"], 0)
        self.assertEqual(result["stats"]["failed"], 1)
        candidates = [entry for entry in read_manual_failures(self.project)
            if entry.get("item", {}).get("item_id", entry.get("item_id")) == item["item_id"]]
        self.assertTrue(candidates, "自动失败必须进入可持久查询的补救记录")
        return candidates[-1]

    def preview(self, item=None, *, gain=0., failure=None):
        item = item or self.items[0]
        failure = failure or self.automatic_failure(item)
        result = self.export(item, preview=True, manual_parameters={"gain_db": gain},
            manual_failure_id=failure["failure_id"])
        self.assertEqual(result["stats"]["exported"], 1, result["failures"])
        return result["items"][0], failure

    def confirmed_arguments(self, preview, item=None, *, failure, exception=True):
        item = item or self.items[0]
        token = build_manual_confirmation(preview, item, exception_confirmed=True)
        if not exception:
            # Simulate bypassing the UI helper with a well-formed scope hash.
            # The backend must still require the user's exception decision.
            token["scope"]["exception_confirmed"] = False
            token["scope_hash"] = object_hash(token["scope"])
        return {"manual_parameters": {"gain_db": preview["measurement"]["requested_gain_db"]},
            "manual_confirmation": {item["item_id"]: token}, "manual_failure_id": failure["failure_id"]}

    def prior_target(self, item=None):
        item = item or self.items[0]
        target = synthetic_wave(self.destination / item["filename"], phase=1.5)
        return target, file_hash(target)

    def assert_generation_unchanged(self):
        self.assertEqual(self.generation_bytes, self.state_path.read_bytes())
        for path, digest in self.original_hashes.items():
            self.assertEqual(digest, file_hash(path))

    def test_automatic_failure_persists_without_changing_generation_or_publishing(self):
        failure = self.automatic_failure()
        self.assertEqual(failure["category"], "valid_unmeasurable_loudness")
        self.assertTrue(failure["remediable"])
        self.assertEqual(failure["status"], "pending")
        self.assertAlmostEqual(failure["source_duration"], .3, places=8)
        self.assertEqual(failure["failure_id"], read_manual_failures(self.project)[0]["failure_id"])
        self.assertFalse((self.destination / "0001.wav").exists())
        self.assertEqual(read_export_records(self.project)["records"], {})
        self.assert_generation_unchanged()

    def test_manual_mode_requires_an_existing_remediable_failure(self):
        with self.assertRaises(ValueError):
            self.export(preview=True, manual_parameters={"gain_db": 3.})
        self.assertEqual(read_export_records(self.project)["records"], {})

    def test_unmeasurable_loudness_needs_bound_preview_and_explicit_exception(self):
        preview, failure = self.preview(gain=3.)
        no_confirmation = self.export(manual_parameters={"gain_db": 3.}, manual_failure_id=failure["failure_id"])
        self.assertEqual(no_confirmation["stats"]["exported"], 0)
        with self.assertRaisesRegex(ValueError, "明确确认"):
            build_manual_confirmation(preview, self.items[0], exception_confirmed=False)
        arguments = self.confirmed_arguments(preview, failure=failure, exception=False)
        missing_exception = self.export(**arguments)
        self.assertEqual(missing_exception["stats"]["exported"], 0)
        self.assertFalse((self.destination / "0001.wav").exists())
        self.assertEqual(read_export_records(self.project)["records"], {})
        self.assert_generation_unchanged()

    def test_confirmation_cannot_authorize_another_item_or_changed_gain(self):
        preview, failure = self.preview(gain=0.)
        arguments = self.confirmed_arguments(preview, failure=failure)
        arguments["manual_parameters"]["gain_db"] = 3.
        wrong_gain = self.export(**arguments)
        self.assertEqual(wrong_gain["stats"]["exported"], 0)
        other_failure = self.automatic_failure(self.items[1])
        other_arguments = self.confirmed_arguments(preview, failure=other_failure)
        wrong_item = self.export(self.items[1], **other_arguments)
        self.assertEqual(wrong_item["stats"]["exported"], 0)
        self.assertFalse((self.destination / "0001.wav").exists())
        self.assertFalse((self.destination / "0002.wav").exists())

    def test_settings_or_new_crop_invalidate_confirmation_and_preserve_previous_target(self):
        preview, failure = self.preview(gain=0.)
        arguments = self.confirmed_arguments(preview, failure=failure)
        target, digest = self.prior_target()
        arguments.update(replace_existing=True, expected_targets={str(target): digest})
        self.settings["channels"] = 2
        with self.assertRaisesRegex(ValueError, "设置已改变"):
            self.export(**arguments)
        self.settings["channels"] = 1
        changed_item = self.make_crop(self.originals[0], 5000, "new crop.wav")
        changed_edit = self.export(changed_item, **arguments)
        self.assertEqual(changed_edit["stats"]["exported"], 0)
        self.assertEqual(digest, file_hash(target))
        self.assert_generation_unchanged()

    def test_changed_preview_file_cannot_publish_confirmed_audio(self):
        preview, failure = self.preview(gain=0.)
        arguments = self.confirmed_arguments(preview, failure=failure)
        target, digest = self.prior_target()
        synthetic_wave(preview["audio_path"], phase=1.25)
        result = self.export(**arguments, replace_existing=True, expected_targets={str(target): digest})
        self.assertEqual(result["stats"]["exported"], 0)
        self.assertEqual(digest, file_hash(target))
        self.assertIsNone(get_export_record(self.project, self.items[0]))

    def test_changed_component_identity_rejects_same_audio_and_preserves_target(self):
        """A stub changes only component identity; real audio bytes stay identical."""
        preview, failure = self.preview(gain=0.)
        arguments = self.confirmed_arguments(preview, failure=failure)
        target, digest = self.prior_target()
        changed_component = dict(audio_processing.component_identity(self.ffmpeg), sha256="0" * 64)
        with mock.patch.object(audio_processing, "component_identity", return_value=changed_component):
            result = self.export(**arguments, replace_existing=True, expected_targets={str(target): digest})
        self.assertEqual(result["stats"]["exported"], 0)
        self.assertEqual(digest, file_hash(target))
        self.assertIsNone(get_export_record(self.project, self.items[0]))
        self.assert_generation_unchanged()

    def test_project_settings_changed_after_manual_processing_reject_publication(self):
        preview, failure = self.preview(gain=0.)
        arguments = self.confirmed_arguments(preview, failure=failure)
        target, digest = self.prior_target()
        settings_path = self.project / "export_settings.json"
        write_json(settings_path, self.settings)
        original_processor = manual_audio_processing.process_manual_audio
        def processing_then_settings_change(*args, **kwargs):
            result = original_processor(*args, **kwargs)
            write_json(settings_path, dict(self.settings, channels=2))
            return result
        with mock.patch.object(manual_audio_processing, "process_manual_audio",
                side_effect=processing_then_settings_change):
            result = self.export(**arguments, replace_existing=True, expected_targets={str(target): digest})
        self.assertEqual(result["stats"]["exported"], 0)
        self.assertIn("设置", result["failures"][0]["error"])
        self.assertIn("已改变", result["failures"][0]["error"])
        self.assertEqual(digest, file_hash(target))
        self.assertIsNone(get_export_record(self.project, self.items[0]))
        self.assert_generation_unchanged()

    def test_cancelled_publication_preserves_old_file_and_failure(self):
        preview, failure = self.preview(gain=0.)
        arguments = self.confirmed_arguments(preview, failure=failure)
        target, digest = self.prior_target()
        flag = [False]
        def guard(item):
            flag[0] = True
            return True
        result = self.export(**arguments, cancelled=lambda: flag[0], publication_guard=guard,
            replace_existing=True, expected_targets={str(target): digest})
        self.assertTrue(result["cancelled"])
        self.assertEqual(result["stats"]["exported"], 0)
        self.assertEqual(digest, file_hash(target))
        self.assertIsNone(get_export_record(self.project, self.items[0]))
        self.assertTrue(read_manual_failures(self.project))
        self.assert_generation_unchanged()

    def test_cancellation_after_last_item_prevents_automatic_remedy_popup(self):
        flag = [False]
        def last_progress(*_):
            flag[0] = True
        result = self.export(cancelled=lambda: flag[0], progress=last_progress)
        self.assertTrue(result["cancelled"])
        self.assertEqual(len(result["failures"]), 1)
        self.assertEqual(result["stats"]["exported"], 0)
        self.assert_generation_unchanged()

    def test_manual_parameters_cannot_enter_legacy_export(self):
        with self.assertRaisesRegex(ValueError, "手动补救"):
            export_audio_items([self.items[0]], self.destination, project_path=self.project,
                project_id="project1", speaker_id="speaker1", task_id="task1",
                manual_parameters={"gain_db": 1.})
        self.assertFalse(self.destination.exists())

    def test_each_manual_gain_has_independent_cache_and_policy(self):
        failure = self.automatic_failure()
        first, _ = self.preview(gain=0., failure=failure)
        quieter, _ = self.preview(gain=-3., failure=failure)
        repeated, _ = self.preview(gain=0., failure=failure)
        self.assertNotEqual(first["cache_key"], quieter["cache_key"])
        self.assertNotEqual(first["export_sha256"], quieter["export_sha256"])
        self.assertTrue(repeated["cache_hit"])
        self.assertEqual(first["cache_key"], repeated["cache_key"])
        self.assertEqual(first["processing_identity"], manual_identity())
        self.assertEqual(first["measurement"]["integrated_loudness_status"], "unmeasurable")
        self.assertIsNone(first["measurement"]["integrated_lufs"])
        self.assertEqual(read_export_records(self.project)["records"], {})
        json.dumps(first, allow_nan=False)

    def test_finite_loudness_target_unmet_also_requires_explicit_exception(self):
        """The automatic eligibility is stubbed; both manual scans use FFmpeg."""
        item = self.originals[0]
        simulated = AudioProcessingFailure("模拟有限响度未达目标的资格记录", category="target_unmet")
        with mock.patch("voicepack_backend.audio_processing.process_audio", side_effect=simulated):
            failure = self.automatic_failure(item)
        preview, _ = self.preview(item, gain=-6., failure=failure)
        self.assertEqual(preview["measurement"]["integrated_loudness_status"], "target_unmet")
        self.assertTrue(math.isfinite(preview["measurement"]["integrated_lufs"]))
        with self.assertRaisesRegex(ValueError, "明确确认"):
            build_manual_confirmation(preview, item, exception_confirmed=False)
        arguments = self.confirmed_arguments(preview, item, failure=failure, exception=False)
        rejected = self.export(item, **arguments)
        self.assertEqual(rejected["stats"]["exported"], 0)
        self.assertFalse((self.destination / item["filename"]).exists())
        confirmed = self.export(item, **self.confirmed_arguments(preview, item, failure=failure))
        self.assertEqual(confirmed["stats"]["exported"], 1, confirmed["failures"])
        self.assert_generation_unchanged()

    def test_manual_target_met_needs_no_loudness_exception(self):
        """Eligibility is simulated; safe gain and final scans are real FFmpeg."""
        item = self.originals[0]
        simulated = AudioProcessingFailure("模拟自动处理未达标", category="target_unmet")
        with mock.patch("voicepack_backend.audio_processing.process_audio", side_effect=simulated):
            failure = self.automatic_failure(item)
        first, _ = self.preview(item, gain=0., failure=failure)
        gain = self.settings["target_lufs"] - first["measurement"]["integrated_lufs"]
        preview, _ = self.preview(item, gain=gain, failure=failure)
        self.assertTrue(preview["measurement"]["target_met"])
        confirmation = build_manual_confirmation(preview, failure["item"], exception_confirmed=False)
        result = self.export(item, manual_parameters={"gain_db": gain}, manual_failure_id=failure["failure_id"],
            manual_confirmation={item["item_id"]: confirmation})
        self.assertEqual(result["stats"]["exported"], 1, result["failures"])
        self.assertEqual(result["items"][0]["export_label"], "手动调整 · 响度达标")
        self.assertFalse(result["items"][0]["manual_confirmation"]["scope"]["exception_confirmed"])

    def test_final_true_peak_failure_preserves_old_target_and_registry(self):
        """Synthetic scanner veto tests publication safety, not scanner accuracy."""
        preview, failure = self.preview(gain=0.)
        arguments = self.confirmed_arguments(preview, failure=failure)
        target, digest = self.prior_target()
        original_run = manual_audio_processing._run
        def unsafe_final(binary, args, work, name, cancelled):
            actual = original_run(binary, args, work, name, cancelled)
            if name.startswith("04_manual_") and name.endswith("_verify"):
                return '{"input_i":"-inf","input_tp":"-0.99","input_lra":"0","input_thresh":"-70"}'
            if name.startswith("04_manual_") and name.endswith("_crosscheck"):
                return "Summary:\n  Integrated loudness:\n    I: -70.00 LUFS\n  True peak:\n    Peak: -0.99 dBFS\n"
            return actual
        with mock.patch.object(manual_audio_processing, "_run", side_effect=unsafe_final):
            result = self.export(**arguments, replace_existing=True, expected_targets={str(target): digest})
        self.assertEqual(result["stats"]["exported"], 0)
        self.assertIn("真峰值", result["failures"][0]["error"])
        self.assertEqual(digest, file_hash(target))
        self.assertIsNone(get_export_record(self.project, self.items[0]))
        self.assertTrue(read_manual_failures(self.project))
        self.assert_generation_unchanged()

    def test_manual_success_resolves_failure_and_retains_source_and_previous_file(self):
        preview, failure = self.preview(gain=3.)
        arguments = self.confirmed_arguments(preview, failure=failure)
        target, previous_sha = self.prior_target()
        result = self.export(**arguments, replace_existing=True, expected_targets={str(target): previous_sha})
        self.assertEqual(result["stats"]["exported"], 1, result["failures"])
        row = result["items"][0]
        self.assertEqual(row["measurement"]["integrated_loudness_status"], "unmeasurable")
        self.assertIsNone(row["measurement"]["integrated_lufs"])
        self.assertLessEqual(row["measurement"]["true_peak_dbtp"], -1.)
        self.assertEqual(pcm16_info(target)["frames"], 14400)
        self.assertEqual(file_hash(target), row["export_sha256"])
        self.assertEqual(file_hash(row["backup_path"]), previous_sha)
        self.assertTrue(export_record_is_current(row, self.items[0], self.settings, verify_file=True))
        self.assertEqual(read_manual_failures(self.project), [])
        all_failures = read_manual_failures(self.project, include_resolved=True)
        resolved = next(entry for entry in all_failures if entry["failure_id"] == failure["failure_id"])
        self.assertEqual(resolved["status"], "resolved")
        self.assertEqual(resolved["resolved_export_id"], row["export_id"])
        self.assert_generation_unchanged()


if __name__ == "__main__":
    unittest.main()
