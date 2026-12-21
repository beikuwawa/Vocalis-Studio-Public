"""Bounded loudness repair: real FFmpeg speech and separate protection stubs.

Existing speech is reused from the isolated export acceptance directory. These
tests never synthesise speech, train a model, or publish into a voice package.
Controlled measurement stubs test failure/cancellation policy only; they are
not evidence of acoustic quality or actual loudness accuracy.
"""
import array
import copy
import json
import math
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from voicepack_backend import audio_processing as processing
from voicepack_backend.storage import file_hash, read_json
from voicepack_backend.tool_paths import get_tool_paths


ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "verification/export_acceptance_20261009/state.json"


def tone(path, seconds=1.4, amplitude=8000, rate=48000):
    """Explicitly synthetic specification/protection fixture."""
    samples = array.array("h", (round(amplitude * math.sin(2 * math.pi * 440 * n / rate))
                               for n in range(round(rate * seconds))))
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(samples.tobytes())
    return path


def raw_pcm(path):
    with wave.open(str(path), "rb") as audio:
        return audio.readframes(audio.getnframes())


def measurement_stub(lufs=-12.0, true_peak=-1.3):
    return json.dumps({"input_i": str(lufs), "input_tp": str(true_peak),
                       "input_lra": "0.0", "input_thresh": "-30.0",
                       "target_offset": "0.0", "normalization_type": "linear"})


def crosscheck_stub(lufs=-12.0, true_peak=-1.3):
    return ("Summary:\n  Integrated loudness:\n    I: %.2f LUFS\n"
            "  Loudness range:\n    LRA: 0.0 LU\n  True peak:\n"
            "    Peak: %.2f dBFS\n" % (lufs, true_peak))


class RepairProtectionTests(unittest.TestCase):
    """Real encoding plus controlled failed final measurements when stated."""

    def setUp(self):
        self.ffmpeg = get_tool_paths().export_ffmpeg
        if not self.ffmpeg.is_file():
            self.skipTest("隔离导出 FFmpeg 尚未部署")
        directory = tempfile.TemporaryDirectory(prefix="loudness repair protection ")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = tone(self.root / "source.wav")

    def run_audio(self, **kwargs):
        return processing.process_audio(self.source, self.root / "work",
            kwargs.pop("settings", processing.DEFAULT_PROCESSING), self.ffmpeg, **kwargs)

    def capture_run(self, calls, modify=None):
        original = processing._run

        def wrapped(binary, arguments, directory, name, cancelled):
            calls.append({"arguments": list(arguments), "name": name})
            value = original(binary, arguments, directory, name, cancelled)
            return modify(name, value) if modify else value

        return mock.patch.object(processing, "_run", side_effect=wrapped)

    def test_already_qualified_audio_keeps_existing_two_pass(self):
        self.source = tone(self.source, seconds=5)
        source_hash = file_hash(self.source)
        calls = []
        with self.capture_run(calls):
            result = self.run_audio()
        self.assertTrue(result["measurement"]["accepted"])
        self.assertIn(result["measurement"]["processing_mode"],
                      ("loudnorm_linear", "loudnorm_dynamic"))
        self.assertEqual(len(result["measurement"]["candidates"]), 1)
        self.assertTrue(result["measurement"]["crosscheck"])
        filters = " ".join(str(call["arguments"]) for call in calls)
        self.assertNotIn("acompressor", filters)
        self.assertNotIn("alimiter", filters)
        self.assertEqual(file_hash(self.source), source_hash)

    def test_feasible_linear_gain_precedes_compression(self):
        """Only the old final measurement is forced to fail; gain is real."""
        calls = []

        def old_failure(name, value):
            return measurement_stub(-11, -3) if name == "04_verify" else value

        with self.capture_run(calls, old_failure):
            result = self.run_audio()
        self.assertEqual(result["measurement"]["processing_mode"], "linear_gain")
        self.assertFalse(result["measurement"]["candidates"][0]["accepted"])
        self.assertTrue(result["measurement"]["candidates"][-1]["accepted"])
        self.assertNotIn("acompressor", " ".join(str(row["arguments"]) for row in calls))
        self.assertLessEqual(abs(result["measurement"]["integrated_lufs"] + 10), .5)
        self.assertLessEqual(result["measurement"]["true_peak_dbtp"], -1)

    def test_failed_final_measurements_are_bounded_and_never_fake_success(self):
        """All candidate gates fail; the synthetic measurements prove limits."""
        calls = []
        source_hash = file_hash(self.source)

        def failed_final(name, value):
            if "verify" in name:
                return measurement_stub()
            if "crosscheck" in name:
                return crosscheck_stub()
            return value

        with self.capture_run(calls, failed_final):
            with self.assertRaisesRegex(ValueError, "未达到"):
                self.run_audio()
        diagnostic = read_json(self.root / "work/measurement.json")
        self.assertFalse(diagnostic["accepted"])
        self.assertFalse((self.root / "work/processed.wav").exists())
        candidates = diagnostic["candidates"]
        self.assertGreater(len(candidates), 1)
        self.assertTrue(all(not candidate["accepted"] for candidate in candidates))
        maximum = {"compressed_mild": 4, "compressed_medium": 4, "compressed_strong": 6}
        for mode, limit in maximum.items():
            self.assertLessEqual(sum(row["mode"] == mode for row in candidates), limit)
            previous_gain = None
            for candidate in (row for row in candidates if row["mode"] == mode):
                strength = candidate["strength"]
                self.assertLessEqual(strength["gain_db"], 24)
                self.assertLessEqual(strength["cumulative_gain_correction_db"], 4)
                self.assertLessEqual(strength["internal_true_peak_margin_db"], .8)
                self.assertLessEqual(strength["predicted_limiter_peak_reduction_db"], 8)
                self.assertLessEqual(strength["predicted_total_peak_reduction_db"], 14)
                if previous_gain is not None:
                    self.assertLessEqual(abs(strength["gain_db"] - previous_gain), 2)
                previous_gain = strength["gain_db"]
        self.assertLessEqual(sum(row["mode"].startswith("compressed_") for row in candidates), 14)
        self.assertTrue(all("累计修正" in row["failure_reason"] for row in diagnostic["tier_analyses"]))
        prepared = str((self.root / "work/channels.wav").resolve())
        encodes = [row for row in calls if "pcm_s16le" in row["arguments"]]
        self.assertGreater(len(encodes), 1)
        for row in encodes:
            args = row["arguments"]
            self.assertEqual(args[args.index("-i") + 1], prepared,
                             "每个候选必须从冻结编辑源重新计算")
        compression = [row for row in calls if "acompressor" in str(row["arguments"])]
        self.assertTrue(compression)
        for row in compression:
            args = row["arguments"]
            self.assertEqual(args[args.index("-i") + 1], prepared)
        self.assertEqual(file_hash(self.source), source_hash)

    def test_candidate_count_caps_stop_even_when_small_corrections_remain(self):
        calls = []

        def near_but_failed(name, value):
            if "verify" in name:
                return measurement_stub(-10.6)
            if "crosscheck" in name:
                return crosscheck_stub(-10.6)
            return value

        with self.capture_run(calls, near_but_failed):
            with self.assertRaisesRegex(ValueError, "未达到"):
                self.run_audio()
        diagnostic = read_json(self.root / "work/measurement.json")
        self.assertFalse(diagnostic["accepted"])
        self.assertFalse((self.root / "work/processed.wav").exists())
        for mode, expected in (("compressed_mild", 4), ("compressed_medium", 4), ("compressed_strong", 6)):
            self.assertEqual(sum(row["mode"] == mode for row in diagnostic["candidates"]), expected)
        self.assertTrue(all("次数上限" in row["failure_reason"] for row in diagnostic["tier_analyses"]))

    def test_strength_guards_stop_before_out_of_bounds_encoding(self):
        """Controlled analysis values isolate each guard from audio quality."""
        cases = (
            ("gain", -36, -18, -38, -20, "总增益"),
            ("limiter", -20, -1, -24, -2, "限制阶段"),
            ("total", -20, -1, -28, -12, "总峰值"),
        )
        for name, source_i, source_tp, compressed_i, compressed_tp, reason in cases:
            with self.subTest(guard=name):
                calls = []

                def guarded_measurements(stage, value):
                    if stage == "02_analysis":
                        return measurement_stub(source_i, source_tp)
                    if stage.startswith("06_") and stage.endswith("_measure"):
                        return measurement_stub(compressed_i, compressed_tp)
                    if "verify" in stage:
                        return measurement_stub()
                    if "crosscheck" in stage:
                        return crosscheck_stub()
                    return value

                work = self.root / name
                with self.capture_run(calls, guarded_measurements):
                    with self.assertRaisesRegex(ValueError, "未达到"):
                        processing.process_audio(self.source, work,
                            processing.DEFAULT_PROCESSING, self.ffmpeg)
                diagnostic = read_json(work / "measurement.json")
                self.assertFalse(diagnostic["accepted"])
                self.assertEqual(len(diagnostic["candidates"]), 1)
                self.assertEqual(sum("pcm_s16le" in row["arguments"] for row in calls), 1)
                self.assertTrue(all(reason in row["failure_reason"] for row in diagnostic["tier_analyses"]))

    def test_crosscheck_rejects_even_when_loudnorm_reports_success(self):
        """An independently failed TP crosscheck must not be ignored."""
        calls = []

        def bad_crosscheck(name, value):
            return crosscheck_stub(-10, -.9) if "crosscheck" in name else value

        with self.capture_run(calls, bad_crosscheck):
            with self.assertRaisesRegex(ValueError, "未达到"):
                self.run_audio()
        diagnostic = read_json(self.root / "work/measurement.json")
        self.assertFalse(diagnostic["accepted"])
        self.assertTrue(any(row.get("crosscheck") for row in diagnostic["candidates"]))

    def test_disabled_normalization_has_no_internal_gain_or_dynamics(self):
        self.source = tone(self.source, seconds=.6, amplitude=32000)
        calls = []
        with self.capture_run(calls):
            result = self.run_audio(settings=dict(processing.DEFAULT_PROCESSING, loudness_enabled=False))
        self.assertEqual(result["measurement"]["processing_mode"], "disabled")
        self.assertTrue(result["measurement"]["crosscheck"])
        filters = " ".join(str(row["arguments"]) for row in calls)
        for expression in ("acompressor", "alimiter", "volume="):
            self.assertNotIn(expression, filters)
        self.assertEqual(raw_pcm(result["path"]), raw_pcm(self.source))

    def test_processing_policy_is_frozen_and_identity_is_independent(self):
        first = processing.processing_identity()
        altered = copy.deepcopy(first)
        altered["algorithm_id"] = "stale-test-policy"
        with self.assertRaisesRegex(ValueError, "已更新"):
            self.run_audio(processing_policy=altered)
        self.assertEqual(first, processing.processing_identity())
        altered["policy"].clear()
        self.assertTrue(processing.processing_identity()["policy"])

    def test_crosscheck_reads_last_true_peak_summary_and_rejects_nonfinite(self):
        log = crosscheck_stub(-70, 0) + crosscheck_stub(-10, -1.3)
        measured = processing._ebur128_measurement(log)
        self.assertEqual(measured["integrated_lufs"], -10)
        self.assertEqual(measured["true_peak_dbtp"], -1.3)
        for invalid in ("-inf", "nan"):
            with self.subTest(value=invalid):
                with self.assertRaisesRegex(ValueError, "有限"):
                    processing._ebur128_measurement(crosscheck_stub().replace("-12.00", invalid))

    def test_silent_and_abnormally_short_input_never_return_success(self):
        for name, seconds, amplitude in (("silent", 1.4, 0), ("20ms", .02, 8000)):
            with self.subTest(name=name):
                source = tone(self.root / (name + ".wav"), seconds=seconds, amplitude=amplitude)
                with self.assertRaises(ValueError):
                    processing.process_audio(source, self.root / name,
                        processing.DEFAULT_PROCESSING, self.ffmpeg)
                self.assertFalse(read_json(self.root / name / "measurement.json")["accepted"])
                self.assertFalse((self.root / name / "processed.wav").exists())

    def test_invalid_source_header_preserves_failed_diagnostic(self):
        source = self.root / "invalid.wav"
        source.write_bytes(b"not an audio file")
        with self.assertRaises(ValueError):
            processing.process_audio(source, self.root / "invalid",
                                     processing.DEFAULT_PROCESSING, self.ffmpeg)
        diagnostic = read_json(self.root / "invalid/measurement.json")
        self.assertFalse(diagnostic["accepted"])
        self.assertTrue(diagnostic["failure_reason"])
        self.assertFalse((self.root / "invalid/processed.wav").exists())

    def test_failed_success_diagnostic_write_cannot_leave_accepted_true(self):
        original_write = processing.write_json
        injected = [False]

        def fail_success_once(path, value):
            if Path(path).name == "measurement.json" and value.get("accepted") and not injected[0]:
                injected[0] = True
                raise OSError("模拟最终诊断临时不可写")
            return original_write(path, value)

        with mock.patch.object(processing, "write_json", side_effect=fail_success_once):
            with self.assertRaisesRegex(OSError, "临时不可写"):
                self.run_audio()
        self.assertTrue(injected[0])
        diagnostic = read_json(self.root / "work/measurement.json")
        self.assertFalse(diagnostic["accepted"])
        self.assertIn("临时不可写", diagnostic["failure_reason"])

    def test_failed_diagnostic_write_preserves_original_cancellation(self):
        with mock.patch.object(processing, "write_json", side_effect=OSError("诊断不可写")):
            with self.assertRaisesRegex(processing.ProcessingCancelled, "已取消"):
                self.run_audio(cancelled=lambda: True)
        self.assertFalse((self.root / "work/processed.wav").exists())

    def test_cancellation_at_every_real_repair_subprocess_never_accepts(self):
        if not EVIDENCE.is_file():
            self.skipTest("本机真实语音验收素材不存在")
        source = Path(read_json(EVIDENCE)["real_source_audio"][0]["copy"])
        if not source.is_file():
            self.skipTest("本机真实短语音素材不存在")
        source_hash = file_hash(source)
        self.source = source
        calls = []
        with self.capture_run(calls):
            baseline = self.run_audio()
        self.assertTrue(baseline["measurement"]["processing_mode"].startswith("compressed_"))
        names = list(dict.fromkeys(row["name"] for row in calls))
        self.assertTrue(any("crosscheck" in name for name in names))
        original = processing._run
        for index, target in enumerate(names):
            with self.subTest(stage=target):
                flag = [False]

                def cancel_at_stage(binary, arguments, directory, name, cancelled):
                    if name == target:
                        flag[0] = True
                    return original(binary, arguments, directory, name, cancelled)

                work = self.root / ("cancel_%02d" % index)
                with mock.patch.object(processing, "_run", side_effect=cancel_at_stage):
                    with self.assertRaises(processing.ProcessingCancelled):
                        processing.process_audio(source, work, processing.DEFAULT_PROCESSING,
                                                 self.ffmpeg, cancelled=lambda: flag[0])
                self.assertTrue(flag[0], "应进入指定取消阶段")
                self.assertTrue((work / "measurement.json").is_file())
                self.assertFalse(read_json(work / "measurement.json")["accepted"])
                self.assertFalse((work / "processed.wav").exists())
        self.assertEqual(file_hash(source), source_hash)


class RealSpeechRepairTests(unittest.TestCase):
    """Actual isolated FFmpeg measurements, not measurement substitutes."""

    @classmethod
    def setUpClass(cls):
        cls.ffmpeg = get_tool_paths().export_ffmpeg
        if not cls.ffmpeg.is_file() or not EVIDENCE.is_file():
            raise unittest.SkipTest("本机真实语音验收素材或隔离 FFmpeg 不存在")
        state = read_json(EVIDENCE)
        cls.sources = [Path(row["copy"]) for row in state["real_source_audio"]]
        cls.sources.append(Path(state["reference"]))
        if len(cls.sources) != 6 or any(not source.is_file() for source in cls.sources):
            raise unittest.SkipTest("本机六条真实验收素材不完整")

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="real speech loudness repair ")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def assert_independent_final_measurement(self, result, settings):
        command = [str(self.ffmpeg), "-nostdin", "-hide_banner", "-i", result["path"],
            "-af", processing._filter(settings), "-f", "null", "NUL"]
        completed = subprocess.run(command, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        measured = processing._measurement(completed.stderr.decode("utf-8", errors="replace"))
        self.assertLessEqual(abs(measured["input_i"] - settings["target_lufs"]), settings["tolerance_lu"])
        self.assertLessEqual(measured["input_tp"], settings["max_true_peak_dbtp"])
        self.assertTrue(result["measurement"]["accepted"])
        self.assertFalse(result["measurement"]["dual_mono"])
        self.assertTrue(result["measurement"]["crosscheck"])

    def test_six_real_speeches_meet_default_preserve_length_and_sources(self):
        self.assertEqual(processing.DEFAULT_PROCESSING["target_lufs"], -10)
        self.assertEqual(processing.DEFAULT_PROCESSING["tolerance_lu"], .5)
        self.assertEqual(processing.DEFAULT_PROCESSING["max_true_peak_dbtp"], -1)
        for index, source in enumerate(self.sources):
            with self.subTest(source=source.name):
                source_hash = file_hash(source)
                original = processing.pcm16_info(source)
                result = processing.process_audio(source, self.root / ("speech_%d" % index),
                    processing.DEFAULT_PROCESSING, self.ffmpeg)
                self.assert_independent_final_measurement(result, processing.DEFAULT_PROCESSING)
                self.assertEqual(result["frames"], original["frames"])
                self.assertEqual(result["sample_rate"], original["sample_rate"])
                self.assertEqual((result["channels"], result["sample_width"], result["encoding"]),
                                 (1, 2, "pcm_s16le"))
                self.assertEqual(source_hash, file_hash(source))
                self.assertTrue(result["measurement"]["processing_mode"].startswith("compressed_"))

    def test_requested_resampling_stereo_preserves_real_short_timeline(self):
        source = self.sources[0]
        original = processing.pcm16_info(source)
        source_hash = file_hash(source)
        settings = dict(processing.DEFAULT_PROCESSING, sample_rate=22050, channels=2)
        result = processing.process_audio(source, self.root / "resampled_stereo", settings, self.ffmpeg)
        self.assert_independent_final_measurement(result, settings)
        self.assertEqual(result["frames"], round(original["frames"] * 22050 / original["sample_rate"]))
        self.assertEqual((result["sample_rate"], result["channels"], result["sample_width"]), (22050, 2, 2))
        self.assertEqual(file_hash(source), source_hash)


if __name__ == "__main__":
    unittest.main()
