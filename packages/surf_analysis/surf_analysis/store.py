from __future__ import annotations

from collections import deque
from dataclasses import asdict
from statistics import median
from typing import Any

from .models import DeviceCluster, RfEvent


class EventStore:
    def __init__(self, max_events: int = 10_000, cluster_tolerance_hz: int = 75_000) -> None:
        self._events: deque[RfEvent] = deque(maxlen=max_events)
        self._cluster_tolerance_hz = cluster_tolerance_hz

    def add_event(self, event: RfEvent) -> None:
        self._events.append(event)

    def events(self) -> list[RfEvent]:
        return list(self._events)

    def recent_events(self, limit: int = 50) -> list[dict[str, Any]]:
        return [asdict(event) for event in list(self._events)[-limit:]]

    def band_summary(self, start_hz: int, end_hz: int) -> dict[str, Any]:
        events = [event for event in self._events if start_hz <= event.frequency_hz <= end_hz]
        if not events:
            return {
                "start_hz": start_hz,
                "end_hz": end_hz,
                "event_count": 0,
                "active_frequencies_hz": [],
                "median_power_db": None,
            }

        return {
            "start_hz": start_hz,
            "end_hz": end_hz,
            "event_count": len(events),
            "active_frequencies_hz": sorted({event.frequency_hz for event in events}),
            "median_power_db": median(event.power_db for event in events),
        }

    def device_clusters(self) -> list[dict[str, Any]]:
        clusters: list[list[RfEvent]] = []

        for event in sorted(self._events, key=lambda item: item.frequency_hz):
            for cluster in clusters:
                center = int(median(existing.frequency_hz for existing in cluster))
                if abs(center - event.frequency_hz) <= self._cluster_tolerance_hz:
                    cluster.append(event)
                    break
            else:
                clusters.append([event])

        return [
            asdict(self._cluster_from_events(index, events))
            for index, events in enumerate(clusters)
        ]

    def _cluster_from_events(self, index: int, events: list[RfEvent]) -> DeviceCluster:
        center_frequency_hz = int(median(event.frequency_hz for event in events))
        modulation = max(
            {event.modulation_guess for event in events},
            key=lambda value: sum(event.modulation_guess == value for event in events),
        )
        confidence = min(0.95, 0.35 + len(events) / 20)
        label = infer_label(center_frequency_hz, modulation)

        return DeviceCluster(
            device_id=f"cluster_{index + 1}",
            label=label,
            center_frequency_hz=center_frequency_hz,
            event_count=len(events),
            first_seen=min(event.timestamp for event in events),
            last_seen=max(event.timestamp for event in events),
            modulation_guess=modulation,
            confidence=round(confidence, 2),
        )


def infer_label(frequency_hz: int, modulation: str) -> str:
    if 433_000_000 <= frequency_hz <= 435_000_000:
        return f"likely_433MHz_{modulation.lower()}_device"
    if 902_000_000 <= frequency_hz <= 928_000_000:
        return f"likely_915MHz_{modulation.lower()}_device"
    return f"unlabeled_{modulation.lower()}_signal"


def summarize_signal_observations(
    events: list[RfEvent],
    cluster_tolerance_hz: int = 75_000,
    gap_seconds: float = 2.0,
) -> list[dict[str, Any]]:
    observations: list[list[RfEvent]] = []

    for event in sorted(events, key=lambda item: (item.frequency_hz, item.timestamp)):
        for observation in observations:
            center = int(median(existing.frequency_hz for existing in observation))
            last_seen = max(existing.timestamp for existing in observation)
            if (
                abs(center - event.frequency_hz) <= cluster_tolerance_hz
                and event.timestamp - last_seen <= gap_seconds
            ):
                observation.append(event)
                break
        else:
            observations.append([event])

    return [
        summarize_observation(index, observation)
        for index, observation in enumerate(
            sorted(observations, key=lambda item: min(event.timestamp for event in item))
        )
    ]


def summarize_observation(index: int, events: list[RfEvent]) -> dict[str, Any]:
    first_seen = min(event.timestamp for event in events)
    last_seen = max(event.timestamp for event in events)
    modulation = max(
        {event.modulation_guess for event in events},
        key=lambda value: sum(event.modulation_guess == value for event in events),
    )

    return {
        "signal_id": f"signal_{index + 1}",
        "center_frequency_hz": int(median(event.frequency_hz for event in events)),
        "first_seen": first_seen,
        "last_seen": last_seen,
        "approx_duration_ms": round(max(0.0, last_seen - first_seen) * 1000, 3),
        "burst_count": len(events),
        "peak_power_db": max(event.power_db for event in events),
        "median_power_db": median(event.power_db for event in events),
        "median_noise_floor_db": median(event.noise_floor_db for event in events),
        "median_bandwidth_hz": int(median(event.bandwidth_hz for event in events)),
        "modulation_guess": modulation,
        "confidence": min(0.95, round(0.35 + len(events) / 20, 2)),
    }
