"""Project SQLite receipts, interrupted publication and protected external files."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from voicepack_backend import audio_export as export, audio_state, audio_state_migration as migration
from voicepack_backend.air_distribution import _snapshots, _assert_snapshots
from voicepack_backend.audio_io import file_hash
from voicepack_backend.product_audit import _inventory
from voicepack_backend.product_context import file_identity
from voicepack_backend.project_paths import project_identity, project_record, read_project_descriptor
from voicepack_backend.project_store import ProjectDraft, ProjectStore
from voicepack_backend.storage import read_json, write_json


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.project = ProjectStore(root / "recent.json").create_project(ProjectDraft(
            category="air", name="qa", parent_dir=root, language="zh", speakers=[],
            lyrics_mode="later", workflow="tools"))
        self.identity = read_project_descriptor(self.project)["project_id"]
        self.json = project_record(self.project, "audio_exports.json")
        self.directory = self.project / "products"
        (self.directory / ".export-locks").mkdir(parents=True)
        self.first = dict(export_key="air:zh:one", export_id="first", project_id=self.identity)
        self.legacy = dict(schema_version=1, revision=19, records={"air:zh:one": self.first})

    def v114(self):
        with audio_state.transaction(self.project) as db:
            db.execute("DELETE FROM audio_header WHERE namespace='exports'")
            audio_state.write_document(db, "project", {"project_id": self.identity})
        write_json(self.json, self.legacy)

    def staged(self, key):
        target = self.directory / (key + ".wav")
        temporary = self.directory / ".export-locks" / (".export-" + key + ".tmp")
        temporary.write_bytes(key.encode())
        digest = file_hash(temporary)
        row = dict(self.first, export_key="air:zh:" + key, export_id="next",
                   sha256=digest, export_sha256=digest, audio_path=str(target),
                   previous_target_sha256=None, backup_path="",
                   published_fingerprint=list(file_identity(temporary.stat())))
        return row, temporary

    def test_upgrade_once_selective_reads_and_snapshot_invalidation(self):
        self.v114()
        original = self.json.read_bytes()
        migration.ensure(self.project)
        snap = _snapshots(self.project)
        record, temp = self.staged("one")
        export._commit_exports(self.project, [(record, temp), self.staged("two")], None)
        self.assertEqual(self.json.read_bytes(), original)
        with self.assertRaises(ValueError):
            _assert_snapshots(snap)
        self.json.write_bytes(b"invalid backup")
        migration.ensure(self.project)
        self.assertEqual(project_identity(self.project, read_project_descriptor(self.project)), self.identity)
        saved = export.read_export_records(self.project, record_keys=["air:zh:one"])
        self.assertEqual(list(saved["records"]), ["air:zh:one"])
        self.assertEqual(saved["revision"], 21)
        self.assertEqual(saved["records"]["air:zh:one"]["previous_export_id"], "first")
        self.assertEqual(len(export.read_export_records(self.project)["records"]), 2)

    def test_mismatched_project_is_not_activated(self):
        self.v114()
        self.first["project_id"] = "other"
        write_json(self.json, self.legacy)
        with self.assertRaises(ValueError):
            migration.ensure(self.project)
        self.assertNotIn("exports_version", audio_state.read_index(self.project, "project"))
        self.assertEqual(read_json(self.json), self.legacy)

    def test_reconcile_only_public_files_with_matching_identity_and_hash(self):
        batch = [self.staged(name) for name in ("a", "b", "c", "d")]
        export._stage_export_records(self.project, batch)
        for row, temp in batch[:3]:
            os.replace(temp, row["audio_path"])
        Path(batch[1][0]["audio_path"]).write_bytes(b"changed")
        other = self.directory / "external"
        other.write_bytes(b"c")
        os.replace(other, batch[2][0]["audio_path"])
        migration.ensure(self.project)
        self.assertEqual(list(export.read_export_records(self.project)["records"]), ["air:zh:a"])
        self.assertEqual(Path(batch[1][0]["audio_path"]).read_bytes(), b"changed")
        self.assertFalse(batch[3][1].exists())
        self.assertFalse(audio_state.read_index(self.project, "exports")["pending"])

    def test_commit_failure_restores_prior_output_and_keeps_prior_receipt(self):
        self.v114()
        migration.ensure(self.project)
        row, temp = self.staged("one")
        backup = self.directory / "old"
        target = Path(row["audio_path"])
        backup.write_bytes(b"prior")
        target.write_bytes(backup.read_bytes())
        row.update(backup_path=str(backup), previous_target_sha256=file_hash(target))
        with audio_state.transaction(self.project) as db:
            db.execute("CREATE TRIGGER deny BEFORE INSERT ON audio_row "
                       "WHEN NEW.namespace='exports' AND NEW.collection='records' "
                       "BEGIN SELECT RAISE(ABORT,'test denied'); END")
        with self.assertRaisesRegex(audio_state.AudioStateError, "test denied"):
            export._commit_exports(self.project, [(row, temp), self.staged("two")], None)
        migration.ensure(self.project)
        self.assertEqual(target.read_bytes(), b"prior")
        self.assertFalse((self.directory / "two.wav").exists())
        self.assertEqual(export.read_export_records(self.project)["records"]["air:zh:one"]["export_id"], "first")

    def test_rollback_snapshot_has_latest_receipts(self):
        export._commit_exports(self.project, [self.staged("one")], None)
        migration.rollback(self.project)
        self.assertEqual(read_json(self.json)["records"]["air:zh:one"]["export_id"], "next")
        migration.ensure(self.project)
        self.assertEqual(export.read_export_records(self.project)["revision"], 1)

    def test_skip_existing_does_not_hash_or_submit_conflicts(self):
        from voicepack_service.land_ops import LandOps
        entries = []
        for group, name in [("A", "same"), ("B", "same"), ("B", "old")]:
            target = self.directory / group / (name + ".wav")
            target.parent.mkdir(exist_ok=True)
            if group == "A" or name == "old":
                target.write_bytes(b"existing")
            entries.append(dict(target=str(target), exists=target.exists(), filename=target.name,
                                destination=str(target.parent)))
        with patch("voicepack_backend.audio_io.file_hash", side_effect=AssertionError("skipped file read")):
            decision, jobs = LandOps._prepare_export_groups({}, entries, [], False)
            self.assertEqual(decision["conflicts"], 2)
            self.assertIsNone(jobs)
            summary, (jobs, _) = LandOps._prepare_export_groups({}, entries, [], False, True)
            self.assertEqual(summary["skipped"], 2)
            self.assertEqual(jobs, [(entries[1]["destination"], [entries[1]], {entries[1]["target"]: None})])
            summary, jobs = LandOps._prepare_export_groups({}, entries[::2], [], False, True)
            self.assertIsNone(jobs)
            self.assertEqual([summary[k] for k in ("added", "overwritten", "skipped", "failures")], [0, 0, 2, 0])
        _, (jobs, _) = LandOps._prepare_export_groups({}, entries, [], True)
        self.assertEqual(jobs[0][2][entries[0]["target"]], file_hash(entries[0]["target"]))

    def test_finished_counts_only_successful_publications(self):
        from voicepack_service.land_ops import LandOps
        ops = LandOps.__new__(LandOps)
        run = dict(id="run", context={}, progress={}, pending={"a", "b"}, destinations=[], item_ids=[],
                   overwritten=0, files=0, failures=0, cancelled=False, errors=[], skipped=7)
        ops._export_jobs = {key: dict(run=run, count=2) for key in run["pending"]}
        with patch.object(ops, "_emit") as emit, patch.object(ops, "_request_audio_states"):
            ops._export_finished("a", {"items": [{"previous_target_sha256": None},
                                                 {"previous_target_sha256": "previous"}]}, "")
            emit.assert_not_called()
            ops._export_finished("b", {"items": [{"previous_target_sha256": None}],
                                       "failures": [{"error": "write failed"}]}, "")
            event, summary = emit.call_args.args
        self.assertEqual(event, "land.export.done")
        self.assertEqual([summary[k] for k in ("added", "overwritten", "skipped", "failures")], [2, 1, 7, 1])

    def test_backups_hidden_only_in_actual_delivery_directories(self):
        for folder in ("crew", "other"):
            path = self.directory / folder / ".backups" / "old" / "one.wav"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"old")
        files, errors, _ = _inventory(self.directory, lambda: False, export_dirs={self.directory / "crew"})
        self.assertFalse(errors)
        self.assertEqual(files, [path])
