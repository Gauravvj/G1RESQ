const API_BASE = "";
export const STAFF_CACHE_KEY = "g1resq_staff_cache"; // removed at sign-out

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

// No network (fetch throws TypeError), or the server behind it is down (5xx).
export function isUnreachable(err) {
  return err instanceof TypeError || (err instanceof ApiError && err.status >= 500);
}

async function fail(res, fallback) {
  const err = await res.json().catch(() => ({}));
  const detail = Array.isArray(err.detail) ? err.detail.map((d) => d.msg).join("; ") : err.detail;
  throw new ApiError(detail || fallback, res.status);
}

export function getStoredToken() {
  return localStorage.getItem("g1resq_token") || "";
}

export function setStoredToken(token) {
  if (token) localStorage.setItem("g1resq_token", token);
  else localStorage.removeItem("g1resq_token");
}

function authHeaders(extra = {}) {
  const token = getStoredToken();
  return token
    ? { ...extra, Authorization: `Bearer ${token}` }
    : { ...extra };
}

export async function login(username, password) {
  const res = await fetch(`${API_BASE}/api/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  });
  if (!res.ok) await fail(res, "Login failed");
  return res.json();
}

export async function submitReport(payload) {
  const send = (headers) =>
    fetch(`${API_BASE}/api/reports`, { method: "POST", headers, body: JSON.stringify(payload) });
  const json = { "Content-Type": "application/json" };
  let res = await send(authHeaders(json));
  // An expired login must never block an emergency: send it anonymously
  if (res.status === 401) res = await send(json);
  if (!res.ok) await fail(res, "Failed to submit report");
  return res.json();
}

export async function fetchMe() {
  const res = await fetch(`${API_BASE}/api/auth/me`, {
    headers: authHeaders(),
  });
  if (!res.ok) await fail(res, "Not signed in");
  return res.json();
}

export async function listReports({ statusFilter = "", urgencyFilter = "" } = {}) {
  const params = new URLSearchParams();
  if (statusFilter) params.set("status_filter", statusFilter);
  if (urgencyFilter) params.set("urgency_filter", urgencyFilter);
  const qs = params.toString() ? `?${params.toString()}` : "";
  const res = await fetch(`${API_BASE}/api/reports${qs}`, {
    headers: authHeaders(),
  });
  if (!res.ok) await fail(res, "Failed to load reports");
  const reports = await res.json();
  if (!qs) {
    localStorage.setItem(STAFF_CACHE_KEY, JSON.stringify({ at: new Date().toISOString(), reports: reports.slice(0, 200) }));
  }
  return reports;
}

// Last full list this device received, for when the server cannot be reached
export function savedReports() {
  try {
    return JSON.parse(localStorage.getItem(STAFF_CACHE_KEY));
  } catch {
    return null;
  }
}

export async function overrideTriage(reportId, payload) {
  const res = await fetch(
    `${API_BASE}/api/reports/${encodeURIComponent(reportId)}/triage`,
    {
      method: "PATCH",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(payload),
    }
  );
  if (!res.ok) await fail(res, "Override failed");
  return res.json();
}

export async function fetchReport(reportId) {
  const res = await fetch(`${API_BASE}/api/reports/${encodeURIComponent(reportId)}`, {
    headers: authHeaders(),
  });
  if (!res.ok) await fail(res, "Report not found");
  return res.json();
}

export async function fetchHospitals() {
  const res = await fetch(`${API_BASE}/api/resources/hospitals`, { headers: authHeaders() });
  if (!res.ok) await fail(res, "Failed to load hospitals");
  return res.json();
}

export async function fetchAmbulances() {
  const res = await fetch(`${API_BASE}/api/resources/ambulances`, { headers: authHeaders() });
  if (!res.ok) await fail(res, "Failed to load ambulances");
  return res.json();
}

export async function fetchDispatches() {
  const res = await fetch(`${API_BASE}/api/dispatch/active`, { headers: authHeaders() });
  if (!res.ok) await fail(res, "Failed to load dispatches");
  return res.json();
}

export async function suggestDispatch(reportId) {
  const res = await fetch(
    `${API_BASE}/api/dispatch/suggest?report_id=${encodeURIComponent(reportId)}`,
    { headers: authHeaders() }
  );
  if (!res.ok) await fail(res, "Route suggestion failed");
  return res.json();
}

export async function bookDispatch(payload) {
  const res = await fetch(`${API_BASE}/api/dispatch/book`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(payload),
  });
  if (!res.ok) await fail(res, "Booking failed");
  return res.json();
}

export async function fetchRoads() {
  const res = await fetch(`${API_BASE}/api/map/roads`);
  if (!res.ok) await fail(res, "Offline road data unavailable");
  return res.json();
}

export async function stepDispatch(dispatchId, steps = 1) {
  const res = await fetch(
    `${API_BASE}/api/dispatch/${encodeURIComponent(dispatchId)}/step?steps=${steps}`,
    { method: "POST", headers: authHeaders() }
  );
  if (!res.ok) await fail(res, "Step failed");
  return res.json();
}

export async function uploadAudioTranscribe(file) {
  const formData = new FormData();
  formData.append("file", file);
  const res = await fetch(`${API_BASE}/api/media/transcribe`, {
    method: "POST",
    body: formData,
  });
  if (!res.ok) await fail(res, "Audio transcription failed");
  return res.json();
}

export async function uploadPhoto(file) {
  const formData = new FormData();
  formData.append("file", file);
  const res = await fetch(`${API_BASE}/api/media/photo?analyze=false`, {
    method: "POST",
    body: formData,
  });
  if (!res.ok) await fail(res, "Photo upload failed");
  return res.json();
}
