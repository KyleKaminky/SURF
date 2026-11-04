import asyncio
import copy
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

import jsonschema
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from surf_analysis.observation_store import ObservationRepository
from surf_analysis.sweep import validate_sweep_dwell
from surf_mcp.controller import ReceiverController


@pytest.fixture(scope="module")
def binary() -> Path:
    path = Path(
        os.environ.get(
            "SURF_RF_TEST_BINARY", Path(__file__).resolve().parents[3] / "target/release/surf-rf"
        )
    )
    if not path.is_file():
        pytest.skip("build surf-rf --release for adaptive sweep integration tests")
    return path


def wait_for_run(controller: ReceiverController, run_id: str) -> None:
    deadline = time.monotonic() + 12
    while controller.status(run_id)["status"] in ("running", "stale"):
        assert time.monotonic() < deadline
        time.sleep(0.05)


def test_adaptive_sweep_classifies_and_skips_completed_target(binary: Path, tmp_path: Path) -> None:
    db = tmp_path / "observations.db"
    controller = ReceiverController(ObservationRepository(db), binary)
    try:
        run = controller.start_adaptive_sweep(
            303_000_000, 305_000_000, 3.5, 0.5, 1.0, 1.0, "simulated"
        )
        wait_for_run(controller, run["run_id"])
        result = controller.repository.sweep_results(run["run_id"])
        assert result["session"]["status"] == "completed"
        assert result["adaptive"] is True
        assert result["covered_fraction_ever"] == 1
        assert result["dwell_count"] >= 2
        assert result["healthy_dwells"] == result["dwell_count"]
        assert result["complete_target_count"] >= 1
        assert result["signal_family_count"] >= 1
        assert result["signal_family_count"] == len(result["signal_families"])
        assert "intermittent_coverage" in result["health_caveats"]
        family_schema = json.loads(
            (
                Path(__file__).resolve().parents[3] / "schemas/signal_family.v1.schema.json"
            ).read_text()
        )
        for family in result["signal_families"]:
            jsonschema.Draft202012Validator(family_schema).validate(family)
        assert result["wide_followup_count"] >= 1
        assert result["wide_followup_attempts"] >= 1
        assert result["wide_followups"][0]["valid"] is True
        assert result["wide_followups"][0]["components"]
        assert result["wide_followups"][0]["span_hz"] == 200_000
        assert all(target["modulation_guess"] == "FSK_LIKE" for target in result["targets"])
        assert all(target["signal_on_ms"] >= 1000 for target in result["targets"])
        episode_page = controller.repository.signal_episodes(run["run_id"], limit=1)
        episode_schema = json.loads(
            (
                Path(__file__).resolve().parents[3] / "schemas/signal_episodes.v3.schema.json"
            ).read_text()
        )
        jsonschema.Draft202012Validator(episode_schema).validate(episode_page)
        assert episode_page["analysis_kind"] == "adaptive_sweep"
        assert episode_page["total_episode_count"] >= 1
        assert len(episode_page["episodes"]) == 1
        assert episode_page["episodes"][0]["origin"] == "adaptive_sweep"
        assert episode_page["episodes"][0]["modulation_guess"] in ("UNKNOWN", "FSK_LIKE")
        assert episode_page["raw_iq_exposed"] is False
        all_episodes = controller.repository.signal_episodes(run["run_id"], limit=50)["episodes"]
        assert all(episode["related_target_id"] is not None for episode in all_episodes)
        assert any(episode["classification_basis"] == "episode_windows" for episode in all_episodes)
        assert any(episode["modulation_guess"] == "FSK_LIKE" for episode in all_episodes)
        if episode_page["has_more"]:
            next_page = controller.repository.signal_episodes(run["run_id"], limit=1, offset=1)
            assert (
                next_page["episodes"][0]["episode_id"] != episode_page["episodes"][0]["episode_id"]
            )
        with pytest.raises(ValueError):
            controller.repository.signal_episodes(run["run_id"], limit=101)
        with sqlite3.connect(db) as connection:
            records = [
                json.loads(row[0])
                for row in connection.execute(
                    "SELECT payload FROM sweep_dwells WHERE run_id=? ORDER BY sequence",
                    (run["run_id"],),
                )
            ]
        for record in records:
            version = record["schema_version"].rsplit(".", 1)[-1]
            schema = json.loads(
                (
                    Path(__file__).resolve().parents[3]
                    / f"schemas/sweep_dwell.{version}.schema.json"
                ).read_text()
            )
            jsonschema.Draft202012Validator(schema).validate(record)
            validate_sweep_dwell(record, run["settings"])
            assert "iq" not in record
        assert records[0]["adaptive"]["hold_seconds"] > 0
        assert records[0]["schema_version"] == "surf.sweep_dwell.v4"
        assert records[0]["episode_modulations"]
        assert records[0]["wide_followup"]["valid"] is True
        assert records[0]["adaptive"]["target_updates"][0]["modulation_guess"] == "FSK_LIKE"
        if len(records) > 2:
            assert records[2]["adaptive"]["hold_seconds"] == 0
        for change in ({"iq": [1, 2]}, {"schema_version": "surf.sweep_dwell.v1"}):
            with pytest.raises(ValueError):
                validate_sweep_dwell(records[0] | change, run["settings"])
        bad = copy.deepcopy(records[0])
        bad["adaptive"]["target_updates"][0]["complete"] = False
        with pytest.raises(ValueError):
            validate_sweep_dwell(bad, run["settings"])
        bad = copy.deepcopy(records[0])
        bad["wide_followup"]["frequency_hz"] += 1_000_000
        with pytest.raises(ValueError):
            validate_sweep_dwell(bad, run["settings"])
        bad = copy.deepcopy(records[0])
        bad["wide_followup"]["components"][0]["iq"] = [0, 1]
        with pytest.raises(ValueError):
            validate_sweep_dwell(bad, run["settings"])
        bad = copy.deepcopy(records[0])
        bad["episode_modulations"][0]["observation_id"] += 1_000_000
        with pytest.raises(ValueError):
            validate_sweep_dwell(bad, run["settings"])
        bad = copy.deepcopy(records[0])
        bad["episode_modulations"][0]["iq"] = [0, 1]
        with pytest.raises(ValueError):
            validate_sweep_dwell(bad, run["settings"])
    finally:
        controller.close()


def test_adaptive_settings_are_bounded(binary: Path, tmp_path: Path) -> None:
    controller = ReceiverController(ObservationRepository(tmp_path / "obs.db"), binary)
    try:
        for scan, hold, target in ((0.1, 5, 5), (0.5, 6, 5), (0.5, 5, 0)):
            with pytest.raises(ValueError):
                controller.start_adaptive_sweep(
                    303_000_000, 305_000_000, 3, scan, hold, target, "simulated"
                )
        with pytest.raises(ValueError, match="8 MS/s"):
            controller.start_native_sweep(
                303_000_000,
                305_000_000,
                3,
                1.5,
                "simulated",
                20_000_000,
                scan_seconds=0.5,
                target_signal_seconds=1,
            )
    finally:
        controller.close()


def test_adaptive_mcp_tool(binary: Path, tmp_path: Path) -> None:
    async def exercise() -> None:
        params = StdioServerParameters(
            command=sys.executable,
            args=[
                "-c",
                "from pathlib import Path; import sys; from surf_mcp import server; "
                "server.receiver_controller.binary=Path(sys.argv[1]); server.main()",
                str(binary),
            ],
            env=dict(
                os.environ,
                SURF_OBSERVATION_DB_PATH=str(tmp_path / "obs.db"),
                SURF_DB_PATH=str(tmp_path / "legacy.db"),
            ),
        )
        async with asyncio.timeout(15):
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    response = await client.call_tool(
                        "start_adaptive_sweep",
                        {
                            "start_freq_hz": 303_000_000,
                            "end_freq_hz": 305_000_000,
                            "duration_seconds": 2.0,
                            "scan_seconds": 0.5,
                            "hold_seconds": 0.5,
                            "target_signal_seconds": 0.5,
                            "source": "simulated",
                        },
                    )
                    assert not response.isError
                    run_id = response.structuredContent["run_id"]
                    for _ in range(100):
                        status = await client.call_tool(
                            "get_native_sweep_status", {"run_id": run_id}
                        )
                        if status.structuredContent["session"]["status"] == "completed":
                            break
                        await asyncio.sleep(0.05)
                    assert status.structuredContent["session"]["status"] == "completed"
                    result = await client.call_tool("get_native_sweep_results", {"run_id": run_id})
                    assert not result.isError
                    assert result.structuredContent["adaptive"] is True
                    assert result.structuredContent["target_count"] >= 1
                    assert result.structuredContent["signal_family_count"] >= 1
                    assert "intermittent_coverage" in result.structuredContent["health_caveats"]
                    episodes = await client.call_tool(
                        "get_signal_episodes", {"run_id": run_id, "limit": 1}
                    )
                    assert not episodes.isError
                    assert episodes.structuredContent["analysis_kind"] == "adaptive_sweep"
                    assert episodes.structuredContent["total_episode_count"] >= 1

    asyncio.run(exercise())
