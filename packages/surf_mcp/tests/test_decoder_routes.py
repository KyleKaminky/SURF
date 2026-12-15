"""Exercise decoder selection and the workers' argument validation without a radio."""

from typing import Any
from unittest.mock import patch

import pytest
from surf_mcp.broadcast import BroadcastReceiver
from surf_mcp.decode_probe import DecodeProbe
from surf_mcp.decoder_routes import decoder_catalog, route
from surf_mcp.receiver_readiness import ReceiverSource

BROADCAST: dict[str, Any] = dict(status="ready", applications=["adsb", "ais", "fm-rds", "aprs"])
PROBE = dict(status="ready", engine="rtl_433")
BAND = (433_050_000, 434_790_000)


def test_catalog_reflects_installed_applications_and_fixture_limits() -> None:
    partial = dict(BROADCAST, applications=["fm-rds", "ais"])
    entries = {item["name"]: item for item in decoder_catalog(partial, PROBE)}
    assert set(entries) == {"adsb", "ais", "aprs", "fm-rds", "rtl_433"}
    for name, item in entries.items():
        status = "unavailable" if name in ("adsb", "aprs") else "ready"
        assert item["live_status"] == item["simulated_status"] == status
        assert item["sample_rate_hz"] == 8_000_000
        assert item["required_capability"] == (
            "experimental_decode" if name == "rtl_433" else "broadcast"
        )
    assert entries["fm-rds"]["eligible"]["step_hz"] == 200_000
    assert entries["fm-rds"]["simulated_frequency_hz"] == 97_300_000
    assert entries["ais"]["eligible"]["channel_hz"] == [161_975_000, 162_025_000]
    assert entries["rtl_433"]["simulated_discovery_band_hz"] == list(BAND)
    assert entries["rtl_433"]["channel_bandwidth_hz"] == 40_000
    assert all(item["live_status"] == "unavailable" for item in decoder_catalog({}, {}))


@pytest.mark.parametrize("source", ["simulated", "hackrf-native"])
@pytest.mark.parametrize(
    "peak, name, target",
    [
        (97_225_000, "fm-rds", 97_300_000),
        (144_398_000, "aprs", 144_390_000),
        (161_966_500, "ais", 162_000_000),
        (162_025_000, "ais", 162_000_000),
        (1_089_950_000, "adsb", 1_090_000_000),
    ],
)
def test_broadcast_start_arguments(
    source: ReceiverSource, peak: int, name: str, target: int
) -> None:
    plan = route(peak, target - 100_000, target + 100_000, source, BROADCAST, PROBE)
    assert plan["status"] == "ready" and plan["decoder"] == name
    assert plan["frequency_hz"] == target and plan["tool"] == "start_broadcast"
    assert plan["channel_hz"] == ([161_975_000, 162_025_000] if name == "ais" else [target])
    assert plan["kwargs"] == dict(application=name, frequency_hz=target, source=source)
    with patch.object(BroadcastReceiver, "_start") as start:
        BroadcastReceiver().start_broadcast(**plan["kwargs"])
        assert start.call_args.args[0] == source


@pytest.mark.parametrize("peak", [BAND[0], 433_937_500, BAND[1]])
def test_live_sensor_probe_and_independent_simulated_discovery(peak: int) -> None:
    live = route(peak, *BAND, "hackrf-native", BROADCAST, PROBE)
    assert live["tool"] == "start_decode_probe" and live["channel_hz"] == [peak]
    assert live["kwargs"] == dict(frequency_hz=peak, source="hackrf-native")
    sim = route(peak, *BAND, "simulated", BROADCAST, PROBE)
    assert sim["tool"] == "start_discovery" and sim["decoder"] == "rtl_433"
    assert sim["frequency_hz"] is None and sim["channel_hz"] == []
    assert "independent simulated fixture" in sim["reason"]
    assert sim["kwargs"] == dict(start_freq_hz=BAND[0], end_freq_hz=BAND[1], source="simulated")
    with patch.object(DecodeProbe, "_start") as start:
        probe = DecodeProbe()
        probe.start_decode_probe(**live["kwargs"])
        assert start.call_args.kwargs == dict(frequency_hz=peak)
        probe.start_discovery(**sim["kwargs"])
        assert start.call_args.args[0] == "simulated" and start.call_args.args[2] == 2.0


@pytest.mark.parametrize(
    "peak, low, high",
    [
        (92_600_000, 88_000_000, 108_000_000),  # Halfway between stations.
        (92_485_000, 92_000_000, 92_490_000),  # Station centre outside the band.
        (92_520_000, 92_000_000, 92_510_000),  # Peak outside the band.
        (144_398_001, 144_000_000, 145_000_000),
        (161_975_000, 161_900_000, 162_024_999),  # Only one AIS channel.
        (162_025_000, 161_975_001, 162_100_000),
        (162_000_000, 161_900_000, 162_100_000),  # AIS midpoint is not a channel.
        (162_550_000, 162_000_000, 163_000_000),
        (303_980_000, 303_000_000, 305_000_000),  # No automatic remote diagnostics.
        (434_790_001, 433_000_000, 435_000_000),
        (978_000_000, 977_000_000, 979_000_000),
        (1_090_050_001, 1_089_000_000, 1_091_000_000),
    ],
)
def test_no_automatic_fallback(peak: int, low: int, high: int) -> None:
    plan = route(peak, low, high, "hackrf-native", BROADCAST, PROBE)
    assert plan["status"] == "unsupported" and plan["reason"]
    assert plan["decoder"] is plan["tool"] is None and plan["kwargs"] == {}


@pytest.mark.parametrize("peak", [88_100_000, 107_900_000, 433_920_000])
def test_no_fixture_substitution(peak: int) -> None:
    band = peak - 100_000, peak + 100_000
    assert route(peak, *band, "hackrf-native", BROADCAST, PROBE)["status"] == "ready"
    assert route(peak, *band, "simulated", BROADCAST, PROBE)["status"] == "unsupported"


def test_unavailable_is_distinct_from_unsupported() -> None:
    for plan in [
        route(97_300_000, 97_000_000, 98_000_000, "simulated", {"status": "ready"}, PROBE),
        route(433_900_000, *BAND, "hackrf-native", BROADCAST, {"status": "unavailable"}),
    ]:
        assert plan["status"] == "unavailable" and plan["decoder"] and plan["reason"]
        assert plan["tool"] is None and plan["kwargs"] == {}


@pytest.mark.parametrize(
    "args",
    [
        (True, *BAND, "simulated"),
        (433_900_000, *BAND, "other"),
        (1e8, *BAND, "simulated"),
        (433_900_000, BAND[1], BAND[0], "simulated"),
    ],
)
def test_invalid_arguments(args: tuple[Any, Any, Any, Any]) -> None:
    with pytest.raises(ValueError):
        route(*args, BROADCAST, PROBE)
