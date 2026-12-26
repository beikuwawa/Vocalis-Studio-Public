"""One land Audio Table comparison, then in-place publication under the FMOD lease."""

from collections import defaultdict
from functools import lru_cache
import os
from pathlib import Path
import stat
import tempfile
import wave

from . import fmod
from .export_settings import ExportSettingsStore, land_export_path_candidates, resolve_export_root
from .land_display_groups import display_category
from .land_fmod_keys import read_land_programmer_keys
from .land_lyrics import ROLES, commander_audio_names, load_default_land_template
from .land_voicepack import load_land_store
from .pcm_wav import WIDTHS
from .product_context import wav_header


_AUDIO_SUFFIXES = frozenset((
    ".wav", ".wave", ".w64", ".ogg", ".oga", ".opus", ".flac", ".mp2", ".mp3",
    ".aif", ".aiff", ".aifc", ".wma", ".aac", ".m4a", ".m4b", ".ac3", ".amr",
    ".caf", ".au", ".snd",
))


@lru_cache(maxsize=1)
def _situation_files():
    return frozenset(row["filename"] for row in load_default_land_template()["items"]
                     if row["group_id"] == "situation")


def land_target_scope(groups=("crew", "radio")):
    ground, common = (Path(*parts) for parts in fmod._LAND_AUDIO_TABLE_ROOTS.values())
    voices = [common / "voice_messages" / f"voice{i}" for i in range(1, 5)]
    return {"recursive": [(ground / level).as_posix() for level in ("med", "high")] if "crew" in groups else [],
            "top": [path.as_posix() for voice in voices for path in (voice, voice / "additional_01")]
                   if "radio" in groups else [],
            "situation": [(common / name).as_posix() for name in sorted(_situation_files())]
                         if "radio" in groups else []}


def _slot_key(path):
    parts = tuple(part.casefold() for part in path.parts)
    if (len(parts) == 5 and parts[:2] == ("dialogs_wt_tanks_2023", "english_us")
            and parts[2] in ("med", "high")):
        if parts[3] in ROLES:
            return "crew:" + parts[3], path.name.casefold()
    if parts[:2] == ("dialogs_wopl", "english"):
        if len(parts) == 3:
            return "situation", path.name.casefold()
        if (len(parts) in (5, 6) and parts[2] == "voice_messages"
                and parts[3] in ("voice1", "voice2", "voice3", "voice4")):
            if len(parts) == 5:
                return "information", path.name.casefold()
            if parts[4] == "additional_01":
                return "additional_01", path.name.casefold()
    return None


def _target_filename(category, filename, commander_names):
    if category == "crew:commander" and commander_names is not None:
        return commander_names.get(Path(filename).stem.casefold())
    return filename


def _sources(project, config, assets_root, cancelled, commander_names, groups, settings, active=None):
    store = load_land_store(project, include_current_slots=True)
    if store["project_id"] != config["project_id"] or not store.get("initialized"):
        raise fmod.FmodError("陆战成品槽位未初始化或项目身份已改变。")
    export_root = resolve_export_root(project, settings)
    if (assets_root == export_root or assets_root in export_root.parents
            or export_root in assets_root.parents):
        raise fmod.FmodError("正式成品目录与 FMOD Assets 重叠，未改动源成品。")
    rows = [store["items"][key] for key in store["order"]
            if (active is None or key in active)
            and ("crew" if store["items"][key]["section"] == "crew" else "radio") in groups]
    routes = land_export_path_candidates(project, settings, rows, store=store)
    folder_categories, slot_locations, slots = defaultdict(dict), defaultdict(dict), set()
    for row in rows:
        name = row["filename"].casefold()
        category = display_category(row)
        key = (category, name)
        if key in slots:
            raise fmod.FmodError(f"多个陆战槽位指向同一个 FMOD 成品键：{name}")
        slots.add(key)
        for priority, path in enumerate(routes[row["item_id"]]):
            folder_categories[path.parent][category] = priority
            slot_locations[path.parent][name] = category

    wavs, _ = _scan_audio(folder_categories, {".wav"}, cancelled, "陆战正式成品", recursive=False)
    found, ambiguous = {}, []
    for source in wavs:
        fmod._cancel_assets(cancelled)
        categories = folder_categories.get(source.parent, {})
        name = source.name.casefold()
        category = (next(iter(categories)) if len(categories) == 1
                    else slot_locations[source.parent].get(name))
        if category is None:
            ambiguous.append(source)
            continue
        filename = _target_filename(category, source.with_suffix(".wav").name, commander_names)
        if filename is None:
            continue
        try:
            wav_header(source)
        except ValueError:
            ambiguous.append(source)
            continue
        except OSError as exc:
            raise fmod.FmodError(f"无法读取陆战正式成品 {source}：{exc}") from exc
        key = (category, name)
        if active is not None and key not in slots:
            continue
        priority = categories[category]
        if key not in found or priority < found[key][0]:
            found[key] = (priority, source, filename)
        elif priority == found[key][0]:
            raise fmod.FmodError(f"陆战正式成品写入位置冲突：{found[key][1]}、{source}")
    sources = [(category, filename, source) for (category, _), (_, source, filename) in found.items()]
    return sources, slots, sorted(ambiguous)


def _copy_destinations(category, filename):
    ground, common = (Path(*parts) for parts in fmod._LAND_AUDIO_TABLE_ROOTS.values())
    if category.startswith("crew:"):
        role = category.removeprefix("crew:")
        if role in ROLES:
            return (ground / "med" / role / filename, ground / "high" / role / filename)
    if category == "situation":
        return (common / filename,)
    if category in ("information", "additional_01"):
        leaves = ("additional_01", filename) if category == "additional_01" else (filename,)
        return tuple(common.joinpath("voice_messages", f"voice{index}", *leaves) for index in range(1, 5))
    raise fmod.FmodError(f"正式成品没有可确认的陆战目标目录：{category}/{filename}")


def plan_land_assets(project, config, info, cancelled=None, *, programmer_keys=None, target_scope=None,
                     groups=("crew", "radio")):
    project_file = Path(info["project_path"])
    assets_root = project_file.parent / "Assets"
    fmod._plain_directory_chain(assets_root)
    assets_root = assets_root.resolve()
    configured_root = Path(info["asset_mapping"]["assets_root"])
    if configured_root != assets_root:
        raise fmod.FmodError(f"陆战原地清理仅支持所选工程自身的 Assets，当前素材目录为：{configured_root}")
    target_roots = tuple(assets_root.joinpath(*fmod._LAND_AUDIO_TABLE_ROOTS[fmod.LAND_GROUP_BANKS[group]])
                         for group in groups)
    for target_root in target_roots:
        try:
            fmod._plain_directory_chain(target_root)
            if target_root.exists() and not target_root.is_dir():
                raise fmod.FmodError("目标素材路径不是目录。")
        except (OSError, fmod.FmodError) as exc:
            raise fmod.FmodError(f"无法使用陆战目标目录 {target_root}：{exc}") from exc
    from .patch_fmod import confirmed_targets
    targets = confirmed_targets(project, config.get("project_id"), fspro=project_file)
    commander_names = commander_audio_names() if "crew" in groups and config.get("workflow") != "tools" else None
    active = None
    if targets is not None:
        active = {target["id"] for target in targets}
        dynamic = {}
        commander_names = {}
        for target in targets:
            category, filename = target["display_category"], target["name"]
            allowed = _copy_destinations(category, filename)
            routes = tuple(fmod._asset_relative(s) for s in target["engine_assets"])
            if (not routes or target["category"] not in groups or not set(routes).issubset(allowed)
                    or (category == "situation" and filename not in _situation_files())):
                raise fmod.FmodError("更新目标不在已确认的陆战构建范围：" + filename)
            dynamic[category, filename.casefold()] = routes
            if category == "crew:commander":
                commander_names[Path(filename).stem.casefold()] = filename
        # An exact Audio Table file may be copied without claiming a static event binding.
        programmer_keys = tuple(path for row in targets if row.get("event_ids")
                                for path in dynamic[row["display_category"], row["name"].casefold()])
    elif programmer_keys is None:
        programmer_keys = read_land_programmer_keys(project_file, cancelled, groups=groups)
    settings, _ = ExportSettingsStore(project).load()
    sources, slots, ambiguous = _sources(project, config, assets_root, cancelled, commander_names, groups, settings, active)
    if active is not None and (slots != dynamic.keys() or len(sources) != len(active)):
        raise fmod.FmodError("更新工程有未回存或已失效的音频，请重新核对并另存。")
    situation_keys = {name.casefold() for name in _situation_files()} if "radio" in groups else set()
    ambiguous.extend(source for category, name, source in sources
                     if category == "situation" and name.casefold() not in situation_keys)
    candidates = {path: source for category, filename, source in sources
                  if category != "situation" or filename.casefold() in situation_keys
                  for path in (dynamic[(category, filename.casefold())] if active is not None
                               else _copy_destinations(category, filename))}
    official = {}
    for path in programmer_keys:
        slot_key = _slot_key(path)
        if slot_key is not None:
            if ("crew" if slot_key[0].startswith("crew:") else "radio") not in groups:
                continue
            if slot_key[0] == "situation" and slot_key[1] not in situation_keys:
                continue
            filename = _target_filename(slot_key[0], path.name, commander_names)
            if filename is None:
                continue
            path = path.with_name(filename)
        official[path.as_posix().casefold()] = path
    matched = set()
    copies, unmapped = [], []
    for path, source in sorted(candidates.items()):
        name = path.as_posix().casefold()
        if name in official:
            copies.append((official[name], source))
            matched.add(name)
        else:
            copies.append((path, source))
            unmapped.append((path, source))
    missing = sorted(path for name, path in official.items() if name not in matched and _slot_key(path) in slots)
    return {"assets_root": assets_root, "target_roots": target_roots, "target_scope": target_scope,
            "selected_targets": set(candidates) if active is not None else None,
            "groups": tuple(groups), "copies": tuple(copies), "silence_width": WIDTHS[settings["encoding"]],
            "missing": missing, "unmapped_sources": unmapped, "ambiguous_sources": ambiguous,
            "matched_count": len(matched), "key_count": len(matched) + len(missing),
            "unmapped_source_count": len(unmapped), "ambiguous_source_count": len(ambiguous)}


def _scan_audio(roots, suffixes, cancelled, label, *, recursive=True, stems=None):
    pending = []
    for root in roots:
        try:
            fmod._plain_directory_chain(root)
            if root.exists():
                pending.append(root)
        except (OSError, fmod.FmodError) as exc:
            raise fmod.FmodError(f"无法读取{label}目录 {root}：{exc}") from exc
    audio, directories = [], set()
    while pending:
        fmod._cancel_assets(cancelled)
        directory = pending.pop()
        directories.add(directory)
        try:
            with os.scandir(directory) as listing:
                for entry in listing:
                    path = Path(entry.path)
                    if not recursive and (path.suffix.casefold() not in suffixes
                                          or (stems is not None and path.stem.casefold() not in stems)):
                        continue
                    info = entry.stat(follow_symlinks=False)
                    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                        raise fmod.FmodError(f"{label}目录内有链接或重解析点：{path}")
                    if stat.S_ISDIR(info.st_mode):
                        if recursive:
                            pending.append(path)
                    elif path.suffix.casefold() in suffixes:
                        if not stat.S_ISREG(info.st_mode):
                            raise fmod.FmodError(f"{label}音频不是普通文件：{path}")
                        audio.append(path)
        except OSError as exc:
            raise fmod.FmodError(f"无法读取{label}目录 {directory}：{exc}") from exc
    return audio, directories


def land_target_audio(assets_root, cancelled=None, *, scope=None, groups=("crew", "radio")):
    allowed = land_target_scope(groups)
    if scope is not None and any(paths and scope.get(key) != paths for key, paths in allowed.items()):
        raise fmod.FmodError("陆战素材范围已改变，请重新关联所选 FMOD 工程。")
    root = Path(assets_root)

    def scan(paths, **options):
        return _scan_audio(paths, _AUDIO_SUFFIXES, cancelled, "陆战目标", **options)[0]

    found = scan(root / relative for relative in allowed["recursive"])
    found.extend(scan((root / relative for relative in allowed["top"]), recursive=False))
    if allowed["situation"]:
        common = root / Path(allowed["situation"][0]).parent
        stems = {Path(relative).stem.casefold() for relative in allowed["situation"]}
        found.extend(scan((common,), recursive=False, stems=stems))
    return found


def _publish_wav(target, source, cancelled, restore=None, *, silence_width):
    temporary = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        handle, filename = tempfile.mkstemp(prefix=".vocalis-land-", suffix=".tmp", dir=target.parent)
        temporary = Path(filename)
        with os.fdopen(handle, "wb") as output:
            if source is None:
                with wave.open(output, "wb") as placeholder:
                    placeholder.setparams((1, silence_width, 48000, 4800, "NONE", "not compressed"))
                    placeholder.writeframes(bytes(4800 * silence_width))
            else:
                with source.open("rb") as input_file:
                    for chunk in iter(lambda: input_file.read(1024 * 1024), b""):
                        fmod._cancel_assets(cancelled)
                        output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        if restore is None:
            os.replace(temporary, target)
        else:
            restore.publish(temporary, target)
    except InterruptedError:
        raise
    except OSError as exc:
        action = "写入陆战静音" if source is None else f"复制陆战成品 {source}"
        raise fmod.FmodError(f"{action} 到 {target} 失败：{exc}") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def apply_land_assets(plan, result, cancelled=None, *, fill_silence=False, restore=None):
    root = plan["assets_root"]
    copies = plan["copies"]
    if fill_silence:
        copies += tuple((relative, None) for relative in plan["missing"])
    unmapped = {path for path, _ in plan["unmapped_sources"]}
    audio = land_target_audio(root, cancelled, scope=plan.get("target_scope"), groups=plan["groups"])
    if plan.get("selected_targets") is not None:
        # Leave unrelated files, including runtime-only keys, in their original places.
        audio = [path for path in audio if path.relative_to(root).with_suffix(".wav") in plan["selected_targets"]]
    existing = set(audio)
    for relative, _ in copies:
        target = root / relative
        if target not in existing:
            if target.is_dir():
                raise fmod.FmodError(f"陆战 WAV 目标被同名目录占用：{target}")
            if restore is not None:
                restore.reserve(target, None)
    for target in audio:
        fmod._cancel_assets(cancelled)
        try:
            if restore is None:
                target.unlink()
            else:
                restore.reserve(target, fmod._identity(target))
        except OSError as exc:
            raise fmod.FmodError(f"删除陆战目标音频失败：{target}。{exc}") from exc
        result["cleaned_count"] += 1
    result["empty_count"] = len(plan["missing"])
    for relative, source in copies:
        fmod._cancel_assets(cancelled)
        _publish_wav(root / relative, source, cancelled, restore, silence_width=plan["silence_width"])
        if source is None:
            result["silence_count"] += 1
            result["empty_count"] -= 1
        else:
            result["copied_count"] += 1
            if relative in unmapped:
                result["unmapped_copy_count"] += 1
