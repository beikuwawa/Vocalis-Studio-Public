"""Intake keeps valid rendered audio. Copies retain the source's frozen verdict."""
import array
import math
from pathlib import Path
import tempfile
import unittest
import wave

from voicepack_backend.audio_processing import pcm16_info, process_audio
from voicepack_backend.tool_paths import get_tool_paths
from voicepack_service.land_ops import _track_normalization


class TrackLoudnessFeedbackTests(unittest.TestCase):
    def test_intake_verdict_includes_both_three_lu_boundaries(self):
        from voicepack_backend.audio_loudness_match import _target_met

        for measured, expected in ((-13.01, False), (-13., True), (-10., True),
                                   (-7., True), (-6.99, False), (None, False)):
            with self.subTest(measured=measured):
                self.assertIs(_target_met(measured, -10.), expected)

    def test_valid_render_outside_target_is_kept_for_long_and_short_inputs(self):
        ffmpeg = get_tool_paths().export_ffmpeg
        if not Path(ffmpeg).is_file():
            self.skipTest("隔离导出 FFmpeg 尚未部署")
        settings = {"target_lufs": -10., "loudness_enabled": True}
        with tempfile.TemporaryDirectory() as temp:
            for frames, method in ((96000, "measured"), (14400, "estimated")):
                with self.subTest(frames=frames):
                    wav = Path(temp) / f"{frames}.wav"
                    pcm = array.array("h", (27000 if i % 12000 == 100 else
                        round(26 * math.sin(2 * math.pi * 770 * i / 48000)) for i in range(frames)))
                    with wave.open(str(wav), "wb") as output:
                        output.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
                        output.writeframes(pcm.tobytes())
                    result = process_audio(wav, Path(temp) / str(frames), settings, ffmpeg,
                                           automatic_prepare=True)
                    measurement = result["measurement"]
                    self.assertTrue(measurement["accepted"])
                    self.assertFalse(measurement["target_met"])
                    self.assertEqual(measurement["integrated_loudness_status"], "target_unmet")
                    self.assertEqual(measurement["loudness_method"], method)
                    self.assertLess(measurement["integrated_lufs"], -13.)
                    self.assertEqual(pcm16_info(result["path"])["frames"], frames)
                    with wave.open(result["path"], "rb") as delivered:
                        self.assertNotEqual(delivered.readframes(frames), pcm.tobytes())

    def test_copy_inherits_warning_without_claiming_a_new_measurement(self):
        original = {"processing_mode": "fixed_gain", "integrated_loudness_status": "target_unmet",
                    "integrated_lufs": -11.59, "true_peak_dbtp": -1.15}
        origin = {"measurement": original, "edit_revision": 1, "sha256": "clip"}
        copy = {"measurement": {"integrated_loudness_status": "not_remeasured_copy"},
                "land_locked_source": {"copy_origin": origin}}
        # Old copies lack the donor's base digest. Do not describe pre-trim
        # measurements as readings of the new clip.
        preview = _track_normalization(copy, False)
        self.assertTrue(preview["base_only"])
        self.assertEqual(preview["integrated_lufs"], -11.59)
        self.assertEqual(preview["integrated_loudness_status"], "target_unmet")
        self.assertEqual(copy["measurement"]["integrated_loudness_status"], "not_remeasured_copy")
        # A second copy of an undone edit again uses the measured base itself.
        origin.update(base_sha256="clip", edit_revision=2)
        second = {"measurement": copy["measurement"], "land_locked_source": {"copy_origin": copy}}
        self.assertFalse(_track_normalization(second, False).get("base_only"))
        self.assertEqual(_track_normalization(second, False)["integrated_lufs"], -11.59)
        second.update(base_sha256="clip", export_sha256="shorter")
        self.assertTrue(_track_normalization(second, False)["base_only"])
