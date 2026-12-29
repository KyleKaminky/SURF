"""Bounded SQLite storage of cumulative observations, separate from legacy events."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .amc_evidence import validate_association, validate_evidence
from .episodes import MAX_EPISODE_PAGE, sweep_episodes, wide_episodes
from .families import derive_signal_families
from .inspection import SYNTHETIC_KINDS, validate_inspection
from .observations import (
    UNSUPPORTED_METADATA_SCHEMA_ERROR,
    identifier,
    integer,
    number,
    validate_observation,
    validate_summary,
)
from .sweep import (
    MAX_RETAINED_DWELLS,
    covered_fraction,
    dwell_coverage_bands,
    plan_centers,
    validate_sweep_dwell,
)
from .watch import FrequencyWatch, freeze_baseline
from .wide_inspection import validate_wide_inspection

DB_BUDGET_BYTES = 64 * 1024 * 1024
FRESH_SECONDS = 3.0
MAX_ALERTS = 1000


@dataclass(frozen=True)
class Retention:
    max_observations: int = 10_000
    max_captures: int = 100
    max_age_seconds: float = 7 * 24 * 3600

    def __post_init__(self) -> None:
        integer(self.max_observations, "max_observations", 1, 100_000)
        integer(self.max_captures, "max_captures", 1, 1000)
        number(self.max_age_seconds, "max_age_seconds", 1, 604800)


class ObservationRepository:
    def __init__(
        self,
        path: Path | str,
        retention: Retention | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = Path(path).expanduser().resolve()
        self.retention = retention or Retention()
        self.clock = clock
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if tables - {
                "captures",
                "observations",
                "storage_stats",
                "watches",
                "watch_alerts",
                "inspections",
                "wide_inspections",
                "sweep_dwells",
            }:
                raise ValueError("observation storage requires a dedicated database")
            db.execute("PRAGMA journal_mode=DELETE")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS captures (
                    run_id TEXT PRIMARY KEY, capture_id TEXT UNIQUE,
                    source TEXT NOT NULL, settings TEXT NOT NULL, status TEXT NOT NULL,
                    started_at REAL NOT NULL, heartbeat REAL NOT NULL, finished_at REAL,
                    summary TEXT, error TEXT
                );
                CREATE TABLE IF NOT EXISTS observations (
                    capture_id TEXT NOT NULL, observation_id INTEGER NOT NULL,
                    run_id TEXT NOT NULL REFERENCES captures(run_id) ON DELETE CASCADE,
                    source TEXT NOT NULL, state TEXT NOT NULL, frequency_hz INTEGER NOT NULL,
                    updated_at REAL NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY(capture_id, observation_id)
                );
                CREATE INDEX IF NOT EXISTS observations_recent ON observations(updated_at);
                CREATE INDEX IF NOT EXISTS observations_band ON observations(frequency_hz);
                CREATE INDEX IF NOT EXISTS observations_run ON observations(run_id);
                CREATE TABLE IF NOT EXISTS storage_stats (
                    id INTEGER PRIMARY KEY CHECK(id=1), pruned_observations INTEGER NOT NULL,
                    pruned_captures INTEGER NOT NULL
                );
                INSERT OR IGNORE INTO storage_stats(id,pruned_observations,pruned_captures)
                    VALUES(1, 0, 0);
                CREATE TABLE IF NOT EXISTS watches (
                    watch_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL UNIQUE REFERENCES captures(run_id) ON DELETE CASCADE,
                    rule TEXT NOT NULL, last_alert_at REAL
                );
                CREATE TABLE IF NOT EXISTS watch_alerts (
                    alert_id TEXT PRIMARY KEY,
                    watch_id TEXT NOT NULL REFERENCES watches(watch_id) ON DELETE CASCADE,
                    capture_id TEXT NOT NULL, observation_id INTEGER NOT NULL,
                    created_at REAL NOT NULL, observation TEXT NOT NULL,
                    UNIQUE(watch_id,capture_id,observation_id)
                );
                CREATE INDEX IF NOT EXISTS alerts_recent ON watch_alerts(created_at);
                CREATE TABLE IF NOT EXISTS inspections (
                    run_id TEXT PRIMARY KEY REFERENCES captures(run_id) ON DELETE CASCADE,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS wide_inspections (
                    run_id TEXT PRIMARY KEY REFERENCES captures(run_id) ON DELETE CASCADE,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sweep_dwells (
                    run_id TEXT NOT NULL REFERENCES captures(run_id) ON DELETE CASCADE,
                    sequence INTEGER NOT NULL, started_at REAL NOT NULL,
                    center_freq_hz INTEGER NOT NULL, coverage_valid INTEGER NOT NULL,
                    payload TEXT NOT NULL, PRIMARY KEY(run_id, sequence)
                );
                CREATE INDEX IF NOT EXISTS sweep_dwells_age ON sweep_dwells(started_at);
            """)
            # Additive migration keeps existing observation history intact.
            db.execute("BEGIN IMMEDIATE")
            for table, column, declaration in (
                ("captures", "duration_seconds", "REAL"),
                ("captures", "stop_requested", "INTEGER NOT NULL DEFAULT 0"),
                ("observations", "watch_alerted", "INTEGER NOT NULL DEFAULT 0"),
                ("observations", "amc", "TEXT"),
                ("storage_stats", "pruned_alerts", "INTEGER NOT NULL DEFAULT 0"),
                ("storage_stats", "pruned_sweep_dwells", "INTEGER NOT NULL DEFAULT 0"),
            ):
                columns = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
                if column not in columns:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
            self._prune(db, self.clock())

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=2.0)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA cache_size=-2048")
            size = db.execute("PRAGMA page_size").fetchone()[0]
            maximum = db.execute(f"PRAGMA max_page_count={DB_BUDGET_BYTES // size}").fetchone()[0]
            if maximum * size > DB_BUDGET_BYTES:
                raise ValueError("existing database exceeds observation storage budget")
            with db:
                yield db
        finally:
            db.close()

    def start_capture(
        self,
        source: str,
        settings: dict[str, Any],
        duration_seconds: float | None = None,
        watch: FrequencyWatch | None = None,
    ) -> str:
        if source not in ("hackrf", "simulated"):
            raise ValueError("invalid source")
        if duration_seconds is not None:
            number(duration_seconds, "duration_seconds", 0.001, 86400)
        allowed = {
            "center_freq_hz",
            "sample_rate_hz",
            "fft_size",
            "burst_threshold_db",
            "dc_suppression_bins",
            "observation_min_detections",
            "observation_confirm_snr_db",
        }
        inspection_fields = {"inspect_frequency_hz", "inspect_bandwidth_hz"}
        wide_fields = {"wide_frequency_hz", "wide_span_hz"}
        fixture_field = {"simulated_inspection_kind"}
        sweep_fields = {"sweep_start_hz", "sweep_end_hz", "sweep_dwell_seconds"}
        adaptive_fields = {"sweep_scan_seconds", "sweep_target_seconds"}
        if set(settings) not in (
            allowed,
            allowed | inspection_fields,
            allowed | inspection_fields | fixture_field,
            allowed | wide_fields,
            allowed | sweep_fields,
            allowed | sweep_fields | adaptive_fields,
        ):
            raise ValueError("invalid capture settings")
        fixture_kind = settings.get("simulated_inspection_kind")
        if "simulated_inspection_kind" in settings and (
            source != "simulated"
            or not isinstance(fixture_kind, str)
            or fixture_kind not in SYNTHETIC_KINDS
        ):
            raise ValueError("invalid synthetic inspection fixture")
        if sweep_fields <= set(settings):
            plan_centers(
                settings["sweep_start_hz"], settings["sweep_end_hz"], settings["sample_rate_hz"]
            )
            if adaptive_fields <= set(settings):
                scan = number(settings["sweep_scan_seconds"], "sweep_scan_seconds", 0.25, 2)
                number(settings["sweep_target_seconds"], "sweep_target_seconds", 0.1, 10)
                dwell = number(settings["sweep_dwell_seconds"], "sweep_dwell_seconds", 0.75, 10)
                number(dwell - scan, "hold_seconds", 0.5, 5)
                if settings["sample_rate_hz"] != 8_000_000:
                    raise ValueError("adaptive sweep requires 8 MS/s")
            else:
                number(settings["sweep_dwell_seconds"], "sweep_dwell_seconds", 1, 10)
            number(duration_seconds, "duration_seconds", 1, 1800)
        if wide_fields <= set(settings):
            frequency = integer(
                settings["wide_frequency_hz"], "wide_frequency_hz", 1_000_000, 6_000_000_000
            )
            span = integer(settings["wide_span_hz"], "wide_span_hz", 100_000, 200_000)
            integer(settings["center_freq_hz"], "center_freq_hz", 1_000_000, 6_000_000_000)
            if not 1_000_000 + span / 2 <= frequency <= 6_000_000_000 - span / 2:
                raise ValueError("wide span must lie within 1 MHz..6 GHz")
            if settings["sample_rate_hz"] != 8_000_000 or settings["fft_size"] != 4096:
                raise ValueError("wide inspection requires 8 MS/s and FFT size 4096")
            distance = abs(frequency - settings["center_freq_hz"])
            if not span / 2 + 25_000 < distance < 3_000_000 - span / 2:
                raise ValueError("wide inspection overlaps DC or filter edges")
            number(duration_seconds, "duration_seconds", 1, 300)
        for name, value in settings.items():
            if name == "simulated_inspection_kind":
                continue
            number(value, name, 0, 6_000_000_000)
        run_id = uuid.uuid4().hex
        now = self.clock()
        with self._connection() as db:
            # The collector must hold the database's process lock before startup.
            if watch is not None:
                rule = asdict(watch)
                if watch.baseline_run_id is None:
                    del rule["baseline_run_id"]
                else:
                    if set(settings) != allowed:
                        raise ValueError("baseline requires a fixed monitoring watch")
                    # Prune and snapshot before the new capture can evict its baseline.
                    self._prune(db, now)
                    rule.update(freeze_baseline(db, watch, source, settings))
            db.execute(
                "UPDATE captures SET status='interrupted', finished_at=? WHERE status='running'",
                (now,),
            )
            db.execute(
                "INSERT INTO captures(run_id,source,settings,status,started_at,heartbeat,"
                "duration_seconds) VALUES(?,?,?,'running',?,?,?)",
                (run_id, source, json.dumps(settings), now, now, duration_seconds),
            )
            if watch is not None:
                db.execute(
                    "INSERT INTO watches VALUES(?,?,?,NULL)",
                    (uuid.uuid4().hex, run_id, json.dumps(rule)),
                )
            self._prune(db, now)
        return run_id

    def heartbeat(self, run_id: str) -> None:
        with self._connection() as db:
            db.execute(
                "UPDATE captures SET heartbeat=? WHERE run_id=? AND status='running'",
                (self.clock(), run_id),
            )
            self._prune(db, self.clock())

    def _bind(self, db: sqlite3.Connection, run_id: str, capture_id: str) -> sqlite3.Row:
        run = db.execute("SELECT * FROM captures WHERE run_id=?", (run_id,)).fetchone()
        if run is None or run["status"] != "running":
            raise ValueError("capture is not running")
        if run["capture_id"] not in (None, capture_id):
            raise ValueError("capture ID changed within stream")
        if run["capture_id"] is None:
            db.execute("UPDATE captures SET capture_id=? WHERE run_id=?", (capture_id, run_id))
        assert isinstance(run, sqlite3.Row)
        return run

    def upsert(self, run_id: str, payload: Any) -> bool:
        data = validate_observation(payload)
        encoded = json.dumps(data, separators=(",", ":"), sort_keys=True, allow_nan=False)
        now = self.clock()
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            run = self._bind(db, run_id, data["capture_id"])
            if data["source"] != run["source"]:
                raise ValueError("observation source disagrees with capture")
            row = db.execute(
                "SELECT payload FROM observations WHERE capture_id=? AND observation_id=?",
                (data["capture_id"], data["observation_id"]),
            ).fetchone()
            if row is not None:
                old = json.loads(row[0])
                if old == data:
                    return False
                if old["state"] == "ended" or data["first_seen"] != old["first_seen"]:
                    raise ValueError("terminal or conflicting observation update")
                for key in (
                    "last_seen",
                    "detection_count",
                    "detected_time_ms",
                    "peak_power_dbfs",
                    "frequency_max_hz",
                ):
                    if data[key] < old[key]:
                        raise ValueError("observation update regressed")
                if data["frequency_min_hz"] > old["frequency_min_hz"]:
                    raise ValueError("observation frequency range regressed")
                if data["detection_count"] == old["detection_count"]:
                    ignored = {"state", "end_reason"}
                    if any(data[k] != old[k] for k in data.keys() - ignored):
                        raise ValueError("changed aggregates without new detections")
            db.execute(
                """INSERT INTO observations
                       (capture_id,observation_id,run_id,source,state,frequency_hz,updated_at,payload)
                       VALUES(?,?,?,?,?,?,?,?)
                       ON CONFLICT(capture_id, observation_id) DO UPDATE SET
                       state=excluded.state, frequency_hz=excluded.frequency_hz,
                       updated_at=excluded.updated_at, payload=excluded.payload""",
                (
                    data["capture_id"],
                    data["observation_id"],
                    run_id,
                    data["source"],
                    data["state"],
                    data["frequency_hz"],
                    now,
                    encoded,
                ),
            )
            self._evaluate_watch(db, run_id, data, encoded, now)
            self._prune(db, now)
        return True

    def attach_classifications(self, run_id: str, capture_id: str, model: str, results: Any) -> int:
        """Associate only the worker's selected interval, preserving the v1 snapshot."""
        if not isinstance(results, list) or len(results) > 4:
            raise ValueError("invalid classification batch")
        stored = 0
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            for item in results:
                data = validate_evidence(item, model)
                key = (run_id, capture_id, data["observation_id"])
                row = db.execute(
                    """SELECT payload,amc FROM observations
                       WHERE run_id=? AND capture_id=? AND observation_id=? AND state='ended'""",
                    key,
                ).fetchone()
                if row is None:  # Already pruned. Do not resurrect old observations.
                    continue
                if row["amc"] is not None:
                    raise ValueError("duplicate classification")
                validate_association(json.loads(row["payload"]), data)
                encoded = json.dumps(data, separators=(",", ":"), allow_nan=False)
                db.execute(
                    """UPDATE observations SET amc=?
                       WHERE run_id=? AND capture_id=? AND observation_id=?""",
                    (encoded, *key),
                )
                stored += 1
        return stored

    def add_inspection(self, run_id: str, payload: Any) -> None:
        data = validate_inspection(payload)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            run = self._bind(db, run_id, data["capture_id"])
            settings = json.loads(run["settings"])
            if (
                data["source"] != run["source"]
                or settings.get("inspect_frequency_hz") != data["frequency_hz"]
                or settings.get("inspect_bandwidth_hz") != data["channel_bandwidth_hz"]
            ):
                raise ValueError("inspection disagrees with capture settings")
            db.execute(
                "INSERT INTO inspections VALUES(?,?)",
                (run_id, json.dumps(data, separators=(",", ":"), allow_nan=False)),
            )
            self._prune(db, self.clock())

    def get_inspection(self, run_id: str) -> dict[str, Any]:
        session = self.receiver_status(run_id)
        with self._connection() as db:
            row = db.execute("SELECT payload FROM inspections WHERE run_id=?", (run_id,)).fetchone()
        return {
            "session": session,
            "inspection": json.loads(row[0]) if row else None,
            "note": "Lossy channel diagnostics, not IQ samples or recovered symbols. "
            "Heuristic evidence is not a calibrated probability or device identity. "
            "Use session health; a failed or unfinished capture is not validated evidence.",
        }

    def bind_wide_preview(self, run_id: str, capture_id: str, source: str) -> None:
        """Mark sample flow on the first validated row. No preview data goes into SQLite."""
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            run = self._bind(db, run_id, identifier(capture_id))
            if run["source"] != source or "wide_frequency_hz" not in json.loads(run["settings"]):
                raise ValueError("waterfall disagrees with capture settings")

    def add_wide_inspection(self, run_id: str, payload: Any) -> None:
        data = validate_wide_inspection(payload)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            run = self._bind(db, run_id, data["capture_id"])
            settings = json.loads(run["settings"])
            if (
                data["source"] != run["source"]
                or settings.get("wide_frequency_hz") != data["frequency_hz"]
                or settings.get("wide_span_hz") != data["span_hz"]
                or settings.get("sample_rate_hz") != 8_000_000
                or settings.get("fft_size") != 4096
                or (
                    "tuner_frequency_hz" in data
                    and settings.get("center_freq_hz") != data["tuner_frequency_hz"]
                )
            ):
                raise ValueError("wide inspection disagrees with capture settings")
            db.execute(
                "INSERT INTO wide_inspections VALUES(?,?)",
                (run_id, json.dumps(data, separators=(",", ":"), allow_nan=False)),
            )
            self._prune(db, self.clock())

    def get_wide_inspection(self, run_id: str) -> dict[str, Any]:
        session = self.receiver_status(run_id)
        with self._connection() as db:
            row = db.execute(
                "SELECT payload FROM wide_inspections WHERE run_id=?", (run_id,)
            ).fetchone()
        return {
            "session": session,
            "inspection": json.loads(row[0]) if row else None,
            "note": "Frame-level spectral co-occurrence, not modulation classification or IQ. "
            "Co-occurrence does not establish one emitter; check session health and controls.",
        }

    def add_sweep_dwell(self, run_id: str, payload: Any) -> dict[str, Any]:
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute("SELECT * FROM captures WHERE run_id=?", (run_id,)).fetchone()
            if run is None or run["status"] != "running":
                raise ValueError("sweep is not running")
            settings = json.loads(run["settings"])
            if "sweep_start_hz" not in settings:
                raise ValueError("capture is not a sweep")
            data = validate_sweep_dwell(payload, settings)
            self._bind(db, run_id, data["capture_id"])
            if data["source"] != run["source"]:
                raise ValueError("sweep source disagrees with capture")
            last = db.execute(
                "SELECT MAX(sequence) FROM sweep_dwells WHERE run_id=?", (run_id,)
            ).fetchone()[0]
            if data["sequence"] != (last + 1 if last is not None else 0):
                raise ValueError("sweep dwell sequence changed")
            db.execute(
                "INSERT INTO sweep_dwells VALUES(?,?,?,?,?,?)",
                (
                    run_id,
                    data["sequence"],
                    data["started_at"],
                    data["center_freq_hz"],
                    int(data["coverage_valid"]),
                    json.dumps(data, separators=(",", ":"), allow_nan=False),
                ),
            )
            self._prune(db, self.clock())
        return data

    def sweep_status(self, run_id: str) -> dict[str, Any]:
        session = self.receiver_status(run_id)
        if "sweep_start_hz" not in session["settings"]:
            raise ValueError("session is not a native sweep")
        with self._connection() as db:
            row = db.execute(
                "SELECT COUNT(*) AS dwell_count, COALESCE(SUM(coverage_valid),0) AS healthy_dwells "
                "FROM sweep_dwells WHERE run_id=?",
                (run_id,),
            ).fetchone()
            last = db.execute(
                "SELECT center_freq_hz FROM sweep_dwells WHERE run_id=? "
                "ORDER BY sequence DESC LIMIT 1",
                (run_id,),
            ).fetchone()
        centers, _ = plan_centers(
            session["settings"]["sweep_start_hz"],
            session["settings"]["sweep_end_hz"],
            session["settings"]["sample_rate_hz"],
        )
        elapsed = max(
            0.0,
            (session["finished_at"] or self.clock()) - session["started_at"],
        )
        return {
            "session": session,
            "planned_centers_per_cycle": len(centers),
            "dwell_count": row["dwell_count"],
            "healthy_dwells": row["healthy_dwells"],
            "completed_cycles": row["dwell_count"] // len(centers),
            "last_completed_center_hz": last[0] if last else None,
            "next_planned_center_hz": centers[row["dwell_count"] % len(centers)]
            if session["status"] in ("running", "stale")
            else None,
            "elapsed_seconds": round(elapsed, 3),
            "time_progress": round(min(1.0, elapsed / session["duration_seconds"]), 3),
            "note": (
                "Swept coverage is intermittent; missing or invalid dwells do not prove silence."
            ),
        }

    def list_recent_sweeps(
        self, limit: int = 10, source: str | None = None, finished_only: bool = False
    ) -> dict[str, Any]:
        return self._list_captures("sweeps", limit, source, finished_only)

    def list_recent_inspections(
        self, limit: int = 10, source: str | None = None, finished_only: bool = False
    ) -> dict[str, Any]:
        return self._list_captures("inspections", limit, source, finished_only)

    def _list_captures(
        self, kind: str, limit: int, source: str | None, finished_only: bool
    ) -> dict[str, Any]:
        integer(limit, "limit", 1, 50)
        if source not in (None, "hackrf", "simulated"):
            raise ValueError("invalid receiver source")
        captures = []
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            now = self.clock()
            self._prune(db, now)
            rows = db.execute(
                "SELECT run_id,source,settings,status,started_at,finished_at,heartbeat,"
                "duration_seconds FROM captures WHERE (? IS NULL OR source=?) "
                "AND (NOT ? OR status<>'running') ORDER BY started_at DESC,rowid DESC",
                (source, source, finished_only),
            )
            for row in rows:
                settings = json.loads(row["settings"])
                if kind == "sweeps" and "sweep_start_hz" in settings:
                    details = {
                        "start_freq_hz": settings["sweep_start_hz"],
                        "end_freq_hz": settings["sweep_end_hz"],
                        "adaptive": "sweep_scan_seconds" in settings,
                        "sample_rate_hz": settings["sample_rate_hz"],
                        "fft_size": settings["fft_size"],
                        "sweep_dwell_seconds": settings["sweep_dwell_seconds"],
                    }
                elif kind == "inspections" and "wide_frequency_hz" in settings:
                    details = {
                        "frequency_hz": settings["wide_frequency_hz"],
                        "span_hz": settings["wide_span_hz"],
                        "kind": "wide",
                    }
                elif kind == "inspections" and "inspect_frequency_hz" in settings:
                    details = {
                        "frequency_hz": settings["inspect_frequency_hz"],
                        "channel_bandwidth_hz": settings["inspect_bandwidth_hz"],
                        "kind": "narrow",
                    }
                else:
                    continue
                status = row["status"]
                if status == "running" and not 0 <= now - row["heartbeat"] <= FRESH_SECONDS:
                    status = "stale"
                captures.append(
                    {
                        "run_id": row["run_id"],
                        "source": row["source"],
                        "status": status,
                        "started_at": row["started_at"],
                        "finished_at": row["finished_at"],
                        "duration_seconds": row["duration_seconds"],
                        **details,
                    }
                )
                if len(captures) == limit:
                    break
        return {kind: captures, "max_age_seconds": self.retention.max_age_seconds}

    def finished_sweep(self, run_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Read the terminal session and its bounded dwell history in one snapshot."""
        identifier(run_id)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._prune(db, self.clock())
            row = db.execute("SELECT * FROM captures WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise ValueError("unknown or expired survey")
            session = dict(row)
            session["settings"] = json.loads(session["settings"])
            if "sweep_start_hz" not in session["settings"]:
                raise ValueError("session is not a native sweep")
            if session["status"] == "running":
                raise ValueError("survey is still running or stale; check get_native_sweep_status")
            session["summary"] = json.loads(session["summary"]) if session["summary"] else None
            dwells = [
                json.loads(dwell[0])
                for dwell in db.execute(
                    "SELECT payload FROM sweep_dwells WHERE run_id=? ORDER BY sequence", (run_id,)
                )
            ]
        return session, dwells

    def sweep_dwells(self, run_id: str, limit: int = 20, offset: int = 0) -> dict[str, Any]:
        integer(limit, "limit", 1, 50)
        integer(offset, "offset", 0, MAX_RETAINED_DWELLS)
        self.sweep_status(run_id)
        with self._connection() as db:
            rows = db.execute(
                "SELECT payload FROM sweep_dwells WHERE run_id=? "
                "ORDER BY sequence LIMIT ? OFFSET ?",
                (run_id, limit, offset),
            ).fetchall()
        dwells = []
        for row in rows:
            data = json.loads(row[0])
            data["candidate_count"] = len(data.pop("candidates"))
            data["wide_followup_available"] = "wide_followup" in data
            data.pop("wide_followup", None)
            dwells.append(data)
        return {"run_id": run_id, "offset": offset, "dwells": dwells}

    def sweep_results(self, run_id: str) -> dict[str, Any]:
        status = self.sweep_status(run_id)
        settings = status["session"]["settings"]
        with self._connection() as db:
            rows = db.execute(
                "SELECT payload FROM sweep_dwells WHERE run_id=? ORDER BY sequence",
                (run_id,),
            ).fetchall()
        intervals: list[tuple[int, int]] = []
        healthy_records: list[dict[str, Any]] = []
        groups: dict[int, dict[str, Any]] = {}
        targets: dict[int, dict[str, Any]] = {}
        wide_followups: list[dict[str, Any]] = []
        wide_followup_attempts = 0
        target_capacity_rejections = 0
        for row in rows:
            dwell = json.loads(row[0])
            if not dwell["coverage_valid"]:
                continue
            healthy_records.append(dwell)
            if "adaptive" in dwell:
                detail = dwell["adaptive"]
                target_capacity_rejections = max(
                    target_capacity_rejections, detail["target_capacity_rejections"]
                )
                for update in detail["target_updates"]:
                    targets[update["target_id"]] = update
                if "wide_followup" in dwell:
                    wide_followup_attempts += 1
                    wide = dwell["wide_followup"]
                    if wide["valid"]:
                        match = next(
                            (
                                update["target_id"]
                                for update in detail["target_updates"]
                                if abs(update["frequency_hz"] - wide["frequency_hz"]) <= 25_000
                            ),
                            None,
                        )
                        wide_followups.append({"target_id": match, **wide})
            intervals.extend(dwell_coverage_bands(dwell))
            for candidate in dwell["candidates"]:
                key = candidate["frequency_hz"] // 50_000
                group = groups.setdefault(
                    key,
                    {
                        "frequency_hz": key * 50_000 + 25_000,
                        "dwell_hits": 0,
                        "track_count": 0,
                        "peak_power_dbfs": -300.0,
                        "first_seen": candidate["first_seen"],
                        "last_seen": candidate["last_seen"],
                        "max_detected_time_ms": 0.0,
                        "max_mean_bandwidth_hz": 0,
                        "modulation_guess": "UNKNOWN",
                    },
                )
                if group.get("_last_sequence") != dwell["sequence"]:
                    group["dwell_hits"] += 1
                    group["_last_sequence"] = dwell["sequence"]
                group["track_count"] += 1
                if (
                    group["track_count"] == 1
                    or candidate["peak_power_dbfs"] > group["peak_power_dbfs"]
                ):
                    group["peak_power_dbfs"] = candidate["peak_power_dbfs"]
                    group["strongest_track_frequency_hz"] = candidate["frequency_hz"]
                    group["strongest_episode_id"] = (
                        f"dwell:{dwell['sequence']}:track:{candidate['observation_id']}"
                    )
                group["first_seen"] = min(group["first_seen"], candidate["first_seen"])
                group["last_seen"] = max(group["last_seen"], candidate["last_seen"])
                group["max_detected_time_ms"] = max(
                    group["max_detected_time_ms"], candidate["detected_time_ms"]
                )
                group["max_mean_bandwidth_hz"] = max(
                    group["max_mean_bandwidth_hz"], candidate["mean_bandwidth_hz"]
                )
        candidates = sorted(
            groups.values(), key=lambda g: (-g["dwell_hits"], -g["peak_power_dbfs"])
        )
        for group in candidates:
            group.pop("_last_sequence", None)
        signal_families = derive_signal_families(list(targets.values()), healthy_records)
        summary = status["session"].get("summary") or {}
        receiver = summary.get("receiver") or {}
        health_caveats = ["intermittent_coverage"]
        if status["session"]["status"] != "completed":
            health_caveats.append("capture_not_completed")
        if not status["session"].get("sample_flow_verified"):
            health_caveats.append("sample_flow_unverified")
        if status["healthy_dwells"] < status["dwell_count"]:
            health_caveats.append("unhealthy_dwells")
        if receiver.get("dropped_samples", 0) > 0:
            health_caveats.append("host_queue_drops")
        if summary.get("sample_discontinuities", 0) > 0:
            health_caveats.append("sample_discontinuities")
        if not summary and status["session"]["status"] not in ("running", "stale"):
            health_caveats.append("final_health_unavailable")
        if receiver.get("invalid_transfers", 0) > 0:
            health_caveats.append("invalid_transfers")
        if summary.get("output_incomplete", False):
            health_caveats.append("output_incomplete")
        if target_capacity_rejections > 0:
            health_caveats.append("target_capacity_rejections")
        return {
            **status,
            "adaptive": "sweep_scan_seconds" in settings,
            "target_count": len(targets),
            "complete_target_count": sum(target["complete"] for target in targets.values()),
            "target_capacity_rejections": target_capacity_rejections,
            "targets": sorted(targets.values(), key=lambda target: target["target_id"]),
            "signal_family_count": len(signal_families),
            "signal_families": signal_families,
            "health_caveats": health_caveats,
            "wide_followup_attempts": wide_followup_attempts,
            "wide_followup_count": len(wide_followups),
            "wide_followups": wide_followups[:8],
            "wide_followups_has_more": len(wide_followups) > 8,
            "covered_fraction_ever": covered_fraction(
                intervals, settings["sweep_start_hz"], settings["sweep_end_hz"]
            ),
            "candidate_group_count": len(candidates),
            "candidate_groups": candidates[:50],
            "candidate_bin_hz": 50_000,
            "note": "Ever-visited healthy coverage, not continuous monitoring. Candidate bins are "
            "frequency buckets, not devices. Adaptive target modulation is provisional; "
            "UNKNOWN is not a negative classification. Wide follow-ups describe spectral "
            "components and co-occurrence, not modulation or device identity. "
            "Signal families are provisional associations of admitted targets, not emitters; "
            "brief untargeted episodes remain separate. Family span is not occupied bandwidth. "
            "Only the top eight confirmed tracks "
            "per dwell are retained; peak power is uncalibrated dBFS.",
        }

    def signal_episodes(self, run_id: str, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        """Page through derived activity windows without retaining per-frame samples."""
        identifier(run_id)
        integer(limit, "limit", 1, MAX_EPISODE_PAGE)
        integer(offset, "offset", 0, MAX_RETAINED_DWELLS * 8)
        session = self.receiver_status(run_id)
        settings = session["settings"]
        page: list[dict[str, Any]] = []
        total = 0
        excluded = 0
        omitted_episode_windows = 0
        report_valid: bool | None = None
        summary = session["summary"]
        output_complete = summary is not None and not summary["output_incomplete"]
        terminal = session["status"] == "completed"
        if "wide_frequency_hz" in settings:
            kind = "wide_inspection"
            with self._connection() as db:
                row = db.execute(
                    "SELECT payload FROM wide_inspections WHERE run_id=?", (run_id,)
                ).fetchone()
            if row is None:
                analysis_status = (
                    "pending" if session["status"] in ("running", "stale") else "missing"
                )
                retained_history_complete = False
            else:
                report = json.loads(row[0])
                if "tuner_frequency_hz" not in report:
                    analysis_status = "legacy_unsupported"
                    retained_history_complete = False
                else:
                    analysis_status = "available"
                    report_valid = bool(report["valid"])
                    omitted_episode_windows = report.get("omitted_episode_windows", 0)
                    retained_history_complete = (
                        terminal
                        and output_complete
                        and not report["truncated"]
                        and omitted_episode_windows == 0
                    )
                    episodes = wide_episodes(report)
                    total = len(episodes)
                    page = episodes[offset : offset + limit]
            note = (
                "Activity windows are not emitters or continuous transmissions. New reports "
                "measure observed-frame timing, span peak, and same-frame overlap per window; "
                "older reports use coarse bin timing and run-level component peaks. Invalid "
                "reports are diagnostic only; empty episodes do not prove RF silence."
            )
        elif "sweep_start_hz" in settings:
            kind = "adaptive_sweep" if "sweep_scan_seconds" in settings else "native_sweep"
            first_sequence: int | None = None
            last_sequence: int | None = None
            seen = 0
            frame_ms = settings["fft_size"] / settings["sample_rate_hz"] * 1000
            with self._connection() as db:
                targets: dict[int, dict[str, Any]] = {}
                if kind == "adaptive_sweep":
                    target_rows = db.execute(
                        "SELECT payload FROM sweep_dwells WHERE run_id=? AND coverage_valid=1 "
                        "ORDER BY sequence",
                        (run_id,),
                    )
                    for target_row in target_rows:
                        dwell = json.loads(target_row["payload"])
                        for update in dwell["adaptive"]["target_updates"]:
                            targets[update["target_id"]] = update
                known_targets = list(targets.values())
                rows = db.execute(
                    "SELECT sequence,coverage_valid,payload FROM sweep_dwells "
                    "WHERE run_id=? ORDER BY sequence",
                    (run_id,),
                )
                for row in rows:
                    sequence = row["sequence"]
                    first_sequence = sequence if first_sequence is None else first_sequence
                    last_sequence = sequence
                    seen += 1
                    if not row["coverage_valid"]:
                        excluded += 1
                        continue
                    for episode in sweep_episodes(
                        json.loads(row["payload"]), frame_ms, known_targets
                    ):
                        if total >= offset and len(page) < limit:
                            page.append(episode)
                        total += 1
            if seen:
                analysis_status = "available"
            else:
                analysis_status = (
                    "pending" if session["status"] in ("running", "stale") else "missing"
                )
            retained_history_complete = (
                terminal
                and output_complete
                and first_sequence == 0
                and last_sequence is not None
                and last_sequence + 1 == seen
            )
            note = (
                "Confirmed tracks from healthy dwells only. Sweep coverage is intermittent; "
                "target links may use run-level frequency grouping after local target updates "
                "stop; they are not device identities. Modulation is episode-specific only "
                "where bounded scan/hold-window evidence is present. "
                "Empty episodes do not prove RF silence."
            )
        else:
            raise ValueError("session has no sweep or wide inspection episodes")
        return {
            "schema_version": "surf.signal_episodes.v3",
            "run_id": run_id,
            "capture_id": session["capture_id"],
            "source": session["source"],
            "session_status": session["status"],
            "analysis_kind": kind,
            "analysis_status": analysis_status,
            "report_valid": report_valid,
            "retained_history_complete": retained_history_complete,
            "excluded_unhealthy_dwells": excluded,
            "omitted_episode_windows": omitted_episode_windows,
            "total_episode_count": total,
            "offset": offset,
            "limit": limit,
            "has_more": offset + len(page) < total,
            "raw_iq_exposed": False,
            "episodes": page,
            "note": note,
        }

    def _evaluate_watch(
        self,
        db: sqlite3.Connection,
        run_id: str,
        data: dict[str, Any],
        encoded: str,
        now: float,
    ) -> None:
        watch = db.execute("SELECT * FROM watches WHERE run_id=?", (run_id,)).fetchone()
        if watch is None:
            return
        rule = json.loads(watch["rule"])
        if (
            abs(data["frequency_hz"] - rule["frequency_hz"]) > rule["tolerance_hz"]
            or data["peak_power_dbfs"] < rule["min_peak_power_dbfs"]
            or data["detected_time_ms"] < rule["min_detected_ms"]
            or any(
                lo <= data["frequency_hz"] <= hi for lo, hi in rule.get("excluded_ranges_hz", ())
            )
        ):
            return
        if (
            watch["last_alert_at"] is not None
            and now - watch["last_alert_at"] < rule["cooldown_seconds"]
        ):
            return
        key = (data["capture_id"], data["observation_id"])
        alerted = db.execute(
            "SELECT watch_alerted FROM observations WHERE capture_id=? AND observation_id=?", key
        ).fetchone()[0]
        if alerted:
            return
        db.execute(
            "INSERT OR IGNORE INTO watch_alerts VALUES(?,?,?,?,?,?)",
            (uuid.uuid4().hex, watch["watch_id"], *key, now, encoded),
        )
        db.execute("UPDATE watches SET last_alert_at=? WHERE watch_id=?", (now, watch["watch_id"]))
        db.execute(
            "UPDATE observations SET watch_alerted=1 WHERE capture_id=? AND observation_id=?", key
        )

    def request_stop(self, run_id: str) -> dict[str, Any]:
        identifier(run_id)
        with self._connection() as db:
            db.execute(
                "UPDATE captures SET stop_requested=1 WHERE run_id=? AND status='running'",
                (run_id,),
            )
        return self.receiver_status(run_id)

    def stop_requested(self, run_id: str) -> bool:
        with self._connection() as db:
            row = db.execute(
                "SELECT stop_requested FROM captures WHERE run_id=?", (run_id,)
            ).fetchone()
        # Losing session metadata must stop the receiver, not create an unmanaged capture.
        return row is None or bool(row[0])

    def next_alert(self, run_id: str, after_alert_id: str | None = None) -> dict[str, Any] | None:
        """Read in insertion order. An expired cursor must never replay an old match."""
        identifier(run_id)
        with self._connection() as db:
            db.execute("BEGIN")
            cutoff = self.clock() - self.retention.max_age_seconds
            cursor = 0
            if after_alert_id is not None:
                row = db.execute(
                    "SELECT a.rowid FROM watch_alerts a JOIN watches w USING(watch_id) "
                    "WHERE w.run_id=? AND a.alert_id=? AND a.created_at>=?",
                    (run_id, identifier(after_alert_id), cutoff),
                ).fetchone()
                if row is None:
                    raise ValueError("unknown or expired watch cursor; check list_watch_alerts")
                cursor = row[0]
            row = db.execute(
                "SELECT a.* FROM watch_alerts a JOIN watches w USING(watch_id) "
                "WHERE w.run_id=? AND a.rowid>? AND a.created_at>=? ORDER BY a.rowid LIMIT 1",
                (run_id, cursor, cutoff),
            ).fetchone()
        if row is None:
            return None
        return {**dict(row), "run_id": run_id, "observation": json.loads(row["observation"])}

    def list_alerts(self, limit: int = 50, run_id: str | None = None) -> dict[str, Any]:
        integer(limit, "limit", 1, 200)
        if run_id is not None:
            identifier(run_id)
        with self._connection() as db:
            self._prune(db, self.clock())
            rows = db.execute(
                "SELECT a.*,w.run_id,w.rule,c.status AS capture_status FROM watch_alerts a "
                "JOIN watches w USING(watch_id) JOIN captures c USING(run_id) "
                "WHERE (? IS NULL OR w.run_id=?) ORDER BY a.created_at DESC,a.rowid DESC LIMIT ?",
                (run_id, run_id, limit),
            ).fetchall()
        alerts = []
        for row in rows:
            item = dict(row)
            item["observation"] = json.loads(item["observation"])
            item["rule"] = json.loads(item["rule"])
            alerts.append(item)
        return {
            "alerts": alerts,
            "retention": self.storage_status(),
            "note": "Stored metadata triggers, not device identifications or push notifications.",
        }

    def finish_capture(
        self, run_id: str, status: str, summary: Any = None, error: str | None = None
    ) -> None:
        if status not in ("completed", "cancelled", "failed"):
            raise ValueError("invalid terminal status")
        clean = validate_summary(summary) if summary is not None else None
        with self._connection() as db:
            if clean is not None:
                self._bind(db, run_id, identifier(clean["capture_id"]))
            db.execute(
                "UPDATE captures SET status=?,finished_at=?,heartbeat=?,summary=?,error=? "
                "WHERE run_id=? AND status='running'",
                (
                    status,
                    self.clock(),
                    self.clock(),
                    json.dumps(clean) if clean else None,
                    error[:300] if error else None,
                    run_id,
                ),
            )
            self._prune(db, self.clock())

    def _prune(self, db: sqlite3.Connection, now: float) -> None:
        # Count and delete from the same snapshot, even for read-side pruning.
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        cutoff = now - self.retention.max_age_seconds
        before = db.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
        old_captures = db.execute("SELECT COUNT(*) FROM captures").fetchone()[0]
        before_alerts = db.execute("SELECT COUNT(*) FROM watch_alerts").fetchone()[0]
        before_dwells = db.execute("SELECT COUNT(*) FROM sweep_dwells").fetchone()[0]
        db.execute("DELETE FROM observations WHERE updated_at < ?", (cutoff,))
        db.execute(
            "DELETE FROM observations WHERE rowid IN (SELECT rowid FROM observations "
            "ORDER BY updated_at DESC,rowid DESC LIMIT -1 OFFSET ?)",
            (self.retention.max_observations,),
        )
        db.execute("DELETE FROM captures WHERE heartbeat < ?", (cutoff,))
        db.execute(
            "DELETE FROM captures WHERE rowid IN (SELECT rowid FROM captures "
            "ORDER BY heartbeat DESC,rowid DESC LIMIT -1 OFFSET ?)",
            (self.retention.max_captures,),
        )
        after = db.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
        captures = db.execute("SELECT COUNT(*) FROM captures").fetchone()[0]
        db.execute("DELETE FROM watch_alerts WHERE created_at < ?", (cutoff,))
        db.execute(
            "DELETE FROM watch_alerts WHERE rowid IN (SELECT rowid FROM watch_alerts "
            "ORDER BY created_at DESC,rowid DESC LIMIT -1 OFFSET ?)",
            (MAX_ALERTS,),
        )
        after_alerts = db.execute("SELECT COUNT(*) FROM watch_alerts").fetchone()[0]
        db.execute("DELETE FROM sweep_dwells WHERE started_at < ?", (cutoff,))
        db.execute(
            "DELETE FROM sweep_dwells WHERE rowid IN (SELECT rowid FROM sweep_dwells "
            "ORDER BY started_at DESC,rowid DESC LIMIT -1 OFFSET ?)",
            (MAX_RETAINED_DWELLS,),
        )
        after_dwells = db.execute("SELECT COUNT(*) FROM sweep_dwells").fetchone()[0]
        db.execute(
            "UPDATE storage_stats SET pruned_observations=pruned_observations+?, "
            "pruned_captures=pruned_captures+?,pruned_alerts=pruned_alerts+?, "
            "pruned_sweep_dwells=pruned_sweep_dwells+? WHERE id=1",
            (
                before - after,
                old_captures - captures,
                before_alerts - after_alerts,
                before_dwells - after_dwells,
            ),
        )

    def receiver_status(self, run_id: str | None = None) -> dict[str, Any]:
        if run_id is not None:
            identifier(run_id)
        now = self.clock()
        with self._connection() as db:
            self._prune(db, now)
            row = db.execute(
                "SELECT * FROM captures WHERE (? IS NULL OR run_id=?) "
                "ORDER BY started_at DESC,rowid DESC LIMIT 1",
                (run_id, run_id),
            ).fetchone()
            watch = (
                db.execute("SELECT * FROM watches WHERE run_id=?", (row["run_id"],)).fetchone()
                if row
                else None
            )
        if row is None:
            if run_id is not None:
                raise ValueError("unknown or expired monitoring session")
            return {"status": "not_monitored", "monitoring": False, "failure": None}
        data = dict(row)
        data["failure"] = (
            {
                "code": "unsupported_metadata_schema",
                "message": UNSUPPORTED_METADATA_SCHEMA_ERROR,
                "next_step": "Rebuild surf-rf, then restart the MCP server.",
            }
            if data["error"] == UNSUPPORTED_METADATA_SCHEMA_ERROR
            else None
        )
        if data["status"] == "failed" and data["failure"] is None:
            if data["summary"] is None:
                data["failure"] = {
                    "code": "final_health_unavailable",
                    "message": "Capture failed without a usable final receiver summary. "
                    "Retained activity may be partial. Loss and final coverage are unknown.",
                    "next_step": "Check receiver readiness and the receiver build before retrying.",
                }
            else:
                data["failure"] = {
                    "code": "capture_failed",
                    "message": "Capture or output validation failed. Results may be partial.",
                    "next_step": "Review the receiver summary and check readiness before retrying.",
                }
        data["watch"] = (
            {"watch_id": watch["watch_id"], **json.loads(watch["rule"])}
            if watch is not None
            else None
        )
        data["stop_requested"] = bool(data["stop_requested"])
        data["settings"] = json.loads(data["settings"])
        data["summary"] = json.loads(data["summary"]) if data["summary"] else None
        # A collector can publish a heartbeat after the pre-query pruning timestamp.
        age = self.clock() - data["heartbeat"]
        data["monitoring"] = data["status"] == "running" and 0 <= age <= FRESH_SECONDS
        if data["status"] == "running" and not data["monitoring"]:
            data["status"] = "stale"
        data["sample_flow_verified"] = (
            data["summary"]["processed_samples"] > 0
            if data["summary"]
            else data["capture_id"] is not None
        )
        data["coverage_note"] = (
            "Swept tuning; coverage is intermittent and recorded per healthy dwell."
            if "sweep_start_hz" in data["settings"]
            else "Fixed tuning only; filter edges and DC mask are not fully observed."
        )
        return data

    def recent(self, limit: int = 50, since_seconds: float = 3600) -> dict[str, Any]:
        integer(limit, "limit", 1, 200)
        number(since_seconds, "since_seconds", 0.001, 604800)
        with self._connection() as db:
            self._prune(db, self.clock())
            rows = db.execute(
                "SELECT o.payload,o.amc,o.updated_at,c.status,c.heartbeat FROM observations o "
                "JOIN captures c USING(run_id) WHERE o.updated_at>=? "
                "ORDER BY o.updated_at DESC,o.rowid DESC LIMIT ?",
                (self.clock() - since_seconds, limit),
            ).fetchall()
        return {
            "receiver": self.receiver_status(),
            "observations": [
                {
                    **json.loads(r["payload"]),
                    **({"amc": json.loads(r["amc"])} if r["amc"] else {}),
                    "received_at": r["updated_at"],
                    "capture_status": "stale"
                    if r["status"] == "running"
                    and not 0 <= self.clock() - r["heartbeat"] <= FRESH_SECONDS
                    else r["status"],
                }
                for r in rows
            ],
            "limit": limit,
            "retention": self.storage_status(),
        }

    def active(self, limit: int = 50) -> dict[str, Any]:
        integer(limit, "limit", 1, 200)
        now = self.clock()
        with self._connection() as db:
            self._prune(db, now)
            rows = db.execute(
                """SELECT o.payload,o.run_id FROM observations o JOIN captures c USING(run_id)
                WHERE o.state='active' AND c.status='running'
                AND c.heartbeat BETWEEN ? AND ? AND o.updated_at BETWEEN ? AND ?
                ORDER BY o.updated_at DESC,o.rowid DESC LIMIT ?""",
                (now - FRESH_SECONDS, now, now - FRESH_SECONDS, now, limit),
            ).fetchall()
        receiver = self.receiver_status()
        return {
            "receiver": receiver,
            "signals": [
                json.loads(r[0])
                for r in rows
                if receiver["monitoring"] and r["run_id"] == receiver["run_id"]
            ],
            "freshness_seconds": FRESH_SECONDS,
            "note": "Recent confirmed tracks, not devices; no results is not proof of silence.",
        }

    def band_summary(
        self, start_freq_hz: int, end_freq_hz: int, since_seconds: float = 300
    ) -> dict[str, Any]:
        integer(start_freq_hz, "start_freq_hz", 0, 6_000_000_000)
        integer(end_freq_hz, "end_freq_hz", start_freq_hz + 1, 6_000_000_000)
        number(since_seconds, "since_seconds", 0.001, 604800)
        with self._connection() as db:
            self._prune(db, self.clock())
            rows = db.execute(
                """SELECT source,COUNT(*) AS track_count,
                SUM(json_extract(payload,'$.detection_count')) AS detection_count,
                MAX(json_extract(payload,'$.peak_power_dbfs')) AS peak_power_dbfs,
                MIN(json_extract(payload,'$.first_seen')) AS first_seen,
                MAX(json_extract(payload,'$.last_seen')) AS last_seen
                FROM observations WHERE frequency_hz BETWEEN ? AND ? AND updated_at>=?
                GROUP BY source""",
                (start_freq_hz, end_freq_hz, self.clock() - since_seconds),
            ).fetchall()
        return {
            "start_freq_hz": start_freq_hz,
            "end_freq_hz": end_freq_hz,
            "since_seconds": since_seconds,
            "by_source": [dict(r) for r in rows],
            "receiver": self.receiver_status(),
            "retention": self.storage_status(),
            "note": (
                "Retained track snapshots, not exhaustive coverage or device counts. "
                "Power is dBFS, not energy or dBm."
            ),
        }

    def storage_status(self) -> dict[str, Any]:
        with self._connection() as db:
            self._prune(db, self.clock())
            return {
                "observation_count": db.execute("SELECT COUNT(*) FROM observations").fetchone()[0],
                "capture_count": db.execute("SELECT COUNT(*) FROM captures").fetchone()[0],
                "inspection_count": db.execute("SELECT COUNT(*) FROM inspections").fetchone()[0],
                "wide_inspection_count": db.execute(
                    "SELECT COUNT(*) FROM wide_inspections"
                ).fetchone()[0],
                "sweep_dwell_count": db.execute("SELECT COUNT(*) FROM sweep_dwells").fetchone()[0],
                "alert_count": db.execute("SELECT COUNT(*) FROM watch_alerts").fetchone()[0],
                "max_alerts": MAX_ALERTS,
                "max_sweep_dwells": MAX_RETAINED_DWELLS,
                "max_observations": self.retention.max_observations,
                "max_captures": self.retention.max_captures,
                "max_age_seconds": self.retention.max_age_seconds,
                "main_database_budget_bytes": DB_BUDGET_BYTES,
                "raw_iq_stored": False,
                **dict(
                    db.execute(
                        "SELECT pruned_observations,pruned_captures,pruned_alerts,"
                        "pruned_sweep_dwells "
                        "FROM storage_stats"
                    ).fetchone()
                ),
            }
