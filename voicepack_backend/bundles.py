"""Pinned backend routing. Model storage is shared, executable sources are not."""

from dataclasses import dataclass
from pathlib import Path

LEGACY_BUNDLE = "legacy-20250604"
V5_BUNDLE = "official-v5-a3035089"
V5_COMMIT = "a3035089c65ca63eb7777a4b0dafd198ebe36cda"
V5_MODEL_REVISION = "8f8857563c040d542de108a2c18b0425abd6c9c5"
V5_VERSIONS = ("v5dev", "v5turbo")
# CPUFast：纯推理后端（上游 baicai-1145/GPT-SoVITS-CPUFast，无训练栈）。一期只允许
# inference 类任务 + v2ProPlus 版本（handoff §7.3 能力表）；源码包随包自带 venv
# （runtime/Scripts 布局），不进全局 runtime_selection——那是四款 GSV/ASR 共用的
# 单选，纯推理 venv 不能顶掉训练运行时。
CPUFAST_BUNDLE = "cpufast-03706cc"
CPUFAST_COMMIT = "03706cce25085a3f2522679193dd437896e0be21"
CPUFAST_VERSIONS = ("v2ProPlus",)
BUNDLE_IDS = (LEGACY_BUNDLE, V5_BUNDLE, CPUFAST_BUNDLE)
ASR_BUNDLE = "standalone-asr"


@dataclass(frozen=True)
class Bundle:
    bundle_id: str
    source_root: Path
    shared_root: Path
    baseline_path: Path
    local_source: dict = None
    asr_runtime: dict = None

    @property
    def runtime_profile(self):
        # Runtime selection is separate from the immutable source-bundle
        # identity. An invalid activation must fail, never fall back silently.
        if self.local_source is not None or self.asr_runtime is not None:
            return None
        from .runtime_profile import resolve_runtime
        return resolve_runtime(self.shared_root)

    @property
    def runtime_python(self):
        if self.asr_runtime is not None:
            return Path(self.asr_runtime["python"])
        if self.local_source is not None:
            return Path(self.local_source["python"])
        if self.bundle_id == CPUFAST_BUNDLE:
            # 随包 venv：exe 在 venv 原生 Scripts/ 布局（根布局会丢失 pyvenv.cfg
            # 检测，实测回退到用户全局 site-packages，不可用）。
            return self.source_root / "runtime" / "Scripts" / "python.exe"
        profile = self.runtime_profile
        return profile.python if profile is not None else self.source_root / "runtime/python.exe"

    @property
    def ffmpeg(self):
        # FFmpeg is a separate pinned utility, not a Python DLL dependency.
        if self.local_source is not None or self.asr_runtime is not None:
            from .tool_paths import get_tool_paths
            return get_tool_paths().export_ffmpeg
        profile = self.runtime_profile
        return profile.ffmpeg if profile is not None else self.shared_root / "runtime/ffmpeg.exe"

    @property
    def ffprobe(self):
        if self.local_source is not None or self.asr_runtime is not None:
            from .tool_paths import get_tool_paths
            return get_tool_paths().export_ffprobe
        profile = self.runtime_profile
        return profile.ffprobe if profile is not None else self.shared_root / "runtime/ffprobe.exe"


def shared_root_from_source(root):
    root = Path(root).resolve()
    if root.name in (V5_BUNDLE, CPUFAST_BUNDLE) and root.parent.name == "bundles":
        return root.parent.parent
    return root


# resolve_bundle 的结果缓存：{（normcase 共享根, 后端包）: (指纹, Bundle)}。设备探测链一次
# 切换里会重复解析 3+ 次（key_for / _pump 校验 / require_optional_gsv_runtime），每次都
# stat + 扫 baseline 目录，是音频页首次接管卡顿的重复 IO 大头（2026-10-25 剖析）。
# Bundle 是 frozen dataclass，共享实例安全。
#
# 指纹必须覆盖**派生 baseline_path 用到的全部入口**，不只是 runtime_selection.json：
# 「gsv_profile.json 与组件清单只随独立安装进程变化」这个旧假设在本仓不成立——
# installer_gui.py:868 就是在**本进程存活期间**起 setup_install 子进程写这些文件的。
# 漏掉这两个入口会让缓存端出改名前/安装前的 baseline 地址，任务据此冻结的源码身份就是
# 错的（身份钉死属红线，不能靠「装完重启」兜）。三者各一次 stat，命中成本 3 次 stat，
# 仍远低于一次重解析。
_BUNDLE_CACHE: dict = {}


def _bundle_source(shared: Path, selected: str) -> Path:
    """后端包源码根的唯一定义，既供解析也供缓存键，避免两处漂移。"""
    if selected == CPUFAST_BUNDLE:
        return shared / "bundles" / CPUFAST_BUNDLE
    if selected == V5_BUNDLE:
        return shared / "bundles" / V5_BUNDLE
    return shared


def _entry_stamp(path: Path):
    try:
        address = path.stat()
    except OSError:
        return None
    return (address.st_mtime_ns, address.st_size)


def _selection_stamp(shared: Path, selected: str):
    import os

    source = _bundle_source(shared, selected)
    marker = shared / "runtime_selection.json"
    try:
        stat = marker.stat()
    except OSError:
        stat = None
    return (os.path.normcase(str(shared)),
            None if stat is None else (stat.st_mtime_ns, stat.st_size),
            _entry_stamp(source / "gsv_profile.json"),
            _entry_stamp(source.parent / "component_manifest.json"))


def invalidate_cache() -> int:
    """丢掉全部 `resolve_bundle` 结果缓存，返回被清除的条目数。

    给「本进程内刚刚改过 tool/gsv 布局」的调用点用——安装器 GUI 就是在自己活着的时候
    起 `setup_install` 子进程写 `gsv_profile.json`／`component_manifest.json`
    （`installer_gui.py:868`）。缓存键已经覆盖这些入口，但正确性不该押在文件系统
    时间粒度上：显式清一次，下一次解析必然按磁盘实况重算。
    """
    cleared = len(_BUNDLE_CACHE)
    _BUNDLE_CACHE.clear()
    return cleared


def resolve_bundle(version=None, shared_root=None, bundle_id=None):
    """带进程内结果缓存的入口；解析逻辑见 :func:`_resolve_bundle_uncached`。

    版本/包兼容性校验必须在缓存查找**之前**：不兼容组合（如 v4+V5_BUNDLE）与
    合法组合共享同一缓存键，命中路径若不校验就会静默返回错误包
    （tests.test_v5_backend.test_incompatible_explicit_bundle_is_blocked 曾因此红）。
    """
    import os

    if shared_root is None:
        from .local_gsv import resolve_local_gsv
        return local_bundle(resolve_local_gsv(version, backend_bundle_id=bundle_id), version, bundle_id)
    shared = shared_root_from_source(shared_root)
    selected = bundle_id or (V5_BUNDLE if version in V5_VERSIONS else LEGACY_BUNDLE)
    if selected not in BUNDLE_IDS:
        raise ValueError("未知GSV后端包：%s" % selected)
    if version in V5_VERSIONS and selected != V5_BUNDLE or version not in (None,) + V5_VERSIONS and selected == V5_BUNDLE:
        raise ValueError("GSV版本与冻结后端包不匹配")
    if selected == CPUFAST_BUNDLE and version is not None and version not in CPUFAST_VERSIONS:
        raise ValueError("CPUFast后端只支持推理版本的 %s（收到 %s）"
                         % ("/".join(CPUFAST_VERSIONS), version))
    cache_key = (os.path.normcase(str(shared)), selected)
    stamp = _selection_stamp(shared, selected)
    cached = _BUNDLE_CACHE.get(cache_key)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    bundle = _resolve_bundle_uncached(version, shared_root, bundle_id)
    _BUNDLE_CACHE[cache_key] = (stamp, bundle)
    return bundle


def _resolve_bundle_uncached(version=None, shared_root=None, bundle_id=None):
    """缓存未命中时的实际解析；兼容性校验已在 :func:`resolve_bundle` 入口完成。"""
    if shared_root is None:
        from .tool_paths import get_tool_paths
        shared_root = get_tool_paths().gsv_root
    shared = shared_root_from_source(shared_root)
    selected = bundle_id or (V5_BUNDLE if version in V5_VERSIONS else LEGACY_BUNDLE)
    if selected == CPUFAST_BUNDLE:
        source = _bundle_source(shared, selected)
        baseline = Path(__file__).with_name("source_baseline_cpufast.json")
        return Bundle(selected, source, shared, baseline)
    source = _bundle_source(shared, selected)
    if selected == V5_BUNDLE:
        if (source / "gsv_profile.json").is_file():
            from .gsv_profile import profile_baseline_path
            baseline = profile_baseline_path(source, "v5")
        else:
            baseline = Path(__file__).with_name("source_baseline_v5.json")
    else:
        from .source_baselines import select_baseline_path
        baseline = select_baseline_path(source, verify=False)
    return Bundle(selected, source, shared, baseline)


def request_bundle(request):
    inputs = request.get("inputs", {})
    kind, version = request.get("kind"), request.get("gsv_version")
    selected = request.get("backend_bundle_id")
    source = inputs.get("local_gsv_source")
    if kind == "asr" and source is None and not inputs.get("_managed_runtime"):
        from .asr_runtime_component import complete_package_binding, runtime_binding

        frozen = inputs.get("asr_runtime") or {}
        package_engine = frozen.get("package_engine")
        if package_engine and package_engine != request.get("parameters", {}).get("engine"):
            raise ValueError("本任务冻结的 ASR 组件与选定模型不匹配。")
        if package_engine:
            runtime = complete_package_binding(package_engine, variant=frozen.get("variant", "cpu"))["runtime"]
            if "variant" not in frozen and runtime.get("variant") == "cpu":
                runtime = {key: value for key, value in runtime.items() if key != "variant"}
        else:
            runtime = runtime_binding()
        if selected not in (None, "", ASR_BUNDLE) or inputs.get("asr_runtime", runtime) != runtime:
            raise ValueError("本任务冻结的独立 ASR 运行组件不再可用，请重新提交。")
        root = Path(runtime["python"]).parent
        return Bundle(ASR_BUNDLE, root, root, None, asr_runtime=runtime)
    engine = request.get("parameters", {}).get("engine", "faster_whisper") if kind == "asr" else None
    if source is None and not inputs.get("_managed_runtime"):
        from .local_gsv import resolve_local_gsv
        source = resolve_local_gsv(version, kind, engine, backend_bundle_id=selected)
        return local_bundle(source, version, selected, kind)
    if source is not None:
        from .local_gsv import require_local_capability, validate_local_runtime
        validate_local_runtime(source)
        require_local_capability(source, version, kind, engine)
        return local_bundle(source, version, selected, kind)
    # ASR keeps its shared source/model identity. Its interpreter follows only
    # an explicitly activated, verified runtime profile; changing the training
    # version alone must not change ASR or install or fall back to dependencies.
    if request.get("kind") == "asr":
        # ASR 恒走 legacy 是既定强路由；用户显式指定 CPUFast 属无效选择——按
        # 「无效选择必须报错，不静默替换」纪律拒绝，而不是默默换后端跑。
        if request.get("backend_bundle_id") == CPUFAST_BUNDLE:
            raise ValueError("CPUFast后端不支持ASR；ASR一律走原后端。")
        bundle = resolve_bundle(None, request.get("inputs", {}).get("gsv_root"), LEGACY_BUNDLE)
    else:
        bundle = resolve_bundle(request.get("gsv_version"), request.get("inputs", {}).get("gsv_root"),
                                request.get("backend_bundle_id"))
    if bundle.bundle_id == CPUFAST_BUNDLE:
        kind = request.get("kind")
        if kind != "inference":
            raise ValueError("CPUFast后端只允许推理任务（收到 %s）；训练/数据集/ASR一律走原后端。" % kind)
        if request.get("gsv_version") not in CPUFAST_VERSIONS:
            raise ValueError("CPUFast后端只支持 %s 的推理（收到 %s）。"
                             % ("/".join(CPUFAST_VERSIONS), request.get("gsv_version")))
    from .tool_paths import require_optional_gsv_execution
    require_optional_gsv_execution(bundle, request.get("kind"), request.get("gsv_version"))
    return bundle


def local_bundle(source, version, bundle_id=None, kind=None):
    family = source["family"]
    expected = ("asr" if kind == "asr" else "cpufast" if bundle_id == CPUFAST_BUNDLE else
                "v5" if version in V5_VERSIONS else "legacy")
    if family != expected or family == "cpufast" and kind not in (None, "inference"):
        raise ValueError("冻结本地 GSV 来源与任务版本或类型不匹配。")
    selected = {"legacy": LEGACY_BUNDLE, "v5": V5_BUNDLE,
                "cpufast": CPUFAST_BUNDLE, "asr": LEGACY_BUNDLE}[family]
    if bundle_id is not None and bundle_id != selected:
        raise ValueError("冻结本地 GSV 来源与后端包不匹配。")
    baselines = {"legacy-original": "source_baseline_legacy_original.json",
                 "legacy-archive": "source_baseline.json", "v5-a3035089": "source_baseline_v5.json",
                 "cpufast-03706cc": "source_baseline_cpufast.json"}
    baseline = (Path(source["python"]) if source.get("adapter") == "native"
                else Path(__file__).with_name(baselines.get(source["adapter"], "local_gsv.py")))
    return Bundle(selected, Path(source["root"]), Path(source["shared"]), baseline, source)


def request_runtime_identity(request, bundle):
    if bundle.asr_runtime is not None:
        actual = bundle.asr_runtime
        if request.get("runtime_profile") and request["runtime_profile"] != actual:
            raise ValueError("本任务冻结的独立 ASR 运行组件已变更。")
        return actual
    if bundle.local_source is None:
        from .runtime_profile import validate_request_runtime
        return validate_request_runtime(request, bundle.shared_root)
    actual = {"local_source_identity": bundle.local_source["identity"],
              "python": str(bundle.runtime_python)}
    if request.get("runtime_profile") and request["runtime_profile"] != actual:
        raise ValueError("已冻结任务的本地运行环境已变化。")
    return actual


def freeze_execution_source(request):
    bundle = request_bundle(request)
    request["backend_bundle_id"] = bundle.bundle_id
    request["runtime_profile"] = request_runtime_identity(request, bundle)
    if bundle.asr_runtime is not None:
        request["inputs"]["asr_runtime"] = bundle.asr_runtime
    if bundle.local_source is not None:
        from .local_gsv import require_local_output_outside
        from .application_paths import get_app_paths

        require_local_output_outside(bundle.local_source, get_app_paths().data_dir)
        require_local_output_outside(bundle.local_source, request["project_path"])
        request["inputs"]["local_gsv_source"] = bundle.local_source
        request["inputs"]["gsv_root"] = str(bundle.shared_root)
        weights = _training_weight_identities(request, bundle)
        if weights:
            frozen = request["inputs"].setdefault("local_training_weights", weights)
            if frozen != weights:
                raise ValueError("训练底模已变化，不能沿用本次冻结任务。")
        if request["kind"] == "inference" and request["parameters"].get("model_source") == "pretrained":
            from .inference import validate_external_model_paths
            from .local_gsv import model_paths
            paths = model_paths(bundle.local_source, request["gsv_version"])
            identities = validate_external_model_paths(paths["pretrained_gpt"], paths["pretrained_g"])["file_identities"]
            frozen = request["inputs"].setdefault("local_pretrained_files", identities)
            if frozen != identities:
                raise ValueError("预训练权重已变化，不能沿用本次冻结任务。")
    return bundle


def _training_weight_identities(request, bundle):
    from .configuration import is_lora_version
    from .preflight import resolve_model

    kind = request["kind"]
    parameters = request["parameters"]
    fields = []
    if kind in ("dataset_all", "dataset_1a"):
        fields.append("bert_path")
    if kind in ("dataset_all", "dataset_1b"):
        fields.append("ssl_path")
    if kind in ("dataset_all", "dataset_1c", "sovits_train"):
        fields.append("pretrained_g")
    if kind == "sovits_train" and not is_lora_version(request["gsv_version"]):
        fields.append("pretrained_d")
    if kind == "gpt_train":
        fields.append("pretrained_gpt")
    weights = {}
    for key in fields:
        value = parameters.get(key)
        if not value:
            continue
        path = Path(resolve_model(bundle.shared_root, value))
        if path.is_dir():
            files = [path / name for name in ("config.json", "preprocessor_config.json", "pytorch_model.bin",
                                             "model.safetensors", "tokenizer.json", "vocab.txt")]
        else:
            files = [path]
        for file in files:
            try:
                stat = file.stat()
                weights[str(file)] = [stat.st_dev & 0xffffffff, stat.st_ino, stat.st_size, stat.st_mtime_ns]
            except FileNotFoundError:
                weights[str(file)] = None
    return weights


def validate_local_training_weights(request, bundle):
    frozen = request.get("inputs", {}).get("local_training_weights")
    if frozen and frozen != _training_weight_identities(request, bundle):
        raise ValueError("训练底模在排队后已变化，请重新提交任务。")


def compatible_local_source(bundle, fingerprint):
    source = bundle.local_source
    if source is None or not fingerprint:
        return False
    if fingerprint == source["source_fingerprint"]:
        return True
    if source.get("adapter") == "native":
        return fingerprint in source.get("previous_fingerprints", ())
    from .storage import object_hash, read_json
    from .gsv_profile import source_identities_compatible
    upstream = object_hash(read_json(bundle.baseline_path)["files"])
    return source_identities_compatible(upstream, fingerprint)


def source_bundle(root):
    root = Path(root).resolve()
    if root.name == CPUFAST_BUNDLE and root.parent.name == "bundles":
        # CPUFast 源码包没有 gsv_profile.json / component_manifest.json，也不能落到
        # legacy 基线（否则会用 187 文件旧清单去校验 210 文件纯推理树）。按包名钉身份。
        return resolve_bundle(None, root, CPUFAST_BUNDLE)
    return resolve_bundle("v5turbo" if root.name == V5_BUNDLE and root.parent.name == "bundles" else None, root)


def snapshot_identity(bundle):
    from .storage import object_hash, read_json
    if bundle.local_source is not None:
        source = bundle.local_source
        return {"backend_bundle_id": bundle.bundle_id, "local_identity": source["identity"],
                "source_fingerprint": source["source_fingerprint"], "adapter": source["adapter"]}
    baseline = read_json(bundle.baseline_path)
    if bundle.bundle_id == V5_BUNDLE and baseline.get("commit") != V5_COMMIT:
        raise ValueError("V5源码基线不是已批准的官方commit")
    if bundle.bundle_id == CPUFAST_BUNDLE and baseline.get("commit") != CPUFAST_COMMIT:
        raise ValueError("CPUFast源码基线不是已审计的上游commit")
    identity = {"backend_bundle_id": bundle.bundle_id,
            "source_fingerprint": object_hash(baseline["files"]),
            "source_commit": baseline.get("commit"), "baseline_path": str(bundle.baseline_path)}
    if baseline.get("profile_id"):
        identity.update(component_profile=baseline["profile_id"],
                        upstream_source_fingerprint=baseline["upstream_fingerprint"])
    return identity


def pretrained_paths(version, shared_root=None, bundle_id=None, variant=None):
    """Official pinned config.py defaults. Does not load or download models."""
    if variant in V5_VERSIONS:
        version = variant
    bundle = resolve_bundle(version, shared_root, bundle_id)
    if version not in V5_VERSIONS:
        raise ValueError("此默认路径接口仅描述官方V5分支")
    root = bundle.shared_root / "GPT_SoVITS/pretrained_models"
    paths = {"pretrained_g": str(root / "gsv-v5-pretrained" / ("s2G%s.pth" % version)),
             "pretrained_d": "", "pretrained_gpt": str(root / "s1v3.ckpt"),
             "bert_path": str(root / "chinese-roberta-wwm-ext-large"),
             "ssl_path": str(root / "chinese-hubert-base"),
             "vocoder_path": str(root / "gsv-v5-pretrained/vocoder.pth")}
    paths.update(sovits_export=paths["pretrained_g"], gpt_export=paths["pretrained_gpt"])
    return paths


def default_training_parameters(version, shared_root=None):
    """V5 WebUI values; batch None is calculated from measured hardware later."""
    paths = pretrained_paths(version, shared_root)
    result = {key: paths[key] for key in ("pretrained_g", "pretrained_d", "pretrained_gpt", "bert_path", "ssl_path")}
    result.update(experiment_name="", batch_sovits=None, batch_gpt=None,
        sovits_epochs=2, sovits_save_every=1, sovits_save_latest=True, sovits_save_weights=True,
        gpt_epochs=15, gpt_save_every=5, gpt_save_latest=True, gpt_save_weights=True, gpt_dpo=False,
        grad_ckpt=False, lora_rank=32)
    result.update({key: "" for key in ("gpu_1a", "gpu_1b", "gpu_1c", "gpu_sovits", "gpu_gpt")})
    return result


def acceleration_capabilities(version, shared_root=None):
    """Describe optional paths without importing Torch or probing a GPU.

    ``available`` means the UI may request the path, not that it has run on the
    user's GPU. The task's actual device/dtype checks still select acceleration
    or report a fallback to ordinary inference with the same frozen settings.
    """
    from .storage import MANIFEST_JSON_BYTES, read_json
    unavailable = "此版本未接入可选AR加速"
    report = {"backend_bundle_id": LEGACY_BUNDLE,
              "use_cuda_graph": {"available": False, "requestable": False, "verified": False, "reason": unavailable},
              "use_flash_attention": {"available": False, "requestable": False, "verified": False, "reason": unavailable}}
    if version not in V5_VERSIONS:
        return report
    bundle = resolve_bundle(version, shared_root)
    report["backend_bundle_id"] = bundle.bundle_id
    reason = "V5运行时尚未完成部署校验"
    try:
        manifest = read_json(bundle.source_root / "component_manifest.json",
                             limit=MANIFEST_JSON_BYTES)
        identity = snapshot_identity(bundle)
        runtime = manifest.get("runtime", {})
        installed = (manifest.get("bundle_id") == bundle.bundle_id
                     and manifest.get("commit") == V5_COMMIT
                     and manifest.get("source_fingerprint") == identity["source_fingerprint"]
                     and manifest.get("status") == "runtime_installed"
                     and isinstance(runtime, dict) and "+cu" in str(runtime.get("torch", ""))
                     and bundle.runtime_python.is_file())
        adapters = ("tools/acceleration.py", "GPT_SoVITS/Accel/adapter.py",
                    "GPT_SoVITS/Accel/PyTorch/AR/backends/torch_static_cuda_graph.py")
        if installed and all((bundle.source_root / path).is_file() for path in adapters):
            report["use_cuda_graph"] = {"available": True, "requestable": True, "verified": False,
                "reason": "可请求CUDA Graph；任务会检查实际GPU，失败时使用同设置普通CUDA推理"}
            reason = "未安装经部署记录确认的FlashAttention组件"
            site = bundle.runtime_python.parent / "Lib/site-packages"
            native = any(site.glob("flash_attn*_cuda*.pyd"))
            flash_adapter = bundle.source_root / "GPT_SoVITS/Accel/PyTorch/AR/backends/flash_attn_varlen_cuda_graph.py"
            if runtime.get("flash_attention_installed") is True and native and flash_adapter.is_file():
                report["use_flash_attention"] = {"available": True, "requestable": True, "verified": False,
                    "reason": "可请求FlashAttention；任务会检查实际GPU、精度与模块，失败时使用同设置普通CUDA推理"}
            else:
                report["use_flash_attention"]["reason"] = reason
            return report
        if installed:
            reason = "V5可选加速适配文件缺失"
    except (OSError, ValueError, KeyError, TypeError):
        pass
    for key in ("use_cuda_graph", "use_flash_attention"):
        report[key]["reason"] = reason
    return report
