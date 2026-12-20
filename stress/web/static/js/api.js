/**
 * Typed HTTP client for PreviTrace Stress Suite Console API v2.
 * Handles JSON parsing, error normalization, and optional auth gate events.
 */

export class ApiError extends Error {
  constructor(status, message, payload = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.payload = payload;
  }
}

let onUnauthorizedCallback = null;

export function setUnauthorizedHandler(fn) {
  onUnauthorizedCallback = fn;
}

async function request(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (options.body !== undefined && !(options.body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
  }

  const resp = await fetch(path, {
    credentials: "same-origin",
    ...options,
    headers,
    body: options.body !== undefined && typeof options.body !== "string"
      ? JSON.stringify(options.body)
      : options.body,
  });

  if (resp.status === 401 && onUnauthorizedCallback && !path.startsWith("/api/auth/")) {
    onUnauthorizedCallback();
  }

  const contentType = resp.headers.get("content-type") || "";
  const isJson = contentType.includes("application/json");
  const data = isJson ? await resp.json().catch(() => null) : await resp.text().catch(() => "");

  if (!resp.ok) {
    const detail = (data && typeof data === "object" && data.detail)
      ? String(data.detail)
      : (typeof data === "string" && data ? data.slice(0, 200) : `HTTP ${resp.status}`);
    throw new ApiError(resp.status, detail, data);
  }
  return data;
}

export const api = {
  // Auth
  authStatus: () => request("/api/auth/status"),
  authLogin: (token) => request("/api/auth/login", { method: "POST", body: { token } }),
  authLogout: () => request("/api/auth/logout", { method: "POST" }),

  // Catalog & Health
  getCatalog: () => request("/api/catalog"),
  healthCheck: (targetUrl) => request(`/api/health-check?target_url=${encodeURIComponent(targetUrl)}`),

  // Overview
  getOverview: (limit = 15) => request(`/api/overview?limit=${encodeURIComponent(limit)}`),

  // Execution
  startRun: (payload) => request("/api/runs", { method: "POST", body: payload }),
  startSeed: (payload) => request("/api/seed", { method: "POST", body: payload }),
  getActiveRun: () => request("/api/runs/active"),
  stopRun: () => request("/api/runs/stop", { method: "POST" }),

  // Results & Observability
  listResults: () => request("/api/results"),
  getResult: (runId) => request(`/api/results/${encodeURIComponent(runId)}`),
  getTimeseries: (runId, maxPoints = 240) =>
    request(`/api/results/${encodeURIComponent(runId)}/timeseries?max_points=${maxPoints}`),
  getFailures: (runId, limit = 200) =>
    request(`/api/results/${encodeURIComponent(runId)}/failures?limit=${limit}`),
  deleteResult: (runId) => request(`/api/results/${encodeURIComponent(runId)}`, { method: "DELETE" }),

  // Comparator
  compareRuns: (baseline, candidate) =>
    request(`/api/compare?baseline=${encodeURIComponent(baseline)}&candidate=${encodeURIComponent(candidate)}`),

  // Config & Credentials
  listConfigs: () => request("/api/configs"),
  readConfig: (relPath) => request(`/api/configs/${relPath.split("/").map(encodeURIComponent).join("/")}`),
  updateConfig: (relPath, content) =>
    request(`/api/configs/${relPath.split("/").map(encodeURIComponent).join("/")}`, {
      method: "PUT",
      body: { content },
    }),
  validateConfig: (path, content) =>
    request("/api/configs/validate", { method: "POST", body: { path, content } }),
  getCredentials: () => request("/api/credentials"),
  updateCredentials: (payload) => request("/api/credentials", { method: "PUT", body: payload }),
};
