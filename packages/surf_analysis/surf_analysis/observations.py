"""Strict metadata-only boundary for the Rust observation stream."""

from __future__ import annotations

import math
import re
from collections.abc import Collection
from typing import Any

MAX_LINE_BYTES = 16_384
OBSERVATION_SCHEMAS = ("surf.signal_observation.v1",)
UNSUPPORTED_METADATA_SCHEMA_ERROR = "Receiver emitted an unsupported metadata schema."
FIELDS = set(
    """schema_version capture_id source observation_id state end_reason first_seen
last_seen duration_ms detected_time_ms detection_count frequency_hz frequency_min_hz
frequency_max_hz mean_bandwidth_hz peak_power_dbfs mean_peak_power_dbfs
mean_noise_floor_dbfs detected_fraction activity modulation_guess""".split()
)
END_REASONS = {
    "idle_timeout",
    "capture_end",
    "capture_error",
    "sample_gap",
    "time_discontinuity",
    "capacity",
}


def number(value: Any, name: str, low: float, high: float) -> float:
    if type(value) not in (int, float) or not low <= value <= high or not math.isfinite(value):
        raise ValueError(f"invalid {name}")
    return float(value)


def integer(value: Any, name: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"invalid {name}")
    return int(value)


def identifier(value: Any) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value) is None:
        raise ValueError("invalid capture identifier")
    return value


class UnsupportedMetadataSchema(ValueError):
    """The receiver named a schema outside this parser's allowlist."""


def require_metadata_schema(payload: dict[str, Any], supported: Collection[str]) -> str:
    schema = payload.get("schema_version")
    if not isinstance(schema, str) or not schema:
        raise ValueError("expected a metadata schema version")
    if schema not in supported:
        raise UnsupportedMetadataSchema(UNSUPPORTED_METADATA_SCHEMA_ERROR)
    return schema


def validate_observation(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("expected only the signal_observation.v1 metadata fields")
    require_metadata_schema(payload, OBSERVATION_SCHEMAS)
    if set(payload) != FIELDS:
        raise ValueError("expected only the signal_observation.v1 metadata fields")
    data = dict(payload)
    identifier(data["capture_id"])
    if data["source"] not in ("hackrf", "simulated"):
        raise ValueError("invalid source")
    if data["state"] not in ("active", "ended"):
        raise ValueError("invalid observation state")
    reason = data["end_reason"]
    if data["state"] == "active":
        if reason is not None:
            raise ValueError("active observation has an end reason")
    elif not isinstance(reason, str) or reason not in END_REASONS:
        raise ValueError("ended observation needs an end reason")
    if data["activity"] not in ("brief", "intermittent", "sustained"):
        raise ValueError("invalid activity")
    if data["modulation_guess"] != "UNKNOWN":
        raise ValueError("this schema has no validated modulation classifier")
    for key in ("observation_id", "detection_count"):
        integer(data[key], key, 1, 10**12)
    for key in ("frequency_hz", "frequency_min_hz", "frequency_max_hz", "mean_bandwidth_hz"):
        integer(data[key], key, 0, 10**12)
    for key in ("first_seen", "last_seen", "duration_ms", "detected_time_ms"):
        number(data[key], key, 0, 10**12)
    for key in ("peak_power_dbfs", "mean_peak_power_dbfs", "mean_noise_floor_dbfs"):
        number(data[key], key, -300, 100)
    number(data["detected_fraction"], "detected_fraction", 0, 1)
    if not data["frequency_min_hz"] <= data["frequency_hz"] <= data["frequency_max_hz"]:
        raise ValueError("inconsistent frequency bounds")
    if data["last_seen"] < data["first_seen"] or data["duration_ms"] <= 0:
        raise ValueError("inconsistent observation time")
    if not 0 < data["detected_time_ms"] <= data["duration_ms"] + 0.001:
        raise ValueError("inconsistent detected duration")
    if abs((data["last_seen"] - data["first_seen"]) * 1000 - data["duration_ms"]) > 0.002:
        raise ValueError("inconsistent observation span")
    if data["mean_peak_power_dbfs"] > data["peak_power_dbfs"] + 0.0001:
        raise ValueError("mean power exceeds peak")
    return data


def validate_summary(payload: Any) -> dict[str, Any]:
    """Retain only bounded health counters, never arbitrary stderr or sample arrays."""
    if not isinstance(payload, dict) or payload.get("type") != "capture_summary":
        raise ValueError("expected capture summary")
    result: dict[str, Any] = {
        "type": "capture_summary",
        "capture_id": identifier(payload.get("capture_id")),
    }
    status = payload.get("status")
    if status not in ("completed", "cancelled", "failed"):
        raise ValueError("invalid capture status")
    result["status"] = status
    result["elapsed_seconds"] = number(payload.get("elapsed_seconds"), "elapsed_seconds", 0, 10**9)
    for key in (
        "processed_frames",
        "processed_samples",
        "emitted_observations",
        "sample_discontinuities",
        "omitted_regions",
        "track_capacity_evictions",
        "confirmed_tracks",
        "suppressed_tracks",
        "suppressed_detections",
        "unwritten_final_observations",
    ):
        result[key] = integer(payload.get(key), key, 0, 10**15)
    if type(payload.get("output_incomplete")) is not bool:
        raise ValueError("invalid output health")
    result["output_incomplete"] = payload["output_incomplete"]
    if payload.get("drop_accounting") not in ("host_queue_only", "unavailable"):
        raise ValueError("invalid drop accounting")
    result["drop_accounting"] = payload["drop_accounting"]
    receiver = payload.get("receiver")
    if not isinstance(receiver, dict):
        raise ValueError("invalid receiver counters")
    result["receiver"] = {
        key: integer(receiver.get(key), key, 0, 10**15)
        for key in (
            "received_samples",
            "dropped_samples",
            "invalid_transfers",
            "queue_high_water_blocks",
        )
    }
    amc = payload.get("amc")
    if isinstance(amc, dict) and amc.get("status") in (
        "completed",
        "error",
        "low_quality",
        "no_windows",
        "partial",
        "timeout",
        "cancelled",
    ):
        result["amc"] = {
            "status": amc["status"],
            "stored": integer(amc.get("stored"), "stored", 0, 4),
        }
    return result
