"""Read-only local Windows change tokens for previously SHA-verified files.

Tokens are an in-process memo aid, never an independent content/trust receipt.
No ctypes/DLL is loaded on non-Windows. Ambiguous identities and API errors
return None: callers must hash bytes.
"""

import os
from pathlib import Path
import re
import stat
import struct


def plain_single_file(value):
    """Read-only lexical path proof; reject links, reparses and ambiguous IDs."""
    path = Path(value)
    if ".." in path.parts or ":" in path.name:
        return None
    path = Path(os.path.abspath(os.fspath(path)))
    rows = []
    for node in reversed((path,) + tuple(path.parents)):
        info = node.lstat()
        attributes = getattr(info, "st_file_attributes", 0)
        if stat.S_ISLNK(info.st_mode) or attributes & 0x400:
            return None
        leaf = node == path
        if (not (stat.S_ISREG(info.st_mode) if leaf else stat.S_ISDIR(info.st_mode))
                or not info.st_dev or not info.st_ino
                or leaf and getattr(info, "st_nlink", None) != 1):
            return None
        rows.append((os.path.normcase(str(node)), info.st_dev, info.st_ino,
                     info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
                     attributes, getattr(info, "st_nlink", None) if leaf else None))
    return tuple(rows)


def reliable_file_token(value):
    """Validate the existing complete FileID/ChangeTime/USN contract."""
    return (isinstance(value, tuple) and len(value) == 10
            and value[0] == "win32-file-usn-v1"
            and isinstance(value[2], str) and re.fullmatch(r"[0-9a-f]{32}", value[2])
            and int(value[2], 16) != 0
            and all(type(value[index]) is int for index in (1, 3, 4, 5, 6, 7, 8, 9))
            and min(value[1], value[4], value[5], value[6], value[9]) > 0
            and value[3] >= 0 and not value[7] & (0x10 | 0x40 | 0x400)
            and value[8] in (2, 3))


_api = None
_FSCTL_READ_FILE_USN_DATA = 0x000900EB


def _record_usn(raw, file_id):
    """Read only the documented ID/last-USN fields of bounded V2/V3 records."""
    if not isinstance(raw, bytes) or len(raw) < 8 or len(file_id) != 16:
        return None
    length, major, minor = struct.unpack_from("<IHH", raw)
    minimum, offset = (60, 24) if major == 2 else (76, 40) if major == 3 else (0, 0)
    if not minimum or minor != 0 or not minimum <= length <= len(raw):
        return None
    recorded_id = raw[8:16] + b"\x00" * 8 if major == 2 else raw[8:24]
    if recorded_id != file_id:
        return None
    usn = struct.unpack_from("<q", raw, offset)[0]
    return (major, usn) if usn > 0 else None


class _WindowsFileAPI:
    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.ctypes, self.wintypes = ctypes, wintypes
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        self.kernel.CreateFileW.restype = wintypes.HANDLE
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel.CloseHandle.restype = wintypes.BOOL
        self.kernel.GetFileType.argtypes = [wintypes.HANDLE]
        self.kernel.GetFileType.restype = wintypes.DWORD
        self.kernel.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                            ctypes.c_void_p, wintypes.DWORD]
        self.kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
        self.kernel.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p,
            wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        self.kernel.DeviceIoControl.restype = wintypes.BOOL
        class Basic(ctypes.Structure):
            _fields_ = [(name, ctypes.c_int64) for name in
                       ("creation", "access", "write", "change")] + [("attributes", wintypes.DWORD)]
        class Standard(ctypes.Structure):
            _fields_ = [("allocation", ctypes.c_int64), ("size", ctypes.c_int64),
                        ("links", wintypes.DWORD), ("delete_pending", ctypes.c_ubyte),
                        ("directory", ctypes.c_ubyte)]
        class Identity(ctypes.Structure):
            _fields_ = [("volume", ctypes.c_uint64), ("file_id", ctypes.c_ubyte * 16)]
        self.Basic, self.Standard, self.Identity = Basic, Standard, Identity
        self.invalid = ctypes.c_void_p(-1).value

    def open_file(self, path):
        # FILE_READ_ATTRIBUTES, FILE_SHARE_READ only, OPEN_EXISTING. No write
        # rights or delete sharing; a concurrent existing writer may make this
        # unavailable, which deliberately falls back to the byte verifier.
        handle = self.kernel.CreateFileW(path, 0x80, 1, None, 3, 0x00200000 | 0x02000000, None)
        return None if handle is None or handle == self.invalid else handle

    def snapshot(self, handle):
        if self.kernel.GetFileType(handle) != 1:  # FILE_TYPE_DISK only.
            return None
        basic, standard, identity = self.Basic(), self.Standard(), self.Identity()
        for kind, value in ((0, basic), (1, standard), (18, identity)):
            if not self.kernel.GetFileInformationByHandleEx(handle, kind, self.ctypes.byref(value),
                                                           self.ctypes.sizeof(value)):
                return None
        # Directory/device/reparse, deleted streams and incomplete identities
        # cannot seed a memo. LastAccessTime is intentionally not part of it.
        file_id = bytes(identity.file_id)
        if (basic.attributes & (0x10 | 0x40 | 0x400) or standard.directory
                or standard.delete_pending or standard.size < 0 or standard.links < 1
                or not identity.volume or not any(file_id)
                or min(basic.creation, basic.write, basic.change) <= 0):
            return None
        return (int(identity.volume), file_id, int(standard.size), int(basic.creation),
                int(basic.change), int(basic.write), int(basic.attributes))

    def usn(self, handle, file_id):
        query = self.ctypes.create_string_buffer(struct.pack("<HH", 2, 3))
        output = self.ctypes.create_string_buffer(4096)
        returned = self.wintypes.DWORD()
        if not self.kernel.DeviceIoControl(handle, _FSCTL_READ_FILE_USN_DATA, query, 4,
                output, len(output), self.ctypes.byref(returned), None):
            return None
        if returned.value > len(output):
            return None
        return _record_usn(output.raw[:returned.value], file_id)

    def close(self, handle):
        return bool(self.kernel.CloseHandle(handle))


def _token_from_api(path, api, *, allow_native=False):
    handle, result = None, None
    try:
        handle = api.open_file(path)
        if handle is None:
            return None
        first = api.snapshot(handle)
        if first is not None:
            usn = api.usn(handle, first[1])
            second = api.snapshot(handle)
            if first == second:
                identity = (first[0], first[1].hex(), *first[2:])
                if usn is not None and api.usn(handle, first[1]) == usn:
                    result = ("win32-file-usn-v1", *identity, *usn)
                elif usn is None and allow_native:
                    result = ("win32-file-native-v1", *identity)
    except Exception:
        result = None
    finally:
        if handle is not None:
            try:
                if not api.close(handle):
                    result = None
            except Exception:
                result = None
    return result


def file_change_token(path, *, allow_native=False):
    """Return a hashable stable Windows token, or None to require full SHA.

    Includes volume/FileID, size, CreationTime/ChangeTime/LastWriteTime and
    attributes. The local-model observer may use that native identity on
    volumes that do not supply a USN; managed paths still require a reliable
    V2/V3 last-USN. No persisted cache or journal creation.
    """
    global _api
    if os.name != "nt":
        return None
    try:
        value = os.fspath(path)
        if not isinstance(value, str) or not value or "\x00" in value:
            return None
        if _api is None:
            _api = _WindowsFileAPI()
        return _token_from_api(os.path.abspath(value), _api, allow_native=allow_native)
    except Exception:
        return None
