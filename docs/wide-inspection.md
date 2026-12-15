# Wide Spectral Inspection

`start_wide_inspection` is a receive-only fixed-tuning follow-up for a spectral
feature wider than the 10-40 kHz modulation inspector. It examines a 100-200 kHz
span for 1-300 seconds and returns only bounded metadata. Raw IQ stays in Rust.

```text
start_wide_inspection(frequency_hz=445515000, span_hz=200000,
                      duration_seconds=120, source="hackrf-native")
get_monitoring_status(run_id)
get_wide_inspection(run_id)
export_inspection_report(run_id)
get_signal_episodes(run_id)
```

For a repeatable demo, set `source="simulated"` and `duration_seconds=3`.
Wait for completion and open the exported HTML. Three synthetic lines at the
requested frequency and approximately 39 kHz to either side turn on for the
first half of each second of sample time. The simulator can finish faster
than real time. A slow host can collect fewer frames before the wall deadline.

## See the waterfall during reception

> Use my HackRF to show me a live waterfall at 97.3 MHz for 30 seconds.
> Give me the link as soon as the session starts, then check final health.

Set `live=true` on `start_wide_inspection`. Open the returned
`live_report_path` immediately in a local browser with JavaScript enabled.
Keep the MCP connection open. The display waits for the first measured row
before reporting reception. `get_monitoring_status` sets
`sample_flow_verified` on the first validated row. Use `wait_for_capture` to
follow the session or `stop_monitoring` to end it early. For a rehearsal,
use `source="simulated"`, `live=true` and 10 seconds at 433.92 MHz. The
live simulator paces its samples against the wall clock.

Each preview row holds the maximum power per bin over 256 FFTs (131.072 ms).
The bottom row is newest. Amber traces that row and teal shows peak hold
over the visible 8.39 seconds. Blank space precedes the first sample. A gray
row had no preview data. Check sample gaps and host drops separately. An
amber tick marks a partially sampled row. Updates older than three seconds
are stale. With `--live-waterfall`, Rust writes each
[preview record](../schemas/waterfall_row.v1.schema.json) in a single
nonblocking pipe write of at most 512 bytes. A slow consumer can miss preview
rows without changing the independently accumulated final grid.

The browser reads one hidden, same-directory HTML file through a sandboxed
frame. No web server or network access is needed. SURF replaces that file
atomically with at most 64 rows while the capture runs. After shutdown it
contains only a completion marker. The main file becomes a standalone final
report with replay and PNG export. If updates stop, check receiver status
and use `export_inspection_report` for a retained result. Only the final
inspection enters SQLite. The preview and report files remain on disk until
removed.

## Reading the waterfall

New fixed wide inspections retain a [v4 waterfall](../schemas/wide_inspection.v4.schema.json).
Each cell holds the maximum Hann-windowed FFT-bin power measured during a
time interval, including bins below the detection threshold. A bright cell
can come from a single brief peak. It does not establish continuous activity
or identify a transmitter. Compare cells under the same settings and time
resolution. A longer interval gives noise more opportunities to peak.

- Columns increase in absolute frequency. Their centers start at
  `waterfall.first_bin_hz` and advance by `fft_bin_width_hz`.
- Rows increase in sample time from `started_at` in steps of
  `waterfall.row_seconds`. Each FFT contributes to the row containing its
  first sample. The last row ends at `ended_at` and can be shorter.
- `frames_per_row` counts usable FFTs. An empty row means missing evidence.
  A partly observed row only summarizes its received frames. Check the
  session status and report validity before interpreting even a bright peak.

Rust keeps at most 64 rows of peak power in about 33 KiB. It merges adjacent
rows as the capture grows, preserving each bin's peak and summing frame
counts. A busy report can merge rows further to make room for episode details
within the same 16 KiB metadata limit. `waterfall.peak_dbfs` uses one symbol
per bin, rounded to 2 dB steps from −120 to +6 dBFS. The schema defines the
alphabet. In Python, `surf_analysis.wide_inspection.waterfall_rows(report)`
expands a validated report into numeric rows and returns `None` for gaps.
Stored v1–v3 reports remain readable. Their activity counts cannot reconstruct
a waterfall.

## Receiver and component evidence

The receiver is exclusive. By default, the tuner is 500 kHz above the requested
frequency (or below it near the hardware limit), keeping the requested span away
from the HackRF DC point. `tuning_offset_hz` can be set explicitly to a safe
positive or negative offset. Two sequential inspections of the same RF span with
`tuning_offset_hz=500000` and `-500000` can test whether spectral features stay
at the same absolute frequency when the receiver is retuned. This is a diagnostic,
not proof of an external transmitter; the RF environment can change between runs.

At 8 MS/s and FFT size 4096, each frame has 1,953.125 Hz bin spacing
and lasts 0.512 ms. Rust retains up to 600,000 compact frame occupancy masks
and one peak-power scalar per frame (at most 2.4 MB for the scalars) while the
capture runs. It publishes at most five component summaries, ten run-level
pairwise same-frame overlaps, 64 overall activity bins, 64 bins per component,
and 32 bounded episode windows. No per-frame mask, scalar sequence, ordered IQ,
or waveform is exposed to Python or MCP. The result is stored in
SQLite under the existing capture retention and 64 MiB database budget.

Each component records its strongest FFT-bin power, positive-frame count,
cumulative detected time, and first/last observed times. `pairs` reports the
number of frames in which both components appeared and the fraction relative
to the less frequent component. It can support a shared-event hypothesis, but
does not prove one emitter: separate sources can overlap, and a single source
can produce several lines. Frequency estimates are quantized by FFT bins and
power is uncalibrated dBFS. A spectral line needs at least five positive frames
above an 18 dB median-noise contrast to appear as a component. Wide or diffuse
signals can be missed by this line-oriented detector. Each `activity_bins` array
groups detections across the capture; it is not a spectrogram or a decoded message.
Report version 3 adds `episode_windows`. Each window records the first/last
observed active frame, detected frame time, the strongest FFT-bin power anywhere
in the inspected span during that window, component frame hits, and same-frame
pair counts **within** the window. The 64-bin activity threshold still decides
where a window starts and ends; it is not precise burst segmentation. The peak
may come from a line other than the representative component. If the report
would exceed its size budget, trailing windows are omitted and counted.
Version 2 lacks per-window frame
evidence, so `get_signal_episodes` retains coarse timing and run-level peak
provenance for those reports. See [signal episodes](signal-episodes.md).

`classification` is always `NOT_ATTEMPTED`. This tool deliberately does not
apply narrowband OOK/FSK/AM/FM heuristics to a multi-component spectrum.
Use `valid`, the receiver summary, and any sample-gap or clipping counts before
interpreting the result. Synthetic mode emits a known three-line fixture for
pipeline testing and is never live RF evidence. The adaptive sweep still uses
the separate narrow 40 kHz inspector during holds; it does not automatically
start this fixed-tuning capture.
