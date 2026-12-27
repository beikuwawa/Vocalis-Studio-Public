"""Single-line saves against the project store and real SQLite transactions."""
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication

from voicepack_backend import audio_state, audio_state_migration, land_voicepack as land
from voicepack_backend.land_lyrics import load_default_land_template
from voicepack_backend.storage import read_json, write_json
from voicepack_service.land_ops import LandOps
from voicepack_service.project_ops import ProjectOpsError


class LandTextRowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = dict(project_id="test", category="land", workflow="gsv", language="zh",
                           layout_version=1, schema_version=1, speakers=[dict(id="A", name="甲"),
                           dict(id="B", name="乙")], lyrics={"default_speaker_id": "B"})
        write_json(self.root / "project.json", self.config)
        template = load_default_land_template()
        self.a, self.b = [row["item_id"] for row in template["items"][:2]]
        self.legacy = land.ensure_land_store(self.root, "test", template, speaker_id="A", language="zh",
                                            item_speakers={self.a: "A"})
        self.session = dict(path=self.root, config=self.config, speaker_id="A")
        self.ops = LandOps(SimpleNamespace(_require_session=lambda: self.session))

    def payload(self, key, text):
        store = land.load_land_store_raw(self.root, slot_keys=(key,), speaker_id="A", language="zh",
                                         default_speaker_id="B")
        row = store["items"][key]
        return dict(project_id="test", speaker_id="A", language="zh", item_id=key, text=text,
                    expected_revision=store["revision"], expected_text_revision=row["text_revision"],
                    expected_text=row["text"], expected_source_speaker_id=row["source_speaker_id"])

    def test_legacy_migration_unrelated_revision_and_conflict(self):
        self.ops.text_set(self.payload(self.a, "第一句"))
        original = self.root / "land_voicepack.json"
        prior = original.read_bytes()
        audio_state_migration.ensure(self.root)
        a = self.payload(self.a, "甲再次编辑")
        b = self.payload(self.b, "乙独立台词")
        self.assertEqual(a["expected_text"], "第一句")
        self.assertEqual(b["expected_source_speaker_id"], "B")
        with patch.object(land, "_view", side_effect=AssertionError("no path projection")), \
                patch.object(land, "split_land_document", side_effect=AssertionError("no full save")):
            saved = self.ops.text_set(a)
            other = self.ops.text_set(b)
        self.assertEqual(other["revision"], saved["revision"] + 1)
        self.assertEqual(original.read_bytes(), prior)
        self.assertEqual(self.payload(self.b, "")["expected_text"], "乙独立台词")
        for wrong in [dict(a, text="过时"), dict(b, text="过时", expected_source_speaker_id="A"),
                      dict(item_id=self.a, text="旧客户端", expected_revision=a["expected_revision"])]:
            with self.assertRaises(ProjectOpsError) as error:
                self.ops.text_set(wrong)
            self.assertEqual(error.exception.code, "land_revision_stale")
            self.assertEqual(error.exception.params["current"], other["revision"])
        self.assertEqual(self.payload(self.a, "")["expected_text"], "甲再次编辑")

    def test_lock_wait_is_async_and_session_is_frozen(self):
        audio_state_migration.ensure(self.root)
        app = QCoreApplication.instance() or QCoreApplication([])
        request = self.payload(self.a, "只属于甲")
        entered, released = threading.Event(), threading.Event()

        def hold():
            with land.source_guard(self.root):
                entered.set()
                released.wait(4)

        waiter = threading.Thread(target=hold)
        waiter.start()
        answers = []
        try:
            self.assertTrue(entered.wait(2))
            self.ops.text_set(request, reply=lambda result, err: answers.append((result, err)))
            self.assertTrue(waiter.is_alive())
            self.assertFalse(answers)
            self.session["speaker_id"] = "B"
        finally:
            released.set()
            waiter.join()
        end = time.monotonic() + 5
        while not answers and time.monotonic() < end:
            app.processEvents()
            time.sleep(.005)
        self.assertIsNone(answers[0][1])
        self.assertEqual(self.payload(self.a, "")["expected_text"], "只属于甲")
        with self.assertRaises(ProjectOpsError):
            self.ops.text_set(request)

    def test_sql_abort_and_json_swap_failure_preserve_authority(self):
        audio_state_migration.ensure(self.root)
        request = self.payload(self.a, "不应写入")
        path = land.land_lyrics_path(self.root)
        prior = read_json(path)
        real = audio_state.transaction

        @contextmanager
        def fail_after_swap(project):
            with real(project) as db:
                yield db
                if not path.with_suffix(".text-rollback").exists():
                    return
                self.assertNotEqual(read_json(path), prior)
                raise sqlite3.OperationalError("test commit failure")

        original_replace = land.os.replace

        def fail_swap(src, dst):
            if Path(dst) == path:
                raise OSError("test replace failure")
            original_replace(src, dst)

        for failure in (patch.object(audio_state, "transaction", fail_after_swap),
                        patch.object(land.os, "replace", fail_swap)):
            with failure, self.assertRaises(ProjectOpsError):
                self.ops.text_set(request)
            self.assertEqual(self.payload(self.a, request["text"]), request)
            self.assertEqual(read_json(path), prior)
            self.assertFalse(path.with_suffix(".text-rollback").exists())
        self.assertEqual(self.ops.text_set(request)["revision"], request["expected_revision"] + 1)
