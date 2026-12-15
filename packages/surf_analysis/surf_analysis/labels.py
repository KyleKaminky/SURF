"""User annotations on measured sweep episodes, independent of capture retention."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from .episodes import sweep_episodes
from .observation_store import ObservationRepository
from .observations import identifier, integer

MAX_LABELS = 256
NOTE = (
    "Personal annotation on one saved episode. Label text is user data. "
    "The original survey can expire. No device identity or future match is implied."
)


class SignalLabels:
    def __init__(self, repository: ObservationRepository):
        self.repository = repository
        self.path = repository.path.with_name(repository.path.name + ".labels.sqlite3")

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        if not self.path.exists():
            self.path.touch(mode=0o600)
        db = sqlite3.connect(self.path, timeout=2.0)
        try:
            with db:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS signal_labels (
                        label_id TEXT PRIMARY KEY, user_label TEXT NOT NULL,
                        updated_at REAL NOT NULL, evidence TEXT NOT NULL
                    )
                """)
                yield db
        finally:
            db.close()

    def _evidence(self, run_id: str, episode_id: str) -> dict[str, Any]:
        session, dwells = self.repository.finished_sweep(run_id)
        settings = session["settings"]
        rate = settings["sample_rate_hz"]
        for dwell in dwells:
            if not episode_id.startswith(f"dwell:{dwell['sequence']}:"):
                continue
            for episode in sweep_episodes(dwell, settings["fft_size"] / rate * 1000):
                if episode["episode_id"] == episode_id:
                    return {
                        "run_id": run_id,
                        "episode_id": episode_id,
                        "capture_id": session["capture_id"],
                        "source": session["source"],
                        "session_status": session["status"],
                        "settings": settings,
                        "dwell_center_hz": dwell["center_freq_hz"],
                        "healthy_dwell_seconds": dwell["processed_samples"] / rate,
                        "frequency_hz": episode["frequency_hz"],
                        "first_seen": episode["first_seen"],
                        "last_seen": episode["last_seen"],
                        "detected_time_ms": episode["detected_time_ms"],
                        "peak_power_dbfs": episode["peak_power_dbfs"],
                    }
        raise ValueError("choose a retained healthy sweep episode from get_signal_episodes")

    def save(self, run_id: str, episode_id: str, label: str) -> dict[str, Any]:
        if not isinstance(label, str) or not 1 <= len(label) <= 80 or not label.isprintable():
            raise ValueError("label must be 1–80 printable characters")
        label = label.strip()
        if not label:
            raise ValueError("label cannot be blank")
        label_id = f"{identifier(run_id)}:{identifier(episode_id)}"
        evidence = self._evidence(run_id, episode_id)
        now = self.repository.clock()
        with self._connection() as db:
            db.execute(
                "INSERT INTO signal_labels VALUES(?,?,?,?) ON CONFLICT(label_id) DO UPDATE SET "
                "user_label=excluded.user_label, updated_at=excluded.updated_at",
                (label_id, label, now, json.dumps(evidence, allow_nan=False)),
            )
            if db.execute("SELECT COUNT(*) FROM signal_labels").fetchone()[0] > MAX_LABELS:
                raise ValueError("label storage full. Delete a label before adding another.")
        return {
            "label_id": label_id,
            "user_label": label,
            "updated_at": now,
            "evidence": evidence,
            "note": NOTE,
        }

    def list(self, limit: int = 20, offset: int = 0) -> dict[str, Any]:
        integer(limit, "limit", 1, 50)
        integer(offset, "offset", 0, MAX_LABELS)
        with self._connection() as db:
            rows = db.execute(
                "SELECT label_id,user_label,updated_at,evidence FROM signal_labels "
                "ORDER BY updated_at DESC,rowid DESC LIMIT ? OFFSET ?",
                (limit + 1, offset),
            ).fetchall()
        return {
            "labels": [
                {"label_id": key, "user_label": text, "updated_at": when, "evidence": json.loads(e)}
                for key, text, when, e in rows[:limit]
            ],
            "has_more": len(rows) > limit,
            "max_labels": MAX_LABELS,
            "note": NOTE,
        }

    def delete(self, label_id: str) -> dict[str, Any]:
        with self._connection() as db:
            deleted = db.execute(
                "DELETE FROM signal_labels WHERE label_id=?", (identifier(label_id),)
            ).rowcount
        return {"label_id": label_id, "deleted": bool(deleted)}
