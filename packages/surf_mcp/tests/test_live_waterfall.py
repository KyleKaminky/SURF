import asyncio
import json
from pathlib import Path

import jsonschema
import pytest
from surf_analysis.observation_store import ObservationRepository
from surf_analysis.wide_inspection import LIVE_ROW_SCHEMA
from surf_mcp.collector import REPO_ROOT
from surf_mcp.live_waterfall import LiveWaterfall
from test_observation_collector import settings
from test_runtime_acceptance import DEFAULT_BINARY, surf_client, tool


def test_preview_boundaries_and_display_gaps(tmp_path: Path) -> None:
    repo = ObservationRepository(tmp_path / "live.db")
    args = dict(
        settings(),
        center_freq_hz=446_015_000,
        wide_frequency_hz=445_515_000,
        wide_span_hz=100_000,
        sample_rate_hz=8_000_000,
        fft_size=4096,
    )
    run = repo.start_capture("simulated", args, 20)
    display = LiveWaterfall(repo, run)
    row = dict(
        schema_version=LIVE_ROW_SCHEMA,
        capture_id="test",
        source="simulated",
        index=0,
        frames=256,
        first_bin_hz=445_466_171.875,
        peak_dbfs="A" * 51,
        sample_gaps=0,
        clipped_samples=2,
        dropped_samples=0,
        invalid_transfers=0,
    )
    schema = json.loads((REPO_ROOT / "schemas/waterfall_row.v1.schema.json").read_text())
    jsonschema.Draft202012Validator(schema).validate(row)
    display.push(row)
    assert repo.receiver_status(run)["sample_flow_verified"]
    assert repo.get_wide_inspection(run)["inspection"] is None
    for change in (
        {"iq": []},
        {"source": "hackrf"},
        {"capture_id": "other"},
        {"frames": 257},
        {"index": 0},
        {"index": 2000},
        {"peak_dbfs": "<" * 51},
        {"peak_dbfs": "A" * 52},
        {"first_bin_hz": 445_515_000},
        {"clipped_samples": 0},
    ):
        with pytest.raises(ValueError):
            display.push(row | {"index": 1} | change)
    display.push(row | {"index": 80})
    feed = display._feed.read_text()
    assert '"missing":79' in feed
    assert '"frames":[' + "0," * 63 + "256]" in feed
    assert len(feed) < 16384
    repo.finish_capture(run, "failed")
    display.finish()
    assert "No final waterfall" in display.path.read_text()
    assert '"finished":true' in display._feed.read_text()
    assert "peak_dbfs" not in display._feed.read_text()


def test_live_preview_over_stdio_and_clean_stop(tmp_path: Path) -> None:
    async def exercise() -> None:
        async with asyncio.timeout(15), surf_client(DEFAULT_BINARY, tmp_path) as client:
            start = await tool(
                client,
                "start_wide_inspection",
                frequency_hz=433_920_000,
                duration_seconds=8,
                source="simulated",
                live=True,
            )
            path = Path(start["live_report_path"])
            assert path.is_absolute() and "Live waterfall" in path.read_text()
            run = start["run_id"]
            feed = path.with_name(f".preview-{run}.html")
            while '"index":' not in feed.read_text():
                await asyncio.sleep(0.05)
            before = feed.read_text()
            while before == feed.read_text():
                await asyncio.sleep(0.05)
            active = await tool(client, "get_monitoring_status", run_id=run)
            assert active["sample_flow_verified"] and active["status"] == "running"
            await tool(client, "stop_monitoring", run_id=run)
            assert (await tool(client, "wait_for_capture", run_id=run))["event"] == "cancelled"
            while '"finished":true' not in feed.read_text():
                await asyncio.sleep(0.05)
            report = await tool(client, "export_inspection_report", run_id=run)
            assert path.read_bytes() == Path(report["report_path"]).read_bytes()
            final = path.read_text()
            assert "Cancelled" in final and "Simulated" in final and "Replay" in final
            assert ".preview-" not in final

    asyncio.run(exercise())
