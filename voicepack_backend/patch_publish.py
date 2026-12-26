"""Publish one isolated update to the normal production and FMOD routes."""

from datetime import datetime
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import uuid
import wave

from . import air_voicepack as air, audio_tracks, fmod, land_voicepack as land, product_context
from .audio_export import item_export_key
from .export_settings import ExportSettingsStore, export_directory, resolve_export_root
from .pcm_wav import WIDTHS
from .project_access import project_writer
from .project_paths import processing_path, read_project_descriptor
from .storage import publish_new_directory
from .tool_paths import get_tool_paths


def _active(project, category, language, ids):
    if category == 'air':
        store = air.load_air_store(project, language=language, slot_ids=ids)
        return store["languages"][language]["items"], air.air_audio_item
    return land.load_land_store(project, audio_slots=ids)["items"], land.land_audio_item


def _tracks(project, category, language, rows, errors=None):
    ids = tuple(row["id"] for row in rows)
    if not ids:
        return {}
    slots, audio_item = _active(project, category, language, ids)
    def unavailable(key, reason):
        if errors is None:
            raise ValueError(reason)
        errors[key] = {"error": reason}

    items = {}
    for key in ids:
        slot = slots.get(key, {})
        if slot.get("pending_generated_audio"):
            unavailable(key, f"{key} 的新音轨正在准备或需要处理。")
        elif slot.get("current_audio"):
            items[key] = audio_item(slot)
    if not items:
        return {}
    keys = {key: item_export_key(item) for key, item in items.items()}
    records = audio_tracks.read_selected_tracks(project, keys.values())
    result = {}
    for key, identity in keys.items():
        track = records.get(identity)
        if not audio_tracks.track_record_is_current(track, items[key]):
            unavailable(key, f"{key} 的音轨尚未就绪，请先完成音轨处理。")
            continue
        path = Path(track.get("delivery_path") or track["audio_path"])
        if not path.is_file():
            unavailable(key, f"{key} 缺少在轨音频：{path}")
            continue
        result[key] = (items[key], track)
    return result


def _revision(track):
    return f"{track['base_id']}:{track['edit_revision']}:{track.get('gain_db', 0)}"


def track_states(project, category, language, rows, *, selected=None):
    """One batch read of just the requested slot bindings and delivery versions."""
    states = {}
    tracks = _tracks(project, category, language, rows, errors=states)
    if selected is not None:
        selected.update(tracks)
    for key, (_, track) in tracks.items():
        states[key] = {"path": track.get("delivery_path") or track["audio_path"],
                       "revision": _revision(track), "silence": bool(track.get("intentional_silence"))}
    return states


def _check(cancelled):
    if cancelled and cancelled():
        raise InterruptedError("已取消更新，保留上一份成品。")


def _placeholder(project, settings):
    # A placeholder has no source rate; use the same default as LandOps.audio_silence.
    rate, channels = settings["sample_rate"] or 48000, settings["channels"]
    folder = processing_path(project, "cache") / "update_silence"
    width = WIDTHS[settings["encoding"]]
    suffix = "" if width == 2 else f"_{width * 8}"
    path = folder / f"100ms_{rate}_{channels}{suffix}.wav"
    if not path.exists():
        folder.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=folder) as temp:
            staged = Path(temp) / path.name
            with wave.open(str(staged), "wb") as audio:
                audio.setparams((channels, width, rate, rate // 10, "NONE", "not compressed"))
                audio.writeframes(bytes(width * channels * (rate // 10)))
            staged.replace(path)
    info = land.intentional_silence_info(path, expected_duration=.1)
    if info["sample_rate"] != rate or info["channels"] != channels or info["sample_width"] != width:
        raise ValueError(f"占位音频规格已变更：{path}")
    return str(path)


@project_writer("project")
def silence(project, category, language, rows, cancelled=None):
    """The update index commits the selected slot references in one batch."""
    _check(cancelled)
    ids = [row["id"] for row in rows if row["status"] in ("missing", "invalid") and row["category"] != "kill"]
    if not ids:
        return {}
    slots, _ = _active(project, category, language, ids)
    invalid = {row["id"] for row in rows if row.get("invalid")}
    for key in ids:
        if (slots[key].get("current_audio") and key not in invalid) or slots[key].get("pending_generated_audio"):
            raise ValueError(f"{key} 已有制作音轨，请先刷新差异。")
    path = _placeholder(project, ExportSettingsStore(project).load()[0])
    _check(cancelled)
    return dict.fromkeys(ids, path)


@project_writer("project")
def adopt_silence(project, category, language, speaker_id, row):
    """Adopt the 100 ms placeholder only when the user requests an editable track."""
    if row["status"] != "silence" or row["category"] == "kill":
        raise ValueError("仅可载入已确认的必需槽位静音。")
    key = row["id"]
    settings = ExportSettingsStore(project).load()[0]
    ffmpeg = str(get_tool_paths().export_ffmpeg)
    path = _placeholder(project, settings)
    if category == "air":
        slot = air.load_air_store(project, language=language, slot_ids=(key,))["languages"][language]["items"][key]
        if slot.get("pending_generated_audio"):
            raise ValueError(f"{key} 已在准备音轨。")
        if not slot.get("current_audio"):
            from .land_audio import adopt_locked_land_source
            updated = air.register_air_external_source(
                project, key, path, speaker_id, language=language, source_kind="silence",
                expected_text_revision=slot["text_revision"], expected_audio_id="")
            adopt_locked_land_source(project, updated["external_summary"]["item"], settings, ffmpeg)
    else:
        state = land.load_land_store(project, audio_slots=(key,))
        slot = state["items"][key]
        if slot.get("pending_generated_audio"):
            raise ValueError(f"{key} 已在准备音轨。")
        if not slot.get("current_audio"):
            land.register_land_sources(project, [{"slot_id": key, "source_path": path, "kind": "silence",
                "speaker_id": speaker_id, "metadata": {"target_language": air.GSV_TARGET_LANGUAGES[language]}}],
                state["revision"], locked_track_settings=settings, ffmpeg_path=ffmpeg)
    return track_states(project, category, language, [row])[key]


def _routes(project, category, language, settings, rows):
    from .export_settings import land_export_path_candidates
    from .land_display_groups import display_section, production_groups
    from .patch_fmod import confirmed_targets

    config = read_project_descriptor(project)
    targets = confirmed_targets(project, config["project_id"])
    active = {r["id"] for r in targets} if targets is not None else None
    if (config["category"], config["language"]) != (category, language):
        raise ValueError("项目类别或语种已变化，请重新核对。")
    if category == "air":
        partition = air.load_air_store(project, language=language, slot_ids=())["languages"][language]
        directory = export_directory(project, config, settings, language=language, air=True)
        paths = {key: directory / air.validate_filename(partition["items"][key]["filename"])
                 for key in partition["order"] if active is None or key in active}
        for row in rows:
            if row["category"] == "kill":
                key = row["id"]
                paths[key] = directory / air.new_kill_effect(key, language)["filename"]
        return paths
    groups = production_groups(config)
    store = land.load_land_store_raw(project, audio_metadata_only=True)
    slots = [item for item in store["items"].values() if display_section(item) in groups
             and (active is None or item["item_id"] in active)]
    routes = land_export_path_candidates(project, settings, slots, store=store)
    return {key: choices[0] for key, choices in routes.items()}


def _source(directory, row):
    source = (directory / row["source"]).resolve(strict=True)
    if directory not in source.parents or not source.is_file():
        raise ValueError(f"来源不在选定的旧音频目录内：{source}")
    info = source.stat()
    if (info.st_size, info.st_mtime_ns) != (row["source_size"], row["source_mtime_ns"]):
        raise ValueError(f"旧音频已变化，请重新核对：{source}")
    return source


def _copy_audio(source, target, settings, cancelled, scratch):
    """Existing finished WAVs are byte copies. Only convert incompatible formats."""
    target.parent.mkdir(parents=True, exist_ok=True)
    original = product_context.file_identity(source.stat())
    converted = True
    if source.suffix.lower() in (".wav", ".wave"):
        info = product_context.wav_header(source, details=True)
        converted = not product_context.supports_finished_pcm(info)
    if converted:
        from .audio_processing import _run
        args = ["-v", "error", "-xerror", "-protocol_whitelist", "file", "-i", str(source),
                "-vn", "-ac", str(settings["channels"]), "-c:a", settings["encoding"]]
        if settings["sample_rate"]:
            args += ["-ar", str(settings["sample_rate"])]
        _run(get_tool_paths().export_ffmpeg, args + [str(target)], scratch, "update_pcm", cancelled)
        product_context.land_export_header(target)
    else:
        shutil.copyfile(source, target)
    if product_context.file_identity(source.stat()) != original:
        raise ValueError(f"回存时来源已变化，未切换输出目录：{source}")
    return converted


@project_writer("project")
def publish(project, category, language, rows, audio_dir, fspro, cancelled=None):
    """Prepare a fresh project-owned snapshot. The existing pack page audits/builds it."""
    _check(cancelled)
    project = Path(project).resolve()
    directory = Path(audio_dir).resolve(strict=True)
    studio = Path(fspro).resolve(strict=True)
    association = fmod.load_fmod_association(project)
    same = Path(association["project_path"]) == studio
    platform = association["platform"] if same else ""
    platforms = fmod._project_info(studio, platform, count_audio_files=False)["platforms"]
    if not platform and len(platforms) == 1:
        platform = platforms[0]

    store = ExportSettingsStore(project)
    settings, revision = store.load()
    batch = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    settings["export_root"] = str(Path("更新输出") / batch)
    root = resolve_export_root(project, settings)
    if project not in root.parents or directory in root.parents or studio.parent in root.parents:
        raise ValueError("更新输出必须独立于旧音频和 FMOD 工程目录。")

    active = [row for row in rows if row["status"] not in ("optional", "unused")]
    paths = _routes(project, category, language, settings, active)
    if len(active) != len(paths) or {row["id"] for row in active} != set(paths):
        raise ValueError("补齐列表与项目当前范围不一致，请重新核对。")
    silence_count = 0
    converted = []
    root.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".update-", dir=root.parent) as temporary:
        staging = Path(temporary) / "products"
        for row in active:
            _check(cancelled)
            key, status = row["id"], row["status"]
            target = staging / paths[key].relative_to(root)
            if not row.get("passed") or not row.get("accepted_file"):
                raise ValueError(f"{row['name']} 尚未写入 all，请先确认。")
            source = Path(row["accepted_file"])
            if not source.resolve(strict=True).is_relative_to(project / "all"):
                raise ValueError("成品不在当前更新项目的 all 目录内。")
            if status == "silence":
                silence_count += 1
            if row.get("converted"):
                converted.append(target.name)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            if list(product_context.file_identity(source.stat())) != row["accepted_identity"]:
                raise ValueError(f"{row['name']} 已在外部更改，请重新核对。")
        _check(cancelled)
        publish_new_directory(staging, root)
    if not same or platform != association["platform"]:
        fmod.save_fmod_association(project, str(studio), platform, expected_revision=association["revision"])
    store.save(settings, revision)
    message = f"已另存 {len(paths)} 条，含 {silence_count} 条静音占位。"
    if converted:
        message += f"已将 {len(converted)} 条非兼容音频适配为整数 PCM WAV，未重新统一响度。"
    return {"directory": str(root), "copied": len(paths) - len(converted), "converted": len(converted),
            "converted_names": converted, "silence": silence_count, "platform": platform, "message": message}
