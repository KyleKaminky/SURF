from pathlib import Path

from surf_analysis import RfEvent, SQLiteEventRepository


def make_event(frequency_hz: int, timestamp: float = 1.0) -> RfEvent:
    return RfEvent(
        schema_version="surf.rf_event.v1",
        frequency_hz=frequency_hz,
        timestamp=timestamp,
        power_db=-42.0,
        noise_floor_db=-70.0,
        bandwidth_hz=20_000,
        burst_detected=True,
        burst_duration_ms=10.0,
        modulation_guess="OOK",
        source="test",
    )


def test_persists_survey_events_and_summarizes_results(tmp_path: Path) -> None:
    repository = SQLiteEventRepository(tmp_path / "surf.sqlite3")
    repository.create_survey("survey_test", 433_000_000, 435_000_000, 60)
    repository.mark_survey_running("survey_test")
    repository.add_event(make_event(433_100_000, 1.0), survey_id="survey_test")
    repository.add_event(make_event(433_110_000, 1.5), survey_id="survey_test")
    repository.mark_survey_completed("survey_test")

    results = repository.survey_results("survey_test")

    assert results["survey"]["status"] == "completed"
    assert results["event_count"] == 2
    assert results["active_signals"][0]["burst_count"] == 2
    assert results["active_signals"][0]["center_frequency_hz"] == 433_105_000

