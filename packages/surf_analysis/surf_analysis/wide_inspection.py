"""Validate bounded wide-band spectral aggregates; reject sample-level payloads."""

from __future__ import annotations

import json
from typing import Any

from .episodes import _active_windows
from .observations import MAX_LINE_BYTES, identifier, integer, number

FIELDS = {
    "schema_version",
    "method",
    "capture_id",
    "source",
    "frequency_hz",
    "span_hz",
    "fft_bin_width_hz",
    "detection_threshold_db",
    "mean_noise_floor_dbfs",
    "started_at",
    "ended_at",
    "processed_frames",
    "valid_frames",
    "sample_gaps",
    "invalid_frames",
    "clipped_samples",
    "truncated",
    "valid",
    "classification",
    "components",
    "pairs",
    "activity_bins",
}
V2_FIELDS = FIELDS | {"tuner_frequency_hz"}
V3_FIELDS = V2_FIELDS | {"episode_windows", "omitted_episode_windows"}
COMPONENT_FIELDS = {
    "frequency_hz",
    "peak_power_dbfs",
    "frame_hits",
    "detected_time_ms",
    "first_seen",
    "last_seen",
}
V2_COMPONENT_FIELDS = COMPONENT_FIELDS | {"activity_bins"}
PAIR_FIELDS = {
    "first_frequency_hz",
    "second_frequency_hz",
    "coincident_frames",
    "overlap_of_less_frequent",
}
EPISODE_FIELDS = {
    "activity_bin_start",
    "activity_bin_end",
    "minimum_frames_per_bin",
    "first_seen",
    "last_seen",
    "detected_time_ms",
    "peak_power_dbfs",
    "component_frame_hits",
    "pair_coincident_frames",
}


def validate_wide_inspection(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("expected only wide spectral aggregate fields")
    data = dict(payload)
    version = data.get("schema_version")
    if version not in (
        "surf.wide_inspection.v1",
        "surf.wide_inspection.v2",
        "surf.wide_inspection.v3",
    ):
        raise ValueError("invalid wide inspection schema or method")
    v3 = version == "surf.wide_inspection.v3"
    has_timeline = version in ("surf.wide_inspection.v2", "surf.wide_inspection.v3")
    if set(data) != (V3_FIELDS if v3 else V2_FIELDS if has_timeline else FIELDS):
        raise ValueError("expected only wide spectral aggregate fields")
    if (
        data["method"] != "bounded_spectral_cooccurrence_v1"
        or data["classification"] != "NOT_ATTEMPTED"
    ):
        raise ValueError("invalid wide inspection schema or method")
    identifier(data["capture_id"])
    if data["source"] not in ("hackrf", "simulated"):
        raise ValueError("invalid wide inspection source")
    frequency = integer(data["frequency_hz"], "frequency_hz", 1_000_000, 6_000_000_000)
    span = integer(data["span_hz"], "span_hz", 100_000, 200_000)
    if has_timeline:
        tuner = integer(data["tuner_frequency_hz"], "tuner_frequency_hz", 1_000_000, 6_000_000_000)
        distance = abs(tuner - frequency)
        if not span / 2 + 25_000 < distance < 3_000_000 - span / 2:
            raise ValueError("wide inspection tuner overlaps DC or filter edges")
    if number(data["fft_bin_width_hz"], "fft_bin_width_hz", 1953.124, 1953.126) != 1953.125:
        raise ValueError("invalid wide inspection FFT resolution")
    if data["detection_threshold_db"] != 18.0:
        raise ValueError("invalid spectral detection threshold")
    number(data["mean_noise_floor_dbfs"], "mean_noise_floor_dbfs", -200, 50)
    start = number(data["started_at"], "started_at", 0, 10**12)
    end = number(data["ended_at"], "ended_at", start, start + 300.01)
    processed = integer(data["processed_frames"], "processed_frames", 0, 600_000)
    valid_frames = integer(data["valid_frames"], "valid_frames", 0, processed)
    gaps = integer(data["sample_gaps"], "sample_gaps", 0, processed)
    invalid = integer(data["invalid_frames"], "invalid_frames", 0, processed)
    clipped = integer(data["clipped_samples"], "clipped_samples", 0, processed * 4096)
    if type(data["truncated"]) is not bool or type(data["valid"]) is not bool:
        raise ValueError("invalid wide inspection health flags")
    if data["valid"] and (
        not valid_frames
        or gaps
        or invalid
        or data["truncated"]
        or clipped > processed * 4096 * 0.001
    ):
        raise ValueError("wide inspection health is inconsistent")
    components = data["components"]
    if not isinstance(components, list) or len(components) > 5:
        raise ValueError("invalid spectral components")
    frequencies: list[int] = []
    hits: list[int] = []
    component_bins: list[list[int]] = []
    for component in components:
        if not isinstance(component, dict) or set(component) != (
            V2_COMPONENT_FIELDS if has_timeline else COMPONENT_FIELDS
        ):
            raise ValueError("invalid spectral component fields")
        hz = integer(component["frequency_hz"], "component frequency", 1_000_000, 6_000_000_000)
        if abs(hz - frequency) > span / 2 + 1954 or (frequencies and hz <= frequencies[-1]):
            raise ValueError("spectral component outside ordered span")
        number(component["peak_power_dbfs"], "peak power", -200, 50)
        count = integer(component["frame_hits"], "component hits", 1, valid_frames)
        duration = number(component["detected_time_ms"], "detected time", 0, 300_010)
        if abs(duration - count * 0.512) > 0.01:
            raise ValueError("component time does not match hits")
        first = number(component["first_seen"], "first seen", start, end)
        number(component["last_seen"], "last seen", first, end + 0.001)
        frequencies.append(hz)
        hits.append(count)
        if has_timeline:
            bins = component["activity_bins"]
            if not isinstance(bins, list) or len(bins) != 64:
                raise ValueError("invalid component activity bins")
            validated = [integer(value, "component activity bin", 0, count) for value in bins]
            if sum(validated) != count:
                raise ValueError("component activity does not match frame hits")
            component_bins.append(validated)
    pairs = data["pairs"]
    if not isinstance(pairs, list) or len(pairs) != len(components) * (len(components) - 1) // 2:
        raise ValueError("invalid spectral pair count")
    expected = [(i, j) for i in range(len(components)) for j in range(i + 1, len(components))]
    for pair, (left, right) in zip(pairs, expected, strict=True):
        if not isinstance(pair, dict) or set(pair) != PAIR_FIELDS:
            raise ValueError("invalid spectral pair fields")
        first_hz = integer(
            pair["first_frequency_hz"], "first pair frequency", 1_000_000, 6_000_000_000
        )
        second_hz = integer(
            pair["second_frequency_hz"], "second pair frequency", 1_000_000, 6_000_000_000
        )
        if first_hz != frequencies[left] or second_hz != frequencies[right]:
            raise ValueError("spectral pair frequency mismatch")
        overlap = integer(
            pair["coincident_frames"], "coincident frames", 0, min(hits[left], hits[right])
        )
        ratio = number(pair["overlap_of_less_frequent"], "overlap fraction", 0, 1)
        if abs(ratio - overlap / min(hits[left], hits[right])) > 1e-6:
            raise ValueError("spectral overlap fraction mismatch")
    bins = data["activity_bins"]
    if not isinstance(bins, list) or len(bins) != 64:
        raise ValueError("invalid spectral activity bins")
    if sum(integer(value, "activity bin", 0, valid_frames) for value in bins) > valid_frames:
        raise ValueError("spectral activity exceeds frames")
    if has_timeline and any(
        component[index] > bins[index] for component in component_bins for index in range(64)
    ):
        raise ValueError("component activity exceeds overall activity")
    if v3:
        windows = data["episode_windows"]
        if not isinstance(windows, list) or len(windows) > 32:
            raise ValueError("invalid wide episode windows")
        expected_windows = _active_windows(bins)
        omitted = integer(data["omitted_episode_windows"], "omitted episode windows", 0, 32)
        if len(windows) + omitted != len(expected_windows):
            raise ValueError("wide episode count disagrees with activity bins")
        threshold = max(5, (max(bins) + 9) // 10)
        pair_totals = [0] * len(pairs)
        component_totals = [0] * len(components)
        for window, (first_bin, last_bin) in zip(windows, expected_windows, strict=False):
            if not isinstance(window, dict) or set(window) != EPISODE_FIELDS:
                raise ValueError("invalid wide episode fields")
            if (
                integer(window["activity_bin_start"], "episode start bin", 0, 63) != first_bin
                or integer(window["activity_bin_end"], "episode end bin", 1, 64) != last_bin
                or integer(window["minimum_frames_per_bin"], "episode threshold", 5, 600_000)
                != threshold
            ):
                raise ValueError("wide episode window disagrees with activity bins")
            bin_seconds = (end - start) / 64
            first = number(window["first_seen"], "episode first seen", start, end)
            last = number(window["last_seen"], "episode last seen", first, end + 0.001)
            if (
                first < start + first_bin * bin_seconds - 0.001
                or last > start + last_bin * bin_seconds + 0.001
            ):
                raise ValueError("episode timing outside coarse window")
            duration = number(window["detected_time_ms"], "episode detected time", 0, 300_010)
            if abs(duration - sum(bins[first_bin:last_bin]) * 0.512) > 0.01:
                raise ValueError("wide episode time disagrees with activity bins")
            number(window["peak_power_dbfs"], "episode peak power", -200, 50)
            component_hits = window["component_frame_hits"]
            pair_hits = window["pair_coincident_frames"]
            if not isinstance(component_hits, list) or len(component_hits) != len(components):
                raise ValueError("invalid episode component hits")
            if not isinstance(pair_hits, list) or len(pair_hits) != len(pairs):
                raise ValueError("invalid episode pair hits")
            for index, value in enumerate(component_hits):
                hit = integer(value, "episode component hits", 0, hits[index])
                if hit != sum(component_bins[index][first_bin:last_bin]):
                    raise ValueError("episode component hits disagree with activity bins")
                component_totals[index] += hit
            for index, (value, (left, right)) in enumerate(zip(pair_hits, expected, strict=True)):
                coincident = integer(
                    value, "episode pair hits", 0, pairs[index]["coincident_frames"]
                )
                if coincident > min(component_hits[left], component_hits[right]):
                    raise ValueError("episode pair overlap exceeds component hits")
                pair_totals[index] += coincident
        if any(total > hits[index] for index, total in enumerate(component_totals)) or any(
            total > pairs[index]["coincident_frames"] for index, total in enumerate(pair_totals)
        ):
            raise ValueError("episode evidence exceeds run totals")
    if len(json.dumps(data, separators=(",", ":"), allow_nan=False).encode()) > MAX_LINE_BYTES:
        raise ValueError("wide inspection exceeds metadata budget")
    return data
