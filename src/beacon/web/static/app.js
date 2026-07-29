const stats = document.querySelector("#stats");
const charts = document.querySelector("#charts");
const calls = document.querySelector("#calls");
const filter = document.querySelector("#filter");
const status = document.querySelector("#connection-status");
const updatedAt = document.querySelector("#updated-at");
const configForm = document.querySelector("#config-form");
const configStatus = document.querySelector("#config-status");
let view = "recent";
let timer;

const integer = (value) => Number(value || 0).toLocaleString();
const duration = (value) => value ? `${integer(value)} ms` : "—";
const safe = (value) => String(value ?? "—").replace(/[&<>"']/g, (char) => ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;", "'":"&#039;"}[char]));

function statCard(label, value, detail = "") {
  return `<article class="rounded-3xl border border-black/5 bg-white/80 p-5 shadow-[0_12px_40px_rgba(0,0,0,0.06)]"><p class="text-sm text-[#6e6e73]">${safe(label)}</p><p class="mt-3 text-3xl font-bold tracking-tight text-[#1d1d1f]">${safe(value)}</p><p class="mt-2 text-xs text-[#6e6e73]">${safe(detail)}</p></article>`;
}

function renderStats(data) {
  const today = data.stats.today;
  const all = data.stats.all_time;
  const month = data.stats.month;
  const limit = data.daily_limit.limit == null ? "No limit" : `${integer(data.daily_limit.used)} / ${integer(data.daily_limit.limit)}`;
  stats.innerHTML = [
    statCard("Successful today", integer(today.successful), `${integer(month.successful)} this month`),
    statCard("Today’s tokens", `${integer(today.input_tokens + today.output_tokens)}`, `${integer(today.input_tokens)} in · ${integer(today.output_tokens)} out`),
    statCard("Average duration", duration(today.average_ms), `${integer(today.errors)} failed attempts retained`),
    statCard("Daily usage", limit, `${integer(all.successful)} successful all time`),
  ].join("");
}

function barChart(title, description, values, colors) {
  const max = Math.max(...values.map(([, value]) => value), 1);
  const width = 300;
  const chartHeight = 136;
  const barWidth = Math.min(34, 220 / Math.max(values.length, 1));
  const gap = (width - values.length * barWidth) / (values.length + 1);
  const bars = values.map(([label, value], index) => {
    const height = value ? Math.max(4, (value / max) * 98) : 0;
    const x = gap + index * (barWidth + gap);
    const y = chartHeight - height - 24;
    return `<rect x="${x}" y="${y}" width="${barWidth}" height="${height}" rx="10" fill="${colors[index % colors.length]}" opacity="0.9"><title>${safe(label)}: ${integer(value)}</title></rect><text x="${x + barWidth / 2}" y="${chartHeight - 5}" text-anchor="middle" fill="#6e6e73" font-size="11">${safe(label)}</text>`;
  }).join("");
  return `<article class="rounded-3xl border border-black/5 bg-white/80 p-5 shadow-[0_12px_40px_rgba(0,0,0,0.06)]"><div class="mb-4"><h2 class="font-semibold text-[#1d1d1f]">${safe(title)}</h2><p class="mt-1 text-xs text-[#6e6e73]">${safe(description)}</p></div><svg class="h-36 w-full" viewBox="0 0 ${width} ${chartHeight}" role="img" aria-label="${safe(title)}">${bars}</svg></article>`;
}

function renderCharts(data) {
  const today = data.stats.today;
  const month = data.stats.month;
  const all = data.stats.all_time;
  const days = Array.from({ length: 7 }, (_, index) => {
    const date = new Date(Date.now() - (6 - index) * 86400000).toISOString().slice(0, 10);
    const row = data.usage.find((item) => item.day === date);
    return [date.slice(5), row?.successful || 0];
  });
  charts.innerHTML = [
    barChart("Successful usage", "UTC requests that returned HTTP 2xx", days, ["#007aff"]),
    barChart("Usage range", "Successful requests by time range", [["Today", today.successful], ["Month", month.successful], ["All time", all.successful]], ["#34c759", "#007aff", "#5856d6"]),
    barChart("Tokens today", "Input and output tokens from recorded calls", [["Input", today.input_tokens], ["Output", today.output_tokens]], ["#5ac8fa", "#34c759"]),
  ].join("");
}

function renderCalls(items) {
  if (!items.length) {
    calls.innerHTML = '<tr><td colspan="6" class="px-5 py-12 text-center text-[#6e6e73]">No calls match this view.</td></tr>';
    return;
  }
  calls.innerHTML = items.map((call) => {
    const statusClass = call.status >= 400 ? "text-[#ff3b30]" : call.status >= 300 ? "text-[#ff9500]" : "text-[#34c759]";
    return `<tr class="transition-colors hover:bg-black/[0.025]"><td class="whitespace-nowrap px-5 py-4 text-[#6e6e73]">${safe(call.timestamp.slice(0, 19).replace("T", " "))}</td><td class="px-5 py-4 font-medium text-[#1d1d1f]">${safe(call.endpoint)}</td><td class="px-5 py-4 text-[#6e6e73]">${safe(call.model)}</td><td class="whitespace-nowrap px-5 py-4 text-right text-[#6e6e73]">${integer(call.input_tokens)} in · ${integer(call.output_tokens)} out</td><td class="whitespace-nowrap px-5 py-4 text-right text-[#6e6e73]">${duration(call.duration_ms)}</td><td class="px-5 py-4 text-right font-semibold ${statusClass}">${safe(call.status)}</td></tr>`;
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
    status.className = "font-medium text-[#34c759]";
    updatedAt.textContent = `Updated ${new Date(data.updated_at).toLocaleTimeString()}`;
    clearTimeout(timer);
    timer = setTimeout(refresh, Math.max(250, data.refresh_interval * 1000));
  } catch (error) {
    status.textContent = "Connection interrupted";
    status.className = "font-medium text-[#ff3b30]";
    updatedAt.textContent = error.message;
    clearTimeout(timer);
    timer = setTimeout(refresh, 2000);
  }
}

async function loadConfig() {
  const response = await fetch("/dashboard/api/config", { cache: "no-store" });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  const { settings } = await response.json();
  document.querySelector("#upstream-url").value = settings.upstream_url;
  document.querySelector("#read-timeout").value = settings.read_timeout;
  document.querySelector("#refresh-interval").value = settings.refresh_interval;
  document.querySelector("#daily-limit").value = settings.daily_call_limit ?? "";
  document.querySelector("#limit-blocking").checked = settings.daily_call_limit_blocking;
  document.querySelector("#debug").checked = settings.debug;
  document.querySelector("#debug-dir").value = settings.debug_dir;
}

configForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  configStatus.textContent = "Saving…";
  const payload = {
    upstream_url: document.querySelector("#upstream-url").value,
    read_timeout: Number(document.querySelector("#read-timeout").value),
    refresh_interval: Number(document.querySelector("#refresh-interval").value),
    daily_call_limit: document.querySelector("#daily-limit").value ? Number(document.querySelector("#daily-limit").value) : null,
    daily_call_limit_blocking: document.querySelector("#limit-blocking").checked,
    debug: document.querySelector("#debug").checked,
    debug_dir: document.querySelector("#debug-dir").value,
  };
  try {
    const response = await fetch("/dashboard/api/config", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) });
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || `HTTP ${response.status}`);
    configStatus.textContent = "Saved";
    await refresh();
  } catch (error) {
    configStatus.textContent = error.message;
  }
});

document.querySelectorAll(".tab").forEach((button) => button.addEventListener("click", () => {
  view = button.dataset.view;
  document.querySelectorAll(".tab").forEach((item) => item.className = "tab rounded-full px-4 py-2 text-sm font-semibold text-[#6e6e73] hover:bg-black/5");
  button.className = "tab rounded-full bg-[#007aff] px-4 py-2 text-sm font-semibold text-white";
  refresh();
}));
let filterDebounce;
filter.addEventListener("input", () => { clearTimeout(filterDebounce); filterDebounce = setTimeout(refresh, 250); });
loadConfig().catch((error) => { configStatus.textContent = error.message; });
refresh();
