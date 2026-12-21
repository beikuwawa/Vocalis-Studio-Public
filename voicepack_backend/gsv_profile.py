"""Audited, source-preserving projection of the shipped GSV component.

Only installer-owned staging trees may be projected. Full upstream baselines
remain unchanged; each projected baseline is a separately pinned identity.
Python 3.9 compatible; no ML imports, network, package installation or precision changes.
"""
import os
import re
import shutil
import struct
from pathlib import Path, PurePosixPath

from .storage import (MANIFEST_JSON_BYTES, file_hash, object_hash, read_json,
                      write_json, utc_now)
from .version_policy import SUPPORTED_VERSIONS

PROFILE_ID = "vocalis-gsv-core-v1"
RETAINED_VERSIONS = SUPPORTED_VERSIONS
OFFLINE_PROFILE_ID = "vocalis-gsv-v2proplus-v4-v1"
OFFLINE_VERSIONS = ("v2ProPlus", "v4")
OFFLINE_BASELINE = "source_baseline_core_v2proplus_v4.json"
RECEIPT_NAME = "gsv_profile.json"
INTENT_NAME = ".gsv-core-projection.json"
CACHE_INTENT_NAME = ".gsv-generated-cache-pruning.json"
# Audited from the shipped 3.9.13/3.12.10 stdlib archives. Never infer a
# target runtime's bytecode format from the GUI interpreter running setup.
CACHE_FORMATS = {"legacy": ("cpython-39", bytes.fromhex("610d0d0a")),
                 "v5": ("cpython-312", bytes.fromhex("cb0d0d0a"))}
CACHE_NAME = re.compile(r"^(?P<module>.+)\.(?P<tag>cpython-\d+)(?:\.opt-(?:1|2))?\.pyc$")
SOURCE_REMOVED_PREFIXES = ("tools/uvr5/", "tools/denoise-model/", ".github/", "Docker/", "docs/")
SOURCE_REMOVED_EXACT = frozenset((
    "webui.py", "api.py", "api_v2.py", "batch_inference.py", "go-webui.bat", "go-webui.ps1",
    "start-api-v2.bat", "GPT_SoVITS/inference_webui.py", "GPT_SoVITS/inference_webui_fast.py",
    "tools/cmd-denoise.py", "tools/slice_audio.py", "tools/slicer2.py", "tools/subfix_webui.py",
    "GPT_SoVITS/s2_train_v3.py", "GPT_SoVITS/configs/s2v2Pro.json",
))
BASELINES = {
    "source_baseline.json": "source_baseline_core_legacy.json",
    "source_baseline_legacy_original.json": "source_baseline_core_legacy_original.json",
    "source_baseline_v5.json": "source_baseline_core_v5.json",
}
RUNTIME_UI_DIRS = ("runtime/Lib/site-packages/gradio", "runtime/Lib/site-packages/gradio-4.24.0.dist-info",
                   "runtime/Lib/site-packages/gradio_client", "runtime/Lib/site-packages/gradio_client-0.14.0.dist-info")


def _license(relative):
    name = Path(relative).name.lower()
    return name.startswith(("license", "licence", "copying", "notice", "authors"))


def removed_source(relative):
    relative = str(relative).replace("\\", "/")
    if _license(relative):
        return False
    return (relative in SOURCE_REMOVED_EXACT or
            any(relative.startswith(prefix) for prefix in SOURCE_REMOVED_PREFIXES) or
            relative.lower().endswith(".ipynb"))


def retained_model_paths():
    return (
        "GPT_SoVITS/pretrained_models/s1v3.ckpt",
        "GPT_SoVITS/pretrained_models/v2Pro/s2Gv2ProPlus.pth",
        "GPT_SoVITS/pretrained_models/v2Pro/s2Dv2ProPlus.pth",
        "GPT_SoVITS/pretrained_models/gsv-v4-pretrained/s2Gv4.pth",
        "GPT_SoVITS/pretrained_models/gsv-v4-pretrained/vocoder.pth",
        "GPT_SoVITS/pretrained_models/sv/pretrained_eres2netv2w24s4ep4.ckpt",
        "GPT_SoVITS/pretrained_models/gsv-v5-pretrained/s2Gv5dev.pth",
        "GPT_SoVITS/pretrained_models/gsv-v5-pretrained/s2Gv5turbo.pth",
        "GPT_SoVITS/pretrained_models/gsv-v5-pretrained/vocoder.pth",
    )


def _directory(baseline_dir=None):
    return Path(baseline_dir) if baseline_dir is not None else Path(__file__).parent


def reject_reparse_path(path):
    """Check lexical paths before resolving; Windows junctions are reparse points."""
    candidate = Path(os.path.abspath(str(path)))
    for entry in (candidate,) + tuple(candidate.parents):
        try:
            stat = entry.lstat()
        except FileNotFoundError:
            continue
        if entry.is_symlink() or getattr(stat, "st_file_attributes", 0) & 0x400:
            raise ValueError("拒绝链接或重解析点作为裁剪目录：" + str(entry))
    return candidate


def _cache_path(root, relative):
    if not isinstance(relative, str):
        raise ValueError("生成缓存记录路径无效")
    path = PurePosixPath(relative)
    if (path.is_absolute() or ".." in path.parts or "\\" in relative or
            not path.parts or path.as_posix() != relative or ":" in relative):
        raise ValueError("生成缓存记录路径无效")
    candidate = reject_reparse_path(root / Path(*path.parts))
    if root not in candidate.parents:
        raise ValueError("生成缓存记录路径越界")
    return candidate


def plan_generated_caches(stage, kind="legacy"):
    """Read-only cache plan shared by the copy builder and owned-stage pruner."""
    if kind not in CACHE_FORMATS:
        raise ValueError("生成缓存计划运行时未知")
    root = reject_reparse_path(stage).resolve()
    if not root.is_dir():
        raise ValueError("生成缓存目录无效")
    tag, magic = CACHE_FORMATS[kind]
    entries = []
    for current, folders, names in os.walk(root, followlinks=False):
        current = Path(current)
        for name in folders:
            reject_reparse_path(current / name)
        # Nested bundles have their own target interpreter and journal.
        if current == root:
            folders[:] = [name for name in folders if name != "bundles"]
        if current.name != "__pycache__":
            continue
        for name in names:
            match = CACHE_NAME.fullmatch(name)
            if match is None or match["tag"] != tag:
                continue
            path = reject_reparse_path(current / name)
            source = reject_reparse_path(current.parent / (match["module"] + ".py"))
            if not path.is_file() or not source.is_file():
                continue
            with path.open("rb") as stream:
                header = stream.read(16)
            if len(header) != 16 or header[:4] != magic or struct.unpack("<I", header[4:8])[0] != 0:
                continue
            source_stat = source.stat()
            timestamp, length = struct.unpack("<II", header[8:16])
            entries.append({"path": path.relative_to(root).as_posix(), "size": path.stat().st_size,
                "sha256": file_hash(path), "source_path": source.relative_to(root).as_posix(),
                "source_sha256": file_hash(source), "header_hex": header.hex(),
                "timestamp_matches_source": timestamp == int(source_stat.st_mtime) & 0xFFFFFFFF and
                    length == source_stat.st_size & 0xFFFFFFFF,
                "reason": "PEP3147 timestamp cache; exact target magic/tag; corresponding source retained"})
    entries.sort(key=lambda row: row["path"])
    return entries


def prune_generated_caches(stage, kind="legacy", *, owned_staging=False, plan=None):
    """Remove only regenerable timestamp PEP3147 caches in a private stage.

    Unknown formats, sourceless caches and PEP552 unchecked/hash caches stay
    untouched. In particular this never opens or modifies python*.zip members.
    A frozen, hashed intent is written before deletion and can resume offline.
    Read-only component checks never call this helper.
    """
    if owned_staging is not True or kind not in CACHE_FORMATS:
        raise ValueError("生成缓存清理仅允许已知运行时的安装器暂存副本")
    root = reject_reparse_path(stage).resolve()
    if not root.is_dir():
        raise ValueError("生成缓存暂存目录无效")
    tag, magic = CACHE_FORMATS[kind]
    identity = {"schema_version": 1, "profile_id": PROFILE_ID, "kind": kind,
                "cache_tag": tag, "magic_hex": magic.hex(), "flags": 0}
    journal_path = reject_reparse_path(root / CACHE_INTENT_NAME)
    prior = read_json(journal_path) if journal_path.is_file() else None
    if prior and any(prior.get(key) != value for key, value in identity.items()):
        raise ValueError("生成缓存清理续传身份不同")
    if prior and prior.get("state") not in ("pruning", "completed"):
        raise ValueError("生成缓存清理续传状态无效")
    if prior and prior.get("state") == "pruning":
        entries = prior.get("files")
        if not isinstance(entries, list) or object_hash(entries) != prior.get("files_fingerprint"):
            raise ValueError("生成缓存清理冻结清单无效")
    else:
        entries = plan_generated_caches(root, kind) if plan is None else plan
        if not entries:
            return prior or dict(identity, state="completed", files=[], removed_bytes=0)
        prior = dict(identity, state="pruning", files=entries, files_fingerprint=object_hash(entries),
                     previous_batches=(prior or {}).get("previous_batches", []) +
                         ([{"files_fingerprint": prior["files_fingerprint"],
                            "removed_bytes": prior["removed_bytes"], "completed_at": prior.get("completed_at")}]
                          if prior else []), updated_at=utc_now())
        write_json(journal_path, prior)
    # Validate every remaining candidate before unlinking any of this batch.
    for entry in entries:
        path = _cache_path(root, entry["path"])
        source = _cache_path(root, entry["source_path"])
        match = CACHE_NAME.fullmatch(path.name)
        if (path.parent.name != "__pycache__" or match is None or match["tag"] != tag or
                source != path.parent.parent / (match["module"] + ".py")):
            raise ValueError("生成缓存冻结清单不符合PEP3147路径")
        if not source.is_file() or file_hash(source) != entry["source_sha256"]:
            raise ValueError("生成缓存对应源码变化，未继续清理：" + entry["source_path"])
        if path.exists() and (not path.is_file() or path.stat().st_size != entry["size"] or
                              file_hash(path) != entry["sha256"]):
            raise ValueError("生成缓存清单文件变化，未继续清理：" + entry["path"])
        if path.is_file():
            with path.open("rb") as stream:
                header = stream.read(16)
            if (len(header) != 16 or header[:4] != magic or struct.unpack("<I", header[4:8])[0] != 0 or
                    header.hex() != entry["header_hex"]):
                raise ValueError("生成缓存续传头部或源码身份变化")
    for entry in entries:
        path = _cache_path(root, entry["path"])
        if path.is_file():
            if path.stat().st_size != entry["size"] or file_hash(path) != entry["sha256"]:
                raise ValueError("生成缓存删除前身份变化：" + entry["path"])
            path.unlink()
    prior.update(state="completed", removed_bytes=sum(row["size"] for row in entries),
                 completed_at=utc_now(), updated_at=utc_now())
    write_json(journal_path, prior)
    return prior


def verified_cache_removal_paths(stage, kind, expected_files, removed_source_hashes=None):
    """Explain missing inventory caches only with a bounded, source-backed receipt."""
    root = reject_reparse_path(stage).resolve()
    journal = reject_reparse_path(root / CACHE_INTENT_NAME)
    if not journal.is_file():
        return set()
    tag, magic = CACHE_FORMATS[kind]
    document = read_json(journal)
    entries = document.get("files")
    if (document.get("schema_version") != 1 or document.get("profile_id") != PROFILE_ID or
            document.get("kind") != kind or document.get("cache_tag") != tag or
            document.get("magic_hex") != magic.hex() or document.get("flags") != 0 or
            document.get("state") not in ("pruning", "completed") or not isinstance(entries, list) or
            object_hash(entries) != document.get("files_fingerprint")):
        raise ValueError("生成缓存删除证明身份无效")
    allowed = set()
    for entry in entries:
        path = _cache_path(root, entry["path"])
        source = _cache_path(root, entry["source_path"])
        match = CACHE_NAME.fullmatch(path.name)
        header = bytes.fromhex(entry["header_hex"])
        original = expected_files.get(entry["path"])
        if (entry["path"] in allowed or path.parent.name != "__pycache__" or match is None or
                match["tag"] != tag or source != path.parent.parent / (match["module"] + ".py") or
                not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("source_sha256", ""))) or
                not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("sha256", ""))) or
                len(header) != 16 or header[:4] != magic or struct.unpack("<I", header[4:8])[0] != 0):
            raise ValueError("生成缓存删除证明不是已知源配对格式")
        if source.is_file():
            source_valid = file_hash(source) == entry["source_sha256"]
        else:
            source_valid = (removed_source_hashes or {}).get(entry["source_path"]) == entry["source_sha256"]
        if not source_valid:
            raise ValueError("生成缓存删除证明的对应源码不匹配")
        if original is not None:
            if original.get("size") != entry["size"] or original.get("sha256") != entry["sha256"]:
                raise ValueError("生成缓存删除证明与原组件库存不同")
            allowed.add(entry["path"])
    return allowed


def _component_manifest(root, kind):
    if kind == "v5":
        return root / "component_manifest.json"
    if root.name.lower() == "gsv" and root.parent.name.lower() == "tool":
        return root.parent / "component_manifest.json"
    return None


def _check_component(root, receipt, document, repair=False):
    manifest_path = _component_manifest(root, receipt["kind"])
    if manifest_path is None or not manifest_path.is_file():
        return
    manifest = read_json(manifest_path, limit=MANIFEST_JSON_BYTES)
    if receipt["kind"] == "v5":
        if manifest.get("bundle_id") != "official-v5-a3035089" or manifest.get("commit") != document.get("commit"):
            raise ValueError("裁剪V5组件清单的bundle/commit不匹配")
    elif manifest.get("component") != "gsv":
        raise ValueError("裁剪GSV父级组件清单类型不匹配")
    allowed = {receipt["source_fingerprint"]}
    if repair:
        allowed.add(receipt["upstream_fingerprint"])
    if manifest.get("source_fingerprint") not in allowed:
        raise ValueError("裁剪组件与组件清单指纹不匹配")
    if repair:
        manifest.update(component_profile=PROFILE_ID, upstream_source_fingerprint=receipt["upstream_fingerprint"],
                        source_fingerprint=receipt["source_fingerprint"], file_count=len(document["files"]))
        write_json(manifest_path, manifest)
    elif manifest.get("component_profile") != receipt["profile_id"]:
        raise ValueError("组件清单缺少裁剪profile身份")


def _empty_ui_directories(root):
    for relative in RUNTIME_UI_DIRS:
        directory = reject_reparse_path(root / relative)
        if directory.is_dir():
            children = list(directory.rglob("*"))
            for child in children:
                reject_reparse_path(child)
            for child in sorted(children, key=lambda p: len(p.parts), reverse=True):
                if child.is_dir():
                    try:
                        child.rmdir()
                    except OSError:
                        pass
            try:
                directory.rmdir()
            except OSError:
                pass


def profile_baseline_path(root, kind="legacy", baseline_dir=None):
    root = Path(root).resolve()
    receipt = read_json(root / RECEIPT_NAME)
    offline = isinstance(receipt, dict) and receipt.get("profile_id") == OFFLINE_PROFILE_ID
    versions = OFFLINE_VERSIONS if offline else RETAINED_VERSIONS
    if (not isinstance(receipt, dict) or receipt.get("schema_version") != 1 or
            receipt.get("profile_id") not in (PROFILE_ID, OFFLINE_PROFILE_ID) or receipt.get("kind") != kind or
            receipt.get("retained_versions") != list(versions)):
        raise ValueError("未知或不兼容的GSV裁剪组件身份")
    original = receipt.get("upstream_baseline")
    expected = OFFLINE_BASELINE if offline else BASELINES.get(original)
    if offline and (kind != "legacy" or original != "source_baseline_legacy_original.json"):
        raise ValueError("双型号离线组件仅支持已登记的 legacy 源码身份")
    if expected is None or (kind == "v5") != (original == "source_baseline_v5.json"):
        raise ValueError("GSV裁剪组件的上游身份无效")
    path = _directory(baseline_dir) / expected
    document = read_json(path)
    if (document.get("profile_id") != receipt["profile_id"] or document.get("upstream_baseline") != original or
            document.get("upstream_fingerprint") != receipt.get("upstream_fingerprint") or
            object_hash(document.get("files", {})) != receipt.get("source_fingerprint") or
            file_hash(path) != receipt.get("baseline_sha256")):
        raise ValueError("GSV裁剪组件与独立基线不匹配")
    _check_component(root, receipt, document)
    return path


def verify_profile(root, kind="legacy", baseline_dir=None):
    from .source_baselines import _document, _verify
    root = Path(root).resolve()
    path = profile_baseline_path(root, kind, baseline_dir)
    document = _document(path)
    _verify(root, document)
    policy = read_json(_directory(baseline_dir) / "gsv_core_removed_assets.json")
    for relative in policy["files"].get(kind, {}):
        if (root / relative).is_file() and not _license(relative):
            raise ValueError("裁剪组件混入已移除资源：" + relative)
    # Deleted entry points must not reappear through a repair or mixed tree.
    for relative in document["removed_source_files"]:
        if (root / relative).exists():
            raise ValueError("裁剪组件混入已移除源码：" + relative)
    if document.get("profile_id") == OFFLINE_PROFILE_ID:
        for relative in ("GPT_SoVITS/pretrained_models/gsv-v5-pretrained", "bundles", "runtime"):
            if (root / relative).exists():
                raise ValueError("双型号离线组件混入未声明的型号或旧运行环境：" + relative)
    for prefix in ("tools/uvr5", "tools/denoise-model"):
        directory = reject_reparse_path(root / prefix)
        if directory.is_dir() and any(p.is_file() and not _license(p.name) for p in directory.rglob("*")):
            raise ValueError("裁剪组件混入独占工具资源：" + prefix)
    if kind == "legacy":
        for prefix in RUNTIME_UI_DIRS:
            directory = reject_reparse_path(root / prefix)
            if directory.is_dir() and any(p.is_file() for p in directory.rglob("*")):
                raise ValueError("裁剪组件混入已移除WebUI依赖：" + prefix)
    return document, object_hash(document["files"]), file_hash(path)


def _upstream(root, kind, baseline_dir=None):
    from .source_baselines import legacy_baselines, _verify, _document
    directory = _directory(baseline_dir)
    if kind == "v5":
        path = directory / "source_baseline_v5.json"
        doc = _document(path)
        _verify(root, doc)
        return path, doc, object_hash(doc["files"])
    if kind != "legacy":
        raise ValueError("未知GSV组件类别")
    matches = []
    for path, doc, fingerprint in legacy_baselines(directory):
        try:
            _verify(root, doc)
        except (OSError, ValueError):
            continue
        matches.append((path, doc, fingerprint))
    if len(matches) != 1:
        raise ValueError("待裁剪源码未唯一匹配完整已审计上游基线")
    return matches[0]


def project_tree(stage, baseline_kind="legacy", receipt_path=None, *, owned_staging=False,
                 baseline_dir=None):
    """Project verified source/tool entries, never an arbitrary user's directory.

    Model/runtime projection is handled by the reviewed file plan, with exact
    path and SHA receipts. This helper never scans/delete unknown model assets.
    """
    if owned_staging is not True:
        raise ValueError("仅允许裁剪安装器拥有的暂存副本")
    raw_root = reject_reparse_path(stage)
    root = raw_root.resolve()
    if not root.is_dir() or root.is_symlink():
        raise ValueError("GSV裁剪暂存目录无效")
    marker = root / RECEIPT_NAME
    if marker.exists():
        receipt = read_json(marker)
        original = receipt.get("upstream_baseline")
        if original not in BASELINES or receipt.get("profile_id") != PROFILE_ID or receipt.get("kind") != baseline_kind:
            raise ValueError("已有裁剪记录身份不匹配")
        document = read_json(_directory(baseline_dir) / BASELINES[original])
        baseline = _directory(baseline_dir) / BASELINES[original]
        if (receipt.get("retained_versions") != list(RETAINED_VERSIONS) or
                receipt.get("upstream_fingerprint") != document.get("upstream_fingerprint") or
                receipt.get("source_fingerprint") != object_hash(document.get("files", {})) or
                receipt.get("baseline_sha256") != file_hash(baseline)):
            raise ValueError("已有裁剪记录未匹配固定基线")
        from .source_baselines import _verify
        _verify(root, document)
        # Repair only known parent->core metadata after an interrupted projection.
        _check_component(root, receipt, document, repair=True)
        verify_profile(root, baseline_kind, baseline_dir)
        _empty_ui_directories(root)
        prune_generated_caches(root, baseline_kind, owned_staging=True)
        return receipt
    intent_path = root / INTENT_NAME
    prior_intent = read_json(intent_path) if intent_path.is_file() else None
    if prior_intent:
        original_name = prior_intent.get("upstream_baseline")
        if (prior_intent.get("profile_id") != PROFILE_ID or prior_intent.get("kind") != baseline_kind
                or original_name not in BASELINES or (baseline_kind == "v5") != (original_name == "source_baseline_v5.json")):
            raise ValueError("裁剪续传意图身份不匹配")
        original = _directory(baseline_dir) / original_name
        upstream = read_json(original)
        fingerprint = object_hash(upstream["files"])
        core = _directory(baseline_dir) / BASELINES[original_name]
        if prior_intent.get("upstream_fingerprint") != fingerprint or prior_intent.get("baseline_sha256") != file_hash(core):
            raise ValueError("裁剪续传意图与固定基线不同")
        from .source_baselines import _verify
        child = read_json(core)
        _verify(root, child)
        planned = set(prior_intent.get("targets", []))
        for relative, digest in upstream["files"].items():
            path = root / relative
            if path.is_file():
                if file_hash(path) != digest:
                    raise ValueError("裁剪中断后源码被改写：" + relative)
            elif relative not in child["removed_source_files"] or relative not in planned:
                raise ValueError("裁剪续传缺少非计划源码：" + relative)
    else:
        original, upstream, fingerprint = _upstream(root, baseline_kind, baseline_dir)
    baseline = _directory(baseline_dir) / BASELINES[original.name]
    document = read_json(baseline)
    if document.get("upstream_fingerprint") != fingerprint:
        raise ValueError("裁剪基线的父指纹不匹配")
    # Enumerate and validate *before* deleting anything in the private stage.
    policy_path = _directory(baseline_dir) / "gsv_core_removed_assets.json"
    asset_policy = read_json(policy_path)
    if asset_policy.get("profile_id") != PROFILE_ID:
        raise ValueError("裁剪资源策略身份无效")
    if prior_intent and prior_intent.get("policy_sha256") != file_hash(policy_path):
        raise ValueError("裁剪续传期间资源策略已变化，未继续删除")
    approved = asset_policy["files"][baseline_kind]
    if prior_intent:
        planned_targets = prior_intent.get("targets")
        permitted = set(document["removed_source_files"]) | set(approved)
        if (not isinstance(planned_targets, list) or any(not isinstance(name, str) or name not in permitted
                                                        for name in planned_targets)):
            raise ValueError("裁剪续传意图含非固定策略目标，未继续删除")
    # Plan bytecode read-only here. Unknown assets must reject the *entire*
    # projection before even a regenerable cache is deleted. The frozen plan is
    # consumed only after all source/asset checks and the projection intent.
    cache_plan = plan_generated_caches(root, baseline_kind)
    cache_paths = {entry["path"] for entry in cache_plan}
    targets = []
    for current, folders, names in os.walk(root, followlinks=False):
        current = Path(current)
        for name in folders:
            if (current / name).is_symlink() or getattr((current / name).lstat(), "st_file_attributes", 0) & 0x400:
                raise ValueError("暂存目录含未经核对的链接，未裁剪")
        if current == root:
            folders[:] = [name for name in folders if name not in ("runtime", "bundles")]
        for name in names:
            path = current / name
            if path.is_symlink():
                raise ValueError("暂存文件含未经核对的链接，未裁剪")
            relative = path.relative_to(root).as_posix()
            if relative in cache_paths:
                continue
            if removed_source(relative) or relative in approved:
                expected = approved.get(relative)
                parent_digest = upstream["files"].get(relative)
                valid = (file_hash(path) == parent_digest if parent_digest and relative in document["removed_source_files"] else
                         expected is not None and path.stat().st_size == expected["size"] and file_hash(path) == expected["sha256"])
                if not valid:
                    raise ValueError("待裁剪资源含未知或改写文件，未删除：" + relative)
                targets.append(path)
    # Runtime files are never found by broad package-name guessing. Only the
    # exact audited Gradio RECORD-derived policy is eligible; unknowns block.
    if baseline_kind == "legacy":
        for prefix in RUNTIME_UI_DIRS:
            directory = reject_reparse_path(root / prefix)
            if directory.is_dir():
                for path in directory.rglob("*"):
                    reject_reparse_path(path)
                    relative = path.relative_to(root).as_posix()
                    if path.is_file() and relative not in approved and relative not in cache_paths:
                        raise ValueError("WebUI依赖中含未知文件，未删除：" + str(path))
        for relative, expected in approved.items():
            if not relative.startswith("runtime/"):
                continue
            if relative in cache_paths:
                continue
            path = reject_reparse_path(root / relative)
            if path.is_file():
                if root not in path.resolve().parents or path.stat().st_size != expected["size"] or file_hash(path) != expected["sha256"]:
                    raise ValueError("待裁剪运行时文件身份变化，未删除：" + relative)
                targets.append(path)
    # Complete intent reaches disk before the first deletion; no missing
    # retained source is accepted when recovering this bounded operation.
    planned = sorted(set((prior_intent or {}).get("targets", [])) |
                     {p.relative_to(root).as_posix() for p in targets})
    write_json(intent_path, dict(schema_version=1, profile_id=PROFILE_ID, kind=baseline_kind,
        upstream_baseline=original.name, upstream_fingerprint=fingerprint,
        baseline_sha256=file_hash(baseline), policy_sha256=file_hash(policy_path),
        targets=planned, state="projecting", updated_at=utc_now()))
    # Keep the corresponding sources until cache validation/removal completes.
    # The cache intent can itself resume if this bounded phase is interrupted.
    prune_generated_caches(root, baseline_kind, owned_staging=True, plan=cache_plan)
    removed = []
    for path in targets:
        relative = path.relative_to(root).as_posix()
        if _license(relative):
            preserved = root / "retained_licenses" / relative
            preserved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, preserved)
            if file_hash(preserved) != file_hash(path):
                raise ValueError("第三方许可保留校验失败")
        path.unlink()
        removed.append(relative)
    receipt = {"schema_version": 1, "profile_id": PROFILE_ID, "kind": baseline_kind,
        "retained_versions": list(RETAINED_VERSIONS), "upstream_baseline": original.name,
        "upstream_fingerprint": fingerprint, "source_fingerprint": object_hash(document["files"]),
        "baseline_sha256": file_hash(baseline), "removed_source_paths": sorted(removed),
        "created_at": utc_now()}
    _check_component(root, receipt, document, repair=True)
    write_json(marker, receipt)
    verify_profile(root, baseline_kind, baseline_dir)
    _empty_ui_directories(root)
    intent = read_json(intent_path)
    intent.update(state="completed", updated_at=utc_now())
    write_json(intent_path, intent)
    if receipt_path is not None and Path(receipt_path).resolve() != marker:
        write_json(receipt_path, receipt)
    return receipt


def core_baselines(baseline_dir=None):
    result = []
    for original in ("source_baseline.json", "source_baseline_legacy_original.json"):
        path = _directory(baseline_dir) / BASELINES[original]
        doc = read_json(path)
        if doc.get("profile_id") != PROFILE_ID:
            raise ValueError("裁剪源码基线身份无效")
        result.append((path, doc, object_hash(doc["files"])))
    return result


def upstream_fingerprint(fingerprint):
    for _, document, expected in core_baselines():
        if expected == fingerprint:
            return document["upstream_fingerprint"]
    return fingerprint


def source_identities_compatible(first, second):
    """Only an exact audited parent/child projection is a compatible identity."""
    if first == second:
        return True
    for name in BASELINES.values():
        document = read_json(_directory() / name)
        child = object_hash(document["files"])
        if {first, second} == {child, document["upstream_fingerprint"]}:
            return True
    return False
