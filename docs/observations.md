# Signal Observations

`--output observations` enables multi-region FFT detection and bounded Rust signal
tracking. The default `--output events` remains the original `surf.rf_event.v1`
stream for the current Python/MCP ingestion path. Do not pipe observations into
that parser: the new schema requires separate ingestion, not a renamed event.
Use the [bounded observation collector](observation-service.md) for SQLite storage
and the new MCP observation tools.

```sh
cargo run -p surf-rf -- --source simulated --frames 100 --output observations

cargo build --release -p surf-rf
./target/release/surf-rf --source hackrf-native --output observations \
  --center-freq-hz 304500000 --sample-rate-hz 8000000 \
  --burst-threshold-db 18 --duration-seconds 45
```

The second command is receive-only and observes the 304 MHz remote band off-center
to avoid the DC suppression mask. There is no command decoding or replay.

## Confirmation Policy

Observation tracks start tentative. By default, publish a track only after either:

- Three detections within the same gap-bounded track; they need not be consecutive.
- One detected peak at least 30 dB above that frame's estimated median noise floor.

`--observation-min-detections` (default 3) and `--observation-confirm-snr-db`
(default 30) configure these alternatives. Setting the minimum to 1 restores
unfiltered track publication. These are heuristic evidence thresholds, not a
claim that a transmitter or device has been identified. The strong-peak exception
can also retain strong interference or artifacts. Repeated weak blips can still
confirm a track; sideband grouping is not solved by this policy.

Confirmed tracks retain their original first-seen time and all earlier detections.
Tentative tracks emit neither active nor ended records; when closed, they increment
`suppressed_tracks` and `suppressed_detections` in the stderr capture summary.
The summary also includes `confirmed_tracks` and the applied
`observation_confirmation` settings. Suppression is not a finding of noise:
short weak signals, or tracks truncated by capture end/loss, may be filtered.
At 8 MS/s with 2,048-sample frames, three contiguous detections cover 0.768 ms;
this threshold is frame-count based and changes with receiver settings.

The default frame-event output is unchanged. No extra raw data is retained and
the observation record schema is unchanged; only publication policy differs.

## Association Rules

1. Find separate contiguous spectral regions above the noise-relative region floor.
   Each region must contain a peak exceeding the configured detection threshold.
   Keep up to 64 strongest regions per FFT, with omitted-region counts in stderr.
2. Match each candidate to the nearest eligible track's **initial** peak frequency.
   Default tolerance is two FFT bins (7,813 Hz at 8 MS/s with a 2,048-point FFT).
   `--observation-tolerance-hz` overrides it. A fixed anchor prevents a series of
   small frequency changes from chaining together unrelated frequencies.
3. Assign at most one candidate to a given track per frame. Multiple resolved
   peaks in a frame stay separate even when they fall inside the matching tolerance.
   Power is not an association gate: fading and hand movement should not split a track.
4. Bridge at most 150 ms without a detection, measured from the end of the last
   detected frame. `--observation-gap-ms` overrides this (0 to 10,000 ms). Short
   on/off pulses can form one activity; button presses five seconds apart do not.
5. Close immediately across known sample losses or reversed/repeated timestamps.
   Closing because coverage ended does not claim the transmitter stopped.

Bandwidth is summarized, not used to expand the matching gate: a broad or noisy
region must not absorb nearby narrow peaks just because its estimated width grew.
This is deterministic greedy association, not transmitter identification. Signals
closer than FFT resolution, overlapping spectral regions, frequency crossings,
wideband modulation, drift outside the gate, and co-channel devices remain ambiguous.
The FFT-region floor is currently 65% of the configured threshold above the median
noise floor. It is not a calibrated occupied-bandwidth measurement.
A numerical guard also excludes regions more than 120 dB below the frame's
strongest bin, preventing floating-point FFT residue in noiseless inputs from
becoming tracks. This guard is not a receiver sensitivity or dynamic-range claim.

## Lifecycle and Measurements

The [JSON schema](../schemas/signal_observation.schema.json) defines the contract.
Each record is a cumulative snapshot identified by `(capture_id, observation_id)`.
Consumers must **upsert**, not add the counts from successive snapshots.

- Long-lived tracks emit `state: active` approximately once per second of sample time.
- Brief activities emit `state: ended` after the gap timeout. No start message is
  currently emitted, so short-activity reporting has up to the configured gap latency.
- Capture shutdown emits final snapshots after stopping RX, with a single 250 ms
  output-flush budget. A broken/stalled pipe may lose records. Check
  `output_incomplete` and `unwritten_final_observations` in the capture summary;
  reject an incomplete final JSON line. No new records are appended after a partial write.
- `idle_timeout` is an inferred activity end. `sample_gap`, `capacity`, `capture_end`,
  `capture_error`, and `time_discontinuity` mean tracking/coverage ended, not necessarily RF activity.
- `first_seen` and `last_seen` bound the detected frames (last_seen is exclusive).
  They use approximate sample time anchored to the host clock, not hardware timestamps.
- `duration_ms` includes bridged gaps. `detected_time_ms` counts detected frame
  duration only. Neither is exact transmitter on-air time or decoded duty cycle.
- Frequency and bandwidth means are arithmetic averages over detected frames.
  Power is peak-bin dBFS, not dBm or integrated power; the mean is arithmetic in dB.
- `activity: sustained` requires a span of at least two seconds with detection in
  at least 80% of that span. Shorter spans are `brief`; longer lower-occupancy tracks
  are `intermittent`. This separates observed continuity, not good/bad signals.
  There is no learned background model yet; a weak constant signal may fall below
  threshold and appear intermittent. Modulation remains `UNKNOWN`.

The 64-track cap bounds memory. On overflow, prefer evicting a tentative track;
within each class, close the least recently detected track (ties by ID). Confirmed
evictions emit `end_reason: capacity`; tentative evictions increment suppression
counters. Both increment the eviction counter.
The receiver retains aggregates only; IQ remains inside Rust and is not recorded.
Candidate, track, and snapshot buffers are reused across frames.

## Validation

`cargo test --workspace` includes a synthetic end-to-end IQ test with a persistent
carrier and three half-second pulse trains five seconds apart. It must produce
three completed remote-like activities and a separate sustained carrier track.
Other tests cover short gaps, amplitude changes, neighboring simultaneous peaks,
frequency chaining, discontinuities, capacity limits, updates, and bounded shutdown.

The initial live remote experiment used frame events. A subsequent controlled
45-second observation-mode test automatically merged 2,257 detections into three
approximately 502 ms activities near 303.980 MHz. The weak 304 MHz peak remained
separate, and there were no reported host drops, omitted regions, capacity
evictions, or incomplete writes. The 100 schema-valid snapshots represented 56
tracks, including 39 single-frame tracks. This motivated the confirmation policy.
That test preceded confirmation filtering. The current policy was subsequently
exercised on hardware in the 2026-11-12
[controlled chat test](native-sweeps.md#m1-acceptance-evidence).
The confirmation change adds eight tests (38 Rust tests total), covering weak-blip
suppression, short strong signals, retained first-seen times, tentative updates,
sample gaps, eviction priority, and configuration/diagnostic behavior.

Validation on 2026-10-29: all 30 Rust tests, the five existing Python tests,
formatting, and strict Clippy checks passed. A 10-second receive-only observation
smoke test at 8 MS/s processed 39,040 FFT frames with no reported host queue drops,
sample discontinuities, omitted regions, evictions, or incomplete output. Its
6,017 detections became four tracks and 13 schema-valid snapshots, including final
snapshots for all four tracks. Three tracks contained only one detection and are
not confirmed devices. Peak resident memory was about 12 MB. This is not a soak
test or a controlled three-press acceptance test.

`cargo bench -p surf-rf --bench detector` also measures the multi-region detector
and tracker on seeded noise plus two tones. Before confirmation filtering was
added, the release build on this host
processed 50,000 frames of 2,048 samples in 0.750 s (136.5 MS/s). This synthetic
measurement excludes capture, conversion, serialization, and storage; it does not
predict throughput in a crowded band or guarantee lossless hardware reception.

The [observation service](observation-service.md) now upserts metadata in SQLite
and exposes active/recent observations through MCP. Its status includes receiver
freshness and final loss counters. Range scheduling, notifications, device identity,
and modulation classification remain separate work.
See the [prototype delivery sequence](architecture.md#prototype-delivery-sequence).
