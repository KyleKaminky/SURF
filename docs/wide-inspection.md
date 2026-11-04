# Wide Spectral Inspection

`start_wide_inspection` is a receive-only fixed-tuning follow-up for a spectral
feature wider than the 10-40 kHz modulation inspector. It examines a 100-200 kHz
span for 1-300 seconds and returns only bounded metadata. Raw IQ stays in Rust.

```text
start_wide_inspection(frequency_hz=445515000, span_hz=200000,
                      duration_seconds=120, source="hackrf-native")
get_monitoring_status(run_id)
get_wide_inspection(run_id)
get_signal_episodes(run_id)
```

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
Stored version 1/2 reports remain readable. Version 2 lacks per-window frame
evidence, so `get_signal_episodes` retains coarse timing and run-level peak
provenance for those reports. See [signal episodes](signal-episodes.md).

`classification` is always `NOT_ATTEMPTED`. This tool deliberately does not
apply narrowband OOK/FSK/AM/FM heuristics to a multi-component spectrum.
Use `valid`, the receiver summary, and any sample-gap or clipping counts before
interpreting the result. Synthetic mode emits a known three-line fixture for
pipeline testing and is never live RF evidence. The adaptive sweep still uses
the separate narrow 40 kHz inspector during holds; it does not automatically
start this fixed-tuning capture.
