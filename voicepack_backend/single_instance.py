# Copyright (C) 2026 Diderde
# SPDX-License-Identifier: GPL-3.0-only
"""同机单实例门（B3-1）：第二个进程把已有窗口提到前台，然后自己退出。

为什么需要它：最近项目索引（`ProjectStore._write_recent_index`）与任务 catalog
（`TaskManager._save_catalog`）都是**读-改-写**，双开时后写者会整表覆盖前者，
丢的是用户记录。本门是第一道闸；跨进程租约是第二道（B3-2）。

两个名字彼此独立（`voicewt-gui` / `voicewt-installer`）：安装器与主程序**可以**同开，
但同一角色不得双开。

平台事实：Windows 上 QLocalServer 走命名管道，`removeServer` 主要清理的是崩溃残留的
文件型套接字；`SetForegroundWindow` 受 Windows 前台锁限制，可能提不上去——那是系统
策略，不是错误，提不到也只还原窗口，不弹窗打扰。
"""
from __future__ import annotations

import ctypes
import sys

from PySide6.QtCore import QObject, Signal

GUI_SERVER_NAME = "voicewt-gui"
INSTALLER_SERVER_NAME = "voicewt-installer"
#: 启动期探测等待上限：连不上就应当**快速**失败（命名管道不存在时 Qt 立刻报错），
#: 这个值只兜住「对端进程刚占名但还没 accept」的竞态窗口，不是给正常路径加的延迟。
PROBE_TIMEOUT_MS = 200


class SingleInstanceGate(QObject):
    """主实例持有的门。第二个进程连进来时发 `second_launch`。"""

    second_launch = Signal()

    def __init__(self, server, parent=None):
        super().__init__(parent)
        self._server = server
        #: 读完之前必须留住 socket 引用，否则会被 GC 掉、连接半开
        self._open = []
        server.newConnection.connect(self._on_connection)

    def _on_connection(self):
        socket = self._server.nextPendingConnection()
        if socket is None:
            return
        self._open.append(socket)
        socket.readyRead.connect(lambda value=socket: self._drain(value))
        socket.disconnected.connect(lambda value=socket: self._release(value))
        self.second_launch.emit()

    def _drain(self, socket):
        socket.readAll()          # 请求内容不参与判定，读完即关，避免半关状态

    def _release(self, socket):
        if socket in self._open:
            self._open.remove(socket)
        socket.deleteLater()

    def close(self) -> None:
        self._server.close()


def activate_window(window) -> bool:
    """把已存在的窗口提到前台（最小化先还原）。返回是否调到了系统前台接口。"""
    if window is None:
        return False
    if window.isMinimized():
        window.showNormal()
    window.raise_()
    window.activateWindow()
    if sys.platform != "win32":
        return False
    try:
        # winId() 在 Windows 上就是 HWND；ctypes 的原型必须先设，否则 64 位下按 int
        # 返回会被截断（本仓已有同类坑）。
        user32 = ctypes.windll.user32
        user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        user32.SetForegroundWindow.restype = ctypes.c_bool
        return bool(user32.SetForegroundWindow(int(window.winId())))
    except (AttributeError, OSError, ValueError):
        # 前台锁是 Windows 的策略；提不到也只还原窗口，不让第二实例因此报错。
        return False


def acquire(name: str, *, timeout_ms: int = PROBE_TIMEOUT_MS):
    """成功返回 `SingleInstanceGate`（本进程即主实例）；已有实例返回 None。

    连得上＝已有主实例：把「请前置窗口」的要求转达给它，自己退出。
    连不上＝成为主实例并监听；先 `removeServer` 清崩溃残留，否则上一次被硬杀的进程
    会把名字永久占住，之后谁都打不开。
    """
    from PySide6.QtNetwork import QLocalServer, QLocalSocket

    probe = QLocalSocket()
    probe.connectToServer(name)
    if probe.waitForConnected(timeout_ms):
        probe.write(b"activate")
        probe.waitForBytesWritten(100)
        probe.disconnectFromServer()
        probe.close()
        return None
    probe.close()
    QLocalServer.removeServer(name)
    server = QLocalServer()
    if not server.listen(name):
        # 竞态里另一个进程刚占下这个名字，或残留清不掉：宁可不双开，也不起第二个窗口。
        return None
    return SingleInstanceGate(server)
