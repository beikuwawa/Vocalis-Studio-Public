# -*- coding: utf-8 -*-
"""Mini-BS-RoFormer（ONNX）人声分离一次性 worker。

协议（stdout 最后一行单行 JSON，与 torch 版 clip_separation_worker 一致）：
    成功：{"ok": true, "vocals": "…", "infer_seconds": …}
    失败：{"ok": false, "error": "…"}
批量模式：--manifest batch.json，一次加载模型、逐项处理。
依赖：标准库 + onnxruntime + soundfile + numpy + scipy（无 torch；不得 import
应用的 Qt / IPC 模块）。

用法：
    <separation_python> -m voicepack_backend.clip_separation_onnx_worker \
        --input clip.wav --output-dir out --model freq_weights.onnx
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

# B4：第三方依赖在顶层 import 可能失败（用户自备环境缺包）——不能让 worker
# 直接炸 ImportError 没有结构化回报。先记录失败，main() 第一件事输出
# {"ok": false, "error": "import failed: <module>: <msg>"} 再退出。
try:
    import numpy as np
    import soundfile as sf
    try:  # scipy.fft 支持多线程 FFT（workers=-1）；缺失时回落单线程 numpy.fft。
        from scipy import fft as _fft
    except ImportError:  # pragma: no cover - 分离环境按文档装 scipy
        _fft = np.fft
        _FFT_WORKERS = {}
    else:
        _FFT_WORKERS = {"workers": -1}
    _IMPORT_ERROR = None
except ImportError as exc:
    _IMPORT_ERROR = exc

SR = 44100
CHUNK = SR * 8
HOP = 512
FRAMES = CHUNK // HOP + 1
MODEL_FFT = 4096
MASK_FFT = 2048
MODEL_BINS = MODEL_FFT // 2 + 1
MASK_BINS = MASK_FFT // 2 + 1
STEMS = ("bass", "drums", "other", "vocals")
VOCALS_INDEX = STEMS.index("vocals")

_WINDOW_CACHE: dict = {}


def _hann(size: int):
    """周期 hann 窗（与 torch.hann_window 默认一致）。"""
    window = _WINDOW_CACHE.get(size)
    if window is None:
        n = np.arange(size, dtype=np.float64)
        window = (0.5 - 0.5 * np.cos(2.0 * np.pi * n / size)).astype(np.float32)
        _WINDOW_CACHE[size] = window
    return window


def _stft(signal, size: int):
    """信号 (ch, n) → 复谱 (ch, bins, frames)；center=True、reflect pad。"""
    window = _hann(size)
    half = size // 2
    padded = np.pad(signal, ((0, 0), (half, half)), mode="reflect")
    count = 1 + (padded.shape[1] - size) // HOP
    idx = np.arange(size)[None, :] + HOP * np.arange(count)[:, None]
    frames = padded[:, idx] * window
    spec = _fft.rfft(frames, axis=-1, **_FFT_WORKERS)
    return spec.transpose(0, 2, 1).copy()


def _istft(spec, size: int, length: int):
    """复谱 (m, bins, frames) → 时域 (m, length)；torch.istft 同语义。"""
    window = _hann(size)
    half = size // 2
    frames = _fft.irfft(spec, n=size, axis=1, **_FFT_WORKERS) * window[None, :, None]
    total = length + size
    out = np.zeros((spec.shape[0], total), dtype=np.float64)
    weight = np.zeros(total, dtype=np.float64)
    for t in range(frames.shape[2]):
        start = t * HOP
        out[:, start:start + size] += frames[:, :, t]
        weight[start:start + size] += window.astype(np.float64) ** 2
    out /= np.maximum(weight, 1e-11)
    return out[:, half:half + length].astype(np.float32)


def separate_chunk(session, chunk):
    """一个 8 秒块 → (4, 2, CHUNK) 四轨双声道时域。"""
    spectrum = _stft(chunk, MODEL_FFT)      # (2, MODEL_BINS, FRAMES) complex
    frames_count = spectrum.shape[2]
    # ONNX 输入布局（官方示例同款）：每帧按 bins × ch × (re/im) 展平实数。
    two = np.stack([spectrum.real, spectrum.imag], axis=-1)   # (2, bins, frames, 2)
    vector = np.transpose(two, (2, 1, 0, 3))                  # (frames, bins, ch, 2)
    model_input = vector.reshape(1, frames_count,
                                 MODEL_BINS * 4).astype(np.float32)
    mask = session.run(["mask"], {"stft": model_input})[0]
    mask = mask.reshape(len(STEMS), frames_count, MASK_BINS, 2, 2)
    # (stems, frames, bins, pair, re/im) → 复数 (stems, frames, bins, pair=ch)
    mask = mask[..., 0] + 1j * mask[..., 1]
    mask = np.transpose(mask, (0, 3, 2, 1))   # (4, ch, bins, frames)
    base = _stft(chunk, MASK_FFT)             # (2, bins, frames)
    masked = base[None] * mask[:, None]
    flat = masked.reshape(len(STEMS) * 2, MASK_BINS, frames_count)
    return _istft(flat, MASK_FFT, chunk.shape[1]).reshape(len(STEMS), 2, -1)


def separate_track(session, audio):
    """整段音频：8 秒块、半块步进、交叉淡化拼接 → (4, 2, n)。"""
    length = audio.shape[1]
    step, fade = CHUNK // 2, CHUNK // 10
    window = np.ones(CHUNK, dtype=np.float32)
    window[:fade] = np.linspace(0.0, 1.0, fade, dtype=np.float32)
    window[-fade:] = np.linspace(1.0, 0.0, fade, dtype=np.float32)
    weights = np.zeros(length, dtype=np.float64)
    stems = np.zeros((len(STEMS), 2, length), dtype=np.float32)
    for start in range(0, length, step):
        end = min(length, start + CHUNK)
        padded = np.zeros((2, CHUNK), dtype=np.float32)
        padded[:, : end - start] = audio[:, start:end]
        output = separate_chunk(session, padded) * window
        weights[start:end] += window[: end - start]
        stems[:, :, start:end] += output[:, :, : end - start]
        if end == length:
            break
    return stems / np.maximum(weights, 1e-8)


def _load_audio(path: Path):
    """读 WAV → 44100 双声道 float32；单声道复制成双声道。"""
    samples, rate = sf.read(str(path), always_2d=True, dtype="float32")
    if samples.shape[1] == 1:
        samples = np.concatenate([samples, samples], axis=1)
    else:
        samples = samples[:, :2]
    if rate != SR:
        from scipy.signal import resample_poly
        samples = resample_poly(samples, SR, rate, axis=0)
    return np.ascontiguousarray(samples.T)


def _write_vocals(path: Path, vocals):
    vocals = np.clip(vocals[VOCALS_INDEX].T, -1.0, 1.0).astype(np.float32)
    sf.write(str(path), vocals, SR, subtype="PCM_16")


def _fail(message: str) -> int:
    print(json.dumps({"ok": False, "error": message}, ensure_ascii=False),
          flush=True)
    return 0


def _session(model: str):
    import onnxruntime as ort
    return ort.InferenceSession(str(model), providers=["CPUExecutionProvider"])


def _separate_one(session, source: Path, target: Path) -> float:
    """单段分离并把 vocals 写到 target（PCM16）；返回推理秒数。"""
    started = time.time()
    audio = _load_audio(source)
    stems = separate_track(session, audio)
    _write_vocals(target, stems)
    return round(time.time() - started, 1)


def _run_manifest(session, manifest_path: Path) -> int:
    """批量模式：一次加载、逐项处理、逐项 JSON 行、末行批总结果。"""
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    items = data.get("items") or []
    for item in items:
        index = item.get("index")
        try:
            infer_seconds = _separate_one(session, Path(item["input"]),
                                          Path(item["output"]))
            print(json.dumps({"index": index, "ok": True,
                              "vocals": str(Path(item["output"]).resolve()),
                              "infer_seconds": infer_seconds},
                             ensure_ascii=False), flush=True)
        except Exception as exc:  # noqa: BLE001 - 单项失败不影响其它项
            print(json.dumps({"index": index, "ok": False,
                              "error": "%s: %s" % (type(exc).__name__, exc)},
                             ensure_ascii=False), flush=True)
    print(json.dumps({"ok": True, "batch": True, "done": len(items)},
                     ensure_ascii=False), flush=True)
    return 0


def main(argv=None) -> int:
    if _IMPORT_ERROR is not None:
        return _fail("import failed: %s" % _IMPORT_ERROR)
    parser = argparse.ArgumentParser()
    parser.add_argument("--input")
    parser.add_argument("--output-dir")
    parser.add_argument("--model", required=True)
    parser.add_argument("--manifest")
    args = parser.parse_args(argv)
    if not Path(args.model).is_file():
        return _fail("model missing: %s" % args.model)
    try:
        session = _session(args.model)
    except Exception as exc:  # noqa: BLE001 - 环境缺依赖要原样回报
        return _fail("onnxruntime session failed: %s" % exc)
    if args.manifest:
        return _run_manifest(session, Path(args.manifest).resolve())
    if not args.input:
        return _fail("input missing")
    source = Path(args.input).resolve()
    output = Path(args.output_dir).resolve() if args.output_dir else source.parent
    if not source.is_file():
        return _fail("input missing: %s" % source)
    output.mkdir(parents=True, exist_ok=True)
    target = output / "vocals.wav"
    try:
        infer_seconds = _separate_one(session, source, target)
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc(file=sys.stderr)
        return _fail("%s: %s" % (type(exc).__name__, exc))
    print(json.dumps({"ok": True, "vocals": str(target.resolve()),
                      "infer_seconds": infer_seconds},
                     ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


