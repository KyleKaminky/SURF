"""A fresh child per model isolates RSS peaks. Only synthetic cases reach disk."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import resource
import subprocess
import sys
import time
from dataclasses import asdict, replace
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from statistics import median
from typing import Any

import numpy as np
import psutil

from . import Config
from .base import WindowClassifier
from .metrics import Record, summarize
from .registry import MODELS
from .synthetic import OPERATIONAL, PROFILES, RATE, VERSION, generate

# Sensitivity analysis only, never production aliases. Generator v1 uses bipolar
# 4ASK, h=0.5 MSK and DSB with carrier. These overlap RadioML 10A targets.
OPERATIONAL_OVERLAPS = {"4ASK": "4PAM", "MSK": "CPFSK", "AM-DSB-WC": "AM-DSB"}


def environment() -> Record:
    cpu = platform.processor() or platform.machine()
    if sys.platform == "darwin":
        try:
            cpu = subprocess.check_output(
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                text=True,
                timeout=2,
                stderr=subprocess.DEVNULL,
            ).strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return {
        "cpu": cpu,
        "os": platform.platform(),
        "ram_bytes": psutil.virtual_memory().total,
        "backend": "cpu",
        "threads": 1,
        "dependencies": {
            "python": platform.python_version(),
            **{p: version(p) for p in ("numpy", "torch", "scipy", "psutil")},
        },
    }


def plan(config: Config, profile: str, seed: int) -> Record:
    cls = MODELS[config.model]
    return {
        "profile": profile,
        "profile_settings": asdict(PROFILES[profile]),
        "version": VERSION,
        "seed": seed,
        "rate": RATE,
        "settings": asdict(config),
        "model": config.model,
        "model_version": cls.version,
        "confidence_threshold": (
            cls.threshold if config.confidence_threshold is None else config.confidence_threshold
        ),
        "checkpoints": [asdict(a) for a in cls.artifacts],
        "environment": environment(),
    }


def key(plan: Record) -> str:
    return hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()[:20]


def timings(model: WindowClassifier, size: int, repeats: int, seed: int) -> Record:
    x = generate("QPSK", 20, -2, seed, model.window_size * size)
    model.config = replace(model.config, max_windows=size, batch_size=size)
    warm = model.predict(x, RATE)
    if warm.windows_evaluated != size:
        raise RuntimeError("batch warmup failed")
    totals, forward, preprocess = [], [], []
    cpu = time.process_time()
    start = time.perf_counter()
    for _ in range(repeats):
        before = time.perf_counter()
        r = model.predict(x, RATE)
        totals.append(1000 * (time.perf_counter() - before))
        if r.status not in ("classified", "unknown"):
            raise RuntimeError(r.reason)
        forward.append(model.model_ms)
        preprocess.append(model.preprocessing_ms)
    elapsed = time.perf_counter() - start
    return {
        "batch_size": size,
        "latency_ms": totals,
        "median_ms": median(totals),
        "p95_ms": float(np.percentile(totals, 95)),
        "throughput": size * repeats / elapsed,
        "model_ms": median(forward),
        "preprocessing_ms": median(preprocess),
        "cpu_percent": 100 * (time.process_time() - cpu) / elapsed,
    }


def case(model: WindowClassifier, label: str, snr: int, trial: int, seed: int, size: int) -> Record:
    x = generate(label, snr, trial, seed, size)
    result = model.predict(x, RATE)
    if result.status not in ("classified", "unknown"):
        raise RuntimeError(result.reason)
    c = model.config
    threshold = model.threshold if c.confidence_threshold is None else c.confidence_threshold
    return {
        "truth": label,
        "snr": None if label == "NOISE" else snr,
        "trial": trial,
        "snr_key": snr,
        **result.to_dict(),
        "gates": {
            "score": result.confidence >= threshold,
            "margin": result.margin >= c.min_margin,
            "entropy": result.entropy <= c.max_entropy,
            "agreement": result.agreement >= c.min_agreement,
        },
    }


def rss_peak() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return float(peak) / (2**20 if sys.platform == "darwin" else 1024)


def execute(spec: Record, path: Path) -> None:
    profile = PROFILES[spec["profile"]]
    seed = spec["seed"]
    cfg = Config(**spec["settings"])
    model = MODELS[cfg.model](cfg)
    process = psutil.Process()
    started = datetime.now(UTC).isoformat()
    start = time.perf_counter()
    model.load()
    loaded = time.perf_counter()
    baseline = process.memory_info().rss
    # Keep the timing fixture independent of the scored examples.
    cold = model.predict(generate("QPSK", 20, -1, seed, model.window_size), RATE)
    if cold.status == "error":
        raise RuntimeError(cold.reason)
    peak = max(baseline, process.memory_info().rss)
    batches = []
    for size in (1, 8, 32):
        batches.append(timings(model, size, profile.timings, seed))
        peak = max(peak, process.memory_info().rss)
    model.config = cfg
    labels = model.supported_classes()
    cases = sorted(set(OPERATIONAL) | set(labels))
    if spec["profile"] == "smoke":
        cases = ["BPSK", "QPSK", "OFDM", "NOISE"]
    # Atomic per-stratum checkpoints. A partial, interrupted stratum is regenerated.
    rows = []
    work = path.parent / path.stem
    work.mkdir(exist_ok=True)
    for trial in range(profile.repetitions):
        for snr in profile.snrs:
            part = work / f"{trial}_{snr}.json"
            if not part.exists():
                subset = [case(model, label, snr, trial, seed, profile.samples) for label in cases]
                save(part, subset)
            rows.extend(json.loads(part.read_text()))

    payload = {
        **spec,
        "started": started,
        "parameters": model.parameters,
        "supported_classes": labels,
        "window_size": model.window_size,
        "checkpoint_bytes": sum(a.size for a in model.artifacts),
        "load_ms": 1000 * (loaded - start),
        "cold_ms": cold.inference_ms,
        "peak_rss_mb": rss_peak(),
        "incremental_rss_mb": (peak - baseline) / 2**20,
        "batches": batches,
        "cases": rows,
    }
    model.unload()
    save(path, payload)
    for part in work.glob("*.json"):
        part.unlink()
    work.rmdir()


def save(path: Path, data: Any) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, allow_nan=False, separators=(",", ":")))
    tmp.replace(path)


def run_model(spec: Record, cache: Path, fresh: bool) -> Record:
    path = cache / (key(spec) + ".json")
    if fresh or not path.exists():
        if fresh:
            for part in (cache / path.stem).glob("*.json"):
                part.unlink()
        subprocess.run(
            [sys.executable, "-m", __name__, str(path)],
            input=json.dumps(spec),
            check=True,
            text=True,
            env=dict(
                os.environ,
                OMP_NUM_THREADS="1",
                OPENBLAS_NUM_THREADS="1",
                VECLIB_MAXIMUM_THREADS="1",
            ),
        )
    completed = dict(json.loads(path.read_text()))
    if key({k: completed.get(k) for k in spec}) != key(spec):
        raise ValueError("mismatched cached run")
    return completed


def completed_runs(cache: Path, names: list[str], profile: str, seed: int) -> list[Record]:
    """Compare a single recorded environment, even when viewing on a different host."""
    found: dict[str, Record] = {}
    environment = None
    paths = sorted(cache.glob("*.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True)
    for path in paths:
        record = json.loads(path.read_text())
        name = record["model"]
        if (
            record["profile"] != profile
            or record["version"] != VERSION
            or record["seed"] != seed
            or name not in names
            or name in found
        ):
            continue
        if environment is None:
            environment = record["environment"]
        if record["environment"] == environment:
            found[name] = record
    return [found[name] for name in names if name in found]


def compare(models: list[Record], errors: dict[str, str], profile: str, seed: int) -> Record:
    common = set.intersection(*(set(m["supported_classes"]) for m in models)) if models else set()
    results = []
    for model in models:
        supported = set(model["supported_classes"])
        rows = model["cases"]
        scopes = {"native": supported, "common": common, "operational": set(OPERATIONAL)}
        metrics = {
            k: summarize(
                [r for r in rows if r["truth"] in labels],
                supported,
                overlaps=OPERATIONAL_OVERLAPS if k == "operational" else None,
            )
            for k, labels in scopes.items()
        }
        results.append({**{k: v for k, v in model.items() if k != "cases"}, "comparisons": metrics})
    return {
        "version": VERSION,
        "scoring_version": 2,
        "seed": seed,
        "profile": profile,
        "common_classes": sorted(common),
        "operational_classes": OPERATIONAL,
        "models": results,
        "errors": errors,
    }


if __name__ == "__main__":
    execute(json.load(sys.stdin), Path(sys.argv[1]))
