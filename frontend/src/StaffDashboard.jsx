import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  fetchReport,
  isUnreachable,
  listReports,
  login,
  overrideTriage,
  savedReports,
  setStoredToken,
} from "./api";
import { onLiveEvent } from "./live";

// Reports without an urgency yet rank just below "high": they could be serious.
const URGENCY_RANK = { critical: 0, high: 1, medium: 3, low: 4 };
const UNASSESSED_RANK = 2;

const HINT_TEXT = {
  "hint:says_resolved": "Text says it is resolved",
  "hint:says_nobody_hurt": "Text says nobody is hurt",
  "hint:says_minor": "Text says it is minor",
  "injection:command_to_model": "Contains commands aimed at the AI",
  "nonsense:looks_like_test_or_joke": "May be a test or joke",
  "nonsense:minimal_input": "Almost no information",
};

function formFrom(rep) {
  return {
    urgency: rep.urgency || "",
    incident_type: rep.incident_type || "",
    status: rep.status === "pending_ai" ? "" : rep.status,
    needs_human_review: Boolean(rep.needs_human_review),
    override_notes: rep.override_notes || "",
  };
}

function changedFields(form, base) {
  return Object.fromEntries(Object.entries(form).filter(([k, v]) => v !== base[k]));
}

function sortReports(items) {
  return [...items].sort((a, b) => {
    const ra = a.urgency in URGENCY_RANK ? URGENCY_RANK[a.urgency] : UNASSESSED_RANK;
    const rb = b.urgency in URGENCY_RANK ? URGENCY_RANK[b.urgency] : UNASSESSED_RANK;
    if (ra !== rb) return ra - rb;
    return (b.created_at || "").localeCompare(a.created_at || "");
  });
}

export default function StaffDashboard({ user, onUserChange, wsStatus }) {
  const [reports, setReports] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const [urgencyFilter, setUrgencyFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [reviewOnly, setReviewOnly] = useState(false);

  const [selectedId, setSelectedId] = useState(null);
  const [selectedDetail, setSelectedDetail] = useState(null);
  const [base, setBase] = useState(formFrom({}));   // what the server has
  const [form, setForm] = useState(formFrom({}));   // what staff are editing
  const selectedRef = useRef(null);
  const editRef = useRef({ form, base });
  editRef.current = { form, base };
  const [saving, setSaving] = useState(false);
  const [saveMsg, setSaveMsg] = useState("");

  // Staff login state
  const [username, setUsername] = useState("responder1");
  const [password, setPassword] = useState("responder123");
  const [loginError, setLoginError] = useState("");

  const isStaff = user && (user.role === "responder" || user.role === "coordinator");

  async function loadQueue() {
    if (!isStaff) return;
    setLoading(true);
    setError("");
    try {
      const data = await listReports();
      setReports(sortReports(data));
    } catch (err) {
      if (isUnreachable(err)) {
        const saved = savedReports();
        if (saved) {
          setReports((prev) => (prev.length ? prev : sortReports(saved.reports)));
          setError(`The server cannot be reached. Showing reports saved at ${new Date(saved.at).toLocaleString()}.`);
          return;
        }
        setError("The server cannot be reached, and no reports are saved on this device yet.");
        return;
      }
      if (err.status === 401) {
        setStoredToken("");
        onUserChange(null);
        setLoginError("Your session has ended. Please sign in again.");
      }
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }

  // Load now, and again after every reconnect to catch missed updates
  useEffect(() => {
    loadQueue();
  }, [isStaff, wsStatus === "connected"]);

  function showDetail(detail) {
    if (selectedRef.current !== detail.id) return;   // staff moved on to another report
    const edits = changedFields(editRef.current.form, editRef.current.base);
    const next = formFrom(detail);
    setSelectedDetail(detail);
    setBase(next);
    setForm({ ...next, ...edits });   // never discard what someone is typing
  }

  useEffect(() => {
    if (!isStaff) return;
    return onLiveEvent((msg) => {
      if (msg.event !== "report.created" && msg.event !== "report.updated") return;
      const incoming = msg.data;
      setReports((prev) => sortReports([incoming, ...prev.filter((r) => r.id !== incoming.id)]));
      if (selectedRef.current === incoming.id) {
        fetchReport(incoming.id).then(showDetail).catch(() => {});
      }
    });
  }, [isStaff]);

  async function handleSelect(rep) {
    setSelectedId(rep.id);
    selectedRef.current = rep.id;
    setSaveMsg("");
    setSelectedDetail(rep);
    setBase(formFrom(rep));
    setForm(formFrom(rep));
    fetchReport(rep.id).then(showDetail).catch((err) =>
      setSaveMsg(isUnreachable(err) ? "Showing the saved copy: the server cannot be reached." : `Error: ${err.message}`)
    );
  }

  async function handleSaveOverride(e) {
    e.preventDefault();
    if (!selectedId) return;
    const changes = changedFields(form, base);
    if (Object.keys(changes).length === 0) {
      setSaveMsg("Nothing changed.");
      return;
    }
    setSaving(true);
    setSaveMsg("");
    try {
      const updated = await overrideTriage(selectedId, changes);
      setReports((prev) =>
        sortReports(prev.map((r) => (r.id === updated.id ? updated : r)))
      );
      const detail = await fetchReport(updated.id);
      if (selectedRef.current !== updated.id) return;
      setSelectedDetail(detail);
      setBase(formFrom(detail));
      setForm(formFrom(detail));
      setSaveMsg("Saved & logged.");
    } catch (err) {
      setSaveMsg(`Error: ${err.message}`);
    } finally {
      setSaving(false);
    }
  }

  async function handleStaffLogin(e) {
    e.preventDefault();
    setLoginError("");
    try {
      const data = await login(username, password);
      if (data.user.role === "citizen") {
        setLoginError("Please sign in with a responder or coordinator account.");
        return;
      }
      setStoredToken(data.access_token);
      onUserChange(data.user);
    } catch (err) {
      setLoginError(err.message);
    }
  }

  const filtered = useMemo(() => {
    return reports.filter((r) => {
      if (urgencyFilter && r.urgency !== urgencyFilter) return false;
      if (statusFilter && r.status !== statusFilter) return false;
      if (reviewOnly && !r.needs_human_review) return false;
      return true;
    });
  }, [reports, urgencyFilter, statusFilter, reviewOnly]);

  const counts = useMemo(() => {
    return {
      critical: reports.filter((r) => r.urgency === "critical" && r.status !== "resolved").length,
      high: reports.filter((r) => r.urgency === "high" && r.status !== "resolved").length,
      review: reports.filter((r) => r.needs_human_review && r.status !== "resolved").length,
      total: reports.length,
    };
  }, [reports]);

  if (!isStaff) {
    return (
      <main className="container" style={{ gridTemplateColumns: "1fr", maxWidth: 520 }}>
        <form className="card" onSubmit={handleStaffLogin}>
          <h2>Responder / Coordinator Sign In</h2>
          <p className="meta">
            Demo accounts: <code>responder1 / responder123</code> or{" "}
            <code>coordinator1 / coord123</code>
          </p>
          <label>Username</label>
          <input value={username} onChange={(e) => setUsername(e.target.value)} />
          <label>Password</label>
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
          {loginError && <div className="error">{loginError}</div>}
          <div style={{ marginTop: "1rem" }}>
            <button className="btn btn-primary" type="submit">
              Sign in to Staff Dashboard
            </button>
          </div>
        </form>
      </main>
    );
  }

  return (
    <div className="staff-wrap">
      <div className="stats-bar">
        <div className="stat-card stat-crit">
          <div className="stat-num">{counts.critical}</div>
          <div className="stat-label">Critical Active</div>
        </div>
        <div className="stat-card stat-high">
          <div className="stat-num">{counts.high}</div>
          <div className="stat-label">High Active</div>
        </div>
        <div className="stat-card">
          <div className="stat-num">{counts.review}</div>
          <div className="stat-label">Needs Review</div>
        </div>
        <div className="stat-card">
          <div className="stat-num">{counts.total}</div>
          <div className="stat-label">Total Reports</div>
        </div>
      </div>

      <div className="staff-grid">
        <section className="card">
          <div className="row" style={{ justifyContent: "space-between", marginBottom: "0.75rem" }}>
            <h2 style={{ margin: 0 }}>Urgency-Sorted Queue</h2>
            <button className="btn btn-secondary btn-sm" onClick={loadQueue} disabled={loading}>
              {loading ? "Refreshing..." : "Refresh"}
            </button>
          </div>

          <div className="row" style={{ marginBottom: "0.75rem" }}>
            <select
              value={urgencyFilter}
              onChange={(e) => setUrgencyFilter(e.target.value)}
              aria-label="Filter by urgency"
            >
              <option value="">All urgencies</option>
              <option value="critical">Critical</option>
              <option value="high">High</option>
              <option value="medium">Medium</option>
              <option value="low">Low</option>
            </select>
            <select
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
              aria-label="Filter by status"
            >
              <option value="">All statuses</option>
              <option value="pending_ai">Pending AI</option>
              <option value="triaged">Triaged</option>
              <option value="in_progress">In Progress</option>
              <option value="dispatched">Dispatched</option>
              <option value="resolved">Resolved</option>
            </select>
            <label style={{ display: "inline-flex", alignItems: "center", gap: "0.35rem", margin: 0 }}>
              <input
                type="checkbox"
                checked={reviewOnly}
                onChange={(e) => setReviewOnly(e.target.checked)}
                style={{ width: "auto" }}
              />
              Needs review only
            </label>
          </div>

          {error && <div className="error">{error}</div>}

          {filtered.length === 0 ? (
            <p className="meta">No reports match the current filters.</p>
          ) : (
            filtered.map((r) => (
              <div
                key={r.id}
                className={`report-item clickable ${selectedId === r.id ? "selected" : ""}`}
                onClick={() => handleSelect(r)}
              >
                <div className="row" style={{ justifyContent: "space-between" }}>
                  <div className="row">
                    <strong>{r.id}</strong>
                    {r.needs_human_review && (
                      <span className="pill-review">Review</span>
                    )}
                    {r.ai_status === "failed" && <span className="pill-review">AI unavailable</span>}
                    {r.human_overridden && (
                      <span className="pill-override">Overridden</span>
                    )}
                  </div>
                  <span className={`urgency-badge urgency-${r.urgency || "pending"}`}>
                    {r.urgency || r.ai_status}
                  </span>
                </div>
                <p style={{ margin: "0.4rem 0" }}>{r.text}</p>
                <div className="meta">
                  Type: <strong>{r.incident_type || "pending"}</strong> · Status:{" "}
                  <strong>{r.status}</strong>
                  {r.ai_urgency ? ` · AI: ${r.ai_urgency}` : ""}
                  {r.rule_floor ? ` · Floor: ${r.rule_floor}` : ""}
                </div>
                {r.gate_flags?.some((f) => HINT_TEXT[f]) && (
                  <div className="meta">
                    Hint: {r.gate_flags.filter((f) => HINT_TEXT[f]).map((f) => HINT_TEXT[f]).join(" · ")}
                  </div>
                )}
                {r.red_flags && r.red_flags.length > 0 && (
                  <div style={{ marginTop: "0.3rem" }}>
                    {r.red_flags.map((f, idx) => (
                      <span className="flag-chip" key={idx}>
                        {f}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            ))
          )}
        </section>

        <section className="card">
          <h2>Human Review & Override</h2>
          {!selectedDetail ? (
            <p className="meta">
              Select a report from the queue to inspect AI evidence, missing info,
              and override urgency or status.
            </p>
          ) : (
            <>
              <div className="meta" style={{ marginBottom: "0.5rem" }}>
                <strong>{selectedDetail.id}</strong> · Reporter:{" "}
                {selectedDetail.reporter_name}
              </div>
              <p style={{ background: "#f8fafc", padding: "0.6rem", borderRadius: 6 }}>
                {selectedDetail.text}
              </p>

              {selectedDetail.ai_status === "failed" && (
                <div className="error">
                  No AI assessment: {selectedDetail.ai_error}. Urgency shown is a safe default. It is retried automatically.
                </div>
              )}

              <div className="meta" style={{ marginBottom: "0.5rem" }}>
                <div>
                  <strong>AI Summary:</strong> {selectedDetail.summary || "Pending..."}
                </div>
                <div>
                  <strong>Extracted Location:</strong>{" "}
                  {selectedDetail.extracted_location || selectedDetail.location_text || "Not stated"}
                  {selectedDetail.latitude != null &&
                    ` (GPS: ${selectedDetail.latitude}, ${selectedDetail.longitude})`}
                </div>
                <div>
                  <strong>Missing Info:</strong>{" "}
                  {selectedDetail.missing_info?.length
                    ? selectedDetail.missing_info.join(", ")
                    : "None"}
                </div>
                <div>
                  <strong>Evidence Quotes:</strong>{" "}
                  {selectedDetail.evidence?.length
                    ? selectedDetail.evidence.map((q) => `"${q}"`).join(", ")
                    : "None"}
                </div>
              </div>

              {selectedDetail.attachments && selectedDetail.attachments.length > 0 && (
                <div className="att-list" style={{ marginBottom: "0.75rem" }}>
                  {selectedDetail.attachments.map((att) => (
                    <div className="att-item" key={att.id}>
                      {att.media_type === "image" ? (
                        <img src={att.url} alt={att.filename} className="att-thumb" />
                      ) : (
                        <audio controls src={att.url} style={{ height: 32, maxWidth: 220 }} />
                      )}
                      <div className="meta">
                        <strong>{att.media_type === "image" ? "Photo" : "Voice"}:</strong>{" "}
                        {att.transcript_or_caption || att.filename}
                      </div>
                    </div>
                  ))}
                </div>
              )}

              <form onSubmit={handleSaveOverride}>
                <div className="row">
                  <div style={{ flex: 1, minWidth: 130 }}>
                    <label>Final Urgency</label>
                    <select
                      value={form.urgency}
                      onChange={(e) => setForm({ ...form, urgency: e.target.value })}
                    >
                      {!base.urgency && <option value="">Not assessed yet</option>}
                      <option value="critical">Critical</option>
                      <option value="high">High</option>
                      <option value="medium">Medium</option>
                      <option value="low">Low</option>
                    </select>
                  </div>
                  <div style={{ flex: 1, minWidth: 130 }}>
                    <label>Incident Type</label>
                    <select
                      value={form.incident_type}
                      onChange={(e) => setForm({ ...form, incident_type: e.target.value })}
                    >
                      {!base.incident_type && <option value="">Not assessed yet</option>}
                      <option value="medical">Medical</option>
                      <option value="fire">Fire</option>
                      <option value="flood">Flood</option>
                      <option value="earthquake">Earthquake</option>
                      <option value="accident">Accident</option>
                      <option value="other">Other</option>
                    </select>
                  </div>
                  <div style={{ flex: 1, minWidth: 130 }}>
                    <label>Workflow Status</label>
                    <select
                      value={form.status}
                      onChange={(e) => setForm({ ...form, status: e.target.value })}
                    >
                      {!base.status && <option value="">Waiting for AI</option>}
                      <option value="triaged">Triaged</option>
                      <option value="in_progress">In Progress</option>
                      <option value="dispatched">Dispatched</option>
                      <option value="resolved">Resolved</option>
                    </select>
                  </div>
                </div>

                <label style={{ display: "inline-flex", alignItems: "center", gap: "0.4rem", marginTop: "0.75rem" }}>
                  <input
                    type="checkbox"
                    checked={form.needs_human_review}
                    onChange={(e) =>
                      setForm({ ...form, needs_human_review: e.target.checked })
                    }
                    style={{ width: "auto" }}
                  />
                  Keep flagged for human review
                </label>

                <label>Responder Notes</label>
                <textarea
                  style={{ minHeight: 70 }}
                  value={form.override_notes}
                  onChange={(e) => setForm({ ...form, override_notes: e.target.value })}
                  placeholder="Reason for override, caller callback notes, units notified..."
                />

                <div className="row" style={{ marginTop: "0.75rem" }}>
                  <button className="btn btn-primary" type="submit" disabled={saving}>
                    {saving ? "Saving..." : "Save Changes"}
                  </button>
                  {saveMsg && <span className="meta">{saveMsg}</span>}
                </div>
              </form>

              {selectedDetail.audit && selectedDetail.audit.length > 0 && (
                <div style={{ marginTop: "1rem" }}>
                  <strong style={{ fontSize: "0.85rem" }}>Audit Trail</strong>
                  <ul className="audit-list">
                    {selectedDetail.audit.map((a, i) => (
                      <li key={i}>
                        <strong>{a.action}</strong> by {a.actor_id} ({a.actor_role}) ·{" "}
                        {new Date(a.created_at).toLocaleTimeString()}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </>
          )}
        </section>
      </div>
    </div>
  );
}
