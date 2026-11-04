# Signal Inspection and Modulation Evidence

This is an experimental, on-demand narrow-channel inspector, separate from the
validated activity/watch path. It does not change observation.v1 modulation
labels, identify devices, recover symbol timing, or decode payloads.

For a 100-200 kHz multi-component feature, see [wide spectral inspection](wide-inspection.md).

## MCP Workflow

1. Call `start_signal_inspection(frequency_hz=303980000, duration_seconds=15,
   channel_bandwidth_hz=20000, source="hackrf-native")`.
2. After the returned session is running, transmit several deliberate remote
   presses within the capture period. Inspecting is receive-only on the HackRF.
3. Poll `get_monitoring_status(run_id)` until terminal, then call
   `get_signal_inspection(run_id)`.
4. Inspect session health, `carrier_estimate_valid`, `decision_reason`, and the
   measured features. Treat OOK_LIKE/FSK_LIKE/AM_LIKE/FM_LIKE as provisional evidence, not truth.

The controller uses the shared receiver lease; monitoring, surveys, watches, and
inspection cannot run concurrently. Existing `stop_monitoring(run_id)` cancels
inspection too. Duration is limited to 0.1-30 seconds, bandwidth to 10-40 kHz.
Tuning is offset by 500 kHz from the requested channel to avoid DC. Default input
rate is 8 MS/s. Narrowband signals outside these limits are not supported by this
first inspector; this is not a Bluetooth, Wi-Fi, PSK, or QAM classifier.

Use `source="simulated"` for a known, seeded OOK fixture with a +1500 Hz residual
carrier offset. Set `simulated_inspection_kind` to `ook`, `fsk`, `am`, `fm`, `bpsk`,
`carrier`, or `noise` for other known-truth fixtures. This option is rejected for
hardware and recorded in the session settings. Synthetic results are not live RF
evidence. The existing event/observation simulation is unchanged.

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
window can be an interferer; this
selection is not a guarantee that the desired device was captured. It is not
linked to a particular activity-track ID.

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
One immutable report per session is stored in the existing observation database,
subject to its capture-count/age limits and 64 MiB main-database budget. Each input
line remains capped at 16 KiB. Duplicate reports fail collection. V1-v3 inspection
reports remain readable; observation and watch schemas remain unchanged.

After obtaining a run_id, export a standalone report (no new RF capture):

```sh
uv run --frozen surf-inspection-report RUN_ID --output inspection.html
```

This renders only validated aggregates to SVG inside a self-contained HTML file.
V2-v4 include before/after/on-state densities, amplitude/frequency distributions,
and quantile-banded traces. Export refuses to overwrite a file. Exports are explicit user artifacts,
outside automatic database retention; they are never generated continuously.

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
