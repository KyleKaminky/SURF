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
from surf_analysis.inspection import validate_inspection
from surf_analysis.observation_store import ObservationRepository, Retention
from surf_mcp.controller import ReceiverController
from surf_mcp.inspection_report import render_report
from surf_mcp.synthetic_gallery import KINDS, generate_gallery


@pytest.fixture(scope="module")
def binary() -> Path:
    path = Path(
        os.environ.get(
            "SURF_RF_TEST_BINARY", Path(__file__).resolve().parents[3] / "target/release/surf-rf"
        )
    )
    if not path.is_file():
        pytest.skip("build surf-rf --release for inspection integration tests")
    return path


@pytest.fixture(scope="module")
def record(binary: Path) -> dict[str, Any]:
    result = subprocess.run(
        [
            str(binary),
            "--source",
            "simulated",
            "--output",
            "inspection",
            "--inspect-frequency-hz",
            "303980000",
            "--center-freq-hz",
            "304480000",
            "--sample-rate-hz",
            "8000000",
            "--duration-seconds",
            "0.3",
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    lines = result.stdout.splitlines()
    assert len(lines) == 1
    assert len(lines[0]) < 16384
    report = validate_inspection(json.loads(lines[0]))
    end = report["window_start_seconds"] + report["window_duration_ms"] / 1000
    assert end <= 0.3 + 2048 / 8_000_000
    return report


def inspection_settings() -> dict[str, Any]:
    return dict(
        center_freq_hz=304480000,
        sample_rate_hz=8000000,
        fft_size=2048,
        burst_threshold_db=18,
        dc_suppression_bins=5,
        observation_min_detections=3,
        observation_confirm_snr_db=30,
        inspect_frequency_hz=303980000,
        inspect_bandwidth_hz=20000,
    )


def test_real_rust_report_matches_schema_and_correction(record: dict[str, Any]) -> None:
    schema_path = Path(__file__).resolve().parents[3] / "schemas/signal_inspection.v4.schema.json"
    schema = json.loads(schema_path.read_text())
    jsonschema.Draft202012Validator(schema).validate(record)
    assert record["schema_version"] == "surf.signal_inspection.v4"
    assert len(record["iq_density_after"]) == 1024
    assert sum(record["iq_density_on"]) == record["on_sample_count"]
    assert record["modulation_guess"] == "OOK_LIKE"
    assert record["carrier_estimate_valid"]
    assert abs(record["carrier_offset_hz"] - 1500) < 30
    assert record["envelope_transitions"] >= 6


@pytest.mark.parametrize(
    "changes",
    [
        {"iq": [[1, 2]]},
        {"carrier_offset_hz": float("nan")},
        {"iq_density_after": [0]},
        {"decision_reason": []},
        {"modulation_guess": []},
        {"modulation_guess": "QAM"},
        {"schema_version": []},
        {"window_samples": True},
        {"window_samples": []},
        {"source": "unknown"},
        {"sample_gaps": 1},
        {"window_duration_ms": 10**9},
        {"frequency_histogram": [32768] * 32},
        {"amplitude_trace": [float("inf")] * 32},
        {"on_sample_count": 32769},
        {"iq_density_on": [0] * 1024},
        {"amplitude_trace_low": [2] * 64},
        {"envelope_tone_fraction": float("nan")},
        {"method": "bounded_channel_heuristic_v1"},
    ],
)
def test_rejects_raw_malformed_or_unsupported_evidence(
    record: dict[str, Any], changes: dict[str, Any]
):
    with pytest.raises(ValueError):
        validate_inspection(copy.deepcopy(record) | changes)


def test_inspection_is_bound_to_session_and_retention(record: dict[str, Any], tmp_path: Path):
    clock = [1000.0]
    repo = ObservationRepository(tmp_path / "obs.db", Retention(10, 2, 10), lambda: clock[0])
    run = repo.start_capture("simulated", inspection_settings(), 1)
    assert repo.get_inspection(run)["inspection"] is None
    with pytest.raises(ValueError, match="disagrees"):
        repo.add_inspection(run, record | {"frequency_hz": 304000000})
    repo.add_inspection(run, record)
    repo.finish_capture(run, "completed")
    assert repo.storage_status()["inspection_count"] == 1
    assert repo.recent()["observations"] == []
    with pytest.raises(ValueError, match="not running"):
        repo.add_inspection(run, record)
    assert repo.get_inspection(run)["inspection"] == record
    clock[0] += 11
    assert repo.storage_status()["inspection_count"] == 0


def test_html_contains_only_aggregate_plots_and_escaped_status(record: dict[str, Any]):
    report = render_report({"inspection": record, "session": {"status": "<script>bad</script>"}})
    assert report.count("<svg ") == 7
    assert "<script>" not in report
    assert "&lt;script&gt;" in report
    assert "32 x 32 density" in report
    assert "10th-90th percentiles" in report
    assert "not synchronized symbol constellations" in report
    assert "simulated" in report


def downgrade_to_v2(record: dict[str, Any]) -> dict[str, Any]:
    old = copy.deepcopy(record)
    old["schema_version"] = "surf.signal_inspection.v2"
    old["method"] = "bounded_channel_heuristic_v1"
    del old["envelope_tone_fraction"]
    del old["envelope_tone_rate_hz"]
    return old


def test_v3_inspections_remain_readable(record: dict[str, Any]) -> None:
    old = copy.deepcopy(record)
    old["schema_version"] = "surf.signal_inspection.v3"
    old["method"] = "bounded_channel_heuristic_v2"
    schema_path = Path(__file__).resolve().parents[3] / "schemas/signal_inspection.v3.schema.json"
    jsonschema.Draft202012Validator(json.loads(schema_path.read_text())).validate(old)
    assert validate_inspection(old) == old


def test_v2_inspections_remain_readable(record: dict[str, Any]) -> None:
    old = downgrade_to_v2(record)
    schema_path = Path(__file__).resolve().parents[3] / "schemas/signal_inspection.v2.schema.json"
    jsonschema.Draft202012Validator(json.loads(schema_path.read_text())).validate(old)
    assert validate_inspection(old) == old
    assert (
        render_report({"inspection": old, "session": {"status": "completed"}}).count("<svg ") == 7
    )


def test_v1_inspections_remain_readable(record: dict[str, Any]) -> None:
    old = downgrade_to_v2(record)
    old["schema_version"] = "surf.signal_inspection.v1"
    for key in (
        "iq_density_on",
        "on_sample_count",
        "amplitude_trace_low",
        "amplitude_trace_high",
        "frequency_trace_low_hz",
        "frequency_trace_high_hz",
    ):
        del old[key]
    for key in ("iq_density_before", "iq_density_after"):
        fine = old[key]
        old[key] = [
            sum(fine[(2 * row + dy) * 32 + 2 * col + dx] for dy in range(2) for dx in range(2))
            for row in range(16)
            for col in range(16)
        ]
    for key in ("amplitude_trace", "frequency_trace_hz"):
        fine = old[key]
        old[key] = [(fine[i] + fine[i + 1]) / 2 for i in range(0, 64, 2)]
    fine_counts = old["frequency_trace_counts"]
    old["frequency_trace_counts"] = [fine_counts[i] + fine_counts[i + 1] for i in range(0, 64, 2)]
    schema = json.loads(
        (Path(__file__).resolve().parents[3] / "schemas/signal_inspection.schema.json").read_text()
    )
    jsonschema.Draft202012Validator(schema).validate(old)
    assert validate_inspection(old) == old
    report = render_report({"inspection": old, "session": {"status": "completed"}})
    assert report.count("<svg ") == 6
    assert "16 x 16 density" in report


def test_controller_inspection_exclusive_and_bounded(binary: Path, tmp_path: Path):
    controller = ReceiverController(ObservationRepository(tmp_path / "obs.db"), binary)
    try:
        for duration in (0, 31, float("inf")):
            with pytest.raises(ValueError):
                controller.start_signal_inspection(303980000, duration, source="simulated")
        with pytest.raises(ValueError, match="synthetic fixture"):
            controller.start_signal_inspection(
                303980000, 0.3, source="hackrf-native", simulated_inspection_kind="am"
            )
        run = controller.start_signal_inspection(303980000, 0.3, source="simulated")
        with pytest.raises(RuntimeError, match="busy"):
            controller.start_monitoring(304480000, 1, "simulated")
        until = time.monotonic() + 5
        while controller.status(run["run_id"])["status"] == "running" and time.monotonic() < until:
            time.sleep(0.02)
        result = controller.repository.get_inspection(run["run_id"])
        assert result["session"]["status"] == "completed"
        assert result["inspection"]["modulation_guess"] == "OOK_LIKE"
        export = tmp_path / "report.html"
        subprocess.run(
            [
                sys.executable,
                "-m",
                "surf_mcp.inspection_report",
                run["run_id"],
                "--db",
                str(controller.repository.path),
                "--output",
                str(export),
            ],
            check=True,
            capture_output=True,
            timeout=5,
        )
        assert export.read_text().count("<svg ") == 7
        am = controller.start_signal_inspection(
            303980000, 0.3, source="simulated", simulated_inspection_kind="am"
        )
        until = time.monotonic() + 5
        while controller.status(am["run_id"])["status"] == "running" and time.monotonic() < until:
            time.sleep(0.02)
        am_result = controller.repository.get_inspection(am["run_id"])
        assert am_result["session"]["status"] == "completed"
        assert am_result["session"]["settings"]["simulated_inspection_kind"] == "am"
        assert am_result["inspection"]["modulation_guess"] == "AM_LIKE"
    finally:
        controller.close()


def test_synthetic_gallery_is_bounded_and_explicit(binary: Path, tmp_path: Path) -> None:
    output = tmp_path / "gallery"
    rows = generate_gallery(binary, output)
    assert [row["truth"] for row in rows] == list(KINDS)
    assert {row["truth"]: row["guess"] for row in rows} == {
        "ook": "OOK_LIKE",
        "fsk": "FSK_LIKE",
        "am": "AM_LIKE",
        "fm": "FM_LIKE",
        "bpsk": "UNKNOWN",
        "carrier": "UNKNOWN",
        "noise": "UNKNOWN",
    }
    assert set(path.name for path in output.iterdir()) == {
        "index.html",
        *(f"{kind}.html" for kind in KINDS),
    }
    assert "not live RF" in (output / "index.html").read_text()
    with pytest.raises(ValueError, match="already exists"):
        generate_gallery(binary, output)


def test_native_mcp_inspection_tools(binary: Path, tmp_path: Path):
    async def exercise():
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
                    result = await client.call_tool(
                        "start_signal_inspection",
                        {
                            "frequency_hz": 303980000,
                            "duration_seconds": 0.3,
                            "source": "simulated",
                        },
                    )
                    assert not result.isError
                    run_id = result.structuredContent["run_id"]
                    for _ in range(100):
                        report = await client.call_tool("get_signal_inspection", {"run_id": run_id})
                        assert not report.isError
                        data = report.structuredContent
                        if data["session"]["status"] != "running":
                            break
                        await asyncio.sleep(0.03)
                    assert data["session"]["status"] == "completed"
                    assert data["inspection"]["modulation_guess"] == "OOK_LIKE"
                    assert data["inspection"]["source"] == "simulated"
                    rejected = await client.call_tool(
                        "start_signal_inspection",
                        {
                            "frequency_hz": 303980000,
                            "source": "hackrf-native",
                            "simulated_inspection_kind": "am",
                        },
                    )
                    assert rejected.isError
                    am = await client.call_tool(
                        "start_signal_inspection",
                        {
                            "frequency_hz": 303980000,
                            "duration_seconds": 0.3,
                            "source": "simulated",
                            "simulated_inspection_kind": "am",
                        },
                    )
                    assert not am.isError
                    for _ in range(100):
                        report = await client.call_tool(
                            "get_signal_inspection", {"run_id": am.structuredContent["run_id"]}
                        )
                        assert not report.isError
                        data = report.structuredContent
                        if data["session"]["status"] != "running":
                            break
                        await asyncio.sleep(0.03)
                    assert data["session"]["status"] == "completed"
                    assert data["inspection"]["modulation_guess"] == "AM_LIKE"
                    assert data["session"]["settings"]["simulated_inspection_kind"] == "am"

    asyncio.run(exercise())
