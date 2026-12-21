"""Exact copy-set rules only; these fixtures are not real exported audio."""
import copy
import hashlib
import json
import unittest
from pathlib import Path

from voicepack_backend.air_distribution_rules import (
    DistributionRulesError, STANDARD_TRIGGER_IDS, build_distribution_sets,
    distribution_rules_identity,
)


def entries(extension=".wav"):
    return [{"trigger_id": key, "filename": key + extension} for key in STANDARD_TRIGGER_IDS]


class AirDistributionRulesTests(unittest.TestCase):
    def test_keys_match_both_bundled_reviewed_templates(self):
        data = Path(__file__).resolve().parents[1] / "voicepack_backend" / "data"
        for language in ("jp", "en"):
            template = json.loads((data / ("air_lyrics_%s_v1.json" % language)).read_text(encoding="utf-8"))
            self.assertEqual([entry["trigger_id"] for entry in template["entries"]], list(STANDARD_TRIGGER_IDS))

    def test_complete_counts_and_independent_prefixed_missile(self):
        source = entries()
        before = copy.deepcopy(source)
        sets = build_distribution_sets(source)
        self.assertEqual({key: len(value) for key, value in sets.items()},
                         {"all": 65, "betty": 62, "rita": 59, "xiao906": 43})
        self.assertEqual(source, before)
        for target in ("betty", "rita", "xiao906"):
            stems = {row["filename"].rsplit(".", 1)[0] for row in sets[target]}
            self.assertNotIn("radar_lock", stems)
            self.assertNotIn("missile_launch", stems)
            self.assertIn("vws_missile_launch", stems)
        self.assertIn("radar_lock.wav", {row["filename"] for row in sets["all"]})
        self.assertIn("missile_launch.wav", {row["filename"] for row in sets["all"]})

    def test_exact_aliases_keep_originals_and_single_low_consumables(self):
        sets = build_distribution_sets(entries())
        rita = {row["filename"]: row for row in sets["rita"]}
        for original, alias in (("vws_critical_engine_vibration", "vws_critical_engine_vibration (2)"),
                                ("vws_jammer", "vws_jammer_v2")):
            self.assertFalse(rita[original + ".wav"]["alias"])
            self.assertTrue(rita[alias + ".wav"]["alias"])
            self.assertEqual(rita[alias + ".wav"]["source_filename"], original + ".wav")
            self.assertEqual(rita[alias + ".wav"]["trigger_id"], original)
        xiao = {row["filename"]: row for row in sets["xiao906"]}
        self.assertIn("vws_critical_angle.wav", xiao)
        self.assertTrue(xiao["vws_critical_angle_2.wav"]["alias"])
        self.assertEqual(sum(row["trigger_id"] == "vws_low_consumables" for row in sets["xiao906"]), 1)
        self.assertNotIn("vws_low_consumables.wav", {row["filename"] for row in sets["betty"]})

    def test_all_expected_exclusions(self):
        sets = build_distribution_sets(entries())
        self.assertEqual({row["trigger_id"] for row in sets["rita"] if not row["alias"]},
                         set(STANDARD_TRIGGER_IDS) - {
                             "radar_lock", "missile_launch", "vws_low_consumables", "vws_warning",
                             "vws_out", "vws_caution", "vws_chaff_flare_low", "vws_dangerous_vibration"})
        self.assertEqual({row["trigger_id"] for row in sets["xiao906"] if not row["alias"]},
                         set(STANDARD_TRIGGER_IDS) - {
                             "radar_lock", "missile_launch", "vws_tailrotor_gearbox_failure",
                             "vws_roll_right", "vws_roll_left", "vws_right_generator_failure",
                             "vws_main_gearbox_failure", "vws_out", "vws_missile",
                             "vws_left_generator_failure", "vws_increase_engine_rpm",
                             "vws_hydrosystem_failure", "vws_decrease_right_engine_rpm",
                             "vws_decrease_left_engine_rpm", "vws_decrease_engine_rpm",
                             "vws_critical_right_engine_vibration", "vws_critical_left_engine_vibration",
                             "vws_critical_engine_vibration", "vws_counter", "vws_check_mech",
                             "vws_chaff_flare_low", "vws_chaff_flare", "vws_caution"})

    def test_extension_and_order_preserved_deterministically(self):
        source = entries(".WAV")
        source[40]["filename"] = "vws_jammer.FLAC"
        normal = build_distribution_sets(source)
        self.assertEqual(build_distribution_sets(reversed(source)), normal)
        self.assertIn("vws_jammer_v2.FLAC", {row["filename"] for row in normal["rita"]})
        self.assertIn("vws_critical_angle_2.WAV", {row["filename"] for row in normal["xiao906"]})

    def test_missing_63_inventory_is_not_valid_all65(self):
        source = [entry for entry in entries() if entry["trigger_id"] not in {"radar_lock", "missile_launch"}]
        with self.assertRaises(DistributionRulesError) as error:
            build_distribution_sets(source)
        self.assertIn("缺失 2 项", str(error.exception))
        self.assertIn("当前 63 项", str(error.exception))

    def test_duplicate_casefold_and_unknown_keys_rejected(self):
        for replacement in ({"trigger_id": "VWS_AHEAD", "filename": "VWS_AHEAD.wav"},
                            {"trigger_id": "unknown", "filename": "unknown.wav"},
                            {"trigger_id": "vws_ahead", "filename": "vws_ahead.wav"}):
            source = entries()
            source[-1] = replacement
            with self.assertRaises(DistributionRulesError):
                build_distribution_sets(source)

    def test_illegal_and_mismatched_filename_rejected(self):
        for invalid in ("../vws_ahead.wav", "C:\\vws_ahead.wav", "vws_ahead?.wav", "vws_ahead.wav ",
                        "vws_ahead", "missile_launch.wav", "VWS_AHEAD.wav", "vws_ahead.wav.flac", "vws_ahead.wa\x00v"):
            source = entries()
            source[0]["filename"] = invalid
            with self.assertRaises(DistributionRulesError):
                build_distribution_sets(source)

    def test_missing_or_wrong_entry_shape_reports_errors(self):
        source = entries()
        source[0] = {}
        source[1] = "vws_airbrake.wav"
        source[2]["filename"] = None
        with self.assertRaises(DistributionRulesError) as error:
            build_distribution_sets(source)
        self.assertGreaterEqual(len(error.exception.issues), 4)
        with self.assertRaises(DistributionRulesError):
            build_distribution_sets(None)

    def test_rules_identity_is_complete_hashed_and_fresh(self):
        identity = distribution_rules_identity()
        self.assertEqual(identity["version"], 1)
        fingerprint = identity.pop("sha256")
        encoded = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        self.assertEqual(hashlib.sha256(encoded).hexdigest(), fingerprint)
        identity["targets"]["rita"]["copies"][0]["destination"] = "tampered"
        self.assertNotEqual(identity, {key: value for key, value in distribution_rules_identity().items() if key != "sha256"})


if __name__ == "__main__":
    unittest.main()
