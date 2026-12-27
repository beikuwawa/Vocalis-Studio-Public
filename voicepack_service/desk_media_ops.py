"""Synchronous desk operations dispatched on the existing service worker pool."""
from __future__ import annotations

import os
from pathlib import Path
import uuid

from voicepack_backend import audio_desk as desk, audio_desk_tracks as tracks
from voicepack_backend.project_access import project_write_scope
from voicepack_backend.project_paths import project_record


class DeskMediaOps:
    def __init__(self, project_ops):
        self.projects = project_ops
        self._active = None

    def _project(self, payload):
        current = self.projects.opened
        if (not current or not payload.get("project_path")
                or Path(payload["project_path"]).resolve() != Path(current["path"]).resolve()
                or payload.get("project_id") != current["config"].get("project_id")):
            raise ValueError("调度台项目已切换，请重新选择素材")
        return Path(current["path"]).resolve()

    def capture(self, payload):
        """Capture on the service thread, before queuing any media I/O."""
        project = self._project(payload)
        key = (project, payload["project_id"])
        if self._active is None or self._active[0] != key:
            self._active = (key, object())
        active = self._active

        def check():
            if self._active is not active:
                raise ValueError("已离开音频制作，请返回后重新确认操作")
            return self._project(payload)

        return check

    def deactivate(self, payload):
        path = payload.get("project_path")
        key = (Path(path).resolve(), payload.get("project_id")) if path else None
        matched = self._active is not None and self._active[0] == key
        if matched:
            self._active = None
        return {"deactivated": matched}

    def run(self, op, payload, *, check=None, land_changed=None):
        check = check or self.capture(payload)
        active = self._active
        project = check()
        action = op.removeprefix("desk.media.")
        if action == "list":
            return {"materials": desk.materials(project)}
        if action == "target":
            target, *_ = tracks.slot(project, payload)
            return {"target": target, "requires_confirmation": tracks.occupied(target)}
        if action in ("add_track", "add_file"):
            new = (tracks.slot_material(project, payload) if action == "add_track"
                   else desk.new_record(project, Path(payload["path"])))

            def insert(rows):
                check()
                for row in rows.values():
                    if all(row.get(k) == new[k] for k in ("path", "file_version", "source")):
                        return {"material": desk._view(project, row)}
                rows[new["id"]] = new
                return {"material": desk._view(project, new)}

            return desk.modify(project, insert)
        material_id = payload.get("material_id")
        if action == "remove":
            def remove(rows):
                check()
                rows.pop(material_id, None)
                return {"material_id": material_id}
            return desk.modify(project, remove)
        if action == "draft":
            def update(rows):
                check()
                row = rows.get(material_id)
                if not row:
                    raise ValueError("素材已从此项目移除")
                if payload.get("expected_file_version", row["file_version"]) != row["file_version"]:
                    return {"stale": True, "material_id": material_id}
                if "editor_state" in payload:
                    state = payload["editor_state"]
                    if not isinstance(state, dict):
                        raise ValueError("波形编辑草稿无效")
                    operations = state.get("operations", row["operations"])
                    desk.timeline(row["frames"], operations)
                    row.update(editor_state=state, operations=operations)
                if "speech_state" in payload:
                    if not isinstance(payload["speech_state"], dict):
                        raise ValueError("识别与翻译草稿无效")
                    row["speech_state"] = payload["speech_state"]
                return {"material": desk._view(project, row)}
            return desk.modify(project, update)
        material = desk.resolve_material(project, material_id)
        if ("expected_file_version" in payload
                and payload["expected_file_version"] != material["file_version"]):
            raise ValueError("暂存素材已更换，请重新选择后保存")
        if (action == "overwrite" and "expected_source" in payload
                and payload["expected_source"] != material["source"]):
            raise ValueError("绑定的原音轨已更换，请重新确认")
        saved_operations = material["operations"]
        if "operations" in payload:
            desk.timeline(material["frames"], payload["operations"])
            material["operations"] = payload["operations"]
        if action == "save_as":
            with project_write_scope(project):
                return self._save_as(project, material, check)
        if action not in ("overwrite", "commit"):
            raise ValueError("未知的调度台操作")
        if action == "overwrite" and material["source"].get("read_only"):
            raise ValueError("目录成品只读，可另存为新音频或拖入目标槽位")
        target = (material["source"] if action == "overwrite" else payload.get("target")) or {}
        if not target or target.get("project_id") != payload["project_id"]:
            raise ValueError("此素材没有绑定当前项目的原音轨")
        target, track = tracks.commit(project, material, target,
                                      confirm_overwrite=payload.get("confirm_overwrite"), check=check,
                                      cancelled=lambda: self._active is not active, land_changed=land_changed)
        if action == "overwrite" or (material["source"] and not material["source"].get("read_only")
                and all(material["source"].get(k) == target[k]
                for k in ("project_id", "category", "language", "item_id"))):
            new = desk.new_record(project, Path(track["delivery_path"]), source=target, name=target["filename"])

            def rebind(rows):
                row = rows.get(material_id)
                # A newer draft belongs to the old material timeline. Keep it
                # intact instead of rebasing its cuts onto the just-rendered clip.
                if (row and row["file_version"] == material["file_version"] and row["source"] == material["source"]
                        and row["operations"] in (saved_operations, material["operations"])):
                    row.update(new, id=material_id, speech_state=row.get("speech_state", {}))
                    return desk._view(project, row)
                return desk._view(project, row) if row else None

            material = desk.modify(project, rebind)
        return {**target, "material_id": material_id, "material": material, "target": target}

    @staticmethod
    def _save_as(project, material, check):
        folder = (project_record(project, "audio_desk.json").parent / "素材暂存").resolve()
        if not folder.is_relative_to(project):
            raise ValueError("素材暂存目录必须位于当前项目内")
        folder.mkdir(parents=True, exist_ok=True)
        temporary = folder / (".desk-" + uuid.uuid4().hex + ".tmp")
        stem = Path(material.get("original_name") or material["name"]).stem
        destination = None

        def insert(rows):
            nonlocal destination
            check()
            current = rows.get(material["id"])
            if not current or current["file_version"] != material["file_version"]:
                raise ValueError("暂存素材已变更，请重新选择")
            names = {row["name"].casefold() for row in rows.values()}
            number = 0
            while True:
                number += 1
                path = folder / f"{stem}（{number}）.wav"
                if path.name.casefold() not in names and not path.exists():
                    break
            os.rename(temporary, path)  # Windows refuses an intervening file.
            destination = path
            left, right, _ = desk.timeline(material["frames"], material["operations"])
            row = desk.new_record(project, path, spec=(material["sample_rate"], material["channels"],
                                           right - left, encoding))
            row["original_name"] = material.get("original_name") or material["name"]
            rows[row["id"]] = row
            return {"material": desk._view(project, row)}

        try:
            encoding = desk.render_encoding(material)
            desk.render_material(material, temporary, encoding=encoding)
            return desk.modify(project, insert)
        except Exception:
            if destination is not None:
                destination.unlink(missing_ok=True)
            raise
        finally:
            temporary.unlink(missing_ok=True)
