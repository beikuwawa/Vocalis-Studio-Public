"""Home/profile wiring with injected local fixtures, no real application data."""

import copy
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QThreadPool
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from voicepack_backend.app_settings import AppSettingsStore, profile_defaults
from voicepack_ui.main_window import MainWindow
from voicepack_ui.settings_window import read_saved_profile
from tests.test_app_settings import png_bytes
from tests.test_project_card_ui import _Manager


class HomeProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="home-profile-isolated-")
        self.directory = Path(self.temporary.name)
        self.profile_store = AppSettingsStore(self.directory / "user_data")
        self.windows = []
        self.managers = []

    def tearDown(self):
        QThreadPool.globalInstance().waitForDone(5000)
        self.app.processEvents()
        for window in self.windows:
            settings = window.settings_window
            if settings is not None:
                with patch.object(settings, "_leave_decision", return_value="discard"):
                    window.close()
            else:
                window.close()
            window.deleteLater()
        self.app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.temporary.cleanup()

    def wait_for(self, predicate, message="profile UI did not settle"):
        end = time.monotonic() + 6
        while time.monotonic() < end:
            self.app.processEvents()
            if predicate():
                return
            QTest.qWait(5)
        self.fail(message)

    def saved_profile(self, name, *, avatar=None):
        document = self.profile_store.load()
        profile = copy.deepcopy(document["profile"])
        profile["name"] = name
        return self.profile_store.save(profile, avatar, expected_revision=document["revision"])

    def home(self, *, wait=True):
        projects = MagicMock()
        projects.list_recent_details.return_value = []
        manager = _Manager()
        self.managers.append(manager)
        with patch("voicepack_ui.main_window.get_task_manager", return_value=manager), patch(
                "voicepack_ui.main_window.default_profile_store", side_effect=AssertionError("must inject store")):
            home = MainWindow(animate=False, store=projects, profile_store=self.profile_store)
        self.windows.append(home)
        home.show()
        if wait:
            self.wait_for(lambda: home._profile_load_job is None)
        return home

    def settings(self, home):
        home._open_settings()
        settings = home.settings_window
        self.assertIs(settings.store, self.profile_store)
        self.wait_for(lambda: not settings._busy)
        return settings

    def test_startup_uses_saved_name_and_avatar(self):
        self.saved_profile("  已保存的作者  ", avatar=png_bytes())
        home = self.home()
        self.assertEqual(home.profile_name.text(), "你好，  已保存的作者  ")
        self.assertEqual(home.profile_avatar.image().size().width(), 256)
        self.assertEqual(home.profile_name.textFormat().name, "PlainText")
        self.assertEqual(home.profile_avatar.height(), 56)

    def test_whitespace_name_shows_placeholder_without_changing_storage(self):
        self.saved_profile("   ")
        before = self.profile_store.path.read_bytes()
        home = self.home()
        self.assertEqual(home.profile_name.text(), "你好，创作者")
        self.assertIsNone(home.profile_avatar.image())
        self.assertEqual(self.profile_store.path.read_bytes(), before)
        self.assertEqual(self.profile_store.load()["profile"]["name"], "   ")

    def test_settings_save_immediately_updates_home_before_close(self):
        self.saved_profile("旧名称")
        home = self.home()
        settings = self.settings(home)
        settings.name_edit.setText("新保存名称")
        settings._avatar_image = QImage.fromData(png_bytes(color=(25, 160, 80, 255)))
        settings._avatar_change = png_bytes(color=(25, 160, 80, 255))
        settings._refresh()
        settings.save()
        self.wait_for(lambda: not settings._busy)
        self.assertTrue(settings.isVisible())
        self.assertEqual(home.profile_name.text(), "你好，新保存名称")
        self.assertEqual(home.profile_avatar.image().pixelColor(0, 0).green(), 160)
        self.assertEqual(home._profile_document["revision"], self.profile_store.load()["revision"])

    def test_unsaved_draft_does_not_update_home(self):
        self.saved_profile("已保存名称")
        home = self.home()
        settings = self.settings(home)
        settings.name_edit.setText("仅草稿名称")
        settings.bio_edit.setText("不会更新首页")
        self.app.processEvents()
        self.assertEqual(settings.preview_name.text(), "仅草稿名称")
        self.assertEqual(home.profile_name.text(), "你好，已保存名称")
        self.assertEqual(self.profile_store.load()["profile"]["name"], "已保存名称")

    def test_save_failure_keeps_home_at_last_successful_profile(self):
        self.saved_profile("原有名称", avatar=png_bytes())
        home = self.home()
        previous_image = home.profile_avatar.image()
        settings = self.settings(home)
        settings.name_edit.setText("失败草稿")
        before = self.profile_store.path.read_bytes()
        with patch("voicepack_backend.app_settings.write_json", side_effect=PermissionError("simulated write denied")):
            settings.save()
            self.wait_for(lambda: not settings._busy)
        self.assertIn("保存失败", settings.status.text())
        self.assertEqual(settings.name_edit.text(), "失败草稿")
        self.assertEqual(home.profile_name.text(), "你好，原有名称")
        self.assertEqual(home.profile_avatar.image(), previous_image)
        self.assertEqual(self.profile_store.path.read_bytes(), before)

    def test_late_startup_read_cannot_override_saved_profile(self):
        self.saved_profile("启动时旧名称")
        old_result = read_saved_profile(self.profile_store)
        started, release = threading.Event(), threading.Event()

        def delayed_read(_store):
            started.set()
            release.wait(5)
            return old_result

        try:
            with patch("voicepack_ui.main_window.read_saved_profile", side_effect=delayed_read):
                home = self.home(wait=False)
                self.wait_for(started.is_set)
                old_job = home._profile_load_job
                settings = self.settings(home)
                settings.name_edit.setText("后来成功保存的名称")
                settings.save()
                self.wait_for(lambda: not settings._busy)
                self.assertEqual(home.profile_name.text(), "你好，后来成功保存的名称")
                self.assertTrue(old_job.cancelled.is_set())
                # Also cover an already queued completion from that old token.
                home._profile_loaded(old_job.token, old_job.kind, old_result, "")
                self.assertEqual(home.profile_name.text(), "你好，后来成功保存的名称")
        finally:
            release.set()
            QThreadPool.globalInstance().waitForDone(5000)
        self.app.processEvents()
        self.assertEqual(home.profile_name.text(), "你好，后来成功保存的名称")

    def test_read_failure_reports_error_without_blank_overwrite(self):
        self.profile_store.directory.mkdir(parents=True)
        self.profile_store.path.write_bytes(b"bad JSON")
        home = self.home()
        self.assertIn("个人资料读取失败", home.statusBar().currentMessage())
        self.assertEqual(home.profile_name.text(), "你好，创作者")
        self.assertEqual(self.profile_store.path.read_bytes(), b"bad JSON")

    def test_close_cancels_pending_startup_profile_read(self):
        started, release = threading.Event(), threading.Event()

        def delayed_read(_store):
            started.set()
            release.wait(5)
            return {"schema_version": 1, "revision": 0, "profile": profile_defaults()}, None, ""

        try:
            with patch("voicepack_ui.main_window.read_saved_profile", side_effect=delayed_read):
                home = self.home(wait=False)
                self.wait_for(started.is_set)
                job = home._profile_load_job
                home.close()
                self.assertTrue(job.cancelled.is_set())
                self.assertIsNone(home._profile_load_job)
                self.assertTrue(home._profile_closed)
        finally:
            release.set()
            QThreadPool.globalInstance().waitForDone(5000)


if __name__ == "__main__":
    unittest.main()
