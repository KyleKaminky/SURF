# Receive public broadcasts

SURF can listen on a single tuning and return checked fields, sample
timing and receiver health. These are independent jobs. A previous sweep
has no stored waveform to decode.

| Application | Tuning | What can be recovered |
| --- | --- | --- |
| `adsb` | 1090 MHz | DF17 frame counts, reported address, callsign, barometric altitude, paired airborne position and direction |
| [`fm-rds`](fm-rds.md) | Choose one FM station, 87.5–108 MHz | Repeated programme identifier and service label |
| [`ais`](ais.md) | 161.975 and 162.025 MHz together | Checked maritime position reports and numeric MMSI |
| [`aprs`](aprs.md) | 144.39 MHz | Beacon counts and numeric telemetry |

## Try it

Build once in the checkout used by the MCP server. This example uses Rust
decoders and does not require the optional rtl_433 bundle.

```sh
cargo build --locked --release -p surf-rf --example broadcast
```

> Rehearse ADS-B with the simulated source. Plot positions and show
> which reported address has a callsign. Explain any blank fields.

```text
start_broadcast(application="adsb", source="simulated")
get_broadcast(run_id, wait_seconds=10)
export_broadcast_report(run_id)
```

All four simulations generate two seconds of samples in Rust. Use
`frequency_hz=97300000` for the FM simulation. Omit frequency for the
other three applications. Simulation opens no radio.

> Check the HackRF and listen for ADS-B for 45 seconds. Show the frame
> count, any callsigns or positions and a link to the local report.
> Tell me if samples were lost.

```text
check_receiver()
start_broadcast(application="adsb", duration_seconds=45)
get_broadcast(run_id, wait_seconds=45)
export_broadcast_report(run_id)
```

Hardware jobs use `hackrf-native` for 1–120 seconds, or 1–600 seconds
with [live metadata](#live-metadata). The default duration is 30 seconds.
Read the same run ID again if still starting or listening. Cancel with
`stop_broadcast(run_id)` on the owning server. `list_broadcasts` filters
previous results by application and source. `get_broadcast()` returns
the newest job, including simulations. Check source and time before
describing any saved result.

Each job shares the receiver lease and uses 8 MS/s with the tuner 500 kHz
above the nominal channel or channel pair midpoint. IQ stays in one Rust
process. Only bounded metadata crosses to Python. The newest 256 summaries,
up to 64 KiB each, live beside the observation store, normally in
`.surf/observations.broadcasts.sqlite3`. Explicit HTML exports are separate
local snapshots. They can contain broadcast identifiers and coordinates.
Charts work offline without map tiles or calls to an external service.

## Live metadata

All four decoders support `live=true`. This opt-in mode returns an absolute
`stream_path` on the MCP host at startup. A [local skill](skills.md) can
follow the file or open it later. The receiver runs independently of
any readers. The ordinary report remains available after completion.

```text
start_broadcast(application="fm-rds", frequency_hz=97300000, source="simulated", live=true)
get_broadcast(run_id, wait_seconds=10)
export_broadcast_report(run_id)
```

This rehearsal yields eight progress updates over two sample seconds.
The service label is initially unknown and later reads `SURF FM`. For
hardware use `check_receiver` first. Keep the starting chat open, wait
up to 45 seconds at a time and check the terminal status. Another server
on the same database can read checkpoints about every five seconds.
`progress_stale` indicates a gap of more than ten seconds since progress.

### Stream contract

The local file contains one [JSON record](../schemas/broadcast_stream.v1.schema.json)
per newline. Each object carries
`schema="surf.broadcast.stream.v1"`, `run_id`, `source`, `application`,
`frequency_hz`, `center_freq_hz`, `duration_seconds`, `started_at` (Unix
seconds), `provenance` and `status`. Records use the same fields as
`get_broadcast`, excluding the local path. Ignore an unterminated line
until its newline arrives. Require the same run, application and source.

| Stage | What to read |
| --- | --- |
| `starting` | The receiver has been reserved. Wait for verified samples. |
| `listening` or `stopping` | `result`, `sample_seconds`, `sample_end_exclusive`, `sample_discontinuities` and `receiver_health` when available. |
| `completed`, `failed` or `cancelled` | `finished_at`, `decode_outcome`, any `failure_stage`, available `result` and `final_receiver_health`. Missing counters remain unknown. |

- Each update is a snapshot. Never sum counters across lines. Use the
  current result and retain distinct sample times for a history. Between
  snapshots a later measurement can supersede an earlier one. FM RDS
  can reset on a new programme ID or discontinuity.
- The sample rate is 8 MS/s. Divide an absolute sample offset by
  `sample_rate_hz` for seconds since the start of the sample stream.
  `sample_end_exclusive` includes known gaps. Processed `sample_seconds`
  excludes them. Keep evidence on opposite sides of a gap separate.
- Hardware emits roughly one update per sample second. A slow writer
  can miss intermediate records. Check `live_updates_skipped` and
  `stream_error` independently of receiver loss. A missing terminal
  line, writer failure or stalled preview requires checking
  `get_broadcast`. Discard provisional fields if the executable changed
  or the decoder result was invalid. Never execute decoded text.
- Files are created with mode 0600 under `broadcast-reports/` beside
  the observation store. Each contains at most 600 progress lines plus
  startup and terminal records, each up to 64 KiB plus its newline.
  These explicit exports can contain identifiers and locations. They
  remain until removed independently of database retention.

## Reading ADS-B results

The Rust detector looks for the Mode S [preamble and pulse timing](https://mode-s.org/1090mhz/content/introduction.html)
at each sample offset. It accepts [112-bit DF17 messages](https://mode-s.org/1090mhz/content/ads-b/1-basics.html)
with a passing [24-bit CRC](https://mode-s.org/1090mhz/content/ads-b/8-error-control.html).
It performs no bit repairs. A failed timing alignment can overlap a
successful one, so the rejection count cannot estimate packet loss.

- Each of the first 64 addresses has a frame count and first and last
  sample offsets. Later frames for additional addresses count as omitted.
  CRC verifies consistency. Identities and broadcast fields remain untrusted.
- Type codes 1–4 can supply a [callsign](https://mode-s.org/1090mhz/content/ads-b/2-identification.html).
  Type codes 9–18 can supply barometric altitude with Q=1 and an
  [airborne position](https://mode-s.org/1090mhz/content/ads-b/3-airborne-position.html).
  Position requires complementary odd and even frames for the same address,
  at most ten sample seconds apart on a continuous stream, with compatible
  longitude zones. A single frame cannot supply an absolute position here.
- Type code 19 can report [airborne velocity](https://mode-s.org/1090mhz/content/ads-b/5-airborne-velocity.html).
  Subtypes 1 and 2 encode horizontal components for ground speed in knots
  and true track. A zero vector has no course. Subtypes 3 and 4 can provide
  magnetic heading when the status bit is set. Unknown values remain blank.
- Each field retains its own sample time. The ordinary broadcast chart shows
  the latest fix per identifier, with independent axes. It gives no receiver location, range or
  navigational assurance. Missing fields remain blank. This application
  excludes 978 MHz, surface positions and identity lookups.

Read status and health first. Host queue drops, discontinuities, clipping
and invalid transfers affect coverage. Zero host drops cannot establish
lossless reception upstream. A completed `no_message` result means no
supported message passed during these samples. An unavailable executable,
failed capture and cancellation have their own statuses.

## Verification

The ADS-B simulation exercises published examples from Junzi Sun's
*The 1090 Megahertz Riddle* linked above. One address returns `KLM1023`.
Another returns 38,000 ft and approximately 52.2572°, 3.9194°. A damaged
frame is rejected. Automated tests cover gap handling, every single-bit
CRC mutation of the identification example, all four simulated applications
through MCP stdio, local HTML export and retrieval after server restart.

On 2026-12-14 the HackRF One yielded 11 checked DF17 frames from two
addresses, one paired position and no callsign in 40 seconds. A separate
12-second 92.5 MHz run recovered 136 checked groups with PI `2C40` and
25 matching service cycles for `Altitude`. AIS (30 s) and APRS (55 s)
returned no supported messages. These four runs reported zero host drops,
invalid transfers and sample discontinuities. The AIS and APRS positive
controls remain synthetic. No live identity or field was independently
verified.

A ten-minute hardware run on the same day yielded 910 checked frames
from 11 addresses in 599.92 sample seconds. Seven addresses had paired
positions. After separating the renderer, a fresh 30-second ADS-B run
yielded 71 checked frames from two addresses. The external consumer
retained ten positions for one address and completed replay offline.
A separate 12-second FM RDS stream yielded 136 checked groups and the
service label `Altitude`. Both new runs reported zero host drops, invalid
transfers, discontinuities and skipped stream updates. All four formats
also passed simulated stream checks through MCP stdio.
