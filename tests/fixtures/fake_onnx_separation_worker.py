# -*- coding: utf-8 -*-
"""测试用 ONNX 分离 worker：复刻 clip_separation_onnx_worker 的命令行与 JSON 协议。

FAKE_ONNX_SEPARATION_MODE:
    default  输出与输入等长、非静音的 16bit WAV
    silent   全零（触发静音校验）
    short    输出半长（触发时长校验）
    hang     长时间 sleep（取消/进程树测试）
    fail     返回 {"ok": false}
"""
import argparse
import json
import math
import os
import time
import wave
from array import array
from pathlib import Path


def _vocals(source: Path, out_dir: Path, mode: str) -> Path:
    with wave.open(str(source), "rb") as handle:
        params = handle.getparams()
        frames = handle.readframes(handle.getnframes())
    rate = params.framerate
    count = len(frames) // 2 // params.nchannels
    if mode == "silent":
        tone = array("h", bytes(count * 2))
    elif mode == "short":
        tone = array("h", (int(6000 * math.sin(2 * math.pi * 440 * i / rate))
                           for i in range(count // 2)))
    else:
        tone = array("h", (int(6000 * math.sin(2 * math.pi * 440 * i / rate))
                           for i in range(count)))
    target = out_dir / "vocals.wav"
    with wave.open(str(target), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(tone.tobytes())
    return target


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input")
    parser.add_argument("--output-dir")
    parser.add_argument("--model")
    parser.add_argument("--manifest")
    args = parser.parse_args()
    mode = os.environ.get("FAKE_ONNX_SEPARATION_MODE", "default")
    if args.manifest:
        return _run_manifest(Path(args.manifest), mode)
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    if mode == "hang":
        time.sleep(300)
        print(json.dumps({"ok": False, "error": "hang finished"}), flush=True)
        return 0
    if mode == "fail":
        print(json.dumps({"ok": False, "error": "fake onnx failure"}), flush=True)
        return 0
    source = Path(args.input)
    vocals = _vocals(source, out, mode)
    print(json.dumps({"ok": True, "vocals": str(vocals.resolve()),
                      "infer_seconds": 0.1}, ensure_ascii=False), flush=True)
    return 0


def _run_manifest(manifest_path: Path, mode: str) -> int:
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    items = data.get("items") or []
    for item in items:
        index = item.get("index")
        delay = float(os.environ.get("FAKE_ONNX_SEPARATION_ITEM_DELAY", "0") or 0)
        if delay > 0:
            time.sleep(delay)
        source = Path(item["input"])
        out = Path(item["output"]).parent
        out.mkdir(parents=True, exist_ok=True)
        if mode == "hang":
            time.sleep(300)
            print(json.dumps({"index": index, "ok": False, "error": "hang"}),
                  flush=True)
            return 0
        if mode == "fail":
            print(json.dumps({"index": index, "ok": False,
                              "error": "fake onnx failure"}), flush=True)
            continue
        _vocals(source, out, mode)
        target = Path(item["output"])
        written = out / "vocals.wav"
        if written.resolve() != target.resolve():
            written.replace(target)
        print(json.dumps({"index": index, "ok": True,
                          "vocals": str(target.resolve()),
                          "infer_seconds": 0.1}), flush=True)
    print(json.dumps({"ok": True, "batch": True, "done": len(items)}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


