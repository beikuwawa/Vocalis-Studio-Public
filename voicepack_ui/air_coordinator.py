"""Application-owned adoption of air task results, independent of open pages."""
from __future__ import annotations

from voicepack_backend.project_paths import speaker_path, generated_root, processing_path, audio_path, lyrics_directory
import copy
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, Slot
from PySide6.QtWidgets import QApplication

from voicepack_backend.air_voicepack import apply_air_task_result
from voicepack_backend.storage import object_hash
from voicepack_backend.gsv_task_contract import ACTIVE_STATUSES, TaskKind


class _ApplySignals(QObject):
    finished = Signal(str, str, object, object, str)


class _ApplyResult(QRunnable):
    def __init__(self, task_id, fingerprint, project, request, result, language, signals, checkpoint=False,
                 adopter=None):
        super().__init__()
        self.task_id, self.fingerprint, self.project = task_id, fingerprint, project
        self.request, self.result, self.language, self.signals = request, result, language, signals
        self.checkpoint = checkpoint
        self.adopter = adopter

    def run(self):
        try:
            if self.checkpoint:
                from voicepack_backend.storage import read_json
                from voicepack_backend.inference import validate_inference_items
                path = speaker_path(self.project, self.request["speaker_id"], "tasks") / self.task_id / "inference_checkpoint.json"
                self.result = validate_inference_items(self.request, read_json(path))
            store = (self.adopter(self.project, self.request, self.result) if self.adopter else
                     apply_air_task_result(self.project, self.request, self.result, self.language))
            error = ""
        except Exception as exc:
            store, error = None, str(exc)
        try:
            self.signals.finished.emit(self.task_id, self.fingerprint, self.project, store, error)
        except RuntimeError:
            # Application teardown may delete the receiver after the store write.
            pass


class AirResultCoordinator(QObject):
    """Only data adoption runs here; synthesis remains in the existing manager."""

    updated = Signal(object, object, str, str)

    def __init__(self, manager, parent=None):
        super().__init__(parent)
        self.manager = manager
        self._closed = False
        self._applied = {}
        self._failed = {}
        self._inflight = set()
        # Serial store writes preserve the order of historical task snapshots.
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self._signals = _ApplySignals(self)
        self._signals.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        manager.record_changed.connect(self._record_changed)

    @property
    def pending_count(self):
        return len(self._inflight)

    @Slot(str)
    def _record_changed(self, task_id):
        if not self._closed:
            self._consider(self.manager.get(task_id))

    def reconcile(self, project, *, reuse_open_discovery=False):
        """Recover historical results; explicit calls also retry failed adoption."""
        if self._closed:
            return
        # Only the ordinary page initialization opts in. Explicit recovery must
        # still discover new state files, including after a project is reopened.
        fresh = (reuse_open_discovery and
                 getattr(self.manager, "has_open_project_discovery", lambda _project: False)(project))
        records = self.manager.records(Path(project).resolve(), refresh=not fresh)
        for record in sorted(records, key=lambda value: value.created_at):
            self._consider(record, retry_failure=True)

    def _consider(self, record, retry_failure=False):
        if record is None or record.request.kind != TaskKind.INFERENCE:
            return
        active = record.status in ACTIVE_STATUSES
        # A streamed event alone is insufficient. The worker writes this full
        # inventory before emitting it, so it can be verified off the GUI thread.
        if active and (record.result_data.get("checkpoint_protocol") != 1 or
                       not (record.task_dir / "inference_checkpoint.json").is_file()):
            return
        parameters = record.request.parameters
        context = self._context(parameters)
        if not isinstance(context, dict) or not context:
            return
        request = copy.deepcopy(record.request.to_dict(record.task_id))
        result = copy.deepcopy(record.result_data)
        # A failed/cancelled legacy task can legitimately have no result yet.
        # Task status still reports its error; there is no audio inventory to adopt.
        if not isinstance(result, dict) or not isinstance(result.get("items"), list):
            return
        fingerprint = object_hash({"request": request, "result": result})
        key = record.task_id, fingerprint
        if (key in self._inflight or self._applied.get(record.task_id) == fingerprint
                or not retry_failure and self._failed.get(record.task_id) == fingerprint):
            return
        project = Path(request["project_path"]).resolve()
        language = context.get("language", "zh")
        self._inflight.add(key)
        self.pool.start(_ApplyResult(record.task_id, fingerprint, project, request, result,
                                     language, self._signals, checkpoint=active,
                                     adopter=self._adopter()))

    def _context(self, parameters):
        return parameters.get("air_voicepack") or parameters.get("air_context")

    def _adopter(self):
        return None

    @Slot(str, str, object, object, str)
    def _finished(self, task_id, fingerprint, project, store, error):
        self._inflight.discard((task_id, fingerprint))
        if error:
            self._failed[task_id] = fingerprint
        else:
            self._applied[task_id] = fingerprint
            self._failed.pop(task_id, None)
        if not self._closed:
            self.updated.emit(project, store, task_id, error)

    def dispose(self):
        """Used for app teardown, never when a production page closes."""
        if self._closed:
            return
        self._closed = True
        try:
            self.manager.record_changed.disconnect(self._record_changed)
        except (RuntimeError, TypeError):
            pass
        if getattr(self.manager, "_air_result_coordinator", None) is self:
            delattr(self.manager, "_air_result_coordinator")


def get_air_coordinator(manager):
    """Return the application-owned singleton for this existing task manager."""
    app = QApplication.instance()
    if app is None:
        raise RuntimeError("空战成果协调器需要已启动的 QApplication。")
    coordinator = getattr(manager, "_air_result_coordinator", None)
    if coordinator is None or coordinator._closed:
        coordinator = AirResultCoordinator(manager, app)
        manager._air_result_coordinator = coordinator
        app.aboutToQuit.connect(coordinator.dispose)
    return coordinator
