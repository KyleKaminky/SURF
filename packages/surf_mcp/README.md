# SURF MCP Server

This package will expose SURF structured data to LLM clients.

Initial tools:

- `list_recent_events(limit)`
- `get_band_summary(band)`
- `get_device_clusters()`
- `start_survey(start_freq_hz, end_freq_hz, duration_minutes)`
- `get_survey_status(survey_id)`
- `get_survey_results(survey_id)`
- `stop_survey(survey_id)`
- `list_surveys(limit)`

The MCP server must only expose structured RF events and summaries. It must not expose raw IQ samples, files, buffers, or spectrogram matrices.

## Survey Flow

`start_survey` starts a background job and returns quickly with a `survey_id`. The LLM should poll
`get_survey_status` while the job runs, then call `get_survey_results`.

Results include:

- survey metadata and status
- event count
- active signal observations
- simple device-like clusters

For MVP scanning, the Python survey manager steps across center frequencies and launches the Rust
`surf-rf` event generator for short dwells. Rust still owns raw IQ and emits only structured events.
