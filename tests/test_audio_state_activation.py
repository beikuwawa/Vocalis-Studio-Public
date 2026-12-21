"""Check the switch from legacy audio indexes at project boundaries."""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import audio_state, audio_state_migration as migration
from voicepack_backend.air_voicepack import ensure_air_language
from voicepack_backend.land_voicepack import ensure_project_land_lyrics
from voicepack_backend.product_context import load_product_context
from voicepack_backend.project_paths import project_record
from voicepack_backend.project_store import ProjectDraft, ProjectStore
from voicepack_service.project_ops import ProjectOps, ProjectOpsError


class ActivationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.store = ProjectStore(self.home / "recent.json")

    def create(self, category, workflow="gsv"):
        return self.store.create_project(ProjectDraft(
            category=category, name=category + workflow, parent_dir=self.home,
            language="jp", speakers=[] if workflow == "tools" else ["QA"],
            lyrics_mode="later", workflow=workflow))

    def test_new_project_and_audit_without_old_files(self):
        for category in ("air", "land"):
            for workflow in ("gsv", "tools"):
                with self.subTest(category=category, workflow=workflow):
                    root = self.create(category, workflow)
                    self.assertTrue(audio_state.enabled(root))
                    config = self.store.load_project(root)
                    if category == "air":
                        ensure_air_language(root, "jp", config["project_id"])
                    else:
                        ensure_project_land_lyrics(root, config)
                    _, rows, _ = load_product_context(root, config, threading.Event())
                    self.assertTrue(rows)
                    for name in ("audio_tracks.json", "audio_preparations.json", category + "_voicepack.json"):
                        self.assertFalse(project_record(root, name).exists())

    def test_unbookmarked_project_uses_ready_records_for_its_own_speakers(self):
        root = self.create("air")
        project = self.store.load_project(root)["project_id"]
        record = dict(kind="audio_track", ready_status="ready", project_id=project, base_id="ok")
        records = {"a": dict(record, speaker_id="one", sealed_at="2026-12-02"),
                   "b": dict(record, speaker_id="two", sealed_at="2026-12-03"),
                   "c": dict(record, speaker_id="one", sealed_at="2026-12-04", ready_status="pending"),
                   "d": dict(record, speaker_id="other", project_id="another")}
        audio_state.write_index(root, "tracks", {"schema_version": 1, "revision": 1, "records": records})
        self.assertEqual(audio_state.production_speakers(root, project, ["one", "two", "other"]), ["two", "one"])
        records["c"]["ready_status"] = "ready"
        audio_state.write_index(root, "tracks", {"schema_version": 1, "revision": 2, "records": records},
                                changed={"records": ["c"]})
        self.assertEqual(audio_state.production_speakers(root, project, ["one", "two"]), ["one", "two"])

    def test_legacy_only_on_open_and_no_fallback(self):
        root = self.create("air")
        migration.rollback(root)
        old = project_record(root, "audio_tracks.json")
        before = old.read_bytes()
        self.store.load_project(root, for_display=True)
        self.assertFalse(audio_state.enabled(root))
        ops = ProjectOps(self.store)
        ops.open(str(root))
        db = audio_state.database_path(root)
        self.assertTrue(db.is_file())
        self.assertEqual(old.read_bytes(), before)
        with patch.object(migration, "_legacy_documents", side_effect=AssertionError("second import")):
            ProjectOps(self.store).open(str(root))
            db.rename(db.with_suffix(".hold"))
            self.assertTrue(audio_state.enabled(root))
            with self.assertRaises(ProjectOpsError):
                ProjectOps(self.store).open(str(root))
            with self.assertRaises(audio_state.AudioStateError):
                audio_state.read_index(root, "tracks")
        self.assertEqual(old.read_bytes(), before)

    def test_failed_switch_keeps_original_and_can_retry(self):
        root = self.create("land")
        migration.rollback(root)
        old = project_record(root, "land_voicepack.json")
        before = old.read_bytes()
        with patch.object(audio_state, "write_document", side_effect=OSError("write failed")):
            with self.assertRaises(ProjectOpsError):
                ProjectOps(self.store).open(str(root))
        self.assertFalse(audio_state.enabled(root))
        self.assertEqual(old.read_bytes(), before)
        ProjectOps(self.store).open(str(root))
        self.assertTrue(audio_state.enabled(root))
        self.assertEqual(old.read_bytes(), before)
