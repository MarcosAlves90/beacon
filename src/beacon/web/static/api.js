async function request(path, options = {}) {
  const response = await fetch(path, { cache: "no-store", ...options });
  const type = response.headers.get("content-type") || "";
  const body = type.includes("application/json") ? await response.json() : await response.text();
  if (!response.ok) {
    const message = typeof body === "object" ? body.error || `HTTP ${response.status}` : body || `HTTP ${response.status}`;
    throw new Error(message);
  }
  return body;
}

export const api = {
  snapshot(params = {}) {
    const query = new URLSearchParams(params);
    return request(`/dashboard/api?${query}`);
  },
  calls(params = {}) {
    const query = new URLSearchParams(Object.entries(params).filter(([, value]) => value !== "" && value != null));
    return request(`/dashboard/api/calls?${query}`);
  },
  call(requestId) { return request(`/dashboard/api/calls/${encodeURIComponent(requestId)}`); },
  config(suggest = false) { return request(`/dashboard/api/config${suggest ? "?suggest=1" : ""}`); },
  saveConfig(payload) { return request("/dashboard/api/config", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) }); },
  restoreConfig(id) { return request(`/dashboard/api/config/restore/${id}`, { method: "POST" }); },
  data() { return request("/dashboard/api/data"); },
  cleanup() { return request("/dashboard/api/data/cleanup", { method: "POST" }); },
  deleteAll() { return request("/dashboard/api/data", { method: "DELETE", headers: { "content-type": "application/json" }, body: JSON.stringify({ confirm: "DELETE" }) }); },
  async importDatabase(file) {
    const form = new FormData();
    form.append("database", file);
    return request("/dashboard/api/data/import", { method: "POST", body: form });
  },
};
