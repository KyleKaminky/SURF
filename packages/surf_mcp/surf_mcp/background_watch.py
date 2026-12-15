"""One explicit, finite local watch which can outlive its starting stdio connection."""

from __future__ import annotations

import asyncio
import json
import os
import selectors
import signal
import subprocess
import sys
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from surf_analysis.observation_store import ObservationRepository
from surf_analysis.observations import identifier, number
from surf_analysis.watch import FrequencyWatch

from .controller import MAX_MONITOR_SECONDS, ReceiverController
from .receiver_lease import ReceiverBusyError
from .receiver_readiness import ReceiverSource

MAC_NOTIFY = "/usr/bin/osascript"
LINUX_NOTIFY = "/usr/bin/notify-send"


def _notify(alert: dict[str, Any]) -> str:
    """Only numeric measurements and fixed strings can reach the OS notifier."""
    obs = alert["observation"]
    title = "SURF · Simulated watch" if obs["source"] == "simulated" else "SURF · HackRF watch"
    body = (
        f"{obs['frequency_hz'] / 1e6:.6f} MHz · {obs['peak_power_dbfs']:.1f} dBFS\n"
        f"{obs['detected_time_ms']:.1f} ms detected over {obs['duration_ms']:.1f} ms"
    )
    if sys.platform == "darwin":
        script = (
            "on run argv\n"
            "display notification (item 2 of argv) with title (item 1 of argv)\nend run"
        )
        args = [MAC_NOTIFY, "-e", script, "--", title, body]
    elif sys.platform.startswith("linux"):
        args = [LINUX_NOTIFY, "--", title, body]
    else:
        return "unavailable"
    try:
        result = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
            check=False,
        )
    except FileNotFoundError:
        return "unavailable"
    except (OSError, subprocess.TimeoutExpired):
        return "failed"
    return "submitted" if result.returncode == 0 else "failed"


def _delivery(repo: ObservationRepository, run_id: str, state: dict[str, Any]) -> None:
    # Keep the receipt on the watch, pruned transactionally with its session.
    with repo._connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT rule FROM watches WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise ValueError("watch is no longer retained")
        rule = json.loads(row[0])
        rule["delivery"] = state
        db.execute("UPDATE watches SET rule=? WHERE run_id=?", (json.dumps(rule), run_id))


def _supervise(controller: ReceiverController, job: dict[str, Any], stop: threading.Event) -> None:
    try:
        run = controller.start_frequency_watch(
            FrequencyWatch(**job["rule"]), job["duration_seconds"], job["source"]
        )
    except (RuntimeError, ValueError) as error:
        if isinstance(error, ValueError) and str(error).startswith("baseline "):
            print(str(error)[:250], flush=True)
        else:
            print("busy" if isinstance(error, ReceiverBusyError) else "unavailable", flush=True)
        return
    run_id = run["run_id"]
    repo = controller.repository
    receipt: dict[str, Any] = dict(
        background=True,
        desktop=job["desktop"],
        status="waiting",
        policy="One local desktop attempt on first match. All matches are stored."
        if job["desktop"]
        else "Stored matches only.",
    )
    _delivery(repo, run_id, receipt)
    # If the parent dies before accepting the run, shut down instead of orphaning it.
    print(run_id, flush=True)
    sys.stdout.close()
    with selectors.DefaultSelector() as selector:
        selector.register(sys.stdin, selectors.EVENT_READ)
        if not selector.select(5) or os.read(0, 1) != b"1":
            receipt["status"] = "not_acknowledged"
            _delivery(repo, run_id, receipt)
            return
    deadline = time.monotonic() + job["duration_seconds"] + 20
    while not stop.is_set():
        state = controller.status(run_id)
        if receipt["status"] == "waiting":
            first = repo.next_alert(run_id)
            if first:
                receipt.update(
                    alert_id=first["alert_id"],
                    status=_notify(first) if job["desktop"] else "stored",
                )
                _delivery(repo, run_id, receipt)
            elif state["status"] not in ("running", "stale"):
                receipt["status"] = (
                    "no_retained_match" if state["status"] == "completed" else state["status"]
                )
                _delivery(repo, run_id, receipt)
        if state["status"] not in ("running", "stale"):
            return
        if time.monotonic() >= deadline:
            if receipt["status"] == "waiting":
                receipt["status"] = "timed_out"
                _delivery(repo, run_id, receipt)
            return
        stop.wait(0.25)


async def start_background_watch(
    repo: ObservationRepository,
    rule: FrequencyWatch,
    duration_seconds: float,
    source: ReceiverSource,
    desktop: bool,
) -> dict[str, Any]:
    number(duration_seconds, "duration_seconds", 1, MAX_MONITOR_SECONDS)
    if source not in ("simulated", "hackrf-native") or type(desktop) is not bool:
        raise ValueError("Invalid source or desktop setting")
    job = dict(rule=asdict(rule), duration_seconds=duration_seconds, source=source, desktop=desktop)
    # The server supplies the database path. No user-supplied commands or file destinations.
    process = subprocess.Popen(
        [sys.executable, "-m", "surf_mcp.background_watch", str(repo.path), json.dumps(job)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    assert process.stdout and process.stdin
    threading.Thread(target=process.wait, daemon=True, name="surf-watch-reaper").start()
    # Keep the one-byte acknowledgement on the requesting task. Cancellation
    # closes the pipe without acknowledging, even if the worker thread is late.
    with process.stdin:
        state = await asyncio.to_thread(_ready, process, repo)
        process.stdin.write(b"1")
    return state


def _ready(process: subprocess.Popen[bytes], repo: ObservationRepository) -> dict[str, Any]:
    assert process.stdout
    with process.stdout, selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        if not selector.select(8):
            process.terminate()
            raise RuntimeError("Watch startup timed out. Recheck receiver status.")
        msg = os.read(process.stdout.fileno(), 1024).decode("utf-8").strip()
        if msg.startswith("baseline "):
            raise ValueError(msg)
        if msg == "busy":
            raise ReceiverBusyError("receiver busy: another SURF operation owns the receiver")
        if len(msg) != 32:
            raise RuntimeError("Watch could not start. Check receiver readiness.")
        return repo.receiver_status(identifier(msg))


def main() -> None:
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    controller = ReceiverController(ObservationRepository(Path(sys.argv[1])))
    try:
        _supervise(controller, json.loads(sys.argv[2]), stop)
    finally:
        controller.close()


if __name__ == "__main__":
    main()
