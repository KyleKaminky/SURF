"""Strict, bounded contract for direct-receiver sweep dwell metadata."""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from .inspection import REASONS
from .observations import MAX_LINE_BYTES, identifier, integer, number, require_metadata_schema

DC_GUARD_HZ = 50_000
EDGE_GUARD_HZ = 200_000
MAX_CENTERS = 256
MAX_CANDIDATES = 8
MAX_DWELLS = 1800
MAX_RETAINED_DWELLS = 5000
FIXED_SWEEP_SCHEMAS = ("surf.sweep_dwell.v1",)
ADAPTIVE_SWEEP_SCHEMAS = ("surf.sweep_dwell.v2", "surf.sweep_dwell.v3", "surf.sweep_dwell.v4")
EPISODE_MODULATION_SCHEMAS = ("surf.episode_modulation.v1",)

CANDIDATE_FIELDS = {
    "observation_id",
    "frequency_hz",
    "first_seen",
    "last_seen",
    "detected_time_ms",
    "detection_count",
    "mean_bandwidth_hz",
    "peak_power_dbfs",
    "mean_noise_floor_dbfs",
    "activity",
    "modulation_guess",
}
DWELL_FIELDS = {
    "schema_version",
    "capture_id",
    "source",
    "sequence",
    "center_index",
    "cycle_index",
    "center_freq_hz",
    "usable_start_hz",
    "usable_end_hz",
    "dc_exclusion_hz",
    "started_at",
    "ended_at",
    "requested_dwell_seconds",
    "settled_samples",
    "processed_frames",
    "processed_samples",
    "sample_discontinuities",
    "omitted_regions",
    "confirmed_tracks",
    "suppressed_tracks",
    "suppressed_detections",
    "track_capacity_evictions",
    "receiver",
    "coverage_valid",
    "candidates",
}
RECEIVER_FIELDS = {
    "received_samples",
    "dropped_samples",
    "invalid_transfers",
    "queue_high_water_blocks",
}
ADAPTIVE_FIELDS = {
    "scan_seconds",
    "hold_seconds",
    "held_frequency_hz",
    "target_updates",
    "target_capacity_rejections",
}
WIDE_FIELDS = {
    "frequency_hz",
    "span_hz",
    "fft_bin_width_hz",
    "processed_frames",
    "valid_frames",
    "sample_gaps",
    "invalid_frames",
    "clipped_samples",
    "mean_noise_floor_dbfs",
    "truncated",
    "valid",
    "components",
    "pairs",
}
WIDE_COMPONENT_FIELDS = {
    "frequency_hz",
    "peak_power_dbfs",
    "frame_hits",
    "detected_time_ms",
    "first_seen",
    "last_seen",
}
WIDE_PAIR_FIELDS = {
    "first_frequency_hz",
    "second_frequency_hz",
    "coincident_frames",
    "overlap_of_less_frequent",
}
TARGET_FIELDS = {
    "target_id",
    "frequency_hz",
    "first_seen",
    "last_seen",
    "seen_in_dwells",
    "signal_on_ms",
    "complete",
    "peak_power_dbfs",
    "modulation_guess",
    "decision_reason",
    "inspection_window_ms",
}
EPISODE_MODULATION_FIELDS = {
    "schema_version",
    "observation_id",
    "frequency_hz",
    "analysis_window_ms",
    "window_count",
    "known_window_count",
    "supporting_window_count",
    "unknown_window_count",
    "channel_rms_dbfs_max",
    "mean_amplitude_contrast",
    "mean_frequency_separation_hz",
    "mean_on_frequency_std_hz",
    "modulation_guess",
    "decision_reason",
}
EPISODE_REASONS = REASONS | {
    "periodic_envelope_stable_carrier",
    "continuous_frequency_variation",
    "insufficient_episode_evidence",
    "conflicting_windows",
    "window_budget_exhausted",
}


def plan_centers(start_hz: int, end_hz: int, sample_rate_hz: int) -> tuple[list[int], int]:
    integer(start_hz, "start_hz", 1_000_000, 6_000_000_000)
    integer(end_hz, "end_hz", start_hz + 500_000, 6_000_000_000)
    integer(sample_rate_hz, "sample_rate_hz", 2_000_000, 20_000_000)
    radius = sample_rate_hz * 3 // 8 - EDGE_GUARD_HZ
    if radius <= DC_GUARD_HZ * 2:
        raise ValueError("sample rate is too low for a sweep")
    span = end_hz - start_hz
    margin = min(radius // 2, span // 4)
    first, last = start_hz + margin, end_hz - margin
    step = radius * 9 // 10
    intervals = (last - first + step - 1) // step
    if intervals + 1 > MAX_CENTERS:
        raise ValueError("sweep needs too many tunings")
    centers = [first + (last - first) * index // intervals for index in range(intervals + 1)]
    return centers, radius


def dwell_coverage_bands(dwell: dict[str, Any]) -> list[tuple[int, int]]:
    """Return the usable frequency intervals of a healthy retained dwell."""
    if not dwell["coverage_valid"]:
        return []
    low, high = dwell["usable_start_hz"], dwell["usable_end_hz"]
    center, guard = dwell["center_freq_hz"], dwell["dc_exclusion_hz"]
    bands = [(low, min(high, center - guard)), (max(low, center + guard), high)]
    return [(start, end) for start, end in bands if start < end]


def covered_fraction(bands: Iterable[tuple[int, int]], start_hz: int, end_hz: int) -> float:
    """Fraction of the requested band visited at least once by healthy dwells."""
    covered = 0
    right = start_hz
    for low, high in sorted(bands):
        if high > right:
            covered += high - max(low, right)
            right = high
    return round(covered / (end_hz - start_hz), 6)


def validate_sweep_dwell(payload: Any, settings: dict[str, Any]) -> dict[str, Any]:
    adaptive = "sweep_scan_seconds" in settings
    if not isinstance(payload, dict):
        raise ValueError("expected only sweep dwell metadata fields")
    version = require_metadata_schema(
        payload, ADAPTIVE_SWEEP_SCHEMAS if adaptive else FIXED_SWEEP_SCHEMAS
    )
    has_episode = adaptive and version == "surf.sweep_dwell.v4"
    has_wide = adaptive and (
        version == "surf.sweep_dwell.v3" or (has_episode and "wide_followup" in payload)
    )
    fields = (
        DWELL_FIELDS
        | ({"adaptive"} if adaptive else set())
        | ({"wide_followup"} if has_wide else set())
        | ({"episode_modulations"} if has_episode else set())
    )
    if set(payload) != fields:
        raise ValueError("expected only sweep dwell metadata fields")
    data = dict(payload)
    identifier(data["capture_id"])
    if data["source"] not in ("hackrf", "simulated"):
        raise ValueError("invalid sweep source")
    centers, radius = plan_centers(
        settings["sweep_start_hz"], settings["sweep_end_hz"], settings["sample_rate_hz"]
    )
    sequence = integer(data["sequence"], "sequence", 0, MAX_DWELLS - 1)
    integer(data["center_index"], "center_index", 0, MAX_CENTERS - 1)
    integer(data["cycle_index"], "cycle_index", 0, MAX_DWELLS - 1)
    integer(data["center_freq_hz"], "center_freq_hz", 1_000_000, 6_000_000_000)
    integer(data["usable_start_hz"], "usable_start_hz", 1_000_000, 6_000_000_000)
    integer(data["usable_end_hz"], "usable_end_hz", 1_000_000, 6_000_000_000)
    integer(data["dc_exclusion_hz"], "dc_exclusion_hz", 0, 1_000_000)
    if (
        data["center_index"] != sequence % len(centers)
        or data["cycle_index"] != sequence // len(centers)
        or data["center_freq_hz"] != centers[sequence % len(centers)]
    ):
        raise ValueError("sweep sequence disagrees with plan")
    center = data["center_freq_hz"]
    if (
        data["usable_start_hz"] != max(settings["sweep_start_hz"], center - radius)
        or data["usable_end_hz"] != min(settings["sweep_end_hz"], center + radius)
        or data["dc_exclusion_hz"] != DC_GUARD_HZ
    ):
        raise ValueError("sweep coverage bounds disagree with plan")
    start = number(data["started_at"], "started_at", 0, 10**12)
    number(data["ended_at"], "ended_at", start, 10**12)
    dwell_seconds = number(data["requested_dwell_seconds"], "requested_dwell_seconds", 0.1, 10)
    if dwell_seconds > settings["sweep_dwell_seconds"] + 0.000001:
        raise ValueError("sweep dwell exceeds requested setting")
    for key in (
        "settled_samples",
        "processed_frames",
        "processed_samples",
        "sample_discontinuities",
        "omitted_regions",
        "confirmed_tracks",
        "suppressed_tracks",
        "suppressed_detections",
        "track_capacity_evictions",
    ):
        integer(data[key], key, 0, 10**12)
    if data["processed_samples"] != data["processed_frames"] * settings["fft_size"]:
        raise ValueError("inconsistent sweep sample count")
    receiver = data["receiver"]
    if not isinstance(receiver, dict) or set(receiver) != RECEIVER_FIELDS:
        raise ValueError("invalid sweep receiver counters")
    for key in RECEIVER_FIELDS:
        integer(receiver[key], key, 0, 10**12)
    if data["source"] == "hackrf" and receiver["received_samples"] < data["processed_samples"]:
        raise ValueError("receiver samples less than processed samples")
    expected_coverage = (
        data["processed_samples"] >= dwell_seconds * settings["sample_rate_hz"] * 0.75
        and data["sample_discontinuities"] == 0
        and receiver["dropped_samples"] == 0
        and receiver["invalid_transfers"] == 0
        and (not adaptive or data["track_capacity_evictions"] == 0)
    )
    if type(data["coverage_valid"]) is not bool or data["coverage_valid"] != expected_coverage:
        raise ValueError("invalid sweep coverage health")
    candidates = data["candidates"]
    if not isinstance(candidates, list) or len(candidates) > MAX_CANDIDATES:
        raise ValueError("too many sweep candidates")
    if data["confirmed_tracks"] < len(candidates):
        raise ValueError("candidate count exceeds confirmed tracks")
    seen_ids: set[int] = set()
    previous_power = 101.0
    for candidate in candidates:
        if not isinstance(candidate, dict) or set(candidate) != CANDIDATE_FIELDS:
            raise ValueError("invalid sweep candidate fields")
        observation_id = integer(candidate["observation_id"], "observation_id", 1, 10**12)
        if observation_id in seen_ids:
            raise ValueError("duplicate sweep candidate")
        seen_ids.add(observation_id)
        frequency = integer(candidate["frequency_hz"], "frequency_hz", 0, 6_000_000_000)
        if not (
            data["usable_start_hz"] <= frequency <= data["usable_end_hz"]
            and DC_GUARD_HZ < abs(frequency - center) < radius
        ):
            raise ValueError("candidate outside measured usable coverage")
        first = number(candidate["first_seen"], "first_seen", 0, 10**12)
        last = number(candidate["last_seen"], "last_seen", first, 10**12)
        if data["source"] == "hackrf" and (
            first < data["started_at"] - 1 or last > data["ended_at"] + 2
        ):
            raise ValueError("sweep candidate time outside receiver dwell")
        number(candidate["detected_time_ms"], "detected_time_ms", 0.001, 10**9)
        integer(candidate["detection_count"], "detection_count", 1, 10**12)
        integer(candidate["mean_bandwidth_hz"], "mean_bandwidth_hz", 0, 20_000_000)
        power = number(candidate["peak_power_dbfs"], "peak_power_dbfs", -300, 100)
        number(candidate["mean_noise_floor_dbfs"], "mean_noise_floor_dbfs", -300, 100)
        if power > previous_power:
            raise ValueError("sweep candidates not ordered by peak power")
        previous_power = power
        if candidate["activity"] not in ("brief", "intermittent", "sustained"):
            raise ValueError("invalid sweep activity")
        if candidate["modulation_guess"] != "UNKNOWN":
            raise ValueError("sweep cannot classify modulation")
    if adaptive:
        detail = data["adaptive"]
        if not isinstance(detail, dict) or set(detail) != ADAPTIVE_FIELDS:
            raise ValueError("invalid adaptive dwell metadata")
        scan = number(detail["scan_seconds"], "scan_seconds", 0, 2)
        hold = number(detail["hold_seconds"], "hold_seconds", 0, 5)
        if scan > settings["sweep_scan_seconds"] + 0.000001:
            raise ValueError("adaptive scan exceeds setting")
        held = detail["held_frequency_hz"]
        if held is None:
            if hold != 0:
                raise ValueError("hold time without a held frequency")
        else:
            integer(held, "held_frequency_hz", settings["sweep_start_hz"], settings["sweep_end_hz"])
            if not (DC_GUARD_HZ < abs(held - center) < radius):
                raise ValueError("held frequency outside usable receiver band")
            if hold > settings["sweep_dwell_seconds"] - settings["sweep_scan_seconds"] + 0.01:
                raise ValueError("adaptive hold exceeds setting")
        integer(detail["target_capacity_rejections"], "target_capacity_rejections", 0, 10**12)
        updates = detail["target_updates"]
        if not isinstance(updates, list) or len(updates) > MAX_CANDIDATES:
            raise ValueError("invalid adaptive target updates")
        seen_targets: set[int] = set()
        for target in updates:
            if not isinstance(target, dict) or set(target) != TARGET_FIELDS:
                raise ValueError("invalid adaptive target fields")
            target_id = integer(target["target_id"], "target_id", 1, 32)
            if target_id in seen_targets:
                raise ValueError("duplicate adaptive target")
            seen_targets.add(target_id)
            frequency = integer(
                target["frequency_hz"],
                "frequency_hz",
                settings["sweep_start_hz"],
                settings["sweep_end_hz"],
            )
            if not any(
                abs(candidate["frequency_hz"] - frequency) <= 25_000 for candidate in candidates
            ):
                raise ValueError("target update without candidate evidence")
            first = number(target["first_seen"], "first_seen", 0, 10**12)
            number(target["last_seen"], "last_seen", first, 10**12)
            integer(target["seen_in_dwells"], "seen_in_dwells", 1, MAX_DWELLS)
            signal_on = number(target["signal_on_ms"], "signal_on_ms", 0, 18_000_000)
            if type(target["complete"]) is not bool or target["complete"] != (
                signal_on >= settings["sweep_target_seconds"] * 1000
            ):
                raise ValueError("inconsistent adaptive target completion")
            number(target["peak_power_dbfs"], "peak_power_dbfs", -300, 100)
            guess = target["modulation_guess"]
            if guess not in ("UNKNOWN", "OOK_LIKE", "FSK_LIKE", "AM_LIKE", "FM_LIKE"):
                raise ValueError("invalid adaptive modulation guess")
            reason = target["decision_reason"]
            if not isinstance(reason, str) or reason not in REASONS | {
                "periodic_envelope_stable_carrier",
                "continuous_frequency_variation",
                "not_inspected",
            }:
                raise ValueError("invalid adaptive decision reason")
            window = number(target["inspection_window_ms"], "inspection_window_ms", 0, 330)
            if guess != "UNKNOWN" and window == 0:
                raise ValueError("modulation claim without an inspection window")
    if has_wide:
        _validate_wide_followup(data["wide_followup"], data, settings)
    if has_episode:
        _validate_episode_modulations(data["episode_modulations"], data)
    if len(json.dumps(data, separators=(",", ":"), allow_nan=False).encode()) > MAX_LINE_BYTES:
        raise ValueError("sweep dwell exceeds metadata line budget")
    return data


def _validate_episode_modulations(items: Any, dwell: dict[str, Any]) -> None:
    if not isinstance(items, list) or len(items) > MAX_CANDIDATES:
        raise ValueError("invalid episode modulation count")
    held = dwell["adaptive"]["held_frequency_hz"]
    if held is None:
        raise ValueError("episode modulation requires a held frequency")
    candidates = {item["observation_id"]: item for item in dwell["candidates"]}
    seen: set[int] = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("invalid episode modulation fields")
        require_metadata_schema(item, EPISODE_MODULATION_SCHEMAS)
        if set(item) != EPISODE_MODULATION_FIELDS:
            raise ValueError("invalid episode modulation fields")
        observation_id = integer(item["observation_id"], "observation_id", 1, 10**12)
        candidate = candidates.get(observation_id)
        if candidate is None or observation_id in seen:
            raise ValueError("episode modulation lacks a unique candidate")
        seen.add(observation_id)
        frequency = integer(item["frequency_hz"], "frequency_hz", 1_000_000, 6_000_000_000)
        if frequency != candidate["frequency_hz"] or abs(frequency - held) > 10_000:
            raise ValueError("episode modulation disagrees with held channel")
        number(item["analysis_window_ms"], "analysis_window_ms", 1, 330)
        count = integer(item["window_count"], "window_count", 1, 64)
        known = integer(item["known_window_count"], "known_window_count", 0, count)
        support = integer(item["supporting_window_count"], "supporting_window_count", 0, known)
        unknown = integer(item["unknown_window_count"], "unknown_window_count", 0, count)
        if known + unknown != count:
            raise ValueError("episode window counts disagree")
        number(item["channel_rms_dbfs_max"], "channel_rms_dbfs_max", -200, 100)
        number(item["mean_amplitude_contrast"], "mean_amplitude_contrast", 0, 10**12)
        number(item["mean_frequency_separation_hz"], "mean_frequency_separation_hz", 0, 150_000)
        number(item["mean_on_frequency_std_hz"], "mean_on_frequency_std_hz", 0, 150_000)
        guess = item["modulation_guess"]
        if guess not in ("UNKNOWN", "OOK_LIKE", "FSK_LIKE", "AM_LIKE", "FM_LIKE"):
            raise ValueError("invalid episode modulation guess")
        if item["decision_reason"] not in EPISODE_REASONS:
            raise ValueError("invalid episode decision reason")
        if guess != "UNKNOWN" and (support == 0 or candidate["detected_time_ms"] < 100):
            raise ValueError("episode modulation claim without support")
        if guess == "UNKNOWN" and support != 0:
            raise ValueError("unknown episode cannot claim supporting windows")


def _validate_wide_followup(wide: Any, dwell: dict[str, Any], settings: dict[str, Any]) -> None:
    if not isinstance(wide, dict) or set(wide) != WIDE_FIELDS:
        raise ValueError("invalid wide follow-up fields")
    center = dwell["center_freq_hz"]
    held = dwell["adaptive"]["held_frequency_hz"]
    frequency = integer(wide["frequency_hz"], "wide frequency_hz", 1_000_000, 6_000_000_000)
    if frequency != held or abs(frequency - center) < 150_000:
        raise ValueError("wide follow-up must be safely offset from receiver DC")
    if wide["span_hz"] != 200_000 or settings["sample_rate_hz"] != 8_000_000:
        raise ValueError("invalid wide follow-up span or sample rate")
    bin_width = settings["sample_rate_hz"] / settings["fft_size"]
    if wide["fft_bin_width_hz"] != bin_width:
        raise ValueError("invalid wide follow-up FFT resolution")
    frames = integer(
        wide["processed_frames"], "wide processed_frames", 1, dwell["processed_frames"]
    )
    valid_frames = integer(wide["valid_frames"], "wide valid_frames", 0, frames)
    gaps = integer(wide["sample_gaps"], "wide sample_gaps", 0, frames)
    integer(wide["invalid_frames"], "wide invalid_frames", 0, frames)
    clips = integer(
        wide["clipped_samples"], "wide clipped_samples", 0, frames * settings["fft_size"]
    )
    number(wide["mean_noise_floor_dbfs"], "wide mean_noise_floor_dbfs", -300, 100)
    if type(wide["truncated"]) is not bool or type(wide["valid"]) is not bool:
        raise ValueError("invalid wide follow-up flags")
    if wide["valid"] and (
        not dwell["coverage_valid"]
        or wide["truncated"]
        or gaps != 0
        or wide["invalid_frames"] != 0
        or valid_frames == 0
        or clips > frames * settings["fft_size"] * 0.001
    ):
        raise ValueError("wide follow-up validity conflicts with health")
    components = wide["components"]
    if not isinstance(components, list) or len(components) > 5:
        raise ValueError("too many wide follow-up components")
    previous = 0
    hits: dict[int, int] = {}
    for component in components:
        if not isinstance(component, dict) or set(component) != WIDE_COMPONENT_FIELDS:
            raise ValueError("invalid wide follow-up component fields")
        component_hz = integer(
            component["frequency_hz"], "wide component frequency", 1_000_000, 6_000_000_000
        )
        if component_hz <= previous or abs(component_hz - frequency) > 100_000 + bin_width:
            raise ValueError("wide component outside inspected span or out of order")
        previous = component_hz
        number(component["peak_power_dbfs"], "wide peak_power_dbfs", -300, 100)
        count = integer(component["frame_hits"], "wide frame_hits", 1, valid_frames)
        hits[component_hz] = count
        detected = number(component["detected_time_ms"], "wide detected_time_ms", 0, 10_000)
        expected_ms = count * settings["fft_size"] / settings["sample_rate_hz"] * 1000
        if abs(detected - expected_ms) > 0.01:
            raise ValueError("wide component time disagrees with frame hits")
        first = number(
            component["first_seen"],
            "wide first_seen",
            dwell["started_at"] - 1,
            dwell["ended_at"] + 2,
        )
        number(component["last_seen"], "wide last_seen", first, dwell["ended_at"] + 2)
    pairs = wide["pairs"]
    if not isinstance(pairs, list) or len(pairs) != len(components) * (len(components) - 1) // 2:
        raise ValueError("invalid wide component pair count")
    expected_pairs = [(a, b) for a in hits for b in hits if a < b]
    for pair, (first_hz, second_hz) in zip(pairs, expected_pairs, strict=True):
        if not isinstance(pair, dict) or set(pair) != WIDE_PAIR_FIELDS:
            raise ValueError("invalid wide pair fields")
        if pair["first_frequency_hz"] != first_hz or pair["second_frequency_hz"] != second_hz:
            raise ValueError("wide pair frequencies disagree with components")
        overlap = integer(
            pair["coincident_frames"],
            "wide coincident_frames",
            0,
            min(hits[first_hz], hits[second_hz]),
        )
        ratio = number(pair["overlap_of_less_frequent"], "wide overlap_of_less_frequent", 0, 1)
        if abs(ratio - overlap / min(hits[first_hz], hits[second_hz])) > 0.000001:
            raise ValueError("wide pair overlap fraction is inconsistent")
