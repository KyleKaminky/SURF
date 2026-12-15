from typing import Any

import pytest
from surf_mcp.aprs import validate_result

ROW = dict(sequence=42, analog=[123, 45, 255, 0, 7], digital=177, sample=3_947_840)
RESULT = dict(
    valid_frames=2,
    telemetry_frames=1,
    beacon_frames=1,
    omitted_frames=0,
    first_sample=3_947_840,
    last_sample=6_087_680,
    telemetry=[ROW],
)


def test_numeric_results_and_no_matching_frames() -> None:
    assert validate_result(RESULT, 16_000_000)["decode_outcome"] == "decoded_candidate"
    beacons = dict(RESULT, telemetry_frames=0, beacon_frames=2, telemetry=[])
    assert validate_result(beacons, 16_000_000)["decode_outcome"] == "decoded_candidate"
    empty = dict(beacons, valid_frames=0, beacon_frames=0, first_sample=None, last_sample=None)
    assert validate_result(empty, 0)["decode_outcome"] == "no_message"


def test_truncation_preserves_count_and_timing() -> None:
    rows = [dict(ROW, sample=i * 3_000_000) for i in range(1, 33)]
    report = dict(
        RESULT,
        valid_frames=34,
        telemetry_frames=34,
        beacon_frames=0,
        omitted_frames=2,
        first_sample=3_000_000,
        last_sample=102_000_000,
        telemetry=rows,
    )
    assert len(validate_result(report, 104_000_000)["telemetry"]) == 32
    with pytest.raises(ValueError):
        validate_result(dict(report, last_sample=96_000_000), 104_000_000)


@pytest.mark.parametrize(
    "change",
    [
        {"message": "bad"},
        {"iq": []},
        {"first_sample": None},
        {"last_sample": 16_000_001},
        {"omitted_frames": 1},
        {"beacon_frames": 0},
        {"valid_frames": True},
        {"telemetry": []},
        {"telemetry": [dict(ROW, source="unknown")]},
        {"telemetry": [dict(ROW, sequence=1000)]},
        {"telemetry": [dict(ROW, digital=256)]},
        {"telemetry": [dict(ROW, analog=[1, 2, 3, 4, True])]},
        {"telemetry": [dict(ROW, analog=[0] * 6)]},
        {"telemetry": [dict(ROW, sample=5_000_000)]},
    ],
)
def test_reject_malformed_or_unrequested_fields(change: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        validate_result(RESULT | change, 16_000_000)
