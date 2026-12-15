"""Export a survey's retained detections and listening coverage as a local report."""

from __future__ import annotations

from typing import Any

from surf_analysis.observation_store import ObservationRepository
from surf_analysis.sweep import covered_fraction, dwell_coverage_bands

from .reports import page, save_report

TOP_DETECTIONS = 5
COVERAGE_NOTE = (
    "Band visited is the share of the requested range sampled at least once in healthy "
    "retained dwells. A sweep listens to one tuning at a time."
)


def export_sweep_report(
    repository: ObservationRepository, run_id: str, *, require_html: bool = True
) -> dict[str, Any]:
    session, dwells = repository.finished_sweep(run_id)
    settings = session["settings"]
    start_hz, end_hz = settings["sweep_start_hz"], settings["sweep_end_hz"]
    started_at, rate = session["started_at"], settings["sample_rate_hz"]
    healthy = [dwell for dwell in dwells if dwell["coverage_valid"]]
    coverage: list[tuple[float, float, int, int]] = []
    detections: list[dict[str, Any]] = []
    for dwell in healthy:
        start = dwell["started_at"] - started_at + dwell["settled_samples"] / rate
        end = start + dwell["processed_samples"] / rate
        coverage.extend((start, end, low, high) for low, high in dwell_coverage_bands(dwell))
        detections.extend(
            {
                "episode_id": f"dwell:{dwell['sequence']}:track:{candidate['observation_id']}",
                "frequency_hz": candidate["frequency_hz"],
                "detected_ms": candidate["detected_time_ms"],
                "first_seen_seconds": candidate["first_seen"] - started_at,
                "peak_power_dbfs": candidate["peak_power_dbfs"],
                "dwell_sequence": dwell["sequence"],
                "observation_id": candidate["observation_id"],
            }
            for candidate in dwell["candidates"]
        )
    final = session["summary"]
    complete_history = (
        final is not None
        and not final["output_incomplete"]
        and all(dwell["sequence"] == index for index, dwell in enumerate(dwells))
        and sum(dwell["processed_samples"] for dwell in dwells) == final["processed_samples"]
    )
    report = {
        "run_id": run_id,
        "source": session["source"],
        "source_label": "Live HackRF" if session["source"] == "hackrf" else "Simulated",
        "status": session["status"],
        "started_at": started_at,
        "start_freq_hz": start_hz,
        "end_freq_hz": end_hz,
        "requested_seconds": session["duration_seconds"],
        "elapsed_seconds": round(max(0.0, session["finished_at"] - started_at), 3),
        "sample_rate_hz": rate,
        "retained_dwells": len(dwells),
        "healthy_sample_seconds": sum(d["processed_samples"] for d in healthy) / rate,
        "adaptive": "sweep_scan_seconds" in settings,
        "invalid_transfers": final["receiver"]["invalid_transfers"] if final else None,
        "healthy_dwells": len(healthy),
        "covered_fraction_ever": covered_fraction(
            ((low, high) for _, _, low, high in coverage), start_hz, end_hz
        ),
        "retained_history_complete": complete_history,
        "host_queue_dropped_samples": final["receiver"]["dropped_samples"]
        if final and final["drop_accounting"] == "host_queue_only"
        else None,
        "sample_discontinuities": final["sample_discontinuities"] if final else None,
        "retained_detection_count": len(detections),
        "notable_detections": sorted(
            detections, key=lambda row: (-row["peak_power_dbfs"], row["first_seen_seconds"])
        )[:TOP_DETECTIONS],
        "coverage_note": COVERAGE_NOTE,
    }
    try:
        content = _render_report(report, coverage, detections)
        output_dir = repository.path.parent / "sweep-reports"
        report["report_path"] = save_report(output_dir, f"survey-{run_id}", content)
    except (OSError, ValueError):
        if require_html:
            raise
        report["report_error"] = "Could not export survey HTML."
    return report


def _timeline(
    report: dict[str, Any],
    coverage: list[tuple[float, float, int, int]],
    detections: list[dict[str, Any]],
) -> str:
    left, right, top, bottom = 102, 920, 20, 340
    first = min(
        0.0,
        min((start for start, _, _, _ in coverage), default=0.0),
        min((float(row["first_seen_seconds"]) for row in detections), default=0.0),
    )
    last = max(
        float(report["elapsed_seconds"]),
        first + 0.1,
        max((end for _, end, _, _ in coverage), default=0.0),
        max((float(row["first_seen_seconds"]) for row in detections), default=0.0),
    )
    low_hz, high_hz = int(report["start_freq_hz"]), int(report["end_freq_hz"])

    def x(seconds: float) -> float:
        return left + (seconds - first) / (last - first) * (right - left)

    def y(frequency: float) -> float:
        return bottom - (frequency - low_hz) / (high_hz - low_hz) * (bottom - top)

    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 402" role="img" '
        'aria-label="Survey timeline with healthy listening windows and retained detections" '
        'font-family="system-ui, sans-serif" font-size="13" fill="#bccce1">',
        '<rect width="960" height="402" fill="#101a29"/>',
        f'<rect x="{left}" y="{top}" width="{right - left}" height="{bottom - top}" '
        'fill="#303e51"/>',
        '<g class="coverage" fill="#14615d">',
    ]
    for start, end, low, high in coverage:
        parts.append(
            f'<rect x="{x(start):.3f}" y="{y(high):.3f}" width="{x(end) - x(start):.3f}" '
            f'height="{y(low) - y(high):.3f}"/>'
        )
    parts.append("</g>")
    for tick in range(6):
        seconds = first + tick * (last - first) / 5
        frequency = low_hz + tick * (high_hz - low_hz) / 5
        px, py = x(seconds), y(frequency)
        parts.extend(
            (
                f'<path d="M{px:.3f} {top}V{bottom} M{left} {py:.3f}H{right}" '
                'stroke="#b1c4d8" opacity=".24" fill="none"/>',
                f'<text x="{px:.3f}" y="361" text-anchor="middle">{seconds:.1f}</text>',
                f'<text x="94" y="{py + 4:.3f}" text-anchor="end">{frequency / 1e6:.3f}</text>',
            )
        )
    parts.append('<g class="detections" fill="#ffbd73" stroke="#291912" stroke-width=".6">')
    for row in detections:
        seconds, frequency = row["first_seen_seconds"], row["frequency_hz"]
        parts.append(
            f'<circle cx="{x(seconds):.3f}" cy="{y(frequency):.3f}" r="3.2">'
            f"<title>{frequency / 1e6:.6f} MHz at {seconds:.3f} s, "
            f"{row['peak_power_dbfs']:.1f} dBFS</title></circle>"
        )
    parts.append(
        f'</g><text x="{(left + right) / 2:g}" y="389" text-anchor="middle">'
        "Time from survey start (s)</text>"
        '<text x="18" y="180" transform="rotate(-90 18 180)" text-anchor="middle">'
        "Frequency (MHz)</text></svg>"
    )
    return "".join(parts)


def _render_report(
    report: dict[str, Any],
    coverage: list[tuple[float, float, int, int]],
    detections: list[dict[str, Any]],
) -> str:
    band = "–".join(
        f"{report[key] / 1e6:.6f}".rstrip("0").rstrip(".")
        for key in ("start_freq_hz", "end_freq_hz")
    )
    rows = "".join(
        f"<tr><td>{row['frequency_hz'] / 1e6:.6f}</td>"
        f"<td>{row['first_seen_seconds']:.3f}</td><td>{row['detected_ms']:.2f}</td>"
        f"<td>{row['peak_power_dbfs']:.1f}</td></tr>"
        for row in report["notable_detections"]
    )
    table = (
        "<table><thead><tr><th>Frequency (MHz)</th><th>First seen (s)</th>"
        "<th>Detected (ms)</th><th>Relative peak (dBFS)</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>"
        if rows
        else "<p>No confirmed detections are retained in healthy dwells.</p>"
    )
    notes = []
    if not report["retained_dwells"]:
        notes.append("No dwell records are available for this survey.")
    elif not report["healthy_dwells"]:
        notes.append("No retained dwell passed the coverage checks.")
    if not report["retained_history_complete"]:
        notes.append("Complete dwell history could not be verified.")
    if report["sample_discontinuities"] is None:
        notes.append("Final receiver counters are unavailable.")
    elif report["sample_discontinuities"] or report["invalid_transfers"]:
        notes.append(
            f"Sample discontinuities {report['sample_discontinuities']:,}. "
            f"Invalid transfers {report['invalid_transfers']:,}."
        )
    if drops := report["host_queue_dropped_samples"]:
        notes.append(f"Host queue drops {drops:,}.")
    body = f"""
<section class="panel">
<div class="bar"><h2>Listening coverage and detections</h2>
<div class="legend">
<span><i style="background:#14615d"></i>Listening</span>
<span><i style="background:#303e51"></i>Coverage gap</span>
<span><i style="background:#ffbd73;border-radius:50%"></i>Detection onset</span>
</div></div>
<div class="scroll">{_timeline(report, coverage, detections)}</div>
<p>{COVERAGE_NOTE} Healthy dwells include {report["healthy_sample_seconds"]:.2f} s of
processed samples at {report["sample_rate_hz"] / 1e6:g} MS/s. Times are approximate.</p>
</section>
<section><h2>Strongest retained detections</h2><div class="scroll">{table}</div>
<p>Up to eight tracks per healthy dwell. Detection time adds positive frames.
Overlapping detections can come from a single signal.</p></section>"""
    return page(
        f"{band} MHz survey",
        "Adaptive sweep" if report["adaptive"] else "Native sweep",
        report,
        {
            "Elapsed / requested": f"{report['elapsed_seconds']:.1f} / "
            f"{report['requested_seconds']:g} s",
            "Band visited": f"{report['covered_fraction_ever']:.1%}",
            "Healthy dwells": f"{report['healthy_dwells']} / {report['retained_dwells']}",
            "Detections": f"{report['retained_detection_count']:,}",
        },
        body,
        warning=" ".join(notes),
    )
