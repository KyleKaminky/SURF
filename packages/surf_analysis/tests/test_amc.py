"""Contract, rejection metrics and downloads require no RF hardware or model runtime."""

import hashlib
import io
import sys
from pathlib import Path

import pytest
from surf_analysis.amc import Config, weights
from surf_analysis.amc.metrics import summarize
from surf_analysis.amc.taxonomy import family, normalize


def test_switch_config_and_model_overrides(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("SURF_AMC_CONFIG", raising=False)
    assert not Config.from_env().enabled
    config = tmp_path / "settings.toml"
    config.write_text("""[modulation]
enabled = true
model = "cvnet_real"
confidence_threshold = 0.91
[modulation.models.spectrumfm]
confidence_threshold = 0.96
batch_size = 1
""")
    monkeypatch.setenv("SURF_AMC_CONFIG", str(config))
    assert Config.from_env().model == "cvnet_real"
    assert Config.from_env().confidence_threshold == 0.91
    assert Config.from_env("spectrumfm").confidence_threshold == 0.96
    assert Config.from_env("spectrumfm").batch_size == 1


@pytest.mark.parametrize(
    "settings",
    [
        {"max_windows": 0},
        {"max_windows": True},
        {"batch_size": 33},
        {"enabled": 1},
        {"min_interval_seconds": -1},
        {"min_margin": float("nan")},
        {"max_entropy": 1.1},
        {"min_agreement": -1},
        {"confidence_threshold": float("inf")},
        {"model": "../unsafe"},
        {"backend": "cuda"},
    ],
)
def test_invalid_settings(settings) -> None:
    with pytest.raises(ValueError):
        Config(**settings)


@pytest.mark.parametrize(
    ("raw", "label", "group"),
    [
        ("WBFM", "WBFM", "FM"),
        ("QAM16", "16QAM", "QAM"),
        ("AM-SSB-SC", "AM-SSB-SC", "AM"),
        ("GFSK", "GFSK", "FSK"),
        ("GMSK", "GMSK", "FSK"),
        ("MSK", "MSK", "FSK"),
        ("BPSK", "BPSK", "PSK"),
        ("oqpsk", "OQPSK", "PSK"),
        ("8PSK", "8PSK", "PSK"),
        ("APSK32", "32APSK", "APSK"),
        ("OOK", "OOK", "ASK"),
        ("4ASK", "4ASK", "ASK"),
        ("PAM4", "4PAM", "PAM"),
        ("OFDM", "OFDM", "OFDM"),
        ("unmapped", "UNMAPPED", "UNKNOWN"),
    ],
)
def test_taxonomy(raw, label, group):
    assert normalize(raw) == label
    assert family(label) == group


def test_cache_requires_hash_and_length(monkeypatch, tmp_path):
    monkeypatch.setenv("SURF_AMC_CACHE", str(tmp_path))
    original = b"three"
    artifact = weights.Artifact("https://example.invalid", 5, hashlib.sha256(original).hexdigest())
    monkeypatch.setattr(weights, "urlopen", lambda *a, **kw: io.BytesIO(original + b"!"))
    with pytest.raises(ValueError):
        artifact.download()
    assert not list(tmp_path.iterdir())
    monkeypatch.setattr(weights, "urlopen", lambda *a, **kw: io.BytesIO(original))
    artifact.download()
    assert artifact.read() == original
    artifact.path.write_bytes(b"other")
    with pytest.raises(ValueError):
        artifact.read()
    artifact.download()
    assert artifact.read() == original


def test_rejection_does_not_reward_model_errors_or_unsupported_top3():
    def row(label, score, accept):
        return dict(
            truth=label,
            modulation="16QAM" if accept else "UNKNOWN",
            status="classified" if accept else "unknown",
            confidence=score,
            probabilities={"QAM16": score, "QPSK": 1 - score},
            snr=10 if label != "NOISE" else None,
            gates=dict.fromkeys(["score", "entropy", "margin", "agreement"], accept),
        )

    rows = [
        row("16QAM", 0.9, True),
        row("QPSK", 0.6, False),
        row("NOISE", 0.7, False),
        row("OFDM", 0.95, True),
    ]
    summary = summarize(rows, {"16QAM", "QPSK"})
    assert summary["accuracy"] == summary["coverage"] == summary["selective_accuracy"] == 0.5
    assert summary["balanced_accuracy"] == 0.5
    assert summary["always_unknown_accuracy"] == 0.5
    assert summary["macro_f1"] == pytest.approx((2 / 3 + 0 + 0.5) / 3)
    assert summary["top3"] == 1 and summary["raw_accuracy"] == 0.5
    assert summary["unknown_recall"] == summary["false_accept_rate"] == 0.5
    assert summary["ece"] == pytest.approx(0.35)
    assert summary["snr"] == [{"db": 10, "accuracy": 1 / 3}]
    assert summary["curve"][-1] == {"threshold": 0, "accuracy": 0.25, "coverage": 1}
    assert summary["confusion"]["UNKNOWN"] == {"16QAM": 1, "UNKNOWN": 1}
    rows[2]["status"] = "error"
    with pytest.raises(ValueError):
        summarize(rows, {"16QAM", "QPSK"})
    assert summarize([], set()) == {"count": 0}


def test_import_public_contract_does_not_require_inference_runtime() -> None:
    import subprocess

    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, surf_analysis.amc;"
            " assert not {'torch','numpy','scipy'}.intersection(sys.modules)",
        ],
        check=True,
    )


def test_waveform_overlap_does_not_relabel_exact_or_reward_abstention():
    def case(truth, decision):
        return dict(
            truth=truth,
            modulation=decision,
            status="unknown" if decision == "UNKNOWN" else "classified",
            confidence=0.9,
            probabilities={"CPFSK": 0.9, "QPSK": 0.1},
            snr=20,
            gates=dict.fromkeys(["score", "entropy", "margin", "agreement"], True),
        )

    rows = [
        case("MSK", "CPFSK"),
        case("MSK", "UNKNOWN"),
        case("QPSK", "CPFSK"),
        case("CPFSK", "CPFSK"),
        case("CHIRP", "UNKNOWN"),
    ]
    s = summarize(rows, {"CPFSK", "QPSK"}, overlaps={"MSK": "CPFSK", "QPSK": "CPFSK"})
    assert s["selective_accuracy"] == 1 / 3 and s["accepted_family_accuracy"] == 2 / 3
    assert s["accepted_known"] == 2 and s["accepted_unsupported"] == 1
    assert s["overlap_cases"] == 2 and s["overlap_hits"] == 1
    assert s["overlap_pairs"] == {"MSK": "CPFSK"}
    assert s["overlap_selective_accuracy"] == 2 / 3
    assert s["accuracy"] == s["overlap_accuracy"] == 3 / 5
    assert s["always_unknown_accuracy"] == 3 / 5 and s["overlap_always_unknown_accuracy"] == 1 / 5
    assert rows[0]["truth"] == "MSK" and s["confusion"]["UNKNOWN"]["CPFSK"] == 1
    rejected = summarize([rows[1]], {"CPFSK"}, overlaps={"MSK": "CPFSK"})
    assert rejected["overlap_accuracy"] == 0
    assert rejected["overlap_selective_accuracy"] is rejected["accepted_family_accuracy"] is None
