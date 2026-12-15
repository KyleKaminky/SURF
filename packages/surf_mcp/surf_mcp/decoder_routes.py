"""Plan one independent follow-up capture. A frequency match is not a decode."""

from typing import Any, NamedTuple

from surf_analysis.observations import integer

from .broadcast import FIXED_FREQUENCIES, RATE
from .receiver_readiness import ReceiverSource


class _Broadcast(NamedTuple):
    channels_hz: range | tuple[int, ...]
    max_offset_hz: int
    channel_bandwidth_hz: int | None


# Offsets are conservative routing limits. Bandwidths are nominal filter spans
# per channel in the Rust workers. The DF17 worker uses the full input stream.
_FM = range(88_100_000, 108_000_000, 200_000)
_FM_FIXTURE = 97_300_000
_BROADCASTS = {
    "fm-rds": _Broadcast(_FM, 75_000, 198_000),
    "aprs": _Broadcast((FIXED_FREQUENCIES["aprs"],), 8_000, 16_000),
    "ais": _Broadcast((161_975_000, 162_025_000), 8_500, 17_000),
    "adsb": _Broadcast((FIXED_FREQUENCIES["adsb"],), 50_000, None),
}
SENSOR_BAND = (433_050_000, 434_790_000)


def _available(name: str, broadcast: dict[str, Any], experimental_decode: dict[str, Any]) -> bool:
    if name == "rtl_433":
        return (
            experimental_decode.get("status") == "ready"
            and experimental_decode.get("engine") == name
        )
    apps = broadcast.get("applications")
    return broadcast.get("status") == "ready" and isinstance(apps, list) and name in apps


def decoder_catalog(
    broadcast: dict[str, Any], experimental_decode: dict[str, Any]
) -> list[dict[str, Any]]:
    """Describe automatic routes and worker availability, independent of receiver health."""
    catalog: list[dict[str, Any]] = []
    for name, spec in _BROADCASTS.items():
        eligible = (
            dict(first_hz=_FM[0], last_hz=_FM[-1], step_hz=_FM.step)
            if name == "fm-rds"
            else dict(channel_hz=list(spec.channels_hz))
        )
        catalog.append(
            dict(
                name=name,
                required_capability="broadcast",
                eligible=eligible,
                max_offset_hz=spec.max_offset_hz,
                channel_bandwidth_hz=spec.channel_bandwidth_hz,
                simulated_frequency_hz=FIXED_FREQUENCIES.get(name, _FM_FIXTURE),
            )
        )
    catalog.append(
        dict(
            name="rtl_433",
            required_capability="experimental_decode",
            eligible=dict(start_freq_hz=SENSOR_BAND[0], end_freq_hz=SENSOR_BAND[1]),
            channel_bandwidth_hz=40_000,
            simulated_discovery_band_hz=list(SENSOR_BAND),
        )
    )
    for entry in catalog:
        status = (
            "ready" if _available(entry["name"], broadcast, experimental_decode) else "unavailable"
        )
        entry.update(sample_rate_hz=RATE, live_status=status, simulated_status=status)
    return catalog


def _skip(reason: str) -> dict[str, Any]:
    return dict(
        status="unsupported",
        reason=reason,
        decoder=None,
        tool=None,
        frequency_hz=None,
        channel_hz=[],
        kwargs={},
    )


def route(
    frequency_hz: int,
    start_freq_hz: int,
    end_freq_hz: int,
    source: ReceiverSource,
    broadcast: dict[str, Any],
    experimental_decode: dict[str, Any],
) -> dict[str, Any]:
    """Return tool arguments only for in-band targets with an available worker.

    Bounds apply to decoder channel centres, independent of the worker's LO offset.
    The caller budgets live duration. Simulations use the worker's fixed duration.
    """
    low = integer(start_freq_hz, "start_freq_hz", 1_000_000, 6_000_000_000)
    high = integer(end_freq_hz, "end_freq_hz", low + 1, 6_000_000_000)
    peak = integer(frequency_hz, "frequency_hz", 1_000_000, 6_000_000_000)
    if source not in ("simulated", "hackrf-native"):
        raise ValueError("Unknown decoder source")
    if not low <= peak <= high:
        return _skip("The measured peak falls outside the requested band.")

    target: int | None
    kwargs: dict[str, Any] = {"source": source}
    if SENSOR_BAND[0] <= peak <= SENSOR_BAND[1]:
        name = "rtl_433"
        if source == "simulated":
            if (low, high) != SENSOR_BAND:
                return _skip("Simulated discovery requires exactly 433.05–434.79 MHz.")
            tool, target, channels = "start_discovery", None, []
            kwargs.update(start_freq_hz=low, end_freq_hz=high)
        else:
            tool, target, channels = "start_decode_probe", peak, [peak]
            kwargs.update(frequency_hz=target)
    else:
        for name, spec in _BROADCASTS.items():
            nearest = min(spec.channels_hz, key=lambda hz: abs(hz - peak))
            if abs(nearest - peak) <= spec.max_offset_hz:
                channels = [nearest] if name == "fm-rds" else list(spec.channels_hz)
                break
        else:
            return _skip("No supported decoder aligns with this peak.")
        if not all(low <= hz <= high for hz in channels):
            return _skip(f"The requested band must include all {name} channel centres.")
        if source == "simulated" and name == "fm-rds" and nearest != _FM_FIXTURE:
            return _skip("Simulated FM RDS requires the 97.3 MHz channel.")
        tool, target = "start_broadcast", FIXED_FREQUENCIES.get(name, nearest)
        kwargs.update(application=name, frequency_hz=target)

    available = _available(name, broadcast, experimental_decode)
    if not available:
        reason = f"The {name} decoder is unavailable. Check receiver capabilities."
    elif source == "simulated":
        reason = "An independent simulated fixture cannot identify the surveyed signal."
    else:
        reason = "Frequency suggests a new capture only. It cannot identify the surveyed signal."
    return dict(
        status="ready" if available else "unavailable",
        decoder=name,
        reason=reason,
        tool=tool if available else None,
        kwargs=kwargs if available else {},
        frequency_hz=target,
        channel_hz=channels,
    )
