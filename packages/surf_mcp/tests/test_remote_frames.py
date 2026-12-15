"""Only bounded, numeric timing diagnostics can pass from the decoder to MCP."""

import json

from surf_mcp.remote_frames import METHOD, remote_evidence


def test_diagnostics_shape_and_negative_controls() -> None:
    frame = {
        "raw_leading_bit": 1,
        "raw_high_12_bits": 4095,
        "raw_middle_4_bits": 3,
        "raw_low_8_bits": 27,
        "payload_24_bits_hex": "fff31b",
        "message": "untrusted_extra",
    }
    diagnostic = {
        "method": METHOD,
        "decoder_outcome": {"outcome": "invalid_frame"},
        "summaries_truncated": False,
        "unvalidated_frames": [frame] * 3,
        "packages": [
            {
                "pulse_count": 25,
                "pulse_bins": [{"mean_us": 399.1, "count": 25}],
                "gap_bins": [{"mean_us": 800, "count": 24}],
            }
        ]
        * 3,
    }
    window = dict(
        pulse_analysis=diagnostic,
        target_hypothesis_hz=303_980_000,
        channel_bandwidth_hz=40_000,
        channel_sample_rate_hz=125_000,
    )
    actual = remote_evidence(window)
    assert actual["candidate_rows"] == [f"{0x1FFF31B:025b}"] * 3
    assert actual["timing_counts"] == [["gap_bins", 800, 72], ["pulse_bins", 400, 75]]
    assert "untrusted_extra" not in json.dumps(actual)
    assert remote_evidence(window | {"channel_sample_rate_hz": 1})["status"] == "invalid_output"
    frame["raw_low_8_bits"] = 10
    assert remote_evidence(window)["status"] == "invalid_output"
    diagnostic["summaries_truncated"] = True
    assert remote_evidence(window) == {"status": "truncated"}
    diagnostic["decoder_outcome"] = {"outcome": "timed_out"}
    assert remote_evidence(window) == {"status": "failed", "worker_error": "timed_out"}
