"""Sample-exact, non-destructive PCM WAV edits and cached waveform peaks.

All ranges are half-open sample-frame ranges on the *current* timeline.
Edit state only references frames of the immutable original; rendering is an
explicit operation which callers run outside the Qt event thread.
"""
import copy
import hashlib
import io
import os
import tempfile
import threading
import wave
from collections import OrderedDict
from pathlib import Path

from .storage import retry_on_transient_handle, utc_now, write_json
from .pcm_wav import pcm_samples, wav_structure
from .audio_io import file_hash, read_bytes, cached_value, peek_value, remember_written, file_token

_PEAK_CACHE = OrderedDict()   # content key (path, sha256, bins) -> peaks
_PEAK_KEYS = OrderedDict()    # fast key (path, size, mtime_ns, bins) -> content key
_PEAK_LOCK = threading.Lock()
_PEAK_LIMIT = 128


def _edit_info(path, raw=None):
    info = peek_value(path, "source_info") if raw is None else None
    if info is None:
        info, (offset, size) = wav_structure(path, raw_bytes=raw)
    if info.get("container") or info["encoding"].startswith("pcm_f"):
        raise ValueError("试听编辑需要可解码的非空 PCM WAV")
    result = {"path": str(Path(path).resolve()), "rate": info["sample_rate"],
              "channels": info["channels"], "width": info["sample_width"],
              "frames": info["frames"], "compression": "NONE", "duration": info["duration"]}
    if raw is not None:
        result.update(pcm=raw[offset:offset + size], frame_count=info["frames"])
    return result


def audio_info(path):
    return _edit_info(path)


def read_pcm_wave(path):
    return cached_value(path, "pcm", lambda: _edit_info(path, read_bytes(path)))


def new_edit_state(path):
    info = audio_info(path)
    return {"schema_version": 1, "original_path": info["path"], "original_sha256": file_hash(path),
            "original_frames": info["frames"], "rate": info["rate"], "channels": info["channels"],
            "width": info["width"], "segments": [[0, info["frames"]]], "undo": [], "redo": []}


def current_frames(state):
    _validate_state(state)
    return sum(end - start for start, end in state["segments"])


def _validate_state(state):
    if state.get("schema_version") != 1 or not isinstance(state.get("original_frames"), int):
        raise ValueError("音频编辑记录版本无效")
    last_end = 0
    if not state.get("segments"):
        raise ValueError("编辑结果不得为空音频")
    for span in state["segments"]:
        if (not isinstance(span, (list, tuple)) or len(span) != 2 or
                any(type(v) is not int for v in span) or not (last_end <= span[0] < span[1] <= state["original_frames"])):
            raise ValueError("音频编辑帧范围无效")
        last_end = span[1]


def _selection(state, start_frame, end_frame):
    length = current_frames(state)
    if type(start_frame) is not int or type(end_frame) is not int or not 0 <= start_frame < end_frame <= length:
        raise ValueError("请选择当前音频上的有效非空范围")
    return start_frame, end_frame


def timeline_segments(state, start_frame=0, end_frame=None):
    """Map one current-timeline selection to original WAV frame spans."""
    length = current_frames(state)
    if end_frame is None:
        end_frame = length
    _selection(state, start_frame, end_frame)
    offset, spans = 0, []
    for original_start, original_end in state["segments"]:
        size = original_end - original_start
        low, high = max(start_frame, offset), min(end_frame, offset + size)
        if high > low:
            spans.append([original_start + low - offset, original_start + high - offset])
        offset += size
    return spans


def _commit(state, segments):
    if not segments:
        raise ValueError("裁剪不得删除全部音频")
    result = copy.deepcopy(state)
    if result["segments"] != segments:
        result.setdefault("undo", []).append(copy.deepcopy(result["segments"]))
        result["segments"] = segments
        result["redo"] = []
    _validate_state(result)
    return result


def trim_silence_range(path):
    """Half-open frames on the edited, pre-fader PCM. Never join internal pauses."""
    audio = read_pcm_wave(path)
    rate, frames = audio["rate"], audio["frames"]
    if frames < rate * 0.2:
        return None
    channels, width = audio["channels"], audio["width"]
    pcm = memoryview(audio["pcm"])
    stride = width * channels
    window = round(rate * 0.010)
    margin = round(rate * 0.050)
    full_scale = window * (1 << (8 * width - 1)) ** 2
    threshold = full_scale * 10 ** (-48 / 10)
    # Only a sustained -48 dBFS anchor establishes speech. Once found,
    # retain quieter continuous consonants/breaths down to -60 dBFS too.
    quiet = full_scale * 1e-6

    def padding(tail):
        run = soft_run = 0
        edge = None
        for offset in range(0, frames - window + 1, window):
            start = frames - offset - window if tail else offset
            block = pcm_samples(pcm[start * stride:(start + window) * stride], width)
            # Per-channel RMS avoids phase cancellation and downmix attenuation.
            energy = max(sum(x * x for x in block[c::channels]) for c in range(channels))
            soft_run = soft_run + 1 if energy >= quiet else 0
            if soft_run == 2 and edge is None:
                edge = offset - window
            run = run + 1 if energy >= threshold else 0
            if run == 3:
                return edge
        return None

    first = padding(False)
    if first is None:
        return None
    last = padding(True)
    if last is None or frames - first - last < 6 * window:
        return None
    # Leave short edges alone, including rounding residue on a second pass.
    left = first - margin if first >= margin + 2 * window else 0
    right = last - margin if last >= margin + 2 * window else 0
    return (left, frames - right) if left or right else None


def keep_selection(state, start_frame, end_frame):
    _selection(state, start_frame, end_frame)
    return _commit(state, timeline_segments(state, start_frame, end_frame))


def remove_selection(state, start_frame, end_frame):
    _selection(state, start_frame, end_frame)
    length = current_frames(state)
    remaining = []
    if start_frame:
        remaining.extend(timeline_segments(state, 0, start_frame))
    if end_frame < length:
        remaining.extend(timeline_segments(state, end_frame, length))
    return _commit(state, remaining)


def undo_edit(state):
    result = copy.deepcopy(state)
    if result.get("undo"):
        result.setdefault("redo", []).append(copy.deepcopy(result["segments"]))
        result["segments"] = result["undo"].pop()
    _validate_state(result)
    return result


def redo_edit(state):
    result = copy.deepcopy(state)
    if result.get("redo"):
        result.setdefault("undo", []).append(copy.deepcopy(result["segments"]))
        result["segments"] = result["redo"].pop()
    _validate_state(result)
    return result


def restore_original(state):
    _validate_state(state)
    return _commit(state, [[0, state["original_frames"]]])


def _samples(pcm):
    data, width, channels = pcm["pcm"], pcm["width"], pcm["channels"]
    integers = [v - 128 for v in data] if width == 1 else pcm_samples(data, width)
    scale = 1 << (width * 8 - 1)
    if channels == 1:
        return [value / scale for value in integers]
    return [sum(integers[i:i+channels]) / (channels * scale) for i in range(0, len(integers), channels)]


def _stat_key(path, bins):
    """Cheap identity for the cache hit path: no file content is read."""
    token = file_token(path)
    return (str(path), token, bins) if token is not None else None


def waveform_peaks(path_or_pcm, bins=96):
    """Return normalized (min,max) pairs covering the entire current WAV.

    Peaks never feed rendering or publishing. The shared file change token
    invalidates both decoded PCM and this display envelope together.
    """
    bins = max(1, min(int(bins), 8192))
    path = None
    fast_key = None
    if isinstance(path_or_pcm, (str, Path)):
        path = Path(path_or_pcm).resolve()
        fast_key = _stat_key(path, bins)
        with _PEAK_LOCK:
            content_key = _PEAK_KEYS.get(fast_key) if fast_key is not None else None
            if content_key is not None:
                if content_key in _PEAK_CACHE:
                    _PEAK_CACHE.move_to_end(content_key)
                    _PEAK_KEYS.move_to_end(fast_key)
                    return copy.deepcopy(_PEAK_CACHE[content_key])
                # Content entry already evicted; drop the stale reverse key.
                _PEAK_KEYS.pop(fast_key, None)
        digest = file_hash(path)
        pcm = read_pcm_wave(path)
    else:
        pcm = path_or_pcm
    samples = _samples(pcm)
    if not samples:
        raise ValueError("没有可绘制的 PCM 帧")
    count = min(bins, len(samples))
    peaks = []
    for index in range(count):
        low, high = index * len(samples) // count, (index + 1) * len(samples) // count
        span = samples[low:high]
        peaks.append([min(span), max(span)])
    if path is not None:
        content_key = (str(path), digest, bins)
        with _PEAK_LOCK:
            # Re-inserting keeps one entry per content address, so an identical
            # rewrite under a new mtime still shares the same cached peaks.
            _PEAK_CACHE[content_key] = copy.deepcopy(peaks)
            _PEAK_CACHE.move_to_end(content_key)
            if fast_key is not None:
                _PEAK_KEYS[fast_key] = content_key
                _PEAK_KEYS.move_to_end(fast_key)
            while len(_PEAK_CACHE) > _PEAK_LIMIT:
                _PEAK_CACHE.popitem(last=False)
            while len(_PEAK_KEYS) > _PEAK_LIMIT:
                _PEAK_KEYS.popitem(last=False)
    return peaks


def write_edit_wave(original_path, state, destination, owner=None):
    """Render immutable original spans to a *new* WAV plus ownership manifest."""
    _validate_state(state)
    original = Path(original_path).resolve()
    if str(original) != state["original_path"] or file_hash(original) != state["original_sha256"]:
        raise ValueError("原始音频路径或 SHA-256 已改变，未提交裁剪")
    pcm = read_pcm_wave(original)
    for field, key in (("rate", "rate"), ("channels", "channels"), ("width", "width"), ("frames", "original_frames")):
        if pcm[field] != state[key]:
            raise ValueError("原始音频格式与编辑记录不一致")
    destination = Path(destination).resolve()
    manifest_path = destination.with_suffix(".edit.json")
    if destination == original or destination.exists() or manifest_path.exists():
        raise ValueError("编辑输出必须使用新的文件名，不覆盖原音频或已有结果")
    if destination.suffix.lower() != ".wav":
        raise ValueError("编辑结果必须是 .wav")
    owner = copy.deepcopy(owner or {})
    if owner.get("project_path") and owner.get("speaker_id"):
        from .project_paths import owned_generated_path
        owned_generated_path(owner['project_path'], owner['speaker_id'], destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    frame_width = pcm["width"] * pcm["channels"]
    rendered = b"".join(pcm["pcm"][start*frame_width:end*frame_width] for start, end in state["segments"])
    handle, temporary = tempfile.mkstemp(prefix=".edit-", suffix=".wav", dir=str(destination.parent))
    os.close(handle)
    temporary = Path(temporary)
    published = False
    try:
        stream = io.BytesIO()
        with wave.open(stream, "wb") as output:
            output.setnchannels(pcm["channels"])
            output.setsampwidth(pcm["width"])
            output.setframerate(pcm["rate"])
            output.writeframes(rendered)
        data = stream.getvalue()
        with temporary.open("wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        digest = hashlib.sha256(data).hexdigest()
        remember_written(temporary, digest)
        with wave.open(io.BytesIO(data), "rb") as output:
            info = {"path": str(temporary), "rate": output.getframerate(),
                    "channels": output.getnchannels(), "width": output.getsampwidth(),
                    "frames": output.getnframes(), "compression": output.getcomptype()}
            info["duration"] = info["frames"] / info["rate"]
        if info["frames"] != current_frames(state):
            raise ValueError("编辑产物帧数不匹配")
        if destination.exists():
            raise ValueError("编辑文件名已被使用，未覆盖已有结果")
        # 目标名刚复核不存在；rename 的「存在即失败」语义不变，只对瞬时句柄重试。
        retry_on_transient_handle(lambda: os.rename(str(temporary), str(destination)))
        remember_written(destination, digest)
        published = True
        info.update(path=str(destination), audio_path=str(destination), sha256=digest,
                    status="succeeded", manifest_path=str(manifest_path))
        write_json(manifest_path, {"schema_version": 1, "kind": "air_audio_edit", "created_at": utc_now(),
                   "owner": owner, "original_path": str(original), "original_sha256": state["original_sha256"],
                   "edit_state": copy.deepcopy(state), "output": {k: v for k, v in info.items() if k != "pcm"}})
        return info
    except Exception:
        if published and not manifest_path.exists():
            destination.unlink(missing_ok=True)
        raise
    finally:
        temporary.unlink(missing_ok=True)
