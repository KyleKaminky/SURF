"""Offline views of bounded broadcast metadata."""

from __future__ import annotations

from html import escape
from pathlib import Path
from typing import Any

from surf_analysis.observations import identifier

from .reports import page, save_report


def _bounds(values: list[float]) -> tuple[float, float]:
    lo, hi = min(values), max(values)
    pad = max((hi - lo) * 0.16, 0.05)
    return lo - pad, hi + pad


def _position_chart(tracks: list[dict[str, Any]], *, narrow: bool) -> str:
    points = [r["position"] for r in tracks]
    left, right = _bounds([p["longitude"] for p in points])
    bottom, top = _bounds([p["latitude"] for p in points])
    width, steps = (320, 3) if narrow else (915, 6)
    parts = [
        f'<svg class="{"compact" if narrow else "full"}" viewBox="0 0 {width + 145} 376" '
        'role="group" aria-label="Latest positions plotted by latitude and longitude" '
        f'fill="#a6b8cc" font-size="{15 if narrow else 12}">'
        f'<rect x="94" y="30" width="{width}" height="288" fill="#0a121f"/>'
        '<text x="12" y="15">Latitude</text>'
        f'<text x="{94 + width / 2}" y="371" text-anchor="middle">Longitude</text>'
    ]
    for i in range(steps + 1):
        t = i / steps
        x, y = 94 + width * t, 30 + 288 * t
        lon, lat = left + (right - left) * t, top - (top - bottom) * t
        parts.append(
            f'<path d="M{x:.2f} 30v288 M94 {y:.2f}h{width}" stroke="#283849"/>'
            f'<text x="{x:.2f}" y="339" text-anchor="middle">{lon:.3f}°</text>'
            f'<text x="81" y="{y + 4:.2f}" text-anchor="end">{lat:.3f}°</text>'
        )
    for row, p in zip(tracks, points, strict=True):
        x = 94 + (p["longitude"] - left) / (right - left) * width
        y = 30 + (top - p["latitude"]) / (top - bottom) * 288
        label = escape(row.get("callsign") or row.get("mmsi") or row["address"])
        info = f"{label} · {p['latitude']:.4f}°, {p['longitude']:.4f}° · +{p['sample'] / 8e6:.3f} s"
        parts.append(
            f'<g transform="translate({x:.2f} {y:.2f})" tabindex="0" role="img" '
            f'aria-label="{info}" data-fix="{info}"><title>{info}</title>'
            '<circle r="11" fill="#68efce22" stroke="#68efce88"/>'
            '<circle r="4" fill="#68efce"/>'
        )
        if len(tracks) == 1:
            parts.append(f'<text x="16" y="4" fill="#68efce">{label}</text>')
        parts.append("</g>")
    return "".join(parts) + "</svg>"


def _positions(tracks: list[dict[str, Any]]) -> str:
    return (
        '<section class="panel"><div class="bar"><h2>Reported positions</h2>'
        "<output>Focus a point to read its last fix</output></div>"
        "<style>.compact{display:none}@media(max-width:760px){"
        ".full{display:none}.compact{display:block}}</style>"
        + _position_chart(tracks, narrow=False)
        + _position_chart(tracks, narrow=True)
        + """
<p>Latest position per reported identifier. Axes scale independently.
Fix times differ. No receiver position or distance is inferred.</p></section>
<script>
for (const dot of document.querySelectorAll('[data-fix]')) {
    dot.onfocus = dot.onpointerenter = dot.onclick = () => {
        document.querySelector("output").textContent = dot.dataset.fix;
    };
}
</script>"""
    )


def _position_view(data: dict[str, Any], *, airborne: bool) -> tuple[dict[str, str], str]:
    tracks = sorted(data["tracks"], key=lambda t: -t["frame_count"])
    positioned = [t for t in tracks if t["position"]]
    metrics = {
        "Valid DF17 frames" if airborne else "Valid AIS reports": f"{data['valid_frames']:,}",
        "Retained addresses" if airborne else "Retained MMSIs": str(len(tracks)),
        "Positions": str(len(positioned)),
    }
    if airborne:
        metrics["Callsigns"] = str(sum(bool(t["callsign"]) for t in tracks))
    else:
        metrics["Channels"] = "2"
    if not tracks:
        return metrics, "<p>No supported frame passed the checks during this sample.</p>"
    if positioned:
        body = _positions(positioned)
    elif airborne:
        body = (
            "<p>No usable airborne position pair. Both odd and even frames "
            "must pass CRC on a contiguous stream within ten seconds.</p>"
        )
    else:
        body = "<p>Received reports did not contain usable position fields.</p>"
    headers = (
        "<th>Address</th><th>Callsign</th><th>Barometric ft</th>" if airborne else "<th>MMSI</th>"
    )
    if airborne:
        headers += "<th>Ground kt</th><th>Track °T</th><th>Heading °M</th><th>Velocity time</th>"
    rows = []
    for t in tracks:
        p = t["position"]
        pos = f"{p['latitude']:.4f}°, {p['longitude']:.4f}°" if p else "—"
        fix = f"+{p['sample'] / 8e6:.3f} s" if p else "—"
        if airborne:
            altitude = t["barometric_altitude_ft"]
            alt = f"{altitude:,}" if altitude is not None else "—"
            label = (
                f"<td>{escape(t['address'])}</td>"
                f"<td>{escape(t['callsign'] or '—')}</td><td>{alt}</td>"
            )
            motion = t.get("velocity") or {}
            for key in ("ground_speed_kt", "track_deg", "heading_deg"):
                value = motion.get(key)
                label += f"<td>{value:.1f}</td>" if value is not None else "<td>—</td>"
            at = f"+{motion['sample'] / 8e6:.3f} s" if motion else "—"
            label += f"<td>{at}</td>"
        else:
            label = f"<td>{escape(t['mmsi'])}</td>"
        rows.append(
            f"<tr>{label}<td>{t['frame_count']:,}</td><td>{pos}</td><td>{fix}</td>"
            f"<td>+{t['first_sample'] / 8e6:.3f} s</td>"
            f"<td>+{t['last_sample'] / 8e6:.3f} s</td></tr>"
        )
    body += (
        f'<section><div class="scroll"><table><thead><tr>{headers}'
        "<th>Frames</th><th>Latitude, longitude</th><th>Position time</th>"
        "<th>First</th><th>Last</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>"
        "<p>Latest available value of each field per identifier. First and last refer to "
        "the entire group. Dashes indicate unavailable values.</p></section>"
    )
    if airborne:
        body += f"<p>CRC-rejected timing alignments {data['crc_rejected_alignments']:,}</p>"
    return metrics, body + f"<p>Frames omitted by identifier cap {data['omitted_frames']:,}</p>"


def _aprs_view(data: dict[str, Any]) -> tuple[dict[str, str], str]:
    metrics = {
        "Supported frames": f"{data['valid_frames']:,}",
        "Beacons": f"{data['beacon_frames']:,}",
        "Telemetry frames": f"{data['telemetry_frames']:,}",
        "Omitted rows": f"{data['omitted_frames']:,}",
    }
    body = ""
    if data["valid_frames"]:
        body += (
            f"<p>First frame +{data['first_sample'] / 8e6:.3f} s · "
            f"Last frame +{data['last_sample'] / 8e6:.3f} s</p>"
        )
    if not data["telemetry"]:
        return metrics, body + "<p>No supported numeric telemetry recovered during this sample.</p>"
    body += (
        '<section><h2>Raw telemetry</h2><div class="scroll"><table><thead><tr>'
        "<th>Time</th><th>Sequence</th><th>A1</th><th>A2</th><th>A3</th><th>A4</th>"
        "<th>A5</th><th>Digital</th></tr></thead><tbody>"
    )
    for row in data["telemetry"]:
        levels = "".join(
            f'<td style="background:linear-gradient(90deg,#68efce33 {value / 255:.2%},'
            f'transparent 0)">{value}</td>'
            for value in row["analog"]
        )
        body += (
            f"<tr><td>+{row['sample'] / 8e6:.3f} s</td><td>{row['sequence']:03d}</td>"
            f"{levels}<td>{row['digital']:08b}</td></tr>"
        )
    return metrics, body + (
        "</tbody></table></div><p>Analog levels use a 0–255 scale. "
        "Digital values are shown as eight bits.</p></section>"
    )


def _rds_view(data: dict[str, Any]) -> tuple[dict[str, str], str]:
    metrics = {
        "PI code": data["pi_code"] or "—",
        "Valid groups": str(data["valid_groups"]),
        "Type 0 groups": str(data["type0_groups"]),
        "Matching label cycles": str(data["program_service_cycles"]),
    }
    changed = (
        "<p>Program service changed during reception.</p>"
        if data["program_service_changed"]
        else ""
    )
    name = escape(data["program_service"] or "No repeated service label")
    span = ""
    if data["valid_groups"]:
        span = (
            f"<p>First group end +{data['first_group_end_sample'] / 8e6:.3f} s · "
            f"Last group end +{data['last_group_end_sample'] / 8e6:.3f} s</p>"
        )
    return (
        metrics,
        f"""<section class="panel">
<h2>Program service</h2>
<p style="font:600 clamp(22px,5vw,54px) var(--mono);letter-spacing:.08em;
color:var(--aqua);overflow-wrap:anywhere">{name}</p>{changed}{span}
<p>Pilot deviation {data["pilot_deviation_hz"]:,.0f} Hz ·
RDS band RMS {data["rds_band_rms_hz"]:,.0f} Hz</p></section>""",
    )


def export_broadcast(job: dict[str, Any], directory: Path) -> dict[str, Any]:
    if "finished_at" not in job or "result" not in job:
        raise ValueError("No finished broadcast evidence. Check get_broadcast for status.")
    data = job["result"]
    app = job["application"]
    if app == "fm-rds":
        title = f"{job['frequency_hz'] / 1e6:g} MHz · FM RDS"
        metrics, body = _rds_view(data)
    elif app == "aprs":
        title = "144.39 MHz · APRS"
        metrics, body = _aprs_view(data)
    else:
        title = "1090 MHz · ADS-B" if app == "adsb" else "161.975 + 162.025 MHz · AIS"
        metrics, body = _position_view(data, airborne=app == "adsb")
    native = job["source"] == "hackrf-native"
    if native:
        counters = job["final_receiver_health"]
        drops = counters["dropped_samples"]
        invalid = counters["invalid_transfers"]
        health = f"Host queue drops {drops:,} · Invalid transfers {invalid:,}"
    else:
        drops = invalid = 0
        health = "Simulated sample time"
    warning = ""
    if job["status"] != "completed" or drops or invalid or job["sample_discontinuities"]:
        warning = "Partial evidence. Reception was interrupted or samples may be missing."
    body += f"""<p>{escape(data["integrity"])} {escape(data["note"])}</p>
<section><h2>Receiver</h2>
<p>{job["sample_seconds"]:.3f} s processed · {health} ·
{job["sample_discontinuities"]:,} sample discontinuities ·
{job["clipped_components"]:,} components at clipping limits</p></section>"""
    content = page(
        title,
        "Broadcast",
        {**job, "source": "hackrf" if native else "simulated"},
        metrics,
        body,
        warning=warning,
    )
    run_id = identifier(job["run_id"])
    path = save_report(directory / "broadcast-reports", f"broadcast-{run_id}", content)
    return {
        "report_path": path,
        "run_id": run_id,
        "application": job["application"],
        "source": job["source"],
        "status": job["status"],
        "decode_outcome": job["decode_outcome"],
    }
