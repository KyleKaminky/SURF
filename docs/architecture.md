# SURF Architecture

SURF is intentionally layered so high-volume, privacy-sensitive RF data is reduced before it reaches analysis or LLM tooling.

## Layer 1: Rust DSP

Responsibilities:

- Interface with HackRF One through `hackrf_transfer`
- Stream signed 8-bit interleaved IQ samples
- Compute FFT snapshots
- Estimate noise floor and burst candidates
- Emit structured RF events as newline-delimited JSON

The Rust process owns raw IQ. No raw IQ is written to stdout, logs, Python, MCP, or LLM tools.

## Layer 2: Python Analysis

Responsibilities:

- Receive RF events
- Keep rolling in-memory history
- Cluster repeated signals into device-like groups
- Summarize active devices and bands
- Flag simple anomalies compared with baseline

The MVP starts with deterministic frequency/time clustering before adding ML.

## Layer 3: MCP Server

Responsibilities:

- Expose structured tools:
  - `list_recent_events(limit)`
  - `get_band_summary(band)`
  - `get_device_clusters()`
  - later: `scan_spectrum(start_freq, end_freq)`
  - later: `investigate_signal(frequency)`
  - later: `compare_baseline(time_range)`

MCP tools must return structured summaries only.

## Layer 4: LLM Analyst

The LLM is an RF analyst that reasons over event summaries, clusters, and anomalies. It never sees raw IQ.

