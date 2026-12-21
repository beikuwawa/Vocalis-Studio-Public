"""Epoch inference exports and recoverable selection; uses temporary files only."""
import ast
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from voicepack_backend.app_settings import AppSettingsStore, AppSettingsError
from voicepack_backend.overlay import patched_source
from voicepack_backend.project_paths import trained_export_directory
from voicepack_backend.training_weights import (
    candidate_inventory, freeze_weight_policy, retain_candidates,
    save_gpt_candidate, save_sovits_candidate, should_save_inference,
)


class TrainingWeightTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.request = {"task_id": "weight-task", "kind": "sovits_train", "gsv_version": "v4",
                        "project_path": str(self.root), "speaker_id": "speaker",
                        "parameters": {"weight_save_policy": freeze_weight_policy({"mode": "manual"}, 4, 2)}}
        self.task = self.root / "task"
        self.task.mkdir()
        self.exports = trained_export_directory(self.request)
        self.exports.mkdir(parents=True)

    def test_exact_epoch_and_legacy_selection(self):
        self.assertIsNone(freeze_weight_policy(None, 20, 10))
        policy = freeze_weight_policy({"mode": "auto"}, 20, 10)
        self.assertEqual(policy["epochs"], [10, 20])
        self.assertEqual(policy["save_every"], 10)
        with patch.dict(os.environ, {"VOICEWT_WEIGHT_SAVE_POLICY": json.dumps(policy)}):
            self.assertEqual([i for i in range(1, 21) if should_save_inference(i, 20, False)], [10, 20])
        manual = freeze_weight_policy({"mode": "manual"}, 20, 10)
        self.assertEqual(manual["epochs"], [10, 20])
        with patch.dict(os.environ, {"VOICEWT_WEIGHT_SAVE_POLICY": json.dumps(manual)}):
            self.assertEqual([i for i in range(1, 21) if should_save_inference(i, 20, False)], list(range(1, 21)))
        self.assertEqual(freeze_weight_policy({"mode": "auto"}, 23, 10)["epochs"], [10, 20, 23])
        with patch.dict(os.environ, {"VOICEWT_WEIGHT_SAVE_POLICY": ""}):
            self.assertFalse(should_save_inference(3, 10, False))
            self.assertTrue(should_save_inference(5, 10, True))

    def test_settings_roundtrip_and_missing_key_preserves_policy(self):
        store = AppSettingsStore(self.root / "settings")
        self.assertNotIn("training_weight_policy", store.load())
        store.save_training_presets({}, expected_revision=0, weight_policy={"mode": "auto"})
        store.save_training_presets({}, expected_revision=1)
        saved = AppSettingsStore(store.directory).load()
        self.assertEqual(saved["training_weight_policy"], {"mode": "auto"})
        before = store.path.read_bytes()
        with self.assertRaises(AppSettingsError):
            store.save_training_presets({}, expected_revision=2, weight_policy={"mode": "unsupported"})
        self.assertEqual(store.path.read_bytes(), before)

    def test_real_save_callbacks_record_only_actual_exports(self):
        def sovits_save(data, name, epoch, steps, hps, **kwargs):
            (Path(hps.save_weight_dir) / (name + ".pth")).write_bytes(data)
            return "Success."
        def gpt_save(data, path):
            Path(path).write_bytes(data)
        journal = self.task / "inference_weights.jsonl"
        env = {"VOICEWT_WEIGHT_MANIFEST": str(journal), "VOICEWT_WEIGHT_EXPORT_ROOT": str(self.exports),
               "VOICEWT_TRAINING_TASK_ID": self.request["task_id"]}
        with patch.dict(os.environ, env):
            save_sovits_candidate(sovits_save, b"dummy inference", "epoch1", 1, 38,
                                  SimpleNamespace(save_weight_dir=str(self.exports)), model_version="v4")
            save_gpt_candidate(gpt_save, 2, 76, b"dummy inference", self.exports / "epoch2.ckpt")
        rows = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(r["epoch"], r["global_step"]) for r in rows], [(1, 38), (2, 76)])
        self.assertTrue(all(Path(r["path"]).is_file() for r in rows))

    def _candidate_files(self, epochs=(1, 2, 4)):
        records = []
        for epoch in epochs:
            path = self.exports / ("epoch%d.pth" % epoch)
            path.write_bytes(b"dummy inference " + bytes([epoch]))
            records.append({"task_id": self.request["task_id"], "kind": self.request["kind"], "epoch": epoch,
                            "path": str(path), "final": epoch == 4})
        return records, {"validated": True, "model_records": records, "final_export": records[-1]["path"]}

    def test_confirmed_delete_is_task_scoped_and_keeps_existing_recovery(self):
        records, result = self._candidate_files()
        checkpoint = self.exports.parent / "resume.pth"
        checkpoint.write_bytes(b"resume unchanged")
        unrelated = self.exports / "unregistered.pth"
        unrelated.write_bytes(b"unregistered unchanged")
        recovery = self.task / "weight_recovery/old-receipt/old.pth"
        recovery.parent.mkdir(parents=True)
        recovery.write_bytes(b"old recovery untouched")
        rows = candidate_inventory(self.request, self.task, result)
        self.assertEqual([row["epoch"] for row in rows if row["protected"]], [2, 4])
        keep = [row["id"] for row in rows if row["protected"]]
        with self.assertRaises(ValueError):
            retain_candidates(self.request, self.task, result, keep, protected_paths=[])
        self.assertTrue(all(Path(record["path"]).is_file() for record in records))
        self.assertFalse((self.task / "weight_selection.json").exists())
        with self.assertRaises(ValueError):
            retain_candidates(self.request, self.task, result, keep, protected_paths=[records[0]["path"]],
                              confirm_permanent_delete=True)
        with self.assertRaises(ValueError):
            retain_candidates(self.request, self.task, result, [rows[-1]["id"]], protected_paths=[],
                              confirm_permanent_delete=True)
        receipt = retain_candidates(self.request, self.task, result, keep, protected_paths=[],
                                    confirm_permanent_delete=True)
        self.assertEqual([row["epoch"] for row in receipt["deleted"]], [1])
        self.assertEqual(receipt["failed"], [])
        self.assertFalse(Path(records[0]["path"]).exists())
        self.assertTrue(Path(records[-1]["path"]).is_file())
        self.assertEqual(checkpoint.read_bytes(), b"resume unchanged")
        self.assertEqual(unrelated.read_bytes(), b"unregistered unchanged")
        self.assertEqual(recovery.read_bytes(), b"old recovery untouched")
        reopened = candidate_inventory(self.request, self.task, result)
        self.assertEqual([r["epoch"] for r in reopened if r["exists"]], [2, 4])
        self.assertEqual([r["epoch"] for r in reopened if r["retained"]], [2, 4])
        self.assertEqual(candidate_inventory(self.request, self.task, {"loss": {"epochs": [1, 2, 3]}}), [])

    def test_confirmed_hand_kept_candidate_is_protected_on_reopen(self):
        records, result = self._candidate_files()
        rows = candidate_inventory(self.request, self.task, result)
        receipt = retain_candidates(self.request, self.task, result, [row["id"] for row in rows], protected_paths=[])
        self.assertEqual(receipt["deleted"], [])
        reopened = candidate_inventory(self.request, self.task, result)
        self.assertTrue(all(row["retained"] and row["protected"] for row in reopened))
        self.assertEqual([row["epoch"] for row in reopened if row["planned"]], [2, 4])
        self.assertEqual([row["epoch"] for row in reopened if row["exists"] and not row["planned"]], [1])
        with self.assertRaises(ValueError):
            retain_candidates(self.request, self.task, result, [rows[1]["id"], rows[2]["id"]], protected_paths=[],
                              confirm_permanent_delete=True)
        self.assertTrue(all(Path(record["path"]).is_file() for record in records))

    @unittest.skipUnless(os.name == "nt", "Windows file-sharing behavior")
    def test_windows_locked_file_reports_partial_delete_without_hiding_failure(self):
        import ctypes
        from ctypes import wintypes
        self.request["parameters"]["weight_save_policy"] = freeze_weight_policy({"mode": "manual"}, 4, 4)
        records, result = self._candidate_files((1, 2, 3, 4))
        create = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
        create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                           wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        create.restype = wintypes.HANDLE
        close = ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle
        close.argtypes = [wintypes.HANDLE]
        close.restype = wintypes.BOOL
        handle = create(records[1]["path"], 0x80000000, 1, None, 3, 0, None)
        self.assertNotEqual(handle, wintypes.HANDLE(-1).value)
        try:
            receipt = retain_candidates(self.request, self.task, result, [self.request["task_id"] + ":4"],
                                        protected_paths=[], confirm_permanent_delete=True)
        finally:
            close(handle)
        self.assertEqual([row["epoch"] for row in receipt["deleted"]], [1, 3])
        self.assertEqual([row["epoch"] for row in receipt["failed"]], [2])
        self.assertTrue(receipt["failed"][0]["error"])
        self.assertTrue(Path(records[1]["path"]).is_file())
        self.assertTrue(Path(records[3]["path"]).is_file())
        self.assertFalse(Path(records[0]["path"]).exists())
        self.assertFalse(Path(records[2]["path"]).exists())
        persisted = json.loads((self.task / "weight_selection.json").read_text(encoding="utf-8"))
        self.assertEqual(persisted["last_cleanup"]["state"], "partial")
        self.assertEqual(set(persisted["deleted"]), {self.request["task_id"] + ":1", self.request["task_id"] + ":3"})

    def test_audited_local_overlay_export_condition_independent_of_resume_cadence(self):
        repo = Path(__file__).resolve().parents[1]
        roots = [repo / "tool/gsv", repo / "tool/gsv/bundles/official-v5-a3035089"]
        checked = 0
        for root in roots:
            for relative in ("GPT_SoVITS/s1_train.py", "GPT_SoVITS/s2_train.py", "GPT_SoVITS/s2_train_v3_lora.py"):
                path = root / relative
                if not path.is_file():
                    continue
                transformed = patched_source(relative, path.read_text(encoding="utf-8-sig"), repo / "tool/gsv", strict_training=True)
                tree = ast.parse(transformed)
                parent = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
                policies = [node for node in ast.walk(tree) if isinstance(node, ast.If)
                            and any(isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                                    and call.func.id == "should_save_inference" for call in ast.walk(node.test))]
                self.assertEqual(len(policies), 1, str(path))
                policy_node = policies[0]
                ancestor = parent[policy_node]
                if relative.endswith("s1_train.py"):
                    self.assertIsInstance(ancestor, ast.If)
                    self.assertIn("_should_save_on_train_epoch_end", ast.unparse(ancestor.test))
                else:
                    self.assertIsInstance(ancestor, ast.FunctionDef)
                condition = compile(ast.Expression(policy_node.test), str(path), "eval")
                selected = []
                policy = freeze_weight_policy({"mode": "auto"}, 10, 4)
                with patch.dict(os.environ, {"VOICEWT_WEIGHT_SAVE_POLICY": json.dumps(policy)}):
                    for epoch in range(1, 11):
                        context = {"should_save_inference": should_save_inference, "rank": 0, "epoch": epoch,
                                   "hps": SimpleNamespace(train=SimpleNamespace(epochs=10, save_every_epoch=5,
                                                                               if_save_every_weights=True)),
                                   "trainer": SimpleNamespace(current_epoch=epoch - 1),
                                   "self": SimpleNamespace(config={"train": {"epochs": 10}}, _every_n_epochs=5,
                                                           if_save_every_weights=True)}
                        if eval(condition, context):
                            selected.append(epoch)
                self.assertEqual(selected, [4, 8, 10], str(path))
                checked += 1
        if not checked:
            self.skipTest("Local audited GSV sources are not installed")


if __name__ == "__main__":
    unittest.main()
