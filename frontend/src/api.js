const API_BASE = import.meta.env.VITE_API_BASE_URL || "";
const AUTH_TOKEN_KEY = "datasentinel_auth_token_v1";

export function getAuthToken() {
  try {
    return window.localStorage.getItem(AUTH_TOKEN_KEY) || "";
  } catch {
    return "";
  }
}

export function setAuthToken(token) {
  try {
    if (token) {
      window.localStorage.setItem(AUTH_TOKEN_KEY, token);
    } else {
      window.localStorage.removeItem(AUTH_TOKEN_KEY);
    }
  } catch {
    // ignore storage errors
  }
}

export function clearAuthToken() {
  setAuthToken("");
}

async function request(path, options = {}) {
  const token = getAuthToken();
  const isAuthPublic = path.startsWith("/api/v1/auth/login") || path.startsWith("/api/v1/auth/signup");
  const authHeaders = token && !isAuthPublic ? { Authorization: `Bearer ${token}` } : {};
  const res = await fetch(`${API_BASE}${path}`, {
    headers: {
      "Content-Type": "application/json",
      ...authHeaders,
      ...(options.headers || {}),
    },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && !isAuthPublic) {
    clearAuthToken();
    window.dispatchEvent(new CustomEvent("datasentinel:unauthorized"));
  }
  if (!res.ok) {
    throw new Error(data.detail || `Request failed (${res.status})`);
  }
  return data;
}

export const api = {
  signup: (name, email, password) =>
    request("/api/v1/auth/signup", {
      method: "POST",
      body: JSON.stringify({ name, email, password }),
    }),
  login: (email, password) =>
    request("/api/v1/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  me: () => request("/api/v1/auth/me"),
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
  uploadSource: (payload) =>
    request("/api/v1/connections/upload", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  createBridgeToken: () =>
    request("/api/v1/bridge/token", {
      method: "POST",
    }),
  getBridgeStatus: () => request("/api/v1/bridge/status"),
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
  getQueryLogs: (limit = 20, department = "") =>
    request(
      `/api/v1/logs?limit=${limit}${department ? `&department=${encodeURIComponent(department)}` : ""}`
    ),
  getMetrics: (department = "") =>
    request(
      `/api/v1/metrics${department ? `?department=${encodeURIComponent(department)}` : ""}`
    ),
  getEvalHistory: (limit = 15) => request(`/api/v1/eval/history?limit=${limit}`),
  runSelfEval: () => request("/api/v1/eval/run", { method: "POST" }),
  getGlossary: () => request("/api/v1/glossary"),
  addGlossaryTerm: (term, definition, department = "") =>
    request("/api/v1/glossary", {
      method: "POST",
      body: JSON.stringify({ term, definition, department }),
    }),
  deleteGlossaryTerm: (termId) =>
    request(`/api/v1/glossary/${termId}`, {
      method: "DELETE",
    }),
  clearSession: (sessionId) =>
    request(`/api/v1/sessions/${encodeURIComponent(sessionId)}`, {
      method: "DELETE",
    }),
  createReport: (question, payload, ttlDays = 7) =>
    request("/api/v1/reports", {
      method: "POST",
      body: JSON.stringify({ question, payload, ttl_days: ttlDays }),
    }),
  getReport: (reportId) => request(`/api/v1/reports/${encodeURIComponent(reportId)}`),
  revokeReport: (reportId) =>
    request(`/api/v1/reports/${encodeURIComponent(reportId)}`, {
      method: "DELETE",
    }),
  getLlmConfig: () => request("/api/v1/llm"),
  configureLlm: (payload) =>
    request("/api/v1/llm", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  testLlm: (payload = {}) =>
    request("/api/v1/llm/test", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  askQuestion: (question, target = "auto", session_id = "", department = "") =>
    request("/api/v1/ask", {
      method: "POST",
      body: JSON.stringify({ question, target, session_id, department }),
    }),
};
