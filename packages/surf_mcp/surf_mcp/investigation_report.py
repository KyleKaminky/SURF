"""Offline investigation snapshot. The survey and each later tuning have separate evidence."""

from __future__ import annotations

import math
import sqlite3
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import quote

from surf_analysis.observation_store import ObservationRepository
from surf_analysis.observations import identifier
from surf_analysis.wide_inspection import validate_wide_inspection

from .inspection_export import waterfall_chart, waterfall_script
from .reports import page, save_report
from .sweep_report import COVERAGE_NOTE

_REPORT_DIRS = {"sweep-reports", "inspection-reports", "discovery-reports", "broadcast-reports"}
_KINDS = {"wide": "Wide inspection", "narrow": "Narrow inspection", "decode": "Decoder"}


def _link(root: Path, filename: str | None, title: str) -> str:
    """Only link to existing sibling reports. Keep local machine paths out of the page."""
    if not filename:
        return ""
    try:
        path = Path(filename).resolve(strict=True).relative_to(root)
        if (
            len(path.parts) == 2
            and path.parts[0] in _REPORT_DIRS
            and path.suffix == ".html"
            and (root / path).is_file()
        ):
            return f'<a href="../{quote(path.as_posix())}">{title} ↗</a>'
    except (OSError, ValueError, RuntimeError):
        pass
    return '<span class="caution">Linked report unavailable</span>'


def _clock(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, UTC).strftime("%H:%M:%S.%f")[:-3]


def _health(counts: dict[str, Any]) -> str:
    drops = counts.get("host_queue_dropped_samples", counts.get("dropped_samples"))
    values = [
        ("Host queue drops", drops),
        ("Invalid transfers", counts.get("invalid_transfers")),
        ("Sample discontinuities", counts.get("sample_discontinuities")),
    ]
    if all(value is None for _, value in values):
        return "Receiver counters unavailable"
    return " · ".join(
        f'<span class="caution">{label} {value:,}</span>'
        if value
        else f"{label} 0"
        if value == 0
        else f"{label} unavailable"
        for label, value in values
    )


def _fields(values: dict[str, Any]) -> str:
    rows = []
    for key, value in values.items():
        label = (
            key.replace("_", " ")
            .replace("temperature C", "temperature °C")
            .replace(" rms ", " RMS ")
            .replace(" mic", " MIC")
        )
        if value is None:
            value = "Unavailable"
        elif key.endswith("_dbfs") and isinstance(value, float | int):
            label = label.removesuffix(" dbfs")
            value = f"{value:.2f} dBFS"
        elif key.endswith("_hz") and isinstance(value, int):
            label = label.removesuffix(" hz") + " frequency"
            value = f"{value / 1e6:.6f} MHz"
        elif key in {"decode_outcome", "decision_reason", "modulation_guess"} or (
            key.startswith("window_") and key[7:].isdigit()
        ):
            value = str(value).replace("_", " ")
        rows.append(f"<div><dt>{escape(label)}</dt><dd><bdi>{escape(str(value))}</bdi></dd></div>")
    return f'<dl class="fields">{"".join(rows)}</dl>' if rows else ""


def _step(root: Path, step: dict[str, Any]) -> str:
    kind = step["kind"]
    name = _KINDS[kind]
    if step.get("decoder"):
        name += " · " + escape(step["decoder"])
    timing = []
    if step.get("started_at") is not None:
        end = _clock(step["finished_at"]) if step.get("finished_at") is not None else "…"
        timing.append(f"{_clock(step['started_at'])} – {end} UTC")
    if step.get("duration_seconds") is not None:
        timing.append(f"{step['duration_seconds']:.2f} s requested")
    if step.get("sample_seconds") is not None:
        timing.append(f"{step['sample_seconds']:.3f} s sampled")
    if step.get("target_hz") is not None:
        timing.append(f"Target {step['target_hz'] / 1e6:.6f} MHz")
    details = step.get("details") or {}
    caption = {
        "wide": "Observed spectrum",
        "narrow": "Provisional modulation evidence",
        "decode": "Decoder result · decoded fields are unverified candidates",
    }[kind]
    metadata = ""
    for key in ("report_error", "history_error", "failure_stage"):
        if step.get(key):
            metadata += f'<p class="caution">{escape(step[key])}</p>'
    if step.get("sample_flow_verified") is False:
        metadata += '<p class="caution">Sample flow was unverified.</p>'
    if details.get("valid") is False:
        metadata += '<p class="caution">Inspection validity checks failed. Diagnostic only.</p>'
    if step.get("started_at") is not None or step.get("health"):
        metadata += f"<p>{_health(step.get('health') or {})}</p>"
    if step.get("run_id"):
        metadata += f"<p>Run {escape(step['run_id'])}</p>"
    report = _link(root, step.get("report_path"), "Open report")
    preview = "" if report else _link(root, step.get("live_report_path"), "Waterfall preview")
    state = "ok" if step["status"] == "completed" else "caution"
    return f"""<div class="step">
<div class="bar"><h3>{name}</h3>
<span class="{state}">{escape(step["status"].title())}</span></div>
<p>{" · ".join(timing)}</p><p>{escape(step["reason"])}</p>
{f"<h4>{caption}</h4>" if details else ""}{_fields(details)}
{metadata}<div class="links">{report}{preview}</div></div>"""


def _evidence(root: Path, job: dict[str, Any], idx: int, peak: dict[str, Any], chart: str) -> str:
    children = [step for step in job["steps"] if step["candidate_index"] == idx]
    steps = "".join(_step(root, step) for step in children)
    reading = ""
    for child in children:
        data = child.get("details", {})
        if child["status"] == "completed" and data.get("program_service"):
            service = escape(data["program_service"])
            reading = (
                f'<p class="ok">Separate RDS capture · {child["target_hz"] / 1e6:g} MHz · '
                f"<bdi>{service}</bdi> · {data['valid_groups']:,} checked groups</p>"
            )
    if not steps:
        steps = "<p>No follow-up recorded for this peak.</p>"
    reasons = " ".join(escape(reason) for reason in peak["reasons"])
    history = escape(peak["history"].replace("_", " ").capitalize())
    if prior := peak.get("prior_run_id"):
        history += f" · Prior run {escape(prior)}"
    labels = "".join(
        f"<p>Nearby personal label · <bdi>{escape(row['user_label'])}</bdi>"
        f" · {row['frequency_hz'] / 1e6:.6f} MHz · Run {escape(row['run_id'])}</p>"
        for row in peak.get("nearby_labels", [])
    )
    measurement = _fields(
        {
            "Relative peak": f"{peak['peak_power_dbfs']:.1f} dBFS",
            "Mean width": f"{peak['mean_bandwidth_hz'] / 1000:.2f} kHz",
            "Dwells with hits": peak["dwell_count"],
            "Tracks": peak["track_count"],
            "Sum of detections": f"{peak['detected_ms']:.2f} ms",
        }
    )
    return f"""<article class="panel" id="peak-{idx}">
<div class="bar"><h2>{peak["frequency_hz"] / 1e6:.6f} MHz</h2>
<span class="ok">Survey peak · #{idx + 1:02}</span></div>
{measurement}
<p>Peak episode · {_clock(peak["first_seen"])} – {_clock(peak["last_seen"])} UTC</p>
{reading}{chart}<h4>Why this peak</h4><p>{reasons}</p>
<h4>History</h4><p>{history}</p>{labels}
<div class="steps">{steps}</div></article>"""


def _spectrum(job: dict[str, Any]) -> str:
    """Plot one measured peak per ranked group, with no fabricated floor or interpolation."""
    peaks = job["candidates"]
    low, high = job["start_freq_hz"], job["end_freq_hz"]
    levels = [p["peak_power_dbfs"] for p in peaks]
    bottom = 10 * math.floor((min(levels) - 4) / 10)
    top = 10 * math.ceil((max(levels) + 4) / 10)
    points = []
    for idx, peak in enumerate(peaks):
        x = 100 * (peak["frequency_hz"] - low) / (high - low)
        y = 100 * (peak["peak_power_dbfs"] - bottom) / (top - bottom)
        title = f"#{idx + 1} · {peak['frequency_hz'] / 1e6:.6f} MHz · {levels[idx]:.1f} dBFS"
        points.append(
            f'<a class="peak" href="#peak-{idx}" title="{title}" tabindex="-1" '
            f'style="left:{x:.5f}%;height:{y:.3f}%"></a>'
        )
    ticks = "".join(
        f"<span>{(low + (high - low) * n / 4) / 1e6:.6f}".rstrip("0").rstrip(".") + "</span>"
        for n in range(5)
    )
    return f"""<div class="chart" aria-hidden="true">
<div class="scale"><span>{top}</span><span>{(bottom + top) // 2}</span><span>{bottom}</span></div>
<div class="plot">{"".join(points)}</div>
<div class="ticks">{ticks}</div></div><output id="selected"></output>"""


def _step_summary(steps: list[dict[str, Any]]) -> str:
    if not steps:
        return "Survey only"
    labels = []
    for step in steps:
        kind = step["kind"]
        name = step.get("decoder") or kind.capitalize()
        details = step.get("details") or {}
        outcome = step["status"]
        if outcome == "completed":
            if kind == "decode" and step.get("target_hz") is None:
                name += " band scan"
            outcome = details.get("decode_outcome") or ""
            if details.get("valid") is False:
                outcome = "diagnostic only"
        labels.append(escape(f"{name} {outcome.replace('_', ' ')}".strip()))
    return " · ".join(labels)


def _ranking(root: Path, job: dict[str, Any], charts: dict[int, str]) -> str:
    peaks = job["candidates"]
    rows = []
    for idx, peak in enumerate(peaks):
        steps = [step for step in job["steps"] if step["candidate_index"] == idx]
        rows.append(f"""<a class="rank" href="#peak-{idx}">
<span>#{idx + 1:02}</span><strong>{peak["frequency_hz"] / 1e6:.6f} MHz</strong>
<span>{peak["peak_power_dbfs"]:.1f} dBFS</span><small>{_step_summary(steps)}</small></a>""")
    panels = "".join(
        _evidence(root, job, i, peak, charts.get(i, "")) for i, peak in enumerate(peaks)
    )
    script = Path(__file__).with_name("investigation.js").read_text(encoding="utf-8")
    first = int(job["steps"][0]["candidate_index"]) if job["steps"] else 0
    return f"""<div class="evidence">
<nav aria-label="Ranked survey peaks">
<div class="bar"><h2>Ranked peaks · {len(peaks)}</h2><span>Select a frequency</span></div>
<div class="ranks" data-first="{first}">
{"".join(rows)}</div>
<p>Rank favors repeat detections across healthy dwells, comparable history,
then peak level and total detected time. Available decoders can affect follow-up order.</p>
<p>Tracks in one 50 kHz group may overlap
or come from several sources. Summed detections can exceed elapsed time.</p>
<p>Follow-ups sample a later interval. A frequency match or personal label
cannot identify a transmitter.</p></nav>
<div aria-live="polite">{panels}</div></div><script>{script}</script>"""


def _charts(repository: ObservationRepository, job: dict[str, Any]) -> dict[int, str]:
    # Read bounded, validated cells only while rendering. Never put plot arrays in chat.
    charts = {}
    for step in job["steps"]:
        if step["kind"] != "wide" or step["status"] != "completed":
            continue
        try:
            child = repository.get_wide_inspection(step["run_id"])
            report = validate_wide_inspection(child["inspection"])
            chart = waterfall_chart(report, child["session"], embedded=True)
        except (ValueError, OSError, sqlite3.Error):
            chart = "<p>Waterfall unavailable. Check the linked inspection.</p>"
        charts[step["candidate_index"]] = chart
    return charts


def write_investigation(
    directory: Path, job: dict[str, Any], *, repository: ObservationRepository | None = None
) -> str:
    run_id = identifier(job["run_id"])
    root = directory.resolve()
    sim = job["source"] == "simulated"
    session = dict(job, source="simulated" if sim else "recorded_hackrf")
    band = "–".join(
        f"{job[key] / 1e6:.6f}".rstrip("0").rstrip(".") for key in ("start_freq_hz", "end_freq_hz")
    )
    notes = (
        ["Offline simulation. No hardware was used. Follow-ups use independent sample data."]
        if sim
        else []
    )
    if job["status"] != "completed":
        notes.append("Partial investigation. " + (job.get("error") or ""))
    if any(s["status"] in {"failed", "cancelled"} for s in job["steps"]):
        notes.append("Some follow-ups did not finish.")
    css = Path(__file__).with_name("investigation.css").read_text(encoding="utf-8")
    body = f"<style>{css}</style>"
    metrics = {}
    if sweep := job.get("sweep"):
        metrics = {
            "Band visited": f"{sweep['covered_fraction_ever']:.1%}",
            "Healthy dwells": f"{sweep['healthy_dwells']} / {sweep['retained_dwells']}",
            "Healthy samples": f"{sweep['healthy_sample_seconds']:.2f} s",
            "Survey detections": f"{sweep['retained_detection_count']:,}",
        }
        if sweep.get("report_error"):
            notes.append(sweep["report_error"])
        if not sweep["retained_history_complete"]:
            notes.append("Complete dwell history could not be verified.")
        link = _link(root, sweep.get("report_path"), "Survey timeline")
        if job["candidates"]:
            heading = "Measured peaks · MHz / dBFS"
            chart = _spectrum(job)
        elif not sweep["healthy_dwells"]:
            heading, chart = "No healthy coverage recorded", ""
        elif not sweep["retained_detection_count"]:
            heading, chart = "No detections in healthy dwells", ""
        else:
            heading, chart = "No ranked peaks available", ""
        body += f"""<section class="panel">
<div class="bar"><h2>{heading}</h2>{link}</div>{chart}
<p>Survey · {escape(sweep["status"].title())} · {_clock(sweep["started_at"])} UTC ·
{sweep["elapsed_seconds"]:.2f} s elapsed · {_health(sweep)}</p>
<p>{COVERAGE_NOTE} Run {escape(sweep["run_id"])}</p></section>"""
    else:
        notes.append("Survey evidence unavailable. Coverage is unknown.")
    if not job["decode"]:
        body += "<p>Decoding was disabled for this investigation.</p>"
    if job["candidates"]:
        charts = _charts(repository, job) if repository else {}
        body += _ranking(root, job, charts)
        if charts:
            body += waterfall_script()
    elif job["steps"]:
        body += '<section class="panel"><h2>Separate band discovery</h2>'
        body += "".join(_step(root, step) for step in job["steps"]) + "</section>"
    if job.get("finished_at") is not None and job.get("duration_seconds") is not None:
        elapsed = job["finished_at"] - job["started_at"]
        body += (
            f"<p>Investigation · {elapsed:.2f} s elapsed · {job['duration_seconds']:g} s budget</p>"
        )
    content = page(
        f"{band} MHz", "RF investigation", session, metrics, body, warning=" ".join(notes)
    )
    return save_report(root / "investigation-reports", f"investigation-{run_id}", content)
