"""Guarded, recycle-only project removal. Call from a background worker."""
import json
import os
import hashlib
import sys
from pathlib import Path

from .project_paths import ProjectPaths, project_descriptor_path, project_identity
from .project_access import _FileLease, STATE_NAME, access_state, assert_project_writable
from .storage import _write_json_unlocked, utc_now


class ProjectRemovalError(ValueError):
    pass


def _linked(path):
    return path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400)


def _removal_root(root, application_root):
    from .tool_paths import ToolPaths
    root = Path(os.path.abspath(str(root)))
    paths = ToolPaths(application_root)
    application = paths.app_root
    if root.parent == root or root == application or root in application.parents:
        raise ProjectRemovalError("不能删除磁盘根、程序目录或程序的父目录。")
    protected = paths.protected_directories(("tool", ".venv", ".git", "voicepack_backend",
        "voicepack_ui", "src", "source", "tests")) + [Path(sys.prefix).resolve(), Path(sys.base_prefix).resolve()]
    if any(root == item or root in item.parents or item in root.parents for item in protected):
        raise ProjectRemovalError("所选位置属于程序源码、运行环境或共享工具保护范围，未删除。")
    if not root.is_dir():
        raise ProjectRemovalError("项目目录已失效；可仅从最近列表移除。")
    for ancestor in (root,) + tuple(root.parents):
        if _linked(ancestor):
            raise ProjectRemovalError("项目路径经过链接或重解析点，未执行磁盘删除。")
    return root.resolve()


def _inspect_project(root, expected_project_id):
    descriptor = project_descriptor_path(root, must_exist=True)
    if (descriptor.parent != root and _linked(descriptor.parent)) or _linked(descriptor):
        raise ProjectRemovalError("项目描述路径经过链接或重解析点，未执行磁盘删除。")
    raw = descriptor.read_bytes()
    config = json.loads(raw.decode("utf-8-sig"))
    paths = ProjectPaths(root, config)
    identity = project_identity(root, config)
    if not expected_project_id or identity != expected_project_id:
        raise ProjectRemovalError("项目 ID 与用户选择不一致，未删除。")
    if config.get("category") not in ("air", "land"):
        raise ProjectRemovalError("项目类别无效，未删除。")
    terminal = {"succeeded", "partial", "paused", "failed", "cancelled", "interrupted"}
    for speaker in config.get("speakers", []):
        for state in paths.speaker(speaker["id"], "tasks").glob("*/state.json"):
            if state.stat().st_size > 64 * 1024 * 1024:
                raise ProjectRemovalError("任务状态文件异常过大，无法安全确认活动状态。")
            row = json.loads(state.read_text("utf-8-sig"))
            if not isinstance(row, dict) or row.get("status") not in terminal:
                raise ProjectRemovalError("项目仍有活动任务或任务状态无法确认：" + state.parent.name)
    return {"project_id": identity, "name": config.get("name", root.name),
            "root": str(root), "descriptor": str(descriptor)}, raw


def _recycle_windows(root, *, owner_hwnd=0):
    from .windows_recycle import recycle_only
    try:
        recycle_only(root, owner_hwnd)
    except OSError as exc:
        raise ProjectRemovalError(str(exc)) from exc


def recycle_project(root, expected_project_id, *, application_root=None, owner_hwnd=0):
    """One external operation lease plus a persistent per-project write barrier.

    Windows refuses the directory move with its internal lock handle open. The
    ordinary exclusive lease protects checks/state commit, then closes; the
    persistent deleting state rejects all new app writers during Shell work.
    """
    root = _removal_root(root, application_root)
    operation_key = hashlib.sha256((os.path.normcase(str(root)) + "\0" + expected_project_id).encode("utf8")).hexdigest()[:24]
    with _FileLease(root.parent, exclusive=True, lock_name=".vocalis-removal-" + operation_key + ".lock"):
        with _FileLease(root, exclusive=True):
            assert_project_writable(root)
            checked, descriptor_bytes = _inspect_project(root, expected_project_id)
            previous = access_state(root)
            barrier = {"state": "deleting", "project_id": expected_project_id, "started_at": utc_now()}
            _write_json_unlocked(root / STATE_NAME, barrier)
        try:
            _recycle_windows(root, owner_hwnd=owner_hwnd)
        except Exception as recycle_error:
            # On success the barrier travels with the directory to the Recycle Bin.
            if root.is_dir():
                try:
                    with _FileLease(root, exclusive=True):
                        if (access_state(root) != barrier or
                                project_descriptor_path(root, must_exist=True).read_bytes() != descriptor_bytes):
                            raise ProjectRemovalError("原位置的项目或屏障已改变，未覆盖其状态。")
                        _write_json_unlocked(root / STATE_NAME, previous)
                except (OSError, ValueError) as restore_error:
                    raise ProjectRemovalError(f"{recycle_error}；恢复项目写入状态失败：{restore_error}") from recycle_error
            raise
    return checked


def restore_recycled_project(root, expected_project_id, *, application_root=None):
    """Explicitly re-enable an OS-restored/interrupted project; never automatic."""
    root = _removal_root(root, application_root)
    operation_key = hashlib.sha256((os.path.normcase(str(root)) + "\0" + expected_project_id).encode("utf8")).hexdigest()[:24]
    with _FileLease(root.parent, exclusive=True, lock_name=".vocalis-removal-" + operation_key + ".lock"):
        with _FileLease(root, exclusive=True):
            state = access_state(root)
            if state.get("state") != "deleting" or state.get("project_id") != expected_project_id:
                raise ProjectRemovalError("仅能明确恢复同一项目的未关闭删除记录；未清除其他写入屏障。")
            checked, _ = _inspect_project(root, expected_project_id)
            _write_json_unlocked(root / STATE_NAME, {"state": "writable", "removal_restored_at": utc_now()})
    return checked
