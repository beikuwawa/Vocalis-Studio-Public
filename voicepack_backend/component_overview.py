"""Read-only settings inventory and bounded directory metadata statistics.

Call these blocking functions from the application's existing thread pool.  No
runtime is executed, model imported, file-content hash computed, or installation
changed.  ``resources_ready`` is deliberately not an execution/integrity proof.
Directory sizes are logical bytes, counted once per native file identity; they
are neither allocated disk bytes nor the space that uninstalling would reclaim.
"""

import copy
import json
import os
import re
import stat
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path

from .bundles import V5_BUNDLE, V5_VERSIONS
from .configuration import config_template, training_entry
from .tool_paths import get_tool_paths
from .version_policy import SUPPORTED_VERSIONS


def _now():
    return datetime.now(timezone.utc).isoformat()


def _absolute(path):
    # Do not resolve symlinks before checking their lexical ancestors.
    return Path(os.path.abspath(os.fspath(path)))


def _linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _safe_stat(path):
    path = _absolute(path)
    for candidate in (path,) + tuple(path.parents):
        info = candidate.lstat()
        if _linked(info):
            raise ValueError("Linked/reparse resource is not inspected: " + str(candidate))
    return path.lstat()


def _json_metadata(path, limit=256 * 1024):
    """Only bounded small metadata, never a many-MB installation inventory."""
    path = _absolute(path)
    info = _safe_stat(path)
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
        raise ValueError("Metadata is not a bounded regular file: " + str(path))
    with path.open("rb") as handle:
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Metadata exceeds the display limit: " + str(path))
    value = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("Metadata is not an object: " + str(path))
    return value


def _present(path):
    try:
        info = _safe_stat(path)
        return stat.S_ISREG(info.st_mode) and info.st_size > 0
    except (OSError, ValueError):
        return False


def _gsv_context(paths):
    """Use the existing metadata-only registry gate, never its full tree gate."""
    state = paths.optional_gsv_state()
    if state is None:
        return paths.tool_dir / "gsv", None
    binding = state.get("bindings", {})
    root = binding.get("gsv_root")
    # A malformed/disabled registry must not revive the inline GSV copy.
    return (Path(root) if root else paths.packages_root / "_disabled" / "gsv"), state


def _runtime_metadata(root, source):
    """Display the pinned activation choice without hashing Python/DLL files.

    The selected profile's inventory is intentionally not parsed here. Actual
    execution retains runtime_profile.resolve/verify; this is a light presence
    check of the independently pinned selection, not a replacement for it.
    """
    marker = root / "runtime_selection.json"
    if marker.exists() or marker.is_symlink():
        selection = _json_metadata(marker)
        profile_id = selection.get("profile_id")
        if (selection.get("schema_version") != 1 or not isinstance(profile_id, str)
                or re.fullmatch(r"[A-Za-z0-9_-]{1,80}", profile_id) is None
                or selection.get("path") != "runtimes/" + profile_id):
            raise ValueError("Invalid runtime selection metadata: " + str(marker))
        baseline = _json_metadata(Path(__file__).with_name("runtime_profile_baseline.json"))
        expected = baseline.get("profiles", {}).get(profile_id)
        if (baseline.get("schema_version") != 1 or not isinstance(expected, dict)
                or selection.get("fingerprint") != expected.get("fingerprint")):
            raise ValueError("Runtime selection is not declared in the application baseline: " + str(marker))
        directory = root / selection["path"]
        python = directory / "runtime/python.exe"
        missing = [str(path) for path in (directory / "profile.json", python,
            directory / "runtime/python312.dll", directory / "runtime/python312._pth",
            directory / "bin/ffmpeg.exe", directory / "bin/ffprobe.exe") if not _present(path)]
        return {"python": str(python), "profile_id": profile_id,
                "python_version": expected.get("python"), "torch_version": expected.get("torch"),
                "missing": missing, "identity_checked": "selection_metadata_only"}
    python = source / "runtime/python.exe"
    return {"python": str(python), "profile_id": None, "python_version": None,
            "torch_version": None, "missing": [] if _present(python) else [str(python)],
            "identity_checked": "legacy_path_presence_only"}


def _in_use(in_use, tool_id, package_id=None):
    if callable(in_use):
        return bool(in_use(tool_id, package_id))
    return tool_id in in_use or (tool_id, package_id) in in_use


def _tool_row(tool_id, name, path, **values):
    return dict(tool_id=tool_id, name=name, version=None, path=str(path), roots=[str(path)],
                state="not_installed", details=[], source="builtin", verified=False, **values)


def collect_tool_overview(paths=None, in_use=()):
    """Return actual application tool classes, not individual pip packages.

    GSV includes its shared runtime, language resources and ASR. ASR has a
    descriptive row, with ``roots=[]`` and ``shared_with`` so callers cannot
    accidentally charge the same runtime/model bytes twice. Disabled/logically
    uninstalled packages retain their physical locations for honest accounting.
    """
    paths = paths or get_tool_paths()
    root, registration = _gsv_context(paths)
    gsv = _tool_row("vocalis.gsv", "GSV", root)
    if registration is not None:
        gsv.update(source="registered", package_id=registration.get("active"),
                   version=registration.get("version"),
                   state="registered" if registration.get("trusted") else "error")
        gsv["details"] = [registration.get("reason", "")]
        installed = registration.get("installed_versions", {})
        gsv["roots"] = list(dict.fromkeys(str(paths.packages_root / record["path"])
            for record in installed.values() if isinstance(record, dict) and record.get("path")))
        if "installed_versions" not in registration:
            # ToolPaths uses this fail-closed shape for an unreadable registry;
            # it is an error, not a deliberate user disable decision.
            gsv["state"] = "error"
        elif not registration.get("enabled") or registration.get("active") is None:
            gsv["state"] = "disabled"
            if not gsv["roots"]:
                gsv["roots"] = []
        elif not registration.get("trusted"):
            gsv["state"] = "error"
    else:
        try:
            info = _safe_stat(root)
            if stat.S_ISDIR(info.st_mode):
                gsv["state"] = "builtin"
                receipt = root / "gsv_profile.json"
                if receipt.exists():
                    metadata = _json_metadata(receipt)
                    gsv["component_profile"] = metadata.get("profile_id")
        except FileNotFoundError:
            gsv["roots"] = []
        except (OSError, ValueError) as exc:
            gsv["state"], gsv["details"] = "error", [str(exc)]
    if gsv["state"] in ("builtin", "registered"):
        versions = model_version_overview(paths, _context=(root, registration))
        if any(row["state"] == "missing_resources" for row in versions):
            gsv["state"] = "missing_resources"
        if _in_use(in_use, "vocalis.gsv", gsv.get("package_id")):
            gsv["state"] = "in_use"
    asr = _tool_row("vocalis.asr", "ASR", root / "tools/asr", shared_with="vocalis.gsv")
    asr["roots"] = []  # Included in the GSV aggregate, never another allocation.
    asr["source"] = gsv["source"]
    asr["state"] = gsv["state"] if gsv["state"] in ("disabled", "error") else "not_installed"
    asr["engines"] = _asr_metadata(root)
    declared_engines = (registration or {}).get("asr_engines", ("faster_whisper", "funasr"))
    for engine in asr["engines"]:
        engine["declared"] = engine["engine"] in declared_engines
        if not engine["declared"]:
            engine.update(resources_ready=False, state="not_declared")
    if gsv["state"] not in ("not_installed", "disabled", "error"):
        asr["state"] = ("resources_ready" if any(row["resources_ready"] for row in asr["engines"])
                        else "missing_resources")
        if registration is not None and "asr" not in registration.get("capabilities", ()):
            asr["state"] = "not_declared"
        if _in_use(in_use, "vocalis.asr"):
            asr["state"] = "in_use"
    asr["details"] = ["included_in_gsv_size", "metadata_only_not_execution_verified"]
    return [gsv, asr, export_tool_overview(paths, in_use)]


def export_tool_overview(paths=None, in_use=()):
    paths = paths or get_tool_paths()
    ffmpeg = _tool_row("vocalis.ffmpeg", "FFmpeg", paths.export_ffmpeg.parent)
    ffmpeg["missing"] = [str(path) for path in (paths.export_ffmpeg, paths.export_ffprobe) if not _present(path)]
    try:
        if stat.S_ISDIR(_safe_stat(ffmpeg["path"]).st_mode):
            ffmpeg["state"] = "missing_resources" if ffmpeg["missing"] else "resources_ready"
        metadata = _json_metadata(Path(ffmpeg["path"]) / "component_manifest.json")
        if metadata.get("component") == "export_ffmpeg" and isinstance(metadata.get("version"), str):
            ffmpeg["version"] = metadata["version"]
    except FileNotFoundError:
        if not Path(ffmpeg["path"]).exists():
            ffmpeg["roots"] = []
    except (OSError, ValueError) as exc:
        ffmpeg["details"].append(str(exc))
    if _in_use(in_use, "vocalis.ffmpeg"):
        ffmpeg["state"] = "in_use"
    return ffmpeg


def _asr_metadata(root):
    # Same concrete local file requirements as inspect_asr_request(), without
    # reading model configurations, importing the engines, or scanning weights.
    from .asr import MODEL_NAMES
    directory = root / "tools/asr/models"
    whisper = directory / "faster-whisper-large-v3"
    required_whisper = tuple(whisper / name for name in
        ("model.bin", "config.json", "tokenizer.json", "preprocessor_config.json"))
    required_funasr = [directory / name / file for name in MODEL_NAMES.values()
                       for file in ("configuration.json", "config.yaml", "model.pt")]
    whisper_missing = [str(path) for path in required_whisper if not _present(path)]
    try:
        vocabulary = any(_present(path) for path in whisper.glob("vocabulary.*"))
    except OSError:
        vocabulary = False
    if not vocabulary:
        whisper_missing.append(str(whisper / "vocabulary.*"))
    return [{"engine": engine, "resources_ready": not missing, "missing": missing,
             "verified": False} for engine, required in
            (("faster_whisper", required_whisper), ("funasr", required_funasr))
            for missing in (whisper_missing if engine == "faster_whisper" else
                [str(path) for path in required if not _present(path)],)]


def _feature_missing(directory, tokenizer=False, feature=False):
    missing = []
    names = ("config.json", "preprocessor_config.json") if feature else ("config.json",)
    missing.extend(str(directory / name) for name in names if not _present(directory / name))
    for candidates in (("pytorch_model.bin", "model.safetensors"),) + (
            (("tokenizer.json", "vocab.txt"),) if tokenizer else ()):
        if not any(_present(directory / name) for name in candidates):
            missing.append(str(directory / ("|".join(candidates))))
    return missing


def model_version_overview(paths=None, _context=None):
    """Current adapter declarations + light local prerequisites for four versions.

    Never reports a model as tested. The training/inference preflights remain
    authoritative; datasets, user weight pairs, device and language options are
    intentionally outside a global component readiness summary.
    """
    paths = paths or get_tool_paths()
    root, registration = _context or _gsv_context(paths)
    model_root = root / "GPT_SoVITS/pretrained_models"
    from .gsv_profile import retained_model_paths
    retained = retained_model_paths()
    weights = {version: [path for path in retained if
               (version == "v2ProPlus" and ("v2ProPlus" in path or "/sv/" in path)) or
               (version == "v4" and "/gsv-v4-pretrained/" in path) or
               (version in V5_VERSIONS and ("s2G" + version + ".pth" in path or
                  "/gsv-v5-pretrained/vocoder.pth" in path))] for version in SUPPORTED_VERSIONS}
    rows = []
    for version in SUPPORTED_VERSIONS:
        source = root / "bundles" / V5_BUNDLE if version in V5_VERSIONS else root
        declared_training = declared_inference = True
        blocked = ""
        if registration is not None:
            declared_training = (version in registration.get("versions", ()) and
                {"gpt_train", "sovits_train"}.issubset(registration.get("capabilities", ())))
            declared_inference = version in registration.get("versions", ()) and "inference" in registration.get("capabilities", ())
            if "installed_versions" not in registration:
                blocked = "error"
            elif not registration.get("enabled") or registration.get("active") is None:
                blocked = "disabled"
            elif not registration.get("trusted"):
                blocked = "error"
        shared_missing = _feature_missing(model_root / "chinese-roberta-wwm-ext-large", tokenizer=True)
        shared_missing += _feature_missing(model_root / "chinese-hubert-base", feature=True)
        shared_missing += [str(root / path) for path in weights[version] if not _present(root / path)]
        shared_missing += [str(model_root / "s1v3.ckpt")] if not _present(model_root / "s1v3.ckpt") else []
        details = []
        try:
            runtime = _runtime_metadata(root, source)
            shared_missing += runtime["missing"]
        except (OSError, ValueError) as exc:
            runtime = {"python": None, "profile_id": None}
            shared_missing.append(str(root / "runtime_selection.json"))
            details.append(str(exc))
        inference_entry = source / "GPT_SoVITS/TTS_infer_pack/TTS.py"
        inference_missing = shared_missing + ([] if _present(inference_entry) else [str(inference_entry)])
        detector = model_root / "fast_langdetect/lid.176.bin"
        if not _present(detector):
            inference_missing.append(str(detector))
        training_files = [source / training_entry(version, kind) for kind in ("gpt_train", "sovits_train")]
        training_files += [source / config_template(version, kind) for kind in ("gpt_train", "sovits_train")]
        training_files += [source / "GPT_SoVITS/prepare_datasets" / name for name in
                          ("1-get-text.py", "2-get-hubert-wav32k.py", "3-get-semantic.py")]
        # Pro Plus needs its discriminator only for training, not inference.
        training_missing = shared_missing + [str(path) for path in training_files if not _present(path)]
        d = str(model_root / "v2Pro/s2Dv2ProPlus.pth")
        inference_missing = [path for path in inference_missing if path != d]
        train_ready = declared_training and not training_missing and not blocked
        infer_ready = declared_inference and not inference_missing and not blocked
        state = blocked or ("not_declared" if not (declared_training or declared_inference) else
                            "resources_ready" if train_ready and infer_ready else "missing_resources")
        rows.append(dict(version=version, declared_training=declared_training,
            declared_inference=declared_inference, training_ready=bool(train_ready),
            inference_ready=bool(infer_ready), state=state,
            missing=list(dict.fromkeys(training_missing + inference_missing)),
            training_missing=list(dict.fromkeys(training_missing)),
            inference_missing=list(dict.fromkeys(inference_missing)), runtime=runtime,
            source_path=str(source), details=details, verified=False,
            declaration_source="registered_manifest" if registration is not None else
                               "version_policy_and_configuration",
            readiness_scope="local_resource_metadata_only"))
    return rows


class DirectorySizeCache:
    """Cancelable metadata-only measurement, with bounded explicit-age caching.

    Nested file changes are not inferred from a parent timestamp. Cached values
    are dated observations (default five minutes), refreshed on demand; they do
    not claim continuous freshness. Only complete uncancelled scans are cached.
    """

    def __init__(self, ttl_seconds=300, max_entries=24):
        self.ttl_seconds = ttl_seconds
        self.max_entries = max(1, int(max_entries))
        self._cache = OrderedDict()
        self._lock = threading.Lock()

    def clear(self, path=None):
        with self._lock:
            if path is None:
                self._cache.clear()
            else:
                path = str(_absolute(path))
                for key in list(self._cache):
                    if key[0] == path:
                        del self._cache[key]

    @staticmethod
    def _cancelled(cancel):
        return bool(cancel() if callable(cancel) else cancel.is_set() if cancel is not None else False)

    def measure(self, path, cancel=None, force=False, categories=None):
        root = _absolute(path)
        result = dict(path=str(root), size_bytes=None, complete=False, cancelled=False,
            errors=[], error_count=0, skipped_links=0, skipped_duplicates=0, file_count=0,
            directory_count=0, categories={}, measured_at=_now(), cached=False,
            size_kind="logical_unique_file_bytes")
        if self._cancelled(cancel):
            result["cancelled"] = True
            return result
        category_paths = []
        for name, paths in (categories or {}).items():
            for candidate in ([paths] if isinstance(paths, (str, os.PathLike)) else paths):
                candidate = _absolute(candidate)
                if candidate == root or root in candidate.parents:
                    category_paths.append((str(name), candidate))
        category_paths.sort(key=lambda row: len(row[1].parts), reverse=True)
        result["categories"] = {name: 0 for name, _ in category_paths}
        result["categories"].setdefault("other", 0)

        def error(path, exc):
            result["error_count"] += 1
            if len(result["errors"]) < 100:
                result["errors"].append({"path": str(path), "error": str(exc)})

        try:
            info = _safe_stat(root)
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("The measured path is not a directory")
        except (OSError, ValueError) as exc:
            error(root, exc)
            return result
        key = (str(root), info.st_dev, info.st_ino,
               tuple((name, str(folder)) for name, folder in category_paths))
        with self._lock:
            cached = self._cache.get(key)
            if not force and cached and time.monotonic() - cached[0] < self.ttl_seconds:
                self._cache.move_to_end(key)
                report = copy.deepcopy(cached[1])
                report["cached"] = True
                return report
        result["size_bytes"] = 0
        stack, seen_dirs, seen_files = [root], set(), set()
        while stack:
            if self._cancelled(cancel):
                result["cancelled"] = True
                break
            current = stack.pop()
            try:
                current_info = _safe_stat(current)
                if _linked(current_info):
                    result["skipped_links"] += 1
                    continue
                identity = (current_info.st_dev, current_info.st_ino) if current_info.st_ino else str(current)
                if identity in seen_dirs:
                    continue
                seen_dirs.add(identity)
                result["directory_count"] += 1
                with os.scandir(current) as entries:
                    for entry in entries:
                        if self._cancelled(cancel):
                            result["cancelled"] = True
                            break
                        candidate = current / entry.name
                        try:
                            item = entry.stat(follow_symlinks=False)
                            if _linked(item):
                                result["skipped_links"] += 1
                            elif stat.S_ISDIR(item.st_mode):
                                stack.append(candidate)
                            elif stat.S_ISREG(item.st_mode):
                                # Windows DirEntry.stat() may expose inode 0;
                                # one additional metadata stat obtains native
                                # file identity, without reading content.
                                if not item.st_ino:
                                    item = candidate.lstat()
                                    if _linked(item):
                                        result["skipped_links"] += 1
                                        continue
                                identity = (item.st_dev, item.st_ino) if item.st_ino else str(candidate)
                                if identity in seen_files:
                                    result["skipped_duplicates"] += 1
                                    continue
                                seen_files.add(identity)
                                result["size_bytes"] += item.st_size
                                result["file_count"] += 1
                                category = next((name for name, folder in category_paths
                                    if candidate == folder or folder in candidate.parents), "other")
                                result["categories"][category] += item.st_size
                        except OSError as exc:
                            error(candidate, exc)
            except (OSError, ValueError) as exc:
                error(current, exc)
            if result["cancelled"]:
                break
        result["complete"] = not result["error_count"] and not result["cancelled"]
        result["measured_at"] = _now()
        if result["complete"]:
            with self._lock:
                self._cache[key] = (time.monotonic(), copy.deepcopy(result))
                self._cache.move_to_end(key)
                while len(self._cache) > self.max_entries:
                    self._cache.popitem(last=False)
        return result
