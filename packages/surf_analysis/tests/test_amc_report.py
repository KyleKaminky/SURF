"""Report packaging and data isolation, independent of the optional inference stack."""

import json

import pytest
from surf_analysis.amc.report import render_report


def test_report_is_standalone_and_preserves_untrusted_summary_as_data() -> None:
    label = '</script><script>alert("test")</script><!--'
    summary = {
        "version": 1,
        "profile": "smoke",
        "seed": 17,
        "models": [],
        "errors": {"fixture": label},
    }
    html = render_report(summary)
    assert html == render_report(summary)
    assert label not in html
    payload = html.split('<script id="benchmark" type="application/json">')[1].split("</script>")[0]
    assert json.loads(payload) == summary
    assert "default-src 'none'" in html
    assert "<script src=" not in html and "<link " not in html
    assert "innerHTML" not in html
    assert "Synthetic evaluation" in html
    for scope in ("operational", "common", "native"):
        assert f'value="{scope}"' in html
    for view in ("scores", "matrix", "snr", "speed", "memory", "curve", "latency", "support"):
        assert f'id="{view}"' in html


def test_report_rejects_non_json_measurements() -> None:
    with pytest.raises(ValueError):
        render_report({"models": [{"cold_ms": float("nan")}]})
