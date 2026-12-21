"""Host lifecycle fixtures: no WebEngine, models, actual projects or user GUI."""
import copy
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QCoreApplication, QEvent, Qt, Signal
from PySide6.QtWidgets import QApplication, QDialog, QGraphicsOpacityEffect, QMainWindow, QWidget
from shiboken6 import isValid
from voicepack_ui import author_adaptation_host as module


class _FakeWindow(QDialog):
    closed = Signal()

    def __init__(self, project, config, parent=None, *, exporter=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.project, self.config, self.exporter = project, copy.deepcopy(config), exporter
        self.allow_close, self.accept_banks = True, True
        self.close_requests, self.package_updates = 0, []
        self.resize(200, 130)

    def set_package_context(self, rows):
        if not self.accept_banks:
            return False
        self.package_updates.append(copy.deepcopy(rows))
        return True

    def request_close(self):
        self.close_requests += 1
        return self.close()

    def closeEvent(self, event):
        if not self.allow_close:
            event.ignore()
            return
        self.closed.emit()
        event.accept()


class AuthorAdaptationHostTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='author-host-')
        self.addCleanup(self.temp.cleanup)
        self.parents, self.pages, self.windows = [], [], []
        self.main, self.page = self.page_fixture('air')

    def page_fixture(self, category, *, language='zh'):
        parent = QMainWindow()
        parent.resize(640, 420)
        page = QWidget(parent)
        parent.setCentralWidget(page)
        page.project = Path(self.temp.name) / category
        page.config = {'project_id': category, 'name': category, 'category': category, 'language': language}
        page.controller = SimpleNamespace(exporter=object())
        parent.show()
        self.app.processEvents()
        self.parents.append(parent)
        self.pages.append(page)
        return parent, page

    def factory(self, *args, **kwargs):
        window = _FakeWindow(*args, **kwargs)
        self.windows.append(window)
        return window

    def flush(self):
        self.app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def tearDown(self):
        host = module._host()
        window = host.current_window()
        if window is not None:
            window.allow_close = True
            window.request_close()
        for parent in self.parents:
            if isValid(parent):
                parent.close()
                parent.deleteLater()
        self.flush()

    def test_repeated_open_reuses_one_nonmodal_window_and_exporter(self):
        first = module.open_author_adaptation(self.page, self.factory)
        second = module.open_author_adaptation(self.page, self.factory)
        self.assertIs(first, second)
        self.assertEqual(len(self.windows), 1)
        self.assertEqual(first.windowModality(), Qt.WindowModality.NonModal)
        self.assertIs(first.exporter, self.page.controller.exporter)
        self.assertEqual(len(first.package_updates), 1)
        self.assertTrue(self.main.isEnabled())

    def test_close_veto_retains_owner_draft_and_parent(self):
        window = module.open_author_adaptation(self.page, self.factory)
        window.allow_close = False
        overlay = module._host().overlay
        self.assertFalse(module.prepare_author_close(self.page))
        self.assertIs(module._host().window, window)
        self.assertIs(module._host().overlay, overlay)
        self.assertTrue(window.isVisible())
        self.assertTrue(self.main.isVisible())
        self.assertTrue(self.main.isEnabled())
        self.assertFalse(module.author_context_change_allowed(self.page,
            Path(self.temp.name) / 'new-project', {'name': 'new'}))

    def test_other_owner_cannot_replace_window_until_request_close_accepts(self):
        original = module.open_author_adaptation(self.page, self.factory)
        original.allow_close = False
        other_main, other_page = self.page_fixture('land')
        self.assertIsNone(module.open_author_adaptation(other_page, self.factory))
        self.assertEqual(len(self.windows), 1)
        self.assertIs(module._host().owner(), self.page)
        original.allow_close = True
        replacement = module.open_author_adaptation(other_page, self.factory)
        self.flush()
        self.assertIsNotNone(replacement)
        self.assertIs(module._host().owner(), other_page)
        self.assertIs(replacement.parentWidget(), other_main)
        self.assertTrue(self.main.isVisible())
        self.assertEqual(len(self.windows), 2)

    def test_same_context_does_not_prompt_but_language_switch_does(self):
        window = module.open_author_adaptation(self.page, self.factory)
        window.allow_close = False
        self.assertTrue(module.author_context_change_allowed(self.page, self.page.project, self.page.config))
        self.assertEqual(window.close_requests, 0)
        japanese = dict(self.page.config, language='jp')
        self.assertFalse(module.author_context_change_allowed(self.page, self.page.project, japanese))
        self.assertEqual(window.close_requests, 1)
        self.assertEqual(self.page.config['language'], 'zh')

    def test_only_owner_close_is_relevant(self):
        window = module.open_author_adaptation(self.page, self.factory)
        window.allow_close = False
        _, other = self.page_fixture('land')
        self.assertTrue(module.prepare_author_close(other))
        self.assertEqual(window.close_requests, 0)

    def test_nested_close_confirmation_cannot_open_a_second_window(self):
        window = module.open_author_adaptation(self.page, self.factory)
        _, other = self.page_fixture('land')
        nested = []
        request = window.request_close
        def confirm():
            nested.append(module.open_author_adaptation(other, self.factory))
            nested.append(module.prepare_author_close(self.page))
            return request()
        window.request_close = confirm
        self.assertTrue(module.prepare_author_close(self.page))
        self.assertEqual(nested, [None, False])
        self.assertEqual(len(self.windows), 1)
        self.assertIsNone(module._host().window)

    def test_deferred_save_close_does_not_resume_a_refused_project_switch(self):
        window = module.open_author_adaptation(self.page, self.factory)
        window.allow_close = False
        _, other = self.page_fixture('land')
        self.assertIsNone(module.open_author_adaptation(other, self.factory))
        # The fake editor completes its asynchronous save later and closes.
        window.allow_close = True
        window.request_close()
        self.flush()
        self.assertIsNone(module._host().window)
        self.assertEqual(len(self.windows), 1)
        self.assertTrue(self.main.isVisible())
        self.assertEqual(self.page.config['project_id'], 'air')

    def test_blur_uses_separate_layer_preserves_effects_and_tracks_resize(self):
        effect = QGraphicsOpacityEffect(self.page)
        effect.setOpacity(.93)
        self.page.setGraphicsEffect(effect)
        window = module.open_author_adaptation(self.page, self.factory)
        overlay = module._host().overlay
        self.assertIs(self.page.graphicsEffect(), effect)
        self.assertIsNone(overlay.graphicsEffect())  # resize scales a baked snapshot
        self.assertIsNotNone(overlay._blur_item.graphicsEffect())
        self.assertIsNone(window.graphicsEffect())
        self.assertIs(overlay.parentWidget(), self.main)
        self.assertTrue(overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.main.resize(780, 530)
        self.flush()
        self.assertEqual(overlay.geometry(), self.main.rect())
        self.assertTrue(self.main.isEnabled())
        self.assertTrue(module.prepare_author_close(self.page))
        self.flush()
        self.assertIsNone(module._host().overlay)
        self.assertIs(self.page.graphicsEffect(), effect)
        self.assertTrue(self.main.isVisible())

    def test_destroyed_window_clears_singleton_and_overlay(self):
        window = module.open_author_adaptation(self.page, self.factory)
        window.deleteLater()
        self.flush()
        self.assertIsNone(module._host().current_window())
        self.assertIsNone(module._host().overlay)
        self.assertIsNone(module._host().owner())
        replacement = module.open_author_adaptation(self.page, self.factory)
        self.assertIsNotNone(replacement)
        self.assertEqual(len(self.windows), 2)

    def test_parent_destruction_clears_orphan_window_and_blur_references(self):
        module.open_author_adaptation(self.page, self.factory)
        self.main.deleteLater()
        self.flush()
        self.assertIsNone(module._host().current_window())
        self.assertIsNone(module._host().overlay)
        self.assertIsNone(module._host().owner())

    def test_initialization_failure_does_not_leave_blur_or_disable_parent(self):
        with self.assertRaisesRegex(RuntimeError, 'fixture failed'):
            module.open_author_adaptation(self.page,
                lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('fixture failed')))
        self.assertIsNone(module._host().current_window())
        self.assertIsNone(module._host().overlay)
        self.assertTrue(self.main.isVisible())
        self.assertTrue(self.main.isEnabled())

    def succeeded(self):
        return {'operation': 'fmod_build', 'status': 'succeeded',
            'outputs': [str(Path(self.temp.name) / 'Desktop' / 'aircraft_gui.bank')],
            'output_paths': [str(Path(self.temp.name) / 'must-not-be-cached.bank')]}

    def test_banks_use_only_successful_explicit_outputs_without_file_io(self):
        result = self.succeeded()
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('host must not read banks')), \
             patch.object(Path, 'stat', side_effect=AssertionError('host must not stat banks')):
            self.assertTrue(module.update_author_banks(self.page, result))
        window = module.open_author_adaptation(self.page, self.factory)
        self.assertEqual(window.package_updates[-1], [{'path': result['outputs'][0],
            'relative_path': 'aircraft_gui.bank'}])
        self.assertNotIn(result['output_paths'][0], str(window.package_updates))
        for change in ({'status': 'failed'}, {'status': 'unverified'}, {'cancelled': True},
                       {'operation': 'export'}, {'outputs': []}, {'outputs': ['relative.bank']},
                       {'outputs': [str(Path(self.temp.name) / 'not-a-bank.wav')]}):
            self.assertFalse(module.update_author_banks(self.page, dict(result, **change)))
        self.assertEqual(len(window.package_updates), 1)

    def test_busy_bank_update_is_cached_until_next_explicit_open(self):
        window = module.open_author_adaptation(self.page, self.factory)
        window.accept_banks = False
        result = self.succeeded()
        self.assertTrue(module.update_author_banks(self.page, result))
        self.assertEqual(window.package_updates, [[]])
        window.accept_banks = True
        self.assertIs(module.open_author_adaptation(self.page, self.factory), window)
        self.assertEqual(window.package_updates[-1][0]['relative_path'], 'aircraft_gui.bank')
        self.assertEqual(len(window.package_updates), 2)

    def test_bank_cache_does_not_cross_project_language_or_mutate_input(self):
        result = self.succeeded()
        before = copy.deepcopy(result)
        self.assertTrue(module.update_author_banks(self.page, result))
        result['outputs'].append('not cached')
        cached = getattr(self.page, module._BANK_ATTRIBUTE)
        self.assertEqual(cached['files'], [{'path': before['outputs'][0],
            'relative_path': 'aircraft_gui.bank'}])
        self.page.config = dict(self.page.config, language='en')
        window = module.open_author_adaptation(self.page, self.factory)
        self.assertEqual(window.package_updates, [[]])
        self.assertEqual(before['outputs'], [str(Path(self.temp.name) / 'Desktop' / 'aircraft_gui.bank')])
