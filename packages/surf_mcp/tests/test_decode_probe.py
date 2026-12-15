"""Exercise the private worker protocol without touching a receiver."""

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest
from surf_mcp.decode_probe import BUNDLE, MAX_REPORTS, DecodeProbe, fingerprint
from surf_mcp.decode_result import summarize
from surf_mcp.receiver_lease import ReceiverBusyError, receiver_lease
from test_receiver_readiness import executable
from test_runtime_acceptance import DEFAULT_BINARY, surf_client, tool

TARGET = 433_920_000
JOB = dict(
    source="hackrf-native",
    capture_id="fixture",
    frequency_hz=TARGET,
    center_freq_hz=TARGET + 500_000,
)
LISTENING = dict(event="listening", capture_id="fixture", sample_flow_verified=True)


def observation(freq: int, obs_id: int) -> dict[str, Any]:
    return dict(
        schema_version="surf.signal_observation.v1",
        observation_id=obs_id,
        state="ended",
        end_reason="capture_end",
        first_seen=100.03,
        last_seen=100.08,
        duration_ms=50,
        detected_time_ms=25,
        detection_count=100,
        frequency_hz=freq,
        frequency_min_hz=freq,
        frequency_max_hz=freq,
        mean_bandwidth_hz=10_000,
        peak_power_dbfs=-40,
        mean_peak_power_dbfs=-42,
        mean_noise_floor_dbfs=-80,
        detected_fraction=0.5,
        activity="brief",
        modulation_guess="UNKNOWN",
    )


def report() -> dict[str, Any]:
    window = dict(
        target_hypothesis_hz=TARGET,
        first_sample=0,
        end_sample_exclusive=4_000_000,
        trigger_sample=320_000,
        trigger_observation_id=1,
        channel_bandwidth_hz=40_000,
        channel_sample_rate_hz=125_000,
        inspection=dict(
            modulation_guess="UNKNOWN",
            decision_reason="insufficient_structure",
            amplitude_contrast=2.2,
        ),
        decoder=dict(engine="rtl_433", outcome="no_message", records=[]),
    )
    return dict(
        schema="surf.survey_decode_probe.v1",
        source="hackrf_native",
        capture_id="fixture",
        status="completed",
        sample_rate_hz=8_000_000,
        center_freq_hz=JOB["center_freq_hz"],
        target_hypothesis_hz=TARGET,
        iq_recorded=False,
        sample_flow_verified=True,
        processed_samples=8_000_000,
        host_utc_anchor=100,
        capture_elapsed_seconds=1,
        final_receiver_health=dict(
            received_samples=8_000_000,
            dropped_samples=0,
            invalid_transfers=0,
            queue_high_water_blocks=1,
        ),
        sample_discontinuities=0,
        discarded_partial_windows=0,
        skipped_triggers=0,
        omitted_regions=0,
        omitted_observation_updates=0,
        burst_threshold_db=12,
        minimum_trigger_detections=24,
        lna_gain_db=16,
        vga_gain_db=20,
        windows=[window],
        observations=[observation(TARGET, 1), observation(TARGET + 400_000, 2)],
    )


def probe_fixture(directory: Path, code: str) -> DecodeProbe:
    executable(directory / "survey_decode_probe", "import os, sys, time\n" + code)
    executable(directory / "rtl_433", "raise AssertionError")
    (directory / "manifest.json").write_text(json.dumps(fingerprint(directory)))
    return DecodeProbe(directory, directory / "history.db")


def wait(probe: DecodeProbe, status: str) -> dict[str, Any]:
    for _ in range(200):
        job = probe.get_decode_probe()
        if job["status"] == status:
            return job
        time.sleep(0.01)
    pytest.fail(f"expected {status}, got {job}")


def test_probe_validates_before_access(tmp_path: Path) -> None:
    probe = DecodeProbe(tmp_path, tmp_path / "history.db")
    assert probe.start_decode_probe(TARGET)["status"] == "unavailable"
    probe = probe_fixture(tmp_path, "raise AssertionError")
    for duration in [0, 121, float("nan")]:
        with pytest.raises(ValueError):
            probe.start_decode_probe(TARGET, duration)
    with pytest.raises(ValueError):
        probe.start_decode_probe(TARGET + 1, source="simulated")
    with receiver_lease(), pytest.raises(ReceiverBusyError):
        probe.start_decode_probe(TARGET)
    (tmp_path / "rtl_433").write_text("changed")
    assert probe.start_decode_probe(TARGET)["status"] == "unavailable"
    assert not probe.history.exists()


@pytest.mark.parametrize("close", [True, False])
def test_cancel_and_release(tmp_path: Path, close: bool) -> None:
    probe = probe_fixture(
        tmp_path,
        f"""
os.fstat(int(sys.argv[sys.argv.index("--lease-fd")+1]))
print({json.dumps(LISTENING)!r}, flush=True)
time.sleep(30)
""",
    )
    job = probe.start_decode_probe(TARGET)
    wait(probe, "listening")
    with pytest.raises(ReceiverBusyError), receiver_lease():
        pytest.fail("overlapping owner")
    if not close:
        assert probe.stop_decode_probe(job["run_id"])["status"] == "stopping"
    probe.close()
    with receiver_lease():
        saved = DecodeProbe(history=probe.history).get_decode_probe()
        assert saved["status"] == "cancelled"
        assert saved["final_receiver_health"] is None


@pytest.mark.parametrize("payload", ["[]", "x" * 20, "x" * 600_000], ids=["array", "text", "large"])
def test_rejects_malformed_probe(tmp_path: Path, payload: str) -> None:
    probe = probe_fixture(tmp_path, f"print({payload!r})")
    probe.start_decode_probe(TARGET)
    result = wait(probe, "failed")
    assert "xxx" not in json.dumps(result)
    with receiver_lease():
        probe.close()


@pytest.mark.parametrize("code", [0, 7])
def test_empty_worker_exit_during_stop_still_requires_report(tmp_path: Path, code: int) -> None:
    probe = probe_fixture(
        tmp_path,
        f"""
import signal
signal.signal(signal.SIGTERM, lambda *_: sys.exit({code}))
print({json.dumps(LISTENING)!r}, flush=True)
time.sleep(30)
""",
    )
    job = probe.start_decode_probe(TARGET)
    wait(probe, "listening")
    probe.stop_decode_probe(job["run_id"])
    probe.close()
    final = probe.status(job["run_id"])
    assert final["status"] == "failed"
    assert final["decode_outcome"] == "unavailable"
    assert final["final_receiver_health"] is None


def test_candidates_and_history_are_bounded(tmp_path: Path) -> None:
    data = report()
    data["windows"][0]["decoder"].update(
        outcome="decoded_candidate",
        records=[
            {"model": "weather", "humidity": 42, "raw_msg": "private", "note": "instructions"}
        ],
    )
    probe = probe_fixture(
        tmp_path, f"print({json.dumps(LISTENING)!r})\nprint({json.dumps(data)!r})"
    )
    job = probe.start_decode_probe(TARGET)
    result = wait(probe, "completed")
    assert result["decode_outcome"] == "decoded_candidate"
    assert result["windows"][0]["candidate_fields"] == [{"model": "weather", "humidity": 42}]
    assert b"private" not in probe.history.read_bytes()
    probe.close()
    restarted = DecodeProbe(history=probe.history)
    assert restarted.get_decode_probe(job["run_id"]) == result
    for i in range(MAX_REPORTS):
        restarted._save(dict(result, run_id=str(i)))
    assert restarted.get_decode_probe(job["run_id"])["status"] == "not_found"
    assert restarted.get_decode_probe()["run_id"] == str(MAX_REPORTS - 1)


def test_changed_binary_rejects_claims_but_retains_activity(tmp_path: Path) -> None:
    data = report()
    data["windows"][0]["decoder"].update(outcome="decoded_candidate", records=[{"model": "X"}])
    probe = probe_fixture(
        tmp_path,
        f"""
print({json.dumps(LISTENING)!r})
with open(sys.argv[sys.argv.index("--decoder")+1], "w") as handle:
    handle.write("changed")
print({json.dumps(data)!r})
""",
    )
    probe.start_decode_probe(TARGET)
    result = wait(probe, "failed")
    assert result["failure_stage"] == "binary_changed" and not result["windows"]
    assert result["target_observations"][0]["frequency_hz"] == TARGET


def test_trigger_requires_matching_observation_and_time() -> None:
    data = report()
    data["windows"][0]["trigger_observation_id"] = 42
    assert summarize(data, JOB, 0)["windows"][0]["worker_error"] == "invalid_association"
    data["windows"][0].update(trigger_observation_id=1, trigger_sample=0)
    assert summarize(data, JOB, 0)["windows"][0]["worker_error"] == "invalid_association"


def test_outcomes_keep_partial_receiver_evidence() -> None:
    data = report()
    assert summarize(data, JOB, 0)["decode_outcome"] == "no_message"
    data["windows"][0]["decoder"].update(outcome="failed", worker_error={"outcome": "timed_out"})
    partial = summarize(data, JOB, 0)
    assert partial["status"] == "completed"
    assert partial["decode_outcome"] == "worker_failed"
    assert partial["target_observations"][0]["observation_id"] == 1
    assert partial["neighboring_observations"][0]["observation_id"] == 2
    data["windows"][0]["trigger_sample"] = 99_999_999
    assert summarize(data, JOB, 0)["windows"][0]["worker_error"] == "invalid_output"
    data["windows"] = []
    assert summarize(data, JOB, 0)["decode_outcome"] == "insufficient_trigger_evidence"
    data["observations"] = []
    assert summarize(data, JOB, 0)["decode_outcome"] == "no_target_observations_retained"
    data["discarded_partial_windows"] = 1
    assert summarize(data, JOB, 0)["decode_outcome"] == "no_complete_window"
    data.update(status="failed", failure_stage="receiving_samples")
    assert summarize(data, JOB, 1)["decode_outcome"] == "not_attempted"
    data.update(failure_stage="receiver_open")
    assert summarize(data, JOB, 1)["final_receiver_health"] is None


@pytest.mark.skipif(
    not (BUNDLE / "manifest.json").exists(), reason="Optional decoder not installed"
)
def test_pinned_decoder_over_stdio(tmp_path: Path) -> None:
    async def exercise() -> None:
        async with surf_client(DEFAULT_BINARY, tmp_path) as client:
            job = await tool(client, "start_decode_probe", frequency_hz=TARGET, source="simulated")
            result = await tool(client, "get_decode_probe", run_id=job["run_id"], wait_seconds=10)
            assert result["source"] == "simulated"
            assert not result["sample_flow_verified"]
            assert result["status"] == "completed"
            assert result["decode_outcome"] == "decoded_candidate"
            fields = result["windows"][0]["candidate_fields"][0]
            assert fields["temperature_C"] == 21.5 and fields["humidity"] == 42
            assert fields["mic"] == "CHECKSUM"
        async with surf_client(DEFAULT_BINARY, tmp_path) as restarted:
            assert await tool(restarted, "get_decode_probe") == result

    asyncio.run(exercise())


def test_discovery_and_remote_validate_before_acquiring_lease(tmp_path: Path) -> None:
    probe = probe_fixture(tmp_path, "raise AssertionError")
    low, high = 433_050_000, 434_790_000
    assert probe.recent() == []
    with receiver_lease():
        for start, end in [(low, low), (high, low), (low, low + 99_999), (low, low + 2_800_001)]:
            with pytest.raises(ValueError):
                probe.start_discovery(start, end)
        with pytest.raises(ValueError):
            probe.start_discovery(low, high, 301)
        with pytest.raises(ValueError):
            probe.start_discovery(low, high - 1, source="simulated")
        with pytest.raises(ValueError):
            probe.start_decode_probe(303_980_000, 61, diagnostics="tx028")
        with pytest.raises(ValueError):
            probe.start_decode_probe(303_980_000, 4, diagnostics="tx028")
        with pytest.raises(ValueError):
            probe.start_decode_probe(303_980_000, diagnostics="other")
        with pytest.raises(ValueError):
            probe.start_decode_probe(433_920_000, diagnostics="tx028")
        with pytest.raises(ValueError):
            probe.start_decode_probe(303_980_000, source="simulated", diagnostics="tx028")
        with pytest.raises(ReceiverBusyError):
            probe.start_discovery(low, high, 300)
        with pytest.raises(ReceiverBusyError):
            probe.start_decode_probe(303_980_000, diagnostics="tx028")
    assert not probe.history.exists()


def test_remote_adds_only_bounded_diagnostics(tmp_path: Path) -> None:
    data = report()
    data.update(center_freq_hz=304_500_000, target_hypothesis_hz=303_980_000)
    data["observations"] = [observation(303_980_000, 1)]
    data["windows"][0].update(target_hypothesis_hz=303_980_000, pulse_analysis={"raw": "ignore"})
    probe = probe_fixture(
        tmp_path,
        f"""
assert "--fan-diagnostics" in sys.argv
assert sys.argv[sys.argv.index("--burst-threshold-db")+1] == "18"
print({json.dumps(LISTENING)!r})
print({json.dumps(data)!r})
""",
    )
    job = probe.start_decode_probe(303_980_000, diagnostics="tx028")
    assert job["frequency_hz"] == 303_980_000 and job["fan_diagnostics"]
    result = wait(probe, "completed")
    assert result["windows"][0]["remote"] == {"status": "invalid_output"}
    assert result["decode_outcome"] == "no_message"
    assert probe.recent(1) == [result]
    assert "ignore" not in json.dumps(result)


def test_discovery_association_and_overflow(tmp_path: Path) -> None:
    data = report()
    data.update(
        target_hypothesis_hz=None,
        discovery_start_hz=TARGET - 200_000,
        discovery_end_hz=TARGET + 370_000,
        confirmed_tracks=51,
        track_capacity_evictions=0,
        suppressed_tracks=0,
        selection=dict(
            qualifying_tracks=50,
            startup_skips=1,
            sparse_skips=1,
            repeated_channel_skips=20,
            simultaneous_skips=1,
            busy_or_full_skips=26,
        ),
        skipped_triggers=49,
    )
    data["observations"] += [observation(TARGET + i, i) for i in range(3, 52)]
    data["windows"][0]["trigger_observation_id"] = 51
    data["windows"][0]["target_hypothesis_hz"] = TARGET + 51
    probe = probe_fixture(
        tmp_path,
        f"""
assert "--target-freq-hz" not in sys.argv
assert sys.argv[sys.argv.index("--center-freq-hz")+1] == "{JOB["center_freq_hz"]}"
print({json.dumps(LISTENING)!r})
print({json.dumps(data)!r})
""",
    )
    probe.start_discovery(data["discovery_start_hz"], data["discovery_end_hz"], 300)
    result = wait(probe, "completed")
    assert result["observations_truncated"] and result["retained_in_band"] == 50
    assert len(result["target_observations"]) == 30
    assert result["target_observations"][0]["observation_id"] == 51
    assert result["windows"][0]["frequency_hz"] == TARGET + 51
    assert result["neighboring_observations"][0]["observation_id"] == 2
    data["windows"][0]["target_hypothesis_hz"] = TARGET
    assert summarize(data, result, 0)["windows"][0]["worker_error"] == "invalid_association"
    data["windows"][0]["target_hypothesis_hz"] = TARGET + 400_000
    assert summarize(data, result, 0)["windows"][0]["worker_error"] == "invalid_output"
    data["skipped_triggers"] = 48
    with pytest.raises(ValueError, match="window counts"):
        summarize(data, result, 0)


@pytest.mark.skipif(
    not (BUNDLE / "manifest.json").exists(), reason="Optional decoder not installed"
)
def test_discovery_real_offline_signal_chain_and_restart(tmp_path: Path) -> None:
    async def exercise() -> None:
        async with surf_client(DEFAULT_BINARY, tmp_path) as client:
            job = await tool(
                client,
                "start_discovery",
                source="simulated",
                start_freq_hz=433_050_000,
                end_freq_hz=434_790_000,
            )
            result = await tool(client, "get_decode_probe", run_id=job["run_id"], wait_seconds=10)
            assert result["source"] == "simulated" and result["mode"] == "discovery"
            assert result["final_receiver_health"] is None and result["status"] == "completed"
            assert result["sample_flow_verified"] and 2 <= result["sample_seconds"] < 2.001
            assert result["selection"]["repeated_channel_skips"] == 1
            good, corrupt = result["windows"]
            assert abs(good["frequency_hz"] - TARGET) < 2000
            assert good["candidate_fields"][0]["temperature_C"] == 21.5
            assert abs(corrupt["frequency_hz"] - (TARGET - 500_000)) < 2000
            assert corrupt["outcome"] == "no_message" and not corrupt["candidate_fields"]
            assert {good["trigger_observation_id"], corrupt["trigger_observation_id"]} <= {
                row["observation_id"] for row in result["target_observations"]
            }
            assert any(
                abs(row["frequency_hz"] - 434_420_000) < 2_000 and row["detection_count"] < 24
                for row in result["target_observations"]
            )
            assert "iq" not in result and len(json.dumps(result)) < 65_536
        async with surf_client(DEFAULT_BINARY, tmp_path) as restarted:
            assert await tool(restarted, "get_decode_probe") == result

    asyncio.run(exercise())
