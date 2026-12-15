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
wait_for_capture(run_id, timeout_seconds=25)
get_native_sweep_results(run_id)
export_native_sweep_report(run_id)
list_recent_sweeps(limit=5, source="hackrf-native", finished_only=true)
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

## Try the Survey Workflow

From a fresh checkout, install the Python workspace and build the receiver.

```sh
uv sync --frozen --dev
cargo build --release --locked -p surf-rf
```

Use the [chat client setup](observation-service.md#connect-a-chat-client) to
connect to this checkout. If it is already configured, restart the SURF MCP
server so the client loads the current tools. Verify that `get_runtime_info`
shows the intended checkout and that `list_recent_sweeps` and
`export_native_sweep_report` are available.

1. Connect the HackRF and ask chat to check it with `check_receiver`. Once
   ready, ask “Survey 303 to 305 MHz for 60 seconds with one-second dwells
   at 8 MS/s on my HackRF. Wait for the sweep to finish, summarize where it
   listened and what it detected, and export the survey report.”
2. Open the absolute HTML path returned by `export_native_sweep_report` in a
   browser on the SURF host. On macOS, run `open` followed by the quoted path.
   Check the live/simulated label, status, band, elapsed time, healthy dwell
   count, and plot. Teal marks healthy coverage and gray marks gaps. Orange
   points mark detections at their approximate first-seen times. A healthy survey may
   have no confirmed detections.
3. Open a fresh chat with the same server and database. Ask “Find my most
   recent finished live SURF survey and reopen its report.” Expect the same
   run, coverage, and report path. The agent can find it using
   `list_recent_sweeps(limit=1, source="hackrf-native", finished_only=true)`.

For a hardware-free rehearsal, request a three-second simulated sweep over the
same band, export its report, and reopen the latest finished simulated survey.
The report should identify simulation in both views.

The database retains surveys subject to its age and row limits. Reports are
written on request to `sweep-reports/` beside the observation database, which
defaults to `.surf/sweep-reports/`. They are standalone HTML files built from
the same retained metadata each time. Identical exports reuse a path. A
different retained snapshot gets its own file, and exported files remain
available after the database prunes a run.

### December 14 rehearsal

Through connected chat the HackRF completed 39 of 39 healthy dwells over
303–305 MHz in 60 seconds, visiting the full band intermittently. Two
25-second hardware surveys of 88–108 MHz had 16 and 17 healthy dwells
respectively. A fresh chat found those surveys by band, compared 19 recurring
50 kHz groups and reported nine inconclusive groups due to detection limits.
It also reopened a separate eight-second waterfall centered on 97.3 MHz.
The clean checkout rehearsal used a simulated receiver through MCP stdio.

## Simulated Chat Walkthrough

Build and connect a fresh server in the [configured chat client](observation-service.md#connect-a-chat-client).
For an isolated simulation, set the client's server environment variables
`SURF_OBSERVATION_DB_PATH`, `SURF_DB_PATH`, and `SURF_RECEIVER_LOCK_PATH` to
separate absolute file paths in one test directory. Keep these paths for the
restart check.

1. Ask “Which SURF runtime is running? Report the checkout, instance ID, start
   time and receiver binary SHA-256.” Check `get_runtime_info` before capture.
2. Ask “Simulate a native sweep from 303 to 305 MHz for 3 seconds, with 1-second
   dwells at 8 MS/s. Poll until it finishes. Give me the run ID, candidate
   frequencies and times, relative power in dBFS, and healthy coverage.”
   Use `start_native_sweep` with `source="simulated"`, then
   `get_native_sweep_status` and `get_native_sweep_results`. Expect
   `completed`, healthy dwells, and a synthetic candidate. Record source,
   range, dwell, sample rate, healthy dwell count, ever-visited coverage, and
   receiver health (sample flow, drops, and discontinuities).
3. Ask “Simulate a 1-second narrow inspection at a reported candidate frequency
   using a 20 kHz channel. Tell me what it observed and keep the inspection
   run ID.” After the sweep reaches terminal status, use
   `start_signal_inspection` with `source="simulated"`, poll
   `get_monitoring_status`, and read `get_signal_inspection`. This is a
   separate synthetic capture at the selected frequency. Report any provisional
   modulation or `UNKNOWN` with its sample-flow and session status.
4. Ask “Simulate a 60-second sweep from 300 to 450 MHz with 1-second dwells at
   8 MS/s. Poll for the first healthy dwell, then cancel the sweep.” Poll for
   `cancelled` and query results and retained dwells by run ID. A second receive
   request while the sweep owns the receiver returns busy. The results describe
   the healthy coverage reached before cancellation.
5. After the runs end, relaunch the test server from the client with the same
   database paths. Ask for the runtime identity again and check the new instance
   ID. Then ask for the completed sweep, inspection, and cancelled sweep by
   their saved run IDs. Check their retained source, status, timing, and
   coverage or inspection evidence.

The [automated transport checks](observation-service.md#verification) exercise
the same workflow through an MCP SDK client. For chat acceptance, record the
actual client, server instance IDs, and run IDs from the natural-language
exchange. These runs are simulation. Live M1 acceptance checks include a
controlled three-press remote retest under the current confirmation policy,
20-minute sweep completion and cancellation, and a 30-minute fixed receive
soak. Record press timing, receiver health, and any misses or abstentions.
Short press observations may abstain on modulation. A frequency match alone
cannot establish that two observations came from the same device.
See the [M1 acceptance gates](product-spec.md#m1-reliable-observation-through-chat)
for the remaining live workflow and receiver failure checks.

## M1 Acceptance Evidence

Recorded on 2026-11-11 through the configured Codex chat client:

- A fresh server reported the canonical checkout and support for
  `surf.sweep_dwell.v4`. The completed simulated sweep, inspection, and cancelled
  sweep were retrieved through MCP after reconnect.
- Live sweep `c96e2d3a0bfe4c74bad2f49b6c66ce87` completed its requested
  1200 seconds over 300–450 MHz at 8 MS/s with 2-second dwells. It retained
  470 of 470 healthy dwells over seven complete cycles and achieved 100%
  ever-visited coverage. Reported host queue drops, sample discontinuities,
  invalid transfers, and incomplete output were zero/false. Drop accounting is
  host-queue-only; coverage remains intermittent.
- A second 1200-second requested sweep, `61f2b7ba9aa54ac3a4843acb9c15f828`,
  was cancelled after 26 seconds. Its 10 healthy dwells gave 17.7695%
  ever-visited coverage; one final partial dwell was retained but excluded from
  healthy coverage. The terminal status was `cancelled`, with zero reported host
  queue drops or discontinuities.
- Fixed receive run `c243878932d64cc0af0889fb741421cf` completed 1800 seconds
  at 304.5 MHz and 8 MS/s. It processed 14.4 billion samples with zero reported
  host queue drops, invalid transfers, or discontinuities. Sampled Rust receiver
  RSS ranged from 5.7 to 8.4 MiB without an upward trend; Python process memory
  was not sampled. A conflicting sweep was rejected as busy. A subsequent
  10-second receive run reopened successfully and completed with verified sample
  flow and no confirmed observations under the current policy. Its suppressed
  tentative tracks do not establish RF silence.
- A 10-second live narrow inspection, `e2775f9e30854a8f9ed190c803643ace`,
  followed retained sweep episodes near 352.000 MHz. It completed with verified
  sample flow and zero reported host queue drops or discontinuities. Inspector
  v4 returned `UNKNOWN` with `insufficient_structure` and an invalid carrier
  estimate. The separate capture does not establish a modulation, device, or
  same-emitter association.
- A 10-second fixed-receive health check also completed with verified sample
  flow and no reported host queue drops or discontinuities. A separate
  45-second session was uncontrolled because the known remote was unavailable;
  it does not satisfy the current-policy three-press test.
- Guided receiver setup passed through the chat's MCP tools with fresh canonical
  Python source and the verified current executable. Readiness identified a
  HackRF One. Run `d05d4f3e61ad432ea009fe64315ce741` completed the authorized
  10-second session at 304.5 MHz and 8 MS/s with 79,953,920 received and processed
  samples, zero reported host queue drops, and zero discontinuities. A readiness
  request during reception returned `busy`; a final check returned `ready` after
  release. All 154 retained observations were brief and `UNKNOWN`; they do not
  identify devices or decoded messages. Host-queue-only drop accounting, filter
  edges, and the DC mask still limit the evidence. The executable's current file
  hash was verified separately from the server's unchanged startup snapshot.

The local evidence files are
`.surf/acceptance/m1-runtime-verification-2026-11-11.json` and
`.surf/acceptance/receiver-readiness-chat-acceptance-2026-11-11.json`. They include
runtime identity, run IDs, settings, and counters and are outside Git. These
records close the live long-sweep completion/cancellation, fixed-receive soak,
and scoped guided setup checks for the tested settings.

Recorded on 2026-11-12 through the same chat workflow at 304.5 MHz and 8 MS/s:

- Controlled remote run `89f94fe9a8334fb6977f1851632e72a4` completed at 60 seconds
  under the current confirmation policy. Three separate `UNKNOWN` tracks near
  303.980 MHz began 19.0, 28.6, and 37.1 seconds into the run. The operator
  confirmed completing the agreed sequence. Correlation used the planned cue
  offsets and measured spacing, with uncertainty in individual press times.
  The reference frequency had no other confirmed tracks during the quiet
  intervals. Nearby co-timed peaks and other background activity contributed
  to 44 total confirmed tracks, all retrieved through MCP. Sample flow was
  verified with zero reported host queue drops or discontinuities.
- The idle unplug probe returned `no_device` with USB reconnection guidance.
  The probe returned `ready` after the operator reconnected the HackRF One.
- Run `f401bc723a264e15a842ac8a34bae5f2` reached its normal 60-second deadline
  with verified sample flow. Live USB removal was unverified in that window.
- The 10-second receive check `f7b9dc2ba0f14867bdeb3d58c73ad9b6` processed
  79,945,728 samples with zero reported host queue drops, invalid transfers, or
  discontinuities. The HackRF returned `ready` after release.
- The operator unplugged USB after verified sample flow in follow-up run
  `e9e1786d2c1245bab24bfa765c79b883`. The run ended `failed` after 8.5 seconds of
  a requested 60 and retained 13 observations associated with the failed run.
  A readiness probe acquired the lease and returned `no_device`. The capture
  reported a generic collection error without a final receiver summary, so
  final loss counters and exact partial coverage were unavailable.
- After reconnecting, readiness returned `ready`. Recovery run
  `1231441742884057b613ad6e23f5dd4a` completed 10 seconds with 79,953,920 received
  and processed samples, zero reported host queue drops, invalid transfers, or
  discontinuities, and no confirmed tracks. Readiness returned `ready` after
  release. This completed M1 hardware acceptance on the tested setup.

Runtime identity, operator actions, observation timings, and receiver health
are recorded in `.surf/acceptance/m1-final-hardware-checks-2026-11-12.json`.
Coordinate hardware work through one acceptance chat and obtain approval
before new live tests.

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

Each candidate group in `get_native_sweep_results` spans 50 kHz. Multiple
signals may fall in the same group. Use `strongest_track_frequency_hz`
and `strongest_episode_id` for a follow-up. The midpoint can miss a narrow
signal. The result caps output at 50 groups, while
`list_native_sweep_dwells` pages up to 50 records at a time. All sweep modulation
fields are `UNKNOWN`. A promising narrow signal can be followed with
`start_signal_inspection` once the sweep has finished or been cancelled and
reached terminal status. An active sweep keeps the receiver and the inspection
request returns busy. The current inspector accepts only a 10-40 kHz channel for
at most 30 seconds and evaluates its strongest short window. Broad or hopping
signals need another analysis method; do not force them into OOK/FSK labels.

## Storage and Failure Behavior

The collector accepts only exact schema fields and finite, bounded numbers.
Each JSON line is limited to 16 KiB. Rust caps the active track table at 64,
retained candidates at eight per dwell, planned centers at 256, and output at
1800 dwells per run. The observation database caps retained dwell rows at 5000,
capture history at 100 by default, age at 7 days, and its main file at 64 MiB.
Pruning counts are visible in `get_observation_storage_status`. Exported or
external legacy survey databases have separate policies.

Malformed output, missing completed-run dwell records, mismatched sample counts,
receiver errors, or incomplete output mark the capture failed. An unsupported
receiver metadata schema sets `session.failure.code` to
`unsupported_metadata_schema` and supplies a recovery message. Rebuild
`surf-rf`, reconnect to a fresh server, check `get_runtime_info`, and start a
new run. A completed session with zero healthy dwells is not evidence of RF
quiet. Power is peak-bin dBFS, not calibrated dBm. The old `start_survey` tool remains for compatibility
but is not the recommended long-running discovery path; it stores frame events
without this bounded dwell contract.
