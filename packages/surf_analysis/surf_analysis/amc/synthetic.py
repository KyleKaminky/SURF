"""Independent synthetic baseband test cases. Generate one example at a time."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, TypeAlias

import numpy as np
from numpy.typing import NDArray
from scipy.signal import hilbert

Array: TypeAlias = NDArray[Any]
RNG: TypeAlias = np.random.Generator
VERSION = 1
SNR_DB = (-10, -5, 0, 5, 10, 15, 20, 25, 30)
RATE = 125_000
# Frozen for comparison across models, including models added later.
OPERATIONAL = tuple(
    (
        "OOK 4ASK 2FSK GFSK MSK GMSK BPSK QPSK OQPSK 8PSK 16QAM 64QAM AM-DSB-WC FM OFDM CHIRP NOISE"
    ).split()
)


@dataclass(frozen=True)
class Profile:
    snrs: tuple[int, ...]
    repetitions: int
    samples: int
    timings: int


PROFILES = {
    "smoke": Profile((15,), 1, 2048, 3),
    "quick": Profile(SNR_DB, 1, 4096, 15),
    "full": Profile(SNR_DB, 12, 8192, 60),
}


def pulse(sps: int, beta: float) -> Array:
    """Root raised cosine, including both removable singularities."""
    t = np.arange(-5 * sps, 5 * sps + 1, dtype=float) / sps
    a = np.pi * t
    with np.errstate(divide="ignore", invalid="ignore"):
        h = (np.sin(a * (1 - beta)) + 4 * beta * t * np.cos(a * (1 + beta))) / (
            a * (1 - (4 * beta * t) ** 2)
        )
    h[t == 0] = 1 + beta * (4 / np.pi - 1)
    h[np.isclose(np.abs(4 * beta * t), 1)] = (
        beta
        / np.sqrt(2)
        * (
            (1 + 2 / np.pi) * np.sin(np.pi / (4 * beta))
            + (1 - 2 / np.pi) * np.cos(np.pi / (4 * beta))
        )
    )
    return np.asarray(h / np.linalg.norm(h))


def constellation(name: str) -> Array:
    if name in ("OOK", "4ASK", "8ASK", "4PAM"):
        if name == "OOK":
            return np.array([0, 1])
        return np.arange(1 - int(name[0]), int(name[0]), 2)
    if name.endswith("APSK"):
        # Representative concentric constellations, no claim of DVB framing.
        rings = {
            "16APSK": [4, 12],
            "32APSK": [4, 12, 16],
            "64APSK": [4, 12, 20, 28],
            "128APSK": [4, 12, 20, 28, 28, 36],
        }[name]
        return np.concatenate(
            [(k + 1) * np.exp(2j * np.pi * (np.arange(n) + 0.5) / n) for k, n in enumerate(rings)]
        )
    if name.endswith("PSK"):
        order = {"B": 2, "Q": 4, "OQ": 4}.get(name[:-3]) or int(name[:-3])
        return np.asarray(np.exp(2j * np.pi * (np.arange(order) + 0.5) / order))
    if name.endswith("QAM"):
        order = int(name[:-3])
        side = {32: 6, 128: 12}.get(order, int(np.sqrt(order)))
        axis = np.arange(1 - side, side, 2)
        grid = (axis[:, None] + 1j * axis).ravel()
        if side**2 != order:
            grid = grid[np.minimum(abs(grid.real), abs(grid.imag)) < 2 * side / 3]
        return grid
    raise ValueError(f"no synthetic constellation for {name}")


def waveform(name: str, size: int, sps: int, rng: RNG) -> Array:
    count = (size + sps - 1) // sps
    if name in ("CPFSK", "GFSK", "2FSK", "MSK", "GMSK"):
        symbols = rng.choice([-1.0, 1.0], count)
        deviation = 0.5 if name in ("MSK", "GMSK") else rng.uniform(0.65, 1.3)
        levels = np.repeat(symbols, sps)
        if name in ("GFSK", "GMSK"):
            bt = 0.3 if name == "GMSK" else 0.5
            t = np.arange(-3 * sps, 3 * sps + 1) / sps
            g = np.exp(-2 * (np.pi * bt * t) ** 2 / np.log(2))
            levels = np.convolve(levels, g / g.sum(), "same")
        phase = np.cumsum(levels) * (np.pi * deviation / sps)
        if name == "2FSK":
            phase += np.repeat(rng.uniform(-np.pi, np.pi, count), sps)
        return np.asarray(np.exp(1j * phase[:size]))
    if name.startswith("AM-") or name in ("FM", "WBFM"):
        t = np.arange(size, dtype=float)
        message = sum(np.cos(t * rng.uniform(0.01, 0.17) + rng.uniform(0, 6.28)) for _ in range(8))
        message /= np.max(np.abs(message))
        if name in ("FM", "WBFM"):
            return np.asarray(np.exp(1j * np.cumsum(message) * (0.95 if name == "WBFM" else 0.35)))
        if name.startswith("AM-SSB"):
            message = hilbert(message)
        return np.asarray(message + (0 if name.endswith("-SC") else 1.2))
    if name == "CHIRP":
        return np.asarray(np.exp(0.3j * np.pi * (np.arange(size) - size / 2) ** 2 / size))
    if name == "OFDM":
        bins = np.zeros((size // 80 + 1, 64), complex)
        bins[:, 8:56] = rng.choice(constellation("QPSK"), (len(bins), 48))
        blocks = np.fft.ifft(np.fft.ifftshift(bins, axes=1), axis=1)
        return np.concatenate([blocks[:, -16:], blocks], axis=1).ravel()[:size]
    impulses = np.zeros(count * sps, complex)
    impulses[::sps] = rng.choice(constellation(name), count)
    if name == "OQPSK":
        impulses.imag = np.roll(impulses.imag, sps // 2)
    return np.convolve(impulses, pulse(sps, float(rng.uniform(0.2, 0.55))), "same")[:size]


def generate(label: str, snr: int, trial: int, seed: int, size: int) -> Array:
    """Stable per-case seeds independent of adapter order, profile iteration and resume."""
    return generate_with_offsets(label, snr, trial, seed, size)[0]


def generate_with_offsets(
    label: str, snr: int, trial: int, seed: int, size: int
) -> tuple[Array, int, float]:
    """Return samples, nominal samples/symbol and injected carrier cycles/sample.

    The last two values are simulator controls for paired diagnostic tests only.
    The normal benchmark and production classifier receive neither.
    """
    key = f"{VERSION}/{seed}/{label}/{snr}/{trial}".encode()
    rng = np.random.default_rng(int.from_bytes(hashlib.sha256(key).digest()[:8], "big"))
    sps = int(rng.choice([4, 6, 8, 10, 12]))
    noise = (rng.standard_normal(size) + 1j * rng.standard_normal(size)) / np.sqrt(2)
    if label == "NOISE":
        return np.asarray(noise, dtype=np.complex64), 0, 0.0

    clean = waveform(label, size + 256, sps, rng)
    # Sample the padded waveform at a slightly perturbed rate, away from filter edges.
    t = np.arange(size, dtype=float)
    clock = 128 + t * (1 + rng.uniform(-100, 100) * 1e-6)
    x = np.interp(clock, np.arange(len(clean)), clean.astype(complex))
    delay = int(rng.integers(1, sps + 1))
    x[delay:] += rng.uniform(0, 0.35) * np.exp(1j * rng.uniform(-np.pi, np.pi)) * x[:-delay]
    phase = rng.uniform(-np.pi, np.pi)
    offset = rng.uniform(-0.005, 0.005)
    x *= np.exp(1j * (phase + 2 * np.pi * offset * t))
    x.imag = x.imag * rng.uniform(0.9, 1.1) + x.real * rng.uniform(-0.06, 0.06)
    x /= np.sqrt(np.mean(abs(x) ** 2))
    # SNR refers to the active signal. Never normalize a truncated burst back to full power.
    if rng.random() < 0.3:
        left = int(size * rng.uniform(0, 0.4))
        x[:left] = 0
        x[int(size * rng.uniform(0.6, 1)) :] = 0
    gain = 10 ** rng.uniform(-2, 0)
    samples = np.asarray(gain * (x + noise * 10 ** (-snr / 20)), dtype=np.complex64)
    return samples, sps, offset
