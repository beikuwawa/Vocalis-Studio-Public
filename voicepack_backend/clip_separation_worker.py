"""BS-RoFormer 人声分离的一次性子进程 worker（在用户给定的分离环境里运行）。

协议（stdout 最后一行单行 JSON）：
    成功：{"ok": true, "vocals": "<abs path>", "instrumental": "<abs path>",
           "load_seconds": 4.1, "infer_seconds": 174.0}
    失败：{"ok": false, "error": "<message>"}

调用方（voicepack_backend.clip_separation）负责：输入 WAV 的抽取、输出的 16bit
PCM 转换与时长/静音校验、取消时的进程树清理。本文件只依赖标准库 + 分离环境里的
`bs_roformer`，不得 import 应用的 Qt / IPC 模块。

用法：
    <separation_python> -m voicepack_backend.clip_separation_worker \
        --input clip.wav --output-dir out --model model.ckpt --config config.yaml
批量模式（--manifest batch.json）：一次加载模型、逐项处理；清单条目
    {"index": N, "input": <切出的 WAV>, "output": <vocals 输出绝对路径>}，
    逐项行 {"index": N, "ok": …} + 末行 {"ok": true, "batch": true}。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path


def _fail(message: str) -> int:
    print(json.dumps({"ok": False, "error": message}, ensure_ascii=False), flush=True)
    return 0


def _load_session(model: Path, config: Path):
    """加载一次 BSRoformer 会话（批量模式整批共用；哈希手法同单文件模式）。"""
    import hashlib
    digest = hashlib.sha256()
    with model.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    from bs_roformer import BSRoformerSession
    session = BSRoformerSession(model_path=str(model), config_path=str(config),
                                device="cpu", checkpoint_sha256=digest.hexdigest())
    session.load()
    return session


def _separate_one(session, source: Path, output: Path) -> float:
    """单段：stage 到私有 inbound → infer → 移 vocals 到 output、清 instrumental。"""
    import shutil
    item_dir = output.resolve().parent
    inbound = item_dir / "input"
    inbound.mkdir(parents=True, exist_ok=True)
    staged = inbound / source.name
    if staged.resolve() != source:
        shutil.copy2(source, staged)
    print("SEPARATION_STAGE separating", flush=True)
    started = time.time()
    session.infer(str(inbound), store_dir=str(item_dir))
    vocals = sorted(item_dir.glob("*_vocals.wav"))
    if not vocals:
        raise RuntimeError("separation produced no vocals wav (outputs: %s)"
                           % sorted(p.name for p in item_dir.iterdir() if p.is_file()))
    shutil.move(str(vocals[0]), str(output))
    for leftover in sorted(item_dir.glob("*_instrumental.wav")):
        leftover.unlink(missing_ok=True)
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
    parser = argparse.ArgumentParser()
    parser.add_argument("--input")
    parser.add_argument("--output-dir")
    parser.add_argument("--model", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--manifest")
    args = parser.parse_args(argv)
    if args.manifest:
        model = Path(args.model).resolve()
        config = Path(args.config).resolve()
        if not model.is_file():
            return _fail("model missing: %s" % model)
        if not config.is_file():
            return _fail("config missing: %s" % config)
        try:
            session = _load_session(model, config)
        except Exception as exc:  # noqa: BLE001 - 环境缺依赖要原样回报
            import traceback
            traceback.print_exc(file=sys.stderr)
            return _fail("%s: %s" % (type(exc).__name__, exc))
        return _run_manifest(session, Path(args.manifest).resolve())

    if not args.input:
        return _fail("input missing")
    source = Path(args.input).resolve()
    output = Path(args.output_dir).resolve()
    model = Path(args.model).resolve()
    config = Path(args.config).resolve()
    if not source.is_file():
        return _fail("input missing: %s" % source)
    if not model.is_file():
        return _fail("model missing: %s" % model)
    if not config.is_file():
        return _fail("config missing: %s" % config)
    output.mkdir(parents=True, exist_ok=True)

    try:
        from bs_roformer import BSRoformerSession
    except Exception as exc:  # noqa: BLE001 - 环境缺依赖要原样回报
        return _fail("bs_roformer import failed: %s" % exc)

    started = time.time()
    try:
        # 权重由用户自备：把本次实际文件哈希作为期望值传给库，避免它用内置
        # 元数据（BS-Rofo-SW-Fixed）去校验 Revive 权重而误报 mismatch；这等于
        # 「信任用户提供的文件、不做来源校验」，与 docs/clip_separation.md 的
        # 许可边界一致（程序不下载、不打包、不承诺权重来源）。
        import hashlib
        digest = hashlib.sha256()
        with model.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        session = BSRoformerSession(model_path=str(model), config_path=str(config),
                                    device="cpu", checkpoint_sha256=digest.hexdigest())
        session.load()
        load_seconds = time.time() - started
        # infer 的输入是目录：用私有子目录保证只处理这一个文件。
        inbound = output / "input"
        inbound.mkdir(parents=True, exist_ok=True)
        staged = inbound / source.name
        if staged.resolve() != source:
            import shutil
            shutil.copy2(source, staged)
        print("SEPARATION_STAGE separating", flush=True)
        infer_started = time.time()
        session.infer(str(inbound), store_dir=str(output))
        infer_seconds = time.time() - infer_started
        try:
            session.close()
        except Exception:  # noqa: BLE001 - 关闭失败不影响已产出文件
            pass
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
        "infer_seconds": round(infer_seconds, 1),
    }, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
