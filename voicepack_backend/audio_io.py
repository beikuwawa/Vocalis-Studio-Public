"""Process-local audio read reuse, invalidated by the existing file change token."""
import copy
import hashlib
import os
import threading
from collections import OrderedDict
from pathlib import Path

from .runtime_file_identity import file_change_token
from .storage import file_hash as _file_hash

_CACHE = OrderedDict()
_LOCK = threading.Lock()
_LIMIT = 128
_BYTE_LIMIT = 64 * 1024 * 1024
_FILE_LIMIT = 16 * 1024 * 1024


def file_token(path):
    path = Path(path)
    if os.name == "nt":
        return file_change_token(path)
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _entry(path, token):
    key = os.path.normcase(os.path.abspath(os.fspath(path)))
    with _LOCK:
        found = _CACHE.get(key)
        if token is not None and found is not None and found["token"] == token:
            _CACHE.move_to_end(key)
            return found
        _CACHE.pop(key, None)
    return None


def _remember(path, token, **values):
    if token is None:
        return
    key = os.path.normcase(os.path.abspath(os.fspath(path)))
    with _LOCK:
        found = _CACHE.get(key)
        if found is None or found["token"] != token:
            found = {"token": token, "values": {}}
        found.update(values)
        _CACHE[key] = found
        _CACHE.move_to_end(key)
        while len(_CACHE) > _LIMIT or sum(len(row.get("bytes", b"")) + sum(
                len(value.get("pcm", b"")) for value in row["values"].values() if isinstance(value, dict))
                for row in _CACHE.values()) > _BYTE_LIMIT:
            _CACHE.popitem(last=False)


def read_bytes(path, *, with_digest=False):
    path = Path(path)
    before = file_token(path)
    saved = _entry(path, before)
    if saved is not None and "bytes" in saved:
        return (saved["bytes"], saved["sha256"]) if with_digest else saved["bytes"]
    data = path.read_bytes()
    after = file_token(path)
    if before is not None and before != after:
        raise ValueError("音频文件在读取过程中改变：" + str(path))
    values = {"sha256": saved["sha256"] if saved is not None and saved.get("sha256")
              else hashlib.sha256(data).hexdigest()}
    if len(data) <= _FILE_LIMIT:
        values["bytes"] = data
    _remember(path, before, **values)
    return (data, values["sha256"]) if with_digest else data


def file_hash(path):
    path = Path(path)
    before = file_token(path)
    saved = _entry(path, before)
    if saved is not None and saved.get("sha256"):
        return saved["sha256"]
    if path.stat().st_size <= _FILE_LIMIT:
        return read_bytes(path, with_digest=True)[1]
    digest = _file_hash(path)
    after = file_token(path)
    if before is not None and before != after:
        raise ValueError("文件在读取过程中改变：" + str(path))
    _remember(path, before, sha256=digest)
    return digest


def cached_value(path, name, compute, *, readonly=False):
    """A readonly consumer must not mutate or expose any part of the cached value."""
    before = file_token(path)
    saved = _entry(path, before)
    if saved is not None and name in saved["values"]:
        return saved["values"][name] if readonly else copy.deepcopy(saved["values"][name])
    result = compute()
    after = file_token(path)
    if before is not None and before != after:
        raise ValueError("音频文件在读取过程中改变：" + str(path))
    if isinstance(result, dict) and len(result.get("pcm", b"")) > _FILE_LIMIT:
        return result
    saved = _entry(path, before)
    values = dict(saved["values"]) if saved is not None else {}
    values[name] = result if readonly else copy.deepcopy(result)
    _remember(path, before, values=values)
    return result


def peek_value(path, name):
    saved = _entry(path, file_token(path))
    return copy.deepcopy(saved["values"].get(name)) if saved is not None else None


def remember_written(path, digest, *, previous_path=None):
    """Only writers of private output call this after the verified stream closes."""
    values = {"sha256": digest}
    if previous_path is not None:
        key = os.path.normcase(os.path.abspath(os.fspath(previous_path)))
        with _LOCK:
            previous = _CACHE.pop(key, None)
        if previous is not None and previous.get("sha256") == digest:
            values.update({key: value for key, value in previous.items() if key != "token"})
    _remember(path, file_token(path), **values)


_NEW_OUTPUT = object()


def copy_verified(source, destination, expected=_NEW_OUTPUT, *, cancelled=None):
    """Hash while copying. Freshly encoded output has no pre-existing digest."""
    before = file_token(source)
    digest = hashlib.sha256()
    with Path(source).open("rb") as incoming, Path(destination).open("wb") as outgoing:
        for chunk in iter(lambda: incoming.read(1024 * 1024), b""):
            if cancelled and cancelled():
                from .audio_processing import ProcessingCancelled
                raise ProcessingCancelled("音频复制已取消")
            digest.update(chunk)
            outgoing.write(chunk)
        outgoing.flush()
        os.fsync(outgoing.fileno())
    actual = digest.hexdigest()
    if expected is not _NEW_OUTPUT and actual != expected:
        raise ValueError("音频复制内容与已核验摘要不一致")
    if before is not None and before != file_token(source):
        raise ValueError("音频来源在复制过程中改变")
    remember_written(destination, actual)
    return actual
