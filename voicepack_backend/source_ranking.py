"""Turns a read-only probe report into the selection file the downloaders read.

The two halves of docs/source_selection_design_v3.md were written by different sessions and never
met: ``source_probe`` produces rows of (candidate x channel) with timings, and ``source_selection``
consumes a hand- or UI-authored file keyed by candidate-set fingerprint. This module is the bridge,
and the bridge is where the declaration from section 5.1 becomes arithmetic.

What it does and does not decide:

* It ranks by measured throughput. A candidate nobody probed is kept at the end rather than dropped,
  because a declaration must change speed and never outcome (section 5.1's fallback rule).
* It never touches content. Whatever order it writes, the downloaders still publish only bytes whose
  SHA-256 / size / git-blob match, and a resumed download is safe because the .part receipts compare
  candidate sets (section 3.2).
* It is not consulted by the downloaders. A report becoming an order stays an explicit, confirmed
  action (risk R5): the UI writes the file, ``setup_install --use-probe`` reads it.

Throughput comes from a capped short stream (64 KiB by default), so differences inside
``RATE_TOLERANCE`` are noise: they keep the built-in order instead of chasing them (risk R4).
"""

import math
from datetime import datetime, timezone

from .source_selection import PREFIX_BOUNDARY, SCHEMA_VERSION, VALID_CHANNELS, set_fingerprint

# "Which one is faster" measured over a capped stream is not a 1 % question; below this gap the two
# candidates are treated as equal and the previously agreed order stands.
RATE_TOLERANCE = 0.20
DECLARATIONS = ("direct", "proxy", "both")


def _rate(row):
    seconds = row.get("seconds")
    size = row.get("bytes") or 0
    if not isinstance(seconds, (int, float)) or seconds <= 0 or size <= 0:
        return 0.0
    return float(size) / float(seconds)


def _matches(identity_entry, probe_url):
    """Is this probe URL the one built from this identity entry? Same rule the reader uses."""
    if identity_entry == probe_url:
        return True
    return (len(probe_url) > len(identity_entry) and probe_url.startswith(identity_entry)
            and probe_url[len(identity_entry)] in PREFIX_BOUNDARY)


def _close(first, second):
    if first <= 0 or second <= 0:
        return False
    return abs(first - second) / max(first, second) <= RATE_TOLERANCE


def _ordered_within_tolerance(entries):
    """Faster first, but a candidate already ahead of it stays ahead when the gap is noise.

    ``entries`` are (original_index, rate, payload). The pass is a bubble restricted to ties: sorting
    alone would flip near-equal candidates on every run and make the file unreadable as a decision.
    """
    ordered = sorted(entries, key=lambda item: (-item[1], item[0]))
    changed = True
    while changed:
        changed = False
        for index in range(len(ordered) - 1):
            first, second = ordered[index], ordered[index + 1]
            if second[0] < first[0] and _close(first[1], second[1]):
                ordered[index], ordered[index + 1] = second, first
                changed = True
    return [item[2] for item in ordered]


def _channels_of_report(report):
    limits = report.get("limits") or {}
    measured = [channel for channel in limits.get("channels") or () if channel in VALID_CHANNELS]
    return measured or list(VALID_CHANNELS)


def _entry_rows(record, identity, measured):
    """{identity entry: {channel: row}} for every channel the report actually probed.

    A channel absent from the report gets no row at all: that is "nobody asked", which the panel has
    to say differently from "asked and it did not answer".
    """
    table = {entry: {"index": position, "by_channel": {}, "rate": 0.0, "reachable": False}
             for position, entry in enumerate(identity)}
    for row in record.get("results", []):
        channel = row.get("channel")
        if channel not in measured:
            continue
        owner = next((entry for entry in identity if _matches(entry, row.get("url", ""))), None)
        if owner is None:
            continue
        table[owner]["by_channel"][channel] = dict(row, rate=_rate(row))
        if row.get("reachable"):
            table[owner]["reachable"] = True
            table[owner]["rate"] = max(table[owner]["rate"], _rate(row))
    return table


def _preferred_channel(state, declaration):
    """The channel this candidate would be carried on: the declared one when it answers, else fastest."""
    rows = state["by_channel"]
    reachable = {channel: row for channel, row in rows.items() if row.get("reachable")}
    if not reachable:
        return None
    if declaration in reachable:
        return declaration
    return max(reachable, key=lambda channel: reachable[channel]["rate"])


def _group(state, preferred, declaration):
    if preferred is None:
        # Nothing answered on any measured channel. Candidates never probed at all (a single-channel
        # declaration) also land here, and stay in the order — that is the fallback, not a deletion.
        return 2
    if declaration in VALID_CHANNELS and preferred != declaration:
        return 1
    return 0


def rank(report, declaration="both"):
    """Per candidate set: the order to try, the channel to carry each entry on, and one row per
    (source x channel).

    Returns (ranked, warnings), one entry per set in the report, in report order. A set whose
    fingerprint no longer matches its identity is warned about and skipped — writing an order under
    a hash nobody recognises would simply be ignored by the reader (section 6.1).
    """
    if declaration not in DECLARATIONS:
        raise ValueError("环境声明无效：%s（可用：%s）" % (declaration, ", ".join(DECLARATIONS)))
    measured = _channels_of_report(report)
    ranked, warnings = [], []
    for record in report.get("sets", []):
        identity = list(record.get("identity") or [])
        fingerprint = record.get("fingerprint")
        if not identity or fingerprint != set_fingerprint(identity):
            warnings.append("集合 %s 的 identity 与指纹不一致（报告过旧或被改过），本次不写出它的排序"
                            % record.get("set", "?"))
            continue
        table = _entry_rows(record, identity, measured)
        groups = {0: [], 1: [], 2: []}
        for entry, state in table.items():
            preferred = _preferred_channel(state, declaration)
            group = _group(state, preferred, declaration)
            rate = state["by_channel"][preferred]["rate"] if preferred else 0.0
            state["preferred"], state["group"] = preferred, group
            groups[group].append((state["index"], rate, entry))
        order = []
        for group in (0, 1, 2):
            order.extend(_ordered_within_tolerance(groups[group]))
        for rank_position, entry in enumerate(order):
            table[entry]["rank"] = rank_position
        channels = {entry: table[entry]["preferred"] for entry in order
                    if table[entry]["preferred"] in VALID_CHANNELS}
        rows = []
        for entry in order:
            # One row per (source x channel), including the channels this report never asked about:
            # "not probed" and "probed and did not answer" are different statements, and the panel
            # has to show the difference or a single-channel probe looks like a dead source.
            for channel in VALID_CHANNELS:
                row = table[entry]["by_channel"].get(channel) if channel in measured else None
                rows.append({"identity": entry, "channel": channel, "rank": table[entry]["rank"],
                             "probed": row is not None,
                             "reachable": bool(row and row.get("reachable")),
                             "rate": (row or {}).get("rate", 0.0),
                             "bytes": (row or {}).get("bytes", 0),
                             "seconds": (row or {}).get("seconds"),
                             "status": (row or {}).get("status"),
                             "error": (row or {}).get("error"),
                             "url": (row or {}).get("url", entry),
                             "preferred": channel == table[entry]["preferred"]})
        ranked.append({"set": record.get("set", ""), "kind": record.get("kind", "file"),
                       "file": record.get("file"), "sites": record.get("sites", ""),
                       "fingerprint": fingerprint, "identity": identity, "order": order,
                       "channels": channels, "measured_channels": measured,
                       "untested_channels": [value for value in VALID_CHANNELS
                                             if value not in measured],
                       "rows": rows})
    return ranked, warnings


def selection_document(sets, now=None):
    """The section 6.1 document for these sets, dropping anything the reader could not honour.

    ``sets`` is the output of rank(), or the same shape after a person moved rows around in the
    interface. Every entry is validated against its identity list before it is written: the reader
    discards a mismatched permutation silently, which would look like the file had no effect.
    """
    warned = []
    selections = {}
    for record in sets:
        identity = list(record.get("identity") or [])
        fingerprint = record.get("fingerprint") or ""
        if fingerprint != set_fingerprint(identity):
            warned.append("指纹与候选集合不符，未写出：%s" % str(record.get("set", identity[:1])))
            continue
        order = list(record.get("order") or identity)
        if sorted(order) != sorted(identity) or len(set(order)) != len(order):
            warned.append("集合 %s 的 order 不是 identity 的排列，未写出该条目" % record.get("set", ""))
            continue
        entry_channels = {}
        for url, channel in (record.get("channels") or {}).items():
            if channel not in VALID_CHANNELS:
                warned.append("集合 %s 的通道值 %r 无效，忽略该项" % (record.get("set", ""), channel))
                continue
            if url not in order:
                warned.append("集合 %s 的通道键 %s 不在候选里，忽略该映射" % (record.get("set", ""), url))
                continue
            entry_channels[url] = channel
        if order == identity and not entry_channels:
            continue  # Nothing this file would change; keep it short enough to review by eye.
        selections[fingerprint] = {"order": order, "channels": entry_channels}
    document = {"schema_version": SCHEMA_VERSION,
                "created_at": (now or datetime.now(timezone.utc)).isoformat(),
                "selections": selections}
    # No extra top-level key: section 6.1 lists exactly three, and the reader warns about anything
    # else. A writer that adds a "provenance" field produces a file the downloader then complains
    # about on every run — the round-trip test in tests/test_source_ranking.py holds that line.
    return document, warned


def rate_note(rate):
    """Human-readable throughput for the panel; 0 means "nothing measurable was read"."""
    if not rate or math.isnan(rate) or math.isinf(rate):
        return "—"
    if rate >= 1024 ** 2:
        return "%.1f MB/s" % (rate / 1024 ** 2)
    return "%.0f KB/s" % (rate / 1024)
