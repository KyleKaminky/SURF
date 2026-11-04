# Native Sweeps

The native sweep is the bounded discovery path for a single HackRF. It does not
decode packets, identify transmitters, or classify modulation. It uses the direct
Rust/libhackrf receiver, not the older Python `start_survey`/`hackrf_transfer`
runner. Raw IQ never leaves Rust and is never written to disk.

## MCP Workflow

```text
start_native_sweep(start_freq_hz=300000000, end_freq_hz=450000000,
                   duration_seconds=1200, dwell_seconds=2,
                   source="hackrf-native", sample_rate_hz=8000000)
get_native_sweep_status(run_id)
get_native_sweep_results(run_id)
list_native_sweep_dwells(run_id, limit=20, offset=0)
stop_native_sweep(run_id)
```

One receiver owns the hardware exclusively; a watch, inspection, fixed monitor,
or another sweep cannot run concurrently. The range must be within 1 MHz-6 GHz
and at least 500 kHz wide. Duration is 1-1800 seconds; dwell is 1-10 seconds.
The controller supports 8 or 20 MS/s for sweeps; 8 MS/s is the default. It
uses a 2048-point FFT at 8 MS/s and a 4096-point FFT at 20 MS/s to keep bin
widths reasonably close. The planner accepts at most 256 centers. At 20 MS/s,
USB and host processing load are substantially higher, so check dropped
samples, discontinuities, and healthy dwell coverage before comparing runs.
Keep antenna position, gain, range, dwell, and duration unchanged for a
sample-rate comparison. Different rates can also move receiver-associated
artifacts, so a changed candidate list alone does not prove an RF change.
An insufficient duration may cover only part of the range. `source="simulated"`
is a synthetic test, not evidence of live RF.

The controller returns a `run_id` immediately. Poll until `completed`,
`cancelled`, or `failed`; a momentary `stale` status is not terminal. The same
run ID can be queried later within observation retention. On cancellation or
failure, already completed healthy dwells remain visible, but the session
status must be reported with them.

## Controlled 8 vs 20 MS/s Demo

Connect the antenna and leave its position and receiver gain unchanged. With
the MCP server available in a chat client, request two sequential sweeps:

```text
Survey 300-450 MHz for 5 minutes at 8 MS/s with 2-second dwells. Wait for
completion, then report observed candidate frequencies, timing, relative
power, healthy coverage, and receiver health. Keep the run ID.

Repeat the same survey at 20 MS/s. Compare the two runs, including their
sample rates, FFT sizes, planned centers, healthy dwell counts, dropped samples,
discontinuities, and invalid transfers. Do not call an unobserved frequency
silent or infer device identity from a candidate bin.
```

These are separate time windows, not a simultaneous measurement. Candidate
counts are not directly comparable: the two rates have different tuning plans,
visit opportunities, and FFT bin widths. For a stronger check, repeat the pair
in reverse order. Use the healthiest configuration for a public demo, then ask
"What signals do you see in 300-450 MHz?" with a fresh sweep. Synthetic runs
are useful for checking plumbing but must not be presented as live RF evidence.

## Tuning and Coverage

Rust plans overlapping centers so every requested frequency can be observed
away from each center's 50 kHz DC exclusion and 200 kHz filter-edge guard.
It stops and starts the direct native receiver at each tuning, discards about
50 ms of initial samples for settling, analyzes the remaining frames, and
repeats the plan until the deadline. This is **time-shared**, not simultaneous
or continuous coverage. Slow startup, cancellation, or errors can leave some
centers unvisited. The exact per-dwell sequence and timing are retained.

Each `surf.sweep_dwell.v1` record contains the center, usable range, DC guard,
time bounds, processed sample count, receiver health, and at most eight strongest
confirmed signal tracks. The FFT tracker can distinguish multiple regions per
frame, but nearby peaks or a wide burst can still become multiple tracks.
Only dwell records with at least 75% of the requested sample-time, no host
queue drops, no sample discontinuities, and no invalid transfers count toward
`covered_fraction_ever`. That fraction is the union of frequencies visited in
**healthy** dwells at least once; it is never a claim of continuous coverage or
silence. Host drop accounting does not measure every possible RF/front-end loss.

Candidate groups in `get_native_sweep_results` are 50 kHz frequency buckets,
not devices. The result caps output at 50 groups, while
`list_native_sweep_dwells` pages up to 50 records at a time. All sweep modulation
fields are `UNKNOWN`. A promising narrow signal can be followed with
`start_signal_inspection`; doing so uses the receiver exclusively and pauses
any sweep. The current inspector accepts only a 10-40 kHz channel for at most
30 seconds and evaluates its strongest short window. Broad or hopping signals
need another analysis method; do not force them into OOK/FSK labels.

## Storage and Failure Behavior

The collector accepts only exact schema fields and finite, bounded numbers.
Each JSON line is limited to 16 KiB. Rust caps the active track table at 64,
retained candidates at eight per dwell, planned centers at 256, and output at
1800 dwells per run. The observation database caps retained dwell rows at 5000,
capture history at 100 by default, age at one day, and its main file at 64 MiB.
Pruning counts are visible in `get_observation_storage_status`. Exported or
external legacy survey databases have separate policies.

Malformed output, missing completed-run dwell records, mismatched sample counts,
receiver errors, or incomplete output mark the capture failed. A completed
session with zero healthy dwells is not evidence of RF quiet. Power is peak-bin
dBFS, not calibrated dBm. The old `start_survey` tool remains for compatibility
but is not the recommended long-running discovery path; it stores frame events
without this bounded dwell contract.
