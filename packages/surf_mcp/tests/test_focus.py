"""Prospective decisions, health gates, and retained MCP evidence."""

import asyncio
import json
from copy import deepcopy
from pathlib import Path

import pytest
from surf_mcp.decode_probe import DecodeProbe
from surf_mcp.decode_result import summarize
from surf_mcp.focus import conclude, evaluate_pass, next_pass, select_target
from surf_mcp.receiver_lease import receiver_lease
from test_decode_probe import JOB, TARGET, report
from test_investigator import make_controller
from test_runtime_acceptance import DEFAULT_BINARY, surf_client, tool


def window():
    return dict(
        trigger_frequency_hz=TARGET,
        channel_bandwidth_hz=16000,
        burst_envelope=dict(
            contrast_db=10.5,
            pulse_count=2,
            active_us=320,
            span_us=960,
            pulse_p10_us=128,
            pulse_median_us=192,
            pulse_p90_us=192,
            gap_median_us=640,
            raw="never forward",
        ),
        burst_structure=dict(
            peak_offset_hz=490,
            peak_over_median_db=4.6,
            peak_change_db=7.0,
            lag_us=4096,
            correlation=0.24,
            reference_correlation=0.02,
            raw="never forward",
        ),
    )


def focus_report():
    data = report()
    data.update(
        trigger_tolerance_hz=5000,
        minimum_trigger_detections=5,
        track_capacity_evictions=0,
        confirmed_tracks=2,
        suppressed_tracks=0,
        selection=dict(
            qualifying_tracks=1,
            startup_skips=0,
            sparse_skips=0,
            repeated_channel_skips=0,
            simultaneous_skips=0,
            busy_or_full_skips=0,
        ),
    )
    data["windows"][0].update(window())
    return data


def test_focused_projection_keeps_only_supported_summaries():
    data = focus_report()
    job = dict(JOB, mode="focused")
    result = summarize(data, job, 0)
    assert result["decode_outcome"] == "no_message"
    assert result["retained_in_focus"] == 1 and result["channel_bandwidth_hz"] == 16000
    assert result["windows"][0]["burst_envelope"]["pulse_count"] == 2
    assert "never forward" not in json.dumps(result)
    data["windows"][0]["trigger_frequency_hz"] += 17_000
    assert summarize(data, job, 0)["windows"][0]["worker_error"] == "invalid_output"
    data = focus_report()
    data["windows"][0]["burst_structure"]["correlation"] = float("nan")
    assert summarize(data, job, 0)["decode_outcome"] == "worker_failed"
    data = focus_report()
    data["windows"][0]["burst_envelope"]["active_us"] = 1000
    assert summarize(data, job, 0)["decode_outcome"] == "worker_failed"
    data = focus_report()
    data["narrow_filter"] = True
    with pytest.raises(ValueError):
        summarize(data, job, 0)
    data["windows"][0]["channel_bandwidth_hz"] = 10_000
    assert summarize(data, dict(job, narrow_filter=True), 0)["channel_bandwidth_hz"] == 10_000
    data["observe_only"] = True
    options = dict(job, narrow_filter=True, observe_only=True)
    assert summarize(data, options, 0)["decode_outcome"] == "worker_failed"
    data["windows"][0]["decoder"]["outcome"] = "not_requested"
    assert summarize(data, options, 0)["decode_outcome"] == "not_requested"


def plan(period=18, target=TARGET):
    pattern = dict(frequency_hz=TARGET, period_s=period, supporting_intervals=6, supporting_runs=2)
    job = dict(
        source="hackrf-native",
        decode=True,
        target_hz=target,
        memory=dict(patterns=[pattern] if period else [], target=pattern if target else None),
        steps=[],
    )
    select_target(job)
    return job


def add_pass(job, offsets, *, gap=0, weak=False):
    step = next_pass(job, 180)
    assert step
    job["steps"].append(step)
    options = step.pop("kwargs")
    step.update(
        run_id=str(len(job["steps"])),
        status="completed",
        details=dict(decode_outcome="no_message"),
        sample_seconds=120,
    )
    result = dict(
        run_id=step["run_id"],
        status="completed",
        started_at=100,
        host_utc_anchor=100,
        sample_flow_verified=True,
        sample_discontinuities=gap,
        final_receiver_health=dict(dropped_samples=gap * 131072, invalid_transfers=0),
        center_freq_hz=TARGET + (-500000 if options["reverse"] else 500000),
        target_observations=[
            dict(
                frequency_hz=TARGET,
                first_seen=100 + t,
                last_seen=100 + t + 0.12,
                peak_power_dbfs=-62,
                mean_bandwidth_hz=8500,
                detected_time_ms=6,
            )
            for t in offsets
        ],
        windows=[dict(window(), outcome="no_message") for _ in range(2)] if weak else [],
    )
    evaluate_pass(job, step, result)
    return step


def test_automatic_selection_prospective_test_and_conditional_filter():
    job = plan(target=None)
    assert job["target_hz"] == TARGET
    prior = deepcopy(job["memory"])
    first = add_pass(job, [10, 28.01, 64.02], weak=True)
    assert first["prediction"]["matches"] == 2
    assert first["prediction"]["direct_matches"] == 1
    assert next_pass(job, 100)["kwargs"]["reverse"]
    add_pass(job, [1, 19.01, 37.01], weak=True)
    assert not next_pass(job, 15)
    assert next_pass(job, 49)["kwargs"]["narrow_filter"]
    add_pass(job, [4, 22, 40])
    assert next_pass(job, 40) is None
    conclude(job)
    assert job["memory"] == prior
    f = job["findings"]
    assert f["matched_intervals"] == f["tested_intervals"] == 6
    assert f["cadence_status"] == "supported"
    assert f["tuning_check"] == "observed_at_both_tunings"


def test_no_period_is_fitted_to_validation_data():
    job = plan(period=None, target=None)
    first = add_pass(job, [1, 19, 37, 55])
    assert first["kind"] == "discovery" and first["prediction"]["status"] == "unpredicted"
    second = add_pass(job, [2, 25, 48, 71])
    assert second["prediction"]["period_s"] == 18
    assert second["prediction"]["status"] == "inconsistent"
    conclude(job)
    assert job["findings"]["matched_intervals"] == 0
    assert job["findings"]["tested_intervals"] == 3
    assert job["findings"]["cadence_status"] == "inconsistent"


def test_unusable_timing_recovery_and_no_target_stop():
    job = plan()
    first = add_pass(job, [1, 19, 37, 55], gap=1)
    assert len(first["bursts"]) == 4 and first["prediction"]["status"] == "unusable"
    assert not next_pass(job, 60)["kwargs"]["reverse"]
    add_pass(job, [1, 19, 37, 55], gap=1)
    assert next_pass(job, 60) is None
    conclude(job)
    assert job["findings"]["tested_intervals"] == 0
    assert job["findings"]["excluded_passes"] == 2
    job = plan(period=None, target=None)
    add_pass(job, [4])
    assert not job["target_hz"] and not next_pass(job, 100)
    conclude(job)
    assert "no repeat" in job["conclusion"]


def test_settings_checked_before_receiver_access(tmp_path):
    owner = make_controller(tmp_path)
    with receiver_lease():
        assert owner.start_signal_investigation()["status"] == "unavailable"
        for options in [
            dict(duration_seconds=11),
            dict(duration_seconds=301),
            dict(frequency_hz=0),
            dict(source="bad"),
            dict(decode=1),
            dict(lookback_hours=float("nan")),
            dict(source="simulated", frequency_hz=433959000),
        ]:
            with pytest.raises(ValueError):
                owner.start_signal_investigation(**options)


@pytest.mark.skipif(not DecodeProbe().capability().get("focused"), reason="Optional probe missing")
def test_focus_stdio_cold_start_opt_in_and_reopen(tmp_path: Path) -> None:
    async def exercise():
        async with surf_client(DEFAULT_BINARY, tmp_path) as client:
            start = await tool(
                client, "start_signal_investigation", source="simulated", decode=True
            )
            job = await tool(client, "get_investigation", run_id=start["run_id"], wait_seconds=20)
            assert job["status"] == "completed", job
            assert [s["kind"] for s in job["steps"]] == ["discovery", "focused"]
            assert job["memory"]["usable_runs"] == 0
            assert job["target_hz"] == TARGET
            assert job["findings"]["candidate_windows"] == 2
            assert job["findings"]["tuning_check"] == "simulated"
            assert Path(job["report_path"]).is_file()
            assert all(Path(step["report_path"]).is_file() for step in job["steps"])
        async with surf_client(DEFAULT_BINARY, tmp_path) as peer:
            assert await tool(peer, "get_investigation", run_id=start["run_id"]) == job
            memory = await tool(
                peer, "get_environment_memory", source="simulated", target_hz=TARGET
            )
            assert memory["target"]["runs"] == 2
            assert (await tool(peer, "get_environment_memory"))["runs"] == 0
            fresh = await tool(
                peer, "start_signal_investigation", source="simulated", frequency_hz=TARGET
            )
            observed = await tool(
                peer, "get_investigation", run_id=fresh["run_id"], wait_seconds=20
            )
            assert observed["memory"]["target"]["runs"] == 2
            assert observed["steps"][0]["details"]["decode_outcome"] == "not_requested"
            assert observed["findings"]["candidate_windows"] == 0

    asyncio.run(exercise())


def test_shortfall_keeps_window_but_disqualifies_timing_and_repeats_control():
    job = plan()
    add_pass(job, [1, 19, 37, 55])
    second = add_pass(job, [1, 19, 37])
    report = dict(
        run_id=second["run_id"],
        status="completed",
        source="hackrf-native",
        sample_flow_verified=True,
        sample_rate_hz=8000000,
        duration_seconds=60,
        final_receiver_health=dict(
            received_samples=476800000, dropped_samples=0, invalid_transfers=0
        ),
        center_freq_hz=TARGET - 500000,
        sample_discontinuities=0,
        windows=[dict(window(), outcome="no_message")],
    )
    evaluate_pass(job, second, report)
    assert second["timing_exclusion"] == "sample_time_shortfall"
    assert second["prediction"]["status"] == "unusable" and second["shortfall_s"] == 0.4
    assert len(second["windows"]) == 1
    recovery = next_pass(job, 60)
    assert recovery["kwargs"]["reverse"] and not recovery["kwargs"]["narrow_filter"]
    assert "control tuning" in recovery["reason"]
    conclude(job)
    assert job["findings"]["tested_intervals"] == 3
    assert job["findings"]["excluded_passes"] == 1


def test_structure_requires_independent_repetition_and_retains_filter_comparison():
    job = plan()
    a = add_pass(job, [3, 21, 39], weak=True)
    a["channel_bandwidth_hz"] = 16000
    conclude(job)
    assert job["findings"]["structure"]["common_lag_us"] is None
    b = add_pass(job, [1, 19, 37], weak=True)
    b["channel_bandwidth_hz"] = 16000
    c = add_pass(job, [8, 26, 44], weak=True)
    c["channel_bandwidth_hz"] = 10000
    for w in c["windows"]:
        w["burst_envelope"]["contrast_db"] = 12
    conclude(job)
    summary = job["findings"]["structure"]
    assert summary["tunings"] == 2 and summary["lag_windows"] == 6
    assert summary["common_lag_us"] == 4096
    assert summary["filter_comparison"] == dict(standard_contrast_db=10.5, narrow_contrast_db=12)


def test_narrowing_requires_weak_centered_peaks_at_both_tunings():
    job = plan()
    add_pass(job, [2, 20, 38], weak=True)
    other = add_pass(job, [1, 19, 37], weak=True)
    other["windows"][1]["burst_structure"]["peak_offset_hz"] = 3000
    assert next_pass(job, 60) is None
    other["prediction"]["status"] = "inconsistent"
    assert not next_pass(job, 60)["kwargs"]["narrow_filter"]


def test_lag_test_is_fixed_by_history_and_scored_apart_from_strongest_peak():
    job = plan()
    job["memory"]["target"]["focused_history"] = dict(
        lag_hypothesis=dict(lag_us=45184, supporting_runs=2, supporting_windows=4),
        spectral_windows=8,
    )
    select_target(job)
    for _ in range(2):
        assert next_pass(job, 60)["kwargs"]["check_lag_us"] == 45184
        step = add_pass(job, [1, 19, 37], weak=True)
        for i, w in enumerate(step["windows"]):
            w["burst_structure"]["lag_test"] = dict(
                lag_us=45184, correlation=0.19 if i else 0.09, reference_correlation=0.04
            )
    conclude(job)
    data = job["findings"]["structure"]
    assert data["common_lag_us"] == 4096
    assert data["lag_test"]["lag_us"] == 45184
    assert data["lag_test"]["matches"] == 2
    assert data["lag_test"]["tested"] == 4


def test_validated_lag_search_cannot_change_prediction_or_exceed_full_search():
    data = focus_report()
    job = dict(JOB, mode="focused", check_lag_us=45184)
    structure = data["windows"][0]["burst_structure"]
    structure["lag_test"] = dict(lag_us=45184, correlation=0.18, reference_correlation=0.01)
    assert summarize(data, job, 0)["decode_outcome"] == "no_message"
    structure["lag_test"]["correlation"] = 0.9
    assert summarize(data, job, 0)["decode_outcome"] == "worker_failed"
    structure["lag_test"].update(lag_us=49152, correlation=0.12)
    assert summarize(data, job, 0)["decode_outcome"] == "worker_failed"
