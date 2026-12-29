"""Optional AMC. Importing the public contract never loads a numerical runtime."""

from __future__ import annotations

import os
import tomllib
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from numpy.typing import NDArray

Status = Literal[
    "classified", "unknown", "insufficient_samples", "low_quality", "error", "disabled"
]


@dataclass(frozen=True)
class Config:
    enabled: bool = False
    model: str = "cvnet_real"
    backend: str = "cpu"
    max_windows: int = 8
    batch_size: int = 8
    min_interval_seconds: float = 0.25
    confidence_threshold: float | None = None
    max_entropy: float = 0.6
    min_margin: float = 0.25
    min_agreement: float = 0.75

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool or self.backend != "cpu":
            raise ValueError("expected a boolean enabled and backend = 'cpu'")
        if not isinstance(self.model, str) or not self.model.isidentifier() or len(self.model) > 48:
            raise ValueError("invalid model name")
        for name in ("batch_size", "max_windows"):
            count = getattr(self, name)
            if type(count) is not int or not 1 <= count <= 32:
                raise ValueError(f"{name} must be in 1..32")
        for name in (
            "confidence_threshold",
            "max_entropy",
            "min_margin",
            "min_agreement",
            "min_interval_seconds",
        ):
            value = getattr(self, name)
            if name == "confidence_threshold" and value is None:
                continue
            low, high = (0.01, 3600) if name == "min_interval_seconds" else (0, 1)
            if type(value) not in (float, int) or not low <= value <= high:
                raise ValueError(f"invalid {name}")

    @classmethod
    def from_env(cls, model: str | None = None) -> Config:
        path = os.getenv("SURF_AMC_CONFIG")
        settings: dict[str, Any] = {}
        if path:
            with Path(path).expanduser().open("rb") as source:
                settings = tomllib.load(source)["modulation"]
        if not isinstance(settings, dict):
            raise ValueError("modulation must be a TOML table")
        overrides = settings.pop("models", {})
        selected = model or settings.get("model", cls.model)
        if not isinstance(overrides, dict) or not isinstance(selected, str):
            raise ValueError("invalid model configuration")
        custom = overrides.get(selected, {})
        if not isinstance(custom, dict) or {"enabled", "model"}.intersection(custom):
            raise ValueError("set enabled and model in the modulation table")
        settings.update(custom)
        return cls(**{**settings, "model": selected})


@dataclass(frozen=True)
class ClassificationResult:
    model: str
    model_version: str
    status: Status
    reason: str
    modulation: str = "UNKNOWN"
    family: str = "UNKNOWN"
    confidence: float = 0.0
    probabilities: dict[str, float] = field(default_factory=dict)
    windows_evaluated: int = 0
    inference_ms: float = 0.0
    entropy: float = 0.0
    margin: float = 0.0
    agreement: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ModulationClassifier(ABC):
    @abstractmethod
    def load(self) -> None: ...

    @abstractmethod
    def supported_classes(self) -> list[str]: ...

    @abstractmethod
    def predict(
        self, iq: NDArray[Any], sample_rate_hz: float, bandwidth_hz: float | None = None
    ) -> ClassificationResult: ...

    @abstractmethod
    def unload(self) -> None: ...


def create_classifier(config: Config) -> ModulationClassifier:
    from .registry import MODELS

    return MODELS[config.model](config)
