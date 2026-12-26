"""Auditable manual gain previews, using the existing FFmpeg task machinery.

This path may preview a verified non-silent clip whose integrated loudness is
unavailable. Publication still needs the caller's explicit exception decision.
It preserves the requested pre-limiter gain. Optional, explicitly selected
lookahead limiting is verified by final true-peak scans; the sample limiter is
not itself claimed to be a true-peak guarantee. The source never changes.
"""
import copy
import math
import os
import re
import shutil
from pathlib import Path

from .audio_processing import (AudioProcessingFailure, ProcessingCancelled,
    _filter, _finite_json, _float_info, _loudnorm_values, _run, _timeline_filter,
    _float_encoding, _prepare_signal, _processing_source, pcm_info, processing_settings)
from .pcm_wav import WIDTHS
from .storage import write_json
from .audio_io import file_hash


_MANUAL_IDENTITY = {"algorithm_id": "manual-selected-gain-limiter-v2", "policy": {
    "measurement": {"primary_filter": "loudnorm", "dual_mono": False, "lra_parameter": 50,
        "crosscheck_filter": "ebur128=peak=true:dualmono=false:framelog=quiet",
        "true_peak_selection": "maximum_finite_loudnorm_and_ebur128_input_peak",
        "integrated_loudness": "loudnorm_input_i_only; nonfinite_is_json_null",
        "ebur128_integrated_loudness": "crosscheck_only; never_replace_unmeasurable_primary"},
    "source": {"prepared_encoding": "pcm_f32le", "final_encoding": "pcm_s16le",
        "final_frame_count": "prepared_source", "boundary_extension_frames": 0,
        "every_candidate_input": "prepared_source", "final_channels_and_rate_before_measurement": True},
    "gain": {"minimum_requested_db": -18., "maximum_requested_db": 18.,
        "filter": "volume", "precision": "double", "application": "exact_requested_pre_limiter_gain",
        "compression": False, "automatic_gain_reduction": False},
    "limiter": {"opt_in": True, "oversample_factor": 4, "resampler": "swr",
        "attack_ms": 1., "release_ms": 3., "level_in": 1., "level_out": 1.,
        "level": False, "latency": True, "asc": False,
        "guarantee": "final_encoded_file_true_peak_scan_only",
        "reduction_measurement": "not_available; predicted_ceiling_excess_is_not_actual_reduction"},
    "peak_protection": {"initial_margin_db": .3, "max_margin_db": .8,
        "max_candidates": 3, "margin_increment_min_db": .1, "excess_padding_db": .05,
        "acceptance": "both_final_true_peak_scans_at_or_below_user_limit"},
    "acceptance": {"preview": "complete_non_silent_pcm%d_matching_prepared_spec_and_true_peak_safe",
        "target_met": "primary_and_crosscheck_loudness_within_user_tolerance_and_true_peak_safe",
        "publication": "caller_requires_individual_exception_confirmation_when_target_not_met"}
}}


def manual_identity(*, encoding="pcm_s16le"):
    """A caller-owned identity, frozen into manual jobs and cache fingerprints."""
    identity = copy.deepcopy(_MANUAL_IDENTITY)
    policy = identity["policy"]
    policy["source"].update(prepared_encoding=_float_encoding(encoding), final_encoding=encoding)
    policy["acceptance"]["preview"] %= 8 * WIDTHS[encoding]
    return identity


def _manual_policy(frozen, encoding):
    identity = manual_identity(encoding=encoding)
    if frozen is not None and frozen != identity:
        raise AudioProcessingFailure("手动处理算法或参数已更新，请重新提交音频处理任务")
    return identity


def _parameters(value):
    if not isinstance(value, dict) or "gain_db" not in value or isinstance(value["gain_db"], bool):
        raise AudioProcessingFailure("手动处理需要有限的增益参数 gain_db")
    try:
        gain = float(value["gain_db"])
    except (TypeError, ValueError):
        raise AudioProcessingFailure("手动增益必须是有限数值")
    if not math.isfinite(gain) or not -18. <= gain <= 18.:
        raise AudioProcessingFailure("手动增益应在 −18 至 +18 dB，且必须是有限数值")
    limiter = value.get("limiter_enabled", False)
    if not isinstance(limiter, bool):
        raise AudioProcessingFailure("峰值限制开关必须为布尔值")
    return {"gain_db": gain, "limiter_enabled": limiter}


def _manual_loudnorm(log):
    raw = _loudnorm_values(log)
    result = _finite_json(raw)
    for key in ("input_i", "input_tp", "input_lra", "input_thresh"):
        try:
            number = float(raw[key])
        except (KeyError, ValueError, TypeError):
            raise AudioProcessingFailure("音频测量不完整：" + key, details={"measurement_field": key})
        result[key] = number if math.isfinite(number) else None
    # FFmpeg's output_* fields describe the loudnorm filter's processed stream,
    # not this input scan. Preserve their diagnostics, including unavailable I.
    for key in ("output_i", "output_tp", "output_lra", "output_thresh", "target_offset"):
        if key in raw:
            try:
                number = float(raw[key])
            except (ValueError, TypeError):
                continue
            result[key] = number if math.isfinite(number) else None
    return result


def _manual_crosscheck(log):
    summary = log.rsplit("Summary:", 1)
    if len(summary) != 2:
        raise AudioProcessingFailure("FFmpeg 未返回 ebur128 真峰值交叉测量摘要")
    integrated = re.search(r"Integrated loudness:\s*I:\s*([-+\w.]+)\s*LUFS", summary[1])
    peak = re.search(r"True peak:\s*Peak:\s*([-+\w.]+)\s*dBFS", summary[1])
    if not integrated or not peak:
        raise AudioProcessingFailure("ebur128 交叉测量不完整")
    try:
        integrated_value, peak_value = float(integrated.group(1)), float(peak.group(1))
    except ValueError:
        raise AudioProcessingFailure("ebur128 交叉测量值无效")
    if not math.isfinite(peak_value):
        raise AudioProcessingFailure("ebur128 未得到有限真峰值")
    return {"integrated_lufs": integrated_value if math.isfinite(integrated_value) else None,
        "true_peak_dbtp": peak_value, "dual_mono": False, "summary_precision_decimal_places": 1}


def _scan(path, work, prefix, settings, ffmpeg, cancelled, policy, *, combined=False):
    null = "NUL" if os.name == "nt" else "/dev/null"
    primary_filter = _filter(settings)
    crosscheck_filter = policy["measurement"]["crosscheck_filter"]
    if combined:
        # Separate output filtergraphs each receive the decoded input, never one another's output.
        crosscheck_log = _run(ffmpeg, ["-i", str(path),
            "-map", "0:a:0", "-af", primary_filter, "-f", "null", null,
            "-map", "0:a:0", "-af", crosscheck_filter, "-f", "null", null],
            work, prefix + "_verify_crosscheck", cancelled)
        primary = _manual_loudnorm(crosscheck_log)
    else:
        primary = _manual_loudnorm(_run(ffmpeg, ["-i", str(path), "-af", primary_filter,
            "-f", "null", null], work, prefix + "_verify", cancelled))
        crosscheck_log = _run(ffmpeg, ["-i", str(path), "-af", crosscheck_filter,
            "-f", "null", null], work, prefix + "_crosscheck", cancelled)
    crosscheck = _manual_crosscheck(crosscheck_log)
    peaks = [crosscheck["true_peak_dbtp"]]
    if primary["input_tp"] is not None:
        peaks.append(primary["input_tp"])
    true_peak = max(peaks)
    if primary["input_i"] is None:
        # ebur128 can emit its -70 LUFS floor when the signal is shorter than its
        # integration window. This is not a substitute for a missing loudnorm I.
        crosscheck["integrated_lufs"] = None
        crosscheck["integrated_loudness_status"] = "unmeasurable"
    else:
        crosscheck["loudness_difference_lu"] = (None if crosscheck["integrated_lufs"] is None else
            round(crosscheck["integrated_lufs"] - primary["input_i"], 4))
    crosscheck["true_peak_difference_db"] = (None if primary["input_tp"] is None else
        round(crosscheck["true_peak_dbtp"] - primary["input_tp"], 4))
    return {"final": primary, "crosscheck": crosscheck, "true_peak_dbtp": true_peak,
        "integrated_lufs": primary["input_i"]}


def _manual_filter(gain, limiter_enabled, margin, settings, prepared_info, policy):
    """Keep volume before the opt-in limiter; never adjust the chosen gain."""
    filters = ["volume=%.10fdB:precision=double" % gain]
    parameters = None
    if limiter_enabled:
        options = policy["limiter"]
        ceiling_db = settings["max_true_peak_dbtp"] - margin
        ceiling = 10 ** (ceiling_db / 20.)
        parameters = dict(options, internal_margin_db=margin,
            limiter_ceiling_dbfs=ceiling_db, limiter_ceiling_linear=ceiling)
        filters.extend([
            "aresample=%d:resampler=%s" % (
                prepared_info["sample_rate"] * options["oversample_factor"], options["resampler"]),
            "alimiter=limit=%.10f:attack=%s:release=%s:level_in=%s:level_out=%s:level=false:latency=true:asc=false" % (
                ceiling, options["attack_ms"], options["release_ms"], options["level_in"], options["level_out"]),
        ])
    filters.append(_timeline_filter(prepared_info))
    return ",".join(filters), parameters


def process_manual_audio(source, work_directory, settings, ffmpeg, *, manual_parameters,
                         cancelled=None, stage=None, processing_policy=None, combined_scans=False):
    """Apply a bounded requested gain from the same frozen final edit each time.

    ``accepted`` is a preview safety result; ``target_met`` is the independent
    ordinary export acceptance result. LUFS may be None only for verified audio.
    """
    try:
        settings = processing_settings(settings)
        identity = _manual_policy(processing_policy, settings["encoding"])
        parameters = _parameters(manual_parameters)
        source, ffmpeg, work = Path(source).resolve(), Path(ffmpeg).resolve(), Path(work_directory).resolve()
        if not ffmpeg.is_file():
            raise AudioProcessingFailure("缺少隔离音频处理 FFmpeg：" + str(ffmpeg))
        prepared, output = work / "channels.wav", work / "processed.wav"
        if source.parent == work:
            raise AudioProcessingFailure("手动处理必须使用独立工作目录以保留冻结源音频")
        work.mkdir(parents=True, exist_ok=True)
    except (ValueError, OSError) as error:
        if isinstance(error, (OSError, ProcessingCancelled, AudioProcessingFailure)):
            raise
        raise AudioProcessingFailure(str(error)) from error
    policy = identity["policy"]
    requested_gain = parameters["gain_db"]
    limiter_enabled = parameters["limiter_enabled"]
    prepared_info = source_info = None
    candidates = []
    failure_category = "silent_or_invalid"
    diagnostics = {"processing_identity": identity, "settings": settings, "accepted": False,
        "target_met": False, "processing_mode": "manual_gain_limiter" if limiter_enabled else "manual_gain",
        "candidates": candidates,
        "manual_parameters": dict(parameters), "requested_gain_db": requested_gain,
        "input_gain_db": requested_gain, "limiter_enabled": limiter_enabled,
        "dual_mono": False, "lra_parameter": 50, "boundary_extension_frames": 0}

    def notify(name):
        if stage:
            stage(name)

    def save():
        write_json(work / "measurement.json", _finite_json(diagnostics))

    try:
        if cancelled and cancelled():
            raise ProcessingCancelled("音频处理已取消")
        source_info = _processing_source(source, cancelled)
        diagnostics["source_specification"] = source_info
        source_sha = file_hash(source)
        diagnostics["source_sha256"] = source_sha
        rate = settings["sample_rate"] or source_info["sample_rate"]
        notify("手动处理：声道与采样率")
        _prepare_signal(source, source_info, prepared, settings, rate, ffmpeg, work, cancelled)
        prepared_info = _float_info(prepared, cancelled)
        if prepared_info["sample_rate"] != rate or prepared_info["channels"] != settings["channels"]:
            raise AudioProcessingFailure("冻结编辑源的采样率或声道与设置不一致")
        if "frames" in source_info and rate == source_info["sample_rate"] and prepared_info["frames"] != source_info["frames"]:
            raise AudioProcessingFailure("冻结编辑源未完整解码原始帧范围", category="silent_or_invalid")
        diagnostics.update(prepared_specification=prepared_info, prepared_sha256=file_hash(prepared))
        failure_category = "processing_error"
        notify("手动处理：源真峰值测量")
        source_scan = _scan(prepared, work, "02_source", settings, ffmpeg, cancelled, policy,
                            combined=combined_scans)
        diagnostics["first_pass"] = source_scan
        predicted_peak = source_scan["true_peak_dbtp"] + requested_gain
        diagnostics.update(source_true_peak_dbtp=source_scan["true_peak_dbtp"],
            predicted_input_true_peak_dbtp=predicted_peak)

        def limiter_required(final_peak=None):
            details = {"source_true_peak_dbtp": source_scan["true_peak_dbtp"],
                "requested_gain_db": requested_gain, "predicted_true_peak_dbtp": predicted_peak,
                "max_true_peak_dbtp": settings["max_true_peak_dbtp"],
                "final_true_peak_dbtp": final_peak, "limiter_enabled": False,
                "prepared_specification": prepared_info}
            return AudioProcessingFailure(
                "所选增益 %+.2f dB 在当前真峰值约束下不能直接导出；请明确启用峰值限制并试听，或调低所选增益" % requested_gain,
                category="limiter_required", details=details)

        # No extra safety margin is imposed on an otherwise safe direct gain.
        # The actual encoded file still has to pass both true-peak measurements.
        if not limiter_enabled and predicted_peak > settings["max_true_peak_dbtp"]:
            raise limiter_required()
        margin = policy["peak_protection"]["initial_margin_db"] if limiter_enabled else 0.
        max_candidates = policy["peak_protection"]["max_candidates"] if limiter_enabled else 1
        for number in range(1, max_candidates + 1):
            protected = limiter_enabled and predicted_peak > settings["max_true_peak_dbtp"] - margin
            reason = ("所选增益 %+.2f dB 保持在限制器前；峰值限制开启，最终编码后复测真峰值。"
                "限幅后动态变化不表示恒定实际增益，限制量未测得。" % requested_gain) if limiter_enabled else None
            actual_parameters = {"requested_gain_db": requested_gain,
                "input_gain_db": requested_gain, "limiter_enabled": limiter_enabled,
                "peak_limiting_active": protected, "peak_limiting_active_basis": "predicted_input_peak_exceeds_internal_ceiling",
                "peak_protection_reason": reason}
            diagnostics.update(actual_parameters, manual_parameters=dict(parameters),
                internal_true_peak_margin_db=margin)
            candidate_path = work / ("03_manual_%02d.wav" % number)
            filters, limiter_parameters = _manual_filter(requested_gain, limiter_enabled, margin,
                settings, prepared_info, policy)
            actual_parameters["limiter_parameters"] = limiter_parameters
            diagnostics["limiter_parameters"] = limiter_parameters
            candidate = {"name": "03_manual_%02d" % number, "candidate_number": number,
                "input_path": str(prepared), "path": str(candidate_path), "filters": filters,
                "input_gain_db": requested_gain, "requested_gain_db": requested_gain,
                "limiter_enabled": limiter_enabled, "limiter_parameters": limiter_parameters,
                "internal_true_peak_margin_db": margin, "accepted": False}
            candidates.append(candidate)
            notify("所选增益%s与真峰值校验：第%d/%d次" % (
                "、峰值限制" if limiter_enabled else "", number, max_candidates))
            _run(ffmpeg, ["-i", str(prepared), "-af", filters, "-ar", str(rate),
                "-ac", str(settings["channels"]), "-c:a", settings["encoding"], str(candidate_path)],
                work, candidate["name"], cancelled)
            info = pcm_info(candidate_path, cancelled=cancelled)
            if info["encoding"] != settings["encoding"] or any(
                    info[key] != prepared_info[key] for key in ("sample_rate", "channels", "frames")):
                raise AudioProcessingFailure("手动处理的最终 WAV 规格或帧数与冻结编辑源不一致")
            scan = _scan(candidate_path, work, "04_manual_%02d" % number, settings, ffmpeg, cancelled, policy,
                         combined=combined_scans)
            candidate.update(scan, specification=info)
            peak_excess = scan["true_peak_dbtp"] - settings["max_true_peak_dbtp"]
            candidate["accepted"] = peak_excess <= 0
            diagnostics.update(scan, specification=info, sample_peak_dbfs=info["sample_peak_dbfs"])
            save()
            if peak_excess <= 0:
                integrated = scan["integrated_lufs"]
                cross_i = scan["crosscheck"]["integrated_lufs"]
                target_met = (integrated is not None and cross_i is not None and
                    abs(integrated - settings["target_lufs"]) <= settings["tolerance_lu"] + 1e-9 and
                    abs(cross_i - settings["target_lufs"]) <= settings["tolerance_lu"] + 1e-9)
                status = "unmeasurable" if integrated is None else ("met" if target_met else "target_unmet")
                if cancelled and cancelled():
                    raise ProcessingCancelled("音频处理已取消")
                if file_hash(source) != source_sha:
                    raise AudioProcessingFailure("手动处理期间冻结编辑源已改变，请重新提交任务")
                shutil.copyfile(candidate_path, output)
                diagnostics.update(accepted=True, target_met=target_met, integrated_loudness_status=status,
                    loudness_method="unavailable" if integrated is None else "measured",
                    applied_gain_db=requested_gain, max_limiter_reduction_db=None if protected else 0.,
                    normalization_type=diagnostics["processing_mode"], processing_summary=dict(actual_parameters))
                save()
                return {"path": str(output), "sha256": file_hash(output), "measurement": _finite_json(diagnostics),
                    "manual_parameters": dict(parameters), **actual_parameters, **info}
            if not limiter_enabled:
                raise limiter_required(scan["true_peak_dbtp"])
            if number == max_candidates:
                break
            next_margin = margin + max(policy["peak_protection"]["margin_increment_min_db"],
                peak_excess + policy["peak_protection"]["excess_padding_db"])
            if next_margin > policy["peak_protection"]["max_margin_db"] + 1e-9:
                break
            margin = min(next_margin, policy["peak_protection"]["max_margin_db"])
        raise AudioProcessingFailure("手动处理的最终真峰值仍超过 %.2f dBTP 上限；有限安全修正已停止" %
            settings["max_true_peak_dbtp"], details={"true_peak_dbtp": diagnostics.get("true_peak_dbtp"),
                "settings": settings, "candidates": candidates})
    except (ValueError, OSError) as error:
        failure = error if isinstance(error, (OSError, ProcessingCancelled, AudioProcessingFailure)) else AudioProcessingFailure(
            str(error), category=failure_category, details={"source_specification": source_info,
                "prepared_specification": prepared_info})
        diagnostics.update(accepted=False, target_met=False, failure_reason=str(error))
        if isinstance(failure, AudioProcessingFailure):
            diagnostics.update(failure_category=failure.category, remediable=failure.remediable, failure_details=failure.details)
        elif isinstance(failure, OSError):
            diagnostics.update(failure_category="processing_error", remediable=False)
        try:
            save()
        except (ValueError, OSError):
            pass
        if failure is error:
            raise
        raise failure from error
