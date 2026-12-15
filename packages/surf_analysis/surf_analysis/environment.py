"""Derive local frequency and timing hypotheses from retained fixed-tuning sessions."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterator
from heapq import nlargest
from itertools import pairwise
from statistics import median, median_low

from .activity import FOCUS_HZ, Record, Visit, burst_onsets, collect_visits
from .observation_store import ObservationRepository
from .observations import integer, number

Track = tuple[Visit, Record]
LAG_TOLERANCE_US = 128


def cadence_tolerance(period: float) -> float:
    """Allowed onset error in seconds for both history and a new prediction."""
    return min(0.2, max(0.005, period * 0.01))


def estimate_cadence(intervals_by_run: dict[str, list[float]]) -> Record:
    """Test observed intervals, allowing up to three missed bursts.

    At least three gaps and 75% consensus are required. At least half the
    matches must be direct, so a short arbitrary divisor cannot win. The
    returned jitter is the median absolute deviation in seconds per cycle.
    """
    gaps = sorted((gap, run) for run, values in intervals_by_run.items() for gap in values)
    count = len(gaps)
    result: Record = dict(
        period_s=None,
        jitter_s=None,
        interval_count=count,
        supporting_intervals=0,
        supporting_runs=0,
        direct_intervals=0,
    )
    if count < 3:
        return result

    # Direct matches occupy at least 3/8 of the data. Sample ranks rather
    # than scoring every gap against every other gap in long captures.
    def matches(period: float) -> list[tuple[float, str, int]]:
        tolerance = cadence_tolerance(period)
        matched = []
        for gap, run in gaps:
            cycles = round(gap / period)
            if 1 <= cycles <= 4 and abs(gap - period * cycles) <= tolerance:
                matched.append((gap / cycles, run, cycles))
        return matched

    best = (0, 0, 0.0)
    for candidate in sorted({gaps[i * (count - 1) // 8][0] for i in range(9)}):
        if candidate <= 0:
            continue
        inliers = matches(candidate)
        if len(inliers) * 4 < count * 3:
            continue
        period = round(median(value for value, _, _ in inliers), 6)
        if not period:
            continue
        support = matches(period)
        direct = sum(cycles == 1 for _, _, cycles in support)
        if len(support) < 3 or 4 * len(support) < count * 3 or direct * 2 < len(support):
            continue
        jitter = median(abs(value - period) for value, _, _ in support)
        score = len(support), direct, -jitter
        if score > best:
            best = score
            result.update(
                period_s=period,
                jitter_s=round(jitter, 6),
                supporting_intervals=len(support),
                direct_intervals=direct,
                supporting_runs=len({run for _, run, _ in support}),
            )
    return result


def _channels(records: list[Track]) -> Iterator[tuple[int, list[Track]]]:
    """Choose dense measured centers first. Never chain distant peaks via drift."""
    ordered = sorted(records, key=lambda item: item[1]["frequency_hz"])
    frequencies = [t["frequency_hz"] for _, t in ordered]
    candidates = []
    for hz in set(frequencies):
        i = bisect_left(frequencies, hz - FOCUS_HZ)
        j = bisect_right(frequencies, hz + FOCUS_HZ)
        center = frequencies[(i + j - 1) // 2]
        candidates.append((i - j, abs(center - hz), hz, i, j))
    used: set[int] = set()
    for _, _, hz, i, j in sorted(candidates):
        if hz in used:
            continue
        yield hz, [item for item in ordered[i:j] if item[1]["frequency_hz"] not in used]
        used.update(frequencies[i:j])


def _pattern(hz: int, records: list[Track]) -> tuple[Record, dict[str, int]]:
    visits = {v.run_id: v for v, _ in records}
    tracks = [t for _, t in records]
    by_run: dict[str, list[Record]] = defaultdict(list)
    for v, t in records:
        by_run[v.run_id].append(t)

    # Onset timing can corroborate across LO positions. Never mix gains,
    # detector thresholds or sample rates, or measure gaps across runs.
    by_settings: dict[tuple[tuple[str, float], ...], dict[str, list[float]]] = defaultdict(dict)
    bursts = {}
    for run, items in by_run.items():
        starts = burst_onsets(items)
        bursts[run] = len(starts)
        key = tuple(
            sorted((k, v) for k, v in visits[run].settings.items() if k != "center_freq_hz")
        )
        by_settings[key][run] = [b - a for a, b in pairwise(starts)]
    timing = max(
        (
            estimate_cadence(runs) | {"timing_settings": dict(key)}
            for key, runs in by_settings.items()
        ),
        key=lambda r: (r["supporting_runs"], r["direct_intervals"], r["interval_count"]),
        default=estimate_cadence({}),
    )
    evidence = [
        dict(
            run_id=v.run_id,
            started_at=v.started,
            kind=v.kind,
            seconds=round(v.seconds_at(hz), 3),
            bursts=bursts[v.run_id],
            limited=v.limited,
            center_freq_hz=v.settings.get("center_freq_hz"),
        )
        for v in nlargest(4, visits.values(), key=lambda v: v.started)
    ]
    summary = dict(
        frequency_hz=hz,
        runs=len(visits),
        tracks=len(tracks),
        bursts=sum(bursts.values()),
        min_frequency_hz=min((t["frequency_hz"] for t in tracks), default=None),
        max_frequency_hz=max((t["frequency_hz"] for t in tracks), default=None),
        first_seen=min((t["first_seen"] for t in tracks), default=None),
        last_seen=max((t["last_seen"] for t in tracks), default=None),
        peak_power_dbfs=round(max(t["peak_power_dbfs"] for t in tracks), 2) if tracks else None,
        median_span_ms=round(median((t["last_seen"] - t["first_seen"]) * 1000 for t in tracks), 3)
        if tracks
        else None,
        median_detected_ms=round(median(t["detected_time_ms"] for t in tracks), 3)
        if tracks
        else None,
        evidence=evidence,
        other_settings_intervals=sum(bursts.values()) - len(visits) - timing["interval_count"],
        **timing,
    )
    return summary, bursts


def _compare(covered: list[tuple[Visit, float]], bursts: dict[str, int]) -> Record:
    """Compare positive evidence or matched exposure at one tuning and detector setup."""
    if not covered:
        return dict(status="no_healthy_coverage")
    latest, seconds = covered[-1]
    current = bursts.get(latest.run_id, 0)
    report = dict(
        latest_run_id=latest.run_id, latest_seconds=round(seconds, 3), latest_bursts=current
    )
    for prior, baseline in reversed(covered[:-1]):
        if latest.kind != prior.kind or latest.settings != prior.settings:
            continue
        earlier = bursts.get(prior.run_id, 0)
        report.update(
            baseline_run_id=prior.run_id,
            baseline_seconds=round(baseline, 3),
            baseline_bursts=earlier,
        )
        if current and earlier:
            return dict(report, status="recurring")
        if latest.limited or prior.limited:
            return dict(report, status="inconclusive", reason="limited_evidence")
        if [c[:2] for c in latest.coverage] != [c[:2] for c in prior.coverage]:
            return dict(report, status="inconclusive", reason="different_frequency_coverage")
        if min(seconds, baseline) < 0.75 * max(seconds, baseline):
            return dict(report, status="inconclusive", reason="unequal_listening_time")
        return dict(
            report,
            status="newly_observed"
            if current
            else "earlier_only"
            if earlier
            else "no_retained_tracks",
        )
    return dict(report, status="no_compatible_baseline")


def _with_coverage(pattern: tuple[Record, dict[str, int]], visits: list[Visit]) -> Record:
    summary, bursts = pattern
    covered = [(v, s) for v in visits if (s := v.seconds_at(summary["frequency_hz"]))]
    return dict(
        summary,
        status="observed" if bursts else "no_retained_tracks" if covered else "no_healthy_coverage",
        healthy_seconds=round(sum(s for _, s in covered), 3),
        limited_runs=sum(v.limited for v, _ in covered),
        comparison=_compare(covered, bursts),
    )


def rank_patterns(visits: list[Visit], limit: int) -> list[Record]:
    """Prioritize direct timing support before session count or relative power."""
    integer(limit, "limit", 1, 8)
    usable = [v for v in visits if v.kind != "sweep" and v.coverage]
    records = [(v, t) for v in usable for t in v.tracks]
    ranked = nlargest(
        limit,
        (_pattern(hz, group) for hz, group in _channels(records)),
        key=lambda item: tuple(
            item[0][k]
            for k in (
                "supporting_runs",
                "direct_intervals",
                "runs",
                "bursts",
                "last_seen",
                "peak_power_dbfs",
            )
        ),
    )
    return [_with_coverage(item, usable) for item in ranked]


def envelope_lag(data: Record) -> int | None:
    """Use only measured 64 µs bins with a clear rise over the reference maximum."""
    lag = data.get("lag_us")
    if isinstance(lag, int) and lag % 64 == 0 and 4096 <= lag <= 80_000:
        if data.get("correlation", 0) >= max(0.15, 2 * data.get("reference_correlation", 1)):
            return lag
    return None


def lag_hypothesis(lags: list[tuple[int, str]], spectral_windows: int) -> Record | None:
    if len(lags) < 3:
        return None
    values = sorted(lag for lag, _ in lags)
    counts = {
        lag: bisect_right(values, lag + LAG_TOLERANCE_US)
        - bisect_left(values, lag - LAG_TOLERANCE_US)
        for lag in set(values)
    }
    best = max(counts.values())
    centers = [lag for lag, count in counts.items() if count == best]
    if max(centers) - min(centers) > LAG_TOLERANCE_US:
        return None  # Separate equally supported lags cannot supply a single prediction.
    center = median_low(centers)
    prediction = median_low([lag for lag in values if abs(lag - center) <= LAG_TOLERANCE_US])
    support = [run for lag, run in lags if abs(lag - prediction) <= LAG_TOLERANCE_US]
    runs = len(set(support))
    if len(support) < 3 or runs < 2 or len(support) * 3 <= spectral_windows:
        return None
    return dict(lag_us=prediction, supporting_windows=len(support), supporting_runs=runs)


def _focused_history(jobs: list[Record], hz: int) -> Record | None:
    """Summarize prior narrow attempts without copying decoded fields."""
    runs = set()
    peaks: list[int] = []
    lags = []
    outcomes: dict[str, int] = defaultdict(int)
    for job in jobs:
        for window in job.get("windows", []):
            trigger = window.get("trigger_frequency_hz")
            if trigger is None or abs(trigger - hz) > FOCUS_HZ:
                continue
            runs.add(job["run_id"])
            outcomes[window["outcome"]] += 1
            if data := window.get("burst_structure"):
                peaks.append(job["frequency_hz"] + data["peak_offset_hz"])
                if lag := envelope_lag(data):
                    lags.append((lag, job["run_id"]))
    if not runs:
        return None
    return dict(
        runs=len(runs),
        windows=sum(outcomes.values()),
        outcomes=dict(outcomes),
        spectral_windows=len(peaks),
        lag_hypothesis=lag_hypothesis(lags, len(peaks)),
        median_peak_hz=round(median(peaks)) if peaks else None,
        peak_span_hz=max(peaks) - min(peaks) if peaks else None,
    )


def environment_memory(
    repo: ObservationRepository,
    jobs: list[Record],
    source: str,
    start_freq_hz: int,
    end_freq_hz: int,
    *,
    target_hz: int | None = None,
    lookback_hours: float = 168,
    limit: int = 8,
) -> Record:
    """Rank repeating groups and independently summarize a requested narrow frequency."""
    integer(start_freq_hz, "start_freq_hz", 1_000_000, 6_000_000_000)
    integer(end_freq_hz, "end_freq_hz", start_freq_hz + 1, 6_000_000_000)
    number(lookback_hours, "lookback_hours", 0.01, 168)
    integer(limit, "limit", 1, 8)
    if source not in ("simulated", "hackrf-native"):
        raise ValueError("invalid source")
    if target_hz is not None:
        integer(target_hz, "target_hz", start_freq_hz, end_freq_hz)
    now = repo.clock()
    visits = collect_visits(
        repo, jobs, source, now - lookback_hours * 3600, start_freq_hz, end_freq_hz
    )
    fixed = [v for v in visits if v.kind != "sweep"]
    usable = [v for v in fixed if v.coverage]
    excluded = [v for v in fixed if not v.coverage]
    patterns = rank_patterns(usable, limit)
    target = None
    if target_hz is not None:
        nearby = [
            (v, t)
            for v in usable
            for t in v.tracks
            if abs(t["frequency_hz"] - target_hz) <= FOCUS_HZ
        ]
        center = median_low([t["frequency_hz"] for _, t in nearby]) if nearby else target_hz
        target = _with_coverage(_pattern(center, nearby), usable)
    focused = {v.run_id for v in usable if v.kind == "focused"}
    probes = [job for job in jobs if job["source"] == source and job["run_id"] in focused]
    for pattern in patterns:
        pattern["focused_history"] = _focused_history(probes, pattern["frequency_hz"])
    if target is not None and target_hz is not None:
        target["focused_history"] = _focused_history(probes, target_hz)
    return dict(
        source=source,
        start_freq_hz=start_freq_hz,
        end_freq_hz=end_freq_hz,
        target_hz=target_hz,
        lookback_hours=lookback_hours,
        as_of=now,
        tolerance_hz=FOCUS_HZ,
        status="observed"
        if patterns
        else "no_retained_tracks"
        if usable
        else "no_healthy_coverage",
        runs=len(fixed),
        usable_runs=len(usable),
        limited_runs=sum(v.limited for v in usable),
        excluded_runs=len(excluded),
        recent_exclusions=[
            dict(
                run_id=v.run_id,
                started_at=v.started,
                kind=v.kind,
                status=v.status,
                reason=v.exclusion_reason,
            )
            for v in reversed(excluded[-4:])
        ],
        sweep_runs=len(visits) - len(fixed),
        patterns=patterns,
        target=target,
        note="Retained fixed sessions only. Times are approximate. Sweeps and visits with gaps "
        "supply no timing. Lists can omit bursts. Cadence uses within-run gaps at compatible "
        "detector settings. Exposure includes all settings at each center. Frequency and timing "
        "cannot identify a transmitter or prove absence.",
    )
