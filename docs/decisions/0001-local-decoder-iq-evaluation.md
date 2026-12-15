# Local rtl_433 IQ input evaluation

Originally accepted on 2026-11-12 for offline M2 evaluation and one
coordinated hardware probe. The [December 14 update](#opt-in-mcp-probe-2026-12-14)
covers the explicit, bounded MCP workflow. Continuous decoding remains deferred.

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

## Bounded survey-to-decoder probe (2026-11-14)

The user now prioritizes a general survey-to-decode workflow and requested a
decode attempt for a brief, unidentified 433.9375 MHz observation. The earlier
survey saved metadata only, so that event cannot be decoded retroactively. One
new, finite receive-only trial may reuse the existing Rust probe with an explicit
center and target frequency and rtl_433's built-in decoder set. This extends the
development experiment, not the normal MCP receiver or production decoder path.

The probe still holds the shared receiver lease, limits reception to 120 seconds,
selects at most three complete 500 ms windows, discards windows across gaps,
releases hardware before running the decoder, and keeps IQ only in Rust memory
and a private pipe to the pinned, radio-disabled child. No IQ files, Python/MCP
sample route, automatic retry, or concurrent decode queue are added. The existing
Rust inspector reduces each selected full-band window to a 40 kHz target channel
at 125 kS/s. This narrows the association claim to that channel and window; it
does not prove which emitter transmitted a decoded packet. The launcher checks
the decoder executable hash and radio-disabled build before opening hardware.

Decoder JSON is size limited and parsed into bounded scalar fields; malformed,
failed, timed-out, unavailable, and no-message results remain explicit. Any
records are labeled unverified decoder candidates. A sporadic unidentified signal
cannot complete M2: useful fields still need independent device/command validation
and delivery through the normal SURF chat workflow. Keep the existing promotion
gates for an asynchronous continuous decoder path.

The first 120-second live trial retained two strong target windows but no
built-in decoder records. A third window was spent on a marginal nearby track;
the generic trigger now waits for 24 detections before consuming a window, with
no automatic live retry. See the [trial report](../m2-survey-decode.md).

## Opt-in MCP probe (2026-12-14)

The bounded survey probe can now be started, inspected and cancelled through
chat. The controller acquires the same receiver lease before scheduling a job.
The Rust child inherits it and keeps it until exit, including deferred shutdown.
Hardware reception finishes before a decoder child starts. No raw IQ, filenames,
executable paths, decoder switches or arbitrary profiles are accepted from MCP.
There is no automatic retry, disk recording, parallel radio access or continuous
decoder queue. The ownership and resource limits above still apply.

The separate local preparation command verifies the pinned source archive,
disables receiver backends and tests both a valid synthetic sensor frame and
a corrupt checksum before publishing a local binary hash manifest. The MCP
controller verifies the prepared binaries before launching and after processing.
The same synthetic control is available explicitly through chat as simulation.
Rust generates it in memory, bypassing all hardware and trigger selection.

Only bounded summaries of RF observations, health, trigger associations and
selected scalar decoder fields persist in the probe sidecar. A protocol claim
remains provisional, even when rtl_433 reports a successful checksum. The
[walkthrough and verification limits](../m2-survey-decode.md) distinguish the
synthetic sensor result from the live RF non-match. M2 and continuous decoding
retain their separate acceptance gates.

## Automatic discovery and controlled remote tests (2026-12-14)

The user requested automatic discovery with decoding and renewed work on
their TX028 remote. Two explicit modes reuse the existing in-memory window
budget. Neither mode records samples, routes IQ to the model or runs a
decoder before reception stops.

- Discovery selects qualifying tracks within one user-specified band on
  one tuning for up to 300 seconds. Selection uses a measured channel per
  burst instead of a fixed target. The 40 ms pretrigger history and three
  500 ms windows are unchanged. Gaps invalidate incomplete windows. There
  is no continuous queue, background reacquisition or automatic retry.
- The controlled remote mode uses 303.98 MHz for 5–60 seconds. Besides
  the built-in decoders, Rust may feed the same 40 kHz filtered channel
  to the existing fixed TX028 analyzer. Only bounded timing counts,
  candidate rows and reference outcomes leave this diagnostic. No
  arbitrary profiles, arguments, command assertions or transmitter control.

The local store retains at most 256 summaries of 64 KiB each. These settings
support comparing sessions within a fixed storage budget. Rebuild the
optional bundle after upgrading. A manifest revision prevents a previous
runner from silently accepting a job it cannot perform.

## Requested investigation loop (2026-12-15)

The requested [focused investigation](../investigations.md#follow-a-repeating-signal)
allows up to three sequential fixed passes in one 12–300 second request.
One lease covers the whole operation. Each child exits before the next
starts. Each pass has its own 120-second cap and the same three-window
limit. This includes an optional fixed discovery or single timing recovery.
Standalone probes retain their single-pass behavior.

In focused mode, Rust can select repeats within 5 kHz of a target after
five hits in 40 ms. It measures the envelope and spectral structure in a
16 kHz or 10 kHz channel after reception. Only scalar summaries leave the
probe. Without explicit decoder intent no rtl_433 worker runs. When requested,
the pinned worker receives the selected channel over the existing private
pipe. No additional IQ owner, disk recording, profile or transmit capability
is introduced. Old bundles can still run the original commands. They cannot
start a focused investigation until rebuilt.

## Sources

- [rtl_433 pinned input adapter](https://github.com/merbanan/rtl_433/blob/0c85f7ad3566ff6aefd8aedad569d05023c0c70c/src/rtl_433.c)
- [AetherLink pinned ISM worker](https://github.com/N-Erickson/AetherLink-SDR-MCP/blob/eb749f78d0a4dfb5ce407309efdd251b10fafed2/sdr_mcp/server.py)
- [TX028 candidate evidence and existing pulse tests](../m2-tx028.md)
