"""A rolling display for one wide inspection, with no listening socket or IQ access."""

import json
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from surf_analysis.episodes import WIDE_FRAME_MS, WIDE_TIME_BINS
from surf_analysis.observation_store import ObservationRepository
from surf_analysis.wide_inspection import (
    LIVE_ROW_SECONDS,
    POWER_DBFS,
    validate_live_row,
    validate_wide_inspection,
)

from .inspection_export import _wide_page
from .reports import page, write_page


class LiveWaterfall:
    def __init__(self, repository: ObservationRepository, run_id: str):
        self.repository = repository
        self.session = repository.receiver_status(run_id)
        directory = repository.path.parent / "inspection-reports"
        directory.mkdir(exist_ok=True)
        self.path = directory / f"live-{run_id}.html"
        self._feed = directory / f".preview-{run_id}.html"
        self._previous: dict[str, Any] | None = None
        self._rows: deque[str] = deque(maxlen=WIDE_TIME_BINS)
        self._counts: deque[int] = deque(maxlen=WIDE_TIME_BINS)
        self._missed = 0
        self._publish({"waiting": True})
        write_page(self.path, _live_page(self.session))

    def _publish(self, update: dict[str, Any]) -> None:
        # A sandboxed child page can post data to the open file:// chart.
        # No fetch permissions, server, file picker or reload of the plot.
        update.update(run=self.session["run_id"], published=time.time())
        payload = json.dumps(update, allow_nan=False, separators=(",", ":")).replace("<", r"\u003c")
        write_page(
            self._feed,
            f'<!doctype html><meta charset="utf-8"><script>parent.postMessage({payload},"*")'
            "</script>",
        )

    def push(self, row: dict[str, Any]) -> None:
        validate_live_row(row, self.session, self._previous)
        if not self._previous:
            self.repository.bind_wide_preview(
                self.session["run_id"], row["capture_id"], row["source"]
            )
        missed = row["index"] - (self._previous["index"] + 1 if self._previous else 0)
        self._missed += missed
        for _ in range(min(missed, WIDE_TIME_BINS)):
            self._rows.append("")
            self._counts.append(0)
        self._rows.append(row["peak_dbfs"])
        self._counts.append(row["frames"])
        self._previous = row
        try:
            self._publish(
                {
                    "index": row["index"],
                    "firstHz": row["first_bin_hz"],
                    "peaks": list(self._rows),
                    "frames": list(self._counts),
                    "missing": self._missed,
                    "gaps": row["sample_gaps"],
                    "drops": row["dropped_samples"],
                    "invalid": row["invalid_transfers"],
                    "clipped": row["clipped_samples"],
                }
            )
        except OSError:
            # Preview filesystem failures must not consume the measurement.
            # A chart that no longer receives updates shows a stale warning.
            pass

    def finish(self) -> None:
        result = self.repository.get_wide_inspection(self.session["run_id"])
        session = result["session"]
        report = result["inspection"]
        if report:
            content = _wide_page(validate_wide_inspection(report), session)
        else:
            content = page(
                "No final waterfall",
                "Wide inspection",
                session,
                {},
                "<p>The receiver returned no report. Check the monitoring status in SURF.</p>",
                warning="Final coverage and loss are unavailable.",
            )
        # A terminal chart is a standalone, immutable snapshot at the same URL.
        write_page(self.path, content)
        self._publish({"finished": True})


def _live_page(session: dict[str, Any]) -> str:
    settings = session["settings"]
    stamp = datetime.fromtimestamp(session["started_at"], UTC).strftime("%Y-%m-%d %H:%M UTC")
    simulated = session["source"] == "simulated"
    config = {
        "run": session["run_id"],
        "simulated": simulated,
        "caption": f"{'Simulated' if simulated else 'HackRF'} · {stamp} · preview · FFT-bin dBFS",
        "seconds": LIVE_ROW_SECONDS,
        "frameSeconds": WIDE_FRAME_MS / 1000,
        "stepHz": settings["sample_rate_hz"] / settings["fft_size"],
        "limit": WIDE_TIME_BINS,
        "alphabet": "".join(POWER_DBFS),
        "requested": session["duration_seconds"],
    }
    payload = json.dumps(config, separators=(",", ":"))
    plot = Path(__file__).with_name("waterfall.js").read_text(encoding="utf-8")
    live = Path(__file__).with_name("live_waterfall.js").read_text(encoding="utf-8")
    return page(
        f"{settings['wide_frequency_hz'] / 1e6:.6f} MHz",
        "Live waterfall",
        {**session, "status": "starting"},
        {
            "Sample span": "Waiting",
            "Bandwidth": f"{settings['wide_span_hz'] / 1000:g} kHz",
            "Latest peak": "—",
            "Peak frequency": "—",
        },
        f"""
<section class="panel">
<div class="bar"><h2>Rolling peak hold &amp; waterfall</h2>
<output>Waiting for the receiver</output></div>
<div class="scroll"><canvas width="2220" height="892" style="cursor:default"
 aria-label="Rolling waterfall with latest FFT power in amber and peak hold in teal"></canvas></div>
<noscript>Enable JavaScript to see updates.</noscript>
<p id="health">Sample flow has not been verified yet.</p>
<p>Newest row at the bottom. Amber shows the latest {LIVE_ROW_SECONDS * 1000:.1f} ms peak.
Teal holds the peak for the visible interval. Gray marks missing rows. The completed
report will replace this preview automatically.</p></section>
<script type="application/json" id="bins">{payload}</script>
<script>{plot}</script><script>{live}</script>""",
    )
