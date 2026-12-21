"""Application-owned ASR result adoption, independent of the visible speaker."""

from __future__ import annotations


from voicepack_backend.project_paths import project_descriptor_path

import json
import os
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from voicepack_backend.annotations import AnnotationStore, AnnotationError, AnnotationConflict, _lock
from voicepack_backend.gsv_task_contract import TaskKind, TaskStatus
from voicepack_backend.training_drafts import TrainingDraftStore, DraftConflict


class AnnotationCoordinator(QObject):
    annotation_changed = Signal(str, str, object)
    candidate_added = Signal(str, str, object)
    apply_error = Signal(str, str)

    def __init__(self, manager, parent=None, *, auto_ready=True,
                 protect_existing_list=False, recover_on_start=True):
        super().__init__(parent)
        self.manager = manager
        self.auto_ready = auto_ready
        self.protect_existing_list = protect_existing_list
        self._editing = set()
        self._owners = set()
        self._handling = set()
        manager.record_changed.connect(self._task_changed)
        self._startup = QTimer(self)
        self._startup.setSingleShot(True)
        self._startup.timeout.connect(self._recover)
        if recover_on_start:
            self._startup.start(0)

    @staticmethod
    def _key(project_path, speaker_id):
        return os.path.normcase(str(Path(project_path).resolve())), speaker_id

    def set_editing(self, project_path, speaker_id, dirty, owner=None):
        token = id(owner) if owner is not None else 0
        key = (*self._key(project_path, speaker_id), token)
        if dirty:
            self._editing.add(key)
        else:
            self._editing.discard(key)
        if owner is not None and token not in self._owners and hasattr(owner, "destroyed"):
            self._owners.add(token)
            owner.destroyed.connect(lambda _obj=None, value=token: self._clear_token(value))

    def _clear_token(self, token):
        self._editing = {key for key in self._editing if key[2] != token}
        self._owners.discard(token)

    def clear_owner(self, owner):
        self._clear_token(id(owner))

    def is_editing(self, project_path, speaker_id):
        key = self._key(project_path, speaker_id)
        return any(entry[:2] == key for entry in self._editing)

    @staticmethod
    def _draft_store(project_path):
        project_path = Path(project_path).resolve()
        config = json.loads((project_descriptor_path(project_path)).read_text(encoding="utf-8"))
        return TrainingDraftStore(project_path, config)

    def _save_application(self, record, patch):
        from voicepack_backend.project_store import _atomic_json_write
        record.result_data.update(patch)
        # The validated terminal state was saved before this separate application
        # step. A recovery marker error must not change the worker's outcome.
        _atomic_json_write(record.state_path, record.to_dict())

    def _recover(self):
        self.recover()

    def recover(self, project_path=None, speaker_id=None):
        for record in self.manager.records():
            if project_path is not None and self._key(record.request.project_path, "")[0] != self._key(project_path, "")[0]:
                continue
            if speaker_id is not None and record.request.speaker_id != speaker_id:
                continue
            self.process_task(record.task_id)

    def process_task(self, task_id):
        self._task_changed(task_id)

    def _result_revision(self, record, store):
        cached = record.result_data.get("candidate_revision") or record.result_data.get("applied_annotation_revision")
        if cached:
            return store.read_revision(cached)
        path = record.result_data.get("metadata_path") or record.result_data.get("manifest_path")
        if not path:
            raise AnnotationError('ASR完成结果缺少metadata路径')
        parent = record.request.parameters.get("parent_revision")
        if parent:
            for entry in store.list_revisions():
                if entry.get("source_task_id") == record.task_id and entry.get("revision") != record.task_id:
                    candidate = store.read_revision(entry["revision"])
                    if candidate.get("retry_manifest") == path and candidate.get("parent_revision") == parent:
                        return candidate
            return store.merge_result(path, parent)
        return store.register_result(path)

    def _task_changed(self, task_id):
        record = self.manager.get(task_id)
        if (record is None or record.request.kind != TaskKind.ASR
                or record.request.parameters.get("purpose", "dataset_annotation") != "dataset_annotation"
                or record.status not in {TaskStatus.SUCCEEDED, TaskStatus.PARTIAL}
                or record.result_data.get("annotation_application") in {"applied", "candidate"}
                or task_id in self._handling):
            return
        self._handling.add(task_id)
        try:
            store = AnnotationStore(record.request.project_path, record.request.speaker_id, record.request.project_id)
            revision = self._result_revision(record, store)
            drafts = self._draft_store(record.request.project_path)
            document = drafts.load()
            if document["project_id"] != record.request.project_id:
                raise AnnotationError('ASR完成时项目身份已改变，未回填')
            saved = document["speakers"][record.request.speaker_id]
            if saved.get("annotation_revision") == revision["revision"] and store.current_revision() == revision["revision"]:
                self._save_application(record, {"annotation_application": "applied", "applied_annotation_revision": revision["revision"]})
                return
            parameters = record.request.parameters
            unchanged = (saved.get("input_revision", 0) == parameters.get("input_revision", 0)
                         and saved.get("list_path", "") == parameters.get("source_list_path", "")
                         and saved.get("annotation_revision", "") == parameters.get("annotation_revision", ""))
            manual_list = False
            if self.protect_existing_list and saved.get("list_path"):
                current_revision = saved.get("annotation_revision")
                manual_list = not current_revision or (
                    Path(saved["list_path"]).resolve() !=
                    Path(store.read_revision(current_revision)["list_path"]).resolve())
            if (record.status == TaskStatus.PARTIAL or not unchanged or manual_list
                    or self.is_editing(record.request.project_path, record.request.speaker_id)):
                self._candidate(record, revision, drafts)
                return
            try:
                self._adopt(record.request.project_path, record.request.speaker_id, revision,
                            source_task_id=task_id, expected_input_revision=saved["input_revision"],
                            annotation_ready=self.auto_ready)
            except DraftConflict:
                self._candidate(record, revision, drafts)
                return
            self._save_application(record, {"annotation_application": "applied", "applied_annotation_revision": revision["revision"]})
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.apply_error.emit(task_id, str(exc))
        finally:
            self._handling.discard(task_id)

    def _candidate(self, record, revision, drafts):
        drafts.patch_speaker(record.request.speaker_id, {
            "asr_candidate_revision": revision["revision"], "asr_stats": revision["stats"],
            "asr_metadata_path": revision["metadata_path"], "asr_task_id": record.task_id,
        })
        self._save_application(record, {"annotation_application": "candidate", "candidate_revision": revision["revision"]})
        self.candidate_added.emit(str(record.request.project_path), record.request.speaker_id, revision)

    def _adopt(self, project_path, speaker_id, revision, source_task_id="", expected_input_revision=None,
               confirmed_partial=False, annotation_ready=True):
        drafts = self._draft_store(project_path)
        store = AnnotationStore(project_path, speaker_id)
        with _lock(drafts.path):
            document = drafts.load()
            saved = document["speakers"][speaker_id]
            if expected_input_revision is not None and saved["input_revision"] != expected_input_revision:
                raise DraftConflict('用户已修改该说话人输入，结果保留为候选')
            expected = store.current_revision()
            active = store.activate_revision(revision["revision"], expected_revision=expected,
                                              confirmed_partial=confirmed_partial)
            try:
                document = drafts.patch_speaker(speaker_id, {
                    # Legacy metadata has absolute audio paths. An unrelated current
                    # directory must never redirect them by GSV's basename lookup.
                    "list_path": active["list_path"], "audio_dir": active.get("audio_dir", ""),
                    "annotation_revision": active["revision"], "annotation_state": "partial" if active["stats"]["failed"] + active["stats"]["pending"] else "ready",
                    "annotation_ready": annotation_ready, "asr_task_id": source_task_id or active.get("source_task_id") or active.get("task_id", ""),
                    "asr_candidate_revision": "", "asr_stats": active["stats"],
                    "asr_metadata_path": active["metadata_path"],
                }, expected_input_revision=saved["input_revision"])
            except (OSError, ValueError):
                # Restore only our own just-created pointer, preserving files.
                with _lock(store.index_path):
                    index = store._index()
                    if index.get("active_revision") == active["revision"]:
                        index["active_revision"] = expected
                        from voicepack_backend.storage import write_json
                        write_json(store.index_path, index)
                raise
        self.annotation_changed.emit(str(Path(project_path).resolve()), speaker_id, active)
        return document

    def apply_candidate(self, task_id, confirmed_partial=False):
        record = self.manager.get(task_id)
        if record is None or record.request.kind != TaskKind.ASR or record.status not in {TaskStatus.SUCCEEDED, TaskStatus.PARTIAL}:
            raise AnnotationError('请选择已完成或部分完成的ASR任务')
        if record.request.parameters.get("purpose", "dataset_annotation") != "dataset_annotation":
            raise AnnotationError('参考文本识别不能采用为训练标注。')
        if self.is_editing(record.request.project_path, record.request.speaker_id):
            raise AnnotationConflict('该说话人的输入或校对文本尚未保存，请先保存再采用')
        store = AnnotationStore(record.request.project_path, record.request.speaker_id, record.request.project_id)
        revision = self._result_revision(record, store)
        self._adopt(record.request.project_path, record.request.speaker_id, revision,
                    source_task_id=task_id, confirmed_partial=confirmed_partial)
        self._save_application(record, {"annotation_application": "applied", "applied_annotation_revision": revision["revision"]})
        return revision

    def adopt_revision(self, project_path, speaker_id, revision):
        store = AnnotationStore(project_path, speaker_id)
        if store.current_revision() != revision["revision"]:
            raise AnnotationConflict('该修订不再是当前标注；请重新加载')
        if self.is_editing(project_path, speaker_id):
            raise AnnotationConflict('该说话人仍有未保存输入；新标注已保存，请保存输入后再采用')
        return self._adopt(project_path, speaker_id, revision,
                           confirmed_partial=bool(revision["stats"]["failed"] + revision["stats"]["pending"]))

