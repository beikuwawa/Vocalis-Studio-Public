"""Prepare existing editable tracks when opening a project or changing its PCM format."""
from pathlib import Path
from threading import Condition, Lock

from PySide6.QtCore import QThreadPool

from voicepack_backend.audio_export import item_export_key
from voicepack_backend.audio_tracks import delivery_ready, ensure_track_delivery, read_selected_tracks, track_record_is_current
from voicepack_backend.export_settings import ExportSettingsStore
from voicepack_backend.project_paths import project_record


_passes = {}
_lock = Lock()


def _active_items(project, category):
    if category == "air":
        from voicepack_backend.air_voicepack import air_audio_item, load_air_store
        partitions = load_air_store(project)["languages"].values()
        return [air_audio_item(row) for part in partitions for row in part.get("items", {}).values()
                if row.get("current_audio")]
    from voicepack_backend.land_voicepack import land_audio_item, load_land_store_raw
    # Compare stable IDs, edits and digests. read_selected_tracks resolves the
    # actual delivery paths; inactive source history is not a delivery input.
    rows = load_land_store_raw(project, audio_metadata_only=True)["items"].values()
    return [land_audio_item(row) for row in rows if row.get("current_audio")]


def _depth_change(track, settings):
    # Previously rendered audio remains intact until this specific slot is used.
    old = track.get("delivery_specification") or track["clip_specification"]
    return old["encoding"] != settings["encoding"]


class _Preparation:
    def __init__(self):
        self.condition = Condition()
        self.finished = False
        self.completed = {}
        self.error = ""

    def run(self, project, category, settings):
        try:
            settings = settings or ExportSettingsStore(project).load()[0]
            items = _active_items(project, category)
            tracks = read_selected_tracks(project, (item_export_key(item) for item in items))
            for item in items:
                key = item_export_key(item)
                track = tracks.get(key)
                error = ""
                if (track_record_is_current(track, item) and not _depth_change(track, settings)
                        and not delivery_ready(track, settings)):
                    try:
                        ensure_track_delivery(project, item, track, settings)
                    except (ValueError, OSError) as exc:
                        error = str(exc)
                with self.condition:
                    self.completed[key] = error
                    self.condition.notify_all()
        except Exception as exc:
            self.error = str(exc)
        finally:
            with self.condition:
                self.finished = True
                self.condition.notify_all()


def schedule(project, category, settings=None):
    from voicepack_backend import audio_state

    project = Path(project).resolve()
    if category not in ("land", "air"):
        return
    if not audio_state.enabled(project) and not project_record(project, "audio_tracks.json").is_file():
        return
    preparation = _Preparation()
    with _lock:
        _passes[project] = preparation
    QThreadPool.globalInstance().start(lambda: preparation.run(project, category, settings))


def await_current(project, entries, settings):
    """Finish requested format changes for selected, non-skipped entries before publication."""
    stale = {item_export_key(entry["item"]): entry for entry in entries
             if not delivery_ready(entry["track"], settings)}
    if not stale:
        return
    with _lock:
        preparation = _passes.get(Path(project).resolve())
    if preparation:
        with preparation.condition:
            preparation.condition.wait_for(lambda: preparation.finished or stale.keys() <= preparation.completed.keys())
    tracks = read_selected_tracks(project, stale.keys())
    for key, entry in stale.items():
        track = tracks.get(key)
        current = (track_record_is_current(track, entry["item"]) and
                   all(track.get(k) == entry["track"].get(k) for k in ("base_id", "edit_revision", "gain_db")))
        if current and _depth_change(track, settings):
            track = ensure_track_delivery(project, entry["item"], track, settings)
        if not current or not delivery_ready(track, settings):
            reason = (preparation.completed.get(key) or preparation.error) if preparation else ""
            raise ValueError(f"{entry['filename']} 的在轨版本未就绪：" + (reason or "音轨或输出规格已更换，请重新选择当前版本"))
        entry["track"] = track
