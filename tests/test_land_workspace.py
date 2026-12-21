"""Focused real Qt view tests with explicit execution/player test doubles.

These checks exercise GUI interactions, not GSV, audio quality or native audio
hardware.  The land coordinator owns the real file/processing operations.
"""
from __future__ import annotations

import copy
import hashlib
import os
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QVBoxLayout, QWidget

from voicepack_ui.land_workspace import LandTreeModel, LandVoicepackWorkspace
from voicepack_ui.land_display_groups import (ADDITIONAL_FILENAMES,
    ADDITIONAL_FILENAMES_SHA256, display_category)
from voicepack_backend.land_lyrics import load_default_land_template


def audited_store():
    template = load_default_land_template()
    return {"items": {row["item_id"]: copy.deepcopy(row) for row in template["items"]},
        "order": [row["item_id"] for row in template["items"]],
        "groups": template["groups"], "families": template["families"]}


def fixture_store(count=12):
    items, order, families = {}, [], {}
    for number in range(count):
        identity = f"{number + 1:064x}"
        section = ("crew", "information", "situation")[number % 3]
        group_id = section + ":test"
        family_id = group_id + ":family" + str(number % 2)
        # Explicit special stems are distinct identities, not regex variants.
        stem = ("event_0_1", "event_v1.1", "event_1")[number % 3] + "_" + str(number)
        items[identity] = {"item_id": identity, "section": section, "group_id": group_id,
            "family_id": family_id, "stem": stem, "filename": stem + ".wav",
            "description": "试验槽位 " + str(number), "text": "" if number % 2 == 0 else "测试台词",
            "text_revision": 0, "current_audio": None, "history": [], "status": "incomplete"}
        order.append(identity)
        families[family_id] = {"family_id": family_id, "label": "测试家族 " + str(number % 2)}
    return {"items": items, "order": order, "families": families,
        "groups": {section + ":test": {"label": "测试分组"} for section in ("crew", "information", "situation")}}


class _Settings(QWidget):
    from PySide6.QtCore import Signal
    speaker_requested = Signal(str)
    settings_changed = Signal()
    dirty = False

    def __init__(self, parent=None, **kwargs):
        super().__init__(parent)
        QVBoxLayout(self).addWidget(QLabel("合成设置 · 测试替身"))
        self.contexts = []

    def set_context(self, *values):
        self.contexts.append(values)

    def save_current(self):
        return True

    def reference_request(self):
        raise ValueError("测试替身不提供模型预热")

    def shutdown(self):
        return True


class _Export(QWidget):
    dirty = False

    def set_context(self, *values):
        self.context = values

    def set_scroll_area(self, value):
        self.area = value

    def flush(self):
        return True


class _Player(QWidget):
    def __init__(self, parent=None, **kwargs):
        super().__init__(parent)
        self.audio_path, self.stops, self.play_calls = None, 0, 0

    def set_audio(self, path, **kwargs):
        self.audio_path = Path(path) if path else None
        self.expected = kwargs.get("expected_sha256")

    def stop(self):
        self.stops += 1

    def replay(self):
        self.play_calls += 1

    def shutdown(self):
        self.stop()


class LandModelTests(unittest.TestCase):
    def test_explicit_special_stems_and_empty_text_are_preserved(self):
        model = LandTreeModel()
        store = fixture_store()
        model.set_store(store)
        self.assertEqual(12, len(model.items))
        self.assertEqual(4, len(model.slot_nodes))
        self.assertEqual("", model.items[store["order"][0]]["text"])
        self.assertEqual(store, fixture_store())  # the view does not mutate its caller's snapshot
        model.section = "radio"
        model.rebuild()
        self.assertEqual(8, len(model.slot_nodes))
        self.assertTrue(all(node.data["section"] in {"information", "situation"}
            for node in model.slot_nodes.values()))

    def test_audited_filename_categories_cover_exact_1103_slots_without_mutating_mapping(self):
        store = audited_store()
        before = copy.deepcopy(store)
        expected = {"crew:artillery": 32, "crew:aviation": 3, "crew:chief_m": 31,
            "crew:commander": 239, "crew:driver": 146, "crew:gunner": 102,
            "crew:loader": 75, "information": 312, "situation": 66, "additional_01": 97}
        model, seen = LandTreeModel(), set()
        model.set_store(store)
        for category, count in expected.items():
            model.section = "crew" if category.startswith("crew:") else "radio"
            model.category = category
            model.rebuild()
            ids = set(model.slot_nodes)
            self.assertEqual(count, len(ids), category)
            self.assertFalse(seen.intersection(ids))
            seen.update(ids)
            self.assertTrue(all(display_category(node.data) == category for node in model.slot_nodes.values()))
            for node in model.family_nodes.values():
                self.assertEqual(node.data["source_key"], node.data["label"])
        self.assertEqual(set(store["items"]), seen)
        self.assertEqual(before, store)
        self.assertEqual(97, len(ADDITIONAL_FILENAMES))
        manifest = "\n".join(sorted(ADDITIONAL_FILENAMES)) + "\n"
        self.assertEqual(ADDITIONAL_FILENAMES_SHA256, hashlib.sha256(manifest.encode()).hexdigest())
        for family in store["families"]:
            self.assertEqual(1, len({display_category(store["items"][key]) for key in family["member_ids"]}))

    def test_large_store_uses_one_tree_model_and_does_not_make_cell_widgets(self):
        model = LandTreeModel()
        model.set_store(fixture_store(1103))
        self.assertEqual(1103, len(model.items))
        self.assertEqual(368, len(model.slot_nodes))
        self.assertEqual(1, model.rowCount())
        group = model.index(0, 0)
        family = model.index(0, 0, group)
        leaf = model.index(0, 0, family)
        self.assertEqual(family, model.parent(leaf))
        self.assertEqual(group, model.parent(family))
        self.assertFalse(model.parent(group).isValid())

    def test_edits_emit_stable_id_and_checked_selection_is_independent(self):
        model = LandTreeModel()
        store = fixture_store()
        model.set_store(store)
        identity = store["order"][0]
        emissions = []
        model.textEdited.connect(lambda *args: emissions.append(args))
        self.assertTrue(model.setData(model.index_for_slot(identity, 1), "新台词"))
        self.assertEqual([(identity, "新台词")], emissions)
        self.assertEqual("", store["items"][identity]["text"])
        model.setData(model.index_for_slot(identity), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
        self.assertEqual({identity}, model.checked)
        model.editable = False
        self.assertFalse(model.setData(model.index_for_slot(identity, 1), "不应写入"))

    def test_list_family_metadata_uses_family_identity_not_its_group(self):
        model = LandTreeModel()
        store = fixture_store()
        store["groups"] = [dict(value, group_id=key) for key, value in store["groups"].items()]
        store["families"] = [dict(value, group_id="crew:test", family_id=key)
            for key, value in store["families"].items()]
        model.set_store(store)
        self.assertEqual(6, len(model.families))
        self.assertTrue(all(node.data["label"].startswith("测试家族") for node in model.family_nodes.values()))


class LandWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.patches = [patch("voicepack_ui.land_workspace.SynthesisSettingsPanel", _Settings),
            patch("voicepack_ui.land_workspace.ExportSettingsPanel", _Export),
            patch("voicepack_ui.land_workspace.AudioPlayer", _Player)]
        for context in self.patches:
            context.start()
        self.page = LandVoicepackWorkspace(manager=object())
        self.page.resize(1100, 850)
        self.page.show()
        self.store = fixture_store(1103)
        self.page.set_store(self.store)
        self.app.processEvents()

    def tearDown(self):
        self.page.close()
        self.page.deleteLater()
        self.app.processEvents()
        for context in reversed(self.patches):
            context.stop()

    def test_extended_selection_exports_only_visible_selection_without_action_misfires(self):
        store = fixture_store(4)
        for number, identity in enumerate(store['order']):
            store['items'][identity].update(section='crew', group_id='crew:test',
                family_id='single:' + identity, text='测试台词')
        self.page.set_store(store)
        self.app.processEvents()
        identities = store['order']
        self.page.model.checked = {identities[0]}  # Legacy hidden checks must be irrelevant.
        generated, exported, edited = [], [], []
        self.page.generate_requested.connect(generated.append)
        self.page.export_requested.connect(exported.append)
        self.page.text_changed.connect(lambda *args: edited.append(args))

        def click(number, modifier=Qt.KeyboardModifier.NoModifier, column=0):
            index = self.page.model.index_for_slot(identities[number], column)
            self.page.tree.scrollTo(index)
            self.app.processEvents()
            QTest.mouseClick(self.page.tree.viewport(), Qt.MouseButton.LeftButton,
                modifier, self.page.tree.visualRect(index).center())
            self.app.processEvents()

        for identity in identities:
            index = self.page.model.index_for_slot(identity)
            self.assertIsNone(index.data(Qt.ItemDataRole.CheckStateRole))
            self.assertFalse(index.flags() & Qt.ItemFlag.ItemIsUserCheckable)
        click(0)
        self.assertEqual(self.page.selected_slot_ids(), identities[:1])
        click(2, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.page.selected_slot_ids(), [identities[0], identities[2]])
        click(2, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.page.selected_slot_ids(), identities[:1])
        click(1)
        self.assertEqual(self.page.selected_slot_ids(), [identities[1]])
        click(3, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(self.page.selected_slot_ids(), identities[1:])
        self.page._export_selected()
        self.assertEqual(exported, [identities[1:]])
        click(0, Qt.KeyboardModifier.ControlModifier, column=3)
        self.assertEqual(self.page.selected_slot_ids(), identities)
        click(0, Qt.KeyboardModifier.ControlModifier, column=2)
        self.assertEqual(self.page.selected_slot_ids(), identities[1:])
        self.assertEqual(generated, [])
        self.assertEqual(edited, [])
        self.assertEqual(self.page.player.play_calls, 0)
        self.assertFalse(self.page.editor.isVisible())
        click(0, column=3)
        self.assertEqual(generated, [identities[0]])
        self.assertFalse(self.page.wave.acceptDrops())
        self.page.expand_slot(identities[0])
        self.assertTrue(self.page.wave.acceptDrops())
        imports = []
        self.page.import_requested.connect(lambda *args: imports.append(args))
        self.page.set_busy(True)
        self.assertFalse(self.page.wave.acceptDrops())
        self.page.wave.audioDropped.emit('D:/isolated/fixture.wav')
        self.assertEqual(imports, [])
        self.page.set_busy(False)
        self.assertTrue(self.page.wave.acceptDrops())
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile('D:/isolated/fixture.wav')])
        self.page.wave.selection = (0, 20)
        event = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, mime,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        self.page.wave.dropEvent(event)
        self.assertFalse(event.isAccepted())
        self.assertEqual(self.page.wave.selection, (0, 20))
        self.assertEqual(imports, [])
        self.page.wave.clear_selection()
        event = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, mime,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        self.page.wave.dropEvent(event)
        self.assertTrue(event.isAccepted())
        self.assertEqual(imports, [(identities[0], 'D:/isolated/fixture.wav')])

    def test_only_preview_column_reveals_track_and_play_preserves_visibility_and_selection(self):
        store = fixture_store(2)
        for identity in store['order']:
            store['items'][identity].update(section='crew', group_id='crew:test',
                family_id='single:' + identity, text='测试台词',
                current_audio={'audio_id': identity}, status='completed')
        self.page.set_store(store)
        identities = store['order']
        for identity in identities:
            self.page.set_playback(identity, {'source': 'prepared', 'state': 'ready',
                'path': 'D:/isolated/' + identity + '.wav', 'sha256': 'a' * 64,
                'wave': {'peaks': [[-.2, .3]], 'frames': 100, 'sample_rate': 1000}})
        playback, generated, exported = [], [], []
        self.page.playback_requested.connect(lambda *args: playback.append(args))
        self.page.generate_requested.connect(generated.append)
        self.page.export_requested.connect(exported.append)

        def click(number, column, button_number=None, modifier=Qt.KeyboardModifier.NoModifier):
            index = self.page.model.index_for_slot(identities[number], column)
            self.page.tree.scrollTo(index)
            self.app.processEvents()
            rectangle = self.page.tree.visualRect(index)
            position = (self.page.delegate._buttons(rectangle)[button_number].center().toPoint()
                        if button_number is not None else rectangle.center())
            QTest.mouseClick(self.page.tree.viewport(), Qt.MouseButton.LeftButton, modifier, position)
            self.app.processEvents()

        for column in (0, 1):
            click(0, column)
            self.assertFalse(self.page.editor.isVisible())
        click(0, 3, 1)
        self.assertEqual(generated, [identities[0]])
        self.assertFalse(self.page.editor.isVisible())
        click(0, 3, 2)
        self.assertEqual(exported, [[identities[0]]])
        self.assertFalse(self.page.editor.isVisible())
        click(0, 3, 0)
        self.assertEqual(playback, [(identities[0], 'prepared', True)])
        self.assertFalse(self.page.editor.isVisible())
        self.assertEqual(self.page._active_slot, identities[0])
        self.assertEqual(self.page.delegate.expanded_slot, '')
        click(0, 2, modifier=Qt.KeyboardModifier.ControlModifier)
        self.assertFalse(self.page.editor.isVisible())
        click(0, 2)
        self.assertTrue(self.page.editor.isVisible())
        self.page.wave.selection = (10, 30)
        click(1, 0)
        self.assertEqual(self.page.wave.selection, (10, 30))
        click(1, 3, 0)
        self.assertEqual(self.page.wave.selection, (10, 30))
        self.assertEqual(self.page._active_slot, identities[0])
        self.assertEqual(len(playback), 1)
        self.page.wave.clear_selection()
        previous_height = self.page.editor.height()
        click(1, 3, 0)
        self.assertTrue(self.page.editor.isVisible())
        self.assertEqual(self.page.editor.height(), previous_height)
        self.assertEqual(self.page._active_slot, identities[1])
        self.assertEqual(self.page.delegate.expanded_slot, identities[1])
        self.assertEqual(playback[-1], (identities[1], 'prepared', True))
        self.page.collapse.click()
        self.assertFalse(self.page.editor.isVisible())
        click(0, 2)
        self.assertTrue(self.page.editor.isVisible())
        click(0, 2)
        self.assertFalse(self.page.editor.isVisible())
        self.assertEqual(set(self.page._descriptors), set(identities))
        self.assertEqual(self.page.player.play_calls, 0)

    def test_empty_state_and_two_section_directory_counts(self):
        self.assertEqual(1103, len(self.page.model.items))
        self.assertIn("368 槽位", self.page.summary.text())
        self.assertEqual(["车组", "无线电"], [self.page.sections.tabText(i) for i in range(self.page.sections.count())])
        self.page.sections.setCurrentIndex(1)
        self.assertIn("368 槽位", self.page.summary.text())
        self.assertIn("无线电 735", self.page.summary.text())
        self.page.set_store({})
        self.assertIs(self.page.list_stack.currentWidget(), self.page.empty)
        self.assertFalse(self.page.fill_button.isEnabled())
        self.assertFalse(self.page.silence_button.isEnabled())

    def test_click_directory_shows_only_its_triggers_and_select_slot_follows_exact_mapping(self):
        store = audited_store()
        original = copy.deepcopy(store)
        self.page.set_store(store)
        self.assertEqual(["artillery", "aviation", "chief_m", "commander", "driver", "gunner", "loader"],
            [self.page.categories.tabText(i) for i in range(self.page.categories.count())])
        self.assertEqual(32, len(self.page.model.slot_nodes))
        submitted = []
        self.page.generate_requested.connect(submitted.append)
        QTest.mouseClick(self.page.sections, Qt.MouseButton.LeftButton, pos=self.page.sections.tabRect(1).center())
        self.app.processEvents()
        self.assertEqual(["信息", "态势", "additional_01"],
            [self.page.categories.tabText(i) for i in range(self.page.categories.count())])
        self.assertEqual(312, len(self.page.model.slot_nodes))
        QTest.mouseClick(self.page.categories, Qt.MouseButton.LeftButton, pos=self.page.categories.tabRect(2).center())
        self.app.processEvents()
        self.assertEqual("additional_01", self.page.model.category)
        self.assertEqual(97, len(self.page.model.slot_nodes))
        self.assertIn("无线电 / additional_01", self.page.summary.text())
        self.assertIn("无线电 475", self.page.summary.text())
        self.assertIn("全表 1103", self.page.summary.text())
        other = next(key for key, row in store["items"].items() if row["section"] == "situation")
        self.assertTrue(self.page.select_slot(other))
        self.assertEqual("situation", self.page.model.category)
        self.assertEqual(66, len(self.page.model.slot_nodes))
        self.assertEqual(other, self.page.current_slot_id())
        self.assertEqual([], submitted)
        self.assertEqual(0, self.page.player.play_calls)
        self.assertEqual(original, store)

    def test_directory_switch_commits_text_and_limits_selection_and_scope_exports(self):
        store = audited_store()
        information = next(key for key, row in store["items"].items() if display_category(row) == "information")
        additional = next(key for key, row in store["items"].items() if display_category(row) == "additional_01")
        for identity in (information, additional):
            store["items"][identity].update(current_audio={"source_id": identity}, status="completed")
        self.page.set_store(store)
        self.page.select_slot(information)
        self.page.tree.edit(self.page.model.index_for_slot(information, 1))
        self.app.processEvents()
        self.page.delegate._active_editor.setText("保留用户编辑")
        edits, exports = [], []
        self.page.text_changed.connect(lambda *args: edits.append(args))
        self.page.export_requested.connect(exports.append)
        self.page.model.checked.update((information, additional))
        self.page.select_slot(additional)
        self.assertEqual([(information, "保留用户编辑")], edits)
        self.assertEqual("保留用户编辑", self.page.store["items"][information]["text"])
        self.assertEqual([additional], self.page.selected_slot_ids())
        self.page._export_selected()
        self.page._export_scope(current=True)
        self.assertEqual([[additional], [additional]], exports)
        self.assertEqual(store["items"][information]["current_audio"],
            self.page.store["items"][information]["current_audio"])
        self.assertIsNone(self.page.player.audio_path)

    def test_no_batch_generation_entry_and_blank_slot_cannot_generate(self):
        emissions = []
        self.page.generate_requested.connect(emissions.append)
        blank, filled = self.store["order"][0], self.store["order"][3]
        self.page._row_action(blank, "generate")
        self.assertEqual([], emissions)
        self.page._row_action(filled, "generate")
        self.assertEqual([filled], emissions)
        labels = [button.text() for button in self.page.findChildren(QPushButton)]
        self.assertFalse(any("批量生成" in label or "一键" in label or "生成勾选" in label for label in labels))
        self.assertEqual(2, self.page.playback_controls.source.count())

    def test_real_delegate_click_submits_only_one_and_busy_blocks_it(self):
        identity = self.store["order"][3]
        self.page.select_slot(identity)
        self.app.processEvents()
        emissions = []
        self.page.generate_requested.connect(emissions.append)
        rect = self.page.tree.visualRect(self.page.model.index_for_slot(identity, 3))
        button = self.page.delegate._buttons(rect)[1]
        QTest.mouseClick(self.page.tree.viewport(), Qt.MouseButton.LeftButton, pos=button.center().toPoint())
        self.assertEqual([identity], emissions)
        self.page.set_busy(True, "生成中")
        QTest.mouseClick(self.page.tree.viewport(), Qt.MouseButton.LeftButton, pos=button.center().toPoint())
        self.assertEqual([identity], emissions)
        self.assertFalse(self.page.silence_button.isEnabled())
        self.assertFalse(self.page.tree.allow_import)
        self.page.set_busy(False)
        self.assertTrue(self.page.tree.allow_import)

    def test_active_cell_commit_and_local_filter_do_not_lose_pending_text(self):
        identity = self.store["order"][0]
        self.page.select_slot(identity)
        index = self.page.model.index_for_slot(identity, 1)
        self.page.tree.edit(index)
        self.app.processEvents()
        editor = self.page.delegate._active_editor
        self.assertIsNotNone(editor)
        editor.setText("仍在编辑的文本")
        calls = []
        self.page.text_changed.connect(lambda *args: calls.append(args))
        self.page.commit_active_editor()
        self.page.search.setText("仍在编辑")
        self.assertEqual([(identity, "仍在编辑的文本")], calls)
        self.assertEqual("仍在编辑的文本", self.page.model.items[identity]["text"])
        self.assertEqual(1, len(self.page.model.slot_nodes))

    def test_drag_drop_targets_one_explicit_slot_not_family_or_batch(self):
        identity = self.store["order"][0]
        self.page.select_slot(identity)
        self.app.processEvents()
        index = self.page.model.index_for_slot(identity, 1)
        point = self.page.tree.visualRect(index).center()
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile("D:/测试 空格/已裁音频.wav")])
        events = []
        self.page.import_requested.connect(lambda *args: events.append(args))
        enter = QDragEnterEvent(point, Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(self.page.tree.viewport(), enter)
        self.assertTrue(enter.isAccepted())
        drop = QDropEvent(QPointF(point), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(self.page.tree.viewport(), drop)
        self.assertEqual([(identity, "D:/测试 空格/已裁音频.wav")], events)
        self.assertTrue(drop.isAccepted())
        family_rect = self.page.tree.visualRect(index.parent())
        bad_drop = QDropEvent(QPointF(family_rect.center()), Qt.DropAction.CopyAction, mime,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        self.page.tree.dropEvent(bad_drop)
        self.assertEqual(1, len(events))
        self.assertFalse(bad_drop.isAccepted())

    def test_current_track_keeps_path_wave_and_native_base_coordinates_without_autoplay(self):
        from PySide6.QtWidgets import QComboBox
        from voicepack_ui.air_waveform import WaveformEditor
        identity = self.store["order"][0]
        self.page.expand_slot(identity)
        descriptor = {"path": "D:/测试/处理后.wav", "sha256": "a" * 64, "source": "prepared",
            "wave": {"peaks": [(-.5, .5)], "frames": 24000, "sample_rate": 24000}}
        track = {"base_specification": {"sample_rate": 48000, "frames": 48000},
            "edit_state": {"segments": [[4800, 28800]]}}
        self.page.set_playback(identity, descriptor, track)
        self.assertEqual(Path(descriptor["path"]), self.page.player.audio_path)
        self.assertEqual(24000, self.page.wave.frames)
        self.assertEqual(48000, self.page.wave.rate)
        self.assertEqual(0, self.page.player.play_calls)
        self.assertEqual(self.page.findChildren(WaveformEditor), [self.page.wave])
        self.assertFalse(self.page.playback_controls.findChildren(QComboBox))
        sources = []
        self.page.playback_source_changed.connect(sources.append)
        self.page._source_changed('preview')  # Ignore obsolete source-mode callbacks.
        self.assertEqual(["prepared"], sources)
        self.assertIsNone(self.page.player.audio_path)
        self.page.set_playback(identity, {**descriptor, "source": "preview", "path": "D:/测试/规格预览.wav"}, track)
        self.assertIsNone(self.page.player.audio_path)
        self.page.set_playback(identity, {**descriptor, "source": "prepared", "path": "D:/测试/当前音轨.wav"}, track)
        self.assertEqual(Path("D:/测试/当前音轨.wav"), self.page.player.audio_path)
        self.assertEqual(0, self.page.player.play_calls)

    def test_allocation_silence_and_exports_remain_explicit_and_separate(self):
        identity = self.store["order"][0]
        self.page.select_slot(identity)
        allocations, silence, exports = [], [], []
        self.page.allocation_requested.connect(lambda *args: allocations.append(args))
        self.page.silence_requested.connect(silence.append)
        self.page.export_requested.connect(exports.append)
        self.page.fill_button.click()
        self.page.rearrange_button.click()
        self.page.silence_button.click()
        family = self.store["items"][identity]["family_id"]
        self.assertEqual([(family, "fill"), (family, "rearrange")], allocations)
        self.assertEqual([identity], silence)
        self.assertIsNone(self.page.model.items[identity]["current_audio"])
        self.page.set_slot_state(identity, "silence")
        self.assertFalse(self.page.model.ready(self.page.model.items[identity]))
        self.page.set_slot_state(identity, "ready")  # only the coordinator proves track readiness
        self.page.model.items[identity]["current_audio"] = {"source_kind": "silence"}
        self.page._export_scope(current=False)
        self.assertEqual([[identity]], exports)

    def test_local_refresh_preserves_scroll_family_expansion_and_text_edit_signal_count(self):
        identity = self.store["order"][18]
        self.page.select_slot(identity)
        self.page.tree.verticalScrollBar().setValue(200)
        top = self.page.tree.verticalScrollBar().value()
        parent = self.page.model.index_for_slot(identity).parent()
        self.assertTrue(self.page.tree.isExpanded(parent))
        self.page.set_store(copy.deepcopy(self.store))
        self.assertEqual(top, self.page.tree.verticalScrollBar().value())
        self.assertTrue(self.page.tree.isExpanded(self.page.model.index_for_slot(identity).parent()))
        self.assertEqual(identity, self.page.current_slot_id())

    def test_narrow_window_and_shared_player_count(self):
        self.page.resize(820, 680)
        self.app.processEvents()
        self.assertEqual(680, self.page.height())
        self.assertLessEqual(self.page.export_button.geometry().right(), self.page.width())
        self.assertGreater(self.page.tree.viewport().height(), 80)
        self.assertEqual(1, len(self.page.findChildren(_Player)))
        # The 1103 slots are painted, not 1103 persistent action-widget bundles.
        self.assertLess(len(self.page.findChildren(QPushButton)), 40)
        self.assertFalse(self.page.tree.isPersistentEditorOpen(self.page.model.index_for_slot(self.store["order"][0], 1)))

    def test_another_slot_completion_does_not_close_live_editor(self):
        identity = self.store["order"][0]
        self.page.select_slot(identity)
        self.page.tree.edit(self.page.model.index_for_slot(identity, 1))
        self.app.processEvents()
        editor = self.page.delegate._active_editor
        editor.setText("尚未提交的输入")
        changed = copy.deepcopy(self.store)
        changed["items"][self.store["order"][3]]["current_audio"] = {"task_id": "new", "sha256": "a" * 64}
        self.page.set_store(changed)
        self.assertIs(editor, self.page.delegate._active_editor)
        self.assertEqual("尚未提交的输入", editor.text())
        calls = []
        self.page.text_changed.connect(lambda *args: calls.append(args))
        self.page.commit_active_editor()
        self.assertEqual([(identity, "尚未提交的输入")], calls)

    def test_new_generation_identity_clears_old_player_before_new_ready(self):
        identity = self.store["order"][0]
        first = copy.deepcopy(self.store)
        first["items"][identity]["current_audio"] = {"task_id": "first", "sha256": "a" * 64}
        self.page.set_store(first)
        self.page.expand_slot(identity)
        self.page.set_playback(identity, {"path": "D:/测试/旧音轨.wav", "source": "prepared"})
        self.page.set_slot_state(identity, "ready")
        self.assertIsNotNone(self.page.player.audio_path)
        second = copy.deepcopy(first)
        second["items"][identity]["current_audio"] = {"task_id": "second", "sha256": "b" * 64}
        self.page.set_store(second)
        self.assertIsNone(self.page.player.audio_path)
        self.assertEqual("preparing", self.page.model.state(self.page.model.items[identity]))
        self.assertEqual(0, self.page.wave.frames)

    def test_adopted_raw_audio_in_folded_family_is_not_counted_ready_on_reopen(self):
        changed = copy.deepcopy(self.store)
        identity = changed["order"][0]
        changed["items"][identity].update(status="completed", current_audio={"source_kind": "generated",
            "task_id": "rawtask", "sha256": "a" * 64})
        self.page.set_store({})
        self.page.set_store(changed)
        self.assertEqual("checking", self.page.model.state(self.page.model.items[identity]))
        self.assertFalse(self.page.model.ready(self.page.model.items[identity]))
        self.assertIn("音轨就绪 0", self.page.summary.text())
        self.page.set_slot_state(identity, "needs_manual")
        self.assertIn("音轨就绪 0", self.page.summary.text())
        self.page.set_slot_state(identity, "ready")
        self.assertIn("音轨就绪 1", self.page.summary.text())


if __name__ == "__main__":
    unittest.main()
