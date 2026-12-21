"""Read/install the standalone Windows ASR runtime without executing package code."""

import argparse
from contextlib import ExitStack, contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import tempfile
from zipfile import BadZipFile

from .application_paths import optional_component_directory
from .storage import exclusive_store_lease, file_hash, publish_new_directory, read_json, write_json


COMPONENT = "asr_runtime"
RELEASE = "2026-11-28"
TRUST_PATH = Path(__file__).with_name("asr_runtime_releases.json")
ENGINES = ("faster_whisper", "funasr")
PACKAGE_LABELS = {"faster_whisper": "Faster Whisper", "funasr": "FunASR", "qwen_asr": "Qwen-ASR"}
PACKAGE_ENGINES = tuple(PACKAGE_LABELS)
_INTERPRETER = "runtime/python.exe"
_MODULES = {
    "faster_whisper": ("faster_whisper/__init__.py", "ctranslate2/__init__.py"),
    "funasr": ("funasr/__init__.py", "torch/__init__.py", "torchaudio/__init__.py"),
    "qwen_asr": ("qwen_asr/__init__.py", "torch/__init__.py", "transformers/__init__.py"),
}


class DirectoryCommitError(RuntimeError):
    def __init__(self, source, target, error):
        super().__init__("解压成功，安装目录提交失败")
        self.source = source
        self.target = target
        self.error = error


def component_root(data_dir=None):
    return optional_component_directory(COMPONENT, RELEASE, data_dir=data_dir)


def _releases():
    return read_json(TRUST_PATH, limit=65_536)["releases"]


def _required_files(engines):
    return (_INTERPRETER, *("runtime/Lib/site-packages/" + path
                            for engine in engines for path in _MODULES[engine]))


def component_receipt(root=None):
    root = Path(root) if root is not None else component_root()
    try:
        receipt = read_json(root / "install.json", limit=16_384)
        if (receipt["component"] == COMPONENT and receipt["version"] == RELEASE
                and any(record.get("component", COMPONENT) == COMPONENT and record["version"] == RELEASE
                        and record["archive_sha256"] == receipt["archive_sha256"]
                        and record["engines"] == receipt["engines"] for record in _releases())
                and all((root / name).is_file() for name in _required_files(receipt["engines"]))):
            return receipt
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def runtime_binding(*, data_dir=None):
    root = component_root(data_dir)
    receipt = component_receipt(root)
    if receipt is None:
        raise ValueError("未安装独立 ASR 运行组件，请到设置的其他组件导入离线包。")
    python = (root / _INTERPRETER).resolve()
    return {"root": str(python.parent), "python": str(python), "version": receipt["version"],
            "engines": receipt["engines"], "archive_sha256": receipt["archive_sha256"]}


def package_variants(engine):
    if engine not in PACKAGE_ENGINES:
        raise ValueError("不支持的独立 ASR 引擎。")
    return ("cpu", "cuda") if engine in ("faster_whisper", "qwen_asr") else ("cpu",)


def package_root(engine, variant="cpu"):
    from .tool_paths import PACKAGED_RUNTIME, get_tool_paths

    if variant not in package_variants(engine):
        raise ValueError("该独立 ASR 模型没有此运行环境。")
    runtime = PACKAGED_RUNTIME or get_tool_paths().app_root / "runtime"
    name = engine if variant == "cpu" else f"{engine}_cuda"
    return runtime / "tool" / "asr" / name


def _package_record(receipt, engine, variant):
    return next((r for r in _releases() if r.get("component") == "asr_package" and r["engines"] == [engine]
                 and r.get("variant", "cpu") == variant
                 and r["version"] == receipt.get("version") and r["archive_sha256"] == receipt.get("archive_sha256")), None)


def complete_package_binding(engine, *, data_dir=None, variant=None):
    # The optional data_dir is shared with the resolver. Installs always belong to the application runtime.
    if variant is None:
        if "cuda" in package_variants(engine) and (package_root(engine, "cuda") / "install.json").is_file():
            try:
                return complete_package_binding(engine, variant="cpu")
            except (OSError, ValueError, KeyError, TypeError):
                return complete_package_binding(engine, variant="cuda")
        variant = "cpu"
    root = package_root(engine, variant)
    receipt_path = root / "install.json"
    try:
        receipt = read_json(receipt_path, limit=16384)
    except FileNotFoundError as exc:
        raise ValueError(f"未安装 {PACKAGE_LABELS[engine]} 完整组件包：{root}") from exc
    record = _package_record(receipt, engine, variant)
    if (record is None or receipt.get("component") != "asr_package" or receipt.get("engines") != [engine]
            or receipt.get("variant", "cpu") != variant):
        raise ValueError(f"{PACKAGE_LABELS[engine]} 没有匹配的可信安装登记：{root}")
    model = record["model"]
    for relative in (*_required_files([engine]), *model["required_files"]):
        file = root / relative
        if not file.is_file():
            raise ValueError(f"{PACKAGE_LABELS[engine]} 完整包缺少文件：{file}")
    python = root / _INTERPRETER
    runtime = {"root": str(python.parent), "python": str(python), "version": record["version"], "engines": [engine],
               "archive_sha256": record["archive_sha256"], "package_engine": engine, "variant": variant}
    paths = {key: str(root / model[key]) for key in ("model_path","vad_path","punc_path") if key in model}
    return {"runtime": runtime, "installed_bytes": receipt["installed_bytes"],
            "model": {"id": f"package:{engine}", "label": PACKAGE_LABELS[engine], "origin": "package", "engine": engine,
                      "model_size": model["model_size"], "revision": model["revision"], **paths, "ready": True, "missing": []}}


def package_status(engine):
    variants = {}
    status = {}
    for variant in package_variants(engine):
        path = str(package_root(engine, variant))
        try:
            binding = complete_package_binding(engine, variant=variant)
        except (OSError, KeyError, TypeError, ValueError) as exc:
            variants[variant] = False
            if not status:
                status = {"installed": False, "path": path, "detail": str(exc)}
        else:
            variants[variant] = True
            if not status.get("installed"):
                status = {"installed": True, "path": path, "version": binding["runtime"]["version"],
                          "installed_bytes": binding["installed_bytes"], "model_path": binding["model"]["model_path"],
                          "python": binding["runtime"]["python"]}
    return {**status, "variants": variants}


def _trusted_archive(source, engine, expected_variant=None):
    size = os.fstat(source.fileno()).st_size
    records = [r for r in _releases() if r["archive_bytes"] == size]
    if engine and not any(r.get("component") == "asr_package" and r["engines"] == [engine] for r in _releases()):
        raise ValueError(f"当前版本缺少 {PACKAGE_LABELS[engine]} 完整组件包的可信发行记录，无法导入。")
    if not records:
        raise ValueError("此 ZIP 缺少受信任的完整组件包发行记录。请选择与引擎相符、包含运行环境、依赖和模型的 ZIP。")
    digest = hashlib.file_digest(source,"sha256").hexdigest()
    trusted = next((r for r in records if r["archive_sha256"] == digest), None)
    if trusted is None:
        raise ValueError("ASR 离线包 SHA-256 与可信发行记录不匹配。")
    if engine and trusted.get("component") != "asr_package":
        raise ValueError("该 ZIP 只包含旧版运行环境，缺少识别模型，请导入完整组件包。")
    if engine and trusted["engines"] != [engine]:
        raise ValueError(f"所选的是 {PACKAGE_LABELS[engine]}，该 ZIP 属于 {PACKAGE_LABELS[trusted['engines'][0]]}。")
    actual_variant = trusted.get("variant", "cpu")
    if expected_variant is not None and actual_variant != expected_variant:
        raise ValueError(f"所选的是 {expected_variant.upper()} 运行环境，该 ZIP 是 {actual_variant.upper()} 完整包。")
    return trusted


@contextmanager
def _new_package_directory(root):
    # A Windows handle on any child can prevent renaming the whole runtime.
    # Until install.json is committed, readers do not see this as installed.
    root.mkdir()
    try:
        yield root
    except Exception:
        shutil.rmtree(root, ignore_errors=True)
        raise


def install_component(archive, *, progress=None, engine=None, variant=None):
    from .setup_assets import _safe_extract
    from .tool_packages import _open_locked_archive

    if os.name != "nt" or struct.calcsize("P") != 8:
        raise ValueError("独立 ASR 组件适用于 Windows x64。")
    if engine is not None and engine not in PACKAGE_ENGINES:
        raise ValueError("不支持的独立 ASR 引擎。")
    notify = progress or (lambda phase, message: None)
    archive = Path(archive)
    if archive.suffix.lower() != ".zip":
        raise ValueError("请选择独立 ASR 离线 ZIP。")
    notify("verify_payload","正在核对离线包的可信发行记录。")
    with _open_locked_archive(archive) as source:
        trusted = _trusted_archive(source, engine, variant)
        component = trusted.get("component", COMPONENT)
        engines = trusted["engines"]
        full = component == "asr_package"
        variant = trusted.get("variant", "cpu")
        root = package_root(engines[0], variant) if full else component_root()
        root.parent.mkdir(parents=True,exist_ok=True)
        with exclusive_store_lease(root):
            if root.exists() or root.is_symlink():
                receipt = read_json(root / "install.json", limit=16384)
                existing = complete_package_binding(engines[0], variant=variant) if full else component_receipt(root)
                if existing and receipt.get("archive_sha256") == trusted["archive_sha256"]:
                    notify("already_installed","已安装相同版本。")
                    return receipt
                raise ValueError(f"ASR 安装目录已存在，保留现有文件：{root}")
            with ExitStack() as stack:
                if full:
                    stage = stack.enter_context(_new_package_directory(root))
                else:
                    tmp = stack.enter_context(tempfile.TemporaryDirectory(prefix=".asr-install-", dir=root.parent))
                    stage = Path(tmp) / "release"
                source.seek(0)
                notify("extract_archive","正在解压组件文件。")
                _safe_extract(source, stage, trusted["expanded_bytes"],
                              member_limit=100000 if full else 30000,
                              member_allowed=(lambda name, _is_dir: name.replace("\\", "/").casefold() != "install.json")
                              if full else None)
                manifest_path = stage / "manifest.json"
                if file_hash(manifest_path) != trusted["manifest_sha256"]:
                    raise ValueError("离线包的文件清单与可信发行记录不符。")
                manifest = read_json(manifest_path, limit=32*1024**2 if full else 8*1024**2)
                if (manifest["schema_version"], manifest["component"], manifest["version"], manifest["platform"], manifest["engines"]) != (
                        1, component, trusted["version"], "win_amd64", engines):
                    raise ValueError("ASR 离线包清单与所选版本不符。")
                required = list(_required_files(engines))
                if full:
                    model = trusted["model"]
                    if (model != manifest.get("model") or not model.get("required_files")
                            or manifest.get("variant", "cpu") != variant):
                        raise ValueError("完整包的模型清单与可信发行记录不符。")
                    required.extend(model["required_files"])
                files = manifest["files"]
                actual = {p.relative_to(stage).as_posix(): p for p in stage.rglob("*") if p.is_file()}
                if set(actual) - {"manifest.json"} != files.keys() or not all(key in files for key in required):
                    raise ValueError("ASR 组件包的环境、依赖或模型不完整。")
                notify("install_runtime","正在核对安装清单。")
                installed_bytes = manifest_path.stat().st_size
                for name, pin in files.items():
                    if actual[name].stat().st_size != pin["size"]:
                        raise ValueError("ASR 组件包文件校验失败：" + name)
                    installed_bytes += pin["size"]
                receipt = {"component":component,"version":trusted["version"],"archive_sha256":trusted["archive_sha256"],
                           "engines":engines,"installed_bytes":installed_bytes}
                if full and variant != "cpu":
                    receipt["variant"] = variant
                notify("publish_directory", f"正在提交安装目录：{stage} → {root}")
                try:
                    write_json(stage / "install.json", receipt)
                    if not full:
                        publish_new_directory(stage, root)
                except OSError as exc:
                    raise DirectoryCommitError(stage, root, exc) from exc
        notify("installed","ASR 组件已安装。")
        return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument("--engine", choices=PACKAGE_ENGINES)
    parser.add_argument("--variant", choices=("cpu", "cuda"))
    args = parser.parse_args()

    def notify(phase, message, **detail):
        print(json.dumps({"phase": phase, "component": "ASR", "message": message,
                          "time": datetime.now().astimezone().isoformat(timespec="milliseconds"),
                          "pid": os.getpid(), **detail}, ensure_ascii=False), flush=True)

    try:
        install_component(args.archive, progress=notify, engine=args.engine, variant=args.variant)
    except DirectoryCommitError as exc:
        notify("error", str(exc), stage="publish_directory", source_path=str(exc.source),
               target_path=str(exc.target), error=str(exc.error), winerror=getattr(exc.error, "winerror", None))
        raise SystemExit(1)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, BadZipFile) as exc:
        notify("error", str(exc))
        raise SystemExit(1)
