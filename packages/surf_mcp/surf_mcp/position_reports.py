"""Validate the bounded ADS-B and AIS summaries produced by the Rust host."""

import re
from typing import Any

from surf_analysis.observations import integer, number

RATE = 8_000_000
DF17_LENGTH = 960  # 120 µs at 8 MS/s
AIS_GUARD = RATE // 1000  # 1 ms per channel, matching the detector
AIR_FIELDS = {"address", "callsign", "callsign_sample", "barometric_altitude_ft", "altitude_sample"}
MOTION_FIELDS = {"velocity", "segment"}


def _motion(track: dict[str, Any], first: int, last: int, gaps: int) -> None:
    if track["position"] is None:
        if track["segment"] is not None:
            raise ValueError("Segment without a position")
    else:
        integer(track["segment"], "position segment", 0, gaps)
    velocity = track["velocity"]
    if velocity is None:
        return
    if not isinstance(velocity, dict) or set(velocity) != {
        "sample",
        "ground_speed_kt",
        "track_deg",
        "heading_deg",
    }:
        raise ValueError("Invalid velocity")
    integer(velocity["sample"], "velocity sample", first, last)
    speed, course, heading = (velocity[k] for k in ("ground_speed_kt", "track_deg", "heading_deg"))
    # A type 19 frame reports either a velocity vector or a magnetic heading.
    # A zero vector has no direction.
    if heading is not None:
        if speed is not None or course is not None:
            raise ValueError("Inconsistent heading")
        angle = heading
    else:
        if number(speed, "ground speed", 0, 5782) == 0 and course is None:
            return
        if speed == 0:
            raise ValueError("Ground track without speed")
        angle = course
    if number(angle, "direction", 0, 360) >= 360:
        raise ValueError("Invalid direction")


def _airborne_fields(track: dict[str, Any], first: int, last: int) -> None:
    label = track["callsign"]
    if label is not None:
        if (
            not isinstance(label, str)
            or not re.fullmatch("[A-Z0-9 ]{1,8}", label)
            or not label.strip()
        ):
            raise ValueError("Invalid callsign")
        integer(track["callsign_sample"], "callsign_sample", first, last)
    elif track["callsign_sample"] is not None:
        raise ValueError("Unexpected callsign timestamp")
    if track["barometric_altitude_ft"] is not None:
        alt = integer(track["barometric_altitude_ft"], "barometric altitude", -1000, 50175)
        if alt % 25:
            raise ValueError("Unsupported altitude encoding")
        integer(track["altitude_sample"], "altitude_sample", first, last)
    elif track["altitude_sample"] is not None:
        raise ValueError("Unexpected altitude timestamp")


def validate_positions(
    raw: Any, sample_limit: int, *, airborne: bool, gaps: int = 0, live: bool = False
) -> dict[str, Any]:
    names = {"valid_frames", "omitted_frames", "tracks"}
    if airborne:
        names.add("crc_rejected_alignments")
    if not isinstance(raw, dict) or set(raw) != names:
        raise ValueError("Unexpected broadcast data")
    # The AIS channels can overlap. Use a conservative upper bound across both.
    capacity = sample_limit // DF17_LENGTH if airborne else 200 * sample_limit // RATE
    count = integer(raw["valid_frames"], "valid_frames", 0, capacity)
    omitted = integer(raw["omitted_frames"], "omitted_frames", 0, count)
    if airborne:
        integer(raw["crc_rejected_alignments"], "crc_rejected_alignments", 0, sample_limit)
    tracks = raw["tracks"]
    if not isinstance(tracks, list) or len(tracks) > 64 or (omitted and len(tracks) < 64):
        raise ValueError("Inconsistent address count")
    track_fields = {"first_sample", "last_sample", "frame_count", "position"}
    track_fields.update(AIR_FIELDS if airborne else {"mmsi"})
    pattern = r"[0-9A-F]{6}" if airborne else r"[0-9]{9}"
    observed = set()
    total = 0
    for track in tracks:
        if not isinstance(track, dict):
            raise ValueError("Invalid position report")
        # Earlier ADS-B summaries did not have motion fields.
        motion = airborne and (live or not MOTION_FIELDS.isdisjoint(track))
        if set(track) != (track_fields | MOTION_FIELDS if motion else track_fields):
            raise ValueError("Unexpected position report fields")
        address = track["address" if airborne else "mmsi"]
        if (
            not isinstance(address, str)
            or not re.fullmatch(pattern, address)
            or address in observed
        ):
            raise ValueError("Invalid broadcast address")
        observed.add(address)
        frames = integer(track["frame_count"], "frame_count", 1, count)
        total += frames
        limit = sample_limit - (DF17_LENGTH if airborne else 1)
        first = integer(track["first_sample"], "first_sample", 0, limit)
        earliest = first + (frames - 1) * DF17_LENGTH if airborne else first
        last = integer(track["last_sample"], "last_sample", earliest, limit)
        if frames == 1 and first != last:
            raise ValueError("Inconsistent track timing")
        if airborne:
            _airborne_fields(track, first, last)
            if motion:
                _motion(track, first, last, gaps)
        pos = track["position"]
        if pos is not None:
            fields = {"latitude", "longitude", "sample"}
            if airborne:
                fields.add("paired_sample")
            if not isinstance(pos, dict) or set(pos) != fields:
                raise ValueError("Invalid position")
            number(pos["latitude"], "latitude", -90, 90)
            number(pos["longitude"], "longitude", -180, 180)
            sample = integer(pos["sample"], "position sample", first, last)
            if airborne:
                integer(
                    pos["paired_sample"],
                    "paired sample",
                    max(first, sample - 10 * RATE),
                    sample - DF17_LENGTH,
                )
    if total + omitted != count:
        raise ValueError("Inconsistent frame accounting")
    return {
        **raw,
        "decode_outcome": "decoded_candidate" if count else "no_message",
        "integrity": (
            "DF17 with valid 24-bit CRC, no repairs. Airborne positions require "
            "complementary frames within 10 seconds on one contiguous stream."
            if airborne
            else "AIS position reports of types 1, 2, 3 or 18 with valid frame checks."
        ),
        "note": "Reported fields are untrusted broadcast data. No verified identity, "
        "navigation use, location lookup or completeness guarantee.",
    }


def _check_df17_track(
    prior: dict[str, Any], track: dict[str, Any], earliest: int, previous_segment: int, gap: bool
) -> None:
    added = track["frame_count"] - prior["frame_count"]
    if added == 0:
        # A gap clears the velocity estimate even if this address stayed quiet.
        expected = dict(prior, velocity=None) if gap else prior
        if track != expected:
            raise ValueError("Track changed without new frames")
        return
    earliest = max(earliest, prior["last_sample"] + DF17_LENGTH)
    if (
        added < 0
        or track["first_sample"] != prior["first_sample"]
        or track["last_sample"] < earliest + (added - 1) * DF17_LENGTH
    ):
        raise ValueError("Inconsistent DF17 track")
    if added == 1:
        earliest = track["last_sample"]
    # The receiver retains each last known field until superseded by a frame
    # carrying that field. A velocity can also become unavailable on TC19.
    for value, stamp in (
        ("callsign", "callsign_sample"),
        ("barometric_altitude_ft", "altitude_sample"),
    ):
        if track[value] != prior[value] or track[stamp] != prior[stamp]:
            if track[stamp] is None or track[stamp] < earliest:
                raise ValueError("Rewritten DF17 field")
    velocity = track["velocity"]
    if velocity is not None and velocity != prior["velocity"] and velocity["sample"] < earliest:
        raise ValueError("Rewritten velocity")
    position = track["position"]
    if position != prior["position"] or track["segment"] != prior["segment"]:
        if position is None or position["sample"] < earliest or track["segment"] < previous_segment:
            raise ValueError("Rewritten DF17 position")


def check_update(
    before: dict[str, Any],
    after: dict[str, Any],
    boundary: int,
    samples: int,
    *,
    airborne: bool,
    previous_segment: int,
    gap: bool,
) -> None:
    # DF17 timestamps mark frame starts, so an accepted frame can straddle
    # the previous snapshot. AIS timestamps indicate the end on either channel.
    if airborne:
        key = "address"
        earliest = boundary - DF17_LENGTH + 1
        capacity = (samples + DF17_LENGTH - 1) // DF17_LENGTH
        if after["crc_rejected_alignments"] < before["crc_rejected_alignments"]:
            raise ValueError("Regressing CRC counter")
    else:
        key = "mmsi"
        earliest = boundary
        capacity = 2 * ((samples + AIS_GUARD - 1) // AIS_GUARD)
    if (
        after["omitted_frames"] < before["omitted_frames"]
        or not 0 <= after["valid_frames"] - before["valid_frames"] <= capacity
    ):
        raise ValueError("Inconsistent frame counters")
    latest = {t[key]: t for t in after["tracks"]}
    for prior in before["tracks"]:
        track = latest.pop(prior[key], None)
        if track is None:
            raise ValueError("Missing previous track")
        if airborne:
            _check_df17_track(prior, track, earliest, previous_segment, gap)
        elif track != prior:
            position = track["position"]
            added = track["frame_count"] - prior["frame_count"]
            first_new = track["last_sample"] if added == 1 else boundary
            if (
                added <= 0
                or track["first_sample"] != prior["first_sample"]
                or track["last_sample"] < boundary
                or (
                    position != prior["position"]
                    and (position is None or position["sample"] < first_new)
                )
            ):
                raise ValueError("Rewritten AIS track")
    if any(t["first_sample"] < earliest for t in latest.values()):
        raise ValueError("New address with an old timestamp")
