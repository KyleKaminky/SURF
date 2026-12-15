// Only the per-run, sandboxed local frame supplies data. Keep the plot in
// this page so refreshes never interrupt scrolling or reset its canvas.
(() => {
  const config = chartConfig;
  const output = document.querySelector("output");
  const status = document.querySelector(".source");
  const source = config.simulated ? "Simulated" : "HackRF";
  const metrics = document.querySelectorAll(".metrics dd");
  const health = document.getElementById("health");
  const started = performance.now();
  let frame, last = -1, updated = started, serial = 0;
  function warn(message) {
    status.textContent = source + " · Stale";
    output.style.color = "var(--gold)";
    output.textContent = message;
  }
  window.addEventListener("message", event => {
    const data = event.data;
    if (!frame || event.source !== frame.contentWindow || data?.run !== config.run) return;
    if (data.finished) {
      clearInterval(timer);
      location.reload();
      return;
    }
    if (data.waiting || data.index <= last) return;
    last = data.index;
    const rows = data.peaks.map(row => row
      ? Array.from(row, symbol => -120 + config.alphabet.indexOf(symbol) * 2) : null);
    const latest = rows.at(-1);
    const power = Math.max(...latest);
    const peakHz = data.firstHz + latest.indexOf(power) * config.stepHz;
    const end = (data.index + 1) * config.seconds;
    const duration = config.limit * config.seconds;
    const pad = Array(config.limit - rows.length).fill(null);
    drawWaterfall({
      ...config, live: true, firstHz: data.firstHz, duration, startTime: end - duration,
      rows: pad.concat(rows), frames: pad.concat(data.frames), columns: latest.length
    });
    metrics[0].textContent = end.toFixed(2) + " s";
    metrics[2].textContent = power + " dBFS";
    metrics[3].textContent = (peakHz / 1e6).toFixed(5) + " MHz";
    const hardware = config.simulated ? "Simulated data" :
      data.drops.toLocaleString() + " host drops · " + data.invalid + " invalid transfers";
    health.textContent = [hardware, data.gaps + " sample gaps", data.clipped + " clipped samples",
                          data.missing + " missing preview rows"].join(" · ");
    health.className = data.drops || data.gaps || data.invalid || data.missing ? "warning" : "";
    if (Date.now()/1000 - data.published > 3) return warn("No fresh preview. Check status in SURF.");
    updated = performance.now();
    status.textContent = source + (config.simulated ? " · Running" : " · Receiving");
    output.style.color = "";
    output.textContent = "Latest " + Math.min(end, duration).toFixed(2) +
      " s · " + data.frames.at(-1) + " FFTs in last row";
  });
  function poll() {
    if (performance.now() - updated > 3000) warn("No fresh preview. Check status in SURF.");
    if (performance.now() - started > (config.requested + 15) * 1000) {
      clearInterval(timer);
      warn("Preview ended. Check final status in SURF.");
      frame?.remove();
      return;
    }
    frame?.remove();
    frame = document.createElement("iframe");
    frame.hidden = true;
    frame.sandbox = "allow-scripts";
    frame.src = ".preview-" + config.run + ".html?v=" + Date.now() + "-" + (++serial);
    document.body.append(frame);
  }
  const timer = setInterval(poll, 125);
  poll();
})();
