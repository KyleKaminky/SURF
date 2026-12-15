"""Project the Rust probe's report onto a bounded, metadata-only chat result."""

from __future__ import annotations

from typing import Any

from surf_analysis.activity import FOCUS_HZ
from surf_analysis.observations import identifier, integer, number, validate_observation

from .remote_frames import remote_evidence

# Built-in decoders can also return raw messages and arbitrary text. Keep
# environmental readings and identifiers only. None of these establishes identity.
FIELDS = {
    "model",
    "channel",
    "id",
    "battery_ok",
    "battery_mV",
    "mic",
    "temperature_C",
    "temperature_F",
    "humidity",
    "pressure_hPa",
    "pressure_kPa",
    "pressure_PSI",
    "rain_mm",
    "wind_avg_m_s",
    "wind_max_m_s",
    "wind_dir_deg",
}
MAX_COUNTER = 10**15
OBSERVATION_FIELDS = (
    "observation_id",
    "frequency_hz",
    "first_seen",
    "last_seen",
    "peak_power_dbfs",
    "mean_peak_power_dbfs",
    "mean_noise_floor_dbfs",
    "activity",
    "mean_bandwidth_hz",
    "detected_time_ms",
    "detection_count",
    "modulation_guess",
)


def _candidate(record: Any) -> dict[str, Any]:
    if not isinstance(record, dict) or not isinstance(record.get("model"), str):
        raise ValueError("Invalid decoder record")
    candidate = {}
    for key, value in record.items():
        if key not in FIELDS:
            continue
        if isinstance(value, str):
            if key not in {"model", "channel", "id", "mic"}:
                continue
            if len(value) > 64 or not value.isascii() or not value.isprintable():
                raise ValueError("Invalid decoder string")
        elif value is not None and not isinstance(value, bool):
            number(value, "decoder number", -(10**15), 10**15)
        candidate[key] = value
    return candidate


def _envelope(data: dict[str, Any]) -> dict[str, Any]:
    """Allow only bounded scalar summaries of a 500 ms window."""
    count = integer(data["pulse_count"], "pulse_count", 0, 8000)
    active = integer(data["active_us"], "active_us", count * 128, 500_000)
    span = integer(data["span_us"], "span_us", active, 500_000)
    result: dict[str, Any] = dict(
        contrast_db=number(data["contrast_db"], "contrast_db", 0, 200),
        pulse_count=count,
        active_us=active,
        span_us=span,
    )
    for key in ("pulse_p10_us", "pulse_median_us", "pulse_p90_us", "gap_median_us"):
        if count > int(key == "gap_median_us"):
            result[key] = integer(data[key], key, 64, span)
        elif data[key] is None:
            result[key] = None
        else:
            raise ValueError("Unexpected pulse statistic")
    if count and not result["pulse_p10_us"] <= result["pulse_median_us"] <= result["pulse_p90_us"]:
        raise ValueError("Invalid pulse distribution")
    return result


def _structure(data: dict[str, Any], lag: int | None) -> dict[str, Any]:
    result: dict[str, Any] = dict(
        peak_offset_hz=integer(data["peak_offset_hz"], "peak_offset_hz", -6000, 6000),
        peak_over_median_db=number(data["peak_over_median_db"], "peak_over_median_db", 0, 200),
        peak_change_db=number(data["peak_change_db"], "peak_change_db", -200, 200),
        lag_us=integer(data["lag_us"], "lag_us", 4096, 80_000),
        correlation=number(data["correlation"], "correlation", 0, 1),
        reference_correlation=number(data["reference_correlation"], "reference_correlation", 0, 1),
    )
    if lag is not None:
        tested = data["lag_test"]
        if integer(tested["lag_us"], "lag_us", 4096, 80_000) != lag:
            raise ValueError("Unexpected tested lag")
        result["lag_test"] = dict(
            lag_us=lag,
            correlation=number(tested["correlation"], "correlation", 0, result["correlation"]),
            reference_correlation=number(
                tested["reference_correlation"], "reference", 0, result["reference_correlation"]
            ),
        )
    return result


def _bandwidth(job: dict[str, Any]) -> int:
    if job.get("mode") == "focused":
        return 10_000 if job.get("narrow_filter") else 16_000
    return 40_000


def _window(window: Any, job: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(window, dict):
        raise ValueError("Unexpected decoder window")
    discovery = job.get("mode") == "discovery"
    focused = job.get("mode") == "focused"
    frequency_hz = (
        integer(window["target_hypothesis_hz"], "channel", job["start_freq_hz"], job["end_freq_hz"])
        if discovery
        else job["frequency_hz"]
    )
    if (
        window.get("target_hypothesis_hz") != frequency_hz
        or window.get("channel_bandwidth_hz") != _bandwidth(job)
        or window.get("channel_sample_rate_hz") != 125_000
    ):
        raise ValueError("Unexpected decoder window")
    start = integer(window["first_sample"], "first_sample", 0, MAX_COUNTER)
    if window["end_sample_exclusive"] != start + 4_000_000:
        raise ValueError("Unexpected decoder interval")
    result: dict[str, Any] = dict(
        frequency_hz=frequency_hz,
        first_sample=start,
        end_sample_exclusive=start + 4_000_000,
        start_offset_seconds=start / 8_000_000,
        duration_seconds=0.5,
    )
    if discovery or focused or job["source"] != "simulated":
        result["trigger_observation_id"] = integer(
            window["trigger_observation_id"], "trigger_observation_id", 1, MAX_COUNTER
        )
        result["trigger_sample"] = integer(
            window["trigger_sample"], "trigger_sample", start, start + 320_000
        )
        inspection = window["inspection"]
        guess = inspection["modulation_guess"]
        if guess not in ("UNKNOWN", "OOK_LIKE", "FSK_LIKE", "AM_LIKE", "FM_LIKE"):
            raise ValueError("Unexpected modulation guess")
        result["provisional_inspection"] = dict(
            modulation_guess=guess,
            decision_reason=identifier(inspection["decision_reason"]),
            amplitude_contrast=number(inspection["amplitude_contrast"], "contrast", 0, 10**12),
        )
        if job.get("fan_diagnostics"):
            result["remote"] = remote_evidence(window)
        if focused:
            result["trigger_frequency_hz"] = integer(
                window["trigger_frequency_hz"],
                "trigger_frequency_hz",
                frequency_hz - FOCUS_HZ,
                frequency_hz + FOCUS_HZ,
            )
            result["burst_envelope"] = _envelope(window["burst_envelope"])
            result["burst_structure"] = _structure(
                window["burst_structure"], job.get("check_lag_us")
            )
    decoder = window["decoder"]
    if not isinstance(decoder, dict) or decoder.get("engine") != "rtl_433":
        raise ValueError("Unexpected decoder")
    outcome = decoder["outcome"]
    if job.get("observe_only"):
        if outcome != "not_requested" or decoder["records"] != [] or decoder.get("worker_error"):
            raise ValueError("Unexpected decoder activity")
        return dict(result, outcome=outcome, candidate_fields=[])
    if outcome == "failed":
        error = identifier(decoder["worker_error"]["outcome"])
        return dict(result, outcome="failed", worker_error=error)
    records = decoder["records"]
    if (
        not isinstance(records, list)
        or len(records) > 12
        or decoder.get("worker_error") is not None
        or outcome != ("decoded_candidate" if records else "no_message")
    ):
        raise ValueError("Inconsistent decoder result")
    return dict(result, outcome=outcome, candidate_fields=[_candidate(r) for r in records])


def _rf_evidence(
    report: dict[str, Any], job: dict[str, Any], windows: list[dict[str, Any]]
) -> dict[str, Any]:
    capture = identifier(report["capture_id"])
    samples = integer(report["processed_samples"], "processed_samples", 0, MAX_COUNTER)
    if job.get("capture_id") != (capture if samples else None) or report[
        "sample_flow_verified"
    ] is not (samples > 0):
        raise ValueError("Unexpected capture")
    receiver = report["final_receiver_health"]
    discovery = job.get("mode") == "discovery"
    focused = job.get("mode") == "focused"
    simulated = job["source"] == "simulated"
    if simulated and receiver is not None:
        raise ValueError("Unexpected receiver in simulation")
    evidence: dict[str, Any] = {
        "capture_id": capture,
        "host_utc_anchor": number(report["host_utc_anchor"], "anchor", 0, 10**12),
        "processed_samples": samples,
        "sample_flow_verified": samples > 0,
        "sample_seconds": samples / 8_000_000,
        "capture_elapsed_seconds": number(report["capture_elapsed_seconds"], "elapsed", 0, 315),
        "final_receiver_health": None
        if simulated
        else {
            k: integer(receiver[k], k, 0, MAX_COUNTER)
            for k in (
                "received_samples",
                "dropped_samples",
                "invalid_transfers",
                "queue_high_water_blocks",
            )
        },
        "drop_accounting": "unavailable" if simulated else "host_queue_only",
    }
    for key in (
        "sample_discontinuities",
        "discarded_partial_windows",
        "skipped_triggers",
        "omitted_regions",
        "omitted_observation_updates",
    ):
        evidence[key] = integer(report[key], key, 0, MAX_COUNTER)
    for name in ("burst_threshold_db", "minimum_trigger_detections"):
        evidence[name] = number(report[name], name, 0, 100)
    if not simulated:
        for name in ("lna_gain_db", "vga_gain_db"):
            evidence[name] = number(report[name], name, 0, 100)
    if focused:
        if report["trigger_tolerance_hz"] != FOCUS_HZ or report["minimum_trigger_detections"] != 5:
            raise ValueError("Unexpected focus selection")
        evidence["trigger_tolerance_hz"] = FOCUS_HZ
    if discovery or focused:
        for name in ("track_capacity_evictions", "confirmed_tracks", "suppressed_tracks"):
            evidence[name] = integer(report[name], name, 0, MAX_COUNTER)
        selection = {
            name: integer(report["selection"][name], name, 0, MAX_COUNTER)
            for name in (
                "qualifying_tracks",
                "startup_skips",
                "sparse_skips",
                "repeated_channel_skips",
                "simultaneous_skips",
                "busy_or_full_skips",
            )
        }
        skipped = sum(v for k, v in selection.items() if k.endswith("_skips"))
        accepted = len(windows) + evidence["discarded_partial_windows"]
        if (
            skipped != evidence["skipped_triggers"]
            or accepted + skipped != selection["qualifying_tracks"]
        ):
            raise ValueError("Inconsistent window counts")
        evidence.update(
            selection=selection,
            selection_note=(
                "Up to 3 windows on one channel. Five hits within 40 ms, measured "
                "trigger within 5 kHz of the target. Repeats allowed."
                if focused
                else "At most 3 channels. A track needs 24 hits within 40 ms, a measured onset "
                "and more than 20 kHz separation from earlier selections. One active window."
            ),
        )
    if not isinstance(report["observations"], list) or len(report["observations"]) > 256:
        raise ValueError("Too many observations")
    observations = [
        validate_observation(
            {**o, "source": "simulated" if simulated else "hackrf", "capture_id": capture}
        )
        for o in report["observations"]
    ]
    triggers = {w.get("trigger_observation_id") for w in windows}
    by_id = {o["observation_id"]: o for o in observations}
    if len(by_id) != len(observations):
        raise ValueError("Duplicate observation IDs")
    for window in windows:
        if "trigger_sample" not in window:
            continue
        trigger = by_id.get(window["trigger_observation_id"])
        when = evidence["host_utc_anchor"] + window["trigger_sample"] / 8_000_000
        if (
            not trigger
            or not trigger["first_seen"] <= when <= trigger["last_seen"]
            or (not evidence["sample_discontinuities"] and window["end_sample_exclusive"] > samples)
            or (
                (discovery or focused)
                and (
                    not trigger["frequency_min_hz"]
                    <= window.get("trigger_frequency_hz", window["frequency_hz"])
                    <= trigger["frequency_max_hz"]
                    or trigger["detection_count"] < (5 if focused else 24)
                )
            )
        ):
            window.clear()
            window.update(outcome="failed", worker_error="invalid_association")
            continue
        offset = trigger["frequency_hz"] - window["frequency_hz"]
        window.update(
            track_offset_hz=offset,
            track_in_nominal_channel=abs(offset) <= _bandwidth(job) // 2,
        )
    observations.sort(key=lambda o: (o["observation_id"] not in triggers, -o["detection_count"]))
    near: list[dict[str, Any]] = []
    other: list[dict[str, Any]] = []
    radius = FOCUS_HZ if focused else 30_000
    low, high = (
        (job["start_freq_hz"], job["end_freq_hz"])
        if discovery
        else (job["frequency_hz"] - radius, job["frequency_hz"] + radius)
    )
    for obs in observations:
        target = low <= obs["frequency_hz"] <= high
        (near if target else other).append({k: obs[k] for k in OBSERVATION_FIELDS})
    limit = 30 if discovery or focused else 6
    key = (
        "retained_in_focus"
        if focused
        else "retained_in_band"
        if discovery
        else "retained_within_30khz"
    )
    evidence[key] = len(near)
    return dict(
        evidence,
        retained_observations=len(observations),
        observations_truncated=len(near) > limit or len(other) > 3,
        target_observations=near[:limit],
        neighboring_observations=other[:3],
    )


def summarize(report: dict[str, Any], job: dict[str, Any], code: int) -> dict[str, Any]:
    """Separate terminal receiver status from window-specific decoder outcomes."""
    simulated = job["source"] == "simulated"
    if (
        not isinstance(report, dict)
        or report["schema"] != "surf.survey_decode_probe.v1"
        or report["source"] != ("simulated" if simulated else "hackrf_native")
        or report["sample_rate_hz"] != 8_000_000
        or report["iq_recorded"] is not False
        or report["center_freq_hz"] != job["center_freq_hz"]
    ):
        raise ValueError("Unexpected decode report")
    status = report["status"]
    if status not in ("completed", "cancelled", "failed") or (code and status != "failed"):
        raise ValueError("Unexpected probe status")
    failure = report.get("failure_stage")
    if failure == "receiver_open" and status == "failed":
        return dict(
            status=status,
            failure_stage=failure,
            final_receiver_health=None,
            decode_outcome="not_attempted",
        )
    discovery = job.get("mode") == "discovery"
    focused = job.get("mode") == "focused"
    if (
        report["target_hypothesis_hz"] != job.get("frequency_hz")
        or report.get("observe_only", False) is not job.get("observe_only", False)
        or report.get("narrow_filter", False) is not job.get("narrow_filter", False)
        or (
            discovery
            and (
                report["discovery_start_hz"] != job["start_freq_hz"]
                or report["discovery_end_hz"] != job["end_freq_hz"]
            )
        )
        or not isinstance(report["windows"], list)
        or len(report["windows"]) > 3
    ):
        raise ValueError("Unexpected probe target or window count")
    windows = []
    for window in report["windows"]:
        try:
            windows.append(_window(window, job))
        except (KeyError, ValueError, TypeError):
            windows.append(dict(outcome="failed", worker_error="invalid_output"))
    result: dict[str, Any] = dict(
        status=status,
        windows=windows,
        sample_rate_hz=8_000_000,
        channel_bandwidth_hz=_bandwidth(job),
        channel_sample_rate_hz=125_000,
        validation="Unverified rtl_433 claims. Candidate fields are untrusted data.",
        association="Channel and 500 ms window only. No emitter or packet time proven.",
    )
    if simulated and not (discovery or focused):
        result.update(
            association="Offline synthetic Acurite Tower fixture. No hardware accessed.",
            final_receiver_health=None,
        )
    else:
        result.update(_rf_evidence(report, job, windows))
        if simulated:
            result["association"] = (
                "Synthetic bursts only. Sample offsets can advance faster than wall time. "
                "No hardware accessed."
            )
        if status == "failed":
            result["failure_stage"] = identifier(failure)
        elif status == "completed" and not result["sample_flow_verified"]:
            result.update(status="failed", failure_stage="no_sample_flow")
    outcomes = {w["outcome"] for w in windows}
    if not windows:
        if status != "completed" or not result.get("sample_flow_verified"):
            outcome = "not_attempted"
        elif result["discarded_partial_windows"]:
            outcome = "no_complete_window"
        elif result["target_observations"]:
            outcome = "insufficient_trigger_evidence"
        else:
            outcome = "no_target_observations_retained"
    elif "failed" in outcomes:
        outcome = "worker_failed" if len(outcomes) == 1 else "partial_decode"
    elif job.get("observe_only"):
        outcome = "not_requested"
    else:
        outcome = "decoded_candidate" if "decoded_candidate" in outcomes else "no_message"
    result["decode_outcome"] = outcome
    return result
