const API_BASE = "";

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
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Login failed");
  }
  return res.json();
}

export async function submitReport(payload) {
  const res = await fetch(`${API_BASE}/api/reports`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Failed to submit report");
  }
  return res.json();
}

export async function fetchMe() {
  const res = await fetch(`${API_BASE}/api/auth/me`, {
    headers: authHeaders(),
  });
  if (!res.ok) return null;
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
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Failed to load reports");
  }
  return res.json();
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
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Override failed");
  }
  return res.json();
}

export async function fetchReport(reportId) {
  const res = await fetch(`${API_BASE}/api/reports/${encodeURIComponent(reportId)}`, {
    headers: authHeaders(),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Report not found");
  }
  return res.json();
}

export async function fetchHospitals() {
  const res = await fetch(`${API_BASE}/api/resources/hospitals`, { headers: authHeaders() });
  if (!res.ok) throw new Error("Failed to load hospitals");
  return res.json();
}

export async function fetchAmbulances() {
  const res = await fetch(`${API_BASE}/api/resources/ambulances`, { headers: authHeaders() });
  if (!res.ok) throw new Error("Failed to load ambulances");
  return res.json();
}

export async function fetchDispatches() {
  const res = await fetch(`${API_BASE}/api/dispatch/active`, { headers: authHeaders() });
  if (!res.ok) throw new Error("Failed to load dispatches");
  return res.json();
}

export async function suggestDispatch(reportId) {
  const res = await fetch(
    `${API_BASE}/api/dispatch/suggest?report_id=${encodeURIComponent(reportId)}`,
    { headers: authHeaders() }
  );
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Route suggestion failed");
  }
  return res.json();
}

export async function bookDispatch(payload) {
  const res = await fetch(`${API_BASE}/api/dispatch/book`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Booking failed");
  }
  return res.json();
}

export async function stepDispatch(dispatchId) {
  const res = await fetch(
    `${API_BASE}/api/dispatch/${encodeURIComponent(dispatchId)}/step`,
    { method: "POST", headers: authHeaders() }
  );
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Step failed");
  }
  return res.json();
}

export async function uploadAudioTranscribe(file) {
  const formData = new FormData();
  formData.append("file", file);
  const res = await fetch(`${API_BASE}/api/media/transcribe`, {
    method: "POST",
    headers: authHeaders(),
    body: formData,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Audio transcription failed");
  }
  return res.json();
}

export async function uploadPhoto(file) {
  const formData = new FormData();
  formData.append("file", file);
  const res = await fetch(`${API_BASE}/api/media/photo`, {
    method: "POST",
    headers: authHeaders(),
    body: formData,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Photo upload failed");
  }
  return res.json();
}

export function connectReportsWS(onMessage, onStatus) {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const url = `${proto}//${window.location.host}/ws/reports`;
  const ws = new WebSocket(url);
  ws.onopen = () => onStatus?.("connected");
  ws.onclose = () => onStatus?.("disconnected");
  ws.onerror = () => onStatus?.("disconnected");
  ws.onmessage = (evt) => {
    try {
      const msg = JSON.parse(evt.data);
      onMessage?.(msg);
    } catch {
      // ignore malformed messages
    }
  };
  return ws;
}
