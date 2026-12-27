"""One pass over the frozen air table, using the ordinary per-slot inference and adoption path."""

import copy
import uuid
from dataclasses import replace

from PySide6.QtCore import QObject, QTimer, Signal

from voicepack_backend import air_voicepack as air
from voicepack_backend.gsv_task_contract import ACTIVE_STATUSES, TaskStatus
from voicepack_service.project_ops import ProjectOpsError


class AirProductionBatch(QObject):
    settled = Signal()

    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.view = {}
        self.rows = []
        self.template = None
        self.reference_task = ""
        self.reference_error = ""
        self.manager = None
        self.coordinator = None
        self.preparation = ""
        self.next_slot = QTimer(self)
        self.next_slot.setSingleShot(True)
        self.next_slot.timeout.connect(self._advance)

    @property
    def pending(self):
        return self.view.get("status") in ("running", "stopping")

    def _publish(self, last=""):
        self.view["last_item_id"] = last
        snapshot = copy.deepcopy(self.view)
        self.owner._emit("air.production_batch.changed", snapshot)
        return snapshot

    def _plan(self, context, store):
        partition = store["languages"][context.language]
        frozen = {row["item_id"]: row for row in air.freeze_air_items(store, language=context.language, overwrite=True)}
        monitor = self.owner._completion_owner()
        watched = monitor._completion_context or {}
        observed = {}
        if (watched.get("project_path") == str(context.project) and watched.get("language") == context.language
                and monitor._completion_current()):
            observed = monitor._completion_snapshot.get("completed", {})
        rows, replacements = [], 0
        for key in partition["order"]:
            original = partition["items"][key]
            row = frozen.get(key)
            if row is None:
                row = {"item_id": key, "filename": original["filename"], "text": str(original.get("text") or "")}
                if row["text"].strip():
                    row["error"] = "当前槽位不符合生成条件：" + str(original.get("issues") or "台词尚未就绪")
            else:
                row.update(replace_current_only=True, preserve_prior_audio=True)
                replacements += bool(original.get("current_audio") or key in observed)
            rows.append(row)
        return rows, replacements

    def handle(self, action, payload):
        with self.owner._bind(payload) as context:
            if context.workflow != "gsv":
                raise ProjectOpsError("bad_params", {"field": "workflow"})
            scope = self.owner._attach_context({}, context)
            if action in ("state", "stop"):
                if any(self.view.get(key) != scope[key] for key in ("project_id", "project_path", "language")):
                    return {}
                if action == "stop":
                    if self.view["batch_id"] != payload.get("batch_id"):
                        raise ProjectOpsError("submit_rejected", {"detail": "当前批量制作已改变。"})
                    self.stop()
                return copy.deepcopy(self.view)
            if self.pending:
                raise ProjectOpsError("submit_rejected", {"detail": "已有一批空战语音正在制作。"})
            if action == "preview":
                store, _ = self.owner.air._load(context, initialized=True)
                rows, replacements = self._plan(context, store)
                return dict(scope, total=len(rows), replace_count=replacements,
                            revision=self.owner.air._revision(store, context))
            if action != "start":
                raise ProjectOpsError("unknown_op", {"op": action})
            if payload.get("confirm_replace") is not True or payload.get("speaker_id") != context.speaker_id:
                raise ProjectOpsError("submit_rejected", {"detail": "请按当前说话人重新确认批量制作。"})
            with self.owner.air._write(context, payload) as store:
                rows, replacements = self._plan(context, store)
                if type(payload.get("replace_count")) is not int or replacements != payload["replace_count"]:
                    raise ProjectOpsError("submit_rejected", {"detail": "将被替换的音轨数量已变化，请重新确认。"})
                # Capture edit/gain once at confirmation, before later slots wait in the queue.
                from voicepack_backend.audio_tracks import read_raw_track_records
                prefix = "air:" + context.language + ":"
                keys = [prefix + row["item_id"] for row in rows if row.get("prior_audio_id")]
                tracks = read_raw_track_records(context.project, keys) if keys else {}
                for row in rows:
                    if "index" not in row:
                        continue
                    prior = tracks.get(prefix + row["item_id"], {})
                    if (prior.get("source_item") or prior).get("audio_id") != row["prior_audio_id"]:
                        prior = {}
                    row["prior_track"] = [prior.get("base_id", ""), prior.get("edit_revision", 0)]
                    row["prior_gain_db"] = prior.get("gain_db", 0)
                first = next((row for row in rows if "index" in row), None)
                template = None
                if first is not None:
                    flow = self.owner.flow
                    if flow is None:
                        raise ProjectOpsError("service_not_ready", {})
                    template = flow._slot_request([first], "air_context", language=context.language,
                        postprocess_settings=self.owner._audio_settings(context.project), synthesis=payload.get("synthesis"))
                    manager = self.owner._adoption_instance().manager
                    if manager is not self.manager:
                        if self.manager is not None:
                            self.manager.record_changed.disconnect(self._task_changed)
                        self.manager = manager
                        manager.record_changed.connect(self._task_changed)
                self.rows, self.template, self.reference_task = rows, template, ""
                self.reference_error = ""
                self.view = dict(scope, batch_id=uuid.uuid4().hex, status="running", total=len(rows), completed=0,
                                 succeeded=0, manual=0, failed=0, missing=0, manual_items=[], failures=[], missing_items=[],
                                 current_index=0, item_id="", filename="", task_id="", replace_count=replacements)
                # The first real task captures the shared reference at confirmation, even with leading empty rows.
                self._advance()
                return copy.deepcopy(self.view)

    def stop(self):
        if self.view.get("status") == "running":
            self.view["status"] = "stopping"
            self._publish()
            if not self.view["task_id"]:
                self.next_slot.start(0)

    def _advance(self):
        view = self.view
        if not self.pending or view["task_id"]:
            return
        while view["status"] == "running" and view["completed"] < len(self.rows):
            row = self.rows[view["completed"]]
            view.update(current_index=view["completed"] + 1, item_id=row["item_id"], filename=row["filename"])
            if "index" not in row:
                if row.get("error"):
                    view["failures"].append({"item_id": row["item_id"], "filename": row["filename"], "detail": row["error"]})
                    view["failed"] += 1
                else:
                    view["missing_items"].append(row["filename"])
                    view["missing"] += 1
                view["completed"] += 1
                continue
            if self.reference_error:
                self._finish_slot(self.reference_error)
                return
            params = dict(self.template.parameters, text=row["text"], items=[row],
                          air_context={"language": view["language"], "items": [row]}, air_production_batch=view["batch_id"])
            try:
                task_id = self.manager.submit(replace(self.template, parameters=params),
                                              batch_reference_task=self.reference_task)
            except (KeyError, OSError, RuntimeError, ValueError) as exc:
                if not self.reference_task:
                    # No trusted first-task snapshot exists. A later row must not capture a replacement source.
                    self.reference_error = "本批未能冻结共同推理输入：" + str(exc)
                self._finish_slot(str(exc))
                return
            view["task_id"] = task_id
            if not self.reference_task:
                self.reference_task = task_id
                # Reuse the runtime and model identity captured by the first real submit, in addition to the reference.
                submitted = self.manager.get(task_id).request
                self.template = replace(self.template, runtime_profile=submitted.runtime_profile,
                                        inputs={**self.template.inputs, **submitted.inputs})
            self._publish()
            return
        view.update(status="stopped" if view["status"] == "stopping" else "completed", task_id="")
        self.rows, self.template = [], None
        self._publish()
        self.settled.emit()

    def _task_changed(self, task_id):
        if not self.pending or self.view["task_id"] != task_id:
            return
        record = self.manager.get(task_id)
        if record.status in ACTIVE_STATUSES:
            return
        if record.status != TaskStatus.SUCCEEDED or not (record.result_data or {}).get("items"):
            if task_id == self.reference_task and not record.request.inputs.get("ref_audio_sha256"):
                self.reference_error = "本批参考音频未能冻结：" + str(record.error or record.message)
            self._finish_slot(str(record.error or record.message or "生成未获得可用音频。"))

    def observe(self, event, data):
        if not self.pending or not data.get("task_id") or data["task_id"] != self.view["task_id"]:
            return
        if event == "air.generated":
            errors = data.get("preparation_errors") or []
            self.preparation = next((entry["job_id"] for entry in data.get("preparations", ())
                                     if entry["item_id"] == self.view["item_id"] and entry.get("job_id")), "")
            if self.preparation and self.coordinator is None:
                self.coordinator = self.owner._coordinator_instance()
                self.coordinator.signals.finished.connect(self._preparation_finished)
            if not self.preparation:
                detail = data.get("detail") or (errors[0].get("detail") if errors else "")
                self._finish_slot(detail or ("台词或音轨已变化，本次结果未采用。" if data.get("conflicts")
                                             else "本次结果未进入音轨准备。"))
        elif event == "air.audio.changed" and data.get("item_id") == self.view["item_id"]:
            state = data.get("state")
            if state == "ready" and data.get("has_track"):
                self._finish_slot("")
            elif state == "needs_manual" and data.get("manual_recovery"):
                self._finish_slot("", recovery=data["manual_recovery"])
            elif state in ("ready", "error", "needs_manual", "pending", "outdated", "failed", "cancelled"):
                self._finish_slot(str(data.get("detail") or state))

    def _preparation_finished(self, job, _result, error):
        # A superseded preparation deliberately emits no row-ready event.
        if self.preparation and job == self.preparation:
            self._finish_slot(error or "音轨准备已结束，本次结果未成为当前音轨。")

    def manual_adopted(self, data):
        view = self.view
        if any(view.get(key) != data.get(key) for key in ("project_path", "project_id", "language", "speaker_id")):
            return
        entry = next((row for row in view.get("manual_items", ()) if row["failure_id"] == data.get("failure_id")
                      and row["item_id"] == data.get("item_id")), None)
        if entry:
            view["manual_items"].remove(entry)
            view["manual"] -= 1
            view["succeeded"] += 1
            self._publish(last=entry["item_id"])

    def _finish_slot(self, error, *, recovery=None):
        view = self.view
        self.preparation = ""
        if recovery:
            view["manual"] += 1
            view["manual_items"].append(dict(recovery, item_id=view["item_id"], filename=view["filename"]))
        elif error:
            view["failed"] += 1
            view["failures"].append({"item_id": view["item_id"], "filename": view["filename"], "detail": error})
        else:
            view["succeeded"] += 1
        view["completed"] += 1
        view["task_id"] = ""
        self._publish(last="" if error or recovery else view["item_id"])
        self.next_slot.start(0)
