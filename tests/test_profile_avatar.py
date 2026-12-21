"""Offscreen tests with generated colour blocks; no user image is opened."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import unittest

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from voicepack_ui.profile_avatar import AvatarWidget, SquareCropDialog


def fixture_image():
    image = QImage(600, 300, QImage.Format.Format_RGB32)
    image.fill(QColor("#E77926"))
    painter = QPainter(image)
    painter.fillRect(0, 0, 300, 300, QColor("#2459B0"))
    painter.end()
    return image


class ProfileAvatarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def tearDown(self):
        for widget in QApplication.topLevelWidgets():
            if isinstance(widget, (SquareCropDialog, AvatarWidget)):
                widget.close()
                widget.deleteLater()
        self.app.processEvents()

    def test_centre_crop_and_output(self):
        source = fixture_image()
        before = source.copy()
        dialog = SquareCropDialog(source)
        self.assertEqual(dialog.crop_view.source_crop_rect().getRect(), (150.0, 0.0, 300.0, 300.0))
        self.assertIsNone(dialog.result_image())
        dialog.accept()
        result = dialog.result_image()
        self.assertEqual(result.size().width(), 256)
        self.assertEqual(result.size().height(), 256)
        self.assertEqual(result.pixelColor(32, 128), QColor("#2459B0"))
        self.assertEqual(result.pixelColor(224, 128), QColor("#E77926"))
        self.assertEqual(source, before)
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)

    def test_drag_and_zoom_are_bounded_in_source_coordinates(self):
        dialog = SquareCropDialog(fixture_image())
        dialog.show()
        self.app.processEvents()
        view = dialog.crop_view
        center = view.rect().center()
        QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=center)
        QTest.mouseMove(view, center + QPoint(1000, 1000))
        QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=center + QPoint(1000, 1000))
        crop = view.source_crop_rect()
        self.assertAlmostEqual(crop.left(), 0)
        self.assertAlmostEqual(crop.top(), 0)
        view.set_zoom(99)
        self.assertEqual(view.zoom(), 4)
        crop = view.source_crop_rect()
        self.assertEqual(crop.width(), 75)
        self.assertGreaterEqual(crop.left(), 0)
        self.assertLessEqual(crop.right(), 600)
        self.assertGreaterEqual(crop.top(), 0)
        self.assertLessEqual(crop.bottom(), 300)
        before = view.source_crop_rect()
        dialog.resize(640, 510)
        self.app.processEvents()
        self.assertEqual(view.source_crop_rect(), before)
        view.set_zoom(-4)
        self.assertEqual(view.zoom(), 1)

    def test_escape_or_close_has_no_result(self):
        dialog = SquareCropDialog(fixture_image())
        dialog.show()
        self.app.processEvents()
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)
        self.assertIsNone(dialog.result_image())

    def test_slider_and_keyboard_adjustment(self):
        dialog = SquareCropDialog(fixture_image())
        dialog.show()
        self.app.processEvents()
        dialog.zoom_slider.setValue(200)
        self.assertEqual(dialog.crop_view.zoom(), 2)
        old = dialog.crop_view.source_crop_rect()
        QTest.keyClick(dialog.crop_view, Qt.Key.Key_Right)
        self.assertGreater(dialog.crop_view.source_crop_rect().left(), old.left())
        dialog.confirm_button.click()
        self.assertIsNotNone(dialog.result_image())

    def test_avatar_is_circle_and_default_survives_resize(self):
        widget = AvatarWidget(diameter=88)
        widget.resize(120, 120)
        widget.show()
        self.app.processEvents()
        widget.set_image(fixture_image())
        self.assertEqual(widget.image(), fixture_image())
        rendered = widget.grab().toImage()
        self.assertNotEqual(rendered.pixelColor(60, 60), rendered.pixelColor(0, 0))
        widget.set_image(None)
        widget.resize(72, 72)
        self.app.processEvents()
        self.assertIsNone(widget.image())
        self.assertFalse(widget.grab().isNull())

    def test_invalid_image_is_not_accepted(self):
        with self.assertRaisesRegex(ValueError, "无法读取"):
            SquareCropDialog(QImage())


if __name__ == "__main__":
    unittest.main()
