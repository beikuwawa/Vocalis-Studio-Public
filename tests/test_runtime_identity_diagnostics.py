"""Identity timing is observational: small files, no model/GPU execution."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from voicepack_backend import runtime_profile
from voicepack_backend.resident_environment import ResidentEnvironment, ResidentEnvironmentChanged
from voicepack_backend.runtime_diagnostics import recording
from voicepack_backend.storage import file_hash


class RuntimeIdentityDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="身份计时 中文 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_runtime_inventory_and_real_read_counts_are_distinct(self):
        files = {}
        for name, content in (("runtime/example.py", b"code\n"),
                              ("resources/dictionary.bin", b"dictionary\n"),
                              ("bin/ffmpeg.exe", b"not executable; fixture only\n")):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            stat = path.stat()
            files[name] = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
                           "sha256": file_hash(path)}
        profile = SimpleNamespace(directory=self.root, files=files)
        with recording({"scope": "synthetic-files"}) as measured, \
                patch.object(runtime_profile, "snapshot_runtime", return_value={"fixture": True}):
            result = runtime_profile.verify_runtime(profile)
        report = measured.report()
        self.assertEqual(result, {"fixture": True})
        self.assertEqual(report["counters"]["runtime_profile.inventory.files"], 3)
        self.assertEqual(report["counters"]["runtime_profile.metadata.files"], 3)
        self.assertEqual(report["counters"].get("runtime_profile.metadata.hash_candidates", 0), 0)
        self.assertEqual(report["counters"]["runtime_profile.resources.files"], 2)
        expected = files["resources/dictionary.bin"]["size"] + files["bin/ffmpeg.exe"]["size"]
        self.assertEqual(sum(row["bytes_read"] for row in report["hash_reads"].values()), expected)
        self.assertEqual(sum(row["hash_calls"] for row in report["hash_reads"].values()), 2)
        self.assertIn("runtime_profile.inventory_walk", {row["name"] for row in report["spans"]})

    def environment(self):
        runtime, shared, overlay = (self.root / name for name in ("runtime", "shared", "overlay"))
        runtime.mkdir()
        overlay.mkdir()
        g2pw = shared / "GPT_SoVITS/text/G2PWModel"
        g2pw.mkdir(parents=True)
        for name in ("g2pW.onnx", "config.py", "POLYPHONIC_CHARS.txt", "MONOPHONIC_CHARS.txt",
                     "bopomofo_to_pinyin_wo_tune_dict.json", "char_bopomofo_dict.json"):
            (g2pw / name).write_bytes(b"small local resource")
        nltk = self.root / "nltk_data"
        nltk.mkdir()
        (nltk / "tagger.txt").write_bytes(b"tagger fixture")
        module = runtime / "fixture_module.py"
        module.write_bytes(b"value = 1\n")
        env = ResidentEnvironment(runtime, shared, shared, overlay)
        return env, module, {"NLTK_DATA": str(nltk)}

    def test_cold_and_warm_capture_keep_original_resource_gate_multiplicity(self):
        env, module, data = self.environment()
        with patch("voicepack_backend.language_resources.language_environment", return_value=data), \
                patch("voicepack_backend.language_resources.verify_language_resources") as gate, \
                patch.object(env, "_loaded_files", return_value={module}):
            with recording({"phase": "cold"}) as cold:
                first = env.capture()
            self.assertEqual(gate.call_count, 1)
            with recording({"phase": "warm"}) as warm:
                second = env.capture()
            self.assertEqual(gate.call_count, 3)  # Original warm verify + resource collection.
        self.assertEqual(first, second)
        self.assertEqual(first["file_count"], 8)
        self.assertEqual(first["language_resource_count"], 7)
        self.assertEqual(sum(row["hash_calls"] for row in cold.report()["hash_reads"].values()), 8)
        self.assertEqual(sum(row["hash_calls"] for row in warm.report()["hash_reads"].values()), 0)
        self.assertEqual(sum(row["name"] == "resident.resources" for row in warm.report()["spans"]), 2)
        self.assertEqual(warm.report()["counters"]["resident.resources.unique_output_files_per_call_sum"], 14)

    def test_resource_change_still_raises_and_measurement_records_failure(self):
        env, module, data = self.environment()
        with patch("voicepack_backend.language_resources.language_environment", return_value=data), \
                patch("voicepack_backend.language_resources.verify_language_resources"), \
                patch.object(env, "_loaded_files", return_value={module}):
            env.capture()
            module.write_bytes(b"new changed source\n")
            with recording({"phase": "changed"}) as measured:
                with self.assertRaises(ResidentEnvironmentChanged):
                    env.verify()
        self.assertTrue(any(row["outcome"] == "ResidentEnvironmentChanged" for row in measured.report()["spans"]))


if __name__ == "__main__":
    unittest.main()
