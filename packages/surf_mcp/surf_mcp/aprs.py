"""Numeric-only output from the APRS receiver."""

from typing import Any

from surf_analysis.observations import integer

_LIMIT = 32
_MIN_SAMPLES = 1_000_000  # Rust suppresses repeated timing hypotheses for 125 ms.
_FIELDS = {
    "valid_frames",
    "telemetry_frames",
    "beacon_frames",
    "omitted_frames",
    "first_sample",
    "last_sample",
    "telemetry",
}


def validate_result(raw: Any, sample_limit: int) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) != _FIELDS:
        raise ValueError("Unexpected APRS result")
    count = integer(raw["valid_frames"], "valid_frames", 0, sample_limit // _MIN_SAMPLES)
    telem = integer(raw["telemetry_frames"], "telemetry_frames", 0, count)
    integer(raw["beacon_frames"], "beacon_frames", count - telem, count - telem)
    omitted = max(0, telem - _LIMIT)
    integer(raw["omitted_frames"], "omitted_frames", omitted, omitted)
    first, last = raw["first_sample"], raw["last_sample"]
    if count:
        first = integer(first, "first_sample", _MIN_SAMPLES, sample_limit)
        last = integer(last, "last_sample", first + (count - 1) * _MIN_SAMPLES, sample_limit)
        if count == 1 and first != last:
            raise ValueError("Inconsistent APRS frame timing")
    elif first is not None or last is not None:
        raise ValueError("Unexpected APRS timestamps")
    rows = raw["telemetry"]
    if not isinstance(rows, list) or len(rows) != telem - omitted:
        raise ValueError("Inconsistent APRS telemetry count")
    earliest = first
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"sequence", "analog", "digital", "sample"}:
            raise ValueError("Unexpected telemetry fields")
        integer(row["sequence"], "sequence", 0, 999)
        integer(row["digital"], "digital", 0, 255)
        if not isinstance(row["analog"], list) or len(row["analog"]) != 5:
            raise ValueError("Expected five analog channels")
        for value in row["analog"]:
            integer(value, "analog value", 0, 255)
        earliest = integer(row["sample"], "sample", earliest, last) + _MIN_SAMPLES
    if rows:
        leading = rows[0]["sample"] - first
        trailing = last - rows[-1]["sample"]
        if (
            0 < leading < _MIN_SAMPLES
            or 0 < trailing < _MIN_SAMPLES
            or trailing < omitted * _MIN_SAMPLES
            or int(leading > 0) + int(trailing > 0 and not omitted) > count - telem
        ):
            raise ValueError("Inconsistent APRS telemetry timing")
    return {
        **raw,
        "decode_outcome": "decoded_candidate" if count else "no_message",
        "integrity": "AX.25 FCS and UI header checks, then supported APRS beacon or "
        "numeric telemetry format. No bit repair.",
        "note": "Raw, uncalibrated values. Frames can repeat or originate from different "
        "senders. No addresses, positions, free text or units are retained.",
    }


def check_update(before: dict[str, Any], after: dict[str, Any], boundary: int) -> None:
    """Beacon counts accumulate and the first telemetry rows remain immutable."""
    rows = before["telemetry"]
    if (
        after["beacon_frames"] < before["beacon_frames"]
        or after["telemetry_frames"] < before["telemetry_frames"]
        or after["telemetry"][: len(rows)] != rows
        or any(row["sample"] <= boundary for row in after["telemetry"][len(rows) :])
    ):
        raise ValueError("Rewritten APRS result")
    added = after["valid_frames"] - before["valid_frames"]
    if not added:
        if after != before:
            raise ValueError("APRS result changed without new frames")
        return
    first = after["first_sample"]
    earliest = boundary + 1
    if before["valid_frames"]:
        if first != before["first_sample"]:
            raise ValueError("Rewritten APRS start")
        earliest = max(earliest, before["last_sample"] + _MIN_SAMPLES)
    elif first <= boundary:
        raise ValueError("Old APRS start")
    if after["last_sample"] < earliest + (added - 1) * _MIN_SAMPLES:
        raise ValueError("Inconsistent new APRS frame timing")
