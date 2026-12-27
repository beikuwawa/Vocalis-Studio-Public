"""Project-wide export preferences and deterministic, non-game directory routes."""
from voicepack_backend.project_access import ProjectBusyError, project_writer
from voicepack_backend.project_paths import AIR_LANGUAGES, project_record, project_layout, protected_project_roots
import copy
import math
import tempfile
import os
from pathlib import Path

from .pcm_wav import WIDTHS
from .storage import exclusive_store_lease, read_json, write_json, safe_id, utc_now, object_hash

_SETTINGS_BUSY = "导出设置正由另一个程序改写；本次未保存，请稍后重试。"


class ExportSettingsError(ValueError):
    pass


class ExportSettingsConflict(ExportSettingsError):
    """独占租约不可用：另一个进程正在改写导出设置（E2 跨进程写-写）。"""


def export_defaults():
    return {"format": "wav", "encoding": "pcm_s16le", "sample_rate": 48000,
            "channels": 1, "loudness_enabled": True, "target_lufs": -10.0,
            "tolerance_lu": .5, "max_true_peak_dbtp": -1.0, "export_root": "exports"}


def validate_pcm_encoding(settings):
    encoding = settings.get("encoding", "pcm_s16le")
    if not isinstance(encoding, str) or encoding not in WIDTHS:
        raise ExportSettingsError("请选择 WAV 整数 PCM16、PCM24 或 PCM32。")
    if "sample_width" in settings:
        width = settings["sample_width"]
        if type(width) is not int or width != WIDTHS[encoding]:
            raise ExportSettingsError("音频编码与每采样字节数不一致。")


def validate_export_settings(value):
    result = {**export_defaults(), **copy.deepcopy(value)}
    if result["format"] != "wav":
        raise ExportSettingsError("当前导出仅支持 WAV。")
    validate_pcm_encoding(result)
    result.pop("sample_width", None)  # Encoding is the sole preference. Actual WAVs record both.
    if result["sample_rate"] not in (None, 16000, 22050, 32000, 44100, 48000):
        raise ExportSettingsError("导出采样率无效。")
    if type(result["channels"]) is not int or result["channels"] not in (1, 2):
        raise ExportSettingsError("请选择单声道或双声道。")
    if type(result["loudness_enabled"]) is not bool:
        raise ExportSettingsError("响度统一开关无效。")
    for key, minimum, maximum in (("target_lufs", -70, -5), ("tolerance_lu", .01, 5),
                                  ("max_true_peak_dbtp", -9, 0)):
        number = result[key]
        if type(number) not in (int, float) or not math.isfinite(number) or not minimum <= number <= maximum:
            raise ExportSettingsError("导出参数超出范围：" + key)
    if not isinstance(result["export_root"], str) or not result["export_root"].strip():
        raise ExportSettingsError("导出根目录不能为空。")
    result["export_root"] = result["export_root"].strip()
    return result


def processing_hash(settings):
    from .audio_processing import settings_hash
    return settings_hash(validate_export_settings(settings))


def resolve_export_root(project_path, settings):
    project = Path(project_path).resolve()
    root = Path(validate_export_settings(settings)["export_root"])
    if not root.is_absolute():
        root = project / root
        try:
            root.resolve().relative_to(project)
        except ValueError:
            raise ExportSettingsError("项目相对导出目录不能越出项目工作区。")
    root = root.resolve()
    from .tool_paths import get_tool_paths
    paths = get_tool_paths()
    app = paths.app_root
    application_protected = paths.protected_directories(("tool", ".venv", "voicepack_backend", "voicepack_ui", "packaging", ".git", ".codex", ".agents", ".aws"))
    if root == app or root in app.parents or any(root == path.resolve() or path.resolve() in root.parents for path in application_protected):
        raise ExportSettingsError("导出目录不能覆盖程序源码、第三方组件、环境或开发配置。")
    # Public export files must never be placed among immutable task/model inputs.
    from .project_paths import project_descriptor_path
    protected = [project_descriptor_path(project), project / "info", project_record(project, "export_settings.json")] + protected_project_roots(project)
    speakers = project / "speakers"
    if speakers.is_dir():
        protected += [child for directory in speakers.iterdir() if directory.is_dir()
                      for child in (directory / "tasks", directory / "dataset", directory / "models",
                                    directory / "reference_cards", directory / "audio")]
    if root == project or root == speakers or any(root == p.resolve() or p.resolve() in root.parents for p in protected):
        raise ExportSettingsError("导出目录不能覆盖项目配置、原音频、模型、参考或任务资源。")
    return root


def export_language(value):
    value = {"all_zh": "zh", "all_ja": "jp", "ja": "jp", "all_en": "en"}.get(value, value)
    return safe_id(value, "导出语言代码")


def _compact_export(project_path):
    from .project_paths import compact_storage, project_descriptor_path
    return project_descriptor_path(project_path).is_file() and compact_storage(project_path)


def compact_air_root(root, descriptor, language):
    """Keep the original language at its existing root, isolate other languages."""
    code = export_language(language)
    if code not in AIR_LANGUAGES:
        raise ExportSettingsError("不支持的空战制作语种：" + code)
    return root if code == export_language(descriptor["language"]) else root / code


def export_directory(project_path, config, settings, *, language, task_id=None, air=False):
    root = resolve_export_root(project_path, settings)
    category = config.get("category")
    if category not in ("air", "land"):
        raise ExportSettingsError("项目类别无效，不能推测导出目录。")
    if air and category != "air":
        raise ExportSettingsError("空战命名导出仅适用于空战项目。")
    # Callers may pass a session config with the active language substituted.
    from .project_paths import compact_storage, project_descriptor_path, read_project_descriptor
    descriptor = read_project_descriptor(project_path) if project_descriptor_path(project_path).is_file() else {}
    if compact_storage(descriptor=descriptor):
        if not air:
            raise ExportSettingsError("自由合成结果尚未关联制作槽位，不能推测正式成品分组；请先分配到槽位或使用“另存生成音频”。")
        return compact_air_root(root, descriptor, language) / "all"
    if project_layout(project_path) == 2:
        if category == "air":
            path = root / export_language(language) / "all"
            return path if air else path / "free" / safe_id(task_id, "生成任务 ID")
        return root / "自由合成" / safe_id(task_id, "生成任务 ID")
    path = root / category / export_language(language)
    return path if air else path / "free" / safe_id(task_id, "生成任务 ID")


def land_export_directory(project_path, settings, group_id):
    """Application group layout, not an unverified War Thunder install map."""
    from .land_voicepack import load_land_store
    store = load_land_store(project_path)
    project = Path(project_path).resolve()
    root = resolve_export_root(project, settings)
    return _land_export_routes(root, store, group_id, _compact_export(project), project in root.parents)[0]


def land_export_directories(project_path, settings, rows, *, store=None):
    """Formal writes use the canonical directory, regardless of legacy files."""
    return {key: routes[0] for key, routes in _land_routes_for_rows(project_path, settings, rows, store=store).items()}


def land_export_path_candidates(project_path, settings, rows, *, store=None):
    """Exact read candidates with the canonical route first; never used as write targets."""
    rows = tuple(rows)
    routes = _land_routes_for_rows(project_path, settings, rows, store=store)
    return {row["item_id"]: tuple(directory / row["filename"] for directory in routes[row["item_id"]])
            for row in rows}


def _land_routes_for_rows(project_path, settings, rows, *, store=None):
    from .land_voicepack import load_land_store
    project = Path(project_path).resolve()
    if store is None:
        store = load_land_store(project)
    root, compact = resolve_export_root(project, settings), _compact_export(project)
    internal = project in root.parents
    sections = _land_sections(root) if internal else None
    return {row["item_id"]: _land_export_routes(root, store, row, compact, internal, sections) for row in rows}


def _land_sections(root):
    """沿用已有 crew/radio 目录。新项目与混合目录仍优先中文名，每批只查一次。"""
    from .land_display_groups import SECTION_LABELS
    sections = {}
    for key, label in SECTION_LABELS.items():
        localized, stable = root / label, root / key
        if stable.is_dir():
            sections[key] = (localized, stable) if localized.is_dir() else (stable,)
        else:
            sections[key] = (localized,)
    return sections


def _land_export_routes(root, store, group_id, compact, internal, sections=None):
    row = group_id if isinstance(group_id, dict) else None
    if row is not None:
        authority = store["items"].get(row.get("item_id"))
        fields = ("item_id", "group_id", "section", "stem", "filename")
        if authority is None or any(authority.get(field) != row.get(field) for field in fields):
            raise ExportSettingsError("陆战槽位映射与项目记录不一致，未推测导出路径")
        group_id = authority["group_id"]
    elif compact:
        raise ExportSettingsError("精简陆战导出需要完整槽位身份，不能仅凭分组推测目录")
    group = next((row for row in store["groups"] if row["group_id"] == group_id), None)
    if group is None:
        raise ExportSettingsError("未知陆战分组，未推测导出路径")
    parts = group.get("export_parts")
    if not isinstance(parts, list) or not parts:
        raise ExportSettingsError("陆战分组缺少已确认的应用导出布局")
    if compact or internal:
        from .land_display_groups import display_category
        if group_id.startswith("crew:"):
            from .land_lyrics import ROLES
            role = group.get("role")
            if role not in ROLES or parts != ["crew", role]:
                raise ExportSettingsError("陆战车组输出映射无效，未推测目录")
            section, leaf = "crew", role
        elif group_id in ("information", "situation"):
            section, leaf = "radio", display_category(authority) if row is not None else group_id
        else:
            raise ExportSettingsError("陆战分组没有已核实的精简输出映射")
        if compact:
            parts = [section, leaf]
    legacy = root.joinpath(*(safe_id(part, "陆战导出类别") for part in parts))
    if not internal:
        return (legacy,)
    leaf = safe_id(leaf, "陆战导出类别")
    directories = [base / leaf for base in (sections or _land_sections(root))[section]]
    return tuple(dict.fromkeys([*directories, legacy]))


def _land_export_route(root, store, group_id, compact):
    """The explicit compact migration still plans its historical destinations."""
    return _land_export_routes(root, store, group_id, compact, False)[0]


def ensure_writable_directory(root):
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="wb", prefix=".export-access-", suffix=".tmp", dir=str(root)) as handle:
        handle.write(b"export-directory-check")
        handle.flush()
        os.fsync(handle.fileno())


class ExportSettingsStore:
    def __init__(self, project_path):
        self.project = Path(project_path).resolve()
        self.path = project_record(self.project, "export_settings.json")

    def load(self):
        if not self.path.exists():
            defaults = export_defaults()
            if project_layout(self.project) == 2:
                defaults["export_root"] = "导出成品"
            return defaults, 0
        data = read_json(self.path)
        if (not isinstance(data, dict) or data.get("schema_version") != 1 or
                type(data.get("revision")) is not int or data["revision"] < 1 or
                not isinstance(data.get("settings"), dict)):
            raise ExportSettingsError("导出设置文件无效，原文件未修改。")
        settings = dict(data["settings"])
        if project_layout(self.project) == 2:
            from .project_relocation import relocation_proof, resolve_project_path
            if settings.get("export_root") == "exports" and relocation_proof(self.project):
                settings["export_root"] = "导出成品"
            elif settings.get("export_root") and Path(settings["export_root"]).is_absolute():
                settings["export_root"] = str(resolve_project_path(self.project, settings["export_root"]))
        return validate_export_settings(settings), data["revision"]

    @project_writer('self', 'project')
    def save(self, settings, revision):
        from .annotations import _lock
        settings = validate_export_settings(settings)
        root = resolve_export_root(self.project, settings)
        with _lock(self.path):
            try:
                # 整份文档的「读修订→比较→写回 +1」放进跨进程独占租约：只靠进程内
                # RLock 时两进程都能读到修订 N 并各自写出 N+1，后写者静默覆盖前者（E2）。
                with exclusive_store_lease(self.path):
                    _, current = self.load()
                    if current != revision:
                        raise ExportSettingsError("导出设置已在另一窗口更新；当前输入保留，请重新读取后再保存。")
                    ensure_writable_directory(root)
                    write_json(self.path, {"schema_version": 1, "revision": current + 1,
                                          "updated_at": utc_now(), "settings": settings})
                    return current + 1
            except ProjectBusyError as exc:
                raise ExportSettingsConflict(_SETTINGS_BUSY) from exc

    @project_writer('self', 'project')
    def ensure(self, *, keep_source_loudness=False):
        from .annotations import _lock
        with _lock(self.path):
            settings, revision = self.load()
            if not revision:
                if keep_source_loudness:
                    settings["loudness_enabled"] = False
                revision = self.save(settings, revision)
            else:
                ensure_writable_directory(resolve_export_root(self.project, settings))
            from .project_paths import compact_storage, project_descriptor_path
            if project_layout(self.project) == 2:
                category = read_json(project_descriptor_path(self.project)).get("category")
                root = resolve_export_root(self.project, settings)
                if category == "air":
                    roots = [root] if compact_storage(self.project) else [
                        root / language for language in AIR_LANGUAGES]
                    for parent in roots:
                        for name in ("all", "betty", "rita", "xiao906"):
                            (parent / name).mkdir(parents=True, exist_ok=True)
                elif category == "land":
                    if self.project in root.parents:
                        from .land_display_groups import CATEGORY_ORDER
                        sections = _land_sections(root)
                        for section, categories in CATEGORY_ORDER.items():
                            for category_id in categories:
                                leaf = category_id.split(":", 1)[-1]
                                (sections[section][0] / leaf).mkdir(parents=True, exist_ok=True)
                    elif compact_storage(self.project):
                        for name in ("crew", "radio"):
                            (root / name).mkdir(parents=True, exist_ok=True)
            return settings, revision
