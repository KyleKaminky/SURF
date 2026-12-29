"""Paired synthetic diagnostics. The rate and offset corrections use ground truth."""

import csv
import sys

import numpy as np
from scipy.signal import resample_poly
from surf_analysis.amc import Config, create_classifier
from surf_analysis.amc.synthetic import PROFILES, RATE, constellation, generate_with_offsets, pulse
from surf_analysis.amc.taxonomy import normalize

LABELS = ("BPSK", "QPSK", "8PSK", "16QAM", "64QAM")
PROFILE = PROFILES["full"]


def clean(label, trial, sps, offset):
    """Aligned single-window reference with 20 dB noise and no other impairments."""
    rng = np.random.default_rng(1000 * LABELS.index(label) + trial)
    x = np.zeros(64 * sps, dtype=complex)
    x[::sps] = rng.choice(constellation(label), 64)
    x = np.convolve(x, pulse(sps, 0.35), "same")
    x /= np.sqrt(np.mean(abs(x) ** 2))
    x *= np.exp(2j * np.pi * offset * np.arange(len(x)))
    return x + (rng.standard_normal(len(x)) + 1j * rng.standard_normal(len(x))) / np.sqrt(2) * 0.1


def fixtures(model, label, trial):
    if model == "spectrumfm":
        for condition, sps, offset in (("aligned", 8, 0), ("rate", 6, 0), ("carrier", 8, 0.004)):
            x = clean(label, trial, sps, offset)
            yield condition, x[16 * sps : 16 * sps + 128], RATE
            if condition != "aligned":
                y = x * np.exp(-2j * np.pi * offset * np.arange(len(x)))
                yield condition + "_corrected", resample_poly(y, 8, sps)[128:256], RATE * 8 / sps
    x, sps, offset = generate_with_offsets(label, 20, trial, 20261223, PROFILE.samples)
    y = x * np.exp(-2j * np.pi * offset * np.arange(len(x)))
    yield "full", x, RATE
    yield "full_carrier_corrected", y, RATE
    yield "full_rate_corrected", resample_poly(x, 8, sps), RATE * 8 / sps
    yield "full_both_corrected", resample_poly(y, 8, sps), RATE * 8 / sps


def main():
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(("model", "condition", "count", "raw_correct", "accepted", "accepted_correct"))
    for name in ("cvnet_real", "cvnet_rf", "spectrumfm"):
        model = create_classifier(Config(model=name, enabled=True))
        counts = {}
        try:
            for trial in range(PROFILE.repetitions):
                for label in LABELS:
                    for condition, x, rate in fixtures(name, label, trial):
                        r = model.predict(x.astype(np.complex64), rate)
                        if r.status not in ("classified", "unknown"):
                            raise RuntimeError(r.reason)
                        raw = max(r.probabilities, key=r.probabilities.__getitem__)
                        row = counts.setdefault(condition, [0, 0, 0, 0])
                        row[0] += 1
                        row[1] += normalize(raw) == label
                        row[2] += r.status == "classified"
                        row[3] += r.modulation == label
        finally:
            model.unload()
        for key, row in counts.items():
            writer.writerow((name, key, *row))
        sys.stdout.flush()


if __name__ == "__main__":
    main()
