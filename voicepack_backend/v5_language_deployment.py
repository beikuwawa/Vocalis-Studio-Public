"""Explicit, pinned language data setup. No model task invokes this module."""

import argparse
import hashlib
import io
import json
import os
import sys
import tempfile
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "voicepack_backend"

from . import source_selection
from .bundles import V5_BUNDLE, V5_COMMIT
from .language_resources import NLTK_ENG_IDENTITIES, NLTK_RESOURCE_REVISION
from .storage import (MANIFEST_JSON_BYTES, contained_path, file_hash, read_json,
                      retry_on_transient_handle, utc_now, write_json)
from .v5_deployment import download

RESOURCE = "averaged_perceptron_tagger_eng"
ARCHIVE_SIZE = 1539115
ARCHIVE_SHA256 = "6025f530624335c67d6547d44757b357b4e79bae030a0383e9887a92c1718f0b"
ARCHIVE_BLOB_SHA1 = "b792e19546a5711218a05f4029ef17c8d62cd839"
LICENSE_SIZE = 250
LICENSE_SHA256 = "9a847e79421639109d6408c8ea8d14658ba2724094e702418ff458ff9af32bbb"
LICENSE_BLOB_SHA1 = "c3949c6845fdbae283a94dfd00ba8be075aa7876"
ORIGIN = "https://raw.githubusercontent.com/nltk/nltk_data/" + NLTK_RESOURCE_REVISION + "/packages/taggers/" + RESOURCE
# GitHub raw does not answer from every network; jsDelivr serves the same pinned revision and is
# reachable where raw is not. Every candidate below claims the bytes named by ARCHIVE_SIZE/SHA256,
# so a mirror returning anything else is discarded before it can reach the bundle.
MIRROR = ("https://cdn.jsdelivr.net/gh/nltk/nltk_data@" + NLTK_RESOURCE_REVISION
          + "/packages/taggers/" + RESOURCE)
JSDELIVR_PATH = "gh/nltk/nltk_data@" + NLTK_RESOURCE_REVISION + "/packages/taggers/" + RESOURCE
# Measured here 2026-10-12: the two originals answer neither directly (connection reset) nor
# through the system proxy (502/timeout), while b-cdn and ghproxy serve the same pinned bytes
# directly in 1-2 s; testingcf and gcore were measured reachable the same way but each timed out
# once here. So the direct mirrors lead, and they lead without a proxy.
DIRECT_HOSTS = frozenset({"jsdelivr.b-cdn.net", "ghproxy.net", "testingcf.jsdelivr.net",
                          "gcore.jsdelivr.net"})
CANDIDATES = ("https://jsdelivr.b-cdn.net/" + JSDELIVR_PATH,
              "https://ghproxy.net/" + ORIGIN,
              "https://testingcf.jsdelivr.net/" + JSDELIVR_PATH,
              "https://gcore.jsdelivr.net/" + JSDELIVR_PATH,
              MIRROR, ORIGIN)
DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def open_source(request, timeout=20):
    """Direct for the no-proxy mirrors, system proxy for the two original sources.

    ProxyHandler fixes its proxy map when an opener is built, so a single opener cannot mix
    per-host policies; the decision is made per request instead. Nothing here touches the
    system, user or registry proxy configuration — it is process-local, like pip's --cert.

    A selection file names the channel per candidate and outranks the built-in host rule; with
    nothing active channel_for() is None and the host rule alone decides, as before.
    """
    channel = source_selection.channel_for(request.full_url)
    if urllib.parse.urlsplit(request.full_url).scheme != "https":
        raise ValueError("NLTK候选源仅允许 https：" + str(request.full_url))
    if channel is None:
        channel = "direct" if urllib.parse.urlsplit(request.full_url).hostname in DIRECT_HOSTS else "proxy"
    if channel == "direct":
        return DIRECT_OPENER.open(request, timeout=timeout)
    if channel == "pac":
        # Use the same discovery/cache and absent-PAC fallback as active_opener().
        from . import proxy_channels
        pac_open = proxy_channels.discover()
        if pac_open is not None:
            return pac_open(request, timeout=timeout)
    return urllib.request.urlopen(request, timeout=timeout)


def _git_blob(payload):
    return hashlib.sha1(b"blob " + str(len(payload)).encode("ascii") + b"\0" + payload).hexdigest()


def _validate_members(archive):
    """Use an exact allowlist; no extractall, path normalization or symlinks."""
    names = [info.filename for info in archive.infolist() if not info.is_dir()]
    allowed = {RESOURCE + "/" + name for name in NLTK_ENG_IDENTITIES}
    if len(names) != len(allowed) or set(names) != allowed:
        raise ValueError("NLTK资源ZIP成员集合无效；拒绝重复、额外或越界路径")
    for info in archive.infolist():
        if info.is_dir() and info.filename != RESOURCE + "/":
            raise ValueError("NLTK资源ZIP含未批准目录")
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise ValueError("NLTK资源ZIP不允许符号链接")
        if not info.is_dir() and info.file_size != NLTK_ENG_IDENTITIES[Path(info.filename).name][0]:
            raise ValueError("NLTK资源ZIP成员大小无效：" + info.filename)


def _archive_resources(payload):
    if (len(payload) != ARCHIVE_SIZE or hashlib.sha256(payload).hexdigest() != ARCHIVE_SHA256
            or _git_blob(payload) != ARCHIVE_BLOB_SHA1):
        raise ValueError("NLTK固定发布大小、SHA-256或Git blob校验失败")
    outputs = {}
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        _validate_members(archive)
        if archive.testzip() is not None:
            raise ValueError("NLTK资源ZIP CRC校验失败")
        for name, (size, digest) in NLTK_ENG_IDENTITIES.items():
            data = archive.read(RESOURCE + "/" + name)
            if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
                raise ValueError("NLTK固定JSON成员SHA校验失败：" + name)
            value = json.loads(data)
            expected = list if name.endswith("classes.json") else dict
            if not isinstance(value, expected) or not value:
                raise ValueError("NLTK JSON结构无效：" + name)
            if name.endswith("classes.json") and not all(isinstance(item, str) for item in value):
                raise ValueError("NLTK标签不是文本")
            outputs[name] = (data, len(value))
    return outputs


def _validate_existing(path, size, digest):
    if path.exists() and (not path.is_file() or path.stat().st_size != size or file_hash(path) != digest):
        raise ValueError("已有V5语言资源不符合固定发布，未覆盖：" + str(path))


def _publish(app_root, path, payload):
    path = contained_path(app_root, path)
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".language-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        # Windows rename fails if another setup has published the target（存在即失败，
        # 语义不变）；临时名 .language-* 原样保留，只对瞬时句柄拒绝重试。
        retry_on_transient_handle(lambda: temporary.rename(path))
    finally:
        if temporary is not None and temporary.exists():
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                # 清理被瞬时句柄占用不得盖掉发布换入的真实失败。
                pass


def deploy_language_resources(app_root, download_fn=None):
    """Deploy approved data and XML. Networking only occurs in explicit setup."""
    app = Path(app_root).resolve()
    bundle = contained_path(app, app / "tool/gsv/bundles" / V5_BUNDLE)
    component = read_json(bundle / "component_manifest.json", limit=MANIFEST_JSON_BYTES)
    if component.get("bundle_id") != V5_BUNDLE or component.get("commit") != V5_COMMIT:
        raise ValueError("固定官方V5源码尚未部署")
    output_dir = bundle / "resources/nltk_data/taggers" / RESOURCE
    for name, (size, digest) in NLTK_ENG_IDENTITIES.items():
        _validate_existing(contained_path(app, output_dir / name), size, digest)
    license_path = contained_path(app, bundle / "resources" / (RESOURCE + ".xml"))
    _validate_existing(license_path, LICENSE_SIZE, LICENSE_SHA256)
    manifest_path = bundle / "resources/language_resources_manifest.json"
    if manifest_path.is_file():
        existing = read_json(manifest_path)
        if (existing.get("schema_version") != 1 or existing.get("repository") != "nltk/nltk_data"
                or existing.get("bundle_id") != V5_BUNDLE or existing.get("revision") != NLTK_RESOURCE_REVISION
                or existing.get("archive_size") != ARCHIVE_SIZE or existing.get("archive_sha256") != ARCHIVE_SHA256
                or existing.get("git_blob_sha1") != ARCHIVE_BLOB_SHA1 or existing.get("resource") != RESOURCE):
            raise ValueError("已有语言资源清单属于另一发布，未覆盖")
        expected_members = {"resources/nltk_data/taggers/" + RESOURCE + "/" + name: (size, digest)
                            for name, (size, digest) in NLTK_ENG_IDENTITIES.items()}
        records = existing.get("files", {})
        if (not isinstance(records, dict) or set(records) != set(expected_members)
                or any(not isinstance(records[name], dict) or records[name].get("size") != size
                       or records[name].get("sha256") != digest for name, (size, digest) in expected_members.items())):
            raise ValueError("已有语言资源清单文件身份无效，未覆盖")
        expected_license = {"relative": license_path.relative_to(bundle).as_posix(), "size": LICENSE_SIZE,
                            "sha256": LICENSE_SHA256, "git_blob_sha1": LICENSE_BLOB_SHA1}
        if existing.get("license_metadata") is not None and existing["license_metadata"] != expected_license:
            raise ValueError("已有语言资源许可身份无效，未覆盖")
        if (existing.get("license_metadata") == expected_license and license_path.is_file()
                and all((output_dir / name).is_file() for name in NLTK_ENG_IDENTITIES)):
            return existing
    stage = contained_path(app, app / "tool/.v5-staging/language_resources")
    archive_path = stage / (RESOURCE + ".zip")
    xml_path = stage / (RESOURCE + ".xml")
    _validate_existing(archive_path, ARCHIVE_SIZE, ARCHIVE_SHA256)
    _validate_existing(xml_path, LICENSE_SIZE, LICENSE_SHA256)
    fetch = download_fn or download
    ordered = source_selection.reorder(CANDIDATES)
    archive_path = fetch([url + ".zip" for url in ordered], archive_path, ARCHIVE_SIZE,
                         ARCHIVE_SHA256, open_url=open_source)
    xml_path = fetch([url + ".xml" for url in ordered], xml_path, LICENSE_SIZE, LICENSE_SHA256,
                     open_url=open_source)
    archive_payload = Path(archive_path).read_bytes()
    outputs = _archive_resources(archive_payload)
    license_payload = Path(xml_path).read_bytes()
    if (len(license_payload) != LICENSE_SIZE or hashlib.sha256(license_payload).hexdigest() != LICENSE_SHA256
            or _git_blob(license_payload) != LICENSE_BLOB_SHA1):
        raise ValueError("NLTK固定许可XML校验失败")
    # 三重钉值锁的是传输完整性；解析面再收一道：NLTK 的许可文件从不携带 DTD，出现即
    # 构造物（实体扩展，billion laughs），解析前直接拒绝——与 air_voicepack._parse_xlsx_xml
    # 同一形态。钉值改签场景（上游发布换版）也会被这条拦下重新人工核验。
    if b"<!DOCTYPE" in license_payload.upper() or b"<!ENTITY" in license_payload.upper():
        raise ValueError("NLTK许可XML含 DTD/实体声明，与已核实发布不符")
    license_xml = ET.fromstring(license_payload)
    if license_xml.get("id") != RESOURCE or license_xml.get("license") != "MIT License":
        raise ValueError("NLTK许可元数据与已核实发布不符")
    records = {}
    for name, (payload, count) in outputs.items():
        target = output_dir / name
        _publish(app, target, payload)
        records[target.relative_to(bundle).as_posix()] = {"size": len(payload), "sha256": file_hash(target), "entries": count}
    _publish(app, license_path, license_payload)
    result = {"schema_version": 1, "bundle_id": V5_BUNDLE, "repository": "nltk/nltk_data",
              "revision": NLTK_RESOURCE_REVISION, "resource": RESOURCE, "origin": ORIGIN + ".zip",
              "archive_size": ARCHIVE_SIZE, "archive_sha256": ARCHIVE_SHA256,
              "git_blob_sha1": ARCHIVE_BLOB_SHA1, "files": records, "license": "MIT License",
              "license_source": ORIGIN + ".xml", "license_metadata": {
                  "relative": license_path.relative_to(bundle).as_posix(), "size": LICENSE_SIZE,
                  "sha256": LICENSE_SHA256, "git_blob_sha1": LICENSE_BLOB_SHA1}, "published_at": utc_now()}
    write_json(manifest_path, result)
    return result


def main():
    from .application_paths import get_app_paths
    parser = argparse.ArgumentParser(description="显式部署固定V5离线语言资源；不运行模型")
    parser.add_argument("--app-root", default=str(get_app_paths().app_root))
    args = parser.parse_args()
    print(json.dumps(deploy_language_resources(args.app_root), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
