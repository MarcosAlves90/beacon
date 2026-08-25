import { api } from "./api.js";
import { lineChart } from "./charts.js";
import { breakdownList, bytes, compact, definitionList, duration, escapeHtml, integer, localTime, metricCard, money, progress, statusClass } from "./components.js";

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];

const state = {
  page: "overview",
  range: "7d",
  metric: "calls",
  snapshot: null,
  config: null,
  nextCursor: null,
  traffic: [],
  refreshTimer: null,
  eventSource: null,
  refreshInFlight: false,
};

const pageMeta = {
  overview: ["Overview", "Live operational view of Beacon traffic."],
  traffic: ["Traffic", "Search and inspect safe request metadata."],
  usage: ["Usage", "Budgets, token accounting and local cost estimates."],
  diagnostics: ["Diagnostics", "Health, tail latency and operational warnings."],
  data: ["Data", "Retention, backup and local SQLite operations."],
  settings: ["Settings", "Runtime configuration without exposing secrets."],
};

function setTheme(choice) {
  localStorage.setItem("beacon-theme", choice);
  document.documentElement.removeAttribute("data-theme");
  if (choice === "light" || choice === "dark") document.documentElement.dataset.theme = choice;
  $$("[data-theme-choice]").forEach((button) => button.classList.toggle("is-selected", button.dataset.themeChoice === choice));
}
setTheme(localStorage.getItem("beacon-theme") || "system");

function navigate(page) {
  if (!pageMeta[page]) return;
  state.page = page;
  $$(`[data-page-panel]`).forEach((panel) => panel.classList.toggle("is-active", panel.dataset.pagePanel === page));
  $$(`[data-page]`).forEach((button) => button.classList.toggle("is-active", button.dataset.page === page));
  $("#page-title").textContent = pageMeta[page][0];
  $("#page-subtitle").textContent = pageMeta[page][1];
  if (page === "settings") loadConfig().catch(showError);
  if (page === "data") loadData().catch(showError);
  if (page === "traffic") loadTraffic(false).catch(showError);
  window.history.replaceState(null, "", `#${page}`);
}

function showError(error) {
  $("#connection-status").textContent = "Connection interrupted";
  $("#connection-dot").className = "status-dot unavailable";
  $("#updated-at").textContent = error.message;
}

function renderOverview(data) {
  const stats = data.stats.range;
  const success = stats.total ? (stats.successful / stats.total * 100).toFixed(1) : "—";
  const totalTokens = stats.input_tokens + stats.cache_read_tokens + stats.cache_write_tokens + stats.output_tokens;
  $("#overview-metrics").innerHTML = [
    metricCard("Calls", integer(stats.total), `${integer(stats.successful)} successful · ${integer(stats.counted)} budget-counted`),
    metricCard("Success rate", success === "—" ? "—" : `${success}%`, `${integer(stats.errors)} errors or interrupted`),
    metricCard("p95 latency", duration(data.latency.p95), `p50 ${duration(data.latency.p50)} · p99 ${duration(data.latency.p99)}`),
    metricCard("Tokens", compact(totalTokens), `${compact(stats.input_tokens)} input · ${compact(stats.cache_read_tokens + stats.cache_write_tokens)} cache · ${compact(stats.output_tokens)} output`),
  ].join("");

  const formatter = state.metric === "cost" ? (value) => money(value) : state.metric === "latency" ? (value) => duration(value) : (value) => compact(value);
  $("#activity-chart").innerHTML = lineChart(data.usage, state.metric, formatter);
  $("#model-breakdown").innerHTML = breakdownList(data.breakdowns.models, "calls");
  $("#endpoint-breakdown").innerHTML = breakdownList(data.breakdowns.endpoints, "calls");

  const budget = data.monthly_budget;
  const projection = budget.projection || {};
  $("#budget-panel").innerHTML = `<div class="panel-header"><div><h2>Budget</h2><p>Current month in ${escapeHtml(data.reporting_timezone)}.</p></div></div>${progress("Calls", budget.used, budget.limit)}${progress("Tokens", data.token_budgets.monthly.used, data.token_budgets.monthly.limit, compact)}${progress("Estimated cost", data.cost_budget.used, data.cost_budget.limit, money)}<div class="budget-line"><span>Projected calls</span><strong>${integer(projection.projected || 0)}</strong></div>${projection.exhaustion_day ? `<p class="secondary-text">At the current pace, the call budget reaches 100% around ${escapeHtml(projection.exhaustion_day)}.</p>` : ""}`;

  const alerts = data.alerts || [];
  const strip = $("#alert-strip");
  strip.hidden = !alerts.length;
  strip.textContent = alerts.length ? alerts.map((alert) => alert.message).join(" · ") : "";
}

function renderUsage(data) {
  const month = data.stats.month;
  $("#usage-budgets").innerHTML = [
    metricCard("Daily calls", data.daily_limit.limit == null ? integer(data.daily_limit.used) : `${integer(data.daily_limit.used)} / ${integer(data.daily_limit.limit)}`, data.counted_status_rule),
    metricCard("Monthly calls", data.monthly_budget.limit == null ? integer(data.monthly_budget.used) : `${integer(data.monthly_budget.used)} / ${integer(data.monthly_budget.limit)}`, `Projected ${integer(data.monthly_budget.projection?.projected || 0)}`),
    metricCard("Monthly tokens", data.token_budgets.monthly.limit == null ? compact(data.token_budgets.monthly.used) : `${compact(data.token_budgets.monthly.used)} / ${compact(data.token_budgets.monthly.limit)}`, `${compact(month.cache_read_tokens)} cached read`),
    metricCard("Estimated cost", money(data.cost_budget.used), data.cost_budget.limit == null ? "No cost budget" : `${money(data.cost_budget.limit)} budget`),
  ].join("");
  $("#usage-chart").innerHTML = lineChart(data.usage, "calls", (value) => compact(value));
  $("#cost-panel").innerHTML = `<div class="panel-header"><div><h2>Cost estimate</h2><p>Calculated only for models present in the local pricing table.</p></div></div>${progress("Monthly estimate", data.cost_budget.used, data.cost_budget.limit, money)}<div class="budget-line"><span>Input tokens</span><strong>${compact(month.input_tokens)}</strong></div><div class="budget-line"><span>Cache read</span><strong>${compact(month.cache_read_tokens)}</strong></div><div class="budget-line"><span>Cache write</span><strong>${compact(month.cache_write_tokens)}</strong></div><div class="budget-line"><span>Output tokens</span><strong>${compact(month.output_tokens)}</strong></div>`;
}

function renderDiagnostics(data) {
  const upstream = data.health.upstream;
  $("#diagnostic-health").innerHTML = [
    metricCard("Beacon", "Connected", "Dashboard and API process reachable"),
    metricCard("Database", data.health.database === "healthy" ? "Healthy" : "Unavailable", "SQLite persistence"),
    metricCard("Upstream", upstream.label, upstream.last_seen ? `Last traffic ${localTime(upstream.last_seen)}` : "No traffic observed"),
    metricCard("Error rate", data.stats.range.total ? `${(data.stats.range.errors / data.stats.range.total * 100).toFixed(1)}%` : "—", `${integer(data.stats.range.errors)} problematic calls`),
  ].join("");
  $("#latency-panel").innerHTML = `<div class="panel-header"><div><h2>Tail latency</h2><p>Percentiles from the selected range.</p></div></div><dl class="definition-list">${definitionList([["p50", duration(data.latency.p50)], ["p95", duration(data.latency.p95)], ["p99", duration(data.latency.p99)]])}</dl>`;
  const alerts = data.alerts || [];
  $("#diagnostic-alerts").innerHTML = alerts.length ? `<div class="alert-list">${alerts.map((alert) => `<div class="alert-item"><strong>${escapeHtml(alert.type.replaceAll("_", " "))}</strong><span>${escapeHtml(alert.message)}</span></div>`).join("")}</div>` : '<p class="secondary-text">No active warnings for this view.</p>';
  $("#runtime-details").innerHTML = definitionList([["Reporting timezone", data.reporting_timezone], ["Counted statuses", data.counted_status_rule], ["Last update", localTime(data.updated_at)], ["SSE updates", state.eventSource ? "Connected" : "Polling fallback"]]);
}

function updateHealth(data) {
  const health = data.health.upstream;
  $("#upstream-label").textContent = `Upstream ${health.state}`;
  $("#upstream-pill .status-dot").className = `status-dot ${health.state}`;
  $("#connection-status").textContent = "Connected";
  $("#connection-dot").className = "status-dot healthy";
  $("#updated-at").textContent = `Updated ${new Date(data.updated_at).toLocaleTimeString()}`;
}

async function refresh() {
  if (state.refreshInFlight) return;
  state.refreshInFlight = true;
  try {
    const data = await api.snapshot({ range: state.range });
    state.snapshot = data;
    renderOverview(data);
    renderUsage(data);
    renderDiagnostics(data);
    updateHealth(data);
    if (state.page === "traffic" && !$("#traffic-search").value && !$("#traffic-status").value && !$("#traffic-outcome").value && !$("#traffic-stream").value) {
      state.traffic = data.calls;
      state.nextCursor = data.next_cursor;
      renderTraffic();
    }
    clearTimeout(state.refreshTimer);
    state.refreshTimer = setTimeout(refresh, Math.max(2000, Number(data.refresh_interval || 5) * 1000));
  } catch (error) {
    showError(error);
    clearTimeout(state.refreshTimer);
    state.refreshTimer = setTimeout(refresh, 3000);
  } finally {
    state.refreshInFlight = false;
  }
}

function trafficParams(cursor = null) {
  return {
    range: state.range,
    q: $("#traffic-search").value.trim(),
    status: $("#traffic-status").value,
    outcome: $("#traffic-outcome").value,
    stream: $("#traffic-stream").value,
    cursor,
  };
}

async function loadTraffic(append = false) {
  const payload = await api.calls(trafficParams(append ? state.nextCursor : null));
  state.traffic = append ? [...state.traffic, ...payload.calls] : payload.calls;
  state.nextCursor = payload.next_cursor;
  renderTraffic();
}

function renderTraffic() {
  const rows = state.traffic;
  $("#traffic-count").textContent = `${integer(rows.length)} loaded`;
  $("#load-more").hidden = !state.nextCursor;
  if (!rows.length) {
    $("#calls-body").innerHTML = '<tr><td colspan="7" class="secondary-text" style="text-align:center;padding:34px">No calls match these filters.</td></tr>';
    $("#calls-mobile").innerHTML = '<p class="secondary-text">No calls match these filters.</p>';
    return;
  }
  $("#calls-body").innerHTML = rows.map((call) => `<tr data-request-id="${escapeHtml(call.request_id)}" tabindex="0"><td>${escapeHtml(new Date(call.timestamp).toLocaleTimeString())}</td><td class="request-cell"><strong>${escapeHtml(call.method)} ${escapeHtml(call.endpoint)}</strong><small>${escapeHtml(call.request_id || "legacy")}${call.stream ? " · stream" : ""}${call.outcome !== "completed" ? ` · ${escapeHtml(call.outcome)}` : ""}</small></td><td>${escapeHtml(call.model || "—")}</td><td class="numeric">${integer(call.input_tokens + call.output_tokens)}</td><td class="numeric">${duration(call.duration_ms)}</td><td class="numeric status-code ${statusClass(call.status)}">${escapeHtml(call.status)}</td><td class="numeric">›</td></tr>`).join("");
  $("#calls-mobile").innerHTML = rows.map((call) => `<button class="call-card" data-request-id="${escapeHtml(call.request_id)}"><div class="call-card-top"><strong>${escapeHtml(call.method)} ${escapeHtml(call.endpoint)}</strong><span class="status-code ${statusClass(call.status)}">${escapeHtml(call.status)}</span></div><div class="call-card-meta"><span>${escapeHtml(call.model || "unknown")}</span><span>${integer(call.input_tokens + call.output_tokens)} tok · ${duration(call.duration_ms)}</span></div></button>`).join("");
}

async function openRequest(requestId) {
  if (!requestId) return;
  const call = await api.call(requestId);
  $("#request-dialog-title").textContent = `${call.method} ${call.endpoint}`;
  $("#request-detail").innerHTML = `<div class="request-summary"><dl class="definition-list">${definitionList([["Request ID", call.request_id], ["Outcome", call.outcome], ["HTTP status", call.status], ["Started", localTime(call.timestamp)], ["Finished", localTime(call.finished_at)], ["Duration", duration(call.duration_ms)], ["Model", call.model || "Unknown"], ["Streaming", call.stream ? "Yes" : "No"], ["Error", call.error_type || "None"], ["Request size", bytes(call.request_bytes)], ["Response size", bytes(call.response_bytes)], ["Estimated cost", money(call.estimated_cost)]])}</dl><div class="token-grid"><div class="token-box"><span>Input</span><strong>${integer(call.input_tokens)}</strong></div><div class="token-box"><span>Cache read</span><strong>${integer(call.cache_read_tokens)}</strong></div><div class="token-box"><span>Cache write</span><strong>${integer(call.cache_write_tokens)}</strong></div><div class="token-box"><span>Output</span><strong>${integer(call.output_tokens)}</strong></div></div><button class="secondary-button" id="copy-request-id">Copy request ID</button></div>`;
  $("#request-dialog").showModal();
  $("#copy-request-id").addEventListener("click", async () => { await navigator.clipboard.writeText(call.request_id); $("#copy-request-id").textContent = "Copied"; });
}

function setSwitch(selector, checked) {
  const control = $(selector);
  control.checked = checked;
  control.setAttribute("aria-checked", String(checked));
}

function renderConfig(config) {
  state.config = config;
  const settings = config.settings;
  $("#upstream-url").value = settings.upstream_url || "";
  $("#read-timeout").value = settings.read_timeout;
  $("#refresh-interval").value = settings.refresh_interval;
  $("#daily-limit").value = settings.daily_call_limit ?? "";
  $("#monthly-limit").value = settings.monthly_call_limit ?? "";
  $("#daily-token-limit").value = settings.daily_token_limit ?? "";
  $("#monthly-token-limit").value = settings.monthly_token_limit ?? "";
  $("#monthly-cost-limit").value = settings.monthly_cost_limit ?? "";
  $("#counted-status-codes").value = settings.counted_status_codes.join(", ");
  $("#status-rule").textContent = settings.counted_status_rule;
  setSwitch("#limit-blocking", settings.daily_call_limit_blocking);
  setSwitch("#debug", settings.debug);
  $("#debug-dir").value = settings.debug_dir;
  $("#reporting-timezone").value = settings.reporting_timezone;
  $("#retention-days").value = settings.retention_days ?? "";
  $("#model-pricing").value = JSON.stringify(settings.model_pricing || {}, null, 2);
  $("#alert-budget-threshold").value = settings.alert_budget_threshold;
  $("#alert-error-rate-threshold").value = settings.alert_error_rate_threshold;
  $("#alert-p95-ms").value = settings.alert_p95_ms;
  renderBudgetStatus(config.monthly_budget);
  renderHistory(config.history || []);
}

function renderBudgetStatus(budget) {
  const parts = [];
  if (budget.limit == null) parts.push("Monthly call budget is not configured.");
  else parts.push(`${integer(budget.used)} of ${integer(budget.limit)} monthly calls used.`);
  if (budget.monthly_budget_consistency === "exceeds_monthly_budget") parts.push("The daily limit can exceed the monthly budget.");
  if (budget.warning) parts.push(budget.warning);
  $("#budget-status").textContent = parts.join(" ");
}

function renderHistory(history) {
  $("#config-history").innerHTML = history.length ? `<div class="history-list">${history.map((entry) => `<div class="history-entry"><time>${escapeHtml(localTime(entry.changed_at))}</time><div class="history-changes">${(entry.changes || []).length ? entry.changes.map((change) => `<div class="history-change"><strong>${escapeHtml(change.key)}</strong> <code>${escapeHtml(change.before ?? "default")}</code> → <code>${escapeHtml(change.after ?? "default")}</code></div>`).join("") : '<span class="secondary-text">Initial snapshot</span>'}</div><button class="secondary-button" data-restore-id="${entry.id}">Restore</button></div>`).join("")}</div>` : '<p class="secondary-text">No saved configuration changes yet.</p>';
}

async function loadConfig(suggest = false) {
  const config = await api.config(suggest);
  renderConfig(config);
  if (suggest && config.monthly_budget.suggested_daily_limit != null) {
    $("#daily-limit").value = config.monthly_budget.suggested_daily_limit;
    $("#config-status").textContent = `Suggested ${integer(config.monthly_budget.suggested_daily_limit)} per day; save to apply.`;
  }
}

function optionalNumber(selector) {
  const value = $(selector).value.trim();
  return value === "" ? null : Number(value);
}

async function confirmAction(title, message, dangerous = true) {
  return new Promise((resolve) => {
    const dialog = $("#confirm-dialog");
    $("#confirm-title").textContent = title;
    $("#confirm-message").textContent = message;
    const accept = $("#confirm-accept");
    accept.className = dangerous ? "danger-button" : "primary-button";
    const cleanup = (value) => { accept.onclick = null; $("#confirm-cancel").onclick = null; dialog.close(); resolve(value); };
    accept.onclick = () => cleanup(true);
    $("#confirm-cancel").onclick = () => cleanup(false);
    dialog.addEventListener("cancel", (event) => { event.preventDefault(); cleanup(false); }, { once: true });
    dialog.showModal();
  });
}

async function saveSettings(event) {
  event.preventDefault();
  $("#config-status").textContent = "Saving…";
  let pricing;
  try { pricing = JSON.parse($("#model-pricing").value || "{}"); }
  catch { $("#config-status").textContent = "Model pricing must be valid JSON."; return; }
  const enablingDebug = $("#debug").checked && !state.config?.settings?.debug;
  let confirmed = false;
  if (enablingDebug) {
    confirmed = await confirmAction("Enable debug capture?", "Raw streamed upstream content will be written to disk and may contain prompts, responses or other sensitive data.");
    if (!confirmed) { $("#debug").checked = false; $("#config-status").textContent = "Debug capture remains off."; return; }
  }
  const payload = {
    read_timeout: Number($("#read-timeout").value),
    refresh_interval: Number($("#refresh-interval").value),
    daily_call_limit: optionalNumber("#daily-limit"),
    monthly_call_limit: optionalNumber("#monthly-limit"),
    daily_token_limit: optionalNumber("#daily-token-limit"),
    monthly_token_limit: optionalNumber("#monthly-token-limit"),
    monthly_cost_limit: optionalNumber("#monthly-cost-limit"),
    counted_status_codes: $("#counted-status-codes").value,
    daily_call_limit_blocking: $("#limit-blocking").checked,
    debug: $("#debug").checked,
    debug_dir: $("#debug-dir").value,
    reporting_timezone: $("#reporting-timezone").value,
    retention_days: optionalNumber("#retention-days"),
    model_pricing: pricing,
    alert_budget_threshold: Number($("#alert-budget-threshold").value),
    alert_error_rate_threshold: Number($("#alert-error-rate-threshold").value),
    alert_p95_ms: Number($("#alert-p95-ms").value),
    ...(confirmed ? { confirm_debug_capture: true } : {}),
  };
  try {
    const config = await api.saveConfig(payload);
    renderConfig(config);
    $("#config-status").textContent = "Saved";
    await refresh();
  } catch (error) { $("#config-status").textContent = error.message; }
}

async function loadData() {
  const data = await api.data();
  $("#data-details").innerHTML = definitionList([["Database size", bytes(data.database_size)], ["Retention", data.retention_days == null ? "Forever" : `${data.retention_days} days`], ["Storage engine", "SQLite · WAL"]]);
}

async function deleteAllData() {
  const confirmed = await confirmAction("Delete all recorded calls?", "This permanently removes traffic metadata. Runtime settings and configuration history are kept.");
  if (!confirmed) return;
  await api.deleteAll();
  await Promise.all([refresh(), loadData()]);
}

const commands = [
  ["Open Overview", "1", () => navigate("overview")],
  ["Open Traffic", "2", () => navigate("traffic")],
  ["Open Usage", "3", () => navigate("usage")],
  ["Open Diagnostics", "4", () => navigate("diagnostics")],
  ["Open Data", "5", () => navigate("data")],
  ["Open Settings", "⌘,", () => navigate("settings")],
  ["Refresh dashboard", "⌘R", () => refresh()],
  ["Export database", "", () => { window.location.href = "/dashboard/api/data/export"; }],
  ["Clear traffic filters", "", () => clearFilters()],
];

function renderCommands(query = "") {
  const needle = query.trim().toLowerCase();
  const matches = commands.filter(([label]) => label.toLowerCase().includes(needle));
  $("#command-list").innerHTML = matches.map(([label, shortcut], index) => `<button class="command-item ${index === 0 ? "is-active" : ""}" data-command="${escapeHtml(label)}"><span>${escapeHtml(label)}</span><kbd>${escapeHtml(shortcut)}</kbd></button>`).join("") || '<p class="secondary-text" style="padding:12px">No matching commands.</p>';
}

function openCommand() {
  $("#command-search").value = "";
  renderCommands();
  $("#command-dialog").showModal();
  requestAnimationFrame(() => $("#command-search").focus());
}

function clearFilters() {
  $("#traffic-search").value = "";
  $("#traffic-status").value = "";
  $("#traffic-outcome").value = "";
  $("#traffic-stream").value = "";
  loadTraffic(false).catch(showError);
}

function connectEvents() {
  try {
    const source = new EventSource("/dashboard/api/events");
    state.eventSource = source;
    source.addEventListener("update", () => { clearTimeout(state.refreshTimer); state.refreshTimer = setTimeout(refresh, 120); });
    source.onerror = () => { state.eventSource = null; };
  } catch { state.eventSource = null; }
}

$$(`[data-page]`).forEach((button) => button.addEventListener("click", () => navigate(button.dataset.page)));
$("#refresh-button").addEventListener("click", refresh);
$("#command-button").addEventListener("click", openCommand);
$("#metric-segment").addEventListener("click", (event) => {
  const button = event.target.closest("[data-metric]"); if (!button) return;
  state.metric = button.dataset.metric;
  $$("#metric-segment button").forEach((item) => item.classList.toggle("is-selected", item === button));
  if (state.snapshot) renderOverview(state.snapshot);
});
$("#range-switch").addEventListener("click", (event) => {
  const button = event.target.closest("[data-range]"); if (!button) return;
  state.range = button.dataset.range;
  $$("#range-switch button").forEach((item) => item.classList.toggle("is-selected", item === button));
  refresh();
  if (state.page === "traffic") loadTraffic(false).catch(showError);
});
let searchTimer;
["#traffic-search", "#traffic-status", "#traffic-outcome", "#traffic-stream"].forEach((selector) => $(selector).addEventListener(selector === "#traffic-search" ? "input" : "change", () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => loadTraffic(false).catch(showError), 220); }));
$("#clear-filters").addEventListener("click", clearFilters);
$("#load-more").addEventListener("click", () => loadTraffic(true).catch(showError));
$("#settings-form").addEventListener("submit", saveSettings);
["#limit-blocking", "#debug"].forEach((selector) => $(selector).addEventListener("change", (event) => event.currentTarget.setAttribute("aria-checked", String(event.currentTarget.checked))));
$("#suggest-daily-limit").addEventListener("click", () => loadConfig(true).catch((error) => { $("#config-status").textContent = error.message; }));
$$(`[data-theme-choice]`).forEach((button) => button.addEventListener("click", () => setTheme(button.dataset.themeChoice)));
$("#config-history").addEventListener("click", async (event) => { const button = event.target.closest("[data-restore-id]"); if (!button) return; if (await confirmAction("Restore this configuration?", "Current non-secret overrides will be replaced by this historical snapshot.", false)) { renderConfig(await api.restoreConfig(button.dataset.restoreId)); await refresh(); } });
$("#cleanup-data").addEventListener("click", async () => { const result = await api.cleanup(); $("#cleanup-data").textContent = `Deleted ${integer(result.deleted)}`; await Promise.all([refresh(), loadData()]); });
$("#delete-data").addEventListener("click", () => deleteAllData().catch(showError));
$("#import-file").addEventListener("change", () => { const file = $("#import-file").files[0]; $("#import-label").textContent = file?.name || "Choose a Beacon .db file"; $("#import-button").disabled = !file; });
$("#import-button").addEventListener("click", async () => { const file = $("#import-file").files[0]; if (!file) return; if (!(await confirmAction("Import this database?", "The current Beacon database will be replaced by the selected validated backup."))) return; $("#import-button").disabled = true; try { await api.importDatabase(file); await Promise.all([refresh(), loadData(), loadConfig()]); $("#import-label").textContent = "Imported successfully"; } finally { $("#import-button").disabled = false; } });
$("#request-dialog .dialog-close").addEventListener("click", () => $("#request-dialog").close());
document.addEventListener("click", (event) => { const row = event.target.closest("[data-request-id]"); if (row) openRequest(row.dataset.requestId).catch(showError); });
document.addEventListener("keydown", (event) => {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") { event.preventDefault(); openCommand(); return; }
  if ((event.metaKey || event.ctrlKey) && event.key === ",") { event.preventDefault(); navigate("settings"); return; }
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "r") { event.preventDefault(); refresh(); return; }
  if (!event.metaKey && !event.ctrlKey && !event.altKey && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName) && /^[1-5]$/.test(event.key)) { navigate(["overview", "traffic", "usage", "diagnostics", "data"][Number(event.key) - 1]); }
  if (event.key === "Enter" && document.activeElement?.dataset?.requestId) openRequest(document.activeElement.dataset.requestId).catch(showError);
});
$("#command-search").addEventListener("input", (event) => renderCommands(event.target.value));
$("#command-list").addEventListener("click", (event) => { const button = event.target.closest("[data-command]"); if (!button) return; const command = commands.find(([label]) => label === button.dataset.command); $("#command-dialog").close(); command?.[2](); });

const initialPage = location.hash.slice(1);
navigate(pageMeta[initialPage] ? initialPage : "overview");
connectEvents();
refresh();
