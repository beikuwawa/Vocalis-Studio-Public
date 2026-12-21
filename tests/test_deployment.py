"""Deployment integrity/resume tests with tiny local fixtures, no network."""

import hashlib
import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import deployment as deploy
from voicepack_backend.storage import file_hash, object_hash


def identity(contents):
    return {"size": len(contents), "sha256": hashlib.sha256(contents).hexdigest(),
            "git_blob": hashlib.sha1(("blob %s\0" % len(contents)).encode() + contents).hexdigest()}


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="deployment_fixture_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source bundle"
        self.tool = self.root / "tool"
        self.source.mkdir()
        for relative, contents in {
            "config.py": b"VERSION = 'test_only'\n", "GPT_SoVITS/a.py": b"fixture = 1\n",
            "LICENSE": b"test-only license text", "runtime/python.exe": b"not an executable",
            "runtime/__pycache__/preserved.pyc": b"runtime cache must be retained",
            "runtime/nested/weight.json": b"nested runtime resources are retained",
            "logs/user.log": b"excluded", "output/private.wav": b"excluded",
            "TEMP/user.tmp": b"excluded", "__pycache__/excluded.pyc": b"excluded",
            "GPT_weights_v4/user.pth": b"excluded", "SoVITS_weights_v2/user.pth": b"excluded",
            ".git/config": b"excluded", "weight.json": b"excluded user recent model config",
            ".gitignore": b"must retain repository ignore file",
        }.items():
            path = self.source / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(contents)
        pth = self.source / deploy.USERS_PTH
        pth.parent.mkdir(parents=True, exist_ok=True)
        pth.write_text("\n".join(str((pth.parent / path).resolve()) for path in deploy.USERS_PATHS) + "\n", encoding="utf-8")
        self.source_pth = pth.read_bytes()
        (self.source / "runtime/empty_cache").mkdir()
        files = {name: file_hash(self.source / name) for name in ("config.py", "GPT_SoVITS/a.py")}
        self.baseline = self.root / "test_only_baseline.json"
        self.baseline.write_text(json.dumps({"bundle": "test_only_bundle", "files": files}), encoding="utf-8")
        self.baseline_files = files
        # A pristine copy: publish_extracted consumes its source, so a test that needs a
        # second publish needs a second tree rather than a resurrected one.
        self.source_template = self.root / "source template"
        shutil.copytree(self.source, self.source_template)

    def fresh_source(self, name="second extraction"):
        replay = self.root / name
        shutil.copytree(self.source_template, replay)
        return replay

    def copy(self, progress=None):
        return deploy.copy_gsv(self.source, self.tool, self.baseline, progress)

    def publish(self, progress=None):
        return deploy.publish_extracted(self.source, self.tool, self.baseline, progress)

    def interrupt(self):
        def stop(event):
            if event["phase"] == "copy" and event["completed"] == 3:
                raise RuntimeError("test interrupted copy")
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            self.copy(stop)

    def test_copy_preserves_runtime_and_patches_only_target_pth_with_full_manifest(self):
        manifest = self.copy()
        target = self.tool / "gsv"
        self.assertEqual(manifest["status"], "published")
        self.assertFalse((self.tool / ".gsv-staging").exists())
        for relative in ("runtime/__pycache__/preserved.pyc", "runtime/nested/weight.json", ".gitignore"):
            self.assertEqual((target / relative).read_bytes(), (self.source / relative).read_bytes())
        self.assertTrue((target / "runtime/empty_cache").is_dir())
        for name in ("logs", "output", "TEMP", "__pycache__", "GPT_weights_v4", "SoVITS_weights_v2", ".git", "weight.json"):
            self.assertFalse((target / name).exists())
        self.assertEqual((target / deploy.USERS_PTH).read_text().splitlines(), list(deploy.USERS_PATHS))
        self.assertEqual((self.source / deploy.USERS_PTH).read_bytes(), self.source_pth)
        patched = manifest["files"][deploy.USERS_PTH]
        self.assertEqual(patched["source_sha256"], hashlib.sha256(self.source_pth).hexdigest())
        self.assertNotEqual(patched["sha256"], patched["source_sha256"])
        self.assertEqual(manifest["source_fingerprint"], object_hash(self.baseline_files))
        actual, _ = deploy._inventory(target)
        self.assertEqual(set(actual), set(manifest["files"]))
        for relative, entry in manifest["files"].items():
            self.assertEqual(entry["source_relative"], relative)
            self.assertEqual(entry["sha256"], file_hash(target / relative))

    def test_interrupted_copy_resumes_verified_files_and_repairs_corrupt_staging(self):
        self.interrupt()
        stage = self.tool / ".gsv-staging"
        self.assertTrue(stage.is_dir())
        self.assertFalse((self.tool / "gsv").exists())
        journal = self.tool / ".gsv-copy-journal.jsonl"
        previous = [json.loads(line) for line in journal.read_text().splitlines()][1:]
        corrupted = previous[0]["relative"]
        (stage / corrupted).write_bytes(b"corrupt staging")
        events = []
        manifest = self.copy(events.append)
        self.assertGreaterEqual(sum(event["phase"] == "reused" for event in events), 2)
        self.assertEqual((self.tool / "gsv" / corrupted).read_bytes(), (self.source / corrupted).read_bytes())
        self.assertEqual(manifest["status"], "published")

    def test_truncated_last_journal_record_recovers_without_losing_valid_entries(self):
        self.interrupt()
        with (self.tool / ".gsv-copy-journal.jsonl").open("ab") as handle:
            handle.write(b'{"relative":')
        events = []
        self.copy(events.append)
        self.assertGreaterEqual(sum(event["phase"] == "reused" for event in events), 3)

    def test_baseline_change_and_escape_are_rejected_before_publish(self):
        (self.source / "config.py").write_bytes(b"changed audited source")
        with self.assertRaisesRegex(deploy.DeploymentError, "源码基线"):
            self.copy()
        self.assertFalse((self.tool / "gsv").exists())
        foreign = self.root / "outside.py"
        foreign.write_bytes(b"outside baseline")
        self.baseline.write_text(json.dumps({"files": {"../outside.py": file_hash(foreign)}}))
        with self.assertRaisesRegex(deploy.DeploymentError, "源码基线"):
            self.copy()

    def test_existing_target_is_verified_and_never_silently_replaced(self):
        manifest = self.copy()
        self.assertEqual(self.copy()["files"], manifest["files"])
        target = self.tool / "gsv/config.py"
        target.write_bytes(b"corrupted target")
        with self.assertRaisesRegex(deploy.DeploymentError, "字节校验"):
            self.copy()
        self.assertEqual(target.read_bytes(), b"corrupted target")
        (self.tool / "component_manifest.json").unlink()
        with self.assertRaisesRegex(deploy.DeploymentError, "拒绝覆盖"):
            self.copy()

    def test_unknown_staging_files_and_unexpected_pth_are_not_published(self):
        stage = self.tool / ".gsv-staging"
        stage.mkdir(parents=True)
        (stage / "unexpected_user_file").write_bytes(b"do not delete")
        with self.assertRaisesRegex(deploy.DeploymentError, "额外文件"):
            self.copy()
        self.assertEqual((stage / "unexpected_user_file").read_bytes(), b"do not delete")
        (self.source / deploy.USERS_PTH).write_text("import os\n")
        with self.assertRaisesRegex(deploy.DeploymentError, "users.pth"):
            self.copy()
        self.assertFalse((self.tool / "gsv").exists())

    def test_publish_after_staging_failure_keeps_tree_and_journal_and_resumes(self):
        # publish_extracted consumes the extraction, so an interruption used to leave an
        # unclaimed staging tree: the 8.84 GB was kept but every retry refused it.
        pth = self.source / deploy.USERS_PTH
        audited = pth.read_text(encoding="utf-8").splitlines()
        pth.write_text("\n".join(audited[:4]) + "\n", encoding="utf-8", newline="\n")
        stage = self.tool / ".gsv-staging"
        with self.assertRaises(deploy.DeploymentError) as caught:
            self.publish()
        message = str(caught.exception)
        self.assertIn("users.pth", message)  # the original reason still reaches the user
        self.assertIn(str(stage), message)
        self.assertIn("重跑安装会从该暂存继续", message)
        self.assertFalse(self.source.exists())
        self.assertTrue(stage.is_dir())
        self.assertFalse((self.tool / "gsv").exists())
        self.assertFalse((self.tool / "component_manifest.json").exists())
        journal = deploy.interrupted_publish(self.tool, self.source)
        self.assertEqual(journal["status"], "staged")
        self.assertEqual(journal["source"], str(self.source.resolve()))
        self.assertEqual(journal["stage"], str(stage.resolve()))
        self.assertEqual(journal["baseline_path"], str(self.baseline))
        self.assertEqual(journal["source_fingerprint"], object_hash(self.baseline_files))
        self.assertEqual(journal["owner_pid"], os.getpid())
        self.assertFalse(journal["users_pth_rewritten"])
        self.assertIsNone(journal["users_pth_sha256"])
        self.assertTrue(journal["pruned"])
        # The crash window between the move and the "staged" write: a "moving" journal plus
        # an existing stage is still resumable, and the stage promotes the status itself.
        deploy.write_json(self.tool / deploy.JOURNAL_NAME, dict(journal, status="moving"))
        with self.assertRaisesRegex(deploy.DeploymentError, "users.pth"):
            self.publish()
        promoted = deploy.interrupted_publish(self.tool, self.source)
        self.assertEqual(promoted["status"], "staged")
        self.assertFalse(promoted["users_pth_rewritten"])
        self.assertTrue(stage.is_dir())
        # Repair the staged tree and re-run the same call: it continues from the journal,
        # so the rename is not repeated and the recorded prune is not re-run either. The
        # resume replays the prune as one event and leaves the staged tree exactly as the
        # journal describes it.
        (stage / deploy.USERS_PTH).write_text("\n".join(audited) + "\n", encoding="utf-8", newline="\n")
        (stage / "logs").mkdir()
        (stage / "logs/resume_marker.log").write_bytes(b"created after the interruption")
        events = []
        manifest = self.publish(events.append)
        target, phases = self.tool / "gsv", [event["phase"] for event in events]
        self.assertEqual(phases.count("adopted"), 1)
        self.assertEqual(phases.count("pruned"), 1)
        self.assertEqual((target / "logs/resume_marker.log").read_bytes(), b"created after the interruption")
        self.assertIn("logs/resume_marker.log", manifest["files"])
        self.assertEqual(manifest["status"], "published")
        self.assertEqual((target / deploy.USERS_PTH).read_text().splitlines(), list(deploy.USERS_PATHS))
        self.assertEqual(manifest["source_fingerprint"], object_hash(self.baseline_files))
        actual, _ = deploy._inventory(target)
        self.assertEqual(set(actual), set(manifest["files"]))
        for name in ("output", "TEMP", "__pycache__", ".git", "weight.json"):
            self.assertFalse((target / name).exists())
        self.assertIsNone(deploy.interrupted_publish(self.tool))
        self.assertFalse((self.tool / deploy.JOURNAL_NAME).exists())

    def test_publish_renamed_without_manifest_resumes_and_rebuilds_the_receipt(self):
        stage, target = self.tool / ".gsv-staging", self.tool / "gsv"
        real_rename = os.rename

        def fail_into_place(left, right):
            if str(right) == str(target):
                raise OSError(17, "test injected landing rename failure")
            return real_rename(left, right)

        with patch.object(deploy.os, "rename", side_effect=fail_into_place):
            with self.assertRaises(deploy.DeploymentError) as caught:
                self.publish()
        message = str(caught.exception)
        self.assertIn("test injected landing rename failure", message)
        self.assertIn(str(stage), message)
        self.assertIn("重跑安装会从该暂存继续", message)
        self.assertFalse(target.exists())
        self.assertTrue(stage.is_dir())
        journal = deploy.interrupted_publish(self.tool, self.source)
        self.assertEqual(journal["status"], "renamed")
        self.assertTrue(journal["users_pth_rewritten"])
        self.assertEqual(journal["users_pth_sha256"],
                         hashlib.sha256(("\n".join(deploy.USERS_PATHS) + "\n").encode("utf-8")).hexdigest())
        # rename restored: the same call finishes from the journal instead of refusing
        manifest = self.publish()
        self.assertTrue(target.is_dir())
        self.assertFalse(stage.exists())
        self.assertEqual(manifest["status"], "published")
        self.assertEqual((self.tool / "component_manifest.json").is_file(), True)
        self.assertIsNone(deploy.interrupted_publish(self.tool))
        self.assertEqual(set(manifest["files"]), set(deploy._inventory(target)[0]))
        # The other half of the window: the rename landed but the manifest write did not.
        (self.tool / "component_manifest.json").unlink()
        # Without a matching journal that is still the old conservative refusal: a target
        # this tool cannot account for is never overwritten.
        deploy.write_json(self.tool / deploy.JOURNAL_NAME,
                          dict(journal, source=str((self.root / "other source").resolve())))
        with self.assertRaisesRegex(deploy.DeploymentError, "拒绝覆盖"):
            self.publish()
        self.assertFalse((self.tool / "component_manifest.json").exists())
        deploy.write_json(self.tool / deploy.JOURNAL_NAME, journal)
        repaired = self.publish()
        self.assertEqual(repaired["status"], "published")
        self.assertEqual(repaired["component"], "gsv")
        self.assertEqual(repaired["source_fingerprint"], object_hash(self.baseline_files))
        self.assertEqual(repaired["files"], manifest["files"])
        self.assertEqual(deploy.read_json(self.tool / "component_manifest.json"), repaired)
        self.assertIsNone(deploy.interrupted_publish(self.tool))
        self.assertFalse((self.tool / deploy.JOURNAL_NAME).exists())

    def interrupt_after_the_move(self):
        """Publish until it dies just after the rename into staging.

        The audited users.pth is replaced by four lines, so the failure happens
        after the tree is staged and after the journal says "staged": stage, journal and the
        consumed source are left exactly as an interrupted real install leaves them.
        """
        pth = self.source / deploy.USERS_PTH
        audited = pth.read_text(encoding="utf-8").splitlines()
        pth.write_text("\n".join(audited[:4]) + "\n", encoding="utf-8", newline="\n")
        with self.assertRaises(deploy.DeploymentError):
            self.publish()
        return audited

    def test_a_journal_whose_trees_are_gone_is_cleared_and_the_next_run_publishes(self):
        # The dead end this used to be: antivirus or a hand removed the staging directory
        # and the target together, the journal still claimed them, and every retry -- here
        # and through the installer, which adopts whatever the journal says -- failed the
        # same bare "源目录无效" without ever reaching a re-extract.
        stage = self.tool / ".gsv-staging"
        self.interrupt_after_the_move()
        self.assertTrue(stage.is_dir())
        shutil.rmtree(stage)
        journal_path = self.tool / deploy.JOURNAL_NAME
        self.assertTrue(journal_path.is_file())
        with self.assertRaisesRegex(deploy.DeploymentError, "源目录无效") as caught:
            self.publish()
        message = str(caught.exception)
        self.assertIn(deploy.JOURNAL_NAME, message)  # the log is named, not a mystery state
        self.assertIn("重新运行安装会重新解压", message)
        self.assertFalse(journal_path.exists())
        self.assertIsNone(deploy.interrupted_publish(self.tool))
        self.assertFalse(stage.exists())
        self.assertFalse((self.tool / "gsv").exists())
        # Cleared, the same tool directory takes a fresh extraction normally.
        manifest = deploy.publish_extracted(self.fresh_source(), self.tool, self.baseline)
        self.assertEqual(manifest["status"], "published")
        self.assertTrue((self.tool / "gsv").is_dir())
        self.assertFalse(journal_path.exists())

    def test_a_journal_naming_a_source_in_a_different_case_still_matches(self):
        # Windows does not care about path case and resolve() cannot fix a spelling for a
        # path that no longer exists, so a re-typed source used to miss the journal and the
        # staged tree was then refused as somebody else's staging directory.
        audited = self.interrupt_after_the_move()
        recorded = str(self.source.resolve())
        retyped = Path(recorded.upper())
        self.assertNotEqual(str(retyped), recorded)
        journal = deploy.interrupted_publish(self.tool, retyped)
        self.assertIsNotNone(journal)
        self.assertEqual(journal["status"], "staged")
        stage = self.tool / ".gsv-staging"
        (stage / deploy.USERS_PTH).write_text("\n".join(audited) + "\n", encoding="utf-8", newline="\n")
        manifest = deploy.publish_extracted(retyped, self.tool, self.baseline)
        self.assertEqual(manifest["status"], "published")
        self.assertTrue((self.tool / "gsv").is_dir())
        self.assertFalse(stage.exists())

    def test_the_shared_resumability_rule_only_answers_for_trees_that_exist(self):
        stage, target = self.tool / ".gsv-staging", self.tool / "gsv"
        record = {"stage": str(stage), "target": str(target)}
        for status in deploy.PUBLISH_STATUSES:
            self.assertFalse(deploy.publish_journal_resumable(dict(record, status=status)))
        stage.mkdir(parents=True)
        for status in ("moving", "staged", "renamed"):
            self.assertTrue(deploy.publish_journal_resumable(dict(record, status=status)))
        shutil.rmtree(stage)
        target.mkdir()
        # "renamed" may also mean only the receipt is missing, so the target proves it; the
        # other two statuses never claim a target as their own evidence.
        self.assertTrue(deploy.publish_journal_resumable(dict(record, status="renamed")))
        for status in ("moving", "staged"):
            self.assertFalse(deploy.publish_journal_resumable(dict(record, status=status)))
        # A record that lost its paths proves nothing, whatever its status claims.
        for status in deploy.PUBLISH_STATUSES:
            self.assertFalse(deploy.publish_journal_resumable({"status": status}))
        self.assertFalse(deploy.publish_journal_resumable({}))
        self.assertFalse(deploy.publish_journal_resumable({"status": "renamed", "target": ""}))
        self.assertFalse(deploy.publish_journal_resumable(dict(record, status="published")))

    def test_the_journal_lives_until_the_manifest_has_landed(self):
        # Forgetting the journal early would turn the window between the final rename and
        # the receipt into "target without a manifest, refused", so the delete has to be the
        # last destructive step.
        journal_path = self.tool / deploy.JOURNAL_NAME
        manifest_path = (self.tool / "component_manifest.json").resolve()
        real_write = deploy.write_json
        journal_alive_at_receipt = []

        def spy(path, value):
            if Path(path).resolve() == manifest_path:
                journal_alive_at_receipt.append(journal_path.is_file())
            return real_write(path, value)

        with patch.object(deploy, "write_json", spy):
            self.publish()
        self.assertTrue(journal_alive_at_receipt)
        self.assertTrue(all(journal_alive_at_receipt))
        self.assertFalse(journal_path.exists())

    def test_rebuilding_the_receipt_revalidates_every_audited_source_file(self):
        # A "renamed" journal plus a target in that place is not ownership proof on its own:
        # _manifest_from_journal must hash the whole audited baseline before writing a receipt.
        target = self.tool / "gsv"
        real_rename = os.rename

        def fail_into_place(left, right):
            if str(right) == str(target):
                raise OSError(17, "test injected landing rename failure")
            return real_rename(left, right)

        with patch.object(deploy.os, "rename", side_effect=fail_into_place):
            with self.assertRaises(deploy.DeploymentError):
                self.publish()
        journal = deploy.interrupted_publish(self.tool, self.source)
        self.assertEqual(journal["status"], "renamed")
        # The rename recovered, then the receipt was deleted and the tree quietly changed.
        deploy.publish_extracted(self.source, self.tool, self.baseline)
        (self.tool / "component_manifest.json").unlink()
        deploy.write_json(self.tool / deploy.JOURNAL_NAME, journal)
        (target / "config.py").write_bytes(b"somebody else sits here")
        with self.assertRaisesRegex(deploy.DeploymentError, "源码基线校验失败：config.py"):
            self.publish()
        self.assertFalse((self.tool / "component_manifest.json").exists())
        self.assertEqual((target / "config.py").read_bytes(), b"somebody else sits here")

    def test_the_rejection_messages_name_the_journal(self):
        # Three refusals read as "there is a directory in the way" while a log file decides
        # the question, so the file has to appear in the message.
        stage = self.tool / ".gsv-staging"
        stage.mkdir(parents=True)
        with self.assertRaisesRegex(deploy.DeploymentError, "暂存目录已存在，未覆盖") as caught:
            self.publish()
        self.assertIn(deploy.JOURNAL_NAME, str(caught.exception))
        shutil.rmtree(stage)
        self.publish()
        (self.tool / "component_manifest.json").unlink()
        target = self.tool / "gsv"
        deploy.write_json(self.tool / deploy.JOURNAL_NAME, {
            "schema_version": 1, "status": "staged", "source": str(self.source.resolve()),
            "stage": str(stage), "target": str(target),
            "source_fingerprint": object_hash(self.baseline_files), "baseline_path": str(self.baseline),
            "users_pth_rewritten": False, "users_pth_sha256": None, "pruned": [],
            "owner_pid": os.getpid(), "started_at": "2026-01-01T00:00:00+00:00"})
        with self.assertRaisesRegex(deploy.DeploymentError, "拒绝覆盖") as caught:
            self.publish()
        self.assertIn(deploy.JOURNAL_NAME, str(caught.exception))

    def test_a_staged_pth_that_disagrees_with_the_journal_names_the_journal(self):
        # The third refusal: the resume is proven (the staged tree is there) but the tree
        # contradicts what the journal says it already did to it.
        stage, target = self.tool / ".gsv-staging", self.tool / "gsv"
        self.publish()
        # Re-open the interruption the way it really looks: the tree is staged again, the
        # journal insists its users.pth rewrite landed, and the bytes disagree with it.
        os.rename(str(target), str(stage))
        (self.tool / "component_manifest.json").unlink()
        deploy.write_json(self.tool / deploy.JOURNAL_NAME, {
            "schema_version": 1, "status": "staged", "source": str(self.source.resolve()),
            "stage": str(stage), "target": str(target),
            "source_fingerprint": object_hash(self.baseline_files), "baseline_path": str(self.baseline),
            "users_pth_rewritten": True, "users_pth_sha256": "0" * 64, "pruned": ["logs"],
            "owner_pid": os.getpid(), "started_at": "2026-01-01T00:00:00+00:00"})
        with self.assertRaisesRegex(deploy.DeploymentError, "与中断记录不一致") as caught:
            self.publish()
        self.assertIn(deploy.JOURNAL_NAME, str(caught.exception))
        self.assertTrue(stage.is_dir())
        self.assertFalse(target.exists())

    def test_publish_still_refuses_staging_without_a_matching_journal(self):
        stage, tool = self.tool / ".gsv-staging", self.tool.resolve()
        stage.mkdir(parents=True)
        (stage / "unexpected_user_file").write_bytes(b"do not delete")
        with self.assertRaisesRegex(deploy.DeploymentError, "暂存目录已存在，未覆盖"):
            self.publish()
        self.assertEqual((stage / "unexpected_user_file").read_bytes(), b"do not delete")
        self.assertTrue(self.source.is_dir())
        self.assertFalse((self.tool / "gsv").exists())
        self.assertIsNone(deploy.interrupted_publish(self.tool))
        # A journal that does not name this source is not a match either: the guard stays.
        deploy.write_json(tool / deploy.JOURNAL_NAME, {
            "schema_version": 1, "status": "staged", "source": str((self.root / "other source").resolve()),
            "stage": str(tool / ".gsv-staging"), "target": str(tool / "gsv"),
            "source_fingerprint": object_hash(self.baseline_files), "baseline_path": str(self.baseline),
            "users_pth_rewritten": False, "users_pth_sha256": None, "pruned": [],
            "owner_pid": os.getpid(), "started_at": "2026-01-01T00:00:00+00:00"})
        with self.assertRaisesRegex(deploy.DeploymentError, "暂存目录已存在，未覆盖"):
            self.publish()
        self.assertEqual((stage / "unexpected_user_file").read_bytes(), b"do not delete")
        self.assertIsNotNone(deploy.interrupted_publish(self.tool))
        self.assertIsNone(deploy.interrupted_publish(self.tool, self.source))


class ModelDeploymentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="model_deployment_fixture_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.tool = self.root / "tool"
        (self.tool / "gsv").mkdir(parents=True)
        self.cache = self.root / "cache snapshot"
        self.cache.mkdir()
        self.contents = {"model.bin": b"test-only model binary", "config.json": b'{"model": "fixture"}',
                         "tokenizer.json": b'{"tokenizer": []}', "preprocessor_config.json": b'{"sample_rate": 16000}',
                         "vocabulary.json": b'["one", "two"]', "README.md": b"test-only source README"}
        self.files = {name: identity(contents) for name, contents in self.contents.items()}
        for name, contents in self.contents.items():
            if name != "README.md":
                (self.cache / name).write_bytes(contents)
        self.readme = self.root / "approved_readme.md"
        self.readme.write_bytes(self.contents["README.md"])
        metadata = patch.object(deploy, "WHISPER_FILES", self.files)
        metadata.start()
        self.addCleanup(metadata.stop)

    def test_cached_resources_and_readme_publish_atomically_without_network(self):
        originals = {path: path.read_bytes() for path in self.cache.iterdir()}
        with patch.object(deploy.urllib.request, "urlopen", side_effect=AssertionError("network forbidden")):
            manifest = deploy.publish_whisper(self.tool, self.cache, self.readme)
            second = deploy.publish_whisper(self.tool, self.cache, self.readme)
        target = Path(manifest["target_root"])
        self.assertEqual(set(path.name for path in target.iterdir()), set(self.files))
        self.assertEqual(manifest["revision"], deploy.HF_REVISION)
        self.assertEqual(second["status"], "published")
        self.assertFalse((self.tool / ".faster-whisper-large-v3-staging").exists())
        for path, contents in originals.items():
            self.assertEqual(path.read_bytes(), contents)
        self.assertEqual(self.readme.read_bytes(), self.contents["README.md"])

    def test_missing_resource_blocks_default_publish_and_can_resume_local_cache(self):
        with patch.object(deploy.urllib.request, "urlopen", side_effect=AssertionError("network forbidden")):
            with self.assertRaisesRegex(deploy.DeploymentError, "尚未允许下载"):
                deploy.publish_whisper(self.tool, self.cache)
            self.assertFalse((self.tool / "gsv/tools/asr/models/faster-whisper-large-v3").exists())
            manifest = deploy.publish_whisper(self.tool, self.cache, self.readme)
        self.assertEqual(manifest["file_count"], 6)

    def test_json_lfs_and_digest_failures_are_rejected(self):
        path = self.root / "resource.json"
        for content, name in ((b"not JSON", "config.json"),
                              (b"version https://git-lfs.github.com/spec/v1\n", "model.bin")):
            path.write_bytes(content)
            with self.subTest(name=name), self.assertRaises(deploy.DeploymentError):
                deploy.validate_model_file(path, name, identity(content))
        path.write_bytes(b"bad content")
        with self.assertRaisesRegex(deploy.DeploymentError, "SHA256"):
            deploy.validate_model_file(path, "README.md", dict(identity(b"bad content"), sha256="0" * 64))


class FakeResponse(io.BytesIO):
    def __init__(self, content, status=200, headers=None):
        super().__init__(content)
        self.status, self.headers = status, headers or {}


class DownloadResumeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="download_resume_fixture_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "model.bin"
        self.content = b"0123456789"
        self.expected = identity(self.content)
        self.url = "https://huggingface.co/test/resolve/pinned/model.bin"

    def test_interruption_preserves_part_and_next_request_uses_verified_range(self):
        with patch.object(deploy.urllib.request, "urlopen", return_value=FakeResponse(b"0123", headers={"Content-Length": "10"})):
            with self.assertRaisesRegex(deploy.DeploymentError, "下载中断"):
                deploy.download_file(self.url, self.path, "model.bin", self.expected)
        self.assertEqual(self.path.with_name("model.bin.part").read_bytes(), b"0123")
        self.assertFalse(self.path.exists())
        response = FakeResponse(b"456789", 206, {"Content-Range": "bytes 4-9/10", "Content-Length": "6"})
        with patch.object(deploy.urllib.request, "urlopen", return_value=response) as request:
            deploy.download_file(self.url, self.path, "model.bin", self.expected)
        self.assertEqual(request.call_args[0][0].get_header("Range"), "bytes=4-")
        self.assertEqual(self.path.read_bytes(), self.content)
        self.assertFalse(self.path.with_name("model.bin.part.json").exists())

    def test_ignored_range_restarts_at_zero_and_invalid_range_never_publishes(self):
        with patch.object(deploy.urllib.request, "urlopen", return_value=FakeResponse(b"0123", headers={"Content-Length": "10"})):
            with self.assertRaises(deploy.DeploymentError):
                deploy.download_file(self.url, self.path, "model.bin", self.expected)
        invalid = FakeResponse(b"456789", 206, {"Content-Range": "bytes 3-8/10", "Content-Length": "6"})
        with patch.object(deploy.urllib.request, "urlopen", return_value=invalid):
            with self.assertRaisesRegex(deploy.DeploymentError, "Range边界"):
                deploy.download_file(self.url, self.path, "model.bin", self.expected)
        self.assertFalse(self.path.exists())
        with patch.object(deploy.urllib.request, "urlopen", return_value=FakeResponse(self.content, headers={"Content-Length": "10"})):
            deploy.download_file(self.url, self.path, "model.bin", self.expected)
        self.assertEqual(self.path.read_bytes(), self.content)

    def test_wrong_resource_metadata_resets_partial_and_full_corruption_fails_sha(self):
        self.path.with_name("model.bin.part").write_bytes(b"untrusted partial")
        self.path.with_name("model.bin.part.json").write_text('{"revision":"wrong"}')
        with patch.object(deploy.urllib.request, "urlopen", return_value=FakeResponse(b"XXXXXXXXXX", headers={"Content-Length": "10"})) as request:
            with self.assertRaisesRegex(deploy.DeploymentError, "SHA256"):
                deploy.download_file(self.url, self.path, "model.bin", self.expected)
        self.assertIsNone(request.call_args[0][0].get_header("Range"))
        self.assertFalse(self.path.exists())

    def test_reordered_candidate_list_keeps_the_partial_trusted(self):
        mirror = "https://hf-mirror.com/test/resolve/pinned/model.bin"
        with patch.object(deploy.urllib.request, "urlopen",
                          return_value=FakeResponse(b"0123", headers={"Content-Length": "10"})):
            with self.assertRaises(deploy.DeploymentError):
                deploy.download_file([self.url, mirror], self.path, "model.bin", self.expected)
        self.assertEqual(self.path.with_name("model.bin.part").read_bytes(), b"0123")
        response = FakeResponse(b"456789", 206, {"Content-Range": "bytes 4-9/10", "Content-Length": "6"})
        served = []
        with patch.object(deploy.urllib.request, "urlopen", return_value=response) as request:
            entry = deploy.download_file([mirror, self.url], self.path, "model.bin", self.expected,
                                         on_origin=served.append)
        self.assertEqual(request.call_args[0][0].get_header("Range"), "bytes=4-")
        self.assertEqual(self.path.read_bytes(), self.content)
        self.assertEqual(served, [mirror])
        self.assertEqual(entry["sha256"], self.expected["sha256"])

    def test_missing_receipt_still_discards_an_unowned_partial(self):
        # Locked semantics, deliberately asymmetric with the v5 path: an ownerless .part
        # cannot be proven to be this file, so download_file zeroes it and restarts. Only a
        # receipt that matches the pinned identity may resume.
        self.path.with_name("model.bin.part").write_bytes(b"01234567")
        with patch.object(deploy.urllib.request, "urlopen",
                          return_value=FakeResponse(self.content, headers={"Content-Length": "10"})) as request:
            deploy.download_file(self.url, self.path, "model.bin", self.expected)
        self.assertIsNone(request.call_args[0][0].get_header("Range"))
        self.assertEqual(self.path.read_bytes(), self.content)


class ContendedHandle:
    def __init__(self):
        self.closed = False

    def seek(self, offset):
        return None

    def read(self, count):
        raise PermissionError(13, "Permission denied")

    def close(self):
        self.closed = True


class DeploymentLockTests(unittest.TestCase):
    def test_a_second_holder_is_reported_as_the_running_deployment(self):
        # Real byte-range contention: the outer handle locks byte 0, so the inner one
        # fails at read() before it ever reaches msvcrt.locking.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with deploy._lock(root):
                with self.assertRaisesRegex(deploy.DeploymentError, "另一个部署进程"):
                    with deploy._lock(root):
                        pass

    def test_denied_read_surfaces_the_friendly_error(self):
        with tempfile.TemporaryDirectory() as directory:
            handle = ContendedHandle()
            with patch.object(Path, "open", return_value=handle):
                with self.assertRaisesRegex(deploy.DeploymentError, "另一个部署进程"):
                    with deploy._lock(Path(directory)):
                        pass
            self.assertTrue(handle.closed)


class DownloadMirrorTests(unittest.TestCase):
    """Candidate URLs are one pinned resource reached through several transports."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="download_mirror_fixture_")
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "model.bin"
        self.content = b"0123456789"
        self.expected = identity(self.content)
        self.origin = "https://huggingface.co/Systran/faster-whisper-large-v3/resolve/rev/model.bin"
        self.mirror = "https://hf-mirror.com/Systran/faster-whisper-large-v3/resolve/rev/model.bin"

    def full(self, payload):
        return FakeResponse(payload, 200, {"Content-Length": str(len(payload))})

    def fetch(self, responses):
        with patch.object(deploy.urllib.request, "urlopen", side_effect=responses) as opened:
            entry = deploy.download_file([self.origin, self.mirror], self.path, "model.bin", self.expected)
        return entry, [call[0][0].full_url for call in opened.call_args_list]

    def test_unreachable_origin_is_retried_on_the_mirror(self):
        entry, urls = self.fetch([urllib.error.URLError("502"), self.full(self.content)])
        self.assertEqual(urls, [self.origin, self.mirror])
        self.assertEqual(entry["sha256"], self.expected["sha256"])
        self.assertEqual(self.path.read_bytes(), self.content)

    def test_mirror_serving_other_bytes_never_publishes(self):
        entry, urls = self.fetch([self.full(b"9" * 10), self.full(self.content)])
        self.assertEqual(urls, [self.origin, self.mirror])
        self.assertEqual(self.path.read_bytes(), self.content)

    def test_every_candidate_failing_leaves_no_published_file(self):
        with patch.object(deploy.urllib.request, "urlopen", side_effect=urllib.error.URLError("502")):
            with self.assertRaisesRegex(deploy.DeploymentError, "所有来源"):
                deploy.download_file([self.origin, self.mirror], self.path, "model.bin", self.expected)
        self.assertFalse(self.path.exists())

    def test_hugging_face_helper_lists_the_measured_faster_mirror_first(self):
        self.assertEqual(deploy.hf_urls("Systran/faster-whisper-large-v3", "rev", "model.bin"),
                         [self.mirror, self.origin])

    def test_existing_single_url_callers_are_unchanged(self):
        with patch.object(deploy.urllib.request, "urlopen", return_value=self.full(self.content)):
            entry = deploy.download_file(self.origin, self.path, "model.bin", self.expected)
        self.assertEqual(entry["size"], 10)
        self.assertEqual(self.path.read_bytes(), self.content)
        self.assertFalse(self.path.with_name("model.bin.part.json").exists())


if __name__ == "__main__":
    unittest.main()
