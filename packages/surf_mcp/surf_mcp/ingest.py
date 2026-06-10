from __future__ import annotations

import json
from collections.abc import Iterable

from surf_analysis import RfEvent

from .server import repository


def ingest_ndjson(lines: Iterable[str]) -> int:
    accepted = 0
    for line in lines:
        line = line.strip()
        if not line:
            continue
        repository.add_event(RfEvent.from_json(json.loads(line)))
        accepted += 1
    return accepted
