"""Project/speaker-owned reference presets and immutable audio (Python 3.9).

Labels are user presets, never a promise of an emotional synthesis result.
Audio is copied before metadata commits. Removing a card only removes its
record; original sources, old resource revisions and generated audio remain.
"""

from voicepack_backend.project_paths import project_descriptor_path

from voicepack_backend.project_paths import speaker_path
from voicepack_backend.project_access import ProjectBusyError, project_writer
from voicepack_backend.project_paths import project_record
import copy
import math
import os
import re
import uuid
from datetime import datetime
from pathlib import Path

from .annotations import _lock
from .configuration import normalize_project_language
from .reference_audio import MAX_REFERENCE_BYTES, validate_reference_audio
from .storage import (contained_path, exclusive_store_lease, file_hash, read_json,
                      retry_on_transient_handle, safe_id, utc_now, write_json)

SCHEMA_VERSION = 1
_CARDS_BUSY = "参考卡片正由另一个程序改写；本次未保存，原记录保持不变，请稍后重试。"
PROMPT_LANGUAGES = frozenset(("zh", "ja", "jp", "en", "ko", "yue", "all_zh", "all_ja",
                             "all_ko", "all_yue", "auto", "auto_yue"))
CARD_FIELDS = frozenset(("id", "card_revision", "project_id", "speaker_id", "name", "prompt_text",
                        "prompt_lang", "audio_path", "audio_sha256", "duration_seconds",
                        "created_at", "updated_at"))


class ReferenceCardError(ValueError):
    pass


class ReferenceCardConflict(ReferenceCardError):
    pass


def _string(value, label):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ReferenceCardError(label + "不能为空或含空字符。")
    return value


def _language(value):
    _string(value, "参考语言")
    if value not in PROMPT_LANGUAGES or normalize_project_language(value) not in PROMPT_LANGUAGES:
        raise ReferenceCardError("参考语言不受现有 GSV 生成流程支持：" + value)
    return value


def _guard(write_guard):
    if write_guard and write_guard() is False:
        raise ReferenceCardError("生成任务运行中，不能修改参考音频卡片。")


class ReferenceCardStore:
    def __init__(self, project_path, project_id, speaker_id, *, ffmpeg_path=None):
        self.project = Path(project_path).resolve()
        self.project_id = safe_id(project_id, "项目 ID")
        self.speaker_id = safe_id(speaker_id, "说话人 ID")
        self.root = contained_path(self.project, speaker_path(self.project, self.speaker_id, "reference"))
        self.path = self.root / "cards.json"
        self.ffmpeg_path = ffmpeg_path
        self._check_owner()

    def _check_owner(self):
        try:
            config = read_json(project_descriptor_path(self.project))
            if self.speaker_id not in {row.get("id") for row in config.get("speakers", [])}:
                raise ReferenceCardError("参考卡片的说话人不属于当前项目。")
            identity = project_record(self.project, "training_workspace.json")
            if identity.exists() and read_json(identity).get("project_id") != self.project_id:
                raise ReferenceCardError("参考卡片的项目 ID 与工作区不一致。")
        except (OSError, TypeError, KeyError, ValueError) as exc:
            if isinstance(exc, ReferenceCardError):
                raise
            raise ReferenceCardError("无法核对参考卡片归属：" + str(exc)) from exc

    def _empty(self):
        return {"schema_version": SCHEMA_VERSION, "project_id": self.project_id,
                "speaker_id": self.speaker_id, "revision": 0, "cards": []}

    def _audio_path(self, card):
        value = card.get("audio_path")
        if not isinstance(value, str) or not value or Path(value).is_absolute() or "\\" in value:
            raise ReferenceCardError("参考卡片资源必须使用项目内相对路径。")
        from .project_relocation import resolve_project_path
        path = contained_path(self.root / "assets", resolve_project_path(self.project, value))
        relative = path.relative_to(self.root / "assets")
        if len(relative.parts) != 2 or relative.parts[0] != card["id"]:
            raise ReferenceCardError("参考卡片资源路径与卡片 ID 不一致。")
        if not re.fullmatch(r"[a-f0-9]{32}(\.[A-Za-z0-9]{1,12})?", relative.name):
            raise ReferenceCardError("参考卡片资源文件名无效。")
        return path

    def _validate_card(self, card):
        if not isinstance(card, dict) or set(card) != CARD_FIELDS:
            raise ReferenceCardError("参考卡片记录字段无效；原文件未修改。")
        safe_id(card["id"], "卡片 ID")
        if card["project_id"] != self.project_id or card["speaker_id"] != self.speaker_id:
            raise ReferenceCardError("参考卡片记录归属不一致。")
        if type(card["card_revision"]) is not int or card["card_revision"] < 1:
            raise ReferenceCardError("参考卡片修订无效。")
        _string(card["name"], "卡片名称")
        _string(card["prompt_text"], "准确对应的参考文本")
        _language(card["prompt_lang"])
        if not isinstance(card["audio_sha256"], str) or not re.fullmatch(r"[a-f0-9]{64}", card["audio_sha256"]):
            raise ReferenceCardError("参考卡片音频 SHA-256 无效。")
        duration = card["duration_seconds"]
        if type(duration) not in (int, float) or not math.isfinite(duration) or not 3 <= duration <= 10:
            raise ReferenceCardError("参考卡片音频时长记录无效。")
        self._audio_path(card)
        for key in ("created_at", "updated_at"):
            if not isinstance(card[key], str):
                raise ReferenceCardError("参考卡片时间记录无效。")
            try:
                moment = datetime.fromisoformat(card[key].replace("Z", "+00:00"))
                if moment.tzinfo is None:
                    raise ValueError("timezone missing")
            except ValueError as exc:
                raise ReferenceCardError("参考卡片时间记录无效。") from exc

    def load(self):
        self._check_owner()
        if not self.path.exists():
            return self._empty()
        try:
            data = read_json(self.path)
            if (not isinstance(data, dict) or set(data) != {"schema_version", "project_id", "speaker_id", "revision", "cards"}
                    or data["schema_version"] != SCHEMA_VERSION or data["project_id"] != self.project_id
                    or data["speaker_id"] != self.speaker_id or type(data["revision"]) is not int
                    or data["revision"] < 1 or not isinstance(data["cards"], list)):
                raise ReferenceCardError("参考卡片索引格式或归属无效；原文件未修改。")
            ids = set()
            for card in data["cards"]:
                self._validate_card(card)
                if card["id"] in ids:
                    raise ReferenceCardError("参考卡片索引包含重复 ID。")
                ids.add(card["id"])
            return copy.deepcopy(data)
        except (OSError, KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, ReferenceCardError):
                raise
            raise ReferenceCardError("参考卡片索引无法读取，原文件未修改：" + str(exc)) from exc

    def get(self, card_id):
        safe_id(card_id, "卡片 ID")
        for card in self.load()["cards"]:
            if card["id"] == card_id:
                return card
        raise ReferenceCardError("参考卡片不存在或已移除。")

    def resolve_audio(self, card, *, verify_hash=True):
        self._validate_card(card)
        path = self._audio_path(card)
        if not path.is_file() or not path.stat().st_size:
            raise ReferenceCardError("项目内参考卡片音频缺失：" + str(path))
        if verify_hash and file_hash(path) != card["audio_sha256"]:
            raise ReferenceCardError("项目内参考卡片音频已改变，SHA-256 不一致。")
        return path

    def _revision(self, expected):
        if type(expected) is not int or expected < 0:
            raise ReferenceCardConflict("请提供已读取的参考卡片修订。")
        current = self.load()
        if current["revision"] != expected:
            raise ReferenceCardConflict("参考卡片已在另一窗口更新；请刷新后再保存。")
        return current

    @project_writer('self', 'project')
    def save_card(self, *, name, prompt_text, prompt_lang, source_audio, expected_revision,
                  card_id="", expected_card_revision=None, gsv_version=None, cancelled=None, write_guard=None):
        name, prompt_text, prompt_lang = _string(name, "卡片名称"), _string(prompt_text, "准确对应的参考文本"), _language(prompt_lang)
        _guard(write_guard)
        if expected_card_revision is not None and (type(expected_card_revision) is not int or expected_card_revision < 1):
            raise ReferenceCardConflict("参考卡片内容修订无效。")
        with _lock(self.path):
            current = self._revision(expected_revision)
            previous = next((row for row in current["cards"] if row["id"] == card_id), None)
            if card_id and previous is None:
                raise ReferenceCardConflict("编辑的参考卡片已移除，未创建同 ID 新卡片。")
            if previous and expected_card_revision is not None and previous["card_revision"] != expected_card_revision:
                raise ReferenceCardConflict("参考卡片内容已更新，请刷新后再编辑。")
        identifier = safe_id(card_id, "卡片 ID") if card_id else uuid.uuid4().hex
        source = Path(source_audio).resolve()
        if not source.is_file() or source.stat().st_size < 1:
            raise ReferenceCardError("请选择存在且非空的参考音频。")
        if source.stat().st_size > MAX_REFERENCE_BYTES:
            raise ReferenceCardError("参考音频超过64MB，请选择3～10秒短音频。")
        # Editing text/label on the unchanged managed file does not duplicate
        # its audio, while replacing audio always creates a new resource ID.
        reusable = previous and source == self._audio_path(previous)
        copied = None
        temporary = None
        try:
            if reusable:
                checked = validate_reference_audio(source, ffmpeg_path=self.ffmpeg_path, gsv_version=gsv_version,
                    cancelled=cancelled, expected_sha256=previous["audio_sha256"])
                destination = source
            else:
                suffix = source.suffix
                if suffix and not re.fullmatch(r"\.[A-Za-z0-9]{1,12}", suffix):
                    raise ReferenceCardError("参考音频扩展名不能安全保存。")
                resource_dir = contained_path(self.root, self.root / "assets" / identifier)
                resource_dir.mkdir(parents=True, exist_ok=True)
                resource_id = uuid.uuid4().hex
                destination = resource_dir / (resource_id + suffix)
                temporary = resource_dir / ("." + resource_id + ".part" + suffix)
                before = source.stat()
                copied_bytes = 0
                with source.open("rb") as original, temporary.open("xb") as target:
                    while True:
                        if cancelled and cancelled():
                            raise ReferenceCardError("参考卡片保存已取消，原有卡片保持不变。")
                        chunk = original.read(1024 * 1024)
                        if not chunk:
                            break
                        copied_bytes += len(chunk)
                        if copied_bytes > MAX_REFERENCE_BYTES:
                            raise ReferenceCardError("复制期间参考音频超过64MB，未保存卡片。")
                        target.write(chunk)
                    target.flush()
                    os.fsync(target.fileno())
                after = source.stat()
                if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    raise ReferenceCardError("复制期间源参考音频发生改变，请重新保存。")
                checked = validate_reference_audio(temporary, ffmpeg_path=self.ffmpeg_path, gsv_version=gsv_version,
                    cancelled=cancelled, work_dir=resource_dir)
                if checked["sha256"] != file_hash(source):
                    raise ReferenceCardError("源参考音频与项目副本 SHA-256 不一致。")
                # 副本已通过 SHA-256 校验、目标名是新 uuid；只对瞬时句柄拒绝重试。
                retry_on_transient_handle(lambda: os.rename(str(temporary), str(destination)))
                temporary = None
                copied = destination
            now = utc_now()
            card = {"id": identifier, "card_revision": previous["card_revision"] + 1 if previous else 1,
                    "project_id": self.project_id, "speaker_id": self.speaker_id,
                    "name": name, "prompt_text": prompt_text, "prompt_lang": prompt_lang,
                    "audio_path": destination.relative_to(self.project).as_posix(),
                    "audio_sha256": checked["sha256"], "duration_seconds": checked["duration_seconds"],
                    "created_at": previous["created_at"] if previous else now, "updated_at": now}
            self._validate_card(card)
            with _lock(self.path):
                # 整份索引的「读修订→加/换卡片→写回 +1」必须在跨进程独占租约里完成：
                # 只靠进程内 RLock 时，另一个进程能读到同一修订号并写出同样的 +1，
                # 静默盖掉对方刚保存的卡片（E2）。
                with exclusive_store_lease(self.path):
                    current = self._revision(expected_revision)
                    _guard(write_guard)
                    if cancelled and cancelled():
                        raise ReferenceCardError("参考卡片保存已取消，原有卡片保持不变。")
                    current["cards"] = [card if row["id"] == identifier else row for row in current["cards"]]
                    if previous is None:
                        current["cards"].append(card)
                    current["revision"] += 1
                    write_json(self.path, current)
            copied = None
            result = copy.deepcopy(current)
            result["saved_card_id"] = identifier
            return result
        except ProjectBusyError as exc:
            # 独占租约拿不到：这是「另一个程序正在改」的显式冲突，不是卡片内容错误。
            raise ReferenceCardConflict(_CARDS_BUSY) from exc
        except (OSError, ValueError, TypeError) as exc:
            if isinstance(exc, ReferenceCardError):
                raise
            raise ReferenceCardError("参考卡片保存失败，原有有效卡片保留：" + str(exc)) from exc
        finally:
            if temporary is not None and temporary.exists():
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    # 清理被瞬时句柄占用不得盖掉参考卡片保存的真实失败。
                    pass
            if copied is not None and copied.exists():
                # A replace might have committed before a later storage error.
                # Never remove a resource referenced by the on-disk index.
                try:
                    referenced = any(row.get("audio_path") == copied.relative_to(self.project).as_posix()
                                     for row in read_json(self.path).get("cards", [])) if self.path.is_file() else False
                except (OSError, ValueError, TypeError):
                    referenced = True  # Preserve uncertain resources for recovery.
                if not referenced:
                    try:
                        copied.unlink()
                    except OSError:
                        # 同一形态：清理被瞬时句柄占用（WinError 32/5）时，裸 unlink 会抛出
                        # 覆盖掉上面真正要报的 ReferenceCardError/OSError（E4）。宁可留下这份
                        # 已校验的孤儿副本（无任何索引引用，后续不会当成卡片），也不隐瞒真因。
                        pass

    @project_writer('self', 'project')
    def remove_card(self, card_id, *, expected_revision, write_guard=None):
        safe_id(card_id, "卡片 ID")
        _guard(write_guard)
        with _lock(self.path):
            try:
                with exclusive_store_lease(self.path):
                    current = self._revision(expected_revision)
                    if not any(row["id"] == card_id for row in current["cards"]):
                        raise ReferenceCardConflict("参考卡片已移除，请刷新列表。")
                    _guard(write_guard)
                    current["cards"] = [row for row in current["cards"] if row["id"] != card_id]
                    current["revision"] += 1
                    try:
                        write_json(self.path, current)
                    except (OSError, ValueError, TypeError) as exc:
                        raise ReferenceCardError("移除参考卡片失败，原有记录保留：" + str(exc)) from exc
                    return current
            except ProjectBusyError as exc:
                raise ReferenceCardConflict(_CARDS_BUSY) from exc

    def provenance(self, card, *, current_reference=None, current_text=None, current_language=None):
        self._validate_card(card)
        reference = self._audio_path(card)
        deviated = ((current_reference is not None and Path(current_reference).resolve() != reference)
                    or current_text is not None and current_text != card["prompt_text"]
                    or current_language is not None and current_language != card["prompt_lang"])
        return {key: copy.deepcopy(card[key]) for key in ("id", "card_revision", "project_id", "speaker_id", "name",
                "audio_path", "audio_sha256", "prompt_text", "prompt_lang")} | {"deviated": bool(deviated)}
