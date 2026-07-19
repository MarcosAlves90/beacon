const stats = document.querySelector("#stats");
const charts = document.querySelector("#charts");
const calls = document.querySelector("#calls");
const filter = document.querySelector("#filter");
const status = document.querySelector("#connection-status");
const updatedAt = document.querySelector("#updated-at");
let view = "recent";
let timer;

const integer = (value) => Number(value || 0).toLocaleString();
const duration = (value) => value ? `${integer(value)} ms` : "—";
const safe = (value) => String(value ?? "—").replace(/[&<>"']/g, (char) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;", "'":"&#039;"}[char]));

function statCard(label, value, detail = "") {
  return `<article class="rounded-2xl border border-slate-800 bg-slate-900 p-5 shadow-lg shadow-black/10"><p class="text-sm text-slate-400">${safe(label)}</p><p class="mt-3 text-3xl font-bold tracking-tight text-white">${safe(value)}</p><p class="mt-2 text-xs text-slate-500">${safe(detail)}</p></article>`;
}

function renderStats(data) {
  const today = data.stats.today;
  const all = data.stats.all_time;
  const month = data.stats.month;
  const limit = data.daily_limit.limit == null ? "No limit" : `${integer(data.daily_limit.used)} / ${integer(data.daily_limit.limit)}`;
  stats.innerHTML = [
    statCard("Calls today", integer(today.total), `${integer(month.total)} this month`),
    statCard("Today’s tokens", `${integer(today.input_tokens + today.output_tokens)}`, `${integer(today.input_tokens)} in · ${integer(today.output_tokens)} out`),
    statCard("Average duration", duration(today.average_ms), `${integer(today.errors)} errors today`),
    statCard("Daily limit", limit, `${integer(all.total)} calls all time`),
  ].join("");
}

function barChart(title, description, values, colors) {
  const max = Math.max(...values.map(([, value]) => value), 1);
  const width = 280;
  const chartHeight = 128;
  const barWidth = 44;
  const gap = (width - values.length * barWidth) / (values.length + 1);
  const bars = values.map(([label, value], index) => {
    const height = value ? Math.max(4, (value / max) * 96) : 0;
    const x = gap + index * (barWidth + gap);
    const y = chartHeight - height - 20;
    return `<rect x="${x}" y="${y}" width="${barWidth}" height="${height}" rx="6" fill="${colors[index]}" opacity="0.9"><title>${safe(label)}: ${integer(value)}</title></rect><text x="${x + barWidth / 2}" y="${chartHeight - 2}" text-anchor="middle" fill="#94a3b8" font-size="11">${safe(label)}</text>`;
  }).join("");
  return `<article class="rounded-2xl border border-slate-800 bg-slate-900 p-5 shadow-lg shadow-black/10"><div class="mb-4"><h2 class="font-semibold text-white">${safe(title)}</h2><p class="mt-1 text-xs text-slate-500">${safe(description)}</p></div><svg class="h-36 w-full" viewBox="0 0 ${width} ${chartHeight}" role="img" aria-label="${safe(title)}">${bars}</svg></article>`;
}

function renderCharts(data) {
  const today = data.stats.today;
  const month = data.stats.month;
  const all = data.stats.all_time;
  const successful = Math.max(0, today.total - today.errors);
  charts.innerHTML = [
    barChart("Call volume", "Requests across each period", [["Today", today.total], ["Month", month.total], ["All time", all.total]], ["#22d3ee", "#818cf8", "#a78bfa"]),
    barChart("Token usage", "Today’s input and output tokens", [["Input", today.input_tokens], ["Output", today.output_tokens]], ["#38bdf8", "#34d399"]),
    barChart("Request outcomes", "Today’s successful calls and errors", [["Success", successful], ["Errors", today.errors]], ["#34d399", "#fb7185"]),
  ].join("");
}

function renderCalls(items) {
  if (!items.length) {
    calls.innerHTML = '<tr><td colspan="6" class="px-5 py-12 text-center text-slate-500">No calls match this view.</td></tr>';
    return;
  }
  calls.innerHTML = items.map((call) => {
    const statusClass = call.status >= 400 ? "text-rose-400" : call.status >= 300 ? "text-amber-300" : "text-emerald-400";
    return `<tr class="transition-colors hover:bg-slate-800/60"><td class="whitespace-nowrap px-5 py-4 text-slate-400">${safe(call.timestamp.slice(0, 19).replace("T", " "))}</td><td class="px-5 py-4 font-medium text-slate-200">${safe(call.endpoint)}</td><td class="px-5 py-4 text-slate-400">${safe(call.model)}</td><td class="whitespace-nowrap px-5 py-4 text-right text-slate-400">${integer(call.input_tokens)} in · ${integer(call.output_tokens)} out</td><td class="whitespace-nowrap px-5 py-4 text-right text-slate-400">${duration(call.duration_ms)}</td><td class="px-5 py-4 text-right font-semibold ${statusClass}">${safe(call.status)}</td></tr>`;
  }).join("");
}

async function refresh() {
  try {
    const params = new URLSearchParams({ view });
    if (filter.value.trim()) params.set("q", filter.value.trim());
    const response = await fetch(`/dashboard/api?${params}`, { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    renderStats(data);
    renderCharts(data);
    renderCalls(data.calls);
    status.textContent = "Connected";
    status.className = "font-medium text-emerald-400";
    updatedAt.textContent = `Updated ${new Date(data.updated_at).toLocaleTimeString()}`;
    clearTimeout(timer);
    timer = setTimeout(refresh, Math.max(250, data.refresh_interval * 1000));
  } catch (error) {
    status.textContent = "Connection interrupted";
    status.className = "font-medium text-rose-400";
    updatedAt.textContent = error.message;
    clearTimeout(timer);
    timer = setTimeout(refresh, 2000);
  }
}

document.querySelectorAll(".tab").forEach((button) => button.addEventListener("click", () => {
  view = button.dataset.view;
  document.querySelectorAll(".tab").forEach((item) => item.className = "tab rounded-lg px-3 py-2 text-sm font-semibold text-slate-400 hover:bg-slate-800 hover:text-white");
  button.className = "tab rounded-lg bg-cyan-400 px-3 py-2 text-sm font-semibold text-slate-950";
  refresh();
}));
let filterDebounce;
filter.addEventListener("input", () => { clearTimeout(filterDebounce); filterDebounce = setTimeout(refresh, 250); });
refresh();
