"""Read-only completion of visible recent projects over the original monitor.

No project/session selection, authority write, audio adoption or model job lives
here. Context reads and header checks use the existing global thread pool.
"""
import threading
import uuid
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from voicepack_backend.product_context import UninitializedProductMapping, load_product_context
from voicepack_service.project_ops import ProjectOpsError
from voicepack_ui.tool_export_completion import ToolExportCompletionMonitor


class _Signals(QObject):
    finished = Signal(str, int, object, str)


class _Load(QRunnable):
    def __init__(self, token, project, identity, store, signals):
        super().__init__()
        self.identifier, self.token = uuid.uuid4().hex, token
        self.project, self.identity, self.store, self.signals = project, identity, store, signals
        self.cancelled = threading.Event()

    def run(self):
        result, error = None, ""
        try:
            if not self.cancelled.is_set():
                config = self.store.load_project(self.project)
                if config.get("project_id") != self.identity:
                    raise ValueError("项目身份已改变，请刷新最近项目。")
                result = load_product_context(self.project, config, self.cancelled)
        except UninitializedProductMapping as exc:
            if config.get("workflow") == "tools" and config.get("lyrics", {}).get("status") == "tool_slots":
                result = "tool_uninitialized"
            else:
                error = str(exc)
        except Exception as exc:
            error = str(exc)
        try:
            self.signals.finished.emit(self.identifier, self.token, result, error)
        except RuntimeError:
            pass  # The service may already have destroyed its receiver at exit.


class RecentCompletionOps(QObject):
    def __init__(self, project_ops, parent=None):
        super().__init__(parent)
        self.projects = project_ops
        self.pool = QThreadPool.globalInstance()
        self._signals = _Signals(self)
        self._signals.finished.connect(self._loaded)
        self._send = None
        self._view, self._generation, self._token = "", 0, 0
        self._entries, self._loads, self._monitors, self._latest = {}, {}, {}, {}
        self._publications = {}

    def bind_events(self, sender):
        self._send = sender

    @staticmethod
    def _scope(payload):
        view, generation = payload.get("view_id"), payload.get("generation")
        if not isinstance(view, str) or not view or len(view) > 80:
            raise ProjectOpsError("bad_params", {"field": "view_id"})
        if type(generation) is not int or generation < 0:
            raise ProjectOpsError("bad_params", {"field": "generation"})
        return view, generation

    def watch(self, payload):
        view, generation = self._scope(payload)
        entries = payload.get("entries")
        if not isinstance(entries, list) or len(entries) > (5 if view == "home" else 12):
            raise ProjectOpsError("bad_params", {"field": "entries"})
        frozen = {}
        for row in entries:
            if not isinstance(row, dict):
                raise ProjectOpsError("bad_params", {"field": "entries"})
            raw, identity = row.get("path"), row.get("project_id")
            if not isinstance(raw, str) or not raw or not Path(raw).is_absolute() or not isinstance(identity, str) or not identity:
                raise ProjectOpsError("bad_params", {"field": "path/project_id"})
            key = (Path(raw), identity)
            if key in frozen:
                raise ProjectOpsError("bad_params", {"field": "entries"})
            frozen[key] = {"path": raw, "project_id": identity}
        for key in self._entries.keys() - frozen.keys():
            self._drop(key)
        self._view, self._generation = view, generation
        token = self._token
        for key, row in frozen.items():
            if key in self._entries and self._latest.get(key, {}).get("state") not in ("unknown", "tool_uninitialized"):
                # Keep the in-flight read/watcher; replay its last result in this view generation.
                self._entries[key]["path"] = row["path"]
                self._emit(self._entries[key], **self._latest[key])
                continue
            if key in self._entries:
                self._drop(key)
            self._entries[key] = row
            self._emit(row, state="checking", checking=True, total=None, completed_count=None,
                       incomplete_count=None, unknown_count=None, errors={})
            job = _Load(token, Path(key[0]), key[1], self.projects.store, self._signals)
            self._loads[job.identifier] = (job, row)
            self.pool.start(job)
        return {"status": "watching", "view_id": view, "generation": generation, "count": len(frozen)}

    def stop(self, payload):
        view, generation = self._scope(payload)
        matched = view == self._view and generation == self._generation
        if matched:
            self.stop_all()
        return {"stopped": matched}

    def stop_all(self):
        self._token += 1
        for key in list(self._entries):
            self._drop(key)
        self._view = ""

    def _drop(self, key):
        row = self._entries.pop(key)
        for job, loading in self._loads.values():
            if loading is row:
                job.cancelled.set()
        monitor = self._monitors.pop(key, None)
        if monitor is not None:
            monitor.stop()
            monitor.deleteLater()
        self._latest.pop(key, None)
        self._publications.pop(key, None)

    def _emit(self, row, *, publications_changed=False, **values):
        self._latest[(Path(row["path"]), row["project_id"])] = values
        if self._send is not None:
            self._send("project.completion.changed", {"view_id": self._view,
                "generation": self._generation, "publications_changed": publications_changed, **row, **values})

    def _loaded(self, identifier, token, result, error):
        entry = self._loads.pop(identifier, None)
        if entry is None or token != self._token or not self._view:
            return
        _job, row = entry
        key = (Path(row["path"]), row["project_id"])
        if self._entries.get(key) is not row:
            return
        if result == "tool_uninitialized":
            self._emit(row, state=result, checking=False, total=None, completed_count=None,
                       incomplete_count=None, unknown_count=None, errors={})
            return
        if error or result is None:
            self._emit(row, state="unknown", checking=False, total=None, completed_count=None,
                       incomplete_count=None, unknown_count=None, errors={"context": error or "项目成品待核验。"})
            return
        settings, rows, config = result
        monitor = ToolExportCompletionMonitor(self, pool=self.pool, include_gsv=True, include_air=True)
        self._monitors[key] = monitor
        monitor.changed.connect(lambda snapshot, t=token, r=row: self._changed(t, r, snapshot))
        try:
            monitor.set_context(key[0], settings, rows, config)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self._emit(row, state="unknown", checking=False, total=None, completed_count=None,
                       incomplete_count=None, unknown_count=None, errors={"context": str(exc)})

    def _changed(self, token, row, snapshot):
        key = (Path(row["path"]), row["project_id"])
        if token != self._token or self._entries.get(key) is not row:
            return
        unknown, errors = snapshot.get("unknown", {}), snapshot.get("errors", {})
        checking = bool(snapshot.get("checking"))
        completed = snapshot.get("completed", {})
        changed = False
        if not checking:
            # Only settled monitor data. A replacement can leave the count unchanged.
            previous = self._publications.get(key)
            changed = previous is not None and previous != completed
            self._publications[key] = completed
        self._emit(row, publications_changed=changed, state="checking" if checking else "unknown" if unknown or errors else "ready",
            checking=checking, total=snapshot.get("total"),
            completed_count=len(completed),
            incomplete_count=len(snapshot.get("incomplete", {})), unknown_count=len(unknown), errors=dict(errors))
