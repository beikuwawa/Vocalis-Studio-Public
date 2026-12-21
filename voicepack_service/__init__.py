"""Vocalis 常驻服务（handoff §10.2 进程拓扑的 Python 侧）。

领域逻辑宿主；禁止 import 任何 QtWidgets。M0 只有 IPC 帧层与服务骨架，
业务 op 自 M1 起按 docs/ipc_protocol.md §6 目录增量接入。
"""
