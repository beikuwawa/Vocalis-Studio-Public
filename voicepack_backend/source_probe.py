"""Read-only reachability probe for the pinned download candidates.

The installer's candidate lists are hand-ordered, and a hand order is wrong on some networks:
huggingface.co measured 0.66 MB/s through the system proxy against 6.65 MB/s direct for
hf-mirror.com, and both original NLTK candidates answered in neither channel. This module asks
every candidate, over both the direct and the system-proxy channel, whether it can serve the
pinned bytes it claims, and writes that down.

It is read-only by construction: no component directory is written, no ``.part`` or receipt is
touched, nothing is installed, and the report is never read back by the download code. Turning
the report into an order is a separate, explicitly confirmed step
(docs/source_selection_design_v3.md sections 6 and 7).

Run: ``.venv\\Scripts\\python.exe -B -m voicepack_backend.source_probe``
"""
import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "voicepack_backend"

from . import deploy_ffmpeg, deployment, proxy_channels, setup_assets, setup_install, storage, v5_deployment, v5_language_deployment
from .source_selection import set_fingerprint

SOCKET_TIMEOUT = 5.0
# Per-recv timeouts cannot stop a peer that keeps dribbling headers/body bytes.
# Production urllib transports therefore run in a supervised, killable child; its
# absolute budget includes process start, connect, headers and body, not just recv.
ITEM_DEADLINE = 8.0
BYTE_CAP = 65536
# Both by default, because "which channel is faster" is the question this module answers. The
# user-facing environment declaration (docs/source_selection_design_v3.md section 5.1) narrows this
# to one channel, and a source left untested then keeps its place at the end of the order rather
# than being dropped: a declaration must change speed, never outcome. ``pac`` rides on top of any
# declaration — it is discovery-based (proxy_channels reads AutoConfigURL) and probe_all drops it
# quietly when the machine has none, so it never appears in a declaration.
CHANNELS = ("direct", "proxy", "pac")
# The three answers the installer UI offers for "how does this machine reach the internet"
# (docs/source_selection_design_v3.md section 5.1). Stored verbatim in every report: the same
# candidate measured with the system proxy on and off produced numbers that are not comparable,
# and a report without this field cannot tell the two apart afterwards.
DECLARATIONS = ("direct", "proxy", "both")
HEADERS = {"User-Agent": "Voicewt-SourceProbe/1", "Accept-Encoding": "identity"}
CONTENT_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)")
REPORT_SCHEMA = 1


def _hf_bases(repo, revision):
    """The candidate pair of one (repo, revision) family: the production constructor itself.

    hf_urls() appends the relative path per file, so a probe result applies to the family rather
    than to one URL. Reusing deployment.hf_bases means the fingerprint the probe publishes is
    computed over the very list hf_urls() re-orders — no literal here can drift away from it.
    """
    return deployment.hf_bases(repo, revision)


def _sizes(entries):
    """{relative path: size} for any of the pinned identity mappings in the deployment code."""
    return {name: (identity["size"] if isinstance(identity, dict) else identity[0])
            for name, identity in entries.items()}


def candidate_sets():
    """Every multi-candidate set, built from the constants the installer itself uses.

    ``identity`` is what the fingerprint (and the selection file) keys on; ``probe_urls``
    requests the biggest file in the set, because CDN behaviour on a 766 MB tensor is not its
    behaviour on a 2 KB config file. ``sites`` names the constructor of each set rather than a
    line number — line numbers drift the moment the downloaders are touched, which is exactly what
    stage 3 does to them.
    """
    sets = [{
        "set": "legacy", "kind": "file", "identity": list(setup_install.LEGACY_URLS),
        "probe_urls": list(setup_install.LEGACY_URLS),
        "file": setup_install.LEGACY_URLS[0].rsplit("/", 1)[1],
        "registered_size": setup_install.LEGACY_SIZE, "sites": "setup_install.py LEGACY_URLS",
    }]
    # One (repo, revision) pair is one candidate set: setup_assets.ensure_shared_assets() and
    # v5_deployment.models() pass the same pair, so those two call sites merge into one family
    # under one fingerprint.
    v5_models = {"gsv-v5-pretrained/" + name: size for name, size in _sizes(v5_deployment.MODEL_FILES).items()}
    families = [
        ("hf-whisper", deployment.HF_REPO, deployment.HF_REVISION,
         _sizes(deployment.WHISPER_FILES), "deployment.py publish_whisper"),
        ("hf-gsv-models", setup_assets.MODEL_REPO, setup_assets.MODEL_REVISION,
         dict(_sizes(setup_assets.MODEL_FILES), **v5_models),
         "setup_assets.py ensure_shared_assets + v5_deployment.py models"),
        ("hf-resources", setup_assets.RESOURCE_REPO, setup_assets.RESOURCE_REVISION,
         {entry["name"]: entry["size"] for entry in setup_assets.ARCHIVES.values()},
         "setup_assets.py ensure_shared_assets"),
        ("hf-wheels", v5_deployment.WHEEL_REPOSITORY, v5_deployment.WHEEL_REVISION,
         {identity["relative"]: identity["size"] for identity in v5_deployment.URL_WHEELS.values()},
         "v5_deployment.py stage_url_wheels"),
    ]
    for label, repo, revision, sizes, sites in families:
        relative = max(sizes, key=lambda path: sizes[path])
        bases = _hf_bases(repo, revision)
        sets.append({"set": label, "kind": "file", "identity": bases,
                     "probe_urls": [prefix + "/" + relative for prefix in bases],
                     "file": relative, "registered_size": sizes[relative], "sites": sites})
    nltk = v5_language_deployment.CANDIDATES
    sets.append({"set": "nltk", "kind": "file", "identity": list(nltk),
                 "probe_urls": [url + ".zip" for url in nltk],
                 "file": v5_language_deployment.RESOURCE + ".zip",
                 "registered_size": v5_language_deployment.ARCHIVE_SIZE,
                 "sites": "v5_language_deployment.py deploy_language_resources"})
    ffmpeg = list(deploy_ffmpeg.ARCHIVE_URLS)
    sets.append({"set": "ffmpeg", "kind": "file", "identity": ffmpeg, "probe_urls": ffmpeg,
                 "file": ffmpeg[0].rsplit("/", 1)[1], "registered_size": None,
                 "sites": "deploy_ffmpeg.py download_archive"})
    return sets


def single_sources():
    """Fixed-URL downloads with no candidate list: reachability only, ranking impossible.

    The codeload, get-pip and api.github.com addresses are inline literals in the deployment code
    (each entry names the function holding it); the 7-Zip base is derived from the release-tag
    constant so it cannot drift.
    """
    seven_base = setup_assets.SEVEN_ZIP_RELEASE.replace("/releases/tag/", "/releases/download/") + "/"
    entries = [{"kind": "single_file", "file": "GPT-SoVITS source zip",
                "url": "https://codeload.github.com/RVC-Boss/GPT-SoVITS/zip/" + v5_deployment.COMMIT,
                "sites": "v5_deployment.py source"},
               {"kind": "single_file", "file": Path(setup_install.V5_PYTHON_URL).name,
                "url": setup_install.V5_PYTHON_URL, "registered_size": setup_install.V5_PYTHON_SIZE,
                "sites": "setup_install.py V5_PYTHON_URL + v5_deployment.py runtime"}]
    for name in sorted(setup_assets.SEVEN_ZIP_FILES):
        entries.append({"kind": "single_file", "file": name, "url": seven_base + name,
                        "registered_size": setup_assets.SEVEN_ZIP_FILES[name][0],
                        "sites": "setup_assets.py ensure_extractor"})
    entries.append({"kind": "single_file", "file": "get-pip.py",
                    "url": "https://bootstrap.pypa.io/get-pip.py", "sites": "v5_deployment.py runtime"})
    entries.append({"kind": "json_api", "file": "source tree listing",
                    "url": "https://api.github.com/repos/RVC-Boss/GPT-SoVITS/git/trees/%s?recursive=1"
                           % v5_deployment.COMMIT, "sites": "v5_deployment.py source"})
    for entry in entries:
        entry.update({"set": "single", "identity": [entry["url"]],
                      "registered_size": entry.get("registered_size")})
    return entries


def probe_plan(*, ffmpeg_only=False):
    sets = candidate_sets()
    if ffmpeg_only:
        return [entry for entry in sets if entry["set"] == "ffmpeg"]
    return sets + single_sources()


def plan_items(channels=CHANNELS, *, ffmpeg_only=False):
    """How many (source x channel) rows the plan will run; the report must contain exactly these."""
    return sum(len(entry.get("probe_urls") or [entry["url"]]) * len(channels)
               for entry in probe_plan(ffmpeg_only=ffmpeg_only))


def channel_openers():
    """Direct / system-proxy / PAC callables sharing one signature.

    ProxyHandler fixes its proxy table when an opener is built and proxy_open() consults the
    module-level proxy_bypass(), so per-host policy cannot live inside a single opener; the choice
    is made per request, exactly as v5_language_deployment.open_source does. Neither opener changes
    the system, user or registry proxy configuration — both are process-local. ``pac`` joins only
    when proxy_channels actually finds an AutoConfigURL (read-only, in-process); its absence means
    "this machine has no PAC", which probe_all treats as the channel quietly not existing.
    """
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    openers = {"direct": direct.open, "proxy": urllib.request.urlopen}
    pac = proxy_channels.discover()
    if pac is not None:
        openers["pac"] = pac
    return openers


def _transport_spec(open_url):
    """Describe only standard urllib transports; never pickle an opener or closure.

    The installer creates exactly these openers. Custom injected callables keep the
    in-process test interface, and are not claimed to be forcibly interruptible.
    """
    if (open_url is urllib.request.urlopen
            and getattr(open_url, "__module__", "") == "urllib.request"):
        return {"kind": "system"}
    owner = getattr(open_url, "__self__", None)
    if (not isinstance(owner, urllib.request.OpenerDirector)
            or getattr(open_url, "__name__", "") != "open"
            or any(type(handler).__module__ != "urllib.request" for handler in owner.handlers)):
        return None
    proxies = {}
    for handler in owner.handlers:
        if isinstance(handler, urllib.request.ProxyHandler):
            proxies.update(handler.proxies)
    # No ProxyHandler means explicitly direct. A discovered PAC opener carries its
    # resolved endpoint here; the child does not guess or re-evaluate PAC policy.
    return {"kind": "explicit", "proxies": proxies}


def _open_transport(spec):
    if spec["kind"] == "system":
        return urllib.request.urlopen
    if spec["kind"] == "explicit" and isinstance(spec.get("proxies"), dict):
        return urllib.request.build_opener(urllib.request.ProxyHandler(spec["proxies"])).open
    raise ValueError("invalid probe transport")


def _probe_supervised(spec, url, kind, registered_size, cap, socket_timeout, deadline):
    """One short-lived standard-library transport; no background thread survives a timeout.

    stdin is a start gate: WindowsJob assignment precedes any network access. A
    parent cancellation/crash closes that job, and all exit paths reap the child.
    This is only a read-only source probe, not an installer/model task backend.
    """
    started = time.monotonic()
    row = {"reachable": False, "answered": False, "status": None, "range_ok": False,
           "bytes": 0, "seconds": None, "error": None,
           "deadline_scope": "process/connect/headers/body"}
    process, job = None, None
    try:
        if deadline <= 0 or socket_timeout <= 0 or cap < 1:
            raise ValueError("probe deadline/socket timeout/byte cap must be positive")
        if os.name == "nt":
            from voicepack_backend.win_job import WindowsJob
            job = WindowsJob()
        command = [sys.executable, "-B", str(Path(__file__).resolve()), "--_probe-one"]
        process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
            env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1"),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        row["probe_pid"] = process.pid
        if job is not None:
            job.assign(process.pid)
        remaining = deadline - (time.monotonic() - started)
        if remaining <= 0:
            raise subprocess.TimeoutExpired(command, deadline)
        request = {"transport": spec, "url": url, "kind": kind,
                   "registered_size": registered_size, "cap": cap,
                   "socket_timeout": min(socket_timeout, remaining), "deadline": remaining}
        output, error = process.communicate(json.dumps(request), timeout=remaining)
        if process.returncode:
            raise ValueError("probe child exited %s: %s" % (process.returncode, error[-1000:]))
        result = json.loads(output)
        if not isinstance(result, dict):
            raise ValueError("probe child returned invalid result")
        row.update(result)
        row["deadline_scope"] = "process/connect/headers/body"
    except subprocess.TimeoutExpired:
        row["error"] = "deadline %ss exceeded (connect/headers/body)" % deadline
    except (OSError, ValueError) as exc:
        row["error"] = str(exc)
    finally:
        if job is not None:
            job.close()
        if process is not None:
            if process.poll() is None:
                process.kill()
            # The transport child never creates descendants. Always wait and close
            # its pipes, including when the parent is interrupted during communicate.
            process.wait(timeout=5)
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None:
                    stream.close()
            row["probe_exit_code"] = process.returncode
        row["seconds"] = round(time.monotonic() - started, 2)
    return row


def _probe_one():
    request = json.load(sys.stdin)
    result = probe_source(_open_transport(request["transport"]), request["url"],
                          request["kind"], request["registered_size"], request["cap"],
                          request["socket_timeout"], request["deadline"], _supervised=False)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0


def _read_capped(response, cap, started, deadline, row):
    payload = bytearray()
    while len(payload) < cap:
        if time.monotonic() - started > deadline:
            row["error"] = "deadline %ss exceeded" % deadline
            break
        chunk = response.read(min(8192, cap - len(payload)))
        if not chunk:
            break
        payload += chunk
    return bytes(payload)


def probe_source(open_url, url, kind, registered_size, cap=BYTE_CAP, socket_timeout=SOCKET_TIMEOUT,
                 deadline=ITEM_DEADLINE, *, _supervised=True):
    """Ask one source over one channel. Never raises: an unanswered source is a result.

    For a pinned file only a 206 whose Content-Range starts at 0 (and totals the registered size)
    counts as reachable, and a 200 body is never read: a source that ignores Range would deliver
    the whole 8.84 GB. Single sources and the JSON interface answer 200 legitimately, so they get
    their own criterion instead of being reported dead by that rule.
    """
    spec = _transport_spec(open_url) if _supervised else None
    if spec is not None:
        return _probe_supervised(spec, url, kind, registered_size, cap, socket_timeout, deadline)
    row = {"reachable": False, "answered": False, "status": None, "range_ok": False,
           "bytes": 0, "seconds": None, "error": None}
    started = time.monotonic()
    headers = dict(HEADERS)
    if kind != "json_api":
        headers["Range"] = "bytes=0-%d" % (cap - 1)
    payload = b""
    try:
        with open_url(urllib.request.Request(url, headers=headers), timeout=socket_timeout) as response:
            status = getattr(response, "status", None) or response.getcode()
            row["status"] = status
            if status == 206:
                match = CONTENT_RANGE.fullmatch(response.headers.get("Content-Range", "") or "")
                row["range_ok"] = bool(match) and int(match.group(1)) == 0 and (
                    registered_size is None or int(match.group(3)) == registered_size)
            if status == 206 or (status == 200 and kind != "file"):
                payload = _read_capped(response, cap, started, deadline, row)
    except urllib.error.HTTPError as exc:
        row["status"] = exc.code
        row["error"] = "HTTP %s" % exc.code
    except (urllib.error.URLError, OSError, socket.timeout, ValueError) as exc:
        row["error"] = str(getattr(exc, "reason", None) or exc)
    row["seconds"] = round(time.monotonic() - started, 2)
    row["answered"] = row["status"] is not None
    row["bytes"] = len(payload)
    if kind == "file":
        row["reachable"] = row["status"] == 206 and row["range_ok"]
        if row["status"] == 200:
            row["error"] = "ignored Range (200): serves a fresh download, not a resumed one"
    elif kind == "json_api":
        row["reachable"] = row["status"] == 200 and payload[:1] in (b"{", b"[")
    else:
        row["reachable"] = row["status"] in (200, 206)
    return row


def _emit(emit, event):
    print(json.dumps(event, ensure_ascii=False), flush=True)
    if emit:
        emit(event)


def probe_all(emit=None, report_dir=None, cap=BYTE_CAP, socket_timeout=SOCKET_TIMEOUT,
              deadline=ITEM_DEADLINE, openers=None, started_at=None, channels=CHANNELS,
              declared_environment=None, *, ffmpeg_only=False):
    """Run the selected plan serially and return (report, report path); only ``report_dir`` is written.

    Serial on purpose: parallel probes share the bandwidth and would then measure their own
    contention rather than the sources.

    channels selects which transport each source is asked over — the declaration in
    docs/source_selection_design_v3.md section 5.1 turns that into a user choice. It changes the
    number of rows, not the sets: the report still carries every candidate set, and a source
    nobody tested simply has no result to rank by. ``pac`` is the exception to the declaration
    rule: it is discovered (read-only) rather than declared, and rides along whenever the machine
    has an AutoConfigURL.

    declared_environment records what the user said about this machine ("direct" / "proxy" /
    "both") alongside the numbers it was said in, so a report stays interpretable after the proxy
    software has been switched on or off. It is metadata: it does not change what is probed here,
    only how the ranking step reads the result (section 5.1 keeps the other channel as a fallback).
    """
    channels = tuple(channels)
    unknown = sorted(set(channels) - set(CHANNELS))
    if not channels or unknown:
        raise ValueError("探测通道无效：%s（可用：%s）" % (unknown or "空", ", ".join(CHANNELS)))
    if declared_environment is not None and declared_environment not in DECLARATIONS:
        raise ValueError("环境声明无效：%s（可用：%s）" % (declared_environment, ", ".join(DECLARATIONS)))
    openers = openers or channel_openers()
    # pac 是发现式通道：机器上没配 AutoConfigURL 时它自然不成立——安静缺席，而不是让整次探测
    # 失败；direct/proxy 缺实现仍是调用方写错，照旧硬失败。过滤后的元组是 limits.channels、
    # 条目循环与 plan_items 一致性校验的唯一事实。
    channels = tuple(channel for channel in channels
                     if channel in openers or channel not in proxy_channels.DISCOVERY_CHANNELS)
    missing = sorted(channel for channel in channels if channel not in openers)
    if missing:
        raise ValueError("缺少通道实现：%s" % ", ".join(missing))
    if not channels:
        raise ValueError("本机未发现 PAC（AutoConfigURL），没有可探测的通道")
    started = time.monotonic()
    sets = []
    for entry in probe_plan(ffmpeg_only=ffmpeg_only):
        urls = entry.get("probe_urls") or [entry["url"]]
        record = {"set": entry["set"], "kind": entry["kind"], "file": entry["file"],
                  "registered_size": entry["registered_size"], "sites": entry["sites"],
                  # identity travels next to its fingerprint on purpose: the selection file keys on
                  # the fingerprint but its order/channels are written over these exact entries. A
                  # reader that only had the hash would have to re-derive how each probe URL was
                  # built from an identity base (hf families append a path, NLTK appends an
                  # extension) and any guess there is a silent fingerprint mismatch later.
                  "identity": list(entry["identity"]),
                  "fingerprint": set_fingerprint(entry["identity"]), "results": []}
        total = len(urls) * len(channels)
        # ``file`` rides along because the six single sources all report the same set name: without
        # it a reader of the event stream cannot tell which address a row is about.
        _emit(emit, {"phase": "probe_start", "set": entry["set"], "kind": entry["kind"],
                     "file": entry["file"], "items": total,
                     "elapsed": round(time.monotonic() - started, 1)})
        completed = 0
        for url in urls:
            for channel in channels:
                row = probe_source(openers[channel], url, entry["kind"], entry["registered_size"],
                                   cap, socket_timeout, deadline)
                completed += 1
                row.update(url=url, channel=channel)
                record["results"].append(row)
                _emit(emit, dict(row, phase="probe_item", set=entry["set"], completed=completed,
                                 total=total, elapsed=round(time.monotonic() - started, 1)))
        sets.append(record)
    flat = [row for record in sets for row in record["results"]]
    report = {"schema_version": REPORT_SCHEMA,
              "generated_at": started_at or datetime.now(timezone.utc).isoformat(),
              "declared_environment": declared_environment,
              "limits": {"byte_cap": cap, "socket_timeout": socket_timeout,
                         "item_deadline": deadline, "channels": list(channels)},
              "sets": sets,
              "summary": {"items": len(flat), "reachable": sum(1 for row in flat if row["reachable"]),
                          "answered": sum(1 for row in flat if row["answered"]),
                          "bytes_read": sum(row["bytes"] for row in flat),
                          "seconds": round(time.monotonic() - started, 1)}}
    # The message must quote the same plan the comparison used: recomputing it without
    # ``channels`` prints the default two-channel count next to a single-channel fetch,
    # and whoever debugs the mismatch then chases a discrepancy that never existed.
    planned = plan_items(channels, ffmpeg_only=ffmpeg_only)
    if report["summary"]["items"] != planned:
        raise RuntimeError("探测条目数与计划不符：%d 对 %d" % (report["summary"]["items"], planned))
    path = None
    if report_dir:
        directory = Path(report_dir)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / ("probe-%s-%s.json" % (time.strftime("%Y%m%d-%H%M%S"), os.getpid()))
        storage.write_json(path, report)
        _emit(emit, dict(report["summary"], phase="probe_report", path=str(path)))
    return report, path


def main(argv=None):
    if (sys.argv[1:] if argv is None else argv) == ["--_probe-one"]:
        return _probe_one()
    from .application_paths import get_app_paths
    parser = argparse.ArgumentParser(description="只读探测固定下载源；不下载组件、不安装、不触碰续传凭据")
    parser.add_argument("--app-root", type=Path, default=get_app_paths().app_root)
    parser.add_argument("--report-dir", type=Path, help="默认 <app>/verification/install")
    parser.add_argument("--byte-cap", type=int, default=BYTE_CAP)
    parser.add_argument("--socket-timeout", type=float, default=SOCKET_TIMEOUT)
    parser.add_argument("--item-deadline", type=float, default=ITEM_DEADLINE)
    parser.add_argument("--only-ffmpeg", action="store_true", help="仅探测导出 FFmpeg 的下载源")
    parser.add_argument("--channels", nargs="+", choices=CHANNELS, default=list(CHANNELS),
                        metavar="CHANNEL", help="只探测所列通道（默认两条都测）；未被探测的候选保持原序作兜底")
    parser.add_argument("--declared-environment", choices=DECLARATIONS, default=None, metavar="KIND",
                        help="把用户对环境的选择记进报告的 declared_environment 字段："
                             "direct / proxy / both；只影响之后排序步的优先级，不改变本次探测")
    args = parser.parse_args(argv)
    # Unreachable sources are findings, not failures: the exit code says the probe ran, only the
    # report body says which sources answered.
    _report, path = probe_all(report_dir=args.report_dir or args.app_root / "verification/install",
                              cap=args.byte_cap, socket_timeout=args.socket_timeout,
                              deadline=args.item_deadline, channels=args.channels,
                              declared_environment=args.declared_environment, ffmpeg_only=args.only_ffmpeg)
    print("报告：%s" % path, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
