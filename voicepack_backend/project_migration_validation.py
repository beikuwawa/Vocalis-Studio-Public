"""Read-only domain trial for an unpublished migration. No model or DSP calls."""

from voicepack_backend.project_paths import project_descriptor_path
from pathlib import Path

from .project_paths import ProjectPaths, project_record, project_identity, speaker_path, trial_read_scope
from .project_relocation import resolve_project_path, task_record_view
from .storage import read_json, file_hash, utc_now


def validate_project_resources(root):
    root = Path(root).resolve()
    result = {"validated_at": utc_now(), "checks": [], "errors": [], 'warnings':[]}

    def check(domain, key, action):
        try:
            detail = action()
            result["checks"].append({"domain": domain, "key": key, "detail": detail})
        except (OSError, ValueError, KeyError, TypeError) as exc:
            result["errors"].append({"domain": domain, "key": key, "error": str(exc)})

    with trial_read_scope(root):
        config = read_json(project_descriptor_path(root))
        ProjectPaths(root, config)
        identity = project_identity(root, config)
        result["project_id"] = identity
        if config["category"] == "air" and project_record(root, "air_voicepack.json").is_file():
            from .air_voicepack import load_air_store
            check("lyrics", "air", lambda: {lang: len(value["order"]) for lang, value in load_air_store(root)["languages"].items()})
        elif config["category"] == "land":
            for field in ("source_path", "template_path"):
                if config.get("lyrics", {}).get(field):
                    check("lyrics", field, lambda field=field: _file(root / config["lyrics"][field]))
        from .reference_cards import ReferenceCardStore
        from .annotations import AnnotationStore
        from .inference import model_records
        for speaker in config["speakers"]:
            sid = speaker["id"]
            for role in ("dataset", "models"):
                check("speaker", sid + "/" + role, lambda role=role: _directory(speaker_path(root, sid, role)))
            if (speaker_path(root, sid, "reference") / "index.json").is_file():
                check("reference", sid, lambda: len(ReferenceCardStore(root, identity, sid).load()["cards"]))
            annotations = speaker_path(root, sid, "dataset") / "annotations" / "index.json"
            if annotations.is_file():
                store = AnnotationStore(root, sid, identity)
                for revision in read_json(annotations).get("revisions", {}):
                    check("annotation", sid + "/" + revision, lambda revision=revision: store.read_revision(revision)["stats"])
            index = speaker_path(root, sid, "models") / "index.json"
            if index.is_file():
                for row in read_json(index).get("records", []):
                    if row.get("verified_loadable"):
                        check("model", row.get("task_id", ""), lambda row=row: _file(resolve_project_path(root, row["path"]), row.get("sha256")))
                check("model_index", sid, lambda: len(model_records(root, sid)))
            for path in speaker_path(root, sid, "tasks").glob("*/state.json"):
                def task(path=path):
                    record = task_record_view(root, read_json(path))
                    request = record["request"]
                    if (request["project_id"] != identity or request["speaker_id"] != sid
                            or Path(record["task_dir"]).resolve() != path.parent.resolve()):
                        raise ValueError("任务身份或目录不一致")
                    for field in ('ref_audio_path','source_ref_audio_path','list_path','audio_dir'):
                        name = request.get('inputs',{}).get(field)
                        if name and Path(name).is_absolute() and not Path(name).exists():
                            result['warnings'].append({'domain':'task_input','task_id':path.parent.name,
                                'field':field,'path':name,'reason':'历史输入缺失；未补造文件，不能直接重试'})
                    for field in ('metadata_path','manifest_path','config_path','audio_path','list_path'):
                        name=record.get('result_data',{}).get(field)
                        if name and Path(name).is_absolute() and not Path(name).exists():
                            result['warnings'].append({'domain':'task_artifact','task_id':path.parent.name,
                                'field':field,'path':name,'reason':'历史产物原本缺失；没有将缺失文件记为验证通过'})
                    return record["status"]
                check("task", path.parent.name, task)
        if project_record(root, "audio_tracks.json").is_file():
            from .audio_tracks import read_track_records, validate_track_record, get_track
            from .audio_export import item_export_key
            records = read_track_records(root)
            for key, row in records["records"].items():
                def track(row=row):
                    validate_track_record(root, row, row["source_item"])
                    return {"base_id": row["base_id"], "preparation_id": row["preparation_id"], "sha256": file_hash(row["audio_path"])}
                check("track", key, track)
            if config["category"] == "air" and project_record(root, "air_voicepack.json").is_file():
                for language, section in load_air_store(root)["languages"].items():
                    for row in section["items"].values():
                        if not row.get("current_audio"):
                            continue
                        item = dict(row["current_audio"], filename=row["filename"], text=row["text"],
                                    trigger_id=row["trigger_id"], language=language)
                        saved = records["records"].get(item_export_key(item))
                        if saved and saved.get("source_sha256") == item.get("sha256"):
                            if (saved["source_item"].get("text") != item["text"]
                                    or saved["source_item"].get("text_revision") != item.get("text_revision")):
                                continue  # Preserve an already-stale edited text; never generate.
                            def current(item=item):
                                value = get_track(root, item, verify_file=True)
                                if value is None:
                                    raise ValueError("页面当前条目无法匹配已确认音轨；未重新处理声音")
                                return value["base_id"]
                            check("current_air_track", language + "/" + row["trigger_id"], current)
        from . import audio_state
        if audio_state.enabled(root) or project_record(root, "audio_exports.json").is_file():
            from .audio_export import read_export_records
            for key, row in read_export_records(root)["records"].items():
                if row.get("status") == "succeeded":
                    check("export", key, lambda row=row: _file(Path(row["audio_path"]), row.get("export_sha256")))
    result["ok"] = not result["errors"]
    return result


def _file(path, sha=None):
    if not path.is_file():
        raise ValueError("资源缺失：" + str(path))
    actual = file_hash(path)
    if sha and actual != sha:
        raise ValueError("资源内容 SHA 不一致：" + str(path))
    return actual


def _directory(path):
    if not path.is_dir():
        raise ValueError("说话人目录缺失：" + str(path))
    return str(path)
