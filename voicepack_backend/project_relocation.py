"""Explicit address resolution for verified project copies.

Callers retain original requests and confirmation hashes. This module never
rewrites JSON, transcript text, manifests, history, or a scope digest.
"""
import hashlib
import json
import copy
import re
from functools import lru_cache
from pathlib import Path

from .project_paths import project_descriptor_path, read_project_descriptor


class ProjectRelocationError(ValueError):
    pass


def legacy_recorded_root(root, config=None):
    """Read-only old-layout rename support, based on owned frozen requests.

    No folder-name inference. Multiple historical roots are ambiguous and must
    be resolved by the verified migration rather than selecting one silently.
    """
    root = Path(root).resolve()
    config = config or read_project_descriptor(root)
    if config.get('layout_version', 1) != 1:
        return None
    signature = []
    for speaker in config.get('speakers', []):
        directory = root/'speakers'/speaker['id']/'tasks'
        if directory.is_dir():
            signature.extend((speaker['id'], str(path), path.stat().st_mtime_ns, path.stat().st_size)
                for path in sorted(directory.glob('*/request.json')))
    if not signature:
        return None
    from .project_paths import project_identity
    return _legacy_root(str(root), project_identity(root,config), tuple(signature))


@lru_cache(maxsize=32)
def _legacy_root(root, identity, signature):
    roots = set()
    for speaker, filename, _mtime, _size in signature:
        path = Path(filename)
        request = json.loads(path.read_text('utf-8-sig'))
        if (request.get('project_id') != identity or request.get('speaker_id') != speaker
                or request.get('task_id') != path.parent.name):
            raise ProjectRelocationError('旧项目请求的身份不一致，不能推断原位置：'+filename)
        recorded = Path(request['project_path'])
        if not recorded.is_absolute():
            raise ProjectRelocationError('旧项目请求缺少绝对根目录')
        recorded = recorded.resolve()
        if recorded != Path(root):
            roots.add(str(recorded))
    if len(roots)>1:
        raise ProjectRelocationError('旧项目包含多个历史根目录；请从已确认的位置执行规范化迁移，未猜测路径')
    return next(iter(roots), None)


def relocation_proof(root):
    root = Path(root).resolve()
    config_path = project_descriptor_path(root)
    if not config_path.is_file():
        return None
    config = json.loads(config_path.read_text(encoding="utf-8-sig"))
    return _read_relocation_proof(root, config)[0]


def _read_relocation_proof(root, config):
    reference = config.get("relocation_proof")
    if not reference:
        return None, None, None
    relative = Path(reference)
    if relative.is_absolute() or ".." in relative.parts:
        raise ProjectRelocationError("项目迁移证明地址无效")
    path = (root / relative).resolve()
    path.relative_to(root)
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != config.get("relocation_proof_sha256"):
        raise ProjectRelocationError("项目迁移证明已改变，未解析历史地址")
    proof = json.loads(data)
    if proof.get("schema_version") != 1 or proof.get("project_id") != config.get("project_id"):
        raise ProjectRelocationError("迁移证明版本或项目归属错误")
    return proof, path, data


class _ProjectPathContext:
    """One record's read-only metadata snapshot, never a cross-request cache.

    A format task may list hundreds of output paths twice. All of those fields
    must use the same descriptor/proof, rather than rereading both for each
    field (and potentially combining different relocation revisions).
    """
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.config_path = project_descriptor_path(self.root)
        self.config_bytes = self.config_path.read_bytes() if self.config_path.is_file() else None
        self.config = json.loads(self.config_bytes.decode("utf-8-sig")) if self.config_bytes is not None else {}
        self.proof, self.proof_path, self.proof_bytes = _read_relocation_proof(self.root, self.config)
        anchors = [self.config.get("recorded_root")] + self.config.get("recorded_roots", [])
        self.anchors = [Path(anchor).resolve() for anchor in anchors if anchor]
        destination = self.proof.get("destination_root") if self.proof else None
        self.proof_destination = Path(destination).resolve() if destination else None
        # 迁移证明的 origins 在一条读取链里会被逐字段重复取用；同一个 source_root
        # 每问一次都要付一次 GetFinalPathNameByHandle（1000 行标注实测 ~0.6ms/次）。
        self.origin_roots = {}

    def verify_unchanged(self):
        if project_descriptor_path(self.root) != self.config_path:
            raise ProjectRelocationError("项目描述入口在读取期间发生变化，未采用混合路径记录")
        current = self.config_path.read_bytes() if self.config_path.is_file() else None
        if current != self.config_bytes:
            raise ProjectRelocationError("项目描述在读取任务期间发生变化，请重新打开；未采用混合路径记录")
        if self.proof_path is not None and self.proof_path.read_bytes() != self.proof_bytes:
            raise ProjectRelocationError("项目迁移证明在读取任务期间发生变化，未采用过期路径记录")


def project_path_context(root):
    """批量逐字段解析用的上下文（一次读描述符与迁移证明）。

    逐行调 `resolve_project_path` 而不带上下文时，每行都要重读+重解析描述符、
    重读迁移证明并重新 resolve 根与锚点：2026-10-26 实测 1000 行标注的
    `AnnotationStore.read_manifest` 因此花 7.4s（每行 ~7ms），打开校对窗口与每次
    导入/保存都付这份重复 IO。上下文是只读快照，语义与逐次读取一致，且
    `verify_unchanged()` 保证不会在一批里混用两份描述符/证明（比逐行读更强）。
    """
    return _ProjectPathContext(root)


def _managed_missing_raw_address(root, path, config):
    """Recognize only an owned retired compact raw *address*, never its bytes.

    Domain adoption validators still require the original inventory/registry,
    consent and actual processed asset SHA. Read raw metadata here to avoid a
    track/land view recursively invoking this resolver while projecting itself.
    """
    from .project_paths import ProjectPaths, processing_path
    from .storage import read_audio_track_index, read_json, object_hash, safe_id
    pool = (processing_path(root, "cache") / "raw").resolve()
    if path.parent != pool or root not in path.parents or path.suffix != ".wav":
        return False
    paths = ProjectPaths(root, config)
    anchors = [root] + [Path(value).resolve() for value in
        [config.get("recorded_root")] + config.get("recorded_roots", []) if value]

    def metadata(address, *, track_index=False):
        if not address.is_file() or address.is_symlink():
            return None
        if track_index:
            return read_audio_track_index(address)
        if address.stat().st_size > 64 * 1024 * 1024:
            return None
        value = read_json(address)
        return value if isinstance(value, dict) else None

    def same_address(value, expected):
        if not isinstance(value, str) or not value:
            return False
        address = Path(value)
        if ".." in address.parts:
            return False
        if not address.is_absolute():
            return (root / address).resolve() == expected
        address = address.resolve()
        for anchor in anchors:
            try:
                relative = address.relative_to(anchor)
            except ValueError:
                continue
            if (root / relative).resolve() == expected:
                return True
        return False

    for speaker in config.get("speakers", []):
        identifier = safe_id(speaker.get("id"), "说话人 ID")
        prefix = identifier + "__"
        if not path.name.startswith(prefix):
            continue
        parts = path.name[len(prefix):].rsplit("__", 1)
        if len(parts) != 2:
            return False
        token, tail = parts
        safe_id(token, "任务或来源 ID")
        generated = re.fullmatch(r"item_([0-9]{4,})\.wav", tail)
        if generated:
            index = int(generated[1])
            if index < 1 or tail != "item_%04d.wav" % index:
                return False
            request = metadata(paths.speaker(identifier, "tasks") / token / "request.json")
            if (not request or any(request.get(key) != expected for key, expected in
                    (("project_id", config.get("project_id")), ("speaker_id", identifier),
                     ("task_id", token), ("kind", "inference")))
                    or not request.get("project_path")
                    or Path(request["project_path"]).resolve() not in anchors):
                return False
            parameters = request.get("parameters", {})
            raw_items = parameters.get("items")
            if raw_items is None:
                texts = parameters.get("texts", [parameters.get("text", "")])
                return isinstance(texts, list) and index <= len(texts) and isinstance(texts[index - 1], str)
            if not isinstance(raw_items, list):
                return False
            return any(int(row.get("index", number) if isinstance(row, dict) else number) == index
                       for number, row in enumerate(raw_items, 1))
        if tail != "source.wav" or config.get("category") != "land":
            return False
        from . import audio_state
        sql = audio_state.enabled(root)
        land = (audio_state.read_index(root, "land", keys={"sources": [token]}) if sql
                else metadata(paths.record("land_voicepack.json")))
        registered = (land or {}).get("sources", {}).get(token)
        if (not isinstance(registered, dict)
                or (not sql and (land or {}).get("project_id") != config.get("project_id"))
                or any(registered.get(key) != expected for key, expected in
                    (("project_id", config.get("project_id")), ("speaker_id", identifier),
                     ("source_id", token), ("task_id", token), ("source_kind", "external"),
                     ("source_storage", "flat-land-source-cache-v1")))
                or not same_address(registered.get("audio_path"), path)):
            return False
        tracks = (audio_state.read_index(root, "tracks", filters={"bases": {"task_id": token}}) if sql
                  else metadata(paths.record("audio_tracks.json"), track_index=True) or {})
        for base in tracks.get("bases", {}).values():
            receipt = base.get("source_adoption", {})
            sha = base.get("base_sha256", "")
            if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{64}", sha):
                continue
            asset = root / "语音/音频资产" / (sha + ".wav")
            if (base.get("project_id") == config.get("project_id") and base.get("speaker_id") == identifier
                    and base.get("task_id") == token and base.get("audio_storage") == "content-addressed-audio-v1"
                    and receipt.get("schema_version") == 1
                    and receipt.get("raw_storage") == "flat-land-source-cache-v1"
                    and receipt.get("source_id") == token
                    and receipt.get("registered_source_identity") == object_hash(registered)
                    and receipt.get("source_sha256") == registered.get("sha256")
                    and receipt.get("adopted_asset_sha256") == sha
                    and same_address(receipt.get("source_path"), path)
                    and same_address(receipt.get("adopted_asset_path"), asset)
                    and same_address(base.get("base_audio_path"), asset)):
                return True
        return False
    return False


def resolve_project_path(root, value, *, expected_sha256=None, _context=None):
    """Resolve one known path field; external values remain external.

    The caller chooses the field and still checks its domain ownership. A
    migrated internal file cannot fall back to the old directory if missing.
    """
    if _context is not None and Path(root) != _context.root:
        raise ProjectRelocationError("任务路径解析上下文不属于所选项目")
    root = _context.root if _context is not None else Path(root).resolve()
    path = Path(value)
    relative_input = path.as_posix() if not path.is_absolute() else None
    if not path.is_absolute():
        if ".." in path.parts:
            raise ProjectRelocationError("项目相对引用越界")
        path = root / path
    path = path.resolve()
    original_absolute = path
    proof = _context.proof if _context is not None else relocation_proof(root)
    mapped = None
    config_path = _context.config_path if _context is not None else project_descriptor_path(root)
    config = (_context.config if _context is not None else
              json.loads(config_path.read_text(encoding="utf-8-sig")) if config_path.is_file() else {})
    # New layout snapshots can contain absolute runtime paths. A descriptor's
    # recorded root binds those addresses after a user relocates this project.
    anchors = (list(_context.anchors) if _context is not None else
               [config.get("recorded_root")] + config.get("recorded_roots", []))
    if not config.get('recorded_root') and path != root and root not in path.parents:
        old_root = legacy_recorded_root(root, config)
        if old_root:
            anchors.append(Path(old_root).resolve() if _context is not None else old_root)
    if proof and proof.get("destination_root"):
        anchors.append(_context.proof_destination if _context is not None else proof["destination_root"])
    for anchor in anchors:
        if not anchor:
            continue
        anchor_path = anchor if _context is not None else Path(anchor).resolve()
        if anchor_path == root:
            continue
        try:
            relative = path.relative_to(anchor_path)
        except ValueError:
            continue
        path = (root / relative).resolve()
        path.relative_to(root)
        break
    def origin_root(entry):
        """迁移证明里历史根的同一条读取链解析（带上下文时逐个原址只 resolve 一次）。"""
        raw = str(entry["source_root"])
        if _context is None:
            return Path(raw).resolve()
        cached = _context.origin_roots.get(raw)
        if cached is None:
            cached = Path(raw).resolve()
            _context.origin_roots[raw] = cached
        return cached

    for origin in ([proof] + proof.get("origins", [])) if proof else []:
        relative = None
        if relative_input is not None and (relative_input in origin.get("files", {}) or relative_input in origin.get("directories", {})):
            relative = relative_input
        else:
            try:
                relative = original_absolute.relative_to(origin_root(origin)).as_posix()
            except ValueError:
                try:
                    relative = path.relative_to(origin_root(origin)).as_posix()
                except ValueError:
                    pass
        if relative is not None:
            if origin_root(origin) == root:
                # An explicitly checked in-place migration has current paths
                # under the same root as its historical aliases. A mapped
                # destination is already current; never map it a second time.
                targets = {row.get("destination") for row in origin.get("files", {}).values()
                           if isinstance(row, dict)} | set(origin.get("directories", {}).values())
                if relative in targets:
                    old = origin.get("files", {}).get(relative)
                    if isinstance(old, dict) and old.get("destination") != relative:
                        raise ProjectRelocationError("原址迁移地址同时是其他资源的历史别名，不能安全区分：" + relative)
                    break
            row = origin.get("files", {}).get(relative)
            destination = row.get("destination") if isinstance(row, dict) else origin.get("directories", {}).get(relative)
            if destination is None and relative in origin.get('missing_archive_inputs', {}):
                destination = origin['missing_archive_inputs'][relative]
            if (destination is None and origin.get("in_place") is True
                    and origin.get("kind") == "compact-v1"
                    and origin_root(origin) == root
                    and relative not in origin.get("files", {})
                    and relative not in origin.get("directories", {})):
                from .project_paths import compact_storage
                old_prefixes = [Path(old) for old, new in origin.get("directories", {}).items()
                                if old != "." and old != new]
                if (compact_storage(descriptor=config)
                        and not any(Path(relative) == old or old in Path(relative).parents for old in old_prefixes)
                        and (path.exists() or _managed_missing_raw_address(root, path, config))):
                    # New files created after an in-place migration are not
                    # historical aliases. Still require ordinary ownership and
                    # expected-content validation in the calling domain.
                    break
            if destination is None:
                raise ProjectRelocationError("历史内部引用没有已验证迁移地址：" + relative)
            target = Path(destination)
            if target.is_absolute() or ".." in target.parts:
                raise ProjectRelocationError("迁移目标引用越界")
            path = (root / target).resolve()
            path.relative_to(root)
            mapped = row
            break
    if expected_sha256:
        if mapped and mapped.get("sha256") != expected_sha256:
            raise ProjectRelocationError("资源内容身份不匹配迁移证明")
        from .storage import file_hash
        if not path.is_file() or file_hash(path) != expected_sha256:
            raise ProjectRelocationError("迁移资源缺失或内容已改变：" + str(path))
    return path


def equivalent_project_path(root, left, right):
    return resolve_project_path(root, left) == resolve_project_path(root, right)


def internal_reference(root, path):
    """Used explicitly by new resource records; external references stay absolute."""
    root, path = Path(root).resolve(), Path(path).resolve()
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def audio_item_view(root, item, *, _context=None):
    """Current generated item addresses only; EDL and decision hashes stay raw."""
    value = copy.deepcopy(item)
    for field in ("path", "audio_path", "request_task_path", "edit_manifest", "original_path"):
        if value.get(field):
            value[field] = str(resolve_project_path(root, value[field], _context=_context))
    return value


def preparation_record_view(root, record, *, _context=None):
    value = copy.deepcopy(record)
    for field in ("audio_path", "source_path", "original_path", "manifest_path", "job_manifest_path"):
        if value.get(field):
            value[field] = str(resolve_project_path(root, value[field], _context=_context))
    if value.get("project_path"):
        value["project_path"] = str(Path(root).resolve())
    # Identity scopes and explicit user confirmations retain their original
    # bytes. Only outer operational addresses are a view.
    if value.get("source_item"):
        value["source_item"] = audio_item_view(root, value["source_item"], _context=_context)
    return value


def track_record_view(root, record, *, _context=None):
    # Base, edit, clip and delivery fields often refer to the same WAV.
    paths = {}

    def resolved(raw):
        if raw not in paths:
            paths[raw] = str(resolve_project_path(root, raw, _context=_context))
        return paths[raw]

    value = copy.deepcopy(record)
    for field in ("audio_path", "base_audio_path", "source_path", "raw_source_path", "original_path", "edit_manifest",
                  "delivery_path", "gain_source_path"):
        if value.get(field):
            value[field] = resolved(value[field])
    value["project_path"] = str(_context.root if _context is not None else Path(root).resolve())
    if isinstance(value.get("edit_state"), dict) and value["edit_state"].get("original_path"):
        value["edit_state"]["original_path"] = resolved(value["edit_state"]["original_path"])
    # source_item and manual_confirmation are immutable evidence, not address
    # objects. Do not rewrite their original EDL or recompute scope_hash.
    return value


def track_record_storage(root, record):
    value = copy.deepcopy(record)
    for field in ("audio_path", "base_audio_path", "source_path", "raw_source_path", "original_path", "edit_manifest",
                  "delivery_path", "gain_source_path"):
        if value.get(field):
            value[field] = internal_reference(root, value[field])
    value["project_path"] = "."
    if isinstance(value.get("edit_state"), dict) and value["edit_state"].get("original_path"):
        value["edit_state"]["original_path"] = internal_reference(root, value["edit_state"]["original_path"])
    return value


def task_record_view(root, record):
    """Explicit TaskRecord schema view. Stored state/request bytes are untouched."""
    context = _ProjectPathContext(root)
    root = context.root
    def resolve(value):
        return resolve_project_path(root, value, _context=context)
    value = copy.deepcopy(record)
    request = value["request"]
    if resolve(request["project_path"]) != root:
        raise ProjectRelocationError("历史任务不属于所选项目")
    request["project_path"] = str(root)
    value["task_dir"] = str(resolve(value["task_dir"]))
    for field in ("resume_from",):
        if request.get(field):
            request[field] = str(resolve(request[field]))
    request["expected_outputs"] = [str(resolve(name)) for name in request.get("expected_outputs", [])]
    for field in ("audio_dir", "list_path", "source_list_path", "ref_audio_path", "source_ref_audio_path",
                  "gpt_export", "sovits_export", "gpt_run", "sovits_run", "annotation_metadata_path"):
        name = request.get("inputs", {}).get(field)
        if name and Path(name).is_absolute():
            request["inputs"][field] = str(resolve(name))
    for field in ("aux_ref_audio_paths", "source_aux_ref_audio_paths"):
        if field in request.get("inputs", {}):
            request["inputs"][field] = [str(resolve(name)) for name in request["inputs"][field]]
    value["outputs"] = [str(resolve(name)) for name in value.get("outputs", [])]
    result = value.get("result_data", {})
    for field in ("audio_path", "dataset_dir", "model_dir", "config_path", "metadata_path", 'manifest_path', 'transcript_path', 'source_audio_path', "list_path", "final_export", "final_checkpoint"):
        if result.get(field):
            result[field] = str(resolve(result[field]))
    for field in ("outputs", "exports", "checkpoints"):
        if field in result:
            result[field] = [str(resolve(name)) for name in result[field]]
    for field in ("items", "audios"):
        if isinstance(result.get(field), list):
            result[field] = [audio_item_view(root, row, _context=context) for row in result[field]]
    context.verify_unchanged()
    return value


def training_draft_view(root, document):
    """Resolve only training input and model-reference fields, never text."""
    value = copy.deepcopy(document)
    from .project_paths import project_layout
    legacy = project_layout(root) == 1
    for speaker in value.get("speakers", {}).values():
        for field in ("audio_dir", "list_path", "asr_metadata_path"):
            if speaker.get(field) and (not legacy or Path(speaker[field]).is_absolute()):
                speaker[field] = str(resolve_project_path(root, speaker[field]))
        for profile in speaker.get("profiles", {}).values():
            for field in ("pretrained_g", "pretrained_d", "pretrained_gpt", "bert_path", "ssl_path"):
                # Relative model refs belong to the shared GSV bundle, not the project.
                if profile.get(field) and Path(profile[field]).is_absolute():
                    profile[field] = str(resolve_project_path(root, profile[field]))
    return value


def model_identity_view(root, identity, historical_hashes=None):
    """Relocate project model identities only after proving saved byte identity.

    This is an address view, not a newly asserted content or source fingerprint.
    Shared bundle and external model identities are left to their own validator.
    """
    value = copy.deepcopy(identity)
    if not isinstance(value, dict):
        return value
    for key, rows in value.items():
        hashes = {row['path']: row.get('sha256') for row in (historical_hashes or {}).get(key, [])}
        for row in rows:
            old = row['path']
            target = resolve_project_path(root, old)
            if target == Path(old).resolve():
                continue
            digest = row.get('sha256') or hashes.get(old)
            if not digest:
                raise ProjectRelocationError('历史项目模型缺少 SHA，不能证明迁移等价：' + old)
            target = resolve_project_path(root, old, expected_sha256=digest)
            if target.stat().st_size != row['size']:
                raise ProjectRelocationError('历史项目模型大小不一致：' + old)
            row['path'] = str(target)
    return value


def dataset_inputs_match(root, manifest, samples):
    """Prove unchanged historical inputs, including each audio's content hash.

    This is used only when the original path-bearing signature differs. The
    old signature itself is authenticated before resolving any addresses.
    """
    from .storage import object_hash, file_hash
    config = read_project_descriptor(root)
    if not (relocation_proof(root) or config.get('recorded_root') or legacy_recorded_root(root, config)):
        return False
    fields = ("name", "path", "speaker_label", "language", "text", "size", "mtime_ns")
    original = [{key: row[key] for key in fields} for row in manifest.get("samples", [])]
    if object_hash(original) != manifest.get("input_signature") or len(original) != len(samples):
        return False
    expected = manifest.get("sample_hashes", {})
    for old, current in zip(original, samples):
        path = resolve_project_path(root, old["path"])
        if (path != Path(current["path"]).resolve()
                or any(old[key] != current[key] for key in fields if key != "path")
                or not expected.get(old["name"]) or file_hash(path) != expected[old["name"]]):
            return False
    return True
