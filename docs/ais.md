# AIS maritime position reports

> Demo both AIS channels without a radio. Plot reported positions and show
> each address's repeat count. Which parts of the result can I trust?

Run the broadcast example through MCP after [setup](../README.md#get-started).
Use the returned run ID for every subsequent call.

```sh
cargo build --release --locked -p surf-rf --example broadcast
```

```text
start_broadcast(application="ais", source="simulated")
get_broadcast(run_id, wait_seconds=10)
export_broadcast_report(run_id)
```

This two-second rehearsal exercises the receive chain with synthesized GMSK,
including two overlapping channels and off-center carriers. Expect three
accepted reports and two distinct Maritime Mobile Service Identity (MMSI)
values. The Class A payload comes from
[Gary Kessler's NMEA 0183 example, slides 28–29](https://www.garykessler.net/gck/NMEA%200183_Kessler.pdf#page=28).
The Class B payload is synthetic. Neither identifies a vessel heard locally.

| Simulated MMSI | Reports | Latitude | Longitude |
| --- | ---: | ---: | ---: |
| 112233445 | 2 | 29.5° | −81.1° |
| 987654321 | 1 | −32.25° | 15.5° |

## Receive with a HackRF

> Check the receiver. If available, listen for public AIS positions for
> 30 seconds. Show the receiver health and which messages passed their
> frame checks. Label everything as reported data.

Use `check_receiver`, then `start_broadcast(application="ais", duration_seconds=30)`
for an authorized hardware trial. Allow 1–120 seconds or up to 600 with
[live metadata](broadcast.md#live-metadata). Repeat
`get_broadcast` if the wait expires. Cancel with `stop_broadcast(run_id)`.
A completed capture with no accepted position reports is inconclusive.
Other AIS message types, weak transmissions, interference or the absence of
nearby transmitters can all leave this view empty. Check source, drops, gaps,
clipping and cancellation before interpreting counts.

On December 14, 2026, a 30-second live HackRF trial completed with clean
receiver health and zero accepted AIS messages. It exercised the receive
path. Positive decoding remains verified only in simulation.

## What the decoder checks

- Rust tunes to 162.500 MHz at 8 MS/s and filters the two default AIS
  channels, 161.975 and 162.025 MHz, in parallel. The 162.000 MHz tool
  parameter is the pair's midpoint. A frequency discriminator tries five
  symbol timing phases and nine frequency offsets for the 9,600 bit/s
  signal. A 1 ms per-channel guard suppresses duplicate alignment results.
  Any input gap resets both demodulators.
- The shared HDLC parser checks boundary flags, bit stuffing, octet alignment
  and the 16-bit frame check sequence before passing data to the AIS parser.
  It uses the reflected polynomial and byte order in
  [RFC 1662, section 5 and appendix C.2](https://www.rfc-editor.org/rfc/rfc1662).
  No repair or guessing is performed.
- Only 168-bit position reports of types 1, 2, 3 and 18 qualify. Signed
  longitude and latitude are converted from 1/10,000 minute units to decimal
  degrees. A report can lack usable coordinates. See
  [ITU-R M.1371-5, annexes 2 and 8](https://www.itu.int/dms_pubrec/itu-r/rec/m/R-REC-M.1371-5-201402-S%21%21PDF-E.pdf)
  and [US Coast Guard Class A report fields](https://www.navcen.uscg.gov/ais-class-a-reports).
- The receiver keeps counts, first and last frame offsets, and the latest
  available position and its own offset for up to 64 distinct reported
  addresses. Further frames for new addresses increment `omitted_frames`.
  Offsets are detector sample indices near the end of a frame. They refer
  to the capture clock, independent of the vessel's reported time. No
  message text, raw frames, audio or IQ leave the decoder.

A good frame check detects transmission errors. It does not authenticate an
address or position. Treat the plot as an experimental view of received
claims. Never use it for navigation. The offline fixture and automated tests
cover numeric parsing, noisy simultaneous channels, time gaps, malformed
frames and storage limits. They do not demonstrate reception of vessels on
a particular antenna or at a particular place.

```sh
cargo test --locked -p surf-rf --example broadcast -- ais:: hdlc::
```
