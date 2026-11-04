"""Validate fixed-size, lossy diagnostic aggregates; no ordered IQ is accepted."""

from __future__ import annotations

import json
from typing import Any

from .observations import MAX_LINE_BYTES, identifier, integer, number

SCHEMAS = {
    "surf.signal_inspection.v1",
    "surf.signal_inspection.v2",
    "surf.signal_inspection.v3",
    "surf.signal_inspection.v4",
}
SYNTHETIC_KINDS = ("ook", "fsk", "am", "fm", "bpsk", "carrier", "noise")
REASONS = {
    "on_off_with_stable_carrier",
    "two_frequency_levels",
    "insufficient_structure",
    "insufficient_samples",
    "low_level",
    "channel_edge",
    "nonfinite_input",
    "sample_gap",
    "clipping",
    "capture_error",
}
SCALARS = {
    "frequency_hz": (0, 6_000_000_000),
    "channel_bandwidth_hz": (10_000, 40_000),
    "analysis_sample_rate_hz": (100_000, 150_000),
    "window_start_seconds": (0, 10**9),
    "window_duration_ms": (0, 330),
    "window_samples": (0, 32768),
    "windows_evaluated": (0, 10**9),
    "sample_gaps": (0, 10**9),
    "invalid_samples": (0, 10**12),
    "clipped_fraction": (0, 1),
    "channel_rms_dbfs": (-200, 100),
    "carrier_offset_hz": (-150_000, 150_000),
    "phase_reference_rad": (-3.142, 3.142),
    "frequency_separation_hz": (0, 150_000),
    "amplitude_contrast": (0, 10**12),
    "envelope_binary_fraction": (0, 1),
    "envelope_transitions": (0, 32768),
    "frequency_transitions": (0, 32768),
    "on_frequency_std_hz": (0, 150_000),
    "frequency_cluster_error": (0, 150_000),
    "amplitude_scale": (0, 10),
}
V3_SCALARS = {
    "envelope_tone_fraction": (0, 1),
    "envelope_tone_rate_hz": (0, 5000),
}
INTEGERS = {
    "frequency_hz",
    "channel_bandwidth_hz",
    "window_samples",
    "windows_evaluated",
    "sample_gaps",
    "invalid_samples",
    "envelope_transitions",
    "frequency_transitions",
}
V1_ARRAYS = {
    "iq_density_before": 256,
    "iq_density_after": 256,
    "amplitude_histogram": 32,
    "frequency_histogram": 32,
    "amplitude_trace": 32,
    "frequency_trace_hz": 32,
    "frequency_trace_counts": 32,
}
V2_ARRAYS = {
    **V1_ARRAYS,
    "iq_density_before": 1024,
    "iq_density_after": 1024,
    "iq_density_on": 1024,
    "amplitude_trace": 64,
    "amplitude_trace_low": 64,
    "amplitude_trace_high": 64,
    "frequency_trace_hz": 64,
    "frequency_trace_low_hz": 64,
    "frequency_trace_high_hz": 64,
    "frequency_trace_counts": 64,
}


def validate_inspection(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("unsupported inspection schema")
    schema = payload.get("schema_version")
    if not isinstance(schema, str) or schema not in SCHEMAS:
        raise ValueError("unsupported inspection schema")
    extended = schema != "surf.signal_inspection.v1"
    v3 = schema in ("surf.signal_inspection.v3", "surf.signal_inspection.v4")
    v4 = schema == "surf.signal_inspection.v4"
    arrays = V2_ARRAYS if extended else V1_ARRAYS
    scalars = SCALARS | V3_SCALARS if v3 else SCALARS
    fields = (
        set(scalars)
        | set(arrays)
        | {
            "schema_version",
            "capture_id",
            "source",
            "carrier_estimate_valid",
            "modulation_guess",
            "decision_reason",
            "method",
        }
    )
    if extended:
        fields.add("on_sample_count")
    if set(payload) != fields:
        raise ValueError("expected only versioned signal inspection aggregate fields")
    data = dict(payload)
    expected_method = (
        "bounded_channel_heuristic_v3"
        if v4
        else "bounded_channel_heuristic_v2"
        if v3
        else "bounded_channel_heuristic_v1"
    )
    if data["method"] != expected_method:
        raise ValueError("unsupported inspection schema or method")
    identifier(data["capture_id"])
    if data["source"] not in ("hackrf", "simulated"):
        raise ValueError("invalid inspection source")
    if type(data["carrier_estimate_valid"]) is not bool:
        raise ValueError("invalid carrier_estimate_valid")
    reasons = REASONS | {"periodic_envelope_stable_carrier"} if v3 else REASONS
    if v4:
        reasons.add("continuous_frequency_variation")
    if not isinstance(data["decision_reason"], str) or data["decision_reason"] not in reasons:
        raise ValueError("invalid inspection decision reason")
    expected = {"OOK_LIKE": "on_off_with_stable_carrier", "FSK_LIKE": "two_frequency_levels"}
    if v3:
        expected["AM_LIKE"] = "periodic_envelope_stable_carrier"
    if v4:
        expected["FM_LIKE"] = "continuous_frequency_variation"
    guess = data["modulation_guess"]
    if not isinstance(guess, str) or guess not in ("UNKNOWN", *expected):
        raise ValueError("invalid inspection modulation guess")
    if guess in expected and (
        data["decision_reason"] != expected[guess]
        or (guess != "FM_LIKE" and not data["carrier_estimate_valid"])
    ):
        raise ValueError("unsupported modulation evidence")
    for key, (low, high) in scalars.items():
        if key in INTEGERS:
            integer(data[key], key, int(low), int(high))
        else:
            number(data[key], key, low, high)
    if guess == "AM_LIKE" and (
        data["envelope_tone_fraction"] <= 0.45 or data["envelope_tone_rate_hz"] < 100
    ):
        raise ValueError("unsupported AM-like periodicity evidence")
    if guess == "FM_LIKE" and (
        data["on_frequency_std_hz"] <= 700
        or data["frequency_cluster_error"] <= 0.15
        or data["frequency_transitions"] < 20
        or data["amplitude_contrast"] >= 1.2
    ):
        raise ValueError("unsupported FM-like frequency evidence")
    if extended:
        integer(data["on_sample_count"], "on_sample_count", 0, 32768)
    for key, length in arrays.items():
        values = data[key]
        if not isinstance(values, list) or len(values) != length:
            raise ValueError("invalid inspection aggregate dimensions")
        for value in values:
            if key.startswith("amplitude_trace"):
                number(value, key, 0, 10)
            elif key.startswith("frequency_trace") and key != "frequency_trace_counts":
                number(value, key, -150_000, 150_000)
            else:
                integer(value, key, 0, 32768)
    for key in ("iq_density_before", "iq_density_after", "amplitude_histogram"):
        if sum(data[key]) != data["window_samples"]:
            raise ValueError("inspection histogram count mismatch")
    if extended:
        if data["on_sample_count"] > data["window_samples"]:
            raise ValueError("on-state count exceeds window samples")
        if sum(data["iq_density_on"]) != data["on_sample_count"]:
            raise ValueError("on-state density count mismatch")
        for stem, suffix in (("amplitude_trace", ""), ("frequency_trace", "_hz")):
            low_key = stem + "_low" + suffix
            high_key = stem + "_high" + suffix
            if any(low > high for low, high in zip(data[low_key], data[high_key], strict=True)):
                raise ValueError(f"invalid {stem} quantile order")
    if (
        not sum(data["frequency_histogram"])
        == sum(data["frequency_trace_counts"])
        <= data["window_samples"]
    ):
        raise ValueError("inspection frequency count mismatch")
    if (
        abs(
            data["window_samples"] / data["analysis_sample_rate_hz"] * 1000
            - data["window_duration_ms"]
        )
        > 0.001
    ):
        raise ValueError("inspection window timing mismatch")
    if guess != "UNKNOWN" and (
        data["sample_gaps"] or data["invalid_samples"] or data["clipped_fraction"] > 0.001
    ):
        raise ValueError("classification must abstain on damaged capture")
    if len(json.dumps(data, separators=(",", ":"), allow_nan=False).encode()) > MAX_LINE_BYTES:
        raise ValueError("inspection exceeds metadata budget")
    return data
