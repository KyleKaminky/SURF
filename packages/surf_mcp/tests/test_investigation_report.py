from html import escape
from pathlib import Path
from typing import Any

import pytest
from surf_mcp.investigation_report import write_investigation


def job() -> dict[str, Any]:
    return {
        "run_id": "inv-123",
        "source": "simulated",
        "status": "completed",
        "started_at": 0,
        "start_freq_hz": 433_050_000,
        "end_freq_hz": 434_790_000,
        "decode": True,
        "sweep": {
            "run_id": "survey-1",
            "started_at": 1,
            "elapsed_seconds": 4.07,
            "status": "completed",
            "covered_fraction_ever": 0.92,
            "healthy_dwells": 3,
            "retained_dwells": 4,
            "healthy_sample_seconds": 2.75,
            "retained_detection_count": 8,
            "retained_history_complete": True,
        },
        "candidates": [
            {
                "frequency_hz": 433_920_705,
                "mean_bandwidth_hz": 19_350,
                "peak_power_dbfs": -45.2,
                "detected_ms": 34.25,
                "dwell_count": 2,
                "track_count": 3,
                "first_seen": 1.25,
                "last_seen": 1.45,
                "history": "recurring",
                "prior_run_id": "survey-0",
                "reasons": ["Both sweeps detected this bin with comparable listening time."],
            }
        ],
        "steps": [
            {
                "kind": "narrow",
                "status": "completed",
                "candidate_index": 0,
                "started_at": 6,
                "finished_at": 9.03,
                "health": {"dropped_samples": 1, "invalid_transfers": 0},
                "details": {"modulation_guess": "UNKNOWN"},
                "reason": "Inspection finished.",
            },
            {
                "kind": "decode",
                "status": "completed",
                "candidate_index": 0,
                "decoder": "rtl_433",
                "target_hz": 433_920_000,
                "started_at": 10,
                "finished_at": 12.1,
                "reason": "Decoder finished.",
                "details": {"temperature_C": 13.5},
            },
        ],
    }


def test_retains_separate_measurements_and_reproducible_snapshot(tmp_path: Path) -> None:
    result = job()
    result["candidates"].append(
        dict(result["candidates"][0], frequency_hz=434_200_000, history="newly_observed")
    )
    output = Path(write_investigation(tmp_path, result))
    assert output.parent == tmp_path / "investigation-reports"
    assert write_investigation(tmp_path, result) == str(output)
    html = output.read_text()
    for text in (
        "Offline simulation",
        "92.0%",
        "2.75 s",
        "433.920705 MHz",
        "434.200000 MHz",
        'href="#peak-1"',
        'id="peak-1"',
        "Prior run survey-0",
        "Newly observed",
        "No follow-up recorded",
        "Target 433.920000 MHz",
        "Provisional modulation",
        "00:00:06.000",
        "00:00:10.000",
        "Host queue drops 1",
        "Invalid transfers 0",
        "Sample discontinuities unavailable",
        "unverified candidates",
        "13.5",
    ):
        assert text in html
    assert "<script src" not in html


def test_untrusted_data_and_report_links(tmp_path: Path) -> None:
    root = tmp_path / "db"
    inspection = root / "inspection-reports"
    inspection.mkdir(parents=True)
    local = inspection / "narrow #1.html"
    local.touch()
    other = tmp_path / "private.html"
    other.touch()
    alias = inspection / "alias.html"
    alias.symlink_to(other)
    payload = '</script><img src=x onerror="alert(1)">'
    result = job()
    result["sweep"]["report_path"] = str(alias)
    result["candidates"][0]["nearby_labels"] = [
        {"frequency_hz": 433_920_090, "user_label": payload, "run_id": "s1"}
    ]
    result["steps"][0].update(report_path=str(local), live_report_path=str(other))
    result["steps"][1].update(report_path="javascript:alert(2)", details={payload: payload})
    html = Path(write_investigation(root, result)).read_text()
    assert "Nearby personal label" in html
    assert payload not in html and html.count(escape(payload)) == 3
    assert 'href="../inspection-reports/narrow%20%231.html"' in html
    assert str(root) not in html and "alias.html" not in html and "private.html" not in html
    assert "javascript:" not in html and "Linked report unavailable" in html
    with pytest.raises(ValueError):
        write_investigation(root, dict(result, run_id="../outside"))


def test_independent_simulated_decoder_windows_and_invalid_inspection(tmp_path: Path) -> None:
    result = job()
    result["steps"][0]["details"] = {"valid": False, "mean_noise_floor_dbfs": -84.3}
    result["steps"][1].update(
        target_hz=None,
        details={
            "decode_outcome": "decoded_candidate",
            "window_1_hz": 433_929_100,
            "window_1_temperature_C": 18,
            "window_2": "no_message",
        },
    )
    html = Path(write_investigation(tmp_path, result)).read_text()
    assert "Inspection validity checks failed" in html and "-84.30 dBFS" in html
    assert "433.920705 MHz" in html and "433.929100 MHz" in html
    assert "Follow-ups use independent sample data" in html
    assert "rtl_433 band scan" in html and "temperature °C" in html
    assert "decoded candidate" in html and "no message" in html


def test_survey_gaps_differ_from_no_detections(tmp_path: Path) -> None:
    result = dict(job(), candidates=[], steps=[], decode=False)
    result["sweep"].update(retained_detection_count=0)
    html = Path(write_investigation(tmp_path, result)).read_text()
    assert "No detections in healthy dwells" in html and "Decoding was disabled" in html
    result["sweep"].update(healthy_dwells=0, retained_history_complete=False)
    html = Path(write_investigation(tmp_path, result)).read_text()
    assert "No healthy coverage" in html and "No detections" not in html
    assert "Complete dwell history could not be verified" in html
    result.update(sweep=None, status="failed", error="Receiver busy", source="hackrf-native")
    html = Path(write_investigation(tmp_path, result)).read_text()
    assert "Receiver busy" in html and "Coverage is unknown" in html
    assert "Recorded HackRF" in html and "No detections" not in html


@pytest.mark.parametrize("status", ["skipped", "unsupported", "unavailable", "cancelled", "failed"])
def test_incomplete_followups_are_visible(tmp_path: Path, status: str) -> None:
    result = job()
    result["steps"][1] = {
        "candidate_index": 0,
        "kind": "decode",
        "status": status,
        "reason": "No decoder result.",
    }
    html = Path(write_investigation(tmp_path, result)).read_text()
    assert status.title() in html and "No decoder result." in html
    assert "unverified candidates" not in html
