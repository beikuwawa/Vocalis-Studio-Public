"""Compatibility of legacy IDs and short working directories in both project layouts."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from voicepack_backend import storage
from voicepack_backend.project_paths import speaker_path, trained_export_directory
from voicepack_backend.storage import (
    dataset_directory, dataset_root, iter_dataset_dirs, iter_training_dirs,
    model_root, new_run_directory, training_directory, write_json,
)


class TrainingShortPathTests(unittest.TestCase):
    def test_short_index_is_local_and_revalidates_commits_and_removals(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            a, b = "a" * 32, "b" * 32
            for prefix, marker, key, lookup in (
                ("d", "manifest.json", "dataset_id", dataset_directory),
                ("t", "run.json", "task_id", training_directory),
            ):
                with self.subTest(prefix=prefix):
                    first, second, pending = [root / prefix / name for name in ("0001", "0002", "0003")]
                    other = root / "other" / prefix / "0008"
                    for folder, run_id in ((first, a), (second, b), (other, a)):
                        write_json(folder / marker, {key: run_id})
                    pending.mkdir()
                    with patch.object(storage, "_short_runs", wraps=storage._short_runs) as scans:
                        self.assertEqual(lookup(root, a), first)
                        self.assertEqual(lookup(root, b), second)
                        self.assertEqual(lookup(root / "other", a), other)
                        self.assertEqual(lookup(root, a), first)
                        self.assertEqual(scans.call_count, 2)

                    # A worker finishes a reservation after the first lookup.
                    c = "c" * 32
                    self.assertEqual(lookup(root, c), root / c)
                    (pending / marker).write_text(json.dumps({key: c}), encoding="utf-8")
                    self.assertEqual(lookup(root, c), pending)
                    write_json(pending / marker, {key: a})
                    with self.assertRaisesRegex(ValueError, key):
                        lookup(root, a)
                    (pending / marker).unlink()
                    self.assertEqual(lookup(root, a), first)
                    (first / marker).unlink()
                    self.assertEqual(lookup(root, a), root / a)
                    first.rmdir()
                    self.assertEqual(lookup(root, b), second)
                    write_json(root / b / marker, {key: b})
                    self.assertEqual(lookup(root, b), root / b)

    def test_legacy_coexistence_and_failed_reservation(self):
        for layout in (1, 2):
            with self.subTest(layout=layout), tempfile.TemporaryDirectory(prefix="short's ") as tmp:
                root = Path(tmp).resolve()
                project = {"layout_version": layout, "speakers": [{"id": "spk"}]}
                (root / "project.json").write_text(json.dumps(project), encoding="utf-8")
                request = {"speaker_id": "spk", "project_path": str(root), "gsv_version": "v4",
                           "task_id": "a" * 32, "kind": "gpt_train"}
                for train in (False, True):
                    with self.subTest(training=train):
                        self.check_paths(root, request, layout, train)

    def check_paths(self, root, request, layout, train):
        scope = "training" if train else "formatted"
        prefix = "t" if train else "d"
        key = "task_id" if train else "dataset_id"
        marker = "run.json" if train else "manifest.json"
        directories = iter_training_dirs if train else iter_dataset_dirs
        lookup = training_directory if train else dataset_directory
        version = speaker_path(root, "spk", scope) / "v4"
        old_id = "f" * 32
        original = version / old_id
        original.mkdir(parents=True)
        write_json(original / marker, {"schema_version": 1, key: old_id})
        self.assertEqual(lookup(version, old_id), original)
        self.assertEqual(new_run_directory(request, training=train), version / prefix / "0001")
        self.assertFalse((version / prefix).exists())

        first = new_run_directory(request, training=train, reserve=True)
        write_json(first / marker, {"schema_version": 1, key: request["task_id"], "samples": ["x"] * 12})
        self.assertEqual(first, version / prefix / "0001")
        resolved = model_root(request) if train else dataset_root(request, request["task_id"])
        self.assertEqual(resolved, first)
        if layout == 1 and train:
            self.assertEqual(trained_export_directory(request), first / "exports")

        failed = new_run_directory(request, training=train, reserve=True)
        self.assertEqual(failed.name, "0002")
        self.assertEqual(set(directories(version)), {first, original})
        failed.rmdir()
        (version / prefix / "0003").mkdir()
        later = new_run_directory(request, training=train, reserve=True)
        self.assertEqual(later.name, "0004")
        write_json(later / marker, {key: "c" * 32, "schema_version": 1})
        self.assertEqual(lookup(version, "c" * 32), later)
        self.assertEqual(lookup(version, request["task_id"]), first)
        self.assertEqual(lookup(version, old_id), original)
        self.assertEqual(set(directories(version)), {first, original, later})
