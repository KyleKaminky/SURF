"""Receiver freshness uses the time after the capture row was read."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from surf_analysis.observation_store import ObservationRepository
from test_observation_store import settings


def test_heartbeat_published_during_status_read_is_fresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [1000.0]
    repo = ObservationRepository(tmp_path / "obs.db", clock=lambda: clock[0])
    run = repo.start_capture("simulated", settings())
    original_connection = repo._connection

    @contextmanager
    def connection_after_heartbeat() -> Iterator[sqlite3.Connection]:
        # Deterministically publish a heartbeat between the status call's initial
        # clock sample and its row read, as a concurrent collector can do.
        clock[0] += 0.1
        with original_connection() as db:
            db.execute("UPDATE captures SET heartbeat=? WHERE run_id=?", (clock[0], run))
            yield db
        clock[0] += 0.1

    monkeypatch.setattr(repo, "_connection", connection_after_heartbeat)
    status = repo.receiver_status(run)
    assert status["status"] == "running"
    assert status["monitoring"] is True
    assert status["sample_flow_verified"] is False


@pytest.mark.parametrize("heartbeat_offset", [-4.0, 1.0])
def test_expired_or_future_heartbeat_remains_stale(tmp_path: Path, heartbeat_offset: float) -> None:
    repo = ObservationRepository(tmp_path / "obs.db", clock=lambda: 1000.0)
    run = repo.start_capture("simulated", settings())
    with sqlite3.connect(repo.path) as db:
        db.execute(
            "UPDATE captures SET heartbeat=? WHERE run_id=?", (1000.0 + heartbeat_offset, run)
        )
    status = repo.receiver_status(run)
    assert status["status"] == "stale"
    assert status["monitoring"] is False
