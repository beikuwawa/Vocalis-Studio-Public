"""Widgets adaptation over the shared backend audio job core.

Owns what only a Widgets host needs: the settings bus, GSV task takeover,
air/land adoption callbacks and the playback source protection that runs
before compact source retirement. The shared core never imports this module.
"""
from __future__ import annotations

import copy
from pathlib import Path

from PySide6.QtCore import QThreadPool, QTimer

from voicepack_backend.audio_processing_coordinator import (
    AudioExportCoordinator as _JobCoreCoordinator,
    _ExportSignals,
    _ExportWorker,
)


def air_audio_item(row, language="zh"):
    """One immutable item shape for adoption, preparation and page playback."""
    return {**copy.deepcopy(row["current_audio"]), "filename": row["filename"],
            "text": row["text"], "trigger_id": row["trigger_id"], "language": language}


def free_audio_item(row, speaker_id, task_id, language="zh"):
    from voicepack_backend.export_settings import export_language
    item = copy.deepcopy(row)
    item.update(speaker_id=speaker_id, task_id=task_id,
                filename=item.get("filename") or "%04d.wav" % item.get("index", 1),
                language=export_language(language))
    return item


class AudioExportCoordinator(_JobCoreCoordinator):
    """Application-level coordinator for the Widgets host."""

    def __init__(self, parent):
        super().__init__(parent)
        self._manager_ids = set()
        self._retirement_jobs = {}
        self._retirement_ids = {}
        self._retirement_managers = {}
        from voicepack_ui.export_controls import settings_bus
        settings_bus().changed.connect(self._settings_saved)
        parent.aboutToQuit.connect(self.cancel_all)
        self.retirement_requested.connect(self._schedule_compact_retirement)
        self.signals.finished.connect(self._retirement_finished)

    def _settings_saved(self, project):
        """Preferences do not change a track or emit a fake source revision.

        Pages rebind delivery specifications via their existing settings signal.
        delivery_record lazily detects specification/component changes. Emitting
        preparation_changed here would erase an unchanged crop selection.
        """

    def attach_manager(self, manager):
        if id(manager) in self._manager_ids:
            return
        self._manager_ids.add(id(manager))
        manager.record_changed.connect(lambda identifier: self._retire_terminal_source(manager, identifier))
        if hasattr(manager, "task_event"):
            manager.task_event.connect(lambda event: self._cancel_generated_preparations(manager, event.task_id))
        from voicepack_ui.air_coordinator import get_air_coordinator
        manager.record_changed.connect(lambda identifier: self._generated_changed(manager, identifier))
        get_air_coordinator(manager).updated.connect(
            lambda project, store, task_id, error: self._air_adopted(manager, project, store, task_id, error))
        from voicepack_ui.land_coordinator import get_land_coordinator
        get_land_coordinator(manager).updated.connect(
            lambda project, store, task_id, error: self._land_adopted(manager, project, store, task_id, error))

    def _retire_terminal_source(self, manager, task_id):
        from voicepack_backend.gsv_task_contract import TaskKind, ACTIVE_STATUSES
        record = manager.get(task_id)
        if record is None or record.request.kind != TaskKind.INFERENCE:
            return
        project = str(Path(record.request.project_path).resolve())
        self._retirement_managers[project] = manager
        if record.status not in ACTIVE_STATUSES:
            QTimer.singleShot(0, lambda: self._schedule_compact_retirement(project, task_id))

    def _retirement_finished(self, identifier, result=None, error=""):
        """Release one retirement dedup record; the core already popped arguments."""
        key = self._retirement_ids.pop(identifier, None)
        if key is not None:
            self._retirement_jobs.pop(key, None)

    def _schedule_compact_retirement(self, project, task_id):
        """One bounded cleanup after adoption/termination, never a scan timer."""
        from voicepack_backend.project_paths import compact_storage
        from voicepack_backend.gsv_task_contract import ACTIVE_STATUSES
        project = str(Path(project).resolve())
        key = (project, task_id)
        if key in self._retirement_jobs or not compact_storage(project):
            return
        from voicepack_backend.project_paths import read_project_descriptor
        if read_project_descriptor(project).get("workflow") == "tools":
            # These are immutable external input snapshots, not disposable GSV
            # outputs. An explicit parameter update must start from these bytes.
            # Keep them; don't launch an exclusive retirement pass that races
            # with the user's next crop/export or removes its reprocess source.
            return
        manager = self._retirement_managers.get(project)
        active_records = [row for row in manager.records(project) if row.status in ACTIVE_STATUSES] if manager else []
        active = [row.task_id for row in active_records]
        # Even a paused, visible raw-reference player keeps its source alive.
        from PySide6.QtWidgets import QApplication
        from voicepack_ui.media_player import AudioPlayer
        protected = []
        for widget in QApplication.topLevelWidgets():
            players = widget.findChildren(AudioPlayer)
            if isinstance(widget, AudioPlayer):
                players.append(widget)
            protected.extend(str(player.audio_path) for player in players
                if not getattr(player, "_closed", False) and player.audio_path)
        for row in active_records:
            request = row.request
            inputs = getattr(request, "inputs", {})
            values = list(inputs.values()) + list(getattr(request, "parameters", {}).get("aux_ref_audio_paths", []))
            for value in values:
                for entry in value if isinstance(value, (list, tuple)) else [value]:
                    if isinstance(entry, str) and Path(entry).is_absolute():
                        protected.append(entry)
        identifier = self.start(dict(operation="retire_compact_sources", project_path=project,
            task_ids=[task_id], active_task_ids=active, protected_paths=protected))
        self._retirement_jobs[key] = identifier
        self._retirement_ids[identifier] = key

    def adopt_land_source(self, project_path, project_id, item, settings, **kwargs):
        """Explicit silence/copy adoption uses the existing authoritative owner."""
        item = dict(copy.deepcopy(item), project_id=project_id)
        key = self._key(project_path, item)
        current = self.preparation_record(project_path, item, settings)
        if current and current.get("state") == "ready":
            return current.get("job_id", "")
        identifier = self.start(dict(operation="adopt_preparation", project_path=str(project_path),
            project_id=project_id, items=[copy.deepcopy(item)], settings=copy.deepcopy(settings),
            speaker_id=item["speaker_id"], task_id=item["task_id"], land_locked_source=True,
            preparation_purpose="land_locked_source", **kwargs))
        self._preparations[key] = dict(state="preparing", job_id=identifier,
            _signature=self._signature(item, settings), item=item, project_id=project_id,
            preparation_purpose="land_locked_source")
        self.preparation_changed.emit(*key, copy.deepcopy(self._preparations[key]))
        return identifier

    def _cancel_generated_preparations(self, manager, task_id):
        from voicepack_backend.gsv_task_contract import TaskStatus
        record = manager.get(task_id)
        if not record or record.status not in (TaskStatus.CANCELLING, TaskStatus.CANCELLED):
            return
        project = str(Path(record.request.project_path).resolve())
        for identifier, arguments in self._arguments.items():
            if str(Path(arguments.get("project_path", "")).resolve()) == project and arguments.get("task_id") == task_id:
                self.pending[identifier].set()

    def _generated_changed(self, manager, task_id):
        from voicepack_backend.gsv_task_contract import TaskKind, TaskStatus
        record = manager.get(task_id)
        if not record or record.request.kind != TaskKind.INFERENCE or not record.request.postprocess_settings:
            return  # Old projects are prepared only on explicit selection.
        if record.status in (TaskStatus.CANCELLING, TaskStatus.CANCELLED):
            self._cancel_generated_preparations(manager, task_id)
            return
        parameters = record.request.parameters
        if parameters.get("air_context") or parameters.get("air_voicepack") or parameters.get("land_context"):
            return  # Adopt its immutable source pointer before preparation.
        for row in record.result_data.get("items", []):
            if row.get("status") != "succeeded" or not row.get("validated"):
                continue
            item = free_audio_item(row, record.request.speaker_id, task_id, parameters.get("text_lang", "zh"))
            self.ensure_prepared(record.request.project_path, record.request.project_id, item,
                record.request.postprocess_settings)

    def _air_adopted(self, manager, project, store, task_id, error):
        record = manager.get(task_id)
        if error or not store or not record or not record.request.postprocess_settings:
            return
        from voicepack_backend.gsv_task_contract import TaskStatus
        if record.status in (TaskStatus.CANCELLING, TaskStatus.CANCELLED):
            return
        context = record.request.parameters.get("air_context") or record.request.parameters.get("air_voicepack") or {}
        language = context.get("language", "zh")
        for key in store.get("apply_summary", {}).get("adopted", []):
            item = air_audio_item(store["languages"][language]["items"][key], language)
            self.ensure_prepared(project, record.request.project_id, item, record.request.postprocess_settings)

    def _land_adopted(self, manager, project, store, task_id, error):
        record = manager.get(task_id)
        if error or not store or not record or not record.request.postprocess_settings:
            return
        from voicepack_backend.gsv_task_contract import TaskStatus
        from voicepack_backend.land_voicepack import land_audio_item
        if record.status in (TaskStatus.CANCELLING, TaskStatus.CANCELLED):
            return
        for identifier in store.get("apply_summary", {}).get("adopted", []):
            item = land_audio_item(store["items"][identifier])
            self.ensure_prepared(project, record.request.project_id, item, record.request.postprocess_settings)
