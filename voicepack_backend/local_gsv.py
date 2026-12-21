"""Explicit local GPT-SoVITS bindings. Reading or saving them runs no SDK code."""

from __future__ import annotations

import os
import re
import subprocess
import time
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from .application_paths import ApplicationPaths, get_app_paths
from .worker_entries import worker_script
from .storage import exclusive_store_lease, file_hash, object_hash, read_json, utc_now, write_json


FAMILIES = ("legacy", "v5", "asr", "cpufast", "native")
VERSIONS = {"legacy": ("v2ProPlus", "v4"), "v5": ("v5dev", "v5turbo"), "cpufast": ("v2ProPlus",)}
_ADAPTERS = {
    "legacy": (("legacy-original", "source_baseline_core_legacy_original.json"),
               ("legacy-archive", "source_baseline_core_legacy.json"),
               ("v5-a3035089", "source_baseline_core_v5.json")),
    "v5": (("v5-a3035089", "source_baseline_core_v5.json"),),
    "cpufast": (("cpufast-03706cc", "source_baseline_cpufast.json"),),
}
_TTS = "GPT_SoVITS/TTS_infer_pack/TTS.py"
_TASK_CAPABILITIES = {"inference": "inference", "dataset_1a": "dataset_1a", "dataset_1b": "dataset_1b",
                      "dataset_1c": "dataset_1c", "dataset_all": "dataset", "gpt_train": "gpt_train",
                      "sovits_train": "sovits_train"}


def _path(value, label):
    value = str(value or "").strip()
    if not value or not Path(value).is_absolute():
        raise ValueError(f"请选择{label}的绝对路径。")
    return Path(value).resolve()


def _roots(root, family):
    if family == "asr":
        from .asr import MODEL_NAMES
        def matches(path):
            return ((path / _TTS).is_file() or (path / "tools/asr/models").is_dir()
                    or any((path / name).is_dir() for name in MODEL_NAMES.values())
                    or (path / "faster-whisper-large-v3").is_dir())
    else:
        def matches(path):
            if family == "native":
                return ((path / "GPT_SoVITS").is_dir() or (path / "tools/asr").is_dir()) and any(
                    (path / entry).is_file() for entry in ("api_v2.py", "config.py", _TTS,
                    "GPT_SoVITS/s1_train.py", "GPT_SoVITS/s2_train.py", "GPT_SoVITS/prepare_datasets/3-get-semantic.py",
                    "tools/asr/funasr_asr.py", "tools/asr/fasterwhisper_asr.py"))
            if family == "cpufast":
                return (path / _TTS).is_file() and (path / "runtime/Scripts/python.exe").is_file()
            return (path / _TTS).is_file() or (path / "GPT_SoVITS/inference_webui.py").is_file()
    if matches(root):
        return [root]
    directories = [entry for entry in root.iterdir() if entry.is_dir()]
    if (root / "bundles").is_dir():
        directories += [entry for entry in (root / "bundles").iterdir() if entry.is_dir()]
    return sorted({path.resolve() for path in directories if matches(path)}, key=lambda path: str(path).casefold())


def _candidate(payload, family):
    chosen = _path(payload.get("root"), "GSV 或 ASR 来源")
    if chosen.suffix.casefold() in (".7z", ".zip") and not chosen.is_dir():
        raise ValueError("请先解压压缩包，再选择其中的 GSV 目录。")
    if not chosen.is_dir():
        raise ValueError(f"来源目录不存在：{chosen}")
    interpreter = _path(payload["python"], "Python") if payload.get("python") else None
    if interpreter and not re.fullmatch(r"python(?:3(?:\.\d+)?)?\.exe", interpreter.name.casefold()):
        raise ValueError("请选择这个 GSV 环境的命令行 Python 解释器，例如 python.exe。")
    resources = _path(payload["resources"], "资源目录") if payload.get("resources") else None
    roots = [chosen] if family == "asr" and resources else _roots(chosen, family)
    record = {"root": str(chosen), "selected_root": str(chosen), "choices": [],
              "python": str(interpreter or ""), "resources": str(resources or ""),
              "selected_python": str(interpreter or ""), "selected_resources": str(resources or ""),
              "detail": ""}
    if len(roots) != 1:
        record["choices"] = [str(path) for path in roots]
        if roots:
            record["detail"] = "发现多个来源，请直接选择其中一个内层目录。"
        elif family == "native":
            record["detail"] = f"未找到本地 GPT-SoVITS 的 API、ASR、格式化或训练入口：{chosen}"
        elif family in ("legacy", "v5"):
            record["detail"] = f"未识别 GPT-SoVITS 根目录：{chosen}。未找到 {_TTS} 或 GPT_SoVITS/inference_webui.py。"
        else:
            record["detail"] = "未找到所选类型的入口。请检查 GSV 版本或 ASR 模型目录。"
        return record
    root = roots[0]
    default_python = root / ("runtime/Scripts/python.exe" if family == "cpufast" else "runtime/python.exe")
    if family == "native" and not default_python.is_file() and (root / "runtime/Scripts/python.exe").is_file():
        default_python = root / "runtime/Scripts/python.exe"
    if family == "v5" and root.parent.name == "bundles":
        # The published split layout ships code under bundles/ and immutable weights beside that directory.
        shared = root.parent.parent if not (root / "GPT_SoVITS/pretrained_models/gsv-v5-pretrained").is_dir() else root
    else:
        shared = root
    if family == "asr" and resources is None:
        models = root / "tools/asr/models"
        resources = models if models.is_dir() else root
    elif resources is not None and family != "asr":
        shared = resources
    record.update(root=str(root), python=str(interpreter or default_python), shared=str(shared),
                  resources=str(resources or shared), resolved=True)
    if root != chosen:
        record["detail"] = f"识别到内层目录：{root}。请核对路径后检测。"
    if family in ("legacy", "v5") and not (root / _TTS).is_file():
        record["detail"] += f"已识别 GPT-SoVITS 目录，缺少 Vocalis 推理入口：{root / _TTS}"
    return record


@lru_cache(maxsize=4)
def _source_recipe(family, adapter):
    for name, filename in _ADAPTERS[family]:
        if adapter != name:
            continue
        doc = read_json(Path(__file__).with_name(filename))
        files = {relative: expected for relative, expected in doc["files"].items()
                 if (relative == "config.py" or relative.startswith(("GPT_SoVITS/", "tools/")))
                 and relative != "GPT_SoVITS/configs/tts_infer.yaml"
                 and not relative.startswith("tools/asr/")}
        fingerprint = doc.get("upstream_fingerprint") or object_hash(doc["files"])
        return dict(doc, files=files), fingerprint
    raise ValueError(f"未知本地 GSV 适配器：{adapter}")


def verified_local_source(profile):
    """Resolve the selected adapter's copy list without reading GSV files."""
    return _source_recipe(profile["family"], profile["adapter"])


def _tts_interface(root):
    """Inspect the two supported TTS_Config version guards without importing the SDK."""
    import ast
    from .storage import contained_path

    path = contained_path(root, root / _TTS)
    if not path.is_file():
        raise ValueError(f"缺少 Vocalis 推理入口：{path}")
    try:
        module = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    except (SyntaxError, UnicodeError) as exc:
        raise ValueError(f"推理适配不兼容：无法解析 {path}：{exc}") from exc
    imports = {node.module for node in module.body if isinstance(node, ast.ImportFrom)}
    classes = {node.name: node for node in module.body if isinstance(node, ast.ClassDef)}
    methods = {node.name for node in getattr(classes.get("TTS"), "body", ()) if isinstance(node, ast.FunctionDef)}
    required = {"run", "init_t2s_weights", "init_vits_weights", "set_ref_audio"}
    if required - methods:
        raise ValueError(f"推理适配不兼容：{path} 缺少 TTS 方法 {', '.join(sorted(required - methods))}")
    for method in getattr(classes.get("TTS_Config"), "body", ()):
        if not isinstance(method, ast.FunctionDef) or method.name != "__init__":
            continue
        for check in ast.walk(method):
            if not isinstance(check, ast.Assert) or not isinstance(check.test, ast.Compare):
                continue
            condition = check.test
            if len(condition.ops) != 1 or not isinstance(condition.ops[0], ast.In):
                continue
            left = condition.left
            if not ((isinstance(left, ast.Name) and left.id == "version") or
                    (isinstance(left, ast.Attribute) and left.attr == "version" and
                     isinstance(left.value, ast.Name) and left.value.id == "self")):
                continue
            allowed = condition.comparators[0]
            if isinstance(allowed, (ast.List, ast.Tuple, ast.Set)) and all(
                    isinstance(item, ast.Constant) and isinstance(item.value, str) for item in allowed.elts):
                return [item.value for item in allowed.elts], imports
    raise ValueError(f"推理适配不兼容：无法确认 {path} 中 TTS_Config 使用的模型版本。")


def _detect_source(root, family):
    root = Path(root).resolve()
    adapter = _ADAPTERS[family][0][0]
    g2pw_path = "GPT_SoVITS/text/g2pw/onnx_api.py"
    inspected = {}
    versions, imports = _tts_interface(root) if family in ("legacy", "v5") else ([], set())
    modern_imports = {"tools.acceleration", "tools.portable_runtime", "module.models_v5"} <= imports
    if family == "v5" and set(versions).intersection(VERSIONS["v5"]) and not modern_imports:
        raise ValueError(f"V5 推理适配不兼容：{root / _TTS} 未提供当前适配器使用的加速、运行时及 V5 模型导入接口。")
    if family == "legacy" or modern_imports:
        from .overlay import local_g2pw_interface
        import hashlib

        from .storage import contained_path
        data = contained_path(root, root / g2pw_path).read_bytes()
        interface = local_g2pw_interface(data.decode("utf-8-sig"))
        if modern_imports:
            # Newer TTS implementations import these modules for Pro Plus/V4 too.
            if interface != "archive":
                raise ValueError(f"推理适配不兼容：{g2pw_path} 未提供此来源所需的离线 G2PW 入口。")
            for relative in ("tools/acceleration.py", "tools/portable_runtime.py", "GPT_SoVITS/module/models_v5.py"):
                if not contained_path(root, root / relative).is_file():
                    raise ValueError(f"缺少 {_TTS} 导入的源码文件：{root / relative}")
            adapter = "v5-a3035089"
        else:
            adapter = "legacy-" + interface
        inspected[g2pw_path] = hashlib.sha256(data).hexdigest()
    recipe, _ = _source_recipe(family, adapter)
    for relative in recipe["files"]:
        if relative in inspected:
            continue
        path = (root / relative).resolve()
        if path.is_relative_to(root) and path.is_file():
            inspected[relative] = file_hash(path)
    return adapter, object_hash(inspected), versions


def model_paths(profile, version):
    if profile.get("adapter") == "native":
        if version not in profile.get("native_models", {}):
            raise ValueError(f"所选 GSV 未声明 {version} 的模型路径。")
        return dict(profile["native_models"][version])
    root = Path(profile["shared"]) / "GPT_SoVITS/pretrained_models"
    values = {"pretrained_gpt": root / "s1v3.ckpt", "ssl_path": root / "chinese-hubert-base",
              "bert_path": root / "chinese-roberta-wwm-ext-large"}
    if version == "v2ProPlus":
        values.update(pretrained_g=root / "v2Pro/s2Gv2ProPlus.pth", pretrained_d=root / "v2Pro/s2Dv2ProPlus.pth",
                      sv_path=root / "sv/pretrained_eres2netv2w24s4ep4.ckpt")
    else:
        models = root / ("gsv-v5-pretrained" if version.startswith("v5") else "gsv-v4-pretrained")
        values.update(pretrained_g=models / f"s2G{version}.pth", vocoder_path=models / "vocoder.pth")
    return {key: str(path) for key, path in values.items()}


def local_runtime_directories(profile):
    python = Path(profile["python"])
    runtime = python.parent.parent if python.parent.name.lower() == "scripts" else python.parent
    site = runtime / "Lib/site-packages"
    return [path for path in (python.parent, runtime, runtime / "DLLs", site / "torch/lib",
                              site / "ctranslate2", runtime / "Library/bin") if path.is_dir()]


def _file_stamp(path):
    stat = Path(path).stat()
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]


def source_path_issue(profile):
    root = (profile or {}).get("root")
    try:
        if not root or Path(root).is_dir():
            return ""
    except OSError:
        pass
    return (f"原目录已失效或无法访问：{root}。如已移动或重命名，请在「使用本地 GSV」"
            "重新选择实际目录，保存候选并重新检测。")


def validate_local_runtime(profile):
    issue = source_path_issue(profile)
    if issue:
        raise ValueError(issue)
    if not Path(profile["python"]).is_file():
        raise ValueError(f"所选 Python 文件不存在：{profile['python']}。请重新选择解释器，保存候选并重新检测。")


def require_local_output_outside(profile, directory):
    target = Path(directory).resolve()
    roots = [Path(profile[key]).resolve() for key in ("root", "shared", "resources") if profile.get(key)]
    if profile.get("python"):
        roots.append(Path(profile["python"]).resolve().parent)
    for root in roots:
        if target.is_relative_to(root):
            raise ValueError(f"Vocalis 写入目录必须在所选 GSV 或 ASR 来源之外：{target}")


def require_local_capability(profile, version, kind, engine=None):
    if kind == "asr" and engine:
        capability = profile["capabilities"].get(engine)
    elif kind in _TASK_CAPABILITIES:
        checks = profile["capabilities"].get(version or "v2ProPlus", {})
        capability = checks.get(_TASK_CAPABILITIES[kind])
    else:
        return profile
    if not capability or not capability["available"]:
        detail = capability["detail"] if capability else "版本或任务未接入。"
        raise ValueError(f"当前本地来源不支持 {engine or version or profile['family']} {kind}：{detail}")
    return profile


def version_source(row, version):
    return row.get("retained_versions", {}).get(version) or row.get("active")


def _version_available(profile, version):
    return any(check.get("available") is True for check in
               (profile or {}).get("capabilities", {}).get(version, {}).values())


def resolve_local_gsv(version=None, kind=None, engine=None, *, data_dir=None, backend_bundle_id=None):
    family = ("asr" if kind == "asr" else "cpufast" if str(backend_bundle_id or "").startswith("cpufast-")
              else "v5" if str(version or "").startswith("v5") else "legacy")
    row = LocalGsvStore(data_dir).snapshot()["families"][family]
    effective_version = version or "v2ProPlus"
    profile = version_source(row, effective_version) if family in ("legacy", "v5") else row["active"]
    if profile is None:
        raise ValueError(f"没有已检测启用的 {family} 来源。请在组件管理选择本地 GPT-SoVITS。")
    if family in ("legacy", "v5") and kind is None and not _version_available(profile, effective_version):
        detail = profile.get("capabilities", {}).get(effective_version, {}).get("inference", {}).get("detail", "")
        raise ValueError(f"当前来源未通过 {effective_version} 的能力检测。{detail}")
    validate_local_runtime(profile)
    return require_local_capability(profile, version, kind, engine)


class LocalGsvStore:
    def __init__(self, data_dir=None):
        self.application = get_app_paths() if data_dir is None else ApplicationPaths(data_dir=data_dir)
        self.path = self.application.data_dir / "local_gsv_sources.json"

    def _load(self):
        try:
            data = read_json(self.path, limit=512 * 1024)
        except FileNotFoundError:
            data = {"schema_version": 1, "families": {}}
        if not isinstance(data, dict) or data.get("schema_version") != 1 or not isinstance(data.get("families"), dict):
            raise ValueError("本地 GSV 来源设置格式不正确。")
        for family in FAMILIES:
            data["families"].setdefault(family, {"candidate": None, "active": None, "report": None})
        return data

    def snapshot(self):
        data = self._load()
        families = data["families"]
        native = families["native"]
        profile = native["active"]
        if profile:
            for family in ("legacy", "v5", "asr"):
                selected = dict(profile, family=family)
                if family == "asr":
                    selected["capabilities"] = profile["asr_checks"]
                families[family] = dict(native, active=selected)
        else:
            old = next((families[key] for key in ("legacy", "v5", "cpufast")
                        if families[key].get("active") or families[key].get("candidate")), {})
            native["candidate"] = native["candidate"] or old.get("candidate") or old.get("active")
            native["active"] = old.get("active")
        return data

    def save_candidate(self, payload):
        family = payload.get("family")
        if family not in FAMILIES:
            raise ValueError("未知的本地 GSV 来源类型。")
        candidate = _candidate(payload, family)
        require_local_output_outside(candidate, self.application.data_dir)
        with exclusive_store_lease(self.path):
            data = self._load()
            row = data["families"][family]
            row.update(candidate=candidate, report=None)
            write_json(self.path, data)
        return data

    def detect(self, family, *, cancelled=None):
        if family not in FAMILIES:
            raise ValueError("未知的本地 GSV 来源类型。")
        candidate = self.snapshot()["families"][family]["candidate"]
        result = {"family": family, "candidate": candidate, "checked_at": utc_now(), "profile": None,
                  "checks": {}, "detail": ""}
        try:
            if not candidate or not candidate.get("resolved"):
                raise ValueError(source_path_issue(candidate) or (candidate or {}).get("detail")
                                 or "请先保存要检测的本地目录。")
            validate_local_runtime(candidate)
            if not Path(candidate["resources"]).is_dir():
                raise ValueError(f"资源目录不存在：{candidate['resources']}")
            profile = {key: candidate[key] for key in ("root", "shared", "resources", "python")}
            require_local_output_outside(profile, self.application.data_dir)
            profile.update(family=family, python_stamp=_file_stamp(profile["python"]))
            if family == "native":
                return self._detect_native(profile, result, cancelled)
            if family == "asr":
                profile.update(adapter="asr-local", source_fingerprint="")
            else:
                adapter, fingerprint, versions = _detect_source(profile["root"], family)
                profile.update(adapter=adapter, source_fingerprint=fingerprint)
                if family in ("legacy", "v5"):
                    profile["entry_versions"] = versions
            report = _probe(self.application, profile, cancelled)
            if _file_stamp(profile["python"]) != profile["python_stamp"]:
                raise ValueError("检测时所选 Python 文件已被替换，请重新检测。")
            profile.update(report)
            profile["identity"] = object_hash({key: profile[key] for key in
                ("root", "shared", "resources", "python", "family", "python_stamp", "adapter", "source_fingerprint", "runtime")})
            checks = report["capabilities"]
            result.update(checks=checks, runtime=report["runtime"], adapter=profile["adapter"])
            available = list(checks.values()) if family == "asr" else [c for row in checks.values() for c in row.values()]
            if not any(check["available"] for check in available):
                raise ValueError("当前来源没有通过入口检测的能力。具体原因见各项结果。")
            result.update(profile=profile, detail="入口检测完成。能力按版本与任务分别列出。")
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            result["detail"] = str(exc)
        return result

    def _detect_native(self, profile, result, cancelled):
        import json
        from .native_gsv_catalog import catalog
        from .asr_models import _automatic_whisper, _native_funasr_row, _whisper_scope
        root = Path(profile["root"])
        if cancelled and cancelled():
            raise RuntimeError("本地 GSV 检测已取消。")
        probe = subprocess.run([profile["python"], "-I", "-B", "-S", "-c",
                                "import json,struct,sys; print(json.dumps([sys.executable,sys.version.split()[0],struct.calcsize('P')]))"],
                               cwd=self.application.ensure_directory(self.application.temp_dir),
                               stdin=subprocess.DEVNULL, capture_output=True,
                               timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if probe.returncode:
            raise ValueError(f"所选 Python 无法运行：{profile['python']}。{probe.stderr.decode(errors='replace')}")
        lines = json.loads(probe.stdout)
        if len(lines) != 3 or Path(lines[0]).resolve() != Path(profile["python"]) or lines[2] != 8:
            raise ValueError(f"所选 Python 未返回对应 x64 解释器：{profile['python']}。{lines}")
        profile.update(catalog(profile), adapter="native", runtime={"python": lines[1], "executable": profile["python"]})
        asr = {}
        for engine, script in (("funasr", "funasr_asr.py"), ("faster_whisper", "fasterwhisper_asr.py")):
            try:
                row = (_native_funasr_row(root, []) if engine == "funasr" else
                       _automatic_whisper(_whisper_scope(root, profile["python"]))[0])
                missing = list(row.get("missing", []))
            except (OSError, ValueError) as exc:
                missing = [str(exc)]
            if not (root / "tools/asr" / script).is_file():
                missing.insert(0, "缺少入口：" + str(root / "tools/asr" / script))
            asr[engine] = {"available": not missing, "state": "missing" if missing else "detected",
                           "detail": "；".join(missing)}
        profile["asr_checks"] = asr
        entries = ("api_v2.py", "config.py", _TTS, "GPT_SoVITS/module/core_vq.py", "GPT_SoVITS/s1_train.py",
                   "GPT_SoVITS/s2_train.py", "GPT_SoVITS/s2_train_v3_lora.py",
                   "tools/asr/funasr_asr.py", "tools/asr/fasterwhisper_asr.py",
                   "GPT_SoVITS/prepare_datasets/1-get-text.py", "GPT_SoVITS/prepare_datasets/2-get-hubert-wav32k.py",
                   "GPT_SoVITS/prepare_datasets/3-get-semantic.py")
        profile["source_fingerprint"] = object_hash([str(root), {p: _file_stamp(root / p)
                                                    for p in entries if (root / p).is_file()}])
        profile["identity"] = object_hash([profile[key] for key in ("root", "shared", "python", "python_stamp", "source_fingerprint")])
        result.update(checks=profile["capabilities"], runtime=profile["runtime"], adapter="native")
        any_feature = any(check["available"] for group in profile["capabilities"].values() for check in group.values())
        if not any_feature and not any(check["available"] for check in asr.values()):
            notes = profile["declaration_issues"] + [check["detail"] for check in asr.values() if check["detail"]]
            result.update(detail="没有找到可用的模型和入口。 " + "；".join(notes))
            return result
        result.update(profile=profile, detail="已检查本地入口和资源。各项运行状态按该来源的实际任务回执更新。"
                      + "；".join(profile["declaration_issues"]))
        return result

    def _record(self, result, activate):
        family = result.get("family")
        if family not in FAMILIES:
            raise ValueError("未知的本地 GSV 来源类型。")
        with exclusive_store_lease(self.path):
            data = self._load()
            row = data["families"][family]
            candidate = row["candidate"]
            if family == "native" and not candidate:
                candidate = self.snapshot()["families"]["native"]["candidate"]
            if candidate != result.get("candidate"):
                raise ValueError("检测时候选来源已变化，请重新检测。")
            profile = result.get("profile")
            if activate:
                if not profile:
                    raise ValueError(result.get("detail") or "检测未通过，保留当前来源。")
                validate_local_runtime(profile)
                if family == "native":
                    previous = [slot.get("active") or {} for slot in data["families"].values()]
                    previous = [p for p in previous if all(p.get(k) == profile.get(k) for k in
                                                          ("root", "shared", "python", "python_stamp"))]
                    compatible = {p["source_fingerprint"] for p in previous if p.get("source_fingerprint") and
                                  p.get("adapter") in ("legacy-archive", "legacy-original", "v5-a3035089")}
                    for p in previous:
                        if p.get("identity") == profile["identity"]:
                            compatible.update(p.get("previous_fingerprints", ()))
                            profile["observations"] = p.get("observations", {})
                    profile["previous_fingerprints"] = sorted(compatible)
                    row["candidate"] = candidate
                if family in ("legacy", "v5"):
                    retained = {}
                    for version in VERSIONS[family]:
                        previous = version_source(row, version)
                        if _version_available(profile, version) or not _version_available(previous, version):
                            continue
                        # A failed check of the same installation supersedes its old result.
                        if any(Path(previous[key]) != Path(profile[key]) for key in ("root", "shared", "python")):
                            retained[version] = previous
                    if retained:
                        row["retained_versions"] = retained
                    else:
                        row.pop("retained_versions", None)
                row["active"] = profile
            row["report"] = {key: value for key, value in result.items() if key not in ("profile", "candidate")}
            write_json(self.path, data)
        return data

    def record_report(self, result):
        return self._record(result, activate=False)

    def activate(self, result):
        return self._record(result, activate=True)

    def record_execution(self, request, success, detail):
        source = request.inputs.get("local_gsv_source") or {}
        kind = request.kind.value
        fields = (["dataset_1a", "dataset_1b", "dataset_1c", "dataset"] if kind == "dataset_all" and success
                  else [_TASK_CAPABILITIES.get(kind, kind)])
        keys = (["asr/" + request.parameters["engine"]] if kind == "asr"
                else [request.gsv_version + "/" + field for field in fields])
        self.record_observations(source, keys, success, detail)

    def record_observations(self, source, keys, success, detail):
        if not source.get("identity") or source.get("adapter") not in ("native", "asr-local"):
            return
        with exclusive_store_lease(self.path):
            data = self._load()
            profile = data["families"]["native"].get("active")
            if not profile or source["identity"] != profile["identity"]:
                return
            observations = profile.setdefault("observations", {})
            for key in keys:
                observations[key] = {"state": "verified" if success else "failed", "detail": detail}
            write_json(self.path, data)


def _probe(application, profile, cancelled, *, asr_selection=None):
    from .win_job import WindowsJob

    report_path = application.ensure_directory(application.logs_dir / "local_gsv") / (uuid4().hex + ".log")
    # The original June interpreter has a local-code-page .pth; forcing UTF-8 at site import aborts startup.
    command = [profile["python"], "-B", "-s", "-X", "utf8=0", str(worker_script("local_gsv_probe"))]
    env = application.child_environment()
    for variable in ("PYTHONPATH", "PYTHONHOME", "CONDA_PREFIX", "VIRTUAL_ENV"):
        env.pop(variable, None)
    windows = Path(os.environ.get("SYSTEMROOT", os.environ.get("WINDIR", r"C:\Windows")))
    env.update(PYTHONIOENCODING="utf-8", PYTHONUTF8="0", PYTHONDONTWRITEBYTECODE="1", HF_HUB_OFFLINE="1",
               TRANSFORMERS_OFFLINE="1", HF_DATASETS_OFFLINE="1", PYTHONNOUSERSITE="1",
               PATH=os.pathsep.join(map(str, local_runtime_directories(profile) + [windows / "System32", windows])))
    import json
    local_whisper = (asr_selection and not asr_selection.get("standalone")
                     and asr_selection.get("engine") == "faster_whisper")
    cwd = profile["root"] if local_whisper else application.temp_dir
    with report_path.open("w", encoding="utf-8") as log:
        try:
            child = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=log, encoding="utf-8", errors="replace",
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            if profile.get("family") in ("legacy", "v5"):
                raise ValueError(f"无法启动所选 Python：{profile['python']}。{exc}") from exc
            raise
    with child:
        job = None
        try:
            if os.name == "nt":
                job = WindowsJob()
                job.assign(child.pid)
            request = json.dumps(profile if asr_selection is None else {**profile, "asr_selection": asr_selection})
            deadline = time.monotonic() + 180
            while True:
                if cancelled and cancelled():
                    raise RuntimeError("本地 GSV 检测已取消。")
                if time.monotonic() >= deadline:
                    raise ValueError(f"本地运行环境检测超过 180 秒。日志：{report_path}")
                try:
                    output, _ = child.communicate(request, timeout=.2)
                    break
                except subprocess.TimeoutExpired:
                    request = None  # communicate() retains previously submitted input.
            if child.returncode:
                tail = report_path.read_text(encoding="utf-8", errors="replace").splitlines()[-1:]
                raise ValueError(f"本地 Python 检测退出 {child.returncode}：{' '.join(tail)}。日志：{report_path}")
            return json.loads(output)
        finally:
            if job is not None:
                job.close()
            if child.poll() is None:
                child.kill()
