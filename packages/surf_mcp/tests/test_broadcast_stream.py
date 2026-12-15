"""Broadcast stream contracts. Hardware-shaped inputs below use local test scripts only."""

import asyncio
import json
import threading
import time
from pathlib import Path

import jsonschema
import pytest
from surf_mcp.broadcast import BINARY, RATE, BroadcastReceiver
from surf_mcp.broadcast_stream import STREAM_SCHEMA, BroadcastStream
from surf_mcp.position_reports import validate_positions
from surf_mcp.receiver_lease import ReceiverBusyError, receiver_lease
from test_broadcast import adsb_track
from test_receiver_readiness import executable
from test_runtime_acceptance import DEFAULT_BINARY, REPO_ROOT, poll_report, surf_client, tool

LISTENING = dict(event="listening", capture_id="probe-test", sample_flow_verified=True)
VELOCITY = dict(sample=3_000, ground_speed_kt=225.1, track_deg=0, heading_deg=None)


def read_stream(job):
    path = Path(job["stream_path"])
    assert path.is_absolute() and path.suffix == ".ndjson"
    schema = json.loads((REPO_ROOT / "schemas/broadcast_stream.v1.schema.json").read_text())
    validator = jsonschema.Draft202012Validator(schema)
    records = []
    with path.open("rb") as stream:
        for line in stream:
            assert line.endswith(b"\n") and len(line) <= 65_537
            record = json.loads(line)
            validator.validate(record)
            assert record["schema"] == STREAM_SCHEMA
            assert record["run_id"] == job["run_id"]
            assert "stream_path" not in record
            records.append(record)
    assert records[0]["status"] == "starting"
    assert "finished_at" in records[-1]
    return records


def sample_report():
    track = adsb_track() | dict(
        velocity=VELOCITY,
        segment=0,
        frame_count=3,
        last_sample=RATE - 960,
        altitude_sample=None,
        barometric_altitude_ft=None,
        position=dict(latitude=56.1, longitude=1.3, sample=RATE - 960, paired_sample=1),
    )
    return dict(
        event="broadcast",
        schema="surf.broadcast.v1",
        application="adsb",
        source="hackrf-native",
        status="listening",
        capture_id="probe-test",
        center_freq_hz=1_090_500_000,
        frequency_hz=1_090_000_000,
        duration_seconds=600.0,
        sample_rate_hz=RATE,
        processed_samples=RATE,
        clipped_components=0,
        host_utc_anchor=100,
        capture_elapsed_seconds=1,
        sample_discontinuities=0,
        lna_gain_db=32,
        vga_gain_db=32,
        final_receiver_health=dict(
            received_samples=RATE, dropped_samples=0, invalid_transfers=0, queue_high_water_blocks=2
        ),
        result=dict(valid_frames=3, omitted_frames=0, crc_rejected_alignments=2, tracks=[track]),
    )


def fixture(tmp_path: Path, code: str) -> BroadcastReceiver:
    script = executable(
        tmp_path / "receiver",
        f"""
import sys, json, time
assert "--live" in sys.argv and "--lease-fd" in sys.argv
print({json.dumps(LISTENING)!r})
snap = {sample_report()!r}
print(json.dumps(snap), flush=True)
{code}
""",
    )
    return BroadcastReceiver(script, tmp_path / "test.sqlite3")


def test_live_requires_explicit_opt_in_and_bounded_time(tmp_path: Path) -> None:
    app = BroadcastReceiver(history=tmp_path / "unused.db")
    with pytest.raises(ValueError):
        app.start_broadcast("adsb", live="yes")
    for duration in (0, 601, float("inf"), float("nan")):
        with pytest.raises(ValueError):
            app.start_broadcast("adsb", live=True, duration_seconds=duration)
    with pytest.raises(ValueError):
        app.start_broadcast("adsb", live=True, source="simulated", duration_seconds=600)
    assert not app.history.exists()


def test_stream_write_failure_does_not_corrupt_capture_or_append_to_partial_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = dict(run_id="stream-fault", status="starting")
    stream = BroadcastStream(tmp_path, job, lambda _: None)
    header = stream.path.read_bytes()
    blocked = threading.Event()

    def disk_full(frame):
        blocked.wait(3)
        raise OSError("disk full")

    monkeypatch.setattr(stream, "_write", disk_full)
    for count in range(1, 4):
        stream.push(dict(job, status="listening", processed_samples=count))
    final = dict(job, status="completed", finished_at=time.time(), processed_samples=4)
    blocked.set()
    stream.finish(final)
    assert final["status"] == "completed" and final["processed_samples"] == 4
    assert final["live_updates_skipped"] == 3 and final["stream_error"]
    assert stream.path.read_bytes() == header
    with pytest.raises(FileExistsError):
        BroadcastStream(tmp_path, job, lambda _: None)


def test_stale_active_checkpoint_is_not_a_current_reading(tmp_path: Path) -> None:
    app = BroadcastReceiver(history=tmp_path / "history.db")
    job = dict(
        run_id="stale",
        application="adsb",
        live=True,
        started_at=time.time() - 80,
        duration_seconds=600,
        status="listening",
    )
    app._save(job)
    app._save(dict(job, progress_at=time.time() - 60))
    assert app.status()["progress_stale"]
    assert app.list_broadcasts("adsb")["runs"][0]["progress_stale"]
    app._save(dict(job, progress_at=time.time()))
    assert not app.status()["progress_stale"]


def test_true_track_and_magnetic_heading_are_distinct() -> None:
    data = sample_report()["result"]
    track = data["tracks"][0]

    def check(**change):
        track["velocity"] = VELOCITY | change
        return validate_positions(data, RATE, airborne=True, live=True)

    assert check()["tracks"][0]["velocity"]["track_deg"] == 0
    assert check(heading_deg=6, ground_speed_kt=None, track_deg=None)
    assert check(ground_speed_kt=0, track_deg=None)
    for update in (
        dict(heading_deg=9),
        dict(track_deg=360),
        dict(track_deg=float("nan")),
        dict(ground_speed_kt=0),
        dict(sample=RATE),
        dict(raw="text"),
    ):
        with pytest.raises(ValueError):
            check(**update)
    track["segment"] = 1
    with pytest.raises(ValueError):
        check()
    assert validate_positions(data, RATE, airborne=True, live=True, gaps=1)


def test_ten_minutes_bounded_backpressure_and_64_bit_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Deliberately block stream writes while a simulated producer emits more
    # than the nonstreaming output budget. The terminal result must still win.
    release = threading.Event()
    update = BroadcastStream._write

    def slow(self, job):
        if job["status"] == "listening":
            release.wait(5)
        update(self, job)

    monkeypatch.setattr(BroadcastStream, "_write", slow)
    app = fixture(
        tmp_path,
        """
for second in range(2, 601):
    samples = second * snap["sample_rate_hz"]
    snap.update(processed_samples=samples, capture_elapsed_seconds=second)
    snap["final_receiver_health"]["received_samples"] = samples
    snap["result"]["valid_frames"] += 2
    track = snap["result"]["tracks"][0]
    track.update(last_sample=samples - 960, frame_count=track["frame_count"]+2)
    track["position"].update(sample=samples - 960, paired_sample=samples - 1920)
    print(json.dumps(snap))
snap.pop("event")
snap["status"] = "completed"
print(json.dumps(snap))
""",
    )
    job = app.start_broadcast("adsb", live=True, duration_seconds=600)
    try:
        until = time.monotonic() + 4
        while time.monotonic() < until:
            if app.status().get("sample_seconds") == 600:
                break
            time.sleep(0.01)
    finally:
        release.set()
    final = asyncio.run(app.wait(job["run_id"], 5))
    assert final["status"] == "completed"
    assert final["live_updates_skipped"] > 0
    assert final["result"]["tracks"][0]["position"]["sample"] == 600 * RATE - 960
    records = read_stream(job)
    assert len(records) + final["live_updates_skipped"] == 602
    assert records[-1]["result"] == final["result"]
    assert len(json.dumps(final)) < 65_536
    # A delayed progress writer may never replace a terminal summary.
    app._save(dict(job, progress_at=time.time()))
    assert BroadcastReceiver(history=app.history).status(job["run_id"]) == final


@pytest.mark.parametrize(
    "code",
    [
        'snap.update(capture_id="other")',
        'snap["result"]["tracks"][0]["position"]["latitude"] = 0',
        'snap["result"]["tracks"][0]["velocity"]["raw"] = "do not pass this on"',
        'snap["processed_samples"] = 1',
    ],
)
def test_bad_final_never_publishes_invalid_fields(tmp_path: Path, code: str) -> None:
    app = fixture(
        tmp_path,
        f"""
snap.pop("event")
snap["status"] = "completed"
{code}
print(json.dumps(snap))
""",
    )
    job = app.start_broadcast("adsb", live=True, duration_seconds=600)
    final = asyncio.run(app.wait(job["run_id"], 5))
    assert final["status"] == "failed"
    assert "result" not in final
    assert read_stream(job)[-1]["status"] == "failed"
    assert "do not pass this on" not in Path(job["stream_path"]).read_text()
    assert b"do not pass this on" not in app.history.read_bytes()


def test_cancel_releases_receiver_and_marks_missing_final_health(tmp_path: Path) -> None:
    app = fixture(tmp_path, "time.sleep(30)")
    job = app.start_broadcast("adsb", live=True, duration_seconds=600)
    try:
        until = time.monotonic() + 5
        while not app.status().get("progress_at"):
            assert time.monotonic() < until
            time.sleep(0.02)
        assert app.status()["receiver_health"]["received_samples"] == RATE
        assert app.status()["final_receiver_health"] is None
        with pytest.raises(ReceiverBusyError), receiver_lease():
            pass
        assert app.stop_broadcast(job["run_id"])["status"] == "stopping"
    finally:
        app.close()
    with receiver_lease():
        final = app.status()
        assert final["status"] == "cancelled"
        assert final["final_receiver_health"] is None
        records = read_stream(job)
        assert records[1]["result"]["valid_frames"] == 3
        assert records[-1]["status"] == "cancelled"
        assert "result" not in records[-1]


@pytest.mark.skipif(not BINARY.exists(), reason="build --release -p surf-rf --example broadcast")
def test_live_simulation_and_restart(tmp_path: Path) -> None:
    async def exercise() -> None:
        async with surf_client(DEFAULT_BINARY, tmp_path) as client:
            tools = {t.name for t in (await client.list_tools()).tools}
            assert {"start_broadcast", "export_broadcast_report", "start_decode_probe"} <= tools
            assert tools.isdisjoint(
                {
                    "export_aircraft_map",
                    "predict_weather_passes",
                    "start_remote_investigation",
                    "read_remote_actions",
                    "get_remote_validation",
                    "open_saved_investigation",
                }
            )
            runtime = await tool(client, "get_runtime_info")
            assert STREAM_SCHEMA in runtime["supported_metadata_schemas"]
            started = await tool(
                client, "start_broadcast", source="simulated", application="adsb", live=True
            )
            path = Path(started["stream_path"])
            assert path.is_absolute() and path.is_file() and path.is_relative_to(tmp_path)
            rid = started["run_id"]
            update = await poll_report(client, "get_broadcast", rid, lambda j: "progress_at" in j)
            assert update["status"] == "listening"
            assert update["result"]["valid_frames"] > 0
            final = await tool(client, "get_broadcast", run_id=rid, wait_seconds=10)
            assert final["status"] == "completed" and final["source"] == "simulated"
            assert final["final_receiver_health"] is None
            assert final["result"]["valid_frames"] == 24
            assert path.stat().st_mode & 0o077 == 0
            assert not list(path.parent.glob("*.html"))
            assert len(final["result"]["tracks"]) == 2
            rows = read_stream(started)
            assert len(rows) == 10
            assert all(row["status"] == "listening" for row in rows[1:-1])
            assert rows[-1]["status"] == "completed"
            assert rows[-1]["result"] == final["result"]
            assert "stream_error" not in final
            assert final["live_updates_skipped"] == 0
            assert "SURF101" in path.read_text()
        async with surf_client(DEFAULT_BINARY, tmp_path) as fresh:
            assert await tool(fresh, "get_broadcast", run_id=rid) == final
            exported = await tool(fresh, "export_broadcast_report", run_id=rid)
            assert Path(exported["report_path"]).is_file()
            assert read_stream(started) == rows

    asyncio.run(exercise())


def snapshots():
    first = sample_report()
    job = {
        k: first[k]
        for k in (
            "application",
            "capture_id",
            "source",
            "duration_seconds",
            "frequency_hz",
            "center_freq_hz",
        )
    }
    job.update(sample_flow_verified=True, live=True)
    app = BroadcastReceiver()
    second = sample_report()
    second.update(
        processed_samples=2 * RATE, sample_end_exclusive=2 * RATE, capture_elapsed_seconds=2
    )
    second["final_receiver_health"]["received_samples"] = 2 * RATE
    return app, job, first, second


def test_adsb_snapshot_requires_new_evidence_for_field_updates() -> None:
    app, job, first, second = snapshots()
    job.update(app._progress(first, job))
    assert job["sample_end_exclusive"] == RATE  # Older, gap-free binary.
    track = second["result"]["tracks"][0]
    track.update(callsign="SURF101", callsign_sample=RATE - 960)
    with pytest.raises(ValueError, match="without new"):
        app._progress(second, job)
    track.update(last_sample=RATE * 2 - 960, frame_count=4)
    second["result"]["valid_frames"] = 4
    with pytest.raises(ValueError, match="Rewritten"):
        app._progress(second, job)
    track["callsign_sample"] = track["last_sample"]
    assert app._progress(second, job)["result"]["tracks"][0]["callsign"] == "SURF101"
    # A TC19 frame with missing speed codes may clear the previous velocity.
    track.update(velocity=None, callsign=None, callsign_sample=None)
    assert app._progress(second, job)["result"]["tracks"][0]["velocity"] is None
    track["last_sample"] = RATE - 959
    with pytest.raises(ValueError, match="Inconsistent"):
        app._progress(second, job)


def test_gap_requires_absolute_clock_and_allows_velocity_reset() -> None:
    app, job, first, second = snapshots()
    job.update(app._progress(first, job))
    second["result"]["tracks"][0]["velocity"] = None
    with pytest.raises(ValueError, match="without new"):
        app._progress(second, job)
    second.update(sample_discontinuities=1)
    second.pop("sample_end_exclusive")
    with pytest.raises(ValueError, match="sample_end_exclusive"):
        app._progress(second, job)
    second["final_receiver_health"].update(received_samples=2 * RATE + 8192, dropped_samples=4096)
    second["sample_end_exclusive"] = 2 * RATE + 4096
    job.update(app._progress(second, job))
    assert job["sample_end_exclusive"] == 2 * RATE + 4096
    assert job["sample_seconds"] == 2
    second.update(processed_samples=2 * RATE + 4096, sample_end_exclusive=2 * RATE + 4097)
    with pytest.raises(ValueError, match="Regressing broadcast capture"):
        app._progress(second, job)


@pytest.mark.parametrize(
    "counter",
    ["received_samples", "dropped_samples", "invalid_transfers", "queue_high_water_blocks"],
)
def test_cumulative_receiver_counters_never_decrease(counter: str) -> None:
    app, job, first, second = snapshots()
    first["final_receiver_health"][counter] = second["final_receiver_health"][counter] + 1
    job.update(app._progress(first, job))
    with pytest.raises(ValueError, match="Regressing broadcast receiver counters"):
        app._progress(second, job)
