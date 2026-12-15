#!/usr/bin/env python3
"""Install the opt-in, radio-disabled SURF decoder and run offline controls."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

from surf_mcp.decode_probe import ARCHIVE_SHA256, BUNDLE, COMMIT, fingerprint


def run(*args: str | Path) -> None:
    subprocess.run(args, check=True, timeout=300, cwd=BUNDLE.parents[1])


def build_decoder(work: Path, archive: Path | None) -> Path:
    if archive is None:
        archive = work / "rtl_433.tar.gz"
        run(
            "curl",
            "-fL",
            "--max-time",
            "60",
            "--max-filesize",
            "4194304",
            f"https://codeload.github.com/merbanan/rtl_433/tar.gz/{COMMIT}",
            "-o",
            archive,
        )
    with archive.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != ARCHIVE_SHA256:
            raise ValueError("Unexpected rtl_433 archive. Check the pinned source before building.")
        f.seek(0)
        with tarfile.open(fileobj=f, mode="r:gz") as tar:
            tar.extractall(work, filter="data")
    build = work / "build"
    disabled = ("ENABLE_RTLSDR", "ENABLE_SOAPYSDR", "ENABLE_OPENSSL")
    run(
        "cmake",
        "-S",
        work / f"rtl_433-{COMMIT}",
        "-B",
        build,
        *(f"-D{name}=OFF" for name in disabled),
        "-DBUILD_TESTING=OFF",
        "-DBUILD_DOCUMENTATION=OFF",
    )
    options = (build / "CMakeCache.txt").read_text().splitlines()
    if not all(f"{name}:STRING=OFF" in options for name in disabled):
        raise ValueError("Decoder dependencies have not been disabled.")
    run("cmake", "--build", build, "--target", "rtl_433", "-j", "4")
    return build / "src/rtl_433"


def check_controls(runner: Path, decoder: Path) -> None:
    expected = {
        "model": "Acurite-Tower",
        "id": 42,
        "channel": "A",
        "mic": "CHECKSUM",
        "battery_ok": 1,
        "temperature_C": 21.5,
        "humidity": 42,
    }
    for kind, outcome in [("valid", "decoded_candidate"), ("bad-checksum", "no_message")]:
        payload = subprocess.check_output(
            [runner, "--decoder", decoder, "--builtin-decoders", "--sensor-fixture", kind],
            timeout=10,
        )
        report = json.loads(payload)
        result = report["windows"][0]["decoder"]
        if (
            report["source"] != "simulated"
            or result["outcome"] != outcome
            or result["records"] != ([expected] if kind == "valid" else [])
        ):
            raise ValueError(f"Decoder failed the {kind} offline control.")
    # Confirm that the installed runner can also *select* the two channels in
    # the synthetic band. The controls above skip detection and selection.
    payload = subprocess.check_output(
        [
            runner,
            "--decoder",
            decoder,
            "--builtin-decoders",
            "--discovery-fixture",
            "--discovery-start-hz",
            "433050000",
            "--discovery-end-hz",
            "434790000",
            "--center-freq-hz",
            "434920000",
            "--burst-threshold-db",
            "12",
            "--duration-seconds",
            "2",
        ],
        timeout=15,
    )
    listening, result_line = payload.splitlines()
    report = json.loads(result_line)
    if (
        json.loads(listening)["event"] != "listening"
        or report["source"] != "simulated"
        or report["status"] != "completed"
        or report["selection"]["repeated_channel_skips"] != 1
        or [w["decoder"]["records"] for w in report["windows"]] != [[expected], []]
        or report["windows"][1]["decoder"]["outcome"] != "no_message"
    ):
        raise ValueError("Decoder failed the discovery offline control.")
    focus = [
        runner,
        "--decoder",
        decoder,
        "--builtin-decoders",
        "--focused",
        "--focused-fixture",
        "--target-freq-hz",
        "433920000",
        "--center-freq-hz",
        "434920000",
        "--burst-threshold-db",
        "12",
        "--duration-seconds",
        "2",
        "--check-lag-us",
        "16384",
    ]
    for observe_only in (False, True):
        payload = subprocess.check_output(
            [*focus, *(["--observe-only"] if observe_only else [])], timeout=15
        )
        report = json.loads(payload.splitlines()[-1])
        if (
            report["source"] != "simulated"
            or report["status"] != "completed"
            or report["trigger_tolerance_hz"] != 5000
            or len(report["windows"]) != 2
            or any(
                w["channel_bandwidth_hz"] != 16_000
                or w["burst_structure"]["lag_test"]["lag_us"] != 16_384
                or w["burst_envelope"]["pulse_count"] != 60
                or w["decoder"]["outcome"]
                != ("not_requested" if observe_only else "decoded_candidate")
                or w["decoder"]["records"] != ([] if observe_only else [expected])
                for w in report["windows"]
            )
        ):
            raise ValueError("Decoder failed the focused offline control.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="Local copy of the pinned upstream tar.gz")
    args = parser.parse_args()
    cargo = shutil.which("cargo") or Path.home() / ".cargo/bin/cargo"
    BUNDLE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="surf-rtl433-") as tmp:
        decoder = build_decoder(Path(tmp), args.archive)
        run(
            cargo,
            "build",
            "--release",
            "--locked",
            "-p",
            "surf-rf",
            "--features",
            "tx028-live-probe",
            "--example",
            "survey_decode_probe",
            "--target-dir",
            BUNDLE / "rust",
        )
        runner = BUNDLE / "rust/release/examples/survey_decode_probe"
        check_controls(runner, decoder)
        with tempfile.TemporaryDirectory(dir=BUNDLE) as staging:
            stage = Path(staging)
            for executable in (runner, decoder):
                shutil.copy(executable, stage)
            manifest = fingerprint(stage)
            (stage / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
            for name in (runner.name, decoder.name, "manifest.json"):
                (stage / name).replace(BUNDLE / name)
    print(f"Prepared {BUNDLE}. Offline sensor, checksum, discovery and focus controls passed.")


if __name__ == "__main__":
    main()
