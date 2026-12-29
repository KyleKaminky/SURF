//! Bounded, capture-local activity tracking. These are signal tracks, not devices.
use crate::{dsp::BurstCandidate, event::ModulationGuess};
use serde::Serialize;

#[derive(Debug, Clone, Copy, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum EndReason {
    IdleTimeout,
    CaptureEnd,
    CaptureError,
    SampleGap,
    TimeDiscontinuity,
    Capacity,
}

#[derive(Debug, Clone, Copy, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ObservationState {
    Active,
    Ended,
}

#[derive(Debug, Clone, Copy, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum Activity {
    Brief,
    Intermittent,
    Sustained,
}

#[derive(Debug, Clone, Serialize)]
pub struct SignalObservation {
    pub schema_version: &'static str,
    /// Unique only within one capture. Updates replace the previous snapshot.
    pub observation_id: u64,
    pub state: ObservationState,
    pub end_reason: Option<EndReason>,
    pub first_seen: f64,
    pub last_seen: f64,
    pub duration_ms: f64,
    pub detected_time_ms: f64,
    pub detection_count: u64,
    pub frequency_hz: u64,
    pub frequency_min_hz: u64,
    pub frequency_max_hz: u64,
    pub mean_bandwidth_hz: u64,
    pub peak_power_dbfs: f32,
    pub mean_peak_power_dbfs: f64,
    pub mean_noise_floor_dbfs: f64,
    pub detected_fraction: f64,
    pub activity: Activity,
    pub modulation_guess: ModulationGuess,
}

#[derive(Debug, Clone, Copy)]
pub struct TrackerConfig {
    pub frequency_tolerance_hz: u64,
    pub gap_seconds: f64,
    pub frame_seconds: f64,
    pub update_seconds: f64,
    pub max_tracks: usize,
    pub min_detections: u64,
    pub strong_peak_snr_db: f32,
}

struct Track {
    confirmed: bool,
    id: u64,
    anchor_hz: u64,
    first_seen: f64,
    last_seen: f64,
    last_frame: f64,
    last_emitted: f64,
    count: u64,
    frequency_sum: f64,
    frequency_min: u64,
    frequency_max: u64,
    bandwidth_sum: f64,
    power_sum: f64,
    noise_sum: f64,
    peak: f32,
}

impl Track {
    fn new(id: u64, time: f64, candidate: &BurstCandidate) -> Self {
        Self {
            confirmed: false,
            id,
            anchor_hz: candidate.frequency_hz,
            first_seen: time,
            last_seen: time,
            last_frame: time,
            last_emitted: time,
            count: 0,
            frequency_sum: 0.0,
            frequency_min: candidate.frequency_hz,
            frequency_max: candidate.frequency_hz,
            bandwidth_sum: 0.0,
            power_sum: 0.0,
            noise_sum: 0.0,
            peak: f32::NEG_INFINITY,
        }
    }

    fn add(&mut self, time: f64, frame_seconds: f64, candidate: &BurstCandidate) {
        self.last_frame = time;
        self.last_seen = time + frame_seconds;
        self.count += 1;
        self.frequency_sum += candidate.frequency_hz as f64;
        self.frequency_min = self.frequency_min.min(candidate.frequency_hz);
        self.frequency_max = self.frequency_max.max(candidate.frequency_hz);
        self.bandwidth_sum += candidate.bandwidth_hz as f64;
        self.power_sum += candidate.power_db as f64;
        self.noise_sum += candidate.noise_floor_db as f64;
        self.peak = self.peak.max(candidate.power_db);
    }

    fn snapshot(&self, frame_seconds: f64, end_reason: Option<EndReason>) -> SignalObservation {
        let count = self.count as f64;
        let span = (self.last_seen - self.first_seen).max(frame_seconds);
        let detected = count * frame_seconds;
        let fraction = (detected / span).min(1.0);
        SignalObservation {
            schema_version: "surf.signal_observation.v1",
            observation_id: self.id,
            state: if end_reason.is_some() {
                ObservationState::Ended
            } else {
                ObservationState::Active
            },
            end_reason,
            first_seen: self.first_seen,
            last_seen: self.last_seen,
            duration_ms: span * 1000.0,
            detected_time_ms: detected * 1000.0,
            detection_count: self.count,
            frequency_hz: (self.frequency_sum / count).round() as u64,
            frequency_min_hz: self.frequency_min,
            frequency_max_hz: self.frequency_max,
            mean_bandwidth_hz: (self.bandwidth_sum / count).round() as u64,
            peak_power_dbfs: self.peak,
            mean_peak_power_dbfs: self.power_sum / count,
            mean_noise_floor_dbfs: self.noise_sum / count,
            detected_fraction: fraction,
            activity: if span < 2.0 {
                Activity::Brief
            } else if fraction >= 0.8 {
                Activity::Sustained
            } else {
                Activity::Intermittent
            },
            modulation_guess: ModulationGuess::Unknown,
        }
    }
}

pub struct ObservationTracker {
    config: TrackerConfig,
    tracks: Vec<Track>,
    next_id: u64,
    previous_time: Option<f64>,
    pub capacity_evictions: u64,
    pub confirmed_tracks: u64,
    pub suppressed_tracks: u64,
    pub suppressed_detections: u64,
}

impl ObservationTracker {
    pub fn new(config: TrackerConfig) -> Self {
        assert!(config.max_tracks > 0);
        assert!(config.min_detections > 0);
        assert!(config.strong_peak_snr_db.is_finite() && config.strong_peak_snr_db > 0.0);
        assert!(config.frame_seconds.is_finite() && config.frame_seconds > 0.0);
        assert!(config.gap_seconds.is_finite() && config.gap_seconds >= 0.0);
        assert!(config.update_seconds.is_finite() && config.update_seconds > 0.0);
        Self {
            tracks: Vec::with_capacity(config.max_tracks),
            config,
            next_id: 1,
            previous_time: None,
            capacity_evictions: 0,
            confirmed_tracks: 0,
            suppressed_tracks: 0,
            suppressed_detections: 0,
        }
    }

    pub fn confirmed_snapshots(&self) -> Vec<SignalObservation> {
        self.tracks
            .iter()
            .filter(|track| track.confirmed)
            .map(|track| track.snapshot(self.config.frame_seconds, None))
            .collect()
    }

    /// Whether a particular confirmed track took a detection in this exact frame.
    pub fn detected_in_frame(&self, id: u64, time: f64) -> bool {
        self.tracks
            .iter()
            .any(|track| track.id == id && track.confirmed && track.last_frame == time)
    }

    /// Called on every FFT frame, including frames without detections. Append
    /// snapshots to a caller-owned buffer; the caller clears it between frames.
    pub fn observe(
        &mut self,
        time: f64,
        candidates: &[BurstCandidate],
        sample_gap: bool,
        output: &mut Vec<SignalObservation>,
    ) {
        assert!(time.is_finite());
        if sample_gap {
            self.finish(EndReason::SampleGap, output);
        } else if self.previous_time.is_some_and(|previous| time <= previous) {
            self.finish(EndReason::TimeDiscontinuity, output);
        }
        self.previous_time = Some(time);
        let mut index = 0;
        while index < self.tracks.len() {
            if time - self.tracks[index].last_seen > self.config.gap_seconds + 1e-6 {
                self.close(index, EndReason::IdleTimeout, output);
            } else {
                index += 1;
            }
        }

        for candidate in candidates {
            // Fixed anchor avoids chaining a drifting peak across unrelated signals.
            // One assignment per track per FFT prevents simultaneous peaks merging.
            let matched = self
                .tracks
                .iter()
                .enumerate()
                .filter(|(_, track)| {
                    track.last_frame != time
                        && track.anchor_hz.abs_diff(candidate.frequency_hz)
                            <= self.config.frequency_tolerance_hz
                })
                .min_by_key(|(_, track)| {
                    (track.anchor_hz.abs_diff(candidate.frequency_hz), track.id)
                })
                .map(|(index, _)| index);
            let index = matched.unwrap_or_else(|| {
                if self.tracks.len() == self.config.max_tracks {
                    let oldest = self
                        .tracks
                        .iter()
                        .enumerate()
                        .min_by(|(_, a), (_, b)| {
                            a.confirmed
                                .cmp(&b.confirmed)
                                .then(a.last_seen.total_cmp(&b.last_seen))
                                .then(a.id.cmp(&b.id))
                        })
                        .unwrap()
                        .0;
                    self.close(oldest, EndReason::Capacity, output);
                    self.capacity_evictions += 1;
                }
                self.tracks.push(Track::new(self.next_id, time, candidate));
                self.next_id += 1;
                self.tracks.len() - 1
            });
            self.tracks[index].add(time, self.config.frame_seconds, candidate);
            let track = &mut self.tracks[index];
            if !track.confirmed
                && (track.count >= self.config.min_detections
                    || candidate.power_db - candidate.noise_floor_db
                        >= self.config.strong_peak_snr_db)
            {
                track.confirmed = true;
                self.confirmed_tracks += 1;
            }
        }

        for track in &mut self.tracks {
            if track.confirmed
                && time + self.config.frame_seconds - track.last_emitted
                    >= self.config.update_seconds
            {
                output.push(track.snapshot(self.config.frame_seconds, None));
                track.last_emitted = time + self.config.frame_seconds;
            }
        }
    }

    pub fn finish(&mut self, reason: EndReason, output: &mut Vec<SignalObservation>) {
        while !self.tracks.is_empty() {
            self.close(self.tracks.len() - 1, reason, output);
        }
        self.previous_time = None;
    }

    fn close(&mut self, index: usize, reason: EndReason, output: &mut Vec<SignalObservation>) {
        let track = self.tracks.swap_remove(index);
        if track.confirmed {
            output.push(track.snapshot(self.config.frame_seconds, Some(reason)));
        } else {
            self.suppressed_tracks += 1;
            self.suppressed_detections += track.count;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn config() -> TrackerConfig {
        TrackerConfig {
            frequency_tolerance_hz: 8000,
            gap_seconds: 0.15,
            frame_seconds: 0.01,
            update_seconds: 1.0,
            max_tracks: 64,
            min_detections: 1,
            strong_peak_snr_db: 30.0,
        }
    }

    fn candidate(frequency_hz: u64, power_db: f32) -> BurstCandidate {
        BurstCandidate {
            frequency_hz,
            power_db,
            bandwidth_hz: 12000,
            noise_floor_db: -80.0,
            modulation_guess: ModulationGuess::Unknown,
        }
    }

    fn confirming() -> ObservationTracker {
        ObservationTracker::new(TrackerConfig {
            min_detections: 3,
            ..config()
        })
    }

    #[test]
    fn weak_blips_are_counted_but_not_published() {
        for count in 1..=2 {
            let mut tracker = confirming();
            let mut out = Vec::new();
            for frame in 0..count {
                tracker.observe(
                    frame as f64 * 0.01,
                    &[candidate(304000000, -60.0)],
                    false,
                    &mut out,
                );
            }
            tracker.finish(EndReason::CaptureEnd, &mut out);
            assert!(out.is_empty());
            assert_eq!(tracker.suppressed_tracks, 1);
            assert_eq!(tracker.suppressed_detections, count);
            assert_eq!(tracker.confirmed_tracks, 0);
        }
    }

    #[test]
    fn confirmation_preserves_early_detections_and_original_start() {
        let mut tracker = confirming();
        let mut out = Vec::new();
        for frame in 0..3 {
            tracker.observe(
                frame as f64 * 0.01,
                &[candidate(304000000, -60.0)],
                false,
                &mut out,
            );
        }
        tracker.finish(EndReason::CaptureEnd, &mut out);
        assert_eq!(out.len(), 1);
        assert_eq!(out[0].first_seen, 0.0);
        assert_eq!(out[0].detection_count, 3);
        assert_eq!(tracker.confirmed_tracks, 1);
        assert_eq!(tracker.suppressed_tracks, 0);
    }

    #[test]
    fn strong_single_frame_is_preserved_at_confirmation_boundary() {
        let mut tracker = confirming();
        let mut out = Vec::new();
        tracker.observe(0.0, &[candidate(304000000, -50.0)], false, &mut out);
        tracker.finish(EndReason::CaptureEnd, &mut out);
        assert_eq!(out.len(), 1);
        assert_eq!(out[0].detection_count, 1);
        assert_eq!(tracker.confirmed_tracks, 1);
    }

    #[test]
    fn unconfirmed_tracks_never_leak_periodic_updates() {
        let mut tracker = ObservationTracker::new(TrackerConfig {
            min_detections: 1000,
            ..config()
        });
        let mut out = Vec::new();
        for frame in 0..150 {
            tracker.observe(
                frame as f64 * 0.01,
                &[candidate(304000000, -60.0)],
                false,
                &mut out,
            );
        }
        assert!(out.is_empty());
        tracker.finish(EndReason::CaptureEnd, &mut out);
        assert!(out.is_empty());
        assert_eq!(tracker.suppressed_detections, 150);
    }

    #[test]
    fn confirmation_does_not_accumulate_across_capture_gaps() {
        let mut tracker = confirming();
        let mut out = Vec::new();
        for frame in 0..4 {
            tracker.observe(
                frame as f64 * 0.01,
                &[candidate(304000000, -60.0)],
                frame == 2,
                &mut out,
            );
        }
        tracker.finish(EndReason::CaptureEnd, &mut out);
        assert!(out.is_empty());
        assert_eq!(tracker.suppressed_tracks, 2);
        assert_eq!(tracker.suppressed_detections, 4);
    }

    #[test]
    fn capacity_pressure_evicts_tentative_tracks_before_confirmed_tracks() {
        let mut tracker = ObservationTracker::new(TrackerConfig {
            min_detections: 3,
            max_tracks: 2,
            ..config()
        });
        let mut out = Vec::new();
        tracker.observe(0.0, &[candidate(100000, -40.0)], false, &mut out);
        tracker.observe(0.01, &[candidate(200000, -60.0)], false, &mut out);
        tracker.observe(0.02, &[candidate(300000, -60.0)], false, &mut out);
        assert_eq!(tracker.capacity_evictions, 1);
        assert_eq!(tracker.suppressed_tracks, 1);
        assert!(out.is_empty());
        tracker.finish(EndReason::CaptureEnd, &mut out);
        assert_eq!(out.len(), 1);
        assert_eq!(out[0].frequency_hz, 100000);
        assert_eq!(out[0].end_reason, Some(EndReason::CaptureEnd));
    }

    #[test]
    fn one_detection_policy_preserves_weak_short_activity() {
        let mut tracker = ObservationTracker::new(config());
        let mut out = Vec::new();
        tracker.observe(0.0, &[candidate(304000000, -60.0)], false, &mut out);
        tracker.finish(EndReason::CaptureEnd, &mut out);
        assert_eq!(out.len(), 1);
        assert_eq!(tracker.suppressed_tracks, 0);
    }

    #[test]
    fn bridges_short_gaps_and_power_changes_but_not_separate_presses() {
        let mut tracker = ObservationTracker::new(config());
        let mut out = Vec::new();
        tracker.observe(0.0, &[candidate(304000000, -30.0)], false, &mut out);
        tracker.observe(0.16, &[candidate(304003000, -55.0)], false, &mut out);
        tracker.observe(0.33, &[candidate(304000000, -35.0)], false, &mut out);
        tracker.finish(EndReason::CaptureEnd, &mut out);
        assert_eq!(out.len(), 2);
        assert_eq!(out[0].detection_count, 2);
        assert!((out[0].duration_ms - 170.0).abs() < 1e-6);
        assert!((out[0].detected_time_ms - 20.0).abs() < 1e-6);
        assert_eq!(out[0].peak_power_dbfs, -30.0);
        assert_eq!(out[0].end_reason, Some(EndReason::IdleTimeout));
        assert_ne!(out[0].observation_id, out[1].observation_id);
    }

    #[test]
    fn simultaneous_peaks_get_distinct_tracks_even_within_tolerance() {
        let mut tracker = ObservationTracker::new(config());
        let mut out = Vec::new();
        let candidates = [candidate(304000000, -60.0), candidate(304004000, -35.0)];
        tracker.observe(0.0, &candidates, false, &mut out);
        tracker.observe(0.01, &candidates, false, &mut out);
        tracker.finish(EndReason::CaptureEnd, &mut out);
        assert_eq!(out.len(), 2);
        assert!(out.iter().all(|o| o.detection_count == 2));
        assert_ne!(out[0].frequency_hz, out[1].frequency_hz);
    }

    #[test]
    fn fixed_anchor_prevents_frequency_chaining() {
        let mut tracker = ObservationTracker::new(config());
        let mut out = Vec::new();
        for (i, freq) in [304000000, 304007000, 304014000].into_iter().enumerate() {
            tracker.observe(i as f64 * 0.01, &[candidate(freq, -40.0)], false, &mut out);
        }
        tracker.finish(EndReason::CaptureEnd, &mut out);
        assert_eq!(out.len(), 2);
        assert_eq!(out.iter().map(|o| o.detection_count).sum::<u64>(), 3);
    }

    #[test]
    fn coverage_gaps_and_reversed_clocks_close_tracks() {
        let mut tracker = ObservationTracker::new(config());
        let mut out = Vec::new();
        let c = [candidate(304000000, -40.0)];
        tracker.observe(1.0, &c, false, &mut out);
        tracker.observe(1.02, &c, true, &mut out);
        tracker.observe(0.5, &c, false, &mut out);
        tracker.finish(EndReason::CaptureEnd, &mut out);
        assert_eq!(out.len(), 3);
        assert_eq!(out[0].end_reason, Some(EndReason::SampleGap));
        assert_eq!(out[1].end_reason, Some(EndReason::TimeDiscontinuity));
        assert!(out
            .iter()
            .all(|o| o.detection_count == 1 && o.duration_ms > 0.0));
    }

    #[test]
    fn capacity_is_bounded_and_evictions_are_explicit() {
        let mut tracker = ObservationTracker::new(TrackerConfig {
            max_tracks: 2,
            ..config()
        });
        let mut out = Vec::new();
        tracker.observe(
            0.0,
            &[
                candidate(100000, -40.0),
                candidate(200000, -40.0),
                candidate(300000, -40.0),
            ],
            false,
            &mut out,
        );
        assert_eq!(tracker.tracks.len(), 2);
        assert_eq!(tracker.capacity_evictions, 1);
        assert_eq!(out[0].end_reason, Some(EndReason::Capacity));
    }

    #[test]
    fn periodic_updates_keep_ids_and_sustained_is_not_a_device_label() {
        let mut tracker = ObservationTracker::new(config());
        let mut out = Vec::new();
        for frame in 0..300 {
            tracker.observe(
                frame as f64 * 0.01,
                &[candidate(304000000, -40.0)],
                false,
                &mut out,
            );
        }
        tracker.finish(EndReason::CaptureEnd, &mut out);
        assert!(out.len() >= 3);
        assert!(out.iter().all(|o| o.observation_id == 1));
        let last = out.last().unwrap();
        assert_eq!(last.activity, Activity::Sustained);
        assert_eq!(last.detection_count, 300);
        assert!((last.detected_fraction - 1.0).abs() < 1e-6);
        assert_eq!(last.state, ObservationState::Ended);
        assert_eq!(out[0].state, ObservationState::Active);
    }

    #[test]
    fn low_occupancy_activity_is_not_sustained() {
        let mut tracker = ObservationTracker::new(config());
        let mut out = Vec::new();
        for frame in 0..300 {
            let c = [candidate(304000000, -40.0)];
            tracker.observe(
                frame as f64 * 0.01,
                if frame % 10 == 0 { &c } else { &[] },
                false,
                &mut out,
            );
        }
        tracker.finish(EndReason::CaptureEnd, &mut out);
        assert_eq!(out.last().unwrap().activity, Activity::Intermittent);
    }
}
