"""Finite Qt completion display tests; no project, player, or model backend."""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QAbstractAnimation, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from voicepack_ui.tool_completion_widgets import ProjectCompletionBar


class ProjectCompletionBarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.bar = ProjectCompletionBar(animate=False)
        self.bar.resize(300, 45)
        self.bar.show()
        self.app.processEvents()

    def tearDown(self):
        self.bar.close()
        self.bar.deleteLater()
        self.app.processEvents()

    def test_verified_counts_and_percentage_are_true_immediately(self):
        self.bar.set_snapshot(520, 1103)
        self.assertEqual(self.bar.summary_label.text(), "项目成品 520/1103")
        self.assertEqual(self.bar.percent_label.text(), "47.1%")
        self.assertAlmostEqual(self.bar.track.fraction, 520 / 1103)
        self.bar.set_snapshot(1103, 1103)
        self.assertEqual(self.bar.percent_label.text(), "100.0%")
        self.bar.set_snapshot(3, 1103)
        self.assertEqual(self.bar.percent_label.text(), "0.3%")

    def test_checking_and_unknown_do_not_pretend_zero_or_failure(self):
        self.bar.set_snapshot(0, 1103, 1103, checking=True, message="读取正式导出记录")
        self.assertEqual(self.bar.summary_label.text(), "项目成品 · 核验中")
        self.assertEqual(self.bar.percent_label.text(), "—")
        self.assertIn("读取正式导出记录", self.bar.toolTip())
        self.bar.set_snapshot(8, 65, 2)
        self.assertEqual(self.bar.percent_label.text(), "—")
        self.assertIn("2项待核验", self.bar.summary_label.text())
        self.assertAlmostEqual(self.bar.track.fraction, 8 / 65)
        self.bar.set_snapshot(0, 0)
        self.assertIn("尚无条目", self.bar.summary_label.text())
        self.assertEqual(self.bar.percent_label.text(), "—")

    def test_animation_is_short_interruptible_and_decrease_is_accurate(self):
        self.bar._animate = True
        self.bar.set_snapshot(20, 100)
        QTest.qWait(45)
        in_flight = self.bar.track.fraction
        self.assertGreater(in_flight, 0)
        self.bar.set_snapshot(80, 100)
        self.assertEqual(self.bar.summary_label.text(), "项目成品 80/100")
        self.assertAlmostEqual(self.bar.animation.startValue(), in_flight)
        self.bar.set_snapshot(10, 100)
        self.assertEqual(self.bar.percent_label.text(), "10.0%")
        self.assertEqual(self.bar.animation.duration(), 180)
        QTest.qWait(220)
        self.assertAlmostEqual(self.bar.track.fraction, .1)
        self.assertEqual(self.bar.animation.state(), QAbstractAnimation.State.Stopped)

    def test_motion_preference_and_hidden_parent_stop_animation(self):
        self.bar._animate = None
        with patch("voicepack_ui.tool_completion_widgets.motion.animations_enabled", return_value=False):
            self.bar.set_snapshot(20, 100)
        self.assertAlmostEqual(self.bar.track.fraction, .2)
        parent = QWidget()
        self.bar.setParent(parent)
        parent.show()
        self.bar.show()
        self.bar._animate = True
        self.bar.set_snapshot(90, 100)
        self.assertEqual(self.bar.animation.state(), QAbstractAnimation.State.Running)
        parent.hide()
        self.app.processEvents()
        self.assertEqual(self.bar.animation.state(), QAbstractAnimation.State.Stopped)
        self.assertAlmostEqual(self.bar.track.fraction, .9)
        self.bar.set_snapshot(40, 100)
        self.assertAlmostEqual(self.bar.track.fraction, .4)
        self.assertFalse(self.bar.findChildren(QTimer))
        self.bar.setParent(None)
        parent.deleteLater()

    def test_narrow_render_and_invalid_counts_keep_previous_snapshot(self):
        self.bar.resize(150, 40)
        self.bar.set_snapshot(9, 1103, 2, message="具体状态")
        self.app.processEvents()
        self.assertFalse(self.bar.grab().isNull())
        self.assertGreaterEqual(self.bar.percent_label.geometry().left(), 0)
        self.assertLessEqual(self.bar.percent_label.geometry().right(), self.bar.width())
        before = self.bar.summary_label.text()
        for args in ((-1, 65), (66, 65), (64, 65, 2), (True, 65)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.bar.set_snapshot(*args)
        self.assertEqual(self.bar.summary_label.text(), before)


if __name__ == "__main__":
    unittest.main()
