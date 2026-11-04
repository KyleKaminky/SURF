//! Bounded, per-track decisions from spaced channel windows.
use crate::{inspection::WindowEvidence, sweep::SweepCandidate};
use serde::Serialize;

const CHANNEL_MATCH_HZ: u64 = 10_000;
const MIN_CLASSIFIED_DETECTED_MS: f64 = 100.0;

#[derive(Debug, Clone, Serialize)]
pub struct EpisodeModulation {
    pub schema_version: &'static str,
    pub observation_id: u64,
    pub frequency_hz: u64,
    pub analysis_window_ms: f64,
    pub window_count: usize,
    pub known_window_count: usize,
    pub supporting_window_count: usize,
    pub unknown_window_count: usize,
    pub channel_rms_dbfs_max: f64,
    pub mean_amplitude_contrast: f64,
    pub mean_frequency_separation_hz: f64,
    pub mean_on_frequency_std_hz: f64,
    pub modulation_guess: &'static str,
    pub decision_reason: &'static str,
}

fn overlaps(candidate: &SweepCandidate, window: &WindowEvidence, dwell_started_at: f64) -> bool {
    let start = dwell_started_at + window.start_seconds;
    let end = start + window.duration_ms / 1000.0;
    let overlap = (candidate.last_seen.min(end) - candidate.first_seen.max(start)).max(0.0);
    let shorter = (candidate.last_seen - candidate.first_seen).min(end - start);
    shorter > 0.0 && overlap >= 0.5 * shorter
}

pub fn summarize_episode_modulation(
    candidates: &[SweepCandidate],
    held_frequency_hz: u64,
    dwell_started_at: f64,
    windows: &[WindowEvidence],
    windows_truncated: bool,
) -> Vec<EpisodeModulation> {
    let mut result = Vec::new();
    for candidate in candidates {
        if candidate.frequency_hz.abs_diff(held_frequency_hz) > CHANNEL_MATCH_HZ {
            continue;
        }
        let matching: Vec<_> = windows
            .iter()
            .filter(|window| overlaps(candidate, window, dwell_started_at))
            .collect();
        if matching.is_empty() {
            continue;
        }
        let mut counts = [0_usize; 4];
        let mut unknown = 0;
        for window in &matching {
            match window.modulation_guess {
                "OOK_LIKE" => counts[0] += 1,
                "FSK_LIKE" => counts[1] += 1,
                "AM_LIKE" => counts[2] += 1,
                "FM_LIKE" => counts[3] += 1,
                _ => unknown += 1,
            }
        }
        let labels = ["OOK_LIKE", "FSK_LIKE", "AM_LIKE", "FM_LIKE"];
        let known_kinds = counts.iter().filter(|&&count| count > 0).count();
        let (guess, reason, support) = if windows_truncated {
            ("UNKNOWN", "window_budget_exhausted", 0)
        } else if known_kinds > 1 {
            ("UNKNOWN", "conflicting_windows", 0)
        } else if let Some(index) = counts.iter().position(|&count| count > 0) {
            let required = if candidate.detected_time_ms < 400.0 {
                1
            } else {
                2
            };
            if candidate.detected_time_ms >= MIN_CLASSIFIED_DETECTED_MS
                && counts[index] >= required
                && counts[index] * 2 >= matching.len()
            {
                let reason = matching
                    .iter()
                    .filter(|window| window.modulation_guess == labels[index])
                    .max_by(|left, right| left.channel_rms_dbfs.total_cmp(&right.channel_rms_dbfs))
                    .map_or("insufficient_episode_evidence", |window| {
                        window.decision_reason
                    });
                (labels[index], reason, counts[index])
            } else {
                ("UNKNOWN", "insufficient_episode_evidence", 0)
            }
        } else {
            let reason = matching
                .iter()
                .max_by(|left, right| left.channel_rms_dbfs.total_cmp(&right.channel_rms_dbfs))
                .map_or("insufficient_episode_evidence", |window| {
                    window.decision_reason
                });
            ("UNKNOWN", reason, 0)
        };
        let count = matching.len() as f64;
        result.push(EpisodeModulation {
            schema_version: "surf.episode_modulation.v1",
            observation_id: candidate.observation_id,
            frequency_hz: candidate.frequency_hz,
            analysis_window_ms: matching[0].duration_ms,
            window_count: matching.len(),
            known_window_count: matching.len() - unknown,
            supporting_window_count: support,
            unknown_window_count: unknown,
            channel_rms_dbfs_max: matching
                .iter()
                .map(|window| window.channel_rms_dbfs)
                .fold(f64::NEG_INFINITY, f64::max),
            mean_amplitude_contrast: matching
                .iter()
                .map(|window| window.amplitude_contrast)
                .sum::<f64>()
                / count,
            mean_frequency_separation_hz: matching
                .iter()
                .map(|window| window.frequency_separation_hz)
                .sum::<f64>()
                / count,
            mean_on_frequency_std_hz: matching
                .iter()
                .map(|window| window.on_frequency_std_hz)
                .sum::<f64>()
                / count,
            modulation_guess: guess,
            decision_reason: reason,
        });
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::observation::Activity;

    fn candidate(detected_time_ms: f64) -> SweepCandidate {
        SweepCandidate {
            observation_id: 7,
            frequency_hz: 304_000_000,
            first_seen: 1_000.1,
            last_seen: 1_000.9,
            detected_time_ms,
            detection_count: 1,
            mean_bandwidth_hz: 10_000,
            peak_power_dbfs: -35.0,
            mean_noise_floor_dbfs: -80.0,
            activity: Activity::Intermittent,
            modulation_guess: "UNKNOWN",
        }
    }

    fn window(start_seconds: f64, guess: &'static str) -> WindowEvidence {
        WindowEvidence {
            start_seconds,
            duration_ms: 262.144,
            channel_rms_dbfs: -30.0,
            amplitude_contrast: 4.0,
            frequency_separation_hz: 6_000.0,
            on_frequency_std_hz: 40.0,
            modulation_guess: guess,
            decision_reason: match guess {
                "OOK_LIKE" => "on_off_with_stable_carrier",
                "FSK_LIKE" => "two_frequency_levels",
                _ => "insufficient_structure",
            },
        }
    }

    #[test]
    fn requires_time_and_frequency_match() {
        let result = summarize_episode_modulation(
            &[candidate(600.0)],
            304_000_000,
            1_000.0,
            &[window(0.15, "FSK_LIKE"), window(0.5, "FSK_LIKE")],
            false,
        );
        assert_eq!(result.len(), 1);
        assert_eq!(result[0].modulation_guess, "FSK_LIKE");
        assert_eq!(result[0].supporting_window_count, 2);
        assert!(summarize_episode_modulation(
            &[candidate(600.0)],
            304_020_000,
            1_000.0,
            &[window(0.15, "FSK_LIKE")],
            false
        )
        .is_empty());
        assert!(summarize_episode_modulation(
            &[candidate(600.0)],
            304_000_000,
            999.0,
            &[window(0.15, "FSK_LIKE")],
            false
        )
        .is_empty());
    }

    #[test]
    fn abstains_on_conflict_low_duration_or_budget_exhaustion() {
        let windows = [window(0.15, "OOK_LIKE"), window(0.5, "FSK_LIKE")];
        let conflicting = summarize_episode_modulation(
            &[candidate(500.0)],
            304_000_000,
            1_000.0,
            &windows,
            false,
        );
        assert_eq!(conflicting[0].modulation_guess, "UNKNOWN");
        assert_eq!(conflicting[0].decision_reason, "conflicting_windows");
        let short = summarize_episode_modulation(
            &[candidate(50.0)],
            304_000_000,
            1_000.0,
            &[windows[0].clone()],
            false,
        );
        assert_eq!(short[0].modulation_guess, "UNKNOWN");
        let truncated = summarize_episode_modulation(
            &[candidate(500.0)],
            304_000_000,
            1_000.0,
            &[window(0.15, "FSK_LIKE"), window(0.5, "FSK_LIKE")],
            true,
        );
        assert_eq!(truncated[0].decision_reason, "window_budget_exhausted");
    }

    #[test]
    fn brief_scan_or_hold_tail_burst_keeps_explicit_abstention_evidence() {
        for (first, last, window_start) in [(1_000.05, 1_000.15, 0.04), (1_002.45, 1_002.48, 2.30)]
        {
            let mut brief = candidate(42.0);
            brief.first_seen = first;
            brief.last_seen = last;
            let result = summarize_episode_modulation(
                &[brief],
                304_000_000,
                1_000.0,
                &[window(window_start, "OOK_LIKE")],
                false,
            );
            assert_eq!(result.len(), 1);
            assert_eq!(result[0].window_count, 1);
            assert_eq!(result[0].modulation_guess, "UNKNOWN");
            assert_eq!(result[0].decision_reason, "insufficient_episode_evidence");
        }
    }
}
