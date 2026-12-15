"""Environmental memory on structured records without a receiver or IQ."""

from pathlib import Path

import pytest
from surf_analysis.activity import Visit, burst_onsets, collect_visits, sample_time_shortfall
from surf_analysis.environment import (
    environment_memory,
    estimate_cadence,
    rank_patterns,
)
from surf_analysis.observation_store import ObservationRepository, Retention
from test_observation_store import observation, settings

HZ, OTHER = 433_959_000, 433_976_000
LO, HI = 433_050_000, 434_790_000
SOURCE = "hackrf-native"
HEALTH = dict(dropped_samples=0, invalid_transfers=0)


@pytest.fixture
def repo(tmp_path: Path) -> ObservationRepository:
    return ObservationRepository(tmp_path / "db", clock=lambda: 10_000)


def track(t, hz=HZ, power=-66):
    return dict(
        first_seen=t,
        last_seen=t + 0.13,
        detected_time_ms=7.68,
        frequency_hz=hz,
        peak_power_dbfs=power,
    )


def visit(start, *times, **extra):
    return (
        dict(
            run_id=str(start),
            source=SOURCE,
            mode="discovery",
            start_freq_hz=LO,
            end_freq_hz=HI,
            started_at=start,
            finished_at=start + 100,
            status="completed",
            center_freq_hz=HI + 130_000,
            sample_rate_hz=8_000_000,
            burst_threshold_db=12,
            processed_samples=800_000_000,
            final_receiver_health=HEALTH,
            sample_discontinuities=0,
            target_observations=[track(start + t) for t in times],
            retained_in_band=len(times),
        )
        | extra
    )


def test_clean_fixed_visits_separate_nearby_channels_and_survive_restart(repo):
    first = visit(100, 3, 21.002, 39.001)
    first["target_observations"] += [track(129, OTHER, -40), track(179, OTHER + 100, -35)]
    latest = visit(800, 10, 28, 46, 82)
    latest["target_observations"] += [track(811, OTHER, -37), track(861, OTHER - 50, -33)]
    latest["target_observations"][0]["frequency_hz"] -= 1800
    jobs = [latest, first]
    memory = environment_memory(repo, jobs, SOURCE, LO, HI, target_hz=HZ)
    reopened = ObservationRepository(repo.path, clock=repo.clock)
    assert memory == environment_memory(reopened, jobs[::-1], SOURCE, LO, HI, target_hz=HZ)
    regular, louder = memory["patterns"]
    assert regular == memory["target"]
    assert louder["frequency_hz"] == OTHER and louder["period_s"] is None
    assert regular["runs"] == 2 and regular["bursts"] == 7
    assert regular["healthy_seconds"] == 200
    assert regular["period_s"] == pytest.approx(18)
    assert regular["jitter_s"] < 0.002
    assert regular["supporting_intervals"] == regular["interval_count"] == 5
    assert regular["direct_intervals"] == 4 and regular["supporting_runs"] == 2
    assert regular["median_span_ms"] == 130 and regular["median_detected_ms"] == 7.68
    assert regular["comparison"]["status"] == "recurring"
    assert regular["comparison"]["baseline_run_id"] == "100"
    assert [e["run_id"] for e in regular["evidence"]] == ["800", "100"]
    assert (
        environment_memory(repo, jobs, SOURCE, LO, HI, target_hz=OTHER, limit=1)["target"] == louder
    )


def test_omit_other_sources_stale_unfinished_and_unhealthy_cycles(repo):
    def session(start, **changes):
        return visit(start, 2, 7, 12, 17, **changes)

    unfinished = session(8_300)
    del unfinished["finished_at"]
    jobs = [
        session(101),
        session(8_000, source="simulated"),
        unfinished,
        session(8_400, sample_discontinuities=1),
        session(8_500, final_receiver_health=HEALTH | {"dropped_samples": 524288}),
        session(8_600, final_receiver_health=HEALTH | {"invalid_transfers": 1}),
        session(8_700, final_receiver_health=None),
        session(8_800, status="failed"),
        session(8_900, processed_samples=0),
    ]
    result = environment_memory(repo, jobs, SOURCE, LO, HI, lookback_hours=1, target_hz=HZ)
    assert result["status"] == result["target"]["status"] == "no_healthy_coverage"
    assert result["patterns"] == [] and result["target"]["period_s"] is None
    assert result["runs"] == result["excluded_runs"] == 6
    assert [e["reason"] for e in result["recent_exclusions"]] == [
        "no_sample_flow",
        "failed",
        "missing_receiver_health",
        "invalid_transfers",
    ]
    jobs.append(visit(9_000))
    fresh = environment_memory(repo, jobs, SOURCE, LO, HI, lookback_hours=1, target_hz=HZ)
    assert fresh["status"] == fresh["target"]["status"] == "no_retained_tracks"
    assert fresh["target"]["healthy_seconds"] == 100
    sim = environment_memory(repo, jobs, "simulated", LO, HI, lookback_hours=1)
    assert sim["runs"] == 1 and sim["patterns"][0]["period_s"] == 5


def test_monitor_history_marks_pruned_tracks_and_respects_dc_after_restart(tmp_path):
    clock = [1000.0]
    limits = Retention(max_observations=4)
    original = ObservationRepository(tmp_path / "obs", limits, clock=lambda: clock[0])
    run = original.start_capture("simulated", settings())
    for index in range(5):
        clock[0] += 3
        original.upsert(
            run,
            observation(observation_id=index + 1, first_seen=clock[0], last_seen=clock[0] + 0.003),
        )
    clock[0] += 1
    original.finish_capture(
        run,
        "completed",
        dict(
            type="capture_summary",
            capture_id="fixture",
            status="completed",
            elapsed_seconds=16,
            processed_frames=62500,
            processed_samples=128_000_000,
            emitted_observations=5,
            confirmed_tracks=5,
            suppressed_tracks=0,
            suppressed_detections=0,
            omitted_regions=0,
            track_capacity_evictions=0,
            unwritten_final_observations=0,
            output_incomplete=False,
            sample_discontinuities=0,
            drop_accounting="unavailable",
            receiver=dict(**HEALTH, received_samples=0, queue_high_water_blocks=0),
        ),
    )
    reopened = ObservationRepository(original.path, limits, clock=original.clock)
    result = environment_memory(
        reopened, [], "simulated", 303_000_000, 305_000_000, target_hz=settings()["center_freq_hz"]
    )
    assert result["target"]["status"] == "no_healthy_coverage"
    [pattern] = result["patterns"]
    assert pattern["runs"] == pattern["limited_runs"] == 1
    assert pattern["period_s"] == 3 and pattern["bursts"] == 4
    assert pattern["evidence"][0]["run_id"] == run


def test_no_phase_across_tunings_or_settings_and_no_unmatched_comparison(repo):
    jobs = [visit(100, 1, 10, 19), visit(300, 8, 17, burst_threshold_db=18)]
    target = environment_memory(repo, jobs, SOURCE, LO, HI, target_hz=HZ)["target"]
    assert target["period_s"] is None and target["other_settings_intervals"] == 1
    assert target["comparison"]["status"] == "no_compatible_baseline"
    jobs[1].update(burst_threshold_db=12, center_freq_hz=HI + 250_000)
    target = environment_memory(repo, jobs, SOURCE, LO, HI, target_hz=HZ)["target"]
    assert target["period_s"] == 9 and target["interval_count"] == 3
    assert target["comparison"]["status"] == "no_compatible_baseline"


@pytest.mark.parametrize(
    ("prior", "expected"),
    [
        (visit(100, retained_in_band=2), "inconclusive"),
        (visit(100, track_capacity_evictions=1), "inconclusive"),
        (visit(100, omitted_regions=8), "inconclusive"),
        (visit(100, start_freq_hz=HZ), "inconclusive"),
        (visit(100, processed_samples=100_000_000), "inconclusive"),
        (visit(100, observations_truncated=True), "newly_observed"),
    ],
)
def test_one_sided_activity_requires_comparable_settings_and_retention(repo, prior, expected):
    jobs = [prior, visit(300, 2)]
    target = environment_memory(repo, jobs, SOURCE, LO, HI, target_hz=HZ)["target"]
    assert target["comparison"]["status"] == expected


def test_focused_gate_preserves_target_exposure_only(repo):
    job = visit(
        100,
        5,
        23,
        41,
        59,
        mode="focused",
        frequency_hz=HZ,
        observations_truncated=True,
        retained_in_focus=4,
    )
    job["neighboring_observations"] = [track(100, OTHER)]
    memory = environment_memory(repo, [job], SOURCE, LO, HI, target_hz=OTHER)
    assert memory["patterns"][0]["period_s"] == 18
    assert memory["target"]["status"] == "no_healthy_coverage"
    assert memory["limited_runs"] == 0
    job.update(retained_in_focus=5)
    [fixed] = collect_visits(repo, [job], SOURCE, 0, LO, HI)
    assert fixed.limited and fixed.seconds_at(HZ - 5000) == fixed.seconds_at(HZ + 5000) == 100
    assert fixed.seconds_at(HZ + 5001) == 0


def test_shortfall_uses_received_samples_and_preserves_explicit_loss_reason(repo):
    job = visit(
        100,
        14.747648,
        32.867584,
        50.501632,
        mode="focused",
        frequency_hz=HZ,
        duration_seconds=58.499584,
        processed_samples=464_297_984,
        final_receiver_health=HEALTH | {"received_samples": 464_388_096},
    )
    assert sample_time_shortfall(job) == 0.451072
    result = environment_memory(repo, [job], SOURCE, LO, HI)
    assert result["recent_exclusions"][0]["reason"] == "sample_time_shortfall"
    assert not result["patterns"]
    job["final_receiver_health"]["dropped_samples"] = 2048
    [lost] = collect_visits(repo, [job], SOURCE, 0, LO, HI)
    assert lost.exclusion_reason == "dropped_samples"
    job["final_receiver_health"] = HEALTH | {"received_samples": 466_396_672}
    [boundary] = collect_visits(repo, [job], SOURCE, 0, LO, HI)
    assert sample_time_shortfall(job) == 0.2
    assert boundary.seconds_at(HZ) == 58.037248
    assert sample_time_shortfall(job | {"source": "simulated"}) == 0
    assert sample_time_shortfall(job | {"final_receiver_health": HEALTH}) == 0
    assert sample_time_shortfall(job | {"duration_seconds": 58}) == 0


def test_automatic_selection_uses_known_coverage_and_never_sweep_onsets():
    tracks = [track(i) for i in range(1, 10)]
    fixed = Visit("a", 0, "discovery", "completed", [(LO, HI, 10)], tracks)
    swept = Visit("b", 0, "sweep", "completed", [(LO, HI, 10)], tracks)
    failed = Visit("c", 0, "probe", "failed", [], tracks)
    assert not rank_patterns([swept, failed], 1)
    [cold] = rank_patterns([fixed], 1)
    assert cold["period_s"] == 1 and cold["supporting_runs"] == 1


def test_multiple_tracks_can_be_one_burst_and_interval_multiples_do_not_create_cadence():
    assert burst_onsets([track(1.4), track(1), track(1.22), track(1.8)]) == [1, 1.8]
    for gaps in ([], [18], [18, 18], [18, 36, 54, 72], [18, 18, 33, 42, 18], [1, 5, 1, 1.5]):
        assert estimate_cadence({"run": gaps})["period_s"] is None
    result = estimate_cadence({"a": [18, 18, 36], "b": [13]})
    assert result["period_s"] == 18 and result["supporting_intervals"] == 3
    assert result["supporting_runs"] == 1 and result["direct_intervals"] == 2


def test_bounded_lookback_and_target_validation(repo):
    for arguments in (dict(limit=9), dict(target_hz=LO - 1), dict(lookback_hours=169)):
        with pytest.raises(ValueError):
            environment_memory(repo, [], SOURCE, LO, HI, **arguments)
    with pytest.raises(ValueError, match="source"):
        environment_memory(repo, [], "hackrf", LO, HI)


def test_focused_attempts_exclude_other_channels_and_uncertain_timing(repo):
    def capture(start, hz, outcome, gap=0):
        return visit(
            start,
            mode="focused",
            frequency_hz=hz,
            sample_discontinuities=gap,
            target_observations=[track(start + 1, hz)],
            retained_in_focus=1,
            windows=[
                dict(
                    trigger_frequency_hz=hz,
                    outcome=outcome,
                    burst_structure=dict(peak_offset_hz=-610),
                    candidate_fields=[dict(model="unverified text")],
                )
            ],
        )

    jobs = [
        capture(100, HZ, "no_message"),
        capture(200, OTHER, "decoded_candidate"),
        capture(300, HZ, "decoded_candidate", gap=1),
        capture(400, HZ + 200, "not_requested"),
    ]
    result = environment_memory(repo, jobs, SOURCE, LO, HI, target_hz=HZ)
    assert result["target"]["focused_history"] == dict(
        runs=2,
        windows=2,
        outcomes=dict(no_message=1, not_requested=1),
        spectral_windows=2,
        lag_hypothesis=None,
        median_peak_hz=HZ - 510,
        peak_span_hz=200,
    )
    assert "unverified text" not in str(result)


def test_lag_prediction_uses_multiple_runs_and_rejects_competing_or_weak_peaks(repo):
    def capture(start, *lags, correlation=0.15, reference=0.075):
        return visit(
            start,
            1,
            mode="focused",
            frequency_hz=HZ,
            retained_in_focus=1,
            windows=[
                dict(
                    trigger_frequency_hz=HZ,
                    outcome="no_message",
                    burst_structure=dict(
                        peak_offset_hz=-610,
                        lag_us=lag,
                        correlation=correlation,
                        reference_correlation=reference,
                    ),
                )
                for lag in lags
            ],
        )

    def hypothesis(*jobs):
        result = environment_memory(repo, list(jobs), SOURCE, LO, HI, target_hz=HZ)
        return result["target"]["focused_history"]["lag_hypothesis"]

    first = capture(100, 45184, 45248, 45184)
    second = capture(200, 45312)
    assert hypothesis(first) is None
    assert hypothesis(first, second) == dict(lag_us=45184, supporting_windows=4, supporting_runs=2)
    assert hypothesis(first, capture(200, 45184, 45184, correlation=0.149)) is None
    assert hypothesis(first, capture(200, 45184, 45184, reference=0.08)) is None
    assert hypothesis(first, capture(200, 45185)) is None
    pair = [capture(100, 45184, 45248), capture(200, 45184)]
    assert hypothesis(*pair, capture(300, 4928, 4928), capture(400, 4864)) is None
    assert (
        hypothesis(
            *pair,
            capture(300, 4928, 4928, 4928, correlation=0.05),
            capture(400, 6144, 6144, 6144, correlation=0.05),
        )
        is None
    )
