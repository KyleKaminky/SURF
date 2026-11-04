# Signal Episodes

`get_signal_episodes(run_id, limit=50, offset=0)` returns a bounded page of
activity windows derived from a native sweep, adaptive sweep, or wide spectral
inspection. The common `surf.signal_episodes.v3` response is metadata only. It
does not store or expose raw IQ, decoded traffic, or device identities. Existing
sweep reports are unchanged; older wide reports remain readable.

```text
start_adaptive_sweep(...)
get_native_sweep_status(run_id)
get_native_sweep_results(run_id)
get_signal_episodes(run_id, limit=50, offset=0)
```

For sweeps, each retained confirmed track in a **healthy dwell** becomes one
episode. Repeated visits produce separate episodes; SURF does not infer that a
transmitter stayed on during the gaps between visits. `related_target_id` links
an adaptive candidate to its target when the frequencies match within 25 kHz.
Same-dwell target updates take precedence; if a completed target has no update
in a later dwell, the episode can still link to the run's retained target list.
This is a retrospective frequency association, not a device ID. During a
running sweep, links can change as new target updates arrive. Target-level
provisional modulation is never copied to individual episodes. New adaptive
dwell v4 reports collect at most 64 spaced channel-inspection windows (typically
262 ms) for a held candidate. The most recent 0.5 seconds of scan IQ is replayed
inside Rust after the dwell, so a burst that triggers a hold can contribute
evidence even if it ends before the hold begins. A usable final partial window
can cover the hold tail. This IQ is transient and never written or exposed. A
confirmed track is classified only when its time and frequency match those
windows, at least 100 ms of detected time
is present, and the windows agree. Conflicting, inadequate, clipped, or
discontinuous evidence produces `UNKNOWN` with a decision reason. Older dwells
have no episode-specific evidence and remain `UNKNOWN`. The bounded features,
counts, and decision are stored; IQ is not. Unhealthy dwells are excluded and
counted.

For wide inspections, 64 activity bins produce **coarse activity windows**. A
bin is included when its frame count is at least the greater of
five frames or 10% of the run's busiest bin. Adjacent qualifying bins form one
window. The same rule selects which reported components were active in that
window. Components sharing a coarse window may still come from different
sources. `component_frequencies_hz` is not an occupied-bandwidth estimate.

New wide v3 reports give each episode its own first/last observed active frame,
span-wide FFT-bin peak, and same-frame `component_pairs`. The frame timing
resolution is 0.512 ms, but `segmentation_resolution_ms` remains the coarse bin
width (about 4.7 seconds for a five-minute inspection). A window can contain
multiple separated bursts; first-to-last is not continuous airtime. The
episode peak may be from an unreported line, not necessarily the representative
component. Pair overlap is evidence of simultaneous spectral components, not
proof of one emitter. Older v2 reports keep coarse bin bounds and a
component's **run-level** peak; their `component_pairs` list is empty because
per-episode overlap was not retained. Version 1 wide reports remain readable
but cannot yield component-timeline episodes. `detected_time_ms` counts positive
frames within selected bins in either version.

Every response includes session status, report validity where available,
retained-history completeness, excluded unhealthy dwell count, omitted wide
episode windows, total episode
count, pagination, and a note on interpretation. Empty episodes are not proof
of silence: there may have been no valid coverage, low activity below the
episode threshold, an unsupported historical report, or pruned records. Power
is relative, uncalibrated dBFS. `retained_history_complete` means the stored
metadata sequence appears complete, **not** that the RF band was covered
continuously. See the [schema](../schemas/signal_episodes.v3.schema.json)
for the exact field contract.
