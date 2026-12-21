"""测试用分离 worker：复刻 clip_separation_worker 的命令行与 JSON 协议。

FAKE_SEPARATION_MODE:
    default  输出与输入等长、非静音的 16bit WAV
    silent   全零（触发静音校验）
    short    输出半长（触发时长校验）
    hang     长时间 sleep（取消/进程树测试）
    fail     返回 {"ok": false}
    hang_after_first  首项成功后阻塞，供取消保留已完成段测试
"""
import argparse
import json
import os
import time
import wave
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input")
    parser.add_argument("--output-dir")
    parser.add_argument("--model")
    parser.add_argument("--config")
    parser.add_argument("--manifest")
    args = parser.parse_args()
    mode = os.environ.get("FAKE_SEPARATION_MODE", "default")
    if args.manifest:
        return _run_manifest(Path(args.manifest), mode)
    source = Path(args.input)
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    if mode == "hang":
        time.sleep(300)
        print(json.dumps({"ok": False, "error": "hang finished"}), flush=True)
        return 0
    if mode == "fail":
        print(json.dumps({"ok": False, "error": "fake failure"}), flush=True)
        return 0
    vocals = _emit_vocals(source, out, mode)
    instrumental = out / (source.stem + "_instrumental.wav")
    print(json.dumps({"ok": True, "vocals": str(vocals.resolve()),
                      "instrumental": str(instrumental.resolve()),
                      "load_seconds": 0.0, "infer_seconds": 0.1}), flush=True)
    return 0


def _emit_vocals(source: Path, out: Path, mode: str) -> Path:
    with wave.open(str(source), "rb") as handle:
        params = handle.getparams()
        frames = handle.readframes(handle.getnframes())
    if mode == "short":
        frames = frames[: len(frames) // 2]
        frame_size = max(1, params.nchannels * params.sampwidth)
        params = params._replace(nframes=len(frames) // frame_size)
    if mode == "silent":
        frames = b"\x00" * len(frames)
    vocals = out / (source.stem + "_vocals.wav")
    with wave.open(str(vocals), "wb") as handle:
        handle.setparams(params)
        handle.writeframes(frames)
    instrumental = out / (source.stem + "_instrumental.wav")
    with wave.open(str(instrumental), "wb") as handle:
        handle.setparams(params)
        handle.writeframes(b"\x00" * len(frames))
    return vocals


def _run_manifest(manifest_path: Path, mode: str) -> int:
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    items = data.get("items") or []
    for item in items:
        index = item.get("index")
        delay = float(os.environ.get("FAKE_SEPARATION_ITEM_DELAY", "0") or 0)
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
                              "error": "fake failure"}), flush=True)
            continue
        if mode == "fail_second" and index == 1:
            print(json.dumps({"index": index, "ok": False,
                              "error": "fake second-item failure"}), flush=True)
            continue
        vocals = _emit_vocals(source, out, mode)
        target = Path(item["output"])
        if vocals.resolve() != target.resolve():
            vocals.replace(target)
        for leftover in out.glob("*_instrumental.wav"):
            leftover.unlink(missing_ok=True)
        print(json.dumps({"index": index, "ok": True,
                          "vocals": str(target.resolve()),
                          "infer_seconds": 0.1}), flush=True)
        if mode == "hang_after_first":
            time.sleep(300)
            return 0
        if mode == "dup":
            # M1：每项输出两次——消费端必须按索引去重，成功项不被二次改判。
            print(json.dumps({"index": index, "ok": True,
                              "vocals": str(target.resolve()),
                              "infer_seconds": 0.1}), flush=True)
        if mode == "wild_index":
            # M2：本项照常输出 + 一条越界索引行——消费端必须记失败行不静默丢。
            print(json.dumps({"index": 99, "ok": True,
                              "vocals": str(target.resolve()),
                              "infer_seconds": 0.1}), flush=True)
    print(json.dumps({"ok": True, "batch": True, "done": len(items)}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())