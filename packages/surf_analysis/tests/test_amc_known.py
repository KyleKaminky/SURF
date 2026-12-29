"""Known-source scoring from retained metadata. All captures here are test fixtures."""

import argparse
import sqlite3
from pathlib import Path

import pytest
from surf_analysis.amc import ClassificationResult
from surf_analysis.amc.known import add_arguments, run
from surf_analysis.observation_store import ObservationRepository
from test_observation_store import observation, settings


def fixture(tmp_path: Path, status="classified", source="simulated", **health):
    db = tmp_path / "known #1?.db"
    repo = ObservationRepository(db)
    session = repo.start_capture(source, settings())
    track = observation(40, state="ended", end_reason="capture_end", source=source)
    repo.upsert(session, track)
    if status:
        scored = status in ("classified", "unknown")
        result = ClassificationResult(
            model="fixture",
            model_version="v1",
            status=status,
            reason="test",
            modulation="16QAM" if status == "classified" else "UNKNOWN",
            family="QAM" if status == "classified" else "UNKNOWN",
            confidence=0.9 if scored else 0,
            probabilities={"QAM16": 0.9, "BPSK": 0.1} if scored else {},
            windows_evaluated=4 if scored else 0,
        )
        evidence = result.to_dict() | dict(
            schema_version="surf.modulation_evidence.v1",
            observation_id=1,
            frequency_hz=track["frequency_hz"],
            window_start=100,
            window_duration_ms=40,
            channel_bandwidth_hz=40000,
            analysis_sample_rate_hz=125000,
            window_samples=4850,
        )
        repo.attach_classifications(session, "fixture", "fixture", [evidence])
    summary = dict(
        type="capture_summary",
        capture_id="fixture",
        status="completed",
        elapsed_seconds=1,
        processed_samples=8_000_000,
        processed_frames=3906,
        emitted_observations=1,
        confirmed_tracks=1,
        suppressed_tracks=0,
        suppressed_detections=0,
        omitted_regions=0,
        track_capacity_evictions=0,
        unwritten_final_observations=0,
        output_incomplete=False,
        sample_discontinuities=0,
        drop_accounting="host_queue_only" if source == "hackrf" else "unavailable",
        receiver=dict(
            received_samples=8_000_000,
            dropped_samples=0,
            invalid_transfers=0,
            queue_high_water_blocks=1,
        ),
    )
    repo.finish_capture(session, "completed", summary | health)
    parser = argparse.ArgumentParser()
    add_arguments(parser)
    return parser.parse_args(
        ["--db", str(db), "--run-id", session, "--observation-id", "1", "--truth", "qam-16"]
    )


def test_requires_explicit_simulation_and_does_not_write(tmp_path: Path) -> None:
    args = fixture(tmp_path)
    before = args.db.read_bytes()
    with pytest.raises(ValueError, match="source"):
        run(args)
    args.source = "simulated"
    result = run(args)
    assert result["correct"] is True and result["manual_truth"] == "16QAM"
    assert result["source"] == "simulated" and result["prediction"]["model_version"] == "v1"
    assert result["capture"]["capture_id"] == "fixture"
    assert args.db.read_bytes() == before
    args.db = tmp_path / "missing.db"
    with pytest.raises(ValueError, match="database"):
        run(args)
    assert not args.db.exists()


@pytest.mark.parametrize(
    ("status", "truth", "correct"),
    [
        ("classified", "BPSK", False),
        ("classified", "QAM", None),
        ("classified", "UNKNOWN", False),
        ("unknown", "UNKNOWN", True),
        ("unknown", "BPSK", False),
        ("low_quality", "UNKNOWN", None),
        ("error", "UNKNOWN", None),
    ],
)
def test_manual_truth_and_unknown_policy(tmp_path, status, truth, correct):
    args = fixture(tmp_path, status, source="hackrf")
    args.truth = truth
    result = run(args)
    assert result["source"] == "hackrf"
    assert result["correct"] is correct
    assert (result["unscored_reason"] is not None) == (correct is None)


def test_rejects_missing_damaged_and_unrelated_evidence(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no retained AMC"):
        run(fixture(tmp_path / "missing", status=None, source="hackrf"))
    with pytest.raises(ValueError, match="health"):
        run(fixture(tmp_path / "gap", source="hackrf", sample_discontinuities=1))
    args = fixture(tmp_path / "mismatch", source="hackrf")
    with sqlite3.connect(args.db) as db:
        db.execute("UPDATE observations SET amc=json_set(amc, '$.observation_id', 2)")
    with pytest.raises(ValueError, match="disagrees"):
        run(args)
