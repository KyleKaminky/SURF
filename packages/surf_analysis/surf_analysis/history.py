"""Compare retained sweep activity at matched tunings and listening times."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from .episodes import sweep_episodes
from .families import TARGET_MATCH_HZ
from .observation_store import ObservationRepository
from .observations import identifier, integer
from .sweep import (
    DC_GUARD_HZ,
    MAX_CANDIDATES,
    MAX_DWELLS,
    covered_fraction,
    dwell_coverage_bands,
    plan_centers,
)

BIN_HZ = 50_000  # Same buckets as get_native_sweep_results.
MIN_MATCHED_FRACTION = 0.75
PEAK_FIELDS = ("episode_id", "frequency_hz", "first_seen", "last_seen", "peak_power_dbfs")


@dataclass(slots=True)
class SweepBin:
    """Track totals and strongest measured episode in one healthy activity bin."""

    peak: dict[str, Any] = field(default_factory=dict)
    mean_bandwidth_hz: int = 0
    dwell_count: int = 0
    track_count: int = 0
    detected_ms: float = 0
    _last_sequence: int = -1

    def add(self, dwell: dict[str, Any], episode: dict[str, Any]) -> None:
        if dwell["sequence"] != self._last_sequence:
            self.dwell_count += 1
            self._last_sequence = dwell["sequence"]
        self.track_count += 1
        self.detected_ms += episode["detected_time_ms"]
        if not self.peak or episode["peak_power_dbfs"] > self.peak["peak_power_dbfs"]:
            self.peak = {
                "dwell_center_hz": dwell["center_freq_hz"],
                **{key: episode[key] for key in PEAK_FIELDS},
            }
            self.mean_bandwidth_hz = episode["bandwidth_hz"]


@dataclass
class SweepEvidence:
    info: dict[str, Any]
    bands: dict[int, list[tuple[int, int]]] = field(default_factory=dict)
    visits: Counter[int] = field(default_factory=Counter)
    samples: Counter[int] = field(default_factory=Counter)
    limited: Counter[int] = field(default_factory=Counter)
    bins: dict[int, SweepBin] = field(default_factory=dict)
    frequencies: list[int] = field(default_factory=list)

    def evidence(self, bucket: int, centers: list[int]) -> dict[str, Any]:
        samples = sum(self.samples[c] for c in centers)
        return {
            "healthy_visits": sum(self.visits[c] for c in centers),
            "healthy_seconds": round(samples / self.info["settings"]["sample_rate_hz"], 6),
            "limited_visits": sum(self.limited[c] for c in centers),
            "peak_episode": self.bins[bucket].peak if bucket in self.bins else None,
        }

    def nearby(self, frequency: int) -> bool:
        index = bisect_left(self.frequencies, frequency - TARGET_MATCH_HZ)
        return (
            index < len(self.frequencies) and self.frequencies[index] <= frequency + TARGET_MATCH_HZ
        )


def sweep_evidence(session: dict[str, Any], dwells: list[dict[str, Any]]) -> SweepEvidence:
    """Summarize a terminal session and its sequence-ordered retained dwells once."""
    settings, final = session["settings"], session["summary"]
    run = SweepEvidence(
        {
            key: session[key]
            for key in (
                "run_id",
                "capture_id",
                "source",
                "status",
                "started_at",
                "finished_at",
                "settings",
                "duration_seconds",
            )
        }
    )
    rate = settings["sample_rate_hz"]
    for dwell in dwells:
        if not dwell["coverage_valid"]:
            continue
        center = dwell["center_freq_hz"]
        run.bands[center] = dwell_coverage_bands(dwell)
        run.visits[center] += 1
        run.samples[center] += dwell["processed_samples"]
        if (
            dwell["omitted_regions"]
            or dwell["track_capacity_evictions"]
            or (
                len(dwell["candidates"]) == MAX_CANDIDATES
                and dwell["confirmed_tracks"] > MAX_CANDIDATES
            )
        ):
            run.limited[center] += 1
        for episode in sweep_episodes(dwell, settings["fft_size"] / rate * 1000):
            frequency = episode["frequency_hz"]
            run.frequencies.append(frequency)
            bucket = frequency // BIN_HZ * BIN_HZ
            if bucket not in run.bins:
                run.bins[bucket] = SweepBin()
            run.bins[bucket].add(dwell, episode)
    run.frequencies.sort()
    run.info.update(
        retained_dwells=len(dwells),
        healthy_dwells=run.visits.total(),
        limited_healthy_dwells=run.limited.total(),
        healthy_seconds=round(run.samples.total() / rate, 6),
        candidate_bins=len(run.bins),
        covered_fraction_ever=covered_fraction(
            (band for bands in run.bands.values() for band in bands),
            settings["sweep_start_hz"],
            settings["sweep_end_hz"],
        ),
        retained_history_complete=(
            final is not None
            and not final["output_incomplete"]
            and all(d["sequence"] == i for i, d in enumerate(dwells))
            and sum(d["processed_samples"] for d in dwells) == final["processed_samples"]
        ),
        host_queue_dropped_samples=(
            final["receiver"]["dropped_samples"]
            if final and final["drop_accounting"] == "host_queue_only"
            else None
        ),
        sample_discontinuities=final["sample_discontinuities"] if final else None,
        invalid_transfers=final["receiver"]["invalid_transfers"] if final else None,
    )
    return run


def compare_native_sweeps(
    repository: ObservationRepository,
    earlier_run_id: str,
    later_run_id: str,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """Compare the union of healthy candidate bins, never infer transmitter identity."""
    integer(limit, "limit", 1, 50)
    integer(offset, "offset", 0, 2 * MAX_DWELLS * MAX_CANDIDATES)
    if identifier(earlier_run_id) == identifier(later_run_id):
        raise ValueError("select two different sweep runs")
    runs = []
    for run_id in (earlier_run_id, later_run_id):
        try:
            runs.append(sweep_evidence(*repository.finished_sweep(run_id)))
        except ValueError as exc:
            return {
                "status": "unavailable",
                "run_id": run_id,
                "reason": str(exc),
                "max_age_seconds": repository.retention.max_age_seconds,
                "next_step": "Check list_recent_sweeps for two retained finished runs.",
            }
    result = compare_evidence(*runs)
    if result["status"] != "compared":
        return result
    rows = result["findings"]
    priority = {"newly_observed": 0, "recurring": 1, "earlier_only": 2, "inconclusive": 3}
    rows.sort(
        key=lambda row: (
            priority[row["outcome"]],
            -(row["later"]["peak_episode"] or row["earlier"]["peak_episode"])["peak_power_dbfs"],
            row["bin_start_hz"],
        )
    )
    return {
        **result,
        "findings": rows[offset : offset + limit],
        "offset": offset,
        "total_bins": len(rows),
        "has_more": offset + limit < len(rows),
    }


def compare_evidence(old: SweepEvidence, new: SweepEvidence) -> dict[str, Any]:
    """Compare all retained bins before applying caller-specific ranking and pagination."""
    runs = (old, new)
    result: dict[str, Any] = {
        "earlier": old.info,
        "later": new.info,
        "note": (
            "Buckets can combine sources or split drifting signals. A match cannot identify "
            "a device. Healthy visits are intermittent and can miss activity. Power is "
            "relative peak-bin dBFS. Antenna placement and external gain are unverified."
        ),
    }
    a, b = old.info["settings"], new.info["settings"]
    changed = sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))
    if old.info["source"] != new.info["source"]:
        changed.append("source")
    if changed:
        return {**result, "status": "incompatible", "differences": changed}
    if old.info["finished_at"] > new.info["started_at"]:
        return {**result, "status": "incompatible", "reason": "reversed_or_overlapping_runs"}
    if any(r.info["status"] != "completed" for r in runs):
        return {**result, "status": "unavailable", "reason": "capture_not_completed"}
    if not all(r.info["retained_history_complete"] for r in runs):
        return {**result, "status": "unavailable", "reason": "incomplete_or_pruned_history"}

    shared = old.bands.keys() & new.bands.keys()
    start, end = a["sweep_start_hz"], a["sweep_end_hz"]
    result["same_tuning_covered_fraction"] = covered_fraction(
        (band for c in shared for band in old.bands[c]), start, end
    )
    if not shared:
        return {**result, "status": "insufficient_coverage", "reason": "no_shared_healthy_tuning"}

    # Evaluate exposure at a measured peak frequency, never the synthetic bucket midpoint.
    planned, radius = plan_centers(start, end, a["sample_rate_hz"])
    rows = []
    for bucket in old.bins.keys() | new.bins.keys():
        peak = (new.bins.get(bucket) or old.bins[bucket]).peak
        frequency = peak["frequency_hz"]
        left, right = (
            bisect_right(planned, frequency - radius),
            bisect_left(planned, frequency + radius),
        )
        centers = [c for c in planned[left:right] if abs(frequency - c) > DC_GUARD_HZ]
        before, after = old.evidence(bucket, centers), new.evidence(bucket, centers)
        matched = sum(min(old.samples[c], new.samples[c]) for c in centers)
        longest = max(sum(r.samples[c] for c in centers) for r in runs)
        balanced = bool(longest and matched >= MIN_MATCHED_FRACTION * longest)
        reason = None
        if before["peak_episode"] and after["peak_episode"]:
            outcome = "recurring"
        else:
            missing, exposure = (old, before) if after["peak_episode"] else (new, after)
            if not matched or peak["dwell_center_hz"] not in missing.samples:
                reason = "no_shared_healthy_tuning"
            elif not balanced:
                reason = "unequal_listening_time"
            elif exposure["limited_visits"]:
                reason = "candidate_or_detector_limit"
            elif missing.nearby(frequency):
                reason = "nearby_activity_across_bin_edge"
            outcome = "newly_observed" if after["peak_episode"] else "earlier_only"
            if reason:
                outcome = "inconclusive"
        rows.append(
            {
                "bin_start_hz": bucket,
                "outcome": outcome,
                "reason": reason,
                "exposure_frequency_hz": frequency,
                "comparable_listening": balanced,
                "earlier": before,
                "later": after,
            }
        )
    counts = Counter(row["outcome"] for row in rows)
    return {
        **result,
        "status": "compared",
        "bin_width_hz": BIN_HZ,
        "counts": dict(counts),
        "findings": rows,
    }
