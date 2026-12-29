"""`land.*`（M6）：陆战逐槽台词的读快照、文本写回、台词表往返与逐槽音频动作。

第一批只开最小竖切：QML 编辑面必须先拿到**带 revision 的快照**，写 op 才能把 CAS
基线原样带回；协议 §6 要求写 op 一律带 `expected_revision`。分组、家族、条目与计数
全部取自 `land_voicepack.load_land_store` 的同一权威记录，不新造判定、不重算身份。

第二批补台词表的表级往返（`land.lyrics.*`）：预览只读并给出差异清单，采用与保存都
把 UI 确认时看到的文件 SHA 原样带回，所以「预览 → 确认 → 写」之间文件被换掉会失败
而不是静默采用另一份内容。写回仍是一次 CAS（`adopt_land_texts`）。

第三批补逐槽音频（`land.audio.*`）：导入/静音只负责把**来源**登记进权威记录，响度
处理与音轨基底仍由 `AudioExportCoordinator` 在后台跑（与 Widgets 同一条链路），完成
后经 `land.audio.changed` 事件回推；撤销只回退当前指针并重新绑定已有基底，不做 DSP。

沿用既有纪律：列表不回路径（协议 §2，音频按 item_id 另取）、单次投影行数有上限并带
`truncated`、后端原文只进 `detail` 供日志使用，界面文案由 C++ 三语目录渲染。
"""

import copy
import io
import threading
import uuid
import wave
from pathlib import Path

from voicepack_service.audio_ops import PEAKS_COLUMNS
from voicepack_service.production_audio_status import (
    directory_observation, production_audio_states, production_audio_status, production_status_scope,
)
from voicepack_service.project_ops import ProjectOpsError

# 陆战满表 1112 条。默认页与 audio.session.open 的 120 同档，避免一次把整表塞进信封。
LAND_ROW_LIMIT = 120
LAND_ROW_MAX = 400
# 与 land_voicepack._text 的上限一致：在 op 层先拒，写回才只有一种失败原因。
LAND_TEXT_MAX = 32767
# 台词表差异清单只回这一批；真实改动数另给 changed，界面不必数行。
LAND_CHANGE_LIMIT = 200
# 与 audio_edits / flow.infer 同一组可导入后缀；其它文件先拒，别让 ffmpeg 决定。
AUDIO_SUFFIXES = frozenset((".wav", ".flac", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wma",
                            ".aiff", ".aif", ".alac"))


def _int(value, default=0):
    return value if type(value) is int else default


def _track_normalization(track, production):
    """Use the proof frozen with the copy, never the donor's current track."""
    measurement = track.get("measurement")
    lock = track.get("land_locked_source")
    base_only = track.get("base_sha256") != track.get("export_sha256")
    while isinstance(measurement, dict) and measurement.get("integrated_loudness_status") == "not_remeasured_copy":
        origin = (lock or {}).get("copy_origin") or {}
        # Older copy proofs store the edit counter but not the base digest.
        # Be conservative about their numbers when a clip may have changed.
        if origin.get("base_sha256"):
            base_only |= origin["base_sha256"] != origin.get("sha256")
        else:
            base_only |= bool(origin.get("edit_revision"))
        measurement = origin.get("measurement")
        lock = origin.get("land_locked_source")
    if not isinstance(measurement, dict):
        return None
    if (not production and measurement.get("processing_mode") != "preserved_short"
            and measurement.get("integrated_loudness_status") != "target_unmet"):
        return None
    result = {key: measurement.get(key) for key in
              ("integrated_lufs", "true_peak_dbtp", "loudness_method", "processing_mode",
               "integrated_loudness_status")}
    if base_only:
        result["base_only"] = True
    return result


def _unedited_directory_snapshot(item, track):
    return (bool((item.get("metadata") or {}).get("completed_export"))
            and not (track or {}).get("edit_revision") and not (track or {}).get("gain_db"))


def _audio_row_projection(item_id, row):
    # 局部提交读的是原始槽位。台词、修订和就绪状态只由说话人/语种投影提供。
    audio = row.get("current_audio")
    audio = audio if isinstance(audio, dict) else {}
    return {
        "item_id": item_id,
        "family_id": str(row.get("family_id") or ""),
        "has_audio": bool(audio),
        "audio_id": str(audio.get("audio_id") or ""),
        "audio_state": str(audio.get("state") or ""),
    }


def _land_audio_update(project, item_id, audio_id):
    """Return the authoritative revision, and only a confirmed matching audio change."""
    from voicepack_backend.land_voicepack import load_land_store_raw

    store = load_land_store_raw(project, slot_keys=(item_id,))
    update = {"revision": store["revision"]}
    row = store["items"].get(item_id)
    if audio_id and row and (row.get("current_audio") or {}).get("audio_id") == audio_id:
        update["item"] = dict(_audio_row_projection(item_id, row), confirmed=True)
    return update


def _row_projection(item_id, row):
    return {
        **_audio_row_projection(item_id, row),
        "group_id": str(row.get("group_id") or ""),
        "section": str(row.get("section") or ""),
        "filename": str(row.get("filename") or ""),
        "description": str(row.get("description") or ""),
        "text": str(row.get("text") or ""),
        **({"source_speaker_id": row["source_speaker_id"], "source_speaker_name": row.get("source_speaker_name", "")}
           if row.get("source_speaker_id") else {}),
        **({"note": row["note"]} if row.get("note") else {}),
        "text_revision": _int(row.get("text_revision")),
        "ready": bool(row.get("ready")),
        "status": str(row.get("status") or ""),
        # 后端原文（last_error）留在服务端进日志，前端只拿"有没有错"，与 flow.* 同口径。
        "error_present": bool(row.get("last_error")),
    }


def _group_projection(store):
    from voicepack_backend.land_display_groups import display_section

    counts = {}
    for row in store["items"].values():
        counts[str(row.get("group_id") or "")] = counts.get(str(row.get("group_id") or ""), 0) + 1
    groups = []
    for group in store["groups"]:
        if not isinstance(group, dict):
            continue
        group_id = str(group.get("group_id") or "")
        groups.append({"group_id": group_id,
                       "label": str(group.get("label") or group_id),
                       "section": str(group.get("section") or ""),
                       "enabled": display_section(group) in store.get("production_groups", ("crew", "radio")),
                       "count": counts.get(group_id, 0)})
    return groups


def _display_group_projection(store):
    """Project existing rows into the Widgets categories, never rewrite groups."""
    from voicepack_backend.land_display_groups import (
        CATEGORY_ORDER, category_label, display_category, display_section,
    )

    metadata = {row["group_id"]: row for row in store["groups"]}
    counts = {}
    for key in store["order"]:
        row = store["items"][key]
        category = (display_section(row), display_category(row))
        counts[category] = counts.get(category, 0) + 1
    enabled = store.get("production_groups", ("crew", "radio"))
    ordered = [(section, category) for section, categories in CATEGORY_ORDER.items()
               for category in categories if (section, category) in counts or section not in enabled]
    ordered.extend(category for category in counts if category not in ordered)
    return [{"group_id": category, "label": category_label(category, metadata),
             "section": section, "count": counts.get((section, category), 0), "enabled": section in enabled}
            for section, category in ordered]


def _display_category_ids(store, category):
    from voicepack_backend.land_display_groups import display_category

    if (not isinstance(category, str) or not category
            or category not in {row["group_id"] for row in _display_group_projection(store)}):
        raise ProjectOpsError("bad_params", {"field": "display_category"})
    return [key for key in store["order"] if display_category(store["items"][key]) == category]


def _families_projection(project, store):
    """家族清单（分配计划的输入）：家族只来自随附模板的权威记录。

    列表只投影音轨登记状态。实际来源仍由预览和批量复制核验。
    音轨登记只用于 `track_record_is_current` 的布尔判定，不需要地址解析：
    整份索引的逐字段重定位曾让每次刷新多付数秒。
    """
    from voicepack_backend.audio_export import item_export_key
    from voicepack_backend.audio_tracks import read_raw_track_records, track_record_is_current
    from voicepack_backend.land_voicepack import land_audio_item

    items = {}
    for family in store.get("families") or []:
        if not isinstance(family, dict):
            continue
        for identity in family.get("member_ids") or []:
            row = store["items"].get(str(identity))
            if row is not None:
                item = land_audio_item(row)
                if item:
                    items[str(identity)] = item
    tracks = {}
    if items:
        try:
            tracks = read_raw_track_records(project, tuple(item_export_key(item) for item in items.values()))
        except (OSError, ValueError) as exc:
            raise ProjectOpsError("land_store_unreadable", {"detail": str(exc)}) from exc
    families = []
    for family in store.get("families") or []:
        if not isinstance(family, dict):
            continue
        members = []
        for identity in family.get("member_ids") or []:
            key = str(identity)
            row = store["items"].get(key)
            if row is None:
                continue
            item = items.get(key) or {}
            confirmed = False
            track = None
            if item:
                track = tracks.get(item_export_key(item))
                confirmed = track_record_is_current(track, item)
            members.append({"item_id": key,
                            "filename": str(row.get("filename") or ""),
                            "has_audio": bool(item), "confirmed": confirmed,
                            "directory_only": _unedited_directory_snapshot(item, track if confirmed else None)})
        if not members:
            continue
        families.append({
            "family_id": str(family.get("family_id") or ""),
            "group_id": str(family.get("group_id") or ""),
            "source_key": str(family.get("source_key") or ""),
            "label": str(family.get("source_key") or family.get("family_id") or ""),
            "members": members,
        })
    return families


def _edit_frames(track, ratios):
    """把界面波形上的比例选区换算成基底帧（与 Widgets native_track_timeline 同一坐标系）。

    横轴覆盖「基底经当前剪辑后的完整时间线」：段和给出当前帧数，采样率取基底。
    """
    state = track.get("edit_state") if isinstance(track.get("edit_state"), dict) else {}
    base = track.get("base_specification") if isinstance(track.get("base_specification"), dict) else {}
    clip = track.get("clip_specification") if isinstance(track.get("clip_specification"), dict) else {}
    segments = state.get("segments")
    if isinstance(segments, list) and segments:
        frames = sum(int(end) - int(start) for start, end in segments
                     if isinstance(start, int) and isinstance(end, int) and end > start)
    else:
        frames = int(track.get("frame_count") or clip.get("frames") or base.get("frames") or 0)
    if frames <= 0:
        raise ProjectOpsError("land_audio_edit_failed", {"detail": "音轨缺少明确的时间线"})
    start = int(round(min(1.0, max(0.0, float(ratios[0]))) * frames))
    end = int(round(min(1.0, max(0.0, float(ratios[1]))) * frames))
    return [min(start, frames), min(max(end, start), frames)]


def _counts(store):
    result = {"total": 0, "ready": 0, "needs_text": 0, "stale": 0, "completed": 0, "with_audio": 0}
    for row in store["items"].values():
        result["total"] += 1
        status = str(row.get("status") or "")
        if row.get("ready"):
            result["ready"] += 1
        if status in result:
            result[status] += 1
        if row.get("current_audio"):
            result["with_audio"] += 1
    return result


def _workbook_path(payload):
    raw = payload.get("path")
    if not isinstance(raw, str) or not raw.strip():
        raise ProjectOpsError("bad_params", {"field": "path"})
    path = Path(raw)
    if path.suffix.lower() != ".xlsx":
        # 后端只认自己写出的工作簿格式；拿 .list/.txt 进来不是"空表"而是错的表。
        raise ProjectOpsError("bad_params", {"field": "path"})
    return path


def _completion_work(project, arguments, _unused):
    """Existing QRunnable delegate: read mapping or adopt one exact observation."""
    from voicepack_backend import product_context
    from voicepack_backend.storage import object_hash

    cancelled, context = arguments["cancelled"], arguments["context"]
    if cancelled.is_set():
        raise InterruptedError("成品载入已取消")
    if arguments["mode"] == "load":
        loaded = product_context.load_product_context(project, context["config"], cancelled, include_kill_effects=True)
        if loaded is None:
            raise InterruptedError("成品映射读取已取消")
        settings, rows, config = loaded
        return {"settings": settings, "rows": rows, "config": config,
                "optional_ids": {row["item_id"] for row in rows if row.get("group_id") == "air_kill_effects"}}
    if arguments["mode"] == "audio_states":
        return production_audio_states(project, context, arguments["item_ids"],
                                       arguments["observations"], cancelled)
    if arguments["mode"] == "adopt_batch":
        outcomes = []
        for item_id, candidate, stamp in arguments["batch"]:
            if cancelled.is_set():
                break
            single = dict(arguments, mode="adopt", completed=candidate,
                          selection={"item_id": item_id, "expected_revision": None})
            try:
                outcomes.append((item_id, stamp, _completion_work(project, single, None), ""))
            except InterruptedError:
                break
            except Exception as exc:
                outcomes.append((item_id, stamp, None, str(exc)))
        return outcomes
    from voicepack_backend import air_voicepack, land_voicepack
    from voicepack_backend.land_audio import adopt_completed_export
    from voicepack_backend.project_access import project_write_scope
    from voicepack_backend.project_paths import project_record

    category, language = context["category"], context["language"]
    guard = (air_voicepack._lock(project_record(project, air_voicepack.STORE_NAME))
             if category == "air" else land_voicepack.source_guard(project))
    with project_write_scope(project), guard:
        store = (air_voicepack.load_air_store(project) if category == "air"
                 else land_voicepack.load_land_store(project, audio_slots=(arguments["selection"]["item_id"],)))
        partition = store["languages"][language] if category == "air" else store
        revision = object_hash(partition) if category == "air" else store["revision"]
        expected = arguments["selection"]["expected_revision"]
        if store["project_id"] != context["project_id"] or (expected is not None and revision != expected):
            raise ValueError("台词或当前音频已改变，请刷新当前条目后重试")
        row = partition["items"].get(arguments["selection"]["item_id"])
        if row is None:
            raise ValueError("目录成品对应的稳定条目不存在")
        observed = ((row.get("current_audio") or {}).get("metadata") or {}).get("completion_observed") or {}
        candidate = arguments["completed"]
        if (observed.get("path") == candidate.get("path")
                and tuple(observed.get("fingerprint", ())) == tuple(candidate.get("fingerprint", ()))):
            return {"unchanged": True, "revision": revision}
        result = adopt_completed_export(project, row, candidate, arguments["settings"], context["config"],
            speaker_id=context["speaker_id"], expected_revision=revision if category == "land" else None,
            cancelled=cancelled.is_set,
            preserve_edits=context["config"].get("workflow") == "tools",
            replace_current_only=context["config"].get("workflow") != "tools")
        result["revision"] = (object_hash(result["store"]["languages"][language])
                              if category == "air" else result["store"]["revision"])
        return result


def _audio_waveform_work(project, request, _unused):
    from voicepack_backend.audio_io import cached_value, file_hash
    from voicepack_backend.audio_edits import read_pcm_wave
    from voicepack_backend.audio_tracks import validate_track_record
    from voicepack_service.audio_ops import peaks_from_file

    path, track = Path(request["path"]), request["track"]

    def read():
        try:
            # A text edit invalidates future publishing, not playback of the current sealed clip.
            validate_track_record(project, track, request["item"], _land_preview=True)
            if file_hash(path) != request["sha256"]:
                raise ValueError("试听文件已改变；没有用缓存或原音频冒充当前结果")
            pcm = read_pcm_wave(path)
            specification = request["specification"]
            if any(key in specification and pcm[field] != specification[key]
                   for key, field in (("sample_rate", "rate"), ("channels", "channels"), ("sample_width", "width"))):
                raise ValueError("试听文件实际 PCM 规格与记录不一致")
            frames = sum(end - start for start, end in track["edit_state"]["segments"])
            rate = (track.get("base_specification") or {}).get("sample_rate") or track.get("sample_rate")
            if (not frames or not rate or abs(pcm["frames"] / pcm["rate"] - frames / rate)
                    > max(1 / pcm["rate"], 1 / rate) + 1e-9):
                raise ValueError("试听规格与基底时长不一致，未混用选区坐标")
            info = peaks_from_file(path, PEAKS_COLUMNS)
            return {"duration_ms": info["duration_ms"], "sample_rate": info["sample_rate"],
                    "channels": info["channels"], "bits_per_sample": pcm["width"] * 8,
                    "peaks": {key: info[key] for key in ("path", "sha256", "columns")}}
        except (OSError, ValueError, EOFError, wave.Error) as exc:
            return {"state": "error", "detail": str(exc), "audio_path": "", "audio_source": "",
                    "playback_sha256": ""}

    view = cached_value(path, request["key"], read)
    if "delivery_settings" in request and view.get("state") != "error":
        from voicepack_backend.audio_tracks import ensure_track_delivery
        ready = ensure_track_delivery(project, request["item"], track, request["delivery_settings"])
        return dict(view, track=dict(request["view_track"], gain_source_path=ready["gain_source_path"],
                                     delivery_path=ready["delivery_path"]))
    return view


def _preview_pcm(raw, patch):
    """Decode for display only. The player always opens the original source."""
    from voicepack_backend.pcm_wav import read_pcm
    try:
        info, payload = read_pcm(None, raw_bytes=raw)
    except ValueError as exc:
        if not patch:
            raise
        import subprocess
        from voicepack_backend.tool_paths import get_tool_paths
        # An old pack can contain compressed clips or float WAV. Keep the
        # display samples in memory, with no track creation or loudness filter.
        decoded = subprocess.run([str(get_tool_paths().export_ffmpeg), "-nostdin", "-v", "error",
            "-protocol_whitelist", "pipe", "-i", "pipe:0", "-map", "0:a:0",
            "-c:a", "pcm_s16le", "-f", "wav", "pipe:1"], input=raw, capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if decoded.returncode:
            raise ValueError("来源音频无法解码：" + decoded.stderr.decode("utf8", "replace")[:240]) from exc
        with wave.open(io.BytesIO(decoded.stdout), "rb") as audio:
            rate, channels = audio.getframerate(), audio.getnchannels()
            payload = audio.readframes(audio.getnframes())
        return rate, channels, len(payload) // (channels * 2), 2, 0, payload
    rate, channels = info["sample_rate"], info["channels"]
    width = info["sample_width"]
    if not 8000 <= rate <= 192000 or channels not in (1, 2):
        raise ValueError("来源音频格式无效" if patch else "目录成品不是支持的整数 PCM WAV")
    return rate, channels, info["frames"], width, width * 8, payload


def _directory_wave_work(project, request, _unused):
    """Preview one discovered exact WAV as-is; no project registration or DSP."""
    import hashlib
    from voicepack_backend.audio_io import cached_value
    from voicepack_backend.audio_edits import waveform_peaks
    from voicepack_backend.land_voicepack import _regular_file
    from voicepack_service.audio_ops import AudioOps, encode_peaks

    path, expected = Path(request["path"]), tuple(request["fingerprint"])

    def read():
        try:
            source, before = _regular_file(path)
            if before != expected:
                raise ValueError("目录成品已变更，等待文件写入稳定")
            raw = source.read_bytes()
            rate, channels, frames, width, bits, payload = _preview_pcm(raw, request.get("patch"))
            if len(payload) != frames * channels * width or _regular_file(source)[1] != expected:
                raise ValueError("目录成品仍在写入，未使用过期内容")
            blob = encode_peaks(waveform_peaks({"width": width, "channels": channels,
                "rate": rate, "frames": frames, "pcm": payload}, bins=PEAKS_COLUMNS))
            digest = hashlib.sha256(blob).hexdigest()
            target = AudioOps._write_peaks(digest, blob)
            return {"state": "ready", "audio_path": str(source),
                "playback_sha256": hashlib.sha256(raw).hexdigest(),
                "duration_ms": round(frames * 1000 / rate), "sample_rate": rate, "channels": channels,
                "bits_per_sample": bits,
                "peaks": {"path": str(target), "sha256": digest, "columns": PEAKS_COLUMNS}}
        except (OSError, ValueError, EOFError, wave.Error) as exc:
            return {"state": "error", "detail": str(exc), "audio_path": "", "playback_sha256": ""}

    return cached_value(path, request["key"], read)


def _published_wave_work(project, request, unused):
    directory, preview, published_sha = request["published_check"]
    checked = _directory_wave_work(project, directory, unused)
    if checked.get("playback_sha256") != published_sha or checked.get("state") != "ready":
        return {**preview, **checked}
    return _audio_waveform_work(project, request, unused)


def _thumbnail_batch(project, request, _unused):
    from voicepack_backend.land_voicepack import _regular_file
    from voicepack_backend.storage import contained_path, object_hash
    from voicepack_backend.audio_io import file_hash, peek_value
    from voicepack_service.audio_ops import peaks_from_file
    from voicepack_service.production_audio_status import production_audio_states

    states = request["states"]
    missing = set(request["items"]) - states.keys()
    if missing:
        states.update(production_audio_states(project, request["context"], missing,
                                              request["observed"], threading.Event()))
    results = {}
    for key, state in states.items():
        source = state.get("wave_source") or {}
        row = {"audio_id": state.get("audio_id", ""), "wave_source": source, "state": "empty"}
        results[key] = row
        if not source:
            continue
        try:
            if "fingerprint" in source:
                path, fingerprint = _regular_file(source["path"])
                if list(fingerprint) != source["fingerprint"]:
                    raise ValueError("目录成品已变更，等候稳定的版本")
                row["directory_preview"] = True
                stamp = directory_observation(source)
                existing = peek_value(path, "directory-preview:" + object_hash(stamp))
                if existing and existing.get("state") == "ready":
                    row.update(existing["peaks"], duration_ms=existing["duration_ms"], state="ready")
                    row["directory_preview"] = not (source.get("published_sha256")
                        and source["published_sha256"] == existing.get("playback_sha256"))
                    continue
            else:
                path = contained_path(project, source["path"])
            info = peaks_from_file(path)
            if "fingerprint" in source and _regular_file(path)[1] != fingerprint:
                raise ValueError("目录成品在读取时已改变，等候稳定的版本")
            if source.get("published_sha256"):
                row["directory_preview"] = file_hash(path) != source["published_sha256"]
            row.update(info, state="ready")
        except (OSError, ValueError, EOFError, wave.Error) as exc:
            row.update(state="error", detail=str(exc))
    return results


class LandOps:
    """陆战文件操作可用纯项目上下文；GSV 仍复用现有模型会话。"""

    def __init__(self, training_ops=None, flow_ops=None, *, project_ops=None, context=None, preset_root=None,
                 settings_store=None) -> None:
        from voicepack_service.lyrics_presets import LyricsPresets

        self.train = training_ops
        self.flow = flow_ops
        self.project_ops = project_ops if project_ops is not None else getattr(training_ops, "project_ops", None)
        self.presets = LyricsPresets(preset_root, self.project_ops)
        self._lyrics_preview_context = None
        self.settings_store = settings_store
        self._production_seeds = {}
        # 内部显式注入的 {path, config} 快照；不从 land.* 请求接收可信配置。
        self.context = context
        self._send_event = None
        self._coordinator = None
        self._adoption = None
        self._jobs = {}  # job_id -> item_id（准备完成后从事件里清）
        self._export_jobs = {}  # job_id -> {destination, count}
        self._retry_jobs = {}
        self._allocation_preview = None
        self._wave_signals, self._wave_jobs = None, {}
        self._thumbnail_signals, self._thumbnail_replies = None, {}
        self._audio_io_signals, self._audio_io_replies = None, {}
        # One monitor/execution owner is shared with AirAudioOps. Initial
        # snapshots and later exact file changes reconcile the current slot.
        self._completion_monitor = self._completion_signals = None
        self._completion_context = self._completion_target = None
        self._completion_watch = ""
        self._completion_snapshot, self._completion_loaded = {}, None
        self._completion_selection, self._completion_jobs = None, {}
        self._completion_seen, self._completion_failed, self._completion_problems = {}, set(), {}
        self._completion_baseline = None
        self._completion_audio_observed = None
        self._completion_audio_pending = set()
        self._completion_audio_states = {}
        self._completion_pending = {}
        self._completion_results = {}
        self._completion_state = "pending"

    def bind_events(self, send) -> None:
        """serve() 注入：send(op, payload) 把 event 帧写给客户端（主线程）。"""
        self._send_event = send

    def _emit(self, op, payload) -> None:
        if self._send_event is not None:
            self._send_event(op, payload)

    def _completion_owner(self):
        return self

    def _completion_training(self):
        return self.train

    def _completion_expected(self, payload):
        value = payload.get("expected_revision")
        if type(value) is not int:
            raise ProjectOpsError("bad_params", {"field": "expected_revision"})
        return value

    def _completion_scope(self, payload):
        session = self._require_session()
        project, config = self._project_path().resolve(), copy.deepcopy(session["config"])
        generation = payload.get("context_generation")
        if type(generation) is not int or generation < 0:
            raise ProjectOpsError("bad_params", {"field": "context_generation"})
        if payload.get("project_id") != config.get("project_id"):
            raise ProjectOpsError("project_invalid", {"detail": "成品观察与当前项目不一致"})
        context = {"project_path": str(project), "project_id": config["project_id"],
            "category": config["category"], "language": config.get("language", "zh"),
            "speaker_id": session["speaker_id"], "context_generation": generation, "config": config}
        if config["category"] == "land":
            preview_only = payload.get("directory_preview_only", False)
            if type(preview_only) is not bool:
                raise ProjectOpsError("bad_params", {"field": "directory_preview_only"})
            context["directory_preview_only"] = preview_only
        return context

    def _completion_current(self):
        context, target = self._completion_context, self._completion_target
        if not context or target is None:
            return False
        opened = target.project_ops.opened if target.project_ops is not None else target.context
        if not isinstance(opened, dict) or not opened.get("path"):
            return False
        config = opened.get("config") or {}
        if (str(Path(opened["path"]).resolve()) != context["project_path"]
                or config.get("project_id") != context["project_id"]
                or config.get("category") != context["category"]):
            return False
        if context["config"].get("workflow") != "tools":
            session = getattr(target._completion_training(), "session", None)
            if (not isinstance(session, dict) or not session.get("path")
                    or str(Path(session["path"]).resolve()) != context["project_path"]
                    or (session.get("config") or {}).get("project_id") != context["project_id"]
                    or session.get("speaker_id") != context["speaker_id"]):
                return False
        return True

    def completion_start(self, payload):
        context, owner = self._completion_scope(payload), self._completion_owner()
        owner._completion_stop()
        owner._completion_context, owner._completion_target = context, self
        owner._completion_watch = uuid.uuid4().hex
        owner._completion_state = "checking"
        owner._completion_submit("load")
        return {**owner._completion_public(), "state": "checking"}

    def _completion_match(self, target, context, payload):
        if (self._completion_target is not target or context != self._completion_context
                or payload.get("watch_id") != self._completion_watch or not self._completion_current()):
            raise ProjectOpsError("bad_params", {"field": "watch_id/context_generation"})

    def completion_select(self, payload):
        context, owner = self._completion_scope(payload), self._completion_owner()
        owner._completion_match(self, context, payload)
        item_id, blocked = payload.get("item_id"), payload.get("blocked")
        if not isinstance(item_id, str) or type(blocked) is not bool:
            raise ProjectOpsError("bad_params", {"field": "item_id/blocked"})
        expected = self._completion_expected(payload) if item_id else None
        previous = owner._completion_selection
        selection = {"item_id": item_id, "blocked": blocked, "expected_revision": expected}
        if previous != selection:
            for job in owner._completion_jobs.values():
                if job["mode"] in ("adopt", "adopt_batch"):
                    job["cancelled"].set()
        owner._completion_selection = selection
        if payload.get("retry") is True and not blocked:
            completed = owner._completion_snapshot.get("completed", {}).get(item_id)
            if completed:
                stamp = (str(completed["path"]), tuple(completed["fingerprint"]))
                owner._completion_failed.discard((item_id, stamp))
                owner._completion_results.pop(item_id, None)
        if payload.get("rescan") is True:
            if owner._completion_loaded is not None:
                owner._completion_monitor.refresh()
            elif not any(job["mode"] == "load" and job["watch_id"] == owner._completion_watch
                         for job in owner._completion_jobs.values()):
                owner._completion_snapshot = {"checking": True}
                owner._completion_emit(state="checking")
                owner._completion_submit("load")
        else:
            owner._completion_try_adopt()
        return owner._completion_public()

    def completion_stop(self, payload):
        owner = self._completion_owner()
        context = owner._completion_context or {}
        if (payload.get("watch_id") != owner._completion_watch
                or payload.get("project_id") != context.get("project_id")
                or payload.get("context_generation") != context.get("context_generation")
                or context.get("category") == "air" and payload.get("language") != context.get("language")
                or owner._completion_target is not self):
            raise ProjectOpsError("bad_params", {"field": "watch_id/context_generation"})
        owner._completion_stop()
        return {"stopped": True}

    def _completion_stop(self):
        for job in self._completion_jobs.values():
            job["cancelled"].set()
        if self._completion_monitor is not None:
            self._completion_monitor.stop()
        self._completion_context = self._completion_target = None
        self._completion_watch = ""
        self._completion_snapshot, self._completion_loaded = {}, None
        self._completion_selection = None
        self._completion_state = "pending"
        self._completion_seen, self._completion_failed, self._completion_problems = {}, set(), {}
        self._completion_baseline = None
        self._completion_audio_observed = None
        self._completion_audio_pending = set()
        self._completion_audio_states = {}
        self._completion_pending = {}
        self._completion_results = {}

    def _completion_public(self, **extra):
        context, snapshot = self._completion_context or {}, self._completion_snapshot
        optional = (self._completion_loaded or {}).get("optional_ids", set())
        counts = {key: len(snapshot.get(key, {})) - sum(item in snapshot.get(key, {}) for item in optional)
                  for key in ("completed", "unknown", "errors")}
        counts["total"] = max(0, snapshot.get("total", 0) - len(optional))
        return {**{key: value for key, value in context.items() if key != "config"},
            "formal_counts": counts,
            "watch_id": self._completion_watch, "state": self._completion_state,
            "checking": bool(snapshot.get("checking", self._completion_loaded is None)),
            "total": snapshot.get("total", 0), "completed_ids": list(snapshot.get("completed", {})),
            "incomplete_ids": list(snapshot.get("incomplete", {})), "unknown": snapshot.get("unknown", {}),
            "errors": snapshot.get("errors", {}), "item_id": (self._completion_selection or {}).get("item_id", ""),
            "external_states": dict(self._completion_results),
            "directory_revisions": {key: ":".join(map(str,
                ((value["path"],) if context.get("directory_preview_only") else ())
                + tuple(value.get("fingerprint", ()))
                + ((value["notification"],) if value.get("notification") else ())))
                for key, value in snapshot.get("completed", {}).items()}, **extra}

    def _completion_emit(self, **extra):
        self._completion_state = extra.get("state", self._completion_state)
        if self._completion_current():
            self._completion_target._emit("land.completion.changed", self._completion_public(**extra))

    def _completion_submit(self, mode, **arguments):
        from PySide6.QtCore import QThreadPool, Qt
        from voicepack_service.land_adoption import _Adopt, _Signals

        if self._completion_signals is None:
            self._completion_signals = _Signals()
            self._completion_signals.done.connect(self._completion_done, Qt.ConnectionType.QueuedConnection)
        identifier, cancelled = uuid.uuid4().hex, threading.Event()
        context = copy.deepcopy(self._completion_context)
        request = {"mode": mode, "context": context, "cancelled": cancelled, **arguments}
        self._completion_jobs[identifier] = {**request, "watch_id": self._completion_watch}
        QThreadPool.globalInstance().start(_Adopt(identifier, Path(context["project_path"]), request, None,
            self._completion_signals, adopter=_completion_work))
        return identifier

    def _completion_done(self, identifier, result, error):
        job = self._completion_jobs.pop(identifier, None)
        if (not job or job["watch_id"] != self._completion_watch or not self._completion_current()):
            return
        if job["mode"] == "audio_states":
            changed = {key: state for key, state in (result or {}).items()
                       if key not in self._completion_audio_pending
                       and self._completion_audio_states.get(key) != state}
            if changed:
                self._completion_audio_states.update(changed)
                self._completion_emit(audio_states=changed)
            if error and not job["cancelled"].is_set():
                self._completion_emit(state="error", detail=error)
            self._flush_audio_states()
            return
        if job["mode"] == "adopt_batch":
            self._completion_batch_done(job, result or [], error)
            return
        if job["cancelled"].is_set():
            self._completion_emit(state="pending")
            self._completion_try_adopt()
            return
        if error:
            if job["mode"] == "adopt":
                # The registry may have committed before sealing failed. A
                # changed store revision is not permission to retry the same
                # observed file; only explicit retry clears this failure.
                self._completion_failed.add(job["signature"][:2])
                self._completion_problems[job["selection"]["item_id"]] = error
            else:
                self._completion_snapshot = {"checking": False, "errors": {"context": error}}
            self._completion_emit(state="error", detail=error)
            if job["mode"] == "adopt":
                self._completion_results[job["selection"]["item_id"]] = "error"
                self._completion_try_adopt()
            return
        if job["mode"] == "load":
            from voicepack_ui.tool_export_completion import ToolExportCompletionMonitor
            self._completion_loaded = result
            if self._completion_monitor is None:
                self._completion_monitor = ToolExportCompletionMonitor(include_gsv=True, include_air=True)
                self._completion_monitor.changed.connect(self._completion_changed)
            monitor_config = dict(result["config"], require_playable=production_status_scope(self._completion_context))
            self._completion_monitor.set_context(self._completion_context["project_path"],
                result["settings"], result["rows"], monitor_config)
            return
        selection = self._completion_selection or {}
        if selection != job["selection"] or selection.get("blocked"):
            return
        revision = result["revision"]
        preserved = bool(result.get("preserved"))
        self._completion_seen[job["signature"]] = preserved
        self._completion_seen[(selection["item_id"], job["signature"][1], str(revision))] = preserved
        self._completion_problems.pop(selection["item_id"], None)
        item_id = selection["item_id"]
        self._completion_results[item_id] = "preserved" if preserved else "ready"
        if self._completion_pending.get(item_id) == job["signature"][1]:
            self._completion_pending.pop(item_id, None)
        selection["expected_revision"] = revision
        if preserved:
            self._completion_emit(state="preserved")
            self._completion_try_adopt()
            return
        if not result.get("unchanged"):
            self._completion_target._coordinator_instance().refresh_track(
                self._completion_context["project_path"], result["item"], result["track"])
        self._completion_emit(state="ready" if not result.get("unchanged") else "unchanged", revision=revision)
        self._completion_try_adopt()

    def _completion_batch_done(self, job, results, error):
        updated = []
        for item_id, stamp, outcome, failure in results:
            if self._completion_pending.get(item_id) == stamp:
                self._completion_pending.pop(item_id, None)
            if failure:
                self._completion_failed.add((item_id, stamp))
                self._completion_results[item_id] = "error"
                self._completion_problems[item_id] = failure
            elif outcome:
                preserved = bool(outcome.get("preserved"))
                self._completion_results[item_id] = "preserved" if preserved else "ready"
                self._completion_problems.pop(item_id, None)
                revision = outcome["revision"]
                self._completion_seen[(item_id, stamp, str(revision))] = preserved
                if not preserved and not outcome.get("unchanged"):
                    updated.append(item_id)
        if error:
            for item_id, _candidate, stamp in job["batch"]:
                if self._completion_pending.get(item_id) == stamp:
                    self._completion_pending.pop(item_id, None)
                self._completion_failed.add((item_id, stamp))
                self._completion_results[item_id] = "error"
        # A batch may have committed just before selection changed. Publish
        # completed IDs even after cancellation so the UI refreshes its CAS.
        if updated:
            self._completion_emit(state="external_updated", updated_ids=updated)
            # Wait for the frontend to acknowledge its newly loaded revision.
            self._completion_selection = None
            return
        self._completion_emit(state="observed")
        self._completion_try_adopt()

    def _completion_changed(self, snapshot):
        if not self._completion_current():
            self._completion_stop()
            return
        self._completion_snapshot = copy.deepcopy(snapshot)
        context = self._completion_context
        if production_status_scope(context):
            self._completion_emit(state="checking" if snapshot.get("checking") else "observed")
            if not snapshot.get("checking"):
                observed = snapshot.get("completed", {})
                previous = self._completion_audio_observed
                if previous is None:
                    self._completion_audio_pending.update(row["item_id"] for row in self._completion_loaded["rows"])
                else:
                    self._completion_audio_pending.update(key for key in previous.keys() | observed.keys()
                                                          if previous.get(key) != observed.get(key))
                self._completion_audio_observed = observed
                self._flush_audio_states()
            return
        if not context.get("directory_preview_only") and not snapshot.get("checking"):
            stamps = {item_id: (str(x["path"]), tuple(x["fingerprint"]))
                      for item_id, x in snapshot.get("completed", {}).items()}
            previous = self._completion_baseline or {}
            pending = self._completion_pending
            for item_id, stamp in stamps.items():
                if previous.get(item_id) != stamp:
                    pending[item_id] = stamp
                    self._completion_results.pop(item_id, None)
            for item_id in set(previous) - stamps.keys():
                pending.pop(item_id, None)
                self._completion_results.pop(item_id, None)
            self._completion_baseline = stamps
        self._completion_emit(state="checking" if snapshot.get("checking") else "observed")
        self._completion_try_adopt()

    def _request_audio_states(self, project, item_ids, language=""):
        owner = self._completion_owner()
        context = owner._completion_context or {}
        if (owner._completion_target is self and production_status_scope(context)
                and context.get("project_path") == str(project)
                and (not language or language == context.get("language"))):
            owner._completion_audio_pending.update(item_ids)
            owner._flush_audio_states()

    def _flush_audio_states(self):
        if (not self._completion_audio_pending or self._completion_audio_observed is None
                or self._completion_snapshot.get("checking") or not self._completion_current()
                or any(job["mode"] == "audio_states" and job["watch_id"] == self._completion_watch
                       for job in self._completion_jobs.values())):
            return
        item_ids = self._completion_audio_pending
        self._completion_audio_pending = set()
        observed = self._completion_audio_observed
        self._completion_submit("audio_states", item_ids=item_ids,
                                observations={key: observed[key] for key in item_ids if key in observed})

    def _completion_try_adopt(self):
        selection, context = self._completion_selection or {}, self._completion_context
        if (not context or production_status_scope(context) or not self._completion_current()
                or not self._completion_loaded or not selection):
            return
        if self._completion_snapshot.get("checking"):
            return
        if any(job["mode"] in ("adopt", "adopt_batch") and job["watch_id"] == self._completion_watch
               for job in self._completion_jobs.values()):
            return
        target = self._completion_target
        training = target._completion_training() if context["config"].get("workflow") != "tools" else None
        manager = getattr(training, "task_manager", None)
        has_active = getattr(manager, "has_active", None)
        if (selection["blocked"] or (callable(has_active) and has_active(context["project_path"]))
                or self._coordinator is not None and self._coordinator.has_project_work(context["project_path"])):
            self._completion_emit(state="blocked")
            return
        item_id = selection["item_id"]
        if not item_id:
            self._completion_adopt_unselected("")
            return
        if item_id not in {row["item_id"] for row in self._completion_loaded["rows"]}:
            self._completion_emit(state="error", detail="目录成品对应的稳定条目不存在")
            return
        completed = self._completion_snapshot.get("completed", {}).get(item_id)
        if not completed:
            reason = (self._completion_snapshot.get("incomplete", {}).get(item_id)
                      or self._completion_snapshot.get("unknown", {}).get(item_id))
            if reason:
                self._completion_problems[item_id] = str(reason)
                self._completion_emit(state="unavailable", detail=str(reason))
            self._completion_adopt_unselected(item_id)
            return
        stamp = (str(completed["path"]), tuple(completed["fingerprint"]))
        signature = (item_id, stamp, str(selection["expected_revision"]))
        if self._completion_seen.get(signature):
            self._completion_emit(state="preserved")
        if (signature in self._completion_seen or signature[:2] in self._completion_failed
                or (item_id in self._completion_results and item_id not in self._completion_pending)):
            self._completion_adopt_unselected(item_id)
            return
        self._completion_submit("adopt", selection=copy.deepcopy(selection), completed=copy.deepcopy(completed),
            settings=copy.deepcopy(self._completion_loaded["settings"]), signature=signature)
        self._completion_emit(state="adopting")

    def _completion_adopt_unselected(self, selected_id):
        context = self._completion_context or {}
        if context.get("config", {}).get("workflow") == "tools":
            return  # Scope: native GSV Audio Production only.
        completed = self._completion_snapshot.get("completed", {})
        batch = []
        for item_id, stamp in self._completion_pending.items():
            if item_id == selected_id or (item_id, stamp) in self._completion_failed:
                continue
            if item_id in completed:
                batch.append((item_id, completed[item_id], stamp))
                if len(batch) == 8:
                    break
        if batch:
            self._completion_submit("adopt_batch", batch=copy.deepcopy(batch),
                settings=copy.deepcopy(self._completion_loaded["settings"]))

    def _completed_observation(self, project, item_id, language=""):
        owner = self._completion_owner()
        context = owner._completion_context or {}
        if (not owner._completion_current() or context.get("project_path") != str(Path(project).resolve())
                or language and context.get("language") != language):
            return None
        completed = owner._completion_snapshot.get("completed", {}).get(item_id)
        if completed:
            return directory_observation(completed)

    def _completed_problem(self, project, row, item_id):
        current = row.get("current_audio") or {}
        if not (current.get("metadata") or {}).get("completed_export"):
            return ""
        owner = self._completion_owner()
        context = owner._completion_context or {}
        if (context.get("project_path") == str(Path(project).resolve())
                and context.get("language") == current.get("language", context.get("language"))):
            return owner._completion_problems.get(item_id, "")
        return ""

    def _project_path(self):
        session = self._require_session()
        config = session["config"]
        if str(config.get("category") or "") != "land":
            # 空战/工具项目走各自的记录，不能拿陆战 store 去读它们。
            raise ProjectOpsError("land_category_mismatch",
                                  {"category": str(config.get("category") or "")})
        return Path(session["path"])

    def _require_session(self):
        context = self.context
        if context is None and self.project_ops is not None:
            context = self.project_ops.opened
        if context is not None:
            if not isinstance(context, dict) or not isinstance(context.get("config"), dict):
                raise ProjectOpsError("project_invalid", {"detail": "项目文件上下文无效"})
            config = context["config"]
            if config.get("workflow") == "tools":
                from voicepack_backend.project_paths import read_project_descriptor, project_identity

                try:
                    root = Path(context["path"])
                    if not root.is_absolute():
                        raise ValueError("工具项目路径必须是完整路径")
                    root = root.resolve()
                    descriptor = read_project_descriptor(root)
                    identity = project_identity(root, descriptor)
                    speakers = descriptor.get("speakers")
                    if (descriptor.get("workflow") != "tools" or descriptor.get("category") != "land"
                            or config.get("project_id") != identity or not isinstance(speakers, list)
                            or len(speakers) != 1 or not isinstance(speakers[0], dict)
                            or speakers[0].get("role") != "tool_audio_owner"
                            or not isinstance(speakers[0].get("id"), str) or not speakers[0]["id"]):
                        raise ValueError("工具项目身份或唯一音频归属无效")
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    raise ProjectOpsError("project_invalid", {"detail": str(exc)})
                return {"path": root, "config": descriptor, "speaker_id": speakers[0]["id"]}
        if self.train is None:
            raise ProjectOpsError("session_required", {})
        session = self.train._require_session()
        if context is not None:
            try:
                expected = Path(context["path"])
                actual = Path(session["path"])
                identity = context["config"].get("project_id")
                if (not expected.is_absolute() or not actual.is_absolute()
                        or expected.resolve() != actual.resolve() or not identity
                        or identity != session["config"].get("project_id")):
                    raise ValueError("训练会话与当前打开项目不一致；未采用旧项目上下文")
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise ProjectOpsError("project_invalid", {"detail": str(exc)})
        return session

    def _lyrics_paths(self, project, store):
        """记住的保存位置（已解析到实际路径）+ 默认另存位置。"""
        remembered = ""
        raw = store.get("lyrics_path")
        if raw:
            from voicepack_backend.project_relocation import resolve_project_path

            try:
                remembered = str(resolve_project_path(project, raw))
            except (OSError, ValueError, KeyError):
                remembered = ""
        from voicepack_backend.project_paths import LAND_LYRICS_TEMPLATE, lyrics_directory

        name = str(self._require_session()["config"].get("name") or "陆战项目")
        default_path = lyrics_directory(project, "user") / f"{name}_{LAND_LYRICS_TEMPLATE}"
        return remembered, str(default_path)

    def _load(self, project, *, lyrics_scope=None, groups=None, audio_slots=None, raw=False, family_id=None, config=None):
        from voicepack_backend.land_voicepack import load_land_store, load_land_store_raw
        from voicepack_backend.land_display_groups import display_section, production_groups

        try:
            scope = self._lyrics_scope() if lyrics_scope is None else lyrics_scope
            if config is None:
                config = self._require_session()["config"]
            default = (config.get("lyrics") or {}).get("default_speaker_id") if scope else None
            names = {s["id"]: s["name"] for s in config["speakers"]} if scope else None
            if raw:
                store = load_land_store_raw(project, **scope, default_speaker_id=default, speaker_names=names,
                                            slot_keys=audio_slots, family_id=family_id, audio_metadata_only=True)
            else:
                store = load_land_store(project, **scope, default_speaker_id=default, speaker_names=names,
                                        audio_slots=audio_slots, family_id=family_id)
            if groups is None:
                groups = production_groups(config)
            if len(groups) == 2:
                return store
            rows = {key: row for key, row in store["items"].items() if display_section(row) in groups}
            order = [key for key in store["order"] if key in rows]
            families = [row for row in store["families"] if any(key in rows for key in row["member_ids"])]
            undo = store.get("undo") or []
            if undo and any(change["item_id"] not in rows for change in undo[-1]["items"]):
                undo = []
            return dict(store, items=rows, order=order, families=families, undo=undo, production_groups=groups)
        except (OSError, ValueError, KeyError) as exc:
            # 读不到权威记录不能投影成"0 个槽位"——那会让编辑面看起来是空项目。
            raise ProjectOpsError("land_store_unreadable", {"detail": str(exc)})

    def _lyrics_scope(self):
        session = self._require_session()
        config = session["config"]
        return {"speaker_id": session["speaker_id"], "language": config.get("language") or "zh"}

    def store_ensure(self, payload: dict) -> dict:
        """首次进入陆战编辑面时把随附模板落成项目自己的台词库。

        已初始化项目按工作流升级槽位；首次载入优先采用项目记录的外部台词表。
        这是一个写动作，所以单独成 op、不带在只读的 `store.get` 里。
        """
        project = self._project_path()
        from voicepack_backend.land_voicepack import ensure_land_store, ensure_project_land_lyrics, land_store_template_state

        config = self._require_session()["config"]
        tools = config.get("workflow") == "tools"
        try:
            initialized, upgrade = land_store_template_state(project, tools=tools)
        except (OSError, ValueError, KeyError) as exc:
            raise ProjectOpsError("land_store_unreadable", {"detail": str(exc)})
        if not initialized or upgrade:
            lyrics = config.get("lyrics") or {}
            template = None
            if not tools:
                try:
                    ensure_project_land_lyrics(project, config)
                except (OSError, ValueError, KeyError) as exc:
                    raise ProjectOpsError("land_lyrics_invalid", {"detail": str(exc)})
                return self.store_get(payload)
            if not initialized and lyrics.get("status") == "pending_parse" and lyrics.get("source_path"):
                from voicepack_backend.land_lyrics import parse_land_workbook
                from voicepack_backend.project_relocation import resolve_project_path

                source = resolve_project_path(project, lyrics["source_path"])
                try:
                    template = parse_land_workbook(source, tools=True)
                except (OSError, ValueError, KeyError) as exc:
                    raise ProjectOpsError("land_lyrics_invalid", {"detail": str(exc)})
            try:
                ensure_land_store(project, str(config.get("project_id") or ""), template=template)
            except (OSError, ValueError, KeyError) as exc:
                raise ProjectOpsError("land_write_failed", {"detail": str(exc)})
        return self.store_get(payload)

    def scope_set(self, payload):
        from voicepack_backend.annotations import _lock
        from voicepack_backend.land_display_groups import production_groups
        from voicepack_backend.project_access import project_write_scope
        from voicepack_backend.project_paths import project_descriptor_path, project_identity, read_project_descriptor
        from voicepack_backend.storage import write_json

        session = self._require_session()
        project = Path(session["path"])
        try:
            groups = list(production_groups({"land_production_groups": payload.get("groups")}))
        except (TypeError, ValueError) as exc:
            raise ProjectOpsError("bad_params", {"field": "groups"}) from exc
        descriptor = project_descriptor_path(project, must_exist=True)
        with project_write_scope(project), _lock(descriptor):
            config = read_project_descriptor(project)
            if (config.get("category") != "land"
                    or project_identity(project, config) != session["config"]["project_id"]):
                raise ProjectOpsError("session_required", {})
            if config.get("land_production_groups") != groups:
                config["land_production_groups"] = groups
                write_json(descriptor, config)
            session["config"]["land_production_groups"] = groups
            opened = self.project_ops.opened if self.project_ops is not None else None
            if opened and Path(opened["path"]) == project:
                opened["config"]["land_production_groups"] = groups
        self._lyrics_preview_context = None
        if self._completion_target is self:
            watched = self._completion_context["config"]
            if self._completion_current() and list(production_groups(watched)) == groups:
                # First confirmation can persist the implicit default without changing its slots.
                watched["land_production_groups"] = groups
            else:
                self._completion_stop()
        return {"land_production_groups": groups, "land_scope_confirmed": True}

    def store_get(self, payload: dict) -> dict:
        project = self._project_path()
        lyrics_scope = self._lyrics_scope()
        store = self._load(project, lyrics_scope=lyrics_scope, raw=True)
        group_id = str(payload.get("group_id") or "")
        query = str(payload.get("query") or "").strip().lower()
        try:
            limit = int(payload.get("limit", LAND_ROW_LIMIT))
        except (TypeError, ValueError):
            raise ProjectOpsError("bad_params", {"field": "limit"})
        try:
            offset = int(payload.get("offset", 0))
        except (TypeError, ValueError):
            raise ProjectOpsError("bad_params", {"field": "offset"})
        if not 1 <= limit <= LAND_ROW_MAX:
            raise ProjectOpsError("bad_params", {"field": "limit"})
        if offset < 0:
            raise ProjectOpsError("bad_params", {"field": "offset"})

        order = list(store["order"])
        category = payload.get("display_category", "")
        if category != "":
            order = _display_category_ids(store, category)
        if group_id:
            order = [key for key in order
                     if str(store["items"][key].get("group_id") or "") == group_id]
        if query:
            def hit(key):
                row = store["items"][key]
                return (query in str(row.get("text") or "").lower()
                        or query in str(row.get("filename") or "").lower()
                        or query in str(row.get("description") or "").lower())
            order = [key for key in order if hit(key)]

        window = order[offset:offset + limit]
        lyrics_path, lyrics_default = self._lyrics_paths(project, store)
        statuses = (self._completion_audio_states if self._completion_target is self
                    and self._completion_current() else {})
        return {
            "revision": _int(store.get("revision")),
            **({"note_speaker_id": lyrics_scope["speaker_id"],
                "land_production_groups": self._require_session()["config"].get(
                    "land_production_groups", ["crew", "radio"]),
                "land_scope_confirmed": "land_production_groups" in self._require_session()["config"]}
               if lyrics_scope else {}),
            "initialized": bool(store.get("initialized")),
            "template_id": str((store.get("template") or {}).get("template_id") or ""),
            "template_version": (store.get("template") or {}).get("version"),
            "groups": _group_projection(store),
            "display_groups": _display_group_projection(store),
            "families": _families_projection(project, store),
            "counts": _counts(store),
            "undo_available": bool(store.get("undo")),
            "lyrics_path": lyrics_path,
            "lyrics_default_path": lyrics_default,
            "offset": offset,
            "returned": len(window),
            "matched": len(order),
            "truncated": offset + len(window) < len(order),
            "items": [dict(_row_projection(key, store["items"][key]), **statuses.get(key, {})) for key in window],
        }

    def text_set(self, payload: dict, *, reply=None):
        session = self._require_session()
        if session["config"].get("category") != "land":
            raise ProjectOpsError("land_category_mismatch", {"category": session["config"].get("category")})
        project = Path(session["path"])
        item_id = str(payload.get("item_id") or "")
        text = payload.get("text")
        expected = payload.get("expected_revision")
        if not isinstance(text, str):
            raise ProjectOpsError("bad_params", {"field": "text"})
        if len(text) > LAND_TEXT_MAX:
            raise ProjectOpsError("bad_params", {"field": "text"})
        if type(expected) is not int:
            raise ProjectOpsError("bad_params", {"field": "expected_revision"})

        from voicepack_backend.land_voicepack import LandTextConflict, update_land_text

        # Freeze the session on the dispatch thread. The worker never resolves
        # the current UI selection and never returns a whole project snapshot.
        project_id = session["config"].get("project_id")
        speaker = session["speaker_id"]
        language = session["config"].get("language") or "zh"
        if (payload.get("project_id", project_id) != project_id
                or payload.get("speaker_id", speaker) != speaker or payload.get("language", language) != language):
            raise ProjectOpsError("project_invalid", {"detail": "当前项目、说话人或台词语种已改变"})
        baseline = None
        if "expected_source_speaker_id" in payload or "expected_text" in payload:
            baseline = (payload.get("expected_text_revision"), payload.get("expected_text"),
                        payload.get("expected_source_speaker_id"))
            if type(baseline[0]) is not int or not all(isinstance(v, str) for v in baseline[1:]):
                raise ProjectOpsError("bad_params", {"field": "expected_text"})

        def work():
            try:
                updated = update_land_text(project, item_id, text, expected, speaker_id=speaker,
                    language=language, project_id=project_id, row_only=True, baseline=baseline)
            except LandTextConflict as exc:
                raise ProjectOpsError("land_revision_stale", {"current": exc.revision,
                    "item": _row_projection(item_id, exc.row)}) from exc
            except ValueError as exc:
                raise ProjectOpsError("land_write_rejected", {"detail": str(exc)}) from exc
            except (OSError, KeyError) as exc:
                if isinstance(exc, KeyError) and exc.args == (item_id,):
                    raise ProjectOpsError("land_item_unknown", {"item_id": item_id}) from exc
                raise ProjectOpsError("land_write_failed", {"detail": str(exc)}) from exc
            return {"revision": updated["revision"], "item": _row_projection(item_id, updated["items"][item_id])}

        if reply is None:
            return work()
        self._queue_audio_io(work, lambda result: result, reply, "land_write_failed")

    # ---- 台词表往返（第二批）：预览 / 采用 / 保存 ---------------------------------
    #
    # 三步都带"用户在界面上看到的那个文件 SHA"：预览把它交给界面，采用与保存把它
    # 交回来。中途文件被替换 → `land_lyrics_stale`，不会静默采用另一份内容。

    def _initialized_store(self, project, **scope):
        store = self._load(project, **scope)
        if not store.get("initialized"):
            # 没有载入过模板的项目保存台词表只会得到一张空表，不能当成功。
            raise ProjectOpsError("land_not_initialized", {})
        return store

    def lyrics_presets(self, payload: dict) -> dict:
        self._project_path()
        return self.presets.list("land")

    def lyrics_selection(self, payload, action):
        from xml.etree.ElementTree import ParseError
        from zipfile import BadZipFile
        from voicepack_backend import audio_state, land_lyrics, land_voicepack
        from voicepack_backend.land_display_groups import production_groups
        from voicepack_backend.project_access import project_write_scope
        from voicepack_backend.project_paths import project_record

        project = self._project_path()
        config = self._require_session()["config"]
        identity = config["project_id"]
        if payload.get("project_id") != identity:
            raise ProjectOpsError("project_invalid", {"detail": "台词表选择与当前项目不一致"})
        scope = [identity, "land", config.get("language", "zh")]
        lyrics_scope = self._lyrics_scope()
        speaker = lyrics_scope.get("speaker_id")
        if speaker:
            scope.append(speaker)
        selection = {}
        try:
            if action == "list":
                return self.presets.selection_list(scope)
            store = self._initialized_store(project)
            identifier = payload.get("id")
            if action == "enter":
                selection = self.presets.selection_status(scope)
                identifier = selection["remembered_id"]
                if not identifier:
                    return {"applied": False, **selection}
            if action == "restore":
                parsed = land_lyrics.load_default_land_template(tools=config.get("workflow") == "tools")
                identifier = ""
            else:
                path = self.presets.selection_path(identifier, "land")
                parsed = land_lyrics.parse_land_import(path, groups=production_groups(config),
                                                       tools=config.get("workflow") == "tools")
            owners = land_voicepack.resolve_land_item_speakers(parsed, config) if lyrics_scope else None
            if action == "preview":
                if lyrics_scope:
                    self._lyrics_preview_context = (project, lyrics_scope, path, parsed["source_sha256"], store["revision"])
                omitted = set(parsed.get("omitted_item_ids", ()))
                included = [row for row in parsed["items"] if row["item_id"] in store["items"]]
                return {"id": identifier, "name": path.stem, "count": len(included),
                        "revision": store["revision"],
                        "rows": [{"key": row["item_id"], "filename": row["filename"],
                                  "text": store["items"][row["item_id"]]["text"]
                                  if row["item_id"] in omitted else row["text"]}
                                 for row in included]}
            remember = True if action == "enter" else False if action == "restore" else payload.get("remember")
            expected = payload.get("expected_revision")
            if type(remember) is not bool or type(expected) is not int:
                raise ProjectOpsError("bad_params", {"field": "remember/expected_revision"})
            if action == "open" and lyrics_scope and self._lyrics_preview_context != (
                    project, lyrics_scope, path, parsed["source_sha256"], expected):
                raise ProjectOpsError("land_lyrics_stale", {"detail": "台词表或其所属说话人已改变，请重新预览"})
            path_to_restore = (land_voicepack.land_lyrics_path(project) if audio_state.enabled(project)
                               else project_record(project, land_voicepack.STORE_NAME))
            with project_write_scope(project), land_voicepack.source_guard(project), audio_state.transaction(project):
                current = self._initialized_store(project)
                if current["revision"] != expected:
                    raise ProjectOpsError("land_revision_stale", {"revision": current["revision"]})
                updated, selection = self.presets.apply_selection(scope, identifier, remember,
                    path_to_restore,
                    lambda: land_voicepack.adopt_land_texts(project, parsed, expected, **lyrics_scope, item_speakers=owners,
                                                           keep_existing_sources=action != "restore"))
            return {"revision": updated["revision"], "changed": len(updated["text_import_summary"]["changed"]),
                    **selection, "applied": True}
        except (OSError, ValueError, KeyError, BadZipFile, ParseError, ProjectOpsError) as exc:
            if action == "enter":
                return {"applied": False, "warning_code": "lyrics_default_unavailable", "detail": str(exc), **selection}
            if isinstance(exc, ProjectOpsError):
                raise
            raise ProjectOpsError("land_lyrics_invalid", {"detail": str(exc)}) from exc

    def _lyrics_input(self, payload):
        if "preset_name" in payload:
            return self.presets.path(payload, "land")
        return self.presets.check_read_path(_workbook_path(payload), "land")

    def lyrics_preview(self, payload: dict) -> dict:
        project = self._project_path()
        store = self._initialized_store(project, lyrics_scope={})
        path = self._lyrics_input(payload)
        if not path.is_file():
            raise ProjectOpsError("land_lyrics_missing", {"path": str(path)})

        from voicepack_backend.land_lyrics import parse_land_import
        from voicepack_backend.land_display_groups import production_groups
        from voicepack_backend.land_voicepack import land_source_speaker, land_text_for, resolve_land_item_speakers

        scope = self._lyrics_scope()
        try:
            config = self._require_session()["config"]
            parsed = parse_land_import(path, groups=production_groups(config), tools=config.get("workflow") == "tools")
            owners = resolve_land_item_speakers(parsed, config)
        except (OSError, ValueError, KeyError) as exc:
            raise ProjectOpsError("land_lyrics_invalid", {"detail": str(exc)})

        incoming = {row["item_id"]: row for row in parsed["items"]}
        omitted = set(parsed.get("omitted_item_ids", ()))
        notes = parsed.get("notes", {})
        written = notes_written = speakers_bound = 0
        invalid = {error["item_id"] for error in parsed.get("speaker_errors", ())}
        default = (self._require_session()["config"].get("lyrics") or {}).get("default_speaker_id")
        changes = []
        for key in store["order"]:
            if key in invalid:
                continue
            row = store["items"][key]
            owner = (owners or {}).get(key, scope.get("speaker_id"))
            language = scope.get("language")
            if scope and owners is None:
                owner = land_source_speaker(row, language, default) or owner
            existing = land_text_for(row, owner, language)["text"] if scope else row["text"]
            text = existing if key in omitted else incoming[key]["text"]
            text_changed = text != existing
            note_changed = key in notes and notes[key] != row.get("speaker_notes", {}).get(owner, {}).get(language, "")
            binding_changed = key in (owners or {}) and row.get("speaker_bindings", {}).get(language) != owner
            if not (text_changed or note_changed or binding_changed):
                continue
            written += int(text_changed)
            notes_written += int(note_changed)
            speakers_bound += int(binding_changed)
            changes.append({"item_id": key,
                            "group_id": str(row.get("group_id") or ""),
                            "filename": str(row.get("filename") or ""),
                            "text": text})
        if scope:
            self._lyrics_preview_context = (project, scope, path, parsed["source_sha256"], store["revision"])
        return {
            "revision": _int(store.get("revision")),
            "path_sha256": str(parsed.get("source_sha256") or ""),
            "speaker_errors": parsed.get("speaker_errors", []),
            "changed": len(changes),
            "import_counts": {**parsed.get("import_counts", {}), "written": written,
                              **({"notes_written": notes_written, "speakers_bound": speakers_bound} if scope else {})},
            "unchanged": len(store["order"]) - len(changes),
            "truncated": len(changes) > LAND_CHANGE_LIMIT,
            "items": changes[:LAND_CHANGE_LIMIT],
        }

    def lyrics_adopt(self, payload: dict) -> dict:
        project = self._project_path()
        path = self._lyrics_input(payload)
        expected = payload.get("expected_revision")
        digest = payload.get("expected_sha256")
        if type(expected) is not int:
            raise ProjectOpsError("bad_params", {"field": "expected_revision"})
        if not isinstance(digest, str) or not digest:
            # 没有预览时的 SHA 就不能证明"采用的就是看到的这份表"。
            raise ProjectOpsError("bad_params", {"field": "expected_sha256"})
        if not path.is_file():
            raise ProjectOpsError("land_lyrics_missing", {"path": str(path)})

        scope = self._lyrics_scope()
        if scope and self._lyrics_preview_context != (project, scope, path, digest, expected):
            raise ProjectOpsError("land_lyrics_stale", {"detail": "项目、说话人或语种已切换，请重新预览台词表"})
        store = self._initialized_store(project)
        if expected != _int(store.get("revision")):
            raise ProjectOpsError("land_revision_stale", {"current": _int(store.get("revision"))})

        from voicepack_backend.land_lyrics import parse_land_import
        from voicepack_backend.land_display_groups import production_groups

        try:
            config = self._require_session()["config"]
            parsed = parse_land_import(path, expected_sha256=digest, groups=production_groups(config),
                                       tools=config.get("workflow") == "tools")
        except (OSError, ValueError, KeyError) as exc:
            raise ProjectOpsError("land_lyrics_stale", {"detail": str(exc)})

        from voicepack_backend.land_voicepack import adopt_land_texts, resolve_land_item_speakers

        try:
            owners = resolve_land_item_speakers(parsed, config)
            updated = adopt_land_texts(project, parsed, expected, **scope, item_speakers=owners, keep_existing_sources=True)
        except ValueError as exc:
            # 锁内 CAS 输了（并发写）与"表结构不属于本项目"是两种失败，按当前
            # revision 分界给码，不嗅探异常文案。
            current = _int(self._load(project).get("revision"))
            if current != expected:
                raise ProjectOpsError("land_revision_stale", {"current": current})
            raise ProjectOpsError("land_lyrics_invalid", {"detail": str(exc)})
        except OSError as exc:
            raise ProjectOpsError("land_write_failed", {"detail": str(exc)})

        summary = updated.get("text_import_summary") or {}
        changed = list(summary.get("changed") or [])
        return {"revision": _int(updated.get("revision")),
                "changed": len(changed),
                "import_counts": summary["import_counts"],
                "speaker_errors": summary.get("speaker_errors", []),
                "unchanged": _int(summary.get("unchanged")),
                "item_ids": changed[:LAND_CHANGE_LIMIT]}

    def lyrics_export(self, payload: dict) -> dict:
        project = self._project_path()
        # Saving a workbook preserves its complete template and the other group's existing text.
        config = self._require_session()["config"]
        store = self._initialized_store(project, groups=("crew", "radio"), lyrics_scope={})
        preset = "preset_name" in payload
        path = self.presets.create_path(payload, "land") if preset else _workbook_path(payload)
        overwrite = payload.get("overwrite") is True
        digest = payload.get("expected_sha256")
        if digest is not None and not isinstance(digest, str):
            raise ProjectOpsError("bad_params", {"field": "expected_sha256"})

        from voicepack_backend.land_lyrics import SOURCE_SHA256, land_template_from_store, write_land_workbook
        from voicepack_backend.storage import file_hash

        exists = path.is_file()
        current_sha = file_hash(path) if exists else None
        if preset and exists:
            raise ProjectOpsError("lyrics_preset_exists", {})
        if exists and not overwrite:
            # 不是错误：界面据 sha 出确认，再带 overwrite + 同一 sha 回来。
            return {"exists": True, "path": str(path), "path_sha256": current_sha,
                    "revision": _int(store.get("revision"))}
        if current_sha == SOURCE_SHA256:
            raise ProjectOpsError("land_lyrics_protected", {"path": str(path)})
        if exists and digest != current_sha:
            raise ProjectOpsError("land_lyrics_stale", {})

        try:
            value = land_template_from_store(store, project_config=config)
        except (ValueError, OSError) as exc:
            raise ProjectOpsError("land_lyrics_write_failed", {"detail": str(exc)})

        from voicepack_backend.project_access import project_write_scope

        try:
            with project_write_scope(project):
                if preset:
                    current = _int(self._initialized_store(project).get("revision"))
                    if current != _int(store.get("revision")) or payload.get("expected_revision", current) != current:
                        raise ProjectOpsError("land_revision_stale", {"current": current})
                result = write_land_workbook(
                    path, value, overwrite=exists and not preset,
                    expected_existing_sha256=current_sha if exists and not preset else None)
        except ValueError as exc:
            raise ProjectOpsError("land_lyrics_write_failed", {"detail": str(exc)})
        except FileExistsError as exc:
            if preset:
                raise ProjectOpsError("lyrics_preset_exists", {}) from exc
            raise ProjectOpsError("land_lyrics_write_failed", {"detail": str(exc)}) from exc
        except OSError as exc:
            raise ProjectOpsError("land_lyrics_write_failed", {"detail": str(exc)})

        if preset:
            return {"exists": False, "path": str(result["path"]), "sha256": str(result.get("sha256") or ""),
                    "backup_path": str(result.get("backup_path") or ""), "revision": _int(store.get("revision")),
                    "registered": True, "detail": ""}

        # 保存位置登记失败不影响"文件已写出"这个事实：如实回 registered=false。
        from voicepack_backend.land_voicepack import remember_land_lyrics_path

        try:
            remembered = remember_land_lyrics_path(project, result["path"], _int(store.get("revision")))
            revision = _int(remembered.get("revision"))
            registered = True
            detail = ""
        except (ValueError, OSError) as exc:
            revision = _int(store.get("revision"))
            registered = False
            detail = str(exc)
        return {"exists": False, "path": str(result["path"]), "sha256": str(result.get("sha256") or ""),
                "backup_path": str(result.get("backup_path") or ""), "revision": revision,
                "registered": registered, "detail": detail}

    # ---- 逐槽音频（第三批）：读 / 导入 / 静音 / 撤销 -------------------------------
    #
    # 导入与静音只登记来源；响度处理与音轨基底由 AudioExportCoordinator 异步完成，
    # 完成后经 `land.audio.changed` 回推。读 op 给播放路径与波形峰；撤销只回退当前
    # 指针并重新绑定已有基底，绝不重跑 DSP。

    def _session_speaker(self):
        session = self._require_session()
        speaker = str(session.get("speaker_id") or "")
        if not speaker:
            raise ProjectOpsError("speaker_unknown", {"speaker_id": ""})
        return speaker

    def _target_language(self):
        language = str(self._require_session()["config"].get("language") or "zh")
        return {"zh": "all_zh", "jp": "all_ja", "ja": "all_ja", "en": "en"}.get(language, language)

    def _audio_settings(self, project, *, for_delivery=False):
        from voicepack_backend.export_settings import ExportSettingsError, ExportSettingsStore

        try:
            settings, _revision = ExportSettingsStore(project).load()
        except (ExportSettingsError, OSError, ValueError) as exc:
            raise ProjectOpsError("land_audio_settings_invalid", {"detail": str(exc)})
        return settings

    @staticmethod
    def _audio_item(row):
        from voicepack_backend.land_voicepack import land_audio_item
        return land_audio_item(row)

    @staticmethod
    def _export_directories(project, settings, rows, config, store):
        from voicepack_backend.export_settings import land_export_directories
        return land_export_directories(project, settings, rows, store=store)

    @staticmethod
    def _accept_preparation_item(item):
        return item.get("scope") == "land"

    @staticmethod
    def _event_context(project, item):
        return {"lyrics_language": str(item.get("lyrics_language") or ""),
                "project_path": str(Path(project).resolve()),
                "project_id": str(item.get("project_id") or ""),
                "language": str(item.get("language") or ""),
                "speaker_id": str(item.get("speaker_id") or "")}

    def _can_cancel_export(self, job):
        return True

    def _coordinator_instance(self):
        if self._coordinator is None:
            from voicepack_backend.audio_processing_coordinator import AudioExportCoordinator

            self._coordinator = AudioExportCoordinator(None)
            self._coordinator.preparation_changed.connect(self._preparation_changed)
            self._coordinator.signals.progress.connect(self._export_progress)
            self._coordinator.signals.finished.connect(self._export_finished)
        return self._coordinator

    def _adoption_instance(self):
        if self._adoption is None:
            from voicepack_service.land_adoption import LandAdoption

            self._adoption = LandAdoption(self.train.task_manager)
            self._adoption.adopted.connect(self._generated_adopted)
        return self._adoption

    def _generated_store(self, project, request):
        items = request.get("parameters", {}).get("land_context", {}).get("items", ())
        return self._load(project, audio_slots=tuple(item["item_id"] for item in items))

    def _generated_adopted(self, task_id, store, error):
        from voicepack_backend import audio_state
        summary = (store or {}).get("apply_summary") or {}
        preparations, preparation_errors = [], []
        manager = getattr(self._adoption, "manager", None)
        record = manager.get(task_id) if manager is not None else None
        request = record.request.to_dict(task_id) if record is not None else {}
        if not error and summary.get("adopted"):
            # 采用回调可能晚于切项目；永远使用该任务的冻结来源和设置，
            # 不读取当前页面的模型会话、处理参数，也不把后处理失败改成生成失败。
            settings = request.get("postprocess_settings")
            if not settings:
                # 兼容旧服务确已冻结、但放在 parameters 中的历史请求。
                settings = (request.get("parameters") or {}).get("postprocess_settings")
            try:
                if not isinstance(settings, dict) or not settings:
                    raise ValueError("生成来源已登记，但任务缺少冻结的声音处理设置；未按当前设置重新处理")
                project = Path(request["project_path"])
                latest = self._generated_store(project, request)
                if latest.get("project_id") != request.get("project_id"):
                    raise ValueError("生成采用与声音处理的项目身份不一致")
                for item_id in summary["adopted"]:
                    row = latest.get("items", {}).get(item_id) or {}
                    candidate = row.get("pending_generated_audio")
                    item = self._audio_item(dict(row, current_audio=candidate) if candidate else row)
                    if (not item or item.get("task_id") != task_id
                            or item.get("speaker_id") != request.get("speaker_id")
                            or item.get("project_id") != request.get("project_id")):
                        continue  # 新修订已替换当前来源：旧回调不处理新条目。
                    if (self.settings_store is not None and record is not None
                            and str(getattr(record.status, "value", record.status)) == "succeeded"):
                        audio = next((row for row in (record.result_data or {}).get("audios", [])
                                      if row.get("item_id") == item_id), {})
                        actual_seed = (audio.get("parameters") or {}).get("seed")
                        if actual_seed is not None:
                            self._production_seeds[(task_id, item_id)] = actual_seed
                    try:
                        job = self._start_prepare(project, item, copy.deepcopy(settings))
                        preparations.append({"item_id": item_id, "job_id": job,
                                             "state": "preparing" if job else "pending"})
                        if not job:
                            self._production_seeds.pop((task_id, item_id), None)
                        if not job and item.get("replace_current_only"):
                            from voicepack_backend.audio_tracks import finish_generated_candidate
                            finish_generated_candidate(project, item, commit=False)
                    except (OSError, ValueError, ProjectOpsError) as exc:
                        self._production_seeds.pop((task_id, item_id), None)
                        if item.get("replace_current_only"):
                            from voicepack_backend.audio_tracks import finish_generated_candidate
                            finish_generated_candidate(project, item, commit=False)
                        preparation_errors.append({"item_id": item_id, "detail": str(exc)})
            except (OSError, ValueError, KeyError, TypeError, ProjectOpsError) as exc:
                preparation_errors.append({"detail": str(exc)})
        parameters = request.get("parameters") or {}
        context = parameters.get("air_context") or parameters.get("land_context") or {}
        event_context = self._event_context(request["project_path"], {
            "project_id": request.get("project_id"), "speaker_id": request.get("speaker_id"),
            "language": context.get("language")}) if request.get("project_path") else {}
        self._emit("land.generated", {
            "task_id": str(task_id),
            "detail": str(error or ""),
            "adopted": list(summary.get("adopted") or []),
            "conflicts": list(summary.get("conflicts") or []),
            "failed": list(summary.get("failed") or []),
            "preparations": preparations,
            "preparation_errors": preparation_errors,
            "targeted_land_update": bool(parameters.get("land_context") and request.get("project_path")
                                         and audio_state.enabled(request["project_path"])),
            "loudness_enabled": bool((request.get("postprocess_settings") or {}).get("loudness_enabled", True)),
            **event_context,
        })

    def audio_generate(self, payload: dict, *, batch=None) -> dict:
        project = self._project_path()
        if self._require_session()["config"].get("workflow") == "tools":
            raise ProjectOpsError("bad_params", {"field": "workflow"})
        item_id = str(payload.get("item_id") or "")
        expected = payload.get("expected_revision")
        confirm = payload.get("confirm_replace") is True
        if not item_id:
            raise ProjectOpsError("bad_params", {"field": "item_id"})
        if type(expected) is not int:
            raise ProjectOpsError("bad_params", {"field": "expected_revision"})

        store = self._initialized_store(project, audio_slots=(item_id,))
        row = self._row_or_fail(store, item_id)
        if batch is not None and "expected_text_revision" in payload:
            if (payload["expected_text_revision"] != row["text_revision"]
                    or payload.get("expected_text") != row["text"]
                    or payload.get("expected_source_speaker_id") != (row.get("source_speaker_id") or "")
                    or payload.get("expected_audio_id") != (row.get("current_audio") or {}).get("audio_id", "")):
                raise ProjectOpsError("land_revision_stale", {"current": _int(store.get("revision"))})
        elif expected != _int(store.get("revision")):
            raise ProjectOpsError("land_revision_stale", {"current": _int(store.get("revision"))})
        if batch is None and row.get("current_audio") and not confirm:
            # 覆盖前必须显式确认：旧音频会留在历史里，但用户得知道换掉了什么。
            raise ProjectOpsError("land_audio_replace_requires_confirm", {"item_id": item_id})

        from voicepack_backend.land_voicepack import freeze_land_item

        frozen = freeze_land_item(store, item_id, overwrite=True)
        if not frozen:
            raise ProjectOpsError("land_text_empty", {"item_id": item_id})
        frozen["lyrics_language"] = self._lyrics_scope()["language"]
        if row.get("source_speaker_id"):
            frozen["source_speaker_id"] = row["source_speaker_id"]
        frozen["replace_current_only"] = True
        prior = {}
        if row.get("current_audio"):
            from voicepack_backend.audio_tracks import get_locked_track_record
            prior = get_locked_track_record(project, self._audio_item(row)) or {}
            frozen["prior_track"] = [prior.get("base_id", ""), prior.get("edit_revision", 0)]
            frozen["prior_gain_db"] = prior.get("gain_db", 0)
        if self.flow is None:
            raise ProjectOpsError("service_not_ready", {})
        settings = self._audio_settings(project)
        if batch is not None:
            request = self.flow._slot_request([frozen], "land_context", postprocess_settings=settings,
                                              synthesis=payload.get("synthesis"))
            return batch.start(self, "land", payload, request, row, prior)
        task_id = self.flow.land_submit([frozen], postprocess_settings=settings,
                                        synthesis=payload.get("synthesis"))
        self._adoption_instance()
        return {"task_id": task_id, "revision": _int(store.get("revision"))}

    # ---- 正式导出：按槽位取当前音轨和导出目录 ------------------------------

    def _export_item_ids(self, store, payload, category):
        """Resolve an explicit scope against the whole authority, not its page."""
        has_ids, has_category = "item_ids" in payload, "display_category" in payload
        if has_ids and has_category:
            raise ProjectOpsError("bad_params", {"field": "item_ids/display_category"})
        if has_category:
            # Air shares publication mechanics, not land's display categories.
            if category != "land":
                raise ProjectOpsError("bad_params", {"field": "display_category"})
            return _display_category_ids(store, payload["display_category"])
        if not has_ids:
            return None  # Historical all-items behavior, only when scope absent.
        values = payload["item_ids"]
        if (not isinstance(values, list) or any(not isinstance(value, str) or not value for value in values)
                or len(values) != len(set(values))):
            raise ProjectOpsError("bad_params", {"field": "item_ids"})
        known = set(store["order"])
        for value in values:
            if value not in known:
                raise ProjectOpsError("land_item_unknown", {"item_id": value})
        wanted = set(values)
        return [key for key in store["order"] if key in wanted]

    def _export_plan(self, project, store, item_ids, *, direct_track_export, config):
        from voicepack_backend.audio_export import item_export_key
        from voicepack_backend.audio_tracks import read_raw_track_records, read_selected_tracks, track_record_is_current

        wanted = None if item_ids is None else set(item_ids)
        rows, blocked = [], []
        for key in store["order"]:
            row = store["items"][key]
            if wanted is not None and key not in wanted:
                continue
            filename = str(row.get("filename") or "")
            if not row.get("current_audio"):
                if wanted is not None:
                    blocked.append({"item_id": key, "filename": filename, "reason": "no_audio"})
                continue
            if not direct_track_export and row.get("status") == "stale":
                blocked.append({"item_id": key, "filename": filename, "reason": "text_changed"})
                continue
            rows.append(row)
        if not rows:
            return None, [], blocked

        settings = self._audio_settings(project, for_delivery=True)
        try:
            routes = self._export_directories(project, settings, rows, config, store)
        except (ValueError, OSError) as exc:
            raise ProjectOpsError("land_export_failed", {"detail": str(exc)})
        try:
            audio_items = {row["item_id"]: self._audio_item(row) for row in rows}
            reader = read_raw_track_records if direct_track_export else read_selected_tracks
            tracks = reader(project, (item_export_key(item) for item in audio_items.values()))
        except (OSError, ValueError, KeyError) as exc:
            raise ProjectOpsError("land_export_failed", {"detail": str(exc)}) from exc

        items = []
        for row in rows:
            filename = str(row.get("filename") or "")
            item = audio_items[row["item_id"]]
            track = tracks.get(item_export_key(item))
            if not track_record_is_current(track, item, verify_file=not direct_track_export):
                blocked.append({"item_id": row["item_id"], "filename": filename, "reason": "no_track"})
                continue
            destination = routes.get(row["item_id"])
            if not destination:
                blocked.append({"item_id": row["item_id"], "filename": filename, "reason": "no_route"})
                continue
            target = Path(destination) / filename
            try:
                observed = target.stat()
            except FileNotFoundError:
                observed = None
            except OSError as exc:
                raise ProjectOpsError("land_export_failed", {"detail": str(exc)}) from exc
            items.append({"item_id": row["item_id"], "filename": filename,
                          "destination": str(destination), "target": str(target),
                          "exists": observed is not None, "target_stat": observed, "item": item, "track": track})
        return settings, items, blocked

    def _export_store_reader(self, project):
        from voicepack_backend.land_display_groups import production_groups
        groups = production_groups(self._require_session()["config"])
        lyrics_scope = self._lyrics_scope()
        return lambda: self._initialized_store(project, groups=groups, lyrics_scope=lyrics_scope, raw=True)

    @staticmethod
    def _resolve_export_items(project, items):
        # The conflict preview needs identities only. Project paths are materialized
        # from the same snapshot, only for files actually going to publication.
        from voicepack_backend.audio_tracks import selected_track_view
        from voicepack_backend.project_relocation import audio_item_view, project_path_context

        tracks = selected_track_view(project, {row["item_id"]: row["track"] for row in items})
        context = project_path_context(project)
        for row in items:
            row["track"] = tracks[row["item_id"]]
            if row["item"].get("scope") == "land":
                row["item"] = audio_item_view(project, row["item"], _context=context)
        context.verify_unchanged()

    def export_preview(self, payload, reply=None):
        return self._export_request(payload, reply, preview=True)

    def export_start(self, payload, reply=None):
        return self._export_request(payload, reply, preview=False)

    def _export_request(self, payload, reply, *, preview):
        with self._edit_context(payload):
            project = self._project_path()
            config = copy.deepcopy(self._require_session()["config"])
            speaker = self._session_speaker()
            read_store = self._export_store_reader(project)
            protected = []
            if not preview and self.flow is not None:
                try:
                    protected = [str(Path(p).resolve()) for p in self.flow.reference_paths()]
                except (ValueError, OSError):
                    pass
        overwrite = payload.get("overwrite") is True
        skip_existing = payload.get("skip_existing") is True
        if overwrite and skip_existing:
            raise ProjectOpsError("bad_params", {"field": "overwrite/skip_existing"})

        def prepare():
            store = read_store()
            if store.get("project_id") != config["project_id"]:
                raise ProjectOpsError("project_invalid", {"detail": "项目身份已更换"})
            selected = self._export_item_ids(store, payload, config["category"])
            settings, items, blocked = self._export_plan(project, store, selected,
                direct_track_export=True, config=config)
            if overwrite and "target_token" in payload and payload["target_token"] != self._target_token(items):
                raise ProjectOpsError("land_export_failed", {"detail": "导出目标在确认期间已变化，请重新导出并核对同名文件。"})
            if preview:
                result, groups = self._export_summary(items, blocked), None
            else:
                result, groups = self._prepare_export_groups(settings, items, blocked, overwrite, skip_existing)
            if result["conflicts"]:
                result["target_token"] = self._target_token(items)
            if groups:
                from voicepack_service.track_delivery_preparation import await_current
                selected_items = [row for _, group, _ in groups[0] for row in group]
                self._resolve_export_items(project, selected_items)
                await_current(project, selected_items, settings)
            return result, groups

        def dispatch(outcome):
            result, prepared = outcome
            scope = self._event_context(project, {"project_id": config["project_id"], "speaker_id": speaker,
                "language": config.get("language", "")})
            if prepared is not None:
                with self._edit_context(payload):
                    if (self._project_path() != project or self._require_session()["config"]["project_id"] !=
                            config["project_id"] or self._session_speaker() != speaker):
                        raise ProjectOpsError("project_invalid", {"detail": "准备导出时项目或说话人已更换"})
                    jobs = self._start_export_groups(project, scope, True, overwrite, protected, prepared,
                                                     skipped=result["skipped"])
                result.update(started=bool(jobs), jobs=jobs, run_id=jobs[0]["run_id"] if jobs else "")
            return dict(result, **scope) if config["category"] == "air" else result

        if reply is None:
            return dispatch(prepare())
        self._queue_audio_io(prepare, dispatch, reply, "land_export_failed")

    @staticmethod
    def _target_token(items):
        # Cover the open confirmation dialog with the plan's stat results. Only
        # confirmed overwrites need the full content hashes used at publication.
        from voicepack_backend.product_context import file_identity
        from voicepack_backend.storage import object_hash
        return object_hash([(row["item_id"], row["target"], file_identity(row["target_stat"]))
                            for row in items if row["exists"]])

    @staticmethod
    def _export_summary(items, blocked):
        groups = {}
        for entry in items:
            groups.setdefault(entry["destination"], []).append(entry)
        group_rows = [{"destination": destination, "count": len(group),
                       "conflicts": sum(1 for entry in group if entry["exists"])}
                      for destination, group in groups.items()]
        return {"ready": len(items), "conflicts": sum(row["conflicts"] for row in group_rows),
                "groups": group_rows,
                "blocked": blocked[:50], "blocked_count": len(blocked)}

    @staticmethod
    def _prepare_export_groups(settings, items, blocked, overwrite, skip_existing=False):
        result = {"started": False, "jobs": [], "ready": len(items), "conflicts": 0,
                  "added": 0, "overwritten": 0, "skipped": 0, "failures": 0,
                  "blocked": blocked[:50], "blocked_count": len(blocked)}
        if not items:
            return result, None

        from stat import S_ISREG
        from voicepack_backend.audio_io import file_hash

        groups = {}
        for entry in items:
            groups.setdefault(entry["destination"], []).append(entry)
        prepared, conflicts = [], []
        for destination, group in groups.items():
            expected, names, selected = {}, [], []
            for entry in group:
                target = Path(entry["target"])
                if entry["exists"]:
                    if not S_ISREG((entry.get("target_stat") or target.stat()).st_mode):
                        raise ProjectOpsError("land_export_failed",
                                              {"detail": "导出目标不是普通文件：%s" % target})
                    if skip_existing:
                        result["skipped"] += 1
                        continue
                    if overwrite:
                        expected[str(target)] = file_hash(target)
                    names.append(entry["filename"])
                else:
                    expected[str(target)] = None
                selected.append(entry)
            if selected:
                prepared.append((destination, selected, expected))
            conflicts.extend(names)
        if conflicts and not overwrite:
            result.update(conflicts=len(conflicts), conflict_names=conflicts[:50])
            return result, None
        return result, (prepared, settings) if prepared else None

    def _start_export_groups(self, project, scope, direct_track_export, overwrite, protected, package, *, skipped):
        prepared, settings = package
        coordinator = self._coordinator_instance()
        project_id, speaker = scope["project_id"], scope["speaker_id"]
        jobs = []
        identities = [entry["item_id"] for _, group, _ in prepared for entry in group]
        run_scope = dict(scope, item_id=identities[0] if len(identities) == 1 else "")
        run = {"id": uuid.uuid4().hex, "total": len(identities), "overwritten": 0, "skipped": skipped,
               "progress": {}, "pending": set(), "files": 0, "failures": 0, "cancelled": False,
               "errors": [], "destinations": [d for d, _, _ in prepared], "item_ids": identities,
               "context": run_scope}
        for number, (destination, group, expected) in enumerate(prepared):
            try:
                job = coordinator.start({
                    "operation": "publish",
                    "items": [entry["item"] for entry in group],
                    "destination": destination,
                    "project_path": str(project),
                    "project_id": project_id,
                    "speaker_id": speaker,
                    "task_id": uuid.uuid4().hex,
                    "settings": settings,
                    "preview": False,
                    "track_records": {entry["item_id"]: entry["track"] for entry in group},
                    "prepared_records": {},  # Explicit frozen tracks already supply publication input.
                    "direct_track_export": direct_track_export,
                    "replace_existing": bool(overwrite),
                    "expected_targets": expected,
                    "protected_paths": protected,
                })
                if not job:
                    raise ValueError("导出任务未启动：" + destination)
            except (ValueError, OSError, KeyError) as exc:
                if not jobs:
                    raise ProjectOpsError("land_export_failed", {"detail": str(exc)}) from exc
                # Already submitted work can still publish. Keep the run open
                # until it settles, including the unstarted remainder as failed.
                run["failures"] += sum(len(rest) for _, rest, _ in prepared[number:])
                run["errors"].append(str(exc))
                break
            identities = [entry["item_id"] for entry in group]
            job_scope = dict(scope, item_ids=identities, item_id=identities[0] if len(identities) == 1 else "")
            run["pending"].add(job)
            run["progress"][job] = 0
            self._export_jobs[job] = {"run": run, "destination": destination, "count": len(group), "context": job_scope}
            jobs.append({"job_id": job, "run_id": run["id"], "destination": destination, "count": len(group)})
        return jobs

    def export_cancel(self, payload: dict) -> dict:
        cancelled = 0
        coordinator = self._coordinator
        if coordinator is not None:
            for identifier in list(self._export_jobs):
                job = self._export_jobs[identifier]
                if (not self._can_cancel_export(job) or
                        payload.get("run_id") and job["run"]["id"] != payload["run_id"]):
                    continue
                event = coordinator.pending.get(identifier)
                if event is not None:
                    event.set()
                    cancelled += 1
        return {"cancelled": cancelled}

    def _export_progress(self, identifier, done, total):
        job = self._export_jobs.get(identifier)
        if job is None:
            return
        run = job["run"]
        run["progress"][identifier] = min(job["count"], max(run["progress"][identifier], int(done)))
        self._emit("land.export.progress", {"job_id": identifier, "run_id": run["id"],
            "done": sum(run["progress"].values()), "total": run["total"], **run["context"]})

    def _export_finished(self, identifier, result, error):
        job = self._export_jobs.pop(identifier, None)
        if job is None:
            return
        manifest = result if isinstance(result, dict) else {}
        failures = list(manifest.get("failures") or [])
        context = job.get("context", {})
        if manifest.get("items"):
            self._request_audio_states(context.get("project_path", ""), context.get("item_ids", ()),
                                       context.get("language", ""))
        run = job["run"]
        done = len(manifest.get("items") or [])
        failed = len(failures)
        cancelled = bool(manifest.get("cancelled"))
        if error and not cancelled:
            failed = max(failed, job["count"] - done)
        run["files"] += done
        run["overwritten"] += sum(bool(row.get("previous_target_sha256")) for row in manifest.get("items") or ())
        run["failures"] += failed
        run["cancelled"] |= cancelled
        detail = error or (failures[0].get("error") if failures else "")
        if detail:
            run["errors"].append(str(detail))
        run["progress"][identifier] = done + failed
        run["pending"].remove(identifier)
        if not run["pending"]:
            self._emit("land.export.done", {"job_id": identifier, "run_id": run["id"],
                "destination": "、".join(run["destinations"]), "destinations": run["destinations"],
                "files": run["files"], "failures": run["failures"], "cancelled": run["cancelled"],
                "added": run["files"] - run["overwritten"], "overwritten": run["overwritten"],
                "skipped": run["skipped"],
                "detail": "；".join(run["errors"]), "item_ids": run["item_ids"], **run["context"]})

    def _preparation_changed(self, project_path, key, record):
        """准备状态回推：只发状态，不让客户端从曲线/文案里猜。

        信号在主线程（core 的 finished → preparation_changed），可以直接写帧。
        """
        item = record.get("item") or {}
        item_id = str(item.get("item_id") or "")
        if not item_id or not self._accept_preparation_item(item):
            return
        state = str(record.get("state") or "")
        recovery = {}
        pending_air_remedy = (state == "needs_manual" and item.get("scope") != "land"
                              and item.get("trigger_id") and item.get("replace_current_only"))
        if pending_air_remedy and (record.get("failure") or {}).get("remediable"):
            from voicepack_backend.audio_preparation import air_recovery_view
            failure = record["failure"]
            if failure.get("failure_id"):
                recovery = air_recovery_view({"item": item, "failure_id": failure["failure_id"],
                    "preparation_id": record.get("preparation_id") or "", "detail": failure.get("error") or ""})
        staged_import = bool((item.get("metadata") or {}).get("external_track_replacement"))
        targeted = staged_import
        if item.get("scope") == "land" and item.get("source_kind") == "generated":
            from voicepack_backend import audio_state
            targeted = audio_state.enabled(project_path)
        if state in ("ready", "error", "needs_manual", "pending", "outdated"):
            self._jobs.pop(str(record.get("job_id") or ""), None)
            if state != "ready" and not pending_air_remedy and item.get("replace_current_only"):
                from voicepack_backend.audio_tracks import finish_generated_candidate
                finish_generated_candidate(project_path, item, commit=False)
        seed_state = {}
        seed_key = (str(item.get("task_id") or ""), item_id)
        if state == "ready" and record.get("track_id") and seed_key in self._production_seeds:
            from voicepack_backend.app_settings import AppSettingsError

            actual_seed = self._production_seeds.pop(seed_key)
            seed_state["actual_seed"] = actual_seed
            try:
                self.settings_store.record_production_actual_seed(actual_seed)
            except (AppSettingsError, OSError) as exc:
                seed_state["production_seed_error"] = str(exc)
        elif state in ("error", "outdated", "failed", "cancelled"):
            self._production_seeds.pop(seed_key, None)
        if state == "ready" and record.get("track_id"):
            self._request_audio_states(Path(project_path).resolve(), [item_id], str(item.get("language") or ""))
        linked = {}
        if targeted and state in ("ready", "error", "needs_manual", "pending", "outdated"):
            audio_id = item.get("audio_id") if state == "ready" and record.get("track_id") else None
            linked = _land_audio_update(project_path, item_id, audio_id)
        self._emit("land.audio.changed", {
            "item_id": item_id,
            "task_id": str(item.get("task_id") or ""),
            "state": state,
            "ready": state == "ready",
            "has_track": bool(record.get("track_id")),
            "audio_id": str(item.get("audio_id") or ""),
            "source_kind": str(item.get("source_kind") or ""),
            "target_changed": (record.get("failure") or {}).get("category") == "generation_target_changed",
            "detail": str(record.get("error") or ""),
            **({"targeted_land_update": True, "staged_import": staged_import, **linked} if targeted else {}),
            **({"manual_recovery": recovery} if recovery else {}),
            **seed_state,
            **self._event_context(project_path, item),
        })

    def _start_prepare(self, project, item, settings, kind=""):
        """排一次音频作业：外部导入走响度处理，静音/复制走「直接采纳既有基底」。

        后者是 `docs/land_workspace.md` 的明文：插入静音不跑响度、不当作 −10 LUFS
        达标；复制音轨只复制已确认音轨字节。走 `prepare` 会被后端以「全静音」拒绝。
        """
        from voicepack_backend.tool_paths import get_tool_paths

        try:
            ffmpeg = str(get_tool_paths().export_ffmpeg)
        except (OSError, ValueError):
            # 没有 FFmpeg 不做响度处理：来源仍已登记，界面如实显示「未处理」。
            return ""
        coordinator = self._coordinator_instance()
        if kind in ("silence", "copy"):
            job = coordinator.start({
                "operation": "adopt_preparation",
                "project_path": str(project),
                "project_id": str(item.get("project_id") or ""),
                "items": [item],
                "settings": settings,
                "speaker_id": str(item.get("speaker_id") or ""),
                "task_id": str(item.get("task_id") or ""),
                "land_locked_source": True,
                "preparation_purpose": "land_locked_source",
                "ffmpeg_path": ffmpeg,
            })
        else:
            job = coordinator.ensure_prepared(
                str(project), str(item.get("project_id") or ""), item, settings,
                speaker_id=str(item.get("speaker_id") or ""),
                task_id=str(item.get("task_id") or ""), ffmpeg_path=ffmpeg)
        if job:
            self._jobs[job] = str(item.get("item_id") or "")
        return job

    def _directory_audio_projection(self, project, item_id, current, result, *,
                                    bound_without_track=False, verified_directory=False, deferred=None):
        owner = self._completion_owner()
        context = owner._completion_context or {}
        language = self._require_session()["config"].get("language", "zh")
        observed = self._completed_observation(project, item_id, language)
        if not observed:
            return None
        selection = owner._completion_selection or {}
        if (not verified_directory and current and selection.get("item_id") == item_id
                and selection.get("blocked")):
            return None  # Never replace the bytes behind an active trim or draft.
        # Leave an unchanged already-sealed current base (including local
        # edits) alone; only a new exact source needs pre-registration preview.
        metadata = current.get("metadata") or {}
        def same(proof):
            return ((proof or {}).get("path") == observed["path"]
                    and (proof or {}).get("fingerprint") == observed["fingerprint"])
        if not verified_directory and same(metadata.get("completion_observed")):
            return None
        if not verified_directory and same(metadata.get("completed_export")) and not bound_without_track:
            return None
        return self._preview_audio(project, result, observed, deferred)

    def _preview_audio(self, project, result, observed, deferred=None):
        from voicepack_backend.audio_io import peek_value
        from voicepack_backend.land_voicepack import _regular_file
        from voicepack_backend.storage import object_hash

        item_id, language = result["item_id"], result["language"]
        path = Path(observed["path"])
        token = object_hash(observed)
        preview = dict(result, has_audio=True, audio_source="directory_preview", state="pending",
                       source_path=str(path), source_sha256="", audio_id="",
                       source_identity={"project_id": result["project_id"], "speaker_id": result["speaker_id"],
                                        "item_id": item_id, "directory_revision": token},
                       track={"directory_preview": True})
        try:
            exact, fingerprint = _regular_file(path)
            if exact != path or list(fingerprint) != observed["fingerprint"]:
                raise ValueError("来源已变更，请重新核对。")
        except (OSError, ValueError) as exc:
            if observed.get("patch"):
                preview.update(state="error", detail=str(exc))
            return preview
        key = "directory-preview:" + token
        preview["wave_key"] = key
        data = peek_value(path, key)
        if data is None:
            request = dict(key=key, path=str(path),
                fingerprint=observed["fingerprint"], directory_preview=True, patch=observed.get("patch"),
                item={"item_id": item_id, "project_id": result["project_id"], "speaker_id": result["speaker_id"],
                      "language": language, "scope": result["category"]})
            if deferred is None:
                self._start_waveform(project, request, preview)
            else:
                deferred.append(request)
        else:
            preview.update(data)
        return preview

    def _audio_projection(self, project, row, item_id, *, directory_preview_only=None, patch_preview=False):
        from voicepack_backend.audio_export import get_export_record
        from voicepack_backend.audio_tracks import delivery_ready, delivery_specification, get_track, get_locked_track_record

        current = row.get("current_audio")
        current = current if isinstance(current, dict) else {}
        session = self._require_session()
        config = session["config"]
        result = {"item_id": item_id, "has_audio": bool(current),
                  "project_path": str(Path(project).resolve()),
                  "project_id": str(current.get("project_id") or config.get("project_id") or ""),
                  "category": str(current.get("scope") or config.get("category") or ""),
                  "language": str(current.get("language", "") if current else config.get("language", "zh")),
                  "speaker_id": str(current.get("speaker_id") or session["speaker_id"]),
                  "audio_id": str(current.get("audio_id") or ""),
                  "source_identity": {},
                  "source_sha256": str(current.get("sha256") or ""), "preparation_id": "",
                  "source_kind": str(current.get("source_kind") or ""),
                  "status": str(row.get("status") or ""),
                  "text_revision": _int(row.get("text_revision")),
                  "state": "", "detail": "", "audio_path": "", "audio_source": "",
                  "playback_sha256": "",
                  "source_path": str(current.get("audio_path") or current.get("path") or ""),
                  "duration_ms": 0, "sample_rate": 0, "channels": 0,
                  "peaks": {}, "track": {}}
        air_native = config.get("category") == "air"
        if directory_preview_only is None:
            completion = self._completion_context or {}
            directory_preview_only = (completion.get("directory_preview_only")
                                      and completion.get("project_path") == result["project_path"]
                                      and self._completion_current())
        preview_only = config.get("category") == "land" and (directory_preview_only or config.get("workflow") == "tools")
        production = (air_native or preview_only) and not patch_preview
        item = self._audio_item(row) if current else None
        track, exported = None, None
        published_check = None
        if production:
            observed = self._completed_observation(project, item_id, config.get("language", "zh"))
            tools = config.get("workflow") == "tools"
            if item:
                try:
                    track = get_track(project, item, verify_file=False)
                    if tools and track and observed and not Path(track["audio_path"]).is_file():
                        track = None
                    if track and observed and not tools:
                        exported = get_export_record(project, item)
                except (OSError, ValueError, KeyError) as exc:
                    result.update(state="error", detail=str(exc))
                    return result
            # In the no-generation workbench an editable project track always plays
            # from its own clip. Only the status worker verifies its publication.
            slot_status, directory_current, published = production_audio_status(
                item, track, exported, None if tools and track else observed, tools=tools)
            if directory_current:
                deferred = [] if published else None
                directory = self._directory_audio_projection(project, item_id, current, result,
                    verified_directory=True, deferred=deferred)
                if directory is not None:
                    if deferred:
                        published_check = (deferred[0], directory, exported["export_sha256"])
                    elif (not published or directory["state"] != "ready"
                            or exported.get("export_sha256") != directory.get("playback_sha256")):
                        return directory
                    # Editor auditions always start from the unscaled local clip. An exported
                    # WAV may already contain the same gain (and a deliverable sample rate).
            if slot_status["audio_status"] == "not_generated" and _unedited_directory_snapshot(current, track):
                return dict(result, has_audio=False, audio_id="", source_path="", source_sha256="", source_kind="",
                            status="pending" if row.get("ready") else "needs_text")
        elif not patch_preview:
            directory = self._directory_audio_projection(project, item_id, current, result)
            if directory is not None:
                return directory
        if not current:
            return result
        result["source_identity"] = {key: (item or {}).get(key) for key in (
            "project_id", "speaker_id", "item_id", "audio_id", "source_id", "task_id", "sha256", "text_revision")}
        problem = self._completed_problem(project, row, item_id)
        if problem:
            result.update(state="error", detail=problem)
            return result

        if not production:
            try:
                track = get_track(project, item, verify_file=False)
            except (OSError, ValueError, KeyError) as exc:
                result.update(state="error", detail=str(exc))
                return result
        if not track:
            try:
                locked = get_locked_track_record(project, item)
            except (OSError, ValueError, KeyError) as exc:
                result.update(state="error", detail=str(exc))
                return result
            if locked:
                result.update(state="error", detail="已确认音轨基底或剪辑结果缺失、被改写或记录无效；原生成源保留，未重新处理声音")
                return result
        if not production and not track and (current.get("metadata") or {}).get("completed_export"):
            # A cancelled import can register its source before sealing a base.
            # Reuse the track lookup above rather than reading the registry twice.
            directory = self._directory_audio_projection(project, item_id, current, result,
                                                         bound_without_track=True)
            if directory is not None:
                return directory
        record = None
        if not track and self._coordinator is not None:
            try:
                record = self._coordinator.preparation_record(project, item,
                                                              self._audio_settings(project))
            except ProjectOpsError:
                record = None
        if record is None and not track:
            try:
                record = self._saved_preparation_status(project, item)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                result.update(state="error", detail=str(exc))
                return result
        if track:
            normalization = _track_normalization(track, production)
            if normalization:
                result["normalization"] = normalization
            result["preparation_id"] = str(track.get("preparation_id") or "")
            edit_state = track.get("edit_state")
            edit_state = edit_state if isinstance(edit_state, dict) else {}
            result["track"] = {"edit_revision": _int(track.get("edit_revision")),
                               "base_id": str(track.get("base_id") or ""),
                               "track_id": track["track_id"],
                               "gain_db": track.get("gain_db", 0),
                               "audio_sha256": str(track.get("export_sha256") or ""),
                               "can_undo": bool(edit_state.get("undo")),
                               "can_redo": bool(edit_state.get("redo"))}
            settings = self._audio_settings(project)
            ready = delivery_ready(track, settings)
            if ready:
                result["track"].update(gain_source_path=track["gain_source_path"], delivery_path=track["delivery_path"])
            from voicepack_ui.audio_playback_source import resolve_playback_source

            try:
                # Monitor the editable clip timeline. The separately encoded
                # delivery is used when exporting or transferring this track.
                descriptor = resolve_playback_source("prepared", item, settings,
                    dict(track, state="ready"), show_publication_status=False, export_record=None)
            except (OSError, ValueError, KeyError, TypeError, ProjectOpsError) as exc:
                result.update(state="error", detail=str(exc))
                return result
            if descriptor.get("state") != "ready" or not descriptor.get("path"):
                result.update(state="error", detail=str(descriptor.get("message") or "音轨试听文件不可用"))
                return result
            result.update(state="ready", audio_path=str(descriptor["path"]),
                audio_source="export" if descriptor.get("role") == "export" else "track",
                playback_sha256=str(descriptor.get("sha256") or ""),
                detail=str(descriptor.get("message") or ""))
        else:
            result["preparation_id"] = str((record or {}).get("preparation_id") or "")
            result["state"] = str((record or {}).get("state") or "pending")
            # 处理链的失败原因优先；没有处理记录时回槽位自己的 last_error（生成失败）。
            result["detail"] = str((record or {}).get("error") or row.get("last_error") or "")
            # source_path 仅供补救窗口明确对照；正常播放器不能以未处理源
            # 冒充当前音轨，选择/重开也不能因此重新提交 DSP。
            return result
        path = Path(result["audio_path"]) if result["audio_path"] else None
        if path is None or not path.is_file():
            result["state"] = "error"
            result["detail"] = "已确认音轨文件不可用；未回退到原生成音频"
            result["audio_path"] = ""
            result["audio_source"] = ""
            result["playback_sha256"] = ""
            return result

        from voicepack_backend.audio_io import peek_value, file_token
        from voicepack_backend.storage import object_hash

        specification = ((exported or {}).get("delivery_specification") or exported or {}
            if result["audio_source"] == "export" else track.get("clip_specification") or {})
        sources = {track.get(field) for field in ("base_audio_path", "source_path", "raw_source_path")}
        source_tokens = {source: file_token(source) if Path(source).is_file() else None
                         for source in sources if source}
        key = "playback:" + object_hash({"base": track.get("base_id"), "edit": track.get("edit_revision"),
            "base_sha": track.get("base_sha256"), "frames": track["edit_state"]["segments"],
            "path": str(path), "sources": source_tokens,
            "sha256": result["playback_sha256"], "specification": specification})
        result["wave_key"] = key
        view = peek_value(path, key)
        if view is not None and not published_check and ready:
            result.update(view)
            return result
        request = {"key": key, "path": str(path), "sha256": result["playback_sha256"],
                   "track": track, "item": item, "specification": specification}
        if published_check:
            request["published_check"] = published_check
            result["wave_key"] = key + ":" + published_check[0]["key"]
        if not ready:
            request.update(delivery_settings=settings, view_track=result["track"])
            result["wave_key"] += ":" + object_hash(delivery_specification(settings, track))
        self._start_waveform(project, request, result)
        result.update(state="pending", audio_path="", audio_source="", playback_sha256="")
        return result

    def thumbnails(self, payload, reply):
        from PySide6.QtCore import Qt, QThreadPool
        from voicepack_service.land_adoption import _Adopt, _Signals

        session = self._require_session()["config"]
        project = self._project_path()
        project_id = session["project_id"]
        category = session["category"]
        language = session.get("language", "zh")
        items = payload.get("items")
        if (not isinstance(items, dict) or not 1 <= len(items) <= 65
                or not all(isinstance(k, str) and isinstance(v, str) for k, v in items.items())):
            raise ProjectOpsError("bad_params", {"field": "items"})
        reader = self._completion_owner()
        watch = reader._completion_context or {}
        matching = (reader._completion_target is self and watch.get("project_path") == str(project)
                    and watch.get("language") == language and reader._completion_current())
        known = reader._completion_audio_states if matching else {}
        states = {k: known[k] for k, audio_id in items.items() if k in known
                  and known[k].get("audio_id") == audio_id and k not in reader._completion_audio_pending}
        observed = reader._completion_snapshot.get("completed", {}) if matching else {}
        request = {"items": items, "states": states, "context": {"category": category, "config": {"workflow": session.get("workflow")},
                   "project_id": project_id, "language": language},
                   "observed": {k: observed[k] for k in items if k in observed}}
        if self._thumbnail_signals is None:
            self._thumbnail_signals = _Signals()
            self._thumbnail_signals.done.connect(self._thumbnail_done, Qt.ConnectionType.QueuedConnection)
        identifier = uuid.uuid4().hex
        self._thumbnail_replies[identifier] = reply
        QThreadPool.globalInstance().start(_Adopt(identifier, project, request, None,
                                                  self._thumbnail_signals, adopter=_thumbnail_batch))

    def _thumbnail_done(self, identifier, results, error):
        self._thumbnail_replies.pop(identifier)(results or {}, error)

    def _start_waveform(self, project, request, projection):
        from PySide6.QtCore import QThreadPool, Qt
        from voicepack_service.land_adoption import _Adopt, _Signals

        key = projection["wave_key"]
        context = self._event_context(project, request["item"])
        context["item_id"] = request["item"]["item_id"]
        subscribers = self._wave_jobs.setdefault(key, {})
        started = bool(subscribers)
        subscribers[(context["project_path"], context["language"], context["item_id"])] = (context, dict(projection))
        if started:
            return
        if self._wave_signals is None:
            self._wave_signals = _Signals()
            self._wave_signals.done.connect(self._waveform_done, Qt.ConnectionType.QueuedConnection)
        worker = (_published_wave_work if request.get("published_check") else
                  _directory_wave_work if request.get("directory_preview") else _audio_waveform_work)
        QThreadPool.globalInstance().start(_Adopt(key, project, request, None,
            self._wave_signals, adopter=worker))

    def _waveform_done(self, key, result, error):
        for context, projection in self._wave_jobs.pop(key, {}).values():
            resolved = dict(projection, **(result or {}))
            if error:
                resolved.update(state="error", detail=error, audio_path="", playback_sha256="", peaks={})
            self._emit("land.audio.changed", {**context, "state": "waveform_ready",
                "wave_key": key, "audio": resolved, "detail": error})

    def _row_or_fail(self, store, item_id):
        row = store["items"].get(item_id)
        if row is None:
            raise ProjectOpsError("land_item_unknown", {"item_id": item_id})
        return row

    def audio_get(self, payload: dict) -> dict:
        result, _ = self._read_audio_slot(payload)
        return result

    def _read_audio_slot(self, payload):
        project = self._project_path()
        item_id = str(payload.get("item_id") or "")
        if not item_id:
            raise ProjectOpsError("bad_params", {"field": "item_id"})
        preview_only = payload.get("directory_preview_only")
        if "directory_preview_only" in payload and type(preview_only) is not bool:
            raise ProjectOpsError("bad_params", {"field": "directory_preview_only"})
        store = self._initialized_store(project, audio_slots=(item_id,))
        row = self._row_or_fail(store, item_id)
        patch_preview = payload.get("patch_preview") is True
        result = self._audio_projection(project, row, item_id, directory_preview_only=preview_only,
                                        patch_preview=patch_preview)
        if (patch_preview and not row.get("current_audio")
                and not row.get("pending_generated_audio") and not result.get("manual_recovery")):
            import sqlite3
            from voicepack_service.patch_ops import preview_source
            try:
                observed = preview_source(Path(project), result)
                if observed:
                    result = self._preview_audio(project, result, observed)
            except (OSError, ValueError, sqlite3.Error) as exc:
                result.update(state="error", detail="无法预览来源：" + str(exc), audio_path="", peaks={})
        return result, store["revision"]

    @staticmethod
    def _same_preparation_source(record, item):
        from voicepack_backend.audio_export import _manual_item_scope
        source = record.get("item") or record.get("source_item")
        return isinstance(source, dict) and _manual_item_scope(source) == _manual_item_scope(item)

    @classmethod
    def _saved_preparation_status(cls, project, item):
        from voicepack_backend.audio_preparation import get_preparation_request
        from voicepack_backend.audio_export import _manual_item_scope
        from voicepack_backend.storage import object_hash
        saved = get_preparation_request(project, item)
        if not saved:
            return None
        if (not cls._same_preparation_source(saved, item)
                or saved.get("scope_hash") != object_hash(_manual_item_scope(item))):
            return {"state": "outdated", "error": "保存的处理状态不属于当前音频修订"}
        failure = saved.get("failure") or {}
        return {**saved, "state": "needs_manual" if saved.get("state") == "confirmation_required" else saved.get("state"),
            "error": saved.get("reason") or failure.get("error", "")}

    def audio_retry(self, payload):
        project = self._project_path()
        expected = self._completion_expected(payload)
        store = self._initialized_store(project)
        if expected != store["revision"]:
            raise ProjectOpsError("air_revision_stale" if isinstance(store["revision"], str) else "land_revision_stale",
                                  {"current": store["revision"]})
        item_id = payload.get("item_id")
        if not isinstance(item_id, str) or not item_id:
            raise ProjectOpsError("bad_params", {"field": "item_id"})
        return self._retry_audio_row(project, self._row_or_fail(store, item_id))

    def _retry_audio_row(self, project, row):
        from voicepack_backend.audio_export import item_export_key
        from voicepack_backend.audio_tracks import get_locked_track_record
        from voicepack_backend.storage import object_hash
        from voicepack_backend.audio_export import _manual_item_scope
        from voicepack_backend.tool_paths import get_tool_paths

        item = self._audio_item(row)
        if not item or get_locked_track_record(project, item):
            raise ProjectOpsError("land_audio_retry_not_allowed", {"detail": "只可重试尚未进入音轨的当前失败来源；已锁定基底不会重新处理"})
        coordinator = self._coordinator_instance()
        signature = object_hash(_manual_item_scope(item))
        key = (str(project.resolve()), item_export_key(item))
        pending = self._retry_jobs.get(key) or {}
        context = self._event_context(project, item)
        if pending.get("signature") == signature and pending.get("job_id") in coordinator.pending:
            return {**context, "job_id": pending["job_id"], "state": "preparing", "joined": True}
        settings = self._audio_settings(project)
        record = coordinator.preparation_record(project, item, settings)
        if record is None:
            try:
                record = self._saved_preparation_status(project, item)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise ProjectOpsError("land_audio_retry_not_allowed", {"detail": str(exc)}) from exc
        if (not record or record.get("state") != "error" or record.get("track_id") or record.get("locked_track")
                or not self._same_preparation_source(record, item)):
            raise ProjectOpsError("land_audio_retry_not_allowed", {"detail": "当前音频没有匹配的可重试错误；待手动确认不能自动重试"})
        job = coordinator.retry_preparation(str(project), str(item["project_id"]), copy.deepcopy(item), settings,
            speaker_id=str(item["speaker_id"]), task_id=str(item["task_id"]),
            ffmpeg_path=str(get_tool_paths().export_ffmpeg))
        if not job:
            raise ProjectOpsError("land_audio_retry_not_allowed", {"detail": "处理请求未启动；原来源和错误记录保留"})
        self._retry_jobs[key] = {"job_id": job, "signature": signature}
        self._jobs[job] = item["item_id"]
        return {**context, "job_id": job, "state": "preparing", "joined": False}

    @staticmethod
    def _register_sources(project, specs, expected, *, locked_track_settings=None, ffmpeg_path=None):
        """批量登记来源（复制/分配用）：先冻结全部字节，再一次 CAS 提交。"""
        from voicepack_backend.land_voicepack import load_land_store_raw, register_land_sources

        try:
            return register_land_sources(project, specs, expected,
                locked_track_settings=locked_track_settings, ffmpeg_path=ffmpeg_path)
        except ValueError as exc:
            # Read the frozen project, never the session active when the worker returns.
            current = _int(load_land_store_raw(project, slot_keys=()).get("revision"))
            if current != expected:
                raise ProjectOpsError("land_revision_stale", {"current": current, "detail": str(exc)}) from exc
            raise ProjectOpsError("land_audio_import_failed", {"detail": str(exc)}) from exc
        except OSError as exc:
            raise ProjectOpsError("land_audio_import_failed", {"detail": str(exc)}) from exc

    def _register_source(self, project, item_id, source_path, kind, expected, metadata=None):
        return self._register_sources(project, [{
            "slot_id": item_id, "source_path": str(source_path), "kind": kind,
            "speaker_id": self._session_speaker(),
            "metadata": metadata or {"target_language": self._target_language()},
        }], expected)

    def _audio_after_register(self, project, item_id, store, settings):
        from voicepack_backend.land_voicepack import land_audio_item

        row = store["items"][item_id]
        candidate = row.get("pending_generated_audio") or {}
        staged = ((candidate.get("metadata") or {}).get("external_track_replacement") is True
                  and candidate.get("replace_prior_audio_id") == (row.get("current_audio") or {}).get("audio_id"))
        item = land_audio_item(dict(row, current_audio=candidate) if staged else row)
        kind = str(item.get("source_kind") or "")
        job = self._start_prepare(project, item, settings, kind)
        if staged and not job:
            from voicepack_backend.audio_tracks import finish_generated_candidate
            finish_generated_candidate(project, item, commit=False)
            raise ProjectOpsError("land_audio_import_failed", {"detail": "音轨准备任务未启动；原音轨已保留"})
        return {"revision": _int(store.get("revision")),
                "item": _audio_row_projection(item_id, row),
                "job_id": job,
                **({"staged_import": True} if staged else {}),
                "state": "preparing" if job else "pending"}

    def audio_import(self, payload: dict) -> dict:
        project = self._project_path()
        item_id = str(payload.get("item_id") or "")
        raw = payload.get("path")
        expected = payload.get("expected_revision")
        if not item_id:
            raise ProjectOpsError("bad_params", {"field": "item_id"})
        if not isinstance(raw, str) or not raw.strip():
            raise ProjectOpsError("bad_params", {"field": "path"})
        if type(expected) is not int:
            raise ProjectOpsError("bad_params", {"field": "expected_revision"})
        source = Path(raw)
        if source.suffix.lower() not in AUDIO_SUFFIXES or not source.is_file():
            raise ProjectOpsError("bad_params", {"field": "path"})

        store = self._initialized_store(project, audio_slots=(item_id,))
        if expected != _int(store.get("revision")):
            raise ProjectOpsError("land_revision_stale", {"current": _int(store.get("revision"))})
        self._row_or_fail(store, item_id)
        settings = self._audio_settings(project)
        metadata = {"target_language": self._target_language()}
        from voicepack_backend import audio_state
        from voicepack_backend.audio_tracks import get_locked_track_record
        from voicepack_backend.land_voicepack import land_audio_item
        prior = land_audio_item(store["items"][item_id])
        if prior and audio_state.enabled(project):
            track = get_locked_track_record(project, prior)
            if track:
                metadata["external_track_replacement"] = {
                    "audio_id": prior["audio_id"], "track": [track["base_id"], track["edit_revision"]],
                    "gain": track.get("gain_db", 0),
                }
        observed = self._completed_observation(project, item_id)
        if observed:
            metadata["completion_observed"] = observed
        updated = self._register_source(project, item_id, source, "external", expected, metadata=metadata)
        return self._audio_after_register(project, item_id, updated, settings)

    @staticmethod
    def _prior_version(project, row):
        from voicepack_backend.audio_export import item_export_key
        from voicepack_backend.audio_tracks import read_raw_track_records
        from voicepack_backend.land_voicepack import track_version

        if not row.get("current_audio"):
            return None
        key = item_export_key({"scope": "land", "item_id": row["item_id"]})
        return track_version(read_raw_track_records(project, (key,)).get(key, {}))

    def _commit_single_track(self, project, item_id, work, reply):
        def present(updated):
            result = self._present_locked_tracks(project, updated, (item_id,))
            return {"revision": result["revision"], "item": result["items"][0], "state": "ready",
                    "job_id": "", "committed": True}

        if reply is None:
            return present(work())
        return self._queue_audio_io(work, present, reply, "land_audio_import_failed")

    def audio_silence(self, payload: dict, *, reply=None):
        project = self._project_path()
        item_id = str(payload.get("item_id") or "")
        expected = payload.get("expected_revision")
        if not item_id:
            raise ProjectOpsError("bad_params", {"field": "item_id"})
        if type(expected) is not int:
            raise ProjectOpsError("bad_params", {"field": "expected_revision"})

        store = self._initialized_store(project, audio_slots=(item_id,))
        if expected != _int(store.get("revision")):
            raise ProjectOpsError("land_revision_stale", {"current": _int(store.get("revision"))})
        self._row_or_fail(store, item_id)
        settings = self._audio_settings(project)

        from voicepack_backend.project_access import project_write_scope
        from voicepack_backend.project_paths import processing_path

        speaker = self._session_speaker()
        language = self._target_language()

        def make_silence():
            with project_write_scope(project):
                directory = processing_path(project, "cache") / "land_silence" / uuid.uuid4().hex
                directory.mkdir(parents=True, exist_ok=False)
                path = directory / "0.1s.wav"
                from voicepack_backend.pcm_wav import write_slot_silence
                write_slot_silence(path, settings)
            return path

        if self._uses_atomic_locked_tracks(project):
            prior = self._prior_version(project, store["items"][item_id])

            def work():
                path = make_silence()
                try:
                    return self._commit_locked_tracks(project, [{"slot_id": item_id, "source_path": str(path),
                        "kind": "silence", "speaker_id": speaker,
                        "metadata": {"target_language": language, "prior_track": prior}}],
                        expected, settings)
                finally:
                    try:
                        path.unlink(missing_ok=True)
                        path.parent.rmdir()
                    except OSError:
                        pass  # A disposable input cannot turn a committed track into a false failure.

            return self._commit_single_track(project, item_id, work, reply)
        try:
            path = make_silence()
        except OSError as exc:
            raise ProjectOpsError("land_audio_import_failed", {"detail": str(exc)})

        updated = self._register_source(project, item_id, path, "silence", expected)
        result = self._audio_after_register(project, item_id, updated, settings)
        if reply is None:
            return result
        reply(result, None)

    def audio_undo(self, payload: dict, *, reply=None):
        project = self._project_path()
        expected = payload.get("expected_revision")
        if type(expected) is not int:
            raise ProjectOpsError("bad_params", {"field": "expected_revision"})
        store = self._initialized_store(project, raw=True, groups=("crew", "radio"), audio_slots=())
        if expected != _int(store.get("revision")):
            raise ProjectOpsError("land_revision_stale", {"current": _int(store.get("revision"))})

        history = store.get("undo") or []
        if not history:
            result = {"revision": _int(store.get("revision")), "undone": [], "warnings": []}
            return result if reply is None else reply(result, None)
        entry = history[-1] if isinstance(history[-1], dict) else {}
        identities = [str(change.get("item_id") or "") for change in entry.get("items") or []
                      if isinstance(change, dict)]
        visible = self._initialized_store(project, raw=True, audio_slots=identities)["items"]
        if any(key not in visible for key in identities):
            result = {"revision": store["revision"], "undone": [], "warnings": []}
            return result if reply is None else reply(result, None)

        from voicepack_backend.audio_tracks import restore_land_track
        from voicepack_backend.land_voicepack import land_audio_item, undo_current_audio

        def work():
            try:
                return undo_current_audio(project, expected)
            except ValueError as exc:
                from voicepack_backend.land_voicepack import load_land_store_raw
                current = _int(load_land_store_raw(project, slot_keys=()).get("revision"))
                if current != expected:
                    raise ProjectOpsError("land_revision_stale", {"current": current}) from exc
                raise ProjectOpsError("land_audio_undo_failed", {"detail": str(exc)}) from exc
            except OSError as exc:
                raise ProjectOpsError("land_audio_undo_failed", {"detail": str(exc)}) from exc

        def present(updated):
            if "committed_tracks" in updated:
                result = self._present_locked_tracks(project, updated, identities)
                from voicepack_backend.land_voicepack import load_land_store_raw
                history = load_land_store_raw(project, slot_keys=())["undo"]
                return {**result, "undone": identities, "warnings": [], "undo_available": bool(history)}
            warnings = []
            items = []
            for item_id in identities:
                row = updated["items"].get(item_id)
                if row is None:
                    continue
                items.append(_audio_row_projection(item_id, row))
                item = land_audio_item(row)
                if not item:
                    continue
                try:
                    track = restore_land_track(project, item)
                except (ValueError, OSError, KeyError) as exc:
                    # 指针已回退，但基底无法唯一恢复：如实告知，不猜一个音轨。
                    warnings.append({"item_id": item_id, "detail": str(exc)})
                    continue
                if track and self._coordinator is not None:
                    try:
                        self._coordinator.refresh_track(project, item, track)
                    except (ValueError, OSError, KeyError):
                        pass
            self._request_audio_states(project.resolve(), identities)
            return {"revision": _int(updated.get("revision")), "undone": identities,
                    "items": items, "warnings": warnings}

        if reply is None:
            return present(work())
        self._queue_audio_io(work, present, reply, "land_audio_undo_failed")

    # ---- 复制音轨 / 波形裁剪（第四批 a）---------------------------------------
    #
    # 复制只搬「已确认音轨的当前剪辑字节」。SQLite 项目与批量复制共用
    # 原子封存，文件与轨道校验在 _copy_origin；旧项目仍走 adopt_preparation
    # —— docs/land_workspace.md：复制不重新归一化、不当作 −10 LUFS 达标。
    # 裁剪在音轨索引上做（不动台词库修订）：selection 是界面波形的比例（0..1），
    # 服务端按「基底经当前剪辑后的时间线」换算成帧——与 Widgets 波形同一坐标系。

    def audio_copy(self, payload: dict, *, reply=None):
        project = self._project_path()
        item_id = str(payload.get("item_id") or "")
        source_item_id = str(payload.get("source_item_id") or "")
        expected = payload.get("expected_revision")
        if not item_id or not source_item_id:
            raise ProjectOpsError("bad_params", {"field": "item_id"})
        if item_id == source_item_id:
            raise ProjectOpsError("bad_params", {"field": "source_item_id"})
        if type(expected) is not int:
            raise ProjectOpsError("bad_params", {"field": "expected_revision"})

        from voicepack_backend.audio_tracks import get_track, validate_track_record
        from voicepack_backend.land_voicepack import land_audio_item

        store = self._initialized_store(project, audio_slots=(item_id, source_item_id))
        if expected != _int(store.get("revision")):
            raise ProjectOpsError("land_revision_stale", {"current": _int(store.get("revision"))})
        target = self._row_or_fail(store, item_id)
        source_row = self._row_or_fail(store, source_item_id)
        source_item = land_audio_item(source_row)
        atomic = self._uses_atomic_locked_tracks(project)
        track = None
        if source_item:
            try:
                track = get_track(project, source_item, verify_file=not atomic)
            except (OSError, ValueError, KeyError):
                track = None
        if not source_item or not track:
            raise ProjectOpsError("land_audio_copy_source_not_ready",
                                  {"item_id": source_item_id})
        spec = self._track_copy_spec(item_id, source_item, track)
        spec["metadata"]["target_language"] = self._target_language()
        settings = self._audio_settings(project)
        if atomic:
            # _copy_origin verifies the immutable input on the I/O worker.
            spec["metadata"]["prior_track"] = self._prior_version(project, target)
            return self._commit_single_track(project, item_id,
                lambda: self._commit_locked_tracks(project, [spec], expected, settings), reply)
        try:
            validate_track_record(project, track, source_item)
        except (OSError, ValueError, KeyError) as exc:
            raise ProjectOpsError("land_audio_copy_source_not_ready",
                                  {"item_id": source_item_id, "detail": str(exc)})
        updated = self._register_sources(project, [spec], expected)
        result = self._audio_after_register(project, item_id, updated, settings)
        if reply is None:
            return result
        reply(result, None)

    def _edit_context(self, payload):
        from contextlib import nullcontext
        return nullcontext()

    def _edit_row_reader(self, project, payload):
        # The worker must not consult a later project/speaker session.
        config = self._require_session()["config"]
        scope = self._lyrics_scope()

        def read():
            store = self._initialized_store(project, audio_slots=(payload["item_id"],),
                                            config=config, lyrics_scope=scope)
            if store.get("project_id") != config["project_id"]:
                raise ProjectOpsError("project_invalid", {"detail": "音轨编辑所属项目已更换"})
            return self._row_or_fail(store, payload["item_id"]), None
        return read

    def audio_edit(self, payload, reply=None):
        from voicepack_backend.audio_export import _item_source_guard
        from voicepack_backend.audio_tracks import commit_track_edit, get_track, set_track_gain
        from voicepack_backend.project_access import project_write_scope

        with self._edit_context(payload):
            project = self._project_path()
            session = self._require_session()
            config = session["config"]
            speaker = session["speaker_id"]
            language = str(config.get("language") or "zh")
            project_id, category = config["project_id"], config["category"]
            read_row = self._edit_row_reader(project, payload)
        item_id = payload.get("item_id")
        operation = payload.get("operation")
        selection = payload.get("selection")
        if not isinstance(item_id, str) or not item_id:
            raise ProjectOpsError("bad_params", {"field": "item_id"})
        if operation not in ("gain", "keep", "remove", "undo", "redo", "restore", "trim_silence"):
            raise ProjectOpsError("bad_params", {"field": "operation"})
        if operation == "trim_silence" and (
                payload.get("project_id") != project_id or payload.get("language") != language
                or not all(payload.get(k) for k in ("expected_audio_id", "base_id", "track_id"))
                or type(payload.get("edit_revision")) is not int
                or category == "air" and type(payload.get("expected_text_revision")) is not int):
            raise ProjectOpsError("bad_params", {"field": "track"})
        if operation == "gain" and (payload.get("project_id") != project_id
                or payload.get("language") != language):
            raise ProjectOpsError("land_audio_edit_failed", {"detail": "制作项目或语种已更换，未保存音量"})
        if operation in ("keep", "remove"):
            if (not isinstance(selection, (list, tuple)) or len(selection) != 2
                    or any(type(v) not in (int, float) for v in selection)):
                raise ProjectOpsError("bad_params", {"field": "selection"})
            selection = [min(1.0, max(0.0, float(v))) for v in selection]
            if selection[1] <= selection[0]:
                raise ProjectOpsError("bad_params", {"field": "selection"})

        def write():
            try:
                with project_write_scope(project):
                    with _item_source_guard(project, {"scope": category, "trigger_id": item_id}):
                        row, revision = read_row()
                        item = self._audio_item(row)
                        if not item:
                            raise ProjectOpsError("land_audio_edit_not_ready", {"item_id": item_id})
                        check_audio = operation == "gain" or "expected_audio_id" in payload
                        if check_audio and item["audio_id"] != payload.get("expected_audio_id"):
                            raise ValueError("槽位当前音轨已更换，未保存操作")
                    if operation == "gain":
                        record = set_track_gain(project, item, payload.get("base_id"), payload.get("gain_db"),
                                                expected_edit_revision=payload.get("edit_revision"), return_record=True)
                        return ({"gain_db": record.get("gain_db", 0), "base_id": record["base_id"],
                                 "delivery_path": record["delivery_path"], "gain_source_path": record["gain_source_path"]},
                                row, item, None, revision)
                    # commit_track_edit checks source, immutable base and revision again
                    # under the publication lock after rendering the requested clip.
                    track = get_track(project, item)
                    if not track:
                        raise ProjectOpsError("land_audio_edit_not_ready", {"item_id": item_id})
                    if any(k in payload and track[k] != payload[k] for k in ("base_id", "track_id", "edit_revision")):
                        raise ValueError("当前音轨的底稿或裁剪修订已更换，未保存操作")
                    if operation != "trim_silence" and "expected_gain_db" in payload and track.get("gain_db", 0) != payload["expected_gain_db"]:
                        raise ValueError("当前音轨的增益已更换，未保存操作")
                    frames = _edit_frames(track, selection) if operation in ("keep", "remove") else None
                    record = commit_track_edit(project, item, track, operation, frames)
                    if operation == "trim_silence" and record["edit_revision"] == track["edit_revision"]:
                        return ({"unchanged": True, "edit_revision": track["edit_revision"]}, row, item, None, revision)
                    state = record["edit_state"]
                    return ({"edit_revision": record["edit_revision"], "can_undo": bool(state.get("undo")),
                             "can_redo": bool(state.get("redo"))}, row, item, record, revision)
            except (ValueError, OSError, KeyError) as exc:
                raise ProjectOpsError("land_audio_edit_failed", {"detail": str(exc)}) from exc

        def present(outcome):
            result, row, item, record, revision = outcome
            result.update(item_id=item_id, audio_id=item["audio_id"], project_id=project_id,
                          project_path=str(project), language=language, speaker_id=speaker)
            if revision is not None:
                result["revision"] = revision
            if result.get("unchanged"):
                return result
            self._request_audio_states(project.resolve(), [item_id], language)
            if record is not None:
                if self._coordinator is not None:
                    try:
                        self._coordinator.refresh_track(project, item, record)
                    except (ValueError, OSError, KeyError):
                        pass
                try:
                    with self._edit_context(payload):
                        current = self._require_session()
                        if (self._project_path() == project and current["config"]["project_id"] == project_id
                                and current["speaker_id"] == speaker and current["config"].get("language", "zh") == language):
                            result["audio"] = self._audio_projection(project, row, item_id)
                except ProjectOpsError:
                    pass  # The old project's edit was saved while its view was closed.
            return result

        if reply is None:
            return present(write())
        self._queue_audio_io(write, present, reply, "land_audio_edit_failed")

    def _queue_audio_io(self, work, present, reply, error_code):
        from PySide6.QtCore import QThreadPool, Qt
        from voicepack_service.land_adoption import _Adopt, _Signals

        def run(_project, _request, _result):
            try:
                return work()
            except ProjectOpsError as exc:
                return exc

        def finish(outcome, error):
            try:
                if error:
                    raise ProjectOpsError(error_code, {"detail": error})
                if isinstance(outcome, ProjectOpsError):
                    raise outcome
                result = present(outcome)
            except Exception as exc:
                failure = exc if isinstance(exc, ProjectOpsError) else ProjectOpsError(
                    error_code, {"detail": str(exc)})
                reply(None, failure)
            else:
                reply(result, None)

        if self._audio_io_signals is None:
            self._audio_io_signals = _Signals()
            self._audio_io_signals.done.connect(self._audio_io_done, Qt.ConnectionType.QueuedConnection)
        identifier = uuid.uuid4().hex
        self._audio_io_replies[identifier] = finish
        try:
            QThreadPool.globalInstance().start(_Adopt(identifier, None, None, None, self._audio_io_signals, adopter=run))
        except Exception:
            self._audio_io_replies.pop(identifier, None)
            raise

    def _audio_io_done(self, identifier, outcome, error):
        self._audio_io_replies.pop(identifier)(outcome, error)

    # ---- 分配计划（第四批 b）：家族级预览 → 确认 → 批量复制 ---------------------
    #
    # 与 Widgets 的 allocate 同构：来源槽先逐一核验「有当前音频且音轨已确认」，
    # build_allocation_plan 只做纯预览（fill/rearrange/average），apply 时**重算**
    # 同一份计划再写——客户端回传的计划不被信任。覆盖已有槽位需要显式确认。

    def _family_or_fail(self, store, family_id):
        for family in store.get("families") or []:
            if isinstance(family, dict) and str(family.get("family_id") or "") == family_id:
                return family
        raise ProjectOpsError("land_allocation_family_unknown", {"family_id": family_id})

    def _allocation_plan(self, project, store, family, source_ids, mode):
        from voicepack_backend.land_allocation import build_allocation_plan
        from voicepack_backend.land_voicepack import land_audio_item, track_version
        from voicepack_backend.audio_export import item_export_key
        from voicepack_backend.audio_tracks import read_selected_tracks, track_record_is_current

        member_ids = [str(value) for value in family.get("member_ids") or []]
        selected = set(source_ids)
        if not selected.issubset(member_ids):
            raise ProjectOpsError("bad_params", {"field": "source_item_ids"})
        items = {identity: land_audio_item(store["items"][identity]) for identity in member_ids}
        tracks = read_selected_tracks(project, tuple(item_export_key(item) for item in items.values() if item))
        sources, occupied, track_state = {}, [], []
        for identity, item in items.items():
            track = tracks.get(item_export_key(item)) if item else None
            current = track_record_is_current(track, item)
            if item:
                occupied.append(identity)
                track_state.append((identity, item.get("audio_id"), track_version(track or {})))
            if identity in selected:
                if not current:
                    raise ProjectOpsError("land_allocation_source_not_ready", {"item_id": identity})
                sources[identity] = {"item": item, "track": track}
        try:
            plan = build_allocation_plan(family["family_id"], member_ids,
                                         list(sources), occupied, mode=mode)
        except ValueError as exc:
            raise ProjectOpsError("land_allocation_plan_invalid", {"detail": str(exc)})
        # An edit changes the clip revision without touching the lyrics store CAS.
        snapshot = (project.resolve(), store["project_id"], store["revision"], plan, tuple(track_state))
        return plan, sources, snapshot

    def _plan_projection(self, store, plan):
        assignments = []
        by_target = {row.target_slot_id: row for row in plan.assignments}
        for target in plan.slot_ids:
            row = by_target.get(target)
            source = row.source_slot_id if row else target
            assignments.append({
                "source_slot_id": source,
                "target_slot_id": target,
                "source_filename": store["items"][source]["filename"],
                "target_filename": store["items"][target]["filename"],
                "action": row.action if row else "keep",
            })
        return {"group_id": plan.group_id, "mode": plan.mode,
                "assignments": assignments,
                "write_count": sum(1 for row in plan.assignments if row.action != "keep"),
                "preserved_count": len(plan.preserved_slot_ids),
                "requires_overwrite": plan.requires_overwrite_confirmation}

    @staticmethod
    def _source_ids(payload):
        raw = payload.get("source_item_ids")
        if not isinstance(raw, list) or not raw or any(not isinstance(value, str) for value in raw):
            raise ProjectOpsError("bad_params", {"field": "source_item_ids"})
        if len(raw) != len(set(raw)):
            raise ProjectOpsError("bad_params", {"field": "source_item_ids"})
        return raw

    def allocation_preview(self, payload: dict) -> dict:
        self._allocation_preview = None
        project = self._project_path()
        family_id = str(payload.get("family_id") or "")
        mode = str(payload.get("mode") or "fill")
        if mode not in ("fill", "rearrange", "average"):
            raise ProjectOpsError("bad_params", {"field": "mode"})
        store = self._initialized_store(project, raw=True, family_id=family_id)
        family = self._family_or_fail(store, family_id)
        plan, sources, snapshot = self._allocation_plan(project, store, family,
                                                        self._source_ids(payload), mode)
        token = uuid.uuid4().hex
        self._allocation_preview = (token, snapshot)
        return {"plan": self._plan_projection(store, plan), "revision": store["revision"],
                "preview_token": token}

    def allocation_fill(self, payload, *, reply):
        if self._uses_atomic_locked_tracks(self._project_path()):
            return self.allocation_apply(payload, reply=reply)
        if (payload.get("mode") or "fill") != "fill":
            return reply(self.allocation_apply(payload), None)
        self._await_track_copies(lambda: self.allocation_apply(payload), reply)

    def sync_artillery_coordinates(self, payload, *, reply):
        if self._uses_atomic_locked_tracks(self._project_path()):
            return self._copy_artillery_coordinates(payload, reply=reply)
        self._await_track_copies(lambda: self._copy_artillery_coordinates(payload), reply)

    def sync_crew_tracks(self, payload, *, reply):
        if self._uses_atomic_locked_tracks(self._project_path()):
            return self._copy_crew_tracks(payload, reply=reply)
        self._await_track_copies(lambda: self._copy_crew_tracks(payload), reply)

    def _track_sync_store(self, payload):
        project = self._project_path()
        config = self._require_session()["config"]
        from voicepack_backend.land_display_groups import production_groups
        if config["category"] != "land" or "crew" not in production_groups(config):
            raise ProjectOpsError("bad_params", {"field": "land_production_groups"})
        expected = payload.get("expected_revision")
        if type(expected) is not int:
            raise ProjectOpsError("bad_params", {"field": "expected_revision"})
        store = self._initialized_store(project, raw=True)
        if expected != store["revision"]:
            raise ProjectOpsError("land_revision_stale", {"current": store["revision"]})
        return project, store, expected

    def _copy_artillery_coordinates(self, payload, *, reply=None):
        project, store, expected = self._track_sync_store(payload)
        # Coordinate aliases belong to these exact crew slots, not every row ending in 1–10/A–J.
        rows = {(row["group_id"], row["filename"]): row for row in store["items"].values()}
        pairs = []
        for coordinate in (*map(str, range(1, 11)), *"ABCDEFGHIJ"):
            commander = rows.get(("crew:commander", f"voice_message_commander_art_{coordinate}.wav"))
            artillery = rows.get(("crew:artillery", f"voice_message_artillery_{coordinate}.wav"))
            if commander is not None and artillery is not None:
                pairs.append((commander, artillery) if commander.get("current_audio") else (artillery, commander))
        return self._fill_synced_tracks(project, pairs, expected, reply=reply)

    def _copy_crew_tracks(self, payload, *, reply=None):
        from random import choice

        from voicepack_backend.land_allocation import CREW_TRACK_SYNC_EVENTS, crew_track_sync_slots, plan_crew_track_sync
        from voicepack_backend.land_voicepack import land_audio_item

        project, store, expected = self._track_sync_store(payload)

        event = payload.get("event")
        if event is not None and event not in CREW_TRACK_SYNC_EVENTS:
            raise ProjectOpsError("bad_params", {"field": "event"})
        slots = crew_track_sync_slots(store["items"].values(), event=event)
        sources = {row["item_id"]: land_audio_item(row) for (role, _, _), row in slots.items()
                   if role in ("driver", "loader") and row.get("current_audio")}
        ready = self._ready_track_sync_sources(project, sources)
        # Draw once so multiple tied versions do not alternate between the two viewpoints.
        order = choice((("driver", "loader"), ("loader", "driver")))
        pairs = plan_crew_track_sync(slots, ready.keys(), gunner_source_order=order)
        specs = [self._track_copy_spec(target["item_id"], *ready[source["item_id"]])
                 for source, target in pairs]
        return self._apply_track_copies(project, specs, expected, reply=reply)

    def _fill_synced_tracks(self, project, pairs, expected, *, reply=None):
        from voicepack_backend.land_voicepack import land_audio_item

        candidates = [(source, target) for source, target in pairs if not target.get("current_audio")]
        sources = {source["item_id"]: land_audio_item(source) for source, _ in candidates
                   if source.get("current_audio")}
        ready = self._ready_track_sync_sources(project, sources)
        specs = [self._track_copy_spec(target["item_id"], *ready[source["item_id"]])
                 for source, target in candidates if source["item_id"] in ready]
        return self._apply_track_copies(project, specs, expected, reply=reply)

    @staticmethod
    def _ready_track_sync_sources(project, sources):
        from voicepack_backend.audio_export import item_export_key
        from voicepack_backend.audio_tracks import read_selected_tracks, track_record_is_current

        keys = {identity: item_export_key(item) for identity, item in sources.items() if item}
        if not keys:
            return {}
        tracks = read_selected_tracks(project, tuple(dict.fromkeys(keys.values())))
        ready = {}
        for identity, key in keys.items():
            item, track = sources[identity], tracks.get(key)
            if track_record_is_current(track, item) and Path(track["audio_path"]).is_file():
                ready[identity] = item, track
        return ready

    def _track_copy_spec(self, target, item, track):
        return {"slot_id": target, "source_path": str(track.get("audio_path") or ""),
                "kind": "copy", "speaker_id": self._session_speaker(),
                "metadata": {"source_item": item, "source_track": track,
                             "target_language": str(item.get("target_language") or "all_zh")}}

    def _await_track_copies(self, apply, reply):
        from PySide6.QtCore import Qt

        pending = set()
        errors = []

        def finish():
            error = ProjectOpsError("land_audio_import_failed", {"detail": errors[0]}) if errors else None
            reply(result, error)

        coordinator = self._coordinator_instance()
        outcomes = {}
        ready = set()

        def prepared(project_path, key, record):
            job = record.get("job_id")
            if job in pending:
                outcomes.setdefault(job, {})[record["item"]["item_id"]] = record

        def finished(job, manifest, error):
            if job not in pending:
                return
            pending.remove(job)
            # The coordinator publishes the adopted track before this queued callback.
            # A superseded job can finish without publishing its track.
            for item_id, record in outcomes.pop(job, {}).items():
                if record.get("state") == "ready" and record.get("track_id") and not record.get("preparation_warning"):
                    ready.add(item_id)
                else:
                    errors.append(record.get("preparation_warning") or record.get("error") or "本次分配未写入音轨")
            if error:
                errors.append(error)
            if not pending:
                if ready != set(result["applied"]) and not errors:
                    errors.append("本次分配有音轨未写入")
                disconnect()
                finish()

        def disconnect():
            coordinator.preparation_changed.disconnect(prepared)
            coordinator.signals.finished.disconnect(finished)

        coordinator.preparation_changed.connect(prepared)
        coordinator.signals.finished.connect(finished, Qt.ConnectionType.QueuedConnection)
        try:
            result = apply()
        except Exception:
            disconnect()
            raise
        pending.update(result["jobs"])
        if not pending:
            if result["applied"]:
                errors.append("音轨准备任务未启动")
            disconnect()
            finish()

    def allocation_apply(self, payload: dict, *, reply=None):
        project = self._project_path()
        family_id = str(payload.get("family_id") or "")
        mode = str(payload.get("mode") or "fill")
        expected = payload.get("expected_revision")
        confirm_overwrite = payload.get("confirm_overwrite") is True
        if mode not in ("fill", "rearrange", "average"):
            raise ProjectOpsError("bad_params", {"field": "mode"})
        if type(expected) is not int:
            raise ProjectOpsError("bad_params", {"field": "expected_revision"})
        store = self._initialized_store(project, raw=True, family_id=family_id)
        if expected != _int(store.get("revision")):
            raise ProjectOpsError("land_revision_stale", {"current": _int(store.get("revision"))})
        preview = self._allocation_preview
        if preview is None or preview[0] != payload.get("preview_token"):
            raise ProjectOpsError("land_allocation_preview_stale", {})
        family = self._family_or_fail(store, family_id)
        plan, sources, snapshot = self._allocation_plan(project, store, family,
                                                        self._source_ids(payload), mode)
        if snapshot != preview[1]:
            raise ProjectOpsError("land_allocation_preview_stale", {})
        if plan.requires_overwrite_confirmation and not confirm_overwrite:
            raise ProjectOpsError("land_allocation_overwrite_requires_confirm",
                                  {"count": sum(1 for row in plan.assignments
                                                if row.action == "overwrite")})
        specs = []
        prior = {key: version for key, _, version in snapshot[-1]}
        for row in plan.assignments:
            if row.action == "keep":
                continue
            source = sources[row.source_slot_id]
            spec = self._track_copy_spec(row.target_slot_id, source["item"], source["track"])
            if row.target_slot_id in prior:
                spec["metadata"]["prior_track"] = prior[row.target_slot_id]
            specs.append(spec)
        if specs:
            self._allocation_preview = None
        return self._apply_track_copies(project, specs, expected, reply=reply)

    @staticmethod
    def _uses_atomic_locked_tracks(project):
        from voicepack_backend import audio_state
        return audio_state.enabled(project)

    @staticmethod
    def _commit_locked_tracks(project, specs, expected, settings):
        from voicepack_backend.tool_paths import get_tool_paths
        return LandOps._register_sources(project, specs, expected,
            locked_track_settings=settings, ffmpeg_path=str(get_tool_paths().export_ffmpeg))

    def _present_locked_tracks(self, project, store, applied):
        self._request_audio_states(project, applied)
        if self._coordinator is not None:
            for record in store["committed_tracks"]:
                self._coordinator.refresh_track(project, record["source_item"], record, notify=False)
        committed = {record["item_id"] for record in store["committed_tracks"]}
        return {"revision": _int(store.get("revision")), "applied": list(applied),
                "items": [dict(_audio_row_projection(key, store["items"][key]), confirmed=key in committed)
                          for key in applied],
                "jobs": [], "committed": True}

    def _apply_track_copies(self, project, specs, expected, *, reply=None):
        if not specs:
            result = {"revision": expected, "applied": [], "items": [], "jobs": []}
            return result if reply is None else reply(result, None)
        settings = self._audio_settings(project)
        if self._uses_atomic_locked_tracks(project):
            applied = [spec["slot_id"] for spec in specs]

            def work():
                return self._commit_locked_tracks(project, specs, expected, settings)

            def present(updated):
                return self._present_locked_tracks(project, updated, applied)

            if reply is None:
                return present(work())
            return self._queue_audio_io(work, present, reply, "land_audio_import_failed")
        updated = self._register_sources(project, specs, expected)
        from voicepack_backend import compact_audio_storage as compact
        from voicepack_backend.land_voicepack import land_audio_item
        if compact.enabled(project):
            applied = [spec["slot_id"] for spec in specs]
            rows = [updated["items"][key] for key in applied]
            job = self._coordinator_instance().start({
                "operation": "adopt_preparation",
                "project_path": str(project),
                "project_id": updated["project_id"],
                "items": [land_audio_item(row) for row in rows],
                "settings": settings,
                "land_copy_batch": True,
                "land_locked_source": True,
                "preparation_purpose": "land_locked_source",
            })
            return {"revision": _int(updated.get("revision")), "applied": applied,
                    "items": [_audio_row_projection(key, row) for key, row in zip(applied, rows)],
                    "jobs": [job] if job else []}
        applied, items, jobs = [], [], []
        for spec in specs:
            item_id = str(spec["slot_id"])
            applied.append(item_id)
            result = self._audio_after_register(project, item_id, updated, settings)
            items.append(result["item"])
            if result.get("job_id"):
                jobs.append(result["job_id"])
        return {"revision": _int(updated.get("revision")), "applied": applied,
                "items": items, "jobs": jobs}
