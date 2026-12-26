"""Programme gain, selective crest control and true-peak protection at track intake."""
import math
import os
import re

from .audio_io import file_hash
from .audio_processing import (AudioProcessingFailure, _filter, _loudnorm_values,
                               _run, _timeline_filter, pcm_info)
from .storage import write_json


MATCH_POLICY = {
    "gate_seconds": .4, "limiter_budget_db": 2.,
    "unmatched_short_action": "preserve",
    "quiet_peak_dbtp": -60.,
    "peak_margin_db": .15, "transient_window_ms": 10., "max_transient_fraction": .15,
    "oversampling": 4, "lookahead_ms": 5., "release_ms": 50.,
    "max_shortfall_lu": 3., "rescue_ratio": 2.5, "rescue_attack_ms": .35,
    "rescue_release_ms": 30., "rescue_knee": 1.5, "rescue_limiter_release_ms": 25.,
}


class _UnmatchedLoudness(AudioProcessingFailure):
    """The signal was decoded, but its loudness or peak target could not be verified."""


def _measure(path, info, ffmpeg, work, name, settings, cancelled):
    def scan(filters, label):
        log = _run(ffmpeg, ["-i", str(path), "-af", filters, "-f", "null", os.devnull],
                   work, label, cancelled)
        return _loudnorm_values(log)

    def number(value):
        value = float(value)
        return value if math.isfinite(value) else None

    analysis = _filter(settings)
    raw = scan(analysis, name)
    loudness, peak = number(raw["input_i"]), number(raw["input_tp"])
    method = "measured" if loudness is not None else "unavailable"
    gate = math.ceil(info["sample_rate"] * MATCH_POLICY["gate_seconds"])
    if loudness is None and info["frames"] < gate:
        # Analyse one K-weighted gate and undo dilution by its silence. The
        # estimate never changes the rendered audio, timeline or true-peak scan.
        padded = scan("apad=whole_len=%d,atrim=end_sample=%d,%s" % (gate, gate, analysis),
                      name + "_short_estimate")
        gate_lufs = number(padded["input_i"])
        if gate_lufs is not None:
            loudness = gate_lufs + 10 * math.log10(gate / info["frames"])
            method = "estimated"
    result = {"integrated_lufs": loudness, "loudness_method": method, "true_peak_dbtp": peak}
    if peak is None and (settings["loudness_enabled"] or info["frames"] >= gate):
        raise _UnmatchedLoudness("有效音频未能测得有限真峰值，无法确定安全增益",
                                 category="valid_unmeasurable_loudness", details={"measurement": result})
    return result


def _limited_render(prepared, out, gain, linear_ceiling, info, ffmpeg, work, cancelled,
                    *, encoding, rescue=False, trim_db=0.):
    policy = MATCH_POLICY
    # Compare the actual, delay-compensated envelopes on the same oversampled
    # timeline. Stereo uses its loudest channel at every sample on both sides.
    peak_expr = "abs(val(0))" if info["channels"] == 1 else "max(abs(val(0)),abs(val(1)))"
    envelope = "aeval='%s':c=mono,aformat=channel_layouts=mono" % peak_expr
    timeline = _timeline_filter(info)
    if trim_db:
        timeline += ",volume=%.8fdB:precision=double" % -trim_db
    graph = (
        "[0:a]volume=%.8fdB:precision=double,aresample=%d,asplit[before][in];"
        "[in]alimiter=limit=%.10f:attack=%s:release=%s:level=0:latency=1:asc=0,"
        "asplit[audio][after];[before]%s[x];[after]%s[y];"
        "[x][y]join=inputs=2:channel_layout=stereo:map=0.0-FL|1.0-FR,"
        "aeval='if(gt(val(0),0.0001),min(1,val(1)/val(0)),1)':c=mono,"
        "astats=measure_perchannel=none:measure_overall=Min_level,anullsink;"
        "[audio]%s[out]"
    ) % (gain, info["sample_rate"] * policy["oversampling"], linear_ceiling,
         policy["lookahead_ms"], policy["rescue_limiter_release_ms"] if rescue else policy["release_ms"],
         envelope, envelope, timeline)
    label = "07_final_limiter" if rescue else "03_transient_limit"
    log = _run(ffmpeg, ["-i", str(prepared), "-filter_complex", graph, "-map", "[out]",
                        "-c:a", encoding, str(out)], work, label + ("_trim" if trim_db else ""), cancelled)
    ratio = re.search(r"Min level:\s*([\d.]+)", log)
    if not ratio or not 0 < float(ratio.group(1)) <= 1:
        raise AudioProcessingFailure("前瞻限制器没有返回可核对的增益包络")
    return -20 * math.log10(float(ratio.group(1)))


def _rescue_gain(prepared, source, info, ffmpeg, work, settings, cancelled, diagnostics):
    """Shape the high-level excursions of the untouched float source once.

    Measuring that float intermediate accounts for the actual gain envelope
    before choosing makeup. No prior limiter output feeds this branch.
    """
    policy = MATCH_POLICY
    target = settings["target_lufs"]
    safe_peak = settings["max_true_peak_dbtp"] - policy["peak_margin_db"]
    ratio = policy["rescue_ratio"]
    peak = source["true_peak_dbtp"]
    # Set the soft knee only as far below the peak as the requested programme
    # gain needs. The limiter catches residual overshoots after the attack.
    extra = max(0., peak + target - source["integrated_lufs"] - safe_peak)
    # Reference the knee to the actual signal peak, independently of the
    # recording level. Undo this detector scaling before measuring makeup.
    threshold = max(.000976563, 10 ** (-extra / (1 - 1 / ratio) / 20))
    filters = ("volume=%.8fdB:precision=double,"
               "acompressor=threshold=%.10f:ratio=%s:knee=%s:attack=%s:release=%s:"
               "detection=peak:link=maximum:makeup=1,volume=%.8fdB:precision=double"
               % (-peak, threshold, ratio, policy["rescue_knee"], policy["rescue_attack_ms"],
                  policy["rescue_release_ms"], peak))
    controlled = work / "crest_control.wav"
    _run(ffmpeg, ["-i", str(prepared), "-af", filters, "-c:a", info["encoding"], str(controlled)],
         work, "05_crest_control", cancelled)
    measured = _measure(controlled, info, ffmpeg, work, "06_controlled_measure", settings, cancelled)
    level = measured["integrated_lufs"]
    if level is None:
        raise _UnmatchedLoudness("峰值控制后未能测得有效响度，已保留原音")
    gain = target - level
    diagnostics.update(crest_threshold_dbtp=peak + 20 * math.log10(threshold),
                       controlled_measurement=measured)
    return gain


def _check_render(output, info, settings, cancelled):
    spec = pcm_info(output, cancelled=cancelled)
    if spec["encoding"] != settings["encoding"] or any(
            info[k] != spec[k] for k in ("frames", "sample_rate", "channels")):
        raise AudioProcessingFailure("响度处理改变了音频帧数或目标规格，未入轨")
    return spec


def _measure_render(output, info, ffmpeg, work, settings, cancelled, label, correct_peak):
    """Use delivered integer PCM, including peaks reconstructed on downsampling."""
    spec = _check_render(output, info, settings, cancelled)
    final = _measure(output, spec, ffmpeg, work, label, settings, cancelled)
    ceiling = settings["max_true_peak_dbtp"]
    trim = 0.
    if settings["loudness_enabled"] and final["true_peak_dbtp"] > ceiling:
        trim = final["true_peak_dbtp"] - ceiling + MATCH_POLICY["peak_margin_db"]
        # Re-render from the float source. Never attenuate an already quantized candidate.
        correct_peak(trim)
        spec = _check_render(output, info, settings, cancelled)
        final = _measure(output, spec, ffmpeg, work, label + "_trimmed", settings, cancelled)
        if final["true_peak_dbtp"] > ceiling:
            raise _UnmatchedLoudness("最终音轨实测真峰值 %.2f dBTP，超过 %.2f dBTP，未入轨" %
                                         (final["true_peak_dbtp"], ceiling))
    return spec, final, trim


def _preserve_short(prepared, info, source, work, ffmpeg, diagnostics, cancelled):
    settings = diagnostics["settings"]
    # Convert the untouched prepared source; never commit an interim gain render.
    output = work / "processed.wav"
    _run(ffmpeg, ["-i", str(prepared), "-c:a", settings["encoding"], str(output)],
         work, "03_preserve_short", cancelled)
    spec = _check_render(output, info, settings, cancelled)
    diagnostics.update(input_measurement=source, prepared_specification=info, specification=spec,
                       accepted=True, target_met=False, integrated_lufs=None, true_peak_dbtp=None,
                       loudness_method="unavailable", integrated_loudness_status="unmeasurable",
                       sample_peak_dbfs=spec["sample_peak_dbfs"], applied_gain_db=0.,
                       max_limiter_reduction_db=0., processing_mode="preserved_short")
    write_json(work / "measurement.json", diagnostics)
    return {"path": str(output), "sha256": file_hash(output), "measurement": diagnostics, **spec}


def match_prepared(prepared, info, peaks, work, ffmpeg, settings, diagnostics, cancelled, notify):
    short = info["frames"] < math.ceil(info["sample_rate"] * MATCH_POLICY["gate_seconds"])
    source = None
    try:
        notify("响度分析")
        source = _measure(prepared, info, ffmpeg, work, "02_source", settings, cancelled)
        return _apply_match(prepared, info, peaks, work, ffmpeg, settings, diagnostics, cancelled,
                            notify, source, short)
    except _UnmatchedLoudness as exc:
        if not short or not settings["loudness_enabled"]:
            raise
        diagnostics["normalization_skipped_reason"] = str(exc)
        return _preserve_short(prepared, info, source or exc.details.get("measurement"),
                               work, ffmpeg, diagnostics, cancelled)


def _target_met(measured_lufs, target_lufs):
    """Intake feedback only. The rendering policy does not depend on this verdict."""
    return measured_lufs is not None and abs(measured_lufs - target_lufs) <= 3.0


def _apply_match(prepared, info, peaks, work, ffmpeg, settings, diagnostics, cancelled, notify,
                 source, short):
    policy = MATCH_POLICY
    target = settings["target_lufs"]
    ceiling = settings["max_true_peak_dbtp"]
    active = settings["loudness_enabled"]
    loudness = source["integrated_lufs"]
    peak = source["true_peak_dbtp"]
    # Explicit intentional silence is handled by the existing source binding.
    # Preserve ungated, near-silent backgrounds without gain. A finite speech
    # measurement uses the same limits regardless of its recording level.
    quiet = not short and loudness is None and peak <= policy["quiet_peak_dbtp"]
    if active and loudness is None and not quiet:
        raise _UnmatchedLoudness("原音综合响度不可测，已保留原音，可手动调整",
                                 category="valid_unmeasurable_loudness",
                                 details={"input_measurement": source, "prepared_specification": info})
    gain = target - loudness if loudness is not None and active else 0.
    transient_fraction, limited, reduction = 0., False, 0.
    safe_peak = ceiling - policy["peak_margin_db"]
    if active and peak + gain > ceiling:
        # Missing loudness permits attenuation for safety, never amplification.
        gain = min(gain, safe_peak + policy["limiter_budget_db"] - peak)
        threshold = max(peaks) * 10 ** ((safe_peak - peak - gain) / 20.)
        transient_fraction = sum(p > threshold for p in peaks) / len(peaks)
        limited = (loudness is not None and peak + gain > safe_peak and
                   0 < transient_fraction <= policy["max_transient_fraction"])
        if not limited:
            gain = min(gain, safe_peak - peak)
    output = work / "processed.wav"
    floor = target - policy["max_shortfall_lu"]
    eligible = active and loudness is not None
    rescue = eligible and loudness + gain < floor
    notify("整段增益与真峰值保护")

    def render(trim=0.):
        if limited or rescue:
            return _limited_render(work / "crest_control.wav" if rescue else prepared, output,
                gain, 10 ** (safe_peak / 20), info, ffmpeg, work, cancelled,
                encoding=settings["encoding"], rescue=rescue, trim_db=trim)
        _run(ffmpeg, ["-i", str(prepared), "-af", "volume=%.8fdB:precision=double" % (gain - trim),
                      "-c:a", settings["encoding"], str(output)], work,
             "03_fixed_gain_trim" if trim else "03_fixed_gain", cancelled)

    if limited and not rescue:
        reduction = render()
        if reduction > policy["limiter_budget_db"] + .01:
            # The actual envelope governs this limit. Discard the limited
            # render and choose less constant gain on the original signal.
            diagnostics["discarded_limiter_reduction_db"] = reduction
            limited, reduction = False, 0.
            gain = safe_peak - peak
    if not limited and not rescue:
        render()
    if rescue:
        notify("平滑控制瞬态峰值")
        gain = _rescue_gain(prepared, source, info, ffmpeg, work, settings, cancelled, diagnostics)
        reduction = render()
    notify("测量当前音轨")
    # Measure the chosen render. A LUFS miss is diagnostic, never a request
    # to render again or replace this validated PCM with the original.
    spec, final, trim = _measure_render(output, info, ffmpeg, work, settings, cancelled,
                                        "08_output" if rescue else "04_output", render)
    gain -= trim
    value = final["integrated_lufs"]
    met = _target_met(value, target)
    mode = "transient_limiter" if limited else ("fixed_gain" if active else "disabled")
    if rescue:
        mode = "crest_control_limiter"
    status = "met" if met else "target_unmet"
    if value is None and (quiet or not active):
        status = "unmeasurable"
    diagnostics.update(final, input_measurement=source, prepared_specification=info, specification=spec,
                       accepted=True, target_met=met, sample_peak_dbfs=spec["sample_peak_dbfs"],
                       integrated_loudness_status=status,
                       processing_mode=mode, applied_gain_db=gain, max_limiter_reduction_db=reduction,
                       limited_window_fraction=transient_fraction, quiet_signal_preserved=quiet)
    write_json(work / "measurement.json", diagnostics)
    return {"path": str(output), "sha256": file_hash(output), "measurement": diagnostics, **spec}
