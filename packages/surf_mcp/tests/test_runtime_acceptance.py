"""Exercise the M1 workflow over stdio with disposable MCP processes and state."""

import asyncio
import hashlib
import json
import os
import shlex
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from surf_mcp.runtime_info import RuntimeInfo

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_BINARY = REPO_ROOT / "target/release/surf-rf"
SWEEP = {
    "start_freq_hz": 303_000_000,
    "end_freq_hz": 305_000_000,
    "duration_seconds": 3.0,
    "dwell_seconds": 1.0,
    "source": "simulated",
    "sample_rate_hz": 8_000_000,
}


@pytest.fixture(scope="module")
def acceptance_binary() -> Path:
    binary = Path(os.environ.get("SURF_RF_TEST_BINARY", DEFAULT_BINARY)).resolve()
    if not binary.is_file() or not os.access(binary, os.X_OK):
        pytest.fail(f"Build surf-rf with cargo build --release -p surf-rf for acceptance: {binary}")
    return binary


@asynccontextmanager
async def surf_client(binary: Path, directory: Path) -> AsyncIterator[ClientSession]:
    directory.mkdir(exist_ok=True)
    args = ["-m", "surf_mcp.server"]
    if binary != DEFAULT_BINARY:
        # Substitute a fresh out-of-tree build or incompatible receiver fixture.
        args = [
            "-c",
            "from pathlib import Path; import sys; from surf_mcp import server; "
            "server.receiver_controller.binary=Path(sys.argv[1]); server.main()",
            str(binary),
        ]
    params = StdioServerParameters(
        command=sys.executable,
        args=args,
        cwd=REPO_ROOT,
        env={
            "SURF_OBSERVATION_DB_PATH": str(directory / "observations.sqlite3"),
            "SURF_DB_PATH": str(directory / "legacy.sqlite3"),
            "SURF_RECEIVER_LOCK_PATH": os.environ["SURF_RECEIVER_LOCK_PATH"],
            "PYTHONDONTWRITEBYTECODE": "1",
        },
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as client:
            await client.initialize()
            yield client


async def tool(client: ClientSession, name: str, **arguments: Any) -> dict[str, Any]:
    response = await client.call_tool(name, arguments)
    assert not response.isError, (name, response.content)
    assert response.structuredContent is not None, (name, response.content)
    return response.structuredContent


async def poll_report(
    client: ClientSession,
    name: str,
    run_id: str,
    ready: Callable[[dict[str, Any]], bool],
) -> dict[str, Any]:
    for _ in range(180):
        report = await tool(client, name, run_id=run_id)
        if ready(report):
            return report
        await asyncio.sleep(0.05)
    pytest.fail(f"{name} did not reach the expected state for {run_id}: {report}")


def terminal(report: dict[str, Any]) -> bool:
    return report["session"]["status"] in ("completed", "cancelled", "failed", "interrupted")


def test_simulated_sweep_inspection_and_retention_over_stdio(
    acceptance_binary: Path, tmp_path: Path
) -> None:
    async def exercise() -> None:
        async with asyncio.timeout(35):
            async with (
                surf_client(acceptance_binary, tmp_path) as client,
                surf_client(acceptance_binary, tmp_path / "peer") as peer,
            ):
                tools = await client.list_tools()
                assert "get_runtime_info" in {entry.name for entry in tools.tools}
                runtime = await tool(client, "get_runtime_info")
                assert runtime["schema_version"] == "surf.runtime_info.v1"
                assert runtime["server"]["repository_root"] == str(REPO_ROOT)
                assert (
                    Path(runtime["server"]["python_executable"]).resolve()
                    == Path(sys.executable).resolve()
                )
                assert runtime["server"]["pid"] > 0
                assert runtime["server"]["source_changed_since_start"] is False
                assert len(runtime["server"]["source_sha256"]) == 64
                assert await tool(client, "get_runtime_info") == runtime
                assert runtime["receiver_binary"] == {
                    "path": str(acceptance_binary),
                    "exists": True,
                    "executable": True,
                    "sha256": hashlib.sha256(acceptance_binary.read_bytes()).hexdigest(),
                }
                assert "surf.sweep_dwell.v4" in runtime["supported_metadata_schemas"]
                assert runtime["raw_iq_exposed"] is False
                assert (await tool(client, "get_receiver_status"))["status"] == "not_monitored"

                sweep = await tool(client, "start_native_sweep", **SWEEP)
                assert sweep["status"] == "running"
                sweep_id = sweep["run_id"]
                completed = await poll_report(client, "get_native_sweep_status", sweep_id, terminal)
                assert completed["session"]["status"] == "completed"
                results = await tool(client, "get_native_sweep_results", run_id=sweep_id)
                assert results["session"]["source"] == "simulated"
                assert results["session"]["settings"]["sample_rate_hz"] == SWEEP["sample_rate_hz"]
                assert results["session"]["sample_flow_verified"]
                assert results["session"]["failure"] is None
                assert results["covered_fraction_ever"] == 1
                assert results["healthy_dwells"] >= 2
                assert "intermittent_coverage" in results["health_caveats"]
                candidate = results["candidate_groups"][0]
                assert candidate["modulation_guess"] == "UNKNOWN"
                assert candidate["first_seen"] <= candidate["last_seen"]
                assert candidate["peak_power_dbfs"] <= 0
                report = await tool(client, "export_native_sweep_report", run_id=sweep_id)
                assert report["status"] == "completed"
                assert report["source_label"] == "Simulated"
                assert report["covered_fraction_ever"] == results["covered_fraction_ever"]
                assert report["retained_history_complete"]
                assert report["notable_detections"]
                episodes = await tool(client, "get_signal_episodes", run_id=sweep_id)
                strongest = next(
                    e
                    for e in episodes["episodes"]
                    if e["episode_id"] == candidate["strongest_episode_id"]
                )
                assert strongest["frequency_hz"] == candidate["strongest_track_frequency_hz"]
                assert strongest["peak_power_dbfs"] == candidate["peak_power_dbfs"]
                report_path = Path(report["report_path"])
                assert report_path.parent == tmp_path.resolve() / "sweep-reports"
                report_html = report_path.read_text(encoding="utf-8")
                assert "303–305 MHz survey" in report_html
                assert "Frequency (MHz)" in report_html and "<svg " in report_html

                inspection_args = {
                    "frequency_hz": candidate["strongest_track_frequency_hz"],
                    "duration_seconds": 0.3,
                    "channel_bandwidth_hz": 20_000,
                    "source": "simulated",
                }
                inspection = await tool(client, "start_signal_inspection", **inspection_args)
                inspection_id = inspection["run_id"]
                assert inspection_id != sweep_id
                inspected = await poll_report(
                    client, "get_signal_inspection", inspection_id, terminal
                )
                assert inspected["session"]["status"] == "completed"
                assert inspected["session"]["sample_flow_verified"]
                assert (
                    inspected["inspection"]["frequency_hz"]
                    == candidate["strongest_track_frequency_hz"]
                )
                assert "iq_density_on" not in inspected["inspection"]
                detail = await tool(
                    client, "get_signal_inspection", run_id=inspection_id, include_plot_data=True
                )
                assert len(detail["inspection"]["iq_density_on"]) == 1024
                narrow = await tool(client, "export_inspection_report", run_id=inspection_id)
                assert narrow["kind"] == "narrow"
                assert "OOK_LIKE" in Path(narrow["report_path"]).read_text()
                assert inspected["inspection"]["source"] == "simulated"
                assert inspected["inspection"]["modulation_guess"] == "OOK_LIKE"

                wide_args = SWEEP | {
                    "start_freq_hz": 300_000_000,
                    "end_freq_hz": 450_000_000,
                    "duration_seconds": 15.0,
                }
                wide = await tool(client, "start_native_sweep", **wide_args)
                wide_id = wide["run_id"]
                progress = await poll_report(
                    client,
                    "get_native_sweep_status",
                    wide_id,
                    lambda report: report["healthy_dwells"] > 0 or terminal(report),
                )
                assert progress["session"]["status"] == "running"
                rejected = await peer.call_tool("start_signal_inspection", inspection_args)
                assert rejected.isError
                assert "receiver busy" in rejected.model_dump_json()
                assert (await tool(peer, "get_receiver_status"))["status"] == "not_monitored"

                stopped = await tool(client, "stop_native_sweep", run_id=wide_id)
                assert stopped["stop_requested"]
                cancelled = await poll_report(client, "get_native_sweep_status", wide_id, terminal)
                assert cancelled["session"]["status"] == "cancelled"
                partial = await tool(client, "get_native_sweep_results", run_id=wide_id)
                assert 0 < partial["covered_fraction_ever"] < 1
                assert partial["healthy_dwells"] >= progress["healthy_dwells"]
                assert "capture_not_completed" in partial["health_caveats"]
                dwells = await tool(client, "list_native_sweep_dwells", run_id=wide_id, limit=1)
                assert dwells["dwells"][0]["source"] == "simulated"
                assert dwells["dwells"][0]["coverage_valid"]
                partial_report = await tool(client, "export_native_sweep_report", run_id=wide_id)
                assert partial_report["status"] == "cancelled"
                assert partial_report["covered_fraction_ever"] == partial["covered_fraction_ever"]

            async with surf_client(acceptance_binary, tmp_path) as restarted:
                new_runtime = await tool(restarted, "get_runtime_info")
                assert new_runtime["server"]["instance_id"] != runtime["server"]["instance_id"]
                assert new_runtime["server"]["started_at"] >= runtime["server"]["started_at"]
                assert new_runtime["server"]["source_sha256"] == runtime["server"]["source_sha256"]
                assert new_runtime["receiver_binary"] == runtime["receiver_binary"]
                recent = await tool(
                    restarted, "list_recent_sweeps", source="simulated", finished_only=True
                )
                assert [row["run_id"] for row in recent["sweeps"]] == [wide_id, sweep_id]
                live = await tool(restarted, "list_recent_sweeps", limit=1, source="hackrf-native")
                assert live["sweeps"] == []
                saved_report = await tool(
                    restarted, "export_native_sweep_report", run_id=recent["sweeps"][1]["run_id"]
                )
                assert saved_report == report
                assert report_path.read_text(encoding="utf-8") == report_html
                assert len(list(report_path.parent.glob(f"survey-{sweep_id}-*.html"))) == 1
                assert await tool(restarted, "get_native_sweep_results", run_id=sweep_id) == results
                assert (
                    await tool(restarted, "get_signal_inspection", run_id=inspection_id)
                    == inspected
                )
                assert await tool(restarted, "get_native_sweep_results", run_id=wide_id) == partial
                assert (
                    await tool(restarted, "list_native_sweep_dwells", run_id=wide_id, limit=1)
                    == dwells
                )

    asyncio.run(exercise())


def test_runtime_source_change_and_missing_binary(tmp_path: Path) -> None:
    source = tmp_path / "server.py"
    source.write_text("# original source\n")
    binary = tmp_path / "missing-receiver"
    runtime = RuntimeInfo(tmp_path, binary, source)
    startup = runtime.report()
    assert startup["server"]["source_changed_since_start"] is False
    assert startup["receiver_binary"] == {
        "path": str(binary),
        "exists": False,
        "executable": False,
        "sha256": None,
    }

    source.write_text("# edited source\n")
    edited = runtime.report()
    assert edited["server"]["source_changed_since_start"] is True
    assert edited["server"]["source_sha256"] == startup["server"]["source_sha256"]
    restarted = RuntimeInfo(tmp_path, binary, source).report()
    assert restarted["server"]["source_changed_since_start"] is False
    assert restarted["server"]["source_sha256"] != startup["server"]["source_sha256"]

    source.unlink()
    assert runtime.report()["server"]["source_changed_since_start"] is None
    assert RuntimeInfo(tmp_path, binary, source).report()["server"]["source_sha256"] is None


def test_incompatible_receiver_metadata_fails_safely_and_recovers_over_stdio(
    acceptance_binary: Path, tmp_path: Path
) -> None:
    # Keep one genuine completed dwell before injecting incompatible output.
    stream = subprocess.run(
        [
            str(acceptance_binary),
            "--source",
            "simulated",
            "--output",
            "sweep",
            "--sweep-start-hz",
            str(SWEEP["start_freq_hz"]),
            "--sweep-end-hz",
            str(SWEEP["end_freq_hz"]),
            "--sweep-dwell-seconds",
            str(SWEEP["dwell_seconds"]),
            "--sample-rate-hz",
            str(SWEEP["sample_rate_hz"]),
            "--duration-seconds",
            "1.2",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    first_dwell = shlex.quote(stream.stdout.splitlines()[0])
    incompatible = tmp_path / "incompatible-receiver"
    payload = {
        "schema_version": "surf.sweep_dwell.v999-SURF_PRIVATE_VERSION",
        "iq": [1, 2, 3],
        "debug": "SURF_PRIVATE_PAYLOAD",
    }
    incompatible.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' {first_dwell}\n"
        f"printf '%s\\n' '{json.dumps(payload)}'\n"
        "printf '%s\\n' 'SURF_PRIVATE_STDERR' >&2\n"
    )
    incompatible.chmod(0o700)

    async def exercise() -> None:
        async with asyncio.timeout(25):
            async with surf_client(incompatible, tmp_path) as client:
                sweep = await tool(client, "start_native_sweep", **SWEEP)
                failed_id = sweep["run_id"]
                failed = await poll_report(client, "get_native_sweep_status", failed_id, terminal)
                session = failed["session"]
                assert session["status"] == "failed"
                assert session["failure"] == {
                    "code": "unsupported_metadata_schema",
                    "message": "Receiver emitted an unsupported metadata schema.",
                    "next_step": "Rebuild surf-rf, then restart the MCP server.",
                }
                assert session["sample_flow_verified"]
                assert failed["dwell_count"] == failed["healthy_dwells"] == 1
                results = await tool(client, "get_native_sweep_results", run_id=failed_id)
                assert 0 < results["covered_fraction_ever"] < 1
                assert results["candidate_groups"]
                assert "capture_not_completed" in results["health_caveats"]

                for name in (
                    "get_native_sweep_status",
                    "get_native_sweep_results",
                    "get_monitoring_status",
                ):
                    response = await client.call_tool(name, {"run_id": failed_id})
                    assert not response.isError
                    assert "SURF_PRIVATE_" not in response.model_dump_json()
                assert b"SURF_PRIVATE_" not in (tmp_path / "observations.sqlite3").read_bytes()

                # Recover in a fresh server while the failed server is still alive.
                # This proves failure released the lease without process shutdown.
                async with surf_client(acceptance_binary, tmp_path) as restarted:
                    retained = await tool(restarted, "get_native_sweep_status", run_id=failed_id)
                    assert retained == failed
                    sweep = await tool(
                        restarted,
                        "start_adaptive_sweep",
                        start_freq_hz=SWEEP["start_freq_hz"],
                        end_freq_hz=SWEEP["end_freq_hz"],
                        duration_seconds=2.0,
                        scan_seconds=0.5,
                        hold_seconds=0.5,
                        target_signal_seconds=0.5,
                        source="simulated",
                    )
                    recovery_id = sweep["run_id"]
                    assert recovery_id != failed_id
                    recovered = await poll_report(
                        restarted, "get_native_sweep_status", recovery_id, terminal
                    )
                    assert recovered["session"]["status"] == "completed"
                    assert recovered["session"]["failure"] is None
                    assert recovered["healthy_dwells"] >= 1
                    dwells = await tool(
                        restarted, "list_native_sweep_dwells", run_id=recovery_id, limit=1
                    )
                    assert dwells["dwells"][0]["schema_version"] == "surf.sweep_dwell.v4"

    asyncio.run(exercise())
