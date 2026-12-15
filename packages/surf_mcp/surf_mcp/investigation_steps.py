"""Plan bounded follow-ups and retain small summaries of independent captures."""

from typing import Any

from surf_analysis.families import TARGET_MATCH_HZ

from .decoder_routes import SENSOR_BAND, route


def plan_followups(
    job: dict[str, Any], broadcast: dict[str, Any], sensor: dict[str, Any]
) -> list[dict[str, Any]]:
    low, high = job["start_freq_hz"], job["end_freq_hz"]
    peaks = [item["frequency_hz"] for item in job["candidates"]]
    # Sparse bursts can fall between dwell intervals. A requested decoder
    # still has one fixed-tuning pass available, without inventing a peak.
    if (
        not peaks
        and job["decode"]
        and job["source"] == "hackrf-native"
        and SENSOR_BAND[0] <= low < high <= SENSOR_BAND[1]
        and job["sweep"]["healthy_dwells"]
        and job["sweep"]["retained_history_complete"]
        and not job["sweep"]["retained_detection_count"]
    ):
        band: dict[str, Any] = dict(
            kind="decode",
            candidate_index=None,
            frequency_hz=None,
            target_hz=None,
            decoder="rtl_433",
            start_freq_hz=low,
            end_freq_hz=high,
        )
        if sensor.get("engine") == "rtl_433" and sensor.get("status") == "ready":
            band.update(
                status="pending",
                tool="start_discovery",
                kwargs=dict(source=job["source"], start_freq_hz=low, end_freq_hz=high),
                reason="No survey peak to target. Use a separate fixed tuning for short bursts.",
            )
        else:
            band.update(status="unavailable", reason="The optional rtl_433 decoder is unavailable.")
        return [band]
    routes = (
        [route(hz, low, high, job["source"], broadcast, sensor) for hz in peaks]
        if job["decode"]
        else []
    )
    # Preserve the evidence ranking. A decode request prioritizes follow-ups
    # on eligible channels without claiming their protocol is known.
    order = list(range(len(peaks)))
    if routes:
        # On wide bands adjacent ranked bins can land on the same FM station.
        # Give other eligible targets a chance before revisiting that channel.
        first: dict[tuple[str, int | None], int] = {}
        for i, match in enumerate(routes):
            if match["status"] == "ready":
                first.setdefault((match["decoder"], match["frequency_hz"]), i)
        order.sort(key=lambda i: (i not in first.values(), routes[i]["status"] != "ready"))
    chosen: list[int] = []
    targets: set[tuple[str, int | None]] = set()
    steps: list[dict[str, Any]] = []
    for i in order:
        hz = peaks[i]
        if any(abs(hz - earlier) <= TARGET_MATCH_HZ for earlier in chosen):
            continue
        chosen.append(hz)
        base = dict(candidate_index=i, frequency_hz=hz, status="pending")
        wide = min(max(hz, low + 100_000), high - 100_000)
        steps.append(
            dict(**base, kind="wide", target_hz=wide, reason="Check the surrounding 200 kHz.")
        )
        narrow = dict(
            **base, kind="narrow", target_hz=hz, reason="Test modulation in a new 20 kHz capture."
        )
        if not low + 10_000 <= hz <= high - 10_000:
            narrow.update(
                status="skipped", reason="Narrow channel crosses the requested band edge."
            )
        steps.append(narrow)
        if routes:
            match = routes[i]
            step = dict(
                **base,
                kind="decode",
                decoder=match["decoder"],
                target_hz=match["frequency_hz"],
                reason=match["reason"],
            )
            key = (match["decoder"], match["frequency_hz"])
            if match["status"] != "ready":
                step["status"] = match["status"]
            elif key in targets:
                step.update(status="skipped", reason="This decoder target is already scheduled.")
            else:
                targets.add(key)
                step["tool"] = match["tool"]
                step["kwargs"] = match["kwargs"]
            steps.append(step)
        if len(chosen) == job["max_followups"]:
            break
    return steps


def allocate_time(steps: list[dict[str, Any]], remaining: float, simulated: bool) -> None:
    """Reserve each minimum in priority order, then share extra time in whole ms."""
    weights = {"wide": 2, "narrow": 1, "decode": 4}
    caps = {"wide": 300, "narrow": 30, "decode": 120}
    spare_ms = int(remaining * 1000)
    flexible = []
    for step in steps:
        if step["status"] != "pending":
            continue
        fixed = simulated and step["kind"] == "decode"
        minimum = 2 if fixed else 1
        if spare_ms < minimum * 1000:
            step.update(status="skipped", reason="Insufficient time left in the budget.")
            continue
        step["duration_seconds"] = minimum
        spare_ms -= minimum * 1000
        if not fixed:
            flexible.append(step)
    total = sum(weights[step["kind"]] for step in flexible)
    for step in flexible:
        kind = step["kind"]
        extra_ms = spare_ms * weights[kind] // total
        cap = 300 if step.get("tool") == "start_discovery" else caps[kind]
        step["duration_seconds"] = min(cap, 1 + extra_ms / 1000)


def finish_step(step: dict[str, Any], result: dict[str, Any]) -> None:
    data = result.get("summary") or result
    counters = data.get("receiver") or data.get("final_receiver_health") or {}
    step.update(
        status=result["status"],
        finished_at=result["finished_at"],
        sample_flow_verified=result["sample_flow_verified"],
    )
    if "processed_samples" in data:
        step["sample_seconds"] = data["processed_samples"] / 8_000_000
    if result.get("failure_stage"):
        step["failure_stage"] = result["failure_stage"]
    if result.get("history_error"):
        step["history_error"] = "Child capture could not save its final record."
    step["health"] = dict(
        dropped_samples=counters.get("dropped_samples")
        if result["source"] != "simulated"
        else None,
        invalid_transfers=counters.get("invalid_transfers")
        if result["source"] != "simulated"
        else None,
        sample_discontinuities=data.get("sample_discontinuities"),
    )


def inspection_details(report: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "valid",
        "valid_frames",
        "clipped_samples",
        "sample_gaps",
        "truncated",
        "mean_noise_floor_dbfs",
        "modulation_guess",
        "decision_reason",
        "windows_evaluated",
        "channel_rms_dbfs",
        "clipped_fraction",
    )
    details = {k: report[k] for k in keys if k in report}
    if "components" in report:
        details["component_count"] = len(report["components"])
    return details


def decode_details(result: dict[str, Any]) -> dict[str, Any]:
    details = {"decode_outcome": result.get("decode_outcome", "unavailable")}
    fields = result.get("result", {})
    for key in ("valid_groups", "valid_frames", "program_service", "pi_code", "position_count"):
        if key in fields:
            details[key] = fields[key]
    if "tracks" in fields:
        details["track_count"] = len(fields["tracks"])
    if "windows" in result:
        windows = result["windows"]
        details["window_count"] = len(windows)
        details["skipped_triggers"] = result.get("skipped_triggers")
        for field in (
            "retained_in_band",
            "retained_within_30khz",
            "retained_in_focus",
            "discarded_partial_windows",
        ):
            if field in result:
                details[field] = result[field]
        for i, window in enumerate(windows, start=1):
            details[f"window_{i}"] = window["outcome"]
            candidates = window.get("candidate_fields", [])
            if "frequency_hz" in window:
                details[f"window_{i}_hz"] = window["frequency_hz"]
            if candidates:
                for key in ("model", "mic", "temperature_C", "humidity"):
                    if key in candidates[0]:
                        details[f"window_{i}_{key}"] = candidates[0][key]
    return details
