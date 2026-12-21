"""Thin project export/postprocessing preferences over ExportSettingsStore.

Both panels use the same original settings JSON. These synchronous functions
are intended for the existing service job boundary: save may create and probe
the selected directory, so callers must not run it on the GUI thread. There is
no worker, DSP, track invalidation or separate settings authority in this module.
"""
from dataclasses import dataclass
from pathlib import Path

from voicepack_backend.export_settings import (
    ExportSettingsConflict,
    ExportSettingsError,
    ExportSettingsStore,
    resolve_export_root,
    validate_export_settings,
)
from voicepack_backend.project_access import ProjectBusyError
from voicepack_service.project_ops import ProjectOpsError


@dataclass(frozen=True)
class _Context:
    project: Path
    project_id: str


class ProjectAudioSettingsOps:
    """The opened ProjectOps context owns both GSV and tools panel access."""

    def __init__(self, project_ops):
        self.projects = project_ops

    def _context(self, payload):
        if not isinstance(payload, dict):
            raise ProjectOpsError("bad_params", {"field": "payload"})
        opened = self.projects.opened
        if (not isinstance(opened, dict) or not opened.get("path")
                or not isinstance(opened.get("config"), dict)):
            raise ProjectOpsError("project_not_open", {})
        config = opened["config"]
        project_id = config.get("project_id")
        if not isinstance(project_id, str) or not project_id:
            raise ProjectOpsError("project_invalid", {"detail": "Opened project has no stable project_id"})
        if payload.get("project_id") != project_id:
            raise ProjectOpsError("project_audio_settings_stale_context", {})
        path = Path(opened["path"])
        if not path.is_absolute():
            raise ProjectOpsError("project_invalid", {"detail": "Opened project path must be absolute"})
        return _Context(path.resolve(), project_id)

    def _assert_active(self, context):
        opened = self.projects.opened
        config = opened.get("config") if isinstance(opened, dict) else None
        if (not isinstance(config, dict) or not opened.get("path")
                or config.get("project_id") != context.project_id
                or Path(opened["path"]).resolve() != context.project):
            raise ProjectOpsError("project_audio_settings_stale_context", {})

    @staticmethod
    def _snapshot(context, store, settings, revision):
        return {"project_id": context.project_id, "project_path": str(context.project),
                "settings": settings, "revision": revision,
                "export_root": str(resolve_export_root(context.project, settings)),
                "settings_path": str(store.path)}

    def get(self, payload):
        context = self._context(payload)
        store = ExportSettingsStore(context.project)
        try:
            # Reading a panel must not persist defaults or create output trees.
            settings, revision = store.load()
            result = self._snapshot(context, store, settings, revision)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ProjectOpsError("project_audio_settings_unreadable", {"detail": str(exc)}) from exc
        self._assert_active(context)
        return result

    def save(self, payload):
        context = self._context(payload)
        revision, settings = payload.get("expected_revision"), payload.get("settings")
        if type(revision) is not int or revision < 0:
            raise ProjectOpsError("bad_params", {"field": "expected_revision"})
        if not isinstance(settings, dict):
            raise ProjectOpsError("bad_params", {"field": "settings"})
        store = ExportSettingsStore(context.project)
        try:
            normalized = validate_export_settings(settings)
            previous, _ = store.load()
            self._assert_active(context)
            # Backend save owns the exclusive lease, revision CAS, writable
            # directory probe and atomic JSON replacement. Do not repeat them.
            saved_revision = store.save(normalized, revision)
            if any(normalized[key] != previous[key] for key in ("channels", "sample_rate")):
                from voicepack_service.track_delivery_preparation import schedule
                schedule(context.project, self.projects.opened["config"]["category"], normalized)
        except ProjectOpsError:
            raise
        except ExportSettingsConflict as exc:
            raise ProjectOpsError("project_audio_settings_busy", {"detail": str(exc)}) from exc
        except ProjectBusyError as exc:
            raise ProjectOpsError("project_busy", {"detail": str(exc)}) from exc
        except ExportSettingsError as exc:
            # The existing backend deliberately uses the same exception type
            # for CAS and validation. Classify by the small authority record,
            # never by matching localized exception text. Only failures reread.
            try:
                _, current = store.load()
            except (OSError, ValueError, KeyError, TypeError):
                current = revision
            if current != revision:
                raise ProjectOpsError("project_audio_settings_revision_stale", {"current": current}) from exc
            raise ProjectOpsError("project_audio_settings_invalid", {"detail": str(exc)}) from exc
        except ValueError as exc:
            # Malformed JSON is raised directly by the shared reader; preserve
            # the authority and report it instead of replacing it with defaults.
            raise ProjectOpsError("project_audio_settings_invalid", {"detail": str(exc)}) from exc
        except (OSError, KeyError, TypeError) as exc:
            raise ProjectOpsError("project_audio_settings_write_failed", {"detail": str(exc)}) from exc
        # A completed save belongs to this frozen project even if the user has
        # navigated away; the job's project/generation guard owns UI adoption.
        return self._snapshot(context, store, normalized, saved_revision)
