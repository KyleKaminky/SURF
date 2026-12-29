"""Private worker for a finite Rust observation. Never log or serialize its input."""

from __future__ import annotations

import json
import os
import resource
import sys
from contextlib import suppress
from typing import Any, BinaryIO

from ..amc_evidence import AMC_SCHEMA, validate_evidence
from . import ClassificationResult, Config, Status, create_classifier


def _receive(stream: BinaryIO) -> list[tuple[dict[str, Any], bytes]]:
    windows: list[tuple[dict[str, Any], bytes]] = []
    for _ in range(5):
        header = json.loads(stream.readline(1024))
        if header == {}:
            return windows
        count = header["window_samples"]
        if type(count) is not int or not 0 <= count <= 8192 or len(windows) == 4:
            raise ValueError("invalid window")
        raw = stream.read(8 * count)
        if len(raw) != 8 * count:
            raise ValueError("short read")
        windows.append((header, raw))
    raise ValueError("incomplete handoff")


def _empty(config: Config, status: Status, reason: str) -> dict[str, Any]:
    return ClassificationResult(config.model, "unavailable", status, reason).to_dict()


def classify(stream: BinaryIO, config: Config) -> list[dict[str, Any]]:
    # Drain the whole bounded batch before importing an inference dependency.
    # A cold model load must never delay the receiver's pipe writer.
    windows = _receive(stream)
    classifier = None
    results = []
    try:
        for header, raw in windows:
            if header.pop("damaged"):
                result = _empty(config, "low_quality", "invalid_or_clipped")
            elif not raw:
                result = _empty(config, "insufficient_samples", "filter_startup")
            else:
                try:
                    import numpy as np

                    if classifier is None:
                        classifier = create_classifier(config)
                    iq = np.frombuffer(raw, dtype="<c8")
                    # The FIR width and thresholded FFT region are both poor
                    # proxies for occupied bandwidth. Leave that estimate absent.
                    result = classifier.predict(iq, header["analysis_sample_rate_hz"]).to_dict()
                except Exception:
                    result = _empty(config, "error", "inference_unavailable")
            evidence = {**header, **result, "schema_version": AMC_SCHEMA}
            results.append(validate_evidence(evidence, config.model))
    finally:
        if classifier is not None:
            with suppress(Exception):
                classifier.unload()
    return results


def main() -> None:
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    # Use the collector's snapshot even if the settings file changes during RX.
    config = Config(**json.loads(os.environ.pop("SURF_PRIVATE_AMC_SETTINGS")))
    if not config.enabled:
        raise SystemExit(1)
    result = classify(sys.stdin.buffer, config)
    print(json.dumps(result, allow_nan=False, separators=(",", ":")))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Neither traceback locals nor exception messages belong on either pipe.
        raise SystemExit(1) from None
