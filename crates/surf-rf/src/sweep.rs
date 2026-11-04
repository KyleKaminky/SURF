//! Bounded scan planning and per-dwell candidate selection. No IQ is serialized.
use crate::inspection::InspectionReport;
use crate::observation::{Activity, SignalObservation};
use serde::Serialize;

pub const MAX_CENTERS: usize = 256;
pub const MAX_CANDIDATES: usize = 8;
pub const MAX_TARGETS: usize = 32;
pub const DC_GUARD_HZ: u64 = 50_000;
pub const EDGE_GUARD_HZ: u64 = 200_000;

#[derive(Debug, Clone)]
pub struct SweepPlan {
    pub start_hz: u64,
    pub end_hz: u64,
    pub safe_radius_hz: u64,
    pub centers: Vec<u64>,
}

impl SweepPlan {
    pub fn new(start_hz: u64, end_hz: u64, sample_rate_hz: u32) -> Result<Self, &'static str> {
        if start_hz < 1_000_000 || end_hz > 6_000_000_000 || end_hz <= start_hz {
            return Err("sweep range must lie within 1 MHz..6 GHz");
        }
        let span = end_hz - start_hz;
        if span < 500_000 {
            return Err("sweep span must be at least 500 kHz; use inspection for a channel");
        }
        let radius = sample_rate_hz as u64 * 3 / 8;
        let safe_radius_hz = radius.saturating_sub(EDGE_GUARD_HZ);
        if safe_radius_hz <= DC_GUARD_HZ * 2 {
            return Err("sample rate is too low for a sweep");
        }
        let margin = (safe_radius_hz / 2).min(span / 4);
        let first = start_hz + margin;
        let last = end_hz - margin;
        let step = safe_radius_hz * 9 / 10;
        let intervals = (last - first).div_ceil(step);
        if intervals as usize + 1 > MAX_CENTERS {
            return Err("sweep needs too many tunings; narrow the range or raise sample rate");
        }
        let centers = (0..=intervals)
            .map(|index| first + (last - first) * index / intervals)
            .collect();
        Ok(Self {
            start_hz,
            end_hz,
            safe_radius_hz,
            centers,
        })
    }

    pub fn usable_bounds(&self, center_hz: u64) -> (u64, u64) {
        (
            self.start_hz.max(center_hz - self.safe_radius_hz),
            self.end_hz.min(center_hz + self.safe_radius_hz),
        )
    }

    pub fn covers(&self, center_hz: u64, frequency_hz: u64) -> bool {
        let distance = center_hz.abs_diff(frequency_hz);
        distance > DC_GUARD_HZ
            && distance < self.safe_radius_hz
            && (self.start_hz..=self.end_hz).contains(&frequency_hz)
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct SweepCandidate {
    pub observation_id: u64,
    pub frequency_hz: u64,
    pub first_seen: f64,
    pub last_seen: f64,
    pub detected_time_ms: f64,
    pub detection_count: u64,
    pub mean_bandwidth_hz: u64,
    pub peak_power_dbfs: f32,
    pub mean_noise_floor_dbfs: f64,
    pub activity: Activity,
    pub modulation_guess: &'static str,
}

impl From<&SignalObservation> for SweepCandidate {
    fn from(value: &SignalObservation) -> Self {
        Self {
            observation_id: value.observation_id,
            frequency_hz: value.frequency_hz,
            first_seen: value.first_seen,
            last_seen: value.last_seen,
            detected_time_ms: value.detected_time_ms,
            detection_count: value.detection_count,
            mean_bandwidth_hz: value.mean_bandwidth_hz,
            peak_power_dbfs: value.peak_power_dbfs,
            mean_noise_floor_dbfs: value.mean_noise_floor_dbfs,
            activity: value.activity,
            modulation_guess: "UNKNOWN",
        }
    }
}

#[derive(Default)]
pub struct CandidateSet {
    entries: Vec<SweepCandidate>,
}

impl CandidateSet {
    pub fn entries(&self) -> &[SweepCandidate] {
        &self.entries
    }

    pub fn consider(&mut self, record: &SignalObservation, plan: &SweepPlan, center_hz: u64) {
        if !plan.covers(center_hz, record.frequency_hz) {
            return;
        }
        let candidate = SweepCandidate::from(record);
        if let Some(existing) = self
            .entries
            .iter_mut()
            .find(|entry| entry.observation_id == candidate.observation_id)
        {
            *existing = candidate;
            return;
        }
        if self.entries.len() < MAX_CANDIDATES {
            self.entries.push(candidate);
        } else if let Some((index, weakest)) = self
            .entries
            .iter()
            .enumerate()
            .min_by(|a, b| a.1.peak_power_dbfs.total_cmp(&b.1.peak_power_dbfs))
        {
            if candidate.peak_power_dbfs > weakest.peak_power_dbfs {
                self.entries[index] = candidate;
            }
        }
    }

    pub fn finish(mut self) -> Vec<SweepCandidate> {
        self.entries
            .sort_by(|a, b| b.peak_power_dbfs.total_cmp(&a.peak_power_dbfs));
        self.entries
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct TargetUpdate {
    pub target_id: u64,
    pub frequency_hz: u64,
    pub first_seen: f64,
    pub last_seen: f64,
    pub seen_in_dwells: u64,
    pub signal_on_ms: f64,
    pub complete: bool,
    pub peak_power_dbfs: f32,
    pub modulation_guess: &'static str,
    pub decision_reason: &'static str,
    pub inspection_window_ms: f64,
}

pub struct TargetRegistry {
    targets: Vec<TargetUpdate>,
    wide_attempted_hz: Vec<u64>,
    required_ms: f64,
    pub capacity_rejections: u64,
}

impl TargetRegistry {
    pub fn new(target_seconds: f64) -> Self {
        assert!(target_seconds.is_finite() && target_seconds > 0.0);
        Self {
            targets: Vec::with_capacity(MAX_TARGETS),
            wide_attempted_hz: Vec::with_capacity(MAX_TARGETS),
            required_ms: target_seconds * 1000.0,
            capacity_rejections: 0,
        }
    }

    fn matching_index(&self, frequency_hz: u64) -> Option<usize> {
        self.targets
            .iter()
            .enumerate()
            .filter(|(_, target)| target.frequency_hz.abs_diff(frequency_hz) <= 25_000)
            .min_by_key(|(_, target)| target.frequency_hz.abs_diff(frequency_hz))
            .map(|(index, _)| index)
    }

    fn credible(candidate: &SweepCandidate) -> bool {
        candidate.detected_time_ms >= 25.0
            && candidate.peak_power_dbfs as f64 - candidate.mean_noise_floor_dbfs >= 20.0
            && candidate.mean_bandwidth_hz <= 100_000
    }

    pub fn wants_hold(&self, candidate: &SweepCandidate) -> bool {
        if !Self::credible(candidate) {
            return false;
        }
        self.matching_index(candidate.frequency_hz)
            .map_or(self.targets.len() < MAX_TARGETS, |index| {
                !self.targets[index].complete
            })
    }

    pub fn wants_wide(&self, candidate: &SweepCandidate) -> bool {
        self.wants_hold(candidate)
            && !self
                .wide_attempted_hz
                .iter()
                .any(|frequency| frequency.abs_diff(candidate.frequency_hz) <= 25_000)
    }

    pub fn note_wide_attempt(&mut self, frequency_hz: u64) {
        if !self
            .wide_attempted_hz
            .iter()
            .any(|frequency| frequency.abs_diff(frequency_hz) <= 25_000)
        {
            self.wide_attempted_hz.push(frequency_hz);
        }
    }

    pub fn observe_dwell(
        &mut self,
        candidates: &[SweepCandidate],
        inspection: Option<(u64, &InspectionReport)>,
    ) -> Vec<TargetUpdate> {
        let mut updated = Vec::new();
        for candidate in candidates {
            if !Self::credible(candidate) {
                continue;
            }
            let index = if let Some(index) = self.matching_index(candidate.frequency_hz) {
                index
            } else if self.targets.len() < MAX_TARGETS {
                let id = self.targets.len() as u64 + 1;
                self.targets.push(TargetUpdate {
                    target_id: id,
                    frequency_hz: candidate.frequency_hz,
                    first_seen: candidate.first_seen,
                    last_seen: candidate.last_seen,
                    seen_in_dwells: 0,
                    signal_on_ms: 0.0,
                    complete: false,
                    peak_power_dbfs: candidate.peak_power_dbfs,
                    modulation_guess: "UNKNOWN",
                    decision_reason: "not_inspected",
                    inspection_window_ms: 0.0,
                });
                self.targets.len() - 1
            } else {
                self.capacity_rejections += 1;
                continue;
            };
            if updated.contains(&index) {
                continue;
            }
            updated.push(index);
            let target = &mut self.targets[index];
            target.first_seen = target.first_seen.min(candidate.first_seen);
            target.last_seen = target.last_seen.max(candidate.last_seen);
            target.seen_in_dwells += 1;
            target.signal_on_ms += candidate.detected_time_ms;
            target.complete = target.signal_on_ms >= self.required_ms;
            target.peak_power_dbfs = target.peak_power_dbfs.max(candidate.peak_power_dbfs);
            if let Some((frequency, report)) = inspection {
                if frequency.abs_diff(candidate.frequency_hz) <= 25_000 {
                    target.inspection_window_ms = report.window_duration_ms;
                    if report.modulation_guess != "UNKNOWN" || target.modulation_guess == "UNKNOWN"
                    {
                        target.modulation_guess = report.modulation_guess;
                        target.decision_reason = report.decision_reason;
                    }
                }
            }
        }
        updated
            .into_iter()
            .map(|index| self.targets[index].clone())
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{event::ModulationGuess, observation::ObservationState};

    fn observation(id: u64, frequency_hz: u64, peak_power_dbfs: f32) -> SignalObservation {
        SignalObservation {
            schema_version: "surf.signal_observation.v1",
            observation_id: id,
            state: ObservationState::Ended,
            end_reason: Some(crate::observation::EndReason::CaptureEnd),
            first_seen: 100.0,
            last_seen: 100.001,
            duration_ms: 1.0,
            detected_time_ms: 1.0,
            detection_count: 4,
            frequency_hz,
            frequency_min_hz: frequency_hz,
            frequency_max_hz: frequency_hz,
            mean_bandwidth_hz: 10_000,
            peak_power_dbfs,
            mean_peak_power_dbfs: peak_power_dbfs as f64,
            mean_noise_floor_dbfs: -90.0,
            detected_fraction: 1.0,
            activity: Activity::Brief,
            modulation_guess: ModulationGuess::Unknown,
        }
    }

    #[test]
    fn adaptive_targets_accumulate_signal_time_without_double_counting_one_dwell() {
        let mut registry = TargetRegistry::new(0.1);
        let mut candidate = SweepCandidate::from(&observation(1, 303_980_000, -30.0));
        candidate.detected_time_ms = 60.0;
        candidate.mean_bandwidth_hz = 12_000;
        candidate.mean_noise_floor_dbfs = -80.0;
        assert!(registry.wants_hold(&candidate));
        let mut duplicate = candidate.clone();
        duplicate.observation_id = 2;
        let first = registry.observe_dwell(&[candidate.clone(), duplicate], None);
        assert_eq!(first.len(), 1);
        assert_eq!(first[0].signal_on_ms, 60.0);
        assert!(!first[0].complete);
        let second = registry.observe_dwell(&[candidate.clone()], None);
        assert_eq!(second[0].signal_on_ms, 120.0);
        assert_eq!(second[0].seen_in_dwells, 2);
        assert!(second[0].complete);
        assert!(!registry.wants_hold(&candidate));
    }

    #[test]
    fn wide_followup_is_attempted_once_per_nearby_target() {
        let mut registry = TargetRegistry::new(5.0);
        let mut candidate = SweepCandidate::from(&observation(1, 445_515_000, -40.0));
        candidate.detected_time_ms = 60.0;
        candidate.mean_noise_floor_dbfs = -80.0;
        assert!(registry.wants_wide(&candidate));
        registry.note_wide_attempt(candidate.frequency_hz);
        assert!(!registry.wants_wide(&candidate));
        candidate.frequency_hz += 20_000;
        assert!(!registry.wants_wide(&candidate));
        candidate.frequency_hz += 30_000;
        assert!(registry.wants_wide(&candidate));
    }

    #[test]
    fn adaptive_admission_requires_duration_and_contrast() {
        let registry = TargetRegistry::new(5.0);
        let mut candidate = SweepCandidate::from(&observation(1, 328_000_000, -58.0));
        candidate.mean_noise_floor_dbfs = -78.0;
        candidate.detected_time_ms = 25.0;
        assert!(registry.wants_hold(&candidate));
        candidate.detected_time_ms = 24.9;
        assert!(!registry.wants_hold(&candidate));
        candidate.detected_time_ms = 25.0;
        candidate.peak_power_dbfs = -59.0;
        assert!(!registry.wants_hold(&candidate));
    }

    #[test]
    fn overlapping_plan_covers_dc_holes_and_range_edges() {
        for (start, end, rate) in [
            (300_000_000, 450_000_000, 8_000_000),
            (902_000_000, 928_000_000, 8_000_000),
            (303_000_000, 305_000_000, 2_000_000),
            (303_000_000, 303_500_000, 8_000_000),
        ] {
            let plan = SweepPlan::new(start, end, rate).unwrap();
            assert!(plan.centers.len() <= MAX_CENTERS);
            for frequency in (start..=end).step_by(25_000) {
                assert!(
                    plan.centers
                        .iter()
                        .any(|&center| plan.covers(center, frequency)),
                    "uncovered frequency {frequency}"
                );
            }
        }
    }

    #[test]
    fn rejects_unsafe_or_unbounded_plans() {
        for (start, end, rate) in [
            (0, 450_000_000, 8_000_000),
            (300_000_000, 300_100_000, 8_000_000),
            (300_000_000, 450_000_000, 2_000_000),
            (300_000_000, 6_000_000_001, 8_000_000),
        ] {
            assert!(SweepPlan::new(start, end, rate).is_err());
        }
    }

    #[test]
    fn candidate_set_keeps_only_strongest_in_usable_band() {
        let plan = SweepPlan::new(430_000_000, 438_000_000, 8_000_000).unwrap();
        let center = plan.centers[0];
        let mut selected = CandidateSet::default();
        selected.consider(&observation(1, center, -1.0), &plan, center);
        selected.consider(
            &observation(2, center + plan.safe_radius_hz, -2.0),
            &plan,
            center,
        );
        for id in 3..23 {
            selected.consider(
                &observation(id, center + 100_000 + id * 1000, -(id as f32)),
                &plan,
                center,
            );
        }
        selected.consider(&observation(3, center + 103_000, -3.0), &plan, center);
        let candidates = selected.finish();
        assert_eq!(candidates.len(), MAX_CANDIDATES);
        assert_eq!(candidates[0].observation_id, 3);
        assert_eq!(candidates[7].observation_id, 10);
        assert!(candidates
            .iter()
            .all(|candidate| candidate.observation_id > 2));
    }
}
