from html import escape
from pathlib import Path

import pytest
from surf_analysis.activity import Record
from surf_mcp.focus_report import write_focus_report


def _job() -> Record:
    return dict(
        run_id="inv-focus",
        status="completed",
        target_hz=433_959_000,
        source="simulated",
        decode=True,
        started_at=10,
        conclusion="Timing supported.",
        selection_reason="Prior evidence suggests regular returns.",
        next_step="Try an independent capture.",
        memory=dict(
            target=dict(
                status="observed",
                healthy_seconds=110.2,
                bursts=5,
                period_s=18,
                supporting_intervals=4,
                interval_count=4,
                supporting_runs=1,
                comparison=dict(status="insufficient_coverage"),
                evidence=[dict(run_id="past", started_at=1, seconds=110.2, bursts=5, limited=True)],
            ),
        ),
        findings=dict(
            burst_count=3,
            period_s=18.001,
            window_count=1,
            candidate_windows=0,
            median_frequency_hz=433_959_050,
            median_span_ms=130,
            median_detected_ms=7,
            tuning_check="insufficient",
        ),
        steps=[
            dict(
                kind="focused",
                run_id="check",
                reason="Test the prior interval.",
                status="completed",
                target_hz=433_959_000,
                center_freq_hz=434_459_000,
                sample_seconds=60,
                started_at=10,
                timing_usable=True,
                prediction=dict(
                    period_s=18,
                    status="supported",
                    matches=2,
                    tested=2,
                    direct_matches=2,
                    tolerance_s=0.3,
                ),
                bursts=[
                    dict(
                        offset_s=t, frequency_hz=f, peak_power_dbfs=-57, detected_ms=7, span_ms=130
                    )
                    for t, f in [(12, 433_959_050), (29.995, 433_958_200), (48.002, 433_959_250)]
                ],
                windows=[
                    dict(
                        start_offset_seconds=11.97,
                        trigger_frequency_hz=433_958_870,
                        frequency_hz=433_959_000,
                        outcome="no_message",
                        modulation_guess="UNKNOWN",
                        burst_envelope=dict(
                            contrast_db=11.5,
                            pulse_count=5,
                            pulse_median_us=256,
                            gap_median_us=384,
                        ),
                    )
                ],
            )
        ],
    )


def test_cadence_chart_scales_onsets_and_predictions_from_their_own_capture(tmp_path: Path) -> None:
    job = _job()
    output = write_focus_report(tmp_path, job)
    assert output == write_focus_report(tmp_path, job)
    assert output.parent == tmp_path / "investigation-reports"
    html = output.read_text()
    assert html.count("<circle") == 3 and html.count("stroke-dasharray") == 2
    for expected in (
        "Offline simulation",
        "Timing supported",
        "433.959050 MHz",
        "110.200 s healthy",
        "past",
        "4 of 4 gaps",
        "insufficient coverage",
        "18.001 s",
        "17.995 s",
        "18.007 s",
        'cx="266.00" cy="85.60"',
        'd="M545.00 33v110"',
        "no message",
        "433.958870",
        "11.5",
        "256",
        "384",
        "Try an independent capture",
    ):
        assert expected in html
    assert "HackRF" not in html


def test_unusable_round_retains_onsets_without_testing_spacing(tmp_path: Path) -> None:
    job = _job()
    job.update(source="hackrf-native", status="cancelled", findings={}, memory=None, decode=False)
    job["steps"][0].update(
        status="cancelled",
        limited=True,
        timing_usable=False,
        health={"dropped_samples": 45},
        windows=[{"outcome": "not_requested"}],
    )
    html = write_focus_report(tmp_path, job).read_text()
    assert "Recorded HackRF" in html and "Partial investigation" in html
    assert "Host queue drops 45" in html and "Timing excluded" in html
    assert (
        "Decoding was disabled" in html and "not requested" in html and "Limited evidence" in html
    )
    assert html.count("<circle") == 3 and "stroke-dasharray" not in html
    assert "17.995 s" not in html and "Prior interval" not in html
    job.update(status="failed", target_hz=None, steps=[], error="Receiver failed")
    html = write_focus_report(tmp_path, job).read_text()
    assert "Receiver failed" in html and "Target unresolved" in html
    assert "<svg" not in html and "No detections" not in html


def test_neighboring_groups_are_prior_evidence_only(tmp_path: Path) -> None:
    job = _job()
    job["findings"]["median_bandwidth_hz"] = 11_300
    group = dict(period_s=50, runs=3, bursts=7, healthy_seconds=395)
    job["memory"]["patterns"] = [
        dict(group, frequency_hz=433_958_911),
        dict(group, frequency_hz=433_976_410),
    ]
    job["memory"]["target"]["comparison"] = dict(
        status="inconclusive",
        reason="unequal_listening_time",
        baseline_run_id="earlier",
        baseline_seconds=100.05,
        baseline_bursts=6,
        latest_seconds=7,
        latest_bursts=0,
    )
    html = write_focus_report(tmp_path, job).read_text()
    assert "11.30 kHz" in html and "433.958911" not in html
    assert "unequal listening time" in html and "6 in 100.05 s → 0 in 7.00 s" in html
    assert "433.976410" in html.split("Other frequency groups in memory")[1]
    assert "50.000 s" not in html.split("Environmental memory")[0]


def test_structure_diagnostics_are_scoped_to_each_window(tmp_path: Path) -> None:
    job = _job()
    step = job["steps"][0]
    step["channel_bandwidth_hz"] = 16_000
    step["windows"][0]["burst_structure"] = dict(
        peak_offset_hz=-160,
        peak_over_median_db=8.04,
        peak_change_db=-1.5,
        lag_us=15040,
        correlation=0.343,
        reference_correlation=0.781,
    )
    html = write_focus_report(tmp_path, job).read_text()
    assert "16 kHz channel" in html and "reference interval can also contain activity" in html
    assert "-160 Hz" in html and "8.0 dB" in html and "-1.5 dB" in html
    assert "15.040 ms" in html and "0.343" in html and "0.781" in html
    assert "±6 kHz" in html
    step["windows"][0]["burst_structure"]["correlation"] = 0
    step["channel_bandwidth_hz"] = 10_000
    html = write_focus_report(tmp_path, job).read_text()
    assert "±3 kHz" in html and "15.040 ms" not in html


def test_spectral_summary_distinguishes_lag_from_protocol_and_filter_change(tmp_path: Path) -> None:
    job = _job()
    structure = dict(
        windows=5,
        tunings=2,
        median_peak_hz=433_958_390,
        peak_span_hz=244,
        median_peak_change_db=14.37,
        common_lag_us=45184,
        lag_windows=3,
        filter_comparison=dict(standard_contrast_db=9.52, narrow_contrast_db=10.88),
    )
    job["findings"]["structure"] = structure
    html = write_focus_report(tmp_path, job).read_text()
    assert "5 windows · 2 receiver tunings" in html
    assert "433.958390 MHz" in html and "244 Hz" in html and "+14.4 dB" in html
    assert "9.5 dB at 16 kHz" in html and "10.9 dB at 10 kHz" in html
    assert "3 of 5 windows" in html and "45.184 ms" in html and "cannot identify a protocol" in html
    structure.update(common_lag_us=None, filter_comparison=None)
    html = write_focus_report(tmp_path, job).read_text()
    assert "No consistent envelope lag" in html and "45.184 ms" not in html
    assert "Median envelope contrast" not in html


def test_sample_time_shortfall_excludes_timing_despite_clean_host_counters(tmp_path: Path) -> None:
    job = _job()
    step = job["steps"][0]
    step.update(
        timing_usable=False,
        timing_exclusion="sample_time_shortfall",
        shortfall_s=0.462336,
        health={"dropped_samples": 0},
    )
    html = write_focus_report(tmp_path, job).read_text()
    assert "Timing excluded" in html and "0.462 s short" in html
    assert "host queue reported no drops" in html and "stroke-dasharray" not in html
    step["health"] = {}
    assert "reported no drops" not in write_focus_report(tmp_path, job).read_text()


def test_untrusted_fields_and_relative_capture_links(tmp_path: Path) -> None:
    folder = tmp_path / "discovery-reports"
    folder.mkdir()
    local = folder / "safe #1.html"
    local.touch()
    job = _job()
    payload = '<img src="x" onerror="bad()">'
    job["steps"][0].update(report_path=str(local), details={"window_1_model": payload})
    job["steps"].append(dict(kind="discovery", status="failed", report_path="javascript:bad()"))
    html = write_focus_report(tmp_path, job).read_text()
    assert 'href="../discovery-reports/safe%20%231.html"' in html
    assert str(tmp_path) not in html and "javascript:" not in html
    assert payload not in html and escape(payload) in html and "Unverified decoder" in html
    with pytest.raises(ValueError):
        write_focus_report(tmp_path, dict(job, run_id="../bad"))
