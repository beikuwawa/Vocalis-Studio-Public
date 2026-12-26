"""项目概览「工作流泳道画布」的只读展示投影。

从已保存的项目描述符与项目内既有记录聚合出「每个说话人 × 每个站点」的
状态与计数，供前端画布直接绑定。本模块**不写任何项目数据**：

- 只读描述符、项目内记录 JSON 与目录清单，不调用任何 save/publish/write 入口；
- 任何单个站点取数失败都只把该站点降级为 ``unknown``（前端显示中性态），
  不影响其它站点，也不向调用方抛致命错误；
- 数据不存在（旧项目、空项目、并行任务写坏中间态）返回 0/空，不猜测、不补齐。

训练和校对优先使用当前项目的运行期回执。历史 Bank 仅作历史展示。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from voicepack_backend.gsv_task_contract import ACTIVE_STATUSES, training_order
from voicepack_backend.project_paths import (
    project_descriptor_path,
    project_layout,
    project_record,
    read_project_descriptor,
    speaker_path,
)
from voicepack_backend.storage import iter_dataset_dirs, read_json

STATIONS = ("dataset", "asr", "format", "sovits", "gpt", "training", "audition", "production",
            "audit", "build")
AUDIO_SUFFIXES = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".aac", ".opus"}
STATE_DONE = "done"
STATE_ACTIVE = "active"
STATE_IDLE = "idle"
STATE_UNKNOWN = "unknown"


def _station(state: str = STATE_UNKNOWN, count=None, total=None, detail: str = "", **fields) -> dict:
    return {"state": state, "count": count, "total": total, "detail": detail, **fields}


def _stamp(path):
    try:
        stat = path.stat()
        return (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    except FileNotFoundError:
        return None


@lru_cache(maxsize=32)
def _count_files(directory: Path, stamp) -> int:
    if not directory.is_dir():
        raise OSError("directory missing")
    total = 0
    for entry in directory.iterdir():
        try:
            if entry.is_file() and entry.suffix.casefold() in AUDIO_SUFFIXES:
                total += 1
        except OSError:
            continue
    return total


def _dataset_station(root: Path, speaker_id: str, project_id: str) -> dict:
    from .project_relocation import resolve_project_path
    saved = project_record(root, "training_workspace.json")
    document = read_json(saved) if saved.is_file() else {}
    value = (document.get("speakers", {}).get(speaker_id, {}).get("audio_dir")
             if document.get("project_id") == project_id else "")
    directory = resolve_project_path(root, value) if value else speaker_path(root, speaker_id, "raw_dataset")
    if not directory.is_dir():
        return _station(STATE_UNKNOWN, detail="dataset_missing")
    count = _count_files(directory, _stamp(directory))
    return _station(STATE_IDLE if count == 0 else STATE_ACTIVE, count=count,
                    detail="raw_audio_files", directory=str(directory))


def _annotation_index(root: Path, speaker_id: str):
    dataset = speaker_path(root, speaker_id, "dataset")
    index_path = dataset / "annotations" / "index.json"
    if not index_path.is_file():
        return None
    return read_json(index_path)


def _asr_station(root: Path, speaker_id: str) -> dict:
    index = _annotation_index(root, speaker_id)
    if index is None:
        return _station(STATE_IDLE, count=0, total=None, detail="no_revision")
    revision = str(index.get("active_revision") or "")
    entry = (index.get("revisions") or {}).get(revision) if revision else None
    stats = entry.get("stats") if isinstance(entry, dict) else None
    if not isinstance(stats, dict):
        return _station(STATE_IDLE, count=0, detail="no_active_revision")
    succeeded = int(stats.get("succeeded") or 0)
    pending = int(stats.get("pending") or 0) + int(stats.get("failed") or 0)
    total = succeeded + pending  # 非音频文件标为 skipped，不是等待校对的样本。
    if succeeded and not pending:
        state = STATE_DONE
    elif succeeded or pending:
        state = STATE_ACTIVE
    else:
        state = STATE_IDLE
    return _station(state, count=succeeded, total=total, detail="annotations", pending=pending, revision=revision)


def _format_station(root, speaker_id, project_id, version, revision):
    formatted = speaker_path(root, speaker_id, "formatted")
    versions = (formatted / version,) if version else (path for path in formatted.glob("*") if path.is_dir())
    candidates = (directory / "manifest.json" for base in versions for directory in iter_dataset_dirs(base))
    stages = dict.fromkeys(("1a", "1b", "1c"), STATE_IDLE)
    for path in sorted(candidates, key=lambda p: p.stat().st_mtime_ns, reverse=True):
        manifest = read_json(path)
        if (manifest.get("project_id", project_id) != project_id
                or manifest.get("speaker_id", speaker_id) != speaker_id
                or (version and manifest.get("gsv_version", version) != version)
                or (revision and manifest.get("annotation_revision", revision) != revision)):
            continue
        saved = manifest.get("stages", {})
        for name in stages:
            if name in saved:
                stages[name] = STATE_DONE if saved[name].get("validated") else STATE_ACTIVE
        count = list(stages.values()).count(STATE_DONE)
        state = STATE_DONE if count == 3 else STATE_ACTIVE if saved else STATE_IDLE
        return _station(state, count, 3, "format_stages", stages=stages,
                        dataset_id=manifest.get("dataset_id") or path.parent.name)
    return _station(STATE_IDLE, 0, 3, "no_manifest", stages=stages)


def _belongs(row, project_id, speaker_id, version):
    return (row.get("project_id", project_id) == project_id
            and row.get("speaker_id", speaker_id) == speaker_id
            and (not version or row.get("gsv_version") == version))


def _training_stations(rows):
    stations = {}
    for role in ("gpt", "sovits"):
        count = sum(1 for row in rows if row.get("kind") == role + "_train")
        stations[role] = _station(STATE_DONE if count else STATE_IDLE, count, detail="trained_models")
    ready = sum(int(bool(station["count"])) for station in stations.values())
    state = STATE_DONE if ready == 2 else STATE_ACTIVE if ready else STATE_IDLE
    stations["training"] = _station(state, ready, 2, "trained_models")
    return stations


def _model_summary(root, project_id, speaker_id, version, records, pairs):
    """仅展示已保存的配对。模型加载、跨项目跟随与最终校验仍归原制作控制器。"""
    from .inference import latest_trained_pair, validate_external_model_paths
    from .synthesis_draft import AudioDraftStore

    settings, _ = AudioDraftStore(root, project_id, speaker_id).load()
    saved = settings.get("external_models", {}).get(version)
    if saved is not None:
        paths = validate_external_model_paths(saved["gpt_path"], saved["sovits_path"])
        if saved.get("file_identities") and saved["file_identities"] != paths["file_identities"]:
            raise ValueError("已保存的模型文件有变动")
        return dict(configured=True, source="external", gpt=Path(paths["gpt_path"]).name,
                    sovits=Path(paths["sovits_path"]).name)

    selected = settings.get("model_selection", {}).get(version, {})
    default = {}
    if not (selected.get("gpt") and selected.get("sovits")):
        default = latest_trained_pair(root, project_id, speaker_id, version) or max(
            pairs, key=lambda row: row.get("verified_at") or row.get("created_at") or "", default={})
    names = {}
    for role in ("gpt", "sovits"):
        choice = selected.get(role)
        for row in records:
            if row.get("kind") != role + "_train":
                continue
            path = Path(row["path"])
            if choice:
                if choice["id"] != row["task_id"] + ":" + path.relative_to(root).as_posix():
                    continue
            elif str(path) != default.get(role + "_export"):
                continue
            names[role] = path.name
            break
    if len(names) != 2:
        raise ValueError("没有已保存的组合")
    return dict(configured=True, source="finetuned", **names)


def _production_summary(root, config):
    from voicepack_service.production_audio_status import production_audio_status
    from . import audio_state
    from .product_context import observed_header, land_export_header
    from .air_voicepack import (_load_bundled_air_template, air_audio_item, air_language_status,
                                load_air_store, validate_filename, voice_items)
    from .audio_export import item_export_key, read_export_records
    from .audio_tracks import read_raw_track_records, track_record_is_current
    from .export_settings import ExportSettingsStore, export_directory, land_export_path_candidates
    from .land_display_groups import display_section, production_groups
    from .land_voicepack import land_audio_item, land_source_speaker, load_land_store_raw
    from .project_relocation import project_path_context, resolve_project_path

    language = config.get("language") or "zh"
    settings, _ = ExportSettingsStore(root).load()
    if config["category"] == "air":
        store = load_air_store(root)
        items = voice_items(store["languages"].get(language, {}))
        if (not items and language in store["languages"]
                and air_language_status(store, language)["state"] == "uninitialized"):
            # 新项目可以展示正式模板的范围，但概览不能初始化台词、音轨或分区。
            template, _ = _load_bundled_air_template(language=language)
            items = {entry["trigger_id"]: entry for entry in template["entries"]}
        directory = export_directory(root, config, settings, language=language, air=True)
        paths = {key: (directory / validate_filename(row["filename"]),) for key, row in items.items()}
        audio_item = air_audio_item
    elif config["category"] == "land":
        speaker = (config.get("lyrics") or {}).get("default_speaker_id") or config["speakers"][0]["id"]
        store = load_land_store_raw(root, speaker_id=speaker, language=language, audio_metadata_only=True)
        if not store["initialized"]:
            from .land_lyrics import load_default_land_template
            from .land_voicepack import _template_rows
            _, groups, _, rows, _ = _template_rows(load_default_land_template(tools=config.get("workflow") == "tools"))
            store = dict(store, groups=groups, items=rows)
        groups = production_groups(config)
        items = {key: row for key, row in store["items"].items() if display_section(row) in groups}
        paths = land_export_path_candidates(root, settings, items.values(), store=store)
        audio_item = land_audio_item
    else:
        return _station(detail="unsupported_category"), ()
    if not items or store.get("project_id") != config.get("project_id"):
        return _station(detail="no_current_partition"), ()

    # 只看正式映射的目标。复用制作台的成品头校验和当前版本判定，不读音频内容或做成品审计。
    folders = {path.parent for choices in paths.values() for path in choices}
    directories = {path: _stamp(path) for path in folders}
    observed = {}
    for key, choices in paths.items():
        for path in choices:
            if directories[path.parent]:
                try:
                    fingerprint, _ = observed_header(root, path, land_export_header, True)
                except (OSError, ValueError):
                    continue
                observed[key] = {"path": str(path), "fingerprint": fingerprint}
                directories[path] = fingerprint[1:]
                break
    current = {key: audio_item(row) for key, row in items.items() if row.get("current_audio")}
    keys = {key: item_export_key(item) for key, item in current.items() if item.get("audio_id")}
    overlap = [keys[k] for k in keys.keys() & observed.keys()]
    if keys and audio_state.enabled(root):
        # Fresh rows for this read only. Do not expand source/backup paths or copy edit histories.
        tracks = audio_state.read_index(root, "tracks", keys={"records": keys.values()})["records"]
        receipts = audio_state.read_index(root, "exports", keys={"records": overlap})["records"] if overlap else {}
    else:
        tracks = read_raw_track_records(root, keys.values()) if keys else {}
        receipts = read_export_records(root, record_keys=overlap)["records"] if overlap else {}
    context = project_path_context(root)
    tools = config.get("workflow") == "tools"

    @lru_cache(maxsize=None)
    def local_path(value):
        return resolve_project_path(root, value, _context=context)

    counts = {"not_generated": 0, "not_exported": 0, "exported": 0}
    by_speaker = {row["id"]: dict(counts) for row in config["speakers"]}
    default = (config.get("lyrics") or {}).get("default_speaker_id")
    unassigned = False
    for key in items:
        item = current.get(key)
        file = observed.get(key)
        if key in keys:
            record = tracks.get(keys[key])
            track = None
            if track_record_is_current(record, item):
                path = local_path(record["audio_path"])
                track = dict(record, audio_path=str(path))
                directories.setdefault(path.parent, None)
            receipt = receipts.get(keys[key])
            if receipt and receipt.get("audio_path") and Path(receipt["audio_path"]) != Path(file["path"]):
                receipt = dict(receipt, audio_path=str(local_path(receipt["audio_path"])))
            row, _, _ = production_audio_status(item, track, receipt, file, tools=tools, verify_receipt=True)
            status = row["audio_status"]
        else:
            # 未有音轨 ID 的旧项目仅有槽位上的在轨指针。
            status = "exported" if file else "not_exported" if item else "not_generated"
        counts[status] += 1
        # 在轨归属与台词来源是两件事。未制作时只沿用已保存的分配或默认人。
        owner = (item or {}).get("speaker_id")
        if not owner and config["category"] == "land":
            owner = land_source_speaker(items[key], language, default)
        if owner not in by_speaker:
            unassigned = True
        if owner in by_speaker:
            by_speaker[owner][status] += 1
    context.verify_unchanged()

    def summary(values, unknown_total=False):
        total = sum(values.values())
        produced = values["not_exported"] + values["exported"]
        state = (STATE_DONE if not unknown_total and total and values["exported"] == total
                 else STATE_ACTIVE if produced else STATE_IDLE)
        if unknown_total:
            values = dict(values, not_generated=-1)
        return _station(state, produced, -1 if unknown_total else total,
                        config["category"] + "_voice_items", **values)

    result = summary(counts)
    result["_formal"] = {key: row["fingerprint"] for key, row in observed.items()}
    result["missing_text"] = sum(not str(row.get("text") or "").strip() for row in items.values())
    result["by_speaker"] = ({key: summary(values, unassigned) for key, values in by_speaker.items()}
                            if len(by_speaker) > 1 else {})
    return result, directories


# 只保留最近一次聚合和精确目录版本。切换说话人、打开节点不会重读整个音轨或成品索引。
_production_cache = None


def _production_station(root, config):
    global _production_cache
    from . import audio_state
    from .land_display_groups import production_groups
    db = audio_state.database_path(root)
    store = project_record(root, config["category"] + "_voicepack.json")
    files = [project_descriptor_path(root), project_record(root, "export_settings.json"),
             db, audio_state.activation_path(db)]
    if audio_state.enabled(root):
        files.extend([Path(str(db) + "-wal"), store.with_name(config["category"] + "_lyrics_state.json")])
    else:
        files.extend([store, project_record(root, "audio_tracks.json"), project_record(root, "audio_exports.json")])
    key = (root, config.get("project_id"), config.get("language"), production_groups(config),
           tuple(_stamp(path) for path in files))
    cached = _production_cache
    if cached and cached[0] == key and all(_stamp(path) == stamp for path, stamp in cached[1]):
        return dict(cached[2])
    summary, directories = _production_summary(root, config)
    if summary.get("total"):
        _production_cache = (key, tuple((d, stamp if stamp is not None else _stamp(d))
                                        for d, stamp in directories.items()), summary)
    return dict(summary)


def _previous_banks(root, config):
    from . import fmod
    from .land_display_groups import production_groups
    from .project_relocation import resolve_project_path

    air = config["category"] == "air"
    scope = config.get("language") if air else "land"
    receipt = fmod._packaging_record(root).get("bank_deliveries", {}).get(scope, {})
    if not receipt.get("directory") or not receipt.get("outputs"):
        return ""
    directory = resolve_project_path(root, receipt["directory"])
    expected = fmod.AIRCRAFT_GUI_OUTPUTS if air else {
        fmod.LAND_GROUP_BANKS[group] + ext for group in production_groups(config)
        for ext in (".bank", ".assets.bank")}
    outputs = [resolve_project_path(root, p) for p in receipt["outputs"]]
    for parent in {path.parent for path in outputs}:
        if parent != directory and parent.parent != directory:
            return ""
        if {path.name.casefold() for path in outputs if path.parent == parent} != expected:
            return ""
    if any(not path.is_file() or not path.stat().st_size for path in outputs):
        return ""
    return str(directory)


def _packaging_stations(root, config, packaging, formal):
    from .land_display_groups import production_groups
    data = packaging or {}
    if (not data or Path(data["path"]) != root or data["project_id"] != config["project_id"]
            or data["category"] != config["category"] or data["language"] != config.get("language")
            or production_groups(data) != production_groups(config)):
        data = {}
    job, audit, last = data.get("job", {}), data.get("audit", {}), data.get("last_build", {})
    state = audit.get("state")
    stale = bool(packaging and not data and packaging.get("audit", {}).get("signature"))
    if state == "ready":
        entries = data.get("audit_items", ())
        # 核对和制作共享同一次文件观察。范围、导出目录或已核对的文件变化后不能沿用通过状态。
        from .export_settings import ExportSettingsStore, resolve_export_root
        settings, _ = ExportSettingsStore(root).load()
        stale = (Path(audit.get("root") or "") != resolve_export_root(root, settings)
                 or audit.get("ready") != len(formal)
                 or len(entries) != audit.get("total")
                 or any(tuple(row["fingerprint"]) != formal.get(row["item_id"])
                        for row in entries if row.get("status") == "ready"))
    if job.get("operation") == "check_products" or state == "checking":
        check = _station("running", detail="checking")
    elif stale:
        check = _station(detail="stale")
    elif state == "ready":
        check = _station(STATE_DONE if audit.get("alignment_ok") else "blocked",
                         audit["ready"], audit["total"], "audit", issue_count=audit.get("issue_count"))
    elif state == "failed":
        check = _station("failed", detail="；".join(audit.get("errors", [])))
    else:
        check = _station(detail="not_checked")
    check.update(stale=stale, signature="" if stale else audit.get("signature", ""),
                 session=bool(data))

    try:
        directory = _previous_banks(root, config)
    except (ValueError, TypeError, OSError, KeyError):
        directory = ""
    if job.get("operation") == "fmod_build":
        build = _station("running", job.get("progress_done"), job.get("progress_total"), job.get("stage"))
    elif last.get("status") in ("failed", "cancelled") or last.get("bank_save_status") == "failed":
        build = _station("cancelled" if last.get("status") == "cancelled" else "failed",
                         detail=last.get("message", ""))
    elif (not stale and directory and last.get("status") == "succeeded" and last.get("bank_save_status") == "succeeded"
          and Path(last["bank_directory"]) == Path(directory)):
        build = _station(STATE_DONE, detail="saved")
    else:
        build = _station(STATE_ACTIVE if directory else STATE_UNKNOWN,
                         detail="historical" if directory else "not_built")
    build.update(directory=directory, historical=bool(directory and build["state"] != STATE_DONE),
                 stale=stale or bool(last.get("status") == "succeeded" and not directory))
    return {"audit": check, "build": build}


def _task_key(req):
    kind = str(req.kind)
    if kind == "asr" and req.parameters.get("purpose", "dataset_annotation") == "dataset_annotation":
        return "asr"
    if kind.startswith("dataset_"):
        return "format"
    if kind in ("gpt_train", "sovits_train"):
        return kind.removesuffix("_train")
    if kind == "inference" and not {"air_context", "land_context"}.intersection(req.parameters):
        return "audition"
    return ""


def _task_fields(record):
    fields = dict(task_id=record.task_id, created=record.created_at, message=record.message,
                  updated=getattr(record, "updated_at", record.created_at),
                  retry_of=getattr(record, "retry_of", ""),
                  progress=record.progress, stage=record.stage, error=record.error,
                  status=str(record.status))
    if record.status in ACTIVE_STATUSES:
        fields["state"] = "running"
    elif record.status in ("failed", "partial", "interrupted"):
        fields["state"] = "failed"
    elif record.status in ("cancelled", "paused"):
        fields["state"] = "cancelled" if record.status == "cancelled" else "blocked"
    return fields


def task_station_change(record):
    """task.changed 的单节点增量。进行中只投影内存记录，成功后按原产物口径收尾。"""
    req = record.request
    key = _task_key(req)
    if not key:
        return None
    fields = _task_fields(record)
    if record.status == "succeeded":
        root, sid, pid, version = req.project_path, req.speaker_id, req.project_id, req.gsv_version
        try:
            if key == "asr":
                fields.update(_asr_station(root, sid))
            elif key == "format":
                revision = _asr_station(root, sid).get("revision")
                fields.update(_format_station(root, sid, pid, version, revision))
            elif key in ("gpt", "sovits"):
                from .inference import model_records
                rows = [row for row in model_records(root, sid) if _belongs(row, pid, sid, version)]
                fields.update(_training_stations(rows)[key])
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            fields.update(_station(detail=type(exc).__name__), error=str(exc))
    return {"key": key, "version": req.gsv_version, "fields": fields}


def _task_states(stations, records, speaker_id, version):
    current = {}
    for record in records:
        req = record.request
        if req.speaker_id != speaker_id or (version and req.gsv_version != version):
            continue
        key = _task_key(req)
        if not key:
            continue
        order = (training_order(record.status, record.created_at, getattr(record, "retry_of", ""),
                                getattr(record, "updated_at", record.created_at))
                 if key in ("gpt", "sovits") else (record.created_at,))
        if key not in current or order > current[key][0]:
            current[key] = order, record
    for key, (_, record) in current.items():
        station = stations[key]
        fields = _task_fields(record)
        station.update(fields)
        if key == "format" and "state" in fields:
            kind = str(record.request.kind)
            stage = record.stage if kind == "dataset_all" else kind[-2:]
            if stage in station.get("stages", {}):
                station["stages"][stage] = fields["state"]


def speaker_training_lane(root, config, speaker, records):
    """训练版本切换时只重取该说话人的版本相关站点，不扫描音频或成品目录。"""
    from .inference import list_pairs, model_records
    from .speaker_reuse import _version
    speaker_id, project_id = speaker["id"], config.get("project_id")
    stations = {key: _station() for key in ("asr", "format", "sovits", "gpt", "training", "audition")}

    def fill(key, fn):
        try:
            stations[key] = fn()
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            stations[key] = _station(detail=type(exc).__name__)

    fill("asr", lambda: _asr_station(root, speaker_id))
    try:
        version = _version(root, project_id, speaker)
    except (OSError, ValueError, TypeError, KeyError):
        version = ""
    fill("format", lambda: _format_station(root, speaker_id, project_id, version,
                                            stations["asr"].get("revision")))
    rows, pairs = [], []
    try:
        rows = [row for row in model_records(root, speaker_id)
                if _belongs(row, project_id, speaker_id, version)]
        stations.update(_training_stations(rows))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        stations["training"] = _station(detail="models_unreadable")
    try:
        all_pairs = [row for row in list_pairs(root, speaker_id)
                     if _belongs(row, project_id, speaker_id, version)]
        pairs = [row for row in all_pairs if row.get("status", row.get("state")) == "usable"
                 and row.get("model_source") != "external"
                 and (row.get("verified_synthesis") or row.get("inference_result_path"))]
        state = STATE_DONE if pairs else STATE_ACTIVE if all_pairs else STATE_IDLE
        stations["audition"] = _station(state, len(pairs), len(all_pairs), "model_pairs")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        stations["audition"] = _station(detail="pairs_unreadable")
    model = dict(configured=False, gpt="", sovits="", source="")
    if version:
        try:
            model = _model_summary(root, project_id, speaker_id, version, rows, pairs)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    if model["configured"] and stations["audition"]["state"] == STATE_IDLE:
        stations["audition"].update(state=STATE_ACTIVE, detail="configured")
    _task_states(stations, records, speaker_id, version)
    return {"id": speaker_id, "version": version, "model": model, "stations": stations}


def _lane(root, config, speaker, shared, records):
    row = speaker_training_lane(root, config, speaker, records)
    speaker_id = row["id"]
    row["name"] = str(speaker.get("name") or speaker.get("resource_dir") or speaker_id)
    row["production"] = shared["production_by_speaker"].get(speaker_id, shared["production"])
    try:
        dataset = _dataset_station(root, speaker_id, config.get("project_id"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        dataset = _station(detail=type(exc).__name__)
    row["stations"] = {"dataset": dataset, **row["stations"],
                       **{key: shared[key] for key in ("production", "audit", "build")}}
    return row


def recent_stage_lanes(root, config):
    """只给项目管理的选中行返回阶段。成品计数沿用最近列表的现有监视结果。"""
    shared = {"production": _station(), "production_by_speaker": {}, "audit": _station(), "build": _station()}
    result = []
    for speaker in config.get("speakers", []):
        stations = _lane(root, config, speaker, shared, ())["stations"]
        result.append({"stations": {
            key: {field: stations[key][field] for field in ("state", "count", "total")}
            for key in ("dataset", "asr", "format", "training", "audition")
        }})
    return result


# 阻塞项（blockers）：project.workspace.canvas 的只读聚合附加字段
BLOCKER_ORDER = {"asr": 1, "format": 2, "training": 3, "lyrics": 4,
                 "production": 5, "audit": 6}
BLOCKER_STAGE = {"asr": "02", "format": "03", "training": "04",
                 "lyrics": "06", "production": "06", "audit": "07"}
BLOCKER_ACTION = {"asr": "annotate", "format": "dataset", "training": "training",
                  "lyrics": "production", "production": "production", "audit": "audit"}
BLOCKER_SEVERITY = {"training": "error", "audit": "error"}


def _blocker(key: str, params: dict) -> dict:
    return {"key": key, "stage": BLOCKER_STAGE[key], "action": BLOCKER_ACTION[key],
            "severity": BLOCKER_SEVERITY.get(key, "warn"), "params": params}


def _blockers_asr(lanes):
    pending = sum(row["stations"]["asr"].get("pending", 0) for row in lanes)
    return _blocker("asr", {"count": pending}) if pending else None


def _blockers_format(lanes: list):
    """格式化：只统计真实存在 manifest 的说话人；没有 manifest 不判定。"""
    done = 0
    total = 0
    known = False
    for lane in lanes:
        stations = lane.get("stations") if isinstance(lane.get("stations"), dict) else {}
        station = stations.get("format") if isinstance(stations.get("format"), dict) else {}
        if station.get("detail") == "no_manifest":
            continue
        if isinstance(station.get("total"), int) and station["total"] > 0:
            known = True
            total += int(station["total"])
            done += int(station.get("count") or 0)
    if not known or total <= done:
        return None
    return _blocker("format", {"done": done, "total": total})


def _blockers_training(root: Path, speakers: list, lanes, use_manager, project_id):
    if use_manager:
        for lane in lanes:
            for key in ("sovits", "gpt"):
                node = lane["stations"][key]
                if node["state"] == "failed":
                    return _blocker("training", {"reason": (node.get("error") or "—")[:120]})
        return None
    # 兼容脱机调用方。服务持有任务管理器快照时不重复扫描任务目录。
    versions = {lane["id"]: lane.get("version") for lane in lanes}
    for speaker in speakers:
        speaker_id = str(speaker.get("id") or "")
        tasks = speaker_path(root, speaker_id, "tasks")
        if not tasks.is_dir():
            continue
        try:
            state_paths = sorted(tasks.glob("*/state.json"))
        except OSError:
            continue
        current = {}
        for state_path in state_paths:
            try:
                state = read_json(state_path)
            except (OSError, ValueError):
                continue
            if not isinstance(state, dict):
                continue
            req = state.get("request") or {}
            kind = req.get("kind")
            # 旧记录可能只有状态与错误。具备归属的记录只认本说话人的当前训练版本。
            if req and (kind not in ("gpt_train", "sovits_train") or req.get("project_id") != project_id
                        or req.get("speaker_id") != speaker_id
                        or (versions.get(speaker_id) and req.get("gsv_version") != versions[speaker_id])):
                continue
            order = training_order(state.get("status"), state.get("created_at"), state.get("retry_of"),
                                   state.get("updated_at"))
            if kind not in current or order > current[kind][0]:
                current[kind] = order, state
        for _, state in current.values():
            if state.get("status") == "failed":
                reason = str(state.get("error") or state.get("message") or "").strip()
                return _blocker("training", {"reason": (reason or "—")[:120]})
    return None


def _blockers_production(production):
    if not production.get("total"):
        return []
    total, produced, missing_text = production["total"], production["count"], production["missing_text"]
    entries = []
    missing = max(0, total - produced)
    if missing > 0:
        entries.append(_blocker("production", {"missing": missing, "total": total}))
    if missing_text > 0:
        entries.append(_blocker("lyrics", {"count": missing_text}))
    return entries


def _blockers_audit(root: Path):
    """校验不通过：项目里真实登记的待处理导出失败（audio_export_remedies.json）。"""
    from voicepack_backend.audio_export import read_manual_failures
    try:
        failures = read_manual_failures(root)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(failures, list) or not failures:
        return None
    return _blocker("audit", {"count": len(failures)})


def _project_blockers(root: Path, config: dict, lanes: list, shared, use_manager, *, production_only=False) -> list:
    speakers = config.get("speakers") if isinstance(config.get("speakers"), list) else []
    speakers = [s for s in speakers if isinstance(s, dict) and str(s.get("id") or "")]
    entries = []
    factories = [] if production_only else [
        lambda: _blockers_asr(lanes),
        lambda: _blockers_format(lanes),
        lambda: _blockers_training(root, speakers, lanes, use_manager, config.get("project_id")),
    ]
    for factory in [*factories, lambda: _blockers_audit(root)]:
        try:
            value = factory()
        except Exception:  # 单个阻塞来源坏数据不拖垮整张画布
            value = None
        if value:
            entries.append(value)
    entries.extend(_blockers_production(shared["production"]))
    entries.sort(key=lambda item: (0 if item.get("severity") == "error" else 1,
                                   BLOCKER_ORDER.get(str(item.get("key")), 99)))
    return entries


def invalidate_production(root):
    global _production_cache
    cached = _production_cache
    if cached and cached[0][0] == root:
        _production_cache = None


def canvas_overview(project_path, *, packaging=None, records=None, on_lanes=None, production_only=False) -> dict:
    """返回画布投影；任何输入问题都降级为 available=false，绝不抛错。"""
    empty = {"available": False, "lanes": [], "project": {}, "reason": "", "blockers": []}
    raw = str(project_path or "").strip()
    if not raw:
        empty["reason"] = "project_not_open"
        return empty
    try:
        root = Path(raw).resolve()
    except OSError:
        empty["reason"] = "invalid_path"
        return empty
    try:
        descriptor = project_descriptor_path(root, must_exist=True)
        if not descriptor.is_file():
            empty["reason"] = "descriptor_missing"
            return empty
    except (OSError, ValueError):
        empty["reason"] = "descriptor_missing"
        return empty
    try:
        config = read_project_descriptor(root)
    except (OSError, ValueError):
        empty["reason"] = "descriptor_invalid"
        return empty
    if not isinstance(config, dict):
        empty["reason"] = "descriptor_invalid"
        return empty

    if not config.get("project_id"):
        from .project_paths import project_identity
        try:
            config["project_id"] = project_identity(root, config)
        except (OSError, ValueError):
            empty["reason"] = "project_identity"
            return empty
    speakers = config.get("speakers")
    if not isinstance(speakers, list):
        speakers = []
    shared = {"production": _station(), "audit": _station(), "build": _station()}
    shared["production_by_speaker"] = {}
    current = [record for record in (records or ()) if record.request.project_id == config.get("project_id")
               and record.request.project_path == root]
    lanes = []
    for speaker in speakers:
        if not isinstance(speaker, dict) or not str(speaker.get("id") or ""):
            continue
        if production_only:
            lanes.append({"id": speaker["id"], "stations": {}})
            continue
        try:
            lanes.append(_lane(root, config, speaker, shared, current))
        except Exception as exc:  # 单个说话人坏数据不拖垮整张画布
            lanes.append({"id": str(speaker.get("id") or ""),
                          "name": str(speaker.get("name") or ""),
                          "stations": {key: _station(STATE_UNKNOWN,
                                                     detail=type(exc).__name__)
                                       for key in STATIONS}})

    try:
        layout = project_layout(root)
    except (OSError, ValueError):
        layout = 0
    # 只读派生的阻塞项；任何一条数据不可判定就不产生该条（绝不猜测）。
    result = {
        "available": True,
        "project": {
            "id": str(config.get("project_id") or ""),
            "name": str(config.get("name") or root.name),
            "category": str(config.get("category") or ""),
            "language": str(config.get("language") or ""),
            "workflow": str(config.get("workflow") or "gsv"),
            "layout": layout,
        },
        "production": shared["production"],
        "shared": shared,
        "lanes": lanes,
        "stations": list(STATIONS),
        "blockers": [],
        "reason": "",
    }
    # The existing lane projection can be used before scanning formal exports.
    # Keep the early view independent of the final shared state.
    if on_lanes and not production_only:
        on_lanes(dict(result, shared=dict(shared),
                      lanes=[dict(row, stations=dict(row["stations"])) for row in lanes]))
    try:
        shared["production"] = _production_station(root, config)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, RuntimeError) as exc:
        shared["production"] = _station(detail=type(exc).__name__)
    try:
        shared.update(_packaging_stations(root, config, packaging, shared["production"].pop("_formal", {})))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
        shared["build"] = _station(detail=type(exc).__name__)
    shared["production_by_speaker"] = shared["production"].pop("by_speaker", {})

    result["production"] = shared["production"]
    for row in lanes:
        row["production"] = shared["production_by_speaker"].get(row["id"], shared["production"])
        row["stations"].update({key: shared[key] for key in ("production", "audit", "build")})
    result["blockers"] = _project_blockers(root, config, lanes, shared, records is not None,
                                          production_only=production_only)
    return result
