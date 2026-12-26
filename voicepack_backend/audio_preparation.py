"""Project-owned processed audio readiness, separate from public exports.

Preparation uses the existing export worker and processors. Publishing reuses
the exact verified bytes and the existing protected publication transaction.
"""
from voicepack_backend.project_paths import speaker_path, generated_root, processing_path, audio_path, lyrics_directory
from voicepack_backend.project_access import project_writer
from voicepack_backend.project_paths import project_record
import copy
import uuid
from contextlib import nullcontext
from pathlib import Path

from . import audio_state
from .audio_export import (AudioExportCancelled, _check_current_source,
    _check_manual_confirmation, _lock, _manual_item_scope, _publication_lock,
    build_manual_confirmation, export_audio_items, export_record_is_current,
    item_export_key, _item_source_guard)
from .audio_processing import (component_identity, pcm_info, processing_settings,
    settings_hash, ProcessingCancelled)
from .storage import contained_path, object_hash, read_json, utc_now, write_json
from .audio_io import file_hash


def _index_path(project):
    return project_record(project, "audio_preparations.json")


def _read_json_index(project):
    path = _index_path(project)
    if not path.is_file():
        return {"schema_version": 1, "revision": 0, "records": {}, "requests": {}, "candidates": {}}
    value = read_json(path)
    if (value.get("schema_version") != 1 or not isinstance(value.get("records"), dict)
            or not isinstance(value.get("requests", {}), dict)
            or not isinstance(value.get("candidates", {}), dict)):
        raise ValueError("音频准备记录格式无效，原文件未修改")
    value.setdefault("requests", {})
    value.setdefault("candidates", {})
    if (type(value.get("revision")) is not int or value["revision"] < 0 or
            any(not isinstance(row, dict) for mapping in (value["records"], value["requests"], value["candidates"])
                for row in mapping.values())):
        raise ValueError("音频准备记录修订或条目无效，原文件未修改")
    return value


def _read_index(project, *, relocate=True, record_keys=None, request_keys=None,
                candidate_keys=None, candidate_owners=None):
    if audio_state.enabled(project):
        selections = {name: entry for name, entry in (
            ("records", record_keys), ("requests", request_keys), ("candidates", candidate_keys)
        ) if entry is not None}
        owners = {"candidates": candidate_owners} if candidate_owners is not None else None
        value = audio_state.read_index(project, "preparations", keys=selections or None, owners=owners)
    else:
        value = _read_json_index(project)
    from .project_paths import project_layout
    if relocate and project_layout(project) == 2:
        from .project_relocation import preparation_record_view, project_path_context
        # 三份映射的每个条目都要投影 5 个地址字段；整批共用一份描述符/迁移证明快照，
        # 读完回验（与第六批 A2 同一口径，校验项不减）。
        context = project_path_context(project)
        for name in ("records", "requests", "candidates"):
            value[name] = {key: preparation_record_view(project, row, _context=context)
                           for key, row in value[name].items()}
        context.verify_unchanged()
    return value


def _write_index(project, store, *, changed):
    if not audio_state.enabled(project):
        write_json(_index_path(project), store)
        return
    from .project_paths import project_layout
    from .project_relocation import internal_reference

    if project_layout(project) != 2:
        audio_state.write_index(project, "preparations", store, changed=changed)
        return
    # Keep the original source item and manual confirmation as frozen evidence.
    # Only outer operational paths are relocated, as in preparation_record_view.
    root = Path(project).resolve()
    value = {name: data for name, data in store.items() if name not in ("records", "requests", "candidates")}
    for name, keys in changed.items():
        value[name] = {}
        for key in keys:
            row = store[name].get(key)
            if row is None:
                continue
            row = dict(row)
            for field in ("audio_path", "source_path", "original_path", "manifest_path", "job_manifest_path"):
                if row.get(field) and Path(row[field]).is_absolute():
                    row[field] = internal_reference(root, row[field])
            if row.get("project_path"):
                row["project_path"] = "."
            value[name][key] = row
    audio_state.write_index(project, "preparations", value, changed=changed)


def read_prepared_records(project_path, recover_interrupted=False):
    path = _index_path(project_path)
    with _lock(path):
        store = copy.deepcopy(_read_index(project_path))
    if recover_interrupted:
        # Used while reopening a project. The application coordinator remains
        # authoritative for jobs which are actually alive in this process.
        for request in store["requests"].values():
            if request.get("state") == "preparing":
                request.update(state="pending", previous_state="preparing",
                    reason="上次音频准备尚未完成，可继续准备；未自动重新运行")
    return store


def get_prepared_record(project_path, item, speaker_id="", task_id=""):
    key = item_export_key(item, speaker_id, task_id)
    with _lock(_index_path(project_path)):
        row = _read_index(project_path, relocate=False, record_keys=(key,))["records"].get(key)
        if row is not None:
            from .project_paths import project_layout
            if project_layout(project_path) == 2:
                from .project_relocation import preparation_record_view
                return preparation_record_view(project_path, row)
        return copy.deepcopy(row)


def get_preparation_request(project_path, item, speaker_id="", task_id="", recover_interrupted=False):
    """Read one durable preparation status without scheduling or touching audio."""
    key = item_export_key(item, speaker_id, task_id)
    with _lock(_index_path(project_path)):
        row = _read_index(project_path, relocate=False, request_keys=(key,))["requests"].get(key)
        if row is None:
            return None
        from .project_paths import project_layout
        if project_layout(project_path) == 2:
            from .project_relocation import preparation_record_view
            row = preparation_record_view(project_path, row)
        else:
            row = copy.deepcopy(row)
    if recover_interrupted and row.get("state") == "preparing":
        row.update(state="pending", previous_state="preparing",
                   reason="上次音频准备尚未完成，可继续准备；未自动重新运行")
    return row


def air_generation_recoveries(project, project_id, language, rows, speaker_id):
    """Latest preparation per slot, including older versions that dropped the row pointer."""
    from .audio_io import cached_value
    from .project_relocation import audio_item_view, project_path_context

    path = _index_path(project)
    if not rows or not project_record(project, "audio_export_remedies.json").is_file():
        return {}
    migrated = audio_state.enabled(project)
    if not migrated and not path.is_file():
        return {}

    def pending_requests(store):
        pending = {}
        for key, request in store.get("requests", {}).items():
            if not key.startswith("air:") or request.get("state") == "ready":
                continue
            item = request.get("source_item") or {}
            if item.get("replace_current_only") is not True:
                continue
            failure = request.get("recovery_failure") or request.get("failure") or {}
            failure_id = failure.get("failure_id")
            if not failure_id and request.get("state") == "confirmation_required":
                prepared = store.get("candidates", {}).get(request.get("preparation_id")) or {}
                failure_id = prepared.get("manual_failure_id")
            if failure_id and (failure.get("remediable") is True or request.get("state") == "confirmation_required"):
                pending[key] = {"failure_id": failure_id, "item": item, "detail": failure.get("error") or "",
                                "preparation_id": request.get("preparation_id") or ""}
        return pending

    with _lock(path):
        if migrated:
            keys = tuple(item_export_key({"language": language, "trigger_id": slot}) for slot in rows)
            store = _read_index(project, relocate=False, request_keys=keys)
            candidate_ids = {request["preparation_id"] for request in store["requests"].values()
                             if request.get("state") == "confirmation_required" and request.get("preparation_id")}
            if candidate_ids:
                store["candidates"] = _read_index(project, relocate=False, candidate_keys=candidate_ids)["candidates"]
            entries = pending_requests(store)
        else:
            entries = cached_value(path, "air_generation_recoveries", lambda: pending_requests(read_json(path)))
    result = {}
    relocation = None
    tracks = None
    for key, entry in entries.items():
        item = entry["item"]
        item_id = item.get("item_id")
        row = rows.get(item_id)
        if (not row or key != item_export_key(item) or item.get("language") != language
                or item.get("project_id") != project_id or item.get("speaker_id") != speaker_id
                or item.get("text_revision") != row.get("text_revision") or item.get("text") != row.get("text")
                or item.get("replace_prior_audio_id") != (row.get("current_audio") or {}).get("audio_id", "")):
            continue
        candidate = row.get("pending_generated_audio")
        if candidate and _manual_item_scope(candidate) != _manual_item_scope(item):
            continue
        if "replace_prior_track" in item and item.get("replace_prior_audio_id"):
            from .audio_tracks import generated_prior_track_matches, read_selected_tracks
            if tracks is None:
                tracks = read_selected_tracks(project, tuple(entries))
            if not generated_prior_track_matches(tracks.get(key), item):
                continue
        if relocation is None:
            relocation = project_path_context(project)
        source = audio_item_view(project, item, _context=relocation)
        if Path(source.get("audio_path") or "").is_file():
            result[item_id] = dict(entry, item=source)
    if relocation is not None:
        relocation.verify_unchanged()
    return result


def air_recovery_view(entry):
    if not entry:
        return {}
    item = entry["item"]
    return {key: entry[key] for key in ("failure_id", "preparation_id", "detail")} | {
        "speaker_id": item["speaker_id"], "task_id": item["task_id"],
        "source_identity": {field: item.get(field) for field in
                            ("project_id", "speaker_id", "item_id", "audio_id", "source_id",
                             "task_id", "sha256", "text_revision")}}


def _current_settings(project, settings):
    # A generation owns its submitted settings. Saving preferences while it
    # runs only affects subsequent generations, never this frozen request.
    processing_settings(settings)


def _scope(item, speaker_id, task_id):
    item = copy.deepcopy(item)
    item.setdefault("speaker_id", speaker_id)
    item.setdefault("task_id", task_id)
    return item


def prepared_record_is_current(record, item, settings=None, verify_file=False):
    """Cheap row check; complete disk/ownership checks run on the worker."""
    if record and record.get("kind") == "audio_track":
        from .audio_tracks import track_record_is_current
        return track_record_is_current(record, item, verify_file=verify_file)
    return bool(record and record.get("ready_status") == "ready" and
        export_record_is_current(record, item, settings, verify_file=verify_file))


def validate_prepared_record(project_path, record, item, settings, ffmpeg_path, *,
                             cancelled=None, work_directory=None, remeasure=False,
                             require_ready=True):
    project = Path(project_path).resolve()
    if record.get("adopted_track_id"):
        from .audio_tracks import get_locked_track_record, validate_track_record
        from .compact_audio_storage import STORAGE_MODE
        locked = get_locked_track_record(project, item)
        if (record.get("adopted_audio_storage") != STORAGE_MODE or not locked
                or locked["base_id"] != record["adopted_track_id"]
                or locked["preparation_id"] != record.get("preparation_id")
                or locked["base_sha256"] != record.get("export_sha256")
                or Path(locked["base_audio_path"]).resolve() != Path(record["audio_path"]).resolve()):
            raise ValueError("已采用的准备记录与不可变音轨资产不一致")
        validate_track_record(project, locked, item, cancelled=cancelled)
        return copy.deepcopy(record)
    if record.get("land_locked_source"):
        from .land_audio import validate_locked_prepared
        return validate_locked_prepared(project, record, item, settings, ffmpeg_path,
            cancelled=cancelled, work_directory=work_directory, remeasure=remeasure,
            require_ready=require_ready)
    if cancelled and cancelled():
        raise AudioExportCancelled("音频准备或发布已取消")
    if require_ready and record.get("ready_status") != "ready":
        raise ValueError("当前音频处理效果尚未确认")
    _current_settings(project, settings)
    if not export_record_is_current(record, item, settings, verify_file=True):
        raise ValueError("准备音频、源修订、处理设置或算法已改变，请重新准备")
    if _manual_item_scope(record.get("source_item", {})) != _manual_item_scope(item):
        raise ValueError("准备结果的条目、来源或编辑记录不匹配")
    component = component_identity(ffmpeg_path)
    if record.get("component", {}).get("sha256") != component["sha256"] or file_hash(ffmpeg_path) != component["sha256"]:
        raise ValueError("音频处理组件已改变，请重新准备")
    source = contained_path(project, record["source_path"])
    _check_current_source(project, item, source, record["source_sha256"], None)
    audio = contained_path(processing_path(project, 'cache'), record["audio_path"])
    info = pcm_info(audio, cancelled=cancelled)
    if info["encoding"] != settings.get("encoding", "pcm_s16le"):
        raise ValueError("准备音频的实际编码与设置不一致")
    spec = record.get("measurement", {}).get("specification", {})
    for key in ("sample_rate", "channels", "frames", "sample_width"):
        if info.get(key) != spec.get(key):
            raise ValueError("准备音频的实际规格与已验证记录不一致：" + key)
    if record.get("measurement", {}).get("accepted") is not True:
        raise ValueError("准备结果未通过实际文件及真峰值验收")
    if require_ready:
        latest = get_prepared_record(project, item)
        if not latest or latest.get("preparation_id") != record.get("preparation_id") or latest.get("ready_status") != "ready":
            raise ValueError("本条已有新的准备结果，旧异步发布未覆盖它")
        for field in ("source_item", "source_sha256", "audio_path", "export_sha256", "measurement",
                "settings_hash", "processing_identity", "manual_parameters", "manual_confirmation", "component"):
            if latest.get(field) != record.get(field):
                raise ValueError("准备结果快照与项目已确认记录不一致：" + field)
    if remeasure:
        if work_directory is None:
            raise ValueError("准备结果复测需要任务私有日志目录")
        from .manual_audio_processing import _scan, manual_identity
        work = contained_path(processing_path(project, ''), work_directory)
        work.mkdir(parents=True, exist_ok=True)
        measured = _scan(audio, work, "prepared_final", processing_settings(settings),
            Path(ffmpeg_path), cancelled, manual_identity()["policy"])
        if ((record.get("manual_adjustment") or settings.get("loudness_enabled", True)) and
                measured["true_peak_dbtp"] > processing_settings(settings)["max_true_peak_dbtp"]):
            raise ValueError("准备音频最终真峰值复测超限，未发布")
        write_json(work / "measurement.json", {"reused_prepared_audio": True,
            "preparation_id": record["preparation_id"], "specification": info, **measured})
    return copy.deepcopy(record)


def _reserve(project, items, settings, speaker_id, task_id, submission, manual_failure_id=None,
             *, reuse_parameters=None):
    path = _index_path(project)
    items = [_scope(item, speaker_id, task_id) for item in items]
    keys = [item_export_key(item) for item in items]
    with _publication_lock(path), _lock(path):
        relocate = reuse_parameters is not None or any(item.get("scope") != "land" for item in items)
        store = _read_index(project, relocate=relocate, request_keys=keys)
        if audio_state.enabled(project) and (manual_failure_id or reuse_parameters is not None):
            candidate_ids = {row["preparation_id"] for row in store["requests"].values()
                             if row.get("preparation_id")}
            store["candidates"] = _read_index(project, relocate=relocate,
                                               candidate_keys=candidate_ids)["candidates"]
        _current_settings(project, settings)
        for key, item in zip(keys, items):
            previous = store["requests"].get(key, {})
            scope_hash = object_hash(_manual_item_scope(item))
            recovery = None
            if (manual_failure_id and item.get("trigger_id") and item.get("scope") != "land"
                    and item.get("replace_current_only")):
                failure = previous.get("recovery_failure") or previous.get("failure") or {}
                earlier_preview = store["candidates"].get(previous.get("preparation_id")) or {}
                expected_id = failure.get("failure_id") or earlier_preview.get("manual_failure_id")
                if (previous.get("state") == "ready" or expected_id != manual_failure_id
                        or previous.get("scope_hash") != scope_hash):
                    raise ValueError("该槽位的待确认音频已变化，旧试听未覆盖新的处理请求")
                recovery = {"failure_id": manual_failure_id, "remediable": True, "error": failure.get("error", "")}
            if (len(items) == 1 and reuse_parameters is not None
                    and previous.get("state") == "confirmation_required"
                    and previous.get("scope_hash") == scope_hash):
                candidate = store["candidates"].get(previous.get("preparation_id")) or {}
                if (candidate.get("ready_status") == "confirmation_required"
                        and candidate.get("preparation_id") == previous.get("preparation_id")
                        and candidate.get("manual_failure_id") == manual_failure_id
                        and candidate.get("manual_parameters") == reuse_parameters
                        and candidate.get("settings_hash") == settings_hash(settings)):
                    return candidate
            store["requests"][key] = {"submission_id": submission,
                "scope_hash": scope_hash,
                "source_item": copy.deepcopy(item), "settings_hash": settings_hash(settings),
                "state": "preparing", "submitted_at": utc_now()}
            if recovery:
                store["requests"][key]["recovery_failure"] = recovery
        store["revision"] += 1
        _write_index(project, store, changed={"requests": keys})


def _register(project, record, item, submission, settings, cancelled=None):
    path = _index_path(project)
    # Same order as formal publication: current air revision before the index.
    # Never wait for an air edit while holding the preparation index lock.
    source_guard = _item_source_guard(project, item)
    with source_guard, _publication_lock(path), _lock(path):
        key = item_export_key(item)
        store = _read_index(project, relocate=item.get("scope") != "land",
                            record_keys=(key,), request_keys=(key,))
        if store["requests"].get(key, {}).get("submission_id") != submission:
            raise ValueError("已有较新的音频准备请求，旧异步结果未覆盖当前记录")
        _current_settings(project, settings)
        _check_current_source(project, item, Path(record["source_path"]), record["source_sha256"], None)
        validate_prepared_record(project, record, item, settings, record["component"]["path"],
            cancelled=cancelled, require_ready=False)
        previous = store["records"].get(key)
        if previous:
            record["previous_preparation_id"] = previous.get("preparation_id")
        if record["ready_status"] == "confirmation_required":
            store["candidates"][record["preparation_id"]] = copy.deepcopy(record)
            # Merely auditioning another manual setting must not erase the
            # already-confirmed track. Commit its pointer only on confirmation.
            if not previous or previous.get("ready_status") != "ready":
                store["records"][key] = copy.deepcopy(record)
        else:
            store["records"][key] = copy.deepcopy(record)
        store["requests"][key].update(state=record["ready_status"],
            preparation_id=record["preparation_id"], completed_at=utc_now())
        store["revision"] += 1
        store["updated_at"] = utc_now()
        changed = {"records": (key,), "requests": (key,)}
        if record["ready_status"] == "confirmation_required":
            changed["candidates"] = (record["preparation_id"],)
        _write_index(project, store, changed=changed)


def _request_state(project, item, submission, state, *, failure=None, reason="", preparation_id=None):
    """Completion of an old worker cannot replace a newer row's status."""
    path = _index_path(project)
    with _publication_lock(path), _lock(path):
        key = item_export_key(item)
        store = _read_index(project, relocate=item.get("scope") != "land", request_keys=(key,))
        request = store["requests"].get(key)
        if not request or request.get("submission_id") != submission:
            return
        request.update(state=state, updated_at=utc_now())
        if failure is not None:
            request["failure"] = copy.deepcopy(failure)
        if reason:
            request["reason"] = reason
        if preparation_id:
            request["preparation_id"] = preparation_id
        store["revision"] += 1
        _write_index(project, store, changed={"requests": (key,)})


@project_writer('project_path')
def prepare_audio_items(items, *, project_path, speaker_id, task_id, project_id="",
                        settings, ffmpeg_path=None, protected_paths=(), cancelled=None,
                        progress=None, manual_parameters=None, manual_failure_id=None,
                        selected_item_ids=None, processing_policy=None, processed_candidate=None,
                        slot_manual_preview=False):
    """Prepare/cache without publishing. Manual results await explicit consent."""
    project = Path(project_path).resolve()
    if ffmpeg_path is None:
        from .tool_paths import get_tool_paths
        ffmpeg_path = get_tool_paths().export_ffmpeg
    selected = None if selected_item_ids is None else set(selected_item_ids)
    items = [_scope(item, speaker_id, task_id) for item in copy.deepcopy(items)
        if item.get("status") == "succeeded" and (selected is None or item.get("item_id") in selected)]
    if not items:
        raise ValueError("没有可准备的已验证生成音频")
    submission = uuid.uuid4().hex
    cached = _reserve(project, items, settings, speaker_id, task_id, submission, manual_failure_id,
        reuse_parameters=manual_parameters if slot_manual_preview and manual_failure_id else None)
    result = {"schema_version": 1, "preparation_submission_id": submission,
        "project_id": project_id, "project_path": str(project), "purpose": "prepare", "preview": True,
        "items": [], "failures": [], "warnings": [], "cancelled": False,
        "stats": {"selected": len(items), "prepared": 0, "ready": 0, "exported": 0, "failed": 0}}
    if cached:
        try:
            if processing_policy is not None and cached.get("processing_identity") != processing_policy:
                raise ValueError("试听的处理参数已经改变")
            with _item_source_guard(project, items[0]):
                record = validate_prepared_record(project, cached, items[0], settings, ffmpeg_path,
                    cancelled=cancelled, require_ready=False)
        except (AudioExportCancelled, ProcessingCancelled):
            raise
        except (OSError, ValueError, KeyError, TypeError):
            # A missing or outdated preview is regenerated through the normal source checks.
            _reserve(project, items, settings, speaker_id, task_id, submission, manual_failure_id)
        else:
            record["preparation_cache_hit"] = True
            result.update(items=[record], completed_at=utc_now())
            if record.get("preparation_submission_id"):
                result["preparation_submission_id"] = record["preparation_submission_id"]
            result["stats"].update(prepared=1, unprocessed=0)
            if progress:
                progress(1, 1)
            return result
    for number, item in enumerate(items, 1):
        locked = None
        if cancelled and cancelled():
            result["cancelled"] = True
            break
        try:
            from .audio_tracks import get_locked_track_record, validate_track_record, seal_prepared_track
            locked = get_locked_track_record(project, item)
            if locked:
                validate_track_record(project, locked, item, cancelled=cancelled)
                if manual_parameters is not None:
                    raise ValueError("本音轨已完成声音处理；如需改变声音，请重新生成")
                result["items"].append(locked)
                result["stats"]["prepared"] += 1
                result["stats"]["ready"] += 1
                locked["preparation_cache_hit"] = True
                _request_state(project, item, submission, "ready", preparation_id=locked["preparation_id"])
                continue
            if len(items) > 1 and not item.get("filename"):
                raise ValueError("批量准备需明确每条导出文件名，避免逐项默认编号冲突")
            previous = get_prepared_record(project, item)
            if (previous and previous.get("ready_status") == "ready" and
                    _manual_item_scope(previous.get("source_item", {})) == _manual_item_scope(item)):
                # A legacy ready result is already a confirmed sound. Adopt its
                # exact bytes, or report a damaged lock; never repair it with DSP.
                locked = previous
                record = seal_prepared_track(project, item, previous, cancelled=cancelled)
                if manual_parameters is not None:
                    raise ValueError("本音轨已完成声音处理；如需改变声音，请重新生成")
                record["preparation_cache_hit"] = True
                _request_state(project, item, submission, "ready", preparation_id=record["preparation_id"])
            else:
                if processing_policy is not None:
                    if manual_parameters is not None:
                        from .manual_audio_processing import manual_identity
                        current_policy = manual_identity(encoding=settings.get("encoding", "pcm_s16le"))
                    else:
                        from .audio_processing import processing_identity
                        current_policy = processing_identity(automatic_prepare=True)
                    if processing_policy != current_policy:
                        raise ValueError("音频处理算法或参数已更新，请重新提交准备任务")
                prepared = export_audio_items([item], processing_path(project, 'cache'),
                    project_path=project, project_id=project_id, speaker_id=item["speaker_id"],
                    task_id=item["task_id"], settings=settings, preview=True, purpose="prepare",
                    protected_paths=protected_paths, ffmpeg_path=ffmpeg_path, cancelled=cancelled,
                    manual_parameters=manual_parameters, manual_failure_id=manual_failure_id,
                    processing_policy=processing_policy, processed_candidate=processed_candidate,
                    slot_manual_preview=slot_manual_preview)
                result["warnings"].extend(prepared.get("warnings", []))
                if prepared.get("cancelled"):
                    result["cancelled"] = True
                    break
                if not prepared.get("items"):
                    result["failures"].extend(prepared.get("failures", []))
                    result["stats"]["failed"] += len(prepared.get("failures", []))
                    failure = next(iter(prepared.get("failures", [])), {"error": "处理未返回有效结果"})
                    _request_state(project, item, submission,
                        "needs_manual" if failure.get("remediable") else "error", failure=failure)
                    continue
                record = prepared["items"][0]
                record.update(preparation_id=uuid.uuid4().hex, source_item=copy.deepcopy(item),
                    ready_status="confirmation_required" if record.get("manual_adjustment") else "ready",
                    prepared_at=utc_now(), preparation_submission_id=submission)
                _register(project, record, item, submission, settings, cancelled=cancelled)
            if record.get("ready_status") == "ready":
                # Pin verified bytes only after the preparation lock has been
                # released. The resulting base cannot be rewritten by cache repair.
                record = seal_prepared_track(project, item, record, cancelled=cancelled)
            result["items"].append(record)
            result["stats"]["prepared"] += 1
            result["stats"]["ready"] += int(record["ready_status"] == "ready")
        except (AudioExportCancelled, ProcessingCancelled):
            result["cancelled"] = True
            _request_state(project, item, submission, "pending", reason="处理已取消，可继续准备")
            break
        except (ValueError, OSError, TypeError, KeyError) as exc:
            result["failures"].append({"item_id": item.get("item_id"), "error": str(exc),
                "category": "generation_target_changed" if getattr(exc, "category", "") == "generation_target_changed" else "preparation_error",
                "purpose": "prepare", "remediable": False,
                "locked_track": bool(locked)})
            result["stats"]["failed"] += 1
            _request_state(project, item, submission, "error", failure=result["failures"][-1])
        finally:
            if progress:
                progress(number, len(items))
    result["stats"]["unprocessed"] = len(items) - result["stats"]["prepared"] - result["stats"]["failed"]
    if cancelled and cancelled():
        result["cancelled"] = True
    if result["cancelled"]:
        for item in items:
            request = get_preparation_request(project, item) or {}
            if request.get("submission_id") == submission and request.get("state") == "preparing":
                _request_state(project, item, submission, "pending", reason="处理已取消，未完成项可继续准备")
    result["completed_at"] = utc_now()
    return result


@project_writer('project_path')
def confirm_prepared_item(project_path, item, *, exception_confirmed=False, prepared_id=None,
                          cancelled=None):
    """Persist an individual manual decision without making a public export."""
    project = Path(project_path).resolve()
    path = _index_path(project)
    source_guard = _item_source_guard(project, item)
    previous = None
    with source_guard, _publication_lock(path), _lock(path):
        if cancelled and cancelled():
            raise AudioExportCancelled("处理效果确认已取消")
        key = item_export_key(item)
        store = _read_index(project, record_keys=(key,), request_keys=(key,))
        request = store["requests"].get(key, {})
        requested_id = prepared_id or request.get("preparation_id")
        if requested_id and audio_state.enabled(project):
            store["candidates"] = _read_index(project, candidate_keys=(requested_id,))["candidates"]
        record = copy.deepcopy(store["candidates"].get(requested_id) or store["records"].get(key))
        if not record or (prepared_id is not None and record.get("preparation_id") != prepared_id):
            raise ValueError("当前准备结果已改变，请重新试听并确认")
        if request.get("preparation_id") != record.get("preparation_id"):
            raise ValueError("已有新的准备请求，旧试听候选未覆盖当前效果")
        component = record.get("component", {})
        validate_prepared_record(project, record, item, record["settings"], component.get("path", ""),
            cancelled=cancelled, require_ready=False)
        if record.get("manual_adjustment"):
            token = build_manual_confirmation(record, item, exception_confirmed=exception_confirmed,
                                              for_preparation=True)
            record["manual_confirmation"] = _check_manual_confirmation(project, token, record, item,
                frozen_settings=True, for_preparation=True)
        if item.get("replace_current_only") and item.get("trigger_id") and item.get("scope") != "land":
            previous = [(table, identifier, copy.deepcopy(store[table].get(identifier)))
                        for table, identifier in (("records", key), ("requests", key), ("candidates", requested_id))]
        record.update(ready_status="ready", confirmed_at=utc_now())
        store["records"][key] = record
        if record["preparation_id"] in store["candidates"]:
            store["candidates"][record["preparation_id"]] = copy.deepcopy(record)
        if key in store["requests"]:
            store["requests"][key].update(state="ready", preparation_id=record["preparation_id"],
                confirmed_at=record["confirmed_at"])
        store["revision"] += 1
        store["updated_at"] = utc_now()
        if cancelled and cancelled():
            raise AudioExportCancelled("处理效果确认已取消，原就绪音频未改变")
        changed = {"records": (key,), "requests": (key,)}
        if requested_id is not None:
            changed["candidates"] = (requested_id,)
        _write_index(project, store, changed=changed)
    from .audio_tracks import seal_prepared_track
    track = None
    if previous is not None:
        try:
            track = seal_prepared_track(project, item, record, cancelled=cancelled)
        except (OSError, ValueError, KeyError, AudioExportCancelled):
            with _publication_lock(path), _lock(path):
                store = _read_index(project, record_keys=(key,), request_keys=(key,),
                                    candidate_keys=(requested_id,))
                current = store["requests"].get(key) or {}
                if (current.get("submission_id") == request.get("submission_id")
                        and current.get("preparation_id") == requested_id and current.get("state") == "ready"):
                    for table, identifier, original in previous:
                        if original is None:
                            store[table].pop(identifier, None)
                        else:
                            store[table][identifier] = original
                    store["revision"] += 1
                    store["updated_at"] = utc_now()
                    _write_index(project, store, changed=changed)
            raise
    if record.get("manual_failure_id"):
        remedy_path = project_record(project, "audio_export_remedies.json")
        try:
            with _publication_lock(remedy_path), _lock(remedy_path):
                remedies = read_json(remedy_path)
                entry = remedies.get("entries", {}).get(record["manual_failure_id"])
                if entry and entry.get("status") == "pending":
                    entry.update(status="prepared", prepared_id=record["preparation_id"], confirmed_at=record["confirmed_at"])
                    remedies["revision"] += 1
                    write_json(remedy_path, remedies)
        except (ValueError, OSError, TypeError) as exc:
            # The primary ready pointer and scope were already safely committed.
            # This auxiliary history failure must not pretend they were lost.
            result = track if track is not None else record
            result.setdefault("warnings", []).append({"error": "处理效果已确认；附属补救状态未更新：" + str(exc)})
    return track if track is not None else seal_prepared_track(project, item, record, cancelled=cancelled)


@project_writer('project_path')
def publish_prepared_items(items, destination, *, project_path, speaker_id, task_id,
                           project_id="", settings, ffmpeg_path=None, selected_item_ids=None,
                           protected_paths=(), cancelled=None, progress=None, replace_existing=False,
                           expected_targets=None, publication_guard=None, prepared_records=None,
                           direct_track_export=False, **unused):
    """Publish locked tracks using format conversion and the existing transaction."""
    from .audio_tracks import publish_track_items
    return publish_track_items(items, destination, project_path=project_path,
        speaker_id=speaker_id, task_id=task_id, project_id=project_id,
        settings=settings, ffmpeg_path=ffmpeg_path, selected_item_ids=selected_item_ids,
        protected_paths=protected_paths, cancelled=cancelled, progress=progress,
        replace_existing=replace_existing, expected_targets=expected_targets,
        publication_guard=publication_guard, track_records=unused.get("track_records") or prepared_records,
        direct_track_export=direct_track_export)
