"""One metadata-only frequency rule per monitoring session."""

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from .observations import identifier, integer, number

BASELINE_RADIUS_HZ = 25_000
MIN_BASELINE_SECONDS = 10
MAX_EXCLUSIONS = 12


@dataclass(frozen=True)
class FrequencyWatch:
    frequency_hz: int
    tolerance_hz: int = 25_000
    min_peak_power_dbfs: float = -60.0
    min_detected_ms: float = 5.0
    cooldown_seconds: float = 10.0
    baseline_run_id: str | None = None

    def __post_init__(self) -> None:
        integer(self.frequency_hz, "frequency_hz", 0, 6_000_000_000)
        integer(self.tolerance_hz, "tolerance_hz", 1, 250_000)
        if not 0 <= self.frequency_hz - self.tolerance_hz:
            raise ValueError("watch range extends below zero")
        if self.frequency_hz + self.tolerance_hz > 6_000_000_000:
            raise ValueError("watch range exceeds receiver tuning range")
        number(self.min_peak_power_dbfs, "min_peak_power_dbfs", -300, 0)
        number(self.min_detected_ms, "min_detected_ms", 0.001, 3_600_000)
        number(self.cooldown_seconds, "cooldown_seconds", 0.1, 3600)
        if self.baseline_run_id is not None:
            identifier(self.baseline_run_id)


def freeze_baseline(
    db: sqlite3.Connection, rule: FrequencyWatch, source: str, settings: dict[str, Any]
) -> dict[str, Any]:
    """Freeze a fully retained fixed capture in the watch startup transaction."""
    run = db.execute("SELECT * FROM captures WHERE run_id=?", (rule.baseline_run_id,)).fetchone()
    if run is None:
        raise ValueError("baseline unknown or expired")
    if run["status"] != "completed" or not run["summary"]:
        raise ValueError("baseline requires a completed fixed session with final health")
    if run["source"] != source or json.loads(run["settings"]) != settings:
        raise ValueError("baseline requires the same source, fixed tuning and detector settings")
    summary = json.loads(run["summary"])
    receiver = summary["receiver"]
    if (
        summary["status"] != "completed"
        or settings["sample_rate_hz"] <= 0
        or summary["processed_samples"] != summary["processed_frames"] * settings["fft_size"]
        or summary["sample_discontinuities"]
        or receiver["dropped_samples"]
        or receiver["invalid_transfers"]
        or (source == "hackrf" and summary["drop_accounting"] != "host_queue_only")
        or (source == "hackrf" and receiver["received_samples"] < summary["processed_samples"])
    ):
        raise ValueError("baseline has gaps or incomplete receiver health")
    if (
        summary["output_incomplete"]
        or summary["unwritten_final_observations"]
        or summary["omitted_regions"]
        or summary["track_capacity_evictions"]
    ):
        raise ValueError("baseline has omitted or incomplete observations")
    seconds = summary["processed_samples"] / settings["sample_rate_hz"]
    if seconds < MIN_BASELINE_SECONDS:
        raise ValueError(f"baseline requires at least {MIN_BASELINE_SECONDS} seconds of samples")

    # Count every track to detect pruning, including those outside the watch.
    # The sorted scan merges overlaps without retaining the individual frequencies.
    lo, hi = rule.frequency_hz - rule.tolerance_hz, rule.frequency_hz + rule.tolerance_hz
    ranges: list[list[int]] = []
    count = 0
    tracks = db.execute(
        "SELECT frequency_hz, state, json_extract(payload,'$.end_reason') FROM observations "
        "WHERE run_id=? ORDER BY frequency_hz",
        (rule.baseline_run_id,),
    )
    for frequency, state, reason in tracks:
        count += 1
        if state != "ended" or reason not in ("capture_end", "idle_timeout"):
            raise ValueError("baseline has partial or interrupted observations")
        left = max(lo, frequency - BASELINE_RADIUS_HZ)
        right = min(hi, frequency + BASELINE_RADIUS_HZ)
        if left > right:
            continue
        if ranges and left <= ranges[-1][1] + 1:
            ranges[-1][1] = right
        elif len(ranges) < MAX_EXCLUSIONS:
            ranges.append([left, right])
        else:
            raise ValueError("baseline has too many exclusion ranges")
    if count != summary["confirmed_tracks"]:
        raise ValueError("baseline observations pruned or incomplete")
    if ranges == [[lo, hi]]:
        raise ValueError("baseline excludes the entire watch interval. Choose a different band.")
    return {
        "baseline_started_at": run["started_at"],
        "baseline_sample_seconds": seconds,
        "baseline_confirmed_tracks": count,
        "baseline_radius_hz": BASELINE_RADIUS_HZ,
        "excluded_ranges_hz": ranges,
    }
