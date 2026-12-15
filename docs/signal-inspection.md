# Signal Inspection and Modulation Evidence

This is an experimental, on-demand narrow-channel inspector, separate from the
validated activity/watch path. It does not change observation.v1 modulation
labels, identify devices, recover symbol timing, or decode payloads.

For a 100-200 kHz multi-component feature, see [wide spectral inspection](wide-inspection.md).

## MCP Workflow

Try a short synthetic inspection first. Use the `run_id` returned by the
first call for the remaining steps.

```text
start_signal_inspection(frequency_hz=303980000, duration_seconds=1,
                        source="simulated", simulated_inspection_kind="fsk")
wait_for_capture(run_id)
get_signal_inspection(run_id)
export_inspection_report(run_id)
```

The default `get_signal_inspection` response includes session health, measured features,
`carrier_estimate_valid`, `modulation_guess` and `decision_reason`. It omits
plot arrays to keep chat concise. Set `include_plot_data=true` when you need
the numeric histograms, densities and traces. For plots, open the local
`report_path` returned by the export tool.

For a live follow-up, check the receiver and select a measured track from
the survey. Use `strongest_track_frequency_hz` from a candidate group because
its `frequency_hz` is a coarse bucket midpoint. Each inspection starts a new
capture with its own timing and receiver health. A frequency match alone cannot
establish that the same device was active.

1. Call `start_signal_inspection` with the measured frequency,
   `source="hackrf-native"`, a 15-second duration and a 20 kHz channel.
   Omit `simulated_inspection_kind`.
2. For a controlled remote test, press the remote while the session is
   running and note the approximate times. The HackRF only receives.
3. Use `wait_for_capture(run_id)` again after a timeout. If it returns
   `stale`, check `get_monitoring_status(run_id)` for a fresh heartbeat.
4. Check the final session status and sample flow before interpreting the
   strongest window. A damaged or incomplete capture can still have a
   diagnostic report. Treat modulation guesses as provisional.

Inspections exclusively reserve the receiver. Cancel with
`stop_monitoring(run_id)`. The inspector accepts durations of 0.1–30 seconds
and bandwidths of 10–40 kHz. The controller uses 8 MS/s and offsets tuning
by 500 kHz to avoid DC. Bluetooth, Wi-Fi, PSK and QAM classification are
outside its scope.

## Simulated Fixtures

`source="simulated"` defaults to a seeded OOK fixture with a +1500 Hz residual
carrier offset. Set `simulated_inspection_kind` to `ook`, `fsk`, `am`, `fm`,
`bpsk`, `carrier` or `noise`. Explicit choices are recorded in the session
settings. Simulation can finish faster than real time and is bounded by the
requested sample duration to within one FFT frame. A fixture exercises a
known synthetic signal even if a preceding sweep used the same frequency.

Generate a local comparison gallery without using the receiver:

```sh
uv run --frozen surf-synthetic-gallery --output-dir .surf/modulation-gallery
```

Open `.surf/modulation-gallery/index.html`. The gallery labels are fixture truth;
SURF guesses are separate and may abstain. The command refuses to overwrite an
existing output directory and processes only bounded Rust aggregate reports.

## What Happens in Rust

```text
bounded native IQ queue
  -> NCO frequency translation to the requested channel
  -> three moving-average anti-alias stages and decimation (~250 ksample/s)
  -> 257-tap Blackman-windowed low-pass FIR and decimation by two
  -> 32,768-sample rolling window, half-window overlap
  -> strongest-average-power examined window
  -> carrier estimate, conservative features, lossy histograms/traces
  -> one signal_inspection.v4 report
```

The output sample rate is approximately 125-141 ksample/s depending on the input
rate. The longest window is about 262 ms. Filter startup transients are discarded;
window start time accounts for nominal filter group delay. Sample gaps reset the
filter/window; any gap, clipping above 0.1% of input samples, nonfinite samples, or
capture error forces UNKNOWN. Input clipping is measured across the entire input
band, not just the selected channel.

Only one channel is processed per inspection. The rolling IQ window is 256 KiB;
feature-extraction scratch is bounded (roughly 1.8 MiB at maximum window size),
in addition to small filter state and the existing native receiver queue. No raw
IQ file or sample array crosses into Python. CPU cost is confined to explicitly
requested inspection sessions and bounded adaptive-sweep holds. The strongest
window can be an interferer. The inspector does not link it to a particular
activity-track ID.

## Rotation Correction

Translation first removes the known difference between SDR tuning and the target
frequency. A residual offset is estimated from phase differences between adjacent
high-amplitude channel samples. For a two-frequency hypothesis, the midpoint of
the fitted frequency levels is used, preserving their separation. A single
constant-frequency derotation and phase-reference rotation produces the second
density grid. This is not an adaptive carrier-recovery or symbol-timing loop.

The first density plot is already channel-filtered/translated, before *residual*
correction. V2-v4 reports retain 32 x 32 before/after count grids and a third
corrected grid gated to high-amplitude samples. This helps distinguish an on-state
cluster from off-state noise, but is not an ordered IQ trace or a recovered symbol
constellation. Each report also has 64 time bins of amplitude and gated
instantaneous-frequency mean plus 10th/90th-percentile ranges. The ranges can
reveal OOK or FSK structure that coarse means hide; they still average over each
bin and are not decoded symbols. Old v1 reports remain readable at 16 x 16 and
32 time bins. A noisy, drifting, hopping, or phase-modulated signal may remain
smeared. An invalid carrier estimate makes the corrected plot only a mathematical
recentering. A stationary point can be an unmodulated carrier; it is not proof of
a modulation type. Absolute carrier phase is arbitrary.

## Classification Boundaries

- OOK_LIKE requires repeated stable envelope transitions, strong on/off separation,
  mostly two-level envelope occupancy, and stable on-state instantaneous frequency.
  One carrier burst turning on/off is intentionally insufficient.
- FSK_LIKE requires relatively stable amplitude, two well-separated frequency
  levels with low within-cluster error, substantial occupancy of both levels,
  and repeated stable transitions. Seeing two spectral peaks is insufficient.
- AM_LIKE requires a smoothly varying envelope with a concentrated periodic
  component between 100 and 5000 Hz and a stable carrier. It is a provisional
  amplitude-modulation family guess, not proof of a broadcast standard or payload.
  A single level change or gradual fade should not qualify.
- FM_LIKE requires relatively stable amplitude, substantial continuous
  instantaneous-frequency variation, poor two-level frequency fit, and repeated
  frequency movement. It does not identify a voice service, speech, or protocol;
  a short voice pause may still be UNKNOWN. A false FM-like result remains possible
  until checked against controlled hardware.
- UNKNOWN is expected for weak evidence, insufficient samples, channel-edge
  activity, noise, overlapping signals, unsupported modulations, or damaged input.
- Thresholds are hand-tuned synthetic-test heuristics, not a trained classifier
  or calibrated probability. Some untested modulations/interference can mimic the
  features. Positive live claims still need controlled validation.

`channel_rms_dbfs` measures filtered-window mean-square power, not the peak-bin
power used by observation/watch thresholds, calibrated dBm, or physical energy.
Frequency moments use amplitude-gated samples; low-amplitude phase is unreliable.
V2-v4 trace arrays have 64 aggregates across the selected window, so fast symbol
transitions can disappear in the displayed traces even when detected internally.
Histograms clamp outlying values into the edge bins. There is no payload decoding.

## Storage and Plots

Python accepts only the exact versioned aggregate schema, fixed array sizes, bounded finite
numbers, consistent counts/timing, and matching capture/source/tuning settings.
The [observation database](observation-service.md#memory-and-disk-bounds)
stores one immutable report per inspection within its default 7-day,
100-capture and 64 MiB limits. Each input line remains capped at 16 KiB.
Duplicate reports fail collection. V1–v3 reports remain readable.

In a fresh chat, call `list_recent_inspections(source="hackrf-native",
finished_only=true)` or use `source="simulated"` for fixtures. Choose the
run by `kind`, frequency, time and status. `export_inspection_report(run_id)`
saves a standalone HTML file in `inspection-reports/` beside the observation
database. It requires a finished session with a retained report. The same
tool exports an interactive waterfall for [wide v4 inspections](wide-inspection.md)
with usable FFT frames. Viewing a report never starts reception.

For a narrow inspection, the command line also accepts an explicit filename.

```sh
uv run --frozen surf-inspection-report RUN_ID --output inspection.html
```

The narrow plots use SVG. V2–v4 include before/after/on-state densities,
amplitude and frequency distributions, and traces with 10th–90th percentile
ranges. The command refuses to overwrite a file. MCP exports reuse the same
path for identical content. Exported files survive database pruning.

## Verification and Remaining Work

Synthetic tests cover rotation correction, OOK/FSK under offsets/noise, nearby
carrier filtering, AM-like periodicity, FM-like frequency variation, and abstention
on single bursts, a one-time amplitude step, fading, BPSK, two overlapping tones,
noise, clipping, edge-of-channel signals, gaps, and invalid samples. Protocol tests
exercise actual Rust output through collector/storage/MCP and schema validation.
These tests are not an RF-lab characterization or a long-duration hardware soak.

Next: validate controlled live remote captures, characterize classifier errors and
filter rejection across more conditions, then consider carrier/timing recovery
for additional modulation families. FCC filing lookup remains a separate reference
enrichment task; a filing must not supply the measured modulation label.
