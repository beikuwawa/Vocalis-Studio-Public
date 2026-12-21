"""Process-owned reference snapshots shared by prewarm and queued synthesis."""

import copy
import hashlib
import os
import threading
import uuid
from pathlib import Path

from .project_paths import speaker_path
from .runtime_file_identity import file_change_token
from .runtime_diagnostics import count


class ReferenceSnapshots:
    def __init__(self):
        self._entries = {}
        self._lock = threading.Lock()

    def capture(self, request):
        sources = [request["inputs"]["ref_audio_path"],
                   *request.get("parameters", {}).get("aux_ref_audio_paths", [])]
        captured = []
        for value in sources:
            path = Path(value).resolve()
            stat = path.stat()
            captured.append((str(path), file_change_token(path),
                             (stat.st_size, stat.st_mtime_ns, stat.st_ino, stat.st_ctime_ns)))
        return captured

    def prepare(self, request, captured):
        data = copy.deepcopy(request)
        owner = (str(Path(data["project_path"]).resolve()), data["project_id"], data["speaker_id"])
        snapshots = []
        # Prewarm and a click during prewarm share the same in-flight copy.
        with self._lock:
            for source, token, captured_stat in captured:
                path = Path(source)
                before = path.stat()
                if tuple(captured_stat) != (before.st_size, before.st_mtime_ns, before.st_ino, before.st_ctime_ns):
                    raise ValueError("参考音频在提交后发生变化，请重新选择或重试：" + source)
                if token is not None and file_change_token(path) != token:
                    raise ValueError("参考音频在提交后发生变化，请重新选择或重试：" + source)
                key = (*owner, source)
                cached = self._entries.get(key)
                if (token is not None and cached and cached["source_token"] == token
                        and cached["snapshot_token"] is not None
                        and file_change_token(cached["path"]) == cached["snapshot_token"]):
                    snapshots.append(cached)
                    continue
                if not path.is_file() or not 0 < before.st_size <= 64 * 1024 * 1024:
                    raise ValueError("参考音频为空、不存在或超过64MB：" + source)
                directory = speaker_path(Path(owner[0]), owner[2], "tasks") / "reference_inputs" / uuid.uuid4().hex
                directory.mkdir(parents=True)
                target = directory / ("reference" + path.suffix.lower())
                digest = hashlib.sha256()
                with path.open("rb") as reader, target.open("xb") as writer:
                    while chunk := reader.read(1024 * 1024):
                        writer.write(chunk)
                        digest.update(chunk)
                    writer.flush()
                    os.fsync(writer.fileno())
                after = path.stat()
                if (before.st_size, before.st_mtime_ns, before.st_ino, before.st_ctime_ns) != (
                        after.st_size, after.st_mtime_ns, after.st_ino, after.st_ctime_ns) or (
                        token is not None and file_change_token(path) != token):
                    raise ValueError("复制时参考音频发生变化，请重新选择或重试：" + source)
                entry = dict(path=str(target), source_path=source, sha256=digest.hexdigest(),
                             source_token=token, snapshot_token=file_change_token(target))
                self._entries[key] = entry
                snapshots.append(entry)
        inputs = data["inputs"]
        inputs.setdefault("source_ref_audio_path", snapshots[0]["source_path"])
        inputs["ref_audio_path"] = snapshots[0]["path"]
        inputs["ref_audio_sha256"] = snapshots[0]["sha256"]
        inputs.setdefault("source_aux_ref_audio_paths", [row["source_path"] for row in snapshots[1:]])
        inputs["aux_ref_audio_hashes"] = [
            {key: row[key] for key in ("path", "source_path", "sha256")} for row in snapshots[1:]]
        data["parameters"]["aux_ref_audio_paths"] = [row["path"] for row in snapshots[1:]]
        return data


class VerifiedReferences:
    """Worker-local results; request JSON cannot seed this memo."""
    def __init__(self):
        self._entries = {}

    def read(self, path, expected_sha256, loader, *, kind="audio"):
        path = str(Path(path).resolve())
        token = file_change_token(path)
        key = (path, kind)
        entry = self._entries.get(key)
        if token is not None and entry and entry[0] == token:
            count("reference.validation_cache_hit")
            result = copy.deepcopy(entry[1])
        else:
            count("reference.validation_cache_miss")
            result = loader()
            if token is not None and file_change_token(path) == token:
                self._entries[key] = (token, copy.deepcopy(result))
        if expected_sha256 and result["sha256"] != expected_sha256:
            raise ValueError("参考音频 SHA-256 与任务快照不一致：" + path)
        return result
