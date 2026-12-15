---
name: surf-charts
description: Use the SURF MCP for SDR charts, live or saved HackRF waterfalls, survey coverage, burst discovery and decoding, broadcast reports, signal or sensor history, and simulated rehearsals.
---

# SURF charts

For a request to reopen or plot existing evidence, use the retained run. Find a
missing ID with `list_recent_sweeps` or `list_recent_inspections`. Set
`finished_only=true` and filter by `source` when known. Check the date, band
and terminal status. Report a missing record or plot explicitly. A fresh
measurement cannot recover a past event.

For a new receive request, resolve an explicit band or center and duration.
`check_receiver` checks access. Start one job at a time and keep its `run_id`.
`wait_for_capture` can wait up to 45 seconds at a time. On timeout continue
waiting within the requested job. Use the status tool to investigate stale
data or failure. Never interrupt a conflicting job without user direction.
For a rehearsal pass `source="simulated"` on the readiness check and every start.

| Question | Capture and plot |
| --- | --- |
| Where was activity, and where was the radio listening? | Use `start_native_sweep`, then `export_native_sweep_report`. Use one-second dwells for short demos at 8 MS/s. Report healthy dwells, elapsed time and the fraction visited at least once. The gaps matter. |
| How did power change across this channel? | Use `start_wide_inspection` with a 100–200 kHz span for 1–300 seconds, then `export_inspection_report`. Check `get_wide_inspection` for validity and gaps. The waterfall shows per-cell maximum FFT-bin power in relative dBFS. Replay is a six-second view of the saved aggregates. |
| What might the modulation be? | Use `start_signal_inspection` on a 10–40 kHz channel for at most 30 seconds. Get the provisional result and reason with `get_signal_inspection`. Use `export_inspection_report` for densities and traces. A density plot cannot establish a decoded symbol or a device. |
| What changed? | Choose compatible finished sweeps with the same source and settings. Call `compare_native_sweeps` in time order and include healthy exposure and any inconclusive bins. |

## Automatic investigation

When asked to survey and choose follow-ups, use `start_investigation` with
a 12–600 second budget and one to three target peaks. Pass `decode=true`
only when requested. For progress use `get_investigation(run_id,
wait_seconds=45, until_preview=true)`. Link a running wide step's
`live_report_path` immediately. Continue waiting on the same ID with
`until_preview=false`. Cancel via `stop_monitoring` when asked.

Link the final `report_path` with its embedded replayable waterfalls. Report
survey coverage, selection reasons, the time and health of each separate
capture and any skipped steps. An empty 433 MHz sweep may have a separate
fixed-band discovery when decoding is requested. Keep its findings distinct.
For a saved investigation use `get_investigation` by ID or omit the ID for
the latest. Verify the source before describing it.

## Repeating bursts

For saved timing evidence use `get_environment_memory` with a range and
optional `target_hz`. A ±5 kHz group can still mix nearby activity.
For a requested fresh investigation, check receiver readiness and use
`start_signal_investigation(frequency_hz=..., duration_seconds=180)` if
available. Omit the frequency for automatic 433.05–434.79 MHz selection.
Set `decode=true` only when requested. Poll `get_investigation` with the
same ID. Link the focused report and compare its predicted gaps with fresh
onsets. Report any excluded timing, tuning changes and decoder outcomes.
Keep spectral peaks, envelope measurements and device identity separate.

## Live and decoded plots

For a live waterfall use `start_wide_inspection(live=true, ...)`. Link
`live_report_path` as soon as the job starts. The page updates locally.
Keep waiting and export the final report for replay and PNG. A past survey
cannot produce a live or historical waterfall.

| Request | Route |
| --- | --- |
| Discover and decode bursts | Check `experimental_decode`. Use `start_discovery` over 100 kHz–2.8 MHz. Poll `get_decode_probe(run_id, wait_seconds=45)`. Link `export_discovery_report` and mention skipped windows, non-matches and host health. For the offline rehearsal use exactly 433050000–434790000 Hz with no duration. |
| Find the best follow-up | Read `suggested_followup` in a discovery export or a recurring peak from `get_signal_history`. Report the measured frequency and why it was selected. When the user requested an investigation, wait for exclusive receiver access and make one new inspection there. Keep the two intervals separate. |
| What repeated? | Use `get_signal_history` for a heatmap, interval distributions and UTC calendar. Preserve gaps and the 25 kHz grouping caveat. `get_sensor_history` shows candidate values by model, ID and channel. State the source explicitly. |
| Identify an FM service or inspect public broadcasts | Check `broadcast`. Use `start_broadcast`, then `get_broadcast(run_id, wait_seconds=45)` until terminal. Use `export_broadcast_report`. Pass `frequency_hz` for `fm-rds`, omit for `adsb`, `ais` and `aprs`. Rehearse FM at 97300000 Hz. Position reports can contain identifiers and coordinates. |
| Check a frequency reference | Use `frequency_context` for offline US references. Supply an FCC ID only if the user selected it. Keep references separate from reception evidence. |

For time series from a supported broadcast decoder, set `live=true`
and read `stream_path` on the server host. Each NDJSON line describes
a snapshot of the same run. Count only the latest values for each field.
Check the terminal record, `stream_error` and `live_updates_skipped` before
relying on a replay. Use `export_broadcast_report` for a finished chart.

For prior results first use `list_recent_discoveries` or `list_broadcasts`.
If a client disconnects during a background watch, use `get_monitoring_status`
and `list_watch_alerts` to check it. Only start a background watch on request.
Check `watch.delivery` before reporting notification status. OS submission
cannot establish visibility.

## Measured follow-ups

For a follow-up choose a **measured frequency** from `notable_detections`,
`get_signal_episodes`, or the strongest track in a candidate group. The
50 kHz bucket midpoint can miss the signal. A follow-up has its own timing
and health. For a requested decode, check `experimental_decode` and use
`start_decode_probe` once on a fresh channel. Read `get_decode_probe`, keeping
unverified candidate data separate from user labels. No automatic recapture.
For the offline sensor fixture only, use
`start_decode_probe(source="simulated", frequency_hz=433920000)` with no duration.
Read the result with `get_decode_probe(run_id, wait_seconds=10)` and label it simulated.

Return a clickable absolute Markdown link to the exported `report_path`.
Include source, status, frequency, timing and one useful observation or
limitation. Keep large arrays and raw logs out of chat. A sweep timeline
cannot substitute for a power waterfall. For a predictable waterfall demo,
use a three-second simulated wide inspection centered on 433.92 MHz.
