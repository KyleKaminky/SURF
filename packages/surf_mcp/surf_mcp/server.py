from __future__ import annotations

from surf_analysis import EventStore

store = EventStore()

try:
    from mcp.server.fastmcp import FastMCP
except ImportError:  # pragma: no cover - lets core functions run without MCP installed.
    FastMCP = None

mcp = FastMCP("SURF") if FastMCP is not None else None


def mcp_tool(func):
    if mcp is None:
        return func
    return mcp.tool()(func)


@mcp_tool
def list_recent_events(limit: int = 50) -> list[dict]:
    return store.recent_events(limit)


@mcp_tool
def get_band_summary(band: str) -> dict:
    bands = {
        "433": (433_000_000, 435_000_000),
        "915": (902_000_000, 928_000_000),
    }
    if band not in bands:
        raise ValueError(f"unknown band {band!r}; supported bands: {sorted(bands)}")
    return store.band_summary(*bands[band])


@mcp_tool
def get_device_clusters() -> list[dict]:
    return store.device_clusters()


def main() -> None:
    if mcp is None:
        raise RuntimeError("install the 'mcp' package to run the SURF MCP server")
    mcp.run()


if __name__ == "__main__":
    main()
