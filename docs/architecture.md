# SURF Architecture

The [product specification](product-spec.md) defines product scope, current
priorities, and acceptance gates. This document describes implementation and
earlier prototype delivery notes; use the specification for development order.

SURF is intentionally layered so high-volume, privacy-sensitive RF data is reduced before it reaches analysis or LLM tooling.

## Layer 1: Rust DSP

The `hackrf-native` backend uses a bounded RX buffer pool. Fixed captures keep
one stream open; the native sweep stops and restarts RX at each planned tuning
inside a single Rust process. The existing `hackrf` CLI backend remains for
compatibility. See [receiver notes](receiver.md) and [native sweeps](native-sweeps.md).

Responsibilities:

- Interface with HackRF One through libhackrf or the compatibility CLI backend
- Stream signed 8-bit interleaved IQ samples
- Compute FFT snapshots
- Estimate noise floor and burst candidates
- Emit structured RF events as newline-delimited JSON

The live Rust process owns raw IQ. No raw IQ is written to normal stdout, logs,
Python, MCP, or LLM tools. A narrowly scoped M2
[offline architecture evaluation](decisions/0001-local-decoder-iq-evaluation.md)
allows synthetic IQ and one user-requested bounded hardware probe through a
private pipe to one local rtl_433 child. The probe retains selected windows in
Rust memory and stops the receiver before decoding. This is opt-in development
code; continuous live decoder integration remains deferred. At the user's
request, the [local fixture decision](decisions/0002-local-iq-fixtures.md) permits
Rust-only recording/playback of at most three selected windows under `.surf/iq/`.
Only metadata leaves that path; recorded playback is always labeled as such.
Offline TX028 diagnostics may reuse the existing Rust inspector's filtered
channel through a Rust callback. It feeds only the same private decoder pipe;
the callback adds no sample-bearing Python or MCP interface.
The [bounded survey-to-decoder experiment](decisions/0001-local-decoder-iq-evaluation.md#bounded-survey-to-decoder-probe-2026-11-14)
reuses this Rust-only channel reduction for one explicitly selected frequency
and rtl_433's built-in decoders. It retains at most three memory-only windows
and labels outputs as unverified candidates. Normal continuous/MCP decoding is
still subject to the handoff and association gates in that decision.

## Layer 2: Python Analysis

Responsibilities:

- Receive RF events
- Keep rolling in-memory history
- Cluster repeated signals into device-like groups
- Summarize active devices and bands
- Flag simple anomalies compared with baseline

The MVP starts with deterministic frequency/time clustering before adding ML.

## Layer 3: MCP Server

Responsibilities:

- Expose structured tools:
  - `list_recent_events(limit)`
  - `get_band_summary(band)`
  - `get_device_clusters()`
  - later: `scan_spectrum(start_freq, end_freq)`
  - later: `investigate_signal(frequency)`
  - later: `compare_baseline(time_range)`

MCP tools must return structured summaries only.

## Layer 4: LLM Analyst

The LLM is an RF analyst that reasons over event summaries, clusters, and anomalies. It never sees raw IQ.

The proposed [guided reverse-engineering workflow](guided-reverse-engineering.md)
also makes the LLM an experiment planner and candidate-decoder author. Rust would
compute bounded diagnostic summaries from retained samples; Python could render
approved aggregates, and MCP would expose evidence and validation outcomes. Skills
or playbooks guide tool selection and interpretation, not sample access or
execution privileges. These are target responsibilities, not implemented MCP
capabilities. New diagnostic/artifact contracts and a constrained candidate-runner
contract must be defined before integration. In particular, LLM-generated
configurations require an explicit extension to decision 0001's fixed-profile
contract; this workflow does not change the existing IQ ownership exceptions.

## Prototype Delivery Sequence

The prototype target is a persistent receive-only service that a chat client can
query for RF activity, ask to survey a range for a duration, and use to watch a
frequency. A detector benchmark or a useful CLI alone does not meet that target.

### Delivered: Capture and Observations

- Native Rust capture, bounded buffers, deadlines, cancellation, and host-drop counters.
- Multi-region FFT detection and bounded frequency/time tracking with structured snapshots.
- Controlled live remote test: three presses produced three separate activities.
- Configurable confirmation filtering with offline tests and explicit suppression counts.

Known limitations: modulation results remain provisional, device identity is
unverified, overlapping signals can remain unresolved, and no learned background
model is implemented. The current confirmation policy passed a controlled live
retest, and the tested HackRF One setup completed the 30-minute receive soak.
See the [M1 acceptance record](native-sweeps.md#m1-acceptance-evidence).

### Delivered: Observation Through Chat

Implemented: a bounded observation SQLite repository, strict metadata ingestion,
a supervised collector, MCP observation queries, and a receiver controller with
bounded start/stop/status and frequency-watch tools. A per-user lease excludes
overlapping collectors, monitoring sessions, and legacy surveys, including across
databases. See [service setup](observation-service.md).
The observation workflow passed through the connected Codex chat on the tested
HackRF One configuration. The final USB-disconnect test exposed a generic error
and unavailable final health counters; the [product specification](product-spec.md)
carries that diagnostic improvement forward. The delivered requirements are:

1. Ingest `surf.signal_observation.v1`, upserting SQLite by `(capture_id, observation_id)`
   rather than adding cumulative snapshots. Preserve capture settings, coverage,
   suppression/loss counters, and ended reasons. Add bounded retention and restart tests.
2. Supervise one persistent native receiver with explicit idle/running/failed states
   and exclusive device ownership. Keep raw IQ in Rust. The existing uv-managed
   Python orchestration/MCP adapter can consume summaries; no hot-path Python DSP
   or wholesale language rewrite is required for this milestone.
3. Expose receiver status, active tracks, recent completed observations, and band
   summaries through MCP. Reject unsupported raw-data requests and stale/invalid
   updates. Distinguish not monitored, receiver failed, and no detections.
4. Acceptance: start the service, press the remote, and ask a real MCP-connected
   chat client "what signals do you see?" It should report the observed frequency,
   timing, relative power, and UNKNOWN modulation from tools, with no manual log parsing.

### Delivered: Native Sweeps

Implemented: a single exclusive receiver owner, bounded overlapping scan plans,
retune settling, per-dwell coverage and health, cancellation, and persisted
metadata. The scheduler reopens direct RX at each dwell. The tested setup
completed and cancelled a requested 20-minute sweep and passed a 30-minute fixed
receive soak. Preserve the recorded per-dwell coverage and host-only loss limits.
Compare equivalent observed bands/settings/time windows, not raw counts across
unequal dwell times. Historical comparison follows the product specification's
milestone order.
A single HackRF cannot continuously watch all frequencies while sweeping; the
coverage gaps and scheduling conflicts remain explicit.

Acceptance: "survey this frequency range for 20 minutes" returns a job immediately,
allows progress/cancel, and produces structured activity and coverage summaries.

### Then: Watches and Delivery

Implemented: one exclusive frequency watch per session, frequency/power/detected-time
thresholds, per-track deduplication, cooldown between tracks, and bounded recorded
alerts. Matching uses cumulative metadata, not payload decoding. Conflicting work
is rejected, not time-shared. Watches end when their owning MCP server closes normally.

Remaining: multi-rule scheduling, watch-specific hardware acceptance, and alert delivery.
Choose and test an actual delivery mechanism supported by the selected chat client;
an MCP tool alone does not guarantee unsolicited user notifications. Define how
watches can share time with surveys before allowing simultaneous receiver jobs.

Acceptance: a known transmission on the watched frequency creates an alert that
actually reaches the chosen client, with explicit gaps whenever the radio was elsewhere.

Classification, Bluetooth-family evidence, learned baselines, and further DSP
tuning follow the working vertical slice. Frequency alone must never be presented
as proof of Bluetooth or of a specific device.
