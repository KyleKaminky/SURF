import asyncio
import copy
import json
import os
import sys
import time
from pathlib import Path

import jsonschema
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from surf_analysis.observation_store import ObservationRepository
from surf_analysis.wide_inspection import validate_wide_inspection
from surf_mcp.controller import ReceiverController


@pytest.fixture(scope="module")
def binary() -> Path:
    path = Path(
        os.environ.get(
            "SURF_RF_TEST_BINARY", Path(__file__).resolve().parents[3] / "target/release/surf-rf"
        )
    )
    if not path.is_file():
        pytest.skip("build surf-rf --release for wide inspection integration tests")
    return path


def wait_for_run(controller: ReceiverController, run_id: str) -> None:
    deadline = time.monotonic() + 12
    while controller.status(run_id)["status"] in ("running", "stale"):
        assert time.monotonic() < deadline
        time.sleep(0.05)


def test_wide_inspection_round_trip_and_strict_schema(binary: Path, tmp_path: Path) -> None:
    controller = ReceiverController(ObservationRepository(tmp_path / "obs.db"), binary)
    try:
        run = controller.start_wide_inspection(445_515_000, 1.5, 200_000, "simulated")
        wait_for_run(controller, run["run_id"])
        result = controller.repository.get_wide_inspection(run["run_id"])
        assert result["session"]["status"] == "completed"
        report = result["inspection"]
        assert report["valid"]
        assert report["classification"] == "NOT_ATTEMPTED"
        assert len(report["components"]) >= 3
        assert any(pair["coincident_frames"] > 0 for pair in report["pairs"])
        assert report["tuner_frequency_hz"] == 446_015_000
        assert all(sum(c["activity_bins"]) == c["frame_hits"] for c in report["components"])
        assert report["schema_version"] == "surf.wide_inspection.v3"
        assert report["episode_windows"]
        assert report["omitted_episode_windows"] == 0
        assert "iq" not in report
        assert len(json.dumps(report).encode()) < 16_384
        schema = json.loads(
            (
                Path(__file__).resolve().parents[3] / "schemas/wide_inspection.v3.schema.json"
            ).read_text()
        )
        jsonschema.Draft202012Validator(schema).validate(report)
        validate_wide_inspection(report)
        episode_page = controller.repository.signal_episodes(run["run_id"])
        episode_schema = json.loads(
            (
                Path(__file__).resolve().parents[3] / "schemas/signal_episodes.v3.schema.json"
            ).read_text()
        )
        jsonschema.Draft202012Validator(episode_schema).validate(episode_page)
        assert episode_page["analysis_kind"] == "wide_inspection"
        assert episode_page["report_valid"] is True
        assert episode_page["total_episode_count"] >= 1
        assert episode_page["episodes"][0]["timing_basis"] == "observed_frames_in_coarse_window"
        assert episode_page["episodes"][0]["power_basis"] == "wide_span_episode_peak"
        assert episode_page["episodes"][0]["component_pairs"]
        assert episode_page["episodes"][0]["segmentation_resolution_ms"] > 0
        assert episode_page["raw_iq_exposed"] is False
        with pytest.raises(ValueError):
            validate_wide_inspection(report | {"iq": [1, 2]})
        altered = copy.deepcopy(report)
        altered["pairs"][0]["overlap_of_less_frequent"] = (
            1.0 - altered["pairs"][0]["overlap_of_less_frequent"]
        )
        with pytest.raises(ValueError):
            validate_wide_inspection(altered)
        altered = copy.deepcopy(report)
        altered["components"][0]["activity_bins"][0] += 1
        with pytest.raises(ValueError):
            validate_wide_inspection(altered)
        altered = report | {"tuner_frequency_hz": report["frequency_hz"]}
        with pytest.raises(ValueError):
            validate_wide_inspection(altered)
        altered = copy.deepcopy(report)
        altered["episode_windows"][0]["pair_coincident_frames"][0] = 600_000
        with pytest.raises(ValueError):
            validate_wide_inspection(altered)
        altered = copy.deepcopy(report)
        altered["episode_windows"][0]["first_seen"] = report["ended_at"]
        with pytest.raises(ValueError):
            validate_wide_inspection(altered)
        previous = copy.deepcopy(report)
        previous["schema_version"] = "surf.wide_inspection.v2"
        del previous["episode_windows"]
        del previous["omitted_episode_windows"]
        previous_schema = json.loads(
            (
                Path(__file__).resolve().parents[3] / "schemas/wide_inspection.v2.schema.json"
            ).read_text()
        )
        jsonschema.Draft202012Validator(previous_schema).validate(previous)
        validate_wide_inspection(previous)
        legacy = copy.deepcopy(report)
        legacy["schema_version"] = "surf.wide_inspection.v1"
        del legacy["tuner_frequency_hz"]
        del legacy["episode_windows"]
        del legacy["omitted_episode_windows"]
        for component in legacy["components"]:
            del component["activity_bins"]
        legacy_schema = json.loads(
            (
                Path(__file__).resolve().parents[3] / "schemas/wide_inspection.v1.schema.json"
            ).read_text()
        )
        jsonschema.Draft202012Validator(legacy_schema).validate(legacy)
        validate_wide_inspection(legacy)
    finally:
        controller.close()


def test_wide_inspection_rejects_unsafe_settings(binary: Path, tmp_path: Path) -> None:
    controller = ReceiverController(ObservationRepository(tmp_path / "obs.db"), binary)
    try:
        for span in (99_999, 200_001):
            with pytest.raises(ValueError):
                controller.start_wide_inspection(445_515_000, 1, span, "simulated")
        with pytest.raises(ValueError, match="1 MHz"):
            controller.start_wide_inspection(1_000_000, 1, 200_000, "simulated")
        with pytest.raises(ValueError):
            controller.start_wide_inspection(445_515_000, 301, 200_000, "simulated")
        for offset in (0, 100_000, 3_000_000):
            with pytest.raises(ValueError):
                controller.start_wide_inspection(
                    445_515_000, 1, 200_000, "simulated", tuning_offset_hz=offset
                )
    finally:
        controller.close()


def test_wide_inspection_mcp_tool(binary: Path, tmp_path: Path) -> None:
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
                    started = await client.call_tool(
                        "start_wide_inspection",
                        {
                            "frequency_hz": 445_515_000,
                            "duration_seconds": 1,
                            "span_hz": 200_000,
                            "source": "simulated",
                            "tuning_offset_hz": -500_000,
                        },
                    )
                    assert not started.isError
                    run_id = started.structuredContent["run_id"]
                    for _ in range(100):
                        status = await client.call_tool("get_monitoring_status", {"run_id": run_id})
                        if status.structuredContent["status"] == "completed":
                            break
                        await asyncio.sleep(0.05)
                    assert status.structuredContent["status"] == "completed"
                    result = await client.call_tool("get_wide_inspection", {"run_id": run_id})
                    assert not result.isError
                    assert (
                        result.structuredContent["inspection"]["classification"] == "NOT_ATTEMPTED"
                    )
                    assert (
                        result.structuredContent["inspection"]["tuner_frequency_hz"] == 445_015_000
                    )
                    episodes = await client.call_tool("get_signal_episodes", {"run_id": run_id})
                    assert not episodes.isError
                    assert episodes.structuredContent["analysis_kind"] == "wide_inspection"
                    assert episodes.structuredContent["total_episode_count"] >= 1
                    assert episodes.structuredContent["schema_version"] == "surf.signal_episodes.v3"
                    assert (
                        episodes.structuredContent["episodes"][0]["power_basis"]
                        == "wide_span_episode_peak"
                    )

    asyncio.run(exercise())
