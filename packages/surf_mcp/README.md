# SURF MCP server

Use the [workspace setup](../../README.md#get-started) so the stdio server
can locate its matching Rust receiver, optional decoder and local history.
Run `uv run --frozen surf-mcp` from the checkout. See the
[client configuration](../../docs/observation-service.md#connect-a-chat-client)
and [demo prompts](../../docs/demo.md).

For [automatic investigations](../../docs/investigations.md) call
`check_receiver`, `start_investigation` and `get_investigation`. Use
`until_preview=true` to catch a live waterfall and `decode=true` on
start only when the user requests decoding.

For a first survey use `check_receiver`, `start_native_sweep`,
`wait_for_capture` and `export_native_sweep_report`. For a waterfall use
`start_wide_inspection(live=true, ...)`, link `live_report_path` during
capture, wait for completion and call `export_inspection_report`. For a
narrow band with decoding, use `start_discovery`, `get_decode_probe` and
`export_discovery_report`. [Broadcast decoders](../../docs/broadcast.md#live-metadata)
can return a local stream of timed updates. [Skills](../../docs/skills.md)
consume these snapshots outside the server. Check [history](../../docs/history.md)
to reuse existing runs. The report path refers to the server host.
The legacy frame-event tools use a separate database.

The server accepts structured metadata and approved aggregate diagnostics.
Raw IQ never enters Python or MCP.
