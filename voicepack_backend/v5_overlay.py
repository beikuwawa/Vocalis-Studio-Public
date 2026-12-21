"""Guarded adaptations for official a3035089 only; originals stay unchanged."""

from .overlay import _replace_exact, patched_source, _device_source
from .runtime_diagnostics import timed


@timed("overlay.v5_transform")
def patched_source_v5(relative, source, bundle, *, task_kind=None):
    # Official V5 uses the existing V3 CFM/LoRA trainer with a V5 architecture
    # selected by hps.model.version. Keep the source's loaders/optimizers intact.
    if relative in ("GPT_SoVITS/s2_train_v3_lora.py", "GPT_SoVITS/s1_train.py",
                    "GPT_SoVITS/AR/models/t2s_lightning_module.py",
                    "GPT_SoVITS/text/chinese2.py"):
        return patched_source(relative, source, bundle.shared_root, strict_training=True,
                              local_source=bundle.local_source, task_kind=task_kind)
    source = _device_source(relative, source, strict=True)
    if relative == "GPT_SoVITS/text/g2pw/onnx_api.py":
        return _replace_exact(source,
            "        self.model_dir = download_and_decompress(model_dir)",
            '        self.model_dir = model_dir\n'
            '        if not os.path.isdir(model_dir):\n'
            '            raise FileNotFoundError("G2PW model must be installed locally: " + model_dir)', relative)
    if relative == "tools/portable_runtime.py":
        source = _replace_exact(source, 'RUNTIME_DIR = PROJECT_ROOT / "runtime"',
            'RUNTIME_DIR = Path(sys.executable).resolve().parent', relative)
        source = _replace_exact(source, 'FFMPEG_EXE = RUNTIME_DIR / "ffmpeg.exe"',
            'FFMPEG_EXE = Path(os.environ.get("VOICEWT_FFMPEG", str(RUNTIME_DIR / "ffmpeg.exe")))', relative)
        source = _replace_exact(source, 'FFPROBE_EXE = RUNTIME_DIR / "ffprobe.exe"',
            'FFPROBE_EXE = FFMPEG_EXE.parent / "ffprobe.exe"', relative)
    if relative == "tools/my_utils.py":
        # The two utility functions need no Gradio service or Gradio package.
        # Preserve warning diagnostics using Python's captured stderr channel.
        source = _replace_exact(source, "import gradio as gr",
            'import warnings\n'
            'class _VoicewtDiagnostics:\n'
            '    @staticmethod\n'
            '    def Warning(message):\n'
            '        warnings.warn(str(message), RuntimeWarning)\n'
            'gr = _VoicewtDiagnostics()', relative)
        source = _replace_exact(source, 'cmd=["ffmpeg", "-nostdin"]',
            'cmd=[os.environ["VOICEWT_FFMPEG"], "-nostdin"]', relative, minimum=2)
    if relative == "GPT_SoVITS/text/LangSegmenter/langsegmenter.py" and bundle.local_source is None:
        local = bundle.shared_root / "GPT_SoVITS/pretrained_models/fast_langdetect"
        source = _replace_exact(source,
            'Path(__file__).parent.parent.parent / "pretrained_models" / "fast_langdetect"',
            'Path(' + repr(str(local)) + ')', relative)
        source = _replace_exact(source, "import fast_langdetect",
            'import fast_langdetect\n'
            'def _voicewt_no_model_download(*args, **kwargs):\n'
            '    raise RuntimeError("Missing local language detector; automatic downloads are disabled")\n'
            'fast_langdetect.infer._download_model = _voicewt_no_model_download', relative)
    return source
