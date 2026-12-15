from __future__ import annotations

import json
import os
import selectors
import signal
import subprocess
import threading
import time
import uuid
from contextlib import ExitStack, suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from surf_analysis import RfEvent, SQLiteEventRepository
from surf_analysis.observations import MAX_LINE_BYTES, integer, number

from .receiver_lease import receiver_lease


@dataclass(frozen=True)
class SurveyRequest:
    start_freq_hz: int
    end_freq_hz: int
    duration_seconds: float
    source: str = "hackrf"
    sample_rate_hz: int = 2_000_000
    fft_size: int = 2048
    dwell_seconds: float = 2.0
    burst_threshold_db: float = 12.0
    dc_suppression_bins: int = 5
    hackrf_transfer_path: str = "/opt/local/bin/hackrf_transfer"


class SurveyManager:
    def __init__(
        self,
        repository: SQLiteEventRepository,
        repo_root: Path,
        cargo_path: str | None = None,
    ) -> None:
        self.repository = repository
        self.repo_root = repo_root
        self.cargo_path = cargo_path
        self.binary = repo_root.resolve() / "target/release/surf-rf"
        self._jobs: dict[str, SurveyJob] = {}
        self._lock = threading.Lock()
        self._closed = False

    def start_survey(self, request: SurveyRequest) -> dict[str, Any]:
        validate_survey_request(request)
        survey_id = f"survey_{uuid.uuid4().hex[:12]}"
        stop_event = threading.Event()
        with self._lock:
            if self._closed:
                raise RuntimeError("survey manager is closed")
            resources = ExitStack()
            try:
                lease = resources.enter_context(receiver_lease())
                if not self.cargo_path and not (
                    self.binary.is_file() and os.access(self.binary, os.X_OK)
                ):
                    raise ValueError("build surf-rf --release first")
                thread = threading.Thread(
                    target=self._run_survey,
                    args=(survey_id, request, stop_event, resources, lease),
                    name="surf-legacy-survey",
                    daemon=False,
                )
                self.repository.create_survey(
                    survey_id=survey_id,
                    start_freq_hz=request.start_freq_hz,
                    end_freq_hz=request.end_freq_hz,
                    duration_seconds=request.duration_seconds,
                )
                self._jobs[survey_id] = SurveyJob(survey_id, request, thread, stop_event)
                thread.start()
            except BaseException:
                resources.close()
                if self._jobs.pop(survey_id, None):
                    self.repository.mark_survey_failed(survey_id, "survey worker could not start")
                raise
        return {
            "survey_id": survey_id,
            "status": "queued",
            "start_freq_hz": request.start_freq_hz,
            "end_freq_hz": request.end_freq_hz,
            "duration_seconds": request.duration_seconds,
            "source": request.source,
        }

    def stop_survey(self, survey_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(survey_id)
            if job is not None:
                job.stop_event.set()
                return {"survey_id": survey_id, "status": "stopping"}
        survey = self.repository.get_survey(survey_id)
        if survey is None:
            raise ValueError(f"unknown survey_id {survey_id!r}")
        return {"survey_id": survey_id, "status": survey["status"]}

    def close(self) -> None:
        with self._lock:
            self._closed = True
            jobs = list(self._jobs.values())
            for job in jobs:
                job.stop_event.set()
        for job in jobs:
            job.thread.join(timeout=15)
            if job.thread.is_alive():
                raise RuntimeError("legacy survey shutdown exceeded its deadline")

    def get_status(self, survey_id: str) -> dict[str, Any]:
        survey = self.repository.get_survey(survey_id)
        if survey is None:
            raise ValueError(f"unknown survey_id {survey_id!r}")

        events = self.repository.events_for_survey(survey_id)
        with self._lock:
            job = self._jobs.get(survey_id)
            if job and job.stop_event.is_set():
                survey["status"] = "stopping"
        now = survey.get("completed_at") or time.time()
        started_at = survey.get("started_at")
        duration_seconds = float(survey["duration_seconds"])
        elapsed_seconds = max(0.0, now - float(started_at)) if started_at else 0.0
        progress = min(1.0, elapsed_seconds / duration_seconds) if duration_seconds else 1.0

        return {
            **survey,
            "event_count": len(events),
            "elapsed_seconds": round(elapsed_seconds, 3),
            "progress": round(progress, 3),
        }

    def get_results(self, survey_id: str) -> dict[str, Any]:
        return self.repository.survey_results(survey_id)

    def _run_survey(
        self,
        survey_id: str,
        request: SurveyRequest,
        stop_event: threading.Event,
        resources: ExitStack,
        lease: int,
    ) -> None:
        error = None
        try:
            with resources:
                centers = plan_center_frequencies(
                    request.start_freq_hz, request.end_freq_hz, request.sample_rate_hz
                )
                self.repository.mark_survey_running(survey_id)
                deadline = time.monotonic() + request.duration_seconds
                index = 0
                while not stop_event.is_set():
                    start = time.monotonic()
                    dwell = min(request.dwell_seconds, deadline - start)
                    if dwell < 0.001:
                        break
                    self._capture_dwell(
                        survey_id, request, centers[index], dwell, stop_event, lease
                    )
                    # The simulator can produce a full dwell faster than real time.
                    stop_event.wait(max(0.0, start + dwell - time.monotonic()))
                    index = (index + 1) % len(centers)
        except Exception as exc:
            # Never persist child diagnostics. Partial events remain queryable.
            error = f"legacy survey failed ({type(exc).__name__})"

        # A terminal status means the receiver and lease have both been released.
        with self._lock:
            try:
                if error:
                    self.repository.mark_survey_failed(survey_id, error)
                elif stop_event.is_set():
                    self.repository.mark_survey_stopped(survey_id)
                else:
                    self.repository.mark_survey_completed(survey_id)
            finally:
                self._jobs.pop(survey_id, None)

    def _capture_dwell(
        self,
        survey_id: str,
        request: SurveyRequest,
        center_freq_hz: int,
        dwell_seconds: float,
        stop_event: threading.Event,
        lease: int,
    ) -> None:
        frames = frames_for_dwell(dwell_seconds, request.sample_rate_hz, request.fft_size)
        command = self._surf_rf_command(request, center_freq_hz, frames)
        command.extend(["--duration-seconds", str(dwell_seconds)])
        deadline = time.monotonic() + dwell_seconds + 2
        process = subprocess.Popen(
            command,
            cwd=self.repo_root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            pass_fds=(lease,),
        )
        assert process.stdout is not None
        pending = bytearray()
        try:
            with process.stdout, selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while not stop_event.is_set():
                    if time.monotonic() >= deadline:
                        raise TimeoutError("receiver exceeded dwell deadline")
                    if not selector.get_map():
                        if process.poll() is None:
                            stop_event.wait(0.05)
                            continue
                        if process.returncode != 0:
                            raise RuntimeError("receiver failed")
                        return
                    if not selector.select(0.05):
                        continue
                    chunk = os.read(process.stdout.fileno(), 4096)
                    if not chunk:
                        if pending:
                            raise ValueError("truncated receiver event")
                        selector.unregister(process.stdout)
                        continue
                    pending.extend(chunk)
                    while b"\n" in pending and not stop_event.is_set():
                        line, _, pending = pending.partition(b"\n")
                        if len(line) > MAX_LINE_BYTES:
                            raise ValueError("oversized receiver event")
                        event = RfEvent.from_json(json.loads(line))
                        if event.source != request.source:
                            raise ValueError("receiver source changed")
                        if request.start_freq_hz <= event.frequency_hz <= request.end_freq_hz:
                            self.repository.add_event(event, survey_id=survey_id)
                    if len(pending) > MAX_LINE_BYTES:
                        raise ValueError("oversized receiver event")
        finally:
            # A CLI dwell owns its own process group, including hackrf_transfer.
            if process.returncode != 0:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGINT)
                with suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=1)
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=2)

    def _surf_rf_command(
        self,
        request: SurveyRequest,
        center_freq_hz: int,
        frames: int,
    ) -> list[str]:
        command = (
            [self.cargo_path, "run", "-p", "surf-rf", "--quiet", "--"]
            if self.cargo_path
            else [str(self.binary)]
        )
        command.extend(
            [
                "--source",
                request.source,
                "--center-freq-hz",
                str(center_freq_hz),
                "--sample-rate-hz",
                str(request.sample_rate_hz),
                "--fft-size",
                str(request.fft_size),
                "--burst-threshold-db",
                str(request.burst_threshold_db),
                "--dc-suppression-bins",
                str(request.dc_suppression_bins),
                "--frames",
                str(frames),
            ]
        )
        if request.source == "hackrf":
            command.extend(["--hackrf-transfer-path", request.hackrf_transfer_path])
        return command


@dataclass(frozen=True)
class SurveyJob:
    survey_id: str
    request: SurveyRequest
    thread: threading.Thread
    stop_event: threading.Event

    def as_dict(self) -> dict[str, Any]:
        return {
            "survey_id": self.survey_id,
            "request": asdict(self.request),
            "alive": self.thread.is_alive(),
        }


def plan_center_frequencies(start_freq_hz: int, end_freq_hz: int, sample_rate_hz: int) -> list[int]:
    integer(sample_rate_hz, "sample_rate_hz", 2_000_000, 20_000_000)
    span_hz = end_freq_hz - start_freq_hz
    if span_hz <= sample_rate_hz:
        return [(start_freq_hz + end_freq_hz) // 2]

    usable_bandwidth_hz = int(sample_rate_hz * 0.75)
    first_center = start_freq_hz + sample_rate_hz // 2
    last_center = end_freq_hz - sample_rate_hz // 2
    centers: list[int] = []
    center = first_center

    while center <= last_center:
        centers.append(center)
        center += usable_bandwidth_hz

    if not centers or centers[-1] < last_center:
        centers.append(last_center)

    return centers


def frames_for_dwell(dwell_seconds: float, sample_rate_hz: int, fft_size: int) -> int:
    frames_per_second = sample_rate_hz / fft_size
    return max(1, int(dwell_seconds * frames_per_second))


def validate_survey_request(request: SurveyRequest) -> None:
    integer(request.start_freq_hz, "start_freq_hz", 1, 6_000_000_000)
    integer(request.end_freq_hz, "end_freq_hz", request.start_freq_hz + 1, 6_000_000_000)
    number(request.duration_seconds, "duration_seconds", 0.1, 1800)
    if request.source not in ("hackrf", "simulated"):
        raise ValueError("source must be 'hackrf' or 'simulated'")
    integer(request.sample_rate_hz, "sample_rate_hz", 2_000_000, 20_000_000)
    fft_size = integer(request.fft_size, "fft_size", 128, 65536)
    if fft_size & (fft_size - 1):
        raise ValueError("fft_size must be a power of two")
    number(request.dwell_seconds, "dwell_seconds", 0.1, 10)
    number(request.burst_threshold_db, "burst_threshold_db", 0.001, 200)
    integer(request.dc_suppression_bins, "dc_suppression_bins", 0, fft_size // 2 - 1)
