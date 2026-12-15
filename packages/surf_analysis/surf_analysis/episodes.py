"""Derive bounded, metadata-only activity episodes from retained receiver reports."""

from __future__ import annotations

from typing import Any

WIDE_TIME_BINS = 64
WIDE_FRAME_MS = 0.512
MAX_EPISODE_PAGE = 100


def _active_windows(bins: list[int]) -> list[tuple[int, int]]:
    if not bins or max(bins) == 0:
        return []
    threshold = max(5, (max(bins) + 9) // 10)
    windows: list[tuple[int, int]] = []
    start: int | None = None
    for index, count in enumerate([*bins, 0]):
        if count >= threshold and start is None:
            start = index
        elif count < threshold and start is not None:
            windows.append((start, index))
            start = None
    return windows


def wide_episodes(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Map wide windows to one schema without claiming component identity."""
    version = report["schema_version"]
    if version not in (
        "surf.wide_inspection.v2",
        "surf.wide_inspection.v3",
        "surf.wide_inspection.v4",
    ):
        return []
    has_episode_evidence = version != "surf.wide_inspection.v2"
    bins = report["activity_bins"]
    bin_seconds = (report["ended_at"] - report["started_at"]) / WIDE_TIME_BINS
    episodes: list[dict[str, Any]] = []
    windows: list[dict[str, Any]] = (
        report["episode_windows"]
        if has_episode_evidence
        else [
            {
                "activity_bin_start": first,
                "activity_bin_end": last,
            }
            for first, last in _active_windows(bins)
        ]
    )
    for window in windows:
        first, last = window["activity_bin_start"], window["activity_bin_end"]
        selected = [
            index
            for index, component in enumerate(report["components"])
            if any(
                component["activity_bins"][bin_index]
                >= max(5, (max(component["activity_bins"]) + 9) // 10)
                for bin_index in range(first, last)
            )
        ]
        if not selected:
            continue
        if has_episode_evidence:
            dominant_index = max(selected, key=lambda index: window["component_frame_hits"][index])
            hits_by_frequency = {
                report["components"][index]["frequency_hz"]: window["component_frame_hits"][index]
                for index in selected
            }
            component_pairs = [
                {
                    "first_frequency_hz": pair["first_frequency_hz"],
                    "second_frequency_hz": pair["second_frequency_hz"],
                    "coincident_frames": count,
                    "overlap_of_less_frequent": count
                    / min(
                        hits_by_frequency[pair["first_frequency_hz"]],
                        hits_by_frequency[pair["second_frequency_hz"]],
                    ),
                }
                for pair, count in zip(
                    report["pairs"], window["pair_coincident_frames"], strict=True
                )
                if pair["first_frequency_hz"] in hits_by_frequency
                and pair["second_frequency_hz"] in hits_by_frequency
            ]
            first_seen = window["first_seen"]
            last_seen = window["last_seen"]
            detected_time_ms = window["detected_time_ms"]
            peak_power_dbfs = window["peak_power_dbfs"]
            power_basis = "wide_span_episode_peak"
            timing_basis = "observed_frames_in_coarse_window"
            time_resolution_ms = WIDE_FRAME_MS
        else:
            dominant_index = max(
                selected,
                key=lambda index: sum(report["components"][index]["activity_bins"][first:last]),
            )
            component_pairs = []
            first_seen = report["started_at"] + first * bin_seconds
            last_seen = report["started_at"] + last * bin_seconds
            detected_time_ms = sum(bins[first:last]) * WIDE_FRAME_MS
            peak_power_dbfs = max(
                report["components"][index]["peak_power_dbfs"] for index in selected
            )
            power_basis = "component_run_peak"
            timing_basis = "coarse_activity_bins"
            time_resolution_ms = bin_seconds * 1000
        episodes.append(
            {
                "episode_id": f"wide:{first}:{last}",
                "origin": "wide_inspection",
                "frequency_hz": report["components"][dominant_index]["frequency_hz"],
                "component_frequencies_hz": [
                    report["components"][index]["frequency_hz"] for index in selected
                ],
                "component_pairs": component_pairs,
                "bandwidth_hz": None,
                "first_seen": first_seen,
                "last_seen": last_seen,
                "detected_time_ms": detected_time_ms,
                "peak_power_dbfs": peak_power_dbfs,
                "power_basis": power_basis,
                "modulation_guess": "UNKNOWN",
                "classification_basis": "not_attempted",
                "timing_basis": timing_basis,
                "time_resolution_ms": time_resolution_ms,
                "segmentation_resolution_ms": bin_seconds * 1000,
                "related_target_id": None,
                "evidence": {
                    "activity_bin_start": first,
                    "activity_bin_end": last,
                    "minimum_frames_per_bin": max(5, (max(bins) + 9) // 10),
                },
            }
        )
    return episodes


def sweep_episodes(
    dwell: dict[str, Any], frame_ms: float, targets: list[dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    """One confirmed track is one observed episode within one healthy dwell."""
    if not dwell["coverage_valid"]:
        return []
    adaptive = dwell.get("adaptive")
    updates = adaptive["target_updates"] if adaptive else []
    modulation_by_observation = {
        item["observation_id"]: item for item in dwell.get("episode_modulations", [])
    }
    episodes: list[dict[str, Any]] = []
    for candidate in sorted(
        dwell["candidates"], key=lambda item: (item["first_seen"], item["observation_id"])
    ):
        matching = [
            update
            for update in updates
            if abs(update["frequency_hz"] - candidate["frequency_hz"]) <= 25_000
        ]
        if not matching and targets is not None:
            matching = [
                target
                for target in targets
                if abs(target["frequency_hz"] - candidate["frequency_hz"]) <= 25_000
            ]
        related_target_id = (
            min(
                matching,
                key=lambda item: (
                    abs(item["frequency_hz"] - candidate["frequency_hz"]),
                    item["target_id"],
                ),
            )["target_id"]
            if matching
            else None
        )
        modulation = modulation_by_observation.get(candidate["observation_id"])
        evidence = {
            "dwell_sequence": dwell["sequence"],
            "observation_id": candidate["observation_id"],
        }
        if modulation is not None:
            evidence["episode_modulation"] = modulation
        episodes.append(
            {
                "episode_id": f"dwell:{dwell['sequence']}:track:{candidate['observation_id']}",
                "origin": "adaptive_sweep" if adaptive else "native_sweep",
                "frequency_hz": candidate["frequency_hz"],
                "component_frequencies_hz": [candidate["frequency_hz"]],
                "component_pairs": [],
                "bandwidth_hz": candidate["mean_bandwidth_hz"],
                "first_seen": candidate["first_seen"],
                "last_seen": candidate["last_seen"],
                "detected_time_ms": candidate["detected_time_ms"],
                "peak_power_dbfs": candidate["peak_power_dbfs"],
                "power_basis": "track_peak_bin",
                "modulation_guess": modulation["modulation_guess"] if modulation else "UNKNOWN",
                "classification_basis": (
                    "episode_windows"
                    if modulation["modulation_guess"] != "UNKNOWN"
                    else "episode_windows_abstained"
                )
                if modulation
                else "not_episode_specific",
                "timing_basis": "sample_timestamps",
                "time_resolution_ms": frame_ms,
                "segmentation_resolution_ms": None,
                "related_target_id": related_target_id,
                "evidence": evidence,
            }
        )
    return episodes
