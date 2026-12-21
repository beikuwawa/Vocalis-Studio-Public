"""Inference-weight selection, separate from resumable training checkpoints."""

import json
import os
import shutil
import tempfile
from pathlib import Path

from .storage import file_hash, read_json, write_json, utc_now


def _copy_gsv_weight(source, directory, digest):
    """Publish a complete file without replacing any previously installed weight."""
    target = directory / source.name
    pending = None
    conflict = 0
    try:
        while True:
            if target.is_file() and not target.is_symlink() and target.stat().st_size == source.stat().st_size:
                if file_hash(target) == digest:
                    return target
            if not os.path.lexists(target):
                if pending is None:
                    with tempfile.NamedTemporaryFile(dir=directory, prefix=".vocalis-", delete=False) as handle:
                        pending = Path(handle.name)
                        with source.open("rb") as src:
                            shutil.copyfileobj(src, handle, length=1024 * 1024)
                try:
                    if os.name == "nt":
                        pending.rename(target)  # Windows rename never replaces an existing destination.
                    else:
                        os.link(pending, target)
                except FileExistsError:
                    continue
                return target
            conflict += 1
            suffix = f"_{conflict}" if conflict > 1 else ""
            target = directory / f"{source.stem}__{digest[:12]}{suffix}{source.suffix}"
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def copy_retained_gsv_weights(request, records):
    from .project_paths import trained_export_directory
    from .project_relocation import resolve_project_path
    profile = request["inputs"]["local_gsv_source"]
    version = request["gsv_version"]
    role, suffix = ("gpt", ".ckpt") if request["kind"] == "gpt_train" else ("sovits", ".pth")
    declared = profile.get("weight_directories", {}).get(version, {}).get(role)
    root = Path(profile["root"])
    project = Path(request["project_path"]).resolve()
    outcomes = {}
    try:
        if not declared:
            raise ValueError(f"{root} 的配置未声明 {version} 的 {role} 权重目录")
        directory = Path(declared).resolve()
        if not root.is_dir() or root.resolve() not in directory.parents:
            raise ValueError(f"已选 GSV 根目录不可用或目标超出范围：{root} → {directory}")
        export_root = Path(trained_export_directory(request)).resolve()
        directory.mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError, RuntimeError) as exc:
        return {row["path"]: {"error": f"{declared or root}：{exc}"} for row in records}
    for record in records:
        source = Path(record["path"])
        try:
            if project not in source.parents:
                source = Path(resolve_project_path(project, source))
            source.resolve().relative_to(export_root)
            if not record.get("verified_loadable") or source.suffix.lower() != suffix:
                raise ValueError(f"该文件不是本次已验证的 {role} 推理权重：{source}")
            target = _copy_gsv_weight(source, directory, record["sha256"])
            outcomes[record["path"]] = {"path": str(target)}
        except (OSError, ValueError, RuntimeError) as exc:
            outcomes[record["path"]] = {"error": f"{source.name} → {declared or root}：{exc}"}
    return outcomes


def normalize_weight_policy(value):
    if value is None:
        return None
    if not isinstance(value, dict) or value.get("mode") not in ("auto", "manual"):
        raise ValueError("权重保存模式无效。")
    return {"mode": value["mode"]}


def freeze_weight_policy(value, total_epochs, save_every):
    policy = normalize_weight_policy(value)
    if policy is None:
        return None
    total, interval = int(total_epochs), int(save_every)
    epochs = sorted(set(range(interval, total + 1, interval)) | {total})
    return {"mode": policy["mode"], "epochs": epochs, "total_epochs": total,
            "save_every": interval, "final_epoch": total}


def should_save_inference(epoch, total_epochs, legacy):
    raw = os.environ.get("VOICEWT_WEIGHT_SAVE_POLICY")
    if not raw:
        return legacy
    policy = json.loads(raw)
    # The final loadable export is required by the existing success proof.
    return int(epoch) == int(total_epochs) or policy["mode"] == "manual" or int(epoch) in policy["epochs"]


def _record_saved(path, kind, epoch, global_step):
    journal = os.environ.get("VOICEWT_WEIGHT_MANIFEST")
    if not journal:
        return
    target = Path(path).resolve()
    root = Path(os.environ["VOICEWT_WEIGHT_EXPORT_ROOT"]).resolve()
    target.relative_to(root)
    if not target.is_file() or not target.stat().st_size:
        raise ValueError("推理权重没有实际写入：" + str(target))
    task_id = os.environ["VOICEWT_TRAINING_TASK_ID"]
    record = {"id": task_id + ":" + str(int(epoch)), "task_id": task_id,
              "kind": kind, "epoch": int(epoch), "global_step": int(global_step),
              "path": str(target), "created_at": utc_now()}
    with Path(journal).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def save_sovits_candidate(save, ckpt, name, epoch, steps, hps, **kwargs):
    result = save(ckpt, name, epoch, steps, hps, **kwargs)
    if result == "Success.":
        _record_saved(Path(hps.save_weight_dir) / (name + ".pth"), "sovits_train", epoch, steps)
    return result


def save_gpt_candidate(save, epoch, global_step, data, path):
    result = save(data, path)
    _record_saved(path, "gpt_train", epoch, global_step)
    return result


def candidate_inventory(request, task_dir, result):
    """Only explicit export records supply candidates; never infer files from Loss."""
    from .project_paths import trained_export_directory
    from .project_relocation import resolve_project_path
    task_id = request["task_id"]
    task_dir = Path(task_dir)
    final = str(result.get("final_export") or "")
    records = result.get("model_records") or []
    if not records:
        journal = task_dir / "inference_weights.jsonl"
        records = ([json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines() if line.strip()]
                   if journal.is_file() else [])
    root = Path(trained_export_directory(request)).resolve()
    selection = read_json(task_dir / "weight_selection.json") if (task_dir / "weight_selection.json").is_file() else {}
    removed = selection.get("removed", {})
    retained = set(selection.get("retained_ids", []))
    targets = set((request.get("parameters", {}).get("weight_save_policy") or {}).get("epochs", []))
    rows = []
    for record in records:
        if record.get("task_id") != task_id or record.get("kind") != request["kind"]:
            raise ValueError("候选权重记录与当前任务不一致。")
        epoch = record.get("epoch")
        if type(epoch) is not int or epoch < 1:
            continue
        original = str(record.get("path") or "")
        path = Path(resolve_project_path(request["project_path"], original)).resolve()
        path.relative_to(root)
        identity = task_id + ":" + str(epoch)
        planned = bool(record.get("final") or original == final or epoch in targets)
        exists = path.is_file()
        rows.append({"id": identity, "task_id": task_id, "kind": request["kind"], "epoch": epoch,
                     "global_step": record.get("global_step"), "path": str(path),
                     "exists": exists, "planned": planned,
                     "protected": planned or identity in retained,
                     "retained": identity in retained,
                     "saved": exists, "recovery_path": removed.get(identity, {}).get("recovery_path", "")})
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("同一任务轮次登记了多个推理权重，暂不执行筛选。")
    return sorted(rows, key=lambda row: row["epoch"])


def retain_candidates(request, task_dir, result, keep_ids, *, protected_paths, confirm_permanent_delete=False,
                      defer_for_copy=None):
    """Delete only explicitly confirmed, unchecked inference exports from this task."""
    from .project_access import project_write_scope, file_lease
    policy = request.get("parameters", {}).get("weight_save_policy")
    if not policy or policy.get("mode") != "manual" or result.get("validated") is not True:
        raise ValueError("只有已验证完成的手动筛选任务可以整理候选权重。")
    if not isinstance(keep_ids, list) or any(not isinstance(value, str) for value in keep_ids):
        raise ValueError("保留的候选列表无效。")
    task_dir = Path(task_dir)
    with project_write_scope(request["project_path"]), file_lease(task_dir, lock_name=".weight-selection.lock"):
        rows = candidate_inventory(request, task_dir, result)
        existing = {row["id"]: row for row in rows if row["exists"]}
        keep = set(keep_ids)
        if not keep or not keep.issubset(existing):
            raise ValueError("至少保留一轮实际存在的推理权重；缺失候选不能操作。")
        protected = {os.path.normcase(str(Path(value).resolve())) for value in protected_paths}
        to_delete = [row for key, row in existing.items() if key not in keep]
        if any(row["protected"] or os.path.normcase(row["path"]) in protected for row in to_delete):
            raise ValueError("默认保留、手选保留、正在使用或被引用的权重不能删除。")
        if to_delete and confirm_permanent_delete is not True:
            raise ValueError("请先确认：永久删除，无法恢复。")
        if to_delete and defer_for_copy and defer_for_copy(keep):
            return None  # Re-enter with a fresh lease and recheck references once publication finishes.
        selection_path = task_dir / "weight_selection.json"
        selection = read_json(selection_path) if selection_path.is_file() else {"schema_version": 1, "removed": {}}
        selection["retained_ids"] = sorted(keep)
        receipt = {"task_id": request["task_id"], "created_at": utc_now(),
                   "deleted": [], "failed": [], "retained": len(keep), "metadata_error": ""}
        if not to_delete:
            write_json(selection_path, selection)
            return receipt
        selection["last_cleanup"] = {**receipt, "state": "confirmed", "requested": to_delete}
        write_json(selection_path, selection)
        for row in to_delete:
            try:
                Path(row["path"]).unlink()
            except OSError as exc:
                receipt["failed"].append({**row, "error": str(exc)})
            else:
                receipt["deleted"].append(row)
        selection.setdefault("deleted", {}).update({row["id"]: {
            **row, "deleted_at": receipt["created_at"]} for row in receipt["deleted"]})
        selection["last_cleanup"] = {**receipt, "state": "completed" if not receipt["failed"] else "partial"}
        try:
            write_json(selection_path, selection)
        except OSError as exc:
            receipt["metadata_error"] = str(exc)
        return receipt
