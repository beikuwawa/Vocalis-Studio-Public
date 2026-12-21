"""Mel-Band RoFormer 人声分离的一次性子进程 worker（在用户给定的分离环境里运行）。

与 `clip_separation_worker.py`（BS 家族）同一套协议，便于 `clip_separation.py` 的
调用方复用同一套取消/校验/清理逻辑：

    成功：{"ok": true, "vocals": "<abs path>", "instrumental": "<abs path>",
           "load_seconds": 4.1, "infer_seconds": 174.0}
    失败：{"ok": false, "error": "<message>"}

依赖是 `melband-roformer-infer`（openmirlab，MIT，PyPI 同名包）。**只用它 PyPI 版
导出的 API**（`get_model_from_config` + `mel_band_roformer.inference.run_folder`）：
GitHub 主干的 `MelBandRoformerSession` 在 PyPI 0.1.5 里没有，按用户实际会装到的
版本写代码，别让 worker 依赖未发布接口。

与 BS 路线的差别只在加载方式：这里一次加载（`model.load_state_dict`）后，批量模式
逐个目录复用同一个模型对象调 `run_folder`，不用每段重新加载。

本文件只依赖标准库 + 分离环境里的 `mel_band_roformer`，不得 import 应用的
Qt / IPC 模块。

用法：
    <separation_python> -m voicepack_backend.clip_separation_melband_worker \
        --input clip.wav --output-dir out --model model.ckpt --config config.yaml
批量模式（--manifest batch.json）：一次加载模型、逐项处理。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace


def _fail(message: str) -> int:
    print(json.dumps({"ok": False, "error": message}, ensure_ascii=False), flush=True)
    return 0


def _load_model(model_path: Path, config_path: Path):
    """加载一次 MelBand 模型（批量模式整批共用），返回 (model, config)。"""
    import torch
    import yaml
    from ml_collections import ConfigDict
    from mel_band_roformer import get_model_from_config

    with config_path.open(encoding="utf-8") as handle:
        config = ConfigDict(yaml.safe_load(handle))
    model = get_model_from_config("mel_band_roformer", config)
    model.load_state_dict(torch.load(str(model_path), map_location=torch.device("cpu")))
    model.eval()
    return model, config


def _run_folder(model, config, inbound: Path, store_dir: Path) -> float:
    """调推理包自己的管线处理一个目录（写 <stem>_vocals.wav / _instrumental.wav）。"""
    from mel_band_roformer import inference as mel_inference
    args = SimpleNamespace(input_folder=inbound, store_dir=store_dir)
    started = time.time()
    mel_inference.run_folder(model, args, config, "cpu")
    return round(time.time() - started, 1)


def _separate_one(model, config, source: Path, output: Path) -> float:
    """单段：stage 到私有 inbound → run_folder → 移 vocals 到 output、清 instrumental。"""
    import shutil
    item_dir = output.resolve().parent
    inbound = item_dir / "input"
    inbound.mkdir(parents=True, exist_ok=True)
    staged = inbound / source.name
    if staged.resolve() != source:
        shutil.copy2(source, staged)
    print("SEPARATION_STAGE separating", flush=True)
    infer_seconds = _run_folder(model, config, inbound, item_dir)
    vocals = sorted(item_dir.glob("*_vocals.wav"))
    if not vocals:
        raise RuntimeError("separation produced no vocals wav (outputs: %s)"
                           % sorted(p.name for p in item_dir.iterdir() if p.is_file()))
    if vocals[0].resolve() != output.resolve():
        shutil.move(str(vocals[0]), str(output))
    for leftover in sorted(item_dir.glob("*_instrumental.wav")):
        leftover.unlink(missing_ok=True)
    return infer_seconds


def _run_manifest(model, config, manifest_path: Path) -> int:
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    items = data.get("items") or []
    for item in items:
        index = item.get("index")
        try:
            infer_seconds = _separate_one(model, config, Path(item["input"]),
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
    parser = argparse.ArgumentParser()
    parser.add_argument("--input")
    parser.add_argument("--output-dir")
    parser.add_argument("--model", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--manifest")
    args = parser.parse_args(argv)

    model_path = Path(args.model).resolve()
    config_path = Path(args.config).resolve()
    if not model_path.is_file():
        return _fail("model missing: %s" % model_path)
    if not config_path.is_file():
        return _fail("config missing: %s" % config_path)

    load_started = time.time()
    try:
        model, config = _load_model(model_path, config_path)
    except Exception as exc:  # noqa: BLE001 - 环境缺依赖要原样回报
        import traceback
        traceback.print_exc(file=sys.stderr)
        return _fail("%s: %s" % (type(exc).__name__, exc))
    load_seconds = time.time() - load_started

    if args.manifest:
        return _run_manifest(model, config, Path(args.manifest).resolve())

    if not args.input:
        return _fail("input missing")
    source = Path(args.input).resolve()
    output = Path(args.output_dir).resolve()
    if not source.is_file():
        return _fail("input missing: %s" % source)
    output.mkdir(parents=True, exist_ok=True)
    try:
        infer_seconds = _separate_one(model, config, source,
                                      output / (source.stem + "_vocals.wav"))
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc(file=sys.stderr)
        return _fail("%s: %s" % (type(exc).__name__, exc))

    vocals = sorted(output.glob("*_vocals.wav"))
    instrumental = sorted(output.glob("*_instrumental.wav"))
    if not vocals:
        return _fail("separation produced no vocals wav (outputs: %s)"
                     % sorted(p.name for p in output.iterdir() if p.is_file()))
    print(json.dumps({
        "ok": True,
        "vocals": str(vocals[0].resolve()),
        "instrumental": str(instrumental[0].resolve()) if instrumental else "",
        "load_seconds": round(load_seconds, 1),
        "infer_seconds": infer_seconds,
    }, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
