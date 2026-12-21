"""Project JSON size limits and the Land state codec."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from voicepack_backend.storage import (AUDIO_PREPARATION_INDEX_BYTES, LAND_VOICEPACK_JSON_BYTES,
                                       MAX_JSON_BYTES, read_json, write_json)


class LandVoicepackStorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "land_voicepack.json"

    def test_legacy_over_four_mib_reads_without_rewriting(self):
        old = {"schema_version": 1, "items": {}, "annotation": "x" * MAX_JSON_BYTES}
        initial = json.dumps(old).encode("utf-8")
        self.path.write_bytes(initial)
        self.assertEqual(read_json(self.path), old)
        self.assertEqual(self.path.read_bytes(), initial)
        other = self.path.with_name("ordinary.json")
        other.write_bytes(initial)
        with self.assertRaisesRegex(ValueError, "超过读取上限"):
            read_json(other)

    def test_limit_rejects_write_before_replacing_prior_file(self):
        old = {"schema_version": 1, "items": {}}
        write_json(self.path, old)
        saved = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "超过写入上限"):
            write_json(self.path, {**old, "oversized": "x" * LAND_VOICEPACK_JSON_BYTES})
        self.assertEqual(self.path.read_bytes(), saved)
        self.assertEqual(read_json(self.path), old)

    def _sample(self):
        proof = {"source_id": "first", "measurement": {"notes": "窗" * 180}}
        current = {"audio_id": "voice-1", "source_id": "voice-1", "sha256": "a", "copy_origin": proof}
        pending = {**current, "sha256": "b"}
        second = {**current, "audio_id": "voice-2"}
        return {"schema_version": 1, "items": {"a": {"current_audio": current, "pending_generated_audio": pending,
            "history": [current, pending]}, "b": {"current_audio": second, "history": [second]}},
            "sources": {"voice-1": current}, "undo": [{"items": [{"item_id": "a", "before": current, "after_audio_id": "next"}]}]}

    def test_pool_exact_records_without_merging_versions_or_aliasing(self):
        data = self._sample()
        before = copy.deepcopy(data)
        write_json(self.path, data)
        self.assertEqual(data, before)
        raw = json.loads(self.path.read_bytes())
        self.assertEqual(raw["schema_version"], 2)
        self.assertEqual(len(raw["audio_records"]), 3)
        self.assertEqual(len(raw["audio_copy_origins"]), 1)
        first = raw["items"]["a"]
        self.assertEqual(first["current_audio"], raw["sources"]["voice-1"])
        self.assertEqual(first["current_audio"], raw["undo"][0]["items"][0]["before"])
        self.assertNotEqual(first["current_audio"], first["pending_generated_audio"])
        restored = read_json(self.path)
        self.assertEqual(restored, before)
        restored["items"]["a"]["current_audio"]["copy_origin"]["measurement"]["notes"] = "独立编辑"
        self.assertEqual(restored["sources"]["voice-1"], before["sources"]["voice-1"])

    def test_lost_reference_fails_instead_of_returning_an_empty_slot(self):
        write_json(self.path, self._sample())
        raw = json.loads(self.path.read_bytes())
        raw["items"]["a"]["current_audio"] = "missing"
        self.path.write_text(json.dumps(raw), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "记录引用无效"):
            read_json(self.path)


class AudioPreparationIndexStorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "audio_preparations.json"

    def test_existing_larger_index_reads_and_round_trips_without_conversion(self):
        old = {"schema_version": 1, "revision": 1, "records": {"slot": {"notes": "x" * MAX_JSON_BYTES}},
               "requests": {"slot": {"state": "ready"}}, "candidates": {"id": {"ready_status": "ready"}}}
        initial = json.dumps(old).encode("utf-8")
        self.path.write_bytes(initial)
        self.assertEqual(read_json(self.path), old)
        self.assertEqual(self.path.read_bytes(), initial)
        with self.assertRaisesRegex(ValueError, "超过读取上限"):
            read_json(self.path, limit=MAX_JSON_BYTES)
        old["revision"] += 1
        write_json(self.path, old)
        self.assertEqual(read_json(self.path), old)
        self.assertEqual(json.loads(self.path.read_bytes()), old)

    def test_default_ceiling_still_rejects_large_reads_and_writes(self):
        old = {"schema_version": 1, "revision": 1, "records": {}, "requests": {}, "candidates": {}}
        write_json(self.path, old)
        saved = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "超过写入上限"):
            write_json(self.path, {**old, "oversized": "x" * AUDIO_PREPARATION_INDEX_BYTES})
        self.assertEqual(self.path.read_bytes(), saved)
        with self.path.open("r+b") as handle:
            handle.truncate(AUDIO_PREPARATION_INDEX_BYTES + 1)
        with self.assertRaisesRegex(ValueError, "超过读取上限"):
            read_json(self.path, limit=AUDIO_PREPARATION_INDEX_BYTES * 2)


if __name__ == "__main__":
    unittest.main()
