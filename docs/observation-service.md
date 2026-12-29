# Observation Storage and MCP Queries

SURF can monitor a fixed band, watch a frequency, sweep a range or inspect a
channel. One job owns the receiver at a time. Chat can wait for a watch match
or retrieve saved results later. These operations store only structured
evidence. IQ stays in Rust by default. Optional [modulation inference](#automatic-modulation-classification)
allows one local worker to process isolated channels in memory.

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
uv sync --frozen --dev
cargo build --release --locked -p surf-rf --bin surf-rf --example broadcast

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
`surf.sweep_dwell.v4` and `surf.wide_inspection.v4` are supported.”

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
session can verify sample flow and show which frequencies were monitored.

The optional [rtl_433 probe](m2-survey-decode.md) has its own readiness field,
`experimental_decode.status`. A value of `ready` means the local executables
match their manifest. Validated protocol support (`protocol_decoding`) remains
`unavailable` for independently validated device profiles. The separate
`broadcast.status` reports availability of the [broadcast receiver](broadcast.md).
A missing decoder does not block ordinary receiver work.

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
| `start_background_watch(frequency_hz, duration_seconds, ...)` | Start a finite local worker that survives normal chat shutdown |
| `wait_for_capture(run_id, timeout_seconds=25, after_alert_id=None)` | Wait in chat for a watch match or a capture status change |
| `stop_monitoring(run_id)` | Request cancellation; also works from another MCP process sharing the database |
| `get_monitoring_status(run_id)` | Retained per-session status, settings, watch rule, and health |
| `list_watch_alerts(limit=50, run_id=None)` | Query up to 200 retained alerts, optionally by session |
| `start_signal_inspection(frequency_hz, duration_seconds=15, ...)` | Inspect a 10–40 kHz channel for up to 30 seconds |
| `get_signal_inspection(run_id, include_plot_data=false)` | Compact features and provisional modulation evidence |
| `start_wide_inspection(frequency_hz, duration_seconds=60, span_hz=200000, ...)` | Capture a 100–200 kHz waterfall for up to 300 seconds |
| `get_wide_inspection(run_id)` | Spectral lines, overlap, episode evidence and waterfall availability |
| `export_inspection_report(run_id)` | Save a standalone HTML report for a finished narrow or wide inspection |
| `list_recent_inspections(limit=10, source=None, finished_only=false)` | Find inspection runs again by source and time |
| `start_native_sweep(start_freq_hz, end_freq_hz, duration_seconds=1200, dwell_seconds=2)` | Exclusive, bounded direct-HackRF range discovery |
| `start_adaptive_sweep(start_freq_hz, end_freq_hz, ...)` | Take short looks and hold on eligible targets for further inspection |
| `get_native_sweep_status(run_id)` | Progress and healthy dwell count |
| `get_native_sweep_results(run_id)` | Bounded candidate bins and ever-visited coverage |
| `list_recent_sweeps(limit=10, source=None, finished_only=false)` | Find retained native or adaptive surveys without a run ID |
| `export_native_sweep_report(run_id)` | Finished survey summary and local HTML plot of coverage and detections |
| `list_native_sweep_dwells(run_id, limit=20, offset=0)` | Paginated tuning and health records |
| `stop_native_sweep(run_id)` | Request sweep cancellation |
| `get_signal_episodes(run_id, limit=50, offset=0)` | Paginated metadata-only activity windows from healthy sweep dwells or a wide inspection |
| `get_runtime_info()` | Startup server and executable identity, source freshness, accepted receiver metadata schemas |
| `check_receiver(source="hackrf-native")` | Current non-capturing readiness, receiver model, supported tasks, and next step |
| `get_receiver_status()` | Collector freshness, tuning parameters, final health counters |
| `list_active_signals(limit=50)` | Fresh active track updates, not device identities |
| `list_recent_observations(limit=50, since_seconds=3600)` | Latest retained snapshot per track, including brief completed activities |
| `get_observation_band_summary(start_freq_hz, end_freq_hz, since_seconds=300)` | SQL aggregates, separated by simulated/real source |
| `get_observation_storage_status()` | Retention bounds and pruning counts |

For short button presses, use `list_recent_observations`. A half-second
activity can end before the next active-signal query. For a sweep follow-up,
use the measured `strongest_track_frequency_hz` in a candidate group. Its
`frequency_hz` is the midpoint of a 50 kHz bucket, which can put a narrow
inspection off target. A follow-up is a separate capture.

Use [survey history](history.md) to compare completed runs with
`compare_native_sweeps` or annotate a healthy sweep episode with
`save_signal_label`. Retrieve notes with `list_signal_labels` and remove one
with `delete_signal_label`. A label applies only to its saved episode.

For [discovery and decoding](m2-survey-decode.md) over a 100 kHz to 2.8 MHz
band use `start_discovery`. For a known channel use `start_decode_probe`.
Both share
`get_decode_probe(run_id, wait_seconds=45)` and `stop_decode_probe`. The probe
needs fresh RF activity or its own offline fixture. For a controlled [timing experiment](guided-reverse-engineering.md),
request the matching diagnostics explicitly. The [optional analysis
skill](skills.md) can compare saved trials without opening the receiver.

The legacy frame-event, cluster and `start_survey` tools use separate
storage and share the same receiver lease. Legacy surveys use the release
receiver, take a duration in minutes (up to 30) and return a `survey_id`.
Use `stop_survey` and `get_survey_status` for those jobs.

## Automatic modulation classification

Enable AMC on the **collector or MCP host** before starting a finite fixed
observation. The environment points to a local TOML file. After building the
release binary, try this hardware-free example from the checkout.

```sh
mkdir -p .surf
printf '[modulation]\nenabled=true\nmodel="cvnet_real"\nmin_interval_seconds=0.25\n' > .surf/amc-example.toml
uv run --frozen --group amc surf-amc download --model cvnet_real
SURF_AMC_CONFIG="$PWD/.surf/amc-example.toml" uv run --frozen --group amc \
  surf-observe --source simulated --duration-seconds 1 --db .surf/amc-example.db
sqlite3 .surf/amc-example.db 'SELECT observation_id,amc FROM observations WHERE amc IS NOT NULL'
```

To use through chat, launch `uv run --frozen --group amc surf-mcp` with the
same `SURF_AMC_CONFIG` environment variable. Start simulated monitoring and
wait for completion. Inspect `summary.amc` for the batch outcome and number of
retained results. `list_recent_observations` includes [amc evidence](../schemas/modulation_evidence.v1.schema.json)
on selected ended tracks. Its `window_start` is host-anchored Unix seconds.
`window_duration_ms` spans the selected input frames, and `window_samples`
counts channelized samples after FIR startup. Original modulation guesses and
alerts remain unchanged. The example selects an adapter for testing. An
abstention on the simulator's narrow tones is a valid result.

Selection checks confirmed tracks about every 5 ms of sample time. The
strongest eligible peak has at least 5 ms of detections, a mean region width
of at most 40 kHz, and a 40 kHz channel clear of DC and tuning edges. The
interval between selections is configurable. A track is selected at most once.
Each selection retains contiguous detections up to 50 ms or 500,000 samples.
Four selections cap full-rate storage at 16 MB in Rust. Short missed bursts,
unselected tracks, broad regions and an exhausted budget can all leave a row
without AMC. The channel filter width and the above-threshold FFT region
do not supply occupied bandwidth to the model.

After RX stops the [private worker](decisions/0003-modulation-inference.md)
receives filtered windows. RX loss, discontinuities or cancellation suppress
the batch. Clipping above 0.1% or nonfinite samples suppress a window.
The controller retains the lease through finalization, with a 750 ms pipe
write budget and up to 10 seconds for a cold inference worker. The capture's
elapsed time excludes AMC. A missing model or failed worker leaves the RF
record usable. AMC is disabled without explicit configuration. It does not
run on unbounded captures, sweep dwells or dedicated inspections.

## Waiting for a Capture or Watch Match

`wait_for_capture` works with monitoring, watches, inspections and native
or adaptive sweeps. It waits up to 25 seconds by default, with a range of
0–45 seconds per call. An `event` of `timeout` leaves the job untouched.
Call again with the same `run_id`. A `stale` event means the heartbeat is
out of date. Recheck status before treating the run as finished.

For a hardware-free rehearsal, try the following sequence in chat.

```text
start_frequency_watch(frequency_hz=304000000, duration_seconds=5,
                      cooldown_seconds=0.5, source="simulated")
wait_for_capture(run_id)
wait_for_capture(run_id, after_alert_id=alert.alert_id)
list_watch_alerts(run_id=run_id)
```

On `watch_match`, inspect `alert.observation` and `session`. Pass that
alert's ID on the next wait to advance to the next stored match. Omitting
the cursor returns the earliest retained match again. Matches are returned
before terminal status, even after the watch ends. An unknown, expired or
wrong-run cursor raises an error. Check `list_watch_alerts` for retained
matches, newest first. Use `get_monitoring_status` for the run's own status.

Foreground delivery requires an active request. A normal shutdown cancels
the foreground job.

## Background watches

> Watch 433.934 MHz within 14.5 kHz for 90 seconds in the background.
> Notify me on this computer at the first track with a peak of at least
> −67 dBFS and 1.5 ms of cumulative detection. Use a 10-second cooldown.

```text
start_background_watch(frequency_hz=433934000, tolerance_hz=14500,
                       duration_seconds=90, min_peak_power_dbfs=-67,
                       min_detected_ms=1.5, cooldown_seconds=10)
```

The server returns the run ID only after the worker has acquired the
receiver. A start cancelled during the handshake closes the pipe without
acknowledging the worker. The worker exits if the acknowledgement is missing.
An acknowledged watch holds the same lease as foreground jobs for 1–3600
seconds or until `stop_monitoring`. A second client can check, wait or stop
through the same database. There is no restart on reboot. Sleep, logout,
notification settings and application process cleanup can interrupt delivery.

On the first match the worker attempts one numeric desktop notification
via macOS `osascript` or Linux `notify-send`. The banner separates accumulated
detection time from first-to-last span. In `get_monitoring_status`, check
`watch.delivery.status`. A value of `submitted` means the local command
succeeded. Only the user can confirm visibility. A failed or unavailable
notifier leaves the match queryable. Set `desktop=false` to store only.
Use `list_watch_alerts` for retained matches, including later matches.

The user confirmed the macOS banner after a real 55-second watch outlived
its starting client. The matched track had 6.144 ms detected within a
316.416 ms span at 433.934 MHz. Its source is unknown. Linux desktop
delivery still needs an end-to-end check.

For a deterministic change filter, add a [baseline run ID](change-watch.md)
to either watch. The same duration, threshold and ownership rules apply.

## Frequency Watches Without a Chat App

```sh
uv run --frozen surf-watch --frequency-hz 304000000 --duration-seconds 60 \
  --tolerance-hz 25000 --min-peak-power-dbfs -60 \
  --min-detected-ms 5 --cooldown-seconds 10
```

The command prints structured session metadata at startup and retained alerts at
completion. Ctrl-C/SIGTERM stops the session. MCP tools can query alerts while it
runs. Add `--source simulated` to try a synthetic tone without hardware.
Simulated watches with a tolerance below 30 kHz offset the tuner by 55 kHz
to align the fixture. Wider tolerances use the normal 500 kHz offset and
may miss the fixture.

The equivalent MCP call is `start_frequency_watch` with these arguments:

```json
{
  "frequency_hz": 304000000,
  "duration_seconds": 60,
  "tolerance_hz": 25000,
  "min_peak_power_dbfs": -60,
  "min_detected_ms": 5,
  "cooldown_seconds": 10,
  "source": "hackrf-native"
}
```

- A watch lasts 0.1–3,600 seconds. Rust receives the duration, with a host
  watchdog at duration plus five seconds and bounded process cleanup waits.
- Monitoring uses 8 MS/s, FFT size 2048, and the existing detector confirmation
  settings. Hardware watches offset tuning by 500 kHz to avoid the DC mask.
  Tolerance is a half-width of 1–250,000 Hz.
- A trigger requires the track's mean frequency within the interval, peak-bin
  dBFS at/above the threshold, and cumulative detected time at/above the minimum.
  This does **not** mean continuously above-threshold energy for that duration.
- Repeated updates generate at most one alert per retained track. Other tracks
  can qualify after the receipt-time cooldown (0.1–3,600 seconds). No historical
  observations are replayed into a new watch.
- Alert insertion and track updates are one transaction. Alerts preserve the
  validated triggering snapshot and rule, including simulated/hardware source.
  Retention pruning can discard history; this is not an exhaustive RF audit log.
- Start rejects a busy receiver before creating a session. Stop requests are
  idempotent; check `stop_requested` and poll until terminal status. Peer-process
  stop requests are checked on the collector heartbeat, normally within a second.
- Normal MCP shutdown cancels the server's own worker and waits for cleanup.
  If the server dies abruptly, the receiver child keeps the lease until it
  exits. The heartbeat becomes stale. Starting another session under the
  database lock marks previous running sessions interrupted.
- A frequency match alone does not identify a device or modulation.

## Memory and Disk Bounds

- Normal observation captures use Rust's bounded working buffers (2 MiB queue
  plus FFT and library buffers). They create no temporary IQ recordings.
- Python reads 4 KiB chunks, rejects lines over 16 KiB, and keeps at most one
  partial line per pipe. Stdout observations use a strict field/type allowlist.
  Arbitrary stderr is drained and discarded; only allowlisted health counters persist.
- One cumulative row per `(capture_id, observation_id)` is updated in place.
  Duplicate snapshots do not add detections or extend freshness. Regressing,
  conflicting, and post-terminal updates to retained tracks are rejected.
- The default age limit is **7 days**. The database also caps observations
  at 10,000 rows, captures at 100 and sweep dwells at 5,000 across runs.
  Older evidence can expire early when a limit is reached. Writes, heartbeats
  and queries prune rows transactionally. See `get_observation_storage_status`
  for the current limits and pruning counts.
- Each capture supports one watch rule. The database keeps up to 1,000
  alerts for up to 7 days by default. Deleting a parent capture removes
  its alerts. A retained track remembers its alert even after pruning.
- SQLite uses a 2 MiB page-cache target per connection and a 64 MiB main-database
  page limit. Rollback journals can temporarily require additional disk space.
  Pruning frees pages for reuse; the file need not shrink after deletion. This is
  logical retention, not secure erasure. A full/unwritable database fails collection
  instead of buffering an unbounded backlog in RAM.
- Connections close promptly. Ordinary observation reads return at most 200
  records. Cross-session history aggregates bounded retained summaries in
  Python and returns up to 25 groups.

Separate databases hold up to 256 personal label snapshots and the newest
256 summaries each for decoder and broadcast runs (64 KiB per summary). Labels remain until deleted. Saved
HTML exports also survive observation pruning. The legacy event database
retains individual frame events without automatic pruning.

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

A heartbeat shows that the collector is running. `sample_flow_verified`
records whether sample evidence has arrived. Final Rust counters arrive at
shutdown. If a run fails with `final_health_unavailable`, retained observations
may be partial and loss counts are unknown. No detections can mean quiet,
below-threshold activity, a masked/filtered frequency or unverified sample flow.

Observation lookbacks and age limits use metadata **receipt time**. Captures
age from the last heartbeat, alerts from creation and sweep dwells from
their start time. First and last detections use Rust's approximate sample-time
anchor. Simulated results are explicitly labeled and band summaries keep them
separate from hardware results.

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
cargo build --release --locked -p surf-rf --bin surf-rf --example broadcast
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
