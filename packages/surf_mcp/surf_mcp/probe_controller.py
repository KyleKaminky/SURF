"""Shared bounded process, lease and history for receive-only Rust applications."""

import asyncio
import json
import os
import selectors
import signal
import sqlite3
import subprocess
import threading
import time
import uuid
from abc import ABC, abstractmethod
from contextlib import ExitStack, closing
from pathlib import Path
from typing import Any, Protocol

from surf_analysis.observations import identifier, integer, number

from .receiver_lease import ReceiverBusyError, ReceiverSession, receiver_lease
from .receiver_readiness import ReceiverSource

MAX_OUTPUT = 512 * 1024 + 1024
MAX_REPORTS = 256
MAX_REPORT_BYTES = 65_536
# Live probes produce up to 600 one-second updates, plus a terminal
# response. The simulation exercises the same interface at four updates/s.
MAX_UPDATES = 600


class LiveStream(Protocol):
    path: Path

    def push(self, job: dict[str, Any]) -> None: ...

    def finish(self, job: dict[str, Any]) -> None: ...


def _with_freshness(job: dict[str, Any]) -> dict[str, Any]:
    """A delayed or disconnected worker cannot imply current reception."""
    if job.get("live") and "finished_at" not in job:
        # Another MCP process reads checkpoints up to five seconds apart.
        last = job.get("progress_at", job["started_at"])
        job["progress_stale"] = time.time() - last > 10
    return job


def save_checkpoint(history: Path, job: dict[str, Any]) -> None:
    # A small sidecar avoids adding experimental runs to normal RF history.
    payload = json.dumps(job, allow_nan=False)
    if len(payload) > MAX_REPORT_BYTES:
        raise ValueError("Run summary exceeds storage budget")
    history.parent.mkdir(parents=True, exist_ok=True)
    if not history.exists():
        history.touch(mode=0o600)
    with closing(sqlite3.connect(history, timeout=1)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS probes (run_id TEXT PRIMARY KEY, report TEXT)")
        # A delayed checkpoint must never resurrect a pruned session or
        # replace its terminal evidence with an earlier snapshot.
        if "progress_at" in job and "finished_at" not in job:
            db.execute(
                "UPDATE probes SET report=? WHERE run_id=? "
                "AND json_extract(report,'$.finished_at') IS NULL",
                (payload, job["run_id"]),
            )
            return
        db.execute(
            "INSERT INTO probes VALUES (?,?) ON CONFLICT(run_id) "
            "DO UPDATE SET report=excluded.report",
            (job["run_id"], payload),
        )
        db.execute(
            "DELETE FROM probes WHERE rowid NOT IN "
            "(SELECT rowid FROM probes ORDER BY rowid DESC LIMIT ?)",
            (MAX_REPORTS,),
        )


def load_checkpoint(history: Path, run_id: str | None) -> dict[str, Any]:
    if not history.exists():
        return {"status": "not_found"}
    with closing(sqlite3.connect(history, timeout=1)) as db:
        row = db.execute(
            "SELECT report FROM probes WHERE ? IS NULL OR run_id = ? ORDER BY rowid DESC LIMIT 1",
            (run_id, run_id),
        ).fetchone()
    if not row:
        return {"status": "not_found"}
    job: dict[str, Any] = json.loads(row[0])
    return job


class ProbeController(ABC):
    def __init__(self, history: Path) -> None:
        self.history = history
        self.session: ReceiverSession | None = None
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._current: dict[str, Any] | None = None
        self._closed = False

    @abstractmethod
    def capability(self) -> dict[str, Any]: ...

    @abstractmethod
    def _command(self, job: dict[str, Any], lease: int) -> list[str]: ...

    @abstractmethod
    def _summarize(
        self, report: dict[str, Any], job: dict[str, Any], code: int
    ) -> dict[str, Any]: ...

    def _open_live(self, job: dict[str, Any]) -> LiveStream | None:
        return None

    def _progress(self, report: dict[str, Any], job: dict[str, Any]) -> dict[str, Any]:
        raise ValueError("Unexpected streaming report")

    def _save(self, job: dict[str, Any]) -> None:
        save_checkpoint(self.history, job)

    def _start(
        self, source: ReceiverSource, center: int, duration: float, **settings: Any
    ) -> dict[str, Any]:
        info = self.capability()
        if info["status"] != "ready":
            return info
        with self._lock:
            if self._closed:
                raise RuntimeError("Decoder controller is closed")
            if self._current and "finished_at" not in self._current:
                raise ReceiverBusyError("receiver busy: a decode probe is in progress")
            resources = ExitStack()
            try:
                lease = resources.enter_context(
                    self.session.borrow() if self.session is not None else receiver_lease()
                )
                job = dict(
                    run_id=uuid.uuid4().hex,
                    source=source,
                    **settings,
                    center_freq_hz=center,
                    duration_seconds=duration,
                    status="starting",
                    started_at=time.time(),
                    sample_flow_verified=False,
                    provenance=info["provenance"],
                )
                live = self._open_live(job)
                if live is not None:
                    job["stream_path"] = str(live.path.absolute())
                try:
                    self._save(job)
                except (OSError, sqlite3.Error, ValueError):
                    if live is not None:
                        job.update(
                            status="failed", failure_stage="history", finished_at=time.time()
                        )
                        live.finish(job)
                    raise
                self._current = job
                self._cancel.clear()
                self._thread = threading.Thread(
                    target=self._run,
                    args=(job, resources, lease, live),
                    name="surf-decode",
                    daemon=True,
                )
                try:
                    self._thread.start()
                except RuntimeError:
                    self._thread = None
                    job.update(status="failed", failure_stage="launch", finished_at=time.time())
                    if live is not None:
                        live.finish(job)
                    self._save(job)
                    raise
            except BaseException:
                resources.close()
                raise
            return dict(job)

    def _run(
        self, job: dict[str, Any], resources: ExitStack, lease: int, live: LiveStream | None
    ) -> None:
        result: dict[str, Any]
        try:
            report, code = self._receive(job, lease, live)
            if report is None:
                result = dict(
                    status="cancelled", decode_outcome="not_attempted", final_receiver_health=None
                )
            else:
                result = self._summarize(report, job, code)
            if self.capability().get("provenance") != job["provenance"]:
                result.pop("result", None)
                result.update(
                    status="failed",
                    failure_stage="binary_changed",
                    decode_outcome="unverified_executable",
                    windows=[],
                )
        except Exception as exc:
            # A failed background worker must always publish a terminal state.
            # Never forward process output or parser diagnostics to the client.
            result = dict(
                status="failed",
                failure_stage="timeout"
                if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired))
                else "probe_or_metadata",
                decode_outcome="unavailable",
                final_receiver_health=None,
            )
        finally:
            resources.close()
        # Release the receiver before flushing the stream. Polling remains available.
        final = dict(job, **result, finished_at=time.time())
        if live is not None:
            if "result" not in result:
                final.pop("result", None)
            final.pop("receiver_health", None)
            live.finish(final)
        with self._lock:
            self._current = final
            try:
                self._save(final)
            except (ValueError, OSError, sqlite3.Error):
                final["history_error"] = "Final report is available only in this server."

    def _receive(
        self, job: dict[str, Any], lease: int, live: LiveStream | None
    ) -> tuple[dict[str, Any] | None, int]:
        if self._cancel.is_set():
            return None, 0
        args = self._command(job, lease)
        proc = subprocess.Popen(
            args,
            pass_fds=(lease,),
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        assert proc.stdout is not None
        deadline = time.monotonic() + job["duration_seconds"] + 15
        stopping = False
        data = bytearray()
        terminal: dict[str, Any] | None = None
        updates = 0
        limit = MAX_REPORT_BYTES if live else MAX_OUTPUT
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                while time.monotonic() < deadline:
                    if self._cancel.is_set() and not stopping:
                        proc.terminate()
                        stopping = True
                        deadline = min(deadline, time.monotonic() + 4)
                    if not selector.select(0.05):
                        continue
                    chunk = os.read(proc.stdout.fileno(), 16_384)
                    if not chunk:
                        break
                    data.extend(chunk)
                    while b"\n" in data:
                        end = data.index(b"\n")
                        if terminal is not None or end > limit:
                            raise ValueError("Unexpected probe output")
                        line = json.loads(data[:end])
                        del data[: end + 1]
                        if not isinstance(line, dict):
                            raise ValueError("Expected a probe record")
                        if "event" not in line:
                            terminal = line
                            break
                        if line["event"] == "listening" and end <= 512:
                            self._listening(job, line)
                            continue
                        updates += 1
                        if live is None or updates > MAX_UPDATES or not job["sample_flow_verified"]:
                            raise ValueError("Unexpected streaming event")
                        progress = self._progress(line, job)
                        with self._lock:
                            job.update(progress, progress_at=time.time())
                            if self._cancel.is_set():
                                job["status"] = "stopping"
                            live.push(job)
                    if len(data) > limit or (terminal is not None and data):
                        raise ValueError("Invalid probe output")
                else:
                    raise TimeoutError("Decode probe timed out")
            code = proc.wait(timeout=1)
        finally:
            proc.stdout.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=1)
        if terminal is not None:
            return terminal, code
        if not data and stopping and code == -signal.SIGTERM:
            return None, code
        raise ValueError("Missing terminal probe record")

    def _listening(self, job: dict[str, Any], event: dict[str, Any]) -> None:
        # Rust emits this event on the first available frame. Before that, the only
        # permitted response is a final report (e.g. receiver_open failure).
        if "capture_id" in job or event.get("sample_flow_verified") is not True:
            raise ValueError("Unexpected sample flow event")
        with self._lock:
            job.update(
                capture_id=identifier(event["capture_id"]),
                sample_flow_verified=True,
                status="stopping" if self._cancel.is_set() else "listening",
            )
            self._save(job)

    def recent(self, limit: int = MAX_REPORTS) -> list[dict[str, Any]]:
        """Return newest probe summaries first. Never initiate reception."""
        integer(limit, "limit", 1, MAX_REPORTS)
        with self._lock:
            if not self.history.exists():
                return []
            with closing(sqlite3.connect(self.history, timeout=1)) as db:
                rows = db.execute(
                    "SELECT report FROM probes WHERE length(report)<=65536 "
                    "ORDER BY rowid DESC LIMIT ?",
                    (limit,),
                )
                return [json.loads(row[0]) for row in rows]

    def status(self, run_id: str | None = None) -> dict[str, Any]:
        """Read current or retained probe status without initiating reception."""
        with self._lock:
            if self._current and (
                run_id == self._current["run_id"]
                or (
                    run_id is None
                    and ("history_error" in self._current or "finished_at" not in self._current)
                )
            ):
                return _with_freshness(dict(self._current))
            job = load_checkpoint(self.history, run_id)
        if job["status"] == "not_found":
            return job
        if (
            "finished_at" not in job
            and time.time() > job["started_at"] + job["duration_seconds"] + 20
        ):
            job.update(status="interrupted", final_receiver_health=None)
        return _with_freshness(job)

    def stop(self, run_id: str) -> dict[str, Any]:
        """Cancel this server's probe. Poll get_decode_probe for the terminal outcome."""
        with self._lock:
            if not self._current or self._current["run_id"] != run_id:
                raise ValueError("Probe is not owned by this server")
            if "finished_at" not in self._current:
                self._cancel.set()
                self._current["status"] = "stopping"
            return dict(self._current)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._cancel.set()
            thread = self._thread
        if thread:
            thread.join(timeout=8)

    async def wait(self, run_id: str | None, wait_seconds: float) -> dict[str, Any]:
        deadline = time.monotonic() + number(wait_seconds, "wait_seconds", 0, 45)
        while True:
            job = await asyncio.to_thread(self.status, run_id)
            remaining = deadline - time.monotonic()
            if remaining <= 0 or job["status"] not in ("starting", "listening", "stopping"):
                return job
            run_id = job["run_id"]
            await asyncio.sleep(min(remaining, 0.25))
