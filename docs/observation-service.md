# Observation Storage and MCP Queries

The observation service supports operator-started collection, MCP-controlled
fixed-band monitoring, and one frequency watch per session. It is not yet a
wideband survey scheduler or a push-notification service. No raw IQ is captured
to disk or passed to Python or MCP.

```text
HackRF -> Rust bounded IQ buffers -> FFT/tracker -> observation JSON
                                                   |
                                       bounded Python collector
                                                   |
                                    bounded SQLite observation store
                                                   |
                                           MCP query tools -> chat
```

## Run

From the repository root:

```sh
uv sync --dev
cargo build --release -p surf-rf

# Hardware-free, finite end-to-end check:
uv run --frozen surf-observe --source simulated --duration-seconds 2

# Receive-only near the fan remote's documented band:
uv run --frozen surf-observe --source hackrf-native \
  --center-freq-hz 304500000 --duration-seconds 60
```

Omit `--duration-seconds` for continuous operation. Ctrl-C requests a clean Rust
shutdown, drains final metadata, records status, and closes the process. A stuck
process is terminated within bounded shutdown waits. This is not a background
daemon installer; keep the collector running in an operator terminal.

The collector uses the release binary by default; `--rf-binary` is a trusted
operator-only executable path and is never an MCP tool parameter. Only macOS/Linux
are supported by this collector's process lock and pipe supervision.

## Connect a Chat Client

Run the MCP stdio entry point. It can query an operator-started collector, or own
monitoring started through its tools (do not start both against the receiver):

```sh
uv run --frozen surf-mcp
```

For a client that accepts the common `mcpServers` configuration shape, adapt this
example to its documented settings. The `uv` executable must be on the client's
PATH, or replace it with its absolute path:

```json
{
  "mcpServers": {
    "surf": {
      "command": "uv",
      "args": ["--directory", "/absolute/path/to/SURF", "run", "--frozen", "surf-mcp"]
    }
  }
}
```

Replace `/absolute/path/to/SURF` with the absolute path to the canonical
checkout you built. In the configured chat client, ask “Which SURF runtime
are you connected to? Use `get_runtime_info` and report the checkout, server
instance ID and start time, receiver executable path and SHA-256, and whether
`surf.sweep_dwell.v4` is supported.”

Check that the checkout, Python executable, and receiver binary match the
intended installation. The binary identity is the executable file observed at
server startup. `server.source_sha256` fingerprints the source files of the
loaded SURF Python modules at startup; neither digest establishes a Git build
revision. `server.source_changed_since_start` reports whether those
files have since changed, with `null` for an unavailable comparison. Use
`get_receiver_status` for capture state and sample flow. If the runtime tool is
missing or loaded Python source has changed, check the client configuration and
reconnect to a fresh server; confirm a new instance ID and the intended source.

Receiver checks and captures launch a new child from the configured executable
path for each operation. Replacing only that executable leaves the server's
startup hash unchanged. When the loaded Python source is fresh and required tools
are available, verify the current file's path and SHA-256 separately and record
both identities. A startup/current executable hash difference alone does not
require restarting the server. Coordinate executable changes with receiver
ownership so an active capture is not interrupted.

The default observation database is `.surf/observations.sqlite3`. To use another
location, set `SURF_OBSERVATION_DB_PATH` to the **same absolute path** for the
collector and MCP process (or use the collector's `--db` override). Both processes
must run on the host that owns the database. Do not point this at a legacy event
database; the repository rejects unrelated tables rather than deleting them.

## Check the Receiver

In the configured chat client, ask “Check my HackRF and help me start a short
receive session.” `check_receiver()` acquires the shared receiver lease and
checks USB access without tuning or starting a capture. `ready` means SURF
opened and released the device. The result includes `checked_at` as a UTC
Unix timestamp, the board model when available, and the receive tasks SURF
supports. Choose an antenna for the band you want to monitor. A receive
session can verify sample flow and show
which frequencies were monitored. Protocol decoding is reported separately and
is currently unavailable.

If SURF is busy, let the running task finish before retrying. A missing receiver
executable, an unavailable libhackrf installation, and an absent HackRF have
separate next steps. A USB or probe failure means SURF could not establish
readiness. `check_receiver(source="simulated")` checks the local receiver
executable with hardware-free simulation. Readiness checks create no retained
capture. Use `get_receiver_status` to check sample flow after starting one.

## Observation Tools

| Tool | Purpose |
| --- | --- |
| `start_monitoring(center_freq_hz, duration_seconds=60, source="hackrf-native")` | Reserve the receiver and start a fixed-band session; returns `run_id` |
| `start_frequency_watch(frequency_hz, duration_seconds=1200, ...)` | Start an exclusive watch and persist its trigger evidence |
| `stop_monitoring(run_id)` | Request cancellation; also works from another MCP process sharing the database |
| `get_monitoring_status(run_id)` | Retained per-session status, settings, watch rule, and health |
| `list_watch_alerts(limit=50, run_id=None)` | Query up to 200 retained alerts, optionally by session |
| `start_signal_inspection(frequency_hz, duration_seconds=15, ...)` | Exclusive narrow-channel inspection, at most 30 seconds |
| `start_native_sweep(start_freq_hz, end_freq_hz, duration_seconds=1200, dwell_seconds=2)` | Exclusive, bounded direct-HackRF range discovery |
| `get_native_sweep_status(run_id)` | Progress and healthy dwell count |
| `get_native_sweep_results(run_id)` | Bounded candidate bins and ever-visited coverage |
| `list_native_sweep_dwells(run_id, limit=20, offset=0)` | Paginated tuning and health records |
| `stop_native_sweep(run_id)` | Request sweep cancellation |
| `get_signal_inspection(run_id)` | Bounded aggregate diagnostics and provisional modulation evidence |
| `get_signal_episodes(run_id, limit=50, offset=0)` | Paginated metadata-only activity windows from healthy sweep dwells or a wide inspection |
| `get_runtime_info()` | Startup server and executable identity, source freshness, accepted receiver metadata schemas |
| `check_receiver(source="hackrf-native")` | Current non-capturing readiness, receiver model, supported tasks, and next step |
| `get_receiver_status()` | Collector freshness, tuning parameters, final health counters |
| `list_active_signals(limit=50)` | Fresh active track updates, not device identities |
| `list_recent_observations(limit=50, since_seconds=3600)` | Latest retained snapshot per track, including brief completed activities |
| `get_observation_band_summary(start_freq_hz, end_freq_hz, since_seconds=300)` | SQL aggregates, separated by simulated/real source |
| `get_observation_storage_status()` | Retention bounds and pruning counts |

Try: "Use SURF's observation tools to tell me what signals were recently seen
between 303 and 305 MHz, and whether the receiver is currently monitoring."
For short button presses use recent observations, not only active signals: a
half-second activity can end before the next chat query.

The existing frame-event, cluster, and survey tools remain separate legacy paths.
They do not automatically include these observations. They now share receiver
ownership with the collector/controller, so overlapping work is rejected. This
is exclusion, not a time-sharing scheduler or a migration of legacy survey storage.

## Frequency Watches Without a Chat App

```sh
uv run --frozen surf-watch --frequency-hz 304000000 --duration-seconds 60 \
  --tolerance-hz 25000 --min-peak-power-dbfs -60 \
  --min-detected-ms 5 --cooldown-seconds 10
```

The command prints structured session metadata at startup and retained alerts at
completion. Ctrl-C/SIGTERM stops the session. MCP tools can query alerts while it
runs. `--source simulated` never accesses hardware; the existing synthetic tones
are relative to the tuning center, so they need not fall in your selected watch
interval. Simulation without an alert is not real-world evidence of silence.

The equivalent MCP call is `start_frequency_watch` with these arguments:

```json
{
  "frequency_hz": 304000000,
  "duration_seconds": 1200,
  "tolerance_hz": 25000,
  "min_peak_power_dbfs": -60,
  "min_detected_ms": 5,
  "cooldown_seconds": 10,
  "source": "hackrf-native"
}
```

- Controller sessions require 0.1-3600 seconds. Rust receives the duration, with
  a host watchdog at duration plus five seconds and bounded process cleanup waits.
  Each controller holds only one worker, not an accumulating background-job list.
- Monitoring uses 8 MS/s, FFT size 2048, and the existing detector confirmation
  settings. Watches offset tuning by 500 kHz to avoid the DC mask. Tolerance is
  a half-width (1-250,000 Hz), not a claim about spectral resolution.
- A trigger requires the track's mean frequency within the interval, peak-bin
  dBFS at/above the threshold, and cumulative detected time at/above the minimum.
  This does **not** mean continuously above-threshold energy for that duration.
- Repeated updates generate at most one alert per retained track. New qualifying
  tracks are subject to a receipt-time cooldown (minimum 0.1 seconds); continued
  updates can qualify after cooldown. There is no periodic reminder for one
  sustained track. No historical observations are replayed into a new watch.
- Alert insertion and track updates are one transaction. Alerts preserve the
  validated triggering snapshot and rule, including simulated/hardware source.
  Retention pruning can discard history; this is not an exhaustive RF audit log.
- Start rejects a busy receiver before creating a session. Stop requests are
  idempotent; check `stop_requested` and poll until terminal status. Peer-process
  stop requests are checked on the collector heartbeat, normally within a second.
- Normal MCP shutdown cancels its own monitoring worker and waits for receiver
  cleanup. Watches are not independent daemons and are not automatically resumed.
  Hard process termination cannot run cleanup: status becomes stale, and the
  finite Rust capture deadline still bounds an orphaned receiver. Restart under
  the database lock marks previous running sessions interrupted.
- Alerts are stored, not pushed to your phone/chat. Poll `list_watch_alerts`.
  No modulation or device-identity claims are inferred from a frequency match.

## Memory and Disk Bounds

- Raw IQ exists only in Rust's bounded working buffers (2 MiB queue plus FFT and
  library buffers). No temporary raw recording, decoded commands, or IQ database.
- Python reads 4 KiB chunks, rejects lines over 16 KiB, and keeps at most one
  partial line per pipe. Stdout observations use a strict field/type allowlist.
  Arbitrary stderr is drained and discarded; only allowlisted health counters persist.
- One cumulative row per `(capture_id, observation_id)` is updated in place.
  Duplicate snapshots do not add detections or extend freshness. Regressing,
  conflicting, and post-terminal updates to retained tracks are rejected.
- Defaults: 10,000 observation rows, 100 capture rows, and 24 hours since last
  metadata receipt. Rows are pruned transactionally on writes, heartbeats, and queries.
  These are repository policy defaults; `Retention` allows bounded alternate
  policies in code. Limits also apply to active tracks, so counts are retained
  evidence, not an exhaustive inventory. Pruning counters make this visible.
- Watch rules are limited to one per retained capture. Alerts are capped at 1,000
  and 24 hours, and also removed with their parent capture. They share the same
  database budget; pruning counters include alerts. A retained track remembers
  its emitted alert even if the alert row itself is pruned.
- SQLite uses a 2 MiB page-cache target per connection and a 64 MiB main-database
  page limit. Rollback journals can temporarily require additional disk space.
  Pruning frees pages for reuse; the file need not shrink after deletion. This is
  logical retention, not secure erasure. A full/unwritable database fails collection
  instead of buffering an unbounded backlog in RAM.
- Connections close promptly. Read tools return at most 200 records. Band
  aggregation happens in SQL, without loading the complete history into Python.

These bounds apply to the **new observation path**. The older event/survey
prototype still stores individual frame events and is not suitable for unattended
long-duration recording without additional retention work.

## Health and Measurement Semantics

A cooperative per-user lock at `~/.surf/receiver.lock` excludes concurrent SURF
monitoring, CLI collection, and legacy survey work, even with different databases
or checkouts. Simulation uses the same lock deliberately. A database-side lock
also protects session ownership. Never delete a live lock file. All processes
must use the same `SURF_RECEIVER_LOCK_PATH` if overriding it for deployment/tests.
This does not arbitrate external SDR programs or other OS users; libhackrf can
still reject a device owned elsewhere. Direct `surf-rf` invocations bypass this
Python-side lease. Multi-radio scheduling is not implemented.

The collector heartbeats once per second. Active queries require both a recent
observation and a running capture heartbeat within three seconds. They exclude
completed, failed, interrupted, or stale sessions, even if the last saved track
snapshot was active. Recent history preserves the last reported state and adds
the capture status. Empty/failed/never-monitored states are not reported as silence.

A heartbeat proves collector liveness, not calibrated RF coverage or continuous
sample delivery. `sample_flow_verified` records whether sample evidence has been
seen; final Rust counters arrive only at shutdown. No detections can mean quiet,
below-threshold activity, a masked/filtered frequency, or unverified sample flow.

Query lookbacks and retention use metadata **receipt time**, not possibly fast
simulated sample time. Within each snapshot, first/last seen still use Rust's
approximate sample-time anchor. Simulated results are explicitly labeled and band
summaries do not combine them with hardware results.

Power is peak-bin dBFS and its arithmetic mean, not dBm, integrated channel power,
or calibrated energy. Observation modulation remains `UNKNOWN`. The separate
[signal inspector](signal-inspection.md) provides experimental modulation evidence
and filtered-window RMS power; do not conflate these power measurements.
Track counts describe observations. Follow the
[native sweep walkthrough](native-sweeps.md#simulated-chat-walkthrough) to test
M1 discovery and follow-up through the configured chat client.

## Verification

`uv run --frozen pytest` covers validation, duplicate/late updates, retention,
staleness/restarts, oversized and partial lines, stderr draining, cancellation,
locking, failure status, and real MCP stdio tool discovery/calls. The Rust-to-SQLite
test runs when `target/release/surf-rf` exists (or `SURF_RF_TEST_BINARY` is set).
The protocol test uses an actual MCP client, not just direct Python function calls;
it does not configure or claim validation of a particular desktop chat application.
Controller tests also cover competing sessions, cross-process ownership, stop
from a peer controller, missing/disconnected/stuck receivers, deadline enforcement,
MCP start/watch/query/stop and disconnect cleanup, alert cooldown/deduplication,
retention, and additive migration of an existing metadata database. A real Rust
simulator fixture is used to verify observation-to-alert ingestion without USB.

For the M1 transport acceptance check, build the Rust receiver and run the
dedicated tests from the canonical checkout:

```sh
cargo build --release -p surf-rf
uv run --frozen pytest packages/surf_mcp/tests/test_runtime_acceptance.py
```

These tests require an executable Rust receiver. Set `SURF_RF_TEST_BINARY` to
an absolute path for a fresh out-of-tree build. The tests use isolated databases
and a shared test-only receiver lock. They exercise simulated discovery and
inspection, exclusive ownership, partial cancellation, retrieval after restart,
and safe recovery from an incompatible receiver metadata schema over MCP stdio.
Record [natural-language chat acceptance](native-sweeps.md#simulated-chat-walkthrough)
and [live hardware acceptance](product-spec.md#m1-reliable-observation-through-chat)
separately.
