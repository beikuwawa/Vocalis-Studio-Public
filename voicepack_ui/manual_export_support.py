"""Shared entry to the existing export coordinator, without a second backend."""
import copy
from functools import partial

from shiboken6 import isValid
from PySide6.QtCore import Qt

from voicepack_backend.audio_export import read_manual_failures
from voicepack_ui.controls import information_box, warning_box


def _tracked_dialog(page):
    """Return the still-alive remedy window; drop a retired wrapper."""
    dialog = getattr(page, "_manual_export_dialog", None)
    if dialog is None:
        return None
    if not isValid(dialog):
        page._manual_export_dialog = None
        return None
    return dialog


def _released(page, dialog, *_):
    # The dialog retires itself on close; keep the page from holding a dead
    # wrapper or the heavy failure table alive.
    if getattr(page, "_manual_export_dialog", None) is dialog:
        page._manual_export_dialog = None


def open_manual_remedies(page, *, coordinator, settings_panel, exported, failures=None, purpose="export"):
    if not page.project or page._closed:
        return
    previous = _tracked_dialog(page)
    if previous is not None and previous.isVisible():
        previous.raise_()
        previous.activateWindow()
        return
    try:
        entries = copy.deepcopy(failures) if failures is not None else read_manual_failures(page.project)
        entries = [entry for entry in entries if entry.get("remediable") and entry.get("failure_id")
            and entry.get("project_id") == page.project_id and entry.get("status") == "pending"]
        # Repeated auto retries can record the same failed revision. Keep all
        # diagnostics on disk but present that revision once in the remedy UI.
        from voicepack_backend.audio_export import item_export_key
        from voicepack_backend.audio_processing import settings_hash
        unique = {}
        for entry in entries:
            item = entry["item"]
            key = (item_export_key(item, entry.get("speaker_id", ""), entry.get("task_id", "")),
                item.get("sha256"), item.get("audio_id"), item.get("text_revision"), settings_hash(entry["settings"]))
            if key not in unique or entry.get("created_at", "") >= unique[key].get("created_at", ""):
                unique[key] = entry
        entries = list(unique.values())
        if not entries:
            information_box(page, "手动调整", "暂无可手动调整的响度失败。静音、损坏和路径问题请按原错误处理。")
            return
        # Routing is refreshed only for a newly opened remedy. Once its task is
        # submitted the destination and all settings remain frozen as before.
        from voicepack_backend.export_settings import export_directory
        settings = settings_panel.values()
        for entry in entries:
            item = entry["item"]
            entry["destination"] = str(page.project / 'audio_processing/cache') if purpose == 'prepare' else str(export_directory(page.project, page.config, settings,
                language=item.get("language") or page.config.get("language", "zh"),
                task_id=entry["task_id"], air=bool(item.get("trigger_id"))))
        from .manual_export_dialog import ManualExportDialog
        dialog = ManualExportDialog(page, project_path=page.project, project_id=page.project_id,
            failures=entries, coordinator=coordinator, settings_provider=settings_panel.values, purpose=purpose)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dialog.finished.connect(partial(_released, page, dialog))
        page._manual_export_dialog = dialog
        dialog.exported.connect(exported)
        dialog.open()
    except (ValueError, OSError, TypeError) as error:
        warning_box(page, "无法打开手动调整", str(error), "再点一次「手动调整失败项…」。")


def close_manual_remedies(page):
    dialog = _tracked_dialog(page)
    if dialog is None:
        return
    page._manual_export_dialog = None
    dialog.close()
