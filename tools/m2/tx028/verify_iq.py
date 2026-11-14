#!/usr/bin/env python3
"""Verify one opt-in Rust-to-rtl_433 IQ path using Rust-generated synthetic IQ.

Python builds the executables and reads structured reports only. No IQ enters
Python, a file, or the normal stdout/stderr streams. This is not live acceptance.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from verify_worker import CMAKE_OPTIONS, COMMIT, HERE, ROOT, run, sha256, verify_source


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rtl433-source", required=True, type=Path)
    parser.add_argument("--source-manifest", type=Path)
    parser.add_argument("--build-root", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cmake", default="cmake")
    parser.add_argument("--case")
    args = parser.parse_args()
    source = args.rtl433_source.resolve()
    source_check = verify_source(source, args.source_manifest)
    build = args.build_root.resolve()
    if build == ROOT / "target" or (ROOT / "target") in build.parents:
        raise ValueError("use a separate evaluation build directory")
    build.mkdir(parents=True, exist_ok=True)
    run([args.cmake, "-S", str(source), "-B", str(build / "rtl433"), *CMAKE_OPTIONS])
    run([args.cmake, "--build", str(build / "rtl433"), "--target", "rtl_433", "-j", "4"])
    run(
        [
            "cargo",
            "build",
            "--offline",
            "--release",
            "-p",
            "surf-rf",
            "--features",
            "tx028-iq-evaluation",
            "--example",
            "tx028_iq_evaluation",
            "--target-dir",
            str(build / "rust"),
        ],
        cwd=ROOT,
    )
    decoder = build / "rtl433/src/rtl_433"
    runner = build / "rust/release/examples/tx028_iq_evaluation"
    command = [str(runner), str(decoder)]
    if args.case:
        command.append(args.case)
    result = subprocess.run(command, capture_output=True, text=True, timeout=60, cwd=ROOT)
    if len(result.stdout.encode()) > 32_768 or len(result.stderr.encode()) > 4096:
        raise ValueError("evaluation report exceeded structured output bound")
    report = json.loads(result.stdout)
    report.update(
        {
            "checked_at": datetime.now(UTC).isoformat(),
            "runner_exit_code": result.returncode,
            "decoder": {
                "repository": "https://github.com/merbanan/rtl_433",
                "commit": COMMIT,
                "build_options": CMAKE_OPTIONS,
                "source_verification": source_check,
                "executable_sha256": sha256(decoder),
            },
            "runner_sha256": sha256(runner),
            "implementation_sha256": {
                str(path.relative_to(ROOT)): sha256(path)
                for path in [
                    ROOT / "crates/surf-rf/Cargo.toml",
                    ROOT / "crates/surf-rf/src/tx028_decoder.rs",
                    ROOT / "crates/surf-rf/src/tx028_decoder/tests.rs",
                    ROOT / "crates/surf-rf/examples/tx028_iq_evaluation.rs",
                    HERE / "pulse-profile.txt",
                    HERE / "iq-profile.txt",
                    HERE / "verify_worker.py",
                    Path(__file__),
                ]
            },
            "unverified": [
                "actual remote waveform and command semantics",
                "continuous real-time reception and worker scheduling",
                "channel isolation in mixed RF traffic",
                "native capture-to-worker handoff and gap handling",
                "same-capture observation association and finer decoded timing",
                "hardware and chat acceptance",
            ],
        }
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(
        json.dumps(
            {
                "passed": sum(case["passed"] for case in report["cases"]),
                "total": len(report["cases"]),
                "cases": [
                    {
                        "name": case["name"],
                        "actual": case["actual"],
                        "decode_seconds": round(case["decode_seconds"], 4),
                        "represented_seconds": case["represented_seconds"],
                        "megabytes_per_second": round(case["input_megabytes_per_decode_second"], 2),
                    }
                    for case in report["cases"]
                ],
                "report": str(args.output),
                "hardware_accessed": False,
            }
        )
    )
    if result.returncode or not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
