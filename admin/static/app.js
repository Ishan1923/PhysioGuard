const byId = id => document.getElementById(id);
const put = (id, value) => { byId(id).textContent = value; };
const units = (value, unit, precision = 0) => Number.isFinite(value) ? value.toFixed(precision) + " " + unit : "—";
const workers = ["worker-01", "worker-02"];
let dashboardLive = false;
let pending = false;
let state = {};
let retry = 500;

function chart(id, values, color) {
  const canvas = byId(id);
  const ratio = window.devicePixelRatio || 1;
  const { width, height } = canvas.getBoundingClientRect();
  if (!width || !height) return;
  if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) {
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, width, height);
  ctx.strokeStyle = "#354853";
  ctx.lineWidth = 1;
  for (const fraction of [0.25, 0.5, 0.75]) {
    ctx.beginPath(); ctx.moveTo(0, height * fraction); ctx.lineTo(width, height * fraction); ctx.stroke();
  }
  const usable = values.filter(Number.isFinite);
  if (usable.length < 2) return;
  const low = Math.min(...usable);
  const spread = Math.max(Math.max(...usable) - low, 0.01);
  ctx.beginPath();
  ctx.strokeStyle = color;
  ctx.lineWidth = 2;
  let previous = false;
  values.forEach((value, i) => {
    if (!Number.isFinite(value)) { previous = false; return; }
    const x = 2 + i / (values.length - 1) * (width - 4);
    const y = height - 7 - (value - low) / spread * (height - 14);
    if (previous) ctx.lineTo(x, y); else ctx.moveTo(x, y);
    previous = true;
  });
  ctx.stroke();
}

function render() {
  const { nodes = {}, calibration = {}, metrics = {}, result, ack, latest_raw: raw, source, display_score: display } = state;
  const mode = dashboardLive ? source : null;
  put("source", !dashboardLive ? "Dashboard disconnected" : mode === "synthetic" ? "SYNTHETIC TELEMETRY" :
    mode === "wearable" ? "LIVE WEARABLE" : "Awaiting telemetry");
  byId("source").dataset.mode = mode || "";
  for (const [id, device] of [["watch", "watch-01"], ["servo", "servo-01"]]) {
    const status = nodes[device]?.state ?? "unknown";
    byId(id).dataset.state = status;
    put(id, status);
  }
  put("cal", dashboardLive ? state.mode : "—");
  put("rate", units(nodes["watch-01"]?.measured_rate_hz, "Hz", 1));
  put("active", result?.worker_id ?? "—");
  const score = display?.value ?? -1;
  const held = score >= 0 && !(dashboardLive && display.fresh);
  put("score", score >= 0 ? score : "—");
  put("band", score < 0 ? "Waiting for first score" : held ?
    (dashboardLive ? `Last score · ${display.age_seconds}s ago` : "Last score · disconnected") :
    score <= 32 ? "Low" : score <= 65 ? "Moderate" : "High");
  byId("band").dataset.held = String(held);
  const needle = byId("needle");
  needle.setAttribute("visibility", score >= 0 ? "visible" : "hidden");
  needle.setAttribute("transform", `rotate(${-90 + 1.8 * Math.max(0, score)} 150 143)`);
  put("quality", result ? `${Math.round(result.quality_score * 100)}%` : "—");
  const faults = raw ? Object.keys(raw.valid).filter(key => !raw.valid[key] || (key === "temp" && raw.temp_age_ms > 1500)) : [];
  put("reason", !raw ? "Waiting for fresh telemetry" : faults.length ? `Invalid: ${faults.join(", ")}` :
    result ? result.quality_flags.join(" · ") || "Valid sensor window" :
    `Waiting for inference · ${state.window_batches}/${state.window_target_batches} batches`);
  put("ppg", raw?.valid.ppg ? units(raw.ir.at(-1), "counts") : "—");
  put("gsr", raw?.valid.gsr ? units(raw.gsr.at(-1), "ADC") : "—");
  put("temp", raw?.valid.temp && raw.temp_age_ms <= 1500 ? units(raw.temp_c, "°C", 2) : "—");
  chart("ppg-chart", state.wave ?? [], "#75e3c1");
  chart("gsr-chart", (state.trend ?? []).map(row => row[0]), "#ffd583");
  chart("temp-chart", (state.trend ?? []).map(row => row[1]), "#ff9c94");
  const rows = workers.map(id => {
    const node = nodes[id] ?? {};
    const row = document.createElement("tr");
    [id, node.state ?? "unknown", node.jobs ?? 0, node.last_job ?? "—", units(node.processing_ms, "ms", 1)]
      .forEach((value, index) => {
        const cell = row.insertCell();
        cell.textContent = value;
        if (index === 1) cell.dataset.state = value;
      });
    return row;
  });
  byId("workers").replaceChildren(...rows);
  put("metrics", `Results ${metrics.accepted_results ?? 0} accepted / ${metrics.rejected_results ?? 0} rejected · Batches ${metrics.invalid_batches ?? 0} invalid / ${metrics.late_batches ?? 0} late / ${metrics.duplicate_batches ?? 0} duplicate · Watch drops ${metrics.reported_dropped_samples ?? 0}`);
  put("ack", `Actuator acknowledgement · ${ack ? `${ack.score} at ${ack.angle}°` : "—"}`);
  const busy = ["collecting", "training"].includes(calibration.state);
  byId("calibrate").disabled = !dashboardLive || !raw || pending || busy;
  byId("production").disabled = !dashboardLive || pending || !busy;
  byId("reset").disabled = !dashboardLive || pending;
  put("progress", calibration.state === "collecting" ? `${calibration.seconds_left}s remaining · ${calibration.samples}/${calibration.target} valid windows` :
    calibration.state === "training" ? "Adapting the pretrained model…" :
    calibration.state === "trained" ? `Model adapted using ${calibration.samples} live resting windows.` :
    calibration.detail ?? "Production uses the active model. Start training to adapt it to your resting readings.");
  const model = calibration.model;
  put("model", model ? `${model.kind === "adapted" ? "Watch-adapted" : "Dataset-pretrained"} · ${model.version} · 6 → 8 → 3 → 8 → 6. Score = clamp(100 × (MSE − ${model.threshold.toPrecision(3)}) / ${model.error_scale.toPrecision(3)}, 0, 100). EMA α 0.35 · deadband 3. Baseline means [${model.mean.map(x => x.toFixed(3)).join(", ")}] · scales [${model.scale.map(x => x.toFixed(3)).join(", ")}].` : "No active model");
}

async function action(path) {
  pending = true;
  put("feedback", "");
  render();
  try {
    const response = await fetch(`/api/${path}/watch-01`, {method: "POST"});
    const body = await response.json();
    if (!response.ok) throw new Error(body.detail || "Request failed");
    if (dashboardLive) state = body;
  } catch (error) { put("feedback", error.message); }
  finally { pending = false; render(); }
}

function connect() {
  const protocol = location.protocol === "https:" ? "wss" : "ws";
  const socket = new WebSocket(`${protocol}://${location.host}/ws/dashboard`);
  let watchdog;
  socket.onmessage = message => {
    state = JSON.parse(message.data);
    dashboardLive = true;
    retry = 500;
    clearTimeout(watchdog);
    watchdog = setTimeout(() => socket.close(), 3000);
    render();
  };
  socket.onclose = () => {
    clearTimeout(watchdog);
    dashboardLive = false;
    state = {display_score: state.display_score};
    render();
    setTimeout(connect, retry);
    retry = Math.min(retry * 2, 5000);
  };
}
byId("calibrate").onclick = () => action("calibrate");
byId("production").onclick = () => action("production");
byId("reset").onclick = () => { if (window.confirm("Clear calibration and session history?")) action("reset"); };
window.addEventListener("resize", render);
render();
connect();
