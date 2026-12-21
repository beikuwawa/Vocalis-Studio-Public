"""Narrow cover/link regressions, with actual image decoding in isolated files.

The window/queue are substitutes; browser decode/order is tested separately in
the owned real WebEngine validation, never on a user's open window.
"""
import copy
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from tests.test_author_adaptation_window import Exporter, Preview, Player, document
from voicepack_backend.author_adaptation import AuthorAdaptationStore
from voicepack_backend.storage import write_json
from voicepack_ui.author_adaptation_jobs import run_author_adaptation_job
from voicepack_ui.author_adaptation_window import AuthorAdaptationWindow


class AuthorCoverSyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='封面 同名 ')
        self.root = Path(self.tmp.name)
        self.project = self.root / '项目'
        self.project.mkdir()
        write_json(self.project / 'project.json', {'schema_version': 2, 'layout_version': 2,
            'project_id': 'cover-test', 'name': '封面测试', 'category': 'air', 'speakers': []})
        self.store = AuthorAdaptationStore(self.project)
        self.initial = self.store.load()
        self.exporter = Exporter()
        self.ui = AuthorAdaptationWindow(self.project, {'category': 'air'}, exporter=self.exporter,
            preview_factory=Preview, player_factory=Player)
        self.exporter.finish('1', self.initial)
        self.exporter.finish('2', {'profile': {}})

    def tearDown(self):
        self.ui._jobs.clear()
        self.ui._document['draft'] = None
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Discard):
            self.ui.close()
        self.ui.deleteLater()
        self.app.processEvents()
        self.tmp.cleanup()

    def image(self, name='同名.png', color='#e78722'):
        path = self.root / name
        image = QImage(80, 128, QImage.Format_RGB32)
        image.fill(QColor(color))
        self.assertTrue(image.save(str(path), 'PNG'))
        return path

    def choose(self, path):
        with patch.object(QFileDialog, 'getOpenFileName', return_value=(str(path), '')):
            self.ui._choose_cover()
        self.ui._preview_timer.stop()
        self.ui._refresh_media_preview()
        return self.ui._cover_preview_job

    def complete(self, key):
        arguments = self.exporter.arguments[key]
        try:
            value = run_author_adaptation_job(arguments['operation'], arguments, threading.Event())
        except (OSError, ValueError) as exc:
            self.exporter.finish(key, None, str(exc))
        else:
            self.exporter.finish(key, value)

    def test_unrelated_invalid_fields_do_not_block_cover_or_write_authority(self):
        before = self.store.path.read_bytes()
        self.ui.fields['title'].clear()
        self.ui.fields['link_bilibili'].setText('not-a-url')
        related = {'id': 'unfinished', 'link': 'unfinished link'}
        self.ui._add_related(related)
        key = self.choose(self.image())
        request = self.exporter.arguments[key]
        self.assertEqual([], request['info']['related_voicepacks'])
        self.assertEqual({'cover'}, set(request['media_inputs']))
        self.complete(key)
        self.assertTrue(self.ui.preview.snapshot['cover_data_url'].startswith('data:image/png;base64,'))
        self.assertEqual('', self.ui.preview.snapshot['info']['title'])
        self.assertEqual('not-a-url', self.ui.preview.snapshot['info']['link_bilibili'])
        self.assertEqual(before, self.store.path.read_bytes())
        self.assertFalse(self.ui.save())

    def test_same_path_same_name_new_bytes_refreshes_and_text_edits_do_not_cancel(self):
        path = self.image()
        key = self.choose(path)
        self.complete(key)
        first = self.ui.preview.snapshot['cover_data_url']
        self.image(color='#2468bf')  # overwrite test source, keeping the same path/name
        key = self.choose(path)
        self.ui.fields['author'].setText('new draft name')
        self.complete(key)
        self.assertNotEqual(first, self.ui.preview.snapshot['cover_data_url'])
        self.assertEqual('new draft name', self.ui.preview.snapshot['info']['author'])

    def test_out_of_order_preview_and_removal_never_restore_old_cover_or_error(self):
        one = self.choose(self.image('one.png'))
        two = self.choose(self.image('two.png', '#267eca'))
        self.complete(two)
        latest = self.ui.preview.snapshot['cover_data_url']
        self.exporter.finish(one, {'preview': {'cover_data_url': 'stale'}}, 'stale failure')
        self.assertEqual(latest, self.ui.preview.snapshot['cover_data_url'])
        self.assertNotIn('stale failure', self.ui.status.text())
        three = self.choose(self.image('three.png'))
        self.ui._clear_cover()
        self.complete(three)
        self.assertEqual('', self.ui.preview.snapshot['cover_data_url'])
        self.assertEqual({'clear_cover': True}, self.ui._media_inputs)

    def test_latest_request_wins_even_for_same_selection_revision(self):
        first = self.choose(self.image())
        self.ui._refresh_media_preview()
        second = self.ui._cover_preview_job
        self.complete(second)
        latest = self.ui.preview.snapshot['cover_data_url']
        self.exporter.finish(first, {'preview': {'cover_data_url': 'stale'}})
        self.assertEqual(latest, self.ui.preview.snapshot['cover_data_url'])

    def test_corrupt_and_missing_cover_report_failure_then_replacement_clears_it(self):
        for name, exists in [('corrupt.png', True), ('missing.png', False)]:
            with self.subTest(name=name):
                path = self.root / name
                if exists:
                    path.write_bytes(b'not an image')
                key = self.choose(path)
                self.complete(key)
                self.assertEqual('', self.ui.preview.snapshot['cover_data_url'])
                self.assertIn('操作失败', self.ui.status.text())
                key = self.choose(self.image())
                self.complete(key)
                self.assertTrue(self.ui.preview.snapshot['cover_data_url'])
                self.assertEqual('', self.ui.status.text())

    def test_cover_preview_can_finish_during_draft_write_and_preserves_other_media(self):
        self.ui._preview_data['audio_paths'] = {'existing': 'unchanged.wav'}
        self.ui.fields['author'].setText('pending name')
        self.ui._save_draft()
        key = self.choose(self.image())
        self.assertIsNotNone(key)
        self.complete(key)
        self.assertTrue(self.ui.preview.snapshot['cover_data_url'])
        self.assertEqual({'existing': 'unchanged.wav'}, self.ui._preview_data['audio_paths'])

    def test_save_reopen_and_remove_keep_preview_and_record_consistent(self):
        path = self.image()
        self.complete(self.choose(path))
        first = self.ui.preview.snapshot['cover_data_url']
        self.ui.save()
        saved_job = next(key for key, args in reversed(list(self.exporter.arguments.items()))
            if args['operation'] == 'author_adaptation_save')
        self.complete(saved_job)
        reopened = AuthorAdaptationStore(self.project).load()
        self.assertEqual(first, reopened['preview']['cover_data_url'])
        self.ui._clear_cover()
        self.ui.save()
        saved_job = next(key for key, args in reversed(list(self.exporter.arguments.items()))
            if args['operation'] == 'author_adaptation_save')
        self.complete(saved_job)
        reopened = AuthorAdaptationStore(self.project).load()
        self.assertEqual('', reopened['preview']['cover_data_url'])
        self.assertTrue(path.is_file())

    def test_link_validation_is_shared_and_errors_clear_on_corrected_text(self):
        for key in ('link_bilibili', 'link_wtlive', 'link_liker'):
            with self.subTest(key=key):
                self.ui.fields[key].setText('example.test')
                count = len(self.exporter.arguments)
                self.assertFalse(self.ui.save())
                self.assertEqual(count, len(self.exporter.arguments))
                self.assertTrue(self.ui._link_errors[key].text())
                self.ui.fields[key].setText('https://example.test')
                self.assertEqual('', self.ui._link_errors[key].text())
                self.assertEqual('', self.ui.status.text())
        for key in ('link_qq_group', 'link_feedback', 'link_video'):
            self.ui.fields[key].setText('12345 <script>not executed</script>')
        self.assertTrue(self.ui._validate_link_fields())
        self.assertTrue(self.ui.save())


if __name__ == '__main__':
    unittest.main()
