# Film a SURF session

Use a fresh chat connected to the [built checkout](../README.md#get-started).
The server owns one receive job at a time. Keep the chat open until the job
finishes. Open the report links in a browser on the same computer. The
[chart skill](../.agents/skills/surf-charts/SKILL.md) is optional.

## Film the blind test

Enable the [reverse-engineering skill](skills.md) for this example.
The saved TX028 test is the fastest opening on the original machine.
Keep the full bit patterns private when sharing a recording.

> Reopen my latest confirmed blind fan remote test with SURF. Show the
> predicted order, the number of agreeing rows per tap and the time
> between prediction and confirmation. Link the report. No new capture.

The local check returned LIGHT → LIGHT → POWER, with four, four and ten
agreeing rows. The user confirmed that order about 28 seconds after the
prediction was saved. A single success supports the two trained patterns
on this remote. It says nothing about the state of the fan.

To try a new test on the same machine with the frozen profile available,
choose three taps using both buttons and keep the order secret.

> Run a new 60-second blind test on my TX028. Wait for verified sample
> flow before telling me to press. I'll tap three times about two seconds
> apart, then say “done”. Record and show your prediction before asking
> me for the sequence. Save the comparison only after I confirm the order.
> If any window is unclear, tell me which one and leave it unknown.

The [guided workflow](guided-reverse-engineering.md) explains how to
train a profile on a clean checkout. A fresh installation has no private
remote trials. Avoid taps before the cue or during another receiver job.

## One prompt from survey to evidence

[Investigate a band](investigations.md) when you want SURF to choose
follow-ups. Open the live link as soon as it arrives. In the final report,
select the peak and replay the waterfall. Scroll down to the separate decoder
interval. A narrow inspection can legitimately say UNKNOWN even when a later
broadcast decoder recovers checked groups.

> Investigate 92.25–92.75 MHz on the HackRF for up to 55 seconds.
> Follow one peak, link its waterfall while it runs and try decoding FM RDS.
> Show the measured frequency beside the RDS target. Link the full report.

> Rehearse an investigation without hardware. Use simulation over
> 97.16–97.66 MHz for 15 seconds with one follow-up and FM RDS decoding.
> Open the report and show the difference between the independent fixtures.

## Live demos

**Show the waterfall, then the station name.** Use a strong local FM
station. The test receiver recovered “Altitude” at 92.5 MHz in three
separate trials. The waterfall and RDS tool need separate listens.

> Show me a live 200 kHz waterfall centered at 92.5 MHz for 25 seconds on
> the HackRF. Link the page immediately. When it ends, decode FM RDS there
> for 15 seconds. Give me the service name, repeated PI code, checked group
> count and links to both final reports.

**Discover, decode and choose a follow-up.** Requires the
[optional rtl_433 setup](m2-survey-decode.md#prepare-once).

> Use my HackRF to discover and decode 433.05–434.79 MHz for 90 seconds.
> Show me every selected window, what was skipped and a link to the burst
> timeline. Check the last week of hardware observations for recurring
> peaks. Link the heatmap. Don't guess a device from a frequency.

> Without hardware, repeat the discovery on the same band with the simulated
> source and no duration. Show which window passed the checksum, then
> plot the simulated temperature history.

**Watch a decoder accumulate evidence.** Use the [broadcast stream](broadcast.md#live-metadata)
for the timestamps behind a result.

> Simulate a live FM RDS broadcast at 97.3 MHz. Show me when the first
> checked group arrived and when the station name became available.
> Link the final report and explain any difference between the two times.

Specialized displays such as an offline tracking map use the
[optional skills](skills.md) and the same local stream.

**Close the chat and receive a desktop alert.** See
[background watch limits](observation-service.md#background-watches).

> Watch 433.934 MHz ±14.5 kHz on the HackRF in the background for
> 90 seconds. Send one desktop alert on the first track with at least
> 1.5 ms detected and a peak at or above −67 dBFS. Use a ten-second cooldown.
> Tell me the run ID. I'll check the results in a new chat.

In the next chat, ask for the watch's final health, delivery status and
matches. An OS submission can still be hidden by local settings. A quiet
window can have no qualifying activity.

## Survey and inspect

**1. Find activity.** The survey timeline shows listening windows in teal,
gaps in gray and retained detections in orange. See
[how the survey works](native-sweeps.md#try-the-survey-workflow).

> Use SURF to check my HackRF. If ready, survey 88–108 MHz for 25 seconds
> with one-second dwells at 8 MS/s. Wait for completion. Link the report,
> tell me where we listened, and pick one strong frequency to inspect.

**2. Zoom in.** 97.3 MHz gave a clear example on the demo receiver. Use
a strong local channel if reception differs. Open the [waterfall](wide-inspection.md),
press **Replay**, then move the pointer or use the arrow keys to read a cell.
**Save PNG** exports the chart. The six-second replay uses the measured
power grid. Time increases downward.

> Use my HackRF to show an eight-second waterfall centered on 97.3 MHz
> with a 200 kHz span. Link the interactive plot and flag any missing
> samples or clipping. Keep the explanation to two sentences.

**3. Catch a burst.** This is a separate listening session. The example
frequency had intermittent activity here. A quiet window is possible.

> Watch 433.9258 MHz for up to 50 seconds on the HackRF. Match within
> ±12 kHz at −65 dBFS or stronger with at least 10 ms of cumulative detection
> and a 10-second cooldown. Wait in this chat. On the first match tell me
> when it happened, stop the watch, and confirm the final receiver status.

For a picture instead, request a 48-second waterfall with a 100 kHz span
centered on 433.92 MHz. Each new inspection captures its own interval.
A watch has no power grid to reconstruct. Matches arrive through an active
`wait_for_capture` call. A timeout leaves the job running. Continue waiting
if necessary. Only an explicit background watch survives normal disconnect.

**4. Show a sensor reading.** Use the [optional decoder](m2-survey-decode.md#prepare-once).
Keep the change to simulation visible in the recording.

> Use SURF's simulated Acurite sensor at 433.920 MHz. Run the local
> rtl_433 decoder with source simulated and no duration. Show me the model,
> sensor ID, temperature, humidity and integrity check. Label this as simulation.

The expected fixture is Acurite-Tower, ID 42, channel A, 21.5 °C, 42%
humidity, CHECKSUM. These values come from the test frame.

## More things to try

**Reopen and compare** in a new chat using the same database.

> Find my two most recent completed live 88–108 MHz surveys. If they
> are comparable, show what recurred, what changed and where the evidence
> is inconclusive. Link both reports. Use saved results only.

Repeat the first survey once if needed. [Comparison](history.md) checks
settings, healthy exposure and detection limits. The default 7-day
history can prune sooner under load. Exports survive pruning.

**Mark a finding** with a personal note that persists until deleted.

> On my latest completed live survey, label the strongest healthy episode
> “Studio reference”. Show me its measured peak and time. In future lookups
> keep the label attached only to that observation.

**Try a live decode** when an appropriate signal is expected.

> Use the HackRF for one new 50-second rtl_433 probe at 433.9258 MHz.
> Tell me which bursts reached the decoder, whether it returned any fields,
> and what the receiver may have missed. Don't retry.

An experimental probe takes up to three half-second windows. The December
rehearsal had a clear burst and no decoded message. A known compatible
sensor and an independent reading are needed to validate live fields.

**Reopen the saved remote case** on the original workstation.

> Open the saved TX028 investigation without starting the radio. Link the
> timing and bit plots. Which patterns repeated, which check failed and
> what experiment would help next?

The [recorded case](guided-reverse-engineering.md#resume-the-recorded-case)
uses local summaries. A new checkout has no private case data.

## Without a radio

These prompts work with the basic receiver build, without the decoder.

> Simulation only. Make a three-second, 200 kHz waterfall centered on
> 433.92 MHz and link the interactive report. Show me when the three
> spectral lines appear together.

> Simulate a two-second narrow FSK inspection at 433.92 MHz. Link the
> density plots, estimate the separation and explain why the classification
> is provisional.

> Run two simulated native surveys from 303 to 305 MHz, each three seconds
> with one-second dwells. Compare the two reports and explain the coverage.
