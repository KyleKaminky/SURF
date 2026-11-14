# Guided reverse engineering and decoder development

Date: 2026-11-13. Status: requirements and proposed first slice; implementation
is not scheduled. Product requirement: R9, preserving R1–R5 and R8.
The [product specification](product-spec.md) controls priorities and acceptance.

## User outcome

“I have this remote; help me reverse engineer it.” SURF should guide the user
from an unfamiliar transmission to a reproducible decoder candidate and, when
the evidence supports it, useful validated fields. The LLM plans experiments,
chooses diagnostics, proposes framing and field hypotheses, and authors candidate
decoding rules. Local tools perform the measurements and execute the tests.

The user operates their device and answers questions about it. They should not
have to assemble shell commands, manage decoder processes, repeatedly record
the same evidence, or learn plotting libraries to make progress. A useful
unresolved outcome preserves what was learned and names the next discriminating
experiment; SURF must not manufacture a successful decoder to finish the flow.

## Intended workflow

| Stage | SURF behavior | Evidence or result |
| --- | --- | --- |
| Establish the question | Collect model/FCC ID when available, available controls, and the behavior the user wants to recognize. Examine existing evidence before requesting measurements. | Device claims, source links, known facts, and unknowns; an exact model is useful but not required. |
| Choose an experiment | Explain which action and observation could distinguish competing hypotheses. Specify listening duration, recording limits, and a stopping condition. Ask before additional captures; show listening only after sample flow is verified. | Experiment plan and user-reported actions, with approximate timing kept separate from sample timing. |
| Preserve evidence | Save authorized bounded windows locally through Rust, with settings, offsets, integrity, and coverage/health metadata. Reuse them for offline work. | A durable investigation record linked to an immutable recording manifest; missing or partial coverage remains visible. |
| Inspect and hypothesize | Produce selected diagnostics and plots, compare repeated bursts, and assess existing decoder paths. Explain what each observation supports or contradicts. | Measured timing and candidate frames; explicit alternative framing, polarity, and field interpretations where unresolved. |
| Build and test a candidate | Generate a bounded decoder configuration, run it offline, revise it against development evidence, and report positive and negative results. | Versioned candidate, exact engine/build provenance, fixture associations, test outcomes, and remaining assumptions. |
| Validate and retain | Freeze a candidate before evaluating independent evidence. Confirm only the claimed fields, or retain an unresolved result and next useful experiment. | Scoped validation report and reproducible decoder package; accepted fields can later enter ordinary SURF decoding through its normal integration gates. |

Pause, resume, cancellation, and worker failure must preserve completed evidence.
An investigation records its question, capture references, user action labels,
diagnostics, hypotheses and their supporting/contradicting evidence, candidate
revisions, test results, and next step. Resuming must not require replaying the
entire conversation or redoing a capture. Original evidence is not overwritten
when an interpretation changes.

## Learn from the TX028 investigation

The [fan assessment](m2-tx028.md) supplies a real unresolved case. Three saved
windows from a user-reported light-button test produced ten agreeing frame
slices, each a leading 1 plus `0xFFF31B`. They conflict with the external
reference's proposed prefix and light-command values. This is evidence of a
repeatable candidate bit pattern in those windows, not validated command meaning
or device identity. The existing recording was already used for development;
it cannot later be relabeled as an independent validation set.

This case exposes product needs: save reusable evidence early, make diagnostic
plots available, distinguish a successful tool run with no matching message from
absent RF, question external recipes, and put a limit on each investigation step.
FCC filings can support the physical facts they actually document. Community
notes can supply hypotheses. Neither overrides contradictory measured evidence
or establishes undocumented bit meanings. Frequency alone never selects a protocol.

## Diagnostics and reusable playbooks

Plots answer a specific question and link to their input windows, processing
settings, units, and analysis revision. Prefer a few useful views over a dashboard.

| View | Question it answers | Required qualification |
| --- | --- | --- |
| Spectrum or waterfall overview | Where and when does candidate activity appear within the observed band? | Show tuning, resolution, observed coverage, and gaps; RF levels retain their actual units. |
| Bounded envelope view and pulse/gap histogram | Do bursts repeat, and are there plausible timing groups? | Label channel/filtering, aggregation and normalization; diagnostic levels are not calibrated power. |
| Candidate frame alignment and difference view | Which bits repeat or change between trials and controls? | Show framing/polarity assumptions, incomplete rows and disagreements; colored bit groups are not validated fields. |
| Validation comparison | Does a fixed candidate generalize to held-out actions and reject negative controls? | Separate development, synthetic, held-out recorded, and live/chat evidence. |

Reusable agent playbooks may describe how to choose these views, compare timing
and framing hypotheses, assess reference quality, select the next experiment,
and write a validation report. They guide reasoning and existing tools; they do
not grant sample access or make an invented analysis result true. No skill file
or new plotting capability is delivered by this requirements document.

Rust computes approved bounded summaries or plot-ready aggregates; Python may
render those outputs without reading IQ. MCP and the LLM receive summaries,
candidate bits, and evidence-linked artifacts, never sample buffers. Artifact
and diagnostic contracts must be defined before exposing them through chat.
Keep the existing exclusive receiver ownership and
[local recording limits](decisions/0002-local-iq-fixtures.md). Any expansion of
recording or decoder IQ ownership needs an explicit architecture decision.

## Candidate and validation contract

- Choose a decoder path from measured signal characteristics, available framing
  evidence, and the engine's demonstrated capabilities on the actual input path.
  Frequency, modulation and bandwidth guide investigation but do not determine
  packet structure or field meaning. For the first slice, use one constrained
  rtl_433 flex configuration; an unsupported fit is an explicit result.
- The LLM can author and revise timing/framing/field rules. A native worker must
  validate the permitted configuration and enforce fixed resource limits before
  execution. Extend the current fixed-profile contract explicitly before enabling
  generated configurations. The LLM does not supply arbitrary shell commands,
  executable paths, or runtime arguments to the candidate runner.
- Record the profile/configuration hash, engine and executable identity, processing
  settings, source manifests, and test selection. A candidate's recording and
  analysis provenance remain separate. An offline result is never labeled live.
- Repeated bits establish repeatability under a particular interpretation.
  Field names require additional evidence. Separate user labels, tentative
  mappings, validated commands, protocol identifiers, and actual device state.
  Do not claim checksum integrity or authentication where none was established.
- Synthetic fixtures test implementation behavior. Recordings used to design or
  tune a candidate are development evidence. Freeze the candidate and evaluate
  held-out trials that were not used to choose its rules; repeats from the same
  burst are not independent trials. If a failure drives a revision, that trial
  becomes development evidence and fresh held-out evidence is needed.
- Validate a command distinction against controlled actions and relevant negative
  controls. For a claimed address field, vary the address setting or provide
  equivalent independent evidence; otherwise leave it unknown. An observed
  request does not prove the receiver acted on it. State the tested device and
  conditions; one unit does not establish support for a whole model family.
- Promote only the fields supported by the validation report. Retain unsupported,
  no-message, unavailable, failed and uncertain outcomes. Decoder failure must
  preserve RF observations and partial results. A candidate that fits one saved
  pattern alone remains an experimental candidate.

## Bounded first slice and completion evidence

Proposed scope: one user-owned OOK/ASK remote, the existing HackRF/Rust recording
path, and one rtl_433 flex candidate. Start with the saved TX028 fixture to build
the investigation experience; it does not guarantee that this profile engine
can validate the fan's protocol. The first implementation task is a resumable
offline investigation report with pulse/gap and frame-comparison views, followed
by a constrained candidate test. This task uses existing evidence and needs no
new capture. Its honest current outcome may be repeatable bits with unknown fields.

Completion of the broader first slice requires:

1. Through connected chat, open the saved investigation, inspect evidence-linked
   diagnostics, generate/test a bounded candidate, and resume after restart.
   The ordinary workflow requires no user-authored scripts or decoder CLI options.
2. Demonstrate failure and cancellation without losing evidence, opening hardware
   during offline analysis, leaking IQ, or exceeding declared output/storage limits.
3. For a successful decoder, distinguish at least two controlled commands on
   independent held-out trials and reject relevant no-action/malformed controls.
   Report trial counts and all mismatches; explicitly limit untested fields.
   Arrange new labeled captures only after asking the user.
4. Show the resulting validated fields in SURF's normal observation/chat workflow
   with decoder provenance and qualified association. Keep automated fixtures,
   simulated signals, recorded hardware validation and live/chat acceptance distinct.
5. Exercise an unresolved investigation: contradictory evidence cannot produce a
   validated command. Retain the candidate, explain the uncertainty, and propose
   one bounded next step. This verifies honest failure behavior, not successful
   decoder development or completion of M2.

At each step, state the question, bounded work budget, expected evidence, and
exit condition. Pause when the budget is exhausted or no tested hypothesis
explains the evidence; do not automatically broaden protocol scope or recapture.
Measure elapsed and user-attended time to repeatable frames and validated fields,
capture count, user actions, candidate revisions, held-out successes and false
matches. Faster investigation is the goal; no speedup is claimed before measurement.

General decoder synthesis, arbitrary generated DSP, additional modulation families,
and automatic live integration are outside this first slice. M2 remains one useful
validated decoded signal through chat. R9 defines how SURF could help develop a
decoder when support is missing; it does not require M2 to solve every unfamiliar
signal or resume the paused fan investigation.
