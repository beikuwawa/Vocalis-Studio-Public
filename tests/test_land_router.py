"""Qt navigation barriers; model/page execution is deliberately not simulated."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QWidget
from PySide6.QtCore import Signal
from voicepack_ui.air_workspace import AudioPageRouter


class _Page(QWidget):
    def __init__(self, dirty=False, save=True):
        super().__init__()
        self._closed = False
        self.dirty = dirty
        self.export_settings_panel = SimpleNamespace(dirty=False, flush=Mock(return_value=True))
        self.save_current = Mock(return_value=save)


class _LandPage(_Page):
    free_requested = Signal()
    speaker_requested = Signal(str)
    task_submitted = Signal(str)

    def __init__(self, parent=None, **kwargs):
        super().__init__()
        self.setParent(parent)
        self._closed = False
        self.set_context = Mock()
        self.settings_panel = SimpleNamespace(parameters_editor=SimpleNamespace(
            device_controls=SimpleNamespace(detect=Mock())))


class LandNavigationBarriers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.router = AudioPageRouter(manager=Mock())
        self.old = ("old", {"category": "land"}, "p1", "s1", "v4")
        self.router._context = self.old

    def tearDown(self):
        self.router.close()
        self.router.deleteLater()
        self.app.processEvents()

    def page(self, **kwargs):
        page = _Page(**kwargs)
        self.router.pages.addWidget(page)
        self.router.pages.setCurrentWidget(page)
        return page

    def test_failed_current_text_does_not_change_project_or_construct_new_page(self):
        page = self.page(dirty=True, save=False)
        self.assertFalse(self.router.set_context("new", {"category": "land"}, "p2", "s2"))
        self.assertEqual(self.router._context, self.old)
        self.assertIs(self.router.pages.currentWidget(), page)
        self.assertIsNone(self.router.land)

    def test_hidden_land_write_barrier_precedes_router_context_change(self):
        self.page()
        land = _Page()
        land.controller = SimpleNamespace(flush_pending=Mock(return_value=False))
        self.router.land = land
        self.router.pages.addWidget(land)
        self.assertFalse(self.router.set_context("new", {"category": "air"}, "p2", "s2"))
        self.assertEqual(self.router._context, self.old)
        land.controller.flush_pending.assert_called_once()

    def test_show_land_does_not_change_view_before_old_writes_succeed(self):
        self.page()
        land = _Page()
        land.controller = SimpleNamespace(flush_pending=Mock(return_value=False))
        land.set_context = Mock()
        self.router.land = land
        self.router.pages.addWidget(land)
        self.router.show_land()
        land.set_context.assert_not_called()
        land.controller.flush_pending.assert_called_once()

    def test_show_free_refuses_failed_saved_text_instead_of_hiding_it(self):
        page = self.page(dirty=True, save=False)
        self.router.show_free()
        self.assertIs(self.router.pages.currentWidget(), page)
        self.assertIsNone(self.router.free)

    def test_closed_land_page_is_rebuilt_instead_of_reviving_disconnected_controller(self):
        self.page()
        retired = _LandPage()
        retired._closed = True
        retired.controller = SimpleNamespace(flush_pending=Mock(return_value=True))
        self.router.land = retired
        self.router.pages.addWidget(retired)
        new_controller = SimpleNamespace(set_context=Mock())
        with patch("voicepack_ui.land_workspace.LandVoicepackWorkspace", _LandPage), \
                patch("voicepack_ui.land_controller.LandWorkspaceController", return_value=new_controller):
            self.router.show_land()
        self.assertIsNot(self.router.land, retired)
        self.assertIs(self.router.pages.currentWidget(), self.router.land)
        self.assertEqual(self.router.pages.indexOf(retired), -1)
        new_controller.set_context.assert_called_once_with(*self.old)
