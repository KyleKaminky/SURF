import sqlite3
from pathlib import Path
from typing import Any

import pytest
from surf_analysis.observation_store import DB_BUDGET_BYTES, ObservationRepository, Retention
from surf_analysis.observations import validate_observation
from surf_analysis.watch import FrequencyWatch


def settings() -> dict[str, Any]:
    return dict(
        center_freq_hz=304500000,
        sample_rate_hz=8000000,
        fft_size=2048,
        burst_threshold_db=18,
        dc_suppression_bins=5,
        observation_min_detections=3,
        observation_confirm_snr_db=30,
    )


def test_fixture_truth_is_allowed_only_for_simulated_inspection(tmp_path: Path) -> None:
    repo = ObservationRepository(tmp_path / "obs.db")
    inspection = settings() | {
        "inspect_frequency_hz": 303980000,
        "inspect_bandwidth_hz": 20000,
        "simulated_inspection_kind": "am",
    }
    run = repo.start_capture("simulated", inspection, 0.3)
    assert repo.receiver_status(run)["settings"]["simulated_inspection_kind"] == "am"
    for source, change in (
        ("hackrf", {}),
        ("simulated", {"simulated_inspection_kind": "unknown"}),
        ("simulated", {"simulated_inspection_kind": None}),
    ):
        with pytest.raises(ValueError):
            repo.start_capture(source, inspection | change, 0.3)
    with pytest.raises(ValueError):
        repo.start_capture("simulated", settings() | {"simulated_inspection_kind": "am"}, 0.3)


def observation(count: int = 3, **changes: Any) -> dict[str, Any]:
    return (
        dict(
            schema_version="surf.signal_observation.v1",
            capture_id="fixture",
            source="simulated",
            observation_id=1,
            state="active",
            end_reason=None,
            first_seen=100.0,
            last_seen=100 + count / 1000,
            duration_ms=float(count),
            detected_time_ms=float(count),
            detection_count=count,
            frequency_hz=304000000,
            frequency_min_hz=304000000,
            frequency_max_hz=304000000,
            mean_bandwidth_hz=20000,
            peak_power_dbfs=-40.0,
            mean_peak_power_dbfs=-42.0,
            mean_noise_floor_dbfs=-80.0,
            detected_fraction=1.0,
            activity="brief",
            modulation_guess="UNKNOWN",
        )
        | changes
    )


def test_upsert_not_append_and_reject_late_or_conflicting_updates(tmp_path: Path) -> None:
    repo = ObservationRepository(tmp_path / "obs.db")
    run = repo.start_capture("simulated", settings())
    assert repo.upsert(run, observation())
    assert repo.upsert(run, observation(4))
    assert not repo.upsert(run, observation(4))
    with pytest.raises(ValueError):
        repo.upsert(run, observation(3))
    with pytest.raises(ValueError):
        repo.upsert(run, observation(4, peak_power_dbfs=-39))
    ended = observation(4, state="ended", end_reason="idle_timeout")
    assert repo.upsert(run, ended)
    assert not repo.upsert(run, ended)
    with pytest.raises(ValueError):
        repo.upsert(run, observation(5))
    assert repo.storage_status()["observation_count"] == 1
    assert repo.band_summary(303000000, 305000000)["by_source"][0]["detection_count"] == 4
    assert repo.active()["signals"] == []


def test_retention_caps_rows_and_age_and_reuses_pages(tmp_path: Path) -> None:
    clock = [1000.0]
    repo = ObservationRepository(tmp_path / "obs.db", Retention(3, 2, 10), lambda: clock[0])
    run = repo.start_capture("simulated", settings())
    for i in range(20):
        repo.upsert(run, observation(observation_id=i + 1))
    stats = repo.storage_status()
    assert stats["observation_count"] == 3
    assert stats["pruned_observations"] == 17
    assert stats["raw_iq_stored"] is False
    assert repo.path.stat().st_size <= DB_BUDGET_BYTES
    clock[0] += 11
    assert repo.recent()["observations"] == []
    assert repo.storage_status()["observation_count"] == 0


def test_capture_cap_cascades_and_freshness_does_not_resurrect_old_tracks(tmp_path: Path) -> None:
    clock = [1000.0]
    repo = ObservationRepository(tmp_path / "obs.db", Retention(10, 2), lambda: clock[0])
    old = repo.start_capture("simulated", settings())
    repo.upsert(old, observation())
    assert len(repo.active()["signals"]) == 1
    clock[0] += 4
    assert repo.active()["signals"] == []
    assert repo.receiver_status()["status"] == "stale"
    newer = repo.start_capture("simulated", settings())
    assert repo.active()["signals"] == []
    with pytest.raises(ValueError):
        repo.upsert(old, observation(5))
    repo.finish_capture(newer, "completed")
    clock[0] += 1
    repo.start_capture("simulated", settings())
    assert repo.storage_status()["capture_count"] == 2
    assert repo.storage_status()["observation_count"] == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"iq": [1, 2]},
        {"capture_id": "x" * 10000},
        {"source": "unknown"},
        {"peak_power_dbfs": float("nan")},
        {"last_seen": float("inf")},
        {"detection_count": True},
        {"frequency_hz": 10**1000},
        {"state": "ended"},
        {"last_seen": 99},
        {"duration_ms": 500},
        {"modulation_guess": "FSK"},
        {"frequency_min_hz": 305000000},
    ],
)
def test_strict_boundary_rejects_raw_and_invalid_metadata(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        validate_observation(observation(**changes))


def test_limits_capture_binding_sources_and_existing_database_are_checked(tmp_path: Path) -> None:
    repo = ObservationRepository(tmp_path / "obs.db")
    run = repo.start_capture("simulated", settings())
    repo.upsert(run, observation())
    for data in (observation(capture_id="another"), observation(source="hackrf")):
        with pytest.raises(ValueError):
            repo.upsert(run, data)
    for limit in (-1, 0, 201, True):
        with pytest.raises(ValueError):
            repo.recent(limit)
        with pytest.raises(ValueError):
            repo.active(limit)
    with pytest.raises(ValueError):
        repo.band_summary(2, 1)
    with pytest.raises(ValueError):
        repo.recent(since_seconds=float("nan"))
    other = tmp_path / "legacy.db"
    with sqlite3.connect(other) as db:
        db.execute("CREATE TABLE rf_events (id INTEGER)")
    with pytest.raises(ValueError, match="dedicated database"):
        ObservationRepository(other)


def test_watch_filters_thresholds_cooldown_and_cumulative_duplicates(tmp_path: Path) -> None:
    clock = [1000.0]
    repo = ObservationRepository(tmp_path / "obs.db", clock=lambda: clock[0])
    run = repo.start_capture("simulated", settings(), 60, FrequencyWatch(304000000))
    repo.upsert(run, observation(3))
    assert repo.list_alerts()["alerts"] == []
    repo.upsert(run, observation(5))
    assert len(repo.list_alerts()["alerts"]) == 1
    clock[0] += 11
    repo.upsert(run, observation(10))
    assert len(repo.list_alerts()["alerts"]) == 1
    repo.upsert(
        run, observation(5, observation_id=2, peak_power_dbfs=-70, mean_peak_power_dbfs=-72)
    )
    repo.upsert(
        run,
        observation(
            5,
            observation_id=3,
            frequency_hz=305000000,
            frequency_min_hz=305000000,
            frequency_max_hz=305000000,
        ),
    )
    assert len(repo.list_alerts()["alerts"]) == 1
    repo.upsert(run, observation(5, observation_id=4))
    repo.upsert(run, observation(5, observation_id=5))
    assert len(repo.list_alerts()["alerts"]) == 2
    clock[0] += 10
    repo.upsert(run, observation(6, observation_id=5))
    alerts = repo.list_alerts(run_id=run)["alerts"]
    assert len(alerts) == 3
    assert alerts[0]["observation"]["source"] == "simulated"
    assert alerts[0]["rule"]["min_detected_ms"] == 5
    assert repo.list_alerts(run_id="unknown")["alerts"] == []
    assert (
        ObservationRepository(repo.path, clock=lambda: clock[0]).receiver_status(run)["watch"]
        is not None
    )


def test_alert_retention_does_not_realert_retained_tracks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("surf_analysis.observation_store.MAX_ALERTS", 2)
    clock = [1000.0]
    repo = ObservationRepository(tmp_path / "obs.db", Retention(10, 2, 10), lambda: clock[0])
    run = repo.start_capture(
        "simulated", settings(), 60, FrequencyWatch(304000000, cooldown_seconds=0.1)
    )
    for i in range(3):
        repo.upsert(run, observation(5, observation_id=i + 1))
        clock[0] += 1
    assert repo.storage_status()["alert_count"] == 2
    assert repo.storage_status()["pruned_alerts"] == 1
    repo.upsert(run, observation(6))
    assert repo.storage_status()["pruned_alerts"] == 1
    clock[0] += 11
    assert repo.list_alerts()["alerts"] == []
    assert repo.storage_status()["pruned_alerts"] == 3


@pytest.mark.parametrize(
    "changes",
    [
        {"frequency_hz": True},
        {"tolerance_hz": 0},
        {"frequency_hz": 0},
        {"min_detected_ms": float("nan")},
        {"min_peak_power_dbfs": float("inf")},
        {"cooldown_seconds": -1},
        {"tolerance_hz": 250001},
    ],
)
def test_watch_rejects_invalid_rules(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        FrequencyWatch(**({"frequency_hz": 304000000} | changes))


def test_additive_migration_and_stop_request_are_durable(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    repo = ObservationRepository(path)
    run = repo.start_capture("simulated", settings())
    repo.upsert(run, observation())
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE watch_alerts")
        db.execute("DROP TABLE watches")
        for table, column in (
            ("captures", "duration_seconds"),
            ("captures", "stop_requested"),
            ("observations", "watch_alerted"),
            ("storage_stats", "pruned_alerts"),
        ):
            db.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    reopened = ObservationRepository(path)
    assert reopened.recent()["observations"][0]["detection_count"] == 3
    assert reopened.request_stop(run)["stop_requested"] is True
    assert repo.stop_requested(run)
    repo.finish_capture(run, "cancelled")
    assert reopened.request_stop(run)["status"] == "cancelled"
    with pytest.raises(ValueError, match="unknown or expired"):
        reopened.receiver_status("unknown")


def test_classification_is_atomic_and_scoped_to_one_observed_window(tmp_path: Path) -> None:
    repo = ObservationRepository(tmp_path / "obs.db")
    run = repo.start_capture("simulated", settings())
    track = observation(100, state="ended", end_reason="capture_end")
    repo.upsert(run, track)
    valid = {
        "schema_version": "surf.modulation_evidence.v1",
        "observation_id": 1,
        "frequency_hz": 304_000_000,
        "window_start": 100.005,
        "window_duration_ms": 50,
        "channel_bandwidth_hz": 40_000,
        "analysis_sample_rate_hz": 125_000,
        "window_samples": 6121,
        "modulation": "BPSK",
        "family": "PSK",
        "confidence": 0.9,
        "probabilities": {"BPSK": 0.9, "QPSK": 0.1},
        "model": "mock",
        "model_version": "1",
        "inference_ms": 1.0,
        "windows_evaluated": 5,
        "status": "classified",
        "reason": "accepted",
        "entropy": 0.47,
        "margin": 0.8,
        "agreement": 1.0,
    }
    assert repo.attach_classifications(run, "other", "mock", [valid]) == 0
    for change in (
        {"iq": [1, 2]},
        {"status": "unknown"},
        {"model": "wrong"},
        {"window_start": 100.095},
        {"frequency_hz": 304_001_000},
        {"probabilities": {"BPSK": 1.1}},
        {"probabilities": {"BPSK": 0.7}},
        {"modulation": "QPSK"},
        {"family": "FM"},
        {"confidence": 0.2},
        {"window_samples": 0},
        {"inference_ms": float("nan")},
    ):
        with pytest.raises(ValueError):
            repo.attach_classifications(run, "fixture", "mock", [valid | change])
    with pytest.raises(ValueError):
        repo.attach_classifications(run, "fixture", "mock", [valid, valid])
    assert "amc" not in repo.recent()["observations"][0]
    assert repo.attach_classifications(run, "fixture", "mock", [valid]) == 1
    assert not repo.upsert(run, track)
    row = ObservationRepository(repo.path).recent()["observations"][0]
    assert row["amc"] == valid
    assert row["modulation_guess"] == "UNKNOWN"
    with pytest.raises(ValueError):
        repo.attach_classifications(run, "fixture", "mock", [valid])
