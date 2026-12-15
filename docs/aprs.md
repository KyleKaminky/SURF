# APRS telemetry and beacon counts

> Try the simulated APRS receiver. Chart the five raw channels, show
> the eight digital flags, and tell me how many beacons passed the checks.

After the [basic setup](../README.md#get-started), build the shared
receiver and restart the MCP client if needed.

```sh
cargo build --release --locked -p surf-rf --example broadcast
```

Run these tools in order with the returned run ID.

```text
start_broadcast(application="aprs", source="simulated")
get_broadcast(run_id, wait_seconds=10)
export_broadcast_report(run_id)
```

The two-second offline waveform has a 1.35 kHz carrier offset and unequal
tone levels. Expect two accepted frames. One is a beacon. The other is
numeric telemetry with sequence 042, samples 123, 45, 255, 0, 7 and
digital flags `10110001` (177). The report preserves leading zeroes on
the sequence number and digital flags.

For hardware, check the receiver first. Then use
`start_broadcast(application="aprs", duration_seconds=60)`. Hardware runs
take 1–120 seconds or up to 600 with [live metadata](broadcast.md#live-metadata).
Poll `get_broadcast` again after a timeout, or cancel
with `stop_broadcast(run_id)`. The radio listens on
[144.390 MHz in North America](https://www.aprs.org/APRS-docs/).
Radio traffic varies. Check sample flow, gaps, clipping and host drops.
An empty result only means no supported packets passed during the run.

## What counts

Rust filters the channel 500 kHz below tuner centre, discriminates FM,
then compares [Bell 202 tones at 1,200 and 2,200 Hz](https://files.tapr.org/psr/psr128.pdf#page=13)
at 1,200 bits per second. It checks multiple symbol phases and tone
balances. A packet needs a complete HDLC frame with valid 16-bit FCS
and AX.25 UI control and protocol bytes. The parser follows chapters
3, 8, 9 and 13 of the [APRS Protocol Reference](https://www.aprs.org/doc/APRS101.PDF).

- `beacon_frames` counts position report layouts starting with `!`, `=`,
  `/` or `@`, including compressed reports. Only the layout is checked.
  The receiver keeps no coordinates, addresses, messages or comments.
- `telemetry_frames` counts `T#` reports with a three-digit sequence,
  five three-digit unsigned byte values and eight digital flags.
  The first 32 rows are retained. `omitted_frames` counts additional
  telemetry rows. The values have no inferred physical units.
- `valid_frames` sums those two counts. Other formats, including Mic-E,
  are outside this subset. Packet counts include repeat receptions and
  can come from multiple senders. They cannot establish a device count.
- Sample offsets indicate approximate end-of-frame detection at 8 MS/s.
  A 125 ms suppression period prevents repeated detection of a single
  frame by adjacent timing hypotheses. A sample gap clears filter,
  timing and partial frame state. Previously complete counts remain.

The automated IQ test adds noise, changes starting phase and drops a
block inside the telemetry frame. The incomplete record is discarded and
the following beacon is still recovered. Separate tests check corruption,
payload filtering, row limits and metadata validation.
