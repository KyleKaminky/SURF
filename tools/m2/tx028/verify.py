#!/usr/bin/env python3
"""Check synthetic TX028 candidate frames using pinned upstream rtl_433 code.

This compiles the upstream PWM slicer, flex parser, and supporting utilities.
It has no receiver backend, does not read IQ, and does not change SURF's runtime.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
COMMANDS: dict[int, dict[str, str]] = {
    0x74: {"action": "fan_speed", "requested_speed": "high"},
    0x75: {"action": "fan_speed", "requested_speed": "medium"},
    0x76: {"action": "fan_speed", "requested_speed": "low"},
    0x77: {"action": "fan_off"},
    0x7E: {"action": "power_toggle"},
    0x7D: {"action": "power_toggle"},
    0x72: {"action": "light_toggle"},
    0x71: {"action": "light_toggle"},
    0x6E: {"action": "light_dim"},
}


def normalize(records: list[dict[str, Any]], *, pulses: bool = False) -> dict[str, Any]:
    """An offline acceptance guard; this is not the production decode schema."""
    if not records:
        return {"outcome": "no_message"}
    if len(records) != 1:
        return {"outcome": "invalid_frame"}
    record = records[0]
    fixed = {"count": 3, "num_rows": 3, "len": 25 if pulses else 24, "prefix": 0xFC6}
    if pulses:
        fixed["framing_bit"] = 1
    if record.get("model") != "DawnSun-TX028-RS-candidate" or any(
        type(record.get(key)) is not int or record[key] != value for key, value in fixed.items()
    ):
        return {"outcome": "invalid_frame"}
    address, command = record.get("address_code"), record.get("command_code")
    if type(address) is not int or not 0 <= address <= 15:
        return {"outcome": "invalid_frame"}
    if type(command) is not int or not 0 <= command <= 255:
        return {"outcome": "invalid_frame"}
    fields = {"address_code": address, "command_code": command}
    if command not in COMMANDS:
        return {"outcome": "unsupported_command", **fields}
    return {"outcome": "decoded_candidate", **fields, **COMMANDS[command]}


def reference_pulses(case: dict[str, Any], model: dict[str, Any]) -> list[list[int]]:
    """Build offline durations from the published inverted rc-switch tuple.

    A complete row begins with the preceding sync's high marker and ends at
    the next long low sync gap. The reference's 24 payload bits therefore
    occupy a 25-pulse row. This is a hypothesis, not a measured waveform.
    """
    if model["inverted"] is not True:
        raise ValueError("This fixture only models the selected inverted reference")
    unit = model["unit_us"]
    frames = []
    for code in case["hex_rows"]:
        bits = format(int(code, 16), "024b")
        if len(bits) != 24:
            raise ValueError("Pulse fixtures require 24 payload bits")
        levels = [model["sync"][1] * unit]
        for bit in bits:
            symbol = model["one"] if bit == "1" else model["zero"]
            levels.extend([symbol[0] * unit, symbol[1] * unit])
        levels.append(model["sync"][0] * unit)
        frames.append([levels[i : i + 2] for i in range(0, len(levels), 2)])

    transform = case["transform"]
    if transform == "omit_sync":
        frames = [frame[1:] for frame in frames]
    elif transform == "invalid_width":
        for frame in frames:
            frame[7][0] = 600
    elif transform == "long_gap":
        for frame in frames:
            frame[-1][1] = 20000
    elif transform == "leading_partial":
        frames.insert(0, [pair[:] for pair in frames[0][1:]])

    pairs = [pair for frame in frames for pair in frame]
    if transform == "trailing_sync":
        pairs.append([400, 20000])
    elif transform == "jitter":
        pairs = [
            [mark + (-70 if i % 2 else 70), gap + (70 if i % 2 else -70)]
            for i, (mark, gap) in enumerate(pairs)
        ]
    elif transform == "reverse_polarity":
        pairs = [[pairs[i][1], pairs[i + 1][0]] for i in range(len(pairs) - 1)] + [
            [pairs[-1][1], 20000]
        ]
    elif transform not in {"none", "omit_sync", "invalid_width", "long_gap", "leading_partial"}:
        raise ValueError(f"Unknown fixture transform: {transform}")
    return pairs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rtl433-source", required=True, type=Path)
    parser.add_argument("--cc", default="cc")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    upstream = args.rtl433_source.resolve()
    manifest = json.loads((HERE / "upstream.json").read_text())
    fixture = json.loads((HERE / "fixture.json").read_text())
    pulse_fixture = json.loads((HERE / "pulse-fixture.json").read_text())
    profile = (HERE / "profile.txt").read_text().strip()
    pulse_profile = (HERE / "pulse-profile.txt").read_text().strip()

    # Check the exact upstream blobs, including when using a source export
    # rather than a Git checkout. No source is downloaded by this runner.
    source_sha256 = {}
    for item in manifest["files"]:
        path = upstream / item["path"]
        content = path.read_bytes()
        git_blob = b"blob " + str(len(content)).encode() + b"\0" + content
        if hashlib.sha1(git_blob).hexdigest() != item["git_blob_sha1"]:
            raise SystemExit(f"Upstream source mismatch: {item['path']}")
        source_sha256[item["path"]] = hashlib.sha256(content).hexdigest()

    results = []
    with tempfile.TemporaryDirectory(prefix="surf-tx028-offline-") as directory:
        executable = Path(directory) / "flex-harness"
        source_files = [
            str(upstream / item["path"])
            for item in manifest["files"]
            if item["path"].endswith(".c")
        ]
        subprocess.run(
            [
                args.cc,
                "-std=c99",
                "-D_GNU_SOURCE",
                "-Wall",
                "-Wextra",
                "-I",
                str(upstream / "include"),
                str(HERE / "flex_harness.c"),
                *source_files,
                "-lm",
                "-o",
                str(executable),
            ],
            check=True,
            timeout=30,
        )
        for case in fixture["cases"]:
            vector = "".join("{" + str(row["bits"]) + "}" + row["hex"] for row in case["rows"])
            completed = subprocess.run(
                [str(executable), profile, vector],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if completed.returncode not in (0, 1):
                raise SystemExit(f"Parser failed for {case['name']}: {completed.returncode}")
            if len(completed.stdout) > 4096:
                raise SystemExit(f"Oversized fixture output for {case['name']}")
            records = [json.loads(line) for line in completed.stdout.splitlines() if line]
            actual = normalize(records)
            passed = (
                len(records) == case["expected_parser_records"]
                and completed.returncode == (0 if records else 1)
                and actual == case["expected"]
            )
            results.append(
                {"stage": "bits", "case": case["name"], "passed": passed, "actual": actual}
            )

        for case in pulse_fixture["cases"]:
            pairs = reference_pulses(case, pulse_fixture["model"])
            pulse_text = "".join(f"{mark} {space}\n" for mark, space in pairs)
            pulse_path = Path(directory) / "synthetic-pulses.txt"
            pulse_path.write_text(pulse_text)
            chosen_profile = pulse_profile if case["profile"] == "pulse" else profile
            completed = subprocess.run(
                [str(executable), chosen_profile, "--pulses", str(pulse_path)],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if completed.returncode not in (0, 1) or len(completed.stdout) > 4096:
                raise SystemExit(f"Pulse parser failed for {case['name']}")
            records = [json.loads(line) for line in completed.stdout.splitlines() if line]
            actual = normalize(records, pulses=True)
            passed = (
                len(records) == case["expected_parser_records"]
                and completed.returncode == (0 if records else 1)
                and actual == case["expected"]
            )
            results.append(
                {
                    "stage": "pulses",
                    "case": case["name"],
                    "passed": passed,
                    "actual": actual,
                    "pulse_count": len(pairs),
                    "synthetic_input_sha256": hashlib.sha256(pulse_text.encode()).hexdigest(),
                }
            )

    report = {
        "schema": "surf.m2_decoder_candidate_check.v2",
        "checked_at_utc": datetime.now(UTC).isoformat(),
        "source": "synthetic_bits_and_pulses",
        "fcc_id": fixture["fcc_id"],
        "device_model": fixture["device_model"],
        "device_model_source": "user_report",
        "pulse_model": pulse_fixture["model"],
        "pulse_reference": pulse_fixture["rc_switch_reference"],
        "upstream_repository": manifest["repository"],
        "upstream_commit": manifest["commit"],
        "source_sha256": source_sha256,
        "fixture_files_sha256": {
            name: hashlib.sha256((HERE / name).read_bytes()).hexdigest()
            for name in (
                "fixture.json",
                "profile.txt",
                "pulse-fixture.json",
                "pulse-profile.txt",
                "upstream.json",
                "flex_harness.c",
                "verify.py",
            )
        },
        "passed": all(item["passed"] for item in results),
        "case_count": len(results),
        "stage_counts": {"bits": len(fixture["cases"]), "pulses": len(pulse_fixture["cases"])},
        "cases": results,
        "hardware_accessed": False,
        "raw_iq_used": False,
        "m2_complete": False,
        "not_verified": [
            "The user's remote packet format and button-code meanings",
            "Physical pulse timing/polarity/framing and IQ demodulation",
            "Rust pulse extraction and the offline-input subprocess transport",
            "The full rtl_433 executable and HackRF/SoapyHackRF reception",
            "SURF live decoder lifecycle, storage association, and chat acceptance",
            "Actual fan/light state or checksum/authentication integrity",
        ],
    }
    rendered = json.dumps(report, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered)
    print(
        json.dumps(
            {"passed": report["passed"], "case_count": len(results), "source": report["source"]}
        )
    )
    failures = [item for item in results if not item["passed"]]
    if failures:
        print(json.dumps(failures, indent=2))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
