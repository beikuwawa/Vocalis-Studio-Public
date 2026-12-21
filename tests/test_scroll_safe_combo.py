"""Wheel routing checks independent of the project and GSV task code."""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtTest import QSignalSpy, QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QLabel, QScrollArea, QVBoxLayout, QWidget,
)

from voicepack_ui.controls import ScrollSafeComboBox  # noqa: E402


class WheelRecorder(QObject):
    """Observe forwarded events without accepting or changing them."""

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.events: list[tuple] = []

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Wheel:
            self.events.append((
                event.pixelDelta(), event.angleDelta(), event.phase(),
                event.inverted(), event.globalPosition(), event.modifiers(),
                event.source(), event.pointingDevice(),
            ))
        return False


class ScrollSafeComboTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.window = QWidget()
        self.window.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        layout = QVBoxLayout(self.window)
        self.scroll = QScrollArea(self.window)
        self.scroll.setWidgetResizable(True)
        layout.addWidget(self.scroll)
        self.body = QWidget()
        content = QVBoxLayout(self.body)
        self.combo = ScrollSafeComboBox(self.body)
        self.combo.addItems([f"Option {index:02d}" for index in range(80)])
        self.combo.setCurrentIndex(3)
        content.addWidget(self.combo)
        spacer = QLabel("Scrollable workflow", self.body)
        spacer.setMinimumHeight(1800)
        content.addWidget(spacer)
        self.scroll.setWidget(self.body)
        self.window.resize(480, 340)
        self.window.show()
        self.app.processEvents()
        self.index_changes = QSignalSpy(self.combo.currentIndexChanged)
        self.text_changes = QSignalSpy(self.combo.currentTextChanged)
        self.activations = QSignalSpy(self.combo.activated)
        self.addCleanup(self.window.close)

    def wheel(self, target: QWidget, *, angle_y: int = -120, pixel_y: int = 0,
              phase: Qt.ScrollPhase = Qt.ScrollPhase.NoScrollPhase,
              inverted: bool = False) -> QWheelEvent:
        local = QPointF(target.rect().center())
        global_pos = QPointF(target.mapToGlobal(local.toPoint()))
        event = QWheelEvent(
            local, global_pos, QPoint(0, pixel_y), QPoint(0, angle_y),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            phase, inverted,
        )
        QApplication.sendEvent(target, event)
        self.app.processEvents()
        return event

    def assert_no_selection(self, expected: int = 3) -> None:
        self.assertEqual(self.combo.currentIndex(), expected)
        self.assertEqual(self.index_changes.count(), 0)
        self.assertEqual(self.text_changes.count(), 0)
        self.assertEqual(self.activations.count(), 0)

    def test_collapsed_wheel_scrolls_page_with_and_without_focus(self) -> None:
        bar = self.scroll.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        for focused in (False, True):
            with self.subTest(focused=focused):
                self.scroll.ensureWidgetVisible(self.combo)
                if focused:
                    self.combo.setFocus()
                else:
                    self.window.setFocus()
                self.app.processEvents()
                self.assertEqual(self.combo.hasFocus(), focused)
                before = bar.value()
                event = self.wheel(self.combo)
                self.assertTrue(event.isAccepted())
                self.assertGreater(bar.value(), before)
                lower = bar.value()
                self.wheel(self.combo, angle_y=120)
                self.assertLess(bar.value(), lower)
                self.assert_no_selection()

    def test_touchpad_data_is_forwarded_without_selecting(self) -> None:
        recorder = WheelRecorder(self.scroll.viewport())
        self.scroll.viewport().installEventFilter(recorder)
        event = self.wheel(
            self.combo, angle_y=0, pixel_y=-37,
            phase=Qt.ScrollPhase.ScrollUpdate, inverted=True,
        )
        self.assertTrue(event.isAccepted())
        self.assertEqual(len(recorder.events), 1)
        self.assertEqual(recorder.events[0], (
            QPoint(0, -37), QPoint(), Qt.ScrollPhase.ScrollUpdate,
            True, event.globalPosition(), Qt.KeyboardModifier.NoModifier,
            event.source(), event.pointingDevice(),
        ))
        self.assert_no_selection()
        before = self.scroll.verticalScrollBar().value()
        self.wheel(self.combo, angle_y=0, pixel_y=-37,
                   phase=Qt.ScrollPhase.ScrollUpdate)
        self.assertGreater(self.scroll.verticalScrollBar().value(), before)
        self.assert_no_selection()
        # Mouse/trackpad drivers may supply both deltas. Native Qt uses the
        # angle value here; verify that forwarding also keeps the page moving.
        before = self.scroll.verticalScrollBar().value()
        self.wheel(self.combo, angle_y=-120, pixel_y=-37,
                   phase=Qt.ScrollPhase.ScrollUpdate)
        self.assertGreater(self.scroll.verticalScrollBar().value(), before)
        self.assert_no_selection()

    def test_popup_wheel_scrolls_list_without_committing_then_click_commits(self) -> None:
        self.combo.showPopup()
        self.app.processEvents()
        view = self.combo.view()
        self.assertTrue(view.isVisible())
        list_bar = view.verticalScrollBar()
        self.assertGreater(list_bar.maximum(), 0)
        page_before = self.scroll.verticalScrollBar().value()
        list_before = list_bar.value()
        self.wheel(view.viewport())
        self.assertGreater(list_bar.value(), list_before)
        self.assertEqual(self.scroll.verticalScrollBar().value(), page_before)
        self.assert_no_selection()
        list_before = list_bar.value()
        self.wheel(view.viewport(), angle_y=0, pixel_y=-37,
                   phase=Qt.ScrollPhase.ScrollUpdate)
        self.assertGreater(list_bar.value(), list_before)
        self.assertEqual(self.scroll.verticalScrollBar().value(), page_before)
        self.assert_no_selection()
        chosen = self.combo.model().index(14, 0)
        view.scrollTo(chosen)
        self.app.processEvents()
        rect = view.visualRect(chosen)
        self.assertTrue(view.viewport().rect().intersects(rect))
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton,
                         pos=rect.center())
        self.app.processEvents()
        self.assertEqual(self.combo.currentIndex(), 14)
        self.assertEqual(self.index_changes.count(), 1)
        self.assertEqual(self.text_changes.count(), 1)
        self.assertEqual(self.activations.count(), 1)
        self.assertFalse(view.isVisible())

    def test_scrolled_popup_escape_keeps_original_selection(self) -> None:
        self.combo.showPopup()
        self.app.processEvents()
        view = self.combo.view()
        self.wheel(view.viewport())
        self.assert_no_selection()
        QTest.keyClick(view, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertFalse(view.isVisible())
        self.assert_no_selection()


if __name__ == "__main__":
    unittest.main()
