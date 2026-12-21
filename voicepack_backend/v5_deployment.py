"""Pinned, isolated official V5 deployment; never replaces the legacy bundle.

Run with the application interpreter. Downloads are resumable and large model
files are published only after upstream LFS SHA-256 verification.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "voicepack_backend"

from . import source_selection, windows_certificates
from .deployment import hf_urls
from .storage import (MANIFEST_JSON_BYTES, file_hash, object_hash, read_json,
                      retry_on_transient_handle, utc_now, write_json)

COMMIT = "a3035089c65ca63eb7777a4b0dafd198ebe36cda"
BUNDLE_ID = "official-v5-a3035089"
MODEL_REVISION = "8f8857563c040d542de108a2c18b0425abd6c9c5"
MODEL_FILES = {
    "s2Gv5dev.pth": (766385517, "16c11fc588a9229a479316a11fc0f518087e79773f5271666a90b39d50460407"),
    "s2Gv5turbo.pth": (766406144, "287b32a06b7d486f5303ec520468b0728fb01aac8b0f5d86fd5455c9a1d3e022"),
    "vocoder.pth": (57761163, "b7543c83222aa2105bb4efb56845086bc5f2eeba61243d723ffa062052b3221f"),
}

# Two entries in the pinned requirements name a wheel by direct URL. pip embeds the URL in the
# requirement itself, so it fetches it even when identical bytes are already installed or cached;
# on a network where huggingface.co does not answer, the whole dependency step then fails on
# those two lines alone. They are resolved here instead: the pinned bytes are kept as files under
# verification/downloads/wheels (a cache the installer fills and reuses) and a missing copy is
# fetched through the same origin-then-mirror candidate list the rest of the deployment uses.
# v5_requirements.txt keeps the pinned URLs as the record of where they came from.
WHEEL_REPOSITORY = "lj1995/GPT-SoVITS-windows-package"
WHEEL_REVISION = "f4121685cb6ba616d618607ddaf940d233e79953"
WHEEL_STAGING = "verification/downloads/wheels"
URL_WHEELS = {
    "jieba_fast-0.53-cp312-cp312-win_amd64.whl": {
        "size": 7630585,
        "sha256": "d59bc49c0bf1be2f20d0066ffa53e18bccba39f310bde7e470564d0165dc250b",
        "relative": "wheels/cu128/jieba_fast-0.53-cp312-cp312-win_amd64.whl"},
    "pyopenjtalk-0.4.1-cp312-cp312-win_amd64.whl": {
        "size": 1057544,
        "sha256": "54199f8427ad91528e3adb03d3910ad79af109420cac819548b16592ce3960f0",
        "relative": "wheels/cu128/pyopenjtalk-0.4.1-cp312-cp312-win_amd64.whl"},
}

V5_PYTHON_URL = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip"
V5_PYTHON_SIZE = 11133606
# Python publisher's SPDX SBOM, not a digest invented from extracted files.
# https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip.spdx.json
V5_PYTHON_SHA = "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"
# bootstrap.pypa.io publishes no checksum next to the script (measured: get-pip.py.sha256 is 404),
# so this one was taken from the official URL once and cross-checked against the size recorded by
# the 2026-10-12 install (its download_verified event: 2230488 bytes). The script is executed, so
# an unverified copy is not acceptable the way an unverified zip of already-verified files would be.
GET_PIP_URL = "https://bootstrap.pypa.io/get-pip.py"
GET_PIP_SIZE = 2230488
GET_PIP_SHA256 = "fb24e693bab954209a063d90953621412ccad4a500905a726286e038f508ddf6"

# The torch pair used to be the only bytes pip fetched by itself, and pip has no byte-level
# resume: whatever transfer it dies on restarts from zero. The 2026-10-12 install lost this step
# that way (bootstrap-20261012-123151-520.log:83-97 -- pip exhausted its own 5 retries on the
# torch metadata request, exit 1), and the transfer no retry can rescue is the 3.05 GiB wheel
# body. They are staged like URL_WHEELS now, through download() with its .part file, while pip
# keeps resolving their dependencies from the same cu128 index as before.
# Both digests come from the "#sha256=" anchors of TORCH_INDEX_URL/<package>/ (measured
# 2026-10-13), so no digest here was invented from bytes we happened to receive.
TORCH_VERSION = "2.7.1"
TORCH_BUILD = "cu128"
TORCH_INDEX_URL = "https://download.pytorch.org/whl/" + TORCH_BUILD


def torch_wheel_name(package):
    """The wheel file name this pin installs; the URL spelling escapes the local "+"."""
    return "%s-%s+%s-cp312-cp312-win_amd64.whl" % (package, TORCH_VERSION, TORCH_BUILD)


def _torch_urls(package):
    name = torch_wheel_name(package).replace("+", "%2B")
    return ["https://download-r2.pytorch.org/whl/%s/%s" % (TORCH_BUILD, name),
            "%s/%s" % (TORCH_INDEX_URL, name)]


TORCH_WHEELS = {
    torch_wheel_name("torch"): {
        "size": 3273024349,
        "sha256": "2bb8c05d48ba815b316879a18195d53a6472a03e297d971e916753f8e1053d30",
        "urls": _torch_urls("torch")},
    torch_wheel_name("torchaudio"): {
        "size": 4655660,
        "sha256": "4586e3106701b06a4f9377f5c1da9e1d8555e16bd58fd7d810aa3f6cf50bd713",
        "urls": _torch_urls("torchaudio")},
}


def log(phase, **data):
    print(json.dumps(dict(phase=phase, **data), ensure_ascii=False), flush=True)


class TransientNetworkError(RuntimeError):
    """A network-bound step used up its retries; the last failure is kept as __cause__."""


class RootCertificateUnavailable(RuntimeError):
    """The Windows root store exported nothing, so pip cannot be given a --cert."""


class SecurityBlockedError(RuntimeError):
    """A security product refused to let the child create an executable image.

    Deliberately not one of the retryable types: ``retry()`` only reruns ``RETRYABLE_ERRORS``,
    and rerunning a refused write just burns wall-clock — measured 2026-10-17, 360 主动防御
    refused ``onnxruntime\\capi\\onnxruntime.dll`` and pip was rerun three times (~35 minutes of
    re-resolution) before the installer reported it as "network".
    """


# pip 的拒写形态：`ERROR: Could not install packages due to an OSError: [Errno 13]
# Permission denied: ...\\onnxruntime\\capi\\onnxruntime.dll`。7z 那条链的措辞不同，已在
# setup_install.DENIED_LINE 收口；这里单独收一份 pip 的形状。
AV_DENIAL = re.compile(r"(errno 13|permission denied|winerror\s*(?:5|32))\b", re.IGNORECASE)
AV_TARGET = re.compile(r"\.(?:dll|pyd|exe)\b", re.IGNORECASE)


def security_denial_in(path, limit=262144):
    """Scan a child's log tail for a refused executable write; return that line, or None.

    Evidence-based on purpose: ``run_with_retry`` never captures a child's output (progress
    must stay live), so a non-zero exit alone cannot tell a stalled index from a refused
    write. pip is asked for ``--log`` instead, and only that file is read back.
    """
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - limit))
            data = handle.read()
    except (OSError, TypeError):
        return None
    for line in data.decode("utf-8", errors="replace").splitlines():
        if AV_DENIAL.search(line) and AV_TARGET.search(line):
            return line.strip()[-300:]
    return None


# Only transport-shaped failures are rerun. HTTPError is a URLError subclass, so a GitHub 404 and
# a dead socket both arrive through the same door and have to be told apart: a status that
# describes the REQUEST (gone, forbidden, blocked) will not change by asking again, while 5xx and
# 429 describe the SERVER and are exactly what a second try fixes. Anything outside this tuple is
# a bug or a wrong answer — a JSONDecodeError from an HTML error page, a KeyError from a changed
# API shape — and rerunning it is pure waiting that also hides the reason from the installer's
# error_class, so it propagates unwrapped and untouched.
RETRYABLE_ERRORS = (urllib.error.URLError, OSError, subprocess.CalledProcessError)
DETERMINISTIC_HTTP_STATUS = (400, 401, 403, 404, 451)


def is_transient(exc):
    """Whether a failure is worth rerunning: transport trouble, but not a settled HTTP answer."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code not in DETERMINISTIC_HTTP_STATUS
    return isinstance(exc, RETRYABLE_ERRORS)


def retry(action, *, attempts=3, backoff=(5, 20), label=""):
    """Rerun a network-bound operation while it keeps failing on transport trouble.

    Both real installs died on one transient failure — a stalled GitHub answer and a pip index
    that dropped a single request — while the pinned input behind it was still valid. Rerunning
    the same action is therefore the same step, not a new attempt at something else. Each failure
    is logged as it happens; only the last one is re-raised, wrapped, so the traceback still
    names the transport that gave up.

    A deterministic HTTP status and every non-transport exception (ValueError, KeyError,
    TypeError, AttributeError) leave immediately and unchanged: they are the real reason, and the
    installer's error_class has to be able to say so instead of reporting "network".
    """
    delays = list(backoff) or [0]
    for attempt in range(1, attempts + 1):
        try:
            return action()
        except RETRYABLE_ERRORS as exc:
            if not is_transient(exc):
                raise
            log("net_retry", attempt=attempt, attempts=attempts, label=label, error=str(exc))
            if attempt == attempts:
                raise TransientNetworkError("网络步骤重试 %d 次仍失败：%s（最后错误：%s）"
                                            % (attempts, label or "未命名步骤", exc)) from exc
            time.sleep(delays[min(attempt - 1, len(delays) - 1)])


def run_with_retry(command, *, env=None, attempts=3, backoff=(5, 20), label="", evidence=None,
                   security_attempts=2, security_pause=30.0):
    """Run a network-bound child process again while it keeps exiting non-zero.

    Output is deliberately not captured: pip and the bootstrap script report their progress
    into the installer's own log stream, and a step that is being rerun has to stay readable
    live. The exit code is the only failure signal a subprocess gives, so the whole command
    reruns — safe because every caller is idempotent on its own bytes (pip re-resolves from
    its cache directory, get-pip.py rewrites the same site-packages files).

    ``evidence`` is the path of a log the child was asked to write (pip's ``--log``). It is the
    only way to tell "the index stalled" from "a security product refused the write", and it is
    **cleared before every attempt**: pip opens that file in append mode (its handler derives
    from ``RotatingFileHandler``, whose default mode is ``"a"``), so a denial left over from an
    earlier run would otherwise be read back as *this* attempt's cause.

    A refused write is **retried too, but differently and for a different reason**: measured
    2026-10-17, the same files that a security product refused during a mass extraction land
    fine once the burst is over — so waiting ``security_pause`` and rerunning the same command
    is what keeps the runtime *complete* instead of skipping files. Only when the pause does
    not help does :class:`SecurityBlockedError` leave the loop, so the installer can report the
    real cause instead of "network".
    """
    argv = [str(part) for part in command]
    refused = []

    def once():
        if evidence:
            # 每次尝试一份证据：追加模式下，上一轮的拒绝行会让这一个"网络故障"被误判成拒写。
            try:
                Path(evidence).unlink(missing_ok=True)
            except OSError:
                pass
        finished = subprocess.run(argv, env=env, check=False)
        if finished.returncode:
            denial = security_denial_in(evidence) if evidence else None
            if denial:
                if len(refused) < security_attempts:
                    refused.append(denial)
                    log("security_blocked_retry", attempt=len(refused), attempts=security_attempts,
                        pause=security_pause, detail=denial)
                    time.sleep(security_pause)
                    # 这一次不是为了"再试试"，而是等热度过去后把同一批写入**完整**做一遍。
                    return once()
                raise SecurityBlockedError(
                    "安全软件连续 %d 次拒绝了这次写入（等待后重做仍然被拒）：%s。"
                    "下一步：确认该目录没有被安全软件的规则长期盯住，或把这份运行时改用"
                    "无需该文件的配置；本步骤不会静默跳过它。" % (len(refused) + 1, denial))
            raise subprocess.CalledProcessError(finished.returncode, argv)
        return finished

    return retry(once, attempts=attempts, backoff=backoff, label=label or " ".join(argv[:3]))


def fetch_json(url):
    """Read one JSON resource through the retrying transport; timeout stays per attempt."""
    def once():
        # 纵深防御：钉值地址全为 https（tests/test_pinned_identities 钉住全仓无 http://）。
        if not str(url).startswith("https://"):
            raise ValueError("V5资源地址仅允许 https：" + str(url))
        req = urllib.request.Request(url, headers={"User-Agent": "Voicewt-V5-deployment/1"})
        with urllib.request.urlopen(req, timeout=20) as response:
            return json.load(response)

    return retry(once, label="fetch_json")


class BadBytes(ValueError):
    """The staged .part is proven wrong and must be discarded, not resumed."""


def _fetch(url, partial, size, retries, label, open_url=None):
    """Resume this .part from one URL; a stalled stream keeps the bytes already taken.

    open_url replaces the transport only (see download); leaving it None keeps urllib's
    own system-proxy behaviour, which is what every other caller relies on.
    """
    for attempt in range(retries):
        try:
            offset = partial.stat().st_size if partial.exists() else 0
            if size is not None and offset == size:
                break
            headers = {"User-Agent": "Voicewt-V5-deployment/1", "Accept-Encoding": "identity"}
            if offset:
                headers["Range"] = "bytes=%d-" % offset
            respond = open_url or urllib.request.urlopen
            with respond(urllib.request.Request(url, headers=headers), timeout=20) as response:
                if response.status == 206:
                    content_range = response.headers.get("Content-Range", "")
                    if not content_range.startswith("bytes %d-" % offset):
                        raise ValueError("下载 Range 起点不匹配")
                    total = int(content_range.split("/")[-1])
                    if size is not None and total != size:
                        raise ValueError("发布文件大小不匹配")
                elif response.status == 200:
                    offset = 0
                    total = int(response.headers.get("Content-Length", size or 0))
                    if size is not None and total and total != size:
                        raise ValueError("发布文件大小不匹配")
                else:
                    raise ValueError("下载 HTTP 状态 %s" % response.status)
                last = time.monotonic()
                with partial.open("ab" if offset else "wb") as stream:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        stream.write(chunk)
                        offset += len(chunk)
                        if size is not None and offset > size:
                            raise BadBytes("下载超出发布大小")
                        if time.monotonic() - last > 5:
                            log("download", file=label, bytes=offset, total=total)
                            last = time.monotonic()
                    stream.flush()
                    os.fsync(stream.fileno())
                if total and offset != total:
                    raise IOError("下载未完整，保留续传")
            break
        except (OSError, urllib.error.URLError) as exc:
            log("download_retry", file=label, attempt=attempt + 1, error=str(exc))
            if attempt + 1 == retries:
                raise
            time.sleep(min(attempt + 1, 5))


def _verify_partial(partial, size, sha256):
    if not partial.exists() or partial.stat().st_size == 0 or size is not None and partial.stat().st_size != size:
        raise BadBytes("下载文件大小无效：" + str(partial))
    with partial.open("rb") as stream:
        prefix = stream.read(256)
    if prefix.startswith(b"version https://git-lfs.github.com/spec") or prefix.lstrip().lower().startswith((b"<!doctype html", b"<html")):
        raise BadBytes("收到 LFS 指针或错误网页：" + str(partial))
    if sha256 and file_hash(partial) != sha256:
        raise BadBytes("发布 SHA-256 校验失败：" + str(partial))


def _same_release(previous, binding):
    """Whether a stored .part.json describes the same pinned resource as the new binding.

    Order is not identity: candidate lists may be re-sorted (by hand or by a reachability
    probe) without the bytes or the candidate SET changing, and 8.84 GB of resumed download
    must survive that. A changed SET is still another release: which sources claim a pinned
    file is a release decision, and dropping one must not silently resume against another.
    """
    if not isinstance(previous, dict) or not isinstance(previous.get("urls"), list):
        return False
    return (previous.get("size") == binding["size"] and previous.get("sha256") == binding["sha256"]
            and sorted(previous["urls"]) == sorted(binding["urls"]))


# on_origin stays a one-string callback. A cache hit is not a new network transfer,
# and must never claim whichever candidate happens to be first in the list.
VERIFIED_CACHE_ORIGIN = "verified_cache"


def download_origin(served):
    """Origin receipt even for injected/legacy downloaders without the optional callback."""
    return served[-1] if served else "verified_origin_unavailable"


def download(url, destination, size=None, sha256=None, retries=3, open_url=None, on_origin=None):
    """Resume one pinned resource; url may be a mirror list, tried in order.

    A mirror is only another transport for the same pinned bytes, so a candidate is
    accepted when size, prefix shape and SHA-256 all match and only then published. The
    .part stream is kept while switching candidates (an interrupted mirror resumes on
    the next) and reset as soon as the bytes are proven wrong.

    retries is per candidate, not per resource: every candidate in the list gets its own
    retry budget, and one failed candidate measured about 20-50 s of timeout on this
    machine, so further retries against a source that is simply unreachable are pure
    waiting.

    open_url is for a resource whose sources differ in proxy policy (see
    v5_language_deployment). on_origin receives the candidate that actually carried the
    bytes, or VERIFIED_CACHE_ORIGIN when locally verified bytes were reused.
    Neither is in the .part binding: that binding records which bytes are wanted,
    not which pipe carried them.

    With no selection active, reorder() returns this list untouched and active_opener() returns
    None, so both the order and the transport are the ones this function has always used. A list
    that is not a registered candidate SET (the per-file hf URLs, for instance) is likewise
    unchanged — matching is by set fingerprint, never by URL resemblance.
    """
    urls = [url] if isinstance(url, str) else list(url)
    if not urls:
        raise ValueError("下载没有可用来源")
    urls = source_selection.reorder(urls)
    open_url = open_url or source_selection.active_opener()
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_file():
        try:
            _verify_partial(destination, size, sha256)
        except BadBytes:
            pass  # A bad staging cache is never published; fetch and verify it again.
        else:
            if on_origin:
                on_origin(VERIFIED_CACHE_ORIGIN)
            log("cached", path=str(destination), size=destination.stat().st_size,
                origin=VERIFIED_CACHE_ORIGIN)
            return destination
    partial = destination.with_name(destination.name + ".part")
    state = destination.with_name(destination.name + ".part.json")
    binding = {"urls": urls, "size": size, "sha256": sha256}
    if state.is_file():
        try:
            previous = read_json(state)
        except (OSError, ValueError):
            previous = None  # An unreadable receipt is another release: never merge into it.
        if not _same_release(previous, binding):
            raise ValueError("暂存下载属于另一发布修订，拒绝覆盖：" + str(partial))
    write_json(state, binding)
    failures = []
    for candidate in urls:
        try:
            complete_cached_part = bool(size is not None and partial.is_file()
                                        and partial.stat().st_size == size)
            _fetch(candidate, partial, size, retries, destination.name, open_url)
            _verify_partial(partial, size, sha256)
        except BadBytes as exc:
            partial.write_bytes(b"")
            failures.append("%s: %s" % (candidate, exc))
            log("download_source_failed", url=candidate, file=destination.name, error=str(exc))
            continue
        except (OSError, urllib.error.URLError, ValueError) as exc:
            failures.append("%s: %s" % (candidate, exc))
            log("download_source_failed", url=candidate, file=destination.name, error=str(exc))
            continue
        # 只包换入本身：.part 命名与 .part.json 收据原样保留，失败时字节仍在盘上，
        # 下次运行照常走 offset+hash 的续传分支；绝不改用会自起临时名的门面。
        retry_on_transient_handle(lambda: os.replace(partial, destination))
        state.unlink(missing_ok=True)
        origin = VERIFIED_CACHE_ORIGIN if complete_cached_part else candidate
        if on_origin:
            on_origin(origin)
        log("download_verified", path=str(destination), size=destination.stat().st_size,
            sha256=sha256, origin=origin)
        return destination
    if partial.exists() and partial.stat().st_size == 0:
        partial.unlink()
        state.unlink(missing_ok=True)
    raise ValueError("所有来源都未能取得匹配资源：" + " | ".join(failures))


def source(app):
    stage = app / "tool/.v5-staging"
    target = app / "tool/gsv/bundles" / BUNDLE_ID
    if (target / "gsv_profile.json").is_file():
        # A core profile is a different strict source identity. Do not fetch the
        # original full tree to fill its intentionally removed tool entrypoints.
        from .gsv_profile import verify_profile
        _baseline, fingerprint, _digest = verify_profile(
            target, "v5", app / "voicepack_backend")
        log("source_verified", target=str(target), fingerprint=fingerprint, profile="core")
        return
    baseline_path = app / "voicepack_backend/source_baseline_v5.json"
    tree_path = stage / "source_tree.json"
    if tree_path.exists():
        tree = read_json(tree_path)
    else:
        tree = fetch_json("https://api.github.com/repos/RVC-Boss/GPT-SoVITS/git/trees/%s?recursive=1" % COMMIT)
        write_json(tree_path, tree)
    if tree.get("sha") != COMMIT or tree.get("truncated"):
        raise ValueError("官方源码树不完整或提交不匹配")
    archive = download("https://codeload.github.com/RVC-Boss/GPT-SoVITS/zip/%s" % COMMIT, stage / "source.zip")
    tracked = {entry["path"]: entry for entry in tree["tree"] if entry["type"] == "blob"}
    files = {}
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as bundle:
        prefix = "GPT-SoVITS-%s/" % COMMIT
        for relative, entry in tracked.items():
            if entry.get("mode") == "120000" or ".." in Path(relative).parts or Path(relative).is_absolute():
                raise ValueError("拒绝不安全源码路径：" + relative)
            payload = bundle.read(prefix + relative)
            git_blob = hashlib.sha1(b"blob " + str(len(payload)).encode() + b"\0" + payload).hexdigest()
            if git_blob != entry["sha"]:
                raise ValueError("源码 Git blob 校验不匹配：" + relative)
            digest = hashlib.sha256(payload).hexdigest()
            destination = target / relative
            if destination.exists() and file_hash(destination) != digest:
                raise ValueError("已有 V5 文件与固定源码不同，拒绝覆盖：" + relative)
            if not destination.exists():
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(payload)
            files[relative] = digest
    baseline = {"schema_version": 1, "bundle": BUNDLE_ID, "commit": COMMIT, "files": files}
    write_json(baseline_path, baseline)
    manifest_path = target / "component_manifest.json"
    existing = (read_json(manifest_path, limit=MANIFEST_JSON_BYTES)
                if manifest_path.is_file() else {})
    if existing and (existing.get("bundle_id") != BUNDLE_ID or existing.get("commit") != COMMIT
                     or existing.get("source_fingerprint") != object_hash(files)):
        raise ValueError("现有组件身份不同，拒绝覆盖部署清单")
    # Rechecking pinned sources must not discard the independently installed
    # runtime or language-resource receipt and disable an otherwise valid UI.
    existing.update({
        "schema_version": 1, "bundle_id": BUNDLE_ID, "commit": COMMIT,
        "source_repository": "https://github.com/RVC-Boss/GPT-SoVITS",
        "source_fingerprint": object_hash(files), "file_count": len(files), "published_at": utc_now(),
        "shared_models_relative": "../../GPT_SoVITS/pretrained_models",
        "licenses": [name for name in files if "license" in name.lower() or "copying" in name.lower()],
    })
    write_json(manifest_path, existing)
    log("source_published", target=str(target), files=len(files), fingerprint=object_hash(files))


def models(app):
    stage = app / "tool/.v5-staging/models"
    target = app / "tool/gsv/GPT_SoVITS/pretrained_models/gsv-v5-pretrained"
    entries = {}
    for name, (size, digest) in MODEL_FILES.items():
        if (target / name).is_file() and (target / name).stat().st_size == size and file_hash(target / name) == digest:
            origin = "verified_published"
        else:
            urls = hf_urls("lj1995/GPT-SoVITS", MODEL_REVISION, "gsv-v5-pretrained/" + name)
            served = []
            verified = download(urls, stage / name, size, digest, on_origin=served.append)
            target.mkdir(parents=True, exist_ok=True)
            if (target / name).exists():
                raise ValueError("正式 V5 模型已存在但不匹配，保留原文件：" + name)
            # 目标已复核不存在，replace 的覆盖拒绝语义不变；只对瞬时句柄重试。
            retry_on_transient_handle(lambda: os.replace(verified, target / name))
            origin = download_origin(served)
        entries[name] = {"size": size, "sha256": digest, "origin": origin}
    write_json(app / "tool/v5_models_manifest.json", {"schema_version": 1, "repo": "lj1995/GPT-SoVITS",
        "revision": MODEL_REVISION, "files": entries, "total_bytes": sum(value[0] for value in MODEL_FILES.values()),
        "shared_dependencies": {"s1v3.ckpt": {"relative": "gsv/GPT_SoVITS/pretrained_models/s1v3.ckpt",
            "size": (app / "tool/gsv/GPT_SoVITS/pretrained_models/s1v3.ckpt").stat().st_size,
            "sha256": file_hash(app / "tool/gsv/GPT_SoVITS/pretrained_models/s1v3.ckpt")}},
        "directory": "gsv/GPT_SoVITS/pretrained_models/gsv-v5-pretrained", "published_at": utc_now()})
    log("models_published", path=str(target), bytes=sum(value[0] for value in MODEL_FILES.values()))


def _reject_active_unified_runtime(app):
    """Acquisition helpers must not revive an inactive private V5 runtime."""
    from .runtime_profile import resolve_runtime
    if resolve_runtime(Path(app) / "tool/gsv") is not None:
        raise ValueError("已启用统一GSV运行环境，禁止通过旧V5运行时安装／依赖入口改写组件；"
                         "请使用统一安装器的只读 --check。未下载或修改组件。")


def runtime(app):
    _reject_active_unified_runtime(app)
    target = app / "tool/gsv/bundles" / BUNDLE_ID / "runtime"
    stage = app / "tool/.v5-staging"
    archive = download(V5_PYTHON_URL, stage / "python-3.12.10-embed-amd64.zip", V5_PYTHON_SIZE, V5_PYTHON_SHA)
    if not (target / "python.exe").exists():
        target.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive) as bundle:
            for name in bundle.namelist():
                if Path(name).is_absolute() or ".." in Path(name).parts:
                    raise ValueError("Python archive path outside runtime")
            bad = bundle.testzip()
            if bad:
                raise ValueError("Python ZIP CRC invalid: " + bad)
            bundle.extractall(target)
        (target / "python312._pth").write_text("python312.zip\n.\nLib/site-packages\nimport site\n", encoding="utf-8")
    interpreter = target / "python.exe"
    probe = subprocess.run([str(interpreter), "-I", "-c", "import sys;print(sys.version)"], capture_output=True, text=True, check=True)
    if not probe.stdout.startswith("3.12.10"):
        raise ValueError("V5 runtime version mismatch: " + probe.stdout)
    pip_probe = subprocess.run([str(interpreter), "-I", "-m", "pip", "--version"], capture_output=True)
    if pip_probe.returncode:
        bootstrap = download(GET_PIP_URL, stage / "get-pip.py", GET_PIP_SIZE, GET_PIP_SHA256)
        # Not a pip call, so it carries no --timeout/--retries of its own; the whole script reruns.
        run_with_retry([str(interpreter), "-I", str(bootstrap), "--no-warn-script-location"],
                       label="get-pip bootstrap")
    log("runtime_ready", python=str(interpreter), version=probe.stdout.strip())


def _stage_wheel(app, name, size, sha256, urls, download_fn=None):
    """Return (path, reused) for one pinned wheel kept under WHEEL_STAGING.

    A copy that already holds the right bytes is reused with no network at all; everything else
    goes through download(), which is the only place that knows about .part files and resume.
    """
    staging = app / WHEEL_STAGING
    staging.mkdir(parents=True, exist_ok=True)
    target = staging / name
    staged = target.is_file() and target.stat().st_size == size
    if staged and file_hash(target) != sha256:
        staged = False
    if not staged:
        (download_fn or download)(urls, target, size, sha256)
    return target, not staged


def stage_torch_wheels(app, download_fn=None):
    """Stage the pinned torch pair as local wheel files; returns the paths pip should install.

    Their bytes come here instead of through pip so an interrupted 3 GB transfer continues
    where it stopped. The injected download_fn is the test seam, as elsewhere in this module.
    """
    wheels = []
    for name, identity in TORCH_WHEELS.items():
        target, reused = _stage_wheel(app, name, identity["size"], identity["sha256"],
                                      identity["urls"], download_fn)
        wheels.append(target)
        log("torch_wheel_ready", file=name, staged=str(target), reused=reused, size=identity["size"])
    return wheels


def install_torch(app, interpreter, wheels, certificate_arguments, env):
    """Install the staged pair from disk while pip keeps resolving their dependencies as before.

    --index-url stays: dropping it, or adding --no-index/--no-deps, would repoint torch's
    dependencies (filelock, sympy, networkx, jinja2, fsspec, typing-extensions) at a different
    resolver than the one that produced the environment this project was tested against. Only
    the multi-hundred-megabyte transfers change hands.
    """
    pip_log = app / "verification/v5_pip_torch.log"
    run_with_retry([str(interpreter), "-I", "-m", "pip", "--isolated", "install", "--no-warn-script-location",
                    "--timeout", "60", "--retries", "5",
                    "--cache-dir", str(app / "verification/v5_upgrade_cache/pip"),
                    "--log", str(pip_log),
                    *certificate_arguments,
                    *[str(wheel) for wheel in wheels],
                    "--index-url", TORCH_INDEX_URL], env=env, label="pip torch cu128",
                   evidence=pip_log)


def stage_url_wheels(app, requirements):
    """Resolve URL-form requirements to local wheel files; return them plus a filtered list.

    A requirement written as a direct URL cannot be satisfied from a cache or a mirror index, so
    the pinned bytes are kept as files and installed from disk. Only names listed in URL_WHEELS
    are accepted: an unrecognised URL requirement is refused rather than fetched from an
    unvetted address. An already staged copy is reused without touching the network.
    """
    stage = app / "verification/install"
    stage.mkdir(parents=True, exist_ok=True)
    kept, wheels = [], []
    for line in requirements.read_text(encoding="utf-8").splitlines():
        if "://" not in line:
            kept.append(line)
            continue
        name = line.split("://", 1)[1].rstrip("/").rsplit("/", 1)[-1].strip()
        identity = URL_WHEELS.get(name)
        if identity is None:
            raise ValueError("未登记的URL依赖，拒绝猜测下载：" + name)
        urls = hf_urls(WHEEL_REPOSITORY, WHEEL_REVISION, identity["relative"])
        target, reused = _stage_wheel(app, name, identity["size"], identity["sha256"], urls)
        wheels.append(target)
        log("url_wheel_ready", file=name, staged=str(target), reused=reused)
    filtered = stage / "v5_requirements_local.txt"
    filtered.write_text("\n".join(kept) + "\n", encoding="utf-8")
    return wheels, filtered


def system_root_certificate(app):
    """pip --cert 用的 Windows 根证书 PEM；一张都没导出来时返回 None（由调用方决定停下）。

    导出本身（陈旧即刷新、原子写、ctypes 回落 ssl.enum_certificates）住在
    windows_certificates：安装器和这里共用一份实现，不再各写一份 PEM。之所以要它 —— pip
    带的是 certifi 自带的 CA 列表，不认本机代理（Watt Toolkit / Steam++ 之类）的根证书，
    HTTPS 校验会直接失败；curl 与 urllib 走 Windows 证书库，所以只有 pip 中招。
    dependencies() 把这里的 None 视为致命错误而不是"省掉一个参数"，理由见那里的注释。
    这里不碰代理、不改环境变量 —— 「设置 NO_PROXY 绕开代理」等于禁用代理，那正是安全软件
    最敏感的特征，不该出现在安装器里（本机实测：那样写会让 360 直接拦下 install.ps1）。
    """
    return windows_certificates.ensure(app)


def dependencies(app):
    _reject_active_unified_runtime(app)
    runtime(app)
    from .v5_language_deployment import deploy_language_resources
    deploy_language_resources(app)
    interpreter = app / "tool/gsv/bundles" / BUNDLE_ID / "runtime/python.exe"
    requirements = Path(__file__).with_name("v5_requirements.txt")
    wheels, local_requirements = stage_url_wheels(app, requirements)
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1",
               PIP_CACHE_DIR=str(app / "verification/v5_upgrade_cache/pip"))
    certificate = system_root_certificate(app)
    if certificate is None:
        # Same semantics as install.ps1 (windows_certificates exits 3, the script then throws):
        # dropping --cert here would silently fall back to certifi's CA list, which is the known
        # failure behind a machine-local proxy root. There is no non-Windows path to keep open
        # either -- this function installs python.exe plus win_amd64/cu128 wheels -- so an empty
        # export is always a real problem and has to stop with its reason and next step.
        raise RootCertificateUnavailable(
            "Windows 根证书导出为空（verification/install/windows-roots.pem 没有一张证书）；"
            "此处不能改成去掉 --cert —— 那等于让 pip 回退到 certifi 自带 CA 列表，"
            "正是代理机上次 CERTIFICATE_VERIFY_FAILED 的已知成因。"
            "下一步：确认当前账户能读到 Windows 证书库（crypt32 与 ssl.enum_certificates 都为空通常是"
            "证书服务被裁剪／组策略限制），修好后重跑本步骤。")
    certificate_arguments = ["--cert", str(certificate)]
    # --timeout/--retries go on the command line because --isolated makes pip ignore every
    # PIP_* environment variable, the same reason --cache-dir is repeated there.
    # torch's bytes are staged first (resumable); pip only picks them up from disk here.
    install_torch(app, interpreter, stage_torch_wheels(app), certificate_arguments, env)
    pip_log = app / "verification/v5_pip_requirements.log"
    run_with_retry([str(interpreter), "-I", "-m", "pip", "--isolated", "install", "--no-warn-script-location",
                    "--timeout", "60", "--retries", "5",
                    "--cache-dir", str(app / "verification/v5_upgrade_cache/pip"),
                    "--log", str(pip_log),
                    *certificate_arguments,
                    "--report", str(app / "verification/v5_dependencies_report.json"),
                    *[str(wheel) for wheel in wheels], "-r", str(local_requirements)],
                   env=env, label="pip v5 requirements", evidence=pip_log)
    # Both reads below are local: the lock and the conflict check touch no network, so a
    # non-zero exit there is a real problem and must stop at once instead of being retried.
    freeze = subprocess.run([str(interpreter), "-I", "-m", "pip", "freeze", "--all"], env=env, capture_output=True, text=True, check=True)
    (app / "verification/v5_requirements_lock.txt").write_text(freeze.stdout, encoding="utf-8")
    check = subprocess.run([str(interpreter), "-I", "-m", "pip", "check"], env=env, capture_output=True, text=True)
    if check.returncode:
        raise ValueError("V5 dependency conflicts: " + check.stdout)
    location = interpreter.parent.parent
    manifest = read_json(location / "component_manifest.json", limit=MANIFEST_JSON_BYTES)
    manifest["runtime"] = {"python_version": "3.12.10", "python_zip_sha256": file_hash(app / "tool/.v5-staging/python-3.12.10-embed-amd64.zip"),
        "torch": "%s+%s" % (TORCH_VERSION, TORCH_BUILD), "torchaudio": "%s+%s" % (TORCH_VERSION, TORCH_BUILD),
        # A record of which pinned bytes pip installed, for diagnosis after the fact. Checking
        # them is deliberately not part of _v5_runtime(): that would mean re-hashing 3.05 GiB on
        # every read-only check, and the manifest's version pin already gates the step.
        "torch_wheels": {name: {"size": entry["size"], "sha256": entry["sha256"],
                               "staged": WHEEL_STAGING + "/" + name}
                         for name, entry in TORCH_WHEELS.items()},
        "transformers": "4.51.3",
        "dependency_lock_sha256": file_hash(app / "verification/v5_requirements_lock.txt"),
        "dependency_report": "verification/v5_dependencies_report.json", "flash_attention_installed": False,
        "utility_ffmpeg": "shared legacy runtime/ffmpeg.exe"}
    manifest["language_resources"] = {"manifest": "resources/language_resources_manifest.json",
        "sha256": file_hash(location / "resources/language_resources_manifest.json")}
    manifest["installed_bytes"] = sum(path.stat().st_size for path in location.rglob("*") if path.is_file())
    manifest["status"] = "runtime_installed"
    write_json(location / "component_manifest.json", manifest)
    log("dependencies_ready", runtime=str(interpreter), lock="verification/v5_requirements_lock.txt")


def main():
    from .application_paths import get_app_paths
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("source", "models", "runtime", "dependencies"))
    parser.add_argument("--app-root", type=Path, default=get_app_paths().app_root)
    parser.add_argument("--yes", action="store_true", help="确认通过统一安装器补齐四款模型及依赖")
    args = parser.parse_args()
    try:
        # Public repair entrypoints must obey the same profile and complete-model
        # contract as install.bat. Internal functions remain acquisition helpers
        # for installer-owned staging, not a second end-user installation path.
        from .setup_install import Installer
        if not args.yes:
            raise ValueError("V5组件通过统一安装器与 Pro Plus/V4 一起补齐；请运行 install.bat，或明确使用本命令 --yes。未下载或修改组件。")
        components = {"source": "v5_source", "models": "v5_models",
                      "runtime": "v5_runtime", "dependencies": "v5_runtime"}
        from .application_paths import ApplicationPaths
        with ApplicationPaths(args.app_root).process_environment():
            Installer(args.app_root.resolve(), components=[components[args.command]]).run()
    except (OSError, ValueError, RuntimeError, TransientNetworkError, RootCertificateUnavailable,
            subprocess.CalledProcessError) as exc:
        log("error", message=str(exc))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
