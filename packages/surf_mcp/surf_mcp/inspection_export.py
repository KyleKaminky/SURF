"""Local report exports for fixed-tuning follow-ups. Keep plot arrays out of chat."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from surf_analysis.episodes import WIDE_FRAME_MS
from surf_analysis.inspection import validate_inspection
from surf_analysis.observation_store import ObservationRepository
from surf_analysis.wide_inspection import validate_wide_inspection, waterfall_rows

from .inspection_report import render_report
from .reports import page, save_report


def waterfall_chart(
    report: dict[str, Any], session: dict[str, Any], *, embedded: bool = False
) -> str:
    if "waterfall" not in report:
        return "<p>This earlier report has no waterfall. A new wide inspection is required.</p>"
    if not report["valid_frames"]:
        return "<p>No valid FFT frames were retained.</p>"
    grid = report["waterfall"]
    stamp = datetime.fromtimestamp(session["started_at"], UTC).strftime("%Y-%m-%d %H:%M UTC")
    source = "Live HackRF" if session["source"] == "hackrf" else "Simulated"
    complete = session["status"] == "completed" and session["summary"]
    quality = "valid" if report["valid"] and complete else "diagnostic only"
    bins = {
        "run": session["run_id"],
        "caption": f"{source} · {stamp} · {session['status']} · {quality} · peak FFT-bin dBFS",
        "columns": grid["bin_count"],
        "firstHz": grid["first_bin_hz"],
        "stepHz": report["fft_bin_width_hz"],
        "frames": grid["frames_per_row"],
        "frameSeconds": WIDE_FRAME_MS / 1000,
        "rows": waterfall_rows(report),
        "seconds": grid["row_seconds"],
        "duration": report["ended_at"] - report["started_at"],
    }
    payload = json.dumps(bins, allow_nan=False, separators=(",", ":")).replace("<", r"\u003c")
    # Multiple embedded charts share one copy of the drawing and interaction code.
    key = "class" if embedded else "id"
    script = "" if embedded else waterfall_script()
    title = "Follow-up waterfall" if embedded else "Peak hold &amp; waterfall"
    return f"""<section class="{"embedded-waterfall" if embedded else "panel"}">
<div class="bar"><h2>{title}</h2><output></output>
<button {key}="play">Replay</button><button {key}="save">Save PNG</button></div>
<div class="scroll"><canvas width="2220" height="892" tabindex="0"
 aria-label="Peak hold over a waterfall of relative FFT power. Frequency increases to the right,
 time increases downward. Use arrow keys to inspect a cell."></canvas></div>
<noscript>Enable JavaScript to view the waterfall.</noscript>
<p>Each cell shows peak FFT-bin power over up to {grid["row_seconds"] * 1000:.1f} ms.
The scale adjusts to the capture. Gray rows have no data. Amber ticks mark partial rows.
Replay shows the saved measurements in six seconds.</p>
<script type="application/json" {key}="bins">{payload}</script></section>{script}"""


def waterfall_script() -> str:
    script = Path(__file__).with_name("waterfall.js").read_text(encoding="utf-8")
    return f"<script>{script}</script>"


def _wide_page(report: dict[str, Any], session: dict[str, Any]) -> str:
    duration = report["ended_at"] - report["started_at"]
    components = "".join(
        f"<tr><td>{c['frequency_hz'] / 1e6:.6f}</td><td>{c['peak_power_dbfs']:.1f}</td>"
        f"<td>{c['first_seen'] - report['started_at']:.3f}</td>"
        f"<td>{c['detected_time_ms']:.1f}</td><td>{c['frame_hits']:,}</td></tr>"
        for c in report["components"]
    )
    table = (
        '<div class="scroll"><table><thead><tr><th>Frequency (MHz)</th><th>Peak (dBFS)</th>'
        "<th>First seen (s)</th><th>Detected (ms)</th><th>Frames</th></tr></thead>"
        f"<tbody>{components}</tbody></table></div>"
        if components
        else "<p>No spectral lines met the retention threshold.</p>"
    )
    summary = session["summary"]
    drops = "unavailable"
    if summary and summary["drop_accounting"] == "host_queue_only":
        drops = f"{summary['receiver']['dropped_samples']:,}"
    warning = ""
    if not report["valid"] or session["status"] != "completed" or not summary:
        warning = "Diagnostic only. Capture or coverage checks were incomplete or failed."
    omitted = (
        f"{report['omitted_episode_windows']} omitted episode windows"
        if "omitted_episode_windows" in report
        else "Episode counts unavailable in this version"
    )
    body = (
        waterfall_chart(report, session)
        + f"""
<section><h2>Retained spectral components</h2>{table}
<p>Up to five lines with at least five frames above the 18 dB contrast threshold.
Detected time adds positive frames. Multiple lines can come from one signal.</p>
<p>{report["valid_frames"]:,} valid frames · {report["sample_gaps"]:,} sample gaps ·
{report["clipped_samples"]:,} clipped samples · Host queue drops {drops} ·
{omitted}</p></section>"""
    )
    metrics = {
        "Sample span": f"{duration:.3f} s",
        "Bandwidth": f"{report['span_hz'] / 1000:g} kHz",
        "Bin spacing": f"{report['fft_bin_width_hz'] / 1000:.3f} kHz",
        "Mean noise floor": f"{report['mean_noise_floor_dbfs']:.1f} dBFS",
    }
    return page(
        f"{report['frequency_hz'] / 1e6:.6f} MHz",
        "Wide inspection",
        session,
        metrics,
        body,
        warning=warning,
    )


def export_inspection(repository: ObservationRepository, run_id: str) -> dict[str, Any]:
    session = repository.receiver_status(run_id)
    if session["status"] in ("running", "stale"):
        raise ValueError("Inspection is unfinished. Check get_monitoring_status.")
    wide = "wide_frequency_hz" in session["settings"]
    if not wide and "inspect_frequency_hz" not in session["settings"]:
        raise ValueError("Expected a wide or narrow inspection run ID.")
    result = repository.get_wide_inspection(run_id) if wide else repository.get_inspection(run_id)
    raw = result["inspection"]
    if raw is None:
        raise ValueError("No retained inspection report. Check get_monitoring_status.")
    report = validate_wide_inspection(raw) if wide else validate_inspection(raw)
    content = _wide_page(report, session) if wide else render_report(result)
    kind = "wide" if wide else "narrow"
    return {
        "run_id": run_id,
        "source": session["source"],
        "status": session["status"],
        "frequency_hz": report["frequency_hz"],
        "kind": kind,
        "waterfall_available": bool(report.get("waterfall") and report["valid_frames"]),
        "sample_flow_verified": session["sample_flow_verified"],
        "report_path": save_report(
            repository.path.parent / "inspection-reports", f"{kind}-{run_id}", content
        ),
    }
