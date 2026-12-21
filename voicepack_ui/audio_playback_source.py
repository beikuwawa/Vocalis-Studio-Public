"""Resolve the current editing track to one audited audio identity.

Source selection never prepares audio or starts playback. Both the player and
waveform consume this descriptor; crop frames stay on the native track timeline.
"""
from voicepack_backend.ui_i18n import tr, localize_message
from pathlib import Path

from voicepack_backend.audio_tracks import track_record_is_current


def normalize_playback_mode(mode):
    return "prepared"


def _matches_track(record, track):
    if not record:
        return False
    clip_sha = track.get("export_sha256") or track.get("sha256", "")
    if track.get("track_id"):
        return (record.get("track_id") == track["track_id"] and
            record.get("edit_revision", 0) == track.get("edit_revision", 0) and
            (record.get("source_track_sha256") or record.get("current_clip_sha256") or record.get("export_sha256")) == clip_sha)
    return bool(track.get("preparation_id") and
        record.get("preparation_id") == track["preparation_id"] and
        (record.get("export_sha256") or record.get("sha256")) == clip_sha)


def delivery_record_is_current(record, track, settings):
    """Only delivery format preferences can change a delivery preview."""
    if not _matches_track(record, track):
        return False
    specification = record.get("delivery_specification") or record
    native = track.get("base_specification") or track
    rate = settings.get("sample_rate") or track.get("sample_rate") or native.get("sample_rate")
    return (specification.get("sample_rate") == rate and
        specification.get("channels") == settings.get("channels", 1))


def resolve_playback_source(mode, item, settings, prepared_record,
                            export_record=None, preview_record=None, *, show_publication_status=True):
    mode = normalize_playback_mode(mode)
    prepared = prepared_record or {}
    state = prepared.get("state") or prepared.get("ready_status") or "pending"
    descriptor = {"mode": mode, "path": None, "sha256": "", "role": "prepared",
        "preparation_id": prepared.get("preparation_id", ""), "state": state,
        "track_id": prepared.get("track_id", ""), "edit_revision": prepared.get("edit_revision", 0),
        "manual_adjustment": bool(prepared.get("manual_adjustment"))}
    messages = {"checking": tr('正在核对音轨记录…'), "preparing": tr('正在处理音轨…'), "pending": tr('音轨尚未就绪，请检查生成任务或手动确认'),
        "needs_manual": tr('音轨需手动确认 · GSV生成音频已保留'),
        "confirmation_required": tr('音轨需手动确认 · 尚未进入音轨'),
        "error": tr('音轨处理失败 · GSV生成音频已保留'),
        "outdated": tr('音轨与当前生成结果不匹配 · 请检查或重新生成')}
    if state != "ready":
        descriptor["message"] = messages.get(state, tr('音轨尚未就绪'))
        if state == 'error' and prepared.get('locked_track'):
            descriptor['message'] = tr('音轨文件核验失败 · 请检查文件或重新生成')
        if prepared.get("error"):
            descriptor["message"] += " · " + localize_message(str(prepared["error"]))
        return descriptor
    if not track_record_is_current(prepared, item):
        descriptor.update(state="outdated", message=tr('音轨结果待更新 · 当前生成结果已变化'))
        return descriptor

    selected, role = prepared, "prepared"
    # A previously published file is the current track only when it is the
    # exact latest preparation, including a newly confirmed manual effect.
    if mode == "prepared" and delivery_record_is_current(export_record, prepared, settings):
        selected, role = export_record, "export"

    descriptor.update(path=selected.get("audio_path"),
        sha256=selected.get("export_sha256") or selected.get("sha256", ""), role=role)
    if role == "export":
        descriptor["message"] = tr('当前音轨 · 已正式导出 · {value_1}', value_1=localize_message(selected.get('delivery_label', tr('生成后已处理，导出为裁剪结果'))))
    else:
        completed = ((prepared.get('source_item') or {}).get('metadata') or {}).get('completed_export')
        if show_publication_status:
            descriptor["message"] = tr('当前音轨 · 目录成品') if completed else tr('当前音轨 · 尚未导出')
        else:
            # Production's row badge owns the live formal status; this describes the player input.
            descriptor["message"] = tr('当前音轨')
        if prepared.get("edit_revision", 0):
            descriptor["message"] += tr(' · 当前裁剪结果，未再次调整响度')
    if prepared.get("manual_adjustment"):
        descriptor["message"] += tr(' · 入轨确认：{value_1}', value_1=localize_message(prepared.get('export_label', tr('手动调整'))))
    if role != "export" and mode == "prepared" and export_record:
        descriptor["message"] += tr(' · 旧导出版本待更新')
    if descriptor["path"] and not Path(descriptor["path"]).is_file():
        descriptor.update(path=None, state="missing")
        descriptor["message"] = (tr('已导出文件不存在 · 请检查文件或重新导出') if role == "export" else
            tr('音轨文件不存在 · 请检查音轨文件或重新生成'))
    return descriptor
