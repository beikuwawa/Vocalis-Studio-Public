"""Only previously approved update mirrors can acquire a new file identity."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave

from voicepack_backend import patch_results


class CopiedUpdateTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.root = Path(stack.enter_context(TemporaryDirectory())).resolve()
        self.db = sqlite3.connect(":memory:")
        stack.callback(self.db.close)
        patch_results.schema(self.db)
        self.source = self.root / "input.wav"
        with wave.open(str(self.source), "wb") as audio:
            audio.setparams((1, 2, 48000, 4800, "NONE", ""))
            audio.writeframes(bytes(9600))
        self.batch = patch_results.Batch(self.db, self.root, {"name": "work", "audioDir": str(self.root)},
                                         lambda: False, self.root, stack)
        self.names = ["Assets/A/voice.wav", "Assets/B/voice.wav"]
        self.files = [self.batch.work / "all" / name for name in self.names]
        for path in self.files:
            path.parent.mkdir(parents=True)
            shutil.copy2(self.source, path)
        self.row = dict(id="slot", name="voice.wav", category="vws", status="matched", version="v1",
                        destinations=self.names, source=self.source.name, source_size=self.source.stat().st_size,
                        source_mtime_ns=self.source.stat().st_mtime_ns)

    def approve(self):
        outputs = {name: patch_results._stamp(path) for name, path in zip(self.names, self.files)}
        self.db.execute("INSERT INTO acceptance VALUES ('slot', NULL, 'v1', ?, '', 0, 'v1', 0)",
                        (json.dumps(outputs),))

    def replace_first(self, *, altered=False):
        path = self.files[0]
        temporary = self.root / "new.wav"
        shutil.copy2(path, temporary)
        if altered:
            data = bytearray(temporary.read_bytes())
            data[-1] ^= 1
            temporary.write_bytes(data)
            os.utime(temporary, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns))
        temporary.replace(path)

    def test_only_moved_mirror_checked_once(self):
        self.approve()
        self.replace_first()
        with patch.object(patch_results, "file_hash", wraps=patch_results.file_hash) as digest:
            self.batch.apply(self.row, "open")
            self.assertTrue(self.row["passed"])
            self.assertFalse(self.batch.changed)
            self.assertCountEqual([c.args[0] for c in digest.call_args_list], [self.files[0], self.source])
            digest.reset_mock()
            self.batch.apply(self.row, "open")
            digest.assert_not_called()

    def test_same_size_replacement_does_not_gain_ownership(self):
        self.approve()
        self.replace_first(altered=True)
        self.assert_protected()

    def test_unknown_mirror_cannot_be_adopted_even_if_bytes_match(self):
        self.assert_protected()

    def assert_protected(self):
        original = self.files[0].read_bytes()
        self.batch.apply(self.row, "open")
        self.assertTrue(self.row["todo"])
        self.assertIn("未覆盖", self.row["reason"])
        self.assertEqual(original, self.files[0].read_bytes())
