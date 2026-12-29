"""Self-contained, offline comparison of AMC benchmark summaries."""

import json
from pathlib import Path
from typing import Any


def render_report(data: dict[str, Any]) -> str:
    """Embed the exported metrics as inert JSON, including untrusted class names."""
    source = Path(__file__)
    css = source.with_suffix(".css").read_text(encoding="utf-8")
    script = source.with_suffix(".js").read_text(encoding="utf-8")
    payload = json.dumps(data, allow_nan=False, separators=(",", ":")).replace("<", r"\u003c")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy"
      content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>SURF · Modulation benchmark</title><style>{css}</style></head>
<body><main>
<header><b><i aria-hidden="true"></i>SURF</b> Synthetic evaluation <span id="run"></span></header>
<div class="bar">
  <h1>Modulation benchmark</h1>
  <div id="scope" role="group" aria-label="Test set">
    <button value="operational" aria-pressed="true">Operational</button>
    <button value="common" aria-pressed="false">Common</button>
    <button value="native" aria-pressed="false">Native</button>
  </div>
</div>
<noscript>Enable JavaScript to explore these local benchmark results.</noscript>
<div id="errors"></div>
<p id="description" aria-live="polite"></p>
<div class="scroll" id="scores"></div>
<details><summary>How scores are counted</summary>
  <p>Accuracy, balanced accuracy, macro F1 and the confusion matrix use final decisions.
  All unknown shows the accuracy a model would get by abstaining on every case.
  Coverage counts classified cases. Accepted accuracy requires an exact label match among
  those cases. Family accuracy only checks the broader group, such as PSK or QAM.
  Unknown recall measures rejection of cases outside the exact vocabulary.</p>
  <p>Raw top 1, top 3 and expected calibration error (ECE) use scores on known classes
  before applying rejection rules.
  Model scores can be miscalibrated. A dash indicates an unavailable measurement.</p>
</details>
<details id="overlap">
  <summary>How overlapping signal definitions affect the result</summary>
  <p>Some waveforms have more than one valid description. This sensitivity check allows
  the listed alternative when a model lacks the exact label. Those inputs now count as
  supported, so abstaining loses rejection credit. Predictions and thresholds stay fixed.</p>
  <div class="scroll" id="alternatives"></div>
</details>
<div class="plots">
  <figure id="snr"><h2>Accuracy by SNR</h2></figure>
  <figure id="curve"><h2>Accepted accuracy by coverage</h2></figure>
</div>
<section>
  <div class="bar"><h2>Class performance</h2>
    <div><label>Model <select id="model"></select></label>
    <label>Confusion matrix <select id="scale">
      <option value="count">Counts</option><option value="share">Row %</option>
    </select></label></div>
  </div>
  <output id="cell" aria-live="polite"></output>
  <div class="scroll" id="matrix"></div>
  <details id="policy">
    <summary>Rejection rules and score calibration</summary>
    <p>Each rule is tested alone. Calibration compares mean raw scores with observed accuracy
    on known classes. Rejection rates use the final decisions on unfamiliar signals.</p>
    <div class="plots three">
      <div class="scroll" id="gates"></div>
      <div class="scroll" id="reliability"></div>
      <div class="scroll" id="rejection"></div>
    </div>
  </details>
</section>
<section>
  <div class="bar"><h2>CPU performance</h2>
    <label>Windows per batch <select id="batch"></select></label>
  </div>
  <div class="scroll" id="timing"></div>
  <p>Warm timings cover one full batch. Throughput counts windows per second.</p>
  <div class="plots three">
    <figure id="latency"><h2>Latency distribution</h2></figure>
    <figure id="speed"><h2>Accuracy vs latency</h2></figure>
    <figure id="memory"><h2>Accuracy vs memory</h2></figure>
  </div>
</section>
<section><h2>Supported classes</h2><div class="scroll" id="support"></div></section>
<section><h2>Run details</h2><div class="scroll" id="environment"></div></section>
</main>
<script id="benchmark" type="application/json">{payload}</script>
<script>{script}</script></body></html>"""
