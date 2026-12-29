# SURF Product Specification

Updated: 2026-12-23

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
Chat is the first interface. SURF owns receiver access, RF surveys and
inspection, validated decoder outputs, history, alerts and reusable charts.
[Optional skills](skills.md) own specialized applications such as tracking
maps, orbital predictions and device-specific experiment reports. They can
consume the same retained evidence without becoming server dependencies.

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
- By default Rust owns raw IQ. Python analysis, MCP, and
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
  metadata. It does not enable continuous recording.
  For the explicitly requested [modulation classifier](amc.md),
  [decision 0003](decisions/0003-modulation-inference.md) allows a dedicated
  inference worker to receive up to four filtered channels through a private
  pipe after a fixed observation stops. This exception is opt-in and
  memory-only. No samples enter the analysis collector, MCP or LLM.
- One controller coordinates receiver use, including any future decoder workers.
  Starts and stops must be bounded, failed workers must release ownership, and
  gaps and incomplete results must remain visible. Multi-radio scheduling is deferred.
- Keep processing local by default, memory/output/storage bounded, and retention
  understandable. Explain any optional external lookup or notification destination.
  Decoded payload text is untrusted data, never instructions for the assistant.

## Delivery order and acceptance gates

**Current focus is a repeatable discovery-to-evidence demo.** The user
prioritized [automatic discovery and decoding](m2-survey-decode.md), a
[guided remote experiment](guided-reverse-engineering.md), history, live
charts, notifications and [broadcast decoders](broadcast.md). The
[survey walkthrough](native-sweeps.md#try-the-survey-workflow) passed on
the configured HackRF One. A clean copy built and completed the simulated
workflow across MCP clients. Repeat the hardware walkthrough from the clean
release checkout before tagging.

The [automatic investigation](investigations.md) combines a survey,
history-aware peak ranking, bounded follow-ups and an optional fresh decode.
Two HackRF investigations through local stdio MCP independently recovered
188 checked RDS groups, PI 2C40 and “Altitude” at 92.5 MHz each. A browser
verified the live waterfall and replay transition. A connected chat completed a 60-second
HackRF investigation with 16 healthy survey dwells and recovered the same
service and PI in 207 checked groups. It also ran the two-peak simulation
and the checksum control. The transcript confirms the replay link. It
does not establish when the live preview became visible in chat.

[Focused investigations](investigations.md#follow-a-repeating-signal) use
[environmental memory](history.md#environmental-memory) to select a
recurring frequency and test predictions on new fixed captures. The
2026-12-15 HackRF One trial over local stdio MCP selected 433.958819 MHz
without a supplied target. All seven within-pass gaps fit the prior
18-second cadence across three clean captures. The signal appeared at
both receiver offsets. The loop also tried a narrower filter. None of the
eight focused windows produced an rtl_433 message. A subsequent
433.959 MHz investigation tested an envelope lag of 45.184 ms learned
from earlier captures. All nine windows passed the comparison against
their later reference segments. None yielded a decoded message. These
tests verify the autonomous path on this setup. The connected desktop
client also completed a three-minute HackRF investigation. Host drops
and a sample-time shortfall excluded two passes from timing. In the
remaining pass both gaps fit the predicted cadence and one of two
windows matched the predicted lag. None of the five windows across
all three passes yielded a message.

**M2 remains open for a validated device reading.** A connected chat
received repeated FM RDS data and reopened a correctly predicted blind
TX028 trial. The latter tests a local pattern learned from one remote.
The public command profile did not match. Separate 433 MHz discoveries
selected burst windows without a sensor message. In one investigation,
42 healthy sweep dwells had no detections. A subsequent fixed-band pass
retained 28 tracks and selected a 433.930905 MHz window with no accepted
message. The next sensor check needs a compatible transmitter and an
independent reading. Preserve the
[private decoder handoff](decisions/0001-local-decoder-iq-evaluation.md)
and obtain permission for any further controlled captures.

The requested [automatic modulation classification comparison](amc.md)
supports R3 and R8. A model may add a provisional estimate to a selected
track after reception. Retain the original measurement, window, model,
uncalibrated scores and abstentions separately. Synthetic accuracy cannot
establish live performance. Keep AMC disabled by default pending validation
on authorized, independently labeled sources, including unfamiliar signals.
There is no change to the M2 decoding gate.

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

The disconnect test retained partial observations without a final health
summary. Failed sessions now explicitly flag unavailable final health and
preserve partial results. Automated fixtures cover that diagnostic. The
physical unplug test has not been repeated against the new message. A
generic process exit cannot establish why the receiver stopped.

Do not require protocol decoding, automatic identity, a new frontend, generalized
scheduling, or additional modulation families to finish this milestone.

### M2 One useful decoded signal in the same workflow

Requirements: R4 plus continued R1, R2, R3, R8.

Start with one known ISM sensor/device protocol relevant to the existing setup.
Evaluate an established decoder such as `rtl_433` and AetherLink's integration
patterns before building a new protocol stack. Verify the exact receiver/backend
combination; advertised HackRF support does not imply every decoder supports it.

**Selected device and result.** The user resumed the DawnSun TX028-RS
investigation with three POWER presses, complementing three saved LIGHT
presses. The predeclared public-profile prediction failed. The
[assessment](m2-tx028.md) preserves this failure and the original validator.
A separate local rule compared the first 24 bits of repeated 25-bit rows.
It was frozen before a new mixed trial and predicted LIGHT, LIGHT, POWER
before the user confirmed that order. The three windows contributed four,
four and ten agreeing rows. One held-out result supports that specific
association. It does not establish a general command layout, address,
state change or error rate. Bit 25 remains unexplained.

[Band discovery](m2-survey-decode.md) can select burst windows from one
tuning automatically. The explicit channel probe and controlled remote test
share the same exclusive receiver and bounded worker. The valid simulated
sensor and bad-checksum control test the pipeline without asserting a
live reading. Decoding still happens after reception. Continuous decoding
or any change in sample ownership requires a further architecture decision.
The existing [local fixture exception](decisions/0002-local-iq-fixtures.md)
remains restricted to development. No MCP tool records raw IQ.

Acceptance: observe and decode a known test device, present useful validated
fields with provenance, retain the observation/decoded-record association, and
show undecoded neighboring activity separately. Test invalid frames, a missing
dependency, worker failure, and receiver handoff. Provide a repeatable synthetic
fixture and a documented live example. No protocol or hardware expansion is
required beyond this one working path.

### M3 Personal investigation and delivered watches

Requirements: R5 and R6.

A foreground match reached a waiting client. A second, explicit background
watch continued after disconnect and the user confirmed the macOS desktop
notification. The emitter was unknown. The remaining joint test is to label
a known source and watch its return after restart. See [delivery and limits](observation-service.md#background-watches).

Acceptance: save and retrieve a personal label with its evidence after restart;
watch the associated frequency using an explicit bounded rule; receive a real
notification through one supported destination; exercise cooldown, duplicate
suppression, expiry, cancellation, delivery failure, and a conflicting receiver
request. User labels remain separate from decoded identity. The user understands
whether a watch survives chat/server shutdown; unsupported background operation
must not be implied. Multi-rule and multi-radio scheduling are not required.

### M4 Meaningful historical comparison

Requirement: R7.

[Retained history](history.md) includes comparison of compatible sweeps,
cross-session plots and [watch baselines](change-watch.md). Automated pairs
cover unequal exposure and pruning. A controlled multi-day hardware change
still needs independent verification.

Acceptance: retain two comparable sessions across the intended time window and
answer “what changed?” with links to the underlying observations and coverage.
Demonstrate a genuinely new observation, a recurring observation, unequal scan
coverage, changed settings, and pruned history. Explain uncertainty rather than
counting every unmatched frequency as a new device. Deterministic comparison
comes before learned baselines or anomaly models.

### M5 Additional radio applications

Extend [broadcast decoding](broadcast.md) for a concrete RF question.
Keep shared acquisition, timing, health, validation, bounded storage and
cancellation in SURF. A protocol can supply positions or other checked
fields. Specialized maps, geography, flight replay and orbital calculations
belong to [optional skills](skills.md) maintained separately. A new view
should require no changes to the receiver or server when its inputs already
exist. The core must install and complete a survey with no skills present.

FM RDS, ADS-B, AIS and APRS expose one versioned stream of checked metadata.
All four passed simulation. FM RDS and ADS-B produced live fields, including
a successful consumer outside the server. The live AIS and APRS trials
returned no accepted frames. Weather imagery remains deferred pending a
suitable receive chain, a verified fixture and a live pass.

### Guided reverse engineering

Requirement: R9, preserving R1–R5 and R8. The user identified this workflow during
the TX028 investigation: “I have this remote; help me reverse engineer it.” SURF
should provide traceable observations and bounded diagnostics for a
skill to guide the experiment and validation through chat. The LLM may
author a decoder hypothesis. Native tools and retained evidence must
establish whether it works.

The [workflow and acceptance criteria](guided-reverse-engineering.md) define a
first slice for one OOK/ASK remote, one saved-capture path, and one rtl_433 flex
candidate. Reusable investigation playbooks and diagnostic plots support that
slice. SURF supplies the capture and timing diagnostics. The optional
reverse-engineering skill handles comparison, freezing and held-out
validation for the two-button local case. General candidate authoring
and independent validation on another device remain open.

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
| Broader live classification or learned anomaly baselines | Labeled receiver evidence of useful coverage and reliable rejection on the intended workload |
| Faster retuning, larger sample rates, or continuous wideband capture | Measured missed activity or latency on the supported setup, with a coverage/health acceptance target |
| Full dashboard, extensive plot polish, or separate application shell | A working workflow whose evidence cannot be understood adequately in the current client |
| Broad protocol parity, more receiver families, or multi-radio scheduling | A specific useful application after the first decoded-signal workflow is proven |
| General decoder synthesis across modulation families or arbitrary generated DSP code | First demonstrate R9's bounded capture-to-candidate workflow and identify a concrete limitation of its existing decoder engine |
| General IQ/audio recording or transmission | Excluded from the release path; the explicit TX028 local-fixture exception is development-only |

## Implementation baseline and references

M1 passed for the tested HackRF One setup. The
[demo](demo.md) adds interactive waterfalls, saved episode labels and
comparison of compatible sweeps. Default metadata history covers up to
7 days within the row and file limits. Labels retain evidence until deleted.
Explicit background watches can outlive the starting client.
Full M3 and M4 acceptance remains open.

- [Survey history and personal labels](history.md)
- [Wide inspection and waterfalls](wide-inspection.md)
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
