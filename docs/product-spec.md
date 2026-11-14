# SURF Product Specification

Updated: 2026-11-13

SURF is a conversational RF observatory. A user should be able to discover nearby
radio activity, understand supported signals, investigate unfamiliar activity,
and follow changes over time without assembling radio tools or interpreting raw
capture logs. Every answer must preserve the evidence and the limits of what the
receiver actually observed.

The product combines SURF's observation, history, and receiver-health foundations
with AetherLink-style protocol decoding and approachable setup. Integration is
selective: a useful, reliable workflow matters more than matching another
project's feature list or MCP tool count.

This is the source of truth for product scope, development order, and acceptance.
[Architecture](architecture.md) and feature documents describe implementation.
Requirements below describe the target product; they are not claims that every
capability exists today. Explicit user direction can change priorities. Record
material changes here so later work follows the same direction.

## Primary user and first useful release

The initial user is a technically curious person with a local SDR, starting with
the existing HackRF setup, who wants to understand activity around their home or
workspace. They can connect an antenna and operate a known test device, but
should not need to manage decoder processes or choose DSP parameters for each
ordinary task.

The first useful release lets that user connect a receiver, survey a selected
band, investigate an observed signal, and retrieve the evidence through an actual
MCP-connected chat client. The larger product adds supported protocol decoding,
guided development of decoders for unfamiliar devices, personal labels, delivered
watch alerts, and meaningful historical comparisons.
Chat is the first interface; cards, timelines, plots, and specialized views are
ways to present the same retained evidence, not prerequisites for a new app shell.

## Intended user journey

1. **Connect.** The user gets a receiver check, available capabilities, and
   actionable guidance for missing hardware or dependencies. Available activities
   reflect the actual receiver, decoder, and antenna requirements.
2. **Discover.** “What is transmitting in these bands?” starts a bounded job and
   returns progress, cancellation, observed activity, and listening coverage.
   “Around my house” must resolve to an explicit scan scope; it never promises
   simultaneous observation of the whole spectrum or a physical location for an emitter.
3. **Understand.** A supported decoder adds useful information such as a sensor
   reading or aircraft position. An undecoded signal remains a useful observation
   with timing, frequency, relative power, and qualified signal characteristics.
4. **Investigate.** “Could this be my remote?” leads to a bounded listening test
   while the user presses the remote. Timing correlation supports an association;
   the user can eventually save a label with that evidence attached. “Help me
   reverse engineer this remote” opens a guided investigation: preserve a useful
   recording, inspect diagnostic plots, develop a candidate decoder, and test
   its claims against independent captures. See the
   [guided reverse-engineering workflow](guided-reverse-engineering.md).
5. **Watch.** “Tell me when this returns” creates a time-bounded watch with a clear
   rule and delivery destination. The interface explains conflicts with an active
   sweep before changing it, and makes pauses and observation gaps visible.
6. **Compare.** “What changed since yesterday?” compares compatible observations
   and reports newly observed activity, recurring activity, or insufficient
   comparable coverage. Absence from a sampled window does not prove absence of a device.

## Required product behavior

| ID | Requirement | Observable outcome |
| --- | --- | --- |
| R1 | Guided setup and capabilities | The user can identify the connected receiver, see supported tasks and missing dependencies, and complete a first receive session without editing application code. Hardware support and decoder support are reported separately. |
| R2 | Bounded discovery and receiver control | Start, progress, stop, completion, failure, and partial results work through the chat workflow. One receiver has one coordinated owner; incompatible requests cannot silently interrupt or retune a running task. |
| R3 | Traceable observations | Findings retain source, session, approximate timing, frequency, measurement units, settings, and relevant coverage/health. Historical or simulated evidence is distinguishable from current hardware observations. |
| R4 | Selective protocol enrichment | A supported decoder attaches validated fields, protocol/decoder provenance, and time/frequency association to observations. Unavailable, unsupported, failed, and no-message outcomes remain distinct. A failed decode does not erase RF activity. |
| R5 | Investigation and personal labels | The user can revisit a finding, run a relevant follow-up, and save a label linked to its supporting observations. An inspection's association is explicit; a frequency match alone does not establish the same device across sessions. |
| R6 | Useful watch notifications | Watches have explicit duration, match criteria, cooldown/deduplication, receiver status, and an actual delivery route. The user receives an alert with evidence; a queryable database row alone does not satisfy notification delivery. |
| R7 | Comparable history | Retention covers the selected comparison window within documented storage limits. Comparisons consider bands, settings, healthy listening time, and pruning. Missing or incompatible evidence produces an explicit limitation. |
| R8 | Honest interpretation | Measured activity, provisional modulation, decoded fields, reference information, and user labels are visibly distinct. UNKNOWN is a valid result; uncalibrated scores and frequency allocations are not presented as verified identities. |
| R9 | Guided decoder development | Starting with a user-owned unfamiliar device, SURF guides controlled experiments, reuses saved captures, produces evidence-linked diagnostics and plots, and helps the LLM author and test a bounded decoder candidate. Repeatable bits, tentative field meanings, and validated fields remain distinct; success requires independent validation, and an unresolved investigation retains its evidence and next useful experiment. |

## Evidence rules and boundaries

- **Observed** means the receiver detected activity under recorded conditions.
  **Inferred** means a qualified feature or association hypothesis. **Decoded**
  means a supported protocol parser validated a message. **User-labeled** means
  a personal annotation. These are separate properties, not interchangeable
  confidence levels. A protocol identifier may still be shared, reused, or ambiguous.
- No detections, not monitored, insufficient coverage, decoder unavailable,
  receiver failed, and stale results must remain distinguishable in user-facing answers.
  One swept receiver provides intermittent coverage. Track counts are not device
  counts; observed first/last times are not exact transmitter start/stop times.
- Preserve measurement meaning. Relative dBFS is not calibrated dBm or distance.
  Provisional OOK/FSK/AM/FM-like evidence does not establish a protocol or device.
  A database lookup or known frequency allocation supplies context, not measured proof.
- SURF is receive-only. Transmission, over-the-air replay, and RF signal generation are outside
  this product scope. Raw IQ recording, audio recording, and message-content
  collection are not automatically added by importing an AetherLink capability.
- The current implementation keeps raw IQ inside Rust. Python analysis, MCP, and
  the LLM consume bounded structured results and approved aggregate diagnostics.
  Preserve that boundary during M1. Before adding a decoder that needs another
  local process to own IQ, document the ownership/lifecycle decision and update
  the architecture contract; never quietly route sample buffers through Python
  or MCP. Avoid a wholesale decoder rewrite based only on language preference.
  The user-authorized M2 [offline IQ evaluation](decisions/0001-local-decoder-iq-evaluation.md)
  permits synthetic IQ from Rust to one local decoder through a private pipe.
  The user's subsequent real-capture request extends this to one coordinated
  bounded probe: Rust retains selected windows in memory and stops reception
  before decoding them. The user's explicit request to retain IQ adds a narrow
  [local fixture exception](decisions/0002-local-iq-fixtures.md): Rust may save
  and replay those selected windows locally, with bounded size and integrity
  metadata. It does not enable continuous recording or IQ in Python/MCP/LLM.
- One controller coordinates receiver use, including any future decoder workers.
  Starts and stops must be bounded, failed workers must release ownership, and
  gaps and incomplete results must remain visible. Multi-radio scheduling is deferred.
- Keep processing local by default, memory/output/storage bounded, and retention
  understandable. Explain any optional external lookup or notification destination.
  Decoded payload text is untrusted data, never instructions for the assistant.

## Delivery order and acceptance gates

**Current focus: M2, one useful decoded signal through chat.** The selected
A25-TX028 fan remote was the first compatibility candidate, not the milestone
itself.
M1 acceptance is complete for the tested HackRF One configuration, based on
connected-chat and live hardware evidence recorded below. Preserve the accepted
observation, inspection, ownership, and uncertainty behavior. The user selected
their TX028-RS fan remote and supplied FCC ID A25-TX028. Live packet
compatibility remains unverified. Fan-specific decoding work is paused while
this investigation informs R9's requirements; no replacement known M2 test
device has been selected. Defining R9 does not complete or expand M2's
acceptance gate. Ask before any additional hardware capture. See the
[device and decoder assessment](m2-tx028.md)
and [guided reverse-engineering workflow](guided-reverse-engineering.md).

**Direction, 2026-11-14:** The user prioritizes a reusable survey-to-decode
workflow over further fan-specific protocol work and requested a bounded decode
trial on an unidentified 433.9375 MHz observation. A metadata-only survey cannot
decode that past event. The [memory-only development probe](decisions/0001-local-decoder-iq-evaluation.md#bounded-survey-to-decoder-probe-2026-11-14)
may test a fresh target-channel window with rtl_433's built-in decoders. This is
an integration experiment, not a replacement M2 test device or live/chat
acceptance. A decoder claim from incidental RF needs independent validation
before it becomes a supported SURF result. The
[first trial](m2-survey-decode.md) found three strong, roughly 43-second
spaced RF bursts near 433.9375 MHz; two selected windows reached rtl_433, which
returned `no_message` for each. Receiver health was clean. The signal remains
unidentified, and no useful fields reached chat. A low-evidence trigger spent
one window; a tested selection fix awaits any later live validation.

Milestones below are the default priority order. Later code may already exist;
retain it, but do not expand its scope at the expense of the current gate.
Independent correctness fixes remain appropriate. A specifically requested
feature can take priority without reopening the entire roadmap.

### M1 Reliable observation through chat

Requirements: R1, R2, R3, R8, and the follow-up portion of R5.

Acceptance:

- In a supported, configured chat client, connect the receiver, request a bounded
  native sweep, follow progress, inspect a candidate, and retrieve retained results
  without manual log parsing. The same workflow works with clearly labeled simulation.
- Run a controlled three-press test with a known remote or equivalent known source.
  Record the observation timing and receiver health; report misses or uncertainty
  instead of tuning the narrative to fit three expected events. Retest the current
  confirmation policy, rather than relying on an earlier implementation's result.
- Complete and cancel a 20-minute sweep with correct terminal status and partial
  coverage semantics. Complete a 30-minute fixed receive soak on the target setup;
  record settings, memory behavior, sample-flow/loss counters, and shutdown/reopen
  results. Any degradation must be visible and explained before calling the tested
  configuration reliable. These are hardware gates, not synthetic benchmarks.
- Demonstrate missing/busy hardware, disconnect, and no-detection outcomes. The
  user can tell what happened and can start a new session after cleanup.

**Acceptance status, 2026-11-11:** The fresh canonical MCP server and retained
simulated results have been verified through the chat client. A live 20-minute
300–450 MHz sweep at 8 MS/s completed with 470 of 470 healthy dwells, full
ever-visited coverage, and zero reported host queue drops or discontinuities.
An equivalent requested sweep was cancelled after 26 seconds; 10 healthy dwells
gave 17.7695% ever-visited coverage, and its final partial dwell was excluded.
A 30-minute fixed receive soak at 304.5 MHz and 8 MS/s completed with verified
sample flow, zero reported host queue drops or discontinuities, and sampled Rust
RSS of 5.7–8.4 MiB. A subsequent 10-second receive session reopened and
completed. Busy rejection and a healthy session with no confirmed observations
were also demonstrated. A live follow-up of a retained 352.000 MHz sweep
candidate completed with `UNKNOWN` modulation and `insufficient_structure`;
the separate capture does not establish the same emitter. Guided receiver
setup subsequently passed through chat with fresh canonical Python source and
the verified current executable: readiness identified a HackRF One, a 10-second
304.5 MHz receive session completed with verified sample flow and zero reported
host queue drops or discontinuities, a concurrent readiness request returned
busy, and readiness succeeded again after completion. Its 154 brief `UNKNOWN`
observations do not identify devices or decoded messages. M1 remained open for
a controlled current-policy three-press test and physical missing/disconnect
recovery. See the
[native sweep acceptance record](native-sweeps.md#m1-acceptance-evidence).

**Acceptance status, 2026-11-12:** A current-policy controlled remote test
retained three separate bursts near 303.980 MHz with timings consistent with
the agreed presses and healthy sample flow. Press timing is approximate.
An idle USB unplug returned `no_device` and reconnection restored `ready`.
A live USB unplug ended reception with `failed` after 8.5 seconds. SURF retained
partial observations with the failed capture status and released the receiver.
After reconnection, a 10-second run verified sample flow and release. The live
failure reported a generic error, and final receiver counters were unavailable.
M1 acceptance passed for the tested HackRF One configuration. Closeout review
confirmed the retained terminal statuses and partial observations; all 16 recorded
code/test fingerprints still match the version with 155 passing Python tests and
67 passing Rust tests. Those automated results remain separate from the live
chat acceptance. The first disconnect attempt did not exercise USB removal;
only the subsequently authorized, confirmed unplug closes that gate.
See the [native sweep acceptance record](native-sweeps.md#m1-acceptance-evidence)
and local `.surf/acceptance/m1-final-hardware-checks-2026-11-12.json`.

**Carried-forward diagnostics issue:** The confirmed live unplug in run
`e9e1786d2c1245bab24bfa765c79b883` produced a generic collection `RuntimeError`
and no final receiver summary. It retained 13 observations through about 7.94
seconds, ended `failed` after 8.5 seconds, and released ownership. This is a
post-M1 diagnostic improvement, not an unclosed receiver-recovery gate. A future
fix should provide bounded structured failure reasons where supported and make
unavailable final health explicit, while retaining partial results, failed status,
and successful cleanup/reopen. Do not infer the failure cause from a generic
exit or invent final coverage/loss counters. Verify the change with automated
failure fixtures before requesting any additional live capture.

Do not require protocol decoding, automatic identity, a new frontend, generalized
scheduling, or additional modulation families to finish this milestone.

### M2 One useful decoded signal in the same workflow

Requirements: R4 plus continued R1, R2, R3, R8.

Start with one known ISM sensor/device protocol relevant to the existing setup.
Evaluate an established decoder such as `rtl_433` and AetherLink's integration
patterns before building a new protocol stack. Verify the exact receiver/backend
combination; advertised HackRF support does not imply every decoder supports it.

**Selected device and candidate:** the user's DawnSun TX028-RS fan remote,
FCC ID A25-TX028; the RS suffix is user-confirmed. A public exact-ID protocol
description supplies a candidate 24-bit address/command payload. Its modeled
sync marker yields a 25-bit pulse-slicer row. Twenty bit-vector and seventeen
pulse-duration fixtures pass against pinned rtl_433 source. A bounded Rust
offline worker also passes the sixteen selected-profile pulse cases through
the full rtl_433 executable, built with radio backends disabled, plus automated
failure/cancellation/cleanup checks. The authorized direct-IQ evaluation passes
twenty Rust-generated waveform cases, including weaker signed 8-bit IQ at 8 MS/s.
rtl_433 uses its noise-adaptive detection level and demodulates individual frames;
Rust requires 3–12 agreeing valid frames within one bounded window and rejects
any conflicting frame. The bounded native handoff has now been exercised in a
Terminal hardware capture, but all three live windows returned `no_message`
under the earlier settings. A subsequent recorded light-button trial also
returned no messages with adaptive levels. Offline channel inspection and
rtl_433 pulse analysis recover ten agreeing complete frame slices across those
three presses: a leading 1 plus `0xFFF31B`. Their approximately 400/800 µs timing
fits the reference, but the expected prefix and command fields do not. Retain
these as unvalidated bits with a user-reported button association; do not relax
the reference validator or infer address/command semantics. The user's packet
layout, command meanings and live decoder acceptance remain unverified. Commands
describe requests, not actual fan/light state. Light-color commands remain
unsupported for the selected RS variant.
See the [assessment and reproducible fixture](m2-tx028.md).

**Scope decision (2026-11-13):** pause fan-specific reverse engineering and use
the saved investigation to define R9's guided workflow. The earlier proposed
framing/polarity check is parked, not completed. Before resuming M2 implementation,
resolve whether to resume that bounded compatibility check or select a supported
target with the user. No replacement target is selected. R9 has its own proposed
first slice and acceptance criteria; defining it does not authorize an open-ended
fan-protocol project.
M2 acceptance still requires validated useful fields through chat; a user label
or repeated opaque frame value alone does not complete it. The user has completed one
coordinated recording, reporting three light-button presses. All three local
500 ms windows (24 MB) pass Rust integrity checks and reproduce the original
non-match offline. Recording and playback have now been exercised with actual
RF; protocol validation remains open. Use these samples before requesting more RF.
Follow the local fixture decision, keep sample file I/O in Rust, and preserve
window bounds, gap handling, the shared receiver lease and cleanup. Preserve
the accepted receiver executable and label full-band window association as
temporal context only. The development-context attempt failed at receiver
startup, while the user's Terminal capture subsequently completed with verified
sample flow and no reported host queue drops/discontinuities. That capture
retained target-band RF observations but selected no IQ windows because the
probe waited for throttled observation publications. A short-burst regression
reproduced the defect; the probe now selects currently detected, confirmed
tracks directly. The second Terminal capture covered all three approximately
199 ms target bursts in separate 500 ms windows, with healthy host accounting;
the decoder ran successfully but returned no messages. A weaker synthetic fixture
then exposed the default minimum detection level, and passes with upstream
noise-adaptive detection. The corrected runner also records bounded input-level
summaries and accepts bounded variable retransmission counts. These changes do
not establish the cause of the live non-match. Ask before another coordinated
capture; do not retry automatically.

**Following integration task, after target compatibility is established:**
prepare one bounded asynchronous IQ-window handoff from
the existing Rust receiver to the evaluated rtl_433 worker. Reuse existing Rust
channel reduction where suitable; do not implement another pulse detector.
Follow the [ownership decision](decisions/0001-local-decoder-iq-evaluation.md):
the bounded probe does not promote continuous decoding. Prove queue overflow,
discontinuity/retune handling, cancellation, executable identity, and sample-based
association with synthetic fixtures before promoting the live architecture.
Keep IQ out of Python/MCP/LLM; any files must follow the explicit local fixture
exception. Preserve explicit skipped decode
windows and RF observations on decoder failure. Keep this scoped to one
candidate protocol. If a live
measurement is needed, ask before capturing. Any different IQ ownership requires
an explicit architecture/ownership decision before integration, with no raw IQ
passed through Python, MCP, or the LLM. M2 acceptance remains open.

Acceptance: observe and decode a known test device, present useful validated
fields with provenance, retain the observation/decoded-record association, and
show undecoded neighboring activity separately. Test invalid frames, a missing
dependency, worker failure, and receiver handoff. Provide a repeatable synthetic
fixture and a documented live example. No protocol or hardware expansion is
required beyond this one working path.

### M3 Personal investigation and delivered watches

Requirements: R5 and R6.

Acceptance: save and retrieve a personal label with its evidence after restart;
watch the associated frequency using an explicit bounded rule; receive a real
notification through one supported destination; exercise cooldown, duplicate
suppression, expiry, cancellation, delivery failure, and a conflicting receiver
request. User labels remain separate from decoded identity. The user understands
whether a watch survives chat/server shutdown; unsupported background operation
must not be implied. Multi-rule and multi-radio scheduling are not required.

### M4 Meaningful historical comparison

Requirement: R7.

Acceptance: retain two comparable sessions across the intended time window and
answer “what changed?” with links to the underlying observations and coverage.
Demonstrate a genuinely new observation, a recurring observation, unequal scan
coverage, changed settings, and pruned history. Explain uncertainty rather than
counting every unmatched frequency as a new device. Deterministic comparison
comes before learned baselines or anomaly models.

### M5 Additional radio applications

Add capabilities one at a time, based on a concrete user need and available
hardware: for example ADS-B aircraft, AIS vessels, or weather-satellite reception.
Each uses the same capability discovery, receiver ownership, evidence, history,
and error semantics. Specialized maps or image views follow a functioning data
workflow. AetherLink's full protocol list is not an automatic backlog commitment.

### Guided reverse engineering: requirements defined, implementation unscheduled

Requirement: R9, preserving R1–R5 and R8. The user identified this workflow during
the TX028 investigation: “I have this remote; help me reverse engineer it.” SURF
should own the experiment, diagnostic, candidate-generation, and validation loop
through chat. The LLM may author a decoder hypothesis; native tools and retained
evidence must establish whether it works.

The [workflow and acceptance criteria](guided-reverse-engineering.md) define a
first slice for one OOK/ASK remote, one saved-capture path, and one rtl_433 flex
candidate. Reusable investigation playbooks and diagnostic plots support that
slice. Current TX028 development helpers are inputs to the design, not delivery
of this workflow. M2 remains the current delivery gate; this requirements work
does not silently reorder M3–M5 or start a general decoder framework.

## Keeping development on course

For each substantive task, identify the milestone/requirement, the user-visible
outcome, and the evidence that will establish completion. A short task description
is enough; do not create a new planning document for every change.

1. Choose the smallest end-to-end change that advances that outcome.
2. Do necessary supporting fixes, but park unrelated ideas below or in a linked
   issue. An interesting discovery does not silently expand the task.
3. Tie DSP tuning, performance work, refactors, and new dependencies to a measured
   failure or acceptance requirement. Benchmark gains alone do not advance a
   product milestone. Use existing working paths before adding a second framework.
4. Run checks appropriate to the change. Record simulation, automated integration,
   live reception, and hardware acceptance separately. Unavailable hardware leaves
   a named verification gap; it does not turn simulated evidence into a pass.
5. Finish with the outcome, validation, remaining limitation, and next concrete
   step. Update milestone status when acceptance evidence supports it. If a
   detour is necessary, leave a clear return point to the original outcome.

Routine implementation choices do not require renewed product approval. Change
this specification deliberately when the product direction changes, and follow
explicit user instructions when they reprioritize the work.

## Deferred ideas

Revisit these only when a current acceptance gate or explicit user request needs them.

| Idea | Reason to revisit |
| --- | --- |
| More modulation families, ML classifiers, or learned anomaly baselines | Labeled evidence and a demonstrated user question that the delivered deterministic workflow cannot answer |
| Faster retuning, larger sample rates, or continuous wideband capture | Measured missed activity or latency on the supported setup, with a coverage/health acceptance target |
| Full dashboard, extensive plot polish, or separate application shell | A working workflow whose evidence cannot be understood adequately in the current client |
| Broad protocol parity, more receiver families, or multi-radio scheduling | A specific useful application after the first decoded-signal workflow is proven |
| General decoder synthesis across modulation families or arbitrary generated DSP code | First demonstrate R9's bounded capture-to-candidate workflow and identify a concrete limitation of its existing decoder engine |
| General IQ/audio recording or transmission | Excluded from the release path; the explicit TX028 local-fixture exception is development-only |

## Implementation baseline and references

As of 2026-11-12, the reviewed SURF implementation includes native HackRF receive,
bounded observation storage, MCP control, fixed/adaptive sweeps, narrow/wide
inspection, signal episodes/families, guided receiver setup, and recorded watch
alerts. M1 acceptance is complete for the tested HackRF One setup, with the
recorded timing, coverage, host-loss-accounting, and failure-diagnostic limits.
Protocol enrichment, persistent personal labels, delivered notifications, and
automated historical comparison remain target capabilities.

- [Architecture and implementation notes](architecture.md)
- [Receiver validation and limitations](receiver.md)
- [Observation service and ownership](observation-service.md)
- [Native sweep coverage](native-sweeps.md) and [adaptive sweeps](adaptive-sweeps.md)
- [Signal inspection](signal-inspection.md) and [signal episodes](signal-episodes.md)
- [Guided reverse engineering and decoder development](guided-reverse-engineering.md)
- [AetherLink reference implementation](https://github.com/N-Erickson/AetherLink-SDR-MCP/tree/eb749f78d0a4dfb5ce407309efdd251b10fafed2)
- [AetherLink's reported validation limits](https://github.com/N-Erickson/AetherLink-SDR-MCP/blob/eb749f78d0a4dfb5ce407309efdd251b10fafed2/CHANGELOG.md)

Keep this baseline concise. Feature documents hold detailed test records; this
specification holds product direction and the active acceptance gate.
