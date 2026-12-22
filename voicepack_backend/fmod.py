"""Local FMOD Studio integration; no launch occurs while reading settings.

The verified 2.02 command contract is documented in FMOD's bundled manual and
https://www.fmod.com/docs/2.02/studio/advanced-topics.html#fmod-studio-command-line-tool
The GUI executable and console executable have different purposes on Windows.
Build paths are read from the selected project's metadata, never overridden.
"""
from __future__ import annotations

import copy
import hashlib
import os
import queue
import re
import stat
import subprocess
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from pathlib import Path, PurePosixPath

from .annotations import _lock
from .land_display_groups import production_groups as land_groups
from .project_access import project_write_scope
from .project_paths import project_record
from .storage import object_hash, read_json, utc_now, write_json
from .ui_i18n import tr


SUPPORTED_SERIES = (2, 2)
MANUAL_URL = "https://www.fmod.com/docs/2.02/studio/advanced-topics.html#fmod-studio-command-line-tool"
_VERSION = re.compile(r"(?<!\d)(\d+)\.(\d{1,2})\.(\d{1,2})(?!\d)")
_GUID = re.compile(r"\{[0-9a-fA-F-]{36}\}\Z")
_LOCK_GUARD = threading.Lock()
_BUILD_LOCKS = {}
_ACTIVE_BUILD_LEASES = {}
_ASSET_CACHE_LOCK = threading.Lock()
_ASSET_HASH_CACHE = OrderedDict()
_ASSET_XML_CACHE = OrderedDict()
_ASSET_CACHE_LIMIT = 8192


class FmodError(ValueError):
    pass


def _identity(path):
    value = Path(path).stat()
    return [value.st_size, value.st_mtime_ns, value.st_ctime_ns, value.st_ino, value.st_dev]


def _regular(path):
    path = Path(path)
    value = path.lstat()
    if (not stat.S_ISREG(value.st_mode) or path.is_symlink()
            or getattr(value, "st_file_attributes", 0) & 0x400):
        raise FmodError("FMOD 路径必须指向普通文件。")
    return path


def _checked_executable(path):
    path = _regular(path)
    with path.open("rb") as source:
        if source.read(2) != b"MZ":
            raise FmodError("FMOD 程序不是有效的 Windows 可执行文件。")
    return path


def _plain_directory_chain(path):
    """Check lexical ancestors before resolve() can hide an output junction."""
    path = Path(path).absolute()
    for candidate in (path,) + tuple(path.parents):
        try:
            value = candidate.lstat()
        except FileNotFoundError:
            continue
        if candidate.is_symlink() or getattr(value, "st_file_attributes", 0) & 0x400:
            raise FmodError("FMOD 输出目录不支持链接或重解析点。")


def _absolute(value):
    if not isinstance(value, (str, os.PathLike)) or not str(value).strip():
        raise FmodError("请先选择完整的 FMOD 路径。")
    value = str(value).strip()
    if any(ord(char) < 32 for char in value):
        raise FmodError("FMOD 路径含有无效控制字符。")
    path = Path(value)
    if not path.is_absolute():
        raise FmodError("FMOD 路径必须为完整的绝对路径。")
    return path.absolute()


def _read_xml(path, identities):
    path = _regular(path)
    before = _identity(path)
    if before[0] > 2 * 1024 * 1024:
        raise FmodError("FMOD 工程元数据超出安全读取范围。")
    data = path.read_bytes()
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise FmodError("FMOD 工程元数据含有不支持的实体声明。")
    try:
        document = ET.fromstring(data)
    except ET.ParseError as exc:
        raise FmodError("FMOD 工程元数据无法读取：{detail}".format(detail=exc)) from exc
    if before != _identity(path):
        raise FmodError("FMOD 工程在读取期间改变，请重新检查。")
    identities[str(path)] = before
    return document


def _property(item, name, default=None):
    found = item.findall("./property[@name='%s']" % name)
    if len(found) > 1:
        raise FmodError("FMOD 工程存在重复的路径配置。")
    if not found:
        return default
    values = found[0].findall("value")
    if len(values) != 1:
        raise FmodError("FMOD 工程路径配置不明确。")
    return values[0].text or ""


def _workspace_directory(workspace, name):
    # Studio serializes an unset path either by omission or an empty property.
    # Accept that representation only for the two optional Workspace paths.
    if name not in ("builtBanksOutputDirectory", "sharedAudioSourceDirectory"):
        raise ValueError("unsupported optional FMOD workspace directory")
    nodes = workspace.findall("./property[@name='%s']" % name)
    if (len(nodes) == 1 and len(nodes[0]) == 0 and not (nodes[0].text or "").strip()
            and nodes[0].attrib == {"name": name}):
        return ""
    return _property(workspace, name, "")


def _project_info(project_path, platform="", *, header=None, identities=None, count_audio_files=True):
    project = _regular(_absolute(project_path))
    if project.suffix.casefold() != ".fspro":
        raise FmodError("请选择 FMOD Studio 的 .fspro 工程文件。")
    identities = {} if identities is None else identities
    header = _read_xml(project, identities) if header is None else header
    model = header.get("serializationModel", "")
    match = re.fullmatch(r"Studio\.(\d+)\.(\d+)\.(\d+)", model)
    series = tuple(map(int, match.groups()[:2])) if match else None
    if series != SUPPORTED_SERIES:
        raise FmodError("当前自动构建仅支持已核实的 FMOD Studio 2.02 工程；未自动迁移工程。")
    metadata = project.parent / "Metadata"
    workspace_path = metadata / "Workspace.xml"
    workspace_document = _read_xml(workspace_path, identities)
    workspaces = workspace_document.findall("./object[@class='Workspace']")
    if len(workspaces) != 1 or workspace_document.get("serializationModel") != model:
        raise FmodError("FMOD 工程 Workspace 元数据不完整或版本不一致。")
    workspace = workspaces[0]
    build_root_value = _workspace_directory(workspace, "builtBanksOutputDirectory")
    # This is Studio's actual output-root setting: external roots and ../ are
    # legitimate. Platform subDirectory below must stay inside that chosen root.
    build_root = Path(build_root_value) if build_root_value else Path("Build")
    if not build_root.is_absolute():
        build_root = project.parent / build_root
    _plain_directory_chain(build_root)
    build_root = build_root.resolve()
    if build_root == Path(build_root.anchor):
        raise FmodError("FMOD 输出位置过于宽泛，请在 FMOD 中设置明确的构建目录。")
    platform_ids = [item.text or "" for item in workspace.findall("./relationship[@name='platforms']/destination")]
    if not platform_ids or len(platform_ids) != len(set(platform_ids)):
        raise FmodError("FMOD 工程没有明确的平台映射。")
    platforms = []
    for identifier in platform_ids:
        if not _GUID.fullmatch(identifier):
            raise FmodError("FMOD 工程的平台引用无效。")
        source = metadata / "Platform" / (identifier + ".xml")
        document = _read_xml(source, identities)
        objects = document.findall("./object[@class='Platform']")
        objects = [item for item in objects if item.get("id") == identifier]
        # Studio 2.02 stock projects may retain an inherited 2.01 Platform
        # record. The GUID, name and contained relative output checks below
        # still apply; project and Workspace schemas must themselves match.
        actual_model = document.get("serializationModel")
        inherited_platform = model == "Studio.02.02.00" and actual_model == "Studio.02.01.00"
        if document.tag != "objects" or len(objects) != 1 or not (actual_model == model or inherited_platform):
            raise FmodError("FMOD 平台元数据与工程不一致。")
        item = objects[0]
        name, subdirectory = _property(item, "name"), _property(item, "subDirectory")
        if (not name or any(char in name for char in (",", "\r", "\n", "\x00"))
                or subdirectory is None):
            raise FmodError("FMOD 平台名称或输出子目录不明确。")
        relative = Path(subdirectory)
        if relative.is_absolute() or ".." in relative.parts:
            raise FmodError("FMOD 平台输出子目录越出了已配置的构建根目录。")
        _plain_directory_chain(build_root / relative)
        output = (build_root / relative).resolve()
        if output != build_root and build_root not in output.parents:
            raise FmodError("FMOD 平台输出子目录越出了已配置的构建根目录。")
        platforms.append({"name": name, "output_path": str(output)})
    if len({item["name"] for item in platforms}) != len(platforms):
        raise FmodError("FMOD 工程存在重名平台，未猜测构建范围。")
    if platform and platform not in {item["name"] for item in platforms}:
        raise FmodError("选择的平台已不在 FMOD 工程中，请重新检查。")
    selected = [item for item in platforms if not platform or item["name"] == platform]
    # Default Assets is documented by Studio. This is not an export-to-asset
    # mapping and must never authorize copying a similarly named source file.
    assets_value = _workspace_directory(workspace, "sharedAudioSourceDirectory")
    assets_root = Path(assets_value) if assets_value else project.parent / "Assets"
    if not assets_root.is_absolute():
        assets_root = project.parent / assets_root
    _plain_directory_chain(assets_root)
    asset_directory = metadata / "AudioFile"
    registered_count = 0
    if count_audio_files and asset_directory.exists():
        if asset_directory.is_symlink() or not asset_directory.is_dir():
            raise FmodError("FMOD 素材元数据目录不可读取。")
        registered_count = sum(1 for item in asset_directory.iterdir() if item.suffix.casefold() == ".xml" and item.is_file())
    return {"project_path": str(project), "project_version": model,
            "platforms": [item["name"] for item in platforms], "platform": platform,
            "platform_outputs": selected,
            "output_paths": list(dict.fromkeys(item["output_path"] for item in selected)),
            "metadata_identities": identities,
            "asset_mapping": {"assets_root": str(assets_root.resolve()),
                              "registered_count": registered_count, "verified": False,
                              "scope": "existing_project_assets",
                              "message": "构建使用 FMOD 工程已有素材；当前成品尚未同步，导出到素材的映射未核实。"}}


def _installation(executable):
    selected = _regular(_absolute(executable))
    if selected.suffix.casefold() != ".exe" or selected.name.casefold() not in {
            "fmod studio.exe", "fmodstudio.exe", "fmodstudiocl.exe"}:
        raise FmodError("请选择本机 FMOD Studio 可执行程序。")
    _checked_executable(selected)
    directory = selected.parent
    gui = directory / "FMOD Studio.exe"
    cli = directory / "fmodstudio.exe"
    version, evidence, evidence_identity = "", "", None
    # FMOD 2.02 launchers contain no PE VersionInfo on the verified local
    # installation. The bundled release notes identify the installed release;
    # a folder name alone is deliberately never accepted as version evidence.
    revision = directory / "documentation" / "revision_studio.txt"
    if revision.is_file() and not revision.is_symlink():
        with revision.open("r", encoding="utf-8-sig", errors="replace") as source:
            heading = source.read(16384)
        match = re.search(r"\b(\d+\.\d{2}\.\d{2})\s*-\s*Studio Tool", heading)
        if match:
            version, evidence = match.group(1), str(revision)
            evidence_identity = _identity(revision)
    gui_path, cli_path, gui_error, cli_error = "", "", "", ""
    try:
        _checked_executable(gui)
        gui_path = str(gui)
    except (OSError, ValueError) as exc:
        gui_error = str(exc)
    try:
        _checked_executable(cli)
        cli_path = str(cli)
    except (OSError, ValueError) as exc:
        cli_error = str(exc)
    build_error = ""
    if not version or tuple(map(int, version.split(".")[:2])) != SUPPORTED_SERIES:
        build_error = "无法确认已支持的 FMOD Studio 2.02 安装版本；仍可打开有效工程手动调试。"
    elif not cli_path:
        build_error = "当前安装的官方 fmodstudio.exe 命令行程序缺失或无效。"
    return {"executable": str(selected), "gui_path": gui_path, "gui_error": gui_error,
            "cli_path": cli_path, "cli_error": cli_error, "cwd": str(directory),
            "version": version, "version_evidence": evidence, "build_error": build_error,
            "version_identity": evidence_identity,
            "executable_identity": _identity(selected),
            "cli_identity": _identity(cli) if cli_path else None}


def _automatic_executable_candidates():
    """Read only Windows registration and the two standard Program Files roots."""
    import winreg
    uninstall = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    app_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\FMOD Studio.exe"
    read = winreg.KEY_READ
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, app_path, 0, read | view) as key:
                    path, _ = winreg.QueryValueEx(key, "")
                    if isinstance(path, str):
                        yield Path(os.path.expandvars(path.strip().strip('"')))
            except OSError:
                pass
            try:
                with winreg.OpenKey(hive, uninstall, 0, read | view) as root:
                    for index in range(min(8192, winreg.QueryInfoKey(root)[0])):
                        try:
                            name = winreg.EnumKey(root, index)
                            with winreg.OpenKey(root, name) as app:
                                display, _ = winreg.QueryValueEx(app, "DisplayName")
                                if not isinstance(display, str) or not display.casefold().startswith("fmod studio"):
                                    continue
                                directory, _ = winreg.QueryValueEx(app, "InstallLocation")
                                if isinstance(directory, str) and directory.strip():
                                    yield Path(os.path.expandvars(directory.strip().strip('"'))) / "FMOD Studio.exe"
                        except OSError:
                            continue
            except OSError:
                pass
    for key in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
        value = os.environ.get(key)
        if not value:
            continue
        folder = Path(value) / "FMOD SoundSystem"
        try:
            _plain_directory_chain(folder)
            for path in folder.glob("FMOD Studio*"):
                if path.is_dir():
                    yield path / "FMOD Studio.exe"
        except (OSError, ValueError):
            continue


def discover_fmod_executable(project_path=""):
    """Highest verified compatible Studio 2.02 patch; never persists a choice."""
    if os.name != "nt":
        return ""
    if project_path:
        try:
            project = _absolute(project_path)
            if project.is_file():
                _plain_directory_chain(project)
                serialization = _read_xml(project, {}).get("serializationModel", "")
                m = re.fullmatch(r"Studio\.(\d+)\.(\d+)\.\d+", serialization)
                if m and tuple(map(int, m.groups())) != SUPPORTED_SERIES:
                    return ""
        except (OSError, ValueError, TypeError):
            pass  # The normal selected-project inspector describes the error.
    seen, candidates = set(), []
    for proposed in _automatic_executable_candidates():
        try:
            path = _absolute(proposed)
            if path.name.casefold() != "fmod studio.exe":
                continue
            _plain_directory_chain(path)
            key = os.path.normcase(str(path))
            if key in seen:
                continue
            seen.add(key)
            installation = _installation(path)
            if not installation.get("gui_path") or installation.get("build_error"):
                continue
            version = tuple(map(int, installation["version"].split(".")))
            candidates.append((version, key, installation["gui_path"]))
        except (OSError, ValueError, TypeError):
            continue
    if not candidates:
        return ""
    # Deterministic if the same verified patch is installed more than once.
    return sorted(candidates, key=lambda item: (tuple(-v for v in item[0]), item[1]))[0][2]


AIRCRAFT_GUI_BANK = "aircraft_gui"
AIRCRAFT_GUI_OUTPUTS = frozenset({"aircraft_gui.bank", "aircraft_gui.assets.bank"})
LAND_BUILD_BANKS = ("_crew_dialogs_ground_en_us", "_crew_dialogs_common_en")
LAND_GROUP_BANKS = dict(zip(("crew", "radio"), LAND_BUILD_BANKS))
_LAND_BANK_SCOPES = (LAND_BUILD_BANKS, LAND_BUILD_BANKS[:1], LAND_BUILD_BANKS[1:])
_LAND_AUDIO_TABLE_ROOTS = dict(zip(LAND_BUILD_BANKS, (("dialogs_wt_tanks_2023", "english_us"),
                                                     ("dialogs_wopl", "english"))))


def inspect_fmod(executable, project_path="", platform="", *, build_bank="", build_banks=()):
    """Bounded metadata inspection, safe to call from the existing IO pool."""
    if (build_bank not in ("", AIRCRAFT_GUI_BANK)
            or (build_banks != () and (build_bank or build_banks not in _LAND_BANK_SCOPES))):
        raise FmodError("Unsupported Bank build scope.")
    result = {"build_bank": build_bank, "executable": str(executable or ""), "executable_error": "", "project_path": str(project_path or ""),
              "project_error": "", "version": "", "platforms": [], "platform": platform or "",
              "output_paths": [], "cli_path": "", "cwd": "", "argv": [], "message": "",
              "build_error": "", "can_build": False, "can_debug": False, "asset_mapping": {}}
    if build_banks:
        result.update(build_banks=build_banks, argvs=[])
    try:
        result.update(_installation(executable))
    except (OSError, ValueError, TypeError) as exc:
        result["executable_error"] = str(exc)
    try:
        # A valid .fspro can be opened manually even if its newer/older schema
        # cannot be built by the verified automatic adapter.
        path = _regular(_absolute(project_path))
        if path.suffix.casefold() != ".fspro":
            raise FmodError("请选择 FMOD Studio 的 .fspro 工程文件。")
        identities = {}
        header = _read_xml(path, identities)
        if header.tag != "objects" or not header.get("serializationModel", "").startswith("Studio."):
            raise FmodError("请选择有效的 FMOD Studio 工程文件。")
        result["project_path"] = str(path)
        result["can_debug"] = bool(result.get("gui_path") and not result["executable_error"])
        result.update(_project_info(path, platform, header=header, identities=identities,
                                   count_audio_files=not (build_banks or build_bank)))
    except (OSError, ValueError, TypeError) as exc:
        result["project_error"] = str(exc)
    if result.get("cli_path") and result.get("project_path") and not result["project_error"]:
        commands = []
        for bank in build_banks or (build_bank,):
            argv = [result["cli_path"], "-build"]
            if bank:
                argv += ["-banks", bank]
            if platform:
                argv += ["-platforms", platform]
            commands.append(argv + [result["project_path"]])
        result["argv"] = commands[0]
        if build_banks:
            result["argvs"] = commands
    result["can_build"] = not any(result.get(key) for key in ("executable_error", "project_error", "build_error"))
    result["message"] = (result["executable_error"] or result["project_error"] or result["build_error"]
                         or "FMOD 配置有效；构建将遵循关联工程的平台和输出设置。")
    return result


_GROUP_GAIN_DEFAULTS = {"vws": 0.0, "rwr": 0.0, "kill": 6.0}


def group_gain_values(raw=None):
    if raw is None:
        return dict(_GROUP_GAIN_DEFAULTS)
    if not isinstance(raw, dict) or raw.keys() - _GROUP_GAIN_DEFAULTS.keys() - {"crew", "radio"}:
        raise FmodError("FMOD 音轨增益分组无效。")
    gains = {group: raw.get(group, default) for group, default in _GROUP_GAIN_DEFAULTS.items()}
    for group, gain in gains.items():
        if type(gain) not in (int, float) or not -10 <= gain <= 10:
            raise FmodError(f"FMOD 分组 {group} 的增益必须在 −10 至 +10 dB 之间。")
    return gains


def _packaging_record(project):
    path = project_record(Path(project), "packaging.json")
    if not path.exists():
        return {"schema_version": 1, "revision": 0}
    value = read_json(path)
    if (not isinstance(value, dict) or value.get("schema_version") != 1
            or type(value.get("revision")) is not int or value["revision"] < 1
            or not isinstance(value.get("fmod", {}), dict)):
        raise FmodError("项目的校对打包设置无效，原文件未修改。")
    return value


def _association(value):
    settings = value.get("fmod", {})
    if not isinstance(settings.get("project_path", ""), str) or not isinstance(settings.get("platform", ""), str):
        raise FmodError("项目的 FMOD 工程关联格式无效。")
    revision = value.get("association_revision", value["revision"])
    if type(revision) is not int or not 0 <= revision <= value["revision"]:
        raise FmodError("项目的 FMOD 工程关联修订无效。")
    return {"project_path": settings.get("project_path", ""), "platform": settings.get("platform", ""),
            "revision": revision}


def load_fmod_association(project):
    return _association(_packaging_record(project))


def load_fmod_preferences(project):
    record = _packaging_record(project)
    return _association(record), group_gain_values(record.get("group_gains_db"))


def save_fmod_group_gain(project, group, gain, expected_gain):
    if not isinstance(group, str) or group not in _GROUP_GAIN_DEFAULTS:
        raise FmodError("FMOD 音轨增益分组无效。")
    group_gain_values({group: gain})
    path = project_record(Path(project), "packaging.json")
    with project_write_scope(project), _lock(path):
        record = _packaging_record(project)
        gains = group_gain_values(record.get("group_gains_db"))
        if type(expected_gain) not in (int, float) or expected_gain != gains[group]:
            raise FmodError("这组增益已在其他窗口更新，请重新读取后调整。")
        if gain != gains[group]:
            gains[group] = gain
            # Changing the mix does not change the selected .fspro or its platform.
            record.update(association_revision=_association(record)["revision"],
                          revision=record["revision"] + 1, updated_at=utc_now(), group_gains_db=gains)
            write_json(path, record)
        return gains


def save_fmod_association(project, project_path, platform="", expected_revision=None):
    # Saving is deliberately not inspection, launch, migration or building.
    if type(expected_revision) is not int or expected_revision < 0:
        raise FmodError("保存 FMOD 工程关联需要已读取的有效修订，请先重新核对。")
    if project_path:
        project_path = str(_absolute(project_path))
        if Path(project_path).suffix.casefold() != ".fspro":
            raise FmodError("请选择 FMOD Studio 的 .fspro 工程文件。")
    if not isinstance(platform, str) or any(ord(char) < 32 for char in platform):
        raise FmodError("FMOD 平台名称无效。")
    path = project_record(Path(project), "packaging.json")
    with project_write_scope(project), _lock(path):
        value = _packaging_record(project)
        previous = _association(value)
        if expected_revision != previous["revision"]:
            raise FmodError("校对打包设置已在其他窗口更新，请重新读取后保存。")
        revision = value["revision"] + 1
        value.update(revision=revision, association_revision=revision, updated_at=utc_now(),
                     fmod={"project_path": project_path or "", "platform": platform})
        write_json(path, value)
    return load_fmod_association(project)


def resolve_fmod_selection(association, general, *, frozen=None):
    """One effective project, without writing a default into project records.

    A submitted selection keeps its default path even if global settings later
    change. A changed explicit project association is still rejected by CAS.
    """
    raw = copy.deepcopy(association)
    if frozen is not None:
        if not isinstance(frozen, dict) or frozen.get('association') != raw:
            raise FmodError('关联的 FMOD 工程或平台已改变，请重新确认。')
        selected = copy.deepcopy(frozen)
        path, platform, source = (selected.get(key) for key in ('project_path', 'platform', 'source'))
        if (selected.get('revision') != raw['revision'] or not isinstance(path, str) or not isinstance(platform, str)
                or any(ord(char) < 32 for char in platform)
                or source not in ('project', 'global', 'none')):
            raise FmodError('FMOD 工程选择快照无效，未打开或构建。')
        if raw.get('project_path') and (source != 'project' or path != raw['project_path']
                or platform != raw.get('platform', '')):
            raise FmodError('关联的 FMOD 工程或平台已改变，请重新确认。')
        if not raw.get('project_path') and (source == 'project' or platform):
            raise FmodError('FMOD 工程选择快照无效，未打开或构建。')
    else:
        path = raw.get('project_path') or general.get('fmod_project', '')
        source = 'project' if raw.get('project_path') else 'global' if path else 'none'
        selected = dict(project_path=path, platform=raw.get('platform', '') if source == 'project' else '',
            revision=raw['revision'], source=source, association=raw)
    if path and _absolute(path).suffix.casefold() != '.fspro':
        raise FmodError('请选择 FMOD Studio 的 .fspro 工程文件。')
    return selected


def _bank_snapshot(output_paths, names=()):
    """Only exact platform output directories; metadata only, no bank hashing."""
    result = {}
    for output in output_paths:
        root = Path(output)
        _plain_directory_chain(root)
        if not root.exists():
            continue
        root_stat = root.lstat()
        if (root.is_symlink() or not stat.S_ISDIR(root_stat.st_mode)
                or getattr(root_stat, "st_file_attributes", 0) & 0x400):
            raise FmodError("FMOD 输出目录不可读取，无法确认本次构建产物。")
        if names:
            for name in names:
                path = root / name
                try:
                    result[str(path)] = _identity(_regular(path))
                except FileNotFoundError:
                    pass
            continue
        # Studio writes bank files directly in each configured platform output
        # directory. Do not recursively inspect an arbitrary external tree.
        with os.scandir(root) as entries:
            for entry in entries:
                if not entry.name.casefold().endswith(".bank"):
                    continue
                entry_stat = entry.stat(follow_symlinks=False)
                if (entry.is_symlink() or not stat.S_ISREG(entry_stat.st_mode)
                        or getattr(entry_stat, "st_file_attributes", 0) & 0x400):
                    raise FmodError("FMOD 输出包含非普通 bank 文件。")
                path = Path(entry.path)
                result[str(path)] = _identity(path)
    return result


def _cache_put(cache, key, value):
    with _ASSET_CACHE_LOCK:
        cache[key] = value
        cache.move_to_end(key)
        while len(cache) > _ASSET_CACHE_LIMIT:
            cache.popitem(last=False)


def _cache_get(cache, key):
    with _ASSET_CACHE_LOCK:
        value = cache.get(key)
        if value is not None:
            cache.move_to_end(key)
        return value


def _cancel_assets(cancelled):
    if cancelled and cancelled():
        raise InterruptedError("FMOD 素材核对或同步已取消。")


def _cached_asset_sha(path, identity, cancelled=None):
    key = (os.path.normcase(str(path)), tuple(identity))
    cached = _cache_get(_ASSET_HASH_CACHE, key)
    if cached is not None:
        return cached
    digest = hashlib.sha256()
    with _regular(path).open("rb") as source:
        while True:
            _cancel_assets(cancelled)
            data = source.read(256 * 1024)
            if not data:
                break
            digest.update(data)
    if _identity(path) != identity:
        raise FmodError("FMOD 素材在核对期间改变，请重新检查。")
    value = digest.hexdigest()
    _cache_put(_ASSET_HASH_CACHE, key, value)
    return value


def _registered_asset_paths(path, identities, model, required):
    path = _regular(path)
    identity = _identity(path)
    key = (str(path), tuple(identity), model)
    cached = _cache_get(_ASSET_XML_CACHE, key)
    if cached is None:
        document = _read_xml(path, identities)
        actual_model = document.get("serializationModel")
        # FMOD's shipped modding template retains 2.01 AudioFile records in
        # its 2.02 workspace. We read the same exact assetPath property only;
        # no project, platform, event or arbitrary older schema is accepted.
        same_schema = actual_model == model
        inherited_audio_file = model == "Studio.02.02.00" and actual_model == "Studio.02.01.00"
        index_only = model == "Studio.02.02.00" and actual_model in ("Studio.01.10.00", "Studio.02.00.00")
        if document.tag != "objects" or not (same_schema or inherited_audio_file or index_only):
            raise FmodError("FMOD 素材元数据与工程版本不一致。")
        records = []
        for item in document.findall("./object[@class='AudioFile']"):
            value = _property(item, "assetPath")
            if not value:
                raise FmodError("FMOD 素材登记缺少准确的 assetPath。")
            # Stock project marker for the Assets directory, never an AudioFile target.
            if value == ".":
                continue
            records.append({"asset_path": value, "metadata_path": str(path), "object_id": item.get("id", "")})
        cached = (index_only, records)
        _cache_put(_ASSET_XML_CACHE, key, cached)
    identities[str(path)] = identity
    index_only, records = cached
    if index_only:
        # Stock 1.10/2.00 assets are unrelated to the audited July vws paths.
        # Inspect assetPath so they cannot hide duplicates, but never use an
        # inherited 1.10/2.00 registration as an actual material destination.
        if any(os.path.normcase(str(_asset_relative(item["asset_path"]))) in required for item in records):
            raise FmodError("目标 FMOD 素材登记版本仅用于检测路径冲突，不支持作为同步目标。")
        return []
    return records


def _asset_relative(value):
    if not isinstance(value, (str, os.PathLike)):
        raise FmodError("FMOD 素材映射不是安全的工程相对路径。")
    text = str(value).replace("\\", "/")
    relative = PurePosixPath(text)
    if (not text or relative.is_absolute() or ":" in text
            or any(part in ("", ".", "..") for part in text.split("/"))
            or any(part.endswith((" ", ".")) for part in relative.parts)
            or any(ord(char) < 32 for char in text)):
        raise FmodError("FMOD 素材映射不是安全的工程相对路径。")
    return Path(*relative.parts)


def _land_audio_tables(info, identities, cancelled):
    root = Path(info["project_path"]).parent
    metadata = root / "Metadata" / "Bank"
    _plain_directory_chain(metadata)
    if not metadata.is_dir():
        return {}
    identities[str(metadata)] = _identity(metadata)
    tables = {}
    seen = set()
    for path in metadata.glob("*.xml"):
        _cancel_assets(cancelled)
        observed = {}
        try:
            document = _read_xml(path, observed)
        except (OSError, FmodError):
            continue
        for bank in document.findall("./object[@class='Bank']"):
            name = bank.findtext("./property[@name='name']/value")
            if name not in _LAND_AUDIO_TABLE_ROOTS:
                continue
            relative = _LAND_AUDIO_TABLE_ROOTS[name]
            if relative in seen:
                tables.pop(relative, None)
                continue
            seen.add(relative)
            destinations = bank.findall("./relationship[@name='audioTable']/destination")
            objects = document.findall("./object[@class='AudioTable']")
            matching = [table for table in objects if any(d.text == table.get("id") for d in destinations)]
            if (len(destinations) != 1 or len(matching) != 1
                    or document.get("serializationModel") != info.get("project_version")):
                continue
            table = matching[0]
            try:
                directory = _asset_relative(_property(table, "sourceDirectory", ""))
                if directory != Path("Assets", *relative):
                    continue
                recursive = _property(table, "includeSubDirectories") == "true"
                source = root / directory
                _plain_directory_chain(source)
                keys_file = source / "keys.txt"
                keys = None
                if keys_file.exists():
                    observed[str(keys_file)] = _identity(_regular(keys_file))
                    keys = {os.path.normcase(str(_asset_relative(filename.strip())))
                            for line in keys_file.read_text(encoding="utf-8-sig").splitlines()
                            for key, separator, filename in (line.partition(","),)
                            if key.strip() and separator and filename.strip()}
            except (OSError, ValueError):
                continue
            identities.update(observed)
            tables[relative] = {"metadata_path": str(path), "object_id": table.get("id"),
                                "recursive": recursive, "keys": keys}
    return tables


def inspect_product_assets(info, product_root, products, cancelled=None, *, land_audio_tables=False):
    """Map products to fixed land destinations or registered AudioFiles.

    No basename search, import, synchronization or bank build is performed.
    Metadata and SHA caches are bounded and keyed by the observed file identity.
    Same-file pairs and size mismatches never require an audio payload hash.
    """
    result = {"verified": False, "can_synchronize": False, "matched": 0,
              "missing": [], "mismatches": [], "unmapped": [], "mappings": [],
              "metadata_errors": [], "metadata_identities": {}, "products": copy.deepcopy(list(products)),
              "product_root": str(product_root), "fmod_info": copy.deepcopy(info),
              "message": "FMOD 素材映射尚未核实，自动构建已阻止；仍可打开 FMOD 手动调试。"}
    if land_audio_tables:
        result["asset_warnings"] = []
    try:
        _cancel_assets(cancelled)
        root = _absolute(product_root)
        _plain_directory_chain(root)
        root = root.resolve()
        result["product_root"] = str(root)
        if not root.is_dir():
            raise FmodError("当前成品导出根目录不存在，无法核对 FMOD 素材。")
        if info.get("project_error") or not info.get("asset_mapping", {}).get("assets_root"):
            raise FmodError("FMOD 工程或素材根目录尚未确认。")
        assets_root = _absolute(info["asset_mapping"]["assets_root"])
        _plain_directory_chain(assets_root)
        assets_root = assets_root.resolve()
        if land_audio_tables or any("asset_relative_path" in product for product in result["products"]):
            project_assets = Path(info["project_path"]).parent / "Assets"
            _plain_directory_chain(project_assets)
            if assets_root != project_assets.resolve():
                raise FmodError("所选 FMOD 工程的素材根不是工程旁 Assets；未向外部共享目录写入，也未修改工程配置。")
        result["assets_root"] = str(assets_root)
        identities = copy.deepcopy(info.get("metadata_identities", {}))
        for path, identity in identities.items():
            if _identity(path) != identity:
                raise FmodError("FMOD 工程在读取期间改变，请重新检查。")
        metadata = Path(info["project_path"]).parent / "Metadata" / "AudioFile"
        registered = {}
        tables = _land_audio_tables(info, identities, cancelled) if land_audio_tables else {}
        if not land_audio_tables and metadata.exists():
            _plain_directory_chain(metadata)
            before = _identity(metadata)
            with os.scandir(metadata) as entries:
                files = sorted((Path(entry.path) for entry in entries if entry.name.casefold().endswith(".xml")), key=str)
            required = set()
            for product in result["products"]:
                explicit = product.get("asset_relative_path")
                relative = (_asset_relative(explicit) if explicit is not None else
                            _absolute(product.get("expected_path") or product.get("source_path")).relative_to(root))
                required.add(os.path.normcase(str(relative)))
            def read_registration(path):
                _cancel_assets(cancelled)
                stamps = {}
                records = _registered_asset_paths(path, stamps, info.get("project_version"), required)
                return stamps, records
            # The stock project has over 68k AudioFiles. Bound work per XML
            # and keep only required relationship records, never reject an
            # otherwise valid exact mapping for the total stock-file count.
            # Small chunks bound transient worker memory; order is deterministic.
            with ThreadPoolExecutor(max_workers=8) as pool:
                for start in range(0, len(files), 256):
                    for stamps, records in pool.map(read_registration, files[start:start + 256]):
                        identities.update(stamps)
                        for item in records:
                            relative = _asset_relative(item["asset_path"])
                            key = os.path.normcase(str(relative))
                            if key in required:
                                registered.setdefault(key, []).append(item)
            if _identity(metadata) != before:
                raise FmodError("FMOD 素材登记在核对期间改变，请重新检查。")
            identities[str(metadata)] = before
        result["metadata_identities"] = identities
        seen = set()
        for product in result["products"]:
            _cancel_assets(cancelled)
            source_value = product.get("expected_path") or product.get("source_path")
            source = _absolute(source_value)
            _plain_directory_chain(source.parent)
            source_relative = source.relative_to(root)
            explicit = "asset_relative_path" in product
            relative = _asset_relative(product["asset_relative_path"]) if explicit else source_relative
            key = os.path.normcase(str(relative))
            if not relative.parts or key in seen:
                result["unmapped"].append({"source_path": str(source), "reason": "重复的 FMOD 素材目标，未猜测素材映射。"})
                continue
            seen.add(key)
            if land_audio_tables:
                table_root = relative.parts[:2]
                if (not explicit or table_root not in _LAND_AUDIO_TABLE_ROOTS.values()
                        or len(relative.parts) < 3 or relative.suffix.casefold() != ".wav"):
                    result["unmapped"].append({"source_path": str(source), "relative_path": relative.as_posix(),
                        "reason": "陆战 WAV 缺少有效的固定素材目标路径。"})
                    continue
                table = tables.get(table_root)
                inside_table = os.path.normcase(str(Path(*relative.parts[2:])))
                covered = (table is not None and (table["recursive"] or len(relative.parts) == 3)
                           and (table["keys"] is None or inside_table in table["keys"]))
                registration = table if covered else {}
            else:
                candidates = registered.get(key, [])
                if len(candidates) != 1:
                    reason = ("FMOD 中没有登记与成品相对路径完全一致的素材。" if not candidates else
                              "FMOD 中存在多个相同路径的素材登记，映射有歧义。")
                    result["unmapped"].append({"source_path": str(source), "relative_path": relative.as_posix(), "reason": reason})
                    continue
                registration = candidates[0]
            target = assets_root / relative
            _plain_directory_chain(target.parent)
            row = {"source_path": str(source), "target_path": str(target), "relative_path": relative.as_posix(),
                   "source_relative_path": source_relative.as_posix(), "explicit_asset_mapping": explicit,
                   "metadata_path": registration.get("metadata_path", ""), "object_id": registration.get("object_id", ""),
                   "source_identity": None, "target_identity": None, "source_sha256": None,
                   "target_sha256": None, "action": "copy"}
            try:
                _regular(source)
                row["source_identity"] = _identity(source)
                if row["source_identity"][0] <= 0:
                    raise FmodError("成品源文件为空，不能同步到 FMOD。")
            except (OSError, ValueError) as exc:
                result["missing"].append({**row, "reason": str(exc), "source_missing": True})
                if not land_audio_tables:
                    result["mappings"].append(row)
                    continue
                row["source_identity"] = None
            try:
                _regular(target)
                row["target_identity"] = _identity(target)
            except FileNotFoundError:
                if explicit and not land_audio_tables:
                    result["unmapped"].append({**row, "reason": "准确映射的 FMOD 目标素材缺失，未自动创建或猜测其他位置。"})
                    continue
                if not land_audio_tables:
                    result["missing"].append({**row, "reason": "已登记的 FMOD 素材文件缺失。"})
                    result["mappings"].append(row)
                    continue
            except (OSError, ValueError) as exc:
                result["unmapped"].append({**row, "reason": str(exc)})
                continue
            if land_audio_tables and (not covered or row["target_identity"] is None):
                reasons = []
                if not covered:
                    reasons.append("未核实 FMOD AudioTable 映射")
                if row["target_identity"] is None:
                    reasons.append("原目标 WAV 不存在")
                result["asset_warnings"].append({"relative_path": row["relative_path"], "reason": "，".join(reasons),
                    "missing_target": row["target_identity"] is None, "reference_confirmed": covered})
            if row["source_identity"] is None or row["target_identity"] is None:
                result["mappings"].append(row)
                continue
            row["action"] = "overwrite"
            same = os.path.samefile(source, target)
            if not same and row["source_identity"][0] == row["target_identity"][0]:
                row["source_sha256"] = _cached_asset_sha(source, row["source_identity"], cancelled)
                row["target_sha256"] = _cached_asset_sha(target, row["target_identity"], cancelled)
                same = row["source_sha256"] == row["target_sha256"]
            if same:
                row["action"] = "same"
                result["matched"] += 1
            else:
                result["mismatches"].append({**row, "reason": "FMOD 已登记素材与当前成品字节不一致。"})
            result["mappings"].append(row)
        if not result["products"]:
            result["unmapped"].append({"reason": "当前核对范围没有成品，未启用 FMOD 构建。"})
        # Check the stable snapshot again after any necessary payload reads.
        for path, identity in identities.items():
            if _identity(path) != identity:
                raise FmodError("FMOD 素材登记在核对期间改变，请重新检查。")
        result["can_synchronize"] = (bool(result["products"]) and not result["unmapped"]
            and len(result["mappings"]) == len(result["products"])
            and all(row["source_identity"] for row in result["mappings"]))
        result["verified"] = result["can_synchronize"] and result["matched"] == len(result["products"])
        if result["can_synchronize"] and result.get("asset_warnings"):
            result["message"] = tr("有 {count} 个素材目标缺少 FMOD 映射或原素材，可继续构建",
                                   count=len(result["asset_warnings"]))
        elif result["verified"]:
            result["message"] = "当前范围的成品与 FMOD 已登记素材路径和字节一致；未进行音质验收。"
        elif result["can_synchronize"]:
            result["message"] = "FMOD 素材已准确映射；构建时将备份并替换与当前成品不同的对应素材。"
        elif land_audio_tables and result["unmapped"]:
            first = result["unmapped"][0]
            result["message"] = "陆战 FMOD 有 {} 个素材目标未核实：{}（{}）".format(
                len(result["unmapped"]), first.get("relative_path", ""), first["reason"])
        elif land_audio_tables and result["missing"]:
            result["message"] = "陆战 FMOD 缺少成品或成品不可用：{}".format(result["missing"][0]["source_path"])
    except InterruptedError:
        raise
    except (OSError, ValueError, TypeError, KeyError) as exc:
        result["metadata_errors"].append(str(exc))
        result["message"] = "FMOD 素材核对受阻：{detail}".format(detail=exc)
        result["can_synchronize"] = result["verified"] = False
    result["required_count"] = len(result["products"])
    result["signature"] = _asset_signature(result)
    return result


def _asset_signature(plan):
    return object_hash({"direct_vws": bool(plan.get("direct_vws")),
        "project_path": plan.get("fmod_info", {}).get("project_path"),
        "product_root": plan.get("product_root"), "assets_root": plan.get("assets_root"),
        "metadata_identities": plan.get("metadata_identities"),
        "required": [{"source": str(item.get("expected_path") or item.get("source_path") or ""),
                      "asset_relative_path": item.get("asset_relative_path"), "item_id": item.get("item_id")}
                     for item in plan.get("products", [])],
        "mappings": [{key: row.get(key) for key in ("source_path", "target_path", "relative_path", "source_relative_path", "explicit_asset_mapping", "metadata_path",
            "object_id", "source_identity", "target_identity", "action")} for row in plan.get("mappings", [])]})


def _verify_asset_plan(plan, *, installed=None, rows=None, metadata=True):
    if metadata:
        if plan.get("signature") != _asset_signature(plan):
            raise FmodError("FMOD 素材预览身份不一致，请重新核对。")
        for path, identity in plan["metadata_identities"].items():
            if _identity(path) != identity:
                raise FmodError("FMOD 素材映射已改变，请重新预览后同步。")
    for row in plan["mappings"] if rows is None else rows:
        source, target = Path(row["source_path"]), Path(row["target_path"])
        relative = Path(row["relative_path"])
        source_relative = Path(row.get("source_relative_path", row["relative_path"]))
        if (relative.is_absolute() or ".." in relative.parts
                or source_relative.is_absolute() or ".." in source_relative.parts
                or source != Path(plan["product_root"]) / source_relative
                or target != Path(plan["assets_root"]) / relative):
            raise FmodError("FMOD 素材预览路径不一致，未同步未知文件。")
        _plain_directory_chain(source.parent)
        _plain_directory_chain(target.parent)
        if _identity(_regular(source)) != row["source_identity"]:
            raise FmodError("成品在同步前改变，未覆盖 FMOD 素材。")
        expected = (installed or {}).get(str(target), row["target_identity"])
        try:
            identity = _identity(_regular(target))
        except FileNotFoundError:
            identity = None
        if identity != expected:
            raise FmodError("FMOD 素材在同步前改变，未覆盖其他操作的新文件。")


def _copy_asset(source, destination, identity, digest=None, cancelled=None):
    if _identity(_regular(source)) != identity:
        raise FmodError("素材在复制前改变，未继续同步。")
    hasher = hashlib.sha256()
    destination.parent.mkdir(parents=True, exist_ok=True)
    _plain_directory_chain(destination.parent)
    with Path(source).open("rb") as incoming, Path(destination).open("xb") as outgoing:
        while True:
            _cancel_assets(cancelled)
            data = incoming.read(256 * 1024)
            if not data:
                break
            outgoing.write(data)
            hasher.update(data)
        outgoing.flush()
        os.fsync(outgoing.fileno())
    actual = hasher.hexdigest()
    if _identity(source) != identity or (digest is not None and digest != actual):
        raise FmodError("素材在复制期间改变，未采用不一致副本。")
    _cache_put(_ASSET_HASH_CACHE, (os.path.normcase(str(source)), tuple(identity)), actual)
    _cache_put(_ASSET_HASH_CACHE, (os.path.normcase(str(destination)), tuple(_identity(destination))), actual)
    return actual



def inspect_existing_vws(info, product_root, products, cancelled=None, *, target_scope=None):
    """Map the three VWS folders by filename without AudioFile metadata."""
    project = _absolute(info["project_path"]).resolve()
    root = _absolute(product_root)
    _plain_directory_chain(root)
    root = root.resolve()
    assets = project.parent / "Assets"
    result = {"direct_vws": True, "verified": False, "can_synchronize": False,
              "matched": 0, "missing": [], "mismatches": [], "unmapped": [],
              "mappings": [], "metadata_errors": [], "metadata_identities": {},
              "products": copy.deepcopy(list(products)), "product_root": str(root),
              "assets_root": str(assets), "fmod_info": copy.deepcopy(info)}
    try:
        if (info.get("project_error")
                or Path(info.get("asset_mapping", {}).get("assets_root", "")) != assets):
            raise FmodError("所选工程必须使用工程旁 Assets；未同步素材。")
        _plain_directory_chain(assets / "vws")
        # Resolve actual existing casing only in the three scoped directories.
        by_role = {}
        for role in ("betty", "rita", "xiao906"):
            folder = assets / "vws" / role
            _plain_directory_chain(folder)
            if target_scope is not None:
                if not folder.is_dir():
                    raise FmodError(f"VWS 角色目录不存在：{folder}")
                by_role[role] = {name.casefold(): folder / name for name in target_scope[role]}
                continue
            with os.scandir(folder) as items:
                paths = {}
                for item in items:
                    key = item.name.casefold()
                    if key in paths:
                        raise FmodError("VWS 角色目录存在大小写歧义，未同步：{}".format(folder))
                    paths[key] = Path(item.path)
            by_role[role] = paths
        seen = set()
        for row in result["products"]:
            _cancel_assets(cancelled)
            relative = _asset_relative(row["asset_relative_path"])
            if (len(relative.parts) != 3 or relative.parts[0] != "vws"
                    or relative.parts[1] not in by_role or relative.suffix.casefold() != ".wav"):
                raise FmodError("VWS 素材范围不正确，未同步。")
            source = _absolute(row["expected_path"])
            source_relative = source.relative_to(root)
            _plain_directory_chain(source)
            source_identity = _identity(_regular(source))
            key = relative.as_posix().casefold()
            if key in seen:
                raise FmodError("VWS 素材目标重复，未同步。")
            seen.add(key)
            target = by_role[relative.parts[1]].get(relative.name.casefold())
            target_identity = None
            if target_scope is not None and target is None:
                raise FmodError(f"VWS 素材不属于所选工程的角色映射：{relative}")
            if target is None or target_scope is not None and not os.path.lexists(target):
                target = assets / relative
            else:
                _plain_directory_chain(target)
                target = _regular(target).resolve()
                target_identity = _identity(target)
                if target.stat().st_nlink != 1:
                    raise FmodError("VWS 素材有硬链接，未覆盖：{}".format(target))
            if target.relative_to(assets).as_posix().casefold() != key:
                raise FmodError("VWS 素材目标不在原工程对应目录，未同步。")
            result["mappings"].append(dict(source_path=str(source), target_path=str(target),
                relative_path=str(target.relative_to(assets)), source_relative_path=str(source_relative),
                source_identity=source_identity, target_identity=target_identity,
                action=("create" if target_identity is None else
                        "same" if source_identity == target_identity else "replace")))
        result["matched"] = len(result["mappings"])
        result["can_synchronize"] = not result["missing"] and bool(result["mappings"])
        result["verified"] = result["can_synchronize"]
        result["message"] = ("已核对三个 VWS 目录，仅向独立空战副本同步 WAV。" if result["verified"] else
                             "三个角色目录中没有可同步的 WAV。")
    except InterruptedError:
        raise
    except (OSError, ValueError, TypeError, KeyError) as exc:
        result["metadata_errors"].append(str(exc))
        result["message"] = "VWS 原目录核对受阻：{}".format(exc)
    result["required_count"] = len(result["products"])
    result["signature"] = _asset_signature(result)
    return result


def _stage_vws_for_build(plan, cancelled, restore):
    import tempfile

    updated = []
    for row in plan["mappings"]:
        _cancel_assets(cancelled)
        source, target = Path(row["source_path"]), Path(row["target_path"])
        expected = row["target_identity"]
        source_id = row["source_identity"]
        if row["action"] != "same":
            with source.open("rb") as incoming:
                equal = expected is not None and source_id[0] == expected[0]
                if equal:
                    with target.open("rb") as current:
                        while True:
                            _cancel_assets(cancelled)
                            chunk = incoming.read(256 * 1024)
                            if chunk != current.read(len(chunk)):
                                equal = False
                                break
                            if not chunk:
                                break
                if not equal:
                    incoming.seek(0)
                    handle = tempfile.NamedTemporaryFile(prefix=".vocalis-sync-", suffix=".tmp",
                                                         dir=target.parent, delete=False)
                    temporary = Path(handle.name)
                    try:
                        with handle:
                            while chunk := incoming.read(256 * 1024):
                                _cancel_assets(cancelled)
                                handle.write(chunk)
                        _verify_asset_plan(plan, rows=[row], metadata=False)
                        restore.reserve(target, expected)
                        restore.publish(temporary, target)
                    finally:
                        temporary.unlink(missing_ok=True)
                    updated.append(str(target))
                    row["target_identity"] = restore.installed[target]
                else:
                    _verify_asset_plan(plan, rows=[row], metadata=False)
        row["action"] = "same"
    plan["signature"] = _asset_signature(plan)
    return {"status": "succeeded", "updated": updated, "backups": [], "plan": plan,
            "message": "本次构建的 VWS 素材已就绪。"}


def _synchronize_existing_vws(plan, cancelled, restore=None):
    """Copy exact WAV bytes into the existing role directories."""
    _verify_asset_plan(plan)
    if restore is not None:
        return _stage_vws_for_build(plan, cancelled, restore)
    touched = []
    total = 0
    try:
        for row in plan["mappings"]:
            _cancel_assets(cancelled)
            if row["action"] == "same":
                continue
            source, target = Path(row["source_path"]), Path(row["target_path"])
            expected = row["target_identity"]
            previous_size = expected[0] if expected is not None else 0
            # Bound rollback storage without writing sidecars.
            if total + previous_size + row["source_identity"][0] > 256 * 1024 * 1024:
                raise FmodError("VWS 素材超出本次内存回退上限，未继续覆盖。")
            with source.open("rb") as incoming:
                if _identity(source) != row["source_identity"]:
                    raise FmodError("VWS 成品在复制前改变，未覆盖：{}".format(source))
                payload = incoming.read(row["source_identity"][0] + 1)
            if _identity(source) != row["source_identity"] or len(payload) != row["source_identity"][0]:
                raise FmodError("VWS 成品在读取时改变，未覆盖：{}".format(source))
            with target.open("xb" if expected is None else "r+b") as current:
                stat_result = os.fstat(current.fileno())
                if expected is None:
                    touched.append((target, None, [stat_result.st_ino, stat_result.st_dev]))
                else:
                    if _identity(target) != expected or stat_result.st_nlink != 1:
                        raise FmodError("VWS 素材在同步前改变，未覆盖：{}".format(target))
                    previous = current.read(previous_size + 1)
                    if _identity(target) != expected or len(previous) != previous_size:
                        raise FmodError("VWS 素材在读取时改变，未覆盖：{}".format(target))
                    if payload == previous:
                        row["action"] = "same"
                        continue
                    touched.append((target, previous, expected[3:]))
                    total += len(previous)
                row["action"] = "same"
                current.seek(0)
                current.write(payload)
                current.truncate()
                current.flush()
                if os.fstat(current.fileno()).st_size != len(payload):
                    raise FmodError("VWS 写入大小不匹配：{}".format(target))
            row["target_identity"] = _identity(target)
        _cancel_assets(cancelled)
    except Exception as exc:
        failures = []
        for target, previous, file_key in reversed(touched):
            try:
                _plain_directory_chain(target)
                if _regular(target).stat().st_nlink != 1 or _identity(target)[3:] != file_key:
                    raise FmodError("目标发生变化")
                if previous is None:
                    target.unlink()
                else:
                    with target.open("r+b") as dest:
                        dest.write(previous)
                        dest.truncate()
            except (OSError, ValueError) as restoration:
                failures.append("{}: {}".format(target, restoration))
        return {"status": "cancelled" if isinstance(exc, InterruptedError) else "failed",
                "updated": [], "rollback_complete": not failures, "rollback_errors": failures,
                "message": "VWS 同步未完成：{}{}".format(exc, "；部分原文件未能恢复。" if failures else "")}
    plan["signature"] = _asset_signature(plan)
    return {"status": "succeeded", "updated": [str(row[0]) for row in touched],
            "backups": [], "plan": plan, "message": "已直接复制并核对 VWS WAV。"}


def synchronize_product_assets(mapping_plan, cancelled=None, *, _lease=None, restore=None):
    """Explicit, previewed exact copies only. Unknown Assets are never touched.

    Existing destinations get independent retained backups. Staged copies are
    prepared before publication. An error/cancellation compensates every file
    already published, provided another writer has not replaced it meanwhile.
    The retained manifest records incomplete recovery instead of overwriting it.
    """
    from .audio_export import _publication_lock
    from .storage import retry_on_transient_handle
    plan = copy.deepcopy(mapping_plan)
    if not plan.get("can_synchronize") or plan.get("metadata_errors") or plan.get("unmapped"):
        raise FmodError("FMOD 素材映射不完整或有歧义，未执行同步。")
    _cancel_assets(cancelled)
    with _lease_guard(plan["fmod_info"]["project_path"], _lease):
        if plan.get("direct_vws"):
            return _synchronize_existing_vws(plan, cancelled, restore)
        _verify_asset_plan(plan)
        changes = [row for row in plan["mappings"] if row["action"] != "same"]
        if not changes:
            return {"status": "succeeded", "updated": [], "backups": [], "plan": plan,
                    "message": "FMOD 已登记素材已与当前成品一致，无需复制。"}
        project = Path(plan["fmod_info"]["project_path"]).parent
        backup_parent = project / ".vocalis-asset-backups"
        _plain_directory_chain(backup_parent)
        backup_root = backup_parent / uuid.uuid4().hex
        backup_root.mkdir(parents=True, exist_ok=False)
        manifest_path = backup_root / "manifest.json"
        journal = {"schema_version": 1, "status": "preparing", "created_at": utc_now(),
                   "project_path": str(project), "entries": [], "updated": [], "rollback_errors": []}
        backups, stages, installed = [], [], {}
        rows_by_target = {row["target_path"]: row for row in changes}
        write_json(manifest_path, journal)
        try:
            for row in changes:
                _cancel_assets(cancelled)
                source, target = Path(row["source_path"]), Path(row["target_path"])
                target.parent.mkdir(parents=True, exist_ok=True)
                _plain_directory_chain(target.parent)
                entry = {"source_path": str(source), "target_path": str(target), "backup_path": "",
                         "previous_identity": row["target_identity"], "source_identity": row["source_identity"]}
                if row["target_identity"] is not None:
                    backup = backup_root / "originals" / Path(row["relative_path"])
                    with _publication_lock(target):
                        _verify_asset_plan(plan, rows=[row], metadata=False)
                        entry["backup_sha256"] = _copy_asset(target, backup, row["target_identity"], row["target_sha256"], cancelled)
                    entry["backup_path"] = str(backup)
                    entry["backup_identity"] = _identity(backup)
                    backups.append(str(backup))
                stage = target.parent / (".vocalis-sync-" + uuid.uuid4().hex + ".tmp")
                stages.append(stage)
                entry["stage_path"] = str(stage)
                entry["copied_sha256"] = _copy_asset(source, stage, row["source_identity"], row["source_sha256"], cancelled)
                journal["entries"].append(entry)
            _verify_asset_plan(plan)
            journal["status"] = "publishing"
            write_json(manifest_path, journal)
            for entry in journal["entries"]:
                _cancel_assets(cancelled)
                target, stage = Path(entry["target_path"]), Path(entry["stage_path"])
                with _publication_lock(target):
                    _verify_asset_plan(plan, installed=installed, rows=[rows_by_target[str(target)]], metadata=False)
                    retry_on_transient_handle(lambda: os.replace(stage, target))
                    installed[str(target)] = _identity(target)
                    _cache_put(_ASSET_HASH_CACHE, (os.path.normcase(str(target)), tuple(installed[str(target)])), entry["copied_sha256"])
                    journal["updated"].append(str(target))
                    write_json(manifest_path, journal)
            _verify_asset_plan(plan, installed=installed)
            refreshed = copy.deepcopy(plan)
            copied = {entry["target_path"]: entry["copied_sha256"] for entry in journal["entries"]}
            for row in refreshed["mappings"]:
                if row["target_path"] in installed:
                    row["target_identity"] = installed[row["target_path"]]
                    row["source_sha256"] = row["target_sha256"] = copied[row["target_path"]]
                row["action"] = "same"
            refreshed.update(verified=True, missing=[], mismatches=[], matched=len(refreshed["mappings"]))
            refreshed["signature"] = _asset_signature(refreshed)
            refreshed["message"] = "当前范围的成品与 FMOD 已登记素材路径和字节一致；未进行音质验收。"
            journal.update(status="completed", completed_at=utc_now())
            write_json(manifest_path, journal)
            return {"status": "succeeded", "updated": list(installed), "backups": backups,
                    "manifest_path": str(manifest_path), "plan": refreshed,
                    "message": "已同步准确映射的 FMOD 素材，原文件备份保留；未自动构建。"}
        except Exception as exc:
            for entry in reversed(journal["entries"]):
                target = Path(entry["target_path"])
                if str(target) not in installed:
                    continue
                try:
                    with _publication_lock(target):
                        if _identity(_regular(target)) != installed[str(target)]:
                            raise FmodError("目标已被其他操作改变，未覆盖；请从保留备份恢复。")
                        if entry["backup_path"]:
                            restore = target.parent / (".vocalis-restore-" + uuid.uuid4().hex + ".tmp")
                            stages.append(restore)
                            _copy_asset(Path(entry["backup_path"]), restore, entry["backup_identity"], entry["backup_sha256"])
                            retry_on_transient_handle(lambda: os.replace(restore, target))
                        else:
                            target.unlink()
                except Exception as recovery:
                    journal["rollback_errors"].append({"target_path": str(target), "error": str(recovery)})
            journal.update(status="rollback_incomplete" if journal["rollback_errors"] else "rolled_back", error=str(exc))
            try:
                write_json(manifest_path, journal)
            except OSError as recovery:
                journal["rollback_errors"].append({"target_path": str(manifest_path), "error": str(recovery)})
            return {"status": "cancelled" if isinstance(exc, InterruptedError) else "failed", "updated": [],
                    "backups": backups, "manifest_path": str(manifest_path), "plan": plan,
                    "rollback_complete": not journal["rollback_errors"], "rollback_errors": journal["rollback_errors"],
                    "error": str(exc), "message": "FMOD 素材同步未完成；请查看错误和保留的备份记录。"}
        finally:
            for stage in stages:
                try:
                    if stage.is_file() and not stage.is_symlink():
                        stage.unlink()
                except OSError:
                    pass


def prepare_build(executable, project_path, platform="", *, build_bank="", build_banks=()):
    info = inspect_fmod(executable, project_path, platform, build_bank=build_bank, build_banks=build_banks)
    if not info["can_build"]:
        raise FmodError(info["message"])
    return {**info, "baseline": _bank_snapshot(info["output_paths"]), "prepared_at": utc_now()}


@contextmanager
def _build_lease(project_path):
    key = os.path.normcase(str(Path(project_path).resolve()))
    with _LOCK_GUARD:
        lock = _BUILD_LOCKS.setdefault(key, threading.Lock())
    if not lock.acquire(blocking=False):
        raise FmodError("同一 FMOD 工程已有构建正在执行，请等待完成。")
    handle = kernel = None
    acquired = False
    token = object()
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
            kernel.CreateMutexW.restype = wintypes.HANDLE
            kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel.ReleaseMutex.argtypes = [wintypes.HANDLE]
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            name = "Local\\VocalisStudio-FMOD-" + hashlib.sha256(key.encode("utf-8")).hexdigest()
            handle = kernel.CreateMutexW(None, False, name)
            if not handle or kernel.WaitForSingleObject(handle, 0) not in (0, 0x80):
                raise FmodError("同一 FMOD 工程已有构建正在执行，请等待完成。")
            acquired = True
        with _LOCK_GUARD:
            _ACTIVE_BUILD_LEASES[key] = (threading.get_ident(), token)
        yield token
    finally:
        with _LOCK_GUARD:
            if _ACTIVE_BUILD_LEASES.get(key) == (threading.get_ident(), token):
                _ACTIVE_BUILD_LEASES.pop(key, None)
        if handle:
            if acquired:
                kernel.ReleaseMutex(handle)
            kernel.CloseHandle(handle)
        lock.release()


@contextmanager
def _lease_guard(project_path, token=None):
    """Only this thread's live opaque lease may cover sync plus build."""
    if token is None:
        with _build_lease(project_path) as lease:
            yield lease
        return
    key = os.path.normcase(str(Path(project_path).resolve()))
    with _LOCK_GUARD:
        valid = _ACTIVE_BUILD_LEASES.get(key) == (threading.get_ident(), token)
    if not valid:
        raise FmodError("FMOD 同步与构建租约无效，未绕过工程锁。")
    yield token


def execute_synchronized_build(plan, mapping_plan, log=None, progress=None, cancelled=None, *,
                               rwr=None, rwr_overlay=None, eagle_overlay=None, stage=None, deliver=None):
    """Keep the project lease until Bank delivery and VWS restoration finish."""
    from .fmod_asset_restore import BuildAssetRestore
    if Path(plan["project_path"]).resolve() != Path(mapping_plan["fmod_info"]["project_path"]).resolve():
        raise FmodError("素材同步与构建不是同一个 FMOD 工程。")
    assets_context = BuildAssetRestore(mapping_plan["assets_root"]) if mapping_plan.get("direct_vws") else nullcontext()
    with _build_lease(plan["project_path"]) as lease, assets_context as restore:
        event_identities = {}
        event_edits = rwr_overlay(plan, event_identities) if rwr_overlay else None
        if progress:
            progress("正在同步本次准确映射的 FMOD 素材。")
        if stage:
            stage("sync")
        synchronized = synchronize_product_assets(mapping_plan, cancelled=cancelled, _lease=lease,
                                                  **({"restore": restore} if restore else {}))
        if synchronized.get("status") != "succeeded":
            return {"status": synchronized.get("status", "failed"), "exit_code": None,
                "outputs": [], "output_paths": plan.get("output_paths", []),
                "logs": [], "log_path": "", "asset_sync": synchronized,
                "message": synchronized.get("message", "FMOD 素材同步失败，未启动构建。")}
        ready = copy.deepcopy(plan)
        ready["product_assets"] = synchronized["plan"]
        try:
            guards = {}
            if rwr is not None:
                from . import fmod_rwr
                if stage:
                    stage("rwr")
                if progress:
                    progress("角色素材已同步，正在准备 RWR（保留首声，关闭蜂鸣器循环）。" if event_edits else
                             "角色素材已同步，正在准备带蜂鸣 RWR（两条人声，保留原版蜂鸣）。")
                stamps, backup, guards = rwr(ready, ready["product_assets"])
                if not stamps.keys() <= ready["product_assets"]["metadata_identities"].keys():
                    raise FmodError("RWR 元数据超出本次已核实的同步范围。")
                ready["product_assets"]["metadata_identities"].update(stamps)
                ready["product_assets"]["signature"] = _asset_signature(ready["product_assets"])
                if log:
                    log("RWR / previous Bank backup: " + backup)
            if eagle_overlay is not None:
                if stage:
                    stage("rwr")
                overlay = eagle_overlay(ready)
            elif event_edits:
                overlay = fmod_rwr.temporary_event_overlay(event_edits, backup, cancelled,
                                                           expected=event_identities)
            else:
                overlay = nullcontext()
            with overlay as report:
                result = execute_build(ready, log=log, progress=progress, cancelled=cancelled, _lease=lease,
                                       **({"stage": stage} if stage else {}))
            if eagle_overlay is not None:
                result["rwr"] = report
            if rwr is not None and result.get("status") == "succeeded":
                per_output = [{Path(p).name.casefold() for p in result.get("outputs", [])
                               if Path(p).parent == Path(folder)} for folder in ready["output_paths"]]
                try:
                    rwr_unchanged = all(_identity(_regular(path)) == identity for path, identity in guards.items())
                except (OSError, ValueError):
                    rwr_unchanged = False
                if not rwr_unchanged or not all(set(fmod_rwr.RWR_BANK_NAMES) <= names for names in per_output):
                    result.update(status="unverified", message="未确认本次同时更新了 aircraft_gui Bank 对或 RWR 素材已变化。")
        except Exception as exc:
            was_cancelled = isinstance(exc, InterruptedError)
            message = "FMOD 构建已取消：{detail}" if was_cancelled else "FMOD 构建失败：{detail}"
            result = {"status": "cancelled" if was_cancelled else "failed", "exit_code": None,
                "outputs": [], "output_paths": ready.get("output_paths", []),
                "logs": [str(exc)], "log_path": str(ready.get("log_path", "")),
                "project_path": ready["project_path"], "asset_sync": synchronized,
                "error": str(exc), "message": message.format(detail=str(exc)), "finished_at": utc_now()}
        result["asset_sync"] = synchronized
        if deliver:
            result = deliver(result)
        if restore is not None:
            result["asset_restore"] = restore.report
        return result


def _stop_build_process(process, job, *, confirm_job_empty=False):
    """Reap this CLI only; Job termination also owns its child processes."""
    if confirm_job_empty:
        try:
            job.terminate()
            exit_code = process.wait(timeout=2)
            deadline = time.monotonic() + 2
            while job.active_processes():
                if time.monotonic() >= deadline:
                    raise FmodError("FMOD 进程组清理后仍有活动进程。")
                time.sleep(.05)
            return exit_code
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise FmodError("FMOD 进程组清理未完整确认：" + str(exc)) from exc

    failures, exit_code = [], None
    def close_job():
        if job is not None:
            try:
                job.close()
            except OSError as exc:
                failures.append("Windows Job close: " + str(exc))
    try:
        if job is not None:
            try:
                job.terminate()
            except OSError as exc:
                # A Job failure must never skip reaping the exact CLI handle.
                failures.append("Windows Job terminate: " + str(exc))
        if process.poll() is None:
            try:
                process.terminate()
            except OSError as exc:
                failures.append("CLI terminate: " + str(exc))
        try:
            exit_code = process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            close_job()
            if process.poll() is None:
                try:
                    process.kill()
                except OSError as exc:
                    failures.append("CLI kill: " + str(exc))
            try:
                exit_code = process.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired) as exc:
                failures.append("CLI wait: " + str(exc))
        except OSError as exc:
            failures.append("CLI wait: " + str(exc))
    finally:
        close_job()
    if failures:
        raise FmodError("FMOD 进程清理未完整确认：{detail}".format(detail="; ".join(failures)))
    return exit_code


def _fmod_log_owned_by(path, pid):
    """Ask Restart Manager for the process using this specific open file."""
    import ctypes as c
    from ctypes import wintypes as w

    class ProcessInfo(c.Structure):
        _fields_ = [("pid", w.DWORD), ("started", w.FILETIME), ("name", w.WCHAR * 256),
                    ("service", w.WCHAR * 64), ("type", c.c_int), ("status", w.ULONG),
                    ("session", w.DWORD), ("restartable", w.BOOL)]

    api = c.WinDLL("Rstrtmgr")
    api.RmStartSession.argtypes = (c.POINTER(w.DWORD), w.DWORD, w.LPWSTR)
    api.RmRegisterResources.argtypes = (w.DWORD, w.UINT, c.POINTER(w.LPCWSTR),
                                       w.UINT, c.c_void_p, w.UINT, c.c_void_p)
    api.RmGetList.argtypes = (w.DWORD, c.POINTER(w.UINT), c.POINTER(w.UINT),
                             c.POINTER(ProcessInfo), c.POINTER(w.DWORD))
    api.RmEndSession.argtypes = (w.DWORD,)
    session = w.DWORD()
    if api.RmStartSession(c.byref(session), 0, c.create_unicode_buffer(33)):
        return False
    try:
        files = (w.LPCWSTR * 1)(str(path))
        if api.RmRegisterResources(session, 1, files, 0, None, 0, None):
            return False
        needed, count, reason = w.UINT(), w.UINT(16), w.DWORD()
        owners = (ProcessInfo * count.value)()
        if api.RmGetList(session, c.byref(needed), c.byref(count), owners, c.byref(reason)):
            return False
        return any(owner.pid == pid for owner in owners[:count.value])
    finally:
        api.RmEndSession(session)


def _closed_fmod_build_log(path, project_path, bank, platforms):
    pattern = r"^- \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} (.+)$"
    lines = path.read_text(encoding="utf-8-sig", errors="replace").strip().splitlines()
    if not lines:
        return False
    closing = re.fullmatch(pattern, lines[-1])
    if not closing or not closing[1].startswith("Closing Logging: "):
        return False
    if os.path.normcase(closing[1].removeprefix("Closing Logging: ")) != os.path.normcase(str(path)):
        return False
    records = {match[1] for line in lines if (match := re.fullmatch(pattern, line))}
    projects = [match[1] for record in records
                if (match := re.fullmatch(r'\[Command Line\]Loading project "(.+)"\.\.\.', record))]
    return (len(projects) == 1 and os.path.normcase(projects[0]) == os.path.normcase(project_path)
            and "[Command Line]Build completed successfully." in records
            and all(f'[Command Line]Build Status: Building "{bank}" for {platform}...' in records
                    for platform in platforms))


def _run_build_process(current, log, stream, cancelled, *, bank="", before=None):
    events, reader_done = queue.Queue(), threading.Event()
    process = job = reader = None
    logs, was_cancelled = [], False
    cleanup = None
    log_base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    log_dir = (Path(log_base) / "FMOD Studio" / "Logs"
               if os.name == "nt" and bank and current["version"] in ("2.02.22", "2.02.26") and log_base else None)
    seen_logs = set(log_dir.glob("*_log.txt")) if log_dir else set()
    native_log = native_identity = last_read = grace_until = None
    next_log_check = 0
    try:
        if os.name == "nt":
            from voicepack_backend.win_job import WindowsJob
            job = WindowsJob()
        process = subprocess.Popen(current["argv"], cwd=current["cwd"], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if job is not None:
            job.assign(process.pid)
        if process.stdout is None:
            raise FmodError("FMOD 构建没有可读取的日志管道。")

        def read_output():
            try:
                for line in process.stdout:
                    events.put(("line", line.rstrip("\r\n")))
            except Exception as exc:
                events.put(("error", str(exc)))
            finally:
                reader_done.set()

        reader = threading.Thread(target=read_output, name="FMOD-build-output", daemon=True)
        reader.start()
        exited_at = None

        def record(value):
            logs.append(value)
            if stream:
                stream.write(value + "\n")
                stream.flush()
            if log:
                try:
                    log(value)
                except (RuntimeError, ReferenceError):
                    pass

        while True:
            if cancelled and cancelled():
                was_cancelled = True
                _stop_build_process(process, job)
                break
            now = time.monotonic()
            if process.poll() is not None:
                if reader_done.is_set() and events.empty():
                    break
                exited_at = exited_at or now
                if now - exited_at > 1 and job is not None:
                    # A child can keep the pipe open after the CLI has exited.
                    job.close()
                if now - exited_at > 3:
                    raise FmodError("FMOD 构建已退出，但其日志管道未能关闭。")
            elif grace_until is not None and now >= grace_until:
                exit_code = _stop_build_process(process, job, confirm_job_empty=True)
                cleanup = {"forced_exit_code": exit_code, "native_log": str(native_log),
                           "job_active_processes": 0}
                record(f"{bank}：FMOD 未正常退出，已清理（原生日志：{native_log}）")
                break
            elif log_dir and grace_until is None and now >= next_log_check:
                next_log_check = now + .25
                try:
                    if native_log is None:
                        for candidate in sorted(set(log_dir.glob("*_log.txt")) - seen_logs):
                            info = candidate.stat()
                            if not info.st_size:
                                continue
                            seen_logs.add(candidate)
                            if _fmod_log_owned_by(candidate, process.pid):
                                native_log = candidate
                                native_identity = (info.st_dev, info.st_ino)
                                break
                    if native_log is not None:
                        info = native_log.stat()
                        stamp = (info.st_mtime_ns, info.st_size)
                        if (info.st_dev, info.st_ino) == native_identity and stamp != last_read:
                            last_read = stamp
                            platforms = [current["platform"]] if current["platform"] else current["platforms"]
                            if _closed_fmod_build_log(native_log, current["project_path"], bank, platforms):
                                expected = {bank + ".bank", bank + ".assets.bank"}
                                snapshot = _bank_snapshot(current["output_paths"], expected)
                                fresh = _changed_bank_paths(before, snapshot, expected)
                                if _platforms_have_bank_outputs(fresh, current["output_paths"], expected):
                                    grace_until = time.monotonic() + 5
                except OSError:
                    # A missing or inaccessible native log cannot authorize cleanup.
                    pass
            try:
                kind, value = events.get(timeout=.05)
            except queue.Empty:
                continue
            if kind == "error":
                raise FmodError("FMOD 构建日志读取失败：{detail}".format(detail=value))
            record(value)
        exit_code = None if cleanup is not None else process.wait(timeout=2)
        return exit_code, logs, process.pid, was_cancelled, cleanup
    finally:
        if process is not None and process.poll() is None:
            _stop_build_process(process, job)
        if job is not None:
            job.close()
        if reader is not None:
            reader.join(timeout=2)
        if process is not None and (reader is None or not reader.is_alive()):
            close = getattr(process.stdout, "close", None)
            if close:
                close()


def _changed_bank_paths(before, after, expected_names=()):
    # Filesystem clock/precision can differ from the local wall clock.
    return [path for path, identity in after.items() if identity[0] > 0
            and identity != before.get(path)
            and (not expected_names or Path(path).name.casefold() in expected_names)]


def _platforms_have_bank_outputs(files, output_paths, expected_names):
    return all({Path(path).name.casefold() for path in files if Path(path).parent == Path(output)}
               == expected_names for output in output_paths)


def execute_build(plan, log=None, progress=None, cancelled=None, *, _lease=None, stage=None,
                  _prepared_land=False):
    """Run only after the user's build action, inside AudioExportCoordinator.

    Only this invocation's headless CLI/job is terminated on cancellation;
    existing Studio GUI processes are never enumerated or touched. Output is
    drained independently so a silent CLI cannot block cancellation checks.
    """
    if cancelled and cancelled():
        return {"status": "cancelled", "exit_code": None, "outputs": [], "output_paths": plan.get("output_paths", []),
                "message": "FMOD 构建已在启动前取消。", "logs": [], "log_path": ""}
    with _lease_guard(plan["project_path"], _lease):
        product_assets = plan.get("product_assets")
        if product_assets is not None:
            if not product_assets.get("verified"):
                raise FmodError("FMOD 素材映射尚未核实，未启动构建。")
            _verify_asset_plan(product_assets)
        scope = {key: plan[key] for key in ("build_bank", "build_banks") if plan.get(key)}
        if _prepared_land:
            if _lease is None or plan.get("build_banks") not in _LAND_BANK_SCOPES or product_assets is not None:
                raise FmodError("陆战原地构建必须使用本次任务的工程租约和素材 Bank 范围。")
            current = plan
        else:
            current = inspect_fmod(plan["executable"], plan["project_path"], plan.get("platform", ""), **scope)
            if (not current["can_build"] or current["argv"] != plan.get("argv")
                    or current.get("argvs") != plan.get("argvs")
                    or current["output_paths"] != plan.get("output_paths")
                    or current.get("metadata_identities") != plan.get("metadata_identities")
                    or current.get("cli_identity") != plan.get("cli_identity")
                    or current.get("executable_identity") != plan.get("executable_identity")
                    or current.get("version_identity") != plan.get("version_identity")):
                raise FmodError("FMOD 程序或工程配置已改变，未执行过期构建请求。")
            baseline = _bank_snapshot(current["output_paths"])
            if baseline != plan.get("baseline"):
                raise FmodError("FMOD 输出目录在构建前改变，请重新检查后再构建。")
        if cancelled and cancelled():
            return {"status": "cancelled", "exit_code": None, "outputs": [], "output_paths": current["output_paths"],
                    "message": "FMOD 构建已在启动前取消。", "logs": [], "log_path": ""}
        land_banks = current.get("build_banks", ())
        land_outputs = {bank: {bank + ".bank", bank + ".assets.bank"} for bank in land_banks}
        names = sorted(set().union(*land_outputs.values())) if _prepared_land else ()
        if _prepared_land:
            baseline = _bank_snapshot(current["output_paths"], names)
        log_path = str(plan.get("log_path", ""))
        stream = None
        if log_path:
            destination = Path(log_path)
            destination.parent.mkdir(parents=True, exist_ok=True)
            stream = destination.open("x", encoding="utf-8")
        started = time.time_ns()
        commands = zip(land_banks, current["argvs"]) if land_banks else (("", current["argv"]),)
        eagle_bank = (AIRCRAFT_GUI_BANK if plan.get("rwr_profile") == "eagle_1127"
                      and current.get("build_bank") == AIRCRAFT_GUI_BANK else "")
        logs = []
        command_results = []
        exit_code = pid = after = None
        was_cancelled = False
        failed_bank = stale_bank = ""
        try:
            if land_banks and stage:
                stage("compile")
            for bank, argv in commands:
                if bank and cancelled and cancelled():
                    was_cancelled = True
                    break
                if progress:
                    progress("FMOD 正在构建 {}。".format(bank) if bank else
                             "FMOD 正在构建工程；本接口不提供可靠的百分比。")
                if not bank and stage:
                    stage("compile")
                previous = baseline if after is None else after
                exit_code, command_logs, pid, was_cancelled, cleanup = _run_build_process(
                    dict(current, argv=argv) if bank else current, log, stream, cancelled,
                    bank=bank or eagle_bank, before=previous)
                logs.extend(command_logs)
                if bank or eagle_bank:
                    outcome = {"bank": bank or eagle_bank, "pid": pid, "exit_code": exit_code}
                    if cleanup is not None:
                        outcome["cleanup"] = cleanup
                    command_results.append(outcome)
                if was_cancelled:
                    break
                if exit_code:
                    failed_bank = bank
                    after = None  # The failed process may still have changed outputs.
                    break
                if bank:
                    after = _bank_snapshot(current["output_paths"], names)
                    expected = land_outputs[bank]
                    refreshed = _changed_bank_paths(previous, after, expected)
                    if not _platforms_have_bank_outputs(refreshed, current["output_paths"], expected):
                        stale_bank = bank
                        break
        finally:
            if stream:
                stream.close()
        if was_cancelled:
            return {"status": "cancelled", "exit_code": exit_code, "outputs": [],
                "output_paths": current["output_paths"], "message": "FMOD 构建已取消，本次命令行进程已清理；未将部分 bank 标为成功。",
                "logs": logs, "log_path": log_path, "pid": pid,
                "project_path": current["project_path"], "started_ns": started, "finished_at": utc_now()}
        if progress:
            progress("FMOD 进程已结束，正在核对本次 bank 产物。")
        if stage:
            stage("verify")
        if after is None:
            after = _bank_snapshot(current["output_paths"], names)
        configuration_unchanged = True
        if not _prepared_land:
            final = inspect_fmod(plan["executable"], plan["project_path"], plan.get("platform", ""), **scope)
            configuration_unchanged = (final["can_build"] and all(final.get(key) == current.get(key)
                for key in ("metadata_identities", "cli_identity", "executable_identity", "version_identity", "argv", "argvs", "output_paths")))
        assets_unchanged = True
        if product_assets is not None:
            try:
                _verify_asset_plan(product_assets)
            except (OSError, ValueError, TypeError, KeyError):
                assets_unchanged = False
        expected_names = (set().union(*land_outputs.values()) if land_banks else
                          AIRCRAFT_GUI_OUTPUTS if scope else ())
        changed = _changed_bank_paths(baseline, after, expected_names)
        if expected_names:
            every_platform_has_banks = _platforms_have_bank_outputs(changed, current["output_paths"], expected_names)
        else:
            every_platform_has_banks = all(any(Path(path).parent == Path(output) for path in changed)
                                           for output in current["output_paths"])
        # A successful process plus old files is not evidence of a new build.
        confirmed = (not stale_bank and bool(changed) and every_platform_has_banks
                     and configuration_unchanged and assets_unchanged)
        status = "failed" if exit_code else "succeeded" if confirmed else "unverified"
        cleaned = any("cleanup" in command for command in command_results)
        message = ("FMOD 构建 {} 失败，请查看退出代码和日志。".format(failed_bank) if failed_bank else
                   "FMOD 构建失败，请查看退出代码和日志。" if exit_code else
                   "当前成品或 FMOD 素材在构建期间改变，产物未标记为已确认。" if not assets_unchanged else
                   "FMOD 程序或工程配置在构建期间改变，产物未标记为已确认。" if not configuration_unchanged else
                   "FMOD 构建完成，已确认本次新增或更新的 bank 文件。" if confirmed else
                   "FMOD 未在每个所选平台同时刷新 {0}.bank 和 {0}.assets.bank。".format(stale_bank) if stale_bank else
                   "FMOD 已正常退出，但未确认本次新增或更新的 bank；旧文件未被当作新成果。")
        if confirmed and cleaned:
            message += " FMOD 未正常退出，已清理。"
        if not exit_code and cleaned:
            exit_code = None
        return {"status": status, "exit_code": exit_code, "outputs": [] if land_banks and status != "succeeded" else changed,
                "output_identities": {path: after[path] for path in changed} if status == "succeeded" else {},
                "platform_outputs": current["platform_outputs"],
                **({"build_banks": land_banks} if land_banks else {}),
                "output_paths": current["output_paths"], "message": message, "logs": logs,
                "log_path": log_path, "project_path": current["project_path"], "version": current["version"],
                "pid": pid,
                "platform": current["platform"], "asset_mapping": current["asset_mapping"],
                **({"command_results": command_results} if command_results else {}),
                "started_ns": started, "finished_at": utc_now()}


def open_debug(executable, project_path):
    """Explicit user action only; opening is not compilation or synchronization."""
    install = _installation(executable)
    project = _regular(_absolute(project_path))
    if project.suffix.casefold() != ".fspro" or not install["gui_path"]:
        raise FmodError("FMOD 程序或 .fspro 工程无效，无法打开调试。")
    document = _read_xml(project, {})
    if document.tag != "objects" or not document.get("serializationModel", "").startswith("Studio."):
        raise FmodError("请选择有效的 FMOD Studio 工程文件。")
    process = subprocess.Popen([install["gui_path"], str(project)], cwd=install["cwd"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"status": "opened", "pid": process.pid, "project_path": str(project),
            "message": "已请求 FMOD 打开关联工程；未自动构建或同步素材。"}
