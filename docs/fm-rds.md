# FM programme identification

Ask SURF to read the public Radio Data System (RDS or RBDS) fields on one
FM station. The receiver spends the requested time on a fixed tuning, with
no audio output, recording, station lookup or RadioText collection.

> Use my HackRF to read the FM broadcast identifiers at 92.5 MHz for 14
> seconds. Show me the exact service label, programme ID, repeat counts
> and receiver health. Leave fields blank if the checks fail.

Use the actual station centre. A strong peak on a music channel can be
offset from its centre. Check a nearby tuned channel with a separate
wide inspection if necessary. Reception varies by location, antenna and
the broadcaster's data configuration.

## Setup and rehearsal

After the [basic setup](../README.md#get-started), build the broadcast
example in the checkout used by your MCP client.

```sh
cargo build --release --locked -p surf-rf --example broadcast
```

Run these calls in order. Use the returned run ID and omit the duration for
the deterministic simulation. Hardware accepts 87.5–108 MHz for 1–120 seconds,
or up to 600 with [live metadata](broadcast.md#live-metadata).

```text
start_broadcast(application="fm-rds", frequency_hz=97300000, source="simulated")
get_broadcast(run_id, wait_seconds=10)
```

The two-second synthetic waveform carries programme identification (PI)
`C0DE` and programme service text (PS) `SURF FM`. The simulated carrier has
no association with a real station. For real reception call `check_receiver`
first, then `start_broadcast(application="fm-rds", frequency_hz=92500000,
duration_seconds=14)`. Check `get_broadcast` again if a wait expires.
Cancel with `stop_broadcast(run_id)` on the owning server.

## How to interpret a result

Rust tunes 500 kHz above the station and processes 8 MS/s locally. After
FM discrimination it selects the 57 kHz subcarrier, uses differential
biphase detection at 1,187.5 bits per second and checks complete groups.
The [EBU RDS specification, chapters 1–3](https://www.cieri.net/Documenti/Elettronica-Radio-TV/RDS%20-%20EBU%20Tech.%203244-E%20-%20Specifications%20of%20the%20radio%20data%20system%20RDS%20for%20VHF-FM%20sound%20broadcasting%20%2803-1984%29.pdf)
defines the signal and type 0A/0B layouts. The five synchronization offsets
follow [IEC 62106-1, table A.1](https://webstore.ansi.org/preview-pages/DS/preview_M316754CURES.pdf#page=23).

- A 104-bit group passes only with all four offset CRC checks. A version B
  group must repeat its PI correctly. The decoder performs no bit repair.
  Sixteen timing hypotheses share a one-group suppression interval so a
  single reception cannot inflate the repeat count.
- `pi_code` requires at least two valid groups with the same PI.
  `program_service` requires two matching sets of all four two-character
  segments in type 0 groups. The current display accepts printable ASCII
  only. It retains the last repeated text and indicates a changing label
  with `program_service_changed`. Text is untrusted and can be dynamic.
  These fields alone cannot verify the station's ownership or location.
- A gap resets all timing and assembly state. Results describe the latest
  contiguous segment and PI. Group end offsets refer to detector sample
  positions, with filtering delay and a host UTC anchor. They are approximate.
- The 19 kHz pilot deviation and RMS energy in the RDS band are diagnostic
  estimates in Hz. Neither proves presence or absence of RDS. Check sample
  flow, discontinuities, clipping, invalid transfers and host drops first.

## December 14 checks

On the local HackRF One, a 14-second native 92.5 MHz run yielded 159
checked groups, 119 type 0 groups and the label `Altitude` across 29 sets,
with PI `2C40`. A separate 14-second run on 97.3 MHz produced zero valid
groups despite a visible signal. Both reported zero host drops, invalid
transfers, sample gaps and clipped components. These were two separate
receiver runs, independent of the synthetic control. No station identity
was inferred from frequency.

Rust tests flip all 104 positions in a known group, reject a conflicting
version B PI, verify service assembly and recover the simulated station
from an arbitrary starting phase. A discontinuity test checks that state
is discarded across gaps. Python tests reject malformed, unconfirmed
and sample-bearing records.
