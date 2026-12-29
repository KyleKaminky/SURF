"""Offline tests of the bounded private handoff and observation metadata."""

import io
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from surf_analysis.amc import ClassificationResult, Config, worker
from surf_analysis.amc_evidence import validate_evidence
from surf_analysis.observation_store import ObservationRepository
from surf_mcp import modulation
from surf_mcp.collector import collect


def settings() -> dict[str, Any]:
    return dict(
        center_freq_hz=304_500_000,
        sample_rate_hz=2_000_000,
        fft_size=2048,
        burst_threshold_db=18,
        dc_suppression_bins=5,
        observation_min_detections=3,
        observation_confirm_snr_db=30,
    )


def frame(index: int, **changes: Any) -> bytes:
    header = {
        "observation_id": index,
        "frequency_hz": 304_445_313,
        "window_start": 100.1,
        "window_duration_ms": 5.0,
        "channel_bandwidth_hz": 40_000,
        "analysis_sample_rate_hz": 125_000.0,
        "window_samples": 128,
        "damaged": False,
        **changes,
    }
    return json.dumps(header).encode() + b"\n" + bytes(8 * int(header["window_samples"]))


def test_worker_reuses_one_classifier_and_never_serializes_exceptions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = Config(enabled=True)
    calls = []

    def predict(iq: object, rate: float) -> ClassificationResult:
        assert rate == 125_000
        calls.append("predict")
        if calls.count("predict") == 2:
            raise RuntimeError("private diagnostic")
        return ClassificationResult(
            config.model, "v1", "classified", "accepted", "QPSK", "PSK", 1, {"QPSK": 1}, 1
        )

    def create(_: Config) -> SimpleNamespace:
        calls.append("create")
        return SimpleNamespace(predict=predict, unload=lambda: calls.append("unload"))

    monkeypatch.setattr(worker, "create_classifier", create)
    monkeypatch.setitem(sys.modules, "numpy", SimpleNamespace(frombuffer=lambda *a, **k: None))
    data = (
        frame(1)
        + frame(2, damaged=True, window_samples=0)
        + frame(3, window_samples=0)
        + frame(4)
        + b"{}\n"
    )
    rows = worker.classify(io.BytesIO(data), config)
    assert [r["status"] for r in rows] == [
        "classified",
        "low_quality",
        "insufficient_samples",
        "error",
    ]
    assert calls == ["create", "predict", "predict", "unload"]
    assert "private" not in json.dumps(rows)
    assert all(validate_evidence(r, config.model) for r in rows)


@pytest.mark.parametrize(
    "data",
    [
        frame(1)[:-1],
        frame(1) * 5,
        frame(1, window_samples=8193),
        frame(1, iq=[1, 2], damaged=True) + b"{}\n",
    ],
)
def test_invalid_or_unfinished_worker_input_is_rejected(data: bytes) -> None:
    with pytest.raises(ValueError):
        worker.classify(io.BytesIO(data), Config(enabled=True))


@pytest.fixture
def enabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "amc.toml"
    path.write_text('[modulation]\nenabled=true\nmodel="cvnet_real"\n')
    monkeypatch.setenv("SURF_AMC_CONFIG", str(path))
    monkeypatch.setenv("SURF_AMC_CACHE", str(tmp_path / "empty"))


def test_simulated_receiver_missing_weights(tmp_path: Path, enabled: None) -> None:
    binary = Path(
        os.environ.get(
            "SURF_RF_TEST_BINARY", Path(__file__).resolve().parents[3] / "target/release/surf-rf"
        )
    )
    if not binary.is_file():
        pytest.skip("build surf-rf --release for the Rust-to-worker test")
    repo = ObservationRepository(tmp_path / "observations.db")
    result = collect(repo, binary, "simulated", settings(), 0.3)
    assert result["status"] == "completed"
    assert result["sample_flow_verified"]
    summary = result["summary"]["amc"]
    assert summary["status"] == "error"
    rows = ObservationRepository(repo.path).recent(limit=200)["observations"]
    enriched = [r for r in rows if "amc" in r]
    assert 1 <= len(enriched) == summary["stored"] <= 4
    assert all(r["modulation_guess"] == "UNKNOWN" for r in rows)
    for row in enriched:
        evidence = row["amc"]
        assert evidence["observation_id"] == row["observation_id"]
        assert evidence["model"] == "cvnet_real"
        assert evidence["reason"] in ("missing_weights", "inference_unavailable", "short_input")
        assert evidence["modulation"] == "UNKNOWN"
        assert row["source"] == "simulated"
    assert not (tmp_path / "empty").exists()


@pytest.mark.parametrize("mode", ["timeout", "oversize", "stop", "gap", "failure"])
def test_worker_failure_is_isolated_and_reaped(
    mode: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enabled: None
) -> None:
    repo = ObservationRepository(tmp_path / "observations.db")
    run_id = repo.start_capture("simulated", settings(), 1)
    popen = subprocess.Popen

    def launch(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        script = {
            "failure": "raise SystemExit(1)",
            "oversize": "print('a'*70000)",
        }.get(mode, "import time; time.sleep(10)")
        return popen([sys.executable, "-c", script], **kwargs)

    monkeypatch.setattr(subprocess, "Popen", launch)
    monkeypatch.setattr(modulation, "RESULT_TIMEOUT", 0.5)
    assert not modulation.ModulationWorker(False).requested
    task = modulation.ModulationWorker(True)
    stop = threading.Event()
    if mode == "stop":
        stop.set()
    summary = dict(
        sample_discontinuities=int(mode == "gap"),
        receiver=dict(dropped_samples=0, invalid_transfers=0),
    )
    started = time.monotonic()
    task.finish(repo, run_id, "completed", summary, stop)
    assert time.monotonic() - started < 2
    assert task.process is not None and task.process.poll() is not None
    status = {"timeout": "timeout", "gap": "low_quality", "stop": "cancelled"}.get(mode, "error")
    assert summary["amc"] == {"status": status, "stored": 0}
