"""Small related-avatar draft regressions; no browser, model or real work."""
import copy
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from tests.test_author_adaptation_window import Exporter, Player, Preview, document
from voicepack_backend.author_adaptation import AuthorAdaptationStore
from voicepack_backend.storage import write_json
from voicepack_ui.author_adaptation_window import AuthorAdaptationWindow


class AuthorRelatedDraftTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.exporter = Exporter()
        self.ui = AuthorAdaptationWindow(Path("isolated-related-draft"), {"category": "land"},
            exporter=self.exporter, preview_factory=Preview, player_factory=Player)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.ui._jobs.clear()
        self.ui._document["draft"] = None
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Discard):
            self.ui.close()
        self.ui.deleteLater()
        self.app.processEvents()

    def restore(self, media=None):
        original = document()
        info = copy.deepcopy(original["info"])
        info["related_voicepacks"] = [
            {"id": "related-a", "name": "A", "description": "First", "link": "https://example.test/a",
             "preview_audio_files": []},
            {"id": "related-b", "name": "B", "description": "Second", "link": "https://example.test/b",
             "preview_audio_files": []},
        ]
        original["draft"] = {"info": info, "media_inputs": {"related_voicepacks": media or {
            "related-a": {"avatar": "pending-a.png"}, "related-b": {"avatar": "pending-b.png"}}}}
        self.exporter.finish("1", original)
        self.exporter.finish("2", {"profile": {}})

    def submitted_media(self, draft=False):
        self.ui._draft_timer.stop()
        self.ui._save_draft() if draft else self.ui.save()
        return self.exporter.arguments[str(len(self.exporter.arguments))]["media_inputs"]["related_voicepacks"]

    def test_restored_avatar_survives_each_related_text_edit_and_save(self):
        self.restore()
        for field, value in (("name", "Edited"), ("description", "Edited description"),
                             ("link", "https://example.test/changed")):
            with self.subTest(field=field):
                self.ui.related[0].fields[field].setText(value)
                self.assertEqual("pending-a.png", self.ui._media_inputs["related_voicepacks"]["related-a"]["avatar"])
        self.assertEqual("pending-a.png", self.submitted_media()["related-a"]["avatar"])

    def test_audio_edit_and_other_row_removal_preserve_only_matching_avatar(self):
        self.restore()
        second = self.ui.related[1]
        second.audio.set_rows([{"id": "sample-b", "name": "sample", "source_file": ""}])
        second.audio.paths = {"sample-b": "pending-sample.wav"}
        second.changed.emit()
        self.assertEqual("pending-b.png", self.ui._media_inputs["related_voicepacks"]["related-b"]["avatar"])
        self.ui._remove_related(self.ui.related[0])
        media = self.submitted_media(draft=True)
        self.assertEqual({"related-b"}, set(media))
        self.assertEqual("pending-b.png", media["related-b"]["avatar"])
        self.assertEqual({"sample-b": "pending-sample.wav"}, media["related-b"]["preview_audio_files"])
        second.audio.set_rows([])
        second.changed.emit()
        self.assertNotIn("preview_audio_files", self.ui._media_inputs["related_voicepacks"]["related-b"])

    def test_explicit_clear_survives_restoration_and_new_choice_replaces_it(self):
        self.restore({"related-a": {"clear_avatar": True}, "related-b": {"avatar": "pending-b.png"}})
        row = self.ui.related[0]
        row.fields["description"].setText("Keep the explicit clear")
        self.assertEqual({"clear_avatar": True}, self.ui._media_inputs["related_voicepacks"]["related-a"])
        with patch.object(QFileDialog, "getOpenFileName", return_value=("replacement.png", "")):
            row.choose_avatar()
        self.assertEqual({"avatar": "replacement.png"}, self.submitted_media()["related-a"])

    def test_removed_row_does_not_pass_avatar_to_new_stable_id(self):
        self.restore()
        self.ui._remove_related(self.ui.related[0])
        self.ui._add_related({"id": "related-c", "name": "C", "preview_audio_files": []})
        self.ui.related[1].fields["description"].setText("New row")
        media = self.submitted_media()
        self.assertEqual({"related-b"}, set(media))
        self.assertEqual("pending-b.png", media["related-b"]["avatar"])

    def test_restored_selection_and_clear_reach_real_small_media_save(self):
        with tempfile.TemporaryDirectory(prefix="related-draft-") as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            write_json(project / "project.json", {"schema_version": 2, "layout_version": 2,
                "project_id": "related-draft", "name": "Fixture", "category": "land", "speakers": []})
            image = QImage(8, 8, QImage.Format_RGB32)
            image.fill(QColor("#e78722"))
            source = root / "avatar.png"
            self.assertTrue(image.save(str(source), "PNG"))
            store = AuthorAdaptationStore(project)
            original = store.load()
            info = copy.deepcopy(original["info"])
            info["related_voicepacks"] = [{"id": "related-a", "name": "A", "preview_audio_files": []}]
            restored = store.save_draft(info, original["revision"],
                {"related_voicepacks": {"related-a": {"avatar": str(source)}}})
            self.exporter.finish("1", restored)
            self.exporter.finish("2", {"profile": {}})
            self.ui.related[0].fields["name"].setText("Restored then edited")
            self.ui.save()
            request = self.exporter.arguments[str(len(self.exporter.arguments))]
            saved = store.save(request["info"], request["media_inputs"],
                expected_revision=request["expected_revision"])
            self.assertIn("related-a-avatar", saved["media"])
            preserved_asset = project / saved["media"]["related-a-avatar"]["path"]
            self.assertTrue(store.load()["preview"]["related_avatar_data_urls"]["related-a"])
            cleared = store.save_draft(saved["info"], saved["revision"],
                {"related_voicepacks": {"related-a": {"clear_avatar": True}}})
            self.ui._fill(cleared)
            self.ui.related[0].fields["description"].setText("Still cleared")
            result = store.save(self.ui._info(), self.ui._media_inputs,
                expected_revision=cleared["revision"])
            self.assertNotIn("related-a", result["preview"]["related_avatar_data_urls"])
            result = store.save(result["info"], expected_revision=result["revision"])
            self.assertNotIn("related-a", result["preview"]["related_avatar_data_urls"])
            self.assertTrue(preserved_asset.is_file())
            self.assertTrue(source.is_file())


if __name__ == "__main__":
    unittest.main()
