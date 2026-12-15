"""Wait in an active MCP request, without tying up receiver control or a worker."""

import asyncio
from typing import Any

from surf_analysis.observation_store import ObservationRepository
from surf_analysis.observations import number


async def wait_for_capture(
    repository: ObservationRepository,
    run_id: str,
    timeout_seconds: float,
    after_alert_id: str | None,
) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + number(timeout_seconds, "timeout_seconds", 0, 45)
    while True:
        session = await asyncio.to_thread(repository.receiver_status, run_id)
        if session["watch"]:
            alert = await asyncio.to_thread(repository.next_alert, run_id, after_alert_id)
            if alert is not None:
                return {"event": "watch_match", "alert": alert, "session": session}
        elif after_alert_id is not None:
            raise ValueError("a watch cursor requires a frequency watch")
        status = session["status"]
        if status != "running":
            return {"event": status, "session": session}
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return {"event": "timeout", "session": session}
        await asyncio.sleep(min(0.4, remaining))
