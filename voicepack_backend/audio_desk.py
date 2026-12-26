"""Project-scoped references and sample-accurate, non-destructive desk edits."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import struct
import subprocess
import uuid

from .pcm_wav import WIDTHS, wav_structure
from .audio_export import _publication_lock
from .project_access import project_write_scope
from .project_paths import project_record, read_project_descriptor, project_identity
from .project_relocation import internal_reference, resolve_project_path
from .storage import read_json, write_json, MAX_JSON_BYTES
from .tool_paths import get_tool_paths


def _identity(project):
    descriptor = read_project_descriptor(project)
    return descriptor.get("project_id") or project_identity(project, descriptor)


def _load(project):
    path = project_record(project, "audio_desk.json")
    identity = _identity(project)
    if not path.exists():
        return {"schema_version": 1, "project_id": identity, "materials": {}}
    value = read_json(path)
    if (value.get("schema_version") != 1 or value.get("project_id") != identity
            or not isinstance(value.get("materials"), dict)):
        raise ValueError("调度台素材记录与项目不符")
    return value


def modify(project, mutation):
    path = project_record(project, "audio_desk.json")
    with project_write_scope(project), _publication_lock(path):
        value = _load(project)
        result = mutation(value["materials"])
        write_json(path, value, limit=MAX_JSON_BYTES)
        return result


def _view(project, row):
    return dict(copy.deepcopy(row), path=str(resolve_project_path(project, row["path"])))


def materials(project):
    return [_view(project, row) for row in _load(project)["materials"].values()]


def fingerprint(path):
    stat = path.stat()
    # Use strings so a Qt/JS round trip cannot round nanoseconds or NTFS IDs.
    return ":".join(str(v) for v in (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns))


def verify_material(material):
    path = Path(material["path"])
    if not path.is_file() or fingerprint(path) != material["file_version"]:
        raise ValueError("素材源文件已移动或改变，请重新拖入：" + str(path))
    return path


def resolve_material(project, material_id):
    row = _load(project)["materials"].get(material_id)
    if row is None:
        raise ValueError("暂存素材已移除或属于其他项目")
    result = _view(project, row)
    verify_material(result)
    return result


def probe(path):
    """Count decoded frames once for compressed media, including codec padding."""
    try:
        info, _ = wav_structure(path)
    except ValueError as exc:
        header_error = exc
    else:
        return info["sample_rate"], info["channels"], info["frames"], info["encoding"]
    cmd = [str(get_tool_paths().export_ffprobe), "-v", "error", "-protocol_whitelist", "file,pipe",
           "-i", str(path), "-select_streams", "a:0", "-show_entries", "stream=channels,sample_rate,codec_name:format=format_name",
           "-of", "json"]
    opts = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0), "stdin": subprocess.DEVNULL}
    data = subprocess.run(cmd, capture_output=True, **opts)
    metadata = json.loads(data.stdout or b"{}")
    streams = metadata.get("streams")
    if data.returncode or not streams:
        raise ValueError("无法读取本地音频：" + str(path))
    info = streams[0]
    # FFprobe may recover a few frames of a truncated PCM file. Keep the RIFF
    # error for these sources, while allowing other containers and WAV codecs.
    codec = info["codec_name"]
    if (metadata.get("format", {}).get("format_name") == "wav"
            and (codec in WIDTHS or codec in ("pcm_f32le", "pcm_f64le", "pcm_u8"))):
        raise header_error
    # Packet durations can include encoder delay. The decoder's frame counts
    # match atrim=start_sample and the editor's native PCM coordinate system.
    cmd[-3:] = ["frame=nb_samples", "-of", "default=noprint_wrappers=1:nokey=1"]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **opts) as proc:
        frames = sum(int(line) for line in proc.stdout if line.strip().isdigit())
        if proc.wait() or frames < 1:
            raise ValueError("无法确定素材的实际采样帧数：" + str(path))
    return int(info["sample_rate"]), int(info["channels"]), frames, info["codec_name"]


def new_record(project, path, *, source=None, name=None, gain_db=0, spec=None):
    if not path.is_absolute() or not path.is_file():
        raise ValueError("请选择可读取的本地音频文件")
    path = path.resolve()
    version = fingerprint(path)
    rate, channels, frames, encoding = spec or probe(path)
    if min(rate, channels, frames) < 1 or fingerprint(path) != version:
        raise ValueError("素材为空或在读取期间发生改变")
    return {"id": uuid.uuid4().hex, "name": name or path.name, "path": internal_reference(project, path),
            "file_version": version, "source": source or {}, "gain_db": float(gain_db),
            "sample_rate": rate, "frames": frames, "encoding": encoding, "channels": channels, "operations": [],
            "editor_state": {}, "speech_state": {}}


def _interval(start, end, length):
    if type(start) is not int or type(end) is not int or not 0 <= start < end <= length:
        raise ValueError("编辑选区超出素材范围")
    return start, end


def timeline(frames, operations):
    if not isinstance(operations, list):
        raise ValueError("素材编辑操作列表无效")
    left, right, fades = 0, frames, []
    for edit in operations:
        if not isinstance(edit, dict):
            raise ValueError("素材编辑操作无效")
        start, end = _interval(edit.get("start"), edit.get("end"), right - left)
        mode = edit.get("op")
        if mode == "keep":
            left, right = left + start, left + end
        elif mode in ("fade_in", "fade_out"):
            fades.append((mode, left + start, left + end))
        else:
            raise ValueError("不支持的素材编辑操作")
    return left, right, fades


def _render_filter(left, right, fades, gain_db):
    filters = [f"atrim=start_sample={left}:end_sample={right}"]
    if gain_db:
        filters.append(f"volume={float(gain_db):.15g}dB:precision=double")
    ramp = []
    for mode, start, end in fades:
        if start >= right or end <= left:
            continue
        first, last = start - left, end - left - 1
        if first == last:
            value = "0"
        elif mode == "fade_in":
            value = f"(n-({first}))/{last-first}"
        else:
            value = f"({last}-n)/{last-first}"
        ramp.append(f"if(between(n,{first},{last}),{value},1)")
    if ramp:
        filters.append("aeval=exprs='val(ch)*" + "*".join(ramp) + "':c=same")
    return ",".join(filters)


def render_encoding(material):
    encoding = material.get("encoding")
    if not encoding:  # Older desk records predate the encoding field.
        try:
            encoding = wav_structure(material["path"])[0]["encoding"]
        except ValueError:
            return "pcm_s16le"
    if encoding in ("pcm_f32le", "pcm_f64le"):
        return "pcm_s32le"
    return encoding if encoding in WIDTHS else "pcm_s16le"


def render_material(material, destination, *, selection=None, cancelled=None, encoding=None):
    """Keep integer depth for stash and track transfer. ASR retains its own input format."""
    path = verify_material(material)
    left, right, fades = timeline(material["frames"], material["operations"])
    if selection is not None:
        start, end = _interval(*selection, right - left)
        left, right = left + start, left + end
    channels, rate = material["channels"], material["sample_rate"]
    encoding = encoding or render_encoding(material)
    width = WIDTHS[encoding]
    block = channels * width
    size = (right - left) * block
    padded = size + (size & 1)
    if padded > 0xffffffff - 36:
        raise ValueError("所选范围超过标准 WAV 文件的容量")
    graph = _render_filter(left, right, fades, material.get("gain_db", 0)).encode("ascii")
    cmd = [str(get_tool_paths().export_ffmpeg), "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
           "-i", str(path), "-map", "0:a:0", "-/filter:a", "pipe:0", "-c:a", encoding, "-f", encoding.removeprefix("pcm_"), "pipe:1"]
    destination = Path(destination)
    output = destination.open("xb")
    try:
        with output:
            # The exact frame count is known before rendering. FFmpeg writes the samples
            # straight to this handle; Python neither imports a DSP library nor copies PCM.
            output.write(struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", padded + 36, b"WAVE", b"fmt ", 16,
                                     1, channels, rate, rate * block, block, width * 8, b"data", size))
            output.flush()
            with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=output, stderr=subprocess.PIPE,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
                try:
                    while True:
                        if cancelled and cancelled():
                            raise InterruptedError("调度台音频渲染已取消")
                        try:
                            _, errors = proc.communicate(graph, timeout=.15 if cancelled else None)
                            break
                        except subprocess.TimeoutExpired:
                            graph = None
                    if proc.returncode:
                        raise ValueError("无法渲染素材：" + errors.decode("utf-8", "replace").strip()[-1000:])
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.communicate()
            if output.seek(0, os.SEEK_END) != 44 + size:
                raise ValueError("无法完整解码所选采样范围：" + str(path))
            if size & 1:
                output.write(b"\0")
        verify_material(material)
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return destination
