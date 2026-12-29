"""All available production adapters. Selecting one never loads the others."""

from .base import WindowClassifier
from .models import ComplexCNN, RealCNN, SpectrumFM

MODELS: dict[str, type[WindowClassifier]] = {
    "cvnet_real": RealCNN,
    "cvnet_rf": ComplexCNN,
    "spectrumfm": SpectrumFM,
}
