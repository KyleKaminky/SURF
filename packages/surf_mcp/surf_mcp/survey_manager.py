from __future__ import annotations

import json
import subprocess
import threading
import time
import uuid
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from surf_analysis import RfEvent, SQLiteEventRepository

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
        self.cargo_path = cargo_path or default_cargo_path()
        self._jobs: dict[str, SurveyJob] = {}
        self._lock = threading.Lock()

    def start_survey(self, request: SurveyRequest) -> dict[str, Any]:
        validate_survey_request(request)
        resources = ExitStack()
        resources.enter_context(receiver_lease())
        survey_id = f"survey_{uuid.uuid4().hex[:12]}"
        try:
            self.repository.create_survey(
                survey_id=survey_id,
                start_freq_hz=request.start_freq_hz,
                end_freq_hz=request.end_freq_hz,
                duration_seconds=request.duration_seconds,
            )
        except BaseException:
            resources.close()
            raise

        stop_event = threading.Event()
        thread = threading.Thread(
            target=self._run_survey,
            args=(survey_id, request, stop_event, resources),
            daemon=True,
        )
        job = SurveyJob(survey_id=survey_id, request=request, thread=thread, stop_event=stop_event)

        with self._lock:
            self._jobs[survey_id] = job

        try:
            thread.start()
        except BaseException:
            with self._lock:
                self._jobs.pop(survey_id, None)
            resources.close()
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

        if job is None:
            survey = self.repository.get_survey(survey_id)
            if survey is None:
                raise ValueError(f"unknown survey_id {survey_id!r}")
            return {"survey_id": survey_id, "status": survey["status"]}

        job.stop_event.set()
        self.repository.mark_survey_stopped(survey_id)
        return {"survey_id": survey_id, "status": "stopping"}

    def get_status(self, survey_id: str) -> dict[str, Any]:
        survey = self.repository.get_survey(survey_id)
        if survey is None:
            raise ValueError(f"unknown survey_id {survey_id!r}")

        events = self.repository.events_for_survey(survey_id)
        now = time.time()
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
    ) -> None:
        deadline = time.monotonic() + request.duration_seconds
        last_error: str | None = None

        try:
            centers = plan_center_frequencies(
                request.start_freq_hz,
                request.end_freq_hz,
                request.sample_rate_hz,
            )
            self.repository.mark_survey_running(survey_id)
            while time.monotonic() < deadline and not stop_event.is_set():
                remaining = deadline - time.monotonic()
                dwell_seconds = min(request.dwell_seconds, remaining)
                if dwell_seconds <= 0:
                    break

                for center_freq_hz in centers:
                    if time.monotonic() >= deadline or stop_event.is_set():
                        break
                    try:
                        self._capture_dwell(
                            survey_id=survey_id,
                            request=request,
                            center_freq_hz=center_freq_hz,
                            dwell_seconds=dwell_seconds,
                        )
                    except RuntimeError as exc:
                        last_error = str(exc)

            survey = self.repository.get_survey(survey_id)
            if survey and survey["status"] == "stopped":
                return
            if last_error and not self.repository.events_for_survey(survey_id):
                self.repository.mark_survey_failed(survey_id, last_error)
            else:
                self.repository.mark_survey_completed(survey_id)
        except Exception as exc:  # pragma: no cover - last-resort job safety.
            self.repository.mark_survey_failed(survey_id, str(exc))
        finally:
            resources.close()
            with self._lock:
                self._jobs.pop(survey_id, None)

    def _capture_dwell(
        self,
        survey_id: str,
        request: SurveyRequest,
        center_freq_hz: int,
        dwell_seconds: float,
    ) -> None:
        frames = frames_for_dwell(dwell_seconds, request.sample_rate_hz, request.fft_size)
        command = self._surf_rf_command(request, center_freq_hz, frames)
        process = subprocess.Popen(
            command,
            cwd=self.repo_root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert process.stdout is not None

        for line in process.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                event = RfEvent.from_json(json.loads(line))
            except (json.JSONDecodeError, TypeError, ValueError):
                continue
            if request.start_freq_hz <= event.frequency_hz <= request.end_freq_hz:
                self.repository.add_event(event, survey_id=survey_id)

        _, stderr = process.communicate(timeout=max(5.0, dwell_seconds + 5.0))
        if process.returncode != 0:
            raise RuntimeError(stderr.strip() or f"surf-rf exited with {process.returncode}")

    def _surf_rf_command(
        self,
        request: SurveyRequest,
        center_freq_hz: int,
        frames: int,
    ) -> list[str]:
        command = [
            self.cargo_path,
            "run",
            "-p",
            "surf-rf",
            "--quiet",
            "--",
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
    if request.start_freq_hz <= 0:
        raise ValueError("start_freq_hz must be positive")
    if request.end_freq_hz <= request.start_freq_hz:
        raise ValueError("end_freq_hz must be greater than start_freq_hz")
    if request.duration_seconds <= 0:
        raise ValueError("duration_seconds must be positive")
    if request.source not in {"hackrf", "simulated"}:
        raise ValueError("source must be 'hackrf' or 'simulated'")
    if request.sample_rate_hz <= 0:
        raise ValueError("sample_rate_hz must be positive")
    if request.fft_size <= 0:
        raise ValueError("fft_size must be positive")
    if request.dwell_seconds <= 0:
        raise ValueError("dwell_seconds must be positive")


def default_cargo_path() -> str:
    user_cargo = Path.home() / ".cargo" / "bin" / "cargo"
    if user_cargo.exists():
        return str(user_cargo)
    return "cargo"
