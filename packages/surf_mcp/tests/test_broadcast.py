"""Check finite public broadcast jobs without opening a radio."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from surf_mcp.broadcast import BINARY, RATE, BroadcastReceiver
from surf_mcp.broadcast_report import export_broadcast
from surf_mcp.position_reports import validate_positions
from surf_mcp.receiver_lease import ReceiverBusyError, receiver_lease
from test_receiver_readiness import executable
from test_runtime_acceptance import DEFAULT_BINARY, surf_client, tool


def test_broadcast_guards_and_shared_lease(tmp_path: Path) -> None:
    app = BroadcastReceiver(tmp_path / "stub", tmp_path / "history.db")
    assert app.start_broadcast("adsb")["status"] == "unavailable"
    executable(app.binary, "raise AssertionError")
    with receiver_lease(), pytest.raises(ReceiverBusyError):
        app.start_broadcast("adsb")
    for hz in (None, 87_499_999, 108_000_001):
        with pytest.raises(ValueError):
            app.start_broadcast("fm-rds", hz)
    with pytest.raises(ValueError):
        app.start_broadcast("adsb", 978_000_000)
    with pytest.raises(ValueError):
        app.start_broadcast("ais", 161_975_000)
    with pytest.raises(ValueError):
        app.start_broadcast("aprs", 123_000_000)
    with pytest.raises(ValueError):
        app.start_broadcast("fm-rds", 92_500_000, source="simulated")
    for duration in (0, 121, float("nan")):
        with pytest.raises(ValueError):
            app.start_broadcast("adsb", duration_seconds=duration)
    assert not app.history.exists()
    with pytest.raises(ValueError):
        export_broadcast(app.status(), tmp_path)


def adsb_track() -> dict[str, Any]:
    return dict(
        address="40621D",
        callsign=None,
        callsign_sample=None,
        first_sample=1,
        last_sample=RATE,
        frame_count=2,
        barometric_altitude_ft=38_000,
        altitude_sample=RATE,
        position=dict(latitude=52.2572, longitude=3.91937, sample=RATE, paired_sample=1),
    )


@pytest.mark.parametrize(
    "change",
    [
        {"address": "40621d"},
        {"frame_count": 1},
        {"callsign": "<b>bad", "callsign_sample": RATE},
        {"callsign": "KLM1023", "callsign_sample": 0},
        {"barometric_altitude_ft": 38001},
        {"altitude_sample": RATE + 1},
        {"raw": "payload"},
        {"position": dict(latitude=91, longitude=3.9, sample=RATE, paired_sample=1)},
        {"position": dict(latitude=52, longitude=3.9, sample=RATE, paired_sample=RATE - 2)},
        {
            "last_sample": RATE * 11,
            "position": dict(latitude=52, longitude=3.9, sample=RATE * 11, paired_sample=1),
        },
    ],
)
def test_rejects_bad_df17_evidence(change: dict[str, Any]) -> None:
    data = dict(
        valid_frames=2,
        crc_rejected_alignments=8,
        omitted_frames=0,
        tracks=[adsb_track()],
    )
    assert (
        validate_positions(data, 12 * RATE, airborne=True)["decode_outcome"] == "decoded_candidate"
    )
    data["tracks"] = [adsb_track() | change]
    with pytest.raises(ValueError):
        validate_positions(data, 12 * RATE, airborne=True)


def test_ais_fields_are_bounded() -> None:
    record = dict(
        mmsi="001234567",
        frame_count=1,
        first_sample=RATE,
        last_sample=RATE,
        position=dict(latitude=-51.5, longitude=138.2, sample=RATE),
    )
    data = dict(valid_frames=1, omitted_frames=0, tracks=[record])
    assert validate_positions(data, 2 * RATE, airborne=False)["tracks"] == [record]
    for change in ({"mmsi": "123"}, {"name": "unrequested"}, {"last_sample": RATE * 2}):
        with pytest.raises(ValueError):
            validate_positions(data | dict(tracks=[record | change]), 2 * RATE, airborne=False)
    for n in (2, 65):
        with pytest.raises(ValueError):
            validate_positions(
                data | dict(valid_frames=n, tracks=[record] * n), 2 * RATE, airborne=False
            )


@pytest.mark.parametrize(("malformed", "invalid"), [(False, 0), (False, 12), (True, 0)])
def test_empty_rf_evidence_and_failure_are_distinct(
    tmp_path: Path, malformed: bool, invalid: int
) -> None:
    app = BroadcastReceiver(tmp_path / "stub", tmp_path / "history.db")
    final = dict(
        schema="surf.broadcast.v1",
        application="adsb",
        source="hackrf-native",
        center_freq_hz=1_090_500_000,
        frequency_hz=1_090_000_000,
        duration_seconds=1,
        sample_rate_hz=RATE,
        status="completed",
        capture_id="fixture",
        processed_samples=RATE,
        clipped_components=0,
        host_utc_anchor=100,
        capture_elapsed_seconds=1,
        lna_gain_db=32,
        vga_gain_db=32,
        sample_discontinuities=0,
        final_receiver_health=dict(
            received_samples=RATE,
            dropped_samples=0,
            queue_high_water_blocks=1,
            invalid_transfers=invalid,
        ),
        result=dict(valid_frames=0, omitted_frames=0, crc_rejected_alignments=2, tracks=[]),
    )
    if malformed:
        final["result"] = {"raw": "untrusted payload"}
    listening = dict(event="listening", capture_id="fixture", sample_flow_verified=True)
    executable(app.binary, f"print({json.dumps(listening)!r})\nprint({json.dumps(final)!r})")
    started = app.start_broadcast("adsb", duration_seconds=1)
    job = asyncio.run(app.wait(started["run_id"], 5))
    assert job["sample_seconds"] == 1
    assert job["final_receiver_health"]["dropped_samples"] == 0
    if malformed:
        assert job["status"] == "failed"
        assert job["failure_stage"] == "invalid_decoder_result"
        assert job["decode_outcome"] == "unavailable"
        assert "untrusted payload" not in json.dumps(job)
        with pytest.raises(ValueError):
            export_broadcast(job, tmp_path)
    else:
        assert job["status"] == "completed"
        assert job["decode_outcome"] == "no_message"
        html = Path(export_broadcast(job, tmp_path)["report_path"]).read_text()
        assert f"Host queue drops 0 · Invalid transfers {invalid}" in html
        assert ("Partial evidence." in html) == bool(invalid)
    app.close()


@pytest.mark.skipif(not BINARY.exists(), reason="build --release -p surf-rf --example broadcast")
def test_broadcast_known_truth_stdio_and_retention(tmp_path: Path) -> None:
    async def exercise() -> None:
        reports = {}
        async with surf_client(DEFAULT_BINARY, tmp_path) as client:
            for mode in ("adsb", "fm-rds", "ais", "aprs"):
                options = {"frequency_hz": 97_300_000} if mode == "fm-rds" else {}
                job = await tool(
                    client, "start_broadcast", application=mode, source="simulated", **options
                )
                assert "stream_path" not in job
                rid = job["run_id"]
                final = await tool(client, "get_broadcast", run_id=rid, wait_seconds=15)
                assert final["status"] == "completed", final
                assert final["source"] == "simulated"
                assert final["sample_seconds"] == 2
                assert final["sample_discontinuities"] == 0
                assert final["final_receiver_health"] is None
                assert final["decode_outcome"] == "decoded_candidate"
                reports[rid] = final
                exported = await tool(client, "export_broadcast_report", run_id=rid)
                path = Path(exported["report_path"])
                assert path.is_relative_to(tmp_path)
                html = path.read_text()
                assert "Simulated" in html and rid in html
                assert "Invalid transfers" not in html
                assert "<script src" not in html
                data = final["result"]
                if mode == "adsb":
                    assert data["valid_frames"] == 3 and data["crc_rejected_alignments"] > 0
                    tracks = {row["address"]: row for row in data["tracks"]}
                    assert tracks["4840D6"]["callsign"] == "KLM1023"
                    assert tracks["40621D"]["barometric_altitude_ft"] == 38_000
                    pos = tracks["40621D"]["position"]
                    assert pos["latitude"] == pytest.approx(52.2572, abs=1e-4)
                    assert pos["longitude"] == pytest.approx(3.91937, abs=1e-4)
                    assert "KLM1023" in html and "data-fix=" in html
                elif mode == "fm-rds":
                    assert data["program_service"] == "SURF FM" and data["pi_code"] == "C0DE"
                    assert "SURF FM" in html and "C0DE" in html
                elif mode == "ais":
                    assert data["valid_frames"] == 3 and "data-fix=" in html
                    vessels = {row["mmsi"]: row for row in data["tracks"]}
                    assert vessels["112233445"]["frame_count"] == 2
                    assert vessels["112233445"]["position"]["longitude"] == pytest.approx(-81.1)
                    assert vessels["987654321"]["position"]["latitude"] == pytest.approx(-32.25)
                else:
                    assert data["beacon_frames"] == 1 and "Raw telemetry" in html
                    (packet,) = data["telemetry"]
                    assert packet["sequence"] == 42 and packet["digital"] == 177
                    assert packet["analog"] == [123, 45, 255, 0, 7]
        async with surf_client(DEFAULT_BINARY, tmp_path) as again:
            for rid, expected in reports.items():
                assert await tool(again, "get_broadcast", run_id=rid) == expected
            recent = await tool(again, "list_broadcasts", limit=1)
            assert recent["retained_matching"] == 4
            assert [row["application"] for row in recent["runs"]] == ["aprs"]
            first = await tool(again, "list_broadcasts", application="adsb", limit=1)
            assert first["runs"][0]["valid_frames"] == 3
            assert "tracks" not in first["runs"][0]
            assert not (await tool(again, "list_broadcasts", source="hackrf-native"))["runs"]

    asyncio.run(exercise())
