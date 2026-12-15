from typing import Any

import pytest
from surf_mcp.fm_rds import validate_result

REPORT = {
    "schema_version": "surf.fm_rds.v1",
    "first_group_end_sample": 709600,
    "last_group_end_sample": 15422000,
    "segment_start_sample": 0,
    "pi_code": "C0DE",
    "pi_repeats": 22,
    "pilot_deviation_hz": 6050.88,
    "program_service": "SURF FM",
    "program_service_changed": False,
    "program_service_cycles": 5,
    "rds_band_rms_hz": 1732.4,
    "type0_groups": 22,
    "valid_groups": 22,
}


def test_requires_repeat_and_keeps_pi_when_service_unavailable() -> None:
    assert validate_result(REPORT)["decode_outcome"] == "decoded_candidate"
    partial = dict(REPORT, program_service=None, program_service_cycles=0, type0_groups=0)
    assert validate_result(partial)["pi_code"] == "C0DE"
    single = dict(partial, pi_code=None, pi_repeats=1, valid_groups=1, last_group_end_sample=709600)
    assert validate_result(single)["decode_outcome"] == "no_message"
    assert (
        validate_result(
            dict(
                single,
                pi_repeats=0,
                valid_groups=0,
                first_group_end_sample=None,
                last_group_end_sample=None,
            )
        )["decode_outcome"]
        == "no_message"
    )


@pytest.mark.parametrize(
    "change",
    [
        {"audio": []},
        {"iq": []},
        {"pi_code": "0000"},
        {"pi_code": "zzzz"},
        {"pi_code": None},
        {"program_service": "x\nfields"},
        {"program_service": "excessive"},
        {"program_service_cycles": 1},
        {"program_service_cycles": 6},
        {"program_service_changed": 1},
        {"pi_repeats": 1},
        {"last_group_end_sample": 700000},
        {"pilot_deviation_hz": float("nan")},
    ],
)
def test_rejects_unverified_or_unbounded_rds_metadata(change: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        validate_result(REPORT | change)
