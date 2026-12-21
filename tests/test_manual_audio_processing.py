"""Real FFmpeg checks on explicitly synthetic, non-speech isolated fixtures."""
import array
import json
import math
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import audio_processing
from voicepack_backend.audio_edits import keep_selection, new_edit_state, write_edit_wave
from voicepack_backend.audio_processing import (
    AudioProcessingFailure, DEFAULT_PROCESSING, pcm16_info, process_audio,
)
from voicepack_backend.manual_audio_processing import manual_identity, process_manual_audio
from voicepack_backend.storage import file_hash, read_json
from voicepack_backend.tool_paths import get_tool_paths


TEST_TEMP = Path(__file__).resolve().parents[1] / "verification/test_tmp"


def synthetic_wave(path, *, seconds=2., amplitude=8000, rate=48000, phase=0.):
    """A sine is a decode/gain fixture; it is not a real voice acceptance sample."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    values = array.array("h", (round(amplitude * math.sin(
        2 * math.pi * 440 * frame / rate + phase)) for frame in range(round(rate * seconds))))
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(values.tobytes())
    return path


class ManualAudioProcessingTests(unittest.TestCase):
    def setUp(self):
        TEST_TEMP.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix="manual processing 中文 ", dir=TEST_TEMP)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.ffmpeg = get_tool_paths().export_ffmpeg
        if not self.ffmpeg.is_file():
            self.skipTest("隔离导出 FFmpeg 尚未部署")
        self.source = synthetic_wave(self.root / "original synthetic non-speech.wav")
        self.original_sha = file_hash(self.source)
        self.settings = dict(DEFAULT_PROCESSING)

    def crop(self, seconds, *, name=None):
        frames = round(48000 * seconds)
        state = keep_selection(new_edit_state(self.source), 4800, 4800 + frames)
        result = write_edit_wave(self.source, state,
            self.root / (name or ("crop_%dms.wav" % round(seconds * 1000))))
        return Path(result["path"]), frames

    def manual(self, source=None, *, gain=0., limiter=False, work="manual", **kwargs):
        return process_manual_audio(source or self.source, self.root / work,
            self.settings, self.ffmpeg,
            manual_parameters={"gain_db": gain, "limiter_enabled": limiter}, **kwargs)

    def test_twenty_to_three_hundred_ms_valid_crops_are_remediable_unmeasurable(self):
        for seconds in (.020, .100, .300):
            with self.subTest(seconds=seconds):
                crop, frames = self.crop(seconds)
                source_sha = file_hash(crop)
                decoded = pcm16_info(crop)
                self.assertEqual(decoded["frames"], frames)
                self.assertTrue(math.isfinite(decoded["rms_dbfs"]))
                with self.assertRaises(AudioProcessingFailure) as caught:
                    process_audio(crop, self.root / ("automatic_%d" % frames),
                        self.settings, self.ffmpeg)
                self.assertEqual(caught.exception.category, "valid_unmeasurable_loudness")
                self.assertTrue(caught.exception.remediable)
                result = self.manual(crop, gain=3., work="manual_%d" % frames)
                measure = result["measurement"]
                self.assertEqual(measure["integrated_loudness_status"], "unmeasurable")
                self.assertIsNone(measure["integrated_lufs"])
                self.assertFalse(measure["target_met"])
                self.assertTrue(measure["accepted"])
                self.assertLessEqual(measure["true_peak_dbtp"], -1.)
                self.assertEqual(pcm16_info(result["path"])["frames"], frames)
                self.assertEqual(source_sha, file_hash(crop))
                json.dumps(result, allow_nan=False)
        self.assertEqual(self.original_sha, file_hash(self.source))

    def test_positive_and_negative_gain_are_applied_to_original_without_accumulation(self):
        before = pcm16_info(self.source)
        first = self.manual(gain=3., work="positive")
        second = self.manual(gain=-6., work="negative")
        for gain, result in ((3., first), (-6., second)):
            with self.subTest(gain=gain):
                after = pcm16_info(result["path"])
                self.assertAlmostEqual(after["rms_dbfs"] - before["rms_dbfs"], gain, delta=.02)
                self.assertEqual(after["frames"], before["frames"])
                self.assertEqual(after["sample_rate"], before["sample_rate"])
                self.assertEqual(after["channels"], before["channels"])
                self.assertLessEqual(result["measurement"]["true_peak_dbtp"], -1.)
                self.assertAlmostEqual(result["input_gain_db"], gain, places=4)
                self.assertEqual(result["requested_gain_db"], gain)
                self.assertNotIn("applied_gain_db", result)
        self.assertNotEqual(first["sha256"], second["sha256"])
        self.assertEqual(self.original_sha, file_hash(self.source))

    def test_peak_limiting_keeps_selected_gain_and_verifies_pcm16_final_file(self):
        crop, frames = self.crop(.300)
        source_sha = file_hash(crop)
        result = self.manual(crop, gain=18., limiter=True)
        self.assertTrue(result["peak_limiting_active"])
        self.assertTrue(result["limiter_enabled"])
        self.assertTrue(result["peak_protection_reason"])
        self.assertEqual(result["input_gain_db"], 18.)
        self.assertEqual(result["requested_gain_db"], 18.)
        self.assertNotIn("applied_gain_db", result)
        for candidate in result["measurement"]["candidates"]:
            self.assertIn("volume=18.0000000000dB", candidate["filters"])
            self.assertIn("aresample=192000:resampler=swr", candidate["filters"])
            self.assertIn("alimiter=", candidate["filters"])
            self.assertIn("level=false:latency=true:asc=false", candidate["filters"])
            self.assertEqual(candidate["input_gain_db"], 18.)
        self.assertLessEqual(result["measurement"]["true_peak_dbtp"], -1.)
        final = pcm16_info(result["path"])
        self.assertEqual((final["frames"], final["sample_rate"], final["channels"], final["sample_width"]),
                         (frames, 48000, 1, 2))
        self.assertEqual(file_hash(result["path"]), result["sha256"])
        self.assertEqual(source_sha, file_hash(crop))

    def test_no_limiter_rejects_unsafe_gain_without_silently_reducing_it(self):
        crop, _ = self.crop(.300)
        with self.assertRaises(AudioProcessingFailure) as caught:
            self.manual(crop, gain=18., limiter=False)
        self.assertEqual(caught.exception.category, "limiter_required")
        self.assertFalse(caught.exception.remediable)
        self.assertEqual(caught.exception.details["requested_gain_db"], 18.)
        self.assertGreater(caught.exception.details["predicted_true_peak_dbtp"], -1.)
        diagnostics = read_json(self.root / "manual/measurement.json")
        self.assertFalse(diagnostics["accepted"])
        self.assertFalse(diagnostics["limiter_enabled"])
        self.assertEqual(diagnostics["requested_gain_db"], 18.)
        self.assertEqual(diagnostics["candidates"], [])
        self.assertFalse((self.root / "manual/processed.wav").exists())

    def test_safe_zero_gain_is_not_reduced_to_satisfy_an_internal_margin(self):
        # Non-speech fixture mirrors the real clip's safe -1.18 dBTP peak.
        source = synthetic_wave(self.root / "safe peak short fixture.wav", seconds=.3423125,
                                amplitude=28600)
        before = pcm16_info(source)
        result = self.manual(source, gain=0., work="safe_zero")
        self.assertEqual(result["input_gain_db"], 0.)
        self.assertFalse(result["limiter_enabled"])
        self.assertEqual(result["measurement"]["internal_true_peak_margin_db"], 0.)
        self.assertIsNone(result["measurement"]["integrated_lufs"])
        self.assertLessEqual(result["measurement"]["true_peak_dbtp"], -1.)
        self.assertGreater(result["measurement"]["true_peak_dbtp"], -1.3)
        after = pcm16_info(result["path"])
        self.assertAlmostEqual(after["rms_dbfs"], before["rms_dbfs"], delta=.002)
        self.assertEqual(after["frames"], before["frames"])
        filters = result["measurement"]["candidates"][0]["filters"]
        self.assertIn("volume=0.0000000000dB", filters)
        self.assertNotIn("alimiter", filters)

    def test_three_point_four_db_is_real_pre_limiter_gain_with_no_negative_fallback(self):
        source = synthetic_wave(self.root / "near peak fixture.wav", seconds=.3423125,
                                amplitude=28600)
        result = self.manual(source, gain=3.4, limiter=True, work="selected_gain")
        self.assertEqual(result["input_gain_db"], 3.4)
        self.assertEqual(result["requested_gain_db"], 3.4)
        self.assertLessEqual(result["measurement"]["true_peak_dbtp"], -1.)
        command = read_json(self.root / "selected_gain/03_manual_01.command.json")["arguments"]
        filters = command[command.index("-af") + 1]
        self.assertIn("volume=3.4000000000dB:precision=double", filters)
        self.assertLess(filters.index("volume="), filters.index("alimiter="))
        self.assertNotIn("gain_cap_db", result["measurement"])
        self.assertLessEqual(len(result["measurement"]["candidates"]), 3)

    def test_limiter_retry_is_bounded_and_reuses_frozen_source_not_previous_output(self):
        # Simulate only a small final-TP measurement excess to exercise bounded
        # parameter repair; all rendering and decode checks still use FFmpeg.
        from voicepack_backend import manual_audio_processing as manual_module
        scan = manual_module._scan
        def changed_scan(*args, **kwargs):
            result = scan(*args, **kwargs)
            if str(args[2]).startswith("04_manual"):
                result["true_peak_dbtp"] = -.98
            return result
        with patch.object(manual_module, "_scan", side_effect=changed_scan):
            with self.assertRaises(AudioProcessingFailure):
                self.manual(gain=18., limiter=True, work="bounded")
        diagnostics = read_json(self.root / "bounded/measurement.json")
        self.assertEqual(len(diagnostics["candidates"]), 3)
        candidates = diagnostics["candidates"]
        self.assertEqual({item["input_path"] for item in candidates}, {str(self.root / "bounded/channels.wav")})
        self.assertEqual({item["input_gain_db"] for item in candidates}, {18.})
        self.assertEqual([round(item["internal_true_peak_margin_db"], 2) for item in candidates], [.3, .4, .5])

    def test_finite_loudness_outside_target_has_explicit_exception_status(self):
        result = self.manual(gain=-6.)
        measure = result["measurement"]
        self.assertEqual(measure["integrated_loudness_status"], "target_unmet")
        self.assertTrue(math.isfinite(measure["integrated_lufs"]))
        self.assertGreater(abs(measure["integrated_lufs"] - self.settings["target_lufs"]), .5)
        self.assertFalse(measure["target_met"])
        self.assertTrue(measure["accepted"])

    def test_safe_linear_gain_can_meet_the_normal_target(self):
        first = self.manual(gain=0., work="met_measure_source")
        gain = self.settings["target_lufs"] - first["measurement"]["integrated_lufs"]
        final = self.manual(gain=gain, work="met_final")
        self.assertTrue(final["measurement"]["target_met"])
        self.assertEqual(final["measurement"]["integrated_loudness_status"], "met")
        self.assertLessEqual(final["measurement"]["true_peak_dbtp"], -1.)
        self.assertEqual(self.original_sha, file_hash(self.source))

    def test_silence_and_corruption_are_nonremediable_in_both_processing_modes(self):
        silence = synthetic_wave(self.root / "silent.wav", seconds=.020, amplitude=0)
        damaged = self.root / "damaged.wav"
        damaged.write_bytes(b"RIFF invalid WAV synthetic test")
        truncated = self.root / "truncated.wav"
        truncated.write_bytes(self.source.read_bytes()[:-19])
        for source in (silence, damaged, truncated):
            source_sha = file_hash(source)
            for mode in ("automatic", "manual"):
                with self.subTest(source=source.name, mode=mode):
                    with self.assertRaises(AudioProcessingFailure) as caught:
                        if mode == "manual":
                            self.manual(source, gain=3., work=source.stem + "_manual")
                        else:
                            process_audio(source, self.root / (source.stem + "_auto"),
                                self.settings, self.ffmpeg)
                    self.assertFalse(caught.exception.remediable)
                    self.assertNotEqual(caught.exception.category, "valid_unmeasurable_loudness")
                    self.assertEqual(source_sha, file_hash(source))

    def test_default_automatic_processing_remains_strict(self):
        result = process_audio(self.source, self.root / "strict automatic",
            self.settings, self.ffmpeg)
        measure = result["measurement"]
        self.assertLessEqual(abs(measure["integrated_lufs"] + 10.), .5)
        self.assertLessEqual(measure["true_peak_dbtp"], -1.)
        self.assertEqual(self.original_sha, file_hash(self.source))
        with self.assertRaisesRegex(ValueError, "有限"):
            audio_processing._measurement('{"input_i":"-inf","input_tp":"-12",'
                '"input_lra":"0","input_thresh":"-70"}')

    def test_manual_policy_and_gain_are_frozen_and_diagnostics_are_saved(self):
        identity = manual_identity()
        identity["algorithm_id"] += "-stale"
        with self.assertRaisesRegex(ValueError, "重新"):
            self.manual(processing_policy=identity)
        for index, gain in enumerate((float("nan"), float("inf"), -18.01, 18.01)):
            with self.subTest(gain=gain), self.assertRaises(ValueError):
                self.manual(gain=gain, work="invalid_gain_%d" % index)
        result = self.manual(gain=-3., work="diagnostics")
        diagnostics = read_json(self.root / "diagnostics/measurement.json")
        self.assertEqual(diagnostics["processing_identity"], manual_identity())
        self.assertEqual(diagnostics["integrated_loudness_status"],
                         result["measurement"]["integrated_loudness_status"])


if __name__ == "__main__":
    unittest.main()
