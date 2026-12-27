"""Project the current production track against an exact, stable directory observation."""

from datetime import datetime
from pathlib import Path


def production_status_scope(context):
    return (context.get("category") == "air" or context.get("config", {}).get("workflow") == "tools"
            or bool(context.get("directory_preview_only")))


def _formal_added_after_legacy_track(item, track, observed):
    # An explicit draft or edit is already a newer local version. Older
    # projects can lack that boundary and an external copy can preserve mtime.
    if track.get("edit_revision") or (item.get("metadata") or {}).get("draft_all_boundary"):
        return False
    saved_at = track.get("sealed_at") or track.get("created_at") or item.get("created_at")
    fingerprint = observed.get("fingerprint", ())
    if not saved_at or len(fingerprint) != 5:
        return False
    try:
        local_time = datetime.fromisoformat(saved_at)
        return (local_time.tzinfo is not None
                and max(fingerprint[-2:]) / 1_000_000_000 > local_time.timestamp())
    except (TypeError, ValueError, OverflowError):
        return False


def production_audio_status(item, track, receipt, observed, *, tools=False, verify_receipt=False):
    item = item or {}
    local = bool(track and Path(track["audio_path"]).is_file())
    gain = (track or {}).get("gain_db", 0)
    receipt_gain = ((receipt or {}).get("delivery_specification") or {}).get("gain_db", 0)
    unedited_adoption = bool((item.get("metadata") or {}).get("completed_export")
                             and not (track or {}).get("edit_revision"))
    delivered = bool(local and observed and receipt and receipt.get("status") == "succeeded"
        and receipt.get("preview") is False and receipt.get("kind") == "audio_track_export"
        and receipt.get("audio_id") == item.get("audio_id")
        and receipt.get("base_id") == track.get("base_id")
        and receipt.get("current_clip_sha256") == track.get("export_sha256")
        and receipt_gain == gain
        and Path(receipt.get("audio_path") or "") == Path(observed["path"]))
    # A current publication or later formal placement becomes the directory
    # preview; keep the actual local track for fallback if the file is removed.
    if delivered and (tools or verify_receipt):
        stamp = receipt.get("published_fingerprint")
        if not stamp or tuple(stamp) != tuple(observed["fingerprint"]):
            # A legacy receipt or new filesystem identity needs a content check.
            # This runs in the status worker and reuses the per-file digest cache.
            from voicepack_backend.audio_io import file_hash
            try:
                delivered = file_hash(observed["path"]) == receipt.get("export_sha256")
            except (OSError, ValueError):
                delivered = False
    if tools and local and unedited_adoption and observed and not gain and not delivered:
        # A legacy tool project can have explicitly adopted this exact formal WAV.
        proof = item["metadata"]["completed_export"]
        delivered = (proof.get("path") == observed["path"]
                     and tuple(proof.get("fingerprint", ())) == tuple(observed["fingerprint"])
                     and proof.get("source_sha256") == track.get("export_sha256"))
    directory = bool(observed and (not local or delivered or
        (not tools and gain == receipt_gain == 0 and (not verify_receipt or not receipt)
         and (unedited_adoption or _formal_added_after_legacy_track(item, track, observed)))))
    return ({
        "audio_status": "exported" if directory else "not_exported" if local else "not_generated",
        "has_previous_formal": bool(observed and not directory),
    }, directory and not (tools and local), delivered)


def directory_observation(observed):
    result = {"path": observed["path"], "fingerprint": list(observed["fingerprint"])}
    if observed.get("notification"):
        result["notification"] = observed["notification"]
    return result


def production_audio_states(project, context, item_ids, observations, cancelled):
    from voicepack_backend.air_voicepack import air_audio_item, load_air_store
    from voicepack_backend.audio_export import item_export_key, read_export_records
    from voicepack_backend.audio_tracks import read_selected_tracks, track_record_is_current
    from voicepack_backend.land_display_groups import display_category
    from voicepack_backend.land_voicepack import land_audio_item, load_land_store_raw

    if context["category"] == "air":
        store = load_air_store(project, language=context["language"], slot_ids=item_ids)
        rows = store["languages"][context["language"]]["items"]
        audio_item = air_audio_item
    else:
        store = load_land_store_raw(project, slot_keys=item_ids)
        rows = store["items"]
        audio_item = land_audio_item
    if store["project_id"] != context["project_id"]:
        raise ValueError("成品状态与当前项目不一致")
    tracks, receipts = {}, {}
    current_ids = {key for key in item_ids if rows.get(key, {}).get("current_audio")}
    if current_ids:
        identities = {key: item_export_key(audio_item(rows[key])) for key in current_ids}
        tracks = read_selected_tracks(project, list(identities.values()))
        published = [identities[key] for key in current_ids.intersection(observations)]
        if published:
            receipts = read_export_records(project, record_keys=published)["records"]
    states = {}
    for key in item_ids:
        if cancelled.is_set():
            raise InterruptedError("成品状态读取已取消")
        if key not in rows:
            continue
        item = audio_item(rows[key])
        track = receipt = None
        if item:
            identity = item_export_key(item)
            candidate = tracks.get(identity)
            if track_record_is_current(candidate, item):
                track = candidate
                receipt = receipts.get(identity)
        observed = observations.get(key)
        state, directory, delivered = production_audio_status(item, track, receipt, observed,
            tools=context.get("config", {}).get("workflow") == "tools", verify_receipt=True)
        # These identities come from the same track/publication decision as the badge.
        # Only the visible range will request peaks for the selected source.
        source = {}
        if directory:
            source = directory_observation(observed)
            if delivered:
                source["published_sha256"] = receipt.get("export_sha256") or ""
        elif track and state["audio_status"] != "not_generated":
            source = {"path": track["audio_path"], "base_id": track["base_id"],
                      "edit_revision": track["edit_revision"], "sha256": track["export_sha256"]}
        state["wave_source"] = source
        state["audio_id"] = (item or {}).get("audio_id", "")
        state["gain_db"] = (track or {}).get("gain_db", 0)
        state["bound_track"] = [track["base_id"], track["edit_revision"]] if track else ["", 0]
        state["display_category"] = (str(rows[key].get("group_id") or "")
                                     if context["category"] == "air" else display_category(rows[key]))
        states[key] = state
    return states
