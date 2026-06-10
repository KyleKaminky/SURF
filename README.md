# SURF

Signal Understanding & Radio Forensics.

SURF is an event-driven RF observability system. The Rust layer keeps raw IQ local to the DSP process, reduces it into structured RF events, and emits newline-delimited JSON. Python analysis consumes those events for clustering and history. The MCP layer exposes only structured summaries to an LLM analyst.

## MVP Architecture

```text
HackRF One / Simulator
        |
        v
Rust DSP event generator  ->  RF event NDJSON
        |
        v
Python analysis layer     ->  device clusters and summaries
        |
        v
MCP tools                 ->  LLM RF analyst
```

## Current Status

Implemented now:

- Rust `surf-rf` binary
- Simulated IQ source for local development
- HackRF CLI source using `hackrf_transfer`
- FFT snapshots using `rustfft`
- Simple burst detection
- OOK/FSK modulation heuristic
- Structured RF events as NDJSON
- Python analyzer skeleton for recent events and frequency-based clusters
- SQLite-backed structured event and survey storage
- MCP survey tools for background RF surveys and structured results

Raw IQ is never emitted beyond the Rust process.

## Quick Start

Install/sync the Python environment with `uv`:

```bash
uv sync --dev
```

Install Rust, then run the simulated source:

```bash
cargo run -p surf-rf -- \
  --source simulated \
  --center-freq-hz 433920000 \
  --sample-rate-hz 2000000 \
  --fft-size 2048 \
  --frames 25
```

With HackRF tools installed and a HackRF One connected:

```bash
cargo run -p surf-rf -- \
  --source hackrf \
  --hackrf-transfer-path /opt/local/bin/hackrf_transfer \
  --center-freq-hz 433920000 \
  --sample-rate-hz 2000000 \
  --fft-size 2048 \
  --dc-suppression-bins 5
```

Pipe events into the Python analyzer:

```bash
cargo run -p surf-rf -- --source simulated --frames 100 \
  | uv run surf-analysis
```

Run Python tests:

```bash
uv run pytest
```

## MCP Survey Workflow

Run the MCP server:

```bash
uv run surf-mcp
```

An MCP-capable LLM client can then call:

- `start_survey(start_freq_hz, end_freq_hz, duration_minutes)`
- `get_survey_status(survey_id)`
- `get_survey_results(survey_id)`
- `stop_survey(survey_id)`
- `list_recent_events(limit)`
- `get_band_summary(band)`
- `get_device_clusters()`

The intended analyst workflow is:

```text
start_survey(433000000, 435000000, 20)
get_survey_status(...)
get_survey_results(...)
```

Survey results include structured active-signal summaries with approximate first/last seen time,
burst count, center frequency, power, bandwidth, and modulation guess. The survey store defaults
to `.surf/surf.sqlite3` under the repo root and contains structured events only, never raw IQ.

## Safety Boundary

SURF is designed for RF environment understanding, not surveillance.

- Rust may handle raw IQ internally.
- Python receives structured RF events only.
- MCP exposes structured events, summaries, clusters, and anomalies only.
- LLMs never receive raw IQ.

## Repository Layout

```text
crates/surf-rf/       Rust DSP event generator
packages/surf_analysis/ Python event analysis and clustering
packages/surf_mcp/      MCP server skeleton
schemas/             JSON schemas for layer boundaries
docs/                Architecture and operating notes
```
