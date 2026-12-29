"""Supervise one Rust observation stream without receiving or recording IQ."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import selectors
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from surf_analysis.inspection import SYNTHETIC_KINDS
from surf_analysis.observation_store import ObservationRepository
from surf_analysis.observations import (
    MAX_LINE_BYTES,
    UNSUPPORTED_METADATA_SCHEMA_ERROR,
    UnsupportedMetadataSchema,
    integer,
    number,
    validate_summary,
)
from surf_analysis.sweep import MAX_DWELLS, plan_centers
from surf_analysis.watch import FrequencyWatch
from surf_analysis.wide_inspection import LIVE_ROW_SCHEMA

from .modulation import ModulationWorker
from .receiver_lease import ReceiverSession, receiver_lease

if TYPE_CHECKING:
    from .live_waterfall import LiveWaterfall

REPO_ROOT = Path(__file__).resolve().parents[3]


def observation_db_path() -> Path:
    return Path(
        os.environ.get("SURF_OBSERVATION_DB_PATH", REPO_ROOT / ".surf" / "observations.sqlite3")
    )


@contextmanager
def receiver_lock(path: Path) -> Iterator[None]:
    with path.with_suffix(path.suffix + ".lock").open("a+b") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("an observation collector already owns this database") from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def capture_command(
    binary: Path,
    source: str,
    settings: dict[str, Any],
    duration_seconds: float | None = None,
) -> list[str]:
    if source not in ("hackrf-native", "simulated"):
        raise ValueError("source must be hackrf-native or simulated")
    if duration_seconds is not None:
        number(duration_seconds, "duration_seconds", 0.001, 86400)
    integer(settings.get("center_freq_hz"), "center_freq_hz", 0, 6_000_000_000)
    integer(settings.get("sample_rate_hz"), "sample_rate_hz", 2_000_000, 20_000_000)
    fft = integer(settings.get("fft_size"), "fft_size", 128, 65536)
    if fft & (fft - 1):
        raise ValueError("fft_size must be a power of two")
    integer(settings.get("dc_suppression_bins"), "dc_suppression_bins", 0, fft // 2 - 1)
    number(settings.get("burst_threshold_db"), "burst_threshold_db", 0.001, 200)
    integer(settings.get("observation_min_detections"), "observation_min_detections", 1, 1_000_000)
    number(settings.get("observation_confirm_snr_db"), "observation_confirm_snr_db", 0.001, 200)
    binary = binary.expanduser().resolve()
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise ValueError(
            "build surf-rf --release first, or set --rf-binary to a trusted executable"
        )
    inspecting = "inspect_frequency_hz" in settings
    wide_inspecting = "wide_frequency_hz" in settings
    sweeping = "sweep_start_hz" in settings
    fixture_kind = settings.get("simulated_inspection_kind")
    if "simulated_inspection_kind" in settings and (
        source != "simulated"
        or not inspecting
        or not isinstance(fixture_kind, str)
        or fixture_kind not in SYNTHETIC_KINDS
    ):
        raise ValueError("synthetic fixture requires simulated inspection")
    if sum((inspecting, wide_inspecting, sweeping)) > 1:
        raise ValueError("inspection and sweep cannot share a capture")
    if inspecting:
        frequency = integer(
            settings["inspect_frequency_hz"], "inspect_frequency_hz", 0, 6_000_000_000
        )
        bandwidth = integer(
            settings.get("inspect_bandwidth_hz"), "inspect_bandwidth_hz", 10000, 40000
        )
        number(duration_seconds, "duration_seconds", 0.1, 30)
        distance = abs(frequency - settings["center_freq_hz"])
        if (
            not bandwidth / 2 + 25000
            < distance
            < settings["sample_rate_hz"] * 3 / 8 - bandwidth / 2
        ):
            raise ValueError("inspection channel overlaps DC or filter edges")
    if wide_inspecting:
        frequency = integer(
            settings["wide_frequency_hz"], "wide_frequency_hz", 1_000_000, 6_000_000_000
        )
        span = integer(settings.get("wide_span_hz"), "wide_span_hz", 100_000, 200_000)
        integer(settings["center_freq_hz"], "center_freq_hz", 1_000_000, 6_000_000_000)
        if not 1_000_000 + span / 2 <= frequency <= 6_000_000_000 - span / 2:
            raise ValueError("wide span must lie within 1 MHz..6 GHz")
        if settings["sample_rate_hz"] != 8_000_000 or fft != 4096:
            raise ValueError("wide inspection requires 8 MS/s and FFT size 4096")
        number(duration_seconds, "duration_seconds", 1, 300)
        distance = abs(frequency - settings["center_freq_hz"])
        if not span / 2 + 25_000 < distance < 3_000_000 - span / 2:
            raise ValueError("wide channel overlaps DC or filter edges")
    if sweeping:
        if source not in ("hackrf-native", "simulated"):
            raise ValueError("sweep requires native or simulated receiver")
        centers, _ = plan_centers(
            settings["sweep_start_hz"], settings["sweep_end_hz"], settings["sample_rate_hz"]
        )
        if settings["center_freq_hz"] != centers[0]:
            raise ValueError("sweep center must match the first planned tuning")
        adaptive = "sweep_scan_seconds" in settings
        if adaptive != ("sweep_target_seconds" in settings):
            raise ValueError("adaptive sweep requires scan and target seconds together")
        if adaptive:
            scan = number(settings["sweep_scan_seconds"], "sweep_scan_seconds", 0.25, 2)
            number(settings["sweep_target_seconds"], "sweep_target_seconds", 0.1, 10)
            dwell = number(settings["sweep_dwell_seconds"], "sweep_dwell_seconds", 0.75, 10)
            number(dwell - scan, "hold_seconds", 0.5, 5)
            if settings["sample_rate_hz"] != 8_000_000:
                raise ValueError("adaptive sweep requires 8 MS/s")
        else:
            number(settings["sweep_dwell_seconds"], "sweep_dwell_seconds", 1, 10)
        number(duration_seconds, "duration_seconds", 1, 1800)
    command = [
        str(binary),
        "--source",
        source,
        "--output",
        "sweep"
        if sweeping
        else "wide-inspection"
        if wide_inspecting
        else "inspection"
        if inspecting
        else "observations",
    ]
    for name, value in settings.items():
        command.extend(["--" + name.replace("_", "-"), str(value)])
    if duration_seconds is not None:
        command.extend(["--duration-seconds", str(duration_seconds)])
    return command


@dataclass(frozen=True)
class CaptureReservation:
    run_id: str
    command: list[str]
    lease_fd: int
    preview: LiveWaterfall | None = None


@contextmanager
def reserve_capture(
    repository: ObservationRepository,
    binary: Path,
    source: str,
    settings: dict[str, Any],
    duration_seconds: float | None,
    watch: FrequencyWatch | None = None,
    lock_path: Path | None = None,
    *,
    live: bool = False,
    session: ReceiverSession | None = None,
) -> Iterator[CaptureReservation]:
    if type(live) is not bool or (live and "wide_frequency_hz" not in settings):
        raise ValueError("live preview requires a wide inspection")
    command = capture_command(binary, source, settings, duration_seconds)
    lease = session.borrow() if session is not None else receiver_lease(lock_path)
    with lease as lease_fd, receiver_lock(repository.path):
        run_id = repository.start_capture(
            "hackrf" if source == "hackrf-native" else source, settings, duration_seconds, watch
        )
        preview = None
        try:
            if live:
                from .live_waterfall import LiveWaterfall

                preview = LiveWaterfall(repository, run_id)
                command.append("--live-waterfall")
            yield CaptureReservation(run_id, command, lease_fd, preview)
        finally:
            # Only affects a still-running row, including startup/worker exceptions.
            repository.finish_capture(
                run_id, "failed", error="collector ended without final status"
            )
            if preview:
                preview.finish()


def collect(
    repository: ObservationRepository,
    binary: Path,
    source: str,
    settings: dict[str, Any],
    duration_seconds: float | None = None,
    stop: threading.Event | None = None,
    *,
    lock_path: Path | None = None,
    _reservation: CaptureReservation | None = None,
) -> dict[str, Any]:
    stop = stop or threading.Event()
    reservation_context = (
        nullcontext(_reservation)
        if _reservation is not None
        else reserve_capture(
            repository, binary, source, settings, duration_seconds, lock_path=lock_path
        )
    )
    with reservation_context as reservation:
        run_id, command = reservation.run_id, reservation.command
        process: subprocess.Popen[bytes] | None = None
        summary: dict[str, Any] | None = None
        status = "failed"
        error: str | None = None
        inspection_received = False
        inspecting = "inspect_frequency_hz" in settings
        wide_inspecting = "wide_frequency_hz" in settings
        sweeping = "sweep_start_hz" in settings
        sweep_received = 0
        sweep_frames = 0
        worker = ModulationWorker(
            duration_seconds is not None and not (inspecting or wide_inspecting or sweeping)
        )
        try:
            # Keep exclusive radio ownership through the child's exit even if
            # its MCP parent is killed before the capture deadline.
            process = subprocess.Popen(
                command,
                stdin=worker.receiver_input,
                env=worker.receiver_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                pass_fds=(reservation.lease_fd,),
            )
            assert process.stdout is not None and process.stderr is not None
            buffers = {"stdout": bytearray(), "stderr": bytearray()}
            stop_at: float | None = None
            sent_stop_signal = False
            received_output = False
            started = last_heartbeat = time.monotonic()
            with selectors.DefaultSelector() as selector:
                for name, stream in (("stdout", process.stdout), ("stderr", process.stderr)):
                    os.set_blocking(stream.fileno(), False)
                    selector.register(stream, selectors.EVENT_READ, name)
                while selector.get_map():
                    now = time.monotonic()
                    if duration_seconds is not None and now - started > duration_seconds + 5:
                        raise RuntimeError("receiver exceeded its capture deadline")
                    if stop.is_set() and stop_at is None:
                        if process.poll() is None:
                            process.send_signal(signal.SIGINT)
                            sent_stop_signal = True
                        stop_at = now
                    if stop_at is not None and now - stop_at > 3:
                        raise RuntimeError("receiver did not stop within the shutdown budget")
                    if now - last_heartbeat >= 1:
                        repository.heartbeat(run_id)
                        if repository.stop_requested(run_id):
                            stop.set()
                        last_heartbeat = now
                    for key, _ in selector.select(timeout=0.1):
                        chunk = os.read(key.fd, 4096)
                        name = str(key.data)
                        buffer = buffers[name]
                        if not chunk:
                            selector.unregister(key.fileobj)
                            if buffer:
                                raise ValueError("incomplete receiver output line")
                            continue
                        received_output = True
                        buffer.extend(chunk)
                        while b"\n" in buffer:
                            line, _, rest = buffer.partition(b"\n")
                            buffer[:] = rest
                            if len(line) > MAX_LINE_BYTES:
                                raise ValueError("receiver output exceeds line-size limit")
                            if not line.strip():
                                continue
                            if name == "stdout":
                                if sweeping:
                                    if sweep_received >= MAX_DWELLS:
                                        raise ValueError("sweep exceeded dwell budget")
                                    dwell = repository.add_sweep_dwell(run_id, json.loads(line))
                                    sweep_received += 1
                                    sweep_frames += dwell["processed_frames"]
                                elif inspecting or wide_inspecting:
                                    if inspection_received:
                                        raise ValueError("duplicate inspection report")
                                    if wide_inspecting:
                                        item = json.loads(line)
                                        if (
                                            reservation.preview is not None
                                            and isinstance(item, dict)
                                            and item.get("schema_version") == LIVE_ROW_SCHEMA
                                        ):
                                            reservation.preview.push(item)
                                            continue
                                        repository.add_wide_inspection(run_id, item)
                                    else:
                                        repository.add_inspection(run_id, json.loads(line))
                                    inspection_received = True
                                else:
                                    repository.upsert(run_id, json.loads(line))
                            else:
                                # Non-JSON diagnostics are drained, never retained or echoed.
                                try:
                                    item = json.loads(line)
                                except (ValueError, UnicodeDecodeError):
                                    continue
                                if isinstance(item, dict) and item.get("type") == "capture_summary":
                                    if summary is not None:
                                        raise ValueError("duplicate capture summary")
                                    summary = validate_summary(item)
                        if len(buffer) > MAX_LINE_BYTES:
                            raise ValueError("receiver output exceeds line-size limit")
            code = process.wait(timeout=3)
            if sent_stop_signal and code == -signal.SIGINT and not received_output:
                # A requested stop can reach the child before its handler is installed.
                status = "cancelled"
            elif code != 0 or summary is None or summary["status"] == "failed":
                raise RuntimeError("receiver failed or exited without a valid capture summary")
            elif summary["output_incomplete"] or summary["unwritten_final_observations"]:
                raise RuntimeError("receiver reported incomplete observation output")
            elif (inspecting or wide_inspecting) and not inspection_received:
                raise RuntimeError("receiver exited without an inspection report")
            elif sweeping and (
                (summary["status"] == "completed" and not sweep_received)
                or summary["processed_frames"] != sweep_frames
            ):
                raise RuntimeError("receiver exited without complete sweep dwell records")
            else:
                status = str(summary["status"])
        except UnsupportedMetadataSchema:
            error = UNSUPPORTED_METADATA_SCHEMA_ERROR
        except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
            # Fixed diagnostic category only: untrusted output may contain arbitrary data.
            error = f"collection failed ({type(exc).__name__}); no raw diagnostics retained"
        finally:
            if process is not None:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=2)
                for pipe in (process.stdout, process.stderr):
                    if pipe is not None:
                        pipe.close()
            worker.finish(repository, run_id, status, summary, stop)
            try:
                repository.finish_capture(run_id, status, summary, error)
            except (ValueError, sqlite3.Error):
                repository.finish_capture(
                    run_id,
                    "failed",
                    error=error or "invalid or unstorable capture summary",
                )
        return repository.receiver_status(run_id)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Collect bounded SURF observation metadata; never IQ"
    )
    parser.add_argument("--source", choices=["hackrf-native", "simulated"], default="hackrf-native")
    parser.add_argument("--rf-binary", type=Path, default=REPO_ROOT / "target/release/surf-rf")
    parser.add_argument("--db", type=Path, default=observation_db_path())
    parser.add_argument("--duration-seconds", type=float)
    parser.add_argument("--center-freq-hz", type=int, default=304500000)
    parser.add_argument("--sample-rate-hz", type=int, default=8000000)
    parser.add_argument("--fft-size", type=int, default=2048)
    parser.add_argument("--burst-threshold-db", type=float, default=18.0)
    parser.add_argument("--dc-suppression-bins", type=int, default=5)
    parser.add_argument("--observation-min-detections", type=int, default=3)
    parser.add_argument("--observation-confirm-snr-db", type=float, default=30.0)
    args = vars(parser.parse_args())
    source, binary, db, duration = (
        args.pop(k) for k in ("source", "rf_binary", "db", "duration_seconds")
    )
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        result = collect(ObservationRepository(db), binary, source, args, duration, stop)
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        print(f"collector setup failed ({type(exc).__name__})", file=sys.stderr)
        raise SystemExit(1) from None
    print(json.dumps(result, allow_nan=False))
    if result["status"] == "failed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
