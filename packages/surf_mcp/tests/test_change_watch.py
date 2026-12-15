"""Fixed watch baselines with synthetic metadata and an isolated receiver lease."""

import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from surf_analysis.observation_store import ObservationRepository, Retention
from surf_analysis.watch import FrequencyWatch
from surf_mcp.controller import ReceiverController
from surf_mcp.receiver_lease import ReceiverBusyError, receiver_lease

FREQ = 304_000_000
SETTINGS = dict(
    center_freq_hz=FREQ + 500_000,
    sample_rate_hz=8_000_000,
    fft_size=2048,
    burst_threshold_db=18,
    dc_suppression_bins=5,
    observation_min_detections=3,
    observation_confirm_snr_db=30,
)


def track(run: str, index: int, offset: int) -> dict[str, Any]:
    return dict(
        schema_version="surf.signal_observation.v1",
        capture_id=run,
        source="simulated",
        observation_id=index,
        state="ended",
        end_reason="idle_timeout",
        first_seen=1.0,
        last_seen=1.01,
        duration_ms=10,
        detected_time_ms=10,
        detection_count=10,
        frequency_hz=FREQ + offset,
        frequency_min_hz=FREQ + offset,
        frequency_max_hz=FREQ + offset,
        mean_bandwidth_hz=20_000,
        peak_power_dbfs=-40,
        mean_peak_power_dbfs=-42,
        mean_noise_floor_dbfs=-90,
        detected_fraction=1,
        activity="brief",
        modulation_guess="UNKNOWN",
    )


def baseline(repo: ObservationRepository, *offsets: int, **changes: Any) -> str:
    run = repo.start_capture("simulated", SETTINGS, 12)
    for index, offset in enumerate(offsets, 1):
        repo.upsert(run, track(run, index, offset))
    summary = dict(
        type="capture_summary",
        capture_id=run,
        status="completed",
        elapsed_seconds=12,
        processed_frames=46_875,
        processed_samples=96_000_000,
        emitted_observations=len(offsets),
        confirmed_tracks=len(offsets),
        sample_discontinuities=0,
        omitted_regions=0,
        track_capacity_evictions=0,
        suppressed_tracks=0,
        suppressed_detections=0,
        unwritten_final_observations=0,
        output_incomplete=False,
        drop_accounting="unavailable",
        receiver=dict(
            received_samples=0, dropped_samples=0, invalid_transfers=0, queue_high_water_blocks=0
        ),
    )
    summary.update(changes)
    repo.finish_capture(run, summary["status"], summary)
    return run


def test_frozen_exclusions_still_apply_after_pruning_and_restart(tmp_path: Path) -> None:
    retention = Retention(max_captures=1)
    repo = ObservationRepository(tmp_path / "obs.db", retention)
    earlier = baseline(repo, 10_000, -110_000, 0, 150_000)
    rule = FrequencyWatch(FREQ, 100_000, baseline_run_id=earlier)
    run = repo.start_capture("simulated", SETTINGS, 60, rule)
    repo = ObservationRepository(repo.path, retention)
    with pytest.raises(ValueError, match="expired"):
        repo.receiver_status(earlier)
    for index, offset in enumerate([-100_000, -25_000, 35_000, 35_001, 45_000], 1):
        repo.upsert(run, track(run, index, offset))
    (alert,) = repo.list_alerts(run_id=run)["alerts"]
    assert alert["observation"]["frequency_hz"] == FREQ + 35_001
    assert alert["rule"]["baseline_run_id"] == earlier
    assert alert["rule"]["baseline_sample_seconds"] == 12
    assert alert["rule"]["excluded_ranges_hz"] == [
        [FREQ - 100_000, FREQ - 85_000],
        [FREQ - 25_000, FREQ + 35_000],
    ]


def test_healthy_empty_baseline_is_distinct_from_missing_coverage(tmp_path: Path) -> None:
    repo = ObservationRepository(tmp_path / "obs.db")
    rule = FrequencyWatch(FREQ, 100_000, baseline_run_id=baseline(repo))
    run = repo.start_capture("simulated", SETTINGS, 60, rule)
    assert repo.receiver_status(run)["watch"]["excluded_ranges_hz"] == []
    repo.upsert(run, track(run, 1, 0))
    assert repo.next_alert(run)["observation"]["frequency_hz"] == FREQ


@pytest.mark.parametrize(
    "changes",
    [
        dict(status="failed"),
        dict(status="cancelled"),
        dict(processed_samples=79_998_976, processed_frames=39_062),
        dict(omitted_regions=1),
        dict(sample_discontinuities=1),
        dict(track_capacity_evictions=1),
        dict(unwritten_final_observations=1),
        dict(output_incomplete=True),
        dict(
            receiver=dict(
                received_samples=96_000_000,
                dropped_samples=1,
                invalid_transfers=0,
                queue_high_water_blocks=1,
            )
        ),
    ],
)
def test_invalid_baseline_does_not_start_receiver(tmp_path: Path, changes: dict[str, Any]) -> None:
    repo = ObservationRepository(tmp_path / "obs.db")
    earlier = baseline(repo, 0, **changes)
    rule = FrequencyWatch(FREQ, 100_000, baseline_run_id=earlier)
    controller = ReceiverController(repo, Path(sys.executable))
    with (
        patch("surf_mcp.controller.collect") as collect,
        pytest.raises(ValueError, match="^baseline"),
    ):
        controller.start_frequency_watch(rule, 10, "simulated")
    collect.assert_not_called()
    assert repo.receiver_status()["run_id"] == earlier
    with receiver_lease():
        pass


def test_missing_incompatible_pruned_and_fully_masked_baselines(tmp_path: Path) -> None:
    repo = ObservationRepository(tmp_path / "obs.db", Retention(max_observations=1))
    earlier = baseline(repo, 0)
    rule = FrequencyWatch(FREQ, 100_000, baseline_run_id=earlier)
    with pytest.raises(ValueError, match="unknown or expired"):
        repo.start_capture("simulated", SETTINGS, 60, FrequencyWatch(FREQ, baseline_run_id="gone"))
    with pytest.raises(ValueError, match="same source"):
        repo.start_capture("hackrf", SETTINGS, 60, rule)
    for field in ("center_freq_hz", "burst_threshold_db"):
        with pytest.raises(ValueError, match="settings"):
            repo.start_capture("simulated", SETTINGS | {field: SETTINGS[field] + 1}, 60, rule)
    with pytest.raises(ValueError, match="entire watch"):
        repo.start_capture("simulated", SETTINGS, 60, FrequencyWatch(FREQ, baseline_run_id=earlier))
    baseline(repo, 50_000)
    with pytest.raises(ValueError, match="pruned"):
        repo.start_capture("simulated", SETTINGS, 60, rule)


def test_busy_receiver_wins_before_baseline_selection(tmp_path: Path) -> None:
    repo = ObservationRepository(tmp_path / "obs.db")
    controller = ReceiverController(repo, Path(sys.executable))
    with receiver_lease(), pytest.raises(ReceiverBusyError):
        controller.start_frequency_watch(
            FrequencyWatch(FREQ, baseline_run_id="gone"), 1, "simulated"
        )
    assert repo.receiver_status()["status"] == "not_monitored"
