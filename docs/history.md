# Comparing surveys and labeling a finding

Try this rehearsal without a radio.

> Run two **simulated** 303–305 MHz native sweeps in sequence. Give each three
> seconds with one-second dwells at 8 MS/s. Compare them, show the measured
> peaks and healthy listening time, and label the strongest recurring episode
> from the second sweep “Bench demo”.

In a fresh chat with the same observation database, ask “Find Bench demo.
Which survey and episode did I mark, and was this simulation or live RF?”
Use the saved measured frequency for a follow-up inspection or watch only
when requested. A follow-up is a separate capture.

## Comparing two retained sweeps

Use `list_recent_sweeps(finished_only=true, source="hackrf-native")` to find
hardware runs, or set `source="simulated"` for a rehearsal. Pass the older
run first to `compare_native_sweeps(earlier_run_id, later_run_id, limit=20, offset=0)`.
Counts cover all bins. The page contains up to 50 findings, with newly
observed bins first. Follow `has_more` to see additional pages.

Both runs must have completed with matching source and recorded settings,
including band, FFT, sample rate, detector, and fixed or adaptive dwell
parameters. The requested durations can differ. Keep the antenna and receiver
setup consistent. SURF cannot check physical changes. Missing or partial
history, mismatched settings, and lack of shared healthy coverage have
distinct results. Default retention is 7 days, subject to the observation
store's limits of 100 captures, 5,000 dwells and 64 MiB. Consult
`get_observation_storage_status` for pruning counts.

The comparison uses [native sweep](native-sweeps.md) 50 kHz buckets. Each
side links its strongest retained episode to a run and supplies measured
frequency, dwell center, approximate Unix times, and relative peak-bin dBFS.
`same_tuning_covered_fraction` counts frequencies visited in healthy dwells
at a common tuning at least once. For each bucket, both listening times use
the later measured peak frequency if present, otherwise the earlier peak.
Only healthy processed sample time outside DC and filter guards counts.

| Outcome | Meaning |
| --- | --- |
| `recurring` | Healthy detections in this bucket in both runs. Check `comparable_listening` before discussing exposure. |
| `newly_observed` | Only the later survey retained a detection under comparable listening conditions. |
| `earlier_only` | Only the earlier survey retained a detection under comparable conditions. |
| `inconclusive` | An unmatched bin lacks shared tuning, comparable sample time, or sufficient detection evidence. The row gives the reason. |

For a one-sided finding the other run must have a healthy visit to the
peak's tuning. Sum the smaller sample count at each shared eligible tuning.
This matched time must cover at least 75% of the longer exposure. The
cutoff does not estimate detection probability. SURF also abstains
when the other run could have omitted candidates because of detector or
track limits, or when a detection lies within 12.5 kHz across a bin boundary.
Different sources can share a bucket. Intermittent visits can miss activity.
No result establishes an emitter's identity, arrival, or departure.

## Environmental memory

Ask “Which signals near 433.959 MHz have repeated over the last week?
Use saved data only.” The read-only call is
`get_environment_memory(target_hz=433959000, lookback_hours=168)`.
The default range is 433.05–434.79 MHz. Supply `start_freq_hz` and
`end_freq_hz` for another range. Omit the target to rank up to eight groups.

SURF rebuilds the answer from retained, fixed-tuning observations on each
request. A fresh chat can use the same database. Hardware and simulation
stay separate. A missing record after pruning supplies no evidence. A
changed antenna, location or physical setup can affect these comparisons.

- Groups use measured centers and a ±5 kHz tolerance. A requested target
  is evaluated separately even if it falls outside the highest ranked groups.
  Nearby signals can still overlap.
- Only within-session onset gaps count. Overlaps and gaps up to 150 ms
  merge. Sweeps, failed reception, host drops and sample discontinuities
  cannot supply a period. Limited lists can support positive observations
  while missing other bursts.
- A proposed period needs at least three matching gaps and 75% agreement.
  A gap may span one to four periods. At least half the matches must be
  single periods. The error allowance is 1% of one period, bounded to
  5–200 ms. Jitter is the median absolute deviation of the matching
  per-cycle intervals. Frequency and regular timing alone cannot establish
  a shared transmitter.
- Timing support can span different receiver center frequencies with
  matching recorded detector settings. The comparison of the latest
  visit with an earlier visit requires the same tuning, settings and mode.
  A one-sided result requires complete evidence and at least 75% as much
  exposure in the shorter session as the longer one.

For a new measurement, [test the pattern](investigations.md#follow-a-repeating-signal).

### Prior focused attempts

Each environmental group can include `focused_history` for healthy
focused probes whose measured triggers fell in that neighborhood.
The counts distinguish no message, candidate, worker failure with usable
trigger metadata and observation-only windows. Earlier attempts can have
no spectral measurements. The reported number of spectral windows is the
denominator for the lag search. No decoder fields are copied into memory.

A repeated envelope lag can become a hypothesis when at least three
windows across two captures agree within ±128 µs of a measured bin,
more than a third of the spectral windows support it and there is no
equally strong distant alternative. SURF checks each winning correlation
against both a 0.15 floor and twice its window's reference maximum.
The next investigation can then test the prediction independently.

## Personal labels

Call `save_signal_label(run_id, episode_id, label)` with a measured healthy
episode from a finished fixed or adaptive sweep. Obtain the exact ID from
`get_signal_episodes` or a comparison's `peak_episode`. Saving again on the
same run and episode renames it while the survey is retained.
`list_signal_labels(limit=20, offset=0)` returns the saved evidence newest
first. `delete_signal_label(label_id)` removes that note and snapshot and
leaves the survey unchanged.

The local file beside the observation database has the suffix
`.labels.sqlite3`. It holds up to 256 personal notes of 1–80 printable
characters with their source, capture ID, settings, tuning, timing and peak.
These snapshots persist until deleted, even after the full survey expires.
Labels apply only to their original run and episode. They are user-supplied
data and never validated identities or instructions.

## Activity over time

> Over the last seven days, what repeated between 433.05 and 434.79 MHz?
> Link the heatmap and timing plots. How much healthy listening time
> supports the strongest recurring group?

`get_signal_history(433050000, 434790000, lookback_hours=168)` combines
finished fixed monitoring, watches, usable sweep dwells and bounded decoder
summaries. The source defaults to hardware. Use `source="simulated"` for
rehearsals. Wide and narrow inspections use different measurement rules
and stay separate. A failed or empty capture cannot supply healthy time.

- Results rank groups by sessions, tracks and peak. The frequencies shown
  are measured peaks. Grouping rounds to the nearest 25 kHz. Drift can
  split a source or merge several. The matrix shows the last 32 visits.
  Hover for track counts and healthy exposure at each peak. A cell can
  have tracks elsewhere in its group with zero exposure at the exact peak.
- Fixed runs merge overlapping detections and gaps up to 150 ms. The
  histogram includes gaps between merged onsets only within a single run.
  A median requires at least two gaps. Missing detections can make the
  gaps longer. Periodicity and transmitter identity remain unverified.
- The calendar groups sessions by UTC start hour. Healthy sample time can
  be much shorter than the requested window. Limited runs include pruned,
  omitted or incomplete evidence. Use `compare_native_sweeps` to compare
  like-for-like exposure.

## Sensor candidates

> Show the simulated weather sensor's temperature and humidity history.
> Keep each model, ID and channel separate.

Use `get_sensor_history` once per metric, with `source="simulated"` in this
example. The default is hardware over the last 72 hours. Queries can look back
up to 30 days within the latest 256 probe summaries. Only completed jobs
with candidate fields qualify. Hardware results need clean host counters and
no discontinuities. Each point marks a window start. Identical repeated
values in the same window count once. A missing point has no implied value.
Charts show the eight most recently seen series and up to 256 points each.
Reported IDs can collide and fields still need independent validation.
