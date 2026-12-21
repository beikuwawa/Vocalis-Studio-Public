"""Local, explicitly trusted optional-tool packages; no imports or code execution.

Python 3.9 compatible. The GUI calls these blocking I/O functions from its existing
installer thread pool. JSON task/session protocol 1 remains the execution boundary;
this module never loads a plugin, runs Python, or downloads anything.
"""

import copy
import hashlib
import json
import ntpath
import os
import platform
import re
import stat
import tempfile
import threading
import time
import uuid
import zipfile
from collections import OrderedDict
from pathlib import Path, PurePosixPath

from .application_paths import get_app_paths
from .deployment import _lock as deployment_lock
from .runtime_file_identity import file_change_token
from .storage import (file_hash, object_hash, publish_new_directory, read_json,
                      retry_on_transient_handle, utc_now, write_json)


MANIFEST_NAME = "vocalis_tool.json"
SCHEMA_VERSION = 1
TASK_PROTOCOL = 1
SESSION_PROTOCOL = 1
REGISTRY_NAME = "registry.json"
GSV_TOOL_ID = "vocalis.gsv"
CAPABILITIES = frozenset(("inference", "asr", "dataset_1a", "dataset_1b",
                          "dataset_1c", "dataset_all", "sovits_train", "gpt_train"))
GSV_VERSIONS = frozenset(("v2ProPlus", "v4", "v5dev", "v5turbo"))
DEFAULT_LIMITS = {"max_archive_bytes": 48 * 1024 ** 3,
                  "max_total_bytes": 80 * 1024 ** 3,
                  "max_file_bytes": 24 * 1024 ** 3,
                  "max_files": 120000, "max_ratio": 250,
                  "max_manifest_bytes": 32 * 1024 ** 2}
_ID = re.compile(r"[a-z][a-z0-9.-]{0,63}\Z")
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_PACKAGE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}\Z")
_SHA = re.compile(r"[a-f0-9]{64}\Z")
_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", "CLOCK$"} | {
    prefix + str(i) for prefix in ("COM", "LPT") for i in range(1, 10)} | {
    prefix + suffix for prefix in ("COM", "LPT") for suffix in ("¹", "²", "³")}
_METADATA_CACHE = OrderedDict()
_METADATA_LOCK = threading.Lock()
_METADATA_CACHE_MAX = 16
WINDOWS_QPROCESS_PATH_LIMIT = 260


class ToolPackageError(ValueError):
    pass


class ToolPackageCancelled(ToolPackageError):
    pass


class ToolPackageConflict(ToolPackageError):
    """Trusted same-version replacement needs a separate, explicit decision."""
    def __init__(self, versions):
        self.versions = list(versions)
        super().__init__("相同版本已注册不同内容；须再次确认替换（CLI使用 --force）；旧内容保留")


_FILE_API = None


def _windows_file(path, access, sharing, disposition, mode):
    global _FILE_API
    import ctypes
    import msvcrt
    from ctypes import wintypes
    if _FILE_API is None:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                      ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        kernel.GetCurrentProcess.argtypes = []
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.DuplicateHandle.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE,
                                          ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD,
                                          wintypes.BOOL, wintypes.DWORD]
        kernel.DuplicateHandle.restype = wintypes.BOOL
        _FILE_API = kernel
    kernel = _FILE_API
    handle = kernel.CreateFileW(str(path), access, sharing, None, disposition, 0x00200000, None)
    if handle is None or handle == ctypes.c_void_p(-1).value:
        raise ToolPackageError("无法安全打开组件文件（可能有写入／替换占用）：" + str(ctypes.WinError(ctypes.get_last_error())))
    try:
        fd = msvcrt.open_osfhandle(handle, (os.O_RDWR if "+" in mode else os.O_RDONLY) | os.O_BINARY)
    except Exception:
        kernel.CloseHandle(handle)
        raise
    return os.fdopen(fd, mode)


def _open_locked_archive(path):
    """Windows denies existing/new writers and deletion until the fd closes."""
    return (_windows_file(path, 0x80000000, 1, 3, "rb") if os.name == "nt" else path.open("rb"))


class _WrittenTree:
    """Keep verified output handles through staging checks, no payload rereads.

    Windows directory rename requires child handles closed, even with delete
    sharing. Compare file IDs during the single staging inventory and seal
    immediately before rename. The deployment lock/private fresh stage exclude cooperating
    writers, not a hostile process running as this same user. Execution still
    requires independent full content authorization. Never persist this proof.
    """
    def __init__(self):
        self.handles = {}
        self.native_guards = {}
        self.identities = {}

    def create(self, name, path):
        handle = (_windows_file(path, 0xc0000000, 1 | 4, 1, "w+b")
                  if os.name == "nt" else path.open("x+b"))
        self.handles[name] = handle
        return handle

    def finish(self, name):
        """Transfer the guard off the bounded CRT fd table after each write.

        Large GSV packages exceed 40,000 files; retaining Python/CRT fds would
        hit the Windows ~8,192 fd limit. Native duplicate handles have no such
        CRT slot cost and preserve the very same file object's sharing guard.
        """
        handle = self.handles[name]
        info = os.fstat(handle.fileno())
        self.identities[name] = (info.st_dev, info.st_ino, info.st_size)
        if os.name == "nt":
            import ctypes
            import msvcrt
            from ctypes import wintypes
            duplicate = wintypes.HANDLE()
            process = _FILE_API.GetCurrentProcess()
            if not _FILE_API.DuplicateHandle(process, msvcrt.get_osfhandle(handle.fileno()), process,
                                             ctypes.byref(duplicate), 0, False, 2):
                raise ToolPackageError("无法保留解压文件写入保护：" + str(ctypes.WinError(ctypes.get_last_error())))
            self.native_guards[name] = duplicate.value
        handle.close()
        del self.handles[name]

    def check_file(self, name, actual):
        expected = self.identities.get(name)
        if not expected or not expected[1] or expected != (actual.st_dev, actual.st_ino, actual.st_size):
            _error("已验证解压文件身份被替换：" + name)

    def seal(self):
        self.close()

    def close(self):
        for handle in self.handles.values():
            handle.close()
        self.handles.clear()
        for handle in self.native_guards.values():
            _FILE_API.CloseHandle(handle)
        self.native_guards.clear()


class PackageInspection(dict):
    """Display data plus a non-serializable, live input capability.

    Only the private snapshot is used for installation. Editing/serializing the
    report dict cannot authorize different bytes. Call close() when done.
    """
    def __init__(self, report, stream, raw, bounds, origin):
        super().__init__(report)
        self._details = copy.deepcopy(report)
        self._stream, self._raw, self._bounds = stream, raw, dict(bounds)
        self._origin, self._lock = origin, threading.Lock()

    def close(self):
        with self._lock:
            if not self._stream.closed:
                self._stream.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def __del__(self):
        if hasattr(self, "_stream"):
            self._stream.close()

    def _check_input(self, archive):
        if self._stream.closed:
            _error("检查凭据已关闭；请重新检查组件包")
        path = _plain_path(archive, must_exist=True)
        current = path.stat()
        if (str(path) != self._details["archive"]
                or (current.st_dev, current.st_ino) != self._origin):
            _error("检查后输入路径已替换；请重新检查组件包")
        if os.name == "nt":
            held = os.fstat(self._stream.fileno())
            if (held.st_dev, held.st_ino) != self._origin:
                _error("检查句柄身份已改变")


def close_inspection(report):
    if isinstance(report, PackageInspection):
        report.close()


def _error(message):
    raise ToolPackageError(message)


def _sha(value, label):
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        _error(label + " 必须是小写 SHA-256")
    return value


def _identifier(value, label, pattern=_ID):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        _error("无效的" + label)
    return value


def _relative(value):
    """One canonical Windows-safe spelling, including case/ADS/device aliases."""
    if not isinstance(value, str) or not value or len(value) > 4096 or "\\" in value:
        _error("包路径必须使用非空相对 POSIX 路径")
    parts = value.split("/")
    if (ntpath.isabs(value) or ntpath.splitdrive(value)[0]
            or any(part in ("", ".", "..") for part in parts)
            or any(part.endswith((".", " "))
                   or part.split(".", 1)[0].upper() in _RESERVED
                   or any(ord(c) < 32 or c in '<>:"|?*' for c in part)
                   for part in parts)):
        _error("不安全的包内路径：" + value)
    return PurePosixPath(value).as_posix()


def _plain_path(path, *, must_exist=False):
    """Reject symlinks/junctions in the entire path, before resolve follows them."""
    path = Path(os.path.abspath(str(path)))
    for item in reversed((path,) + tuple(path.parents)):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            _error("路径含链接或重解析点：" + str(item))
    if must_exist and not path.exists():
        _error("路径不存在：" + str(path))
    return path


def _inside(root, relative):
    relative = _relative(relative)
    result = _plain_path(root / Path(relative))
    try:
        result.relative_to(root)
    except ValueError:
        _error("路径超出工具包目录")
    return result


def validate_windows_runtime_path(python_path, *, native_paths=(), system=None):
    """Reject paths the current Windows process/native load chain cannot use.

    This is a conservative limit of our existing launch chain, not an NTFS
    storage limit. Count UTF-16 code units, excluding the terminating NUL;
    never add an extended-length prefix that changes existing path identities.
    The function is static: no interpreter, import or process is started.
    """
    windows = (system or platform.system()) == "Windows"
    def check(value, role):
        path = Path(os.path.abspath(str(value)))
        if windows:
            units = len(str(path).encode("utf-16-le")) // 2
            if units >= WINDOWS_QPROCESS_PATH_LIMIT:
                _error("当前 Windows QProcess／原生库加载链要求%s绝对路径少于260个UTF-16单位"
                       "（当前%s）；请将程序／组件安装到更短目录。未启动或隐式改用其他环境：%s"
                       % (role, units, path))
        return _plain_path(path)
    python = check(python_path, "Python ")
    for path in native_paths:
        check(path, "DLL／PYD／EXE ")
    return python


def _package_native_paths(directory, manifest):
    return (directory / Path(record["path"]) for record in manifest["files"]
            if Path(record["path"]).suffix.lower() in (".dll", ".pyd", ".exe"))


def _json_bytes(raw, label):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                _error(label + " 包含重复 JSON 字段：" + key)
            result[key] = value
        return result
    try:
        value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique,
                           parse_constant=lambda value: _error(label + " 含非有限数值"))
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ToolPackageError(label + " 不是有效 UTF-8 JSON") from exc
    if not isinstance(value, dict):
        _error(label + " 必须是 JSON 对象")
    return value


def _limits(overrides):
    values = dict(DEFAULT_LIMITS)
    if overrides:
        if set(overrides) - set(values):
            _error("未知的包大小限制")
        values.update(overrides)
    if any(type(value) not in (int, float) or value <= 0 for value in values.values()):
        _error("包大小限制必须为有限正数")
    if any(not value < float("inf") for value in values.values()):
        _error("包大小限制必须为有限正数")
    return values


def _validate_manifest(value, limits):
    required = {"schema_version", "tool_id", "version", "name", "protocol",
                "capabilities", "platform", "hardware", "runtime", "entry",
                "host_binding", "files", "licenses"}
    if set(value) - (required | {"description", "source"}) or required - set(value):
        _error("工具包描述字段不完整或含未知字段")
    if type(value["schema_version"]) is not int or value["schema_version"] != SCHEMA_VERSION:
        _error("不支持的工具包描述版本")
    _identifier(value["tool_id"], "工具 ID")
    if value["tool_id"] != GSV_TOOL_ID:
        _error("当前仅支持固定工具 ID vocalis.gsv，不是任意插件加载器")
    _identifier(value["version"], "工具版本", _VERSION)
    if not isinstance(value["name"], str) or not value["name"].strip() or len(value["name"]) > 160:
        _error("工具名称不能为空或过长")
    protocol = value["protocol"]
    if not isinstance(protocol, dict) or set(protocol) - {"task", "session"}:
        _error("无效的 JSON 协议声明")
    if (type(protocol.get("task")) is not int or protocol.get("task") != TASK_PROTOCOL
            or ("session" in protocol and (type(protocol["session"]) is not int
                                          or protocol["session"] != SESSION_PROTOCOL))):
        _error("工具包与当前任务／会话 JSON 协议不兼容")
    capabilities = value["capabilities"]
    if (not isinstance(capabilities, list) or not capabilities
            or any(not isinstance(c, str) or c not in CAPABILITIES for c in capabilities)
            or len(set(capabilities)) != len(capabilities)):
        _error("能力声明无效；只接受当前 GSV 任务能力")
    system = value["platform"]
    if (not isinstance(system, dict) or set(system) != {"os", "arch"}
            or not isinstance(system["os"], list) or not system["os"]
            or len(system["os"]) != 1
            or any(not isinstance(n, str) for n in system["os"])
            or set(system["os"]) - {"Windows"}
            or not isinstance(system["arch"], list) or not system["arch"]
            or len(system["arch"]) > 2
            or any(not isinstance(n, str) for n in system["arch"])
            or set(system["arch"]) - {"AMD64", "x86_64"}):
        _error("仅支持明确声明 Windows 64 位的适配包")
    hardware = value["hardware"]
    if not isinstance(hardware, dict) or set(hardware) - {"cpu", "cuda", "min_compute_capability", "precisions"}:
        _error("无效的硬件约束声明")
    if any(type(hardware.get(k)) is not bool for k in ("cpu", "cuda")) or not (hardware["cpu"] or hardware["cuda"]):
        _error("必须明确声明 CPU／CUDA 支持")
    if "min_compute_capability" in hardware and not re.fullmatch(r"[1-9][0-9]*\.[0-9]+", str(hardware["min_compute_capability"])):
        _error("CUDA 计算能力约束无效")
    precisions = hardware.get("precisions")
    if (not isinstance(precisions, list) or not precisions
            or len(precisions) > 3
            or any(p not in ("float32", "float16", "bfloat16") for p in precisions)):
        _error("必须声明受支持精度")
    runtime, entry, binding = value["runtime"], value["entry"], value["host_binding"]
    if (not isinstance(runtime, dict) or set(runtime) != {"python", "python_version"}
            or not isinstance(runtime["python_version"], str)
            or len(runtime["python_version"]) > 32
            or not re.fullmatch(r"3\.[0-9]+\.[0-9]+", runtime["python_version"])):
        _error("独立 Python runtime 声明无效")
    if not isinstance(entry, dict) or set(entry) != {"path", "mode"} or entry["mode"] != "json-stdio":
        _error("入口必须是已有 JSON stdin/stdout 子进程协议")
    if (not isinstance(binding, dict) or set(binding) - {"adapter", "gsv_root", "versions", "asr_engines"}
            or {"adapter", "gsv_root", "versions"} - set(binding)
            or binding["adapter"] != "vocalis.gsv.v1"
            or not isinstance(binding["versions"], list) or not binding["versions"]
            or any(v not in GSV_VERSIONS for v in binding["versions"])
            or len(set(binding["versions"])) != len(binding["versions"])):
        _error("只支持已知 vocalis.gsv.v1 适配器及保留的四款型号")
    engines = binding.get("asr_engines", ["faster_whisper", "funasr"])
    if (not isinstance(engines, list) or not engines or len(set(engines)) != len(engines)
            or any(engine not in ("faster_whisper", "funasr") for engine in engines)):
        _error("ASR 引擎声明无效")
    _relative(binding["gsv_root"])
    files = value["files"]
    if not isinstance(files, list) or not files or len(files) > limits["max_files"]:
        _error("工具包文件清单为空或过大")
    seen, mapping, total = {}, {}, 0
    for record in files:
        if not isinstance(record, dict) or set(record) != {"path", "size", "sha256"}:
            _error("文件清单字段无效")
        name = _relative(record["path"])
        folded = name.casefold()
        if folded == MANIFEST_NAME.casefold() or folded in seen or folded.endswith(".vocalis-part"):
            _error("文件清单包含大小写冲突或重复路径：" + name)
        if type(record["size"]) is not int or not 0 <= record["size"] <= limits["max_file_bytes"]:
            _error("文件大小无效或超限：" + name)
        _sha(record["sha256"], "文件校验值")
        seen[folded] = name
        mapping[name] = record
        total += record["size"]
    if total > limits["max_total_bytes"]:
        _error("解包总大小超限")
    for name in mapping:
        for parent in PurePosixPath(name).parents:
            if parent.as_posix().casefold() in seen:
                _error("文件与目录路径冲突：" + name)
    for role, name in (("runtime", runtime["python"]), ("entry", entry["path"])):
        if _relative(name) not in mapping or mapping[name]["size"] == 0:
            _error(role + " 缺失或不在清单中")
    if not any(name.startswith(binding["gsv_root"] + "/") for name in mapping):
        _error("gsv_root 没有受清单覆盖的文件")
    licenses = value["licenses"]
    if not isinstance(licenses, list) or not licenses or any(_relative(n) not in mapping for n in licenses):
        _error("包必须保留清单中的许可文件")
    return mapping


def _trust(manifest, archive_sha, manifest_sha, trusted_sources):
    """External allowlist trust, never a manifest's self-asserted publisher/hash."""
    if trusted_sources is None:
        return None
    if isinstance(trusted_sources, (str, os.PathLike)):
        path = _plain_path(trusted_sources, must_exist=True)
        if path.stat().st_size > 2 * 1024 ** 2:
            _error("可信来源索引过大")
        trusted_sources = _json_bytes(path.read_bytes(), "可信来源索引")
    if (not isinstance(trusted_sources, dict) or type(trusted_sources.get("schema_version")) is not int
            or trusted_sources.get("schema_version") != 1
            or set(trusted_sources) != {"schema_version", "packages"}
            or not isinstance(trusted_sources["packages"], list)
            or len(trusted_sources["packages"]) > 10000):
        _error("可信来源索引格式无效")
    matches = []
    for item in trusted_sources["packages"]:
        required = {"tool_id", "version", "archive_sha256", "manifest_sha256", "publisher", "source"}
        if not isinstance(item, dict) or required - set(item) or set(item) - (required | {"revoked"}):
            _error("可信来源记录格式无效")
        _sha(item["archive_sha256"], "可信包校验值")
        _sha(item["manifest_sha256"], "可信描述校验值")
        if any(not isinstance(item[key], str) or not item[key].strip() for key in ("publisher", "source")):
            _error("可信来源必须说明发布者和来源")
        if type(item.get("revoked", False)) is not bool:
            _error("可信来源撤销标志无效")
        if (item["tool_id"] == manifest["tool_id"] and item["version"] == manifest["version"]
                and item["archive_sha256"] == archive_sha and item["manifest_sha256"] == manifest_sha):
            matches.append(item)
    if len(matches) > 1:
        _error("可信来源索引包含重复或冲突记录")
    return copy.deepcopy(matches[0]) if matches and not matches[0].get("revoked", False) else None


def _hash_file(path, *, cancel=None, progress=None, phase="checking_file"):
    digest, processed = hashlib.sha256(), 0
    size = path.stat().st_size
    with path.open("rb") as handle:
        while True:
            _check_cancel(cancel)
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            processed += len(chunk)
            if processed % (16 * 1024 * 1024) == 0:
                _notify(progress, phase, current_bytes=processed, total_bytes=size)
    _notify(progress, phase, current_bytes=processed, total_bytes=size)
    return digest.hexdigest()


def _hash_stream(handle, size, *, cancel=None, progress=None, snapshot=None):
    """One archive digest pass; non-Windows also freezes the exact read bytes."""
    digest, processed, last_update = hashlib.sha256(), 0, time.monotonic()
    _notify(progress, "checking_archive", current_bytes=0, total_bytes=size)
    while True:
        _check_cancel(cancel)
        block = handle.read(1024 * 1024)
        if not block:
            break
        processed += len(block)
        if processed > size:
            _error("检查期间组件包大小已改变")
        digest.update(block)
        if snapshot is not None:
            snapshot.write(block)
        if time.monotonic() - last_update >= .25:
            _notify(progress, "checking_archive", current_bytes=processed, total_bytes=size)
            last_update = time.monotonic()
    if processed != size:
        _error("检查期间组件包大小已改变")
    _notify(progress, "checking_archive", current_bytes=processed, total_bytes=size)
    return digest.hexdigest()


def _hash_manifest(raw):
    return hashlib.sha256(raw).hexdigest()


def inspect_package(archive, *, trusted_sources=None, limits=None, system=None, machine=None,
                    cancel=None, progress=None):
    """Hash/read a ZIP statically. An untrusted package is inspectable, not runnable."""
    archive = _plain_path(archive, must_exist=True)
    bounds = _limits(limits)
    if not archive.is_file() or archive.stat().st_size > bounds["max_archive_bytes"]:
        _error("组件包不是普通文件或压缩大小超限")
    stream = _open_locked_archive(archive)
    before = os.fstat(stream.fileno())
    origin = (before.st_dev, before.st_ino)
    try:
        if not stat.S_ISREG(before.st_mode) or getattr(before, "st_file_attributes", 0) & 0x400:
            _error("组件包不是普通文件")
        if before.st_size > bounds["max_archive_bytes"]:
            _error("组件包压缩大小超限")
        if os.name == "nt":
            digest = _hash_stream(stream, before.st_size, cancel=cancel, progress=progress)
        else:
            # A held POSIX fd does not deny in-place writes. Freeze the bytes
            # while hashing once, then read only this private anonymous copy.
            paths = get_app_paths()
            original, stream = stream, tempfile.TemporaryFile(
                dir=str(paths.ensure_directory(paths.temp_dir)))
            try:
                digest = _hash_stream(original, before.st_size, cancel=cancel,
                                      progress=progress, snapshot=stream)
            finally:
                original.close()
        stream.seek(0)
        with zipfile.ZipFile(stream) as handle:
            infos, names, total = handle.infolist(), {}, 0
            if len(infos) > bounds["max_files"] * 2 + 1:
                _error("压缩包成员数超限")
            for info in infos:
                _check_cancel(cancel)
                raw = info.filename[:-1] if info.is_dir() else info.filename
                name = _relative(raw)
                if name.casefold() in names:
                    _error("压缩包包含大小写冲突或重复成员：" + name)
                names[name.casefold()] = info
                mode = (info.external_attr >> 16) & 0xffff
                kind = stat.S_IFMT(mode)
                if (kind not in (0, stat.S_IFREG, stat.S_IFDIR)
                        or info.external_attr & 0x400 or info.flag_bits & 1):
                    _error("拒绝链接、特殊文件、重解析点或加密成员：" + name)
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    _error("不支持的压缩方法：" + name)
                if (info.file_size > bounds["max_file_bytes"]
                        or info.file_size / max(info.compress_size, 1) > bounds["max_ratio"]):
                    _error("压缩包文件大小或压缩比超限：" + name)
                total += info.file_size
            if total > bounds["max_total_bytes"]:
                _error("压缩包解包总量超限")
            manifest_info = names.get(MANIFEST_NAME.casefold())
            if (manifest_info is None or manifest_info.filename != MANIFEST_NAME
                    or manifest_info.is_dir() or manifest_info.file_size > bounds["max_manifest_bytes"]):
                _error("不是 Vocalis 适配包：缺少有界的根级 " + MANIFEST_NAME)
            raw = handle.read(manifest_info)
            manifest = _json_bytes(raw, "工具包描述")
            mapping = _validate_manifest(manifest, bounds)
            expected = set(mapping) | {MANIFEST_NAME}
            actual = {item.filename for item in infos if not item.is_dir()}
            if actual != expected:
                _error("压缩包与文件清单不一致（缺失／额外文件）")
            for name, record in mapping.items():
                if names[name.casefold()].file_size != record["size"]:
                    _error("成员大小与描述不一致：" + name)
            for item in infos:
                path = item.filename.rstrip("/")
                if item.is_dir() and not any(name.startswith(path + "/") for name in mapping):
                    _error("拒绝清单外的空目录：" + path)
        manifest_sha = _hash_manifest(raw)
        trust = _trust(manifest, digest, manifest_sha, trusted_sources)
        system, machine = system or platform.system(), machine or platform.machine()
        compatible = system in manifest["platform"]["os"] and machine.casefold() in {m.casefold() for m in manifest["platform"]["arch"]}
        report = {"schema_version": 1, "archive": str(archive), "archive_sha256": digest,
                  "archive_size": before.st_size, "manifest_sha256": manifest_sha,
                  "manifest": manifest, "trusted": bool(trust), "trust": trust,
                  "compatible": compatible, "installable": bool(trust) and compatible,
                  "reason": ("来源未受信任；只允许查看，不能安装或执行" if not trust else
                             "当前操作系统／架构不兼容" if not compatible else
                             "静态检查通过；硬件和实际能力仍需既有子进程预检"),
                  "total_bytes": sum(record["size"] for record in mapping.values()),
                  "file_count": len(mapping)}
        result = PackageInspection(report, stream, raw, bounds, origin)
        result._check_input(archive)
        _notify(progress, "checked", current_bytes=before.st_size, total_bytes=before.st_size)
        return result
    except Exception as exc:
        stream.close()
        if isinstance(exc, (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError)):
            raise ToolPackageError("无法读取组件 ZIP：" + str(exc)) from exc
        raise


def _registry(root):
    path = _inside(root, REGISTRY_NAME)
    if not path.exists():
        return {"schema_version": 1, "revision": 0, "tools": {}}
    if path.stat().st_size > 4 * 1024 ** 2:
        _error("工具注册记录过大")
    value = _json_bytes(path.read_bytes(), "工具注册记录")
    if (not isinstance(value, dict) or value.get("schema_version") != 1
            or type(value.get("revision")) is not int or value["revision"] < 0
            or not isinstance(value.get("tools"), dict)):
        _error("工具注册记录损坏；未按空白配置继续")
    for tool_id, item in value["tools"].items():
        _identifier(tool_id, "注册工具 ID")
        if (not isinstance(item, dict) or type(item.get("enabled")) is not bool
                or not isinstance(item.get("versions"), dict)
                or item["enabled"] and item.get("active") is None
                or item.get("active") is not None and item["active"] not in item["versions"]):
            _error("工具注册版本／启用状态损坏")
        for package_id, record in item["versions"].items():
            if not isinstance(record, dict):
                _error("工具注册版本记录损坏")
            _identifier(package_id, "包 ID", _PACKAGE_ID)
            _identifier(record.get("version"), "已注册版本", _VERSION)
            _sha(record.get("archive_sha256"), "已注册包校验值")
            _sha(record.get("manifest_sha256"), "已注册描述校验值")
            if package_id != record["version"] + "-" + record["archive_sha256"][:16]:
                _error("注册包 ID 与版本／完整包校验值不一致")
            if record.get("path") != tool_id + "/" + package_id:
                _error("注册路径不属于所声明包")
    return value


def _write_registry(root, value):
    value["revision"] += 1
    value["updated_at"] = utc_now()
    write_json(root / REGISTRY_NAME, value)


def _inventory_tree(directory, manifest, *, manifest_size=None, cancel=None, proof=None,
                    progress=None, transaction_id=None, total_bytes=None):
    """Exact membership/type/size only. Never opens payloads for content reads."""
    root = _plain_path(directory, must_exist=True)
    if not root.is_dir():
        _error("已安装组件不是目录")
    expected = {record["path"]: record for record in manifest["files"]}
    actual, actual_dirs = set(), set()
    expected_dirs = {parent.as_posix() for name in expected for parent in PurePosixPath(name).parents
                     if parent.as_posix() != "."}
    pending = [(root, "")]
    last_update = time.monotonic()
    checked = 0
    while pending:
        _check_cancel(cancel)
        current, prefix = pending.pop()
        with os.scandir(current) as entries:
            for entry in entries:
                _check_cancel(cancel)
                name = prefix + entry.name
                # DirEntry.stat on Windows omits file IDs. One lstat supplies
                # type, reparse attributes, size and the held writer's identity.
                info = os.lstat(entry.path)
                if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                    _error("安装目录含链接或重解析点：" + name)
                if stat.S_ISDIR(info.st_mode):
                    actual_dirs.add(name)
                    pending.append((entry.path, name + "/"))
                    continue
                if not stat.S_ISREG(info.st_mode):
                    _error("安装目录含非普通文件／目录")
                actual.add(name)
                if name == MANIFEST_NAME:
                    if manifest_size is not None and info.st_size != manifest_size:
                        _error("安装描述大小不匹配")
                elif name not in expected:
                    _error("安装目录存在清单外文件：" + name)
                elif info.st_size != expected[name]["size"]:
                    _error("安装文件校验失败（大小不匹配）：" + name)
                else:
                    checked += 1
                if proof is not None:
                    proof.check_file(name, info)
                now = time.monotonic()
                if progress is not None and now - last_update >= .25:
                    _notify(progress, "preparing_publish", transaction_id=transaction_id,
                            current=len(expected), total=len(expected),
                            current_bytes=total_bytes, total_bytes=total_bytes,
                            checked_files=checked, check_total=len(expected))
                    last_update = now
    if actual != set(expected) | {MANIFEST_NAME} or actual_dirs != expected_dirs:
        _error("安装目录存在清单外文件或缺件")


def _verify_tree(directory, manifest, manifest_sha, *, cancel=None):
    """Independent content authorization for old installs, not fresh extraction."""
    root = _plain_path(directory, must_exist=True)
    _inventory_tree(root, manifest, cancel=cancel)
    expected = _validate_manifest(manifest, DEFAULT_LIMITS)
    if file_hash(root / MANIFEST_NAME) != manifest_sha:
        _error("已安装工具描述已改变")
    for name, record in expected.items():
        _check_cancel(cancel)
        path = _inside(root, name)
        if not path.is_file() or path.stat().st_size != record["size"] or _hash_file(path, cancel=cancel) != record["sha256"]:
            _error("安装文件校验失败：" + name)


def _check_cancel(cancel):
    if cancel and cancel():
        raise ToolPackageCancelled("组件安装已取消；旧版和可恢复暂存状态保留")


def _notify(progress, phase, **data):
    if progress:
        progress(dict(data, phase=phase))


def _journal(root, transaction_id):
    _identifier(transaction_id, "安装事务 ID", _VERSION)
    path = _inside(root, ".journals/" + transaction_id + ".json")
    return path


def _read_journal(root, transaction_id):
    value = read_json(_journal(root, transaction_id))
    if (not isinstance(value, dict) or value.get("schema_version") != 1
            or value.get("transaction_id") != transaction_id
            or value.get("stage") != ".staging/" + transaction_id
            or value.get("phase") not in ("extracting", "verified", "published", "registered")
            or value.get("state") not in ("running", "cancelled", "failed", "complete")):
        _error("安装恢复记录损坏")
    _identifier(value.get("tool_id"), "恢复工具 ID")
    _identifier(value.get("package_id"), "恢复包 ID", _PACKAGE_ID)
    if value.get("destination") != value["tool_id"] + "/" + value["package_id"]:
        _error("恢复目标不属于安装事务")
    return value


def install_package(archive, packages_root, *, confirmed=False, trusted_sources=None,
                    limits=None, cancel=None, progress=None, resume_transaction=None, in_use=None,
                    inspection=None, force=False):
    """Reuse a live inspection, stream-verify extraction, then register.

    force authorizes only switching to different *externally trusted* content
    with the same version. It never overwrites/removes the old package tree.
    """
    if confirmed is not True:
        _error("尚未确认安装；未写入组件或注册记录")
    owned = inspection is None
    receipt = inspection if inspection is not None else inspect_package(
        archive, trusted_sources=trusted_sources, limits=limits, cancel=cancel, progress=progress)
    try:
        if not isinstance(receipt, PackageInspection):
            _error("需要本进程仍有效的检查凭据，不能从JSON／旧报告恢复摘要授权")
        with receipt._lock:
            receipt._check_input(archive)
            if _limits(limits) != receipt._bounds:
                _error("检查与安装限制已变化，请重新检查")
            report = copy.deepcopy(receipt._details)
            # Re-read the external authorization, including revocations. Never
            # treat cached report['trust'] or a journal as its own authority.
            report["trust"] = _trust(report["manifest"], report["archive_sha256"],
                                     report["manifest_sha256"], trusted_sources)
            if not report["trust"]:
                _error("来源未受信任或授权已撤销；不能安装")
            target = report["manifest"]["platform"]
            if (platform.system() not in target["os"]
                    or platform.machine().casefold() not in {m.casefold() for m in target["arch"]}):
                _error("当前操作系统／架构不兼容")
            return _install_inspected(receipt, report, packages_root, force=force, cancel=cancel,
                                      progress=progress, resume_transaction=resume_transaction, in_use=in_use,
                                      trusted_sources=trusted_sources)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise ToolPackageError("无法解压组件 ZIP：" + str(exc)) from exc
    finally:
        if owned:
            close_inspection(receipt)


def _extract_verified(receipt, stage, report, transaction_id, *, cancel, progress, proof):
    """Payload bytes are hashed while written; manifest uses inspected raw bytes."""
    manifest = report["manifest"]
    records = manifest["files"]
    total = report["total_bytes"]
    written_total, last_update = 0, time.monotonic()
    stage = _plain_path(stage, must_exist=True)
    created_directories = {stage}
    # One phase notification, then timed aggregate progress (not a file log).
    _notify(progress, "extracting", transaction_id=transaction_id, current=0,
            total=len(records), current_bytes=0, total_bytes=total)
    target = proof.create(MANIFEST_NAME, stage / MANIFEST_NAME)
    target.write(receipt._raw)
    target.flush()
    os.fsync(target.fileno())
    proof.finish(MANIFEST_NAME)
    receipt._stream.seek(0)
    with zipfile.ZipFile(receipt._stream) as handle:
        for index, record in enumerate(records):
            _check_cancel(cancel)
            # Canonical relative names were validated by the live inspection.
            # This fresh stage contains only directories created by this pass.
            path = stage / Path(record["path"])
            if path.parent not in created_directories:
                pending = []
                directory = path.parent
                while directory not in created_directories:
                    pending.append(directory)
                    directory = directory.parent
                for directory in reversed(pending):
                    directory.mkdir(exist_ok=False)
                    info = directory.lstat()
                    if (not stat.S_ISDIR(info.st_mode)
                            or getattr(info, "st_file_attributes", 0) & 0x400):
                        _error("解压目录不是普通目录：" + str(directory))
                    created_directories.add(directory)
            partial = path.with_name(path.name + ".vocalis-part")
            digest, written = hashlib.sha256(), 0
            target = proof.create(record["path"], partial)
            with handle.open(record["path"]) as source:
                while True:
                    _check_cancel(cancel)
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    written_total += len(chunk)
                    if written > record["size"]:
                        _error("解压数据超过已声明大小")
                    digest.update(chunk)
                    target.write(chunk)
                    now = time.monotonic()
                    if now - last_update >= .25:
                        _notify(progress, "extracting", transaction_id=transaction_id,
                                current=index, total=len(records), current_bytes=written_total, total_bytes=total)
                        last_update = now
                # Flush Python buffers before closing each writer. A power-loss
                # remnant is not authenticated by the journal; recovery below
                # re-extracts staging or independently verifies a published tree.
                target.flush()
            if written != record["size"] or digest.hexdigest() != record["sha256"]:
                _error("解压文件大小／SHA-256 不匹配：" + record["path"])
            retry_on_transient_handle(lambda: os.replace(str(partial), str(path)))
            proof.finish(record["path"])
    _notify(progress, "extracting", transaction_id=transaction_id, current=len(records),
            total=len(records), current_bytes=written_total, total_bytes=total)


def conflict_versions(previous, version, package_id):
    """同版本、不同包 ID ＝ 同版本装了不同内容；返回这些包 ID 的列表。

    唯一判定：安装流程（``_install_inspected``）与 ``tools.packages`` 的错误码映射
    （``toolpack_ops`` 只做映射）都从这里取结论，不再各写一遍比较。
    ``previous`` 是该工具当前的注册记录（可为 None）。
    """
    if not previous:
        return []
    return [str(key) for key, value in (previous.get("versions") or {}).items()
            if isinstance(value, dict) and value.get("version") == version
            and str(key) != str(package_id)]


def _install_inspected(receipt, report, packages_root, *, force, cancel, progress,
                       resume_transaction, in_use, trusted_sources):
    root = Path(os.path.abspath(str(packages_root)))
    manifest = report["manifest"]
    tool_id, version = manifest["tool_id"], manifest["version"]
    package_id = version + "-" + report["archive_sha256"][:16]
    # Validate the final, not staging, runtime path before any install write.
    # Recovery uses this same gate and leaves the previous active registration
    # and its durable journal untouched when the chosen root cannot launch.
    final_directory = root / tool_id / package_id
    validate_windows_runtime_path(final_directory / Path(manifest["runtime"]["python"]),
                                  native_paths=_package_native_paths(final_directory, manifest))
    root = _plain_path(root)
    root.mkdir(parents=True, exist_ok=True)
    transaction_id = resume_transaction or uuid.uuid4().hex
    with deployment_lock(root):
        registry = _registry(root)
        previous = registry["tools"].get(tool_id)
        if previous:
            _assert_idle(tool_id, previous["active"], in_use)
            conflicts = conflict_versions(previous, version, package_id)
            if conflicts and force is not True:
                raise ToolPackageConflict(conflicts)
            same_id = previous["versions"].get(package_id)
            if same_id and (same_id["archive_sha256"] != report["archive_sha256"]
                            or same_id["manifest_sha256"] != report["manifest_sha256"]):
                _error("包ID短摘要碰撞；拒绝替换已有目录，请使用明确的新版本")
        if resume_transaction:
            journal = _read_journal(root, transaction_id)
            if any(journal.get(key) != expected for key, expected in (
                    ("archive_sha256", report["archive_sha256"]), ("manifest_sha256", report["manifest_sha256"]),
                    ("tool_id", tool_id), ("package_id", package_id))):
                _error("恢复输入已改变；未复用旧暂存文件")
        else:
            journal = {"schema_version": 1, "transaction_id": transaction_id,
                       "tool_id": tool_id, "package_id": package_id,
                       "archive": report["archive"], "archive_sha256": report["archive_sha256"],
                       "manifest_sha256": report["manifest_sha256"],
                       "stage": ".staging/" + transaction_id,
                       "destination": tool_id + "/" + package_id,
                       "phase": "extracting", "state": "running", "created_at": utc_now()}
        journal_path = _journal(root, transaction_id)
        stage, destination = _inside(root, journal["stage"]), _inside(root, journal["destination"])
        journal["state"] = "running"
        journal["same_version_confirmed"] = force is True
        write_json(journal_path, journal)
        proof = _WrittenTree()
        try:
            _check_cancel(cancel)
            if not destination.exists():
                if stage.exists():
                    # A durable journal cannot authenticate residual bytes.
                    # Preserve them for diagnosis; do one safe fresh extraction
                    # instead of hashing all leftovers then extracting them.
                    abandoned = stage.with_name(stage.name + ".previous-" + uuid.uuid4().hex)
                    stage.rename(abandoned)
                    journal.setdefault("preserved_stages", []).append(abandoned.relative_to(root).as_posix())
                    journal["recovery_mode"] = "fresh_extraction_unproven_staging"
                    write_json(journal_path, journal)
                stage.mkdir(parents=True, exist_ok=False)
                _extract_verified(receipt, stage, report, transaction_id, cancel=cancel, progress=progress, proof=proof)
                receipt._check_input(report["archive"])
                _notify(progress, "preparing_publish", transaction_id=transaction_id,
                        current=report["file_count"], total=report["file_count"],
                        current_bytes=report["total_bytes"], total_bytes=report["total_bytes"],
                        checked_files=0, check_total=report["file_count"])
                _inventory_tree(stage, manifest, manifest_size=len(receipt._raw), cancel=cancel, proof=proof,
                                progress=progress, transaction_id=transaction_id, total_bytes=report["total_bytes"])
                journal["phase"] = "verified"
                write_json(journal_path, journal)
                _check_cancel(cancel)
                destination.parent.mkdir(parents=True, exist_ok=True)
                proof.seal()
                publish_new_directory(stage, destination)
                # ours 门（29fd3d7 同位）：发布后再清点一次 destination。封闭句柄后的
                # close→rename 边界替换（同尺寸不同内容）只有这道检查能逮住；
                # 只验 stage 会让被换过的字节带着注册上线。
                _inventory_tree(destination, manifest, manifest_size=len(receipt._raw), cancel=cancel, proof=proof)
                journal["verification_mode"] = "stream_sha256_and_inventory"
            else:
                # Old/already-published bytes were not written by this live
                # extraction. Read once independently, never trust phase alone.
                _notify(progress, "checking_existing", transaction_id=transaction_id)
                _verify_tree(destination, manifest, report["manifest_sha256"], cancel=cancel)
                journal["verification_mode"] = "existing_destination_full_verification"
            receipt._check_input(report["archive"])
            journal["phase"] = "published"
            write_json(journal_path, journal)
            _check_cancel(cancel)
            if previous:
                _assert_idle(tool_id, previous["active"], in_use)
            current_trust = _trust(manifest, report["archive_sha256"], report["manifest_sha256"], trusted_sources)
            if not current_trust:
                _error("安装期间外部来源授权已撤销；未更改活动注册")
            _notify(progress, "registering", transaction_id=transaction_id,
                    current=report["file_count"], total=report["file_count"],
                    current_bytes=report["total_bytes"], total_bytes=report["total_bytes"])
            item = registry["tools"].setdefault(tool_id, {"enabled": False, "active": None, "versions": {}})
            record = {"version": version, "path": journal["destination"],
                      "archive_sha256": report["archive_sha256"], "manifest_sha256": report["manifest_sha256"],
                      "trust": current_trust, "installed_at": utc_now()}
            item["versions"][package_id] = record
            item["active"], item["enabled"] = package_id, True
            _write_registry(root, registry)
            journal["phase"], journal["state"] = "registered", "complete"
            write_json(journal_path, journal)
            _notify(progress, "complete", transaction_id=transaction_id, tool_id=tool_id, package_id=package_id,
                    current=report["file_count"], total=report["file_count"],
                    current_bytes=report["total_bytes"], total_bytes=report["total_bytes"])
            return {"tool_id": tool_id, "package_id": package_id, "root": str(destination),
                    "transaction_id": transaction_id, "state": "registered"}
        except Exception as exc:
            journal["state"] = "cancelled" if isinstance(exc, ToolPackageCancelled) else "failed"
            journal["error"] = str(exc)
            try:
                write_json(journal_path, journal)
            except OSError:
                pass  # Keep the original cause; the previous durable journal remains.
            raise
        finally:
            proof.close()


def recover_installation(packages_root, transaction_id, *, confirmed=False,
                         trusted_sources=None, cancel=None, progress=None, limits=None, in_use=None,
                         force=False):
    root = _plain_path(packages_root, must_exist=True)
    journal = _read_journal(root, transaction_id)
    if journal["state"] == "complete":
        # A stale recovery action must not reactivate an older version over a
        # subsequent successful upgrade. Explicit rollback has its own API.
        return {"tool_id": journal["tool_id"], "package_id": journal["package_id"],
                "root": str(_inside(root, journal["destination"])),
                "transaction_id": transaction_id, "state": "already_complete"}
    return install_package(journal["archive"], root, confirmed=confirmed,
                           trusted_sources=trusted_sources, cancel=cancel, progress=progress,
                           limits=limits, resume_transaction=transaction_id, in_use=in_use, force=force)


def read_installation_journals(packages_root):
    """Read recovery status only; never resume, execute, or create directories."""
    root = _plain_path(packages_root)
    directory = _inside(root, ".journals")
    if not directory.exists():
        return []
    paths = sorted(directory.glob("*.json"))
    if len(paths) > 10000:
        _error("安装恢复记录过多，未无界读取")
    values = []
    for path in paths:
        try:
            _plain_path(path, must_exist=True)
            if path.stat().st_size > 1024 * 1024:
                _error("安装恢复记录过大")
            values.append(_read_journal(root, path.stem))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            values.append({"transaction_id": path.stem, "state": "invalid", "error": str(exc)})
    return values


def _registered_version(root, tool_id, package_id, record, trusted_sources, verify_files):
    path = _inside(root, record["path"])
    manifest_path = _inside(path, MANIFEST_NAME)
    if not manifest_path.is_file() or manifest_path.stat().st_size > DEFAULT_LIMITS["max_manifest_bytes"]:
        _error("注册组件缺少有效描述")
    raw = manifest_path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != record["manifest_sha256"]:
        _error("注册组件描述校验失败")
    manifest = _json_bytes(raw, "已注册工具描述")
    _validate_manifest(manifest, DEFAULT_LIMITS)
    if manifest["tool_id"] != tool_id or manifest["version"] != record["version"]:
        _error("注册身份与组件描述不一致")
    trust = _trust(manifest, record["archive_sha256"], digest, trusted_sources)
    if not trust:
        _error("当前来源索引未授权此已安装组件；不能执行")
    if verify_files:
        # Activation/rollback must not re-enable an old installation whose
        # location is now beyond the supported launcher path length. Ordinary
        # metadata reads stay read-only; execution also checks this public gate.
        validate_windows_runtime_path(path / Path(manifest["runtime"]["python"]),
                                      native_paths=_package_native_paths(path, manifest))
        _verify_tree(path, manifest, digest)
    result = {"package_id": package_id, "version": record["version"], "root": str(path),
            "python": str(_inside(path, manifest["runtime"]["python"])),
            "entry": str(_inside(path, manifest["entry"]["path"])),
            "bindings": {"adapter": manifest["host_binding"]["adapter"],
                         "gsv_root": str(_inside(path, manifest["host_binding"]["gsv_root"]))},
            "capabilities": list(manifest["capabilities"]),
            "versions": list(manifest["host_binding"]["versions"]),
            "asr_engines": list(manifest["host_binding"].get("asr_engines", ["faster_whisper", "funasr"])),
            "hardware": copy.deepcopy(manifest["hardware"]), "manifest": manifest,
            "archive_sha256": record["archive_sha256"], "manifest_sha256": digest,
            "trusted": True, "verified_files": bool(verify_files)}
    if not verify_files:
        result.pop("manifest")
        result["manifest_summary"] = {key: copy.deepcopy(manifest[key]) for key in (
            "schema_version", "tool_id", "version", "name", "protocol", "capabilities",
            "platform", "hardware", "runtime", "entry", "host_binding")}
    return result


def _path_identity(path):
    path = _plain_path(path)
    try:
        value = path.stat()
    except FileNotFoundError:
        return None
    if stat.S_ISREG(value.st_mode):
        token = file_change_token(path)
        # Windows st_ctime is creation time, not a content version. The first
        # memo was parsed/validated against the independent source catalog.
        return ("native-file", token) if token is not None else ("content-sha", file_hash(path))
    return ("directory", value.st_ino, value.st_mtime_ns, getattr(value, "st_ctime_ns", None))


def _metadata_key(root, registry, trusted_sources):
    """Metadata only: content/change identity, never a full runtime proof."""
    if isinstance(trusted_sources, (str, os.PathLike)):
        path = _plain_path(trusted_sources)
        trust_key = (str(path), _path_identity(path))
    elif trusted_sources is None:
        trust_key = None
    else:
        try:
            trust_key = object_hash(trusted_sources)
        except (TypeError, ValueError) as exc:
            raise ToolPackageError("可信来源索引不能规范序列化") from exc
    active = []
    for tool_id, item in registry["tools"].items():
        if item["enabled"] and item["active"] is not None:
            record = item["versions"][item["active"]]
            directory = _inside(root, record["path"])
            manifest = _inside(directory, MANIFEST_NAME)
            active.append((tool_id, item["active"], _path_identity(directory), _path_identity(manifest)))
    return (str(root), _path_identity(root / REGISTRY_NAME), object_hash(registry), tuple(active), trust_key)


def read_registered_tools(packages_root, *, trusted_sources=None, verify_files=True):
    """Explicit disabled/uninstalled records survive; never silently use legacy.

    Returns per-tool status. A bad optional tool is unavailable, not a GUI startup
    exception; a corrupt registry itself raises to prevent legacy fallback.
    verify_files=False is only for displaying metadata, never launching a tool.
    """
    root = _plain_path(packages_root)
    registry = _registry(root)
    metadata_key = None
    if not verify_files and registry["tools"]:
        metadata_key = _metadata_key(root, registry, trusted_sources)
        with _METADATA_LOCK:
            if metadata_key in _METADATA_CACHE:
                _METADATA_CACHE.move_to_end(metadata_key)
                return copy.deepcopy(_METADATA_CACHE[metadata_key])
    result = {}
    for tool_id, item in registry["tools"].items():
        status = {"tool_id": tool_id, "registered": True, "enabled": item["enabled"],
                  "active": item["active"], "available": False,
                  "installed_versions": copy.deepcopy(item["versions"])}
        if not item["enabled"] or item["active"] is None:
            status["reason"] = "用户已禁用／卸载此工具；不回退其他组件"
        else:
            try:
                status.update(_registered_version(root, tool_id, item["active"], item["versions"][item["active"]],
                                                  trusted_sources, verify_files))
                status["available"] = bool(verify_files)
                status["reason"] = "已校验；执行前仍需硬件及能力预检" if verify_files else "仅元数据，尚未校验文件"
            except (OSError, ValueError, KeyError, TypeError) as exc:
                status["reason"] = str(exc)
        result[tool_id] = status
    result = {"schema_version": 1, "revision": registry["revision"], "tools": result}
    if metadata_key is not None:
        with _METADATA_LOCK:
            _METADATA_CACHE[metadata_key] = copy.deepcopy(result)
            _METADATA_CACHE.move_to_end(metadata_key)
            while len(_METADATA_CACHE) > _METADATA_CACHE_MAX:
                _METADATA_CACHE.popitem(last=False)
    return result


def _assert_idle(tool_id, package_id, in_use):
    if in_use and in_use(tool_id, package_id):
        _error("工具仍被现有任务／会话使用；请等待结束或按现有机制取消")


def set_tool_enabled(packages_root, tool_id, enabled, *, trusted_sources=None, in_use=None):
    if type(enabled) is not bool:
        _error("启用状态必须是布尔值")
    root = _plain_path(packages_root, must_exist=True)
    _identifier(tool_id, "工具 ID")
    with deployment_lock(root):
        value = _registry(root)
        item = value["tools"].get(tool_id)
        if item is None:
            _error("工具尚未注册")
        _assert_idle(tool_id, item["active"], in_use)
        if enabled:
            if item["active"] is None:
                _error("工具已卸载；请先安装或选择保留版本")
            _registered_version(root, tool_id, item["active"], item["versions"][item["active"]], trusted_sources, True)
        item["enabled"] = enabled
        _write_registry(root, value)


def select_tool_version(packages_root, tool_id, package_id, *, trusted_sources=None, in_use=None):
    root = _plain_path(packages_root, must_exist=True)
    _identifier(tool_id, "工具 ID")
    _identifier(package_id, "包 ID", _PACKAGE_ID)
    with deployment_lock(root):
        value = _registry(root)
        item = value["tools"].get(tool_id)
        if item is None or package_id not in item["versions"]:
            _error("没有可切换的已保留版本")
        _assert_idle(tool_id, item["active"], in_use)
        _registered_version(root, tool_id, package_id, item["versions"][package_id], trusted_sources, True)
        item["active"], item["enabled"] = package_id, True
        _write_registry(root, value)


def uninstall_tool_version(packages_root, tool_id, package_id, *, confirmed=False, in_use=None):
    """Logical uninstall only. Retain package bytes/old versions for safe rollback.

    No project tree or arbitrary referenced path is ever deleted/moved. Disk
    reclamation is deliberately a separate, not implemented operation.
    """
    if confirmed is not True:
        _error("尚未确认卸载")
    root = _plain_path(packages_root, must_exist=True)
    _identifier(tool_id, "工具 ID")
    _identifier(package_id, "包 ID", _PACKAGE_ID)
    with deployment_lock(root):
        value = _registry(root)
        item = value["tools"].get(tool_id)
        if item is None or package_id not in item["versions"]:
            _error("工具版本尚未注册")
        _assert_idle(tool_id, package_id, in_use)
        if item["active"] == package_id:
            item["enabled"], item["active"] = False, None
        item["versions"][package_id]["uninstalled_at"] = utc_now()
        _write_registry(root, value)
    return {"tool_id": tool_id, "package_id": package_id, "state": "uninstalled",
            "files_retained": True}


def build_development_package(source_root, archive, *, manifest, files, cancel=None,
                              progress=None, limits=None, source_paths=None,
                              expected_files=None, compression=zipfile.ZIP_STORED,
                              compresslevel=None):
    """Assemble an explicit local allowlist; not a clean/releasable package proof.

    Never discovers files recursively, executes source, or invents trust. The
    caller supplies audited relative paths and metadata. Hash the exact bytes
    streamed to ZIP, rather than trusting a previous inventory or copying an
    entire rollback runtime. The resulting archive is untrusted until a separate
    trusted publisher process explicitly authorizes its exact archive+manifest.
    """
    source_root = _plain_path(source_root, must_exist=True)
    archive = _plain_path(archive)
    bounds = _limits(limits)
    if not source_root.is_dir() or archive.exists():
        _error("开发包源必须是目录且目标包不能已存在")
    if (not isinstance(files, (list, tuple)) or not files
            or len(files) > bounds["max_files"] or not isinstance(manifest, dict)
            or "files" in manifest):
        _error("需要明确文件 allowlist 和不含 files 的描述草稿")
    if source_paths is not None and (not isinstance(source_paths, dict) or set(source_paths) != set(files)):
        _error("便携投影必须为每个包路径明确登记同一源目录内的源文件")
    if expected_files is not None and (not isinstance(expected_files, dict) or set(expected_files) - set(files)):
        _error("打包输入校验清单与 allowlist 不一致")
    chosen, seen, declared_total = [], set(), 0
    for name in files:
        name = _relative(name)
        if name.casefold() in seen or name.casefold() == MANIFEST_NAME.casefold() or name.casefold().endswith(".vocalis-part"):
            _error("开发包 allowlist 包含重复／保留路径")
        seen.add(name.casefold())
        source = _inside(source_root, _relative(source_paths[name]) if source_paths is not None else name)
        if not source.is_file() or source == archive:
            _error("allowlist 源不是普通文件：" + name)
        size = source.stat().st_size
        if size > bounds["max_file_bytes"]:
            _error("开发包源文件过大：" + name)
        declared_total += size
        chosen.append((name, source, size))
    if declared_total > bounds["max_total_bytes"]:
        _error("开发包源总量超限")
    archive.parent.mkdir(parents=True, exist_ok=True)
    temporary = archive.with_name("." + archive.name + "." + uuid.uuid4().hex + ".part")
    output_manifest = copy.deepcopy(manifest)
    output_manifest["files"] = []
    try:
        with zipfile.ZipFile(temporary, "x", compression=compression, compresslevel=compresslevel,
                             allowZip64=True) as handle:
            for index, (name, source, expected_size) in enumerate(chosen):
                _check_cancel(cancel)
                before = source.stat()
                digest, count = hashlib.sha256(), 0
                with source.open("rb") as incoming, handle.open(name, "w", force_zip64=True) as outgoing:
                    while True:
                        _check_cancel(cancel)
                        block = incoming.read(1024 * 1024)
                        if not block:
                            break
                        count += len(block)
                        if count > expected_size:
                            _error("打包期间源文件变大：" + name)
                        digest.update(block)
                        outgoing.write(block)
                after = source.stat()
                if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino) or count != expected_size:
                    _error("打包期间源文件已改变：" + name)
                expected = (expected_files or {}).get(name)
                if expected and (count != expected["size"] or digest.hexdigest() != expected["sha256"]):
                    _error("打包输入与已审计基线不符：" + name)
                output_manifest["files"].append({"path": name, "size": count, "sha256": digest.hexdigest()})
                _notify(progress, "building", current=index + 1, total=len(chosen), path=name)
            _validate_manifest(output_manifest, bounds)
            raw = json.dumps(output_manifest, ensure_ascii=False, indent=2).encode("utf-8")
            if len(raw) > bounds["max_manifest_bytes"]:
                _error("开发包描述过大")
            handle.writestr(MANIFEST_NAME, raw)
        if temporary.stat().st_size > bounds["max_archive_bytes"]:
            _error("开发包压缩大小超限")
        _check_cancel(cancel)
        # Same-volume no-replace rename; never clobber an existing user archive.
        if archive.exists():
            _error("发布开发包时目标已出现，未覆盖")
        temporary.rename(archive)
        with inspect_package(archive, limits=bounds) as inspection:
            report = dict(inspection)
            report["development_only"] = True
            report["reason"] = "本机 allowlist 开发组装；不代表干净安装／发行验收，来源尚未授权"
            return report
    finally:
        if temporary.exists():
            temporary.unlink()


def main(argv=None):
    """Small static/package CLI; never runs package code or establishes trust."""
    import argparse
    import sys
    parser = argparse.ArgumentParser(description="Vocalis可信可选组件检查／安装／恢复")
    commands = parser.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("inspect")
    inspect.add_argument("archive")
    inspect.add_argument("--trusted-sources")
    for name in ("install", "recover"):
        command = commands.add_parser(name)
        command.add_argument("archive" if name == "install" else "transaction_id")
        command.add_argument("--packages-root", required=True)
        command.add_argument("--trusted-sources", required=True)
        command.add_argument("--confirm", action="store_true", help="明确确认安装写入")
        command.add_argument("--force", action="store_true", help="确认切换同版不同的已知可信内容，保留旧目录")
    args = parser.parse_args(argv)
    last = [None, 0.0]

    def progress(event):
        phase, now = event["phase"], time.monotonic()
        if phase != last[0] or now - last[1] >= .5:
            labels = {"checking_archive": "校验中", "checked": "校验完成", "extracting": "解压中",
                      "checking_existing": "校验已发布内容", "preparing_publish": "准备发布",
                      "registering": "登记中", "complete": "完成"}
            print(labels.get(phase, phase), file=sys.stderr, flush=True)
            last[:] = [phase, now]
    try:
        if args.command == "inspect":
            with inspect_package(args.archive, trusted_sources=args.trusted_sources, progress=progress) as report:
                result = dict(report)
        elif args.command == "install":
            result = install_package(args.archive, args.packages_root, confirmed=args.confirm,
                trusted_sources=args.trusted_sources, force=args.force, progress=progress)
        else:
            result = recover_installation(args.packages_root, args.transaction_id, confirmed=args.confirm,
                trusted_sources=args.trusted_sources, force=args.force, progress=progress)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
