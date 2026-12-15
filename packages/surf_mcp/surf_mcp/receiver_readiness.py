"""Check the configured receiver without starting a capture."""

from __future__ import annotations

import json
import os
import selectors
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Literal

from .receiver_lease import ReceiverBusyError, receiver_lease

ReceiverSource = Literal["hackrf-native", "simulated"]

PROBE_TIMEOUT_SECONDS = 5.0
PROBE_CLEANUP_TIMEOUT_SECONDS = 1.0
MAX_PROBE_OUTPUT_BYTES = 512
PROBE_SCHEMA = "surf.receiver_probe.v1"

_RECEIVE_TASKS = (
    "start_monitoring",
    "start_investigation",
    "start_native_sweep",
    "start_adaptive_sweep",
    "start_signal_inspection",
    "start_wide_inspection",
    "start_frequency_watch",
)

_BOARD_NAMES = {0: "Jellybean", 1: "Jawbreaker", 2: "HackRF One", 3: "rad1o", 4: "HackRF One"}

_NATIVE_OUTCOMES = {
    "ready": (
        "ready",
        "Connect an antenna for your band and choose a frequency for a short monitoring session.",
    ),
    "library_unavailable": (
        "library_unavailable",
        "Install or repair libhackrf and its dependencies on the SURF host, then check again.",
    ),
    "initialization_failed": (
        "check_failed",
        "Check the host's USB access and libhackrf installation, then retry.",
    ),
    "no_device": (
        "no_device",
        "Connect the HackRF to the SURF host with a USB data cable, then check again.",
    ),
    "device_busy": ("busy", "Close other SDR applications using the HackRF, then retry."),
    "device_open_failed": (
        "check_failed",
        "Check the HackRF's USB connection and permissions, close other SDR apps, and retry.",
    ),
    "cleanup_failed": ("check_failed", "Reconnect the HackRF and check again before receiving."),
}
_OUTCOMES = {
    **_NATIVE_OUTCOMES,
    "simulated": ("simulated", "Choose a band and request a short simulated sweep."),
    "busy": ("busy", "Wait for the current SURF receiver task to finish, then check again."),
    "missing_binary": (
        "missing_binary",
        "Build the SURF receiver with cargo build --release -p surf-rf, then check again.",
    ),
    "binary_not_executable": (
        "check_failed",
        "Rebuild the configured SURF receiver executable, then check again.",
    ),
    "lease_unavailable": (
        "check_failed",
        "Check that SURF can access its receiver lock file, then retry.",
    ),
    "probe_timeout": ("check_failed", "Check the receiver setup and retry the readiness check."),
    "probe_execution_failed": (
        "check_failed",
        "Check the configured SURF executable and rebuild it from the current checkout if needed.",
    ),
    "probe_cleanup_failed": (
        "check_failed",
        "Wait for the receiver check to exit, then retry.",
    ),
    "invalid_probe_output": (
        "check_failed",
        "Rebuild the SURF receiver from the same checkout as the server and check again.",
    ),
}


def check_receiver(
    binary: Path, source: ReceiverSource, lock_path: Path | None = None
) -> dict[str, Any]:
    if source not in ("hackrf-native", "simulated"):
        raise ValueError("source must be hackrf-native or simulated")
    board_id = None
    try:
        with receiver_lease(lock_path) as lease_fd:
            code, board_id = _run_probe(binary.absolute(), source, lease_fd)
    except ReceiverBusyError:
        code = "busy"
    except OSError:
        code = "lease_unavailable"

    status, next_step = _OUTCOMES[code]
    receiver = None
    if status == "ready":
        receiver = {
            "family": "HackRF",
            "model": _BOARD_NAMES.get(board_id) if board_id is not None else None,
            "board_id": board_id,
        }
    return {
        "schema_version": "surf.receiver_readiness.v1",
        "checked_at": time.time(),
        "source": source,
        "status": status,
        "reason": code if status not in ("ready", "simulated") else None,
        "receiver": receiver,
        "receive_tasks": list(_RECEIVE_TASKS) if status in ("ready", "simulated") else [],
        "protocol_decoding": "unavailable",
        "sample_flow_verified": False,
        "raw_iq_exposed": False,
        "next_step": next_step,
    }


def _run_probe(binary: Path, source: ReceiverSource, lease_fd: int) -> tuple[str, int | None]:
    deadline = time.monotonic() + PROBE_TIMEOUT_SECONDS
    try:
        if not binary.is_file():
            return "missing_binary", None
        if not os.access(binary, os.X_OK):
            return "binary_not_executable", None
        process = subprocess.Popen(
            [str(binary), "--source", source, "--output", "receiver-check"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            pass_fds=(lease_fd,),
        )
    except OSError:
        return "probe_execution_failed", None

    try:
        result = _read_probe(process, source, deadline)
    except subprocess.TimeoutExpired:
        result = "probe_timeout", None
    except OSError:
        result = "probe_execution_failed", None
    finally:
        cleaned_up = _finish_probe(process)
    return result if cleaned_up else ("probe_cleanup_failed", None)


def _read_probe(
    process: subprocess.Popen[bytes], source: ReceiverSource, deadline: float
) -> tuple[str, int | None]:
    assert process.stdout is not None
    payload = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(remaining):
                return "probe_timeout", None
            limit = MAX_PROBE_OUTPUT_BYTES + 1 - len(payload)
            chunk = os.read(process.stdout.fileno(), limit)
            if not chunk:
                break
            payload.extend(chunk)
            if len(payload) > MAX_PROBE_OUTPUT_BYTES:
                return "invalid_probe_output", None
    if process.wait(timeout=max(0.0, deadline - time.monotonic())) != 0:
        return "probe_execution_failed", None
    return _validate_probe(payload, source)


def _finish_probe(process: subprocess.Popen[bytes]) -> bool:
    assert process.stdout is not None
    try:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=PROBE_CLEANUP_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        # The child holds the inherited lease fd while it is still alive.
        threading.Thread(
            target=process.wait, name="surf-receiver-check-reaper", daemon=True
        ).start()
        return False
    finally:
        process.stdout.close()
    return True


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate probe field")
    return result


def _validate_probe(payload: bytearray, source: ReceiverSource) -> tuple[str, int | None]:
    invalid = "invalid_probe_output", None
    try:
        record = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique_object)
    except ValueError:
        return invalid
    if not isinstance(record, dict) or record.keys() != {"schema_version", "status", "board_id"}:
        return invalid
    if record["schema_version"] != PROBE_SCHEMA:
        return invalid
    code = record["status"]
    board_id = record["board_id"]
    allowed = _NATIVE_OUTCOMES if source == "hackrf-native" else ("simulated",)
    if not isinstance(code, str) or code not in allowed:
        return invalid
    if board_id is not None and (
        code != "ready" or type(board_id) is not int or not 0 <= board_id < 255
    ):
        return invalid
    return code, board_id
