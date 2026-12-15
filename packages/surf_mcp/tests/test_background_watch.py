import asyncio
import subprocess
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from surf_analysis.observation_store import ObservationRepository
from surf_analysis.watch import FrequencyWatch
from surf_mcp.background_watch import _notify, start_background_watch
from surf_mcp.collector import REPO_ROOT
from surf_mcp.receiver_lease import ReceiverBusyError, receiver_lease


def test_notification_contains_only_measurements_and_reports_failure() -> None:
    data = dict(
        source="hackrf",
        frequency_hz=433934000,
        peak_power_dbfs=-62.64,
        detected_time_ms=6.144,
        duration_ms=316.416,
        label="untrusted",
    )
    with (
        patch("surf_mcp.background_watch.sys.platform", "darwin"),
        patch("surf_mcp.background_watch.subprocess.run") as run,
    ):
        run.return_value.returncode = 0
        assert _notify({"observation": data}) == "submitted"
        command = run.call_args.args[0]
        assert command[-2:] == [
            "SURF · HackRF watch",
            "433.934000 MHz · -62.6 dBFS\n6.1 ms detected over 316.4 ms",
        ]
        assert "untrusted" not in str(command)
        run.return_value.returncode = 1
        assert _notify({"observation": data}) == "failed"
        run.side_effect = FileNotFoundError
        assert _notify({"observation": data}) == "unavailable"
        run.side_effect = subprocess.TimeoutExpired("notify", 3)
        assert _notify({"observation": data}) == "failed"


def test_conflicting_background_start_does_not_create_run(tmp_path: Path) -> None:
    repo = ObservationRepository(tmp_path / "obs.db")
    with receiver_lease(), pytest.raises(ReceiverBusyError):
        asyncio.run(start_background_watch(repo, FrequencyWatch(433920000), 5, "simulated", False))
    assert repo.receiver_status()["status"] == "not_monitored"


@pytest.mark.skipif(not (REPO_ROOT / "target/release/surf-rf").is_file(), reason="needs surf-rf")
def test_detached_watch_stores_once_and_accepts_stop_from_new_controller(tmp_path: Path) -> None:
    path = tmp_path / "obs.db"
    rule = FrequencyWatch(433920000, min_detected_ms=1)
    job = asyncio.run(
        start_background_watch(ObservationRepository(path), rule, 15, "simulated", False)
    )
    run = job["run_id"]
    repo = ObservationRepository(path)
    try:
        assert job["watch"]["delivery"]["background"]
        until = time.monotonic() + 7
        while time.monotonic() < until:
            receipt = repo.receiver_status(run)["watch"]["delivery"]
            if receipt["status"] == "stored":
                break
            time.sleep(0.05)
        assert receipt["status"] == "stored"
        assert receipt["alert_id"] == repo.next_alert(run)["alert_id"]
        with pytest.raises(ReceiverBusyError), receiver_lease():
            pass
    finally:
        repo.request_stop(run)
    until = time.monotonic() + 7
    while time.monotonic() < until and repo.receiver_status(run)["status"] == "running":
        time.sleep(0.05)
    assert repo.receiver_status(run)["status"] == "cancelled"


def test_cancelling_launch_never_acknowledges_pending_watch(tmp_path: Path) -> None:
    started = threading.Event()
    finish = threading.Event()

    def delayed(*args):
        started.set()
        finish.wait(5)
        return {"run_id": "unused"}

    async def cancel_while_pending():
        job = asyncio.create_task(
            start_background_watch(
                ObservationRepository(tmp_path / "obs.db"),
                FrequencyWatch(433920000),
                60,
                "simulated",
                False,
            )
        )
        assert await asyncio.to_thread(started.wait, 3)
        job.cancel()
        try:
            with pytest.raises(asyncio.CancelledError):
                await job
        finally:
            finish.set()

    with (
        patch("surf_mcp.background_watch.subprocess.Popen") as process,
        patch("surf_mcp.background_watch._ready", side_effect=delayed),
    ):
        asyncio.run(cancel_while_pending())
        process.return_value.stdin.write.assert_not_called()
        process.return_value.stdin.__exit__.assert_called_once()
