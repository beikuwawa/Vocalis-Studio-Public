"""Cooperative cross-process write leases and persistent migration barriers.

All locks fail immediately rather than blocking the GUI. Domain operations hold
a shared lease through their entire mutation; migration holds the exclusive
lease. External programs are checked separately by copy/identity validation.
"""
import json
import os
import threading
import functools
import inspect
from contextlib import contextmanager
from pathlib import Path


LOCK_NAME = ".vocalis-write.lock"
STATE_NAME = ".vocalis-access.json"
_local = threading.local()


class ProjectBusyError(ValueError):
    pass


def project_root_for(path):
    from .project_paths import (project_descriptor_path, compact_storage,
        _migration_stage_markers, ProjectPathError)
    lexical = Path(os.path.abspath(str(path)))
    # A path through stage/files must not escape the write boundary merely
    # because resolve follows an alias to another project. Journal/plan files
    # beside files/ remain owned by the migration implementation, not projects.
    try:
        markers = _migration_stage_markers(lexical if lexical.is_dir() else lexical.parent)
    except ProjectPathError as exc:
        raise ProjectBusyError(str(exc)) from exc
    for marker in markers:
        files = marker.parent / 'files'
        if lexical == files or files in lexical.parents:
            raise ProjectBusyError("这是未发布的迁移暂存副本，不能作为正式项目打开或写入。")
    candidate = lexical.resolve()
    if not candidate.is_dir():
        candidate = candidate.parent
    for ancestor in (candidate,) + tuple(candidate.parents):
        if ancestor.name == "info" and (ancestor / "project.json").is_file():
            # The descriptor container is not another project/write-lease root.
            if compact_storage(descriptor=json.loads((ancestor / "project.json").read_text("utf-8-sig"))):
                project_descriptor_path(ancestor.parent, must_exist=True)
                return ancestor.parent
        if project_descriptor_path(ancestor).is_file():
            return ancestor
    return None


def access_state(root):
    path = Path(root) / STATE_NAME
    if not path.exists():
        return {"state": "writable"}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or value.get("state") not in ("writable", "migrating", "relocated", "deleting"):
            raise ValueError("状态不受支持")
        return value
    except (OSError, ValueError) as exc:
        raise ProjectBusyError("项目写入状态损坏；未继续写入：" + str(exc)) from exc


def assert_project_writable(root):
    state = access_state(root)
    if state["state"] != "writable":
        reason = ("项目正在删除" if state["state"] == "deleting" else "项目正在迁移"
                  if state["state"] == "migrating" else "这是迁移后保留的原项目，请打开已发布位置或执行安全回退")
        raise ProjectBusyError(reason + "；未提交新的写入。")


class _FileLease:
    def __init__(self, root, exclusive, *, lock_name=LOCK_NAME):
        self.root, self.exclusive = Path(root).resolve(), exclusive
        if Path(lock_name).name != lock_name or lock_name in (".", ".."):
            raise ValueError("租约文件名无效")
        self.lock_name = lock_name
        self.file = None

    def __enter__(self):
        self.file = (self.root / self.lock_name).open("a+b")
        try:
            if os.name == "nt":
                import ctypes
                import msvcrt
                from ctypes import wintypes
                class Overlapped(ctypes.Structure):
                    _fields_ = [("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t),
                                ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD),
                                ("hEvent", wintypes.HANDLE)]
                self.overlapped = Overlapped()
                self.handle = msvcrt.get_osfhandle(self.file.fileno())
                self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                self.kernel.LockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                    wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(Overlapped)]
                self.kernel.UnlockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                    wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(Overlapped)]
                if not self.kernel.LockFileEx(self.handle, 1 | (2 if self.exclusive else 0), 0, 1, 0,
                                              ctypes.byref(self.overlapped)):
                    raise OSError(ctypes.get_last_error(), "project lease unavailable")
            else:
                import fcntl
                fcntl.flock(self.file, (fcntl.LOCK_EX if self.exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except OSError as exc:
            self.file.close(); self.file = None
            raise ProjectBusyError("项目仍有写入或正在迁移；请等待任务完成后重试。") from exc
        return self

    def __exit__(self, *args):
        if self.file is None:
            return
        if os.name == "nt":
            import ctypes
            self.kernel.UnlockFileEx(self.handle, 0, 1, 0, ctypes.byref(self.overlapped))
        else:
            import fcntl
            fcntl.flock(self.file, fcntl.LOCK_UN)
        self.file.close()


def file_lease(root, *, lock_name):
    """同机跨进程**独占**文件租约（复用项目租约的同一套 msvcrt/LockFileEx 实现）。

    给「不在项目根里、但同样是读-改-写」的应用级资料用：最近项目索引与任务 catalog
    （B3-2）。非阻塞——拿不到就立刻 `ProjectBusyError`，绝不自旋，因此不会冻 GUI；
    锁文件留在同一目录里，靠操作系统释放，进程被硬杀也不留悬挂锁。
    """
    return _FileLease(root, True, lock_name=lock_name)


@contextmanager
def project_write_scope(root):
    from .project_paths import project_descriptor_path, _assert_project_not_staged, is_trial_read, ProjectPathError
    if root is None:
        yield
        return
    try:
        _assert_project_not_staged(root)
    except ProjectPathError as exc:
        raise ProjectBusyError(str(exc)) from exc
    root = Path(root).resolve()
    if is_trial_read(root):
        raise ProjectBusyError("迁移试开只读，禁止提交写入或启动处理。")
    if not project_descriptor_path(root).is_file():
        yield
        return
    key = os.path.normcase(str(root))
    held = getattr(_local, "held", None)
    if held is None:
        held = _local.held = set()
    if key in held:
        yield
        return
    with _FileLease(root, exclusive=False):
        try:
            _assert_project_not_staged(root)
        except ProjectPathError as exc:
            raise ProjectBusyError(str(exc)) from exc
        assert_project_writable(root)
        # Reading/repositioning remains read-only. The first actual write at a
        # renamed layout-2 root records that address for future frozen absolute
        # task paths. This changes no task/request/history or content hashes.
        descriptor = project_descriptor_path(root, must_exist=True)
        config = json.loads(descriptor.read_text(encoding="utf-8-sig"))
        if (config.get("layout_version", 1) == 2 and config.get("recorded_root")
                and not root.name.startswith(".voicepack-creating-")):
            roots = list(config.get("recorded_roots", []))
            known = [config["recorded_root"]] + roots
            if not any(Path(value).resolve() == root for value in known):
                from .storage import _write_json_unlocked
                roots.append(str(root))
                config["recorded_roots"] = roots
                _write_json_unlocked(descriptor, config)
        held.add(key)
        try:
            yield
        finally:
            held.remove(key)


@contextmanager
def write_scope_for(path):
    with project_write_scope(project_root_for(path)):
        yield


def project_writer(parameter="project_path", attribute=None):
    """Hold a project lease for an existing mutation, including its file I/O."""
    def decorate(function):
        signature = inspect.signature(function)
        @functools.wraps(function)
        def guarded(*args, **kwargs):
            value = signature.bind(*args, **kwargs).arguments[parameter]
            if attribute:
                for name in attribute.split("."):
                    value = value[name] if isinstance(value, dict) else getattr(value, name)
            with project_write_scope(value):
                return function(*args, **kwargs)
        return guarded
    return decorate


@contextmanager
def migration_barrier(root, migration_id, *, resume=False):
    """Hold until copy, validation and activation finish. Never steals a lock."""
    from .storage import _write_json_unlocked
    root = Path(root).resolve()
    with _FileLease(root, exclusive=True):
        old = access_state(root)
        if old["state"] != "writable" and not (resume and old.get("migration_id") == migration_id and old["state"] == "migrating"):
            raise ProjectBusyError("项目已有迁移记录；请先恢复该迁移或选择正确项目位置。")
        state = {"state": "migrating", "migration_id": migration_id}
        _write_json_unlocked(root / STATE_NAME, state)
        try:
            yield state
        finally:
            # A crash deliberately leaves 'migrating' for explicit recovery.
            # A caught failure/cancel makes the unchanged source writable again.
            if state.get("state") != "relocated":
                state = {"state": "writable", "last_migration_id": migration_id}
            _write_json_unlocked(root / STATE_NAME, state)
