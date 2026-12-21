"""Immutable audited legacy source identities, shared by installer and tasks.

A manifest chooses a known identity; it never exempts files from verification.
Explicit baseline paths remain available for deterministic deployment fixtures.
"""
import ntpath
import re
from pathlib import Path, PurePosixPath

from .storage import MANIFEST_JSON_BYTES, file_hash, object_hash, read_json

LEGACY_BASELINE_NAMES = ("source_baseline.json", "source_baseline_legacy_original.json")
LEGACY_ORIGINAL_FINGERPRINT = "bb8138574526c7ab5726e098131ade2072acfca60082c3dfd1aae12647b08019"
LEGACY_ARCHIVE_FINGERPRINT = "133da9f79ec4d87d6a1f2a04c17cbff502d1e9ec7c12ba92e6170e8af2ba8b56"


def _document(path):
    document = read_json(path)
    files = document.get("files") if isinstance(document, dict) else None
    if not isinstance(files, dict) or not files:
        raise ValueError("源码基线清单为空或无效")
    for relative, digest in files.items():
        if (not isinstance(relative, str) or not relative or "\\" in relative
                or ntpath.isabs(relative) or ".." in PurePosixPath(relative).parts
                or not re.fullmatch(r"[a-f0-9]{64}", str(digest))):
            raise ValueError("源码基线包含无效相对路径或SHA-256")
    return document


def legacy_baselines(baseline_dir=None):
    directory = Path(baseline_dir) if baseline_dir is not None else Path(__file__).parent
    records = []
    for name in LEGACY_BASELINE_NAMES:
        path = directory / name
        if not path.is_file():
            if name == LEGACY_BASELINE_NAMES[0]:
                raise ValueError("已审计源码基线缺失：" + str(path))
            continue
        document = _document(path)
        if len(document["files"]) != 187:
            raise ValueError("旧版源码基线应包含187个已审计文件")
        records.append((path, document, object_hash(document["files"])))
    return records


def known_legacy_fingerprints(baseline_dir=None):
    values = {entry[2] for entry in legacy_baselines(baseline_dir)}
    if baseline_dir is None:
        from .gsv_profile import core_baselines
        values.update(entry[2] for entry in core_baselines())
    return values


def _verify(root, document):
    root = Path(root).resolve()
    for relative, digest in document["files"].items():
        target = (root / relative).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            raise ValueError("源码路径超出组件目录：" + relative)
        if not target.is_file() or file_hash(target) != digest:
            raise ValueError("源码基线校验失败：" + relative)


def select_baseline_path(root, baseline_dir=None, expected_fingerprint=None, verify=True):
    """Select one known legacy identity; verify all 187 files by default.

    Installed manifests bind to their recorded identity. An unmanifested import
    must fully match exactly one approved tree, never a per-file union.
    ``verify=False`` is metadata-only routing, not executable validation.
    """
    root = Path(root).resolve()
    if (root / "gsv_profile.json").is_file():
        from .gsv_profile import profile_baseline_path, verify_profile
        path = profile_baseline_path(root, "legacy", baseline_dir)
        doc = _document(path)
        if expected_fingerprint is not None and expected_fingerprint != object_hash(doc["files"]):
            raise ValueError("GSV裁剪组件与请求源码指纹不一致")
        if verify:
            verify_profile(root, "legacy", baseline_dir)
        return path
    records = legacy_baselines(baseline_dir)
    manifest_path = root.parent / "component_manifest.json"
    if manifest_path.is_file():
        manifest = read_json(manifest_path, limit=MANIFEST_JSON_BYTES)
        if not isinstance(manifest, dict) or manifest.get("component") != "gsv":
            raise ValueError("已有GSV组件清单无效")
        recorded = manifest.get("source_fingerprint")
        if expected_fingerprint is not None and expected_fingerprint != recorded:
            raise ValueError("GSV组件清单与请求源码指纹不一致")
        expected_fingerprint = recorded
        if not isinstance(expected_fingerprint, str):
            raise ValueError("已有GSV组件清单缺少源码指纹")
    if expected_fingerprint is not None:
        matches = [entry for entry in records if entry[2] == expected_fingerprint]
        if len(matches) != 1:
            raise ValueError("未知GSV源码指纹，需独立审计后才能使用")
        if verify:
            _verify(root, matches[0][1])
        return matches[0][0]
    if not verify:
        return records[0][0]
    matches, failures = [], []
    for path, document, fingerprint in records:
        try:
            _verify(root, document)
        except (OSError, ValueError) as exc:
            failures.append(str(exc))
        else:
            matches.append(path)
    if len(matches) != 1:
        raise ValueError("GSV源码未唯一匹配已审计基线；" + "; ".join(failures[:2]))
    return matches[0]


def verify_baseline(root, baseline_path=None, baseline_dir=None):
    if (Path(root) / "gsv_profile.json").is_file():
        from .gsv_profile import verify_profile
        kind = "v5" if read_json(Path(root) / "gsv_profile.json").get("kind") == "v5" else "legacy"
        directory = Path(baseline_path).parent if baseline_path is not None else baseline_dir
        result = verify_profile(root, kind, directory)
        if baseline_path is not None:
            from .gsv_profile import profile_baseline_path
            if Path(baseline_path).resolve() != profile_baseline_path(root, kind, directory).resolve():
                raise ValueError("显式基线与裁剪组件身份不一致")
        return result
    path = (Path(baseline_path) if baseline_path is not None else
            select_baseline_path(root, baseline_dir, verify=True))
    document = _document(path)
    if baseline_path is not None:
        _verify(root, document)
    return document, object_hash(document["files"]), file_hash(path)


def g2pw_profile(fingerprint):
    from .gsv_profile import upstream_fingerprint
    fingerprint = upstream_fingerprint(fingerprint)
    profiles = {LEGACY_ORIGINAL_FINGERPRINT: "original", LEGACY_ARCHIVE_FINGERPRINT: "archive"}
    try:
        return profiles[fingerprint]
    except KeyError:
        raise ValueError("未知G2PW源码身份，已阻止适配")
