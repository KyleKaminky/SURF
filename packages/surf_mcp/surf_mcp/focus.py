"""Policy and evidence for a bounded, fixed-tuning burst investigation."""

from __future__ import annotations

from itertools import pairwise
from statistics import median

from surf_analysis.activity import (
    FOCUS_HZ,
    MAX_SHORTFALL_S,
    Record,
    Visit,
    burst_onsets,
    sample_time_shortfall,
)
from surf_analysis.environment import (
    cadence_tolerance,
    envelope_lag,
    estimate_cadence,
    lag_hypothesis,
    rank_patterns,
)

from .decoder_routes import SENSOR_BAND


def select_target(job: Record) -> None:
    """Freeze the hypothesis before acquiring any new measurements."""
    memory = job["memory"]
    if job["target_hz"] is not None:
        reason = "Test the requested frequency with a ±5 kHz trigger."
    elif job["source"] == "simulated":
        reason = "Use offline discovery to select a recurring fixture channel."
    elif prior := next((p for p in memory["patterns"] if p["period_s"]), None):
        job["target_hz"] = prior["frequency_hz"]
        memory["target"] = prior
        reason = (
            f"Selected the strongest recurrence in memory. {prior['supporting_intervals']} "
            f"onset gaps fit across {prior['supporting_runs']} sessions."
        )
    else:
        reason = "No supported period in memory. Search the band at one fixed tuning for repeats."
    history = (memory.get("target") or {}).get("focused_history") or {}
    job["lag_prediction"] = history.get("lag_hypothesis")
    if prediction := job["lag_prediction"]:
        reason += (
            f" Test the {prediction['lag_us'] / 1000:.3f} ms envelope lag seen in "
            f"{prediction['supporting_windows']} of {history['spectral_windows']} earlier windows."
        )
    job["selection_reason"] = reason


def _intervals(steps: list[Record]) -> dict[str, list[float]]:
    # A retune, a dropped block or a restart breaks the time axis.
    return {
        s["run_id"]: [b["offset_s"] - a["offset_s"] for a, b in pairwise(s["bursts"])]
        for s in steps
        if s.get("timing_usable")
    }


def _weak_centered(step: Record) -> bool:
    """Only narrow a weak channel when multiple windows support a central peak."""
    if step["details"]["decode_outcome"] != "no_message":
        return False
    peaks = []
    for window in step["windows"]:
        structure = window.get("burst_structure")
        if (
            structure
            and abs(structure["peak_offset_hz"]) <= 2000
            and structure["peak_change_db"] >= 3
            and window["burst_envelope"]["contrast_db"] < 15
        ):
            peaks.append(structure["peak_offset_hz"])
    return len(peaks) >= 2 and max(peaks) - min(peaks) <= 1000


def next_pass(job: Record, remaining: float) -> Record | None:
    """Choose only the next measurement. Stop after a control or a single recovery."""
    steps = job["steps"]
    target = job["target_hz"]
    simulated = job["source"] == "simulated"
    if remaining < (2 if simulated else 1) or len(steps) >= 3 or (steps and not target):
        return None
    focused = [s for s in steps if s["kind"] == "focused"]
    clean = [s for s in focused if s["timing_usable"]]
    if simulated and focused:
        return None
    prior = (job["memory"].get("target") or {}).get("period_s")
    measured = estimate_cadence(_intervals(steps))["period_s"]
    period = prior or next(
        (s["prediction"]["period_s"] for s in steps if s["prediction"]["period_s"]), measured
    )
    narrow = False
    reverse = False
    reason = job["selection_reason"]
    if len(clean) == 2:
        if not period or remaining < period + 1:
            return None
        reverse = True
        if any(s["prediction"]["status"] == "inconsistent" for s in clean):
            reason = "Timing disagreed with the prediction. Repeat the control."
        elif all(_weak_centered(s) for s in clean):
            narrow = True
            reason = (
                "Both tunings found weak central peaks without a message. Keep the last tuning "
                "and narrow the channel from 16 to 10 kHz to test the effect of less noise."
            )
        else:
            return None
    elif focused:
        if not clean:
            if len(focused) >= 2:
                return None
            reason = (
                "Timing was unusable. Repeat once at the original tuning to recover clean evidence."
            )
        else:
            reverse = True
            last = clean[-1]
            if not focused[-1]["timing_usable"]:
                reason = "The control had uncertain timing. Repeat once at the control tuning."
            elif not last["bursts"]:
                reason = "Target unseen. Recheck with the receiver tuned on the opposite side."
            elif last["prediction"]["status"] == "inconsistent":
                reason = "Gaps disagree with memory. Recheck at the opposite receiver offset."
            elif last["details"]["decode_outcome"] == "decoded_candidate":
                reason = "Change tuning to test for independent decoder and RF evidence."
            else:
                reason = "Shift tuning by 1 MHz. Does activity stay at the same RF frequency?"
    elif steps:
        reason = "Isolate the newly discovered channel and test it independently."
    # A cold start needs four onsets for an initial estimate. With a prior,
    # three onsets already let us test two fresh intervals before retuning.
    budget = min(120.0, remaining)
    if len(steps) == 1 and clean and period and _weak_centered(clean[0]):
        # Leave room for a filter comparison only if the control itself can
        # still sample three complete intervals at the predicted cadence.
        if remaining >= period * 4.5 + 1:
            budget = min(budget, max(10, 3.25 * period))
    elif not target:
        budget = min(budget, remaining * 0.48)
    elif not clean and len(steps) < 2 and remaining >= 30:
        desired = max(20.0, period * 3.3) if period else remaining * 0.58
        if not period or remaining >= 5 * period:
            budget = min(budget, desired, remaining * 0.65)
    if simulated:
        budget = 2
    return dict(
        kind="focused" if target else "discovery",
        target_hz=target,
        status="running",
        reason=reason,
        duration_seconds=budget,
        prediction=dict(
            period_s=period,
            basis="memory" if prior else "earlier_pass" if period else "none",
            tolerance_s=cadence_tolerance(period) if period else None,
            status="pending",
            tested=0,
            matches=0,
            direct_matches=0,
        ),
        tool="start_focus_pass",
        kwargs=dict(
            frequency_hz=target,
            source=job["source"],
            decode=job["decode"],
            reverse=reverse,
            narrow_filter=narrow,
            check_lag_us=(job.get("lag_prediction") or {}).get("lag_us"),
        ),
    )


def _test_prediction(step: Record) -> None:
    test = step["prediction"]
    period = test["period_s"]
    if not step["timing_usable"]:
        test["status"] = "unusable"
        return
    if not period:
        test["status"] = "unpredicted"
        return
    gaps = _intervals([step])[step["run_id"]]
    errors = []
    for gap in gaps:
        cycles = min(4, max(1, round(gap / period)))
        error = abs(gap - period * cycles)
        errors.append(error)
        if error <= test["tolerance_s"]:
            test["matches"] += 1
            test["direct_matches"] += int(cycles == 1)
    tested = len(gaps)
    test.update(
        tested=tested,
        max_error_s=round(max(errors), 6) if errors else None,
        status="insufficient"
        if tested < 2
        else "supported"
        if test["matches"] * 4 >= tested * 3 and test["direct_matches"] * 2 >= test["matches"]
        else "inconsistent",
    )


def _bursts(tracks: list[Record], anchor: float) -> list[Record]:
    starts = burst_onsets(tracks)
    groups: dict[float, list[Record]] = {first: [] for first in starts}
    for t in tracks:
        groups[max(first for first in starts if first <= t["first_seen"])].append(t)
    result = []
    for first, group in groups.items():
        peak = max(group, key=lambda t: t["peak_power_dbfs"])
        result.append(
            dict(
                offset_s=round(first - anchor, 6),
                frequency_hz=peak["frequency_hz"],
                peak_power_dbfs=round(peak["peak_power_dbfs"], 2),
                bandwidth_hz=peak["mean_bandwidth_hz"],
                span_ms=round((max(t["last_seen"] for t in group) - first) * 1000, 3),
                detected_ms=round(peak["detected_time_ms"], 3),
            )
        )
    return result


def evaluate_pass(job: Record, step: Record, result: Record) -> None:
    """Keep observations even if loss prevents their use for timing."""
    tracks = result.get("target_observations", [])
    health = result.get("final_receiver_health") or {}
    usable = bool(
        result["status"] == "completed"
        and result.get("sample_flow_verified")
        and result.get("sample_discontinuities") == 0
        and (
            job["source"] == "simulated"
            or (health.get("dropped_samples") == 0 and health.get("invalid_transfers") == 0)
        )
    )
    step["shortfall_s"] = round(sample_time_shortfall(result), 6)
    step["timing_usable"] = usable and step["shortfall_s"] <= MAX_SHORTFALL_S
    if usable and not step["timing_usable"]:
        step["timing_exclusion"] = "sample_time_shortfall"
    step["limited"] = bool(
        (result.get("retained_in_focus") or result.get("retained_in_band") or 0) > len(tracks)
        or result.get("omitted_observation_updates")
        or result.get("omitted_regions")
        or result.get("track_capacity_evictions")
    )
    step["center_freq_hz"] = result["center_freq_hz"]
    step["channel_bandwidth_hz"] = result.get("channel_bandwidth_hz")
    if step["kind"] == "discovery" and step["timing_usable"]:
        visit = Visit(
            result["run_id"],
            result["started_at"],
            "discovery",
            "completed",
            coverage=[(*SENSOR_BAND, step["sample_seconds"])],
            tracks=tracks,
        )
        ranked = rank_patterns([visit], 3)
        # The fixture has one intentionally repeated channel. In a real
        # search, never spend the next capture on a lone incidental peak.
        chosen = next((p for p in ranked if p["bursts"] >= 2), None)
        if chosen:
            job["target_hz"] = (
                chosen["frequency_hz"] if job["source"] != "simulated" else 433_920_000
            )
            job["selection_reason"] += (
                f" Discovery retained {chosen['bursts']} onsets around "
                f"{chosen['frequency_hz'] / 1e6:.6f} MHz."
            )
    target = job["target_hz"]
    near = [t for t in tracks if target and abs(t["frequency_hz"] - target) <= FOCUS_HZ]
    step["bursts"] = _bursts(near, result.get("host_utc_anchor", 0))
    step["windows"] = [
        dict(
            {
                k: w[k]
                for k in (
                    "frequency_hz",
                    "start_offset_seconds",
                    "trigger_frequency_hz",
                    "outcome",
                    "burst_envelope",
                    "burst_structure",
                    "worker_error",
                    "track_offset_hz",
                )
                if k in w
            },
            modulation_guess=w.get("provisional_inspection", {}).get("modulation_guess"),
        )
        for w in result.get("windows", [])
    ]
    _test_prediction(step)


def _structure(steps: list[Record]) -> Record | None:
    """Compare the same channel across independent windows, without joining time axes."""
    peaks = []
    changes = []
    tunings = set()
    lags = []
    tests = []
    contrast: dict[tuple[int, int], list[float]] = {}
    for s in steps:
        for w in s["windows"]:
            data = w.get("burst_structure")
            if not data or w.get("outcome") == "failed":
                continue
            center = s["center_freq_hz"]
            tunings.add(center)
            peaks.append(s["target_hz"] + data["peak_offset_hz"])
            changes.append(data["peak_change_db"])
            if lag := envelope_lag(data):
                lags.append((lag, s["run_id"]))
            if s["timing_usable"] and (test := data.get("lag_test")):
                tests.append((test, s["run_id"]))
            key = (center, s["channel_bandwidth_hz"])
            contrast.setdefault(key, []).append(w["burst_envelope"]["contrast_db"])
    if not peaks:
        return None
    group = lag_hypothesis(lags, len(peaks))
    if group and group["supporting_windows"] * 2 <= len(peaks):
        group = None
    check = None
    if tests:
        matches = [run for test, run in tests if envelope_lag(test)]
        check = dict(
            lag_us=tests[0][0]["lag_us"],
            tested=len(tests),
            matches=len(matches),
            supporting_runs=len(set(matches)),
            median_correlation=round(median(t["correlation"] for t, _ in tests), 3),
            median_reference=round(median(t["reference_correlation"] for t, _ in tests), 3),
        )
    comparison = None
    for center in tunings:
        standard = contrast.get((center, 16_000))
        narrow = contrast.get((center, 10_000))
        if standard and narrow:
            comparison = dict(
                standard_contrast_db=round(median(standard), 2),
                narrow_contrast_db=round(median(narrow), 2),
            )
    return dict(
        windows=len(peaks),
        tunings=len(tunings),
        median_peak_hz=round(median(peaks)),
        peak_span_hz=max(peaks) - min(peaks),
        median_peak_change_db=round(median(changes), 2),
        common_lag_us=group["lag_us"] if group else None,
        lag_windows=group["supporting_windows"] if group else 0,
        lag_test=check,
        filter_comparison=comparison,
    )


def conclude(job: Record) -> None:
    """Assess the prospective test separately from fitting the new measurements."""
    steps = job["steps"]
    usable = [s for s in steps if s.get("timing_usable")]
    stats = estimate_cadence(_intervals(usable))
    tested = [s["prediction"] for s in usable if s["prediction"]["tested"]]
    matches = sum(p["matches"] for p in tested)
    gaps = sum(p["tested"] for p in tested)
    direct = sum(p["direct_matches"] for p in tested)
    status = "insufficient"
    if gaps >= 2:
        status = (
            "supported"
            if matches * 4 >= gaps * 3
            and direct * 2 >= matches
            and all(p["status"] != "inconsistent" for p in tested)
            else "inconsistent"
        )
    elif not tested and stats["period_s"]:
        status = "estimated"
    bursts = [b for s in usable for b in s["bursts"]]
    focused = [
        s
        for s in steps
        if s["kind"] == "focused"
        and (s.get("timing_usable") or s.get("timing_exclusion") == "sample_time_shortfall")
    ]
    observed = [s for s in focused if s["bursts"]]
    tuning = "inconclusive"
    if job["source"] == "simulated":
        tuning = "simulated"
    elif len({s["center_freq_hz"] for s in observed}) > 1:
        tuning = "observed_at_both_tunings"
    elif len({s["center_freq_hz"] for s in focused}) > 1:
        tuning = "not_repeated_at_both_tunings"
    windows = [w for s in steps if s["kind"] == "focused" for w in s.get("windows", [])]
    candidates = sum(w["outcome"] == "decoded_candidate" for w in windows)
    failures = sum(w["outcome"] == "failed" for w in windows)
    findings = dict(
        stats,
        cadence_status=status,
        tested_intervals=gaps,
        matched_intervals=matches,
        direct_matches=direct,
        tuning_check=tuning,
        burst_count=len(bursts),
        window_count=len(windows),
        candidate_windows=candidates,
        failed_windows=failures,
        usable_passes=len(usable),
        excluded_passes=len(steps) - len(usable),
        clean_sample_seconds=round(sum(s["sample_seconds"] for s in usable), 6),
        structure=_structure(focused),
    )
    for key in ("frequency_hz", "span_ms", "detected_ms", "bandwidth_hz", "peak_power_dbfs"):
        findings[f"median_{key}"] = round(median(b[key] for b in bursts), 3) if bursts else None
    job["findings"] = findings
    if not usable:
        message = "No clean capture for timing."
        follow = "Check receiver health and sample flow before another measurement."
    elif not job["target_hz"]:
        message = "Discovery found no repeat to isolate."
        follow = "Listen longer at a fixed tuning or specify a measured frequency."
    elif not bursts:
        message = "No retained target onsets in clean captures."
        follow = "Try a longer fixed observation. Sparse activity can escape the detector."
    elif status == "supported":
        message = f"{matches} of {gaps} gaps fit the prior {tested[0]['period_s']:.3f} s interval."
        follow = "Compare with an independently timed event or a known device reading."
    elif status == "inconsistent":
        message = f"Only {matches} of {gaps} gaps matched. The earlier pattern is unresolved."
        follow = "Inspect for overlapping activity before assigning a period."
    elif stats["period_s"]:
        message = (
            f"New interval estimate of {stats['period_s']:.3f} s. Independent check still needed."
        )
        follow = "Use the new estimate in a fresh investigation."
    else:
        message = "Activity observed. Too little consistent timing for a period."
        follow = "Collect a longer fixed capture to test for repetition."
    if candidates:
        message += f" {candidates} focused windows returned unverified decoder candidates."
    elif failures:
        message += f" {failures} focused window checks failed."
    elif job["decode"] and windows:
        message += f" No message in {len(windows)} focused windows."
    elif job["decode"]:
        message += " No complete focused decoder window."
    job.update(conclusion=message, next_step=follow)
