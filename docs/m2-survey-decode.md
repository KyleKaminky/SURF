# Bounded survey-to-decoder trial

Date: 2026-11-14. Requirement: R4, preserving R1–R3 and R8. This is a
development experiment, not M2 acceptance or a continuous MCP decoder.

## Why this target

The user prioritized a general survey-to-decode workflow. Two metadata-only
60-second scans found one brief candidate at 433.937486 MHz in the more
sensitive pass. The earlier pass did not observe it. Neither scan saved IQ, so
that event could not be decoded later. Local scan metadata is under
`.surf/acceptance/433-band-scan-2026-11-14/`.

## Reusable path under test

`survey_decode_probe` parameterizes the bounded Rust probe with a center,
target and detection threshold. It holds the SURF receiver lease, selects at
most three complete 500 ms target-triggered windows, and releases the HackRF
before decoding. The existing Rust inspector isolates a 40 kHz target channel
and supplies 125 kS/s signed 8-bit IQ to the pinned, radio-disabled rtl_433
child through private stdin. The built-in decoders run with the default config
disabled. Python handles bounded reports and verifies binary fingerprints.
No IQ is saved to disk or exposed through Python, MCP, stdout or chat.

The probe preserves RF observations, receiver health, skipped windows and
worker outcomes. A decoder record is an unverified candidate with same-capture
channel/window context; it does not establish identity or packet time. The
normal production receiver and MCP path are unchanged.

The trial command was:

```sh
python3 -B tools/m2/survey_decode.py \
  --center-freq-hz 434500000 --target-freq-hz 433937500 \
  --threshold-db 12 --duration-seconds 120 \
  --output /private/tmp/surf-survey-433-2026-11-14.json
```

## Live result

The 120-second capture completed with verified sample flow and zero reported
host sample drops, invalid transfers or sample discontinuities. Strong brief
tracks appeared near 433.9375 MHz at about 16.47, 59.47 and 102.47 seconds.
Each spanned about 335 ms with 530–542 detection frames. Their roughly
43-second spacing is repeatable RF activity, not proof of a sensor or neighbor.

Two selected windows covered strong tracks; the third was spent on a nearby
three-detection track. The filtered-channel inspector returned `UNKNOWN` and
`insufficient_structure` for all three. The pinned rtl_433 built-in decoder
run completed for each and returned `no_message`. No worker failure or malformed
output was reported. This is a non-match under the tested channel, sample rate,
decoder and threshold configuration. It does not rule out an unsupported
protocol, different modulation, insufficient input quality or another receiver
configuration.

The low-evidence window exposed a budget issue. The generic probe now requires
24 target detections before spending a window, while the TX028 trial retains
its original confirmation policy. This change has an automated regression test
and was not live-retested. No capture was retried automatically. The report was
copied to `.surf/acceptance/m2-survey-decode-433-2026-11-14.json`; it
fingerprints the code and decoder used in the actual trial.

## Return path

Focus the first survey-to-decode integration on a known controllable device
with an existing decoder so fields can be independently checked. Then promote
the bounded handoff into SURF's receiver/controller and expose associated
decoded candidates and explicit no-message/failure outcomes through MCP chat.
Before continuous integration, prove asynchronous backpressure, retune/gap
handling, decoder provenance and same-capture association. The anonymous
433.9375 MHz activity can inform diagnostics but cannot validate M2.
