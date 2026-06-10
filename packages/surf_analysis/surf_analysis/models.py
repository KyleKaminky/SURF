from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

ModulationGuess = Literal["OOK", "FSK", "UNKNOWN"]


@dataclass(frozen=True)
class RfEvent:
    schema_version: str
    frequency_hz: int
    timestamp: float
    power_db: float
    noise_floor_db: float
    bandwidth_hz: int
    burst_detected: bool
    burst_duration_ms: float
    modulation_guess: ModulationGuess
    source: str

    @classmethod
    def from_json(cls, payload: dict[str, Any]) -> RfEvent:
        if payload.get("schema_version") != "surf.rf_event.v1":
            raise ValueError(f"unsupported RF event schema: {payload.get('schema_version')}")
        return cls(**payload)


@dataclass(frozen=True)
class DeviceCluster:
    device_id: str
    label: str
    center_frequency_hz: int
    event_count: int
    first_seen: float
    last_seen: float
    modulation_guess: ModulationGuess
    confidence: float
