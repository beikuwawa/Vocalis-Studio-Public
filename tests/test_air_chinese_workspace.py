"""Chinese first-open uses the real async page initializer, with model guards."""
import threading
import unittest
from unittest.mock import patch

from tests import test_air_workspace as helpers
from voicepack_backend.air_voicepack import ensure_air_language, load_air_store, read_air_mapping


class AirChineseWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        helpers.AirWorkspaceTests.setUpClass.__func__(cls)

    def setUp(self):
        helpers.AirWorkspaceTests.setUp(self)

    wait = helpers.AirWorkspaceTests.wait
    workspace = helpers.AirWorkspaceTests.workspace
    check_slots = helpers.AirWorkspaceTests.check_slots
    finish = helpers.AirWorkspaceTests.finish

    def test_first_chinese_open_auto_loads_without_gsv_and_saves_active_editor(self):
        with patch.object(self.manager, "submit") as submit, \
                patch("voicepack_ui.air_workspace.ensure_air_language", wraps=ensure_air_language) as initialize:
            ui = self.workspace()
            self.wait(lambda: len(ui._rows()) == 65 and not ui._language_initializations)
            self.assertEqual(ui._rows()[0]["text"], "十二点方向")
            self.assertEqual(initialize.call_count, 1)
            self.assertEqual(len(load_air_store(self.project)["languages"]["jp"]["items"]), 0)
            index = ui.model.index(0, 1)
            ui.table.setCurrentIndex(index)
            ui.table.edit(index)
            self.wait(lambda: ui.delegate._active_editor is not None)
            editor = ui.delegate._active_editor
            editor.setText("活动单元格已保存") if hasattr(editor, "setText") else editor.setPlainText("活动单元格已保存")
            destination = self.root / "保存中文 台词.xlsx"
            ui.save_lyrics(destination=destination)
            self.wait(lambda: destination.is_file() and not ui._writes)
            mapping = read_air_mapping(destination, language="zh")
            self.assertEqual(mapping["rows"][0]["text"], "活动单元格已保存")
            for language in ("jp", "en", "zh"):
                ui.language.setCurrentIndex(ui.language.findData(language))
                self.wait(lambda: len(ui._rows()) == 65 and not ui._language_initializations)
            self.assertEqual(ui._rows()[0]["text"], "活动单元格已保存")
            submit.assert_not_called()
            self.assertIsNone(ui.player.audio_path)

    def test_chinese_template_failure_requires_explicit_retry_without_loop(self):
        with patch("voicepack_ui.air_workspace.ensure_air_language", side_effect=OSError("模拟中文模板缺失")) as initialize:
            ui = self.workspace()
            self.wait(lambda: not ui._language_initializations)
            self.assertIn("中文台词加载失败", ui.summary.text())
            self.assertTrue(ui.retry_language_button.isVisible())
            for _ in range(3):
                ui._filter()
                ui._set_store(ui.store)
            self.assertEqual(initialize.call_count, 1)
            ui.retry_language_button.click()
            self.wait(lambda: not ui._language_initializations)
            self.assertEqual(initialize.call_count, 2)
        with patch("voicepack_ui.air_workspace.ensure_air_language", wraps=ensure_air_language) as initialize:
            ui.retry_language_button.click()
            self.wait(lambda: len(ui._rows()) == 65 and not ui._language_initializations)
            self.assertEqual(initialize.call_count, 1)

    def test_late_chinese_completion_cannot_repaint_current_japanese(self):
        entered, release = threading.Event(), threading.Event()
        def delayed(*args, **kwargs):
            if args[1] == "zh":
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("test synchronization timeout")
            return ensure_air_language(*args, **kwargs)
        with patch("voicepack_ui.air_workspace.ensure_air_language", side_effect=delayed), \
                patch.object(self.manager, "submit") as submit:
            try:
                ui = self.workspace()
                self.wait(entered.is_set)
                ui.language.setCurrentIndex(ui.language.findData("jp"))
                release.set()
                self.wait(lambda: len(ui._rows()) == 65 and not ui._language_initializations)
                self.assertEqual(ui._active_language, "jp")
                self.assertEqual(ui._rows()[0]["text"], "12時方向")
                self.assertEqual(load_air_store(self.project)["languages"]["zh"]["items"]["vws_ahead"]["text"], "十二点方向")
                submit.assert_not_called()
            finally:
                release.set()


if __name__ == "__main__":
    unittest.main()
