from surf_analysis.episodes import sweep_episodes, wide_episodes


def test_wide_episode_windows_separate_activity_and_do_not_claim_emitters() -> None:
    bins = [100] * 64
    bins[15:18] = [4_000, 8_000, 4_000]
    bins[50:53] = [3_000, 8_000, 3_000]
    side = [0] * 64
    side[15:18] = [500, 1_000, 500]
    report = {
        "schema_version": "surf.wide_inspection.v2",
        "started_at": 1_000.0,
        "ended_at": 1_300.0,
        "activity_bins": bins,
        "components": [
            {"frequency_hz": 445_515_000, "activity_bins": bins, "peak_power_dbfs": -40.0},
            {"frequency_hz": 445_554_000, "activity_bins": side, "peak_power_dbfs": -52.0},
        ],
    }
    episodes = wide_episodes(report)
    assert len(episodes) == 2
    assert episodes[0]["evidence"]["activity_bin_start"] == 15
    assert episodes[0]["evidence"]["activity_bin_end"] == 18
    assert episodes[0]["component_frequencies_hz"] == [445_515_000, 445_554_000]
    assert episodes[1]["component_frequencies_hz"] == [445_515_000]
    assert episodes[0]["time_resolution_ms"] == 4_687.5
    assert episodes[0]["power_basis"] == "component_run_peak"
    assert episodes[0]["modulation_guess"] == "UNKNOWN"


def test_wide_legacy_and_empty_reports_do_not_invent_episodes() -> None:
    assert wide_episodes({"schema_version": "surf.wide_inspection.v1"}) == []
    assert (
        wide_episodes(
            {
                "schema_version": "surf.wide_inspection.v2",
                "started_at": 1_000.0,
                "ended_at": 1_300.0,
                "activity_bins": [0] * 64,
                "components": [],
            }
        )
        == []
    )


def test_wide_v3_episode_peaks_and_pairs_are_window_specific() -> None:
    bins = [0] * 64
    bins[15:18] = [400, 800, 400]
    bins[50:53] = [350, 700, 350]
    side = [0] * 64
    side[15:18] = [100, 200, 100]
    report = {
        "schema_version": "surf.wide_inspection.v3",
        "started_at": 1000.0,
        "ended_at": 1300.0,
        "activity_bins": bins,
        "components": [
            {"frequency_hz": 445_515_000, "activity_bins": bins},
            {"frequency_hz": 445_554_000, "activity_bins": side},
        ],
        "pairs": [{"first_frequency_hz": 445_515_000, "second_frequency_hz": 445_554_000}],
        "episode_windows": [
            {
                "activity_bin_start": 15,
                "activity_bin_end": 18,
                "first_seen": 1071.0,
                "last_seen": 1084.0,
                "detected_time_ms": 819.2,
                "peak_power_dbfs": -40.0,
                "component_frame_hits": [1600, 400],
                "pair_coincident_frames": [300],
            },
            {
                "activity_bin_start": 50,
                "activity_bin_end": 53,
                "first_seen": 1235.0,
                "last_seen": 1249.0,
                "detected_time_ms": 716.8,
                "peak_power_dbfs": -30.0,
                "component_frame_hits": [1400, 0],
                "pair_coincident_frames": [0],
            },
        ],
    }
    episodes = wide_episodes(report)
    assert len(episodes) == 2
    assert [episode["peak_power_dbfs"] for episode in episodes] == [-40.0, -30.0]
    assert episodes[0]["component_pairs"][0]["coincident_frames"] == 300
    assert episodes[0]["component_pairs"][0]["overlap_of_less_frequent"] == 0.75
    assert episodes[1]["component_pairs"] == []
    assert episodes[0]["first_seen"] == 1071.0
    assert episodes[0]["time_resolution_ms"] == 0.512
    assert episodes[0]["segmentation_resolution_ms"] == 4687.5
    assert episodes[0]["power_basis"] == "wide_span_episode_peak"


def test_sweep_episode_keeps_target_link_but_abstains_on_modulation() -> None:
    dwell = {
        "sequence": 2,
        "coverage_valid": True,
        "candidates": [
            {
                "observation_id": 7,
                "frequency_hz": 303_980_000,
                "mean_bandwidth_hz": 10_000,
                "first_seen": 1_000.1,
                "last_seen": 1_000.3,
                "detected_time_ms": 180.0,
                "peak_power_dbfs": -33.0,
            }
        ],
        "adaptive": {
            "target_updates": [
                {"target_id": 3, "frequency_hz": 303_980_100, "modulation_guess": "OOK_LIKE"}
            ]
        },
    }
    episodes = sweep_episodes(dwell, 0.256)
    assert len(episodes) == 1
    assert episodes[0]["episode_id"] == "dwell:2:track:7"
    assert episodes[0]["related_target_id"] == 3
    assert episodes[0]["modulation_guess"] == "UNKNOWN"
    assert episodes[0]["classification_basis"] == "not_episode_specific"
    dwell["coverage_valid"] = False
    assert sweep_episodes(dwell, 0.256) == []


def test_later_sweep_episode_uses_run_target_only_when_local_update_is_absent() -> None:
    dwell = {
        "sequence": 106,
        "coverage_valid": True,
        "adaptive": {"target_updates": []},
        "candidates": [
            {
                "observation_id": 9,
                "frequency_hz": 445_515_625,
                "mean_bandwidth_hz": 8_000,
                "first_seen": 1_000.1,
                "last_seen": 1_000.3,
                "detected_time_ms": 180.0,
                "peak_power_dbfs": -44.0,
            }
        ],
    }
    target = {"target_id": 1, "frequency_hz": 445_515_000, "modulation_guess": "FM_LIKE"}
    assert sweep_episodes(dwell, 0.256)[0]["related_target_id"] is None
    episode = sweep_episodes(dwell, 0.256, [target])[0]
    assert episode["related_target_id"] == 1
    assert episode["modulation_guess"] == "UNKNOWN"
    assert episode["classification_basis"] == "not_episode_specific"
    dwell["adaptive"]["target_updates"] = [
        {"target_id": 2, "frequency_hz": 445_515_625, "modulation_guess": "OOK_LIKE"}
    ]
    assert sweep_episodes(dwell, 0.256, [target])[0]["related_target_id"] == 2


def test_sweep_episode_uses_only_matching_hold_window_evidence() -> None:
    dwell = {
        "sequence": 3,
        "coverage_valid": True,
        "adaptive": {"target_updates": []},
        "candidates": [
            {
                "observation_id": 9,
                "frequency_hz": 304_000_000,
                "mean_bandwidth_hz": 10_000,
                "first_seen": 1_000.1,
                "last_seen": 1_000.3,
                "detected_time_ms": 180.0,
                "peak_power_dbfs": -33.0,
            },
            {
                "observation_id": 10,
                "frequency_hz": 304_020_000,
                "mean_bandwidth_hz": 10_000,
                "first_seen": 1_000.1,
                "last_seen": 1_000.3,
                "detected_time_ms": 180.0,
                "peak_power_dbfs": -50.0,
            },
        ],
        "episode_modulations": [
            {
                "schema_version": "surf.episode_modulation.v1",
                "observation_id": 9,
                "frequency_hz": 304_000_000,
                "analysis_window_ms": 262.144,
                "window_count": 1,
                "known_window_count": 1,
                "supporting_window_count": 1,
                "unknown_window_count": 0,
                "channel_rms_dbfs_max": -30.0,
                "mean_amplitude_contrast": 4.0,
                "mean_frequency_separation_hz": 0.0,
                "mean_on_frequency_std_hz": 50.0,
                "modulation_guess": "OOK_LIKE",
                "decision_reason": "on_off_with_stable_carrier",
            }
        ],
    }
    episodes = sweep_episodes(dwell, 0.256)
    assert episodes[0]["modulation_guess"] == "OOK_LIKE"
    assert episodes[0]["classification_basis"] == "episode_windows"
    assert episodes[0]["evidence"]["episode_modulation"]["supporting_window_count"] == 1
    assert episodes[1]["modulation_guess"] == "UNKNOWN"
    assert episodes[1]["classification_basis"] == "not_episode_specific"
