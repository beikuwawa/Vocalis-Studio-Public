"""Audio-only view geometry/interaction. Qt offscreen and player fixture."""
import copy
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDropEvent, QFont, QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QPlainTextEdit

from tests.test_land_workspace import _Player, audited_store
from tests.test_project_layout_resources import normalized_fixture
from voicepack_ui.tools_workbench import ToolsWorkbench, _AudioDrop


class ToolsWorkbenchTests(unittest.TestCase):
    def test_navigation_wraps_full_filename_without_changing_mapping(self):
        from PySide6.QtWidgets import QStyleOptionViewItem
        before = copy.deepcopy(self.view.model.items)
        identity = self.select_first()
        index = self.view.model.index_for_slot(identity)
        self.assertEqual(before[identity]['filename'], index.data())
        self.assertEqual(Qt.TextElideMode.ElideNone, self.view.tree.textElideMode())
        option = QStyleOptionViewItem()
        option.initFrom(self.view.tree)
        size = self.view.tree.itemDelegate().sizeHint(option, index)
        self.assertGreater(size.height(), option.fontMetrics.height() + 12)
        self.assertEqual('artillery', self.view.categories.itemText(0))
        self.assertEqual(before, self.view.model.items)

    def test_air_completion_uses_current_language_and_stops_when_hidden(self):
        from voicepack_backend.air_voicepack import ensure_air_language, load_air_store
        root = Path(self.temporary.name) / '空战 UI'
        config = dict(normalized_fixture(root, 'air'), workflow='tools')
        ensure_air_language(root, 'zh', expected_project_id='p1')
        ensure_air_language(root, 'en', expected_project_id='p1')
        self.view.set_context(root, config, 'p1', 's1')
        with patch.object(self.view.completion_monitor, 'set_context') as context:
            self.view.set_store(load_air_store(root))
            self.assertEqual('zh', context.call_args.args[-1]['language'])
            self.view.language.setCurrentIndex(self.view.language.findData('en'))
            self.view.set_store(load_air_store(root))
            self.assertEqual('en', context.call_args.args[-1]['language'])
        self.assertFalse(self.view.completion_bar.isHidden())
        self.view.hide()
        self.assertIsNone(self.view.completion_monitor._context)
        self.assertIsNone(self.view._completion_key)

    def test_tool_navigation_has_no_checkboxes_or_lyrics_edit_save_entries(self):
        identity = self.select_first()
        index = self.view.model.index_for_slot(identity)
        self.assertIsNone(index.data(Qt.ItemDataRole.CheckStateRole))
        self.assertFalse(index.flags() & Qt.ItemFlag.ItemIsUserCheckable)
        self.assertNotIn('不会生成音频', index.data(Qt.ItemDataRole.ToolTipRole))
        self.assertIn('逐条拖入音频', index.data(Qt.ItemDataRole.ToolTipRole))
        self.assertFalse(any(button.text() == '保存台词表' for button in self.view.findChildren(QPushButton)))
        self.assertFalse(self.view.findChildren(QPlainTextEdit))
        self.assertFalse(any('台词' in action.text() or '保存' in action.text()
                             for menu in self.view.findChildren(__import__('PySide6.QtWidgets', fromlist=['QMenu']).QMenu)
                             for action in menu.actions()))

    def test_tool_empty_wave_and_disabled_export_are_explicit(self):
        self.assertIn('拖入一个音频文件', self.view.wave.empty_label)
        identity = next(key for key, row in self.view.model.items.items() if not row.get('current_audio'))
        self.assertTrue(self.view.select_slot(identity))
        emitted = []
        self.view.export_requested.connect(emitted.append)
        self.assertFalse(self.view.export_button.isEnabled())
        self.assertIn('尚无就绪音轨', self.view.export_button.toolTip())
        QTest.mouseClick(self.view.export_button, Qt.MouseButton.LeftButton)
        self.assertEqual(emitted, [])
        self.assertIsNone(self.view.player.audio_path)

    def test_exact_english_labels_keep_chinese_meanings_in_tooltips(self):
        import re
        original = copy.deepcopy(self.view.model.items)
        identity = next(key for key, row in original.items() if re.search('[\u4e00-\u9fff]', row.get('description', '')))
        self.assertTrue(self.view.select_slot(identity))
        index = self.view.model.index_for_slot(identity)
        self.assertEqual(original[identity]['filename'], index.data())
        self.assertIn(original[identity]['description'], index.data(Qt.ItemDataRole.ToolTipRole))
        self.assertIn(original[identity]['stem'], index.data(Qt.ItemDataRole.ToolTipRole))
        family = next(iter(self.view.model.family_nodes.values()))
        family_index = self.view.model.createIndex(family.parent_node.children.index(family), 0, family)
        self.assertEqual(family.data['source_key'], family_index.data())
        self.assertEqual(original, self.view.model.items)

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle('Fusion')
        font = Path('C:/Windows/Fonts/msyh.ttc')
        if font.is_file():
            QFontDatabase.addApplicationFont(str(font))
        cls.app.setFont(QFont('Microsoft YaHei UI', 10))

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='tools UI 中文 ')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / '项目'
        self.config = normalized_fixture(self.root, 'land')
        with patch('voicepack_ui.synthesis_settings.SynthesisSettingsPanel.__init__', side_effect=AssertionError('GSV UI constructed')):
            self.view = ToolsWorkbench(player=_Player())
        self.view.resize(1320, 850)
        self.view.set_context(self.root, self.config, 'p1', 's1')
        self.store = audited_store()
        self.view.set_store(self.store)
        self.view.show()
        QTest.qWait(30)

    def tearDown(self):
        self.view.close()
        self.view.deleteLater()
        self.app.processEvents()

    def select_first(self):
        identity = self.store['order'][0]
        self.assertTrue(self.view.select_slot(identity))
        self.app.processEvents()
        return identity

    def bind(self, identity):
        track = {'base_id': 'base1', 'edit_revision': 0, 'base_specification': {'sample_rate': 48000},
            'edit_state': {'segments': [[0, 48000]]}}
        descriptor = {'source': 'prepared', 'path': str(self.root / '处理音轨.wav'), 'sha256': 'a' * 64,
            'state': 'ready', 'wave': {'frames': 44100, 'sample_rate': 44100, 'peaks': [(-.3, .5)] * 100}}
        self.view.set_playback(identity, descriptor, track)
        return descriptor, track

    def test_no_gsv_controls_and_controller_signal_contract(self):
        names = [button.text() for button in self.view.findChildren(QPushButton)]
        self.assertFalse(any('生成' in value or '训练' in value or '预热' in value for value in names))
        self.assertEqual(self.view.tabs.count(), 2)
        self.assertTrue(self.view.tabs.isTabEnabled(1))
        for name in ('generate_requested', 'text_changed', 'slot_selected', 'playback_requested', 'import_requested',
                'silence_requested', 'allocation_requested', 'undo_allocation_requested', 'edit_requested',
                'export_requested', 'retry_requested', 'remedy_requested', 'cancel_requested'):
            self.assertTrue(hasattr(self.view, name), name)

    def test_all_slots_and_existing_categories_are_preserved(self):
        self.assertEqual(len(self.view.model.items), 1103)
        self.assertEqual(self.store, audited_store())
        self.view.sections.setCurrentIndex(self.view.sections.findData('radio'))
        self.view.categories.setCurrentIndex(self.view.categories.findData('additional_01'))
        self.assertEqual(len(self.view.model.slot_nodes), 97)
        self.view.categories.setCurrentIndex(self.view.categories.findData('information'))
        self.assertEqual(len(self.view.model.slot_nodes), 312)

    def test_first_show_resize_and_column_fill_without_fixed_large_width(self):
        for width, height in ((800, 620), (1100, 760), (1500, 900)):
            self.view.resize(width, height)
            self.app.processEvents()
            viewport = self.view.tree.viewport().width()
            self.assertGreater(viewport, 100)
            self.assertLessEqual(abs(self.view.tree.columnWidth(0) - viewport), 3)
            for widget in (self.view.export_button, self.view.export_more, self.view.import_button, self.view.wave):
                point = widget.mapTo(self.view, widget.rect().bottomRight())
                self.assertLessEqual(point.x(), self.view.width(), widget.objectName())
                self.assertLessEqual(point.y(), self.view.height(), widget.objectName())
        self.view.resize(800, 620)
        self.view.settings_toggle.setChecked(True)
        self.app.processEvents()
        self.assertTrue(self.view.sidebar.isVisible())
        self.assertFalse(self.view.left.isVisible())
        self.view.resize(1400, 900)
        self.app.processEvents()
        self.assertTrue(self.view.sidebar.isVisible())
        self.assertTrue(self.view.left.isVisible())

    def test_small_window_settings_remain_accessible_and_navigation_returns(self):
        self.select_first()
        self.view.resize(860, 690)
        self.app.processEvents()
        self.assertFalse(self.view.sidebar.isVisible())
        self.view.settings_toggle.click()
        self.view.export_settings_panel.processing_toggle.setChecked(True)
        self.app.processEvents()
        self.assertTrue(self.view.sidebar.isVisible())
        self.assertFalse(self.view.left.isVisible())
        self.assertTrue(self.view.wave.isVisible())
        self.assertTrue(self.view.export_settings_panel.target.isVisible())
        self.assertGreaterEqual(self.view.wave.width(), 250)
        self.view.settings_toggle.click()
        self.app.processEvents()
        self.assertTrue(self.view.left.isVisible())
        self.assertFalse(self.view.sidebar.isVisible())
        self.assertIn('单个PCM WAV', self.view.drop_note.text())

    def test_single_current_wave_keeps_native_timeline_and_edit_actions_without_autoplay(self):
        from PySide6.QtWidgets import QComboBox
        from voicepack_ui.air_waveform import WaveformEditor
        identity = self.select_first()
        descriptor, track = self.bind(identity)
        self.assertEqual(self.view.player.play_calls, 0)

        self.assertEqual(self.view.wave.frames, 48000)
        self.assertEqual(self.view.findChildren(WaveformEditor), [self.view.wave])
        self.assertFalse(hasattr(self.view, 'overview'))
        self.view.wave.selection = (100, 2000)
        self.view.wave.selectionChanged.emit((100, 2000))
        events = []
        self.view.edit_requested.connect(lambda *args: events.append(args))
        self.view.keep.click()
        self.assertEqual(events, [(identity, 'keep', (100, 2000))])
        self.view.reselect.click()
        self.assertIsNone(self.view.wave.selection)
        self.assertFalse(self.view.playback_controls.findChildren(QComboBox))
        requested = []
        self.view.playback_requested.connect(lambda *args: requested.append(args))
        self.view._source_changed('preview')  # Historical callback cannot select another lane.
        self.assertEqual(requested, [(identity, 'prepared', False)])
        self.assertIsNone(self.view.player.audio_path)
        self.assertEqual(self.view.player.play_calls, 0)

    def test_late_wave_for_same_verified_source_updates_without_reload(self):
        identity = self.select_first()
        descriptor = {'source': 'prepared', 'path': str(self.root / 'source.wav'), 'sha256': 'c' * 64}
        self.view.set_playback(identity, descriptor)
        stops = self.view.player.stops
        descriptor['wave'] = {'frames': 8000, 'sample_rate': 8000, 'peaks': [(-.2, .3)] * 20}
        self.view.set_playback(identity, descriptor)
        self.assertEqual(self.view.wave.frames, 8000)
        self.assertEqual(self.view.wave.peaks, descriptor['wave']['peaks'])
        self.assertEqual(self.view.player.stops, stops)

    def test_strict_drop_single_current_slot_and_busy_lock(self):
        identity = self.select_first()
        a, b = self.root / 'one.wav', self.root / 'two.wav'
        a.write_bytes(b'fixture')
        b.write_bytes(b'fixture')
        accepted = []
        self.view.import_requested.connect(lambda *args: accepted.append(args))
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(a)), QUrl.fromLocalFile(str(b))])
        event = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, mime,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        self.view.center.dropEvent(event)
        self.assertEqual(accepted, [])
        mime.setUrls([QUrl.fromLocalFile(str(a))])
        event = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, mime,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        self.view.center.dropEvent(event)
        self.assertEqual(len(accepted), 1)
        self.assertEqual(accepted[0][0], identity)
        self.assertEqual(Path(accepted[0][1]), a)
        self.view.set_busy(True)
        self.view.center.dropEvent(event)
        self.assertEqual(len(accepted), 1)

    def test_export_scope_does_not_edit_stored_lyrics_or_generate(self):
        identity = self.select_first()
        edited, exported, generated = [], [], []
        self.view.text_changed.connect(lambda *args: edited.append(args))
        self.view.export_requested.connect(exported.append)
        self.view.generate_requested.connect(generated.append)
        before = copy.deepcopy(self.view.model.items)
        self.view._export('current')
        self.assertEqual(edited, [])
        self.assertEqual(before, self.view.model.items)
        self.assertEqual(exported, [[identity]])
        self.assertEqual(generated, [])

    def test_single_export_control_retains_ranges_and_retry_is_failure_only(self):
        names = [button.text() for button in self.view.findChildren(QPushButton) if button.isVisible()]
        self.assertNotIn('更多', names)
        self.assertNotIn('更多导出', names)
        self.assertTrue(self.view.retry_load.isHidden())
        self.assertEqual([action.text() for action in self.view.export_more.menu().actions()],
                         ['导出当前分类', '导出整包已完成项'])
        requested = []
        self.view.export_requested.connect(requested.append)
        self.view.export_more.menu().actions()[0].trigger()
        self.assertEqual(requested[-1], [identity for identity in self.view.model.order
            if self.view.model.in_category(self.view.model.items[identity])])
        self.view.set_load_error('模拟触发载入失败')
        self.assertTrue(self.view.retry_load.isVisible())
        self.view.set_store(self.store)
        self.assertTrue(self.view.retry_load.isHidden())

    def test_product_completion_is_separate_from_audio_ready_and_task_progress(self):
        identity = self.select_first()
        before = copy.deepcopy(self.view.model.items)
        self.assertEqual(self.view.edit_title.text(), before[identity]['filename'])
        snapshot = {'total': len(before), 'completed': {identity: {'path': 'target.wav'}},
            'incomplete': {key: '目标文件尚不存在' for key in before if key != identity},
            'unknown': {}, 'errors': {}, 'checking': False}
        self.view._completion_changed(snapshot)
        self.assertEqual(self.view.completion_bar.completed, 1)
        self.assertIn('已完成 1', self.view.summary.text())
        self.assertIn('已核验就绪 0', self.view.summary.text())
        index = self.view.model.index_for_slot(identity)
        self.assertEqual(index.data(), before[identity]['filename'])
        self.assertIsNotNone(index.data(Qt.ItemDataRole.DecorationRole))
        self.assertIn('目标文件存在', index.data(Qt.ItemDataRole.ToolTipRole))
        self.assertIsNone(index.data(Qt.ItemDataRole.CheckStateRole))
        self.view.set_progress(None, '处理中')
        self.assertEqual(self.view.completion_bar.completed, 1)
        self.assertTrue(self.view.progress.isHidden())
        self.assertEqual(before, self.view.model.items)
        self.view.sections.setCurrentIndex(self.view.sections.findData('radio'))
        self.assertEqual(self.view.edit_title.text(), '选择一个触发槽位')
        self.assertEqual(self.view.completion_bar.completed, 1)

    def test_air65_projection_preserves_native_source_scope(self):
        from voicepack_backend.air_voicepack import read_air_mapping
        self.config['category'] = 'air'
        self.view.set_context(self.root, self.config, 'p1', 's1')
        import json
        path = Path(__file__).parents[1] / 'voicepack_backend/data/air_lyrics_en_v1.json'
        template = json.loads(path.read_text('utf-8'))
        rows = template.get('entries') or template.get('items')
        if isinstance(rows, list):
            items = {row['trigger_id']: row for row in rows}
        else:
            items = rows
        store = {'items': items, 'order': list(items)}
        before = copy.deepcopy(store)
        self.view.set_store(store)
        self.assertEqual(len(self.view.model.items), 65)
        self.assertEqual(store, before)
        self.assertFalse(self.view.sections.isVisible())
        self.assertTrue(self.view.language.isVisible())

    def test_sidebar_reflow_explicit_apply_and_locate_actions(self):
        identity = self.select_first()
        apply, locate = [], []
        self.view.apply_processing_requested.connect(apply.append)
        self.view.locate_export_requested.connect(locate.append)
        self.view.resize(1500, 900)
        self.view.settings_toggle.setChecked(True)
        panel = self.view.export_settings_panel
        panel.processing_toggle.setChecked(True)
        panel.toggle.setChecked(True)
        self.app.processEvents()
        self.assertEqual(self.view.sidebar.horizontalScrollBar().maximum(), 0)
        self.assertIn('导入后处理', panel.processing_toggle.text())
        for widget in (panel.target, panel.tolerance, panel.peak, panel.rate, panel.channels):
            self.assertGreater(widget.width(), 30)
            point = widget.mapTo(self.view.sidebar.widget(), widget.rect().bottomRight())
            self.assertLessEqual(point.x(), self.view.sidebar.widget().width())
        self.view.apply_processing.click()
        self.view.locate_export.click()
        self.assertEqual(apply, [identity])
        self.assertEqual(locate, [identity])


if __name__ == '__main__':
    unittest.main()
