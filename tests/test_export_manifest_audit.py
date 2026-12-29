"""Recognize the exporter's actual receipts without raising the generic JSON limit."""
import os
from pathlib import Path
import unittest

from tests import test_audio_export_processing as fixtures
from voicepack_backend import audio_edits, product_audit, storage
from voicepack_backend.export_settings import export_defaults
from voicepack_backend.product_context import wav_header


class DeliveryManifestTests(unittest.TestCase):
    def setUp(self):
        case = fixtures.AudioConfiguredExportTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.case = case
        self.settings = dict(export_defaults(), export_root=str(case.destination))
        self.paths = {it["item_id"]: case.destination / it["filename"] for it in case.items}

    def audit(self, previous=None):
        return product_audit.audit_products(
            self.case.project, self.settings, self.case.items, {"category": "land", "project_id": "p1"},
            self.paths, wav_header, previous=previous, stable_seconds=0)

    def test_exported_edit_histories_are_recognized_and_cached(self):
        # Grow real undo stacks with successive cuts, not padding or a larger schema.
        task = self.case.speaker / "tasks/task1/state.json"
        record = storage.read_json(task)
        for item, source in zip(self.case.items, record["result_data"]["items"]):
            original = fixtures.wav_fixture(Path(source["audio_path"]), seconds=.8)
            source["sha256"] = storage.file_hash(original)
            state = audio_edits.new_edit_state(original)
            for n in range(270):
                state = audio_edits.remove_selection(state, 10 + 10 * n, 11 + 10 * n)
            clip = audio_edits.write_edit_wave(
                original, state, original.with_name("edited-" + original.name),
                owner={field: item[field] for field in ("item_id", "speaker_id", "task_id")} | {"project_id": "p1"})
            item.update(audio_path=clip["path"], sha256=clip["sha256"],
                        edit_manifest=clip["manifest_path"], edit_state=state)
        storage.write_json(task, record)
        result = self.case.export()
        self.assertEqual(result["stats"]["exported"], 2, [row["error"] for row in result["failures"]])
        manifest = self.case.destination / ("manifest_" + result["export_id"] + ".json")
        self.assertEqual(storage.MAX_JSON_BYTES, 4 * 1024 * 1024)
        self.assertGreater(manifest.stat().st_size, storage.MAX_JSON_BYTES)
        with self.assertRaises(ValueError):
            storage.read_json(manifest)
        first = self.audit()
        self.assertEqual(first["ready"], 2)
        self.assertEqual(first["issues"], [])
        key = os.path.normcase(str(manifest))
        again = self.audit(first)
        self.assertIs(again["_headers"][key], first["_headers"][key])
        self.assertEqual(again["issues"], [])
        storage.write_json(manifest, dict(result, project_id="other"))
        rejected = self.audit(again)
        self.assertEqual([row["current_path"] for row in rejected["issues"]], [str(manifest)])
        self.assertEqual(rejected["ready"], 2)

    def test_identity_scope_malformed_and_size_limit(self):
        result = self.case.export()
        self.assertEqual(result["stats"]["exported"], 2, result["failures"])
        manifest = self.case.destination / ("manifest_" + result["export_id"] + ".json")
        self.assertLess(manifest.stat().st_size, storage.MAX_JSON_BYTES)
        initial = self.audit()
        self.assertEqual(initial["issues"], [])
        for key, wrong in (("project_id", "wrong"), ("export_id", "0" * 32), ("schema_version", 1)):
            with self.subTest(key=key):
                storage.write_json(manifest, dict(result, **{key: wrong}))
                self.assertEqual([r["status"] for r in self.audit(initial)["issues"]], ["extra"])
        manifest.write_bytes(b'{"schema_version":2,')
        self.assertEqual([r["status"] for r in self.audit(initial)["issues"]], ["extra"])
        with manifest.open("wb") as stream:
            stream.truncate(product_audit._EXPORT_MANIFEST_BYTES + 1)
        self.assertEqual([r["status"] for r in self.audit(initial)["issues"]], ["extra"])
        storage.write_json(manifest, result)
        other = manifest.parent / "unrelated" / manifest.name
        storage.write_json(other, result)
        self.assertEqual([r["current_path"] for r in self.audit(initial)["issues"]], [str(other)])
