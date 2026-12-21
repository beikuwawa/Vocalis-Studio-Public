"""Isolated real file-copy/publication tests; no GSV, DSP or user audio.

The WAVs are explicitly labelled PCM16 signal fixtures.  Only the source lyric
reader, export-record reader and generation/edit-currentness check are mocked;
directory routing, hashes, WAV decoding, locks, copies, publication, journals,
backups and compensation all execute against the real temporary filesystem.
"""
import copy
import math
import struct
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import air_distribution as distribution
from voicepack_backend.air_distribution_rules import (
    STANDARD_TRIGGER_IDS, build_distribution_sets,
)
from voicepack_backend.export_settings import ExportSettingsStore, export_directory
from voicepack_backend.project_paths import project_descriptor_path, project_record
from voicepack_backend.storage import file_hash, read_json, write_json
from voicepack_ui.project_store import ProjectDraft, ProjectStore


class AirDistributionPublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="分配 文件系统验收 ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = ProjectStore(self.root / "recent.json").create_project(
            ProjectDraft(category="air", name="隔离信号夹具 中文 空格", parent_dir=self.root,
                         language="zh", speakers=["测试说话人"]))
        self.config = read_json(project_descriptor_path(self.project))
        settings, _ = ExportSettingsStore(self.project).load()
        self.all_root = export_directory(self.project, self.config, settings,
                                         language="zh", air=True)
        self.output_root = self.all_root.parent
        self.entries = []
        self.exports = {}
        for number, trigger in enumerate(STANDARD_TRIGGER_IDS, 1):
            filename = trigger + ".wav"
            output = self.all_root / filename
            self._wav(output, amplitude=700 + number * 13)
            text = "信号夹具 %d" % number
            current = {"text": text, "text_revision": 1, "task_id": "fixture_task",
                       "speaker_id": self.config["speakers"][0]["id"]}
            self.entries.append({"trigger_id": trigger, "filename": filename, "text": text,
                                 "text_revision": 1, "current_audio": current})
            export_key = "air:zh:" + trigger
            self.exports[export_key] = {
                "status": "succeeded", "project_id": self.config["project_id"],
                "language": "zh", "trigger_id": trigger, "filename": filename,
                "export_key": export_key, "audio_path": str(output),
                "export_sha256": file_hash(output), "export_id": "fixture_" + str(number),
                "base_id": "fixture_base", "edit_revision": 1,
                "task_id": "fixture_task", "speaker_id": current["speaker_id"],
                "delivery_specification": {"sample_rate": 48000, "channels": 1},
            }
        self.air = {"languages": {"zh": {
            "order": list(STANDARD_TRIGGER_IDS),
            "items": {row["trigger_id"]: row for row in self.entries}}}}
        # Real authority files are included in the production snapshot checks.
        write_json(project_record(self.project, "air_voicepack.json"), self.air)
        write_json(project_record(self.project, "audio_exports.json"),
                   {"schema_version": 1, "records": self.exports})
        self.before = self._tree(self.all_root)
        self.current = True
        self.stale_keys = set()
        for name, effect in (
            ("load_air_store", lambda *a, **k: copy.deepcopy(self.air)),
            ("read_export_records", lambda *a, **k: {"records": copy.deepcopy(self.exports)}),
            ("export_record_is_current", lambda *a, **k:
                self.current and a[0]["export_key"] not in self.stale_keys),
        ):
            patcher = patch.object(distribution, name, side_effect=effect)
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def _wav(path, *, amplitude=1000, rate=48000, channels=1, width=2):
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as audio:
            audio.setnchannels(channels)
            audio.setsampwidth(width)
            audio.setframerate(rate)
            if width == 2:
                values = [int(amplitude * math.sin(2 * math.pi * index / 23))
                          for index in range(256)]
                audio.writeframes(b"".join(struct.pack("<h", value) * channels for value in values))
            else:
                audio.writeframes(b"\x00" * 256 * width * channels)

    @staticmethod
    def _tree(root):
        # Existing export locks are coordination metadata, not audio payload.
        # Their addition must not be misreported as a mutation of all's WAVs.
        return {path.relative_to(root).as_posix(): file_hash(path)
                for path in root.rglob("*") if path.is_file()
                and (root.name != "all"
                     or ".export-locks" not in path.relative_to(root).parts)}

    def _old_targets(self):
        old = {}
        for target in ("betty", "rita", "xiao906"):
            directory = self.output_root / target
            (directory / "用户额外 子目录").mkdir(parents=True, exist_ok=True)
            (directory / "用户额外 子目录" / "说明.txt").write_text(
                "原成果不得删除 " + target, encoding="utf-8")
            self._wav(directory / "old.wav", amplitude=321)
            old[target] = self._tree(directory)
        return old

    def _assert_old_targets(self, old):
        for target, files in old.items():
            self.assertEqual(self._tree(self.output_root / target), files)
        self.assertEqual(self._tree(self.all_root), self.before)
        records = project_record(self.project, "audio_distributions.json")
        if records.is_file():
            self.assertFalse(any(row.get("status") == "completed"
                                 for row in read_json(records)["records"].values()))

    def _journals(self):
        return [read_json(path) for path in
                self.output_root.glob(".vocalis-distribution-*/journal.json")]

    def test_complete_set_copies_exact_bytes_and_retains_all(self):
        result = distribution.distribute_air_exports(self.project)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["source_unchanged"])
        expected = build_distribution_sets(self.entries)
        self.assertEqual({name: len(self._tree(self.output_root / name))
                          for name in ("betty", "rita", "xiao906")},
                         {"betty": 62, "rita": 59, "xiao906": 43})
        for target in ("betty", "rita", "xiao906"):
            actual = self._tree(self.output_root / target)
            self.assertEqual(actual, {row["filename"]: self.before[row["source_filename"]]
                                      for row in expected[target]})
        self.assertEqual(self._tree(self.all_root), self.before)
        records = read_json(project_record(self.project, "audio_distributions.json"))["records"]
        self.assertEqual(list(records), [result["distribution_id"]])
        stored = records[result["distribution_id"]]
        stored_content, returned_content = copy.deepcopy(stored), copy.deepcopy(result)

        def portable_address(stored_value, returned_value):
            relative = Path(stored_value)
            self.assertFalse(relative.is_absolute(), "项目内分配地址必须可随项目移动")
            self.assertNotIn("..", relative.parts)
            resolved = (self.project / relative).resolve()
            self.assertEqual(resolved, Path(returned_value).resolve())
            return resolved

        for field in ("stage_path", "backup_root"):
            resolved = portable_address(stored_content.pop(field), returned_content.pop(field))
            self.assertTrue(resolved.is_dir())
        for source, returned_source in zip(stored_content["source_items"],
                                           returned_content["source_items"]):
            resolved = portable_address(source.pop("path"), returned_source.pop("path"))
            self.assertEqual(file_hash(resolved), source["sha256"])
            self.assertEqual(file_hash(resolved), returned_source["sha256"])
        for target, info in stored_content["targets"].items():
            returned_info = returned_content["targets"][target]
            published = portable_address(info.pop("published_path"),
                                         returned_info.pop("published_path"))
            self.assertEqual(self._tree(published), {row["filename"]: row["sha256"]
                                                    for row in info["files"]})
            self.assertEqual("backup_path" in info, "backup_path" in returned_info)
            if "backup_path" in info:
                backup = portable_address(info.pop("backup_path"), returned_info.pop("backup_path"))
                self.assertEqual(self._tree(backup), info["previous"])
        # Strip only the explicit address fields already checked above.  All
        # identity, rules, metadata, copy inventories and hashes must survive
        # persistence unchanged; this does not call the production transformer.
        self.assertEqual(stored_content, returned_content)

    def test_existing_targets_and_extra_user_files_have_complete_backups(self):
        old = self._old_targets()
        result = distribution.distribute_air_exports(self.project)
        for target in old:
            self.assertEqual(self._tree(Path(result["targets"][target]["backup_path"])), old[target])
            self.assertNotIn("old.wav", self._tree(self.output_root / target))
        self.assertEqual(self._tree(self.all_root), self.before)

    def test_missing_export_registration_blocks_all_three_targets(self):
        old = self._old_targets()
        del self.exports["air:zh:vws_low"]
        with self.assertRaises(distribution.AirDistributionError) as caught:
            distribution.distribute_air_exports(self.project)
        self.assertEqual(caught.exception.report["counts"]["missing"], 1)
        self.assertEqual(caught.exception.report["issues"][0]["trigger_id"], "vws_low")
        self._assert_old_targets(old)
        self.assertFalse(self._journals())

    def test_stale_currentness_blocks_all_three_targets(self):
        old = self._old_targets()
        self.stale_keys.add("air:zh:vws_low")
        with self.assertRaises(distribution.AirDistributionError) as caught:
            distribution.distribute_air_exports(self.project)
        self.assertEqual(caught.exception.report["counts"]["invalid"], 1)
        self.assertEqual(caught.exception.report["issues"][0]["trigger_id"], "vws_low")
        self._assert_old_targets(old)

    def test_cancel_during_copy_preserves_old_directories_and_failed_journal(self):
        old = self._old_targets()
        stop = []
        with self.assertRaises(distribution.AirDistributionCancelled):
            distribution.distribute_air_exports(self.project, cancelled=lambda: bool(stop),
                progress=lambda value: stop.append(value) if value["done"] == 7 else None)
        self._assert_old_targets(old)
        journal = self._journals()[0]
        self.assertEqual(journal["status"], "cancelled")
        self.assertFalse(journal["rollback_errors"])

    def test_cancel_after_first_commit_restores_all_old_directories(self):
        old = self._old_targets()
        stopped = []
        original = distribution.publish_new_directory

        def publish(source, destination):
            result = original(source, destination)
            if Path(source).parent.name == "payload" and Path(destination).name == "betty":
                stopped.append(True)
            return result

        with patch.object(distribution, "publish_new_directory", side_effect=publish):
            with self.assertRaises(distribution.AirDistributionCancelled):
                distribution.distribute_air_exports(self.project, cancelled=lambda: bool(stopped))
        self._assert_old_targets(old)
        self.assertEqual(self._journals()[0]["status"], "cancelled")
        self.assertFalse(self._journals()[0]["rollback_errors"])

    def test_cancel_after_last_commit_still_rolls_back_before_success_registration(self):
        old = self._old_targets()
        stopped = []
        original = distribution.publish_new_directory

        def publish(source, destination):
            result = original(source, destination)
            if Path(source).parent.name == "payload" and Path(destination).name == "xiao906":
                stopped.append(True)
            return result

        with patch.object(distribution, "publish_new_directory", side_effect=publish):
            with self.assertRaises(distribution.AirDistributionCancelled):
                distribution.distribute_air_exports(self.project, cancelled=lambda: bool(stopped))
        self._assert_old_targets(old)
        self.assertEqual(self._journals()[0]["status"], "cancelled")
        self.assertFalse(self._journals()[0]["rollback_errors"])

    def test_target_publication_fault_restores_other_targets_and_user_files(self):
        old = self._old_targets()
        original = distribution.publish_new_directory

        def publish(source, destination):
            if Path(source).parent.name == "payload" and Path(destination).name == "rita":
                raise OSError("明确注入的rita发布失败")
            return original(source, destination)

        with patch.object(distribution, "publish_new_directory", side_effect=publish):
            with self.assertRaisesRegex(OSError, "发布失败"):
                distribution.distribute_air_exports(self.project)
        self._assert_old_targets(old)
        journal = self._journals()[0]
        self.assertEqual(journal["status"], "failed")
        self.assertFalse(journal["rollback_errors"])

    def test_registration_failure_cannot_leave_false_success_or_new_targets(self):
        old = self._old_targets()
        original = distribution.write_json

        def write(path, value):
            if Path(path).name == "audio_distributions.json":
                raise OSError("明确注入的登记写入失败")
            return original(path, value)

        with patch.object(distribution, "write_json", side_effect=write):
            with self.assertRaisesRegex(OSError, "登记写入失败"):
                distribution.distribute_air_exports(self.project)
        self._assert_old_targets(old)
        self.assertEqual(self._journals()[0]["status"], "failed")

    def test_source_sha_mismatch_blocks_before_target_changes(self):
        old = self._old_targets()
        path = self.all_root / "vws_ahead.wav"
        self._wav(path, amplitude=4321)
        changed = self._tree(self.all_root)
        with self.assertRaises(distribution.AirDistributionError) as caught:
            distribution.distribute_air_exports(self.project)
        self.assertIn("SHA", caught.exception.report["issues"][0]["reason"])
        self.before = changed
        self._assert_old_targets(old)

    def test_declared_specification_mismatch_and_invalid_pcm_are_rejected(self):
        for defect in ("wrong_rate", "not_pcm16", "silent", "corrupt"):
            with self.subTest(defect=defect):
                path = self.all_root / "vws_ahead.wav"
                if defect == "wrong_rate":
                    self._wav(path, rate=44100)
                elif defect == "not_pcm16":
                    self._wav(path, width=1)
                elif defect == "silent":
                    self._wav(path, amplitude=0)
                else:
                    path.write_bytes(b"This is a labelled corrupt test fixture, not WAV")
                self.exports["air:zh:vws_ahead"]["export_sha256"] = file_hash(path)
                result = distribution.audit_air_distribution(self.project)
                self.assertFalse(result["ok"])
                self.assertEqual(result["counts"], {"ready": 64, "missing": 0, "invalid": 1})
                reason = result["issues"][0]["reason"]
                expected = {"wrong_rate": "规格", "not_pcm16": "PCM16", "silent": "静音"}
                if defect in expected:
                    self.assertIn(expected[defect], reason)

    def test_source_symbolic_link_is_not_followed(self):
        source = self.all_root / "vws_ahead.wav"
        external = self.root / "外部 不许跟随.wav"
        external.write_bytes(source.read_bytes())
        source.unlink()
        try:
            source.symlink_to(external)
        except OSError as exc:
            self.skipTest("真实文件系统不允许创建symlink，未以模拟代替：" + str(exc))
        result = distribution.audit_air_distribution(self.project)
        self.assertFalse(result["ok"], "all内的symlink不得在resolve后绕过普通文件检查")
        self.assertIn("链接", result["issues"][0]["reason"])
        self.assertEqual(file_hash(external), self.exports["air:zh:vws_ahead"]["export_sha256"])

    def test_all_directory_symbolic_link_is_not_followed(self):
        external = self.root / "外部 all副本"
        self.all_root.rename(external)
        try:
            self.all_root.symlink_to(external, target_is_directory=True)
        except OSError as exc:
            self.skipTest("真实文件系统不允许创建目录symlink，未以模拟代替：" + str(exc))
        try:
            result = distribution.audit_air_distribution(self.project)
        except distribution.AirDistributionError as exc:
            self.assertIn("链接", str(exc))
        else:
            self.assertFalse(result["ok"], "all目录链接不得跟随到外部资源")
            self.assertTrue(any("链接" in issue["reason"] for issue in result["issues"]))
        self.assertEqual(self._tree(external), self.before)

    def test_all_source_changes_during_copy_block_and_restore_targets(self):
        old = self._old_targets()
        changed = []

        def progress(value):
            if not changed:
                self._wav(self.all_root / "vws_ahead.wav", amplitude=2222)
                changed.append(True)

        with self.assertRaises(distribution.AirDistributionError):
            distribution.distribute_air_exports(self.project, progress=progress)
        self.before = self._tree(self.all_root)
        self._assert_old_targets(old)
        self.assertEqual(self._journals()[0]["status"], "failed")

    def test_confirmed_input_signature_expires_on_source_revision_change(self):
        old = self._old_targets()
        approved = distribution.audit_air_distribution(self.project)
        self.assertTrue(approved["ok"])
        # Keep valid bytes and mocked currentness, but change one registered
        # edit revision and the real authoritative sidecar after approval.
        self.exports["air:zh:vws_ahead"]["edit_revision"] += 1
        write_json(project_record(self.project, "audio_exports.json"),
                   {"schema_version": 1, "records": self.exports})
        revised = distribution.audit_air_distribution(self.project)
        self.assertTrue(revised["ok"])
        self.assertNotEqual(approved["input_signature"], revised["input_signature"])
        with self.assertRaisesRegex(distribution.AirDistributionError, "修订已改变") as caught:
            distribution.distribute_air_exports(self.project,
                expected_input_signature=approved["input_signature"])
        self.assertEqual(caught.exception.report["input_signature"], revised["input_signature"])
        self._assert_old_targets(old)
        self.assertFalse(self._journals())

    def test_worker_audit_reports_and_cancelled_error_are_forwarded(self):
        """Protocol wiring only: the backend operation is explicitly mocked."""
        from PySide6.QtWidgets import QApplication
        from voicepack_ui.audio_processing_coordinator import _ExportSignals, _ExportWorker
        application = QApplication.instance() or QApplication([])
        self.assertIsNotNone(application)
        cancellation = threading.Event()
        signals = _ExportSignals()
        finished = []
        signals.finished.connect(lambda *values: finished.append(values))
        report = {"ok": False, "counts": {"ready": 64, "missing": 1, "invalid": 0},
                  "issues": [{"trigger_id": "vws_low", "code": "missing_export"}]}
        arguments = {"operation": "audit_air_distribution", "project_path": str(self.project),
                     "language": "zh"}
        with patch.object(distribution, "audit_air_distribution",
                          return_value=copy.deepcopy(report)) as audit:
            _ExportWorker("audit_fixture", arguments, signals, cancellation).run()
        self.assertEqual(finished[0], ("audit_fixture", {**report,
                         "operation": "audit_air_distribution"}, ""))
        self.assertEqual(audit.call_args.kwargs["project_path"], str(self.project))
        self.assertEqual(audit.call_args.kwargs["language"], "zh")
        self.assertFalse(audit.call_args.kwargs["cancelled"]())

        def cancelled_audit(**values):
            self.assertFalse(values["cancelled"]())
            cancellation.set()
            self.assertTrue(values["cancelled"]())
            raise distribution.AirDistributionCancelled("明确模拟的核对取消", report)

        with patch.object(distribution, "audit_air_distribution", side_effect=cancelled_audit):
            _ExportWorker("cancel_fixture", arguments, signals, cancellation).run()
        self.assertEqual(finished[1][0], "cancel_fixture")
        self.assertEqual(finished[1][1], {**report, "cancelled": True})
        self.assertIn("核对取消", finished[1][2])
        self.assertFalse(project_record(self.project, "audio_distributions.json").exists())

    def test_worker_distribution_completed_survives_late_cancel(self):
        """No real allocation here: exercise worker routing and terminal state."""
        from PySide6.QtWidgets import QApplication
        from voicepack_ui.audio_processing_coordinator import _ExportSignals, _ExportWorker
        application = QApplication.instance() or QApplication([])
        self.assertIsNotNone(application)
        cancellation = threading.Event()
        signals = _ExportSignals()
        finished, progress = [], []
        signals.finished.connect(lambda *values: finished.append(values))
        signals.progress.connect(lambda *values: progress.append(values))

        def completed(**values):
            self.assertEqual(values["project_path"], str(self.project))
            self.assertEqual(values["language"], "zh")
            self.assertEqual(values["expected_input_signature"], "explicit_fixture_signature")
            self.assertFalse(values["cancelled"]())
            for target, count in (("betty", 62), ("rita", 59), ("xiao906", 43)):
                values["progress"]({"target": target, "done": count, "total": count})
            # Backend has already safely committed and returned completed;
            # a late UI cancellation must not reclassify successful publication.
            cancellation.set()
            return {"status": "completed", "distribution_id": "protocol_fixture",
                    "source_unchanged": True}

        arguments = {"operation": "distribute_air_exports", "project_path": str(self.project),
                     "language": "zh", "expected_input_signature": "explicit_fixture_signature"}
        with patch.object(distribution, "distribute_air_exports", side_effect=completed) as publish:
            _ExportWorker("distribution_fixture", arguments, signals, cancellation).run()
        self.assertEqual(publish.call_count, 1)
        self.assertEqual(progress, [("distribution_fixture", 62, 164),
                                   ("distribution_fixture", 121, 164),
                                   ("distribution_fixture", 164, 164)])
        identifier, result, error = finished[0]
        self.assertEqual(identifier, "distribution_fixture")
        self.assertEqual(error, "")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["operation"], "distribute_air_exports")
        self.assertNotIn("cancelled", result)
        self.assertTrue(cancellation.is_set())
        self.assertFalse(project_record(self.project, "audio_distributions.json").exists())


if __name__ == "__main__":
    unittest.main()
