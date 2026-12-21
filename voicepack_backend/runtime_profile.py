"""Pinned optional shared runtime; source bundle identities remain unchanged.

No ML imports or environment mutation here. An existing but invalid selection
is a hard error, never a request to fall back to the historical interpreter.
"""
from dataclasses import dataclass
import ntpath
import os
from pathlib import Path, PurePosixPath
import re

from .storage import MANIFEST_JSON_BYTES, file_hash, object_hash, read_json
from .runtime_diagnostics import count, span, timed

SELECTION_NAME = "runtime_selection.json"
BASELINE_PATH = Path(__file__).with_name("runtime_profile_baseline.json")
_cache = {}


def shared_root(root):
    root = Path(root).absolute()
    if root.name == "official-v5-a3035089" and root.parent.name == "bundles":
        root = root.parent.parent
    elif root.name == "cpufast-03706cc" and root.parent.name == "bundles":
        root = root.parent.parent
    return root


def _stat(path):
    value = path.stat()
    return value.st_size, value.st_mtime_ns


def _safe(root, relative):
    if (not isinstance(relative, str) or not relative or "\\" in relative
            or ":" in relative or ntpath.isabs(relative)
            or PurePosixPath(relative).as_posix() != relative
            or any(part in (".", "..") for part in relative.split("/"))):
        raise ValueError("统一运行环境含无效相对路径")
    path = root.joinpath(*relative.split("/"))
    for node in (path,) + tuple(path.parents):
        try:
            info = node.lstat()
        except FileNotFoundError:
            continue
        if node.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("统一运行环境拒绝链接或重解析点：" + str(node))
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("统一运行环境路径越界")
    return path


@dataclass(frozen=True)
class RuntimeProfile:
    directory: Path
    runtime_dir: Path
    python: Path
    resources: Path
    ffmpeg: Path
    ffprobe: Path
    profile_id: str
    fingerprint: str
    files: dict


@timed("runtime_profile.resolve")
def resolve_runtime(root):
    """Fast identity/critical-file gate; complete bytes are checked at deploy.

    File SHA results are reused only with identical size/mtime. The receipt and
    its complete inventory are pinned by the application baseline, not merely
    by another mutable file inside the installed component.
    """
    shared = shared_root(root)
    marker = shared / SELECTION_NAME
    if not marker.exists() and not marker.is_symlink():
        count("runtime_profile.resolve.no_selection", 1)
        return None
    try:
        if marker.is_symlink() or getattr(marker.lstat(), "st_file_attributes", 0) & 0x400:
            raise ValueError("统一运行环境选择记录不能是链接")
        selection = read_json(marker)
        profile_id = selection.get("profile_id")
        if not isinstance(profile_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", profile_id):
            raise ValueError("统一运行环境身份无效")
        if selection.get("schema_version") != 1 or selection.get("path") != "runtimes/" + profile_id:
            raise ValueError("统一运行环境选择记录版本或路径无效")
        directory = _safe(shared, selection["path"])
        manifest = _safe(directory, "profile.json")
        key = (str(shared), _stat(marker), _stat(manifest), _stat(BASELINE_PATH))
        saved = _cache.get(str(shared))
        if saved is not None and saved[0] == key:
            profile, critical = saved[1], saved[2]
            if all(_stat(path) == stamp for path, stamp in critical):
                count("runtime_profile.resolve.cache_hit", 1)
                return profile
        count("runtime_profile.resolve.cache_miss", 1)
        baseline = read_json(BASELINE_PATH)
        expected = baseline.get("profiles", {}).get(profile_id)
        if baseline.get("schema_version") != 1 or not isinstance(expected, dict):
            raise ValueError("未登记的统一运行环境，拒绝混合组件")
        document = read_json(manifest, limit=MANIFEST_JSON_BYTES)
        identity = document.get("identity")
        if not isinstance(identity, dict) or identity.get("profile_id") != profile_id or identity.get("schema_version") != 1:
            raise ValueError("统一运行环境清单身份无效")
        fingerprint = object_hash(identity)
        if fingerprint != expected.get("fingerprint") or fingerprint != selection.get("fingerprint"):
            raise ValueError("统一运行环境与应用固定基线不符")
        if identity.get("python") != "3.12.10" or identity.get("torch") != "2.7.1+cu128":
            raise ValueError("统一运行环境版本不是已验收组合")
        files = identity.get("files")
        if not isinstance(files, dict) or len(files) != expected.get("file_count") or not files:
            raise ValueError("统一运行环境文件清单不完整")
        # Validate inventory paths lexically once; opening every ancestor for
        # all ~40k files would block the GUI. Full reparse/byte checks belong
        # to deploy/explicit verification, not each property read.
        for relative, row in files.items():
            if (not isinstance(relative, str) or not relative.startswith(("runtime/", "resources/", "bin/"))
                    or "\\" in relative or ":" in relative or ".." in relative.split("/")
                    or PurePosixPath(relative).as_posix() != relative or not isinstance(row, dict)
                    or not isinstance(row.get("size"), int) or isinstance(row.get("size"), bool) or row["size"] < 0
                    or not re.fullmatch(r"[a-f0-9]{64}", str(row.get("sha256", "")))):
                raise ValueError("统一运行环境文件条目无效")
        count("runtime_profile.resolve.inventory_entries", len(files))
        profile = RuntimeProfile(directory, _safe(directory, "runtime"), _safe(directory, "runtime/python.exe"),
            _safe(directory, "resources"), _safe(directory, "bin/ffmpeg.exe"), _safe(directory, "bin/ffprobe.exe"),
            profile_id, fingerprint, files)
        critical = []
        for relative in ("runtime/python.exe", "runtime/python312.dll", "runtime/python312._pth"):
            path = _safe(directory, relative)
            row = files.get(relative)
            if not row or not path.is_file() or path.stat().st_size != row["size"] or file_hash(path) != row["sha256"]:
                raise ValueError("统一运行环境关键文件校验失败：" + relative)
            critical.append((path, _stat(path)))
        _cache[str(shared)] = (key, profile, critical)
        return profile
    except (OSError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError("统一运行环境不可用；未回退旧环境：%s" % exc) from exc


def snapshot_runtime(root):
    profile = resolve_runtime(root)
    return {"profile_id": profile.profile_id, "fingerprint": profile.fingerprint} if profile else {}


@timed("runtime_profile.resources")
def verify_resources(profile, *, hash_provider=None):
    """Task-side SHA gate for the small shared data/utility subset."""
    hasher = file_hash if hash_provider is None else hash_provider
    for relative, row in profile.files.items():
        if not relative.startswith(("resources/", "bin/")):
            continue
        count("runtime_profile.resources.files", 1)
        count("runtime_profile.resources.expected_hash_bytes", row["size"])
        path = _safe(profile.directory, relative)
        if not path.is_file() or path.stat().st_size != row["size"] or hasher(path) != row["sha256"]:
            raise ValueError("统一运行环境资源校验失败：" + relative)
    return True


@timed("runtime_profile.verify")
def verify_runtime(profile, full=False):
    """Explicit off-GUI verification; never repairs or installs anything."""
    actual = {}
    def walk(directory):
        for entry in os.scandir(directory):
            count("runtime_profile.inventory.entries", 1)
            info = entry.stat(follow_symlinks=False)
            if entry.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
                count("runtime_profile.inventory.reparse_rejections", 1)
                raise ValueError("统一运行环境中出现链接或重解析点")
            if entry.is_dir(follow_symlinks=False):
                count("runtime_profile.inventory.directories", 1)
                walk(Path(entry.path))
            elif entry.is_file(follow_symlinks=False):
                count("runtime_profile.inventory.files", 1)
                relative = Path(entry.path).relative_to(profile.directory).as_posix()
                actual[relative] = (info.st_size, info.st_mtime_ns)
    with span("runtime_profile.inventory_walk"):
        for prefix in ("runtime", "resources", "bin"):
            walk(_safe(profile.directory, prefix))
    with span("runtime_profile.inventory_set_compare"):
        missing = set(profile.files) - set(actual)
        extra = set(actual) - set(profile.files)
        if missing or extra:
            details = (["缺失：" + name for name in sorted(missing)[:3]] +
                       ["额外：" + name for name in sorted(extra)[:3]])
            raise ValueError("统一运行环境包含未知或缺失文件（缺失%d，额外%d）；未忽略任何文件。%s" %
                             (len(missing), len(extra), "；".join(details)))
    with span("runtime_profile.metadata_validation"):
        for relative, row in profile.files.items():
            count("runtime_profile.metadata.files", 1)
            size, mtime = actual[relative]
            if size != row["size"]:
                raise ValueError("统一运行环境文件大小已改变：" + relative)
            # Deploy independently rereads every target SHA. Task-side metadata
            # changes require byte verification; unchanged warm files do not incur
            # another multi-GB hash. Loaded resident modules have their own gate.
            if full or row.get("mtime_ns") != mtime:
                count("runtime_profile.metadata.hash_candidates", 1)
                count("runtime_profile.metadata.expected_hash_bytes", row["size"])
                if file_hash(profile.directory / relative) != row["sha256"]:
                    raise ValueError("统一运行环境文件校验失败：" + relative)
    verify_resources(profile)
    return snapshot_runtime(shared_root(profile.directory.parent.parent))


def validate_request_runtime(request, root):
    actual = snapshot_runtime(root)
    frozen = request.get("runtime_profile") or {}
    if frozen and frozen != actual:
        raise ValueError("已冻结任务的运行环境已变化，请重新提交；未回退旧环境")
    return actual
