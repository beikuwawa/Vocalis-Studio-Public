"""关窗时 VerifyWorker 的多组件循环必须停在已跑完的组件上，不能再起新子进程。

VerifyWorker 是四个 worker 里唯一的循环体：每个组件起一个 deployment verify 子进程。
closeEvent 只杀「当前」子进程，旧代码杀完之后循环照常走进下一个组件再起一个新进程——
窗口销毁后没人再管它：verify 对 legacy 是五万+文件的全量哈希（几十分钟量级），孤儿进程
继续写 verification/install/verify-normalized，与下一次安装抢同一批文件；同时线程迟迟
不结束，QThread 会带着运行中的线程析构。

修复用 Qt 自己的中断机制：closeEvent 对每个 worker requestInterruption()；循环顶与
Popen 之后各检查一次 isInterruptionRequested()。二次检查是必需的——只在顶部检查存在
「检查通过之后才撞上中断，而进程已经起了」的竞态，那时必须就地 kill() 刚起的孩子。

测试用假 Popen 记录启动次数，不碰真实组件、毫秒级完成；通过 event 信号（direct 连接
在 worker 线程内同步执行）精确控制中断时机。

线程中断标志的实测边界（PySide6 6.7.3，决定下面用例的形态）：
- requestInterruption() 只对「正在运行」的线程生效；对从未 start() 的线程是 no-op。
- 线程结束时 Qt 清掉标志位，事后读 isInterruptionRequested() 不可靠——所以接线用例
  （test_close_event_*）让 worker 阻塞在第一个组件里时关窗，并在线程仍活着时取证。
生产路径不受边界影响：workers 只在同一线程的 append+start 相邻语句里追加，closeEvent
看到的 worker 必然在运行中（或早已结束、无需中断）。
"""

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication

from voicepack_ui import installer_gui


class _FakeProcess:
    def __init__(self, stdout=()):
        self.stdout = stdout
        self.kill_called = False
        self.wait_called = False

    def kill(self):
        self.kill_called = True

    def wait(self, timeout=None):
        self.wait_called = True
        return 0

    def poll(self):
        return 0


class _GatedStdout:
    """阻塞到 gate 放行为止的 stdout：把 worker 钉在第一个组件里，模拟慢核对。"""

    def __init__(self, gate):
        self._gate = gate

    def __iter__(self):
        return self

    def __next__(self):
        if not self._gate.wait(timeout=10):
            raise StopIteration  # 失败保险：绝不把测试挂死
        raise StopIteration


class _RecordingPopen:
    def __init__(self, processes=(), on_spawn=None):
        self.commands = []
        self._processes = list(processes)
        self._on_spawn = on_spawn

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        process = self._processes.pop(0) if self._processes else _FakeProcess()
        if self._on_spawn is not None:
            self._on_spawn(process)
        return process


class VerifyWorkerCloseTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])

    def make_targets(self, tmp, count=2):
        for index in range(count):
            name = "c%d" % (index + 1)
            (tmp / "roots" / name).mkdir(parents=True, exist_ok=True)
            (tmp / ("%s.json" % name)).write_text("{}", encoding="utf-8")
        return tuple(("c%d" % (index + 1), "roots/c%d" % (index + 1),
                      "c%d.json" % (index + 1)) for index in range(count))

    def run_worker(self, tmp, event_hook=None, processes=(), targets=None):
        """跑一轮 VerifyWorker：路径与清单在临时目录里，normalized_manifest 打桩。"""
        targets = targets or self.make_targets(tmp)
        worker = installer_gui.VerifyWorker(targets)
        popen = _RecordingPopen(processes)
        events = []
        # DirectConnection：默认的 Auto 对普通 lambda 是 queued 投递，而测试主线程没有
        # 事件循环，钩子永远不触发。强制直连后回调同步跑在 worker 线程里——这正是
        # 「在线程仍活着时做判断/取证」所需要的。
        worker.event.connect(
            lambda payload: self._on_event(worker, payload, events, event_hook),
            Qt.DirectConnection)
        done = []
        worker.finished_with.connect(done.append, Qt.DirectConnection)
        with patch.object(installer_gui, "ROOT", tmp), \
                patch.object(installer_gui, "normalized_manifest", lambda source, scratch: []), \
                patch.object(installer_gui.subprocess, "Popen", popen):
            worker.start()
            worker.wait(30000)
        self.assertFalse(worker.isRunning(), "worker 线程没有在超时内结束")
        return popen, events, done, worker

    @staticmethod
    def _on_event(worker, payload, events, hook):
        events.append(payload)
        if hook is not None:
            hook(worker, payload)

    def test_an_interrupt_after_one_component_starts_no_second_process(self):
        # 第一个组件刚跑完（component_done）就关窗：第二个组件的子进程根本不该被启动。
        def hook(worker, payload):
            if payload.get("phase") == "component_done" and payload.get("component") == "c1":
                worker.requestInterruption()

        with tempfile.TemporaryDirectory(prefix="verify_close_") as name:
            tmp = Path(name)
            first = _FakeProcess()
            popen, events, done, _worker = self.run_worker(
                tmp, event_hook=hook, processes=[first])
        self.assertEqual(len(popen.commands), 1, popen.commands)
        # 第一个子进程是正常跑完的：没被杀，退出码也照旧上报。
        self.assertFalse(first.kill_called)
        self.assertEqual(done, [0])
        self.assertEqual([event["phase"] for event in events][-1], "component_done")

    def test_a_process_spawned_into_an_interrupt_is_killed_immediately(self):
        # 更窄的竞态：中断请求落在「顶部检查通过」与「Popen 返回」之间。刚起的孩子必须
        # 就地 kill()，而不是留给无人看管的循环继续用它跑完整个组件核对。
        with tempfile.TemporaryDirectory(prefix="verify_close_") as name:
            tmp = Path(name)
            targets = self.make_targets(tmp)
            worker = installer_gui.VerifyWorker(targets)
            first = _FakeProcess()
            popen = _RecordingPopen(
                [first, _FakeProcess()],
                on_spawn=lambda _process: worker.requestInterruption())

            events = []
            worker.event.connect(
                lambda payload: self._on_event(worker, payload, events, None))
            with patch.object(installer_gui, "ROOT", tmp), \
                    patch.object(installer_gui, "normalized_manifest",
                                 lambda source, scratch: []), \
                    patch.object(installer_gui.subprocess, "Popen", popen):
                worker.start()
                worker.wait(30000)
            self.assertEqual(len(popen.commands), 1, popen.commands)
            self.assertTrue(first.kill_called, "刚起的子进程没有被杀")
            self.assertTrue(first.wait_called)

    def test_close_event_stops_a_running_verify_and_starts_no_second_process(self):
        # closeEvent 的接线本身就是契约：worker 还阻塞在第一个组件的输出循环里时关窗，
        # 放行之后循环必须在顶部看到中断并退出——第二个组件的子进程不允许存在。
        # requestInterruption 只对在跑的线程生效，这正是本用例把 worker 钉住的原因；
        # 组件完成那一刻在线程内取证标志（线程结束 Qt 会清掉它）。
        with patch.object(installer_gui, "system_proxy_configured", return_value=False):
            window = installer_gui.LauncherWindow()
        self.addCleanup(window.close)
        gate = threading.Event()
        seen = []

        def hook(worker, payload):
            if payload.get("phase") == "component_done" and payload.get("component") == "c1":
                seen.append(worker.isInterruptionRequested())

        with tempfile.TemporaryDirectory(prefix="verify_close_") as name:
            tmp = Path(name)
            targets = self.make_targets(tmp)
            worker = installer_gui.VerifyWorker(targets)
            popen = _RecordingPopen([_FakeProcess(stdout=_GatedStdout(gate))])
            events = []
            seen = []
            worker.event.connect(
                lambda payload: self._on_event(worker, payload, events, hook),
                Qt.DirectConnection)
            done = []
            worker.finished_with.connect(done.append, Qt.DirectConnection)
            with patch.object(installer_gui, "ROOT", tmp), \
                    patch.object(installer_gui, "normalized_manifest",
                                 lambda source, scratch: []), \
                    patch.object(installer_gui.subprocess, "Popen", popen):
                worker.start()
                self._wait_for_event(events, "start", "c1")
                window.workers.append(worker)
                # 关窗：requestInterruption 命中在跑的线程；wait(5000) 会在放行后提前返回。
                threading.Timer(0.3, gate.set).start()
                window.closeEvent(QCloseEvent())
                worker.wait(30000)
            self.assertEqual(len(popen.commands), 1, popen.commands)
            self.assertEqual(seen, [True], "component_done 时刻中断标志未置位")
            self.assertEqual(done, [0])
            self.assertEqual([event["phase"] for event in events][-1], "component_done")

    @staticmethod
    def _wait_for_event(events, phase, component, timeout=10.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if any(event.get("phase") == phase and event.get("component") == component
                   for event in events):
                return
            time.sleep(0.01)
        raise AssertionError("等不到 %s/%s 事件：%s" % (phase, component, events))


if __name__ == "__main__":
    unittest.main()
