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

Rust owns the live sample stream. Observations, sweeps and inspections
produce bounded metadata. The [wide inspector](wide-inspection.md) accumulates
per-cell power maxima and sample coverage in Rust, with at most 64 time rows
and 103 frequency columns. A survey has only per-dwell tracks and coverage.
It cannot reproduce a waterfall or supply a past waveform to a decoder.

The optional [decoder probe](m2-survey-decode.md) shares the receiver lease.
On explicit request Rust selects up to three 500 ms windows in memory, stops
reception and feeds a filtered channel to a pinned, radio-disabled rtl_433
child over a private pipe. The offline sensor uses a synthetic window instead.
See the [decoder decision](decisions/0001-local-decoder-iq-evaluation.md).
The [broadcast receiver](broadcast.md) processes a single fixed tuning
inside Rust for FM RDS, ADS-B, AIS or APRS. It emits only bounded checked
fields, counts, timing and health. The separate
[local fixture decision](decisions/0002-local-iq-fixtures.md) permits
Rust-only recording/playback for the bounded TX028 investigation.

The [modulation inference decision](decisions/0003-modulation-inference.md)
permits one dedicated local Python worker to consume isolated channel windows
after a finite fixed observation. Rust owns reception and isolation. The worker
uses a private anonymous pipe, one model per capture and no IQ storage. This
feature is disabled by default. No samples enter the Python collector, MCP,
stdout logs or the language model.

## Layer 2: Python analysis

The [observation repository](observation-service.md) validates versioned
metadata and upserts cumulative tracks. SQLite stores session settings,
health, coverage, episodes and watch evidence with age, count and size bounds.
[Comparison](history.md) uses common healthy tuning and sample time. Label
snapshots, the latest 256 decoder runs and the latest 256 broadcast runs
have separate local stores. The
legacy event and cluster database remains independent.

## Layer 3: MCP server

The stdio server starts bounded workers and returns a run ID. A shared file
lock prevents conflicting jobs, including jobs in other SURF processes.
Receiver children inherit the lease. Chat can wait for completion or a watch
match, cancel, inspect retained evidence or export standalone HTML snapshots.
The [demo guide](demo.md) covers the main paths. Report rendering uses local
assets and approved aggregates. Only the server host needs the database.

An [investigation](investigations.md) holds one receiver lease from
survey through follow-ups. Each child borrows the descriptor exclusively,
flushes its own record and exits before the next capture starts. A separate
SQLite file retains up to 256 bounded checkpoints, one per investigation.
The [focused workflow](investigations.md#follow-a-repeating-signal) snapshots
the retained frequency and timing evidence before listening. Each fixed
pass returns trigger metadata and aggregate channel measurements after
reception stops. The planner tests earlier predictions against fresh gaps
before choosing another tuning or filter. Observation-only passes skip
the private decoder process. The same ownership, cancellation and storage
limits apply to both workflows.
The HTML renderer retrieves validated waterfall aggregates directly from
the observation store. Plot arrays stay out of the MCP result.

A [live broadcast](broadcast.md#live-metadata) uses the same worker and
exclusive lease as a single summary. Decoder-specific checks validate each
snapshot and its continuity. A bounded writer queue publishes local NDJSON
and periodic SQLite checkpoints independently of the receiver loop.
A slow writer can skip stream updates. Its counters are separate from RF
health. The controller releases the lease before flushing the terminal row.

[Optional skills](skills.md) consume these results on the host. There is no
server plugin loader, callback into skill code or extra receiver owner.
The core package ships the shared plots. Specialized renderers, reference
assets, local profiles and application dependencies live with their skills.

## Layer 4: LLM Analyst

The LLM is an RF analyst that reasons over event summaries, clusters, and anomalies. It never sees raw IQ.

For a [guided investigation](guided-reverse-engineering.md), an agent
coordinates user actions after verified sample flow. SURF validates
diagnostic data and exposes bounded rows. A skill can compare those
rows to user-labeled trials and score an independent prediction.
Arbitrary generated decoder configurations remain outside the
fixed-profile contract. [Frequency references](frequency-context.md)
provide offline context separate from measured evidence.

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
HackRF One configuration. After the USB-disconnect test, the service gained
an explicit `final_health_unavailable` diagnostic. The
[product specification](product-spec.md) distinguishes the physical test
from subsequent automated checks.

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
Compare equivalent observed bands, settings and exposure with
`compare_native_sweeps`. Unequal dwell time can make comparisons inconclusive.
A single HackRF cannot continuously watch all frequencies while sweeping; the
coverage gaps and scheduling conflicts remain explicit.

Acceptance: "survey this frequency range for 20 minutes" returns a job immediately,
allows progress/cancel, and produces structured activity and coverage summaries.

### Watches and delivery

An exclusive watch evaluates frequency, relative power and cumulative
detection time, deduplicates by track and applies a cooldown. An optional
[baseline](change-watch.md) freezes exclusion ranges at startup. A foreground
watch ends with its server. An explicit [background watch](observation-service.md#background-watches)
uses a separate, finite supervisor with the same receiver lease and SQLite
stop requests. Both retain matches. The background worker can attempt one
local desktop notification. The user confirmed delivery on macOS after
the starting client closed.

Acceptance: a known transmission on the watched frequency creates an alert that
actually reaches the chosen client, with explicit gaps whenever the radio was elsewhere.

Classification, Bluetooth-family evidence, learned baselines, and further DSP
tuning follow the working vertical slice. Frequency alone must never be presented
as proof of Bluetooth or of a specific device.
