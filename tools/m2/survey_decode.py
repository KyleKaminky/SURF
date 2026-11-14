#!/usr/bin/env python3
"""Run one bounded survey-to-rtl_433 probe; Python handles metadata only."""

from __future__ import annotations

import argparse
import json
import os
from datetime import UTC, datetime
from pathlib import Path

from tx028.capture_probe import execute_metadata, lease, sha

ROOT = Path(__file__).resolve().parents[2]
BUILD = Path("/private/tmp/surf-survey-target")
RUNNER = BUILD / "release/examples/survey_decode_probe"
DECODER_BUILD = Path("/private/tmp/surf-m2-iq-evaluation/rtl433")
DECODER = DECODER_BUILD / "src/rtl_433"
DECODER_SHA256 = "f67c4114380c15df72ace3a6c7db76467d50b3bf107ded4c605a81ddbcc538aa"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--center-freq-hz", type=int, required=True)
    parser.add_argument("--target-freq-hz", type=int, required=True)
    parser.add_argument("--threshold-db", type=float, default=12.0)
    parser.add_argument("--duration-seconds", type=float, default=90.0)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    if output.exists():
        parser.error("refusing to overwrite an earlier report")
    if not RUNNER.is_file() or not DECODER.is_file():
        parser.error("build the bounded probe and pinned decoder first")
    if sha(DECODER) != DECODER_SHA256:
        parser.error("pinned decoder executable changed")
    cache = (DECODER_BUILD / "CMakeCache.txt").read_text()
    for option in ("ENABLE_RTLSDR", "ENABLE_SOAPYSDR", "ENABLE_OPENSSL"):
        if f"{option}:STRING=OFF" not in cache:
            parser.error(f"decoder build does not disable {option}")
    runner_sha256 = sha(RUNNER)
    lock = Path(os.environ.get("SURF_RECEIVER_LOCK_PATH", Path.home() / ".surf/receiver.lock"))
    with lease(lock) as fd:
        report, exit_code = execute_metadata(
            [
                str(RUNNER),
                "--builtin-decoders",
                "--decoder", str(DECODER),
                "--lease-fd", str(fd),
                "--center-freq-hz", str(args.center_freq_hz),
                "--target-freq-hz", str(args.target_freq_hz),
                "--burst-threshold-db", str(args.threshold_db),
                "--duration-seconds", str(args.duration_seconds),
            ],
            timeout=args.duration_seconds + 30,
            pass_fds=(fd,),
        )
    if report.get("schema") != "surf.survey_decode_probe.v1":
        raise RuntimeError("unexpected probe report schema")
    report["probe_provenance"] = {
        "checked_at": datetime.now(UTC).isoformat(),
        "runner_sha256": runner_sha256,
        "decoder_sha256": DECODER_SHA256,
        "decoder_radio_drivers": "disabled",
        "sample_path": "Rust memory to local private stdin pipe",
    }
    report["runner_exit_code"] = exit_code
    report["runner_sha256_after"] = sha(RUNNER)
    report["decoder_sha256_after"] = sha(DECODER)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x") as handle:
        json.dump(report, handle, indent=2)
        handle.write("\n")
    print(json.dumps({
        "report": str(output),
        "status": report["status"],
        "windows": len(report.get("windows", [])),
        "decoder_outcomes": [w["decoder"]["outcome"] for w in report.get("windows", [])],
        "sample_discontinuities": report.get("sample_discontinuities"),
    }))
    if exit_code:
        raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
