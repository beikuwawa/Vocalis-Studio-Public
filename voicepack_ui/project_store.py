"""Local project structure and recent-project persistence.

The phase-two lyrics workflow preserves source workbooks; it does not parse
War Thunder trigger rows or infer any game file names.
"""

from __future__ import annotations

import json
import copy
import hashlib
import os
import re
import shutil
import tempfile
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from PySide6.QtCore import QStandardPaths
from voicepack_backend.project_paths import (COMPACT_PROFILE, LAND_LYRICS_TEMPLATE, ProjectPaths, ProjectPathError,
    descriptor_v2, project_identity, project_descriptor_path, speaker_resource_name)
from voicepack_backend.project_access import (ProjectBusyError, file_lease, project_writer)

from voicepack_backend.storage import retry_on_transient_handle


SCHEMA_VERSION = 2
TEMPLATE_NAME = LAND_LYRICS_TEMPLATE
TEMPLATE_PATH = Path(__file__).parent / "assets" / TEMPLATE_NAME
INVALID_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"} | {
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)
}

LEGACY_LANGUAGES = {
    "简体中文": "zh", "繁體中文": "zh", "中文": "zh", "zh": "zh",
    "English": "en", "英语": "en", "en": "en",
    "日本語": "jp", "日语": "jp", "jp": "jp",
}


def canonical_language(value: str) -> str:
    """Normalize known UI labels while preserving custom languages verbatim."""
    clean = value.strip()
    return LEGACY_LANGUAGES.get(clean, clean)


class ProjectError(ValueError):
    """A project cannot be created, imported, or reopened as requested."""


@dataclass
class ProjectDraft:
    category: str | None = None
    name: str = ""
    parent_dir: Path = field(default_factory=lambda: default_project_parent())
    language: str = ""
    speakers: list[str] | list[dict[str, str]] = field(default_factory=list)
    lyrics_mode: str | None = None  # "file" or "later" for land projects
    lyrics_source: Path | None = None
    workflow: str = "gsv"
    # 封面：服务层已归一化好的 PNG 字节（None = 不带封面）。存字节而不是路径，
    # 是为了让「校验失败就不建项目」这件事留在服务层报错、不落到暂存清理里。
    cover_png: bytes | None = None
    tts_engine: str | None = None
    default_speaker_id: str | None = None
    speaker_imports: dict = field(default_factory=dict)


@dataclass
class ToolProjectDraft:
    """The short tool workflow never asks for a model/speaker or workbook."""
    category: str | None = None
    name: str = ""
    parent_dir: Path = field(default_factory=lambda: default_project_parent())
    language: str = "zh"


@dataclass(frozen=True)
class RecentProject:
    path: Path
    config: dict
    last_opened_at: datetime | None
    error: str = ""


def default_project_parent(settings_store=None) -> Path:
    """Read the one application preference; never alter any existing project."""
    if settings_store is None:
        from voicepack_backend.app_settings import AppSettingsStore
        settings_store = AppSettingsStore()
    return settings_store.default_project_parent()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _atomic_json_write(path: Path, payload: dict) -> None:
    from voicepack_backend.project_access import write_scope_for
    with write_scope_for(path):
        _atomic_json_write_unlocked(path, payload)


def _atomic_json_write_unlocked(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", suffix=".tmp", prefix=f".{path.name}-",
            dir=path.parent, delete=False,
        ) as handle:
            temp_path = Path(handle.name)
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        retry_on_transient_handle(lambda: os.replace(temp_path, path))
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                # 清理被瞬时句柄占用不得盖掉换入的真实失败。
                pass


def _safe_relative_path(value: str, root: Path) -> Path:
    if not isinstance(value, str):
        raise ProjectError("项目配置包含无效的相对路径。")
    relative = Path(value)
    if relative.is_absolute() or not value or ".." in relative.parts:
        raise ProjectError("项目配置包含无效的相对路径。")
    resolved = (root / relative).resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise ProjectError("项目配置包含越界路径。")
    return resolved


def _display_name(name: str) -> str:
    clean = name.strip()
    if not clean:
        raise ProjectError("请输入项目名称。")
    if clean in {".", ".."} or INVALID_NAME_CHARS.search(clean) or clean.endswith((" ", ".")):
        raise ProjectError("项目名称包含 Windows 不允许的字符或结尾。")
    if clean.split(".")[0].upper() in RESERVED_NAMES:
        raise ProjectError("该项目名称是 Windows 保留名称，请更换。")
    if len(clean) > 100:
        raise ProjectError("项目名称不能超过 100 个字符。")
    return clean


def validate_project_name(name: str, parent: Path) -> str:
    clean = _display_name(name)
    if parent.exists() and not parent.is_dir():
        raise ProjectError("保存位置不是文件夹。")
    if parent.is_dir():
        try:
            if any(item.name.casefold() == clean.casefold() for item in parent.iterdir()):
                raise ProjectError("该保存位置已有同名项目或文件夹。")
        except OSError as exc:
            raise ProjectError(f"无法读取保存位置：{exc}") from exc
    return clean


def validate_xlsx(path: Path) -> None:
    if path.suffix.lower() != ".xlsx" or not path.is_file():
        raise ProjectError("请选择存在的 .xlsx 台词表。")
    try:
        with zipfile.ZipFile(path) as workbook:
            names = set(workbook.namelist())
            if "[Content_Types].xml" not in names or "xl/workbook.xml" not in names:
                raise ProjectError("所选文件不是有效的 .xlsx 工作簿。")
            if workbook.testzip() is not None:
                raise ProjectError("所选 .xlsx 文件已损坏。")
    except (OSError, EOFError, RuntimeError, zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
        raise ProjectError(f"无法读取 .xlsx 台词表：{exc}") from exc


def validate_draft(draft: ProjectDraft) -> tuple[str, Path, list]:
    if draft.workflow not in {"gsv", "tools"}:
        raise ProjectError("项目工作流不受支持。")
    if draft.category not in {"air", "land"}:
        raise ProjectError("请选择空战或陆战类别。")
    parent = Path(draft.parent_dir).expanduser()
    if not parent.is_absolute():
        raise ProjectError("请选择完整的项目保存路径。")
    name = validate_project_name(draft.name, parent)
    if not draft.language.strip():
        raise ProjectError("请选择或填写制作语种。")
    if draft.tts_engine is not None and (draft.workflow != "gsv" or draft.tts_engine != "gpt_sovits"):
        raise ProjectError("项目使用的本地 TTS 无效。")
    speakers = ["音频"] if draft.workflow == "tools" else draft.speakers
    if speakers and isinstance(speakers[0], dict):
        from voicepack_backend.version_policy import KNOWN_VERSIONS
        rows = []
        ids = set()
        for entry in speakers:
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
                raise ProjectError("项目说话人资料无效。")
            identifier = entry.get("id")
            if (not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier)
                    or identifier in ids):
                raise ProjectError("项目说话人 ID 无效或重复。")
            ids.add(identifier)
            row = {"id": identifier, "name": entry["name"].strip()}
            if draft.tts_engine is not None:
                if entry.get("model_training_version") not in KNOWN_VERSIONS:
                    raise ProjectError(f"请选择说话人「{row['name']}」的模型训练版本。")
                row["model_training_version"] = entry["model_training_version"]
            elif "model_training_version" in entry:
                raise ProjectError("尚未选择本地 TTS，不能保存模型训练版本。")
            rows.append(row)
        speakers = rows
        names = [row["name"] for row in rows]
    else:
        if draft.tts_engine is not None or any(not isinstance(entry, str) for entry in speakers):
            raise ProjectError("本地 TTS 预选需要完整的说话人资料。")
        names = speakers = [speaker.strip() for speaker in speakers]
    if not names or any(not name for name in names):
        raise ProjectError("请至少填写一位说话人，且名称不能为空。")
    if len({name.casefold() for name in names}) != len(names):
        raise ProjectError("同一项目内的说话人名称不能重复。")
    if draft.category == "land" and draft.workflow != "tools":
        if draft.default_speaker_id is not None and (not isinstance(draft.default_speaker_id, str)
                or draft.default_speaker_id not in {entry["id"] for entry in speakers if isinstance(entry, dict)}):
            raise ProjectError("请选择本项目的一位说话人作为空白条目的默认说话人。")
        if draft.lyrics_mode == "file":
            if draft.lyrics_source is None:
                raise ProjectError("请选择已填写的 .xlsx 台词表。")
            validate_xlsx(Path(draft.lyrics_source))
        elif draft.lyrics_mode != "later":
            raise ProjectError("请选择陆战台词表的处理方式。")
    return name, parent, speakers


def _import_speaker_assets(stage, config, speaker_id, selection):
    from voicepack_backend.bundles import V5_VERSIONS
    from voicepack_backend.reference_cards import ReferenceCardStore
    from voicepack_backend.synthesis_draft import AudioDraftStore, V5AudioDraftStore
    from voicepack_backend.tool_paths import get_tool_paths

    project_id = config["project_id"]
    speaker = next(row for row in config["speakers"] if row["id"] == speaker_id)
    version = speaker.get("model_training_version")
    reference = None
    if selection.get("card_id"):
        source = selection["source"]
        original = ReferenceCardStore(source["path"], source["project_id"], source["speaker_id"])
        card = original.get(selection["card_id"])
        library = ReferenceCardStore(stage, project_id, speaker_id, ffmpeg_path=get_tool_paths().export_ffmpeg)
        saved = library.save_card(name=card["name"], prompt_text=card["prompt_text"],
                                  prompt_lang=card["prompt_lang"], source_audio=original.resolve_audio(card, verify_hash=False),
                                  expected_revision=0, gsv_version=version)
        copied = next(row for row in saved["cards"] if row["id"] == saved["saved_card_id"])
        if copied["audio_sha256"] != card["audio_sha256"]:
            raise ProjectError(f"{speaker['name']}：来源参考卡的音频已改变，请刷新来源或不带入参考卡。")
        reference = {"ref_audio_path": str(library.resolve_audio(copied, verify_hash=False)),
                     "prompt_text": copied["prompt_text"], "prompt_lang": copied["prompt_lang"],
                     "reference_card_selection": {"card_id": copied["id"], "card_revision": copied["card_revision"]}}

    language = config["language"]
    if selection.get("pair") or (reference and version not in V5_VERSIONS):
        store = AudioDraftStore(stage, project_id, speaker_id)
        settings, revision = store.load(language)
        if selection.get("pair"):
            settings.setdefault("external_models", {})[version] = selection["pair"]
        if reference and version not in V5_VERSIONS:
            settings.update(reference)
        store.save(settings, revision)
    if reference and version in V5_VERSIONS:
        store = V5AudioDraftStore(stage, project_id, speaker_id)
        settings, revision = store.load({"zh": "all_zh", "jp": "all_ja", "ja": "all_ja"}.get(language, language))
        settings["selected_version"] = version
        settings["profiles"][version].update(reference)
        store.save(settings, revision)


class ProjectStore:
    def __init__(self, recent_index: Path | None = None, *, settings_store=None) -> None:
        if settings_store is None:
            from voicepack_backend.app_settings import AppSettingsStore
            settings_store = AppSettingsStore()
        self.settings_store = settings_store
        self._default_recent_index = recent_index is None
        self._legacy_recent_index = None
        if recent_index is None:
            from voicepack_backend.application_paths import get_app_paths
            recent_index = get_app_paths().data_dir / "recent_projects.json"
            old_directory = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
            if old_directory:
                legacy = Path(old_directory) / "recent_projects.json"
                if legacy.resolve() != recent_index.resolve():
                    self._legacy_recent_index = legacy
        self.recent_index = Path(recent_index)
        # 显示场景的描述符缓存：{路径文本: ((mtime_ns, size), config)}。打开/迁移等
        # 实时语义路径不走缓存（load_project 默认分支）；写入成功后主动失效，
        # 外部改动靠 mtime 失配失效。打开项目时刷新最近列表曾对每个项目整读一遍
        # 描述符并做全部校验（~100ms/个），这是打开卡顿的重复 IO 大头（2026-10-25 剖析）。
        self._display_cache: dict = {}

    def _recent_read_path(self) -> Path:
        # Compatibility reads are bounded to this application's former index.
        # Existing new data always wins, including malformed data; never scan
        # or write into AppData as a fallback.
        if (not self.recent_index.exists() and self._legacy_recent_index is not None
                and self._legacy_recent_index.is_file()):
            return self._legacy_recent_index
        return self.recent_index

    #: 最近项目索引的跨进程锁名（与项目根租约分开：同一目录里两种含义的闸不能互相顶掉）
    RECENT_INDEX_LOCK = ".vocalis-recent-index.lock"

    def _recent_lock(self, *, create: bool = True):
        """读-改-写整段持的独占租约（B3-2）。

        这份索引是「整表读出→改→整表写回」，两个进程各写各的时，后写者会把前者的记录
        整表抹掉——丢的是用户的最近项目。锁必须**覆盖到写完成**，只锁写那一步没有意义。
        拿不到锁立即报错、不自旋（不阻塞 GUI），也不静默跳过（不假装写成功）。

        `create=False` 给「读不到就算了」的入口（移除一项）：没有索引目录就没有可改的
        东西，不该顺手在磁盘上建一个空目录。
        """
        directory = self.recent_index.parent
        if self._default_recent_index:
            from voicepack_backend.application_paths import get_app_paths
            get_app_paths().ensure_directory(directory)
        elif create:
            directory.mkdir(parents=True, exist_ok=True)
        return file_lease(directory, lock_name=self.RECENT_INDEX_LOCK)

    def _write_recent_index(self, payload: dict) -> None:
        if self._default_recent_index:
            from voicepack_backend.application_paths import get_app_paths
            get_app_paths().ensure_directory(self.recent_index.parent)
        _atomic_json_write(self.recent_index, payload)

    def create_tool_project(self, draft: ToolProjectDraft) -> Path:
        return self.create_project(ProjectDraft(category=draft.category, name=draft.name,
            parent_dir=draft.parent_dir, language=draft.language, workflow="tools"))

    def create_project(self, draft: ProjectDraft, *, layout_version: int = 2,
                       storage_profile: str | None = COMPACT_PROFILE) -> Path:
        if layout_version not in (1, 2):
            raise ProjectError("不支持的项目目录版本")
        if storage_profile not in (None, COMPACT_PROFILE):
            raise ProjectError("不支持的项目存储配置")
        storage_profile = storage_profile if layout_version == 2 else None
        name, parent, speakers = validate_draft(draft)
        stage: Path | None = None
        try:
            parent.mkdir(parents=True, exist_ok=True)
            # Check again immediately before creation, including Windows case folding.
            validate_project_name(name, parent)
            stage = Path(tempfile.mkdtemp(prefix=".voicepack-creating-", dir=parent))
            speaker_data = []
            for entry in speakers:
                row = dict(entry) if isinstance(entry, dict) else {"id": uuid.uuid4().hex, "name": entry}
                speaker_id, speaker = row["id"], row["name"]
                from voicepack_backend.project_paths import speaker_path
                if draft.workflow == "tools":
                    row["role"] = "tool_audio_owner"
                if storage_profile:
                    row["resource_dir"] = speaker_resource_name(speaker,
                        (entry["resource_dir"] for entry in speaker_data))
                speaker_data.append(row)
                address_config = {"layout_version": layout_version, "storage_profile": storage_profile,
                                  "speakers": speaker_data}
                dataset = speaker_path(stage, speaker_id, "dataset", layout=layout_version,
                                       descriptor=address_config).relative_to(stage)
                models = speaker_path(stage, speaker_id, "models", layout=layout_version,
                                      descriptor=address_config).relative_to(stage)
                if draft.workflow != "tools":
                    (stage / dataset).mkdir(parents=True)
                    (stage / models).mkdir(parents=True)
                row.update(dataset_path=dataset.as_posix(), models_path=models.as_posix())

            if draft.workflow == "tools":
                lyrics = {"status": "tool_slots"}
            elif draft.category == "air":
                lyrics = {"status": "builtin_pending"}
            else:
                lyrics_dir = stage / ("lyrics" if layout_version == 1 else "台词/导入原表")
                lyrics_dir.mkdir(parents=True)
                if draft.lyrics_mode == "file":
                    shutil.copy2(Path(draft.lyrics_source), lyrics_dir / "source.xlsx")
                    lyrics = {"status": "pending_parse", "source_path": (lyrics_dir / "source.xlsx").relative_to(stage).as_posix(),
                              "original_filename": Path(draft.lyrics_source).name,
                              "speaker_id": draft.default_speaker_id or speaker_data[0]["id"],
                              "language": canonical_language(draft.language)}
                else:
                    template_file = lyrics_dir / TEMPLATE_NAME
                    if TEMPLATE_PATH.is_file():
                        shutil.copy2(TEMPLATE_PATH, template_file)
                    else:
                        from voicepack_backend.land_lyrics import load_default_land_template, write_land_workbook
                        try:
                            write_land_workbook(template_file, load_default_land_template())
                        except ValueError as exc:
                            raise ProjectError(f"Vocalis 适配台词表生成失败：{exc}") from exc
                    lyrics = {"status": "pending_import",
                              "template_path": template_file.relative_to(stage).as_posix()}
                if draft.default_speaker_id:
                    lyrics["default_speaker_id"] = draft.default_speaker_id
                if draft.lyrics_mode == "file":
                    aliases = {}
                    for entry in draft.speakers:
                        if not isinstance(entry, dict) or not entry.get("source_speaker_name"):
                            continue
                        source_name = entry["source_speaker_name"]
                        if not isinstance(source_name, str):
                            raise ProjectError("台词表的原说话人名称无效。")
                        source_name = source_name.strip()
                        if source_name and source_name != entry["name"].strip():
                            if source_name in aliases:
                                raise ProjectError(f"台词表说话人「{source_name}」对应了两位项目说话人。")
                            aliases[source_name] = entry["id"]
                    if aliases:
                        lyrics["speaker_mapping"] = aliases

            # 描述符位置先算出来：封面跟着它所在的那一侧（精简项目 = info/cover.png，
            # 旧版 = 根目录 cover.png），两套布局各自自洽。
            descriptor = stage / ("info/project.json" if storage_profile else "project.json")
            cover = None
            if draft.cover_png:
                cover_file = descriptor.parent / "cover.png"
                cover_file.parent.mkdir(parents=True, exist_ok=True)
                cover_file.write_bytes(draft.cover_png)
                cover = {"path": cover_file.relative_to(stage).as_posix(),
                         "sha256": hashlib.sha256(draft.cover_png).hexdigest(),
                         "added_at": _now()}
            config = {"schema_version": SCHEMA_VERSION, "project_id": uuid.uuid4().hex,
                      "layout_version": layout_version, "recorded_root": str((parent / name).resolve()), "category": draft.category,
                      "name": name, "language": canonical_language(draft.language),
                      "speakers": speaker_data, "lyrics": lyrics, "created_at": _now()}
            if draft.tts_engine:
                config["tts_engine"] = draft.tts_engine
            if storage_profile:
                config["storage_profile"] = storage_profile
            if draft.workflow == "tools":
                config["workflow"] = "tools"
            if cover:
                config["cover"] = cover
            config = descriptor_v2(stage, config)
            _atomic_json_write(descriptor, config)
            self._display_cache.pop(str(descriptor), None)
            if layout_version == 2:
                from voicepack_backend.project_layout_description import project_readme
                description = project_readme(config)
                if draft.workflow == "tools":
                    description += "\n工具项目：导入、编辑和导出音频，不要求安装GSV或训练模型。\n内部“音频”归属用于维护项目资源；台词正文保持用户填写内容。\n"
                (stage / "项目说明.txt").write_text(description, encoding="utf-8")
            # Include the project-wide side file and required export root in the
            # same creation transaction. Paths remain relative after rename.
            from voicepack_backend.export_settings import ExportSettingsStore
            ExportSettingsStore(stage).ensure(keep_source_loudness=draft.workflow == "tools")
            if draft.speaker_imports:
                from voicepack_backend.project_paths import project_record
                for speaker_id, selection in draft.speaker_imports.items():
                    _import_speaker_assets(stage, config, speaker_id, selection)
                owner = draft.default_speaker_id or speaker_data[0]["id"]
                chosen = draft.speaker_imports.get(owner, {})
                if chosen.get("pair") and chosen.get("card_id"):
                    _atomic_json_write(project_record(stage, "workspace_navigation.json"),
                                       {"schema_version": 1, "project_id": config["project_id"],
                                        "speaker_id": owner, "page": "production"})
            from voicepack_backend import audio_state_migration
            audio_state_migration.ensure(stage)
            destination = parent / name
            validate_project_name(name, parent)
            # 新建项目的最后一步，与 publish_extracted 那类 B 类排除不同：上面刚复查过
            # 目标不存在，os.rename 要么整体成功要么整体失败、不部分移动，失败则下面
            # finally 清掉 staging——杀软/索引器的瞬时句柄占用（WinError 32/5/33）值得
            # 重试，耗尽后抛的仍是原始异常，finally 语义不变。上游同名场景的
            # publish_new_directory 由 air_distribution/project_migration 继续使用。
            retry_on_transient_handle(lambda: stage.rename(destination))
            stage = None
            return destination
        except (OSError, shutil.Error) as exc:
            raise ProjectError(f"创建项目失败：{exc}") from exc
        finally:
            if stage is not None and stage.resolve().parent == parent.resolve():
                shutil.rmtree(stage, ignore_errors=True)

    def load_project(self, project_dir: Path, *, for_display: bool = False) -> dict:
        root = Path(project_dir)
        if for_display:
            cached = self._cached_display_config(root)
            if cached is not None:
                return cached
        config = self._load_project_verified(root)
        if for_display:
            self._store_display_config(root, config)
        return config

    def _cached_display_config(self, root: Path) -> dict | None:
        """显示缓存的命中读取；描述符缺失/变化时返回 None 走全量校验。

        返回深拷贝：卡片/概览会改 config，共享底 dict 会把展示层改动漏进缓存。
        """
        try:
            descriptor = project_descriptor_path(root, must_exist=True)
            stat = descriptor.stat()
        except (OSError, ValueError, ProjectError):
            return None
        entry = self._display_cache.get(str(descriptor))
        if entry is not None and entry[0] == (stat.st_mtime_ns, stat.st_size):
            return copy.deepcopy(entry[1])
        return None

    def _store_display_config(self, root: Path, config: dict) -> None:
        try:
            descriptor = project_descriptor_path(root, must_exist=True)
            stat = descriptor.stat()
        except (OSError, ValueError, ProjectError):
            return
        self._display_cache[str(descriptor)] = ((stat.st_mtime_ns, stat.st_size), copy.deepcopy(config))

    def _load_project_verified(self, root: Path) -> dict:
        try:
            with project_descriptor_path(root, must_exist=True).open("r", encoding="utf-8-sig") as handle:
                config = json.load(handle)
        except ProjectPathError as exc:
            # 描述符入口本身不合法（缺失／双入口共存／不是普通文件）同样只是「这个项目
            # 打不开」，得走 ProjectError 契约让最近列表按 error 降级，而不是把整张列表崩掉。
            # 文案逐字保留：双入口那条是必须原样呈给用户的红线，不折进「无法打开项目配置」。
            raise ProjectError(str(exc)) from exc
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            # ANSI/UTF-16 存过的 project.json 会抛 UnicodeDecodeError；它不属于
            # JSONDecodeError，但同样只是“这个项目打不开”，不能让整个最近项目列表崩掉。
            raise ProjectError(f"无法打开项目配置：{exc}") from exc
        if not isinstance(config, dict) or config.get("schema_version") not in (1, SCHEMA_VERSION):
            raise ProjectError("项目配置版本不受支持。")
        try:
            ProjectPaths(root, config)
        except (ValueError, OSError) as exc:
            raise ProjectError(str(exc)) from exc
        if config.get("category") not in {"air", "land"} or not isinstance(config.get("name"), str):
            raise ProjectError("项目配置缺少类别或名称。")
        workflow = config.get("workflow", "gsv")
        if workflow not in {"gsv", "tools"}:
            raise ProjectError("项目工作流不受支持，未当作普通项目打开。")
        if not isinstance(config.get("language"), str) or not config["language"].strip() or not isinstance(config.get("speakers"), list):
            raise ProjectError("项目配置缺少语种或说话人。")
        if not config["speakers"] or not isinstance(config.get("lyrics"), dict):
            raise ProjectError("项目配置缺少台词状态。")
        speaker_ids = set()
        for speaker in config["speakers"]:
            if (not isinstance(speaker, dict) or not isinstance(speaker.get("id"), str)
                    or not isinstance(speaker.get("name"), str)):
                raise ProjectError("项目配置中的说话人无效。")
            from voicepack_backend.storage import safe_id
            try:
                identifier = safe_id(speaker["id"], "说话人 ID")
            except ValueError as exc:
                raise ProjectError(str(exc)) from exc
            if identifier.casefold() in speaker_ids or not speaker["name"].strip():
                raise ProjectError("项目说话人 ID 重复或名称为空。")
            speaker_ids.add(identifier.casefold())
            for key in ("dataset_path", "models_path"):
                address = _safe_relative_path(speaker.get(key, ""), root)
                if workflow != "tools" and not address.is_dir():
                    raise ProjectError("项目中的说话人目录缺失。")
        if workflow == "tools" and (len(config["speakers"]) != 1
                or config["speakers"][0].get("role") != "tool_audio_owner"):
            raise ProjectError("工具项目缺少有效的内部音频归属。")
        lyrics = config["lyrics"]
        status = lyrics.get("status")
        if workflow == "tools" and status != "tool_slots":
            raise ProjectError("工具项目的音频槽位状态无效。")
        if workflow != "tools" and config["category"] == "air" and status != "builtin_pending":
            raise ProjectError("空战项目的台词状态无效。")
        if workflow != "tools" and config["category"] == "land" and status not in {"pending_import", "pending_parse"}:
            raise ProjectError("陆战项目的台词状态无效。")
        required_path = "template_path" if status == "pending_import" else "source_path" if status == "pending_parse" else None
        if required_path and not _safe_relative_path(lyrics.get(required_path, ""), root).is_file():
            raise ProjectError("项目中的台词表文件缺失。")
        for key in ("source_path", "template_path"):
            if key in lyrics:
                _safe_relative_path(lyrics[key], root)
        try:
            ProjectPaths(root, config)
            identity = project_identity(root, config)
        except (ValueError, OSError) as exc:
            raise ProjectError(str(exc)) from exc
        if config.get("schema_version") == 2 and not config.get("project_id"):
            raise ProjectError("项目描述缺少项目 ID，不能当作新项目。")
        # A read-only view supplies legacy identity to drafts without rewriting
        # project.json. An explicit metadata upgrade persists the same identity.
        return {**config, "project_id": identity}

    def upgrade_descriptor(self, project_dir: Path) -> dict:
        from voicepack_backend.annotations import _lock
        root = Path(project_dir).resolve()
        descriptor = project_descriptor_path(root, must_exist=True)
        with _lock(descriptor):
            config = self.load_project(root)
            updated = descriptor_v2(root, config)
            _atomic_json_write(descriptor, updated)
            self._display_cache.pop(str(descriptor), None)
            return updated

    def recent_config(self, path: Path, project_id: str) -> dict:
        """仅取已登记位置的展示描述，浏览时不改变打开记录。"""
        if any(root == path for root, _ in self._read_recent_entries()):
            config = self.load_project(path, for_display=True)
            if config["project_id"] == project_id:
                return config
        raise ProjectError("最近项目已移出列表或身份已改变，请刷新。")

    def locations_for_id(self, project_id: str) -> list[Path]:
        locations = []
        for path, _ in self._read_recent_entries():
            try:
                # 身份比对走 mtime 指纹缓存读（for_display）：project_id 的任何改动
                # 必然伴随描述符写入/mtime 变化，缓存自动失效；打开项目时这里对
                # 最近列表逐条全量校验曾是纯重复 IO（2026-10-25 静态复核实测 ~115ms）。
                if self.load_project(path, for_display=True).get("project_id") == project_id:
                    locations.append(path)
            except ProjectError:
                continue
        return locations

    def relocated(self, old_path: Path, new_path: Path, expected_id: str) -> dict:
        """Register a user-selected location; never copy, merge, or mutate it."""
        config = self.load_project(new_path)
        if config["project_id"] != expected_id:
            raise ProjectError("所选目录是另一个项目，ID 不匹配；未更改最近项目。")
        self.record_opened(new_path, config=config)
        return config

    @project_writer('project_dir')
    def import_lyrics(self, project_dir: Path, source: Path, *, apply_texts=None, speaker_id=None) -> dict:
        root = Path(project_dir)
        config = self.load_project(root)
        if config["category"] != "land" or config["lyrics"].get("status") != "pending_import":
            raise ProjectError("该项目当前不能补导入台词表。")
        if source.suffix.lower() != ".xlsx" or not source.is_file():
            raise ProjectError("请选择存在的 .xlsx 台词表。")
        from voicepack_backend.project_paths import lyrics_directory
        lyrics_dir = lyrics_directory(root)
        lyrics_dir.mkdir(parents=True, exist_ok=True)
        destination = lyrics_dir / "source.xlsx"
        if destination.exists():
            raise ProjectError("项目目录中已经有台词表文件，请检查后再试。")
        temporary = lyrics_dir / f".source-{uuid.uuid4().hex}.xlsx"
        try:
            shutil.copy2(source, temporary)
            validate_xlsx(temporary)
            retry_on_transient_handle(lambda: temporary.rename(destination))
            updated = dict(config)
            updated["lyrics"] = {**config["lyrics"], "status": "pending_parse",
                                 "source_path": destination.relative_to(root).as_posix(),
                                 "original_filename": source.name}
            if speaker_id:
                updated["lyrics"].update(speaker_id=speaker_id, language=config["language"])
            updated["updated_at"] = _now()
            descriptor = project_descriptor_path(root, must_exist=True)
            try:
                _atomic_json_write(descriptor, updated)
            except OSError:
                destination.unlink(missing_ok=True)
                raise
            if apply_texts is not None:
                try:
                    apply_texts(destination)
                except Exception:
                    _atomic_json_write(descriptor, config)
                    destination.unlink()
                    raise
            # 描述符写成功就主动失效显示缓存（与 create_project、save 的两个写入点同
            # 一口径）。mtime 指纹本来也能兜住，但「写完不主动失效」会让第三条写入点
            # 长期靠兜底：文件系统时间粒度粗或 size 恰好不变时就是脏读。
            self._display_cache.pop(str(descriptor), None)
            return updated
        except (OSError, shutil.Error) as exc:
            raise ProjectError(f"导入台词表失败：{exc}") from exc
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                # 清理被瞬时句柄占用不得盖掉导入失败的真实原因。
                pass

    @project_writer('project_dir')
    def rename_tool_project(self, project_dir: Path, expected_id: str, name: str) -> dict:
        config = self.load_project(project_dir)
        if config.get("project_id") != expected_id or config.get("workflow") != "tools":
            raise ProjectError("项目身份或工作流已改变，请重新选择工作台项目。")
        clean = _display_name(name)
        if clean != config["name"]:
            descriptor = project_descriptor_path(project_dir, must_exist=True)
            config = {**config, "name": clean, "updated_at": _now()}
            _atomic_json_write(descriptor, config)
            self._display_cache.pop(str(descriptor), None)
        return config

    @project_writer('project_dir')
    def set_cover(self, project_dir: Path, png_bytes: bytes | None) -> dict:
        """换掉已有项目的封面；``png_bytes=None`` 是「恢复默认」= 删掉项目内封面。

        先动文件、后写描述符，并把手里的旧字节留着：描述符写失败就把旧封面放回去。
        覆写必须可恢复（AGENTS.md），只留一半会得到「描述符指向一张没写成功的图」，
        或者反过来「文件没了、描述符还在说它有」。
        """
        root = Path(project_dir)
        config = self.load_project(root)
        descriptor = project_descriptor_path(root, must_exist=True)
        cover_file = descriptor.parent / "cover.png"
        previous = cover_file.read_bytes() if cover_file.is_file() else None
        updated = dict(config)
        if png_bytes is None:
            updated.pop("cover", None)
        else:
            updated["cover"] = {"path": cover_file.relative_to(root).as_posix(),
                                "sha256": hashlib.sha256(png_bytes).hexdigest(),
                                "added_at": _now()}
        updated["updated_at"] = _now()
        temporary = None
        try:
            if png_bytes is None:
                cover_file.unlink(missing_ok=True)
            else:
                cover_file.parent.mkdir(parents=True, exist_ok=True)
                temporary = cover_file.with_name(".cover-%s.png" % uuid.uuid4().hex)
                with temporary.open("wb") as handle:
                    handle.write(png_bytes)
                    handle.flush()
                    os.fsync(handle.fileno())
                # os.replace 而不是 Path.rename：Windows 上 rename 撞到已存在的目标会
                # 抛 FileExistsError（WinError 183），而「换封面」的目标就是已存在的封面。
                retry_on_transient_handle(lambda: os.replace(temporary, cover_file))
        except OSError as exc:
            raise ProjectError("封面写入失败：%s" % exc) from exc
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    # 清理被瞬时句柄占用不得盖掉写入失败的真实原因。
                    pass
        try:
            _atomic_json_write(descriptor, updated)
        except OSError as exc:
            if previous is None:
                cover_file.unlink(missing_ok=True)
            else:
                try:
                    cover_file.write_bytes(previous)
                except OSError:
                    # 回滚也失败：如实带上两段原因，描述符仍指向旧记录，界面按旧封面显示。
                    raise ProjectError("封面描述符写入失败，且旧封面回滚也失败：%s" % exc) from exc
            raise ProjectError("封面描述符写入失败，已恢复原封面：%s" % exc) from exc
        self._display_cache.pop(str(descriptor), None)
        return updated

    @staticmethod
    def _parse_recent_payload(payload) -> list[tuple[Path, datetime | None]]:
        """Parse one decoded index document into ordered (path, opened) pairs.

        A naive `last_opened_at` (hand-written/older tooling) is a real instant,
        not "unknown": treat it as UTC so the entry keeps its position instead of
        collapsing to None and being re-written as null on the next update.
        """
        if not isinstance(payload, dict):
            return []
        if isinstance(payload.get("entries"), list):
            raw_entries = payload["entries"]
        elif isinstance(payload.get("paths"), list):
            raw_entries = [{"path": value, "last_opened_at": None} for value in payload["paths"]]
        else:
            return []
        entries: list[tuple[Path, datetime | None]] = []
        seen: set[str] = set()
        for item in raw_entries:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                continue
            path = Path(item["path"])
            key = os.path.normcase(str(path))
            if key in seen:
                continue
            seen.add(key)
            opened: datetime | None = None
            stamp = item.get("last_opened_at")
            if isinstance(stamp, str):
                try:
                    candidate = datetime.fromisoformat(stamp)
                except ValueError:
                    pass
                else:
                    if candidate.tzinfo is None:
                        candidate = candidate.replace(tzinfo=timezone.utc)
                    opened = candidate.astimezone(timezone.utc)
            entries.append((path, opened))
        # Stable sorting retains the old MRU order for entries with no recorded time.
        earliest = datetime.min.replace(tzinfo=timezone.utc)
        entries.sort(key=lambda item: item[1] or earliest, reverse=True)
        return entries

    def _read_recent_entries(self) -> list[tuple[Path, datetime | None]]:
        try:
            with self._recent_read_path().open("r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError):
            return []
        return self._parse_recent_payload(payload)

    def _load_payload_for_update(self) -> dict | None:
        """Read the index for a read-modify-write; refuse to mask unreadable bytes.

        A missing file is an empty index. Anything present but undecodable or
        structurally invalid must abort the update: the old code degraded to an
        empty payload and wrote a one-entry index over the user's records.
        """
        try:
            text = self._recent_read_path().read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ProjectError("最近项目索引无法读取，本次记录未写入，原索引保持原样：" + str(exc)) from exc
        try:
            payload = json.loads(text)
        except ValueError as exc:
            raise ProjectError("最近项目索引内容损坏，本次记录未写入，原文件保持原样：" + str(exc)) from exc
        if not isinstance(payload, dict):
            raise ProjectError("最近项目索引格式无效，本次记录未写入，原文件保持原样。")
        for key in ("entries", "paths"):
            if key in payload and not isinstance(payload[key], list):
                raise ProjectError("最近项目索引格式无效，本次记录未写入，原文件保持原样。")
        return payload

    def list_recent_details(self, limit: int | None = 12, *, include_unavailable: bool = False) -> list[RecentProject]:
        recent: list[RecentProject] = []
        try:
            raw = json.loads(self._recent_read_path().read_text(encoding="utf-8"))
            metadata = {os.path.normcase(e["path"]): e for e in raw.get("entries", []) if isinstance(e, dict) and "path" in e}
        except (OSError, ValueError, AttributeError):
            metadata = {}
        for path, opened in self._read_recent_entries():
            try:
                recent.append(RecentProject(path, self.load_project(path, for_display=True), opened))
            except ProjectError as exc:
                if not include_unavailable:
                    continue
                entry = metadata.get(os.path.normcase(str(path)), {})
                recent.append(RecentProject(path, entry.get("descriptor", {"name": path.name,
                    "category": "unknown", "language": "", "speakers": [],
                    "project_id": entry.get("project_id", "")}), opened, str(exc)))
            if limit is not None and len(recent) >= limit:
                break
        return recent


    def list_recent(self, limit: int = 5) -> list[tuple[Path, dict]]:
        return [(entry.path, entry.config) for entry in self.list_recent_details(limit)]

    def remove_recent(self, project_dir: Path) -> bool:
        """Forget one location only; project files are never moved or deleted.

        Opening its project.json again restores it through record_opened().
        Preserve other locations (including copies with the same project ID).
        """
        key = os.path.normcase(str(Path(project_dir).resolve()))
        try:
            with self._recent_lock(create=False):
                payload = json.loads(self._recent_read_path().read_text(encoding="utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("最近项目索引须为对象")
                field = "entries" if isinstance(payload.get("entries"), list) else "paths"
                entries = payload.get(field)
                if not isinstance(entries, list):
                    raise ValueError("最近项目索引格式无效")
                remaining = []
                for entry in entries:
                    value = entry.get("path") if isinstance(entry, dict) else entry
                    if not isinstance(value, str) or os.path.normcase(str(Path(value).resolve())) != key:
                        remaining.append(entry)
                if len(remaining) == len(entries):
                    return False
                self._write_recent_index(dict(payload, **{field: remaining}))
                return True
        except ProjectBusyError as exc:
            raise ProjectError("最近项目索引正被另一个程序改写，本次移除未生效；稍后重试：" + str(exc)) from exc
        except (OSError, ValueError) as exc:
            raise ProjectError("无法从最近项目移除，原项目文件保留：" + str(exc)) from exc

    def record_opened(self, project_dir: Path, *, config: dict | None = None) -> None:
        path = Path(project_dir).resolve()
        # 调用方（open_project/relocated）手里已有刚全量校验过的 config 时直接传入：
        # 在关键路径上再全量解析一遍描述符只是重复 IO（2026-10-25 静态复核实测）。
        config = config if config is not None else self.load_project(path)
        opened_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        entries = [{"path": str(path), "project_id": config["project_id"],
                    "descriptor": {**{k: config[k] for k in ("project_id", "name", "category", "language", "speakers")},
                                   "workflow": config.get("workflow", "gsv")},
                    "last_opened_at": opened_at}]
        try:
            with self._recent_lock():
                existing = self._load_payload_for_update()
                metadata = ({os.path.normcase(e["path"]): e
                             for e in existing.get("entries", [])
                             if isinstance(e, dict) and "path" in e} if existing else {})
                for old_path, old_opened in self._parse_recent_payload(existing):
                    if os.path.normcase(str(old_path)) != os.path.normcase(str(path)):
                        entries.append({**metadata.get(os.path.normcase(str(old_path)), {}), "path": str(old_path), "last_opened_at":
                                        old_opened.isoformat(timespec="microseconds") if old_opened else None})
                self._write_recent_index({"version": 3, "entries": entries})
        except ProjectBusyError as exc:
            raise ProjectError("项目已保存，但最近项目索引正被另一个程序改写，本次记录未写入；"
                               "再打开一次该项目即可补上记录：" + str(exc)) from exc
        except OSError as exc:
            raise ProjectError(f"项目已保存，但最近项目记录写入失败：{exc}") from exc
