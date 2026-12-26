"""Pinned export-only FFmpeg deployment (standard library, Python 3.9+).

Does not replace the GSV binary or use PATH. Downloads remain unpublished until
their release checksum, ZIP members and executable capabilities are verified.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "voicepack_backend"

from . import source_selection
from . import storage
from .storage import file_hash, read_json, utc_now, write_json
from .tool_paths import ToolPaths


VERSION = "9.0.2"
SOURCE_COMMIT = "946fcce07b"
RELEASE_DATE = "2026-09-19"
BUILD_PAGE = "https://www.gyan.dev/ffmpeg/builds/"
ARCHIVE_URL = BUILD_PAGE + "packages/ffmpeg-9.0.2-essentials_build.zip"
# The build page is this release's own source, but on some networks it delivers the asset at a
# few KB/s and has been observed to stall outright (measured 13 KB/s against 1.6 MB/s for the
# same bytes elsewhere). The identical asset is published on GitHub Releases, so that is tried
# first and the build page stays as the fallback. ARCHIVE_SHA256 still decides which bytes may
# be published, so a source serving anything else is discarded either way.
ARCHIVE_URLS = (("https://github.com/GyanD/codexffmpeg/releases/download/" + VERSION
                 + "/ffmpeg-" + VERSION + "-essentials_build.zip"), ARCHIVE_URL)
ARCHIVE_SHA256 = "60f467265b1e312373dbcd92200c2618a74850f98d3d078e94296bb3fa2047ba"
# Records where the release publishes its own digest, kept for provenance. ARCHIVE_SHA256 above is
# the authority and this URL is never requested, so a digest served there cannot steer a download.
CHECKSUM_URL = ARCHIVE_URL + ".sha256"


class FFmpegDeploymentError(ValueError):
    pass


def _emit(progress, phase, **details):
    if progress:
        progress(dict(details, phase=phase))


def _verify_staged(partial, sha256):
    """Judge one staged archive; nothing may be published before both checks pass."""
    actual = file_hash(partial)
    if actual != sha256:
        raise FFmpegDeploymentError("ZIP SHA-256 不匹配（%s）；未发布" % actual)
    if not zipfile.is_zipfile(partial):
        raise FFmpegDeploymentError("下载内容不是有效 ZIP；未发布")


def download_archive(destination, *, url=ARCHIVE_URL, candidates=ARCHIVE_URLS, sha256=ARCHIVE_SHA256,
                     opener=None, progress=None, timeout=20, on_origin=None):
    """Resume one pinned archive; candidates are transports for the same pinned bytes.

    The first candidate whose bytes verify is used and an interrupted transfer resumes on the next,
    because every candidate must produce a file whose SHA-256 is the pinned one before anything
    is published. `url` only anchors the resume receipt, so it stays the release's own source.

    Verification runs per candidate, so bad bytes are emptied and re-downloaded from the next
    candidate instead of being published or handed on as a resume offset; a file that is merely
    unfinished keeps its offset. `on_origin` sees the candidate that carried the published bytes.

    A selection file re-orders the candidates and names their channel; with nothing active
    reorder() keeps this list and active_opener() stays out of the way, so the request goes
    through urllib.request.urlopen exactly as before.
    """
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    opener = opener or source_selection.active_opener() or urllib.request.urlopen
    if destination.exists():
        if file_hash(destination) == sha256:
            if not zipfile.is_zipfile(destination):
                raise FFmpegDeploymentError("缓存内容不是有效 ZIP；未使用")
            return destination
        raise FFmpegDeploymentError("已缓存 ZIP 的 SHA-256 不匹配；未覆盖：" + str(destination))
    partial = destination.with_name(destination.name + ".part")
    receipt = destination.with_name(destination.name + ".part.json")
    identity = {"url": url, "sha256": sha256}
    prior = None
    if receipt.exists():
        try:
            prior = read_json(receipt)
        except (OSError, ValueError):
            prior = None  # An unparsable receipt vouches for nothing (same rule as deployment.py).
        if not isinstance(prior, dict):
            # Corrupt or non-object receipt: staged bytes under it belong to an unknown release and
            # may not be resumed...
            if partial.exists():
                raise FFmpegDeploymentError("暂存下载属于另一发布修订；未续传")
            # ...but with nothing staged only the receipt itself is at fault, and it is re-issued below.
            prior = None
        elif any(prior.get(key) != value for key, value in identity.items()):
            raise FFmpegDeploymentError("暂存下载属于另一发布修订；未续传")
    elif partial.exists():
        raise FFmpegDeploymentError("暂存文件没有来源记录；未将未知内容续传")
    # An interrupted run recorded the whole size, so a staged file of at least that size whose digest
    # is wrong has been proven bad rather than merely unfinished. Carry that size through the
    # re-issue below: one crash between this write and the first chunk is enough to strand a
    # proven-full file with no bound at all, so the receipt may not drop it. Any length a candidate
    # claims during this run widens the bound too, always upwards — a claim can be a proxy lying.
    known_total = (prior.get("total_bytes") if isinstance(prior, dict)
                   and isinstance(prior.get("total_bytes"), int) else None)
    receipt_fields = dict(identity, updated_at=utc_now())
    if known_total is not None:
        receipt_fields["total_bytes"] = known_total
    write_json(receipt, receipt_fields)
    order = []
    for candidate in tuple(source_selection.reorder(candidates or ())) + (url,):
        if candidate and candidate not in order:
            order.append(candidate)
    headers = {"User-Agent": "Vocalis-Studio-component-deploy/1", "Accept-Encoding": "identity"}
    failures = []
    staged = (None, None)  # cached (offset, digest): one whole-file hash per staged length, not per candidate
    for candidate in order:
        offset = partial.stat().st_size if partial.exists() else 0
        if offset:
            if staged[0] != offset:
                staged = (offset, file_hash(partial))
            if staged[1] == sha256:
                # A complete partial can be recovered without another network request.
                if not zipfile.is_zipfile(partial):
                    raise FFmpegDeploymentError("暂存内容不是有效 ZIP；未发布")
                storage.retry_on_transient_handle(lambda: os.replace(str(partial), str(destination)))  # 只重试换入，.part 命名与收据不动
                receipt.unlink(missing_ok=True)
                return destination
            if known_total is not None and offset >= known_total:
                # All of the pinned bytes are staged yet verify wrong. Resuming is pointless and a
                # Range starting at the full length usually earns a 416, which would leave these
                # bytes in place for every later run, so empty the file and restart it here. The
                # bound may come from the receipt or from any candidate's own claim this run; a
                # file that merely trails behind every known claim is unfinished and keeps its offset.
                # The file itself stays: it is still the receipt-bound staging slot for this release.
                partial.write_bytes(b"")
                offset = 0
        attempt = dict(headers)
        if offset:
            attempt["Range"] = "bytes=%d-" % offset
        request = urllib.request.Request(candidate, headers=attempt)
        try:
            with opener(request, timeout=timeout) as response:
                status = getattr(response, "status", None) or response.getcode()
                if status not in (200, 206):
                    raise FFmpegDeploymentError("下载 HTTP 状态：%s" % status)
                if response.headers.get("Content-Encoding", "identity").lower() not in ("", "identity"):
                    raise FFmpegDeploymentError("下载响应带压缩编码，无法按字节校验续传")
                if status == 206:
                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                    if not match or int(match.group(1)) != offset:
                        raise FFmpegDeploymentError("服务器续传范围不匹配；未写入响应")
                    total = int(match.group(3))
                    mode = "ab"
                else:
                    # A server may ignore Range. Restart only our unpublished file.
                    offset = 0
                    total = int(response.headers["Content-Length"]) if response.headers.get("Content-Length") else None
                    mode = "wb"
                if isinstance(total, int) and (known_total is None or total > known_total):
                    known_total = total
                receipt_fields = dict(identity, updated_at=utc_now())
                if total is not None:
                    receipt_fields["total_bytes"] = total
                elif known_total is not None:
                    receipt_fields["total_bytes"] = known_total
                write_json(receipt, receipt_fields)
                with partial.open(mode) as outgoing:
                    completed = offset
                    for chunk in iter(lambda: response.read(1024 * 1024), b""):
                        outgoing.write(chunk)
                        completed += len(chunk)
                        if total is not None and completed > total:
                            # The source lied about its length; keep every byte written so far, the
                            # way an interrupted download keeps them, but refuse to trust the claim.
                            raise FFmpegDeploymentError("响应超出声明大小：%d / %d 字节；保留 .part 可续传"
                                                        % (completed, total))
                        _emit(progress, "download", completed_bytes=completed, total_bytes=total)
                    outgoing.flush()
                    os.fsync(outgoing.fileno())
                if total is not None and partial.stat().st_size != total:
                    raise FFmpegDeploymentError("下载不完整：%d / %d 字节；保留 .part 可续传" % (partial.stat().st_size, total))
        except urllib.error.HTTPError as exc:
            failures.append("%s: %s" % (candidate, exc))
            if offset and exc.code == 416:
                # A proxy that claims Range support answers our full-length probe with a 416 on every
                # run; without this the proven-bad slot would outlive all candidates forever. Only a
                # 416 against our own Range empties it, every other status keeps the bytes untouched.
                partial.write_bytes(b"")
            continue  # Bytes nobody has judged yet stay staged: the next candidate resumes them.
        except (OSError, urllib.error.URLError, FFmpegDeploymentError) as exc:
            failures.append("%s: %s" % (candidate, exc))
            continue  # Bytes nobody has judged yet stay staged: the next candidate resumes them.
        try:
            _verify_staged(partial, sha256)
        except FFmpegDeploymentError as exc:
            partial.write_bytes(b"")  # Proven wrong: no later candidate may resume these bytes.
            failures.append("%s: %s" % (candidate, exc))
            continue
        storage.retry_on_transient_handle(lambda: os.replace(str(partial), str(destination)))  # 只重试换入，.part 与 .part.json 收据保持原样
        receipt.unlink(missing_ok=True)  # A published archive has nothing left to resume.
        if on_origin:
            on_origin(candidate)
        return destination
    raise FFmpegDeploymentError("所有来源都未能下载完成；保留暂存可重试：" + " | ".join(failures))


def _run(executable, arguments):
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    result = subprocess.run([str(executable)] + list(arguments), stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            timeout=30, creationflags=flags, check=False)
    text = result.stdout.decode("utf-8", errors="replace")
    if result.returncode:
        raise FFmpegDeploymentError("组件检查失败：%s\n%s" % (arguments, text[-4000:]))
    return text


def verify_capabilities(root):
    root = Path(root)
    ffmpeg, ffprobe = root / "ffmpeg.exe", root / "ffprobe.exe"
    version, probe_version = _run(ffmpeg, ["-version"]), _run(ffprobe, ["-version"])
    if not re.search(r"^ffmpeg version " + re.escape(VERSION) + r"(?:-|\s)", version):
        raise FFmpegDeploymentError("FFmpeg 版本不是固定的 " + VERSION)
    if not re.search(r"^ffprobe version " + re.escape(VERSION) + r"(?:-|\s)", probe_version):
        raise FFmpegDeploymentError("FFprobe 版本不是固定的 " + VERSION)
    filters = _run(ffmpeg, ["-hide_banner", "-filters"])
    missing = [name for name in ("loudnorm", "ebur128", "aresample", "aformat", "astats")
               if not re.search(r"\b" + name + r"\b", filters)]
    if missing:
        raise FFmpegDeploymentError("缺少导出滤镜：" + ", ".join(missing))
    encoders = _run(ffmpeg, ["-hide_banner", "-encoders"])
    from .pcm_wav import WIDTHS
    missing = [name for name in WIDTHS if not re.search(r"\b" + name + r"\b", encoders)]
    if missing:
        raise FFmpegDeploymentError("缺少 WAV 编码器：" + ", ".join(missing))
    loudnorm = _run(ffmpeg, ["-hide_banner", "-h", "filter=loudnorm"])
    lra = re.search(r"^\s+LRA\s+.*?\(from ([\d.]+) to ([\d.]+)\)", loudnorm, re.MULTILINE)
    if not lra:
        raise FFmpegDeploymentError("无法核验 loudnorm LRA 范围")
    return {"ffmpeg_version": version.splitlines()[0], "ffprobe_version": probe_version.splitlines()[0],
            "configuration": next((line for line in version.splitlines() if line.startswith("configuration:")), ""),
            "filters": ["loudnorm", "ebur128", "aresample", "aformat", "astats"],
            "encoder": "pcm_s16le", "encoders": list(WIDTHS), "lra_range": [float(lra.group(1)), float(lra.group(2))],
            "loudnorm_help": loudnorm, "verified_at": utc_now()}


def _extract_selected(archive, target):
    """Extract only binaries and license/readme, with archive path validation."""
    selected = {}
    with zipfile.ZipFile(archive) as bundle:
        for info in bundle.infolist():
            name = info.filename.replace("\\", "/")
            path = Path(name)
            if name.startswith("/") or ".." in path.parts or ":" in name:
                raise FFmpegDeploymentError("ZIP 包含越界路径")
            if info.is_dir():
                continue
            lowered = path.name.lower()
            if lowered in ("ffmpeg.exe", "ffprobe.exe", "license", "license.txt", "readme.txt", "readme.md"):
                output_name = {"license": "LICENSE.txt", "license.txt": "LICENSE.txt",
                               "readme.txt": "README.txt", "readme.md": "README.md"}.get(lowered, lowered)
                if output_name in selected:
                    raise FFmpegDeploymentError("ZIP 中有重名组件：" + output_name)
                selected[output_name] = info
        if not {"ffmpeg.exe", "ffprobe.exe", "LICENSE.txt"}.issubset(selected):
            raise FFmpegDeploymentError("ZIP 缺少可执行文件或许可")
        for output_name, info in selected.items():
            output = target / output_name
            with bundle.open(info) as incoming, output.open("wb") as outgoing:
                shutil.copyfileobj(incoming, outgoing, 1024 * 1024)
            if output.stat().st_size != info.file_size:
                raise FFmpegDeploymentError("ZIP 成员解压不完整：" + output_name)
    return {name: {"size_bytes": (target / name).stat().st_size,
                   "sha256": file_hash(target / name), "archive_member": info.filename}
            for name, info in selected.items()}


def _deploy_unlocked(app_root=None, progress=None):
    paths = ToolPaths(app_root)
    target = paths.export_ffmpeg_dir
    receipt = target / "component_manifest.json"
    if target.exists():
        if not receipt.is_file():
            raise FFmpegDeploymentError("正式目录没有组件清单；未覆盖未知目录")
        manifest = read_json(receipt)
        if manifest.get("archive_sha256") != ARCHIVE_SHA256 or manifest.get("component") != "export_ffmpeg":
            raise FFmpegDeploymentError("已发布目录不属于本次固定组件；未覆盖")
        for name, item in manifest["files"].items():
            path = target / name
            if path.parent != target or not path.is_file() or file_hash(path) != item["sha256"]:
                raise FFmpegDeploymentError("已发布组件校验失败：" + name)
        verify_capabilities(target)
        return manifest
    stage = paths.tool_dir / ".ffmpeg-staging"
    stage.mkdir(parents=True, exist_ok=True)
    served = []  # only the candidate that carried the pinned bytes, kept for the manifest

    archive = download_archive(stage / ("ffmpeg-%s-essentials.zip" % VERSION), progress=progress,
                               on_origin=served.append)
    payload = stage / "payload"
    payload.mkdir(exist_ok=True)
    allowed = {"ffmpeg.exe", "ffprobe.exe", "LICENSE.txt", "README.txt", "README.md", "component_manifest.json"}
    if any(not path.is_file() or path.name not in allowed for path in payload.iterdir()):
        raise FFmpegDeploymentError("暂存组件目录包含未知内容；未覆盖或发布")
    _emit(progress, "extract")
    files = _extract_selected(archive, payload)
    _emit(progress, "verify")
    capabilities = verify_capabilities(payload)
    manifest = {"schema_version": 1, "component": "export_ffmpeg", "version": VERSION,
                "release_date": RELEASE_DATE, "source_commit": SOURCE_COMMIT, "build_page": BUILD_PAGE,
                # The candidate that actually carried the pinned bytes. A staging cache hit publishes
                # no candidate in this run, so the release's own page stays the recorded anchor.
                "archive_url": served[0] if served else ARCHIVE_URL, "archive_sha256_url": CHECKSUM_URL,
                "archive_sha256": ARCHIVE_SHA256, "archive_size_bytes": archive.stat().st_size,
                "files": files, "deployed_payload_bytes": sum(item["size_bytes"] for item in files.values()),
                "license": "GPLv3 (Gyan static Essentials build); see LICENSE.txt and build/source links",
                "source_url": "https://github.com/FFmpeg/FFmpeg/commit/" + SOURCE_COMMIT,
                "purpose": "audio export and export-effects preview only; GSV/ASR unchanged",
                "capabilities": capabilities, "verified_at": utc_now(), "status": "verified"}
    write_json(payload / "component_manifest.json", manifest)
    # payload→target 的发布会被杀软/索引器的瞬时句柄打断（WinError 5/32，本机全量测试
    # 实测过一次）；短暂退避重试，其他错误立即抛出。语义仍是 rename：目标存在即失败。
    target.parent.mkdir(parents=True, exist_ok=True)
    storage.retry_on_transient_handle(lambda: os.rename(str(payload), str(target)))
    manifest["status"] = "published"
    manifest["published_at"] = utc_now()
    write_json(receipt, manifest)
    _emit(progress, "published", path=str(target))
    return manifest


def deploy(app_root=None, progress=None):
    # Reuse the application-owned component deployment lock, including its
    # Windows crash-safe OS lock, rather than allowing two resumptions to race.
    # Which candidate carried the bytes is recorded in the manifest through the download's own
    # origin callback; no caller of deploy() has ever consumed an origin argument.
    from .deployment import _lock
    with _lock(ToolPaths(app_root).tool_dir):
        return _deploy_unlocked(app_root, progress)


def main():
    parser = argparse.ArgumentParser(description="Deploy checksum-pinned export-only FFmpeg")
    parser.add_argument("--app-root", type=Path)
    arguments = parser.parse_args()
    def report(value):
        print(json.dumps(value, ensure_ascii=False), flush=True)
    try:
        manifest = deploy(arguments.app_root, report)
        report({"phase": "result", "manifest": manifest})
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        report({"phase": "error", "error": str(exc)})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
