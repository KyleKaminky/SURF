import json
from pathlib import Path

import jsonschema
from surf_analysis.families import derive_signal_families


def target(target_id: int, frequency_hz: int, peak: float = -50.0) -> dict:
    return {
        "target_id": target_id,
        "frequency_hz": frequency_hz,
        "first_seen": 100.0,
        "last_seen": 101.0,
        "peak_power_dbfs": peak,
        "signal_on_ms": 500.0,
    }


def candidate(frequency_hz: int, start: float, end: float, detected_ms: float = 50.0) -> dict:
    return {
        "frequency_hz": frequency_hz,
        "first_seen": start,
        "last_seen": end,
        "detected_time_ms": detected_ms,
    }


def dwell(
    *candidates: dict, wide: dict | None = None, coverage: tuple[int, int] = (0, 6_000_000_000)
) -> dict:
    record = {
        "candidates": list(candidates),
        "confirmed_tracks": len(candidates),
        "usable_start_hz": coverage[0],
        "usable_end_hz": coverage[1],
        "center_freq_hz": 0,
        "dc_exclusion_hz": 50_000,
    }
    if wide is not None:
        record["wide_followup"] = wide
    return record


def test_repeated_aligned_tracks_form_one_candidate_family() -> None:
    targets = [
        target(1, 445_515_625, -44.8),
        target(2, 445_476_032, -55.8),
        target(3, 445_553_339, -56.1),
        target(4, 445_650_000, -60),
    ]
    positive_dwells = [
        dwell(
            candidate(445_515_625, time, time + 1.9),
            candidate(445_476_040, time + 0.002, time + 1.898),
            candidate(445_553_300, time + 0.003, time + 1.901),
            candidate(445_650_000, time + 0.4, time + 1.5),
        )
        for time in (100.0, 110.0, 120.0)
    ]
    dwells = [*positive_dwells[:2], dwell(), dwell(), positive_dwells[2]]
    families = derive_signal_families(targets, dwells)
    assert len(families) == 2
    grouped = families[0]
    assert grouped["association"] == "correlated_spectral_activity"
    assert grouped["representative_frequency_hz"] == 445_515_625
    assert grouped["member_target_ids"] == [2, 1, 3]
    assert grouped["member_frequency_span_hz"] == 77_307
    assert grouped["last_seen"] == 121.901
    assert [link["aligned_dwell_count"] for link in grouped["evidence_links"]] == [3, 3]
    assert [link["intervening_no_candidate_dwells"] for link in grouped["evidence_links"]] == [2, 2]
    assert families[1]["member_target_ids"] == [4]
    schema = json.loads(
        (Path(__file__).resolve().parents[3] / "schemas/signal_family.v1.schema.json").read_text()
    )
    for family in families:
        jsonschema.Draft202012Validator(schema).validate(family)


def test_proximity_or_one_aligned_dwell_is_not_enough() -> None:
    targets = [target(1, 433_920_000), target(2, 433_950_000)]
    dwells = [
        dwell(candidate(433_920_000, 100, 101), candidate(433_950_000, 100.002, 101.001)),
        dwell(candidate(433_920_000, 110, 111), candidate(433_950_000, 110.3, 111.3)),
    ]
    families = derive_signal_families(targets, dwells)
    assert len(families) == 2
    assert all(family["association"] == "single_target" for family in families)


def test_persistent_coincident_carriers_stay_separate_without_shared_off_visits() -> None:
    targets = [target(1, 433_920_000), target(2, 433_950_000)]
    records = [
        dwell(candidate(433_920_000, time, time + 1), candidate(433_950_000, time, time + 1))
        for time in (100, 110, 120, 130)
    ]
    assert len(derive_signal_families(targets, records)) == 2


def test_no_candidate_visits_outside_shared_coverage_do_not_support_grouping() -> None:
    targets = [target(1, 445_515_000), target(2, 445_554_000)]
    records = [
        dwell(candidate(445_515_000, 100, 101), candidate(445_554_000, 100, 101)),
        dwell(coverage=(300_000_000, 310_000_000)),
        dwell(coverage=(300_000_000, 310_000_000)),
        dwell(candidate(445_515_000, 120, 121), candidate(445_554_000, 120, 121)),
    ]
    assert len(derive_signal_families(targets, records)) == 2


def test_valid_same_frame_wide_pair_can_support_one_link() -> None:
    targets = [target(1, 445_515_000), target(2, 445_554_000)]
    wide = {
        "valid": True,
        "pairs": [
            {
                "first_frequency_hz": 445_515_625,
                "second_frequency_hz": 445_553_906,
                "coincident_frames": 12,
                "overlap_of_less_frequent": 0.48,
            }
        ],
    }
    records = [
        dwell(
            candidate(445_515_000, 100, 101),
            candidate(445_554_000, 100.3, 101.3),
            wide=wide,
        )
    ]
    families = derive_signal_families(targets, records)
    assert len(families) == 1
    assert families[0]["evidence_links"][0]["wide_coincident_frames"] == 12
    wide["valid"] = False
    assert len(derive_signal_families(targets, records)) == 2


def test_family_span_does_not_chain_beyond_200_khz() -> None:
    targets = [target(1, 100_000_000, -40), target(2, 100_150_000), target(3, 100_250_000)]
    positive_dwells = [
        dwell(
            candidate(100_000_000, time, time + 1),
            candidate(100_150_000, time, time + 1),
            candidate(100_250_000, time, time + 1),
        )
        for time in (100, 110)
    ]
    records = [positive_dwells[0], dwell(), dwell(), positive_dwells[1]]
    families = derive_signal_families(targets, records)
    assert [family["member_target_ids"] for family in families] == [[1, 2], [3]]
    assert families[0]["member_frequency_span_hz"] == 150_000


def test_no_admitted_targets_means_no_families() -> None:
    assert derive_signal_families([], [dwell(candidate(445_515_000, 100, 101))]) == []
