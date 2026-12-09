const API_BASE = import.meta.env.VITE_API_BASE_URL || "";

async function request(path, options = {}) {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `Request failed (${res.status})`);
  }
  return data;
}

export const api = {
  getStatus: () => request("/api/v1/status"),
  getConnections: () => request("/api/v1/connections"),
  testConnection: (source_type, uri, table_name = "datasentinel_embeddings") =>
    request("/api/v1/connections/test", {
      method: "POST",
      body: JSON.stringify({ source_type, uri, table_name }),
    }),
  connectStructured: (name, uri, department = "", included = true) =>
    request("/api/v1/connections/structured", {
      method: "POST",
      body: JSON.stringify({ name, uri, department, included }),
    }),
  connectSemiStructured: (name, uri, department = "", included = true) =>
    request("/api/v1/connections/semi-structured", {
      method: "POST",
      body: JSON.stringify({ name, uri, department, included }),
    }),
  connectVector: (payload) =>
    request("/api/v1/connections/vector", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  toggleSource: (sourceId, included) =>
    request(`/api/v1/sources/${encodeURIComponent(sourceId)}`, {
      method: "PATCH",
      body: JSON.stringify({ included }),
    }),
  removeSource: (sourceId) =>
    request(`/api/v1/sources/${encodeURIComponent(sourceId)}`, {
      method: "DELETE",
    }),
  ingestVector: (payload) =>
    request("/api/v1/vector/ingest", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getStructuredSchema: (sourceId = "") =>
    request(
      `/api/v1/schema/structured${sourceId ? `?source_id=${encodeURIComponent(sourceId)}` : ""}`
    ),
  getSemiStructuredSchema: (sourceId = "") =>
    request(
      `/api/v1/schema/semi-structured${sourceId ? `?source_id=${encodeURIComponent(sourceId)}` : ""}`
    ),
  getStructuredPreview: (entity, limit = 15, sourceId = "") =>
    request(
      `/api/v1/data/structured/${encodeURIComponent(entity)}?limit=${limit}${sourceId ? `&source_id=${encodeURIComponent(sourceId)}` : ""}`
    ),
  getSemiStructuredPreview: (entity, limit = 10, sourceId = "") =>
    request(
      `/api/v1/data/semi-structured/${encodeURIComponent(entity)}?limit=${limit}${sourceId ? `&source_id=${encodeURIComponent(sourceId)}` : ""}`
    ),
  getUnstructuredPreview: (limit = 15, sourceId = "") =>
    request(
      `/api/v1/data/unstructured?limit=${limit}${sourceId ? `&source_id=${encodeURIComponent(sourceId)}` : ""}`
    ),
  getQueryLogs: (limit = 20) => request(`/api/v1/logs?limit=${limit}`),
  getMetrics: () => request("/api/v1/metrics"),
  askQuestion: (question, target = "auto") =>
    request("/api/v1/ask", {
      method: "POST",
      body: JSON.stringify({ question, target }),
    }),
};
