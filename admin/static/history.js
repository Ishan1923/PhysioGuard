(() => {
  const preset = document.getElementById("history-preset");
  const startInput = document.getElementById("history-start");
  const endInput = document.getElementById("history-end");
  const canvas = document.getElementById("history-chart");
  const time = new Intl.DateTimeFormat(undefined, {
    hour: "numeric", minute: "2-digit", second: "2-digit",
  });
  let current;
  let requestId = 0;

  function draw({start, end, points, summary}) {
    const {width, height} = canvas.getBoundingClientRect();
    if (width <= 42 || height <= 16) return;
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    const ctx = canvas.getContext("2d");
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    const x = at => 35 + (at - start) / (end - start) * (width - 42);
    const y = score => height - 12 - score / 100 * (height - 24);
    ctx.font = "12px system-ui";
    ctx.fillStyle = "#ffd58325";
    for (const item of summary.episodes) {
      ctx.fillRect(x(item.start), y(100), Math.max(2, x(item.end) - x(item.start)), y(0) - y(100));
    }
    for (const score of [0, 25, 50, 75, 100]) {
      ctx.fillStyle = "#afc1ca";
      ctx.fillText(String(score), 2, y(score) + 4);
      ctx.strokeStyle = "#354853";
      ctx.beginPath();
      ctx.moveTo(x(start), y(score));
      ctx.lineTo(x(end), y(score));
      ctx.stroke();
    }
    let previous = null;
    for (const point of points) {
      ctx.strokeStyle = ctx.fillStyle = point.score >= 66 ? "#ff9c94" : point.score >= 33 ? "#ffd583" : "#75e3c1";
      if (previous && point.at - previous.at <= 3000 && point.model === previous.model &&
          point.session === previous.session && point.source === previous.source) {
        ctx.beginPath();
        ctx.moveTo(x(previous.at), y(previous.score));
        ctx.lineTo(x(point.at), y(point.score));
        ctx.stroke();
      }
      ctx.beginPath();
      ctx.arc(x(point.at), y(point.score), 2, 0, Math.PI * 2);
      ctx.fill();
      previous = point;
    }
  }

  function render(data) {
    current = data;
    draw(data);
    const {summary, start, end} = data;
    const summaryText = document.getElementById("history-summary");
    summaryText.textContent = summary.count ?
      `${summary.count} fresh scores · Low ${summary.minimum} · Median ${summary.typical} · Peak ${summary.peak}` :
      "No fresh scores in this interval.";
    const labels = [start, (start + end) / 2, end].map(at => {
      const label = document.createElement("span");
      label.textContent = time.format(at);
      return label;
    });
    document.getElementById("history-times").replaceChildren(...labels);
    const insights = summary.episodes.map(item => {
      const line = document.createElement("li");
      line.dataset.recovered = String(item.return_at !== null);
      line.textContent = `Elevated around ${time.format(item.start)}–${time.format(item.end)} · Peak ${item.peak} · ` +
        (item.return_at === null ? "Return to baseline not observed" : `Near baseline again around ${time.format(item.return_at)}`);
      return line;
    });
    if (summary.count && !insights.length) {
      const text = document.createElement("li");
      text.textContent = "No sustained elevation detected in this interval.";
      insights.push(text);
    }
    document.getElementById("history-insights").replaceChildren(...insights);
  }

  async function load() {
    const id = ++requestId;
    const custom = preset.value === "custom";
    const end = custom ? Date.parse(endInput.value) : Date.now();
    const start = custom ? Date.parse(startInput.value) : end - Number(preset.value);
    try {
      if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) {
        throw new Error("Choose a start time before the end time.");
      }
      const response = await fetch(`/api/history?start=${start}&end=${end}`, {cache: "no-store"});
      const body = await response.json();
      if (!response.ok) throw new Error(body.detail || "Could not load score history.");
      if (id === requestId) render(body);
    } catch (error) {
      if (id !== requestId) return;
      current = null;
      canvas.width = canvas.width;
      document.getElementById("history-insights").replaceChildren();
      document.getElementById("history-times").replaceChildren();
      document.getElementById("history-summary").textContent = error.message;
    }
  }

  const localInput = at => {
    const date = new Date(at);
    return new Date(at - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 19);
  };
  preset.onchange = () => {
    const custom = preset.value === "custom";
    document.getElementById("history-custom").hidden = !custom;
    if (custom) {
      ++requestId;
      endInput.value = localInput(Date.now());
      startInput.value = localInput(Date.now() - 300_000);
      startInput.focus();
    } else load();
  };
  document.getElementById("history-range").onsubmit = event => {
    event.preventDefault();
    load();
  };
  window.addEventListener("resize", () => { if (current) draw(current); });
  setInterval(() => { if (preset.value !== "custom") load(); }, 5000);
  load();
})();
