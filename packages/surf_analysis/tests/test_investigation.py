"""Investigation ranking on controlled sweep metadata without a receiver."""

from pathlib import Path

import pytest
from surf_analysis.investigation import rank_sweep
from surf_analysis.labels import SignalLabels
from surf_analysis.observation_store import ObservationRepository
from surf_analysis.sweep import plan_centers

START, END, RATE = 303_000_000, 307_000_000, 8_000_000
BASE = 304_970_000
SAMPLES = 3906 * 2048
CENTERS, RADIUS = plan_centers(START, END, RATE)


@pytest.fixture
def repo(tmp_path: Path) -> ObservationRepository:
    return ObservationRepository(tmp_path / "survey.db")


def sweep(
    repo: ObservationRepository,
    *visits: list[tuple[int, float, int]],
    bad: int | None = None,
    limited: bool = False,
    threshold: int = 18,
    source: str = "simulated",
    status: str = "completed",
) -> str:
    """Each visit contains (measured frequency, peak dBFS, detected ms) tracks."""
    settings = dict(
        center_freq_hz=CENTERS[0],
        sample_rate_hz=RATE,
        fft_size=2048,
        burst_threshold_db=threshold,
        dc_suppression_bins=5,
        observation_min_detections=3,
        observation_confirm_snr_db=30,
        sweep_start_hz=START,
        sweep_end_hz=END,
        sweep_dwell_seconds=1,
    )
    run = repo.start_capture(source, settings, len(visits))
    common = dict(
        capture_id=run + "-fixture",
        receiver=dict(
            received_samples=SAMPLES * len(visits),
            dropped_samples=0,
            invalid_transfers=0,
            queue_high_water_blocks=0,
        ),
        omitted_regions=int(limited),
        suppressed_tracks=0,
        suppressed_detections=0,
        track_capacity_evictions=0,
    )
    for i, visit in enumerate(visits):
        center = CENTERS[i % len(CENTERS)]
        start = repo.clock() - len(visits) + i
        tracks = [
            dict(
                observation_id=index,
                first_seen=start,
                last_seen=start + ms / 1000,
                frequency_hz=freq,
                detected_time_ms=ms,
                detection_count=ms,
                mean_bandwidth_hz=10_000 + index,
                peak_power_dbfs=dbfs,
                mean_noise_floor_dbfs=-85,
                activity="brief",
                modulation_guess="UNKNOWN",
            )
            for index, (freq, dbfs, ms) in enumerate(visit, 1)
        ]
        repo.add_sweep_dwell(
            run,
            dict(
                **common,
                schema_version="surf.sweep_dwell.v1",
                source=source,
                sequence=i,
                center_index=i % len(CENTERS),
                cycle_index=i // len(CENTERS),
                started_at=start,
                ended_at=start + 1,
                center_freq_hz=center,
                usable_start_hz=max(START, center - RADIUS),
                usable_end_hz=min(END, center + RADIUS),
                dc_exclusion_hz=50_000,
                requested_dwell_seconds=1,
                settled_samples=0,
                processed_frames=3906,
                processed_samples=SAMPLES,
                coverage_valid=i != bad,
                sample_discontinuities=int(i == bad),
                confirmed_tracks=len(visit),
                candidates=tracks,
            ),
        )
    repo.finish_capture(
        run,
        status,
        dict(
            **common,
            type="capture_summary",
            status="completed",
            elapsed_seconds=len(visits),
            processed_frames=3906 * len(visits),
            processed_samples=SAMPLES * len(visits),
            emitted_observations=0,
            unwritten_final_observations=0,
            output_incomplete=False,
            drop_accounting="host_queue_only" if source == "hackrf" else "unavailable",
            sample_discontinuities=int(bad is not None),
            confirmed_tracks=sum(map(len, visits)),
        ),
    )
    return run


def test_distinct_visits_then_peak_then_summed_time_and_stable_ties(
    repo: ObservationRepository,
) -> None:
    run = sweep(
        repo,
        [(BASE, -45, 10), (BASE + 500, -60, 10)],
        [
            (BASE + 100_000, -12, 12),
            (BASE + 400_000, -16, 20),
            (BASE + 300_000, -16, 20),
            (BASE + 200_000, -16, 10),
            (BASE + 101_000, -20, 15),
            (BASE + 102_000, -20, 40),
            (BASE + 800, -42, 50),
        ],
        [(BASE + 500_000, -2, 300)],
        bad=2,
    )
    rows = rank_sweep(repo, run)
    assert [row["frequency_hz"] - BASE for row in rows] == [800, 100_000, 300_000, 400_000, 200_000]
    strongest = rows[0]
    assert strongest["episode_id"] == "dwell:1:track:7"
    assert strongest["mean_bandwidth_hz"] == 10_007
    assert strongest["bin_start_hz"] == 304_950_000
    assert strongest["dwell_count"] == 2 and strongest["track_count"] == 3
    assert strongest["detected_ms"] == 70 and strongest["peak_power_dbfs"] == -42
    assert strongest["history"] == "unavailable"
    assert strongest["history_reason"] == "no_compatible_recent_sweep"
    assert strongest["comparable_listening"] is None
    assert not SignalLabels(repo).path.exists()
    assert rank_sweep(repo, run, limit=1) == rows[:1]


def test_history_uses_previous_compatible_run_and_limits_label_context(
    repo: ObservationRepository,
) -> None:
    previous = sweep(repo, [(BASE - 5000, -40, 10), (BASE + 4000, -45, 10), (BASE, -50, 10)])
    sweep(repo, [], threshold=22)
    other_source = sweep(repo, [(BASE, -30, 30)], source="hackrf")
    current = sweep(repo, [(BASE, -34, 20), (BASE + 200_000, -48, 20)])
    sweep(repo, [])
    labels = SignalLabels(repo)
    for index in range(1, 4):
        labels.save(previous, f"dwell:0:track:{index}", f"my note {index}")
    labels.save(other_source, "dwell:0:track:1", "another source")
    recurring, new = rank_sweep(ObservationRepository(repo.path), current)
    assert recurring["prior_run_id"] == new["prior_run_id"] == previous
    assert recurring["history"] == "recurring" and recurring["comparable_listening"]
    assert new["history"] == "newly_observed" and new["history_reason"] is None
    assert [item["user_label"] for item in recurring["nearby_labels"]] == ["my note 3", "my note 2"]
    assert not new["nearby_labels"]
    assert all("my note" not in reason for reason in recurring["reasons"])


def test_comparable_evidence_breaks_dwell_tie_without_assuming_absence(
    repo: ObservationRepository,
) -> None:
    sweep(repo, [(BASE, -25, 10)], limited=True)
    current = sweep(repo, [(BASE + 200_000, -10, 10), (BASE + 500, -50, 10)])
    first, second = rank_sweep(repo, current)
    assert first["history"] == "recurring"
    assert second["history"] == "inconclusive"
    assert second["history_reason"] == "candidate_or_detector_limit"
    assert any("limits" in reason for reason in second["reasons"])


@pytest.mark.parametrize(
    "bad,reason",
    [
        (None, "unequal_listening_time"),
        (0, "no_shared_healthy_tuning"),
    ],
)
def test_gaps_do_not_claim_novelty(
    repo: ObservationRepository, bad: int | None, reason: str
) -> None:
    sweep(repo, [], bad=bad)
    [candidate] = rank_sweep(repo, sweep(repo, [(BASE, -40, 10)], []))
    assert candidate["history"] == "inconclusive" and candidate["history_reason"] == reason


def test_history_includes_bins_beyond_first_page(repo: ObservationRepository) -> None:
    frequencies = [
        freq
        for freq in range(303_220_000, 306_800_000, 50_000)
        if min(abs(c - freq) for c in CENTERS) > 50_000
    ][:56]
    tracks = [(freq, -30.0, 10) for freq in frequencies]
    visits = [tracks[i : i + 8] for i in range(0, len(tracks), 8)]
    quiet = (frequencies[-1], -70.0, 10)
    visits[-1][-1] = quiet
    sweep(repo, *visits, [quiet])
    current = sweep(repo, *visits, [quiet])
    [winner] = rank_sweep(repo, current, limit=1)
    assert winner["frequency_hz"] == quiet[0] and winner["history"] == "recurring"


def test_invalid_and_empty_sweeps(repo: ObservationRepository) -> None:
    assert rank_sweep(repo, sweep(repo, [(BASE, -25, 10)], bad=0)) == []
    empty = sweep(repo, [])
    assert rank_sweep(repo, empty) == []
    for limit in (0, 51, True):
        with pytest.raises(ValueError, match="limit"):
            rank_sweep(repo, empty, limit)
    with pytest.raises(ValueError, match="completed"):
        rank_sweep(repo, sweep(repo, [(BASE, -30, 10)], status="cancelled"))


def test_incomplete_history_is_not_skipped_to_manufacture_novelty(
    repo: ObservationRepository,
) -> None:
    old = sweep(repo, [])
    prior = repo.start_capture("simulated", repo.receiver_status(old)["settings"], 1)
    repo.finish_capture(prior, "completed")
    [row] = rank_sweep(repo, sweep(repo, [(BASE, -35, 20)]))
    assert row["prior_run_id"] == prior
    assert row["history"] == "unavailable"
    assert row["history_reason"] == "incomplete_or_pruned_history"


def test_nearby_bin_and_unreadable_labels_do_not_invent_a_match(
    repo: ObservationRepository,
) -> None:
    sweep(repo, [(304_999_500, -20, 10)])
    run = sweep(repo, [(305_000_500, -20, 10)])
    SignalLabels(repo).path.write_text("invalid database")
    [row] = rank_sweep(repo, run)
    assert row["history"] == "inconclusive"
    assert row["history_reason"] == "nearby_activity_across_bin_edge"
    assert row["nearby_labels"] == []
    assert any("could not be read" in reason for reason in row["reasons"])
