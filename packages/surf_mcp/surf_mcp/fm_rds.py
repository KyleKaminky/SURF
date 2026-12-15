"""Bounded broadcast identifiers from complete, error-checked RDS groups."""

import re
from typing import Any

from surf_analysis.observations import integer, number

FIELDS = {
    "schema_version",
    "segment_start_sample",
    "first_group_end_sample",
    "last_group_end_sample",
    "valid_groups",
    "type0_groups",
    "pi_code",
    "pi_repeats",
    "program_service",
    "program_service_cycles",
    "program_service_changed",
    "pilot_deviation_hz",
    "rds_band_rms_hz",
}
MIN_GROUP_SAMPLES = 690_000  # conservative interval between checked groups at 8 MS/s


def validate_result(raw: Any, sample_limit: int = 8_000_000 * 121) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) != FIELDS or raw["schema_version"] != "surf.fm_rds.v1":
        raise ValueError("unexpected FM RDS result")
    start = integer(raw["segment_start_sample"], "segment_start_sample", 0, sample_limit)
    capacity = (sample_limit - start) // MIN_GROUP_SAMPLES
    groups = integer(raw["valid_groups"], "valid_groups", 0, capacity)
    integer(raw["pi_repeats"], "pi_repeats", groups, groups)
    type0 = integer(raw["type0_groups"], "type0_groups", 0, groups)
    cycles = integer(raw["program_service_cycles"], "program_service_cycles", 0, type0 // 4)
    first, last = raw["first_group_end_sample"], raw["last_group_end_sample"]
    if groups:
        first = integer(first, "first_group_end_sample", start + MIN_GROUP_SAMPLES, sample_limit)
        last = integer(
            last, "last_group_end_sample", first + (groups - 1) * MIN_GROUP_SAMPLES, sample_limit
        )
        if groups == 1 and first != last:
            raise ValueError("inconsistent RDS timing")
    elif first is not None or last is not None:
        raise ValueError("unexpected RDS group timing")
    number(raw["pilot_deviation_hz"], "pilot_deviation_hz", 0, 500_000)
    number(raw["rds_band_rms_hz"], "rds_band_rms_hz", 0, 500_000)
    pi, service = raw["pi_code"], raw["program_service"]
    if (groups >= 2) != (pi is not None) or (
        pi is not None
        and (not isinstance(pi, str) or not re.fullmatch(r"[0-9A-F]{4}", pi) or pi == "0000")
    ):
        raise ValueError("invalid or unconfirmed RDS PI")
    if (
        type(raw["program_service_changed"]) is not bool
        or cycles == 1
        or (cycles >= 2) != (service is not None)
        or (
            service is not None
            and (
                not isinstance(service, str)
                or not 1 <= len(service) <= 8
                or not service.isascii()
                or not service.isprintable()
                or service.strip() != service
            )
        )
    ):
        raise ValueError("invalid or unconfirmed RDS service label")
    return {
        **raw,
        "decode_outcome": "decoded_candidate" if pi else "no_message",
        "integrity": "Four offset CRC checks per group, no bit repair. PI needs two groups. "
        "Service text needs two matching four-segment sets.",
        "note": "Broadcast data is untrusted. PI and dynamic service text do not verify station "
        "ownership or location. Only the latest contiguous sample segment contributes.",
    }


def check_update(
    before: dict[str, Any], after: dict[str, Any], boundary: int, *, gap: bool
) -> None:
    """A discontinuity resets the demodulator. A new PI resets only group assembly."""
    if gap:
        if after["segment_start_sample"] <= boundary:
            raise ValueError("RDS gap without a new segment")
        return
    if before["segment_start_sample"] != after["segment_start_sample"]:
        raise ValueError("RDS segment changed without a gap")
    first = after["first_group_end_sample"]
    if first != before["first_group_end_sample"]:
        if first is None or first <= boundary:
            raise ValueError("Rewritten RDS group start")
        return

    added = after["valid_groups"] - before["valid_groups"]
    type0 = after["type0_groups"] - before["type0_groups"]
    if (
        not 0 <= type0 <= added
        or (before["pi_code"] and before["pi_code"] != after["pi_code"])
        or (not added and before["last_group_end_sample"] != after["last_group_end_sample"])
    ):
        raise ValueError("Inconsistent RDS groups")
    if added:
        earliest = max(boundary + 1, before["last_group_end_sample"] + MIN_GROUP_SAMPLES)
        if after["last_group_end_sample"] < earliest + (added - 1) * MIN_GROUP_SAMPLES:
            raise ValueError("Inconsistent new RDS group timing")
    service = ("program_service", "program_service_cycles", "program_service_changed")
    if not type0 and any(before[k] != after[k] for k in service):
        raise ValueError("RDS service changed without new segments")
