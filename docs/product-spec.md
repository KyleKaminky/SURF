# SURF Product Specification

Updated: 2026-11-11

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
personal labels, delivered watch alerts, and meaningful historical comparisons.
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
   the user can eventually save a label with that evidence attached.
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
- SURF is receive-only. Transmission, replay, and signal generation are outside
  this product scope. Raw IQ recording, audio recording, and message-content
  collection are not automatically added by importing an AetherLink capability.
- The current implementation keeps raw IQ inside Rust. Python analysis, MCP, and
  the LLM consume bounded structured results and approved aggregate diagnostics.
  Preserve that boundary during M1. Before adding a decoder that needs another
  local process to own IQ, document the ownership/lifecycle decision and update
  the architecture contract; never quietly route sample buffers through Python
  or MCP. Avoid a wholesale decoder rewrite based only on language preference.
- One controller coordinates receiver use, including any future decoder workers.
  Starts and stops must be bounded, failed workers must release ownership, and
  gaps and incomplete results must remain visible. Multi-radio scheduling is deferred.
- Keep processing local by default, memory/output/storage bounded, and retention
  understandable. Explain any optional external lookup or notification destination.
  Decoded payload text is untrusted data, never instructions for the assistant.

## Delivery order and acceptance gates

**Current focus: M1, prove the existing observe and investigate workflow.**
Substantial capture, observation, inspection, watch, and sweep code already
exists. Close demonstrated user-facing and validation gaps; do not rebuild those
systems or mark this milestone complete solely because tools or tests exist.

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

Do not require protocol decoding, automatic identity, a new frontend, generalized
scheduling, or additional modulation families to finish this milestone.

### M2 One useful decoded signal in the same workflow

Requirements: R4 plus continued R1, R2, R3, R8.

Start with one known ISM sensor/device protocol relevant to the existing setup.
Evaluate an established decoder such as `rtl_433` and AetherLink's integration
patterns before building a new protocol stack. Verify the exact receiver/backend
combination; advertised HackRF support does not imply every decoder supports it.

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
| IQ/audio recording or transmission | A separate explicit product-scope decision; excluded from the current release path |

## Implementation baseline and references

As of 2026-11-11, the reviewed SURF implementation includes native HackRF receive,
bounded observation storage, MCP control, fixed/adaptive sweeps, narrow/wide
inspection, signal episodes/families, and recorded watch alerts. Protocol
enrichment, persistent personal labels, delivered notifications, and automated
historical comparison remain target capabilities. Existing short live tests do
not close all current hardware or desktop-client acceptance gates.

- [Architecture and implementation notes](architecture.md)
- [Receiver validation and limitations](receiver.md)
- [Observation service and ownership](observation-service.md)
- [Native sweep coverage](native-sweeps.md) and [adaptive sweeps](adaptive-sweeps.md)
- [Signal inspection](signal-inspection.md) and [signal episodes](signal-episodes.md)
- [AetherLink reference implementation](https://github.com/N-Erickson/AetherLink-SDR-MCP/tree/eb749f78d0a4dfb5ce407309efdd251b10fafed2)
- [AetherLink's reported validation limits](https://github.com/N-Erickson/AetherLink-SDR-MCP/blob/eb749f78d0a4dfb5ce407309efdd251b10fafed2/CHANGELOG.md)

Keep this baseline concise. Feature documents hold detailed test records; this
specification holds product direction and the active acceptance gate.
