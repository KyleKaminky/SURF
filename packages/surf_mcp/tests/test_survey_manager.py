import os
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from surf_analysis import SQLiteEventRepository
from surf_mcp.receiver_lease import ReceiverBusyError, receiver_lease
from surf_mcp.survey_manager import (
    SurveyManager,
    SurveyRequest,
    frames_for_dwell,
    plan_center_frequencies,
)

REQUEST = SurveyRequest(303_000_000, 305_000_000, 10, "simulated")


@pytest.fixture
def manager(tmp_path: Path) -> Iterator[SurveyManager]:
    manager = SurveyManager(SQLiteEventRepository(tmp_path / "legacy.db"), tmp_path)
    try:
        yield manager
    finally:
        manager.close()


def stub_receiver(manager: SurveyManager, body: str) -> None:
    manager.binary.parent.mkdir(parents=True)
    manager.binary.write_text(
        f"#!{sys.executable}\nimport os, signal, sys, time\nfrom pathlib import Path\n{body}\n"
    )
    manager.binary.chmod(0o700)


def wait_for(predicate: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 6
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_plans_single_center_when_span_fits_sample_rate() -> None:
    assert plan_center_frequencies(433_000_000, 435_000_000, 2_000_000) == [434_000_000]


def test_plans_multiple_centers_for_wide_span() -> None:
    centers = plan_center_frequencies(100_000_000, 106_000_000, 2_000_000)

    assert centers[0] == 101_000_000
    assert centers[-1] == 105_000_000
    assert len(centers) > 1


def test_converts_dwell_seconds_to_fft_frames() -> None:
    assert frames_for_dwell(1.0, sample_rate_hz=2_000_000, fft_size=2048) == 976


def test_invalid_requests_and_missing_receiver_never_reserve_a_job(manager: SurveyManager) -> None:
    for invalid in (
        replace(REQUEST, start_freq_hz=REQUEST.end_freq_hz),
        replace(REQUEST, sample_rate_hz=1),
        replace(REQUEST, duration_seconds=float("inf")),
        replace(REQUEST, dwell_seconds=float("nan")),
        replace(REQUEST, fft_size=3000),
        replace(REQUEST, dc_suppression_bins=1024),
        replace(REQUEST, burst_threshold_db=-1),
        replace(REQUEST, source="unknown"),
    ):
        with pytest.raises(ValueError):
            manager.start_survey(invalid)
    with pytest.raises(ValueError, match="release"):
        manager.start_survey(REQUEST)
    assert manager.repository.list_surveys() == []
    with receiver_lease():
        pass


def test_stop_during_partial_line_waits_for_receiver_cleanup(manager: SurveyManager) -> None:
    stub_receiver(
        manager,
        """
def stop(*_):
    time.sleep(0.3)
    sys.exit(0)
signal.signal(signal.SIGINT, stop)
os.write(2, b'x' * 512000)
os.write(1, b'{')
Path('ready').touch()
time.sleep(10)
""",
    )
    sid = manager.start_survey(REQUEST)["survey_id"]
    wait_for((manager.repo_root / "ready").exists)
    assert manager.stop_survey(sid)["status"] == "stopping"
    assert manager.get_status(sid)["status"] == "stopping"
    with pytest.raises(ReceiverBusyError), receiver_lease():
        pass
    wait_for(lambda: manager.get_status(sid)["status"] == "stopped")
    with receiver_lease():
        pass
    assert manager.stop_survey(sid)["status"] == "stopped"


def test_close_reaps_stuck_worker_after_stdout_closes(manager: SurveyManager) -> None:
    stub_receiver(
        manager,
        """
signal.signal(signal.SIGINT, signal.SIG_IGN)
os.close(1)
Path('pid').write_text(str(os.getpid()))
time.sleep(10)
""",
    )
    sid = manager.start_survey(REQUEST)["survey_id"]
    pid = manager.repo_root / "pid"
    wait_for(pid.exists)
    manager.close()
    assert manager.get_status(sid)["status"] == "stopped"
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)
    with receiver_lease():
        pass
    with pytest.raises(RuntimeError, match="closed"):
        manager.start_survey(REQUEST)


def test_silent_child_timeout_fails_and_releases_lease(manager: SurveyManager) -> None:
    stub_receiver(manager, "time.sleep(10)")
    sid = manager.start_survey(replace(REQUEST, duration_seconds=0.1))["survey_id"]
    wait_for(lambda: manager.get_status(sid)["status"] == "failed")
    assert "TimeoutError" in manager.get_status(sid)["error"]
    with receiver_lease():
        pass


def test_failure_does_not_retry_or_expose_diagnostics(manager: SurveyManager) -> None:
    stub_receiver(
        manager,
        """
with open("starts", "a") as handle:
    handle.write("x")
sys.exit("private diagnostic")
""",
    )
    sid = manager.start_survey(REQUEST)["survey_id"]
    wait_for(lambda: manager.get_status(sid)["status"] == "failed")
    assert (manager.repo_root / "starts").read_text() == "x"
    assert "private" not in manager.get_status(sid)["error"]


def test_legacy_simulated_release_dwell_completes(manager: SurveyManager) -> None:
    manager.binary = Path(
        os.environ.get(
            "SURF_RF_TEST_BINARY", Path(__file__).resolve().parents[3] / "target/release/surf-rf"
        )
    )
    if not manager.binary.is_file():
        pytest.skip("build surf-rf --release to run simulated legacy survey")
    sid = manager.start_survey(replace(REQUEST, duration_seconds=0.4))["survey_id"]
    wait_for(lambda: manager.get_status(sid)["status"] == "completed")
    assert manager.get_results(sid)["event_count"] > 0
    with receiver_lease():
        pass
