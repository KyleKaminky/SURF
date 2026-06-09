from __future__ import annotations

import json
import sys

from .models import RfEvent
from .store import EventStore


def main() -> int:
    store = EventStore()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue

        try:
            event = RfEvent.from_json(json.loads(line))
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            print(f"invalid event: {exc}", file=sys.stderr)
            continue

        store.add_event(event)
        summary = {
            "recent_event_count": len(store.recent_events(100)),
            "device_clusters": store.device_clusters(),
        }
        print(json.dumps(summary, separators=(",", ":")))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

