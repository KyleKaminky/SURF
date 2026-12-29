"""Score one manually labeled observation using only its retained AMC metadata."""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from ..amc_evidence import validate_association, validate_evidence
from ..observations import identifier, integer, validate_observation, validate_summary
from .taxonomy import normalize


def add_arguments(subparser: argparse.ArgumentParser) -> None:
    subparser.description = (
        "Compare a retained decision with independently known modulation on an authorized source."
    )
    subparser.add_argument("--db", required=True, type=Path, help="Observation SQLite database")
    subparser.add_argument("--run-id", required=True)
    subparser.add_argument("--observation-id", required=True, type=int)
    subparser.add_argument("--source", choices=["hackrf", "simulated"], default="hackrf")
    subparser.add_argument(
        "--truth", required=True, help="Exact variant, or UNKNOWN for a controlled out-of-set case"
    )


def _read(args: argparse.Namespace) -> sqlite3.Row:
    # ObservationRepository's constructor migrates and prunes. Evaluation must do neither.
    uri = args.db.expanduser().resolve().as_uri() + "?mode=ro"
    key = identifier(args.run_id), integer(args.observation_id, "observation_id", 1, 10**12)
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
            db.row_factory = sqlite3.Row
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 65536)
            row: sqlite3.Row | None = db.execute(
                """SELECT c.capture_id, c.source, c.status, c.finished_at, c.summary,
                          o.payload, o.amc
                   FROM captures c JOIN observations o USING(run_id, capture_id, source)
                   WHERE c.run_id=? AND o.observation_id=? AND o.state='ended'""",
                key,
            ).fetchone()
    except sqlite3.Error as exc:
        raise ValueError("Unable to read the specified AMC observation database") from exc
    if row is None:
        raise ValueError("No retained ended observation for this run and observation ID")
    if row["source"] != args.source:
        raise ValueError("Observation source differs from --source")
    if row["status"] != "completed" or row["finished_at"] is None or not row["summary"]:
        raise ValueError("Evaluation requires a completed capture with final receiver health")
    return row


def run(args: argparse.Namespace) -> dict[str, Any]:
    truth = normalize(args.truth)
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9_.:/+() -]{0,127}", truth):
        raise ValueError("Invalid modulation truth label")
    row = _read(args)
    summary = validate_summary(json.loads(row["summary"]))
    counters = summary["receiver"]
    if (
        summary["capture_id"] != row["capture_id"]
        or summary["status"] != "completed"
        or not summary["processed_samples"]
        or summary["sample_discontinuities"]
        or summary["output_incomplete"]
        or summary["unwritten_final_observations"]
        or counters["dropped_samples"]
        or counters["invalid_transfers"]
        or (row["source"] == "hackrf" and summary["drop_accounting"] != "host_queue_only")
    ):
        raise ValueError("Receiver health is incomplete or degraded")
    track = validate_observation(json.loads(row["payload"]))
    if (
        track["source"] != row["source"]
        or track["capture_id"] != row["capture_id"]
        or track["observation_id"] != args.observation_id
        or track["end_reason"] not in ("capture_end", "idle_timeout")
    ):
        raise ValueError("Observation lacks a matching, clean end")
    if row["amc"] is None:
        raise ValueError("Observation has no retained AMC decision")
    item = json.loads(row["amc"])
    evidence = validate_evidence(item, item.get("model", "") if isinstance(item, dict) else "")
    validate_association(track, evidence)

    # A typo or broader family is not evidence that the signal was out of distribution.
    labels = {normalize(key) for key in evidence["probabilities"]}
    excluded = None
    if evidence["status"] not in ("classified", "unknown"):
        excluded = evidence["status"]
    elif truth != "UNKNOWN" and truth not in labels:
        excluded = "truth_outside_model_classes"
    return {
        "run_id": args.run_id,
        "source": row["source"],
        "capture": summary,
        "manual_truth": truth,
        "prediction": evidence,
        "correct": None if excluded else truth == evidence["modulation"],
        "unscored_reason": excluded,
    }
