# Using SURF with optional skills

SURF runs by itself. The bundled [chart guide](../.agents/skills/surf-charts/SKILL.md)
covers surveys, waterfalls, inspections, decoder reports and history.
A skill can combine those tools for a particular task or supply its own
renderer. Skills run on the client side. The MCP server never scans
skill directories or executes scripts chosen by a tool argument.

## Enable a workflow

Place the separate `surf-skills` collection beside the SURF checkout.
From the checkout, link the desired directory and open a fresh chat.
Choose the folder name from the table.

```sh
name=aircraft-tracking
test -f "../surf-skills/$name/SKILL.md" &&
  ln -s "../../../surf-skills/$name" ".agents/skills/$name"
```

Git ignores these local links. Removing a link leaves the skill, saved
reports and receiver untouched. If the client cannot use project links,
point it directly at the skill's `SKILL.md`. The skills require access to
the server host for local data and scripts.

| Folder | Try asking |
| --- | --- |
| `spectrum-analysis` | Which frequencies recurred in my last two compatible surveys? Include healthy exposure. |
| `signal-hunting` | Find a measured frequency worth revisiting from my recent saved 433 MHz observations. |
| `reverse-engineering` | Reopen my last confirmed remote trial and compare the prediction with my labels. |
| `aircraft-tracking` | Make an interactive ADS-B replay with the simulated source. Show which contacts had positions. |
| `maritime-tracking` | Show the two-channel AIS simulation and report positions by MMSI. |
| `weather-stations` | Decode the simulated sensor with rtl_433 and graph the candidate readings. |
| `weather-passes` | Use cached orbital elements to estimate visibility at my chosen location. Leave the receiver idle. |

## Build a consumer

Use existing reports first. For periodic decoder fields, check for
`surf.broadcast.stream.v1` in `get_runtime_info().supported_metadata_schemas`
and build the [broadcast receiver](broadcast.md#try-it) from the same checkout.
Use [live metadata](broadcast.md#live-metadata) and pass the returned
`stream_path` as a single argument to a trusted local renderer. A consumer
can open late and replay the same file without a second capture.

For example, after a simulated FM RDS stream finishes, the following
reader prints every observed change to the programme service text.

```python
import json
import sys

previous = None
changes = []
row = {}
with open(sys.argv[1], encoding="utf-8") as stream:
    for line in stream:
        row = json.loads(line)
        if row["schema"] != "surf.broadcast.stream.v1" or row["application"] != "fm-rds":
            raise ValueError("Expected a SURF FM RDS stream")
        label = row.get("result", {}).get("program_service")
        if label != previous:
            changes.append((row["sample_seconds"], label))
            previous = label
    if row.get("status") != "completed" or row.get("live_updates_skipped"):
        raise ValueError("Incomplete stream. Check get_broadcast for health and status.")
for seconds, label in changes:
    print(row["source"], seconds, repr(label))
```

Render received text as data. Preserve source, sample times, omission
counts, gaps and failure states. Keep application logic, reference data
and additional dependencies in the skill. Closing a view leaves its
capture running. Only the owning server can cancel that job.

## Existing results

No database migration is needed. Use `list_broadcasts` and `get_broadcast`
to find older runs. Existing self-contained HTML files still open directly.
A single final summary can supply the latest fields only. The tracking
skill can reopen pre-stream maps and render a last-fix view when necessary.
The [remote diagnostic](guided-reverse-engineering.md) now uses the shared
`start_decode_probe` tool. The reverse-engineering skill reads saved
trials, predictions and labels from the same local store. The pass planner
can use the old directory containing `weather.tle` via `--cache-dir`.
