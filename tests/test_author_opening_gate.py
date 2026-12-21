"""Only the opening geometry/first-card gate; no backend, media or models."""
import json
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QDialog, QMainWindow, QMessageBox, QWidget
from shiboken6 import isValid
from voicepack_ui.author_adaptation_window import AuthorAdaptationWindow, LocalAuthorCard, _PreviewBridge
from voicepack_ui import author_adaptation_host as host_module
from tests.test_author_adaptation_window import Exporter, Player, Preview


class _View(QWidget):
    def stop(self):
        pass


class AuthorOpeningGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def card(self):
        card = LocalAuthorCard()
        card._bridge = _PreviewBridge(card)
        card._bridge.publish({'info': {'title': 'isolated'}})
        card._sent_initial_snapshot = True
        card._page = QObject(card)
        card.web = _View(card)
        card._stack.addWidget(card.web)
        card._stack.setCurrentWidget(card._cover_layer)
        self.addCleanup(card.deleteLater)
        self.addCleanup(card.shutdown)
        return card

    def test_document_load_is_not_a_reveal_and_stale_revision_is_rejected(self):
        card = self.card()
        card._page_loaded(True)
        card._first_frame_timer.stop()
        self.assertFalse(card._view_ready)
        self.assertFalse(card.error_label.isHidden())
        ready = {'ready': True, 'revision': card._bridge._revision-1, 'width': 300, 'height': 130}
        card._first_frame_checked(json.dumps(ready),card._load_generation,card._page)
        self.assertIsNone(card._ready_candidate)
        ready['revision'] += 1
        card._first_frame_checked(json.dumps(ready),card._load_generation,card._page)
        card._reveal_timer.stop()
        card._reveal_first_frame()
        self.assertTrue(card._view_ready)
        self.assertTrue(card._cover_layer.isHidden())

    def test_failure_and_close_prevent_late_ready_from_revealing(self):
        card = self.card()
        card._page_loaded(True)
        generation = card._load_generation
        value = json.dumps({'ready':True,'revision':card._bridge._revision,'width':300,'height':130})
        card._first_frame_failed('isolated renderer failure')
        card._first_frame_checked(value,generation,card._page)
        card._reveal_first_frame()
        self.assertFalse(card._view_ready)
        self.assertIsNone(card._ready_candidate)
        card.shutdown()
        card._first_frame_checked(value,card._load_generation,card._page)
        self.assertFalse(card._first_frame_timer.isActive())
        self.assertFalse(card._reveal_timer.isActive())

    def test_initial_split_and_opaque_background_are_set_before_show(self):
        class PreparedPreview(Preview):
            def _prepare_surface(self):self.prepared_hidden=not self.window().isVisible()
        window = AuthorAdaptationWindow(Path('opening-only'),{'category':'air'},exporter=Exporter(),
            preview_factory=PreparedPreview,player_factory=Player)
        window._prepare_open()
        self.assertTrue(window.preview.prepared_hidden)
        self.assertFalse(window.isVisible())
        before=(window.splitter.sizes(),window.preview.size())
        self.assertAlmostEqual(before[0][0]/sum(before[0]),2/3,delta=.035)
        self.assertEqual(255,window.palette().window().color().alpha())
        self.assertEqual(1,window.windowOpacity())
        window.show();self.app.processEvents()
        self.assertEqual(before,(window.splitter.sizes(),window.preview.size()))
        window._jobs.clear()
        with patch.object(QMessageBox,'question',return_value=QMessageBox.Discard):window.close()
        window.deleteLater()

    def test_host_captures_background_before_mapping_editor(self):
        events=[]
        parent=QMainWindow();parent.resize(500,320);page=QWidget(parent);parent.setCentralWidget(page)
        page.project=Path('opening-host-only');page.config={'category':'air'}
        page.controller=SimpleNamespace(exporter=None)
        class Window(QDialog):
            closed=Signal()
            def __init__(self,*args,parent=None,**kwargs):super().__init__(parent)
            def set_package_context(self,rows):return True
            def _prepare_open(self):events.append('geometry')
            def showEvent(self,event):events.append('show');super().showEvent(event)
            def request_close(self):self.closed.emit();return self.close()
        parent.show();self.app.processEvents()
        original=host_module._BackgroundBlur.refresh
        def captured(layer):events.append('capture');return original(layer)
        host=host_module._AuthorHost(self.app)
        with patch.object(host_module._BackgroundBlur,'refresh',captured):window=host.open(page,Window)
        self.assertLess(events.index('geometry'),events.index('capture'))
        self.assertLess(events.index('capture'),events.index('show'))
        self.assertIs(host.open(page,Window),window)
        window.request_close();self.app.processEvents()
        self.assertIsNone(host.overlay)
        if isValid(window):window.deleteLater()
        host.deleteLater();parent.close();parent.deleteLater()


if __name__=='__main__':
    unittest.main()
