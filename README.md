# SURF

Signal Understanding & Radio Forensics.

SURF is an event-driven RF observability system. The Rust layer keeps raw IQ local to the DSP process, reduces it into structured RF events, and emits newline-delimited JSON. Python analysis consumes those events for clustering and history. The MCP layer exposes only structured summaries to an LLM analyst.

## Product Direction

SURF is growing into a conversational RF observatory that combines trustworthy
signal observations with selective protocol decoding, personal investigation,
watches, and historical comparison.

Read the [product specification](docs/product-spec.md) for the intended user
experience, requirements, current milestone, acceptance gates, and deferred
ideas. It guides development priorities; the implementation notes below
describe what exists today. Coding contributors should also read
[AGENTS.md](AGENTS.md).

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
- Experimental persistent `hackrf-native` source using libhackrf directly
- Bounded IQ buffer pool, sample-position timing, and host queue drop counters
- Interruptible capture deadlines and Ctrl-C/SIGTERM handling
- FFT snapshots using `rustfft`
- Simple burst detection
- Conservative `UNKNOWN` modulation until a validated classifier is implemented
- Structured RF events as NDJSON
- Opt-in multi-region detection and bounded signal observation tracking in Rust
- Configurable observation confirmation with explicit filtered-track counters
- Python analyzer skeleton for recent events and frequency-based clusters
- SQLite-backed structured event and survey storage
- MCP survey tools for background RF surveys and structured results
- Bounded observation SQLite storage, a supervised metadata collector, and MCP observation queries
- Exclusive receiver control, bounded monitoring sessions, and metadata-only frequency-watch alerts
- On-demand narrow-channel inspection, residual carrier correction, and experimental OOK/FSK/AM-like evidence
- Versioned inspection plots with amplitude-gated I/Q density and quantile-banded time traces
- Known-truth synthetic modulation gallery for classifier development
- On-demand 100-200 kHz spectral co-occurrence inspection with bounded component metadata
- Bounded, paginated signal episodes with sweep tracks and per-window wide spectral evidence
- Bounded native HackRF sweeps with per-dwell coverage, health, and candidate metadata

The normal SURF runtime keeps raw IQ in Rust. Bounded opt-in development probes
may send selected IQ to a pinned local rtl_433 child through a private pipe;
see [the ownership decision](docs/decisions/0001-local-decoder-iq-evaluation.md).

The direct Rust receiver powers fixed monitoring, watches, inspection, and bounded
native sweeps. The older Python MCP survey runner still uses the CLI backend and
is retained only for compatibility.
See [receiver development notes](docs/receiver.md) for validation and limitations.
See [signal observations](docs/observations.md) for the new `--output observations`
mode, merge rules, and versioned schema. The legacy survey path still consumes frame events.
The new [observation collector and MCP queries](docs/observation-service.md) store
metadata only, with bounded retention. Monitoring and frequency watches can now be
started/stopped through MCP or run from the terminal with `surf-watch`. Remaining
work includes alert delivery, long-duration sweep validation, and coordinating
inspection or watches with time-shared surveys.

See [signal inspection](docs/signal-inspection.md) for bounded IQ-density diagnostics,
experimental OOK/FSK/AM/FM-like evidence, MCP inspection tools, synthetic
fixtures, and standalone plot reports.
See [wide spectral inspection](docs/wide-inspection.md) for grouped peak and
same-frame overlap evidence without a modulation claim.
See [signal episodes](docs/signal-episodes.md) for the unified metadata-only
activity view across sweeps and wide inspection.
See [native sweeps](docs/native-sweeps.md) for long-running range discovery and
explicit, intermittent coverage. See [adaptive sweeps](docs/adaptive-sweeps.md)
for quick looks, revisited targets, and bounded modulation inspection. The
older frame-event survey is not the recommended long-scan path.
The normal activity/watch stream still reports UNKNOWN modulation.

The [survey-to-decoder development probe](docs/m2-survey-decode.md) can select
one observed frequency, retain up to three memory-only windows, and try
rtl_433's built-in decoders after reception stops. Its results are experimental
and are not yet part of the MCP chat workflow.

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

With libhackrf installed and a HackRF One connected, build once and try direct reception
(macOS/Linux). This is a fixed-frequency observation, not a range scan:

```bash
cargo build --release -p surf-rf
./target/release/surf-rf \
  --source hackrf-native \
  --center-freq-hz 434100000 \
  --sample-rate-hz 8000000 \
  --burst-threshold-db 18 \
  --duration-seconds 60
```

libhackrf is loaded at runtime from Homebrew, MacPorts, or the system loader.
Override discovery with `--hackrf-library /absolute/path/to/libhackrf.dylib`.
The radio is opened once for the capture. Only structured events go to stdout;
a final `capture_summary` with counters goes to stderr. Omit `--duration-seconds`
for continuous capture; Ctrl-C stops it. No automatic reconnection is implemented yet.

The original CLI backend remains available:

```bash
cargo run -p surf-rf -- \
  --source hackrf \
  --hackrf-transfer-path /opt/local/bin/hackrf_transfer \
  --center-freq-hz 433920000 \
  --sample-rate-hz 2000000 \
  --fft-size 2048 \
  --dc-suppression-bins 5
```

DC suppression leaves a blind interval around the tuning center. Tune away from the exact
frequency you want to observe. Power is relative FFT-bin dBFS, not calibrated dBm.

Pipe events into the Python analyzer:

```bash
cargo run -p surf-rf -- --source simulated --frames 100 \
  | uv run surf-analysis
```

Run Python tests:

```bash
uv run pytest
```

Rust validation and the repeatable DSP-only benchmark:

```bash
cargo test -p surf-rf
cargo clippy -p surf-rf --all-targets -- -D warnings
cargo bench -p surf-rf --bench detector
```

The native ABI tests build a small test-only C library with `cc`; no radio is required.

## MCP Sweep Workflow

Run the MCP server:

```bash
uv run surf-mcp
```

An MCP-capable LLM client can then call:

- `start_native_sweep(start_freq_hz, end_freq_hz, duration_seconds, dwell_seconds, sample_rate_hz=8000000)`
- `start_adaptive_sweep(start_freq_hz, end_freq_hz, duration_seconds=1200, scan_seconds=0.5, hold_seconds=5, target_signal_seconds=5)`
- `get_native_sweep_status(run_id)`
- `get_native_sweep_results(run_id)`
- `get_signal_episodes(run_id, limit=50, offset=0)`
- `list_native_sweep_dwells(run_id, limit, offset)`
- `stop_native_sweep(run_id)`
- `list_recent_events(limit)`
- `get_band_summary(band)`
- `get_device_clusters()`

The intended analyst workflow is:

```text
start_native_sweep(300000000, 450000000, 1200, 2)
get_native_sweep_status(run_id)
get_native_sweep_results(run_id)
```

Native results include sampled coverage, receiver health, and bounded candidate
frequency bins. Fixed-sweep candidates remain UNKNOWN; adaptive targets can
carry provisional Rust-only inspection guesses and completion progress.
These records use `.surf/observations.sqlite3` by default and never contain IQ.
The older `start_survey` tools and `.surf/surf.sqlite3` frame-event store remain
available, but they are not the recommended long-running scan path.

## Safety Boundary

SURF is designed for RF environment understanding, not surveillance.

- Rust owns raw IQ in the normal runtime.
- Explicitly bounded development probes may pass selected IQ to a pinned local
  decoder through a private pipe.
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
