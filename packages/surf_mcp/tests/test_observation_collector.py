import asyncio
import os
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from surf_analysis.observation_store import ObservationRepository
from surf_mcp.collector import collect, receiver_lock


@pytest.fixture
def receiver(tmp_path: Path) -> Path:
    path = tmp_path / "receiver"
    shutil.copyfile(Path(__file__).parent / "fixtures/receiver.py", path)
    path.chmod(0o700)
    return path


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


@pytest.mark.parametrize("mode", ["valid", "noisy_stderr", "quiet"])
def test_collection_and_health(
    receiver: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv("SURF_FIXTURE_MODE", mode)
    repo = ObservationRepository(tmp_path / "observations.db")
    result = collect(repo, receiver, "simulated", settings(), 1)
    assert result["status"] == "completed"
    assert result["sample_flow_verified"] is True
    assert result["monitoring"] is False
    assert repo.active()["signals"] == []
    assert repo.storage_status()["observation_count"] == (0 if mode == "quiet" else 1)
    assert "private diagnostic" not in repo.path.read_bytes().decode("latin1")


@pytest.mark.parametrize("mode", ["oversize", "partial", "raw", "no_summary", "bad_summary"])
def test_invalid_streams_fail_closed(
    receiver: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv("SURF_FIXTURE_MODE", mode)
    repo = ObservationRepository(tmp_path / "observations.db")
    started = time.monotonic()
    result = collect(repo, receiver, "simulated", settings(), 1)
    assert time.monotonic() - started < 5
    assert result["status"] == "failed"
    assert repo.active()["signals"] == []
    assert '"iq"' not in repo.path.read_bytes().decode("latin1")


def test_collector_cancels_and_releases_lock(
    receiver: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SURF_FIXTURE_MODE", "cancel")
    repo = ObservationRepository(tmp_path / "observations.db")
    stop = threading.Event()
    observed = threading.Event()
    upsert = repo.upsert

    def note_observation(run_id: str, payload: Any) -> Any:
        result = upsert(run_id, payload)
        observed.set()
        return result

    monkeypatch.setattr(repo, "upsert", note_observation)

    def request_stop() -> None:
        observed.wait(timeout=3)
        time.sleep(0.05)
        stop.set()

    timer = threading.Thread(target=request_stop)
    timer.start()
    try:
        result = collect(repo, receiver, "simulated", settings(), stop=stop)
    finally:
        timer.join()
    assert observed.is_set()
    assert result["status"] == "cancelled"
    with receiver_lock(repo.path):
        with pytest.raises(RuntimeError, match="already owns"):
            with receiver_lock(repo.path):
                pass


def test_real_mcp_stdio_queries_observations(
    receiver: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SURF_FIXTURE_MODE", "valid")
    repo = ObservationRepository(tmp_path / "observations.db")
    collect(repo, receiver, "simulated", settings(), 1)

    async def query() -> None:
        env = dict(
            os.environ,
            SURF_OBSERVATION_DB_PATH=str(repo.path),
            SURF_DB_PATH=str(tmp_path / "legacy.db"),
        )
        parameters = StdioServerParameters(
            command=sys.executable, args=["-m", "surf_mcp.server"], env=env
        )
        async with asyncio.timeout(15):
            async with stdio_client(parameters) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    names = {tool.name for tool in listed.tools}
                    assert {
                        "get_receiver_status",
                        "list_active_signals",
                        "list_recent_observations",
                        "get_observation_band_summary",
                        "get_observation_storage_status",
                    } <= names
                    result = await session.call_tool("list_recent_observations", {"limit": 10})
                    assert not result.isError
                    data = result.structuredContent
                    assert data is not None
                    assert len(data["observations"]) == 1
                    assert data["observations"][0]["modulation_guess"] == "UNKNOWN"
                    assert data["observations"][0]["detection_count"] == 3
                    assert data["receiver"]["status"] == "completed"
                    band = await session.call_tool(
                        "get_observation_band_summary",
                        {"start_freq_hz": 303000000, "end_freq_hz": 305000000},
                    )
                    assert not band.isError
                    assert band.structuredContent["by_source"][0]["track_count"] == 1
                    bad = await session.call_tool("list_recent_observations", {"limit": -1})
                    assert bad.isError

    asyncio.run(query())


def test_actual_rust_simulator_to_sqlite(tmp_path: Path) -> None:
    binary = Path(
        os.environ.get(
            "SURF_RF_TEST_BINARY", Path(__file__).resolve().parents[3] / "target/release/surf-rf"
        )
    )
    if not binary.is_file():
        pytest.skip("build surf-rf --release to run the Rust-to-SQLite integration test")
    repo = ObservationRepository(tmp_path / "observations.db")
    result = collect(repo, binary, "simulated", settings(), 0.2)
    assert result["status"] == "completed"
    records = repo.recent()["observations"]
    assert records
    assert all(r["source"] == "simulated" and r["state"] == "ended" for r in records)
    assert repo.active()["signals"] == []
