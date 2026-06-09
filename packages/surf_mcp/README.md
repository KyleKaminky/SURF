# SURF MCP Server

This package will expose SURF structured data to LLM clients.

Initial tools:

- `list_recent_events(limit)`
- `get_band_summary(band)`
- `get_device_clusters()`

The MCP server must only expose structured RF events and summaries. It must not expose raw IQ samples, files, buffers, or spectrogram matrices.

