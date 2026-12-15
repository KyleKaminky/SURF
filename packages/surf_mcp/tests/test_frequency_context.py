from __future__ import annotations

import json
from typing import Any

import pytest
from surf_mcp.frequency_context import frequency_context


@pytest.mark.parametrize(
    ("hz", "name", "kind"),
    [
        (88_100_000, "FM", "channel"),
        (107_900_000, "FM", "channel"),
        (144_390_000, "APRS", "channel"),
        (161_975_000, "AIS 1", "channel"),
        (162_025_000, "AIS 2", "channel"),
        (978_000_000, "UAT", "channel"),
        (1_090_000_000, "ADS-B", "channel"),
        (433_920_000, "rtl_433", "software_default"),
        (1_694_100_000, "GOES", "downlink"),
        (137_620_000, "APT", "retired"),
        *((hz, "Weather Radio", "channel") for hz in range(162_400_000, 162_550_001, 25_000)),
    ],
)
def test_offline_reference(hz: int, name: str, kind: str) -> None:
    result = frequency_context(hz)
    assert result["evidence_kind"] == "external_reference"
    assert result["region"] == "US"
    (entry,) = result["references"]
    assert entry["nominal_hz"] == hz and entry["offset_hz"] == 0
    assert entry["kind"] == kind and name in entry["name"]
    assert entry["sources"] and all(url.startswith("https://") for url in entry["sources"])
    if kind == "retired":
        assert "decommissioned" in entry["detail"]


def test_equidistant_channels_and_missing_context() -> None:
    entries = frequency_context(92_600_000)["references"]
    assert [e["nominal_hz"] for e in entries] == [92_500_000, 92_700_000]
    assert [e["offset_hz"] for e in entries] == [100_000, -100_000]
    assert frequency_context(162_000_000)["references"] == []
    assert frequency_context(162_562_501)["references"] == []
    assert frequency_context(87_900_000)["references"] == []


def test_fcc_reference_requires_explicit_id_and_stays_separate() -> None:
    result = frequency_context(303_980_000)
    assert "TX028" not in json.dumps(result)
    assert result["selected_fcc_reference"] is None
    assert result["references"][0]["offset_hz"] == -20_000
    selected = frequency_context(303_980_000, "a25-tx028")
    assert result["references"] == selected["references"]
    assert selected["selected_fcc_reference"]["fcc_id"] == "A25-TX028"
    distant = frequency_context(433_920_000, "A25-TX028")
    assert distant["selected_fcc_reference"]["offset_hz"] == 129_920_000
    assert "TX028" not in json.dumps(distant["references"])
    assert frequency_context(304_000_000, "OTHER")["selected_fcc_reference"] == {
        "status": "not_in_catalog"
    }


@pytest.mark.parametrize("hz", [True, -1, 6_000_000_001, 97.3, "304000000"])
def test_invalid_frequency(hz: Any) -> None:
    with pytest.raises(ValueError, match="frequency_hz"):
        frequency_context(hz)


@pytest.mark.parametrize("fcc_id", [3, "", "../foo", "x" * 999, "<script>"])
def test_invalid_id(fcc_id: Any) -> None:
    with pytest.raises(ValueError, match="FCC ID"):
        frequency_context(304_000_000, fcc_id)
