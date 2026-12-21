"""Presentation-only language checks; no model, DSP, or native audio runs."""
import copy
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from voicepack_backend.ui_i18n import set_ui_language, tr
from voicepack_ui.air_workspace import AirTableModel
from voicepack_ui.export_controls import ExportPlaybackControls, ExportSettingsPanel
from voicepack_ui.manual_export_dialog import ManualExportDialog
from voicepack_ui.land_workspace import LandTreeModel
from tests.test_land_workspace import fixture_store


class ProductionI18nTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def tearDown(self):
        set_ui_language("zh_CN")
        self.app.processEvents()

    def test_air_headers_change_but_trigger_and_user_text_do_not(self):
        rows = [{"trigger_id": "vws_low", "filename": "vws_low.wav",
                 "text": "ユーザーの台詞 low 中文", "raw_text": "用户原文",
                 "status": "incomplete", "ready": True}]
        original = copy.deepcopy(rows)
        for language in ("zh_CN", "en", "ja"):
            set_ui_language(language)
            model = AirTableModel()
            model.replace_rows(rows)
            self.assertEqual(model.headerData(0, Qt.Orientation.Horizontal), tr("触发事件"))
            self.assertEqual(model.data(model.index(0, 1)), original[0]["text"])
            self.assertEqual(model.index(0, 0).data(Qt.ItemDataRole.UserRole)["filename"], "vws_low.wav")
            self.assertEqual(rows, original)

    def test_two_playback_choices_retain_protocol_ids(self):
        for language in ("zh_CN", "en", "ja"):
            set_ui_language(language)
            controls = ExportPlaybackControls()
            self.assertEqual(controls.source.count(), 2)
            self.assertEqual([controls.source.itemData(i) for i in range(2)], ["prepared", "preview"])
            self.assertEqual([controls.source.itemText(i) for i in range(2)], [tr("音轨结果"), tr("效果预览")])
            for legacy in ("editing", "export", "unknown"):
                controls.set_source(legacy)
                self.assertEqual(controls.source.currentData(), "prepared")
            controls.close()

    def test_delivery_and_loudness_values_do_not_depend_on_ui_language(self):
        baseline = None
        for language in ("zh_CN", "en", "ja"):
            set_ui_language(language)
            panel = ExportSettingsPanel()
            values = panel.values()
            if baseline is None:
                baseline = values
            self.assertEqual(values, baseline)
            self.assertEqual(panel.channels.currentData(), 1)
            self.assertIsNone(panel.rate.currentData())
            self.assertEqual(panel.target.value(), -10)
            self.assertEqual(panel.peak.value(), -1)
            self.assertTrue(panel.loudness.isChecked())
            self.assertTrue(panel.shutdown())
            panel.close()

    def test_land_table_does_not_translate_saved_text_or_mapping(self):
        store = fixture_store(15)
        original = copy.deepcopy(store)
        for language in ("zh_CN", "en", "ja"):
            set_ui_language(language)
            model = LandTreeModel()
            model.set_store(store)
            self.assertEqual(model.headerData(0, Qt.Orientation.Horizontal), tr("触发事件 / 变体"))
            for identity, node in model.slot_nodes.items():
                index = model.index_for_slot(identity)
                self.assertEqual(index.data(), original["items"][identity]["filename"])
                self.assertEqual(index.siblingAtColumn(1).data(), original["items"][identity]["text"])
            self.assertEqual(store, original)

    def test_valid_short_audio_message_is_localized_without_reclassification(self):
        failure = {"category": "valid_unmeasurable_loudness", "source_duration": .34,
                   "error": "input_i=-inf", "item": {"text": "高", "filename": "vws_high.wav"}}
        original = copy.deepcopy(failure)
        for language in ("zh_CN", "en", "ja"):
            set_ui_language(language)
            message = ManualExportDialog._failure_message(failure, "prepare")
            self.assertIn(tr("音频过短，无法按当前综合响度方法验收。"), message)
            self.assertNotIn("input_i", message)
            self.assertEqual(failure, original)


if __name__ == "__main__":
    unittest.main()
