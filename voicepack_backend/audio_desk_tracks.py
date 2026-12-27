"""Bind a desk render to the existing slot/source/preparation transaction."""
from __future__ import annotations

import copy
from pathlib import Path
import tempfile

from . import air_voicepack as air, land_voicepack as land, audio_tracks
from . import audio_desk as desk
from .audio_io import file_hash
from .export_settings import ExportSettingsStore, export_directory, land_export_path_candidates
from .audio_preparation import prepare_audio_items
from .product_context import land_export_header
from .project_access import project_write_scope
from .project_paths import processing_path, project_record, read_project_descriptor
from .storage import object_hash
from .tool_paths import get_tool_paths


def slot(project, payload, *, use_owner=False):
    config = read_project_descriptor(project)
    category, language, key = payload.get("category"), payload.get("language", "zh"), payload.get("item_id")
    if category != config.get("category") or category not in ("air", "land"):
        raise ValueError("目标类别与当前项目不符")
    settings, _ = ExportSettingsStore(project).load()
    if category == "air":
        store = air.load_air_store(project, language=language, slot_ids=(key,))
        row = store.get("languages", {}).get(language, {}).get("items", {}).get(key)
        if not row:
            raise ValueError("空战触发不属于当前台词表")
        item = air.air_audio_item(row)
        output = export_directory(project, config, settings, language=language, air=True)
        candidates = [output / air.validate_filename(row["filename"])]
    else:
        store = land.load_land_store(project, audio_slots=(key,))
        row = store.get("items", {}).get(key)
        if not row:
            raise ValueError("陆战槽位不属于当前项目")
        item = land.land_audio_item(row)
        candidates = land_export_path_candidates(project, settings, [row])[key]
    item = item or {}
    owner = item.get("speaker_id")
    speakers = config.get("speakers", [])
    if config.get("workflow") == "tools":
        if (not isinstance(speakers, list) or len(speakers) != 1 or not isinstance(speakers[0], dict)
                or speakers[0].get("role") != "tool_audio_owner" or not speakers[0].get("id")):
            raise ValueError("工具项目的音频归属无效")
        speaker = speakers[0]["id"]
        if any(value and value != speaker for value in (owner, payload.get("speaker_id"))):
            raise ValueError("目标槽位的音频归属与当前工具项目不符")
    else:
        speaker = (owner if use_owner else payload.get("speaker_id")) or payload.get("speaker_id") or owner
        if speaker not in {s["id"] for s in speakers}:
            raise ValueError("请为目标槽位选择当前项目的说话人")
    lyrics = row
    if category == "land":
        # Freeze the same speaker-scoped line as the land source transaction.
        lyrics_language = config.get("language") or "zh"
        assigned = land.land_source_speaker(row, lyrics_language, (config.get("lyrics") or {}).get("default_speaker_id"))
        lyrics = land.land_text_for(row, assigned or speaker, lyrics_language)
    track = (audio_tracks.get_track(project, item) if item else None) or {}
    if track and not audio_tracks.delivery_ready(track, settings):
        track.pop("delivery_path", None)
    observation = None
    for path in candidates:
        try:
            stamp = land_export_header(path)
        except (OSError, ValueError):
            continue
        observation = {"path": str(path), "fingerprint": list(stamp)}
        break
    # Only strings for file tokens crossing QML, which uses IEEE doubles.
    target = {"item_id": key, "project_id": store["project_id"], "category": category, "language": language,
              "speaker_id": speaker, "filename": row["filename"], "audio_id": item.get("audio_id", ""),
              "base_id": track.get("base_id", ""), "edit_revision": track.get("edit_revision", 0),
              "gain_db": float(track.get("gain_db", 0)), "text_revision": lyrics["text_revision"],
              "formal_version": ":".join(map(str, observation["fingerprint"])) if observation else ""}
    if category == "land":
        target.update(lyrics_speaker_id=assigned or "", lyrics_language=lyrics_language)
    return target, track, observation, store, row


def slot_material(project, payload):
    target, track, observation, _, _ = slot(project, payload, use_owner=not payload.get("directory_revision"))
    if payload.get("directory_revision"):
        if not observation or object_hash(observation) != payload["directory_revision"]:
            raise ValueError("此槽位的目录成品已改变，请重新拖入")
        source = dict(target, read_only=True)
        material = desk.new_record(project, Path(observation["path"]), name=target["filename"], source=source)
        if material["file_version"] != ":".join(map(str, observation["fingerprint"][:4])):
            raise ValueError("此槽位的目录成品已改变，请重新拖入")
        return material
    for field in ("audio_id", "base_id", "edit_revision", "gain_db", "speaker_id"):
        expected = payload.get("expected_" + field, payload.get(field))
        if expected is not None and expected != target[field]:
            raise ValueError("拖入期间原槽位音轨已改变，请重新拖入")
    if not track:
        raise ValueError("此槽位没有可编辑的当前音轨")
    clip = track.get("delivery_path")
    if not clip:
        raise ValueError("当前音轨仍在准备，请展开音轨并在就绪后重新拖入")
    if payload.get("expected_delivery_path", clip) != clip:
        raise ValueError("拖入期间在轨 WAV 已改变，请重新拖入")
    return desk.new_record(project, Path(clip), name=target["filename"], source=target)


def occupied(target):
    return bool(target["audio_id"] or target["formal_version"])


class _Registration:
    """In-process capability for exactly one rendered output and frozen target."""

    def __init__(self, material, path, target):
        self.material_id, self.path, self.target = material["id"], path, target
        self.digest = file_hash(path)
        self.origin = material.get("source") or {}

    def proof(self, frozen, project_id, item_id, speaker_id):
        if (self.path != frozen["source"] or self.digest != frozen["sha256"] or
                (project_id, item_id, speaker_id) != tuple(self.target[k] for k in ("project_id", "item_id", "speaker_id"))):
            raise ValueError("调度台渲染结果已改变，未采用")
        proof = {"schema_version": 1, "material_id": self.material_id, "source_sha256": self.digest,
                 "project_id": project_id, "item_id": item_id, "speaker_id": speaker_id}
        if self.origin.get("audio_id") and not self.origin.get("read_only"):
            proof["source_track"] = {key: self.origin[key] for key in (
                "speaker_id", "item_id", "audio_id", "base_id", "edit_revision", "gain_db") if key in self.origin}
        return proof

    def stage(self, row, record):
        if row.get("pending_generated_audio"):
            raise ValueError("此槽已有待处理候选，请先处理该候选")
        if ("lyrics_speaker_id" in self.target
                and (record["source_speaker_id"], record["lyrics_language"]) !=
                (self.target["lyrics_speaker_id"], self.target["lyrics_language"])):
            raise ValueError("目标槽位台词绑定已改变，请重新确认")
        row["pending_generated_audio"] = dict(copy.deepcopy(record), replace_current_only=True,
            preserve_prior_audio=True, replace_prior_audio_id=self.target["audio_id"],
            replace_prior_track=[self.target["base_id"], self.target["edit_revision"]],
            replace_prior_gain_db=self.target["gain_db"])


def commit(project, material, target, *, confirm_overwrite, check=None, cancelled=None, land_changed=None):
    if occupied(target) and confirm_overwrite is not True:
        raise ValueError("目标槽位已有音轨，需确认覆盖")
    category = target["category"]
    guard = land.source_guard(project) if category == "land" else air._lock(project_record(project, air.STORE_NAME))
    with project_write_scope(project):
        temp_root = processing_path(project, "cache")
        temp_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="desk-", dir=temp_root) as work:
            output = Path(work) / "edit.wav"
            desk.render_material(material, output, cancelled=cancelled)
            registration = _Registration(material, output, target)
            key, speaker = target["item_id"], target["speaker_id"]
            with guard:
                latest, _, observation, store, row = slot(project, target)
                if category == "land" and target is material.get("source") and "lyrics_speaker_id" not in target:
                    # Pre-125 stored source. Retain all its original guards.
                    target = dict(target, lyrics_speaker_id=latest["lyrics_speaker_id"],
                                  lyrics_language=latest["lyrics_language"])
                if latest != target:
                    if category == "land" and land_changed is not None:
                        land_changed(latest, None, revision=store["revision"])
                    raise ValueError("目标槽位的音频、台词或成品已改变，请重新确认")
                if row.get("pending_generated_audio"):
                    raise ValueError("此槽已有待处理候选，请先处理该候选")
                if check is not None:
                    check()
                language = target["language"]
                metadata = {"text": row["text"], "target_language": (
                    air.audio_target_language(language) if category == "air"
                    else {"zh": "all_zh", "jp": "all_ja", "en": "en"}.get(language, language))}
                if observation:
                    metadata["completion_observed"] = observation

            # Do not hold the source lock through the immutable copy and FFmpeg.
            # Registration rechecks the frozen slot, sealing rechecks the candidate.
            if category == "air":
                result = air.register_air_external_source(project, key, output, speaker, language=target["language"],
                    expected_text_revision=target["text_revision"], expected_audio_id=target["audio_id"],
                    expected_track=[target["base_id"], target["edit_revision"]], expected_gain_db=target["gain_db"],
                    metadata=metadata, cancelled=cancelled, desk_registration=registration)
                return _prepare(project, target, result["external_summary"]["item"], cancelled)

            staged = land._stage_source(project, {"slot_id": key, "source_path": output, "kind": "external",
                                                  "speaker_id": speaker, "metadata": metadata}, cancelled)
            try:
                result = land._commit_staged_sources(project, store["project_id"], [staged], store["revision"],
                                                     cancelled, desk_registration=registration)
            except BaseException:
                land._discard_staged_sources(project, [staged])
                raise
            item = result["items"][key]["pending_generated_audio"]
            try:
                return _prepare(project, target, item, cancelled)
            finally:
                if land_changed is not None:
                    with guard:
                        land_changed(target, item["audio_id"])


def _prepare(project, target, item, cancelled):
    try:
        settings, _ = ExportSettingsStore(project).load()
        prepared = prepare_audio_items([item], project_path=project, project_id=target["project_id"],
            speaker_id=target["speaker_id"], task_id=item["task_id"], settings=settings,
            ffmpeg_path=get_tool_paths().export_ffmpeg, cancelled=cancelled)
        if not prepared["items"]:
            if prepared["cancelled"]:
                raise ValueError("调度台入轨处理已取消")
            failure = next(iter(prepared["failures"]), {})
            raise ValueError(failure.get("error") or "调度台片段未能完成入轨处理")
        track = prepared["items"][0]
    except BaseException:
        audio_tracks.finish_generated_candidate(project, item, commit=False)
        raise
    new_target = dict(target, audio_id=item["audio_id"], base_id=track["base_id"],
                      edit_revision=track["edit_revision"], gain_db=float(track.get("gain_db", 0)))
    return new_target, track
