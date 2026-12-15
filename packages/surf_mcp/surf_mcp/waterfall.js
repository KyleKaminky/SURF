// Self-contained report. Each cell is a measured maximum, with no interpolation.
function drawWaterfall(data, root = document) {
  const {rows, columns, firstHz, stepHz, duration, seconds, frames} = data;
  const startTime = data.startTime || 0;
  const canvas = root.querySelector("canvas");
  const ctx = canvas.getContext("2d");
  const readout = root.querySelector("output");
  const button = root.querySelector("#play, .play");
  const x0 = 72, width = 932, top = 118, height = 280, base = top + height;
  const dx = width / columns, dy = height * seconds / duration;
  const x = i => x0 + (i + 0.5) * dx;
  const y = j => Math.min(base, top + j * dy);
  const hz = i => (firstHz + i * stepHz) / 1e6;
  const powers = rows.flat().filter(Number.isFinite);
  const high = Math.max(...powers) + 2;
  const low = Math.min(Math.min(...powers) - 2, high - 24);
  const scale = value => (value - low) / (high - low);
  const palette = ["#0a1022", "#192966", "#1857a2", "#118bb7", "#1bc8b6",
                   "#a2ef94", "#ffcc60", "#ff803e", "#fff1da"];
  function color(value) {
    const pos = scale(value) * (palette.length - 1);
    const k = Math.min(palette.length - 2, Math.floor(pos));
    const channel = (index, byte) => parseInt(palette[index].slice(byte, byte + 2), 16);
    return "rgb(" + [1,3,5].map(b => Math.round(
      (1 - pos + k) * channel(k, b) + (pos - k) * channel(k + 1, b)
    )).join() + ")";
  }
  const colors = new Map([...new Set(powers)].map(v => [v, color(v)]));
  const label = (text, a, b, align = "right", fill = "#b7c6db") => {
    ctx.fillStyle = fill;
    ctx.textAlign = align;
    ctx.fillText(text, a, b);
  };
  const line = (a, b, c, d, stroke = "#cbdafa35") => {
    ctx.strokeStyle = stroke;
    ctx.beginPath(); ctx.moveTo(a, b); ctx.lineTo(c, d); ctx.stroke();
  };
  // Use a fixed backing resolution for sharp screen recordings and portable PNGs.
  ctx.setTransform(2, 0, 0, 2, 0, 0);
  ctx.font = '12px "SF Mono", Menlo, monospace';
  function draw(count) {
    ctx.fillStyle = "#101a29"; ctx.fillRect(0, 0, 1110, 446);
    ctx.fillStyle = "#090f1a"; ctx.fillRect(x0, 8, width, 92);
    ctx.fillRect(x0, top, width, height);
    for (let tick = 0; tick <= 2; tick++) {
      const v = high - tick * (high-low) / 2;
      line(x0, 8 + 46*tick, x0 + width, 8 + 46*tick);
      label(v.toFixed(0), x0 - 12, 13 + 46*tick);
    }
    label("dBFS", x0 + width + 17, 16, "left");
    const peaks = new Array(columns).fill(-Infinity);
    for (let j = 0; j < count; j++) {
      const a = Math.round(y(j)*2)/2, b = Math.round(y(j + 1)*2)/2;
      if (startTime + j * seconds < -0.0002) continue;
      if (!rows[j]) {
        ctx.fillStyle = "#536073"; ctx.fillRect(x0, a, width, b-a);
        continue;
      }
      rows[j].forEach((value, i) => {
        const left = Math.round(i*dx*2)/2, right = Math.round((i+1)*dx*2)/2;
        ctx.fillStyle = colors.get(value);
        ctx.fillRect(x0 + left, a, right - left, b - a);
        peaks[i] = Math.max(peaks[i], value);
      });
      const expected = Math.min(seconds, duration - j*seconds);
      if (frames[j]*data.frameSeconds + 0.0002 < expected) {
        ctx.fillStyle = "#ffbd73"; ctx.fillRect(x0-5, a, 4, b-a);
      }
    }
    if (Number.isFinite(peaks[0])) {
      ctx.beginPath();
      peaks.forEach((p, i) => ctx.lineTo(x(i), 100 - 92*scale(p)));
      ctx.strokeStyle = "#68efce"; ctx.lineWidth = 1.8; ctx.stroke(); ctx.lineWidth = 1;
      ctx.lineTo(x(columns-1), 100); ctx.lineTo(x(0), 100);
      ctx.fillStyle = "#56dabb1e"; ctx.fill();
      if (data.live) {
        ctx.beginPath();
        rows.at(-1).forEach((p, i) => ctx.lineTo(x(i), 100 - 92*scale(p)));
        ctx.strokeStyle = "#ffbd73"; ctx.lineWidth = 1.4; ctx.stroke(); ctx.lineWidth = 1;
      }
    }
    for (let k = 0; k <= 6; k++) {
      const i = Math.round((columns - 1)*k/6);
      line(x(i), 8, x(i), base);
      label(hz(i).toFixed(4), x(i), base + 22, "center");
    }
    for (let k = 0; k <= 4; k++) {
      const b = top + height*k/4;
      const stamp = startTime + duration*k/4;
      if (stamp < -0.0002) continue;
      line(x0, b, x0 + width, b, "#d4deef20");
      label(Math.max(0,stamp).toFixed(2)+" s", x0-12, b+4);
    }
    label("MHz", x0 + width + 44, base + 22, "left");
    const bar = x0 + width + 20;
    for (let i = 0; i < height; i++) {
      ctx.fillStyle = color(high - (high-low)*i/height);
      ctx.fillRect(bar, top+i, 12, 1);
    }
    for (let i = 0; i <= 4; i++) {
      label((high - (high-low)*i/4).toFixed(0), bar+21, top+height*i/4+4, "left");
    }
    label(data.caption, x0, 443, "left", "#8da2bc");
    label("SURF", x0 + width, 443, "right", "#68efce");
  }
  if (data.live) return draw(rows.length);
  let i = Math.floor(columns/2), j = 0, animation;
  function reset() {
    draw(rows.length);
    readout.textContent = "Point or use arrow keys to inspect a bin";
    button.textContent = "Replay";
    animation = null;
  }
  function inspect() {
    if (animation) return;
    i = Math.max(0, Math.min(columns-1, i));
    j = Math.max(0, Math.min(rows.length-1, j));
    draw(rows.length);
    const mid = (y(j)+y(j+1))/2;
    line(x(i), 8, x(i), base, "#ffffffbf");
    line(x0, mid, x0 + width, mid, "#ffffffbf");
    const power = rows[j] ? rows[j][i] + " dBFS" : "gap";
    readout.textContent = hz(i).toFixed(6) + " MHz · " + (j*seconds).toFixed(3) + "–" +
      Math.min(duration, (j+1)*seconds).toFixed(3) + " s · " + power + " · " + frames[j] + " frames";
  }
  canvas.onpointermove = e => {
    if (animation) return;
    const box = canvas.getBoundingClientRect();
    const a = (e.clientX-box.left)*1110/box.width - x0;
    const b = (e.clientY-box.top)*446/box.height - top;
    if (a < 0 || b < 0 || a >= width || b >= height) return reset();
    i = Math.floor(a/dx); j = Math.floor(b/dy); inspect();
  };
  canvas.onpointerleave = canvas.onblur = () => { if (!animation) reset(); };
  canvas.onkeydown = e => {
    if (animation) return;
    if (e.key === "ArrowRight") i++;
    else if (e.key === "ArrowLeft") i--;
    else if (e.key === "ArrowUp") j--;
    else if (e.key === "ArrowDown") j++;
    else return;
    e.preventDefault(); inspect();
  };
  button.onclick = () => {
    if (animation) { cancelAnimationFrame(animation); reset(); return; }
    const start = performance.now(), length = 6000;
    button.textContent = "Show all";
    let previous = 0;
    const tick = now => {
      const elapsed = (now-start)/length*duration;
      if (elapsed >= duration) return reset();
      const count = Math.floor(elapsed/seconds) + 1;
      if (previous !== count) {
        draw(count); previous = count;
        readout.textContent = "Replay · " + Math.min(count*seconds, duration).toFixed(2)
          + " / " + duration.toFixed(2) + " s";
      }
      animation = requestAnimationFrame(tick);
    };
    animation = requestAnimationFrame(tick);
  };
  root.querySelector("#save, .save").onclick = () => {
    if (animation) cancelAnimationFrame(animation);
    reset();
    const anchor = document.createElement("a");
    anchor.href = canvas.toDataURL("image/png");
    anchor.download = "surf-" + data.run + ".png"; anchor.click();
  };
  reset();
}
const chartConfig = JSON.parse(document.getElementById("bins")?.textContent || "{}");
if (chartConfig.rows) drawWaterfall(chartConfig);
for (const root of document.querySelectorAll(".embedded-waterfall")) {
  drawWaterfall(JSON.parse(root.querySelector(".bins").textContent), root);
}
