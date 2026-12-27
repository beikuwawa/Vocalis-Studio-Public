"""Small, immutable project audio pools (stdlib, Python 3.9).

The existing track/source indexes remain authoritative.  This module only gives
new compact projects content addresses and atomic byte adoption; it never
deletes legacy files or turns a processed file into a generation result.
"""
import hashlib
import os
import re
import stat
import uuid
from pathlib import Path

from .storage import contained_path, object_hash, retry_on_transient_handle, safe_id
from .audio_io import file_hash, remember_written


STORAGE_MODE = "content-addressed-audio-v1"
RAW_MODE = "flat-generated-cache-v1"
LAND_RAW_MODE = "flat-land-source-cache-v1"
AIR_RAW_MODE = "registered-air-source-v1"


def enabled(project):
    from . import project_paths
    reader = getattr(project_paths, "compact_storage", None)
    return bool(reader and reader(project))


def _digest(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("音频资产摘要无效")
    return value


def _unlinked_address(path):
    path = Path(os.path.abspath(str(path)))
    for current in (path,) + tuple(path.parents):
        if current.exists() or current.is_symlink():
            value = current.lstat()
            if current.is_symlink() or getattr(value, "st_file_attributes", 0) & 0x400:
                raise ValueError("音频资产不能使用符号链接或重解析路径")
    return path


def asset_path(project, digest):
    return contained_path(project, _unlinked_address(Path(project).resolve() / "语音" / "音频资产" / (_digest(digest) + ".wav")))


def generated_filename(request, index):
    if type(index) is not int or index < 1:
        raise ValueError("生成条目序号无效")
    return "%s__%s__item_%04d.wav" % (safe_id(request["speaker_id"]), safe_id(request["task_id"]), index)


def land_source_path(project, speaker_id, source_id):
    from .project_paths import processing_path
    return contained_path(project, _unlinked_address(processing_path(project, "cache") / "raw" /
        (safe_id(speaker_id) + "__" + safe_id(source_id) + "__source.wav")))


def generation_identity(request, row):
    """Path-independent frozen inventory identity, including the real raw SHA."""
    return object_hash({"schema": RAW_MODE, **{key: request.get(key) for key in
        ("project_id", "speaker_id", "task_id", "gsv_version")},
        **{key: row.get(key) for key in ("item_id", "index", "text", "sha256")}})


def migrated_generated_path(project, request, path, digest):
    """Exact old-owner file proof, not broad permission to read a raw pool."""
    from .project_paths import AIR_LANGUAGES
    from .project_relocation import relocation_proof
    proof = relocation_proof(project) or {}
    speaker, task = safe_id(request["speaker_id"]), safe_id(request["task_id"])
    prefixes = ("speakers/%s/audio/generated/%s/" % (speaker, task),
        "speakers/%s/tasks/%s/" % (speaker, task),
        "语音/%s/生成原音频/%s/" % (speaker, task)) + tuple(
            "语音/%s/%s/生成原音频/%s/" % (language, speaker, task) for language in AIR_LANGUAGES)
    path = Path(path).resolve()
    for origin in [proof] + proof.get("origins", []):
        for name, row in origin.get("compact_files", {}).items():
            if (any(name.startswith(prefix) for prefix in prefixes)
                    and isinstance(row, dict) and row.get("role") == "generated_archive"
                    and row.get("sha256") == digest
                    and contained_path(project, Path(project) / row["destination"]) == path):
                return True
    return False


def clip_path(project, base_sha, state):
    """Only PCM spans/specification affect the bytes, never slot ID or undo."""
    key = object_hash({"schema": STORAGE_MODE, "base_sha256": _digest(base_sha),
        "segments": state["segments"], "rate": state["rate"],
        "channels": state["channels"], "width": state["width"]})
    from .project_paths import processing_path
    return contained_path(project, _unlinked_address(processing_path(project, "cache") / "clips" / (key + ".wav")))


def regular_file(path):
    """Reject links/reparse ancestors before resolve loses that information."""
    path = _unlinked_address(path)
    if not path.is_file() or not stat.S_ISREG(path.stat().st_mode):
        raise ValueError("音频资产缺失或不是普通文件")
    return path.resolve()


def adopt_asset(project, source, expected_sha, cancelled=None):
    """One physical file per content, without overwriting any existing asset."""
    source = regular_file(source)
    destination = asset_path(project, expected_sha)
    from .audio_export import AudioExportCancelled, _publication_lock
    with _publication_lock(destination):
        if cancelled and cancelled():
            raise AudioExportCancelled("音频资产采用已取消")
        if destination.exists():
            regular_file(destination)
            if file_hash(destination) != expected_sha or file_hash(source) != expected_sha:
                raise ValueError("已存在的音频资产或采用来源摘要不一致，未覆盖")
            return destination
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.parent / (".asset-" + uuid.uuid4().hex + ".tmp")
        try:
            digest = hashlib.sha256()
            with source.open("rb") as original, temporary.open("xb") as output:
                for chunk in iter(lambda: original.read(1024 * 1024), b""):
                    if cancelled and cancelled():
                        raise AudioExportCancelled("音频资产采用已取消")
                    output.write(chunk)
                    digest.update(chunk)
                output.flush()
                os.fsync(output.fileno())
            if digest.hexdigest() != expected_sha:
                raise ValueError("音频资产采用期间来源改变，原记录保留")
            # rename must not replace a concurrent asset publication.
            retry_on_transient_handle(lambda: os.rename(str(temporary), str(destination)))
            remember_written(destination, expected_sha)
            return destination
        finally:
            temporary.unlink(missing_ok=True)


def input_path(project, speaker, path, item):
    """Shared land sources are allowed only via their strict registry validator."""
    mode = item.get("source_storage")
    if mode == AIR_RAW_MODE:
        candidate = contained_path(project, path)
        if item.get("scope") != "air" or candidate != land_source_path(project, speaker, item.get("source_id")):
            raise ValueError("空战导入缓存路径与登记来源不一致")
        return candidate
    if mode is not None and (mode not in (STORAGE_MODE, LAND_RAW_MODE) or not enabled(project)):
        raise ValueError("不支持的音频来源存储标记，未继续处理")
    if item.get("scope") in ("land", "air") and item.get("source_storage") == STORAGE_MODE:
        candidate = contained_path(project, path)
        if candidate != asset_path(project, item.get("sha256")):
            raise ValueError("陆战共享音频资产路径与摘要不一致")
        return candidate
    if item.get("scope") == "land" and item.get("source_storage") == LAND_RAW_MODE:
        candidate = contained_path(project, path)
        if candidate != land_source_path(project, speaker, item.get("source_id")):
            raise ValueError("陆战导入缓存路径与登记来源不一致")
        return candidate
    from .project_paths import owned_generated_path
    return owned_generated_path(project, speaker, path)
