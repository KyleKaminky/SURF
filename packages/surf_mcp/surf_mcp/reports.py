"""Shared local, self-contained report layout and atomic snapshot export."""

from datetime import UTC, datetime
from hashlib import sha256
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any


def save_report(directory: Path, name: str, content: str) -> str:
    directory.mkdir(exist_ok=True)
    digest = sha256(content.encode("utf-8")).hexdigest()[:16]
    output = directory / f"{name}-{digest}.html"
    write_page(output, content)
    return str(output)


def write_page(output: Path, content: str) -> None:
    """Publish a complete local page in one rename, including during a live refresh."""
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(content)
            handle.close()
            temp.replace(output)
        finally:
            temp.unlink(missing_ok=True)


def page(
    title: str,
    kind: str,
    session: dict[str, Any],
    metrics: dict[str, str],
    body: str,
    *,
    warning: str = "",
) -> str:
    source = {
        "hackrf": "Live HackRF",
        "recorded_hackrf": "Recorded HackRF",
        "simulated": "Simulated",
    }[session["source"]]
    status = escape(session["status"].title())
    stamp = (
        datetime.fromtimestamp(session["started_at"], UTC).strftime("%d %b %Y · %H:%M:%S UTC")
        if "started_at" in session
        else ""
    )
    stats = "".join(
        f"<div><dt>{escape(label)}</dt><dd>{escape(value)}</dd></div>"
        for label, value in metrics.items()
    )
    caution = f'<p class="warning">{escape(warning)}</p>' if warning else ""
    css = Path(__file__).with_name("report.css").read_text(encoding="utf-8")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SURF · {escape(title)}</title><style>{css}</style></head>
<body><main>
<header><b class="brand"><i aria-hidden="true"></i>SURF</b> {escape(kind)}
<span>{escape(stamp)}</span></header>
<div class="overview"><h1>{escape(title)}</h1>
<div class="source">{source} <span>·</span> {status}</div></div>
<dl class="metrics">{stats}</dl>{caution}
{body}
<footer>Run {escape(session["run_id"])}</footer>
</main></body></html>"""
