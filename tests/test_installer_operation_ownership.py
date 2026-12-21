"""PR2 R8: real Qt widgets/signals with process-free workers; no components are installed."""

import os
import io
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QThread, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from voicepack_ui import installer_gui

REAL_INSTALL_WORKER = installer_gui.InstallWorker


class ControlledWorker(QThread):
    def __init__(self, *args):
        super().__init__()
        # Never replace QThread.started: PySide owns that native signal's lifetime.
        self.start_calls = 0
        self.cancelled = False
        self.process = None

    def start(self):
        self.start_calls += 1

    def cancel(self):
        self.cancelled = True


class ControlledResultWorker(ControlledWorker):
    event = Signal(dict)
    finished_with = Signal(int)


class ControlledCheck(ControlledWorker):
    quick = Signal(int, list)
    detailed = Signal(list)
    failed = Signal(str)


class ControlledProbe(ControlledWorker):
    event = Signal(dict)
    finished_with = Signal(int, str)


class InstallerOwnershipTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="installer_busy_")
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / "component").mkdir()
        (root / "manifest.json").write_text("{}", encoding="utf-8")
        self.created = {kind: [] for kind in ("install", "check", "verify", "probe")}
        for name, value in (("ROOT", root), ("VERIFY_TARGETS", (("legacy", "component", "manifest.json"),)),
                            ("system_proxy_configured", lambda: False)):
            patcher = patch.object(installer_gui, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name, kind in (("InstallWorker", "install"), ("CheckWorker", "check"),
                           ("VerifyWorker", "verify"), ("ProbeWorker", "probe")):
            def factory(*args, kind=kind):
                cls = {"probe": ControlledProbe, "check": ControlledCheck}.get(
                    kind, ControlledResultWorker)
                worker = cls(*args)
                self.created[kind].append(worker)
                return worker
            patcher = patch.object(installer_gui, name, factory)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.window = installer_gui.LauncherWindow()
        self.window.missing_components = ["legacy"]
        self.window.update_buttons()

    def tearDown(self):
        # These tests do not run QApplication.exec(): explicitly drain deferred QObject cleanup
        # before TestCase/worker reference cycles can be collected in arbitrary native order.
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.app.processEvents()
        self.created.clear()

    def invoke(self, kind):
        {"install": self.window.install, "check": self.window.recheck,
         "verify": self.window.run_verify, "probe": self.window.run_probe}[kind]()

    def finish(self, kind, code=0):
        worker = self.created[kind][-1]
        if kind == "check":
            worker.failed.emit("check failed") if code else worker.detailed.emit([])
        elif kind == "probe":
            worker.finished_with.emit(code, "")
        else:
            worker.finished_with.emit(code)
        return worker

    def assert_locked(self):
        for button in (self.window.install_button, self.window.recheck_button,
                       self.window.verify_button, self.window.probe_button,
                       self.window.start_button):
            self.assertFalse(button.isEnabled(), button.text())

    def test_controlled_workers_keep_native_qthread_started_signal(self):
        for kind, cls in (("install", ControlledResultWorker), ("check", ControlledCheck),
                          ("probe", ControlledProbe)):
            with self.subTest(kind=kind):
                worker = cls()
                worker.setParent(self.window)
                self.created[kind].append(worker)
                self.assertIsInstance(worker.started, Signal)
                worker.start()
                self.assertEqual(worker.start_calls, 1)
                self.assertFalse(worker.isRunning())  # The controlled fixture is deliberately synchronous.

    def test_language_and_refresh_cannot_unlock_install_or_direct_slots(self):
        self.window.install()
        owner = self.window._operation["owner"]
        for _ in range(3):
            self.window.toggle_language()
            self.window.refresh_components()
            self.window.refresh_console()
            self.window.update_buttons()
            self.assert_locked()
            for kind in self.created:
                self.invoke(kind)
        self.assertEqual({k: len(v) for k, v in self.created.items()},
                         {"install": 1, "check": 0, "verify": 0, "probe": 0})
        self.assertIs(self.window._operation["owner"], owner)

    def test_all_operations_block_conflicting_direct_calls_until_thread_finished(self):
        for kind in self.created:
            with self.subTest(kind=kind):
                self.invoke(kind)
                before = {k: len(v) for k, v in self.created.items()}
                self.window.toggle_language()
                self.assert_locked()
                for other in self.created:
                    self.invoke(other)
                self.assertEqual(before, {k: len(v) for k, v in self.created.items()})
                worker = self.finish(kind, code=1)
                self.assert_locked()  # completion payload precedes real thread exit
                worker.finished.emit()
                if kind == "install":  # install owns the follow-up check, not a second installer
                    self.assertEqual(self.window._operation["kind"], "check")
                    check = self.finish("check", code=1)
                    check.finished.emit()
                self.assertIsNone(self.window._operation)
                self.assertTrue(self.window.recheck_button.isEnabled())
                self.assertTrue(self.window.verify_button.isEnabled())
                self.assertTrue(self.window.probe_button.isEnabled())

    def test_install_followup_waits_for_finished_and_old_signals_cannot_unlock_it(self):
        self.window.install()
        old = self.finish("install")
        self.assertEqual(len(self.created["check"]), 0)
        old.finished.emit()
        self.assertEqual(len(self.created["check"]), 1)
        current_owner = self.window._operation["owner"]
        old.finished_with.emit(1)
        old.event.emit({"phase": "error", "message": "late result"})
        old.finished.emit()
        self.assertIs(self.window._operation["owner"], current_owner)
        self.assertNotIn("late result", self.window.console.toPlainText())
        self.assert_locked()

    def test_worker_is_parent_owned_and_deleted_only_after_finished_is_drained(self):
        self.window.install()
        worker = self.created["install"][-1]
        self.assertIs(worker.parent(), self.window)
        worker.finished_with.emit(1)
        self.assertTrue(isValid(worker))
        self.assert_locked()
        worker.finished.emit()
        self.assertTrue(isValid(worker))  # no deletion within its own finished callback
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.assertFalse(isValid(worker))
        self.assertEqual(self.window._operation["kind"], "check")
        self.assert_locked()

    def test_probe_cancel_remains_locked_until_finished_then_releases(self):
        self.window.run_probe()
        self.window.cancel_probe()
        worker = self.created["probe"][-1]
        self.assertTrue(worker.cancelled)
        self.window.toggle_language()
        self.assert_locked()
        self.assertFalse(self.window.probe_cancel_button.isEnabled())
        worker.finished_with.emit(1, "")
        self.assert_locked()
        worker.finished.emit()
        self.assertIsNone(self.window._operation)
        self.assertFalse(self.window.probe["running"])

    def test_start_exception_and_unreported_exit_both_release_without_automatic_retry(self):
        with patch.object(ControlledWorker, "start", side_effect=RuntimeError("could not start")):
            self.window.install()
        self.assertIsNone(self.window._operation)
        self.assertIn("could not start", self.window.console.toPlainText())
        self.window.recheck()
        worker = self.created["check"][-1]
        worker.finished.emit()
        self.assertIsNone(self.window._operation)
        self.assertFalse(self.window.checking)
        self.assertIn(self.window.text("operation_no_result"), self.window.console.toPlainText())

    def test_close_blocks_new_work_and_all_late_callbacks(self):
        self.window.install()
        worker = self.created["install"][-1]
        self.window.closeEvent(QCloseEvent())
        for kind in self.created:
            self.invoke(kind)
        worker.event.emit({"phase": "text", "message": "late"})
        worker.finished_with.emit(0)
        worker.finished.emit()
        self.assertEqual(len(self.created["install"]), 1)
        self.assertEqual(len(self.created["check"]), 0)
        self.assertIsNone(self.window._operation)

    def test_closed_probe_slots_do_not_touch_widgets_or_cancel_twice(self):
        self.window.run_probe()
        worker = self.created["probe"][-1]
        self.window.closeEvent(QCloseEvent())
        with patch.object(self.window.log, "setText") as write_log:
            self.window.run_probe()
            self.window.cancel_probe()
        self.assertFalse(write_log.called)
        self.assertFalse(worker.cancelled)
        self.assertEqual(len(self.created["probe"]), 1)

    def test_real_qthread_completion_hands_off_only_after_child_exit(self):
        # Real Qt thread and queued signals; only the external installer process is a substitute.
        process = Mock()
        process.stdout = io.StringIO('{"phase":"text","message":"owned child output"}\n')
        process.wait.return_value = 0
        process.poll.return_value = 0
        with patch.object(installer_gui, "InstallWorker", REAL_INSTALL_WORKER), \
                patch.object(installer_gui.subprocess, "Popen", return_value=process) as popen:
            self.window.install()
            worker = self.window.workers[0]
            self.assertTrue(worker.wait(5000))
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not self.created["check"]:
                self.app.processEvents()
            self.assertEqual(popen.call_count, 1)
            process.wait.assert_called_once()
        self.assertEqual(len(self.created["check"]), 1)
        self.assertEqual(self.window._operation["kind"], "check")
        self.assert_locked()


if __name__ == "__main__":
    unittest.main()
