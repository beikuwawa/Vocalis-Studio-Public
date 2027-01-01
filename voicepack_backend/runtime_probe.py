"""Optional read-only base-model load diagnostic (does not train or export)."""

import argparse
import gc
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# 权重/检查点为部署钉值的官方底模或本项目训练产出，不是不可信输入；需完整还原
# config 与项目模块可重建的 weight 结构，weights_only 模式装不下。反序列化扫描项
# 按此信任边界接受（切换实验需在部署了组件的机器上做，见 2026-10-15 安全审计）。
_CHECKPOINT_LOAD = {"map_location": "cpu", "weights_only": False}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--gsv-root", required=True)
    parser.add_argument("--overlay")
    parser.add_argument("--asr-capabilities", action="store_true")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    # This diagnostic also runs as a direct script in the actual GSV Python.
    # Configure only that process, before importing model/runtime libraries.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from voicepack_backend.application_paths import get_app_paths
    os.environ.update(get_app_paths().child_environment())
    root = Path(args.gsv_root)
    cache = Path(args.output).resolve().parent / ".probe_cache/runtime_cache"
    os.environ.update(NUMBA_CACHE_DIR=str(cache / "numba"), MPLCONFIGDIR=str(cache / "matplotlib"),
                      TORCH_EXTENSIONS_DIR=str(cache / "torch_extensions"), HF_HOME=str(cache / "huggingface"),
                      HF_HUB_CACHE=str(cache / "huggingface/hub"),
                      HUGGINGFACE_HUB_CACHE=str(cache / "huggingface/hub"),
                      TRANSFORMERS_CACHE=str(cache / "huggingface/transformers"),
                      TORCH_HOME=str(cache / "torch"), HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                      HF_DATASETS_OFFLINE="1")
    if args.asr_capabilities:
        from voicepack_backend.asr import asr_capabilities
        report = asr_capabilities(root)
        report.pop("_dll_handles", None)
        report.update(gsv_root=str(root), verified_at=datetime.now(timezone.utc).isoformat(),
                      python_version=sys.version)
        Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return
    if not args.overlay:
        parser.error("base-model diagnostics require --overlay")
    from voicepack_backend.native_gsv_io import initialize_gsv_i18n, protect_gsv_root
    overlay = Path(args.overlay).resolve()
    protect_gsv_root(root)
    initialize_gsv_i18n(overlay)
    sys.path[:0] = [str(overlay / "GPT_SoVITS"), str(overlay)]
    import torch
    torch.set_num_threads(2)
    started = time.monotonic()
    report = {"training_executed": False, "weights_exported": False, "device": "cpu",
              "python_version": sys.version, "torch_version": torch.__version__,
              "gsv_root": str(root), "verified_at": datetime.now(timezone.utc).isoformat(),
              "v4_base_path": str(root / "GPT_SoVITS/pretrained_models/gsv-v4-pretrained/s2Gv4.pth"),
              "gpt_base_path": str(root / "GPT_SoVITS/pretrained_models/s1v3.ckpt"),
              "v4_base_loaded": False, "gpt_base_loaded": False}
    try:
        from process_ckpt import load_sovits_new
        from module.models import SynthesizerTrnV3
        from utils import HParams
        from peft import LoraConfig, get_peft_model
        print("Loading actual v4 base on CPU", flush=True)
        saved = load_sovits_new(str(root / "GPT_SoVITS/pretrained_models/gsv-v4-pretrained/s2Gv4.pth"))
        hps = HParams(**saved["config"])
        hps.model.version = "v4"
        model = SynthesizerTrnV3(hps.data.filter_length // 2 + 1,
                                hps.train.segment_size // hps.data.hop_length,
                                n_speakers=hps.data.n_speakers, **hps.model)
        result = model.load_state_dict(saved["weight"], strict=False)
        if result.missing_keys or result.unexpected_keys:
            raise ValueError("v4 base key mismatch: %s" % result)
        model.cfm = get_peft_model(model.cfm, LoraConfig(target_modules=["to_k", "to_q", "to_v", "to_out.0"],
                                                       r=32, lora_alpha=32, init_lora_weights=True))
        report.update(v4_base_loaded=True, lora_rank=32, v4_base_key_count=len(saved["weight"]),
                      v4_missing_keys=list(result.missing_keys), v4_unexpected_keys=list(result.unexpected_keys))
        print("Actual v4 base loaded and LoRA32 attached", flush=True)
        del model, saved
        gc.collect()
        from AR.models.t2s_lightning_module import Text2SemanticLightningModule
        print("Loading actual GPT base on CPU", flush=True)
        saved = torch.load(str(root / "GPT_SoVITS/pretrained_models/s1v3.ckpt"),
                           **_CHECKPOINT_LOAD)
        model = Text2SemanticLightningModule(saved["config"], Path.cwd(), is_train=False)
        model.load_state_dict(saved["weight"], strict=True)
        report.update(gpt_base_loaded=True, gpt_strict_load=True, gpt_base_key_count=len(saved["weight"]))
        print("Actual GPT base strictly loaded", flush=True)
    except BaseException as exc:
        report["error"] = str(exc)
        raise
    finally:
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
