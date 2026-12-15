"""The same snapshot stream serves the three non-DF17 broadcast decoders."""

import asyncio
from pathlib import Path

import pytest
from surf_mcp import aprs, fm_rds, position_reports
from surf_mcp.broadcast import BINARY, RATE
from test_aprs import RESULT
from test_broadcast_stream import read_stream
from test_fm_rds import REPORT
from test_runtime_acceptance import DEFAULT_BINARY, surf_client, tool


@pytest.mark.skipif(not BINARY.exists(), reason="build --release -p surf-rf --example broadcast")
def test_periodic_snapshots_and_final_results_over_stdio(tmp_path: Path) -> None:
    async def exercise() -> None:
        async with surf_client(DEFAULT_BINARY, tmp_path) as client:
            for mode in ("aprs", "ais", "fm-rds"):
                options = {"frequency_hz": 97_300_000} if mode == "fm-rds" else {}
                job = await tool(
                    client,
                    "start_broadcast",
                    application=mode,
                    source="simulated",
                    live=True,
                    **options,
                )
                path = Path(job["stream_path"])
                assert path.is_file() and path.is_relative_to(tmp_path)
                final = await tool(client, "get_broadcast", run_id=job["run_id"], wait_seconds=15)
                assert final["status"] == "completed", final
                assert "stream_error" not in final and final["live_updates_skipped"] == 0
                start, *progress, end = read_stream(job)
                assert start["application"] == mode and start["status"] == "starting"
                assert end["status"] == "completed" and end["result"] == final["result"]
                assert len(progress) == 8
                assert all(
                    p["source"] == "simulated" and p["status"] == "listening" for p in progress
                )
                results = [p["result"] for p in progress]
                if mode == "aprs":
                    assert results[0]["valid_frames"] == 0
                    assert results[-1]["telemetry"][0]["sequence"] == 42
                elif mode == "ais":
                    assert results[0]["valid_frames"] == 2
                    assert results[-1]["valid_frames"] == 3
                else:
                    assert results[0]["program_service"] is None
                    assert results[-1]["program_service"] == "SURF FM"

    asyncio.run(exercise())


def test_rds_long_run_segment_reset_and_programme_change() -> None:
    n = 6700
    report = dict(
        REPORT,
        valid_groups=n,
        pi_repeats=n,
        last_group_end_sample=n * 700_000,
    )
    assert fm_rds.validate_result(report, 600 * RATE)["valid_groups"] == n
    with pytest.raises(ValueError):
        fm_rds.validate_result(report, 500 * RATE)
    boundary = 2 * RATE
    changed = dict(
        REPORT,
        pi_code="A123",
        first_group_end_sample=boundary + 700_000,
        last_group_end_sample=boundary + REPORT["last_group_end_sample"],
    )
    fm_rds.check_update(REPORT, changed, boundary, gap=False)
    with pytest.raises(ValueError):
        fm_rds.check_update(REPORT, changed, boundary, gap=True)
    fm_rds.check_update(
        REPORT, dict(changed, segment_start_sample=boundary + 1), boundary, gap=True
    )
    with pytest.raises(ValueError):
        fm_rds.check_update(REPORT, dict(REPORT, program_service="OTHER"), boundary, gap=False)


def test_aprs_snapshot_cannot_rewrite_previous_frames() -> None:
    next_frame = dict(RESULT, valid_frames=3, beacon_frames=2, last_sample=2 * RATE)
    aprs.check_update(RESULT, next_frame, RATE)
    changed = dict(RESULT["telemetry"][0], sequence=1)
    with pytest.raises(ValueError):
        aprs.check_update(RESULT, dict(next_frame, telemetry=[changed]), RATE)
    with pytest.raises(ValueError):
        aprs.check_update(RESULT, dict(next_frame, last_sample=RATE - 1), RATE)


def test_ais_reports_can_retain_positions_but_cannot_rewrite_them() -> None:
    track = dict(
        mmsi="001234567",
        frame_count=1,
        first_sample=1,
        last_sample=1,
        position=dict(latitude=0, longitude=1, sample=1),
    )
    before = dict(valid_frames=1, omitted_frames=0, tracks=[track])
    latest = dict(track, frame_count=2, last_sample=RATE)
    after = dict(before, valid_frames=2, tracks=[latest])
    position_reports.check_update(
        before, after, RATE, RATE, airborne=False, previous_segment=0, gap=False
    )
    latest["position"] = dict(track["position"], longitude=20)
    with pytest.raises(ValueError):
        position_reports.check_update(
            before, after, RATE, RATE, airborne=False, previous_segment=0, gap=False
        )
