#!/usr/bin/env python3
"""Executable structured-stream fixture; never accesses a radio."""

import json
import os
import signal
import sys
import time

mode = os.environ.get("SURF_FIXTURE_MODE", "valid")
record = dict(
    schema_version="surf.signal_observation.v1",
    capture_id=f"fake-capture-{os.getpid()}",
    source="simulated",
    observation_id=1,
    state="active",
    end_reason=None,
    first_seen=100.0,
    last_seen=100.003,
    duration_ms=3.0,
    detected_time_ms=3.0,
    detection_count=3,
    frequency_hz=304000000,
    frequency_min_hz=304000000,
    frequency_max_hz=304000000,
    mean_bandwidth_hz=20000,
    peak_power_dbfs=-40.0,
    mean_peak_power_dbfs=-42.0,
    mean_noise_floor_dbfs=-80.0,
    detected_fraction=1.0,
    activity="brief",
    modulation_guess="UNKNOWN",
)
summary = dict(
    type="capture_summary",
    capture_id=record["capture_id"],
    status="completed",
    elapsed_seconds=0.1,
    processed_frames=3,
    processed_samples=6144,
    emitted_observations=2,
    sample_discontinuities=0,
    omitted_regions=0,
    track_capacity_evictions=0,
    confirmed_tracks=1,
    suppressed_tracks=0,
    suppressed_detections=0,
    unwritten_final_observations=0,
    output_incomplete=False,
    drop_accounting="unavailable",
    receiver=dict(
        received_samples=6144, dropped_samples=0, invalid_transfers=0, queue_high_water_blocks=1
    ),
)

if mode == "oversize":
    print("x" * 32768, flush=True)
    time.sleep(10)
elif mode == "partial":
    sys.stdout.write('{"unfinished":')
elif mode == "raw":
    print(json.dumps(record | {"iq": [1, 2, 3]}))
elif mode == "no_summary":
    pass
elif mode == "quiet":
    print(json.dumps(summary | {"emitted_observations": 0}), file=sys.stderr)
else:
    if mode == "noisy_stderr":
        for _ in range(5000):
            print("private diagnostic " + "x" * 200, file=sys.stderr)
    if mode in ("cancel", "timed", "stubborn"):
        stopped = False

        def stop(*_):
            global stopped
            stopped = True

        signal.signal(signal.SIGINT, signal.SIG_IGN if mode == "stubborn" else stop)
    print(json.dumps(record), flush=True)
    if mode == "disconnect":
        sys.exit(7)
    if mode in ("cancel", "timed", "stubborn"):
        duration = (
            float(sys.argv[sys.argv.index("--duration-seconds") + 1]) if mode == "timed" else 60
        )
        deadline = time.monotonic() + duration
        while not stopped and time.monotonic() < deadline:
            time.sleep(0.01)
        if stopped:
            summary["status"] = "cancelled"
    print(json.dumps(record | {"state": "ended", "end_reason": "capture_end"}), flush=True)
    if mode == "bad_summary":
        summary["capture_id"] = "wrong-capture"
    print(json.dumps(summary), file=sys.stderr, flush=True)
