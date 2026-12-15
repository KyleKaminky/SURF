"""Local NDJSON for consumers of validated, cumulative broadcast snapshots."""

import json
import os
import queue
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from surf_analysis.observations import identifier

from .probe_controller import MAX_REPORT_BYTES

STREAM_SCHEMA = "surf.broadcast.stream.v1"
Job = dict[str, Any]


class BroadcastStream:
    """One writer owns the file. Neither a slow disk nor a reader owns the radio."""

    def __init__(self, directory: Path, job: Job, save: Callable[[Job], None]) -> None:
        reports = directory / "broadcast-reports"
        reports.mkdir(parents=True, exist_ok=True)
        self.path = reports / f"broadcast-{identifier(job['run_id'])}.ndjson"
        self._save = save
        self._frames: queue.Queue[Job] = queue.Queue(maxsize=8)
        self._skipped = 0
        self._failed = 0
        self._error: str | None = None
        self._thread = threading.Thread(target=self._publish, name="surf-stream", daemon=True)
        # Refuse to replace an existing file. Keep the same inode for the full run.
        self._fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            self._write(job)
            self._thread.start()
        except BaseException:
            os.close(self._fd)
            raise

    def _write(self, job: Job) -> None:
        record = dict(job, schema=STREAM_SCHEMA)
        record.pop("stream_path", None)
        line = json.dumps(record, allow_nan=False, separators=(",", ":")).encode("ascii")
        if len(line) > MAX_REPORT_BYTES:
            raise ValueError("Broadcast snapshot exceeds stream budget")
        if os.write(self._fd, line + b"\n") != len(line) + 1:
            raise OSError("Incomplete stream write")

    def push(self, job: Job) -> None:
        # Single producer. Reserve the last slot for the terminal snapshot.
        full = self._frames.qsize() >= self._frames.maxsize - 1
        if full:
            self._skipped += 1
        job["live_updates_skipped"] = self._skipped + self._failed
        if self._error:
            job["stream_error"] = self._error
        if not full:
            self._frames.put_nowait(dict(job))

    def _publish(self) -> None:
        next_save = 0.0
        try:
            while True:
                frame = self._frames.get()
                if not self._error:
                    try:
                        self._write(frame)
                    except (OSError, ValueError, TypeError):
                        # Don't append to a potentially partial line. Continue
                        # checkpointing the independent validated job in SQLite.
                        self._error = "Stream incomplete. Read get_broadcast for the result."
                if "finished_at" in frame:
                    return
                if self._error:
                    # Count the failed write and any queued updates that preceded
                    # the error becoming visible to the producer.
                    self._failed += 1
                    frame["live_updates_skipped"] = self._skipped + self._failed
                if time.monotonic() >= next_save:
                    if self._error:
                        frame["stream_error"] = self._error
                    try:
                        self._save(frame)
                    except (OSError, ValueError, sqlite3.Error):
                        pass
                    next_save = time.monotonic() + 5
        finally:
            os.close(self._fd)

    def finish(self, job: Job) -> None:
        job["live_updates_skipped"] = self._skipped + self._failed
        self._frames.put_nowait(dict(job))
        self._thread.join(timeout=2)
        job["live_updates_skipped"] = self._skipped + self._failed
        if self._thread.is_alive():
            job["stream_error"] = "Stream flush timed out. Read get_broadcast for the result."
        elif self._error:
            job["stream_error"] = self._error
