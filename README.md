<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/surf-dark.png">
    <img src="docs/assets/surf.png" width="430" alt="SURF">
  </picture>
</h1>

<p align="center">
  <strong>Spectrum Understanding &amp; Radio Forensics</strong><br>
  Explore the radio spectrum in plain language.
</p>

<p align="center">
  <a href="#get-started">Get started</a> ·
  <a href="docs/demo.md">Demo prompts</a> ·
  <a href="docs/investigations.md">How investigations work</a> ·
  <a href="docs/architecture.md">Architecture</a>
</p>

**SURF is a receive-only signal analysis suite for software-defined radio (SDR).**
Use it with your favorite AI model in a chat app that supports local
Model Context Protocol (MCP) servers.

Ask SURF to scan a band, follow a signal on a live waterfall, estimate its
modulation or decode a supported broadcast. SURF runs locally with a
HackRF One or the [built-in simulator](#3-try-the-simulator).

Compare surveys across days to spot newly observed signals and see which
bursts keep coming back. Explore a week of activity on a heatmap, check for
gaps in coverage and set an alert for the next time a frequency becomes active.

> What's on the air between 92.25 and 92.75 MHz? Listen for a minute,
> show me a live waterfall and see if you can decode the station name.

In a HackRF One test, SURF found a peak at **92.511288 MHz**, then tuned to
**92.5 MHz** for a separate FM RDS listen. It recovered **Altitude** from
207 checked groups. The report shows when SURF listened, why it chose that
peak and whether it dropped samples.

![Simulated SURF waterfall with a peak-hold trace above three intermittent signals. Frequency increases to the right and time runs downward.](docs/assets/waterfall.png)

*Waterfall from the built-in simulator. In the interactive report, inspect
individual bins, replay the capture or save a PNG.*

## Get started

Use macOS or Linux with [uv](https://docs.astral.sh/uv/), Python 3.11+ and
[stable Rust](https://rustup.rs/). You can run the first investigation without
a radio. For live reception, install libhackrf and connect a HackRF One with
an antenna suited to the band.

### 1. Build from the checkout

```sh
git clone https://github.com/KyleKaminky/SURF.git
cd SURF
uv sync --frozen --dev
cargo build --release --locked -p surf-rf --bin surf-rf --example broadcast
```

### 2. Connect your chat client

Add SURF as a local **stdio** server. For clients that use `mcpServers`,
replace the checkout path below with the absolute path to the directory you built.

```json
{
  "mcpServers": {
    "surf": {
      "command": "uv",
      "args": ["--directory", "/absolute/path/to/SURF", "run", "--frozen", "surf-mcp"]
    }
  }
}
```

If your client cannot find `uv`, use its absolute path. Reconnect after
updates and start a fresh chat. [Check your connection](docs/observation-service.md#connect-a-chat-client)
with `get_runtime_info` if the investigation tools are missing.

### 3. Try the simulator

> Use SURF in simulation only. Investigate 97.16–97.66 MHz for 15 seconds.
> Follow one peak, show me the waterfall, try FM RDS and link the report.

Open the local HTML report on the computer running SURF. The separate RDS
fixture at **97.3 MHz** should return **SURF FM** and program ID **C0DE**.
The simulated survey, waterfall and decoder each use independent signals.

For a live test, ask SURF to check your HackRF and try the opening prompt
around a strong local FM station. Decoding is opt-in. A sweep visits each
frequency intermittently, and the receiver can run one job at a time.

## Explore further

> Compare today's 433.05–434.79 MHz survey with yesterday's. Which
> frequencies were active today but quiet yesterday? Show me a heatmap for
> the past week, then take a fresh look at the strongest recurring signal.
> What modulation does it look like, and why?

| Ask SURF to… | What you get |
| --- | --- |
| [Survey a range](docs/native-sweeps.md#try-the-survey-workflow) or [revisit active channels](docs/adaptive-sweeps.md) | A timeline of detections, listening windows and coverage gaps |
| [Inspect a signal](docs/wide-inspection.md) or [estimate its modulation](docs/signal-inspection.md) | A live waterfall or diagnostic plots showing whether a narrow signal resembles OOK, FSK, AM or FM |
| Try [automatic modulation classification](docs/amc.md) | Experimental model predictions for selected signals after a fixed-frequency capture. Disabled by default pending live validation |
| [Decode public broadcasts](docs/broadcast.md) | FM RDS, ADS-B, AIS and APRS results with timing and receiver health |
| [Compare surveys](docs/history.md) and [find recurring signals](docs/history.md#activity-over-time) | Comparable listening time, heatmaps, observed intervals and personal labels |
| [Investigate a repeating burst](docs/investigations.md#follow-a-repeating-signal) | A prediction from earlier sessions, fresh timing tests, a receiver tuning check and optional decoding |
| [Watch a frequency](docs/observation-service.md#background-watches) for [new activity](docs/change-watch.md) | A match in chat or an explicitly requested background desktop alert |
| [Study a remote you own](docs/guided-reverse-engineering.md) | Pulse timing, repeated patterns and a guided blind test |

The bundled [chart skill](.agents/skills/surf-charts/SKILL.md) helps a chat
client choose a plot. [Optional skills](docs/skills.md) can build specialized
views from the same reports and [live metadata](docs/broadcast.md#live-metadata).

### Optional sensor decoding with rtl_433

With CMake, a C compiler and curl installed, build the pinned, radio-disabled
decoder and run the synthetic controls.

```sh
uv run --frozen python tools/m2/prepare_decoder.py
```

> Run a simulated discovery from 433.05 to 434.79 MHz. Show the decoded
> sensor readings, the damaged checksum control and the skipped triggers.

Expect **21.5 °C** and **42% humidity** from the valid fixture and no message
from the damaged one. [Live discovery](docs/m2-survey-decode.md) requires a
fresh listen. A frequency match alone cannot identify a device.

> Check my HackRF. Pick the most regular burst in the 433 MHz sensor band
> from memory. Investigate it for up to three minutes, try decoding it and
> show which predictions held up.

Give a frequency such as **433.959 MHz** to follow a particular signal.
[Environmental memory](docs/history.md#environmental-memory) also works
without a radio connected. It uses retained measurements on this machine.

## What stays on your machine

Rust handles raw samples. The chat client receives structured measurements
and decoder results. No MCP tool exports raw IQ. The [optional decoder](docs/decisions/0001-local-decoder-iq-evaluation.md)
processes up to three half-second windows per capture through a private local pipe.
The [optional modulation classifier](docs/amc.md) uses a separate local
worker for up to four filtered channels after fixed reception ends. Live
samples stay in memory. The benchmark runs on synthetic signals without an SDR.

SURF stores observations in `.surf/observations.sqlite3` for up to seven days
within [size and row limits](docs/observation-service.md#memory-and-disk-bounds).
Investigation, decoder and broadcast histories each retain 256 summaries.
Saved labels, HTML reports and exported streams can outlast those histories.
Review timestamps, broadcast identifiers, coordinates and remote patterns
before sharing.

## Development

See [AGENTS.md](AGENTS.md), the [product specification](docs/product-spec.md)
and [receiver notes](docs/receiver.md). The default tests run without a radio.
Native ABI tests use `cc`. The [decoder checks](docs/m2-survey-decode.md#verification-and-limits)
cover the optional worker.

```sh
uv run --frozen pytest
uv run --frozen ruff check packages tools/m2/prepare_decoder.py
uv run --frozen mypy
cargo test --locked --workspace --all-features --lib --bins --tests --examples
cargo clippy --locked --workspace --all-features --all-targets -- -D warnings
cargo bench --locked -p surf-rf --bench detector
```

To compare the three pretrained modulation classifiers on CPU, run
`uv run --frozen --group amc surf-amc benchmark --all --profile quick --download`.
The [AMC guide](docs/amc.md) covers score interpretation, switching models,
known-source checks and longer benchmarks. The optional dependencies and
weights are unnecessary for normal reception.
