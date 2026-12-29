"""Supervise one private, optional inference process. No sample reader here."""

from __future__ import annotations

import json
import os
import selectors
import subprocess
import sys
import threading
import time
from contextlib import suppress
from dataclasses import asdict
from typing import IO, Any

from surf_analysis.amc import Config
from surf_analysis.observation_store import ObservationRepository

RESULT_TIMEOUT = 10.0
MAX_BATCH_BYTES = 64 * 1024


class ModulationWorker:
    def __init__(self, eligible: bool) -> None:
        self.receiver_input: IO[bytes] | int = subprocess.DEVNULL
        self.receiver_env: dict[str, str] | None = None
        self.process: subprocess.Popen[bytes] | None = None
        self.requested = eligible and bool(os.getenv("SURF_AMC_CONFIG"))
        if not self.requested:
            return
        try:
            self.config = Config.from_env()
            if not self.config.enabled:
                self.requested = False
                return
            self.process = subprocess.Popen(
                [sys.executable, "-I", "-B", "-m", "surf_analysis.amc.worker"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=dict(
                    os.environ,
                    OMP_NUM_THREADS="1",
                    OPENBLAS_NUM_THREADS="1",
                    SURF_PRIVATE_AMC_SETTINGS=json.dumps(asdict(self.config)),
                ),
            )
            assert self.process.stdin is not None
            # Only the write end is inherited by Rust. No extra fd or worker
            # argument is available to the public receiver command.
            self.receiver_input = self.process.stdin
            self.receiver_env = dict(
                os.environ, SURF_AMC_PIPE_INTERVAL=str(self.config.min_interval_seconds)
            )
        except Exception:
            # Bad local settings or a missing interpreter must not prevent RX.
            return

    def _receive(
        self, repository: ObservationRepository, run_id: str, stop: threading.Event
    ) -> Any:
        assert self.process is not None and self.process.stdout is not None
        deadline = time.monotonic() + RESULT_TIMEOUT
        heartbeat = 0.0
        data = bytearray()
        with selectors.DefaultSelector() as selector:
            selector.register(self.process.stdout, selectors.EVENT_READ)
            while time.monotonic() < deadline and not stop.is_set():
                if time.monotonic() >= heartbeat:
                    repository.heartbeat(run_id)
                    if repository.stop_requested(run_id):
                        stop.set()
                        break
                    heartbeat = time.monotonic() + 1
                if not selector.select(timeout=0.05):
                    continue
                chunk = os.read(self.process.stdout.fileno(), 4096)
                if not chunk:
                    if self.process.wait(timeout=0.25) != 0:
                        raise ValueError("worker failed")
                    return json.loads(data)
                data.extend(chunk)
                if len(data) > MAX_BATCH_BYTES:
                    raise ValueError("oversized worker response")
        raise TimeoutError

    def finish(
        self,
        repository: ObservationRepository,
        run_id: str,
        status: str,
        summary: dict[str, Any] | None,
        stop: threading.Event,
    ) -> None:
        try:
            if not self.requested or summary is None or status != "completed":
                return
            summary["amc"] = {"status": "error", "stored": 0}
            receiver = summary["receiver"]
            if (
                summary["sample_discontinuities"]
                or receiver["dropped_samples"]
                or receiver["invalid_transfers"]
            ):
                summary["amc"]["status"] = "low_quality"
                return
            if self.process is None or self.process.stdin is None:
                return
            self.process.stdin.close()
            results = self._receive(repository, run_id, stop)
            stored = repository.attach_classifications(
                run_id, summary["capture_id"], self.config.model, results
            )
            state = "completed" if results else "no_windows"
            errors = sum(item["status"] == "error" for item in results)
            if errors:
                state = "error" if errors == len(results) else "partial"
            summary["amc"] = {"status": state, "stored": stored}
        except TimeoutError:
            assert summary is not None
            summary["amc"]["status"] = "cancelled" if stop.is_set() else "timeout"
        except Exception:
            # Reject the supplemental batch without changing the receiver's outcome.
            pass
        finally:
            if self.process is not None:
                with suppress(OSError, subprocess.TimeoutExpired):
                    if self.process.poll() is None:
                        self.process.kill()
                    self.process.wait(timeout=0.5)
                for stream in (self.process.stdin, self.process.stdout):
                    if stream is not None:
                        with suppress(OSError):
                            stream.close()
