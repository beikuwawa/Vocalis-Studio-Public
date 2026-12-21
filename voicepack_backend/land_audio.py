"""Adopt registered intentional silence or confirmed-copy bytes without DSP.

These are not generation results or new loudness confirmations. Ordinary
external audio uses the preparation pipeline; an exact monitored export may be
explicitly adopted as already-finished sound without claiming LUFS acceptance.
Source/undo transactions belong to
land_voicepack; preparations and immutable tracks retain their existing indexes.
"""
from __future__ import annotations

import copy
import hashlib
import math
import os
import shutil
import uuid
import wave
from pathlib import Path

from .audio_export import AudioExportCancelled, _manual_item_scope, item_export_key
from .audio_processing import component_identity, pcm16_info, processing_settings, settings_hash, ProcessingCancelled
from .project_access import project_writer
from .project_paths import processing_path
from .project_relocation import resolve_project_path
from .storage import contained_path, object_hash, retry_on_transient_handle, utc_now, write_json
from .audio_io import file_hash, remember_written
from . import compact_audio_storage as compact_audio

ALGORITHM_ID = "vocalis-land-locked-source-v1"
COMPLETED_EXPORT_SCHEMA = 1


def _completed_route(project, row, completed, settings, config):
    """Recheck one monitor candidate against the existing authoritative route.

    This reads only one exact file's metadata; the monitor's completion snapshot
    is an observation, not authority to adopt any same-named file elsewhere.
    """
    from .project_paths import read_project_descriptor, project_identity
    from .export_settings import (ExportSettingsStore, export_directory,
        land_export_path_candidates, resolve_export_root, validate_export_settings)
    from .land_voicepack import _regular_file, load_land_store
    from .air_voicepack import load_air_store, validate_filename
    project = Path(project).resolve()
    descriptor = read_project_descriptor(project)
    identity = project_identity(project, descriptor)
    category = descriptor.get("category")
    if (category not in ("air", "land") or config.get("category") != category
            or config.get("project_id") not in (None, "", identity)):
        raise ValueError("目录成品与当前项目身份或类别不一致")
    if not isinstance(completed, dict) or completed.get("state") != "completed":
        raise ValueError("此条目录成品尚未完成稳定性核验")
    fingerprint = completed.get("fingerprint")
    if (not isinstance(fingerprint, (list, tuple)) or len(fingerprint) != 5
            or any(type(value) is not int for value in fingerprint)):
        raise ValueError("目录成品缺少有效的文件身份快照")
    settings = validate_export_settings(settings)
    saved_settings, _revision = ExportSettingsStore(project).load()
    if resolve_export_root(project, settings) != resolve_export_root(project, saved_settings):
        raise ValueError("成品输出位置已改变，请保存设置并重新核验当前目录")
    key = row.get("item_id") or row.get("trigger_id")
    language = config.get("language", "zh")
    if category == "air":
        language = {"中文": "zh", "简体中文": "zh", "繁體中文": "zh", "日语": "jp",
            "日本語": "jp", "英语": "en", "English": "en", "ja": "jp"}.get(language, language)
        store = load_air_store(project)
        authority = store.get("languages", {}).get(language, {}).get("items", {}).get(key)
        if not authority or authority.get("trigger_id") != key:
            raise ValueError("目录成品对应的空战触发或制作语言不存在")
        fields = ("trigger_id", "filename", "text_revision")
        destination = export_directory(project, descriptor, settings, language=language, air=True)
        paths = (destination / validate_filename(authority["filename"]),)
    else:
        store = load_land_store(project, audio_slots=(key,))
        authority = store.get("items", {}).get(key)
        if not authority:
            raise ValueError("目录成品对应的陆战槽位不存在")
        fields = ("item_id", "group_id", "section", "stem", "filename", "text_revision")
        paths = land_export_path_candidates(project, settings, [authority])[key]
    if store.get("project_id") != identity or any(row.get(field) != authority.get(field) for field in fields):
        raise ValueError("目录成品的槽位映射或文本修订已改变")
    # Validate lexical parents before resolve: junctions must not authorize an
    # unrelated physical location merely by resolving to a familiar filename.
    source, actual = _regular_file(completed.get("path", ""))
    if source not in paths or source.name != paths[0].name or tuple(fingerprint) != actual:
        raise ValueError("目录成品路径或文件身份已改变，未采用其他文件")
    if source != paths[0]:
        from .product_context import land_export_header

        try:
            land_export_header(paths[0])
        except (OSError, ValueError):
            pass
        else:
            raise ValueError("当前槽位已有可读取的正式目录成品，请重新核验后再采用")
    return store, copy.deepcopy(authority), source, settings, dict(
        project_id=identity, category=category, language=language)


def validate_completed_export_registration(project, row, source, speaker_id, proof):
    """Reserved metadata gate reused by both existing source registries.

    It is deliberately not sufficient to set a boolean on an arbitrary import.
    The exact current mapping, route, owner and observed file identity must fit.
    After registration the saved proof describes a historical private copy; its
    source may later be replaced without mutating that immutable track base.
    """
    if not isinstance(proof, dict) or proof.get("schema_version") != COMPLETED_EXPORT_SCHEMA:
        raise ValueError("已有成品采用证明无效")
    store, authority, path, _settings, config = _completed_route(project, row,
        {"state": "completed", "path": proof.get("path"), "fingerprint": proof.get("fingerprint")},
        proof.get("settings", {}), proof.get("config", {}))
    key = authority.get("item_id") or authority.get("trigger_id")
    if (Path(source) != path or proof.get("project_id") != store["project_id"]
            or proof.get("speaker_id") != speaker_id or proof.get("item_id") != key
            or proof.get("filename") != authority["filename"] or proof.get("scope") != config["category"]):
        raise ValueError("已有成品采用证明与来源、槽位或说话人不一致")
    return copy.deepcopy(proof)


def _completed_identity(registered):
    proof = (registered.get("metadata") or {}).get("completed_export")
    if (not isinstance(proof, dict) or proof.get("schema_version") != COMPLETED_EXPORT_SCHEMA
            or proof.get("source_sha256") != registered.get("sha256")
            or any(proof.get(key) != registered.get(key) for key in
                ("project_id", "speaker_id", "item_id", "filename", "scope"))
            or proof.get("path") != registered.get("external_source_path")
            or not isinstance(proof.get("fingerprint"), list) or len(proof["fingerprint"]) != 5
            or any(type(value) is not int for value in proof["fingerprint"])):
        raise ValueError("外部音频未登记为准确核验的已有目录成品；须先完成普通处理")
    processing_settings(proof.get("settings", {}))
    return copy.deepcopy(proof)


@project_writer("project")
def adopt_completed_export(project, row, completed, settings, config, *, speaker_id,
                           expected_revision=None, cancelled=None, preserve_edits=False,
                           replace_current_only=False):
    """Adopt one selected completed destination, using existing CAS registries.

    No synthesis, gain, normalization or final-file publication occurs. Callers
    protect unsaved edits before invoking this operation. A genuinely replaced
    directory file becomes a new source/base using the registries' CAS, retaining
    no new undo/history when current-only is requested. Unchanged origins and matching own exports
    return the current track without flattening its base or undo history.
    """
    from .land_voicepack import register_land_source, land_audio_item
    from .air_voicepack import register_air_external_source, air_audio_item
    from .audio_tracks import get_locked_track_record, validate_track_record
    from .tool_paths import get_tool_paths
    _cancel(cancelled)
    store, authority, source, settings, config = _completed_route(project, row, completed, settings, config)
    try:
        with wave.open(str(source), "rb") as audio:
            supported = (audio.getcomptype() == "NONE" and audio.getsampwidth() == 2
                and audio.getnchannels() in (1, 2) and 8000 <= audio.getframerate() <= 192000
                and audio.getnframes() > 0)
    except (wave.Error, EOFError):
        supported = False
    if not supported:
        raise ValueError("已有成品为不支持的WAV规格；当前音轨需要单声道或双声道的8～192kHz PCM16 WAV，原文件未修改")
    current = authority.get("current_audio") or {}
    if ((row.get("current_audio") or {}).get("audio_id", "") != current.get("audio_id", "")):
        raise ValueError("当前槽位音频已改变，未覆盖新音轨")
    key = authority.get("item_id") or authority.get("trigger_id")
    if current:
        item = air_audio_item(authority) if config["category"] == "air" else land_audio_item(authority)
        locked = get_locked_track_record(project, item)
        verified = None
        if locked:
            try:
                verified = validate_track_record(project, locked, item, cancelled=cancelled)
            except (OSError, ValueError, TypeError, KeyError):
                if not replace_current_only:
                    raise
                # An obsolete private track cannot veto a current exact PCM
                # directory file. No old bytes are removed.
        if verified:
            saved = (current.get("metadata") or {}).get("completed_export") or {}
            unchanged_origin = (saved.get("path") == str(source)
                and tuple(saved.get("fingerprint", ())) == tuple(completed["fingerprint"]))
            reuse = unchanged_origin
            if not reuse:
                digest = file_hash(source)
                reuse = digest == verified["export_sha256"]
                if not reuse:
                    # A format-only publication may have different rate/channel
                    # bytes from the native edited clip. Its existing export
                    # record must prove this exact track/edit and destination;
                    # matching filenames or WAV specifications are insufficient.
                    from .audio_export import get_export_record
                    published = get_export_record(project, item) or {}
                    clip_ids = [published[field] for field in ("source_track_sha256", "current_clip_sha256")
                                if published.get(field) is not None]
                    reuse = (published.get("kind") == "audio_track_export"
                        and published.get("status") == "succeeded" and published.get("preview") is False
                        and published.get("project_id") == verified["project_id"]
                        and published.get("speaker_id") == verified["speaker_id"]
                        and published.get("export_sha256") == digest
                        and bool(clip_ids) and all(value == verified["export_sha256"] for value in clip_ids)
                        and all(published.get(field) == verified.get(field) for field in
                            ("track_id", "base_id", "edit_revision", "source_sha256"))
                        and resolve_project_path(project, published.get("audio_path", "")) == source
                        and resolve_project_path(project, published.get("source_path", "")) == Path(verified["source_path"]))
            if reuse:
                from .land_voicepack import _regular_file
                if _regular_file(source)[1] != tuple(completed["fingerprint"]):
                    raise ValueError("目录成品在载入期间改变，未显示过期结果")
                return {"store": store, "item": item, "track": verified, "reused": True}
            if preserve_edits and (not saved or verified["edit_revision"] > 0):
                return {"store": store, "item": item, "preserved": True}
        elif not locked and (current.get("metadata") or {}).get("completed_export"):
            # Resume an identical source committed before a canceled/failed seal.
            saved = _completed_identity(current)
            if saved.get("path") == str(source) and tuple(saved["fingerprint"]) == tuple(completed["fingerprint"]):
                track = adopt_locked_land_source(project, item, saved["settings"], get_tool_paths().export_ffmpeg, cancelled)
                return {"store": store, "item": item, "track": track, "reused": True}
        elif preserve_edits:
            return {"store": store, "item": item, "preserved": True}
    if config["category"] == "land" and expected_revision is not None and expected_revision != store.get("revision"):
        raise ValueError("项目台词已在其他操作中更新，未采用旧成品请求")
    proof = {"schema_version": COMPLETED_EXPORT_SCHEMA, "path": str(source),
        "fingerprint": list(completed["fingerprint"]), "project_id": store["project_id"],
        "speaker_id": speaker_id, "item_id": key, "filename": authority["filename"],
        "scope": config["category"], "settings": copy.deepcopy(settings), "config": config}
    metadata = {"completed_export": proof, "text": authority["text"],
        "target_language": {"zh": "all_zh", "jp": "all_ja", "en": "en"}.get(config["language"], config["language"])}
    if config["category"] == "air":
        store = register_air_external_source(project, key, source, speaker_id, language=config["language"],
            expected_text_revision=authority["text_revision"], expected_audio_id=current.get("audio_id", ""),
            metadata=metadata, cancelled=cancelled, replace_current_only=replace_current_only)
        item = store["external_summary"]["item"]
    else:
        store = register_land_source(project, key, source, "external", speaker_id,
            store["revision"], metadata=metadata, cancelled=cancelled,
            replace_current_only=replace_current_only)
        item = land_audio_item(store["items"][key])
    _cancel(cancelled)
    track = adopt_locked_land_source(project, item, settings, get_tool_paths().export_ffmpeg, cancelled)
    return {"store": store, "item": item, "track": track, "reused": False}


def freeze_source_audio(project, source_path, destination, *, kind="external", copy_origin=None, cancelled=None):
    """Shared import boundary: validate and freeze bytes, never run a model/DSP.

    Land and air own their separate registries. This helper only provides the
    existing strict PCM/source checks and immutable copy transaction.
    """
    from .land_voicepack import _regular_file, _source_info
    source, source_stat = _regular_file(source_path)
    destination = contained_path(project, destination)
    compact_audio._unlinked_address(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.parent / (".source-" + uuid.uuid4().hex + ".tmp")
    try:
        digest = hashlib.sha256()
        with source.open("rb") as original, temporary.open("xb") as target:
            class HashedWriter:
                def write(self, chunk):
                    digest.update(chunk)
                    return target.write(chunk)
            if cancelled is None:
                shutil.copyfileobj(original, HashedWriter(), 1024 * 1024)
            else:
                for chunk in iter(lambda: original.read(1024 * 1024), b""):
                    _cancel(cancelled)
                    HashedWriter().write(chunk)
            target.flush()
            os.fsync(target.fileno())
        _cancel(cancelled)
        checked, final_stat = _regular_file(source)
        if final_stat != source_stat:
            raise ValueError("复制期间来源已改变；原条目未替换")
        remember_written(temporary, digest.hexdigest())
        info = _source_info(temporary, kind, copy_origin, cancelled)
        retry_on_transient_handle(lambda: os.rename(str(temporary), str(destination)))
        remember_written(destination, digest.hexdigest(), previous_path=temporary)
        return {"source": source, "destination": destination, "sha256": digest.hexdigest(), "specification": info}
    finally:
        temporary.unlink(missing_ok=True)


def _cancel(cancelled):
    if cancelled and cancelled():
        raise AudioExportCancelled("陆战音轨采用已取消；来源和已有音轨保留")


def _source(project, item):
    from .land_voicepack import validate_land_source
    if (not item.get("project_id") or not item.get("speaker_id") or item.get("scope") not in ("land", "air")
            or item.get("source_kind") not in ("silence", "copy", "external")
            or item.get("scope") == "air" and item.get("source_kind") == "copy"
            or not item.get("source_id") or item.get("task_id") != item.get("source_id")):
        raise ValueError("仅可直接采用已登记的故意静音或已确认音轨复制；外部音频须先完成普通处理")
    path = resolve_project_path(project, item.get("audio_path") or item.get("path", ""))
    if item.get("scope") == "air":
        from .air_voicepack import validate_air_source
        validator = validate_air_source
    else:
        validator = validate_land_source
    registered = validator(project, item, path, item.get("project_id"),
        item.get("speaker_id"), item["source_id"])
    if registered["source_kind"] == "external":
        _external_identity(registered)
    elif registered["source_kind"] not in ("silence", "copy"):
        raise ValueError("陆战来源类型不允许直接采用")
    return path, registered


def _external_identity(registered):
    desk = (registered.get("metadata") or {}).get("desk_edit")
    if desk is None:
        return "completed_export", _completed_identity(registered)
    if (not isinstance(desk, dict) or desk.get("schema_version") != 1
            or not desk.get("material_id") or desk.get("source_sha256") != registered["sha256"]
            or any(desk.get(k) != registered[k] for k in ("project_id", "item_id", "speaker_id"))):
        raise ValueError("调度台渲染结果与音轨归属不符")
    return "desk_edit", copy.deepcopy(desk)


def _lock_identity(registered):
    kind = registered["source_kind"]
    origin = copy.deepcopy(registered.get("copy_origin"))
    if kind == "copy":
        if (not isinstance(origin, dict) or origin.get("sha256") != registered["sha256"]
                or origin.get("project_id") != registered["project_id"]
                or not origin.get("track_id") or not origin.get("base_id")
                or not isinstance(origin.get("measurement"), dict)
                or origin["measurement"].get("accepted") is not True
                or not isinstance(origin.get("component"), dict)
                or not isinstance(origin.get("processing_settings"), dict) or not origin["processing_settings"]):
            raise ValueError("复制来源缺少已确认音轨的完整冻结证明")
        processing_settings(origin.get("processing_settings", {}))
        if not origin.get("processing_identity"):
            raise ValueError("复制来源缺少原声音处理身份")
        if origin.get("manual_adjustment") and not origin.get("manual_confirmation"):
            raise ValueError("复制来源的手动声音效果尚未确认")
    elif kind == "external":
        if origin is not None:
            raise ValueError("已有目录成品不能携带虚构的音轨复制证明")
        field, proof = _external_identity(registered)
        return {"schema_version": 1, "kind": kind, "source_id": registered["source_id"],
            "source_sha256": registered["sha256"], "copy_origin": None,
            field: proof}
    elif origin is not None:
        raise ValueError("故意静音来源不能携带冒用的音轨复制证明")
    return {"schema_version": 1, "kind": kind, "source_id": registered["source_id"],
        "source_sha256": registered["sha256"], "copy_origin": origin}


def locked_source_identity(lock):
    return {"algorithm_id": ALGORITHM_ID, "policy_version": 1, "source_identity": object_hash(lock)}


def _pcm(path, registered, cancelled=None):
    _cancel(cancelled)
    origin_silence = bool((registered.get("copy_origin") or {}).get("intentional_silence"))
    if registered["source_kind"] == "silence" or origin_silence:
        from .land_voicepack import intentional_silence_info
        return intentional_silence_info(path, expected_duration=.1 if registered["source_kind"] == "silence" else None)
    return pcm16_info(path, cancelled=cancelled)


def _spec(info):
    return {key: info[key] for key in ("sample_rate", "channels", "sample_width", "frames", "encoding")}


def _measurement(lock, info):
    if lock["kind"] == "external":
        mode = "desk_edit" if "desk_edit" in lock else "existing_export"
        return {"accepted": True, "acceptance_scope": mode + "_track_adoption",
            "specification": _spec(info), "processing_identity": locked_source_identity(lock),
            "sound_processing_applied": False, "processing_mode": mode,
            "integrated_lufs": None, "integrated_loudness_status": "not_measured_" + mode,
            "target_met": None, "true_peak_dbtp": None, "true_peak_status": "not_measured_" + mode,
            "sample_peak_dbfs": info.get("sample_peak_dbfs"), "loudness_diagnostic_only": True,
            "intentional_silence": False}
    silence = lock["kind"] == "silence" or bool((lock.get("copy_origin") or {}).get("intentional_silence"))
    return {"accepted": True, "specification": _spec(info),
        "processing_identity": locked_source_identity(lock), "sound_processing_applied": False,
        "processing_mode": "intentional_silence" if silence else "confirmed_track_copy",
        "integrated_lufs": None, "integrated_loudness_status": "intentional_silence" if silence else "not_remeasured_copy",
        "target_met": None, "true_peak_dbtp": None,
        "true_peak_status": "negative_infinity_intentional_silence" if silence else "not_remeasured_copy",
        "sample_peak_dbfs": info.get("sample_peak_dbfs"), "loudness_diagnostic_only": True,
        "intentional_silence": silence}


def validate_locked_prepared(project, record, item, settings, ffmpeg_path, *,
                            cancelled=None, require_ready=True, remeasure=False, work_directory=None):
    """Strict registered-source validation, never a blanket all-zero exception."""
    project = Path(project).resolve()
    _cancel(cancelled)
    source, registered = _source(project, item)
    lock = _lock_identity(registered)
    info = _pcm(source, registered, cancelled)
    expected_settings = processing_settings(lock["copy_origin"]["processing_settings"] if lock["kind"] == "copy" else settings)
    if (record.get("land_locked_source") != lock
            or record.get("processing_identity") != locked_source_identity(lock)
            or record.get("intentional_silence") is not _measurement(lock, info)["intentional_silence"]
            or record.get("source_sha256") != registered["sha256"]
            or Path(record.get("source_path", "")).resolve() != source
            or record.get("project_id") != registered["project_id"]
            or record.get("speaker_id") != registered["speaker_id"]
            or record.get("task_id") != registered["source_id"]
            or _manual_item_scope(record.get("source_item", {})) != _manual_item_scope(item)):
        raise ValueError("陆战已锁定来源、归属或处理身份不一致")
    for field in ("item_id", "trigger_id", "language", "filename", "text", "text_revision", "audio_id", "scope", "land_slot_id", "source_id", "source_kind"):
        if record.get(field) != item.get(field):
            raise ValueError("陆战准备条目字段与冻结来源不一致：" + field)
    if (record.get("settings") != expected_settings or record.get("settings_hash") != settings_hash(expected_settings)
            or record.get("settings_sha256") != settings_hash(expected_settings)):
        raise ValueError("陆战音轨的冻结声音设置或设置摘要不一致")
    if record.get("manual_adjustment") or record.get("manual_parameters") is not None or record.get("manual_confirmation") is not None:
        raise ValueError("复制来源的手动确认仅可保留为来源证明，不能用于新条目确认")
    component = component_identity(ffmpeg_path)
    if record.get("component") != component or file_hash(ffmpeg_path) != component["sha256"]:
        raise ValueError("音频处理组件身份已改变")
    if record.get("source_storage") == compact_audio.STORAGE_MODE:
        cache = compact_audio.asset_path(project, registered["sha256"])
        if Path(record.get("audio_path", "")).resolve() != cache:
            raise ValueError("陆战共享准备文件路径与内容地址不匹配")
    else:
        cache = contained_path(processing_path(project, "cache"), record.get("audio_path", ""))
    if (not cache.is_file() or file_hash(cache) != record.get("export_sha256")
            or record.get("export_sha256") != registered["sha256"]
            or _spec(_pcm(cache, registered, cancelled)) != _spec(info)
            or record.get("measurement") != _measurement(lock, info)
            or record.get("ready_status") != "ready"):
        raise ValueError("陆战音轨准备文件、规格或已确认记录不一致")
    if require_ready:
        from .audio_preparation import get_prepared_record
        latest = get_prepared_record(project, item)
        fields = ("preparation_id", "source_item", "source_path", "source_sha256", "audio_path", "export_sha256",
            "land_locked_source", "intentional_silence", "measurement", "settings", "settings_hash", "settings_sha256",
            "component", "processing_identity", "manual_adjustment", "manual_parameters", "manual_confirmation", "ready_status", "source_storage")
        if not latest or any(latest.get(field) != record.get(field) for field in fields):
            raise ValueError("本条已有新的准备结果，旧陆战音轨结果未覆盖它")
    if remeasure:
        if work_directory is None:
            raise ValueError("陆战音轨复测需要私有日志目录")
        work = contained_path(processing_path(project, ""), work_directory)
        work.mkdir(parents=True, exist_ok=True)
        if record["intentional_silence"]:
            measured = _measurement(lock, _pcm(cache, registered, cancelled))
        else:
            from .manual_audio_processing import _scan, manual_identity
            measured = _scan(cache, work, "land_locked_final", expected_settings,
                Path(ffmpeg_path), cancelled, manual_identity()["policy"])
            peak = measured.get("true_peak_dbtp")
            if type(peak) not in (int, float) or not math.isfinite(peak) or peak > expected_settings["max_true_peak_dbtp"]:
                raise ValueError("复制音轨的最终真峰值无法验证或超过冻结上限；未发布")
        write_json(work / "measurement.json", {"reused_locked_land_audio": True,
            "preparation_id": record["preparation_id"], "specification": _spec(info), **measured})
    _cancel(cancelled)
    return copy.deepcopy(record)


def _locked_preparation(project, item, source, registered, lock, info, frozen_settings,
                        component, submission, cache, directory):
    now, preparation_id = utc_now(), uuid.uuid4().hex
    record = {"item_id": item["item_id"], "status": "succeeded", "preview": True,
        "export_id": submission, "export_key": item_export_key(item),
        "project_id": registered["project_id"], "project_path": str(project), "speaker_id": item["speaker_id"],
        "task_id": item["task_id"], "scope": item["scope"],
        "source_id": registered["source_id"], "source_kind": lock["kind"], "trigger_id": item.get("trigger_id"),
        "group_id": item.get("group_id"), "language": item.get("language", ""), "text": item.get("text", ""),
        "text_revision": item.get("text_revision"), "audio_id": item.get("audio_id"), "filename": item["filename"],
        "source_path": str(source), "source_sha256": registered["sha256"], "original_path": str(source),
        "original_sha256": registered["sha256"], "audio_path": str(cache), "export_sha256": registered["sha256"],
        "settings": frozen_settings, "settings_hash": settings_hash(frozen_settings), "settings_sha256": settings_hash(frozen_settings),
        "processing_identity": locked_source_identity(lock), "component": component, "measurement": _measurement(lock, info),
        "sample_rate": info["sample_rate"], "channels": info["channels"], "sample_width": 2,
        "land_locked_source": lock, "intentional_silence": _measurement(lock, info)["intentional_silence"],
        "manual_adjustment": False, "manual_parameters": None, "manual_confirmation": None,
        "export_label": ("用户指定静音 · 0.1 秒" if lock["kind"] == "silence" else
            "调度台精修" if "desk_edit" in lock else
            "已有目录成品 · 未重复声音处理" if lock["kind"] == "external" else "已确认音轨复制 · 未重复声音处理"),
        "preparation_id": preparation_id, "source_item": item, "ready_status": "ready", "created_at": now,
        "prepared_at": now, "preparation_submission_id": submission, "cache_key": object_hash(lock),
        "log_directory": str(directory)}
    if item["scope"] == "land":
        record["land_slot_id"] = item["land_slot_id"]
    if registered.get("source_storage") == compact_audio.STORAGE_MODE:
        record["source_storage"] = compact_audio.STORAGE_MODE
        record["log_directory"] = ""
    return record


@project_writer("project")
def adopt_locked_land_copies(project, items, settings, ffmpeg_path, cancelled=None, *,
                            source_snapshot=None, commit_sources=None):
    from contextlib import ExitStack

    from .audio_tracks import _copy_verified, publish_locked_land_tracks
    from .land_voicepack import source_guard, _project, _read, validate_land_source

    project, identity = _project(project)
    component = component_identity(ffmpeg_path)
    submission = uuid.uuid4().hex
    with source_guard(project), ExitStack() as staged:
        snapshot = source_snapshot if source_snapshot is not None else _read(
            project, identity, project_audio_paths=False,
            slot_keys=[item["item_id"] for item in items],
            source_keys=[item["source_id"] for item in items], latest_undo=0)
        copies = []
        checked_files = set()
        directory = None
        for item in items:
            _cancel(cancelled)
            source = resolve_project_path(project, item["audio_path"])
            registered = validate_land_source(project, item, source, identity,
                item["speaker_id"], item["source_id"], _snapshot=snapshot, _checked_files=checked_files)
            lock = _lock_identity(registered)
            info = registered["specification"]
            frozen = processing_settings(lock["copy_origin"]["processing_settings"] if lock["kind"] == "copy" else settings)
            cache = source
            if commit_sources is not None and registered.get("source_storage") != compact_audio.STORAGE_MODE:
                if directory is None:
                    directory = processing_path(project, "cache") / ("land-locked-" + submission)
                    directory.mkdir(parents=True, exist_ok=False)
                    staged.callback(directory.rmdir)
                cache = directory / (registered["sha256"] + ".wav")
                if not cache.is_file():
                    staged.callback(cache.unlink, missing_ok=True)
                    _copy_verified(source, cache, registered["sha256"], cancelled)
            prepared = _locked_preparation(project, item, source, registered, lock, info, frozen,
                                           component, submission, cache, directory)
            copies.append((item, prepared, info))
        if commit_sources is not None:
            result = publish_locked_land_tracks(project, copies, settings, cancelled, commit_sources=commit_sources)
            staged.pop_all()
            return result
        return publish_locked_land_tracks(project, copies, settings, cancelled)


@project_writer("project")
def adopt_locked_land_source(project, item, settings, ffmpeg_path, cancelled=None):
    """Copy verified managed bytes into a ready preparation and immutable base."""
    from .audio_preparation import _reserve, _register, _request_state
    from .audio_tracks import _copy_verified, get_locked_track_record, seal_prepared_track, validate_track_record
    project = Path(project).resolve()
    item = copy.deepcopy(item)
    _cancel(cancelled)
    source, registered = _source(project, item)
    lock = _lock_identity(registered)
    frozen_settings = processing_settings(lock["copy_origin"]["processing_settings"] if lock["kind"] == "copy" else settings)
    previous = get_locked_track_record(project, item)
    if previous:
        return validate_track_record(project, previous, item, cancelled=cancelled)
    info = _pcm(source, registered, cancelled)
    component = component_identity(ffmpeg_path)
    submission = uuid.uuid4().hex
    _reserve(project, [item], frozen_settings, item["speaker_id"], item["task_id"], submission)
    directory = contained_path(processing_path(project, "cache"), processing_path(project, "cache") / ("land-locked-" + submission))
    temporary = None
    try:
        shared = registered.get("source_storage") == compact_audio.STORAGE_MODE
        if shared:
            cache = source
        else:
            directory.mkdir(parents=True, exist_ok=False)
            temporary, cache = directory / ".audio.tmp", directory / "audio.wav"
            _copy_verified(source, temporary, registered["sha256"], cancelled)
            _cancel(cancelled)
            if _spec(_pcm(temporary, registered, cancelled)) != _spec(info) or file_hash(temporary) != registered["sha256"]:
                raise ValueError("陆战已确认音频复制校验失败")
            if _source(project, item)[1] != registered:
                raise ValueError("陆战来源在采用期间改变")
            retry_on_transient_handle(lambda: os.rename(str(temporary), str(cache)))
        record = _locked_preparation(project, item, source, registered, lock, info, frozen_settings,
                                     component, submission, cache, directory)
        _register(project, record, item, submission, frozen_settings, cancelled=cancelled)
        _cancel(cancelled)
        return seal_prepared_track(project, item, record, cancelled=cancelled)
    except (AudioExportCancelled, ProcessingCancelled):
        _request_state(project, item, submission, "pending", reason="采用已取消；来源和已有音轨保留")
        raise
    except (OSError, ValueError, TypeError, KeyError) as exc:
        _request_state(project, item, submission, "error", reason=str(exc))
        raise
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
