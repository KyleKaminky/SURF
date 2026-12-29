"""Strict metadata boundary for the private modulation worker."""

from __future__ import annotations

import re
from typing import Any

from .amc.taxonomy import family, normalize
from .observations import identifier, integer, number

AMC_SCHEMA = "surf.modulation_evidence.v1"

_FIELDS = set(
    """schema_version observation_id frequency_hz window_start window_duration_ms
channel_bandwidth_hz analysis_sample_rate_hz window_samples modulation family confidence
probabilities model model_version inference_ms windows_evaluated status reason entropy
margin agreement""".split()
)


def validate_evidence(item: Any, model: str) -> dict[str, Any]:
    if not isinstance(item, dict) or set(item) != _FIELDS:
        raise ValueError("invalid modulation evidence fields")
    if item["schema_version"] != AMC_SCHEMA or identifier(item["model"]) != model:
        raise ValueError("unexpected modulation worker")
    integer(item["observation_id"], "observation_id", 1, 10**12)
    integer(item["frequency_hz"], "frequency_hz", 1, 6_010_000_000)
    number(item["window_start"], "window_start", 0, 10**12)
    number(item["window_duration_ms"], "window_duration_ms", 0.00001, 50.00001)
    integer(item["channel_bandwidth_hz"], "channel_bandwidth_hz", 40_000, 40_000)
    number(item["analysis_sample_rate_hz"], "analysis_sample_rate_hz", 125_000, 141_000)
    integer(item["window_samples"], "window_samples", 0, 8192)
    count = integer(item["windows_evaluated"], "windows_evaluated", 0, 32)
    available = item["window_duration_ms"] * item["analysis_sample_rate_hz"] / 1000
    if not count <= item["window_samples"] <= available + 1:
        raise ValueError("impossible window length")
    number(item["inference_ms"], "inference_ms", 0, 60_000)
    for key in ("confidence", "entropy", "margin", "agreement"):
        number(item[key], key, 0, 1)
    status = item["status"]
    if status not in ("classified", "unknown", "insufficient_samples", "low_quality", "error"):
        raise ValueError("invalid inference status")
    probabilities = item["probabilities"]
    if not isinstance(probabilities, dict) or len(probabilities) > 128:
        raise ValueError("invalid probability map")
    for value in probabilities.values():
        number(value, "probability", 0, 1)
    for label in (
        *probabilities,
        item["modulation"],
        item["family"],
        item["model_version"],
        item["reason"],
    ):
        if not isinstance(label, str) or not re.fullmatch(r"[a-zA-Z0-9_.:/+() -]{1,128}", label):
            raise ValueError("invalid modulation label")
    if status in ("classified", "unknown"):
        if not probabilities or not count or abs(sum(probabilities.values()) - 1) > 2e-5:
            raise ValueError("classification without valid probabilities")
        if abs(max(probabilities.values()) - item["confidence"]) > 1e-5:
            raise ValueError("confidence disagrees with probabilities")
        if status == "classified":
            winner = max(probabilities.items(), key=lambda pair: pair[1])[0]
            if normalize(winner) != item["modulation"]:
                raise ValueError("modulation disagrees with the highest score")
    elif probabilities or count or item["confidence"]:
        raise ValueError("unexpected prediction")
    if (status == "classified") == (item["modulation"] == "UNKNOWN"):
        raise ValueError("unexpected classification")
    if item["family"] != family(item["modulation"]):
        raise ValueError("unexpected modulation family")
    return item


def validate_association(track: dict[str, Any], evidence: dict[str, Any]) -> None:
    """Check the capture-local identity, interval and channel against a final track."""
    start = evidence["window_start"]
    end = start + evidence["window_duration_ms"] / 1000
    channel = evidence["frequency_hz"]
    if (
        track["state"] != "ended"
        or track["observation_id"] != evidence["observation_id"]
        or start < track["first_seen"] - 1e-6
        or end > track["last_seen"] + 1e-6
        or not track["frequency_min_hz"] <= channel <= track["frequency_max_hz"]
    ):
        raise ValueError("classification disagrees with observation")
