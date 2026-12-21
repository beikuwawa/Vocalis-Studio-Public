"""Real Qt input/geometry with isolated widgets; no manager or model fixtures."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import unittest

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu, QPushButton, QTabBar, QVBoxLayout, QWidget

from voicepack_ui.controls import ScrollSafeComboBox
from voicepack_ui.ui_theme import ComboItemDelegate, apply_theme


class SharedThemeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        apply_theme(cls.app)

    def setUp(self):
        self.host = QWidget()
        self.layout = QVBoxLayout(self.host)
        self.combo = ScrollSafeComboBox()
        self.combo.addItems(["中文", "日语 · 不可用", "英语", "很长的选项名称" * 15])
        self.combo.model().item(1).setEnabled(False)
        self.button = QPushButton("继续")
        self.layout.addWidget(self.combo)
        self.layout.addWidget(self.button)
        self.host.resize(360, 180)
        self.host.show()
        QTest.qWait(10)
        self.addCleanup(self.cleanup_host)

    def cleanup_host(self):
        self.combo.hidePopup()
        self.host.close()
        self.host.deleteLater()
        self.app.processEvents()

    def test_theme_idempotent_and_combo_uses_shared_delegate(self):
        style = self.app.styleSheet()
        apply_theme(self.app)
        self.assertEqual(style, self.app.styleSheet())
        self.assertIsInstance(self.combo.itemDelegate(), ComboItemDelegate)
        self.assertIn("border-radius:8px", self.combo.styleSheet())
        self.assertGreaterEqual(self.combo.height(), self.combo.fontMetrics().height() + 10)

    def test_keyboard_select_skips_disabled_and_enter_activates_once(self):
        activated = []
        self.combo.activated.connect(activated.append)
        self.combo.setFocus()
        QTest.keyClick(self.combo, Qt.Key.Key_Down, Qt.KeyboardModifier.AltModifier)
        self.app.processEvents()
        self.assertTrue(self.combo.view().isVisible())
        QTest.keyClick(self.combo.view(), Qt.Key.Key_Down)
        QTest.keyClick(self.combo.view(), Qt.Key.Key_Return)
        self.assertEqual(self.combo.currentIndex(), 2)
        self.assertEqual(activated, [2])
        self.assertFalse(self.combo.view().isVisible())

    def test_escape_preserves_value_and_restores_focus(self):
        self.combo.setFocus()
        self.combo.showPopup()
        QTest.keyClick(self.combo.view(), Qt.Key.Key_Down)
        QTest.keyClick(self.combo.view(), Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertEqual(self.combo.currentIndex(), 0)
        self.assertFalse(self.combo.view().isVisible())
        # Qt's offscreen plugin leaves the just-hidden native popup as its
        # active window (also reproduced with an unstyled QComboBox). Restore
        # this test host's foreground, as the real platform does; never add
        # application focus-stealing code to compensate for that plugin limit.
        self.assertIs(self.host.focusWidget(), self.combo)
        self.host.activateWindow()
        self.app.processEvents()
        self.assertTrue(self.combo.hasFocus())

    def test_outside_click_closes_popup_without_selection(self):
        self.combo.showPopup()
        self.app.processEvents()
        # Send through Qt's popup event routing, not an artificial hide call.
        popup = self.combo.view().window()
        outside = popup.mapFromGlobal(self.button.mapToGlobal(self.button.rect().center()))
        QTest.mouseClick(popup, Qt.MouseButton.LeftButton, pos=outside)
        self.app.processEvents()
        self.assertFalse(self.combo.view().isVisible())
        self.assertEqual(self.combo.currentIndex(), 0)

    def test_combo_popup_stays_in_available_screen_at_bottom_right(self):
        bounds = self.host.screen().availableGeometry()
        self.host.move(bounds.right() - self.host.width() + 1, bounds.bottom() - self.host.height() + 1)
        self.combo.showPopup()
        self.app.processEvents()
        popup = self.combo.view().window().geometry()
        self.assertTrue(bounds.contains(popup), (bounds, popup))

    def test_menu_keyboard_disable_edge_and_close(self):
        menu = QMenu(self.button)
        first, disabled = menu.addAction("导出当前"), menu.addAction("暂不可用")
        disabled.setEnabled(False)
        disabled.setToolTip("尚无已确认音轨")
        calls = []
        first.triggered.connect(lambda: calls.append("current"))
        disabled.triggered.connect(lambda: calls.append("disabled"))
        bounds = self.host.screen().availableGeometry()
        menu.popup(bounds.bottomRight() - QPoint(1, 1))
        self.app.processEvents()
        self.assertTrue(menu.toolTipsVisible())
        self.assertTrue(bounds.contains(menu.geometry()))
        menu.setActiveAction(first)
        QTest.keyClick(menu, Qt.Key.Key_Return)
        self.assertEqual(calls, ["current"])
        self.assertFalse(menu.isVisible())
        menu.popup(self.button.mapToGlobal(QPoint()))
        QTest.keyClick(menu, Qt.Key.Key_Escape)
        self.assertFalse(menu.isVisible())

    def test_disabled_tab_cannot_be_selected_and_category_is_distinct(self):
        tabs = QTabBar()
        self.layout.addWidget(tabs)
        tabs.addTab("项目制作")
        tabs.addTab("校对打包 · 后续支持")
        tabs.setTabEnabled(1, False)
        QTest.mouseClick(tabs, Qt.MouseButton.LeftButton, pos=tabs.tabRect(1).center())
        self.assertEqual(tabs.currentIndex(), 0)
        tabs.setProperty("uiRole", "category")
        self.assertEqual(tabs.property("uiRole"), "category")


if __name__ == "__main__":
    unittest.main()
