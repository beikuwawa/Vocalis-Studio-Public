"""Pinned, offline, data-directory-only translation bundle."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import zipfile
from pathlib import Path

from .application_paths import get_app_paths
from .translation_release import MANIFEST_SHA256, VERSION

MODEL_NAME = "Qwen3-4B-Q4_K_M.gguf"
MANIFEST = "translation.json"


def _manifest(raw):
    # The release digest is part of the application, never supplied by the ZIP.
    if hashlib.sha256(raw).hexdigest() != MANIFEST_SHA256:
        raise ValueError("离线翻译组件版本或清单不匹配，请使用本版配套的 ZIP。")
    doc = json.loads(raw)
    if doc["version"] != VERSION:
        raise ValueError("不兼容的翻译组件版本。")
    return doc["files"]


def _location():
    return get_app_paths().data_dir / "tools" / "translation" / VERSION


def installed():
    folder = _location()
    if not folder.exists():
        return None
    state = {"managed": True, "version": VERSION, "model": str(folder / MODEL_NAME),
             "executable": str(folder / "cuda" / "llama-server.exe"),
             "runtime_found": False, "model_found": False, "ready": False}
    try:
        manifest = folder / MANIFEST
        if not manifest.is_file() or manifest.stat().st_size > 131072:
            raise ValueError("翻译组件清单缺失或无效：" + MANIFEST)
        files = _manifest(manifest.read_bytes())
        for name, entry in files.items():
            file = folder / name
            if not file.is_file() or file.stat().st_size != entry["size"]:
                raise ValueError("翻译组件文件缺失或大小不符：" + name)
    except (OSError, ValueError) as exc:
        return {**state, "detail": str(exc)}
    return {**state, "runtime_found": True, "model_found": True, "ready": True,
            "detail": "Qwen3-4B Q4_K_M · CUDA / CPU · 离线可用"}


def install_translation(path, cancelled, report):
    if not isinstance(path, str) or not Path(path).is_absolute() or not Path(path).is_file():
        raise ValueError("请选择可读的本地翻译组件 ZIP。")
    target = _location()
    target.parent.mkdir(parents=True, exist_ok=True)
    existing = installed()
    if existing and existing["ready"]:
        # Never replace an active installation with an arbitrary archive.
        with zipfile.ZipFile(path) as archive:
            _index(archive)
        return existing
    if existing:
        raise ValueError(existing["detail"] + "。请先将不完整的组件目录移出：" + str(target))
    try:
        with zipfile.ZipFile(path) as archive, tempfile.TemporaryDirectory(
                dir=target.parent, prefix=".install-") as temp:
            raw, files = _index(archive)
            total = sum(row["size"] for row in files.values())
            done, last = 0, -1
            for name, meta in files.items():
                dest = Path(temp) / name  # Only trusted manifest keys can become paths.
                dest.parent.mkdir(exist_ok=True, parents=True)
                digest = hashlib.sha256()
                with archive.open(name) as stream, dest.open("xb") as output:
                    while True:
                        if cancelled():
                            raise RuntimeError("已取消。")
                        chunk = stream.read(1024 * 1024)
                        if not chunk:
                            break
                        digest.update(chunk)
                        output.write(chunk)
                        done += len(chunk)
                        percent = min(99, done * 100 // total)
                        if percent != last:
                            report({"phase": "installing", "percent": percent, "label": "正在解压并校验 " + name})
                            last = percent
                if digest.hexdigest() != meta["sha256"] or dest.stat().st_size != meta["size"]:
                    raise ValueError("翻译组件校验失败：" + name)
            (Path(temp) / MANIFEST).write_bytes(raw)
            if cancelled():
                raise RuntimeError("已取消。")
            os.rename(temp, target)
    except zipfile.BadZipFile as exc:
        raise ValueError("翻译 ZIP 损坏：" + str(exc)) from exc
    return installed()


def _index(archive):
    try:
        item = archive.getinfo(MANIFEST)
    except KeyError as exc:
        raise ValueError("ZIP 缺少翻译组件清单 " + MANIFEST) from exc
    if item.file_size > 131072:
        raise ValueError("翻译组件清单无效。")
    raw = archive.read(item)
    files = _manifest(raw)
    names = archive.namelist()
    for name, entry in files.items():
        if name not in names or archive.getinfo(name).file_size != entry["size"]:
            raise ValueError("组件 ZIP 缺少文件或长度错误：" + name)
    if len(names) != len(files) + 1:
        raise ValueError("组件 ZIP 包含未知或重复文件。")
    return raw, files
