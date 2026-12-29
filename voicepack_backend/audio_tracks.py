"""Immutable, confirmed sound bases and sample-exact edits (Python 3.9).

The generated item always describes the model's source. A track describes the
confirmed processing result, edit timeline and output gain. Delivery renders
from the immutable clip without repeating its loudness normalization.
"""
from voicepack_backend.project_paths import processing_path, audio_path, owned_generated_path, clip_directory, project_layout
from voicepack_backend.project_relocation import resolve_project_path, track_record_view, track_record_storage
from voicepack_backend.project_access import project_writer
from voicepack_backend.project_paths import project_record, speaker_path
import copy
import hashlib
import math
import os
import uuid
import wave
from contextlib import contextmanager, ExitStack
from functools import lru_cache
from pathlib import Path

from .audio_export import (AudioExportCancelled, GeneratedSlotChanged, _check_current_source, _lock,
    _manual_item_scope, _publication_lock, _validate_item_owner, item_export_key)
from .audio_processing import pcm_info, processing_settings
from .pcm_wav import WIDTHS
from .storage import (AUDIO_TRACK_INDEX_BYTES, contained_path, object_hash, read_audio_track_index,
    read_json, retry_on_transient_handle, safe_id, utc_now, write_json)
from .audio_io import file_hash, file_token, cached_value, remember_written
from . import audio_state
from . import compact_audio_storage as compact_audio


class TrackPeakExceeded(ValueError):
    category = "track_peak_exceeded"
    code = "track_peak_exceeded"
    remediable = False

    def __init__(self, actual, maximum, native_specification, item):
        super().__init__("最终剪辑/格式转换结果的真峰值 %.2f dBTP 超过底稿冻结上限 %.2f dBTP；未发布" % (actual, maximum))
        self.details = {"actual_true_peak_dbtp": actual, "max_true_peak_dbtp": maximum,
            "native_specification": copy.deepcopy(native_specification),
            "source_item": copy.deepcopy(item), "source_scope": _manual_item_scope(item)}
        for name, value in self.details.items():
            setattr(self, name, value)


def _index_path(project):
    return project_record(project, "audio_tracks.json")


def _raw_index(project, *, keys=None, filters=None):
    if audio_state.enabled(project):
        return audio_state.read_index(project, "tracks", keys=keys, filters=filters)
    path = _index_path(project)
    try:
        store = read_audio_track_index(path)
    except FileNotFoundError:
        return {"schema_version": 1, "revision": 0, "records": {}, "bases": {}}
    if (store.get("schema_version") != 1 or type(store.get("revision")) is not int
            or store["revision"] < 0 or not isinstance(store.get("records"), dict)
            or not isinstance(store.get("bases"), dict)
            or any(not isinstance(row, dict) for mapping in (store["records"], store["bases"])
                for row in mapping.values())):
        raise ValueError("音轨底稿记录格式无效，原文件未修改")
    if not isinstance(store.get("render_cache", {}), dict):
        raise ValueError("剪辑缓存登记结构无效，原文件未修改")
    store.setdefault("render_cache", {})
    return store


def _index_view(project, store, record_keys=None, base_ids=None):
    # The storage document is private to the caller. Only requested rows need
    # a relocated view; immutable bases, history and other slots stay on disk.
    result = dict(store)
    for key, wanted in (("records", record_keys), ("bases", base_ids)):
        if wanted is not None:
            result[key] = {k: store[key][k] for k in wanted if k in store[key]}
    if project_layout(project) == 2:
        # 每条底稿有 6 个地址字段＋edit_state 内嵌一处。旧写法逐字段重读+重解析项目
        # 描述符与迁移证明（陆战条目可达千级），整批共用一份只读快照并在读完回验，
        # 与第六批 A2 的标注读取同一口径，校验项不减。
        from .project_relocation import project_path_context
        context = project_path_context(project)
        for key in ("records", "bases"):
            result[key] = {identifier: track_record_view(project, row, _context=context)
                           for identifier, row in result[key].items()}
        context.verify_unchanged()
    return result


def _read_index(project):
    return _index_view(project, _raw_index(project))


def _write_index(project, store, *, changed):
    if audio_state.enabled(project):
        audio_state.write_index(project, "tracks", store, changed=changed)
    else:
        write_json(_index_path(project), store, limit=AUDIO_TRACK_INDEX_BYTES)


def read_track_records(project):
    with _lock(_index_path(project)):
        return _read_index(project)


@lru_cache(maxsize=1)
def _selected_raw_index(project, path, token):
    value = _raw_index(project)
    if file_token(path) != token:
        raise ValueError("读取音轨登记期间文件已更换，未采用旧快照")
    return value


def read_selected_tracks(project, keys):
    project = Path(project).resolve()
    keys = tuple(keys)
    path = _index_path(project)
    with _lock(path):
        raw = _raw_track_selection(project, path, keys)
        records = {k: raw["records"][k] for k in keys if k in raw["records"]}
    return selected_track_view(project, records)


def selected_track_view(project, records):
    """Resolve the selected rows of one snapshot, after any conflict filtering."""
    if project_layout(project) == 2:
        rows = _index_view(project, {"records": records, "bases": {}})["records"]
    else:
        rows = copy.deepcopy(records)
    settings = None
    for track in rows.values():
        if (track.get("kind") == "audio_track" and not track.get("gain_db") and not track.get("delivery_path")
                and track.get("sample_rate") and isinstance(track.get("clip_specification"), dict)):
            if settings is None:
                settings = _project_settings(project)
            _legacy_delivery_view(track, settings)
    return rows


def read_raw_track_records(project, keys):
    """Raw track rows for boolean checks; addresses stay unresolved.

    ``track_record_is_current`` without file verification compares identity
    scope and the edit EDL only, so callers that just need to know whether a
    track is current must not pay for per-field address relocation.
    """
    project = Path(project).resolve()
    keys = tuple(keys)
    path = _index_path(project)
    with _lock(path):
        raw = _raw_track_selection(project, path, keys)
        return {key: copy.deepcopy(raw["records"][key]) for key in keys if key in raw["records"]}


def _raw_track_selection(project, path, keys):
    if audio_state.enabled(project):
        return _raw_index(project, keys={"records": keys})
    token = file_token(path) if path.is_file() else None
    return _selected_raw_index(project, path, token) if token is not None else _raw_index(project)


def _read_bases(project, **identity):
    with _lock(_index_path(project)):
        store = _raw_index(project, filters={"bases": identity})
        return _index_view(project, store, ())["bases"].values()


def _scope(item, record):
    result = copy.deepcopy(item)
    result.setdefault("speaker_id", record.get("speaker_id", ""))
    result.setdefault("task_id", record.get("task_id", ""))
    return result


def _spec(info):
    return {key: info[key] for key in ("sample_rate", "channels", "sample_width", "frames", "encoding")}


def track_pcm_info(path, record, cancelled=None):
    """Zero PCM is valid only for an explicitly registered intentional slot."""
    if record.get("intentional_silence") is True:
        item = record.get("source_item") or record
        if (item.get("scope") not in ("land", "air") or item.get("source_kind") not in ("silence", "copy")
                or item.get("scope") == "air" and item.get("source_kind") != "silence"):
            raise ValueError("静音音轨缺少显式登记来源")
        if cancelled and cancelled():
            raise AudioExportCancelled("音轨操作已取消")
        from .land_voicepack import intentional_silence_info
        return cached_value(path, "intentional_silence", lambda: intentional_silence_info(path))
    return pcm_info(path, cancelled=cancelled)


def delivery_specification(settings, track):
    value = processing_settings(settings)
    return {"format": "wav", "encoding": value["encoding"], "sample_width": WIDTHS[value["encoding"]],
        "sample_rate": value["sample_rate"] or track["sample_rate"], "channels": value["channels"],
        **({"gain_db": track["gain_db"]} if track.get("gain_db") else {})}


def _project_settings(project):
    from .export_settings import ExportSettingsStore
    return ExportSettingsStore(project).load()[0]


def _legacy_delivery_view(track, settings):
    native = track["clip_specification"]
    spec = delivery_specification(settings, track)
    if (not spec.get("gain_db") and native.get("frames") and track.get("audio_path")
            and all(native.get(k) == spec[k] for k in ("encoding", "sample_width", "sample_rate", "channels"))):
        track.update(delivery_specification=spec, delivery_clip_sha256=track.get("export_sha256"),
                     delivery_frames=native["frames"], delivery_path=track["audio_path"],
                     gain_source_path=track["audio_path"])


def delivery_ready(track, settings):
    from .track_delivery_pcm import RENDER_VERSION
    return bool(track and track.get("delivery_clip_sha256") == track.get("export_sha256")
                and track.get("delivery_specification") == delivery_specification(settings, track)
                and (track.get("delivery_render_version") == RENDER_VERSION
                     or (not track.get("gain_db") and track.get("delivery_path") == track.get("audio_path")))
                and track.get("gain_source_path") and track.get("delivery_path")
                and Path(track["delivery_path"]).is_file() and Path(track["gain_source_path"]).is_file())


def _prepare_delivery(project, record, settings, ffmpeg_path=None, cancelled=None):
    from .track_delivery_pcm import prepare_pcm
    fields = prepare_pcm(project, record, delivery_specification(settings, record), ffmpeg_path, cancelled)
    return dict(record, **fields)


def _publish_delivery(project, item, frozen, updated, cancelled=None):
    path = _index_path(project)
    key = item_export_key(item)
    with _source_guard(project, item), _publication_lock(path), _lock(path):
        if cancelled and cancelled():
            raise AudioExportCancelled("已取消音轨更新")
        if item.get("scope") == "land" or item.get("trigger_id"):
            _check_current_slot(project, item, frozen)
        store = _raw_index(project, keys={"records": (key,)})
        latest = _index_view(project, store, (key,), ())["records"].get(key)
        if (not track_record_is_current(latest, item)
                or any(latest.get(k) != frozen.get(k) for k in ("base_id", "edit_revision", "export_sha256"))
                or latest.get("gain_db", 0) != frozen.get("gain_db", 0)):
            raise ValueError("音轨或音量已改变，未写入旧音轨")
        if delivery_specification(_project_settings(project), updated) != updated["delivery_specification"]:
            raise ValueError("音轨渲染期间成品规格已改变，旧结果未采用")
        # Merge only this render's output, keeping concurrent non-audio metadata.
        fields = ("gain_source_path", "delivery_path", "delivery_frames", "delivery_specification",
                  "delivery_clip_sha256", "delivery_render_version", "gain_db")
        if all(latest.get(field) == updated.get(field) for field in fields):
            return latest
        for field in fields:
            if field in updated:
                latest[field] = updated[field]
        store["records"][key] = track_record_storage(project, latest) if project_layout(project) == 2 else latest
        store["revision"] += 1
        store["updated_at"] = utc_now()
        _write_index(project, store, changed={"records": (key,)})
    return latest


@project_writer('project')
def ensure_track_delivery(project, item, track, settings=None, ffmpeg_path=None, cancelled=None):
    settings = settings if settings is not None else _project_settings(project)
    if delivery_ready(track, settings):
        return track
    updated = _prepare_delivery(project, track, settings, ffmpeg_path, cancelled)
    if not track.get("delivery_path") and updated["delivery_path"] == track["audio_path"]:
        # Legacy unity PCM already is its delivery. No per-row index migrations.
        return updated
    return _publish_delivery(project, item, track, updated, cancelled)


@project_writer('project')
def set_track_gain(project, item, base_id, gain_db, *, expected_edit_revision=None, return_record=False):
    if type(gain_db) not in (int, float) or not math.isfinite(gain_db) or not -12 <= gain_db <= 12:
        raise ValueError("音轨音量必须在 −12 至 +12 dB 之间")
    value = round(gain_db, 1)
    record = get_track(project, item)
    if (not record or record["base_id"] != base_id
            or expected_edit_revision is not None and record["edit_revision"] != expected_edit_revision
            or not Path(record["audio_path"]).is_file()):
        raise ValueError("当前音轨已更换或不可用，未写入音量")
    settings = _project_settings(project)
    if record.get("gain_db", 0) != value or not delivery_ready(record, settings):
        updated = _prepare_delivery(project, dict(record, gain_db=value), settings)
        record = _publish_delivery(project, item, record, updated)
    return record if return_record else value


def track_record_is_current(record, item, verify_file=False):
    """No current sound-setting, algorithm, or component comparison is needed."""
    try:
        if not record or record.get("kind") != "audio_track" or record.get("ready_status") != "ready":
            return False
        current = _scope(item, record)
        if (_manual_item_scope(record.get("source_item", {})) != _manual_item_scope(current)
                or record.get("source_sha256") != current.get("sha256")):
            return False
        if (not record.get("base_id") or record.get("track_id") != record["base_id"]
                or type(record.get("edit_revision")) is not int or record["edit_revision"] < 0):
            return False
        from .audio_edits import current_frames
        state = record["edit_state"]
        if (state.get("original_path") != record.get("base_audio_path")
                or state.get("original_sha256") != record.get("base_sha256")
                or current_frames(state) != record["clip_specification"]["frames"]):
            return False
        if verify_file:
            for path_field, hash_field, spec_field in (
                    ("base_audio_path", "base_sha256", "base_specification"),
                    ("audio_path", "export_sha256", "clip_specification")):
                path = Path(record[path_field])
                if (not path.is_file() or file_hash(path) != record[hash_field]
                        or _spec(track_pcm_info(path, record)) != record[spec_field]):
                    return False
        return True
    except (ValueError, OSError, KeyError, TypeError, wave.Error, EOFError):
        return False


def get_track(project, item, verify_file=False):
    key = item_export_key(item)
    record = read_selected_tracks(project, (key,)).get(key)
    return record if track_record_is_current(record, item, verify_file) else None


def get_locked_track_record(project, item):
    """Return a generation's saved lock even when its clip/EDL is damaged.

    Callers validate this descriptor before any migration or preparation. A
    corrupted locked sound must not turn into a request for fresh DSP.
    """
    key = item_export_key(item)
    record = read_selected_tracks(project, (key,)).get(key)
    return _matching_locked_record(record, item)


def _matching_locked_record(record, item):
    if not record:
        return None
    scoped = _scope(item, record)
    source = record.get("source_item") or record
    fields = ("item_id", "trigger_id", "language", "speaker_id", "task_id", "audio_id", "text_revision")
    if (record.get("source_sha256") != scoped.get("sha256")
            or any(source.get(field) != scoped.get(field) for field in fields)):
        return None
    return record


def _source_guard(project, item):
    from .audio_export import _item_source_guard
    return _item_source_guard(project, item)


def _validate_source(project, record, item, cancelled=None, *, _land_snapshot=None, _playback=False):
    if cancelled and cancelled():
        raise AudioExportCancelled("音轨操作已取消")
    item = _scope(item, record)
    speaker = safe_id(item["speaker_id"])
    task = safe_id(item["task_id"])
    source = compact_audio.input_path(project, speaker,
        resolve_project_path(project, item.get("audio_path") or item.get("path", "")), item)
    if (Path(record.get("source_path", "")).resolve() != source
            or record.get("source_sha256") != item.get("sha256")):
        raise ValueError("音轨处理来源与冻结生成条目不一致")
    registered = None
    if (item.get("scope") == "land" and (_land_snapshot is not None or _playback)
            and item.get("source_kind") != "generated"):
        from .land_voicepack import validate_land_source
        registered = validate_land_source(project, item, source, record.get("project_id", ""),
                                          speaker, task, _snapshot=_land_snapshot, _undo=_land_snapshot is not None,
                                          _preview=_playback)
    else:
        _validate_item_owner(project, source, item, speaker, task, record.get("project_id", ""))
    # Land imports/copies already check exact bytes and current slot under
    # the source lock in validate_land_source.
    if item.get("scope") != "land" or item.get("source_kind") == "generated":
        _check_current_source(project, item, source, item["sha256"], None, _land_snapshot=_land_snapshot, _playback=_playback)
    raw, raw_sha = _raw_source(project, item, source)
    if not raw.is_file() and record.get("source_adoption"):
        if registered is not None:
            validate_adopted_land_source(project, registered)
        else:
            validate_adopted_source_item(project, item, raw)
    elif not raw.is_file() or file_hash(raw) != raw_sha:
        raise ValueError("原生成音频与已验证任务清单不一致")
    if record.get("raw_source_path") and (Path(record["raw_source_path"]).resolve() != raw
            or record.get("raw_source_sha256") != raw_sha):
        raise ValueError("音轨原生成来源与冻结记录不一致")
    return source


def _source_adoption(project, item, prepared, base):
    """Receipt only for new exact-name flat generation, while raw is verifiable.

    Legacy audio remains physically retained. A receipt links the immutable task
    inventory to a separately verified processed asset; it never rewrites the
    inventory's raw path/SHA into that of the processed waveform.
    """
    if not compact_audio.enabled(project):
        return None
    if item.get("scope") == "land" and item.get("source_storage") == compact_audio.LAND_RAW_MODE:
        from .land_voicepack import validate_land_source
        registered = validate_land_source(project, item, prepared["source_path"], item["project_id"],
            item["speaker_id"], item["source_id"])
        return {"schema_version": 1, "raw_storage": compact_audio.LAND_RAW_MODE,
            "registered_source_identity": object_hash(registered), "source_id": registered["source_id"],
            "source_path": prepared["source_path"], "source_sha256": registered["sha256"],
            "source_specification": copy.deepcopy(registered["specification"]),
            "adopted_asset_sha256": prepared["export_sha256"], "adopted_asset_path": str(base),
            "verified_at": utc_now()}
    if item.get("source_kind", "generated") != "generated":
        return None
    state_path = speaker_path(project, item["speaker_id"], "tasks") / item["task_id"] / "state.json"
    state = read_json(state_path)
    request = copy.deepcopy(state.get("request", {}))
    request["project_path"] = str(Path(project).resolve())
    request_file = state_path.with_name("request.json")
    if not request_file.is_file():
        # Historical/test requests without the immutable submission remain
        # readable, but cannot authorize automatic raw retirement.
        return None
    frozen_request = read_json(request_file)
    for field in ("project_id", "speaker_id", "task_id", "gsv_version", "kind"):
        if frozen_request.get(field) != request.get(field):
            raise ValueError("原始生成请求与任务状态归属不一致，未建立采用证明")
    from .inference import inference_jobs
    job = next((row for row in inference_jobs(request) if row["item_id"] == item["item_id"]), None)
    if job is None:
        raise ValueError("音轨采用缺少冻结生成条目")
    from .project_paths import generated_root
    expected = (generated_root(request) / compact_audio.generated_filename(request, job["index"])).resolve()
    source = Path(prepared["source_path"]).resolve()
    if source != expected:
        return None
    raw = track_pcm_info(source, prepared)
    return {"schema_version": 1, "raw_storage": compact_audio.RAW_MODE,
        "inventory_identity": compact_audio.generation_identity(request, dict(job, sha256=item["sha256"])),
        "source_path": str(source), "source_sha256": item["sha256"],
        "source_specification": _spec(raw), "source_signal": {
            "peak": raw.get("sample_peak_dbfs"), "duration": raw["duration"]},
        "adopted_asset_sha256": prepared["export_sha256"], "adopted_asset_path": str(base),
        "frozen_request_sha256": file_hash(request_file), "frozen_request_identity": object_hash(frozen_request),
        "verified_at": utc_now()}


def validate_adopted_generation(project, request, row):
    """Validate a retired new raw source against task identity and locked bytes."""
    project = Path(project).resolve()
    from .project_paths import generated_root
    expected = (generated_root(request) / compact_audio.generated_filename(request, row["index"])).resolve()
    if (not compact_audio.enabled(project) or resolve_project_path(project, row.get("audio_path", "")) != expected):
        raise ValueError("原生成音频缺失，且不是已采用的新缓存来源")
    identity = compact_audio.generation_identity(request, row)
    request_file = speaker_path(project, request["speaker_id"], "tasks") / request["task_id"] / "request.json"
    frozen_request = read_json(request_file)
    if any(frozen_request.get(field) != request.get(field) for field in
            ("project_id", "speaker_id", "task_id", "gsv_version", "kind")):
        raise ValueError("已采用来源的原始生成请求归属不一致")
    for base in _read_bases(project, task_id=request["task_id"], speaker_id=request["speaker_id"]):
        receipt = base.get("source_adoption")
        if not isinstance(receipt, dict) or receipt.get("inventory_identity") != identity:
            continue
        if (receipt.get("schema_version") != 1 or receipt.get("raw_storage") != compact_audio.RAW_MODE
                or receipt.get("source_sha256") != row.get("sha256")
                or resolve_project_path(project, receipt.get("source_path", "")) != expected
                or base.get("audio_storage") != compact_audio.STORAGE_MODE
                or base.get("source_sha256") != row.get("sha256")
                or base.get("source_item", {}).get("item_id") != row.get("item_id")
                or base.get("speaker_id") != request.get("speaker_id")
                or base.get("task_id") != request.get("task_id")
                or base.get("project_id") != request.get("project_id")
                or receipt.get("adopted_asset_sha256") != base.get("base_sha256")
                or receipt.get("frozen_request_sha256") != file_hash(request_file)
                or receipt.get("frozen_request_identity") != object_hash(frozen_request)):
            raise ValueError("已采用生成来源证明与锁定音轨不一致")
        asset = compact_audio.asset_path(project, base["base_sha256"])
        if (resolve_project_path(project, receipt.get("adopted_asset_path", "")) != asset
                or Path(base["base_audio_path"]).resolve() != asset):
            raise ValueError("生成来源采用证明的资产路径不一致")
        compact_audio.regular_file(asset)
        if file_hash(asset) != base["base_sha256"] or _spec(track_pcm_info(asset, base)) != base["base_specification"]:
            raise ValueError("已采用生成音频的锁定资产缺失或损坏")
        specification = receipt.get("source_specification", {})
        if (specification.get("channels") != 1 or specification.get("sample_width") != 2
                or specification.get("encoding") != "pcm_s16le"
                or type(specification.get("frames")) is not int or specification["frames"] < 1):
            raise ValueError("已采用生成来源缺少原始解码规格")
        return copy.deepcopy(receipt)
    raise ValueError("原生成音频缺失且没有已提交的采用证明；未自动重新合成或处理")


def validate_adopted_source_item(project, item, source):
    """Bridge raw-path inventory callers without changing their source identity."""
    if item.get("scope") == "land" and item.get("source_kind") != "generated":
        if item.get("source_storage") != compact_audio.LAND_RAW_MODE:
            raise ValueError("非生成来源不能使用生成缓存退休证明")
        from .land_voicepack import validate_land_source
        registered = validate_land_source(project, item, source, item["project_id"], item["speaker_id"], item["source_id"])
        return validate_adopted_land_source(project, registered)
    state_path = speaker_path(project, item["speaker_id"], "tasks") / item["task_id"] / "state.json"
    request = read_json(state_path)["request"]
    request = dict(request, project_path=str(Path(project).resolve()))
    from .inference import inference_jobs
    frozen = next((row for row in inference_jobs(request) if row["item_id"] == item["item_id"]), None)
    if frozen is None or frozen["text"] != item.get("text"):
        raise ValueError("生成缓存退休来源与冻结条目不一致")
    return validate_adopted_generation(project, request,
        dict(frozen, sha256=item["sha256"], audio_path=str(source)))


def validate_adopted_land_source(project, registered):
    """Non-generated imports retain their own source registry, never a task."""
    if (registered.get("source_kind") != "external"
            or registered.get("source_storage") != compact_audio.LAND_RAW_MODE):
        raise ValueError("陆战来源不是可采用的本轮导入缓存")
    expected = compact_audio.land_source_path(project, registered["speaker_id"], registered["source_id"])
    if resolve_project_path(project, registered.get("audio_path", "")) != expected:
        raise ValueError("已采用陆战来源的缓存地址不一致")
    identity = object_hash(registered)
    for base in _read_bases(project, audio_id=registered["source_id"], speaker_id=registered["speaker_id"]):
        receipt = base.get("source_adoption") or {}
        if receipt.get("registered_source_identity") != identity:
            continue
        if (receipt.get("schema_version") != 1 or receipt.get("raw_storage") != compact_audio.LAND_RAW_MODE
                or receipt.get("source_id") != registered["source_id"]
                or receipt.get("source_sha256") != registered["sha256"]
                or receipt.get("source_specification") != registered["specification"]
                or resolve_project_path(project, receipt.get("source_path", "")) != expected
                or base.get("audio_storage") != compact_audio.STORAGE_MODE
                or base.get("speaker_id") != registered["speaker_id"]
                or base.get("project_id") != registered["project_id"]
                or base.get("source_item", {}).get("source_id") != registered["source_id"]
                or receipt.get("adopted_asset_sha256") != base.get("base_sha256")):
            raise ValueError("已采用陆战来源证明与登记记录不一致")
        asset = compact_audio.asset_path(project, base["base_sha256"])
        if (Path(base["base_audio_path"]).resolve() != asset
                or resolve_project_path(project, receipt.get("adopted_asset_path", "")) != asset):
            raise ValueError("已采用陆战资产地址不一致")
        compact_audio.regular_file(asset)
        if file_hash(asset) != base["base_sha256"] or _spec(track_pcm_info(asset, base)) != base["base_specification"]:
            raise ValueError("已采用陆战资产缺失或损坏")
        return copy.deepcopy(receipt)
    raise ValueError("陆战导入缓存缺失且没有已提交的采用证明")


def retire_compact_raw_sources(project, *, task_ids, active_task_ids=(), protected_paths=(), cancelled=None):
    """Exclusive, fail-fast retirement; callers must not hold a shared lease."""
    from .project_access import _FileLease, assert_project_writable
    project = Path(project).resolve()
    with _FileLease(project, exclusive=True):
        assert_project_writable(project)
        persisted_tasks, persisted_paths = _persisted_active_consumers(project)
        return _retire_compact_sources_locked(project, task_ids=task_ids,
            active_task_ids=set(active_task_ids) | persisted_tasks,
            protected_paths=list(protected_paths) + list(persisted_paths), cancelled=cancelled)


def _persisted_active_consumers(project):
    """Reread durable consumers inside the exclusive lease, after GUI snapshot."""
    from .project_paths import read_project_descriptor
    descriptor = read_project_descriptor(project)
    active_statuses = {"queued", "preflighting", "running", "cancelling"}
    terminal_statuses = {"succeeded", "partial", "failed", "cancelled", "paused", "interrupted"}
    tasks, paths = set(), set()

    def consume(value):
        if isinstance(value, dict):
            for child in value.values():
                consume(child)
        elif isinstance(value, (list, tuple)):
            for child in value:
                consume(child)
        elif isinstance(value, str) and Path(value).is_absolute():
            paths.add(resolve_project_path(project, value))

    for speaker in descriptor.get("speakers", []):
        directory = speaker_path(project, speaker["id"], "tasks")
        if not directory.is_dir():
            continue
        for state_path in directory.glob("*/state.json"):
            compact_audio.regular_file(state_path)
            state = read_json(state_path)
            request = state.get("request", {})
            if (state.get("status") not in active_statuses | terminal_statuses
                    or request.get("project_id") != descriptor["project_id"]
                    or request.get("speaker_id") != speaker["id"]
                    or state.get("task_id") != state_path.parent.name):
                raise ValueError("任务引用状态无法确认，未释放任何音频：" + str(state_path))
            if state["status"] in active_statuses:
                tasks.add(state["task_id"])
                consume(request.get("inputs", {}))
                consume(request.get("parameters", {}))
    from .audio_preparation import read_prepared_records
    preparations = read_prepared_records(project)
    adopted = {row.get("preparation_id") for row in preparations["records"].values() if row.get("adopted_track_id")}
    for row in preparations["requests"].values():
        if row.get("state") == "preparing":
            consume(row.get("source_item", {}))
    for row in preparations["candidates"].values():
        if (row.get("preparation_id") not in adopted
                and row.get("ready_status") in ("confirmation_required", "pending")):
            consume(row)
    return tasks, paths


def _retire_compact_sources_locked(project, *, task_ids, active_task_ids=(), protected_paths=(), cancelled=None):
    """Release only new flat raw files after terminal task and committed adoption.

    Must run in the existing background pool. No directory scan, legacy-file
    deletion, DSP, or recovery based on a merely self-declared journal occurs.
    """
    project = Path(project).resolve()
    tasks, active = set(task_ids), set(active_task_ids)
    protected = {Path(path).resolve() for path in protected_paths if path}
    result = {"released": [], "deferred": [], "failures": []}
    if not compact_audio.enabled(project):
        return result
    bases = list(read_track_records(project)["bases"].values())
    seen = set()
    for base in bases:
        receipt = base.get("source_adoption")
        task = base.get("task_id")
        if not receipt or task not in tasks:
            continue
        source = resolve_project_path(project, receipt.get("source_path", ""))
        # Keep newly supported imports recoverable even when the processed
        # base was quantised. The old generated-PCM16 retirement rule is unchanged.
        if (receipt.get("raw_storage") == compact_audio.LAND_RAW_MODE
                and (receipt.get("source_specification") or {}).get("encoding") != "pcm_s16le"):
            result["deferred"].append(str(source))
            continue
        if source in seen or not source.exists():
            continue
        seen.add(source)
        if cancelled and cancelled():
            result["cancelled"] = True
            break
        if task in active or any(source == path or path in source.parents for path in protected):
            result["deferred"].append(str(source))
            continue
        try:
            # The established order is source-domain guard, then track index.
            # Never hold the track lock while waiting for the land/air store.
            with _source_guard(project, base["source_item"]), _publication_lock(_index_path(project)), _lock(_index_path(project)):
                if receipt.get("raw_storage") == compact_audio.RAW_MODE:
                    state_path = speaker_path(project, base["speaker_id"], "tasks") / task / "state.json"
                    state = read_json(state_path)
                    if state.get("status") not in ("succeeded", "partial", "failed", "cancelled", "paused", "interrupted"):
                        result["deferred"].append(str(source))
                        continue
                elif receipt.get("raw_storage") != compact_audio.LAND_RAW_MODE:
                    raise ValueError("未知的来源缓存退休类型，未删除")
                item = base["source_item"]
                validate_adopted_source_item(project, item, source)
                compact_audio.regular_file(source)
                if file_hash(source) != receipt["source_sha256"]:
                    raise ValueError("待释放生成缓存内容已改变，未删除")
                retry_on_transient_handle(source.unlink)
                result["released"].append(str(source))
        except (ValueError, OSError, TypeError, KeyError) as exc:
            result["failures"].append({"path": str(source), "error": str(exc)})
    temporary = _retire_processing_temporaries(project, bases, tasks, active, protected, cancelled)
    for field in ("released", "deferred", "failures"):
        result[field].extend(temporary[field])
    clips = _retire_clip_caches(project, tasks, active, protected, cancelled)
    for field in ("released", "deferred", "failures"):
        result[field].extend(clips[field])
    return result


def _retire_clip_caches(project, tasks, active, protected, cancelled):
    """Current/base pointers pin audio; undo/redo only pin original spans."""
    store = read_track_records(project)
    references = set(protected)
    for record in list(store["records"].values()) + list(store["bases"].values()):
        for field in ("audio_path", "base_audio_path"):
            if record.get(field):
                references.add(Path(record[field]).resolve())
    result = {"released": [], "deferred": [], "failures": []}
    for entry in store.get("render_cache", {}).values():
        if cancelled and cancelled():
            return result
        try:
            if entry.get("storage") != compact_audio.STORAGE_MODE or entry.get("task_id") not in tasks:
                continue
            path = resolve_project_path(project, entry["path"])
            manifest = resolve_project_path(project, entry["manifest"])
            if not path.exists():
                continue
            if any(path == reference or reference in path.parents for reference in references):
                continue
            if entry.get("task_id") in active:
                result["deferred"].append(str(path))
                continue
            expected = contained_path(project, processing_path(project, "cache") / "clips" / (entry["cache_key"] + ".wav"))
            if path != expected or manifest != expected.with_suffix(".edit.json"):
                raise ValueError("待释放剪辑不属于明确登记的当前缓存池")
            compact_audio.regular_file(path)
            compact_audio.regular_file(manifest)
            if (path.stat().st_size != entry["size"] or file_hash(path) != entry["sha256"]
                    or file_hash(manifest) != entry["manifest_sha256"]):
                raise ValueError("剪辑缓存已改变，未删除")
            retry_on_transient_handle(path.unlink)
            retry_on_transient_handle(manifest.unlink)
            result["released"].append(str(path))
        except (ValueError, OSError, TypeError, KeyError) as exc:
            result["failures"].append({"path": entry.get("path", ""), "error": str(exc)})
    return result


def plan_compact_audio_cleanup(project, *, protected_paths=(), active_task_ids=()):
    """Read-only orphan report; persistent sound assets are not auto-deleted.

    Historical generation receipts can still depend on a no-longer-selected
    base after its raw file was retired. Retiring that history is a separate,
    explicit decision; a current-slot refcount alone cannot authorize it.
    """
    project = Path(project).resolve()
    store = read_track_records(project)
    persisted_tasks, persisted_paths = _persisted_active_consumers(project)
    active = set(active_task_ids) | persisted_tasks
    protected = {Path(path).resolve() for path in protected_paths if path} | persisted_paths
    if audio_state.enabled(project):
        from .project_paths import read_project_descriptor
        from .land_voicepack import load_land_store
        from .air_voicepack import load_air_store
        category = read_project_descriptor(project)["category"]
        land_store = load_land_store(project) if category == "land" else {}
        air_store = load_air_store(project) if category == "air" else {}
    else:
        land_path, air_path = project_record(project, "land_voicepack.json"), project_record(project, "air_voicepack.json")
        land_store = read_json(land_path) if land_path.is_file() else {}
        air_store = read_json(air_path) if air_path.is_file() else {}
    undo_sources = {(change["before"].get("audio_id"), change["before"].get("task_id"))
        for operation in land_store.get("undo", []) for change in operation.get("items", [])
        if isinstance(change.get("before"), dict)}
    current_bases = set()
    for record in store["records"].values():
        item = record.get("source_item", {})
        current = None
        if item.get("scope") == "land":
            current = land_store.get("items", {}).get(item.get("land_slot_id") or item.get("item_id"), {}).get("current_audio")
        elif item.get("trigger_id"):
            current = air_store.get("languages", {}).get(item.get("language") or "zh", {}).get("items", {}).get(item["trigger_id"], {}).get("current_audio")
        else:
            current = item  # Free-synthesis task history is still a user entry.
        if current and current.get("audio_id") == item.get("audio_id") and current.get("sha256") == item.get("sha256"):
            current_bases.add(record["base_id"])
    grouped = {}
    for record in store["bases"].values():
        path = Path(record["base_audio_path"]).resolve()
        entry = grouped.setdefault(str(path), {"path": str(path), "sha256": record["base_sha256"],
            "base_ids": [], "reference_reasons": [], "managed": True, "permanent_delete_allowed": False})
        entry["base_ids"].append(record["base_id"])
        entry["managed"] &= record.get("audio_storage") == compact_audio.STORAGE_MODE
        source = record.get("source_item", {})
        if record["base_id"] in current_bases:
            entry["reference_reasons"].append("当前槽位/自由合成条目")
        if (source.get("audio_id"), source.get("task_id")) in undo_sources:
            entry["reference_reasons"].append("来源撤销记录")
        if record.get("task_id") in active:
            entry["reference_reasons"].append("活动任务")
        if any(path == ref or ref in path.parents for ref in protected):
            entry["reference_reasons"].append("播放器或持久消费者")
        if record.get("source_adoption"):
            entry["reference_reasons"].append("原始来源采用证明/历史库存")
    for entry in grouped.values():
        entry["reference_reasons"] = sorted(set(entry["reference_reasons"]))
        entry["orphan_current_slot"] = not any(reason == "当前槽位/自由合成条目" for reason in entry["reference_reasons"])
        entry["action"] = "保留；持久音频需明确确认及历史退休策略" if entry["orphan_current_slot"] else "保留"
    current_clips = {Path(row["audio_path"]).resolve() for row in list(store["records"].values()) + list(store["bases"].values())}
    clips = []
    for row in store.get("render_cache", {}).values():
        path = resolve_project_path(project, row["path"])
        referenced = path in current_clips or any(path == ref or ref in path.parents for ref in protected) or row.get("task_id") in active
        clips.append({"path": str(path), "sha256": row["sha256"], "exists": path.is_file(),
            "managed": row.get("storage") == compact_audio.STORAGE_MODE, "referenced": referenced,
            "action": "保留" if referenced else "可由独占租约内retire接口重新校验后释放"})
    return {"schema_version": 1, "read_only": True, "track_revision": store["revision"],
        "assets": list(grouped.values()), "clips": clips,
        "persistent_asset_cleanup": "仅报告，不自动删除持久资产或改写既有撤销/历史语义"}


def _retire_processing_temporaries(project, bases, tasks, active, protected, cancelled):
    """Only explicit new-job allowlists, after pointer adoption; no cache scan."""
    from .audio_preparation import read_prepared_records
    preparations = read_prepared_records(project)
    result = {"released": [], "deferred": [], "failures": []}
    referenced = set(protected)
    adopted_ids = {row.get("preparation_id") for row in preparations["records"].values() if row.get("adopted_track_id")}
    for candidate in list(preparations["records"].values()) + list(preparations["candidates"].values()):
        # Confirmed pointers were moved to durable assets. Still-pending manual
        # candidates retain their actual preview and are never discarded here.
        if (candidate.get("audio_path") and candidate.get("ready_status") not in ("superseded", "cancelled", "error")
                and not candidate.get("adopted_track_id")
                and candidate.get("preparation_id") not in adopted_ids):
            referenced.add(resolve_project_path(project, candidate["audio_path"]))
    seen = set()
    for base in bases:
        task = base.get("task_id")
        if task not in tasks or base.get("managed_temporary_storage") != compact_audio.STORAGE_MODE:
            continue
        current = preparations["records"].get(item_export_key(base["source_item"]))
        if (not current or current.get("adopted_track_id") != base["base_id"]
                or current.get("preparation_id") != base.get("preparation_id")):
            continue
        try:
            validate_track_record(project, base, base["source_item"], require_current=False)
        except (ValueError, OSError, TypeError, KeyError) as exc:
            result["failures"].append({"path": base.get("base_audio_path"), "error": str(exc)})
            continue
        owners = [base] + [candidate for candidate in preparations["candidates"].values()
            if candidate.get("superseded_by") == base["base_id"]
            and candidate.get("managed_temporary_storage") == compact_audio.STORAGE_MODE]
        managed_files = [(owner, candidate) for owner in owners for candidate in owner.get("managed_temporary_audio", [])]
        for owner, candidate in managed_files:
            if cancelled and cancelled():
                return result
            try:
                path = resolve_project_path(project, candidate["path"])
                if path in seen or not path.exists():
                    continue
                seen.add(path)
                job = processing_path(project, "jobs") / safe_id(owner["export_id"])
                cache = processing_path(project, "cache") / safe_id(owner["cache_key"]) / "preview.wav"
                if (path.suffix.lower() != ".wav" or (job.resolve() not in path.parents and path != cache.resolve())):
                    raise ValueError("待释放文件不是本次处理任务明确登记的私有WAV")
                if any(path == reference or reference in path.parents for reference in referenced) or owner.get("task_id") in active:
                    result["deferred"].append(str(path))
                    continue
                compact_audio.regular_file(path)
                if path.stat().st_size != candidate["size"] or file_hash(path) != candidate["sha256"]:
                    raise ValueError("处理临时音频已改变，未删除")
                retry_on_transient_handle(path.unlink)
                result["released"].append(str(path))
            except (ValueError, OSError, TypeError, KeyError) as exc:
                result["failures"].append({"path": candidate.get("path", ""), "error": str(exc)})
    return result


def _raw_source(project, item, source):
    manifest = source.with_suffix(".edit.json")
    if item.get("edit_manifest") or manifest.is_file():
        edit = read_json(owned_generated_path(project, item["speaker_id"],
            resolve_project_path(project, item.get("edit_manifest") or manifest)))
        return owned_generated_path(project, item["speaker_id"], resolve_project_path(project, edit["original_path"])), edit["original_sha256"]
    return source, item["sha256"]


def _compact_record(project, record):
    if record.get("audio_storage") not in (None, compact_audio.STORAGE_MODE):
        raise ValueError("音轨资产存储版本未知，未继续处理")
    if record.get("audio_storage") == compact_audio.STORAGE_MODE:
        return True
    if not compact_audio.enabled(project):
        return False
    # Historical indexes keep their original bytes. Only a signed-in-descriptor
    # migration map for this exact base/owner/SHA enables the compact address.
    from .project_relocation import relocation_proof
    proof = relocation_proof(project)
    if not proof:
        return False
    speaker, identifier = record.get("speaker_id"), record.get("base_id")
    language = record.get("language") or "zh"
    candidates = {"speakers/%s/audio/tracks/%s/base.wav" % (speaker, identifier),
        "语音/%s/%s/处理后音频/%s/base.wav" % (language, speaker, identifier),
        "语音/%s/处理后音频/%s/base.wav" % (speaker, identifier)}
    expected = compact_audio.asset_path(project, record["base_sha256"])
    if Path(record.get("base_audio_path", "")).resolve() != expected:
        return False
    for origin in [proof] + proof.get("origins", []):
        for name in candidates:
            row = origin.get("compact_files", {}).get(name)
            if (isinstance(row, dict) and row.get("role") == "track_base"
                    and row.get("sha256") == record["base_sha256"]
                    and contained_path(project, Path(project) / row["destination"]) == expected):
                return True
    return False


def _migrated_clip(project, path, digest):
    from .project_relocation import relocation_proof
    proof = relocation_proof(project) or {}
    for origin in [proof] + proof.get("origins", []):
        for row in origin.get("compact_files", {}).values():
            if (isinstance(row, dict) and row.get("role") == "clip" and row.get("sha256") == digest
                    and contained_path(project, Path(project) / row["destination"]) == path):
                return True
    return False


def _same_prepared(latest, prepared):
    fields = ("preparation_id", "source_item", "source_path", "source_sha256", "audio_path",
        "export_sha256", "measurement", "settings", "settings_hash", "processing_identity", "component",
        "manual_adjustment", "manual_parameters", "manual_confirmation", "ready_status")
    return bool(latest and all(latest.get(field) == prepared.get(field) for field in fields))


def _prepared_asset_binding(project, item, prepared, record):
    """Only the operational preparation pointer changes, never consent bytes."""
    from .audio_preparation import _read_index as read_preparations
    from .project_relocation import internal_reference
    key = item_export_key(item)
    store = read_preparations(project, relocate=False, record_keys=(key,), request_keys=(),
                              candidate_owners=(key,))
    current = store["records"].get(key)
    if not current or current.get("preparation_id") != prepared.get("preparation_id"):
        raise ValueError("准备记录已改变，未释放其临时文件")
    current.update(adopted_track_id=record["base_id"], adopted_audio_storage=compact_audio.STORAGE_MODE,
        original_prepared_path=internal_reference(project, prepared["audio_path"]),
        audio_path=internal_reference(project, record["base_audio_path"]))
    changed = []
    for identifier, candidate in store["candidates"].items():
        if item_export_key(candidate.get("source_item", {})) != key:
            continue
        if candidate.get("preparation_id") == record["preparation_id"]:
            candidate.update(adopted_track_id=record["base_id"], adopted_audio_storage=compact_audio.STORAGE_MODE,
                audio_path=current["audio_path"])
        elif candidate.get("ready_status") == "confirmation_required":
            candidate.update(ready_status="superseded", superseded_by=record["base_id"])
        else:
            continue
        changed.append(identifier)
    # Existing manual confirmations retain their original scope and path.
    store["revision"] += 1
    store["updated_at"] = utc_now()
    return store, {"records": (key,), "candidates": changed}


def _bind_prepared_asset(project, item, prepared, record):
    from .audio_preparation import _write_index as write_preparations

    path = project_record(project, "audio_preparations.json")
    with _publication_lock(path), _lock(path):
        store, changed = _prepared_asset_binding(project, item, prepared, record)
        write_preparations(project, store, changed=changed)


def validate_track_record(project, record, item, settings=None, ffmpeg_path=None, *,
                          cancelled=None, require_current=True, verify_file=True, check_gain=False, _index=None,
                          _land_snapshot=None, _verify_source=True, _land_preview=False):
    """Verify project lineage and immutable bytes; live settings are irrelevant."""
    project = Path(project).resolve()
    if not track_record_is_current(record, item, verify_file=False):
        raise ValueError("音轨来源、底稿或裁剪修订已改变")
    if _verify_source:
        _validate_source(project, record, item, cancelled, _land_snapshot=_land_snapshot,
                         _playback=_land_preview)
    base_id = safe_id(record["base_id"], "底稿 ID")
    compact = _compact_record(project, record)
    owner = (compact_audio.asset_path(project, record["base_sha256"]).parent if compact else
        audio_path(project, record["speaker_id"], record.get("language") or "zh", "tracks") / base_id)
    base = contained_path(owner, record["base_audio_path"])
    clip = Path(record["audio_path"]).resolve()
    if compact:
        if base != compact_audio.asset_path(project, record["base_sha256"]):
            raise ValueError("音轨资产路径与冻结摘要不匹配")
        compact_audio.regular_file(base)
        if clip != base and clip != compact_audio.clip_path(project, record["base_sha256"], record["edit_state"]):
            raise ValueError("音轨剪辑缓存路径与底稿及选区不匹配")
    elif clip != base:
        contained_path(clip_directory(project, record), clip)
    if not compact and base != owner.resolve() / "base.wav":
        raise ValueError("音轨底稿路径不匹配")
    from .audio_edits import current_frames
    state = record["edit_state"]
    expected = {"rate": record["base_specification"]["sample_rate"],
        "channels": record["base_specification"]["channels"], "width": record["base_specification"]["sample_width"],
        "original_frames": record["base_specification"]["frames"]}
    if any(state.get(key) != value for key, value in expected.items()):
        raise ValueError("音轨编辑时间线的底稿规格不一致")
    if (any(record["clip_specification"].get(key) != record["base_specification"].get(key)
            for key in ("sample_rate", "channels", "sample_width", "encoding"))
            or any(record.get(key) != record["clip_specification"].get(key)
                for key in ("sample_rate", "channels"))):
        raise ValueError("音轨当前片段规格与底稿不一致")
    if current_frames(state) != record["clip_specification"]["frames"]:
        raise ValueError("音轨当前片段帧数与编辑记录不一致")
    if verify_file:
        for path, expected_sha, specification in ((base, record["base_sha256"], record["base_specification"]),
                (clip, record["export_sha256"], record["clip_specification"])):
            if not path.is_file() or file_hash(path) != expected_sha:
                raise ValueError("音轨底稿或裁剪文件缺失、损坏，未重复运行声音处理")
            if _spec(track_pcm_info(path, record, cancelled)) != specification:
                raise ValueError("音轨实际规格与记录不一致")
    with _lock(_index_path(project)):
        key = item_export_key(_scope(item, record))
        keys = {"records": (key,) if require_current else (), "bases": (base_id,)}
        store = _index_view(project, _raw_index(project, keys=keys) if _index is None else _index,
                            keys["records"], keys["bases"])
        base_record = store["bases"].get(base_id)
        if not base_record:
            raise ValueError("音轨底稿没有项目归属记录")
        for field in ("base_audio_path", "base_sha256", "base_specification", "source_item", "source_path",
                "source_sha256", "settings", "processing_identity", "preparation_id", "manual_confirmation",
                "manual_adjustment", "manual_parameters", "component", "raw_source_path", "raw_source_sha256",
                "intentional_silence", "land_locked_source", "audio_storage", "source_adoption"):
            if base_record.get(field) != record.get(field):
                raise ValueError("音轨冻结底稿信息不一致：" + field)
        if require_current:
            latest = store["records"].get(key)
            snapshot_fields = ("track_id", "base_id", "edit_revision", "audio_path", "export_sha256",
                "clip_specification", "edit_state", "edit_history", "source_item", "source_sha256")
            if not latest or any(latest.get(field) != record.get(field) for field in snapshot_fields):
                raise ValueError("本条已有新的底稿或裁剪修订，旧异步操作未覆盖它")
            if check_gain and latest.get("gain_db", 0) != record.get("gain_db", 0):
                raise ValueError("导出期间音轨音量已更改，请重新导出")
    return copy.deepcopy(record)


def _copy_verified(source, destination, expected, cancelled=None):
    digest = hashlib.sha256()
    with Path(source).open("rb") as original, Path(destination).open("xb") as output:
        for chunk in iter(lambda: original.read(1024 * 1024), b""):
            if cancelled and cancelled():
                raise AudioExportCancelled("音轨底稿保存已取消")
            digest.update(chunk)
            output.write(chunk)
        output.flush()
        os.fsync(output.fileno())
    if digest.hexdigest() != expected:
        raise ValueError("已确认准备缓存在底稿复制期间改变")
    remember_written(destination, expected)


@project_writer('project')
def finish_generated_candidate(project, item, *, commit):
    """Publish a generated replacement only after its new playable base is sealed."""
    if not item.get("replace_current_only"):
        return False
    from . import air_voicepack, land_voicepack
    land = item.get("scope") == "land"
    with _source_guard(project, item):
        if land:
            project, identity, config = land_voicepack._project_context(project, item["project_id"], item["speaker_id"])
            slot_ids = (item["item_id"],)
            store = land_voicepack._read(project, identity, project_audio_paths=False,
                active_slots=False, audio_slots=slot_ids, slot_keys=slot_ids, source_keys=(), latest_undo=1)
        else:
            store = air_voicepack.load_air_store(project, language=item["language"],
                                                 slot_ids=(item["item_id"],))
        rows = store["items"] if land else store["languages"][item["language"]]["items"]
        row = rows[item["item_id"]]
        pending = row.get("pending_generated_audio") or {}
        if pending.get("audio_id") != item.get("audio_id") or pending.get("task_id") != item.get("task_id"):
            if commit:
                if "replace_prior_track" in item:
                    raise GeneratedSlotChanged("此槽已有新的生成候选，请重新确认；已保留当前音轨。")
                raise ValueError("生成候选已改变，未替换当前音轨")
            return False
        if commit:
            current = row.get("current_audio") or {}
            if land:
                lyrics = land_voicepack.candidate_lyrics(row, pending, config)
            else:
                lyrics = row
            if (current.get("audio_id", "") != pending.get("replace_prior_audio_id", "")
                    or lyrics["text_revision"] != pending["text_revision"] or lyrics["text"] != pending["text"]):
                if "replace_prior_track" in item:
                    raise GeneratedSlotChanged("生成期间台词或音轨已改变，请重新确认；已保留当前音轨。")
                raise ValueError("生成期间台词或音轨已改变，未替换当前音轨")
            metadata = pending.get("metadata") or {}
            if land and (metadata.get("desk_edit") or metadata.get("external_track_replacement")
                         or audio_state.enabled(project)):
                land_voicepack._set_current(store, row, pending)
            if not land:
                if pending.get("preserve_prior_audio") and current and not any(
                        entry.get("audio_id") == current["audio_id"] for entry in row["history"]):
                    row["history"].append(copy.deepcopy(current))
                boundary = air_voicepack.draft_all_boundary(project, row, item["language"])
                if metadata.get("desk_edit"):
                    changed = metadata.get("completion_observed") != (boundary if boundary["fingerprint"] else None)
                else:
                    changed = "draft_all_boundary" in metadata and metadata["draft_all_boundary"] != boundary
                if changed:
                    raise GeneratedSlotChanged("处理期间目标成品已改变，请重新确认；已保留当前音轨。")
                pending.setdefault("metadata", {})["draft_all_boundary"] = boundary
            row.update(current_audio=copy.deepcopy(pending), status="completed", last_error="")
        row.pop("pending_generated_audio", None)
        if land:
            store["revision"] += 1
            land_voicepack._save(project, store, audio_slots=(item["item_id"],))
        else:
            air_voicepack.save_air_store(project, store, language=item["language"],
                                         slot_ids=(item["item_id"],))
        return True


def generated_prior_track_matches(previous, item):
    if "replace_prior_track" not in item:
        return True
    prior = previous or {}
    if (prior.get("source_item") or prior).get("audio_id") != item["replace_prior_audio_id"]:
        prior = {}
    if "replace_prior_gain_db" in item and prior.get("gain_db", 0) != item["replace_prior_gain_db"]:
        return False
    return [prior.get("base_id", ""), prior.get("edit_revision", 0)] == item["replace_prior_track"]


def _sealed_track_record(project, item, prepared, info, base, identifier, raw_source, raw_sha, compact):
    from .audio_edits import new_edit_state
    record = copy.deepcopy(prepared)
    record.update(kind="audio_track", project_path=str(project),
        track_id=identifier, base_id=identifier, base_audio_path=str(base),
        gain_db=0.0,
        base_sha256=prepared["export_sha256"], base_specification=_spec(info),
        original_specification=_spec(info), clip_specification=_spec(info),
        audio_path=str(base), export_sha256=prepared["export_sha256"], sha256=prepared["export_sha256"],
        sample_rate=info["sample_rate"], channels=info["channels"], sample_width=info["sample_width"], encoding=info["encoding"],
        frame_count=info["frames"], duration=info["duration"],
        edit_state=new_edit_state(base), edit_revision=0, edit_manifest="", edit_history=[],
        source_item=copy.deepcopy(item), ready_status="ready", sealed_at=utc_now(),
        raw_source_path=str(raw_source), raw_source_sha256=raw_sha,
        legacy_edit_state=copy.deepcopy(item.get("edit_state")))
    if compact:
        record["audio_storage"] = compact_audio.STORAGE_MODE
        receipt = _source_adoption(project, item, prepared, base)
        if receipt is not None:
            record["source_adoption"] = receipt
    return record


@project_writer('project')
def seal_prepared_track(project, item, prepared_record, cancelled=None):
    """Adopt ready cache bytes once. Historical raw EDL stays in source_item."""
    project = Path(project).resolve()
    prepared = copy.deepcopy(prepared_record)
    item = _scope(item, prepared)
    path = _index_path(project)
    database = audio_state.enabled(project)
    with _source_guard(project, item), _publication_lock(path), _lock(path):
        key = item_export_key(item)
        store = _raw_index(project, keys={"records": (key,)})
        previous = _index_view(project, store, (key,), ())["records"].get(key)
        locked = _matching_locked_record(previous, item)
        if locked:
            validate_track_record(project, locked, item, cancelled=cancelled)
            if locked.get("preparation_id") != prepared.get("preparation_id"):
                raise ValueError("本代音轨声音已冻结；如需新的声音处理，请重新生成")
            return locked
        if not generated_prior_track_matches(previous, item):
            raise GeneratedSlotChanged("生成期间当前音轨的底稿或剪辑已改变，请重新确认；已保留当前音轨。")
        if (prepared.get("ready_status") != "ready"
                or _manual_item_scope(prepared.get("source_item", {})) != _manual_item_scope(item)):
            raise ValueError("只可采用本条已确认的音频准备结果作为底稿")
        from .audio_preparation import get_prepared_record
        latest = get_prepared_record(project, item)
        if not _same_prepared(latest, prepared):
            fields = ("preparation_id", "source_item", "source_path", "source_sha256", "audio_path",
                "export_sha256", "measurement", "settings", "settings_hash", "processing_identity", "component",
                "manual_adjustment", "manual_parameters", "manual_confirmation", "ready_status")
            changed = [field for field in fields if (latest or {}).get(field) != prepared.get(field)]
            raise ValueError("已确认准备记录发生改变，旧处理结果未替换当前底稿（字段：" + ", ".join(changed) + "）")
        _validate_source(project, prepared, item, cancelled)
        if prepared.get("source_storage") == compact_audio.STORAGE_MODE:
            cache = compact_audio.asset_path(project, prepared["export_sha256"])
            if Path(prepared["audio_path"]).resolve() != cache:
                raise ValueError("已确认共享音频准备路径不匹配")
        else:
            cache = contained_path(processing_path(project, 'cache'), prepared["audio_path"])
        if not cache.is_file() or file_hash(cache) != prepared.get("export_sha256"):
            raise ValueError("已确认音频准备缓存缺失或损坏")
        info = track_pcm_info(cache, prepared, cancelled)
        specification = prepared.get("measurement", {}).get("specification", {})
        if (prepared.get("measurement", {}).get("accepted") is not True
                or any(info.get(key) != specification.get(key) for key in
                    ("sample_rate", "channels", "sample_width", "frames"))):
            raise ValueError("准备结果未通过完整文件及规格验收")
        if prepared.get("manual_adjustment") and not prepared.get("manual_confirmation"):
            raise ValueError("手动底稿尚未逐条确认")
        identifier = uuid.uuid4().hex
        compact = compact_audio.enabled(project)
        if compact:
            base = compact_audio.adopt_asset(project, cache, prepared["export_sha256"], cancelled)
            temporary = None
        else:
            directory = contained_path(project, audio_path(project, item["speaker_id"], item.get("language") or "zh", "tracks") / identifier)
            directory.mkdir(parents=True, exist_ok=False)
            base = directory / "base.wav"
            temporary = directory / ".base.wav"
        try:
            if not compact:
                _copy_verified(cache, temporary, prepared["export_sha256"], cancelled)
            if _spec(track_pcm_info(base if compact else temporary, prepared, cancelled)) != _spec(info):
                raise ValueError("底稿复制规格校验失败")
            # Recheck adoption against both model source and the confirmed
            # preparation pointer immediately before the atomic index write.
            _validate_source(project, prepared, item, cancelled)
            if not _same_prepared(get_prepared_record(project, item), prepared):
                raise ValueError("已有较新的准备结果，旧底稿未采用")
            # 底稿换入被瞬时拒绝会留下空 track 目录并丢掉确认好的准备结果；只重试换入。
            if not compact:
                retry_on_transient_handle(lambda: os.rename(str(temporary), str(base)))
                remember_written(base, prepared["export_sha256"], previous_path=temporary)
            raw_source, raw_sha = _raw_source(project, item, Path(prepared["source_path"]))
            record = _sealed_track_record(project, item, prepared, info, base, identifier,
                                          raw_source, raw_sha, compact)
            previous_index = copy.deepcopy(store) if not database and item.get("replace_current_only") else None
            encode = lambda row: track_record_storage(project, row) if project_layout(project) == 2 else copy.deepcopy(row)
            base_ids = [identifier]
            if previous and (not item.get("replace_current_only") or item.get("preserve_prior_audio")):
                record["previous_base_id"] = previous["base_id"]
                # Preserve its latest non-destructive edit when another source
                # takes this slot. Explicit land allocation undo can rebind it.
                store["bases"][previous["base_id"]] = encode(previous)
                base_ids.append(previous["base_id"])
            record = _prepare_delivery(project, record, _project_settings(project), cancelled=cancelled)
            stored = encode(record)
            store["bases"][identifier] = stored
            store["records"][key] = stored
            store["revision"] += 1
            store["updated_at"] = utc_now()
            changed = {"records": (key,), "bases": base_ids}
            if database:
                _commit_database_track(project, item, prepared, record, store, changed, compact)
            else:
                _write_index(project, store, changed=changed)
                try:
                    if item.get("replace_current_only"):
                        finish_generated_candidate(project, item, commit=True)
                except (OSError, ValueError, KeyError):
                    _write_index(project, previous_index, changed=changed)
                    raise
                if compact:
                    try:
                        _bind_prepared_asset(project, item, prepared, record)
                    except (ValueError, OSError, TypeError, KeyError) as exc:
                        record.setdefault("warnings", []).append({"error": "音轨已采用，临时资源待保留核对：" + str(exc)})
            return copy.deepcopy(record)
        finally:
            try:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
            except OSError:
                # 清理被瞬时句柄占用不得盖掉底稿换入的真实失败。
                pass



def _commit_database_track(project, item, prepared, record, store, changed, compact):
    from .audio_preparation import _write_index as write_preparations

    path = project_record(project, "audio_preparations.json")
    with _publication_lock(path):
        if compact:
            prep, prep_changed = _prepared_asset_binding(project, item, prepared, record)
        with audio_state.transaction(project):
            _write_index(project, store, changed=changed)
            if compact:
                write_preparations(project, prep, changed=prep_changed)
            if item.get("replace_current_only"):
                finish_generated_candidate(project, item, commit=True)


def publish_locked_land_tracks(project, copies, settings, cancelled=None, *, commit_sources=None):
    """Commit copied or silent tracks under the caller's Land source guard."""
    from .audio_preparation import _read_index as read_preparations, _write_index as write_preparations
    from .project_relocation import internal_reference
    from .track_delivery_pcm import prepare_pcm

    path = _index_path(project)
    prep_path = project_record(project, "audio_preparations.json")
    with _publication_lock(path), _lock(path), _publication_lock(prep_path), _lock(prep_path), ExitStack() as staged:
        keys = [item_export_key(item) for item, _, _ in copies]
        store = _raw_index(project, keys={"records": keys})
        previous = _index_view(project, store, keys, ())["records"]
        prep_store = read_preparations(project, relocate=False, record_keys=keys, request_keys=keys,
                                       candidate_owners=keys)
        relocate = project_layout(project) == 2
        tracks = []
        base_ids, changed_candidates = [], []
        deliveries = {}
        candidates_by_key = {}
        for candidate_id, candidate in prep_store["candidates"].items():
            if candidate.get("ready_status") == "confirmation_required":
                candidates_by_key.setdefault(item_export_key(candidate["source_item"]), []).append(candidate_id)
        for key, (item, prepared, info) in zip(keys, copies):
            prior = previous.get(key)
            if _matching_locked_record(prior, item):
                raise ValueError("本代音轨已就绪，批量复制未覆盖")
            identifier = uuid.uuid4().hex
            cache = Path(prepared["audio_path"])
            compact = prepared.get("source_storage") == compact_audio.STORAGE_MODE
            base = cache
            if not compact:
                directory = audio_path(project, item["speaker_id"], item.get("language") or "zh", "tracks") / identifier
                directory.mkdir(parents=True, exist_ok=False)
                staged.callback(directory.rmdir)
                base = directory / "base.wav"
                staged.callback(base.unlink, missing_ok=True)
                _copy_verified(cache, base, prepared["export_sha256"], cancelled)
            record = _sealed_track_record(project, item, prepared, info, base, identifier,
                                          prepared["source_path"], prepared["source_sha256"], compact)
            if prior:
                record["previous_base_id"] = prior["base_id"]
                store["bases"][prior["base_id"]] = track_record_storage(project, prior) if relocate else prior
                base_ids.append(prior["base_id"])
            delivery_key = (base, prepared["export_sha256"])
            if delivery_key not in deliveries:
                deliveries[delivery_key] = prepare_pcm(project, record,
                    delivery_specification(settings, record), cancelled=cancelled)
            record.update(deliveries[delivery_key])
            stored = track_record_storage(project, record) if relocate else record
            store["records"][key] = stored
            store["bases"][identifier] = stored
            base_ids.append(identifier)
            old_prep = prep_store["records"].get(key)
            if old_prep:
                prepared["previous_preparation_id"] = old_prep.get("preparation_id")
            if compact:
                prepared.update(adopted_track_id=identifier, adopted_audio_storage=compact_audio.STORAGE_MODE,
                                original_prepared_path=internal_reference(project, cache),
                                audio_path=internal_reference(project, base))
            prep_store["records"][key] = prepared
            prep_store["requests"][key] = {
                "submission_id": prepared["preparation_submission_id"],
                "scope_hash": object_hash(_manual_item_scope(item)), "source_item": item,
                "settings_hash": prepared["settings_hash"], "state": "ready",
                "submitted_at": prepared["created_at"], "preparation_id": prepared["preparation_id"],
                "completed_at": utc_now(),
            }
            for candidate_id in candidates_by_key.get(key, ()):
                prep_store["candidates"][candidate_id].update(ready_status="superseded", superseded_by=identifier)
                changed_candidates.append(candidate_id)
            tracks.append(record)
        if cancelled and cancelled():
            raise AudioExportCancelled("已取消批量入轨")
        for index in (prep_store, store):
            index["revision"] += 1
            index["updated_at"] = utc_now()
        with audio_state.transaction(project):
            if commit_sources is not None:
                commit_sources()
            write_preparations(project, prep_store, changed={"records": keys, "requests": keys,
                                                             "candidates": changed_candidates})
            _write_index(project, store, changed={"records": keys, "bases": base_ids})
        staged.pop_all()
        return tracks

@project_writer('project')
def restore_land_track(project, item, cancelled=None):
    """Rebind an existing confirmed base after an explicit source-pointer undo."""
    if item.get("scope") != "land":
        raise ValueError("只可通过明确的陆战来源撤销恢复音轨")
    path = _index_path(project)
    with _source_guard(project, item), _publication_lock(path), _lock(path):
        key = item_export_key(item)
        store = _raw_index(project, filters={"bases": {"audio_id": item["audio_id"], "slot_id": item["item_id"]}})
        candidates = [record for record in _index_view(project, store, ())["bases"].values()
            if track_record_is_current(record, item)]
        if not candidates:
            return None  # An unfinished source has no confirmed sound to invent.
        if len(candidates) != 1:
            raise ValueError("同一来源存在多个处理基底，未猜测恢复目标")
        restored = validate_track_record(project, candidates[0], item,
            cancelled=cancelled, require_current=False)
        settings = _project_settings(project)
        if not delivery_ready(restored, settings):
            restored = _prepare_delivery(project, restored, settings, cancelled=cancelled)
        store["records"][key] = (track_record_storage(project, restored)
            if project_layout(project) == 2 else restored)
        store["revision"] += 1
        store["updated_at"] = utc_now()
        _write_index(project, store, changed={"records": (key,)})
        return copy.deepcopy(restored)


@project_writer("project")
def restore_land_tracks(project, slots_to_items, *, source_snapshot, commit_sources, cancelled=None):
    """Use the prospective slot bindings to prepare undo, then publish them together."""
    path = _index_path(project)
    with _source_guard(project, {"scope": "land"}), _publication_lock(path):
        settings = _project_settings(project)
        store = _raw_index(project, keys={})
        keys = []
        restored = {}
        for slot_id, item in slots_to_items.items():
            key = item_export_key({"scope": "land", "item_id": slot_id})
            keys.append(key)
            if not item:
                continue
            candidates = [record for record in _read_bases(project, audio_id=item["audio_id"], slot_id=slot_id)
                          if track_record_is_current(record, item)]
            if not candidates:
                continue
            if len(candidates) != 1:
                raise ValueError("同一来源存在多个处理基底，未猜测恢复目标")
            record = validate_track_record(project, candidates[0], item, cancelled=cancelled,
                                           require_current=False, _land_snapshot=source_snapshot)
            if not delivery_ready(record, settings):
                record = _prepare_delivery(project, record, settings, cancelled=cancelled)
            restored[slot_id] = record
            store["records"][key] = (track_record_storage(project, record)
                if project_layout(project) == 2 else record)
        if cancelled and cancelled():
            raise AudioExportCancelled("已取消撤销音轨")
        store["revision"] += 1
        store["updated_at"] = utc_now()
        with audio_state.transaction(project):
            commit_sources()
            _write_index(project, store, changed={"records": keys})
        return restored


@project_writer('project')
def commit_track_edit(project, item, track, operation, selection=None, cancelled=None):
    """Render a new clip from immutable base spans and commit with revision CAS."""
    project = Path(project).resolve()
    frozen = copy.deepcopy(track)
    item = _scope(item, frozen)
    sources = {frozen["base_audio_path"]: frozen["base_sha256"],
               frozen["audio_path"]: frozen["export_sha256"]}
    source_tokens = {path: file_token(path) for path in sources}
    validate_track_record(project, frozen, item, cancelled=cancelled)
    from .audio_edits import (keep_selection, remove_selection, undo_edit, redo_edit,
        restore_original, trim_silence_range, write_edit_wave)
    actions = {"keep": keep_selection, "trim_silence": keep_selection, "remove": remove_selection, "undo": undo_edit,
        "redo": redo_edit, "restore": restore_original, "restore_original": restore_original}
    if operation not in actions:
        raise ValueError("未知音轨编辑操作：" + str(operation))
    if operation == "trim_silence":
        selection = trim_silence_range(frozen["audio_path"])
        if selection is None:
            # No edit, no new delivery, undo entry or index write.
            return frozen
    if operation in ("keep", "remove", "trim_silence"):
        if not isinstance(selection, (list, tuple)) or len(selection) != 2:
            raise ValueError("音轨裁剪需要有效的开始、结束帧")
        state = actions[operation](frozen["edit_state"], *selection)
    else:
        state = actions[operation](frozen["edit_state"])
    if state == frozen["edit_state"]:
        return validate_track_record(project, frozen, item, cancelled=cancelled)
    compact = _compact_record(project, frozen)
    directory = clip_directory(project, frozen)
    identifier = uuid.uuid4().hex
    clip = (compact_audio.clip_path(project, frozen["base_sha256"], state) if compact else
        contained_path(directory, directory / (identifier + ".wav")))
    if state["segments"] == [[0, state["original_frames"]]]:
        # Undo/restore can reuse the full base byte for byte, including RIFF metadata.
        clip = Path(frozen["base_audio_path"])
        digest = frozen["base_sha256"]
        edit_manifest = ""
    else:
        if cancelled and cancelled():
            raise AudioExportCancelled("音轨裁剪已取消")
        if compact:
            # Span-addressed cache is independent of undo/redo history and slot.
            # Cache hits still prove the exact original, spans and output bytes.
            manifest = clip.with_suffix(".edit.json")
            with _publication_lock(clip):
                if clip.exists() or manifest.exists():
                    if not clip.is_file():
                        # A manifest without its audio is not proof of the bytes;
                        # silently re-rendering would hide lost user results.
                        raise ValueError(
                            "剪辑缓存音频已丢失（仅剩编辑清单 %s），不会重新处理原音频；"
                            "请恢复原始音频或重新执行裁剪" % manifest)
                    if not manifest.is_file():
                        raise ValueError("剪辑缓存清单缺失，无法核对缓存音频；未重新处理原音频")
                    saved = read_json(manifest)
                    if (saved.get("original_sha256") != frozen["base_sha256"]
                            or saved.get("edit_state", {}).get("segments") != state["segments"]
                            or (saved.get("owner", {}).get("audio_storage") != compact_audio.STORAGE_MODE
                                and not _migrated_clip(project, clip, saved.get("output", {}).get("sha256")))
                            or file_hash(clip) != saved.get("output", {}).get("sha256")):
                        raise ValueError("剪辑缓存内容或归属改变，未覆盖或重新处理声音")
                    rendered = {"sha256": saved["output"]["sha256"], "manifest_path": str(manifest)}
                else:
                    rendered = write_edit_wave(frozen["base_audio_path"], state, clip,
                        owner={"kind": "audio_track_cache", "project_id": frozen.get("project_id", ""),
                            "audio_storage": compact_audio.STORAGE_MODE})
        else:
            rendered = write_edit_wave(frozen["base_audio_path"], state, clip,
                owner={"kind": "audio_track", "project_id": frozen.get("project_id", ""),
                    "base_id": frozen["base_id"], "track_id": frozen["track_id"]})
        digest, edit_manifest = rendered["sha256"], rendered["manifest_path"]
    info = track_pcm_info(clip, frozen, cancelled)
    record = copy.deepcopy(frozen)
    record.update(audio_path=str(clip), export_sha256=digest, sha256=digest,
        edit_state=state, edit_revision=frozen["edit_revision"] + 1,
        edit_manifest=edit_manifest, clip_specification=_spec(info),
        frame_count=info["frames"], duration=info["duration"], updated_at=utc_now())
    record.setdefault("edit_history", []).append({"edit_revision": record["edit_revision"],
        "operation": operation, "selection": list(selection) if selection is not None else None,
        **({"parameter_only": True} if compact else {"audio_path": str(clip)}),
        "sha256": digest, "segments": copy.deepcopy(state["segments"]), "created_at": utc_now()})
    path = _index_path(project)
    key = item_export_key(item)
    settings = _project_settings(project)
    while True:
        record = _prepare_delivery(project, record, settings, cancelled=cancelled)
        with _source_guard(project, item), _publication_lock(path), _lock(path):
            store = _raw_index(project, keys={"records": (key,), "bases": (frozen["base_id"],)})
            if cancelled and cancelled():
                raise AudioExportCancelled("音轨裁剪已取消")
            if any((file_token(src) != token if token is not None else file_hash(src) != sources[src])
                   for src, token in source_tokens.items()):
                raise ValueError("音轨底稿或裁剪文件在编辑期间改变，已保留上一版")
            if item.get("scope") == "land" or item.get("trigger_id"):
                _check_current_slot(project, item, frozen)
            validate_track_record(project, frozen, item, cancelled=cancelled, verify_file=False,
                                  _index=store, _verify_source=False)
            # A concurrent fader move belongs to the same base and survives this trim.
            latest = store["records"][key]
            if "gain_db" in latest:
                record["gain_db"] = latest["gain_db"]
            settings = _project_settings(project)
            if record.get("delivery_specification") != delivery_specification(settings, record):
                # Reuse the rendered edit. Only the new fader/format needs work,
                # always outside the source, publication and index locks.
                continue
            if not delivery_ready(record, settings):
                raise ValueError("音轨交付文件已改变，未提交裁剪")
            store["records"][key] = (track_record_storage(project, record)
                if project_layout(project) == 2 else record)
            changed = {"records": (key,)}
            if compact and clip != Path(frozen["base_audio_path"]):
                from .project_relocation import internal_reference
                store.setdefault("render_cache", {})[clip.stem] = {"storage": compact_audio.STORAGE_MODE,
                    "cache_key": clip.stem, "path": internal_reference(project, clip),
                    "manifest": internal_reference(project, edit_manifest), "sha256": digest,
                    "manifest_sha256": file_hash(edit_manifest), "size": clip.stat().st_size,
                    "base_sha256": frozen["base_sha256"], "task_id": item["task_id"], "created_at": utc_now()}
                changed["render_cache"] = (clip.stem,)
            store["revision"] += 1
            store["updated_at"] = utc_now()
            _write_index(project, store, changed=changed)
            return copy.deepcopy(record)


def _publication_input(path, loader, snapshots):
    if snapshots is None:
        return loader(path)
    before = file_token(path)
    previous = snapshots.get(path)
    if before is not None and previous and previous[0] == before:
        return previous[1]
    value = loader(path)
    if before is not None:
        if file_token(path) != before:
            raise ValueError("导出时项目记录已变化，未发布：" + str(path))
        snapshots[path] = (before, value)
    return value


def _delivery_slots(project, item, slot_ids):
    if item.get("scope") == "land":
        from .land_voicepack import _project, _read
        root, identity = _project(project, item["project_id"])
        slots = _read(root, identity, project_audio_paths=False, active_slots=False,
                      audio_slots=slot_ids, slot_keys=slot_ids, source_keys=(), latest_undo=0)
        rows = slots["items"]
    else:
        from .air_voicepack import load_air_store
        language = item.get("language") or "zh"
        slots = load_air_store(project, language=language, slot_ids=slot_ids)
        rows = slots["languages"].get(language, {}).get("items", {})
    return slots, rows


def _check_current_slot(project, item, track, snapshots=None):
    if audio_state.enabled(project):
        slots, rows = _delivery_slots(project, item, (item["item_id"],))
    elif item.get("scope") == "land":
        from .land_voicepack import STORE_NAME
        slots = _publication_input(project_record(project, STORE_NAME), read_json, snapshots)
        rows = slots["items"]
    else:
        from .air_voicepack import STORE_NAME
        slots = _publication_input(project_record(project, STORE_NAME), read_json, snapshots)
        rows = slots["languages"].get(item.get("language") or "zh", {}).get("items", {})
    _check_slot_revision(slots, rows, item, track)


def _check_slot_revision(slots, rows, item, track):
    current = (rows.get(item["item_id"]) or {}).get("current_audio") or {}
    if (slots.get("project_id") != track.get("project_id") or not current
            or any(current.get(k) != item.get(k) for k in ("audio_id", "sha256", "speaker_id", "task_id"))):
        raise ValueError("槽位的当前音频已改变，旧结果未发布")


def _check_delivery_revision(latest, item, track):
    if (not track_record_is_current(latest, item)
            or any(latest.get(key) != track.get(key) for key in
                   ("track_id", "base_id", "audio_path", "base_audio_path", "edit_revision",
                    "export_sha256", "clip_specification"))
            or latest.get("gain_db", 0) != track.get("gain_db", 0)):
        raise ValueError("在轨音频、裁剪或音量已改变，旧导出未发布")
    if (latest.get("delivery_path") and
            (latest["delivery_path"] != track.get("delivery_path")
             or latest.get("delivery_specification") != track.get("delivery_specification"))):
        raise ValueError("在轨 WAV 已更新，未发布上一版音频")


@contextmanager
def track_publication_guard(project, item, track, cancelled=None, *, direct_track_export=False, snapshots=None):
    """Hold the slot and track revision stable until the target is committed."""
    project = Path(project).resolve()
    with _source_guard(project, item), _publication_lock(_index_path(project)), _lock(_index_path(project)):
        if direct_track_export:
            if cancelled and cancelled():
                raise AudioExportCancelled("导出已取消")
            _check_current_slot(project, item, track, snapshots)
            key = item_export_key(item)
            if audio_state.enabled(project):
                index = _raw_index(project, keys={"records": (key,)})
            else:
                index = _publication_input(_index_path(project), read_audio_track_index, snapshots)
            _check_delivery_revision(_index_view(project, index, (key,), ())["records"].get(key), item, track)
        else:
            validate_track_record(project, track, item, cancelled=cancelled, check_gain=True)
        yield


@contextmanager
def delivery_batch_guard(project, items):
    """One locked revision view for a bounded group of ready air or land tracks."""
    first = items[0]
    slot_ids = tuple(item["item_id"] for item in items)
    with _source_guard(project, first), _publication_lock(_index_path(project)), _lock(_index_path(project)):
        slots, rows = _delivery_slots(project, first, slot_ids)
        keys = tuple(item_export_key(item) for item in items)
        index = _raw_index(project, keys={"records": keys})
        tracks = _index_view(project, index, keys, ())["records"]

        def check(item, track):
            _check_slot_revision(slots, rows, item, track)
            _check_delivery_revision(tracks.get(item_export_key(item)), item, track)
        yield check


@project_writer('project')
def render_track_delivery(project, item, track, settings, ffmpeg_path, *,
                          work_directory, cancelled=None, direct_track_export=False):
    if not direct_track_export:
        validate_track_record(project, track, item, cancelled=cancelled, check_gain=True)
    from .track_delivery_pcm import delivery_frames, pcm_paths
    specification = delivery_specification(settings, track)
    gain_source, final = pcm_paths(project, track, specification)
    clip = Path(track["audio_path"])
    legacy_clip = not track.get("delivery_path") and final == clip and clip.is_file()
    if not legacy_clip and (not delivery_ready(track, settings)
            or final != Path(track["delivery_path"]) or gain_source != Path(track["gain_source_path"])):
        raise ValueError("最新在轨 WAV 尚未就绪，未导出上一版音频")
    if cancelled and cancelled():
        raise AudioExportCancelled("导出已取消")
    same = final == clip
    if not same and delivery_frames(final, track["clip_specification"], specification) != track["delivery_frames"]:
        raise ValueError("交付缓存帧数与当前音轨不一致，未导出")
    return {"path": str(final), "sample_rate": specification["sample_rate"],
        "channels": specification["channels"], "sample_width": specification["sample_width"],
        "sha256": track["export_sha256"] if same else None,
        "delivery_specification": specification, "native_specification": track["clip_specification"],
        "reused_clip_bytes": same, "measurement": {}, "conversion_component": None,
        "conversion_component_sha256": None,
        "track_id": track["track_id"], "base_id": track["base_id"], "edit_revision": track["edit_revision"],
        "current_clip_sha256": track["export_sha256"], "current_clip_audio_path": track["audio_path"]}


@project_writer('project_path')
def publish_track_items(items, destination, *, project_path, speaker_id, task_id,
                        project_id="", settings, ffmpeg_path=None, selected_item_ids=None,
                        protected_paths=(), cancelled=None, progress=None, replace_existing=False,
                        expected_targets=None, publication_guard=None, track_records=None,
                        direct_track_export=False, **unused):
    from .audio_export import export_audio_items
    rows = [_scope(item, {"speaker_id": speaker_id, "task_id": task_id}) for item in copy.deepcopy(items)]
    if isinstance(track_records, (list, tuple)):
        track_records = {record["item_id"]: record for record in track_records}
    if track_records is None:
        selected = read_selected_tracks(project_path, (item_export_key(item) for item in rows))
        snapshots = {}
        for item in rows:
            record = selected.get(item_export_key(item))
            snapshots[item["item_id"]] = record if track_record_is_current(record, item) else None
    else:
        snapshots = copy.deepcopy(track_records)
    return export_audio_items(rows, destination, project_path=project_path, project_id=project_id,
        speaker_id=speaker_id, task_id=task_id, settings=settings, ffmpeg_path=ffmpeg_path,
        selected_item_ids=selected_item_ids, protected_paths=protected_paths, cancelled=cancelled,
        progress=progress, replace_existing=replace_existing, expected_targets=expected_targets,
        publication_guard=publication_guard, track_records=snapshots, direct_track_export=direct_track_export)
