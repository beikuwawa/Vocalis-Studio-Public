"""Project identity and explicit resource addresses (stdlib, Python 3.9).

Reading a descriptor never writes or migrates it. Layout 1 is the historical
layout; layout 2 is only enabled after all resource consumers are ready.
"""
import copy
import os
import re
import stat
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from .storage import read_audio_track_index, read_json, object_hash, safe_id


class ProjectPathError(ValueError):
    pass


COMPACT_PROFILE = "compact-v1"
AIR_LANGUAGES = ("zh", "jp", "en", "ru")
LYRICS_WORKBOOK_TITLE = "Vocalis 适配台词表"
LAND_LYRICS_TEMPLATE = f"{LYRICS_WORKBOOK_TITLE}_陆战.xlsx"
_STAGE_MARKERS = {".vocalis-migration.json": ".vocalis-migrating-",
                  ".vocalis-compact.json": ".vocalis-compact-"}


def _migration_stage_markers(root):
    """Fail closed for either unpublished stage marker, including bad entries.

    lstat is intentional: is_file() would hide broken links, special files and
    some permission failures. Inspect the lexical ancestry before resolve can
    erase a staging boundary.
    """
    root = Path(os.path.abspath(str(root)))
    found = []
    for ancestor in (root,) + tuple(root.parents):
        for name in _STAGE_MARKERS:
            marker = ancestor / name
            try:
                value = marker.lstat()
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise ProjectPathError("无法安全核验迁移暂存标记：{path}".format(path=marker)) from exc
            if (not stat.S_ISREG(value.st_mode)
                    or getattr(value, "st_file_attributes", 0) & 0x400
                    or not value.st_dev or not value.st_ino):
                raise ProjectPathError("迁移暂存标记不是可可靠识别的普通文件：{path}".format(path=marker))
            found.append(marker)
    return found


def _assert_project_not_staged(root, *, allow_trial=False):
    markers = _migration_stage_markers(root)
    if markers and not (allow_trial and is_trial_read(root)):
        raise ProjectPathError("这是未发布的迁移暂存副本，不能作为正式项目打开或写入。")


def project_descriptor_path(root, *, must_exist=False):
    """Resolve only the two declared entry points; never guess by directory name."""
    root = Path(root).resolve()
    old, current = root / "project.json", root / "info" / "project.json"
    if old.exists() and current.exists():
        raise ProjectPathError("项目同时存在根 project.json 和 info/project.json；请恢复唯一项目描述，未自动选择或合并。")
    path = current if current.exists() else old
    if path.exists() and not path.is_file():
        raise ProjectPathError("项目描述入口不是普通文件：" + str(path))
    if must_exist and not path.is_file():
        raise ProjectPathError("项目描述缺失：应为 info/project.json 或旧版根 project.json。")
    return path


def project_root_from_descriptor(path):
    path = Path(path).resolve()
    if path.name != "project.json":
        raise ProjectPathError("请选择 project.json 项目描述。")
    data = read_json(path)
    if not isinstance(data, dict):
        raise ProjectPathError("项目描述必须是对象。")
    compact = path.parent.name.casefold() == "info" and data.get("storage_profile") == COMPACT_PROFILE
    root = path.parent.parent if compact else path.parent
    if project_descriptor_path(root, must_exist=True) != path:
        raise ProjectPathError("所选文件不是项目的唯一描述入口。")
    return root


def read_project_descriptor(root):
    path = project_descriptor_path(root, must_exist=True)
    value = read_json(path)
    if not isinstance(value, dict):
        raise ProjectPathError("项目描述必须是对象。")
    if path == Path(root).resolve() / "info/project.json" and value.get("storage_profile") != COMPACT_PROFILE:
        raise ProjectPathError("info/project.json 的存储配置不支持（需要 compact-v1），未猜测项目根。")
    return value


def compact_storage(root=None, descriptor=None):
    if descriptor is None and not project_descriptor_path(root).is_file():
        return False
    value = descriptor if descriptor is not None else read_project_descriptor(root)
    profile = value.get("storage_profile")
    if profile not in (None, COMPACT_PROFILE):
        raise ProjectPathError("不支持的项目存储配置：" + str(profile))
    if profile == COMPACT_PROFILE and value.get("layout_version") != 2:
        raise ProjectPathError("compact-v1 要求项目目录版本2。")
    return profile == COMPACT_PROFILE


_INVALID_COMPONENT = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_COMPONENT = re.compile(r'^(CON|PRN|AUX|NUL|CLOCK\$|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?$', re.I)


def speaker_resource_name(name, used=()):
    """Allocate a readable Windows-safe component once; IDs remain unchanged."""
    clean = _INVALID_COMPONENT.sub("_", str(name or "")).strip().rstrip(" .")
    if not clean or clean in (".", ".."):
        clean = "说话人1"
    if _RESERVED_COMPONENT.match(clean):
        clean = "_" + clean
    clean = clean[:80].rstrip(" .")
    occupied = {str(value).casefold() for value in used}
    result, number = clean, 2
    while result.casefold() in occupied:
        result = clean + "_" + str(number)
        number += 1
    return result


def _resource_component(value):
    if (not isinstance(value, str) or not value or value in (".", "..")
            or _INVALID_COMPONENT.search(value) or value.endswith((" ", "."))
            or len(value.encode("utf-16-le")) // 2 > 255 or _RESERVED_COMPONENT.match(value)):
        raise ProjectPathError("说话人资源目录不是有效的 Windows 文件夹名称。")
    return value


_trial_root = ContextVar("vocalis_project_trial_read", default=None)


@contextmanager
def trial_read_scope(root):
    """Migration validators only; all ordinary project writes stay blocked."""
    root = Path(os.path.abspath(str(root)))
    resolved = root.resolve()
    # Also validate aliases entering a stage from outside. An unchanged
    # address needs just one marker scan, as before.
    for address in ((root,) if resolved == root else (root, resolved)):
        markers = _migration_stage_markers(address)
        if markers:
            # Only the exact files/ tree of one identified migration can be
            # tried; its parent/nested project never acquires this allowance.
            if len(markers) != 1 or address.name != "files" or markers[0].parent != address.parent:
                raise ProjectPathError("迁移试开只允许本次暂存目录的 files 项目根。")
            marker = markers[0]
            journal = read_json(marker)
            identity = journal.get("migration_id") if isinstance(journal, dict) else None
            if (not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{32}", identity)
                    or marker.parent.name != _STAGE_MARKERS[marker.name] + identity):
                raise ProjectPathError("迁移试开标记与暂存目录身份不一致。")
    token = _trial_root.set(str(resolved))
    try:
        yield
    finally:
        _trial_root.reset(token)


def is_trial_read(root):
    return _trial_root.get() == str(Path(root).resolve())


RECORDS = {
    "workspace_navigation.json": "项目状态与映射",
    "training_workspace.json": "项目状态与映射",
    "training_workspace_v5.json": "项目状态与映射",
    "air_voicepack.json": "项目状态与映射",
    "land_voicepack.json": "项目状态与映射",
    "export_settings.json": "导出与分配记录",
    "audio_exports.json": "导出与分配记录",
    "audio_distributions.json": "导出与分配记录",
    "packaging.json": "导出与分配记录",
    "author_work.json": "导出与分配记录",
    "audio_export_remedies.json": "任务与处理记录",
    "audio_preparations.json": "任务与处理记录",
    "audio_tracks.json": "编辑记录",
    "audio_desk.json": "编辑记录",
}


def _inside_resolved(root, relative):
    """越界校验，用于调用方已经 resolve 过的项目根。

    `_inside` 每次都再 resolve 一次根：一个 compact-v1 描述符有 12 条权威记录，
    构造一次 `ProjectPaths` 就要为同一个根付 12 次 `GetFinalPathNameByHandle`
    （2026-10-26 实测：一次打开 122 次 `_inside`＝248ms，其中约一半是这个重复）。
    """
    relative = Path(relative)
    if relative.is_absolute() or not str(relative) or ".." in relative.parts:
        raise ProjectPathError("无效的项目相对引用：%s" % relative)
    result = (root / relative).resolve()
    try:
        result.relative_to(root)
    except ValueError:
        raise ProjectPathError("资源引用越出项目：%s" % relative)
    return result


def _inside(root, relative):
    return _inside_resolved(Path(root).resolve(), relative)


def identity_evidence(root, descriptor):
    """Collect explicit IDs from authority sidecars; conflicts are never repaired."""
    root = Path(root).resolve()
    resources = descriptor.get("resources", {})
    if not isinstance(resources, dict):
        raise ProjectPathError("项目资源索引无效")
    found = {}
    if descriptor.get("project_id"):
        found["project.json"] = safe_id(descriptor["project_id"], "项目 ID")
    from . import audio_state
    sql_audio = audio_state.enabled(root)
    if sql_audio:
        audio_project = audio_state.read_index(root, "project")
        identity = audio_project.get("project_id")
        if not identity:
            raise ProjectPathError("项目音轨数据库缺少项目 ID")
        found["audio_state.sqlite"] = safe_id(identity, "项目 ID")
    for name in RECORDS:
        if sql_audio and name in ("audio_tracks.json", "audio_preparations.json",
                                  "land_voicepack.json", "air_voicepack.json"):
            continue
        if sql_audio and name == "audio_exports.json" and audio_project.get("exports_version") == 1:
            continue
        candidates = [root / name, root / "项目内部" / RECORDS[name] / name]
        if name in resources:
            reference = resources[name]
            if not isinstance(reference, str) or Path(reference).name != name:
                raise ProjectPathError("资源索引必须保留权威记录文件名，不能指向项目描述或其他记录")
            candidates.append(_inside_resolved(root, reference))
        # The optional last-page bookmark never establishes or vetoes project ownership.
        if name == "workspace_navigation.json":
            continue
        candidates = list(dict.fromkeys(candidates))
        for path in candidates:
            if not path.is_file():
                continue
            try:
                value = read_audio_track_index(path) if name == "audio_tracks.json" else read_json(path)
            except (OSError, ValueError) as exc:
                raise ProjectPathError("无法核对项目身份 %s：%s" % (path.name, exc))
            label = path.relative_to(root).as_posix()
            if not isinstance(value, dict):
                raise ProjectPathError("项目身份记录结构无效：" + label)
            if value.get("project_id"):
                found[label] = safe_id(value["project_id"], "项目 ID")
            # Inspect owning records only. An imported model's nested provenance
            # may legitimately name a different source project.
            for field in ("records", "bases", "failures", "requests", "candidates"):
                records = value.get(field, {})
                entries = records.items() if isinstance(records, dict) else enumerate(records) if isinstance(records, list) else ()
                for key, row in entries:
                    if isinstance(row, dict) and row.get("project_id"):
                        found[label + "/" + field + "/" + str(key)] = safe_id(row["project_id"], "项目 ID")
    if len(set(found.values())) > 1:
        raise ProjectPathError("项目 ID 冲突，未修改原文件：\n" +
                               "\n".join("%s = %s" % pair for pair in found.items()))
    return found


def project_identity(root, descriptor):
    found = identity_evidence(root, descriptor)
    if found:
        return next(iter(found.values()))
    # Legacy, never used projects have no draft ID. This read-only identity is
    # stable under a directory rename; the first explicit save persists it.
    seed = {key: descriptor.get(key) for key in ("created_at", "category", "name", "speakers")}
    return uuid.uuid5(uuid.NAMESPACE_URL, "VocalisStudio/legacy/" + object_hash(seed)).hex


def descriptor_v2(root, descriptor):
    value = copy.deepcopy(descriptor)
    value["project_id"] = project_identity(root, descriptor)
    value["schema_version"] = 2
    value.setdefault("layout_version", 1)
    if value["layout_version"] not in (1, 2):
        raise ProjectPathError("不支持的项目目录版本")
    value.setdefault("resources", {name: name if value["layout_version"] == 1 else
        "项目内部/%s/%s" % (role, name) for name, role in RECORDS.items()})
    if value.get("category") == "air":
        value.setdefault("lyrics_languages", list(AIR_LANGUAGES))
    return value


# 权威记录地址表按「项目根 + 描述符指纹」记忆。`project_record` 每问一条记录都要
# 重读+重解析描述符，再建一个 ProjectPaths（构造时逐项校验 12 条资源引用），一次
# 打开实测要问 132 次（2026-10-26 归因：117ms 全是重复读）。指纹取描述符的
# (mtime_ns, size)：任何改写（含原子替换）都失配重算，描述符被删除时指纹为 None
# 同样重算。
#
# 命中会跳过 `ProjectPaths.__init__` 的祖先迁移标记扫描。这条豁免的依据是**标记的写入
# 位置**，不是「命中概率低」：`.vocalis-migration.json` 唯一的写者是 project_migration 的
# `_save_journal(stage / MARKER, ...)`（438/502/509），位置恒为
# `destination.parent / ".vocalis-migrating-<id>"` 这个**暂存根自己内部**。扫描走
# `(root,) + root.parents`，所以暂存副本（`stage/files`）第一次问地址必然走构造并报错
# （它是另一个键，缓存里没有它），而任何一个已打开的项目只把这个暂存目录当**兄弟**、
# 不是祖先；发布又会改写目标描述符 → 指纹失配 → 重算。「祖先标记出现而缓存仍热」
# 在现有写法下因此不是低概率，而是不存在的路径。回归钉见
# tests/test_compact_project_identity.py::
# test_unpublished_staging_copy_never_uses_a_cached_address_table。
_RECORD_ADDRESSES: dict = {}


def _descriptor_fingerprint(path):
    try:
        address = path.stat()
    except OSError:
        return None
    return (address.st_mtime_ns, address.st_size)


def _record_addresses(root, descriptor):
    if not descriptor.exists():
        return {name: root / name for name in RECORDS}
    try:
        config = read_json(descriptor)
    except (OSError, ValueError) as exc:
        raise ProjectPathError("无法读取项目描述：{detail}".format(detail=exc)) from exc
    if not isinstance(config, dict):
        raise ProjectPathError("项目描述必须是对象。")
    # Low-level readers historically accept minimal ownership descriptors.
    # Recognition/upgrade stays strict in ProjectStore, whereas address lookup
    # must not replace an existing consumer's ownership/schema diagnostics.
    if config.get("schema_version", 1) == 1 and config.get("layout_version", 1) == 1:
        return {name: root / name for name in RECORDS}
    paths = ProjectPaths(root, config)
    return {name: paths.record(name) for name in RECORDS}


def project_record(root, name):
    """The only address for an authority sidecar, including legacy fixtures."""
    root = Path(root).resolve()
    if name not in RECORDS:
        raise ProjectPathError("未登记的项目记录：" + name)
    descriptor = project_descriptor_path(root)
    fingerprint = _descriptor_fingerprint(descriptor)
    key = os.path.normcase(str(root))
    cached = _RECORD_ADDRESSES.get(key)
    if cached is not None and cached[0] == fingerprint:
        return cached[1][name]
    addresses = _record_addresses(root, descriptor)
    _RECORD_ADDRESSES[key] = (fingerprint, addresses)
    return addresses[name]


def project_layout(root):
    """Address lookup also accepts legacy low-level test/ownership descriptors."""
    path = project_descriptor_path(root)
    if not path.is_file():
        return 1
    value = read_json(path)
    layout = value.get("layout_version", 1)
    if layout not in (1, 2):
        raise ProjectPathError("不支持的项目目录版本")
    return layout


def speaker_path(root, identifier, role, *, layout=None, descriptor=None):
    root = Path(root).resolve()
    identifier = safe_id(identifier, "说话人 ID")
    legacy = {"reference": "reference_cards", "dataset": "dataset",
        "raw_dataset": "dataset", "formatted": "dataset/gsv", "models": "models",
        "training": "models", "tasks": "tasks", "settings": ""}
    modern = {"reference": "模型/{id}/参考音频", "dataset": "模型/{id}/数据集/原始素材",
        "raw_dataset": "模型/{id}/数据集/原始素材", "formatted": "模型/{id}/数据集/训练数据集/gsv",
        "models": "模型/{id}/项目模型", "training": "模型/{id}/训练产物",
        "tasks": "项目内部/任务与处理记录/{id}/tasks", "settings": "项目内部/项目状态与映射/{id}"}
    if role not in legacy:
        raise ProjectPathError("未知说话人资源类别：" + role)
    if (project_layout(root) if layout is None else layout) == 1:
        return root / "speakers" / identifier / legacy[role]
    config = descriptor
    if config is None and project_descriptor_path(root).is_file():
        config = read_project_descriptor(root)
    resource = identifier
    if config and compact_storage(descriptor=config) and role in ("reference", "dataset", "raw_dataset", "formatted", "models", "training"):
        speaker = next((row for row in config.get("speakers", []) if row.get("id") == identifier), None)
        if speaker is None:
            raise ProjectPathError("说话人不属于当前项目。")
        resource = _resource_component(speaker.get("resource_dir"))
    return _inside(root, modern[role].format(id=resource))


def request_language(request):
    parameters = request.get("parameters", {})
    value = (parameters.get("air_voicepack", {}).get("language") or parameters.get("air_context", {}).get("language")
             or parameters.get("land_context", {}).get("language") or parameters.get("text_lang") or parameters.get("language") or "zh")
    return {"all_zh": "zh", "all_ja": "jp", "ja": "jp", "all_en": "en"}.get(value, value)


def audio_path(root, identifier, language, kind):
    root = Path(root).resolve()
    identifier = safe_id(identifier, "说话人 ID")
    names = {"generated": "生成原音频", "tracks": "处理后音频", "clips": "剪辑结果"}
    if kind not in names:
        raise ProjectPathError("未知音频资源类别")
    if project_layout(root) == 1:
        return root / "speakers" / identifier / "audio" / ("tracks" if kind == "clips" else kind)
    config = read_project_descriptor(root)
    prefix = root / "语音"
    if config["category"] == "air":
        if language not in AIR_LANGUAGES:
            raise ProjectPathError("空战制作语言无效")
        prefix /= language
    return prefix / identifier / names[kind]


def generated_root(request):
    if compact_storage(request["project_path"]):
        return processing_path(request["project_path"], "cache") / "raw"
    return audio_path(request["project_path"], request["speaker_id"], request_language(request), "generated")


def inference_output_directory(request):
    if request.get("parameters", {}).get("production_candidate_batch"):
        return speaker_path(request["project_path"], request["speaker_id"], "tasks") / safe_id(request["task_id"]) / "candidate"
    root = generated_root(request)
    return root if compact_storage(request["project_path"]) else root / safe_id(request["task_id"])


def owned_generated_path(root, speaker, path, task_id=None, language=None):
    """Check explicit speaker-owned input roles, not merely project containment."""
    path = Path(path).resolve()
    if compact_storage(root):
        raw = (processing_path(root, "cache") / "raw").resolve()
        prefix = safe_id(speaker) + "__"
        if task_id:
            prefix += safe_id(task_id) + "__"
        if path.parent == raw:
            if not path.name.startswith(prefix) or len(path.name.split("__", 2)) != 3:
                raise ProjectPathError("临时生成音频的说话人或任务前缀不匹配")
            safe_id(path.name.split("__", 2)[1], "任务 ID")
            return path
    tasks = speaker_path(root, speaker, "tasks")
    roots = [tasks / safe_id(task_id) if task_id else tasks]
    for code in ([language] if language else AIR_LANGUAGES):
        generated = audio_path(root, speaker, code, "generated")
        roots.append(generated / safe_id(task_id) if task_id else generated)
    if not any(parent.resolve() in path.parents for parent in roots):
        raise ProjectPathError("音频不属于本项目、说话人及指定生成任务")
    return path


def protected_project_roots(root):
    root = Path(root).resolve()
    return [root / name for name in ("info", "speakers", "audio_processing", "模型", "语音", "台词", "项目内部", "tool")]


def speaker_resource_roots(root, identifier):
    if project_layout(root) == 1:
        return [Path(root).resolve() / "speakers" / safe_id(identifier)]
    return [speaker_path(root, identifier, role) for role in
            ("dataset", "formatted", "models", "training", "tasks", "reference")] + [
        audio_path(root, identifier, code, kind) for code in AIR_LANGUAGES
        for kind in ("generated", "tracks", "clips")]


def clip_directory(root, track):
    if project_layout(root) == 1:
        return Path(track["base_audio_path"]).parent / "clips"
    return audio_path(root, track["speaker_id"], track.get("language") or "zh", "clips") / safe_id(track["base_id"])


def trained_export_directory(request):
    if project_layout(request["project_path"]) == 1:
        from .storage import model_root
        return model_root(request) / "exports"
    role = {"gpt_train": "GPT", "sovits_train": "SoVITS"}.get(request["kind"])
    if not role:
        raise ProjectPathError("未识别训练模型类别")
    task = safe_id(request["task_id"])
    revision = "r" + task[:8] if compact_storage(request["project_path"]) else task
    return speaker_path(request["project_path"], request["speaker_id"], "models") / role / safe_id(request["gsv_version"]) / revision


def processing_path(root, role=""):
    root = Path(root).resolve()
    if project_layout(root) == 1:
        return root / "audio_processing" / role
    if not role:
        return root / "项目内部"
    relative = Path(role)
    if relative.is_absolute() or ".." in relative.parts:
        raise ProjectPathError("处理目录越界")
    category = "缓存" if relative.parts[0] in ("cache", "delivery") else "任务与处理记录"
    return root / "项目内部" / category / "audio_processing" / relative


def lyrics_directory(root, language=None):
    root = Path(root).resolve()
    if project_layout(root) == 1:
        return root / "air_voicepack" / "lyrics" if language else root / "lyrics"
    category = read_project_descriptor(root)["category"]
    if not language:
        return root / "台词" / "导入原表"
    if category == "land":
        return root / "台词" / "用户保存的台词表"
    if language not in AIR_LANGUAGES:
        raise ProjectPathError("空战台词语言无效")
    return root / "台词" / language


class ProjectPaths:
    def __init__(self, root, descriptor=None):
        lexical = Path(os.path.abspath(str(root)))
        _assert_project_not_staged(lexical, allow_trial=True)
        self.root = lexical.resolve()
        if self.root != lexical:
            _assert_project_not_staged(self.root, allow_trial=True)
        self.descriptor = descriptor if descriptor is not None else read_project_descriptor(self.root)
        if not isinstance(self.descriptor, dict):
            raise ProjectPathError("项目描述必须是对象。")
        if self.descriptor.get("schema_version") not in (1, 2):
            raise ProjectPathError("项目描述版本不受支持")
        self.layout = self.descriptor.get("layout_version", 1)
        if self.layout not in (1, 2):
            raise ProjectPathError("项目目录版本不受支持")
        if compact_storage(descriptor=self.descriptor):
            components = [_resource_component(row.get("resource_dir")) for row in self.descriptor.get("speakers", [])]
            if len({name.casefold() for name in components}) != len(components):
                raise ProjectPathError("说话人资源目录重复（Windows大小写不区分）。")
        elif project_descriptor_path(self.root) == self.root / "info/project.json":
            raise ProjectPathError("info/project.json 仅用于 compact-v1 项目。")
        resources = self.descriptor.get("resources", {})
        if not isinstance(resources, dict):
            raise ProjectPathError("项目资源索引无效")
        destinations = set()
        for role, reference in resources.items():
            if role not in RECORDS or not isinstance(reference, str):
                raise ProjectPathError("项目资源索引包含未知类别或无效路径")
            if Path(reference).name != role:
                raise ProjectPathError("资源索引必须保留权威记录文件名，不能指向项目描述或其他记录")
            address = str(_inside_resolved(self.root, reference)).casefold()
            if address in destinations:
                raise ProjectPathError("多个权威记录不能共用同一个资源路径")
            destinations.add(address)

    def record(self, name):
        if name not in RECORDS:
            raise ProjectPathError("未登记的项目记录：" + name)
        fallback = name if self.layout == 1 else "项目内部/%s/%s" % (RECORDS[name], name)
        return _inside_resolved(self.root, self.descriptor.get("resources", {}).get(name, fallback))

    def speaker(self, identifier, role):
        identifier = safe_id(identifier, "说话人 ID")
        if identifier not in {s["id"] for s in self.descriptor.get("speakers", [])}:
            raise ProjectPathError("说话人不属于当前项目")
        return speaker_path(self.root, identifier, role, layout=self.layout, descriptor=self.descriptor)

    def audio(self, speaker, language, kind):
        self.speaker(speaker, "settings")
        names = {"generated": "生成原音频", "tracks": "处理后音频", "clips": "剪辑结果"}
        if kind not in names:
            raise ProjectPathError("未知音频资源类别")
        if self.layout == 1:
            return _inside_resolved(self.root, "speakers/%s/audio/%s" % (speaker, "tracks" if kind == "clips" else kind))
        parts = ["语音"]
        if self.descriptor["category"] == "air":
            if language not in AIR_LANGUAGES:
                raise ProjectPathError("空战制作语言无效")
            parts.append(language)
        return _inside_resolved(self.root, Path(*parts) / speaker / names[kind])

    def reference(self, path):
        path = Path(path).resolve()
        try:
            return {"kind": "internal", "path": path.relative_to(self.root).as_posix()}
        except ValueError:
            return {"kind": "external", "path": str(path)}

    def resolve(self, reference):
        if not isinstance(reference, dict) or set(reference) != {"kind", "path"}:
            raise ProjectPathError("资源引用结构无效")
        if reference["kind"] == "internal":
            return _inside_resolved(self.root, reference["path"])
        if reference["kind"] == "external" and Path(reference["path"]).is_absolute():
            return Path(reference["path"])
        raise ProjectPathError("外部引用必须使用明确的绝对路径")
