"""Project-owned export/preview processing and guarded publication (Python 3.9)."""
from voicepack_backend.project_paths import speaker_path, processing_path, owned_generated_path, protected_project_roots, project_layout
from voicepack_backend.project_access import project_writer
from voicepack_backend.project_paths import project_record
from voicepack_backend.project_relocation import resolve_project_path
import hashlib
import os
import shutil
import tempfile
import subprocess
import time
import wave
import copy
import threading
import uuid
from contextlib import contextmanager, nullcontext, ExitStack

from . import audio_state
from .product_context import file_identity
from pathlib import Path

from .storage import (contained_path, safe_id, utc_now, write_json, read_json, object_hash,
    retry_on_transient_handle)
from .audio_io import file_hash, copy_verified, remember_written
from .compact_audio_storage import input_path as audio_input_path


def _validate_item_owner(project, source, item, speaker_id, task_id, project_id):
    """Air exports aggregate separately owned tasks without weakening roots."""
    if item.get("scope") == "land" and item.get("source_kind") != "generated":
        from .land_voicepack import validate_land_source
        origin = validate_land_source(project, item, source, project_id, speaker_id, task_id)
        return origin  # Explicit import/silence/copy provenance, never a fake TaskRecord.
    if item.get("scope") == "air" and item.get("source_kind") in ("external", "silence"):
        from .air_voicepack import validate_air_source
        return validate_air_source(project, item, source, project_id, speaker_id, task_id)
    state_path = speaker_path(project, speaker_id, "tasks") / task_id / "state.json"
    if not state_path.is_file():
        raise ValueError("音频所属任务记录缺失：" + str(state_path))
    state = read_json(state_path)
    request = state.get("request", {})
    if (request.get("speaker_id") != speaker_id or state.get("task_id") != task_id
            or request.get("project_id") != project_id
            or request.get("task_id", task_id) != task_id):
        raise ValueError("音频任务归属与导出来源不一致")
    try:
        if resolve_project_path(project, request["project_path"]) != project:
            raise ValueError("音频任务项目路径不一致")
    except (KeyError, TypeError):
        raise ValueError("音频任务缺少项目路径")
    result = state.get("result_data", {})
    manifest_path = source.with_suffix(".edit.json")
    original = source
    original_sha = item.get("sha256", "")
    if item.get("edit_manifest") or manifest_path.is_file():
        manifest_path = owned_generated_path(project, speaker_id,
                                       resolve_project_path(project, item.get("edit_manifest") or manifest_path))
        edit = read_json(manifest_path)
        owner = edit.get("owner", {})
        if (edit.get("kind") != "air_audio_edit" or owner.get("speaker_id") != speaker_id or
                owner.get("task_id") != task_id or owner.get("project_id") != project_id or
                owner.get("item_id", owner.get("trigger_id")) != item.get("item_id")):
            raise ValueError("裁剪音频归属记录不一致")
        output = edit.get("output", {})
        if resolve_project_path(project, output.get("path", "")) != source or output.get("sha256") != item.get("sha256"):
            raise ValueError("裁剪音频产物与清单不一致")
        original = owned_generated_path(project, speaker_id, resolve_project_path(project, edit.get("original_path", "")))
        original_sha = edit.get("original_sha256", "")
    def matching_row(inventory):
        return next((row for row in inventory.get("items", [])
            if row.get("item_id") == item.get("item_id") and row.get("status") == "succeeded"
            and row.get("sha256") == original_sha
            and resolve_project_path(project, row.get("audio_path") or row.get("path", "")) == original), None)

    diagnostics = []

    def checked_inventory(candidate, label):
        if not isinstance(candidate, dict):
            diagnostics.append(label + "不是有效的结果清单")
            return None
        if candidate.get("checkpoint_protocol") != 1:
            return candidate  # Historical requests predate frozen item inventories.
        try:
            # This helper is stdlib-only: validate frozen inventory, ownership,
            # text/index, allowed roots, hashes, complete WAV decode and signal.
            # A producer's `validated` flag is never enough on its own.
            from .inference import validate_inference_items
            checked = validate_inference_items(request, candidate, project_root=project)
            bad = next((row for row in checked["items"] if row.get("item_id") == item.get("item_id")
                and row.get("validation_error")), None)
            if bad:
                diagnostics.append(label + "：" + bad["error"])
            return checked
        except (ValueError, KeyError, TypeError, OSError, wave.Error) as exc:
            diagnostics.append(label + "：" + str(exc))
            return None

    checked = checked_inventory(result, "任务状态清单")
    verified = matching_row(checked) if checked else None
    if verified:
        result = checked
    if not verified:
        # Per-item completion is persisted before the task's final state update.
        # Only the same task's independently validated checkpoint may bridge
        # that delay; a merely present output file is never sufficient.
        checkpoint_path = state_path.with_name("inference_checkpoint.json")
        if checkpoint_path.is_file():
            checkpoint = read_json(checkpoint_path)
            # The final inventory atomically replaces the incremental checkpoint
            # before the parent persists its terminal state. Both use protocol 1;
            # the final shape intentionally has no temporary `checkpoint` flag.
            if (checkpoint.get("checkpoint_protocol") == 1
                    and checkpoint.get("project_id") == project_id
                    and checkpoint.get("speaker_id") == speaker_id
                    and checkpoint.get("task_id") == task_id
                    and checkpoint.get("gsv_version") == request.get("gsv_version")):
                checked = checked_inventory(checkpoint, "逐项持久化清单")
                verified = matching_row(checked) if checked else None
                if verified and verified.get("validated") is not True:
                    verified = None
                if verified:
                    result = checked
            else:
                diagnostics.append("逐项持久化清单的协议或任务归属与冻结请求不一致")
    if not verified:
        reason = "音频未找到匹配的已验证任务条目：" + str(item.get("item_id"))
        if diagnostics:
            reason += "；" + "；".join(diagnostics)
        raise ValueError(reason)
    if (result.get("checkpoint_protocol") == 1 or state.get("status") in
            ("running", "partial", "cancelled", "paused", "interrupted")) and verified.get("validated") is not True:
        raise ValueError("非完整任务的音频条目尚未通过独立验证")
    if not item.get("sha256"):
        raise ValueError("聚合导出必须提供已验证音频 SHA-256")
    return request


class AudioExportCancelled(ValueError):
    pass


class GeneratedSlotChanged(ValueError):
    category = "generation_target_changed"


def _legacy_export_audio_items(items, destination, *, project_path, speaker_id, task_id,
                       project_id="", selected_item_ids=None, protected_paths=(),
                       cancelled=None, progress=None, sample_rate=None, ffmpeg_path=None):
    project = Path(project_path).resolve()
    contained_path(project, project / "speakers" / safe_id(speaker_id))
    destination = Path(destination).resolve()
    selected = None if selected_item_ids is None else set(selected_item_ids)
    safe_id(task_id)
    if sample_rate not in (None, 16000, 22050, 32000, 44100, 48000):
        raise ValueError("不支持的导出采样率")
    if destination.exists():
        raise ValueError("导出目标已存在，请选择一个新的文件夹；不会覆盖已有文件。")
    roots = [directory / child for directory in (project / "speakers").iterdir() if directory.is_dir()
             for child in ("tasks", "models", "dataset", "audio/generated")]
    if any(destination == root.resolve() or root.resolve() in destination.parents for root in roots):
        raise ValueError("不能导出到任务、模型、数据集或原生成音频目录。")
    protected = {Path(path).resolve() for path in protected_paths if path}
    if any(destination == path or destination in path.parents for path in protected):
        raise ValueError("目标不能覆盖参考音频。")
    rows, names = [], set()
    for index, item in enumerate(items, 1):
        if item.get("status") != "succeeded" or selected is not None and item.get("item_id") not in selected:
            continue
        per_item_owner = "speaker_id" in item or "task_id" in item
        item_speaker_id = safe_id(item.get("speaker_id") or speaker_id, "音频说话人 ID")
        item_task_id = safe_id(item.get("task_id") or task_id, "音频任务 ID")
        owner_root = contained_path(project, project / "speakers" / item_speaker_id)
        source = contained_path(owner_root, item.get("audio_path") or item.get("path", ""))
        if source.suffix.lower() != ".wav" or not source.is_file() or not source.stat().st_size:
            raise ValueError("成功音频不存在或为空：" + str(source))
        if not any(root.resolve() in source.parents for root in (owner_root / "audio/generated", owner_root / "tasks")):
            raise ValueError("音频不属于生成任务目录。")
        name = item.get("filename") or "%04d.wav" % index
        from .air_voicepack import validate_filename
        validate_filename(name)
        if name.casefold() in names:
            raise ValueError("导出文件名重复（不区分大小写）：" + name)
        names.add(name.casefold())
        if per_item_owner:
            _validate_item_owner(project, source, item, item_speaker_id, item_task_id, project_id)
        rows.append((index, item, source, name, item_speaker_id, item_task_id))
    if not rows:
        raise ValueError("没有可导出的成功音频。")
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".audio-export-", dir=str(destination.parent))).resolve()
    def check_cancel():
        if cancelled and cancelled():
            raise AudioExportCancelled("导出已取消；原音频与已有文件保持不变。")
    exported = []
    try:
        for number, (source_index, item, source, name, item_speaker_id, item_task_id) in enumerate(rows, 1):
            check_cancel()
            sha = hashlib.sha256()
            with source.open("rb") as original, (staging / name).open("xb") as target:
                while True:
                    check_cancel()
                    chunk = original.read(1024 * 1024)
                    if not chunk:
                        break
                    sha.update(chunk)
                    target.write(chunk)
                target.flush()
                os.fsync(target.fileno())
            actual_sha = sha.hexdigest()
            if item.get("sha256") and actual_sha != item["sha256"]:
                raise ValueError("生成音频已改变，SHA-256与任务结果不一致：" + str(source))
            with wave.open(str(staging / name), "rb") as audio:
                source_rate = audio.getframerate()
                mono_pcm16 = audio.getnchannels() == 1 and audio.getsampwidth() == 2 and audio.getcomptype() == "NONE"
            wanted_rate = sample_rate or source_rate
            if wanted_rate != source_rate or not mono_pcm16:
                if ffmpeg_path is None:
                    from .tool_paths import get_tool_paths
                    ffmpeg_path = get_tool_paths().ffmpeg
                ffmpeg = Path(ffmpeg_path).resolve()
                if not ffmpeg.is_file():
                    raise ValueError("缺少共享 FFmpeg：" + str(ffmpeg))
                raw = staging / name
                converted = staging / ("converted_" + name)
                error_path = staging / "ffmpeg.log"
                with error_path.open("wb") as errors:
                    process = subprocess.Popen([str(ffmpeg), "-nostdin", "-hide_banner", "-v", "error", "-i", str(raw),
                        "-ac", "1", "-ar", str(wanted_rate), "-c:a", "pcm_s16le", str(converted)], cwd=str(staging),
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    try:
                        while process.poll() is None:
                            check_cancel()
                            time.sleep(.02)
                        if process.returncode:
                            errors.flush()
                            raise ValueError("FFmpeg 导出失败：" + error_path.read_text(encoding="utf-8", errors="replace")[-4096:])
                    finally:
                        if process.poll() is None:
                            process.kill()
                        process.wait()
                check_cancel()
                with wave.open(str(converted), "rb") as audio:
                    if (audio.getnchannels() != 1 or audio.getsampwidth() != 2 or audio.getframerate() != wanted_rate or not audio.getnframes()):
                        raise ValueError("FFmpeg 输出未满足单声道 PCM16 和采样率要求")
                # converted 是 FFmpeg 刚写完的产物，正是杀软/索引器最爱短暂握住的形态；裸 replace
                # 被 WinError 5/32 拒一次就白处理整条音频。重试只吞这两类「操作没发生」的错误，
                # replace 的覆盖语义不变。
                retry_on_transient_handle(lambda: os.replace(str(converted), str(raw)))
                try:
                    # ffmpeg.log 也是刚被子进程写过、句柄最容易残留的文件：裸 unlink 一旦被
                    # 32/5 拒绝，会让整条已经换入成功的音频判为失败、整批导出不落盘（legacy
                    # 循环里没有逐项 try，异常直接穿到批量层）。这里重试后仍清不掉就留着它，
                    # 最坏只是导出目录里多一个空日志，好过把成功的导出报成失败。
                    retry_on_transient_handle(error_path.unlink)
                except OSError:
                    pass
            export_sha = hashlib.sha256((staging / name).read_bytes()).hexdigest()
            exported.append({"item_id": item.get("item_id", str(source_index)), "text": item.get("text", ""),
                "status": "succeeded", "source_path": str(source), "filename": name,
                "speaker_id": item_speaker_id, "task_id": item_task_id,
                "trigger_id": item.get("trigger_id", ""), "language": item.get("language", ""),
                "text_revision": item.get("text_revision"), "original_path": item.get("original_path", str(source)),
                "original_sha256": item.get("original_sha256", actual_sha), "edit_manifest": item.get("edit_manifest", ""),
                "source_sha256": actual_sha, "sha256": export_sha, "export_sha256": export_sha,
                "sample_rate": wanted_rate, "channels": 1, "sample_width": 2,
                "size": (staging / name).stat().st_size})
            if progress:
                progress(number, len(rows))
        check_cancel()
        manifest = {"schema_version": 1, "project_id": project_id, "speaker_id": speaker_id,
            "task_id": task_id, "created_at": utc_now(), "destination": str(destination),
            "items": exported, "stats": {"exported": len(exported), "selected": len(rows)}}
        write_json(staging / "manifest.json", manifest)
        check_cancel()
        # rename refuses an existing destination on Windows. The empty-new-dir
        # contract also prevents any replacement of a user's earlier export.
        if destination.exists():
            raise ValueError("目标文件夹在导出期间已创建，未覆盖该文件夹。")
        # 新建场景的目录就位：上面刚保证目标不存在，staging 是本次导出的完整产物，
        # rename 整体成功或整体失败，失败则 finally 清掉 staging——发布事务里的文件级
        # 换入早已逐点套了同一瞬时句柄重试，目录这一步同理；耗尽后抛的仍是原始异常。
        retry_on_transient_handle(lambda: os.rename(str(staging), str(destination)),
                                  label="export-publish")
        return manifest
    finally:
        if staging.exists():
            if staging.parent != destination.parent or not staging.name.startswith(".audio-export-"):
                raise ValueError("导出临时目录校验失败，未删除目录。")
            shutil.rmtree(str(staging))


_LOCKS = {}
_LOCK_GUARD = threading.Lock()


def _lock(path):
    with _LOCK_GUARD:
        return _LOCKS.setdefault(str(Path(path).resolve()).casefold(), threading.RLock())


@contextmanager
def _publication_lock(target):
    """Thread and OS advisory locks; Windows releases them after a crash."""
    key = object_hash(str(Path(target).resolve()).casefold())
    # The lock belongs to the *destination*, not the exporting project. Two
    # different projects/processes may share a custom root and literal name.
    lock_path = Path(target).resolve().parent / ".export-locks" / (key + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with _lock(target), lock_path.open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if not handle.tell():
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            # Nonblocking retry is bounded. UI tasks can fail clearly instead of
            # waiting indefinitely for another application's export process.
            for attempt in range(100):
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if attempt == 99:
                        raise ValueError("同一导出目标正在由另一个进程发布，请稍后重试")
                    time.sleep(.02)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def item_export_key(item, speaker_id="", task_id=""):
    if item.get("scope") == "land":
        return "land:%s" % safe_id(item.get("land_slot_id") or item.get("item_id"), "陆战槽位 ID")
    if item.get("trigger_id"):
        return "air:%s:%s" % (item.get("language") or "zh", item["trigger_id"])
    return "free:%s:%s:%s" % (item.get("speaker_id") or speaker_id,
        item.get("task_id") or task_id, item.get("item_id", ""))


def _raw_export_records(path):
    if not path.is_file():
        return {"schema_version": 1, "revision": 0, "records": {}}
    value = read_json(path)
    if value.get("schema_version") != 1 or not isinstance(value.get("records"), dict):
        raise ValueError("导出试听记录格式无效：" + str(path))
    return value


def read_export_records(project_path, *, record_keys=None):
    if audio_state.enabled(project_path):
        selection = {"records": record_keys} if record_keys is not None else None
        value = audio_state.read_index(project_path, "exports", keys=selection,
                                       filters=None if selection else {"records": {}})
        value.pop("pending")
    else:
        path = project_record(project_path, "audio_exports.json")
        with _lock(path):
            value = _raw_export_records(path)
        if record_keys is not None:
            value["records"] = {k: value["records"][k] for k in record_keys if k in value["records"]}
    if value["records"] and project_layout(project_path) == 2:
        from .project_relocation import project_path_context
        context = project_path_context(project_path)
        for record in value["records"].values():
            record["project_path"] = str(Path(project_path).resolve())
            for field in ("audio_path", "source_path", "original_path", "backup_path"):
                if record.get(field):
                    record[field] = str(resolve_project_path(project_path, record[field], _context=context))
        context.verify_unchanged()
    return value


def get_export_record(project_path, item, speaker_id="", task_id=""):
    key = item_export_key(item, speaker_id, task_id)
    return read_export_records(project_path, record_keys=(key,))["records"].get(key)


def export_record_is_current(record, item, settings=None, verify_file=False):
    if record and record.get("kind") == "audio_track":
        from .audio_tracks import track_record_is_current
        return track_record_is_current(record, item, verify_file=verify_file)
    if record and record.get("kind") == "audio_track_export":
        from .audio_tracks import delivery_specification, get_track, track_record_is_current
        try:
            track = get_track(record["project_path"], item, verify_file=verify_file)
            if not track_record_is_current(track, item, verify_file=verify_file):
                return False
            if any(record.get(field) != track.get(field) for field in
                    ("track_id", "base_id", "edit_revision", "source_sha256")):
                return False
            if record.get("current_clip_sha256") != track.get("export_sha256"):
                return False
            if (record.get("delivery_specification") or {}).get("gain_db", 0) != track.get("gain_db", 0):
                return False
            if settings is not None and record.get("delivery_specification") != delivery_specification(settings, track):
                return False
            if verify_file:
                path = Path(record.get("audio_path", ""))
                if not path.is_file() or file_hash(path) != record.get("export_sha256"):
                    return False
            return True
        except (ValueError, OSError, KeyError, TypeError):
            return False
    from .audio_processing import processing_identity, settings_hash
    if not record:
        return False
    if record.get("source_sha256") != item.get("sha256"):
        return False
    for field in ("audio_id", "text_revision"):
        if item.get(field) is not None and record.get(field) != item.get(field):
            return False
    if settings is not None and record.get("settings_hash", record.get("settings_sha256")) != settings_hash(settings):
        return False
    # Existing verified results stay usable when only automatic preparation's
    # measurement strategy changes; arbitrary processing policies stay stale.
    encoding = (record.get("settings") or {}).get("encoding", "pcm_s16le")
    if record.get("manual_adjustment"):
        from .manual_audio_processing import manual_identity
        identity = manual_identity(encoding=encoding)
    elif (isinstance(record.get("processing_identity"), dict) and
          record["processing_identity"].get("algorithm_id") == "bounded-speech-dynamics-prepare-v2"):
        # A verified pre-upgrade preparation retains its original bytes and
        # complete policy. A newly submitted job always freezes the new policy.
        identity = processing_identity()
        identity["algorithm_id"] = "bounded-speech-dynamics-prepare-v2"
        identity["policy"]["measurement"].pop("crosscheck_filter")
        identity["policy"]["measurement"]["acceptance"] = "loudnorm_input_lufs_and_true_peak"
    else:
        automatic = processing_identity(automatic_prepare=True)
        identity = automatic if record.get("processing_identity") == automatic else processing_identity(encoding=encoding)
    if record.get("processing_identity") != identity:
        return False
    if verify_file:
        path = Path(record.get("audio_path", ""))
        if not path.is_file() or file_hash(path) != record.get("export_sha256"):
            return False
    return True


def read_manual_failures(project_path, include_resolved=False, *, failure_id=None, item_id=None):
    """Pending remedies are project-owned export failures, never model failures."""
    path = project_record(project_path, "audio_export_remedies.json")
    with _lock(path):
        if not path.is_file():
            return []
        store = read_json(path)
        if store.get("schema_version") != 1 or not isinstance(store.get("entries"), dict):
            raise ValueError("手动导出补救记录格式无效")
        candidates = store["entries"].values()
        if failure_id is not None:
            entry = store["entries"].get(failure_id)
            candidates = (entry,) if entry and entry.get("failure_id") == failure_id else ()
        entries = [copy.deepcopy(entry) for entry in candidates if entry.get("remediable")
            and (include_resolved or entry.get("status") == "pending")
            and (item_id is None or (entry["item"].get("item_id") or entry["item"].get("trigger_id")) == item_id)]
    if not entries:
        return []
    from .project_relocation import (audio_item_view, preparation_record_view,
                                     project_path_context)
    # 待补救条目成批读出，每条含 item(5 字段)＋preview(6 字段)。整批共用一份描述符/
    # 迁移证明快照并读完回验，不再逐字段重读（第六批 A2 同口径）。
    context = project_path_context(project_path)
    for entry in entries:
        entry['item'] = audio_item_view(project_path, entry['item'], _context=context)
        if isinstance(entry.get('preview'), dict):
            entry['preview'] = preparation_record_view(project_path, entry['preview'],
                                                       _context=context)
    context.verify_unchanged()
    if include_resolved:
        return entries
    filtered = []
    for entry in entries:
        try:
            from .audio_preparation import get_prepared_record, prepared_record_is_current
            from .audio_processing import component_identity
            from .tool_paths import get_tool_paths
            item = copy.deepcopy(entry["item"])
            item.setdefault("speaker_id", entry.get("speaker_id"))
            item.setdefault("task_id", entry.get("task_id"))
            ready = get_prepared_record(project_path, item)
            if ready and prepared_record_is_current(ready, item, entry["settings"], verify_file=True):
                _check_current_source(Path(project_path).resolve(), item,
                    Path(ready["source_path"]), ready["source_sha256"], None)
                component = component_identity(get_tool_paths().export_ffmpeg)
                if component["sha256"] == ready.get("component", {}).get("sha256"):
                    token = ready.get("manual_confirmation")
                    if not ready.get("manual_adjustment") or (isinstance(token, dict) and token ==
                            build_manual_confirmation(ready, item, for_preparation=True,
                                exception_confirmed=token.get("scope", {}).get("exception_confirmed") is True)):
                        continue
        except (ValueError, OSError, TypeError, KeyError):
            pass
        filtered.append(entry)
    return filtered


def _store_manual_failure(project, failure):
    path = project_record(project, "audio_export_remedies.json")
    with _publication_lock(path), _lock(path):
        store = read_json(path) if path.is_file() else {"schema_version": 1, "revision": 0, "entries": {}}
        if store.get("schema_version") != 1 or not isinstance(store.get("entries"), dict):
            raise ValueError("手动导出补救记录格式无效")
        store["entries"][failure["failure_id"]] = copy.deepcopy(failure)
        store["revision"] += 1
        store["updated_at"] = utc_now()
        write_json(path, store)


def _resolve_manual_failure(project, record):
    path = project_record(project, "audio_export_remedies.json")
    if not path.is_file():
        return
    with _publication_lock(path), _lock(path):
        store = read_json(path)
        changed = False
        for entry in store.get("entries", {}).values():
            item = entry.get("item", {})
            if (entry.get("status") in ("pending", "prepared") and
                    item_export_key(item, entry.get("speaker_id", ""), entry.get("task_id", "")) == record["export_key"] and
                    item.get("sha256") == record["source_sha256"] and
                    item.get("audio_id") == record.get("audio_id") and
                    item.get("text_revision") == record.get("text_revision")):
                entry.update(status="resolved", resolved_at=utc_now(), resolved_export_id=record["export_id"])
                changed = True
        if changed:
            store["revision"] += 1
            store["updated_at"] = utc_now()
            write_json(path, store)


def _manual_item_scope(item):
    value = {key: item.get(key) for key in ("item_id", "trigger_id", "language", "filename", "sha256",
        "audio_id", "text_revision", "speaker_id", "task_id", "original_sha256", "edit_state", "text")}
    # Keep historical air/free confirmation hashes byte-compatible.
    if item.get("scope") == "land" or item.get("scope") == "air" and item.get("source_kind") in ("external", "silence"):
        value.update(scope=item["scope"],
                     source_id=item.get("source_id"), source_kind=item.get("source_kind"))
        if item["scope"] == "land":
            value["land_slot_id"] = item.get("land_slot_id")
    return value


def _item_source_guard(project, item):
    if item.get("scope") == "land":
        from .land_voicepack import source_guard
        return source_guard(project)
    if item.get("trigger_id"):
        from .air_voicepack import _lock as air_lock
        return air_lock(project_record(project, "air_voicepack.json"))
    return nullcontext()


#: 手动调整增益的合法范围（唯一定义：服务面板与旧对话框都从这里取）。
MANUAL_GAIN_RANGE = (-18.0, 18.0)

#: 响度验收结论的合法取值；不在表内＝试听缺有效验收记录（旧对话框同口径）。
LOUDNESS_STATUSES = ("met", "unmeasurable", "target_unmet")


def needs_exception(record, *, for_preparation=False):
    """是否需要用户显式确认「响度例外」：(needs, status, measurement)。

    唯一判定：IPC 服务的确认/导出链与旧对话框的确认弹窗都调这里，
    不再一处看 ``integrated_loudness_status``、另一处看 ``target_met``。
    """
    measurement = (record or {}).get("measurement") or {}
    status = measurement.get("integrated_loudness_status")
    if status not in LOUDNESS_STATUSES:
        raise ValueError("当前试听缺少有效响度验收记录，请重新试听调整效果。")
    return (status != "met" and not for_preparation, status, measurement)


def preview_mismatch_reason(record, failure, current_settings=None, *,
                            expected_params=None, project_id=None):
    """试听记录还能不能复用：None＝可以，否则返回第一处不一致的原因。

    ``item``              不是同一条目（item_id / 来源摘要 / 项目 / 说话人 / 任务 /
                          音频 / 文本版本）
    ``project_settings``  失败项记录时的导出设置与当前设置不同（项目设置漂移）
    ``settings``          试听记录是在另一套导出设置下生成的
    ``identity``          处理身份（``manual_identity``）变了
    ``measurement``       手动参数（增益/限幅）与试听时不一致

    唯一实现：IPC 服务的 ``tools.manual.*`` 与旧对话框的 ``_record_matches`` 都调这里。
    ``current_settings`` 传 None 表示调用方拿不到当前设置，跳过设置类比较；
    ``expected_params`` 传 ``{"gain_db", "limiter_enabled"}`` 时比较手动参数。
    """
    from .audio_processing import settings_hash
    from .manual_audio_processing import manual_identity

    record = record or {}
    failure = failure or {}
    item = failure.get("item") or {}
    if not record or str(record.get("item_id")) != str(item.get("item_id")):
        return "item"
    source_sha = failure.get("source_sha256") or item.get("sha256")
    if source_sha and record.get("source_sha256") and record.get("source_sha256") != source_sha:
        return "item"
    if project_id and record.get("project_id") and record.get("project_id") != project_id:
        return "item"
    for field, value in (
            ("speaker_id", item.get("speaker_id") or failure.get("speaker_id")),
            ("task_id", item.get("task_id") or failure.get("task_id")),
            ("audio_id", item.get("audio_id")),
            ("text_revision", item.get("text_revision"))):
        if value is not None and record.get(field) != value:
            return "item"
    current_hash = None
    if current_settings is not None:
        current_hash = settings_hash(current_settings)
        if failure.get("settings") is not None and settings_hash(failure["settings"]) != current_hash:
            return "project_settings"
    if (current_hash is not None
            and record.get("settings_hash", record.get("settings_sha256")) != current_hash):
        return "settings"
    if record.get("processing_identity") != manual_identity(encoding=(record.get("settings") or {}).get("encoding", "pcm_s16le")):
        return "identity"
    if expected_params is not None:
        manual = record.get("manual_parameters") or {}
        if (manual.get("gain_db") != expected_params.get("gain_db")
                or bool(manual.get("limiter_enabled"))
                   != bool(expected_params.get("limiter_enabled"))):
            return "measurement"
    return None


def build_manual_confirmation(preview_record, item, exception_confirmed=False, *, for_preparation=False):
    """Bind an explicit per-item decision to a verified, immutable preview."""
    if not preview_record.get("preview") or not preview_record.get("manual_adjustment"):
        raise ValueError("请先生成本条音频的手动调整效果预览")
    measurement = preview_record.get("measurement", {})
    if measurement.get("accepted") is not True:
        raise ValueError("手动效果尚未通过真峰值与文件校验")
    # 例外判定唯一实现在 needs_exception（旧对话框与服务的确认链共用）。
    needs_exception_confirmation, loudness_status, _measurement = needs_exception(
        preview_record, for_preparation=for_preparation)
    component = preview_record.get("component") or {}
    component_sha = component.get("sha256") if isinstance(component, dict) else None
    if (not isinstance(component_sha, str) or len(component_sha) != 64 or
            any(character not in "0123456789abcdef" for character in component_sha)):
        raise ValueError("手动预览缺少有效的处理组件身份，请重新生成预览")
    scope = {"schema_version": 1, "project_id": preview_record.get("project_id"),
        "preview_export_id": preview_record.get("export_id"),
        "source_sha256": preview_record.get("source_sha256"), "item": _manual_item_scope(item),
        "settings_hash": preview_record.get("settings_hash"),
        "component_sha256": component_sha,
        "processing_identity": preview_record.get("processing_identity"),
        "manual_parameters": preview_record.get("manual_parameters"),
        "preview_sha256": preview_record.get("export_sha256"),
        "integrated_loudness_status": loudness_status,
        "exception_confirmed": bool(exception_confirmed)}
    if needs_exception_confirmation and not scope["exception_confirmed"]:
        raise ValueError("此条音频需明确确认综合响度例外后才能发布")
    return {"scope": scope, "scope_hash": object_hash(scope)}


def _check_manual_confirmation(project, supplied, record, item, *, frozen_settings=False, for_preparation=False):
    if not isinstance(supplied, dict):
        raise ValueError("手动导出尚未确认；请先试听并确认本条效果")
    scope = supplied.get("scope", {})
    if not isinstance(scope, dict) or supplied.get("scope_hash") != object_hash(scope):
        raise ValueError("手动导出确认记录无效")
    # Submission freezes the task settings. Recheck after processing, since the
    # project can be edited while the worker is preparing its final candidate.
    from .audio_processing import settings_hash
    settings_path = project_record(project, "export_settings.json")
    if not frozen_settings and settings_path.is_file():
        stored = read_json(settings_path)
        if (not isinstance(stored, dict) or
                settings_hash(stored.get("settings", stored)) != record.get("settings_hash")):
            raise ValueError("项目导出设置在处理期间已改变，请重新正常导出并确认")
    component = record.get("component") or {}
    if not isinstance(component, dict) or component.get("sha256") != scope.get("component_sha256"):
        raise ValueError("处理组件已改变，请重新生成手动预览并确认")
    component_path = Path(component.get("path", ""))
    if not component_path.is_file() or file_hash(component_path) != component.get("sha256"):
        raise ValueError("处理组件在处理期间已改变，请重新生成手动预览并确认")
    identifier = safe_id(scope.get("preview_export_id"), "手动预览 ID")
    saved = read_json(contained_path(project, processing_path(project, 'jobs') / identifier / "manifest.json"))
    preview = next((row for row in saved.get("items", []) if row.get("item_id") == item.get("item_id")
        and row.get("manual_adjustment")), None)
    if not saved.get("preview") or preview is None:
        raise ValueError("手动确认找不到对应的真实预览")
    from .project_relocation import preparation_record_view
    preview = preparation_record_view(project, preview)
    if not export_record_is_current(preview, item, record["settings"], verify_file=True):
        raise ValueError("音频、设置或预览已改变，请重新试听并确认")
    expected = build_manual_confirmation(preview, item, exception_confirmed=scope.get("exception_confirmed") is True,
                                         for_preparation=for_preparation)
    if expected != supplied or any(record.get(key) != preview.get(key) for key in
            ("project_id", "source_sha256", "settings_hash", "processing_identity", "manual_parameters", "export_sha256")):
        raise ValueError("确认仅适用于本条音频及此次参数；请重新试听并确认")
    if needs_exception(record, for_preparation=for_preparation)[0] and scope.get("exception_confirmed") is not True:
        raise ValueError("综合响度例外尚未明确确认，未发布")
    return copy.deepcopy(supplied)


def _stage_export_records(project, records):
    """Durably remember the verified temp file IDs before any public rename."""
    with audio_state.transaction(project) as db:
        header = audio_state.read_document(db, "exports", keys={})
        header["pending"] = {row["export_key"]: dict(row, staged_name=temporary.name)
                             for row, temporary in records}
        audio_state.write_document(db, "exports", header, changed={"pending": header["pending"]})


def _register_export(project, records, *, discard=()):
    keys = [row["export_key"] for row in records]
    with audio_state.transaction(project) as db:
        if db is None:
            # Unopened legacy workspaces have no audio database yet.
            path = project_record(project, "audio_exports.json")
            store = _raw_export_records(path)
        else:
            store = audio_state.read_document(db, "exports", keys={"records": keys})
        for record in records:
            previous = store["records"].get(record["export_key"])
            if previous:
                record["previous_export_id"] = previous.get("export_id")
            store["records"][record["export_key"]] = record
        if records:
            store["revision"] = int(store.get("revision", 0)) + len(records)
            store["updated_at"] = utc_now()
        if db is None:
            write_json(path, store)
        else:
            audio_state.write_document(db, "exports", store, changed={"records": keys},
                                       removed={"pending": [*keys, *discard]})


def recover_exports(project):
    """A terminated publisher can leave a prefix of one batch in place."""
    with _publication_lock(project_record(project, "audio_exports.json")):
        pending = audio_state.read_index(project, "exports", filters={"pending": {}})["pending"]
        if not pending:
            return
        completed = []
        for record in pending.values():
            target = Path(record["audio_path"])
            name = record.pop("staged_name", "")
            if name.startswith(".export-") and name.endswith(".tmp") and Path(name).name == name:
                temporary = target.parent / ".export-locks" / name
                if (temporary.is_file() and not temporary.is_symlink()
                        and list(file_identity(temporary.stat())) == record["published_fingerprint"]):
                    _remove_private_copy(temporary)
                    continue
            # A matching name or hash alone does not establish ownership.
            if target.is_file() and not target.is_symlink():
                fingerprint = list(file_identity(target.stat()))
                if (fingerprint[:4] == record["published_fingerprint"][:4]
                        and file_hash(target) == record["export_sha256"]):
                    record["published_fingerprint"] = fingerprint
                    completed.append(record)
        _register_export(project, completed, discard=pending)


def _remove_private_copy(path):
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass  # A transient handle should not obscure a publication error.


def _commit_exports(project, staged, cancelled):
    """Commit one short group. The caller holds the source and target locks."""
    if not staged:
        return [], []
    published, failures = [], []
    with _publication_lock(project_record(project, "audio_exports.json")):
        database = audio_state.enabled(project)
        if database:
            _stage_export_records(project, staged)
        for record, temporary in staged:
            if cancelled and cancelled():
                break
            target = Path(record["audio_path"])
            try:
                if target.is_symlink() or (file_hash(target) if target.is_file() else None) != record["previous_target_sha256"]:
                    raise ValueError("导出目标在发布前发生变化，未覆盖：" + target.name)
                retry_on_transient_handle(lambda: os.replace(str(temporary), str(target)))
            except (ValueError, OSError) as exc:
                failures.append((record, exc))
                continue
            published.append(record)
        try:
            for record in published:
                target = Path(record["audio_path"])
                record["published_fingerprint"] = list(file_identity(target.stat()))
                remember_written(target, record["sha256"])
            if published or database:
                _register_export(project, published, discard=[row["export_key"] for row, _ in staged])
        except Exception:
            # Restore only files still owned by this batch. On interrupted
            # rollback the pending rows allow the next open to reconcile them.
            for record, temporary in staged:
                if temporary.exists():
                    continue
                target = Path(record["audio_path"])
                if (not target.is_file() or target.is_symlink()
                        or list(file_identity(target.stat()))[:4] != record["published_fingerprint"][:4]
                        or file_hash(target) != record["sha256"]):
                    continue
                if record["backup_path"]:
                    shutil.copyfile(record["backup_path"], temporary)
                    retry_on_transient_handle(lambda: os.replace(str(temporary), str(target)))
                else:
                    retry_on_transient_handle(lambda: target.unlink())
            raise
    return published, failures


def _destination_safe(project, destination, protected_paths):
    if destination == project or destination in project.parents:
        raise ValueError("导出目标不能是项目根目录或其父目录")
    roots = protected_project_roots(project)
    from .tool_paths import get_tool_paths
    paths = get_tool_paths()
    if destination == paths.app_root:
        raise ValueError("导出目标不能是应用根目录")
    roots.extend(paths.protected_directories(("tool", ".venv", "voicepack_ui", "voicepack_backend",
        ".git", ".codex", ".agents", ".aws", "packaging")))
    speakers = project / "speakers"
    if speakers.is_dir():
        roots.extend(directory / child for directory in speakers.iterdir() if directory.is_dir()
        for child in ("tasks", "models", "dataset", "reference_cards", "audio/generated", "audio/tracks"))
    if any(destination == root.resolve() or root.resolve() in destination.parents for root in roots):
        raise ValueError("不能导出到任务、模型、数据集、卡片、缓存或原生成音频目录")
    for value in protected_paths:
        if value:
            path = Path(value).resolve()
            if destination == path or destination in path.parents or path in destination.parents:
                raise ValueError("导出目标不能覆盖参考音频或受保护目录")


def _task_reference_paths(request, *, registered_source=False):
    """Protect both task snapshots and original external reference inputs."""
    inputs, parameters = request.get("inputs", {}), request.get("parameters", {})
    paths = [inputs.get(key) for key in ("ref_audio_path", "source_ref_audio_path")]
    if request.get("scope") in ("land", "air") and request.get("source_kind") == "external":
        # Only the record returned by the existing ownership validator can
        # authorize replacing a mapped completed file. Its private source/base
        # remain preserved; ordinary external originals stay protected.
        completed = False
        if registered_source:
            from .land_audio import _completed_identity
            try:
                _completed_identity(request)
                completed = True
            except (ValueError, TypeError, KeyError):
                pass
        if not completed:
            paths.append(request.get("external_source_path"))
    for values in (inputs.get("source_aux_ref_audio_paths", []), parameters.get("aux_ref_audio_paths", [])):
        if isinstance(values, list):
            paths.extend(value for value in values if isinstance(value, str))
    hashes = inputs.get("aux_ref_audio_hashes", [])
    if isinstance(hashes, list):
        for entry in hashes:
            if isinstance(entry, dict):
                paths.extend(entry.get(key) for key in ("path", "source_path"))
    return {Path(value).resolve() for value in paths if isinstance(value, str) and value}


def _protect_reference_target(target, reference_paths):
    resolved = target.resolve()
    for reference in reference_paths:
        if resolved == reference:
            raise ValueError("导出文件不能替换任务的原始参考音频或辅助参考：" + str(reference))
        if target.is_file() and reference.is_file():
            try:
                if os.path.samefile(str(target), str(reference)):
                    raise ValueError("导出目标与参考音频是同一文件，未替换：" + str(reference))
            except OSError:
                pass


def _check_current_source(project, item, source, expected_sha, publication_guard, *, _land_snapshot=None, _playback=False):
    if not source.is_file():
        if expected_sha != item.get("sha256"):
            raise ValueError("退休生成来源与冻结摘要不一致")
        from .audio_tracks import validate_adopted_source_item
        validate_adopted_source_item(project, item, source)
    elif file_hash(source) != expected_sha:
        raise ValueError("源音频已改变，过期任务未发布")
    if item.get("scope") == "land":
        from .land_voicepack import check_land_current_source
        check_land_current_source(project, item, source, expected_sha, _snapshot=_land_snapshot, _preview=_playback)
    elif item.get("trigger_id"):
        from . import audio_state
        from .air_voicepack import STORE_NAME, load_air_store
        if not audio_state.enabled(project) and not project_record(project, STORE_NAME).is_file():
            raise ValueError("空战当前音频记录缺失，未发布过期成果")
        language = item.get("language") or "zh"
        store = load_air_store(project, language=language, slot_ids=(item["trigger_id"],))
        row = store.get("languages", {}).get(language, {}).get("items", {}).get(item["trigger_id"], {})
        current = row.get("current_audio") or {}
        candidate = row.get("pending_generated_audio") or {}
        if (not _playback and item.get("replace_current_only") and candidate.get("audio_id") == item.get("audio_id")
                and candidate.get("replace_prior_audio_id", "") == current.get("audio_id", "")):
            current = candidate
        from .project_paths import read_project_descriptor, project_descriptor_path
        tool_external = (project_descriptor_path(project).is_file()
            and read_project_descriptor(project).get("workflow") == "tools"
            and current.get("source_kind") in ("external", "silence"))
        # Playback authenticates the committed clip even when its line is now stale.
        # Preparation and publishing still require the live text revision.
        text_revision = current.get("text_revision") if tool_external or _playback else row.get("text_revision")
        if (current.get("audio_id") != item.get("audio_id") or current.get("sha256") != expected_sha or
                (_playback and any(current.get(k) != item.get(k) for k in ("speaker_id", "task_id", "text"))) or
                text_revision != item.get("text_revision")):
            if "replace_prior_track" in item and candidate.get("audio_id") == item.get("audio_id"):
                raise GeneratedSlotChanged("生成期间台词或音轨已改变，请重新确认；已保留当前音轨。")
            raise ValueError("当前音频或文本修订已改变，旧导出未覆盖最新成果")
    if publication_guard is not None and publication_guard(copy.deepcopy(item)) is False:
        raise ValueError("音频修订已改变，发布已拒绝")


def _private_source(project, item, source, work, cancelled):
    """Copy immutable input and reconstruct edits from original spans, never an export."""
    def duplicate(original, target, expected):
        digest = hashlib.sha256()
        with Path(original).open("rb") as input_file, target.open("xb") as output:
            while True:
                if cancelled and cancelled():
                    raise AudioExportCancelled("音频处理已取消")
                chunk = input_file.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        if expected and digest.hexdigest() != expected:
            raise ValueError("源音频 SHA-256 与冻结任务不一致")
        remember_written(target, digest.hexdigest())
        return digest.hexdigest()
    current = work / "input.wav"
    state = item.get("edit_state")
    metadata = None
    if not state and item.get("source_kind") == "external" and item.get("sha256"):
        from .audio_io import cached_value, peek_value
        metadata = peek_value(source, "source_info")
    actual = duplicate(source, current, item.get("sha256"))
    if metadata is not None:
        # The private bytes just matched this registered source's digest.
        cached_value(current, "source_info", lambda: metadata)
    if state:
        from .audio_edits import write_edit_wave
        original = contained_path(project, state["original_path"])
        raw = work / "original.wav"
        duplicate(original, raw, state["original_sha256"])
        private_state = copy.deepcopy(state)
        private_state["original_path"] = str(raw)
        rendered = write_edit_wave(raw, private_state, work / "rendered.wav")
        if rendered["sha256"] != actual:
            raise ValueError("当前音频与冻结裁剪记录不一致，未累计处理导出副本")
        current = Path(rendered["path"])
    return current, actual


@project_writer('project_path')
def export_audio_items(items, destination, *, project_path, speaker_id, task_id,
                       project_id="", selected_item_ids=None, protected_paths=(),
                       cancelled=None, progress=None, sample_rate=None, ffmpeg_path=None,
                       settings=None, preview=False, replace_existing=False, expected_targets=None,
                       publication_guard=None, export_id=None, processing_policy=None,
                       manual_parameters=None, manual_confirmation=None, manual_failure_id=None,
                       purpose="export", prepared_records=None, track_records=None, processed_candidate=None,
                       slot_manual_preview=False, direct_track_export=False):
    """Legacy calls retain their new-folder contract; configured calls publish per item.

    expected_targets is the exact absolute-target -> SHA/None snapshot confirmed
    by the user. A changed target is never overwritten, including after a prompt.
    preview shares this measured pipeline but only writes project-private cache.
    """
    if settings is None:
        if purpose != "export" or prepared_records is not None or track_records is not None or direct_track_export:
            raise ValueError("处理准备及准备结果发布必须使用项目导出设置")
        if manual_parameters is not None:
            raise ValueError("手动补救必须使用项目导出设置及逐条确认，不能使用旧版导出入口")
        return _legacy_export_audio_items(items, destination, project_path=project_path,
            speaker_id=speaker_id, task_id=task_id, project_id=project_id,
            selected_item_ids=selected_item_ids, protected_paths=protected_paths,
            cancelled=cancelled, progress=progress, sample_rate=sample_rate, ffmpeg_path=ffmpeg_path)
    from .audio_processing import (ProcessingCancelled, component_identity, process_audio,
        processing_identity, processing_settings, settings_hash)
    from .pcm_wav import WIDTHS
    manual_mode = manual_parameters is not None
    track_mode = track_records is not None
    publication_inputs = {} if direct_track_export else None
    if direct_track_export and not track_mode:
        raise ValueError("制作页导出必须提供当前音轨")
    if purpose not in ("export", "prepare") or (purpose == "prepare" and not preview):
        raise ValueError("音频处理用途无效；准备阶段只能写私有预览")
    if prepared_records is not None and preview:
        raise ValueError("已准备结果只能用于正式发布，不能重复处理为预览")
    if track_mode and (preview or purpose != "export" or prepared_records is not None or manual_mode):
        raise ValueError("音轨只能进行独立格式发布；不能混用声音处理或准备入口")
    if track_mode:
        from .audio_tracks import (delivery_specification, render_track_delivery, track_publication_guard,
            validate_track_record)
    encoding = settings.get("encoding", "pcm_s16le")
    if manual_mode:
        from .manual_audio_processing import manual_identity, process_manual_audio, _parameters
        current_identity = manual_identity(encoding=encoding)
        manual_parameters = _parameters(copy.deepcopy(manual_parameters))
    elif direct_track_export:
        current_identity = {"algorithm_id": "current-track-delivery-v1"}
    else:
        current_identity = processing_identity(automatic_prepare=purpose == "prepare", encoding=encoding)
    project = Path(project_path).resolve()
    safe_id(speaker_id)
    safe_id(task_id)
    settings_snapshot = copy.deepcopy(settings)
    identity = copy.deepcopy(processing_policy) if processing_policy is not None else current_identity
    if not track_mode and identity != current_identity:
        raise ValueError("处理算法或参数已更新，请重新提交音频处理任务")
    processing = processing_settings(settings_snapshot)
    signature = settings_hash(settings_snapshot)
    remedy = None
    if manual_mode:
        identifier = safe_id(manual_failure_id, "手动补救 ID")
        matches = read_manual_failures(project, failure_id=identifier,
            include_resolved=prepared_records is not None or purpose == "prepare")
        remedy = matches[0] if matches else None
        if not remedy or remedy.get("project_id") != project_id:
            raise ValueError("此音频没有当前可手动补救的导出失败记录")
        if settings_hash(remedy["settings"]) != signature:
            raise ValueError("导出设置已改变，原例外范围失效；请重新正常导出")
        current_settings = project_record(project, "export_settings.json")
        if purpose != "prepare" and current_settings.is_file():
            stored = read_json(current_settings)
            if settings_hash(stored.get("settings", stored)) != signature:
                raise ValueError("项目导出设置已改变，请重新正常导出后调整")
    if ffmpeg_path is None and not track_mode:
        from .tool_paths import get_tool_paths
        paths = get_tool_paths()
        ffmpeg_path = getattr(paths, "export_ffmpeg", None)
        if ffmpeg_path is None:
            raise ValueError("未配置隔离导出 FFmpeg；不会静默使用旧 GSV 组件")
    component = None if track_mode else component_identity(ffmpeg_path)
    export_id = safe_id(export_id or uuid.uuid4().hex, "导出 ID")
    # Sibling export jobs share initially missing ancestors. On Windows, creating
    # one during another worker's resolve() can leave only one path extended.
    # Serialize just the directory setup, keeping the containment check intact.
    with _lock(project):
        job = contained_path(project, processing_path(project, 'jobs') / export_id)
        job.mkdir(parents=True, exist_ok=False)
        destination = Path(destination).resolve()
        if not preview:
            _destination_safe(project, destination, protected_paths)
            destination.mkdir(parents=True, exist_ok=True)
    selected = None if selected_item_ids is None else set(selected_item_ids)
    rows = [(index, copy.deepcopy(item)) for index, item in enumerate(items, 1)
        if item.get("status") == "succeeded" and (selected is None or item.get("item_id") in selected)]
    if not rows:
        raise ValueError("没有可导出或预览的成功音频")
    expected = {str(Path(path).resolve()).casefold(): value for path, value in (expected_targets or {}).items()}
    manifest = {"schema_version": 2, "export_id": export_id, "project_id": project_id,
        "speaker_id": speaker_id, "task_id": task_id, "destination": str(destination),
        "preview": bool(preview), "created_at": utc_now(), "settings": settings_snapshot,
        "purpose": purpose,
        "settings_hash": signature, "processing_identity": identity,
        "manual_adjustment": manual_mode, "manual_parameters": manual_parameters,
        "manual_failure_id": manual_failure_id,
        "component": component, "items": [], "failures": [],
        "warnings": [],
        "cancelled": False, "stats": {"selected": len(rows), "exported": 0, "failed": 0}}
    write_json(job / "request.json", {**manifest, "input_items": [item for _, item in rows],
        "expected_targets": expected, "replace_existing": bool(replace_existing)})
    names = set()
    reference_paths = {Path(value).resolve() for value in protected_paths if value}
    private_track_paths = set()
    reference_tasks = set()
    task_dirs = {}
    # Collect before the first publication: one item's output must not overwrite
    # another selected item's original reference. Full ownership is still
    # validated independently inside the per-item loop.
    for _, candidate in rows:
        if direct_track_export:
            reference_paths.update(_task_reference_paths(candidate, registered_source=True))
            clip = track_records.get(candidate["item_id"]) or {}
            for field in ("audio_path", "base_audio_path", "raw_source_path", "source_path", "gain_source_path", "delivery_path"):
                if clip.get(field):
                    private_track_paths.add(Path(clip[field]).resolve())
        try:
            owner_speaker = safe_id(candidate.get("speaker_id") or speaker_id)
            owner_task = safe_id(candidate.get("task_id") or task_id)
            if (owner_speaker, owner_task) in reference_tasks:
                continue
            reference_tasks.add((owner_speaker, owner_task))
            if owner_speaker not in task_dirs:
                task_dirs[owner_speaker] = speaker_path(project, owner_speaker, "tasks")
            state = read_json(task_dirs[owner_speaker] / owner_task / "state.json")
            reference_paths.update(_task_reference_paths(state.get("request", {})))
        except (ValueError, OSError, TypeError):
            pass
    def diagnostic_write(path, value):
        try:
            write_json(path, value)
        except (OSError, ValueError, TypeError) as exc:
            warning = {"path": str(path), "error": "诊断清单保存失败；已发布并登记的成功音频保留：" + str(exc)}
            if warning not in manifest["warnings"]:
                manifest["warnings"].append(warning)
    def stage_file(locks, item, track_record, processed, record):
        name = record["filename"]
        target = destination / name
        locks.enter_context(_publication_lock(target))
        if direct_track_export and target.resolve() in private_track_paths:
            raise ValueError("导出目标不能覆盖在轨原文件：" + str(target))
        _protect_reference_target(target, reference_paths)
        if target.is_symlink():
            raise ValueError("导出目标是符号链接，未替换其他位置的文件")
        key_target = str(target.resolve()).casefold()
        previous_sha = file_hash(target) if target.is_file() else None
        if target.exists() and not target.is_file():
            raise ValueError("目标不是普通文件：" + str(target))
        if expected_targets is not None and (key_target not in expected or expected[key_target] != previous_sha):
            raise ValueError("导出目标在确认后已改变，未覆盖：" + name)
        if previous_sha is not None and (not replace_existing or expected_targets is None):
            raise ValueError("同名文件需明确确认替换并保留备份：" + name)
        staging = destination / ".export-locks"
        if staging.resolve().parent != destination:
            raise ValueError("导出暂存目录指向其他位置")
        handle, temporary = tempfile.mkstemp(prefix=".export-", suffix=".tmp", dir=str(staging))
        os.close(handle)
        temporary = Path(temporary)
        locks.callback(_remove_private_copy, temporary)
        if track_mode and not processed["sha256"]:
            processed["sha256"] = copy_verified(processed["path"], temporary, cancelled=cancelled)
        else:
            copy_verified(processed["path"], temporary, processed["sha256"], cancelled=cancelled)
        if cancelled and cancelled():
            raise AudioExportCancelled("导出已取消")
        if not direct_track_export:
            _check_current_source(project, item, source, digest, publication_guard)
        if (file_hash(target) if target.is_file() else None) != previous_sha:
            raise ValueError("导出目标在发布前发生变化，未覆盖：" + name)
        backup = ""
        if previous_sha is not None:
            backup_file = destination / ".backups" / export_id / name
            backup_file.parent.mkdir(parents=True, exist_ok=True)
            if backup_file.exists():
                raise ValueError("备份路径已存在，未覆盖已有备份")
            copy_verified(target, backup_file, previous_sha, cancelled=cancelled)
            backup = str(backup_file)
        if manual_mode:
            # Consent must still describe the current source,
            # settings and component when the file is committed.
            _check_current_source(project, item, source, digest, publication_guard)
            _check_manual_confirmation(project,
                (manual_confirmation or {}).get(item.get("item_id")), record, item)
        if not direct_track_export and prepared_record:
            validate_prepared_record(project, prepared_record, item,
                settings_snapshot, ffmpeg_path, cancelled=cancelled)
        if track_mode and not direct_track_export:
            validate_track_record(project, track_record, item, cancelled=cancelled)
        snapshot = temporary.stat()
        record.update(audio_path=str(target), sha256=processed["sha256"], export_sha256=processed["sha256"],
                      backup_path=backup, previous_target_sha256=previous_sha, size=snapshot.st_size,
                      published_fingerprint=list(file_identity(snapshot)))
        return record, temporary

    def finish_record(record):
        manifest["items"].append(record)
        manifest["stats"]["exported"] += 1
        if not preview:
            try:
                _resolve_manual_failure(project, record)
            except (OSError, ValueError, TypeError) as exc:
                manifest["warnings"].append({"error": "文件已发布，但补救状态保存失败：" + str(exc)})

    def checkpoint(number):
        if number < len(rows) and number % 64 == 0:
            diagnostic_write(job / "manifest.json", manifest)
        if progress:
            progress(number, len(rows))

    batch = []
    batch_delivery = direct_track_export and audio_state.enabled(project)

    def flush_batch():
        if not batch:
            return
        from .audio_tracks import delivery_batch_guard
        staged, errors = [], []
        try:
            with delivery_batch_guard(project, [entry[0] for entry in batch]) as check, ExitStack() as locks:
                for candidate, track, result, receipt, _ in batch:
                    if cancelled and cancelled():
                        manifest["cancelled"] = True
                        break
                    try:
                        check(candidate, track)
                        if publication_guard is not None and publication_guard(copy.deepcopy(candidate)) is False:
                            raise ValueError("当前音轨已改变，未发布")
                        staged.append(stage_file(locks, candidate, track, result, receipt))
                    except (AudioExportCancelled, ProcessingCancelled):
                        manifest["cancelled"] = True
                        break
                    except Exception as exc:
                        errors.append((receipt, exc))
                published, rejected = _commit_exports(project, staged, cancelled)
                errors.extend(rejected)
                if len(published) + len(rejected) != len(staged):
                    manifest["cancelled"] = True
        except Exception as exc:
            published = []
            errors = [(entry[3], exc) for entry in batch]
        for receipt in published:
            finish_record(receipt)
        if errors:
            paths = {id(entry[3]): entry[4] for entry in batch}
            for receipt, exc in errors:
                directory = paths[id(receipt)]
                failure = {field: receipt[field] for field in
                           ("item_id", "trigger_id", "filename", "speaker_id", "task_id")}
                failure.update(purpose=purpose, error=str(exc), log_directory=str(directory),
                               category="publication_error", remediable=False)
                manifest["failures"].append(failure)
                manifest["stats"]["failed"] += 1
                diagnostic_write(directory / "error.json", failure)
        batch.clear()

    for number, (index, item) in enumerate(rows, 1):
        if cancelled and cancelled():
            manifest["cancelled"] = True
            break
        work = job / ("item_%04d" % number)
        phase = "input_validation"
        try:
            work.mkdir()
            item_speaker = safe_id(item.get("speaker_id") or speaker_id)
            item_task = safe_id(item.get("task_id") or task_id)
            item.setdefault("speaker_id", item_speaker)
            item.setdefault("task_id", item_task)
            if manual_mode and _manual_item_scope(item) != _manual_item_scope(remedy["item"]):
                raise ValueError("音频修订或归属已改变，原补救记录失效")
            track_record = (track_records or {}).get(item.get("item_id"))
            if track_mode and not track_record:
                raise ValueError("该音频尚无已确认的不可变底稿，请先准备音频")
            if direct_track_export:
                # Keep historical source attribution on the receipt. Only the current
                # clip is an input to production delivery.
                source = Path(track_record["source_path"])
            else:
                source = audio_input_path(project, item_speaker,
                    resolve_project_path(project, item.get("audio_path") or item.get("path", "")), item)
                retired_track = track_mode and bool((track_records or {}).get(item.get("item_id"), {}).get("source_adoption"))
                if (source.suffix.lower() != ".wav" or
                        (not retired_track and (not source.is_file() or not source.stat().st_size))):
                    raise ValueError("源 WAV 不存在或为空：" + str(source))
                owner_request = _validate_item_owner(project, source, item, item_speaker, item_task, project_id)
                reference_paths.update(_task_reference_paths(owner_request, registered_source=True))
            if track_mode and len(rows) > 1 and not item.get("filename"):
                raise ValueError("批量发布需明确每条导出文件名，未静默使用默认编号")
            name = item.get("filename") or "%04d.wav" % index
            from .air_voicepack import validate_filename, _lock as air_lock
            validate_filename(name)
            if name.casefold() in names:
                raise ValueError("导出文件名重复（不区分大小写）：" + name)
            names.add(name.casefold())
            if not preview and not direct_track_export:
                _protect_reference_target(destination / name, reference_paths)
            if track_mode:
                if not direct_track_export:
                    validate_track_record(project, track_record, item, cancelled=cancelled)
                private, digest = None, item["sha256"]
            else:
                private, digest = _private_source(project, item, source, work, cancelled)
            if track_mode and not direct_track_export:
                key = object_hash({"base_sha256": track_record["base_sha256"],
                    "frozen_processing_snapshot": {"settings": processing_settings(track_record["settings"]),
                        "processing_identity": track_record["processing_identity"],
                        "manual_parameters": track_record.get("manual_parameters")},
                    "edit_revision": track_record["edit_revision"],
                    "clip_sha256": track_record["export_sha256"],
                    "delivery_specification": delivery_specification(settings_snapshot, track_record),
                    "current_delivery": track_record.get("delivery_path")})
            elif not track_mode:
                edit = item.get("edit_state") or {}
                effective_edit = {field: edit.get(field) for field in ("original_sha256", "segments", "rate", "channels", "width")}
                key = object_hash({"source_sha256": digest, "effective_edit": effective_edit,
                    "settings": processing, "component_sha256": component["sha256"],
                    "processing_identity": identity,
                    **({"preparation_scope": _manual_item_scope(item)} if purpose == "prepare" else {}),
                    **({"manual_parameters": manual_parameters} if manual_mode else {})})
                cache = contained_path(project, processing_path(project, 'cache') / key)
                cache_wave, cache_meta = cache / "preview.wav", cache / "metadata.json"
            cached = None
            if preview and processed_candidate is None and cache_wave.is_file() and cache_meta.is_file():
                try:
                    cached = read_json(cache_meta)
                    if (cached.get("cache_key") != key or cached.get("sha256") != file_hash(cache_wave) or
                            cached.get("processing_identity") != identity or
                            cached.get("processed", {}).get("sha256") != cached.get("sha256") or
                            cached.get("processed", {}).get("measurement", {}).get("processing_identity") != identity or
                            cached.get("processed", {}).get("measurement", {}).get("accepted") is not True):
                        cached = None
                except (ValueError, OSError, TypeError):
                    cached = None
            prepared_record = (prepared_records or {}).get(item.get("item_id"))
            if track_mode:
                phase = "delivery"
                processed = render_track_delivery(project, item, track_record, settings_snapshot,
                    ffmpeg_path, cancelled=cancelled, work_directory=work / "delivery",
                    direct_track_export=direct_track_export)
                if direct_track_export:
                    key = object_hash({"clip_sha256": track_record["export_sha256"],
                        "delivery_specification": processed["delivery_specification"],
                        "conversion_component": processed["conversion_component"]})
            elif prepared_records is not None:
                if not prepared_record:
                    raise ValueError("该音频尚无已确认的处理结果，请先准备音频")
                from .audio_preparation import validate_prepared_record
                validate_prepared_record(project, prepared_record, item, settings_snapshot,
                    ffmpeg_path, cancelled=cancelled, work_directory=work / "prepared_verification", remeasure=True)
                if prepared_record.get("cache_key") != key:
                    raise ValueError("准备结果与当前源、裁剪、处理参数或组件不匹配")
                processed = {"path": prepared_record["audio_path"], "sha256": prepared_record["export_sha256"],
                    "measurement": copy.deepcopy(prepared_record["measurement"]),
                    "sample_rate": prepared_record["sample_rate"], "channels": prepared_record["channels"]}
            elif processed_candidate is not None:
                if (purpose != "prepare" or manual_mode or len(rows) != 1
                        or processed_candidate["source_sha256"] != digest
                        or processed_candidate["settings_hash"] != signature
                        or processed_candidate["component_sha256"] != component["sha256"]
                        or processed_candidate["processed"]["measurement"]["processing_identity"] != identity):
                    raise ValueError("候选处理结果与当前生成来源或冻结设置不一致")
                processed = processed_candidate["processed"]
            elif cached:
                processed = cached["processed"]
                processed["path"] = str(cache_wave)
            else:
                def stage(name):
                    write_json(work / "stage.json", {"stage": name, "updated_at": utc_now()})
                phase = "processing"
                processor = process_manual_audio if manual_mode else process_audio
                processor_arguments = ({"manual_parameters": manual_parameters} if manual_mode else
                    {"automatic_prepare": purpose == "prepare"})
                if slot_manual_preview and manual_mode and preview and purpose == "prepare":
                    processor_arguments["combined_scans"] = True
                processed = processor(private, work / "processing", processing, ffmpeg_path,
                    cancelled=cancelled, stage=stage, processing_policy=identity, **processor_arguments)
            record = {"item_id": item.get("item_id", str(index)), "status": "succeeded",
                "export_id": export_id, "export_key": item_export_key(item, item_speaker, item_task),
                "speaker_id": item_speaker, "task_id": item_task, "project_id": project_id,
                "trigger_id": item.get("trigger_id", ""), "language": item.get("language", ""),
                "text": item.get("text", ""), "text_revision": item.get("text_revision"),
                "audio_id": item.get("audio_id"), "source_path": str(source), "source_sha256": digest,
                "original_path": item.get("original_path", str(source)),
                "original_sha256": item.get("original_sha256", digest),
                "edit_manifest": item.get("edit_manifest", ""), "edit_state": item.get("edit_state"),
                "filename": name, "settings": settings_snapshot, "settings_hash": signature,
                "settings_sha256": signature, "component": processed.get("conversion_component", component),
                "processing_identity": identity,
                "measurement": processed["measurement"], "sample_rate": processed["sample_rate"],
                "channels": processed["channels"], "sample_width": WIDTHS[encoding], "encoding": encoding,
                "created_at": utc_now(),
                "log_directory": str(work / "processing"), "cache_key": key, "preview": bool(preview)}
            if item.get("scope") == "land" or item.get("scope") == "air" and item.get("source_kind") in ("external", "silence"):
                record.update(scope=item["scope"],
                    source_id=item.get("source_id"), source_kind=item.get("source_kind"))
                if item["scope"] == "land":
                    record["land_slot_id"] = item.get("land_slot_id")
            if prepared_record:
                record.update(preparation_id=prepared_record["preparation_id"],
                    reused_prepared_audio=True, prepared_log_directory=prepared_record.get("log_directory", ""),
                    log_directory=str(work / "prepared_verification"))
            if track_mode:
                for field in ("track_id", "base_id", "base_audio_path", "base_sha256", "base_specification",
                        "original_specification", "source_item", "raw_source_path", "raw_source_sha256",
                        "legacy_edit_state", "edit_state", "edit_revision", "edit_history", "preparation_id",
                        "processing_identity", "settings", "settings_hash", "settings_sha256",
                        "manual_adjustment", "manual_parameters",
                        "manual_confirmation", "manual_failure_id", "export_label"):
                    if field in track_record:
                        record[field] = copy.deepcopy(track_record[field])
                record.update(kind="audio_track_export", project_path=str(project),
                    delivery_label="复制当前在轨 WAV",
                    base_processing_label=track_record.get("export_label", "生成后自动处理已确认"),
                    base_processing_component=copy.deepcopy(track_record.get("component")),
                    current_clip_audio_path=track_record["audio_path"],
                    current_clip_sha256=track_record["export_sha256"],
                    clip_specification=copy.deepcopy(track_record["clip_specification"]),
                    delivery_specification=copy.deepcopy(processed["delivery_specification"]),
                    conversion_component=copy.deepcopy(processed["conversion_component"]),
                    reused_clip_bytes=processed["reused_clip_bytes"], format_only=not track_record.get("gain_db"),
                    reused_prepared_audio=True, log_directory=str(work / "delivery"))
            if manual_mode:
                status = processed["measurement"].get("integrated_loudness_status")
                label = {"unmeasurable": "手动调整 · 综合响度不可测", "target_unmet": "手动调整 · 目标响度未达标",
                    "met": "手动调整 · 响度达标"}.get(status, "手动调整")
                record.update(manual_adjustment=True, manual_parameters=manual_parameters,
                    manual_failure_id=manual_failure_id, export_label=label,
                    export_sha256=processed["sha256"])
                if not preview:
                    phase = "confirmation"
                    record["manual_confirmation"] = _check_manual_confirmation(project,
                        (manual_confirmation or {}).get(item.get("item_id")), record, item)
            phase = "publication"
            if batch_delivery:
                if batch and any(batch[0][0].get(field) != item.get(field)
                                 for field in ("scope", "language")):
                    flush_batch()
                    if manifest["cancelled"]:
                        break
                batch.append((item, track_record, processed, record, work))
                if number % 16 == 0 or number == len(rows):
                    flush_batch()
                    if manifest["cancelled"]:
                        break
                    checkpoint(number)
                continue
            # Hold the same air-store lock used by crop/regeneration adoption so
            # a source revision cannot change between validation and publication.
            with (track_publication_guard(project, item, track_record, cancelled,
                    direct_track_export=direct_track_export, snapshots=publication_inputs) if track_mode else
                    _item_source_guard(project, item)):
                if not direct_track_export:
                    _check_current_source(project, item, source, digest, publication_guard)
                elif publication_guard is not None and publication_guard(copy.deepcopy(item)) is False:
                    raise ValueError("当前音轨已改变，未发布")
                if cancelled and cancelled():
                    raise AudioExportCancelled("导出已取消")
                if preview:
                    with _publication_lock(cache_wave):
                        if not cached:
                            cache.mkdir(parents=True, exist_ok=True)
                            tmp = cache / ("." + export_id + ".wav")
                            copy_verified(processed["path"], tmp, processed["sha256"], cancelled=cancelled)
                            # 缓存换入是朴素原子写（复制→校验→换入→写元数据），没有 journal
                            # 续跑状态：有效性由「preview.wav 与 metadata.json 成在且 sha256 相符」
                            # 重新判定，所以换入被瞬时句柄挡住时重试安全，失败时仍然成对缺失。
                            retry_on_transient_handle(lambda: os.replace(str(tmp), str(cache_wave)))
                            remember_written(cache_wave, processed["sha256"])
                            write_json(cache_meta, {"cache_key": key, "sha256": processed["sha256"],
                                "processing_identity": identity, "processed": processed, "created_at": utc_now()})
                        record.update(audio_path=str(cache_wave), sha256=processed["sha256"],
                            export_sha256=processed["sha256"], cache_hit=bool(cached), size=cache_wave.stat().st_size)
                else:
                    with ExitStack() as locks:
                        staged = stage_file(locks, item, track_record, processed, record)
                        done, rejected = _commit_exports(project, [staged], cancelled)
                        if rejected:
                            raise rejected[0][1]
                        if not done:
                            raise AudioExportCancelled("导出已取消")
            if purpose == "prepare" and preview:
                from . import compact_audio_storage
                if compact_audio_storage.enabled(project):
                    from .project_relocation import internal_reference
                    # Only this new, privately created job is enumerated. This
                    # is not a scan of a user's project/cache/history.
                    temporary_audio = list(work.rglob("*.wav"))
                    if cache_wave.is_file():
                        temporary_audio.append(cache_wave)
                    record["managed_temporary_audio"] = [{
                        "path": internal_reference(project, compact_audio_storage.regular_file(path)),
                        "sha256": file_hash(path), "size": path.stat().st_size}
                        for path in dict.fromkeys(temporary_audio)]
                    record["managed_temporary_storage"] = compact_audio_storage.STORAGE_MODE
            finish_record(record)
        except (AudioExportCancelled, ProcessingCancelled):
            manifest["cancelled"] = True
            diagnostic_write(work / "error.json", {"cancelled": True, "updated_at": utc_now()})
            break
        except Exception as exc:
            failure = {"item_id": item.get("item_id", str(index)), "trigger_id": item.get("trigger_id", ""),
                "purpose": purpose,
                "filename": item.get("filename", ""), "error": str(exc), "log_directory": str(work),
                "speaker_id": item.get("speaker_id") or speaker_id, "task_id": item.get("task_id") or task_id,
                "category": getattr(exc, "category", "publication_error" if phase == "publication" else phase + "_error"),
                "remediable": bool(phase == "processing" and getattr(exc, "remediable", False))}
            if track_mode:
                details = copy.deepcopy(getattr(exc, "details", {}))
                failure.update(details=details, remediable=False)
                for field in ("actual_true_peak_dbtp", "max_true_peak_dbtp", "native_specification",
                        "source_item", "source_scope"):
                    if field in details:
                        failure[field] = details[field]
            if manual_mode and phase == "processing":
                # The remedy UI needs the verified peak prediction to request
                # limiter consent; this is not a new automatic loudness failure.
                failure["details"] = copy.deepcopy(getattr(exc, "details", {}))
            if failure["remediable"] and not manual_mode and (not preview or purpose == "prepare"):
                details = copy.deepcopy(getattr(exc, "details", {}))
                source_info = details.get("source_specification") or details.get("prepared_specification") or {}
                failure.update(failure_id=uuid.uuid4().hex, status="pending", project_id=project_id,
                    project_path=str(project), item=copy.deepcopy(item), settings=settings_snapshot,
                    destination=str(destination), source_sha256=item.get("sha256"),
                    source_duration=source_info.get("duration"), details=details,
                    protected_paths=[str(path) for path in reference_paths], created_at=utc_now())
                try:
                    _store_manual_failure(project, failure)
                except (ValueError, OSError, TypeError) as save_error:
                    failure["remediable"] = False
                    manifest["warnings"].append({"error": "补救记录未保存，请重新导出：" + str(save_error)})
            manifest["failures"].append(failure)
            manifest["stats"]["failed"] += 1
            diagnostic_write(work / "error.json", failure)
        flush_batch()
        checkpoint(number)
    flush_batch()
    manifest["stats"]["unprocessed"] = len(rows) - len(manifest["items"]) - len(manifest["failures"])
    if cancelled and cancelled():
        manifest["cancelled"] = True
    manifest["completed_at"] = utc_now()
    manifest["log_directory"] = str(job)
    diagnostic_write(job / "manifest.json", manifest)
    if not preview:
        # Unique names retain each batch's provenance; never replace a user's
        # previous manifest or imply failed rows were exported.
        diagnostic_write(destination / ("manifest_" + export_id + ".json"), manifest)
    return manifest
