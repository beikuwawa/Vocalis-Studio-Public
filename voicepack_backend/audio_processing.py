"""Measured export processing shared by previews and publication (Python 3.9).

This module never changes a source WAV. Callers provide private work directories,
and execute it through the existing export coordinator, outside the GUI thread.
"""
import array
import copy
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .export_settings import validate_pcm_encoding
from .pcm_wav import WIDTHS, pcm_samples, wav_stream_structure, wav_structure as _wav_structure
from .storage import object_hash, write_json
from .audio_io import file_hash, cached_value, peek_value, read_bytes

DEFAULT_PROCESSING = {"format": "wav", "encoding": "pcm_s16le", "sample_rate": None,
    "channels": 1, "loudness_enabled": True, "target_lufs": -10.0,
    "tolerance_lu": .5, "max_true_peak_dbtp": -1.0}

# This whole identity is frozen into jobs and cache keys. Changing a processing
# choice requires a new identity, even when the ordinary export settings match.
_PROCESSING_IDENTITY = {"algorithm_id": "bounded-speech-dynamics-v1", "policy": {
    "measurement": {"dual_mono": False, "lra_parameter": 50,
        "crosscheck_filter": "ebur128=peak=true:dualmono=false:framelog=quiet"},
    "source": {"prepared_encoding": "pcm_f32le", "final_encoding": "pcm_s16le",
        "final_frame_count": "prepared_source", "boundary_extension_frames": 0},
    "linear": {"max_candidates": 1, "predicted_peak_margin_db": 0.},
    "compression": {"attack_ms": .2, "release_ms": 30., "knee": 2.828,
        "makeup": 1., "level_in": 1., "mix": 1., "mode": "downward",
        "detection": "peak", "link": "maximum"},
    "tiers": [{"name": "mild", "threshold_below_source_tp_db": 6., "ratio": 2., "max_candidates": 4},
        {"name": "medium", "threshold_below_source_tp_db": 9., "ratio": 3., "max_candidates": 4},
        {"name": "strong", "threshold_below_source_tp_db": 12., "ratio": 4., "max_candidates": 6}],
    "limiter": {"oversample_factor": 4, "resampler": "swr", "attack_ms": 1.,
        "release_ms": 3., "level_in": 1., "level_out": 1., "level": False,
        "latency": True, "asc": False, "initial_margin_db": .3,
        "max_margin_db": .8, "margin_increment_min_db": .1, "excess_padding_db": .05},
    "correction": {"max_step_db": 2., "max_cumulative_db": 4.,
        "internal_tolerance_lu": .45},
    "guards": {"max_gain_db": 24., "max_predicted_limiter_reduction_db": 8.,
        "max_predicted_total_peak_reduction_db": 14.,
        "minimum_compressor_threshold": .000976563, "maximum_compressor_threshold": 1.}
}}


def _float_encoding(encoding):
    return "pcm_f32le" if encoding == "pcm_s16le" else "pcm_f64le"


def processing_identity(*, automatic_prepare=False, encoding="pcm_s16le"):
    """A caller-owned copy of every processing choice, suitable for freezing."""
    if automatic_prepare:
        from .audio_loudness_match import MATCH_POLICY
        return {"algorithm_id": "speech-fixed-gain-prepare-v4", "policy": dict(MATCH_POLICY)}
    identity = copy.deepcopy(_PROCESSING_IDENTITY)
    identity["policy"]["source"].update(prepared_encoding=_float_encoding(encoding), final_encoding=encoding)
    return identity


def _processing_policy(frozen, *, automatic_prepare, encoding):
    identity = processing_identity(automatic_prepare=automatic_prepare, encoding=encoding)
    if frozen is not None and frozen != identity:
        raise ValueError("处理算法或参数已更新，请重新提交音频处理任务")
    return identity


class ProcessingCancelled(ValueError):
    pass


def _finite_json(value):
    """Keep failure/preview diagnostics portable, including unavailable scans."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(key): _finite_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite_json(item) for item in value]
    return str(value)


class AudioProcessingFailure(ValueError):
    """A processing failure whose recovery eligibility is explicit."""
    CATEGORIES = {"valid_unmeasurable_loudness", "target_unmet", "silent_or_invalid", "processing_error",
                  "limiter_required"}

    def __init__(self, message, *, category="processing_error", details=None):
        if category not in self.CATEGORIES:
            raise ValueError("未知音频处理失败分类：" + str(category))
        super().__init__(message)
        self.category = category
        self.remediable = category in ("valid_unmeasurable_loudness", "target_unmet")
        self.details = _finite_json(details if isinstance(details, dict) else {})


def processing_settings(value):
    settings = dict(DEFAULT_PROCESSING)
    settings.update({key: value[key] for key in settings if key in value})
    if "true_peak_dbtp" in value and "max_true_peak_dbtp" not in value:
        settings["max_true_peak_dbtp"] = value["true_peak_dbtp"]
    if settings["sample_rate"] in ("source", "", 0):
        settings["sample_rate"] = None
    if settings["sample_rate"] is not None:
        settings["sample_rate"] = int(settings["sample_rate"])
    if settings["format"].lower() != "wav":
        raise ValueError("当前导出仅支持 WAV")
    validate_pcm_encoding(value)
    if settings["sample_rate"] not in (None, 16000, 22050, 32000, 44100, 48000):
        raise ValueError("不支持的导出采样率")
    if settings["channels"] in ("mono", "单声道"):
        settings["channels"] = 1
    elif settings["channels"] in ("stereo", "双声道"):
        settings["channels"] = 2
    settings["channels"] = int(settings["channels"])
    if settings["channels"] not in (1, 2):
        raise ValueError("导出声道必须为单声道或双声道")
    for key in ("target_lufs", "tolerance_lu", "max_true_peak_dbtp"):
        settings[key] = float(settings[key])
        if not math.isfinite(settings[key]):
            raise ValueError("导出响度参数必须是有限数值")
    if not -70 <= settings["target_lufs"] <= -5:
        raise ValueError("目标响度应在 −70 至 −5 LUFS")
    if not 0 < settings["tolerance_lu"] <= 5:
        raise ValueError("响度容差应大于 0 且不超过 5 LU")
    if not -9 <= settings["max_true_peak_dbtp"] <= 0:
        raise ValueError("最大真峰值应在 −9 至 0 dBTP")
    settings["loudness_enabled"] = bool(settings["loudness_enabled"])
    return settings


def settings_hash(settings):
    """Directory/revision changes never invalidate an equivalent audio preview."""
    return object_hash(processing_settings(settings))


def component_identity(ffmpeg):
    path = Path(ffmpeg).resolve()
    if not path.is_file():
        raise ValueError("缺少隔离音频处理 FFmpeg：" + str(path))
    return cached_value(path, "component_identity", lambda: {
        "path": str(path), "size": path.stat().st_size, "sha256": file_hash(path)})


def _run(ffmpeg, arguments, directory, name, cancelled):
    if cancelled and cancelled():
        raise ProcessingCancelled("音频处理已取消")
    directory = Path(directory)
    log = directory / (name + ".log")
    command = [str(ffmpeg), "-nostdin", "-hide_banner", "-y"] + arguments
    write_json(directory / (name + ".command.json"), {"arguments": command})
    with log.open("wb") as errors:
        process = subprocess.Popen(command, cwd=str(directory), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=errors,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            while process.poll() is None:
                if cancelled and cancelled():
                    raise ProcessingCancelled("音频处理已取消；旧导出保持不变")
                time.sleep(.02)
            errors.flush()
            if process.returncode:
                raise ValueError("FFmpeg %s 失败：%s" % (name, log.read_text(encoding="utf-8", errors="replace")[-4096:]))
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
    if cancelled and cancelled():
        raise ProcessingCancelled("音频处理已取消")
    return log.read_text(encoding="utf-8", errors="replace")


def _loudnorm_values(log):
    """Parse loudnorm's input scan without substituting its processed output."""
    decoder = json.JSONDecoder()
    candidates = []
    for index, char in enumerate(log):
        if char == "{":
            try:
                value, _ = decoder.raw_decode(log[index:])
                if isinstance(value, dict) and "input_i" in value:
                    candidates.append(value)
            except ValueError:
                pass
    if not candidates:
        raise AudioProcessingFailure("FFmpeg 未返回有效的响度测量；详见处理日志")
    return candidates[-1]


def _measurement(log, *, validated_signal=False):
    """Strict automatic measurement; eligibility requires a verified signal."""
    value = _loudnorm_values(log)
    for key in ("input_i", "input_tp", "input_lra", "input_thresh"):
        try:
            number = float(value[key])
        except (KeyError, ValueError, TypeError):
            raise AudioProcessingFailure("音频响度无法测量：" + key, details={"measurement_field": key})
        if not math.isfinite(number):
            category = "valid_unmeasurable_loudness" if validated_signal and key == "input_i" else "silent_or_invalid"
            reason = ("已验证音频有有效信号，但无法测得有限综合响度，可手动试听调整："
                if category == "valid_unmeasurable_loudness" else "未取得有限的有效音频测量，不能安全导出：")
            raise AudioProcessingFailure(reason + key,
                category=category, details={"measurement_field": key, "raw_measurement": value,
                    "validated_non_silent_signal": bool(validated_signal)})
        value[key] = number
    return value


def _filter(settings, measured=None):
    # Tolerance is an acceptance limit, never loudnorm LRA. 50 is the verified
    # maximum of the isolated 9.0.2 component, avoiding forced LRA compression.
    result = "loudnorm=I=%s:TP=%s:LRA=50:dual_mono=false:print_format=json" % (
        settings["target_lufs"], settings["max_true_peak_dbtp"])
    if measured is not None:
        offset = float(measured.get("target_offset", 0))
        if not math.isfinite(offset):
            raise ValueError("第一遍响度处理偏移无效")
        result += ":measured_I=%s:measured_TP=%s:measured_LRA=%s:measured_thresh=%s:offset=%s:linear=true" % (
            measured["input_i"], measured["input_tp"], measured["input_lra"], measured["input_thresh"], offset)
    return result


def source_info(path, *, cancelled=None):
    """Inspect an incoming source without imposing the delivery encoding."""
    if cancelled and cancelled():
        raise ProcessingCancelled("音频处理已取消")
    return cached_value(path, "source_info", lambda: _source_info(path, cancelled, external=True))


def pcm_info(path, *, cancelled=None):
    """Validated, non-silent integer track. Intentional silence has its own binding."""
    if cancelled and cancelled():
        raise ProcessingCancelled("音频处理已取消")
    info = cached_value(path, "source_info", lambda: _source_info(path, cancelled, external=False))
    if info.get("container") or info["encoding"] not in WIDTHS:
        raise ValueError("最终文件必须为整数 PCM16、PCM24 或 PCM32 WAV")
    return info


pcm16_info = pcm_info  # Legacy callers and project tools.


def _probe_stream(path):
    """Probe metadata only. Packet count/duration do not equal decoded PCM frames."""
    from .tool_paths import get_tool_paths
    cmd = [str(get_tool_paths().export_ffprobe), "-v", "error", "-protocol_whitelist", "file,pipe",
           "-format_whitelist", "flac,mp3,mov,mp4,m4a,3gp,3g2,mj2,aac,ogg,asf,aiff",
           "-i", str(path), "-select_streams", "a:0",
           "-show_entries", "stream=channels,sample_rate,codec_name:format=format_name", "-of", "json"]
    probe = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    result = json.loads(probe.stdout or b"{}")
    if probe.returncode or not result.get("streams"):
        raise ValueError("本地音频格式不支持或文件损坏")
    stream = result["streams"][0]
    rate, channels = int(stream.get("sample_rate", 0)), int(stream.get("channels", 0))
    if not rate or not channels or not stream.get("codec_name"):
        raise ValueError("无法读取本地音频的编码、采样率或声道")
    return {"sample_rate": rate, "channels": channels, "encoding": stream["codec_name"],
            "container": result["format"]["format_name"]}


def _processing_source(path, cancelled):
    if cancelled and cancelled():
        raise ProcessingCancelled("音频处理已取消")
    cached = peek_value(path, "source_info")
    if cached is not None:
        return cached
    # Direct processing can bypass registration. Malformed RIFF is never
    # sent through a more permissive demuxer.
    with path.open("rb") as stream:
        header = stream.read(12)
        if header[:4] == b"RIFF" or header[8:12] == b"WAVE":
            stream.seek(0)
            return wav_stream_structure(stream, os.fstat(stream.fileno()).st_size)[0]
    return cached_value(path, "source_info", lambda: _probe_stream(path))


def _source_info(path, cancelled, *, external):
    data = read_bytes(path)
    if external and data[:4] != b"RIFF" and data[8:12] != b"WAVE":
        return _probe_stream(path)
    info, (offset, size) = _wav_structure(path, raw_bytes=data)
    if info["encoding"] not in WIDTHS:
        return info  # Supported float and unsigned input are decoded by the preparation step.
    width = info["sample_width"]
    scale = 1 << (8 * width - 1)
    peak = 0
    square = 0.0 if width == 2 else 0  # Match legacy PCM16 source registration exactly.
    block = 65536 * width * info["channels"]
    payload = memoryview(data)[offset:offset + size]
    for start in range(0, size, block):
        if cancelled and cancelled():
            raise ProcessingCancelled("音频处理已取消")
        for value in pcm_samples(payload[start:start + block], width):
            peak = max(peak, abs(value))
            square += value * value
    if peak == 0:
        raise ValueError("最终音频为全静音，未发布")
    info.update(sample_peak_dbfs=20 * math.log10(peak / scale),
                rms_dbfs=20 * math.log10(math.sqrt(square / (size // width)) / scale))
    return info


def _double_resample(rate, channels):
    # Declaring only the output format dbl leaves swresample free to mix in
    # single precision, losing PCM32 low bits. Set its internal format as well.
    layout = "mono" if channels == 1 else "stereo"
    return f"aresample={rate}:ochl={layout}:tsf=dblp:osf=dbl:dither_method=none"


def _prepare_signal(source, source_info, prepared, settings, rate, ffmpeg, work, cancelled):
    # The frozen target policy gives the minimum working precision. Inputs
    # beyond the legacy PCM16 contract must retain low bits up to quantization
    # even for a PCM16 target. prepared_specification records the actual codec.
    codec = (_float_encoding(settings["encoding"]) if source_info["encoding"] == "pcm_s16le"
             else "pcm_f64le")
    # Select the same stream as _probe_stream, even if another track is flagged default.
    args = ["-v", "error", "-xerror", "-protocol_whitelist", "file,pipe",
            "-i", str(source), "-map", "0:a:0", "-vn"]
    if codec == "pcm_f64le":
        args += ["-af", _double_resample(rate, settings["channels"])]
    args += ["-ac", str(settings["channels"]), "-ar", str(rate), "-c:a", codec, str(prepared)]
    _run(ffmpeg, args, work, "01_channels", cancelled)


def _float_info(path, cancelled=None, *, reuse_bytes=False, window_peaks=None):
    data = read_bytes(path) if reuse_bytes else None
    info, (offset, size) = _wav_structure(path, raw_bytes=data)
    if info["encoding"] not in ("pcm_f32le", "pcm_f64le"):
        raise ValueError("冻结的编辑源必须为浮点 PCM32 或 PCM64 WAV")
    peak, count = 0., 0
    block_bytes = (max(1, round(info["sample_rate"] * .010)) * info["channels"] * info["sample_width"]
                   if window_peaks is not None else 262144)
    with (io.BytesIO(data) if data is not None else Path(path).open("rb")) as stream:
        stream.seek(offset)
        remaining = size
        while remaining:
            if cancelled and cancelled():
                raise ProcessingCancelled("音频处理已取消")
            chunk = stream.read(min(block_bytes, remaining))
            if not chunk:
                raise ValueError("浮点 WAV 数据被截断")
            values = array.array("f" if info["sample_width"] == 4 else "d")
            values.frombytes(chunk)
            if sys.byteorder != "little":
                values.byteswap()
            count += len(values)
            block_peak = 0.
            for value in values:
                if not math.isfinite(value):
                    raise ValueError("音频含非有限采样值，未发布")
                block_peak = max(block_peak, abs(value))
            peak = max(peak, block_peak)
            if window_peaks is not None:
                window_peaks.append(block_peak)
            remaining -= len(chunk)
    if count != info["frames"] * info["channels"]:
        raise ValueError("浮点 WAV 帧数不一致")
    if peak == 0:
        raise ValueError("音频为全静音，无法得到有效响度，未发布")
    info["sample_peak_dbfs"] = 20 * math.log10(peak)
    return info


def _ebur128_measurement(log):
    """The scanner's final summary (one decimal), never its frame statistics."""
    summary = log.rsplit("Summary:", 1)
    if len(summary) != 2:
        raise ValueError("FFmpeg 未返回 ebur128 交叉测量摘要")
    integrated = re.search(r"Integrated loudness:\s*I:\s*([-+\w.]+)\s*LUFS", summary[1])
    peak = re.search(r"True peak:\s*Peak:\s*([-+\w.]+)\s*dBFS", summary[1])
    if not integrated or not peak:
        raise ValueError("ebur128 交叉测量不完整")
    result = {"integrated_lufs": float(integrated.group(1)), "true_peak_dbtp": float(peak.group(1)),
        "dual_mono": False, "summary_precision_decimal_places": 1}
    if not all(math.isfinite(result[key]) for key in ("integrated_lufs", "true_peak_dbtp")):
        raise ValueError("ebur128 未得到有限响度或真峰值")
    return result


def _acceptance_reasons(final, crosscheck, settings, tolerance):
    reasons = []
    if abs(final["input_i"] - settings["target_lufs"]) > tolerance + 1e-9:
        reasons.append("响度 %.2f LUFS 超出目标 %.2f±%.2f LU" % (final["input_i"], settings["target_lufs"], tolerance))
    if final["input_tp"] > settings["max_true_peak_dbtp"]:
        reasons.append("真峰值 %.2f dBTP 超过上限 %.2f" % (final["input_tp"], settings["max_true_peak_dbtp"]))
    # ebur128 prints one decimal. Its independent scan can veto a result, while
    # loudnorm's hundredths remain the strict primary true-peak acceptance gate.
    if crosscheck is not None and abs(crosscheck["integrated_lufs"] - settings["target_lufs"]) > settings["tolerance_lu"] + 1e-9:
        reasons.append("ebur128 响度 %.1f LUFS 超出用户容差" % crosscheck["integrated_lufs"])
    if crosscheck is not None and crosscheck["true_peak_dbtp"] > settings["max_true_peak_dbtp"]:
        reasons.append("ebur128 真峰值 %.1f dBTP 超过用户上限" % crosscheck["true_peak_dbtp"])
    return reasons


def _verify_candidate(path, work, prefix, settings, prepared_info, ffmpeg, cancelled, policy, *, tolerance):
    info = pcm_info(path, cancelled=cancelled)
    if info["encoding"] != settings["encoding"]:
        raise ValueError("最终 WAV 编码与目标位深不一致")
    for key in ("sample_rate", "channels", "frames"):
        if info[key] != prepared_info[key]:
            raise ValueError("最终 WAV %s 与冻结编辑源不一致（%s / %s）；未发布" % (key, info[key], prepared_info[key]))
    null = "NUL" if os.name == "nt" else "/dev/null"
    final = _measurement(_run(ffmpeg, ["-i", str(path), "-af", _filter(settings),
        "-f", "null", null], work, prefix + "_verify", cancelled), validated_signal=True)
    crosscheck = None
    if policy["measurement"].get("crosscheck_filter"):
        crosscheck = _ebur128_measurement(_run(ffmpeg, ["-i", str(path), "-af", policy["measurement"]["crosscheck_filter"],
            "-f", "null", null], work, prefix + "_crosscheck", cancelled))
        crosscheck["loudness_difference_lu"] = round(crosscheck["integrated_lufs"] - final["input_i"], 4)
        crosscheck["true_peak_difference_db"] = round(crosscheck["true_peak_dbtp"] - final["input_tp"], 4)
    reasons = _acceptance_reasons(final, crosscheck, settings, tolerance) if settings["loudness_enabled"] else []
    return {"specification": info, "final": final, "crosscheck": crosscheck, "accepted": not reasons, "reasons": reasons}


def _timeline_filter(prepared_info):
    # alimiter compensates its own lookahead. Resampler flushing can emit extra
    # frames; trim only these. A shortage is a failure, never padded with silence.
    precision = ":tsf=dblp:osf=dbl" if prepared_info["encoding"] == "pcm_f64le" else ""
    return "aresample=%d:resampler=swr%s,atrim=end_sample=%d,asetpts=PTS-STARTPTS" % (
        prepared_info["sample_rate"], precision, prepared_info["frames"])


def _compressor_filter(threshold, tier, policy):
    options = policy["compression"]
    return "acompressor=threshold=%.10f:ratio=%s:attack=%s:release=%s:knee=%s:makeup=%s:level_in=%s:mix=%s:mode=%s:detection=%s:link=%s" % (
        threshold, tier["ratio"], options["attack_ms"], options["release_ms"], options["knee"], options["makeup"],
        options["level_in"], options["mix"], options["mode"], options["detection"], options["link"])


def _gain_filter(gain, prepared_info):
    return "volume=%.8fdB" % gain + (":precision=double" if prepared_info["encoding"] == "pcm_f64le" else "")


def _dynamics_filter(compressor, gain, limit_db, prepared_info, policy):
    options = policy["limiter"]
    rate = prepared_info["sample_rate"]
    ceiling = 10 ** (limit_db / 20)
    limiter = "alimiter=limit=%.10f:attack=%s:release=%s:level_in=%s:level_out=%s:level=false:latency=true:asc=false" % (
        ceiling, options["attack_ms"], options["release_ms"], options["level_in"], options["level_out"])
    return "%s,%s,aresample=%d:resampler=%s,%s,%s" % (
        compressor, _gain_filter(gain, prepared_info), rate * options["oversample_factor"], options["resampler"], limiter, _timeline_filter(prepared_info))


def process_audio(source, work_directory, settings, ffmpeg, *, cancelled=None, stage=None,
                  processing_policy=None, automatic_prepare=False):
    """Prepare current tracks with fixed gain; preserve the legacy effects path."""
    try:
        settings = processing_settings(settings)
        encoding = settings["encoding"]
        identity = _processing_policy(processing_policy, automatic_prepare=automatic_prepare, encoding=encoding)
        policy = identity["policy"]
        source = Path(source).resolve()
        ffmpeg = Path(ffmpeg).resolve()
        work = Path(work_directory).resolve()
        work.mkdir(parents=True, exist_ok=True)
    except (ValueError, OSError) as error:
        if isinstance(error, (OSError, ProcessingCancelled, AudioProcessingFailure)):
            raise
        raise AudioProcessingFailure(str(error)) from error
    source_info, rate = None, None
    prepared = work / "channels.wav"
    output = work / "processed.wav"
    def notify(name):
        if stage:
            stage(name)
    first = applied = prepared_info = None
    failure_category = "silent_or_invalid"
    candidates, tier_analyses = [], []
    diagnostics = {"processing_identity": identity, "settings": settings, "accepted": False,
        "source_specification": source_info, "dual_mono": False, "lra_parameter": 50,
        "candidates": candidates, "tier_analyses": tier_analyses, "boundary_extension_frames": 0}

    def save(candidate=None):
        diagnostics.update(first_pass=first, second_pass=applied, prepared_specification=prepared_info)
        if candidate:
            diagnostics.update(final=candidate.get("final"), crosscheck=candidate.get("crosscheck"),
                specification=candidate.get("specification"), processing_mode=candidate["mode"],
                processing_summary=candidate["strength"])
        write_json(work / "measurement.json", diagnostics)

    def encode(name, filters, mode, strength, tolerance):
        path = work / (name + ".wav")
        candidate = {"name": name, "mode": mode, "path": str(path), "input_path": str(prepared),
            "filters": filters, "strength": strength, "accepted": False}
        candidates.append(candidate)
        _run(ffmpeg, ["-i", str(prepared), "-af", filters, "-ar", str(rate),
            "-ac", str(settings["channels"]), "-c:a", encoding, str(path)], work, name, cancelled)
        candidate.update(_verify_candidate(path, work, name, settings, prepared_info, ffmpeg, cancelled, policy, tolerance=tolerance))
        save(candidate)
        return candidate

    def finish(candidate):
        if cancelled and cancelled():
            raise ProcessingCancelled("音频处理已取消")
        shutil.copyfile(candidate["path"], output)
        info = candidate["specification"]
        final = candidate["final"]
        diagnostics.update(integrated_lufs=final["input_i"], true_peak_dbtp=final["input_tp"],
            sample_peak_dbfs=info["sample_peak_dbfs"], accepted=True,
            normalization_type=applied.get("normalization_type") if candidate["mode"].startswith("loudnorm_") else candidate["mode"])
        save(candidate)
        return {"path": str(output), "sha256": file_hash(output), "measurement": diagnostics, **info}

    try:
        source_info = _processing_source(source, cancelled)
        rate = settings["sample_rate"] or source_info["sample_rate"]
        diagnostics["source_specification"] = source_info
        notify("声道处理")
        # Both analysis and application consume the same frozen final-channel
        # float source, with resampling performed before any loudness operation.
        _prepare_signal(source, source_info, prepared, settings, rate, ffmpeg, work, cancelled)
        window_peaks = [] if automatic_prepare else None
        prepared_info = _float_info(prepared, cancelled, reuse_bytes=automatic_prepare, window_peaks=window_peaks)
        if prepared_info["sample_rate"] != rate or prepared_info["channels"] != settings["channels"]:
            raise ValueError("冻结编辑源的采样率或声道与设置不一致")
        diagnostics["prepared_sha256"] = file_hash(prepared)
        failure_category = "processing_error"
        if automatic_prepare:
            from .audio_loudness_match import match_prepared
            return match_prepared(prepared, prepared_info, window_peaks, work, ffmpeg, settings,
                                  diagnostics, cancelled, notify)
        timeline = _timeline_filter(prepared_info)
        if not settings["loudness_enabled"]:
            notify("PCM%d 编码" % (WIDTHS[encoding] * 8))
            candidate = encode("03_encode", timeline, "disabled", {"compression_tier": None, "gain_db": 0.}, settings["tolerance_lu"])
            return finish(candidate)

        notify("响度分析")
        null = "NUL" if os.name == "nt" else "/dev/null"
        first = _measurement(_run(ffmpeg, ["-i", str(prepared), "-af", _filter(settings),
            "-f", "null", null], work, "02_analysis", cancelled), validated_signal=True)
        notify("响度处理")
        legacy_path = work / "03_normalize.wav"
        legacy_filter = _filter(settings, first) + "," + timeline
        applied = _measurement(_run(ffmpeg, ["-i", str(prepared), "-af", legacy_filter,
            "-ar", str(rate), "-ac", str(settings["channels"]), "-c:a", encoding, str(legacy_path)],
            work, "03_normalize", cancelled), validated_signal=True)
        candidate = {"name": "03_normalize", "mode": "loudnorm_" + str(applied.get("normalization_type", "unknown")),
            "path": str(legacy_path), "input_path": str(prepared), "filters": legacy_filter,
            "strength": {"compression_tier": None, "loudnorm_mode": applied.get("normalization_type")}, "accepted": False}
        candidates.append(candidate)
        notify("最终文件校验")
        candidate.update(_verify_candidate(legacy_path, work, "04", settings, prepared_info, ffmpeg, cancelled, policy,
            tolerance=settings["tolerance_lu"]))
        save(candidate)
        if candidate["accepted"]:
            return finish(candidate)

        internal_tolerance = min(policy["correction"]["internal_tolerance_lu"], settings["tolerance_lu"])
        gain = settings["target_lufs"] - first["input_i"]
        if gain <= policy["guards"]["max_gain_db"] and first["input_tp"] + gain <= settings["max_true_peak_dbtp"] - policy["linear"]["predicted_peak_margin_db"]:
            notify("线性响度修正")
            candidate = encode("05_linear", _gain_filter(gain, prepared_info) + "," + timeline, "linear_gain",
                {"compression_tier": None, "gain_db": gain, "predicted_true_peak_dbtp": first["input_tp"] + gain}, internal_tolerance)
            if candidate["accepted"]:
                return finish(candidate)

        for tier in policy["tiers"]:
            tier_name = tier["name"]
            notify("瞬态处理：" + {"mild": "轻度", "medium": "中度", "strong": "最高档"}[tier_name])
            threshold_db = first["input_tp"] - tier["threshold_below_source_tp_db"]
            threshold = 10 ** (threshold_db / 20)
            analysis = {"tier": tier_name, "threshold_dbfs": threshold_db, "threshold_linear": threshold,
                "ratio": tier["ratio"], "input_path": str(prepared), "max_candidates": tier["max_candidates"]}
            tier_analyses.append(analysis)
            if not policy["guards"]["minimum_compressor_threshold"] <= threshold <= policy["guards"]["maximum_compressor_threshold"]:
                analysis["failure_reason"] = "相对源真峰值的压缩阈值超出 FFmpeg 支持范围"
                save(candidate)
                continue
            compressor = _compressor_filter(threshold, tier, policy)
            compressed_path = work / ("06_" + tier_name + "_analysis.wav")
            _run(ffmpeg, ["-i", str(prepared), "-af", compressor + "," + timeline, "-ar", str(rate),
                "-ac", str(settings["channels"]), "-c:a", prepared_info["encoding"], str(compressed_path)],
                work, "06_" + tier_name + "_compress", cancelled)
            compressed_info = _float_info(compressed_path, cancelled)
            if any(compressed_info[key] != prepared_info[key] for key in ("sample_rate", "channels", "frames")):
                raise ValueError("压缩分析改变了冻结编辑源的帧数或规格")
            compressed = _measurement(_run(ffmpeg, ["-i", str(compressed_path), "-af", _filter(settings),
                "-f", "null", null], work, "06_" + tier_name + "_measure", cancelled), validated_signal=True)
            analysis.update(filters=compressor, specification=compressed_info, measurement=compressed)
            initial_gain = settings["target_lufs"] - compressed["input_i"]
            gain, cumulative = initial_gain, 0.
            margin = policy["limiter"]["initial_margin_db"]
            for number in range(1, tier["max_candidates"] + 1):
                notify("响度修正：%s 第%d/%d次" % (tier_name, number, tier["max_candidates"]))
                limit_db = settings["max_true_peak_dbtp"] - margin
                predicted_limiter = max(0., compressed["input_tp"] + gain - limit_db)
                predicted_total = max(0., first["input_tp"] - compressed["input_tp"]) + predicted_limiter
                strength = {"compression_tier": tier_name, "threshold_dbfs": threshold_db,
                    "threshold_below_source_tp_db": tier["threshold_below_source_tp_db"], "ratio": tier["ratio"],
                    "compressor": copy.deepcopy(policy["compression"]), "gain_db": gain,
                    "initial_gain_db": initial_gain, "cumulative_gain_correction_db": cumulative,
                    "internal_true_peak_margin_db": margin, "limiter_ceiling_dbfs": limit_db,
                    "oversample_factor": policy["limiter"]["oversample_factor"],
                    "limiter": copy.deepcopy(policy["limiter"]), "candidate_number": number,
                    "max_candidates": tier["max_candidates"],
                    "predicted_limiter_peak_reduction_db": predicted_limiter,
                    "predicted_total_peak_reduction_db": predicted_total,
                    "prediction_note": "由独立最大真峰值和增益估算，非逐样本实际增益衰减"}
                guard_reason = None
                if gain > policy["guards"]["max_gain_db"]:
                    guard_reason = "总增益超过 %.1f dB 上限" % policy["guards"]["max_gain_db"]
                elif predicted_limiter > policy["guards"]["max_predicted_limiter_reduction_db"]:
                    guard_reason = "预测限制阶段峰值衰减超过 %.1f dB 上限" % policy["guards"]["max_predicted_limiter_reduction_db"]
                elif predicted_total > policy["guards"]["max_predicted_total_peak_reduction_db"]:
                    guard_reason = "预测总峰值衰减超过 %.1f dB 上限" % policy["guards"]["max_predicted_total_peak_reduction_db"]
                if guard_reason:
                    analysis.update(failure_reason=guard_reason, stopped_strength=strength)
                    break
                filters = _dynamics_filter(compressor, gain, limit_db, prepared_info, policy)
                name = "07_%s_%02d" % (tier_name, number)
                candidate = encode(name, filters, "compressed_" + tier_name, strength, internal_tolerance)
                if candidate["accepted"]:
                    return finish(candidate)
                if number == tier["max_candidates"]:
                    analysis["failure_reason"] = "已达到本档编码候选次数上限"
                    break
                final, crosscheck = candidate["final"], candidate["crosscheck"]
                measured_peak = final["input_tp"] if crosscheck is None else max(final["input_tp"], crosscheck["true_peak_dbtp"])
                peak_excess = measured_peak - settings["max_true_peak_dbtp"]
                changed = False
                if peak_excess > 0:
                    next_margin = margin + max(policy["limiter"]["margin_increment_min_db"], peak_excess + policy["limiter"]["excess_padding_db"])
                    if next_margin > policy["limiter"]["max_margin_db"] + 1e-9:
                        analysis["failure_reason"] = "真峰值仍超限，所需内部余量超过 %.1f dB 上限" % policy["limiter"]["max_margin_db"]
                        break
                    margin = min(next_margin, policy["limiter"]["max_margin_db"])
                    changed = True
                error = settings["target_lufs"] - final["input_i"]
                if abs(error) > internal_tolerance + 1e-9:
                    step = max(-policy["correction"]["max_step_db"], min(policy["correction"]["max_step_db"], error))
                    if cumulative + abs(step) > policy["correction"]["max_cumulative_db"] + 1e-9:
                        analysis["failure_reason"] = "响度累计修正超过 %.1f dB 上限" % policy["correction"]["max_cumulative_db"]
                        break
                    gain += step
                    cumulative += abs(step)
                    changed = True
                if not changed:
                    analysis["failure_reason"] = ("测量未达标，当前有限修正不能稳定改善" if crosscheck is None
                        else "交叉测量未达标，当前有限修正不能稳定改善")
                    break
            save(candidate)
        reasons = [analysis.get("failure_reason", "本档未达标") for analysis in tier_analyses]
        final = candidate["final"]
        raise AudioProcessingFailure("未达到导出标准：实际 %.2f LUFS（目标 %.2f±%.2f LU），真峰值 %.2f dBTP（上限 %.2f）；有限处理已停止：%s" % (
            final["input_i"], settings["target_lufs"], settings["tolerance_lu"], final["input_tp"], settings["max_true_peak_dbtp"], "；".join(reasons)),
            category="target_unmet", details={"final": final, "crosscheck": candidate.get("crosscheck"),
                "settings": settings, "reasons": reasons, "prepared_specification": prepared_info})
    except (ValueError, OSError) as error:
        failure = error if isinstance(error, (OSError, ProcessingCancelled, AudioProcessingFailure)) else AudioProcessingFailure(
            str(error), category=failure_category, details={"prepared_specification": prepared_info,
                "source_specification": source_info})
        diagnostics["accepted"] = False
        diagnostics["failure_reason"] = str(error)
        if isinstance(failure, AudioProcessingFailure):
            # Preserve the verified range for a persisted remedy's duration
            # display. Duration never establishes recovery eligibility.
            failure.details.setdefault("source_specification", _finite_json(source_info))
            failure.details.setdefault("prepared_specification", _finite_json(prepared_info))
            diagnostics.update(failure_category=failure.category, remediable=failure.remediable,
                failure_details=failure.details)
        elif isinstance(failure, OSError):
            diagnostics.update(failure_category="processing_error", remediable=False)
        # Diagnostic I/O is not allowed to convert a failed/cancelled task into
        # an accepted result, or hide its original error when storage fails.
        try:
            save(candidates[-1] if candidates else None)
        except (ValueError, OSError):
            pass
        if failure is error:
            raise
        raise failure from error
