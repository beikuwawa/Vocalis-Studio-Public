"""Two-phase close with isolated Qt/storage and inert model/FMOD fixtures."""
import os
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QRunnable, QTimer
from PySide6.QtWidgets import QApplication

from tests import test_tools_controller as controller_fixtures
from voicepack_backend.audio_export import item_export_key
from voicepack_ui.tools_window import ToolsProjectWindow
from voicepack_ui.project_store import ToolProjectDraft


class _HeldRead(QRunnable):
    def __init__(self, entered, release):
        super().__init__()
        self.entered, self.release = entered, release

    def run(self):
        self.entered.set()
        self.release.wait(5)


class ToolsCloseProtocolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.fixture = controller_fixtures.ToolsControllerTests(
            'test_tools_direct_and_hidden_generation_signal_never_submit_model_task')
        self.fixture.app = self.app
        self.fixture.setUp()
        self.fixture.begin()
        self.fixture.drain()
        self.view, self.controller = self.fixture.view, self.fixture.controller
        self.packaging = self.view.packaging_page.controller
        self.panel = self.view.export_settings_panel
        self.assertTrue(self.panel.flush())
        self.controller._visible_timer.stop()
        self.generation = self.controller._generation
        self.host = SimpleNamespace(view=self.view, controller=self.controller)

    def tearDown(self):
        self.packaging._jobs.clear()
        self.packaging._active = False
        self.panel._error = ''
        self.fixture.tearDown()

    def assert_live(self):
        for component in (self.view, self.controller, self.panel, self.packaging):
            self.assertFalse(component._closed)
            self.assertFalse(component._closing)
        self.assertEqual(self.controller._generation, self.generation)
        self.assertTrue(self.panel._bus_connected)
        self.assertTrue(self.view.workspace_pages.isEnabled())
        self.assertFalse(self.controller._visible_timer.isActive(),
                         'a refused close must not activate an originally stopped timer')

    def assert_scheduling_and_signal_live(self):
        values = []
        self.assertTrue(self.controller._schedule('after-refusal', lambda _: 'alive', values.append))
        self.fixture.drain()
        self.assertEqual(values, ['alive'])
        item = {'project_id': self.controller.project_id, 'speaker_id': self.controller.speaker_id,
                'task_id': 'fixture-source', 'item_id': self.controller.store['order'][0]}
        with patch.object(self.controller, '_audio_item', return_value=item), \
                patch.object(self.controller, '_bind') as bind:
            self.fixture.exporter.signals.preparation_changed.emit(
                str(self.controller.project), item_export_key(item), {'state': 'ready'})
            bind.assert_called_once_with(item['item_id'])

    def test_busy_packaging_refuses_without_tearing_down_any_participant(self):
        for operation in ('fmod_build', 'save_fmod_association', 'accept_external_products'):
            with self.subTest(operation=operation):
                self.packaging._active = True
                self.packaging._jobs['fixture-only'] = {
                    'operation': operation, 'generation': self.packaging.generation}
                with patch.object(self.packaging, 'deactivate', wraps=self.packaging.deactivate) as stop:
                    self.assertFalse(ToolsProjectWindow._settle(self.host))
                    stop.assert_not_called()
                self.assertTrue(self.packaging._active)
                self.assert_live()
                self.packaging._jobs.clear()
        self.packaging._active = False
        self.assert_scheduling_and_signal_live()

    def test_settings_save_refusal_keeps_draft_bus_controller_and_page_live(self):
        self.panel.target.setValue(-12.5)
        self.panel.timer.stop()
        self.panel._error = 'isolated injected save failure'
        with patch.object(self.panel.store, 'save', side_effect=AssertionError('must not overwrite')):
            self.assertFalse(ToolsProjectWindow._settle(self.host))
        self.assertTrue(self.panel._dirty)
        self.assertEqual(self.panel.target.value(), -12.5)
        self.assert_live()
        self.assert_scheduling_and_signal_live()

    def test_real_window_project_switch_refuses_without_replacing_old_workspace(self):
        window = ToolsProjectWindow(self.fixture.store, self.fixture.manager, animate=False)
        window.view, window.controller = self.view, self.controller
        window.project = self.controller.project
        window.stack.addWidget(self.view)
        target = self.fixture.store.create_tool_project(ToolProjectDraft(category='air',
            name='separate target', parent_dir=self.fixture.parent, language='en'))
        self.packaging._jobs['held-build'] = {'operation': 'fmod_build',
                                              'generation': self.packaging.generation}
        try:
            with patch('voicepack_ui.tools_window.ToolsWorkbench',
                       side_effect=AssertionError('refused switch must not construct a replacement')):
                self.assertFalse(window.open_project(target))
            self.assertIs(window.view, self.view)
            self.assertIs(window.controller, self.controller)
            self.assertEqual(window.project, self.controller.project)
            self.assert_live()
            self.assert_scheduling_and_signal_live()
        finally:
            window.stack.removeWidget(self.view)
            self.view.setParent(None)
            window.view = window.controller = None
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_slot_read_timeout_rejects_new_requests_but_keeps_existing_callback(self):
        entered, release = threading.Event(), threading.Event()
        values, attempted = [], []
        self.controller._schedule('accepted-read', lambda _: (entered.set(), release.wait(5), 'old')[-1], values.append)
        self.fixture.wait_for(entered.is_set)
        original = self.controller.prepare_shutdown
        def during_close():
            attempted.append(self.controller._schedule('unrelated', lambda _: 'bad', values.append))
            self.controller.export([self.controller.store['order'][0]])
            self.controller.import_audio(self.controller.store['order'][0], 'unused.wav')
            attempted.append(self.view.shutdown())
        QTimer.singleShot(0, during_close)
        try:
            with patch.object(self.controller, 'prepare_shutdown', side_effect=lambda: original(timeout=.03)):
                self.assertFalse(ToolsProjectWindow._settle(self.host))
            self.assertEqual(attempted, ['', False])
            self.assertEqual(self.fixture.exporter.publishes, [])
            self.assert_live()
        finally:
            release.set()
            self.fixture.drain()
        self.assertEqual(values, ['old'])
        self.assert_scheduling_and_signal_live()

    def test_settings_read_timeout_does_not_disconnect_bus_or_closed_children(self):
        entered, release = threading.Event(), threading.Event()
        self.panel.pool.start(_HeldRead(entered, release))
        self.fixture.wait_for(entered.is_set)
        original = self.panel.prepare_shutdown
        try:
            with patch.object(self.panel, 'prepare_shutdown', side_effect=lambda: original(timeout=.03)):
                self.assertFalse(ToolsProjectWindow._settle(self.host))
            self.assert_live()
            self.assert_scheduling_and_signal_live()
        finally:
            release.set()
            self.fixture.wait_for(lambda: not self.panel.pool.activeThreadCount())

    def test_accepted_followup_save_failure_is_rechecked_before_commit(self):
        def fail(_):
            raise ValueError('isolated followup save failure')
        self.controller._schedule('accepted-read', lambda _: 'read',
            lambda _: self.controller._schedule('accepted-write', fail, writing=True))
        self.assertFalse(ToolsProjectWindow._settle(self.host))
        self.assertIn('accepted-write', self.controller._write_errors)
        self.assert_live()
        self.assert_scheduling_and_signal_live()

    def test_success_drains_accepted_write_chain_and_commits_once(self):
        completed, reentrant = [], []
        def finish_read(value):
            completed.append(value)
            self.assertTrue(self.controller._schedule('accepted-write', lambda _: 'saved',
                                                      completed.append, writing=True))
        self.controller._schedule('accepted-read', lambda _: 'read', finish_read)
        QTimer.singleShot(0, lambda: reentrant.append(self.view.shutdown()))
        old_token = self.panel._token
        with patch.object(self.view.player, 'shutdown', wraps=self.view.player.shutdown) as player_close:
            self.assertTrue(ToolsProjectWindow._settle(self.host))
            self.assertTrue(ToolsProjectWindow._settle(self.host))
            player_close.assert_called_once()
        self.assertEqual(reentrant, [False])
        self.assertEqual(completed, ['read', 'saved'])
        self.assertTrue(all(component._closed for component in
                            (self.view, self.controller, self.panel, self.packaging)))
        self.assertEqual(self.controller._generation, self.generation + 1)
        self.assertEqual(self.panel._token, old_token + 1)
        self.assertFalse(self.panel._bus_connected)
        with patch.object(self.controller, '_bind') as bind:
            self.fixture.exporter.signals.preparation_changed.emit(
                str(self.controller.project), 'late-old-generation', {'state': 'ready'})
            bind.assert_not_called()

    def test_closed_packaging_reopens_and_ignores_old_context_result(self):
        page, controller = self.view.packaging_page, self.packaging
        old_generation = controller.generation
        controller._jobs['old-read'] = {'operation': 'check_products',
                                       'generation': old_generation, 'intent': ''}
        page.set_busy('check_products', True)
        self.assertTrue(page.shutdown())
        self.assertFalse(page._busy['check_products'])
        target = self.fixture.store.create_tool_project(ToolProjectDraft(category='air',
            name='reopened packaging', parent_dir=self.fixture.parent, language='en'))
        config = self.fixture.store.load_project(target)
        self.assertTrue(page.set_context(target, config))
        self.assertFalse(controller._closed)
        self.assertFalse(controller._shutdown_prepared)
        before = controller.audit.copy()
        controller._finished('old-read', {'alignment_ok': True, 'from_old_project': True}, '')
        self.assertEqual(controller.audit, before)
        self.assertEqual(controller.project, target.resolve())


if __name__ == '__main__':
    unittest.main()
