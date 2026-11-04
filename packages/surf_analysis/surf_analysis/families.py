"""Conservative, metadata-only associations among adaptive sweep targets."""

from __future__ import annotations

from itertools import combinations
from typing import Any

MAX_FAMILY_SPAN_HZ = 200_000
TARGET_MATCH_HZ = 12_500
MIN_TRACK_DETECTED_MS = 10.0
TIMING_SLACK_SECONDS = 0.025
MIN_SPAN_OVERLAP = 0.8
MIN_ALIGNED_DWELLS = 2
MIN_INTERVENING_NO_CANDIDATE_DWELLS = 2
MIN_WIDE_PAIR_FRAMES = 5
MIN_WIDE_OVERLAP = 0.25


def _pair(first: int, second: int) -> tuple[int, int]:
    return (min(first, second), max(first, second))


def _matching_target(frequency_hz: int, targets: dict[int, dict[str, Any]]) -> int | None:
    eligible = (
        (abs(frequency_hz - target["frequency_hz"]), target_id)
        for target_id, target in targets.items()
        if abs(frequency_hz - target["frequency_hz"]) <= TARGET_MATCH_HZ
    )
    return min(eligible, default=(TARGET_MATCH_HZ + 1, 0))[1] or None


def _aligned(first: dict[str, Any], second: dict[str, Any]) -> bool:
    if min(first["detected_time_ms"], second["detected_time_ms"]) < MIN_TRACK_DETECTED_MS:
        return False
    if (
        abs(first["first_seen"] - second["first_seen"]) > TIMING_SLACK_SECONDS
        or abs(first["last_seen"] - second["last_seen"]) > TIMING_SLACK_SECONDS
    ):
        return False
    shorter = min(
        first["last_seen"] - first["first_seen"],
        second["last_seen"] - second["first_seen"],
    )
    overlap = min(first["last_seen"], second["last_seen"]) - max(
        first["first_seen"], second["first_seen"]
    )
    return bool(shorter > 0 and overlap >= MIN_SPAN_OVERLAP * shorter)


def derive_signal_families(
    targets: list[dict[str, Any]], healthy_dwells: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Group target anchors only with repeated timing or measured frame overlap.

    A family is a spectral association hypothesis, never an emitter or device ID.
    Candidate first/last bounds are coarse track timing, not same-frame evidence.
    """
    by_id = {target["target_id"]: target for target in targets}
    if not by_id:
        return []
    bounds = {
        target_id: [target["first_seen"], target["last_seen"]]
        for target_id, target in by_id.items()
    }
    evidence: dict[tuple[int, int], dict[str, int]] = {}
    aligned_positions: dict[tuple[int, int], list[int]] = {}
    no_candidate_positions: dict[tuple[int, int], list[int]] = {}
    nearby_pairs = [
        (first, second)
        for first, second in combinations(sorted(by_id), 2)
        if abs(by_id[first]["frequency_hz"] - by_id[second]["frequency_hz"]) <= MAX_FAMILY_SPAN_HZ
    ]

    def link(first: int, second: int) -> dict[str, int]:
        return evidence.setdefault(
            _pair(first, second),
            {
                "aligned_dwell_count": 0,
                "intervening_no_candidate_dwells": 0,
                "wide_followup_count": 0,
                "wide_coincident_frames": 0,
            },
        )

    for position, dwell in enumerate(healthy_dwells):
        selected: dict[int, dict[str, Any]] = {}
        for candidate in dwell["candidates"]:
            target_id = _matching_target(candidate["frequency_hz"], by_id)
            if target_id is None:
                continue
            current = selected.get(target_id)
            if current is None or candidate["detected_time_ms"] > current["detected_time_ms"]:
                selected[target_id] = candidate
        for target_id, candidate in selected.items():
            bounds[target_id][0] = min(bounds[target_id][0], candidate["first_seen"])
            bounds[target_id][1] = max(bounds[target_id][1], candidate["last_seen"])
        for first_id, second_id in combinations(sorted(selected), 2):
            if abs(
                by_id[first_id]["frequency_hz"] - by_id[second_id]["frequency_hz"]
            ) <= MAX_FAMILY_SPAN_HZ and _aligned(selected[first_id], selected[second_id]):
                link(first_id, second_id)["aligned_dwell_count"] += 1
                aligned_positions.setdefault(_pair(first_id, second_id), []).append(position)

        if dwell["confirmed_tracks"] < 8:
            for first_id, second_id in nearby_pairs:
                frequencies = (by_id[first_id]["frequency_hz"], by_id[second_id]["frequency_hz"])
                if not all(
                    dwell["usable_start_hz"] <= frequency <= dwell["usable_end_hz"]
                    and abs(frequency - dwell["center_freq_hz"]) > dwell["dc_exclusion_hz"]
                    for frequency in frequencies
                ):
                    continue
                if all(
                    not any(
                        abs(candidate["frequency_hz"] - frequency) <= 25_000
                        for candidate in dwell["candidates"]
                    )
                    for frequency in frequencies
                ):
                    no_candidate_positions.setdefault((first_id, second_id), []).append(position)

        wide = dwell.get("wide_followup")
        if wide is None or not wide["valid"]:
            continue
        strongest_pairs: dict[tuple[int, int], int] = {}
        for component_pair in wide["pairs"]:
            if (
                component_pair["coincident_frames"] < MIN_WIDE_PAIR_FRAMES
                or component_pair["overlap_of_less_frequent"] < MIN_WIDE_OVERLAP
            ):
                continue
            wide_first_id = _matching_target(component_pair["first_frequency_hz"], by_id)
            wide_second_id = _matching_target(component_pair["second_frequency_hz"], by_id)
            if wide_first_id is None or wide_second_id is None or wide_first_id == wide_second_id:
                continue
            if (
                abs(by_id[wide_first_id]["frequency_hz"] - by_id[wide_second_id]["frequency_hz"])
                > MAX_FAMILY_SPAN_HZ
            ):
                continue
            key = _pair(wide_first_id, wide_second_id)
            strongest_pairs[key] = max(
                strongest_pairs.get(key, 0), component_pair["coincident_frames"]
            )
        for (first_id, second_id), frames in strongest_pairs.items():
            edge = link(first_id, second_id)
            edge["wide_followup_count"] += 1
            edge["wide_coincident_frames"] += frames

    for pair, positions in aligned_positions.items():
        if len(positions) < 2:
            continue
        evidence[pair]["intervening_no_candidate_dwells"] = sum(
            positions[0] < visit < positions[-1] for visit in no_candidate_positions.get(pair, [])
        )

    def supported(first: int, second: int) -> bool:
        edge = evidence.get(_pair(first, second), {})
        return (
            edge.get("aligned_dwell_count", 0) >= MIN_ALIGNED_DWELLS
            and edge.get("intervening_no_candidate_dwells", 0)
            >= MIN_INTERVENING_NO_CANDIDATE_DWELLS
            or edge.get("wide_coincident_frames", 0) >= MIN_WIDE_PAIR_FRAMES
        )

    remaining = set(by_id)
    ranking = sorted(by_id, key=lambda target_id: (-by_id[target_id]["peak_power_dbfs"], target_id))
    families = []
    for anchor in ranking:
        if anchor not in remaining:
            continue
        members = [anchor]
        remaining.remove(anchor)
        for target_id in ranking:
            if target_id not in remaining or not supported(anchor, target_id):
                continue
            family_frequencies = [by_id[member]["frequency_hz"] for member in (*members, target_id)]
            if max(family_frequencies) - min(family_frequencies) <= MAX_FAMILY_SPAN_HZ:
                members.append(target_id)
                remaining.remove(target_id)
        members.sort(key=lambda target_id: by_id[target_id]["frequency_hz"])
        links = [
            {
                "first_target_id": min(anchor, member),
                "second_target_id": max(anchor, member),
                **evidence[_pair(anchor, member)],
            }
            for member in members
            if member != anchor
        ]
        families.append(
            {
                "schema_version": "surf.signal_family.v1",
                "family_id": f"family_{min(members)}",
                "origin": "adaptive_sweep",
                "representative_frequency_hz": by_id[anchor]["frequency_hz"],
                "member_target_ids": members,
                "member_frequencies_hz": [by_id[member]["frequency_hz"] for member in members],
                "member_frequency_span_hz": max(by_id[member]["frequency_hz"] for member in members)
                - min(by_id[member]["frequency_hz"] for member in members),
                "first_seen": min(bounds[member][0] for member in members),
                "last_seen": max(bounds[member][1] for member in members),
                "peak_power_dbfs": max(by_id[member]["peak_power_dbfs"] for member in members),
                "max_member_signal_on_ms": max(by_id[member]["signal_on_ms"] for member in members),
                "evidence_links": links,
                "association": "correlated_spectral_activity" if links else "single_target",
            }
        )
    return families
