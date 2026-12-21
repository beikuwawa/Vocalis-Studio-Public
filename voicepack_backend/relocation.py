"""Prove moved managed tools without rewriting historical project evidence."""

import copy
import ntpath
import os
import re
from pathlib import Path, PurePosixPath

from .storage import MANIFEST_JSON_BYTES, contained_path, file_hash, object_hash, read_json
from .tool_paths import LEGACY_GSV_ROOT, MODEL_PATH_KEYS
from .source_baselines import known_legacy_fingerprints


def _same_path(first, second):
    paths = ntpath if os.name == "nt" else os.path
    return paths.normcase(paths.abspath(str(first))) == paths.normcase(paths.abspath(str(second)))


def _relative(path, root):
    # Historical locations may no longer exist or be readable. Their names
    # are evidence in the immutable manifest, not files we need to access.
    paths = ntpath if os.name == "nt" else os.path
    candidate, base = paths.abspath(str(path)), paths.abspath(str(root))
    try:
        if paths.normcase(paths.commonpath((candidate, base))) != paths.normcase(base):
            return None
        return paths.relpath(candidate, base).replace("\\", "/")
    except ValueError:
        return None


def expected_source_fingerprint():
    return object_hash(read_json(Path(__file__).with_name("source_baseline.json"))["files"])


class ComponentProof:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.path = self.root.parent / "component_manifest.json"
        self.document = read_json(self.path, limit=MANIFEST_JSON_BYTES)
        if (self.document.get("schema_version") != 1 or self.document.get("component") != "gsv"
                or not Path(self.document.get("target_root", "")).is_absolute()
                or not Path(self.document.get("source_root", "")).is_absolute()
                or self.document.get("source_fingerprint") not in known_legacy_fingerprints()
                or not isinstance(self.document.get("files"), dict)):
            raise ValueError("GSV复制清单身份或源码指纹不匹配，不能证明历史模型迁移")
        if self.root.name.lower() != "gsv" or self.root.parent.name.lower() != "tool":
            raise ValueError("迁移后的GSV必须位于应用tool/gsv目录")
        self.source = Path(os.path.abspath(self.document["source_root"]))
        self.historical_target = Path(os.path.abspath(self.document["target_root"]))
        self.files = self.document["files"]
        self._entries = {}
        self._target_entries = {}
        self._optional_loaded = False
        for target_relative, record in self.files.items():
            if not isinstance(target_relative, str) or not isinstance(record, dict):
                raise ValueError("GSV复制清单文件条目无效")
            source_relative = record.get("source_relative", target_relative)
            if not isinstance(source_relative, str):
                raise ValueError("GSV复制清单来源路径无效")
            target_relative, source_relative = target_relative.replace("\\", "/"), source_relative.replace("\\", "/")
            for relative in (target_relative, source_relative):
                if not relative or ntpath.isabs(relative) or ".." in PurePosixPath(relative).parts:
                    raise ValueError("GSV复制清单路径不是安全相对路径：%s" % relative)
            if (type(record.get("size")) is not int or record["size"] < 0
                    or not re.fullmatch(r"[a-fA-F0-9]{64}", str(record.get("sha256", "")))
                    or record.get("source_sha256") is not None
                    and not re.fullmatch(r"[a-fA-F0-9]{64}", str(record["source_sha256"]))):
                raise ValueError("GSV复制清单缺少有效大小或SHA-256：%s" % target_relative)
            self._entries.setdefault(source_relative, []).append((target_relative, record))
            self._target_entries.setdefault(target_relative, []).append((target_relative, record))

    def _load_optional_whisper(self):
        if self._optional_loaded:
            return
        from .deployment import HF_REPO, HF_REVISION, WHISPER_FILES
        folder = "tools/asr/models/faster-whisper-large-v3"
        marker = self.document.get("optional_components", {}).get("faster-whisper-large-v3")
        if not isinstance(marker, dict):
            raise ValueError("旧内置Whisper模型缺少独立组件清单，不能迁移")
        if (marker.get("manifest") != "faster_whisper_manifest.json"
                or marker.get("target_relative") != folder or marker.get("revision") != HF_REVISION):
            raise ValueError("Whisper可选组件引用与已审核固定版本不一致")
        path = contained_path(self.root.parent, self.root.parent / marker["manifest"])
        document = read_json(path)
        if (document.get("schema_version") != 1 or document.get("component") != "faster-whisper-large-v3"
                or document.get("repo") != HF_REPO or document.get("revision") != HF_REVISION
                or document.get("status") != "published"
                or document.get("source_fingerprint") != object_hash(WHISPER_FILES)
                or not _same_path(document.get("target_root", ""), self.historical_target / folder)
                or not isinstance(document.get("files"), dict) or set(document["files"]) != set(WHISPER_FILES)):
            raise ValueError("Whisper独立组件身份、指纹或文件集合不能证明迁移")
        for name, expected in WHISPER_FILES.items():
            record = document["files"][name]
            if (not isinstance(record, dict) or record.get("size") != expected["size"]
                    or not re.fullmatch(r"[a-fA-F0-9]{64}", str(record.get("sha256", "")))
                    or expected.get("sha256") and record["sha256"] != expected["sha256"]
                    or expected.get("git_blob") and record.get("git_blob") != expected["git_blob"]):
                raise ValueError("Whisper组件文件与固定审核指纹不一致：%s" % name)
            relative = folder + "/" + name
            previous = self._target_entries.get(relative)
            if previous:
                if any(value.get("sha256") != record["sha256"] or value.get("size") != record["size"] for _, value in previous):
                    raise ValueError("GSV与Whisper清单对同一文件记录冲突：%s" % relative)
            else:
                # It was downloaded into the application's builtin bundle;
                # never claim it came from the original external GSV root.
                self._target_entries[relative] = [(relative, record)]
        self._optional_loaded = True

    def _entry(self, old_relative, from_target=False):
        entries = self._target_entries if from_target else self._entries
        matches = entries.get(old_relative, [])
        if not matches and os.name == "nt":
            matches = [record for name, records in entries.items() if name.casefold() == old_relative.casefold()
                       for record in records]
        if len(matches) != 1:
            raise ValueError("复制清单未唯一记录旧模型文件：%s" % old_relative)
        relative, record = matches[0]
        return contained_path(self.root, self.root / relative), record

    def map_path(self, old_path, verify=False, historical_sha256=None, historical_size=None):
        relative = _relative(old_path, self.source)
        from_target = False
        if relative is None:
            relative = _relative(old_path, self.historical_target)
            from_target = True
        if relative is None:
            raise ValueError("路径不属于已确认的旧GSV目录：%s" % old_path)
        if from_target and relative.startswith("tools/asr/models/faster-whisper-large-v3"):
            prefix = "tools/asr/models/faster-whisper-large-v3/"
            if (self.document.get("optional_components", {}).get("faster-whisper-large-v3")
                    or not any(name.startswith(prefix) for name in self._target_entries)):
                self._load_optional_whisper()
        target = contained_path(self.root, self.root / relative)
        if target.is_dir():
            entries = self._target_entries if from_target else self._entries
            prefix = relative.rstrip("/") + "/"
            members = [(key, records[0][1]) for key, records in entries.items()
                       if (key.casefold().startswith(prefix.casefold()) if os.name == "nt" else key.startswith(prefix))]
            if not members:
                raise ValueError("复制清单未记录旧模型目录：%s" % old_path)
            for _key, record in members:
                child = _key
                self.map_path((self.historical_target if from_target else self.source) / child, verify=verify)
            return str(target)
        target, record = self._entry(relative, from_target)
        if not target.is_file() or target.stat().st_size != record.get("size"):
            raise ValueError("迁移后的模型文件缺失或大小改变：%s" % target)
        source_hash = record.get("sha256") if from_target else record.get("source_sha256") or record.get("sha256")
        if historical_sha256 is not None and historical_sha256 != source_hash:
            raise ValueError("历史模型SHA-256与复制来源不一致：%s" % old_path)
        source_size = record.get("size") if from_target else record.get("source_size", record.get("size"))
        if historical_size is not None and historical_size != source_size:
            raise ValueError("历史模型大小与复制来源不一致：%s" % old_path)
        if verify and file_hash(target) != record.get("sha256"):
            raise ValueError("迁移后的模型SHA-256与复制清单不一致：%s" % target)
        return str(target)


def relocate_parameters(parameters, target_root, verify=False):
    """Map only copied old tool references; user-selected external paths survive."""
    result, changes, proof = copy.deepcopy(parameters), {}, None
    target_root = Path(target_root).resolve()
    # Current builtin and portable relative defaults cannot refer to a moved
    # component. Avoid parsing the large copy inventory on ordinary submits.
    if not any(isinstance(result.get(key), str) and result[key] and Path(result[key]).is_absolute()
               and _relative(result[key], target_root) is None for key in MODEL_PATH_KEYS):
        return result, changes
    manifest = target_root.parent / "component_manifest.json"
    sources = [LEGACY_GSV_ROOT.absolute()]
    if manifest.is_file():
        proof = ComponentProof(target_root)
        sources = [proof.source, proof.historical_target]
    for key in MODEL_PATH_KEYS:
        value = result.get(key)
        if not isinstance(value, str) or not value or not Path(value).is_absolute():
            continue
        if _relative(value, target_root) is not None:
            continue
        if not any(_relative(value, source) is not None for source in sources):
            continue
        if proof is None:
            raise ValueError("尚无可信GSV复制清单，不能迁移旧模型引用：%s" % value)
        mapped = proof.map_path(value, verify=verify)
        result[key] = mapped
        changes[key] = {"source": value, "target": mapped}
    return result, changes


def normalize_request(request, target_root):
    result = copy.deepcopy(request)
    root = Path(target_root).resolve()
    previous = result.get("inputs", {}).get("gsv_root", "")
    result["parameters"], changes = relocate_parameters(result["parameters"], root)
    result["inputs"]["gsv_root"] = str(root)
    if changes or previous and not _same_path(previous, root):
        relocation = dict(result.get("relocation") or {})
        relocation.update(source_root=previous, target_root=str(root), references=changes,
                          historical_records_modified=False)
        manifest = root.parent / "component_manifest.json"
        if manifest.is_file():
            relocation.update(component_manifest=str(manifest), manifest_sha256=file_hash(manifest))
        result["relocation"] = relocation
    return result


def validate_request_relocation(request):
    """Check copied bytes for a historical retry in the background worker."""
    relocation = request.get("relocation") or {}
    references = relocation.get("references") or {}
    if not references:
        return
    proof = ComponentProof(request["inputs"]["gsv_root"])
    expected_manifest = relocation.get("manifest_sha256")
    if expected_manifest and file_hash(proof.path) != expected_manifest:
        raise ValueError("GSV迁移清单在任务提交后发生改变，请重新提交")
    for key, reference in references.items():
        if key not in MODEL_PATH_KEYS or not isinstance(reference, dict):
            raise ValueError("任务迁移引用格式无效")
        target = proof.map_path(reference["source"], verify=True)
        if (not _same_path(target, reference["target"])
                or not _same_path(target, request["parameters"].get(key, ""))):
            raise ValueError("任务迁移引用与冻结模型参数不一致：%s" % key)


def model_identities_match(old, current, target_root, historical_hashes=None, source_fingerprint=None, verify=True):
    """Stat identities can move only with saved hashes and actual copied bytes."""
    if old == current:
        return True
    if not isinstance(old, dict) or set(old) != set(current):
        return False
    proof = ComponentProof(target_root)
    from .gsv_profile import source_identities_compatible
    if not source_identities_compatible(source_fingerprint, proof.document["source_fingerprint"]):
        raise ValueError("历史数据集源码指纹与迁移组件不同，不能复用")
    historical_hashes = historical_hashes or {}
    for key in old:
        if len(old[key]) != len(current[key]):
            return False
        hashes = {entry["path"]: entry for entry in historical_hashes.get(key, [])}
        for previous, new in zip(old[key], current[key]):
            if previous == new:
                continue
            previous_hash = previous.get("sha256") or hashes.get(previous["path"], {}).get("sha256")
            if not previous_hash:
                raise ValueError("历史模型缺少已保存SHA-256，不能安全迁移复用：%s" % previous["path"])
            mapped = proof.map_path(previous["path"], verify=verify,
                                    historical_sha256=previous_hash, historical_size=previous["size"])
            if not _same_path(mapped, new["path"]) or previous["size"] != new["size"]:
                return False
            if new.get("sha256") is not None and new["sha256"] != previous_hash:
                return False
    return True
