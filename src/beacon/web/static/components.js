export function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

export function integer(value) { return new Intl.NumberFormat().format(Number(value || 0)); }
export function compact(value) { return new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 }).format(Number(value || 0)); }
export function money(value) { return new Intl.NumberFormat(undefined, { style: "currency", currency: "USD", maximumFractionDigits: 4 }).format(Number(value || 0)); }
export function duration(ms) {
  const value = Number(ms || 0);
  if (value >= 1000) return `${(value / 1000).toFixed(value >= 10000 ? 1 : 2)} s`;
  return `${Math.round(value)} ms`;
}
export function bytes(value) {
  let size = Number(value || 0);
  const units = ["B", "KB", "MB", "GB"];
  let index = 0;
  while (size >= 1024 && index < units.length - 1) { size /= 1024; index += 1; }
  return `${size.toFixed(index ? 1 : 0)} ${units[index]}`;
}
export function localTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
}

export function metricCard(label, value, meta = "") {
  return `<article class="metric-card"><div class="metric-label">${escapeHtml(label)}</div><div class="metric-value">${escapeHtml(value)}</div><div class="metric-meta">${escapeHtml(meta)}</div></article>`;
}

export function progress(label, used, limit, formatter = integer) {
  if (limit == null) return `<div class="budget-line"><span>${escapeHtml(label)}</span><strong>${formatter(used)} / no limit</strong></div><div class="progress-track"><div class="progress-fill" style="width:0%"></div></div>`;
  const pct = limit === 0 ? (used > 0 ? 100 : 0) : Math.min((used / limit) * 100, 100);
  const tone = pct >= 100 ? "danger" : pct >= 80 ? "warning" : "";
  return `<div class="budget-line"><span>${escapeHtml(label)}</span><strong>${formatter(used)} / ${formatter(limit)}</strong></div><div class="progress-track"><div class="progress-fill ${tone}" style="width:${pct}%"></div></div>`;
}

export function breakdownList(items, metric = "calls") {
  if (!items?.length) return '<p class="secondary-text">No data in this range.</p>';
  const max = Math.max(...items.map((item) => Number(item[metric] || 0)), 1);
  return `<div class="breakdown-list">${items.map((item) => {
    const value = Number(item[metric] || 0);
    return `<div class="breakdown-row"><strong title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</strong><span>${compact(value)} ${escapeHtml(metric)}</span><div class="breakdown-bar"><i style="width:${Math.max(2, value / max * 100)}%"></i></div></div>`;
  }).join("")}</div>`;
}

export function statusClass(status) {
  const value = Number(status || 0);
  return value >= 500 ? "bad" : value >= 400 ? "warn" : value >= 200 && value < 300 ? "good" : "";
}

export function definitionList(items) {
  return items.map(([term, definition]) => `<div><dt>${escapeHtml(term)}</dt><dd>${escapeHtml(definition)}</dd></div>`).join("");
}
