"""Local presentation scheduling; no model, real project or user's window."""
import copy
import json
import os
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget
from voicepack_ui.author_adaptation_window import _PreviewBridge, LocalAuthorCard
from voicepack_ui.author_adaptation_host import _BackgroundBlur


class AuthorUpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def cleanup_widget(self, widget):
        widget.close()
        widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.app.processEvents()

    def test_bridge_snapshot_complete_but_text_delta_does_not_repeat_cover(self):
        bridge = _PreviewBridge()
        wire = []
        bridge.changed.connect(lambda text: wire.append(json.loads(text)))
        full = {'info': {'title': 'first', 'tags': ['空战']},
            'cover_data_url': 'data:image/png;base64,' + 'a' * 100000,
            'labels': {'load': 'Load', 'reduce_motion': True}}
        bridge.publish(full)
        updated = copy.deepcopy(full)
        updated['info']['title'] = 'last'
        bridge.publish(updated)
        self.assertEqual({'info', '_revision'}, set(wire[-1]))
        self.assertEqual({'title': 'last'}, wire[-1]['info'])
        snapshot = json.loads(bridge.snapshot())
        self.assertEqual(full['cover_data_url'], snapshot['cover_data_url'])
        self.assertEqual('last', snapshot['info']['title'])
        self.assertTrue(snapshot['_reset'])
        bridge.publish(updated)
        self.assertEqual(2, len(wire))

    def test_local_card_coalesces_burst_and_keeps_latest_snapshot(self):
        card = LocalAuthorCard()
        self.addCleanup(self.cleanup_widget, card)
        card._bridge = _PreviewBridge(card)
        wire = []
        card._bridge.changed.connect(wire.append)
        card.set_snapshot({'info': {'title': 'initial'}, 'cover_data_url': 'same bytes'})
        self.assertEqual(1, len(wire))  # initial content is immediate, not an empty shell
        wire.clear()
        for number in range(60):
            card.set_snapshot({'info': {'title': str(number)}, 'cover_data_url': 'same bytes'})
        self.assertEqual([], wire)
        QTest.qWait(90)
        self.assertEqual(1, len(wire))
        self.assertEqual('59', json.loads(card._bridge.snapshot())['info']['title'])
        card.shutdown()

    def test_close_before_delayed_engine_init_creates_no_browser(self):
        card = LocalAuthorCard()
        self.addCleanup(self.cleanup_widget, card)
        with patch.object(card, '_create_webengine') as create:
            card.show()
            card.set_snapshot({'info': {'title': 'pending'}})
            card.shutdown()
            QTest.qWait(50)
            create.assert_not_called()
            self.assertFalse(card._publish_timer.isActive())

    def test_engine_creation_error_is_visible_without_automatic_retry(self):
        card = LocalAuthorCard()
        self.addCleanup(self.cleanup_widget, card)
        with patch.object(card, '_create_webengine', side_effect=OSError('isolated init failure')) as create:
            card.show()
            QTest.qWait(40)
            self.assertIn('isolated init failure', card.error_label.text())
            card.hide(); card.show()
            QTest.qWait(40)
            self.assertEqual(1, create.call_count)
        card.shutdown()

    def test_resize_and_hide_show_reuse_baked_blur_without_recapture(self):
        parent = QWidget()
        self.addCleanup(self.cleanup_widget, parent)
        parent.resize(640, 400)
        parent.show()
        self.app.processEvents()
        with patch.object(parent, 'grab', wraps=parent.grab) as capture:
            blur = _BackgroundBlur(parent)
            QTest.qWait(40)
            self.assertEqual(1, capture.call_count)
            self.assertFalse(blur.pixmap().isNull())
            self.assertIsNone(blur.graphicsEffect())
            for number in range(100):
                parent.resize(640 + number, 400 + number)
                self.app.processEvents()
            parent.hide(); parent.show()
            QTest.qWait(140)
            self.assertEqual(1, capture.call_count)
            self.assertEqual(parent.rect(), blur.geometry())
            blur.release()
            self.app.processEvents()

    def test_immediate_save_reads_latest_text_without_waiting_for_preview(self):
        from tests.test_author_adaptation_window import Exporter, Preview, Player, document
        from voicepack_ui.author_adaptation_window import AuthorAdaptationWindow
        exporter = Exporter()
        window = AuthorAdaptationWindow('isolated-presentation', {'category': 'air'}, exporter=exporter,
            preview_factory=Preview, player_factory=Player)
        exporter.finish('1', document())
        exporter.finish('2', {'profile': {}})
        for number in range(60):
            window.fields['title'].setText('latest ' + str(number))
        self.assertTrue(window.save())
        self.assertEqual('latest 59', exporter.arguments['3']['info']['title'])
        window._jobs.clear()
        window._document['draft'] = None
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Discard):
            window.close()
        self.cleanup_widget(window)

    def test_nonvisible_player_is_lazy_and_forwards_to_existing_player_once(self):
        from unittest.mock import Mock
        from voicepack_ui.author_adaptation_window import _DeferredAuthorPlayer
        existing = QWidget()
        existing.set_audio = Mock()
        existing.stop = Mock()
        existing.shutdown = Mock()
        factory = Mock(return_value=existing)
        player = _DeferredAuthorPlayer(factory)
        self.addCleanup(self.cleanup_widget, player)
        player.stop()
        QTest.qWait(25)
        factory.assert_not_called()
        player.set_audio('isolated.wav', expected_sha256='fixture', private_copy=True)
        factory.assert_called_once_with()
        existing.set_audio.assert_called_once_with('isolated.wav', expected_sha256='fixture', private_copy=True)
        player.show()
        QTest.qWait(25)
        factory.assert_called_once()
        player.stop(); player.shutdown()
        existing.stop.assert_called_once()
        existing.shutdown.assert_called_once()

    def test_closing_hidden_player_does_not_create_multimedia_backend(self):
        from unittest.mock import Mock
        from voicepack_ui.author_adaptation_window import _DeferredAuthorPlayer
        factory = Mock()
        player = _DeferredAuthorPlayer(factory)
        self.addCleanup(self.cleanup_widget, player)
        player.show(); player.shutdown()
        QTest.qWait(30)
        factory.assert_not_called()

    def test_real_pool_immediate_save_is_independent_of_pending_card_refresh(self):
        import tempfile
        import time
        from pathlib import Path
        from voicepack_backend.application_paths import ApplicationPaths
        from voicepack_backend.author_adaptation import AuthorAdaptationStore
        from voicepack_backend.storage import write_json
        from voicepack_ui.audio_processing_coordinator import AudioExportCoordinator
        from voicepack_ui.author_adaptation_window import AuthorAdaptationWindow
        from tests.test_author_adaptation_window import Player
        with tempfile.TemporaryDirectory(prefix='预览 合并 保存 ') as folder:
            root=Path(folder);project=root/'项目';project.mkdir()
            write_json(project/'project.json', {'schema_version':2,'layout_version':2,
                'project_id':'presentation-save','name':'独立测试','category':'air','speakers':[]})
            with patch('voicepack_backend.application_paths.get_app_paths',return_value=ApplicationPaths(root/'app')):
                coordinator=AudioExportCoordinator(self.app)
                window=AuthorAdaptationWindow(project,{'category':'air'},exporter=coordinator,
                    preview_factory=LocalAuthorCard,player_factory=Player)
                def wait(predicate):
                    deadline=time.monotonic()+3
                    while not predicate() and time.monotonic()<deadline:
                        self.app.processEvents();time.sleep(.005)  # let Python worker acquire the GIL
                    self.assertTrue(predicate())
                try:
                    wait(lambda: bool(window._document) and not window._jobs)
                    window.preview._bridge=_PreviewBridge(window.preview)
                    window.preview._flush_snapshot()
                    for number in range(60):window.fields['title'].setText('最新文字 '+str(number))
                    self.assertTrue(window.preview._publish_timer.isActive())
                    self.assertTrue(window.save())
                    wait(lambda: not window._busy())
                    self.assertEqual('最新文字 59', AuthorAdaptationStore(project).load()['info']['title'])
                    self.assertTrue(window.close())
                finally:
                    from PySide6.QtCore import QThreadPool
                    coordinator.cancel_all()
                    QThreadPool.globalInstance().waitForDone(5000)
                    self.app.processEvents()
                    with patch.object(QMessageBox,'question',return_value=QMessageBox.Discard):
                        self.cleanup_widget(window)
                    coordinator.deleteLater()
                    self.app.processEvents()


if __name__ == '__main__':
    unittest.main()
