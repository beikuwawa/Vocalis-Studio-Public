"""Project-owned AimerWT metadata/media and explicit local distribution.

Call file-I/O methods from the existing application worker.  This module never
loads a model, changes audio levels, reads global personal defaults, recursively
collects a project, or writes to the independent AimerWT application.
"""
import base64
import copy
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import time
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from .annotations import _lock
from .project_access import ProjectBusyError, _FileLease, project_write_scope
from .project_paths import project_identity, project_record, read_project_descriptor
from .storage import read_json, utc_now, write_json

SCHEMA_VERSION = 1
MAX_MEDIA_BYTES = 64 * 1024 * 1024
MAX_IMAGE_BYTES = 16 * 1024 * 1024
INFO_FIELDS = ("title", "author", "version", "date", "note", "full_desc", "version_note",
               "link_bilibili", "link_qq_group", "link_wtlive", "link_liker",
               "link_feedback", "link_video", "tags", "language",
               "preview_use_random_bank", "preview_audio_files", "related_voicepacks")
LINK_FIELDS = tuple(key for key in INFO_FIELDS if key.startswith("link_"))
HTTP_LINK_FIELDS = ("link_bilibili", "link_wtlive", "link_liker")


class AuthorAdaptationError(ValueError):
    pass


class AuthorAdaptationConflict(AuthorAdaptationError):
    pass


class AuthorAdaptationCancelled(AuthorAdaptationError):
    pass


def _stopped(cancelled):
    return bool(cancelled and (cancelled() if callable(cancelled) else cancelled.is_set()))


def _cancel(cancelled):
    if _stopped(cancelled):
        raise AuthorAdaptationCancelled("作者适配已取消；原作品与已有成品保留。")


def _text(value, label, limit=20000):
    if not isinstance(value, str) or "\x00" in value or len(value) > limit:
        raise AuthorAdaptationError(label + "格式无效或过长。")
    return value


def _identifier(value=None):
    value = str(value or uuid.uuid4().hex)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value):
        raise AuthorAdaptationError("作品或媒体的稳定 ID 无效。")
    return value


def _plan_digest(plan):
    """Identity of the small frozen manifest, never a scan of package bytes."""
    return hashlib.sha256(json.dumps(plan, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def _link(value, label):
    value = _text(value, label, 4096).strip()
    if value:
        try:
            parts = urlsplit(value)
            hostname = parts.hostname
            # Parsing may otherwise silently discard controls or accept an
            # invalid port. This is syntax validation only, never a lookup.
            port = parts.port
        except ValueError as exc:
            raise AuthorAdaptationError(label + "应为包含主机名的 http/https 网址。") from exc
        if (parts.scheme.lower() not in ("http", "https") or not hostname
                or re.search(r"[\s\x00-\x1f\x7f]", value) or "\\" in parts.netloc):
            raise AuthorAdaptationError(label + "应为包含主机名的 http/https 网址。")
    return value


def validate_link_field(key, value):
    """Shared UI/store rule; contact text is data, not an executable URL."""
    if key not in LINK_FIELDS:
        raise AuthorAdaptationError("未知的作品链接字段。")
    if key in HTTP_LINK_FIELDS:
        return _link(value, key)
    return _text(value, key, 4096)


def _relative(value):
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise AuthorAdaptationError("分发相对路径无效。")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise AuthorAdaptationError("分发路径不能越出作品目录。")
    for part in path.parts:
        if (re.search(r'[<>:"|?*\x00-\x1f]', part) or part.endswith((" ", ".")) or
                re.match(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", part, re.I)):
            raise AuthorAdaptationError("分发路径包含 Windows 非法名称。")
    if str(path) != value:
        raise AuthorAdaptationError("分发路径必须使用规范相对路径。")
    return value


def _inside(root, relative):
    raw = Path(root) / _relative(relative)
    _no_links(raw)
    path = raw.resolve()
    try:
        path.relative_to(Path(root).resolve())
    except ValueError as exc:
        raise AuthorAdaptationError("作品资源越出受管理目录。") from exc
    return path


def _no_links(path):
    path = Path(path)
    for part in (path,) + tuple(path.parents):
        try:
            state = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(state.st_mode) or getattr(state, "st_file_attributes", 0) & 0x400:
            raise AuthorAdaptationError("作品素材及分发路径不能经过链接或重解析点。")


def _present(path):
    try:
        Path(path).lstat()
    except FileNotFoundError:
        return False
    return True


def _source_path(value):
    path = Path(value)
    if not path.is_absolute():
        raise AuthorAdaptationError("素材路径须为明确的绝对路径。")
    _no_links(path)
    return path.resolve()


def _parent_anchor(path):
    parent = Path(path).parent
    while True:
        try:
            state = parent.lstat()
        except FileNotFoundError:
            if parent == parent.parent:
                raise AuthorAdaptationError("分发目标磁盘不可用。")
            parent = parent.parent
            continue
        _no_links(parent)
        if not stat.S_ISDIR(state.st_mode):
            raise AuthorAdaptationError("分发目标的父位置不是目录。")
        return {"path": str(parent), "device": state.st_dev, "inode": state.st_ino}


def _verify_parent_anchor(anchor, output):
    _no_links(output)
    state = Path(anchor["path"]).lstat()
    if (not stat.S_ISDIR(state.st_mode) or (state.st_dev, state.st_ino) != (anchor["device"], anchor["inode"])):
        raise AuthorAdaptationConflict("分发父目录在检查后改变，请重新选择目标；未发布。")


def _sample_rows(raw, used):
    if not isinstance(raw, list) or len(raw) > 3:
        raise AuthorAdaptationError("每个作品最多保存 3 个样音。")
    rows = []
    for item in raw:
        if not isinstance(item, dict):
            raise AuthorAdaptationError("样音记录必须是对象。")
        identifier = _identifier(item.get("id"))
        if identifier in used:
            raise AuthorAdaptationError("媒体 ID 重复，未保存作品。")
        used.add(identifier)
        row = {"id": identifier,
               "display_name": _text(item.get("display_name", ""), "样音名称", 200),
               "source_name": _text(item.get("source_name", ""), "样音文件名", 500),
               "source_file": _text(item.get("source_file", ""), "样音相对路径", 1000),
               "ext": _text(item.get("ext", ""), "样音格式", 10)}
        rows.append(row)
    return rows


def validate_info(info):
    """Pure validation/normalization. Stable row IDs are preserved, never numbered."""
    if not isinstance(info, dict):
        raise AuthorAdaptationError("作品信息必须是对象。")
    result = {}
    for key in ("title", "author", "version", "date", "note", "full_desc"):
        result[key] = _text(info.get(key, ""), key)
    if not result["title"].strip():
        raise AuthorAdaptationError("请填写作品名称。")
    result["version"] = result["version"] or "1.0"
    for key in LINK_FIELDS:
        result[key] = validate_link_field(key, info.get(key, ""))
    for key in ("tags", "language"):
        values = info.get(key, [])
        if not isinstance(values, list) or (key == "language" and len(values) > 3):
            raise AuthorAdaptationError("作品标签或语言数量无效。")
        result[key] = [_text(value, key, 100) for value in values]
    notes = info.get("version_note", [])
    if not isinstance(notes, list) or len(notes) > 100:
        raise AuthorAdaptationError("版本说明格式无效。")
    result["version_note"] = []
    for row in notes:
        if not isinstance(row, dict):
            raise AuthorAdaptationError("版本说明必须是对象。")
        result["version_note"].append({"version": _text(row.get("version", ""), "版本", 100),
                                        "note": _text(row.get("note", ""), "版本说明")})
    random = info.get("preview_use_random_bank", True)
    if not isinstance(random, bool):
        raise AuthorAdaptationError("随机试听开关必须是布尔值。")
    result["preview_use_random_bank"] = random
    used = set()
    result["preview_audio_files"] = _sample_rows(info.get("preview_audio_files", []), used)
    related = info.get("related_voicepacks", [])
    if not isinstance(related, list) or len(related) > 2:
        raise AuthorAdaptationError("最多保存 2 个关联作品。")
    result["related_voicepacks"] = []
    related_ids = set()
    for row in related:
        if not isinstance(row, dict):
            raise AuthorAdaptationError("关联作品必须是对象。")
        identifier = _identifier(row.get("id"))
        if identifier in related_ids:
            raise AuthorAdaptationError("关联作品 ID 重复。")
        related_ids.add(identifier)
        avatar_id = identifier + "-avatar"
        if avatar_id in used:
            raise AuthorAdaptationError("关联头像与样音的媒体 ID 冲突，未保存作品。")
        used.add(avatar_id)
        description = _text(row.get("description", ""), "关联作品说明", 50)
        result["related_voicepacks"].append({"id": identifier,
            "name": _text(row.get("name", ""), "关联作品名称", 200),
            "description": description, "link": _link(row.get("link", ""), "关联作品链接"),
            "avatar_file": _text(row.get("avatar_file", ""), "关联作品头像", 1000),
            "preview_audio_files": _sample_rows(row.get("preview_audio_files", []), used)})
    return result


def _identity(path, cancelled=None):
    path = Path(path)
    _no_links(path)
    try:
        state = path.lstat()
    except FileNotFoundError:
        return {"exists": False}
    if not stat.S_ISREG(state.st_mode):
        raise AuthorAdaptationError("应为普通文件：" + str(path))
    digest, count = hashlib.sha256(), 0
    with path.open("rb") as source:
        before = os.fstat(source.fileno())
        while True:
            _cancel(cancelled)
            chunk = source.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            count += len(chunk)
        after = os.fstat(source.fileno())
    stamp = lambda st: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
    if stamp(before) != stamp(after) or stamp(after) != stamp(path.stat()):
        raise AuthorAdaptationError("校验期间文件改变，请重新检查。")
    return {"exists": True, "size": count, "sha256": digest.hexdigest()}


def _copy(source, target, *, cancelled=None, expected=None, limit=None):
    """Copy one explicit input, checking the bytes actually written, never a tree."""
    source, target = Path(source), Path(target)
    if source.is_symlink() or not source.is_file():
        raise AuthorAdaptationError("素材缺失或不是普通文件：" + str(source))
    before = source.stat()
    if limit is not None and before.st_size > limit:
        raise AuthorAdaptationError("素材超出允许大小。")
    target.parent.mkdir(parents=True, exist_ok=True)
    digest, count = hashlib.sha256(), 0
    with source.open("rb") as src, target.open("xb") as dst:
        opened = os.fstat(src.fileno())
        while True:
            _cancel(cancelled)
            chunk = src.read(1024 * 1024)
            if not chunk:
                break
            count += len(chunk)
            if limit is not None and count > limit:
                raise AuthorAdaptationError("复制期间素材超出允许大小。")
            digest.update(chunk)
            dst.write(chunk)
        dst.flush()
        os.fsync(dst.fileno())
        after = os.fstat(src.fileno())
    stamp = lambda st: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
    if stamp(before) != stamp(opened) or stamp(opened) != stamp(after) or stamp(after) != stamp(source.stat()):
        raise AuthorAdaptationError("复制期间素材发生变化，未提交作品。")
    result = {"size": count, "sha256": digest.hexdigest()}
    if expected and any(result[key] != expected[key] for key in ("size", "sha256")):
        raise AuthorAdaptationError("素材内容与冻结清单不一致，未发布。")
    return result


def _image(path, thumbnail=False, normalize_to=None):
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QImageReader
    path = Path(path)
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise AuthorAdaptationError("图片超过 16 MB。")
    reader = QImageReader(str(path))
    kind = bytes(reader.format()).decode("ascii", "replace").lower()
    if kind not in ("png", "jpeg", "jpg", "webp", "bmp", "gif"):
        raise AuthorAdaptationError("封面或头像须为可完整解码的 PNG/JPG/WebP/BMP/GIF。")
    size = reader.size()
    if size.width() < 1 or size.height() < 1 or size.width() * size.height() > 32000000:
        raise AuthorAdaptationError("图片尺寸无效或超过 3200 万像素。")
    first = reader.read()
    if first.isNull():
        raise AuthorAdaptationError("图片无法完整解码：" + reader.errorString())
    while reader.jumpToNextImage():
        if reader.read().isNull():
            raise AuthorAdaptationError("动态图像后续帧无法完整解码。")
    result = {"format": "jpg" if kind == "jpeg" else kind,
              "width": first.width(), "height": first.height()}
    if normalize_to is not None:
        if not first.save(str(normalize_to), "PNG"):
            raise AuthorAdaptationError("无法保存已完整解码的 PNG 图片副本。")
        result["format"] = "png"
    if thumbnail:
        from PySide6.QtCore import Qt
        image = first.scaled(600, 400, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        if not image.save(buffer, "PNG"):
            raise AuthorAdaptationError("无法生成本地封面预览。")
        result["data_url"] = "data:image/png;base64," + base64.b64encode(bytes(buffer.data())).decode("ascii")
    return result


def _audio(path, directory, ffmpeg_path, cancelled):
    from .audio_edits import audio_info
    from .reference_audio import _pcm_frames
    path = Path(path)
    if path.suffix.lower() not in (".mp3", ".wav"):
        raise AuthorAdaptationError("样音只支持真实 MP3/WAV 文件。")
    checked = _pcm_frames(path, cancelled) if path.suffix.lower() == ".wav" else None
    if checked is not None:
        info = audio_info(path)
        return {"duration_seconds": info["duration"], "sample_rate": info["rate"], "channels": info["channels"]}
    from .audio_processing import _run
    from .tool_paths import get_tool_paths
    ffmpeg = Path(ffmpeg_path) if ffmpeg_path else get_tool_paths().export_ffmpeg
    if not ffmpeg.is_file():
        raise AuthorAdaptationError("完整解码样音需要现有 FFmpeg，未自动下载或切换环境。")
    started = time.monotonic()
    expired = lambda: _stopped(cancelled) or time.monotonic() - started > 60
    target = Path(directory) / (uuid.uuid4().hex + ".decode.wav")
    try:
        _run(ffmpeg, ["-v", "error", "-xerror", "-i", str(path), "-map", "0:a:0", "-vn",
                       "-c:a", "pcm_s16le", str(target)], directory, "decode-" + uuid.uuid4().hex, expired)
    except ValueError as exc:
        _cancel(cancelled)
        if time.monotonic() - started > 60:
            raise AuthorAdaptationError("样音完整解码超过 60 秒，已停止；原资料未修改。") from exc
        raise
    if _pcm_frames(target, cancelled) is None:
        raise AuthorAdaptationError("样音不能完整解码为 PCM。")
    info = audio_info(target)
    target.unlink()
    return {"duration_seconds": info["duration"], "sample_rate": info["rate"], "channels": info["channels"]}


class AuthorAdaptationStore:
    validate_info = staticmethod(validate_info)

    def __init__(self, project_path, *, ffmpeg_path=None):
        self.project = Path(project_path).resolve()
        self.project_id = project_identity(self.project, read_project_descriptor(self.project))
        self.path = project_record(self.project, "author_work.json")
        self.ffmpeg_path = ffmpeg_path

    @contextmanager
    def _transaction(self):
        # Project migration lease -> in-process lock -> named cross-process CAS.
        # No public method is called while this non-reentrant file lease is held.
        with project_write_scope(self.project):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            local = _lock(self.path)
            if not local.acquire(blocking=False):
                raise ProjectBusyError("作品信息正在保存，请稍后重试。")
            try:
                with _FileLease(self.path.parent, True, lock_name=".author-adaptation.lock"):
                    yield
            finally:
                local.release()

    def _read(self):
        if not _present(self.path):
            return None
        data = read_json(self.path)
        if (not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION or
                data.get("project_id") != self.project_id or type(data.get("revision")) is not int or
                data["revision"] < 0 or not isinstance(data.get("media"), dict)):
            raise AuthorAdaptationError("项目作品记录损坏或归属不符，未覆盖原文件。")
        if not isinstance(data.get("work_id"), str) or not data["work_id"]:
            raise AuthorAdaptationError("作品稳定 ID 缺失，未覆盖原记录。")
        _identifier(data["work_id"])
        validate_info(data.get("info"))
        return data

    def _ensure(self):
        data = self._read()
        if data is None:
            descriptor = read_project_descriptor(self.project)
            info = validate_info({"title": str(descriptor.get("name") or "未命名作品")})
            data = {"schema_version": 1, "project_id": self.project_id, "work_id": uuid.uuid4().hex,
                    "revision": 0, "info": info, "draft": None, "media": {}, "cover_asset_id": "",
                    "distributions": [], "created_at": utc_now(), "updated_at": utc_now()}
            write_json(self.path, data)
        return data

    def _asset(self, doc, identifier, *, verify=True, cancelled=None):
        item = doc["media"].get(identifier)
        if not isinstance(item, dict):
            raise AuthorAdaptationError("作品媒体缺失，请明确选择素材后保存。")
        root = self.path.parent / "author_media" / doc["work_id"]
        path = _inside(self.project, item["path"])
        try:
            path.relative_to(root.resolve())
        except ValueError as exc:
            raise AuthorAdaptationError("作品媒体路径不属于本作品。") from exc
        if path.is_symlink() or not path.is_file():
            raise AuthorAdaptationError("已保存的作品媒体丢失或不是普通文件。")
        if verify and _identity(path, cancelled) != dict(exists=True, size=item["size"], sha256=item["sha256"]):
            raise AuthorAdaptationError("已保存的作品媒体已被外部修改。")
        return path

    def _preview(self, doc, *, info=None, media_inputs=None):
        inputs = media_inputs or {}
        info = info or doc["info"]
        result = {"cover_data_url": "", "related_avatar_data_urls": {}, "audio_paths": {}}
        cover = None if inputs.get("clear_cover") else inputs.get("cover")
        if not inputs.get("clear_cover") and cover is None and doc.get("cover_asset_id"):
            cover = self._asset(doc, doc["cover_asset_id"])
        if cover:
            result["cover_data_url"] = _image(_source_path(cover), True)["data_url"]
        for row in info["preview_audio_files"]:
            source = inputs.get("preview_audio_files", {}).get(row["id"])
            if source or row["id"] in doc["media"]:
                result["audio_paths"][row["id"]] = str(_source_path(source) if source else self._asset(doc, row["id"]))
        for row in info["related_voicepacks"]:
            incoming = inputs.get("related_voicepacks", {}).get(row["id"], {})
            avatar_id = row["id"] + "-avatar"
            avatar = None if incoming.get("clear_avatar") else incoming.get("avatar")
            if not incoming.get("clear_avatar") and avatar is None and avatar_id in doc["media"]:
                avatar = self._asset(doc, avatar_id)
            if avatar:
                result["related_avatar_data_urls"][row["id"]] = _image(_source_path(avatar), True)["data_url"]
            for sample in row["preview_audio_files"]:
                source = incoming.get("preview_audio_files", {}).get(sample["id"])
                if source or sample["id"] in doc["media"]:
                    result["audio_paths"][sample["id"]] = str(_source_path(source) if source else self._asset(doc, sample["id"]))
        return result

    def _result(self, doc, for_preview=True):
        result = copy.deepcopy(doc)
        # One lightweight suggestion from the existing project authority; it
        # does not create/move output directories or change export settings.
        from .export_settings import ExportSettingsStore, resolve_export_root
        settings, _revision = ExportSettingsStore(self.project).load()
        result["suggested_output_directory"] = str(resolve_export_root(self.project, settings) / "作者分发")
        if for_preview:
            draft = doc.get("draft")
            if draft:
                try:
                    result["preview"] = self._preview(doc, info=draft["info"], media_inputs=draft.get("media_inputs", {}))
                except (OSError, ValueError) as exc:
                    result["preview"] = {"cover_data_url": "", "related_avatar_data_urls": {}, "audio_paths": {}}
                    result["preview_error"] = "草稿素材暂时不可读，请重新选择；草稿和已保存作品保留：" + str(exc)
            else:
                result["preview"] = self._preview(doc)
        return result

    def load(self, for_preview=True):
        with self._transaction():
            return self._result(self._ensure(), for_preview)

    def preview(self, info, media_inputs=None):
        normalized = validate_info(info)
        inputs = self._draft_inputs(normalized, media_inputs)
        with self._transaction():
            doc = self._ensure()
            return {"info": normalized, "preview": self._preview(doc, info=normalized, media_inputs=inputs)}

    def check(self, info=None, media_inputs=None, cancelled=None):
        """Validate only the explicit form/media selections, without saving them."""
        with self._transaction():
            doc = self._ensure()
            normalized = validate_info(info if info is not None else doc["info"])
            inputs = self._draft_inputs(normalized, media_inputs)
            _cancel(cancelled)
            expected_audio = [(row, inputs.get("preview_audio_files", {}))
                              for row in normalized["preview_audio_files"]]
            for row in normalized["related_voicepacks"]:
                supplied = inputs.get("related_voicepacks", {}).get(row["id"], {}).get("preview_audio_files", {})
                expected_audio.extend((sample, supplied) for sample in row["preview_audio_files"])
            for row, supplied in expected_audio:
                if not supplied.get(row["id"]):
                    self._asset(doc, row["id"])
            with tempfile.TemporaryDirectory(prefix=".author-check-", dir=str(self.path.parent)) as directory:
                selections = list(inputs.get("preview_audio_files", {}).values())
                for row in inputs.get("related_voicepacks", {}).values():
                    selections.extend(row.get("preview_audio_files", {}).values())
                    if row.get("avatar"):
                        _image(_source_path(row["avatar"]))
                if inputs.get("cover"):
                    _image(_source_path(inputs["cover"]))
                for source in selections:
                    _cancel(cancelled)
                    source = _source_path(source)
                    snapshot = Path(directory) / (uuid.uuid4().hex + source.suffix.lower())
                    _copy(source, snapshot, cancelled=cancelled, limit=MAX_MEDIA_BYTES)
                    _audio(snapshot, directory, self.ffmpeg_path, cancelled)
            return {"valid": True, "info": normalized,
                    "preview": self._preview(doc, info=normalized, media_inputs=inputs)}

    @staticmethod
    def _draft_inputs(info, media_inputs):
        if not isinstance(media_inputs or {}, dict):
            raise AuthorAdaptationError("草稿素材选择必须是对象。")
        values, result = media_inputs or {}, {}
        for flag in ("clear_cover",):
            if flag in values:
                if not isinstance(values[flag], bool):
                    raise AuthorAdaptationError("清除封面开关无效。")
                result[flag] = values[flag]
        if values.get("cover"):
            result["cover"] = str(_source_path(values["cover"]))
        def samples(raw, rows):
            if not isinstance(raw or {}, dict):
                raise AuthorAdaptationError("草稿样音选择必须是对象。")
            allowed = {row["id"] for row in rows}
            if set(raw or {}) - allowed:
                raise AuthorAdaptationError("草稿包含不属于当前作品的样音选择。")
            return {key: str(_source_path(value)) for key, value in (raw or {}).items() if value}
        result["preview_audio_files"] = samples(values.get("preview_audio_files"), info["preview_audio_files"])
        incoming = values.get("related_voicepacks", {})
        if not isinstance(incoming, dict) or set(incoming) - {row["id"] for row in info["related_voicepacks"]}:
            raise AuthorAdaptationError("草稿关联素材选择无效。")
        result["related_voicepacks"] = {}
        for row in info["related_voicepacks"]:
            raw = incoming.get(row["id"], {})
            if not isinstance(raw, dict):
                raise AuthorAdaptationError("草稿关联素材必须是对象。")
            target = {"preview_audio_files": samples(raw.get("preview_audio_files"), row["preview_audio_files"])}
            if "clear_avatar" in raw:
                if not isinstance(raw["clear_avatar"], bool):
                    raise AuthorAdaptationError("清除头像开关无效。")
                target["clear_avatar"] = raw["clear_avatar"]
            if raw.get("avatar"):
                target["avatar"] = str(_source_path(raw["avatar"]))
            result["related_voicepacks"][row["id"]] = target
        return result

    def save_draft(self, info, expected_revision, media_inputs=None, cancelled=None):
        normalized = validate_info(info)
        inputs = self._draft_inputs(normalized, media_inputs)
        with self._transaction():
            doc = self._ensure()
            self._cas(doc, expected_revision)
            _cancel(cancelled)
            doc["draft"] = {"info": normalized, "media_inputs": inputs, "updated_at": utc_now()}
            doc["revision"] += 1
            doc["updated_at"] = utc_now()
            result = self._result(doc)
            write_json(self.path, doc)
            return result

    def clear_draft(self, expected_revision, cancelled=None):
        with self._transaction():
            doc = self._ensure()
            self._cas(doc, expected_revision)
            _cancel(cancelled)
            doc["draft"] = None
            doc["revision"] += 1
            doc["updated_at"] = utc_now()
            result = self._result(doc)
            write_json(self.path, doc)
            return result

    discard_draft = clear_draft

    @staticmethod
    def _cas(doc, expected_revision):
        if type(expected_revision) is not int or doc["revision"] != expected_revision:
            raise AuthorAdaptationConflict("作品已在另一窗口更新，请刷新后再保存；当前草稿保留。")

    def save(self, info, media_inputs=None, expected_revision=None, cancelled=None):
        normalized = validate_info(info)
        inputs = self._draft_inputs(normalized, media_inputs)
        with self._transaction():
            old = self._ensure()
            self._cas(old, expected_revision)
            doc = copy.deepcopy(old)
            reserved = {row["id"] for row in normalized["preview_audio_files"]}
            for row in normalized["related_voicepacks"]:
                reserved.add(row["id"] + "-avatar")
                reserved.update(sample["id"] for sample in row["preview_audio_files"])
            if doc.get("cover_asset_id") in reserved:
                raise AuthorAdaptationError("封面与其他媒体的稳定 ID 冲突，未保存作品。")
            _cancel(cancelled)
            root = self.path.parent / "author_media" / doc["work_id"]
            root.mkdir(parents=True, exist_ok=True)
            stage = Path(tempfile.mkdtemp(prefix=".save-", dir=str(root)))
            new_files = []
            try:
                def media(identifier, source, kind, previous=True):
                    if source is None:
                        if previous and identifier in doc["media"]:
                            self._asset(doc, identifier)
                            return doc["media"][identifier]
                        return None
                    path = _source_path(source)
                    suffix = path.suffix.lower()
                    revision = uuid.uuid4().hex
                    temp = stage / (revision + suffix)
                    meta = _copy(path, temp, cancelled=cancelled,
                                 limit=MAX_MEDIA_BYTES if kind == "audio" else MAX_IMAGE_BYTES)
                    if kind == "audio":
                        meta.update(_audio(temp, stage, self.ffmpeg_path, cancelled))
                        ext = suffix.lstrip(".")
                    else:
                        normalized_image = stage / (revision + ".normalized.png")
                        checked = _image(temp, normalize_to=normalized_image)
                        meta["source_sha256"] = meta["sha256"]
                        temp.unlink()
                        temp = normalized_image
                        meta.update({key: value for key, value in _identity(temp).items() if key != "exists"})
                        meta.update(checked)
                        ext = checked["format"]
                    final = root / identifier / (revision + "." + ext)
                    final.parent.mkdir(parents=True, exist_ok=True)
                    _cancel(cancelled)
                    os.rename(temp, final)
                    new_files.append(final)
                    meta.update({"path": final.relative_to(self.project).as_posix(), "kind": kind,
                        "source_name": path.name, "source_file": "media/%s/%s.%s" % (identifier, revision, ext),
                        "ext": ext})
                    doc["media"][identifier] = meta
                    return meta

                if inputs.get("clear_cover"):
                    doc["cover_asset_id"] = ""
                elif inputs.get("cover") is not None:
                    identifier = doc.get("cover_asset_id") or uuid.uuid4().hex
                    if identifier in reserved:
                        raise AuthorAdaptationError("封面与其他媒体的稳定 ID 冲突，请重新保存。")
                    media(identifier, inputs["cover"], "image")
                    doc["cover_asset_id"] = identifier
                elif doc.get("cover_asset_id"):
                    self._asset(doc, doc["cover_asset_id"])

                def samples(rows, supplied):
                    for row in rows:
                        asset = media(row["id"], supplied.get(row["id"]), "audio")
                        if asset is None:
                            raise AuthorAdaptationError("样音尚未选择有效素材：" + row["display_name"])
                        row.update({key: asset[key] for key in ("source_file", "source_name", "ext")})

                samples(normalized["preview_audio_files"], inputs.get("preview_audio_files", {}))
                for row in normalized["related_voicepacks"]:
                    incoming = inputs.get("related_voicepacks", {}).get(row["id"], {})
                    if incoming.get("clear_avatar"):
                        row["avatar_file"] = ""
                        doc["media"].pop(row["id"] + "-avatar", None)
                    else:
                        avatar = media(row["id"] + "-avatar", incoming.get("avatar"), "image")
                        row["avatar_file"] = avatar["source_file"] if avatar else ""
                    samples(row["preview_audio_files"], incoming.get("preview_audio_files", {}))
                _cancel(cancelled)
                doc.update(info=normalized, draft=None, revision=old["revision"] + 1, updated_at=utc_now())
                # Generate the returned preview before the authority commit. A
                # decode failure cannot turn a reported save failure into success.
                result = self._result(doc)
                write_json(self.path, doc)
                new_files.clear()
                return result
            finally:
                for path in new_files:
                    path.unlink(missing_ok=True)
                shutil.rmtree(stage, ignore_errors=True)

    def _entries(self, doc, info_bank=False, cover_bank=False, cancelled=None):
        public = {key: copy.deepcopy(doc["info"][key]) for key in INFO_FIELDS}
        active = set()
        for sample in public["preview_audio_files"]:
            active.add(sample.pop("id"))
        for related in public["related_voicepacks"]:
            identifier = related.pop("id")
            if related.get("avatar_file"):
                active.add(identifier + "-avatar")
            for sample in related["preview_audio_files"]:
                active.add(sample.pop("id"))
        entries = []
        for identifier in sorted(active):
            _cancel(cancelled)
            item = doc["media"][identifier]
            path = self._asset(doc, identifier, cancelled=cancelled)
            entries.append({"path": str(path), "relative_path": item["source_file"],
                            "size": item["size"], "sha256": item["sha256"], "kind": item["kind"]})
        if doc.get("cover_asset_id"):
            item = doc["media"][doc["cover_asset_id"]]
            path = self._asset(doc, doc["cover_asset_id"], cancelled=cancelled)
            if cover_bank and item["format"] != "png":
                raise AuthorAdaptationError("cover.bank 只允许真实 PNG；请先明确选择 PNG 封面。")
            entries.append({"path": str(path), "relative_path": "cover.bank" if cover_bank else "cover." + item["ext"],
                            "size": item["size"], "sha256": item["sha256"], "kind": "image"})
        payload = (json.dumps(public, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        entries.append({"relative_path": "info.bank" if info_bank else "info.json", "kind": "info",
                        "text": payload.decode("utf-8"), "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()})
        return entries

    def plan_distribution(self, bank_files, output_path, mode="full", info_bank=False, cover_bank=False,
                          cancelled=None):
        if mode not in ("full", "split") or not isinstance(bank_files, list) or not bank_files:
            raise AuthorAdaptationError("请选择明确的真实游戏 bank 清单和完整/分离模式。")
        if not isinstance(info_bank, bool) or not isinstance(cover_bank, bool):
            raise AuthorAdaptationError("资料与封面兼容别名开关必须是布尔值。")
        with self._transaction():
            doc = self._ensure()
            if doc.get("draft"):
                raise AuthorAdaptationConflict("当前作品仍有未提交草稿，请先保存作品或放弃草稿再检查分发。")
            entries = self._entries(doc, info_bank, cover_bank, cancelled)
            for row in bank_files:
                _cancel(cancelled)
                if not isinstance(row, dict):
                    raise AuthorAdaptationError("bank 清单条目必须包含 path 与 relative_path。")
                source = _source_path(row.get("path", ""))
                relative = _relative(row.get("relative_path", source.name))
                if source.suffix.lower() != ".bank" or PurePosixPath(relative).suffix.lower() != ".bank":
                    raise AuthorAdaptationError("游戏声音清单仅允许真实 .bank；其他文件不会自动收集。")
                identity = _identity(source, cancelled)
                if not identity["exists"]:
                    raise AuthorAdaptationError("游戏 bank 不存在。")
                with source.open("rb") as handle:
                    header = handle.read(12)
                if header[:4] != b"RIFF" or header[8:12] != b"FEV ":
                    raise AuthorAdaptationError("不是可识别的真实 FMOD bank（拒绝 ZIP/JSON/PNG 别名）：" + source.name)
                entries.append({"path": str(source), "relative_path": relative,
                                "size": identity["size"], "sha256": identity["sha256"], "kind": "bank"})
            names = [row["relative_path"].casefold() for row in entries]
            if len(set(names)) != len(names):
                raise AuthorAdaptationError("分发清单出现重名或大小写冲突。")
            output = Path(output_path).expanduser()
            if not output.is_absolute():
                raise AuthorAdaptationError("请选择明确的分发目标，不能依赖当前工作目录。")
            _no_links(output)
            output = output.resolve()
            if output == self.project or output in self.project.parents:
                raise AuthorAdaptationError("不能覆盖项目根目录或其父目录。")
            for entry in entries:
                if entry.get("path") and (output == Path(entry["path"]) or mode == "split" and output in Path(entry["path"]).parents):
                    raise AuthorAdaptationError("分发目标包含当前素材，拒绝覆盖。")
            if mode == "full":
                if output.suffix.lower() != ".bank":
                    raise AuthorAdaptationError("完整分发目标须为明确的 (AimerWT).bank 文件。")
                if not re.search(r"[（(]\s*AimerWT(?:_JSON)?\s*[）)]", output.name, re.I):
                    raise AuthorAdaptationError("分发容器名须包含 (AimerWT) 标记，以便接收端识别。")
            target, target_observation = self._target_identity(output, mode, doc["work_id"], cancelled)
            plan = {"schema_version": 1, "plan_id": uuid.uuid4().hex, "project_id": self.project_id,
                    "work_id": doc["work_id"], "revision": doc["revision"], "mode": mode,
                    "output_path": str(output), "target": target, "target_observation": target_observation,
                    "parent_anchor": _parent_anchor(output), "entries": entries,
                    "info_bank": bool(info_bank), "cover_bank": bool(cover_bank), "created_at": utc_now()}
            directory = self.path.parent / "author_distribution_plans"
            directory.mkdir(exist_ok=True)
            _cancel(cancelled)
            write_json(directory / (plan["plan_id"] + ".json"), plan)
            digest = _plan_digest(plan)
            # The authority registers the original selection independently of
            # the sidecar. Re-hashing an altered sidecar cannot authorize it.
            # This registry is operational metadata, not a new work revision;
            # all writers read the latest authority under the same CAS lease.
            doc.setdefault("distribution_plan_digests", {})[plan["plan_id"]] = digest
            write_json(self.path, doc)
            result = copy.deepcopy(plan)
            result["plan_sha256"] = digest
            return result

    @staticmethod
    def _directory_identity(path, work_id, cancelled=None, *, previous=None, observation=None, current=None):
        _no_links(path)
        try:
            state = path.lstat()
        except FileNotFoundError:
            return {"exists": False}
        if not stat.S_ISDIR(state.st_mode):
            raise AuthorAdaptationError("分离目标不是普通目录。")
        marker = path / ".vocalis-author-distribution.json"
        if not marker.is_file() or read_json(marker).get("work_id") != work_id:
            raise AuthorAdaptationError("已有目标不是本作品的登记分发目录；请选择新目录，未覆盖。")
        files = []
        known = {row["relative_path"]: row["identity"] for row in (previous or {}).get("files", [])}
        stamps = dict((observation or {}).get("files", []))
        actual_stamps = dict((current or {}).get("files", []))
        for item in sorted(path.rglob("*"), key=lambda value: value.as_posix().casefold()):
            _cancel(cancelled)
            _no_links(item)
            if item.is_file():
                relative = item.relative_to(path).as_posix()
                identity = (known[relative] if relative in known and relative in stamps
                            and stamps[relative] == actual_stamps.get(relative) else _identity(item, cancelled))
                files.append({"relative_path": relative, "identity": identity})
            elif not item.is_dir():
                raise AuthorAdaptationError("分发目标含不支持的特殊文件。")
        return {"exists": True, "files": files}

    @staticmethod
    def _target_observation(path, mode, work_id, *, rename_stable=False):
        path = Path(path)
        _no_links(path)
        try:
            state = path.lstat()
        except FileNotFoundError:
            return {"exists": False}
        def stamp(value):
            result = [value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns]
            if not rename_stable:
                result.append(value.st_ctime_ns)
            return result
        if mode == "full":
            if not stat.S_ISREG(state.st_mode):
                raise AuthorAdaptationError("应为普通文件：" + str(path))
            return {"exists": True, "stamp": stamp(state)}
        if not stat.S_ISDIR(state.st_mode):
            raise AuthorAdaptationError("分离目标不是普通目录。")
        marker = path / ".vocalis-author-distribution.json"
        if not marker.is_file() or read_json(marker).get("work_id") != work_id:
            raise AuthorAdaptationError("已有目标不是本作品的登记分发目录；请选择新目录，未覆盖。")
        files = []
        for item in sorted(path.rglob("*"), key=lambda value: value.as_posix().casefold()):
            _no_links(item)
            value = item.lstat()
            if stat.S_ISREG(value.st_mode):
                files.append([item.relative_to(path).as_posix(), stamp(value)])
            elif not stat.S_ISDIR(value.st_mode):
                raise AuthorAdaptationError("分发目标含不支持的特殊文件。")
        return {"exists": True, "device": state.st_dev, "inode": state.st_ino, "files": files}

    @classmethod
    def _target_identity(cls, path, mode, work_id, cancelled=None, *, previous=None, observation=None):
        current = cls._target_observation(path, mode, work_id)
        if previous is not None and current == observation:
            return previous, current
        identity = (_identity(path, cancelled) if mode == "full" else
                    cls._directory_identity(path, work_id, cancelled,
                        previous=previous, observation=observation, current=current))
        if cls._target_observation(path, mode, work_id) != current:
            raise AuthorAdaptationConflict("目标在检查期间改变，请重新检查。")
        return identity, current

    @staticmethod
    def _publication_identity(path, mode, work_id):
        """Our streamed output is identified without reading its payload again."""
        _no_links(path)
        state = Path(path).lstat()
        content = AuthorAdaptationStore._target_observation(path, mode, work_id, rename_stable=True)
        return {"device": state.st_dev, "inode": state.st_ino, "content": content}

    @staticmethod
    def _rollback_publication(output, backup, published, identity, mode, work_id):
        def conflict(detail):
            return AuthorAdaptationConflict(
                "发布登记失败，目标已改变或无法确认归属；未删除或覆盖该目标。" + detail +
                "；旧成品备份保留：" + (str(backup) if backup else "本次没有旧成品") )
        if published:
            if not identity or not identity.get("inode"):
                raise conflict("文件系统未提供可确认的发布对象 ID")
            try:
                current = AuthorAdaptationStore._publication_identity(output, mode, work_id)
            except (OSError, ValueError) as exc:
                raise conflict("无法核实目标身份") from exc
            if current != identity:
                raise conflict("目标不再是本次发布对象")
            # Move to a private unique recovery name, then check again. A
            # replacement racing the first check is never unlinked/rmtree'd.
            recovery = output.with_name("." + output.name + ".unregistered-" + uuid.uuid4().hex)
            os.rename(output, recovery)
            try:
                moved = AuthorAdaptationStore._publication_identity(recovery, mode, work_id)
            except (OSError, ValueError) as exc:
                if not _present(output):
                    os.rename(recovery, output)
                raise conflict("隔离后的目标无法确认，已保留恢复文件：" + str(recovery)) from exc
            if moved != identity:
                if not _present(output):
                    os.rename(recovery, output)
                raise conflict("回滚时目标被替换，恢复文件保留：" + str(recovery))
            # Keep the failed new artifact for diagnosis instead of deleting
            # a path another process could replace after the ownership check.
        if backup is not None and _present(backup):
            if _present(output):
                raise conflict("恢复原成品前目标重新出现")
            os.rename(backup, output)

    @staticmethod
    def _zip(path, entries, cancelled, progress):
        with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
            for number, entry in enumerate(entries, 1):
                _cancel(cancelled)
                name = _relative(entry["relative_path"])
                digest, count = hashlib.sha256(), 0
                with archive.open(name, "w", force_zip64=True) as target:
                    if "text" in entry:
                        content = entry["text"].encode("utf-8")
                        target.write(content); digest.update(content); count = len(content)
                    else:
                        with Path(entry["path"]).open("rb") as source:
                            while True:
                                _cancel(cancelled)
                                chunk = source.read(1024 * 1024)
                                if not chunk:
                                    break
                                target.write(chunk); digest.update(chunk); count += len(chunk)
                if count != entry["size"] or digest.hexdigest() != entry["sha256"]:
                    raise AuthorAdaptationError("打包时素材改变，未发布。")
                if progress:
                    progress("打包中", number, len(entries))
        with zipfile.ZipFile(path) as archive:
            if archive.namelist() != [row["relative_path"] for row in entries]:
                raise AuthorAdaptationError("分发清单回读不一致。")
            if any(item.is_dir() or item.file_size != entry["size"]
                   for item, entry in zip(archive.infolist(), entries)):
                raise AuthorAdaptationError("分发包目录结构或大小不一致。")

    def build_distribution(self, plan, overwrite_confirmed=False, cancelled=None, progress=None):
        identifier = _identifier(plan.get("plan_id") if isinstance(plan, dict) else plan)
        with self._transaction():
            doc = self._ensure()
            frozen = read_json(self.path.parent / "author_distribution_plans" / (identifier + ".json"))
            expected = doc.get("distribution_plan_digests", {}).get(identifier)
            actual = _plan_digest(frozen)
            if not expected or actual != expected:
                raise AuthorAdaptationConflict("分发清单在检查后改变或缺少可信检查记录，请重新检查；未发布。")
            if isinstance(plan, dict):
                caller = copy.deepcopy(plan)
                caller_digest = caller.pop("plan_sha256", None)
                if caller_digest != expected or _plan_digest(caller) != expected:
                    raise AuthorAdaptationConflict("调用方冻结清单与已确认检查结果不一致，请重新检查；未发布。")
            if (frozen.get("schema_version") != 1 or frozen.get("project_id") != self.project_id or
                    frozen.get("work_id") != doc["work_id"] or frozen.get("revision") != doc["revision"]):
                raise AuthorAdaptationConflict("作品修订已变化，请重新检查分发清单。")
            output, mode = Path(frozen["output_path"]), frozen["mode"]
            if frozen["target"].get("exists") and not overwrite_confirmed:
                raise AuthorAdaptationConflict("同名目标已存在；请明确确认替换并保留备份。")
            _cancel(cancelled)
            _verify_parent_anchor(frozen["parent_anchor"], output)
            output.parent.mkdir(parents=True, exist_ok=True)
            with _FileLease(output.parent, True, lock_name=".vocalis-author-publish.lock"):
                _verify_parent_anchor(frozen["parent_anchor"], output)
                current, observation = self._target_identity(output, mode, doc["work_id"], cancelled,
                    previous=frozen["target"], observation=frozen.get("target_observation"))
                if current != frozen["target"]:
                    raise AuthorAdaptationConflict("目标在确认后改变，未覆盖。")
                stage_root = Path(tempfile.mkdtemp(prefix=".author-publish-", dir=str(output.parent)))
                staged = stage_root / ("package.bank" if mode == "full" else "package")
                backup = None
                published = False
                published_identity = None
                try:
                    entries = frozen["entries"]
                    if mode == "full":
                        self._zip(staged, entries, cancelled, progress)
                    else:
                        staged.mkdir()
                        metadata = [row for row in entries if row["kind"] in ("info", "image")]
                        self._zip(staged / "作品(AimerWT).bank", metadata, cancelled, progress)
                        for entry in entries:
                            if entry["kind"] in ("info", "image"):
                                continue
                            destination = _inside(staged, entry["relative_path"])
                            _copy(entry["path"], destination, cancelled=cancelled, expected=entry)
                        write_json(staged / ".vocalis-author-distribution.json", {
                            "schema_version": 1, "work_id": doc["work_id"], "plan_id": identifier})
                    _cancel(cancelled)
                    _verify_parent_anchor(frozen["parent_anchor"], output)
                    current, observation = self._target_identity(output, mode, doc["work_id"], cancelled,
                        previous=current, observation=observation)
                    if current != frozen["target"] or self._read()["revision"] != doc["revision"]:
                        raise AuthorAdaptationConflict("发布前作品或目标改变，未覆盖。")
                    published_identity = self._publication_identity(staged, mode, doc["work_id"])
                    if current["exists"]:
                        backup = output.with_name(output.name + ".backup-" + uuid.uuid4().hex)
                        os.rename(output, backup)
                    os.rename(staged, output)
                    published = True
                    result = {"plan_id": identifier, "work_id": doc["work_id"], "work_revision": doc["revision"],
                              "output_path": str(output), "mode": mode, "published_at": utc_now(),
                              "backup_path": str(backup) if backup else "",
                              "files": [{key: row[key] for key in ("relative_path", "sha256", "size", "kind")} for row in entries]}
                    if mode == "full":
                        result["package_size_bytes"] = output.stat().st_size
                    doc["distributions"].append(copy.deepcopy(result))
                    doc["revision"] += 1
                    doc["updated_at"] = utc_now()
                    write_json(self.path, doc)
                    result["revision"] = doc["revision"]
                    return result
                except Exception:
                    self._rollback_publication(output, backup, published, published_identity,
                                               mode, doc["work_id"])
                    raise
                finally:
                    shutil.rmtree(stage_root, ignore_errors=True)

