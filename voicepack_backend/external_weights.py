"""Read official export format declarations without importing Torch or running a checkpoint."""
import ast
import hashlib
import io
import os
import pickletools
import stat
import zipfile
from functools import lru_cache
from pathlib import Path

from .local_gsv import model_paths, resolve_local_gsv
from .storage import file_hash


def file_identity(path):
    info = Path(path).stat()
    if not stat.S_ISREG(info.st_mode) or not info.st_size:
        raise ValueError("权重文件为空或不是普通文件：" + str(path))
    # st_dev differs in width between the Windows service and the external Python.
    device = info.st_dev & 0xFFFFFFFF if os.name == "nt" else info.st_dev
    return (device, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@lru_cache(maxsize=8)
def _format_tables(script, identity):
    tables = {}
    for node in ast.parse(script.read_text(encoding="utf-8-sig")).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            key = node.targets[0].id
            if key in ("head2version", "hash_pretrained_dict"):
                tables[key] = ast.literal_eval(node.value)
    if set(tables) != {"head2version", "hash_pretrained_dict"}:
        raise ValueError("当前 GSV 的 process_ckpt.py 未提供已支持的 SoVITS 格式映射。")
    return tables


class _TorchArchive(io.BufferedReader):
    """The upstream exporter replaces only the leading PK with its version tag."""
    def read(self, size=-1):
        start = self.tell()
        data = super().read(size)
        if start < 2:
            count = min(len(data), 2 - start)
            return b"PK"[start:start + count] + data[count:]
        return data


def _declared_training_base(path):
    # Inspect literal metadata only. No tensor storage, pickle globals or reducers run here.
    with _TorchArchive(io.FileIO(path, "rb")) as stream, zipfile.ZipFile(stream) as archive:
        metadata = [m for m in archive.infolist() if m.filename.endswith("/data.pkl")]
        if len(metadata) != 1 or metadata[0].file_size > 4 * 1024 * 1024:
            return ""
        pending = False
        references = set()
        for opcode, value, _ in pickletools.genops(archive.read(metadata[0])):
            if opcode.name in ("BINPUT", "LONG_BINPUT", "MEMOIZE"):
                continue
            if pending and isinstance(value, str) and opcode.name in ("BINUNICODE", "SHORT_BINUNICODE", "BINUNICODE8"):
                references.add(value)
            pending = value == "pretrained_s2G"
    return references.pop() if len(references) == 1 else ""


@lru_cache(maxsize=32)
def _inspect(path, identity, script, script_identity):
    tables = _format_tables(script, script_identity)
    with path.open("rb") as stream:
        prefix = stream.read(8192)
    row = tables["hash_pretrained_dict"].get(hashlib.md5(prefix).hexdigest())
    if row is None:
        row = tables["head2version"].get(prefix[:2])
    if not isinstance(row, (list, tuple)) or len(row) != 3 or type(row[2]) is not bool:
        return "", "unknown", ""
    training_base = ""
    if row[1] == "v4" and row[2]:
        try:
            training_base = _declared_training_base(path)
        except (OSError, ValueError, EOFError, RuntimeError, zipfile.BadZipFile):
            pass
    if file_identity(path) != identity:
        raise ValueError("SoVITS 权重在识别期间发生变化，请重新选择。")
    return str(row[1]), "lora" if row[2] else "full", training_base


def inspect_external_sovits(sovits_path, *, version=None, profile=None):
    path = Path(sovits_path)
    if not path.is_absolute() or path.suffix.lower() != ".pth":
        raise ValueError("请选择本地 SoVITS 推理权重（.pth）。")
    path = path.resolve(strict=True)
    identity = file_identity(path)
    if profile is None:
        profile = resolve_local_gsv(version or "v2ProPlus")
    script = Path(profile["root"]) / "GPT_SoVITS/process_ckpt.py"
    detected, kind, training_base = _inspect(path, identity, script, file_identity(script))
    return {"detected_version": detected, "weight_type": kind, "sovits_identity": list(identity),
            "training_base": training_base}


@lru_cache(maxsize=8)
def _supports_external_lora(script, identity):
    for cls in ast.parse(script.read_text(encoding="utf-8-sig")).body:
        if isinstance(cls, ast.ClassDef) and cls.name == "TTS":
            method = next((m for m in cls.body if isinstance(m, ast.FunctionDef) and m.name == "init_vits_weights"), None)
            if method:
                names = {node.id for node in ast.walk(method) if isinstance(node, ast.Name)}
                attrs = {node.attr for node in ast.walk(method) if isinstance(node, ast.Attribute)}
                return ({"load_sovits_new", "get_peft_model", "get_sovits_version_from_path_fast"} <= names
                        and {"default_configs", "merge_and_unload"} <= attrs)
    return False


@lru_cache(maxsize=8)
def _base_sha(path, identity):
    digest = file_hash(path)
    if file_identity(path) != identity:
        raise ValueError("v4 底模在核对期间发生变化，请重新选择。")
    return digest


def external_v4_base(base_path=None, *, saved=None, detection, profile=None):
    from .setup_assets import MODEL_FILES

    if profile is None:
        profile = resolve_local_gsv("v4", "inference")
    source = Path(profile["root"]).resolve()
    loader = source / "GPT_SoVITS/TTS_infer_pack/TTS.py"
    if not _supports_external_lora(loader, file_identity(loader)):
        raise ValueError("当前 GSV 推理入口不支持已适配的 v4 底模加载与 LoRA 合并。")
    default = Path(model_paths(profile, "v4")["pretrained_g"])
    base = Path(base_path) if base_path else default
    if not base.is_absolute() or base.suffix.lower() != ".pth" or not base.is_file():
        raise ValueError("缺少 v4 LoRA 的训练底模，请指定可核对的 .pth：" + str(base))
    base = base.resolve()
    identity = file_identity(base)
    canonical = default.relative_to(Path(profile["shared"]))
    pinned = MODEL_FILES[canonical.relative_to("GPT_SoVITS/pretrained_models").as_posix()]
    declared = detection.get("training_base")
    if not declared:
        raise ValueError("LoRA 未提供可核对的 pretrained_s2G 训练底模记录。")
    if Path(declared) != canonical:
        # A nonstandard training reference must point at the very same file.
        recorded = Path(declared)
        if not recorded.is_absolute():
            recorded = source / recorded
        if not recorded.is_file() or not recorded.samefile(base):
            raise ValueError("LoRA 登记的训练底模与所选文件无法对应：" + declared)
    receipt = {"path": str(base), "sha256": pinned["sha256"], "file_identity": list(identity),
               "source_root": str(source)}
    if saved != receipt and (identity[2] != pinned["size"] or _base_sha(base, identity) != pinned["sha256"]):
        raise ValueError("所选底模与这份 LoRA 使用的官方 v4 底模 SHA-256 不匹配：" + str(base))
    return receipt
