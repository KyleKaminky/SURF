#!/usr/bin/env python3
"""Prepare, capture, or replay the explicitly coordinated TX028 experiment.

Python receives metadata only. All IQ retention and decoder input stay in Rust.
No invocation retries a capture. 'prepare' uses only the native ABI test double.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import selectors
import signal
import subprocess
import tempfile
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BUILD = Path("/tmp/surf-m2-iq-evaluation")
DECODER = BUILD / "rtl433/src/rtl_433"
RUNNER = BUILD / "rust/release/examples/tx028_capture_probe"
PREPARED = ROOT / ".surf/acceptance/m2-tx028-capture-probe-prepared-2026-11-12.json"
DECODER_SHA = "f67c4114380c15df72ace3a6c7db76467d50b3bf107ded4c605a81ddbcc538aa"
M1_SHA = "ed910c82e572a62a4f5487d3f3665483d3d73b94f44b6b03b8e451b75ba3cba5"
FILES = [
    "Cargo.lock",
    "crates/surf-rf/Cargo.toml",
    "crates/surf-rf/src/lib.rs",
    "crates/surf-rf/src/tx028_decoder.rs",
    "crates/surf-rf/src/tx028_decoder/pulse_diagnostics.rs",
    "crates/surf-rf/src/inspection.rs",
    "crates/surf-rf/src/control.rs",
    "crates/surf-rf/src/native.rs",
    "crates/surf-rf/src/source.rs",
    "crates/surf-rf/src/io_control.rs",
    "crates/surf-rf/src/dsp.rs",
    "crates/surf-rf/src/observation.rs",
    "crates/surf-rf/examples/tx028_capture_probe.rs",
    "crates/surf-rf/examples/tx028_iq_evaluation.rs",
    "crates/surf-rf/examples/support/discovery.rs",
    "crates/surf-rf/examples/support/probe_io.rs",
    "crates/surf-rf/examples/support/tx028_windows.rs",
    "crates/surf-rf/examples/support/tx028_recording.rs",
    "tools/m2/tx028/iq-profile.txt",
    "tools/m2/tx028/pulse-profile.txt",
    "tools/m2/tx028/capture_probe.py",
]


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fingerprints() -> dict[str, str]:
    return {name: sha(ROOT / name) for name in FILES}


@contextmanager
def lease(path: Path):
    # Same flock inode as surf_mcp.receiver_lease. Read-only open avoids changing
    # the existing lock file; exclusive flock also works on a read descriptor.
    with path.expanduser().resolve().open("rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield handle.fileno()


def command(fd: int, duration: float, record_dir: Path | None = None) -> list[str]:
    args = [
        str(RUNNER),
        "--decoder",
        str(DECODER.resolve()),
        "--lease-fd",
        str(fd),
        "--duration-seconds",
        str(duration),
    ]
    if record_dir is not None:
        args.extend(["--record-dir", str(record_dir)])
    return args


def replay_command(recording: Path) -> list[str]:
    return [str(RUNNER), "--decoder", str(DECODER.resolve()), "--replay-dir", str(recording)]


def build_and_check() -> None:
    assert sha(DECODER) == DECODER_SHA, "pinned decoder binary changed"
    subprocess.run(
        [
            "cargo",
            "test",
            "--offline",
            "-p",
            "surf-rf",
            "--features",
            "tx028-live-probe",
            "--example",
            "tx028_capture_probe",
            "--",
            "--test-threads=1",
        ],
        cwd=ROOT,
        check=True,
        timeout=120,
    )
    subprocess.run(
        [
            "cargo",
            "build",
            "--offline",
            "--release",
            "-p",
            "surf-rf",
            "--features",
            "tx028-live-probe",
            "--example",
            "tx028_capture_probe",
            "--target-dir",
            str(BUILD / "rust"),
        ],
        cwd=ROOT,
        check=True,
        timeout=180,
    )
    checks = []
    playback_checks = []
    with tempfile.TemporaryDirectory(prefix="surf-tx028-probe-") as tmp:
        folder = Path(tmp)
        fixture = folder / "synthetic-recording"
        # Only Rust creates, hashes and reads samples. Python sees the path and
        # structured test results; even corrupted-fixture checks remain in Rust.
        subprocess.run(
            [
                "cargo",
                "test",
                "--offline",
                "-p",
                "surf-rf",
                "--features",
                "tx028-live-probe",
                "--example",
                "tx028_capture_probe",
                "recorded_waveform_matches_memory_decode",
                "--",
                "--ignored",
                "--test-threads=1",
            ],
            cwd=ROOT,
            check=True,
            timeout=120,
            env=dict(
                os.environ,
                SURF_TX028_TEST_DECODER=str(DECODER.resolve()),
                SURF_TX028_TEST_FIXTURE_DIR=str(fixture),
            ),
        )
        library = folder / "libhackrf.dylib"
        subprocess.run(
            [
                "cc",
                "-dynamiclib",
                "-fPIC",
                "-std=gnu11",
                "-pthread",
                str(ROOT / "crates/surf-rf/tests/fixtures/hackrf_mock.c"),
                "-o",
                str(library),
            ],
            check=True,
            timeout=30,
        )
        lock = folder / "receiver.lock"
        lock.touch()
        # Playback succeeds with no inherited lease while the receiver is busy.
        # There is no hardware library argument or live capture in this check.
        with lease(lock):
            replay, exit_code = execute_metadata(replay_command(fixture), timeout=15)
        assert exit_code == 0 and replay["source"] == "recorded_iq_playback"
        assert replay["hardware_accessed"] is False and replay["live_receive"] is False
        assert replay["original_capture"]["source"] == "synthetic_fixture"
        assert len(replay["windows"]) == 3
        assert all(w["decoder"]["outcome"] == "decoded_candidate" for w in replay["windows"])
        playback_checks.append(
            {
                "mode": "synthetic_recorded_playback",
                "windows": 3,
                "sample_bytes": 24_000_000,
                "receiver_lease_required": False,
                "sample_io": "rust_only",
                "actual_pinned_decoder": True,
            }
        )
        lifecycle = folder / "lifecycle"
        for mode, expected in [
            ("tone", "completed"),
            ("quiet", "completed"),
            ("disconnect", "failed"),
        ]:
            recording = folder / f"{mode}-recording"
            lifecycle.write_text("")
            env = dict(os.environ, SURF_TEST_RX_MODE=mode, SURF_TEST_LIFECYCLE=str(lifecycle))
            env.pop("SURF_TEST_PROBE_MODE", None)
            with lease(lock) as fd:
                result = subprocess.run(
                    [*command(fd, 0.3, recording), "--hackrf-library", str(library)],
                    pass_fds=(fd,),
                    capture_output=True,
                    text=True,
                    timeout=8,
                    env=env,
                )
            report = json.loads(result.stdout.strip().splitlines()[-1])
            assert report["status"] == expected, report
            assert (result.returncode == 0) == (expected == "completed")
            assert report["source"] == "automated_native_abi_fixture"
            assert report["sample_flow_verified"] == (mode == "tone"), (mode, report)
            assert lifecycle.read_text() == "init\nopen\nstart\nstop\nclose\nexit\n"
            checks.append({"mode": mode, "status": expected, "released": True})
            assert report["recording"]["status"] == "complete"
            restored, replay_exit = execute_metadata(replay_command(recording), timeout=15)
            assert replay_exit == 0 and restored["source"] == "recorded_iq_playback"
            assert restored["original_capture"]["status"] == expected
            assert (
                restored["original_capture"]["final_receiver_health"]
                == report["final_receiver_health"]
            )
            assert len(restored["windows"]) == report["recording"]["window_count"]
            assert lifecycle.read_text() == "init\nopen\nstart\nstop\nclose\nexit\n"
            playback_checks.append(
                {
                    "mode": f"{mode}_recorded_playback",
                    "original_status": expected,
                    "original_health_preserved": True,
                    "extra_native_calls": False,
                }
            )
        lifecycle.write_text("")
        env = dict(os.environ, SURF_TEST_RX_MODE="tone", SURF_TEST_LIFECYCLE=str(lifecycle))
        env.pop("SURF_TEST_PROBE_MODE", None)
        with lease(lock) as fd:
            child = subprocess.Popen(
                [*command(fd, 30.0), "--hackrf-library", str(library)],
                pass_fds=(fd,),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
            )
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(child.stdout, selectors.EVENT_READ)
                    assert selector.select(3), "mock capture never became ready"
                ready = json.loads(child.stdout.readline())
                assert ready["event"] == "listening"
                child.send_signal(signal.SIGTERM)
                stdout, _ = child.communicate(timeout=5)
                assert json.loads(stdout.splitlines()[-1])["status"] == "cancelled"
                assert lifecycle.read_text() == "init\nopen\nstart\nstop\nclose\nexit\n"
                checks.append({"mode": "cancellation", "status": "cancelled", "released": True})
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=3)
        # Busy rejection is cross-process: another open file description must fail.
        with lease(lock):
            try:
                with lease(lock):
                    raise AssertionError("receiver lease allowed overlap")
            except BlockingIOError:
                checks.append({"mode": "lease_busy", "rejected": True})
    assert sha(ROOT / "target/release/surf-rf") == M1_SHA
    prepared = {
        "schema": "surf.tx028_probe_prepared.v1",
        "checked_at": datetime.now(UTC).isoformat(),
        "decoder_sha256": DECODER_SHA,
        "runner_sha256": sha(RUNNER),
        "source_sha256": fingerprints(),
        "automated_native_checks": checks,
        "automated_recording_checks": playback_checks,
        "window_unit_tests_passed": True,
        "m1_executable_unchanged": True,
        "hardware_capture_started": False,
    }
    PREPARED.write_text(json.dumps(prepared, indent=2) + "\n")
    print(
        json.dumps(
            {
                "prepared": str(PREPARED),
                "checks": checks,
                "recording_checks": playback_checks,
                "hardware_accessed": False,
            }
        )
    )


def checked_preparation() -> dict:
    prepared = json.loads(PREPARED.read_text())
    assert fingerprints() == prepared["source_sha256"], "probe source changed; prepare again"
    assert sha(DECODER) == prepared["decoder_sha256"] == DECODER_SHA
    assert sha(RUNNER) == prepared["runner_sha256"], "probe binary changed"
    assert sha(ROOT / "target/release/surf-rf") == M1_SHA
    return prepared


def execute_metadata(args: list[str], *, timeout: float, pass_fds: tuple = ()) -> tuple[dict, int]:
    proc = subprocess.Popen(
        args,
        pass_fds=pass_fds,
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    streams = {"stdout": bytearray(), "stderr": bytearray()}
    pending = bytearray()
    deadline = time.monotonic() + timeout
    try:
        with selectors.DefaultSelector() as selector:
            for name, stream in [("stdout", proc.stdout), ("stderr", proc.stderr)]:
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, selectors.EVENT_READ, name)
            while selector.get_map():
                if time.monotonic() >= deadline:
                    raise TimeoutError("bounded probe deadline exceeded")
                for key, _ in selector.select(0.1):
                    data = os.read(key.fd, 4096)
                    if not data:
                        selector.unregister(key.fileobj)
                        continue
                    streams[key.data].extend(data)
                    limit = 525_312 if key.data == "stdout" else 8192
                    if len(streams[key.data]) > limit:
                        raise ValueError("structured probe output limit exceeded")
                    if key.data == "stdout":
                        pending.extend(data)
                        while b"\n" in pending:
                            line, _, pending = pending.partition(b"\n")
                            event = json.loads(line)
                            if event.get("event") == "listening":
                                print(json.dumps(event), flush=True)
            proc.wait(timeout=3)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=3)
        proc.stdout.close()
        proc.stderr.close()
    if not streams["stdout"].strip():
        # The trusted Rust program emits diagnostics only, never received text/IQ.
        raise RuntimeError(
            streams["stderr"].decode(errors="replace").strip() or "probe produced no report"
        )
    return json.loads(streams["stdout"].splitlines()[-1]), proc.returncode


def fixture_path(path: Path, *, creating: bool) -> Path:
    base = ROOT / ".surf/iq"
    resolved = path.resolve()
    if base.resolve() != base or resolved == base or not resolved.is_relative_to(base):
        raise ValueError("recordings must be beneath the canonical .surf/iq directory")
    if creating:
        if resolved.exists():
            raise ValueError(
                "recording destination must be fresh; existing fixtures are never overwritten"
            )
        resolved.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    elif not resolved.is_dir():
        raise ValueError("recording directory is unavailable")
    return resolved


def save_report(report: dict, prepared: dict, exit_code: int, output: Path) -> None:
    report["probe_provenance"] = prepared
    report["runner_exit_code"] = exit_code
    report["decoder_sha256_after"] = sha(DECODER)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x") as handle:
        handle.write(json.dumps(report, indent=2) + "\n")
    print(
        json.dumps(
            {
                "report": str(output),
                "status": report["status"],
                "windows": report["windows"],
                "recording": report.get("recording"),
                "observations": len(report.get("observations", [])),
                "source": report.get("source"),
            }
        )
    )
    if exit_code:
        raise SystemExit(exit_code)


def run_capture(lock: Path, output: Path, record_dir: Path | None) -> None:
    prepared = checked_preparation()
    if record_dir is not None:
        record_dir = fixture_path(record_dir, creating=True)
        if output.is_relative_to(record_dir):
            raise ValueError("save the capture report outside the fresh recording directory")
    with lease(lock) as fd:
        report, exit_code = execute_metadata(
            command(fd, 30.0, record_dir), timeout=45, pass_fds=(fd,)
        )
    assert report.get("schema") == "surf.tx028_capture_probe.v1"
    save_report(report, prepared, exit_code, output)


def run_replay(recording: Path, output: Path) -> None:
    prepared = checked_preparation()
    recording = fixture_path(recording, creating=False)
    report, exit_code = execute_metadata(replay_command(recording), timeout=15)
    assert report.get("schema") == "surf.tx028_recorded_replay.v1"
    save_report(report, prepared, exit_code, output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "lease-check", "capture", "replay"])
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--record-dir", type=Path, help="capture: save selected IQ locally, max 24 MB"
    )
    parser.add_argument("--recording", type=Path, help="replay: existing local fixture directory")
    args = parser.parse_args()
    if args.record_dir and args.action != "capture":
        parser.error("--record-dir is only valid for capture")
    if args.recording and args.action != "replay":
        parser.error("--recording is only valid for replay")
    lock = Path(os.environ.get("SURF_RECEIVER_LOCK_PATH", Path.home() / ".surf/receiver.lock"))
    if args.action == "prepare":
        build_and_check()
    elif args.action == "lease-check":
        with lease(lock):
            print(json.dumps({"lease_held": True, "path": str(lock)}), flush=True)
            input()  # Development handshake only; never opens hardware.
    else:
        if args.output is None:
            parser.error(f"{args.action} requires a fresh --output path")
        output = args.output.resolve()
        if output.exists():
            parser.error("refusing to overwrite a previous report")
        if args.action == "capture":
            run_capture(lock, output, args.record_dir)
        else:
            if args.recording is None:
                parser.error("replay requires --recording")
            run_replay(args.recording, output)


if __name__ == "__main__":
    main()
