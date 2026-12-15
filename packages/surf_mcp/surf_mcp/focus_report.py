"""Offline snapshot of the evidence available at each focused investigation decision."""

from __future__ import annotations

from datetime import UTC, datetime
from html import escape
from math import ceil
from pathlib import Path

from surf_analysis.activity import FOCUS_HZ, Record
from surf_analysis.observations import identifier

from .investigation_report import _clock, _fields, _health, _link
from .reports import page, save_report


def _label(value: str) -> str:
    return escape(str(value).replace("_", " "))


def _period(seconds: float | None) -> str:
    return f"{seconds:.3f} s" if seconds else "Unresolved"


def _timeline(step: Record, target_hz: int | None) -> str:
    """Keep a separate time axis per tuning. Draw only within-capture gaps."""
    bursts = sorted(step.get("bursts", []), key=lambda b: b["offset_s"])
    if not bursts or not target_hz:
        return ""
    seconds = max(step.get("sample_seconds") or 0, bursts[-1]["offset_s"])
    if not seconds:
        return ""
    bound = max(1, ceil(max(abs(b["frequency_hz"] - target_hz) for b in bursts) / 1000))
    scale = 930 / seconds
    parts = [
        '<svg viewBox="0 0 1060 180" role="img" fill="#a6b8cc" '
        'font-size="13" aria-label="Burst onsets in seconds and frequency offset in kHz">'
        '<text x="12" y="20">kHz</text>'
    ]
    for n, tick in enumerate((f"+{bound}", "0", f"−{bound}")):
        y = 40 + 48 * n
        parts.append(
            f'<path d="M80 {y}h930" stroke="{"#496275" if n == 1 else "#283849"}"/>'
            f'<text x="66" y="{y + 4}" text-anchor="end">{tick}</text>'
        )
    for n in range(7):
        x = 80 + 155 * n
        parts.append(
            f'<path d="M{x} 40v96" stroke="#283849"/>'
            f'<text x="{x}" y="163" class="{"minor" if n % 2 else "major"}" '
            f'text-anchor="middle">{seconds * n / 6:.2f} s</text>'
        )
    # The prediction tests adjacent gaps. Restart its clock at each measured onset.
    usable = step.get("timing_usable")
    prior = (step.get("prediction") or {}).get("period_s")
    show_prior = usable and prior and (bursts[0]["offset_s"] + prior <= seconds)
    labels = []
    for i, burst in enumerate(bursts):
        onset, hz = burst["offset_s"], burst["frequency_hz"]
        px, py = 80 + onset * scale, 88 - 48 * (hz - target_hz) / (1000 * bound)
        if show_prior and onset + prior <= seconds:
            parts.append(
                f'<path d="M{px + prior * scale:.2f} 33v110" stroke="#ffbd73" '
                'stroke-width="2" stroke-dasharray="4 4"/>'
            )
        if i and usable:
            gap = onset - bursts[i - 1]["offset_s"]
            if gap * scale >= 94:
                parts.append(
                    f'<g class="gap"><path d="M{px - gap * scale:.2f} 26v-6h{gap * scale:.2f}v6" '
                    'fill="none" stroke="#496275"/>'
                    f'<text x="{px - gap * scale / 2:.2f}" y="14" text-anchor="middle">'
                    f"{gap:.3f} s</text></g>"
                )
        labels.append(
            f'<circle cx="{px:.2f}" cy="{py:.2f}" r="6" fill="#68efce" stroke="#101a29">'
            f"<title>+{onset:.3f} s · {hz / 1e6:.6f} MHz · {burst['peak_power_dbfs']:.1f} dBFS"
            f" · {burst['detected_ms']:.2f} ms detected over {burst['span_ms']:.2f} ms</title>"
            "</circle>"
        )
    key = (
        f'<span class="caution">┆ One prior interval ({prior:.3f} s) after each onset</span>'
        if show_prior
        else ""
    )
    return f"""<figure><div class="legend"><span class="ok">● Observed onset</span>{key}
<span>Offset from {target_hz / 1e6:.6f} MHz · time from capture start</span></div>
{"".join(parts + labels)}</svg></figure>"""


def _prediction(step: Record) -> str:
    if step.get("timing_usable") is False:
        reason = ""
        if step.get("timing_exclusion") == "sample_time_shortfall":
            reason = f" Received sample time fell {step['shortfall_s']:.3f} s short of the request."
            if (step.get("health") or {}).get("dropped_samples") == 0:
                reason += " The host queue reported no drops."
        return f'<p class="caution">Timing excluded from the cadence test.{reason}</p>'
    prediction = step.get("prediction") or {}
    period = prediction.get("period_s")
    if not period:
        return ""
    basis = "earlier pass" if prediction.get("basis") == "earlier_pass" else "memory"
    result = _label(prediction["status"])
    tested = prediction.get("tested", 0)
    detail = "No gaps to test"
    if tested:
        detail = (
            f"{prediction['matches']}/{tested} gaps within ±{prediction['tolerance_s']:.3f} s of "
            f"1–4 intervals · {prediction['direct_matches']} at one interval"
        )
        if prediction.get("max_error_s") is not None:
            detail += f" · Max error {prediction['max_error_s']:.3f} s"
    return f"<p><b>Interval from {basis} · {_period(period)} · {result}</b> · {detail}</p>"


def _windows(step: Record) -> str:
    rows = []
    discovery = step["kind"] == "discovery"
    headings = ["Window start", "rtl_433", "Channel MHz", "Provisional"]
    if not discovery:
        headings.extend(
            ["Trigger MHz", "Contrast dB", "Pulses", "Median pulse µs", "Median gap µs"]
        )
    for window in step.get("windows", []):
        when = window.get("start_offset_seconds")
        freq = window.get("frequency_hz")
        trigger = window.get("trigger_frequency_hz")
        env = window.get("burst_envelope")
        values = [
            f"+{when:.3f} s" if when is not None else "—",
            _label(window.get("outcome", "unavailable")),
            f"{freq / 1e6:.6f}" if freq else "—",
            _label(window.get("modulation_guess") or "—"),
            f"{trigger / 1e6:.6f}" if trigger else "—",
            f"{env['contrast_db']:.1f}" if env else "—",
            f"{env['pulse_count']:d}" if env else "—",
            f"{env['pulse_median_us']:d}" if env and env.get("pulse_median_us") else "—",
            f"{env['gap_median_us']:d}" if env and env.get("gap_median_us") else "—",
        ]
        cells = "".join(f"<td>{item}</td>" for item in values[: len(headings)])
        rows.append(f"<tr>{cells}</tr>")
    if not rows:
        return ""
    note = (
        "Discovery windows may cover other frequencies in the band."
        if discovery
        else "Pulse measurements use 64 µs bins with a minimum counted width of 128 µs. "
        "Contrast compares the 99.5th percentile of power with the median."
    )
    return f"""<div class="scroll"><table><thead><tr>
{"".join(f"<th>{label}</th>" for label in headings)}</tr></thead>
<tbody>{"".join(rows)}</tbody></table></div>
<p>Each 500 ms window may include neighboring activity. {note}</p>"""


def _structure_summary(data: Record | None) -> str:
    if not data or not data["windows"]:
        return ""
    windows, tunings = data["windows"], data["tunings"]
    frequency = f"<b>{data['median_peak_hz'] / 1e6:.6f} MHz</b>"
    text = [
        f"The spectral peak was {frequency}."
        if windows == 1
        else f"Spectral peaks spanned {data['peak_span_hz']:.0f} Hz with a median of {frequency}.",
        f"{'Median power' if windows > 1 else 'Power'} change at the peak was "
        f"{data['median_peak_change_db']:+.1f} dB "
        "(first 200 ms minus final 200 ms).",
    ]
    if lag := data.get("common_lag_us"):
        text.append(
            f"{data['lag_windows']} of {windows} windows had similar envelope autocorrelation "
            f"peaks near {lag / 1000:.3f} ms. This timing alone cannot identify a protocol."
        )
    elif windows > 1:
        text.append("No consistent envelope lag dominated the full search across windows.")
    if check := data.get("lag_test"):
        text.append(
            f"The independent test near {check['lag_us'] / 1000:.3f} ms matched "
            f"{check['matches']} of {check['tested']} new windows across "
            f"{check['supporting_runs']} supporting captures. Median correlation was "
            f"{check['median_correlation']:.3f} near the trigger and "
            f"{check['median_reference']:.3f} in the reference. "
            "A repeated envelope alone cannot establish packet structure."
        )
    if filters := data.get("filter_comparison"):
        text.append(
            f"Median envelope contrast was {filters['standard_contrast_db']:.1f} dB at 16 kHz "
            f"and {filters['narrow_contrast_db']:.1f} dB at 10 kHz across separate captures."
        )
    return (
        f"<h3>Spectrum · {windows} {'window' if windows == 1 else 'windows'} · "
        f"{tunings} receiver {'tuning' if tunings == 1 else 'tunings'}</h3>"
        f"<p>{' '.join(text)}</p>"
    )


def _structure(step: Record) -> str:
    rows = []
    tested = []
    for window in step.get("windows", []):
        data = window.get("burst_structure")
        if not data:
            continue
        if check := data.get("lag_test"):
            tested.append(f"{check['correlation']:.3f} / {check['reference_correlation']:.3f}")
        lag = f"{data['lag_us'] / 1000:.3f} ms" if data["correlation"] > 0 else "—"
        rows.append(
            f"<tr><td>+{window['start_offset_seconds']:.3f} s</td>"
            f"<td>{data['peak_offset_hz']:+d} Hz</td>"
            f"<td>{data['peak_over_median_db']:.1f} dB</td>"
            f"<td>{data['peak_change_db']:+.1f} dB</td>"
            f"<td>{lag}</td>"
            f"<td>{data['correlation']:.3f}</td>"
            f"<td>{data['reference_correlation']:.3f}</td></tr>"
        )
    if not rows:
        return ""
    radius = 3 if step.get("channel_bandwidth_hz") == 10_000 else 6
    prior = ""
    if tested:
        prior = (
            f"<p>At the predicted lag ±128 µs, trigger / reference correlations in window "
            f"order were {' · '.join(tested)}. A match requires at least 0.15 and twice "
            "the reference value.</p>"
        )
    return f"""<details><summary>Spectral peaks and autocorrelation</summary>
<div class="scroll"><table><thead><tr><th>Window start</th><th>Peak offset</th>
<th>Peak above median</th><th>Change vs reference</th><th>Best lag</th>
<th>Correlation</th><th>Reference maximum</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table></div>
<p>Each row compares the first 200 ms with the final 200 ms of one window.
The reference interval can also contain activity. The Welch spectrum search covers
±{radius} kHz around the target. Change compares power in the same bin. Envelope
autocorrelation uses the strongest match over lags of 4.096–80 ms in each interval.
Noise can produce a peak or a weak match.</p>{prior}</details>"""


def _round(root: Path, number: int, step: Record, target: int | None) -> str:
    target_hz = step.get("target_hz") or target
    name = "Band discovery" if step["kind"] == "discovery" else "Focused probe"
    status = _label(step["status"].title())
    state = "ok" if step["status"] == "completed" else "caution"
    metadata = []
    if step.get("started_at") is not None:
        metadata.append(f"{_clock(step['started_at'])} UTC")
    if step.get("center_freq_hz"):
        metadata.append(f"Tuned to {step['center_freq_hz'] / 1e6:.6f} MHz")
    if step.get("channel_bandwidth_hz"):
        metadata.append(f"{step['channel_bandwidth_hz'] / 1000:g} kHz channel")
    if step.get("sample_seconds") is not None:
        metadata.append(f"{step['sample_seconds']:.3f} s sampled")
    if step.get("run_id"):
        metadata.append(f"Run {escape(step['run_id'])}")
    health = f"<p>{_health(step.get('health') or {})}</p>" if step.get("run_id") else ""
    warnings = []
    if step.get("sample_flow_verified") is False:
        warnings.append("Sample flow unverified.")
    if step.get("limited"):
        warnings.append("Limited evidence. Some onsets may be missing.")
    for key in ("failure_stage", "history_error", "report_error"):
        if step.get(key):
            warnings.append(_label(step[key]))
    if warnings:
        health += f'<p class="caution">{" ".join(warnings)}</p>'
    link = _link(root, step.get("report_path"), "Open capture")
    details = step.get("details") or {}
    if details.get("decode_outcome"):
        metadata.append(f"rtl_433 · {_label(details['decode_outcome'])}")
    candidates = {
        key: value
        for key, value in details.items()
        if key.endswith(("_model", "_temperature_C", "_humidity", "_mic"))
    }
    fields = (
        "<h3>Unverified decoder candidates</h3>"
        + _fields(candidates)
        + "<p>These fields need independent confirmation.</p>"
        if candidates
        else ""
    )
    return f"""<section class="panel">
<div class="bar"><h2>{number:02} · {name} <span class="{state}">· {status}</span></h2>{link}</div>
<p class="reason">{escape(step.get("reason", ""))}</p>{_prediction(step)}
{_timeline(step, target_hz)}{_windows(step)}{_structure(step)}{fields}
<p>{" · ".join(metadata)}</p>{health}</section>"""


def _other_groups(memory: Record, target_hz: int | None) -> str:
    rows = []
    for group in memory.get("patterns", []):
        hz = group["frequency_hz"]
        if target_hz and abs(hz - target_hz) <= FOCUS_HZ:
            continue
        seconds = group.get("healthy_seconds")
        exposure = f"{seconds:.2f} s" if seconds is not None else "—"
        rows.append(
            f"<tr><td>{hz / 1e6:.6f}</td><td>{_period(group.get('period_s'))}</td>"
            f"<td>{group['runs']}</td><td>{group['bursts']}</td><td>{exposure}</td></tr>"
        )
    if not rows:
        return ""
    return f"""<h3>Other frequency groups in memory</h3>
<div class="scroll"><table><thead><tr><th>Group center MHz</th><th>Estimated interval</th>
<th>Runs with hits</th><th>Bursts</th><th>Healthy sample time</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table></div>
<p>Groups can combine unrelated activity. Differences in exposure affect the counts.</p>"""


def _memory(memory: Record, target_hz: int | None) -> str:
    prior = memory.get("target")
    others = _other_groups(memory, target_hz)
    if not prior:
        return (
            "<section><h2>Environmental memory</h2>"
            f"<p>No prior target available.</p>{others}</section>"
        )
    evidence = []
    for item in prior.get("evidence", []):
        stamp = datetime.fromtimestamp(item["started_at"], UTC).strftime("%d %b %Y · %H:%M:%S")
        evidence.append(
            f"<tr><td>{stamp}</td><td>{item['seconds']:.3f} s</td><td>{item['bursts']}</td>"
            f"<td>{'Limited' if item['limited'] else '—'}</td>"
            f"<td>{escape(item['run_id'])}</td></tr>"
        )
    rows = ""
    if evidence:
        rows = f"""<details><summary>Recent retained sessions</summary><div class="scroll">
<table><thead><tr><th>Start · UTC</th><th>Sample time</th><th>Bursts</th>
<th>Limits</th><th>Run</th></tr></thead><tbody>{"".join(evidence)}</tbody></table>
</div></details>"""
    period = ""
    if prior.get("period_s"):
        runs = prior["supporting_runs"]
        period = (
            f"<p>Prior estimate · {_period(prior['period_s'])} · "
            f"{prior['supporting_intervals']} of {prior['interval_count']} gaps fit across "
            f"{runs} {'run' if runs == 1 else 'runs'}. "
            "Missed onsets can lengthen the observed gaps.</p>"
        )
    comparison = prior.get("comparison") or {}
    history = prior.get("focused_history") or {}
    attempts = ""
    if history:
        outcomes = " · ".join(
            f"{count} {_label(name)}" for name, count in history["outcomes"].items()
        )
        attempts = f"<p>Earlier focused windows · {outcomes}"
        if peak := history["median_peak_hz"]:
            attempts += f" · Median spectral peak {peak / 1e6:.6f} MHz"
        attempts += "</p>"
    change = ""
    if comparison:
        change = f"<p>Prior comparison · {_label(comparison['status'])}"
        if comparison.get("reason"):
            change += f" · {_label(comparison['reason'])}"
        if comparison.get("baseline_run_id"):
            change += (
                f" · {comparison['baseline_bursts']} in {comparison['baseline_seconds']:.2f} s"
                f" → {comparison['latest_bursts']} in {comparison['latest_seconds']:.2f} s"
            )
        change += "</p>"
    return f"""<section><h2>Environmental memory before this investigation</h2>
<p>{_label(prior["status"]).capitalize()} · {prior["healthy_seconds"]:.3f} s healthy exposure ·
{prior["bursts"]} bursts · Limited sessions {prior.get("limited_runs", 0)} ·
Excluded sessions in band {memory.get("excluded_runs", 0)}</p>{period}{attempts}{change}{rows}
<p>{escape(memory.get("note", ""))}</p>{others}</section>"""


def write_focus_report(directory: Path, job: Record) -> Path:
    run_id = identifier(job["run_id"])
    root = directory.resolve()
    simulated = job["source"] == "simulated"
    session = dict(job, source="simulated" if simulated else "recorded_hackrf")
    target = job.get("target_hz")
    title = f"{target / 1e6:.6f} MHz" if target else "Target unresolved"
    notes = ["Offline simulation. No hardware was used."] if simulated else []
    if job["status"] != "completed":
        notes.append("Partial investigation. " + (job.get("error") or ""))
    findings = job.get("findings") or {}
    metrics = {
        "Clean sample time": f"{findings['clean_sample_seconds']:.3f} s"
        if findings.get("clean_sample_seconds") is not None
        else "—",
        "Onsets in clean passes": str(findings.get("burst_count", "—")),
        "Fresh interval estimate": _period(findings.get("period_s")),
        "Focused windows": str(findings.get("window_count", "—")),
    }
    rounds = "".join(
        _round(root, number, step, target) for number, step in enumerate(job["steps"], 1)
    )
    fields = {}
    if findings.get("median_frequency_hz"):
        fields = {
            "Median frequency": f"{findings['median_frequency_hz'] / 1e6:.6f} MHz",
            "Median span": f"{findings['median_span_ms']:.2f} ms",
            "Median detected": f"{findings['median_detected_ms']:.2f} ms",
        }
        if findings.get("median_bandwidth_hz") is not None:
            fields["Median track width"] = f"{findings['median_bandwidth_hz'] / 1000:.2f} kHz"
        if findings.get("median_peak_power_dbfs") is not None:
            fields["Median peak"] = f"{findings['median_peak_power_dbfs']:.1f} dBFS"
        fields["Tuning check"] = findings.get("tuning_check", "unavailable").replace("_", " ")
    next_step = ""
    if job.get("next_step"):
        next_step = f'<h2>Next observation</h2><p class="reason">{escape(job["next_step"])}</p>'
    description = []
    selection = job.get("selection_reason")
    if selection and (not job["steps"] or job["steps"][0].get("reason") != selection):
        description.append(escape(selection))
    if not job.get("decode"):
        description.append("Decoding was disabled.")
    context = f"<p>{' '.join(description)}</p>" if description else ""
    body = f"""<style>
main {{overflow-wrap:anywhere}} a,.ok,summary {{color:var(--aqua)}}
.caution {{color:var(--gold)}} summary {{cursor:pointer}}
figure, details, .fields {{margin-top:16px}} .legend {{margin-bottom:8px}}
.reason {{font-size:15px;color:var(--ink)}} .fields {{display:grid;gap:10px;
grid-template-columns:repeat(auto-fit,minmax(155px,1fr))}}
@media(max-width:820px){{
  figure svg {{font-size:20px}} .gap,.minor {{display:none}} circle {{r:8px}}
}}
@media(max-width:550px){{
  figure svg {{font-size:32px;overflow:visible;transform:scaleY(2);margin:10% 0}}
  figure {{margin:16px 15px}} .legend {{margin:0 -15px 8px}}
  circle {{r:12px}} path {{stroke-width:2}}
  svg text,circle {{transform-box:fill-box; transform-origin:center; transform:scaleY(.5)}}
}}
</style>
<section><h2>{escape(job.get("conclusion", "Investigation incomplete."))}</h2>
{context}{_fields(fields)}{_structure_summary(findings.get("structure"))}</section>
{rounds}{_memory(job.get("memory") or {}, target)}
<section>{next_step}
<p>Timing is approximate. Gaps between captures are unobserved.
Similar frequency and timing cannot establish transmitter identity.</p></section>"""
    content = page(title, "Focused investigation", session, metrics, body, warning=" ".join(notes))
    return Path(save_report(root / "investigation-reports", f"focus-{run_id}", content))
