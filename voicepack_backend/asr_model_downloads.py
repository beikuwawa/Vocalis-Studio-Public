"""Explicit downloads of missing default ASR model assets into their native directories."""

from __future__ import annotations

import hashlib
import os
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

from .asr_models import FUNASR_COMPONENTS, FUNASR_REVISION, WHISPER_FILES, WHISPER_REPO, WHISPER_REVISION, model_issues
from .storage import contained_path, exclusive_store_lease, write_json


# ModelScope repo/files at the same revision selected by GPT-SoVITS's Chinese entry.
_FUNASR_FILES = {
    "model_path": {
        "am.mvn": (11203, "29b3c740a2c0cfc6b308126d31d7f265fa2be74f3bb095cd2f143ea970896ae5"),
        "config.yaml": (2509, "bfd424b9f61846aac63591e96fe24d66b35f4643bddcb4b9bb759db8f987ab79"),
        "configuration.json": (472, "b7d2917954fc547e43ad61486a5248596738cf5909907eade11e71c56f446f34"),
        "model.pt": (880502012, "5bba782a5e9196166233b9ab12ba04cadff9ef9212b4ff6153ed9290ff679025"),
        "seg_dict": (8287834, "59a2ef803a3f1648ad03a2e1480db1c1ee0c0d7dc4ef4dbd16cea33944329022"),
        "tokens.json": (93676, "2b20c2b12572d682afff84ce1c8d560f67b8b32a4c1f21567411d141ed352127"),
    },
    "vad_path": {
        "am.mvn": (8040, "6820fef9687708c4fc3fab2530179c8fcea6262daa25514380056cd8f6eb1754"),
        "config.yaml": (1215, "486861ca26ddb79081663b6179cb204c6bfae71c52f04aafc48a9e9d8dde1e93"),
        "configuration.json": (365, "7bce8867e37d55c3dd8f672695ced18077a2be199ea529a5d432d5350fc0acba"),
        "model.pt": (1721366, "b3be75be477f0780277f3bae0fe489f48718f585f3a6e45d7dd1fbb1a4255fc5"),
    },
    "punc_path": {
        "config.yaml": (810, "a56ec10925b06fa976ad51af373396be2b13e1eb8dc62a5426b5adebaba7071d"),
        "configuration.json": (373, "ebca5ff883e03585b2eec84ce80573f851658bdc61f2887db7d076afe6facd91"),
        "model.pt": (291979892, "a5818bb9d933805a916eebe41eb41648f7f9caad30b4bd59d56f3ca135421916"),
        "tokens.json": (4207480, "c960ab87bccea4aa15cf49a59f71973c2c330b46668048cd8da253749ec71ee3"),
    },
}


def _artifacts(row):
    if row["engine"] == "faster_whisper":
        from .deployment import WHISPER_FILES as PINNED_WHISPER_FILES

        for name in WHISPER_FILES:
            pin = PINNED_WHISPER_FILES[name]
            yield (Path(row["model_path"]) / name, pin["size"], pin["sha256"],
                   f"https://huggingface.co/{WHISPER_REPO}/resolve/{WHISPER_REVISION}/{name}")
    else:
        for key, assets in _FUNASR_FILES.items():
            repo = "iic/" + FUNASR_COMPONENTS[key][1]
            for name, (size, sha256) in assets.items():
                params = urlencode({"Revision": FUNASR_REVISION, "FilePath": name})
                yield (Path(row[key]) / name, size, sha256,
                       f"https://www.modelscope.cn/api/v1/models/{repo}/repo?{params}")


def download_plan(store, engine):
    state = store.state()
    row = next((row for row in state["models"] if row["id"] == f"native:{engine}"), None)
    if row is None:
        raise ValueError(f"不支持的 ASR 引擎：{engine}")
    if not state["gsv_root"] or not row.get("model_path"):
        raise ValueError("\n".join(row["missing"]))
    root = Path(state["gsv_root"])
    target_dir = root / "tools/asr/models"
    if engine == "faster_whisper":
        native = row.get("native_model_path")
        if not native and row.get("linked_origin") != "hf":
            raise ValueError("未确认所选 GPT-SoVITS 的原生 large-v3 下载位置，请先重新检测。")
        target_dir = Path(native).parent if native else None
    if row.get("linked_origin") == "hf":
        # The registered snapshot is read-only and must never become a download target.
        return {"engine": engine, "root": str(root), "target_path": str(target_dir or ""),
                "bytes": 0, "files": [], "model": row}
    files = []
    for path, size, sha256, url in _artifacts(row):
        contained_path(root, path)
        if not path.exists() and not path.is_symlink():
            files.append({"path": str(path), "bytes": size, "sha256": sha256, "url": url})
    if not files and row["missing"]:
        raise ValueError("原文件已存在，下载不会覆盖。\n" + "\n".join(row["missing"]))
    return {"engine": engine, "root": str(root), "target_path": str(target_dir),
            "bytes": sum(item["bytes"] for item in files), "files": files, "model": row}


def _download(item, destination, progress, cancelled):
    requested = urllib.request.Request(item["url"], headers={"Accept-Encoding": "identity",
                                                             "User-Agent": "Vocalis-Studio-ASR/1"})
    digest = hashlib.sha256()
    size = 0
    with urllib.request.urlopen(requested, timeout=30) as response, destination.open("xb") as output:
        for chunk in iter(lambda: response.read(1024 * 1024), b""):
            if cancelled():
                raise InterruptedError("已取消 ASR 模型下载。")
            size += len(chunk)
            if size > item["bytes"]:
                raise ValueError(f"下载超过官方文件大小：{item['path']}")
            output.write(chunk)
            digest.update(chunk)
            progress(size)
    if size != item["bytes"] or digest.hexdigest() != item["sha256"]:
        raise ValueError(f"下载未通过官方文件大小及内容核对：{item['path']}")


def _publish(store, plan, staged, cancelled):
    with exclusive_store_lease(store.path):
        state = store.state()
        if state["gsv_root"] != plan["root"]:
            raise ValueError("GPT-SoVITS 来源已变化，请重新检测后下载。")
        if cancelled():
            raise InterruptedError("已取消 ASR 模型下载。")
        published = []
        try:
            for target, source in staged.items():
                contained_path(plan["root"], target)
                target.parent.mkdir(parents=True, exist_ok=True)
                if os.name == "nt":
                    source.rename(target)  # On Windows the native rename also rejects any existing destination.
                else:
                    os.link(source, target)
                published.append(target)
            row = dict(plan["model"], ready=True, missing=[])
            if row["engine"] == "faster_whisper":
                row["linked_origin"] = "native"
            state["models"] = [row if item["id"] == row["id"] else item for item in state["models"]]
            write_json(store.path, state)
        except (OSError, RuntimeError, ValueError):
            for path in reversed(published):
                path.unlink()
            raise
    return {"engine": plan["engine"], "files": len(staged), "bytes": plan["bytes"]}


def download_model(store, plan, progress, cancelled):
    if not plan["files"]:
        raise ValueError("原生目录没有需要下载的文件。")
    directory = contained_path(plan["root"], plan["target_path"])
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".vocalis-asr-", dir=directory) as staging:
        completed = 0
        staged = {}
        last_reported = 0.0
        for number, item in enumerate(plan["files"], 1):
            if cancelled():
                raise InterruptedError("已取消 ASR 模型下载。")
            target = Path(item["path"])
            source = Path(staging) / str(number)

            def report(count):
                nonlocal last_reported
                now = time.monotonic()
                if 0 < count < item["bytes"] and now - last_reported < 0.3:
                    return
                last_reported = now
                received = completed + count
                progress(received / plan["bytes"], "download", bytes_received=received,
                         total_bytes=plan["bytes"], path=str(target))

            report(0)
            _download(item, source, report, cancelled)
            completed += item["bytes"]
            staged[target] = source
        if issues := model_issues(plan["engine"], plan["model"], staged=staged):
            raise ValueError("\n".join(issues))
        return _publish(store, plan, staged, cancelled)
