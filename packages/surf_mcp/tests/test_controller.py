import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from surf_analysis import SQLiteEventRepository
from surf_analysis.observation_store import ObservationRepository
from surf_analysis.watch import FrequencyWatch
from surf_mcp.collector import collect
from surf_mcp.controller import ReceiverController
from surf_mcp.receiver_lease import receiver_lease
from surf_mcp.survey_manager import SurveyManager, SurveyRequest


@pytest.fixture
def controller(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    binary = tmp_path / "receiver"
    shutil.copyfile(Path(__file__).parent / "fixtures/receiver.py", binary)
    binary.chmod(0o700)
    monkeypatch.setenv("SURF_FIXTURE_MODE", "timed")
    controller = ReceiverController(ObservationRepository(tmp_path / "obs.db"), binary)
    try:
        yield controller
    finally:
        controller.close()


def wait_status(controller: ReceiverController, run_id: str, *, started: bool = False):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        status = controller.status(run_id)
        if started and status["sample_flow_verified"]:
            return status
        if not started and status["status"] not in ("running", "stale"):
            return status
        time.sleep(0.02)
    pytest.fail("monitoring did not reach the expected state")


def test_watch_completes_and_stores_one_alert(controller: ReceiverController) -> None:
    run = controller.start_frequency_watch(
        FrequencyWatch(304000000, min_detected_ms=1), 0.15, "simulated"
    )
    result = wait_status(controller, run["run_id"])
    assert result["status"] == "completed"
    assert result["settings"]["center_freq_hz"] == 304055000
    assert result["duration_seconds"] == 0.15
    alerts = controller.repository.list_alerts(run_id=run["run_id"])["alerts"]
    assert len(alerts) == 1
    assert controller.repository.active()["signals"] == []


def test_busy_across_controllers_cli_and_legacy_surveys(
    controller: ReceiverController,
    tmp_path: Path,
) -> None:
    run = controller.start_monitoring(304500000, 30, "simulated")
    wait_status(controller, run["run_id"], started=True)
    other = ReceiverController(ObservationRepository(tmp_path / "other.db"), controller.binary)
    try:
        with pytest.raises(RuntimeError, match="busy"):
            other.start_monitoring(304500000, 1, "simulated")
        with pytest.raises(RuntimeError, match="busy"):
            controller.start_monitoring(304500000, 1, "simulated")
        with pytest.raises(RuntimeError, match="busy"):
            collect(other.repository, controller.binary, "simulated", run["settings"], 1)
        manager = SurveyManager(SQLiteEventRepository(tmp_path / "legacy.db"), tmp_path)
        with pytest.raises(RuntimeError, match="busy"):
            manager.start_survey(SurveyRequest(303000000, 305000000, 1, source="simulated"))
        assert other.status()["status"] == "not_monitored"
    finally:
        other.close()
    controller.stop_monitoring(run["run_id"])
    assert wait_status(controller, run["run_id"])["status"] == "cancelled"


def test_stop_from_another_controller_and_restart(
    controller: ReceiverController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = controller.start_monitoring(304500000, 30, "simulated")
    wait_status(controller, run["run_id"], started=True)
    peer = ReceiverController(ObservationRepository(controller.repository.path), controller.binary)
    try:
        assert peer.stop_monitoring(run["run_id"])["stop_requested"]
        assert wait_status(controller, run["run_id"])["status"] == "cancelled"
        # Wait for the worker to release its lease after committing terminal metadata.
        controller.close()
        monkeypatch.setenv("SURF_FIXTURE_MODE", "valid")
        newer = peer.start_monitoring(304500000, 1, "simulated")
        assert wait_status(peer, newer["run_id"])["status"] == "completed"
        assert peer.status(run["run_id"])["status"] == "cancelled"
    finally:
        peer.close()


def test_close_cancels_worker_and_releases_lease(controller: ReceiverController) -> None:
    run = controller.start_monitoring(304500000, 30, "simulated")
    wait_status(controller, run["run_id"], started=True)
    controller.close()
    assert controller.status(run["run_id"])["status"] == "cancelled"
    with receiver_lease():
        pass
    with pytest.raises(RuntimeError, match="closed"):
        controller.start_monitoring(304500000, 1, "simulated")


@pytest.mark.parametrize("mode", ["disconnect", "oversize", "no_summary", "bad_summary"])
def test_failures_are_not_silence(
    controller: ReceiverController,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    monkeypatch.setenv("SURF_FIXTURE_MODE", mode)
    run = controller.start_monitoring(304500000, 1, "simulated")
    result = wait_status(controller, run["run_id"])
    assert result["status"] == "failed"
    assert result["failure"]["code"] == "final_health_unavailable"
    if mode == "disconnect":
        assert result["sample_flow_verified"]
        assert result["summary"] is None
        assert controller.repository.recent()["observations"][0]["capture_status"] == "failed"
    controller.close()
    with receiver_lease():
        pass


def test_stuck_receiver_is_terminated_on_cancel(
    controller: ReceiverController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SURF_FIXTURE_MODE", "stubborn")
    run = controller.start_monitoring(304500000, 30, "simulated")
    wait_status(controller, run["run_id"], started=True)
    started = time.monotonic()
    controller.close()
    assert time.monotonic() - started < 6
    assert controller.status(run["run_id"])["status"] == "failed"


def test_deadline_kills_noncompliant_receiver(
    controller: ReceiverController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SURF_FIXTURE_MODE", "cancel")
    run = controller.start_monitoring(304500000, 0.1, "simulated")
    assert wait_status(controller, run["run_id"])["status"] == "failed"
    controller.close()
    with receiver_lease():
        pass


def test_lease_is_cross_process() -> None:
    with receiver_lease():
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "from surf_mcp.receiver_lease import receiver_lease; "
                "lease=receiver_lease(); lease.__enter__()",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
    assert result.returncode != 0
    assert "receiver busy" in result.stderr


def test_real_rust_observations_trigger_watch(tmp_path: Path) -> None:
    binary = Path(
        os.environ.get(
            "SURF_RF_TEST_BINARY", Path(__file__).resolve().parents[3] / "target/release/surf-rf"
        )
    )
    if not binary.is_file():
        pytest.skip("build surf-rf --release to run the Rust watch integration test")
    controller = ReceiverController(ObservationRepository(tmp_path / "obs.db"), binary)
    try:
        # The public watch path must be able to deliver the seeded tone.
        run = controller.start_frequency_watch(FrequencyWatch(304445000), 0.3, "simulated")
        assert wait_status(controller, run["run_id"])["status"] == "completed"
        alerts = controller.repository.list_alerts(run_id=run["run_id"])["alerts"]
        assert alerts
        assert all(a["observation"]["source"] == "simulated" for a in alerts)
    finally:
        controller.close()


def test_watch_cli_without_chat_app(controller: ReceiverController, tmp_path: Path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "surf_mcp.controller",
            "--frequency-hz",
            "304000000",
            "--source",
            "simulated",
            "--duration-seconds",
            "0.1",
            "--min-detected-ms",
            "1",
            "--db",
            str(tmp_path / "cli.db"),
            "--rf-binary",
            str(controller.binary),
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    records = [json.loads(line) for line in result.stdout.splitlines()]
    assert [r["type"] for r in records] == ["watch_started", "watch_finished"]
    assert records[-1]["session"]["status"] == "completed"
    assert len(records[-1]["alerts"]) == 1


@pytest.mark.parametrize("duration", [0, -1, 3601, float("nan"), True])
def test_invalid_duration_does_not_create_session(
    controller: ReceiverController,
    duration: float,
) -> None:
    with pytest.raises(ValueError):
        controller.start_monitoring(304500000, duration, "simulated")
    assert controller.status()["status"] == "not_monitored"


def test_dc_mask_and_missing_binary_rejected_before_reservation(controller: ReceiverController):
    with pytest.raises(ValueError, match="DC mask"):
        controller.start_monitoring(304000000, 1, "simulated", watch=FrequencyWatch(304000000))
    controller.binary = Path("/nonexistent/surf-rf")
    with pytest.raises(ValueError, match="build surf-rf"):
        controller.start_monitoring(304000000, 1, "simulated")
    assert controller.status()["status"] == "not_monitored"


def test_mcp_start_watch_query_stop_and_disconnect_cleanup(
    controller: ReceiverController,
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        parameters = StdioServerParameters(
            command=sys.executable,
            args=[
                "-c",
                "from pathlib import Path; import sys; from surf_mcp import server; "
                "server.receiver_controller.binary=Path(sys.argv[1]); server.main()",
                str(controller.binary),
            ],
            env=dict(
                os.environ,
                SURF_OBSERVATION_DB_PATH=str(controller.repository.path),
                SURF_DB_PATH=str(tmp_path / "legacy.db"),
            ),
        )
        async with asyncio.timeout(20):
            async with stdio_client(parameters) as (read, write):
                async with ClientSession(read, write) as client:
                    await client.initialize()

                    async def call(name: str, args: dict[str, Any]) -> dict[str, Any]:
                        result = await client.call_tool(name, args)
                        assert not result.isError, result
                        assert result.structuredContent is not None
                        return result.structuredContent

                    run = await call(
                        "start_frequency_watch",
                        {
                            "frequency_hz": 304000000,
                            "duration_seconds": 30,
                            "min_detected_ms": 1,
                            "source": "simulated",
                        },
                    )
                    busy = await client.call_tool(
                        "start_monitoring",
                        {
                            "center_freq_hz": 304500000,
                            "source": "simulated",
                        },
                    )
                    assert busy.isError
                    for _ in range(100):
                        alerts = await call("list_watch_alerts", {"run_id": run["run_id"]})
                        if alerts["alerts"]:
                            break
                        await asyncio.sleep(0.02)
                    assert len(alerts["alerts"]) == 1
                    match = await call("wait_for_capture", {"run_id": run["run_id"]})
                    assert match["event"] == "watch_match"
                    cursor = match["alert"]["alert_id"]
                    assert cursor == alerts["alerts"][0]["alert_id"]
                    assert match["alert"]["observation"]["source"] == "simulated"
                    arguments = {"run_id": run["run_id"], "after_alert_id": cursor}
                    unchanged = await call("wait_for_capture", arguments | {"timeout_seconds": 0.1})
                    assert unchanged["event"] == "timeout"
                    expired = await client.call_tool(
                        "wait_for_capture", arguments | {"after_alert_id": "missing"}
                    )
                    assert expired.isError
                    await call("stop_monitoring", {"run_id": run["run_id"]})
                    for _ in range(100):
                        status = await call("get_monitoring_status", {"run_id": run["run_id"]})
                        if status["status"] == "cancelled":
                            break
                        await asyncio.sleep(0.02)
                    assert status["status"] == "cancelled"
                    assert (await call("wait_for_capture", arguments))["event"] == "cancelled"
                    await asyncio.sleep(0.05)
                    # Leave another session running: closing MCP stdin must stop it.
                    second = await call(
                        "start_monitoring",
                        {
                            "center_freq_hz": 304500000,
                            "duration_seconds": 30,
                            "source": "simulated",
                        },
                    )
                    for _ in range(100):
                        status = await call("get_monitoring_status", {"run_id": second["run_id"]})
                        if status["sample_flow_verified"]:
                            break
                        await asyncio.sleep(0.02)
                    assert status["sample_flow_verified"]
            assert controller.status(second["run_id"])["status"] == "cancelled"
            with receiver_lease():
                pass

    asyncio.run(exercise())
