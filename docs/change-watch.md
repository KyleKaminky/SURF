# Watch for activity outside previously observed frequencies

Choose one completed fixed monitor or watch as a baseline. For example,
ask SURF to check the HackRF, monitor 434.420 MHz for 60 seconds, then
watch 433.920 MHz ±200 kHz for five minutes using that recording as the
baseline. The 500 kHz tuning offset keeps the watch away from DC.

```text
check_receiver()
start_monitoring(center_freq_hz=434420000, duration_seconds=60)
wait_for_capture(run_id)
start_frequency_watch(frequency_hz=433920000, tolerance_hz=200000,
                      duration_seconds=300, baseline_run_id=run_id)
wait_for_capture(watch_run_id)
```

Wait until monitoring completes before starting the watch. Repeat waits
after timeouts. The same option works with `start_background_watch` and
the `surf-watch --baseline-run-id` flag. Omitting the ID leaves the
[ordinary watch](observation-service.md#frequency-watches-without-a-chat-app) unchanged.

- The source, tuning and recorded detector settings must match. Keep the
  physical receiver and antenna setup unchanged. SURF cannot verify swaps.
  Require at least 10 seconds of processed samples. Request 12 seconds or
  longer to allow for startup. A healthy run with zero confirmed tracks
  excludes nothing. Failed, cancelled, gapped, incomplete or pruned
  baselines cannot start a watch.
- Each confirmed baseline track excludes its mean frequency ±25 kHz,
  including both endpoints, regardless of power. SURF merges and clips
  these intervals to the watch band at startup. A fully excluded band
  is rejected. `get_monitoring_status(watch_run_id)` shows the sample
  time and frozen `watch.excluded_ranges_hz` even if the baseline expires.
- A match means the new track mean falls outside those intervals and meets
  the ordinary watch thresholds. Drift can produce a match, nearby signals
  can mask each other and intermittent activity can escape a short baseline.
  A match alone cannot establish device identity or arrival.
