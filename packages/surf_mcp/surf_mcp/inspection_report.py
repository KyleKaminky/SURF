"""Render stored aggregate diagnostics, never IQ samples, to a standalone HTML report."""

from __future__ import annotations

import argparse
import html
import math
from pathlib import Path
from typing import Any

from surf_analysis.inspection import validate_inspection
from surf_analysis.observation_store import ObservationRepository

from .collector import observation_db_path


def heatmap(values: list[int], maximum: int, title: str) -> str:
    grid = math.isqrt(len(values))
    cell = 256 / grid
    parts = [
        f'<svg viewBox="0 0 320 320" role="img" aria-label="{title}">',
        '<rect x="32" y="16" width="256" height="256" fill="#f4f6f5"/>',
    ]
    for i, count in enumerate(values):
        if count:
            opacity = math.log1p(count) / math.log1p(maximum)
            x, y = 32 + (i % grid) * cell, 16 + (grid - 1 - i // grid) * cell
            parts.append(
                f'<rect x="{x:g}" y="{y:g}" width="{cell:g}" height="{cell:g}" '
                f'fill="#006f69" opacity="{opacity:.4f}"><title>{count} samples</title></rect>'
            )
    parts.append(
        '<path d="M160 16V272 M32 144H288" stroke="#828787" stroke-width=".5"/>'
        '<g font-size="12" fill="#303637"><text x="28" y="290">-1</text>'
        '<text x="156" y="290">0</text><text x="278" y="290">+1</text>'
        '<text x="150" y="312">I / scale</text><text x="3" y="20">+1</text>'
        '<text x="8" y="148">0</text><text x="3" y="272">-1</text></g></svg>'
    )
    return "".join(parts)


def bars(values: list[int], title: str, left: str, right: str) -> str:
    maximum = max(max(values), 1)
    parts = [f'<svg viewBox="0 0 480 180" role="img" aria-label="{title}">']
    for i, count in enumerate(values):
        height = count / maximum * 120
        parts.append(
            f'<rect x="{32 + i * 13}" y="{136 - height:.2f}" width="11" '
            f'height="{height:.2f}" fill="#815379"><title>{count} samples</title></rect>'
        )
    parts.append(
        f'<path d="M32 136H448" stroke="#777"/><g font-size="12">'
        f'<text x="32" y="162">{left}</text>'
        f'<text x="448" y="162" text-anchor="end">{right}</text></g></svg>'
    )
    return "".join(parts)


def trace(
    values: list[float],
    low: float,
    high: float,
    duration: float,
    title: str,
    counts: list[int] | None = None,
    low_values: list[float] | None = None,
    high_values: list[float] | None = None,
) -> str:
    points = []
    line = []
    for i, value in enumerate(values):
        x = 32 + (i + 0.5) / len(values) * 416
        y = 136 - min(1, max(0, (value - low) / (high - low))) * 112
        if counts is None or counts[i]:
            command = "M" if i == 0 or (counts is not None and not counts[i - 1]) else "L"
            line.append(f"{command}{x:.2f} {y:.2f}")
            if low_values is not None and high_values is not None:
                lower = 136 - min(1, max(0, (low_values[i] - low) / (high - low))) * 112
                upper = 136 - min(1, max(0, (high_values[i] - low) / (high - low))) * 112
                points.append(
                    f'<path d="M{x:.2f} {lower:.2f}V{upper:.2f}" '
                    'stroke="#815379" stroke-width="3" opacity=".4"/>'
                )
            elif len(values) <= 32:
                points.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="2" fill="#006f69"/>')
    line_path = " ".join(line)
    return (
        f'<svg viewBox="0 0 480 180" role="img" aria-label="{title}">'
        '<path d="M32 24V136H448" stroke="#777" fill="none"/>'
        + "".join(points)
        + f'<path d="{line_path}" stroke="#006f69" stroke-width="1.5" fill="none"/>'
        + f'<g font-size="11"><text x="1" y="26">{high:g}</text>'
        f'<text x="1" y="136">{low:g}</text><text x="32" y="161">0 ms</text>'
        f'<text x="448" y="161" text-anchor="end">{duration:.1f} ms</text></g></svg>'
    )


def render_report(result: dict[str, Any]) -> str:
    data = validate_inspection(result["inspection"])
    session = result["session"]
    extended = data["schema_version"] != "surf.signal_inspection.v1"
    density_keys = [
        ("iq_density_before", "Before residual carrier correction"),
        ("iq_density_after", "After estimated carrier correction"),
    ]
    if extended:
        density_keys.append(("iq_density_on", "Corrected, amplitude-gated samples"))
    maximum = max(1, *(max(data[key]) for key, _ in density_keys))
    density_panels = []
    for key, title in density_keys:
        density_panels.append(
            f"<figure><h2>{title}</h2>{heatmap(data[key], maximum, title)}"
            f"<figcaption>{32 if extended else 16} x {32 if extended else 16} density; "
            "Q vertical, I horizontal; shared log-count scale."
            "</figcaption></figure>"
        )
    bandwidth = data["channel_bandwidth_hz"]
    plots = [
        (
            "Amplitude distribution",
            bars(data["amplitude_histogram"], "Amplitude counts", "0", "1 x scale"),
        ),
        (
            "Centered frequency distribution",
            bars(
                data["frequency_histogram"],
                "Frequency counts",
                f"{-bandwidth / 2:g} Hz",
                f"{bandwidth / 2:g} Hz",
            ),
        ),
        (
            "Mean normalized amplitude",
            trace(
                data["amplitude_trace"],
                0,
                1,
                data["window_duration_ms"],
                "Amplitude trace",
                low_values=data.get("amplitude_trace_low"),
                high_values=data.get("amplitude_trace_high"),
            ),
        ),
        (
            "Mean centered frequency (Hz)",
            trace(
                data["frequency_trace_hz"],
                -bandwidth / 2,
                bandwidth / 2,
                data["window_duration_ms"],
                "Frequency trace",
                data["frequency_trace_counts"],
                low_values=data.get("frequency_trace_low_hz"),
                high_values=data.get("frequency_trace_high_hz"),
            ),
        ),
    ]
    diagnostic_panels = [f"<figure><h2>{title}</h2>{plot}</figure>" for title, plot in plots]
    evidence = {
        "Capture status": session["status"],
        "Source": data["source"],
        "Provisional evidence": data["modulation_guess"],
        "Decision": data["decision_reason"],
        "Estimated residual offset": f"{data['carrier_offset_hz']:.2f} Hz",
        "Carrier estimate valid": data["carrier_estimate_valid"],
        "Window": f"{data['window_duration_ms']:.1f} ms at +{data['window_start_seconds']:.3f} s",
        "Analysis rate": f"{data['analysis_sample_rate_hz']:g} samples/s",
        "Phase reference": f"{data['phase_reference_rad']:.3f} rad",
        "Density amplitude scale": f"{data['amplitude_scale']:.5g}",
        "Amplitude-gated samples": data.get("on_sample_count", "not available in v1"),
        "Channel RMS": f"{data['channel_rms_dbfs']:.2f} dBFS (not dBm)",
        "Envelope transitions": data["envelope_transitions"],
        "Envelope spectral concentration": (
            f"{data['envelope_tone_fraction']:.3f} near {data['envelope_tone_rate_hz']:.1f} Hz"
            if "envelope_tone_fraction" in data
            else "not available before v3"
        ),
        "Frequency transitions": data["frequency_transitions"],
        "Two-cluster separation": (
            f"{data['frequency_separation_hz']:.1f} Hz (not itself FSK evidence)"
        ),
        "Sample gaps": data["sample_gaps"],
        "Input clipped fraction": data["clipped_fraction"],
    }
    rows = "".join(
        f"<div><dt>{html.escape(k)}</dt><dd>{html.escape(str(v))}</dd></div>"
        for k, v in evidence.items()
    )
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SURF signal inspection</title>
<style>
*{{box-sizing:border-box}}
body{{margin:0;background:#fff;color:#202526;font:15px system-ui,sans-serif;letter-spacing:0}}
main{{max-width:1080px;margin:auto;padding:24px}}
h1{{font-size:28px;margin:0 0 10px}}h2{{font-size:16px}}
p{{line-height:1.5;max-width:90ch}}.plots{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:24px}}
.densities{{grid-template-columns:repeat(3,minmax(0,1fr))}}
figure{{margin:0;border-top:1px solid #ccd1cf;padding:12px 0}}
svg{{display:block;width:100%;height:auto}}
figcaption{{font-size:12px;color:#535d59}}
dl{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px 24px}}
dt{{color:#58615e;font-size:12px}}dd{{margin:3px 0;overflow-wrap:anywhere}}
.notice{{border-left:4px solid #815379;padding-left:12px}}
@media(max-width:700px){{main{{padding:16px}}.plots,dl{{grid-template-columns:1fr}}h1{{font-size:24px}}}}
</style><main><h1>SURF signal inspection</h1>
<p>{data["frequency_hz"] / 1e6:.6f} MHz / {bandwidth / 1000:g} kHz channel /
{html.escape(data["source"])}</p>
<p class="notice">Experimental modulation evidence, not a device identity or calibrated probability.
These are channel-sample densities, not synchronized symbol constellations. Correction removes an
estimated constant offset and phase reference, not intentional modulation. If the carrier estimate
is
invalid, the corrected plot is only a mathematical recentering.</p>
<dl>{rows}</dl><section class="plots densities">{"".join(density_panels)}</section>
<section class="plots">{"".join(diagnostic_panels)}</section>
<p>Only the strongest examined window is shown. Traces cover {64 if extended else 32} time bins;
the purple range shows the 10th-90th percentiles when available. Fast transitions can still
disappear within a bin. The gated I/Q density includes high-amplitude samples only; it is not
a decoded constellation. Frequency statistics exclude low-amplitude samples.
Histogram tails are clamped to edge bins.
No ordered IQ samples are stored in this file.</p>
<p>Capture: {html.escape(data["capture_id"])}. Method: {data["method"]}.
Failed, stale, or incomplete captures are not validated classification evidence.
</p></main></html>"""


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export an inspection's aggregate plots; no RF capture"
    )
    parser.add_argument("run_id")
    parser.add_argument("--db", type=Path, default=observation_db_path())
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = ObservationRepository(args.db).get_inspection(args.run_id)
    if result["inspection"] is None:
        parser.error("no inspection is retained for this run")
    # Exports are explicit user artifacts, not automatically accumulated captures.
    with args.output.open("x", encoding="utf-8") as handle:
        handle.write(render_report(result))
    print(args.output.resolve())


if __name__ == "__main__":
    main()
