"""Settings-time registration for models used by Vocalis's offline ASR adapters."""

from __future__ import annotations

import ast
import re
import struct
import threading
from pathlib import Path
from uuid import uuid4

from .application_paths import ApplicationPaths, get_app_paths, original_hf_environment
from .gsv_whisper_route import whisper_route
from .storage import contained_path, exclusive_store_lease, read_json, write_json


WHISPER_REPO = "Systran/faster-whisper-large-v3"
WHISPER_REVISION = "edaa852ec7e145841d8ffdb056a99866b5f0a478"
WHISPER_DIRECTORY = "faster-whisper-large-v3"
WHISPER_FILES = ("model.bin", "config.json", "tokenizer.json", "vocabulary.json", "preprocessor_config.json")
FUNASR_REVISION = "v2.0.4"
FUNASR_COMPONENTS = {
    "model_path": ("识别", "speech_paraformer-large_asr_nat-zh-cn-16k-common-vocab8404-pytorch",
                   "auto-speech-recognition", "Paraformer"),
    "vad_path": ("VAD", "speech_fsmn_vad_zh-cn-16k-common-pytorch", "voice-activity-detection", "FsmnVADStreaming"),
    "punc_path": ("标点", "punc_ct-transformer_zh-cn-common-vocab272727-pytorch", "punctuation", "CTTransformer"),
}
ENGINE_LABELS = {"funasr": "达摩 FunASR（中文）", "faster_whisper": "Faster Whisper large-v3"}
ASR_MODELS = {**ENGINE_LABELS, "qwen_asr": "Qwen3-ASR-0.6B"}
DEFAULT_MODEL_ID = "native:faster_whisper"
MODEL_SIZES = {"funasr": "large", "faster_whisper": "large-v3", "qwen_asr": "Qwen3-ASR-0.6B"}
_REVISION = re.compile(r"[0-9a-f]{40}")
_MODEL_YAML = re.compile(r"^model:\s*['\"]?(\w+)['\"]?\s*(?:#.*)?$", re.MULTILINE)
_FUNA_CONFIG_KEYS = {"init_param": "model.pt", "config": "config.yaml"}
_FUNA_RESOURCE_KEYS = {"frontend_conf": {"cmvn_file"}, "tokenizer_conf": {"seg_dict_file", "token_list"}}
_INSPECT_LOCK = threading.RLock()


def _absolute_directory(value, label):
    path = Path(str(value or ""))
    if not path.is_absolute() or not path.is_dir():
        raise ValueError(f"请选择有效的{label}绝对目录：{path}")
    return path.resolve()


def _readable(path, problems):
    try:
        with path.open("rb") as stream:
            if stream.read(1):
                return True
        problems.append(f"文件为空：{path}")
    except FileNotFoundError:
        problems.append(f"缺少文件：{path}")
    except OSError as exc:
        problems.append(f"无法读取文件 {path}：{exc}")
    return False


def _faster_whisper_issues(directory, staged, custom, assets):
    issues = []
    required = [directory / name for name in WHISPER_FILES]
    assets.append(required[0])
    spec = b"WhisperSpec\0"
    try:
        with staged.get(required[0], required[0]).open("rb") as stream:
            header = stream.read(6)
            # CTranslate2's model header encodes the serialization version and spec name.
            if len(header) != 6:
                raise ValueError("model.bin 缺少 CTranslate2 格式头")
            version, name_size = struct.unpack("<IH", header)
            if version == 0 or name_size != len(spec) or stream.read(name_size) != spec:
                raise ValueError("model.bin 不是 CTranslate2 Whisper 权重")
    except (OSError, ValueError) as exc:
        issues.append(f"{required[0]}：{exc}")
    documents = {}
    for path in required[1:]:
        if custom and not path.exists():
            if path.name == "vocabulary.json":
                vocabulary = directory / "vocabulary.txt"
                assets.append(vocabulary)
                documents[path.name] = _readable(vocabulary, issues)
                continue
            if path.name == "preprocessor_config.json":
                documents[path.name] = {"sampling_rate": 16000}
                continue
        assets.append(path)
        try:
            documents[path.name] = read_json(staged.get(path, path), limit=32 * 1024 * 1024)
        except (OSError, ValueError) as exc:
            issues.append(f"{path}：{exc}")
    if not issues:
        config, tokenizer, vocabulary, preprocessor = documents.values()
        if (not isinstance(config, dict) or not isinstance(tokenizer, dict) or not tokenizer.get("model")
                or (vocabulary is not True and (not isinstance(vocabulary, (list, dict)) or not vocabulary))
                or not isinstance(preprocessor, dict) or preprocessor.get("sampling_rate") != 16000):
            issues.append(f"{directory}：Whisper 配置、词表或 16 kHz 预处理格式不受支持")
    return issues


def _funasr_issues(directory, key, staged, assets):
    label, _name, task, model = FUNASR_COMPONENTS[key]
    issues = []
    path = directory / "model.pt"
    _readable(staged.get(path, path), issues)
    if (directory / "requirements.txt").exists():
        issues.append(f"{label} 模型要求附带依赖，当前离线适配器不运行：{directory / 'requirements.txt'}")
    info_path, config_path = directory / "configuration.json", directory / "config.yaml"
    assets.extend((path, info_path, config_path))
    try:
        info = read_json(staged.get(info_path, info_path))
        if (not isinstance(info, dict) or info.get("framework") != "pytorch" or info.get("task") != task
                or info.get("model") != {"type": "funasr"}):
            raise ValueError(f"当前适配器只支持本地 {task} 的 PyTorch 配置")
        metadata = info.get("file_path_metas", {})
        if (not isinstance(metadata, dict) or any(metadata.get(k) != v for k, v in _FUNA_CONFIG_KEYS.items())
                or set(metadata) - (_FUNA_CONFIG_KEYS.keys() | _FUNA_RESOURCE_KEYS.keys())):
            raise ValueError("configuration.json 的本地资源字段不受支持")
        for group, properties in _FUNA_RESOURCE_KEYS.items():
            entries = metadata.get(group, {})
            if not isinstance(entries, dict) or set(entries) - properties:
                raise ValueError(f"configuration.json 的 {group} 资源字段不受支持")
            for value in entries.values():
                if not isinstance(value, str) or Path(value).is_absolute():
                    raise ValueError(f"configuration.json 的 {group} 必须引用模型目录内的文件")
                target = directory / value
                asset = contained_path(directory, target)
                assets.append(asset)
                _readable(staged.get(target, asset), issues)
    except (OSError, ValueError) as exc:
        issues.append(f"{label} {info_path}：{exc}")
    try:
        with staged.get(config_path, config_path).open(encoding="utf-8-sig") as stream:
            config = stream.read(65537)
        if (len(config) > 65536 or _MODEL_YAML.findall(config) != [model]
                or re.search(r"^\s*(?:trust_remote_code|remote_code|model_hub|hub)\s*:", config, re.MULTILINE)):
            raise ValueError(f"当前适配器只支持本地 {model}（{task}）配置")
    except (OSError, ValueError) as exc:
        issues.append(f"{label} {config_path}：{exc}")
    return issues


def model_issues(engine, paths, *, custom=False, staged=None, assets=None):
    """One offline entry check for explicitly chosen model paths, without loading weights."""
    if engine == "qwen_asr":
        from .qwen_asr_adapter import local_weights
        try:
            directory = Path(str(paths.get("model_path") or ""))
            if not directory.is_absolute():
                raise ValueError("请使用 Qwen ASR 模型的本地绝对路径。")
            files = local_weights(directory)
        except (OSError, ValueError) as exc:
            return [str(exc)]
        if assets is not None:
            assets["model_path"] = files
        return []
    if engine not in ENGINE_LABELS:
        return [f"不支持的 ASR 引擎：{engine}"]
    keys = ("model_path",) if engine == "faster_whisper" else tuple(FUNASR_COMPONENTS)
    issues = []
    staged = staged or {}
    for key in keys:
        directory = Path(str(paths.get(key) or ""))
        if not directory.is_absolute():
            issues.append(f"未配置{FUNASR_COMPONENTS[key][0] if engine == 'funasr' else ' Whisper'}模型的绝对路径。")
        else:
            files = []
            issues.extend(_faster_whisper_issues(directory, staged, custom, files) if engine == "faster_whisper"
                          else _funasr_issues(directory, key, staged, files))
            if assets is not None:
                assets[key] = list(dict.fromkeys(files))
    return issues


def _assignment_constants(statements):
    values = {}
    for node in statements:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    values[target.id] = node.value.value
    return values


def _damo_paths(tree):
    # V5 defines its three DAMO paths as f"{ASR_MODEL_ROOT}/name".
    # Read only this literal form; never import or evaluate a user's script.
    values = _assignment_constants(tree.body)
    for node in tree.body:
        if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.JoinedStr):
            continue
        parts = node.value.values
        if (len(parts) == 2 and isinstance(parts[0], ast.FormattedValue)
                and isinstance(parts[0].value, ast.Name) and parts[0].value.id == "ASR_MODEL_ROOT"
                and parts[0].conversion == -1 and parts[0].format_spec is None
                and isinstance(parts[1], ast.Constant)):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    values[target.id] = values["ASR_MODEL_ROOT"] + parts[1].value
    return values


def _native_funasr_paths(root):
    script = root / "tools/asr/funasr_asr.py"
    try:
        with script.open(encoding="utf-8-sig") as stream:
            source = stream.read(65537)
        if len(source) > 65536:
            raise ValueError("FunASR 入口超出已支持的原生脚本范围")
        tree = ast.parse(source, filename=str(script))
        create = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "create_model")
        if any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
               and node.func.id == "create_damo_model" for node in ast.walk(create)):
            create = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                          and node.name == "create_damo_model")
            assignments = _damo_paths(tree)
        else:
            tests = [node for node in create.body if isinstance(node, ast.If)]
            chinese = next(node for node in tests if isinstance(node.test, ast.Compare)
                           and isinstance(node.test.left, ast.Name) and node.test.left.id == "language"
                           and len(node.test.ops) == 1 and isinstance(node.test.ops[0], ast.Eq)
                           and isinstance(node.test.comparators[0], ast.Constant) and node.test.comparators[0].value == "zh")
            assignments = _assignment_constants(create.body) | _assignment_constants(chinese.body)
        call = next(node for node in ast.walk(create) if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name) and node.func.id == "AutoModel")
        arguments = {}
        for entry in call.keywords:
            if isinstance(entry.value, ast.Name):
                arguments[entry.arg] = assignments.get(entry.value.id)
            elif isinstance(entry.value, ast.Constant):
                arguments[entry.arg] = entry.value.value
        paths = {}
        for key, argument, revision in (("model_path", "model", "model_revision"),
                                        ("vad_path", "vad_model", "vad_model_revision"),
                                        ("punc_path", "punc_model", "punc_model_revision")):
            name = FUNASR_COMPONENTS[key][1]
            expected = "tools/asr/models/" + name
            if arguments[argument] != expected or arguments[revision] != FUNASR_REVISION:
                raise ValueError(f"未支持的原生 FunASR 中文资源路径或版本：{name}")
            paths[key] = str(root / expected)
        return paths
    except (OSError, SyntaxError, UnicodeError, StopIteration, KeyError, ValueError) as exc:
        raise ValueError(f"无法从 {script} 确认已适配的中文 FunASR 三资源及版本：{exc or '原生入口不受支持'}") from exc


def _row(model_id, engine, origin, source, paths, *, label="", model_size=None, missing=None, **extra):
    if missing is None:
        missing = model_issues(engine, paths)
    return {"id": model_id, "engine": engine, "label": label or ENGINE_LABELS[engine], "origin": origin,
            "ready": not missing, "missing": missing, "source_path": str(source),
            "model_size": model_size or ("large" if engine == "funasr" else "large-v3"), **paths, **extra}


def _native_funasr_row(root, inputs):
    try:
        paths = _native_funasr_paths(root)
    except ValueError as exc:
        funasr = _row("native:funasr", "funasr", "native", root, {}, missing=[str(exc)])
    else:
        assets = {}
        missing = model_issues("funasr", paths, assets=assets)
        for group in assets.values():
            inputs.extend(group)
        inputs.extend(Path(folder) / "requirements.txt" for folder in paths.values())
        funasr = _row("native:funasr", "funasr", "native", root, paths, revision=FUNASR_REVISION, missing=missing)
    return funasr


def _file_stamp(path):
    try:
        stat = path.stat()
        return [stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino]
    except OSError:
        return None


def _whisper_scope(root, python):
    directory = Path(root)
    # Shared native catalog cache: v3 could cache a missing V5 DAMO model.
    return {"root": str(directory), "python": str(python or directory / "runtime/python.exe"),
            "environment": original_hf_environment(), "route_version": 4}


def _automatic_whisper(scope, route=None):
    root = Path(scope["root"])
    if route is None:
        route = whisper_route(root, scope["python"])
    native = route["native"]
    watched = list(route["inputs"])
    paths = {"model_path": str(native)} if native else {}
    if native:
        watched.extend(native / name for name in WHISPER_FILES)
    row = _row("native:faster_whisper", "faster_whisper", "native", root, paths,
               native_model_path=str(native or ""), linked_origin="native", revision=WHISPER_REVISION,
               missing=None if native else [route["detail"] or "无法确认发行包的原生 large-v3 模型路径。"])
    if not row["ready"]:
        row["linked_origin"] = ""
        if route["detail"] and route["detail"] not in row["missing"]:
            row["missing"].append(route["detail"])
        if route["hub"] and route["repo"] == WHISPER_REPO:
            repo = route["hub"] / ("models--" + WHISPER_REPO.replace("/", "--"))
            revision = route["revision"]
            try:
                if not isinstance(revision, str) or not revision:
                    raise ValueError("HF 引用为空")
                if not _REVISION.fullmatch(revision):
                    if not all(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", part) for part in revision.split("/")):
                        raise ValueError(f"无效的 HF 引用：{revision}")
                    ref = repo / "refs" / revision
                    watched.append(ref)
                    with ref.open(encoding="ascii") as stream:
                        revision = stream.read(64).strip()
                    if not _REVISION.fullmatch(revision):
                        raise ValueError(f"无效的 HF 快照引用：{ref}")
                snapshot = repo / "snapshots" / revision
                watched.extend(snapshot / name for name in WHISPER_FILES)
                issues = model_issues("faster_whisper", {"model_path": str(snapshot)})
                if issues:
                    row["missing"].extend(issues)
                else:
                    row.update(linked_origin="hf", model_path=str(snapshot), revision=revision, ready=True, missing=[])
            except (OSError, UnicodeError, ValueError) as exc:
                row["missing"].append(f"未能读取 {WHISPER_REPO} 的 HF 快照引用：{exc}")
    return row, {**scope, "manual_cache_allowed": not row["ready"],
                 "files": {str(p): _file_stamp(p) for p in watched}}


def _hf_snapshot(chosen):
    repo_name = "models--" + WHISPER_REPO.replace("/", "--")
    if (chosen.parent.name == "snapshots" and chosen.parent.parent.name == repo_name
            and _REVISION.fullmatch(chosen.name)):
        issues = model_issues("faster_whisper", {"model_path": str(chosen)})
        if issues:
            raise ValueError("\n".join(issues))
        return chosen
    candidates = (chosen, chosen / repo_name, chosen / "hub" / repo_name)
    repo = next((candidate for candidate in candidates if candidate.name == repo_name and candidate.is_dir()), None)
    if repo is None:
        raise ValueError(f"所选目录未找到 {WHISPER_REPO} 的 HF 缓存。请选择其缓存位置或实际 snapshots 子目录。")
    snapshots = repo / "snapshots"
    try:
        preferred = (repo / "refs/main").read_text(encoding="ascii").strip()
    except FileNotFoundError:
        preferred = WHISPER_REVISION
    if not snapshots.is_dir():
        raise ValueError(f"缺少 HF 快照目录：{snapshots}")
    checked = {}
    for directory in sorted(snapshots.iterdir()):
        if not directory.is_dir() or not _REVISION.fullmatch(directory.name):
            continue
        checked[directory] = model_issues("faster_whisper", {"model_path": str(directory)})
        if not checked[directory] and directory.name == preferred:
            return directory
    ready = [directory for directory, issues in checked.items() if not issues]
    if len(ready) == 1:
        return ready[0]
    if ready:
        raise ValueError("存在多个完整 HF 快照，请选择实际快照目录：\n" + "\n".join(map(str, ready)))
    detail = "\n".join(issue for issues in checked.values() for issue in issues)
    raise ValueError(f"没有完整的 {WHISPER_REPO} 快照：{detail or snapshots}")


def _canonical_model_id(model_id):
    # Older catalogs exposed the independent Qwen package under a synthetic
    # native id when no GSV was active. Qwen has no native GSV route.
    return "package:qwen_asr" if model_id == "native:qwen_asr" else model_id


class AsrModelStore:
    def __init__(self, data_dir=None):
        application = get_app_paths() if data_dir is None else ApplicationPaths(data_dir=data_dir)
        self.path = application.data_dir / "asr_model_sources.json"

    def state(self):
        try:
            data = read_json(self.path)
        except FileNotFoundError:
            return {"schema_version": 1, "gsv_root": "", "models": [
                _row(f"native:{engine}", engine, "native", "", {}, missing=["未配置本地 GPT-SoVITS 来源。"])
                for engine in ENGINE_LABELS]}
        if (not isinstance(data, dict) or data.get("schema_version") != 1 or not isinstance(data.get("models"), list)
                or not isinstance(data.get("gsv_root"), str)):
            raise ValueError("ASR 模型登记格式不正确。")
        return data

    @staticmethod
    def binding_scope(root, python=None):
        return _whisper_scope(root, python)

    def selected(self, state=None, *, model_id=None):
        state = self.state() if state is None else state
        model_id = _canonical_model_id(model_id or state.get("selected_model_id") or DEFAULT_MODEL_ID)
        for engine in ASR_MODELS:
            if model_id in (f"native:{engine}", f"package:{engine}"):
                return {"model_id": model_id, "engine": engine, "model_size": MODEL_SIZES[engine]}
        row = next((r for r in state["models"] if r["id"] == model_id), None)
        if not row:
            raise ValueError(f"当前选择的 ASR 模型已不存在：{model_id}。请重新选择。")
        return {"model_id": model_id, "engine": row["engine"], "model_size": row["model_size"]}

    def select(self, model_id):
        with exclusive_store_lease(self.path):
            state = self.state()
            if not model_id or not isinstance(model_id, str):
                raise ValueError("请选择 ASR 模型。")
            model_id = _canonical_model_id(model_id)
            candidate = {**state, "selected_model_id": model_id}
            self.selected(candidate)
            if model_id != (state.get("selected_model_id") or DEFAULT_MODEL_ID):
                item = next(row for row in self.catalog(state)["catalog"] if row["id"] == model_id)
                if not item["usable"]:
                    raise ValueError(item["detail"] or f"{item['label']} 当前不可用。")
                write_json(self.path, candidate)

    def catalog(self, data=None, session=None):
        """Combine registered files and runtime receipts without starting an engine."""
        from .asr_runtime_component import complete_package_binding, package_variants
        from .asr_runtime_selection import cached_whisper_load_error
        from .local_gsv import LocalGsvStore

        data = self.state() if data is None else data
        session = session or {}
        active = LocalGsvStore(self.path.parent).snapshot()["families"]["legacy"].get("active") or {}
        known = data.get("whisper_resolution", {})
        current = bool(active and active["root"] == known.get("root") and active["python"] == known.get("python"))
        rows = {r["id"]: r for r in data["models"]}
        catalog, packages = [], {}
        for engine in ASR_MODELS:
            packages[engine] = []
            for variant in package_variants(engine):
                try:
                    packages[engine].append(complete_package_binding(engine, data_dir=self.path.parent, variant=variant))
                except (OSError, ValueError):
                    continue
        ids = [f"native:{engine}" for engine in ENGINE_LABELS] + ["package:qwen_asr"]
        ids.extend(key for key in rows if not key.startswith("native:") and key not in ids)
        ids.extend(f"package:{engine}" for engine in ENGINE_LABELS if packages[engine] and
                   (active or data.get("selected_model_id") == f"package:{engine}"))
        for model_id in ids:
            explicit_package = model_id.startswith("package:")
            default = model_id.startswith("native:")
            entry = rows.get(model_id, {})
            engine = model_id.split(":", 1)[1] if default or explicit_package else entry["engine"]
            capability = data.get("runtime_checks", {}).get(engine, {}) if current else {}
            local_file = bool((current or not default) and entry.get("ready"))
            local_runtime = bool(capability.get("available"))
            active_session = (session.get("engine") == engine and session.get("model_id") in (None, model_id)
                              and session.get("state") in ("loading", "ready", "failed"))
            candidates = packages[engine] if explicit_package or not active else []
            runtime_path = Path(session.get("runtime_path") or "")
            active_package = next((pkg for pkg in candidates if active_session
                                   and Path(pkg["runtime"]["python"]) == runtime_path), None)
            package = active_package or next(iter(candidates), None)
            picked = entry
            origin = ""
            runtime = ""
            detail = ""
            if local_file and local_runtime and not active_package:
                origin = ("gsv_hf" if entry.get("linked_origin") == "hf" else "gsv_native") if default else "custom"
                runtime = active["python"]
            elif package and (default or local_file or explicit_package):
                use_registered = local_file and not (engine == "faster_whisper" and default)
                picked = entry if use_registered else package["model"]
                if use_registered:
                    origin = ("gsv_hf" if entry.get("linked_origin") == "hf" else "gsv_native") if default else "custom"
                else:
                    origin = "component"
                runtime = package["runtime"]["python"]
            else:
                if not local_file:
                    missing = entry.get("missing") if current else None
                    detail = "；".join(missing or ["当前来源没有该模型的可用权重。"])
                if not local_runtime:
                    detail += ("\n" if detail else "") + (capability.get("detail") or "没有已确认可用的模型运行环境。")
            found = local_file or bool((default or explicit_package) and package)
            usable = bool(origin)
            if engine == "faster_whisper" and local_file and not origin:
                origin = ("gsv_hf" if entry.get("linked_origin") == "hf" else "gsv_native") if default else "custom"
                runtime = active.get("python", "")
            path = picked.get("model_path", "") if found else ""
            load = "unloaded" if found else "missing"
            if engine == "faster_whisper" and local_file and not usable:
                load = "failed"
            if path and active_session and session.get("model_path") and (
                    Path(path) == Path(session["model_path"]) and
                    (not runtime or not session.get("runtime_path") or Path(runtime) == Path(session["runtime_path"]))):
                load = session.get("state", load)
                if session.get("detail"):
                    detail = session["detail"]
            runtime_failure = False
            if engine == "faster_whisper" and active and found and runtime == active["python"]:
                failure = cached_whisper_load_error(self.path.parent, active)
                if failure:
                    load, detail = "failed", failure
                runtime_failure = load == "failed" and (not local_runtime or bool(failure) or "运行依赖加载失败" in detail)
            label = ASR_MODELS[engine] if explicit_package or default else entry.get("label") or model_id
            catalog.append({"id": model_id, "engine": engine, "label": label,
                            "model_size": picked.get("model_size") or MODEL_SIZES[engine], "model_path": path,
                            "source": origin, "source_path": path, "runtime_path": runtime, "model_found": found,
                            "runtime_found": local_runtime or bool(package), "state": load, "detail": detail,
                            "runtime_failure": runtime_failure,
                            "usable": usable, "missing_component": (default or explicit_package) and not usable and not packages[engine]})
        selected_id = _canonical_model_id(data.get("selected_model_id") or DEFAULT_MODEL_ID)
        if selected_id not in {row["id"] for row in catalog}:
            catalog.append({"id": selected_id, "engine": "", "label": selected_id, "state": "missing",
                            "usable": False, "detail": "原先选用的模型已不在登记列表，请重新选择。",
                            "model_path": "", "source": "", "missing_component": False})
        return {"gsv_root": active["root"] if active else "", "selected_model_id": selected_id, "catalog": catalog,
                "manual_cache_allowed": current and bool(known.get("manual_cache_allowed")),
                "available_models": [r for r in catalog if r["usable"]],
                "missing_models": [r for r in catalog if r["missing_component"]]}

    def inspect(self, root, *, python=None, force=True, cancelled=None):
        directory = Path(root)
        if not directory.is_absolute():
            raise ValueError("已启用的 GPT-SoVITS 根目录必须是绝对路径。")
        scope = self.binding_scope(directory, python)
        with _INSPECT_LOCK:
            data = self.state()
            previous = data.get("whisper_resolution", {})
            if (not force and previous.get("files") and all(previous.get(k) == v for k, v in scope.items())
                    and data.get("runtime_checks") is not None
                    and all(_file_stamp(Path(p)) == stamp for p, stamp in previous["files"].items())):
                return data
            whisper, resolution = _automatic_whisper(scope)
            funasr_inputs = [directory / "tools/asr/funasr_asr.py"]
            funasr = _native_funasr_row(directory, funasr_inputs)
            from .asr_runtime_selection import inspect_local_engines
            checks, inputs = inspect_local_engines(scope, self.path.parent, data.get("runtime_checks", {}), cancelled)
            files = resolution["files"]
            for path in [*inputs, *funasr_inputs]:
                files[str(path)] = _file_stamp(path)
            with exclusive_store_lease(self.path):
                data = self.state()
                extras = [row for row in data["models"] if row["origin"] != "native"]
                if cancelled and cancelled():
                    raise InterruptedError("已取消 ASR 模型定位。")
                data.update(gsv_root=str(directory), whisper_resolution=resolution, runtime_checks=checks,
                            models=[funasr, whisper, *extras])
                write_json(self.path, data)
        return data

    def task_models(self, engine, model_id, *, cancelled=None):
        """In the ASR submission worker, validate only the chosen default binding."""
        if engine in ENGINE_LABELS and model_id in ("", None, f"native:{engine}"):
            from .local_gsv import LocalGsvStore
            active = LocalGsvStore(self.path.parent).snapshot()["families"]["legacy"].get("active")
            if active:
                return self.inspect(active["root"], python=active.get("python"), force=False, cancelled=cancelled)["models"]
        return self.state()["models"]

    def link_whisper_cache(self, profile, request_id, cancelled):
        """Only bind a complete GSV model. A miss leaves the user's current source intact."""
        from .local_gsv import LocalGsvStore

        scope = self.binding_scope(profile["root"], profile["python"])
        with _INSPECT_LOCK:
            route = whisper_route(scope["root"], scope["python"])
            row, resolution = _automatic_whisper(scope, route)
            if cancelled():
                raise InterruptedError("已取消 GSV 缓存定位。")
            active = LocalGsvStore(self.path.parent).snapshot()["families"]["legacy"].get("active") or {}
            if (active.get("root"), active.get("python")) != (scope["root"], scope["python"]):
                raise ValueError("已启用的 GPT-SoVITS 来源已变化，请重新定位缓存。")
            result = {"request_id": request_id, "root": scope["root"], "source": "", "model_path": "",
                      "status": "missing", "detail": "\n".join(row["missing"])}
            if not row["ready"]:
                if not route.get("native") and not route.get("hub"):
                    result.update(status="failed", detail=route["detail"])
                return result
            with exclusive_store_lease(self.path):
                data = self.state()
                if cancelled():
                    raise InterruptedError("已取消 GSV 缓存定位。")
                if data.get("gsv_root") != scope["root"]:
                    raise ValueError("GPT-SoVITS 来源尚未完成登记，请等待检测结束后重试。")
                previous = data.get("whisper_resolution", {})
                if all(previous.get(key) == value for key, value in scope.items()):
                    resolution["files"] = {**previous.get("files", {}), **resolution["files"]}
                data["whisper_resolution"] = resolution
                data["models"] = [row if item["id"] == row["id"] else item for item in data["models"]]
                write_json(self.path, data)
            return {**result, "status": "found", "model_path": row["model_path"], "detail": "",
                    "source": "gsv_hf" if row["linked_origin"] == "hf" else "gsv_native"}

    def cache(self, path):
        snapshot = _hf_snapshot(_absolute_directory(path, "HF 缓存或快照"))
        row = _row("hf:faster_whisper", "faster_whisper", "hf", snapshot, {"model_path": str(snapshot)},
                   label="Faster Whisper large-v3 · HF 缓存", missing=[], revision=snapshot.name)
        return self._store_row(row)

    def import_model(self, payload):
        engine = payload.get("engine")
        if engine not in ENGINE_LABELS:
            raise ValueError(f"不支持的 ASR 引擎：{engine}")
        keys = ("model_path",) if engine == "faster_whisper" else tuple(FUNASR_COMPONENTS)
        paths = {key: str(_absolute_directory(payload.get(key),
                                              "Whisper 模型" if engine == "faster_whisper" else
                                              FUNASR_COMPONENTS[key][0] + "模型")) for key in keys}
        missing = model_issues(engine, paths, custom=True)
        if missing:
            raise ValueError("\n".join(missing))
        row = _row(f"custom:{uuid4().hex}", engine, "custom", paths["model_path"], paths, missing=[],
                   label=str(payload.get("label") or Path(paths["model_path"]).name),
                   model_size="custom" if engine == "faster_whisper" else "large")
        return self._store_row(row)

    def _store_row(self, row):
        with exclusive_store_lease(self.path):
            data = self.state()
            existing = next((item for item in data["models"] if item["origin"] == row["origin"] == "custom"
                             and item["engine"] == row["engine"]
                             and all(item.get(key) == row.get(key) for key in FUNASR_COMPONENTS)), None)
            if existing:
                row["id"] = existing["id"]
            data["models"] = [item for item in data["models"] if item["id"] != row["id"]] + [row]
            write_json(self.path, data)
        return data

    def resolve(self, engine, model_id=None, *, models=None):
        selected = model_id or f"native:{engine}"
        if models is None:
            models = self.state()["models"]
        row = next((row for row in models if row["id"] == selected and row["engine"] == engine), None)
        if row is None:
            raise ValueError(f"未登记所选 ASR 模型：{selected}")
        if not row["ready"]:
            raise ValueError("\n".join(row["missing"]))
        return row
