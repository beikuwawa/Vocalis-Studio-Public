"""One process-local TTS object, audited reference cache and safe pair switch.

Only ``acquire`` imports the bundled model runtime. Importing this module in the
GUI is safe. Third-party mathematics and generation settings are unchanged.
"""
import copy
import importlib
import io
import os
import shutil
import sys
import time
from collections import OrderedDict
from contextlib import contextmanager
from functools import lru_cache, partial, wraps
from pathlib import Path
from types import SimpleNamespace

from .bundles import CPUFAST_BUNDLE, LEGACY_BUNDLE, V5_VERSIONS
from .storage import file_hash, object_hash, read_json
from .runtime_diagnostics import timed, span, count, current
from .runtime_file_identity import file_change_token, plain_single_file

RESIDENT_ADAPTER_VERSION = "resident-inference-3"


class SessionRebuildRequired(RuntimeError):
    pass


# Torch 2.5 takes classes, not (class, path) tuples. Never import the exporter's class.
_ExternalSoVITSConfig = type("HParams", (), {"__module__": "utils"})


def _legacy_hparams(data):
    """Map only protocol-2 HParams() constructors to inert OrderedDict state."""
    if b"cutils\nHParams\n" not in data:
        return data
    import pickletools

    result = bytearray()
    start = 0
    class_memo = None
    ops = iter(pickletools.genops(data))
    for op, arg, pos in ops:
        if op.name == "GLOBAL" and arg == "utils HParams":
            result.extend(data[start:pos])
            result.extend(b"ccollections\nOrderedDict\n")
            memo, class_memo, start = next(ops)
            if memo.name not in ("BINPUT", "LONG_BINPUT"):
                raise ValueError("不支持的 HParams 类声明")
        elif op.name not in ("BINGET", "LONG_BINGET") or arg != class_memo:
            continue
        args, _, _ = next(ops)
        ctor, _, pos = next(ops)
        if args.name != "EMPTY_TUPLE" or ctor.name != "NEWOBJ":
            raise ValueError("不支持的 HParams 构造参数")
        result.extend(data[start:pos])
        result.extend(b"R")  # REDUCE with empty arguments, BUILD holds config fields.
        start = pos + 1
    result.extend(data[start:])
    return bytes(result)


def _legacy_sovits_load(serialization, source):
    # Torch 2.0 lacks safe_globals. Keep its weights-only VM and ZIP tensor
    # reader, adapting only the in-memory data.pkl stream before decoding.
    class ConfigReader(serialization._weights_only_unpickler.Unpickler):
        def __init__(self, stream, **kwargs):
            super().__init__(io.BytesIO(_legacy_hparams(stream.read())), **kwargs)

    with serialization._open_file_like(source, "rb") as stream, serialization._open_zipfile_reader(stream) as archive:
        return serialization._load(archive, map_location="cpu",
                                   pickle_module=SimpleNamespace(Unpickler=ConfigReader),
                                   encoding="utf-8")


def _plain_external_config(value):
    if isinstance(value, _ExternalSoVITSConfig) or (isinstance(value, OrderedDict) and not value and vars(value)):
        value = vars(value)
    if isinstance(value, dict):
        return {key: _plain_external_config(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_plain_external_config(item) for item in value)
    return value


@timed("resident.engine.adapter_fingerprint")
def adapter_fingerprint():
    directory = Path(__file__).parent
    if __file__.endswith(".pyc"):
        return read_json(directory / "adapter_fingerprint.json")["adapter_fingerprint"]
    return object_hash({name: file_hash(directory / name) for name in
                        ("worker.py", "inference.py", "external_weights.py", "inference_references.py", "resident_worker.py", "resident_inference.py",
                         "resident_environment.py", "native_gsv_api.py", "native_gsv_io.py",
                         "portable_runtime.py", "overlay.py", "v5_overlay.py",
                         "bundles.py", "source_baselines.py", "source_baseline.json",
                         "source_baseline_legacy_original.json", "source_baseline_v5.json",
                         "source_baseline_cpufast.json",
                         "runtime_profile.py", "language_resources.py", "runtime_file_identity.py")})


local_adapter_fingerprint = lru_cache(maxsize=1)(adapter_fingerprint)


def normalized_prompt(item, splits):
    text = item.get("prompt_text", "").strip("\n")
    if text and text[-1] not in splits:
        text += "." if item.get("prompt_lang") == "en" else "。"
    return text


@timed("resident.engine.reference_identity")
def reference_identity(item, pair, frontend, device, splits, *, audio_sha256=None, auxiliary_sha256=None):
    """Identity is content and order, never the disposable request path."""
    auxiliary_sha256 = auxiliary_sha256 or {}
    return object_hash({"audio": audio_sha256 or file_hash(item["ref_audio_path"]),
        "auxiliary": [auxiliary_sha256.get(value) or file_hash(value)
                      for value in item.get("aux_ref_audio_paths", [])],
        "text": normalized_prompt(item, splits), "language": item.get("prompt_lang"),
        "pair": pair, "frontend": frontend, "device": device.get("device_id", device)})


def empty_prompt_cache():
    return {"ref_audio_path": None, "prompt_semantic": None, "refer_spec": [],
            "prompt_text": None, "prompt_lang": None, "phones": None,
            "bert_features": None, "norm_text": None, "aux_ref_audio_paths": []}


@contextmanager
def reference_diagnostics(module, engine):
    """Use identical call timings for resident and direct official TTS comparisons."""
    if current() is None:
        yield
        return
    bindings = []

    def measure(owner, name, label):
        mapping = isinstance(owner, dict)
        original = owner.get(name) if mapping else getattr(owner, name, None)
        if not callable(original):
            return
        namespace = owner if mapping else vars(owner)
        existed = name in namespace
        saved = namespace.get(name)
        @wraps(original)
        def call(*args, **kwargs):
            count("reference.calls." + label)
            with span("reference." + label):
                return original(*args, **kwargs)
        bindings.append((owner, name, mapping, existed, saved))
        if mapping:
            owner[name] = call
        else:
            setattr(owner, name, call)

    try:
        # Lazy imports happen here once; record them rather than hiding setup time.
        with span("reference.diagnostics_bindings"):
            librosa = getattr(module, "librosa", None)
            load = getattr(librosa, "load", None)
            measure(librosa, "load", "audio.librosa_load")
            measure(getattr(load, "__globals__", {}), "resample", "audio.librosa_resample")
            measure(getattr(module, "torchaudio", None), "load", "audio.torchaudio_load")
            measure(module, "resample", "audio.torchaudio_resample")
            measure(module, "spectrogram_torch", "audio.spectrogram")
            measure(getattr(getattr(engine, "cnhuhbert_model", None), "model", None),
                    "forward", "audio.hubert_forward")
            measure(getattr(engine, "vits_model", None), "extract_latent", "audio.extract_latent")
            preprocessor = getattr(engine, "text_preprocessor", None)
            measure(preprocessor, "clean_text_inf", "text.clean_phonemes")
            measure(preprocessor, "segment_and_extract_feature_for_text", "text.frontend")
            measure(preprocessor, "get_bert_feature", "text.bert_features")
            measure(getattr(engine, "bert_model", None), "forward", "text.bert_forward")
        yield
    finally:
        for owner, name, mapping, existed, saved in reversed(bindings):
            if mapping:
                if existed:
                    owner[name] = saved
                else:
                    owner.pop(name, None)
            elif existed:
                setattr(owner, name, saved)
            else:
                delattr(owner, name)


@contextmanager
def v4_reference_wav_decoder(module, path):
    # The legacy v4 adapter calls librosa.load(path, sr=16000) for semantic audio.
    # For mono PCM WAV, use the same SoundFile/SoXR stages without importing the
    # rest of librosa.core.audio; duration, padding and model features stay intact.
    from importlib.metadata import PackageNotFoundError, version

    original = getattr(module, "librosa", None)
    try:
        supported = original is not None and version("librosa") == "0.10.2"
    except PackageNotFoundError:
        supported = False
    if not supported or Path(path).suffix.lower() != ".wav":
        yield
        return

    def load(value, *args, **kwargs):
        if str(value) == str(path) and not args and kwargs == {"sr": 16000}:
            import math
            try:
                import soundfile
                import soxr
                import numpy
                with soundfile.SoundFile(value) as audio:
                    if audio.format == "WAV" and audio.channels == 1 and audio.subtype.startswith("PCM_"):
                        signal, rate = audio.read(dtype="float32"), audio.samplerate
                        if rate != 16000:
                            count = math.ceil(signal.shape[0] * (16000 / rate))
                            signal = soxr.resample(signal, rate, 16000, quality="soxr_hq")
                            signal = (numpy.pad(signal, (0, count - len(signal)))
                                      if len(signal) < count else signal[:count])
                        return signal, 16000
            except (ImportError, OSError, RuntimeError):
                pass
        return original.load(value, *args, **kwargs)

    # Only replace this adapter module's binding, never the imported librosa module.
    module.librosa = SimpleNamespace(load=load)
    try:
        yield
    finally:
        module.librosa = original


class InferenceEngine:
    """Single engine and single reference. Switching is serialized by the host."""
    def __init__(self, spec, work_dir):
        self.spec = copy.deepcopy(spec)
        self.work_dir = Path(work_dir).resolve()
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.module = self.torch = self.engine = None
        self.healthy = True
        self.engine_generation = self.model_generation = 0
        self.reference_key = self.pair_key = self.compatibility_key = None
        self.reference_cache_hit = False
        self.model_reused = False
        self.current_progress = None
        self.current_request = None
        self.guards = []
        self.methods = []
        self.frontends = set()
        self.counts = {"tts_import": 0, "tts_construct": 0, "gpt_load": 0,
                       "sovits_load": 0, "bert_load": 0, "hubert_load": 0,
                       "vocoder_load": 0, "reference_audio": 0, "reference_text": 0}
        self.timings = {}
        self.guards_info = {}
        self.adapter = adapter_fingerprint()
        # Evidence belongs to the actually loaded object, not a general SHA cache.
        self._loaded_model_files = None
        self._candidate_model_files = None

    @staticmethod
    def _model_observation(path, *, allow_native=False):
        before = plain_single_file(path)
        token = file_change_token(path, allow_native=allow_native)
        after = plain_single_file(path)
        if before != after:
            raise SessionRebuildRequired("模型路径在身份检查期间变化：%s" % path)
        return token if before is not None else None

    @staticmethod
    def _model_observer(resolved, observe):
        if resolved.get("local_gsv_source") is not None:
            return partial(observe, allow_native=True)
        return observe

    @staticmethod
    def _model_inventory(resolved):
        result = {}
        def add(path, expected, role, group):
            path = Path(path)
            if not path.is_file():
                raise ValueError("模型文件缺失：%s" % path)
            key = os.path.normcase(os.path.abspath(str(path)))
            entry = result.setdefault(key, {"path": str(path), "expected": expected,
                                           "roles": [], "group": group})
            if entry["expected"] and expected and entry["expected"] != expected:
                raise ValueError("同一模型文件的冻结SHA冲突：%s" % path)
            if expected:
                entry["expected"] = expected
            entry["roles"].append(role)
            if group == "shared":
                entry["group"] = group
        for role in ("gpt", "sovits"):
            row = resolved[role]
            if not row.get("sha256"):
                raise ValueError("模型配对缺少冻结SHA：%s" % role)
            add(row["path"], row["sha256"], role, "pair")
        for row in resolved["dependencies"]:
            path = Path(row["path"])
            group = "pair" if row["role"] == "sovits_base" or (
                resolved.get("local_gsv_source") is not None and row["role"] in ("sv", "vocoder")
            ) else "shared"
            if not path.exists():
                raise ValueError("模型依赖缺失：%s" % path)
            expected = {os.path.normcase(os.path.abspath(str(f["path"]))): f["sha256"]
                        for f in row.get("files", [])}
            files = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
            if not files:
                raise ValueError("模型依赖目录为空：%s" % path)
            for item in files:
                digest = row.get("sha256") if path.is_file() else expected.get(os.path.normcase(os.path.abspath(str(item))))
                add(item, digest, row["role"], group)
        return result

    @classmethod
    @timed("resident.engine.cold_model_hashes")
    def verify_cold_model_files(cls, resolved, check_cancel):
        candidate = {}
        observe = cls._model_observer(resolved, cls._model_observation)
        for key, row in cls._model_inventory(resolved).items():
            check_cancel()
            candidate[key] = cls._hash_model_file(row, observe(row["path"]), observe)
        return candidate

    @staticmethod
    def _hash_model_file(row, observation, observe):
        digest = file_hash(row["path"])
        count("resident.engine.model_load_full_reads", 1)
        if observation != observe(row["path"]):
            raise SessionRebuildRequired("模型文件在完整校验期间变化：%s" % row["path"])
        if row["expected"] and digest != row["expected"]:
            raise ValueError("模型文件与冻结SHA不一致：%s" % row["path"])
        return dict(row, digest=digest, observation=observation)

    @timed("resident.engine.model_load_validation")
    def _prepare_model_files(self, resolved, cold_verified=None):
        self._candidate_model_files = None
        inventory = self._model_inventory(resolved)
        loaded = self._loaded_model_files
        observe = self._model_observer(resolved, self._model_observation)
        if cold_verified is not None and loaded is None:
            verified_inventory = {
                key: {field: value for field, value in row.items() if field not in ("digest", "observation")}
                for key, row in cold_verified.items()
            }
            if inventory != verified_inventory:
                raise SessionRebuildRequired("模型目录在完整校验后变化")
            for key, row in cold_verified.items():
                observation = observe(row["path"])
                if row["observation"] is None:
                    cold_verified[key] = self._hash_model_file(inventory[key], observation, observe)
                elif observation != row["observation"]:
                    raise SessionRebuildRequired("模型文件在完整校验后变化：%s" % row["path"])
            self._candidate_model_files = cold_verified
            return
        def metadata(rows, group):
            return {key: row for key, row in rows.items() if row["group"] == group}
        old_metadata = {key: {field: value for field, value in row.items()
                             if field not in ("digest", "observation")}
                        for key, row in (loaded or {}).items()}
        if loaded is not None and metadata(inventory, "shared") != metadata(old_metadata, "shared"):
            raise SessionRebuildRequired("通用模型库存或冻结记录变化，需要重建会话")
        pair_changed = loaded is None or metadata(inventory, "pair") != metadata(old_metadata, "pair")
        candidate = {}
        for key, row in inventory.items():
            observation = observe(row["path"])
            saved = (loaded or {}).get(key)
            reuse = saved is not None and not (row["group"] == "pair" and pair_changed)
            if reuse:
                if observation is None or saved["observation"] is None or observation != saved["observation"]:
                    raise SessionRebuildRequired("已加载模型文件变化或身份无法证明，需要重建会话：%s" % row["path"])
                digest = saved["digest"]
                count("resident.engine.loaded_model_identity_reuse", 1)
            else:
                candidate[key] = self._hash_model_file(row, observation, observe)
                continue
            if row["expected"] and digest != row["expected"]:
                raise ValueError("模型文件与冻结SHA不一致：%s" % row["path"])
            candidate[key] = dict(row, digest=digest, observation=observation)
        self._candidate_model_files = candidate

    def _commit_model_files(self, resolved):
        candidate = self._candidate_model_files
        if not candidate:
            raise RuntimeError("模型加载缺少完整的生命周期内容校验证明")
        inventory = self._model_inventory(resolved)
        metadata = {key: {field: value for field, value in row.items()
                          if field not in ("digest", "observation")}
                    for key, row in candidate.items()}
        if inventory != metadata:
            raise SessionRebuildRequired("模型加载期间目录库存变化")
        observe = self._model_observer(resolved, self._model_observation)
        for row in candidate.values():
            observation = observe(row["path"])
            if row["observation"] is None:
                if file_hash(row["path"]) != row["digest"]:
                    raise SessionRebuildRequired("无法证明身份的模型在加载期间变化")
            elif observation != row["observation"]:
                raise SessionRebuildRequired("模型在加载期间变化，需要重建会话")
        self._loaded_model_files = candidate
        self._candidate_model_files = None

    def progress(self, stage, message, fraction=None, **data):
        if self.current_progress:
            self.current_progress(stage, message, fraction, **data)

    @timed("resident.engine.dependencies")
    def _dependencies(self, resolved):
        rows = []
        for entry in resolved["dependencies"]:
            if entry["role"] == "sovits_base":
                continue
            path = Path(entry["path"])
            files = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
            count("resident.engine.dependency_files", len(files))
            rows.append({"role": entry["role"], "path": str(path.resolve()),
                         "files": [(str(p.relative_to(path)) if path.is_dir() else p.name,
                                    self._candidate_model_files[os.path.normcase(os.path.abspath(str(p)))]["digest"]) for p in files]})
        return rows

    @timed("resident.engine.identity_keys")
    def _keys(self, resolved, request, cold_verified=None):
        self._prepare_model_files(resolved, cold_verified)
        device = resolved["resolved_device"]
        compatible = {"bundle": resolved["backend_bundle_id"], "python": str(Path(sys.executable).resolve()),
            "source_root": resolved["gsv_root"], "shared_root": resolved["shared_root"],
            "source": (resolved["local_gsv_source"]["source_fingerprint"] if self.spec.get("native_api") else
                       read_json(Path(self.spec["overlay"]) / "source_manifest.json")["source_fingerprint"]),
            "adapter": self.adapter, "version": request["gsv_version"],
            "device_id": device["device_id"], "mask": device["visible_mask"],
            "precision": device.get("effective_precision"), "dependencies": self._dependencies(resolved)}
        compatible["runtime_profile"] = resolved.get("runtime_profile", {})
        pair = {"version": request["gsv_version"], "gpt": resolved["gpt"]["sha256"],
                "sovits": resolved["sovits"]["sha256"],
                "base": next((row["sha256"] for row in resolved["dependencies"] if row["role"] == "sovits_base"), None)}
        if self.spec.get("native_api"):
            # Native weight routes also switch the model-specific speaker encoder
            # and vocoder. Text frontend changes require a fresh API session.
            compatible.pop("version")
            resources = compatible["dependencies"]
            compatible["dependencies"] = [row for row in resources if row["role"] not in ("sv", "vocoder")]
            pair["model_resources"] = [row for row in resources if row["role"] in ("sv", "vocoder")]
            pair["paths"] = [resolved["gpt"]["path"], resolved["sovits"]["path"], resolved.get("pretrained_g")]
        return object_hash(compatible), object_hash(pair), compatible

    def _patch_lang_segmenter(self, overlay, resolved):
        """把语种检测 cache_dir 指向工作区（legacy 与 CPUFast 的锚点行逐字相同）。"""
        path = Path(overlay) / "GPT_SoVITS/text/LangSegmenter/langsegmenter.py"
        code = path.read_text(encoding="utf-8")
        old = 'cache_dir=Path(__file__).parent.parent.parent / "pretrained_models" / "fast_langdetect"'
        if code.count(old) != 1:
            raise ValueError("语种分段源码适配位置改变，已阻止推理")
        shared = Path(resolved["shared_root"])
        cache = shared / "GPT_SoVITS/pretrained_models/fast_langdetect"
        if resolved.get("local_gsv_source") is not None:
            cache = self.work_dir / "language_detector"
            cache.mkdir(exist_ok=True)
            model = next(row["path"] for row in resolved["dependencies"] if row["role"] == "language_detector")
            shutil.copyfile(model, cache / "lid.176.bin")
        code = code.replace(old, "cache_dir=Path(" + repr(str(cache)) + ")")
        path.write_text(code, encoding="utf-8")

    @timed("resident.engine.initialize_runtime")
    def _initialize_runtime(self, resolved, request):
        from .inference import disable_language_model_downloads, guard_japanese_dictionary
        from .language_resources import language_environment
        from .portable_runtime import install_dll_directories
        source, shared = Path(resolved["gsv_root"]), Path(resolved["shared_root"])
        local_source = resolved.get("local_gsv_source")
        overlay = Path(self.spec["overlay"])
        if resolved.get("backend_bundle_id") == CPUFAST_BUNDLE:
            self._initialize_cpu_fast(source, shared, resolved)
            return
        os.chdir(str(self.work_dir))
        sys.path[:0] = [str(overlay / "GPT_SoVITS"), str(overlay), str(overlay / "GPT_SoVITS/eres2net")]
        os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_DATASETS_OFFLINE="1",
                          bert_path=resolved["bert_path"], PYTHONDONTWRITEBYTECODE="1")
        language_env = language_environment(source, shared, local_source=local_source)
        os.environ.update(language_env)
        install_dll_directories(source, local_source=local_source)
        import nltk
        def no_download(*args, **kwargs):
            raise RuntimeError("缺少本地语言资源，禁止推理期间下载")
        nltk.download = no_download
        if request["gsv_version"] not in V5_VERSIONS or local_source is not None:
            self._patch_lang_segmenter(overlay, resolved)
        self.guards_info["language_download_guards"] = disable_language_model_downloads(importlib.import_module("fast_langdetect.infer"), no_download)
        dictionary = language_env.get("OPEN_JTALK_DICT_DIR") if local_source is not None else os.environ["OPEN_JTALK_DICT_DIR"]
        self.guards_info["japanese_dictionary"] = guard_japanese_dictionary(importlib.import_module("pyopenjtalk"), dictionary, no_download)
        import torch
        self.torch = torch
        started = time.monotonic()
        self.progress("tts_import", "导入本地TTS与语言前端")
        self.module = importlib.import_module("TTS_infer_pack.TTS")
        self.timings["tts_import_seconds"] = time.monotonic() - started
        self.counts["tts_import"] += 1
        self.module.now_dir = str(shared)
        if request["gsv_version"] in V5_VERSIONS:
            self.module.FFMPEG_EXE = Path(resolved["ffmpeg"])
            portable = importlib.import_module("tools.portable_runtime")
            portable.FFMPEG_EXE = self.module.FFMPEG_EXE
            portable.FFPROBE_EXE = Path(resolved["ffprobe"])
            original = self.module.create_acceleration
            def monitored(*args, **kwargs):
                from .inference import is_system_inference_error
                try:
                    accelerator = original(*args, **kwargs)
                except (ImportError, OSError, RuntimeError) as exc:
                    if isinstance(exc, RuntimeError) and is_system_inference_error(exc):
                        raise
                    self.progress("acceleration", "可选加速不可用，继续同版本普通推理：%s" % exc, fallback="ordinary", reason=str(exc))
                    return None
                if (kwargs.get("use_cuda_graph") or kwargs.get("use_flash_attention")) and accelerator is None:
                    self.progress("acceleration", "可选加速检测未通过，继续普通推理", fallback="ordinary")
                return accelerator
            self.module.create_acceleration = monitored
        import sv
        sv.sv_path = str(shared / "GPT_SoVITS/pretrained_models/sv/pretrained_eres2netv2w24s4ep4.ckpt")

    def _initialize_cpu_fast(self, source, shared, resolved):
        """纯推理后端（CPUFast）：one-shot 进程从 overlay 私有副本运行。

        与 legacy／V5 的差异（Phase 0 实测 + 一期实测固化）：
        1. CPUFast 的上游前端会在**源码树内**重写派生缓存（G2PW 静态资源 pickle、
           phrase_overrides_bundle、jieba 词性缓存），缓存签名里带 `__file__`／
           `model_dir` 绝对路径或 venv 路径，换位置就重建。因此它跟 legacy 一样走
           overlay：源码树 --make_overlay--> 任务私有副本，运行期写入只落在 overlay，
           已钉死的 `tool/gsv/bundles/cpufast-03706cc/` 保持只读（210 文件 SHA 不变）。
           overlay 只是跳过了 3 件大载荷，见 overlay.CPUFAST_OVERLAY_SKIP。
        2. CWD = overlay（复刻源码树布局）：`text/chinese2.py` 的
           `model_dir="GPT_SoVITS/text/G2PWModel"` 是相对 CWD 解析的，落点即
           overlay/GPT_SoVITS/text/G2PWModel（小文件齐备，608MB 权重由锚定补丁指向
           源码包）。Phase 0 的「CWD=源码包根」是为了同一份相对解析；这里把落点换成
           可写的私有副本，语义相同但不污染已审计的源码包。
        3. `import sv` + `sv.sv_path` 必须在 TTS(config) 之前（本函数先于 _config 执行）；
        4. 设备恒 CPU、is_half 恒 False，由应用写死，不读 request 里的加速偏好。
        """
        from .inference import disable_language_model_downloads, guard_japanese_dictionary
        from .language_resources import language_environment
        from .portable_runtime import install_dll_directories
        overlay = Path(self.spec["overlay"])
        os.chdir(str(overlay))
        sys.path[:0] = [str(overlay / "GPT_SoVITS"), str(overlay), str(overlay / "GPT_SoVITS/eres2net")]
        os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_DATASETS_OFFLINE="1",
                          bert_path=resolved["bert_path"], PYTHONDONTWRITEBYTECODE="1")
        local_source = resolved.get("local_gsv_source")
        language_env = language_environment(source, shared, local_source=local_source)
        os.environ.update(language_env)
        install_dll_directories(source, local_source=local_source)
        import nltk
        def no_download(*args, **kwargs):
            raise RuntimeError("缺少本地语言资源，禁止推理期间下载")
        nltk.download = no_download
        # 与 legacy 逐字相同的锚点：CPUFast 的 LangSegmenter 也按 __file__ 拼
        # pretrained_models/fast_langdetect，overlay 里没有 125MB lid.176.bin，
        # 必须指到工作区（否则会退化成"缺失资源→下载"，被下面的守卫拦下）。
        self._patch_lang_segmenter(overlay, resolved)
        self.guards_info["language_download_guards"] = disable_language_model_downloads(importlib.import_module("fast_langdetect.infer"), no_download)
        dictionary = language_env.get("OPEN_JTALK_DICT_DIR") if local_source is not None else os.environ["OPEN_JTALK_DICT_DIR"]
        self.guards_info["japanese_dictionary"] = guard_japanese_dictionary(importlib.import_module("pyopenjtalk"), dictionary, no_download)
        import torch
        self.torch = torch
        started = time.monotonic()
        self.progress("tts_import", "导入本地CPUFast推理后端与语言前端")
        self.module = importlib.import_module("TTS_infer_pack.TTS")
        self.timings["tts_import_seconds"] = time.monotonic() - started
        self.counts["tts_import"] += 1
        # TTS.py 在 import 期把 os.getcwd() 记作 now_dir；CPUFast 只对 v3/v4/v5 使用它，
        # v2ProPlus 不使用。保持与 legacy 相同的写入：共享运行时根。
        self.module.now_dir = str(shared)
        # 包内没有 tools/portable_runtime；只钉 FFmpeg 绝对路径（应用统一 FFmpeg）。
        self.module.FFMPEG_EXE = resolved.get("ffmpeg") or str(shared / "runtime/ffmpeg.exe")
        import sv
        sv.sv_path = str(shared / "GPT_SoVITS/pretrained_models/sv/pretrained_eres2netv2w24s4ep4.ckpt")

    def _config(self, resolved, request):
        from .preflight import resolve_model
        if resolved.get("backend_bundle_id") == CPUFAST_BUNDLE:
            return self._config_cpu_fast(resolved, request)
        defaults = copy.deepcopy(self.module.TTS_Config.default_configs)
        root = Path(resolved["shared_root"])
        for values in defaults.values():
            for field in ("t2s_weights_path", "vits_weights_path", "bert_base_path", "cnhuhbert_base_path"):
                values[field] = resolve_model(root, values[field])
        version = request["gsv_version"]
        if resolved["pretrained_g"]:
            defaults[version]["vits_weights_path"] = resolved["pretrained_g"]
        self.module.TTS_Config.default_configs = defaults
        custom = {"device": resolved["device"], "is_half": resolved["is_half"], "version": version,
            "t2s_weights_path": resolved["gpt"]["path"], "vits_weights_path": resolved["sovits"]["path"],
            "bert_base_path": resolved["bert_path"], "cnhuhbert_base_path": resolved["ssl_path"]}
        config = self.module.TTS_Config({"version": "v2" if "Pro" in version else version, "custom": custom})
        config.update_version(version)
        config.configs_path = str(self.work_dir / "tts_infer.yaml")
        for field in ("t2s_weights_path", "vits_weights_path", "bert_base_path", "cnhuhbert_base_path"):
            if getattr(config, field) != custom[field]:
                raise ValueError("GSV尝试回退%s，已阻止推理" % field)
        return config

    def _config_cpu_fast(self, resolved, request):
        """CPUFast 私有配置：传 dict 不落源码包 yaml，逐字段「回退即拒绝」。

        CPUFast 的 TTS_Config 在权重路径不存在时**静默回退**到包内默认相对路径
        （Phase 0 实测），应用层必须逐字段核验；同时也核验设备/精度/版本，
        因为一期只允许 CPU 全精度 v2ProPlus 推理。
        """
        version = request["gsv_version"]
        custom = {"device": resolved["device"], "is_half": resolved["is_half"], "version": version,
                  "t2s_weights_path": resolved["gpt"]["path"],
                  "vits_weights_path": resolved["sovits"]["path"],
                  "bert_base_path": resolved["bert_path"],
                  "cnhuhbert_base_path": resolved["ssl_path"]}
        config = self.module.TTS_Config({"version": version, "custom": custom})
        # 上游把 configs_path 固定为相对路径 "GPT_SoVITS/configs/tts_infer.yaml"；
        # 必须在 TTS(config) 之前改到任务私有目录，否则 init_vits_weights 里的
        # save_configs() 会写进 tool/gsv 源码包。
        config.configs_path = str(self.work_dir / "tts_infer.yaml")
        fallbacks = [field for field in ("t2s_weights_path", "vits_weights_path",
                                         "bert_base_path", "cnhuhbert_base_path")
                     if not getattr(config, field, None)
                     or Path(getattr(config, field)).resolve() != Path(custom[field]).resolve()]
        if fallbacks:
            raise ValueError("CPUFast尝试回退%s，已阻止推理" % "、".join(fallbacks))
        if str(config.device) != "cpu" or bool(config.is_half) is not False:
            raise ValueError("CPUFast未使用冻结的CPU全精度配置，已阻止推理")
        if config.version != version:
            raise ValueError("CPUFast实际版本与冻结请求不一致，已阻止推理")
        return config

    def _record(self, label, model=None, inputs=None):
        if self.current_request is not None:
            from .training_evidence import record_device_evidence
            return record_device_evidence(label, model, inputs)

    def _remove_guards(self):
        for guard in self.guards:
            guard.remove()
        self.guards = []
        for owner, name, original in self.methods:
            setattr(owner, name, original)
        self.methods = []

    def _wrap(self, owner, name, model, label):
        original = getattr(owner, name, None)
        if not callable(original):
            return
        def measured(*args, **kwargs):
            self._record(label, model, (args, kwargs))
            return original(*args, **kwargs)
        self.methods.append((owner, name, original))
        setattr(owner, name, measured)

    def _install_guards(self):
        engine = self.engine
        for name in ("bert_model", "cnhuhbert_model", "vits_model", "t2s_model", "vocoder"):
            model = getattr(engine, name, None)
            if model is not None and hasattr(model, "register_forward_pre_hook"):
                def inputs(owner, values, kwargs, label=name):
                    self._record("inference." + label + ".input", owner, (values, kwargs))
                self.guards.append(model.register_forward_pre_hook(inputs, with_kwargs=True))
        for name, model in (("vits", getattr(engine, "vits_model", None)),
                            ("gpt", getattr(getattr(engine, "t2s_model", None), "model", None))):
            if model is not None:
                for method in ("infer", "extract_latent", "decode", "infer_panel_batch_infer", "infer_panel_naive", "infer_panel_naive_batched"):
                    self._wrap(model, method, model, "inference." + name + "." + method)
        verifier = getattr(engine, "sv_model", None)
        if verifier is not None:
            model = getattr(verifier, "embedding_model", None)
            if model is None:
                raise ValueError("说话人特征模型缺少embedding_model")
            self._wrap(verifier, "compute_embedding3", model, "inference.sv_model.waveform_input")
            self._wrap(model, "forward3", model, "inference.sv_model.feature_input")

    @timed("resident.engine.verify_loaded_models")
    def _verify_engine(self, resolved, request, verify_finite=False):
        from .training_evidence import assert_execution_device, assert_finite_tree
        assert_execution_device(self.torch)
        expected = resolved["resolved_device"]["logical_device"]
        actual = str(self.engine.configs.device)
        actual = "cuda:0" if actual == "cuda" else actual
        if self.engine.configs.version != request["gsv_version"] or actual != expected:
            raise ValueError("实际加载版本或设备与冻结请求不一致")
        if bool(self.engine.configs.is_half) != resolved["is_half"]:
            raise ValueError("实际加载精度与冻结请求不一致")
        for field, role in (("t2s_weights_path", "gpt"), ("vits_weights_path", "sovits")):
            loaded = getattr(self.engine.configs, field, "")
            if not loaded or Path(loaded).resolve() != Path(resolved[role]["path"]).resolve():
                raise ValueError("实际加载%s与冻结完整模型配对不一致" % field)
        checked_tensors = 0
        for name in ("bert_model", "cnhuhbert_model", "vits_model", "t2s_model", "vocoder"):
            model = getattr(self.engine, name, None)
            if model is not None:
                self._record("inference." + name + ".loaded", model)
                if verify_finite:
                    for index, tensor in enumerate(list(model.parameters()) + list(model.buffers())):
                        assert_finite_tree(tensor.detach(), "inference.%s.loaded[%s]" % (name, index))
                        checked_tensors += 1
        if verify_finite:
            if not checked_tensors:
                raise ValueError("实际完整模型没有可核验的参数，不能标记会话就绪")
            self.progress("model_verified", "完整模型配对与有限参数已核验", parameter_tensor_count=checked_tensors)

    @timed("resident.engine.prepare_reference_and_frontend")
    def _warm_reference(self, resolved, request):
        item = resolved["items"][0]
        engine = self.engine
        before = set(sys.modules)
        started = time.monotonic()
        key = reference_identity(item, self.pair_key, self.compatibility_key,
                                 resolved["resolved_device"], self.module.splits,
                                 audio_sha256=resolved.get("reference_audio", {}).get("sha256"),
                                 auxiliary_sha256=resolved.get("verified_auxiliary_sha256"))
        self.reference_cache_hit = key == self.reference_key
        count("resident.engine.reference_cache_hit" if self.reference_cache_hit else "resident.engine.reference_cache_miss", 1)
        self.timings.update(reference_audio_seconds=0., reference_text_seconds=0., target_frontend_seconds=0.)
        if not self.reference_cache_hit:
            engine.prompt_cache = empty_prompt_cache()
            with reference_diagnostics(self.module, engine):
                self.progress("reference_audio", "准备真实参考音频特征", reference_cache_hit=False)
                stamp = time.monotonic()
                path = item["ref_audio_path"]
                if request["gsv_version"] == "v4" and resolved.get("backend_bundle_id") == LEGACY_BUNDLE:
                    with v4_reference_wav_decoder(self.module, path):
                        engine.set_ref_audio(path)
                else:
                    engine.set_ref_audio(path)
                auxiliary = list(item.get("aux_ref_audio_paths", []))
                engine.prompt_cache["aux_ref_audio_paths"] = auxiliary
                for path in auxiliary:
                    engine.prompt_cache["refer_spec"].append(engine._get_ref_spec(path))
                self.timings["reference_audio_seconds"] = time.monotonic() - stamp
                self.counts["reference_audio"] += 1
                prompt = normalized_prompt(item, self.module.splits)
                if prompt:
                    stamp = time.monotonic()
                    self.progress("reference_text", "初始化参考文本语言前端并提取特征", prompt_lang=item["prompt_lang"])
                    phones, features, norm = engine.text_preprocessor.segment_and_extract_feature_for_text(prompt, item["prompt_lang"], request["gsv_version"])
                    engine.prompt_cache.update(prompt_text=prompt, prompt_lang=item["prompt_lang"], phones=phones,
                                               bert_features=features, norm_text=norm)
                    self.timings["reference_text_seconds"] = time.monotonic() - stamp
                    self.counts["reference_text"] += 1
            self.reference_key = key
        else:
            # Features remain; evidence and paths belong to this request's copies.
            engine.prompt_cache["ref_audio_path"] = item["ref_audio_path"]
            engine.prompt_cache["aux_ref_audio_paths"] = list(item.get("aux_ref_audio_paths", []))
        stamp = time.monotonic()
        language = item["text_lang"]
        lang = language[4:] if language.startswith("all_") else language
        names = {"zh": "chinese" if request["gsv_version"] == "v1" else "chinese2", "en": "english",
                 "ja": "japanese", "ko": "korean", "yue": "cantonese"}
        if lang in names and "text." + names[lang] not in sys.modules:
            self.progress("target_frontend", "初始化目标语种前端", text_lang=language)
            importlib.import_module("text." + names[lang])
        elif lang in ("auto", "auto_yue") and item.get("text", "").strip():
            engine.text_preprocessor.preprocess(item["text"], language, item["text_split_method"], request["gsv_version"])
        self.timings["target_frontend_seconds"] = time.monotonic() - stamp
        for name in ("text.chinese2", "text.chinese", "text.japanese", "text.english", "text.korean", "text.cantonese"):
            if name in sys.modules and name not in before:
                self.frontends.add(name)
                self.counts[name] = self.counts.get(name, 0) + 1
        self.timings["reference_prepare_seconds"] = time.monotonic() - started
        self.progress("reference_ready", "参考特征已就绪" + ("（内容缓存命中）" if self.reference_cache_hit else ""),
                      reference_cache_hit=self.reference_cache_hit, reference_cache_key=self.reference_key)

    @contextmanager
    def _external_checkpoint_loaders(self, resolved):
        if resolved["model_source"] != "external":
            yield
            return
        from .inference import InferenceInputError
        from .version_policy import SUPPORTED_VERSIONS

        gpt, sovits = (Path(resolved[role]["path"]) for role in ("gpt", "sovits"))
        version = self.current_request["gsv_version"]
        detection = self.current_request["parameters"].get("external_sovits") or {}
        base = Path(resolved["pretrained_g"]) if resolved.get("pretrained_g") else None
        adapter_keys = set()
        torch_load = self.torch.load
        sovits_load = self.module.load_sovits_new

        def read_export(source, role, *args, **options):
            options["weights_only"] = True
            try:
                if role != "GPT":
                    # Decode an upstream data class without running the class's code.
                    safe_globals = getattr(self.torch.serialization, "safe_globals", None)
                    if safe_globals is None:
                        payload = _legacy_sovits_load(self.torch.serialization, source)
                    else:
                        with safe_globals([_ExternalSoVITSConfig]):
                            payload = torch_load(source, *args, **options)
                    if isinstance(payload, dict) and "config" in payload:
                        payload["config"] = _plain_external_config(payload["config"])
                else:
                    payload = torch_load(source, *args, **options)
            except Exception as exc:
                raise InferenceInputError(f"{role} 外部权重无法按受限方式读取：{exc}") from exc
            if (not isinstance(payload, dict) or not isinstance(payload.get("config"), dict)
                    or not isinstance(payload.get("weight"), dict) or not payload["weight"]
                    or {"optimizer", "optimizer_states", "state_dict"} & payload.keys()):
                raise InferenceInputError(f"{role} 文件不是支持的推理权重导出，请选择推理权重而非训练检查点。")
            actual = payload.get("version")
            if isinstance(actual, str) and actual in SUPPORTED_VERSIONS and actual != version:
                raise InferenceInputError(f"{role} 外部权重版本为 {actual}，当前选择为 {version}。")
            if role == "SoVITS":
                rank = payload.get("lora_rank")
                if bool(rank) != (base is not None):
                    raise InferenceInputError("SoVITS 导出中的 LoRA 类型与已核实的配置不一致。")
                if base is not None:
                    declared = payload["config"].get("train", {}).get("pretrained_s2G")
                    if type(rank) is not int or rank <= 0 or declared != detection.get("training_base"):
                        raise InferenceInputError("SoVITS LoRA 导出的秩或训练底模声明与绑定不一致。")
                    adapter_keys.update(payload["weight"])
            return payload

        def read_sovits(path):
            if base is not None and Path(path).resolve() == base:
                return read_export(base, "SoVITS v4 底模", map_location="cpu")
            if Path(path) != sovits:
                raise InferenceInputError("当前 GSV 尝试加载未绑定的 SoVITS 文件：" + str(path))
            with sovits.open("rb") as stream:
                if stream.read(2) != b"PK":
                    return read_export(io.BytesIO(b"PK" + stream.read()), "SoVITS", map_location="cpu")
            return read_export(sovits, "SoVITS", map_location="cpu")

        def read_torch(source, *args, **options):
            if isinstance(source, (str, os.PathLike)):
                path = Path(source)
                if path == gpt:
                    return read_export(source, "GPT", *args, **options)
                if path == sovits:
                    return read_sovits(path)
            return torch_load(source, *args, **options)

        if base is not None:
            attach = self.module.get_peft_model

            def attach_verified(cfm, config):
                adapted = attach(cfm, config)
                required = {"cfm." + name for name, parameter in adapted.named_parameters() if parameter.requires_grad}
                if not required or not required.issubset(adapter_keys):
                    raise InferenceInputError("SoVITS LoRA 导出缺少当前底模所需的适配参数。")
                return adapted

            self.module.get_peft_model = attach_verified
        self.torch.load = read_torch
        self.module.load_sovits_new = read_sovits
        try:
            yield
        finally:
            if base is not None:
                self.module.get_peft_model = attach
            self.module.load_sovits_new = sovits_load
            self.torch.load = torch_load

    def _construct(self, resolved, request):
        return self.module.TTS(self._config(resolved, request))

    def _switch_pair(self, resolved, request):
        self._config(resolved, request)
        self.engine.init_t2s_weights(resolved["gpt"]["path"])
        self.engine.init_vits_weights(resolved["sovits"]["path"])

    @timed("resident.engine.acquire")
    def acquire(self, resolved, request, progress, *, prepare_reference=True, cold_verified=None):
        if not self.healthy:
            raise RuntimeError("推理会话已失效；必须重新构建模型")
        if resolved.get("local_gsv_source") is None and adapter_fingerprint() != self.adapter:
            raise SessionRebuildRequired("应用适配代码已变化，需要重新建立推理会话")
        self.current_progress, self.current_request = progress, request
        from . import training_evidence
        training_evidence._device_labels.clear()
        started = time.monotonic()
        compatible, pair, identity = (self._keys(resolved, request) if cold_verified is None else
                                      self._keys(resolved, request, cold_verified))
        self.timings = {"identity_validation_seconds": time.monotonic() - started, "model_load_seconds": 0., "tts_import_seconds": 0.}
        self.model_reused = self.engine is not None and pair == self.pair_key
        if self.engine is not None and compatible != self.compatibility_key:
            raise SessionRebuildRequired("版本、运行时、设备、精度或通用组件变化，需要重建推理会话")
        try:
            if self.module is None:
                self._initialize_runtime(resolved, request)
            pair_changed = not self.model_reused
            if pair_changed:
                from process_ckpt import get_sovits_version_from_path_fast
                try:
                    unused, version, lora = get_sovits_version_from_path_fast(resolved["sovits"]["path"])
                except (OSError, KeyError) as exc:
                    if resolved["model_source"] == "external":
                        from .inference import InferenceInputError
                        raise InferenceInputError("SoVITS 外部权重格式无法识别。") from exc
                    raise
                if resolved["model_source"] == "external":
                    from .inference import InferenceInputError
                    if version != request["gsv_version"]:
                        raise InferenceInputError(f"SoVITS 外部权重版本为 {version}，当前选择为 {request['gsv_version']}。")
                    if bool(lora) != bool(resolved.get("pretrained_g")):
                        raise InferenceInputError("外部权重的 LoRA 类型与已核实底模不匹配，请重新配置。")
                if version != request["gsv_version"] or (resolved["model_source"] == "pretrained" and lora):
                    raise ValueError("SoVITS实际版本／权重类型与请求不一致")
            if self.engine is None:
                self.progress("model_loading", "加载已验证的GPT、SoVITS与通用模型", **self.guards_info)
                stamp = time.monotonic()
                with self._external_checkpoint_loaders(resolved), span("resident.engine.construct_tts"):
                    self.engine = self._construct(resolved, request)
                self.timings["model_load_seconds"] = time.monotonic() - stamp
                self.engine_generation += 1
                self.model_generation += 1
                for name in ("tts_construct", "gpt_load", "sovits_load", "bert_load", "hubert_load"):
                    self.counts[name] += 1
                if getattr(self.engine, "vocoder", None) is not None:
                    self.counts["vocoder_load"] += 1
                self.compatibility_key, self.pair_key = compatible, pair
                self.identity = identity
                self._install_guards()
            elif pair != self.pair_key:
                self.progress("model_switch", "切换完整兼容模型组合；切换期间不执行推理")
                stamp = time.monotonic()
                self._remove_guards()
                # Both official methods may mutate configs and weights before
                # returning. Any exception poisons this object and its host.
                with self._external_checkpoint_loaders(resolved), span("resident.engine.switch_model_pair"):
                    self._switch_pair(resolved, request)
                self.engine.prompt_cache = empty_prompt_cache()
                self.reference_key = None
                self.pair_key = pair
                self.model_generation += 1
                self.counts["gpt_load"] += 1
                self.counts["sovits_load"] += 1
                self.timings["model_load_seconds"] = time.monotonic() - stamp
                self._install_guards()
            self._verify_engine(resolved, request, verify_finite=pair_changed)
            self._commit_model_files(resolved)
            if not prepare_reference:
                self.reference_cache_hit = False
                self.timings.update(reference_audio_seconds=0., reference_text_seconds=0.,
                                    target_frontend_seconds=0., reference_prepare_seconds=0.)
            elif resolved.get("backend_bundle_id") == CPUFAST_BUNDLE:
                # CPUFast 一期是 one-shot 进程：不存在跨请求参考缓存可复用，
                # 参考音频/文本由 TTS.run() 首次调用自行提取（不经 engine 内部
                # prompt_cache 预装，避免依赖上游私有缓存语义）。进度语义保持一致。
                self.reference_cache_hit = False
                self.timings.update(reference_audio_seconds=0., reference_text_seconds=0.,
                                    target_frontend_seconds=0., reference_prepare_seconds=0.)
                self.progress("reference_ready", "参考音频与文本将在首次合成时装入（CPUFast单次进程）",
                              reference_cache_hit=False)
            else:
                self._warm_reference(resolved, request)
            self.timings["engine_acquire_seconds"] = time.monotonic() - started
            return self.engine
        except BaseException:
            self.healthy = False
            raise

    def info(self):
        memory = {"scope": "current Python process Torch allocator"}
        if self.torch is not None and self.torch.cuda.is_available():
            memory.update(allocated_bytes=self.torch.cuda.memory_allocated(0), reserved_bytes=self.torch.cuda.memory_reserved(0),
                          max_allocated_bytes=self.torch.cuda.max_memory_allocated(0), max_reserved_bytes=self.torch.cuda.max_memory_reserved(0))
        return {"pid": os.getpid(), "inference_pid": os.getpid(), "engine_id": str(id(self.engine)) if self.engine else None,
                "engine_generation": self.engine_generation, "model_generation": self.model_generation,
                "reference_cache_hit": self.reference_cache_hit, "reference_cache_key": self.reference_key,
                "model_reused": self.model_reused,
                "model_pair_key": self.pair_key, "initialization_counts": copy.deepcopy(self.counts),
                "timings": copy.deepcopy(self.timings), "memory": memory,
                "healthy": self.healthy, "adapter_version": RESIDENT_ADAPTER_VERSION,
                "session_identity": getattr(self, "identity", {}), "hook_count": len(self.guards) + len(self.methods)}

    def end_request(self):
        self.current_request = self.current_progress = None
        from . import training_evidence
        training_evidence._device_labels.clear()
