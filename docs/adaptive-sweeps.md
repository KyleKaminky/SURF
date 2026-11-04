# Adaptive Sweeps

An adaptive sweep is a bounded, receive-only discovery run. It uses one HackRF
at 8 MS/s and retains only structured metadata. Rust alone handles temporary
IQ for narrow- and wide-channel inspection; no IQ is stored or sent to Python or MCP.

## MCP Workflow

```text
start_adaptive_sweep(start_freq_hz=300000000, end_freq_hz=450000000,
                     duration_seconds=1200, scan_seconds=0.5,
                     hold_seconds=5, target_signal_seconds=5,
                     source="hackrf-native")
get_native_sweep_status(run_id)
get_native_sweep_results(run_id)
get_signal_episodes(run_id)
list_native_sweep_dwells(run_id)
```

One receiver job runs at a time. The start call returns immediately; poll status
until terminal. Results expose candidate bins and up to 32 adaptive targets.
Each target has first/last observed time, cumulative detected signal-on time,
visit count, relative peak power, completion state, and a provisional modulation
guess with a decision reason. A target completes when its cumulative detected
time reaches `target_signal_seconds`; idle hold time does not count. The target
frequency is an approximate grouping anchor, not a device ID. Nearby activity
within 25 kHz can merge, and hopping/wide signals can remain separate or
unclassified.

### Signal Families

`get_native_sweep_results` also groups admitted adaptive targets into bounded
`signal_families`. Two nearby targets (within 200 kHz) are linked only when
their track start and end times align within 25 ms in at least two healthy
dwells, each with at least 10 ms detected time and substantial span overlap,
**and** at least two healthy, eligible dwells with no retained candidate near
either frequency lie between those aligned visits; or when a valid wide
follow-up measures at least five same-frame hits and 25%
overlap of the less-frequent component. Candidate-to-target matching uses a
12.5 kHz tolerance. No-candidate visits count only when both target frequencies
were within healthy usable coverage and no top-eight candidate truncation
occurred. They do not prove RF silence below the detector threshold.
A family is anchored on its strongest target; chaining
cannot expand it beyond 200 kHz. Single targets remain single-member families.

Family first/last times include matched tracks in healthy dwells, even when a
target's last progress update is older. `max_member_signal_on_ms` is the largest
member total, not summed airtime; `member_frequency_span_hz` is not emission
bandwidth. Brief untargeted episodes and candidate bins remain separately
available. `health_caveats` calls out intermittent coverage, unhealthy dwells,
host-queue drops, discontinuities, or incomplete output. Neither timing
alignment nor same-frame overlap proves a single emitter or a device identity.

`get_signal_episodes` pages through confirmed tracks from healthy dwells with
per-track timing and power. It keeps separate visits separate and links matching
tracks to a target ID without transferring a target's provisional modulation
guess to an entire episode. New v4 held dwells can attach separate, bounded
per-episode modulation evidence. See [signal episodes](signal-episodes.md).

Each planned tuning starts with a short quick look. A confirmed candidate
with at least 25 ms detected time and 20 dB peak-to-estimated-noise contrast may
trigger a hold of up to `hold_seconds`. The hold happens on the same tuning; a
Rust-only 40 kHz channel inspector examines the chosen candidate. For each
hold, Rust also replays at most 0.5 seconds of bounded scan IQ into
the same channel analysis after capture, then discards it. This covers brief
triggering bursts without exporting IQ or doing extra channel DSP in the
receiver loop. On the first eligible hold for a target, a 200 kHz spectral
follow-up also runs when the
candidate is at least 150 kHz from the receiver's DC point. The follow-up
records at most five spectral components and ten same-frame overlaps. It does
not classify modulation; an unsafe tuning placement stays narrow-only and may
get wide evidence on a later pass from another center. This extra FFT runs only
during eligible holds and is CPU-limited by the same hold duration. A quick look
that finds no qualifying *unfinished* target moves on. On later passes the
receiver revisits unfinished targets; completed targets remain observable but
do not trigger another hold. At most one target is inspected per dwell. Runs are
bounded by 1800 seconds, 1800 dwells, eight retained candidates per dwell, and
32 targets. Rejected target admissions are counted in results. `UNKNOWN` is an
intentional abstention when evidence is weak, short, wide, clipped, or outside
the classifier's supported patterns. FM-like is a provisional feature heuristic,
not speech or protocol decoding.

## Timing Math

At 8 MS/s, the current 300-450 MHz plan has 60 tuning positions. A measured
fixed 2-second sweep visited 118 dwells in 300 seconds, about 2.54 seconds per
visit including receiver setup and settling. Using that run as an estimate,
the overhead was about 0.54 seconds per tuning. A separate short hardware check
made 14 healthy quick-look visits in 15.5 seconds, about 1.1 seconds per visit.
A quiet 60-center pass with 0.5-second looks would therefore be roughly
`60 * 1.1 = 66` seconds, not an exact guarantee. Ten 5-second holds
would add up to 50 seconds. Host load, USB conditions, candidate density, and
deadline truncation can change these numbers. A completed 20-minute run can
make many passes, but no frequency is watched continuously during a sweep.

For a single transmission lasting `T` seconds at one frequency, a rough
random-phase chance of intersecting a visit in a pass of period `P` with dwell
`D` is `min(1, (T + D) / P)`. For a 3-second PTT, 0.5-second look, and 66-second
pass, that is only about 5.3%. Repeated transmissions improve the chance, but
one-off bursts can be missed. The estimate assumes the signal is detectable
whenever it overlaps a healthy visit; it is not a measured detection probability.

## Evidence Boundaries

The adaptive `surf.sweep_dwell.v2` schema keeps receiver health, DC/filter-edge
exclusions, and exact visit timing. Unhealthy dwells cannot advance target
progress. A target's modulation label comes from one strongest short inspection
window, not every transmission. OOK-like, FSK-like, AM-like, and FM-like are
heuristics; none identifies a transmitter. Receiver-associated artifacts can
still become targets, so compare tuning shifts and antenna controls before
claiming an external emitter. New held dwells use v4 for compact, per-track
hold-window decisions and may include the v3 wide spectral summary. Older v2
and v3 dwells remain valid. Only healthy follow-ups
appear in `get_native_sweep_results`, with at most eight returned there. The
synthetic adaptive fixture emits known FSK 500 kHz from each planned center to
test plumbing; it is never live RF evidence.

The original fixed-dwell `start_native_sweep` remains available and retains its
v1 schema. See [native sweeps](native-sweeps.md) for its coverage contract.
