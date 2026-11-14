# Local rtl_433 IQ input evaluation

Date: 2026-11-12. Status: accepted for offline M2 evaluation and, following the
user's request to try a real capture, one coordinated bounded hardware probe.
Continuous live decoder integration remains deferred.

The later [local fixture decision](0002-local-iq-fixtures.md), explicitly
requested by the user, supersedes this document's no-file restriction solely
for bounded Rust-owned TX028 recording and offline playback.

## Decision and reason

Evaluate one bounded Rust-to-rtl_433 IQ pipe for the TX028-RS candidate before
implementing additional pulse extraction in Rust. rtl_433 already contains IQ
demodulation and pulse detection. Keeping its input limited to pulses preserves
the old process boundary but duplicates part of that established receive chain.

Rust remains the intended sole HackRF owner and observation producer. A local
decoder can consume a bounded copy through a private anonymous stdin pipe.
This differs from AetherLink's ISM handoff, which releases its own receiver and
lets rtl_433 open the radio. A handoff would suspend SURF's accepted observation
path; it is not selected for this evaluation. The direct-IQ alternative must
prove its format, resource, and evidence behavior before becoming a live path.

## Narrow exception to the IQ boundary

- Synthetic IQ is generated in Rust and can enter one pinned local rtl_433
  child. No IQ enters Python, MCP, LLM context, logs, normal stdout, or a file.
  Python may build tools and read structured test reports, never sample buffers.
  Automated subprocess test doubles may discard synthetic input or count bytes;
  they must not write sample contents to reports or files.
- The experimental API is behind an opt-in Cargo feature. The normal receiver
  and accepted M1 release executable remain unchanged. No capture is started.
- The tested child is built without RTL-SDR/SoapySDR drivers and uses a fixed
  stdin sample format, explicit sample rate, `-c 0`, `-R 0`, the TX028 profile,
  and JSON output. No radio, network source, sample recording, arbitrary profile,
  or user-supplied decoder arguments are enabled.
- Input is signed interleaved 8-bit IQ, with a bounded duration/byte count.
  Retain the worker's output caps, deadline, cancellation, strict result
  validation, failed-worker rejection, process-group cleanup, and child reap.
- Outcomes retain candidate status. No device identity, button meaning, packet
  integrity, physical health, or live compatibility follows from synthetic IQ.

## Evidence and promotion gates

Exercise the actual pinned executable with Rust-generated waveforms at the
accepted receiver's 8 MS/s and a lower-rate control. Include valid commands,
no signal, wrong/unsupported frames, framing boundaries, and tuning offsets.
Measure input volume and elapsed time; an offline throughput result is not a
live receive soak or a real-time scheduling guarantee. Exercise backpressure,
cancellation, failure, and cleanup with automated subprocess fixtures.

Batch sample offsets and sample rate belong to Rust. Decoder file timestamps
are not wall-clock RF evidence. Until finer timing is validated, a decoded
candidate can be associated only with its supplied batch/window. Never join
samples across a known capture gap or retune. Missing final health stays missing.

Before live integration: decide sample-rate/channel reduction, verify the
decoder executable fingerprint, implement a bounded asynchronous handoff that
cannot stall RX, retain explicit dropped/skipped decode windows, and test capture
association and receiver ownership. Decoder failure must not erase observations.
Ask separately before any hardware capture. Update this decision with evidence
before promoting the experimental path.

## Evaluation outcome

The opt-in experiment passes 13 synthetic waveform cases with the full pinned
decoder, including signed 8-bit 8 MS/s input, and retains explicit negative
results. The IQ frontend separates repeats into individual packets; a fixed
single-frame flex profile plus Rust's three-matching-frame check resolves this
without implementing a second demodulator. Batch throughput is promising but
does not validate a continuous receiver or mixed-signal channel isolation.
See the [measured results and reproduction](../m2-tx028.md#direct-iq-evaluation).

Recommend this path for the next bounded asynchronous integration task. The
decision remains limited to offline evaluation until the promotion gates above
are met; this is not permission to capture or route live IQ.

## Authorized first hardware probe

The user's request to try a real capture authorizes preparation and one
receive-only trial, after coordinating the physical button presses. This is a
separate opt-in development executable, built outside the accepted M1 target.
It reuses the existing native Rust receiver, FFT and observation tracker. It
holds the same per-user receiver lease as the connected MCP server, including
an inherited descriptor in the receiver child, and never interrupts an owner.

The probe keeps the accepted 304.5 MHz tuning, 8 MS/s, gains and confirmation
policy. Activity near the previously observed 303.980 MHz target may select up
to three 500 ms windows, with 40 ms of prior samples. IQ stays in bounded Rust
memory (at most 24 MB of selected IQ plus 640 kB of history), never a file.
Discontinuities discard incomplete windows and reset history; retuning is not
supported. Capacity exhaustion and incomplete windows are explicit outcomes.
The receiver stops and releases its hardware before the existing pinned,
radio-disabled rtl_433 worker decodes each window through its private pipe.
This finite post-capture experiment does not need a concurrent decoder queue.

The launcher verifies the decoder executable hash against the pinned evaluation
report before opening hardware. Automated window/gap/capacity checks and mock
native lifecycle checks must pass before the trial. Cancellation, failure and
output limits remain bounded. The launcher and chat receive metadata only.

The input is the full receiver band, not a validated isolated channel. A window's
trigger observation is temporal context, not proof that its frequency or emitter
produced a decoded message. Preserve that limitation, the Rust sample interval,
approximate host UTC anchor, and host-only drop counters in the report. Negative
results do not disprove the protocol hypothesis: window framing, repeat count,
RF conditions and the reference itself remain possible limitations. No extra
capture or automatic retry is authorized. M2 acceptance stays open.

The earlier synthetic-only restriction is extended solely for this probe. The
asynchronous integration and channel-association gates above remain required
for a production live decoding path.

The second Terminal trial exercised three complete live windows but produced no
candidate messages. Subsequent offline regression justified upstream automatic
minimum-level adaptation for weaker IQ. Current window validation requires
3–12 agreeing frames, rejects every conflict and preserves all field checks;
three button presses do not imply three transmitted frames per window. The
probe may return bounded full-band digital power and rail-count aggregates for
diagnosis, never sample arrays. These changes preserve ownership and resource
limits. The subsequent recorded trial and offline-only channel diagnostics are
covered by [decision 0002](0002-local-iq-fixtures.md) and the feature document;
the saved light-button frames do not match the reference prefix/command layout.

## Sources

- [rtl_433 pinned input adapter](https://github.com/merbanan/rtl_433/blob/0c85f7ad3566ff6aefd8aedad569d05023c0c70c/src/rtl_433.c)
- [AetherLink pinned ISM worker](https://github.com/N-Erickson/AetherLink-SDR-MCP/blob/eb749f78d0a4dfb5ce407309efdd251b10fafed2/sdr_mcp/server.py)
- [TX028 candidate evidence and existing pulse tests](../m2-tx028.md)
