"""Rank measured survey peaks for bounded follow-up investigations."""

from __future__ import annotations

import sqlite3
from heapq import nsmallest
from typing import Any

from .families import TARGET_MATCH_HZ
from .history import SweepEvidence, compare_evidence, sweep_evidence
from .labels import MAX_LABELS, SignalLabels
from .observation_store import ObservationRepository
from .observations import integer

_HISTORY_REASONS = {
    "no_compatible_recent_sweep": "No earlier compatible sweep found in recent history.",
    "incomplete_or_pruned_history": "Incomplete retained history prevents comparison.",
    "no_shared_healthy_tuning": "The surveys lack shared healthy tuning here.",
    "unequal_listening_time": "Healthy listening times differ too much to judge novelty.",
    "candidate_or_detector_limit": "Detector or candidate limits may hide earlier activity.",
    "nearby_activity_across_bin_edge": "Earlier activity lies just across a bin edge.",
}


def _compare_previous(repository: ObservationRepository, run: SweepEvidence) -> dict[str, Any]:
    """Use the most recent compatible setup, regardless of what it detected."""
    recent = repository.list_recent_sweeps(limit=50, source=run.info["source"], finished_only=True)
    settings = run.info["settings"]
    for entry in recent["sweeps"]:
        if (
            entry["status"] != "completed"
            or entry["run_id"] == run.info["run_id"]
            or entry["finished_at"] > run.info["started_at"]
            or entry["start_freq_hz"] != settings["sweep_start_hz"]
            or entry["end_freq_hz"] != settings["sweep_end_hz"]
        ):
            continue
        try:
            session, dwells = repository.finished_sweep(entry["run_id"])
        except ValueError:  # The capture may have expired since listing.
            continue
        if session["settings"] == settings:
            return compare_evidence(sweep_evidence(session, dwells), run)
    return {"status": "unavailable", "reason": "no_compatible_recent_sweep"}


def _labels(repository: ObservationRepository, source: str) -> list[dict[str, Any]] | None:
    store = SignalLabels(repository)
    result = []
    try:
        if not store.path.exists():
            return []
        for offset in range(0, MAX_LABELS, 50):
            page = store.list(limit=50, offset=offset)
            for item in page["labels"]:
                evidence = item["evidence"]
                if evidence["source"] == source:
                    result.append(
                        {
                            "label_id": item["label_id"],
                            "user_label": item["user_label"],
                            "frequency_hz": evidence["frequency_hz"],
                            "run_id": evidence["run_id"],
                            "episode_id": evidence["episode_id"],
                        }
                    )
            if not page["has_more"]:
                break
    except (OSError, sqlite3.Error, ValueError):
        return None
    return result


def rank_sweep(
    repository: ObservationRepository, run_id: str, limit: int = 8
) -> list[dict[str, Any]]:
    """Rank healthy 50 kHz bins by dwell hits, comparable history, peak and track time.

    Frequency, bandwidth and timestamps describe the strongest retained episode.
    Summed detection time includes overlapping tracks and is not airtime.
    """
    integer(limit, "limit", 1, 50)
    session, dwells = repository.finished_sweep(run_id)
    if session["status"] != "completed":
        raise ValueError("ranking requires a completed sweep")
    run = sweep_evidence(session, dwells)
    if not run.bins:
        return []
    comparison = _compare_previous(repository, run)
    findings = {item["bin_start_hz"]: item for item in comparison.get("findings", [])}
    prior_run_id = comparison.get("earlier", {}).get("run_id")
    fallback = "inconclusive" if comparison["status"] == "insufficient_coverage" else "unavailable"
    labels = _labels(repository, session["source"])

    def priority(bucket: int) -> tuple[int, bool, float, float, int]:
        activity = run.bins[bucket]
        finding = findings.get(bucket, {})
        supported = (
            finding.get("outcome") in ("newly_observed", "recurring")
            and finding["comparable_listening"]
        )
        return (
            -activity.dwell_count,
            not supported,
            -activity.peak["peak_power_dbfs"],
            -activity.detected_ms,
            bucket,
        )

    results = []
    for bucket in nsmallest(limit, run.bins, key=priority):
        activity = run.bins[bucket]
        peak = activity.peak
        frequency = peak["frequency_hz"]
        finding = findings.get(bucket, {})
        history = finding.get("outcome", fallback)
        reason = finding.get("reason", comparison.get("reason"))
        comparable = finding.get("comparable_listening")
        dwell_unit = "dwell" if activity.dwell_count == 1 else "dwells"
        reasons = [
            f"Detected in {activity.dwell_count} healthy {dwell_unit} with a peak of "
            f"{peak['peak_power_dbfs']:.1f} dBFS and {activity.detected_ms:.2f} ms "
            "summed across tracks."
        ]
        if history == "recurring":
            exposure = "comparable" if comparable else "unequal"
            reasons.append(f"Both sweeps detected this bin with {exposure} listening time.")
        elif history == "newly_observed":
            reasons.append(
                "Only this sweep detected the bin under comparable listening conditions."
            )
        else:
            reasons.append(_HISTORY_REASONS.get(reason, "No usable comparison available."))
        nearby = sorted(
            (
                item
                for item in labels or []
                if abs(item["frequency_hz"] - frequency) <= TARGET_MATCH_HZ
            ),
            key=lambda item: abs(item["frequency_hz"] - frequency),
        )[:2]
        if labels is None:
            reasons.append("Personal labels could not be read.")
        elif nearby:
            reasons.append("Nearby personal labels describe saved episodes only.")
        results.append(
            {
                **peak,
                "bin_start_hz": bucket,
                "mean_bandwidth_hz": activity.mean_bandwidth_hz,
                "dwell_count": activity.dwell_count,
                "track_count": activity.track_count,
                "detected_ms": round(activity.detected_ms, 6),
                "history": history,
                "history_reason": reason,
                "comparable_listening": comparable,
                "prior_run_id": prior_run_id,
                "nearby_labels": nearby,
                "reasons": reasons,
            }
        )
    return results
