"""Small local application preferences; no model or network dependency.

JSON is the authority. A replacement avatar is written under a new managed name
before committing that name to JSON, and the previous image is removed only
after that atomic commit. A crash can leave an unreferenced staging image; the
next successful save removes it. Such files are never a profile history.
"""

import copy
import errno
import json
import os
import re
import struct
import tempfile
import uuid
import zlib
from contextlib import contextmanager
from pathlib import Path

from .annotations import _lock
from .application_paths import get_app_paths
from .project_access import ProjectBusyError, _FileLease
from .storage import retry_on_transient_handle, utc_now, write_json
from .ui_i18n import validate_ui_language
from .training_presets import (TrainingPresetError, normalize_training_presets,
                               training_preset as resolve_training_preset)
from .training_weights import normalize_weight_policy


LINK_KEYS = ("bilibili", "wtlive", "wtliker", "fans", "contact")
SCHEMA_VERSION = 1
_AVATAR_NAME = re.compile(r"profile-avatar-[0-9a-f]{32}\.png\Z")
_MAX_SETTINGS_BYTES = 256 * 1024
_MAX_AVATAR_BYTES = 2 * 1024 * 1024
_SETTINGS_LOCK_NAME = ".app-settings.lock"
_SETTINGS_BUSY = "本机设置正由其他程序实例使用，请稍后重试；当前输入与原资料保留。"
_UNSET_WEIGHT_POLICY = object()


class AppSettingsError(ValueError):
    """Preferences are invalid or could not safely be saved."""

    def __init__(self, *args, stage="validation"):
        super().__init__(*args)
        self.stage = stage


class AppSettingsConflict(AppSettingsError):
    """Another writer changed the small preferences document."""


class AppSettingsBusy(AppSettingsError):
    """The settings directory lease is held by another process or window."""


class AppSettingsFieldError(AppSettingsError):
    """Named fields failed validation; the message joins the field sentences."""

    def __init__(self, fields):
        self.fields = dict(fields)
        super().__init__("\n".join(self.fields.values()))


def profile_defaults():
    return {"name": "", "bio": "", "avatar_file": "",
            "links": {key: "" for key in LINK_KEYS}}


def general_defaults():
    return {"project_parent": "", "fmod_executable": "", "fmod_project": ""}


def normalize_general(general):
    """Validate a new-project parent without consulting cwd or existing projects."""
    if not isinstance(general, dict):
        raise AppSettingsFieldError({"general": "常规设置格式无效。"})
    value = general.get("project_parent", "")
    if not isinstance(value, str):
        raise AppSettingsFieldError({"project_parent": "默认项目保存位置必须为文字路径。"})
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise AppSettingsFieldError({"project_parent": "默认项目保存位置含有无效控制字符。"})
    value = value.strip()
    if value:
        if not Path(value).is_absolute():
            raise AppSettingsFieldError({"project_parent": "默认项目保存位置必须为完整的绝对路径。"})
        value = os.path.normpath(value)
    normalized = copy.deepcopy(general)
    normalized['project_parent'] = value
    executable = general.get('fmod_executable', '')
    if not isinstance(executable, str):
        raise AppSettingsFieldError({'fmod_executable': '本机 FMOD 程序路径必须为文字路径。'})
    if any(ord(char) < 32 or ord(char) == 127 for char in executable):
        raise AppSettingsFieldError({'fmod_executable': '本机 FMOD 程序路径含有无效控制字符。'})
    executable = executable.strip()
    if executable:
        if not Path(executable).is_absolute():
            raise AppSettingsFieldError({'fmod_executable': '本机 FMOD 程序路径必须为完整的绝对路径。'})
        executable = os.path.normpath(executable)
    # Missing/uninstalled programs must not make unrelated saved preferences
    # unreadable. Existence/version is checked before the explicit FMOD action.
    normalized['fmod_executable'] = executable
    project = general.get('fmod_project', '')
    if not isinstance(project, str):
        raise AppSettingsFieldError({'fmod_project': '默认 FMOD 工程路径必须为文字路径。'})
    if any(ord(char) < 32 or ord(char) == 127 for char in project):
        raise AppSettingsFieldError({'fmod_project': '默认 FMOD 工程路径含有无效控制字符。'})
    project = project.strip()
    if project:
        if not Path(project).is_absolute() or Path(project).suffix.casefold() != '.fspro':
            raise AppSettingsFieldError({'fmod_project': '默认 FMOD 工程必须为完整的 .fspro 绝对路径。'})
        project = os.path.normpath(project)
    # Do not require an old saved project to remain online just to read other
    # preferences. Runtime inspection checks the effective project's contents.
    normalized['fmod_project'] = project
    return normalized


def settings_defaults():
    return {"schema_version": SCHEMA_VERSION, "revision": 0,
            "profile": profile_defaults(), "general": general_defaults(),
            "ui_language": "zh_CN", "training_presets": {}}


def validate_profile(profile):
    """Validate plain profile text, not URL syntax; never access the network."""
    if not isinstance(profile, dict):
        return {"profile": "个人资料格式无效。"}
    errors = {}
    # These are application-owned field messages, not user-supplied labels.
    # Keep each complete canonical sentence so the presentation layer can
    # localize it without capturing a Chinese field name as unchanged data.
    for key, limit, type_error, length_error, control_error in (
        ("name", 80, "昵称必须为文字。", "昵称最多80个字符。", "昵称含有无效控制字符。"),
        ("bio", 240, "简短说明必须为文字。", "简短说明最多240个字符。", "简短说明含有无效控制字符。"),
    ):
        value = profile.get(key, "")
        if not isinstance(value, str):
            errors[key] = type_error
        elif len(value) > limit:
            errors[key] = length_error
        elif any(ord(char) < 32 and char not in ("\r", "\n", "\t") for char in value):
            errors[key] = control_error
    avatar = profile.get("avatar_file", "")
    if not isinstance(avatar, str) or (avatar and not _AVATAR_NAME.fullmatch(avatar)):
        errors["avatar_file"] = "头像记录不是受管理的本地文件名。"
    links = profile.get("links", {})
    if not isinstance(links, dict):
        errors["links"] = "链接格式无效。"
        return errors
    for key in LINK_KEYS:
        value = links.get(key, "")
        if not isinstance(value, str):
            errors["links." + key] = "资料内容必须为文字。"
        elif len(value) > 2048:
            errors["links." + key] = "资料内容最多2048个字符。"
    return errors


def normalize_profile(profile):
    """Complete optional fields while retaining supplied text verbatim."""
    errors = validate_profile(profile)
    if errors:
        raise AppSettingsFieldError(errors)
    return {"name": profile.get("name", ""),
            "bio": profile.get("bio", ""),
            "avatar_file": profile.get("avatar_file", ""),
            "links": {key: profile.get("links", {}).get(key, "") for key in LINK_KEYS}}


def _validate_png(data):
    """Check bounded, complete RGB/RGBA PNG output from the crop editor."""
    if not isinstance(data, bytes) or not 33 <= len(data) <= _MAX_AVATAR_BYTES:
        raise AppSettingsError("处理后的头像不是有效的小型 PNG 图片。")
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise AppSettingsError("处理后的头像必须为 PNG 图片。")
    cursor, dimensions, image_parts, ended = 8, None, [], False
    while cursor + 12 <= len(data):
        length = struct.unpack(">I", data[cursor:cursor + 4])[0]
        kind = data[cursor + 4:cursor + 8]
        end = cursor + 12 + length
        if end > len(data):
            raise AppSettingsError("处理后的头像 PNG 内容不完整。")
        payload = data[cursor + 8:cursor + 8 + length]
        crc = struct.unpack(">I", data[cursor + 8 + length:end])[0]
        if zlib.crc32(kind + payload) & 0xffffffff != crc:
            raise AppSettingsError("处理后的头像 PNG 内容已损坏。")
        if dimensions is None and kind != b"IHDR":
            raise AppSettingsError("处理后的头像缺少 PNG 图像头。")
        if kind == b"IHDR":
            if dimensions is not None or length != 13:
                raise AppSettingsError("处理后的头像 PNG 图像头无效。")
            width, height, depth, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", payload)
            if not (64 <= width <= 512 and width == height and depth == 8 and color in (2, 6)
                    and compression == filtering == interlace == 0):
                raise AppSettingsError("头像须为64～512像素的方形 RGB／RGBA PNG。")
            dimensions = (width, height, 3 if color == 2 else 4)
        elif kind == b"IDAT":
            image_parts.append(payload)
        elif kind == b"IEND":
            if length or end != len(data):
                raise AppSettingsError("处理后的头像 PNG 结束标记无效。")
            ended = True
            break
        cursor = end
    if not ended or not dimensions or not image_parts:
        raise AppSettingsError("处理后的头像 PNG 内容不完整。")
    width, height, channels = dimensions
    expected = height * (1 + width * channels)
    try:
        decoder = zlib.decompressobj()
        pixels = decoder.decompress(b"".join(image_parts), expected + 1)
        if (len(pixels) != expected or not decoder.eof or decoder.unused_data or
                any(pixels[row * (1 + width * channels)] > 4 for row in range(height))):
            raise ValueError("Invalid pixel rows")
    except (zlib.error, ValueError) as exc:
        raise AppSettingsError("处理后的头像 PNG 像素数据无效。") from exc


def _write_avatar(path, data):
    """Atomic byte counterpart of storage.write_text_atomic, same bounded retry."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=str(path.parent),
                                         prefix=".profile-avatar-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        retry_on_transient_handle(lambda: os.replace(str(temporary), str(path)))
        temporary = None
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _publish_initial_file(path, data):
    """Publish a fully written first copy, refusing every existing target.

    The temporary file is on the destination volume. Windows rename refuses an
    existing target (including a concurrent writer); POSIX rename does not, so
    those systems use an exclusive link. Neither path uses replace().
    """
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=str(path.parent),
                                         prefix=".profile-initial-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        publish = os.rename if os.name == "nt" else os.link
        retry_on_transient_handle(lambda: publish(str(temporary), str(path)),
                                  label="profile-initial-copy")
    finally:
        if temporary is not None:
            try:
                retry_on_transient_handle(lambda: temporary.unlink(missing_ok=True),
                                          label="profile-initial-stage-cleanup")
            except OSError:
                pass


class AppSettingsStore:
    """UI supplies managed user_data and optional known legacy AppData path."""

    def __init__(self, directory=None, *, legacy_directory=None):
        if directory is None:
            directory = os.environ.get("VOCALIS_SETTINGS_DIR") or get_app_paths().data_dir
            if not Path(directory).is_absolute():
                raise AppSettingsError("个人设置目录必须为绝对路径")
        self.directory = Path(directory).resolve()
        self.legacy_directory = Path(legacy_directory).resolve() if legacy_directory is not None else None
        self.path = self.directory / "app_settings.json"
        self._snapshot = None
        self._snapshot_revision = None
        self.last_warning = ""

    def _legacy_copy_needed(self):
        if (self.path.exists() or self.path.is_symlink() or self.legacy_directory is None
                or self.legacy_directory == self.directory):
            return False
        legacy_path = self.legacy_directory / "app_settings.json"
        return legacy_path.exists() or legacy_path.is_symlink()

    @contextmanager
    def _transaction(self, *, writing=False):
        """One order: in-process lock, then nonblocking named file lease.

        Public methods do not nest transactions: helpers called below must use
        already supplied documents rather than calling load(). The empty first
        read returns a default snapshot without creating a directory or lock.
        The stable lock file is never removed: deleting it could split leases
        between the old open file and a newly created directory entry.
        """
        try:
            local_lock = _lock(self.path)
        except OSError as exc:
            raise AppSettingsError("无法访问本机设置目录，请检查读写权限。", stage="open") from exc
        if not local_lock.acquire(blocking=False):
            raise AppSettingsBusy(_SETTINGS_BUSY, stage="python_lock")
        stage = "open"
        try:
            exclusive = writing or self._legacy_copy_needed()
            if not self.directory.exists() and not exclusive:
                yield False
                return
            if exclusive:
                self.directory.mkdir(parents=True, exist_ok=True)
            if (self.directory / _SETTINGS_LOCK_NAME).is_symlink():
                raise AppSettingsError("本机设置锁文件指向其他位置，未读取或修改资料。", stage=stage)
            with _FileLease(self.directory, exclusive=exclusive, lock_name=_SETTINGS_LOCK_NAME):
                stage = "write" if writing else "read"
                yield "exclusive" if exclusive else "shared"
        except ProjectBusyError as exc:
            if stage != "open":
                raise AppSettingsError("本机设置访问失败。", stage=stage) from exc
            # _FileLease wraps LockFileEx's GetLastError in OSError.errno.
            # Only ERROR_LOCK_VIOLATION denotes a competing Windows lease.
            cause = exc.__cause__
            code = getattr(cause, "winerror", None) or getattr(cause, "errno", None)
            stage = "LockFileEx" if os.name == "nt" else "flock"
            if code == (33 if os.name == "nt" else errno.EWOULDBLOCK):
                raise AppSettingsBusy(_SETTINGS_BUSY, stage=stage) from exc
            if code == (5 if os.name == "nt" else errno.EACCES):
                raise AppSettingsError("无法锁定本机设置文件，请检查读写权限。", stage=stage) from exc
            detail = "，系统错误：%d" % code if isinstance(code, int) else ""
            raise AppSettingsError("无法锁定本机设置文件%s。" % detail, stage=stage) from exc
        except OSError as exc:
            raise AppSettingsError("无法访问本机设置目录，原资料未修改：%s" % exc, stage=stage) from exc
        finally:
            local_lock.release()

    def _read_avatar_bytes(self, document):
        """Read managed image bytes while the document's lease is still held."""
        path = self.avatar_path(document)
        if path is None:
            return None
        try:
            if path.is_symlink() or path.stat().st_size > _MAX_AVATAR_BYTES:
                raise AppSettingsError("已保存的头像不是有效的受管理图片，请更换头像或恢复默认。")
            with path.open("rb") as handle:
                data = handle.read(_MAX_AVATAR_BYTES + 1)
            _validate_png(data)
            return data
        except OSError as exc:
            raise AppSettingsError("已保存的头像无法读取，请更换头像或恢复默认。") from exc

    def _remember_snapshot(self, document, raw):
        self._snapshot = raw
        self._snapshot_revision = document["revision"]

    def _read(self):
        try:
            if self.path.is_symlink():
                raise AppSettingsError("本机设置文件指向其他位置，原资料未修改。")
            if not self.path.exists():
                return settings_defaults(), None
            if self.path.stat().st_size > _MAX_SETTINGS_BYTES:
                raise AppSettingsError("本机设置文件过大或指向其他位置，原资料未修改。")
            raw = self.path.read_bytes()
            if len(raw) > _MAX_SETTINGS_BYTES:
                raise AppSettingsError("本机设置文件过大，原资料未修改。")
            data = json.loads(raw.decode("utf-8-sig"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise AppSettingsError("无法读取本机设置，原资料未修改：" + str(exc), stage="read") from exc
        if (not isinstance(data, dict) or type(data.get("schema_version")) is not int or
                data.get("schema_version") != SCHEMA_VERSION):
            raise AppSettingsError("本机设置格式损坏或版本不受支持，原资料未修改。")
        revision = data.get("revision", 0)
        if type(revision) is not int or revision < 0:
            raise AppSettingsError("本机设置修订无效，原资料未修改。")
        data["revision"] = revision
        if ("skip_regeneration_confirmation" in data
                and type(data["skip_regeneration_confirmation"]) is not bool):
            raise AppSettingsError("重新生成提示偏好格式无效，原资料未修改。")
        if "production_random" in data:
            random = data["production_random"]
            if (not isinstance(random, dict) or type(random.get("keep_random")) is not bool
                    or any(random.get(key) is not None and (
                        type(random[key]) is not int or not 0 <= random[key] <= 4294967295)
                        for key in ("locked_seed", "last_seed"))
                    or not random["keep_random"] and random.get("locked_seed") is None):
                raise AppSettingsError("语音制作随机设置格式无效，原资料未修改。")
        if not isinstance(data.get("profile"), dict):
            raise AppSettingsError("本机个人资料格式无效，原资料未修改。")
        data["profile"] = normalize_profile(data["profile"])
        # Old profile-only documents gain a read-only default in memory. They
        # are only persisted when the user explicitly saves settings.
        data["general"] = normalize_general(data.get("general", general_defaults()))
        try:
            data["ui_language"] = validate_ui_language(data.get("ui_language", "zh_CN"))
            data["training_presets"] = normalize_training_presets(data.get("training_presets", {}))
            if "training_weight_policy" in data:
                data["training_weight_policy"] = normalize_weight_policy(data["training_weight_policy"])
        except ValueError as exc:
            raise AppSettingsError(str(exc)) from exc
        return data, raw

    def _copy_legacy_if_needed(self):
        if (self.path.exists() or self.path.is_symlink() or self.legacy_directory is None
                or self.legacy_directory == self.directory):
            return
        legacy = AppSettingsStore(self.legacy_directory)
        # Only these named resources are read. Never scan or migrate AppData.
        try:
            # The target's exclusive transaction is already held. Do not take
            # another directory's lock or create a lease in old AppData. Obtain
            # a bounded read-only snapshot; atomic old JSON changes invalidate
            # this attempt before any target resource is published.
            document, raw = legacy._read()
            if raw is None:
                return
            avatar = legacy.avatar_path(document)
            avatar_bytes = legacy._read_avatar_bytes(document)
            if legacy._read()[1] != raw:
                raise AppSettingsError("旧个人资料在读取期间改变，未复制；请重试。")
            self.directory.mkdir(parents=True, exist_ok=True)
            if avatar is not None:
                destination = self.directory / avatar.name
                try:
                    _publish_initial_file(destination, avatar_bytes)
                except FileExistsError:
                    if (destination.is_symlink() or destination.stat().st_size != len(avatar_bytes)
                            or destination.read_bytes() != avatar_bytes):
                        raise AppSettingsError("目标位置已有不同的同名头像，未覆盖任何资料。")
            try:
                _publish_initial_file(self.path, raw)
            except FileExistsError:
                # A concurrently published target is authoritative, even when
                # its contents differ. load() validates it after this return.
                return
        except (AppSettingsError, OSError) as exc:
            raise AppSettingsError("旧个人资料复制失败，原资料保留：" + str(exc), stage="legacy_copy") from exc

    def load(self):
        with self._transaction() as lease:
            if lease:
                if lease == "exclusive":
                    self._copy_legacy_if_needed()
                data, raw = self._read()
            else:
                data, raw = settings_defaults(), None
            self._remember_snapshot(data, raw)
            return copy.deepcopy(data)

    def load_profile_snapshot(self):
        """Return one document plus its image bytes; decoding happens later.

        A save may remove an older managed image immediately after this method
        returns. Readers therefore must decode these bytes, never reopen the
        document's former avatar path after releasing its shared lease.
        """
        with self._transaction() as lease:
            if lease:
                if lease == "exclusive":
                    self._copy_legacy_if_needed()
                data, raw = self._read()
            else:
                data, raw = settings_defaults(), None
            self._remember_snapshot(data, raw)
            return self._profile_snapshot(data)

    def _profile_snapshot(self, document):
        """Capture the avatar under the same lease as the returned revision."""
        image, warning = None, ""
        try:
            image = self._read_avatar_bytes(document)
        except AppSettingsError as exc:
            # A bad image never clears or replaces its saved reference.
            warning = str(exc)
        return copy.deepcopy(document), image, warning

    def lyrics_default(self, scope):
        document = self.load()
        defaults = document.get("lyrics_preset_defaults", {})
        key = json.dumps(scope, ensure_ascii=False, separators=(",", ":"))
        if not isinstance(defaults, dict) or not isinstance(defaults.get(key, ""), str):
            raise AppSettingsError("台词表偏好格式无效，原资料未修改。")
        return defaults.get(key, "")

    def regeneration_preferences(self):
        document = self.load()
        return {"skip_regeneration_confirmation": document.get("skip_regeneration_confirmation", False)}

    def acknowledge_regeneration_warning(self):
        with self._transaction(writing=True):
            self._copy_legacy_if_needed()
            current, raw = self._read()
            if not current.get("skip_regeneration_confirmation", False):
                updated = copy.deepcopy(current)
                updated.update(skip_regeneration_confirmation=True,
                               revision=current["revision"] + 1, updated_at=utc_now())
                write_json(self.path, updated)
        return {"skip_regeneration_confirmation": True}

    def production_random_preferences(self):
        document = self.load()
        random = document.get("production_random", {})
        return {"keep_random": random.get("keep_random", True),
                "locked_seed": random.get("locked_seed"), "last_seed": random.get("last_seed")}

    def save_production_random(self, keep_random):
        if type(keep_random) is not bool:
            raise AppSettingsFieldError({"keep_random": "保持随机必须为开关值。"})
        with self._transaction(writing=True):
            self._copy_legacy_if_needed()
            current, raw = self._read()
            random = copy.deepcopy(current.get("production_random", {
                "keep_random": True, "locked_seed": None, "last_seed": None}))
            if not keep_random:
                if random.get("last_seed") is None:
                    raise AppSettingsFieldError({
                        "keep_random": "请先成功生成一次音频，再关闭保持随机。"})
                random["locked_seed"] = random["last_seed"]
            random["keep_random"] = keep_random
            if random != current.get("production_random"):
                updated = copy.deepcopy(current)
                updated.update(production_random=random,
                               revision=current["revision"] + 1, updated_at=utc_now())
                write_json(self.path, updated)
        return random

    def record_production_actual_seed(self, seed):
        if type(seed) is not int or not 0 <= seed <= 4294967295:
            raise AppSettingsFieldError({"seed": "实际生成 Seed 无效，原设置未修改。"})
        with self._transaction(writing=True):
            self._copy_legacy_if_needed()
            current, raw = self._read()
            random = copy.deepcopy(current.get("production_random", {
                "keep_random": True, "locked_seed": None, "last_seed": None}))
            if random.get("last_seed") != seed:
                random["last_seed"] = seed
                updated = copy.deepcopy(current)
                updated.update(production_random=random,
                               revision=current["revision"] + 1, updated_at=utc_now())
                write_json(self.path, updated)
        return random

    def apply_lyrics_choice(self, scope, preset_id, remember, apply, rollback):
        """Keep the existing text record if committing its preference fails."""
        key = json.dumps(scope, ensure_ascii=False, separators=(",", ":"))
        with self._transaction(writing=True):
            self._copy_legacy_if_needed()
            current, raw = self._read()
            defaults = current.get("lyrics_preset_defaults", {})
            if not isinstance(defaults, dict) or not isinstance(defaults.get(key, ""), str):
                raise AppSettingsError("台词表偏好格式无效，原资料未修改。")
            previous = defaults.get(key, "")
            selected = preset_id if remember else "" if not preset_id or previous == preset_id else previous
            try:
                result = apply()
                if selected != previous:
                    updated = copy.deepcopy(current)
                    entries = updated.setdefault("lyrics_preset_defaults", {})
                    if selected:
                        entries[key] = selected
                    else:
                        entries.pop(key, None)
                    updated.update(revision=current["revision"] + 1, updated_at=utc_now())
                    write_json(self.path, updated)
            except Exception:
                rollback()
                raise
            return result, selected

    def avatar_path(self, document=None):
        document = self.load() if document is None else document
        profile = document.get("profile", {})
        name = profile.get("avatar_file", "")
        if not name:
            return None
        if not isinstance(name, str) or not _AVATAR_NAME.fullmatch(name):
            raise AppSettingsError("头像记录不是受管理的本地文件名。")
        return self.directory / name

    def default_project_parent(self, document=None):
        """Resolve one shared default; existing projects are never consulted."""
        document = self.load() if document is None else document
        general = normalize_general(document.get("general", general_defaults()))
        value = general["project_parent"]
        return Path(value) if value else self.directory / "projects"

    def training_preset(self, version, document=None):
        """Read defaults for a newly created training profile, never an old one."""
        document = self.load() if document is None else document
        try:
            return resolve_training_preset(version, document)
        except TrainingPresetError as exc:
            raise AppSettingsError(str(exc)) from exc

    def save_training_presets(self, presets, *, expected_revision, weight_policy=_UNSET_WEIGHT_POLICY,
                              with_snapshot=False):
        """Commit only global training overrides using the existing JSON lock.

        Other settings (including unknown compatible fields) are retained.
        Clearing one version's overrides restores only that version's defaults.
        No project, open draft, frozen request or device setting is consulted.
        """
        self.last_warning = ""
        try:
            normalized = normalize_training_presets(presets)
            if weight_policy is not _UNSET_WEIGHT_POLICY:
                weight_policy = normalize_weight_policy(weight_policy)
        except ValueError as exc:
            raise AppSettingsError(str(exc)) from exc
        if type(expected_revision) is not int or expected_revision < 0:
            raise AppSettingsError("本机设置修订无效。")
        with self._transaction(writing=True):
            self._copy_legacy_if_needed()
            current, raw = self._read()
            if current["revision"] != expected_revision or (
                    self._snapshot_revision == expected_revision and self._snapshot != raw):
                raise AppSettingsConflict("设置已在其他窗口更新。当前输入保留，请重新读取后再保存。")
            updated = copy.deepcopy(current)
            updated.update({"schema_version": SCHEMA_VERSION, "revision": expected_revision + 1,
                            "updated_at": utc_now(), "training_presets": normalized})
            if weight_policy is not _UNSET_WEIGHT_POLICY:
                updated["training_weight_policy"] = weight_policy
            try:
                if len(json.dumps(updated, ensure_ascii=False, indent=2).encode("utf-8")) > _MAX_SETTINGS_BYTES:
                    raise AppSettingsError("本机设置内容过大，未覆盖原设置。")
                self.directory.mkdir(parents=True, exist_ok=True)
                write_json(self.path, updated)
            except Exception as exc:
                raise AppSettingsError("保存失败，原设置保持不变：" + str(exc), stage="write") from exc
            try:
                self._snapshot = self.path.read_bytes()
            except OSError:
                self._snapshot = json.dumps(updated, ensure_ascii=False, indent=2).replace(
                    "\n", os.linesep).encode("utf-8")
            self._snapshot_revision = updated["revision"]
            return self._profile_snapshot(updated) if with_snapshot else copy.deepcopy(updated)

    def save_general(self, general, *, expected_revision, ui_language=None, with_snapshot=False,
                     changed_fields=None):
        """Commit the default for future projects without touching any project."""
        self.last_warning = ""
        normalized = normalize_general(general)
        if ui_language is not None:
            try:
                validate_ui_language(ui_language)
            except ValueError as exc:
                raise AppSettingsFieldError({"ui_language": str(exc)}) from exc
        if type(expected_revision) is not int or expected_revision < 0:
            raise AppSettingsError("本机设置修订无效。")
        with self._transaction(writing=True):
            self._copy_legacy_if_needed()
            current, raw = self._read()
            if current["revision"] != expected_revision or (
                    self._snapshot_revision == expected_revision and self._snapshot != raw):
                raise AppSettingsConflict("设置已在其他窗口更新。当前输入保留，请重新读取后再保存。")
            merged_general = copy.deepcopy(current['general'])
            # A caller updating only FMOD must not reset the project parent,
            # and an older caller updating only the parent must retain FMOD.
            merged_general.update({key: value for key, value in normalized.items() if key in general})
            normalized = normalize_general(merged_general)
            if normalized['project_parent'] != current['general']['project_parent'] or (
                    ui_language is None and normalized == current['general']):
                parent = self.default_project_parent({"general": normalized})
                try:
                    # A language-only save must not create or revisit project
                    # folders, or freeze the portable default to an old root.
                    get_app_paths().ensure_directory(parent)
                except OSError as exc:
                    raise AppSettingsError("默认项目保存位置不可用，原设置保持不变：%s。%s" % (parent, exc),
                                           stage="project_parent") from exc
            updated = copy.deepcopy(current)
            updated.update({"schema_version": SCHEMA_VERSION, "revision": expected_revision + 1,
                            "updated_at": utc_now(), "general": normalized})
            if ui_language is not None:
                updated["ui_language"] = ui_language
            try:
                if len(json.dumps(updated, ensure_ascii=False, indent=2).encode("utf-8")) > _MAX_SETTINGS_BYTES:
                    raise AppSettingsError("本机设置内容过大，未覆盖原设置。")
                self.directory.mkdir(parents=True, exist_ok=True)
                write_json(self.path, updated)
            except Exception as exc:
                raise AppSettingsError("保存失败，原设置保持不变：" + str(exc), stage="write") from exc
            try:
                self._snapshot = self.path.read_bytes()
            except OSError:
                self._snapshot = json.dumps(updated, ensure_ascii=False, indent=2).replace(
                    "\n", os.linesep).encode("utf-8")
            self._snapshot_revision = updated["revision"]
            if changed_fields is not None:
                changed_fields.update(k for k, v in normalized.items() if v != current["general"][k])
            return self._profile_snapshot(updated) if with_snapshot else copy.deepcopy(updated)

    def save(self, profile, avatar_png=None, *, expected_revision, with_snapshot=False):
        """Commit one profile; None preserves avatar, b'' restores the default."""
        self.last_warning = ""
        normalized = normalize_profile(profile)
        if type(expected_revision) is not int or expected_revision < 0:
            raise AppSettingsError("本机设置修订无效。")
        if avatar_png is not None and not isinstance(avatar_png, bytes):
            raise AppSettingsError("处理后的头像数据无效。")
        if avatar_png:
            _validate_png(avatar_png)
        with self._transaction(writing=True):
            self._copy_legacy_if_needed()
            current, raw = self._read()
            if current["revision"] != expected_revision or (
                    self._snapshot_revision == expected_revision and self._snapshot != raw):
                raise AppSettingsConflict("资料已在其他窗口更新。当前输入保留，请重新读取后再保存。")
            # Form fields cannot silently retarget or clear an avatar. Only the
            # explicit avatar argument may modify this resource.
            normalized["avatar_file"] = current["profile"]["avatar_file"]
            old_avatar = self.avatar_path(current)
            image = avatar_png or None
            if avatar_png is None and old_avatar is not None:
                try:
                    if old_avatar.is_symlink():
                        raise AppSettingsError("已保存的头像指向其他位置，请更换头像或恢复默认。")
                    if old_avatar.stat().st_size > _MAX_AVATAR_BYTES:
                        raise AppSettingsError("已保存的头像大小异常，请更换头像或恢复默认。")
                    image = old_avatar.read_bytes()
                    _validate_png(image)
                except OSError as exc:
                    raise AppSettingsError("已保存的头像无法读取，请更换头像或恢复默认。", stage="read") from exc
            self.directory.mkdir(parents=True, exist_ok=True)
            new_avatar = None
            if avatar_png:
                new_avatar = self.directory / ("profile-avatar-" + uuid.uuid4().hex + ".png")
                try:
                    _write_avatar(new_avatar, avatar_png)
                except OSError as exc:
                    raise AppSettingsError("头像保存失败，原资料与头像保持不变：" + str(exc), stage="write") from exc
                normalized["avatar_file"] = new_avatar.name
            elif avatar_png == b"":
                normalized["avatar_file"] = ""
            updated = copy.deepcopy(current)
            updated.update({"schema_version": SCHEMA_VERSION, "revision": expected_revision + 1,
                            "updated_at": utc_now(), "profile": normalized})
            try:
                if len(json.dumps(updated, ensure_ascii=False, indent=2).encode("utf-8")) > _MAX_SETTINGS_BYTES:
                    raise AppSettingsError("本机设置内容过大，未覆盖原资料。")
                write_json(self.path, updated)
            except Exception as exc:
                if new_avatar is not None:
                    try:
                        new_avatar.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise AppSettingsError("保存失败，原资料与头像保持不变：" + str(exc), stage="write") from exc
            # Only this prefix is managed here, never the user's source image.
            # A cleanup failure does not undo the already committed JSON; a
            # later successful save retries these unreferenced staging files.
            keep = normalized["avatar_file"]
            try:
                for candidate in self.directory.glob("profile-avatar-*.png"):
                    if _AVATAR_NAME.fullmatch(candidate.name) and candidate.name != keep:
                        try:
                            retry_on_transient_handle(
                                lambda path=candidate: path.unlink(missing_ok=True),
                                label="profile-avatar-cleanup")
                        except OSError:
                            self.last_warning = "资料已保存，旧头像清理未完成，下次保存重试。"
            except OSError:
                self.last_warning = "资料已保存，旧头像清理未完成，下次保存重试。"
            # Committing succeeded. A subsequent read failure must not turn it
            # into a reported save failure or lose the newly committed draft.
            try:
                self._snapshot = self.path.read_bytes()
            except OSError:
                self._snapshot = json.dumps(updated, ensure_ascii=False, indent=2).replace(
                    "\n", os.linesep).encode("utf-8")
            self._snapshot_revision = updated["revision"]
            if with_snapshot:
                return copy.deepcopy(updated), image, ""
            return copy.deepcopy(updated)
