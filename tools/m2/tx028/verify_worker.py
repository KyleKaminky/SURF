#!/usr/bin/env python3
"""Build pinned rtl_433 without radio drivers and verify the Rust offline worker.

Only synthetic integer pulse durations are used. No receiver or IQ is accessed.
The source checkout must be clean at the pinned revision, or accompanied by a
retrieval manifest with exact Git blob hashes for every supplied source file.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from verify import HERE, reference_pulses

ROOT = HERE.parents[2]
COMMIT = "0c85f7ad3566ff6aefd8aedad569d05023c0c70c"
CMAKE_OPTIONS = [
    "-DENABLE_RTLSDR=OFF",
    "-DENABLE_SOAPYSDR=OFF",
    "-DENABLE_OPENSSL=OFF",
    "-DBUILD_TESTING=OFF",
    "-DBUILD_DOCUMENTATION=OFF",
]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(command: list[str], *, cwd: Path | None = None, timeout: int = 180) -> str:
    result = subprocess.run(command, cwd=cwd, text=True, capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(
            f"command failed ({result.returncode}): {command[0]}\n"
            f"{result.stdout[-3000:]}\n{result.stderr[-3000:]}"
        )
    return result.stdout


def verify_source(source: Path, manifest_path: Path | None) -> dict:
    if manifest_path:
        manifest = json.loads(manifest_path.read_text())
        if manifest["commit"] != COMMIT:
            raise ValueError("unexpected source revision")
        entries = manifest["files"]
        for item in entries:
            relative = Path(item["path"])
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("source manifest path escapes checkout")
            content = (source / relative).read_bytes()
            digest = hashlib.sha1(
                b"blob " + str(len(content)).encode() + b"\0" + content
            ).hexdigest()
            if digest != item["git_blob_sha1"]:
                raise ValueError(f"source hash mismatch: {relative}")
        # The existing slicer/profile fixture pins a second, checked-in subset.
        expected = json.loads((HERE / "upstream.json").read_text())
        supplied = {item["path"]: item["git_blob_sha1"] for item in entries}
        for item in expected["files"]:
            if supplied.get(item["path"]) != item["git_blob_sha1"]:
                raise ValueError(f"source manifest differs from pinned fixture: {item['path']}")
        return {
            "verification": "retrieval_manifest_git_blob_hashes",
            "files_verified": len(entries),
            "manifest_sha256": sha256(manifest_path),
        }
    head = run(["git", "-C", str(source), "rev-parse", "HEAD"]).strip()
    if head != COMMIT:
        raise ValueError("source checkout is not at the pinned revision")
    run(["git", "-C", str(source), "diff", "--quiet", "HEAD", "--"])
    return {"verification": "clean_git_checkout", "commit": head}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rtl433-source", required=True, type=Path)
    parser.add_argument("--source-manifest", type=Path)
    parser.add_argument("--cmake", default="cmake")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    source = args.rtl433_source.resolve()
    source_check = verify_source(source, args.source_manifest)
    run(["cargo", "build", "--offline", "-p", "surf-rf", "--example", "tx028_offline"], cwd=ROOT)
    runner = ROOT / "target/debug/examples/tx028_offline"
    fixture_path = HERE / "pulse-fixture.json"
    fixture = json.loads(fixture_path.read_text())
    outcomes = []
    with tempfile.TemporaryDirectory(prefix="surf-tx028-worker-verify-") as temp:
        directory = Path(temp)
        build = directory / "rtl433-build"
        run([args.cmake, "-S", str(source), "-B", str(build), *CMAKE_OPTIONS])
        run([args.cmake, "--build", str(build), "--target", "rtl_433", "-j", "4"])
        decoder = build / "src/rtl_433"
        binary_hash = sha256(decoder)
        # An invalid default config makes accidental config loading observable.
        # The worker must disable it explicitly, even in the current directory.
        forbidden = "/nonexistent/surf-m2-forbidden-default.ook"
        (directory / "rtl_433.conf").write_text(f"read_file {forbidden}\n")
        control_case = next(
            case
            for case in fixture["cases"]
            if case["profile"] == "pulse" and case["expected"]["outcome"] == "decoded_candidate"
        )
        control_input = ";pulse data\n" + "".join(
            f"{high} {low}\n" for high, low in reference_pulses(control_case, fixture["model"])
        )
        control = subprocess.run(
            [
                str(decoder),
                "-R",
                "0",
                "-X",
                (HERE / "pulse-profile.txt").read_text().strip(),
                "-F",
                "json",
                "-s",
                "1000000",
                "-r",
                "ook:-",
            ],
            input=control_input,
            text=True,
            capture_output=True,
            timeout=5,
            cwd=directory,
            env={"XDG_CONFIG_HOME": str(directory)},
        )
        if 'Reading conf from "rtl_433.conf"' not in control.stderr or control.stdout.strip():
            raise ValueError(
                "default-config rejection fixture was not exercised: "
                f"exit={control.returncode}, stderr={control.stderr[:500]!r}"
            )
        for case in fixture["cases"]:
            if case["profile"] != "pulse":
                continue  # The old payload-only profile is outside this fixed worker.
            pulses = reference_pulses(case, fixture["model"])
            input_path = directory / "pulses.json"
            input_path.write_text(json.dumps(pulses))
            output = run([str(runner), str(decoder), str(input_path)], cwd=directory, timeout=5)
            if len(output.encode()) > 4096:
                raise ValueError("runner output exceeded offline report limit")
            report = json.loads(output)
            provenance = report.pop("provenance")
            outcomes.append(
                {
                    "name": case["name"],
                    "pulse_count": len(pulses),
                    "expected": case["expected"],
                    "actual": report,
                    "passed": report == case["expected"],
                }
            )
            if provenance["protocol_validation"] != "reference_only":
                raise ValueError("candidate validation status was lost")
        source_files = [
            ROOT / "crates/surf-rf/src/tx028_decoder.rs",
            ROOT / "crates/surf-rf/src/tx028_decoder/tests.rs",
            ROOT / "crates/surf-rf/examples/tx028_offline.rs",
            HERE / "pulse-profile.txt",
            fixture_path,
            Path(__file__),
            HERE / "verify.py",
        ]
        result = {
            "schema": "surf.tx028_offline_worker_check.v1",
            "checked_at": datetime.now(UTC).isoformat(),
            "source": "synthetic_pulse_durations",
            "device_model": "TX028-RS",
            "decoder": {
                "repository": "https://github.com/merbanan/rtl_433",
                "commit": COMMIT,
                "source_verification": source_check,
                "build_options": CMAKE_OPTIONS,
                "executable_sha256": binary_hash,
            },
            "runner_sha256": sha256(runner),
            "implementation_sha256": {
                str(path.relative_to(ROOT)): sha256(path) for path in source_files
            },
            "cases": outcomes,
            "default_config_control_verified": True,
            "passed": all(case["passed"] for case in outcomes),
            "hardware_accessed": False,
            "raw_iq_used": False,
            "m2_complete": False,
            "unverified": [
                "Rust narrow-channel IQ-to-pulse extraction",
                "actual remote waveform, timing, polarity, and command meanings",
                "live capture ownership/handoff and decoder association",
                "Python persistence and chat acceptance",
            ],
        }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(
        json.dumps(
            {
                "passed": sum(case["passed"] for case in outcomes),
                "total": len(outcomes),
                "report": str(args.output),
                "hardware_accessed": False,
            }
        )
    )
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
