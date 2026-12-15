import asyncio
import copy
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from surf_analysis.observation_store import ObservationRepository, Retention
from surf_analysis.sweep import plan_centers, validate_sweep_dwell
from surf_mcp.collector import capture_command
from surf_mcp.controller import ReceiverController
from surf_mcp.sweep_report import export_sweep_report


@pytest.fixture(scope="module")
def binary() -> Path:
    path = Path(
        os.environ.get(
            "SURF_RF_TEST_BINARY", Path(__file__).resolve().parents[3] / "target/release/surf-rf"
        )
    )
    if not path.is_file():
        pytest.skip("build surf-rf --release for native sweep integration tests")
    return path


def settings() -> dict[str, Any]:
    centers, _ = plan_centers(303_000_000, 305_000_000, 8_000_000)
    return dict(
        center_freq_hz=centers[0],
        sample_rate_hz=8_000_000,
        fft_size=2048,
        burst_threshold_db=18.0,
        dc_suppression_bins=5,
        observation_min_detections=3,
        observation_confirm_snr_db=30.0,
        sweep_start_hz=303_000_000,
        sweep_end_hz=305_000_000,
        sweep_dwell_seconds=1.0,
    )


@pytest.fixture(scope="module")
def stream(binary: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    result = subprocess.run(
        [
            str(binary),
            "--source",
            "simulated",
            "--output",
            "sweep",
            "--sweep-start-hz",
            "303000000",
            "--sweep-end-hz",
            "305000000",
            "--sample-rate-hz",
            "8000000",
            "--duration-seconds",
            "2.3",
            "--sweep-dwell-seconds",
            "1",
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    records = [json.loads(line) for line in result.stdout.splitlines()]
    summary = json.loads(result.stderr)
    return records, summary


def test_plans_cover_range_without_relying_on_center_dc() -> None:
    for start, end, rate in [
        (300_000_000, 450_000_000, 8_000_000),
        (902_000_000, 928_000_000, 8_000_000),
        (303_000_000, 305_000_000, 2_000_000),
    ]:
        centers, radius = plan_centers(start, end, rate)
        assert len(centers) <= 256
        for frequency in range(start, end + 1, 25_000):
            assert any(50_000 < abs(frequency - center) < radius for center in centers)


def test_real_rust_stream_is_bounded_and_schema_valid(
    stream: tuple[list[dict[str, Any]], dict[str, Any]],
) -> None:
    records, summary = stream
    schema = json.loads(
        (Path(__file__).resolve().parents[3] / "schemas/sweep_dwell.schema.json").read_text()
    )
    assert len(records) >= 2
    assert summary["status"] == "completed"
    assert summary["processed_frames"] == sum(r["processed_frames"] for r in records)
    for i, record in enumerate(records):
        jsonschema.Draft202012Validator(schema).validate(record)
        validate_sweep_dwell(record, settings())
        assert record["sequence"] == i
        assert len(record["candidates"]) <= 8
        assert len(json.dumps(record).encode()) < 16_384
        assert "iq" not in record and "samples" not in record
        assert all(c["modulation_guess"] == "UNKNOWN" for c in record["candidates"])


@pytest.mark.parametrize(
    "change",
    [
        {"iq": [1, 2]},
        {"sequence": 10000},
        {"center_freq_hz": 304_000_000},
        {"usable_start_hz": 0},
        {"processed_samples": 10},
        {"coverage_valid": False},
        {"started_at": float("nan")},
        {"receiver": {"raw": [1, 2]}},
        {"candidates": [{}]},
    ],
)
def test_rejects_malformed_or_raw_metadata(
    stream: tuple[list[dict[str, Any]], dict[str, Any]], change: dict[str, Any]
) -> None:
    record = copy.deepcopy(stream[0][0]) | change
    with pytest.raises(ValueError):
        validate_sweep_dwell(record, settings())


def test_sweep_storage_binding_results_and_retention(
    stream: tuple[list[dict[str, Any]], dict[str, Any]], tmp_path: Path
) -> None:
    records, summary = stream
    clock = [time.time()]
    repo = ObservationRepository(tmp_path / "obs.db", Retention(10, 2, 10), lambda: clock[0])
    run_id = repo.start_capture("simulated", settings(), 2.3)
    wrong_source = copy.deepcopy(records[0])
    wrong_source["source"] = "hackrf"
    wrong_source["receiver"]["received_samples"] = (
        wrong_source["processed_samples"] + wrong_source["settled_samples"]
    )
    with pytest.raises(ValueError, match="source"):
        repo.add_sweep_dwell(run_id, wrong_source)
    repo.add_sweep_dwell(run_id, records[0])
    with pytest.raises(ValueError, match="sequence"):
        repo.add_sweep_dwell(run_id, records[0])
    repo.add_sweep_dwell(run_id, records[1])
    repo.finish_capture(run_id, "completed", summary)
    status = repo.sweep_status(run_id)
    assert status["dwell_count"] == 2
    assert status["completed_cycles"] == 1
    result = repo.sweep_results(run_id)
    assert result["covered_fraction_ever"] == 1
    assert result["candidate_group_count"] >= 1
    assert all(g["modulation_guess"] == "UNKNOWN" for g in result["candidate_groups"])
    episode_page = repo.signal_episodes(run_id, limit=1)
    episode_schema = json.loads(
        (Path(__file__).resolve().parents[3] / "schemas/signal_episodes.v3.schema.json").read_text()
    )
    jsonschema.Draft202012Validator(episode_schema).validate(episode_page)
    assert episode_page["analysis_kind"] == "native_sweep"
    assert episode_page["retained_history_complete"]
    assert episode_page["total_episode_count"] >= 1
    assert len(episode_page["episodes"]) == 1
    assert episode_page["episodes"][0]["timing_basis"] == "sample_timestamps"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.Draft202012Validator(episode_schema).validate(episode_page | {"iq": [1, 2]})
    if episode_page["has_more"]:
        next_page = repo.signal_episodes(run_id, limit=1, offset=1)
        assert next_page["episodes"][0]["episode_id"] != episode_page["episodes"][0]["episode_id"]
    assert repo.sweep_dwells(run_id, 1, 1)["dwells"][0]["sequence"] == 1
    with pytest.raises(ValueError, match="not running"):
        repo.add_sweep_dwell(run_id, records[0])
    clock[0] += 11
    assert repo.storage_status()["sweep_dwell_count"] == 0


def test_recent_sweeps_filter_before_limiting_and_respect_retention(tmp_path: Path) -> None:
    now = [1000.0]
    repo = ObservationRepository(tmp_path / "obs.db", Retention(max_age_seconds=30), lambda: now[0])
    live = repo.start_capture("hackrf", settings(), 5)
    repo.finish_capture(live, "completed")
    now[0] += 1
    fixed_settings = {
        key: value for key, value in settings().items() if not key.startswith("sweep_")
    }
    monitor = repo.start_capture("hackrf", fixed_settings, 5)
    repo.finish_capture(monitor, "completed")
    now[0] += 1
    simulated = repo.start_capture("simulated", settings(), 5)
    assert repo.list_recent_sweeps(limit=1, source="hackrf")["sweeps"][0]["run_id"] == live
    assert repo.list_recent_sweeps(finished_only=True)["sweeps"][0]["run_id"] == live
    now[0] += 4
    latest = repo.list_recent_sweeps(limit=1)["sweeps"][0]
    assert latest["run_id"] == simulated
    assert latest["status"] == "stale"
    now[0] += 30
    assert repo.list_recent_sweeps()["sweeps"] == []
    with pytest.raises(ValueError, match="limit"):
        repo.list_recent_sweeps(limit=51)


def test_sweep_report_excludes_unhealthy_dwell(
    stream: tuple[list[dict[str, Any]], dict[str, Any]], tmp_path: Path
) -> None:
    records, _ = stream
    repo = ObservationRepository(tmp_path / "obs.db")
    run_id = repo.start_capture("simulated", settings(), 2.3)
    rejected = records[0] | {"sample_discontinuities": 1, "coverage_valid": False}
    assert rejected["candidates"]
    repo.add_sweep_dwell(run_id, rejected)
    with pytest.raises(ValueError, match="still running"):
        export_sweep_report(repo, run_id)
    repo.finish_capture(run_id, "failed")

    report = export_sweep_report(repo, run_id)
    assert report["status"] == "failed"
    assert report["retained_dwells"] == 1
    assert report["healthy_dwells"] == 0
    assert report["covered_fraction_ever"] == 0
    assert report["retained_detection_count"] == 0
    assert report["sample_discontinuities"] is None
    assert not report["retained_history_complete"]
    html = Path(report["report_path"]).read_text(encoding="utf-8")
    assert "No retained dwell passed the coverage checks." in html
    assert "Final receiver counters are unavailable." in html


def test_command_and_controller_exclusive(binary: Path, tmp_path: Path) -> None:
    command = capture_command(binary, "simulated", settings(), 2.3)
    assert command[command.index("--output") + 1] == "sweep"
    with pytest.raises(ValueError):
        capture_command(binary, "hackrf", settings(), 2.3)
    with pytest.raises(ValueError):
        capture_command(binary, "simulated", settings() | {"sweep_end_hz": 303_100_000}, 2.3)
    controller = ReceiverController(ObservationRepository(tmp_path / "obs.db"), binary)
    try:
        for rate in (0, 10_000_000, 20_000_001, True):
            with pytest.raises(ValueError):
                controller.start_native_sweep(303_000_000, 305_000_000, 2.3, 1, "simulated", rate)
        for duration in (0, 1801, float("nan")):
            with pytest.raises(ValueError):
                controller.start_native_sweep(
                    303_000_000, 305_000_000, duration, source="simulated"
                )
        run = controller.start_native_sweep(303_000_000, 305_000_000, 2.3, 1, "simulated")
        with pytest.raises(RuntimeError, match="busy"):
            controller.start_monitoring(304_480_000, 1, "simulated")
        until = time.monotonic() + 8
        while controller.status(run["run_id"])["status"] in ("running", "stale"):
            assert time.monotonic() < until
            time.sleep(0.05)
        result = controller.repository.sweep_results(run["run_id"])
        assert result["session"]["status"] == "completed"
        assert result["dwell_count"] >= 2
        assert result["covered_fraction_ever"] == 1
    finally:
        controller.close()


def test_20_msps_sweep_records_rate_and_fft(binary: Path, tmp_path: Path) -> None:
    controller = ReceiverController(ObservationRepository(tmp_path / "obs.db"), binary)
    try:
        run = controller.start_native_sweep(
            303_000_000, 305_000_000, 3.5, 1, "simulated", 20_000_000
        )
        until = time.monotonic() + 10
        while controller.status(run["run_id"])["status"] in ("running", "stale"):
            assert time.monotonic() < until
            time.sleep(0.05)
        result = controller.repository.sweep_results(run["run_id"])
        assert result["session"]["status"] == "completed"
        assert result["session"]["settings"]["sample_rate_hz"] == 20_000_000
        assert result["session"]["settings"]["fft_size"] == 4096
        assert result["dwell_count"] >= 1
        assert result["healthy_dwells"] >= 1
    finally:
        controller.close()


def test_sweep_can_cancel_without_claiming_unvisited_coverage(binary: Path, tmp_path: Path) -> None:
    controller = ReceiverController(ObservationRepository(tmp_path / "obs.db"), binary)
    try:
        run = controller.start_native_sweep(300_000_000, 450_000_000, 10, 1, "simulated")
        controller.stop_monitoring(run["run_id"])
        until = time.monotonic() + 6
        while controller.status(run["run_id"])["status"] in ("running", "stale"):
            assert time.monotonic() < until
            time.sleep(0.02)
        result = controller.repository.sweep_results(run["run_id"])
        assert result["session"]["status"] == "cancelled"
        assert result["covered_fraction_ever"] < 1
    finally:
        controller.close()


def test_native_mcp_sweep_tools(binary: Path, tmp_path: Path) -> None:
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
                        "start_native_sweep",
                        {
                            "start_freq_hz": 303_000_000,
                            "end_freq_hz": 305_000_000,
                            "duration_seconds": 3.0,
                            "dwell_seconds": 1,
                            "source": "simulated",
                        },
                    )
                    assert not response.isError
                    run_id = response.structuredContent["run_id"]
                    for _ in range(100):
                        status = await client.call_tool(
                            "get_native_sweep_status", {"run_id": run_id}
                        )
                        assert not status.isError
                        if status.structuredContent["session"]["status"] in (
                            "completed",
                            "cancelled",
                            "failed",
                        ):
                            break
                        await asyncio.sleep(0.05)
                    assert status.structuredContent["session"]["status"] == "completed"
                    result = await client.call_tool("get_native_sweep_results", {"run_id": run_id})
                    assert not result.isError
                    assert result.structuredContent["healthy_dwells"] >= 1
                    page = await client.call_tool(
                        "list_native_sweep_dwells", {"run_id": run_id, "limit": 1}
                    )
                    assert len(page.structuredContent["dwells"]) == 1
                    rejected = await client.call_tool(
                        "start_native_sweep",
                        {
                            "start_freq_hz": 303_000_000,
                            "end_freq_hz": 305_000_000,
                            "duration_seconds": 1.2,
                            "source": "simulated",
                            "sample_rate_hz": 10_000_000,
                        },
                    )
                    assert rejected.isError
                    wide = await client.call_tool(
                        "start_native_sweep",
                        {
                            "start_freq_hz": 303_000_000,
                            "end_freq_hz": 305_000_000,
                            "duration_seconds": 1.2,
                            "dwell_seconds": 1,
                            "source": "simulated",
                            "sample_rate_hz": 20_000_000,
                        },
                    )
                    assert not wide.isError
                    wide_id = wide.structuredContent["run_id"]
                    for _ in range(100):
                        wide_status = await client.call_tool(
                            "get_native_sweep_status", {"run_id": wide_id}
                        )
                        if wide_status.structuredContent["session"]["status"] == "completed":
                            break
                        await asyncio.sleep(0.05)
                    assert wide_status.structuredContent["session"]["status"] == "completed"
                    assert (
                        wide_status.structuredContent["session"]["settings"]["sample_rate_hz"]
                        == 20_000_000
                    )

    asyncio.run(exercise())
