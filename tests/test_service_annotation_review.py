"""Real isolated AnnotationStore transactions and synthetic PCM, no ASR/models.

Draft-write failure is injected. Waveform math is real; only its private cache
destination is redirected so no user cache or source audio is modified.
"""
import copy
import json
import tempfile
import time
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication
from voicepack_backend.annotations import AnnotationStore
from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.project_store import ProjectDraft, ProjectStore
from voicepack_backend.storage import file_hash
from voicepack_backend.training_drafts import TrainingDraftStore
from voicepack_service.annotation_review_ops import AnnotationReviewOps
from voicepack_service.flow_ops import FlowOps
from voicepack_service.project_ops import ProjectOpsError

_APP = QCoreApplication.instance() or QCoreApplication([])


class ReviewFlow:
    def __init__(self, session):
        self.session = session
        self.registered = []
        self.train = SimpleNamespace(_annotation_registered=lambda *event: self.registered.append(event))
    def _session(self):
        return self.session
    def _store(self):
        return AnnotationStore(self.session["path"], self.session["speaker_id"], self.session["document"]["project_id"])
    def annotation_candidates(self):
        return FlowOps.annotation_candidates(self)


class AnnotationReviewContractTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="annotation review 中文 空格 ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        settings = AppSettingsStore(self.root / "settings", legacy_directory=self.root / "legacy")
        projects = ProjectStore(self.root / "recent.json", settings_store=settings)
        self.project = projects.create_project(ProjectDraft("air", "虚构", self.root / "projects", "zh", ["甲", "乙"]), layout_version=1)
        self.config = projects.load_project(self.project)
        self.speaker = self.config["speakers"][0]["id"]
        self.other = self.config["speakers"][1]["id"]
        self.drafts = TrainingDraftStore(self.project, self.config)
        document = self.drafts.load()
        self.drafts.save(document)
        self.flow = ReviewFlow({"path": self.project, "config": self.config, "speaker_id": self.speaker,
                                "store": self.drafts, "document": document, "baseline": copy.deepcopy(document)})
        self.store = AnnotationStore(self.project, self.speaker)
        self.events = []
        self.ops = AnnotationReviewOps(self.flow)
        self.ops.bind_events(lambda op, payload: self.events.append((op, copy.deepcopy(payload))))

    def rows(self, count=3):
        audio = self.root / "PCM 原始素材"
        audio.mkdir(exist_ok=True)
        rows = []
        for index in range(count):
            path = audio / ("素材 %03d.wav" % index)
            with wave.open(str(path), "wb") as output:
                output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                output.writeframes((1200).to_bytes(2, "little", signed=True) * 320)
            rows.append({"item_id": "item_%03d" % index, "path": str(path), "name": path.name,
                         "text": "原文 %s" % index, "language": "zh", "status": "succeeded",
                         "speaker_label": self.speaker, "sha256": file_hash(path),
                         "source_label": "原标签", "reviewed": False, "edited": False,
                         "private_metadata": {"keep": [index, "原样"]}})
        return rows

    def scope(self, **extra):
        return {"project_id": self.config["project_id"], "project_path": str(self.project),
                "speaker_id": self.speaker, "generation": 1, **extra}

    def wait(self):
        deadline = time.monotonic() + 12
        while self.ops._runner.running() and time.monotonic() < deadline:
            _APP.processEvents(); time.sleep(.002)
        self.assertFalse(self.ops._runner.running(), "small fixture job timed out")
        return self.events[-1][1]

    def open(self, record):
        self.ops.open(self.scope(revision=record["revision"]))
        done = self.wait()
        self.assertEqual(done["phase"], "done", done)
        return done["result"]

    def edit(self, opened, **extra):
        return self.scope(view_id=opened["view_id"], base_revision=opened["base_revision"],
            expected_revision=opened["expected_revision"], input_revision=opened["input_revision"], **extra)

    def test_paged_full_text_and_stable_patch_preserve_rows_beyond_240_and_metadata(self):
        rows = self.rows(243)
        rows[0]["text"] = "长文本" * 500
        first = self.store.save_revision(rows, expected_revision="")
        old_list = Path(first["list_path"]).read_bytes()
        opened = self.open(first)
        self.assertEqual((opened["total"], opened["returned"]), (243, 200))
        self.assertEqual(opened["rows"][0]["text"], rows[0]["text"])
        second = self.ops.page(self.edit(opened, offset=200))
        self.assertEqual(second["returned"], 43)
        self.ops.save(self.edit(opened, changes=[{"item_id": "item_242", "text": "末条完整新文本", "reviewed": True}]))
        done = self.wait()
        self.assertEqual(done["phase"], "done", done)
        saved = self.store.read_revision()
        self.assertEqual(len(saved["rows"]), 243)
        self.assertEqual(saved["rows"][0]["text"], rows[0]["text"])
        self.assertEqual(saved["rows"][-1]["text"], "末条完整新文本")
        self.assertEqual(saved["rows"][-1]["private_metadata"], rows[-1]["private_metadata"])
        self.assertEqual(saved["rows"][-1]["sha256"], rows[-1]["sha256"])
        self.assertEqual(Path(first["list_path"]).read_bytes(), old_list)
        self.assertEqual(self.drafts.load()["speakers"][self.speaker]["annotation_revision"], saved["revision"])

        self.assertEqual(self.flow.registered, [(str(self.project), self.speaker, "applied")])

    def test_dataset_matches_paths_and_is_read_only_even_without_labels(self):
        rows = self.rows(2)
        folder = Path(rows[0]["path"]).parent
        (folder / "note.txt").write_text("skip", encoding="utf-8")
        self.ops.open(self.scope(dataset_directory=str(folder)))
        first = self.wait()["result"]
        self.assertEqual([r["text"] for r in first["rows"]], ["", ""])
        self.store.save_revision(rows, expected_revision="")
        self.ops.open(self.scope(dataset_directory=str(folder)))
        current = self.wait()["result"]
        self.assertEqual([r["text"] for r in current["rows"]], ["原文 0", "原文 1"])
        self.assertFalse(current["rows"][0]["editable"])
        with self.assertRaises(ProjectOpsError):
            self.ops.save(self.edit(current, changes=[{"item_id": "item_000", "text": "test"}]))
        other = self.root / "不同来源"
        other.mkdir()
        (other / rows[0]["name"]).write_bytes(Path(rows[0]["path"]).read_bytes())
        self.ops.open(self.scope(dataset_directory=str(other)))
        self.assertEqual(self.wait()["result"]["rows"][0]["text"], "")

    def test_partial_needs_explicit_confirmation(self):
        rows = self.rows(); rows[-1].update(text="", status="failed", error="fixture missing")
        first = self.store.save_revision(rows, expected_revision="", allow_partial=True)
        opened = self.open(first)
        self.ops.save(self.edit(opened, changes=[{"item_id": "item_000", "text": "新文本"}]))
        failed = self.wait()
        self.assertEqual(failed["error_code"], "annotation_partial_unconfirmed")
        self.assertEqual(self.store.current_revision(), first["revision"])
        self.ops.save(self.edit(opened, changes=[{"item_id": "item_000", "text": "新文本"}], confirmed_partial=True))
        done = self.wait()
        self.assertEqual(done["phase"], "done", done)
        self.assertEqual(self.store.read_revision()["rows"][-1]["status"], "failed")

    def test_active_revision_advance_rejects_stale_edit_without_retry(self):
        first = self.store.save_revision(self.rows(), expected_revision="")
        opened = self.open(first)
        newer = self.store.save_revision(first["rows"], expected_revision=first["revision"])
        self.ops.save(self.edit(opened, changes=[{"item_id": "item_000", "text": "不得覆盖"}]))
        failed = self.wait()
        self.assertEqual(failed["error_code"], "annotation_conflict")
        self.assertEqual(self.store.current_revision(), newer["revision"])

    def test_original_adopt_transaction_rolls_back_pointer_when_draft_write_fails(self):
        first = self.store.save_revision(self.rows(), expected_revision="")
        opened = self.open(first)
        before = self.drafts.path.read_bytes()
        with patch.object(self.drafts, "patch_speaker", side_effect=ValueError("fixture draft write denied")):
            self.ops.save(self.edit(opened, changes=[{"item_id": "item_000", "text": "新版本保留历史"}]))
            failed = self.wait()
        self.assertEqual(failed["phase"], "failed")
        self.assertEqual(self.store.current_revision(), first["revision"])
        self.assertEqual(self.drafts.path.read_bytes(), before)
        self.assertGreater(len(self.store.list_revisions()), 1)

    def test_input_advance_after_candidate_publication_is_not_rebased(self):
        first = self.store.save_revision(self.rows(), expected_revision="")
        opened = self.open(first)
        original = AnnotationStore.save_revision
        observed = {}
        changed_audio = self.root / "注入的新输入目录"
        changed_audio.mkdir()

        def publish_then_change(store, *args, **kwargs):
            candidate = original(store, *args, **kwargs)
            if kwargs.get("activate") is False:
                observed["candidate"] = candidate["revision"]
                self.drafts.patch_speaker(self.speaker, {"audio_dir": str(changed_audio)},
                                          expected_input_revision=opened["input_revision"])
                observed["advanced_input"] = self.drafts.load()["speakers"][self.speaker]["input_revision"]
            return candidate

        with patch.object(AnnotationStore, "save_revision", publish_then_change):
            self.ops.save(self.edit(opened, changes=[{"item_id": "item_000", "text": "保存中的草稿"}]))
            result = self.wait()
        current = self.drafts.load()["speakers"][self.speaker]
        print("ANNOTATION_INPUT_ADVANCE " + json.dumps({
            "injection": "original patch_speaker after candidate publication; not a real multiprocess test",
            "expected_input": opened["input_revision"], "phase": result["phase"],
            "error_code": result.get("error_code"), "active_unchanged": self.store.current_revision() == first["revision"],
            "current_input": current["input_revision"], "new_input_preserved": current["audio_dir"] == str(changed_audio),
            "candidate_exists": observed.get("candidate") in {row["revision"] for row in self.store.list_revisions()},
            **observed}, ensure_ascii=False))
        self.assertEqual(result["phase"], "failed", "frozen expected input must not be replaced by a later baseline")
        self.assertEqual(self.store.current_revision(), first["revision"])
        self.assertEqual(current["audio_dir"], str(changed_audio))
        self.assertIn(observed["candidate"], {row["revision"] for row in self.store.list_revisions()})

    def test_owner_switch_rejects_page_and_save(self):
        first = self.store.save_revision(self.rows(), expected_revision="")
        opened = self.open(first)
        self.flow.session["speaker_id"] = self.other
        for call in (self.ops.page, self.ops.save):
            with self.assertRaises(ProjectOpsError) as caught:
                call(self.edit(opened, changes=[]))
            self.assertEqual(caught.exception.code, "annotation_editor_context_stale")
        self.assertEqual(self.store.current_revision(), first["revision"])

    def test_japanese_dataset_review_uses_request_language_in_chinese_project(self):
        rows = self.rows()
        for row in rows:
            row.update(language="ja")
        rows[1].update(status="failed", text="")
        first = self.store.save_revision(rows, expected_revision="", allow_partial=True,
                                         metadata={"asr_source": {"language": "ja"}})
        opened = self.open(first)
        self.assertEqual(opened["language"], "ja")
        self.assertTrue(opened["rows"][1]["editable"])
        self.ops.save(self.edit(opened, changes=[{"item_id": "item_001", "text": "了解しました。"}]))
        done = self.wait()
        self.assertEqual(done["phase"], "done", done)
        self.assertEqual(done["result"]["language"], "ja")
        self.assertEqual(self.store.read_revision()["rows"][1]["language"], "ja")

    def test_skipped_and_language_mismatch_rows_are_not_editable(self):
        rows = self.rows(); rows[1].update(status="skipped", text="", skip_reason="fixture unsupported")
        rows[2].update(status="failed", text="", language="ja")
        first = self.store.save_revision(rows, expected_revision="", allow_partial=True)
        opened = self.open(first)
        self.assertFalse(opened["rows"][1]["editable"])
        self.assertFalse(opened["rows"][2]["editable"])
        self.ops.save(self.edit(opened, changes=[{"item_id": "item_001", "text": "不能改变跳过项"}], confirmed_partial=True))
        self.assertEqual(self.wait()["phase"], "failed")
        self.assertEqual(self.store.current_revision(), first["revision"])

    def test_export_and_real_pcm_waveform_use_original_implementations(self):
        first = self.store.save_revision(self.rows(), expected_revision="")
        opened = self.open(first)
        destination = self.root / "导出副本.list"
        self.ops.export(self.edit(opened, destination=str(destination)))
        self.assertEqual(self.wait()["phase"], "done")
        self.assertEqual(destination.read_text(encoding="utf-8").splitlines(), Path(first["list_path"]).read_text(encoding="utf-8").splitlines())
        def cache(digest, blob):
            path=self.root/(digest+".peaks"); path.write_bytes(blob); return path
        with patch("voicepack_service.audio_ops.AudioOps._write_peaks", side_effect=cache):
            self.ops.waveform(self.edit(opened, item_id="item_000"))
            result = self.wait()
        self.assertEqual(result["phase"], "done", result)
        self.assertEqual(result["result"]["duration_ms"], 20)
        self.assertTrue(Path(result["result"]["peaks"]["path"]).is_file())

    def test_candidate_scope_partial_and_active_cas_use_original_adopt(self):
        first = self.store.save_revision(self.rows(), expected_revision="")
        rows = self.rows(); rows[-1].update(text="", status="failed")
        candidate = self.store.save_revision(rows, expected_revision=first["revision"], activate=False)
        listed = self.ops.candidates(self.scope())
        scope = self.scope(revision=candidate["revision"], expected_revision=listed["expected_revision"], input_revision=listed["input_revision"])
        self.ops.adopt(scope)
        self.assertEqual(self.wait()["error_code"], "annotation_partial_unconfirmed")
        self.ops.adopt({**scope, "confirmed_partial": True})
        done = self.wait()
        self.assertEqual(done["phase"], "done", done)
        self.assertTrue(done["session_updated"])
        self.assertEqual(self.store.current_revision(), candidate["revision"])
        self.ops.adopt({**scope, "confirmed_partial": True})
        self.assertEqual(self.wait()["error_code"], "annotation_conflict")
        self.flow.session["speaker_id"] = self.other
        with self.assertRaises(ProjectOpsError):
            self.ops.adopt({**scope, "confirmed_partial": True})


if __name__ == "__main__":
    unittest.main()
