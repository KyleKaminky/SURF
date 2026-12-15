# Discover and decode bursts with rtl_433

SURF can discover bursts across one band and try rtl_433 on those same
bursts. A separate channel probe focuses on one known frequency. Both
workflows use fresh reception. Older sweeps retain metadata only.

## Prepare once

From the repository root with uv, Cargo, CMake, a C compiler and curl installed,
run the following command. It fetches the pinned upstream source archive,
verifies its SHA-256 digest before extraction, builds with radio backends
disabled and checks a synthetic weather sensor frame, a bad checksum
and a simulated band discovery.
Setup does not open the receiver.

```sh
uv run --frozen python tools/m2/prepare_decoder.py
```

For an existing copy of the same tarball, add `--archive /path/to/rtl_433.tar.gz`.
The optional executables and their local hash manifest live in
`.surf/decoder/`. A system rtl_433 installation is unnecessary.
`check_receiver` reports `experimental_decode` separately from hardware
access and validated protocol support. Missing or changed executables return
`unavailable` before a probe can listen. A mismatch after reception suppresses
decoder claims and preserves available RF observations.

## Discover and decode in one pass

> Use my HackRF to explore 433.05–434.79 MHz for 90 seconds. Try decoding
> the bursts you find. Which channels repeated, what reached the decoder,
> and what might we have missed? Show me the discovery report.

```text
start_discovery(start_freq_hz=433050000, end_freq_hz=434790000, duration_seconds=90)
get_decode_probe(run_id, wait_seconds=45)
export_discovery_report(run_id)
```

Repeat the read on the same job until terminal before exporting. To cancel
use `stop_decode_probe`. One fixed tuning covers 100 kHz to 2.8 MHz for
1–300 seconds at 8 MS/s. SURF places the tuner 130 kHz beyond the band to
avoid the DC mask and outer filter edges. For a broader search use a
[native sweep](native-sweeps.md) first and explicitly select a sub-band.

At the 24th detected FFT frame on a track in the band, SURF checks whether
the onset is still inside the 40 ms history. It skips tracks present on the
first FFT at startup or after a sample gap and those within 20 kHz of
a previous selection. A simultaneous
tie favors the stronger peak. Only one window can be collecting at once.
Up to three complete 500 ms windows can reach the decoder. Each is filtered
around its **measured frequency at selection** after reception stops. The
final track mean can differ. Each attempt links to a track by capture ID,
observation ID and sample offset. A gap discards unfinished windows.

Check `selection` for skipped triggers, `discarded_partial_windows` for
incomplete windows, and `target_observations` for up to 30 in-band tracks.
The result also reports up to three neighboring tracks. Short detections
below 24 hits can appear without a trigger. Interference and nearby peaks
can split one transmission into several tracks. Detection and storage
limits can hide activity. There is no automatic recapture.

For a completed hardware discovery with clean sample timing, the report
can suggest a measured frequency to revisit. It selects the strongest
peak among 25 kHz groups with separate onsets in the displayed tracks.
The same [interval rules](history.md#activity-over-time) apply. Two live
trials lasting 100 and 135 seconds selected three half-second windows in
total, with no accepted messages. The latter omitted one observation
update. Neither result rules out nearby sensors.

**Hardware-free rehearsal.** Ask “Run the simulated 433.05–434.79 MHz
discovery. Show the candidate, the checksum control and the repeat.”

```text
start_discovery(start_freq_hz=433050000, end_freq_hz=434790000, source="simulated")
```

The two-second simulated sample stream goes through the actual FFT,
tracker, selector, channel filter and pinned decoder. A synthetic Acurite
message near 433.92 MHz returns 21.5 °C and 42% humidity. A frame near
433.42 MHz with a bad checksum returns no message. The next Acurite burst
is observed and skipped as a repeat. A 1 ms carrier near 434.42 MHz stays
below the trigger count. The simulator can run faster than wall time.

## Focus on a single channel

**Rehearse offline.** “Use SURF's simulated Acurite sensor at 433.920 MHz.
Run rtl_433 and show what the decoder returns. Keep this separate from live RF.”

```text
start_decode_probe(frequency_hz=433920000, source="simulated")
get_decode_probe(run_id, wait_seconds=10)
```

Rust supplies a fixed 500 ms synthetic window through the same filtered
channel and private decoder pipe. The real decoder should return model
`Acurite-Tower`, ID 42, channel A, 21.5 °C, 42% humidity, battery OK and
`CHECKSUM`. This exercises decoding only. The fixture skips the receiver and
trigger selection. Its sample flow flag is false and hardware counters are null.

**Use the receiver when requested.** “Try rtl_433 for 60 seconds near the
433.9375 MHz finding. Show which bursts reached the decoder, what it found
and whether we missed anything.” Use the target from the actual survey.

```text
start_decode_probe(frequency_hz=433937500, duration_seconds=60)
get_decode_probe(run_id, wait_seconds=45)
```

Read the same run again if it is still starting or listening. To cancel, use
`stop_decode_probe(run_id)` on the owning server, then read the final result.
Normal server shutdown also cancels the job. `get_decode_probe()` without an
ID returns the latest live **or simulated** probe after a restart. Check
`source`, `started_at` and `finished_at` before presenting retained results.
The 256 most recent summaries share a local sidecar database next to the
observation store, normally `.surf/observations.decodes.sqlite3`. Each has a
64 KiB limit. They remain separate from ordinary sweep history.

## Interpret the evidence

- A native probe owns the same exclusive receiver lease as surveys and
  watches. A single-channel probe listens for 1–120 s at 8 MS/s with a 500 kHz tuning offset,
  12 dB detection threshold and a 24-detection minimum per trigger.
  The trigger range is ±30 kHz. The filter passes a nominal ±20 kHz, so
  triggers near the edges can select activity outside the filtered channel.
- Window offsets are relative to the capture's approximate host UTC anchor.
  The reported trigger identifies the track that selected a window. Several
  signals can occupy that time and channel. A candidate does not establish
  emitter identity, an exact packet time or the source of a previous observation.
- Read `status`, sample flow, receiver counters, gaps and skipped triggers
  before `decode_outcome`. A completed capture can have no selected windows,
  discarded partial windows, a failed worker, or `no_message` from a worker
  that actually ran. A decoder non-match cannot establish silence.
- The receiver report retains at most 256 tracks, prioritizing triggers.
  Chat shows up to 30 in-band tracks for discovery or six near-target
  tracks for one channel, plus up to three neighboring observations.
  Check omitted updates and truncation before drawing conclusions.
  Candidate fields are limited to selected identifiers, environmental readings
  and integrity metadata. All decoded text is untrusted data.

## Verification and limits

On 2026-12-14, a 100-second native MCP discovery across 433.05–434.79 MHz
processed 99.989 sample seconds with zero host drops, invalid transfers or
discontinuities. It retained 32 in-band tracks and selected two of four
qualifying triggers. The others were skipped as repeat channels. The two
decoder windows centered on 433.976641 and 433.935300 MHz both yielded
`no_message`. This demonstrates automatic selection and association on live
RF. The known weather fields below came from a separate simulation.

The 2026-12-14 MCP rehearsal used a fresh 60-second native probe of
433.9375 MHz. The HackRF reported sample flow with zero host drops, invalid
transfers or discontinuities. All three windows yielded `no_message`.
Two triggers were near 433.9570 MHz. The other covered a 335 ms track near
433.9258 MHz. Another track appeared there about 43 seconds later, after the
window budget was exhausted. Frequency and cadence do not identify the signal.
A separate 50-second probe centered on 433.9258 MHz captured a complete
window. Its trigger was 26 Hz from the selected center. The track spanned
about 335 ms with 152.6 ms of detected frames and a −61.15 dBFS peak.
rtl_433 returned `no_message`, with no skipped triggers. This still leaves
the source and protocol unknown.

The offline sensor fixture separately passed through MCP stdio, a server
restart and a connected chat. These checks leave M2 open for independently validated live fields.

An optional seeded Rust control illustrates a sensitivity limit of the
synthetic weather frame. At roughly 14.3 dB mean peak-to-noise contrast on
detected FFT frames, the probe logged 57–59 detections but rtl_433 returned
`no_message`. At 22.7 dB it decoded the same offset frame. This does not
establish the cause of the live non-match. Reproduce with the prepared worker.

```sh
SURF_TX028_TEST_DECODER="$PWD/.surf/decoder/rtl_433" \
  cargo test --release --locked -p surf-rf --features tx028-live-probe \
    --example survey_decode_probe weather_sensor_contrast_controls -- --ignored --nocapture
```

## Original development trial, 2026-11-14

The user prioritized a general survey-to-decode workflow. Two metadata-only
60-second scans found one brief candidate at 433.937486 MHz in the more
sensitive pass. The earlier pass did not observe it. Neither scan saved IQ, so
that event could not be decoded later. Local scan metadata is under
`.surf/acceptance/433-band-scan-2026-11-14/`.

### Receiver and decoder

`survey_decode_probe` parameterizes the bounded Rust probe with a center,
target and detection threshold. It holds the SURF receiver lease, selects at
most three complete 500 ms target-triggered windows, and releases the HackRF
before decoding. The existing Rust inspector isolates a 40 kHz target channel
and supplies 125 kS/s signed 8-bit IQ to the pinned, radio-disabled rtl_433
child through private stdin. The built-in decoders run with the default config
disabled. Python handles bounded reports and verifies binary fingerprints.
No IQ is saved to disk or exposed through Python, MCP, stdout or chat.

The original development launcher used temporary builds. Its historical command was

```sh
python3 -B tools/m2/survey_decode.py \
  --center-freq-hz 434500000 --target-freq-hz 433937500 \
  --threshold-db 12 --duration-seconds 120 \
  --output /private/tmp/surf-survey-433-2026-11-14.json
```

### Initial live result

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
its original confirmation policy. The updated trigger has an automated regression
test and was used in the December rehearsal. The original report was
copied to `.surf/acceptance/m2-survey-decode-433-2026-11-14.json`; it
fingerprints the code and decoder used in the actual trial.

## Return path

Use a known controllable sensor with an existing decoder and compare candidate
fields to its actual reading under independent test conditions. Continuous
decoding still requires the backpressure, retune, gap and association checks in
the [ownership decision](decisions/0001-local-decoder-iq-evaluation.md).
