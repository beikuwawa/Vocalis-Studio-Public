"""Tiny CPU lifecycle fixtures; no Torch, model imports or GPU claims."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend.resident_inference import InferenceEngine, SessionRebuildRequired
from voicepack_backend.storage import file_hash


class LoadedModelLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.paths = {}
        for name in ("gpt", "sovits", "base", "language"):
            path = self.root / (name + ".bin")
            path.write_bytes(name.encode() * 10)
            self.paths[name] = path
        self.resolved = {
            "gpt": {"path": str(self.paths["gpt"]), "sha256": file_hash(self.paths["gpt"])},
            "sovits": {"path": str(self.paths["sovits"]), "sha256": file_hash(self.paths["sovits"])},
            "dependencies": [
                {"role": "sovits_base", "path": str(self.paths["base"]), "sha256": file_hash(self.paths["base"])},
                {"role": "language_detector", "path": str(self.paths["language"]), "sha256": None}]}
        self.runtime = InferenceEngine.__new__(InferenceEngine)
        self.runtime._loaded_model_files = None
        self.runtime._candidate_model_files = None
        self.tokens = {str(path): ("reliable-test-token", 1) for path in self.paths.values()}
        self.observer = patch.object(self.runtime, "_model_observation", side_effect=lambda p: self.tokens[str(p)])
        self.observer.start()
        self.reader = patch("voicepack_backend.resident_inference.file_hash", wraps=file_hash)
        self.reads = self.reader.start()

    def tearDown(self):
        self.reader.stop()
        self.observer.stop()
        self.temp.cleanup()

    def load(self):
        self.runtime._prepare_model_files(self.resolved)
        self.assertIsNone(self.runtime._loaded_model_files)
        self.runtime._commit_model_files(self.resolved)

    def test_first_load_and_warm_zero_content_reads(self):
        self.load()
        self.assertEqual(self.reads.call_count, 4)
        self.runtime._prepare_model_files(copy.deepcopy(self.resolved))
        self.runtime._commit_model_files(self.resolved)
        self.assertEqual(self.reads.call_count, 4)
        self.assertTrue(all(row["digest"] for row in self.runtime._loaded_model_files.values()))

    def test_complete_pair_switch_reads_pair_not_shared(self):
        self.load()
        self.paths["gpt"].write_bytes(b"new complete pair GPT")
        self.resolved["gpt"]["sha256"] = file_hash(self.paths["gpt"])
        self.tokens[str(self.paths["gpt"])] = ("reliable-test-token", 2)
        self.runtime._prepare_model_files(self.resolved)
        self.runtime._commit_model_files(self.resolved)
        self.assertEqual(self.reads.call_count, 7)

    def test_same_manifest_changed_content_identity_requires_rebuild(self):
        self.load()
        self.tokens[str(self.paths["gpt"])] = ("reliable-test-token", 2)
        with self.assertRaises(SessionRebuildRequired):
            self.runtime._prepare_model_files(self.resolved)
        self.assertEqual(self.reads.call_count, 4)

    def test_unknown_identity_postload_full_check_then_warm_reject(self):
        self.tokens[str(self.paths["gpt"])] = None
        self.load()
        self.assertEqual(self.reads.call_count, 5)
        with self.assertRaises(SessionRebuildRequired):
            self.runtime._prepare_model_files(self.resolved)

    def test_expected_sha_failure_never_commits(self):
        self.resolved["gpt"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "SHA"):
            self.runtime._prepare_model_files(self.resolved)
        self.assertIsNone(self.runtime._loaded_model_files)

    def test_load_race_rejects_before_commit(self):
        self.runtime._prepare_model_files(self.resolved)
        self.tokens[str(self.paths["sovits"])] = ("reliable-test-token", 2)
        with self.assertRaises(SessionRebuildRequired):
            self.runtime._commit_model_files(self.resolved)
        self.assertIsNone(self.runtime._loaded_model_files)

    def test_missing_file_rejects(self):
        self.load()
        self.paths["language"].unlink()
        with self.assertRaises(ValueError):
            self.runtime._prepare_model_files(self.resolved)

    def test_shared_manifest_change_requires_rebuild(self):
        self.load()
        self.resolved["dependencies"][1]["sha256"] = file_hash(self.paths["language"])
        with self.assertRaises(SessionRebuildRequired):
            self.runtime._prepare_model_files(self.resolved)

    def test_missing_load_proof_never_commits(self):
        with self.assertRaisesRegex(RuntimeError, "校验证明"):
            self.runtime._commit_model_files(self.resolved)


if __name__ == "__main__":
    unittest.main(verbosity=2)
