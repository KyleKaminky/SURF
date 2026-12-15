"""Failure boundaries and scheduling for the investigation coordinator."""

import time
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from surf_analysis.observation_store import ObservationRepository
from surf_mcp.broadcast import BroadcastReceiver
from surf_mcp.controller import ReceiverController
from surf_mcp.decode_probe import DecodeProbe
from surf_mcp.investigation import Investigator
from surf_mcp.investigation_steps import allocate_time, plan_followups
from surf_mcp.probe_controller import save_checkpoint
from surf_mcp.receiver_lease import ReceiverBusyError, ReceiverSession, receiver_lease
from surf_mcp.sweep_report import export_sweep_report
from test_history import sweep


def make_controller(tmp_path: Path) -> Investigator:
    receiver = ReceiverController(ObservationRepository(tmp_path / "observations.db"))
    return Investigator(receiver, DecodeProbe(tmp_path), BroadcastReceiver(tmp_path / "missing"))


def test_session_serializes_children_and_holds_receiver_between_them() -> None:
    with receiver_lease() as lease:
        session = ReceiverSession(lease)
        with session.borrow() as first:
            assert first == lease
            with pytest.raises(ReceiverBusyError), session.borrow():
                pytest.fail("a second child started")
        with pytest.raises(ReceiverBusyError), receiver_lease():
            pytest.fail("another process can retune the receiver between captures")
        with session.borrow() as second:
            assert second == first
    with receiver_lease():
        pass


def test_validation_before_reserving_and_failed_launch_releases_receiver(tmp_path: Path) -> None:
    owner = make_controller(tmp_path)
    for kwargs in [
        dict(duration_seconds=11),
        dict(duration_seconds=float("nan")),
        dict(max_followups=4),
        dict(decode=1),
        dict(source="bad"),
    ]:
        with pytest.raises(ValueError):
            owner.start_investigation(303_000_000, 305_000_000, **kwargs)
    assert owner.status()["status"] == "not_found"
    with patch("threading.Thread.start", side_effect=RuntimeError("cannot launch")):
        with pytest.raises(RuntimeError, match="cannot launch"):
            owner.start_investigation(303_000_000, 305_000_000, source="simulated")
    owner.close()
    with receiver_lease():
        assert make_controller(tmp_path).status()["status"] == "failed"


def test_opt_in_and_edge_targets() -> None:
    job = dict(
        start_freq_hz=92_000_000,
        end_freq_hz=93_000_000,
        max_followups=2,
        decode=False,
        source="hackrf-native",
        candidates=[dict(frequency_hz=x) for x in (92_009_000, 92_010_000, 92_473_000, 92_540_000)],
    )
    broadcast = dict(status="ready", applications=["fm-rds"])
    steps = plan_followups(job, broadcast, {})
    assert [s["kind"] for s in steps] == ["wide", "narrow", "wide", "narrow"]
    assert steps[0]["target_hz"] == 92_100_000
    assert steps[1]["status"] == "skipped" and steps[2]["candidate_index"] == 2
    steps = plan_followups(dict(job, decode=True), broadcast, {})
    assert steps[0]["candidate_index"] == 2
    assert steps[2]["target_hz"] == 92_500_000
    assert steps[5]["status"] == "skipped"
    assert steps[5]["target_hz"] == steps[2]["target_hz"]


@pytest.mark.parametrize("remaining", [4.006, 7.98, 8, 360])
def test_allocation_respects_fixed_fixture_and_capture_limits(remaining: float) -> None:
    steps = [dict(kind=k, status="pending") for k in ("wide", "narrow", "decode")]
    allocate_time(steps, remaining, True)
    assert steps[2]["duration_seconds"] == 2
    assert 1 <= steps[1]["duration_seconds"] <= 30
    assert 1 <= steps[0]["duration_seconds"] <= 300
    assert sum(s["duration_seconds"] for s in steps) <= remaining + 1e-9


def test_short_budget_explains_skips() -> None:
    steps = [dict(kind=k, status="pending") for k in ("wide", "narrow", "decode") * 3]
    allocate_time(steps, 8, False)
    assert sum(s.get("duration_seconds", 0) for s in steps) == 8
    assert steps[-1]["status"] == "skipped" and "budget" in steps[-1]["reason"]


def test_expired_progress_and_missing_final_save(tmp_path: Path) -> None:
    owner = make_controller(tmp_path)
    job = dict(
        run_id="inv-1",
        started_at=time.time() - 30,
        status="running",
        stage="wide",
        steps=[dict(status="running"), dict(status="pending")],
    )
    save_checkpoint(owner.history, job)
    saved = owner.status()
    assert saved["status"] == "interrupted"
    assert [s["status"] for s in saved["steps"]] == ["interrupted", "skipped"]
    with patch("surf_mcp.investigation.save_checkpoint", side_effect=OSError):
        owner._publish(dict(job, status="completed", finished_at=time.time(), steps=[]))
    assert owner.status() == owner.status("inv-1")
    assert owner.status()["status"] == "completed" and owner.status()["history_error"]


def test_missing_terminal_capture_aborts_followups(tmp_path: Path) -> None:
    owner = make_controller(tmp_path)
    rx = Mock(spec=ReceiverController)
    rx.wait.return_value = True
    rx.status.return_value = {"status": "stale"}
    job = dict(status="running", run_id="inv-2", started_at=time.time())
    save_checkpoint(owner.history, job)
    with pytest.raises(RuntimeError, match="terminal"):
        owner._wait_capture(rx, job, "child")


def test_survey_snapshot_survives_report_failure(tmp_path: Path) -> None:
    repo = make_controller(tmp_path).repo
    run = sweep(repo, [303_980_000])
    with patch("surf_mcp.sweep_report.save_report", side_effect=OSError):
        summary = export_sweep_report(repo, run, require_html=False)
        assert summary["retained_detection_count"] == 1 and summary["report_error"]
        with pytest.raises(OSError):
            export_sweep_report(repo, run)


def test_band_discovery_needs_opt_in_healthy_empty_hardware_survey() -> None:
    survey = dict(healthy_dwells=16, retained_history_complete=True, retained_detection_count=0)
    request = dict(
        start_freq_hz=433_050_000,
        end_freq_hz=434_790_000,
        max_followups=2,
        decode=True,
        source="hackrf-native",
        candidates=[],
        sweep=survey,
    )
    sensor = dict(engine="rtl_433", status="ready")
    for change in [
        dict(decode=False),
        dict(source="simulated"),
        dict(start_freq_hz=432_000_000),
        dict(sweep=dict(survey, healthy_dwells=0)),
        dict(sweep=dict(survey, retained_history_complete=False)),
    ]:
        assert not plan_followups(request | change, {}, sensor)
    assert plan_followups(request, {}, {})[0]["status"] == "unavailable"
    steps = plan_followups(request, {}, sensor)
    allocate_time(steps, 360, False)
    assert len(steps) == 1
    step = steps[0]
    assert step["duration_seconds"] == 300 and step["tool"] == "start_discovery"
    assert step["candidate_index"] is None and step["frequency_hz"] is None
    assert step["kwargs"] == dict(
        source="hackrf-native", start_freq_hz=433_050_000, end_freq_hz=434_790_000
    )


def test_prioritize_distinct_broadcast_targets() -> None:
    request = dict(
        start_freq_hz=92_000_000,
        end_freq_hz=93_000_000,
        max_followups=2,
        decode=True,
        source="hackrf-native",
        candidates=[dict(frequency_hz=x) for x in (92_501_000, 92_476_000, 92_704_000)],
    )
    steps = plan_followups(request, dict(status="ready", applications=["fm-rds"]), {})
    assert [s["target_hz"] for s in steps if s["kind"] == "decode"] == [92_500_000, 92_700_000]
