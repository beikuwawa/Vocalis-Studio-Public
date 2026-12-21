"""Pinned shared assets for the explicit installer, never a model-task fallback.

Only Python's standard library is used. Checks are offline and read-only;
installation reuses the existing resumable downloader and refuses to replace
unknown files. G2PW/OpenJTalk member hashes are the project's already verified
legacy component baseline; archive hashes are the fixed upstream LFS hashes.
"""

import hashlib
import json
import os
import shutil
import stat
import subprocess
import tarfile
import uuid
import zipfile
from pathlib import Path, PurePosixPath

from .deployment import hf_urls
from .storage import (MANIFEST_JSON_BYTES, file_hash, object_hash, read_json,
                      retry_on_transient_handle, utc_now, write_json)
from .v5_deployment import download, download_origin


MODEL_REPO = "lj1995/GPT-SoVITS"
MODEL_REVISION = "8f8857563c040d542de108a2c18b0425abd6c9c5"
RESOURCE_REPO = "XXXXRT/GPT-SoVITS-Pretrained"
RESOURCE_REVISION = "0c47645e02a7bc3688d7b263b0042c81e3cd82cd"
SEVEN_ZIP_RELEASE = "https://github.com/ip7z/7zip/releases/tag/25.01"
SEVEN_ZIP_FILES = {
    "7zr.exe": (601088, "27cbe3d5804ad09e90bbcaa916da0d5c3b0be9462d0e0fb6cb54be5ed9030875"),
    "7z2501-extra.7z": (1636158, "cd3cf38085c2cc6839cf72716dafb3175ae425f4fd34faafc6c0b64d618d307f"),
}
# Extracted from the SHA-verified official extra archive in isolated validation.
SEVEN_ZIP_EXECUTABLE = {"size": 1334784,
                        "sha256": "574bb90d17732f3cc4145fd4ba12d8f29b9d63400881c0e6fe3110c88b0485de"}

# Retained model family and shared frontends at the pinned model revision.
# Removed version-exclusive weights are never candidates for install or repair.
# Non-LFS objects are validated with Git's blob framing, not raw SHA-1.
MODEL_FILES = {
    "s1v3.ckpt": {"size": 155284856, "sha256": "87133414860ea14ff6620c483a3db5ed07b44be42e2c3fcdad65523a729a745a"},
    # Pro Plus discriminator is required for its native SoVITS training. V4 is
    # LoRA-based: keep its real G/vocoder pair, do not invent an s2Dv4 weight.
    # Identities were cross-checked against the audited pinned Windows component.
    "v2Pro/s2Gv2ProPlus.pth": {"size": 200125741, "sha256": "d42a22bbbf65fb2bbdd45ad6a66841156977db45c7aabe0a6992ff378d9c7d3b"},
    "v2Pro/s2Dv2ProPlus.pth": {"size": 126432639, "sha256": "635cd84bf6f7f9b8d41c88c7106f81d782c794c61f931845214ea037b0c5bef2"},
    "gsv-v4-pretrained/s2Gv4.pth": {"size": 769025545, "sha256": "906fe22f48c3e037a389df291d4d32a9414e15dbb8f9628643e83aaced109ea4"},
    "gsv-v4-pretrained/vocoder.pth": {"size": 57781109, "sha256": "4d611913df7b12d49e8976c944558d2d096816365edfc6c35a9e85b67dd14ed9"},
    "sv/pretrained_eres2netv2w24s4ep4.ckpt": {"size": 107528697, "sha256": "4f5a0bf73c61eb41b174e1bb54e7ee3c83233892be8e0af1f187024e8e581a35"},
    "chinese-roberta-wwm-ext-large/config.json": {"size": 963, "git_blob": "3ae58d7f0734373bb28d3b6b9d6858b34f600b4a"},
    "chinese-roberta-wwm-ext-large/tokenizer.json": {"size": 268962, "git_blob": "9e77beb20869ea3b7850166fbc8cc7734662a017"},
    "chinese-roberta-wwm-ext-large/pytorch_model.bin": {"size": 651225145, "sha256": "e53a693acc59ace251d143d068096ae0d7b79e4b1b503fa84c9dcf576448c1d8"},
    "chinese-hubert-base/config.json": {"size": 1449, "git_blob": "0bb839d4b0cd2ad41cb13c6500fd660800aaefdf"},
    "chinese-hubert-base/preprocessor_config.json": {"size": 212, "git_blob": "409547bbb99588f69a603019a707505610fa38d3"},
    "chinese-hubert-base/pytorch_model.bin": {"size": 188811417, "sha256": "24164f129c66499d1346e2aa55f183250c223161ec2770c0da3d3b08cf432d3c"},
}
G2PW_FILES = {
    "g2pW.onnx": {"size": 635212732, "sha256": "2eb3c71fd95117b2e1abef8d2d0cd78aae894bbe7f0fac105ddc9c32ce63cbd0"},
    "config.py": {"size": 347, "sha256": "b6154e494355d14a8d2c8a38d07720f77b34479e26aab21a5f63495ae904da76"},
    "POLYPHONIC_CHARS.txt": {"size": 102444, "sha256": "cc7e5a3eb377e3289af5e3a6be7505ac11a0d21422f80cfbf161059798f8671b"},
    "MONOPHONIC_CHARS.txt": {"size": 120744, "sha256": "fe7ed53098648441a94f414ed5fd3395789d1dceb98dc1e584489c2d43036b69"},
    "bopomofo_to_pinyin_wo_tune_dict.json": {"size": 7739, "sha256": "0fe90e26be7653023772b3ad2d08952961bbf295fb39ba685c7172d3d9769f52"},
    "char_bopomofo_dict.json": {"size": 1851143, "sha256": "4832fb6a553a9c5ee0c18b5cb698ce0acc312f324ee77ee61c340266d228184d"},
}
OPEN_JTALK_FILES = {
    "sys.dic": {"size": 103073776, "sha256": "ca57d9029691a70a5dfb99afc2844180256161d7130da65b1a867510e129b9a6"},
    "unk.dic": {"size": 5690, "sha256": "ce97851ecda075914fa3ffe7294a1ab34ee4f6d56ba6bf9197d74143b5dffbfe"},
    "char.bin": {"size": 262496, "sha256": "888ee94c5a8a7a26d24ab3f1b7155441351954fd51ea06b4a2f78bd742492b2f"},
    "matrix.bin": {"size": 3792262, "sha256": "62fd16b4f64c851d5dc352ef0d5740c5fc83ddc7c203b2b0b1fc5271969a14ce"},
    "COPYING": {"size": 5865, "sha256": "f4eca42ebd930e2c6e57fca58319d989bebcd1510cb7714b149c50f5425135ea"},
}
ARCHIVES = {
    "g2pw": {"name": "G2PWModel.zip", "size": 588856634,
             "sha256": "46292be0374a49308069233cd5c147ae4c41806558e4781a2467a31a4d8099da",
             "relative": "GPT_SoVITS/text/G2PWModel", "files": G2PW_FILES},
    "open_jtalk": {"name": "open_jtalk_dic_utf_8-1.11.tar.gz", "size": 23646843,
                   "sha256": "fe6ba0e43542cef98339abdffd903e062008ea170b04e7e2a35da805902f382a",
                   "relative": "runtime/Lib/site-packages/pyopenjtalk/open_jtalk_dic_utf_8-1.11",
                   "files": OPEN_JTALK_FILES},
}


class AssetError(ValueError):
    pass


def _notify(progress, phase, **details):
    if progress:
        progress(dict(phase=phase, **details))


def _safe_relative(value):
    value = str(value)
    path = PurePosixPath(value)
    if (not value or "\\" in value or ":" in value or path.is_absolute()
            or any(part in ("", ".", "..") for part in value.split("/"))):
        raise AssetError("拒绝不安全资源路径：" + value)
    # Windows strips trailing spaces/dots and treats DOS device names specially.
    reserved = {"CON", "PRN", "AUX", "NUL"} | {"COM%d" % i for i in range(1, 10)} | {"LPT%d" % i for i in range(1, 10)}
    for part in path.parts:
        if (part[-1:] in (" ", ".") or part.split(".")[0].upper() in reserved
                or any(char in '<>"|?*' or ord(char) < 32 for char in part)):
            raise AssetError("拒绝Windows特殊资源路径：" + value)
    return path


def _under(root, relative):
    root = Path(root).resolve()
    relative = _safe_relative(relative)
    target = root.joinpath(*relative.parts)
    try:
        target.resolve().relative_to(root)
    except ValueError:
        raise AssetError("资源路径超出暂存或组件目录：" + str(target))
    for candidate in (target, *target.parents):
        if candidate == root:
            break
        if candidate.is_symlink():
            raise AssetError("资源路径含符号链接：" + str(candidate))
    return target


def _git_blob(path):
    path = Path(path)
    digest = hashlib.sha1(b"blob " + str(path.stat().st_size).encode("ascii") + b"\0")
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _file_check(path, identity):
    path = Path(path)
    if not path.exists():
        return "missing", "缺少文件"
    if not path.is_file() or path.is_symlink():
        return "conflict", "不是普通文件"
    if path.stat().st_size != identity["size"]:
        return "conflict", "大小与固定发布不符"
    if identity.get("sha256") and file_hash(path) != identity["sha256"]:
        return "conflict", "SHA-256与固定资源基线不符"
    if identity.get("git_blob") and _git_blob(path) != identity["git_blob"]:
        return "conflict", "Git blob与固定发布不符"
    if path.suffix.lower() == ".json":
        try:
            def invalid_constant(value):
                raise ValueError("JSON含非有限值：" + value)
            with path.open("r", encoding="utf-8") as stream:
                payload = json.load(stream, parse_constant=invalid_constant)
            if not isinstance(payload, (dict, list)):
                return "conflict", "JSON不是对象或数组"
        except (ValueError, UnicodeError) as exc:
            return "conflict", "JSON无效：" + str(exc)
    return "verified", ""


def _groups():
    return [("shared_models", "GPT_SoVITS/pretrained_models", MODEL_FILES)] + [
        (name, entry["relative"], entry["files"]) for name, entry in ARCHIVES.items()]


def check_shared_assets(app):
    """Return an offline report. No network, subprocess, mkdir, or writes."""
    report = {"complete": True, "resources": {}, "missing": [], "conflicts": []}
    try:
        shared = _under(Path(app).resolve(), "tool/gsv")
    except (AssetError, OSError) as exc:
        report["complete"] = False
        report["conflicts"].append({"relative": "tool/gsv", "status": "conflict", "reason": str(exc)})
        return report
    for group, folder, identities in _groups():
        entries = {}
        for name, identity in identities.items():
            relative = folder + "/" + name
            try:
                path = _under(shared, relative)
                status, reason = _file_check(path, identity)
            except (AssetError, OSError) as exc:
                status, reason = "conflict", str(exc)
            entry = {"relative": relative, "status": status, "reason": reason, "expected": identity}
            entries[name] = entry
            if status != "verified":
                report["complete"] = False
                report["missing" if status == "missing" else "conflicts"].append(entry)
        report["resources"][group] = entries
    return report


def _require(path, identity):
    status, reason = _file_check(path, identity)
    if status != "verified":
        raise AssetError("资源校验失败：%s（%s）" % (path, reason))


def _publish_missing(staged, destination):
    """Publish verified bytes without a replace operation, even under races."""
    staged, destination = Path(staged), Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(str(staged), str(destination))
    except FileExistsError:
        if not destination.is_file() or file_hash(staged) != file_hash(destination):
            raise AssetError("发布竞争：目标已存在且内容不同，保留原文件：" + str(destination))
        return
    except OSError:
        # Windows rename refuses an existing target. POSIX rename would silently
        # replace it; never use that fallback outside Windows.
        if os.name != "nt":
            raise
        try:
            os.rename(str(staged), str(destination))
        except FileExistsError:
            if not destination.is_file() or file_hash(staged) != file_hash(destination):
                raise AssetError("发布竞争：目标已存在且内容不同，保留原文件：" + str(destination))
        return


def _safe_extract(archive, destination, limit=3 * 1024 ** 3, *, member_allowed=None, member_limit=10_000):
    """Extract regular files only; reject unsafe paths, duplicates and links."""
    zip_stream = hasattr(archive, "read")
    archive = archive if zip_stream else Path(archive)
    destination = Path(destination)
    members, total, seen = [], 0, set()
    is_zip = zip_stream or archive.suffix.lower() in (".zip", ".whl")
    bundle = zipfile.ZipFile(archive) if is_zip else tarfile.open(archive, "r:gz")
    try:
        for member in (bundle.infolist() if is_zip else bundle.getmembers()):
            name = member.filename if is_zip else member.name
            is_dir = member.is_dir() if is_zip else member.isdir()
            relative = name.rstrip("/") if is_dir else name
            path = _under(destination, relative)
            folded = str(_safe_relative(relative)).casefold()
            if member_allowed is not None and not member_allowed(relative, is_dir):
                raise AssetError("压缩包含非预期文件：" + relative)
            if folded in seen:
                raise AssetError("压缩包含重复或大小写冲突路径：" + relative)
            seen.add(folded)
            if is_zip:
                mode = (member.external_attr >> 16) & 0xFFFF
                if stat.S_ISLNK(mode) or (stat.S_IFMT(mode) and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode))):
                    raise AssetError("压缩包含链接或特殊文件：" + relative)
                size = member.file_size
            else:
                if not (member.isdir() or member.isfile()):
                    raise AssetError("压缩包含链接或特殊文件：" + relative)
                size = member.size
            total += size
            if total > limit or len(members) >= member_limit:
                raise AssetError("压缩包展开量超出预期上限")
            members.append((member, path, is_dir))
        destination.mkdir(parents=True, exist_ok=True)
        for member, path, is_dir in members:
            if is_dir:
                path.mkdir(parents=True, exist_ok=True)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                raise AssetError("解压暂存目标已经存在：" + str(path))
            incoming = bundle.open(member) if is_zip else bundle.extractfile(member)
            with incoming, path.open("xb") as output:
                shutil.copyfileobj(incoming, output, 1024 * 1024)
        return destination
    finally:
        bundle.close()


def _resource_folder(extracted, identities):
    first = next(iter(identities))
    choices = [path.parent for path in Path(extracted).rglob(first) if path.is_file()]
    matches = [root for root in choices if all((root / name).is_file() for name in identities)]
    if len(matches) != 1:
        raise AssetError("压缩包中无法唯一定位完整资源目录：" + first)
    for name, identity in identities.items():
        _require(matches[0] / name, identity)
    return matches[0]


def ensure_shared_assets(app, progress=None):
    """Install only missing pinned assets. Existing different bytes are errors."""
    app = Path(app).resolve()
    initial = check_shared_assets(app)
    if initial["conflicts"]:
        problems = [entry["relative"] + "：" + entry["reason"] for entry in initial["conflicts"]]
        raise AssetError("已有共享资源与固定身份不同，拒绝覆盖：\n" + "\n".join(problems))
    if initial["complete"]:
        _notify(progress, "shared_assets_verified", resources=len(initial["resources"]), read_only=True)
        return initial
    shared = _under(app, "tool/gsv")
    if not (shared / "runtime/python.exe").is_file() or not (shared / "GPT_SoVITS").is_dir():
        raise AssetError("先部署匹配的旧GSV源码与运行时，再补共享资产")
    stage = _under(app, "verification/install/shared_assets")
    stage.mkdir(parents=True, exist_ok=True)
    origins = {}
    for relative, identity in MODEL_FILES.items():
        target = _under(shared, "GPT_SoVITS/pretrained_models/" + relative)
        if _file_check(target, identity)[0] == "verified":
            continue
        urls = hf_urls(MODEL_REPO, MODEL_REVISION, relative)
        candidate = _under(stage, "models/" + relative)
        _notify(progress, "shared_asset_download", file=relative, total=identity["size"])
        served = []
        download(urls, candidate, size=identity["size"], sha256=identity.get("sha256"),
                 on_origin=served.append)
        _require(candidate, identity)
        _publish_missing(candidate, target)
        _require(target, identity)
        origins[relative] = download_origin(served)
        _notify(progress, "shared_asset_published", file=relative)
    for group, entry in ARCHIVES.items():
        if all(item["status"] == "verified" for item in initial["resources"][group].values()):
            continue
        urls = hf_urls(RESOURCE_REPO, RESOURCE_REVISION, entry["name"])
        archive = stage / entry["name"]
        _notify(progress, "shared_asset_download", file=entry["name"], total=entry["size"])
        served = []
        download(urls, archive, size=entry["size"], sha256=entry["sha256"], on_origin=served.append)
        extracted = stage / (group + "-extract-" + uuid.uuid4().hex)
        _safe_extract(archive, extracted)
        source = _resource_folder(extracted, entry["files"])
        # Check every existing member before publishing any of the remaining
        # members, so a partial resource cannot overwrite a user's custom file.
        for name, identity in entry["files"].items():
            target = _under(shared, entry["relative"] + "/" + name)
            status, reason = _file_check(target, identity)
            if status == "conflict":
                raise AssetError("已有资源发生变化，拒绝覆盖：%s（%s）" % (target, reason))
        names = set(entry["files"])
        # Preserve available upstream license/readme material verbatim. Embedded
        # training logs are not needed for inference and are not published.
        for path in source.iterdir():
            if path.is_file() and any(part in path.name.lower() for part in ("license", "copying", "notice", "readme")):
                names.add(path.name)
        for name in sorted(names):
            incoming = source / name
            target = _under(shared, entry["relative"] + "/" + name)
            if target.exists():
                if file_hash(target) != file_hash(incoming):
                    raise AssetError("许可或资源已有不同内容，拒绝覆盖：" + str(target))
                continue
            _publish_missing(incoming, target)
        origin = download_origin(served)
        origins[group] = {"origin": origin,
                          "url": origin if origin.startswith("https://") else None,
                          "archive_sha256": entry["sha256"],
                          "member_baseline": "verified legacy component resource baseline"}
        _notify(progress, "shared_asset_published", file=group)
    result = check_shared_assets(app)
    if not result["complete"]:
        raise AssetError("共享资产发布后重新校验未通过：" + "；".join(
            entry["relative"] + "：" + entry["reason"]
            for entry in result["missing"] + result["conflicts"]))
    receipt = {"schema_version": 1, "component": "gsv_shared_assets", "published_at": utc_now(),
               "model_repository": MODEL_REPO, "model_revision": MODEL_REVISION,
               "resource_repository": RESOURCE_REPO, "resource_revision": RESOURCE_REVISION,
               "origins": origins, "baseline_fingerprint": object_hash({
                   group: identities for group, _folder, identities in _groups()}),
               "resources": result["resources"],
               "licenses": {"preserved": ["OpenJTalk/COPYING", "available archive LICENSE/NOTICE/README"],
                            "gaps": ["Model/G2PW standalone license not asserted; consult fixed repository and tool licenses"]}}
    write_json(app / "tool/shared_assets_manifest.json", receipt)
    return result


def _seven_zip_listing(executable, archive):
    probe = subprocess.run([str(executable), "l", "-slt", str(archive)], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=120, check=True)
    after_separator = False
    for line in probe.stdout.splitlines():
        if line.strip() == "----------":
            after_separator = True
        elif after_separator and line.startswith("Path = "):
            _safe_relative(line[7:].replace("\\", "/"))
        elif after_separator and (line.startswith("Symbolic Link = ") or line.startswith("Hard Link = ")):
            raise AssetError("7-Zip归档含链接，拒绝解压")


def ensure_extractor(app, progress=None):
    """Install pinned portable x64 7za, not the reduced bootstrap 7zr.

    GitHub's official release asset digests pin both small downloads. Only the
    bootstrap archive uses 7zr; the 8.84 GB GSV package is extracted using 7za.
    """
    app = Path(app).resolve()
    target = _under(app, "tool/7zip")
    receipt_path = target / "component_manifest.json"
    executable = target / "x64/7za.exe"
    if target.exists() and any(target.iterdir()):
        if not receipt_path.is_file():
            raise AssetError("已有tool/7zip没有来源清单，保留并停止，不覆盖")
        receipt = read_json(_under(target, "component_manifest.json"),
                            limit=MANIFEST_JSON_BYTES)
        if (receipt.get("component") != "7zip" or receipt.get("release") != "25.01"
                or receipt.get("origin") != SEVEN_ZIP_RELEASE):
            raise AssetError("已有7-Zip版本或来源不同，拒绝覆盖")
        expected_assets = {name: {"size": size, "sha256": digest}
                           for name, (size, digest) in SEVEN_ZIP_FILES.items()}
        if receipt.get("asset_identities") != expected_assets or "x64/7za.exe" not in receipt.get("files", {}):
            raise AssetError("已有7-Zip资产校验或执行文件记录不完整")
        _require(_under(target, "x64/7za.exe"), SEVEN_ZIP_EXECUTABLE)
        for relative, identity in receipt.get("files", {}).items():
            _require(_under(target, relative), identity)
        if not executable.is_file():
            raise AssetError("便携7-Zip缺少x64/7za.exe")
        _notify(progress, "extractor_verified", path=str(executable), read_only=True)
        return executable
    stage = _under(app, "verification/install/extractor")
    stage.mkdir(parents=True, exist_ok=True)
    downloads = {}
    for name, (size, digest) in SEVEN_ZIP_FILES.items():
        url = "https://github.com/ip7z/7zip/releases/download/25.01/" + name
        _notify(progress, "extractor_download", file=name, total=size)
        downloads[name] = download(url, stage / name, size=size, sha256=digest)
    extracted = stage / ("7zip-extra-" + uuid.uuid4().hex)
    _seven_zip_listing(downloads["7zr.exe"], downloads["7z2501-extra.7z"])
    subprocess.run([str(downloads["7zr.exe"]), "x", "-y", "-o" + str(extracted),
                    str(downloads["7z2501-extra.7z"])], timeout=120, check=True)
    staged_executable = extracted / "x64/7za.exe"
    if not staged_executable.is_file():
        raise AssetError("固定7-Zip extra包缺少x64/7za.exe")
    _require(staged_executable, SEVEN_ZIP_EXECUTABLE)
    check = subprocess.run([str(staged_executable), "i"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=30, check=True)
    if "25.01" not in check.stdout or "7z" not in check.stdout:
        raise AssetError("7za版本或7z格式能力不符")
    entries = {}
    for path in sorted(extracted.rglob("*")):
        relative = path.relative_to(extracted).as_posix()
        _under(extracted, relative)
        if path.is_symlink():
            raise AssetError("7-Zip展开结果含链接")
        if path.is_file():
            entries[relative] = {"size": path.stat().st_size, "sha256": file_hash(path)}
    write_json(extracted / "component_manifest.json", {
        "schema_version": 1, "component": "7zip", "release": "25.01", "origin": SEVEN_ZIP_RELEASE,
        "asset_identities": {name: {"size": size, "sha256": digest}
                             for name, (size, digest) in SEVEN_ZIP_FILES.items()},
        "files": entries, "published_at": utc_now(),
        "licenses": [name for name in entries if any(part in name.lower() for part in ("license", "copying", "notice"))]})
    if target.exists():
        # An empty installation placeholder is permitted; unknown content isn't.
        target.rmdir()
    target.parent.mkdir(parents=True, exist_ok=True)
    # 新建场景的目录就位，与 _publish_missing 的先 link 后 rename 兜底（B 类排除）不同：
    # 上面只放行空占位并已移除，目标不存在；extracted 是校验过的完整树，rename 整体
    # 成功或整体失败，失败时原树留在 stage——瞬时句柄占用（WinError 32/5）重试安全。
    retry_on_transient_handle(lambda: os.rename(str(extracted), str(target)), label="7zip-publish")
    _notify(progress, "extractor_published", path=str(executable), version="25.01")
    return executable
