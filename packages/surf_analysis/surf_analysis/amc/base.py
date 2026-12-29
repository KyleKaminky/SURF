"""Common validation, window sampling and uncalibrated decision policy."""

from __future__ import annotations

import math
from abc import abstractmethod
from fractions import Fraction
from time import perf_counter
from typing import TYPE_CHECKING, Any, TypeAlias

from . import ClassificationResult, Config, ModulationClassifier, Status
from .taxonomy import family, normalize
from .weights import Artifact

if TYPE_CHECKING:
    from numpy.typing import NDArray

    Array: TypeAlias = NDArray[Any]
else:
    Array = Any


def reduce_rate(iq: Array, rate: float, target: float) -> Array:
    """Anti-alias before downsampling. Limit the filter size for arbitrary rates."""
    if target >= rate:
        return iq
    import numpy as np
    from scipy.signal import resample_poly

    ratio = Fraction(target / rate).limit_denominator(256)
    if not ratio.numerator:
        raise ValueError("rate ratio too small")
    return np.asarray(resample_poly(iq, ratio.numerator, ratio.denominator))


class WindowClassifier(ModulationClassifier):
    version: str
    labels: tuple[str, ...]
    artifacts: tuple[Artifact, ...]
    window_size: int
    threshold: float
    parameters: int = 0

    def __init__(self, config: Config):
        self.config = config
        self.preprocessing_ms = self.model_ms = 0.0

    def supported_classes(self) -> list[str]:
        return [normalize(label) for label in self.labels]

    def resample(self, iq: Array, rate: float, bandwidth: float | None) -> Array:
        return iq

    @abstractmethod
    def format_windows(self, windows: Array) -> Array: ...

    @abstractmethod
    def probabilities(self, batch: Array) -> Array:
        """Return (windows, classes) scores, one distribution per input window."""

    def predict(
        self, iq: Array, sample_rate_hz: float, bandwidth_hz: float | None = None
    ) -> ClassificationResult:
        start = perf_counter()
        self.preprocessing_ms = self.model_ms = 0.0

        def result(status: Status, reason: str, **fields: Any) -> ClassificationResult:
            return ClassificationResult(
                self.config.model,
                self.version,
                status,
                reason,
                inference_ms=1000 * (perf_counter() - start),
                **fields,
            )

        cfg = self.config
        if not cfg.enabled:
            return result("disabled", "disabled")
        try:
            import numpy as np

            if (
                not isinstance(iq, np.ndarray)
                or iq.ndim != 1
                or not np.iscomplexobj(iq)
                or iq.size > 1_048_576
                or not math.isfinite(sample_rate_hz)
                or sample_rate_hz <= 0
                or (bandwidth_hz is not None and not 0 < bandwidth_hz <= sample_rate_hz)
            ):
                return result("error", "invalid_input")
            if iq.size < self.window_size:
                return result("insufficient_samples", "short_input")
            if not np.isfinite(iq).all():
                return result("low_quality", "nonfinite_samples")
            iq = self.resample(iq.astype(np.complex64, copy=False), sample_rate_hz, bandwidth_hz)
            n = min(cfg.max_windows, iq.size // self.window_size)
            if not n:
                return result("insufficient_samples", "short_after_resampling")
            starts = np.linspace(0, iq.size - self.window_size, n, dtype=int)
            windows = np.stack([iq[s : s + self.window_size] for s in starts])
            windows = windows[windows.var(axis=1) > 1e-14]
            if not len(windows):
                return result("low_quality", "no_variation")
            formatted = self.format_windows(windows)
            self.preprocessing_ms = 1000 * (perf_counter() - start)
            self.load()
            forward = perf_counter()
            probs = np.concatenate(
                [
                    self.probabilities(formatted[i : i + cfg.batch_size])
                    for i in range(0, len(windows), cfg.batch_size)
                ]
            ).astype(float)
            self.model_ms = 1000 * (perf_counter() - forward)
            if (
                probs.shape != (len(windows), len(self.labels))
                or not np.isfinite(probs).all()
                or (probs < 0).any()
                or (probs > 1).any()
                or not np.allclose(probs.sum(axis=1), 1, atol=1e-5)
            ):
                return result("error", "invalid_output")
            mean = probs.mean(axis=0)
            best, second = np.argsort(-mean, kind="stable")[:2]
            score = float(mean[best])
            margin = score - float(mean[second])
            entropy = float(-np.sum(mean * np.log(mean.clip(1e-30))) / math.log(len(mean)))
            agreement = float(np.mean(probs.argmax(axis=1) == best))
            cutoff = (
                self.threshold if cfg.confidence_threshold is None else cfg.confidence_threshold
            )
            reason = next(
                (
                    key
                    for key, fail in (
                        ("low_score", score < cutoff),
                        ("high_entropy", entropy > cfg.max_entropy),
                        ("small_margin", margin < cfg.min_margin),
                        ("disagreement", agreement < cfg.min_agreement),
                    )
                    if fail
                ),
                "accepted",
            )
            label = normalize(self.labels[best]) if reason == "accepted" else "UNKNOWN"
            return result(
                "classified" if label != "UNKNOWN" else "unknown",
                reason,
                modulation=label,
                family=family(label),
                confidence=score,
                probabilities=dict(zip(self.labels, mean.tolist(), strict=True)),
                windows_evaluated=len(windows),
                entropy=min(1.0, max(0.0, entropy)),
                agreement=agreement,
                margin=margin,
            )
        except FileNotFoundError:
            return result("error", "missing_weights")
        except ImportError:
            return result("error", "missing_dependency")
        except Exception:
            # Never log a traceback or exception message containing sample values.
            return result("error", "inference_failed")
