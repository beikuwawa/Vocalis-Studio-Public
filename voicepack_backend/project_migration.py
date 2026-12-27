"""Migration inventory, verified staging, domain trial and safe publication.

A layout migration must pass domain-specific lineage validators before its
destination is published and offered for index registration.
Historical JSON, lists, logs and model files are copied byte for byte.
"""
import copy
import hashlib
import os
import shutil
import stat
import time
import uuid
from pathlib import Path

from .project_paths import (AIR_LANGUAGES, ProjectPaths, RECORDS, project_identity, speaker_path,
    project_descriptor_path, read_project_descriptor, compact_storage)
from .storage import read_audio_track_index, read_json, write_json, file_hash, object_hash, utc_now, safe_id, contained_path


MARKER = ".vocalis-migration.json"
ACTIVE = {"queued", "preflighting", "preflight", "running", "cancelling"}
PATH_FIELDS = frozenset((
    "project_path", "task_dir", "dataset_path", "models_path", "audio_path", "path",
    "source_path", "original_path", "raw_source_path", "base_audio_path", "edit_manifest",
    "request_task_path", "reference_audio", "reference_audio_path", "ref_audio_path",
    "audio_dir", "list_path", "annotation_path", "annotation_metadata_path",
    "asr_metadata_path", "output_dir", "output_path", "model_path", "gpt_export",
    "sovits_export", "gpt_run", "sovits_run", "checkpoint_path", "export_root",
    "template_path", "saved_path", "last_saved_path", "sovits_pretrained_g",
    "sovits_pretrained_d", "gpt_pretrained", "bert_path", "hubert_path",
    'metadata_path', 'manifest_path', 'transcript_path', 'source_audio_path',
    'source_ref_audio_path', 'config_path', 'final_export', 'final_checkpoint',
))
PATH_ARRAY_FIELDS = frozenset(('outputs','exports','checkpoints','expected_outputs',
    'aux_ref_audio_paths','source_aux_ref_audio_paths'))


class MigrationError(ValueError):
    pass


class MigrationCancelled(MigrationError):
    pass


def _save_journal(path, journal):
    # Windows scanners can briefly hold the destination during ReplaceFile.
    # Retry only that atomic transaction, never fall back to direct overwrite.
    for attempt in range(4):
        try:
            write_json(path, journal)
            return
        except PermissionError as exc:
            if attempt == 3 or getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            time.sleep(.05 * (attempt + 1))


def _cancel(cancelled):
    if cancelled and cancelled():
        raise MigrationCancelled("迁移已取消；原项目未改动，暂存副本可恢复。")


def _stat(path):
    value = path.stat()
    return {"size": value.st_size, "mtime_ns": value.st_mtime_ns}


def _linked(path):
    value = path.lstat()
    return path.is_symlink() or bool(getattr(value, "st_file_attributes", 0) & 0x400)


def _walk(root, cancelled=None):
    """No recursive following of junctions, symlinks or other reparse points."""
    stack = [Path(root)]
    while stack:
        directory = stack.pop()
        for path in sorted(directory.iterdir(), key=lambda p: p.name.casefold()):
            from .project_access import LOCK_NAME, STATE_NAME
            if directory == Path(root) and path.name in (LOCK_NAME, STATE_NAME):
                continue
            _cancel(cancelled)
            if _linked(path):
                yield path, "link"
            elif path.is_dir():
                stack.append(path)
            elif path.is_file():
                yield path, "file"
            else:
                yield path, "special"


def _relative(path, root):
    try:
        return Path(path).resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return None


def _references(document):
    """Field inventory only; never replace arbitrary strings or transcript text."""
    def visit(node, address):
        if isinstance(node, dict):
            for key, value in node.items():
                child = address + [str(key)]
                if key in PATH_FIELDS and isinstance(value, str) and value:
                    yield child, value
                elif key in PATH_ARRAY_FIELDS and isinstance(value, list):
                    for index, entry in enumerate(value):
                        if isinstance(entry,str) and entry:
                            yield child+[str(index)],entry
                elif isinstance(value, (list, dict)):
                    yield from visit(value, child)
        elif isinstance(node, list):
            for index, value in enumerate(node):
                yield from visit(value, address + [str(index)])
    return visit(document, [])


def _language(request):
    value = request.get("parameters", {}).get("air_voicepack", {}).get("language")
    value = value or request.get("parameters", {}).get("text_lang") or request.get("parameters", {}).get("language")
    return {"all_zh": "zh", "all_ja": "jp", "ja": "jp", "en": "en", "zh": "zh", "jp": "jp", "ru": "ru"}.get(value)


def _destination(relative, config, task_languages, base_languages, registered_exports, trained_exports=None):
    parts = relative.parts
    if config.get("layout_version", 1) == 2:
        return relative, "normalized_existing"
    if len(parts) == 1:
        if parts[0] == "project.json":
            return relative, "descriptor"
        if parts[0] in RECORDS:
            return Path("项目内部") / RECORDS[parts[0]] / parts[0], "authority_record"
    if parts[0] == "lyrics":
        return Path("台词/导入原表").joinpath(*parts[1:]), "lyrics_source"
    if parts[:2] == ("air_voicepack", "lyrics"):
        for language in AIR_LANGUAGES:
            if relative.stem.endswith("_" + language):
                return Path("台词") / language / relative.name, "lyrics_saved"
    if parts[:2] == ("air_voicepack", "mapping"):
        return Path("项目内部/项目状态与映射/air_mapping").joinpath(*parts[2:]), "mapping"
    if parts[0] == "audio_processing":
        role = "缓存" if len(parts) > 1 and parts[1] in ("cache", "delivery") else "任务与处理记录"
        return Path("项目内部") / role / relative, "processing"
    if parts[0] == ".export-locks":
        return Path("项目内部/导出与分配记录") / relative, "lock"
    if parts[0] == "exports" and len(parts) >= 4 and parts[1] == "air" and parts[2] in AIR_LANGUAGES:
        if relative.as_posix() in registered_exports:
            return Path("导出成品") / parts[2] / "all" / Path(*parts[3:]), "registered_export"
        return Path("项目内部/迁移记录/保留原路径") / relative, "unregistered_export"
    if len(parts) >= 3 and parts[0] == "speakers":
        speaker = parts[1]
        if speaker not in {s["id"] for s in config["speakers"]}:
            return Path("项目内部/迁移记录/保留原路径") / relative, "unknown_speaker"
        role = parts[2]
        if role == "reference_cards":
            return Path("模型") / speaker / "参考音频" / Path(*parts[3:]), "reference"
        if role == "dataset":
            category = "训练数据集" if len(parts) > 3 and parts[3] == "gsv" else "原始素材"
            return Path("模型") / speaker / "数据集" / category / Path(*parts[3:]), "dataset"
        if role == "models":
            if len(parts) == 4 and relative.suffix == ".json":
                return Path("模型") / speaker / "项目模型" / parts[3], "model_index"
            final = (trained_exports or {}).get(relative.as_posix())
            if final:
                kind = {"gpt_train": "GPT", "sovits_train": "SoVITS"}[final["kind"]]
                return Path("模型") / speaker / "项目模型" / kind / final["gsv_version"] / final["task_id"] / relative.name, "trained_export"
            # Unregistered files remain training artifacts, never advertised as
            # loadable final models. Preserve all bytes, including checkpoints.
            return Path("模型") / speaker / "训练产物" / Path(*parts[3:]), "training_artifact"
        if role == "tasks":
            return Path("项目内部/任务与处理记录") / speaker / Path(*parts[2:]), "task_history"
        if role.endswith(".json"):
            return Path("项目内部/项目状态与映射") / speaker / Path(*parts[2:]), "speaker_settings"
        if role == "audio" and len(parts) >= 5:
            kind, identifier = parts[3:5]
            language = (base_languages if kind == "tracks" else task_languages).get((speaker, identifier))
            if kind == "generated" and identifier == "air" and len(parts) > 5:
                language = parts[5] if parts[5] in AIR_LANGUAGES else None
            if config["category"] == "air" and not language:
                return Path("项目内部/迁移记录/保留原路径") / relative, "audio_language_unknown"
            prefix = Path("语音") / language / speaker if config["category"] == "air" else Path("语音") / speaker
            if kind == "generated":
                return prefix / "生成原音频" / Path(*parts[4:]), "generated"
            if kind == "tracks":
                if len(parts) > 5 and parts[5] == "clips":
                    return prefix / "剪辑结果" / identifier / Path(*parts[6:]), "clip"
                return prefix / "处理后音频" / Path(*parts[4:]), "track_base"
    return Path("项目内部/迁移记录/保留原路径") / relative, "unknown"


def build_migration_plan(source, destination, *, cancelled=None, progress=None):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if source == destination or source in destination.parents or destination in source.parents:
        raise MigrationError("源与目标不能相同或互相包含。")
    if not source.is_dir() or _linked(source):
        raise MigrationError("源项目必须是普通目录，不能递归跟随链接。")
    if destination.exists():
        raise MigrationError("目标已存在；不会覆盖或合并其他项目。")
    for ancestor in destination.parents:
        if ancestor.exists() and _linked(ancestor):
            raise MigrationError("目标路径经过链接，不能安全确定复制范围。")
    if (source / MARKER).is_file():
        raise MigrationError("不能将未发布的迁移暂存目录作为源项目。")
    config = read_project_descriptor(source)
    from . import audio_state
    if audio_state.enabled(source):
        raise MigrationError("请先从最新音轨数据库生成兼容快照，再转换项目目录布局。")
    if compact_storage(descriptor=config):
        raise MigrationError("项目已精简，无需重复规范化；目录改名或搬迁后请重新定位。")
    track_index = ProjectPaths(source, config).record("audio_tracks.json")
    identity = project_identity(source, config)
    files, links, references, diagnostics = [], [], [], []
    task_languages, base_languages, registered_exports, trained_exports = {}, {}, {}, {}
    documents = {}
    for path, kind in _walk(source, cancelled):
        relative = path.relative_to(source)
        if kind != "file":
            links.append({"path": relative.as_posix(), "kind": kind})
            continue
        entry = {"source": relative.as_posix(), **_stat(path)}
        files.append(entry)
        if path == track_index or (path.suffix.lower() == ".json" and path.stat().st_size <= 64 * 1024 * 1024):
            try:
                data = read_audio_track_index(path) if path == track_index else read_json(path)
                documents[relative.as_posix()] = data
                if relative.name == "index.json" and relative.parts[:1] == ("speakers",) and relative.parts[2:3] == ("models",):
                    for model in data.get("records", []):
                        internal = _relative(model.get("path", ""), source)
                        if internal is None:
                            continue  # External models retain their references.
                        if (model.get("project_id") != identity or model.get("speaker_id") != relative.parts[1]
                                or model.get("kind") not in ("gpt_train", "sovits_train")
                                or not model.get("verified_loadable")):
                            diagnostics.append({"path": str(internal), "reason": "最终模型登记的归属或验证状态不明确", "blocking": True})
                            continue
                        safe_id(model["task_id"]); safe_id(model["gsv_version"])
                        trained_exports[internal.as_posix()] = model
                task_owner = next((speaker['id'] for speaker in config['speakers']
                    if path.parent.parent == speaker_path(source, speaker['id'], 'tasks')), None)
                if relative.name == "state.json" and task_owner:
                    request = data.get("request", {})
                    if request.get("project_id") != identity or request.get("speaker_id") != task_owner:
                        diagnostics.append({"path": entry["source"], "reason": "任务归属不匹配", "blocking": True})
                    if data.get("status") in ACTIVE:
                        diagnostics.append({"path": entry["source"], "reason": "任务仍在活动，须结束或由用户取消", "blocking": True})
                    task_languages[(task_owner, path.parent.name)] = _language(request)
                if relative.name == "audio_tracks.json":
                    for base in data.get("bases", {}).values():
                        base_languages[(base.get("speaker_id"), base.get("base_id"))] = base.get("language")
                if relative.name == "audio_exports.json":
                    for record in data.get("records", {}).values():
                        exported = _relative(record.get("audio_path", ""), source)
                        if (exported is not None and record.get("project_id") == identity
                                and record.get("status") == "succeeded"
                                and len(exported.parts) >= 4
                                and exported.parts[2] == record.get("language")):
                            registered_exports[exported.as_posix()] = record.get("export_sha256")
            except (OSError, ValueError, AttributeError, TypeError) as exc:
                diagnostics.append({"path": entry["source"], "reason": "JSON 无法读取：" + str(exc), "blocking": True})
    mapped = {}
    for entry in files:
        relative = Path(entry["source"])
        target, role = _destination(relative, config, task_languages, base_languages, registered_exports, trained_exports)
        key = target.as_posix().casefold()
        if key in mapped:
            raise MigrationError("目标路径冲突：%s / %s" % (entry["source"], mapped[key]))
        mapped[key] = entry["source"]
        entry.update(destination=target.as_posix(), role=role)
        if role == "trained_export":
            expected = trained_exports[relative.as_posix()].get("sha256")
            if not expected or file_hash(source / relative) != expected:
                diagnostics.append({"path": entry["source"], "reason": "最终模型内容与登记 SHA 不一致", "blocking": True})
            entry["expected_sha256"] = expected
        if role == "registered_export":
            expected_hash = registered_exports[relative.as_posix()]
            if not expected_hash or file_hash(source / relative) != expected_hash:
                diagnostics.append({"path": entry["source"], "reason": "正式成品与登记 SHA 不一致", "blocking": True})
            entry["expected_sha256"] = expected_hash
        if len(str(destination / target)) >= 260:
            diagnostics.append({"path": entry["source"], "reason": "目标长路径需要实际创建及第三方入口验证", "blocking": False})
        if role in ("audio_language_unknown", "unknown_speaker"):
            diagnostics.append({"path": entry["source"], "reason": role, "blocking": True})
    for name, document in documents.items():
        for address, value in _references(document):
            path = Path(value)
            if not path.is_absolute():
                continue
            relative = _relative(path, source)
            references.append({"record": name, "field": "/".join(address), "value": value,
                               "kind": "internal" if relative is not None else "external",
                               "relative": relative.as_posix() if relative is not None else None,
                               "exists": path.exists()})
            if relative is not None and not path.exists():
                mapped_missing, missing_role = _destination(relative, config, task_languages,
                    base_languages, registered_exports, trained_exports)
                archived_input = (Path(name).name in ('state.json', 'request.json')
                    and ('inputs' in address or 'result_data' in address) and address[-1] in ('ref_audio_path', 'source_ref_audio_path',
                        'source_list_path', 'list_path', 'audio_dir', 'annotation_metadata_path')
                    and missing_role == 'task_history')
                archived_result = (Path(name).name == 'state.json' and 'result_data' in address
                    and (address[-1] in ('metadata_path', 'manifest_path', 'transcript_path', 'config_path', 'audio_path', 'path')
                        or any(field in address for field in ('outputs','exports','checkpoints')))
                    and missing_role == 'task_history')
                planned_output = (Path(name).name in ('state.json','request.json') and 'expected_outputs' in address
                    and missing_role not in ('unknown','unknown_speaker','audio_language_unknown'))
                # Top-level TaskRecord.outputs is the same archived inventory.
                archived_output = (Path(name).name=='state.json' and address[0]=='outputs' and missing_role=='task_history')
                archived_input = archived_input or archived_result or planned_output or archived_output
                references[-1]['missing_archive_input'] = archived_input
                if archived_input:
                    references[-1]['destination'] = mapped_missing.as_posix()
    missing_inputs = {row['relative'] for row in references if row.get('missing_archive_input')}
    reported_missing = set()
    for reference in references:
        if reference['kind'] != 'internal' or reference['exists']:
            continue
        relative, field = reference['relative'], reference['field'].split('/')
        diagnostic = ('measurement' in field and 'candidates' in field) or (
            Path(reference['record']).name == 'measurement.json' and 'candidates' in field) or (
            Path(reference['record']).name == 'metadata.json'
            and 'cache' in Path(reference['record']).parts and field == ['processed','path'])
        archived = relative in missing_inputs
        key = (relative, diagnostic, archived)
        if key in reported_missing:
            continue
        reported_missing.add(key)
        diagnostics.append({'path':relative, 'reason':
            '历史处理候选临时文件已清理；保留测量记录，不补造候选' if diagnostic else
            '历史任务资源原本缺失；保留缺失状态，不能直接重试或打开缺失的历史产物' if archived else
            '项目内部引用缺失，须核实当前成果是否仍需要该资源', 'blocking':not (archived or diagnostic)})
    ancestor = destination.parent
    while not ancestor.exists():
        ancestor = ancestor.parent
    size = sum(row["size"] for row in files)
    free = shutil.disk_usage(ancestor).free
    if free < size + max(16 * 1024 * 1024, size // 100):
        diagnostics.append({"path": str(destination), "reason": "目标卷空间不足（包含暂存安全余量）", "blocking": True})
    for link in links:
        diagnostics.append({"path": link["path"], "reason": "链接或特殊文件未跟随，需明确处理", "blocking": True})
    plan = {"schema_version": 1, "migration_id": uuid.uuid4().hex, "created_at": utc_now(),
        "project_id": identity, "source": str(source), "destination": str(destination),
        "source_descriptor_sha256": file_hash(project_descriptor_path(source)),
        "files": files, "references": references, "diagnostics": diagnostics, "links": links,
        "total_bytes": size, "free_bytes": free, "file_count": len(files),
        "status": "planned", "activation_supported": True}
    plan["plan_sha256"] = object_hash(plan)
    if progress:
        progress({"stage": "planned", "files": len(files), "bytes": size})
    return plan


def prepare_staged_descriptor(plan, copy_result):
    """Create only descriptor/path proof in an unpublished verified staging tree.

    Business records, histories, lists and model files keep their exact bytes.
    This does not make the target a user-openable or activated project.
    """
    source, destination = _verify_plan(plan)
    stage = destination.parent / (".vocalis-migrating-" + plan["migration_id"])
    if Path(copy_result["stage_path"]).resolve() != stage.resolve():
        raise MigrationError("复制结果并非本次迁移暂存目录")
    journal = read_json(stage / MARKER)
    if journal.get("plan_sha256") != plan["plan_sha256"] or journal.get("status") != "copied_requires_relocation_validation":
        raise MigrationError("暂存复制尚未完整校验")
    root = stage / "files"
    proof = {"schema_version": 1, "migration_id": plan["migration_id"], "project_id": plan["project_id"],
        "source_root": str(source), "destination_root": str(destination), "files": {}, "directories": {".": "."}}
    proof['missing_archive_inputs'] = {row['relative']:row['destination'] for row in plan['references']
        if row.get('missing_archive_input')}
    for row in plan["files"]:
        checked = journal["verified"].get(row["source"])
        if (not checked or checked.get("destination") != row["destination"]
                or checked.get("size") != row["size"]):
            raise MigrationError("文件缺少本次复制证明：" + row["source"])
        proof["files"][row["source"]] = {"destination": row["destination"], "sha256": checked["sha256"], "size": checked["size"]}
    # Directories whose children split across categories require explicit role
    # mapping. Never infer a common ancestor that would weaken ownership.
    config = read_project_descriptor(source)
    from .project_relocation import relocation_proof
    previous = relocation_proof(source)
    if previous:
        proof["origins"] = [{key: previous[key] for key in ("source_root", "files", "directories", 'missing_archive_inputs') if key in previous}]
        proof["origins"].extend(copy.deepcopy(previous.get("origins", [])))
    if config.get("layout_version", 1) == 1:
        proof["directories"].update({"exports": "导出成品", "exports/air": "导出成品"})
        for language in AIR_LANGUAGES:
            proof["directories"]["exports/air/" + language] = "导出成品/" + language + "/all"
    for speaker in config["speakers"]:
        sid = safe_id(speaker["id"])
        mappings = {"dataset": "模型/{id}/数据集/原始素材", "dataset/gsv": "模型/{id}/数据集/训练数据集/gsv",
            "models": "模型/{id}/项目模型", "tasks": "项目内部/任务与处理记录/{id}/tasks",
            "reference_cards": "模型/{id}/参考音频"}
        for old, new in mappings.items():
            proof["directories"]["speakers/%s/%s" % (sid, old)] = new.format(id=sid)
    candidates = {}
    for row in plan["files"]:
        old, new = Path(row["source"]), Path(row["destination"])
        # Matching filename tails allow exact subtree aliases (task directories,
        # base directories), but never a model-root guess across split exports.
        while old.name == new.name and old.name:
            old, new = old.parent, new.parent
            candidates.setdefault(old.as_posix(), set()).add(new.as_posix())
    for old, targets in candidates.items():
        if old != "." and len(targets) == 1 and old not in proof["directories"]:
            proof["directories"][old] = next(iter(targets))
    from .project_paths import descriptor_v2, speaker_path
    upgraded = descriptor_v2(source, config)
    upgraded["layout_version"] = 2
    upgraded["recorded_root"] = str(destination)
    upgraded["resources"] = {name: "项目内部/%s/%s" % (role, name) for name, role in RECORDS.items()}
    for speaker in upgraded["speakers"]:
        for role, field in (("dataset", "dataset_path"), ("models", "models_path")):
            relative = speaker_path(root, speaker["id"], role, layout=2).relative_to(root)
            speaker[field] = relative.as_posix()
            (root / relative).mkdir(parents=True, exist_ok=True)
    for field in ("source_path", "template_path"):
        value = upgraded.get("lyrics", {}).get(field)
        if value:
            old = Path(value)
            old = old.relative_to(source) if old.is_absolute() else old
            row = proof["files"].get(old.as_posix())
            if not row:
                raise MigrationError("项目台词描述缺少对应的已校验文件")
            upgraded["lyrics"][field] = row["destination"]
    proof_relative = Path("项目内部/迁移记录") / plan["migration_id"] / "relocation.json"
    # The fixed descriptor/proof outputs belong to this verified migration,
    # not to an ordinary project write lease on the unpublished files/ tree.
    from .storage import _write_json_unlocked
    _write_json_unlocked(root / proof_relative, proof)
    upgraded["relocation_proof"] = proof_relative.as_posix()
    upgraded["relocation_proof_sha256"] = file_hash(root / proof_relative)
    original = root / proof_relative.parent / "original_project.json"
    original.write_bytes(project_descriptor_path(source).read_bytes())
    from .project_layout_description import project_readme
    if not (root / "项目说明.txt").exists():
        (root / "项目说明.txt").write_text(project_readme(upgraded), encoding="utf-8")
    _write_json_unlocked(root / "project.json", upgraded)
    journal["descriptor_prepared"] = True
    journal["status"] = "requires_domain_validation"
    _save_journal(stage / MARKER, journal)
    return {"project_root": str(root), "proof_path": str(root / proof_relative), "status": journal["status"]}


def execute_migration(plan, *, cancelled=None, progress=None, resume=False):
    """Execute one explicitly confirmed plan; never removes the source.

    Publication is a same-volume rename only after copy and domain validation.
    Application indexes are a separate recoverable step, not an atomic promise.
    """
    from .project_access import migration_barrier
    from .project_migration_validation import validate_project_resources
    source, destination = _verify_plan(plan)
    stage = destination.parent / (".vocalis-migrating-" + plan["migration_id"])
    with migration_barrier(source, plan["migration_id"], resume=resume) as barrier:
        if stage.exists() and (stage / MARKER).is_file():
            journal = read_json(stage / MARKER)
            if journal.get("plan_sha256") != plan["plan_sha256"]:
                raise MigrationError("恢复清单不匹配")
        else:
            journal = {}
        if not journal.get("descriptor_prepared"):
            copied = stage_verified_copy(plan, cancelled=cancelled, progress=progress)
            prepare_staged_descriptor(plan, copied)
        journal = read_json(stage / MARKER)
        root = stage / "files"
        _save_journal(stage / "plan.json", plan)
        try:
            _cancel(cancelled)
            if progress:
                progress({"stage": "validating", "path": "关联与内容复核"})
            trial = validate_project_resources(root)
            _save_journal(stage / "validation.json", trial)
            if not trial["ok"]:
                raise MigrationError("试开失败，未切换：" + "; ".join(row["error"] for row in trial["errors"]))
            # Source inventory has not changed. Target content is read
            # independently; no trusted source-side digest alone admits it.
            actual = {p.relative_to(source).as_posix(): _stat(p) for p, kind in _walk(source, cancelled) if kind == "file"}
            expected = {row["source"]: {key: row[key] for key in ("size", "mtime_ns")} for row in plan["files"]}
            if actual != expected:
                raise MigrationError("预检之后原项目有变化，请重新预检")
            for row in plan["files"]:
                _cancel(cancelled)
                verified = journal["verified"][row["source"]]
                target = (root / "项目内部/迁移记录" / plan["migration_id"] / "original_project.json"
                          if row["source"] == "project.json" else root / row["destination"])
                if file_hash(target) != verified["sha256"] or file_hash(source / row["source"]) != verified["sha256"]:
                    raise MigrationError("发布前内容校验失败：" + row["source"])
            from .export_settings import ExportSettingsStore, resolve_export_root
            from .project_paths import trial_read_scope
            with trial_read_scope(root):
                settings, _ = ExportSettingsStore(root).load()
                export_root = resolve_export_root(root, settings)
            # Only create internal output directories. External destinations
            # are left untouched until an explicit export operation.
            if root in export_root.parents and read_json(root / "project.json")["category"] == "air":
                for language in AIR_LANGUAGES:
                    for name in ("all", "betty", "rita", "xiao906"):
                        (export_root / language / name).mkdir(parents=True, exist_ok=True)
            _cancel(cancelled)
            if destination.exists():
                raise MigrationError("目标在发布前被创建，未覆盖")
            baseline = {p.relative_to(root).as_posix(): file_hash(p) for p, kind in _walk(root) if kind == "file"}
            journal.update(status="publishing", published_baseline=baseline, validated=True)
            _save_journal(stage / MARKER, journal)
            from .storage import publish_new_directory
            publish_new_directory(root, destination)
            # Set immediately after rename, including if the next journal write
            # fails. Recovery inspects the published descriptor before indexing.
            barrier.update(state="relocated", destination=str(destination), journal=str(stage / MARKER))
            journal.update(status="published_index_pending", published_at=utc_now())
            _save_journal(stage / MARKER, journal)
            return {"project_id": plan["project_id"], "source": str(source), "destination": str(destination),
                    "migration_id": plan["migration_id"], "journal": str(stage / MARKER), "trial": trial,
                    "status": journal["status"]}
        except BaseException as exc:
            if not destination.exists():
                journal.update(status="cancelled" if isinstance(exc, MigrationCancelled) else "failed", error=str(exc))
                _save_journal(stage / MARKER, journal)
            raise


def recover_published_migration(journal_path):
    """Recover an index-update interruption, without replaying the copy."""
    journal_path = Path(journal_path).resolve()
    journal = read_json(journal_path)
    if journal.get('kind') == 'compact-v1':
        from .compact_migration import recover_compact_migration
        return recover_compact_migration(journal_path)
    if journal.get("status") not in ("publishing", "published_index_pending", "completed"):
        raise MigrationError("此记录尚未发布，请使用原清单继续复制")
    destination = Path(journal["destination"])
    config = read_project_descriptor(destination)
    from .project_relocation import relocation_proof
    proof = relocation_proof(destination)
    if not proof or proof["migration_id"] != journal["migration_id"]:
        raise MigrationError("发布目录身份不匹配，未更新索引")
    from .project_access import _FileLease, access_state, STATE_NAME
    from .storage import _write_json_unlocked
    source = Path(journal['source'])
    with _FileLease(source, exclusive=True):
        if project_identity(source, read_project_descriptor(source)) != config['project_id']:
            raise MigrationError('原位置的项目身份已改变，未恢复或重新绑定')
        state = access_state(source)
        if state.get('state') == 'migrating' and state.get('migration_id') == journal['migration_id']:
            # A power loss may happen after directory publication but before
            # the source's finally block persists the read-only transition.
            _write_json_unlocked(source / STATE_NAME, {'state':'relocated',
                'migration_id':journal['migration_id'], 'destination':str(destination), 'journal':str(journal_path)})
    return {"project_id": config["project_id"], "source": journal["source"], "destination": str(destination),
            "migration_id": journal["migration_id"], "journal": str(journal_path), "status": journal["status"]}


def mark_migration_indexed(result):
    path = Path(result["journal"])
    journal = read_json(path)
    if journal["migration_id"] != result["migration_id"]:
        raise MigrationError("索引提交与迁移身份不一致")
    journal.update(status="completed", indexed_at=utc_now())
    _save_journal(path, journal)


def rollback_difference(journal_path):
    journal = read_json(journal_path)
    if journal.get('kind') == 'compact-v1':
        from .compact_migration import compact_rollback_difference
        return compact_rollback_difference(journal_path)
    root = Path(journal["destination"])
    actual = {p.relative_to(root).as_posix(): file_hash(p) for p, kind in _walk(root) if kind == "file"}
    baseline = journal.get("published_baseline", {})
    return {"added": sorted(set(actual) - set(baseline)), "missing": sorted(set(baseline) - set(actual)),
            "changed": sorted(key for key in actual.keys() & baseline.keys() if actual[key] != baseline[key])}


def restore_original(journal_path, *, acknowledged_new_data=False, cancelled=None):
    """Unlock preserved source only after differences have been shown/accepted.

    Neither location is deleted or overwritten, including newer target data.
    """
    if read_json(journal_path).get('kind') == 'compact-v1':
        from .compact_migration import restore_compact_backup
        return restore_compact_backup(journal_path, acknowledged_new_data=acknowledged_new_data, cancelled=cancelled)
    from .project_access import _FileLease, STATE_NAME, access_state
    from .storage import _write_json_unlocked
    result = recover_published_migration(journal_path)
    source, target = Path(result["source"]), Path(result["destination"])
    with _FileLease(target, exclusive=True), _FileLease(source, exclusive=True):
        difference = rollback_difference(journal_path)
        _cancel(cancelled)
        if any(difference.values()) and not acknowledged_new_data:
            raise MigrationError("新位置已有变化；须先查看差异并明确保留这些成果，再恢复原项目")
        state = access_state(source)
        if state.get("migration_id") != result["migration_id"] or state["state"] != "relocated":
            raise MigrationError("原项目没有匹配的迁移写入保护")
        _write_json_unlocked(source / STATE_NAME, {"state": "writable", "restored_from": str(target),
                                                  "migration_id": result["migration_id"]})
        journal = read_json(journal_path)
        journal.update(rollback_at=utc_now(), rollback_difference=difference)
        _save_journal(Path(journal_path), journal)
        return {**result, "difference": difference}


def _verify_plan(plan):
    frozen = copy.deepcopy(plan)
    expected = frozen.pop("plan_sha256", None)
    if not expected or object_hash(frozen) != expected:
        raise MigrationError("迁移清单已改变，请重新预检和确认。")
    safe_id(plan["migration_id"], "迁移 ID")
    blockers = [row for row in plan["diagnostics"] if row.get("blocking")]
    if blockers:
        raise MigrationError("迁移预检未通过：\n" + "\n".join(row["reason"] for row in blockers))
    source, destination = Path(plan["source"]).resolve(), Path(plan["destination"]).resolve()
    if source == destination or source in destination.parents or destination in source.parents or destination.exists():
        raise MigrationError("目标已冲突或源、目标互相包含。")
    for row in plan["files"]:
        for key in ("source", "destination"):
            relative = Path(row[key])
            if relative.is_absolute() or ".." in relative.parts or not relative.parts:
                raise MigrationError("迁移清单包含越界文件路径")
        contained_path(source, source / row["source"])
    if file_hash(project_descriptor_path(source)) != plan["source_descriptor_sha256"]:
        raise MigrationError("项目描述已改变，请重新预检。")
    return source, destination


def stage_verified_copy(plan, *, cancelled=None, progress=None):
    """Verification-only staging. It cannot publish, register or mutate source.

    The caller supplies an explicitly approved plan and must hold the project's
    write barrier. This function independently rejects any source change. Its
    result is unopened staging data until domain validation and publication.
    """
    source, destination = _verify_plan(plan)
    if plan["links"]:
        raise MigrationError("清单包含链接或特殊文件，未开始复制。")
    stage = destination.parent / (".vocalis-migrating-" + plan["migration_id"])
    if stage.exists() and (_linked(stage) or not (stage / MARKER).is_file()):
        raise MigrationError("暂存目录冲突，不覆盖未知内容。")
    stage.mkdir(parents=True, exist_ok=True)
    marker = stage / MARKER
    journal = read_json(marker) if marker.is_file() else {
        "schema_version": 1, "migration_id": plan["migration_id"], "plan_sha256": plan["plan_sha256"],
        "status": "copying", "verified": {}, "source": str(source), "destination": str(destination)}
    if journal.get("plan_sha256") != plan["plan_sha256"]:
        raise MigrationError("暂存清单身份不匹配，未覆盖。")
    _save_journal(marker, journal)
    _save_journal(stage / "plan.json", plan)
    try:
        for i, row in enumerate(plan["files"]):
            _cancel(cancelled)
            original = contained_path(source, source / row["source"])
            target = contained_path(stage, stage / "files" / row["destination"])
            if any(_linked(parent) for parent in target.parents if parent.exists() and stage in parent.parents):
                raise MigrationError("暂存路径出现链接，已停止复制。")
            if _linked(original) or _stat(original) != {k: row[k] for k in ("size", "mtime_ns")}:
                raise MigrationError("复制源已改变：" + row["source"])
            saved = journal["verified"].get(row["source"])
            if saved and target.is_file() and file_hash(original) == saved["sha256"] and file_hash(target) == saved["sha256"]:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            part = target.with_name(target.name + ".migration-part")
            digest = hashlib.sha256()
            with original.open("rb") as reader, part.open("wb") as writer:
                for chunk in iter(lambda: reader.read(1024 * 1024), b""):
                    _cancel(cancelled)
                    digest.update(chunk)
                    writer.write(chunk)
                writer.flush()
                os.fsync(writer.fileno())
            if _stat(original) != {k: row[k] for k in ("size", "mtime_ns")} or file_hash(part) != digest.hexdigest():
                raise MigrationError("复制期间源变化或目标内容校验失败：" + row["source"])
            if row.get("expected_sha256") and digest.hexdigest() != row["expected_sha256"]:
                raise MigrationError("复制内容与已登记资源 SHA 不一致：" + row["source"])
            os.replace(str(part), str(target))
            shutil.copystat(original, target)
            journal["verified"][row["source"]] = {"destination": row["destination"], "sha256": digest.hexdigest(),
                                                  "size": row["size"], "verified_at": utc_now()}
            _save_journal(marker, journal)
            if progress:
                progress({"stage": "copying", "completed": i + 1, "total": len(plan["files"]), "path": row["source"]})
        # New files and writes that bypass another instance's cooperative lock
        # are grounds to refuse activation, not grounds to silently omit them.
        actual = {p.relative_to(source).as_posix(): _stat(p) for p, kind in _walk(source, cancelled) if kind == "file"}
        expected = {row["source"]: {k: row[k] for k in ("size", "mtime_ns")} for row in plan["files"]}
        if actual != expected:
            raise MigrationError("复制期间项目文件集合已改变，未切换项目。")
        journal["status"] = "copied_requires_relocation_validation"
        _save_journal(marker, journal)
        return {"stage_path": str(stage), **journal}
    except BaseException as exc:
        journal.update(status="cancelled" if isinstance(exc, MigrationCancelled) else "failed", error=str(exc))
        _save_journal(marker, journal)
        raise
