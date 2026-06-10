from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any, ParamSpec, TypeVar, cast

from surf_analysis import SQLiteEventRepository

from .survey_manager import SurveyManager, SurveyRequest

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DB_PATH = REPO_ROOT / ".surf" / "surf.sqlite3"

repository = SQLiteEventRepository(os.environ.get("SURF_DB_PATH", DEFAULT_DB_PATH))
survey_manager = SurveyManager(repository=repository, repo_root=REPO_ROOT)

FastMCPServer: Any
try:
    from mcp.server.fastmcp import FastMCP as _FastMCPServer
except ImportError:  # pragma: no cover - lets core functions run without MCP installed.
    FastMCPServer = None
else:
    FastMCPServer = _FastMCPServer

P = ParamSpec("P")
R = TypeVar("R")

mcp: Any | None = FastMCPServer("SURF") if FastMCPServer is not None else None


def mcp_tool(func: Callable[P, R]) -> Callable[P, R]:
    if mcp is None:
        return func
    return cast(Callable[P, R], mcp.tool()(func))


@mcp_tool
def list_recent_events(limit: int = 50) -> list[dict[str, Any]]:
    """List recent structured RF events observed by SURF."""
    return repository.recent_events(limit)


@mcp_tool
def get_band_summary(band: str) -> dict[str, Any]:
    """Summarize recent structured events in a named ISM band."""
    bands = {
        "433": (433_000_000, 435_000_000),
        "915": (902_000_000, 928_000_000),
    }
    if band not in bands:
        raise ValueError(f"unknown band {band!r}; supported bands: {sorted(bands)}")
    return repository.band_summary(*bands[band])


@mcp_tool
def get_device_clusters() -> list[dict[str, Any]]:
    """Return simple device-like clusters inferred from structured RF events."""
    return repository.device_clusters()


@mcp_tool
def start_survey(
    start_freq_hz: int,
    end_freq_hz: int,
    duration_minutes: float,
    source: str = "hackrf",
    sample_rate_hz: int = 2_000_000,
    fft_size: int = 2048,
    dwell_seconds: float = 2.0,
    burst_threshold_db: float = 12.0,
    dc_suppression_bins: int = 5,
    hackrf_transfer_path: str = "/opt/local/bin/hackrf_transfer",
) -> dict[str, Any]:
    """Start a background RF survey job over a frequency range."""
    request = SurveyRequest(
        start_freq_hz=start_freq_hz,
        end_freq_hz=end_freq_hz,
        duration_seconds=duration_minutes * 60,
        source=source,
        sample_rate_hz=sample_rate_hz,
        fft_size=fft_size,
        dwell_seconds=dwell_seconds,
        burst_threshold_db=burst_threshold_db,
        dc_suppression_bins=dc_suppression_bins,
        hackrf_transfer_path=hackrf_transfer_path,
    )
    return survey_manager.start_survey(request)


@mcp_tool
def get_survey_status(survey_id: str) -> dict[str, Any]:
    """Get status, progress, and event count for a background RF survey."""
    return survey_manager.get_status(survey_id)


@mcp_tool
def get_survey_results(survey_id: str) -> dict[str, Any]:
    """Return structured RF survey results, active signals, and device clusters."""
    return survey_manager.get_results(survey_id)


@mcp_tool
def stop_survey(survey_id: str) -> dict[str, Any]:
    """Request that a running RF survey stop."""
    return survey_manager.stop_survey(survey_id)


@mcp_tool
def list_surveys(limit: int = 20) -> list[dict[str, Any]]:
    """List recent RF survey jobs."""
    return repository.list_surveys(limit)


def main() -> None:
    if mcp is None:
        raise RuntimeError("install the 'mcp' package to run the SURF MCP server")
    mcp.run()


if __name__ == "__main__":
    main()
