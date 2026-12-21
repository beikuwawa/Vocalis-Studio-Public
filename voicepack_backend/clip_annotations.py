# -*- coding: utf-8 -*-
"""素材处理·裁剪页台词与切点落盘。

键 = 源文件「规范化路径 + mtime_ns + size」；键不匹配（源文件变化）不套用。
存储 = 素材库根（config_dir() 的定位规则）下的 clip_annotations.json；
不写进源视频、不写进任何项目。写入原子（tmp + os.replace，Windows 句柄
延迟释放时短退避重试）；读取时校验段合法性（0 ≤ start < end、非降序、
end ≤ 源时长），非法段丢弃；坏文件当空表，不覆盖已有记录。

行结构：{"start_ms", "end_ms", "text", "export"}（text=str，export=bool）。
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

CLIP_ANNOTATIONS_NAME = "clip_annotations.json"
_LIMIT = 512
_TMP_SUFFIX = ".tmp"


def _store_path() -> Path:
    """与 video_clip_service.config_dir() 同一素材库根定位。"""
    from .video_clip_service import config_dir

    return Path(config_dir()) / CLIP_ANNOTATIONS_NAME


def source_fingerprint(source: Path) -> dict:
    """源文件的 {mtime_ns, size}；读不到按 0（键必不匹配，不套用）。"""
    try:
        stat = Path(source).stat()
        return {"mtime_ns": int(stat.st_mtime_ns), "size": int(stat.st_size)}
    except OSError:
        return {"mtime_ns": 0, "size": 0}


def _normcase(path) -> str:
    return os.path.normcase(str(Path(path).resolve()))


def _load_entries() -> dict:
    """读整份索引；坏文件当空表（不抛、不覆盖已有记录）。"""
    path = _store_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(key): value for key, value in raw.items() if isinstance(value, dict)}


def _save_entries(entries: dict) -> bool:
    """原子写整份索引（tmp + os.replace，短退避重试）；失败返回 False。"""
    path = _store_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + _TMP_SUFFIX)
        tmp.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                return True
            except OSError:
                if attempt == 5:
                    tmp.unlink(missing_ok=True)
            time.sleep(0.02 * (attempt + 1))
    except OSError:
        return False
    return False


def _valid_rows(rows, duration_ms: int) -> list:
    """校验行：类型归一、0 ≤ start < end ≤ 源时长、非降序；非法段丢弃。"""
    valid: list = []
    last_end = -1
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            start = int(row.get("start_ms"))
            end = int(row.get("end_ms"))
        except (TypeError, ValueError):
            continue
        if start < 0 or end <= start:
            continue
        if duration_ms > 0 and end > duration_ms:
            continue
        if start < last_end:
            continue
        last_end = end
        valid.append({"start_ms": start, "end_ms": end,
                      "text": str(row.get("text") or ""),
                      "export": bool(row.get("export", True))})
    return valid


def save(source, duration_ms: int, rows: list) -> dict:
    """以「规范化路径 + mtime_ns + size」为键原子保存段与台词。"""
    source = Path(source)
    entries = _load_entries()
    entries.pop(_normcase(source), None)
    if rows:
        entries[_normcase(source)] = {
            **source_fingerprint(source), "duration_ms": int(duration_ms or 0),
            "segments": _valid_rows(rows, duration_ms)}
        if len(entries) > _LIMIT:
            entries = dict(list(entries.items())[-_LIMIT:])
    return {"saved": _save_entries(entries)}


def load(source, duration_ms: int) -> dict:
    """按键取回；源文件变化（mtime/size 不匹配）或时长不一致不套用。"""
    entries = _load_entries()
    entry = entries.get(_normcase(source))
    if not isinstance(entry, dict):
        return {"rows": [], "applied": False}
    fingerprint = source_fingerprint(source)
    if (entry.get("mtime_ns") != fingerprint["mtime_ns"]
            or entry.get("size") != fingerprint["size"]):
        return {"rows": [], "applied": False}
    rows = _valid_rows(entry.get("segments") or [], int(duration_ms or 0))
    return {"rows": rows, "applied": bool(rows)}


def escape_list_field(value: str) -> str:
    """H1：.list 文本字段转义——反斜杠/竖线/换行/回车写成反斜杠转义序列。

    与 unescape_list_field（annotations.read_list 读端）互逆。
    只用于第 4 列「台词」：路径/说话人/语种三列按构造不含竖线
    （_cell 拒说话人列竖线、Windows 路径语法禁竖线、语种是固定集合），
    保持原样写读即可兼容全部旧文件（旧路径里的 \\r、\\n 字面序列不吃掉）。
    """
    return (str(value)
            .replace("\\", "\\\\")
            .replace("|", "\\|")
            .replace("\r", "\\r")
            .replace("\n", "\\n"))


def unescape_list_field(value: str) -> str:
    """escape_list_field 的逆操作；只对文本字段调用。"""
    out = []
    index, length = 0, len(value)
    while index < length:
        ch = value[index]
        if ch == "\\" and index + 1 < length:
            nxt = value[index + 1]
            if nxt in ("\\", "|"):
                out.append(nxt)
                index += 2
                continue
            if nxt in ("n", "r"):
                out.append("\n" if nxt == "n" else "\r")
                index += 2
                continue
        out.append(ch)
        index += 1
    return "".join(out)


def split_list_line(line: str) -> list:
    """单行 → 字段列表：按「未转义的竖线」切分，字段内容保持原样不解转义。

    台词列的解转义由读端对 fields[3] 单独调 unescape_list_field；
    路径/说话人/语种列不经过转义层，Windows 路径反斜杠原样保留。
    """
    fields, current, index = [], [], 0
    length = len(line)
    while index < length:
        ch = line[index]
        if ch == "\\" and index + 1 < length:
            nxt = line[index + 1]
            if nxt == "|":
                current.append("\\|")  # 转义竖线不是分隔符，原样留给解转义层
                index += 2
                continue
        if ch == "|":
            fields.append("".join(current))
            current = []
            index += 1
            continue
        current.append(ch)
        index += 1
    fields.append("".join(current))
    return fields


def export_text(target, rows: list, *, replace: bool = True) -> dict:
    """把一批段的文本写成 list 文件（每行「音频路径|说话人|语言|台词」）。

    list 格式 = GSV 标准格式，字段顺序固定：音频路径、说话人、语言、台词。
    台词为空的行不写；路径为空的行不写。
    台词含竖线/换行/反斜杠时按 H1 转义写出（读端对台词列解转义），
    不再产生 5 字段行或碎行把整份导入拒绝。
    """
    lines = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        path = str(row.get("path") or "").strip()
        text = str(row.get("text") or "").strip()
        if not path or not text:
            continue
        speaker = str(row.get("speaker") or "").strip()
        language = str(row.get("language") or "").strip()
        lines.append("|".join((path, speaker, language, escape_list_field(text))))
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        tmp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        if replace:
            os.replace(tmp, target)
        elif os.name == "nt":
            os.rename(tmp, target)  # Windows 同卷原子发布，已有同名清单时拒绝覆盖。
        else:
            os.link(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return {"file": str(target), "count": len(lines)}