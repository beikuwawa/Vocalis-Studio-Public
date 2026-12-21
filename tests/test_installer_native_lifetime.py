"""Real installer QThreads: bounded child substitutes, queued completion and destruction.

No component, interpreter or network process is started.  The four production run()
implementations and the launcher's real ownership/close paths are exercised.
"""

import os
import tempfile
import threading
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QThread, Qt
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from voicepack_ui import installer_gui


class _GatedProcess:
    """A child which stays active until stdout/communicate is explicitly released."""

    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.stdout = self
        self.returncode = None
        self.pid = 31415  # never passed to the OS: kill_tree is replaced below
        self.kill_calls = 0
        self.wait_calls = 0
        self.timed_out = False

    def _await_release(self):
        self.entered.set()
        if not self.release.wait(4.0):
            self.timed_out = True

    def __iter__(self):
        self._await_release()
        return iter(())

    def communicate(self):
        self._await_release()
        self.returncode = 0
        return "[]", ""

    def wait(self, timeout=None):
        self.wait_calls += 1
        self.returncode = 0
        return self.returncode

    def poll(self):
        return self.returncode

    def kill(self):
        self.kill_calls += 1
        self.release.set()


class NativeInstallerLifetimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="native_installer_")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / ".venv/Scripts").mkdir(parents=True)
        # CheckWorker only checks existence; Popen is always replaced before start().
        (self.root / ".venv/Scripts/python.exe").write_bytes(b"test-only marker")
        (self.root / "component").mkdir()
        (self.root / "manifest.json").write_text("{}", encoding="utf-8")
        for target, value in (
            ("ROOT", self.root),
            ("VERIFY_TARGETS", (("legacy", "component", "manifest.json"),)),
            ("system_proxy_configured", lambda: False),
        ):
            patcher = patch.object(installer_gui, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(installer_gui.proxy_channels, "pac_configured", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.dict(os.environ, {"VOICEWT_GUI_EVENT_LOG": "0"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.window = installer_gui.LauncherWindow()
        self.window.missing_components = ["legacy"]
        self.window.update_buttons()
        self.process = _GatedProcess()
        self.worker = None

    def tearDown(self):
        # Assertion failures also release the real thread; no global keep-alive or skipped delete.
        self.process.release.set()
        if self.worker is not None and isValid(self.worker):
            self.worker.requestInterruption()
            self.assertTrue(self.worker.wait(5000), "test child did not release its real QThread")
        if isValid(self.window):
            self.window.close()
            self.window.deleteLater()
        self._drain()
        self.worker = None
        self.window = None
        self._drain()

    def _drain(self):
        self.app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.app.processEvents()

    def _until(self, condition):
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            self._drain()
            if condition():
                return
            time.sleep(0.001)
        self.fail("queued lifecycle transition was not delivered")

    def _start(self, kind):
        invoke = {"install": self.window.install, "check": self.window.recheck,
                  "verify": self.window.run_verify, "probe": self.window.run_probe}[kind]
        invoke()
        self.assertEqual(len(self.window.workers), 1)
        self.worker = self.window.workers[0]
        self.assertIsInstance(self.worker, QThread)
        self.assertIs(self.worker.parent(), self.window)
        self.assertTrue(self.process.entered.wait(3.0), "production worker did not reach child IO")
        self.assertTrue(self.worker.isRunning())
        return self.worker

    def _completed_lifetime(self, kind):
        finished, destroyed = [], []
        # Install's automatic check is independently covered by the real CheckWorker case.
        # Here the follow-up is observed so it cannot start an unbounded second child.
        recheck = Mock() if kind == "install" else None
        with patch.object(installer_gui.subprocess, "Popen", return_value=self.process) as popen, \
                patch.object(installer_gui, "normalized_manifest", return_value={}), \
                (patch.object(self.window, "recheck", recheck) if recheck else nullcontext()):
            worker = self._start(kind)
            owner = self.window._operation["owner"]
            worker.finished.connect(lambda: finished.append(True), Qt.DirectConnection)
            worker.destroyed.connect(lambda *_: destroyed.append(True))
            self.process.release.set()
            self.assertTrue(worker.wait(5000))
            self.assertEqual(finished, [True])
            # No GUI event loop was run while waiting: a result or native finish cannot unlock
            # the operation until its queued receiver is actually delivered.
            self.assertIs(self.window._operation["owner"], owner)
            if recheck:
                recheck.assert_not_called()
            self._until(lambda: not isValid(worker))
            self.assertEqual(destroyed, [True])
            self.assertIsNone(self.window._operation)
            self.assertEqual(self.window.workers, [])
            self.assertFalse(self.process.timed_out)
            self.assertEqual(popen.call_count, 1)
            if recheck:
                recheck.assert_called_once_with()
            self.worker = None
            del worker
            self._drain()

    def _closed_lifetime(self, kind):
        destroyed, interrupted_at_kill = [], []

        def terminate_child(process):
            interrupted_at_kill.append(self.worker.isInterruptionRequested())
            process.kill()

        with patch.object(installer_gui.subprocess, "Popen", return_value=self.process) as popen, \
                patch.object(installer_gui, "normalized_manifest", return_value={}), \
                patch.object(installer_gui.LauncherWindow, "kill_tree", side_effect=terminate_child):
            worker = self._start(kind)
            worker.destroyed.connect(lambda *_: destroyed.append(True))
            self.window.close()
            self.assertTrue(worker.isFinished())
            self.assertEqual(interrupted_at_kill, [True])
            self.assertEqual(self.process.kill_calls, 1)
            self.assertIsNone(self.window._operation)
            self.assertEqual(self.window.workers, [])
            self.window.deleteLater()
            self._until(lambda: not isValid(worker) and not isValid(self.window))
            self.assertEqual(destroyed, [True])
            self.assertFalse(self.process.timed_out)
            self.assertEqual(popen.call_count, 1)
            self.worker = None
            del worker
            self._drain()

    def test_install_completes_queues_followup_and_is_natively_destroyed(self):
        self._completed_lifetime("install")

    def test_check_completes_and_is_natively_destroyed(self):
        self._completed_lifetime("check")

    def test_verify_completes_and_is_natively_destroyed(self):
        self._completed_lifetime("verify")

    def test_probe_completes_and_is_natively_destroyed(self):
        self._completed_lifetime("probe")

    def test_close_interrupts_and_destroys_active_install(self):
        self._closed_lifetime("install")

    def test_close_interrupts_and_destroys_active_check(self):
        self._closed_lifetime("check")

    def test_close_interrupts_and_destroys_active_verify(self):
        self._closed_lifetime("verify")

    def test_close_interrupts_and_destroys_active_probe(self):
        self._closed_lifetime("probe")


if __name__ == "__main__":
    unittest.main()
