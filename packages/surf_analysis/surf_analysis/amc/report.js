"use strict";

const byId = id => document.getElementById(id);
const benchmark = JSON.parse(byId("benchmark").textContent);
const models = benchmark.models;
const palette = ["#68efce", "#ffbd73", "#88b9ff", "#e996c4", "#c8aaff", "#dcea88"];
const color = model => palette[models.indexOf(model) % palette.length];
const pct = value => (100 * value).toFixed(1) + "%";
const compactPct = value => value && value < .005 ? "<1%" : Math.round(100 * value) + "%";
const fixed = value => value.toFixed(2);
const display = (value, format = String) => value == null ? "–" : format(value);
const unique = values => [...new Set(values)];
let scope = "operational";
const scores = model => model.comparisons[scope];
const batch = model => model.batches.find(b => b.batch_size === Number(byId("batch").value));

function add(parent, tag, text) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  parent.append(node);
  return node;
}

function mark(node, model) {
  node.classList.add("model");
  node.style.setProperty("--color", color(model));
}

function table(id, headings, sort) {
  const root = byId(id);
  root.replaceChildren();
  const box = add(root, "table");
  const row = box.createTHead().insertRow();
  headings.forEach((title, i) => {
    const cell = add(row, "th");
    cell.scope = "col";
    if (sort) add(cell, "button", title).onclick = () => sort(i);
    else cell.textContent = title;
  });
  return box.createTBody();
}

// Column specs contain a label, a value accessor and an optional formatter.
const sorts = {};
function comparison(id, columns) {
  const fields = [["Model", m => m.model], ...columns];
  const state = sorts[id] ??= {key: 0, direction: 1};
  const body = table(id, fields.map(f => f[0]), key => {
    state.direction = key === state.key ? -state.direction : key ? -1 : 1;
    state.key = key;
    comparison(id, columns);
    byId(id).querySelector("th[aria-sort] button").focus();
  });
  const head = body.previousSibling.rows[0];
  head.cells[state.key].setAttribute("aria-sort", state.direction > 0 ? "ascending" : "descending");
  const value = fields[state.key][1];
  const ordered = [...models].sort((a, b) => {
    const x = value(a), y = value(b);
    if (x == null || y == null) return Number(x == null) - Number(y == null);
    return state.direction * (typeof x === "string" ? x.localeCompare(y) : x - y);
  });
  for (const model of ordered) {
    const row = body.insertRow();
    mark(add(row, "th", model.model), model);
    for (const [, get, format] of columns) add(row, "td", display(get(model), format));
  }
}

function svgNode(root, tag, attrs, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  if (text != null) node.textContent = text;
  root.append(node);
  return node;
}

// Each point is [x, y, optional detail]. Missing results never become zeros.
function plot(id, label, series, caption, scatter = false) {
  const fig = byId(id);
  fig.replaceChildren(fig.firstChild);
  const lines = models.map(model => series(model).filter(([x, y]) =>
    Number.isFinite(x) && Number.isFinite(y)));
  const xs = lines.flat().map(p => p[0]);
  if (!xs.length) {
    add(fig, "p", "No measurements available.");
    return;
  }
  const svg = svgNode(fig, "svg", {viewBox: "0 0 400 200", "aria-label": fig.firstChild.textContent});
  const readout = add(fig, "output", caption);
  const lo = Math.min(0, ...xs);
  const hi = id === "curve" ? 1 : Math.max(0, ...xs) || 1;
  const X = x => 48 + 326 * (x - lo) / (hi - lo);
  const Y = y => 156 - 144 * y;
  const xLabel = x => id === "curve" ? Math.round(x * 100) + "%" : Number(x.toPrecision(3));
  const tick = (x, y, value, anchor) =>
    svgNode(svg, "text", {x, y, "text-anchor": anchor}, value);
  for (let i = 0; i <= 4; ++i) {
    const y = Y(i / 4);
    svgNode(svg, "line", {x1: 48, x2: 374, y1: y, y2: y});
    tick(40, y + 4, i * 25 + "%", "end");
    const x = lo + (hi - lo) * i / 4;
    tick(X(x), 175, xLabel(x), "middle");
  }
  tick(211, 198, label, "middle");
  lines.forEach((points, i) => {
    const model = models[i], ink = color(model);
    if (!scatter && points.length) {
      const path = points.map(([x,y], j) => j && id === "latency"
        ? "H" + X(x) + "V" + Y(y) : (j ? "L" : "M") + X(x) + " " + Y(y)).join("");
      svgNode(svg, "path", {d: path, stroke: ink, "stroke-width": 2, fill: "none"});
    }
    points.forEach(([x, y, detail]) => {
      const note = [model.model, id === "curve" ? pct(x) : xLabel(x), pct(y), detail]
        .filter(v => v != null).join(" · ");
      const dot = svgNode(svg, "circle", {
        cx: X(x), cy: Y(y), r: scatter ? 5 : id === "latency" ? 2 : 3.5,
        fill: ink, tabindex: 0, "aria-label": note
      });
      dot.onfocus = dot.onpointerenter = () => readout.textContent = note;
      dot.onblur = dot.onpointerleave = () => readout.textContent = caption;
    });
  });
}

function policy(metrics) {
  const {single_gate, reliability, rejection_by_source} = metrics ?? {};
  byId("policy").hidden = !single_gate;
  if (!single_gate) return;
  const gates = table("gates", ["Rule", "Coverage", "Accepted acc."]);
  for (const [rule, result] of Object.entries(single_gate)) {
    const row = gates.insertRow();
    add(row, "th", rule);
    add(row, "td", display(result.coverage, pct));
    add(row, "td", display(result.accuracy, pct));
  }
  const bins = table("reliability", ["Score bin", "Cases", "Mean score", "Accuracy"]);
  for (const bin of reliability) {
    const row = bins.insertRow();
    add(row, "th", compactPct(bin.lower) + "–" + compactPct(bin.lower + .1));
    add(row, "td", bin.count);
    add(row, "td", pct(bin.confidence));
    add(row, "td", pct(bin.accuracy));
  }
  if (!Object.keys(rejection_by_source).length) {
    byId("rejection").textContent = "No unsupported signals in this test set.";
    return;
  }
  const rejection = table("rejection", ["Unsupported", "Rejected"]);
  for (const [label, rate] of Object.entries(rejection_by_source)) {
    const row = rejection.insertRow();
    add(row, "th", label);
    add(row, "td", pct(rate));
  }
}

function matrix() {
  const hint = byId("cell");
  const metrics = scores(models[byId("model").selectedIndex]);
  policy(metrics);
  if (!metrics?.count) {
    hint.textContent = "No cases in this test set.";
    byId("matrix").replaceChildren();
    return;
  }
  const normalized = byId("scale").value === "share";
  const {confusion, per_class} = metrics;
  const labels = unique([...Object.keys(per_class), ...Object.keys(confusion)]);
  const columns = unique([...labels, ...Object.values(confusion).flatMap(Object.keys)]);
  const body = table("matrix", ["Truth", "Cases", "Precision", "Recall", ...columns]);
  const dense = columns.length > 12;
  body.parentNode.classList.toggle("dense", dense);
  hint.textContent = "Rows show true classes. Select a nonzero cell for exact prediction counts.";
  for (const label of labels) {
    const row = body.insertRow(), c = per_class[label];
    add(row, "th", label);
    const counts = columns.map(p => confusion[label]?.[p] ?? 0);
    const total = counts.reduce((a, b) => a + b, 0);
    add(row, "td", total);
    add(row, "td", display(c?.precision, pct));
    add(row, "td", display(c?.recall, pct));
    counts.forEach((n, i) => {
      const share = total ? n / total : null;
      const cell = add(row, "td", normalized ? display(share, dense ? compactPct : pct) : n);
      if (!n) {
        cell.className = "zero";
        return;
      }
      const correct = label === columns[i];
      const rgb = correct ? "21, 160, 131" : "192, 107, 52";
      cell.style.backgroundColor = "rgba(" + rgb + "," + (0.12 + 0.55 * share) + ")";
      const note = label + " → " + columns[i] + " · " + n + " / " + total + " · " + pct(share);
      cell.setAttribute("aria-label", note);
      cell.tabIndex = 0;
      cell.onclick = cell.onfocus = cell.onpointerenter = () => hint.textContent = note;
    });
  }
}

function compute() {
  comparison("timing", [
    ["Median ms", m => batch(m)?.median_ms, fixed],
    ["P95 ms", m => batch(m)?.p95_ms, fixed],
    ["Model ms", m => batch(m)?.model_ms, fixed],
    ["Prep ms", m => batch(m)?.preprocessing_ms, fixed],
    ["Windows/s", m => batch(m)?.throughput, Math.round],
    ["CPU %", m => batch(m)?.cpu_percent, fixed],
    ["Load ms", m => m.load_ms, fixed],
    ["Cold ms", m => m.cold_ms, fixed],
    ["Peak MiB", m => m.peak_rss_mb, fixed],
    ["Added MiB", m => m.incremental_rss_mb, fixed],
  ]);
  plot("latency", "Batch latency (ms)", model => {
    const values = [...(batch(model)?.latency_ms ?? [])].sort((a, b) => a - b);
    return values.map((x, i) => [x, (i + 1) / values.length]);
  }, "Cumulative share of warm batches");
  plot("speed", "Median batch latency (ms)", m => [[batch(m)?.median_ms, scores(m)?.accuracy]],
    "Warm end-to-end timing", true);
  plot("memory", "Peak process memory (MiB)", m => [[m.peak_rss_mb, scores(m)?.accuracy]],
    "Resident memory across batch sizes", true);
}

function evaluate() {
  for (const b of document.querySelectorAll("#scope button")) {
    b.setAttribute("aria-pressed", b.value === scope);
  }
  byId("description").textContent = {
    operational: "The same signals go to every model. Scores require exact labels. Some mismatches describe overlapping waveforms. Accuracy includes correct rejections, which can favor smaller vocabularies.",
    common: "Each model sees only classes supported by every model in this comparison.",
    native: "Each model sees its own supported classes. The tasks differ in difficulty."
  }[scope];
  comparison("scores", [
    ["Cases", m => scores(m)?.count],
    ["Accuracy", m => scores(m)?.accuracy, pct],
    ...(scope === "operational" ?
        [["All unknown", m => scores(m)?.always_unknown_accuracy, pct]] : []),
    ["Exact", m => scores(m)?.correct_classifications],
    ["Mismatch", m => scores(m)?.wrong_classifications],
    ["Coverage", m => scores(m)?.coverage, pct],
    ["Accepted acc.", m => scores(m)?.selective_accuracy, pct],
    ["Family acc.", m => scores(m)?.accepted_family_accuracy, pct],
    ["Raw top 1", m => scores(m)?.raw_accuracy, pct],
    ["Top 3", m => scores(m)?.top3, pct],
    ["Balanced", m => scores(m)?.balanced_accuracy, pct],
    ["Macro F1", m => scores(m)?.macro_f1, pct],
    ["Unknown recall", m => scores(m)?.unknown_recall, pct],
    ["ECE", m => scores(m)?.ece, pct],
  ]);
  const affected = models.filter(m => scores(m)?.overlap_cases);
  byId("overlap").hidden = !affected.length;
  if (affected.length) {
    const rows = table("alternatives", ["Model", "Input → alternative", "Cases", "Extra matches",
      "Accepted acc.", "Accuracy", "All unknown"]);
    for (const m of affected) {
      const s = scores(m);
      const row = rows.insertRow();
      mark(add(row, "th", m.model), m);
      add(row, "td", Object.entries(s.overlap_pairs).map(p => p.join(" → ")).join(", "));
      add(row, "td", s.overlap_cases);
      add(row, "td", s.overlap_hits);
      add(row, "td", display(s.overlap_selective_accuracy, pct));
      add(row, "td", pct(s.overlap_accuracy));
      add(row, "td", pct(s.overlap_always_unknown_accuracy));
    }
  }
  plot("snr", "SNR (dB)", m => (scores(m)?.snr ?? []).map(r => [r.db, r.accuracy]),
    "Final decisions on signals with a defined SNR");
  plot("curve", "Coverage", m => (scores(m)?.curve ?? []).map(r =>
    [r.coverage, r.accuracy, "threshold " + fixed(r.threshold)]),
    "Varying only the score threshold");
  compute();
  matrix();
}

function reference() {
  const labels = unique(models.flatMap(m => m.supported_classes))
    .sort((a, b) => a.localeCompare(b, "en", {numeric: true}));
  const body = table("support", ["Class", ...models.map(m => m.model)]);
  for (const label of labels) {
    const row = body.insertRow();
    add(row, "th", label);
    for (const model of models) {
      const yes = model.supported_classes.includes(label);
      const cell = add(row, "td", yes ? "✓" : "–");
      cell.setAttribute("aria-label", yes ? "Supported" : "Unsupported");
      if (!yes) cell.className = "absent";
    }
  }
  const info = table("environment", ["Model", ...models.map(m => m.model)]);
  for (const [label, get] of [
    ["Version", m => m.model_version],
    ["Score threshold", m => m.confidence_threshold],
    ["Window size", m => m.window_size ? m.window_size + " samples" : null],
    ["Window limit", m => m.settings?.max_windows],
    ["Inference batch", m => m.settings?.batch_size],
    ["Checkpoint", m => fixed(m.checkpoint_bytes / 2**20) + " MiB"],
    ["Parameters", m => m.parameters?.toLocaleString("en-US")],
    ["Backend", m => m.environment.backend],
    ["Processor", m => m.environment.cpu],
    ["System RAM", m => m.environment.ram_bytes ? fixed(m.environment.ram_bytes / 2**30) + " GiB" : null],
    ["OS", m => m.environment.os],
    ["Dependencies", m => Object.entries(m.environment.dependencies).map(pair => pair.join(" ")).join(" · ")],
  ]) {
    const row = info.insertRow();
    add(row, "th", label);
    for (const model of models) add(row, "td", display(get(model)));
  }
}

byId("run").textContent = [benchmark.profile, "seed " + benchmark.seed, "v" + benchmark.version].join(" · ");
for (const [name, error] of Object.entries(benchmark.errors ?? {})) {
  add(byId("errors"), "p", name + " · " + error);
}
for (const model of models) byId("model").add(new Option(model.model));
const sizes = unique(models.flatMap(m => m.batches.map(b => b.batch_size)));
for (const size of sizes.sort((a, b) => a - b)) byId("batch").add(new Option(size));
if (models.length) {
  for (const b of document.querySelectorAll("#scope button")) {
    b.onclick = () => { scope = b.value; evaluate(); };
  }
  byId("scale").onchange = byId("model").onchange = matrix;
  byId("batch").onchange = compute;
  reference();
  evaluate();
} else {
  byId("description").textContent = "No completed model evaluations.";
  for (const el of document.querySelectorAll("section, details, .plots, #scope")) el.hidden = true;
}
