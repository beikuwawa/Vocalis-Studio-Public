"""The reader for the human-authored download-source selection file.

docs/source_selection_design_v3.md section 6.1 fixes the file contract; this module is the only
reader and is a leaf on purpose: it imports nothing from this project, so the candidate lists it
re-orders can import it without a cycle. ``source_probe`` takes its set fingerprint from here
rather than keeping a second implementation, because two definitions of an identity drift.

Nothing here downloads, writes, or decides. It turns one JSON file into two questions — try these
sources in what order, and carry this one over which channel — and both only ever change speed
and reachability: the SHA-256, size and git-blob checks in the downloaders stay the sole judge of
which bytes may be published. A changed order also no longer breaks a resume, because the .part
receipts compare candidate SETS (``deployment._same_pinned_resource``,
``v5_deployment._same_release``).

Every rule in that contract ends in "ignore and warn", never in an exception: a stale or
hand-mangled selection file must not be able to fail an install. Activation is explicit —
``setup_install --use-probe`` and, later, the GUI — and with nothing activated
``reorder()`` returns its input and ``active_opener()`` returns None, which is the existing
behaviour unchanged.
"""

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import ProxyHandler, build_opener, urlopen

SCHEMA_VERSION = 1
MAX_AGE_DAYS = 7
# ``pac`` is the discovery-based channel (proxy_channels finds an AutoConfigURL). Accepting it
# here is backward compatible: a v1 file that names it reads fine on this build, and a file with
# pac read by an older build only ever warned-and-ignored the entry — nothing to migrate.
VALID_CHANNELS = ("direct", "proxy", "pac")
# An identity entry is a base URL for the hf families and for nltk, so a request URL is allowed to
# sit under it only at these characters; that keeps a stray "https://host" key from hijacking hosts.
PREFIX_BOUNDARY = "/.?#"


def set_fingerprint(urls):
    """Set identity: the same sources in any order produce the same fingerprint."""
    return hashlib.sha256("\n".join(sorted(urls)).encode("utf-8")).hexdigest()


def _stderr_warn(text):
    print("下载源选择：%s" % text, file=sys.stderr)


class _Warner:
    """The contract's only feedback channel; the same reason must not repeat per file downloaded."""

    def __init__(self, sink=None):
        self.sink = sink if callable(sink) else _stderr_warn
        self.seen = set()

    def __call__(self, text):
        if text not in self.seen:
            self.seen.add(text)
            self.sink(text)


class Selection:
    """A validated selection: keyed by fingerprint, with one flat URL-to-channel map on top."""

    def __init__(self, entries=None, warned=None):
        self.entries = entries or {}
        self.warnings = warned or _Warner()
        self.channels = self._flat_channels()

    def _short(self, fingerprint):
        return fingerprint[:12]

    def _flat_channels(self):
        """Merge per-entry channel maps; a URL asked for two channels by one file is ambiguous."""
        claimed, flat = {}, {}
        for fingerprint, entry in self.entries.items():
            for url, channel in entry.get("channels", {}).items():
                if claimed.get(url, channel) != channel:
                    self.warnings("同一来源 %s 在不同条目里被要求走不同通道，含糊不采用" % url)
                    claimed[url] = None
                    continue
                claimed.setdefault(url, channel)
                flat[url] = channel
        return {url: channel for url, channel in flat.items() if claimed.get(url)}

    def order_for(self, identity):
        """The selection's order when this identity set is covered by it, else its input."""
        urls = list(identity)
        entry = self.entries.get(set_fingerprint(urls))
        if entry is None or "order" not in entry:
            return urls
        if sorted(entry["order"]) != sorted(urls):
            self.warnings("指纹 %s 的 order 与当前候选集合不是同一多重集合（多/少/换了源），"
                          "按不命中处理，走内置顺序" % self._short(set_fingerprint(urls)))
            return urls
        return list(entry["order"])

    def channel_for(self, url):
        """Exact candidate match first, then the longest identity base that the URL sits under."""
        if not self.channels:
            return None
        if url in self.channels:
            return self.channels[url]
        best = None
        for key, channel in self.channels.items():
            if len(url) > len(key) and url.startswith(key) and url[len(key)] in PREFIX_BOUNDARY:
                if best is None or len(key) > best[0]:
                    best = (len(key), channel)
        return best[1] if best else None

    def unmatched(self, known):
        """Fingerprints this file names that no current candidate set carries (a stale or typo'd key)."""
        known = set(known)
        return sorted(key for key in self.entries if key not in known)


def _created_age_days(value, now):
    """Days between created_at and now, or (None, reason) when freshness cannot be judged."""
    if not isinstance(value, str) or not value.strip():
        return None, "created_at 缺失或不是字符串"
    try:
        created = datetime.fromisoformat(value)
    except ValueError:
        return None, "created_at 无法按 ISO-8601 解析：%s" % value
    if created.tzinfo is None:
        return None, "created_at 没有时区偏移，无法判断新鲜度：%s" % value
    return (now - created.astimezone(timezone.utc)).total_seconds() / 86400.0, None


def _clean_channels(entry, fingerprint, raw, warned):
    if not isinstance(raw, dict):
        warned("指纹 %s 的 channels 不是对象，本条目不采用通道" % fingerprint)
        return {}
    short = fingerprint[:12]
    channels = {url: channel for url, channel in raw.items()
                if isinstance(url, str) and channel in VALID_CHANNELS}
    for url, channel in raw.items():
        if url in channels:
            continue
        warned("指纹 %s 的 channels 项 %s=%r 不是 direct|proxy|pac，仅忽略该项" % (short, url, channel))
    if "order" in entry:
        for url in [url for url in channels if url not in set(entry["order"])]:
            warned("指纹 %s 的 channels 键 %s 不在本集合候选里，忽略该映射" % (short, url))
            channels.pop(url)
    return channels


def _clean_entry(fingerprint, raw, warned):
    short = fingerprint[:12]
    if not isinstance(raw, dict):
        warned("指纹 %s 的条目不是对象，已丢弃" % short)
        return {}
    entry = {}
    order = raw.get("order")
    if order is None:
        pass  # A channels-only entry is legal: pin the transport, keep the built-in order.
    elif (not isinstance(order, list) or not order
          or any(not isinstance(url, str) or not url for url in order)
          or len(set(order)) != len(order)):
        warned("指纹 %s 的 order 必须是非空、互不相同的 URL 列表，本次不改序" % short)
    else:
        entry["order"] = list(order)
    if "channels" in raw:
        channels = _clean_channels(entry, short, raw["channels"], warned)
        if channels:
            entry["channels"] = channels
    for key in sorted(set(raw) - {"order", "channels"}):
        warned("指纹 %s 条目内的未知键 %s 已忽略" % (short, key))
    return entry


def _clean_selections(raw, warned):
    if not isinstance(raw, dict):
        warned("selections 缺失或不是对象，本批按内置顺序下载")
        return {}
    entries = {}
    for fingerprint, item in raw.items():
        if not isinstance(fingerprint, str):
            warned("指纹 %r 不是字符串，该条目已丢弃" % fingerprint)
            continue
        entry = _clean_entry(fingerprint, item, warned)
        if entry:
            entries[fingerprint] = entry
    return entries


def load(path, *, now=None, warn=None):
    """Read the selection file. Never raises: an absent, stale or hand-mangled file means default order."""
    warned = _Warner(warn)
    now = now or datetime.now(timezone.utc)
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        warned("没有选择文件 %s，本批按内置顺序下载；要先选源就跑一次探测" % path)
        return Selection(warned=warned)
    except (OSError, ValueError) as exc:
        warned("选择文件读不了或不是合法 JSON（%s），本批按内置顺序下载" % exc)
        return Selection(warned=warned)
    if not isinstance(raw, dict):
        warned("顶层不是 JSON 对象，整个文件忽略")
        return Selection(warned=warned)
    if raw.get("schema_version") != SCHEMA_VERSION:
        warned("schema_version=%r 不被本版本理解，整个文件忽略；请重新探测后再生成"
               % raw.get("schema_version"))
        return Selection(warned=warned)
    age, reason = _created_age_days(raw.get("created_at"), now)
    if reason:
        warned("%s，新鲜度无法判断，整个文件忽略；请重新探测后再生成" % reason)
        return Selection(warned=warned)
    if age > MAX_AGE_DAYS or age < 0:
        detail = ("created_at 距今 %.1f 天，超过 %d 天" % (age, MAX_AGE_DAYS) if age > MAX_AGE_DAYS
                  else "created_at 晚于当前时刻 %.1f 天" % -age)
        warned("%s，整个文件忽略；请重新探测后再生成" % detail)
        return Selection(warned=warned)
    for key in sorted(set(raw) - {"schema_version", "created_at", "selections"}):
        warned("顶层未知键 %s 已忽略" % key)
    return Selection(_clean_selections(raw.get("selections"), warned), warned)


_ACTIVE = None
_DIRECT_OPENER = None


def activate(selection):
    """Install the process-wide selection; only an explicit caller (--use-probe, later the GUI) does."""
    global _ACTIVE
    _ACTIVE = selection


def deactivate():
    activate(None)


def active():
    return _ACTIVE


def reorder(identity):
    """Candidate order for one set, or the input unchanged when nothing is active."""
    return _ACTIVE.order_for(identity) if _ACTIVE is not None else list(identity)


def channel_for(url):
    return _ACTIVE.channel_for(url) if _ACTIVE is not None else None


def _direct_opener():
    global _DIRECT_OPENER
    if _DIRECT_OPENER is None:
        # Process-local by construction: ProxyHandler({}) simply opts this opener out of the
        # system proxies. Nothing here reads or writes the system, user or registry configuration.
        _DIRECT_OPENER = build_opener(ProxyHandler({}))
    return _DIRECT_OPENER


def active_opener():
    """An ``open_url(request, timeout)`` callable, or None to keep urllib's own choice.

    Returning None matters: the downloaders do ``open_url or urllib.request.urlopen``, so with no
    channel named anywhere in the file the transport call stays exactly the one it is today.
    """
    if _ACTIVE is None or not _ACTIVE.channels:
        return None
    selection = _ACTIVE

    def open_url(request, timeout=None):
        target = getattr(request, "full_url", "") or str(request)
        # 纵深防御：本模块调度的候选源全部是钉值的 https 地址（tests/test_pinned_identities
        # 钉住全仓下载模块无 http:// 字面量）；非 https 的调度请求一律拒绝。
        if not str(target).startswith("https://"):
            raise ValueError("下载候选仅允许 https：" + str(target))
        channel = selection.channel_for(str(target))
        if channel == "direct":
            return _direct_opener().open(request, timeout=timeout)
        if channel == "pac":
            # proxy_channels 与本模块同为只依赖标准库的叶子（无环）；函数内导入把这件事放在
            # 用它的地方。发现失败（没配 PAC / 取回失败）按「未选择通道」处理，回退 urllib
            # 默认传输——下载路径上不允许 PAC 缺席把一次下载砸掉。
            from . import proxy_channels
            pac_open = proxy_channels.discover()
            if pac_open is not None:
                return pac_open(request, timeout=timeout)
        return urlopen(request, timeout=timeout)

    return open_url
