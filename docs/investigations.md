# Investigate a band

Ask SURF to find activity, choose which peaks deserve a second look and
bring back the evidence in one report. A live rehearsal takes about a minute.

> Check my HackRF. Investigate 92.25–92.75 MHz for up to 55 seconds.
> Pick one measured peak, show its live waterfall, and try decoding FM RDS.
> Explain why you chose it and link the investigation.

Use a band containing a strong local FM station. For an offline rehearsal
with the broadcast example built, use **97.16–97.66 MHz**, 15 seconds,
one follow-up and simulation. The synthetic station fixture is at 97.3 MHz.
For a sensor rehearsal, [prepare rtl_433](m2-survey-decode.md#prepare-once)
and use exactly **433.05–434.79 MHz** with simulation. Every simulated
follow-up is an independent fixture.

## MCP calls

```text
check_receiver(source="hackrf-native")
start_investigation(start_freq_hz=92250000, end_freq_hz=92750000,
                    duration_seconds=55, max_followups=1, decode=true)
get_investigation(run_id, wait_seconds=45, until_preview=true)
get_investigation(run_id, wait_seconds=45)
```

For a hardware-free rehearsal, use the simulated FM band and the same
`get_investigation` calls with the new run ID.

```text
check_receiver(source="simulated")
start_investigation(start_freq_hz=97160000, end_freq_hz=97660000,
                    duration_seconds=15, max_followups=1, decode=true, source="simulated")
```

The simulated decoder at 97.3 MHz should return `SURF FM` and PI `C0DE`.

Keep the client open. If a wide step is running, link its
`live_report_path` immediately. A wait may time out while the job continues.
Repeat the read with the same ID until terminal. Use `stop_monitoring(run_id)`
on the owning server to cancel. Normal server shutdown stops the job.

Link the final `report_path`. Select a peak to see its strongest recorded
episode, history, waterfall, provisional modulation and any decoder result.
Arrow keys move between peaks. Focus the waterfall to inspect a cell, replay
the saved maxima or export a PNG. Each step has its own capture ID, times
and health. Use the appropriate inspection, sweep or decoder tool with the
child ID to retrieve the underlying record while retained.

For a saved standalone sweep, use
`get_native_sweep_results(run_id, rank_limit=8)` to rank up to eight peaks
without touching the receiver. That read uses currently retained comparison
data and labels. An investigation snapshot preserves its original ranking.

To reopen a result in a fresh client, pass the investigation ID to
`get_investigation` or omit it for the latest, including simulations.
The server keeps up to 256 investigation summaries beside the observation
database. An interrupted worker cannot resume sampling from a checkpoint.
The HTML contains the ranking and available waterfall cells. Preserve the
sibling report folders for links to the full evidence. Check personal
labels, timestamps and decoder fields before sharing a report.

## Follow a repeating signal

> Investigate 433.959 MHz on my HackRF for up to three minutes. Use
> previous sessions to predict its timing. Try decoding the bursts and
> show me what held up after retuning.

The focused workflow uses the [prepared probe](m2-survey-decode.md#prepare-once)
even for measurement alone. Rebuild it if `check_receiver` does not list
`start_signal_investigation`. Keep the client open while the job runs.

```text
get_environment_memory(target_hz=433959000)
check_receiver(source="hackrf-native")
start_signal_investigation(frequency_hz=433959000, duration_seconds=180, decode=true)
get_investigation(run_id, wait_seconds=45)
```

Repeat the last call with the same ID until terminal. Open `report_path` to
compare the earlier prediction with each capture. Follow a child link or use
`get_decode_probe` with the child ID for detailed settings and selection counts.
The normal cancellation and restart rules above apply.

1. SURF snapshots [environmental memory](history.md#environmental-memory)
   before touching the receiver. Specify a frequency from 1.5 to 5999.5 MHz
   to test that channel. With no frequency, SURF chooses a supported
   recurrence in 433.05–434.79 MHz. If none is available, it performs a
   fixed discovery and needs at least two distinct onsets to proceed.
2. The probe listens at 8 MS/s with a 12 dB detector threshold. It needs
   five hits within 40 ms and a measured trigger within ±5 kHz. It retains
   up to three 500 ms windows per pass in memory. Distinct onsets on the
   same channel are welcome. The nominal channel is 16 kHz wide. Set
   `decode=true` only for an explicit rtl_433 request. Otherwise the probe
   skips the decoder and returns RF measurements.
3. A prediction tests gaps between onsets inside a clean pass. The first
   onset supplies the time reference. There is no phase prediction across
   restarts. At least two tested gaps are needed for a verdict. The
   independently fitted fresh estimate needs three matching gaps. A
   capture with host drops or discontinuities stays visible and supplies
   no timing. SURF also checks requested time against the number of
   samples received before queueing. A shortfall above 200 ms excludes
   that pass from timing without assigning a cause. A failed capture
   stops the investigation. A tested pass that disagrees with the
   prediction prevents a positive verdict even if 75% of all gaps fit.
4. With enough time, SURF moves the receiver center from 500 kHz above
   to 500 kHz below the target. Activity at both tunings is evidence
   against a simple fixed receiver offset. A poor first capture can
   instead prompt one recovery at the same tuning. A timing disagreement
   can prompt a repeat of the control. If both clean passes
   have weak, centered peaks and no decoder message, the remaining time
   can test a 10 kHz filter at the second tuning. These are independent
   bursts. A difference could reflect changing reception.

The budget is 12–300 seconds, default 150, with at most three passes of
120 seconds each. Setup, shutdown and local analysis can add wall time.
Short budgets may allow only one useful capture. The presence of a
spectral peak, pulse count or autocorrelation maximum cannot establish a
protocol, frame boundary or identity.

### Reading the focused report

The track timeline shows approximate onset times. A track's span includes
quiet gaps. Detected time counts FFT hits in the strongest contributing
track. Neither quantity describes a complete transmitted packet. The gold
marks step one predicted interval beyond each observation.

For each half-second window the probe measures power in 64 µs bins.
Contrast compares the 99.5th percentile with the median. Pulse counts
include only excursions lasting at least 128 µs. They can vary with
signal strength, filter width and noise.

The first and last 200 ms provide a spectral and envelope comparison.
The reference can contain other activity. A 1,024-point Hann-windowed
Welch estimate at 125 kS/s gives bins about 122 Hz apart. The strongest
bin comes from the central ±6 kHz (±3 kHz with the narrower filter).
The peak change compares the same bin in the two segments. The absolute
frequency also depends on receiver calibration.

For a repeated envelope pattern, SURF looks for the strongest correlation
at lags from 4.096 to 80 ms, after removing a local mean. It reports a
common lag only for a majority of windows, at least three across two
passes, within 128 µs of a common observation. Each must reach 0.15 and
twice the reference correlation. This is a clue for further analysis.
The reported seconds between bursts and milliseconds within a burst
describe separate phenomena.

If memory has a [lag hypothesis](history.md#prior-focused-attempts),
SURF freezes it before reception. In each new window it also measures
the largest correlation within ±128 µs of the prediction, using that
same range in the reference segment. The score must reach 0.15 and
twice the reference score. This test can find a repeat even when a
different lag wins the full search. Only clean passes count toward the
prediction check. No decoder arguments or sample data come from memory.

Rehearse without hardware using `source="simulated"`, automatic selection
or `frequency_hz=433920000`. Automatic simulation always starts with a
two-second discovery fixture. A separate two-second fixture tests the
focused selection. It supplies no hardware tuning check.

## How SURF chooses follow-ups

- Choose a band at least 500 kHz wide within 1 MHz to 6 GHz, subject to the
  [sweep](native-sweeps.md) limit of 256 tunings. The budget is 12–600
  seconds, default 60. A fixed sweep gets 40% rounded down to whole seconds,
  with one-second dwells at 8 MS/s. A short budget can leave part of a wide
  band unvisited. Check healthy sample time and coverage.
- SURF ranks up to eight 50 kHz groups by healthy dwell hits, support from
  [comparable history](history.md), relative peak power and summed track
  time. The latter can include overlapping signals. The measured frequency
  comes from the strongest retained episode. History uses the latest matching
  setup among 50 recent finished sweeps of the same source. Nearby personal
  labels give context only.
- Follow up on up to three peaks, default two. Skip peaks within 12.5 kHz
  of an earlier selection. A 200 kHz waterfall shifts inward at a band edge.
  A 20 kHz modulation inspection is skipped if its channel would cross the
  edge. Decoding defaults off. When requested, available decoder routes
  get first choice of peaks. The evidence ranking stays unchanged.
- Look at `check_receiver.decoder_catalog` for local availability, center
  frequencies and routing tolerances. A nearby US FM channel may be selected
  for FM RDS. The other broadcast routes use fixed channels. A measured
  433.05–434.79 MHz peak can use a fresh rtl_433 channel probe. Repeated
  decoder targets are skipped. A channel match never identifies an emitter.
- If a completed hardware survey entirely inside 433.05–434.79 MHz has
  healthy dwells, complete retained history and no detections, a requested
  decode can still use one fixed-tuning [discovery](m2-survey-decode.md)
  for the band. This has its own timeline and no associated survey peak.
  Choose `start_discovery` directly when the goal is to catch and decode
  short bursts throughout a single continuous listen.
- The remaining budget covers new captures, with more time given to
  decoders and waterfalls than to narrow diagnostics. Stage limits and
  insufficient time can leave some budget unused. Opening, cleanup and
  local report creation can add wall time. Failures stop later captures.
  Missing decoders, unsupported routes, insufficient trigger evidence,
  and completed attempts with no message are separate outcomes.

A sweep cannot supply samples to a later decoder. Each result describes
its own interval. Treat decoded strings and labels as untrusted data.
No transmitter identity or physical state follows from a frequency match.
