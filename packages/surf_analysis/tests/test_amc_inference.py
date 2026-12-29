"""Run with the AMC extra. Routine tests do not download or import Torch."""

import json
import os
from dataclasses import replace

import pytest
from surf_analysis.amc import Config, ModulationClassifier, create_classifier

np = pytest.importorskip("numpy")
pytest.importorskip("scipy")
pytest.importorskip("psutil")
from surf_analysis.amc import benchmark, cli, synthetic  # noqa: E402
from surf_analysis.amc.base import WindowClassifier, reduce_rate  # noqa: E402
from surf_analysis.amc.registry import MODELS  # noqa: E402


class Mock(WindowClassifier):
    version = "test-v1"
    window_size = 128
    labels = ("QAM16", "QPSK")
    threshold = 0.75
    artifacts = ()
    loaded = False

    def load(self):
        self.loaded = True

    def unload(self):
        self.loaded = False

    def format_windows(self, windows):
        return windows

    def probabilities(self, batch):
        score = np.where(batch[:, 0].real > 0, 0.95, 0.15)
        return np.stack([score, 1 - score], axis=1)


@pytest.fixture
def model(monkeypatch):
    monkeypatch.setitem(MODELS, "mock", Mock)
    cfg = Config(enabled=True, model="mock", max_windows=4, batch_size=2)
    return create_classifier(cfg)


def signal(*signs):
    return np.concatenate([np.arange(1, 129) * sign * (1 + 0.2j) for sign in signs])


def test_interface_switch_and_normalization(monkeypatch, tmp_path, model):
    assert isinstance(model, ModulationClassifier)
    assert model.supported_classes() == ["16QAM", "QPSK"]
    assert not model.loaded
    x = signal(1, 1, 1, 1, 1)
    r = model.predict(x, 10_000)
    assert model.loaded and r.windows_evaluated == 4
    assert r.status == "classified" and r.modulation == "16QAM" and r.family == "QAM"
    assert r.probabilities["QAM16"] == pytest.approx(0.95)
    model.unload()
    assert not model.loaded
    monkeypatch.setenv("SURF_AMC_CACHE", str(tmp_path))
    for name, cls in MODELS.items():
        if name == "mock":
            continue
        other = create_classifier(replace(model.config, model=name))
        assert isinstance(other, cls)
        assert other.weights is None
        assert other.predict(signal(*([1] * 8)), 125000).reason == "missing_weights"
        assert other.weights is None


def test_probability_aggregation_and_abstention(model):
    r = model.predict(signal(1, -1, 1, -1), 125000)
    assert r.probabilities == pytest.approx({"QAM16": 0.55, "QPSK": 0.45})
    assert r.windows_evaluated == 4 and r.agreement == 0.5
    assert r.margin == pytest.approx(0.1)
    assert r.status == "unknown" and r.modulation == "UNKNOWN" and r.entropy > 0.98
    for change, reason in [
        ({"max_entropy": 0.8}, "high_entropy"),
        ({"min_margin": 0.2}, "small_margin"),
        ({"min_agreement": 0.8}, "disagreement"),
    ]:
        config = replace(
            model.config, confidence_threshold=0.1, max_entropy=1, min_margin=0, min_agreement=0
        )
        model.config = replace(config, **change)
        assert model.predict(signal(1, -1), 125000).reason == reason


@pytest.mark.parametrize(
    ("samples", "rate", "bandwidth", "status"),
    [
        (np.arange(128), 1, None, "error"),
        (np.ones((1, 128), complex), 1, None, "error"),
        (signal(1), 0, None, "error"),
        (signal(1), 10, 12, "error"),
        (signal(1), float("nan"), None, "error"),
        (signal(1), 10, float("nan"), "error"),
        (np.ones(127, complex), 100, None, "insufficient_samples"),
        (np.ones(128, complex), 1, None, "low_quality"),
        (np.full(128, complex(np.nan)), 1, None, "low_quality"),
    ],
)
def test_input_validation(model, samples, rate, bandwidth, status):
    assert model.predict(samples, rate, bandwidth).status == status
    assert not model.loaded


def test_disabled_and_failures(model, monkeypatch):
    model.config = replace(model.config, enabled=False)
    assert model.predict(signal(1), 1).status == "disabled" and not model.loaded
    model.config = replace(model.config, enabled=True)

    def fail(batch):
        raise ValueError("private sample contents")

    monkeypatch.setattr(model, "probabilities", fail)
    result = model.predict(signal(1), 125000)
    assert result.status == "error" and "private" not in json.dumps(result.to_dict())
    for invalid in ([[1.0, 1.0]], [[np.nan, 0.0]], [[0.2]], [[1.0, -1.0]]):
        monkeypatch.setattr(model, "probabilities", lambda _, values=invalid: np.array(values))
        assert model.predict(signal(1), 125000).reason == "invalid_output"


def test_rate_reduction_and_training_specific_scaling():
    t = np.arange(8192)
    tone = np.exp(2j * np.pi * 0.01 * t)
    out = reduce_rate(tone + np.exp(2j * np.pi * 0.35 * t), 8000, 2000)
    assert len(out) == 2048 and np.max(abs(out[32:-32] - tone[::4][32:-32])) < 0.01
    real = MODELS["cvnet_real"](Config(enabled=True))
    assert real.predict(tone[:1024], 48_000, 1000).reason == "short_after_resampling"
    x = real.format_windows((tone[:1024] + 0.5j)[None])
    assert x.shape == (1, 2, 1024)
    assert np.allclose(x.mean(axis=2), 0, atol=1e-6) and np.allclose(x.std(axis=2, ddof=1), 1)
    spectrum = MODELS["spectrumfm"](Config(enabled=True, model="spectrumfm"))
    y = spectrum.format_windows((tone[:128] + 0.5j)[None])
    assert y.shape == (1, 128, 2) and np.mean(y * y) == pytest.approx(1)
    assert y[:, :, 1].mean() > 0.1


def test_synthetic_independent_of_iteration_order_and_finite():
    labels = set(synthetic.OPERATIONAL)
    for name, cls in MODELS.items():
        labels.update(cls(Config(model=name)).supported_classes())
    for label in labels:
        x = synthetic.generate(label, 10, 1, 7, 2048)
        assert x.shape == (2048,) and np.isfinite(x).all() and x.dtype == np.complex64
        assert not np.array_equal(x, synthetic.generate(label, 10, 2, 7, 2048))
        assert np.array_equal(x, synthetic.generate(label, 10, 1, 7, 2048))
    for order in [16, 32, 64, 128, 256]:
        assert len(np.unique(synthetic.constellation(f"{order}QAM"))) == order


def test_benchmark_resume_reuse_and_export(model, tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark, "environment", lambda: {"cpu": "mock"})
    plan = benchmark.plan(model.config, "smoke", 8)
    path = tmp_path / (benchmark.key(plan) + ".json")
    monkeypatch.setattr(benchmark, "rss_peak", lambda: 1.0)
    benchmark.execute(plan, path)
    first = benchmark.run_model(plan, tmp_path, False)
    part = tmp_path / path.stem
    part.mkdir()
    benchmark.save(part / "0_15.json", first["cases"])
    monkeypatch.setattr(benchmark, "case", lambda *a: pytest.fail("recomputed complete case"))
    benchmark.execute(plan, path)
    cached = benchmark.completed_runs(tmp_path, ["mock"], "smoke", 8)
    assert first["cases"] == cached[0]["cases"]
    assert benchmark.completed_runs(tmp_path, ["mock"], "smoke", 9) == []
    assert benchmark.key(plan) != benchmark.key({**plan, "seed": 98})
    assert [b["batch_size"] for b in first["batches"]] == [1, 8, 32]
    comparison = benchmark.compare(cached, {}, "smoke", 8)
    summary = comparison["models"][0]["comparisons"]
    assert summary["native"]["count"] == summary["common"]["count"] == 1
    assert summary["operational"]["count"] == 4
    cli.export(tmp_path, comparison, cached)
    assert "probabilities" in (tmp_path / "cases.csv").read_text()
    assert "mock" in (tmp_path / "report.html").read_text()
    assert "model_version" in (tmp_path / "comparison.csv").read_text()
    assert json.loads((tmp_path / "results.json").read_text())["models"][0]["model"] == "mock"


@pytest.mark.skipif(
    os.environ.get("SURF_AMC_TEST_WEIGHTS") != "1",
    reason="requires locally cached pretrained AMC checkpoints",
)
@pytest.mark.parametrize(
    ("name", "indices", "scores"),
    [
        ("cvnet_real", [17, 2, 17, 17], [0.39623362, 0.79764712, 0.15099306, 0.07842842]),
        ("cvnet_rf", [17, 17, 18, 17], [0.33153906, 0.95092309, 0.12082173, 0.06866561]),
        ("spectrumfm", [2, 8, 2, 2], [0.33431992, 0.83723563, 0.37273014, 0.32599252]),
    ],
)
def test_pinned_cpu_forward_matches_upstream(name, indices, scores):
    # Reference outputs from upstream eval-mode networks, including unmerged LoRA.
    # This checks computation, not whether these (sometimes partial) bursts were recognized.
    model = MODELS[name](Config(enabled=True, model=name))
    windows = np.stack(
        [
            synthetic.generate(label, 20, 1, 7, 4096)[: model.window_size]
            for label in ("BPSK", "OOK", "NOISE", "16QAM")
        ]
    )
    model.load()
    try:
        probabilities = model.probabilities(model.format_windows(windows))
        assert probabilities.argmax(axis=1).tolist() == indices
        np.testing.assert_allclose(probabilities.max(axis=1), scores, atol=1e-4)
    finally:
        model.unload()


def test_v1_generator_overlaps_and_paired_diagnostics():
    assert np.array_equal(synthetic.constellation("4ASK"), synthetic.constellation("4PAM"))
    assert np.array_equal(
        synthetic.waveform("AM-DSB-WC", 1024, 8, np.random.default_rng(8)),
        synthetic.waveform("AM-DSB", 1024, 8, np.random.default_rng(8)),
    )
    for label in ("BPSK", "QPSK", "8PSK", "16QAM", "64QAM"):
        args = (label, 20, 0, 20261223, 8192)
        x, sps, offset = synthetic.generate_with_offsets(*args)
        assert np.array_equal(x, synthetic.generate(*args))
        assert sps in (4, 6, 8, 10, 12) and abs(offset) <= 0.005
