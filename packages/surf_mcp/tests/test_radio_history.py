from pathlib import Path

from surf_analysis.activity import Visit, collect_visits, summarize_activity
from surf_analysis.observation_store import ObservationRepository
from surf_mcp.radio_history import activity_report, readings

PEAK = 433_934_000
HEALTH = dict(dropped_samples=0, invalid_transfers=0)


def track(at, hz=PEAK):
    return dict(frequency_hz=hz, first_seen=at, last_seen=at + 0.15, peak_power_dbfs=-42)


def test_timing_merges_nearby_tracks_and_never_bridges_sessions_or_sweep_dwells():
    visits = [
        Visit(
            "one",
            0,
            "monitor",
            "completed",
            [(PEAK, PEAK, 91)],
            [track(1), track(1.2, PEAK + 1), track(44), track(87)],
        ),
        Visit("two", 95, "sweep", "completed", [(PEAK, PEAK, 2)], [track(96), track(97)]),
        Visit("three", 120, "discovery", "completed", [(PEAK, PEAK, 3)], [track(120)]),
    ]
    report, rows = summarize_activity(visits, 2)
    group = report["findings"][0]
    assert group["runs"] == 3 and group["tracks"] == 7
    assert rows[0]["intervals_s"] == [43, 43]
    assert group["median_observed_interval_s"] == 43
    assert group["healthy_seconds_at_peak"] == 96


def test_unobserved_is_distinct_from_quiet_and_truncated(tmp_path: Path):
    repo = ObservationRepository(tmp_path / "db", clock=lambda: 1000)
    job = dict(
        source="hackrf-native",
        mode="discovery",
        run_id="d",
        status="completed",
        started_at=800,
        finished_at=803,
        start_freq_hz=PEAK - 50000,
        end_freq_hz=PEAK + 50000,
        processed_samples=24000000,
        sample_rate_hz=8000000,
        final_receiver_health=HEALTH,
    )
    jobs = [
        job | dict(source="simulated"),
        job | dict(started_at=299),
        job | dict(sample_discontinuities=1),
        job | dict(status="failed"),
    ]
    visits = collect_visits(repo, jobs, "hackrf-native", 300, PEAK - 20, PEAK + 20)
    summary = summarize_activity(visits, 5)[0]
    assert summary["runs"] == summary["limited_runs"] == 2
    assert summary["status"] == "no_healthy_coverage"
    quiet = activity_report(repo, [job], PEAK - 20, PEAK + 20, 2, "hackrf-native", 5)
    assert quiet["status"] == "no_retained_tracks"
    limited = job | dict(track_capacity_evictions=1, target_observations=[track(801)])
    found = activity_report(repo, [limited], PEAK - 20, PEAK + 20, 2, "hackrf-native", 5)
    assert found["limited_runs"] == 1 and found["status"] == "observed"
    assert "Recorded HackRF" in Path(found["report_path"]).read_text()


def test_cancelled_before_first_sample_has_no_exposure(tmp_path: Path):
    repo = ObservationRepository(tmp_path / "db", clock=lambda: 1000)
    run = repo.start_capture(
        "simulated",
        dict(
            center_freq_hz=PEAK + 500000,
            sample_rate_hz=8000000,
            fft_size=2048,
            burst_threshold_db=18,
            dc_suppression_bins=5,
            observation_min_detections=3,
            observation_confirm_snr_db=30,
        ),
    )
    repo.finish_capture(
        run,
        "cancelled",
        dict(
            type="capture_summary",
            capture_id="demo",
            status="cancelled",
            elapsed_seconds=0,
            processed_samples=0,
            processed_frames=0,
            emitted_observations=0,
            confirmed_tracks=0,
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
    result = activity_report(repo, [], PEAK - 20, PEAK + 20, 2, "simulated", 5)
    assert result["status"] == "no_healthy_coverage"
    assert result["limited_runs"] == 1


def test_candidate_filter_deduplicates_within_window_and_separates_channels():
    fields = dict(model="Sensor", id=42, channel="A", temperature_C=12, mic="CRC")
    window = dict(
        outcome="decoded_candidate",
        start_offset_seconds=0.4,
        candidate_fields=[fields, fields, fields | dict(channel="B")],
    )
    job = dict(
        source="hackrf-native",
        run_id="d",
        status="completed",
        started_at=100,
        host_utc_anchor=101,
        final_receiver_health=HEALTH,
        windows=[window],
    )
    jobs = [
        job,
        job | dict(sample_discontinuities=1),
        job | dict(source="simulated"),
        job | dict(final_receiver_health=dict(HEALTH, dropped_samples=1)),
    ]
    results = readings(jobs, "temperature_C", "hackrf-native", 50, None, "42", None)
    assert set(results) == {("Sensor", "42", "A"), ("Sensor", "42", "B")}
    assert all(len(points) == 1 and points[0]["timestamp"] == 101.4 for points in results.values())


def test_followup_requires_separate_onsets_and_uses_an_actual_peak():
    from surf_mcp.discovery_report import _followup

    job = dict(
        mode="discovery",
        status="completed",
        source="hackrf-native",
        run_id="d",
        started_at=0,
        final_receiver_health=HEALTH,
    )
    tracks = [track(1), track(1.1, PEAK + 2)]
    assert _followup(job, tracks) is None
    tracks.extend([track(44), track(87, PEAK + 15) | dict(peak_power_dbfs=-33)])
    result = _followup(job, tracks)
    assert result and result["frequency_hz"] == PEAK + 15
    assert result["onsets"] == 3 and result["median_observed_interval_s"] == 43
    assert _followup(job | dict(sample_discontinuities=1), tracks) is None
    assert _followup(job | dict(source="simulated"), tracks) is None
