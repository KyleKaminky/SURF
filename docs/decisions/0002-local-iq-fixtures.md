# Bounded local IQ fixtures for the TX028 investigation

Date: 2026-11-12. Status: accepted by the user's explicit request to record IQ
so decoder iteration does not require repeated button presses and captures.

## Decision

Extend the opt-in TX028 development probe with local recording and offline
playback. This is a narrow exception to the prior no-IQ-files rule, not a general
recorder or a change to the accepted M1 receiver. Rust remains the sole live
receiver owner and the sole reader/writer of sample files. Python, MCP and the
LLM receive filenames, checksums and bounded structured metadata only. No sample
bytes are uploaded or copied into chat, logs, Python objects or normal stdout.

## Recording contract

- Recording is explicitly requested with `--record-dir` for one coordinated
  capture. Existing capture behavior remains memory-only when it is omitted.
- Save only the existing selected complete windows: at most three 500 ms
  windows of signed interleaved 8-bit IQ at 8 MS/s, at most 24,000,000 sample
  bytes total. This is selected coverage, not a continuous 30-second recording.
- Save beneath the canonical repository's ignored `.surf/iq/` directory, in a
  fresh directory. Do not overwrite fixtures. Use private directory/file modes
  (0700/0600). Retain until the user deletes the fixture directory; no automatic
  pruning, upload, background capture or automatic capture retry is introduced.
- Reserve the destination before opening hardware. Write selected IQ after RX
  stops, before attempting decoding, so decoder failure does not lose the fixture.
  Publish a complete metadata manifest only after all files are written. A partial
  bundle without a complete manifest is not replayable.
- Record capture identity/source, approximate host UTC anchor, settings, sample
  offsets, trigger observations, original terminal status and host health, plus
  per-file byte counts and SHA-256. Add the cached optional `sha2` Rust dependency
  for integrity verification; never calculate sample hashes through Python.

## Offline playback contract

Rust reads and verifies a bounded manifest and at most the same three windows,
checks lengths, sample alignment, fixed relative filenames and SHA-256, then
passes one window at a time privately to the pinned radio-disabled decoder.
Reject incomplete/corrupt/oversized fixtures and sample-file symlinks. Manifest
size is capped at 512 KiB. No receiver lease, native library open, tuning, stream
or RF transmission occurs during playback. "Replay" means offline analysis,
never over-the-air replay.

Reports explicitly identify recorded playback and retain the original capture
source, status and health rather than presenting it as current/live reception.
New decoder provenance is separate from recording provenance. The existing
sample/worker/output/time bounds, candidate-field validation and uncertainty
remain in force. Full-band input does not establish a decoded emitter's exact
frequency. An old fixture may be replayed against a newly prepared decoder.

## Completion evidence

Use Rust-only synthetic fixture round trips, corruption/truncation/oversize and
path checks, and actual decoder playback without native hardware access before
the next coordinated recording. Confirm the accepted M1 executable is unchanged.
Historical memory-only captures cannot be recovered. New recording capability
and offline tests do not establish fan protocol compatibility or M2 acceptance.

## Recorded-fixture diagnostics (2026-11-13)

The first saved hardware fixture reproduces the non-match. An offline-only
diagnostic example reuses the existing Rust inspector's 40 kHz channel filter
and 125 kS/s output, then applies one constant digital gain per window before
CS8 quantization. The callback carries samples only between Rust components;
it adds no Python/MCP route, receiver owner, live decoder or file export. Its
delay-compensated sample-center estimates remain window context, not packet
timestamps. Synthetic weak signals and negative controls test this reuse.

A fixed rtl_433 `-A` analysis mode can additionally remove the reference prefix
filter solely to examine the mismatch. It preserves the timing and 25-bit row
constraints and returns at most twelve unvalidated numeric frame slices and
twelve pulse/gap histograms with at most sixteen bins each. Prefix/middle/tail
slices carry no validated address or command meaning. The normal decoder's
prefix, command and repetition checks are unchanged. Decoder diagnostic text,
links and pulse order are discarded in Rust. This diagnostic mode alone raises
the bounded stderr budget to 64 KiB; stdout remains 4 KiB and the child deadline
remains two seconds, with the same cleanup and failed-worker rejection.
