"""Small offline US reference list. No receiver, location or observation access."""

from __future__ import annotations

import re
from typing import Any, NamedTuple

from surf_analysis.observations import integer


class _Reference(NamedTuple):
    name: str
    kind: str
    frequencies_hz: range | tuple[int, ...]
    radius_hz: int
    detail: str
    sources: tuple[str, ...]


_FAA = "https://www.faa.gov/air_traffic/technology/equipadsb/capabilities/ins_outs"
_AIS = "https://navcen.uscg.gov/us-vhf-channel-information"
_GOES = "https://www.ospo.noaa.gov/operations/goes/hrit/index.html"

# Radii select nearby entries for the reader. Never use these for signal
# association, bandwidth estimates, capture settings or decoder selection.
_CATALOG = (
    _Reference(
        "US FM broadcast",
        "channel",
        range(88_100_000, 108_000_000, 200_000),
        100_000,
        "US broadcast channels are spaced 200 kHz apart. For an RDS check use the "
        "station channel centre. A spectrum peak may be offset from it.",
        ("https://www.law.cornell.edu/cfr/text/47/73.310",),
    ),
    _Reference(
        "Amateur APRS",
        "channel",
        (144_390_000,),
        12_500,
        "North American APRS tuning for packet radio. Traffic can include telemetry.",
        ("https://www.aprs.org/APRS-docs/",),
    ),
    _Reference(
        "NOAA Weather Radio",
        "channel",
        range(162_400_000, 162_550_001, 25_000),
        12_500,
        "One of seven US weather radio channels. Check the National Weather Service "
        "for local coverage, outages and current warnings.",
        ("https://www.weather.gov/nwr",),
    ),
    _Reference(
        "Maritime AIS 1",
        "channel",
        (161_975_000,),
        12_500,
        "First maritime Automatic Identification System channel.",
        (_AIS,),
    ),
    _Reference(
        "Maritime AIS 2",
        "channel",
        (162_025_000,),
        12_500,
        "Second maritime Automatic Identification System channel.",
        (_AIS,),
    ),
    _Reference(
        "ADS-B 1090 MHz",
        "channel",
        (1_090_000_000,),
        100_000,
        "Aircraft ADS-B and rebroadcast traffic can share this link. "
        "SURF's ADS-B application checks DF17 frames.",
        (_FAA,),
    ),
    _Reference(
        "ADS-B UAT",
        "channel",
        (978_000_000,),
        100_000,
        "The US 978 MHz link also carries flight information broadcasts. "
        "SURF's 1090 MHz application does not decode UAT.",
        (_FAA,),
    ),
    _Reference(
        "304 MHz remote-control example",
        "example",
        (304_000_000,),
        100_000,
        "SURF uses this example tuning for controlled remote tests. "
        "FCC Part 15 describes some intermittent control signals in a much wider range. "
        "There is no dedicated remote channel implied here.",
        ("https://www.law.cornell.edu/cfr/text/47/15.231",),
    ),
    _Reference(
        "rtl_433 default tuning",
        "software_default",
        (433_920_000,),
        100_000,
        "rtl_433 defaults to this frequency. It also lies within the US 70 cm amateur "
        "band. A burst could have several explanations.",
        (
            "https://github.com/merbanan/rtl_433/blob/master/docs/STARTING.md?plain=1",
            "https://www.law.cornell.edu/cfr/text/47/97.301",
        ),
    ),
    _Reference(
        "NOAA POES automatic picture transmission (APT)",
        "retired",
        (137_100_000, 137_500_000, 137_620_000, 137_912_500),
        25_000,
        "Historical frequencies only. NOAA decommissioned NOAA-15, -18 and -19 in 2025. "
        "Other signals can still occur here. For a different weather imagery service, "
        "see GOES HRIT/EMWIN at 1694.1 MHz.",
        (
            "https://noaasis.noaa.gov/NOAASIS/pubs/"
            "Users_Guide-Building_Receive_Stations_March_2009.pdf#page=51",
            "https://www.nesdis.noaa.gov/news/"
            "suspension-of-poes-data-users-after-june-16-2025-and-decommissioning",
            _GOES,
        ),
    ),
    _Reference(
        "GOES HRIT/EMWIN",
        "downlink",
        (1_694_100_000,),
        600_000,
        "NOAA lists a direct satellite broadcast of weather data and imagery. Reception "
        "requires a suitable pointed antenna, low-noise front end and decoding software. "
        "SURF does not reconstruct this imagery.",
        (_GOES,),
    ),
)


def _selected_fcc_id(fcc_id: str, hz: int) -> dict[str, Any]:
    if not isinstance(fcc_id, str) or not re.fullmatch(r"[a-zA-Z0-9-]{4,20}", fcc_id):
        raise ValueError("Expected a short FCC ID using ASCII letters, numbers and hyphens")
    if fcc_id.upper() != "A25-TX028":
        return {"status": "not_in_catalog"}
    return {
        "status": "listed",
        "fcc_id": "A25-TX028",
        "nominal_hz": 304_000_000,
        "offset_hz": hz - 304_000_000,
        "detail": (
            "DawnSun lists TX028-RS and TX028C-S under this ID at 304 MHz. The filing "
            "reports ASK on the TX028-N test unit. Neither model suffix nor button "
            "meaning can be inferred from these specifications."
        ),
        "sources": [
            "https://www.dawn-sun.com/en/AC%20Transmitter.html",
            "https://device.report/m/"
            "bf39d76b53619e4fcfbd06d7db62843920c38ac4d2654171591a2db38e0caeb8.pdf#page=5",
        ],
    }


def frequency_context(frequency_hz: int, fcc_id: str | None = None) -> dict[str, Any]:
    """Look up nearby US reference frequencies offline. No radio or network access.

    Use integer Hz. Only pass fcc_id when the user selects a device for comparison.
    Cite the returned links as external context. No signal or identity is established.
    """
    hz = integer(frequency_hz, "frequency_hz", 1_000_000, 6_000_000_000)
    references = [
        {
            "name": entry.name,
            "kind": entry.kind,
            "nominal_hz": nominal,
            "offset_hz": hz - nominal,
            "lookup_radius_hz": entry.radius_hz,
            "detail": entry.detail,
            "sources": list(entry.sources),
        }
        for entry in _CATALOG
        for nominal in entry.frequencies_hz
        if abs(hz - nominal) <= entry.radius_hz
    ]
    return {
        "evidence_kind": "external_reference",
        "region": "US",
        "catalog_date": "2026-12-14",
        "frequency_hz": hz,
        "references": references,
        "selected_fcc_reference": None if fcc_id is None else _selected_fcc_id(fcc_id, hz),
        "note": (
            "No RF check. Proximity cannot establish a signal, protocol or identity. "
            "An empty list only means this small catalog has no nearby entry."
        ),
    }
