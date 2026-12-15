# Rust Receiver Foundation

This milestone implements a fixed-frequency receiver, a deterministic test harness,
and a DSP benchmark. It does not complete the survey/watch service roadmap.

## Capture Architecture

```text
libhackrf callback (library USB thread)
  -> copy signed interleaved IQ into a preallocated block
  -> bounded ready queue
  -> main capture/DSP worker consumes samples into a reusable FFT frame
  -> typed observation -> NDJSON stdout
  -> recycle block into free queue
```

The callback never performs FFTs, serializes data, logs, or waits for a consumer.
Ordinary captures use eight 256 KiB blocks (2 MiB). The finite burst probes
use sixteen (4 MiB) after live trials exhausted the smaller queue during
fixed listening at 8 MS/s. libhackrf's internal buffers are additional.
If all blocks are occupied, incoming blocks are dropped and
their sample counts are recorded. Callback offsets advance across these drops.
The worker never combines samples on opposite sides of a known gap in one FFT.
The receiver reports invalid transfers instead of reading malformed buffers.

The direct backend owns init/open/start/stop/close/exit. Process-local exclusivity
prevents concurrent instances from tearing down each other's libhackrf lifecycle;
USB device ownership across processes is enforced by libhackrf/libusb. The dynamic
library and boxed callback context outlive stream shutdown. The ABI follows the
[official libhackrf header](https://github.com/greatscottgadgets/hackrf/blob/main/host/libhackrf/src/hackrf.h).

`--source hackrf` remains the original CLI backend for Python compatibility.
`--source hackrf-native` selects direct reception. Firmware is not modified.
An explicit `--hackrf-library` is trusted executable code and belongs in operator
configuration, not in LLM-provided tool arguments.

## Timing, Measurement, and Shutdown

- Capture deadlines use a monotonic clock and begin after source initialization.
- SIGINT/SIGTERM set a cancellation flag checked during sample reads and stdout writes.
- Read stalls fail after two seconds; no silent reconnect or infinite retry occurs.
- Native capture keeps one stream open until completion, cancellation, or failure.
- CLI shutdown first requests SIGINT; after 500 ms it falls back to kill/wait.
- Native shutdown stops RX before collecting the final counters and closing the device.
- Pipe output is nonblocking, so a stalled consumer cannot prevent cancellation.
  Consumer slowness can still cause IQ queue drops, which are reported. On cancellation,
  a partially written final JSON line is possible; consumers must reject incomplete lines.

Timestamp = approximate host startup UTC + callback sample index / sample rate.
This is not hardware timing. USB/device losses not exposed by libhackrf cannot
be reconstructed. `dropped_samples` counts host queue overflow only. Startup delay
and receiver oscillator error are not calibrated. Simulation runs as fast as it
can; its timestamps follow simulated sample time, not wall-clock pacing.

`power_db` is peak-bin power with Hann coherent-gain normalization. A unit-amplitude,
bin-centered complex tone measures 0 dBFS. Off-bin tones exhibit window scalloping;
wideband signals distribute power across bins. This is not total channel power or
dBm. Historical values from the former FFT normalization are not comparable.

Default events still represent per-frame detections of the strongest region. Burst duration
now includes the first frame, uses sample time, and resets on silence or a known gap.
The old peak-count modulation guess has been removed: current outputs use UNKNOWN.
The opt-in [observations mode](observations.md) now detects multiple regions and
merges them into bounded capture-local tracks; it uses a separate JSON schema.

## Offline Validation

Run from the repository root:

```sh
cargo test -p surf-rf
cargo fmt --check
cargo clippy -p surf-rf --all-targets -- -D warnings
cargo bench -p surf-rf --bench detector
```

Tests cover seeded noise, DC plus an off-center tone, FFT-size-independent tone
power, OOK on/off timing, alternating FSK tone positions, queue overflow/recycling,
malformed callbacks, invalid CLI parameters, stdout event framing, sample timing,
SIGTERM, an unread stdout pipe, and a missing native library.

The C ABI fixture compiles with `cc` and exercises actual dynamic loading, callback
invocation from a C thread, signed IQ conversion, quiet-stream deadlines, disconnects,
and stop/close/exit order. These tests do not substitute for real USB validation.

Development measurements on this host (2026-10-29, Rust 1.96 release build):

| Detector | FFT size | Frames | Elapsed | Throughput |
| --- | --- | --- | --- | --- |
| Original | 2048 | 50,000 | 1.856 s | 55.2 MS/s |
| Reusable buffers/scratch and selection-based noise estimate | 2048 | 50,000 | 1.183 s | 86.6 MS/s |

About 1.6x in this particular synthetic DSP-only benchmark. Input is seeded noise
plus a fixed tone after 1,000 warm-up frames. It excludes capture, conversion, JSON,
storage, and classification. This is a single before/after measurement, not a
guarantee of sustained receiver throughput. Repeat on the target machine.

## Hardware Acceptance

The native backend subsequently passed a 30-second live receive test at 8 MS/s
with zero reported host queue drops or sample discontinuities, followed by interrupt
and immediate-reopen checks. A 45-second capture near 304 MHz observed three
remote-correlated bursts. These tests used the original frame-event mode.
Observation mode subsequently passed the controlled three-press test described in
[signal observations](observations.md). The later confirmation filter was
exercised in the 2026-11-12 controlled chat test. A 30-minute fixed receive soak
at 304.5 MHz and 8 MS/s completed with zero reported host queue drops or
discontinuities, stable sampled Rust RSS, and a successful short reopen check. See the
[M1 acceptance record](native-sweeps.md#m1-acceptance-evidence). Host queue
accounting does not establish device-side loss rates.

A live USB unplug through chat ended the capture with a failed status and
released the receiver. A short capture verified sample flow after reconnection.
The interrupted capture retained observation metadata and reported a generic
error. Final receiver counters were unavailable.

To repeat a soak, start with a short capture at 8 MS/s, then a 30-minute run:

```sh
cargo build --release -p surf-rf
./target/release/surf-rf --source hackrf-native \
  --center-freq-hz 434100000 --sample-rate-hz 8000000 \
  --burst-threshold-db 18 --duration-seconds 1800 \
  > /dev/null
```

The redirected output is structured JSON events only. Check stderr's final
`capture_summary`, CPU/memory behavior, received/processed sample counts, and drops.
Repeat with a known source, cancellation, disconnect, and immediate reopen.
Zero detections alone is neither a failure nor proof of a quiet RF environment.

## Next Milestones

1. Bounded reconnect with explicit coverage gaps.
2. Validate the new multi-region observation tracker on hardware, then improve adaptive thresholds.
3. Rust survey scheduling with retune settling, overlapping coverage, and SQLite batches.
4. Actual MCP client integration against the persistent service, with job lifecycle tests.
5. Frequency watches and a concrete notification channel.
6. Validated modulation/signal-family classifiers using labeled observations.

The Python survey runner has not been migrated in this milestone. Its per-dwell
subprocesses, cancellation, and status handling are still prototype behavior.
