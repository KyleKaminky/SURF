"""Render the tracks and actual decoder attempts of one receive job, without samples."""

from __future__ import annotations

from html import escape
from pathlib import Path
from typing import Any

from surf_analysis.activity import (
    FOCUS_HZ,
    MAX_SHORTFALL_S,
    Visit,
    sample_time_shortfall,
    summarize_activity,
)
from surf_analysis.observations import identifier

from .reports import page, save_report


def probe_band(job: dict[str, Any]) -> tuple[int, int]:
    if job.get("mode") == "discovery":
        return job["start_freq_hz"], job["end_freq_hz"]
    radius = FOCUS_HZ if job.get("mode") == "focused" else 30_000
    return job["frequency_hz"] - radius, job["frequency_hz"] + radius


def _followup(job: dict[str, Any], tracks: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Suggest a measured recurring peak only when timing is usable. Never start a job."""
    health = job.get("final_receiver_health")
    if (
        job.get("mode") != "discovery"
        or job["status"] != "completed"
        or job["source"] != "hackrf-native"
        or not health
        or health["invalid_transfers"]
        or health["dropped_samples"]
        or job.get("sample_discontinuities")
        or sample_time_shortfall(job) > MAX_SHORTFALL_S
    ):
        return None
    visit = Visit(job["run_id"], job["started_at"], "discovery", job["status"], tracks=tracks)
    _, rows = summarize_activity([visit], len(tracks))
    repeated = (r for r in rows if r["interval_count"])
    peak = max(repeated, key=lambda r: r["peak_power_dbfs"], default=None)
    if not peak:
        return None
    return {
        "frequency_hz": peak["frequency_hz"],
        "onsets": peak["interval_count"] + 1,
        "median_observed_interval_s": peak["median_observed_interval_s"],
        "basis": "Strongest measured peak among 25 kHz groups with separate onsets "
        "in the displayed tracks. Several sources may contribute.",
    }


def _timeline(job: dict[str, Any], tracks: list[dict[str, Any]]) -> str:
    low, high = probe_band(job)
    anchor = job.get("host_utc_anchor", job["started_at"])
    span = job.get("processed_samples", 0) / job.get("sample_rate_hz", 8e6)
    if not span:
        return ""
    # A discontinuity can make the elapsed span longer than processed sample time.
    end = max(float(span), max((float(t["last_seen"] - anchor) for t in tracks), default=0.0))
    width, height = 932, 238

    def x(seconds: float) -> float:
        return 96 + width * max(0, min(seconds / end, 1))

    def y(hz: float) -> float:
        return 24 + height * (high - hz) / (high - low)

    parts = [
        '<div class="scroll"><svg viewBox="0 0 1060 315" role="img" '
        'aria-label="Track frequency over time, with selected windows" '
        'fill="#a6b8cc" font-size="12">'
    ]
    for n in range(7):
        when = end * n / 6
        hz = low + (high - low) * n / 6
        parts.append(
            f'<path d="M{x(when):.2f} 24v{height} M96 {y(hz):.2f}h{width}" '
            'stroke="#283849" fill="none"/>'
            f'<text x="83" y="{y(hz) + 4:.2f}" text-anchor="end">{hz / 1e6:.4f}</text>'
            f'<text x="{x(when):.2f}" y="287" text-anchor="middle">{when:.2f}</text>'
        )
    parts.append(
        '<text x="8" y="13">MHz</text>'
        '<text x="562" y="312" text-anchor="middle">Time from start (s)</text>'
    )
    triggers = {w.get("trigger_observation_id"): n for n, w in enumerate(job.get("windows", []), 1)}
    for t in sorted(tracks, key=lambda t: t["observation_id"] in triggers):
        start = t["first_seen"] - anchor
        px, py = x(start), y(t["frequency_hz"])
        trigger = triggers.get(t["observation_id"])
        color = "#ffbd73" if trigger else "#68efce"
        parts.append(
            f'<g fill="{color}"><title>{t["frequency_hz"] / 1e6:.6f} MHz · '
            f"+{start:.3f} s · {t['peak_power_dbfs']:.1f} dBFS · "
            f"{t['detected_time_ms']:.1f} ms detected</title>"
            f'<path d="M{px:.2f} {py:.2f}H{x(t["last_seen"] - anchor):.2f}" '
            f'stroke="{color}" stroke-width="3"/>'
            f'<circle cx="{px:.2f}" cy="{py:.2f}" r="{5 if trigger else 3}"/>'
        )
        if trigger:
            parts.append(
                f'<circle cx="{px:.2f}" cy="{py:.2f}" r="10" fill="none" stroke="{color}"/>'
                f'<text x="{px + 12:.2f}" y="{py - 9:.2f}">{trigger}</text>'
            )
        parts.append("</g>")
    return "".join(parts) + "</svg></div>"


def _window(window: dict[str, Any], number: int, fallback_hz: int | None) -> str:
    hz = window.get("frequency_hz", fallback_hz)
    freq = f"{hz / 1e6:.6f} MHz" if hz else "Frequency unavailable"
    when = window.get("start_offset_seconds")
    offset = f"+{when:.3f} s" if when is not None else "Offset unavailable"
    inspection = window.get("provisional_inspection", {})
    guess = escape(inspection.get("modulation_guess", ""))
    detail = escape(inspection.get("decision_reason", "").replace("_", " "))
    evidence = f"<p>Provisional {guess} · {detail}</p>" if guess else ""
    outcome = escape(window["outcome"].replace("_", " "))
    html = f'<div class="panel"><h2>{number} · {freq}</h2><p>{offset} · {outcome}</p>{evidence}'
    for fields in window.get("candidate_fields", []):
        pairs = "".join(
            f"<dt>{escape(key)}</dt><dd>{escape(str(value))}</dd>" for key, value in fields.items()
        )
        html += f'<dl class="details">{pairs}</dl>'
    return html + "</div>"


def export_discovery(job: dict[str, Any], directory: Path) -> dict[str, Any]:
    if job.get("status") == "not_found":
        return job
    if "finished_at" not in job:
        raise ValueError("No final evidence yet. Check get_decode_probe for status.")
    run_id = identifier(job["run_id"])
    tracks = job.get("target_observations", [])
    windows = job.get("windows", [])
    low, high = probe_band(job)
    origin = job.get("host_utc_anchor", job["started_at"])
    summary = job.get("final_receiver_health")
    sim = job["source"] == "simulated"
    warnings = []
    if job["status"] != "completed" or (not sim and not summary):
        warnings.append("Partial evidence. Check terminal status and receiver health.")
    if (
        job.get(
            "retained_in_focus", job.get("retained_in_band", job.get("retained_within_30khz", 0))
        )
        > len(tracks)
        or job.get("omitted_observation_updates")
        or job.get("track_capacity_evictions")
        or job.get("omitted_regions")
    ):
        warnings.append("Only a selection of tracks is shown.")
    if sim:
        warnings.append("Offline simulation. No hardware was used.")
    elif summary and (
        summary["dropped_samples"]
        or summary["invalid_transfers"]
        or job.get("sample_discontinuities")
    ):
        warnings.append("Receiver losses or gaps can hide activity.")
    elif job["status"] == "completed" and sample_time_shortfall(job) > MAX_SHORTFALL_S:
        warnings.append(
            f"Received {sample_time_shortfall(job):.3f} s less sample time than requested. "
            "Timing is uncertain."
        )
    body = ""
    if timeline := _timeline(job, tracks):
        body += f"""<section class="panel"><div class="bar"><h2>Burst timeline</h2>
<div class="legend"><span style="color:var(--aqua)">● Track onset</span>
<span style="color:var(--gold)">◎ Window trigger</span></div></div>{timeline}
<p>Lines span first to last detection. A track may contain gaps.
One source can produce multiple tracks. Hover for relative peak power.</p></section>"""
    followup = _followup(job, tracks)
    if followup:
        body += f"""<section><h2>Revisit {followup["frequency_hz"] / 1e6:.6f} MHz</h2>
<p>{followup["onsets"]} observed onsets. {followup["basis"]}
A new waterfall here would cover a different time interval.</p></section>"""
    attempts = "".join(_window(w, i, job.get("frequency_hz")) for i, w in enumerate(windows, 1))
    result = job.get("decode_outcome", "unavailable")
    explanation = (
        "Observation only. The decoder was disabled."
        if job.get("observe_only")
        else "A decoder candidate needs independent confirmation. "
        "A non-match leaves the RF evidence intact."
    )
    body += f"""<section><h2>rtl_433 · {escape(result.replace("_", " "))}</h2>
<p>Each selected window covers half a second. {explanation}</p>
<div class="plots" style="margin-top:14px">{attempts}</div></section>"""
    if tracks:
        rows = "".join(
            f"<tr><td>{t['frequency_hz'] / 1e6:.6f}</td><td>+{t['first_seen'] - origin:.3f}</td>"
            f"<td>{(t['last_seen'] - t['first_seen']) * 1e3:.1f}</td>"
            f"<td>{t['detected_time_ms']:.1f}</td><td>{t['peak_power_dbfs']:.1f}</td>"
            f"<td>{t['observation_id']}</td></tr>"
            for t in sorted(tracks, key=lambda t: t["first_seen"])
        )
        body += f"""<section class="scroll"><table><thead><tr>
<th>Frequency (MHz)</th><th>Onset (s)</th><th>Span (ms)</th><th>Detected (ms)</th>
<th>Peak (dBFS)</th><th>Track</th></tr></thead><tbody>{rows}</tbody></table></section>"""
    health = (
        f"{summary['dropped_samples']:,} host queue drops · "
        f"{summary['invalid_transfers']:,} invalid transfers · "
        f"{job['sample_discontinuities']:,} sample discontinuities"
        if summary
        else "Hardware counters unavailable"
    )
    body += (
        f"<p>{health} · {job.get('discarded_partial_windows', '—')} partial windows discarded</p>"
    )
    is_band = job.get("mode") == "discovery"
    title = (
        f"{low / 1e6:g}–{high / 1e6:g} MHz" if is_band else f"{job['frequency_hz'] / 1e6:.6f} MHz"
    )
    samples = job.get("processed_samples")
    metrics = {
        "Sample time": f"{samples / job['sample_rate_hz']:.3f} s" if samples else "—",
        "Tracks shown": str(len(tracks)),
        "Selected windows": str(len(windows)),
        "Skipped triggers": str(job.get("skipped_triggers", "—")),
    }
    session = dict(job, source="simulated" if sim else "recorded_hackrf")
    content = page(
        title,
        "Band discovery" if is_band else "Channel probe",
        session,
        metrics,
        body,
        warning=" ".join(warnings),
    )
    return {
        "run_id": run_id,
        "source": job["source"],
        "status": job["status"],
        "decode_outcome": result,
        "shown_tracks": len(tracks),
        "windows": len(windows),
        "warnings": warnings,
        "suggested_followup": followup,
        "report_path": save_report(directory / "discovery-reports", run_id, content),
    }
