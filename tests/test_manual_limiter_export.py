"""Limiter routing/consent with real FFmpeg; synthetic non-speech ownership fixture."""
import copy
import unittest

from tests import test_manual_export as fixtures
from voicepack_backend.audio_export import (build_manual_confirmation,
    export_record_is_current, get_export_record, read_manual_failures)
from voicepack_backend.manual_audio_processing import manual_identity
from voicepack_backend.storage import file_hash, read_json


class ManualLimiterExportTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.ManualExportTests(methodName="runTest")
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()

    def preview(self, gain, limiter, failure):
        result = self.case.export(preview=True,
            manual_parameters={"gain_db": gain, "limiter_enabled": limiter},
            manual_failure_id=failure["failure_id"])
        self.assertEqual(result["stats"]["exported"], 1, result["failures"])
        return result["items"][0]

    def test_over_peak_without_limiter_keeps_request_and_cannot_publish(self):
        failure = self.case.automatic_failure()
        target, digest = self.case.prior_target()
        result = self.case.export(preview=True, manual_parameters={"gain_db": 18.},
            manual_failure_id=failure["failure_id"])
        self.assertEqual(result["stats"]["exported"], 0)
        self.assertEqual(result["failures"][0]["category"], "limiter_required")
        detail = result["failures"][0]["details"]
        self.assertEqual(detail["requested_gain_db"], 18.)
        self.assertGreater(detail["predicted_true_peak_dbtp"], -1.)
        request = read_json(self.case.project / "audio_processing/jobs" / result["export_id"] / "request.json")
        self.assertEqual(request["manual_parameters"], {"gain_db": 18., "limiter_enabled": False})
        self.assertIsNone(get_export_record(self.case.project, self.case.items[0]))
        self.assertEqual(file_hash(target), digest)
        self.assertTrue(read_manual_failures(self.case.project))
        self.case.assert_generation_unchanged()

    def test_limiter_preview_and_confirmed_export_use_same_gain_and_bytes(self):
        failure = self.case.automatic_failure()
        preview = self.preview(18., True, failure)
        measure = preview["measurement"]
        self.assertEqual(measure["requested_gain_db"], 18.)
        self.assertEqual(measure["input_gain_db"], 18.)
        self.assertTrue(measure["limiter_enabled"])
        self.assertNotIn("applied_gain_db", measure)
        filters = [row["filters"] for row in measure["candidates"]]
        self.assertTrue(all("volume=18.0000000000dB" in value for value in filters))
        self.assertTrue(all("alimiter=" in value and "level=false" in value for value in filters))
        confirmation = build_manual_confirmation(preview, self.case.items[0], exception_confirmed=True)
        parameters = {"gain_db": 18., "limiter_enabled": True}
        result = self.case.export(manual_parameters=parameters,
            manual_failure_id=failure["failure_id"],
            manual_confirmation={self.case.items[0]["item_id"]: confirmation})
        self.assertEqual(result["stats"]["exported"], 1, result["failures"])
        exported = result["items"][0]
        self.assertEqual(exported["manual_parameters"], parameters)
        self.assertEqual(exported["export_sha256"], preview["export_sha256"])
        self.assertLessEqual(exported["measurement"]["true_peak_dbtp"], -1.)
        self.assertEqual(exported["manual_confirmation"]["scope"]["manual_parameters"], parameters)
        self.case.assert_generation_unchanged()

    def test_limiter_toggle_has_separate_cache_and_invalidates_consent(self):
        failure = self.case.automatic_failure()
        plain = self.preview(0., False, failure)
        limited = self.preview(0., True, failure)
        repeated = self.preview(0., True, failure)
        self.assertNotEqual(plain["cache_key"], limited["cache_key"])
        self.assertTrue(repeated["cache_hit"])
        self.assertEqual(repeated["export_sha256"], limited["export_sha256"])
        token = build_manual_confirmation(plain, self.case.items[0], exception_confirmed=True)
        result = self.case.export(manual_parameters={"gain_db": 0., "limiter_enabled": True},
            manual_failure_id=failure["failure_id"],
            manual_confirmation={self.case.items[0]["item_id"]: token})
        self.assertEqual(result["stats"]["exported"], 0)
        self.assertIn("此次参数", result["failures"][0]["error"])
        self.assertFalse((self.case.destination / self.case.items[0]["filename"]).exists())

    def test_old_gain_cap_identity_is_stale_without_rewriting_history(self):
        failure = self.case.automatic_failure()
        preview = self.preview(0., False, failure)
        historic = copy.deepcopy(preview)
        historic["processing_identity"] = {"algorithm_id": "manual-true-peak-gain-cap-v1"}
        self.assertFalse(export_record_is_current(historic, self.case.items[0], self.case.settings))
        self.assertTrue(export_record_is_current(preview, self.case.items[0], self.case.settings, verify_file=True))
        self.assertNotEqual(manual_identity()["algorithm_id"], "manual-true-peak-gain-cap-v1")


if __name__ == "__main__":
    unittest.main()
