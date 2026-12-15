"""Fixed TX028 timing diagnostics. No acquisition, new slicers or command assignment."""

from __future__ import annotations

from collections import Counter
from typing import Any

from surf_analysis.observations import integer, number

METHOD = "rtl433_A_and_fixed_tx028_timing_without_reference_prefix_filter_v1"
REFERENCE_OUTCOMES = {
    "invalid_frame",
    "no_message",
    "decoded_candidate",
    "insufficient_repeats",
    "unsupported_command",
}
WORKER_ERRORS = {
    "invalid_output",
    "invalid_input",
    "unavailable",
    "failed_to_start",
    "worker_failed",
    "io_failure",
    "output_limit",
    "timed_out",
    "cancelled",
}


def read_slices(
    analysis: dict[str, Any],
) -> tuple[list[str], list[int], list[tuple[str, float, int]]]:
    """Read the same strictly numeric subset for the saved case and new probe windows."""
    frames, packages = analysis["unvalidated_frames"], analysis["packages"]
    if (
        not isinstance(frames, list)
        or not isinstance(packages, list)
        or len(frames) > 12
        or len(packages) > 12
    ):
        raise ValueError("unexpected timing or frame count")
    rows = []
    for frame in frames:
        lead = integer(frame["raw_leading_bit"], "leading bit", 0, 1)
        payload = frame["payload_24_bits_hex"]
        high = integer(frame["raw_high_12_bits"], "high", 0, 4095)
        middle = integer(frame["raw_middle_4_bits"], "middle", 0, 15)
        low = integer(frame["raw_low_8_bits"], "low", 0, 255)
        if payload != f"{high:03x}{middle:x}{low:02x}":
            raise ValueError("inconsistent payload")
        rows.append(f"{lead}{int(payload, 16):024b}")
    widths = []
    sizes = []
    for package in packages:
        sizes.append(integer(package["pulse_count"], "pulse count", 1, 512))
        for kind in ("pulse_bins", "gap_bins"):
            bins = package[kind]
            expected = sizes[-1] - int(kind == "gap_bins")
            if not isinstance(bins, list) or len(bins) > 16:
                raise ValueError("invalid timing bins")
            for item in bins:
                mean = number(item["mean_us"], "width", 0, 500_000)
                count = integer(item["count"], "count", 1, 512)
                widths.append((kind, mean, count))
            if sum(b["count"] for b in bins) != expected:
                raise ValueError("timing counts disagree with package")
    return rows, sizes, widths


def remote_evidence(window: dict[str, Any]) -> dict[str, Any]:
    """A malformed diagnostic cannot remove a separate RF or built-in decoder result."""
    try:
        if (
            window["target_hypothesis_hz"] != 303_980_000
            or window["channel_bandwidth_hz"] != 40_000
            or window["channel_sample_rate_hz"] != 125_000
        ):
            raise ValueError("incorrect channel")
        analysis = window["pulse_analysis"]
        if analysis["method"] != METHOD:
            raise ValueError("unexpected pulse analysis")
        outcome = analysis["decoder_outcome"]["outcome"]
        if outcome in WORKER_ERRORS:
            return {"status": "failed", "worker_error": outcome}
        if outcome not in REFERENCE_OUTCOMES:
            raise ValueError("unknown outcome")
        if analysis["summaries_truncated"] is True:
            return {"status": "truncated"}
        if analysis["summaries_truncated"] is not False:
            raise ValueError("missing truncation status")
        rows, sizes, widths = read_slices(analysis)
        if (outcome == "no_message") != (not rows):
            raise ValueError("inconsistent reference outcome")
        # Group bin means to limit storage even if every package has 16 unique means.
        counts: Counter[tuple[str, int]] = Counter()
        for kind, mean, n in widths:
            counts[kind, min(int(mean / 50 + 0.5), 40) * 50] += n
        return {
            "status": "ok",
            "reference_outcome": outcome,
            "candidate_rows": rows,
            "package_pulse_counts": sizes,
            "timing_unit": "Bin means rounded to 50 µs. The 2000 µs bin includes larger values.",
            "timing_counts": [[k, us, n] for (k, us), n in sorted(counts.items())],
            "validated_fields": [],
        }
    except (ValueError, TypeError, KeyError, IndexError, OverflowError):
        return {"status": "invalid_output"}
