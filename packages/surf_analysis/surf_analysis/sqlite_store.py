from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterable
from dataclasses import asdict
from pathlib import Path
from statistics import median
from typing import Any

from .models import RfEvent
from .store import EventStore, summarize_signal_observations


class SQLiteEventRepository:
    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path).expanduser()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS surveys (
                    survey_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    start_freq_hz INTEGER NOT NULL,
                    end_freq_hz INTEGER NOT NULL,
                    duration_seconds REAL NOT NULL,
                    created_at REAL NOT NULL,
                    started_at REAL,
                    completed_at REAL,
                    error TEXT
                );

                CREATE TABLE IF NOT EXISTS rf_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    survey_id TEXT,
                    schema_version TEXT NOT NULL,
                    frequency_hz INTEGER NOT NULL,
                    timestamp REAL NOT NULL,
                    power_db REAL NOT NULL,
                    noise_floor_db REAL NOT NULL,
                    bandwidth_hz INTEGER NOT NULL,
                    burst_detected INTEGER NOT NULL,
                    burst_duration_ms REAL NOT NULL,
                    modulation_guess TEXT NOT NULL,
                    source TEXT NOT NULL,
                    FOREIGN KEY (survey_id) REFERENCES surveys (survey_id)
                );

                CREATE INDEX IF NOT EXISTS idx_rf_events_timestamp
                    ON rf_events (timestamp);
                CREATE INDEX IF NOT EXISTS idx_rf_events_survey
                    ON rf_events (survey_id);
                CREATE INDEX IF NOT EXISTS idx_rf_events_frequency
                    ON rf_events (frequency_hz);
                """
            )

    def create_survey(
        self,
        survey_id: str,
        start_freq_hz: int,
        end_freq_hz: int,
        duration_seconds: float,
    ) -> None:
        now = time.time()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO surveys (
                    survey_id, status, start_freq_hz, end_freq_hz,
                    duration_seconds, created_at
                )
                VALUES (?, 'queued', ?, ?, ?, ?)
                """,
                (survey_id, start_freq_hz, end_freq_hz, duration_seconds, now),
            )

    def mark_survey_running(self, survey_id: str) -> None:
        self._update_survey(survey_id, status="running", started_at=time.time(), error=None)

    def mark_survey_completed(self, survey_id: str) -> None:
        self._update_survey(survey_id, status="completed", completed_at=time.time())

    def mark_survey_stopped(self, survey_id: str) -> None:
        self._update_survey(survey_id, status="stopped", completed_at=time.time())

    def mark_survey_failed(self, survey_id: str, error: str) -> None:
        self._update_survey(
            survey_id,
            status="failed",
            completed_at=time.time(),
            error=error[-1000:],
        )

    def add_event(self, event: RfEvent, survey_id: str | None = None) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO rf_events (
                    survey_id, schema_version, frequency_hz, timestamp, power_db,
                    noise_floor_db, bandwidth_hz, burst_detected, burst_duration_ms,
                    modulation_guess, source
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    survey_id,
                    event.schema_version,
                    event.frequency_hz,
                    event.timestamp,
                    event.power_db,
                    event.noise_floor_db,
                    event.bandwidth_hz,
                    int(event.burst_detected),
                    event.burst_duration_ms,
                    event.modulation_guess,
                    event.source,
                ),
            )

    def add_events(self, events: Iterable[RfEvent], survey_id: str | None = None) -> int:
        count = 0
        for event in events:
            self.add_event(event, survey_id)
            count += 1
        return count

    def recent_events(self, limit: int = 50) -> list[dict[str, Any]]:
        events = self._events_from_query(
            """
            SELECT * FROM rf_events
            ORDER BY timestamp DESC, id DESC
            LIMIT ?
            """,
            (limit,),
        )
        return [asdict(event) for event in reversed(events)]

    def events_for_survey(self, survey_id: str) -> list[RfEvent]:
        return self._events_from_query(
            """
            SELECT * FROM rf_events
            WHERE survey_id = ?
            ORDER BY timestamp ASC, id ASC
            """,
            (survey_id,),
        )

    def band_summary(self, start_hz: int, end_hz: int) -> dict[str, Any]:
        events = self._events_from_query(
            """
            SELECT * FROM rf_events
            WHERE frequency_hz BETWEEN ? AND ?
            ORDER BY timestamp ASC, id ASC
            """,
            (start_hz, end_hz),
        )
        if not events:
            return {
                "start_hz": start_hz,
                "end_hz": end_hz,
                "event_count": 0,
                "active_frequencies_hz": [],
                "median_power_db": None,
            }

        return {
            "start_hz": start_hz,
            "end_hz": end_hz,
            "event_count": len(events),
            "active_frequencies_hz": sorted({event.frequency_hz for event in events}),
            "median_power_db": median(event.power_db for event in events),
        }

    def device_clusters(self) -> list[dict[str, Any]]:
        store = EventStore()
        for event in self._events_from_query(
            "SELECT * FROM rf_events ORDER BY timestamp ASC, id ASC",
            (),
        ):
            store.add_event(event)
        return store.device_clusters()

    def get_survey(self, survey_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM surveys WHERE survey_id = ?",
                (survey_id,),
            ).fetchone()
        return dict(row) if row else None

    def list_surveys(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM surveys
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def survey_results(self, survey_id: str) -> dict[str, Any]:
        survey = self.get_survey(survey_id)
        if survey is None:
            raise ValueError(f"unknown survey_id {survey_id!r}")

        events = self.events_for_survey(survey_id)
        return {
            "survey": survey,
            "event_count": len(events),
            "active_signals": summarize_signal_observations(events),
            "device_clusters": self._clusters_for_events(events),
        }

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        return connection

    def _update_survey(self, survey_id: str, **fields: object) -> None:
        if not fields:
            return

        assignments = ", ".join(f"{field} = ?" for field in fields)
        values = list(fields.values())
        values.append(survey_id)

        with self._connect() as connection:
            connection.execute(
                f"UPDATE surveys SET {assignments} WHERE survey_id = ?",
                values,
            )

    def _events_from_query(self, query: str, params: tuple[object, ...]) -> list[RfEvent]:
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [event_from_row(row) for row in rows]

    @staticmethod
    def _clusters_for_events(events: list[RfEvent]) -> list[dict[str, Any]]:
        store = EventStore()
        for event in events:
            store.add_event(event)
        return store.device_clusters()


def event_from_row(row: sqlite3.Row) -> RfEvent:
    return RfEvent(
        schema_version=row["schema_version"],
        frequency_hz=row["frequency_hz"],
        timestamp=row["timestamp"],
        power_db=row["power_db"],
        noise_floor_db=row["noise_floor_db"],
        bandwidth_hz=row["bandwidth_hz"],
        burst_detected=bool(row["burst_detected"]),
        burst_duration_ms=row["burst_duration_ms"],
        modulation_guess=row["modulation_guess"],
        source=row["source"],
    )
