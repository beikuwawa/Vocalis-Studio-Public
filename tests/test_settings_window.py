"""Personal page UI wiring, using an isolated store and generated images only."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QTimer, QThreadPool, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QMessageBox

from voicepack_backend.app_settings import AppSettingsStore
from voicepack_ui.profile_avatar import SquareCropDialog
from voicepack_ui.settings_window import SettingsWindow
from tests.test_project_card_ui import _Manager


class SettingsWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="settings-ui-")
        self.directory = Path(self.temporary.name)
        self.store = AppSettingsStore(self.directory / "本机 资料")
        self.windows = []
        self.motion = patch("voicepack_ui.settings_window.animations_enabled", return_value=False)
        self.motion.start()

    def tearDown(self):
        QThreadPool.globalInstance().waitForDone(5000)
        self.app.processEvents()
        for window in reversed(self.windows):
            try:
                with patch.object(window, "_leave_decision", return_value="discard", create=True):
                    window.close()
                window.deleteLater()
            except RuntimeError:
                pass
        self.app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.motion.stop()
        self.temporary.cleanup()

    def wait_for(self, predicate, message="UI operation did not complete"):
        end = time.monotonic() + 6
        while time.monotonic() < end:
            self.app.processEvents()
            if predicate():
                return
            QTest.qWait(5)
        self.fail(message)

    def window(self):
        window = SettingsWindow(store=self.store)
        self.windows.append(window)
        window.show()
        self.wait_for(lambda: not window._busy)
        self.assertFalse(window._loading)
        return window

    def saved(self, window):
        window.save()
        self.wait_for(lambda: not window._busy)
        self.assertIn("已保存", window.status.text())

    def image_path(self, color="orange", name="虚构 头像.png"):
        image = QImage(480, 300, QImage.Format.Format_RGB32)
        image.fill(QColor(color))
        path = self.directory / name
        self.assertTrue(image.save(str(path), "PNG"))
        return path

    def crop_next(self, accept):
        def complete():
            dialog = QApplication.activeModalWidget()
            if isinstance(dialog, SquareCropDialog):
                dialog.accept() if accept else dialog.reject()
            else:
                QTimer.singleShot(5, complete)
        QTimer.singleShot(5, complete)

    def leave_next(self, choice):
        def complete():
            dialog = QApplication.activeModalWidget()
            if isinstance(dialog, QMessageBox):
                for button in dialog.buttons():
                    if button.text() == choice:
                        button.click()
                        return
                dialog.reject()
            else:
                QTimer.singleShot(5, complete)
        QTimer.singleShot(5, complete)

    def test_default_empty_and_no_placeholder_is_stored(self):
        window = self.window()
        self.assertEqual(window.preview_name.text(), "创作者")
        self.assertEqual(window.name_edit.text(), "")
        self.assertFalse(window.save_button.isEnabled())
        self.assertFalse(self.store.path.exists())
        window.bio_edit.setText("虚构测试说明")
        self.saved(window)
        document = json.loads(self.store.path.read_text(encoding="utf-8"))
        self.assertEqual(document["profile"]["name"], "")
        self.assertEqual(set(document["profile"]["links"].values()), {""})

    def test_preview_is_immediate_only_save_commits_and_reopen_loads(self):
        window = self.window()
        window.name_edit.setText("虚构创作者")
        window.bio_edit.setText("只用于隔离界面测试")
        window.link_edits["wtlive"].setText("https://example.com/profile")
        self.assertEqual(window.preview_name.text(), "虚构创作者")
        self.assertTrue(window.save_button.isEnabled())
        self.assertFalse(self.store.path.exists())
        self.saved(window)
        self.assertFalse(window.is_dirty())
        self.assertFalse(window.save_button.isEnabled())
        window.close()
        reopened = self.window()
        self.assertEqual(reopened.name_edit.text(), "虚构创作者")
        self.assertEqual(reopened.preview_name.text(), "虚构创作者")
        self.assertEqual(reopened.bio_edit.text(), "只用于隔离界面测试")
        self.assertEqual(reopened.link_edits["wtlive"].text(), "https://example.com/profile")

    def test_freeform_contact_details_save_without_opening(self):
        window = self.window()
        with patch("PySide6.QtGui.QDesktopServices.openUrl") as open_url:
            details = {"bilibili": "space.bilibili.com/12345", "wtlive": "测试玩家",
                       "wtliker": "  example.invalid/u/test  ", "fans": "测试群 12345678",
                       "contact": "QQ：12345 / 邮箱：test@example.invalid"}
            for key, value in details.items():
                window.link_edits[key].setText(value)
                self.assertFalse(window.link_errors[key].isVisible())
            self.assertTrue(window.save_button.isEnabled())
            self.saved(window)
            self.assertEqual(self.store.load()["profile"]["links"], details)
            for value in ("javascript:alert('example')", r"C:\local test\file.txt", "<b>just text</b>"):
                window.link_edits["contact"].setText(value)
                self.saved(window)
                self.assertEqual(self.store.load()["profile"]["links"]["contact"], value)
            open_url.assert_not_called()

    def test_name_is_live_plain_text_with_empty_only_placeholder(self):
        window = self.window()
        for name in ("新昵称", "  昵称有空格  ", "<b>文字昵称</b>", "", "   "):
            window.name_edit.setText(name)
            self.assertEqual(window.preview_name.text(), name if name.strip() else "创作者")
            self.assertEqual(window.preview_name.textFormat(), Qt.TextFormat.PlainText)
        self.saved(window)
        self.assertEqual(self.store.load()["profile"]["name"], "   ")
        window.close()
        reopened = self.window()
        self.assertEqual(reopened.name_edit.text(), "   ")
        self.assertEqual(reopened.preview_name.text(), "创作者")

    def test_failed_save_preserves_draft_and_previous_bytes(self):
        window = self.window()
        window.name_edit.setText("原昵称")
        self.saved(window)
        original = self.store.path.read_bytes()
        window.name_edit.setText("尚未保存的新昵称")
        with patch.object(self.store, "save", side_effect=PermissionError("隔离注入：拒绝写入")):
            window.save()
            self.wait_for(lambda: not window._busy)
        self.assertIn("保存失败", window.status.text())
        self.assertIn("拒绝写入", window.status.text())
        self.assertEqual(window.name_edit.text(), "尚未保存的新昵称")
        self.assertTrue(window.is_dirty())
        self.assertTrue(window.save_button.isEnabled())
        self.assertEqual(self.store.path.read_bytes(), original)

    def test_unsaved_cancel_discard_and_async_save_on_close(self):
        window = self.window()
        window.name_edit.setText("待决定")
        self.leave_next("取消")
        self.assertFalse(window.close())
        self.assertTrue(window.isVisible())
        self.assertEqual(window.name_edit.text(), "待决定")
        self.leave_next("放弃")
        self.assertTrue(window.close())
        self.assertFalse(self.store.path.exists())
        reopened = self.window()
        reopened.name_edit.setText("关闭时保存")
        closed = QSignalSpy(reopened.closed)
        self.leave_next("保存")
        self.assertFalse(reopened.close())
        self.wait_for(lambda: reopened._closed)
        self.assertEqual(closed.count(), 1)
        self.assertFalse(reopened.isVisible())
        self.assertEqual(self.store.load()["profile"]["name"], "关闭时保存")

    def test_save_on_close_failure_keeps_page_and_draft(self):
        window = self.window()
        window.name_edit.setText("保留输入")
        with patch.object(self.store, "save", side_effect=PermissionError("不能保存")), patch.object(
                window, "_leave_decision", return_value="save"):
            self.assertFalse(window.close())
            self.wait_for(lambda: not window._busy)
        self.assertFalse(window._closed)
        self.assertTrue(window.isVisible())
        self.assertEqual(window.name_edit.text(), "保留输入")
        self.assertTrue(window.is_dirty())
        self.assertIn("保存失败", window.status.text())

    def test_avatar_crop_cancel_accept_replace_and_restore_default(self):
        window = self.window()
        source = self.image_path()
        original = source.read_bytes()
        self.crop_next(False)
        window.load_avatar(source)
        self.wait_for(lambda: not window._busy and not window._jobs)
        self.assertIsNone(window._avatar_change)
        self.assertFalse(window.is_dirty())
        self.crop_next(True)
        window.load_avatar(source)
        self.wait_for(lambda: window._avatar_change is not None)
        self.assertFalse(self.store.path.exists())
        self.assertEqual(window.avatar.image().size().width(), 256)
        self.saved(window)
        self.assertEqual(len(list(self.store.directory.glob("profile-avatar-*.png"))), 1)
        saved_avatar = self.store.avatar_path()
        self.assertTrue(saved_avatar.is_file())
        first_name = saved_avatar.name
        self.crop_next(False)
        window.crop_avatar()
        self.assertFalse(window.is_dirty())
        self.assertEqual(self.store.avatar_path().name, first_name)
        self.crop_next(True)
        window.load_avatar(self.image_path("blue", "第二张.png"))
        self.wait_for(lambda: window._avatar_change is not None)
        self.saved(window)
        self.assertEqual(len(list(self.store.directory.glob("profile-avatar-*.png"))), 1)
        self.assertNotEqual(self.store.avatar_path().name, first_name)
        window.restore_avatar()
        self.assertTrue(window.is_dirty())
        self.assertIsNone(window.avatar.image())
        self.saved(window)
        self.assertIsNone(self.store.avatar_path())
        self.assertEqual(list(self.store.directory.glob("profile-avatar-*.png")), [])
        self.assertEqual(source.read_bytes(), original)

    def test_missing_or_corrupt_image_keeps_current_draft(self):
        window = self.window()
        window.name_edit.setText("草稿仍在")
        corrupt = self.directory / "无效.png"
        corrupt.write_bytes(b"not an image")
        window.load_avatar(corrupt)
        self.wait_for(lambda: not window._busy)
        self.assertIn("图片读取失败", window.status.text())
        self.assertEqual(window.name_edit.text(), "草稿仍在")
        self.assertIsNone(window._avatar_change)
        self.assertTrue(window.is_dirty())

    def test_small_window_scrolls_form_and_preserves_footer(self):
        window = self.window()
        window.resize(600, 520)
        self.app.processEvents()
        self.assertGreater(window.scroll.verticalScrollBar().maximum(), 0)
        self.assertEqual(window.scroll.horizontalScrollBar().maximum(), 0)
        margins = window.sidebar.layout().contentsMargins()
        self.assertEqual((margins.left(), margins.right()), (16, 12))
        self.assertEqual(window.sidebar.width(), 138)
        self.assertEqual(window.navigation.width(), 106)
        self.assertEqual(window.navigation.x(), 16)
        self.assertGreaterEqual(window.navigation.width(), window.navigation.sizeHint().width())
        self.assertLessEqual(window.form.width(), window.scroll.viewport().width())
        self.assertTrue(window.save_button.isVisible())
        self.assertLessEqual(window.save_button.mapTo(window, window.save_button.rect().bottomRight()).y(), window.height())
        for edit in [window.name_edit, window.bio_edit, *window.link_edits.values()]:
            self.assertGreater(edit.width(), 100)
            self.assertLessEqual(edit.width(), window.scroll.viewport().width())
        window.resize(1600, 1000)
        self.app.processEvents()
        self.assertLessEqual(window.form.width(), 680)
        for width, height in ((600, 520), (1080, 820), (1600, 1000)):
            window.resize(width, height)
            self.app.processEvents()
            content, right = window.content_container, window.scroll.viewport()
            left_gap = content.mapTo(right, content.rect().topLeft()).x()
            right_gap = right.width() - left_gap - content.width()
            self.assertLessEqual(abs(left_gap - right_gap), 1)
            self.assertEqual(content.width(), min(680, right.width() - 48))
            for widget in (window.findChild(QLabel, 'profilePageTitle'),
                           window.findChild(QLabel, 'profileSubtitle'), window.footer):
                # Verify the visible column instead of prescribing an old
                # parent hierarchy; the page scrollbar now lives at the edge.
                self.assertEqual(widget.mapTo(window, widget.rect().topLeft()).x(),
                                 content.mapTo(window, content.rect().topLeft()).x())
            self.assertTrue(window.name_edit.alignment() & Qt.AlignmentFlag.AlignLeft)
            self.assertLess(window.avatar.mapTo(window, window.avatar.rect().center()).x(),
                            window.preview_name.mapTo(window, window.preview_name.rect().center()).x())
            self.assertEqual(window.back_button.x(), 16)
            self.assertEqual(window.findChild(QLabel, 'settingsHeading').x(), 16)
            self.assertEqual(window.navigation.x(), 16)

    def test_personal_scrollbar_aligns_with_components_page_edge(self):
        window = self.window()
        for width, height in ((600, 520), (1080, 820), (1600, 1000)):
            window.resize(width, height)
            with patch.object(window.tools_page, 'activate'):
                window.tools_navigation.click()
                self.app.processEvents()
                reference = window.tools_page.scroll
                reference_right = reference.mapTo(window, reference.rect().topRight()).x()
            window.navigation.click()
            self.app.processEvents()
            self.assertEqual(window.scroll.mapTo(window, window.scroll.rect().topRight()).x(), reference_right)
            self.assertEqual(window.scroll.horizontalScrollBar().maximum(), 0)
            if window.scroll.verticalScrollBar().isVisible():
                bar = window.scroll.verticalScrollBar()
                self.assertEqual(bar.mapTo(window, bar.rect().topRight()).x(), reference_right)

    def test_main_entry_reuses_one_settings_page_and_returns_home(self):
        from voicepack_ui.main_window import MainWindow
        manager, projects = _Manager(), MagicMock()
        projects.list_recent_details.return_value = []
        with patch("voicepack_ui.main_window.get_task_manager", return_value=manager):
            main = MainWindow(animate=False, store=projects, profile_store=self.store)
        self.windows.append(main)
        main.show()
        with patch("voicepack_ui.settings_window.default_settings_directory", return_value=self.store.directory), patch(
                "voicepack_ui.main_window.QMessageBox.information") as info:
            main._on_card_clicked("settings")
            settings = main.settings_window
            self.windows.append(settings)
            self.wait_for(lambda: not settings._busy)
            self.assertIsInstance(settings, SettingsWindow)
            self.assertFalse(main.isVisible())
            self.assertTrue(settings.isVisible())
            main._on_card_clicked("settings")
            self.assertIs(main.settings_window, settings)
            info.assert_not_called()
            settings.back_button.click()
            self.app.processEvents()
            self.assertIsNone(main.settings_window)
            self.assertTrue(main.isVisible())
        self.assertFalse(self.store.path.exists())


if __name__ == "__main__":
    unittest.main()
