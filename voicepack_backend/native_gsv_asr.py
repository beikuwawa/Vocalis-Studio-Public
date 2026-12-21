"""Invoke the selected GSV release's ASR entry with the ASR session's frozen model."""
import contextlib
import importlib
import io
import sys
import tempfile
from pathlib import Path
from .native_gsv_io import protect_gsv_root


@contextlib.contextmanager
def _session_binding(namespace, key, value):
    absent = object()
    previous = namespace.get(key, absent)
    namespace[key] = value
    try:
        yield
    finally:
        if previous is absent:
            namespace.pop(key, None)
        else:
            namespace[key] = previous


def load_entry(resolved):
    profile = resolved["local_gsv_source"]
    root = Path(profile["root"]).resolve()
    if Path(sys.executable).resolve() != Path(profile["python"]).resolve():
        raise RuntimeError("原生 ASR 启动解释器与所选 GSV 不一致：" + sys.executable)
    protect_gsv_root(root)
    sys.dont_write_bytecode = True
    if str(root) not in sys.path:
        sys.path.append(str(root))
    name = {"faster_whisper": "fasterwhisper_asr", "funasr": "funasr_asr"}[resolved["engine"]]
    path = root / "tools/asr" / (name + ".py")
    try:
        entry = importlib.import_module("tools.asr." + name)
    except Exception as exc:
        raise RuntimeError(f"原生 ASR 运行环境加载失败：{sys.executable}；{path}；{type(exc).__name__}: {exc}") from exc
    if Path(entry.__file__).resolve() != path.resolve() or not callable(getattr(entry, "execute_asr", None)):
        raise ValueError("不能从所选 GSV 使用原生 execute_asr：" + str(path))
    return entry


def transcribe(model, audio, resolved, worker):
    import soundfile

    entry = load_entry(resolved)
    path = Path(resolved["model_path"]).resolve()
    language = resolved["language"]
    scratch = Path(worker.task_dir) / "scratch"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as tmp, contextlib.ExitStack() as bindings:
        folder, output = Path(tmp) / "input", Path(tmp) / "out"
        folder.mkdir()
        sample = folder / "clip.wav"
        soundfile.write(str(sample), audio, 16000, subtype="FLOAT")
        args = [str(folder), str(output), str(path), language]
        if resolved["engine"] == "faster_whisper":
            # The upstream entry constructs WhisperModel on every call. Bind that
            # constructor to the exact, already verified model in this private process.
            def bound_whisper(requested, **kwargs):
                if Path(requested).resolve() != path or kwargs.get("compute_type") != resolved["compute_type"]:
                    raise ValueError(f"GSV 入口请求了未选择的 Whisper 权重或精度：{requested}，{kwargs}")
                return model

            bindings.enter_context(_session_binding(vars(entry), "WhisperModel", bound_whisper))
            if language in ("auto", "zh", "yue"):
                # Both native entries retain Whisper's segments when only_asr
                # returns no override. Do not run a second, unselected ASR model.
                if hasattr(entry, "only_asr"):
                    owner = entry
                else:
                    owner = importlib.import_module("tools.asr.funasr_asr")
                bindings.enter_context(_session_binding(vars(owner), "only_asr", lambda *a, **kw: ""))
            args.append(resolved["compute_type"])
        else:
            # This release calls snapshot_download before it checks funasr_models.
            # Hand its native execute_asr the verified session without running a downloader.
            def bound_funasr(requested):
                if requested != language:
                    raise ValueError(f"GSV 入口请求了未选择的 FunASR 语种：{requested}")
                return model

            bindings.enter_context(_session_binding(vars(entry), "create_model", bound_funasr))
        # Upstream catches per-file exceptions and prints them. A missing row
        # must retain that diagnostic even if execute_asr returned normally.
        stdout = io.StringIO()
        worker.check_cancel()
        with contextlib.redirect_stdout(stdout):
            result = entry.execute_asr(*args)
        worker.check_cancel()
        output_list = output / "input.list"
        rows = output_list.read_text(encoding="utf-8-sig").splitlines() if output_list.is_file() else []
        fields = rows[0].split("|", 3) if len(rows) == 1 else []
        if (not result or not fields or len(fields) != 4 or Path(fields[0]).resolve() != sample
                or not fields[3].strip() or Path(result).resolve() != output_list):
            raise RuntimeError(f"原生 ASR 未返回本条音频的有效文本：{entry.__file__}\n{stdout.getvalue()[-2400:]}")
        return fields[3], fields[2].lower()
