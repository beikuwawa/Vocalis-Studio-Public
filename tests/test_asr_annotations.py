"""Revision/CAS, partial adoption and original-speaker updates without ASR."""

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from voicepack_backend.annotations import (AnnotationStore, AnnotationError, AnnotationConflict,
                                          prepare_asr_inventory, preview_list_sources, row_stats, validate_managed_list)
from voicepack_backend.storage import write_json
from voicepack_ui.project_store import ProjectStore, ProjectDraft
from voicepack_ui.training_drafts import TrainingDraftStore, DraftConflict
from voicepack_ui.gsv_task_contract import TaskRequest, TaskKind, TaskStatus
from voicepack_ui.gsv_task_manager import TaskRecord
from voicepack_ui.annotation_coordinator import AnnotationCoordinator


class FakeManager(QObject):
    record_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.values = {}

    def get(self, task_id):
        return self.values.get(task_id)

    def records(self):
        return list(self.values.values())


class AnnotationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="标注 测试 ")
        self.root = Path(self.temp.name)
        projects = ProjectStore(self.root / "recent.json")
        self.project = projects.create_project(ProjectDraft("air", "项目", self.root / "projects", "jp", ["甲", "乙"]), layout_version=1)
        self.config = projects.load_project(self.project)
        self.drafts = TrainingDraftStore(self.project, self.config)
        self.document = self.drafts.load()
        self.drafts.save(self.document)
        self.speaker = self.config["speakers"][0]["id"]
        self.other = self.config["speakers"][1]["id"]
        self.store = AnnotationStore(self.project, self.speaker)
        self.audio = self.root / "audio 中文 空格"
        self.audio.mkdir()
        (self.audio / "一.wav").write_bytes(b"test audio one")
        (self.audio / "二.wav").write_bytes(b"test audio two")
        self.inventory = prepare_asr_inventory(self.audio)
        self.rows = [dict(item, text="認識文", language="ja", status="succeeded", speaker_label=self.speaker)
                     for item in self.inventory["items"]]

    def tearDown(self):
        self.temp.cleanup()

    def test_revisions_are_immutable_and_competing_editor_cannot_overwrite(self):
        first = self.store.save_revision(self.rows, expected_revision="")
        original = Path(first["list_path"]).read_bytes()
        rows = copy.deepcopy(first["rows"])
        rows[0].update(text="修正文", edited=True)
        second = self.store.save_revision(rows, expected_revision=first["revision"], base_revision=first["revision"])
        self.assertNotEqual(first["revision"], second["revision"])
        self.assertEqual(Path(first["list_path"]).read_bytes(), original)
        with self.assertRaises(AnnotationConflict):
            self.store.save_revision(rows, expected_revision=first["revision"])

    def test_partial_path_cannot_bypass_confirmation(self):
        rows = copy.deepcopy(self.rows)
        rows[1].update(status="failed", text="", error="decode failed")
        partial = self.store.save_revision(rows, expected_revision="", activate=False)
        with self.assertRaises(AnnotationError):
            validate_managed_list(self.project, self.speaker, partial["list_path"])
        with self.assertRaises(AnnotationError):
            self.store.activate_revision(partial["revision"], expected_revision="")
        self.store.activate_revision(partial["revision"], expected_revision="", confirmed_partial=True)
        self.assertEqual(validate_managed_list(self.project, self.speaker, partial["list_path"])["stats"]["succeeded"], 1)

    def test_import_requires_single_explicit_mapping_and_preserves_source_fields(self):
        source = self.root / "外部.list"
        line = "%s|外部标签|JP| 原始文本 \n" % self.rows[0]["path"]
        source.write_text(line, encoding="utf-8")
        with self.assertRaises(AnnotationError):
            self.store.import_list(source)
        revision = self.store.import_list(source, confirmed_mapping=True, expected_revision="")
        self.assertEqual(Path(revision["list_path"]).read_text(encoding="utf-8"), line)
        self.assertEqual(source.read_text(encoding="utf-8"), line)
        with self.assertRaises(AnnotationError):
            self.store.export_list(source, revision["revision"])
        rows = revision["rows"]
        rows[0].update(text="修正", edited=True)
        changed = self.store.save_revision(rows, expected_revision=revision["revision"], base_revision=revision["revision"])
        with self.assertRaises(AnnotationError):
            self.store.export_list(source, changed["revision"])
        with self.assertRaises(AnnotationError):
            self.store.export_list(self.rows[0]["path"], changed["revision"])
        source.write_text(line + "%s|另一个标签|JP|別文\n" % self.rows[1]["path"], encoding="utf-8")
        with self.assertRaises(AnnotationError):
            self.store.import_list(source, confirmed_mapping=True, source_labels=["外部标签", "另一个标签"], expected_revision=changed["revision"])

    def test_list_source_directories_are_independent_and_manual_choice_is_explicit(self):
        source = self.root / "外部.list"
        other = self.root / "乙"
        other.mkdir()
        (other / "一.wav").write_bytes(b"second speaker")
        source.write_text(f"{self.audio.name}/一.wav|甲|JP| 甲文 \n{other}/一.wav|乙|JP|乙文\n",
                          encoding="utf-8")
        preview = preview_list_sources(source)
        self.assertEqual(preview["甲"]["audio_dir"], str(self.audio))
        self.assertEqual(preview["乙"]["audio_dir"], str(other))
        self.assertTrue(preview_list_sources(source, other)["甲"]["reason"])
        imported = self.store.import_list(source, self.audio, True, ["甲"], use_selected_directory=True)
        self.assertEqual([(r["path"], r["text"], r["reviewed"]) for r in imported["rows"]],
                         [(str(self.audio / "一.wav"), " 甲文 ", False)])

    def test_list_missing_path_never_silently_matches_another_speaker(self):
        source = self.root / "外部.list"
        source.write_text(f"过期目录/一.wav|甲|JP|甲文\n{self.root}/乙/一.wav|乙|JP|乙文\n",
                          encoding="utf-8")
        preview = preview_list_sources(source, self.audio)
        for label in ("甲", "乙"):
            self.assertFalse(preview[label]["audio_dir"])
            self.assertIn("一.wav", preview[label]["reason"])
        self.assertFalse(self.store.current_revision())
        imported = self.store.import_list(source, self.audio, True, ["乙"], use_selected_directory=True)
        self.assertEqual(imported["audio_dir"], str(self.audio))
        self.assertEqual(imported["rows"][0]["text"], "乙文")

    def test_skip_counts_and_skipped_item_cannot_become_annotation(self):
        (self.audio / "notes.txt").write_text("unsupported", encoding="utf-8")
        inventory = prepare_asr_inventory(self.audio)
        self.assertEqual(len(inventory["items"]), 3)
        skipped = next(item for item in inventory["items"] if item.get("skip_reason"))
        rows = self.rows + [dict(skipped, status="skipped", text="", language="ja")]
        revision = self.store.save_revision(rows, expected_revision="")
        self.assertEqual(revision["stats"]["skipped"], 1)
        rows[-1].update(status="succeeded", text="invalid")
        with self.assertRaises(AnnotationError):
            self.store.save_revision(rows, expected_revision=revision["revision"])

    def test_publish_failure_leaves_no_active_or_plausible_revision(self):
        with patch("voicepack_backend.annotations.write_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.store.save_revision(self.rows, expected_revision="")
        self.assertEqual(self.store.current_revision(), "")
        self.assertEqual(list(self.store.root.iterdir()), [])

    def test_ownership_and_list_tampering_are_rejected(self):
        revision = self.store.save_revision(self.rows, expected_revision="")
        other_store = AnnotationStore(self.project, self.other)
        with self.assertRaises(ValueError):
            other_store.read_manifest(revision["metadata_path"])
        Path(revision["list_path"]).write_text("tampered", encoding="utf-8")
        with self.assertRaises(AnnotationError):
            self.store.read_revision(revision["revision"])

    def test_draft_merge_preserves_other_speaker_background_patch(self):
        baseline = self.drafts.load()
        edited = copy.deepcopy(baseline)
        edited["speakers"][self.speaker]["experiment_name"] = "user edit"
        self.drafts.patch_speaker(self.other, {"list_path": "后台结果.list", "annotation_revision": "background"})
        merged = self.drafts.merge_save(edited, baseline)
        self.assertEqual(merged["speakers"][self.other]["list_path"], "后台结果.list")
        self.assertEqual(merged["speakers"][self.speaker]["experiment_name"], "user edit")
        changed = copy.deepcopy(merged)
        changed["speakers"][self.speaker]["list_path"] = "old editor.list"
        self.drafts.patch_speaker(self.speaker, {"list_path": "newer editor.list"})
        with self.assertRaises(DraftConflict):
            self.drafts.merge_save(changed, merged)

    def result_record(self, task_id="task-asr", partial=False):
        rows = copy.deepcopy(self.rows)
        if partial:
            rows[1].update(status="failed", text="", error="failure")
        directory = self.store.root / task_id
        directory.mkdir(parents=True)
        list_path = directory / "annotations.list"
        list_path.write_text(self.store._list_text(rows), encoding="utf-8")
        metadata = {"schema_version": 1, "project_id": self.document["project_id"], "speaker_id": self.speaker,
                    "task_id": task_id, "revision": task_id, "validated": True,
                    "outcome": "partial" if partial else "succeeded", "items": rows,
                    "stats": row_stats(rows), "list_path": str(list_path)}
        write_json(directory / "metadata.json", metadata)
        request = TaskRequest(TaskKind.ASR, self.document["project_id"], self.project, self.speaker, "v2Pro",
                              {}, {"input_revision": 0, "source_list_path": "", "annotation_revision": ""})
        task_dir = self.project / "speakers" / self.speaker / "tasks" / task_id
        task_dir.mkdir(parents=True)
        return TaskRecord(task_id, request, task_dir, status=TaskStatus.PARTIAL if partial else TaskStatus.SUCCEEDED,
                          result_data={"metadata_path": str(directory / "metadata.json"), "stats": metadata["stats"]})

    def test_coordinator_updates_original_speaker_and_recovery_is_idempotent(self):
        manager = FakeManager()
        record = self.result_record()
        manager.values[record.task_id] = record
        coordinator = AnnotationCoordinator(manager)
        manager.record_changed.emit(record.task_id)
        saved = self.drafts.load()
        self.assertEqual(saved["speakers"][self.speaker]["annotation_revision"], record.task_id)
        self.assertEqual(saved["speakers"][self.other]["list_path"], "")
        self.assertEqual(record.result_data["annotation_application"], "applied")
        revision = saved["speakers"][self.speaker]["input_revision"]
        manager.record_changed.emit(record.task_id)
        self.assertEqual(self.drafts.load()["speakers"][self.speaker]["input_revision"], revision)
        coordinator._startup.stop()

    def test_multiple_dirty_owners_and_partial_result_remain_candidates(self):
        manager = FakeManager()
        record = self.result_record(partial=True)
        manager.values[record.task_id] = record
        coordinator = AnnotationCoordinator(manager)
        first, second = QObject(), QObject()
        coordinator.set_editing(self.project, self.speaker, True, first)
        coordinator.set_editing(self.project, self.speaker, True, second)
        coordinator.set_editing(self.project, self.speaker, False, first)
        manager.record_changed.emit(record.task_id)
        self.assertEqual(self.drafts.load()["speakers"][self.speaker]["list_path"], "")
        self.assertEqual(record.result_data["annotation_application"], "candidate")
        with self.assertRaises(AnnotationConflict):
            coordinator.apply_candidate(record.task_id, confirmed_partial=True)
        coordinator.clear_owner(second)
        with self.assertRaises(AnnotationError):
            coordinator.apply_candidate(record.task_id)
        coordinator.apply_candidate(record.task_id, confirmed_partial=True)
        self.assertTrue(self.drafts.load()["speakers"][self.speaker]["annotation_ready"])
        coordinator._startup.stop()

    def test_completed_result_does_not_overwrite_user_changed_list_or_dirty_editor(self):
        for dirty in (True, False):
            manager = FakeManager()
            record = self.result_record(task_id="dirty-asr" if dirty else "changed-asr")
            manager.values[record.task_id] = record
            coordinator = AnnotationCoordinator(manager)
            if dirty:
                coordinator.set_editing(self.project, self.speaker, True)
            else:
                self.drafts.patch_speaker(self.speaker, {"list_path": "new manual.list"})
            before = self.drafts.load()["speakers"][self.speaker]["list_path"]
            manager.record_changed.emit(record.task_id)
            self.assertEqual(self.drafts.load()["speakers"][self.speaker]["list_path"], before)
            self.assertEqual(record.result_data["annotation_application"], "candidate")
            coordinator._startup.stop()

    def test_adopting_candidate_rebinds_frozen_audio_directory_not_current_directory(self):
        manager = FakeManager()
        record = self.result_record(task_id="directory-candidate")
        metadata_path = Path(record.result_data["metadata_path"])
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        metadata["audio_dir"] = str(self.audio)
        write_json(metadata_path, metadata)
        other_audio = self.root / "不同音频 same names"
        other_audio.mkdir()
        (other_audio / "一.wav").write_bytes(b"must not train this audio")
        self.drafts.patch_speaker(self.speaker, {"audio_dir": str(other_audio)})
        manager.values[record.task_id] = record
        coordinator = AnnotationCoordinator(manager)
        manager.record_changed.emit(record.task_id)
        self.assertEqual(record.result_data["annotation_application"], "candidate")
        self.assertEqual(self.drafts.load()["speakers"][self.speaker]["audio_dir"], str(other_audio))
        coordinator.apply_candidate(record.task_id)
        saved = self.drafts.load()["speakers"][self.speaker]
        self.assertEqual(saved["audio_dir"], str(self.audio))
        self.assertEqual(saved["annotation_revision"], record.task_id)
        coordinator._startup.stop()

    def test_legacy_absolute_annotations_never_inherit_unrelated_audio_directory(self):
        manager = FakeManager()
        record = self.result_record(task_id="legacy-directory")
        self.drafts.patch_speaker(self.speaker, {"audio_dir": str(self.root / "unrelated")})
        manager.values[record.task_id] = record
        coordinator = AnnotationCoordinator(manager)
        manager.record_changed.emit(record.task_id)
        coordinator.apply_candidate(record.task_id)
        self.assertEqual(self.drafts.load()["speakers"][self.speaker]["audio_dir"], "")
        self.assertEqual(self.store.read_revision()["rows"][0]["path"], self.rows[0]["path"])
        coordinator._startup.stop()

    def test_retry_merge_keeps_manually_corrected_rows(self):
        original = self.store.save_revision(self.rows, expected_revision="")
        corrected = copy.deepcopy(original["rows"])
        corrected[1].update(text="人工校对", edited=True, reviewed=True)
        base = self.store.save_revision(corrected, expected_revision=original["revision"], base_revision=original["revision"])
        directory = self.store.root / "retry-task"
        directory.mkdir()
        replacement = dict(self.rows[1], text="新识别文本")
        list_path = directory / "annotations.list"
        list_path.write_text(self.store._list_text([replacement]), encoding="utf-8")
        write_json(directory / "metadata.json", {
            "schema_version": 1, "project_id": self.document["project_id"], "speaker_id": self.speaker,
            "task_id": "retry-task", "revision": "retry-task", "validated": True, "outcome": "succeeded",
            "items": [replacement], "stats": row_stats([replacement]), "list_path": str(list_path),
        })
        merged = self.store.merge_result(str(directory / "metadata.json"), base["revision"])
        self.assertEqual(merged["rows"][1]["text"], "人工校对")
        self.assertEqual(merged["stats"]["succeeded"], 2)
        self.assertEqual(self.store.current_revision(), base["revision"])

    def test_editor_revision_inherits_asr_origin_without_claiming_unchecked_review(self):
        record = self.result_record(task_id="original-asr")
        metadata_path = record.result_data["metadata_path"]
        original_bytes = Path(metadata_path).read_bytes()
        self.store.register_result(metadata_path)
        original = self.store.activate_revision(record.task_id, expected_revision="")
        rows = copy.deepcopy(original["rows"])
        rows[0].update(text="人工修订", edited=True, reviewed=True)
        changed = self.store.save_revision(rows, expected_revision=original["revision"],
                                          base_revision=original["revision"], source_task_id="")
        self.assertEqual(changed["source_task_id"], record.task_id)
        self.assertEqual(changed["asr_source"]["task_id"], record.task_id)
        self.assertEqual(changed["asr_source"]["outcome"], "succeeded")
        self.assertEqual(changed["asr_source"]["stats"]["succeeded"], 2)
        self.assertEqual(changed["base_snapshot"]["revision"], original["revision"])
        self.assertEqual(changed["review_summary"], {"total": 2, "succeeded": 2, "reviewed": 1,
                         "unreviewed": 1, "edited": 1, "all_successes_reviewed": False})
        self.assertFalse(changed["rows"][1]["reviewed"])
        self.assertEqual(Path(metadata_path).read_bytes(), original_bytes)
        next_revision = self.store.save_revision(changed["rows"], expected_revision=changed["revision"],
                                                base_revision=changed["revision"], source_task_id="")
        self.assertEqual(next_revision["source_task_id"], record.task_id)
        self.assertEqual(next_revision["asr_source"], changed["asr_source"])
        coordinator = AnnotationCoordinator(FakeManager())
        coordinator.adopt_revision(self.project, self.speaker, next_revision)
        self.assertEqual(self.drafts.load()["speakers"][self.speaker]["asr_task_id"], record.task_id)
        coordinator._startup.stop()


if __name__ == "__main__":
    unittest.main()
