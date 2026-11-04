"""Generate a local known-truth inspection gallery from bounded Rust aggregates."""

from __future__ import annotations

import argparse
import html
import json
import subprocess
from pathlib import Path
from typing import Any

from surf_analysis.inspection import SYNTHETIC_KINDS, validate_inspection
from surf_analysis.observations import MAX_LINE_BYTES

from .collector import REPO_ROOT
from .inspection_report import render_report

KINDS = SYNTHETIC_KINDS


def generate_gallery(binary: Path, output_dir: Path) -> list[dict[str, Any]]:
    if not binary.is_file():
        raise ValueError("build the surf-rf release binary first")
    if output_dir.exists():
        raise ValueError("gallery output directory already exists")
    output_dir.mkdir(parents=True)
    rows = []
    for kind in KINDS:
        completed = subprocess.run(
            [
                str(binary),
                "--source",
                "simulated",
                "--output",
                "inspection",
                "--inspect-frequency-hz",
                "303980000",
                "--center-freq-hz",
                "304480000",
                "--sample-rate-hz",
                "8000000",
                "--duration-seconds",
                "0.35",
                "--simulated-inspection-kind",
                kind,
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        lines = completed.stdout.splitlines()
        if len(lines) != 1 or len(lines[0].encode()) > MAX_LINE_BYTES:
            raise ValueError(f"invalid {kind} fixture output")
        report = validate_inspection(json.loads(lines[0]))
        if report["source"] != "simulated":
            raise ValueError("fixture did not identify itself as simulated")
        (output_dir / f"{kind}.html").write_text(
            render_report({"inspection": report, "session": {"status": "completed"}}),
            encoding="utf-8",
        )
        rows.append(
            {
                "truth": kind,
                "guess": report["modulation_guess"],
                "reason": report["decision_reason"],
                "rms_dbfs": report["channel_rms_dbfs"],
            }
        )
    table = "".join(
        f'<tr><td><a href="{row["truth"]}.html">{row["truth"].upper()}</a></td>'
        f"<td>{html.escape(row['guess'])}</td>"
        f"<td>{html.escape(row['reason'])}</td>"
        f"<td>{row['rms_dbfs']:.1f}</td></tr>"
        for row in rows
    )
    (output_dir / "index.html").write_text(
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>SURF synthetic inspection gallery</title><style>"
        "body{font:15px system-ui,sans-serif;color:#202526;margin:0}"
        "main{max-width:900px;margin:auto;padding:24px}"
        "h1{font-size:24px}p{line-height:1.5}.table-wrap{overflow-x:auto}"
        "table{border-collapse:collapse;width:100%;min-width:620px}"
        "th,td{text-align:left;padding:10px;border-bottom:1px solid #ccd1cf}"
        "th{font-size:12px}a{color:#006f69}"
        "@media(max-width:600px){main{padding:16px}table{font-size:12px}th,td{padding:6px}}"
        "</style><main><h1>Synthetic modulation fixtures</h1>"
        "<p>Known-truth, simulated IQ processed by Rust. These are not live RF "
        "measurements or calibrated classifier results. UNKNOWN is an intentional abstention.</p>"
        "<div class=\"table-wrap\"><table><thead><tr><th>Fixture</th>"
        "<th>SURF guess</th><th>Reason</th>"
        f"<th>Channel RMS (dBFS)</th></tr></thead><tbody>{table}</tbody></table></div>"
        "</main></html>",
        encoding="utf-8",
    )
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="Render synthetic inspection fixtures")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--rf-binary", type=Path, default=REPO_ROOT / "target/release/surf-rf")
    args = parser.parse_args()
    try:
        rows = generate_gallery(args.rf_binary, args.output_dir)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"gallery failed: {exc}\n")
    print(json.dumps({"output_dir": str(args.output_dir.resolve()), "fixtures": rows}))


if __name__ == "__main__":
    main()
