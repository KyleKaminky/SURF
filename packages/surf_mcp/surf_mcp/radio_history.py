"""Coverage-aware activity matrix and decoder telemetry from retained metadata."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from html import escape
from typing import Any, Literal

from surf_analysis.activity import GROUP_HZ, Record, Visit, collect_visits, summarize_activity
from surf_analysis.environment import environment_memory
from surf_analysis.observation_store import ObservationRepository
from surf_analysis.observations import integer, number

from .decode_probe import DecodeProbe
from .receiver_readiness import ReceiverSource
from .reports import page, save_report

Metric = Literal[
    "temperature_C", "humidity", "pressure_hPa", "battery_mV", "wind_avg_m_s", "rain_mm"
]


def _stamp(when: float) -> str:
    return datetime.fromtimestamp(when, UTC).strftime("%b %d · %H:%M:%S")


def _matrix(visits: list[Visit], findings: list[Record]) -> str:
    shown = visits[-32:]
    if not shown or not findings:
        return "<p>No usable activity matrix for this range and time. Check retained coverage.</p>"
    columns = len(shown)
    width = min(145, 825 / columns)
    cells = []
    counters = [
        Counter((t["frequency_hz"] + GROUP_HZ // 2) // GROUP_HZ for t in v.tracks) for v in shown
    ]
    for i in range(columns):
        cells.append(
            f'<text x="{163 + (i + 0.5) * width}" y="18" text-anchor="middle">{i + 1}</text>'
        )
    for row, f in enumerate(findings):
        y = 32 + 31 * row
        hz = f["frequency_hz"]
        bucket = (hz + GROUP_HZ // 2) // GROUP_HZ
        cells.append(f'<text x="0" y="{y + 17}">{hz / 1e6:.6f} MHz</text>')
        for i, v in enumerate(shown):
            seconds = v.seconds_at(hz)
            count = counters[i][bucket]
            color = "#68efce" if count else "#234762" if seconds else "#28303d"
            x = 163 + width * i
            cells.append(
                f"<g><title>{_stamp(v.started)} UTC · {v.kind} · {count} tracks · "
                f"{seconds:.3f} s at {hz / 1e6:.6f} MHz</title>"
                f'<rect x="{x}" y="{y}" width="{width - 4}" height="26" rx="3" fill="{color}"/>'
            )
            if count:
                cells.append(
                    f'<text text-anchor="middle" fill="#0a101a" x="{x + (width - 4) / 2}" '
                    f'y="{y + 17}" font-size="11">{count}</text>'
                )
            cells.append("</g>")
    return f"""<section class="panel"><div class="bar"><h2>Frequency × session</h2>
<div class="legend"><span style="color:var(--aqua)">■ Track count</span>
<span>▧ Blue · visited peak</span><span>□ Gray · no healthy exposure at peak</span></div></div>
<div class="scroll"><svg role="img" aria-label="Tracks per session by frequency"
viewBox="0 0 {max(670, 164 + width * columns)} {32 + 31 * len(findings)}"
fill="#bccce1" font-size="13">
{"".join(cells)}</svg></div>
<p>The last {columns} retained sessions run left to right. Hover to check exposure.
Counts cover each 25 kHz group. Exposure is evaluated at its strongest measured frequency.
A blue cell may still have missed short activity.</p></section>"""


def _timing(findings: list[Record]) -> str:
    parts = []
    for finding in findings:
        gaps = finding["intervals_s"]
        if not gaps:
            continue
        peak = max(gaps)
        bins = Counter(min(19, int(gap * 20 / peak)) for gap in gaps)
        bars = []
        for i, count in sorted(bins.items()):
            height = count * 100 / max(bins.values())
            bars.append(
                f'<rect x="{10 + i * 23}" y="{110 - height}" width="20" height="{height}" '
                f'fill="#ffbd73"><title>{i * peak / 20:.2f}–{(i + 1) * peak / 20:.2f} s · '
                f"{count} gaps</title></rect>"
            )
        median = finding["median_observed_interval_s"]
        timing = f"Median {median:.3f} s" if median is not None else "One interval only"
        parts.append(f"""<figure><h2>{finding["frequency_hz"] / 1e6:.6f} MHz</h2>
<svg viewBox="0 0 480 140" role="img" aria-label="Observed interval distribution">
<path d="M10 112h460" stroke="#668199"/>{"".join(bars)}
<g font-size="12" fill="#a6b8cc"><text x="10" y="132">0 s</text>
<text x="470" y="132" text-anchor="end">{peak:.3f} s</text></g></svg>
<figcaption>{len(gaps)} within-session gaps · {timing}</figcaption>
</figure>""")
        if len(parts) == 4:
            break
    if not parts:
        return ""
    return f"""<section><h2>Time between burst onsets</h2>
<p>Only fixed listening intervals are used. Coincident tracks and gaps under 150 ms merge.
These gaps cannot establish a transmitter period. Hover for counts.</p></section>
<div class="panel plots">{"".join(parts)}</div>"""


def _calendar(visits: list[Visit]) -> str:
    data: dict[str, dict[int, list[Visit]]] = defaultdict(lambda: defaultdict(list))
    for v in visits:
        stamp = datetime.fromtimestamp(v.started, UTC)
        data[stamp.strftime("%d %b")][stamp.hour].append(v)
    if not data:
        return ""
    parts = [
        f'<text x="{120 + 38 * h}" y="15" text-anchor="middle">{h:02}</text>' for h in range(24)
    ]
    for i, (day, hours) in enumerate(data.items()):
        y = 26 + i * 30
        parts.append(f'<text x="3" y="{y + 17}">{day}</text>')
        for hour in range(24):
            slots = hours.get(hour, [])
            count = sum(len(v.tracks) for v in slots)
            color = (
                "#68efce" if count else "#234762" if any(v.coverage for v in slots) else "#28303d"
            )
            parts.append(
                f'<rect x="{103 + 38 * hour}" y="{y}" width="34" height="24" rx="3" fill="{color}">'
                f"<title>{hour:02}:00 UTC · {len(slots)} sessions · {count} tracks</title></rect>"
            )
    return f"""<section><h2>Session starts · UTC</h2>
<p>Teal marks sessions with detections in the requested range. Blue marks other healthy
visits. Gray marks hours without a healthy session start. A cell never implies a full hour.</p>
<div class="scroll"><svg viewBox="0 0 1020 {30 + len(data) * 30}" role="img"
aria-label="Session activity by day and start hour" font-size="13" fill="#a6b8cc">
{"".join(parts)}</svg></div></section>"""


def activity_report(
    repo: ObservationRepository,
    jobs: list[Record],
    start: int,
    end: int,
    hours: float,
    source: str,
    limit: int,
) -> Record:
    integer(start, "start_freq_hz", 1_000_000, 6_000_000_000)
    integer(end, "end_freq_hz", start + 1, 6_000_000_000)
    number(hours, "lookback_hours", 0.01, 168)
    integer(limit, "limit", 1, 25)
    now = repo.clock()
    visits = collect_visits(repo, jobs, source, now - hours * 3600, start, end)
    data, findings = summarize_activity(visits, limit)
    data.update(source=source, lookback_hours=hours, start_freq_hz=start, end_freq_hz=end)
    if not visits:
        return data
    index = "".join(
        f"<tr><td>{i + 1}</td><td>{_stamp(v.started)}</td><td>{v.kind}</td><td>{v.status}</td>"
        f"<td>{len(v.tracks)}</td><td>{'limited' if v.limited else '—'}</td>"
        f"<td>{escape(v.run_id)}</td></tr>"
        for i, v in enumerate(visits[-32:])
    )
    body = (
        _matrix(visits, findings)
        + _timing(findings)
        + _calendar(visits)
        + f"""<section class="scroll"><h2>Session index</h2>
<table><thead><tr><th>#</th><th>Start · UTC</th><th>Mode</th><th>Status</th>
<th>Tracks</th><th>Limits</th><th>Run</th></tr></thead><tbody>{index}</tbody></table></section>
<p>{data["note"]} Detector settings differ across modes. Limited runs can include missing
coverage, pruned records or omitted candidates. History excludes single-shot inspections.</p>"""
    )
    session = dict(
        source="recorded_hackrf" if source == "hackrf-native" else "simulated",
        status="history",
        started_at=visits[-1].started,
        run_id=visits[-1].run_id,
    )
    content = page(
        f"{start / 1e6:g}–{end / 1e6:g} MHz",
        "Activity history",
        session,
        {
            "Lookback": f"{hours:g} h",
            "Sessions": str(len(visits)),
            "Groups": str(data["groups"]),
            "Limited sessions": str(data["limited_runs"]),
        },
        body,
    )
    data["report_path"] = save_report(repo.path.parent / "history-reports", "activity", content)
    data["session_ids"] = [v.run_id for v in visits[-32:]]
    return data


def readings(
    jobs: list[Record],
    metric: str,
    source: str,
    since: float,
    model: str | None,
    sensor_id: str | None,
    channel: str | None,
) -> dict[tuple[str, str, str], list[Record]]:
    series: dict[tuple[str, str, str], list[Record]] = defaultdict(list)
    for job in jobs:
        if job["source"] != source or job["started_at"] < since or job["status"] != "completed":
            continue
        if source == "hackrf-native":
            health = job.get("final_receiver_health")
            if (
                not health
                or health["dropped_samples"]
                or health["invalid_transfers"]
                or job.get("sample_discontinuities")
            ):
                continue
        for w in job.get("windows", []):
            if w["outcome"] != "decoded_candidate":
                continue
            seen = set()
            for fields in w["candidate_fields"]:
                key = (
                    str(fields["model"]),
                    str(fields.get("id", "")),
                    str(fields.get("channel", "")),
                )
                if any(
                    wanted is not None and wanted != actual
                    for wanted, actual in zip((model, sensor_id, channel), key, strict=True)
                ):
                    continue
                value = fields.get(metric)
                if type(value) not in (int, float) or (key, value) in seen:
                    continue
                seen.add((key, value))
                series[key].append(
                    dict(
                        value=value,
                        run_id=job["run_id"],
                        mic=fields.get("mic"),
                        timestamp=job.get("host_utc_anchor", job["started_at"])
                        + w["start_offset_seconds"],
                        frequency_hz=w.get("frequency_hz", job.get("frequency_hz")),
                    )
                )
    for values in series.values():
        values.sort(key=lambda r: r["timestamp"])
    return series


def _trend(points: list[Record]) -> str:
    start, end = points[0]["timestamp"], points[-1]["timestamp"]
    values = [p["value"] for p in points]
    low, high = min(values), max(values)
    plots = []
    for p in points:
        x = 95 + 850 * ((p["timestamp"] - start) / (end - start) if end > start else 0.5)
        y = 35 + 165 * ((high - p["value"]) / (high - low) if high > low else 0.5)
        plots.append(
            f'<circle cx="{x}" cy="{y}" r="5" fill="#68efce"><title>'
            f"{_stamp(p['timestamp'])} UTC · {p['value']}</title></circle>"
        )
    return f"""<svg viewBox="0 0 1010 250" role="img" aria-label="Candidate readings over time">
<path d="M95 20v190h850 M95 117h850 M95 30h850" fill="none" stroke="#283849"/>
<g
fill="#bccce1" font-size="13"><text x="80" y="38" text-anchor="end">{high:g}</text>
<text x="80" y="205" text-anchor="end">{low:g}</text>
<text x="95" y="237">{_stamp(start)}</text>
<text x="945" y="237" text-anchor="end">{_stamp(end)}</text></g>{"".join(plots)}</svg>"""


def register_radio_history(
    register: Callable[..., Any], repo: ObservationRepository, probe: DecodeProbe
) -> None:
    @register
    def get_environment_memory(
        start_freq_hz: int = 433_050_000,
        end_freq_hz: int = 434_790_000,
        target_hz: int | None = None,
        lookback_hours: float = 168,
        source: ReceiverSource = "hackrf-native",
        limit: int = 5,
    ) -> Record:
        """Read retained RF patterns without tuning. Returns up to eight measured groups.

        Use target_hz for a specific ±5 kHz neighborhood within the requested band.
        Compare sessions, timing support, missed intervals and usable exposure.
        No device identity implied. To test a pattern on new samples use
        start_signal_investigation only when the user asks for new reception.
        """
        return environment_memory(
            repo,
            probe.recent(),
            source,
            start_freq_hz,
            end_freq_hz,
            target_hz=target_hz,
            lookback_hours=lookback_hours,
            limit=limit,
        )

    @register
    def get_signal_history(
        start_freq_hz: int,
        end_freq_hz: int,
        lookback_hours: float = 168,
        source: ReceiverSource = "hackrf-native",
        limit: int = 12,
    ) -> Record:
        """Find recurring activity over up to 7 days. Link the local report_path for a
        frequency/session heatmap, interval histograms and calendar. Includes finished
        monitoring, watches, healthy sweep dwells and probe summaries. Treat 25 kHz
        groups as activity only. Use compare_native_sweeps for like-for-like changes."""
        return activity_report(
            repo, probe.recent(), start_freq_hz, end_freq_hz, lookback_hours, source, limit
        )

    @register
    def get_sensor_history(
        metric: Metric = "temperature_C",
        source: ReceiverSource = "hackrf-native",
        lookback_hours: float = 72,
        model: str | None = None,
        sensor_id: str | None = None,
        channel: str | None = None,
    ) -> Record:
        """Plot candidate readings by model, ID and channel from completed rtl_433 jobs.
        Up to 30 days within retained jobs. Keep simulated fixtures separate. Sensor IDs
        may collide. Times refer to decoder windows, not exact transmission times."""
        number(lookback_hours, "lookback_hours", 0.01, 720)
        now = repo.clock()
        series = readings(
            probe.recent(), metric, source, now - lookback_hours * 3600, model, sensor_id, channel
        )
        result: Record = dict(
            source=source,
            metric=metric,
            lookback_hours=lookback_hours,
            matching_series=len(series),
            series=[],
            status="candidate_readings" if series else "no_retained_readings",
        )
        if not series:
            return result
        charts = []
        latest = sorted(series.items(), key=lambda item: item[1][-1]["timestamp"], reverse=True)
        for (name, sid, ch), points in latest[:8]:
            last = points[-1]
            result["series"].append(
                dict(
                    model=name,
                    id=sid,
                    channel=ch,
                    count=len(points),
                    latest=last,
                    recent=points[-5:],
                )
            )
            title = escape(f"{name} · ID {sid or 'unknown'} · Channel {ch or 'unknown'}")
            charts.append(
                f'<section class="panel"><h2>{title}</h2>'
                f"<p>Latest {last['value']:g} · {len(points)} candidate readings · "
                f"Last 256 points shown · UTC</p>{_trend(points[-256:])}</section>"
            )
        session = dict(
            source="recorded_hackrf" if source == "hackrf-native" else "simulated",
            status="history",
            started_at=latest[0][1][-1]["timestamp"],
            run_id=latest[0][1][-1]["run_id"],
        )
        content = page(
            metric.replace("_", " "),
            "Sensor candidates",
            session,
            {
                "Lookback": f"{lookback_hours:g} h",
                "Series": str(len(series)),
                "Shown": str(len(charts)),
                "Engine": "rtl_433",
            },
            "".join(charts),
            warning="Unverified candidates grouped by reported model, ID and channel. "
            "Gaps between measurements are unobserved. Times mark window starts.",
        )
        result["report_path"] = save_report(
            repo.path.parent / "history-reports", "sensors", content
        )
        return result
