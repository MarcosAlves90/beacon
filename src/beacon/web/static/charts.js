import { escapeHtml } from "./components.js";

export function lineChart(points, metric, formatter = (value) => String(value)) {
  if (!points?.length) return '<p class="secondary-text">No activity yet.</p>';
  const values = points.map((point) => Number(point[metric] || 0));
  const max = Math.max(...values, 1);
  const width = 720;
  const height = 210;
  const padX = 16;
  const padTop = 16;
  const padBottom = 28;
  const plotHeight = height - padTop - padBottom;
  const plotWidth = width - padX * 2;
  const coords = values.map((value, index) => {
    const x = padX + (values.length === 1 ? plotWidth / 2 : index / (values.length - 1) * plotWidth);
    const y = padTop + plotHeight - (value / max) * plotHeight;
    return [x, y, value];
  });
  const path = coords.map(([x, y], index) => `${index ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
  const fill = `${path} L${coords.at(-1)[0]},${height - padBottom} L${coords[0][0]},${height - padBottom} Z`;
  const grid = [0, .5, 1].map((ratio) => {
    const y = padTop + plotHeight * ratio;
    const label = formatter(max * (1 - ratio));
    return `<line class="chart-grid-line" x1="${padX}" y1="${y}" x2="${width - padX}" y2="${y}"/><text class="chart-label" x="${padX}" y="${Math.max(10, y - 4)}">${escapeHtml(label)}</text>`;
  }).join("");
  const labels = [0, Math.floor((points.length - 1) / 2), points.length - 1].filter((value, index, array) => array.indexOf(value) === index).map((index) => {
    const [x] = coords[index];
    return `<text class="chart-label" text-anchor="${index === 0 ? "start" : index === points.length - 1 ? "end" : "middle"}" x="${x}" y="${height - 6}">${escapeHtml(points[index].label || points[index].day || "")}</text>`;
  }).join("");
  const title = `${metric} activity`;
  return `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="${escapeHtml(title)}"><title>${escapeHtml(title)}</title>${grid}<path class="chart-area-fill" d="${fill}"/><path class="chart-line" d="${path}"/>${coords.map(([x, y, value]) => `<circle cx="${x}" cy="${y}" r="8" fill="transparent"><title>${escapeHtml(formatter(value))}</title></circle>`).join("")}${labels}</svg>`;
}
