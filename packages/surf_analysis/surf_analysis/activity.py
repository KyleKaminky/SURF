"""Cross-session activity summaries. Keep intermittent visits and failed jobs explicit."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from statistics import median
from typing import Any

from .observation_store import ObservationRepository
from .sweep import DC_GUARD_HZ, EDGE_GUARD_HZ, dwell_coverage_bands

GROUP_HZ = 25_000
Record = dict[str, Any]


@dataclass
class Visit:
    run_id: str
    started: float
    kind: str
    status: str
    # Usable frequency intervals and sample time in each, excluding known gaps.
    coverage: list[tuple[int, int, float]] = field(default_factory=list)
    tracks: list[Record] = field(default_factory=list)
    limited: bool = False

    def seconds_at(self, frequency: int) -> float:
        return sum(s for lo, hi, s in self.coverage if lo <= frequency <= hi)


def _clean(health: Record | None) -> bool:
    return bool(health and not health["dropped_samples"] and not health["invalid_transfers"])


def collect_visits(
    repo: ObservationRepository, jobs: list[Record], source: str, since: float, lo: int, hi: int
) -> list[Visit]:
    """Read only terminal sessions. Coverage is conservative, even for a partial band."""
    visits: list[Visit] = []
    hardware = source == "hackrf-native"
    stored = "hackrf" if hardware else "simulated"
    # Avoid holding an exclusive pruning lock while aggregating sweep JSON.
    with repo._connection() as db:
        db.execute("BEGIN")
        sessions = db.execute(
            "SELECT * FROM captures WHERE source=? AND started_at>=? AND finished_at IS NOT NULL "
            "AND heartbeat>=? ORDER BY started_at DESC LIMIT ?",
            (
                stored,
                since,
                repo.clock() - repo.retention.max_age_seconds,
                repo.retention.max_captures,
            ),
        )
        for row in sessions:
            settings = json.loads(row["settings"])
            run = row["run_id"]
            visit = Visit(run, row["started_at"], "monitor", row["status"])
            rate = settings["sample_rate_hz"]
            summary = json.loads(row["summary"]) if row["summary"] else None
            if "sweep_start_hz" in settings:
                if hi < settings["sweep_start_hz"] or lo > settings["sweep_end_hz"]:
                    continue
                visit.kind = "sweep"
                total = 0
                for (payload,) in db.execute(
                    "SELECT payload FROM sweep_dwells WHERE run_id=?", (run,)
                ):
                    dwell = json.loads(payload)
                    total += dwell["processed_samples"]
                    if not dwell["coverage_valid"]:
                        visit.limited = True
                        continue
                    visit.coverage.extend(
                        (left, right, dwell["processed_samples"] / rate)
                        for left, right in dwell_coverage_bands(dwell)
                        if left <= hi and right >= lo
                    )
                    visit.tracks.extend(
                        t for t in dwell["candidates"] if lo <= t["frequency_hz"] <= hi
                    )
                    if (
                        dwell["confirmed_tracks"] > len(dwell["candidates"])
                        or dwell["omitted_regions"]
                        or dwell["track_capacity_evictions"]
                    ):
                        visit.limited = True
                if (
                    not summary
                    or total != summary["processed_samples"]
                    or summary["output_incomplete"]
                ):
                    visit.limited = True
            elif "inspect_frequency_hz" in settings or "wide_frequency_hz" in settings:
                continue  # Inspector components have different detector and timing semantics.
            else:
                center = settings["center_freq_hz"]
                edge = rate * 3 // 8 - EDGE_GUARD_HZ
                bands = [
                    (center - edge, center - DC_GUARD_HZ),
                    (center + DC_GUARD_HZ, center + edge),
                ]
                if not any(a <= hi and b >= lo for a, b in bands):
                    continue
                if (
                    not summary
                    or not summary["processed_samples"]
                    or summary["sample_discontinuities"]
                    or summary["output_incomplete"]
                    or (hardware and not _clean(summary["receiver"]))
                    or visit.status not in ("completed", "cancelled")
                ):
                    visit.limited = True
                else:
                    visit.coverage = [(a, b, summary["processed_samples"] / rate) for a, b in bands]
                    for (payload,) in db.execute(
                        "SELECT payload FROM observations WHERE run_id=? "
                        "AND frequency_hz BETWEEN ? AND ?",
                        (run, lo, hi),
                    ):
                        track = json.loads(payload)
                        if visit.seconds_at(track["frequency_hz"]):
                            visit.tracks.append(track)
                    count = db.execute(
                        "SELECT count(*) FROM observations WHERE run_id=?", (run,)
                    ).fetchone()[0]
                    visit.limited = bool(
                        summary["omitted_regions"]
                        or summary["track_capacity_evictions"]
                        or count < summary["confirmed_tracks"]
                    )
            visits.append(visit)

    for job in jobs:
        if job["source"] != source or job["started_at"] < since or "finished_at" not in job:
            continue
        if job.get("mode") == "discovery":
            a, b, kind = job["start_freq_hz"], job["end_freq_hz"], "discovery"
        else:
            a, b, kind = job["frequency_hz"] - 30_000, job["frequency_hz"] + 30_000, "probe"
        if b < lo or a > hi:
            continue
        if not hardware and not job.get("processed_samples"):
            continue  # The single-window offline sensor bypasses RF detection.
        visit = Visit(job["run_id"], job["started_at"], kind, job["status"])
        if (
            job["status"] == "completed"
            and job.get("processed_samples")
            and not job.get("sample_discontinuities")
            and (not hardware or _clean(job.get("final_receiver_health")))
        ):
            visit.coverage = [(a, b, job["processed_samples"] / job["sample_rate_hz"])]
            visit.tracks = [
                t for t in job.get("target_observations", []) if lo <= t["frequency_hz"] <= hi
            ]
        visit.limited = bool(
            not visit.coverage
            or job.get("observations_truncated")
            or job.get("omitted_regions")
            or job.get("track_capacity_evictions")
            or job.get("omitted_observation_updates")
        )
        visits.append(visit)
    return sorted(visits, key=lambda visit: visit.started)


def summarize_activity(visits: list[Visit], limit: int) -> tuple[Record, list[Record]]:
    groups: dict[int, list[tuple[Visit, Record]]] = defaultdict(list)
    for v in visits:
        for track in v.tracks:
            groups[(track["frequency_hz"] + GROUP_HZ // 2) // GROUP_HZ].append((v, track))
    findings = []
    for records in groups.values():
        best_visit, peak = max(records, key=lambda item: item[1]["peak_power_dbfs"])
        occurrences: dict[str, list[tuple[float, float]]] = defaultdict(list)
        for v, track in records:
            times = occurrences[v.run_id]
            if v.kind != "sweep":
                times.append((track["first_seen"], track["last_seen"]))
        intervals: list[float] = []
        for times in occurrences.values():
            # Merge overlapping peaks/sidebands within a single burst. Never bridge runs.
            starts: list[float] = []
            end = float("-inf")
            for first, last in sorted(times):
                if first > end + 0.15:
                    starts.append(first)
                end = max(end, last)
            intervals.extend(b - a for a, b in zip(starts, starts[1:], strict=False))
        findings.append(
            dict(
                frequency_hz=peak["frequency_hz"],
                peak_power_dbfs=round(peak["peak_power_dbfs"], 2),
                peak_run_id=best_visit.run_id,
                peak_first_seen=peak["first_seen"],
                tracks=len(records),
                runs=len(occurrences),
                first_seen=min(t["first_seen"] for _, t in records),
                last_seen=max(t["last_seen"] for _, t in records),
                interval_count=len(intervals),
                median_observed_interval_s=round(median(intervals), 3)
                if len(intervals) >= 2
                else None,
                intervals_s=intervals,
            )
        )
    findings.sort(key=lambda f: (-f["runs"], -f["tracks"], -f["peak_power_dbfs"]))
    selected = findings[:limit]
    for f in selected:
        f["healthy_seconds_at_peak"] = round(
            sum(v.seconds_at(f["frequency_hz"]) for v in visits), 3
        )
    usable = sum(bool(v.coverage) for v in visits)
    return {
        "status": "observed"
        if findings
        else "no_retained_tracks"
        if usable
        else "no_healthy_coverage",
        "runs": len(visits),
        "usable_runs": usable,
        "limited_runs": sum(v.limited for v in visits),
        "groups": len(findings),
        "group_width_hz": GROUP_HZ,
        "findings": [{k: v for k, v in f.items() if k != "intervals_s"} for f in selected],
        "note": "25 kHz groups can mix sources. Times are approximate. "
        "Exposure uses healthy sample time at each peak. "
        "Intervals are observed onset gaps in a single fixed session. "
        "Missing detections and different settings can bias these results.",
    }, selected
